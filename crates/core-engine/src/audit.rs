//! Declaration-only forms. These checks never infer effects for an opaque item.
use syn::{parse::Parser, punctuated::Punctuated, visit::Visit, Attribute, Expr, Lit, Meta, Token};

fn name(m: &Meta) -> String {
    m.path()
        .get_ident()
        .map(ToString::to_string)
        .unwrap_or_default()
}
fn list(m: &Meta, check: impl Fn(&Meta) -> bool) -> bool {
    let Meta::List(l) = m else { return false };
    matches!(l.delimiter, syn::MacroDelimiter::Paren(_))
        && Punctuated::<Meta, Token![,]>::parse_terminated
            .parse2(l.tokens.clone())
            .is_ok_and(|v| !v.is_empty() && v.iter().all(check))
}
fn string(m: &Meta) -> bool {
    matches!(m, Meta::NameValue(x) if matches!(&x.value, Expr::Lit(e) if e.attrs.is_empty() && matches!(e.lit,Lit::Str(_))))
}

pub(super) fn metadata(a: &Attribute) -> bool {
    match name(&a.meta).as_str() {
        "doc" => {
            string(&a.meta)
                || list(&a.meta, |m| match name(m).as_str() {
                    "hidden" | "html_no_source" => matches!(m, Meta::Path(_)),
                    "html_root_url"
                    | "html_logo_url"
                    | "html_favicon_url"
                    | "html_playground_url"
                    | "issue_tracker_base_url"
                    | "alias" => string(m),
                    _ => false,
                })
        }
        "allow" | "warn" | "deny" | "forbid" => list(&a.meta, |m| {
            matches!(m, Meta::Path(p) if p.leading_colon.is_none() && p.segments.iter().all(|s| s.arguments.is_empty()))
                || (m.path().is_ident("reason") && string(m))
        }),
        _ => false,
    }
}

pub(super) fn passive(a: &Attribute) -> bool {
    metadata(a)
        || match name(&a.meta).as_str() {
            "inline" => {
                matches!(a.meta, Meta::Path(_))
                    || list(&a.meta, |m| {
                        matches!(m, Meta::Path(_)) && matches!(name(m).as_str(), "always" | "never")
                    })
            }
            "must_use" => matches!(a.meta, Meta::Path(_)) || string(&a.meta),
            "deprecated" => {
                matches!(a.meta, Meta::Path(_))
                    || string(&a.meta)
                    || list(&a.meta, |m| {
                        matches!(name(m).as_str(), "since" | "note") && string(m)
                    })
            }
            _ => false,
        }
}

pub(super) fn data_attr(a: &Attribute) -> bool {
    match name(&a.meta).as_str() {
        "derive" => list(&a.meta, |m| {
            matches!(m, Meta::Path(_))
                && matches!(
                    name(m).as_str(),
                    "Clone"
                        | "Copy"
                        | "Debug"
                        | "PartialEq"
                        | "Eq"
                        | "Default"
                        | "Hash"
                        | "PartialOrd"
                        | "Ord"
                )
        }),
        "repr" => list(&a.meta, |m| {
            matches!(m, Meta::Path(_))
                && matches!(
                    name(m).as_str(),
                    "u8" | "i8" | "u16" | "i16" | "u32" | "i32" | "u64" | "i64" | "usize" | "isize"
                )
        }),
        "non_exhaustive" => matches!(a.meta, Meta::Path(_)),
        _ => false,
    }
}

fn constant_cfg(a: &Attribute) -> bool {
    matches!(a.style, syn::AttrStyle::Outer)
        && matches!(&a.meta, Meta::List(m) if m.path.is_ident("cfg")
            && matches!(m.delimiter, syn::MacroDelimiter::Paren(_)))
        && matches!(a.parse_args::<Meta>(), Ok(Meta::List(m))
            if (m.path.is_ident("any") || m.path.is_ident("all"))
                && matches!(m.delimiter, syn::MacroDelimiter::Paren(_))
                && m.tokens.is_empty())
}

