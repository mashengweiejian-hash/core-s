//! A concrete prefix can yield a witness. For the unbounded suffix check
//! one arbitrary current index with a *fresh* accumulator, then check the
//! back edge. Only a terminal step contributes a postcondition.
use super::*;
use syn::ExprForLoop;

impl Machine<'_> {
    fn advance(&mut self, n: &Num, at: Span) -> Run<Num> {
        match self.integer(n, &size(1), &syn::parse_quote!(+), at)? {
            Val::Int(k) => Ok(k),
            _ => unknown(at, "ITERATOR_STEP"),
        }
    }
    fn arbitrary_index(&mut self, lo: &Num, end: &Num, at: Span) -> Run<Num> {
        let i = Num::named("usize", &self.s.domain.fresh("cursor")).unwrap();
        let (x, y) = self.points(&i, lo, at)?;
        let (_, z) = self.points(&i, end, at)?;
        self.s
            .domain
            .restrict(x, y, (0, usize::MAX as i128))
            .and_then(|_| self.s.domain.assume(x, z, Less))
            .map_err(|why| Signal::Stop("UNKNOWN", why, at))?;
        self.s.approximate = true;
        self.s
            .trace
            .push("iter: arbitrary successor i < len".into());
        Ok(i)
    }
    fn read_item(&mut self, f: &Function, id: usize, i: &Num, at: Span) -> Run {
        let cursor = self.s.cursors[id].clone();
        let mut v = match cursor.source {
            Source::Indices => Val::Int(i.clone()),
            Source::Slice(k, t) => {
                if i.narrowed(&self.s).exact() {
                    Val::Int(Num::element(&t, &k, i, &self.s))
                } else {
                    self.fresh_integer(&t)
                }
            }
            Source::Sequence(view) => {
                let seq = self.current(&view, at)?;
                self.element_read(seq, i, at)?
            }
            Source::Windows(backing, t, width) => {
                // Distinct windows can overlap. Preserve physical indices
                // for exact positions, widen others without claiming a hit.
                if let Backing::Sequence(v) = &backing {
                    self.current(v, at)?;
                }
                let key = self.s.domain.fresh("window");
                self.s
                    .domain
                    .intern(&format!("{key}.len"), width, width)
                    .map_err(|e| Signal::Stop("UNKNOWN", e, at))?;
                let pos = i.narrowed(&self.s);
                if pos.exact() && width <= 16 {
                    for j in 0..width {
                        let local = Num::element(&t, &key, &size(j), &self.s);
                        let index = size(j + pos.low);
                        let original = match &backing {
                            Backing::Slice(k) => Num::element(&t, k, &index, &self.s),
                            Backing::Sequence(v) => {
                                let seq = self.current(v, at)?;
                                let Val::Int(n) = self.element_read(seq, &index, at)? else {
                                    return unknown(at, "ITERATOR_ELEMENT");
                                };
                                n
                            }
                        };
                        let (a, b) = self.points(&local, &original, at)?;
                        self.s
                            .domain
                            .assume(a, b, std::cmp::Ordering::Equal)
                            .map_err(|e| Signal::Stop("UNKNOWN", e, at))?;
                    }
                } else {
                    self.s.approximate = true
                }
                Val::Slice(key, Kind::Window(t))
            }
            Source::Text(op, data) => {
                let idx = i.narrowed(&self.s);
                if let Some(v) = data
                    .as_ref()
                    .and_then(|d| idx.exact().then(|| d.get(idx.low as usize)).flatten())
                {
                    v.clone()
                } else {
                    self.s.approximate = true;
                    match op.as_str() {
                        "bytes" => self.fresh_integer("u8"),
                        "chars" => Val::Char(None, self.choose(4)? + 1),
                        _ => Val::Text(None),
                    }
                }
            }
        };
        self.s.cursors[id].position = self.advance(i, at)?;
        for adapter in cursor.adapters {
            v = match adapter {
                Adapter::Enumerate => Val::Indexed(Box::new((i.clone(), v))),
                Adapter::Map(cb) => self.apply_callback(f, &cb, vec![v])?,
            };
        }
        Ok(v)
    }

    pub(super) fn cursor_next(&mut self, f: &Function, id: usize, at: Span) -> Run {
        let c = &self.s.cursors[id];
        let (i, end) = (c.position.clone(), c.end.clone());
        if self.compare(&end, &i, at)? != Greater {
            return Ok(Val::sum("None", Val::Unit));
        }
        self.s.trace.push("iter: first".into());
        Ok(Val::sum("Some", self.read_item(f, id, &i, at)?))
    }

    // Primitive Ord has no callback, allocation or destructor. Compare the
    // exact prefix, then check the map at an arbitrary remaining position.
    // Every selected extremum is a value of that same primitive type. No
    // property of the first two values is assumed for an unbounded suffix.
    pub(super) fn extremum(&mut self, f: &Function, id: usize, max: bool, at: Span) -> Run {
        let end = self.s.cursors[id].end.clone();
        let mut best: Option<Num> = None;
        for step in 0..=2 {
            let mut i = self.s.cursors[id].position.clone();
            if self.compare(&end, &i, at)? != Greater {
                break;
            }
            if step == 2 {
                i = self.arbitrary_index(&i, &end, at)?;
            } else {
                self.s.trace.push(
                    if step == 0 {
                        "iter: first"
                    } else {
                        "iter: next"
                    }
                    .into(),
                );
            }
            let Val::Int(value) = self.read_item(f, id, &i, at)? else {
                return unknown(at, "ITERATOR_ORDER");
            };
            if value.range_width().is_none() {
                return unknown(at, "ITERATOR_ORDER");
            }
            best = Some(match best {
                None => value,
                Some(prev) => {
                    let n = value.with_width_of(&prev, at)?;
                    if step == 2 {
                        self.s.cursors[id].position = end.clone();
                        n.full_range(&self.s.domain.fresh("extremum"), at)?
                    } else if (self.compare(&n, &prev, at)? == Less) == max {
                        prev
                    } else {
                        n
                    }
                }
            });
        }
        Ok(match best {
            Some(n) => Val::sum("Some", Val::Int(n)),
            None => Val::sum("None", Val::Unit),
        })
    }

    pub(super) fn consume(
        &mut self,
        f: &Function,
        id: usize,
        op: &str,
        cb: &Callback,
        mut acc: Option<(&'static str, Num)>,
        at: Span,
    ) -> Run {
        let end = self.s.cursors[id].end.clone();
        let mut step = 0;
        loop {
            let mut i = self.s.cursors[id].position.clone();
            if self.compare(&end, &i, at)? != Greater {
                break;
            }
            if step == 2 {
                i = self.arbitrary_index(&i, &end, at)?;
                if let Some((_, a)) = &mut acc {
                    *a = a.full_range(&self.s.domain.fresh("accumulator"), at)?;
                }
            } else {
                self.s.trace.push(
                    if step == 0 {
                        "iter: first"
                    } else {
                        "iter: next"
                    }
                    .into(),
                )
            }
            let item = self.read_item(f, id, &i, at)?;
            if let Some((tag, a)) = &mut acc {
                let v = self.apply_callback(f, cb, vec![Val::Int(a.clone()), item])?;
                match v {
                    Val::Sum(k, _) if matches!((*tag, k), ("Ok", "Err") | ("Some", "None")) => {
                        return Ok(v)
                    }
                    Val::Sum(k, p) if k == *tag => {
                        let Val::Int(new) = *p else {
                            return unknown(at, "FOLD_INVARIANT");
                        };
                        *a = new.with_width_of(a, at)?;
                    }
                    _ => return unknown(at, "FOLD_INVARIANT"),
                }
            } else {
                let Val::Bool(b) = self.apply_callback(f, cb, vec![item.clone()])? else {
                    return unknown(at, "ITERATOR_PREDICATE");
                };
                if (op == "all") != b {
                    return Ok(if op == "find" {
                        Val::sum("Some", item)
                    } else {
                        Val::Bool(b)
                    });
                }
            }
            if step == 2 {
                // Continuing at any non-final index proves the induction
                // step too. Widen the exhausted state, never execute a suffix
                // after an actual short-circuit.
                self.s.cursors[id].position = end;
                break;
            }
            step += 1;
        }
        Ok(match acc {
            Some((tag, a)) => Val::sum(tag, Val::Int(a)),
            None if op == "find" => Val::sum("None", Val::Unit),
            None => Val::Bool(op == "all"),
        })
    }

    pub(in crate::walk) fn cursor_loop(&mut self, f: &Function, l: &ExprForLoop) -> Run {
        let at = l.span();
        let value = if let Some(v) = self.sequence_place(&l.expr) {
            v
        } else {
            self.eval(f, &l.expr)?
        };
        let cursor = match value {
            Val::Cursor(_) => value,
            Val::Words(text::Iter::Lines | text::Iter::Words) => {
                self.text_cursor(value, "words", at)?
            }
            Val::Sequence(..) if !matches!(&*l.expr, Expr::Reference(_)) => {
                return unknown(at, "ITERATOR_RECEIVER")
            }
            _ => self.borrowed_iter(value, at)?,
        };
        let Val::Cursor(id) = cursor else {
            unreachable!()
        };
        self.validate_source(id, at)?;
        let result = self.traverse(f, id, l);
        if result.as_ref().err().is_none_or(Signal::exits_scope) {
            self.drop_cursor(id, at)?
        }
        result
    }

    fn traverse(&mut self, f: &Function, id: usize, l: &ExprForLoop) -> Run {
        let at = l.span();
        let c = &self.s.cursors[id];
        let (mut i, end) = (c.position.clone(), c.end.clone());
        let carried = self.growth_counter(l, id);
        for arbitrary in [false, true] {
            if self.compare(&end, &i, at)? != Greater {
                break;
            }
            if arbitrary {
                i = self.arbitrary_index(&i, &end, at)?;
                if let Some(k) = carried {
                    let n = Num::named("usize", &self.s.domain.fresh("prefix")).unwrap();
                    let (x, y) = self.points(&n, &i, at)?;
                    self.s
                        .domain
                        .restrict(x, y, (-(isize::MAX as i128), 0))
                        .map_err(|e| Signal::Stop("UNKNOWN", e, at))?;
                    self.s.locals[k].1 = Val::Int(n)
                }
            } else {
                self.s.trace.push("iter: first".into())
            }
            let elem = self.read_item(f, id, &i, at)?;
            let mut locals = self.s.locals.clone();
            let floor = locals.len();
            let state = self.s.before_iteration();
            self.bind_item(&l.pat, elem)?;
            let result = self.block(f, &l.body);
            if result.as_ref().err().is_none_or(Signal::exits_scope) {
                self.cleanup(floor, at)?
            }
            match result {
                Ok(Val::Unit) | Err(Signal::Continue) => (),
                Err(Signal::Break) => break,
                Err(s) => return Err(s),
                _ => return unknown(at, "LOOP_RESULT"),
            }
            i = self.s.cursors[id].position.clone();
            if let Some(k) = carried {
                let Val::Int(n) = self.s.locals[k].1.clone() else {
                    return unknown(at, "LOOP_INVARIANT");
                };
                let (x, y) = self.points(&n, &i, at)?;
                if self.s.domain.possible(x, y, Greater) || n.narrowed(&self.s).low < 0 {
                    return unknown(at, "LOOP_INVARIANT");
                }
                locals[k] = self.s.locals[k].clone();
            }
            if locals != self.s.locals || !self.s.preserves(&state) {
                return unknown(at, "LOOP_CARRIED_STATE");
            }
            self.s.domain.forget_operations();
        }
        Ok(Val::Unit)
    }

    // Candidate invariant for a scalar maximum: 0 <= count <= processed.
    // Only infer the width from a usize element and a homogeneous max.
    // Both the first and the arbitrary back edge must actually prove it.
    fn growth_counter(&self, l: &ExprForLoop, id: usize) -> Option<usize> {
        let c = &self.s.cursors[id];
        let words = match &c.source {
            Source::Slice(_, ty) => ty == "usize",
            Source::Sequence(Val::View(seq, _)) => matches!(
                self.s.sequences[*seq].element(), Some(Field::Scalar(t)) if t == "usize"
            ),
            _ => false,
        };
        if !words || !c.adapters.is_empty() || c.position != size(0) {
            return None;
        }
        let Pat::Reference(p) = &*l.pat else {
            return None;
        };
        let item = binding(&p.pat).ok()?;
        let syn::Stmt::Expr(Expr::Assign(a), _) = l.body.stmts.last()? else {
            return None;
        };
        let slot = self.slot(&a.left)?;
        let Expr::MethodCall(m) = &*a.right else {
            return None;
        };
        if m.method != "max"
            || self.slot(&m.receiver) != Some(slot)
            || m.args.len() != 1
            || self.s.locals[slot].0 == item
        {
            return None;
        }
        let Expr::Binary(b) = &m.args[0] else {
            return None;
        };
        if !matches!(b.op, syn::BinOp::Add(_))
            || !matches!(&*b.left,Expr::Path(p) if p.path.is_ident(item.as_str()))
        {
            return None;
        }
        matches!(&self.s.locals[slot].1,Val::Int(n) if n.exact() && n.low==0).then_some(slot)
    }
}

