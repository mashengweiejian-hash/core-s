//! Admit one bounded file frame. Rejected frames never advance the session.
use leases::FileLoan;
use leases::LinkLoan;
use leases::Plan;
pub struct Limits {
    pub frames: u8,
    pub size: usize,
}
pub struct Progress {
    pub accepted: u8,
}
pub struct Session {
    pub limits: Limits,
    pub progress: Progress,
}

pub fn new_session(frames: u8, size: usize) -> Session {
    Session {
        limits: Limits { frames, size },
        progress: Progress { accepted: 0 },
    }
}
#[core_contracts::contract(no_alloc, no_panic)]
pub fn frame_size(size: Option<u8>) -> Result<u8, u8> {
    size.ok_or(4)
        .and_then(|n| if n == 0 { Err(5) } else { Ok(n) })
}
#[core_contracts::contract(no_alloc, no_panic)]
pub fn scan(bytes: &[u8], limit: usize) -> Result<(), u8> {
    if bytes.len() > limit {
        return Err(2);
    }
    for &byte in bytes {
        if byte == 0 {
            return Err(3);
        }
    }
    Ok(())
}

#[core_contracts::entry(admit)]
#[core_contracts::contract(
    no_alloc,
    no_panic,
    must_consume(file),
    must_consume(link),
    ensures(on_err, unchanged(session))
)]
pub fn admit(
    session: &mut Session,
    plan: &mut Plan,
    file: FileLoan,
    link: LinkLoan,
    bytes: &[u8],
    cancel: bool,
) -> Result<(), u8> {
    let max_size = session.limits.size;
    if cancel {
        leases::release_link(link, plan);
        leases::release_file(file, plan);
        return Err(1);
    }
    let result = scan(bytes, max_size);
    leases::release_link(link, plan);
    leases::release_file(file, plan);
    match result {
        Ok(()) => (),
        Err(reason) => return Err(reason),
    }
    if session.progress.accepted >= session.limits.frames {
        return Err(6);
    }
    let count = session.progress.accepted;
    session.progress.accepted = count + 1;
    Ok(())
}

/// Detect a separator spanning two bytes. Optional host-side policy.
pub fn has_separator(bytes: &[u8]) -> bool {
    bytes.windows(2).any(|w| w == b"\r\n")
}
