# Core S 编辑器协议（v0.7 开发版，M3 / M4）

`cargo core lsp` 通过 stdio 提供 [LSP 3.17](https://microsoft.github.io/language-server-protocol/specifications/lsp/3.17/specification/) 的下述子集。服务在同一进程内调用[工作区会话](SESSION.md)，每个根只有一个调度器、一个可见发布槽和一套[复用与失效规则](REUSE.md)。沿用冻结的 `v0.6`、本机默认构建、工作区 L1 和本地策略。没有 `v0.7` 证明规则。既有 [CLI 协议](../protocol.md) 不变。

## 客户端启动与信任

在可信环境中运行命令。**编辑器须从仓库外的中性目录直接启动用户批准的绝对路径二进制，参数为 `core lsp`**。不要在未知目录中通过 Cargo、shell、项目脚本、项目 PATH 或工作区设置寻找服务。先由宿主管理可信的可执行文件、环境和独占管道。不要把工作区提供的命令、环境或策略传进服务。仅有本地 stdio，没有端口或网络上报。位置、符号、原始诊断只供本地使用。

1. 客户端发送 `initialize`，提供 `workspaceFolders` 或单个 `rootUri`，可用 `capabilities.general.positionEncodings` 声明偏好。以返回的 `capabilities.positionEncoding` 为准。随后发送 `initialized` 通知。
2. 每个新根先收到 `core/status` 的 `RESTRICTED`。服务向客户端发起 `core/requestTrust` 请求，参数为 `{uri}`，标识含进程世代与一次性序号。只有在宿主已明确授权这个根时，客户端才用同一个请求 ID 回答 `result = {uri, trusted:true}`，URI 必须原样返回。未实现、拒绝、漏答、过期回复或不匹配均不授权。服务不接受客户端主动调用这一方法来授权。初始化选项、工作区文件和配置通知都不能提升权限。
3. 未授权期间只维护受限状态，不启动版本探测、metadata、编译、包装器、构建脚本、过程宏、L2、下载或缓存恢复。授权后仍需保存才会检查。仅检查本机已备齐依赖的项目，Cargo 离线运行，不执行验证器或 L2。授权也不能通过请求选择工具、策略或任意命令。
4. 客户端撤权时先在本地清空结果并通知 `core/revokeTrust {uri}`。服务撤销整个根的订阅与在途进程树，销毁会话。等价 URI 的撤权与移除同样有效。通知 `core/revalidateTrust {uri}` 只会重新询问，不能自行授权。重新授权从空证据开始。服务断线、重启或编辑器重连时清空所有状态、诊断、待答请求与通过标志，重新初始化、授权和同步文档。
5. `workspace/didChangeWorkspaceFolders` 的 `event.added/removed` 分别触发独立判断和关闭。最多 8 根。使用物理本地目录，拒绝重定向、相互嵌套的授权和跨根写入。每根独立使用自己的 `target`。保守拒绝根或上级的 Cargo 配置与工具链选择文件、隐含上级工作区、越界依赖、未审计子树、通配成员和重定向源码。仅允许已按内容钉死的 SDK 配对作为外部路径例外。需要改用受支持的布局后重新授权。

信任决定由控制管道的客户端负责。对此进程显式授权意味着允许正常 Cargo 构建所需的本机代码执行。服务没有操作系统沙箱能力，不能隔离恶意宿主或已经授权的任意构建代码。不要给不可信项目授权。

## 分帧与生命周期

使用 JSON-RPC 2.0 单条 UTF-8 消息。每帧用 `Content-Length: N` 加 CRLF、空行和 N 字节正文，支持紧随长度的 UTF-8 vscode-jsonrpc Content-Type 头。请求上限 1 MiB，拒绝重复 JSON 键。分帧损坏、超限或截断时断开。标准输出只写协议。先请求 `shutdown`，收到 null 后发 `exit`。不要把会话协议帧直接写入 LSP 连接。

服务声明完整文本同步、保存可带全文、Hover、多根变更支持。URI 仅接受本机绝对 file URI，路径按 UTF-8 逐段百分号解码一次，拒绝点段、编码分隔符、远程主机和设备别名。协商 UTF-16 或 UTF-8，默认 UTF-16。行和列从 0 起，范围右端不含。UTF-16 代理对和 UTF-8 多字节字符不可拆分，CRLF 计一个换行，不将无效位置吸附到邻字。

| 输入 | 处理 | 可见结果 |
|---|---|---|
| `textDocument/didOpen` | 提交 URI、非负版本、全文。打开时比对磁盘 | 一致时 STALE，存在草稿时 DRAFT |
| `textDocument/didChange` | 每次一个无 range 的全文，版本严格递增。包括撤销和重做 | 立即撤证、取消在途检查并清空诊断，进入 DRAFT。乱序或无法应用时 STALE，须关闭重开 |
| `textDocument/didSave` | 若给出版本或文本必须吻合。所有打开的相关文档都已保存且与落盘字节一致，才允许检查 | 仍脏时 DRAFT。满足条件时 STALE，最后一次相邻保存后合并等待 120 ms，再进入 CHECKING |
| `workspace/didChangeWatchedFiles`、`didRenameFiles`、`didCreateFiles`、`didDeleteFiles` | 客户端转发工作区外部变化，含改名前后 URI。改名后关闭旧文档并打开新文档 | STALE。对失联的文件监视另有当前发布定期复核和每次查询的快照校验 |
| `textDocument/didClose`、`core/cancel {uri}` | 关闭文档或取消整个根的当前检查 | STALE。重新检查须保存 |
| 会话终态 | 完整检查、末次快照、产物与文档版本再核验 | PASS、REJECT、UNKNOWN 或 ERROR。只有 PASS 表示通过 |

`core/status` 通知的 `params` 包含工作区 `uri`、进程 `epoch`、单调 `generation`、`versions`（相对路径到版本）、`status`、`snapshot` 和 `reasons`（机器类别及原因）。受限且无法分配工作区时可以只有 URI、状态、代次和空快照。草稿、过期、撤权、检查中与错误均无有效快照。缺失位置只保留可核验的原因，禁止补造行号。

[VS Code 客户端](VSCODE.md) 要求服务声明 `capabilities.experimental.core.revision = true`。在同一个根上，每次打开、变更、保存和关闭文档时，在通知参数中附带单调递增的整数 `coreRevision`。服务在后续 `core/status` 中回显该根最近处理的修订号。旧客户端可省略此字段。修订号只关联收发顺序，不参与授权和证明。编辑器在发送前同步撤下旧证据，接收时同时核对连接、根、世代、代次、修订、文档版本集合与快照。当前代次尚未经过 `CHECKING` 时不接收终态证明。重命名后重建连接。

## 诊断与导航

- `textDocument/publishDiagnostics` 用整个列表替换同 URI 的旧诊断。空数组撤回。打开文档附 `version`，并用 `params.core` 附上 `{root,epoch,generation,snapshot}`。违规为严重度 1，UNKNOWN 为 2。诊断含类别、范围、原因和路径，`data` 含 `symbol, reason, path, missing`。非通过检查的符号位置只来自本次分析的临时索引，不会获得成功证明或写入成功缓存。
- `textDocument/hover` 接收标准 `textDocument.uri, position`，可附版本和当前状态身份。只在能核验的标识符或唯一归属的问题位置返回纯文本契约、L1 证据、适用范围、规则与精确范围。无当前结果时为 null。
- `core/witness`、`core/impact` 请求须携带同一条当前状态的 `epoch, generation, snapshot` 和 `textDocument:{uri,version}`，另给 `position` 或唯一可解析的 `symbol`。响应回显世代、代次和快照。前者优先选择本次可见违规中的最短见证，无违规时才取未知前缀。返回 `symbol, code, reason, path, hops, site, complete, missing`。逐跳项为 `{symbol,location:{uri,range}}` 或无 location 的 `{symbol,reason}`。标准操作定位到已核对的调用处。分支事实保留在 path 中，不生成虚假跳转。未知边不补全。
- 反向影响返回 `symbol, direct, transitive, uncovered, complete`。前两组按反向距离去重，未覆盖组保留原因，可指出已知调用者内部仍有未知边。不能由未出现的边推断没有影响。
- 错误码包括解析失败 `-32700`、无效请求 `-32600`、不支持的请求 `-32601`、无效参数 `-32602`、未初始化 `-32002`、过期位置或快照 `-32801`、无唯一可用目标 `-32803`。通知不返回结果。

**接收端也要撤证。** 编辑、保存、取消、撤权和断线发生时，客户端立即清除本地可见标志并使旧请求失效，无需等待服务回包。只在连接、根、信任、版本集合、请求与当前代次均匹配时接受结果。显示非空诊断或跳转前还要比对快照。Hover 绑定发出请求时的本地版本与连接。即使撤销后字节相同，也不能恢复旧世代或第一代请求的证据。

定位在唯一诊断的调用处时，`core/impact` 从已知调用前缀的最内层本地定义反向查询，遇到未知边即停止。定位到声明时仍从所选定义开始。歧义或无法绑定时拒绝跳转。

## 公开复核

[真实 stdio 回放](../../scripts/check_lsp.py) 使用调试构建的 `cargo-core`，配合公开容量夹具、受控屏障和原生工具哨兵。Linux 和 Windows 快速门禁使用 `--debug`，Mac 定稿专项使用 `--mac`。保存延迟只观测同一批功能事件，不用于替代 [G2 的独立成对计时](GATES.md)。
