//! v0.6 primitive float effects. A derived value may be any IEEE value.
//! In particular, no range, monotonicity or accuracy is assumed for libm.
//! Even a single input has an unordered branch, independent of the ordered
//! interval from negative to positive infinity.
use super::*;
use std::cmp::Ordering::{self, Equal, Greater, Less};
use syn::{BinOp, Lit, UnOp};

#[derive(Clone, Copy, Debug, PartialEq)]
enum Width {
    Single,
    Double,
    Infer,
}

impl Width {
    fn parse(ty: &str) -> Option<Self> {
        match ty {
            "f32" => Some(Self::Single),
            "f64" => Some(Self::Double),
            _ => None,
        }
    }

    fn merge(self, other: Self) -> Option<Self> {
        match (self, other) {
            (Self::Infer, w) | (w, Self::Infer) => Some(w),
            (a, b) if a == b => Some(a),
            _ => None,
        }
    }
}

#[derive(Clone, Debug, PartialEq)]
enum Origin {
    // Keep both roundings until a typed operand fixes the width. Bits make
    // NaN and signed zeros stable for frame snapshots, not for comparisons.
    Constant(u32, u64),
    Input(String),
    Derived,
}

#[derive(Clone, Debug, PartialEq)]
pub(crate) struct Float {
    width: Width,
    origin: Origin,
}

impl Float {
    pub(super) fn input(ty: &str, key: &str) -> Option<Self> {
        Some(Self {
            width: Width::parse(ty)?,
            origin: Origin::Input(key.into()),
        })
    }

    pub(super) fn typed(&self, ty: &str) -> Option<Self> {
        let width = self.width.merge(Width::parse(ty)?)?;
        Some(Self {
            width,
            origin: self.origin.clone(),
        })
    }

    pub(super) fn assign_to(&self, prior: &Self, at: Span) -> Run<Self> {
        let Some(width) = self.width.merge(prior.width) else {
            return unknown(at, "FLOAT_TYPE");
        };
        Ok(Self {
            width,
            origin: self.origin.clone(),
        })
    }

    fn constant(width: Width, small: f32, large: f64) -> Self {
        Self {
            width,
            origin: Origin::Constant(small.to_bits(), large.to_bits()),
        }
    }

    pub(super) fn literal(lit: &Lit) -> Option<Self> {
        let (suffix, digits) = match lit {
            Lit::Float(f) => (f.suffix(), f.base10_digits()),
            Lit::Int(i) if !i.suffix().is_empty() => (i.suffix(), i.base10_digits()),
            _ => return None,
        };
        let width = if suffix.is_empty() {
            Width::Infer
        } else {
            Width::parse(suffix)?
        };
        Some(Self::constant(
            width,
            digits.parse().ok()?,
            digits.parse().ok()?,
        ))
    }

    // A loop invariant may forget the value, never the declared width.
    pub(super) fn widen(&mut self) {
        self.origin = Origin::Derived;
    }

    pub(super) fn negated(&self) -> Self {
        match self.origin {
            Origin::Constant(a, b) => {
                Self::constant(self.width, -f32::from_bits(a), -f64::from_bits(b))
            }
            _ => Self {
                width: self.width,
                origin: Origin::Derived,
            },
        }
    }

    fn arithmetic(&self, rhs: &Self, op: &BinOp) -> Option<Self> {
        let width = self.width.merge(rhs.width)?;
        // Only primitive operators fold. Do not evaluate transcendental
        // functions on this host to prune branches on another target.
        macro_rules! apply {
            ($a:expr, $b:expr) => {{
                let (a, b) = ($a, $b);
                match op {
                    BinOp::Add(_) | BinOp::AddAssign(_) => a + b,
                    BinOp::Sub(_) | BinOp::SubAssign(_) => a - b,
                    BinOp::Mul(_) | BinOp::MulAssign(_) => a * b,
                    BinOp::Div(_) | BinOp::DivAssign(_) => a / b,
                    BinOp::Rem(_) | BinOp::RemAssign(_) => a % b,
                    _ => return None,
                }
            }};
        }
        if let (Origin::Constant(a, b), Origin::Constant(c, d)) = (&self.origin, &rhs.origin) {
            Some(Self::constant(
                width,
                apply!(f32::from_bits(*a), f32::from_bits(*c)),
                apply!(f64::from_bits(*b), f64::from_bits(*d)),
            ))
        } else if matches!(
            op,
            BinOp::Add(_)
                | BinOp::Sub(_)
                | BinOp::Mul(_)
                | BinOp::Div(_)
                | BinOp::Rem(_)
                | BinOp::AddAssign(_)
                | BinOp::SubAssign(_)
                | BinOp::MulAssign(_)
                | BinOp::DivAssign(_)
                | BinOp::RemAssign(_)
        ) {
            Some(Self {
                width,
                origin: Origin::Derived,
            })
        } else {
            None
        }
    }
}

