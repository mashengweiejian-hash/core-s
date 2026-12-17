# 变更记录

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
