struct Step {}

impl Drop for Step {
    fn drop(&mut self) {}
}

struct Fuse {}

impl Drop for Fuse {
    fn drop(&mut self) {
        panic!("fuse");
    }
}

#[core_contracts::contract(no_panic)]
pub fn run() {
    for i in 0usize..3usize {
        if i == 0 {
            let _first = Step {};
            continue;
        }
        let _second = Fuse {};
        break;
    }
}
