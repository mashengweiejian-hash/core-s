// Isolated executable controls for PLAN §4. No analyzer, no Cargo, no inputs.
use std::cell::Cell;
use std::fmt;
use std::io;
use std::panic::{self, AssertUnwindSafe};

#[cfg(not(panic = "unwind"))]
compile_error!("the negative controls require an unwinding research binary");

// Count callback entry, substituting a cheap partial read for the cycle walk.
#[inline(never)]
fn ranges<'a>(p: &'a [usize], hits: &'a Cell<usize>) -> impl Iterator<Item = usize> + 'a {
    (0..p.len()).filter_map(move |i| {
        hits.set(hits.get() + 1);
        p.get(i).copied().filter(|&value| value != 0)
    })
}

#[inline(never)]
fn pairs<'a>(
    edges: &'a [usize],
    hits: &'a Cell<usize>,
) -> impl Iterator<Item = (usize, usize)> + 'a {
    edges.chunks_exact(2).filter_map(move |pair| {
        hits.set(hits.get() + 1);
        pair.first().copied().zip(pair.get(1).copied())
    })
}

// Reduced ICU analogue, native u32 in place of the encoded storage layer.
// The odd-length control deliberately violates the real constructor's domain.
#[inline(never)]
fn chars<'a>(bounds: &'a [u32], hits: &'a Cell<usize>) -> impl Iterator<Item = char> + 'a {
    bounds
        .chunks(2)
        .flat_map(move |pair| {
            hits.set(hits.get() + 1);
            pair[0]..pair[1]
        })
        .filter_map(char::from_u32)
}

fn expect_panic(run: impl FnOnce()) {
    // Only this single-threaded program suppresses the expected panic's path.
    let previous = panic::take_hook();
    panic::set_hook(Box::new(|_| {}));
    let result = panic::catch_unwind(AssertUnwindSafe(run));
    panic::set_hook(previous);
    assert!(result.is_err(), "missing negative control");
}

struct Capture<'a>(&'a Cell<usize>);

impl Drop for Capture<'_> {
    fn drop(&mut self) {
        self.0.set(self.0.get() + 1);
    }
}

fn controls() -> [usize; 3] {
    let hits = Cell::new(0);
    drop(ranges(&[1], &hits));
    drop(pairs(&[1, 2], &hits));
    drop(chars(&[65, 66], &hits));
    assert_eq!(ranges(&[], &hits).next(), None);
    assert_eq!(pairs(&[1], &hits).next(), None);
    assert_eq!(chars(&[], &hits).next(), None);
    assert_eq!(hits.get(), 0);

    let mut first = ranges(&[0, 3, 5], &hits);
    assert_eq!(first.next(), Some(3));
    let range_calls = hits.replace(0);
    assert_eq!(range_calls, 2);
    let mut second = pairs(&[2, 4, 7], &hits);
    assert_eq!(second.next(), Some((2, 4)));
    assert_eq!(second.next(), None);
    let pair_calls = hits.replace(0);
    assert_eq!(pair_calls, 1);
    let mut third = chars(&[0xd800, 0xd801, 65, 66], &hits);
    assert_eq!(third.next(), Some('A'));
    let chunk_calls = hits.replace(0);
    assert_eq!(chunk_calls, 2);

    // An unpolled callback is inert, but its owned capture still drops.
    let drops = Cell::new(0);
    let owned = Capture(&drops);
    let iter = (0..1).filter_map(move |_| -> Option<usize> {
        std::hint::black_box(&owned);
        panic!("deferred");
    });
    drop(iter);
    assert_eq!(drops.get(), 1);
    expect_panic(|| {
        let _ = (0..1).filter_map(|_| -> Option<usize> { panic!("deferred") }).next();
    });

    expect_panic(|| {
        let width = std::hint::black_box(0);
        let _ = [0u8].chunks_exact(width);
    });
    let mut bad = chars(&[65, 66, 90], &hits);
    assert_eq!(hits.get(), 0);
    assert_eq!(bad.next(), Some('A'));
    assert_eq!(hits.get(), 1);
    expect_panic(|| {
        let _ = bad.next();
    });
    assert_eq!(hits.get(), 2);
    [range_calls, pair_calls, chunk_calls]
}

#[derive(Debug)]
struct Payload;

impl fmt::Display for Payload {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("research payload")
    }
}

impl std::error::Error for Payload {}

static DROPS: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);

impl Drop for Payload {
    fn drop(&mut self) {
        DROPS.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
        panic!("custom error drop");
    }
}

fn main() {
    let [ranges, pairs, chunks] = controls();
    // Construct outside the catch boundary. Only destruction may satisfy it.
    let err = io::Error::other(Payload);
    assert!(err.get_ref().unwrap().is::<Payload>());
    assert_eq!(DROPS.load(std::sync::atomic::Ordering::SeqCst), 0);
    expect_panic(|| drop(err));
    assert_eq!(DROPS.load(std::sync::atomic::Ordering::SeqCst), 1);
    println!(
        concat!(
            "{{\"scope\":\"research-only\",\"unpolled_calls\":0,",
            "\"first_range_calls\":{},\"pair_calls\":{},\"icu_chunks\":{},",
            "\"capture_drops\":1,\"callback_panic\":true,\"zero_width_panic\":true,",
            "\"odd_tail_panic\":true,\"io_custom_panic\":true,\"payload_drops\":1,",
            "\"C\":0,\"S\":0}}"
        ),
        ranges, pairs, chunks
    );
}
