use super::*;
use std::cmp::Ordering::{Equal, Less};
use syn::{BinOp, Lit, UnOp};

impl Machine<'_> {
    fn read(&mut self, f: &Function, p: &syn::ExprPath) -> Run {
        if p.qself.is_some() {
            return unknown(p.span(), "QUALIFIED_PATH");
        }
        if let Some(key) = p.path.get_ident() {
            if let Some(i) = self.local(&key.to_string()) {
                if self.program.rules.supports_v6() && self.movable(&self.s.locals[i].1) {
                    return Ok(std::mem::replace(&mut self.s.locals[i].1, Val::Moved));
                }
                if self.program.rules.supports_v6()
                    && matches!(self.s.locals[i].1, Val::Data(_) | Val::Sum(..))
                {
                    return self.copy_value(self.s.locals[i].1.clone(), p.span());
                }
                let v = &mut self.s.locals[i].1;
                return match v {
                    Val::Own(_) => Ok(std::mem::replace(v, Val::Moved)),
                    Val::Tainted => unknown(p.span(), "DEPENDENT_UNKNOWN"),
                    Val::Moved => unknown(p.span(), "MOVED"),
                    Val::Uninit => unknown(p.span(), "UNINITIALIZED"),
                    _ => Ok(v.clone()),
                };
            }
            if key == "None" && !self.program.rules.supports_v3() {
                return Ok(Val::sum("None", Val::Unit));
            }
        }
        if let Some(value) = self.program.float_value(&f.module, &p.path) {
            return Ok(Val::Float(value));
        }
        if self.program.rules.supports_v6() && self.program.unbounded(&f.module, &p.path) {
            return Ok(Val::Inert);
        }
        if let Ok(id) = self.program.resolve(&f.module, &p.path) {
            if self.managed(&id).is_some() {
                return self.assemble(&id, vec![], p.span());
            }
            if self.program.local.plain.contains(&id)
                && !self.program.enums.contains_key(&id)
                && !self.program.records.contains_key(&id)
            {
                return Ok(Val::Plain(id, BTreeMap::new()));
            }
            if self.program.rules.supports_v3() {
                if id == "::Option::None" {
                    return Ok(Val::sum("None", Val::Unit));
                }
                if let Some((ty, tag)) = self.program.variant(&id) {
                    return Ok(Val::Tag(ty.into(), tag.into()));
                }
            }
            if let Some(v) = self.program.local.floats.get(&id) {
                return Ok(Val::Float(v.clone()));
            }
            if let Some(s) = self.program.local.texts.get(&id) {
                return Ok(Val::Text(Some(s.clone())));
            }
            if let Some((ty, k)) = self.program.constants.get(&id) {
                let n = Num::constant(*k).typed(ty);
                if self.program.rules.supports_v6() && !n.fits(None) {
                    return unknown(p.span(), "INTEGER_WIDTH");
                }
                return Ok(Val::Int(n));
            }
        }
        if p.path.segments.len() == 2 {
            let ty = p.path.segments[0].ident.to_string();
            let tag = p.path.segments[1].ident.to_string();
            if self.program.rules == Rules::V10 && matches!(ty.as_str(), "i128" | "u128") {
                let signed = ty == "i128";
                let n = match (signed, tag.as_str()) {
                    (true, "MAX") => i128::MAX as u128,
                    (true, "MIN") => 1u128 << 127,
                    (false, "MAX") => u128::MAX,
                    (false, "MIN") => 0,
                    _ => return unknown(p.span(), "INTEGER_CONSTANT"),
                };
                return Ok(words::wide_literal(n, signed));
            }
            if let Some(n) = Num::named(&ty, "") {
                let k = match tag.as_str() {
                    "MAX" => n.high,
                    "MIN" => n.low,
                    "BITS"
                        if self.program.rules.supports_v6()
                            && p.path.leading_colon.is_none()
                            && p.path.segments.iter().all(|s| s.arguments.is_none()) =>
                    {
                        return Ok(Val::Int(
                            Num::constant(i128::from((n.high - n.low).count_ones())).typed("u32"),
                        ));
                    }
                    _ => return unknown(p.span(), "INTEGER_CONSTANT"),
                };
                return Ok(Val::Int(Num::constant(k).typed(&ty)));
            }
        }
        let mut path = p.path.clone();
        if let Some(last) = path.segments.pop() {
            let tag = last.value().ident.to_string();
            path.segments.pop_punct();
            if !path.segments.is_empty() {
                if let Ok(id) = self.program.resolve(&f.module, &path) {
                    if self
                        .program
                        .enums
                        .get(&id)
                        .is_some_and(|e| e.contains(&tag))
                    {
                        return Ok(Val::Tag(id, tag));
                    }
                }
            }
        }
        unknown(p.span(), "UNRESOLVED_VALUE")
    }

    pub(super) fn eval(&mut self, f: &Function, e: &Expr) -> Run {
        self.eval_value(f, e, true)
    }

    // Dynamic checked arithmetic is accepted in value position. Preserve
    // the legacy refusal when the entire Option is silently discarded.
    pub(super) fn eval_value(&mut self, f: &Function, e: &Expr, used: bool) -> Run {
        self.tick(e.span())?;
        match e {
            Expr::Cast(c) if self.program.rules == Rules::V10 => self.primitive_cast(f, c),
            Expr::Tuple(t) if self.program.rules == Rules::V10 && !t.elems.is_empty() => {
                let parts = self.operands(f, None, t.elems.iter())?;
                if !parts.iter().all(Val::scalar_copy) {
                    return unknown(t.span(), "TUPLE_ELEMENT");
                }
                Ok(Val::Tuple(parts))
            }
            Expr::Field(x)
                if self.program.rules == Rules::V10
                    && matches!(x.member, syn::Member::Unnamed(_))
                    && self.tuple_base(&x.base) =>
            {
                let syn::Member::Unnamed(k) = &x.member else {
                    unreachable!()
                };
                let Val::Tuple(items) = self.eval(f, &x.base)? else {
                    return unknown(x.span(), "TUPLE_TYPE");
                };
                items.get(k.index as usize).cloned().ok_or(Signal::Stop(
                    "UNKNOWN",
                    "TUPLE_INDEX",
                    x.span(),
                ))
            }
            Expr::Path(p) => self.read(f, p),
            Expr::Array(a)
                if self.program.rules == Rules::V10
                    && a.elems.len() <= 256
                    && !a.elems.is_empty()
                    && a.elems
                        .iter()
                        .all(|e| matches!(e,Expr::Lit(l) if matches!(l.lit,Lit::Bool(_)))) =>
            {
                Ok(Val::Fixed(self.operands(f, None, a.elems.iter())?))
            }
            Expr::Array(_) | Expr::Repeat(_) if self.program.rules.supports_v8() => {
                self.fixed_literal(f, e)
            }
            Expr::Repeat(r) if self.program.rules.supports_v5() => self.byte_repeat(f, r),
            Expr::Reference(r) if self.program.rules.supports_v5() && r.mutability.is_none() => {
                self.borrow_view(f, &r.expr)
            }
            Expr::Tuple(t) if t.elems.is_empty() => Ok(Val::Unit),
            Expr::Lit(l) => match &l.lit {
                Lit::Str(s) if self.program.rules.supports_v5() => Ok(Val::Text(Some(s.value()))),
                Lit::ByteStr(s) if self.program.rules == Rules::V10 && s.value().len() <= 256 => {
                    Ok(Val::Fixed(
                        s.value()
                            .into_iter()
                            .map(|b| Val::Int(Num::constant(b as i128).typed("u8")))
                            .collect(),
                    ))
                }
                Lit::ByteStr(s) if self.program.rules.supports_v5() => {
                    Ok(Val::Bytes(s.value().len()))
                }
                Lit::Bool(b) => Ok(Val::Bool(b.value)),
                Lit::Byte(b) => Ok(Val::Int(Num::constant(b.value() as i128).typed("u8"))),
                lit if self.program.rules.supports_v6()
                    && (matches!(lit, Lit::Float(_))
                        || matches!(lit,Lit::Int(i) if matches!(i.suffix(),"f32"|"f64"))) =>
                {
                    floats::Float::literal(lit)
                        .map(Val::Float)
                        .ok_or(Signal::Stop("UNKNOWN", "FLOAT_LITERAL", l.span()))
                }
                Lit::Int(i)
                    if self.program.rules == Rules::V10
                        && matches!(i.suffix(), "u128" | "i128") =>
                {
                    let signed = i.suffix() == "i128";
                    match i.base10_parse::<u128>() {
                        Ok(k) if !signed || k <= i128::MAX as u128 => {
                            Ok(words::wide_literal(k, signed))
                        }
                        _ => unknown(i.span(), "INTEGER_WIDTH"),
                    }
                }
                Lit::Int(i) => match i.base10_parse::<i128>() {
                    Ok(k) => {
                        let n = Num::constant(k).typed(i.suffix());
                        if self.program.rules.supports_v6() && !n.fits(None) {
                            return unknown(i.span(), "INTEGER_WIDTH");
                        }
                        Ok(Val::Int(n))
                    }
                    Err(_) => unknown(i.span(), "INTEGER_WIDTH"),
                },
                Lit::Char(c) if self.program.rules.supports_v6() => {
                    Ok(Val::Char(Some(c.value()), c.value().len_utf8()))
                }
                Lit::Char(_) | Lit::Float(_) => Ok(Val::Unit),
                _ => unknown(l.span(), "LITERAL"),
            },
            Expr::Struct(s) => self.construct(f, s),
            Expr::Paren(p) => self.eval_value(f, &p.expr, used),
            Expr::Block(b) if b.label.is_none() => self.block(f, &b.block),
            Expr::ForLoop(l) if self.program.rules.supports_v2() && l.label.is_none() => {
                self.range_loop(f, l)
            }
            Expr::Loop(l) if self.program.rules.supports_v6() && l.label.is_none() => {
                self.bounded_loop(f, &l.body, None)
            }
            Expr::While(l) if self.program.rules.supports_v6() && l.label.is_none() => {
                if self.program.rules.supports_v8() && matches!(&*l.cond, Expr::Let(_)) {
                    return self.while_some(f, l);
                }
                self.bounded_loop(f, &l.body, Some(&l.cond))
            }
            Expr::Break(b)
                if self.program.rules.supports_v2() && b.label.is_none() && b.expr.is_none() =>
            {
                Err(Signal::Break)
            }
            Expr::Continue(c) if self.program.rules.supports_v2() && c.label.is_none() => {
                Err(Signal::Continue)
            }
            Expr::If(i) => self.branch(f, i),
            Expr::Match(m) => self.switch(f, m),
            Expr::Assign(a) => self.assign(f, a),
            Expr::Field(field) => self.state_value(field),
            Expr::Reference(r) if r.mutability.is_some() => {
                if let Expr::Index(i) = &*r.expr {
                    if let Some(v) = self.sequence_place(&i.expr) {
                        return self.index_loan(f, &v, i);
                    }
                }
                self.borrow_mut(&r.expr)
            }
            Expr::Call(c) => self.call(f, c),
            Expr::Return(ret) => {
                let v = match &ret.expr {
                    Some(x) => self.eval(f, x)?,
                    None => Val::Unit,
                };
                self.s
                    .trace
                    .push(format!("return@{} {}", ret.span().start().line, v.label()));
                self.s.insertion = Some((ret.span(), "before_return"));
                Err(Signal::Return(v))
            }
            Expr::Try(t) => {
                let Some(conversion) = self.propagation(f, &t.expr) else {
                    return unknown(t.span(), "ERROR_CONVERSION");
                };
                let v = conversion.apply(self.eval(f, &t.expr)?, t.span())?;
                self.s
                    .trace
                    .push(format!("?@{} {}", t.span().start().line, v.label()));
                match v {
                    Val::Sum("Ok", payload) => Ok(*payload),
                    Val::Sum("Some", payload) if self.program.rules.supports_v3() => Ok(*payload),
                    Val::Sum("None", _) if self.program.rules.supports_v3() => {
                        self.s.insertion = Some((t.span(), "try"));
                        Err(Signal::Return(v))
                    }
                    Val::Sum("Err", _) => {
                        self.s.insertion = Some((t.span(), "try"));
                        Err(Signal::Return(v))
                    }
                    _ => unknown(t.span(), "UNMODELED_TRY"),
                }
            }
            Expr::Unary(u)
                if self.program.rules.supports_v6()
                    && matches!(u.op, UnOp::Deref(_))
                    && self.box_place(&u.expr).is_some() =>
            {
                self.box_read(&u.expr, u.span())?.ok_or(Signal::Stop(
                    "UNKNOWN",
                    "DEREFERENCE",
                    u.span(),
                ))
            }
            Expr::Unary(u)
                if self.program.rules.supports_v6()
                    && matches!(u.op, UnOp::Deref(_))
                    && matches!(&*u.expr, Expr::MethodCall(_)) =>
            {
                let v = self.eval(f, &u.expr)?;
                self.item_read(&v, u.span())
            }
            Expr::Unary(u)
                if self.program.rules.supports_v6()
                    && matches!(u.op, UnOp::Deref(_))
                    && matches!(&*u.expr, Expr::Unary(inner) if matches!(inner.op, UnOp::Deref(_))) =>
            {
                match self.eval(f, &u.expr)? {
                    scalar @ (Val::Int(_) | Val::Bool(_) | Val::Text(_)) => Ok(scalar),
                    _ => unknown(u.span(), "DEREFERENCE"),
                }
            }
            Expr::Unary(u) => match u.op {
                UnOp::Neg(_) if matches!(&*u.expr, Expr::Lit(_)) => {
                    let Expr::Lit(l) = &*u.expr else {
                        unreachable!()
                    };
                    if self.program.rules.supports_v6() {
                        if let Some(v) = floats::Float::literal(&l.lit) {
                            return Ok(Val::Float(v.negated()));
                        }
                    }
                    let Lit::Int(i) = &l.lit else {
                        return unknown(e.span(), "SIGNED_LITERAL");
                    };
                    if self.program.rules == Rules::V10 && i.suffix() == "i128" {
                        return match i.base10_parse::<u128>() {
                            Ok(k) if k <= 1u128 << 127 => {
                                Ok(words::wide_literal(k.wrapping_neg(), true))
                            }
                            _ => unknown(i.span(), "INTEGER_WIDTH"),
                        };
                    }
                    let Ok(k) = i.base10_parse::<i128>() else {
                        return unknown(e.span(), "INTEGER_WIDTH");
                    };
                    if -k < i64::MIN as i128 {
                        return unknown(e.span(), "INTEGER_WIDTH");
                    }
                    Ok(Val::Int(Num::constant(-k).typed(i.suffix())))
                }
                UnOp::Neg(_) if self.program.rules.supports_v6() => match self.eval(f, &u.expr)? {
                    Val::Float(v) => Ok(Val::Float(v.negated())),
                    _ => unknown(u.span(), "UNARY_OPERATOR"),
                },
                UnOp::Not(_) if self.program.rules.supports_v6() => match self.eval(f, &u.expr)? {
                    Val::Int(n) => self.bit_not(&n, u.span()),
                    Val::Bool(b) => Ok(Val::Bool(!b)),
                    _ => unknown(u.expr.span(), "NON_BOOLEAN"),
                },
                UnOp::Not(_) => Ok(Val::Bool(!self.boolean(f, &u.expr)?)),
                UnOp::Deref(_)
                    if self.program.rules.supports_v2()
                        && matches!(u.expr.as_ref(), Expr::Path(_)) =>
                {
                    match self.eval(f, &u.expr)? {
                        v @ Val::Item(..) => self.item_read(&v, u.span()),
                        Val::Int(n) => Ok(Val::Int(n)),
                        v @ (Val::Bool(_) | Val::Text(_)) if self.program.rules.supports_v6() => {
                            Ok(v)
                        }
                        Val::Record(_) if self.program.rules.supports_v3() => {
                            let Some((id, name)) = self.referent(&u.expr) else {
                                return unknown(u.span(), "DEREFERENCE");
                            };
                            self.read_leaf(id, &name, u.span())
                        }
                        _ => unknown(u.span(), "DEREFERENCE"),
                    }
                }
                UnOp::Deref(_) if matches!(u.expr.as_ref(), Expr::Call(_)) => {
                    self.eval(f, &u.expr)?;
                    unknown(u.span(), "DEREFERENCE")
                }
                _ => unknown(u.span(), "UNARY_OPERATOR"),
            },
            Expr::Binary(b)
                if self.program.rules.supports_v6()
                    && matches!(
                        b.op,
                        BinOp::BitAndAssign(_)
                            | BinOp::BitOrAssign(_)
                            | BinOp::BitXorAssign(_)
                            | BinOp::ShlAssign(_)
                            | BinOp::ShrAssign(_)
                    ) =>
            {
                self.compound(f, b)
            }
            Expr::Binary(b)
                if self.program.rules.supports_v6()
                    && matches!(
                        b.op,
                        BinOp::AddAssign(_)
                            | BinOp::SubAssign(_)
                            | BinOp::MulAssign(_)
                            | BinOp::DivAssign(_)
                            | BinOp::RemAssign(_)
                    )
                    && self
                        .slot(&b.left)
                        .is_some_and(|i| matches!(self.s.locals[i].1, Val::Float(_))) =>
            {
                self.float_compound(f, b, self.slot(&b.left).unwrap())
            }
            Expr::Binary(b) if matches!(b.op, BinOp::AddAssign(_) | BinOp::SubAssign(_)) => {
                self.compound(f, b)
            }
            Expr::Binary(b)
                if self.program.rules.supports_v6()
                    && matches!(
                        b.op,
                        BinOp::MulAssign(_) | BinOp::DivAssign(_) | BinOp::RemAssign(_)
                    ) =>
            {
                // A field or dereference is not a scalar local. Never discard
                // a write by interpreting compound assignment as a value.
                unknown(b.span(), "ASSIGN_PLACE")
            }
            Expr::Binary(b) => self.binary(f, b),
            Expr::Index(i) => {
                if let Some(v) = self.sequence_place(&i.expr) {
                    return self.sequence_index(f, &v, i);
                }
                if self.program.rules.supports_v5() && matches!(&*i.index, Expr::Range(_)) {
                    return self.subview(f, i);
                }
                let seq = self.eval(f, &i.expr)?;
                if seq.sequence_id().is_some() {
                    return self.sequence_index(f, &seq, i);
                }
                let idx = self.eval(f, &i.index)?;
                if let (Val::Fixed(items), Val::Int(n)) = (&seq, &idx) {
                    return self.fixed_read(items, n, i.span());
                }
                if let (Val::Bytes(size), Val::Int(n)) = (&seq, &idx) {
                    self.index_bound(n, *size, i.span())?;
                    return unknown(i.span(), "ARRAY_READ_TYPE");
                }
                if let (Val::Slice(key, kind), Val::Int(n)) = (seq, idx) {
                    if self.compare(&n, &Num::len(&key), i.span())? == Less {
                        // For a non-singleton index, no other read can be
                        // assumed to select the same element. Keep its full
                        // scalar range with a fresh comparison coordinate.
                        if matches!(kind, Kind::Window(_)) && !n.narrowed(&self.s).exact() {
                            let id = self.s.domain.fresh("window-item");
                            return Ok(Val::Int(Num::named(kind.ty(), &id).unwrap()));
                        }
                        return Ok(Val::Int(Num::element(kind.ty(), &key, &n, &self.s)));
                    }
                    self.panic_risk(i.span(), "OUT_OF_BOUNDS")
                } else {
                    unknown(i.span(), "INDEX_TYPE")
                }
            }
            Expr::MethodCall(m) => self.method(f, m, used),
            Expr::Macro(m) if self.program.rules.supports_v5() => self.macro_value(f, &m.mac),
            Expr::Macro(m)
                if (m.mac.path.is_ident("panic") && m.mac.tokens.is_empty())
                    || self.window_panic(&m.mac) =>
            {
                self.panic_risk(e.span(), "EXPLICIT_PANIC")
            }
            _ => unknown(e.span(), "UNSUPPORTED_EXPRESSION"),
        }
    }
    fn binary(&mut self, f: &Function, b: &syn::ExprBinary) -> Run {
        let lazy = self.program.rules.supports_v6() && matches!(b.op, BinOp::And(_) | BinOp::Or(_));
        let a = if lazy {
            Val::Bool(self.condition(f, &b.left)?)
        } else {
            self.eval(f, &b.left)?
        };
        match (&b.op, &a) {
            (BinOp::And(_), Val::Bool(false)) | (BinOp::Or(_), Val::Bool(true)) => {
                self.s
                    .trace
                    .push(format!("short-circuit@{}", b.span().start().line));
                return Ok(a);
            }
            _ => {}
        }
        if let Val::Slice(key, Kind::Window(ty)) = &a {
            return self.window_eq(key, ty, b);
        }
        if lazy {
            return self.condition(f, &b.right).map(Val::Bool);
        }
        let rhs = self.eval(f, &b.right)?;
        if self.program.rules.supports_v5() && matches!(b.op, BinOp::Eq(_) | BinOp::Ne(_)) {
            let equality_at = b.span();
            let equal = match (&a, &rhs) {
                (Val::Env(x), Val::Env(y)) => Some(x == y),
                (Val::Char(Some(x), _), Val::Char(Some(y), _)) => Some(x == y),
                (Val::Char(_, x), Val::Char(_, y)) => Some(x == y && self.uncertain("char-eq")?),
                (Val::Text(Some(x)), Val::Text(Some(y))) => Some(x == y),
                (Val::Text(_) | Val::StrArg(_), Val::Text(_) | Val::StrArg(_)) => {
                    Some(self.uncertain("str-eq")?)
                }
                (Val::Fixed(a), Val::Fixed(b)) if self.program.rules == Rules::V10 => {
                    let mut same = a.len() == b.len();
                    for (x, y) in a.iter().zip(b) {
                        if !same {
                            break;
                        }
                        same = self.scalar_equal(x, y, equality_at)?;
                    }
                    Some(same)
                }
                (Val::Bytes(x), Val::Bytes(y)) => Some(x == y && self.uncertain("slice-eq")?),
                _ => None,
            };
            if let Some(eq) = equal {
                return Ok(Val::Bool(eq == matches!(b.op, BinOp::Eq(_))));
            }
        }
        let ord = match (&a, &rhs) {
            (Val::Wide(_), _) | (_, Val::Wide(_))
                if matches!(
                    b.op,
                    BinOp::Eq(_)
                        | BinOp::Ne(_)
                        | BinOp::Lt(_)
                        | BinOp::Le(_)
                        | BinOp::Gt(_)
                        | BinOp::Ge(_)
                ) =>
            {
                self.wide_compare(&a, &rhs, b.span())?
            }
            (Val::Bool(l), Val::Bool(r)) => match b.op {
                BinOp::And(_) | BinOp::Or(_) => return Ok(rhs),
                BinOp::BitAnd(_) => return Ok(Val::Bool(*l && *r)),
                BinOp::BitOr(_) => return Ok(Val::Bool(*l || *r)),
                BinOp::BitXor(_) => return Ok(Val::Bool(*l != *r)),
                _ => l.cmp(r),
            },
            (Val::Float(l), Val::Float(r)) => return self.float_binary(l, r, &b.op, b.span()),
            (Val::Int(l), Val::Int(r))
                if self.program.rules.supports_v6()
                    && !matches!(b.op, BinOp::Shl(_) | BinOp::Shr(_))
                    && (!l.fits(r.range_width()) || !r.fits(l.range_width())) =>
            {
                return unknown(b.span(), "INTEGER_WIDTH")
            }
            (Val::Int(l), Val::Int(r)) => match b.op {
                BinOp::Eq(_) | BinOp::Ne(_)
                    if self.program.rules.supports_v5()
                        && (l.abstract_interval() || r.abstract_interval()) =>
                {
                    // A full-width result (e.g. bitwise OR) has no difference
                    // coordinate. Explore both outcomes, never invent a witness.
                    return Ok(Val::Bool(self.uncertain("interval-equality")?));
                }
                BinOp::Eq(_)
                | BinOp::Ne(_)
                | BinOp::Lt(_)
                | BinOp::Le(_)
                | BinOp::Gt(_)
                | BinOp::Ge(_) => self.compare(l, r, b.span())?,
                _ => return self.integer(l, r, &b.op, b.span()),
            },
            _ => return unknown(b.span(), "UNMODELED_OPERATOR"),
        };
        Ok(Val::Bool(match b.op {
            BinOp::Eq(_) => ord == Equal,
            BinOp::Ne(_) => ord != Equal,
            BinOp::Lt(_) => ord.is_lt(),
            BinOp::Le(_) => ord.is_le(),
            BinOp::Gt(_) => ord.is_gt(),
            BinOp::Ge(_) => ord.is_ge(),
            _ => return unknown(b.span(), "UNMODELED_OPERATOR"),
        }))
    }
    fn method(&mut self, f: &Function, m: &syn::ExprMethodCall, used: bool) -> Run {
        if m.turbofish.is_some() {
            return unknown(m.span(), "GENERIC_METHOD");
        }
        let name = m.method.to_string();
        if self.program.rules == Rules::V10 {
            if matches!(
                name.as_str(),
                "copy_from_slice" | "copy_within" | "contains"
            ) && self.closed_base(&m.receiver)
            {
                return self.closed_call(f, m);
            }
            if matches!(name.as_str(), "to_le_bytes" | "to_be_bytes") && m.args.is_empty() {
                let v = self.eval(f, &m.receiver)?;
                return self.serialize_integer(v, name == "to_le_bytes", m.span());
            }
        }
        if self.program.rules.supports_v6() && self.cursor_method(m) {
            return self.iterator_call(f, m);
        }
        // Borrow the nested row only for the duration of its length query.
        // This is not a move of a row out of the outer Vec.
        if self.program.rules.supports_v6() && m.method == "len" && m.args.is_empty() {
            if let Expr::Index(i) = &*m.receiver {
                if let Some(v) = self.sequence_place(&i.expr) {
                    if let Some(Val::Slice(key, _)) = self.nested_slice(f, &v, i)? {
                        return Ok(Val::Int(Num::len(&key)));
                    }
                }
            }
        }
        if self.program.rules.supports_v3() {
            match name.as_str() {
                "any"
                    if self.program.rules.supports_v5()
                        && !matches!(&*m.receiver,Expr::MethodCall(w) if w.method=="windows") =>
                {
                    return self.text_any(f, m)
                }
                "any" => return self.window_any(f, m),
                "try_fold" => return self.try_fold(f, m),
                "windows" => {
                    self.window_source(f, m)?;
                    return unknown(m.span(), "STORED_ITERATOR");
                }
                _ => {}
            }
        }
        if let Some(v) = self.sequence_place(&m.receiver) {
            return self.sequence_method(f, m, v);
        }
        if let Some(slot) = self.slot(&m.receiver) {
            let v = &self.s.locals[slot].1;
            if let Some(i) = v.aggregate() {
                let id = &self.s.data[i].ty;
                let target = self.dispatch_method(f, m, id)?;
                if self.program.functions[&target]
                    .body
                    .sig
                    .receiver()
                    .is_some_and(|r| r.reference.is_some())
                {
                    return self.inherent(f, m, target, Val::Loan(i));
                }
                if matches!(v, Val::Loan(_)) {
                    return unknown(m.span(), "BORROW_MOVE");
                }
            }
            if self.program.rules.supports_v6()
                && matches!(v, Val::Sum(..))
                && m.args.is_empty()
                && matches!(name.as_str(), "is_some" | "is_none" | "is_ok" | "is_err")
            {
                return Self::test_tag(v, &name, m.span());
            }
        }
        let receiver = self.eval(f, &m.receiver)?;
        if let Val::Float(v) = &receiver {
            let args = self.operands(f, None, m.args.iter())?;
            return self.float_method(f, v, &name, &args, m.span());
        }
        if receiver.sequence_id().is_some() {
            return self.sequence_method(f, m, receiver);
        }
        if let Val::Fixed(items) = &receiver {
            return match (name.as_str(), m.args.len()) {
                ("len", 0) => Ok(Val::Int(Num::constant(items.len() as i128).typed("usize"))),
                ("is_empty", 0) => Ok(Val::Bool(items.is_empty())),
                _ => unknown(m.span(), "FIXED_METHOD"),
            };
        }
        if let Val::StrArg(key) = &receiver {
            if m.args.is_empty() && name == "len" {
                return Ok(Val::Int(Num::len(key)));
            }
            if m.args.is_empty() && name == "is_empty" {
                return Ok(Val::Bool(
                    self.compare(&Num::len(key), &Num::constant(0), m.span())? == Equal,
                ));
            }
            return self.text_method(f, m, Val::Text(None));
        }
        if let Val::Char(_, width) = receiver {
            if m.args.is_empty() && name == "len_utf8" {
                return Ok(Val::Int(Num::constant(width as i128).typed("usize")));
            }
        }
        if self.program.rules.supports_v6() {
            if let Some(id) = self
                .receiver_type(&receiver)
                .filter(|id| self.program.local.plain.contains(*id))
            {
                let target = self.dispatch_method(f, m, id)?;
                if let Val::Data(i) = receiver {
                    if self.program.functions[&target]
                        .body
                        .sig
                        .receiver()
                        .is_some_and(|r| r.reference.is_some())
                    {
                        self.s.temps.push(Val::Data(i));
                        return self.inherent(f, m, target, Val::Loan(i));
                    }
                }
                return self.inherent(f, m, target, receiver);
            }
        }
        if let Val::Plain(id, _) = &receiver {
            return self.inherent(f, m, format!("{id}::{}", m.method), receiver);
        }
        let at = m.span();
        if self.program.rules.supports_v5() {
            if matches!(receiver, Val::Int(_))
                && m.args.is_empty()
                && matches!(name.as_str(), "reverse_bits" | "swap_bytes")
            {
                self.note("UNKNOWN", "UNMODELED_PURE_VALUE", at);
                return Ok(Val::Tainted);
            }
            if let Some(v) = self.buffer_method(f, m, &receiver)? {
                return Ok(v);
            }
            if matches!(receiver, Val::Text(_) | Val::Words(_)) {
                return self.text_method(f, m, receiver);
            }
        }
        if self.program.rules.supports_v2()
            && m.args.len() == 1
            && matches!(
                name.as_str(),
                "ok_or" | "ok_or_else" | "map" | "map_err" | "and_then"
            )
        {
            return self.combine(f, m, receiver);
        }
        if self.program.rules.supports_v6() && matches!(receiver, Val::Sum(..)) {
            if m.args.is_empty()
                && matches!(name.as_str(), "is_some" | "is_none" | "is_ok" | "is_err")
            {
                let result = Self::test_tag(&receiver, &name, at)?;
                if self.movable(&receiver) {
                    self.s.temps.push(receiver);
                }
                return Ok(result);
            }
            if self.movable(&receiver) && !matches!(name.as_str(), "unwrap" | "unwrap_or") {
                return unknown(at, "OWNED_SUM");
            }
        }
        match (receiver, name.as_str(), m.args.len()) {
            (Val::Slice(key, Kind::Array | Kind::Bytes), "last", 0)
                if self.program.rules.supports_v2() =>
            {
                let len = Num::len(&key);
                if self.compare(&len, &Num::constant(0), at)? == Equal {
                    Ok(Val::sum("None", Val::Unit))
                } else {
                    let Val::Int(i) =
                        self.integer(&len, &Num::constant(1), &syn::parse_quote!(-), at)?
                    else {
                        return unknown(at, "LAST_INDEX");
                    };
                    Ok(Val::sum("Some", Val::Int(Num::byte(&key, &i, &self.s))))
                }
            }
            (Val::Sum(k, v), "copied", 0)
                if self.program.rules.supports_v2() && matches!(k, "Some" | "None") =>
            {
                if matches!(*v, Val::Item(..)) {
                    Ok(Val::sum(k, self.item_read(&v, at)?))
                } else {
                    Ok(Val::Sum(k, v))
                }
            }
            (Val::Int(n), "max" | "min", 1) if self.program.rules.supports_v6() => {
                let Val::Int(k) = self.eval(f, &m.args[0])? else {
                    return unknown(at, "INTEGER_ARGUMENT");
                };
                let order = self.compare(&n, &k, at)?;
                Ok(Val::Int(if order.is_gt() == (name == "max") {
                    n
                } else {
                    k
                }))
            }
            (Val::Int(n), "count_ones" | "leading_zeros", 0)
                if self.program.rules.supports_v2() =>
            {
                self.bits(n, &name, at)
            }
            (Val::Int(n), "checked_mul" | "checked_div", 1) if self.program.rules.supports_v2() => {
                let Val::Int(arg) = self.eval(f, &m.args[0])? else {
                    return unknown(at, "INTEGER_ARGUMENT");
                };
                self.checked_factor(n, arg, &name, at)
            }
            (Val::Slice(key, _), "len", 0) => Ok(Val::Int(Num::len(&key))),
            (Val::Slice(key, _), "is_empty", 0) => Ok(Val::Bool(
                self.compare(&Num::len(&key), &Num::constant(0), at)? == Equal,
            )),
            (Val::Slice(key, kind), "first", 0) | (Val::Slice(key, kind), "get", 1) => {
                let n = if m.args.is_empty() {
                    Num::constant(0)
                } else if let Val::Int(n) = self.eval(f, &m.args[0])? {
                    n
                } else {
                    return unknown(at, "INDEX_TYPE");
                };
                if self.compare(&n, &Num::len(&key), at)? == Less {
                    Ok(Val::sum(
                        "Some",
                        Val::Int(Num::element(kind.ty(), &key, &n, &self.s)),
                    ))
                } else {
                    Ok(Val::sum("None", Val::Unit))
                }
            }
            (Val::Sum("Some" | "None", value), "unwrap_or_default", 0)
                if self.program.rules.supports_v6() =>
            {
                match *value {
                    Val::Env(environment::Content::Absent) => {
                        Ok(Val::Env(environment::Content::Empty))
                    }
                    v @ Val::Env(_) => Ok(v),
                    _ => unknown(at, "UNSUPPORTED_EXPRESSION"),
                }
            }
            (Val::Sum(tag, value), "unwrap_or", 1) => {
                let alt = self.eval(f, &m.args[0])?;
                if alt.id().is_some()
                    || (self.program.rules.supports_v2() && matches!(alt, Val::Record(_)))
                {
                    return unknown(at, "RESOURCE_CONTAINER");
                }
                if matches!(tag, "Some" | "Ok") {
                    if self.program.rules.supports_v6() {
                        self.dispose(alt, at)?;
                    }
                    Ok(*value)
                } else {
                    if self.program.rules.supports_v6() {
                        self.dispose(*value, at)?;
                    }
                    Ok(alt)
                }
            }
            (Val::Sum(tag, value), "unwrap", 0) => {
                if matches!(tag, "Ok" | "Some") {
                    Ok(*value)
                } else {
                    self.panic_risk(at, "UNWRAP")
                }
            }
            (Val::Sum(tag, _), "is_some" | "is_none" | "is_ok" | "is_err", 0) => {
                Ok(Val::Bool(matches!(
                    (tag, name.as_str()),
                    ("Some", "is_some") | ("None", "is_none") | ("Ok", "is_ok") | ("Err", "is_err")
                )))
            }
            (Val::Int(n), _, 1)
                if matches!(
                    name.as_str(),
                    "checked_add"
                        | "checked_sub"
                        | "wrapping_add"
                        | "wrapping_sub"
                        | "wrapping_mul"
                        | "saturating_add"
                        | "saturating_sub"
                        | "saturating_mul"
                ) =>
            {
                let Val::Int(b) = self.eval(f, &m.args[0])? else {
                    return unknown(at, "INTEGER_ARGUMENT");
                };
                if !used
                    && self.program.rules.supports_v3()
                    && matches!(name.as_str(), "checked_add" | "checked_sub")
                    && !b.narrowed(&self.s).exact()
                    && !(name == "checked_add" && n.narrowed(&self.s).exact())
                {
                    return unknown(at, "NON_CONSTANT_OFFSET");
                }
                self.safe_op(n, b, &name, at)
            }
            _ => unknown(at, "UNSUPPORTED_EXPRESSION"),
        }
    }
}
