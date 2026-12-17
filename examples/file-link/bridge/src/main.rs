//! Native owner, intentionally outside the L1 subset. Loopback only.
use std::fs::{File, OpenOptions};
use std::io::{self, Read, Seek, SeekFrom, Write};
use std::net::{TcpListener, TcpStream};
use std::path::PathBuf;
use std::time::Duration;

struct TempFile(PathBuf);
impl Drop for TempFile {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.0);
    }
}
struct Handles {
    source: Option<File>,
    sender: Option<TcpStream>,
    peer: TcpStream,
    temp: TempFile,
    events: Vec<&'static str>,
}
impl Handles {
    fn open(payload: &[u8]) -> io::Result<Self> {
        use std::sync::atomic::{AtomicU64, Ordering};
        static ID: AtomicU64 = AtomicU64::new(0);
        let path = std::env::temp_dir().join(format!(
            "frame-{}-{}",
            std::process::id(),
            ID.fetch_add(1, Ordering::Relaxed)
        ));
        let mut f = OpenOptions::new()
            .read(true)
            .write(true)
            .create_new(true)
            .open(&path)?;
        let temp = TempFile(path);
        f.try_lock()?;
        f.write_all(payload)?;
        f.seek(SeekFrom::Start(0))?;
        let listener = TcpListener::bind(("127.0.0.1", 0))?;
        let timeout = Duration::from_secs(3);
        let tx = TcpStream::connect_timeout(&listener.local_addr()?, timeout)?;
        tx.set_write_timeout(Some(timeout))?;
        let (rx, remote) = listener.accept()?;
        if remote != tx.local_addr()? {
            return Err(io::Error::other("unexpected peer"));
        }
        rx.set_read_timeout(Some(timeout))?;
        Ok(Self {
            source: Some(f),
            sender: Some(tx),
            peer: rx,
            temp,
            events: vec!["open-file", "open-link"],
        })
    }
    fn release(&mut self, plan: &leases::Plan) -> io::Result<Vec<u8>> {
        let mut delivered = Vec::new();
        for step in [plan.first, plan.second, plan.extra] {
            match step {
                1 if self.source.is_some() && self.sender.is_some() => {
                    drop(self.sender.take());
                    self.peer.read_to_end(&mut delivered)?;
                    self.events.push("peer-eof");
                }
                2 if self.sender.is_none() && self.source.is_some() => {
                    drop(self.source.take());
                    let probe = File::open(&self.temp.0)?;
                    probe.try_lock()?;
                    self.events.push("file-unlocked");
                }
                0 if self.source.is_none() && self.sender.is_none() => (),
                _ => return Err(io::Error::other("invalid close order or duplicate")),
            }
        }
        Ok(delivered)
    }
}
fn process(session: &mut transfer::Session, payload: &[u8], cancel: bool) -> io::Result<u8> {
    let mut h = Handles::open(payload)?;
    let mut buffer = Vec::new();
    h.source.as_mut().unwrap().read_to_end(&mut buffer)?;
    let probe = File::open(&h.temp.0)?;
    assert!(matches!(
        probe.try_lock(),
        Err(std::fs::TryLockError::WouldBlock)
    ));
    let mut plan = leases::fresh();
    let cancelled = cancel || transfer::has_separator(&buffer);
    h.events.push("borrow");
    let admitted = transfer::admit(
        session,
        &mut plan,
        leases::borrow_file(),
        leases::borrow_link(),
        &buffer,
        cancelled,
    );
    if admitted.is_ok() {
        h.sender.as_mut().unwrap().write_all(&buffer)?;
    }
    h.events.push("return");
    let seen = h.release(&plan)?;
    assert_eq!(seen, if admitted.is_ok() { payload } else { &[] });
    assert_eq!(
        h.events,
        [
            "open-file",
            "open-link",
            "borrow",
            "return",
            "peer-eof",
            "file-unlocked"
        ]
    );
    let code = admitted.err().unwrap_or(0);
    println!("code={code} sent={} events={:?}", seen.len(), h.events);
    Ok(code)
}
fn main() -> io::Result<()> {
    let size = transfer::frame_size(Some(4)).unwrap();
    let mut session = transfer::new_session(2, size.into());
    for (payload, cancel, expected) in [
        (b"abc".as_slice(), false, 0),
        (b"pause", true, 1),
        (b"bad\0", false, 3),
        (b"oversize", false, 2),
        (b"\r\n", false, 1),
        (b"x", false, 0),
        (b"full", false, 6),
    ] {
        assert_eq!(process(&mut session, payload, cancel)?, expected);
    }
    assert_eq!(session.progress.accepted, 2);
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn real_io() {
        main().unwrap();
    }
    #[test]
    fn invalid_schedules() {
        for steps in [[2, 1, 0], [1, 2, 2], [1, 0, 0]] {
            let mut h = Handles::open(b"data").unwrap();
            let plan = leases::Plan {
                first: steps[0],
                second: steps[1],
                extra: steps[2],
            };
            assert!(h.release(&plan).is_err());
        }
    }
}
