# 本地安装与实机实验

[中文首页](../README.md) / [English](#english)

## 浏览离线案例

在仓库根目录打开 PowerShell。使用 Python 3.11 或更高版本。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\forkmanta.exe serve --host 127.0.0.1 --port 8765
```

打开 [工作台](http://127.0.0.1:8765)，按 Ctrl+C 停止。安装依赖可能需要联网。桌面界面和历史案例已包含在源码中。若 8765 已被占用，修改端口和访问地址即可。

## 运行真实工作流

以下以 Windows 11、Python 3.13、Node.js 24、n8n 2.50.16 和 PostgreSQL 为例。先停止上面的离线服务。使用没有生产凭据的隔离环境。

1. 安装 Node.js 24，以及提供 `initdb`、`pg_ctl` 的 PostgreSQL 工具。用以下命令安装数据库驱动和独立的 n8n。已有本地 n8n 时可跳过 npm 命令。
2. 如果没有 `.env`，从模板复制一份。在本地编辑配置，填写模型地址、模型名称、密钥、n8n 入口和数据库可执行目录。
3. 运行环境检查。确认需要的依赖可用后启动服务。导入已检查的工作流，先看静态结果和运行支持范围，再启动实机实验。

```powershell
.\.venv\Scripts\python.exe -m pip install ".[db]"
npm install --prefix ./forkmanta-n8n-runtime n8n@2.50.16
if (!(Test-Path .env)) { Copy-Item .env.example .env }
Resolve-Path ./forkmanta-n8n-runtime/node_modules/n8n/bin/n8n
```

将最后一行的绝对路径填入 `FORKMANTA_N8N_BIN`，将 PostgreSQL 的 bin 目录填入 `FORKMANTA_PG_BIN`。按工作流需要配置 Redis 或 Qdrant。模型兼容配置参考 [环境变量模板](../.env.example)。

```powershell
.\.venv\Scripts\forkmanta.exe runtime doctor --env-file .env
.\.venv\Scripts\forkmanta.exe serve --host 127.0.0.1 --port 8765 --env-file .env
```

如出现 `placeholder_unconfigured`，请把模板中的密钥占位符替换为本地测试密钥。不要把环境文件或真实对话提交到仓库。模型调用可能产生费用。外部数据库只能使用独立测试实例。Linux、macOS 和 [Docker Compose 模板](../docker-compose.runtime.yml) 未在独立主机上完成验证。

## English

The offline UI ships with the Python package. Start with the [quick start](../README_EN.md#quick-start). Installation may require network access. Stop the server with Ctrl+C before switching modes.

For live runs, the reference environment used Windows 11, Python 3.13, Node.js 24 and n8n 2.50.16. Install PostgreSQL tools including `initdb` and `pg_ctl`. From the repository root, activate the virtual environment or use the explicit paths below.

```powershell
.\.venv\Scripts\python.exe -m pip install ".[db]"
npm install --prefix ./forkmanta-n8n-runtime n8n@2.50.16
if (!(Test-Path .env)) { Copy-Item .env.example .env }
Resolve-Path ./forkmanta-n8n-runtime/node_modules/n8n/bin/n8n
```

Edit `.env` locally. Set `FORKMANTA_N8N_BIN` to the resolved path, `FORKMANTA_PG_BIN` to the PostgreSQL bin directory and the three `FORKMANTA_LLM_*` settings to an OpenAI-compatible test endpoint, model and key. Configure Redis and Qdrant only when required. Do not use production databases or real messaging accounts.

```powershell
.\.venv\Scripts\forkmanta.exe runtime doctor --env-file .env
.\.venv\Scripts\forkmanta.exe serve --host 127.0.0.1 --port 8765 --env-file .env
```

Open the [workbench](http://127.0.0.1:8765). Choose **导入工作流** (Import), inspect the workflow and check supported paths. **启动隔离实机实验** starts a live run and may incur model charges. Linux, macOS and Docker Compose are reference paths pending independent host testing.

