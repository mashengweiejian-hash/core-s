//! Integer values denote either one immutable base plus a constant, a
//! singleton, or a conservative interval. Only the first two can add edges.
use super::{
    difference::{Domain, Point},
    *,
};
use std::cmp::Ordering::{self, Equal, Greater, Less};
use syn::BinOp;

pub(super) mod arithmetic;
mod bitwise;
mod dynamic;
mod stdlib;
#[cfg(test)]
mod tests;

#[derive(Clone, Debug, PartialEq)]
struct Term {
    key: String,
    offset: i128,
}
#[derive(Clone, Debug, PartialEq)]
pub(super) struct Num {
    pub low: i128,
    pub high: i128,
    bounds: Option<(i128, i128)>,
    term: Option<Box<Term>>,
}
impl Num {
    // No symbolic identity survives a join of two distinct values.
    pub(super) fn minimum(&self, other: &Self) -> Option<Self> {
        let bounds = self.bounds.or(other.bounds)?;
        if !self.fits(Some(bounds))
            || !other.fits(Some(bounds))
            || self.bounds.is_some_and(|b| b != bounds)
            || other.bounds.is_some_and(|b| b != bounds)
        {
            return None;
        }
        Some(Self {
            low: self.low.min(other.low),
            high: self.high.min(other.high),
            bounds: Some(bounds),
            term: None,
        })
    }
    pub fn constant(k: i128) -> Self {
        Self {
            low: k,
            high: k,
            bounds: None,
            term: None,
        }
    }
    pub fn named(ty: &str, key: &str) -> Option<Self> {
        let bits = match ty {
            "usize" | "isize" => usize::BITS,
            "u8" | "u16" | "u32" | "u64" | "i8" | "i16" | "i32" | "i64" => ty[1..].parse().ok()?,
            _ => return None,
        };
        let (low, high) = if ty.starts_with('i') {
            (-(1i128 << (bits - 1)), (1i128 << (bits - 1)) - 1)
        } else {
            (0, (1i128 << bits) - 1)
        };
        Some(Self {
            low,
            high,
            bounds: Some((low, high)),
            term: Some(Box::new(Term {
                key: key.into(),
                offset: 0,
            })),
        })
    }
    pub fn typed(&self, ty: &str) -> Self {
        let mut copy = self.clone();
        if let Some(n) = Self::named(ty, "") {
            copy.bounds = n.bounds;
        }
        copy
    }
    pub fn len(key: &str) -> Self {
        let mut n = Self::named("usize", &format!("{key}.len")).unwrap();
        n.high = isize::MAX as i128;
        n
    }
    pub fn byte(slice: &str, index: &Self, s: &Frame) -> Self {
        Self::element("u8", slice, index, s)
    }
    pub fn element(ty: &str, slice: &str, index: &Self, s: &Frame) -> Self {
        let i = index.narrowed(s);
        let mut n = Self::named(ty, &format!("{slice}[{}]", i.low)).unwrap();
        if !i.exact() {
            n.term = None
        }
        n
    }
    // Lint settings may allow a literal to be truncated by rustc. Do
    // not compare the source numeral as if it were the runtime value.
    pub(super) fn fits(&self, context: Option<(i128, i128)>) -> bool {
        self.bounds
            .or(context)
            .is_none_or(|(lo, hi)| self.low >= lo && self.high <= hi)
    }
    pub(super) fn range_width(&self) -> Option<(i128, i128)> {
        self.bounds
    }
    pub(super) fn exact(&self) -> bool {
        self.low == self.high
    }
    pub(super) fn abstract_interval(&self) -> bool {
        !self.symbolic()
    }
    fn symbolic(&self) -> bool {
        self.term.is_some() || self.exact()
    }
    fn label(&self) -> String {
        if let Some(t) = &self.term {
            if t.offset == 0 {
                t.key.clone()
            } else {
                format!("{}{:+}", t.key, t.offset)
            }
        } else if self.exact() {
            self.low.to_string()
        } else {
            format!("[{},{}]", self.low, self.high)
        }
    }
    pub(super) fn narrowed(&self, s: &Frame) -> Self {
        let mut n = self.clone();
        if let Some(t) = &n.term {
            if let Some((lo, hi)) = s.domain.bounds(&t.key) {
                n.low = n.low.max(lo + t.offset);
                n.high = n.high.min(hi + t.offset);
            }
        }
        n
    }
    fn point(&self, d: &mut Domain) -> Result<Point, &'static str> {
        if self.low < i64::MIN as i128 || self.high > u64::MAX as i128 {
            return Err("INTEGER_WIDTH");
        }
        if self.exact() {
            return Ok(Point::constant(self.low));
        }
        let Some(t) = &self.term else {
            return Err("DERIVED_COMPARISON");
        };
        let index = d.intern(&t.key, self.low - t.offset, self.high - t.offset)?;
        Ok(Point {
            index,
            offset: t.offset,
        })
    }
    fn translated(&self, delta: i128, bounds: (i128, i128)) -> Self {
        let mut out = self.clone();
        out.low += delta;
        out.high += delta;
        out.bounds = Some(bounds);
        if let Some(t) = &mut out.term {
            t.offset += delta;
        }
        out
    }
}
fn domain_error(at: Span) -> impl FnOnce(&'static str) -> Signal {
    move |why| Signal::Stop("UNKNOWN", why, at)
}

