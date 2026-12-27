//! A check runs in a fresh copy of this executable. Nothing outside the
//! worker may start until its entire process tree is cancellable.
use std::{
    io::{self, Read, Write},
    process::{Child, Command, ExitStatus, Output, Stdio},
    sync::atomic::{AtomicBool, Ordering},
    thread,
    time::{Duration, Instant},
};

const WORKER: &str = "--core-session-worker";
const START: &[u8] = b"go";
const LIMIT: u64 = 32 * 1024 * 1024;
const DEADLINE: Duration = Duration::from_secs(180);
const POLL: Duration = Duration::from_millis(5);

// Transfer only bounded, proof-neutral observations through the private
// start pipe. Nothing is placed in the command line or Cargo environment.
const MAX_HINT: usize = 2048;
pub(crate) fn worker_init(args: &mut Vec<String>) -> Option<serde_json::Value> {
    if args.pop().as_deref() != Some(WORKER) {
        return None;
    }
    let mut gate = [0; 4];
    io::stdin().read_exact(&mut gate).ok()?;
    let len = u16::from_be_bytes([gate[2], gate[3]]) as usize;
    if &gate[..2] != START || len > MAX_HINT {
        return None;
    }
    let mut data = vec![0; len];
    io::stdin().read_exact(&mut data).ok()?;
    if !platform::watch_parent() {
        return None;
    }
    serde_json::from_slice(&data).ok()
}

