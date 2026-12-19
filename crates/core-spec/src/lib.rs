//! One grammar, used both before expansion and by the identity macro.
use proc_macro2::TokenStream;
use quote::ToTokens;
use std::collections::BTreeSet;
use syn::{
    parse::Parser, punctuated::Punctuated, Error, Expr, FnArg, Item, Meta, Pat, Result, Token, Type,
};

#[derive(Default)]
pub struct Contract {
    pub no_alloc: bool,
    pub no_panic: bool,
    pub consume: Vec<String>,
    pub pending: Vec<String>,
    pub resource: Option<Resource>,
}
pub struct Resource {
    pub state: String,
    pub initial: String,
    pub terminals: BTreeSet<String>,
}
type Terms = Punctuated<Meta, Token![,]>;

fn invalid<T: ToTokens>(node: T, why: &str) -> Error {
    Error::new_spanned(node, format!("core contract: {why}"))
}
fn ident(path: &syn::Path) -> Result<String> {
    path.get_ident()
        .map(ToString::to_string)
        .ok_or_else(|| invalid(path, "expected identifier"))
}
fn name(meta: &Meta) -> Result<String> {
    ident(meta.require_path_only()?)
}
fn terms(meta: &Meta) -> Result<Terms> {
    let list = meta.require_list()?;
    if !matches!(list.delimiter, syn::MacroDelimiter::Paren(_)) {
        return Err(invalid(meta, "expected (...)"));
    }
    list.parse_args_with(Terms::parse_terminated)
}
fn borrowed(t: &Type) -> bool {
    match t {
        Type::Reference(_) => true,
        Type::Paren(p) => borrowed(&p.elem),
        Type::Group(g) => borrowed(&g.elem),
        _ => false,
    }
}
pub fn scalar(s: &str) -> bool {
    matches!(
        s,
        "bool"
            | "char"
            | "u8"
            | "u16"
            | "u32"
            | "u64"
            | "u128"
            | "usize"
            | "i8"
            | "i16"
            | "i32"
            | "i64"
            | "i128"
            | "isize"
            | "f32"
            | "f64"
    )
}

fn resource(m: &Meta, item: &Item) -> Result<Resource> {
    let Item::Struct(s) = item else {
        return Err(invalid(m, "resource requires struct"));
    };
    if !s.generics.params.is_empty() {
        return Err(invalid(&s.generics, "generic resource"));
    }
    let mut state = None;
    let mut initial = None;
    let mut terminals = BTreeSet::new();
    for part in terms(m)? {
        match ident(part.path())?.as_str() {
            "terminal" if terminals.is_empty() => {
                for v in terms(&part)? {
                    if !terminals.insert(name(&v)?) {
                        return Err(invalid(v, "duplicate terminal"));
                    }
                }
                if terminals.is_empty() {
                    return Err(invalid(part, "empty terminal set"));
                }
            }
            k => {
                let slot = match k {
                    "state" if state.is_none() => &mut state,
                    "initial" if initial.is_none() => &mut initial,
                    _ => return Err(invalid(part, "unknown or duplicate resource clause")),
                };
                let Expr::Path(v) = &part.require_name_value()?.value else {
                    return Err(invalid(part, "expected variant or field"));
                };
                *slot = Some(ident(&v.path)?);
            }
        }
    }
    let (Some(state), Some(initial)) = (state, initial) else {
        return Err(invalid(m, "missing state or initial"));
    };
    if terminals.is_empty() || terminals.contains(&initial) {
        return Err(invalid(m, "need distinct initial and terminal states"));
    }
    let field = s
        .fields
        .iter()
        .find(|f| f.ident.as_ref().is_some_and(|i| i == &state))
        .ok_or_else(|| invalid(m, "missing resource field"))?;
    if !matches!(field.vis, syn::Visibility::Inherited) {
        return Err(invalid(field, "RESOURCE_PUBLIC: state must be private"));
    }
    if !matches!(&field.ty, Type::Path(t) if t.qself.is_none() &&
        !t.path.segments.last().is_some_and(|s| scalar(&s.ident.to_string())||s.ident=="str"))
    {
        return Err(invalid(field, "expected named state type"));
    }
    for a in s.attrs.iter().filter(|a| a.path().is_ident("derive")) {
        for path in a.parse_args_with(Punctuated::<syn::Path, Token![,]>::parse_terminated)? {
            if path
                .segments
                .last()
                .is_some_and(|p| p.ident == "Copy" || p.ident == "Clone")
            {
                return Err(invalid(path, "RESOURCE_COPY: Copy and Clone forbidden"));
            }
        }
    }
    Ok(Resource {
        state,
        initial,
        terminals,
    })
}

