struct Step {}

impl Drop for Step {
    fn drop(&mut self) {}
}

#[core_contracts::contract(no_panic)]
pub fn run() {
    for i in 0usize..3usize {
        let _each = Step {};
        if i == 0 {
            continue;
        }
        break;
    }
}
