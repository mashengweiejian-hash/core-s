use collections::{queue::Queue, ring_buffer::RingBuffer as Upstream};

fn main() {
    let mut checked = 0;
    for head in 0..8 {
        for n in 0..8 {
            let mut memory = [0u8; 8];
            let mut reference = Upstream::new(&mut memory);
            let mut q = RingBuffer { ring: [0; 8], head, tail: head };
            for _ in 0..head {
                assert!(reference.enqueue(99));
                assert_eq!(reference.dequeue(), Some(99));
            }
            for byte in 1..=n {
                assert!(reference.enqueue(byte));
                assert!(enqueue(&mut q, byte));
            }
            assert_eq!(has_elements(q.head, q.tail), reference.has_elements());
            assert_eq!(enqueue(&mut q, 42), reference.enqueue(42));
            while let Some(byte) = reference.dequeue() {
                assert_eq!(front(&q, 0, 0), byte);
                q.head = (q.head + 1) & 7;
            }
            assert_eq!(q.head, q.tail);
            checked += 1;
        }
    }
    println!("{checked}");
}
