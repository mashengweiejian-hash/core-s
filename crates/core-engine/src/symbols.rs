//! Freshly resolve declarations and calls, even for cache hits.
use super::*;
use quote::ToTokens;
use syn::{
    visit::{self, Visit},
    Expr, FnArg, Pat, Stmt, Type,
};

pub(super) struct Node {
    pub input: String,
    pub interface: String,
    pub forward: Option<String>,
    pub summary: Value,
    pub calls: BTreeSet<String>,
    pub opaque: bool,
}
struct Bindings<'a> {
    index: &'a Index,
    module: &'a str,
    plain_scope: bool,
    owner: Option<&'a str>,
    signature: &'a syn::Signature,
    returned: Option<&'a syn::ExprCall>,
    names: Vec<String>,
    calls: BTreeSet<String>,
    opaque: bool,
}
impl Bindings<'_> {
    // Only close the edge for a resolved primitive operation. In particular,
    // a user-defined Ord::cmp can call other code. Still visit each argument.
    fn primitive_call(&self, path: &syn::ExprPath, c: &syn::ExprCall) -> bool {
        if path.qself.is_some() || !self.plain_scope {
            return false;
        }
        if self.index.rules == Rules::V10 && c.args.len() == 1 && path.attrs.is_empty() {
            if let Some((ty, _)) = walk::byte_ctor(&path.path) {
                let scope = &self.index.scopes[self.module];
                let unit = &self.index.units[self.module.split("::").next().unwrap()];
                // The exact scalar constructor has no further call edge. A
                // local definition, import or external crate can own this name.
                return !scope.locals.contains(&ty)
                    && !scope.aliases.contains_key(&ty)
                    && !scope.grouped.contains_key(&ty)
                    && !unit.deps.contains_key(&ty);
            }
        }
        let mut path = path.path.clone();
        let last = path.segments.last_mut().unwrap();
        let args = std::mem::replace(&mut last.arguments, syn::PathArguments::None);
        match self.index.resolve(self.module, &path).as_deref() {
            Ok("::core::mem::size_of") if c.args.is_empty() => {
                matches!(args,syn::PathArguments::AngleBracketed(a)
                    if a.args.len()==1 && matches!(a.args.first(),Some(syn::GenericArgument::Type(t)) if primitive(t)))
            }
            Ok("::core::cmp::min") if args.is_none() && c.args.len() == 2 => {
                c.args
                    .iter()
                    .any(|e| matches!(e,Expr::Lit(v) if matches!(v.lit,syn::Lit::Int(_))))
                    && (self
                        .signature
                        .inputs
                        .iter()
                        .all(|p| matches!(p,FnArg::Typed(t) if primitive(&t.ty)))
                        || self.returned.is_some_and(|tail| std::ptr::eq(tail, c))
                            && self.returns_length(c))
            }
            _ => false,
        }
    }

    // In a single tail expression there are no intervening local bindings.
    // A standard borrowed Vec's inherent len() fixes Ord to usize even when
    // the function has a non-scalar parameter. Visit the receiver as usual.
    fn returns_length(&self, c: &syn::ExprCall) -> bool {
        c.args.iter().any(|arg| {
            let Expr::MethodCall(m) = arg else {
                return false;
            };
            let Expr::Path(p) = m.receiver.as_ref() else {
                return false;
            };
            if m.method != "len" || !m.args.is_empty() || m.turbofish.is_some() || p.qself.is_some()
            {
                return false;
            }
            self.signature.inputs.iter().any(|arg| {
                let FnArg::Typed(t) = arg else { return false };
                let (Pat::Ident(id), Type::Reference(r)) = (&*t.pat, &*t.ty) else {
                    return false;
                };
                id.by_ref.is_none()
                    && id.subpat.is_none()
                    && p.path.is_ident(&id.ident)
                    && r.mutability.is_none()
                    && matches!(
                        self.index.field_kind(self.module, &r.elem),
                        Some(layout::Field::Vec(_))
                    )
            })
        })
    }

    // A qualified tuple variant constructs a value. Its arguments may
    // still call arbitrary functions and are always visited below. Only
    // discharge the syntactic edge for a closed, uniquely resolved enum.
    fn constructor(&self, p: &syn::ExprPath, arity: usize) -> bool {
        if !self.plain_scope || p.qself.is_some() || p.path.segments.len() < 2 {
            return false;
        }
        let Ok(key) = self.index.resolve(self.module, &p.path) else {
            return false;
        };
        let Some((ty, variant)) = self.index.variant(&key) else {
            return false;
        };
        self.index
            .local
            .layouts
            .get(ty)
            .and_then(|layout| layout.variants.get(variant))
            .is_some_and(|slots| !slots.is_empty() && slots.len() == arity && slots[0].0 == "0")
    }
}

