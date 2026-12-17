//! Typed leaf coordinates, rooted at the unique record passed by &mut.
//! Parent writes first evaluate all RHS leaves and then replace the subtree.
use super::*;
use syn::{ExprField, Member};
#[derive(Clone, Default, PartialEq)]
pub(super) struct Record(BTreeMap<String, (String, Val)>);
impl Record {
    pub(super) fn nested(&self) -> bool {
        self.0.keys().any(|k| k.contains('.'))
    }
}
impl Machine<'_> {
    pub(super) fn record_input(&mut self, f: &Function, ty: &Type, key: &str) -> Run {
        let Type::Path(t) = ty else {
            return unknown(ty.span(), "RECORD_TYPE");
        };
        let target = self
            .program
            .resolve(&f.module, &t.path)
            .map_err(|_| Signal::Stop("UNKNOWN", "UNSUPPORTED_SIGNATURE", ty.span()))?;
        if !self.program.records.contains_key(&target) {
            return unknown(ty.span(), "UNSUPPORTED_SIGNATURE");
        }
        let mut record = Record::default();
        self.layout(&target, key, "", &mut record, ty.span())?;
        let id = self.s.records.len();
        self.s.records.push(record);
        Ok(Val::Record(id))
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
                    let slot = self.local(&p.path.get_ident()?.to_string())?;
                    let Val::Record(id) = self.s.locals[slot].1 else {
                        return None;
                    };
                    names.reverse();
                    return Some((id, names.join(".")));
                }
                Expr::Field(n) if self.program.rules.supports_v2() && names.len() < 3 => {
                    current = n
                }
                _ => return None,
            }
        }
    }
    pub(super) fn read_leaf(&mut self, id: usize, name: &str, at: Span) -> Run {
        self.s.projected |= name.contains('.');
        match self.s.records[id].0.get(name) {
            Some((_, v)) => Ok(v.clone()),
            None => unknown(at, "RECORD_FIELD"),
        }
    }
    pub(super) fn write_field(&mut self, id: usize, name: String, value: Val, at: Span) -> Run {
        let Some((width, old)) = self.s.records[id].0.get_mut(&name) else {
            return unknown(at, "RECORD_FIELD");
        };
        *old = match value {
            Val::Int(n) if width != "bool" => Val::Int(n.typed(width)),
            Val::Bool(b) if width == "bool" => Val::Bool(b),
            _ => return unknown(at, "RECORD_VALUE"),
        };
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
            let path = format!("{prefix}.{n}");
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
        let mut values = BTreeMap::new();
        self.gather(f, prefix, s, &mut values)?;
        let child = format!("{prefix}.");
        if values.is_empty()
            || self.s.records[id]
                .0
                .keys()
                .any(|name| name.starts_with(&child) && !values.contains_key(name))
        {
            return unknown(s.span(), "PARTIAL_RECORD");
        }
        for (name, v) in values {
            self.write_field(id, name, v, s.span())?;
        }
        Ok(Val::Unit)
    }
}
