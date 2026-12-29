//! Only workspace-contained literal UTF-8 inputs with a matching snapshot.
//! No environment inspection, recursive expansion or linker evaluation.
use super::*;
use syn::{visit::Visit, Expr, ItemConst, Lit, Type};

fn include(root: &Path, file: &Path, c: &ItemConst) -> Option<PathBuf> {
    let Expr::Macro(m) = &*c.expr else {
        return None;
    };
    if !m.mac.path.is_ident("include_str") {
        return None;
    }
    let name = m.mac.parse_body::<syn::LitStr>().ok()?.value();
    if name.contains(['\\', ':']) {
        return None;
    }
    let mut out = file.parent()?.to_owned();
    for part in Path::new(&name).components() {
        use std::path::Component::*;
        match part {
            ParentDir if out != root => {
                out.pop();
            }
            CurDir => (),
            Normal(n) if n != ".git" && n != "target" => out.push(n),
            _ => return None,
        }
        if !out.starts_with(root) || !source_path(&out) {
            return None;
        }
    }
    let meta = out.metadata().ok()?;
    (meta.is_file() && meta.len() <= 1_048_576).then_some(out)
}

/// Extra source identities for the proof. The caller also enforces target exclusion.
pub fn text_inputs(root: &Path, path: &Path, source: &str) -> BTreeSet<PathBuf> {
    struct Inputs<'a>(&'a Path, &'a Path, BTreeSet<PathBuf>);
    impl<'a> Visit<'a> for Inputs<'_> {
        fn visit_item_const(&mut self, c: &'a ItemConst) {
            if let Some(path) = include(self.0, self.1, c) {
                self.2.insert(path);
            }
        }
    }
    let mut v = Inputs(root, path, BTreeSet::new());
    if let Ok(file) = syn::parse_file(source) {
        v.visit_file(&file)
    }
    v.2
}
fn width(s: &str) -> Option<usize> {
    match s {
        "u8" => Some(1),
        "u16" => Some(2),
        "u32" => Some(4),
        "u64" => Some(8),
        _ => None,
    }
}
fn bytes(ty: &str, e: &Expr) -> Option<i128> {
    let Expr::Call(c) = e else { return None };
    let Expr::Path(p) = c.func.as_ref() else {
        return None;
    };
    let [head, tail] = p.path.segments.iter().collect::<Vec<_>>()[..] else {
        return None;
    };
    if p.qself.is_some() || p.path.leading_colon.is_some() || head.ident != ty || c.args.len() != 1
    {
        return None;
    }
    let Expr::Unary(u) = &c.args[0] else {
        return None;
    };
    if !matches!(u.op, syn::UnOp::Deref(_)) {
        return None;
    }
    let Expr::Lit(l) = &*u.expr else { return None };
    let Lit::ByteStr(b) = &l.lit else { return None };
    let mut data = b.value();
    if data.len() != width(ty)? {
        return None;
    }
    if tail.ident == "from_le_bytes" {
        data.reverse()
    } else if tail.ident != "from_be_bytes" {
        return None;
    }
    Some(data.into_iter().fold(0, |n, b| 256 * n + i128::from(b)))
}
impl Index {
    fn array_size(&self, module: &str, ty: &str, e: &Expr) -> Option<i128> {
        let Expr::Cast(c) = e else { return None };
        let Expr::Call(call) = &*c.expr else {
            return None;
        };
        let Expr::Path(p) = call.func.as_ref() else {
            return None;
        };
        let mut path = p.path.clone();
        let args = std::mem::take(&mut path.segments.last_mut()?.arguments);
        if p.qself.is_some()
            || !call.args.is_empty()
            || quote::quote!(#path).to_string() != "core :: mem :: size_of"
        {
            return None;
        }
        let syn::PathArguments::AngleBracketed(g) = args else {
            return None;
        };
        let syn::GenericArgument::Type(arg) = g.args.first()? else {
            return None;
        };
        let Type::Array(a) = self.expand_type(module, arg)? else {
            return None;
        };
        if !matches!(a.elem.as_ref(),Type::Path(t) if t.path.is_ident("u8")) {
            return None;
        }
        let Expr::Lit(l) = a.len else { return None };
        let Lit::Int(i) = l.lit else { return None };
        let size = i.base10_parse::<usize>().ok()? as i128;
        let bits = 8 * width(ty)?;
        (size < (1i128 << bits)).then_some(size)
    }
    pub(super) fn bind_constants(&mut self, root: &Path) {
        for (module, file, c) in std::mem::take(&mut self.local.pending) {
            let id = format!("{module}::{}", c.ident);
            if let Some(value) = self.float_constant(&module, &c) {
                self.local.floats.insert(id.clone(), value);
                self.local.blocked.remove(&id);
                continue;
            }
            match c.ty.as_ref() {
                Type::Reference(r)
                    if r.mutability.is_none()
                        && matches!(r.elem.as_ref(),Type::Path(p) if p.path.is_ident("str")) =>
                {
                    let text = if let Expr::Lit(syn::ExprLit {
                        lit: Lit::Str(l), ..
                    }) = c.expr.as_ref()
                    {
                        l.value()
                    } else {
                        let Some(p) = include(root, &root.join(&file), &c) else {
                            continue;
                        };
                        let Ok(text) = std::fs::read_to_string(&p) else {
                            continue;
                        };
                        let h = digest(&text);
                        self.files.insert(p, h.clone());
                        self.layout.push((module.clone(), format!("text:{id}:{h}")));
                        text
                    };
                    self.local.texts.insert(id.clone(), text);
                }
                Type::Path(t) if t.path.get_ident().is_some() => {
                    let ty = t.path.get_ident().unwrap().to_string();
                    let Some(n) =
                        bytes(&ty, &c.expr).or_else(|| self.array_size(&module, &ty, &c.expr))
                    else {
                        continue;
                    };
                    self.constants.insert(id.clone(), (ty, n));
                }
                _ => continue,
            }
            self.local.blocked.remove(&id);
        }
    }
}

pub(super) fn integer_constant(c: &syn::ItemConst) -> Option<(String, i128)> {
    let syn::Type::Path(t) = &*c.ty else {
        return None;
    };
    let ty = t.path.get_ident()?.to_string();
    if !matches!(
        ty.as_str(),
        "i8" | "i16" | "i32" | "i64" | "isize" | "u8" | "u16" | "u32" | "u64" | "usize"
    ) {
        return None;
    }
    let (literal, sign) = match &*c.expr {
        syn::Expr::Unary(u) if matches!(u.op, syn::UnOp::Neg(_)) => (&*u.expr, -1),
        value => (value, 1),
    };
    let syn::Expr::Lit(l) = literal else {
        return None;
    };
    let syn::Lit::Int(n) = &l.lit else {
        return None;
    };
    Some((ty, n.base10_parse::<i128>().ok()?.checked_mul(sign)?))
}
