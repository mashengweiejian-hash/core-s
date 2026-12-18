//! Count actual Cargo invocations without reading private command lines.
use std::{env, fs::OpenOptions, io::Write, process::Command};

fn main() {
    let args = env::args_os().skip(1).collect::<Vec<_>>();
    let command = args[0].to_str().unwrap();
    if matches!(command, "check" | "test") {
        let trial = args.iter().any(|a| a == "--target-dir");
        let mut log = OpenOptions::new()
            .append(true)
            .create(true)
            .open(env::var_os("AUDIT_FILE").unwrap())
            .unwrap();
        writeln!(log, "{command} {trial}").unwrap();
        if trial {
            if let Some(path) = env::var_os("AUDIT_CHANGE") {
                writeln!(
                    OpenOptions::new().append(true).open(path).unwrap(),
                    "// concurrently edited"
                )
                .unwrap();
            }
        }
    }
    let status = Command::new(env::var_os("AUDIT_CARGO").unwrap())
        .args(args)
        .status()
        .unwrap();
    std::process::exit(status.code().unwrap_or(1));
}
