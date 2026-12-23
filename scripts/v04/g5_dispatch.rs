//! Restore the observer *after* Cargo dispatches the subcommand. Keep the real
//! executable, arguments, inherited streams and exit status on both sides.
use std::{env, process::Command};

fn main() {
    let mut cli = Command::new(env::var_os("G5_REAL_CLI").expect("missing candidate"));
    cli.args(env::args_os().skip(1))
        .env("CARGO", env::var_os("G5_TIMER").expect("missing timer"))
        .env_remove("G5_REAL_CLI")
        .env_remove("G5_TIMER");

    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        panic!("candidate dispatch failed: {}", cli.exec());
    }
    #[cfg(windows)]
    std::process::exit(
        cli.status()
            .expect("candidate dispatch failed")
            .code()
            .unwrap_or(3),
    );
}
