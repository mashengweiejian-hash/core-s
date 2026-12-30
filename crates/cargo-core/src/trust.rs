//! Reviewed SDK identities. This file must remain self-contained after cargo package.
//! Updating a pair requires an explicit release review, never a scan of a consumer's code.
use crate::{Error::Blocked, Result};
use serde_json::Value;
use std::{
    collections::BTreeSet,
    fs,
    path::{Path, PathBuf},
};

const REGISTRY: &str = "registry+https://github.com/rust-lang/crates.io-index";

/// Only the four crates reachable through the attribute parser, at the reviewed versions.
pub fn registry(p: &Value) -> bool {
    let expected = match p["name"].as_str() {
        Some("syn") => "2.0.104",
        Some("proc-macro2") => "1.0.107",
        Some("quote") => "1.0.47",
        Some("unicode-ident") => "1.0.27",
        _ => return false,
    };
    p["source"] == REGISTRY && p["version"] == expected
}

#[derive(Clone, Copy)]
struct Identity {
    manifest: &'static str,
    source: &'static str,
}

const OLD_MACRO: &str = "6c0426f3e941d40d6abbe261520b0f95ce9025ce24065beccbcd737eedbbfd7a";
const OLD_SPEC: &str = "0d0bbe5a3a133665de2f763ebfdb2bdc21b9963328e2474daff447a9fed2c7b0";
const MACRO_SRC: &str = "982929fd876a67f2bd05fdfe89c3edc2e36bf11caa6e9d90771586d1731d3f49";
// The additive observation ID helper does not change SDK parsing. Keep
// published identities and test the same reviewed source under the two
// local compatibility manifests without admitting a new registry version.
const OBSERVATIONS: &str = "b8d857c6559f355d3552e8dec6d7f683ef48162c5aad0145131c52fd3586c9b1";
const SPEC_SRC: &str = "a0aaae9c9ae16251667977a77247df36d99065ad838a218300b32b2dc99cae35";

