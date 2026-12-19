# Core S

[English](README.md) · **简体中文** · [GitHub 仓库](https://github.com/mashengweiejian-hash/core-s) · [稳定版 v0.3.0](https://github.com/mashengweiejian-hash/core-s/releases/tag/v0.3.0)

Core S 帮助 Rust 开发者和 AI 编程助手找出漏还的资源、隐藏分配和可能触发 panic 的路径。它在受限 Rust 子集上检查契约，并把业务违规缩减成可重放的短序列。通过 `cargo core` 使用，业务工程仍可独立运行 `cargo test`。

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

## 3 分钟上手

准备 Git、带 Cargo 的近期稳定版 Rust、本机链接器和 Python 3.10+。Python 用于演示与 Agent 脚本。下面从源码安装，五个内部包均未发布到 crates.io。首次编译耗时取决于网络和机器。

```sh
git clone --branch v0.3.0 --depth 1 https://github.com/mashengweiejian-hash/core-s.git
cd core-s
cargo install --locked --path crates/cargo-core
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
core-contracts = { path = "../core-s/crates/core-contracts", version = "=0.3.0" }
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

## 示例与证据

| 示例 | 受检根 | 重点 |
|---|---:|---|
| [starter](examples/starter) | 1 | 最小状态机、失败原子性、稳定动作标识 |
| [queue-demo](examples/queue-demo) | 8 | 领取、归还、取消、超时与版本冲突 |
| [file-link](examples/file-link) | 6 | 文件锁、回环连接与多出口归还 |
| [credit](examples/credit) | 8 | 预留、提交、撤销、失败回滚 |

受检根合计 23 个。文件和网络 I/O、外围 CLI、参考模型及未标注函数不自动获得入口认证。

| 实验 | 本轮观察 | 解读限制 |
|---|---|---|
| Step 08，三链多轮维护 | 使用 Core S 工具链的组完整交付 1/3 链，原生 Rust 与增强测试组各 0/3 | 同一工程派生的三链，无法外推普遍胜率 |
| Step 10，操作候选配对 | 资源题双方均 8/8 完整交付。带候选组思考 token 少 49.63%，费用少 44.65%。双记陷阱 4/4 通过 | 相同输入的负对照费用波动 25.09%，超过 15% 门槛。未证实稳定的因果节省 |

详见[实验口径和预注册结论](docs/evidence.md)。数字来自研发阶段的冻结工具，发行源码的兼容性另行测试。

## 如何选择检查模式

默认规则为 **`v0.3`**。可用 `--rules v0.1` 或 `--rules v0.2` 复现旧判定。检查、查询、验证和重放应使用同一规则版本。JSON 协议仍默认使用 `core.agent.v1`。

```sh
cargo core check --json --no-suggestions
cargo core check --json --schema core.agent.v2
```

日常编辑优先用第一条。第二条显式请求 v2 检查视图，区分资源归还（`insert`）与 `ALLOC`、`PANIC` 直接调用替换（`replace`）。请在工作区清单中[声明用途相同的接口](docs/v0.3/M3.md)。Core S 在临时副本中检查候选，实际修改前仍需复核行为。两条命令均保留原 L1 裁决。

## 平台与发行证据

支持 Linux x86_64 GNU、Apple Silicon macOS 和 Windows x86_64 MSVC 原生环境。Windows 需安装 MSVC 构建工具，无需 WSL 或管理员权限，必要时将 `python3` 换成 `python`。[CI 工作流](.github/workflows/ci.yml) 覆盖四个工程，每套示例规则执行 48,300 次有界尝试。Cargo 和测试适配器会执行项目代码，请在可信工程或独立受限环境中使用。

[M4 锁后验收](https://github.com/mashengweiejian-hash/core-s/blob/95da66d190ceff19b4d81a43076e5b021f0a027a/docs/v0.3/m4/REPORT.md) 在版本切换前对 `679ddb2` 显式使用 `--rules v0.3`。Linux 与 Windows 使用 GitHub Actions，macOS 使用本机 Apple Silicon。

| 项目 | 观察 |
|---|---|
| 共享未见集 | **每端 102/102**，含 8 个平台、70 个语义、24 个候选操作现场。三端共用同一批题。 |
| 语义判定 | 相比 v0.2，70 例中的 `UNKNOWN` 从 66 降到 14，净降 **78.79%**。有 1 例从通过变为未知。 |
| 业务原函数 | `transfer::has_separator`、`wallet::top_up` 和 `wallet::net` 在副本中仅加注解，原函数体均通过 L1，并以独立参考程序核对行为。 |
| 历史回归 | 两个 Unix 宿主各 1,473 项 G2 主项零漂移。Windows 执行适用矩阵。 |
| 成功热检 | 每端两批，耗时中位数增加 **0.8% 至 5.1%**。Linux 与 macOS 对照 v0.2.1。Windows 上 v0.2.1 在 SDK 路径校验处拒绝，故仅与 M1（`362fda9 --rules v0.2`）对照。 |

有两项日常使用限制。隔离重建使单、双资源候选热检中位数约为 **3–7 秒**，高频检查推荐 `--no-suggestions`。安全复用构建产物是下一阶段优先项。同一路径反复执行动态算术可能耗尽 `DYNAMIC_LIMIT`，此时即使运算安全也会返回 `UNKNOWN`。

[架构与边界](docs/architecture.md) · [CLI 与协议](docs/protocol.md) · [构建和验收](docs/build.md) · [变更记录](CHANGELOG.md)

第一方代码、文档和模板可选择 [MIT](LICENSE-MIT) 或 [Apache-2.0](LICENSE-APACHE) 许可。[22 项锁定的第三方依赖](docs/dependencies.csv)遵循各自许可。
