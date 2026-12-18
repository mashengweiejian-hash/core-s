use super::*;
impl Machine<'_> {
    pub(super) fn capture(&self, id: usize, at: Span, view: &[(String, Val)]) -> Option<Value> {
        let function = self.s.stack.last()?;
        let f = self.program.functions.get(function)?;
        let obj = &self.s.objects[id];
        let (insert, kind) = self.s.insertion.unwrap_or((at, "block_end"));
        let mut owner = None;
        let mut seen = BTreeSet::new();
        let mut live = vec![];
        for (n, (key, val)) in view.iter().enumerate().rev() {
            if !seen.insert(key) {
                continue;
            }
            if matches!(val,Val::Own(k) if *k==id) {
                owner = Some(key);
            }
            if n < f.body.sig.inputs.len()
                && matches!(
                    val,
                    Val::Int(_) | Val::Bool(_) | Val::Slice(..) | Val::Record(_)
                )
            {
                live.push(n);
            }
        }
        Some(
            json!({"scope":function,"file":f.file,"kind":kind,"start":insert.byte_range().start,
           "binding":owner?,"live":live,"ty":obj.ty,"state":obj.state}),
        )
    }
}

impl Machine<'_> {
    /// Capture before moving arguments. Keep only names whose single original
    /// evaluation can be replayed verbatim. An argument failure never attaches
    /// a witness for the (as yet unentered) outer function.
    pub(super) fn live_call(&self, f: &Function, c: &syn::ExprCall) -> Option<Value> {
        let mut args = vec![];
        for e in &c.args {
            let Expr::Path(p) = e else { return None };
            let name = p.path.get_ident()?.to_string();
            let n = self.local(&name)?;
            let v = &self.s.locals[n].1;
            if p.qself.is_some()
                || args.contains(&name)
                || matches!(v, Val::Moved | Val::Ref(_))
                || v.id()
                    .is_some_and(|i| self.s.objects[i].finished || self.s.objects[i].disposed)
            {
                return None;
            }
            args.push(name);
        }
        let range = c.span().byte_range();
        Some(
            json!({"file":f.file,"scope":self.s.stack.first()?,"start":range.start,
            "end":range.end,"callee_end":c.func.span().byte_range().end,"arguments":args}),
        )
    }
}

impl Machine<'_> {
    // A requirement must hold at the actual edited call on *every* reached
    // path, not just on the path that produced the original diagnostic.
    pub(super) fn check_site(&self, target: &str, at: Span, args: &[Val]) -> Run<()> {
        let Some(site) = &self.program.trial else {
            return Ok(());
        };
        if self.s.stack.last() != Some(&site.scope) || at.byte_range().start != site.offset {
            return Ok(());
        }
        if target != site.symbol {
            return unknown(at, "PREVIEW_TARGET");
        }
        for &i in &site.nonzero {
            let Some(Val::Int(n)) = args.get(i) else {
                return unknown(at, "PREVIEW_ARGUMENT");
            };
            let n = n.narrowed(&self.s);
            if n.low <= 0 && n.high >= 0 {
                return unknown(at, "PREVIEW_REQUIRES_NONZERO");
            }
        }
        site.seen.set(true);
        Ok(())
    }
}
