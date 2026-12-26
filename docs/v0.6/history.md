# 显式 v0.6 · Unix 历史预登记

[候选门槛](GATES.md) · [逐项清单](history.json) · [校验程序](../../scripts/v06/history_verify.py)

本轮只预扫显式 `--rules v0.6`。沿用 [v0.5 已批准的 475 + 45 项](../v0.5/RC.md)作为逐项基线，旧规则、输入、原裁判和历史记录均保留。Mac 预扫与 Linux 期望列分别标示，正式 RC 须在每个 Unix 宿主从空目录重跑。Windows 不使用依赖 Unix 进程信号和文件锁的这套程序。

## M5 本机预扫结果

2026-12-26，候选 `46f17db`，`rustc 1.99.1`。Mac 全新单轮用时 9 分 46 秒，**520/520** 对齐，三份反例的绑定与前后重放均通过，未登记差异 0。另将同一批 Mac 输出按 Linux 的既有投影计算，520 行均与 Linux 期望匹配。Linux 宿主实跑保留给 RC，本次不计入正式验收。

| 对象 | SHA-256 |
| --- | --- |
| Mac 预扫二进制 | `8f8c75e79010016b927f8f435b6176da00c94c10070d2880a0a21ee9cbb35472` |
| [登记文件](history.json) | `79a63a5e853371223b23224fc169f69c38d09d2fbd2ce972f72f208f5e55bbd9` |

## 如何复核

在仓库根使用项目锁定的工具链、离线依赖、候选 `cargo-core` 和启用断言的 Python 3。命令默认使用 `target/release/cargo-core` 并在仓库外创建独立临时目录。可以事先设置 `CORE_BIN` 和 `OUT`，其中 `OUT` 应指向尚不存在的目录。以下命令仅运行这 520 项，不安装、不切换默认规则、不触发 RC。已有同一轮结果时去掉 `--collect` 可只读核验。

```sh
OUT="${OUT:-$(mktemp -d)/history}" && printf '%s\n' "$OUT" && python3 -Bu scripts/v06/history_verify.py --collect --binary "${CORE_BIN:-target/release/cargo-core}" --save "$OUT"
```

- [采集程序](../../scripts/v06/history_parallel.py)一次物化同一份公开输入。在四棵独立临时树运行 `cache`、`prove + edges`、`extra + replay`、`transactions + pilot + portability + records`。各组独占 CLI 副本、Cargo home、构建目录、缓存与临时输出。所有脚本在本组按原序执行，超时与断言沿用冻结值。对每组逐段校验原件和副本 SHA-256。任何组失败则保留该轮输出并拒绝计分，禁止拼接。
- [版本适配](../../scripts/v06/history_scan.py)仅修改临时树内的预期检查。原始样本源码不变。旧 schema 校验前先验证顶层规则身份，解析失败的 `--bad` 不得携带它。完整记录仍含该字段。52 对增量与独立冷检继续用全新 target，保留 38 PASS、9 REJECT、5 UNKNOWN。
- 在 [原比较器](../../scripts/v06/history_rows.py)归一化前，先核对 3 份反例的真实内容哈希、版本绑定、验证结果、原快照、重放与修复后的不再复现。通过后按原规则替换二进制摘要、时间与不稳定 ID，同时保留 ID 引用关系。对 172 个独立 L1 样本只接受驱动生成的 UTC ISO 时间格式，跨年沿用相同占位符。Mac 使用完整规范化对象，Linux 使用原 `portable` 投影，只排除编译器警告、警告计数和 rustc 消息及次要位置，保留主位置、错误码和引擎诊断。
- 每行 `darwin` 和 `linux` 分别给出 `[v0.5, v0.6]` 的规范化 SHA-256。`rules` 是应出现的规则回显次数。`edits` 是其余字段的精确三元组 `[路径, 旧值列表, 新值列表]`，空列表表示键缺失，单元素列表表示该位置的 JSON 值。若 Linux 投影不同则使用 `linux_edits`。校验器逐条核对新摘要，再逆向还原所有登记字段，严格核对每次规则回显并重算已批准旧摘要。拒绝漏行、额外记录、重复键和任意未登记偏差。
- 审查依据为旧批准记录、冻结源码、独立推导的作用域与类型接口以及三个反例身份。旧清单 SHA-256 为 `452494c945781f7c495ade112f9a21b17668b992681facd1772b82535733e973`，原比较器 SHA-256 为 `77cfa50b22b8f95269b9da64a10653ce335a782c257668cf81c40e4e0ad8a109`。预扫中发现差异先查原夹具、调用路径与规则边界，禁止用候选实测输出直接回填期望。

