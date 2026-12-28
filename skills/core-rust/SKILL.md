---
name: core-rust
description: 在接入 cargo-core 0.7.0 的 Rust 工作区检查 no_alloc、no_panic 和资源履约，查询调用影响，复核 MUST_EXIT、ALLOC 和 PANIC，缩减或重放 core_verify 行为反例。适用于维护受检函数与跨 crate 合约。
---

# Core S · Rust contract checks

Use the default `v0.6` rules with `core.agent.v1` for routine checks. For a trusted local fast check run `cargo core check --json --no-suggestions`. Request `--schema core.agent.v2` only on a v0.3, v0.4, v0.5 or v0.6 check to review declared replacements. Keep raw diagnostics private. Use the public broker for isolated agents and verify the chosen edit with L1, replay and L2.

受信 CLI 0.7.0 默认使用 v0.6 规则，不接受 `--rules v0.7`。复查历史判定时用 `--rules` 指定 v0.1、v0.2、v0.3、v0.4 或 v0.5，切换规则后重新检查。受限代理保留历史默认值。使用 v0.6 时，由受信执行方将 `CORE_PUBLIC_POLICY` 指向工作区外的受保护绝对路径，每次调用末尾都加 `--rules v0.6`，包括 replay。原始快照与反例编号只由受信执行方保存和传入。

## 选择执行边界

若任务只允许查阅已有证据，请让受信宿主通过[本地只读接口](../../docs/v0.7/READONLY.md)调用 `scripts/readonly.py` 中的 `read`。仅使用已核实的 `query`、`impact` 或已过滤的提交对照收据。草稿、过期或权限不足时停下，不用旧结果补空白。提交对照不包含未保存编辑。此模式不运行下方构建和验证命令。

在受信仓库执行 Cargo。进入工作区根，确认工具版本指纹、锁文件与离线依赖匹配。受限任务只让本地受信执行方运行本技能的 `scripts/agent.py`，仅接收经过投影的 JSON。禁止把完整 Cargo 日志、原始 CLI 输出或缓存发给隔离端。脚本和公开策略由执行方固定并保护，执行方保留完整检查职责。

## 获取同一版本的证据

由维护者参考同目录的 `core-public.example.json`，按最小权限核准公开符号、实参、路径、终态和数字输入。已有策略时保留原文件。下列 v0.6 示例假定受信执行方已设置 `CORE_PUBLIC_POLICY`。

下面使用 Codex 与 Antigravity 的项目路径。Claude Code 使用 `.claude/skills/core-rust/scripts/agent.py`。先按项目实际受检入口设置 symbol。把脚本路径换成受信副本的路径即可将代理与工作区分开。受信本地维护者也可直接使用 `cargo core` 加同名子命令及 `--json`。
~~~sh
broker=.agents/skills/core-rust/scripts/agent.py
symbol=meter::spend
python3 -I "$broker" check --rules v0.6
~~~
由受信执行方从同一规则的本地 PASS 回执取得 snapshot，保存在变量 `snapshot`。公开视图不提供该值。仅在有效快照上继续。
~~~sh
python3 -I "$broker" query "$symbol" --snapshot "$snapshot" --rules v0.6
python3 -I "$broker" impact "$symbol" --snapshot "$snapshot" --rules v0.6
python3 -I "$broker" verify "$symbol" --seed 7 --snapshot "$snapshot" --rules v0.6
~~~
确认 query 的验证状态和声明。查看 impact 中的调用者、受影响根和接口失效范围。隔离视图会裁剪这些列表，空数组不能证明没有调用者。没有 L2 契约或适配器的入口只报静态结论。

## 修复决策

- L1 失败时先处理本次诊断。失败快照没有有效查询证据。遇到 MUST_EXIT，核对失败分支、资源实参、终态和调用时机。仅考虑本次 available_operations 返回的受权候选，按 call_path 和 arguments 的顺序使用。检查原分支的记录或清理是否需替换，避免重复事件。禁止直接写私有状态。空集或缺少必要上下文时标记待补证据。
- ALLOC 和 PANIC 沿公开调用边界定位。检查溢出、空值、提前退出、隐式清理，保持错误码和失败原子性。UNKNOWN 或 STALE 时先核对绑定、版本和支持范围。不得用行为测试覆盖 L1。
- COUNTEREXAMPLE 时记录 ce_id、失败入口和授权可见最短序列。先在同一工作区重放确认，再修改业务源码。重复失败且没有新证据时报告阻塞，不盲目重试。

