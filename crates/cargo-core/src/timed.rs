//! Preview subprocesses have a wall deadline. Ordinary Cargo paths use the
//! original Command::output. Never expose child stderr on a timeout.
use crate::options::Options;
use std::{
    io::{self, Read},
    process::{Command, Output, Stdio},
    thread,
    time::{Duration, Instant},
};

fn drain(mut pipe: impl Read + Send + 'static) -> thread::JoinHandle<io::Result<Vec<u8>>> {
    thread::spawn(move || {
        let mut bytes = vec![];
        pipe.read_to_end(&mut bytes)?;
        Ok(bytes)
    })
}

pub fn output(mut cmd: Command, o: &Options) -> io::Result<Output> {
    let Some(deadline) = o.deadline else {
        return cmd.output();
    };
    if Instant::now() >= deadline {
        return Err(io::ErrorKind::TimedOut.into());
    }
    if let Some(dir) = &o.preview_target {
        cmd.env("CARGO_TARGET_DIR", dir);
    }
    let mut child = cmd
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()?;
    let out = drain(child.stdout.take().unwrap());
    let err = drain(child.stderr.take().unwrap());
    loop {
        if Instant::now() >= deadline {
            let _ = child.kill();
            let _ = child.wait();
            return Err(io::ErrorKind::TimedOut.into());
        }
        if let Some(status) = child.try_wait()? {
            if out.is_finished() && err.is_finished() {
                return Ok(Output {
                    status,
                    stdout: out.join().unwrap()?,
                    stderr: err.join().unwrap()?,
                });
            }
        }
        thread::sleep(Duration::from_millis(5));
    }
}