struct Pair {
    version: &'static str,
    packaged: bool,
    contracts: Identity,
    spec: Identity,
}
const PAIRS: &[Pair] = &[
    Pair {
        version: "1.0.0",
        packaged: false,
        contracts: Identity {
            manifest: "9c5e61b87f540305469682e812a34729fda6c3713d5d416b98613fd8a608cbe6",
            source: MACRO_SRC,
        },
        spec: Identity {
            manifest: "62bb3482bde2668ad5bcb4e57d4883e55ae5a9fb974e169aeb0b9a08099ddd61",
            source: OBSERVATIONS,
        },
    },
    Pair {
        version: "1.0.0",
        packaged: true,
        contracts: Identity {
            manifest: "654480ec5cd4560d660fccaba3cd147dea135ae751c5d9146db9321cceb06100",
            source: MACRO_SRC,
        },
        spec: Identity {
            manifest: "1778e65c86d3c908aeeb45a4480809672f862e7d100c08967943282dc39d8552",
            source: OBSERVATIONS,
        },
    },
    Pair {
        version: "0.8.0",
        packaged: false,
        contracts: Identity {
            manifest: "b6de982c33a106e34676ddbd63ff1cae505db6baa2ff3250dda83f278f08eeb7",
            source: MACRO_SRC,
        },
        spec: Identity {
            manifest: "11d47096e6b720c982effdb5e3a012acd6acffcdab3f5ff5693a599f8396118e",
            source: OBSERVATIONS,
        },
    },
    // Normalized by Cargo. This pair pins the exact reviewed manifest and source,
    // independently of whether a local registry substitutes for crates.io.
    Pair {
        version: "0.8.0",
        packaged: true,
        contracts: Identity {
            manifest: "b1dab133d895f3ab8cadbbbb902a5db4285f368306ed6c5fe6a8b712e401ca23",
            source: MACRO_SRC,
        },
        spec: Identity {
            manifest: "75661753040c955e358a7689e37d60d9d1a008e1bb21bae592fa0c7360b83763",
            source: OBSERVATIONS,
        },
    },
    // Preserve the reviewed 0.7.0 local and packaged SDKs.
    Pair {
        version: "0.7.0",
        packaged: false,
        contracts: Identity {
            manifest: "df1dee35c43504a7f61784bf3fe7b49178f569f3f05c7315ed392b1a301aa652",
            source: MACRO_SRC,
        },
        spec: Identity {
            manifest: "919a253fa0a6bf9e24fbe1d2686aca51618c9726fc9cc0aa80d55ef3bc7c44ff",
            source: OBSERVATIONS,
        },
    },
    // Normalized by Cargo. This pair pins the exact reviewed manifest and source,
    // independently of whether a local registry substitutes for crates.io.
    Pair {
        version: "0.7.0",
        packaged: true,
        contracts: Identity {
            manifest: "9a6a21201fdc870e1680a5884c09fed7551ed2a75e77392b5b5deed5d7841744",
            source: MACRO_SRC,
        },
        spec: Identity {
            manifest: "df638c3c876ee5c920d6e17066b1428f0142fa42b576cf8876c7b49145fdf2fe",
            source: OBSERVATIONS,
        },
    },
    // Keep both 0.6.0 layouts for prior workspaces.
    Pair {
        version: "0.6.0",
        packaged: false,
        contracts: Identity {
            manifest: "ae6b9117039ab0adaa758a5050e5ccf3be0f3ba4be674f09c99f9a9eacf5281e",
            source: MACRO_SRC,
        },
        spec: Identity {
            manifest: "3f17e7c4a17a7110e34ccb3bbf2f66351d131485a30c4a1da266bbd2941547d1",
            source: OBSERVATIONS,
        },
    },
    // Normalized by Cargo. This pair pins the exact reviewed manifest and source,
    // independently of whether a local registry substitutes for crates.io.
    Pair {
        version: "0.6.0",
        packaged: true,
        contracts: Identity {
            manifest: "65b7241ba3cfd1ae8bb77fea1a42664411f8ced30c533d4952f010f03f5726cc",
            source: MACRO_SRC,
        },
        spec: Identity {
            manifest: "9146399600846d71baa08145f25c877e8a1aa34459aa510afe24cdcabaa70123",
            source: OBSERVATIONS,
        },
    },
    // Keep both 0.5.0 layouts for prior workspaces.
    Pair {
        version: "0.5.0",
        packaged: false,
        contracts: Identity {
            manifest: "ddaf230ddf7be20ad05395f0a8b62b86a50fa9cd9011c6c3ff14511322d66d31",
            source: MACRO_SRC,
        },
        spec: Identity {
            manifest: "7f058d2995fec77e742cabb19f4499b5176dc6782ec4f77ce2bf15dd8af65004",
            source: OBSERVATIONS,
        },
    },
    // Normalized by Cargo. This pair pins the exact reviewed manifest and source,
    // independently of whether a local registry substitutes for crates.io.
    Pair {
        version: "0.5.0",
        packaged: true,
        contracts: Identity {
            manifest: "c7e320ccd361a149c5cccb35667a233dabe979e2f29ae6c3bfed29c614f0e753",
            source: MACRO_SRC,
        },
        spec: Identity {
            manifest: "8b9871fd6c4fe620e90f14e62d8738d30e24a1b19795f8bcfe9ffef20b198657",
            source: OBSERVATIONS,
        },
    },
    // Keep both 0.4.0 layouts for prior workspaces.
    Pair {
        version: "0.4.0",
        packaged: false,
        contracts: Identity {
            manifest: "01e49847f1a39616d14774d5d3fe305663b68ff0be99fb73d033f3e14dfe19cf",
            source: MACRO_SRC,
        },
        spec: Identity {
            manifest: "f979961b50c381c0bbaa0dbf03108b64fd57bf1e8a2e2a732c0fb7ae6f898a1e",
            source: OBSERVATIONS,
        },
    },
    // Normalized by Cargo. This pair pins the exact reviewed manifest and source,
    // independently of whether a local registry substitutes for crates.io.
    Pair {
        version: "0.4.0",
        packaged: true,
        contracts: Identity {
            manifest: "e9250178d466598ed407a3a97208acc9c8cf1557442603da60faccc02bbb1a80",
            source: MACRO_SRC,
        },
        spec: Identity {
            manifest: "e19d8794dcb4090ee721ad6e0eb53930b34027ccca705e6c443e290d3ea10b3e",
            source: OBSERVATIONS,
        },
    },
    // Keep both 0.3.0 layouts for prior workspaces.
    Pair {
        version: "0.3.0",
        packaged: false,
        contracts: Identity {
            manifest: "117399dcd117ffeb9bc577200918ce68d879083c77a38494222239524fbc7379",
            source: MACRO_SRC,
        },
        spec: Identity {
            manifest: "874cdacc7a25c93c74c006d8fb3dd890823ca3f2fc93b8ef3b25eb09638bca7f",
            source: SPEC_SRC,
        },
    },
    // Normalized by Cargo. This pair pins the exact reviewed manifest and source,
    // independently of whether a local registry substitutes for crates.io.
    Pair {
        version: "0.3.0",
        packaged: true,
        contracts: Identity {
            manifest: "53c076062952a9323030edde258b9f0ac687fe28d55d62b9b36ad24fbd208a9c",
            source: MACRO_SRC,
        },
        spec: Identity {
            manifest: "c04fd85a1d4ad2bddf648d1c8a12c49a2a2bcb93f379f9da1611a4588d3015bc",
            source: SPEC_SRC,
        },
    },
    // Retain both reviewed 0.2.1 layouts for existing consumers.
    Pair {
        version: "0.2.1",
        packaged: false,
        contracts: Identity {
            manifest: "9d4be9229e5db096dcd995599bf788aa821f1c44935815dfadd8957b00a57539",
            source: MACRO_SRC,
        },
        spec: Identity {
            manifest: "afbc886768ff0c4acfe08930080fd5e483b6e673b8ed01a28725d79c89c810ce",
            source: SPEC_SRC,
        },
    },
    // Normalized by Cargo. This pair pins the exact reviewed manifest and source,
    // independently of whether a local registry substitutes for crates.io.
    Pair {
        version: "0.2.1",
        packaged: true,
        contracts: Identity {
            manifest: "69fb0f04742d2fa3d769a11359d267f82836e26646bc42157feb7beebb707b8a",
            source: MACRO_SRC,
        },
        spec: Identity {
            manifest: "f51974aee8edb092e2ed70766c90b6e6fd5c73f352e709fae17ae544c2712e1b",
            source: SPEC_SRC,
        },
    },
    // Keep the previously reviewed 0.2.0 SDK pairs for existing workspaces.
    Pair {
        version: "0.2.0",
        packaged: false,
        contracts: Identity {
            manifest: "cd8a0bce3355cefac701984730b216a261b8991b34fc635bad76d2851600ebfe",
            source: MACRO_SRC,
        },
        spec: Identity {
            manifest: "ba530edfd69653dd5174837d17f515e6958346068e3c7510c1ade2fbc23d9bba",
            source: SPEC_SRC,
        },
    },
    // Normalized by Cargo. This pair pins the exact reviewed manifest and source,
    // independently of whether a local registry substitutes for crates.io.
    Pair {
        version: "0.2.0",
        packaged: true,
        contracts: Identity {
            manifest: "87f16755c114219477563c114ee3cd4d4a5cfbf19ba34ae9326bc31004e82298",
            source: MACRO_SRC,
        },
        spec: Identity {
            manifest: "14757c0fc1933bdec62e17096d0a10dc3d9cab1e57261832447f7273776fec1a",
            source: SPEC_SRC,
        },
    },
    // The two earlier source releases shared a package version. Never mix their halves.
    Pair {
        version: "0.1.0",
        packaged: false,
        contracts: Identity {
            manifest: OLD_MACRO,
            source: MACRO_SRC,
        },
        spec: Identity {
            manifest: OLD_SPEC,
            source: SPEC_SRC,
        },
    },
    Pair {
        version: "0.1.0",
        packaged: false,
        contracts: Identity {
            manifest: OLD_MACRO,
            source: "bb85c9f879da13d3bcf2d74ac1f8cfdc6ef93231633b3002fb6ecb3535f78e29",
        },
        spec: Identity {
            manifest: OLD_SPEC,
            source: "7a57ac0c46873cbbdbe6342724f8e40d20bd1d0c5ec3277ad2797c30b481bd5f",
        },
    },
];

