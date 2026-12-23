use super::*;
use serde::{Deserialize, Serialize};

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Domain {
    pub protocol: u8,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub invariant: Option<crate::invariant::Binding>,
    pub ops: Vec<Op>,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Op {
    pub symbol: String,
    pub args: Vec<Vec<u64>>,
}
#[derive(Serialize, Deserialize, PartialEq, Eq, Clone, Debug)]
#[serde(deny_unknown_fields)]
pub struct Action {
    pub op: usize,
    pub args: Vec<u64>,
}
pub type Sequence = Vec<Action>;
pub const SAMPLES: usize = 256;
pub const LENGTH: usize = 6;
pub const EXHAUSTIVE: usize = 3;
pub const SEARCH_LIMIT: usize = 65536;
pub fn wire(seq: &Sequence) -> String {
    seq.iter()
        .map(|a| {
            std::iter::once(a.op.to_string())
                .chain(a.args.iter().map(u64::to_string))
                .collect::<Vec<_>>()
                .join(" ")
        })
        .collect::<Vec<_>>()
        .join(";")
}

impl Domain {
    pub fn alphabet(&self, subject: &str) -> Result<Vec<Action>> {
        if !matches!(
            (self.protocol, self.invariant.is_some()),
            (1, false) | (2, true)
        ) || !self.ops.iter().any(|op| op.symbol == subject)
        {
            return Err("UNBOUND_ADAPTER");
        }
        let mut names = BTreeSet::new();
        let mut all = vec![];
        for (op, d) in self.ops.iter().enumerate() {
            if !names.insert(&d.symbol) || d.symbol.is_empty() || d.args.len() > 8 {
                return Err("INVALID_DOMAIN");
            }
            let mut list = vec![Action { op, args: vec![] }];
            for values in &d.args {
                if values.is_empty()
                    || !values.windows(2).all(|x| x[0] < x[1])
                    || list.len() * values.len() > 32
                {
                    return Err("INVALID_RANGE");
                }
                let mut next = vec![];
                for a in &list {
                    for &x in values {
                        let mut b = a.clone();
                        b.args.push(x);
                        next.push(b);
                    }
                }
                list = next;
            }
            all.extend(list);
            if all.len() > 32 {
                return Err("DOMAIN_LIMIT");
            }
        }
        Ok(all)
    }
}

// SplitMix64, with an explicit, version-stable enumeration order.
pub fn sample(alphabet: &[Action], state: &mut u64) -> Sequence {
    (0..LENGTH)
        .map(|_| {
            *state = state.wrapping_add(0x9e3779b97f4a7c15);
            let mut z = *state;
            z = (z ^ (z >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94d049bb133111eb);
            alphabet[((z ^ (z >> 31)) % alphabet.len() as u64) as usize].clone()
        })
        .collect()
}
pub fn shortlex(alphabet: &[Action], max: usize) -> impl Iterator<Item = Sequence> + '_ {
    (1..=max).flat_map(move |len| {
        (0..alphabet.len().pow(len as u32)).map(move |mut ordinal| {
            let mut row = Vec::with_capacity(len);
            for _ in 0..len {
                row.push(alphabet[ordinal % alphabet.len()].clone());
                ordinal /= alphabet.len();
            }
            row.reverse();
            row
        })
    })
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn length_then_numeric_args() {
        let d: Domain = serde_json::from_value(
            json!({"protocol":1,"ops":[{"symbol":"m::f","args":[[0,7],[1,2]]}]}),
        )
        .unwrap();
        let a = d.alphabet("m::f").unwrap();
        let s: Vec<_> = shortlex(&a, 2).map(|x| wire(&x)).collect();
        assert_eq!(s.len(), 20);
        assert_eq!(s[4], "0 0 1;0 0 1");
        assert_eq!(s[19], "0 7 2;0 7 2");
    }
}
