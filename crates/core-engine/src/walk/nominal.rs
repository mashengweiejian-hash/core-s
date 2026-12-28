use super::*;
impl Machine<'_> {
    pub(super) fn plain_input(&mut self, id: String, key: &str, at: Span) -> Run {
        let mut data = BTreeMap::new();
        if let Some(fields) = self.program.records.get(&id) {
            for (name, ty) in fields {
                let field = format!("{key}.{name}");
                let v = if ty == "bool" {
                    Val::Bool(self.flag(&field)?)
                } else if let Some(v) =
                    floats::Float::input(ty, &field).filter(|_| self.program.rules.supports_v6())
                {
                    Val::Float(v)
                } else if let Some(n) = Num::named(ty, &field) {
                    Val::Int(n)
                } else {
                    return unknown(at, "NOMINAL_FIELD");
                };
                data.insert(name.clone(), v);
            }
        }
        Ok(Val::Plain(id, data))
    }
    pub(super) fn plain_ctor(&mut self, f: &Function, s: &syn::ExprStruct, id: String) -> Run {
        if s.rest.is_some() || s.qself.is_some() {
            return unknown(s.span(), "STRUCT_UPDATE");
        }
        let mut data = BTreeMap::new();
        for field in &s.fields {
            let syn::Member::Named(name) = &field.member else {
                return unknown(field.span(), "NOMINAL_FIELD");
            };
            let Some(ty) = self
                .program
                .records
                .get(&id)
                .and_then(|r| r.get(&name.to_string()))
            else {
                return unknown(field.span(), "NOMINAL_FIELD");
            };
            let v = match self.eval(f, &field.expr)? {
                Val::Bool(b) if ty == "bool" => Val::Bool(b),
                Val::Float(v) => Val::Float(v.typed(ty).ok_or(Signal::Stop(
                    "UNKNOWN",
                    "NOMINAL_FIELD",
                    field.span(),
                ))?),
                Val::Int(n) if Num::named(ty, "").is_some() => Val::Int(n.typed(ty)),
                _ => return unknown(field.span(), "NOMINAL_FIELD"),
            };
            data.insert(name.to_string(), v);
        }
        Ok(Val::Plain(id, data))
    }
    pub(super) fn inherent(
        &mut self,
        f: &Function,
        m: &syn::ExprMethodCall,
        target: String,
        receiver: Val,
    ) -> Run {
        let Some(method) = self.program.functions.get(&target) else {
            return unknown(m.span(), "UNMODELED_METHOD");
        };
        if !self.program.local.methods.contains_key(&target)
            || method.module != f.module && !self.program.rules.supports_v6()
            || method.body.sig.receiver().is_none()
        {
            return unknown(m.span(), "METHOD_BINDING");
        }
        if self.program.rules.supports_v6()
            && (matches!(receiver, Val::Record(_)) || target.starts_with('<'))
            && crate::dispatch::signature(&method.body.sig).is_none()
        {
            return unknown(m.span(), "METHOD_BINDING");
        }
        let args = if self.program.rules.supports_v6() {
            let args = self.operands(f, Some(receiver), m.args.iter())?;
            if args.iter().skip(1).any(|v| {
                !matches!(
                    v,
                    Val::Bool(_)
                        | Val::Int(_)
                        | Val::Plain(..)
                        | Val::Text(_)
                        | Val::Data(_)
                        | Val::StrArg(_)
                        | Val::Float(_)
                        | Val::Char(..)
                        | Val::Vector
                        | Val::Sequence(..)
                        | Val::Boxed(_)
                        | Val::BoxLoan(_)
                )
            }) {
                return unknown(m.span(), "METHOD_ARGUMENT");
            }
            args
        } else {
            let mut args = vec![receiver];
            for e in &m.args {
                let v = self.eval(f, e)?;
                if !matches!(
                    v,
                    Val::Bool(_) | Val::Int(_) | Val::Plain(..) | Val::Text(_)
                ) {
                    return unknown(m.span(), "METHOD_ARGUMENT");
                }
                args.push(v);
            }
            args
        };
        if self.program.mixed.is_some() {
            self.s.callers.push(location(&f.file, m.span()));
        }
        let result = self.invoke(&target, method, Some(args));
        if self.program.mixed.is_some() {
            self.s.callers.pop();
        }
        result
    }
}
