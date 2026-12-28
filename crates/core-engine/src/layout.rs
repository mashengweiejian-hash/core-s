//! v0.6 nominal layouts. Only closed declarations may contribute drop glue.
//! Field vectors preserve declaration order, independently of literal order.
use super::*;
use syn::{Fields, GenericArgument, ItemImpl, PathArguments, Type};

pub(super) enum Declaration {
    Struct(syn::ItemStruct),
    Enum(syn::ItemEnum),
}

impl Declaration {
    fn refusal(&self) -> &'static str {
        // A spelling may give a conservative refusal reason, never a proof.
        if let Self::Struct(s) = self {
            for field in &s.fields {
                let Type::Path(t) = &field.ty else { continue };
                if t.path.segments.last().is_some_and(|seg| {
                    matches!(
                        seg.ident.to_string().as_str(),
                        "Vec" | "Box" | "String" | "PathBuf" | "OsString" | "HashMap"
                    )
                }) {
                    return "UNPROVEN_HEAP_DROP";
                }
            }
        }
        "UNMODELED_TYPE_OR_DROP"
    }
}

#[derive(Clone, Debug, PartialEq)]
pub(super) enum Field {
    Scalar(String),
    Fixed(String, usize),
    Static,
    Unit,
    Local(String),
    Vec(Box<Field>),
    String,
    Boxed(Box<Field>),
    // Storage can be released, without inferring allocation or panic.
    Storage,
    // A standard sum whose alternatives have trivial destruction.
    Sum,
}
pub(super) fn array_len(expr: &syn::Expr) -> Option<usize> {
    let syn::Expr::Lit(lit) = expr else {
        return None;
    };
    let syn::Lit::Int(n) = &lit.lit else {
        return None;
    };
    n.base10_parse().ok()
}

// Only direct primitive arrays. Never infer a width from an alias or an
// overloaded index operation. A borrowed fixed place needs no allocation.
pub(super) fn fixed_array(ty: &Type) -> Option<(String, usize)> {
    let Type::Array(a) = ty else { return None };
    let Type::Path(p) = &*a.elem else { return None };
    let ty = p.path.get_ident()?.to_string();
    if p.qself.is_some()
        || !matches!(
            ty.as_str(),
            "u8" | "u16" | "u32" | "u64" | "usize" | "i8" | "i16" | "i32" | "i64" | "isize"
        )
    {
        return None;
    }
    Some((ty, array_len(&a.len)?))
}

type Slots = Vec<(String, Field)>;

#[derive(Clone, Debug, Default)]
pub(super) struct Layout {
    pub fields: Slots,
    pub variants: BTreeMap<String, Slots>,
    pub release: bool,
    pub custom: bool,
    pub managed: bool,
    pub copy: bool,
    // Never infer a byte layout from an unknown size.
    pub zst: Option<bool>,
}

fn derives_copy(attrs: &[syn::Attribute]) -> bool {
    attrs.iter().any(|a| {
        a.path().is_ident("derive")
            && a.parse_args_with(
                syn::punctuated::Punctuated::<syn::Path, syn::Token![,]>::parse_terminated,
            )
            .is_ok_and(|paths| paths.iter().any(|p| p.is_ident("Copy")))
    })
}

pub(super) fn drop_function(module: &str, file: &str, i: &ItemImpl) -> Option<Function> {
    let (None, path, _) = i.trait_.as_ref()? else {
        return None;
    };
    let Type::Path(t) = &*i.self_ty else {
        return None;
    };
    let [syn::ImplItem::Fn(method)] = &i.items[..] else {
        return None;
    };
    if t.qself.is_some()
        || t.path
            .segments
            .iter()
            .chain(&path.segments)
            .any(|p| !p.arguments.is_none())
        || i.unsafety.is_some()
        || i.defaultness.is_some()
        || !i.generics.params.is_empty()
        || i.generics.where_clause.is_some()
        || method.defaultness.is_some()
        || method.sig.ident != "drop"
        || dispatch::signature(&method.sig)? != ["&mut", "()"]
        || !method.attrs.iter().all(audit::passive)
    {
        return None;
    }
    Some(Function {
        module: module.into(),
        file: file.into(),
        contract: None,
        body: syn::ItemFn {
            attrs: method.attrs.clone(),
            vis: method.vis.clone(),
            sig: method.sig.clone(),
            block: Box::new(method.block.clone()),
        },
    })
}

