//! Owned layouts have stable identity across moves. A place contains either the
//! sole owner or a loan. Only the active variant has initialized fields.
use super::*;
use crate::layout::Field;
use syn::Member;

#[derive(Clone, PartialEq)]
enum Phase {
    Live,
    Borrowed,
    Dropping,
    Released,
    Returned,
}

#[derive(Clone, PartialEq)]
pub(super) struct Aggregate {
    pub(super) ty: String,
    pub(super) variant: Option<String>,
    pub(super) fields: Vec<(String, Val)>,
    phase: Phase,
}

pub(super) fn member(m: &Member) -> String {
    match m {
        Member::Named(id) => id.to_string(),
        Member::Unnamed(i) => i.index.to_string(),
    }
}

impl Val {
    pub(super) fn aggregate(&self) -> Option<usize> {
        match self {
            Self::Data(i) | Self::Loan(i) => Some(*i),
            _ => None,
        }
    }
}

impl Machine<'_> {
    pub(super) fn slot(&self, expr: &Expr) -> Option<usize> {
        match expr {
            Expr::Paren(p) => self.slot(&p.expr),
            Expr::Path(p) if p.qself.is_none() => self.local(&p.path.get_ident()?.to_string()),
            _ => None,
        }
    }

    pub(super) fn data_place(&self, expr: &Expr) -> Option<usize> {
        if let Expr::Field(f) = expr {
            let i = self.data_place(&f.base)?;
            return self.s.data[i]
                .fields
                .iter()
                .find(|(k, _)| *k == member(&f.member))?
                .1
                .aggregate();
        }
        self.s.locals[self.slot(expr)?].1.aggregate()
    }

    pub(super) fn movable(&self, v: &Val) -> bool {
        match v {
            Val::Data(id) => !self.program.local.layouts[&self.s.data[*id].ty].copy,
            Val::Guard(_)
            | Val::Cursor(_)
            | Val::Vector
            | Val::Own(_)
            | Val::Boxed(_)
            | Val::Sequence(_, true) => true,
            Val::Sum(_, inner) => self.movable(inner),
            _ => false,
        }
    }

    // Derived Copy creates a fresh place, including each nested value.
    pub(super) fn copy_value(&mut self, value: Val, at: Span) -> Run {
        match value {
            Val::Data(id) => {
                self.tick(at)?;
                let data = self.s.data[id].clone();
                if !self.program.local.layouts[&data.ty].copy {
                    return unknown(at, "PARTIAL_MOVE");
                }
                let mut fields = vec![];
                for (k, v) in data.fields {
                    fields.push((k, self.copy_value(v, at)?));
                }
                Ok(self.register_data(data.ty, data.variant, fields, false))
            }
            Val::Sum(tag, inner) => Ok(Val::sum(tag, self.copy_value(*inner, at)?)),
            _ => Ok(value),
        }
    }

    // The type or a single variant path, never an unrelated associated item.
    pub(super) fn managed(&self, path: &str) -> Option<(String, Option<String>)> {
        let layouts = &self.program.local.layouts;
        if let Some(layout) = layouts.get(path) {
            return layout.managed.then(|| (path.into(), None));
        }
        let (ty, name) = path.rsplit_once("::")?;
        let l = layouts.get(ty)?;
        (l.managed && l.variants.contains_key(name)).then(|| (ty.into(), Some(name.into())))
    }

    pub(super) fn data_input(&mut self, ty: &str, key: &str, borrowed: bool, at: Span) -> Run {
        self.tick(at)?;
        let layout = &self.program.local.layouts[ty];
        let (variant, fields) = if layout.variants.is_empty() {
            (None, &layout.fields)
        } else {
            let k = self.choose(layout.variants.len())?;
            let (v, fields) = layout.variants.iter().nth(k).unwrap();
            self.s.trace.push(format!("{key}={v}"));
            (Some(v.clone()), fields)
        };
        let mut values = Vec::new();
        for (name, kind) in fields {
            let label = format!("{key}.{name}");
            self.tick(at)?;
            let v = match kind {
                Field::Vec(_) | Field::String => self.sequence_input(kind, &label, borrowed, at)?,
                Field::Boxed(inner) => self.box_input(inner, &label, borrowed, at)?,
                Field::Scalar(t) if matches!(t.as_str(), "f32" | "f64") => {
                    Val::Float(floats::Float::input(t, &label).unwrap())
                }
                Field::Scalar(t) if t == "char" => Val::Char(None, self.choose(4)? + 1),
                Field::Scalar(t) if t == "bool" => Val::Bool(self.flag(&label)?),
                Field::Scalar(t) => Num::named(t, &label).map_or(Val::Inert, Val::Int),
                Field::Static => Val::Inert,
                Field::Unit => Val::Unit,
                Field::Fixed(t, n)
                    if self.program.rules == Rules::V10 && *n <= 256 && self.scalar_record(ty) =>
                {
                    let mut cells = Vec::with_capacity(*n);
                    for i in 0..*n {
                        self.tick(at)?;
                        let Some(v) = Num::named(t, &format!("{label}[{i}]")) else {
                            return unknown(at, "FIXED_ELEMENT");
                        };
                        cells.push(Val::Int(v));
                    }
                    Val::Fixed(cells)
                }
                Field::Fixed(..) => return unknown(at, "FIXED_PLACE_REQUIRED"),
                Field::Storage => Val::Vector,
                Field::Sum => Val::Inert,
                Field::Local(id) if self.program.local.layouts[id].managed => {
                    self.data_input(id, &label, borrowed, at)?
                }
                Field::Local(id) if self.program.enums.contains_key(id) => {
                    let tags = &self.program.enums[id];
                    let i = self.choose(tags.len())?;
                    Val::Tag(id.clone(), tags.iter().nth(i).unwrap().clone())
                }
                Field::Local(id) => self.plain_input(id.clone(), &label, at)?,
            };
            values.push((name.clone(), v));
        }
        Ok(self.register_data(ty.into(), variant, values, borrowed))
    }

    fn register_data(
        &mut self,
        ty: String,
        variant: Option<String>,
        fields: Vec<(String, Val)>,
        borrowed: bool,
    ) -> Val {
        let id = self.s.data.len();
        self.s.data.push(Aggregate {
            ty,
            variant,
            fields,
            phase: if borrowed {
                Phase::Borrowed
            } else {
                Phase::Live
            },
        });
        if borrowed {
            Val::Loan(id)
        } else {
            Val::Data(id)
        }
    }

    fn typed_field(&mut self, kind: &Field, mut value: Val, at: Span) -> Run {
        if self.program.rules == Rules::V10 {
            if let (Field::Fixed(ty, n), Val::Fixed(cells)) = (kind, &mut value) {
                if cells.len() != *n || *n > 256 {
                    return unknown(at, "FIXED_LENGTH");
                }
                for cell in cells {
                    cell.bind_scalar(ty, at)?;
                }
                return Ok(value);
            }
        }
        match (kind, &value) {
            (Field::Vec(_) | Field::String, Val::Sequence(id, true)) => {
                self.type_sequence(*id, kind, at)?
            }
            (Field::Boxed(inner), Val::Boxed(id)) => self.typed_box(*id, inner, at)?,
            (Field::Scalar(t), Val::Char(..)) if t == "char" => (),
            (Field::Scalar(t), Val::Int(n)) if Num::named(t, "").is_some() => {
                return Ok(Val::Int(n.typed(t)))
            }
            (Field::Scalar(t), Val::Bool(_)) if t == "bool" => (),
            (Field::Scalar(t), Val::Float(v)) => {
                return v.typed(t).map(Val::Float).ok_or(Signal::Stop(
                    "UNKNOWN",
                    "NOMINAL_FIELD",
                    at,
                ))
            }
            (Field::Scalar(t), Val::Unit) if t == "char" => (),
            (Field::Static, Val::Text(_) | Val::StrArg(_) | Val::Bytes(_) | Val::Inert)
            | (Field::Unit, Val::Unit)
            | (Field::Storage, Val::Vector | Val::Inert)
            | (Field::Sum | Field::Storage, Val::Sum(..)) => (),
            (Field::Local(t), Val::Data(id)) if &self.s.data[*id].ty == t => (),
            (Field::Local(t), Val::Plain(id, _) | Val::Tag(id, _)) if id == t => (),
            _ => return unknown(at, "NOMINAL_FIELD"),
        }
        Ok(value)
    }

    pub(super) fn assemble(&mut self, path: &str, values: Vec<(String, Val)>, at: Span) -> Run {
        let Some((ty, variant)) = self.managed(path) else {
            return unknown(at, "STRUCT_PATH");
        };
        let layout = &self.program.local.layouts[&ty];
        let fields = match &variant {
            Some(name) => &layout.variants[name],
            None if layout.variants.is_empty() => &layout.fields,
            None => return unknown(at, "UNMODELED_VARIANT"),
        };
        let mut by_name: BTreeMap<_, _> = values.into_iter().collect();
        if by_name.len() != fields.len() {
            return unknown(at, "NOMINAL_FIELD");
        }
        let mut ordered = vec![];
        for (key, kind) in fields {
            let Some(v) = by_name.remove(key) else {
                return unknown(at, "NOMINAL_FIELD");
            };
            ordered.push((key.clone(), self.typed_field(kind, v, at)?));
        }
        Ok(self.register_data(ty, variant, ordered, false))
    }

    pub(super) fn aggregate_ctor(&mut self, f: &Function, s: &syn::ExprStruct, path: &str) -> Run {
        if s.rest.is_some() || s.qself.is_some() || !s.attrs.is_empty() {
            return unknown(s.span(), "STRUCT_UPDATE");
        }
        // Evaluate in source order. An early exit cleans the initialized
        // prefix in reverse, without running the incomplete parent's Drop.
        if s.fields.iter().any(|field| !field.attrs.is_empty()) {
            return unknown(s.span(), "FIELD_ATTRIBUTE");
        }
        let values = self.operands(f, None, s.fields.iter().map(|field| &field.expr))?;
        let values = s
            .fields
            .iter()
            .map(|field| member(&field.member))
            .zip(values)
            .collect();
        self.assemble(path, values, s.span())
    }

    // A tuple pattern binds independent copies. Borrow patterns, partial
    // moves, enum cases and user Clone implementations are not shortcuts.
    pub(super) fn bind_copy_tuple(
        &mut self,
        f: &Function,
        pat: &syn::PatTupleStruct,
        v: Val,
    ) -> Run<()> {
        let at = pat.span();
        let Val::Data(id) = v else {
            return unknown(at, "TUPLE_COPY");
        };
        let data = &self.s.data[id];
        if pat.qself.is_some()
            || !pat.attrs.is_empty()
            || data.phase != Phase::Live
            || data.variant.is_some()
            || self.movable(&v)
            || self.program.resolve(&f.module, &pat.path).as_ref().ok() != Some(&data.ty)
            || pat.elems.len() != data.fields.len()
        {
            return unknown(at, "TUPLE_COPY");
        }
        for (index, part) in pat.elems.iter().enumerate() {
            let value = self.read_member(id, &index.to_string(), at)?;
            match part {
                syn::Pat::Ident(b)
                    if b.by_ref.is_none() && b.subpat.is_none() && b.attrs.is_empty() =>
                {
                    self.s.locals.push((b.ident.to_string(), value));
                }
                syn::Pat::Wild(w) if w.attrs.is_empty() => self.dispose(value, at)?,
                _ => return unknown(at, "TUPLE_COPY"),
            }
        }
        self.dispose(v, at)
    }

    pub(super) fn read_member(&mut self, id: usize, name: &str, at: Span) -> Run {
        let Some((_, v)) = self.s.data[id].fields.iter().find(|(k, _)| k == name) else {
            return unknown(at, "FIELD");
        };
        if self.movable(v) || matches!(v, Val::Loan(_)) {
            return unknown(at, "PARTIAL_MOVE");
        }
        self.copy_value(v.clone(), at)
    }

    pub(super) fn replace_member(&mut self, id: usize, name: &str, v: Val, at: Span) -> Run {
        let data = &self.s.data[id];
        let Some((index, (_, kind))) = self.program.local.layouts[&data.ty]
            .fields
            .iter()
            .enumerate()
            .find(|(_, (k, _))| k == name)
        else {
            return unknown(at, "FIELD");
        };
        let new = self.typed_field(kind, v, at)?;
        if self.s.data[id].phase == Phase::Borrowed && self.movable(&new) {
            return unknown(at, "BORROWED_REPLACEMENT");
        }
        let old = std::mem::replace(&mut self.s.data[id].fields[index].1, Val::Moved);
        self.dispose(old, at)?;
        self.s.data[id].fields[index].1 = new;
        Ok(Val::Unit)
    }

    pub(super) fn drop_data(&mut self, id: usize, at: Span) -> Run<()> {
        let data = &mut self.s.data[id];
        if data.phase != Phase::Live {
            return unknown(at, "DUPLICATE_OWNER");
        }
        data.phase = Phase::Dropping;
        let ty = data.ty.clone();
        if let Some(body) = self.program.drops.get(&ty) {
            self.s.trace.push(format!("drop {ty}"));
            self.invoke(&format!("{ty}::<Drop>"), body, Some(vec![Val::Loan(id)]))?;
        }
        let data = &mut self.s.data[id];
        let path = data
            .variant
            .as_ref()
            .map_or(ty.clone(), |v| format!("{ty}::{v}"));
        for (name, v) in std::mem::take(&mut data.fields) {
            if self.movable(&v) {
                self.s.trace.push(format!("field {path}.{name}"));
            }
            self.dispose(v, at)?;
        }
        self.s.data[id].phase = Phase::Released;
        Ok(())
    }

    pub(super) fn transfer(&mut self, v: &Val, at: Span) -> Run<()> {
        match v {
            Val::Data(i) => {
                let data = &mut self.s.data[*i];
                if data.phase != Phase::Live {
                    return unknown(at, "DUPLICATE_OWNER");
                }
                data.phase = Phase::Returned;
                for (_, child) in std::mem::take(&mut data.fields) {
                    self.transfer(&child, at)?;
                }
            }
            Val::Sum(_, inner) => self.transfer(inner, at)?,
            Val::Boxed(id) => self.transfer_box(*id, at)?,
            Val::Sequence(id, true) => self.transfer_sequence(*id, at)?,
            Val::Loan(_)
            | Val::Sequence(_, false)
            | Val::View(..)
            | Val::Item(..)
            | Val::BoxLoan(_) => return unknown(at, "BORROW_ESCAPE"),
            _ => (),
        }
        Ok(())
    }

    pub(super) fn finish_data(&mut self, out: &Val, at: Span) -> Run<()> {
        self.transfer(out, at)?;
        self.check_boxes(at)?;
        if self.s.data.iter().any(|d| {
            matches!(d.phase, Phase::Live | Phase::Dropping)
                && !self.program.local.layouts[&d.ty].copy
        }) {
            return unknown(at, "TEMPORARY_DROP_ORDER");
        }
        Ok(())
    }
}
