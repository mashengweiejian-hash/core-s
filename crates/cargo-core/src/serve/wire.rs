//! A bad length is fatal. Never guess the boundary of the next request.
use serde::de::{self, Deserialize, Deserializer, MapAccess, Visitor};
use serde_json::{json, Value};
use std::{
    fmt,
    io::{self, BufRead, Read, Write},
};

pub const MAX: usize = 1 << 20;
pub const VERSION: &str = "core.session.v1";
pub type Reply = Result<Value, i32>;
pub const INVALID: i32 = -32602;
pub const STALE: i32 = -32001;
pub const DENIED: i32 = -32002;
pub const BUSY: i32 = -32003;
pub const FAILED: i32 = -32004;
pub const CANCEL: i32 = -32800;

pub fn fields(v: &Value, names: &[&str]) -> bool {
    v.as_object()
        .is_some_and(|obj| obj.keys().all(|k| names.contains(&k.as_str())))
}

// Session fields are scalars or objects. LSP adds arrays, null and numbers. A repeated
// trusted/scope key must never be resolved by the JSON library's last-wins rule.
struct Unique<const LSP: bool>(Value);
impl<'de, const LSP: bool> Deserialize<'de> for Unique<LSP> {
    fn deserialize<D: Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        struct Object<const LSP: bool>;
        impl<'de, const LSP: bool> Visitor<'de> for Object<LSP> {
            type Value = Unique<LSP>;
            fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                f.write_str("a session field")
            }
            fn visit_map<A: MapAccess<'de>>(self, mut a: A) -> Result<Unique<LSP>, A::Error> {
                let mut m = serde_json::Map::new();
                while let Some((key, Unique(value))) = a.next_entry::<String, Unique<LSP>>()? {
                    if m.insert(key, value).is_some() {
                        return Err(de::Error::custom("duplicate"));
                    }
                }
                Ok(Unique(Value::Object(m)))
            }
            fn visit_seq<A: de::SeqAccess<'de>>(self, mut a: A) -> Result<Self::Value, A::Error> {
                if !LSP {
                    return Err(de::Error::custom("array"));
                }
                let mut items = Vec::new();
                while let Some(Unique(v)) = a.next_element::<Unique<LSP>>()? {
                    items.push(v);
                }
                Ok(Unique(Value::Array(items)))
            }
            fn visit_unit<E: de::Error>(self) -> Result<Self::Value, E> {
                if LSP {
                    Ok(Unique(Value::Null))
                } else {
                    Err(E::custom("null"))
                }
            }
            fn visit_i64<E: de::Error>(self, n: i64) -> Result<Self::Value, E> {
                if LSP {
                    Ok(Unique(json!(n)))
                } else {
                    Err(E::custom("signed"))
                }
            }
            fn visit_f64<E: de::Error>(self, n: f64) -> Result<Self::Value, E> {
                if LSP {
                    Ok(Unique(json!(n)))
                } else {
                    Err(E::custom("real"))
                }
            }
            fn visit_str<E>(self, s: &str) -> Result<Unique<LSP>, E> {
                Ok(Unique(json!(s)))
            }
            fn visit_u64<E>(self, n: u64) -> Result<Unique<LSP>, E> {
                Ok(Unique(json!(n)))
            }
            fn visit_bool<E>(self, b: bool) -> Result<Unique<LSP>, E> {
                Ok(Unique(json!(b)))
            }
        }
        d.deserialize_any(Object::<LSP>)
    }
}

pub fn read<const LSP: bool>(r: &mut impl BufRead) -> io::Result<Option<Reply>> {
    let bad = || io::Error::from(io::ErrorKind::InvalidData);
    let mut line = Vec::new();
    if r.take(80).read_until(b'\n', &mut line)? == 0 {
        return Ok(None);
    }
    let size = std::str::from_utf8(&line)
        .ok()
        .and_then(|h| h.strip_prefix("Content-Length: "))
        .and_then(|s| s.strip_suffix("\r\n"))
        .filter(|s| !s.starts_with('0') && s.bytes().all(|c| c.is_ascii_digit()))
        .and_then(|s| s.parse::<usize>().ok())
        .filter(|n| *n <= MAX)
        .ok_or_else(bad)?;
    if LSP && r.fill_buf()?.first() == Some(&b'C') {
        line.clear();
        r.take(100).read_until(b'\n', &mut line)?;
        if !line
            .eq_ignore_ascii_case(b"Content-Type: application/vscode-jsonrpc; charset=utf-8\r\n")
        {
            return Err(bad());
        }
    }
    let mut end = [0; 2];
    r.read_exact(&mut end)?;
    if end != *b"\r\n" {
        return Err(bad());
    }
    let mut bytes = vec![0; size];
    r.read_exact(&mut bytes)?;
    let request = serde_json::from_slice::<Unique<LSP>>(&bytes)
        .map(|x| x.0)
        .map_err(|e| if e.is_data() { -32600 } else { -32700 });
    Ok(Some(request))
}

pub fn send(out: &mut impl Write, id: &Value, reply: Reply) -> io::Result<()> {
    let value = match reply {
        Ok(result) => json!({"jsonrpc":"2.0","id":id,"result":result}),
        Err(code) => {
            let message = match code {
                -32700 => "Parse error",
                -32600 => "Invalid Request",
                -32601 => "Method not found",
                INVALID => "Invalid params",
                -32801 => "Content modified",
                -32803 => "No unique bound location or witness",
                STALE => "STALE",
                DENIED => "DENIED",
                BUSY => "BUSY",
                CANCEL => "CANCELLED",
                _ => "CHECK_FAILED",
            };
            json!({"jsonrpc":"2.0","id":id,"error":{"code":code,"message":message}})
        }
    };
    write(out, &value)
}

pub fn state(out: &mut impl Write, id: &str, scope: &Value, status: &str) -> io::Result<()> {
    write(
        out,
        &json!({"jsonrpc":"2.0","method":"state","params":{"request":id,"scope":scope,"status":status}}),
    )
}
pub(super) fn write(w: &mut impl Write, v: &Value) -> io::Result<()> {
    let body = v.to_string();
    write!(w, "Content-Length: {}\r\n\r\n{}", body.len(), body)?;
    w.flush()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn duplicate_authority_and_bad_framing() {
        let mut bytes = Vec::new();
        let body = r#"{"params":{"trusted":true,"tr\u0075sted":false}}"#;
        write!(bytes, "Content-Length: {}\r\n\r\n{}", body.len(), body).unwrap();
        assert_eq!(
            read::<false>(&mut bytes.as_slice()).unwrap(),
            Some(Err(-32600))
        );
        for s in [
            "Content-Length: +1\r\n\r\nx",
            "Content-Length: 8\r\n\r\nx",
            "Content-Length: 1\r\nContent-Length: 1\r\n\r\nx",
            "Content-Length: 0\r\n\r\n",
        ] {
            assert!(read::<false>(&mut s.as_bytes()).is_err());
        }
    }
}