fn param(item: &syn::ItemFn, term: &Meta, owned: bool) -> Result<String> {
    let key = name(term)?;
    for input in &item.sig.inputs {
        if let FnArg::Typed(arg) = input {
            if let Pat::Ident(p) = arg.pat.as_ref() {
                if p.ident == key && p.by_ref.is_none() && p.subpat.is_none() {
                    if owned && borrowed(&arg.ty) {
                        return Err(invalid(term, "must_consume takes an owned parameter"));
                    }
                    return Ok(key);
                }
            }
        }
    }
    Err(invalid(term, "unknown parameter"))
}
fn ensures(item: &syn::ItemFn, m: &Meta) -> Result<(String, String)> {
    let args = terms(m)?;
    if args.len() != 2 {
        return Err(invalid(m, "expected outcome and predicate"));
    }
    let outcome = name(&args[0])?;
    if !matches!(outcome.as_str(), "on_err" | "on_ok") {
        return Err(invalid(m, "unknown outcome"));
    }
    let pred = args[1].require_list()?;
    let key = ident(&pred.path)?;
    if !matches!(pred.delimiter, syn::MacroDelimiter::Paren(_)) {
        return Err(invalid(pred, "expected (...)"));
    }
    let target = match key.as_str() {
        "unchanged" => {
            let arg = pred.parse_args::<Meta>()?;
            param(item, &arg, false)?
        }
        "eq" => {
            let args = pred.parse_args_with(Punctuated::<Expr, Token![,]>::parse_terminated)?;
            if args.len() != 2
                || !matches!(&args[1],Expr::Lit(x) if matches!(x.lit,syn::Lit::Int(_)|syn::Lit::Bool(_)))
            {
                return Err(invalid(pred, "expected eq(parameter, scalar)"));
            }
            let Expr::Path(p) = &args[0] else {
                return Err(invalid(pred, "expected parameter"));
            };
            param(item, &Meta::Path(p.path.clone()), false)?
        }
        _ => return Err(invalid(pred, "unknown predicate")),
    };
    Ok((
        format!("{outcome}:{target}:{key}"),
        m.to_token_stream().to_string(),
    ))
}

pub fn parse(tokens: TokenStream, item: &Item) -> Result<Contract> {
    let list = Terms::parse_terminated.parse2(tokens)?;
    if list.is_empty() {
        return Err(invalid(item, "empty declaration"));
    }
    let mut c = Contract::default();
    if list.len() == 1 && list[0].path().is_ident("resource") {
        c.resource = Some(resource(&list[0], item)?);
        return Ok(c);
    }
    let Item::Fn(f) = item else {
        return Err(invalid(item, "expected free function or a single resource"));
    };
    let mut seen = BTreeSet::new();
    for m in list {
        let key = match ident(m.path())?.as_str() {
            "no_alloc" => {
                c.no_alloc = true;
                name(&m)?
            }
            "no_panic" => {
                c.no_panic = true;
                name(&m)?
            }
            "must_consume" => {
                let args = terms(&m)?;
                if args.len() != 1 {
                    return Err(invalid(m, "one owned parameter required"));
                }
                let key = param(f, &args[0], true)?;
                c.consume.push(key.clone());
                format!("consume:{key}")
            }
            "ensures" => {
                let (key, val) = ensures(f, &m)?;
                c.pending.push(val);
                key
            }
            _ => return Err(invalid(m, "unknown clause")),
        };
        if !seen.insert(key) {
            return Err(invalid(m, "duplicate or conflicting clause"));
        }
    }
    Ok(c)
}

