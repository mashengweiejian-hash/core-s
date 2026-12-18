//! Closed difference-bound matrix. d[i][j] bounds value(i) - value(j).
//! Index zero denotes the constant 0. Each named coordinate is immutable.
use std::cmp::Ordering;
use std::collections::BTreeMap;

mod sums;
const MAX_SYMBOLS: usize = 48;
type Limit = Result<(), &'static str>;

#[derive(Clone)]
pub(super) struct Domain {
    names: BTreeMap<String, usize>,
    d: Vec<Vec<i128>>,
    generation: usize,
    sums: Vec<sums::Sum>,
    revisions: usize,
}
impl Default for Domain {
    fn default() -> Self {
        Self {
            names: BTreeMap::new(),
            d: vec![vec![0]],
            generation: 0,
            sums: vec![],
            revisions: 0,
        }
    }
}

#[derive(Clone, Copy, Debug)]
pub(super) struct Point {
    pub index: usize,
    pub offset: i128,
}
impl Point {
    pub fn constant(offset: i128) -> Self {
        Self { index: 0, offset }
    }
}
impl Domain {
    pub fn fresh(&mut self, name: &str) -> String {
        self.generation += 1;
        format!("@{}:{name}", self.generation)
    }
    pub fn bounds(&self, key: &str) -> Option<(i128, i128)> {
        let i = *self.names.get(key)?;
        Some((-self.d[0][i], self.d[i][0]))
    }
    pub fn intern(&mut self, name: &str, lo: i128, hi: i128) -> Result<usize, &'static str> {
        if lo > hi {
            return Err("INCONSISTENT_RANGE");
        }
        if let Some(&i) = self.names.get(name) {
            self.tighten(i, 0, hi)?;
            self.tighten(0, i, -lo)?;
            return Ok(i);
        }
        if self.names.len() >= MAX_SYMBOLS {
            return Err("DIFFERENCE_LIMIT");
        }
        let id = self.d.len();
        let mut new = Vec::with_capacity(id + 1);
        for i in 0..id {
            new.push(hi + self.d[0][i]);
            let upper = self.d[i][0] - lo;
            self.d[i].push(upper);
        }
        new.push(0);
        self.d.push(new);
        self.names.insert(name.to_owned(), id);
        Ok(id)
    }

    // A shortest path in a consistent closed graph uses the new edge at
    // most once. Reclose in O(n²). All values come from <=64-bit types.
    fn tighten(&mut self, x: usize, y: usize, limit: i128) -> Limit {
        if self.d[x][y] <= limit {
            return Ok(());
        }
        if self.d[y][x] + limit < 0 {
            return Err("INFEASIBLE_BOUND");
        }
        self.revisions += 1;
        for i in 0..self.d.len() {
            let left = self.d[i][x] + limit;
            for j in 0..self.d.len() {
                self.d[i][j] = self.d[i][j].min(left + self.d[y][j]);
            }
        }
        Ok(())
    }
    pub fn range(&self, x: Point, y: Point) -> (i128, i128) {
        let shift = x.offset - y.offset;
        (
            shift - self.d[y.index][x.index],
            shift + self.d[x.index][y.index],
        )
    }
    pub fn assume(&mut self, a: Point, b: Point, order: Ordering) -> Limit {
        let delta = b.offset - a.offset;
        match order {
            Ordering::Less => self.tighten(a.index, b.index, delta - 1),
            Ordering::Greater => self.tighten(b.index, a.index, -delta - 1),
            Ordering::Equal => {
                self.tighten(a.index, b.index, delta)?;
                self.tighten(b.index, a.index, -delta)
            }
        }?;
        self.close_sums()
    }
    pub fn possible(&self, a: Point, b: Point, order: Ordering) -> bool {
        let (low, high) = self.range(a, b);
        match order {
            Ordering::Less => low < 0,
            Ordering::Greater => high > 0,
            Ordering::Equal => low <= 0 && high >= 0,
        }
    }
}
