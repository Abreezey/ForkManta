<div align="center">

<img src="docs/images/manta-glass.webp" width="360" alt="" />

# ForkManta

追踪 n8n 工作流副本之间的记忆串读，修复后在新环境中复测。

[English](README_EN.md)　/　[在线回放](https://abreezey.github.io/ForkManta/?lang=zh#demo)　/　[检查工作流](https://abreezey.github.io/ForkManta/?lang=zh#check)　/　[本地安装](#快速开始)　/　[SDK](docs/SDK_API.md)

</div>

[![传播溯源图中，原件 A 从共享的 PostgreSQL 聊天表读取了副本 B 的第 7 条记录](docs/images/desktop-trace.jpg)](docs/images/desktop-trace.jpg)

## 工作台导览

在 [n8n 模板 #5749](https://n8n.io/workflows/5749-create-a-slack-ai-chatbot-with-threads-and-thinking-ui-using-openrouter-and-postgres/) 的隔离实验中，客服 A 把 B 的订单号 `Maple8452` 报给了自己的客户。沿时间线回看，A 在第 5 次执行时读到了 B 写入的第 7 条记录。

自动恢复保留了 8 条记忆，隔离了 4 条。复测时 A 回答 `Orchid6137`，B 回答 `Maple8452`。导出后在新环境重导，五层检查全部通过。

<details>
<summary>查看修复前后对照和重导报告</summary>

[![修复后两位客服分别答对了自己的订单号](docs/images/desktop-repair.jpg)](docs/images/desktop-repair.jpg)

[![五层重导检查通过，10 项输入一致](docs/images/desktop-verify.jpg)](docs/images/desktop-verify.jpg)

</details>

[工作台首页](docs/images/desktop-home.jpg)　/　[浏览实机截图](https://abreezey.github.io/ForkManta/?lang=zh#desktop)　/　[备用站](https://forkmanta.pages.dev/?lang=zh)

## 答对订单号后，还能读到别人的记录吗？

能。另一次实验中，我们故意把 B 的三条记录分给 A，再逐条归还。只纠正订单消息，A 就答对了，但仍能读取 B 的两条记录。

| 从错误改派状态出发 | A 回答的订单 | A 的上下文含 B 的订单 | 剩余越权记录 |
|---|---|---|---:|
| 不干预 | Hazel3927 | 有 | 3 |
| 纠正订单输入 #7 | **Maple8462** | 有 | 2 |
| 再纠正确认回复 #8 | **Maple8462** | 无 | 1 |
| 再纠正售后偏好 #3 | **Maple8462** | 无 | **0** |

[实验条件与对照结果](docs/CASE_STUDY.md)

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
