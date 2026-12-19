//! External barrier at the first preview metadata bind. Does not modify the invocation.
use std::{
    env, fs,
    path::PathBuf,
    process::Command,
    time::{Duration, Instant},
};
fn main() {
    let args: Vec<_> = env::args_os().skip(1).collect();
    if env::var_os("BASE_CARGO").is_none() {
        std::process::exit(
            Command::new(&args[0])
                .args(&args[1..])
                .status()
                .unwrap()
                .code()
                .unwrap_or(1),
        );
    }
    let dir = PathBuf::from(env::var_os("BARRIER").unwrap());
    let preview = args
        .iter()
        .any(|a| a.to_string_lossy().contains(".core-preview-"))
        || env::current_dir()
            .unwrap()
            .to_string_lossy()
            .contains(".core-preview-");
    let final_bind = !preview && args[0] == "metadata" && dir.join("arrived").is_file();
    if preview || final_bind {
        let (request, ack) = if preview {
            ("arrived", "ack")
        } else {
            ("done", "allow")
        };
        fs::write(dir.join(request), b"").unwrap();
        let t = Instant::now();
        while !dir.join(ack).is_file() {
            assert!(t.elapsed() < Duration::from_secs(25));
            std::thread::sleep(Duration::from_millis(5));
        }
    }
    let mut c = Command::new(env::var_os("BASE_CARGO").unwrap());
    c.args(args);
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        panic!("{}", c.exec());
    }
    #[cfg(windows)]
    std::process::exit(c.status().unwrap().code().unwrap_or(1));
}
