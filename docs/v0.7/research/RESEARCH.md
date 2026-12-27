# 独立研究记录 · 惰性迭代与析构边界

按 [PLAN §4](../PLAN.md) 单列。实验独立使用 stable Rust 与标准库，无产品依赖、工作区缓存或网络请求。未注册规则、证明事实或标准库摘要。正例、反例及额外公开库均不改变 [v0.6 冻结表](../../v0.6/tables/m5-roots.csv) 和发行门槛。

## 一个 N 候选，在两个公开库交叉检查

**假设**　在标准适配器身份、来源表达式与参数均已核实的前提下，构造并归还只读 `FilterMap` 可以把回调效应留到消费端。[Rust 迭代器说明](https://doc.rust-lang.org/std/iter/index.html)描述了惰性行为。原型把构造、拉取一次、丢弃三种动作分开记录，检查回调次数、构造前置条件、短路位置和捕获释放。

| 公开库及源码锚点 | E | F | C | S | 观察及后续阻断 |
| --- | ---: | ---: | ---: | ---: | --- |
| [ricemath-combinatorics 0.1.0](https://docs.rs/crate/ricemath-combinatorics/0.1.0/source/src/arithmetic.rs) 的 `lengths`，42–44 行 | 1 | 1 | 0 | 0 | M0 定位到范围、只读切片捕获与 FilterMap 构造。消费时仍须证明沿下标追踪的循环不变量 |
| 同库 [tree.rs](https://docs.rs/crate/ricemath-combinatorics/0.1.0/source/src/tree.rs) 的 `pairs`，21–25 行 | 1 | 1 | 0 | 0 | M0 定位到宽度常量 2 的 chunks_exact 与无状态 FilterMap。仍需唯一绑定标准方法并核实返回迭代器的消费与清理边界 |
| [icu_collections 2.4.0](https://docs.rs/crate/icu_collections/2.4.0/source/src/codepointinvlist/cpinvlist.rs) 的 `CodePointInversionList::iter_chars`，390–400 行 | 0 | 0 | 0 | 0 | 外库同构源码对照。只核对到 chunks、flat_map 和 filter_map，尚未关联原库运行时函数体。消费端还依赖编码转换与成对边界不变量 |

E/F 沿用 [M0 定义](../PLAN.md)。前两行来自 M0 已有映射，源文件与函数体摘要见 [样本清单](../../v0.6/pilots.json)。外库源码文件 SHA-256 为 `46118a7b957f04c12127a6032ddd1652af6fc65a5d61e1b7995aba5dd1aa562c`。以下缩小模型不替上游入口累计 E/F。任何版本、目标、特性、源码摘要不一致，或遇到无法唯一映射的体、陌生指令与未解析的调用边，都放弃实验事实。C 只在原首因核实消除后计入，S 还要求独立裁决。两项在本轮均为零。

### 复现与反例

在仓库根目录运行 [probe.rs](probe.rs)。编译输出放在独立临时目录，使用默认 panic 展开。程序只在所有断言通过后输出一行 JSON，按平台分别留档。

```sh
d=$(mktemp -d)
rustc --edition 2021 docs/v0.7/research/probe.rs -o "$d/probe" && "$d/probe"
```

| 逐项模型 | 预期观察 | 可证伪的推断 |
| --- | --- | --- |
| `ranges`，用只读筛选替换原循环 | 构造后丢弃为 0 次。首个结果前可能回调两次 | 一次 next 不能当成一次回调。显式拉取含 panic 的回调可触发恐慌 |
| `pairs`，宽度 2，输入三项 | 只处理一对，余项不进回调 | 把宽度改成 0 会在构造期间恐慌，尚未消费也不能略过参数检查 |
| `chars`，用原生 u32 模拟编码边界 | 跳过代理值后取到 A，共访问两块 | 人造奇数边界先产出 A，再拉取才因缺少上界而恐慌。反例针对丢失不变量的模型，不说明 ICU 合法构造可触发 |
| 按值捕获释放 | 从未拉取的回调不运行，捕获对象仍析构一次 | 仅凭惰性不能免除捕获资源的析构义务 |

上述动态样本只用于推翻过强假设。进一步研究应为任意后继与提前丢弃建立归纳证明，并跟踪回调跨返回值边界的所有权。

## 标准库候选审计规范

### std::process::Output

限已完成进程返回的完整自有值的正常析构。启动命令、等待进程、获取输出、克隆、格式化和外部过程均在审计范围外。

1. 固定标准库发行来源、rustc 完整版本和提交、sysroot 与相关实现摘要、目标三元组、cfg、panic 策略、全局分配器和链接输入。按定义身份核对标准类型，拒绝同名替身。逐目标复查 `ExitStatus` 的平台表示与析构。
2. 以 [Output 字段声明](https://doc.rust-lang.org/std/process/struct.Output.html) 和 [Rust 析构规则](https://doc.rust-lang.org/reference/destructors.html) 核对当前自定义 Drop，再按声明序审计 status、stdout、stderr。两个缓冲区均要求标准 Vec<u8>，不能用内存偏移推断析构顺序。
3. 分开记录四项效应。缓冲区可能释放已有存储，容量零单列。只有审计实际分配器释放路径及其钩子后才可排除新分配。逐字段检查恐慌与展开清理。逐项追踪剩余资源义务，禁止凭离开作用域直接销账。
4. 审计键加入调用方快照及清理路径，重放检查空缓冲、双非空、字段移动、已在展开和替换分配器。任一身份或摘要变动即撤销相关上下游结果。部分移动、异常清理、未知分配器或路径覆盖不全均保留 UNKNOWN。本记录未完成目标库审计。

### std::io::Error

[标准库允许自定义错误载荷](https://doc.rust-lang.org/std/io/struct.Error.html#method.other)。原型在捕获范围外创建值并校验具体载荷类型，再单独捕获 drop 的恐慌，要求自定义析构计数从 0 变为 1。这样构造期间的故障不能冒充析构反例。该阳性对照防止把任意装箱错误归入无恐慌析构。

来源开放或经动态擦除后不能证明封闭时维持 UNKNOWN。外部条件信任最多得到带前提、可失效的 TRUSTED。不能升级为独立证明，也不能据此改变 pkg-config 的 P1、P2、P4。