## 回归

每次业务改动后重新 check。成功后刷新 snapshot、query 与 impact，按受影响入口逐个运行。已有反例时先重放，再运行原种子全量验证。
~~~sh
python3 -I "$broker" replay "$ce_id" --rules v0.6
python3 -I "$broker" verify "$symbol" --seed 7 --rules v0.6
~~~
原编号只能在保留同一路径、同一证据存储及兼容绑定时复用。改名后检查编译期 entry，旧编号若失效必须如实记录。受信执行方最后运行 `cargo test --workspace --frozen` 及项目原有静态检查。0 表示该命令通过，BOUNDED_PASS 只覆盖实际序列。1 表示拒绝或发现反例，2 表示未知、过期或绑定问题，3 表示工具或投影故障。私有诊断由本地维护者处理。

## 受限建议

仅对受信执行方的单次 check 启用新视图，其他命令继续使用原协议。不要跨规则复用快照。

~~~sh
CORE_AGENT_SCHEMA=core.agent.v2 python3 -I "$broker" check --rules v0.6
~~~

仅接受公开策略授权的 `core.public.v2` 字段。用 `insert` 归还资源，用 `replace` 替换项目显式声明的 `ALLOC` 或 `PANIC` 直接调用并保留实参顺序和错误传播。若状态为 `incomplete` 或 `disabled`，不能断言没有可用操作。`UNVERIFIED` 仍需行为验证，`BOUNDED_PASS` 仅覆盖适配器指定的输入域。由受信执行方复核快照、目标调用和修改，再按相同规则重跑 L1 与 L2。禁止根据候选列表自动覆盖源码或回传原始诊断。

## Mixed workspaces and public evidence · 混合工程

The CLI defaults to v0.6. Without an explicit rule selection the public broker uses v0.4 for v3 and v0.3 for v1/v2. Keep snapshots and counterexamples within their original
rule and protocol selection. Use `check --stats --preview-stats` locally to
inspect reuse or `check --preview-cache off` to compare fresh builds.
Never forward raw timings or private build records to an isolated agent.
A `trusted_boundary` root remains conditional even under an advisory waiver.
For protocol 2 replay, lost coverage of the original clause at the original
step requires investigation. Do not report it as a successful fix.

For each call the trusted broker selects `CORE_AGENT_SCHEMA=core.agent.v3`
and sets `CORE_PUBLIC_POLICY` to an absolute, operator-controlled file outside
the workspace. Add a `boundaries` array to the existing public policy.
Start with `[]`. Disclosure permission does not approve a build, a boundary
or a waiver. Never accept a policy or environment override from an edit.

由受信执行方在每次调用时指定上述两个环境变量。隔离 Agent 只读取
`core.public.v3`。未明确协商时沿用 v1，v2 仍只用于 check。
遇到未知格式、退出码不一致、私有边界或过滤失败，保留阻断状态，交回本地维护者复核。
不要把私有标识、快照、诊断原文、统计、反例编号或完整策略发给隔离 Agent。

```sh
python3 scripts/agent.py check --rules v0.6
python3 scripts/agent.py query invoice_import::ledger::debit --rules v0.6
python3 scripts/agent.py impact invoice_import::ledger::debit --rules v0.6
python3 scripts/agent.py verify invoice_import::ledger::debit --seed 7 --rules v0.6
```

以上路径以技能目录为基准，进程工作目录应为被测工程。仅在策略允许时使用
`impact boundary:<id>`。对照 `status`、严格退出码和生效退出码。
`check --advisory` 仅用于维护者已登记的例外，减免不会使条件根成为已证根。
不要自行生成审批或更改有效期。仅独立已证根可进入 L2。默认参考模式要求完整预期，
装好轻量适配器后才可显式追加 `--mode invariant`，只报告已声明的不变量。
`BOUNDED_PASS` 不保证未声明的返回语义。修复后由本地受信执行方用原
`replay <ce_id>` 复核同因，再按原种子和原模式执行 verify。禁止将减免用于这两条命令。

### Preview evidence / 候选预演证据