#[derive(Default)]
pub struct Sdk<'a> {
    contracts: Option<&'a str>,
    spec: Option<&'a str>,
    pair: Option<usize>,
}

fn hash(path: &Path) -> Result<String> {
    if !core_engine::source_path(path) {
        return Err(Blocked("UNTRUSTED_SDK_PATH"));
    }
    fs::read(path)
        .map(core_engine::digest)
        .map_err(|_| Blocked("MACRO_CONTENT_MISMATCH"))
}

impl<'a> Sdk<'a> {
    pub fn add(&mut self, p: &'a Value, id: &'a str, files: &mut BTreeSet<PathBuf>) -> Result<()> {
        let (kind, slot) = match p["name"].as_str() {
            Some("core-contracts") => ("proc-macro", &mut self.contracts),
            Some("core-spec") => ("lib", &mut self.spec),
            _ => return Err(Blocked("UNTRUSTED_PACKAGE")),
        };
        let manifest = PathBuf::from(
            p["manifest_path"]
                .as_str()
                .ok_or(Blocked("UNTRUSTED_MACRO"))?,
        );
        let dir = manifest.parent().ok_or(Blocked("UNTRUSTED_MACRO"))?;
        let lib = dir.join("src/lib.rs");
        let mut targets = p["targets"]
            .as_array()
            .ok_or(Blocked("UNTRUSTED_MACRO"))?
            .iter()
            .filter(|t| t["kind"][0] != "test");
        let t = targets.next().ok_or(Blocked("UNTRUSTED_MACRO"))?;
        if slot.replace(id).is_some()
            || targets.next().is_some()
            || t["kind"][0] != kind
            || t["edition"] != "2021"
            || !crate::paths::source(t["src_path"].as_str(), &lib)
        {
            return Err(Blocked("UNTRUSTED_MACRO"));
        }
        let manifest_hash = hash(&manifest)?;
        let source_hash = hash(&lib)?;
        let index = PAIRS
            .iter()
            .position(|pair| {
                let pin = if kind == "proc-macro" {
                    pair.contracts
                } else {
                    pair.spec
                };
                let origin = if pair.packaged {
                    p["source"] == REGISTRY
                } else {
                    p["source"].is_null()
                };
                origin
                    && p["version"] == pair.version
                    && manifest_hash == pin.manifest
                    && (source_hash == pin.source
                        || (pin.source == SPEC_SRC
                            && (pair.version == "0.3.0"
                                || (!pair.packaged && matches!(pair.version, "0.2.0" | "0.2.1")))
                            && source_hash == OBSERVATIONS))
            })
            .ok_or(Blocked("MACRO_CONTENT_MISMATCH"))?;
        if self
            .pair
            .replace(index)
            .is_some_and(|previous| previous != index)
        {
            return Err(Blocked("MIXED_SDK"));
        }
        files.extend([manifest, lib]);
        Ok(())
    }

