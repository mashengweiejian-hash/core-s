use core_spec::parse;
use quote::quote;
use syn::parse_quote;

#[test]
fn preserves_parameter_identity_and_outcomes() {
    let f = parse_quote!(
        pub fn consume(mut receipt: Receipt, bytes: &mut [u8]) -> Result<(), u8> {}
    );
    let c = parse(
        quote!(
            no_alloc,
            no_panic,
            must_consume(receipt),
            ensures(on_err, unchanged(bytes)),
            ensures(on_ok, eq(receipt, 7))
        ),
        &f,
    )
    .unwrap();
    assert!(c.no_alloc && c.no_panic);
    assert_eq!(c.consume, ["receipt"]);
    assert_eq!(c.pending.len(), 2);
}

#[test]
fn unknown_duplicate_and_conflicting_terms_are_errors() {
    let f = parse_quote!(
        fn run(p: Permit, s: &mut Slot) {}
    );
    for tokens in [
        quote!(),
        quote!(must_consume(s)),
        quote!(must_consume(p, p)),
        quote!(must_consume(k)),
        quote!(no_alloc, no_alloc),
        quote!(alloc),
        quote!(no_alloc(args)),
        quote!(ensures(on_err, eq(p, 1)), ensures(on_err, eq(p, 2))),
        quote!(ensures(on_err, eq(p, run()))),
        quote!(ensures(on_any, unchanged(s))),
        quote!(ensures(on_ok, unchanged(v))),
        quote!(ensures(on_err, unknown(p))),
    ] {
        assert!(parse(tokens.clone(), &f).is_err(), "accepted {tokens}");
    }
}

#[test]
fn named_resource_is_not_bound_to_a_business_domain() {
    let item = parse_quote!(
        struct Token {
            tag: Stage,
        }
    );
    let c = parse(
        quote!(resource(
            initial = Open,
            terminal(Closed, Stale),
            state = tag
        )),
        &item,
    )
    .unwrap();
    let r = c.resource.unwrap();
    assert_eq!(r.state, "tag");
    assert_eq!(r.initial, "Open");
    assert_eq!(r.terminals.len(), 2);
    assert!(r.terminals.contains("Closed"));
}

#[test]
fn resource_requires_disjoint_nonempty_states() {
    let item = parse_quote!(
        struct Token {
            tag: Stage,
        }
    );
    for invalid in [
        quote!(resource(state = tag, initial = A, terminal(A, B))),
        quote!(resource(state = tag, initial = A, terminal(B, B))),
        quote!(resource(state = tag, initial = A, terminal())),
        quote!(resource(state = other, initial = A, terminal(B))),
        quote!(resource(state = tag, initial = A, terminal(B)), no_alloc),
        quote!(resource(state = tag, terminal(B))),
        quote!(resource(state = tag, initial = A, terminal(B), terminal(C))),
    ] {
        assert!(parse(invalid.clone(), &item).is_err(), "accepted {invalid}");
    }
}
#[test]
fn private_noncopy_state_only() {
    let spec = quote!(resource(state = tag, initial = A, terminal(B)));
    for item in [
        parse_quote!(
            struct T {
                pub tag: S,
            }
        ),
        parse_quote!(
            struct T {
                pub(crate) tag: S,
            }
        ),
        parse_quote!(
            struct T {
                pub(super) tag: S,
            }
        ),
        parse_quote!(
            struct T {
                pub(in crate::a) tag: S,
            }
        ),
        parse_quote!(
            #[derive(Clone)]
            struct T {
                tag: S,
            }
        ),
        parse_quote!(
            #[derive(::std::marker::Copy)]
            struct T {
                tag: S,
            }
        ),
    ] {
        assert!(parse(spec.clone(), &item).is_err());
    }
}

#[test]
fn parentheses_do_not_hide_borrows_and_scalars_are_not_states() {
    let f = parse_quote!(
        fn finish(p: (&mut Token)) {}
    );
    assert!(parse(quote!(must_consume(p)), &f).is_err());
    let r = parse_quote!(
        struct Token {
            stage: bool,
        }
    );
    assert!(parse(
        quote!(resource(state = stage, initial = A, terminal(B))),
        &r
    )
    .is_err());
}
