use super::*;
use crate::layout::Field;
use crate::resolve::ALLOC;
use syn::visit::Visit;
use syn::{ExprCall, FnArg, GenericArgument, Pat, PathArguments};

pub(crate) fn plain_sum<'a>(
    index: &Index,
    f: &Function,
    path: &'a syn::Path,
    tag: &str,
) -> Option<Vec<&'a Type>> {
    if index.rules.supports_v3() {
        let mut base = path.clone();
        base.segments.last_mut()?.arguments = PathArguments::None;
        if index.resolve(&f.module, &base).ok()? != format!("::{tag}") {
            return None;
        }
    } else if path.segments.len() != 1
        || path.leading_colon.is_some()
        || path.segments[0].ident != tag
    {
        return None;
    }
    let PathArguments::AngleBracketed(args) = &path.segments.last()?.arguments else {
        return None;
    };
    args.args
        .iter()
        .map(|t| match t {
            GenericArgument::Type(t) => Some(t),
            _ => None,
        })
        .collect()
}

impl Machine<'_> {
    fn input(&mut self, f: &Function, ty: &Type, key: &str) -> Run {
        let resolved = self.program.expand_type(&f.module, ty);
        let ty = resolved.as_ref().unwrap_or(ty);
        if self.program.rules == Rules::V10 {
            if let Type::Path(t) = ty {
                if t.path.is_ident("u128") || t.path.is_ident("i128") {
                    return Ok(words::wide_input(t.path.is_ident("i128"), key));
                }
            }
            let base = match ty {
                Type::Reference(r) if r.mutability.is_none() => r.elem.as_ref(),
                _ => ty,
            };
            if let Some((name, n)) = crate::layout::fixed_array(base) {
                if n > 256 {
                    return unknown(ty.span(), "FIXED_LENGTH");
                }
                let cells = (0..n)
                    .map(|i| Num::named(&name, &format!("{key}[{i}]")).map(Val::Int))
                    .collect::<Option<Vec<_>>>();
                return cells.map(Val::Fixed).ok_or(Signal::Stop(
                    "UNKNOWN",
                    "FIXED_ELEMENT",
                    ty.span(),
                ));
            }
        }
        if self.program.rules.supports_v6() {
            if let Some(t) = self.program.float_type(&f.module, ty) {
                return Ok(Val::Float(floats::Float::input(t, key).unwrap()));
            }
            let (base, borrowed) = match ty {
                Type::Reference(r) => (r.elem.as_ref(), true),
                other => (other, false),
            };
            if self.program.rules.supports_v8() {
                if let Type::Reference(r) = ty {
                    match base {
                        Type::Array(a)
                            if r.mutability.is_none() && matches!(&*a.elem, Type::Array(_)) =>
                        {
                            return self.matrix_input(a, key);
                        }
                        Type::Array(_) if r.mutability.is_some() => {
                            if let Some((t, n)) = crate::layout::fixed_array(base) {
                                return Ok(self.fixed_sequence(t, n));
                            }
                        }
                        Type::Slice(s)
                            if r.mutability.is_none()
                                && matches!(&*s.elem,Type::Path(t) if t.qself.is_none() && t.path.is_ident("bool")) =>
                        {
                            return self.mutable_slice(
                                Kind::Integer("bool".into()),
                                key,
                                ty.span(),
                            );
                        }
                        _ => (),
                    }
                }
            }
            if let Type::Slice(s) = base {
                if borrowed {
                    if let Some(kind) = Kind::element(&s.elem, self.program.rules) {
                        if matches!(ty, Type::Reference(r) if r.mutability.is_some()) {
                            return self.mutable_slice(kind, key, ty.span());
                        }
                        let width = self
                            .program
                            .element_width(&Field::Scalar(kind.ty().into()))
                            .ok_or(Signal::Stop("UNKNOWN", "ELEMENT_LAYOUT", ty.span()))?;
                        self.s
                            .domain
                            .intern(
                                &format!("{key}.len"),
                                0,
                                (isize::MAX as i128) / width as i128,
                            )
                            .map_err(|why| Signal::Stop("UNKNOWN", why, ty.span()))?;
                        return Ok(Val::Slice(key.into(), kind));
                    }
                }
            }
            if let Type::Path(p) = base {
                if let Ok(id) = self.program.resolve(&f.module, &p.path) {
                    if matches!(self.managed(&id), Some((_, None))) {
                        if (matches!(ty, Type::Reference(r) if r.mutability.is_some())
                            || (self.program.rules.supports_v8()
                                && borrowed
                                && self.program.local.layouts[&id]
                                    .fields
                                    .iter()
                                    .any(|(_, k)| matches!(k, Field::Fixed(..)))))
                            && self.scalar_record(&id)
                        {
                            return self.record_input(f, base, key);
                        }
                        return self.data_input(&id, key, borrowed, ty.span());
                    }
                }
                match self.program.field_kind(&f.module, base) {
                    Some(k @ (Field::Vec(_) | Field::String)) => {
                        return self.sequence_input(&k, key, borrowed, ty.span())
                    }
                    Some(Field::Boxed(inner)) => {
                        return self.box_input(&inner, key, borrowed, ty.span())
                    }
                    Some(Field::Scalar(t)) if t == "char" => {
                        return Ok(Val::Char(None, self.choose(4)? + 1))
                    }
                    _ => (),
                }
                if !borrowed
                    && matches!(
                        self.program.field_kind(&f.module, base),
                        Some(crate::layout::Field::Storage)
                    )
                    && plain_sum(self.program, f, &p.path, "Result").is_none()
                    && plain_sum(self.program, f, &p.path, "Option").is_none()
                {
                    return Ok(Val::Vector);
                }
            }
        }
        if self.program.rules.supports_v5() {
            let data = match ty {
                Type::Reference(r) if r.mutability.is_none() => r.elem.as_ref(),
                other => other,
            };
            if let Type::Path(p) = data {
                if let Ok(id) = self.program.resolve(&f.module, &p.path) {
                    if self.program.local.plain.contains(&id)
                        && !self.program.enums.contains_key(&id)
                    {
                        return self.plain_input(id, key, ty.span());
                    }
                }
            }
        }
        match ty {
            Type::Tuple(t) if t.elems.is_empty() => return Ok(Val::Unit),
            Type::Reference(r) if r.mutability.is_some() => {
                if self.program.rules.supports_v6() && matches!(&*r.elem, Type::TraitObject(_)) {
                    return unknown(ty.span(), "UNSUPPORTED_SIGNATURE");
                }
                return self.record_input(f, &r.elem, key);
            }
            Type::Reference(r) if r.mutability.is_none() => {
                if self.program.rules.supports_v5()
                    && matches!(r.elem.as_ref(),Type::Path(p) if p.path.is_ident("str"))
                {
                    if self.program.rules.supports_v6() {
                        return Ok(Val::StrArg(key.into()));
                    }
                    return Ok(Val::Text(None));
                }
                if self.program.rules.supports_v2() {
                    if let Type::Array(a) = r.elem.as_ref() {
                        if let (Type::Path(t), Expr::Lit(l)) = (&*a.elem, &a.len) {
                            if let syn::Lit::Int(i) = &l.lit {
                                if t.path.is_ident("u8") {
                                    let size = i.base10_parse::<usize>().map_err(|_| {
                                        Signal::Stop("UNKNOWN", "ARRAY_LENGTH", a.span())
                                    })?;
                                    let name = format!("{key}.len");
                                    self.s
                                        .domain
                                        .intern(&name, size as i128, size as i128)
                                        .map_err(|why| Signal::Stop("UNKNOWN", why, a.span()))?;
                                    return Ok(Val::Slice(key.into(), Kind::Array));
                                }
                            }
                        }
                    }
                }
                if let Type::Slice(s) = r.elem.as_ref() {
                    if let Some(kind) = Kind::element(&s.elem, self.program.rules) {
                        return Ok(Val::Slice(key.into(), kind));
                    }
                }
                return unknown(ty.span(), "UNSUPPORTED_SLICE");
            }
            Type::Path(t) if t.qself.is_none() => {
                let p = &t.path;
                if p.is_ident("bool") {
                    return Ok(Val::Bool(self.flag(key)?));
                }
                if let Some(i) = p.get_ident() {
                    if let Some(n) = Num::named(&i.to_string(), key) {
                        return Ok(Val::Int(n));
                    }
                    if self.program.rules.supports_v6()
                        && matches!(i.to_string().as_str(), "f32" | "f64")
                    {
                        return unknown(ty.span(), "FLOAT_TYPE");
                    }
                    if matches!(i.to_string().as_str(), "char" | "f32" | "f64") {
                        return Ok(Val::Unit);
                    }
                }
                if let Some(args) = plain_sum(self.program, f, p, "Result") {
                    if args.len() != 2
                        || !args.iter().all(|t| payload(self.program, f, t).is_some())
                    {
                        return unknown(t.span(), "RESULT_PAYLOAD");
                    }
                    let ok = self.flag(&format!("{key}.is_ok"))?;
                    let payload = self.input(f, args[usize::from(!ok)], key)?;
                    return Ok(Val::sum(if ok { "Ok" } else { "Err" }, payload));
                }
                if let Some(args) = plain_sum(self.program, f, p, "Option") {
                    if args.len() != 1 || payload(self.program, f, args[0]).is_none() {
                        return unknown(t.span(), "OPTION_PAYLOAD");
                    }
                    if self.flag(&format!("{key}.is_some"))? {
                        return Ok(Val::sum("Some", self.input(f, args[0], key)?));
                    }
                    return Ok(Val::sum("None", Val::Unit));
                }
                if let Ok(id) = self.program.resolve(&f.module, p) {
                    if self.program.resources.contains_key(&id) {
                        return Ok(self.acquire(id, key));
                    }
                    if let Some(tags) = self.program.enums.get(&id) {
                        let branch = self.choose(tags.len())?;
                        let tag = tags.iter().nth(branch).unwrap().clone();
                        self.s.trace.push(format!("{key}={tag}"));
                        return Ok(Val::Tag(id, tag));
                    }
                }
            }
            _ => {}
        }
        unknown(ty.span(), "UNSUPPORTED_SIGNATURE")
    }

    pub(super) fn invoke(&mut self, id: &str, f: &Function, args: Option<Vec<Val>>) -> Run {
        let sig = &f.body.sig;
        let at = sig.ident.span();
        let mut guard = BodyGuard {
            allow_constants: self.program.rules.supports_v6(),
            ..BodyGuard::default()
        };
        if guard.allow_constants {
            guard.visit_signature(sig);
        }
        guard.visit_block(&f.body.block);
        let instance = self.s.instances.get(id);
        let def = instance.map_or(id, |i| i.definition.as_str());
        if self.program.mixed.is_some() {
            self.s.checked.insert(def.into());
        }
        if self.program.rules.supports_v5() {
            if let Some(reason) = self.program.local_guard(f) {
                self.s.stack.push(id.into());
                return unknown(at, reason);
            }
        } else if self.program.mixed.is_some() && crate::inventory::touches_opaque(self.program, f)
        {
            return unknown(at, "UNMODELED_TYPE_OR_DROP");
        }
        if !guard.constants.is_disjoint(&guard.bindings) {
            // An unqualified pattern may test a const instead of binding
            // an irrefutable local. Never treat that test as a wildcard.
            return unknown(at, "CONST_PATTERN");
        }
        if let Some(why) = guard.why {
            return unknown(at, why);
        }
        if self.s.stack.len() >= 48 {
            return unknown(at, "STACK_LIMIT");
        }
        if self.s.stack.iter().any(|s| s == id) {
            return unknown(at, "RECURSION");
        }
        self.s.checked.insert(def.into());
        if let Some(parent) = self.s.stack.last() {
            let from = self
                .s
                .instances
                .get(parent)
                .map_or(parent, |i| &i.definition);
            self.s.edges.insert((from.clone(), def.into()));
            if instance.is_some() || from != parent {
                self.s.edges.insert((parent.clone(), id.into()));
            }
        }
        self.s.depth = self.s.depth.max(self.s.stack.len() + 1);
        let root = self.s.stack.is_empty();
        self.s.stack.push(id.into());
        let insertion = self.s.insertion.take();
        let prev = std::mem::replace(&mut self.s.file, f.file.clone());
        if sig.unsafety.is_some()
            || sig.asyncness.is_some()
            || sig.abi.is_some()
            || sig.variadic.is_some()
            || (!sig.generics.params.is_empty() && instance.is_none())
            || sig.generics.where_clause.is_some()
            // A monomorphic const fn is callable at runtime. Walk its body
            // and exits with exactly the same checks as an ordinary call.
            || (sig.constness.is_some()
                && (!self.program.rules.supports_v6() || instance.is_some()))
        {
            return unknown(at, "UNSUPPORTED_SIGNATURE");
        }
        if args.as_ref().is_some_and(|a| a.len() != sig.inputs.len()) {
            return unknown(at, "ARGUMENT_COUNT");
        }
        let base = self.s.locals.len();
        let floor = std::mem::replace(&mut self.s.owner_floor, base);
        let mut owed = vec![];
        for (i, arg) in sig.inputs.iter().enumerate() {
            let (name, v) = match arg {
                FnArg::Receiver(_) if id.ends_with("::<Drop>") => {
                    ("self".into(), args.as_ref().unwrap()[0].clone())
                }
                FnArg::Receiver(r)
                    if root && self.program.rules == Rules::V10 && r.colon_token.is_none() =>
                {
                    let Some(owner) = self.program.local.methods.get(id) else {
                        return unknown(at, "RECEIVER");
                    };
                    let val = if r.reference.is_some() && self.scalar_record(owner) {
                        self.record_root(owner, "self", at)?
                    } else if self.managed(owner).is_some() {
                        self.data_input(owner, "self", r.reference.is_some(), at)?
                    } else if self.program.local.plain.contains(owner) && r.mutability.is_none() {
                        self.plain_input(owner.clone(), "self", at)?
                    } else {
                        return unknown(at, "RECEIVER_TYPE");
                    };
                    ("self".into(), val)
                }
                FnArg::Receiver(r)
                    if self.program.local.methods.contains_key(id)
                        && (r.mutability.is_none()
                            || (self.program.rules.supports_v6() && r.reference.is_some()))
                        && r.colon_token.is_none() =>
                {
                    let Some(v) = args.as_ref().and_then(|a| a.first()) else {
                        return unknown(at, "RECEIVER");
                    };
                    if !matches!(v,Val::Plain(name,_) if name==&self.program.local.methods[id])
                        && !(self.program.rules.supports_v6()
                            && (r.reference.is_some() || matches!(v, Val::Data(_)))
                            && self.receiver_type(v) == Some(&self.program.local.methods[id]))
                    {
                        return unknown(at, "RECEIVER_TYPE");
                    }
                    ("self".to_owned(), v.clone())
                }
                FnArg::Typed(t) if t.attrs.is_empty() => {
                    if self.program.rules.supports_v6() {
                        if let Pat::TupleStruct(p) = t.pat.as_ref() {
                            if f.contract
                                .as_ref()
                                .is_some_and(|spec| !spec.consume.is_empty())
                            {
                                return unknown(p.span(), "PARAM_PATTERN");
                            }
                            let v = if let Some(a) = &args {
                                a[i].clone()
                            } else {
                                self.input(f, &t.ty, &format!("arg#{i}"))?
                            };
                            self.bind_copy_tuple(f, p, v)?;
                            continue;
                        }
                    }
                    let Pat::Ident(p) = t.pat.as_ref() else {
                        return unknown(t.span(), "PARAM_PATTERN");
                    };
                    if p.by_ref.is_some() || p.subpat.is_some() || !p.attrs.is_empty() {
                        return unknown(p.span(), "PARAM_PATTERN");
                    }
                    let key = p.ident.to_string();
                    let val = if let Some(a) = &args {
                        let mut v = a[i].clone();
                        if self.program.rules.supports_v6() {
                            self.check_argument(f, &t.ty, &mut v, t.span())?;
                        }
                        if self.program.rules.supports_v5() {
                            let expanded = self.program.expand_type(&f.module, &t.ty);
                            if let (Val::Int(n), Type::Path(p)) =
                                (&v, expanded.as_ref().unwrap_or(&t.ty))
                            {
                                if let Some(ty) = p.path.get_ident() {
                                    v = Val::Int(n.typed(&ty.to_string()))
                                }
                            }
                        }
                        v
                    } else {
                        self.input(f, &t.ty, &key)?
                    };
                    (key, val)
                }
                _ => return unknown(at, "PARAMETER"),
            };
            if f.contract
                .as_ref()
                .is_some_and(|c| c.consume.contains(&name))
            {
                let Val::Own(k) = v else {
                    return unknown(at, "NOT_OWNED_RESOURCE");
                };
                if self.s.objects[k].finished {
                    return Err(Signal::Stop("MUST_REPEAT", "ALREADY_CONSUMED", at));
                }
                owed.push((k, name.clone()))
            }
            self.s.locals.push((name, v));
        }
        let out = match self.block(f, &f.body.block) {
            Ok(v) | Err(Signal::Return(v)) => v,
            Err(e) => return Err(e),
        };
        let end = f.body.block.brace_token.span.close();
        let out = if let (Val::Float(value), syn::ReturnType::Type(_, ty)) = (&out, &sig.output) {
            let expanded = self.program.expand_type(&f.module, ty);
            let Some(typed) = self
                .program
                .float_type(&f.module, expanded.as_ref().unwrap_or(ty))
                .and_then(|t| value.typed(t))
            else {
                return unknown(end, "FLOAT_TYPE");
            };
            Val::Float(typed)
        } else {
            out
        };
        if !self.s.objects.is_empty() {
            self.s
                .trace
                .push(format!("{} exit {}", sig.ident, out.label()));
        }
        self.cleanup(base, end)?;
        for (k, name) in owed {
            self.discharge(k, end, "UNPAID_ARGUMENT")?;
            if root {
                self.s
                    .terminals
                    .insert(name, self.s.objects[k].state.clone());
            }
        }
        if root || !self.program.rules.supports_v6() {
            if let Val::Own(k) = out {
                self.discharge(k, end, "LIVE_RESOURCE_ESCAPE")?;
                return unknown(end, "RESOURCE_ESCAPE");
            }
        }
        if let Some(ticket) = out.guard_id() {
            self.guard_return(ticket, id, root, end)?;
        }
        if matches!(out, Val::Ref(_) | Val::Record(_) | Val::Loan(_)) || out.has_projection() {
            return unknown(end, "BORROW_ESCAPE");
        }
        if root {
            self.finish_root(end)?;
            if self.program.rules.supports_v6() {
                self.finish_data(&out, end)?;
            }
            if self.program.rules == Rules::V02
                && !self.s.projected
                && self.s.records.iter().any(|r| r.nested())
            {
                return unknown(end, "RECORD_FIELD");
            }
        }
        self.s.stack.pop();
        self.s.owner_floor = floor;
        self.s.file = prev;
        self.s.insertion = insertion;
        Ok(out)
    }

    pub(super) fn call(&mut self, f: &Function, c: &ExprCall) -> Run {
        let Expr::Path(p) = c.func.as_ref() else {
            return unknown(c.span(), "INDIRECT_CALL");
        };
        if (p.qself.is_some() && !self.program.rules.supports_v6())
            || !p.attrs.is_empty()
            || p.path
                .get_ident()
                .is_some_and(|i| self.local(&i.to_string()).is_some())
        {
            return unknown(c.span(), "SHADOWED_CALL");
        }
        if self.program.rules.supports_v8() && p.qself.is_none() {
            if let Some(row) = self.program.guard_edge(&f.module, &p.path) {
                return self.guard_call(f, c, row);
            }
        }
        // Older rules do not track partially evaluated argument lists.
        let direct = (self.program.replacements.is_some() && self.s.stack.len() == 1)
            .then(|| self.live_call(f, c))
            .flatten();
        let mut args = self.operands(f, None, c.args.iter())?;
        if self.program.rules == Rules::V10 && p.qself.is_none() {
            if let (Some((ty, little)), [v]) = (words::byte_ctor(&p.path), args.as_slice()) {
                if self.program.scopes.get(&f.module).is_some_and(|s| {
                    s.locals.contains(&ty)
                        || s.aliases.contains_key(&ty)
                        || s.grouped.contains_key(&ty)
                }) {
                    return unknown(c.span(), "SHADOWED_CALL");
                }
                return self.decode_integer(&ty, little, v, c.span());
            }
        }
        if self.program.rules.supports_v8()
            && args.len() == 1
            && args[0].guard_id().is_some()
            && p.qself.is_none()
            && self.program.resolve(&f.module, &p.path).as_deref() == Ok("::core::mem::forget")
        {
            return Err(Signal::Stop("MUST_EXIT", "GUARD_FORGOTTEN", c.span()));
        }
        if p.qself.is_some() {
            let id = self.qualified(f, p, &args)?;
            let method = &self.program.functions[&id];
            Self::check_disjoint(&args, c.span())?;
            if self.program.mixed.is_some() {
                self.s.callers.push(location(&f.file, c.span()));
            }
            let result = self.invoke(&id, method, Some(args));
            if self.program.mixed.is_some() {
                self.s.callers.pop();
            }
            return result;
        }
        if self.program.rules.supports_v8() {
            let mut path = p.path.clone();
            let end = path.segments.last_mut().unwrap();
            let parameters = std::mem::replace(&mut end.arguments, PathArguments::None);
            match self.program.resolve(&f.module, &path).as_deref() {
                Ok("::core::cmp::min") if parameters.is_none() => {
                    if let [Val::Int(a), Val::Int(b)] = &args[..] {
                        if let Some(n) = a.narrowed(&self.s).minimum(&b.narrowed(&self.s)) {
                            return Ok(Val::Int(n));
                        }
                    }
                    return unknown(c.span(), "MIN_OPERANDS");
                }
                Ok("::core::mem::size_of") if args.is_empty() => {
                    if let PathArguments::AngleBracketed(a) = parameters {
                        if let Some(GenericArgument::Type(Type::Path(t))) =
                            a.args.first().filter(|_| a.args.len() == 1)
                        {
                            if let Some(id) = t.path.get_ident().filter(|_| t.qself.is_none()) {
                                let width = match id.to_string().as_str() {
                                    "u8" | "i8" | "bool" => 1,
                                    "u16" | "i16" => 2,
                                    "u32" | "i32" | "f32" | "char" => 4,
                                    "u64" | "i64" | "f64" => 8,
                                    "usize" | "isize" => match self.program.target.as_deref() {
                                        Some(target) => {
                                            self.program.rules.bare_pointer_bytes(target).ok_or(
                                                Signal::Stop("UNKNOWN", "UNKNOWN_LAYOUT", c.span()),
                                            )?
                                        }
                                        None => std::mem::size_of::<usize>() as i128,
                                    },
                                    _ => return unknown(c.span(), "UNKNOWN_LAYOUT"),
                                };
                                return Ok(Val::Int(Num::constant(width).typed("usize")));
                            }
                        }
                    }
                    return unknown(c.span(), "UNKNOWN_LAYOUT");
                }
                _ => (),
            }
        }
        let constructor = if self.program.rules.supports_v3() {
            match self.program.resolve(&f.module, &p.path).as_deref() {
                Ok("::Option::Some") => Some("Some"),
                Ok("::Result::Ok") => Some("Ok"),
                Ok("::Result::Err") => Some("Err"),
                Ok("::drop") if args.len() == 1 => {
                    self.dispose(args.pop().unwrap(), c.span())?;
                    return Ok(Val::Unit);
                }
                _ => None,
            }
        } else {
            ["Some", "Ok", "Err"]
                .into_iter()
                .find(|name| p.path.is_ident(*name))
        };
        if let Some(tag) = constructor.filter(|_| args.len() == 1) {
            let value = args.pop().unwrap();
            if value.id().is_some() || matches!(value, Val::Record(_)) {
                return unknown(c.span(), "RESOURCE_CONTAINER");
            }
            return Ok(Val::sum(tag, value));
        }
        if self.program.rules.supports_v6() {
            if let Some((ty, name)) = self.program.float_member(&f.module, &p.path) {
                let [Val::Float(v), rest @ ..] = &args[..] else {
                    return unknown(c.span(), "FLOAT_TYPE");
                };
                let Some(receiver) = v.typed(ty) else {
                    return unknown(c.span(), "FLOAT_TYPE");
                };
                return self.float_method(f, &receiver, &name, rest, c.span());
            }
            if let Some(op @ ("var" | "var_os")) =
                self.program.environment_symbol(&f.module, &p.path)
            {
                return self.environment_read(op, &args, c.span());
            }
            if let Some((ty, inner)) = self.program.standard_ctor(&f.module, &p.path) {
                let op = p.path.segments.last().unwrap().ident.to_string();
                if ty == "Box" {
                    if op != "new" || args.len() != 1 {
                        return unknown(c.span(), "BOX_LAYOUT");
                    }
                    return self.box_new(inner.as_ref(), args.pop().unwrap(), &c.args[0], c.span());
                }
                return self.sequence_ctor(ty, inner, &op, args, c.span());
            }
        }
        if args.is_empty() && self.program.empty_storage(&f.module, &p.path) {
            return Ok(Val::Vector);
        }
        if self.program.rules.supports_v5() {
            if let Some(v) = self.endian_call(&p.path, &args, c.span())? {
                return Ok(v);
            }
        }
        let parts: Vec<_> = p
            .path
            .segments
            .iter()
            .map(|s| s.ident.to_string())
            .collect();
        if (p.path.is_ident("drop")
            || matches!(
                parts.join("::").as_str(),
                "std::mem::drop" | "core::mem::drop"
            ))
            && args.len() == 1
        {
            self.dispose(args.pop().unwrap(), c.span())?;
            return Ok(Val::Unit);
        }
        let target = self.direct_target(f, c, p)?;
        if self.managed(&target).is_some() {
            let values = args
                .into_iter()
                .enumerate()
                .map(|(i, v)| (i.to_string(), v))
                .collect();
            return self.assemble(&target, values, c.span());
        }
        if target == ALLOC {
            if self.program.rules.supports_v6() {
                return unknown(c.span(), "BOX_LAYOUT");
            }
            self.s.stack.push(target);
            if self.s.no_alloc {
                return Err(Signal::Stop("ALLOC", "EXPLICIT_HEAP_REQUEST", c.span()));
            }
            return unknown(c.span(), "BOX_VALUE");
        }
        if self.program.mixed.is_some() && target.starts_with('@') {
            return self.external(f, &target, &args, c.span());
        }
        let Some(g) = self.program.functions.get(&target) else {
            return unknown(c.span(), "NO_DEFINITION");
        };
        if g.module != f.module {
            let verified=g.contract.as_ref().is_some_and(|a|{
                (!self.s.no_alloc||a.no_alloc)&&(!self.s.no_panic||a.no_panic)&&
                args.iter().zip(&g.body.sig.inputs).all(|(v,p)|match v{
                    Val::Own(_)=>matches!(p,FnArg::Typed(t) if matches!(t.pat.as_ref(),Pat::Ident(i) if a.consume.contains(&i.ident.to_string()))),
                    Val::Ref(_)=>false,_=>true,
                })
            });
            if !verified {
                self.s.stack.push(target);
                return unknown(c.span(), "MISSING_CONTRACT");
            }
        }
        if self.program.rules.supports_v3() {
            Self::check_disjoint(&args, c.span())?;
        }
        self.check_site(&target, c.span(), &args)?;
        if self.program.mixed.is_some() {
            self.s.callers.push(location(&f.file, c.span()));
        }
        let result = if self.program.rules.supports_v6() && !g.body.sig.generics.params.is_empty() {
            self.specialize(&target, g, args, c, f)
        } else {
            self.invoke(&target, g, Some(args))
        };
        if self.program.mixed.is_some() {
            self.s.callers.pop();
        }
        if matches!(result, Err(Signal::Stop("PANIC" | "ALLOC", _, _))) {
            if let Some(mut site) = direct {
                site["target"] = json!(target);
                self.s.witness = Some(site);
            }
        }
        result
    }
}
// Only scalar values, unit and fully indexed fieldless enums can be copied
// out of a sum. The canonical enum path also anchors identity for `?`.
pub(super) fn payload(index: &Index, f: &Function, t: &Type) -> Option<String> {
    let expanded = (index.rules.supports_v6())
        .then(|| index.expand_type(&f.module, t))
        .flatten();
    let t = expanded.as_ref().unwrap_or(t);
    if simple(t) {
        return Some(quote::ToTokens::to_token_stream(t).to_string());
    }
    if index.rules.supports_v3() {
        if let Type::Path(p) = t {
            let id = index.resolve(&f.module, &p.path).ok()?;
            if p.qself.is_none()
                && (index.enums.contains_key(&id)
                    || (index.rules.supports_v6() && index.local.layouts.contains_key(&id)))
            {
                return Some(id);
            }
        }
    }
    None
}

