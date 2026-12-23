//! Local, external timing witness. Cargo receives the original arguments unchanged.
use std::{
    env,
    fs::OpenOptions,
    io::Write,
    process::{exit, Command},
    time::Instant,
};
fn main() {
    let args: Vec<_> = env::args_os().skip(1).collect();
    let mut cmd = Command::new(env::var_os("REAL_CARGO").unwrap());
    cmd.args(&args);
    if !args
        .iter()
        .any(|s| s.to_string_lossy().contains(".core-preview-"))
        || !matches!(args[0].to_str(), Some("test" | "check"))
    {
        exit(cmd.status().unwrap().code().unwrap_or(1));
    }
    let t = Instant::now();
    let out = cmd.output().unwrap();
    let mut f = OpenOptions::new()
        .create(true)
        .append(true)
        .open(env::var_os("PHASE_FILE").unwrap())
        .unwrap();
    writeln!(
        f,
        "@{} {}",
        args[0].to_str().unwrap(),
        t.elapsed().as_micros()
    )
    .unwrap();
    f.write_all(&out.stdout).unwrap();
    std::io::stdout().write_all(&out.stdout).unwrap();
    std::io::stderr().write_all(&out.stderr).unwrap();
    exit(out.status.code().unwrap_or(1))
}
