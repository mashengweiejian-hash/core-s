# 用 VS Code 复查 Rust 契约

Core S 在保存时调用本机的 [LSP 服务](LSP.md)。编辑器显示当前已保存工作区的检查结果。未保存的修改会立刻撤下原来的结果。当前扩展适用于桌面版 VS Code 的本地文件夹，使用 stable Rust 和冻结的 v0.6 规则。

## 安装与授权

1. 从 [GitHub Release v0.7.0](https://github.com/mashengweiejian-hash/core-s/releases/tag/v0.7.0) 下载 `core-s-0.7.0.vsix` 和 `SHA256SUMS`。先独立确认清单摘要，再将 `sha256sum core-s-0.7.0.vsix` 或 `shasum -a 256 core-s-0.7.0.vsix` 的结果与清单中扩展对应行逐字核对。PowerShell 可用 `Get-FileHash -Algorithm SHA256 .\core-s-0.7.0.vsix`。摘要不符时停止。
2. 在扩展面板选择 **Install from VSIX…**，安装校验过的包。扩展只含客户端，无遥测，不会下载工具或依赖。若从源码打包，请在仓库根目录执行 `python3 scripts/vscode/package.py --out target/g4`。打包只需 Python 标准库，负载由白名单固定。
3. [安装同版本 CLI](../protocol.md)，或用 v0.7.0 源码执行 `cargo build --locked --release -p cargo-core`。把可执行文件 `cargo-core`（Windows 为 `cargo-core.exe`）放到工作区以外、由自己控制的安装目录。准备好 stable 工具链、项目锁文件及本地依赖缓存。
4. 在 **User Settings** 搜索 `coreS.executable`，填入该文件的真实绝对路径。不要使用符号链接、脚本、别名或相对路径。留空即不启动。工作区设置无法指定程序。扩展离线启动该程序，使用独立临时工作目录。
5. 打开包含 `Cargo.toml` 的本地项目根。先按 [Workspace Trust](https://code.visualstudio.com/docs/editing/workspaces/workspace-trust) 审阅构建脚本、过程宏和依赖。只有愿意让这些代码运行时才授信。如果关闭了 Workspace Trust 功能，客户端仍然停用。受限模式不启动 CLI，也不回复肯定授权。保存全部相关文件，再保存一次 Rust 文件。

发行版扩展与 CLI 均为 **0.7.0**，使用 **v0.6** 证明规则。握手还要求支持当前修订回显、UTF-16、工作区信任、完整文档同步和两类导航。若安装过 RC 客户端，请换用正式发行附件，二者虽同名却绑定不同的 CLI 版本。远程和虚拟工作区不在本版范围内。

## 从一次保存定位到写入点

用独立的 [starter](../../examples/starter) 工作副本，保留其相对路径依赖。下列编辑均由用户完成。打开 Rust 文件时看状态栏，保存完成后再把光标放在函数名上看契约、规则、证据等级和适用范围。

1. 将 [有守卫的 enqueue](../../crates/core-engine/tests/fixtures/capacity/enqueue/input.rs) 放入 `src/lib.rs`，保存。看到 `PASS` 后，查看 `enqueue` 上 `no_alloc` 与 `no_panic` 的 L1 证明。
2. 在 `Buffer::put` 只删除容量相等时提前返回的判断。未保存时证据立即失效。保存[无守卫版本](../../crates/core-engine/tests/fixtures/capacity/unguarded/input.rs)，在“问题”面板定位 `ALLOC`。光标放在 `enqueue` 上运行 **Core S: Show Contract Witness**。核对 `enqueue → emit::<Buffer> → Buffer::put → Vec::push`，最后一项指向标准库操作的调用处。光标移到写入表达式，运行 **Core S: Show Affected Entrypoints**，检查直接调用者和传递入口。
3. 恢复守卫并保存。等待新快照，旧错误和旧跳转均应失效。再换成[动态派发](../../crates/core-engine/tests/fixtures/capacity/dynamic-helper/input.rs)。预期显示 `UNKNOWN` 和缺失前提。未知路径只列可核验的前缀。同一文件中若另有独立违规，两个诊断应同时存在。

## 状态与排查

| 可见状态 | 下一步 |
| --- | --- |
| `RESTRICTED` | 检查宿主信任、本地根和路径。未授权时不执行任何检查。 |
| `UNAVAILABLE` | 检查用户路径、文件名、执行权限、真实安装位置和工具链环境。 |
| `INCOMPATIBLE` | 换成配套服务，再执行 **Core S: Restart Language Server**。 |
| `DRAFT`、`STALE`、`CHECKING` | 尚无当前证明。保存所有相关输入并等待。 |
| `ERROR`、`DISCONNECTED` | 检查本地依赖与构建状态，恢复连接后重新保存。 |
| `PASS`、`REJECT`、`UNKNOWN` | 只对当前快照有效。查看 Hover 和“问题”面板中的范围、违规或未知原因。 |

**Core S: Revoke Core S Trust** 立即停止当前窗口的服务并撤下证据。重新启动服务仍要求 VS Code 的信任授权。若要持久撤权，在 **Manage Workspace Trust** 移除相应授权。禁用或卸载时按编辑器提示重载窗口。

## 真实编辑器复核

[G4 测试](../../scripts/vscode/editor.py) 仅供隔离验收使用。它下载并核验[固定版本的官方桌面程序](../../scripts/vscode/editor.json)，为每次运行创建独立的用户、共享与扩展目录。先在受限模式打开公开样例，关窗后只向测试用户配置写入该临时根的信任选择。测试记录宿主实际报告的信任值，不模拟鼠标点击。独立测试驱动负责编辑、保存、读取诊断和核对跳转，不进入交付包。检查结束后核验进程树和工作区差异。仅在 GitHub 托管的临时 Linux 测试机上，Xvfb 下的 Electron 使用 `--no-sandbox` 启动，仅打开本次生成的公开夹具。工作区信任仍开启。用户安装路径和其他平台不传这一测试参数。
