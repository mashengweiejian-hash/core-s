# Core S · Engine L1 capability matrix

18 independent cases · 36 rule evaluations · 0 mismatches · 0 skipped. [Configuration](../../crates/core-engine/tests/fixtures/manifest.json) · [JSON with paths](capabilities.json)

UNKNOWN means insufficient evidence. Match compares the observed result with a reviewed expectation. No Cargo binding, platform, L2 or internal path counts are included.

| Input | Rules | Status | Diagnostic | Reason | Expected | Match |
|---|---|---|---|---|---|---|
| [allocation/box](../../crates/core-engine/tests/fixtures/allocation/box/input.rs) | v0.4 | REJECT | ALLOC | EXPLICIT_HEAP_REQUEST | [expected](../../crates/core-engine/tests/fixtures/allocation/box/expected.json) | true |
| [allocation/box](../../crates/core-engine/tests/fixtures/allocation/box/input.rs) | v0.5 | REJECT | ALLOC | EXPLICIT_HEAP_REQUEST | [expected](../../crates/core-engine/tests/fixtures/allocation/box/expected.json) | true |
| [allocation/local](../../crates/core-engine/tests/fixtures/allocation/local/input.rs) | v0.4 | PASS |  |  | [expected](../../crates/core-engine/tests/fixtures/allocation/local/expected.json) | true |
| [allocation/local](../../crates/core-engine/tests/fixtures/allocation/local/input.rs) | v0.5 | PASS |  |  | [expected](../../crates/core-engine/tests/fixtures/allocation/local/expected.json) | true |
| [allocation/vector](../../crates/core-engine/tests/fixtures/allocation/vector/input.rs) | v0.4 | UNKNOWN | UNKNOWN | UNSUPPORTED_EXPRESSION | [expected](../../crates/core-engine/tests/fixtures/allocation/vector/expected.json) | true |
| [allocation/vector](../../crates/core-engine/tests/fixtures/allocation/vector/input.rs) | v0.5 | UNKNOWN | UNKNOWN | UNSUPPORTED_EXPRESSION | [expected](../../crates/core-engine/tests/fixtures/allocation/vector/expected.json) | true |
| [arithmetic/guard](../../crates/core-engine/tests/fixtures/arithmetic/guard/input.rs) | v0.4 | PASS |  |  | [expected](../../crates/core-engine/tests/fixtures/arithmetic/guard/expected.json) | true |
| [arithmetic/guard](../../crates/core-engine/tests/fixtures/arithmetic/guard/input.rs) | v0.5 | PASS |  |  | [expected](../../crates/core-engine/tests/fixtures/arithmetic/guard/expected.json) | true |
| [arithmetic/overflow](../../crates/core-engine/tests/fixtures/arithmetic/overflow/input.rs) | v0.4 | REJECT | PANIC | OVERFLOW | [expected](../../crates/core-engine/tests/fixtures/arithmetic/overflow/expected.json) | true |
| [arithmetic/overflow](../../crates/core-engine/tests/fixtures/arithmetic/overflow/input.rs) | v0.5 | REJECT | PANIC | OVERFLOW | [expected](../../crates/core-engine/tests/fixtures/arithmetic/overflow/expected.json) | true |
| [arithmetic/shift](../../crates/core-engine/tests/fixtures/arithmetic/shift/input.rs) | v0.4 | UNKNOWN | UNKNOWN | UNMODELED_ARITHMETIC | [expected](../../crates/core-engine/tests/fixtures/arithmetic/shift/expected.json) | true |
| [arithmetic/shift](../../crates/core-engine/tests/fixtures/arithmetic/shift/input.rs) | v0.5 | UNKNOWN | UNKNOWN | UNMODELED_ARITHMETIC | [expected](../../crates/core-engine/tests/fixtures/arithmetic/shift/expected.json) | true |
| [control/early-return](../../crates/core-engine/tests/fixtures/control/early-return/input.rs) | v0.4 | PASS |  |  | [expected](../../crates/core-engine/tests/fixtures/control/early-return/expected.json) | true |
| [control/early-return](../../crates/core-engine/tests/fixtures/control/early-return/input.rs) | v0.5 | PASS |  |  | [expected](../../crates/core-engine/tests/fixtures/control/early-return/expected.json) | true |
| [control/loop](../../crates/core-engine/tests/fixtures/control/loop/input.rs) | v0.4 | UNKNOWN | UNKNOWN | UNSUPPORTED_EXPRESSION | [expected](../../crates/core-engine/tests/fixtures/control/loop/expected.json) | true |
| [control/loop](../../crates/core-engine/tests/fixtures/control/loop/input.rs) | v0.5 | UNKNOWN | UNKNOWN | UNSUPPORTED_EXPRESSION | [expected](../../crates/core-engine/tests/fixtures/control/loop/expected.json) | true |
| [control/wrong-exit](../../crates/core-engine/tests/fixtures/control/wrong-exit/input.rs) | v0.4 | REJECT | PANIC | EXPLICIT_PANIC | [expected](../../crates/core-engine/tests/fixtures/control/wrong-exit/expected.json) | true |
| [control/wrong-exit](../../crates/core-engine/tests/fixtures/control/wrong-exit/input.rs) | v0.5 | REJECT | PANIC | EXPLICIT_PANIC | [expected](../../crates/core-engine/tests/fixtures/control/wrong-exit/expected.json) | true |
| [panic/dead](../../crates/core-engine/tests/fixtures/panic/dead/input.rs) | v0.4 | PASS |  |  | [expected](../../crates/core-engine/tests/fixtures/panic/dead/expected.json) | true |
| [panic/dead](../../crates/core-engine/tests/fixtures/panic/dead/input.rs) | v0.5 | PASS |  |  | [expected](../../crates/core-engine/tests/fixtures/panic/dead/expected.json) | true |
| [panic/message](../../crates/core-engine/tests/fixtures/panic/message/input.rs) | v0.4 | UNKNOWN | UNKNOWN | UNSUPPORTED_STATEMENT | [expected](../../crates/core-engine/tests/fixtures/panic/message/expected.json) | true |
| [panic/message](../../crates/core-engine/tests/fixtures/panic/message/input.rs) | v0.5 | UNKNOWN | UNKNOWN | UNSUPPORTED_STATEMENT | [expected](../../crates/core-engine/tests/fixtures/panic/message/expected.json) | true |
| [panic/reachable](../../crates/core-engine/tests/fixtures/panic/reachable/input.rs) | v0.4 | REJECT | PANIC | EXPLICIT_PANIC | [expected](../../crates/core-engine/tests/fixtures/panic/reachable/expected.json) | true |
| [panic/reachable](../../crates/core-engine/tests/fixtures/panic/reachable/input.rs) | v0.5 | REJECT | PANIC | EXPLICIT_PANIC | [expected](../../crates/core-engine/tests/fixtures/panic/reachable/expected.json) | true |
| [propagation/deep-box](../../crates/core-engine/tests/fixtures/propagation/deep-box/input.rs) | v0.4 | REJECT | ALLOC | EXPLICIT_HEAP_REQUEST | [expected](../../crates/core-engine/tests/fixtures/propagation/deep-box/expected.json) | true |
| [propagation/deep-box](../../crates/core-engine/tests/fixtures/propagation/deep-box/input.rs) | v0.5 | REJECT | ALLOC | EXPLICIT_HEAP_REQUEST | [expected](../../crates/core-engine/tests/fixtures/propagation/deep-box/expected.json) | true |
| [propagation/forward](../../crates/core-engine/tests/fixtures/propagation/forward/input.rs) | v0.4 | PASS |  |  | [expected](../../crates/core-engine/tests/fixtures/propagation/forward/expected.json) | true |
| [propagation/forward](../../crates/core-engine/tests/fixtures/propagation/forward/input.rs) | v0.5 | PASS |  |  | [expected](../../crates/core-engine/tests/fixtures/propagation/forward/expected.json) | true |
| [propagation/generic](../../crates/core-engine/tests/fixtures/propagation/generic/input.rs) | v0.4 | UNKNOWN | UNKNOWN | UNSUPPORTED_SIGNATURE | [expected](../../crates/core-engine/tests/fixtures/propagation/generic/expected.json) | true |
| [propagation/generic](../../crates/core-engine/tests/fixtures/propagation/generic/input.rs) | v0.5 | UNKNOWN | UNKNOWN | UNSUPPORTED_SIGNATURE | [expected](../../crates/core-engine/tests/fixtures/propagation/generic/expected.json) | true |
| [resource/abandon](../../crates/core-engine/tests/fixtures/resource/abandon/input.rs) | v0.4 | REJECT | MUST_EXIT | UNPAID_AT_DROP | [expected](../../crates/core-engine/tests/fixtures/resource/abandon/expected.json) | true |
| [resource/abandon](../../crates/core-engine/tests/fixtures/resource/abandon/input.rs) | v0.5 | REJECT | MUST_EXIT | UNPAID_AT_DROP | [expected](../../crates/core-engine/tests/fixtures/resource/abandon/expected.json) | true |
| [resource/container](../../crates/core-engine/tests/fixtures/resource/container/input.rs) | v0.4 | UNKNOWN | UNKNOWN | RESOURCE_CONTAINER | [expected](../../crates/core-engine/tests/fixtures/resource/container/expected.json) | true |
| [resource/container](../../crates/core-engine/tests/fixtures/resource/container/input.rs) | v0.5 | UNKNOWN | UNKNOWN | RESOURCE_CONTAINER | [expected](../../crates/core-engine/tests/fixtures/resource/container/expected.json) | true |
| [resource/release](../../crates/core-engine/tests/fixtures/resource/release/input.rs) | v0.4 | PASS |  |  | [expected](../../crates/core-engine/tests/fixtures/resource/release/expected.json) | true |
| [resource/release](../../crates/core-engine/tests/fixtures/resource/release/input.rs) | v0.5 | PASS |  |  | [expected](../../crates/core-engine/tests/fixtures/resource/release/expected.json) | true |
