# M2a · 显式导入与有限分支

本页记录[研发方案](PLAN.md)第 2a 节的开发子集。包版本仍为 0.2.1。使用本分支的 CLI 执行 `cargo core check --rules v0.3 --json`。默认 v0.2 和显式 v0.1 沿用旧规则。切换规则时需要重新取得快照。

## 绑定

```rust
use provider::io::{self as io, packet::{self, size as measure}};
use core::option::Option::{self as Maybe, Some as Hit, None as Miss};
```

Cargo 和 rustc 先确认依赖、可见性与类型。索引在当前模块内展开显式叶子，保留每项的文件和字节区间。`self` 绑定所在前缀，`as` 只改变本地名字。编译单元全部登记后，叶子按 Cargo 依赖边、绝对路径或声明模块绑定。检查调用时沿用原有的跨模块承诺要求。标准构造器只认完整身份，不能从一个末段名字推断来源。

工具不追踪通配符、重导出或以另一条导入作为起点的间接绑定。命名冲突、路径无法确定和缺失跨模块契约阻止证明。rustc 的私有访问、拼错路径等编译错误保留原有诊断。无法通过编译的控制样例单独计数。

## 分支

```rust
#[core_contracts::contract(no_alloc, no_panic)]
pub fn increment(value: Result<u8, u8>) -> u8 {
    match value {
        Result::Ok(n) | Result::Err(n) if n == 255 => 0,
        Ok(n) | Err(n) => n + 1,
    }
}
```

第一次守卫失败后，后续分支仍知道对应载荷小于 255。把条件改成 `n == 254` 会留下 255 的溢出路径。

- 被匹配表达式每条路径只求值一次。按源码顺序尝试，每臂最多 16 个顶层或模式，绑定一致，最多 64 臂。守卫失败时释放该臂绑定，保留比较事实。命中后只执行该臂，正常结束、提前返回和 `?` 分别清理本地作用域。
- 支持布尔值、整数常量、无字段枚举、`Option` 和 `Result` 的简单载荷。守卫允许简单读取、比较、逻辑短路和已建模的只读查询。任意调用、赋值、引用绑定、复杂解构及资源移动模式均在子集之外。
- 穷尽性由无守卫的分支证明。整数需要兜底。只列举部分载荷值不能覆盖整个变体，即使 Rust 能进一步证明穷尽，工具仍可能返回 `UNKNOWN`。支持已有同型错误传播和已建模的 `Option` 短路，不推断新的 `From` 转换。
- 缓存记录路径与单标识符模式的绑定。测试会单独改换同名依赖、枚举别名和整数常量别名，核对真实调用图、失效与冷检结果。

## 复验

预取锁定依赖并安装本分支的 CLI 后，在仓库根目录执行。Windows 用 `python`。最后三行沿用 Unix 的进程信号与文件锁回归。

```sh
python3 -B scripts/check_m2a.py
python3 -B scripts/regress.py --rules v0.1
python3 -B scripts/regress.py --rules v0.2
python3 -B scripts/regress.py --rules v0.3
```

[开发集](../../scripts/check_m2a.py)在临时工作区构造多个同名导出和独立依赖。每个 L1 用例先运行普通 Cargo 检查，再比较增量检查与 `--cold` 的完整响应，扣除缓存统计。关键切换另使用空目标目录。开发集与 [GATES.md](GATES.md) 中的锁后测试分开计量。
