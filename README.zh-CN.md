# Core S

[English](README.md) · **简体中文** · [GitHub 仓库](https://github.com/mashengweiejian-hash/core-s)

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
git clone https://github.com/mashengweiejian-hash/core-s.git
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
core-contracts = { path = "../core-s/crates/core-contracts", version = "=0.2.0" }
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

## 平台与维护

首批支持目标为 macOS Apple Silicon 和 Linux x86_64 GNU。同一版本已通过 [GitHub Actions 的 Ubuntu 26.04 验收](https://github.com/mashengweiejian-hash/core-s/actions/runs/50097517132/job/154460017121)及 Apple Silicon 本机验收。两个平台都通过了四个示例的反例重放，各完成 48,300 次有界验证。GitHub 托管的 macOS 任务在测试开始前已取消。Windows 原生支持列入后续计划。

Linux 用户请使用[包装器修复提交](https://github.com/mashengweiejian-hash/core-s/commit/debb67faafecec6775c5804caf82bfd1fc6a425a)或 `main` 上的后续版本。原始 `v0.2.0` 标签尚未包含此修复。测试步骤见 [CI 工作流](.github/workflows/ci.yml)。验证器会执行 Cargo 和项目适配器，请仅在可信工程或独立受限环境使用。

[架构与边界](docs/architecture.md) · [CLI 与协议](docs/protocol.md) · [构建和验收](docs/build.md) · [变更记录](CHANGELOG.md)

第一方代码、文档和模板可选择 [MIT](LICENSE-MIT) 或 [Apache-2.0](LICENSE-APACHE) 许可。[22 项锁定的第三方依赖](docs/dependencies.csv)遵循各自许可。
