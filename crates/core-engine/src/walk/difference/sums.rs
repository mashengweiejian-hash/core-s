//! Path-local mathematical sums. A tuple (a, b, z) always denotes a+b=z.
//! Coordinates are immutable. Neither operand is a fixed offset in general.
use super::{Domain, Limit, Point};

const ZERO: Point = Point {
    index: 0,
    offset: 0,
};
const MAX_SUMS: usize = 24;
const MAX_PASSES: usize = 16;

#[derive(Clone, Copy)]
pub(super) struct Sum(Point, Point, Point);

impl Domain {
    // For a closed difference graph all lower bounds are simultaneously
    // feasible. Additional sum equations must hold for the very same point.
    pub(in crate::walk) fn minimum_satisfies_sums(&self) -> bool {
        let value = |p: Point| self.range(p, ZERO).0;
        self.sums
            .iter()
            .all(|&Sum(a, b, z)| value(a) + value(b) == value(z))
    }

    pub(in crate::walk) fn sum(&mut self, a: Point, b: Point, z: Point) -> Limit {
        if self.sums.len() >= MAX_SUMS {
            return Err("DYNAMIC_LIMIT");
        }
        self.sums.push(Sum(a, b, z));
        self.close_sums()
    }

    // Equality of differences, *not* equality of either pair of terms.
    // Example: z-a=b-0 narrows both z-a and b. A negative b stays negative.
    fn equal_ranges(&mut self, a: Point, b: Point, c: Point, d: Point) -> Limit {
        let (l, h) = self.range(a, b);
        let (x, y) = self.range(c, d);
        let range = (l.max(x), h.min(y));
        self.restrict(a, b, range)?;
        self.restrict(c, d, range)
    }
    pub(in crate::walk) fn restrict(
        &mut self,
        a: Point,
        b: Point,
        (lo, hi): (i128, i128),
    ) -> Limit {
        if lo > hi {
            return Err("INFEASIBLE_BOUND");
        }
        self.tighten(a.index, b.index, hi - a.offset + b.offset)?;
        self.tighten(b.index, a.index, a.offset - b.offset - lo)
    }
    pub(in crate::walk) fn close_sums(&mut self) -> Limit {
        if self.sums.is_empty() {
            return Ok(());
        }
        for _ in 0..MAX_PASSES {
            let start = self.revisions;
            for i in 0..self.sums.len() {
                let Sum(a, b, z) = self.sums[i];
                self.equal_ranges(z, a, b, ZERO)?;
                self.equal_ranges(z, b, a, ZERO)?;
                // For z=a+b and w=c+d, z-w=(a-c)+(b-d). Cancel
                // a shared operand in either order. E.g. p+d=MAX and
                // x<=p imply x+d<=MAX. A copied operand can also match.
                for j in 0..i {
                    let Sum(c, d, w) = self.sums[j];
                    for (u, v) in [(a, b), (b, a)] {
                        for (s, t) in [(c, d), (d, c)] {
                            if self.range(v, t) == (0, 0) {
                                self.equal_ranges(z, w, u, s)?;
                            }
                        }
                    }
                    if self.range(z, w) == (0, 0) {
                        self.equal_ranges(a, c, d, b)?;
                        self.equal_ranges(a, d, c, b)?;
                    }
                }
            }
            if self.revisions == start {
                return Ok(());
            }
        }
        Err("DYNAMIC_LIMIT")
    }
}