pub fn is_contract(a: &syn::Attribute) -> bool {
    let p = a.path();
    p.leading_colon.is_none()
        && p.segments.len() == 2
        && p.segments[0].ident == "core_contracts"
        && p.segments[1].ident == "contract"
}
pub fn from_source(a: &syn::Attribute, item: &Item) -> Result<Contract> {
    let list = a.meta.require_list()?;
    if !matches!(list.delimiter, syn::MacroDelimiter::Paren(_)) {
        return Err(invalid(a, "expected contract(...)"));
    }
    parse(list.tokens.clone(), item)
}
/// Stable action descriptors are opt-in, independently of the v1 wire protocol.
pub fn is_entry(a: &syn::Attribute) -> bool {
    let p = a.path();
    p.leading_colon.is_none()
        && p.segments.len() == 2
        && p.segments[0].ident == "core_contracts"
        && p.segments[1].ident == "entry"
}
pub fn entry(tokens: TokenStream, f: &syn::ItemFn) -> Result<syn::Ident> {
    let id: syn::Ident = syn::parse2(tokens)?;
    if !matches!(f.vis, syn::Visibility::Public(_))
        || f.sig.unsafety.is_some()
        || f.sig.asyncness.is_some()
        || f.sig.abi.is_some()
        || !f.sig.generics.params.is_empty()
        || f.sig.variadic.is_some()
        || f.sig.generics.where_clause.is_some()
        || !id
            .to_string()
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || c == b'_')
    {
        return Err(invalid(
            &f.sig,
            "expected public monomorphic function and simple action",
        ));
    }
    Ok(id)
}
pub fn descriptor(tokens: TokenStream, f: &syn::ItemFn) -> Result<TokenStream> {
    let id = entry(tokens, f)?;
    let name = &f.sig.ident;
    let label = quote::format_ident!("__CORE_ENTRY_{}", id);
    let args = f
        .sig
        .inputs
        .iter()
        .map(|a| match a {
            FnArg::Typed(p) => Ok(&p.ty),
            _ => Err(invalid(a, "free functions only")),
        })
        .collect::<Result<Vec<_>>>()?;
    let output = &f.sig.output;
    Ok(quote::quote! {
      #[doc(hidden)]
      #[allow(non_upper_case_globals,clippy::type_complexity)]
      pub const #label:(&'static str,&'static str,fn(#(#args),*) #output)=(
        stringify!(#id),concat!(module_path!(),"::",stringify!(#name)),#name
      );
    })
}

/// Canonical wire IDs for observation clauses. Arguments are identifiers or
/// unsigned decimal constants, so joining them cannot introduce collisions.
pub fn observation_id(when: &str, op: &str, args: &[&str]) -> Option<String> {
    let name = |s: &str| {
        !s.is_empty()
            && s.len() <= 64
            && s.as_bytes()[0].is_ascii_alphabetic()
            && s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
    };
    let number = |s: &str| s.parse::<u64>().is_ok_and(|x| x.to_string() == s);
    if !matches!(when, "on_err" | "on_ok" | "always") {
        return None;
    }
    let valid = match (op, args) {
        ("unchanged" | "nondecreasing", [x]) => name(x),
        ("eq", [x, y]) => name(x) && (number(y) || matches!(*y, "true" | "false")),
        ("le" | "lt" | "same" | "before_event", [x, y]) => name(x) && name(y) && x != y,
        ("count" | "at_most", [x, y]) => name(x) && number(y),
        ("range", [x, lo, hi]) => {
            name(x) && number(lo) && number(hi) && lo.parse::<u64>().ok() <= hi.parse::<u64>().ok()
        }
        _ => false,
    };
    valid.then(|| format!("{when}:{op}:{}", args.join(":")))
}
