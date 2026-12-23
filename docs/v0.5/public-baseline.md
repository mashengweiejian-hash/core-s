# G2 public baseline · pkg-config 0.3.34

**The v0.4 checker stops before function analysis.** Reproducing that outcome is a test of the baseline. It does not satisfy the G2 requirement for an analyzed root.

## Input and selection

Use the [published package](https://static.crates.io/crates/pkg-config/pkg-config-0.3.34.crate) with SHA-256
`f6b464fbc74e149a392436b17d523f769e057cb6877f6a5c4618bc6f11800548`.
Its VCS metadata points to [a8852cc](https://github.com/rust-lang/pkg-config-rs/tree/a8852cc148f8f7d504bf3a62444c298dcd3637f0).
The upstream license is MIT OR Apache-2.0. The test uses the packaged manifest and lockfile, the host library target and default features. It runs library unit tests before and after annotation. It excludes external tool integration tests and doctests.

The selected API is every top-level public free function in the library, including its compatibility entry. The [additive patch](../../scripts/v05/pkg-config.patch) adds a pinned SDK dependency, its lock entries and four `no_panic` annotations. The driver checks that removing the four annotations restores the original source bytes. The functions keep their signatures, visibility and attributes.

## Offline replay

Use Python 3.12+, Git, Rust and a local cargo-core executable. To reproduce the release measurement use the [v0.4.0 binary](https://github.com/mashengweiejian-hash/core-s/releases/tag/v0.4.0). The fast CI job builds the branch CLI and explicitly selects v0.4 with core.agent.v3.

With the four registry packages from examples/starter/Cargo.lock already cached and the pinned upstream archive available locally, run from the repository root.

```sh
python3 scripts/v05/public.py --cli /path/to/cargo-core --archive ./pkg-config-0.3.34.crate
```

Without the archive argument the driver reads the pinned package from Cargo's archive cache. If preparing on a connected host, run `cargo fetch --locked --manifest-path examples/starter/Cargo.toml` once and download the linked archive. The replay itself uses an isolated directory source with locked digests, an empty user policy directory and offline Cargo. Use `--only pilot` or `--only controls` to separate the two measurements.

## Observed outcome

| Annotation set | First diagnostic | Root evidence |
|---|---|---|
| All four, then restored | FILE_ATTRIBUTE | unavailable |
| find_library | FILE_ATTRIBUTE | unavailable |
| probe_library | FILE_ATTRIBUTE | unavailable |
| target_supported | FILE_ATTRIBUTE | unavailable |
| get_variable | FILE_ATTRIBUTE | unavailable |

The [file index](../../crates/core-engine/src/index.rs) accepts only literal doc name/value file attributes. The library uses a doc attribute with a nested html_root_url setting. Every check returns UNKNOWN (2), incomplete coverage and no root map. NO_ROOTS follows the index failure. Neither diagnostic identifies a function. Four isolated attempts therefore count as one blocked package and zero analyzed roots. The public runner fails if this outcome changes, so improvements need a separate versioned comparison.

## Separate syntax controls

Each variant starts from a fresh copy of the original function in [starter](../../examples/starter/src/lib.rs) and a reachable guard on amount 42. These checks never enter the pilot denominator.

| Variant | Status | Diagnostic |
|---|---|---|
| Unchanged | PASS | none |
| `panic!();` | REJECT | PANIC / EXPLICIT_PANIC |
| `panic!("capacity exceeded");` | UNKNOWN | UNSUPPORTED_STATEMENT |
| `let _heap = Box::new(amount);` | REJECT | ALLOC / EXPLICIT_HEAP_REQUEST |
| `let _heap = vec![amount];` | UNKNOWN | UNSUPPORTED_EXPRESSION |

## M2.1 · explicit v0.5 comparison

With the development CLI, add `--compare-v05` to the offline command above.
For each annotation set the runner first checks the original v0.4 outcome,
then checks the v0.5 inventory, snapshot separation and per-symbol reasons.
The four public entries all reach analysis and return `UNKNOWN` with
`UNMODELED_TYPE_OR_DROP`. No entry is verified. The library inventory
contains 45 explicit functions including 41 skipped functions when all
four roots are selected. Two generated regions are counted separately.
The host library build excludes test-only declarations.

The file-level allowlist covers literal documentation metadata, lint levels
and host `no_std` with a core prelude. Item-level constant, alias, re-export
and nominal impl names can be reserved without proving their semantics.
A reachable opaque dependency stops the affected root. Unknown file
attributes, ambiguous bindings and expansions that could hide declarations
still stop indexing. This comparison leaves the stable baseline unchanged.
