//! Test-only rustc front door. Forward all arguments and keep only crate identities.
use std::{env, fs::OpenOptions, io::Write, process::Command, time::SystemTime};

fn main() {
    let args: Vec<_> = env::args_os().skip(1).collect();
    if let Some(i) = args.iter().position(|a| a == "--crate-name") {
        let stamp = SystemTime::now()
            .duration_since(SystemTime::UNIX_EPOCH)
            .unwrap()
            .as_micros();
        let msg = format!("{} {}\n", stamp, args[i + 1].to_string_lossy());
        OpenOptions::new()
            .create(true)
            .append(true)
            .open(env::var_os("M1_LOG").unwrap())
            .unwrap()
            .write_all(msg.as_bytes())
            .unwrap();
    }
    let mut cmd = Command::new(env::var_os("M1_COMPILER").unwrap());
    cmd.args(args);
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        panic!("{}", cmd.exec());
    }
    #[cfg(windows)]
    std::process::exit(cmd.status().unwrap().code().unwrap_or(1));
}
