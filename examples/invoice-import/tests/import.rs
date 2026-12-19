use invoice_import::{decode, ledger, report};

#[test]
fn round_trip_and_reverse() {
    let row = r#"{"number":"INV-5","cents":275}"#;
    let mut b = ledger::Balance { cents: 500 };
    let i = decode::post(&mut b, row).unwrap();
    assert_eq!(b.cents, 225);
    assert_eq!(report::encode(&i).unwrap(), row);
    assert!(!ledger::covers(b.cents, i.cents));
    let batch = decode::read_batch(row).unwrap();
    assert_eq!(report::summarize(&batch), ["INV-5 fee=2"]);
    assert!(decode::post(&mut b, row).is_err());
    assert_eq!(b.cents, 225);
    ledger::reverse(&mut b, 275).unwrap();
    assert_eq!(b.cents, 500);
    assert_eq!(ledger::reverse(&mut b, u32::MAX), Err(2));
    assert_eq!(b.cents, 500);
}