// Handle equality is insufficient: a call may advance a captured cursor or
// mutate a field in place without changing its owner. Every back edge checks
// the enclosing places, including resources created during the transition.
pub(in crate::walk) struct Effects {
    data: Vec<aggregates::Aggregate>,
    boxes: Vec<boxed::Cell>,
    objects: Vec<Object>,
    records: Vec<records::Record>,
    sequences: Vec<sequences::Sequence>,
    cursors: Vec<(Num, Num, bool, usize)>,
}
impl Frame {
    pub(in crate::walk) fn before_iteration(&self) -> Effects {
        Effects {
            data: self.data.clone(),
            boxes: self.boxes.clone(),
            objects: self.objects.clone(),
            records: self.records.clone(),
            sequences: self.sequences.clone(),
            cursors: self.cursors.iter().map(Cursor::state).collect(),
        }
    }
    pub(in crate::walk) fn preserves(&self, old: &Effects) -> bool {
        self.data.starts_with(&old.data)
            && self.boxes.starts_with(&old.boxes)
            && self.records == old.records
            && self.sequences.starts_with(&old.sequences)
            && self.objects.starts_with(&old.objects)
            && self.objects[old.objects.len()..]
                .iter()
                .all(|o| o.finished && o.disposed)
            && self
                .cursors
                .iter()
                .map(Cursor::state)
                .take(old.cursors.len())
                .eq(old.cursors.iter().cloned())
    }
}
impl Cursor {
    fn state(&self) -> (Num, Num, bool, usize) {
        (
            self.position.clone(),
            self.end.clone(),
            self.dropped,
            self.adapters.len(),
        )
    }
}
impl Val {
    pub(in crate::walk) fn contains_cursor(&self) -> bool {
        matches!(self, Self::Cursor(_)) || matches!(self,Self::Sum(_,v) if v.contains_cursor())
    }
}
