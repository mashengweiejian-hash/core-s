# Core S v0.6 candidate evidence

**Decision on 2026-12-27 — GO under the approved separate-run procedure.** All three hosts used the same product commit, workflow revision and joint lock. They ran in separate sessions. The original RC #6 remains on **HOLD**. This decision covers the results on each host and makes no claim about continuous coordination across three simultaneous jobs.

## What the decision covers

| Identity | Frozen value |
|---|---|
| Product | [5041e354ed8892ce7279e23eb0e04e2fc6ad3803](https://github.com/mashengweiejian-hash/core-s/commit/5041e354ed8892ce7279e23eb0e04e2fc6ad3803) |
| Workflow | [353ebe718b3e41de0633b2e2dcc0050ab715e860](https://github.com/mashengweiejian-hash/core-s/commit/353ebe718b3e41de0633b2e2dcc0050ab715e860) |
| Joint lock SHA-256 | `b51cacb113f31133cb2166089e16d681f094174e26fd61d5038ee244def13a27` |

Linux and Windows completed [GitHub Actions run 52045005832](https://github.com/mashengweiejian-hash/core-s/actions/runs/52045005832) on the first attempt. Reviewers downloaded the six artifacts again, checked their SHA-256 digests and verified all 57 Linux and 41 Windows manifest entries. These six CI artifacts are candidate evidence.

The first Mac session ended while waiting for an idle machine, before the first scored test. The separate Apple Silicon session used the locked Mac binary and a clean directory. It ran all 22 stages once. No partial Mac results carried over. The external Mac harness recorded a single observation at each of 11 untimed checkpoints. It required three consecutive quiet readings before timing and enforced a 1,200-second wait limit.

The candidate CLI still reported version 0.5.0 and used explicit `--rules v0.6` for the new analysis. The 0.6.0 release changes the version, SDK identity and default rules on top of the product commit. Release packaging and installation have separate checks.

## Results by host

| Check | Linux x86_64 GNU | Windows x86_64 MSVC | macOS ARM64 |
|---|---:|---:|---:|
| Rust | 1.101.0 | 1.101.0 | 1.99.1 |
| Required stages | 18/18 | 14/14 | 22/22 |
| Cross-rule stale lookups | 60/60 | 60/60 | 60/60 |
| Native suite in the prescribed order | 35/35 | 35/35 | 35/35 |
| Installer rejection and rollback cases | 28/28 | 28/28 | 28/28 |
| Public roots in two clean directories | 97/97 | 97/97 | 97/97 |
| Historical results under v0.1–v0.5 | 2,528 | Unix only | 2,528 |
| Versioned replay and rejection cases | 21/21 | Unix only | 21/21 |
| Explicit v0.6 history | 520/520 | Unix only | 520/520 |

Each host checked formatting, strict Clippy, workspace tests, protocol and public projection behavior, seven existing and four additional Git comparisons, five examples, five package consumers and both native installation methods.

- **Matrices.** Two rounds per host matched the checked-in JSON and Markdown byte for byte. The four groups of six files cover the [original 72 outcomes](../v0.5/capabilities.md) and the [expanded 199 outcomes](capabilities.md). The latter combines those 72 rows with 127 v0.6 cases. Expected violations and `UNKNOWN` results are part of the matrix.
- **History.** The two Unix hosts checked 5,056 earlier-rule outcomes and 42 replay and rejection cases. Each host matched the 45 registered v0.5 differences. All 1,040 explicit v0.6 results matched the [frozen expectations](history.json), with three replay bindings per host and zero unregistered differences.

## What changed on the public sample

The [public table](tables/m5-roots.csv) covers 97 selected roots in eight projects. The 96 roots common to all hosts agreed after normalization. For the remaining `pkg-config` root, a non-Unicode environment value can reach a panic on Unix. Linux and macOS each reproduced all 30 expected outcomes in isolated child processes, including eight panics and 22 normal returns. Windows retained `UNKNOWN` for this case.

Of 93 roots in the extension sample, 92 were unknown under v0.5. The existing violation stays outside the numerator. Under v0.6, 34 gained independent proofs and six exposed confirmed violations, with no newly unknown roots. This resolves **40/92 (43.478%)**. The stricter count excludes two counterexamples that rely on inconsistent internal fields, leaving **38/92 (41.304%)**. Both meet the [revised thresholds](GATES.md). The remaining 52 roots are unknown. These rates describe this fixed sample only.

## Same-host costs

Each host compared the v0.5.0 release under v0.5 with its locked candidate under v0.6. Each project received nine pairs of unchanged rechecks and nine pairs after a single edit, alternating AB and BA. Each host contributed 36 pairs. Timings and denominators stayed separate.

| Host | Largest unchanged-recheck median increase | Starter edit median | Concrete edit median |
|---|---:|---:|---:|
| Linux | 0.59% | 157.27 ms | 156.82 ms |
| Windows | 0.52% | 628.53 ms | 625.79 ms |
| macOS | 5.49% | 316.67 ms | 324.20 ms |

All hosts met the required limit. No unchanged-recheck median rose by both more than 20% and more than 100 ms. Already-proved paths required zero extra compilations and zero preview pool creations. **Both Windows single-edit medians missed the optional 500 ms target.**

See the [reproduction guide](REPRODUCE.md) for the public matrix, Git comparisons and pinned projects.
