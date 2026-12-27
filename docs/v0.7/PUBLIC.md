# G5 公开工程与实际编辑任务

[验收条款](GATES.md)要求两次独立构建与三类真实入口。两者分开计数。所有输入取自
[冻结样本](../v0.6/pilots.json)、[pkg-config 固定版本](../../scripts/v05/public.py)
与[逐根基线](../v0.6/tables/m5-roots.csv)。不读取私有工程。

## 复现

使用 stable Rust、Git、Python 3.12+，将同一候选的 `cargo-core` 加入 PATH。
先在源码根目录执行 `cargo fetch --locked --manifest-path examples/starter/Cargo.toml`，
预取 SDK 锁定的依赖。将八个经过许可的上游 `.crate` 按原文件名放入
`CORE_G5_ARCHIVES` 指向的目录，或使用已缓存的 Cargo 包。完整模式在 GitHub Actions
上未指定归档目录时从 crates.io 的静态站点预取，逐包核对 SHA-256 后离线解包与运行。
指定已存在的空输出目录 `CORE_G5_OUT` 以保存公开 JSON。

```sh
python3 -B scripts/g5_public/check.py
```

`--light` 仅使用本地的 `ricemath-combinatorics-0.1.0.crate` 与 SDK 依赖缓存，执行三类编辑任务。
此模式没有 97 根的复核成绩。

## 复核口径

两个全新的临时目录分别准备独立 Cargo 缓存、目标目录和源码副本，校验上游版本、
清单、锁文件与函数体。沿用冻结样本的 SDK 0.5.0 清单和标注，验证 CLI 使用规则
`v0.6`。每次先后构建并运行原版和标注版原生测试，另记 easings 的 66 次有限性观察。
比对两次逐根裁决、覆盖、位置、见证与首因，保留 Bézier 查询、影响和只改注释的
双修订 Git 对照。公开结果写入 `public-result.json` 与 `public-projection.json`。
两次投影必须逐字节相等。跨端另比 `common96_sha256`，保留各端完整 97 根。P3 按目标
分别要求 Unix 的 `PANIC` 和 Windows 的 `UNKNOWN`，此处检查静态路径。

## 编辑任务与误读风险

第三个独立副本运行[真实 LSP](LSP.md)，使用 `src/necklace.rs` 中原有函数与调用边。
每轮只给一个根标注 `no_panic`，使工作区状态与该根对应。初次保存后加一行注释，
再恢复原字节，三次分别核对草稿撤证、新快照、声明或诊断位置、Hover 适用范围、
见证边界、反向调用者位置与跳转后的 Hover。函数体不变。

| 入口 | 预期 | 反向导航到 | 需避免的误读 |
| --- | --- | --- | --- |
| `alphabet` | PASS | `count` | 单根证明不覆盖调用者 |
| `rotated` | PANIC，OVERFLOW | `least_rotation` | 单独检查内部入口，不代表外层调用必然溢出 |
| `count` | UNKNOWN，UNSUPPORTED_EXPRESSION | `necklace_count` | 未建模的表达式不提供安全保证 |

`public-experience.json` 逐次记录文档版本、代次、UTF-16 位置、未覆盖边界和
毫秒耗时。坐标以源码声明和冻结表的一基字节位置独立换算。保存计时从发送
`didSave` 到新快照，检查计时包括定位及反向导航。定位偏移、错误状态或跳转
失败立即报错并给出脚本行号。体验采样不进入性能阻断线统计。