// No user expansion, nested contract, cfg_attr, custom derive or unknown
// signature/field attribute may disappear inside a skipped declaration.
#[derive(Default)]
pub(super) struct Inspect {
    pub unsafe_inventory: bool,
    pub inline_asm: bool,
    allow_literal_asm: bool,
    pub nested: usize,
    function_body: bool,
    local_import: bool,
}
impl<'ast> Visit<'ast> for Inspect {
    fn visit_attribute(&mut self, a: &'ast Attribute) {
        self.unsafe_inventory |= !passive(a);
    }
    fn visit_expr_block(&mut self, expr: &'ast syn::ExprBlock) {
        // Constant cfg on an item-free expression changes no declarations.
        // BodyGuard still sees the attribute and refuses this function.
        if self.function_body
            && expr.label.is_none()
            && matches!(&expr.attrs[..], [a] if constant_cfg(a))
            && crate::inventory::plain_block(&expr.block)
        {
            self.visit_block(&expr.block);
        } else {
            syn::visit::visit_expr_block(self, expr);
        }
    }
    fn visit_block(&mut self, block: &'ast syn::Block) {
        // A use can introduce a macro alias even before its textual position.
        let outer = self.local_import;
        self.local_import |= block
            .stmts
            .iter()
            .any(|stmt| matches!(stmt, syn::Stmt::Item(syn::Item::Use(_))));
        syn::visit::visit_block(self, block);
        self.local_import = outer;
    }
    fn visit_impl_item_fn(&mut self, method: &'ast syn::ImplItemFn) {
        let outer = self.function_body;
        for attr in &method.attrs {
            self.visit_attribute(attr);
        }
        self.visit_signature(&method.sig);
        self.function_body = true;
        self.visit_block(&method.block);
        self.function_body = outer;
    }
    fn visit_item(&mut self, item: &'ast syn::Item) {
        use syn::Item;
        // BodyGuard rejects the entire function (including calls into it)
        // before interpreting statements. Never follow these bindings here.
        let local = match item {
            Item::Fn(_) => {
                self.nested += 1;
                true
            }
            Item::Use(i) => self.function_body && i.attrs.is_empty(),
            Item::Const(i) => self.function_body && i.attrs.is_empty(),
            Item::Type(i) => self.function_body && i.attrs.is_empty(),
            Item::Struct(i) => self.function_body && i.attrs.is_empty(),
            Item::Enum(i) => self.function_body && i.attrs.is_empty(),
            _ => false,
        };
        if local {
            // Recurse into fields and initializers: a nested impl, attribute
            // or opaque expansion may still affect declarations outside.
            syn::visit::visit_item(self, item);
        } else {
            self.unsafe_inventory = true;
        }
    }
    fn visit_macro(&mut self, m: &'ast syn::Macro) {
        if self.local_import {
            self.unsafe_inventory = true;
            return;
        }
        // A qualified builtin with literal templates cannot introduce Rust
        // declarations. Keep the caller opaque, without hiding sibling roots.
        let path = &m.path.segments;
        if self.allow_literal_asm
            && self.function_body
            && path.len() == 3
            && (path[0].ident == "core" || path[0].ident == "std")
            && path[1].ident == "arch"
            && path[2].ident == "asm"
            && m.parse_body_with(Punctuated::<syn::LitStr, Token![,]>::parse_terminated)
                .is_ok_and(|args| !args.is_empty())
        {
            self.inline_asm = true;
            return;
        }
        // Only expression macros whose arguments cannot declare new module items.
        let Some(id) = m.path.get_ident() else {
            self.unsafe_inventory = true;
            return;
        };
        match id.to_string().as_str() {
            "include_str" => self.unsafe_inventory |= m.parse_body::<syn::LitStr>().is_err(),
            "vec" => {
                let tokens = &m.tokens;
                // The same delimiters cover both the list and repetition grammars.
                match syn::parse2::<Expr>(quote::quote!([#tokens])) {
                    Ok(array @ (Expr::Array(_) | Expr::Repeat(_))) => self.visit_expr(&array),
                    _ => self.unsafe_inventory = true,
                }
            }
            "matches" | "cfg" => self.unsafe_inventory |= opaque_tokens(m.tokens.clone()),
            "format" | "println" | "eprintln" | "write" | "writeln" | "panic" | "assert"
            | "assert_eq" | "unreachable" => {
                // Parse nested formatting arguments instead of scanning their printed text.
                match m.parse_body_with(Punctuated::<Expr, Token![,]>::parse_terminated) {
                    Ok(args) => {
                        for arg in args {
                            self.visit_expr(&arg)
                        }
                    }
                    Err(_) => self.unsafe_inventory = true,
                }
            }
            _ => self.unsafe_inventory = true,
        }
    }
}
fn opaque_tokens(tokens: proc_macro2::TokenStream) -> bool {
    use proc_macro2::TokenTree::*;
    tokens.into_iter().any(|t| match t {
        Punct(p) => matches!(p.as_char(), '#' | '!'),
        Ident(i) => i == "fn",
        Group(g) => opaque_tokens(g.stream()),
        Literal(_) => false,
    })
}

pub(super) fn inspect(item: &syn::Item, rules: crate::Rules) -> Inspect {
    let static_binding = rules.supports_v6();
    let mut v = Inspect {
        allow_literal_asm: rules == crate::Rules::V08 && matches!(item, syn::Item::Fn(_)),
        ..Inspect::default()
    };
    match item {
        syn::Item::Fn(f) => {
            v.visit_signature(&f.sig);
            v.function_body = true;
            v.visit_block(&f.block);
        }
        syn::Item::Trait(t) if static_binding => {
            v.visit_generics(&t.generics);
            for b in &t.supertraits {
                v.visit_type_param_bound(b);
            }
            for m in &t.items {
                if !matches!(
                    m,
                    syn::TraitItem::Fn(_) | syn::TraitItem::Type(_) | syn::TraitItem::Const(_)
                ) {
                    v.unsafe_inventory = true;
                }
                v.visit_trait_item(m);
            }
        }
        syn::Item::Impl(i) => {
            v.visit_generics(&i.generics);
            v.visit_type(&i.self_ty);
            if let Some((_, p, _)) = &i.trait_ {
                v.visit_path(p)
            }
            for member in &i.items {
                if !(matches!(member, syn::ImplItem::Fn(_) | syn::ImplItem::Const(_))
                    || static_binding && matches!(member, syn::ImplItem::Type(_)))
                {
                    v.unsafe_inventory = true;
                }
                v.visit_impl_item(member);
            }
        }
        syn::Item::Type(t) => {
            v.visit_generics(&t.generics);
            v.visit_type(&t.ty);
        }
        syn::Item::Const(c) => {
            v.visit_type(&c.ty);
            v.visit_expr(&c.expr);
        }
        syn::Item::Struct(s) => {
            v.visit_generics(&s.generics);
            v.visit_fields(&s.fields);
        }
        syn::Item::Enum(e) => {
            v.visit_generics(&e.generics);
            for variant in &e.variants {
                v.visit_variant(variant);
            }
        }
        _ => {}
    }
    v
}
