# Core S

[English](README.md) · **简体中文** · [GitHub 仓库](https://github.com/mashengweiejian-hash/core-s) · [稳定版 v0.4.0](https://github.com/mashengweiejian-hash/core-s/releases/tag/v0.4.0)

Core S 帮助 Rust 开发者和 AI 编程助手找出漏还的资源、隐藏分配和可能触发 panic 的路径。它在受限 Rust 子集上检查契约，并把业务违规缩减成可重放的短序列。通过 `cargo core` 使用，业务工程仍可独立运行 `cargo test`。

缓存好锁定依赖后，在仓库根目录运行 `cargo test --locked -p core-engine --test contracts` 即可离线复现[公开 L1 矩阵](docs/v0.5/capabilities.md)。[案例清单](crates/core-engine/tests/fixtures/manifest.json)包含子集外写法。测试直接调用引擎，无需安装 CLI 或 Python。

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

运行检查需要稳定版 Rust、Cargo 和原生链接器，示例使用 Python 3.11+。**Linux x86_64 GNU、Windows x86_64 MSVC 和 Apple Silicon macOS** 均可安装预编译 CLI。进入标签检出目录后，已安装 cargo-binstall 的用户只需执行最后一行。

```sh
git clone --branch v0.4.0 --depth 1 https://github.com/mashengweiejian-hash/core-s.git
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
core-contracts = { path = "../core-s/crates/core-contracts", version = "=0.4.0" }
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
| [invoice-import](examples/invoice-import) | 3 个独立认证 + 1 个条件根 | 同包 serde、账本与外部费率 |

原四个示例仍按 23 个受检根计数。混合工程独立统计。 文件和网络 I/O、外围 CLI、参考模型及未标注函数不自动获得入口认证。

| 实验 | 本轮观察 | 解读限制 |
|---|---|---|
| Step 08，三链多轮维护 | 使用 Core S 工具链的组完整交付 1/3 链，原生 Rust 与增强测试组各 0/3 | 同一工程派生的三链，无法外推普遍胜率 |
| Step 10，操作候选配对 | 资源题双方均 8/8 完整交付。带候选组思考 token 少 49.63%，费用少 44.65%。双记陷阱 4/4 通过 | 相同输入的负对照费用波动 25.09%，超过 15% 门槛。未证实稳定的因果节省 |

详见[实验口径和预注册结论](docs/evidence.md)。数字来自研发阶段的冻结工具，发行源码的兼容性另行测试。

## 0.4.0 新能力

Core S 0.4.0 支持在混合依赖的 Rust 包里检查契约。状态机可以和 DTO、序列化代码共存。[invoice-import](examples/invoice-import) 的四个入口中，三个独立通过静态检查。`pricing::quote` 依赖显式审批的 `trusted_boundary`，仍为 **CONDITIONAL**，严格退出码为 2。构建许可不会为外部调用背书。

- 默认规则切换至 `v0.4`，可用 `--rules v0.1`、`--rules v0.2` 或 `--rules v0.3` 复现旧判定。默认 JSON 视图仍为 `core.agent.v1`。混合工程、逐根证据、轻量验证与软门禁使用 `core.agent.v3`。公开过滤器保留 v1/v2，按次协商 `core.public.v3`。
- 隔离预演复用已审依赖。`check --stats --preview-stats` 查看耗时，`--preview-cache off` 关闭复用。通过路径不额外构建候选。重复算术事实只在操作数身份不变时共用预算。
- `verify --mode invariant` 无需镜像参考模型，只核验声明的性质。`l2_bindings` 固定建议所用的适配器，协议错配不会降级。`--advisory` 只调整获批例外的实际检查退出码，不能产生证明。

```sh
cargo core check --json --no-suggestions
cargo core check --json --schema core.agent.v2
```

日常编辑优先用第一条。第二条显式请求 v2 检查视图，区分资源归还（`insert`）与 `ALLOC`、`PANIC` 直接调用替换（`replace`）。请在工作区清单中[声明用途相同的接口](docs/v0.3/M3.md)。Core S 在临时副本中检查候选，实际修改前仍需复核行为。两条命令均保留原 L1 裁决。

## 实测与局限

[M4 H 批](https://github.com/mashengweiejian-hash/core-s/actions/runs/51308602999) 在发版切换前针对候选 `6bb27ce` 显式使用 v0.4 规则。Linux 与 Windows 来自 GitHub Actions，Apple Silicon macOS 在本机实测。结果仅适用于这些试件，其他工程需独立测量。

| 测量项 | 结果 |
|---|---|
| 三端共享 144 题 | 432/432 次执行符合独立预期 |
| Linux 与 macOS 的四版本对照 | 4,016/4,016 回归无漂移，42/42 版本化重放与拒绝校验通过 |
| 单、双候选热检 | 同机对照 v0.3.0，耗时中位数降低 64.9%–85.6% |
| 绑定 L2 的混合工程 | 同一候选开关复用对照，耗时中位数降低 55.4%–86.5% |
| 三工程 L2 适配器手工维护行数 | 186 降至 81，减少 56.45%。未声明的行为仍需参考模型或独立测试。 |

**局限。** 首次建池使全冷单候选耗时增加 6.91%–15.33%，在预登记上限内。Mac 早段全冷和保留原生缓存的 PASS 阶段，监测记录有 31/1,252 次采样发现外部编译活动。全部样本保留。当前仅通过 GitHub Releases 分发源码和预编译包，未上架 crates.io。`worker.rs` 内部阶段计时诊断留待 0.4.0 之后处理。

[架构与边界](docs/architecture.md) · [CLI 与协议](docs/protocol.md) · [构建和验收](docs/build.md) · [变更记录](CHANGELOG.md)

第一方代码、文档和模板可选择 [MIT](LICENSE-MIT) 或 [Apache-2.0](LICENSE-APACHE) 许可。[22 项锁定的第三方依赖](docs/dependencies.csv)遵循各自许可。
