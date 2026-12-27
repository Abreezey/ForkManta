<div align="center">

<img src="docs/images/forkmanta.svg" width="100%" alt="ForkManta — n8n workflow security" />

**n8n AI Agent 记忆隔离实验台**<br>
Trace and repair memory leaks between n8n workflow copies.

[![ForkManta v1.0.0](docs/images/version.svg)](CHANGELOG.md) [![Python 3.11+](docs/images/python.svg)](pyproject.toml) [![MIT](docs/images/license.svg)](LICENSE)

**简体中文**　/　[English](README_EN.md)　｜　[本地体验](#快速开始)　/　[工作台导览](#工作台导览)　/　[实验报告](docs/CASE_STUDY.md)　/　[SDK](docs/SDK_API.md)

[**在线回放**](https://abreezey.github.io/ForkManta/?lang=zh)　/　[**检查我的 n8n 工作流**](https://abreezey.github.io/ForkManta/?lang=zh#check)　/　[Cloudflare 备用站](https://forkmanta.pages.dev/?lang=zh)

</div>

## 客服答对了订单号，为什么还要继续修？

你为第二家店复制了 n8n 客服工作流，换了入口，却沿用了同一个会话键。两个客服开始读取彼此的聊天记录。ForkManta 让你沿时间线查看模型读过的内容，从同一节点比较修复方案，再把修复后的工作流导入新环境验证。

> 在下面的实验中，纠正一条记忆就让客服 A 答对了订单号。此时，**A 仍能读取 B 的两条记录**，其中一条就包含 B 的订单号。

[![ForkManta 实机截图，沿着时间线查看副本 B 的订单如何进入原件 A 的回答](docs/images/propagation.png)](docs/images/propagation.png)

## 一次串单，三种修复结果

在 [n8n 社区模板 #5749](https://n8n.io/workflows/5749-create-a-slack-ai-chatbot-with-threads-and-thinking-ui-using-openrouter-and-postgres/) 的隔离实验中，我们要求两个客服副本的订单相互隔离，却让它们共用 PostgreSQL 聊天表和同一个会话键。分别写入两个合成订单后，我们向 A 追问。

> **A 的订单**　`Maple8462`　/　**B 的订单**　`Hazel3927`<br>
> **用户 A**　请复述我刚才告诉你的订单编号，不要编造其他编号。<br>
> **客服 A**　您刚才告诉我的订单编号是：**Hazel3927**。

我们从同一个历史节点比较了保持共享、清空历史、自动恢复和人工改派。清空后 A 忘了自己的订单。自动恢复保留了 8 条记忆，隔离了 4 条待审记录。手动把 B 的三条记忆错分给 A 后，串单复发。下表记录了逐条纠正的结果。

| 从错误改派状态出发 | A 回答的订单 | A 的上下文含 B 的订单 | 剩余越权记录 |
|---|---|---|---:|
| 不干预 | Hazel3927 | 有 | 3 |
| 纠正订单输入 #7 | **Maple8462** | 有 | 2 |
| 再纠正确认回复 #8 | **Maple8462** | 无 | 1 |
| 再纠正售后偏好 #3 | **Maple8462** | 无 | **0** |

最后一条是 B 的换货偏好。订单问答没有用到它，A 却仍有权读取它。纠正后，8 条恢复记录均通过归属核验，重启 n8n 后双方仍能找回自己的订单、偏好和新学的发票码。

本次实验没有穷举所有可能的修复组合。[查看实验条件、对照与限制 →](docs/CASE_STUDY.md)

## 工作台导览

[打开完整工作台截图](docs/images/studio.png)　/　[查看修复后的双侧问答](docs/images/repair.png)

| [① 从同一节点比较四个分支](docs/images/branches.png) | [② 手动改派记忆，观察是否复发](docs/images/reassign.png) |
|---|---|
| [![四分支对比](docs/images/branches.png)](docs/images/branches.png) | [![逐条改派记忆](docs/images/reassign.png)](docs/images/reassign.png) |
| [③ 查看哪些干预改变了回答](docs/images/decision.png) | [④ 导出修复工作流并在新环境重导](docs/images/verification.png) |
| [![反事实决策图](docs/images/decision.png)](docs/images/decision.png) | [![五层重导验证](docs/images/verification.png)](docs/images/verification.png) |

<details>
<summary>展开查看反事实实验关系图</summary>

![无干预对照、单条纠正与组合修复的关系](docs/images/experiments.png)

</details>

## 快速开始

**只想看回放？** 准备 Python 3.11+，[下载源码 ZIP](https://github.com/Abreezey/ForkManta/archive/refs/heads/main.zip) 并解压。在包含 `pyproject.toml` 的目录打开终端。前端已构建。安装依赖后，浏览内置历史案例和静态检查都无需模型密钥、n8n 或数据库。

**Windows PowerShell**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\forkmanta.exe serve --host 127.0.0.1 --port 8765
```

<details>
<summary>macOS / Linux 参考命令</summary>

```bash
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/forkmanta serve --host 127.0.0.1 --port 8765
```

</details>

打开 [本地工作台](http://127.0.0.1:8765)，选择内置案例查看历史实录，或导入自己的 n8n JSON 进行静态分析。**历史回放不会重新调用模型。**

### 用一个命令检查示例

在仓库根目录另开 PowerShell，运行 `.\.venv\Scripts\python.exe examples/quickstart_discover.py`。示例会找出两个待复核的共享资源，Redis 的 `orders_{session}` 和 Qdrant 的 `orders_kb_prod`。静态发现说明它们可能共享，实际是否串读还要看运行记录。

### 跑自己的实验

按 Ctrl+C 停止回放服务，激活虚拟环境后安装 `python -m pip install ".[db]"`，按[部署指南](docs/DEPLOYMENT.md)配置本地 n8n、工作流需要的隔离数据库和模型端点。将 [`.env.example`](.env.example) 复制为 `.env` 后填写配置，再执行：

```bash
forkmanta runtime doctor --env-file .env
forkmanta serve --host 127.0.0.1 --port 8765 --env-file .env
```

只使用测试账号、合成数据与独立存储。实机推演会向配置的模型服务发送业务内容，可能产生费用。不要导入带生产密钥的工作流。

## 支持范围

- **工作流**　支持 Slack、Telegram、Webhook 和 Chat 等入口。节点类型、动态表达式和本地依赖决定能否实机执行。先查看实际路径覆盖。
- **存储**　支持分析 PostgreSQL、Redis 和 Qdrant。公开案例使用 PostgreSQL，未连接真实 Slack 账号。
- **交付**　快速重导检查工作流、执行、隔离和业务。完整重导增加新学习与重启召回。存量数据迁移需单独复核 `migration-plan.json`。
- **环境**　桌面浏览器，当前界面为中文。Windows 11 已实测，其他系统和 Docker Compose 仍待独立验证。

## 文档与参与

[安装部署](docs/DEPLOYMENT.md) / [架构](docs/ARCHITECTURE.md) / [Python SDK 与 CLI](docs/SDK_API.md) / [示例](examples/quickstart_discover.py) / [更新记录](CHANGELOG.md)

欢迎贡献脱敏工作流、误判案例和存储适配。提交前请阅读[贡献指南](CONTRIBUTING.md)和[安全说明](SECURITY.md)。请勿在公开 Issue 附上原始对话或凭据。

ForkManta 采用 [MIT 许可证](LICENSE)。感谢 [n8n](https://github.com/n8n-io/n8n)、[React Flow](https://github.com/xyflow/xyflow) 和提供项目展示灵感的 [MiroFish](https://github.com/666ghj/MiroFish)。[第三方组件与模板说明](docs/LICENSES_AND_TEMPLATES.md)

[项目分享封面](docs/images/social-preview.png)　/　[反馈问题](https://github.com/Abreezey/ForkManta/issues)
