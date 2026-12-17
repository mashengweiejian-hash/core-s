//! Per-snapshot native channel for both cargo check and the L2 build.
#[cfg(unix)]
mod unix;
#[cfg(unix)]
pub use unix::Channel;
#[cfg(windows)]
mod windows;
#[cfg(windows)]
pub use windows::{compiler, dispatch, Channel};

#[cfg(not(any(unix, windows)))]
pub struct Channel;
#[cfg(not(any(unix, windows)))]
impl Channel {
    pub fn open(_: &std::path::Path, _: &str) -> crate::Result<Self> {
        Err(crate::Error::Blocked("NATIVE_CHANNEL_UNSUPPORTED"))
    }
    pub fn configure(&self, _: &mut std::process::Command) {}
}
