# 从干净源码验收

支持 macOS arm64、Linux x86_64 GNU 和 Windows x86_64 MSVC。使用近期稳定版 Rust、rustfmt、Clippy、链接器和 Python 3.12 或以上（完整验收需要 tarfile 数据过滤）。源码应保留 LF 换行。文件锁与 TCP 回环测试需要临时目录写权限及本机回环权限。下列示例使用 Unix shell，Windows 可直接使用 CI 对应的 Python 命令和原生 MSVC 工具链。

## 获取依赖

GitHub Releases 分发源码与三端预编译包，参见[安装指南](protocol.md)。工具工作区与五个示例分别锁定依赖。以下命令在仓库根的同一 shell 中运行。已准备好缓存时可跳过联网获取步骤。

```sh
set -eu
cargo fetch --locked
for manifest in examples/*/Cargo.toml; do
  cargo fetch --locked --manifest-path "$manifest"
done
```

## 离线运行

```sh
export CARGO_NET_OFFLINE=true
cargo fmt --all --check
cargo clippy --workspace --all-targets --frozen -- -D warnings
cargo test --workspace --frozen
prefix=$(mktemp -d)
cargo install --locked --offline --path crates/cargo-core --root "$prefix"
export PATH="$prefix/bin:$PATH"
cargo core --version
python3 -B scripts/check_sdk.py
for suite in rules native m2a m2b top_up m2c slices m3; do
  python3 -B "scripts/check_$suite.py"
done
for name in starter queue-demo file-link credit; do
  (
    cd "examples/$name"
    cargo fmt --all --check
    cargo clippy --workspace --all-targets --frozen -- -D warnings
    cargo test --workspace --frozen
    cargo core check --json
  )
  python3 -B scripts/e2e.py "$name"
  python3 -B scripts/e2e.py "$name" --rules v0.2
  python3 -B scripts/e2e.py "$name" --rules v0.3
done
python3 -B scripts/ci.py history  # Unix only
python3 -B scripts/package_check.py
```

- [SDK 检查](../scripts/check_sdk.py) 修改临时副本的源码、清单与构建目标，要求不受信输入被拒。同时检查规则切换、失效快照与隔离输出。
- [端到端测试](../scripts/e2e.py) 在每个副本中检查静态违规时 L2 被拦截、过期快照不可查询、同因反例缩减、修复前复现和修复后重放。各业务入口的种子固定为 7。对真实项目使用单独的目标目录并保留反例，演示临时目录会在结束后释放。
- [本地打包验收](../scripts/package_check.py) 只在临时目录中准备锁定的第三方依赖和五个包。依次执行 Cargo 打包及解包编译校验，核对两份许可，从打包后的 CLI 安装，以仅声明版本号的消费端测试宏、静态检查和反例协议。脚本允许未提交的源码参与本地审核，不能代替对最终提交的复核。它不上传文件，也不修改全局 Cargo 配置。
- [CI](../.github/workflows/ci.yml) 对三种 runner 先获取依赖，再限制 Cargo 离线执行。`CARGO_NET_OFFLINE` 仅约束 Cargo，网络隔离仍由运行环境负责。工作流只有仓库读取权限，无发布步骤。

## 升级和回退

在业务工程中同时更新 CLI 和 `core-contracts`，核实 `cargo tree --locked` 选中的 `core-spec`。重新生成并审查锁文件，先做一次 `cargo core check --cold --json`，再执行常规检查、重放和全量行为验证。旧编号只在绑定相容时重用。回退时恢复原工具、SDK、源码与锁文件，重新认证。默认规则为 `v0.4`。`--rules v0.1`、`--rules v0.2` 和 `--rules v0.3` 只选择检查规则，无法回退 SDK 或工具版本。

五个包保留 `publish = false`，本地开发使用 Cargo 的[路径和版本双重声明](https://doc.rust-lang.org/cargo/reference/specifying-dependencies.html#multiple-locations)。实际公开前应核对包名归属、许可主体、平台结果与仓库链接。若 Cargo 版本或清单变更导致规范化打包摘要改变，应复核差异并更新[受信配对](../crates/cargo-core/src/trust.rs)，再次跑全套测试。不要从待检工程自动学习新的信任值。