impl<'ast> Visit<'ast> for Bindings<'_> {
    fn visit_path(&mut self, p: &'ast syn::Path) {
        self.names.push(
            self.index
                .resolve(self.module, p)
                .unwrap_or_else(|e| format!("?{e}")),
        );
        visit::visit_path(self, p);
    }
    fn visit_pat_ident(&mut self, p: &'ast syn::PatIdent) {
        // syn represents bare constants and imported unit variants as identifiers.
        {
            if let Ok(key) = self
                .index
                .resolve(self.module, &syn::Path::from(p.ident.clone()))
            {
                self.names.push(key);
            }
        }
        visit::visit_pat_ident(self, p);
    }
    fn visit_expr_method_call(&mut self, call: &'ast syn::ExprMethodCall) {
        if let Some(target) = self_edge(self.index, self.module, self.owner, call) {
            self.calls.insert(target);
        }
        visit::visit_expr_method_call(self, call);
    }
    fn visit_expr_call(&mut self, c: &'ast syn::ExprCall) {
        if let Expr::Path(p) = &*c.func {
            if self.index.rules == Rules::V10
                && p.path.segments.first().is_some_and(|s| s.ident == "Self")
            {
                let target = self
                    .owner
                    .filter(|_| {
                        self.plain_scope
                            && p.qself.is_none()
                            && p.path.leading_colon.is_none()
                            && p.path.segments.len() == 2
                            && p.path.segments.iter().all(|s| s.arguments.is_none())
                    })
                    .and_then(|owner| {
                        let key = format!("{owner}::{}", p.path.segments[1].ident);
                        (self.index.local.methods.get(&key).map(String::as_str) == Some(owner)
                            && self.index.functions.get(&key).is_some_and(|f| {
                                f.body.sig.generics.params.is_empty()
                                    && f.body.sig.inputs.len() == c.args.len()
                            }))
                        .then_some(key)
                    });
                if let Some(id) = target {
                    self.calls.insert(id);
                } else {
                    self.opaque = true;
                }
                visit::visit_expr_call(self, c);
                return;
            }
            let target = self.index.resolve(self.module, &p.path).ok();
            if let Some(id) = target.filter(|s| self.index.functions.contains_key(s)) {
                self.calls.insert(id);
            } else if !self.constructor(p, c.args.len())
                && !self.primitive_call(p, c)
                && self.index.guard_edge(self.module, &p.path).is_none()
                && !matches!(
                    p.path
                        .segments
                        .last()
                        .map(|s| s.ident.to_string())
                        .as_deref(),
                    Some("Some" | "Ok" | "Err" | "drop" | "new")
                )
            {
                self.opaque = true;
            }
        } else {
            self.opaque = true;
        }
        visit::visit_expr_call(self, c);
    }
}

