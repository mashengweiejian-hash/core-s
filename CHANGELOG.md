# Changelog · 变更记录

## 1.0.0

- [Release notes](docs/v1.0/RELEASE.md). The default rules are v1.0. Use `--rules v0.8` for compatibility and the archived v0.8.0 CLI for older receipts.
- [发行说明](docs/v1.0/RELEASE.md)。支持三种裸机目标、混合工作区定向选库、固有方法契约和定长数组处理。参数错误不再回填默认规则。

## 0.8.0

### English

**[Core S 0.8.0](docs/v0.8/RELEASE.md) defaults to `v0.8`.** Select `v0.1` through `v0.6` explicitly for earlier rules. `--rules v0.7` returns `BAD_RULES`.

- Check `no_std` libraries using `core` or restricted `core + alloc` on `aarch64-unknown-none` and `x86_64-unknown-none`. L1 covers declared library contracts. It makes no claim about boot, linking, multicore behavior or hardware correctness.
- Fixed arrays, RingBuffer fields and read-only iteration brought the fixed kernel sample to **32/40 (80%) decided** on each target, with 27 proved, five rejected and eight unknown. See the separate [80-row OS matrix](docs/v0.8/capabilities.md).
- CLI, diff, serve and LSP distinguish V/T/U/F. Externally reviewed `SpinLockGuard` and `IrqGuard` boundaries count as trusted (T). Only V counts towards the independent proof rate. A comparable V → T regression blocks the PR.
- [RC #2](docs/v0.8/RELEASE.md) passed in one coordinated run on Linux, Windows and Apple Silicon macOS. Linux checked 3,048 historical cases, macOS sampled 24. Both ran 21 counterexamples and three binding checks. Shared Windows `reuse-concrete` P95 was 839.371 ms. The shared-host gates passed. A GitHub metadata read recovered after about 5.7 s.

### 简体中文

**[Core S 0.8.0](docs/v0.8/RELEASE.md) 默认使用 `v0.8`。** 可显式选择 `v0.1` 至 `v0.6`，`--rules v0.7` 返回 `BAD_RULES`。

- 在 `aarch64-unknown-none` 和 `x86_64-unknown-none` 上检查纯 `core` 与受限 `core + alloc` 的裸机库。L1 只覆盖声明契约的库级入口，不保证整机启动、链接、多核或硬件正确性。
- 定长数组、RingBuffer 字段和只读遍历使固定内核样例在各目标的静态可裁决率达到 **32/40（80%）**，其中 27 项证明、5 项拒绝、8 项未知。另见 [80 项 OS 矩阵](docs/v0.8/capabilities.md)。
- CLI、diff、serve、LSP 全程区分 V/T/U/F。仓外受审的单态 `SpinLockGuard` 与 `IrqGuard` 边界记为 T，独立证明率只计 V。可比 PR 的 V → T 退化会阻断。
- [RC #2](docs/v0.8/RELEASE.md) 同批通过 Linux、Windows 和 Apple Silicon macOS 验收。Linux 完整核对 3,048 项历史，macOS 抽检 24 项，各另验 21 个反例及 3 条绑定。共享 Windows 的 `reuse-concrete` P95 为 839.371 ms，共享宿主硬线全过。一次 GitHub 元数据读取异常约 5.7 秒后恢复。

## 0.7.0

### English

CLI, SDK and VS Code extension 0.7.0 ship together. Proof rules still default to `v0.6`. Choose `v0.1` through `v0.5` explicitly for earlier decisions. `--rules v0.7` is invalid.

- **Check on save.** [`cargo core lsp`](docs/v0.7/LSP.md) and the [VSIX](docs/v0.7/VSCODE.md) show diagnostics, contracts, witnesses and affected callers. Edits revoke old evidence immediately. The extension starts no tools in untrusted workspaces.
- **Reuse work.** [`cargo core serve --stdio`](docs/v0.7/SESSION.md) merges equivalent requests, supports cancellation and isolates workspaces. [Tool and metadata reuse](docs/v0.7/REUSE.md) and a lighter Windows compiler wrapper preserve the full Cargo check and durable cache writes.
- **Review changes.** A [PR gate template](docs/v0.7/PR_GATE.md) checks committed revisions. The [local read-only AI interface](docs/v0.7/READONLY.md) filters existing receipts without starting tools or calling models.
- **Compatibility.** General CLI argument errors omit `rules` when parsing fails. A valid v0.6 selection still appears on runtime errors.
- **Acceptance.** [RC #5](docs/v0.7/RC.md) passed all required stages on the same candidate in one coordinated run. Linux checked 3,048 historical cases and macOS sampled 24. Both ran 21 replay cases and three v0.6 binding checks. The Windows service met the 500 ms median challenge in all four comparisons. On the shared runner, `published/concrete` P95 was 1,213.075 ms. The report lists optional goals without dedicated measurements.

### 简体中文

CLI、SDK 与 VS Code 扩展同步发布 0.7.0。默认证明规则仍为 `v0.6`，可显式选择 `v0.1` 至 `v0.5`，不接受 `--rules v0.7`。

- **保存复查。** [`cargo core lsp`](docs/v0.7/LSP.md) 与 [VSIX](docs/v0.7/VSCODE.md) 展示诊断、契约、违规路径与受影响入口。编辑立即撤证，未信任工作区不启动工具。
- **复用与取消。** [`cargo core serve --stdio`](docs/v0.7/SESSION.md) 合并等价请求、支持取消并隔离工作区。[工具与元数据复用](docs/v0.7/REUSE.md)及 Windows 编译包装器优化保留完整 Cargo 检查与持久缓存同步。
- **协作。** [PR 门禁模板](docs/v0.7/PR_GATE.md)比较已提交修订。[本地 AI 只读接口](docs/v0.7/READONLY.md)过滤已有收据，不启动工具或调用模型。
- **兼容性。** 通用 CLI 参数解析失败时错误对象省略 `rules`。合法选定 v0.6 后发生运行期错误，仍保留规则身份。
- **验收。** [RC #5](docs/v0.7/RC.md) 同提交同批三端必过项全部通过。Linux 完整核验 3,048 项历史，macOS 抽检 24 项，二者各完成 21 项反例与 3 项 v0.6 重放绑定。Windows 四格均达到 500 ms 中位数挑战目标，共享宿主 `published/concrete` P95 为 1,213.075 ms。报告另列未单测的非阻断挑战项。

## 0.6.0

### English

The default rules are now `v0.6`. The CLI and SDK ship together as 0.6.0. Select `--rules v0.1` through `--rules v0.5` to inspect an earlier result. Refresh the snapshot after changing rules. The original five commands still default to `core.agent.v1` for local JSON.

- **Static calls and cleanup.** Follow uniquely bound trait implementations and concrete generic calls. Track active variants, moves, temporaries, overwrites, early exits and implicit `Drop`. A resource that leaves scope still has to satisfy `must_consume`.
- **Containers and iteration.** Check spare capacity in a standard vector and byte capacity in a string. Writes can invalidate earlier length and borrow facts. An unconsumed `map` leaves its callback dormant. A consuming operation such as `any` can expose an allocation.
- **Analysis limits.** Supported primitive floating-point operations are checked for panic and allocation effects only. Open dispatch, unsupported aliases and unproven loop invariants can yield `UNKNOWN`.
- **Evidence.** The [public matrix](docs/v0.6/capabilities.md) matched 199/199 expected outcomes. Of 92 previously unknown roots in the expansion group, 34 gained proofs and six exposed violations, with no new unknowns. The stricter count is 38/92 after excluding two witnesses that depend on inconsistent internal fields. In the Unix byte environment, `pkg-config` P3 can panic. Windows retains `UNKNOWN`.
- **Acceptance.** [Linux and Windows CI and a separate Mac run](docs/v0.6/RC.md) used the same candidate, workflow revision and joint lock. All three met the required cost gate. The Windows one-edit medians were 628.53 ms for starter and 625.79 ms for concrete, both above the 500 ms stretch target.

### 简体中文

CLI 与 SDK 同步升级至 0.6.0，默认规则改为 `v0.6`。可用 `--rules` 选择 `v0.1` 至 `v0.5`。切换后重新检查并获取快照。原五命令的本地 JSON 仍默认使用 `core.agent.v1`。

- **静态调用和清理。** 沿唯一绑定的 Trait 实现和具体化泛型检查调用，追踪枚举活动变体、移动、临时值、覆盖写、提前退出和隐式析构。离开作用域不会自动解除 `must_consume` 义务。
- **容器与迭代。** 检查标准向量的剩余容量和字符串的字节容量。写入可能使既有长度与借用事实失效。未消费的 `map` 不执行回调，追加 `any` 等消费操作后可能触发分配。
- **分析边界。** 对受支持的原生浮点运算只判断恐慌与分配效应。无法绑定的动态派发、子集外别名和未证循环不变量可能产生 `UNKNOWN`。
- **公开证据。** [能力矩阵](docs/v0.6/capabilities.md) 199/199 项符合预期。扩展组 92 个原未知入口中，34 个获得证明，6 个确认违规，新增未知为 0。扣除两项依赖内部字段不一致的反例后，严格口径为 38/92。Unix 环境变量允许非 Unicode 字节时 `pkg-config` P3 可达恐慌，Windows 保留 `UNKNOWN`。
- **联合签收。** [Linux、Windows CI 与单独执行的 Mac 验收](docs/v0.6/RC.md)采用同一候选提交、编排和联合锁。三端成本门槛均通过。Windows 单改复查中位数分别为 starter 628.53 ms、concrete 625.79 ms，均未达到 500 ms 挑战目标。

## 0.5.0

### English

A passing check only covers the contract that is still there. **`cargo core diff --base main`** compares committed revisions and identifies lost guarantees, weaker evidence and removed adapter bindings. In the [public demo](https://github.com/mashengweiejian-hash/core-s/blob/v0.5.0/docs/v0.5/diff.md), an edit drops `no_alloc`. Both checks still pass. The diff exits 1 and shows the affected callers.

```text
meter::write_page → meter::write_page  [verified → verified]
  regressions  NO_ALLOC_REMOVED
  base  meter::save → meter::store → meter::write_page
  head  meter::save → meter::store → meter::write_page
```

Use `--json` for local processing and `--pr` for a filtered local summary. Neither posts a comment. L2 availability and bindings are compared with `executed=false`. Run `verify` to test behavior.

- **Onboarding.** `cargo core doctor` reads project metadata. `cargo core init` previews the SDK patch. After review, `--apply` updates the manifest idempotently. You choose which code to annotate.
- **Reproduction.** With locked dependencies cached, `cargo test --locked -p core-engine --test contracts` reproduces [72/72 expected results](https://github.com/mashengweiejian-hash/core-s/blob/v0.5.0/docs/v0.5/capabilities.md) across two rulesets. Expected violations and unknowns count as correct results.
- **Real libraries.** On the fixed set of 13 previously unknown roots, eight gained independent proofs and one exposed an integer overflow risk. Four `pkg-config` roots remain unknown. This **69.23%** net resolution rate concerns three projects with unchanged function bodies. Reviewed file attributes and host `#![no_std]` libraries are supported within the subset. A reachable `panic!("...")` can violate `no_panic`. Empty `vec![]` and scalar `vec![x; 0]` need no allocation, but `vec![Box::new(x); 0]` still evaluates its element.
- **Compatibility.** Default rules move to `v0.5`. Earlier rules from `v0.1` to `v0.4` remain selectable. [RC evidence](https://github.com/mashengweiejian-hash/core-s/blob/v0.5.0/docs/v0.5/RC.md) combines Linux and Windows CI with a separate Apple Silicon run on the same candidate.

### 简体中文

AI 编辑删掉 `no_alloc` 后，新旧两版的 `check` 都可能通过。**`cargo core diff --base main`** 会报告 `NO_ALLOC_REMOVED`，沿上方调用链列出受影响的上游，并以 1 退出。默认比较已提交的 `main` 与 `HEAD`，不含工作区修改。`--json` 仅供本地，`--pr` 生成脱敏摘要，不自动发帖。L2 只比声明与绑定，`executed=false`，行为需要另跑 `verify`。

- **低摩擦接入。** `cargo core doctor` 只读体检，`cargo core init` 默认预览。审阅后加 `--apply` 幂等更新清单，源码注解由开发者决定。
- **公开复现。** 依赖已缓存时，一条 `cargo test --locked -p core-engine --test contracts` 离线复核双规则矩阵，72/72 符合预期，含应拒绝与应未知的样本。
- **真实项目。** 三个工程原函数体不变。固定的 13 个未知入口中，8 个独立证明，1 个检出整数溢出风险，4 个 `pkg-config` 入口仍未知。净解决率 **69.23%** 仅适用于这批入口。新增受审文件属性、宿主 `#![no_std]` 子集及带消息 `panic!` 诊断。空向量与标量零次重复无需分配，`vec![Box::new(x); 0]` 仍会求值。
- **签收与兼容。** 同一候选的 Linux、Windows 云端记录与独立 Apple Silicon 批次联合签收。默认规则切到 `v0.5`，保留 `--rules v0.1` 至 `v0.4`。

### Install · 安装

From the trusted `v0.5.0` checkout with cargo-binstall installed, select the native binary for Linux x86_64 GNU, Windows x86_64 MSVC or Apple Silicon macOS.

```sh
cargo binstall --manifest-path crates/cargo-core/Cargo.toml --strategies crate-meta-data --no-confirm cargo-core
cargo core --version
```

[Installation and checksum verification · 安装与校验](https://github.com/mashengweiejian-hash/core-s/blob/v0.5.0/docs/protocol.md). Distribution is via GitHub Releases. 本次通过 GitHub Releases 分发，五包均未上传 crates.io。

## 0.4.0

### English

Core S 0.4.0 brings path-sensitive Rust contracts into mixed-dependency crates. Keep the DTOs and serialization in the same package as your checked state machine. In [invoice-import](examples/invoice-import), three roots are independently verified. The fourth, `pricing::quote`, depends on an explicitly approved `trusted_boundary` and stays **CONDITIONAL** (strict exit 2). A build approval alone never proves a call safe.

- The CLI now defaults to `v0.4` rules. Pin `--rules v0.1`, `--rules v0.2` or `--rules v0.3` for older decisions. The default JSON view stays `core.agent.v1`. Opt into `core.agent.v3` for mixed workspaces, per-root evidence, invariant verification and advisory checks. The broker retains public v1/v2 and negotiates `core.public.v3` per request.
- Reuse reviewed dependencies in isolated previews. Use `check --stats --preview-stats` for measurements or `--preview-cache off` for a cold preview. Passing paths do no extra candidate builds. Repeated arithmetic facts share a budget slot only while operand identities remain valid.
- `verify --mode invariant` tests declared properties without a mirror model. `l2_bindings` pins the adapter for suggestions. No fallback occurs after a protocol mismatch. `--advisory` changes the effective check exit only for explicitly approved exceptions. It cannot create a proof.

[M4 batch H](https://github.com/mashengweiejian-hash/core-s/actions/runs/51308602999) tested candidate `6bb27ce` with explicit v0.4 rules before the release switch. Linux and Windows used GitHub Actions. Apple Silicon macOS ran locally. These are fixture results, not a performance guarantee for other projects.

| Measurement | Result |
|---|---|
| 144 shared cases on three hosts | 432/432 matched the independent expectations |
| Four rule sets on Linux and macOS | 4,016/4,016 regression checks and 42/42 versioned replay and rejection checks |
| Warm previews, one or two candidates | Median time fell 64.9%–85.6% versus v0.3.0 on the same host |
| Mixed workspace with L2 | Median time fell 55.4%–86.5% with reuse enabled versus disabled on the same candidate |
| Hand-maintained L2 adapter lines, three examples | 186 to 81, down 56.45%. Undeclared behavior still requires a reference model or separate tests. |

**Limits.** Fully cold single-candidate runs cost 6.91%–15.33% more while populating the pool, within the registered limit. The Mac monitor saw external compilation in 31/1,252 samples during the early cold and native-cache PASS phases. All samples were retained. Only GitHub Releases distributes source and prebuilt archives. No crates.io publication is included. Internal phase timing in `worker.rs` is deferred beyond 0.4.0.

### 简体中文

Core S 0.4.0 支持在混合依赖的 Rust 包里检查契约。状态机可以和 DTO、序列化代码共存。[invoice-import](examples/invoice-import) 的四个入口中，三个独立通过静态检查。`pricing::quote` 依赖显式审批的 `trusted_boundary`，仍为 **CONDITIONAL**，严格退出码为 2。构建许可不会为外部调用背书。

- 默认规则切换至 `v0.4`，可用 `--rules v0.1`、`--rules v0.2` 或 `--rules v0.3` 复现旧判定。默认 JSON 视图仍为 `core.agent.v1`。混合工程、逐根证据、轻量验证与软门禁使用 `core.agent.v3`。公开过滤器保留 v1/v2，按次协商 `core.public.v3`。
- 隔离预演复用已审依赖。`check --stats --preview-stats` 查看耗时，`--preview-cache off` 关闭复用。通过路径不额外构建候选。重复算术事实只在操作数身份不变时共用预算。
- `verify --mode invariant` 无需镜像参考模型，只核验声明的性质。`l2_bindings` 固定建议所用的适配器，协议错配不会降级。`--advisory` 只调整获批例外的实际检查退出码，不能产生证明。

[M4 H 批](https://github.com/mashengweiejian-hash/core-s/actions/runs/51308602999) 在发版切换前针对候选 `6bb27ce` 显式使用 v0.4 规则。Linux 与 Windows 来自 GitHub Actions，Apple Silicon macOS 在本机实测。结果仅适用于这些试件，其他工程需独立测量。

| 测量项 | 结果 |
|---|---|
| 三端共享 144 题 | 432/432 次执行符合独立预期 |
| Linux 与 macOS 的四版本对照 | 4,016/4,016 回归无漂移，42/42 版本化重放与拒绝校验通过 |
| 单、双候选热检 | 同机对照 v0.3.0，耗时中位数降低 64.9%–85.6% |
| 绑定 L2 的混合工程 | 同一候选开关复用对照，耗时中位数降低 55.4%–86.5% |
| 三工程 L2 适配器手工维护行数 | 186 降至 81，减少 56.45%。未声明的行为仍需参考模型或独立测试。 |

**局限。** 首次建池使全冷单候选耗时增加 6.91%–15.33%，在预登记上限内。Mac 早段全冷和保留原生缓存的 PASS 阶段，监测记录有 31/1,252 次采样发现外部编译活动。全部样本保留。当前仅通过 GitHub Releases 分发源码和预编译包，未上架 crates.io。`worker.rs` 内部阶段计时诊断留待 0.4.0 之后处理。

## 0.3.0

### English

Core S now checks Rust contracts on native Windows x86_64 MSVC alongside Linux x86_64 GNU and Apple Silicon macOS.

- **Upgrade** the CLI and SDK together. The five crates and four example workspaces use 0.3.0. Reviewed older SDK pairs remain trusted. The default rules are `v0.3`. Use `--rules v0.1` or `--rules v0.2` for previous semantics. Exit codes are unchanged.
- **Check more Rust** with grouped imports, restricted matches, nested field updates, guarded integer arithmetic, limited error conversion, fixed windows and checked signed reductions.
- **Choose the feedback**. The default `core.agent.v1` remains compatible. Use `cargo core check --json --schema core.agent.v2` to distinguish cleanup insertions from explicitly declared alternatives for `ALLOC` and `PANIC`. Review each edit and verify behavior.

[Locked M4 results](https://github.com/mashengweiejian-hash/core-s/blob/95da66d190ceff19b4d81a43076e5b021f0a027a/docs/v0.3/m4/REPORT.md) for `679ddb2` with `--rules v0.3` show 102/102 shared cases on each platform. On 70 semantic cases, `UNKNOWN` fell from 66 to 14 (−78.79%). Three unchanged function bodies (`has_separator`, `top_up`, `net`) passed L1 in annotated copies. Linux and local Apple Silicon macOS each had zero drift on 1,473 G2 checks. Windows ran its applicable suite.

Warm passing checks took 0.8%–5.1% longer at the median. Linux and macOS used v0.2.1 as baseline. Windows used M1 (`362fda9 --rules v0.2`) because v0.2.1 stopped at SDK path validation. One or two isolated resource previews took about 3–7 seconds. Use `cargo core check --json --no-suggestions` for frequent checks. Safe build reuse is planned. Repeated dynamic arithmetic can exhaust `DYNAMIC_LIMIT` and produce `UNKNOWN` even on safe paths.

### 简体中文

Core S 新增 Windows x86_64 MSVC 原生支持，继续支持 Linux x86_64 GNU 与 Apple Silicon macOS。

- **升级**时建议同步更新 CLI 与 SDK。五包和四工程统一为 0.3.0，保留旧版受信配对。默认规则改为 `v0.3`，可通过 `--rules v0.1` 或 `--rules v0.2` 复现旧语义，退出码不变。
- **检查范围**扩展到分组导入、受限匹配、嵌套写入、有守卫的整数运算、受限错误转换、固定窗口与有符号安全归约。
- **反馈选择**保留默认 `core.agent.v1`。使用 `cargo core check --json --schema core.agent.v2`，区分资源归还插入与项目显式声明的 `ALLOC`、`PANIC` 替代操作。每次修改仍需审查和验证业务行为。

[M4 锁后实测](https://github.com/mashengweiejian-hash/core-s/blob/95da66d190ceff19b4d81a43076e5b021f0a027a/docs/v0.3/m4/REPORT.md) 使用 `679ddb2` 与 `--rules v0.3`，三端共享现场各 102/102。70 个语义现场的 `UNKNOWN` 从 66 降到 14（净降 78.79%）。`has_separator`、`top_up`、`net` 在副本中保持原函数体并通过 L1。Linux 和本机 Apple Silicon macOS 各 1,473 项 G2 主项零漂移。Windows 执行适用矩阵。

成功热检中位数增加 0.8%–5.1%。Linux 与 macOS 对照 v0.2.1。Windows 上 v0.2.1 在 SDK 路径校验处停止，仅与 M1（`362fda9 --rules v0.2`）对照。单、双资源候选隔离预演耗时约 3–7 秒，高频检查建议用 `cargo core check --json --no-suggestions`，下一步优先优化安全构建复用。重复动态运算可能耗尽 `DYNAMIC_LIMIT`，安全路径也会保守返回 `UNKNOWN`。

## 0.2.1 · 2026-12-17

### Linux compatibility / Linux 兼容性

- Cargo now invokes the workspace wrapper as `<snapshot>/env`. This fixes dispatch on Linux systems that select a utility by its executable name and keeps native artifacts isolated by snapshot.
- Cargo 工作区包装器改用 `<snapshot>/env`，修复 Linux 多调用程序按文件名分派失败的问题。保留快照隔离、链接目标校验与清理，新增目录重定向、等长改写与时间戳回退测试。
- Cargo failures expose fixed diagnostic categories without forwarding raw stderr. The five crates and four examples use 0.2.1. The CLI retains the reviewed 0.2.0 and historical 0.1.0 SDK pairs.
- Cargo 异常只输出固定分类。五个工具包和四个示例同步升级，保留已审核的旧版 SDK 配对。默认规则仍为 `v0.2`，兼容模式仍为 `--rules v0.1`。

## 0.2.0 · 首次公开版本

### 面向开发者

- `MUST_EXIT` 返回经调用点编译和静态检查的 `available_operations`，含消耗对象、实参、调用路径与可建立的终态。可用 `--allow-operation` 收窄候选。
- `entry` 为有界验证提供编译期符号绑定。保持动作标识时，纯函数改名无需同步修改适配器字符串。
- 增加有限的嵌套字段投影、Option 和 Result 组合子、资源中性循环与切片及整数原语摘要。无法证明的路径仍返回 `UNKNOWN`。
- 提供四个独立工作区、可重放故障演示、Agent 技能和按公开策略裁剪的输出。

### 兼容性与发行

- 五个包统一到 0.2.0。CLI 可独立安装，按版本、来源和内容校验配套宏与契约解析器。支持已复核的两套历史路径布局，拒绝不完整和混搭组合。
- 默认规则 `v0.2`，可选 `--rules v0.1`。历史 100 项控制中，默认规则仅有 `u32::count_ones` 和资源中性的 `for _ in 0..n {}` 从未知升级为通过。旧规则不能处理新 `entry` 属性。
- Agent JSON、行为适配器及证据存储继续沿用第 1 版格式。工具或规则变化将使旧查询快照失效。详见[升级说明](docs/build.md)。

## 0.1.0 · 早期工程基线

已有 Cargo 跨包契约检查、语义查询与变更影响、行为反例缩减和原编号重放。初始试点为本地作业队列。
