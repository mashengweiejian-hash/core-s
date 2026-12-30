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
    // All required capabilities are present. The old CLI version alone must fail.
    let wrong = r#"{"jsonrpc":"2.0","id":1,"result":{"serverInfo":{"name":"Core S","version":"0.8.0"},"capabilities":{"positionEncoding":"utf-16","hoverProvider":true,"textDocumentSync":{"change":1,"openClose":true,"save":{"includeText":true}},"workspace":{"workspaceFolders":{"supported":true,"changeNotifications":true}},"experimental":{"core":{"revision":true,"trust":"core/requestTrust","status":"core/status","witness":"core/witness","impact":"core/impact","receipts":"core.agent.v3","rules":["v0.8","v1.0"],"library":true,"targets":["aarch64-unknown-none","x86_64-unknown-none","aarch64-unknown-none-softfloat"]}}}}}"#;
    print!("Content-Length: {}\r\n\r\n{}", wrong.len(), wrong);
    io::stdout().flush().unwrap();
    io::copy(&mut stdin, &mut io::sink()).unwrap();
}
