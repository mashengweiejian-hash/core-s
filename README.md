# Core S

**English** · [简体中文](README.zh-CN.md) · [GitHub repository](https://github.com/mashengweiejian-hash/core-s) · [Stable release v0.4.0](https://github.com/mashengweiejian-hash/core-s/releases/tag/v0.4.0)

Core S helps Rust developers and AI coding agents find leaked resources, hidden allocations, and paths that can panic. It checks contracts along control-flow paths in a restricted subset of Rust and shrinks behavioral failures into short, replayable sequences. Run it with `cargo core` alongside your existing `cargo test` workflow.

From a checkout with the locked dependencies cached, run `cargo test --locked -p core-engine --test contracts` to reproduce the [public L1 matrix](docs/v0.5/capabilities.md) offline. The [inputs and expected diagnostics](crates/core-engine/tests/fixtures/manifest.json) include unsupported cases. This test runs the engine directly, without the CLI or Python.

## A missed release in 15 seconds

The cancellation branch in [file-link](examples/file-link/transfer/src/lib.rs) returns a connection. The next line makes the log look right even though the caller still holds the file lease.

```rust
leases::release_link(link, plan);
leases::record(plan, 2);  // Logs the release without returning the file.
return Err(1);
```

| Action | Observed result | What to do next |
|---|---|---|
| `cargo test --workspace` | Passes. The events are still `[1, 2]`. | Check the resource obligation at each exit. |
| `cargo core check --json` | `MUST_EXIT` suggests `::leases::release_file(file, plan)`. | Check whether that operation records its own event. |
| Keep the log entry, append the release, and run `verify` | L1 passes. L2 shrinks the failure to one cancellation with events `[1, 2, 2]`. | **Replace** the old log entry with the release. |
| `cargo core replay <ce_id> --json` | The saved case passes, followed by 340 passing attempts in the full bounded run. | Commit the fix and its regression test. |

Core S compiles and statically checks the candidates in `available_operations`. You still need to verify when to call them, in which order, and how they change application state. In [credit](examples/credit/amount/src/lib.rs), a cross-crate allocation on a hot path can likewise trigger `ALLOC` while ordinary tests pass.

## Three-minute quickstart

Use stable Rust, Cargo and a native linker to check projects. The demos use Python 3.11+. For a prebuilt CLI on **Linux x86_64 GNU**, **Windows x86_64 MSVC** or **Apple Silicon macOS**, enter the tagged checkout and run the last command with cargo-binstall installed.

```sh
git clone --branch v0.4.0 --depth 1 https://github.com/mashengweiejian-hash/core-s.git
cd core-s
cargo binstall --manifest-path crates/cargo-core/Cargo.toml --strategies crate-meta-data --no-confirm cargo-core
```

Use the checked-in manifest to select the GitHub asset. For manual integrity verification, see the [installer and checksum guide](docs/protocol.md). To build from source instead, run `cargo install --locked --path crates/cargo-core` from the checkout. Then try the demo.

```sh
cargo core --version
cargo fetch --locked --manifest-path examples/file-link/Cargo.toml
python3 -B scripts/e2e.py file-link
```

The last command injects the defects above, fixes them, and replays the counterexample in a temporary copy. It uses temporary files, file locks, and TCP loopback. Your checkout stays unchanged. For a smaller example that needs no loopback socket, run these commands from the repository root.

```sh
cd examples/starter
cargo fetch --locked
cargo test --workspace --frozen
cargo core check --json
cargo core query meter::spend --json
cargo core impact meter::spend --json
cargo core verify meter::spend --seed 7 --json
```

If you see `COUNTEREXAMPLE`, save `l2.ce_id`. Keep the same workspace and target directory, apply your fix, run `cargo core replay <ce_id> --json`, then rerun the original seed. The [entry attribute](examples/starter/src/lib.rs) binds the operation to an [independent adapter](examples/starter/tests/core_verify.rs). Static conclusions apply to checked roots. `BOUNDED_PASS` covers only the inputs and bounds exercised.

### Add Core S to your project

Start with a small Cargo workspace containing the library you want to check. With `core-s` and your project in sibling directories, merge this dependency into your package's `Cargo.toml`. Generate and keep `Cargo.lock`.

```toml
[dependencies]
core-contracts = { path = "../core-s/crates/core-contracts", version = "=0.4.0" }
```

```rust
#[core_contracts::contract(no_alloc, no_panic)]
pub fn next(n: u32) -> Result<u32, u8> {
    if n == u32::MAX { return Err(1); }
    Ok(n + 1)
}
```

Run `cargo check` to resolve dependencies and prepare the lockfile, then `cargo core check --json`. For behavioral verification, add `ensures` and a `core_verify` integration test as described in the [contract and CLI protocol](docs/protocol.md). Unmodeled calls, macros, aliases, complex loops, or untrusted dependencies can lead to `UNKNOWN`.

### Connect an AI coding agent

Copy the entire [skills/core-rust](skills/core-rust/SKILL.md) directory into your project at the location below. Merge the [AGENTS.md template](skills/core-rust/AGENTS.md) with your existing instructions.

| Client | Project location |
|---|---|
| [Codex](https://developers.openai.com/codex/skills/) | `.agents/skills/core-rust/` |
| [Claude Code](https://code.claude.com/docs/en/skills) | `.claude/skills/core-rust/` |
| [Antigravity](https://antigravity.google/docs/skills/?tab=ide) | `.agents/skills/core-rust/` |

Try asking your agent to “check resource obligations, inspect affected callers, replace obsolete operations, replay the failing case, and run the regression suite.” For restricted access, have a trusted process run the [public-view script](skills/core-rust/scripts/agent.py) with an explicit list of visible symbols and arguments. Review the [trust boundaries](docs/architecture.md) first. The repository needs no model credentials.

## Examples and evidence

| Example | Checked roots | Focus |
|---|---:|---|
| [starter](examples/starter) | 1 | Minimal state machine, failure atomicity, stable operation identity |
| [queue-demo](examples/queue-demo) | 8 | Claim, return, cancellation, expiry, and version conflicts |
| [file-link](examples/file-link) | 6 | File locks, loopback connections, and cleanup across exits |
| [credit](examples/credit) | 8 | Reserve, commit, cancel, and roll back on failure |
| [invoice-import](examples/invoice-import) | 3 verified + 1 conditional | Same-package serde, ledger and external pricing |

The four original examples retain their 23 checked roots. The mixed example is counted separately. File and network I/O, surrounding CLIs, reference models, and unannotated functions do not automatically receive the same guarantees.

| Experiment | Observation | Limits |
|---|---|---|
| Step 08 · Multi-round maintenance | Core S completed 1/3 chains across all three rounds. Rust alone and Rust with enhanced tests each completed 0/3. | All three chains came from one project. This sample cannot establish a general win rate. |
| Step 10 · Paired operation suggestions | Both arms delivered 8/8 resource tasks. The arm with suggestions used 49.63% fewer reasoning tokens and cost 44.65% less. Both passed all 4 duplicate-event traps. | Costs differed by 25.09% on identical negative-control inputs, above the 15% noise threshold. Stable causal savings remain unproven. |

See the [study design and preregistered decisions](docs/evidence.md). These observations come from frozen research builds. Release compatibility is tested separately.

## What changed in 0.4.0

Core S 0.4.0 brings path-sensitive Rust contracts into mixed-dependency crates. Keep the DTOs and serialization in the same package as your checked state machine. In [invoice-import](examples/invoice-import), three roots are independently verified. The fourth, `pricing::quote`, depends on an explicitly approved `trusted_boundary` and stays **CONDITIONAL** (strict exit 2). A build approval alone never proves a call safe.

- The CLI now defaults to `v0.4` rules. Pin `--rules v0.1`, `--rules v0.2` or `--rules v0.3` for older decisions. The default JSON view stays `core.agent.v1`. Opt into `core.agent.v3` for mixed workspaces, per-root evidence, invariant verification and advisory checks. The broker retains public v1/v2 and negotiates `core.public.v3` per request.
- Reuse reviewed dependencies in isolated previews. Use `check --stats --preview-stats` for measurements or `--preview-cache off` for a cold preview. Passing paths do no extra candidate builds. Repeated arithmetic facts share a budget slot only while operand identities remain valid.
- `verify --mode invariant` tests declared properties without a mirror model. `l2_bindings` pins the adapter for suggestions. No fallback occurs after a protocol mismatch. `--advisory` changes the effective check exit only for explicitly approved exceptions. It cannot create a proof.

```sh
cargo core check --json --no-suggestions
cargo core check --json --schema core.agent.v2
```

Use the first command for fast feedback while editing. The second requests the optional v2 check view. It distinguishes resource cleanup (`insert`) from direct call replacements (`replace`) for `ALLOC` and `PANIC`. Declare [which calls serve the same purpose](docs/v0.3/M3.md) in the workspace manifest. Core S checks candidates in a temporary copy. Review their behavior before editing. Neither command changes the L1 verdict.

## Results and limits

[M4 batch H](https://github.com/mashengweiejian-hash/core-s/actions/runs/51308602999) tested candidate `6bb27ce` with explicit v0.4 rules before the release switch. Linux and Windows used GitHub Actions. Apple Silicon macOS ran locally. These are fixture results, not a performance guarantee for other projects.

| Measurement | Result |
|---|---|
| 144 shared cases on three hosts | 432/432 matched the independent expectations |
| Four rule sets on Linux and macOS | 4,016/4,016 regression checks and 42/42 versioned replay and rejection checks |
| Warm previews, one or two candidates | Median time fell 64.9%–85.6% versus v0.3.0 on the same host |
| Mixed workspace with L2 | Median time fell 55.4%–86.5% with reuse enabled versus disabled on the same candidate |
| Hand-maintained L2 adapter lines, three examples | 186 to 81, down 56.45%. Undeclared behavior still requires a reference model or separate tests. |

**Limits.** Fully cold single-candidate runs cost 6.91%–15.33% more while populating the pool, within the registered limit. The Mac monitor saw external compilation in 31/1,252 samples during the early cold and native-cache PASS phases. All samples were retained. Only GitHub Releases distributes source and prebuilt archives. No crates.io publication is included. Internal phase timing in `worker.rs` is deferred beyond 0.4.0.

[Architecture and boundaries](docs/architecture.md) · [CLI and protocol](docs/protocol.md) · [Build and test](docs/build.md) · [Changelog](CHANGELOG.md) · *Detailed guides are in Chinese.*

First-party code, documentation, and templates are available under your choice of [MIT](LICENSE-MIT) or [Apache-2.0](LICENSE-APACHE). The [22 locked third-party dependencies](docs/dependencies.csv) retain their own licenses.
