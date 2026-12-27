// Native canary for the isolated disposable editor profile only.
use std::io::{self, BufRead, Read, Write};

fn main() {
    let folder = std::path::PathBuf::from(std::env::var_os("CORE_G4").unwrap());
    std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(folder.join("launched"))
        .unwrap()
        .write_all(b"x")
        .unwrap();
    let mut stdin = io::stdin().lock();
    let mut header = String::new();
    stdin.read_line(&mut header).unwrap();
    let n: usize = header
        .trim()
        .strip_prefix("Content-Length: ")
        .unwrap()
        .parse()
        .unwrap();
    stdin.read_line(&mut header).unwrap();
    let mut request = vec![0; n];
    stdin.read_exact(&mut request).unwrap();
    assert!(String::from_utf8(request)
        .unwrap()
        .contains("\"method\":\"initialize\""));
    let wrong = r#"{"jsonrpc":"2.0","id":1,"result":{"serverInfo":{"name":"Core S","version":"0.0.0"},"capabilities":{}}}"#;
    print!("Content-Length: {}\r\n\r\n{}", wrong.len(), wrong);
    io::stdout().flush().unwrap();
    io::copy(&mut stdin, &mut io::sink()).unwrap();
}
