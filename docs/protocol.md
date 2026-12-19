# Contracts and CLI protocol · 契约、命令和反例协议

## v0.3.0

Rules and JSON versions are independent. The default pair is `v0.3` with `core.agent.v1`. Select `--rules v0.1` or `--rules v0.2` explicitly for older workspaces. Use one rule version across all five commands. A stale snapshot has no reusable result. Exit codes remain 0 for success, 1 for a violation or counterexample, 2 for insufficient or stale evidence, and 3 for tool errors.

Only `check` under v0.3 accepts `--schema core.agent.v2` and `--no-suggestions`. The first requests [operation details](v0.3/M3.md), the second skips previews. Neither edits the source or changes the L1 verdict. Limit raw JSON to trusted clients. The public broker emits `core.public.v1` by default or `core.public.v2` for an explicitly negotiated check.

默认组合为 `v0.3` 规则与 `core.agent.v1` 输出。旧工程可显式选择 `--rules v0.1` 或 `--rules v0.2`。五条命令应保持同一规则，切换后重新获取快照。`v0.1` 不支持 `entry`。

## 最小接入

从 [starter 的清单](../examples/starter/Cargo.toml) 和[库入口](../examples/starter/src/lib.rs) 开始。普通 `cargo check` 处理 Rust 类型和宏语法，业务合约由 `cargo core` 单独验证。

```rust
#[core_contracts::entry(use_units)]
#[core_contracts::contract(no_alloc, no_panic, ensures(on_err, unchanged(meter)))]
pub fn spend(meter: &mut Meter, amount: u8) -> Result<(), u8> {
    if amount > meter.remaining {
        return Err(1);
    }
    meter.remaining = meter.remaining - amount;
    Ok(())
}
```

| 声明 | 检查目标 |
|---|---|
| `no_alloc` | L1 沿受支持的调用路径禁止分配 |
| `no_panic` | L1 检查潜在 panic，包括索引与未证明安全的算术 |
| `resource(state = phase, initial = Borrowed, terminal(Released))` | 给结构体指定私有状态字段与终态。禁止 Copy 和 Clone |
| `must_consume(file)` | L1 要求声明的资源在所有相关可达出口履约，见 [leases](../examples/file-link/leases/src/lib.rs) |
| `ensures(on_err, unchanged(meter))` | L2 在返回错误时比较观察字段的前后值。另支持 `on_ok` 和 `eq(field, literal)`，字面量限无符号整数或布尔值 |
| `entry(use_units)` | 编译期生成稳定的动作绑定。函数改名时保留标识，适配器引用仍有效 |

## 机器调用

在所检查工作区运行命令。每条业务命令都要加 `--json`，成功也要检查 `coverage` 和查询的证据状态。下面用 Python 从成功响应提取快照，不依赖 jq。

```sh
set -eu
result=$(cargo core check --stats --json)
snapshot=$(printf '%s' "$result" | python3 -c 'import json,sys; print(json.load(sys.stdin)["snapshot"])')
cargo core query meter::spend --snapshot "$snapshot" --json
cargo core impact meter::spend --snapshot "$snapshot" --json
cargo core verify meter::spend --seed 7 --snapshot "$snapshot" --json
```

- `check` 合并编译器与静态诊断。`--stats` 返回缓存与预演信息。`--cold` 在不使用持久检查缓存的情况下复检。规则选择和协议版本彼此独立。
- `query` 查签名与证据，`impact` 查调用关系和变更影响。优先用完整符号。若收到 `STALE`，先重新检查并获取新快照。未认证的外围符号不能用来证明路径安全。
- `verify` 先执行 L1。若静态检查未通过则 `l2.status = NOT_RUN`。找到反例后记录 `l2.ce_id`，用 `cargo core replay "$ce_id" --json` 复现。修改源码后重新检查并使用原编号重放，最后再跑原种子。不要复用修改之前的 `--snapshot`。
- `replay` 检查保存的那一条序列。`reproduced` 表示相同失败根，`different_failure` 表示另一失败。符号、输入域或验证绑定变化可能导致旧编号不可用。