    pub fn validate(&self, nodes: &[Value]) -> Result<()> {
        let (mac, spec) = match (self.contracts, self.spec) {
            (None, None) => return Ok(()),
            (Some(mac), Some(spec)) => (mac, spec),
            _ => return Err(Blocked("INCOMPLETE_SDK")),
        };
        for (id, expected) in [
            (mac, &["core_spec", "syn"][..]),
            (spec, &["proc_macro2", "quote", "syn"][..]),
        ] {
            let node = nodes
                .iter()
                .find(|n| n["id"] == id)
                .ok_or(Blocked("MISSING_SDK_NODE"))?;
            let deps = node["deps"]
                .as_array()
                .ok_or(Blocked("UNTRUSTED_TOOL_DEPENDENCY"))?;
            if deps.len() != expected.len()
                || expected.iter().any(|name| {
                    !deps
                        .iter()
                        .any(|d| d["name"] == *name && (*name != "core_spec" || d["pkg"] == spec))
                })
            {
                return Err(Blocked("UNTRUSTED_TOOL_DEPENDENCY"));
            }
        }
        Ok(())
    }
}

/// Inspect the two adjacent source crates without executing Cargo. An exact
/// source match does not approve a resolved Cargo graph or a build script.
pub fn source_sdk(dir: &Path) -> Result<&'static str> {
    let spec = dir.parent().ok_or(Blocked("SDK_LAYOUT"))?.join("core-spec");
    for package in [dir, &spec] {
        if !core_engine::source_path(package)
            || !matches!(fs::symlink_metadata(package.join("build.rs")), Err(e) if e.kind()==std::io::ErrorKind::NotFound)
            || !["Cargo.toml", "src/lib.rs"]
                .iter()
                .all(|file| package.join(file).is_file())
        {
            return Err(Blocked("UNTRUSTED_SDK_PATH"));
        }
    }
    let a = hash(&dir.join("Cargo.toml"))?;
    let b = hash(&dir.join("src/lib.rs"))?;
    let c = hash(&spec.join("Cargo.toml"))?;
    let d = hash(&spec.join("src/lib.rs"))?;
    PAIRS
        .iter()
        .find(|p| {
            !p.packaged
                && p.contracts.manifest == a
                && p.contracts.source == b
                && p.spec.manifest == c
                && p.spec.source == d
        })
        .map(|p| p.version)
        .ok_or(Blocked("SDK_PAIR_MISMATCH"))
}