fn primitive(ty: &Type) -> bool {
    matches!(ty,Type::Path(t) if t.qself.is_none()&&t.path.get_ident().is_some_and(|i|core_spec::scalar(&i.to_string())))
}
fn result(sig: &syn::Signature) -> bool {
    match &sig.output {
        syn::ReturnType::Default => true,
        syn::ReturnType::Type(_, t) => {
            primitive(t) || matches!(&**t,Type::Tuple(t) if t.elems.is_empty())
        }
    }
}
impl Index {
    fn inherent_owner<'a>(&'a self, id: &str, f: &Function) -> Option<&'a str> {
        if self.rules != Rules::V10 || !f.body.sig.generics.params.is_empty() {
            return None;
        }
        let owner = self.local.methods.get(id)?;
        (id.rsplit_once("::")?.0 == owner).then_some(owner)
    }

    // Replay by interface only for a previously proved, exact scalar relay.
    // Do not transport this shortcut into a larger caller observing its result.
    fn relay(&self, f: &Function) -> Option<String> {
        let c = f.contract.as_ref()?;
        let [Stmt::Expr(expr, semi)] = &f.body.block.stmts[..] else {
            return None;
        };
        let call = match expr {
            Expr::Return(r) => r.expr.as_deref()?,
            e if semi.is_none() => e,
            _ => return None,
        };
        let Expr::Call(call) = call else { return None };
        let Expr::Path(p) = &*call.func else {
            return None;
        };
        let id = self.resolve(&f.module, &p.path).ok()?;
        let g = self.functions.get(&id)?;
        let d = g.contract.as_ref()?;
        let a = &f.body.sig;
        let b = &g.body.sig;
        if !result(a)
            || !result(b)
            || !c.consume.is_empty()
            || !d.consume.is_empty()
            || c.no_alloc != d.no_alloc
            || c.no_panic != d.no_panic
            || !c.pending.is_empty()
            || !d.pending.is_empty()
            || a.inputs.len() != call.args.len()
            || a.inputs.len() != b.inputs.len()
        {
            return None;
        }
        for ((x, y), arg) in a.inputs.iter().zip(&b.inputs).zip(&call.args) {
            let (FnArg::Typed(x), FnArg::Typed(y), Expr::Path(v)) = (x, y, arg) else {
                return None;
            };
            let Pat::Ident(param) = &*x.pat else {
                return None;
            };
            if !primitive(&x.ty)
                || !primitive(&y.ty)
                || !v.path.is_ident(&param.ident)
                || x.ty.to_token_stream().to_string() != y.ty.to_token_stream().to_string()
            {
                return None;
            }
        }
        Some(id)
    }
    pub(super) fn nodes(&self) -> BTreeMap<String, Node> {
        let layouts: Vec<_> = self
            .layout
            .iter()
            .map(|(m, t)| (m, t, &self.scopes[m].aliases))
            .collect();
        let types = digest(
            json!([
                layouts,
                self.local.no_std,
                self.local.blocked,
                self.peripheral
            ])
            .to_string(),
        );
        // A dot call has no trait path in its AST. Even an otherwise empty
        // module can change its target by replacing a single import.
        let types = {
            let scopes: Vec<_> = self
                .scopes
                .iter()
                .map(|(m, s)| (m, &s.locals, &s.aliases))
                .collect();
            let packages: Vec<_> = self
                .units
                .iter()
                .map(|(k, u)| (k, &u.deps, &u.features))
                .collect();
            // Reject earlier semantic models even when no source bytes changed.
            // layouts above preserve field order, enum payloads and complete
            // impls (including newly introduced or removed destructors).
            let drops: Vec<_> = self.drops.keys().collect();
            digest(
                json!([
                    "iterators-v2+environment-v1+panic-format-v1+float-v1+bits-v1+copy-pattern-v1+aliases-v2+residual-v2+resource-panic-v2+record-projection-v2",
                    types,
                    scopes,
                    packages,
                    drops
                ])
                .to_string(),
            )
        };
        let types =
            digest(json!([types, self.target, self.alloc, "fixed-layout-v1+guard-v1"]).to_string());
        let mut nodes = BTreeMap::new();
        let defs = self.functions.iter().map(|(id, f)| (id.clone(), f)).chain(
            self.drops
                .iter()
                .map(|(id, f)| (format!("{id}::<Drop>"), f)),
        );
        for (id, f) in defs {
            let mut bind = Bindings {
                index: self,
                module: &f.module,
                signature: &f.body.sig,
                owner: self.inherent_owner(&id, f),
                returned: match f.body.block.stmts.as_slice() {
                    [Stmt::Expr(Expr::Call(c), None)] => Some(c),
                    _ => None,
                },
                plain_scope: f.body.sig.generics.params.is_empty()
                    && inventory::plain_block(&f.body.block),
                names: Vec::new(),
                calls: BTreeSet::new(),
                opaque: false,
            };
            bind.visit_item_fn(&f.body);
            // Direct engine callers can supply a prior ledger without the CLI snapshot.
            let input = digest(
                json!([
                    self.rules.name(),
                    id,
                    types,
                    f.file,
                    f.body.to_token_stream().to_string(),
                    bind.names
                ])
                .to_string(),
            );
            let contract = f.contract.as_ref().map(|c| {
                json!({"no_alloc":c.no_alloc,"no_panic":c.no_panic,
                "must_consume":c.consume,"pending_l2":c.pending})
            });
            let sig = &f.body.sig;
            let signature = sig.to_token_stream().to_string();
            let mut visibility = f.body.vis.to_token_stream().to_string();
            // A pub item in a private module is not public at this path.
            if visibility == "pub"
                && self.private_modules.iter().any(|m| {
                    id.strip_prefix(m)
                        .is_some_and(|suffix| suffix.starts_with("::"))
                })
            {
                visibility = "restricted".into();
            }
            let action = self.actions.get(&id);
            let interface =
                digest(json!([id, types, signature, visibility, contract, action]).to_string());
            let mut summary = json!({"id":id,"signature":signature,"visibility":visibility,
                "span":location(&f.file,sig.ident.span()),"declared":contract,"interface":interface});
            if let Some(action) = action {
                summary["entry"] = json!({"version":1,"action":action});
            }
            nodes.insert(
                id,
                Node {
                    input,
                    interface,
                    forward: self.relay(f),
                    summary,
                    calls: bind.calls,
                    opaque: bind.opaque,
                },
            );
        }
        nodes
    }
}

