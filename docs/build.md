# 从干净源码验收

支持 macOS arm64、Linux x86_64 GNU 和 Windows x86_64 MSVC。使用近期稳定版 Rust、rustfmt、Clippy、链接器和 Python 3.12 或以上（完整验收需要 tarfile 数据过滤）。源码应保留 LF 换行。文件锁与 TCP 回环测试需要临时目录写权限及本机回环权限。下列示例使用 Unix shell，Windows 可直接使用 CI 对应的 Python 命令和原生 MSVC 工具链。

## 公开复现引擎判定

在有锁定依赖缓存的仓库根目录执行一条命令。首次准备只需 `cargo fetch --locked`，断网核验可预设 `CARGO_NET_OFFLINE=true`。

```sh
cargo test --locked -p core-engine --test contracts
```

- [唯一清单](../crates/core-engine/tests/fixtures/manifest.json)记录单元、依赖、宏、特性、规则与案例 ID。每个 ID 对应一份 `input.rs` 和一份独立审阅的 `expected.json`。先确定预期，再测试。每条规则核对根、状态、退出码、诊断总数、码、原因及有序路径前缀。测试还在临时副本检验重复 ID、漏预期和错诊断必失败。
- [Rust 测试入口](../crates/core-engine/tests/contracts.rs)将实际结果写到 `target/capabilities/`。在 [v0.6 矩阵](v0.6/capabilities.md)和 [JSON](v0.6/capabilities.json) 中，127 个独立案例产生 199 条判定。v0.6 的 127 项含 47 个 PASS、49 个 REJECT 和 31 个 UNKNOWN。其余 72 项与[旧矩阵](v0.5/capabilities.md)中的 v0.4 和 v0.5 判定一致。矩阵只覆盖引擎 L1。
- 新增案例先登记 ID、源码、期望和依据，再审阅实际矩阵。执行 `python3 -Bu scripts/fast_ci.py contracts` 可将两次生成的四份文件逐字节互比，并对照检入版本。保留旧规则预期，禁止从输出改写预期。
- 默认规则为 `v0.8`。不同版本隔离快照、证明、审批和反例。只验证某条规则的开发入口不代表已完成历史回归。
- [v0.8.0 发行说明](v0.8/RELEASE.md)记录 RC #2 验收、双目标库级 L1 与规则迁移。
- [v0.7.0 发行依据](v0.7/RC.md)记录 v0.7 RC #5 同批三端结果及历史分担。该历史版本的 CLI 与 VSIX 使用 0.7.0，规则默认为 v0.6。
- [v0.6 联合签收报告](v0.6/RC.md)记录同一候选在各宿主的结果。[候选复现指南](https://github.com/mashengweiejian-hash/core-s/blob/5041e354ed8892ce7279e23eb0e04e2fc6ad3803/docs/v0.6/REPRODUCE.md)中的成本和历史核验使用产品提交 `5041e35`。该候选的包版本仍为 0.5.0、默认规则仍为 v0.5，执行时显式选择 v0.6。请使用对应的原始检出和工具身份。

## 快速 CI 与发行验收分离

[日常检查](../.github/workflows/ci.yml)按推送或 PR 的文件差异和 Cargo 反向依赖选作业。纯文档检查相对链接与代码围栏。引擎用例只跑格式与双端矩阵。改动规则时格式、受影响 Rust 包、契约矩阵、SDK 与 CLI 身份专项并行。无法取得比较基准时跑全部快速作业。各作业独立检出，先按锁文件获取依赖，随后 Cargo 离线运行。

[调度器](../scripts/fast_ci.py)复用 [CI 入口](../scripts/ci.py)与示例注册表。取消日常任务重复枚举四个示例、逐平台串行安装、重复跑契约夹具和默认历史回归。清单发现、断言和矩阵汇总只在 Rust 实现一次，Python 不重新解释预期。保留 SDK 身份检查、独立参考、真实 Cargo 绑定、L2 进程及历史冷热裁判。下面的完整流程仅供获批的发行候选使用。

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
- [RC 工作流](../.github/workflows/rc.yml) 仅手动触发并填写 `RC`。每个最终候选集中验收一次，对三种 runner 先获取依赖，再限制 Cargo 离线执行。`CARGO_NET_OFFLINE` 仅约束 Cargo，网络隔离仍由运行环境负责。工作流只有仓库读取权限，无发布步骤。

## 升级和回退

在业务工程中同时更新 CLI 和 `core-contracts`，核实 `cargo tree --locked` 选中的 `core-spec`。重新生成并审查锁文件，先做一次 `cargo core check --cold --json`，再执行常规检查、重放和全量行为验证。旧编号只在绑定相容时重用。回退时恢复原工具、SDK、源码与锁文件，重新认证。默认规则为 `v0.8`。`--rules v0.1`、`--rules v0.2`、`--rules v0.3`、`--rules v0.4`、`--rules v0.5` 和 `--rules v0.6` 只选择检查规则，无法回退 SDK 或工具版本。

五个包保留 `publish = false`，本地开发使用 Cargo 的[路径和版本双重声明](https://doc.rust-lang.org/cargo/reference/specifying-dependencies.html#multiple-locations)。实际公开前应核对包名归属、许可主体、平台结果与仓库链接。若 Cargo 版本或清单变更导致规范化打包摘要改变，应复核差异并更新[受信配对](../crates/cargo-core/src/trust.rs)，再次跑全套测试。不要从待检工程自动学习新的信任值。