impl Machine<'_> {
    pub(super) fn points(&mut self, a: &Num, b: &Num, at: Span) -> Run<(Point, Point)> {
        let x = a.point(&mut self.s.domain).map_err(domain_error(at))?;
        let y = b.point(&mut self.s.domain).map_err(domain_error(at))?;
        Ok((x, y))
    }
    pub(super) fn cast_segment(
        &mut self,
        mut n: Num,
        start: i128,
        end: i128,
        low: i128,
        ty: &str,
        at: Span,
    ) -> Run {
        let Some(bounds) = Num::named(ty, "").and_then(|x| x.bounds) else {
            return unknown(at, "CAST_TYPE");
        };
        if n.term.is_some() && (n.low != start || n.high != end) {
            let x = n.point(&mut self.s.domain).map_err(domain_error(at))?;
            self.s
                .domain
                .restrict(x, Point::constant(0), (start, end))
                .map_err(domain_error(at))?;
        }
        n.low = start;
        n.high = end;
        Ok(Val::Int(n.translated(low - start, bounds)))
    }
    pub(super) fn compare(&mut self, a: &Num, b: &Num, at: Span) -> Run<Ordering> {
        let a = a.narrowed(&self.s);
        let b = b.narrowed(&self.s);
        if a.high < b.low {
            return Ok(Less);
        }
        if a.low > b.high {
            return Ok(Greater);
        }
        if a.exact() && b.exact() {
            return Ok(Equal);
        }
        let (x, y) = self.points(&a, &b, at)?;
        let choices: Vec<_> = [Equal, Less, Greater]
            .into_iter()
            .filter(|&ord| self.s.domain.possible(x, y, ord))
            .collect();
        let order = choices[self.choose(choices.len())?];
        self.s
            .domain
            .assume(x, y, order)
            .map_err(domain_error(at))?;
        self.s
            .trace
            .push(format!("{} {order:?} {}", a.label(), b.label()));
        Ok(order)
    }
    // The target's previous coordinate is never reused. Historical constraints
    // remain meaningful only for copies that still refer to that old value.
    pub(super) fn write_number(&mut self, slot: usize, rhs: Num, at: Span) -> Run {
        let (name, old) = &self.s.locals[slot];
        let inherited = if let Val::Int(prev) = old {
            prev.bounds
        } else {
            None
        };
        let mut new = rhs.narrowed(&self.s);
        new.bounds = new.bounds.or(inherited);
        let fresh = self.s.domain.fresh(name);
        let new = self.version(new, &fresh, at)?;
        self.s
            .trace
            .push(format!("write {fresh} <- {}", rhs.label()));
        self.s.locals[slot].1 = Val::Int(new);
        Ok(Val::Unit)
    }
    pub(super) fn version(&mut self, mut new: Num, fresh: &str, at: Span) -> Run<Num> {
        if new.symbolic() {
            let right = new.point(&mut self.s.domain).map_err(domain_error(at))?;
            let index = self
                .s
                .domain
                .intern(fresh, new.low, new.high)
                .map_err(domain_error(at))?;
            self.s
                .domain
                .assume(Point { index, offset: 0 }, right, Equal)
                .map_err(domain_error(at))?;
            new.term = Some(Box::new(Term {
                key: fresh.into(),
                offset: 0,
            }));
        }
        Ok(new)
    }
    pub(super) fn compound_op(op: &BinOp, at: Span) -> Run<BinOp> {
        Ok(match op {
            BinOp::AddAssign(_) => syn::parse_quote!(+),
            BinOp::SubAssign(_) => syn::parse_quote!(-),
            BinOp::BitAndAssign(_) => syn::parse_quote!(&),
            BinOp::BitOrAssign(_) => syn::parse_quote!(|),
            BinOp::BitXorAssign(_) => syn::parse_quote!(^),
            BinOp::ShlAssign(_) => syn::parse_quote!(<<),
            BinOp::ShrAssign(_) => syn::parse_quote!(>>),
            _ => return unknown(at, "ASSIGN_TYPE"),
        })
    }
    pub(super) fn compound(&mut self, f: &Function, b: &syn::ExprBinary) -> Run {
        let at = b.span();
        if self.program.rules.supports_v6() && self.has_projection_target(&b.left) {
            let value = self.eval(f, &b.right)?;
            if self.store_projection(f, &b.left, &value, Some(&b.op), at)? {
                return Ok(Val::Unit);
            }
            return unknown(at, "ASSIGN_TARGET");
        }
        enum Target {
            Local(usize),
            Leaf(usize, String),
        }
        // Resolve stable storage only. No user code or field load here.
        let target = if let Expr::Path(p) = &*b.left {
            let Some(i) = p.path.get_ident().and_then(|k| self.local(&k.to_string())) else {
                return unknown(at, "ASSIGN_PLACE");
            };
            Target::Local(i)
        } else if self.program.rules.supports_v3() {
            let Some((id, path)) = self.location_of(&b.left) else {
                return unknown(at, "ASSIGN_TARGET");
            };
            Target::Leaf(id, path)
        } else {
            return unknown(at, "ASSIGN_TARGET");
        };
        // Primitive assignment evaluates the RHS first. It may replace a
        // parent. Read the current version only after successful evaluation.
        let Val::Int(rhs) = self.eval(f, &b.right)? else {
            return unknown(at, "ASSIGN_TYPE");
        };
        let left = match &target {
            Target::Leaf(id, path) => self.read_leaf(*id, path, at)?,
            Target::Local(i) => self.s.locals[*i].1.clone(),
        };
        let Val::Int(lhs) = left else {
            return unknown(at, "ASSIGN_TYPE");
        };
        let op = Self::compound_op(&b.op, at)?;
        let Val::Int(value) = self.integer(&lhs, &rhs, &op, at)? else {
            return unknown(at, "ASSIGN_TYPE");
        };
        match target {
            Target::Leaf(id, path) => self.write_field(id, path, Val::Int(value), at),
            Target::Local(i) => self.write_number(i, value, at),
        }
    }
}
impl Num {
    pub(super) fn full_range(&self, key: &str, at: Span) -> Run<Self> {
        let Some((low, high)) = self.bounds else {
            return unknown(at, "FOLD_INVARIANT");
        };
        Ok(Self {
            low,
            high,
            bounds: self.bounds,
            term: Some(Box::new(Term {
                key: key.into(),
                offset: 0,
            })),
        })
    }
    pub(super) fn with_width_of(mut self, prev: &Self, at: Span) -> Run<Self> {
        let Some((lo, hi)) = prev.bounds else {
            return unknown(at, "FOLD_INVARIANT");
        };
        if self.bounds.is_some_and(|b| b != (lo, hi)) || self.low < lo || self.high > hi {
            return unknown(at, "FOLD_INVARIANT");
        }
        self.bounds = prev.bounds;
        Ok(self)
    }
}
