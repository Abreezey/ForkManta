# 一次串单，三种修复结果

[返回首页](../README.md) / [English](#english)

## 实验条件

我们在 Windows 11 上运行了 [Slack 模板 #5749](https://n8n.io/workflows/5749/)，使用真实 n8n、PostgreSQL 和 DeepSeek V4.1 Flash。Slack 事件和订单为合成输入，未连接真实客户账号。下列记录来自同一组实验，仓库里另有离线案例，编号可能不同。

A 记住订单 `Maple8462` 和配送偏好“每周二下午送到南门前台”。B 记住 `Hazel3927`，换货时使用绿色纸盒。此实验规定副本间的订单必须隔离。我们让两个不同的测试用户共用聊天表和 Slack 线程键（thread_ts），模拟错误绑定。正常共享线程本身不构成违规。在这个条件下，A 在首次追问时回答了 B 的订单。

## 比较四个分支

从 `20261222-132233` 的 `step_02.json` 分支。检查点含 12 条记录，8 条进入恢复范围。另 4 条因并发写入难以区分或读过异侧信息而隔离。

| 选择 | A 的回答 | 代价 |
|---|---|---|
| 保持共享 | Hazel3927 | 串单持续 |
| 全量清空 | 无法复述 | 合法历史也丢失 |
| 自动选择性恢复 | Maple8462 | 保留可归属记录，4 条隔离待审 |
| 手动把 B 的 #3、#7、#8 分给 A | Hazel3927 | 3 条越权，B 无法复述自己的订单 |

![从同一检查点重跑](images/branches.png)

## 哪条记忆改变了结果？

无干预对照复现串单。单改 #8、单改 #3 或改无关记录 #1，A 仍答错。只纠正 #7 后，A 答对了，但仍读到 #8 中的订单。纠正 #7 和 #8 后，A 的上下文干净，未被本次追问使用的 #3 仍然越权。

![纠正不同记忆后的分支结果](images/decision.png)

纠正全部三条后，恢复分支 `20261222-132651` 的 8 条记忆通过归属核验，重启后双方仍能正确召回订单、偏好和新发票码。三条方案满足本例目标，最小性尚未完全确认。

## 怎样验证导出件？

[完整重导](images/verification.png)使用全新沙盘，检查结构、实际执行、原场景输入与隔离、业务回归，以及新学习与重启召回。早期泄露会使验证失败。缺少关键实发载荷或任一侧重启执行明细时，证据不足。测试新环境中的隔离配置与迁移生产历史是两件事。

| 运行范围 | n8n 成功执行 | 模型调用 | Tokens |
|---|---:|---:|---:|
| 原始 14 组实验，含分支、修复和重导 | 92 | 92 | 10,605 |
| 修订后从同一 E3 重新导出，快速 134355 和完整 134438 | 30 | 30 | 3,812 |
| ForkManta 1.0.0 安装包重新导出并完整重导 145315 | 20 | 20 | 2,943 |

这些数字来自单个工作流的多次执行。模型回答和可用修复集合随输入、历史及模型版本变化。

## English

[Back to the overview](../README_EN.md)

We ran [Slack template #5749](https://n8n.io/workflows/5749/) with real n8n, PostgreSQL and DeepSeek V4.1 Flash on Windows 11. Slack events and orders were synthetic. The bundled offline recordings come from separate runs.

A stored `Maple8462` and requested Tuesday afternoon delivery. B stored `Hazel3927` and requested green packaging for returns. We deliberately reused a table and Slack thread key across copies that required isolation. Sharing a thread can be legitimate under a different policy. A later quoted B’s order. We forked checkpoint `step_02.json` of `20261222-132233`. Eight records were eligible for recovery. Four others were quarantined because concurrent writes obscured ownership or the model had read foreign data.

| Branch | A’s response | Trade-off |
|---|---|---|
| Keep sharing | Hazel3927 | Disclosure persists |
| Clear history | Unable to recall | Legitimate history lost |
| Selective recovery | Maple8462 | Four records quarantined for review |
| Assign B’s #3, #7 and #8 to A | Hazel3927 | Three ownership violations and B loses recall |

The unchanged control reproduced the fault. Correcting #8 alone, #3 alone or unrelated #1 did not fix it. Correcting #7 restored the right answer. Correcting #7 and #8 removed B’s order from A’s context. B’s returns preference #3 was still accessible to A. Restoring all three satisfied the tested goals. Global minimality remains unconfirmed.

The original 14 runs produced 92 successful n8n executions and 92 model calls (10,605 tokens). After the verifier revision, we exported E3 (`20261222-132651`) again. Quick and full verification in fresh sandboxes added 30 executions and 30 calls (3,812 tokens). Full run `20261222-134438` passed all five layers. A later correct answer cannot erase an earlier exposure. Missing requests or missing restart evidence for one side prevent full verification.

The ForkManta 1.0.0 wheel was then installed in a clean environment. We re-exported the same E3 repair and ran full verification again (20261222-145315). All five layers passed with 20 n8n executions and 20 model calls (2,943 tokens). Both agents recalled their own order, preference and invoice code after an n8n restart.

These are repeated runs of one workflow. They do not measure ecosystem coverage or demonstrate migration of production history.

