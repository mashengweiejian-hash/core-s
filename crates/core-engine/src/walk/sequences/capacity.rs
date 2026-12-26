use super::*;

impl Machine<'_> {
    pub(super) fn primitive_kind(&self, v: &Val, at: Span) -> Run<Field> {
        match v {
            Val::Int(n) => {
                let Some(bounds) = n.range_width() else {
                    return unknown(at, "ELEMENT_LAYOUT");
                };
                let ty = ["u8", "u16", "u32", "u64", "i8", "i16", "i32", "i64"]
                    .into_iter()
                    .find(|t| Num::named(t, "").unwrap().range_width() == Some(bounds))
                    .ok_or_else(|| gap(at)("ELEMENT_LAYOUT"))?;
                Ok(Field::Scalar(ty.into()))
            }
            Val::Bool(_) => Ok(Field::Scalar("bool".into())),
            Val::Char(..) => Ok(Field::Scalar("char".into())),
            _ => unknown(at, "ELEMENT_LAYOUT"),
        }
    }

    pub(in crate::walk) fn sequence_ctor(
        &mut self,
        ty: &str,
        inner: Option<Field>,
        op: &str,
        args: Vec<Val>,
        at: Span,
    ) -> Run {
        let kind = if ty == "String" {
            Field::String
        } else {
            inner.map_or(Field::Storage, |t| Field::Vec(Box::new(t)))
        };
        let mut s = Sequence::new(kind, size(0), size(0));
        if s.string() {
            s.text = Some(String::new());
        }
        match (op, args.as_slice()) {
            ("new", []) => (),
            ("from", [Val::Text(Some(t))]) if s.string() => {
                s.len = size(t.len() as i128);
                s.cap = s.len.clone();
                s.text = Some(t.clone());
            }
            ("with_capacity", [Val::Int(n)]) => {
                let n = n.narrowed(&self.s);
                if !n.exact() {
                    return unknown(at, "VECTOR_CAPACITY");
                }
                let width = if s.string() {
                    1
                } else {
                    s.element()
                        .and_then(|t| self.program.element_width(t))
                        .ok_or_else(|| gap(at)("ELEMENT_LAYOUT"))?
                };
                if width == 0 {
                    return unknown(at, "ZST_CONTAINER");
                }
                if n.low < 0 || n.high > isize::MAX as i128 / width as i128 {
                    return self.panic_risk(at, "VECTOR_CAPACITY");
                }
                s.cap = size(n.low);
            }
            _ => return unknown(at, "CONTAINER_CONSTRUCTOR"),
        }
        if s.cap.low > 0 && self.s.no_alloc {
            return Err(Signal::Stop("ALLOC", "EXPLICIT_HEAP_REQUEST", at));
        }
        Ok(self.register_sequence(s, false))
    }

    pub(super) fn offset(&mut self, n: &Num, by: i128, at: Span) -> Run<Num> {
        let op = if by < 0 {
            syn::parse_quote!(-)
        } else {
            syn::parse_quote!(+)
        };
        let Val::Int(n) = self.integer(n, &size(by.abs()), &op, at)? else {
            return unknown(at, "CONTAINER_SIZE");
        };
        Ok(n)
    }

    fn text_amount(&self, arg: &Val, at: Span) -> Run<(Num, Option<String>)> {
        match arg {
            Val::Text(Some(t)) => Ok((size(t.len() as i128), Some(t.clone()))),
            Val::StrArg(key) => Ok((Num::len(key), None)),
            Val::Sequence(_, false) | Val::View(..) => {
                let s = &self.s.sequences[self.current(arg, at)?];
                if !s.string() {
                    return unknown(at, "STRING_ARGUMENT");
                }
                Ok((s.len.clone(), s.text.clone()))
            }
            _ => unknown(at, "STRING_ARGUMENT"),
        }
    }

    // A failing guard alone is insufficient. Require a simultaneous concrete
    // assignment of the comparison coordinates, including every sum, and a
    // representable allocation. Capacities widened after growth are excluded.
    fn growth(&mut self, id: usize, op: &str, amount: &Num, at: Span) -> Run<()> {
        let s = &self.s.sequences[id];
        let len = s.len.narrowed(&self.s);
        let cap = s.cap.narrowed(&self.s);
        let added = amount.narrowed(&self.s);
        let width = if s.string() {
            Some(1)
        } else {
            s.element().and_then(|t| self.program.element_width(t))
        };
        let Some(width) = width.filter(|n| *n != 0) else {
            return unknown(at, "ELEMENT_LAYOUT");
        };
        let max = isize::MAX as i128 / width as i128;
        if self.s.no_alloc {
            if s.widened
                || !self.s.domain.minimum_satisfies_sums()
                || len.low + added.low <= cap.low
                || (len.low + added.low).max(cap.low * 2) > max
            {
                return unknown(at, "UNPROVEN_GROWTH");
            }
            let (ty, unit) = if s.string() {
                ("string::String", "bytes")
            } else {
                ("vec::Vec", "items")
            };
            self.s.stack.push(format!("::std::{ty}::{op}"));
            self.s.trace.push(format!(
                "growth len={} capacity={} {unit}={}",
                len.low, cap.low, added.low
            ));
            return Err(Signal::Stop("ALLOC", "CAPACITY_GROWTH", at));
        }
        // No allocation promise. The old capacity may no longer be used.
        // A possible doubling past the byte limit is not a panic witness.
        if (len.high + added.high).max(cap.high * 2) > max {
            return unknown(at, "VECTOR_CAPACITY");
        }
        let key = self.s.domain.fresh("growth");
        let mut cap = Num::len(&key);
        cap.high = max;
        let s = &mut self.s.sequences[id];
        s.cap = cap;
        s.widened = true;
        self.s.approximate = true;
        Ok(())
    }

    pub(super) fn append(&mut self, id: usize, op: &str, arg: Val, at: Span) -> Run {
        let s = &self.s.sequences[id];
        let len = s.len.clone();
        let cap = s.cap.clone();
        let string = s.string();
        let (amount, text, element) = match (string, op, &arg) {
            (true, "push", Val::Char(Some(ch), _)) => {
                (size(ch.len_utf8() as i128), Some(ch.to_string()), None)
            }
            (true, "push", Val::Char(None, width)) => (size(*width as i128), None, None),
            (true, "push_str", _) => {
                let (n, t) = self.text_amount(&arg, at)?;
                (n, t, None)
            }
            (false, "push", _) => {
                // Non-scalar moves are admitted only for an exact, already
                // closed layout with release-only element drop glue. The
                // recipient owns cleanup even when it is a borrowed vector.
                let element = match (s.element(), &arg) {
                    (Some(Field::Scalar(_)), _) => Some(self.element_value(id, &arg, at)?),
                    (Some(Field::Local(ty)), Val::Plain(t, _) | Val::Tag(t, _)) if t == ty => None,
                    (Some(Field::Local(ty)), Val::Data(i)) if self.s.data[*i].ty == *ty => {
                        self.transfer(&arg, at)?;
                        None
                    }
                    (Some(Field::Boxed(inner)), Val::Boxed(i)) => {
                        let inner = inner.clone();
                        self.typed_box(*i, &inner, at)?;
                        self.transfer(&arg, at)?;
                        None
                    }
                    (Some(t @ (Field::Vec(_) | Field::String)), Val::Sequence(i, true)) => {
                        let kind = t.clone();
                        self.type_sequence(*i, &kind, at)?;
                        self.transfer(&arg, at)?;
                        None
                    }
                    _ => return unknown(at, "ELEMENT_VALUE"),
                };
                (size(1), None, element)
            }
            _ => return unknown(at, "CONTAINER_ARGUMENT"),
        };
        // Rust capacity subtraction is safe by the live length invariant.
        // Check the amount against that *same* difference before adding it.
        let (l, c) = self.points(&len, &cap, at)?;
        let (lo, hi) = self.s.domain.range(c, l);
        let n = amount.narrowed(&self.s);
        let grow = if lo >= n.high {
            false
        } else if hi < n.low {
            true
        } else if n.exact() {
            let mut target = l;
            target.offset += n.low;
            let need = self.choose(2)? == 0;
            let bounds = if need {
                (1, isize::MAX as i128)
            } else {
                (-(isize::MAX as i128), 0)
            };
            self.s
                .domain
                .restrict(target, c, bounds)
                .and_then(|_| self.s.domain.close_sums())
                .map_err(gap(at))?;
            need
        } else {
            let Val::Int(spare) = self.integer(&cap, &len, &syn::parse_quote!(-), at)? else {
                return unknown(at, "CONTAINER_SIZE");
            };
            self.compare(&amount, &spare, at)? == Greater
        };
        if grow {
            self.growth(id, op, &amount, at)?;
        }
        let Val::Int(new) = self.integer(&len, &amount, &syn::parse_quote!(+), at)? else {
            return unknown(at, "CONTAINER_SIZE");
        };
        let cap = self.s.sequences[id].cap.clone();
        let (l, c) = self.points(&new, &cap, at)?;
        self.s
            .domain
            .restrict(l, c, (-(isize::MAX as i128), 0))
            .and_then(|_| self.s.domain.close_sums())
            .map_err(gap(at))?;
        let s = &mut self.s.sequences[id];
        s.len = new;
        s.revision += 1;
        if let Some(v) = element {
            s.writes.push((len, v));
        }
        if string && (s.text.is_none() || text.is_none()) {
            if let Some(known) = s.text.take() {
                s.suffix.extend(known.chars().map(char::len_utf8));
            }
            if let Val::Char(_, bytes) = arg {
                s.suffix.push(bytes)
            } else if let Some(t) = text {
                s.suffix.extend(t.chars().map(char::len_utf8))
            } else if amount.high > 0 {
                s.suffix.clear();
                s.unknown_append = true
            }
            if s.suffix.len() > 65536 {
                return unknown(at, "TEXT_LIMIT");
            }
        } else if let (Some(dest), Some(t)) = (&mut s.text, text) {
            if dest.len() + t.len() > 65536 {
                return unknown(at, "TEXT_LIMIT");
            }
            dest.push_str(&t)
        } else {
            s.text = None;
        }
        Ok(Val::Unit)
    }

    pub(super) fn pop_sequence(&mut self, id: usize, at: Span) -> Run {
        let len = self.s.sequences[id].len.clone();
        if self.compare(&len, &size(0), at)? == Equal {
            return Ok(Val::sum("None", Val::Unit));
        }
        let (new, value) = if self.s.sequences[id].string() {
            let ch = self.s.sequences[id].text.as_mut().and_then(|s| s.pop());
            let width = if let Some(c) = ch {
                c.len_utf8()
            } else if let Some(bytes) = self.s.sequences[id].suffix.pop() {
                bytes
            } else {
                if self.s.sequences[id].unknown_append {
                    return unknown(at, "UTF8_BOUNDARY");
                }
                let high = len.narrowed(&self.s).high.min(4) as usize;
                let width = self.choose(high)? + 1;
                let (l, z) = self.points(&len, &size(0), at)?;
                self.s
                    .domain
                    .restrict(l, z, (width as i128, isize::MAX as i128))
                    .and_then(|_| self.s.domain.close_sums())
                    .map_err(gap(at))?;
                width
            };
            (
                self.offset(&len, -(width as i128), at)?,
                Val::Char(ch, width),
            )
        } else {
            let index = self.offset(&len, -1, at)?;
            let value = match self.s.sequences[id].element() {
                Some(Field::Scalar(_)) => self.element_read(id, &index, at)?,
                // Nonprojectable but known release-only payload.
                Some(_) => Val::Vector,
                None => return unknown(at, "ELEMENT_VALUE"),
            };
            (index, value)
        };
        let s = &mut self.s.sequences[id];
        s.len = new;
        s.revision += 1;
        Ok(Val::sum("Some", value))
    }
}
