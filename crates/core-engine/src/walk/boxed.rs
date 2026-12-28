//! An initialized Box owns one payload, including for zero-sized types.
//! Moves transfer its handle. Dropping a loan never visits the payload.
use super::*;
use crate::layout::Field;

#[derive(Clone, PartialEq)]
pub(super) struct Cell {
    value: Option<Val>,
    borrowed: bool,
    release: bool,
}

fn checked_integer(n: &Num, ty: &str, at: Span) -> Run<Num> {
    let Some(width) = Num::named(ty, "") else {
        return unknown(at, "BOX_LAYOUT");
    };
    if n.low < width.low
        || n.high > width.high
        || (n.range_width().is_some() && n.range_width() != width.range_width())
    {
        return unknown(at, "BOX_LAYOUT");
    }
    Ok(n.typed(ty))
}

impl Machine<'_> {
    fn register_box(&mut self, payload: Val, borrowed: bool, release: bool) -> usize {
        let id = self.s.boxes.len();
        self.s.boxes.push(Cell {
            value: Some(payload),
            borrowed,
            release,
        });
        id
    }

    pub(super) fn box_input(&mut self, inner: &Field, key: &str, borrowed: bool, at: Span) -> Run {
        self.tick(at)?;
        let label = format!("{key}.*");
        let value = match inner {
            Field::Scalar(t) if matches!(t.as_str(), "f32" | "f64") => {
                Val::Float(floats::Float::input(t, &label).unwrap())
            }
            Field::Scalar(t) if t == "bool" => Val::Bool(self.flag(&label)?),
            Field::Scalar(t) if t == "char" => Val::Char(None, self.choose(4)? + 1),
            Field::Scalar(t) => Num::named(t, &label).map_or(Val::Inert, Val::Int),
            Field::Unit => Val::Unit,
            Field::Boxed(child) => self.box_input(child, &label, borrowed, at)?,
            Field::Vec(_) | Field::String => self.sequence_input(inner, &label, borrowed, at)?,
            Field::Local(id) if self.program.local.layouts[id].managed => {
                self.data_input(id, &label, borrowed, at)?
            }
            // No hidden code. Leave reads of opaque payloads outside the subset.
            Field::Static | Field::Local(_) | Field::Sum => Val::Inert,
            Field::Fixed(..) => return unknown(at, "FIXED_PLACE_REQUIRED"),
            Field::Storage => Val::Vector,
        };
        let release = self.program.zero_sized(inner) == Some(false);
        let id = self.register_box(value, borrowed, release);
        Ok(if borrowed {
            Val::BoxLoan(id)
        } else {
            Val::Boxed(id)
        })
    }

    pub(super) fn box_new(
        &mut self,
        inner: Option<&Field>,
        value: Val,
        expr: &Expr,
        at: Span,
    ) -> Run {
        let zst = match &value {
            Val::Data(id) => self.program.local.layouts[&self.s.data[*id].ty].zst,
            Val::Plain(id, _) | Val::Tag(id, _) => {
                self.program.local.layouts.get(id).and_then(|l| l.zst)
            }
            Val::Int(_)
            | Val::Float(_)
            | Val::Bool(_)
            | Val::Char(..)
            | Val::Text(_)
            | Val::StrArg(_)
            | Val::Sequence(_, true)
            | Val::Boxed(_) => Some(false),
            // A float or another opaque expression can also have the legacy
            // Unit representation. Only use an independently known () here.
            Val::Unit
                if matches!(expr, Expr::Tuple(t) if t.elems.is_empty())
                    || matches!(inner, Some(Field::Unit)) =>
            {
                Some(true)
            }
            Val::Own(_) | Val::Ref(_) => return unknown(at, "RESOURCE_CONTAINER"),
            _ => return unknown(at, "BOX_LAYOUT"),
        };
        let Some(zero) = zst else {
            return unknown(at, "BOX_LAYOUT");
        };
        let id = self.register_box(value, false, !zero);
        if let Some(kind) = inner {
            self.typed_box(id, kind, at)?;
        }
        if !zero && self.s.no_alloc {
            self.s.stack.push(crate::resolve::ALLOC.into());
            return Err(Signal::Stop("ALLOC", "EXPLICIT_HEAP_REQUEST", at));
        }
        Ok(Val::Boxed(id))
    }

    // The left-hand declaration can fix an unsuffixed literal's width.
    pub(super) fn typed_box(&mut self, id: usize, inner: &Field, at: Span) -> Run<()> {
        self.tick(at)?;
        let Some(value) = self.s.boxes[id].value.as_ref() else {
            return unknown(at, "DUPLICATE_OWNER");
        };
        match (inner, value) {
            (Field::Scalar(t), Val::Float(v)) => {
                let Some(typed) = v.typed(t) else {
                    return unknown(at, "BOX_LAYOUT");
                };
                self.s.boxes[id].value = Some(Val::Float(typed));
            }
            (Field::Scalar(t), Val::Int(n)) => {
                self.s.boxes[id].value = Some(Val::Int(checked_integer(n, t, at)?));
            }
            (Field::Scalar(t), Val::Bool(_)) if t == "bool" => (),
            (Field::Scalar(t), Val::Char(..)) if t == "char" => (),
            (Field::Unit, Val::Unit) | (Field::Static, Val::Text(_) | Val::StrArg(_)) => (),
            (Field::Boxed(child), Val::Boxed(n) | Val::BoxLoan(n)) => {
                self.typed_box(*n, child, at)?
            }
            (Field::Vec(_) | Field::String, Val::Sequence(n, _)) => {
                self.type_sequence(*n, inner, at)?
            }
            (Field::Local(t), Val::Data(n) | Val::Loan(n)) if self.s.data[*n].ty == *t => (),
            (Field::Local(t), Val::Plain(name, _) | Val::Tag(name, _)) if name == t => (),
            (Field::Storage, Val::Vector) => (),
            // Inert inputs are known only for effect-free, non-projectable types.
            (Field::Scalar(_) | Field::Static | Field::Sum, Val::Inert) => (),
            (Field::Local(t), Val::Inert) if !self.program.local.layouts[t].managed => (),
            _ => return unknown(at, "BOX_LAYOUT"),
        }
        Ok(())
    }

    // The flag means the path is a reference to the box. Thus **loan
    // projects the payload, whereas *owner needs only one dereference.
    fn box_target(&self, e: &Expr) -> Option<(usize, bool)> {
        let v = match e {
            Expr::Paren(p) => return self.box_target(&p.expr),
            Expr::Field(f) => {
                let data = self.data_place(&f.base)?;
                &self.s.data[data]
                    .fields
                    .iter()
                    .find(|(k, _)| *k == aggregates::member(&f.member))?
                    .1
            }
            Expr::Unary(u) if matches!(u.op, syn::UnOp::Deref(_)) => {
                let (id, loan) = self.box_target(&u.expr)?;
                if loan {
                    return Some((id, false));
                }
                self.s.boxes[id].value.as_ref()?
            }
            _ => &self.s.locals[self.slot(e)?].1,
        };
        match v {
            Val::Boxed(id) => Some((*id, false)),
            Val::BoxLoan(id) => Some((*id, matches!(e, Expr::Path(_)))),
            _ => None,
        }
    }

    pub(super) fn box_place(&self, e: &Expr) -> Option<usize> {
        self.box_target(e).map(|(id, _)| id)
    }

    pub(super) fn box_read(&self, e: &Expr, at: Span) -> Run<Option<Val>> {
        let Some((id, loan)) = self.box_target(e) else {
            return Ok(None);
        };
        if loan {
            return unknown(at, "BOX_DEREFERENCE");
        }
        match self.s.boxes[id].value.as_ref() {
            Some(v @ (Val::Int(_) | Val::Float(_) | Val::Bool(_) | Val::Char(..) | Val::Unit)) => {
                Ok(Some(v.clone()))
            }
            Some(_) => unknown(at, "BOX_PARTIAL_MOVE"),
            None => unknown(at, "DUPLICATE_OWNER"),
        }
    }

    pub(super) fn box_write(&mut self, e: &Expr, value: &Val, at: Span) -> Run<bool> {
        let Some((id, loan)) = self.box_target(e) else {
            return Ok(false);
        };
        if loan {
            return unknown(at, "BOX_DEREFERENCE");
        }
        let Some(old) = self.s.boxes[id].value.take() else {
            return unknown(at, "DUPLICATE_OWNER");
        };
        let new = match (&old, value) {
            (Val::Int(prev), Val::Int(rhs)) => {
                let mut n = rhs.narrowed(&self.s);
                if let Some(width) = prev.range_width() {
                    let ty = ["u8", "u16", "u32", "u64", "i8", "i16", "i32", "i64"]
                        .into_iter()
                        .find(|ty| Num::named(ty, "").and_then(|n| n.range_width()) == Some(width))
                        .ok_or(Signal::Stop("UNKNOWN", "BOX_LAYOUT", at))?;
                    n = checked_integer(&n, ty, at)?;
                }
                let key = self.s.domain.fresh("box");
                Val::Int(self.version(n, &key, at)?)
            }
            (Val::Bool(_), Val::Bool(_))
            | (Val::Char(..), Val::Char(..))
            | (Val::Unit, Val::Unit) => value.clone(),
            (Val::Data(a), Val::Data(b)) if a != b && self.s.data[*a].ty == self.s.data[*b].ty => {
                value.clone()
            }
            _ => return unknown(at, "BOX_WRITE"),
        };
        self.dispose(old, at)?;
        self.s.boxes[id].value = Some(new);
        Ok(true)
    }

    fn take_box(&mut self, id: usize, at: Span) -> Run {
        let cell = &mut self.s.boxes[id];
        if cell.borrowed {
            return unknown(at, "BORROW_MOVE");
        }
        cell.value
            .take()
            .ok_or(Signal::Stop("UNKNOWN", "DUPLICATE_OWNER", at))
    }

    pub(super) fn transfer_box(&mut self, id: usize, at: Span) -> Run<()> {
        let payload = self.take_box(id, at)?;
        self.transfer(&payload, at)
    }

    pub(super) fn drop_box(&mut self, id: usize, at: Span) -> Run<()> {
        let payload = self.take_box(id, at)?;
        self.dispose(payload, at)?;
        if self.s.boxes[id].release {
            self.s.trace.push("release storage".into());
        }
        Ok(())
    }

    pub(super) fn check_boxes(&self, at: Span) -> Run<()> {
        if self
            .s
            .boxes
            .iter()
            .any(|c| !c.borrowed && c.value.is_some())
        {
            return unknown(at, "TEMPORARY_DROP_ORDER");
        }
        Ok(())
    }
}
