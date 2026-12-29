use crate::{
    Error::{Blocked, Fault},
    Result,
};
use serde_json::json;

#[derive(Default, Clone)]
pub struct Options {
    pub base: Option<String>,
    pub head: Option<String>,
    pub pr: bool,
    pub diff_ids: std::collections::BTreeMap<String, String>,
    pub json: bool,
    pub apply: bool,
    pub sdk: Option<String>,
    pub expect: Option<String>,
    pub command: String,
    pub symbol: Option<String>,
    pub snapshot: Option<String>,
    pub manifest: Option<String>,
    pub package: Option<String>,
    pub lib: bool,
    pub stable: std::sync::OnceLock<crate::stable::Verified>,
    pub target: Option<String>,
    pub features: Vec<String>,
    pub release: bool,
    pub cold: bool,
    pub stats: bool,
    pub preview_stats: bool,
    pub rules: core_engine::Rules,
    pub shadow_owners: std::collections::BTreeMap<String, String>,
    pub preview_target: Option<std::path::PathBuf>,
    pub allowed: std::collections::BTreeSet<String>,
    pub seed: Option<u64>,
    pub public_scope: bool,
    pub agent_v2: bool,
    pub agent_v3: bool,
    pub display_boundaries: bool,
    pub invariant: bool,
    pub advisory: bool,
    pub disabled: bool,
    pub cache_off: bool,
    pub limit: Option<usize>,
    pub timeout_ms: Option<u64>,
    pub policy: Option<serde_json::Value>,
    pub deadline: Option<std::time::Instant>,
}

