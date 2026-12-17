//! Validate only. Never generate, edit, or wrap a business operation.
use proc_macro::TokenStream;

#[proc_macro_attribute]
pub fn contract(args: TokenStream, item: TokenStream) -> TokenStream {
    let result = syn::parse::<syn::Item>(item.clone()).and_then(|parsed| {
        let attrs = match &parsed {
            syn::Item::Fn(f) => &f.attrs,
            syn::Item::Struct(s) => &s.attrs,
            _ => {
                return Err(syn::Error::new_spanned(
                    parsed,
                    "expected function or resource",
                ))
            }
        };
        if let Some(attr) = attrs.iter().find(|a| core_spec::is_contract(a)) {
            return Err(syn::Error::new_spanned(
                attr,
                "duplicate contract attribute",
            ));
        }
        core_spec::parse(args.into(), &parsed)
    });
    match result {
        Ok(_) => item,
        Err(error) => error.to_compile_error().into(),
    }
}
/// Generate a stable tuple (action, canonical source path, typed callable).
#[proc_macro_attribute]
pub fn entry(args: TokenStream, item: TokenStream) -> TokenStream {
    let result = syn::parse::<syn::ItemFn>(item.clone())
        .and_then(|f| core_spec::descriptor(args.into(), &f));
    match result {
        Ok(extra) => {
            let mut out = item;
            out.extend(TokenStream::from(extra));
            out
        }
        Err(e) => e.to_compile_error().into(),
    }
}
