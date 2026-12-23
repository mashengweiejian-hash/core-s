//! Exercise the production frame decoder with the same bytes and different
//! read boundaries. The pipe carries no write-boundary information.
use super::read_frame;
use serde_json::{json, Value};
use std::io::{BufReader, Read};

fn probe(invariant: bool, after_header: bool) {
    let mut header = json!({"protocol": if invariant {2} else {1},
        "ops":[{"symbol":"meter::spend","args":[[0,1,2,4]]}]});
    let mut row = json!({"op":0,"before":{"meter":3},"after":{"meter":3},
        "actual":{"code":0}});
    if invariant {
        header["invariant"] = json!({"reset":{"meter":3},"rules":[]});
        row["args"] = json!([0]);
        row["events"] = json!([]);
    } else {
        row["expected"] = json!({"code":0});
    }
    let reply = Value::Array(vec![row]);
    let first = if after_header { &header } else { &reply };
    let line = format!("{first}\n");
    let following = format!("[{reply}\n");

    // Each slice serves one chunk. Both chunks fit in a single reader buffer.
    let bytes = format!("{line}{following}");
    let (same_read, rest) = bytes.as_bytes().split_at(line.len() + 1);
    let mut together = BufReader::new(same_read.chain(rest));
    assert_eq!(read_frame(&mut together), Err("ADAPTER_EXTRA_OUTPUT"));
    assert_eq!(together.buffer(), b"[");

    let (first_read, rest) = bytes.as_bytes().split_at(line.len());
    let mut apart = BufReader::new(first_read.chain(rest));
    assert_eq!(read_frame(&mut apart).unwrap(), *first);
    assert!(apart.buffer().is_empty());
    assert_eq!(read_frame(&mut apart), Err("ADAPTER_JSON"));

    let valid = format!("{reply}\n");
    let mut clean = BufReader::new(first_read.chain(valid.as_bytes()));
    assert_eq!(read_frame(&mut clean).unwrap(), *first);
    assert_eq!(read_frame(&mut clean).unwrap(), reply);
}

#[test]
fn header_extra_v1() {
    probe(false, true);
}
#[test]
fn header_extra_v2() {
    probe(true, true);
}
#[test]
fn reply_extra_v1() {
    probe(false, false);
}
#[test]
fn reply_extra_v2() {
    probe(true, false);
}