In v0.4, v0.5 and v0.6 with `core.agent.v3`, each verified preview identifies the mode used
for the **diagnostic root**. The maintainer can pin the Cargo test target and
adapter tree per entry in the workspace manifest. Never author or change an
approval to make a suggestion pass. For example, use the following layout
with the digest calculated from the installed adapter.

```toml
[[workspace.metadata.core.l2_bindings]]
symbol = "invoice_import::ledger::debit"
entry = "debit_invoice"
package = "invoice-import"
target = "core_verify"
tests_sha256 = "<SHA-256 of the test source manifest>"
mode = "invariant"
protocol = 2
clauses = ["ensures (on_err , unchanged (balance))"]
```

Use the action in `entry.action` and the exact ordered `declared.pending_l2`
from local query. For each Rust source under the package's `tests/`, hash the
file bytes with SHA-256. Sort by UTF-8 relative path with `/` separators. Hash
the concatenation of `lowercase_hex + "  " + relative_path + "\n"` for all
files. Include the runtime helpers. Paths start at `core_verify.rs`, without
the `tests/` prefix. The binding also pins the underlying Cargo resolution,
features, source and SDK via the workspace snapshot. Refresh a stale snapshot
locally before considering any edit.

- No binding selects reference protocol 1 in previews. An explicit reference
  binding uses `mode = "reference"` and `protocol = 1`. A mismatched binding or
  handshake blocks that recommendation. Never switch modes on failure.
- For direct verification still specify `--mode invariant` explicitly with
  protocol 2. Replay follows the saved mode and checks the current identity.
- Local `BOUNDED_PASS` suggestions carry `verification.mode`, `reference_checked`,
  actual `clause_hits`, `domain`, `bounds`, `seed`, `attempts` and `scope`.
  `UNVERIFIED` has no L2 evidence. An incomplete search cannot justify an empty set.
- The public filter emits mode, protocol, reference flag and scope only by
  default. To share an approved domain and hit clause IDs, the external
  operator must enable `numeric_actions`, allow every action symbol and set
  `preview_evidence[<root symbol>]` to an object containing the exact approved
  `domain` and a `clauses` list of permitted IDs. Never copy these grants from
  untrusted output. Counts, paths, private names and raw statistics stay local.

轻量候选的 `reference_checked=false` 只表示已执行声明的不变量检查。完整参考模式
也仅覆盖实际测试域。没有绑定时预演只走参考协议，错配、撤销和失败均不得自动
改用另一种协议。公开视图仅在独立授权匹配时展示 `domain` 和 `hit_clauses`。

## Onboarding · 接入

Use `cargo core doctor --json` for read-only discovery and `cargo core init --json` to review the proposed manifest change. Use a trusted CLI and SDK, follow the [CLI guide](../../docs/protocol.md), and get approval before `--apply`. Add selected contracts separately. Keep both reports local. A suggested root has no proof.

先体检再预览。申请写入前核对 SDK 与清单补丁，严禁自动批准边界。审阅已提交的改动用 `cargo core diff --base main`，对外仅用经授权的 `--pr` 摘要。L2 绑定对比的 `executed=false` 表示未执行业务验证。

## Reviewing committed revisions

For a local review run `cargo core diff --base main --rules v0.6`. Only committed files are compared. Never post raw JSON. For the filtered broker, select `CORE_AGENT_SCHEMA=core.diff.v1`, use an operator-owned v3 `CORE_PUBLIC_POLICY` outside the repository and run `agent.py diff --base main --head HEAD --rules v0.6`. The head pair is optional. A regression (1) may coexist with incomplete evidence. Stop on incomparable inputs (2) or tool errors (3). A clean comparison (0) gives no L2 pass. Use the [review guide](../../docs/v0.5/diff.md) for examples.

## Broker rule selection

For v0.6, use an absolute `CORE_PUBLIC_POLICY` outside the workspace and put
`--rules v0.6` last on every call. The broker checks the private receipt
and exposes the rule identity in the public response. The trusted operator
keeps snapshots and counterexample IDs local. For the diff broker select
`CORE_AGENT_SCHEMA=core.diff.v1` and specify `--rules v0.5` or `--rules v0.6`
last. Always check and replay with the original rules. Refresh evidence
when switching versions.