fn simple(t: &Type) -> bool {
    matches!(t,Type::Tuple(x) if x.elems.is_empty())
        || matches!(t,Type::Path(x) if x.path.get_ident().is_some_and(|i|core_spec::scalar(&i.to_string())))
}

#[derive(Default)]
struct BodyGuard {
    why: Option<&'static str>,
    allow_constants: bool,
    constants: BTreeSet<String>,
    bindings: BTreeSet<String>,
}
impl BodyGuard {
    // syn's ordinary visitor does not walk the token trees later parsed
    // by vec!, matches! and friends. A constant in a macro pattern cannot
    // be treated as a fresh binding, even inside nested groups.
    fn macro_tokens(&mut self, tokens: proc_macro2::TokenStream) {
        use proc_macro2::TokenTree;
        for token in tokens {
            match token {
                TokenTree::Group(group) => self.macro_tokens(group.stream()),
                TokenTree::Ident(id) => {
                    self.visit_ident(&id);
                    if id == "const" {
                        self.why = Some("BLOCK_ITEM");
                    }
                    self.bindings.insert(id.to_string());
                }
                _ => (),
            }
        }
    }
}

impl<'ast> Visit<'ast> for BodyGuard {
    fn visit_ident(&mut self, id: &'ast syn::Ident) {
        if self.allow_constants && id.to_string().starts_with("r#") {
            // Raw and plain spellings have one binding in Rust. A raw
            // spelling cannot be used as a distinct proof coordinate.
            self.why = Some("RAW_IDENTIFIER");
        }
    }
    fn visit_macro(&mut self, m: &'ast syn::Macro) {
        if self.allow_constants {
            self.macro_tokens(m.tokens.clone());
        }
        syn::visit::visit_macro(self, m);
    }
    fn visit_attribute(&mut self, _: &'ast syn::Attribute) {
        self.why = Some("BODY_ATTRIBUTE")
    }
    fn visit_pat_ident(&mut self, p: &'ast syn::PatIdent) {
        if self.allow_constants {
            self.bindings.insert(p.ident.to_string());
        }
        syn::visit::visit_pat_ident(self, p);
    }
    fn visit_item(&mut self, item: &'ast syn::Item) {
        if let syn::Item::Const(c) = item {
            if self.allow_constants {
                self.constants.insert(c.ident.to_string());
                // Validate the type and initializer at block entry. Still
                // reject attributes and unsupported nested declarations.
                syn::visit::visit_item(self, item);
                return;
            }
        }
        self.why = Some("BLOCK_ITEM")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unresolved_call_span_is_rule_specific() {
        let source = "std::mem::forget(1u8)";
        let call: ExprCall = syn::parse_str(source).unwrap();
        let f = Function {
            module: "example".into(),
            file: "lib.rs".into(),
            body: syn::parse_quote!(
                fn run() {}
            ),
            contract: None,
        };
        let mut program = Index::default();
        program.scopes.insert(f.module.clone(), Scope::default());
        program.units.insert(
            f.module.clone(),
            Unit {
                name: f.module.clone(),
                src: f.file.clone().into(),
                deps: BTreeMap::new(),
                contract_macro: false,
                features: BTreeSet::new(),
            },
        );
        for (rules, expected) in [
            (Rules::V01, source),
            (Rules::V02, source),
            (Rules::V03, source),
            (Rules::V04, source),
            (Rules::V05, source),
            (Rules::V06, "std::mem::forget"),
        ] {
            program.rules = rules;
            let mut machine = Machine {
                program: &program,
                s: Frame {
                    budget: 100,
                    ..Frame::default()
                },
            };
            let Err(Signal::Stop("UNKNOWN", "UNRESOLVED_CALL", at)) = machine.call(&f, &call)
            else {
                panic!("expected unresolved call under {rules:?}");
            };
            assert_eq!(&source[at.byte_range()], expected, "{rules:?}");
        }
    }
}
