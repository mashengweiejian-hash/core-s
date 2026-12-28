# Core S

**English** · [简体中文](README.zh-CN.md) · [GitHub repository](https://github.com/mashengweiejian-hash/core-s) · [Stable release v0.8.0](https://github.com/mashengweiejian-hash/core-s/releases/tag/v0.8.0)

Core S is a Cargo subcommand for reviewing changes to Rust contracts. It checks annotated roots in a supported subset of Rust and reports where the evidence stops.

## Check contracts as you edit

**[Core S 0.8.0](docs/v0.8/RELEASE.md) defaults to `v0.8`.** Select `v0.1` through `v0.6` explicitly for earlier rules. `--rules v0.7` returns `BAD_RULES`.

- Check `no_std` libraries using `core` or restricted `core + alloc` on `aarch64-unknown-none` and `x86_64-unknown-none`. L1 covers declared library contracts. It makes no claim about boot, linking, multicore behavior or hardware correctness.
- Fixed arrays, RingBuffer fields and read-only iteration brought the fixed kernel sample to **32/40 (80%) decided** on each target, with 27 proved, five rejected and eight unknown. See the separate [80-row OS matrix](docs/v0.8/capabilities.md).
- CLI, diff, serve and LSP distinguish V/T/U/F. Externally reviewed `SpinLockGuard` and `IrqGuard` boundaries count as trusted (T). Only V counts towards the independent proof rate. A comparable V → T regression blocks the PR.

- Install [`core-s-0.8.0.vsix`](editors/vscode/README.md) and set `coreS.executable` in **User Settings** to the absolute path of your trusted `cargo-core` 0.8.0 outside the workspace. The extension starts no tools in Restricted Mode. After you trust a local folder, save to check it. Editing withdraws the previous result immediately.
- Follow a violation from a checked entry to the failing operation, then look up affected callers. The [language server](docs/v0.7/LSP.md) (`cargo core lsp`) uses the same checker as [`cargo core serve --stdio`](docs/v0.7/SESSION.md). [Reuse](docs/v0.7/REUSE.md) cuts repeated probes and Windows wrapper I/O while retaining a full `cargo check`.
- Use the [PR gate](docs/v0.7/PR_GATE.md) for committed changes. The [local read-only AI interface](docs/v0.7/READONLY.md) exposes authorized results from existing receipts without building, editing files or calling a model.

## Both checks pass. What disappeared?

An AI edit removes `no_alloc` from `write_page` and leaves `no_panic` intact. Both revisions pass `cargo core check --json`. Run `cargo core diff --base main` on the feature branch. The command exits **1** and shows which callers lost the guarantee.

```text
meter::write_page → meter::write_page  [verified → verified]
  regressions  NO_ALLOC_REMOVED
  base  meter::save → meter::store → meter::write_page
  head  meter::save → meter::store → meter::write_page
```

[Reproduce this terminal excerpt](docs/v0.5/diff.md#reproduce-a-loss-with-two-passing-roots) in a temporary Git repository. The comparison uses committed files only, from the named base to `HEAD` by default. Each revision supplies its own call paths. Use `--json` for local automation or `--pr` for a filtered Markdown summary. No comment is posted. L2 compares declarations and bindings only (`executed=false`). Run `verify` separately.

## Start with one library

1. [Install the CLI](#three-minute-quickstart), then run `cargo core doctor` for a read-only inventory. Suggested roots have no proof yet.
2. Run `cargo core init` to preview the manifest patch. Point `--sdk` at a reviewed `crates/core-contracts` directory if needed. After review, `cargo core init --apply` writes only the manifest. Repeating it yields no change. Add the contract yourself and review the lockfile. [Onboarding and protocol](docs/protocol.md)
3. Run `cargo core check --json` for static evidence. Use `--schema core.agent.v3` for a mixed workspace. Only run builds and adapters you trust. Core S provides no OS sandbox.

## Reproduce the evidence

With the locked dependencies cached, run this offline from the checkout.

```sh
cargo test --locked -p core-engine --test contracts
```

The [engine matrix](docs/v0.6/capabilities.md) matches **199/199 expected outcomes** across [127 independent fixtures](crates/core-engine/tests/fixtures/manifest.json). Each fixture runs under v0.6. The [other 72 evaluations](docs/v0.5/capabilities.md) preserve v0.4 and v0.5 behavior. Expected violations and `UNKNOWN` results count as matches. This test needs no installed CLI or Python.

### Who relies on a capacity check?

The [guarded `enqueue`](crates/core-engine/tests/fixtures/capacity/enqueue/input.rs) writes to a `Vec<u8>` through a generic function. `Buffer::put` returns early when the buffer is full, so the checked path satisfies `no_alloc` and `no_panic`. [Remove that guard](crates/core-engine/tests/fixtures/capacity/unguarded/input.rs) and even an empty vector with zero capacity can trigger growth. Core S reports `ALLOC` along `enqueue → emit::<Buffer> → Buffer::put → Vec::push`. When dynamic dispatch prevents a unique binding, the result is `UNKNOWN`.

- v0.6 also tracks enum fields, moves, implicit destruction, selected closures and lazy iterators. Floating-point analysis covers allocation and panic effects only. It gives no accuracy guarantee.
- Among [97 roots in eight public libraries](docs/v0.6/tables/m5-roots.csv), the expansion group had 92 unknowns. New proofs (34) and confirmed violations (6) resolved **40/92 (43.478%)**. Excluding two witnesses that require inconsistent internal fields leaves **38/92 (41.304%)**. These rates describe this fixed sample only.
- [RC #2](docs/v0.8/RELEASE.md) passed in one coordinated run on Linux, Windows and Apple Silicon macOS. Linux checked 3,048 historical cases, macOS sampled 24. Both ran 21 counterexamples and three binding checks. Shared Windows `reuse-concrete` P95 was 839.371 ms. The shared-host gates passed. A GitHub metadata read recovered after about 5.7 s.
- GitHub Releases distributes the CLI, source and VSIX. All five packages remain unpublished on crates.io.

## Three-minute quickstart

Use stable Rust, Cargo and a native linker to check projects. The demos use Python 3.11+. For a prebuilt CLI on **Linux x86_64 GNU**, **Windows x86_64 MSVC** or **Apple Silicon macOS**, enter the tagged checkout and run the last command with cargo-binstall installed.

```sh
git clone --branch v0.8.0 --depth 1 https://github.com/mashengweiejian-hash/core-s.git
cd core-s
cargo binstall --manifest-path crates/cargo-core/Cargo.toml --strategies crate-meta-data --no-confirm cargo-core
```

Use the checked-in manifest to select the GitHub asset. For manual integrity verification, see the [installer and checksum guide](docs/protocol.md). To build from source instead, run `cargo install --locked --path crates/cargo-core` from the checkout. Then try the demo.

```sh
cargo core --version
cargo fetch --locked --manifest-path examples/file-link/Cargo.toml
python3 -B scripts/e2e.py file-link
```

The last command injects the file-link defects described below, fixes them, and replays the counterexample in a temporary copy. It uses temporary files, file locks, and TCP loopback. Your checkout stays unchanged. For a smaller example that needs no loopback socket, run these commands from the repository root.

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
core-contracts = { path = "../core-s/crates/core-contracts", version = "=0.8.0" }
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

## Compatibility

Rules default to `v0.8`. Pin `--rules v0.1`, `v0.2`, `v0.3`, `v0.4` `v0.5` or `v0.6` when comparing earlier decisions. Recheck after a rule change. The five existing commands keep their default `core.agent.v1` JSON. See the [protocol](docs/protocol.md) for filtered views, `trusted_boundary`, invariant adapters, preview reuse and advisory checks.

[Architecture and boundaries](docs/architecture.md) · [CLI and protocol](docs/protocol.md) · [Build and test](docs/build.md) · [Changelog](CHANGELOG.md) · *Detailed guides are in Chinese.*

First-party code, documentation, and templates are available under your choice of [MIT](LICENSE-MIT) or [Apache-2.0](LICENSE-APACHE). The [22 locked third-party dependencies](docs/dependencies.csv) retain their own licenses.
