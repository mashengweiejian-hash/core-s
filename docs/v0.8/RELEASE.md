# Core S v0.8.0 · OS library verification / OS 裸机库级验证

## English

Core S 0.8.0 checks annotated Rust library code for two 64-bit bare-metal targets, `aarch64-unknown-none` and `x86_64-unknown-none`. It supports pure `core` and a restricted `core + alloc` subset on stable Rust. L1 covers the selected library and its declared contracts. Kernel boot, final linking, multicore behavior and hardware correctness remain outside its scope. Cross-target checks do not execute L2.

### Upgrade and run

Use the CLI and SDK from the same 0.8.0 release. Install `core-s-0.8.0.vsix` with the matching CLI. Set `coreS.executable` in VS Code User Settings to the absolute path of the trusted executable outside the workspace. Select `coreS.bareTarget` and allow boundary display only for reviewed workspaces. An empty target selects the host.

The default changes from `v0.6` to `v0.8`. Pin any of `v0.1` through `v0.6` with `--rules` for historical comparisons. `--rules v0.7` returns `BAD_RULES`. General argument parsing failures omit the `rules` field. Recheck after changing the rule, target or SDK. With stable Rust, an installed CLI and a locked, offline-ready library, run the following from its workspace.

```sh
rustup target add aarch64-unknown-none x86_64-unknown-none
cargo core check --target aarch64-unknown-none --rules v0.8 --json
cargo core check --target x86_64-unknown-none --rules v0.8 --json
```

### What the evidence means

- Each host and target independently decided 32/40 (80%) of a fixed set of kernel logic cases. The breakdown was 27 proved, five rejected and eight unknown. Fixed arrays, RingBuffer fields and read-only iteration account for the gains. The rate applies only to these fixed cases.
- Reviewed monomorphic `SpinLockGuard` and `IrqGuard` boundaries require external, target-bound approvals. CLI, diff, serve and LSP distinguish PROVED (V), TRUSTED (T), UNKNOWN (U) and REJECT (F). Only V contributes to the independent proof rate. A complete workspace with T and no error, F or U is CONDITIONAL, strict exit 2. A V → T regression blocks a comparable PR.
- The Tock queue case connects cold checks, editor changes, committed PR comparisons and local read-only receipts. The separate v0.8 matrix matched 80/80 rows twice per host. The fixture keeps its reviewed 0.7.0 SDK manifests for reproducibility. The release separately checks the 0.8.0 SDK and packaged consumers.

### RC #2 evidence

[One coordinated run](https://github.com/mashengweiejian-hash/core-s/actions/runs/52308316847) qualified candidate `0cb2dfdf91321f0d079cd57a6551eb6655a77b28` on Linux, Windows and Apple Silicon macOS. The release commit changes the version and default rule after qualification. RC figures describe that candidate with explicit v0.6 performance controls.

Linux checked all 3,048 historical outcomes, including 45 registered v0.5 differences. macOS sampled 24, four per rule. Each also ran 21 counterexample replays and three binding checks, with zero unregistered differences. Windows completed its applicable suite. All service and CLI gates passed. Windows shared-host `reuse-concrete` P95 was **839.371 ms**, above the quiet-host 600 ms reference. Its P50 was 470.365 ms against a shared-host limit of 600 ms. One GitHub metadata read failed transiently and recovered after about 5.7 s. No test was rerun.

## 简体中文

Core S 0.8.0 在 stable Rust 上验证两种 64 位裸机目标的库级契约，支持纯 `core` 和受限的 `core + alloc`。在准备好锁文件与离线依赖的库工作区中，可用上方命令安装目标组件并分别检查。L1 只覆盖选中库的受检入口。跨目标不执行 L2，整机启动、最终链接、多核并发与硬件正确性均在范围之外。

### 升级与使用

CLI、SDK、VSIX 使用配套的 0.8.0。将 VS Code 用户设置中的 `coreS.executable` 指向工作区外可信 CLI 的绝对路径。通过 `coreS.bareTarget` 选择目标，留空检查宿主。仅在受信工作区显式开启边界展示，展示许可不能替代审批。

默认规则从 `v0.6` 切换为 `v0.8`，可用 `--rules` 显式指定 `v0.1` 至 `v0.6`。继续拒绝 `--rules v0.7` 并返回 `BAD_RULES`。普通参数解析失败不带 `rules` 字段。切换规则、目标或 SDK 后请重新检查。

### 结果解读

- 定长数组、RingBuffer 字段与只读遍历使固定 40 个内核逻辑样例的静态可裁决率达到 **32/40（80%）**。宿主和两个裸机目标分别计分，各有 27 项证明、5 项拒绝、8 项未知。该比例仅描述这组样例。
- 单态 `SpinLockGuard`、`IrqGuard` 需要仓外逐根审批并绑定目标。CLI、diff、serve 与 LSP 均区分已证明 V、受信 T、未知 U、拒绝 F。独立证明率只计 V。完整清点后含 T 且无错误、F 或 U 的工作区为 CONDITIONAL，严格退出码 2。可比 PR 的 V → T 退化会阻断。
- 同源 Tock 队列贯通冷检、编辑轨迹、已提交修订比较与本地只读收据。三端 v0.8 独立矩阵各两轮 80/80。冻结夹具保留已审核的 0.7.0 SDK 清单，发行门禁另验 0.8.0 SDK 与打包消费。

### RC #2 验收口径

候选 `0cb2dfd` 在同一批次通过 Linux、Windows 和 Apple Silicon macOS 验收。版本与默认规则在后续发行提交切换。RC 性能数据使用显式 v0.6 对照，单独记录 v0.8 双目标开销。

Linux 完整核验 3,048 项历史结果，含 v0.5 已登记差异 45 项。macOS 每版抽检 4 项，共 24 项。两端各另验 21 个反例与 3 条绑定，未登记差异为 0。Windows 完成适用全集。三端服务和 CLI 性能硬线全过。共享 Windows 的 `reuse-concrete` P95 为 **839.371 ms**，超过安静宿主 600 ms 参考值。该格 P50 为 470.365 ms，满足共享宿主 600 ms 硬线。GitHub 元数据读取曾短暂失败一次，约 5.7 秒后恢复，未重跑测试。

## Distribution / 发行物

[GitHub Release v0.8.0](https://github.com/mashengweiejian-hash/core-s/releases/tag/v0.8.0) · [Installation / 安装](https://github.com/mashengweiejian-hash/core-s/blob/v0.8.0/docs/protocol.md) · [v0.8 matrix / 独立矩阵](https://github.com/mashengweiejian-hash/core-s/blob/v0.8.0/docs/v0.8/capabilities.md)

The three native CLI archives, source tarball and VSIX are covered by `SHA256SUMS`. Verify its digest independently before installation. No crates.io upload. 三个平台的 CLI、源码包和扩展均由清单覆盖。请通过可信渠道独立核对清单摘要。所有第一方包保持 `publish = false`。
