//! A line per sequence. The adapter starts from its initial state on every line.
use super::*;
use std::{
    io::{BufRead, BufReader, Read, Write},
    process::{Child, Command, Stdio},
    sync::mpsc::{self, Receiver, Sender},
    thread,
    time::{Duration, Instant},
};

pub struct Worker {
    child: Child,
    tx: Sender<String>,
    rx: Receiver<Result<Value>>,
    end: Instant,
    deadline: Option<Instant>,
}
impl Worker {
    pub fn start(
        bin: &Path,
        dir: &Path,
        deadline: Option<Instant>,
        invariant: bool,
    ) -> Result<(Self, Domain)> {
        let mut child = Command::new(bin)
            .current_dir(dir)
            .arg(if invariant {
                "--core-verify-v2"
            } else {
                "--core-verify-v1"
            })
            .env_clear()
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|_| "ADAPTER_START")?;
        let mut input = child.stdin.take().unwrap();
        let mut output = BufReader::new(child.stdout.take().unwrap());
        let (tx, requests) = mpsc::channel::<String>();
        let (responses, rx) = mpsc::channel();
        thread::spawn(move || {
            let read = |out: &mut BufReader<_>| -> Result<Value> {
                let mut bytes = vec![];
                out.take(131073)
                    .read_until(b'\n', &mut bytes)
                    .map_err(|_| "ADAPTER_READ")?;
                if bytes.len() > 131072 || !bytes.ends_with(b"\n") {
                    return Err("ADAPTER_TRUNCATED");
                }
                serde_json::from_slice(&bytes).map_err(|_| "ADAPTER_JSON")
            };
            if responses.send(read(&mut output)).is_err() {
                return;
            }
            for line in requests {
                if writeln!(input, "{line}")
                    .and_then(|_| input.flush())
                    .is_err()
                {
                    break;
                }
                if responses.send(read(&mut output)).is_err() {
                    break;
                }
            }
        });
        let end = Instant::now() + Duration::from_secs(60);
        let worker = Self {
            child,
            tx,
            rx,
            end: deadline.map_or(end, |d| d.min(end)),
            deadline,
        };
        let raw = worker.receive()?;
        if raw["protocol"] != (if invariant { 2 } else { 1 })
            || raw.get("invariant").is_some() != invariant
        {
            return Err("ADAPTER_MODE");
        }
        let domain = serde_json::from_value(raw).map_err(|_| "ADAPTER_DOMAIN")?;
        Ok((worker, domain))
    }
    fn receive(&self) -> Result<Value> {
        let remaining = self.end.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Err("VERIFY_TIMEOUT");
        }
        self.rx
            .recv_timeout(remaining.min(Duration::from_secs(3)))
            .map_err(|e| match e {
                mpsc::RecvTimeoutError::Timeout => "VERIFY_TIMEOUT",
                _ => "ADAPTER_EXIT",
            })?
    }
    pub fn run(&self, seq: &Sequence) -> Result<Value> {
        self.tx.send(wire(seq)).map_err(|_| "ADAPTER_EXIT")?;
        self.receive()
    }
    pub fn finish(mut self) -> Result<()> {
        let (dummy, _) = mpsc::channel();
        self.tx = dummy;
        let end = Instant::now() + Duration::from_secs(3);
        while Instant::now() < self.deadline.map_or(end, |d| d.min(end)) {
            if let Some(status) = self.child.try_wait().map_err(|_| "ADAPTER_EXIT")? {
                return if status.success() {
                    Ok(())
                } else {
                    Err("ADAPTER_EXIT")
                };
            }
            thread::sleep(Duration::from_millis(2));
        }
        Err("VERIFY_TIMEOUT")
    }
}
impl Drop for Worker {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}
