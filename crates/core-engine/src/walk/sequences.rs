//! container places. Length and capacity are immutable numeric snapshots.
//! Moving a handle preserves identity. A projection additionally needs a current
//! revision. An unmodelled write stops the path before any fact can be reused.
use super::*;
use crate::layout::Field;
use std::cmp::Ordering::{Equal, Greater, Less};
use syn::{ExprMethodCall, UnOp};
mod access;
mod capacity;

#[derive(Clone, PartialEq)]
pub(in crate::walk) struct Sequence {
    pub(in crate::walk) kind: Field,
    pub(super) len: Num,
    cap: Num,
    pub(super) revision: usize,
    slice: bool,
    released: bool,
    text: Option<String>,
    // Known character widths at the end of an otherwise opaque UTF-8 string.
    suffix: Vec<usize>,
    unknown_append: bool,
    // Only primitive copies are cached. Never infer equality of two
    // arbitrary-index reads from a textual index expression.
    writes: Vec<(Num, Val)>,
    // A widened capacity may establish universal facts but cannot establish
    // the reachability of an allocation on a particular input.
    widened: bool,
}

fn size(n: i128) -> Num {
    Num::constant(n).typed("usize")
}
fn gap(at: Span) -> impl FnOnce(&'static str) -> Signal {
    move |why| Signal::Stop("UNKNOWN", why, at)
}

impl Sequence {
    pub(super) fn closed_len(&self) -> Option<usize> {
        (self.slice
            && self.len.exact()
            && (0..=256).contains(&self.len.low)
            && !self.released
            && matches!(self.element(), Some(Field::Scalar(_))))
        .then_some(self.len.low as usize)
    }

    pub(super) fn element(&self) -> Option<&Field> {
        if let Field::Vec(t) = &self.kind {
            Some(t)
        } else {
            None
        }
    }
    fn string(&self) -> bool {
        self.kind == Field::String
    }
    fn new(kind: Field, len: Num, cap: Num) -> Self {
        Self {
            kind,
            len,
            cap,
            revision: 0,
            slice: false,
            released: false,
            text: None,
            suffix: vec![],
            unknown_append: false,
            writes: Vec::new(),
            widened: false,
        }
    }
}
impl Val {
    pub(super) fn bind_scalar(&mut self, ty: &str, at: Span) -> Run<()> {
        match self {
            Val::Int(n) => {
                let Some(width) = Num::named(ty, "") else {
                    return unknown(at, "ELEMENT_LAYOUT");
                };
                *n = n.clone().with_width_of(&width, at)?;
                Ok(())
            }
            Val::Bool(_) if ty == "bool" => Ok(()),
            Val::Char(..) if ty == "char" => Ok(()),
            _ => unknown(at, "ELEMENT_VALUE"),
        }
    }

    pub(super) fn sequence_id(&self) -> Option<usize> {
        match self {
            Self::Sequence(id, _)
            | Self::Item(id, ..)
            | Self::Window(id, ..)
            | Self::View(id, _) => Some(*id),
            _ => None,
        }
    }
    pub(super) fn has_projection(&self) -> bool {
        match self {
            Self::Cursor(_)
            | Self::FixedLoan(_)
            | Self::Sequence(_, false)
            | Self::View(..)
            | Self::Item(..)
            | Self::Window(..)
            | Self::BoxLoan(_) => true,
            Self::Sum(_, v) => v.has_projection(),
            _ => false,
        }
    }
}

