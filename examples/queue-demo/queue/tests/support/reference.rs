//! Test-side oracle. Independent of the production slot layout and transition code.
#[derive(Clone, Copy)]
enum Job {
    Waiting,
    Running(u8),
    Finished(u8),
    Returned(u8),
}
pub struct Model {
    jobs: [Job; 2],
    permits: [bool; 3],
}
impl Model {
    pub fn start() -> Self {
        Self {
            jobs: [Job::Waiting; 2],
            permits: [false; 3],
        }
    }
    fn transfer(&mut self, log: &mut Vec<u8>, take: bool, id: u8) {
        let entry = &mut self.permits[usize::from(id - 1)];
        assert_ne!(*entry, take, "illegal transfer");
        *entry = take;
        log.push(if take { 10 + id } else { 20 + id });
    }
    pub fn step(&mut self, op: usize, id: u8, x: u8) -> (u8, u8, [u8; 3], [u8; 9]) {
        let mut log = Vec::new();
        let i = if op == 0 {
            self.jobs
                .iter()
                .position(|j| matches!(j, Job::Waiting))
                .unwrap_or(1)
        } else {
            usize::from(id - 1)
        };
        let job = i as u8 + 1;
        if op == 2 {
            self.transfer(&mut log, true, 3);
            self.transfer(&mut log, false, 3);
        }
        let code = match (op, self.jobs[i]) {
            (0, Job::Waiting) if self.permits[0] || self.permits[1] => 3,
            (0, Job::Waiting) => {
                self.transfer(&mut log, true, job);
                self.jobs[i] = Job::Running(x);
                0
            }
            (1 | 2, Job::Running(_)) if x != job => 2,
            (3, Job::Running(d)) if x < d => 4,
            (1..=3, Job::Running(d)) => {
                self.transfer(&mut log, false, job);
                self.jobs[i] = if op == 1 {
                    Job::Finished(d)
                } else {
                    Job::Returned(d)
                };
                0
            }
            _ => 1,
        };
        assert!(!self.permits[2]);
        let mut state = [0; 9];
        for (k, task) in self.jobs.iter().enumerate() {
            let ident = k as u8 + 1;
            let (s, v, d) = match task {
                Job::Waiting => (0, 0, 0),
                Job::Running(d) => (1, ident, *d),
                Job::Finished(d) => (2, ident, *d),
                Job::Returned(d) => (3, ident, *d),
            };
            assert_eq!(self.permits[k], s == 1);
            if self.permits[k] {
                assert_eq!(state[8], 0);
                state[8] = ident;
            }
            state[k * 4..k * 4 + 4].copy_from_slice(&[ident, s, v, d]);
        }
        let mut events = [0; 3];
        events[3 - log.len()..].copy_from_slice(&log);
        (job, code, events, state)
    }
}
