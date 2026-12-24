# Core S

[English](README.md) · **简体中文** · [GitHub 仓库](https://github.com/mashengweiejian-hash/core-s) · [稳定版 v0.5.0](https://github.com/mashengweiejian-hash/core-s/releases/tag/v0.5.0)

Core S 是用于审查 Rust 契约变化的 Cargo 子命令。它沿控制流检查已标注入口，在超出支持范围时明确指出证据缺口。

## 两次检查都通过，哪条保证消失了？

AI 修改了 `write_page`，删掉 `no_alloc`，留下 `no_panic`。新旧两个修订执行 `cargo core check --json` 都能通过。在功能分支运行 `cargo core diff --base main`，退出码为 **1**，并列出受影响的调用链。

```text
meter::write_page → meter::write_page  [verified → verified]
  regressions  NO_ALLOC_REMOVED
  base  meter::save → meter::store → meter::write_page
  head  meter::save → meter::store → meter::write_page
```

可在临时 Git 仓库[复现这段终端输出](docs/v0.5/diff.md)。默认比较指定基线与 `HEAD` 的已提交内容，每条调用路径都来自同一个修订。`--json` 供本地自动化使用，`--pr` 生成脱敏 Markdown 摘要，不会自动发评论。L2 只比较声明与绑定（`executed=false`），验证行为请另跑 `verify`。

## 从一个库开始

1. [安装 CLI](#3-分钟上手)，运行 `cargo core doctor` 只读盘点。候选入口尚未获得证明。
2. 用 `cargo core init` 预览清单补丁。必要时用 `--sdk` 指向已审阅的 `crates/core-contracts`。确认后执行 `cargo core init --apply`，仅写入清单，重复执行无差异。自行添加契约并检查锁文件。详见[接入指南](docs/v0.5/onboarding.md)。
3. 运行 `cargo core check --json` 取得静态证据。混合工程加 `--schema core.agent.v3`。仅运行可信构建与适配器，工具不提供操作系统沙箱。

## 公开复现

缓存好锁定依赖后，在仓库根目录离线运行一条命令。

```sh
cargo test --locked -p core-engine --test contracts
```

[36 个案例](crates/core-engine/tests/fixtures/manifest.json)分别使用两版规则，[引擎能力矩阵](docs/v0.5/capabilities.md) **72/72 符合预期**，包括违规与子集外案例。无需安装 CLI 或 Python。

三个项目保留原函数体，原先未知的 13 个入口中，**9 个获得明确结论，净解决率 69.23%**。其中 8 个独立证明通过，1 个检出真实整数溢出风险。[pkg-config](docs/v0.5/public-baseline.md) 仍有 4 个 `UNKNOWN`。这个比例只描述固定样本，不能据此预测其他项目的覆盖率。

- 支持受审文件级属性、局部类型别名、部分字符串操作，以及宿主目标下的 `#![no_std]` 消费端。未覆盖裸机跨目标认证。
- 可达的 `panic!("...")` 会触发诊断。空 `vec![]` 与标量 `vec![x; 0]` 无需堆分配。`vec![Box::new(x); 0]` 仍要对元素表达式求值，可能分配。
- [RC 联合报告](docs/v0.5/RC.md)汇总同提交 Linux 与 Windows CI 和本机 Apple Silicon 独立复验。源码和 CLI 由 GitHub Releases 分发，五包暂未上架 crates.io。

## 3 分钟上手

运行检查需要稳定版 Rust、Cargo 和原生链接器，示例使用 Python 3.11+。**Linux x86_64 GNU、Windows x86_64 MSVC 和 Apple Silicon macOS** 均可安装预编译 CLI。进入标签检出目录后，已安装 cargo-binstall 的用户只需执行最后一行。

```sh
git clone --branch v0.5.0 --depth 1 https://github.com/mashengweiejian-hash/core-s.git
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
core-contracts = { path = "../core-s/crates/core-contracts", version = "=0.5.0" }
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

默认规则为 `v0.5`。回看旧判定可用 `--rules` 指定 `v0.1`、`v0.2`、`v0.3` 或 `v0.4`，切换规则后重新检查。原五命令的默认 JSON 保持 `core.agent.v1`。公开过滤、`trusted_boundary`、轻量适配器、预演复用与软门禁详见[协议](docs/protocol.md)。

[架构与边界](docs/architecture.md) · [CLI 与协议](docs/protocol.md) · [构建和验收](docs/build.md) · [变更记录](CHANGELOG.md)

第一方代码、文档和模板可选择 [MIT](LICENSE-MIT) 或 [Apache-2.0](LICENSE-APACHE) 许可。[22 项锁定的第三方依赖](docs/dependencies.csv)遵循各自许可。
