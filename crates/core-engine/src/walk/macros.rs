//! Unqualified built-ins only. The declaration pass rules out local
//! macro definitions, attributes and imports that shadow these names.
use super::*;

impl Machine<'_> {
    pub(super) fn macro_value(&mut self, f: &Function, m: &syn::Macro) -> Run {
        let at = m.span();
        if m.path.is_ident("panic") {
            if m.tokens.is_empty()
                || m.parse_body::<syn::LitStr>()
                    .is_ok_and(|s| !s.value().contains(['{', '}']))
            {
                return self.panic_risk(at, "EXPLICIT_PANIC");
            }
            return unknown(at, "PANIC_FORMAT");
        }
        if !m.path.is_ident("vec") || self.program.is_core_only(&f.module) {
            return unknown(at, "MACRO_BINDING");
        }
        // An empty vec! has no operands. Keep its zero length and capacity
        // until the receiving field or explicit declaration supplies T.
        if self.program.rules == Rules::V06 && m.tokens.is_empty() {
            return self.sequence_ctor("Vec", None, "new", vec![], at);
        }
        let tokens = &m.tokens;
        let parsed = syn::parse2::<Expr>(quote::quote!([#tokens]));
        let (count, storage) = match parsed {
            Ok(Expr::Array(items)) => {
                let mut alloc = false;
                for e in &items.elems {
                    alloc |= self.vector_element(f, e)?;
                }
                (Num::constant(items.elems.len() as i128), alloc)
            }
            Ok(Expr::Repeat(r)) => {
                // vec![expr; n] evaluates expr even for n == 0, before n.
                let alloc = self.vector_element(f, &r.expr)?;
                let Val::Int(n) = self.eval(f, &r.len)? else {
                    return unknown(at, "VECTOR_COUNT");
                };
                (n.narrowed(&self.s), alloc)
            }
            _ => return unknown(at, "VECTOR_SYNTAX"),
        };
        if storage && count.high > 0 {
            if self.s.no_alloc {
                if count.low == 0
                    && self.compare(&count, &Num::constant(0), at)? == std::cmp::Ordering::Equal
                {
                    return Ok(Val::Vector);
                }
                self.note("ALLOC", "VECTOR_ALLOCATION", at);
            }
            // Conservative for all supported element layouts, including &str.
            if count.high > isize::MAX as i128 / 16 {
                return unknown(at, "VECTOR_CAPACITY");
            }
        }
        Ok(Val::Vector)
    }

    fn vector_element(&mut self, f: &Function, e: &Expr) -> Run<bool> {
        match self.eval(f, e)? {
            Val::Unit if matches!(e,Expr::Tuple(t) if t.elems.is_empty()) => Ok(false),
            Val::Int(_) | Val::Bool(_) | Val::Text(_) => Ok(true),
            _ => unknown(e.span(), "VECTOR_ELEMENT"),
        }
    }
}
