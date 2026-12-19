# Core S

**English** · [简体中文](README.zh-CN.md) · [GitHub repository](https://github.com/mashengweiejian-hash/core-s) · [Stable release v0.3.0](https://github.com/mashengweiejian-hash/core-s/releases/tag/v0.3.0)

Core S helps Rust developers and AI coding agents find leaked resources, hidden allocations, and paths that can panic. It checks contracts along control-flow paths in a restricted subset of Rust and shrinks behavioral failures into short, replayable sequences. Run it with `cargo core` alongside your existing `cargo test` workflow.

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

You'll need Git, a recent stable Rust toolchain with Cargo, a native linker, and Python 3.10+ for the demos and agent scripts. Install from source. The five internal packages are currently available from this repository only. Initial build time depends on your machine and network.

```sh
git clone --branch v0.3.0 --depth 1 https://github.com/mashengweiejian-hash/core-s.git
cd core-s
cargo install --locked --path crates/cargo-core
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
core-contracts = { path = "../core-s/crates/core-contracts", version = "=0.3.0" }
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

The examples have 23 checked roots. File and network I/O, surrounding CLIs, reference models, and unannotated functions do not automatically receive the same guarantees.

| Experiment | Observation | Limits |
|---|---|---|
| Step 08 · Multi-round maintenance | Core S completed 1/3 chains across all three rounds. Rust alone and Rust with enhanced tests each completed 0/3. | All three chains came from one project. This sample cannot establish a general win rate. |
| Step 10 · Paired operation suggestions | Both arms delivered 8/8 resource tasks. The arm with suggestions used 49.63% fewer reasoning tokens and cost 44.65% less. Both passed all 4 duplicate-event traps. | Costs differed by 25.09% on identical negative-control inputs, above the 15% noise threshold. Stable causal savings remain unproven. |

See the [study design and preregistered decisions](docs/evidence.md). These observations come from frozen research builds. Release compatibility is tested separately.

## Choosing a check mode

The default rules are **`v0.3`**. Use `--rules v0.1` or `--rules v0.2` to reproduce older decisions. Keep the same rule version across a check, query, verification and replay. The JSON schema still defaults to `core.agent.v1`.

```sh
cargo core check --json --no-suggestions
cargo core check --json --schema core.agent.v2
```

Use the first command for fast feedback while editing. The second requests the optional v2 check view. It distinguishes resource cleanup (`insert`) from direct call replacements (`replace`) for `ALLOC` and `PANIC`. Declare [which calls serve the same purpose](docs/v0.3/M3.md) in the workspace manifest. Core S checks candidates in a temporary copy. Review their behavior before editing. Neither command changes the L1 verdict.

## Platforms and release evidence

Core S runs on Linux x86_64 GNU, macOS on Apple Silicon and native Windows x86_64 MSVC. Windows needs the MSVC build tools and no WSL or administrator privileges. Use `python` in place of `python3` if needed. The [CI workflow](.github/workflows/ci.yml) checks the four workspaces, including 48,300 bounded attempts per rule set. Cargo and test adapters execute project code. Use a trusted workspace or a restricted environment.

The [locked M4 evaluation](https://github.com/mashengweiejian-hash/core-s/blob/95da66d190ceff19b4d81a43076e5b021f0a027a/docs/v0.3/m4/REPORT.md) tested commit `679ddb2` with explicit `--rules v0.3` before the release switch. Linux and Windows ran on GitHub Actions. macOS ran locally on Apple Silicon.

| Measurement | Observation |
|---|---|
| Shared holdout | **102/102 on each platform** across 8 native, 70 semantic and 24 operation cases. All platforms used the same cases. |
| Semantic decisions | `UNKNOWN` fell from 66 to 14 out of 70, a **78.79%** net reduction versus v0.2. One previously passing case became unknown. |
| Application code | L1 certified unchanged bodies of `transfer::has_separator`, `wallet::top_up` and `wallet::net` in annotated copies. Independent references checked their behavior. |
| Regression | No drift across 1,473 primary G2 checks on each Unix host. Windows ran the applicable suite. |
| Warm passing checks | Median latency rose **0.8% to 5.1%** across two batches per host. Linux and macOS used v0.2.1 as the baseline. Windows used M1 (`362fda9 --rules v0.2`) because v0.2.1 could not validate the SDK path there. |

Two limits matter in daily use. Warm checks with one or two resource candidates took **about 3–7 seconds** at the median due to isolated rebuilds. Prefer `--no-suggestions` for frequent checks. Safe build reuse is a priority. Repeated dynamic arithmetic on a single path can exhaust `DYNAMIC_LIMIT` and return `UNKNOWN` even for safe code.

[Architecture and boundaries](docs/architecture.md) · [CLI and protocol](docs/protocol.md) · [Build and test](docs/build.md) · [Changelog](CHANGELOG.md) · *Detailed guides are in Chinese.*

First-party code, documentation, and templates are available under your choice of [MIT](LICENSE-MIT) or [Apache-2.0](LICENSE-APACHE). The [22 locked third-party dependencies](docs/dependencies.csv) retain their own licenses.
