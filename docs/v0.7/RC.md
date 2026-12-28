# Core S v0.7 · RC #5 acceptance

**GO on 2026-12-28.** Linux, Windows and Apple Silicon macOS passed every required stage on one product commit, with one joint lock, in the same coordinated run. RC #1–#4 remain on HOLD. No earlier scores or partial reruns contributed to this decision.

## Candidate and release identities

| Input | Identity |
|---|---|
| Product | [43b0f639d1d86df85c711841afaffc0899b19bc3](https://github.com/mashengweiejian-hash/core-s/commit/43b0f639d1d86df85c711841afaffc0899b19bc3) |
| Product tree | `fa78e84c8682dde6ea175b5f8cc298f9a64a171e` |
| RC workflow | [67619e68af03b4c756fa859982c7455f158c329e](https://github.com/mashengweiejian-hash/core-s/commit/67619e68af03b4c756fa859982c7455f158c329e) |
| Joint lock SHA-256 | `7dbc0d85dbf9e006b785ffa3e4c732156638cd567dc1ac65e41cd4dc0e11912b` |
| Candidate VSIX SHA-256 | `575570371ef2f0d599983a2943f7b39c2f8014febe5d394c78691a97e944808f` |

[GitHub Actions run 52228426491](https://github.com/mashengweiejian-hash/core-s/actions/runs/52228426491) ran Linux and Windows on attempt 1. A local Mac participated under the same stop conditions. The six CI archives were downloaded again and verified against their digests and all 211 manifest entries.

The candidate still reported CLI and SDK version **0.6.0**. The **0.7.0 release** updates package versions, SDK identities and the VS Code client's required CLI version on top of the product commit. Both use **v0.6 proof rules**. The release excludes the temporary workflows. Use the [release checksum file](https://github.com/mashengweiejian-hash/core-s/releases/tag/v0.7.0) to verify the rebuilt VSIX. The identically named RC package expects the older CLI.

## Required results by host

| Check | Linux x86_64 GNU | Windows x86_64 MSVC | macOS ARM64 |
|---|---:|---:|---:|
| Cargo | 1.101.0 | 1.101.0 | 1.99.1 |
| Stages | 22/22 | 21/21 | 26/26 |
| Cross-rule `STALE` responses | 60/60 | 60/60 | 60/60 |
| Native suite | 35/35 | 35/35 | 35/35 |
| Installer rejection and rollback cases | 28/28 | 28/28 | 28/28 |
| Public roots in two clean directories | 97/97 | 97/97 | 97/97 |
| VS Code 1.151.1 stages / events / natural exits | 6 / 30 / 5 | 6 / 30 / 5 | 6 / 30 / 5 |
| Historical comparisons | 3,048 full | Unix only | 24 sampled |
| v0.4 counterexample checks | 21/21 | Unix only | 21/21 |
| v0.6 replay bindings | 3/3 | Unix only | 3/3 |

Under [§5 of the approved gates](GATES.md), Linux checked 2,528 outcomes under v0.1–v0.5, including 45 registered v0.5 differences, and [520 under explicit v0.6](../v0.6/history.json). macOS checked `PASS`, `REJECT`, `UNKNOWN` and `controls/59-forget.rs` under each of six rulesets. Both Unix hosts checked every replay case and binding. There were zero unregistered differences in the comparisons performed. The 24 Mac samples make no claim about the unsampled history. Linux also confirmed the argument-error response under all six rulesets after the RC #4 failure.

- **Compatibility.** Each host passed formatting, strict Clippy, workspace tests, five demos, five package consumers, standard and binstall installation, protocol and projection checks, and 11 groups of Git comparisons. Two rounds per host reproduced the [72-row matrix](../v0.5/capabilities.md) and the [199-row matrix](../v0.6/capabilities.md), which includes the 72 earlier cases. All 24 JSON and Markdown outputs matched byte for byte within their four groups.
- **Service and editor.** Each host checked 48 controlled races, three crash scenarios, 11 cold comparison cycles and 21 invalidation chains with 63 comparisons. Six trust scenarios recorded zero unauthorized actions. All three used the same RC VSIX. Removing the capacity guard withdrew old evidence before save. After save, the witness led from `enqueue` to `Vec::push`. Restoring the guard recovered proof. Dynamic dispatch kept `UNKNOWN` visible alongside a separate violation. No processes remained.
- **Collaboration and public projects.** Each host ran 24 PR cases and 64 combinations, six read-only states and 29 reads. [Eight public projects](PUBLIC.md) yielded 96 common roots with matching results. For the remaining `pkg-config` root, Linux and macOS each reproduced 30/30 environment cases, including eight panics. Windows retained `UNKNOWN`.

## Same-host service and CLI timings

Each cell below covers **40 paired single edits**, 20 AB and 20 BA, with an independent restore after each pair. In `reuse` the baseline A was the same candidate with reuse disabled. In `published` A was the released v0.6.0 CLI. B was the candidate service with reuse enabled. P50 and P95 are the 20th and 38th sorted values. No slow samples were dropped. Hosts and cells have separate denominators. All times are milliseconds.

| Host | Comparison | B P50 | B P95 | B faster than A | Paired P50 of B − A |
|---|---|---:|---:|---:|---:|
| Linux | reuse/starter | 87.680 | 92.782 | 40/40 | −55.627 |
| Linux | reuse/concrete | 87.651 | 92.723 | 40/40 | −55.675 |
| Linux | published/starter | 87.671 | 92.646 | 40/40 | −53.640 |
| Linux | published/concrete | 87.589 | 87.711 | 40/40 | −53.398 |
| Windows | reuse/starter | 341.691 | 380.292 | 40/40 | −94.939 |
| Windows | reuse/concrete | 348.473 | 384.799 | 39/40 | −96.719 |
| Windows | published/starter | 345.595 | 468.286 | 37/40 | −86.855 |
| Windows | published/concrete | 324.498 | 1,213.075 | 34/40 | −82.851 |
| macOS | reuse/starter | 215.434 | 237.183 | 40/40 | −107.938 |
| macOS | reuse/concrete | 217.719 | 230.431 | 40/40 | −107.200 |
| macOS | published/starter | 217.919 | 230.167 | 40/40 | −108.581 |
| macOS | published/concrete | 238.499 | 308.590 | 39/40 | −116.219 |

All hosts passed their [§4 limits](GATES.md). Each B sample retained two metadata calls and a complete `cargo check`. No extra preview compilation or pool creation was needed. The separate CLI comparison ran 36 pairs per host against v0.6.0 under the same rules. The unchanged-recheck median decreased for both examples on every host.

**Windows tail latency remains an open observation.** All four Windows medians met the 500 ms stretch goal. After subtracting Cargo check and metadata, the four medians ranged from 42.713 to 44.595 ms. On the shared runner, `published/concrete` P95 reached **1,213.075 ms**, above the 600 ms quiet-host reference. That reference was observational under the approved shared-runner criteria. Six service requests in this cell exceeded 600 ms, with a maximum of 2,232.653 ms. Two `published/starter` requests exceeded 600 ms, including a 3,390.435 ms maximum. The run did not isolate the causes inside `worker_other`.

## Optional goals with limited evidence

- G1 verified request merging and cancellation. The run did not separately establish that a burst of saves starts only one final follow-up check, or measure peak queue length and resident memory for that challenge.
- G3 recorded four save-to-diagnostic events per host. P50/P95 were 234.178/1,013.119 ms on Linux, 500/719 ms on Windows and 418.321/1,296.819 ms on macOS. P95 here is the maximum of four observations. No dedicated visual test established flicker-free behavior during rapid edits.
- G4 used an explicitly authorized CLI path. Automatic discovery received no credit.
- G5 checked the editor, read-only interface and PR gate separately. A single continuous handoff through all three was not scored. Research prototypes contributed no acceptance results.
