# Reviewing contract changes

Run from a library workspace in a Git checkout with its lockfile and local dependencies committed. Use Core S 0.5.0 on PATH. The default rules are `v0.5`. The head defaults to HEAD. Staged, unstaged and untracked edits do not participate.

```sh
cargo core diff --base main --rules v0.5
cargo core diff --base main --head HEAD --rules v0.5 --json
cargo core diff --base main --head HEAD --rules v0.5 --pr
```

This compares the two specified revisions directly. To review from the common ancestor, pass the result of `git merge-base main HEAD` as the base. Use the same repository-relative manifest on both sides, for example from the Core S checkout with both release revisions available.

```sh
cargo core diff --base 867d4cb --head b6955e5 --rules v0.5 --manifest-path examples/starter/Cargo.toml
```

These are real release revisions of the starter library. The Cargo version changes. The stable action `use_units` retains both static guarantees. The comparison inspects the adapter declaration and test tree. It runs no L2 tests.

## Reproduce a loss with two passing roots

With the dependencies cached as in the [fast gate](../../scripts/fast_ci.py), use a local build of the command. On Windows put the debug directory on PATH in your shell.

```sh
cargo build --locked -p cargo-core
PATH="$PWD/target/debug:$PATH" python3 scripts/check_diff.py --demo
```

The [demo](../../scripts/check_diff.py) creates a temporary Git repository, records both revisions, then places a deliberately invalid uncommitted edit in the working copy. The committed function still returns its argument. Only the `no_alloc` declaration disappears. Both revisions are independently verified within their own contracts. The diff must exit 1, including these lines.

```text
meter::write_page → meter::write_page  [verified → verified]
  regressions  NO_ALLOC_REMOVED
  base  meter::save → meter::store → meter::write_page
  head  meter::save → meter::store → meter::write_page
```

Omit `--demo` for the command-level cases, including a real approved provider in an isolated test account. The harness asserts the expected exit codes and returns zero on success. Run `cargo test --locked -p cargo-core diff::` for graph, declaration, evidence and pairing controls.

## Reading core.diff.v1

* Local terminal output and `--json` show full commit IDs and the independent snapshot IDs. JSON also has actual Cargo IDs, signatures, per-side coverage, enabled features, locks, diagnostics and trust sources. These contain local information. Keep raw output private.
* Each record carries `before`, `after`, `match`, `regressions`, `additions`, `review` and `impact`. An unmarked surviving function has a null declaration. A missing counterpart has a null side. A unique action within one manifest, logical package and target takes precedence over an exact symbol and signature. No fuzzy matches. A rename without an ID leaves the old name unmatched and lists the new name separately.
* A declaration records effects, consumption and postconditions. Reordering is harmless. Unrelated predicate rewrites require review. L1 results distinguish independent proofs, conditional evidence, unknowns and violations. Trust identity includes the approval digest. The behavior section records availability and declared mode only. `executed` is always false. Changed adapter bodies without a demonstrated loss require review. Use strict verify separately.
* Witnesses run from caller to entry. Each side independently searches its reverse graph. A null witness means no observed path on that side. Check `graph_complete` before interpreting absence. A caller in the impact set need not violate its own contract.
* Exit precedence is 3 for an execution or protocol fault, 1 for a confirmed regression even alongside uncertainty, 2 for incomplete or incomparable evidence alone, and 0 for a complete comparison without a regression. A clean diff is relative to the chosen baseline. Run strict check separately for existing violations. Advisory waivers and stored proofs are never consulted.

## Isolation and sharing

The CLI exports regular Git blobs into two fresh private directories, checks each with frozen Cargo and the same host policy, then revalidates both snapshots. Unavailable revisions, redirected source trees, submodules, dependencies outside the export, toolchain overrides, unsupported Cargo configuration, missing build approvals and incomplete inventories can prevent comparison. Pin the toolchain externally and prepare the offline dependency cache. The build policy still applies. Approved build code runs with the user's privileges. This command does not supply an OS sandbox.

`--pr` produces a local Markdown summary. Without an external allowlist it gives only the verdict. Set `CORE_PUBLIC_POLICY` to an absolute operator-controlled file outside the checkout for named changes. Use the same policy as the v3 broker. Set `CORE_AGENT_SCHEMA=core.diff.v1` to call `agent.py diff --base main --rules v0.5`. Both public projections omit hashes, private paths, raw diagnostics, hidden counts and witness paths. They never send a PR or a comment.
