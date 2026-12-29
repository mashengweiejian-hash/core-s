//! Typed leaf coordinates, rooted at the unique record passed by &mut.
//! Parent writes first evaluate all RHS leaves and then replace the subtree.
use super::*;
use crate::layout::Field;
use syn::{ExprField, Member};
#[derive(Clone, Default, PartialEq)]
pub(super) struct Record(BTreeMap<String, (String, Val)>, String, String);

// A checked read permits one *modelled* cursor assignment. This adds no
// numeric facts and never asserts that a lock protects a hardware resource.
pub(super) struct GuardedRead {
    root: usize,
    cursor: String,
    sequence: usize,
    revision: usize,
    ticket: usize,
}

#[derive(Clone, Debug, PartialEq)]
pub(super) struct Place {
    root: usize,
    path: String,
}

impl Place {
    fn covers(&self, other: &Self) -> bool {
        self.root == other.root
            && (self.path.is_empty()
                || self.path == other.path
                || other
                    .path
                    .strip_prefix(&self.path)
                    .is_some_and(|s| s.starts_with('.')))
    }
}
fn join(base: &str, leaf: &str) -> String {
    if base.is_empty() {
        leaf.to_owned()
    } else if leaf.is_empty() {
        base.to_owned()
    } else {
        format!("{base}.{leaf}")
    }
}
impl Record {
    pub(super) fn nested(&self) -> bool {
        self.0.keys().any(|k| k.contains('.'))
    }
}
impl Machine<'_> {
    // Preserve the versioned leaf model for &mut records. A flattened
    // replacement may bypass drop glue, so check every reachable layout,
    // including nested fields, against the exact record representation.
    pub(super) fn scalar_record(&self, root: &str) -> bool {
        let mut work = vec![root.to_owned()];
        let mut seen = BTreeSet::new();
        while let Some(id) = work.pop() {
            if !seen.insert(id.clone()) {
                continue;
            }
            let (Some(layout), Some(fields), Some((module, _))) = (
                self.program.local.layouts.get(&id),
                self.program.records.get(&id),
                id.rsplit_once("::"),
            ) else {
                return false;
            };
            if layout.release
                || layout.custom
                || !layout.variants.is_empty()
                || fields.len() != layout.fields.len()
            {
                return false;
            }
            for (name, kind) in &layout.fields {
                let Some(spelling) = fields.get(name) else {
                    return false;
                };
                match kind {
                    Field::Scalar(ty)
                        if spelling == ty && (ty == "bool" || Num::named(ty, "leaf").is_some()) => {
                    }
                    Field::Fixed(t, n)
                        if self.program.rules.supports_v8()
                            && syn::parse_str::<Type>(spelling)
                                .ok()
                                .and_then(|a| crate::layout::fixed_array(&a))
                                == Some((t.clone(), *n)) => {}
                    Field::Local(child)
                        if syn::parse_str(spelling)
                            .ok()
                            .and_then(|p| self.program.resolve(module, &p).ok())
                            .as_ref()
                            == Some(child) =>
                    {
                        work.push(child.clone());
                    }
                    _ => return false,
                }
            }
        }
        true
    }

    pub(super) fn record_input(&mut self, f: &Function, ty: &Type, key: &str) -> Run {
        let Type::Path(t) = ty else {
            return unknown(ty.span(), "RECORD_TYPE");
        };
        if self.program.rules.supports_v3() {
            if let Some(ty) = t.path.get_ident().map(ToString::to_string) {
                if let Some(n) = Num::named(&ty, key) {
                    let mut record = Record(BTreeMap::new(), key.to_owned(), ty.clone());
                    record.0.insert(String::new(), (ty, Val::Int(n)));
                    return Ok(self.register(record));
                }
            }
        }
        let target = self
            .program
            .resolve(&f.module, &t.path)
            .map_err(|_| Signal::Stop("UNKNOWN", "UNSUPPORTED_SIGNATURE", ty.span()))?;
        if self.program.rules.supports_v6()
            && self.program.local.plain.contains(&target)
            && !self.program.records.contains_key(&target)
            && !self.program.enums.contains_key(&target)
        {
            return Ok(self.register(Record(BTreeMap::new(), key.into(), target)));
        }
        if !self.program.records.contains_key(&target) {
            return unknown(ty.span(), "UNSUPPORTED_SIGNATURE");
        }
        self.record_root(&target, key, ty.span())
    }
    pub(super) fn record_root(&mut self, target: &str, key: &str, at: Span) -> Run {
        let mut record = Record(BTreeMap::new(), key.to_owned(), target.to_owned());
        self.layout(target, key, "", &mut record, at)?;
        Ok(self.register(record))
    }
    pub(super) fn receiver_type<'a>(&'a self, value: &'a Val) -> Option<&'a str> {
        match value {
            Val::Record(p) if p.path.is_empty() => Some(&self.s.records[p.root].2),
            Val::Plain(id, _) => Some(id),
            Val::Data(i) | Val::Loan(i) => Some(&self.s.data[*i].ty),
            _ => None,
        }
    }
    fn register(&mut self, record: Record) -> Val {
        let root = self.s.records.len();
        self.s.records.push(record);
        Val::Record(Place {
            root,
            path: String::new(),
        })
    }
    pub(super) fn check_disjoint(args: &[Val], at: Span) -> Run<()> {
        for (i, arg) in args.iter().enumerate() {
            if let Some(id) = arg.sequence_id() {
                if args[..i].iter().any(|v| v.sequence_id() == Some(id)) {
                    return unknown(at, "OVERLAPPING_MUT");
                }
            }
            if let Val::Record(place) = arg {
                if args[..i]
                    .iter()
                    .any(|v| matches!(v,Val::Record(p) if p.covers(place)||place.covers(p)))
                {
                    return unknown(at, "OVERLAPPING_MUT");
                }
            }
        }
        Ok(())
    }
    pub(super) fn referent(&self, expr: &Expr) -> Option<(usize, String)> {
        let Expr::Path(p) = expr else { return None };
        let i = self.local(&p.path.get_ident()?.to_string())?;
        let Val::Record(place) = &self.s.locals[i].1 else {
            return None;
        };
        Some((place.root, place.path.clone()))
    }
    pub(super) fn location_of(&self, expr: &Expr) -> Option<(usize, String)> {
        match expr {
            Expr::Field(field) => self.projection(field),
            Expr::Unary(u) if matches!(u.op, syn::UnOp::Deref(_)) => self.referent(&u.expr),
            Expr::Paren(p) => self.location_of(&p.expr),
            _ => None,
        }
    }
    pub(super) fn borrow_mut(&mut self, expr: &Expr) -> Run {
        if self.program.rules.supports_v6() {
            if let Some(v) = self.sequence_place(expr) {
                return Ok(v);
            }
            if let Some(id) = self.box_place(expr) {
                return Ok(Val::BoxLoan(id));
            }
        }
        if let Some(id) = self.data_place(expr) {
            return Ok(Val::Loan(id));
        }
        // Promote a local scalar layout on its first explicit mutable
        // borrow. Both the caller and the callee retain the same place.
        if self.program.rules.supports_v6() {
            if let Expr::Path(p) = expr {
                if let Some(slot) = p.path.get_ident().and_then(|i| self.local(&i.to_string())) {
                    if let Val::Plain(ty, data) = &self.s.locals[slot].1 {
                        let mut fields = BTreeMap::new();
                        for (field, v) in data {
                            let Some(width) =
                                self.program.records.get(ty).and_then(|m| m.get(field))
                            else {
                                return unknown(expr.span(), "NOMINAL_FIELD");
                            };
                            fields.insert(field.clone(), (width.clone(), v.clone()));
                        }
                        let key = format!("local#{}", self.s.records.len());
                        let value = self.register(Record(fields, key, ty.clone()));
                        self.s.locals[slot].1 = value.clone();
                        return Ok(value);
                    }
                }
            }
        }
        if self.program.rules.supports_v3() {
            if let Some((root, path)) = self.location_of(expr) {
                return Ok(Val::Record(Place { root, path }));
            }
        }
        Ok(Val::Ref(self.place(expr)?))
    }
    fn layout(
        &mut self,
        target: &str,
        key: &str,
        prefix: &str,
        r: &mut Record,
        at: Span,
    ) -> Run<()> {
        if prefix.matches('.').count() >= 3 {
            return unknown(at, "RECORD_DEPTH");
        }
        let Some(fields) = self.program.records.get(target) else {
            return unknown(at, "RECORD_FIELD");
        };
        let module = target.rsplit_once("::").unwrap().0;
        for (field, width) in fields {
            self.tick(at)?;
            let name = format!("{prefix}{field}");
            let term = format!("{key}.{name}");
            if self.program.rules.supports_v8() && width.starts_with('[') {
                if !self.scalar_record(target) || !prefix.is_empty() {
                    return unknown(at, "FIXED_RECORD_LAYOUT");
                }
                let Some((t, n)) = syn::parse_str::<Type>(width)
                    .ok()
                    .and_then(|a| crate::layout::fixed_array(&a))
                else {
                    return unknown(at, "FIXED_RECORD_LAYOUT");
                };
                r.0.insert(name, (width.clone(), self.fixed_sequence(t, n)));
                continue;
            }
            let value = if let Some(n) = Num::named(width, &term) {
                Val::Int(n)
            } else if self.program.rules.supports_v2() && width == "bool" {
                Val::Bool(self.flag(&term)?)
            } else if self.program.rules.supports_v2() {
                let child = syn::parse_str(width)
                    .ok()
                    .and_then(|p| self.program.resolve(module, &p).ok())
                    .ok_or(Signal::Stop("UNKNOWN", "RECORD_FIELD", at))?;
                self.layout(&child, key, &format!("{name}."), r, at)?;
                continue;
            } else {
                return unknown(at, "RECORD_FIELD");
            };
            r.0.insert(name, (width.clone(), value));
        }
        Ok(())
    }
    pub(super) fn projection(&self, field: &ExprField) -> Option<(usize, String)> {
        let mut names = vec![];
        let mut current = field;
        loop {
            let Member::Named(n) = &current.member else {
                return None;
            };
            names.push(n.to_string());
            match &*current.base {
                Expr::Path(p) if p.qself.is_none() => {
                    let (root, base) = self.referent(&current.base)?;
                    names.reverse();
                    return Some((root, join(&base, &names.join("."))));
                }
                Expr::Field(n) if self.program.rules.supports_v2() && names.len() < 3 => {
                    current = n
                }
                _ => return None,
            }
        }
    }
    pub(super) fn record_sequence(&self, field: &ExprField) -> Option<Val> {
        let (root, path) = self.projection(field)?;
        let (_, v @ Val::Sequence(..)) = self.s.records[root].0.get(&path)? else {
            return None;
        };
        Some(v.clone())
    }
    pub(super) fn read_leaf(&mut self, id: usize, name: &str, at: Span) -> Run {
        self.s.projected |= name.contains('.');
        match self.s.records[id].0.get(name) {
            // A by-value copy of an array must not become a mutable alias.
            Some((_, Val::Sequence(..))) => unknown(at, "FIXED_FIELD_ESCAPE"),
            Some((_, v)) => Ok(v.clone()),
            None => unknown(at, "RECORD_FIELD"),
        }
    }
    pub(super) fn guarded_slot(&mut self, expr: &syn::ExprIndex, sequence: usize) {
        self.s.guarded_read = None;
        if !self.program.rules.supports_v8() || self.s.stack.len() != 1 {
            return;
        }
        let Some(ticket) = self.s.guards.iter().rposition(|g| g.live && !g.disposed) else {
            return;
        };
        let (Expr::Field(array), Expr::Field(index)) = (&*expr.expr, &*expr.index) else {
            return;
        };
        let (Some((root, field)), Some((owner, cursor))) =
            (self.projection(array), self.projection(index))
        else {
            return;
        };
        let fields = &self.s.records[root].0;
        if root == owner
            && fields.get(&field).and_then(|(_, v)| v.sequence_id()) == Some(sequence)
            && fields.get(&cursor).is_some_and(|(ty, _)| ty == "usize")
        {
            self.s.guarded_read = Some(GuardedRead {
                root,
                cursor,
                sequence,
                ticket,
                revision: self.s.sequences[sequence].revision,
            });
        }
    }

    fn consumes_read(&mut self, id: usize, name: &str, value: &Val) -> bool {
        let (Some(read), Val::Int(n)) = (self.s.guarded_read.take(), value) else {
            return false;
        };
        let slot = &self.s.sequences[read.sequence];
        let guard = &self.s.guards[read.ticket];
        let next = n.narrowed(&self.s);
        read.root == id
            && read.cursor == name
            && self.s.stack.len() == 1
            && guard.live
            && !guard.disposed
            && read.revision == slot.revision
            && slot.len.exact()
            && next.low >= 0
            && next.high < slot.len.low
    }

    pub(super) fn write_field(&mut self, id: usize, name: String, value: Val, at: Span) -> Run {
        if self.program.rules.supports_v8() {
            // Unguarded read/pop remains outside the model. In either
            // supported case the assignment creates a fresh scalar version.
            let consumed = self.consumes_read(id, &name, &value);
            let mut slots = self.s.records[id]
                .0
                .values()
                .filter_map(|(_, v)| v.sequence_id())
                .peekable();
            if !consumed
                && slots.peek().is_some()
                && !slots.any(|i| self.s.sequences[i].revision > 0)
            {
                return unknown(at, "UNPAIRED_FIELD_WRITE");
            }
        }
        let Some((width, _)) = self.s.records[id].0.get(&name) else {
            return unknown(at, "RECORD_FIELD");
        };
        if width.starts_with('[') {
            return unknown(at, "FIXED_FIELD_REPLACE");
        }
        let next = match value {
            Val::Int(n) if width != "bool" => {
                let typed = n.typed(width);
                if self.program.rules.supports_v3() {
                    let key = join(&self.s.records[id].1, &name);
                    let fresh = self.s.domain.fresh(&key);
                    Val::Int(self.version(typed, &fresh, at)?)
                } else {
                    Val::Int(typed)
                }
            }
            Val::Bool(b) if width == "bool" => Val::Bool(b),
            _ => return unknown(at, "RECORD_VALUE"),
        };
        self.s.records[id].0.get_mut(&name).unwrap().1 = next;
        self.s.projected |= name.contains('.');
        Ok(Val::Unit)
    }
    fn gather(
        &mut self,
        f: &Function,
        prefix: &str,
        s: &syn::ExprStruct,
        values: &mut BTreeMap<String, Val>,
    ) -> Run<()> {
        if s.rest.is_some() || s.qself.is_some() || prefix.matches('.').count() >= 3 {
            return unknown(s.span(), "RECORD_UPDATE");
        }
        for field in &s.fields {
            let Member::Named(n) = &field.member else {
                return unknown(field.span(), "RECORD_MEMBER");
            };
            let path = join(prefix, &n.to_string());
            if let Expr::Struct(child) = &field.expr {
                self.gather(f, &path, child, values)?
            } else {
                values.insert(path, self.eval(f, &field.expr)?);
            }
        }
        Ok(())
    }
    pub(super) fn replace_branch(
        &mut self,
        f: &Function,
        id: usize,
        prefix: &str,
        s: &syn::ExprStruct,
    ) -> Run {
        // Flattened mutable record views do not own their referent.
        // A subtree replacement could require nontrivial drop glue.
        if self
            .program
            .local
            .layouts
            .get(&self.s.records[id].2)
            .is_some_and(|layout| layout.custom)
        {
            return unknown(s.span(), "RECORD_DROP");
        }
        let mut values = BTreeMap::new();
        self.gather(f, prefix, s, &mut values)?;
        let child = format!("{prefix}.");
        if values.is_empty()
            || self.s.records[id].0.keys().any(|name| {
                (prefix.is_empty() || name.starts_with(&child)) && !values.contains_key(name)
            })
        {
            return unknown(s.span(), "PARTIAL_RECORD");
        }
        for (name, v) in values {
            self.write_field(id, name, v, s.span())?;
        }
        Ok(Val::Unit)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn mutable_overlap_uses_whole_segments_and_root_identity() {
        let p = |root, path: &str| {
            Val::Record(Place {
                root,
                path: path.into(),
            })
        };
        for (path, allowed) in [
            ("a", false),
            ("", false),
            ("a.b", false),
            ("a.bc", true),
            ("a.b.c", false),
            ("a.c", true),
        ] {
            let args = [p(0, "a.b"), p(0, path), p(1, "a.b")];
            assert_eq!(
                Machine::check_disjoint(&args, Span::call_site()).is_ok(),
                allowed
            );
        }
    }
}
