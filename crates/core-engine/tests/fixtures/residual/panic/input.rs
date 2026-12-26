#[core_contracts::contract(no_alloc, no_panic)]
pub fn run(xs: &[u8]) -> bool {
    let mut it = xs.iter();
    let done = it.try_fold(0u8, |a, x| if *x == 0 { Err(a) } else { Ok(*x) });
    if done.is_err() {
        if it.next().is_some() {
            panic!("suffix");
        }
    }
    false
}