| 退出码 | 典型状态 | 操作 |
|---:|---|---|
| 0 | PASS、BOUNDED_PASS、成功查询 | 记录规则、快照与验证范围 |
| 1 | REJECT、COUNTEREXAMPLE | 诊断路径或复现反例 |
| 2 | UNKNOWN、STALE、符号不明确或缺失 | 补齐证据、更新快照或缩小受检范围 |
| 3 | ERROR | 核对参数、工具环境与存储，保留错误类别 |

## 选择候选视图

```sh
cargo core check --json --no-suggestions
cargo core check --json --schema core.agent.v2
```

以上两个开关仅限 v0.3 的 `check`，可以组合。前者跳过预演，后者请求扩展字段。`core.agent.v2` 中 `kind=insert` 表示 `MUST_EXIT` 归还操作，`kind=replace` 仅针对可定位直接调用上的 `ALLOC` 或 `PANIC`。在工作区根清单中声明经项目确认用途一致的替代关系，例如将普通递增切换成可通过 `?` 传播错误的受检递增。

```toml
[[workspace.metadata.core.replacements]]
from = "meter::inc"
to = "meter::next"
propagate = true
```

若返回形状一致可省略 `propagate`。清单参与快照。按原顺序保留实参并保证只求值一次，遵守可见性与资源要求。候选经过隔离编译和静态复核，预演不会自动修复源码。`behavior=UNVERIFIED` 仍需验证行为，`BOUNDED_PASS` 只覆盖适配器的有界验证。命中反例的候选会被移除。

`operations_status` 为 `complete` 时仅代表完成受限搜索，`incomplete` 表示证据或预算不足，`disabled` 表示已禁用。v1 继续使用 `unavailable` 表示无法提供建议。请勿把空集合解读成无解。原始 JSON 只供本地可信执行方使用，隔离助手按[技能说明](../skills/core-rust/SKILL.md)读取公开视图。

## 读懂资源建议（默认 v1）

以下是 `file-link` 取消分支的一条实际候选，摘自 `diagnostics[].available_operations`。

```json
{
  "symbol": "leases::release_file",
  "call_path": "::leases::release_file",
  "arguments": ["file", "plan"],
  "consumes": ["file"],
  "establishes": [{"resource": "file", "terminal": "Released"}]
}
```

使用 `call_path` 及有序实参，还要检查被替换语句的副作用。`--allow-operation leases::release_file` 可进一步限制候选，允许重复指定。单次请求的预演预算为 8 个，超出或无法预演时可能返回 `operations_status = unavailable`。空集合不授权直接改写资源内部字段。受限 Agent 另需经公开视图过滤。

## 为工作区增加 L2

在受检库的 Cargo.toml 增加如下目标。复制 [tests/core_verify.rs](../examples/starter/tests/core_verify.rs) 后按业务修改输入域和参考模型。

```toml
[[test]]
name = "core_verify"
harness = false
```

1. 无协议参数时执行普通测试。看到 `--core-verify-v1` 时，先单行输出域描述并刷新。用 `__CORE_ENTRY_use_units` 的 `.1` 得到符号，`.2` 调用实际函数。
2. 每行输入是一条独立序列，例如 `0 2;0 4`。分号隔开动作，第一列为动作索引，其余为十进制非负整数。每条序列从初始状态开始，序列内沿用上一步的真实状态。
3. 回复单行 JSON 数组，每步含 `op`、`before`、`after`、`actual`、`expected`。`actual.code` 用 0 表示成功。参考结果要独立计算，观察字段应覆盖契约。标准输出只传协议数据。

```json
{"protocol":1,"ops":[{"symbol":"meter::spend","args":[[0,1,2,4]]}]}
```

每个操作最多 8 个参数，各值域非空且严格升序，所有动作实例合计至多 32 个。[生成器](../crates/core-verify/src/domain.rs) 先按种子采样 256 条长度 6 的序列，再枚举长度 1 至 3。遇到失败后按长度、动作索引和数值顺序寻找同因最小序列，最多搜索 65,536 条，并复跑确认。只有 `shortlex_minimum = true` 才确认给定域内的这一最小性。`BOUNDED_PASS` 不能覆盖未采样的长序列或未观察的状态。