impl Index {
    // A nominal alias cannot hide an impl on its original receiver. Only
    // follow closed paths and rebind every hop in the alias declaration scope.
    pub(super) fn impl_target(&self, module: &str, receiver: &syn::Path) -> Option<String> {
        let mut id = self.resolve(module, receiver).ok()?;
        if !self.rules.supports_v6() {
            return Some(id);
        }
        for _ in 0..32 {
            let Some((owner, ty)) = self.local.aliases.get(&id) else {
                return Some(id);
            };
            let Type::Path(t) = ty else { return None };
            if t.qself.is_some() {
                return None;
            }
            id = self.resolve(owner, &t.path).ok()?;
        }
        None
    }

    // Screen every implementation before solving any field dependencies.
    fn index_destructors(&mut self) {
        for (module, file, i) in &self.impls {
            let Type::Path(t) = &*i.self_ty else { continue };
            let Some((_, path, _)) = &i.trait_ else {
                continue;
            };
            let mut receiver = t.path.clone();
            receiver.segments.last_mut().unwrap().arguments = PathArguments::None;
            let Some(id) = self.impl_target(module, &receiver) else {
                continue;
            };
            if !self.local.declarations.contains_key(&id) {
                continue;
            }
            let spelling = self.trait_spelling(module, path);
            let why = match spelling.as_deref() {
                Some("Drop" | "std::ops::Drop" | "core::ops::Drop") => {
                    if module.split("::").next() == id.split("::").next()
                        && !self.drops.contains_key(&id)
                    {
                        if let Some(body) = drop_function(module, file, i) {
                            self.drops.insert(id, body);
                            continue;
                        }
                    }
                    "CUSTOM_DROP"
                }
                Some(name) if name.ends_with("::Drop") => "CUSTOM_DROP",
                Some(name) if matches!(name.rsplit("::").next(), Some("Deref" | "DerefMut")) => {
                    "UNMODELED_DEREF"
                }
                None => "UNMODELED_TRAIT_IMPL",
                _ => continue,
            };
            self.local.traits.insert(id, why);
        }
    }

    pub(super) fn bind_layouts(&mut self) {
        self.index_destructors();
        let mut pending = std::mem::take(&mut self.local.declarations);
        // Add only dependencies closed in an earlier pass. Cycles and deep
        // chains remain opaque, regardless of item order.
        for _ in 0..32 {
            let ready: Vec<_> = pending
                .iter()
                .filter_map(|(id, decl)| {
                    self.closed_layout(id, decl)
                        .map(|layout| (id.clone(), layout))
                })
                .collect();
            if ready.is_empty() {
                break;
            }
            for (id, layout) in ready {
                pending.remove(&id);
                self.local.blocked.remove(&id);
                self.peripheral.remove(&id);
                self.local.plain.insert(id.clone());
                self.local.layouts.insert(id, layout);
            }
        }
        for (id, decl) in pending {
            self.drops.remove(&id);
            let why = self
                .local
                .traits
                .get(&id)
                .copied()
                .unwrap_or_else(|| decl.refusal());
            self.hide_type(id, why);
        }
    }