fn bounded(reader: impl Read, max: u64) -> io::Result<Vec<u8>> {
    let mut bytes = Vec::new();
    reader.take(max + 1).read_to_end(&mut bytes)?;
    if bytes.len() as u64 > max {
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(bytes)
}

struct Worker {
    child: Child,
    #[cfg(windows)]
    job: std::os::windows::io::OwnedHandle,
}

impl Worker {
    fn monitor(
        &mut self,
        cancel: &AtomicBool,
        failed: &AtomicBool,
        start: Instant,
    ) -> io::Result<()> {
        loop {
            if cancel.load(Ordering::Acquire) {
                return Err(io::ErrorKind::Interrupted.into());
            }
            if failed.load(Ordering::Acquire) {
                return Err(io::ErrorKind::InvalidData.into());
            }
            if start.elapsed() >= DEADLINE {
                return Err(io::ErrorKind::TimedOut.into());
            }
            if self.exited()? {
                return Ok(());
            }
            thread::sleep(POLL);
        }
    }
}

/// Use a fresh Command for each worker. Only the private startup pipe is
/// inherited as stdin. Neither client input nor child stderr is forwarded.
pub(super) fn capture(
    cmd: &mut Command,
    cancel: &AtomicBool,
    prior: &serde_json::Value,
) -> io::Result<Output> {
    if cancel.load(Ordering::Acquire) {
        return Err(io::ErrorKind::Interrupted.into());
    }
    let start = Instant::now();
    let mut data = prior.to_string().into_bytes();
    if data.len() > MAX_HINT {
        data = b"null".to_vec();
    }
    let length = (data.len() as u16).to_be_bytes();
    cmd.arg(WORKER)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    let mut worker = Worker::spawn(cmd)?;
    let mut gate = worker.child.stdin.take().expect("piped stdin");
    let pipe = worker.child.stdout.take().expect("piped stdout");
    let failed = AtomicBool::new(false);
    thread::scope(|scope| {
        let reader = thread::Builder::new().spawn_scoped(scope, || {
            let result = bounded(pipe, LIMIT);
            failed.store(result.is_err(), Ordering::Release);
            result
        });
        // Always stop descendants and reap the leader before returning, even
        // on a pipe failure or if the drain thread could not be started.
        let outcome = if reader.is_err() || cancel.load(Ordering::Acquire) {
            Err(io::ErrorKind::Interrupted.into())
        } else {
            gate.write_all(START)
                .and_then(|_| gate.write_all(&length))
                .and_then(|_| gate.write_all(&data))
                .and_then(|_| worker.monitor(cancel, &failed, start))
        };
        let status = worker.finish();
        let bytes = reader?.join().map_err(|_| io::ErrorKind::Other)?;
        outcome?;
        Ok(Output {
            status: status?,
            stdout: bytes?,
            stderr: Vec::new(),
        })
    })
}

#[cfg(unix)]
mod platform {
    use super::*;
    use std::os::unix::process::CommandExt;

    pub(super) fn watch_parent() -> bool {
        let pid = std::process::id() as libc::pid_t;
        // SAFETY: only a leader of its own private group may start work.
        if pid <= 1 || unsafe { libc::getpgrp() } != pid {
            return false;
        }
        thread::Builder::new()
            .spawn(move || {
                // A killed server cannot perform normal cancellation. It is
                // the only writer. EOF (or invalid extra input) stops us.
                let _ = io::stdin().read_exact(&mut [0]);
                // SAFETY: the calling worker still owns this group number.
                unsafe { libc::kill(-pid, libc::SIGKILL) };
            })
            .is_ok()
    }

    impl Worker {
        pub(super) fn spawn(cmd: &mut Command) -> io::Result<Self> {
            Ok(Self {
                child: cmd.process_group(0).spawn()?,
            })
        }

        pub(super) fn exited(&mut self) -> io::Result<bool> {
            // WNOWAIT keeps the PID reserved until after group termination.
            // Child::try_wait would reap it and allow that number to be reused.
            // SAFETY: waitid writes to a properly sized and aligned siginfo_t;
            // the zeroed PID also covers no event on a nonblocking poll.
            unsafe {
                let mut info: libc::siginfo_t = std::mem::zeroed();
                let rc = libc::waitid(
                    libc::P_PID,
                    self.child.id(),
                    &mut info,
                    libc::WEXITED | libc::WNOHANG | libc::WNOWAIT,
                );
                if rc < 0 {
                    let err = io::Error::last_os_error();
                    if err.kind() != io::ErrorKind::Interrupted {
                        return Err(err);
                    }
                    return Ok(false);
                }
                Ok(info.si_pid() != 0)
            }
        }

        pub(super) fn finish(mut self) -> io::Result<ExitStatus> {
            let pid = self.child.id() as libc::pid_t;
            // SAFETY: this child is the leader and has not been reaped.
            if unsafe { libc::kill(-pid, libc::SIGKILL) } < 0 {
                let err = io::Error::last_os_error();
                // Darwin returns EPERM when the sole remaining member is a
                // zombie. Accept this only after proving exit, reaping that
                // PID and observing an empty group. Never signal a reused PID.
                #[cfg(target_os = "macos")]
                if err.raw_os_error() == Some(libc::EPERM) && self.exited().unwrap_or(false) {
                    let status = self.child.wait()?;
                    // SAFETY: signal zero only tests whether the group exists.
                    if unsafe { libc::kill(-pid, 0) } < 0
                        && io::Error::last_os_error().raw_os_error() == Some(libc::ESRCH)
                    {
                        return Ok(status);
                    }
                    return Err(err);
                }
                if err.raw_os_error() != Some(libc::ESRCH) {
                    let _ = self.child.kill();
                    let _ = self.child.wait();
                    return Err(err);
                }
            }
            self.child.wait()
        }
    }
}

#[cfg(windows)]
mod platform {
    use super::*;
    use std::{
        ffi::c_void,
        mem::size_of,
        os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle, RawHandle},
        ptr,
    };

    const EXTENDED_LIMITS: u32 = 9;
    const KILL_ON_JOB_CLOSE: u32 = 0x2000;

    // JOBOBJECT_EXTENDED_LIMIT_INFORMATION. Keep the basic limits nested
    // to preserve tail padding before IO_COUNTERS on both pointer widths.
    #[repr(C)]
    #[derive(Default)]
    struct Basic {
        time: [i64; 2],
        flags: u32,
        working_set: [usize; 2],
        active: u32,
        affinity: usize,
        priorities: [u32; 2],
    }

    #[repr(C)]
    #[derive(Default)]
    struct Limits {
        basic: Basic,
        counters: [u64; 6],
        memory: [usize; 4],
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn CreateJobObjectW(attrs: *const c_void, name: *const u16) -> RawHandle;
        fn SetInformationJobObject(
            job: RawHandle,
            kind: u32,
            data: *const Limits,
            size: u32,
        ) -> i32;
        fn AssignProcessToJobObject(job: RawHandle, child: RawHandle) -> i32;
        fn TerminateJobObject(job: RawHandle, code: u32) -> i32;
    }

    pub(super) fn watch_parent() -> bool {
        // The job handle is non-inheritable and owned only by the server.
        true
    }

    fn new_job() -> io::Result<OwnedHandle> {
        let limits = Limits {
            basic: Basic {
                flags: KILL_ON_JOB_CLOSE,
                ..Basic::default()
            },
            ..Limits::default()
        };
        // SAFETY: unnamed job, default security, one owning handle. The
        // synchronous kernel call borrows the repr(C) buffer for its size.
        unsafe {
            let h = CreateJobObjectW(ptr::null(), ptr::null());
            if h.is_null() {
                return Err(io::Error::last_os_error());
            }
            let job = OwnedHandle::from_raw_handle(h);
            if SetInformationJobObject(h, EXTENDED_LIMITS, &limits, size_of::<Limits>() as u32) == 0
            {
                return Err(io::Error::last_os_error());
            }
            Ok(job)
        }
    }

    impl Worker {
        pub(super) fn spawn(cmd: &mut Command) -> io::Result<Self> {
            let job = new_job()?;
            let mut child = cmd.spawn()?;
            // SAFETY: both handles remain owned during assignment. No worker
            // can start Cargo until the parent sends START after this returns.
            if unsafe { AssignProcessToJobObject(job.as_raw_handle(), child.as_raw_handle()) } == 0
            {
                let err = io::Error::last_os_error();
                let _ = child.kill();
                let _ = child.wait();
                return Err(err);
            }
            Ok(Self { child, job })
        }

        pub(super) fn exited(&mut self) -> io::Result<bool> {
            self.child.try_wait().map(|s| s.is_some())
        }

        pub(super) fn finish(mut self) -> io::Result<ExitStatus> {
            // SAFETY: only the private job is terminated. Dropping the last
            // handle also enforces cleanup on an unexpected server exit.
            if unsafe { TerminateJobObject(self.job.as_raw_handle(), 3) } == 0 {
                let err = io::Error::last_os_error();
                drop(self.job);
                let _ = self.child.wait();
                return Err(err);
            }
            self.child.wait()
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pre_cancelled_never_spawns() {
        let mut cmd = Command::new("");
        let err = capture(&mut cmd, &AtomicBool::new(true), &serde_json::Value::Null).unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::Interrupted);
        assert_eq!(cmd.get_args().count(), 0);
    }

    #[test]
    fn worker_reply_must_fit_in_full() {
        assert_eq!(bounded(&b"abc"[..], 3).unwrap(), b"abc");
        let err = bounded(&b"abcd"[..], 3).unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::InvalidData);
    }
}
