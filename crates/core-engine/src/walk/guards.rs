//! Linear external capabilities. A handle moves through the ordinary value
//! stack. The frame owns the sole state machine, including implicit exits.
use super::*;

#[derive(Clone, PartialEq)]
pub(super) struct Ticket {
    row: Value,
    coordinates: Vec<Num>,
    pub(super) live: bool,
    pub(super) disposed: bool,
    transferred: bool,
}

impl Val {
    pub(super) fn guard_id(&self) -> Option<usize> {
        match self {
            Self::Guard(id) => Some(*id),
            Self::Sum(_, v) => v.guard_id(),
            _ => None,
        }
    }
}

impl Index {
    pub(crate) fn guard_reserved(rows: Option<&Value>, unit: &str, name: &str) -> bool {
        rows.and_then(Value::as_object).is_some_and(|rows| {
            rows.iter().any(|(path, row)| {
                row["kind"] == "guard"
                    && path.split("::").next() == Some(unit)
                    && (row["family"] == name || path.rsplit("::").next() == Some(name))
            })
        })
    }

    pub(crate) fn guard_edge(&self, module: &str, path: &syn::Path) -> Option<&Value> {
        if !self.rules.supports_v8()
            || path.segments.len() != 2
            || path.segments.iter().any(|s| !s.arguments.is_none())
        {
            return None;
        }
        let unit = module.split("::").next()?;
        let alias = path.segments[0].ident.to_string();
        let target = self.resolve(module, path).ok()?;
        if target != format!("@{alias}::{}", path.segments[1].ident) {
            return None;
        }
        let row = self.mixed.as_ref()?.get(format!("{unit}::{target}"))?;
        (row["kind"] == "guard").then_some(row)
    }
}

