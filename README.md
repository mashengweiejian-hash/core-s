# Core S

**English** · [简体中文](README.zh-CN.md) · [GitHub repository](https://github.com/mashengweiejian-hash/core-s)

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
git clone https://github.com/mashengweiejian-hash/core-s.git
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
core-contracts = { path = "../core-s/crates/core-contracts", version = "=0.2.0" }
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

## Platforms and maintenance

The initial targets are macOS on Apple Silicon and Linux x86_64 GNU. The same revision passed [Ubuntu 26.04 on GitHub Actions](https://github.com/mashengweiejian-hash/core-s/actions/runs/50097517132/job/154460017121) and local tests on Apple Silicon. Each platform passed all four examples, including counterexample replay and 48,300 bounded verification attempts. The hosted macOS job was cancelled before testing. Native Windows support is planned.

On Linux, use [the wrapper fix](https://github.com/mashengweiejian-hash/core-s/commit/debb67faafecec6775c5804caf82bfd1fc6a425a) or a later revision on `main`. The original `v0.2.0` tag predates this fix. See the [CI workflow](.github/workflows/ci.yml) for the test steps. The verifier runs Cargo and project adapters. Use trusted projects or a separate restricted environment.

[Architecture and boundaries](docs/architecture.md) · [CLI and protocol](docs/protocol.md) · [Build and test](docs/build.md) · [Changelog](CHANGELOG.md) · *Detailed guides are in Chinese.*

First-party code, documentation, and templates are available under your choice of [MIT](LICENSE-MIT) or [Apache-2.0](LICENSE-APACHE). The [22 locked third-party dependencies](docs/dependencies.csv) retain their own licenses.