    fn closed_layout(&self, id: &str, decl: &Declaration) -> Option<Layout> {
        if self.local.traits.contains_key(id) {
            return None;
        }
        let module = id.rsplit_once("::")?.0;
        let mut layout = Layout {
            custom: self.drops.contains_key(id),
            ..Layout::default()
        };
        let (generics, attrs) = match decl {
            Declaration::Struct(s) => (&s.generics, &s.attrs),
            Declaration::Enum(e) => (&e.generics, &e.attrs),
        };
        if !generics.params.is_empty()
            || generics.where_clause.is_some()
            || attrs
                .iter()
                .any(|a| a.path().is_ident("derive") && !audit::data_attr(a))
        {
            return None;
        }
        layout.copy = derives_copy(attrs);
        let slots = |fields: &Fields| -> Option<Slots> {
            let mut names = BTreeSet::new();
            fields
                .iter()
                .enumerate()
                .map(|(i, field)| {
                    let name = field
                        .ident
                        .as_ref()
                        .map_or_else(|| i.to_string(), ToString::to_string);
                    if !field.attrs.iter().all(audit::passive) || !names.insert(name.clone()) {
                        return None;
                    }
                    if self.rules == Rules::V08
                        && matches!(fields, Fields::Named(_))
                        && matches!(decl, Declaration::Struct(_))
                    {
                        if let Some((t, n)) = fixed_array(&field.ty) {
                            return Some((name, Field::Fixed(t, n)));
                        }
                    }
                    Some((name, self.field_kind(module, &field.ty)?))
                })
                .collect()
        };
        match decl {
            Declaration::Struct(s) => {
                layout.fields = slots(&s.fields)?;
                layout.managed = matches!(s.fields, Fields::Unnamed(_));
            }
            Declaration::Enum(e) => {
                if e.variants.is_empty() {
                    return None;
                }
                for v in &e.variants {
                    if !v.attrs.iter().all(audit::passive) || v.discriminant.as_ref().is_some_and(
                        |(_, x)| !matches!(x,syn::Expr::Lit(l) if matches!(l.lit,syn::Lit::Int(_))),
                    ) || layout
                        .variants
                        .insert(v.ident.to_string(), slots(&v.fields)?)
                        .is_some()
                    {
                        return None;
                    }
                    layout.managed |= !matches!(v.fields, Fields::Unit);
                }
            }
        }
        // A single untagged variant has only its payload. Explicit integer
        // repr and multiple inhabited variants both require a discriminant.
        layout.zst = if layout.variants.len() > 1 {
            Some(false)
        } else if attrs.iter().any(|a| a.path().is_ident("repr")) {
            // repr(C) or align on a fieldless struct does not add a tag.
            if layout.variants.is_empty() {
                None
            } else {
                Some(false)
            }
        } else {
            Some(true)
        };
        for (_, kind) in layout
            .fields
            .iter()
            .chain(layout.variants.values().flatten())
        {
            layout.managed |= !matches!(kind, Field::Scalar(_));
            layout.zst = match (layout.zst, self.zero_sized(kind)) {
                (Some(false), _) | (_, Some(false)) => Some(false),
                (Some(true), Some(true)) => Some(true),
                _ => None,
            };
            match kind {
                Field::Storage | Field::String | Field::Vec(_) => layout.release = true,
                Field::Boxed(inner) => {
                    layout.copy = false;
                    layout.custom |= self.custom_element(inner);
                    layout.release |= self.zero_sized(inner) != Some(true);
                }
                Field::Local(ty) => {
                    let child = &self.local.layouts[ty];
                    layout.release |= child.release;
                    layout.custom |= child.custom;
                    layout.copy &= child.copy;
                }
                _ => {}
            }
        }
        layout.managed |= layout.custom;
        layout.copy &= !layout.release && !layout.custom;
        Some(layout)
    }

