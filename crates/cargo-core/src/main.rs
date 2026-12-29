mod agent;
mod bare;
mod binding;
mod build;
mod diff;
mod evidence;
mod governance;
mod l2;
mod native;
mod onboarding;
mod options;
mod paths;
mod preview;
mod project;
mod reuse;
mod serve;
mod snapshot;
mod stable;
mod store;
mod timed;
mod trust;
use core_engine::{Analysis, Report};
use options::Options;
use serde_json::{json, Value};
use std::process::ExitCode;

enum Error {
    Blocked(&'static str),
    Fault(&'static str),
}
type Result<T> = std::result::Result<T, Error>;

#[derive(Default)]
struct Session {
    platform: Value,
    serving: bool,
    run: reuse::Run,
    pins: Value,
    id: String,
    report: Report,
    analysis: Analysis,
    change: Value,
    stale: bool,
    workspace: Option<std::path::PathBuf>,
    level_two: Option<l2::Outcome>,
    preview: preview::Output,
}
impl Session {
    fn run(&mut self, o: &Options) -> Result<()> {
        self.run.start();
        let (p, store) = self.run.project(o, self.serving)?;
        self.run.bind(o, &p, self.serving);
        let tools = snapshot::Toolchain::observed(o, &mut self.run)?;
        let s = p.snapshot(&tools)?;
        if o.bare().is_some() {
            self.platform = s.binding["tools"]["platform"].clone();
            self.platform["graph"] = json!(p.graph);
            if o.lib {
                self.platform["scope"] = p.roles.scope.clone();
            }
            self.platform["host_sdk"] = json!(p
                .roles
                .host
                .values()
                .map(|(name, _, _)| name)
                .collect::<std::collections::BTreeSet<_>>());
            self.platform["target_units"] = json!(p
                .units
                .values()
                .map(|unit| &unit.name)
                .collect::<std::collections::BTreeSet<_>>());
        }
        if self.serving {
            self.pins = serve::inputs::pins(&p, &s)?;
        }
        self.workspace = Some(p.root.clone());
        self.id.clone_from(&s.id);
        if o.snapshot.as_ref().is_some_and(|want| *want != s.id) {
            return Err(Error::Blocked("STALE"));
        }
        let (state, prior) = match &store {
            Some(v) => v.begin(&s)?,
            None => ("cold", Value::Null),
        };
        let r = &mut self.report;
        if self.run.compile(|| build::check(&p, o, &s.id, r))? {
            self.analysis = core_engine::check_for_build(
                &p.root,
                p.units.values().cloned().collect(),
                &s.sources,
                &prior["database"],
                (o.rules, o.bare()),
                if o.agent_v3 {
                    {
                        let rows = s.binding["governance"]["entries"].clone();
                        Some(if o.command == "check" {
                            core_engine::Advice::Mixed(
                                rows,
                                Box::new(core_engine::Advice::Discover(p.replacements.clone())),
                            )
                        } else {
                            core_engine::Advice::Inventory(rows)
                        })
                    }
                } else {
                    o.agent_v2
                        .then(|| core_engine::Advice::Discover(p.replacements.clone()))
                },
                r,
            );
            if let Err(e) = binding::validate(&p, &s, &self.analysis.database) {
                // Discovery results have not been verified. Never send them to a client.
                for d in &mut r.diagnostics {
                    if d.get("available_operations").is_some() {
                        d["available_operations"] = json!([]);
                        d["operations_status"] =
                            json!(if o.disabled { "disabled" } else { "incomplete" });
                    }
                }
                return Err(e);
            }
        }
        if o.bare().is_none()
            && (!o.agent_v3
                || (o.command == "check"
                    && !(o.rules.supports_v8()
                        && s.binding["governance"]["entries"]
                            .as_object()
                            .is_some_and(|m| !m.is_empty()))))
            && o.rules.supports_v2()
        {
            self.preview = preview::verify(&p, o, &s, &tools, r, &mut self.analysis);
        }
        if self.serving {
            serve::barrier("snapshot", None);
        }
        let end = self.run.metadata(o).map_err(|_| Error::Blocked("STALE"))?;
        let tools = if o.bare().is_some() || o.tools().is_some() {
            snapshot::Toolchain::detect(o).map_err(|_| Error::Blocked("STALE"))?
        } else {
            tools
        };
        if end.target != p.target
            || end
                .snapshot(&tools)
                .map_err(|_| Error::Blocked("STALE"))?
                .id
                != s.id
        {
            return Err(Error::Blocked("STALE"));
        }
        self.run.validate(o, &end)?;
        let a = &mut self.analysis;
        let success = (!o.agent_v3 || a.database["inventory"]["coverage"]["U"] == 0)
            && (!o.agent_v3
                || !o.rules.supports_v8()
                || a.database["inventory"]["coverage"]["T"] == 0)
            && !a.database.is_null()
            && r.roots > 0
            && r.diagnostics.iter().all(|v| v["severity"] == "warning");
        if a.stats.is_null() {
            a.stats = json!({"executed":[],"visited":[],"reused":{},"invalidated":{},"added":[]});
        }
        a.stats["read"] = json!(state);
        a.stats["published"] = json!(success && store.is_some());
        if let Some(store) = store {
            if success {
                self.change = if state == "same" && prior["database"] == a.database {
                    prior["change"].clone()
                } else {
                    a.stats.clone()
                };
                store.commit(&s, &a.database, &self.change, self.serving)?;
            } else {
                store.revoke(&s)?;
            }
        }
        if success && matches!(o.command.as_str(), "verify" | "replay") {
            if o.bare().is_some() {
                self.level_two = Some(l2::Outcome {
                    code: 2,
                    status: "UNKNOWN",
                    data: json!({"status":"NOT_RUN","reason":"CROSS_TARGET","executed":false}),
                });
                return Ok(());
            }
            let outcome = l2::evaluate(o, &p, &s, &a.database);
            let after = build::metadata(o).map_err(|_| Error::Blocked("STALE"))?;
            if after.target != p.target
                || after
                    .snapshot(&tools)
                    .map_err(|_| Error::Blocked("STALE"))?
                    .id
                    != s.id
            {
                return Err(Error::Blocked("STALE"));
            }
            self.level_two = Some(outcome);
        }
        Ok(())
    }
    fn error(&mut self, e: Error) {
        match e {
            Error::Blocked("STALE") => {
                self.report = Report::default();
                self.stale = true;
                self.report.block("STALE");
                self.analysis = Analysis::default();
            }
            Error::Blocked(why) => self.report.block(why),
            Error::Fault(why) => {
                self.report.fault = true;
                self.analysis.stats["published"] = json!(false);
                self.report.diagnostics.push(json!({"source":"cargo","code":"TOOL_ERROR","message":why,"reason":why,
                    "level":"tool","path":[],"severity":"error","symbol":"","span":{"file":"","start":0,"end":0},
                    "secondary":[],"evidence":"tool"}));
            }
        }
    }
}

fn main() -> ExitCode {
    #[cfg(windows)]
    native::dispatch();
    let args: Vec<_> = std::env::args().skip(1).collect();
    let argv = args.strip_prefix(&["core".to_owned()]).unwrap_or(&args);
    if argv
        .first()
        .is_some_and(|s| matches!(s.as_str(), "serve" | "lsp" | "__session_check"))
    {
        // Session failures never print process arguments, panics or source.
        std::panic::set_hook(Box::new(|_| {}));
        return match argv[0].as_str() {
            "lsp" if argv.len() == 1 => serve::lsp::run(),
            "serve" if argv.len() == 2 && argv[1] == "--stdio" => serve::run(),
            "__session_check" => serve::worker::entry(argv.to_vec()),
            _ => ExitCode::from(3),
        };
    }
    if argv.len() == 1 && matches!(argv[0].as_str(), "--version" | "-V") {
        println!(
            "cargo-core {} (rules v0.8 default, v0.1, v0.2, v0.3, v0.4, v0.5, v0.6 and v1.0 opt-in)",
            env!("CARGO_PKG_VERSION")
        );
        return ExitCode::SUCCESS;
    }
    let mut job = Session {
        id: "unavailable".into(),
        ..Session::default()
    };
    let options = Options::parse();
    let parsed = options.is_ok();
    let o = match options {
        Ok(o) if o.command == "diff" => return diff::run(o),
        Err(Error::Fault("BAD_RULES")) if argv.first().is_some_and(|a| a == "diff") => {
            if argv.iter().any(|s| s == "--json") {
                println!(
                    "{}",
                    json!({"schema":"core.diff.v1","incomplete":["BAD_RULES"],"records":[],"graph_complete":false})
                );
            }
            return ExitCode::from(3);
        }
        Err(_) if argv.first().is_some_and(|a| a == "diff") => return diff::invalid(argv),
        Ok(o) if o.onboarding() => return onboarding::run(&o),
        Ok(o) => {
            if let Err(e) = job.run(&o) {
                if o.agent_v3 && o.snapshot.is_some() && matches!(e, Error::Blocked(_)) {
                    job.error(Error::Blocked("STALE"));
                } else {
                    job.error(e);
                }
            }
            o
        }
        Err(e) => {
            job.error(e);
            Options {
                command: "check".into(),
                ..Options::default()
            }
        }
    };
    if o.agent_v3 {
        return evidence::finish(job, &o);
    }
    if o.command == "check" && reuse::measuring() {
        let mut measure = job.run.summary(&job);
        // Raw cache records contain local symbols. CLI profiling never emits them.
        measure.as_object_mut().unwrap().remove("cache");
        eprintln!("core-m2 {measure}");
    }
    let (mut code, mut body) = job.report.finish(&job.id);
    if o.agent_v2 {
        body["schema"] = json!("core.agent.v2");
    }
    // Parse failures have no rule identity, regardless of the default rule.
    if parsed && o.rules.supports_v6() {
        body["rules"] = json!(o.rules.name());
    }
    if o.bare().is_some() && !job.stale {
        body["platform"] = job.platform;
        body["l2"] = json!({"status":"NOT_RUN","reason":"CROSS_TARGET","executed":false});
    }
    if o.public_scope {
        body["public_symbols"] = json!(job.analysis.public_symbols);
    }
    body["command"] = json!(o.command);
    if job.stale {
        body["status"] = json!("STALE");
    } else if o.stats {
        // Extension data belongs to this response, after commit/revoke.
        // A blocked preflight retains the legacy null cache.
        body["cache"] = job.analysis.stats;
        if let Some(advice) = job.preview.advice {
            body["cache"]["advice"] = advice;
        }
        if o.preview_stats {
            body["preview_cache"] = Value::Array(job.preview.stages);
        }
    }
    if matches!(o.command.as_str(), "verify" | "replay") {
        body["l1"] = json!({"status":body["status"],"snapshot":job.id});
        if let Some(outcome) = job.level_two {
            code = outcome.code;
            body["status"] = json!(outcome.status);
            body["l2"] = outcome.data;
        } else {
            body["l2"] = json!({"status":"NOT_RUN","reason":"L1_REQUIRED"});
            if code == 0 {
                code = 3;
                body["status"] = json!("ERROR");
            }
        }
        if o.bare().is_some() {
            body["l2"]["executed"] = json!(false);
        }
    } else if let Some(name) = o.symbol.filter(|_| code == 0) {
        code = agent::answer(
            &mut body,
            &o.command,
            &name,
            &job.analysis.database,
            &job.change,
        );
    }
    println!("{body}");
    ExitCode::from(code)
}
