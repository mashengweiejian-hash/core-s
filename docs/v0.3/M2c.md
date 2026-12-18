# M2c · 切片窗口与整数短路归约

[研发范围](PLAN.md) · [验收门槛](GATES.md) · [开发集](../../scripts/check_m2c.py) · [业务复核](../../scripts/check_slices.py)

仅 `--rules v0.3` 启用。默认仍为 v0.2，五个包仍为 0.2.1。示例工作区保持原样。下列函数在临时副本中添加 `#[core_contracts::contract(no_alloc,no_panic)]` 后接受检查。

```rust
pub fn has_separator(bytes: &[u8]) -> bool {
    bytes.windows(2).any(|w| w == b"\r\n")
}

pub fn net(entries: &[i64]) -> Option<i64> {
    entries.iter().try_fold(0i64, |a, &n| a.checked_add(n))
}
```

## 静态证明

- [切片身份](../../crates/core-engine/src/walk/iterators.rs)来自已绑定的不可变原生整数切片。元素类型和切片身份随值传递。支持至多 64 位的整数，包括当前平台字长。固定数组、可变切片、引用元素、伪同名方法、额外迭代器适配器不取得上述证明。
- [窗口](../../crates/core-engine/src/walk/windows.rs)使用整数字面量或解析到字面值的 `const K: usize`。宽度零在构造处触发 `PANIC / ZERO_WINDOW`，即使从不执行闭包。局部变量或动态宽度返回 `UNKNOWN`。若长度小于 K，结果直接为假。
- 非空窗口序列的每次调用都满足长度为 K。谓词只读窗口及标量，不能改变下一次调用的环境。用一扇任意窗口覆盖所有位置。真分支覆盖首个命中，假分支覆盖全部失败。保留布尔短路、分支、相等比较和下标界限。对同一常量下标保留同一值，动态下标在证明安全后使用独立值。相邻窗口重叠与输入原始字节之间的相关性不用于证明。支持窗口在左的定长字节串比较。可达 `Box::new` 和显式 `panic!()` 或字面量恐慌分别交给原有效应检查。状态修改、任意函数调用和复杂捕获保守拒绝。
- [顺序归约](../../crates/core-engine/src/walk/fold.rs)把受限闭包完整解析为同型整数的一次原生运算。空输入返回初值，首项按实际初值计算。其后对任意已成功前缀 j，累加器处于类型 T 的取值范围，剩余项只读，外部资源与进入前相同。取任意 T 类型累加器和下一项，用现有算术内核划分数学结果。落在范围内的分支保持不变式，前缀增长一项，剩余长度减一。越界立即返回 `None`，经 `?` 早退仍走既有析构和义务核查。没有将 `None` 接回循环的路径。普通加减若可能越界则报 `PANIC / OVERFLOW`。
- 接受 `|a, &n| a.checked_add(n)`、`|a, n| a.checked_sub(*n)` 等形式。类型上界覆盖全部后续前缀，会丢失具体元素之间的相关性。判断只保证所声明的效应和义务，不能推出业务结果唯一。复杂闭包、转换、复合累加器或证明预算不足返回 `UNKNOWN`。

## 离线复现

在已预取依赖的仓库根目录执行，确保新安装的 `cargo-core` 位于 PATH 首位。

```sh
cargo install --offline --locked --path crates/cargo-core --root target/m2c
export PATH="$PWD/target/m2c/bin:$PATH"
python3 -B scripts/check_m2c.py
python3 -B scripts/check_slices.py
python3 -B scripts/check_top_up.py
```

每个开发用例先通过普通 Cargo 编译，再对照增量与冷检 JSON。业务脚本对原函数体按 LF 规范化，含两端花括号计算 SHA-256。原规则首报分别为 `UNSUPPORTED_EXPRESSION` 和 `UNSUPPORTED_SLICE`。前者缺少窗口、谓词与字节比较语义，后者还需要顺序迭代和短路归约。每项注入只留在副本中，验证旧查询失效，再恢复原文复检。

[逐字节扫描](../../scripts/m2c/separator.rs)与 [i128 逐项核算](../../scripts/m2c/net.rs)是独立原生 Rust 测试。范围检查先于缩窄，覆盖溢出后抵消和长前缀。它们提供有限行为证据。稳定四工程仍按 23 根、10 个入口、每个规则 48,300 次尝试单独计量。加注解后 file-link 为 7 根，credit 的 net 副本为 9 根，top_up 在另一个 9 根副本中验证。