    // Resolve prelude types only when there is no local or package binding.
    // A last-segment match (or a foreign use under the same name) is not enough.
    fn standard_type(&self, module: &str, path: &syn::Path) -> Option<&'static str> {
        let mut parts: Vec<_> = path.segments.iter().map(|s| s.ident.to_string()).collect();
        let scope = &self.scopes[module];
        let deps = &self.units[module.split("::").next()?].deps;
        // Follow only private imports in this exact scope. An alias can
        // rename either a type or its module. It cannot turn a local or
        // dependency binding into a prelude name by changing its spelling.
        let mut absolute = path.leading_colon.is_some();
        let mut hops = 0;
        loop {
            let root = parts.first()?;
            if scope.locals.contains(root) || deps.contains_key(root) {
                return None;
            }
            let Some(target) = scope.aliases.get(root) else {
                break;
            };
            if absolute || hops >= 32 {
                return None;
            }
            hops += 1;
            parts.splice(0..1, target.iter().cloned());
            if parts.first()?.is_empty() {
                parts.remove(0);
                absolute = true;
            }
        }
        if self.rules == Rules::V08 && self.alloc.get(module) == parts.first() {
            return match parts.get(1..)?.join("::").as_str() {
                "vec::Vec" => Some("Vec"),
                "boxed::Box" => Some("Box"),
                _ => None,
            };
        }
        let prelude = !absolute && hops == 0;
        let name = parts.join("::");
        let name = name.as_str();
        let std = !self.is_core_only(module);
        if !std && name.starts_with("std::") {
            return None;
        }
        match name {
            "std::vec::Vec" | "std::prelude::v1::Vec" => Some("Vec"),
            "std::boxed::Box" => Some("Box"),
            "std::string::String" => Some("String"),
            "std::ffi::OsString" => Some("OsString"),
            "std::path::PathBuf" => Some("PathBuf"),
            "std::collections::HashMap" | "std::collections::hash_map::HashMap" => Some("HashMap"),
            "std::ops::Bound" | "core::ops::Bound" => Some("Bound"),
            "std::option::Option" | "core::option::Option" => Some("Option"),
            "std::result::Result" | "core::result::Result" => Some("Result"),
            "Vec" if prelude && std => Some("Vec"),
            "Box" if prelude && std => Some("Box"),
            "String" if prelude && std => Some("String"),
            "Option" if prelude => Some("Option"),
            "Result" if prelude => Some("Result"),
            _ => None,
        }
    }

    pub(super) fn field_kind(&self, module: &str, ty: &Type) -> Option<Field> {
        if !self.rules.supports_v6() {
            return None;
        }
        self.classify_field(module, ty, 0)
    }

    fn classify_field(&self, module: &str, ty: &Type, depth: u8) -> Option<Field> {
        if depth >= 32 {
            return None;
        }
        let t = match ty {
            Type::Path(t) if t.qself.is_none() => t,
            Type::Tuple(t) if t.elems.is_empty() => return Some(Field::Unit),
            Type::Reference(r)
                if r.mutability.is_none() && r.lifetime.as_ref()?.ident == "static" =>
            {
                let target = match &*r.elem {
                    Type::Slice(s) => &*s.elem,
                    elem => elem,
                };
                return matches!(target, Type::Path(p) if p.qself.is_none() &&
                    p.path.get_ident().is_some_and(|id| id == "str" || core_spec::scalar(&id.to_string())))
                    .then_some(Field::Static);
            }
            _ => return None,
        };
        let path = &t.path;
        if let Some(name) = path
            .get_ident()
            .map(ToString::to_string)
            .filter(|s| core_spec::scalar(s))
        {
            return Some(Field::Scalar(name));
        }
        if let Ok(id) = self.resolve(module, path) {
            if self.local.layouts.contains_key(&id) {
                return Some(Field::Local(id));
            }
            if let Some((owner, inner)) = self.local.aliases.get(&id) {
                if !self.local.blocked.contains_key(&id) {
                    return self.classify_field(owner, inner, depth + 1);
                }
            }
        }
        if path
            .segments
            .iter()
            .rev()
            .skip(1)
            .any(|s| !s.arguments.is_none())
        {
            return None;
        }
        let name = self.standard_type(module, path)?;
        let count = match name {
            "String" => {
                return path
                    .segments
                    .last()?
                    .arguments
                    .is_none()
                    .then_some(Field::String)
            }
            "PathBuf" | "OsString" => {
                return path
                    .segments
                    .last()?
                    .arguments
                    .is_none()
                    .then_some(Field::Storage)
            }
            "Vec" | "Box" | "Option" | "Bound" => 1,
            "HashMap" | "Result" => 2,
            _ => return None,
        };
        let PathArguments::AngleBracketed(args) = &path.segments.last()?.arguments else {
            return None;
        };
        // Explicit allocators and hashers are outside this proof.
        if args.args.len() != count {
            return None;
        }
        let mut release = name == "HashMap";
        for a in &args.args {
            let GenericArgument::Type(arg) = a else {
                return None;
            };
            let item = self.classify_field(module, arg, depth + 1)?;
            // A box holds exactly one initialized value. Its destructor is
            // interpreted on that value, before releasing the allocation.
            if name == "Box" {
                return Some(Field::Boxed(Box::new(item)));
            }
            // Opaque sums or unbounded collections cannot silently erase
            // effectful destructors nested under another container.
            if self.custom_element(&item) {
                return None;
            }
            if name == "Vec" {
                return Some(Field::Vec(Box::new(item)));
            }
            release |= match item {
                Field::Storage | Field::Vec(_) | Field::String | Field::Boxed(_) => true,
                Field::Local(id) => self.local.layouts[&id].release,
                _ => false,
            };
        }
        Some(if release { Field::Storage } else { Field::Sum })
    }

    fn custom_element(&self, field: &Field) -> bool {
        match field {
            Field::Local(id) => self.local.layouts[id].custom,
            Field::Boxed(inner) => self.custom_element(inner),
            _ => false,
        }
    }

    pub(super) fn zero_sized(&self, field: &Field) -> Option<bool> {
        match field {
            Field::Fixed(_, n) => Some(*n == 0),
            Field::Unit => Some(true),
            Field::Local(id) => self.local.layouts.get(id)?.zst,
            Field::Sum => None,
            _ => Some(false),
        }
    }

    // All admitted Box payloads are Sized. Reference widths depend on the
    // pointee, and user-defined layouts can include target-specific padding.
    pub(super) fn element_width(&self, field: &Field) -> Option<usize> {
        use std::mem::size_of;
        match field {
            Field::Scalar(ty) => match ty.as_str() {
                "bool" | "u8" | "i8" => Some(1),
                "u16" | "i16" => Some(2),
                "u32" | "i32" | "char" | "f32" => Some(4),
                "u64" | "i64" | "f64" => Some(8),
                "u128" | "i128" => Some(16),
                "usize" | "isize" => Some(size_of::<usize>()),
                _ => None,
            },
            Field::Vec(_) => Some(size_of::<Vec<u8>>()),
            Field::Boxed(_) => Some(size_of::<Box<u8>>()),
            Field::String => Some(size_of::<String>()),
            _ if self.zero_sized(field) == Some(true) => Some(0),
            _ => None,
        }
    }

    // Validate the type prefix independently of the operation. Generic
    // arguments belong on the container only, never on its modules or method.
    pub(super) fn standard_ctor(
        &self,
        module: &str,
        path: &syn::Path,
    ) -> Option<(&'static str, Option<Field>)> {
        if !self.rules.supports_v6()
            || path.segments.len() < 2
            || !path.segments.last()?.arguments.is_none()
        {
            return None;
        }
        let mut base = path.clone();
        base.segments.pop();
        base.segments.pop_punct();
        let name = self.standard_type(module, &base)?;
        if !matches!(name, "Vec" | "Box" | "String") {
            return None;
        }
        if base.segments.iter().all(|s| s.arguments.is_none()) {
            return Some((name, None));
        }
        let ty = Type::Path(syn::TypePath {
            qself: None,
            path: base,
        });
        match self.field_kind(module, &ty)? {
            Field::Boxed(item) | Field::Vec(item) => Some((name, Some(*item))),
            _ => None,
        }
    }

    pub(super) fn empty_storage(&self, module: &str, path: &syn::Path) -> bool {
        if !self.rules.supports_v6()
            || path.segments.len() < 2
            || !path
                .segments
                .last()
                .is_some_and(|s| s.ident == "new" && s.arguments.is_none())
        {
            return false;
        }
        let mut base = path.clone();
        base.segments.pop();
        base.segments.pop_punct();
        // Vec and String require an identity and capacity model even
        // when empty. Never fall back to an untyped release-only value.
        base.segments.iter().all(|s| s.arguments.is_none())
            && matches!(
                self.standard_type(module, &base),
                Some("PathBuf" | "OsString")
            )
    }

    pub(super) fn unbounded(&self, module: &str, path: &syn::Path) -> bool {
        if !self.rules.supports_v6()
            || path.segments.len() < 2
            || !path.segments.last().is_some_and(|s| s.ident == "Unbounded")
            || path.segments.iter().any(|s| !s.arguments.is_none())
        {
            return false;
        }
        let mut base = path.clone();
        base.segments.pop();
        base.segments.pop_punct();
        self.standard_type(module, &base) == Some("Bound")
    }
}
