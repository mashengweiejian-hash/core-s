use super::aggregates::member;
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
        let target = if self.program.rules.supports_v5() && s.path.is_ident("Self") {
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
        if self.managed(&ty).is_some() {
            return self.aggregate_ctor(f, s, &ty);
        }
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
        if let Some(id) = self.data_place(&field.base) {
            return self.read_member(id, &member(&field.member), field.span());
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
        if self.program.rules.supports_v6() && matches!(a.left.as_ref(), Expr::Infer(_)) {
            self.discard(f, &a.right)?;
            return Ok(Val::Unit);
        }
        let value = self.eval(f, &a.right)?;
        if self.program.rules.supports_v6()
            && self.store_projection(f, &a.left, &value, None, a.span())?
        {
            return Ok(Val::Unit);
        }
        if self.program.rules.supports_v5() {
            if let Expr::Index(i) = a.left.as_ref() {
                return self.store_byte(f, i, value);
            }
        }
        if let Expr::Path(p) = a.left.as_ref() {
            let Some(slot) = p.path.get_ident().and_then(|i| self.local(&i.to_string())) else {
                return unknown(a.span(), "ASSIGN_PLACE");
            };
            if self.program.rules.supports_v6()
                && (matches!(self.s.locals[slot].1, Val::Uninit | Val::Moved)
                    || matches!(
                        value,
                        Val::Data(_)
                            | Val::Sum(..)
                            | Val::Vector
                            | Val::Own(_)
                            | Val::Boxed(_)
                            | Val::Sequence(_, true)
                    ))
            {
                let old = std::mem::replace(&mut self.s.locals[slot].1, Val::Moved);
                self.dispose(old, a.span())?;
                self.s.locals[slot].1 = value;
                return Ok(Val::Unit);
            }
            if matches!(value, Val::Tainted) {
                // Facts about the old version may still describe independent
                // copies, but no longer describe this place.
                if !matches!(self.s.locals[slot].1, Val::Int(_) | Val::Tainted) {
                    return unknown(a.span(), "ASSIGN_ALIAS");
                }
                self.s.locals[slot].1 = Val::Tainted;
                return Ok(Val::Unit);
            }
            if let Val::Float(next) = &value {
                let Val::Float(prior) = &self.s.locals[slot].1 else {
                    return unknown(a.span(), "FLOAT_TYPE");
                };
                self.s.locals[slot].1 = Val::Float(next.assign_to(prior, a.span())?);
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
        if let Some(id) = self.data_place(&field.base) {
            return self.replace_member(id, &member(&field.member), value, a.span());
        }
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
        if self.program.rules.supports_v6() {
            match v {
                Val::Guard(id) => return self.drop_guard(id, at),
                Val::Cursor(id) => return self.drop_cursor(id, at),
                Val::Data(id) => return self.drop_data(id, at),
                Val::Boxed(id) => return self.drop_box(id, at),
                Val::Sequence(id, true) => return self.drop_sequence(id, at),
                Val::Sum(_, payload) => return self.dispose(*payload, at),
                Val::Vector => self.s.trace.push("release storage".into()),
                _ => {}
            }
        }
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
        if self.s.guards.iter().any(|t| t.live || !t.disposed) {
            return unknown(at, "GUARD_ESCAPE");
        }
        for id in 0..self.s.objects.len() {
            if !self.s.objects[id].disposed {
                self.discharge(id, at, "UNPAID_AT_EXIT")?;
                return unknown(at, "TEMPORARY_DROP_ORDER");
            }
        }
        Ok(())
    }
}

impl Machine<'_> {
    // A wildcard binding inspects no local place. A value expression, including a
    // returned guard, materializes an owned temporary at this statement instead.
    pub(super) fn discard(&mut self, f: &Function, e: &Expr) -> Run<()> {
        if self.slot(e).is_some() || self.data_place(e).is_some() {
            return Ok(());
        }
        if let Expr::Paren(p) = e {
            return self.discard(f, &p.expr);
        }
        let v = self.eval_value(f, e, false)?;
        self.dispose(v, e.span())
    }
    pub(super) fn end_temps(&mut self, base: usize, at: Span) -> Run<()> {
        while self.s.temps.len() > base {
            let temp = self.s.temps.pop().unwrap();
            self.dispose(temp, at)?;
        }
        Ok(())
    }
    pub(super) fn condition(&mut self, f: &Function, expr: &Expr) -> Run<bool> {
        let base = self.s.temps.len();
        let result = self.boolean(f, expr);
        if result.as_ref().err().is_none_or(Signal::exits_scope) {
            self.end_temps(base, expr.span())?;
        }
        result
    }
    pub(super) fn test_tag(v: &Val, name: &str, at: Span) -> Run {
        let Val::Sum(tag, _) = v else {
            return unknown(at, "SUM_RECEIVER");
        };
        Ok(Val::Bool(matches!(
            (*tag, name),
            ("Some", "is_some") | ("None", "is_none") | ("Ok", "is_ok") | ("Err", "is_err")
        )))
    }
}

// On a nonlocal exit, initialized operands are destroyed in reverse order
// before the enclosing statement drops its borrowed temporaries. A complete
// argument list instead passes ownership to the callee or constructed value.
impl Machine<'_> {
    pub(super) fn operands<'a>(
        &mut self,
        f: &Function,
        receiver: Option<Val>,
        exprs: impl Iterator<Item = &'a Expr>,
    ) -> Run<Vec<Val>> {
        let mut values: Vec<_> = receiver.into_iter().collect();
        let modern = self.program.rules.supports_v6();
        for expr in exprs {
            if !modern
                && values.iter().any(|v| v.id().is_some())
                && !matches!(expr, Expr::Path(_) | Expr::Lit(_))
            {
                return unknown(expr.span(), "ARGUMENT_TEMPORARY");
            }
            match self.eval(f, expr) {
                Ok(v) => values.push(v),
                Err(e) => {
                    if modern && e.exits_scope() {
                        for value in values.into_iter().rev() {
                            self.dispose(value, expr.span())?;
                        }
                    }
                    return Err(e);
                }
            }
        }
        Ok(values)
    }
}
