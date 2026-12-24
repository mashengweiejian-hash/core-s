use super::*;
use syn::{ExprStruct, Member};
#[derive(Clone, PartialEq)]
pub(super) struct Object {
    pub(super) ty: String,
    pub(super) state: String,
    pub finished: bool,
    pub(super) disposed: bool,
}

impl Machine<'_> {
    pub(super) fn acquire(&mut self, ty: String, place: &str) -> Val {
        let spec = &self.program.resources[&ty].spec;
        let id = self.s.objects.len();
        self.s
            .trace
            .push(format!("{place} = {ty}#{id}:{}", spec.initial));
        self.s.objects.push(Object {
            ty,
            state: spec.initial.clone(),
            finished: false,
            disposed: false,
        });
        Val::Own(id)
    }
    pub(super) fn construct(&mut self, f: &Function, s: &ExprStruct) -> Run {
        let target = if self.program.rules == Rules::V05 && s.path.is_ident("Self") {
            self.s
                .stack
                .last()
                .and_then(|key| self.program.local.methods.get(key))
                .cloned()
                .ok_or("STRUCT_PATH")
        } else {
            self.program.resolve(&f.module, &s.path)
        };
        let Ok(ty) = target else {
            return unknown(s.span(), "STRUCT_PATH");
        };
        if self.program.local.plain.contains(&ty) {
            return self.plain_ctor(f, s, ty);
        }
        let Some(decl) = self.program.resources.get(&ty) else {
            return unknown(s.span(), "UNMODELED_STRUCT");
        };
        if s.rest.is_some() || s.qself.is_some() || !s.attrs.is_empty() {
            return unknown(s.span(), "STRUCT_UPDATE");
        }
        let mut initial = false;
        for field in &s.fields {
            if !field.attrs.is_empty() {
                return unknown(field.span(), "FIELD_ATTRIBUTE");
            }
            let value = self.eval(f, &field.expr)?;
            if matches!(&field.member,Member::Named(n) if n==&decl.spec.state) {
                initial = matches!(value, Val::Tag(e,v) if e==decl.enum_id && v==decl.spec.initial);
            } else if !matches!(value, Val::Int(_) | Val::Bool(_) | Val::Unit) {
                return unknown(field.span(), "NESTED_FIELD");
            }
        }
        if !initial {
            return Err(Signal::Stop(
                "MUST_INITIAL",
                "INVALID_CONSTRUCTION",
                s.span(),
            ));
        }
        Ok(self.acquire(ty, "new"))
    }
    pub(super) fn place(&self, e: &Expr) -> Run<usize> {
        if let Expr::Path(p) = e {
            if let Some(i) = p.path.get_ident().and_then(|s| self.local(&s.to_string())) {
                if let Some(id) = self.s.locals[i].1.id() {
                    return Ok(id);
                }
            }
        }
        unknown(e.span(), "COMPLEX_ALIAS")
    }
    pub(super) fn field(&self, e: &syn::ExprField) -> Run<usize> {
        let id = self.place(&e.base)?;
        let obj = &self.s.objects[id];
        let spec = &self.program.resources[&obj.ty].spec;
        if !matches!(&e.member,Member::Named(n) if n==&spec.state) || !e.attrs.is_empty() {
            return unknown(e.span(), "UNMODELED_FIELD");
        }
        Ok(id)
    }
    pub(super) fn state_value(&mut self, field: &syn::ExprField) -> Run {
        if let (Expr::Path(p), Member::Named(key)) = (&*field.base, &field.member) {
            if let Some(i) = p
                .path
                .get_ident()
                .and_then(|id| self.local(&id.to_string()))
            {
                if let Val::Plain(_, fields) = &self.s.locals[i].1 {
                    return fields.get(&key.to_string()).cloned().ok_or(Signal::Stop(
                        "UNKNOWN",
                        "FIELD",
                        field.span(),
                    ));
                }
            }
        }
        if let Some((id, name)) = self.projection(field) {
            return self.read_leaf(id, &name, field.span());
        }
        let obj = &self.s.objects[self.field(field)?];
        Ok(Val::Tag(
            self.program.resources[&obj.ty].enum_id.clone(),
            obj.state.clone(),
        ))
    }
    pub(super) fn assign(&mut self, f: &Function, a: &syn::ExprAssign) -> Run {
        if self.program.rules.supports_v3() {
            if let Some((root, path)) = self.location_of(&a.left) {
                if let Expr::Struct(s) = &*a.right {
                    return self.replace_branch(f, root, &path, s);
                }
                let v = self.eval(f, &a.right)?;
                return self.write_field(root, path, v, a.span());
            }
        } else if self.program.rules.supports_v2() {
            if let (Expr::Field(field), Expr::Struct(s)) = (&*a.left, &*a.right) {
                if let Some((id, name)) = self.projection(field) {
                    return self.replace_branch(f, id, &name, s);
                }
            }
        }
        let value = self.eval(f, &a.right)?;
        if self.program.rules == Rules::V05 {
            if let Expr::Index(i) = a.left.as_ref() {
                return self.store_byte(f, i, value);
            }
        }
        if let Expr::Path(p) = a.left.as_ref() {
            let Some(slot) = p.path.get_ident().and_then(|i| self.local(&i.to_string())) else {
                return unknown(a.span(), "ASSIGN_PLACE");
            };
            if matches!(value, Val::Tainted) {
                // Facts about the old version may still describe independent
                // copies, but no longer describe this place.
                if !matches!(self.s.locals[slot].1, Val::Int(_) | Val::Tainted) {
                    return unknown(a.span(), "ASSIGN_ALIAS");
                }
                self.s.locals[slot].1 = Val::Tainted;
                return Ok(Val::Unit);
            }
            if let Val::Int(n) = value {
                return self.write_number(slot, n, a.span());
            }
            if !matches!(value, Val::Bool(_)) {
                return unknown(a.span(), "ASSIGN_ALIAS");
            }
            self.s.locals[slot].1 = value;
            return Ok(Val::Unit);
        }
        let Expr::Field(field) = a.left.as_ref() else {
            return unknown(a.span(), "ASSIGN_TARGET");
        };
        if let Some((id, name)) = self.projection(field) {
            return self.write_field(id, name, value, a.span());
        }
        let id = self.field(field)?;
        let obj = &mut self.s.objects[id];
        let spec = &self.program.resources[&obj.ty];
        let Val::Tag(ty, state) = value else {
            return unknown(a.span(), "STATE_VALUE");
        };
        if ty != spec.enum_id {
            return unknown(a.span(), "STATE_TYPE");
        }
        self.s
            .trace
            .push(format!("{}#{id}:{} -> {state}", obj.ty, obj.state));
        if obj.finished {
            return Err(Signal::Stop("MUST_REPEAT", "TERMINAL_REWRITE", a.span()));
        }
        obj.finished = spec.spec.terminals.contains(&state);
        obj.state = state;
        Ok(Val::Unit)
    }
    pub(super) fn discharge(&mut self, id: usize, at: Span, reason: &'static str) -> Run<()> {
        let obj = &self.s.objects[id];
        if !obj.finished {
            self.s.trace.push(format!(
                "{}#{id}:{} expected {:?}",
                obj.ty, obj.state, self.program.resources[&obj.ty].spec.terminals
            ));
            return Err(Signal::Stop("MUST_EXIT", reason, at));
        }
        Ok(())
    }
    pub(super) fn dispose(&mut self, v: Val, at: Span) -> Run<()> {
        let Val::Own(id) = v else { return Ok(()) };
        let ty = self.s.objects[id].ty.clone();
        if self.s.objects[id].disposed {
            return unknown(at, "DUPLICATE_OWNER");
        }
        self.s.trace.push(format!("drop {ty}#{id}"));
        if let Some(f) = self.program.drops.get(&ty) {
            self.invoke(&format!("{ty}::<Drop>"), f, Some(vec![Val::Ref(id)]))?;
        }
        self.s.objects[id].disposed = true;
        self.discharge(id, at, "UNPAID_AT_DROP")
    }
    pub(super) fn cleanup(&mut self, base: usize, at: Span) -> Run<()> {
        let view = if self.program.rules.supports_v2() && !self.s.objects.is_empty() {
            self.s.locals[self.s.owner_floor..].to_vec()
        } else {
            vec![]
        };
        while self.s.locals.len() > base {
            let (_, v) = self.s.locals.pop().unwrap();
            if let Val::Own(id) = v {
                if self.program.rules.supports_v2() && !self.s.objects[id].finished {
                    self.s.witness = self.capture(id, at, &view);
                }
            }
            self.dispose(v, at)?;
        }
        Ok(())
    }
    pub(super) fn finish_root(&mut self, at: Span) -> Run<()> {
        for id in 0..self.s.objects.len() {
            if !self.s.objects[id].disposed {
                self.discharge(id, at, "UNPAID_AT_EXIT")?;
                return unknown(at, "TEMPORARY_DROP_ORDER");
            }
        }
        Ok(())
    }
}
