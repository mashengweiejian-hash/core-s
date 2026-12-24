//! Opt-in, process-local telemetry. Never inserted into a receipt, a
//! counterexample, a child environment, or the public protocol.
use super::*;
use std::cell::Cell;

#[derive(Clone, Copy, Debug, PartialEq)]
pub(super) enum Phase {
    Handshake,
    Response,
    Shutdown,
}

#[derive(Clone, Copy, Default)]
struct Stats {
    handshake: Duration,
    responses: u64,
    total: Duration,
    longest: Duration,
    shutdown: Duration,
    failed: Option<Phase>,
    timeout: bool,
    budget: bool,
}
pub(super) struct Timing {
    spawn: Duration,
    stats: Cell<Stats>,
}
impl Timing {
    pub(super) fn new(spawn: Duration) -> Self {
        Self {
            spawn,
            stats: Cell::default(),
        }
    }
    pub(super) fn observe(
        &self,
        phase: Phase,
        elapsed: Duration,
        budget: bool,
        error: Option<&str>,
    ) {
        let mut s = self.stats.get();
        match phase {
            Phase::Handshake => s.handshake = elapsed,
            Phase::Response => {
                s.responses += 1;
                s.total += elapsed;
                s.longest = s.longest.max(elapsed);
            }
            Phase::Shutdown => s.shutdown = elapsed,
        }
        if error.is_some() && s.failed.is_none() {
            s.failed = Some(phase);
            s.timeout = error == Some("VERIFY_TIMEOUT");
            s.budget = s.timeout && budget;
        }
        self.stats.set(s);
    }
}
impl Drop for Timing {
    fn drop(&mut self) {
        if std::env::var_os("CORE_VERIFY_TIMING").as_deref() != Some(std::ffi::OsStr::new("1")) {
            return;
        }
        let s = self.stats.get();
        let _=writeln!(std::io::stderr().lock(),
            "core-verify spawn_us={} handshake_us={} responses={} response_us={} max_response_us={} shutdown_us={} failed={:?} timeout={} total_budget={}",
            self.spawn.as_micros(),s.handshake.as_micros(),s.responses,s.total.as_micros(),
            s.longest.as_micros(),s.shutdown.as_micros(),s.failed,s.timeout,s.budget);
    }
}

#[test]
fn first_failure_is_retained_without_payload() {
    for phase in [Phase::Handshake, Phase::Response, Phase::Shutdown] {
        let time = Timing::new(Duration::ZERO);
        time.observe(Phase::Response, Duration::from_micros(8), false, None);
        time.observe(
            phase,
            Duration::from_micros(5),
            phase == Phase::Response,
            Some("VERIFY_TIMEOUT"),
        );
        time.observe(Phase::Shutdown, Duration::ZERO, false, Some("ADAPTER_EXIT"));
        let s = time.stats.get();
        assert_eq!(s.failed, Some(phase));
        assert!(s.timeout);
        assert_eq!(s.budget, phase == Phase::Response);
        assert_eq!(s.longest.as_micros(), 8);
    }
}