impl Machine<'_> {
    fn register_sequence(&mut self, s: Sequence, borrowed: bool) -> Val {
        let id = self.s.sequences.len();
        self.s.sequences.push(s);
        Val::Sequence(id, !borrowed)
    }

    pub(super) fn sequence_input(
        &mut self,
        kind: &Field,
        key: &str,
        borrowed: bool,
        at: Span,
    ) -> Run {
        let mut len = Num::len(key);
        let mut cap = Num::len(&format!("{key}.capacity"));
        if let Field::Vec(ty) = kind {
            if let Some(width) = self.program.element_width(ty).filter(|n| *n > 0) {
                cap.high /= width as i128;
                len.high = cap.high;
            }
        }
        // This invariant is exposed only after non-ZST identity checks.
        let (l, c) = self.points(&len, &cap, at)?;
        self.s
            .domain
            .restrict(l, c, (-(isize::MAX as i128), 0))
            .map_err(gap(at))?;
        Ok(self.register_sequence(Sequence::new(kind.clone(), len, cap), borrowed))
    }

    pub(super) fn commit_copy(
        &mut self,
        id: usize,
        first: &Num,
        items: Vec<Val>,
        at: Span,
    ) -> Run<()> {
        let mut writes = Vec::new();
        let Some(Field::Scalar(ty)) = self.s.sequences[id].element().cloned() else {
            return unknown(at, "ELEMENT_COPY");
        };
        for (offset, mut item) in items.into_iter().enumerate() {
            item.bind_scalar(&ty, at)?;
            writes.push((self.offset(first, offset as i128, at)?, item));
        }
        if !writes.is_empty() {
            let s = &mut self.s.sequences[id];
            s.revision += 1;
            s.writes.extend(writes);
            self.s.guarded_read = None;
        }
        Ok(())
    }
    pub(super) fn fixed_sequence(&mut self, ty: String, len: usize) -> Val {
        let kind = Field::Vec(Box::new(Field::Scalar(ty)));
        let mut seq = Sequence::new(kind, size(len as i128), size(len as i128));
        seq.slice = true;
        self.register_sequence(seq, true)
    }

    pub(super) fn mutable_slice(&mut self, kind: Kind, key: &str, at: Span) -> Run {
        let field = Field::Vec(Box::new(Field::Scalar(kind.ty().into())));
        let val = self.sequence_input(&field, key, true, at)?;
        self.s.sequences[val.sequence_id().unwrap()].slice = true;
        Ok(val)
    }

    pub(super) fn type_sequence(&mut self, id: usize, kind: &Field, at: Span) -> Run<()> {
        let s = &mut self.s.sequences[id];
        // Unconstrained Vec::new can be typed by a declaration, never by
        // guessing the element width of an arbitrary non-empty vector.
        if s.kind == Field::Storage && matches!(kind, Field::Vec(_)) && s.len == size(0) {
            s.kind = kind.clone();
        }
        if &s.kind != kind {
            return unknown(at, "CONTAINER_TYPE");
        }
        Ok(())
    }

    pub(super) fn check_argument(
        &mut self,
        f: &Function,
        ty: &Type,
        v: &mut Val,
        at: Span,
    ) -> Run<()> {
        if v.contains_cursor() {
            return unknown(at, "ITERATOR_ESCAPE");
        }
        let resolved = self.program.expand_type(&f.module, ty);
        let declared = resolved.as_ref().unwrap_or(ty);
        if self.program.rules == Rules::V10 {
            if let Val::FixedLoan(p) = v {
                let Type::Reference(r) = declared else {
                    return unknown(at, "COMPLEX_ALIAS");
                };
                let Some((ty, len)) = crate::layout::fixed_array(&r.elem) else {
                    return unknown(at, "COMPLEX_ALIAS");
                };
                let items = self.cells_mut(*p, at)?;
                if r.mutability.is_none() || items.len() != len {
                    return unknown(at, "COMPLEX_ALIAS");
                }
                for cell in items {
                    cell.bind_scalar(&ty, at)?;
                }
                return Ok(());
            }
            // Unsuffixed repeat literals can get their only width from
            // the declared array type. Preserve it for indexed writes.
            if let (Val::Fixed(items), Some((ty, len))) =
                (&mut *v, crate::layout::fixed_array(declared))
            {
                if items.len() != len {
                    return unknown(at, "FIXED_LENGTH");
                }
                for cell in items {
                    cell.bind_scalar(&ty, at)?;
                }
                return Ok(());
            }
        }

        if let Val::Float(value) = v {
            let Some(typed) = self
                .program
                .float_type(&f.module, declared)
                .and_then(|t| value.typed(t))
            else {
                return unknown(at, "FLOAT_TYPE");
            };
            *value = typed;
            return Ok(());
        }
        // The caller retains the writable place. Only the callee's shared
        // slice gets a revision-bound view, never a copy of the backing store.
        if let Type::Reference(r) = declared {
            if let Type::Slice(slice) = r.elem.as_ref() {
                // A shared slice of a closed Copy array keeps its exact
                // cells and length, including after forwarding to a helper.
                if self.program.rules == Rules::V10 {
                    if let Val::Fixed(items) = v {
                        let Some(Field::Scalar(ty)) =
                            self.program.field_kind(&f.module, &slice.elem)
                        else {
                            return unknown(at, "CONTAINER_TYPE");
                        };
                        if r.mutability.is_some() {
                            return unknown(at, "MUTABLE_BORROW");
                        }
                        for cell in items {
                            cell.bind_scalar(&ty, at)?;
                        }
                        return Ok(());
                    }
                }
                if r.mutability.is_none() && matches!(v, Val::Sequence(_, false) | Val::View(..)) {
                    let id = self.current(v, at)?;
                    let seq = &self.s.sequences[id];
                    let Some(kind) = Kind::element(&slice.elem) else {
                        return unknown(at, "ITERATOR_ELEMENT");
                    };
                    if !matches!(seq.element(), Some(Field::Scalar(t)) if t == kind.ty()) {
                        return unknown(at, "CONTAINER_TYPE");
                    }
                    *v = Val::View(id, seq.revision);
                    return Ok(());
                }
            }
        }
        let base = match declared {
            Type::Reference(r) => r.elem.as_ref(),
            t => t,
        };
        if matches!(base, Type::TraitObject(_)) {
            return unknown(at, "UNSUPPORTED_SIGNATURE");
        }
        match v {
            Val::Sequence(i, _) => {
                if matches!(base, Type::Slice(_))
                    || matches!(base,Type::Path(p) if p.path.is_ident("str"))
                {
                    return Ok(());
                }
                let Some(kind) = self.program.field_kind(&f.module, base) else {
                    return unknown(at, "CONTAINER_TYPE");
                };
                self.type_sequence(*i, &kind, at)?;
            }
            Val::Boxed(i) | Val::BoxLoan(i) => {
                if let Some(Field::Boxed(t)) = self.program.field_kind(&f.module, base) {
                    self.typed_box(*i, &t, at)?;
                }
            }
            _ => (),
        }
        Ok(())
    }

    pub(super) fn sequence_place(&self, e: &Expr) -> Option<Val> {
        let v = match e {
            Expr::Field(field) => {
                {
                    if let Some(slot) = self.record_sequence(field) {
                        return Some(slot);
                    }
                }
                let base = self.data_place(&field.base)?;
                &self.s.data[base]
                    .fields
                    .iter()
                    .find(|(name, _)| *name == aggregates::member(&field.member))?
                    .1
            }
            Expr::Unary(u) if matches!(u.op, UnOp::Deref(_)) => {
                return self.sequence_place(&u.expr)
            }
            Expr::Paren(p) => return self.sequence_place(&p.expr),
            _ => &self.s.locals[self.slot(e)?].1,
        };
        match v {
            Val::Sequence(id, _) => Some(Val::Sequence(*id, false)),
            Val::View(..) | Val::Item(..) | Val::Window(..) => Some(v.clone()),
            _ => None,
        }
    }

    pub(super) fn current(&self, v: &Val, at: Span) -> Run<usize> {
        let Some(i) = v.sequence_id() else {
            return unknown(at, "CONTAINER_TYPE");
        };
        let s = &self.s.sequences[i];
        if s.released
            || matches!(v, Val::View(_,r) | Val::Item(_,r,_) | Val::Window(_,r,..) if *r!=s.revision)
        {
            return unknown(at, "STALE_PROJECTION");
        }
        if let Some(t) = s.element() {
            match self.program.zero_sized(t) {
                Some(false) => (),
                Some(true) => return unknown(at, "ZST_CONTAINER"),
                None => return unknown(at, "ELEMENT_LAYOUT"),
            }
        }
        if s.kind == Field::Storage {
            return unknown(at, "ELEMENT_LAYOUT");
        }
        Ok(i)
    }

    pub(super) fn drop_sequence(&mut self, id: usize, at: Span) -> Run<()> {
        self.transfer_sequence(id, at)?;
        self.s.trace.push("release storage".into());
        Ok(())
    }
    pub(super) fn transfer_sequence(&mut self, id: usize, at: Span) -> Run<()> {
        if self.s.sequences[id].released {
            return unknown(at, "DUPLICATE_OWNER");
        }
        self.s.sequences[id].released = true;
        Ok(())
    }

    pub(super) fn sequence_method(&mut self, f: &Function, m: &ExprMethodCall, v: Val) -> Run {
        let at = m.span();
        if matches!(v, Val::Sequence(_, true)) {
            self.s.temps.push(v.clone());
        }
        // The declaration pass rejects blanket, reference and foreign
        // receivers. A trait implemented only on a distinct local type
        // cannot shadow a method on this closed standard receiver.
        let op = m.method.to_string();
        if let Val::Sequence(id, _) = v {
            if self.s.sequences[id].kind == Field::Storage && op == "push" && m.args.len() == 1 {
                let val = self.eval(f, &m.args[0])?;
                let kind = self.primitive_kind(&val, at)?;
                self.type_sequence(id, &Field::Vec(Box::new(kind)), at)?;
                return self.append(id, "push", val, at);
            }
        }
        let id = self.current(&v, at)?;
        if matches!(v, Val::Item(..)) {
            return unknown(at, "ELEMENT_METHOD");
        }
        let s = &self.s.sequences[id];
        if s.element()
            .is_some_and(|t| self.program.element_width(t).is_none())
        {
            // Unknown padding permits a safe upper bound but no proof that
            // an arbitrary large capacity is reachable.
            self.s.approximate = true;
        }
        if let Val::Window(_, _, range) = &v {
            let (offset, len) = range.as_ref();
            return match (op.as_str(), m.args.len()) {
                ("len", 0) => Ok(Val::Int(len.clone())),
                ("is_empty", 0) => Ok(Val::Bool(self.compare(len, &size(0), at)? == Equal)),
                ("get" | "get_mut", 1) if !s.string() => {
                    let n = self.index_number(f, &m.args[0])?;
                    self.current(&v, at)?;
                    if self.compare(&n, len, at)? != Less {
                        return Ok(Val::sum("None", Val::Unit));
                    }
                    let Val::Int(idx) = self.integer(offset, &n, &syn::parse_quote!(+), at)? else {
                        return unknown(at, "INDEX_TYPE");
                    };
                    Ok(Val::sum(
                        "Some",
                        Val::Item(id, self.s.sequences[id].revision, idx),
                    ))
                }
                ("copy_from_slice", 1) if !s.string() => self.copy_into(f, &v, &m.args[0], at),
                _ => unknown(at, "SLICE_METHOD"),
            };
        }
        let container = !s.slice && !matches!(v, Val::View(..));
        let string = s.string();
        match (op.as_str(), m.args.len()) {
            ("len", 0) => Ok(Val::Int(s.len.clone())),
            ("is_empty", 0) => Ok(Val::Bool(
                self.compare(&s.len.clone(), &size(0), at)? == Equal,
            )),
            ("capacity", 0) if container => Ok(Val::Int(s.cap.clone())),
            ("as_str", 0) if string => Ok(Val::View(id, s.revision)),
            ("as_slice" | "as_mut_slice", 0) if !string => Ok(Val::View(id, s.revision)),
            ("first" | "last", 0) if !string => {
                let len = s.len.clone();
                if self.compare(&len, &size(0), at)? == Equal {
                    return Ok(Val::sum("None", Val::Unit));
                }
                let idx = if op == "last" {
                    self.offset(&len, -1, at)?
                } else {
                    size(0)
                };
                Ok(Val::sum(
                    "Some",
                    Val::Item(id, self.s.sequences[id].revision, idx),
                ))
            }
            ("get" | "get_mut", 1) => {
                if let Expr::Range(r) = &m.args[0] {
                    return self.range_view(f, &v, r, true, at);
                }
                if string {
                    return unknown(at, "STRING_INDEX");
                }
                let n = self.index_number(f, &m.args[0])?;
                self.current(&v, at)?;
                let s = &self.s.sequences[id];
                let rev = s.revision;
                if self.compare(&n, &s.len.clone(), at)? == Less {
                    Ok(Val::sum("Some", Val::Item(id, rev, n)))
                } else {
                    Ok(Val::sum("None", Val::Unit))
                }
            }
            ("push", 1) | ("push_str", 1) if container => {
                let arg = self.eval(f, &m.args[0])?;
                self.current(&v, at)?;
                self.append(id, &op, arg, at)
            }
            ("clear", 0) if container => {
                let s = &mut self.s.sequences[id];
                s.len = size(0);
                s.revision += 1;
                s.writes.clear();
                if string {
                    s.suffix.clear();
                    s.unknown_append = false;
                    s.text = Some(String::new())
                }
                Ok(Val::Unit)
            }
            ("pop", 0) if container => self.pop_sequence(id, at),
            ("copy_from_slice", 1) if !string => self.copy_into(f, &v, &m.args[0], at),
            ("is_char_boundary", 1) if string => {
                let n = self.index_number(f, &m.args[0])?;
                self.char_boundary(id, &n, at).map(Val::Bool)
            }
            _ => unknown(at, "CONTAINER_METHOD"),
        }
    }
}
