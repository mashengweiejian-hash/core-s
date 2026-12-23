//! Interpret only the normalized clauses emitted by core-spec.
use super::*;
use syn::{punctuated::Punctuated, Expr, Meta, Token};

#[derive(Clone, Debug)]
pub struct Clause {
    pub(super) name: String,
    pub(super) outcome: String,
    pub(super) field: String,
    pub(super) expected: Option<Value>,
}
fn terms(m: &Meta) -> Option<Vec<Meta>> {
    Some(
        m.require_list()
            .ok()?
            .parse_args_with(Punctuated::<Meta, Token![,]>::parse_terminated)
            .ok()?
            .into_iter()
            .collect(),
    )
}
impl Clause {
    fn parse(name: &str) -> Option<Self> {
        let meta = syn::parse_str::<Meta>(name).ok()?;
        if !meta.path().is_ident("ensures") {
            return None;
        }
        let args = terms(&meta)?;
        let [when, pred] = args.as_slice() else {
            return None;
        };
        let outcome = when.path().get_ident()?.to_string();
        if !matches!(outcome.as_str(), "on_ok" | "on_err") {
            return None;
        }
        let args = pred
            .require_list()
            .ok()?
            .parse_args_with(Punctuated::<Expr, Token![,]>::parse_terminated)
            .ok()?;
        let Expr::Path(path) = args.first()? else {
            return None;
        };
        let field = path.path.get_ident()?.to_string();
        let expected = if pred.path().is_ident("unchanged") && args.len() == 1 {
            None
        } else if pred.path().is_ident("eq") && args.len() == 2 {
            let Expr::Lit(l) = &args[1] else { return None };
            Some(match &l.lit {
                syn::Lit::Int(i) => json!(i.base10_parse::<u64>().ok()?),
                syn::Lit::Bool(b) => json!(b.value),
                _ => return None,
            })
        } else {
            return None;
        };
        Some(Self {
            name: name.into(),
            outcome,
            field,
            expected,
        })
    }
}
pub fn clauses(source: &[String]) -> Result<Vec<Clause>> {
    if source.is_empty() {
        return Err("NO_ENSURES");
    }
    source
        .iter()
        .map(|s| Clause::parse(s).ok_or("UNSUPPORTED_CLAUSE"))
        .collect()
}
fn differences(a: &Value, b: &Value, prefix: &str, out: &mut BTreeSet<String>) {
    if a == b {
        return;
    }
    match (a, b) {
        (Value::Object(x), Value::Object(y)) => {
            for key in x.keys().chain(y.keys()).collect::<BTreeSet<_>>() {
                let p = format!("{prefix}/{key}");
                if !x.contains_key(key) || !y.contains_key(key) {
                    out.insert(p);
                } else {
                    differences(&x[key], &y[key], &p, out);
                }
            }
        }
        (Value::Array(x), Value::Array(y)) if x.len() == y.len() => {
            for (i, (l, r)) in x.iter().zip(y).enumerate() {
                differences(l, r, &format!("{prefix}/{i}"), out);
            }
        }
        _ => {
            out.insert(prefix.into());
        }
    }
}

#[derive(Clone)]
pub struct Judge<'a> {
    pub subject: &'a str,
    pub domain: &'a Domain,
    pub clauses: Vec<Clause>,
    pub hits: BTreeMap<String, u64>,
    pub observed: BTreeMap<String, u64>,
}
impl Judge<'_> {
    pub fn complete(&self) -> bool {
        if self.domain.protocol == 2 {
            return crate::invariant::complete(self);
        }
        self.clauses.iter().all(|c| self.hits.contains_key(&c.name))
    }
    pub fn inspect(&mut self, seq: &Sequence, rows: &Value) -> Result<Option<Value>> {
        if self.domain.protocol == 2 {
            return crate::invariant::inspect(self, seq, rows);
        }
        let steps = rows
            .as_array()
            .filter(|x| x.len() == seq.len())
            .ok_or("INCOMPLETE_SEQUENCE")?;
        for (i, (a, row)) in seq.iter().zip(steps).enumerate() {
            if row["op"].as_u64() != Some(a.op as u64) {
                return Err("STEP_ORDER");
            }
            let symbol = &self.domain.ops[a.op].symbol;
            let (actual, expected) = (&row["actual"], &row["expected"]);
            let code = actual["code"].as_u64().ok_or("NO_OUTCOME")?;
            let want = expected["code"].as_u64().ok_or("NO_ORACLE")?;
            if !row["before"].is_object() || !row["after"].is_object() {
                return Err("NO_OBSERVATIONS");
            }
            let outcome = if code == 0 { "on_ok" } else { "on_err" };
            if symbol == self.subject {
                *self.observed.entry(outcome.into()).or_default() += 1;
            }
            let failure = |rule: &str, left: &Value, right: &Value| {
                let mut fields = BTreeSet::new();
                differences(left, right, "", &mut fields);
                json!({"step":i,"root":{"symbol":symbol,"rule":rule,"exit":outcome,"code":code,
                   "expected_code":want,"fields":fields},"observation":row})
            };
            if symbol == self.subject {
                for c in &self.clauses {
                    let before = &row["before"][&c.field];
                    let after = &row["after"][&c.field];
                    if before.is_null() || after.is_null() {
                        return Err("MISSING_PROJECTION");
                    }
                    if c.outcome != outcome {
                        continue;
                    }
                    *self.hits.entry(c.name.clone()).or_default() += 1;
                    let expected = c.expected.as_ref().unwrap_or(before);
                    if expected != after {
                        return Ok(Some(failure(&c.name, expected, after)));
                    }
                }
            }
            if expected != actual {
                return Ok(Some(failure("reference_model", expected, actual)));
            }
        }
        Ok(None)
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn no_vacuous_clause() {
        let domain: Domain =
            serde_json::from_value(json!({"protocol":1,"ops":[{"symbol":"x","args":[]}]})).unwrap();
        let mut judge = Judge {
            subject: "x",
            domain: &domain,
            clauses: clauses(&["ensures(on_ok, eq(v, true))".into()]).unwrap(),
            hits: BTreeMap::new(),
            observed: BTreeMap::new(),
        };
        let seq = domain.alphabet("x").unwrap();
        let mut row = json!([{"op":0,"before":{"v":false},"after":{"v":false},"actual":{"code":1},"expected":{"code":1}}]);
        assert!(judge.inspect(&seq, &row).unwrap().is_none());
        assert!(!judge.complete());
        row[0]["expected"]["code"] = json!(0);
        row[0]["actual"]["code"] = json!(0);
        assert!(judge.inspect(&seq, &row).unwrap().is_some());
        row[0]["after"] = json!({});
        assert!(judge.inspect(&seq, &row).is_err());
    }
}
