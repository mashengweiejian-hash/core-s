# Contracts and CLI protocol · 契约、命令和反例协议

[本地会话协议 core.session.v1](v0.7/SESSION.md) 由 `cargo core serve --stdio` 单独协商，沿用下述 CLI 的证明规则。

[编辑器协议与工作区信任](v0.7/LSP.md) 说明 `cargo core lsp` 的授权、诊断及导航边界。[VS Code 安装指南](v0.7/VSCODE.md)介绍配套的本地客户端。

[PR 门禁](v0.7/PR_GATE.md)与[本地只读助手](v0.7/READONLY.md)复用公开投影。[公开体验](v0.7/PUBLIC.md)、[合成停线演练](v0.7/RC_GUARD.md)和[隔离研究](v0.7/research/RESEARCH.md)分别记账。

## Core S 0.8.0

[OS library checks / 裸机库级检查](v0.8/RELEASE.md) · [Matching VSIX / 配套扩展](../editors/vscode/README.md)

For this release the CLI and new service workspaces default to v0.8. Select v0.6 explicitly to reproduce the historical examples in the v0.7 guides.

### Install a prebuilt CLI · 安装预编译工具

Choose one [release asset](https://github.com/mashengweiejian-hash/core-s/releases/tag/v0.8.0) and `SHA256SUMS`. Get the manifest digest through a trusted channel. Checksums detect substitutions only when the digest is trusted. The archives contain a CLI, licenses, notices and `BUILD.json`. Use the SDK from the same source tag. Cargo and a native Rust toolchain are still required for analyzing projects.

| Host | Archive |
|---|---|
| Linux x86_64 GNU | `cargo-core-v0.8.0-x86_64-unknown-linux-gnu.tar.gz` |
| Windows x86_64 MSVC | `cargo-core-v0.8.0-x86_64-pc-windows-msvc.zip` |
| Apple Silicon macOS | `cargo-core-v0.8.0-aarch64-apple-darwin.tar.gz` |

For a one-command install, run the following from a trusted v0.8.0 checkout with cargo-binstall. The manifest supplies the asset URL. No crates.io package or source fallback is required.

```sh
cargo binstall --manifest-path crates/cargo-core/Cargo.toml --strategies crate-meta-data --no-confirm cargo-core
```

也可把当前平台的归档与 `SHA256SUMS` 放进 `downloads`，从已核验的 v0.8.0 源码根目录运行以下命令。先把可信的清单摘要放入环境变量 `CORE_SUMS_SHA256`。安装目标为用户自有的独立目录，父目录必须存在。Windows 用 Python 3.11+，将下列命令中的解释器、变量和目标替换为第二段 PowerShell 写法。安装器不修改全局配置。

```sh
python3 -I scripts/v04/m3/install.py install --version 0.8.0 --from-dir downloads --manifest-sha256 "$CORE_SUMS_SHA256" --dest "$HOME/core-s-bin"
export PATH="$HOME/core-s-bin:$PATH"
cargo core --version
```

```powershell
python -I scripts/v04/m3/install.py install --version 0.8.0 --from-dir downloads --manifest-sha256 $env:CORE_SUMS_SHA256 --dest "$HOME/core-s-bin"
$env:Path = "$HOME/core-s-bin;" + $env:Path
cargo core --version
```

For the Python installer, use `--upgrade` only on its own intact installation. To uninstall, use `uninstall --dest` with the same absolute destination. The release `SHA256SUMS` covers all five files (three native archives, `core-s-0.8.0.tar.gz` and `core-s-0.8.0.vsix`). Three additional rows identify the executables inside the native archives by target. The installer verifies the current host's archive and its executable. For manual verification, compare each downloaded file to its own row. The [VS Code client](v0.7/VSCODE.md) requires the 0.8.0 CLI.

`cargo core --version` reports both the product version and the independent proof rules.

```text
cargo-core 0.8.0 (rules v0.8 default, v0.1, v0.2, v0.3, v0.4, v0.5 and v0.6 opt-in)
```

An unsupported `--rules v0.7` returns `BAD_RULES`. In the general CLI JSON channel an argument parsing failure precedes rule selection, so the error object omits `rules`. Runtime failures keep the selected rule for v0.6 and v0.8. The default is `"rules": "v0.8"`. The [diff protocol](v0.5/diff.md) negotiates its error response separately.

### Reviewing a library · 首次接入与修订比较

Under v0.8 (default), v0.6 or v0.5, `doctor` and `init` use `core.agent.v3` for JSON. Neither command runs project code. `init` requires `--apply` to change a manifest. `--sdk` selects a reviewed contract directory.

`cargo core diff --base main` compares committed revisions, defaulting to `--head HEAD`. `--json` returns local `core.diff.v1` data, including private paths. `--pr` renders a local filtered summary. Without an approved policy only a minimal verdict is available. The diff broker requires `--rules v0.6` or `--rules v0.5` as the final option. L2 reports bindings and coverage declarations with `executed=false`. Exit priority is 3 (fault), 1 (confirmed loss), 2 (incomplete), 0 (complete with no regression).

The [PR template](v0.7/pr-gate.yml) pins the audited v0.6.0 Linux CLI and its SDK trust list. For projects using the 0.8.0 SDK, the workflow owner must review and pin the new Linux archive URL, archive SHA-256 and executable SHA-256 together before enabling the gate. Keep `--rules v0.6`. See the [deployment guide](v0.7/PR_GATE.md).

`doctor` 与 `init` 可输出 v3 清单。候选入口没有证明效力，`--apply` 仅写清单。`diff` 不含未提交修改，两侧调用路径各自独立。禁止转发原始 JSON，`--pr` 只在本地生成摘要。行为需另行验证。

### Rules and evidence · 规则与证据

Default rules are `v0.8`. Pin `--rules v0.1`, `--rules v0.2`, `--rules v0.3`, `--rules v0.4` `--rules v0.5` or `--rules v0.6` for compatibility. Use the same rules across all commands. After switching, fetch a new snapshot. Older counterexamples remain bound to their original rules and adapter identity.

| View | Use |
|---|---|
| `core.agent.v1` | Default local JSON. Omit the schema flag. |
| `core.agent.v2` | Explicit `check` with v0.3, v0.4, v0.5, v0.6 or v0.8 rules. Includes candidate operation details. |
| `core.agent.v3` | All five original commands with v0.4, v0.5, v0.6 or v0.8. Required for mixed workspaces, explicit boundaries, invariant mode and advisory checks. |

Use the [public broker](../skills/core-rust/SKILL.md) for isolated agents. The broker uses v0.3 for public v1/v2 and v0.4 for public v3 unless you append `--rules v0.6` to each request. For v0.6, point `CORE_PUBLIC_POLICY` to a trusted absolute path outside the workspace. The broker checks the rule identity in each response before projecting it. Keep snapshots and counterexample IDs with the trusted operator. Raw local JSON may include private paths. A successful lookup does not certify a symbol.

```sh
cargo core check --schema core.agent.v3 --json --stats --preview-stats
cargo core check --schema core.agent.v3 --json --preview-cache off
cargo core check --schema core.agent.v3 --json --advisory
```

- `--stats --preview-stats` reports dependency reuse separately. `--preview-cache off` disables dependency reuse for the current check. Candidate compilation stays isolated and business code is rebuilt.
- The [invoice-import manifest](../examples/invoice-import/Cargo.toml) proposes a `trusted_boundary`. Independent approval must pin the provider, signature, target, permitted roots and expiry outside the workspace. Build permission does not grant semantic trust. Use `impact boundary:pricing.rate.v1` to find affected roots. With approvals, the example has three verified roots and one conditional root. A missing, revoked or expired approval blocks that assumption.
- Strict exits are 0 for a successful command, 1 for violations or counterexamples, 2 for unknown, stale or conditional evidence and 3 for tool errors. Only `check --advisory` may waive eligible, pre-approved findings. Read `status`, `strict_exit_code`, `effective_exit_code` and `waived` together. Strict evidence stays unchanged.
- `verify` defaults to protocol 1 with a reference model. Select `verify <symbol> --schema core.agent.v3 --mode invariant --seed 7 --json` only with a matching protocol 2 adapter. It checks declared properties and reports `reference_checked=false`. A passing replay must exercise the original failing clause at the target step. Lost coverage returns `NO_REPLAY_COVERAGE`. A malformed frame, stray output or duplicate JSON key cannot certify a run.
- Use [l2_bindings](../skills/core-rust/SKILL.md) to bind the mode, protocol, entry, clauses and test digest for previews. There is no silent fallback from a reference failure to invariant mode. `BOUNDED_PASS` is limited to the observed domain. Conditional roots cannot enter L2.

默认规则为 `v0.8`，默认输出保持 `core.agent.v1`。混合依赖工程每次请求都应指定 `--schema core.agent.v3`。先看整个工作区的状态，再核对目标根的 `evidence`、`boundaries` 和本次快照。外部信任、独立证明与未标注跳过分开计数。软门禁只改变获批例外的实际退出码，不能把条件证据转为证明。轻量模式只覆盖已声明的不变量，重放时必须命中原失败步骤的原条款。

v0.6 的受限代理应在每次调用末尾明确加上 `--rules v0.6`，并由受信执行方指定工作区外的绝对策略路径。省略规则参数时，公开 v1、v2 仍使用 v0.3，公开 v3 仍使用 v0.4。差异代理要求显式选择 v0.5 或 v0.6。仅受信执行方保留原始快照及反例编号。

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

- `check` 合并编译器与静态诊断。`--stats` 返回缓存信息，v0.4、v0.5、v0.6 和 v0.8 可追加 `--preview-stats` 查看预演细项。`--cold` 在不使用持久检查缓存的情况下复检。规则选择和协议版本彼此独立。
- `query` 查签名与证据，`impact` 查调用关系和变更影响。优先用完整符号。若收到 `STALE`，先重新检查并获取新快照。未认证的外围符号不能用来证明路径安全。
- `verify` 先执行 L1。若目标根未独立通过静态检查则 `l2.status = NOT_RUN`。找到反例后记录 `l2.ce_id`，用 `cargo core replay "$ce_id" --json` 复现。修改源码后重新检查并使用原编号重放，最后再跑原种子。不要复用修改之前的 `--snapshot`。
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

以上两个开关仅限 v0.3、v0.4、v0.5、v0.6 或 v0.8 的 `check`，可以组合。前者跳过预演，后者请求扩展字段。`core.agent.v2` 中 `kind=insert` 表示 `MUST_EXIT` 归还操作，`kind=replace` 仅针对可定位直接调用上的 `ALLOC` 或 `PANIC`。在工作区根清单中声明经项目确认用途一致的替代关系，例如将普通递增切换成可通过 `?` 传播错误的受检递增。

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