impl Options {
    pub fn onboarding(&self) -> bool {
        matches!(self.command.as_str(), "init" | "doctor")
    }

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
            "diff" | "check" | "init" | "doctor" => {}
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
            if o.command == "diff"
                && !matches!(
                    arg.as_str(),
                    "--base"
                        | "--head"
                        | "--pr"
                        | "--json"
                        | "--rules"
                        | "--manifest-path"
                        | "--target"
                        | "--features"
                        | "--no-default-features"
                        | "--all-features"
                        | "--profile"
                        | "--release"
                        | "--workspace"
                        | "-p"
                        | "--package"
                        | "--lib"
                        | "--schema"
                )
            {
                return Err(Fault("BAD_ARGUMENT"));
            }
            if o.onboarding()
                && !matches!(
                    arg.as_str(),
                    "--manifest-path"
                        | "--rules"
                        | "--json"
                        | "--schema"
                        | "--sdk"
                        | "--apply"
                        | "--expect"
                )
            {
                return Err(Fault("BAD_ARGUMENT"));
            }
            match arg.as_str() {
                "--base" if o.command == "diff" && o.base.is_none() => o.base = Some(value()?),
                "--head" if o.command == "diff" && o.head.is_none() => o.head = Some(value()?),
                "--pr" if o.command == "diff" && !o.pr => o.pr = true,
                "--schema" if o.command == "diff" => {
                    if o.agent_v3 || value()? != "core.diff.v1" {
                        return Err(Fault("BAD_ARGUMENT"));
                    }
                    o.agent_v3 = true;
                }
                "--apply" if o.command == "init" && !o.apply => o.apply = true,
                "--expect" if o.command == "init" && o.expect.is_none() => {
                    o.expect = Some(value()?)
                }
                "--sdk" if o.onboarding() && o.sdk.is_none() => o.sdk = Some(value()?),
                "--rules" if !rules => {
                    rules = true;
                    o.rules = core_engine::Rules::parse(&value()?).ok_or(Fault("BAD_RULES"))?;
                }
                "--mode" if o.command == "verify" && !o.invariant && value()? == "invariant" => {
                    o.invariant = true
                }
                "--advisory" if o.command == "check" && !o.advisory => o.advisory = true,
                "--json" if !json => json = true,
                "--lib" if !workspace && !o.lib => o.lib = true,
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
                "--schema" if !o.agent_v2 && !o.agent_v3 => match value()?.as_str() {
                    "core.agent.v2" => o.agent_v2 = true,
                    "core.agent.v3" => o.agent_v3 = true,
                    _ => return Err(Fault("BAD_ARGUMENT")),
                },
                "--preview-cache" if !o.cache_off && value()? == "off" => o.cache_off = true,
                "--no-suggestions" => o.disabled = true,
                "--preview-limit" if o.limit.is_none() => {
                    o.limit = Some(
                        value()?
                            .parse()
                            .ok()
                            .filter(|n| *n <= 8)
                            .ok_or(Fault("BAD_LIMIT"))?,
                    )
                }
                "--preview-timeout-ms" if o.timeout_ms.is_none() => {
                    o.timeout_ms = Some(
                        value()?
                            .parse()
                            .ok()
                            .filter(|n| *n <= 120000)
                            .ok_or(Fault("BAD_TIMEOUT"))?,
                    )
                }
                "--operation-policy" if o.policy.is_none() => {
                    o.policy =
                        Some(serde_json::from_str(&value()?).map_err(|_| Fault("BAD_POLICY"))?);
                }
                "--public-scope" if !o.public_scope => o.public_scope = true,
                "--stats" => o.stats = true,
                "--preview-stats" if !o.preview_stats => o.preview_stats = true,
                "--cold" => o.cold = true,
                _ => return Err(Fault("BAD_ARGUMENT")),
            }
        }
        if o.rules == core_engine::Rules::V10 {
            if o.lib != o.package.is_some() || o.lib && (o.target.is_none() || o.agent_v2) {
                return Err(Fault("PACKAGE_SELECTION"));
            }
            if o.lib {
                o.agent_v3 = true;
            }
        } else if o.lib || o.command == "diff" && o.package.is_some() {
            return Err(Fault("BAD_ARGUMENT"));
        }
        if o.public_scope && (!o.rules.supports_v6() || o.command == "diff" || o.onboarding()) {
            return Err(Fault("BAD_ARGUMENT"));
        }
        if o.command == "diff" {
            if o.base.is_none() || !o.rules.supports_v5() || json && o.pr {
                return Err(Fault("DIFF_ARGUMENT"));
            }
            o.json = json;
            o.agent_v3 = true;
            o.cold = true;
            o.disabled = true;
            return Ok(o);
        }
        if o.onboarding() {
            if !o.rules.supports_v5() || o.agent_v2 {
                return Err(Fault("AGENT_VERSION"));
            }
            if o.expect.is_some() && !o.apply {
                return Err(Fault("BAD_ARGUMENT"));
            }
            o.json = json;
            o.agent_v3 = true;
            return Ok(o);
        }
        if ((o.invariant || o.advisory) && !o.agent_v3) || o.agent_v3 && !o.rules.supports_v4() {
            return Err(Fault("AGENT_VERSION"));
        }
        if (o.agent_v2 || o.disabled) && (!o.rules.supports_v3() || o.command != "check")
            || (!(o.agent_v2 || (o.agent_v3 && o.command == "check"))
                && (o.limit.is_some() || o.policy.is_some() || o.timeout_ms.is_some()))
        {
            return Err(Fault("AGENT_VERSION"));
        }
        if o.cache_off && (!o.rules.supports_v4() || o.command != "check") {
            return Err(Fault("PREVIEW_CACHE"));
        }
        if o.preview_stats && (!o.stats || !o.rules.supports_v4() || o.command != "check") {
            return Err(Fault("PREVIEW_STATS"));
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
        let mut value = json!({"rules":self.rules.name(),"package":self.package,"target":self.target,"features":self.features,
            "profile":if self.release{"release"}else{"dev"}});
        if self.lib {
            value["lib"] = json!(true);
        }
        if self.agent_v3 {
            value["schema"] = json!("core.agent.v3");
        }
        value
    }
}
