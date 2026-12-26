struct Step {}

impl Drop for Step {
    fn drop(&mut self) {}
}

struct Reserve {}

impl Drop for Reserve {
    fn drop(&mut self) {
        let _one = Box::new(1u8);
    }
}

struct Pair {
    z: Step,
    a: Reserve,
}

impl Drop for Pair {
    fn drop(&mut self) {}
}

#[core_contracts::contract(no_alloc, no_panic)]
pub fn run() {
    let mut slot: Pair;
    slot = Pair { a: Reserve {}, z: Step {} };
    slot = Pair { a: Reserve {}, z: Step {} };
    let _later = Step {};
}