## 差异逐类说明

整份清单逐行列出 520 个键。59 行完全一致，428 行仅新增规则回显，其余 33 行另有下列变化。33 行共登记 123 处字段变化，包含 4 项 UNKNOWN → PASS。全表 457 行共 618 次 `core.agent.v1` 顶层规则回显，重复来自增量与冷检、事务和操作验证等多次响应。以下条数互斥，未单列的字段仍按原预期校验。

| 键或组内序号 | 行 | 依据 |
| --- | ---: | --- |
| `boundaries/09` | 1 | 唯一公开重导出可绑定到已证函数，UNKNOWN → PASS。 |
| `controls/58` | 1 | `?` 的错误分支为标准无损 `u8 → u16` 转换，UNKNOWN → PASS。 |
| `development/outside_fields1` | 1 | 结构体只有静态只读借用字段，忽略该字段不移动或析构资源，UNKNOWN → PASS。 |
| `development/outside_loops3` | 1 | `while n > 0 { break; }` 只可能零次或一次进入，UNKNOWN → PASS。 |
| `controls/59` | 1 | 未解析的 `std::mem::forget(g)` 仍为 UNKNOWN，跨度从整次调用收窄至 `std::mem::forget`。 |
| `development/iter1` | 1 | `*x + 1` 在首元素 255 上仍为 PANIC。新见证等价地写出 `s.len Greater 0` 并标明 `iter: first`。 |
| `new-families/bytes1` | 1 | 首项为 3 时 `v-4` 仍有 PANIC 见证。任意后继值经近似读入，次诊断保留 UNKNOWN，原因改为 `UNPROVEN_REACHABILITY`，定位于该减法表达式。 |
| `development/outside_fields3, outside_loops1, outside_loops2` | 3 | 数组字段在入参布局处阻断，`checked` 从 1 变为 0，已访问列表为空。反向迭代和分块迭代仍超出子集。UNKNOWN 不变，登记原因与精确位置。 |
| `development/outside_fields2, outside_std0` | 2 | 前一用例证明成功后发布缓存，后续读取从 revoked 变为 changed，按接口失效，仍执行检查。 |
| `differential/03, 06, 20` 与 `agent/09, 11` | 5 | 私有改名、公开改名及同名重绑定改变作用域，相关接口失效，重新执行并同步 impact 的 last_change。 |
| `agent/00, 01, 05, 17, 18, 19, 22, 23` 与 `transactions` | 9 | 作用域、依赖与模型版本进入接口摘要。覆盖已证、上下文、资源、别名、库名变化、并发与恢复。 |
| `ce@217, ce@222, ce@232`、`pilot/atomic, same-seed, duplicate`、`portability/two-causes` | 7 | 执行记录与反例文件的身份按接口与 v0.6 绑定共同变化。四条重放命令显式携带 `--rules v0.6 --json`。失败根、序列、收缩和修复结果仍锁定。 |

## 预扫发现与保留的边界

初次检查发现尚有未履约资源时的 `unwrap` 恐慌被降级。修复后 `controls/30` 保持 `PANIC / UNWRAP`。后续预探发现多级可变标量投影被聚合布局路径遮蔽，12 个既有读写、边界和覆盖对照降为 UNKNOWN。恢复纯标量树原投影语义，并递归排除含自定义析构或释放存储的字段。四级深度仍为 `RECORD_DEPTH`，未投影的嵌套记录仍为 `RECORD_FIELD`，其 L2 保持 `NOT_RUN`。`boundaries/16` 中旧 `vec!` 宏继续同时报告分配和未建模的索引类型，保留两条路径。所有失败轮次不参与计分。对两个平台的期望分别逐条添加一个未登记字段或数组元素，校验器拒绝 1,040/1,040 个变体。这项检查只验证比较器。
