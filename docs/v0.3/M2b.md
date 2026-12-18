# M2b · 原生写入、动态加减与错误传播

[研发范围](PLAN.md) · [冻结门槛](GATES.md) · [开发用例](../../scripts/check_m2b.py)

在开发分支上安装 CLI，执行 `cargo core check --rules v0.3 --json`。默认规则仍为 v0.2。工作区包版本为 0.2.1。以下变化只在显式选用 v0.3 时生效。

## 写入

```rust
pub struct Page { pub count: u32, pub limit: u32 }
pub struct State { pub page: Page }

#[core_contracts::contract(no_alloc, no_panic)]
pub fn add(s: &mut State, d: u32) {
    if s.page.count <= u32::MAX - d {
        s.page.count += d;
    }
}
```

- `Frame.records` 是可变记录的唯一存储。引用只携带根编号与字段前缀，字段使用不可变数值坐标。写回切换版本，已保存的值继续引用旧坐标。路径独立执行，任一可达出口未证即不能通过。
- 对原生整数的 `+=` 和 `-=`，先确认左侧是可静态定位的局部、命名字段或受限的直接解引用。求值右侧一次，成功后才读取左值当前版本、检查运算并写回。即使右侧函数重写了父对象，也不会读到旧值。父对象的完整结构体字面量按源码顺序求值，取齐后才替换子树。
- 复用原有三层字段布局。仅支持有明确来源的临时可变实参，拒绝同根前缀重叠、存储引用、间接别名和不稳定左值。跨模块要求原有契约。记录调用依赖实际执行的被调函数，不能使用仅适用于标量转发的摘要捷径。
- 对含嵌套字段的根，允许在访问字段之前提前返回。所有完成路径均未访问嵌套字段时保留 G2 的 `RECORD_FIELD` 边界。

## 数值

对至多 64 位的建模原生整数，用 i128 表示两个操作数的数学结果。在[差分约束](../../crates/core-engine/src/walk/difference.rs)之外，[条件求和关系](../../crates/core-engine/src/walk/difference/sums.rs)记录 `a + b = z`。减法 `x - y = z` 记录为 `z + y = x`。每次只传递有证据的差值范围，例如 `z - a` 的上下界来自当前路径上的 `b`。若 `p + d = MAX`、`x + d = r`，两式消去同一版本的 `d` 得到 `r - MAX = x - p`。不同版本的同名变量不能被消去，除非已证明值相等。

普通运算需证明完整可达范围不越界。checked 按下溢、范围内和上溢分支，只有范围内分支交付数值。失败保留操作数，饱和分支使用边界值，回绕分支使用调整后的值。保留 G2 对直接丢弃动态 checked 结果的限制，包括 `let _ = x.checked_add(d);`。每条路径最多 48 个符号、24 个动态求和关系，每次传播最多 16 轮，超限返回 `UNKNOWN`。有限区间推理可能保守拒绝安全程序。

## 错误出口

[传播检查](../../crates/core-engine/src/walk/propagation.rs)复用编译通过后的标准类型身份。同型错误优先。新增 `ok_or` 和受限的零参数 `ok_or_else`。对无后缀整数字面量，仅在目标为 u8 或 i8 时按唯一整数来源处理。更宽的目标请显式写出错误类型，例如 `x.ok_or(5u8)?` 返回到 `Result<_, u16>`。

首批扩宽只处理上述明确的本地构造和可解析函数返回，检查符号、范围及标准库转换。直接传入的已构造 Result 参数仍只允许同型传播，满足旧控制和 M2a 边界。多解、自定义转换、未建模表达式及有副作用的错误构造不获证明。错误路径与提前 return 共享退出清理，保留已发生的写入。错误原子性由 L2 检验，不能从 no_panic 推出。

## 离线复验

预取依赖后在仓库根目录运行。Windows 将 python3 换为 python。

```sh
cargo install --locked --offline --path crates/cargo-core
python3 -B scripts/check_m2b.py
python3 -B scripts/check_top_up.py
```

[业务探针](../../scripts/check_top_up.py)在临时 credit 工程中只给原函数加两个属性并安装[独立测试入口](../../scripts/m2b/top_up.rs)。比较带花括号、换行归一为 LF 的函数体 SHA-256。用 u64 参考程序对照普通账户、已预留和已提交账户。通过公开 API 从零开始连续执行 u32::MAX 次零增量充值，单独检查 revision 溢出。由于 unspent ≤ limit，首个加法成功后第二个加法无法单独溢出。

另在故障副本上提前写入 revision。验证 L1 通过、L2 的失败字段与根因、最短序列、原故障重放、修复后同编号重放，以及全部 514 次有界验证。传入 `--evidence <新文件>` 可另存该次观察记录。新根、额外动作域和开发集不计入稳定版四工程的分母，也不参与 M4 未见计分。