impl Index {
    // The declaration pass reserves std, core and primitive spellings.
    // Reject ambiguous paths, local prefixes and Cargo replacements here too.
    fn float_path(&self, module: &str, path: &syn::Path) -> Option<String> {
        if !self.rules.supports_v6() || path.segments.iter().any(|s| !s.arguments.is_none()) {
            return None;
        }
        let scope = &self.scopes[module];
        let deps = &self.units[module.split("::").next()?].deps;
        let mut parts: Vec<_> = path.segments.iter().map(|s| s.ident.to_string()).collect();
        let mut absolute = path.leading_colon.is_some();
        if !absolute {
            let first = parts.first()?;
            if scope.locals.contains(first) || deps.contains_key(first) {
                return None;
            }
            if let Some(alias) = scope.aliases.get(first) {
                parts.splice(..1, alias.iter().cloned());
                if parts.first()?.is_empty() {
                    parts.remove(0);
                    absolute = true;
                }
            }
        }
        let first = parts.first()?;
        if scope.locals.contains(first)
            || scope.aliases.contains_key(first)
            || deps.contains_key(first)
            || (first == "std" && self.is_core_only(module))
            || (absolute && first != "std" && first != "core")
        {
            return None;
        }
        Some(parts.join("::"))
    }

    pub(super) fn float_type(&self, module: &str, ty: &Type) -> Option<&'static str> {
        let Type::Path(t) = ty else { return None };
        if t.qself.is_some() {
            return None;
        }
        primitive(&self.float_path(module, &t.path)?)
    }

    pub(super) fn float_member(
        &self,
        module: &str,
        path: &syn::Path,
    ) -> Option<(&'static str, String)> {
        let full = self.float_path(module, path)?;
        let (base, member) = full.rsplit_once("::")?;
        Some((primitive(base)?, member.into()))
    }

    pub(super) fn float_value(&self, module: &str, path: &syn::Path) -> Option<Float> {
        let full = self.float_path(module, path)?;
        let (base, name) = full.rsplit_once("::")?;
        let (width, associated) = match base {
            "core::f32::consts" | "std::f32::consts" => (Width::Single, false),
            "core::f64::consts" | "std::f64::consts" => (Width::Double, false),
            _ => (Width::parse(primitive(base)?)?, true),
        };
        macro_rules! constants {
            ($($c:ident),*) => {
                match name {
                    $(stringify!($c) => (std::f32::consts::$c, std::f64::consts::$c),)*
                    _ => return None
                }
            };
        }
        let (small, large) = if associated {
            match name {
                "NAN" => (f32::NAN, f64::NAN),
                "INFINITY" => (f32::INFINITY, f64::INFINITY),
                "NEG_INFINITY" => (f32::NEG_INFINITY, f64::NEG_INFINITY),
                "MAX" => (f32::MAX, f64::MAX),
                "MIN" => (f32::MIN, f64::MIN),
                "MIN_POSITIVE" => (f32::MIN_POSITIVE, f64::MIN_POSITIVE),
                "EPSILON" => (f32::EPSILON, f64::EPSILON),
                _ => return None,
            }
        } else {
            constants!(
                PI,
                TAU,
                E,
                FRAC_PI_2,
                FRAC_PI_3,
                FRAC_PI_4,
                FRAC_PI_6,
                FRAC_PI_8,
                FRAC_1_PI,
                FRAC_2_PI,
                FRAC_2_SQRT_PI,
                FRAC_1_SQRT_2,
                SQRT_2,
                LN_2,
                LN_10,
                LOG2_E,
                LOG10_E,
                LOG2_10,
                LOG10_2
            )
        };
        Some(Float::constant(width, small, large))
    }

    // Closed initializers. Paths can only designate the reserved float
    // constants. Block entry separately rejects shadowing of their imports.
    pub(crate) fn float_constant(&self, module: &str, c: &syn::ItemConst) -> Option<Float> {
        let ty = self.float_type(module, &c.ty)?;
        if !c.generics.params.is_empty() || c.generics.where_clause.is_some() {
            return None;
        }
        self.float_initializer(module, &c.expr)?.typed(ty)
    }

    fn float_initializer(&self, module: &str, e: &Expr) -> Option<Float> {
        match e {
            Expr::Lit(l) => Float::literal(&l.lit),
            Expr::Paren(p) => self.float_initializer(module, &p.expr),
            Expr::Path(p) if p.qself.is_none() => self.float_value(module, &p.path),
            Expr::Unary(u) if matches!(u.op, UnOp::Neg(_)) => {
                Some(self.float_initializer(module, &u.expr)?.negated())
            }
            Expr::Binary(b) => self
                .float_initializer(module, &b.left)?
                .arithmetic(&self.float_initializer(module, &b.right)?, &b.op),
            _ => None,
        }
    }
}

