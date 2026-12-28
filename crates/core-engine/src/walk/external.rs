//! Record each evaluated external edge, including rejected calls. No external
//! body is inlined. The returned interval has no symbolic equality to any input.
use super::*;
impl Machine<'_> {
    pub(super) fn external(&mut self, f: &Function, target: &str, args: &[Val], at: Span) -> Run {
        let unit = f.module.split("::").next().unwrap();
        let row = &self.program.mixed.as_ref().unwrap()[format!("{unit}::{target}")];
        let mut path = self.s.stack.clone();
        path.push(target.trim_start_matches('@').into());
        self.s.external_calls += 1;
        let evaluated = self.assume(row, args, at);
        let reason = match &evaluated {
            Err(Signal::Stop(_, why, _)) => Some(*why),
            _ => None,
        };
        let site = json!({"id":row["id"],"version":row["version"],"target":target,"path":path,
            "span":location(&f.file,at),"callers":self.s.callers,"digest":row["digest"],"reason":reason});
        self.s.sites.insert(site.to_string(), site);
        if evaluated.is_err() {
            self.s.stack.push(target.into())
        }
        evaluated
    }
    fn assume(&self, row: &Value, args: &[Val], at: Span) -> Run {
        if row["kind"] == "guard" {
            return unknown(at, "GUARD_BINDING");
        }
        if row.is_null() {
            return unknown(at, "UNMODELED_EXTERNAL");
        }
        if let Some(reason) = row["reason"].as_str() {
            let why = match reason {
                "BOUNDARY_EXPIRED" => "BOUNDARY_EXPIRED",
                "BOUNDARY_TARGET" => "BOUNDARY_TARGET",
                "BOUNDARY_SIGNATURE" => "BOUNDARY_SIGNATURE",
                "BOUNDARY_IDENTITY" => "BOUNDARY_IDENTITY",
                "BOUNDARY_EFFECTS" => "BOUNDARY_EFFECTS",
                "FFI_LIBRARY" => "FFI_LIBRARY",
                "BOUNDARY_UNAPPROVED" => "BOUNDARY_UNAPPROVED",
                _ => "BOUNDARY_INVALID",
            };
            return unknown(at, why);
        }
        if !row["roots"]
            .as_array()
            .is_some_and(|v| v.iter().any(|k| k == &self.s.stack[0]))
        {
            return unknown(at, "BOUNDARY_ROOT");
        }
        let [Val::Int(arg)] = args else {
            return unknown(at, "BOUNDARY_ARGUMENT");
        };
        let n = arg.narrowed(&self.s);
        let number = |k: &str| {
            row[k]
                .as_u64()
                .map(i128::from)
                .ok_or(Signal::Stop("UNKNOWN", "BOUNDARY_RANGE", at))
        };
        if n.low < number("min")? || n.high > number("max")? || n.low > n.high {
            return unknown(at, "BOUNDARY_PRECONDITION");
        }
        // Distinct coordinates even for repeated calls with identical operands.
        let mut ret = Num::named("u32", &format!("@boundary/{}", self.s.external_calls)).unwrap();
        ret.low = number("result_min")?;
        ret.high = number("result_max")?;
        Ok(Val::Int(ret))
    }
}
