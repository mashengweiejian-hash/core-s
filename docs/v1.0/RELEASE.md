# Core S 1.0.0

[Download CLI, source and VSIX](https://github.com/mashengweiejian-hash/core-s/releases/tag/v1.0.0) · [Install and verify](../protocol.md) · [Migration](MIGRATION.md)

Core S now defaults to `v1.0`. Use `--rules v0.8` for the previous rules. Check one library in a mixed bare-metal workspace, with explicit coverage for excluded targets. The new rules cover inherent methods, primitive casts, fixed arrays, slice copies, byte order and conditional contracts. The [matrix](capabilities.md) lists the supported cases and the limits of those claims.

## 选择工具与检查范围

选择与宿主匹配的 CLI 归档、`core-s-1.0.0.tar.gz`、`core-s-1.0.0.vsix` 和 `SHA256SUMS`。从可信渠道取得清单摘要，按[安装说明](../protocol.md)核验压缩包和解包后的可执行文件。16 个第一方包均保留 `publish = false`，SDK 从源码包取得。扩展只在可信用户设置中指定 CLI 绝对路径。

```sh
cargo core --version
cargo core check --cold --json
cargo core check --cold --json --rules v0.8
```

预期版本为 `cargo-core 1.0.0 (rules v1.0 default, v0.8 opt-in)`。切换规则、目标或 SDK 后重新冷检。退役的 v0.1 至 v0.6 以及未定义的 v0.7、v0.9 返回 `BAD_RULES`，退出码 3。参数解析失败时 [diff](DIFF.md) 与普通 JSON 均省略 `rules`。

v1.0 支持 `aarch64-unknown-none`、`aarch64-unknown-none-softfloat` 和 `x86_64-unknown-none`。在[混合工作区](../../examples/event-board/)使用 `-p <package> --lib --target <triple>`。报告列出未覆盖的目标，交叉检查不执行 L2。受审边界记 T，只有 V 算独立证明。见[公开契约](CONTRACT.md)和[编辑器协议](SESSION.md)。

## 同提交分端签收

Each host passed one complete run on the same product commit. The three hosts ran in separate batches. No host combines partial scores. The release commit updates versions, SDK identities, rule defaults, packaging checks and documentation. The candidate binaries and extension are distinct from the distribution artifacts.

产品提交为 `5b2e1e7bd722d05dc987839909f4a8bdb749f81a`。三端联合锁 SHA-256 为 `978f16243925051e550f91bf161268e4b828073a4d36bb046a9a32592dcfe7bb`。各端单独完整通过后再联合对账。表中链接指向各批云端记录，Mac 在本机独立执行。未签收的端次不计入结果。

|宿主|签收批次|独立清单核验|真实编辑器自然退出|
|---|---|---|---|
|Linux x86_64 GNU|[RC #4](https://github.com/mashengweiejian-hash/core-s/actions/runs/52666097659)|272/272|6/6|
|macOS ARM64|[RC #5](https://github.com/mashengweiejian-hash/core-s/actions/runs/52691586468)|431/431|6/6|
|Windows x86_64 MSVC|[RC #6](https://github.com/mashengweiejian-hash/core-s/actions/runs/52712033120)|287/287|6/6|

每端核验 35 项原生任务、两轮 [v0.8 的 80 行](../v0.8/capabilities.md)和两轮 [v1.0 的 162 行](capabilities.md)。公开 97 根各跑两个独立目录，跨端对照共同 96 根，另保留平台差异。性能按端核验 160 对服务请求、36 对 CLI 请求，另列 108 个 v1.0 观测样本。

共享 Windows 与 Mac 的 `published` 对照使用官方 v0.8.0 CLI，双臂均显式选择 v0.8。该组配对差中位数上限校准为 −25 ms，`reuse` 维持 −50 ms。各格严格胜出至少 30/40，复用不变量须满足 40/40。Linux 仍按绝对线裁决。详见[验收门槛第 5 节](GATES.md)。

## 历史回放与回滚

早期资料保留当时的目录结构。v0.3、v0.4 和 v0.6 文档中的退役脚本链接请在[归档源码树](https://github.com/mashengweiejian-hash/core-s/tree/v0.8.0/docs)中打开。1.0.0 不分发这些旧执行器。

1. 保存原源码、锁文件、SDK、审批和收据。取回[归档 v0.8.0](https://github.com/mashengweiejian-hash/core-s/releases/tag/v0.8.0)，核验 `SHA256SUMS` 的 SHA-256 为 `3dc41580eeb4c42c45ceb1b83d9fb61c2a7de2b356f4c400158fe2b1bf113285`，再核验原平台包、二进制和 SDK。
2. 历史 v0.1 至 v0.6 收据只在隔离副本用原工具、原 SDK 和原规则离线回放。保留原始存储。跨规则结果不得当作同规则对照。
3. 回退时恢复原版 CLI、配套扩展、SDK、源码及锁文件。关闭旧服务，在独立缓存内按原规则冷检。重新授权后再取新快照，拒绝复用失效句柄。见[迁移与回滚](MIGRATION.md)。
