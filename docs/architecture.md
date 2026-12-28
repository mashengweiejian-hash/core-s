# 从 Cargo 工作区到可复核的结论

一个检查由 Cargo 的实际依赖图、所选规则、源码快照和工具链共同确定。先确认工作区能编译，再判断声明的义务。成功后才向查询者提供已认证的摘要。行为验证另需一个可执行的参考模型。

## 五个包各自负责什么

| 包 | 输入和职责 | 入口 |
|---|---|---|
| core-spec | 属性语法与共享契约表示 | [lib.rs](../crates/core-spec/src/lib.rs) |
| core-contracts | 校验声明、透传业务代码，为稳定动作标识生成编译期绑定 | [lib.rs](../crates/core-contracts/src/lib.rs) |
| core-engine | 符号绑定、控制流与数值关系、跨包摘要和候选操作 | [proof.rs](../crates/core-engine/src/proof.rs) · [operations.rs](../crates/core-engine/src/operations.rs) |
| core-verify | 有界动作域、适配器通讯、行为裁判、同因缩减与重放 | [lib.rs](../crates/core-verify/src/lib.rs) |
| cargo-core | Cargo 图与信任、快照、候选预演、查询、反例存储和 CLI | [main.rs](../crates/cargo-core/src/main.rs) |

## 检查一条资源路径

以 [transfer::admit](../examples/file-link/transfer/src/lib.rs) 为例。文件租约和连接租约分别按值传入。声明 `must_consume` 后，检查器在受支持的每条可达退出路径跟踪尚未归还的对象。提前返回和 `?` 的错误出口同样承担义务。事件日志里出现数字 2 不能证明文件租约到达了 `Released`。

1. [project.rs](../crates/cargo-core/src/project.rs) 依据 Cargo 包标识、目标与依赖别名绑定源码。缺失或歧义的绑定会阻止认证。
2. [walk](../crates/core-engine/src/walk.rs) 处理控制流、分支事实与赋值失效。对受支持的整数运算，先确定溢出边界再传播差分关系。有限投影、部分组合子及资源中性的范围与切片循环可参与检查。能力之外的路径返回 `UNKNOWN`。
3. 对 `MUST_EXIT`，[候选生成](../crates/core-engine/src/operations.rs) 核对可见性、作用域、实参与已认证的终态。[预演](../crates/cargo-core/src/preview.rs) 在工作区同级的临时副本中尝试插入调用，重新做 Cargo 和静态检查。调用者要有父目录写权限。v0.3 的 [v2 视图](v0.3/M3.md) 还可在直接调用点预演项目显式声明的替代操作。未确认的操作不应当作修复依据。
4. 候选能归还资源，仍可能带来重复事件。按[行为协议](protocol.md)比较独立参考结果，决定应替换哪一行。工具不会自动改写业务工作区。

## 认证范围

- 受检单元为 Rust 2021 或 2024 的库，按受检根及其依赖为单位。可用 `[package.metadata.core]` 中的 `role = "cli"` 标识单二进制外围。外围不计入静态根。用 `coverage` 查覆盖数，用 `query` 查具体符号。
- 文件描述符、TCP、调度、适配器和业务参考模型依赖宿主。`file-link` 的 L1 检查租约与计划，宿主测试另行验证文件锁和回环连接。不能将这些结论推广到任意操作系统故障。
- 任意过程宏、复杂异步或别名、未建模库调用、工作区构建脚本及不支持的目标不在承诺范围。先隔离出小的受检库，保留外围的普通 Rust 测试。
- 默认规则为 `v0.8`。显式指定 `--rules v0.1`、`--rules v0.2`、`--rules v0.3`、`--rules v0.4`、`--rules v0.5` 或 `--rules v0.6` 可复查对应版本的历史判定。只有 v0.1 不接受 `entry` 属性。六套规则均校验 SDK 身份。
- [v0.6 矩阵](v0.6/capabilities.md)覆盖可唯一绑定的静态调用、带字段枚举、所有权移动、局部析构及受限容器和迭代器操作。`String` 的容量按字节计算。通过别名写入后必须重新证明受影响的事实。销毁对象不会自动解除资源义务。浮点运算的效应判定不保证结果有限或无舍入误差。

## 身份、缓存和撤证

[信任表](../crates/cargo-core/src/trust.rs) 把 `core-contracts` 和 `core-spec` 作为配对的工具依赖，按版本、来源、清单及源码 SHA-256、目标和依赖边验收。允许经过核对的 0.8.0、0.7.0、0.6.0、0.5.0、0.4.0、0.3.0、0.2.1 和 0.2.0 路径布局、对应版本的 Cargo 规范化打包布局，以及两套固定的 0.1.0 路径组合。各版本及来源的组件不可混搭。第三方解析依赖仅接受列出的来源和版本。升级时需要重新审查，不能以包名相同代替校验。

[快照](../crates/cargo-core/src/snapshot.rs) 覆盖源文件、清单、锁文件、实际绑定、选择参数、工具与规则身份。默认在 Cargo 目标目录的 `core/v1/` 下维护证据。这里的 v1 是存储格式。写入前后会重新确认输入，失败撤销旧的成功视图。查询携带过期快照时返回 `STALE`。原生构建使用按快照隔离的包装器。Unix 使用临时链接，Windows 使用自身可执行文件透传，无需符号链接。结束时仅清理本次持有的通道。删除整个目标目录也会删除本地反例。

## 信任边界

Cargo、工具链、依赖缓存、工作区、测试适配器及本地存储均需可信。工具会编译并运行项目代码，静态规则和输出过滤都不提供操作系统沙箱。审查外来补丁时另用无凭据、限制网络和文件访问的隔离环境，先检查 Cargo 配置与可执行入口。

默认 JSON 可能含私有路径、警告和内部符号。隔离 Agent 只从受信执行方接收 [agent.py](../skills/core-rust/scripts/agent.py) 根据[公开策略](../skills/core-rust/core-public.example.json)生成的 `core.public.v1` 视图、显式启用的 `core.public.v2` 检查视图、`core.public.v3` 视图或脱敏的 `core.diff.v1`。使用 v0.6 的受限代理时，每次调用都要显式选择规则，详见[协议](protocol.md)。将执行脚本和策略置于 Agent 不可改写的位置，禁止其读取工作区原始输出与证据。过滤后的空列表不能用来证明不存在调用者或合法操作。

## 研发记录

[v0.3 研发方案](v0.3/PLAN.md)和[验收矩阵](v0.3/GATES.md)记录版本切换前的范围和条件。当前已发布版本的能力和命令以本文及[协议](protocol.md)为准。
