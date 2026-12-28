//! A single direct scalar ABI. Reject aliases, re-exports, generated definitions,
//! hidden generics and arbitrary unsafe blocks. Never treat the body as proved.
use super::*;
use quote::ToTokens;
fn valid(v: &str) -> bool {
    syn::parse_str::<syn::Ident>(v).is_ok_and(|i| i == v) && !v.starts_with("r#")
}
pub fn boundary_signature(src: &str, row: &Value) -> bool {
    let Ok(ast) = syn::parse_file(src) else {
        return false;
    };
    let Some(name) = row["path"].as_str().filter(|x| valid(x)) else {
        return false;
    };
    if row["signature"] != "fn(u32)->u32"
        || !ast.attrs.iter().all(|a| {
            a.path().is_ident("doc")
                && matches!(&a.meta,syn::Meta::NameValue(v) if matches!(&v.value,syn::Expr::Lit(_)))
        })
    {
        return false;
    }
    if row["kind"] == "rust" {
        let mut found = false;
        for item in ast.items {
            let syn::Item::Fn(f) = item else { return false };
            if !f.attrs.is_empty()
                || f.sig.unsafety.is_some()
                || !crate::inventory::plain_block(&f.block)
                || f.block
                    .to_token_stream()
                    .to_string()
                    .split_whitespace()
                    .any(|s| s == "unsafe")
            {
                return false;
            }
            if f.sig.ident != name {
                continue;
            }
            let Some(syn::FnArg::Typed(x)) = f.sig.inputs.first() else {
                return false;
            };
            let syn::Pat::Ident(p) = x.pat.as_ref() else {
                return false;
            };
            if found
                || !matches!(f.vis, syn::Visibility::Public(_))
                || !syn::parse_str::<syn::Signature>(&format!("fn {name}({}:u32)->u32", p.ident))
                    .is_ok_and(|sig| {
                        sig.to_token_stream().to_string() == f.sig.to_token_stream().to_string()
                    })
            {
                return false;
            }
            found = true;
        }
        return found;
    }
    let Some(symbol) = row["link_name"].as_str().filter(|x| valid(x)) else {
        return false;
    };
    let Some(file) = row["library"].as_str() else {
        return false;
    };
    // Approve just this ABI bridge, exactly one call, no fallback or conversion.
    let template = format!(
        r#"
        #[link(name={file:?}, kind="static", modifiers="+verbatim")]
        unsafe extern "C" {{ fn {symbol}(x:u32)->u32; }}
        pub fn {name}(x:u32)->u32 {{ unsafe {{ {symbol}(x) }} }}
    "#
    );
    syn::parse_file(&template)
        .is_ok_and(|a| a.to_token_stream().to_string() == ast.to_token_stream().to_string())
}

// One no_std provider per family. Compare the complete parsed module, not a
// last path segment, a "released" flag or the mere existence of a Drop impl.
// The two foreign effects remain assumptions even for a matching adapter.
pub fn guard_profile(src: &str, row: &Value) -> Option<&'static str> {
    let family = row["family"].as_str()?;
    let acquire = row["path"].as_str().filter(|n| valid(n))?;
    let release = row["release"].as_str().filter(|n| valid(n))?;
    let (fields, signature, raw) = match family {
        "SpinLockGuard" => (
            "lock,owner",
            "(u64,u64)->Option<SpinLockGuard>;(&mut SpinLockGuard,u64,u64)->()",
            "spin",
        ),
        "IrqGuard" => (
            "cpu,context,level,saved",
            "(u64,u64,u64,u64)->Option<IrqGuard>;(&mut IrqGuard,u64,u64,u64,u64)->()",
            "irq",
        ),
        _ => return None,
    };
    if acquire == release || row["signature"] != signature {
        return None;
    }
    let typed = fields
        .split(',')
        .map(|x| format!("{x}:u64"))
        .collect::<Vec<_>>()
        .join(",");
    let stored = fields
        .split(',')
        .map(|x| format!("self.{x}"))
        .collect::<Vec<_>>()
        .join(",");
    let source = syn::parse_file(src).ok()?.to_token_stream().to_string();
    let interface = format!(
        r#"
        #![no_std]
        pub struct {family} {{ {typed}, live:bool }}
        unsafe extern "C" {{
            fn {raw}_begin({typed})->bool;
            fn {raw}_end({typed});
        }}
        pub fn {acquire}({typed})->Option<{family}> {{
            if unsafe {{ {raw}_begin({fields}) }} {{
                Some({family} {{ {fields}, live:true }})
            }} else {{None}}
        }}
        pub fn {release}(g:&mut {family},{typed}) {{
            unsafe {{ {raw}_end({fields}) }}
            g.live=false;
        }}
    "#
    );
    let automatic = format!("if self.live {{ unsafe {{ {raw}_end({stored}) }} self.live=false; }}");
    for (profile, body) in [
        ("automatic", Some(automatic.as_str())),
        ("empty", Some("")),
        ("manual", None),
    ] {
        let mut text = interface.clone();
        if let Some(body) = body {
            text.push_str(&format!(
                "impl Drop for {family} {{fn drop(&mut self) {{{body}}}}}"
            ));
        }
        if syn::parse_file(&text).ok()?.to_token_stream().to_string() == source {
            return Some(profile);
        }
    }
    None
}
