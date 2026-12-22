# ForkManta 架构

[首页](../README.md) / [English](#english)

桌面工作台使用 React 和 React Flow，FastAPI 服务调用同一个 Python SDK。命令行可独立做资源发现、实验验证和导出。离线体验使用仓库中的预构建界面和脱敏历史案例。

```mermaid
flowchart LR
  W[n8n JSON] --> D[Resource discovery]
  D --> P[Static review]
  D --> S[Isolated n8n run]
  S --> T[Execution and storage traces]
  T --> F[Checkpoint replay]
  F --> R[Selective recovery]
  R --> E[Export]
  E --> V[Fresh sandbox verification]
```

| 环节 | 实现 | 主要问题 |
|---|---|---|
| 发现与适配 | [discovery](../src/forkmanta/discovery/)、[generic](../src/forkmanta/generic/) | 两份工作流实际指向哪些资源？ |
| 实机运行 | [runtime](../src/forkmanta/runtime/)、[identity](../src/forkmanta/identity/) | 请求以哪个身份执行？ |
| 来源与传播 | [provenance](../src/forkmanta/provenance/)、[graph](../src/forkmanta/graph/) | 哪条记录进入模型上下文或回答？ |
| 干预与恢复 | [counterfactual](../src/forkmanta/counterfactual/)、[recovery](../src/forkmanta/recovery/) | 修改归属是否改变读取、回答与权限？ |
| 回归与交付 | [verification](../src/forkmanta/verification/)、[export](../src/forkmanta/export/) | 导出件在新环境中是否仍能隔离并保留业务？ |
| 界面与服务 | [frontend](../frontend/src/)、[server](../src/forkmanta/server/) | 如何操作实验并查看底层记录？ |

## English

The desktop client uses React and React Flow. FastAPI and the CLI share the Python SDK. Static discovery identifies candidate collisions. Live experiments run isolated copies, record executions and associate reads and writes with business identities. A checkpoint lets the user compare recovery decisions against the same starting state.

A change in storage does not establish a change in model behavior. Inspect retrieval, actual prompts and outputs together. Export verification starts in fresh storage and separates initial leakage from later recall. Review the migration plan before acting on existing records.

Start with the [CLI and SDK](SDK_API.md) or inspect the [verifier](../src/forkmanta/export/reimport_verifier.py).

