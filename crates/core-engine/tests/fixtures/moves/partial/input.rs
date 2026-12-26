struct Step {}

impl Drop for Step {
    fn drop(&mut self) {}
}

struct Pair {
    left: Step,
    right: Step,
}

#[core_contracts::contract(no_panic)]
pub fn run() {
    let pair = Pair { left: Step {}, right: Step {} };
    let _moved = pair.left;
}