fn primitive(base: &str) -> Option<&'static str> {
    match base {
        "f32" | "core::primitive::f32" | "std::primitive::f32" => Some("f32"),
        "f64" | "core::primitive::f64" | "std::primitive::f64" => Some("f64"),
        _ => None,
    }
}

// IEEE sign-magnitude to a contiguous comparison rank. Both zero bits
// map to rank 0. Every rank between the two infinities is inhabited.
fn rank(bits: u64, width: Width) -> Option<i64> {
    let (sign, infinity) = match width {
        Width::Single => (1u64 << 31, u64::from(f32::INFINITY.to_bits())),
        Width::Double => (1u64 << 63, f64::INFINITY.to_bits()),
        Width::Infer => return None,
    };
    let magnitude = bits & !sign;
    if magnitude > infinity {
        None
    } else if bits & sign != 0 {
        Some(-(magnitude as i64))
    } else {
        Some(magnitude as i64)
    }
}

impl Float {
    fn rank(&self, width: Width) -> Option<i64> {
        let Origin::Constant(a, b) = self.origin else {
            return None;
        };
        rank(
            if width == Width::Single {
                u64::from(a)
            } else {
                b
            },
            width,
        )
    }
}

impl Machine<'_> {
    // Partition only named original inputs. A prior constraint belongs
    // to this input and all of its copies, never to a computed result.
    fn float_ordered(&mut self, key: &str, width: Width) -> Run<Option<(i64, i64)>> {
        if let Some(prior) = self.s.float_bounds.get(key) {
            return Ok(*prior);
        }
        let range = if self.choose(2)? == 0 {
            self.s.trace.push(format!("{key}=NaN"));
            None
        } else {
            self.s.trace.push(format!("{key}=ordered"));
            let high = match width {
                Width::Single => i64::from(f32::INFINITY.to_bits()),
                Width::Double => f64::INFINITY.to_bits() as i64,
                Width::Infer => return unknown(Span::call_site(), "FLOAT_TYPE"),
            };
            Some((-high, high))
        };
        self.s.float_bounds.insert(key.into(), range);
        Ok(range)
    }

    fn float_against(
        &mut self,
        key: &str,
        width: Width,
        bound: Option<i64>,
    ) -> Run<Option<Ordering>> {
        let Some(n) = bound else { return Ok(None) };
        let Some((low, high)) = self.float_ordered(key, width)? else {
            return Ok(None);
        };
        let choices: Vec<_> = [
            (Less, low, high.min(n - 1)),
            (Equal, low.max(n), high.min(n)),
            (Greater, low.max(n + 1), high),
        ]
        .into_iter()
        .filter(|(_, a, b)| a <= b)
        .collect();
        let (ord, a, b) = choices[self.choose(choices.len())?];
        self.s.float_bounds.insert(key.into(), Some((a, b)));
        self.s.trace.push(format!("{key} rank {a}..={b}"));
        Ok(Some(ord))
    }

    pub(super) fn float_binary(&mut self, a: &Float, b: &Float, op: &BinOp, at: Span) -> Run {
        let Some(w) = a.width.merge(b.width) else {
            return unknown(at, "FLOAT_TYPE");
        };
        if let Some(value) = a.arithmetic(b, op) {
            return Ok(Val::Float(value));
        }
        let test: fn(Option<Ordering>) -> bool = match op {
            BinOp::Eq(_) => |ord| ord == Some(Equal),
            BinOp::Ne(_) => |ord| ord != Some(Equal),
            BinOp::Lt(_) => |ord| ord == Some(Less),
            BinOp::Le(_) => |ord| matches!(ord, Some(Less | Equal)),
            BinOp::Gt(_) => |ord| ord == Some(Greater),
            BinOp::Ge(_) => |ord| matches!(ord, Some(Greater | Equal)),
            _ => return unknown(at, "UNMODELED_OPERATOR"),
        };
        use Origin::*;
        let ord = match (&a.origin, &b.origin) {
            (Constant(..), Constant(..)) => {
                let cmp = |width| Some(a.rank(width)?.cmp(&b.rank(width)?));
                if w == Width::Infer {
                    let small = test(cmp(Width::Single));
                    if small != test(cmp(Width::Double)) {
                        return Ok(Val::Bool(self.uncertain("float-width")?));
                    }
                    return Ok(Val::Bool(small));
                }
                cmp(w)
            }
            (Input(x), Input(y)) if x == y => self.float_ordered(x, w)?.map(|_| Equal),
            (Input(x), Constant(..)) => self.float_against(x, w, b.rank(w))?,
            (Constant(..), Input(y)) => self.float_against(y, w, a.rank(w))?.map(Ordering::reverse),
            (Constant(..), _) if w != Width::Infer && a.rank(w).is_none() => None,
            (_, Constant(..)) if w != Width::Infer && b.rank(w).is_none() => None,
            // Explore the full Boolean image. A possible path alone
            // cannot certify a concrete panic or allocation.
            _ => return Ok(Val::Bool(self.uncertain("float-comparison")?)),
        };
        Ok(Val::Bool(test(ord)))
    }

    pub(super) fn float_method(
        &mut self,
        f: &Function,
        value: &Float,
        name: &str,
        args: &[Val],
        at: Span,
    ) -> Run {
        let width = value.width;
        if width == Width::Infer && name != "abs" {
            return unknown(at, "FLOAT_TYPE");
        }
        // In no_std a dot method supplied by an extension trait could
        // have the same name as a std-only intrinsic.
        if self.program.is_core_only(&f.module) && !matches!(name, "abs" | "is_nan") {
            return unknown(at, "FLOAT_METHOD");
        }
        match (name, args) {
            ("is_nan", []) => return self.float_binary(value, value, &syn::parse_quote!(!=), at),
            ("abs", []) => {
                if let Origin::Constant(a, b) = value.origin {
                    return Ok(Val::Float(Float::constant(
                        width,
                        f32::from_bits(a).abs(),
                        f64::from_bits(b).abs(),
                    )));
                }
            }
            ("sin" | "cos" | "sqrt", []) => (),
            ("powf", [Val::Float(exp)]) if exp.width.merge(width).is_some() => (),
            ("powi", [Val::Int(n)])
                if n.low >= i32::MIN as i128
                    && n.high <= i32::MAX as i128
                    && n.range_width()
                        .is_none_or(|r| r == (i32::MIN as i128, i32::MAX as i128)) => {}
            _ => return unknown(at, "FLOAT_METHOD"),
        }
        Ok(Val::Float(Float {
            width,
            origin: Origin::Derived,
        }))
    }

    pub(super) fn float_compound(&mut self, f: &Function, b: &syn::ExprBinary, slot: usize) -> Run {
        let rhs = self.eval(f, &b.right)?;
        let (Val::Float(lhs), Val::Float(rhs)) = (&self.s.locals[slot].1, rhs) else {
            return unknown(b.span(), "ASSIGN_TYPE");
        };
        let Some(value) = lhs.arithmetic(&rhs, &b.op) else {
            return unknown(b.span(), "FLOAT_TYPE");
        };
        self.s.locals[slot].1 = Val::Float(value);
        Ok(Val::Unit)
    }
}
