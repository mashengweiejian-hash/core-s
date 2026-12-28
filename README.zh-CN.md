# Core S

[English](README.md) · **简体中文** · [GitHub 仓库](https://github.com/mashengweiejian-hash/core-s) · [稳定版 v0.8.0](https://github.com/mashengweiejian-hash/core-s/releases/tag/v0.8.0)

Core S 是用于审查 Rust 契约变化的 Cargo 子命令。它沿控制流检查已标注入口，在超出支持范围时明确指出证据缺口。

## 在编辑器里检查契约

**[Core S 0.8.0](docs/v0.8/RELEASE.md) 默认使用 `v0.8`。** 可显式选择 `v0.1` 至 `v0.6`，`--rules v0.7` 返回 `BAD_RULES`。

- 在 `aarch64-unknown-none` 和 `x86_64-unknown-none` 上检查纯 `core` 与受限 `core + alloc` 的裸机库。L1 只覆盖声明契约的库级入口，不保证整机启动、链接、多核或硬件正确性。
- 定长数组、RingBuffer 字段和只读遍历使固定内核样例在各目标的静态可裁决率达到 **32/40（80%）**，其中 27 项证明、5 项拒绝、8 项未知。另见 [80 项 OS 矩阵](docs/v0.8/capabilities.md)。
- CLI、diff、serve、LSP 全程区分 V/T/U/F。仓外受审的单态 `SpinLockGuard` 与 `IrqGuard` 边界记为 T，独立证明率只计 V。可比 PR 的 V → T 退化会阻断。

- 安装 [`core-s-0.8.0.vsix`](editors/vscode/README.md)，在**用户设置**中把 `coreS.executable` 指向工作区外可信的 `cargo-core` 0.8.0 绝对路径。受限模式不启动工具。授信后，保存本地项目即可检查，继续编辑会立即撤下旧结论。
- 从受检入口沿违规路径跳到出错操作，再反查受影响的调用方。[语言服务](docs/v0.7/LSP.md) `cargo core lsp` 与[持久化工作区服务](docs/v0.7/SESSION.md) `cargo core serve --stdio` 共用验证逻辑。[复用机制](docs/v0.7/REUSE.md)减少重复探测和 Windows 包装器读写，同时保留完整的 `cargo check`。
- 用 [PR 门禁](docs/v0.7/PR_GATE.md)比较已提交的修订。[本地 AI 只读接口](docs/v0.7/READONLY.md)只展示已有收据中的授权结果，不构建、不改文件、不调用模型。

## 两次检查都通过，哪条保证消失了？

AI 修改了 `write_page`，删掉 `no_alloc`，留下 `no_panic`。新旧两个修订执行 `cargo core check --json` 都能通过。在功能分支运行 `cargo core diff --base main`，退出码为 **1**，并列出受影响的调用链。

```text
meter::write_page → meter::write_page  [verified → verified]
  regressions  NO_ALLOC_REMOVED
  base  meter::save → meter::store → meter::write_page
  head  meter::save → meter::store → meter::write_page
```

可在临时 Git 仓库[复现这段终端输出](docs/v0.5/diff.md#reproduce-a-loss-with-two-passing-roots)。默认比较指定基线与 `HEAD` 的已提交内容，每条调用路径都来自同一个修订。`--json` 供本地自动化使用，`--pr` 生成脱敏 Markdown 摘要，不会自动发评论。L2 只比较声明与绑定（`executed=false`），验证行为请另跑 `verify`。

## 从一个库开始

1. [安装 CLI](#3-分钟上手)，运行 `cargo core doctor` 只读盘点。候选入口尚未获得证明。
2. 用 `cargo core init` 预览清单补丁。必要时用 `--sdk` 指向已审阅的 `crates/core-contracts`。确认后执行 `cargo core init --apply`，仅写入清单，重复执行无差异。自行添加契约并检查锁文件。详见[接入与协议](docs/protocol.md)。
3. 运行 `cargo core check --json` 取得静态证据。混合工程加 `--schema core.agent.v3`。仅运行可信构建与适配器，工具不提供操作系统沙箱。

## 公开复现

缓存好锁定依赖后，在仓库根目录离线运行一条命令。

```sh
cargo test --locked -p core-engine --test contracts
```

[127 个独立案例](crates/core-engine/tests/fixtures/manifest.json)在[引擎矩阵](docs/v0.6/capabilities.md)中得到 **199/199 项预期结果**。其中 127 项使用 v0.6，[另 72 项](docs/v0.5/capabilities.md)保留 v0.4 和 v0.5 的判定。预期违规与 `UNKNOWN` 也计入匹配数。此测试无需安装 CLI 或 Python。

### 删除容量检查，谁会受影响？

[有保护的 `enqueue`](crates/core-engine/tests/fixtures/capacity/enqueue/input.rs) 通过泛型调用写入 `Vec<u8>`。缓冲区已满时，`Buffer::put` 提前返回，所以受检路径满足 `no_alloc` 和 `no_panic`。[删去这个判断](crates/core-engine/tests/fixtures/capacity/unguarded/input.rs)，容量为零即可触发扩容。检查器沿 `enqueue → emit::<Buffer> → Buffer::put → Vec::push` 报告 `ALLOC`。换成无法唯一绑定的动态派发时，证据止于 `UNKNOWN`。

- v0.6 还分析带字段枚举、移动、隐式析构、部分闭包和惰性迭代器。受支持的浮点分析只判断分配和恐慌效应，不保证数值精度。
- [8 个公开库的 97 个入口](docs/v0.6/tables/m5-roots.csv)中，扩展组原有 92 个未知入口。新增 34 个证明和 6 个确认违规，净解决 **40/92（43.478%）**。排除两项依赖内部字段不一致的反例后为 **38/92（41.304%）**。这些比例仅描述固定样本。
- [RC #2](docs/v0.8/RELEASE.md) 同批通过 Linux、Windows 和 Apple Silicon macOS 验收。Linux 完整核对 3,048 项历史，macOS 抽检 24 项，各另验 21 个反例及 3 条绑定。共享 Windows 的 `reuse-concrete` P95 为 839.371 ms，共享宿主硬线全过。一次 GitHub 元数据读取异常约 5.7 秒后恢复。
- CLI、源码与 VSIX 通过 GitHub Releases 分发，五包保持 `publish = false`，不上传 crates.io。

## 3 分钟上手

运行检查需要稳定版 Rust、Cargo 和原生链接器，示例使用 Python 3.11+。**Linux x86_64 GNU、Windows x86_64 MSVC 和 Apple Silicon macOS** 均可安装预编译 CLI。进入标签检出目录后，已安装 cargo-binstall 的用户只需执行最后一行。

```sh
git clone --branch v0.8.0 --depth 1 https://github.com/mashengweiejian-hash/core-s.git
cd core-s
cargo binstall --manifest-path crates/cargo-core/Cargo.toml --strategies crate-meta-data --no-confirm cargo-core
```

请使用仓库清单选择 GitHub 附件。手动校验请看[安装与摘要指南](docs/protocol.md)。源码安装可在仓库根目录执行 `cargo install --locked --path crates/cargo-core`。安装后运行演示。

```sh
cargo core --version
cargo fetch --locked --manifest-path examples/file-link/Cargo.toml
python3 -B scripts/e2e.py file-link
```

最后一条命令在临时副本中完整演示上面的故障、修复和重放。它使用临时文件、文件锁和本机 TCP 回环。原示例保持干净。要手动检查一个无需 TCP 回环的最小工程，可从仓库根目录运行以下命令。

```sh
cd examples/starter
cargo fetch --locked
cargo test --workspace --frozen
cargo core check --json
cargo core query meter::spend --json
cargo core impact meter::spend --json
cargo core verify meter::spend --seed 7 --json
```

得到 `COUNTEREXAMPLE` 时，记录 `l2.ce_id`。保留同一工作区和目标目录，修复后执行 `cargo core replay <ce_id> --json`，再运行原种子。入口名称由 [entry 属性](examples/starter/src/lib.rs) 与[独立适配器](examples/starter/tests/core_verify.rs) 绑定。只有 `check` 的受检根获得静态结论，`BOUNDED_PASS` 仅覆盖当前输入域与运行边界。

### 在自己的仓库使用

建议先为受检库创建小型 Cargo 工作区。假设工具源码目录名为 `core-s`，它与业务仓库同级。在业务包的 `Cargo.toml` 合并以下依赖，生成并保留 Cargo.lock。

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

运行 `cargo check` 准备锁文件和依赖，然后运行 `cargo core check --json`。需要 L2 时再增加 `ensures` 和 `core_verify` 集成测试，见[契约及协议](docs/protocol.md)。对未建模的调用、宏、别名、复杂循环或未获信任的依赖，工具会保守返回 `UNKNOWN`。

### 接入 AI 编程助手

将 [skills/core-rust](skills/core-rust/SKILL.md) 整个目录复制到目标仓库的技能目录。按项目约定合并 [AGENTS.md 模板](skills/core-rust/AGENTS.md)，不要覆盖已有约定。

| 客户端 | 仓库内位置 |
|---|---|
| [Codex](https://developers.openai.com/codex/skills/) | `.agents/skills/core-rust/` |
| [Claude Code](https://code.claude.com/docs/en/skills) | `.claude/skills/core-rust/` |
| [Antigravity](https://antigravity.google/docs/skills/?tab=ide) | `.agents/skills/core-rust/` |

可以直接要求助手“检查资源义务，确认影响面，优先替换过期操作，重放并回归”。隔离场景请由受信进程执行[公开视图脚本](skills/core-rust/scripts/agent.py)，单独批准可见符号和实参，见[安全边界](docs/architecture.md)。仓库不需要模型凭据。

## 15 秒看懂一次漏还

在 [file-link](examples/file-link/transfer/src/lib.rs) 的取消分支里，连接已归还。下面这行让日志看起来正确，文件租约却还在手里。

```rust
leases::release_link(link, plan);
leases::record(plan, 2);  // 只记录了归还事件
return Err(1);
```

| 操作 | 实测反馈 | 下一步 |
|---|---|---|
| `cargo test --workspace` | 通过，事件仍是 `[1, 2]` | 检查每个出口的资源义务 |
| `cargo core check --json` | `MUST_EXIT`，候选为 `::leases::release_file(file, plan)` | 核对该接口会不会自行记录事件 |
| 保留旧记录并追加归还，再运行 `verify` | L1 通过，L2 缩减到一次取消。实际事件 `[1, 2, 2]` | 用归还调用**替换**旧记录 |
| `cargo core replay <ce_id> --json` | 原反例通过，完整回归 340 次有界尝试通过 | 提交修复与回归测试 |

`available_operations` 给出经编译和静态检查的候选。调用时机、顺序及对业务状态的影响仍需验证。另一个例子是 [credit](examples/credit/amount/src/lib.rs) 跨 crate 的热路径分配，普通测试通过时仍可触发 `ALLOC`。

## 示例与证据

| 示例 | 受检根 | 重点 |
|---|---:|---|
| [starter](examples/starter) | 1 | 最小状态机、失败原子性、稳定动作标识 |
| [queue-demo](examples/queue-demo) | 8 | 领取、归还、取消、超时与版本冲突 |
| [file-link](examples/file-link) | 6 | 文件锁、回环连接与多出口归还 |
| [credit](examples/credit) | 8 | 预留、提交、撤销、失败回滚 |
| [invoice-import](examples/invoice-import) | 3 个独立认证 + 1 个条件根 | 同包 serde、账本与外部费率 |

原四个示例仍按 23 个受检根计数。混合工程独立统计。 文件和网络 I/O、外围 CLI、参考模型及未标注函数不自动获得入口认证。

| 实验 | 本轮观察 | 解读限制 |
|---|---|---|
| Step 08，三链多轮维护 | 使用 Core S 工具链的组完整交付 1/3 链，原生 Rust 与增强测试组各 0/3 | 同一工程派生的三链，无法外推普遍胜率 |
| Step 10，操作候选配对 | 资源题双方均 8/8 完整交付。带候选组思考 token 少 49.63%，费用少 44.65%。双记陷阱 4/4 通过 | 相同输入的负对照费用波动 25.09%，超过 15% 门槛。未证实稳定的因果节省 |

详见[实验口径和预注册结论](docs/evidence.md)。数字来自研发阶段的冻结工具，发行源码的兼容性另行测试。

## 兼容性

默认规则为 `v0.8`。回看旧判定可用 `--rules` 指定 `v0.1`、`v0.2`、`v0.3`、`v0.4`、`v0.5` 或 `v0.6`，切换规则后重新检查。原五命令的默认 JSON 保持 `core.agent.v1`。公开过滤、`trusted_boundary`、轻量适配器、预演复用与软门禁详见[协议](docs/protocol.md)。

[架构与边界](docs/architecture.md) · [CLI 与协议](docs/protocol.md) · [构建和验收](docs/build.md) · [变更记录](CHANGELOG.md)

第一方代码、文档和模板可选择 [MIT](LICENSE-MIT) 或 [Apache-2.0](LICENSE-APACHE) 许可。[22 项锁定的第三方依赖](docs/dependencies.csv)遵循各自许可。
