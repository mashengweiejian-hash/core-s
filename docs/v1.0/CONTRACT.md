# Core S 1.0 公开契约 · G3 冻结清单

本页与[差异接口](DIFF.md)、[会话与编辑器](SESSION.md)、[资源边界](GUARDS.md)、[兼容和回滚](MIGRATION.md)合为一份规范。[1.0.0 发行版](RELEASE.md)默认选择 `v1.0`，保留显式 `--rules v0.8`。[规划](PLAN.md)与[验收门槛](GATES.md)给出范围。下表逐项指定可复核的正反对照，运行成绩属于各次独立验收记录。

|签收项|正控|拒绝对照|执行依据|
|---|---|---|---|
|CLI、退出码与 v1|两代同身份复查|退役、缺值、重复、错误目标|[参数](../../crates/cargo-core/tests/parse_errors.rs)|
|v2 与 v3|同身份覆盖、显式建议、受限投影|伪造规则、旧客户端选库|[规则](../../scripts/check_rules.py)与[SDK](../../scripts/check_sdk.py)|
|差异 v1|同规则比较已提交修订|解析阶段无规则、运行阶段有规则|[差异](../../scripts/check_diff.py)与[迁移](../../scripts/check_migration.py)|
|会话 v1、LSP、VS Code|已保存同代证据|撤权、迟到、旧代、能力不足|[会话](../../scripts/check_session.py)与[选库](../../scripts/check_library.py)|
|Guard|独立审批后 T|错对象、撤权、遗忘、空析构|[边界](../../scripts/check_guards.py)与[方法](../../scripts/check_semantics.py)|
|两代承诺与回滚|离线复现、原包冷检|跨身份、篡改、旧 SDK 越权|[迁移](../../scripts/check_migration.py)与[公开队列](../../scripts/g5_public/check.py)|

## 命令与范围

命令前缀为 `cargo core` 或直接执行 `cargo-core`。布尔开关缺省关闭。规则只允许一次 `--rules v0.8` 或 `--rules v1.0`，开发和 RC 省略取 `v0.8`。`--version` 单独使用。命令后先给必需位置参数，再给适用于该命令的选项。规则区分大小写。参数非法时不建立证明身份。

|入口|必需输入|可选输入与约束|成功结果|
|---|---|---|---|
|check|无|`--cold` 强制冷检，`--stats` 请求缓存信息，`--no-suggestions` 关闭建议|L1 覆盖、诊断与快照|
|query、impact|唯一符号或受支持的边界键|`--snapshot` 锁定先前快照，自动化必须回传|`result` 给出证据或反向影响路径|
|verify|受支持的根|`--seed` 为 u64，缺省沿用适配器的固定试验设置|L1 前提及有界 L2|
|replay|`ce_` 加记录字节的 64 位十六进制 SHA-256|同一工具、规则、SDK、适配器与身份|复现状态、原快照与最小序列|
|doctor、init|无|可指定 `--manifest-path`、`--sdk`，init 默认预览，`--apply --expect <摘要>` 绑定实际变更|v3 勘察或方案，`executed=false`、`certified=0`|
|diff|`--base <修订>`|见[差异契约](DIFF.md)|core.diff.v1|
|serve、lsp|前者要求 `--stdio`，后者无参数|在协议内选规则|见[会话契约](SESSION.md)|

检查类操作默认从当前 Cargo 项目解析清单、宿主、dev 配置及默认 features。可选 `--manifest-path`、`--target`、`--features`、`--no-default-features`、`--all-features`、`--profile`、`--release`、`--workspace`、`-p` 或 `--package` 受构建与选择约束。禁止互斥组合、隐式安装和自定义目标。裸机只接受获准 dev 构建，`v0.8` 支持 `aarch64-unknown-none` 和 `x86_64-unknown-none`，`v1.0` 增加 `aarch64-unknown-none-softfloat`。定向选择只在后一规则下以目标、包和 `--lib` 一起提交。使用实际解析 feature 集、工具链声明与目标库摘要，按[选库约束](M1.md)核对。完整性只针对选定库，报告 `coverage.scope.selected`、`uncovered` 和 `workspace_complete=false`。交叉目标的 `l2.executed=false`。

## 本机 JSON 与错误优先级

加 `--json` 后读取 stdout 的单一对象。识别 `schema`、`command`、`status` 后才读可选字段。以进程退出码和严格结果为准。字段缺失不得解释成空证明。以下给出字段投影，路径、标识及诊断载荷由本地工具产生。

|视图|选择与适用范围|必需与条件字段|
|---|---|---|
|core.agent.v1|五个检查类命令默认，省略 `--schema`|必有 schema、command、status、diagnostics。完成协商有 rules，有效检查有 snapshot、coverage。失败前置不得依靠 snapshot。成功查询附 result，行为操作附 l1、l2|
|core.agent.v2|仅 `check --schema core.agent.v2`，两代均可|沿用 v1，按诊断附操作建议。支持受限操作策略和预览限制。不得借此请求混合选库或边界展示|
|core.agent.v3|`--schema core.agent.v3`，定向选库强制使用；doctor、init 独立形态|完整 L1 报告含 rules、snapshot、coverage、roots、diagnostics、strict_exit_code、effective_exit_code。按操作返回 result、platform、l2、cache；勘察和初始化改用 exit_code、blockers、计划或工具清单|
|公开投影|受信执行方指定仓外策略和可见范围|只允许白名单字段。只读入口拒绝写入、执行、规则不匹配及不能表示的等级。投影失败即停止，禁止转发原始回包|

`coverage` 的完整 v3 清点满足 `R = V + T + U + F`，未受检支持项和跳过项另列。根记录保留 grade 与 evidence，依据为空或清点不全不能宣告通过。诊断以 code、reason、severity、symbol、span、path 为定位依据。`--stats` 的 cache 只用于观测，STALE 不能返回旧 result。建议与 `--advisory` 不改变严格判定，`--invariant` 与软门禁仅在 v3 有效。旧视图发现必须用 v3 的输入时返回 UNKNOWN，依据为 `REQUIRES_CORE_AGENT_V3`。

|退出码|解释|消费方式|
|---|---|---|
|0|PASS、BOUNDED_PASS、成功查询或勘察|保存范围与身份，有界通过只限已测序列|
|1|REJECT、COUNTEREXAMPLE|保留确证位置与见证，修复后新检|
|2|UNKNOWN、CONDITIONAL、STALE、NOT_FOUND、AMBIGUOUS、NOT_RUN|撤回通过标记，补齐前提或重新取证|
|3|ERROR|先修正语法、工具或存储错误，禁止自动换规则|

按命令及位置参数、从左至右的选项、组合约束、环境和绑定、快照、L1、L2 顺序处理。已知违反不能被未知项覆盖，未获完整 L1 不进入 L2。命令参数失败没有 rules、缓存和快照。例 `check --json --rules v0.6` 退出 3，投影 `{"schema":"core.agent.v1","status":"ERROR","diagnostics":[{"reason":"BAD_RULES"}]}`。缺值为 MISSING_VALUE，重复为 BAD_ARGUMENT。成功选择后缺清单仍有 `"rules":"v0.8"`。正控 `check --json --rules v1.0` 对全 V 根返回 `{"status":"PASS","rules":"v1.0"}`。真实回包断言见上表。旧接口字段细节参见[协议参考](../protocol.md)，规则窗口、选库与错误包以本规范为准。
