# Security policy

## Reporting a security issue

For ForkManta 1.0.x, use **Security → Report a vulnerability** if the repository offers private reporting. If the option is unavailable, open a public issue asking for a private contact channel **without including the vulnerability details**. Avoid posting exploit details, credentials, private workflow exports, customer messages or raw traces.

Include the affected version, operating system, workflow node types, expected outcome and the observed impact in the private report. A minimal example with synthetic inputs is best.

## Operating boundaries

- Bind the workbench to loopback. Use a disposable test environment and inspect imported workflows before execution. The local workbench is not a hardened multi-user execution service.
- Do not use production credentials, live messaging accounts or production storage. Use separate test resources and limit outbound access to services you intend to use.
- Live experiments can send prompts, history and retrieved content to the configured model endpoint. Review provider terms, cost and data handling before starting.
- Keep credentials in local environment settings. Review exported reports, database identifiers, screenshots and logs for sensitive data before sharing.
- Treat ambiguous ownership and incomplete evidence as reasons for manual review. A verified export covers the tested inputs and execution paths. Back up existing data and assess migration independently.

## 安全反馈

如仓库已开启私密报告，请通过 **Security → Report a vulnerability** 提交。如入口不可用，请在公开 Issue 中仅询问私密联系方式。请勿公开漏洞细节、原始工作流、客户数据或密钥。

仅在隔离测试环境运行经过检查的工作流。模型服务可能收到对话和检索内容。导出件与实验报告在分享前需脱敏。验证结果仅覆盖已测输入和路径，不能替代存量数据迁移审查。

