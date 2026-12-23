//! Check the original byte stream before a Value can discard repeated members.
//! The second pass preserves serde_json's existing number and object semantics.
use crate::Result;
use serde::de::{DeserializeSeed, Deserializer, Error, MapAccess, SeqAccess, Visitor};
use serde_json::Value;
use std::{cell::Cell, collections::BTreeSet, fmt};

pub(crate) fn decode(bytes: &[u8]) -> Result<Value> {
    let duplicate = Cell::new(false);
    let mut parser = serde_json::Deserializer::from_slice(bytes);
    Keys(&duplicate)
        .deserialize(&mut parser)
        .and_then(|()| parser.end())
        .map_err(|_| {
            if duplicate.get() {
                "ADAPTER_DUPLICATE_KEY"
            } else {
                "ADAPTER_JSON"
            }
        })?;
    serde_json::from_slice(bytes).map_err(|_| "ADAPTER_JSON")
}

#[derive(Clone, Copy)]
struct Keys<'a>(&'a Cell<bool>);

impl<'de> DeserializeSeed<'de> for Keys<'_> {
    type Value = ();

    fn deserialize<D: Deserializer<'de>>(self, d: D) -> std::result::Result<(), D::Error> {
        d.deserialize_any(self)
    }
}

impl<'de> Visitor<'de> for Keys<'_> {
    type Value = ();

    fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("JSON with unique object keys")
    }

    fn visit_map<M: MapAccess<'de>>(self, mut map: M) -> std::result::Result<(), M::Error> {
        // A new set per object. String decoding resolves escapes before comparison.
        let mut seen = BTreeSet::new();
        while let Some(key) = map.next_key::<String>()? {
            if !seen.insert(key) {
                self.0.set(true);
                return Err(M::Error::custom("duplicate JSON key"));
            }
            map.next_value_seed(self)?;
        }
        Ok(())
    }

    fn visit_seq<S: SeqAccess<'de>>(self, mut seq: S) -> std::result::Result<(), S::Error> {
        while seq.next_element_seed(self)?.is_some() {}
        Ok(())
    }

    fn visit_unit<E>(self) -> std::result::Result<(), E> {
        Ok(())
    }
    fn visit_str<E>(self, _: &str) -> std::result::Result<(), E> {
        Ok(())
    }
    fn visit_bool<E>(self, _: bool) -> std::result::Result<(), E> {
        Ok(())
    }
    fn visit_i64<E>(self, _: i64) -> std::result::Result<(), E> {
        Ok(())
    }
    fn visit_u64<E>(self, _: u64) -> std::result::Result<(), E> {
        Ok(())
    }
    fn visit_f64<E>(self, _: f64) -> std::result::Result<(), E> {
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reject_before_value_conversion() {
        for text in [
            r#"{"protocol":1,"protocol":1}"#,
            r#"{"protocol":2,"ops":[{"args":[],"\u0061rgs":[]}]}"#,
            r#"{"invariant":{"reset":{"meter":3,"meter":3}}}"#,
            r#"[{"after":{"meter":0,"meter":3}}]"#,
            r#"[{"after":{"meter":3,"meter":0}}]"#,
            r#"[{"before":{"meter":3,"\u006deter":3}}]"#,
            r#"[{"after":{"\u006deter":0,"meter":3}}]"#,
            r#"[{"actual":{"code":1,"code":1}}]"#,
            r#"[{"expected":{"left":0,"left":3}}]"#,
            r#"[{},{"nested":[[{"🥝":1,"\ud83e\udd5d":2}]]}]"#,
            r#"{"":0,"":null}"#,
        ] {
            assert_eq!(
                decode(text.as_bytes()).unwrap_err(),
                "ADAPTER_DUPLICATE_KEY"
            );
        }
    }

    #[test]
    fn scope_and_valid_values_are_unchanged() {
        for text in [
            r#"{"a":1,"b":{"a":0},"c":[{"a":2},{"a":3}]}"#,
            r#"[{"before":{"meter":3},"after":{"meter":3}}]"#,
            r#"{"A":1,"a":2,"\\u0061":3,"é":4,"e\u0301":5}"#,
            r#"[true,false,null,-2,0,1.25,18446744073709551615,"\"a\":1, \"a\":2"]"#,
        ] {
            assert_eq!(
                decode(text.as_bytes()),
                Ok(serde_json::from_str(text).unwrap())
            );
        }
    }

    #[test]
    fn syntax_trailing_data_and_depth_stay_strict() {
        for text in ["", "[]{}", "[1,]", r#"{"x":1"#, r#"{"\ud800":1}"#] {
            assert_eq!(decode(text.as_bytes()).unwrap_err(), "ADAPTER_JSON");
        }
        let deep = format!("{}0{}", "[".repeat(130), "]".repeat(130));
        assert_eq!(decode(deep.as_bytes()).unwrap_err(), "ADAPTER_JSON");
    }
}
