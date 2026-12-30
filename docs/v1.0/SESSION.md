# core.session.v1、LSP 与 VS Code

[冻结清单](CONTRACT.md) · [受审边界](GUARDS.md) · [参考客户端](../../scripts/session_client.py)

## 本地管道

仅受信本地进程可操作原始报告。`cargo core serve --stdio` 使用受限 JSON-RPC 2.0。精确 ASCII `Content-Length: N\r\n\r\n` 后跟 N 字节 UTF-8，正十进制无前导零，单次请求最大 1,048,576 字节。禁止批量、重复键、额外字段、客户端通知。坏帧中止并撤证。拒绝向仓库代码或远端转发管道。所有操作只执行 L1 或查现有证据。

```json
{"jsonrpc":"2.0","id":0,"method":"initialize","params":{"protocol":"core.session.v1"}}
```

握手返回 protocol、epoch 及 limits（frame、workspaces 和 subscribers，后两者各 8）。以后 id 为 `<epoch>:<严格递增正整数>`。每个请求唯一终态 result 或 error，进度通知不构成证据。

|方法|必填|可省及默认|处理结果|
|---|---|---|---|
|open|root 物理绝对工作区根、trusted=true|policy=local、build=workspace、rules=v1.0，target 缺省宿主，其余能力默认无|初始 STALE，分配完整 scope|
|check|scope|无|仅已保存，先撤旧结果，终态附 scope、snapshot、exit_code、report|
|query、impact|scope、snapshot、symbol|无|仅当前数据库，不隐式编译|
|invalidate|scope、documents、saved|target 缺省不变|新 scope、generation 加一、STALE|
|cancel|scope|request 缺省全部订阅|撤销订阅，STALE|
|close、shutdown|前者 scope，后者空对象|无|撤权并 STALE，shutdown 另有 counters，等待退出|

scope 原样回传 epoch、workspace、root、trusted、policy、rules、build、generation、documents 及实际协商字段。初始代次 0、空文档集合。documents 为完整相对路径到非负整数版本的映射，禁止越界和别名。拒绝重复、父子或重定向根。改变规则、包、feature、策略或构建须撤回再重开。目标可用 invalidate 更换。丢失文件监视、未保存或内容变化先在客户端撤回，发 saved=false，落盘后更新版本再发 saved=true。重连重新握手和授权，丢弃全部旧句柄。A→B→A 即使快照相同也须核对 epoch、完整 scope、代次、文档版本、请求号和快照。取消或过期后的迟到终态和通知全部丢弃。

等级展示明确要求 `rules`、`evidence="core.agent.v3"` 与 `display_target`（host 或所选三元组）。混合选库另需 `rules="v1.0"`、合法裸机 target、`library={"package":"logic","lib":true,"features":"proof"}`，features 为逗号分隔的选择串。不得缺失展示能力后降级到全区验证。有效 open 返回 `{"status":"STALE","scope":{…}}`。传退役值或缺少选库能力返回 -32602。先查帧与信封、方法和参数，再查授权、范围及在途状态。解析错误 -32700，非法请求 -32600，未知方法 -32601，代次错误 -32001，信任或根冲突 -32002。其他传输和取消细则沿用[会话线格式](../v0.7/SESSION.md)，以本页两代规则表覆盖其历史选择。

## 编辑器

`cargo core lsp` 使用标准 initialize、initialized、shutdown、exit。服务端在 `capabilities.experimental.core` 宣告 revision、receipts、rules、targets、library、trust、status、witness 和 impact。客户端必须实际协商所需能力，禁止从产品版本号推断。每个根独立处理 `core/requestTrust` 一次性挑战，响应必须匹配 id 和 uri，显式 trusted=true。新选库与边界沿用上表字段。未受信、非法规则、旧客户端声称支持未协商的能力均进入 RESTRICTED，禁止检查。`core/revalidateTrust` 发起新挑战。保存前不得展示证明。`core/status`、诊断、Hover、`core/witness` 与 `core/impact` 只展示与当前修订对应的证据。沿用[LSP 位置编码及消息约束](../v0.7/LSP.md)。

VS Code 仅使用可信机器配置。`coreS.executable` 指向已核验的本地 CLI。`coreS.rules` 默认 v1.0，`coreS.bareTarget`、`coreS.libraryPackage`、`coreS.features` 默认空，`coreS.displayBoundaries` 默认 false。选库时逐项设置目标、v1.0、包和所需 feature。展示授权与证明审批分开。配置变更、撤权、断流、取消、换根或编辑立即清除状态、诊断及旧等级，恢复需重新授权并在保存后复查。禁止旧客户端把 T 画成 V 或把库级清点标作全区完成。
