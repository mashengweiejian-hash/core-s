# Core S 0.5 release candidate evidence

The joint decision covers product commit `9acd71a6a002101d92664d0cb5bd2bb93a87a2e8`. The [Linux and Windows run](https://github.com/mashengweiejian-hash/core-s/actions/runs/51536760122) passed 22/22 jobs. A separate clean Apple Silicon run passed all 13 stages with the same locked Mac binary. The previous Mac attempt stopped on a temporary-directory alias in the external harness. Only the physical temporary-directory entry point changed. No earlier Mac scores were carried over.

| Scope | Observed on the candidate |
|---|---|
| Public [matrix](capabilities.md) | 36 fixtures × 2 rules, 72/72 expected outcomes on each host |
| History on Linux and macOS | 4,016/4,016 legacy results, 42/42 replay and rejection checks |
| Explicit v0.5 history | 520/520 on each Unix host including 45 preregistered exact differences |
| Integration | 40 cross-rule stale lookups and 161 mixed-workspace checks per host |
| Three unmodified pilots | 156 matching body digests, 33 native tests, 13 selected roots |

**Reading the result.** Of 13 unknowns after inventory, eight became independently verified and one exposed an integer overflow risk. Four [pkg-config roots](public-baseline.md) remain unknown. (9 − 0) / 13 = 69.23% net resolution. No trust grants, skips or waivers count as resolutions. The pilots measure a fixed sample. Only the public pilot is distributed. The engine matrix includes both expected rejections and unsupported cases.

This is candidate evidence collected before the version, SDK and default-rule switch. Published assets have a separate build and checksum manifest. The [diff guide](diff.md) explains the limits of static and behavioral comparisons.

## 联合签收口径

同一产品提交，分端独立验收。Linux 与 Windows 使用上述云端记录，Apple Silicon 使用独立空目录与原锁定程序跑完 13 个阶段。此前 Mac 批次因外部夹具的临时目录别名停线，本次统一物理入口，未沿用旧 Mac 局部成绩。历史四版与版本化反例核验合计分别为 4,016 与 42 项。显式 v0.5 每端 520 项，含 45 项预登记差异。

三项目固定样本的净解决率为 9/13。8 项获得独立证明，1 项检出整数溢出风险，余下 4 项均为 `pkg-config` 的未知结果。私有试点只披露汇总。以上是候选阶段的证据，发行件按正式版本独立构建并提供校验清单。
