//! A line per sequence. The adapter starts from its initial state on every line.
use super::*;
mod frame;
mod timing;
pub(super) use frame::decode;
use std::{
    io::{BufRead, BufReader, Read, Write},
    process::{Child, Command, Stdio},
    sync::mpsc::{self, Receiver, Sender},
    thread,
    time::{Duration, Instant},
};
use timing::{Phase, Timing};

#[cfg(test)]
mod segmentation;

fn read_frame(out: &mut BufReader<impl Read>) -> Result<Value> {
    let mut bytes = vec![];
    out.take(131073)
        .read_until(b'\n', &mut bytes)
        .map_err(|_| "ADAPTER_READ")?;
    if bytes.len() > 131072 || !bytes.ends_with(b"\n") {
        return Err("ADAPTER_TRUNCATED");
    }
    let value = decode(&bytes)?;
    // Exactly one outstanding request. No next frame is due yet.
    if !out.buffer().is_empty() {
        return Err("ADAPTER_EXTRA_OUTPUT");
    }
    Ok(value)
}

pub struct Worker {
    timing: Timing,
    child: Child,
    tx: Sender<String>,
    rx: Receiver<Result<Value>>,
    eof: Receiver<Result<()>>,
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
        let spawn = Instant::now();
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
        let (finished, eof) = mpsc::channel();
        thread::spawn(move || {
            if responses.send(read_frame(&mut output)).is_err() {
                return;
            }
            for line in requests {
                if writeln!(input, "{line}")
                    .and_then(|_| input.flush())
                    .is_err()
                {
                    return;
                }
                if responses.send(read_frame(&mut output)).is_err() {
                    return;
                }
            }
            // The adapter may wait for stdin EOF before closing stdout. Keep the
            // original reader alive to catch read-ahead and delayed suffixes.
            drop(input);
            let result = match output.fill_buf() {
                Ok([]) => Ok(()),
                Ok(_) => Err("ADAPTER_EXTRA_OUTPUT"),
                Err(_) => Err("ADAPTER_READ"),
            };
            let _ = finished.send(result);
        });
        let end = Instant::now() + Duration::from_secs(60);
        let worker = Self {
            timing: Timing::new(spawn.elapsed()),
            child,
            tx,
            rx,
            eof,
            end: deadline.map_or(end, |d| d.min(end)),
            deadline,
        };
        let raw = worker.receive(Phase::Handshake)?;
        if raw["protocol"] != (if invariant { 2 } else { 1 })
            || raw.get("invariant").is_some() != invariant
        {
            return Err("ADAPTER_MODE");
        }
        let domain = serde_json::from_value(raw).map_err(|_| "ADAPTER_DOMAIN")?;
        Ok((worker, domain))
    }
    fn receive(&self, phase: Phase) -> Result<Value> {
        let start = Instant::now();
        let remaining = self.end.saturating_duration_since(start);
        let cap = Duration::from_secs(3);
        let result = if remaining.is_zero() {
            Err("VERIFY_TIMEOUT")
        } else {
            wait(&self.rx, remaining.min(cap))
        };
        self.timing.observe(
            phase,
            start.elapsed(),
            remaining < cap,
            result.as_ref().err().copied(),
        );
        result
    }
    pub fn run(&self, seq: &Sequence) -> Result<Value> {
        self.tx.send(wire(seq)).map_err(|_| "ADAPTER_EXIT")?;
        self.receive(Phase::Response)
    }
    pub fn finish(mut self) -> Result<()> {
        let start = Instant::now();
        let result = self.shutdown();
        self.timing.observe(
            Phase::Shutdown,
            start.elapsed(),
            false,
            result.as_ref().err().copied(),
        );
        result
    }
    fn shutdown(&mut self) -> Result<()> {
        // EOF and process exit share the original single shutdown deadline.
        let end = Instant::now() + Duration::from_secs(3);
        let end = self.deadline.map_or(end, |d| d.min(end));
        let (dummy, _) = mpsc::channel();
        self.tx = dummy;
        wait(&self.eof, end.saturating_duration_since(Instant::now()))?;
        while Instant::now() < end {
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

fn wait<T>(rx: &Receiver<Result<T>>, timeout: Duration) -> Result<T> {
    rx.recv_timeout(timeout).map_err(|e| match e {
        mpsc::RecvTimeoutError::Timeout => "VERIFY_TIMEOUT",
        mpsc::RecvTimeoutError::Disconnected => "ADAPTER_EXIT",
    })?
}

impl Drop for Worker {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}
