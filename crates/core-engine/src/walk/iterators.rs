//! The slice identity comes from a borrowed primitive input. Never select
//! an iterator summary by method name alone, or silently auto-coerce arrays.
use super::*;
use syn::{ExprClosure, ExprMethodCall, Pat};

#[derive(Clone, Debug, PartialEq)]
pub(super) enum Kind {
    Array,
    Bytes,
    Integer(String),
    Window(String),
}

impl Kind {
    pub(super) fn element(t: &Type, rules: Rules) -> Option<Self> {
        let Type::Path(p) = t else { return None };
        let ty = p.path.get_ident()?.to_string();
        if ty == "u8" {
            Some(Self::Bytes)
        } else if rules == Rules::V03 && p.qself.is_none() {
            Num::named(&ty, "")?;
            Some(Self::Integer(ty))
        } else {
            None
        }
    }
    pub(super) fn ty(&self) -> &str {
        match self {
            Self::Array | Self::Bytes => "u8",
            Self::Integer(t) | Self::Window(t) => t,
        }
    }
}

pub(super) fn closure(e: &Expr, n: usize) -> Run<&ExprClosure> {
    if let Expr::Closure(c) = e {
        if c.inputs.len() == n
            && c.asyncness.is_none()
            && c.capture.is_none()
            && c.movability.is_none()
            && c.lifetimes.is_none()
            && c.constness.is_none()
            && matches!(c.output, syn::ReturnType::Default)
        {
            return Ok(c);
        }
    }
    unknown(e.span(), "ITERATOR_CLOSURE")
}

pub(super) fn binding(p: &Pat) -> Run<String> {
    if let Pat::Ident(i) = p {
        if i.mutability.is_none()
            && i.by_ref.is_none()
            && i.subpat.is_none()
            && !i.ident.to_string().starts_with("r#")
        {
            return Ok(i.ident.to_string());
        }
    }
    unknown(p.span(), "ITERATOR_PATTERN")
}

impl Machine<'_> {
    pub(super) fn slice_source(
        &mut self,
        f: &Function,
        m: &ExprMethodCall,
        name: &str,
        arity: usize,
    ) -> Run<(String, String)> {
        if m.method != name
            || m.turbofish.is_some()
            || m.args.len() != arity
            || !matches!(&*m.receiver, Expr::Path(_))
        {
            return unknown(m.span(), "ITERATOR_CHAIN");
        }
        match self.eval(f, &m.receiver)? {
            Val::Slice(k, ty @ (Kind::Bytes | Kind::Integer(_))) => Ok((k, ty.ty().to_owned())),
            _ => unknown(m.span(), "ITERATOR_RECEIVER"),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn integer_identity_requires_a_primitive_and_the_opt_in_rule() {
        let signed = syn::parse_quote!(i64);
        for rules in [Rules::V01, Rules::V02] {
            assert_eq!(Kind::element(&signed, rules), None);
            assert_eq!(
                Kind::element(&syn::parse_quote!(u8), rules),
                Some(Kind::Bytes)
            );
        }
        assert_eq!(
            Kind::element(&signed, Rules::V03),
            Some(Kind::Integer("i64".into()))
        );
        for ty in [
            syn::parse_quote!(local::i64),
            syn::parse_quote!(&i64),
            syn::parse_quote!(i128),
        ] {
            assert_eq!(Kind::element(&ty, Rules::V03), None);
        }
    }
}
