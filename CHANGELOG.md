# Changelog · 变更记录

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
