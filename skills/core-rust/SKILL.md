---
name: core-rust
description: 在接入 cargo-core v0.3 的 Rust 工作区检查 no_alloc、no_panic 和资源履约，查询调用影响，复核 MUST_EXIT、ALLOC 和 PANIC，缩减或重放 core_verify 行为反例。适用于维护受检函数与跨 crate 合约。
---

# Core S · Rust contract checks

Use the default `v0.3` rules with `core.agent.v1` for routine checks. For a trusted local fast check run `cargo core check --json --no-suggestions`. Request `--schema core.agent.v2` only on a v0.3 check to review declared replacements. Keep raw diagnostics private. Use the public broker for isolated agents and verify the chosen edit with L1, replay and L2.

旧项目可在受信 CLI 显式使用 `--rules v0.1` 或 `--rules v0.2`，不得跨规则复用证据。受限脚本不转发任意 CLI 参数。

## 选择执行边界

在受信仓库执行 Cargo。进入工作区根，确认工具版本指纹、锁文件与离线依赖匹配。受限任务只让本地受信执行方运行本技能的 `scripts/agent.py`，仅接收经过投影的 JSON。禁止把完整 Cargo 日志、原始 CLI 输出或缓存发给隔离端。脚本和公开策略由执行方固定并保护，执行方保留完整检查职责。

## 获取同一版本的证据

先复制同目录的 `core-public.example.json` 到工作区根的 `core-public.json`，由维护者按最小权限核准公开符号、实参、路径、终态和数字输入。已有策略时保留原文件。用环境变量 `CORE_PUBLIC_POLICY` 可指向工作区外的受保护策略。

下面使用 Codex 与 Antigravity 的项目路径。Claude Code 使用 `.claude/skills/core-rust/scripts/agent.py`。先按项目实际受检入口设置 symbol。把脚本路径换成受信副本的路径即可将代理与工作区分开。受信本地维护者也可直接使用 `cargo core` 加同名子命令及 `--json`。
~~~sh
broker=.agents/skills/core-rust/scripts/agent.py
symbol=meter::spend
python3 -I "$broker" check
~~~
读取本次 PASS 的 snapshot，保存在变量 `snapshot`。仅在有效快照上继续。
~~~sh
python3 -I "$broker" query "$symbol" --snapshot "$snapshot"
python3 -I "$broker" impact "$symbol" --snapshot "$snapshot"
python3 -I "$broker" verify "$symbol" --seed 7 --snapshot "$snapshot"
~~~
确认 query 的验证状态和声明。查看 impact 中的调用者、受影响根和接口失效范围。隔离视图会裁剪这些列表，空数组不能证明没有调用者。没有 L2 契约或适配器的入口只报静态结论。

## 修复决策

- L1 失败时先处理本次诊断。失败快照没有有效查询证据。遇到 MUST_EXIT，核对失败分支、资源实参、终态和调用时机。仅考虑本次 available_operations 返回的受权候选，按 call_path 和 arguments 的顺序使用。检查原分支的记录或清理是否需替换，避免重复事件。禁止直接写私有状态。空集或缺少必要上下文时标记待补证据。
- ALLOC 和 PANIC 沿公开调用边界定位。检查溢出、空值、提前退出、隐式清理，保持错误码和失败原子性。UNKNOWN 或 STALE 时先核对绑定、版本和支持范围。不得用行为测试覆盖 L1。
- COUNTEREXAMPLE 时记录 ce_id、失败入口和授权可见最短序列。先在同一工作区重放确认，再修改业务源码。重复失败且没有新证据时报告阻塞，不盲目重试。

## 回归

每次业务改动后重新 check。成功后刷新 snapshot、query 与 impact，按受影响入口逐个运行。已有反例时先重放，再运行原种子全量验证。
~~~sh
python3 -I "$broker" replay "$ce_id"
python3 -I "$broker" verify "$symbol" --seed 7
~~~
原编号只能在保留同一路径、同一证据存储及兼容绑定时复用。改名后检查编译期 entry，旧编号若失效必须如实记录。受信执行方最后运行 `cargo test --workspace --frozen` 及项目原有静态检查。0 表示该命令通过，BOUNDED_PASS 只覆盖实际序列。1 表示拒绝或发现反例，2 表示未知、过期或绑定问题，3 表示工具或投影故障。私有诊断由本地维护者处理。

## v0.3 的受限建议

仅对受信执行方的单次 check 启用新视图，其他命令继续使用原协议。不要跨规则复用快照。

~~~sh
CORE_AGENT_SCHEMA=core.agent.v2 python3 -I "$broker" check
~~~

仅接受公开策略授权的 `core.public.v2` 字段。用 `insert` 归还资源，用 `replace` 替换项目显式声明的 `ALLOC` 或 `PANIC` 直接调用并保留实参顺序和错误传播。若状态为 `incomplete` 或 `disabled`，不能断言没有可用操作。`UNVERIFIED` 仍需行为验证，`BOUNDED_PASS` 仅覆盖适配器指定的输入域。由受信执行方复核快照、目标调用和修改，再按相同规则重跑 L1 与 L2。禁止根据候选列表自动覆盖源码或回传原始诊断。