fn refusal(row: &Value) -> Option<&'static str> {
    Some(match row["reason"].as_str()? {
        "BOUNDARY_IDENTITY" => "BOUNDARY_IDENTITY",
        "BOUNDARY_SIGNATURE" => "BOUNDARY_SIGNATURE",
        "BOUNDARY_EFFECTS" => "BOUNDARY_EFFECTS",
        "BOUNDARY_EXPIRED" => "BOUNDARY_EXPIRED",
        "BOUNDARY_TARGET" => "BOUNDARY_TARGET",
        "BOUNDARY_UNAPPROVED" => "BOUNDARY_UNAPPROVED",
        "BOUNDARY_DISPLAY" => "BOUNDARY_DISPLAY",
        _ => "BOUNDARY_INVALID",
    })
}
impl Machine<'_> {
    fn guard_site(&mut self, row: &Value, op: &str, at: Span) -> Run<()> {
        let root = &self.s.stack[0];
        let grant = &row["grants"][root];
        let mut reason = refusal(row);
        // A transitive proof is conditional on *all* contracted frames, not
        // just the leaf. A missing root is never inferred from an alias.
        if reason.is_none()
            && self.s.stack.iter().any(|id| {
                (id == root
                    || self
                        .program
                        .functions
                        .get(id)
                        .is_some_and(|f| f.contract.is_some()))
                    && row["grants"][id]["approved"] != true
            })
        {
            reason = Some("BOUNDARY_ROOT");
        }
        let mut path = self.s.stack.clone();
        path.push(format!(
            "{}::{op}",
            row["family"].as_str().unwrap_or("guard")
        ));
        let site = json!({"id":row["id"],"version":row["version"],"target":row["family"],
            "path":path,"span":location(&self.s.file,at),"callers":self.s.callers,
            "digest":grant["digest"],"reason":reason,"operation":op,
            "guard":{"family":row["family"],"identity":row["identity"],"scope":row["scope"],"assumption":row["assumption"],
                "target":row["target"],"build":row["build"],"generation":row["generation"],
                "expires":row["expires"],"drop":row["drop"]}});
        self.s.sites.insert(site.to_string(), site);
        if let Some(code) = reason {
            return unknown(at, code);
        }
        Ok(())
    }

    fn coordinates(&self, args: &[Val], row: &Value, at: Span) -> Run<Vec<Num>> {
        let arity = match row["family"].as_str() {
            Some("SpinLockGuard") => 2,
            Some("IrqGuard") => 4,
            _ => return unknown(at, "GUARD_FAMILY"),
        };
        if args.len() != arity {
            return unknown(at, "GUARD_ARITY");
        }
        args.iter()
            .map(|v| {
                let Val::Int(n) = v else {
                    return unknown(at, "GUARD_ARGUMENT");
                };
                let n = n.narrowed(&self.s);
                if n.low < 0 || n.high > u64::MAX as i128 || n.abstract_interval() {
                    return unknown(at, "GUARD_IDENTITY");
                }
                Ok(n)
            })
            .collect()
    }

    fn relation(&mut self, a: &Num, b: &Num, at: Span) -> Run<(i128, i128)> {
        let (x, y) = self.points(a, b, at)?;
        Ok(self.s.domain.range(x, y))
    }

    fn compatible(&mut self, row: &Value, coords: &[Num], at: Span) -> Run<()> {
        let irq = row["family"] == "IrqGuard";
        for i in (0..self.s.guards.len()).rev() {
            let other = &self.s.guards[i];
            if !other.live || other.row["family"] != row["family"] {
                continue;
            }
            let prev = other.coordinates.clone();
            let (lo, hi) = self.relation(&coords[0], &prev[0], at)?;
            if irq {
                if (lo, hi) != (0, 0)
                    || self.relation(&coords[1], &prev[1], at)? != (0, 0)
                    || self.relation(&coords[2], &prev[2], at)? != (1, 1)
                {
                    return unknown(at, "GUARD_NESTING");
                }
                break;
            }
            if lo <= 0 && hi >= 0 {
                return unknown(at, "GUARD_LOCK_ALIAS");
            }
        }
        Ok(())
    }

    pub(super) fn guard_call(&mut self, f: &Function, c: &syn::ExprCall, row: &Value) -> Run {
        let at = c.span();
        let mut args = c.args.iter();
        if row["operation"] == "acquire" {
            let values = self.operands(f, None, args)?;
            self.guard_site(row, "acquire", at)?;
            let coords = self.coordinates(&values, row, at)?;
            if !self.flag("guard-acquired")? {
                return Ok(Val::sum("None", Val::Unit));
            }
            self.compatible(row, &coords, at)?;
            let id = self.s.guards.len();
            self.s.guards.push(Ticket {
                row: row.clone(),
                coordinates: coords,
                live: true,
                disposed: false,
                transferred: false,
            });
            self.s.trace.push(format!("guard #{id} acquired"));
            return Ok(Val::sum("Some", Val::Guard(id)));
        }
        let Some(Expr::Reference(r)) = args.next() else {
            return unknown(at, "GUARD_BORROW");
        };
        let Some(slot) = self.slot(&r.expr).filter(|_| r.mutability.is_some()) else {
            return unknown(at, "GUARD_BORROW");
        };
        let Val::Guard(id) = self.s.locals[slot].1 else {
            return unknown(at, "GUARD_BORROW");
        };
        let values = self.operands(f, None, args)?;
        self.guard_site(row, "release", at)?;
        let actual = self.coordinates(&values, row, at)?;
        let ticket = &self.s.guards[id];
        if ticket.row["identity"] != row["identity"] {
            return unknown(at, "GUARD_BINDING");
        }
        for (given, stored) in actual.iter().zip(ticket.coordinates.clone()) {
            if self.relation(given, &stored, at)? != (0, 0) {
                return unknown(at, "GUARD_IDENTITY");
            }
        }
        self.settle(id, at)?;
        Ok(Val::Unit)
    }

    fn settle(&mut self, id: usize, at: Span) -> Run<()> {
        let current = &self.s.guards[id];
        if !current.live || current.disposed {
            return Err(Signal::Stop("MUST_REPEAT", "GUARD_ALREADY_RELEASED", at));
        }
        if current.row["family"] == "IrqGuard"
            && self.s.guards[id + 1..]
                .iter()
                .any(|g| g.live && g.row["family"] == "IrqGuard")
        {
            return unknown(at, "GUARD_NESTING");
        }
        self.s.guards[id].live = false;
        self.s.trace.push(format!("guard #{id} settled"));
        Ok(())
    }

    pub(super) fn guard_return(
        &mut self,
        id: usize,
        caller: &str,
        root: bool,
        at: Span,
    ) -> Run<()> {
        let ticket = &self.s.guards[id];
        if root
            || !ticket.live
            || ticket.transferred
            || !ticket.row["returns"]
                .as_array()
                .is_some_and(|v| v.iter().any(|s| s == caller))
        {
            return unknown(at, "GUARD_TRANSFER");
        }
        self.guard_site(&ticket.row.clone(), "transfer", at)?;
        self.s.guards[id].transferred = true;
        Ok(())
    }

    pub(super) fn drop_guard(&mut self, id: usize, at: Span) -> Run<()> {
        let ticket = &self.s.guards[id];
        if ticket.disposed {
            return Err(Signal::Stop("MUST_REPEAT", "GUARD_DUPLICATE_OWNER", at));
        }
        if ticket.live {
            let row = ticket.row.clone();
            self.guard_site(&row, "drop", at)?;
            match row["drop"].as_str() {
                Some("automatic") => self.settle(id, at)?,
                Some("manual" | "empty") => {
                    return Err(Signal::Stop("MUST_EXIT", "GUARD_UNRELEASED", at))
                }
                _ => return unknown(at, "GUARD_DROP"),
            }
        }
        self.s.guards[id].disposed = true;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn guard_asm_is_inventory_only() {
        let literal: syn::Item = syn::parse_quote!(
            fn opaque() {
                unsafe { core::arch::asm!("nop") }
            }
        );
        let hidden: syn::Item = syn::parse_quote!(
            fn opaque() {
                unsafe { core::arch::asm!(include_str!("snippet")) }
            }
        );
        let check = crate::audit::inspect(&literal, Rules::V08);
        assert!(check.inline_asm && !check.unsafe_inventory);
        assert!(crate::audit::inspect(&literal, Rules::V06).unsafe_inventory);
        assert!(crate::audit::inspect(&hidden, Rules::V08).unsafe_inventory);
    }

    #[test]
    fn guard_workspace_priority() {
        for (level, code, status) in [
            (0, 0, "PASS"),
            (1, 2, "CONDITIONAL"),
            (2, 2, "UNKNOWN"),
            (3, 1, "REJECT"),
            (4, 3, "ERROR"),
        ] {
            let mut report = Report {
                roots: 1,
                conditional: level >= 1,
                fault: level >= 4,
                ..Report::default()
            };
            if level >= 2 {
                report.block("BOUNDARY_UNAPPROVED");
            }
            if level >= 3 {
                report.issue("MUST_EXIT", "GUARD_UNRELEASED", "caller", Value::Null, &[]);
            }
            let (actual, body) = report.finish("guard");
            assert_eq!(actual, code);
            assert_eq!(body["status"], status);
        }
    }
    #[test]
    fn guard_handle_survives_one_sum() {
        assert_eq!(Val::sum("Some", Val::Guard(3)).guard_id(), Some(3));
        assert_eq!(Val::sum("None", Val::Unit).guard_id(), None);
    }
    #[test]
    fn guard_unknown_codes_fail_closed() {
        assert_eq!(refusal(&json!({"reason":"new"})), Some("BOUNDARY_INVALID"));
        assert_eq!(
            refusal(&json!({"reason":"BOUNDARY_DISPLAY"})),
            Some("BOUNDARY_DISPLAY")
        );
    }
}
