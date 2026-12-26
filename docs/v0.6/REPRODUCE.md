# Core S v0.6 · 评审者复现指南

在候选分支的仓库根目录操作。使用 Git、stable Rust、Python 3.12+，保持 LF 检出并启用 Python 断言。先备齐工作区和 [starter](../../examples/starter/Cargo.lock) 锁定的注册表依赖。命令使用本地 Cargo 缓存，不安装或更改默认规则。示例是 Unix shell，使用独立的可写临时目录，避免自定义 `CARGO_TARGET_DIR`、全局 Git 过滤器及与目标文件重叠的任务。

## 用一条命令核对公开矩阵

```sh
python3 -Bu scripts/fast_ci.py contracts
```

脚本在两次独立测试中生成 v0.5 和 v0.6 的 JSON、Markdown。任一字节与另一次生成或检入版本不同都会失败。直接阅读 [199 行公开矩阵](capabilities.md) 或 [机器可读记录](capabilities.json)。127 个案例在 v0.6 各运行一次，另外 72 行属于 v0.4 和 v0.5。

## 从两个 Git 修订看到契约退化

```sh
cargo build --locked --offline --release -p cargo-core
export CORE_BIN="$PWD/target/release/cargo-core"
export PATH="$PWD/target/release:$PATH"
python3 -Bu scripts/check_m5_diff.py --demo
```

[演示脚本](../../scripts/check_m5_diff.py)在临时 Git 仓库产生三次提交。四个根互不调用，每个根各有一个直接调用方和一个上层调用方。第二次提交各改一处，第三次恢复。另在工作树写入无法编译的未提交版本。每次比较只读两个指定修订，并检查工作树和 Git 索引的文件内容及修改时间没有变化。

| 入口 | 第二次提交的变化 | 预期分配证据 |
|---|---|---|
| `update` | 具体实现由写字段改成分配 | `dispatch::<Device> → Writer::write → Box::new` |
| `release` | `Bag.slot` 的类型改为 `Reserve` | 隐式 `Reserve::drop → Box::new` |
| `enqueue` | 删除满容量早退 | `emit::<Buffer> → Buffer::put → Vec::push`，零容量也能触发 |
| `scan` | 给未消费的 `map` 加上 `any` | 非空输入第一项就会调用 `allocate → Box::new` |

预期按顺序输出 `REGRESSION 1`、`NO_REGRESSION 0`、`NO_REGRESSION 0`，分别为基准对退化、基准对恢复、退化对恢复。最后一对同时列出恢复的证明。脚本自身在全部断言成立时返回 0。两侧分别核对最短见证，未执行 L2。私有的 `enqueue` 只在本地原始证据中可见。

在含历史对象的完整仓库里，以下命令还会检测原七类场景并比较两个真实历史修订 `867d4cb` 与 `b6955e5` 的 starter。浅克隆可不带 `--historical` 运行 7 + 4 公开对照。历史对象只从本地仓库读取。

```sh
python3 -Bu scripts/check_m5_diff.py --historical
python3 -Bu scripts/check_m5_protocol.py
python3 -Bu scripts/check_rules.py
```

原始 CLI 的查看方式为 `cargo core diff --manifest-path examples/starter/Cargo.toml --base 867d4cb --head b6955e5 --rules v0.6 --json`。完整历史对照还需要本地 SDK 来源与隔离配置，推荐使用上面的脚本。对外只使用受限公开投影。工具故障返回 3，确认退化返回 1，仅证据不足返回 2，完整且无退化返回 0。

## 复现公开工程

准备 [冻结清单](pilots.json) 中的七个归档和 [pkg-config 0.3.34](../../scripts/v05/public.py)。可从 crates.io 对应版本下载，保留 `包名-版本.crate` 文件名。设置 `ARCHIVES` 为存放这些归档的目录，可重复传入 `--archives` 搜索多个目录。脚本先核对 SHA-256、上游修订及选根，再在临时目录执行原生测试和注解后复查。仅在可以执行这些公开工程的环境运行。

```sh
python3 -Bu scripts/v06/reproduce.py --binary "$CORE_BIN" --archives "$ARCHIVES"
```

预期 97 根与 [M4.1 扩展组](tables/m41-roots.csv)及 [P1–P4](tables/m41-pkg.csv)逐项相同。共 34 个独立证明、8 个违规和 55 个未知。脚本还对真实贝塞尔曲线库做仅注释变化的 Git 比较，核对枚举构造、直接调用边和其他未知根。9 个非公开入口不在复现包中。

## 独立核对成本和历史预登记

[成本短测](cost/short.py)需要同机的 [v0.5.0 发行版](https://github.com/mashengweiejian-hash/core-s/releases/tag/v0.5.0) 和候选 CLI，分别置于不同目录并保留 `cargo-core` 文件名。将 `RELEASE_CLI` 指向发行版可执行文件。仅四对编辑计时，热命中与恢复只核对结果。

```sh
python3 -Bu docs/v0.6/cost/short.py --baseline "$RELEASE_CLI" --candidate "$CORE_BIN"
```

[历史预登记说明](history.md)给出 Unix 单版 520 项的独立核验命令与逐项差异。以上命令均不会调度正式 RC。所有原始回执只适合留在测试环境。
