# G4 手算登记

[工作区](../../examples/event-board/Cargo.toml)仅选 `-p logic --lib --rules v1.0`，编译配置为 stable dev、小端、64 位、panic abort、溢出检查开启。显式启用 proof，off 除外。boot 和 other 均在所选库以外。仅授予合成夹具、目标、根、规范摘要和第一代策略匹配的 spin 边界。任何一行均不表示整区已验证。

[变体](../../scripts/event_board/board.py)与[纸面判定](../../scripts/event_board/oracle.py)不读分析结果。[登记清单](event-board.lock.json)绑定源码、SDK、工具源树以及 [JSON](capabilities.json) 和 [Markdown](capabilities.md)。三目标各 9 个状态，每状态固定六个根位置，共 162 行。分母包括 6 个缺席位置，实际应发现 156 个根。每次单变更后恢复原态，另测相邻目标往返。恢复和往返不重复计分。宿主、可执行文件摘要、临时路径、时间、图和快照另记，无按宿主放宽的行。

| 状态 | 独立推导 |
|---|---|
| saved | 两字节写入两字节，标志为 1，入队前检查容量，读取检查下标，五个 V。出队在 Guard 内移动元素并更新长度，边界 T，严格码 2 |
| endian | 标志变为 256，走单元素表回退，下标 1 即可越界，decode 为 F，码 1 |
| copy | 两字节写入一字节，encode 为 F，码 1 |
| bounds | 取下标 4，peek 及直接调用者 front 均为 F，码 1 |
| opaque | 不能为内联汇编推定无效果，front 为 U，码 2 |
| locked | front 新增受审锁，V 降 T，码 2 |
| lost、off | 删除条件属性或关闭 feature，仅 encode 缺席，仍有 dispatch 的 T，码 2 |
| denied | 原码撤权，dispatch 由 T 转 U，码 2 |

以上未提及的根保持原态。诊断须核对原文位置和路径。PR 使用同一源变体的提交对，feature、撤权及目标切换单独测身份失效。只读端拒绝草稿、过期、无权限、未知与失联，不把它们解释为证明。详见[门禁](GATES.md)。
