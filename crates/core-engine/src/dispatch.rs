//! Closed, nominal dispatch. Never search by a method's last segment alone.
use super::*;
use syn::{FnArg, ImplItem, ItemImpl, ItemTrait, ReturnType, Signature, TraitItem, Type};

#[derive(Default)]
pub(super) struct Dispatch {
    pub traits: BTreeMap<String, ItemTrait>,
    // An opaque implementation participates in lookup even though it
    // cannot supply a body. Otherwise adding it could select an old proof.
    methods: BTreeMap<String, BTreeMap<String, BTreeMap<String, Resolution>>>,
    opaque: BTreeSet<String>,
}

type Resolution = Result<String, &'static str>;
fn scalar(t: &Type) -> Option<String> {
    match t {
        Type::Path(t) if t.qself.is_none() => {
            let name = t.path.get_ident()?.to_string();
            core_spec::scalar(&name).then_some(name)
        }
        Type::Tuple(t) if t.elems.is_empty() => Some("()".into()),
        _ => None,
    }
}

// Compare receiver kind and primitive slots, ignoring argument names.
// The call executor verifies the concrete receiver before interpreting it.
pub(super) fn signature(s: &Signature) -> Option<Vec<String>> {
    if s.unsafety.is_some()
        || s.asyncness.is_some()
        || s.abi.is_some()
        || s.variadic.is_some()
        || s.constness.is_some()
        || !s.generics.params.is_empty()
        || s.generics.where_clause.is_some()
    {
        return None;
    }
    let mut slots = vec![];
    for arg in &s.inputs {
        slots.push(match arg {
            FnArg::Receiver(r)
                if r.colon_token.is_none() && r.reference.is_some() && r.attrs.is_empty() =>
            {
                if r.mutability.is_some() { "&mut" } else { "&" }.into()
            }
            FnArg::Typed(t) if t.attrs.is_empty() => scalar(&t.ty)?,
            _ => return None,
        });
    }
    slots.push(match &s.output {
        ReturnType::Default => "()".to_owned(),
        ReturnType::Type(_, t) => scalar(t)?,
    });
    Some(slots)
}

impl Index {
    pub(super) fn register_impl(
        &mut self,
        ty: &str,
        module: &str,
        file: &str,
        i: &ItemImpl,
    ) -> bool {
        let Some((None, path, _)) = &i.trait_ else {
            return false;
        };
        let id = self.trait_spelling(module, path);
        let Some((tr, t)) = id
            .as_ref()
            .and_then(|k| self.dispatch.traits.get_key_value(k))
        else {
            // A foreign trait can supply defaults absent from the impl.
            self.dispatch.opaque.insert(ty.into());
            return false;
        };
        let plain = path.segments.iter().all(|s| s.arguments.is_none())
            && t.generics.params.is_empty()
            && t.generics.where_clause.is_none()
            && t.supertraits.is_empty()
            && t.unsafety.is_none()
            && t.auto_token.is_none()
            && t.items.iter().all(|m| matches!(m, TraitItem::Fn(_)))
            && i.generics.params.is_empty()
            && i.generics.where_clause.is_none()
            && i.items.iter().all(|m| matches!(m, ImplItem::Fn(_)))
            && ty.split("::").next() == tr.split("::").next()
            && module.split("::").next() == tr.split("::").next();
        let mut targets = BTreeMap::new();
        for entry in &t.items {
            let TraitItem::Fn(m) = entry else { continue };
            let name = m.sig.ident.to_string();
            let result = (|| {
                if !plain {
                    return Err("TRAIT_SIGNATURE");
                }
                let mut bodies = i.items.iter().filter_map(|item| match item {
                    ImplItem::Fn(body) if body.sig.ident == m.sig.ident => Some(body),
                    _ => None,
                });
                let body = bodies.next().ok_or(if m.default.is_some() {
                    "TRAIT_DEFAULT"
                } else {
                    "TRAIT_MISSING"
                })?;
                if bodies.next().is_some()
                    || body.defaultness.is_some()
                    || signature(&m.sig).ok_or("TRAIT_SIGNATURE")?
                        != signature(&body.sig).ok_or("TRAIT_SIGNATURE")?
                {
                    return Err("TRAIT_SIGNATURE");
                }
                let key = format!("<{ty} as {tr}>::{name}");
                let f = Function {
                    module: module.into(),
                    file: file.into(),
                    contract: None,
                    body: syn::ItemFn {
                        attrs: body.attrs.clone(),
                        vis: body.vis.clone(),
                        sig: body.sig.clone(),
                        block: Box::new(body.block.clone()),
                    },
                };
                self.local.methods.insert(key.clone(), ty.to_owned());
                self.functions.insert(key.clone(), f);
                Ok(key)
            })();
            if targets.insert(name.clone(), result).is_some() {
                targets.insert(name, Err("AMBIGUOUS_METHOD"));
            }
        }
        let all = self.dispatch.methods.entry(ty.into()).or_default();
        if let Some(previous) = all.get_mut(tr) {
            for v in previous.values_mut() {
                *v = Err("AMBIGUOUS_METHOD");
            }
            return false;
        }
        let full = plain && targets.values().all(Result::is_ok);
        all.insert(tr.clone(), targets);
        full
    }

    pub(super) fn has_impl(&self, ty: &str, tr: &str) -> bool {
        self.dispatch
            .methods
            .get(ty)
            .is_some_and(|k| k.contains_key(tr))
    }
    pub(super) fn qualified_target(&self, ty: &str, tr: &str, name: &str) -> Resolution {
        self.dispatch
            .methods
            .get(ty)
            .and_then(|k| k.get(tr))
            .and_then(|m| m.get(name))
            .cloned()
            .unwrap_or(Err("TRAIT_BINDING"))
    }

    pub(super) fn method_target(&self, module: &str, ty: &str, name: &str) -> Resolution {
        if self.dispatch.opaque.contains(ty) {
            return Err("AMBIGUOUS_METHOD");
        }
        let id = format!("{ty}::{name}");
        let inherent = self
            .functions
            .get(&id)
            .filter(|f| f.body.sig.receiver().is_some());
        let mut choices = vec![];
        for (tr, methods) in self.dispatch.methods.get(ty).into_iter().flatten() {
            if self.trait_in_scope(module, tr) {
                if let Some(choice) = methods.get(name) {
                    let target = choice.clone()?;
                    if self.functions[&target].body.sig.receiver().is_some() {
                        choices.push(target);
                    }
                }
            }
        }
        if let Some(f) = inherent {
            // A different autoref kind can take precedence over an
            // inherent method. Refuse rather than guessing a borrow.
            let recv = f.body.sig.receiver().unwrap();
            if choices.iter().any(|k| {
                let other = self.functions[k].body.sig.receiver().unwrap();
                recv.reference.is_none() || recv.mutability.is_some() != other.mutability.is_some()
            }) {
                return Err("AMBIGUOUS_METHOD");
            }
            if f.module != module && !matches!(f.body.vis, syn::Visibility::Public(_)) {
                return Err("METHOD_BINDING");
            }
            return Ok(id);
        }
        match choices.as_slice() {
            [one] => Ok(one.clone()),
            [] => Err("UNMODELED_METHOD"),
            _ => Err("AMBIGUOUS_METHOD"),
        }
    }
}
