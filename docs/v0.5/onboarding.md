# First host-library check

These development commands require `--rules v0.5`. They use `core.agent.v3` and
accept an explicit `--schema core.agent.v3`. Use `--json` for a local report.
The default rule for existing commands remains v0.4.

Run the CLI from a trusted toolchain. For an unreviewed checkout, invoke the
installed `cargo-core` binary directly with `--manifest-path` from a trusted
directory. Starting Cargo or rustup in a project can itself load local
configuration or a toolchain override.

```sh
cargo core doctor --rules v0.5
cargo core init --rules v0.5
# Read the appended table, SDK location, proposed function and clauses first.
cargo core init --rules v0.5 --apply
# Add the chosen attribute yourself. Review build inputs before running Cargo.
cargo generate-lockfile --offline
cargo core check --rules v0.5 --schema core.agent.v3 --json
```

- For an existing lockfile, update it using the project's dependency policy
  and inspect its diff. The generation example above assumes a fresh package.
- Point `--sdk` at the source directory of `core-contracts` alongside
  `core-spec` if the pair is not installed under `crates/` next to the CLI
  or one of its first few parent directories. The CLI checks both source
  identities. Keep this pair on the same volume as the project. Cross-volume
  paths are rejected to keep absolute paths out of manifests. Source identity
  alone grants no build approval.
- Pass `--manifest-path member/Cargo.toml` to select a library. A virtual
  workspace lists explicit members. Globs and inherited or overridden SDK
  dependencies require manual review. No inferred package selection for writes.
- `doctor` and the preview read files without launching cargo metadata,
  rustc, macros, or build scripts. They report host and toolchain hints,
  default feature estimates, visible declarations and obstacles. They never
  resolve or approve the full dependency graph. Macro expansions and dynamic
  build inputs can change the result of a later strict check.
- Exit 0 means a completed inventory, preview, apply or unchanged configuration.
  Check `blockers` and each entry's `obstacle`. An estimate has `certified: 0`.
  Exit 2 blocks an unsupported operation or write. Invalid options exit 3.
  These local reports may contain private identifiers. Keep them out of public logs.
- To bind an approval to a specific preview, pass its JSON `plan_sha256` to
  `init --apply --expect` with the same arguments. An exclusive file lock and
  a same-directory reservation serialize initializers. The CLI syncs the
  temporary copy, checks both manifests and the SDK again, then applies it
  by rename. Close concurrent editors during apply. A writer ignoring locks
  can race the final check. An uncatchable kill before rename can leave
  `.core-init.pending`. Inspect it manually after confirming no writer is active.
  The CLI never overwrites a pending reservation, writes Rust source, prepares
  lockfiles or adds trust declarations.

## Pinned public example

Use the ordinary [Rust Book adder library](https://github.com/rust-lang/book/tree/0dc9b6b273e51160f839868c1b8287a4e4221cec/listings/ch11-writing-automated-tests/listing-11-01).
This small teaching example isolates onboarding and arithmetic diagnostics.
It does not measure coverage on a production application.

From this repository on a Unix host with cached dependencies, obtain the
two upstream files in a fresh directory and verify their hashes.

```sh
set -eu
cargo build --locked --offline -p cargo-core
export PATH="$PWD/target/debug:$PATH"
base=https://raw.githubusercontent.com/rust-lang/book/0dc9b6b273e51160f839868c1b8287a4e4221cec/listings/ch11-writing-automated-tests/listing-11-01
cd "$(mktemp -d)"
mkdir src
for f in Cargo.toml src/lib.rs; do curl -fsSL "$base/$f" -o "$f"; done
shasum -a 256 -c <<'SUMS'
289992f17834f571762816d3cb84fcb9bd5247c1d864d8f021410241d94d224d  Cargo.toml
c04c976b49d9540ebad87db788a0887ce2806ffef3f1ea64736bb845e6c7568b  src/lib.rs
SUMS
cargo core doctor --rules v0.5
cargo core init --rules v0.5
```

Review the proposal. Apply it and add only
`#[core_contracts::contract(no_panic)]` above `pub fn add` yourself. Follow the
lockfile and strict check steps above. With the original function body,
`u64::MAX + 1` exceeds the range of `u64`. Expect `REJECT` with
`PANIC / OVERFLOW` and exit 1. The upstream test checks only a small sum.
