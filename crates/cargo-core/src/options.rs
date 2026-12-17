use crate::{
    Error::{Blocked, Fault},
    Result,
};
use serde_json::json;

#[derive(Default, Clone)]
pub struct Options {
    pub command: String,
    pub symbol: Option<String>,
    pub snapshot: Option<String>,
    pub manifest: Option<String>,
    pub package: Option<String>,
    pub target: Option<String>,
    pub features: Vec<String>,
    pub release: bool,
    pub cold: bool,
    pub stats: bool,
    pub legacy: bool,
    pub preview_target: Option<std::path::PathBuf>,
    pub allowed: std::collections::BTreeSet<String>,
    pub seed: Option<u64>,
}

impl Options {
    pub fn parse() -> Result<Self> {
        let mut args = std::env::args().skip(1).peekable();
        if args.peek().is_some_and(|s| s == "core") {
            args.next();
        }
        let mut o = Self {
            command: args.next().ok_or(Fault("MISSING_COMMAND"))?,
            ..Self::default()
        };
        match o.command.as_str() {
            "check" => {}
            "query" | "impact" | "verify" | "replay" => {
                o.symbol = Some(
                    args.next()
                        .filter(|s| !s.starts_with('-') && !s.is_empty())
                        .ok_or(Fault("MISSING_SYMBOL"))?,
                )
            }
            _ => return Err(Fault("EXPECTED_COMMAND")),
        }
        let mut rules = false;
        let (mut json, mut workspace, mut profile) = (false, false, false);
        while let Some(arg) = args.next() {
            let mut value = || {
                args.next()
                    .filter(|s| !s.starts_with('-') && !s.is_empty())
                    .ok_or(Fault("MISSING_VALUE"))
            };
            match arg.as_str() {
                "--rules" if !rules => {
                    rules = true;
                    o.legacy = match value()?.as_str() {
                        "v0.1" => true,
                        "v0.2" => false,
                        _ => return Err(Fault("BAD_RULES")),
                    };
                }
                "--json" if !json => json = true,
                "--workspace" if !workspace && o.package.is_none() => workspace = true,
                "-p" | "--package" if !workspace && o.package.is_none() => {
                    o.package = Some(value()?)
                }
                "--manifest-path" if o.manifest.is_none() => o.manifest = Some(value()?),
                "--target" if o.target.is_none() => o.target = Some(value()?),
                "--snapshot" if o.snapshot.is_none() => o.snapshot = Some(value()?),
                "--features" => o.features.extend([arg, value()?]),
                "--all-features" | "--no-default-features" => o.features.push(arg),
                "--release" | "--profile" if !profile => {
                    profile = true;
                    o.release = arg == "--release"
                        || match value()?.as_str() {
                            "release" => true,
                            "dev" => false,
                            _ => return Err(Blocked("PROFILE")),
                        };
                }
                "--seed" if o.command == "verify" && o.seed.is_none() => {
                    o.seed = Some(value()?.parse::<u64>().map_err(|_| Fault("BAD_SEED"))?)
                }
                "--allow-operation" => {
                    o.allowed.insert(value()?);
                }
                "--stats" => o.stats = true,
                "--cold" => o.cold = true,
                _ => return Err(Fault("BAD_ARGUMENT")),
            }
        }
        if !json {
            return Err(Fault("EXPECTED_JSON"));
        }
        if o.command == "verify" && o.seed.is_none() {
            return Err(Fault("MISSING_SEED"));
        }
        Ok(o)
    }
    pub fn selection(&self) -> serde_json::Value {
        json!({"rules":if self.legacy{"v0.1"}else{"v0.2"},"package":self.package,"target":self.target,"features":self.features,
            "profile":if self.release{"release"}else{"dev"}})
    }
}
