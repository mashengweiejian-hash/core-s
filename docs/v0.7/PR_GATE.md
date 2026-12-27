# 在合并前检查契约退化

[复制工作流](pr-gate.yml)到受保护的工作流仓库，用 [GitHub 规则集](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets)要求目标仓库通过该工作流。这里的文件在文档目录，推送开发分支不会运行它。默认只处理公开仓库、独立库包和普通文本源文件的修改。

## 受信边界

1. 由管理员在 PR 的写权限之外固定工作流来源、修订和所需检查。普通 PR 自己提供的同名工作流无法证明这件事。环境变量的比较只用于发现错配。无法保证独立控制时停用并阻断合并。使用 [只读权限和固定 Actions 提交](https://docs.github.com/en/actions/reference/security/secure-use)，不用高权限 PR 事件，不给 PR 提供密钥、评论或写令牌。
2. 将 `CORE_REQUIRED_WORKFLOW` 设为受控流程实际的完整 `GITHUB_WORKFLOW_REF`。将 `CORE_REVIEWED_BASE` 设为已独立审计的目标分支提交，完整 40 位小写 SHA。更新基点须重新审计。比较使用事件的 base tip 与 head tip，**不替换为合并提交、工作副本或自动猜测的共同祖先**。确认目标库清单相对路径，默认 `Cargo.toml`，本仓示例为 `examples/starter/Cargo.toml`。
3. 在隔离、无业务数据的托管 runner 上审计基点的锁文件、配置、工具来源及全部构建期可执行依赖。只允许待比较的库源码作为数据，禁止它被其他构建脚本、过程宏、工具或生成器当作代码执行。任一条无法保证时不得将该基点加入授权。只在基点预取锁定依赖。拉取 PR 对象后核对目标 SHA，不检出 PR 工作树。
4. [受控入口](../../scripts/pr_gate.py)拒绝浅历史、库自身的构建钩子与过程宏，只接收库 `src/` 内现有普通 `.rs` 文件的内容修改，文件名限 ASCII 字母、数字、下划线和连字符。拒绝改名、新增、删除、模式变化、链接、配置、依赖和工作流变动。范围外转人工审查，不以跳过冒充通过。CLI 在空的临时仓库从只读对象创建快照，保留两版的冻结 Cargo 类型检查。禁止运行 PR 脚本、构建入口、测试、二进制及 L2。
5. 受信流程固定 Python 入口和投影器所在的提交、两处 checkout SHA、Rust 版本及官方 Linux v0.6.0 包和可执行文件的 SHA-256。更新工具时逐项复核。模板不拼接作者、标题、正文和变更路径。命令行只接收核验后的修订和受控参数。

### 摘要授权

两个策略变量都留空即可只发布最小裁决。需要展示符号时，由受信管理员给出 `CORE_POLICY_JSON` 以及独立审定的 `CORE_POLICY_SHA256`，摘要按下列单行 UTF-8 字节计算，不含换行。

```json
{"symbols":["meter::enqueue"],"paths":[],"terminals":[],"bindings":[],"boundaries":[],"numeric_actions":false}
```

流程只在 runner 私有临时目录生成 `CORE_PUBLIC_POLICY`。本地调用同样要求仓库外受控绝对路径，逐级拒绝链接或换向，核对文件身份和内容，过滤后再次核对。缺一项、内容不合法或授权在运行中改变都按故障处理。只有两版公开性条件与批准集合允许的符号、固定层级和原因可以进入作业摘要。没有原始诊断、命令行、隐藏变更数、策略内容、内部路径或自动评论。

## 两修订演练

在受信 Core S 检出目录运行。准备阶段仅获取公开锁定依赖。

```sh
cargo fetch --locked
cargo fetch --locked --manifest-path examples/starter/Cargo.toml
cargo build --frozen -p cargo-core
PATH="$PWD/target/debug:$PATH" CARGO_NET_OFFLINE=true python3 -Bu scripts/check_pr_gate.py
```

[隔离演练](../../scripts/check_pr_gate.py)将公开的 `enqueue` 带容量守卫版本和只删守卫的版本分别提交到全新临时仓库，刻意留下未提交编辑。应看到 `guard-deleted 1`，授权摘要定位到 `meter::enqueue`。换掉隐藏实现后摘要字节相同，恢复守卫得到 `restored 0`。动态分派与独立退化共存时保留不完整标记。可配合[编辑器](VSCODE.md)与[本地助手](READONLY.md)使用同一入口。

底层先捕获 `cargo core diff --base "$BASE_SHA" --head "$HEAD_SHA" --manifest-path "$CORE_MANIFEST" --rules v0.6 --pr` 的进程返回码。因 Markdown 和 JSON 模式互斥，再对相同对象运行 JSON 模式，核对返回码、规则、两端身份、未提交标志和 L2。两份原文仅在内存中验证。受信宿主可取 `gate()` 返回的第二项，作为已过滤的 `core.diff.v1` 收据。模板只写最小 Markdown。最后一步原样退出，发布或核验故障优先按 3 处理。

| 优先级 | 返回码与判定 | 下一步 |
| --- | --- | --- |
| 1 | 3，准备或执行失败 | 核对受审基点、完整历史、工具、变更范围、授权来源与摘要。拿不到基点时不调用 CLI |
| 2 | 1，发现退化 | 查看获准入口的见证。出现 Evidence incomplete 时另查覆盖缺口 |
| 3 | 2，仅证据不足 | 在受信本地复核未覆盖调用边或不可比较原因 |
| 4 | 0，无退化且证据完整 | 仅此状态放行 |

GitHub 将非零步骤显示为失败。若 checkout 或 runner 本身中断，没有 CLI 返回码可保留，仍须阻断。详细约束见 [G5](GATES.md)。