// Only the Git comparison includes the unmarked inventory, disabled
// declarations and resource terminal sets. Never serialize this into a proof.
impl Index {
    pub(super) fn diff_inventory(&self, db: &mut Value) {
        db["inactive"] = json!(self.inactive);
        let Some(rows) = db["symbols"].as_object_mut() else {
            return;
        };
        for (id, row) in rows {
            row["public"] = json!(
                row["visibility"] == "pub"
                    && !self
                        .private_modules
                        .iter()
                        .any(|m| id.strip_prefix(m).is_some_and(|s| s.starts_with("::")))
            );
            let Some(f) = self.functions.get(id) else {
                continue;
            };
            let mut visitor = Opaque {
                unresolved: false,
                index: self,
                module: &f.module,
                owner: self.inherent_owner(id, f),
            };
            visitor.visit_block(&f.body.block);
            if visitor.unresolved && row["contexts"].as_array().is_none_or(Vec::is_empty) {
                row["opaque"] = json!(true);
            }
            let Some(c) = &f.contract else { continue };
            let mut obligations = BTreeMap::new();
            for arg in &f.body.sig.inputs {
                let FnArg::Typed(arg) = arg else { continue };
                let Pat::Ident(name) = arg.pat.as_ref() else {
                    continue;
                };
                let key = name.ident.to_string();
                if !c.consume.contains(&key) {
                    continue;
                }
                let Type::Path(t) = arg.ty.as_ref() else {
                    continue;
                };
                let Ok(ty) = self.resolve(&f.module, &t.path) else {
                    continue;
                };
                if let Some(resource) = self.resources.get(&ty) {
                    let spec = &resource.spec;
                    obligations.insert(key,json!({"type":ty,"state":spec.state,"initial":spec.initial,"terminals":spec.terminals}));
                }
            }
            row["declared"]["resources"] = json!(obligations);
        }
    }
}

// Direct paths are indexed syntactically. For a skipped function no execution
// trace can disambiguate method receivers or calls hidden in a macro.
fn self_edge(
    index: &Index,
    module: &str,
    owner: Option<&str>,
    call: &syn::ExprMethodCall,
) -> Option<String> {
    let owner = owner?;
    if call.turbofish.is_some()
        || !matches!(call.receiver.as_ref(), Expr::Path(p) if p.qself.is_none() && p.path.is_ident("self"))
    {
        return None;
    }
    let id = index
        .method_target(module, owner, &call.method.to_string())
        .ok()?;
    let sig = &index.functions.get(&id)?.body.sig;
    (index.local.methods.get(&id).map(String::as_str) == Some(owner)
        && sig.generics.params.is_empty()
        && sig.inputs.len() == call.args.len() + 1)
        .then_some(id)
}

struct Opaque<'a> {
    unresolved: bool,
    index: &'a Index,
    module: &'a str,
    owner: Option<&'a str>,
}
impl<'a> Visit<'a> for Opaque<'_> {
    fn visit_expr_method_call(&mut self, call: &'a syn::ExprMethodCall) {
        if self_edge(self.index, self.module, self.owner, call).is_none() {
            self.unresolved = true;
        }
        visit::visit_expr_method_call(self, call);
    }
    fn visit_macro(&mut self, _: &'a syn::Macro) {
        self.unresolved = true;
    }
}

#[cfg(test)]
mod tests;
