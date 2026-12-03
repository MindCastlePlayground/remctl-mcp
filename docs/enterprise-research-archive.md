# 企业开发场景功能增强调研（独立归档）

> 本文档从本轮核心重构中裁剪并独立归档，作为 `remctl-mcp` 后续面向企业级落地时的能力演进参考蓝图。

---

## 一、安全治理与合规（企业准入核心）

| 能力项 | 企业痛点 | 推荐实现方案 | 优先级 |
| :--- | :--- | :--- | :---: |
| **凭据安全托管** | 明文 `servers.json` 无法通过企业信息安全审计 | 支持 **SSH Key / SSH Agent / 短生命周期 SSH 证书（CA）**；本地密码对接 OS Keyring（`keyring`）；企业级可扩展 HashiCorp Vault / AWS Secrets Manager / KMS 插件 | P0 |
| **命令安全护栏（Policy Engine）** | LLM 幻觉或 Prompt Injection 可能导致 `rm -rf`、误停生产库、窃取 `.env` | 引入三级风险分类（`read_only` / `mutating` / `destructive`）+ 规则引擎（基于 AST/正则拦截高危命令与危险管道）；按主机 `env` 标签实施差异化策略（如 `prod` 默认只读模式） | P0 |
| **人在回路审批（HITL）** | 生产环境变更需要人工二次确认 | 标记 MCP Tool `destructiveHint`；对高风险命令或 `prod` 变更触发 **MCP Elicitation** 交互确认，或在网关模式对接企业 IM（飞书/钉钉/Slack/企微）审批 Webhook | P1 |
| **双层不可篡改审计与脱敏** | 出事故后无法追溯“哪个用户的哪次 Agent 意图触发了哪条远端命令” | 输出结构化 JSONL 审计日志（含 `trace_id`、`caller`、`host_id`、`session_id`、`command`、`exit_code`、`file_sha256`、`duration`）；内置正则脱敏引擎自动遮蔽输出和日志中的密码/Token/私钥；支持推送至 SIEM / OpenTelemetry | P0 |

---

## 二、企业复杂网络拓扑支持

| 能力项 | 企业痛点 | 推荐实现方案 | 优先级 |
| :--- | :--- | :--- | :---: |
| **堡垒机 / 跳板机（ProxyJump）** | 生产与内网测试机禁止直连，必须经 1~N 级跳板机 | 基于 `asyncssh` 原生支持多级 `ProxyJump`（`tunnel` 参数）以及 `~/.ssh/config` 自动解析 | P0 |
| **动态端口转发 / 隧道管理** | 开发者与 Agent 调试远端内网 DB、Redis、Metrics、Debug 端口需要安全隧道 | 新增 `tunnel_open` / `tunnel_close` / `tunnel_list` 工具（支持本地转发 `-L` 与受控远程转发 `-R`，默认绑定 `127.0.0.1` 并受策略约束） | P1 |
| **企业堡垒机与云原生接入** | 许多企业使用 JumpServer、Teleport、AWS SSM、Tailscale SSH | 通过 `ProtocolDriver` 插件化扩展，将 SSH、WinRM、SSM、K8s Exec 统一在相同会话接口下 | P2 |

---

## 三、企业研发与排障高频生产力原语

1. **轻量级远端文件与代码操作工具**：
   - `file_list` / `file_stat`：列出目录、权限、大小、修改时间。
   - `file_read_range` / `file_grep`：按行号区间、尾部（tail）或关键词搜索读取远端大日志，避免把几百 MB 日志塞爆上下文。
   - `file_patch`：基于 unified diff 或精确替换安全修改远端配置文件，自动备份旧文件并校验写入结果，失败自动回滚。
   - `dir_sync`：增量目录同步（基于文件列表 + SHA-256/mtime 差异，仅传变更文件）。
2. **长任务持久化与协作**：
   - 支持绑定远端 `tmux` / `screen` 会话，网络闪断后可无缝重连恢复输出。
   - 多 Agent 会话隔离与只读共享。
3. **资产清单集成与安全批量编排**：
   - 从 `~/.ssh/config`、Ansible Inventory、`kubeconfig` 或企业 CMDB 导入主机列表，支持按 `tags`（如 `env=staging,role=api`）筛选。
   - 升级批量下发能力：支持**金丝雀先探**（先跑 1 台确认成功再并发其余）、并发度限制与 `fail_fast` 熔断、聚合对比各节点输出差异（相同输出折叠展示以节省 Token）。

---

## 四、团队化与企业级部署形态

| 部署模式 | 适用场景 | 架构要点 |
| :--- | :--- | :--- |
| **个人开发模式（Local Stdio）** | 开发者本机 Claude Code / Cursor / OpenCode | `uvx` 一键启动；复用本机 `~/.ssh/config` 与 SSH Agent / Keyring |
| **团队共享网关模式（Remote Streamable HTTP）** | 研发团队统一接入测试/预发/生产环境，或接入企业级 Agent 平台 | 基于官方 MCP SDK 的 **Streamable HTTP**；接入 OAuth 2.1 / OIDC 企业 SSO 与 RBAC（按角色限制可见主机与可执行命令级别）；集中式审计与审批；容器化沙箱运行 |
