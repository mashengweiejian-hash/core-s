# 本地只读协作 · `core.readonly.v1`

[只读入口](../../skills/core-rust/scripts/readonly.py)是本地受信宿主里的 Python 函数。助手只能选择操作和符号。受信宿主应从固定的技能目录加载 `readonly` 及同目录的 [agent](../../skills/core-rust/scripts/agent.py)，以 `-I -B` 启动，排除工作区的模块搜索路径。不要把 Python 执行权限或宿主对象交给助手。

## 读取示例

宿主已在内存中持有只读收据，且在编辑器状态锁内发布返回值。下面三次调用分别使用对应操作的收据。没有收据时停在 `STALE`，不发起刷新。

```python
from readonly import read

def inspect_local(method, symbol, entry):
    return read(method, symbol, rules="v0.6",
                published=entry.stamp, current=entry.current_stamp,
                policy=entry.authorized_bytes, wire=entry.receipt_bytes,
                returncode=entry.exit_code)

contract = inspect_local("query", "meter::enqueue", query_entry)
callers = inspect_local("impact", "meter::enqueue", impact_entry)
commits = inspect_local("diff", None, committed_entry)
```

`entry` 由受信宿主提供。只把函数返回的窄视图交给本地调用方。外围操作须由使用者独立授权，特别是生成 CLI 收据可能启动 Cargo。此接口不调用 CLI，不打开路径、不运行 L2、不写文件、不触网、不调用模型。没有自动检查、生成补丁或修改源码的入口。

## 授权与时效

- 宿主在接收收据前独立校验授权来源、仓库外绝对路径、无链接换向和受信渠道给定的 SHA-256。仓库、PR 与助手都不能供给授权。采用最窄策略，`symbols` 为明确列名，`bindings`、`paths`、`terminals`、`boundaries` 均为空数组，`numeric_actions` 为 `false`。不接收策略路径参数。接口对原始字节复核摘要，投影至授权与当前可见符号的交集。
- `published` 是宿主接收时冻结的字典，包括 `trusted`、`connected`、`policy_epoch`（每次授权或策略变更均递增）、`policy_sha256`、`receipt_sha256`、`method`、`symbol`、`rules` 和 `state`。两个摘要为小写十六进制。摘要只校验字节绑定，来源由宿主保证。
- `current()` 在投影前后同步返回实时同构字典，只读宿主内存。宿主须在变更、撤权、断连或工具替换时立即作废旧绑定，交付时再次核对状态并清空旧显示。禁止把保存的旧字典当作当前状态。
- 编辑器的 `state` 使用 [LSP](LSP.md) 的 `core/status`，绑定工作区 URI、进程世代、工作区代次、文档版本集合、终态和快照。查询收据只接受同快照、同符号且显式指定 `--public-scope --snapshot <snapshot> --json --rules v0.6` 的 `core.agent.v1`。复用 `agent.receipt`、`narrow_scope` 和 `project` 的校验与公开边界。恢复相同文件内容后，原代次收据仍过期。
- 提交对照的 `state` 只包含已独立核实的 `base` 与 `head` 完整提交号。仅接收已由 `agent.diff_projection` 按 `--rules v0.6` 生成的公开 `core.diff.v1`，拒绝原始 diff。输出保留原始退出码，`source=committed` 且 `includes_uncommitted=false`。这一结果对未保存草稿没有证明力。

## 结果边界

| 状态 | 可见字段与处理 |
| --- | --- |
| `FOUND` | 返回规则、`CURRENT`、获准符号。查询含 `L1` 或 `UNVERIFIED`、两个声明标志与获准调用，影响查询含 `L1_INDEX` 和获准直接、间接调用方。索引命中不表示已证明。 |
| `UNKNOWN` / `REJECT` | 工作区未完成或已拒绝，返回固定原因和 `NONE`。不把工作区结果归因于被查询的单个符号。 |
| `DRAFT` / `STALE` | 编辑器草稿、检查中、快照或授权代次变更。无旧证据。 |
| `DENIED` | 权限不足、断连、输入不匹配或不支持的请求。无旧证据。 |
| 已提交对照 | 只返回原裁决和获准的符号、类别及原因枚举。 |

`scope=permitted_subset` 表示可能省略私有边或未授权事实。空列表不能推出没有调用方、没有退化或不存在其他路径。视图不携带原始诊断、源码、文件位置、快照标识或提交号。

## 复核

在离线依赖和候选 CLI 已就绪的公开测试环境执行 `python3 -B scripts/check_readonly.py`。[用例](../../scripts/check_readonly.py)先显式准备 LSP、CLI 收据和两次公开提交，再对只读调用单独启用 Python 审计钩子，拦截文件打开、子进程、网络和系统操作，另核对临时树内容与修改时间。它逐项对照 Hover、反向影响、违规与未知状态，覆盖草稿、恢复后晚到收据、授权变化、策略换件及原始差异拒绝。审计钩子只用于回归观测，宿主必须独立保护发布边界。
