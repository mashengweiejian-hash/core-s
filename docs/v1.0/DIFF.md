# core.diff.v1 · 修订比较

[冻结清单](CONTRACT.md) · [回滚](MIGRATION.md) · [双包对照程序](../../scripts/check_migration.py)

`cargo core diff --base <rev> [--head <rev>] [--rules v0.8] --json` 比较同一 Git 仓库的两次已提交修订。head 缺省 HEAD。默认文本，`--pr` 为过滤后的 Markdown，不能与 JSON 同用。两侧同规则、同构建选择，支持清单、目标、profile、feature 和工作区选项。`v1.0` 的定向比较要求同时给出 `--target <triple> -p <pkg> --lib`。逐侧使用该提交的真实文件、锁、覆盖与图，忽略未提交改动。浅克隆缺基线不得用工作树补齐。L2 只比较声明和绑定，`behavior.executed=false`。

|处理位置|必须存在|条件字段与失败处理|
|---|---|---|
|共用信封|schema、command=diff、status、exit_code、includes_uncommitted=false、graph_complete、records、incomplete|成功协商后必须有 rules；解析错误必须彻底省略此键|
|解析后|base、head、stage、rules|按已达阶段填 commit、tools、lock、config、snapshot、coverage、graph_complete。未取得完整两侧不得声称可比|
|每条变化|match、before、after、regressions、additions、review、impact|缺侧用 null；存在侧绑定符号、证据与行为。impact 保留各自提交的影响链|

先验证参数，再进入修订解析和检查。参数错误一律 3，非法规则报 BAD_RULES，其余解析错误归 DIFF_ARGUMENT。运行时工具错误为 ERROR/3。已确认退化优先于其他记录不完整，返回 REGRESSION/1 并保留 incomplete。否则不完整返回 INCOMPARABLE/2，完整且无退化返回 NO_REGRESSION/0。即使两侧均为 V，移除 no_alloc 仍属 NO_ALLOC_REMOVED。切换可信边界不能当作新增证明。

`diff --json --rules v0.8` 缺少 base，候选完整参数错误包如下。

```json
{"schema":"core.diff.v1","command":"diff","status":"ERROR","exit_code":3,"includes_uncommitted":false,"graph_complete":false,"records":[],"incomplete":["DIFF_ARGUMENT"]}
```

同一输入的官方 0.8.0 额外返回 `"rules":"v0.8"`。1.0 移除该回填，构成破坏性变更。客户端先读状态、阶段和 incomplete，解析失败只记录请求参数，禁止填 null、猜默认值或构造快照。正控 `diff --base HEAD --head HEAD --rules v0.8 --json` 在可完整比较的同一提交得到 `{"status":"NO_REGRESSION","exit_code":0,"rules":"v0.8"}` 等字段。运行期缺修订保留规则身份。对照以[修订门禁](../../scripts/check_diff.py)和[回包验证](../../scripts/check_m5_diff.py)为准。
