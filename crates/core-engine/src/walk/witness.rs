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
