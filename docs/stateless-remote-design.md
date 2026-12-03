# 无状态 Remote 版与去 IPC 架构设计（独立规划文档）

> 本文档为 `remctl-mcp` 需求 6 的独立架构规划，当前阶段暂不实施，留存供后续启动远程无状态网关版本时直接落地。

---

## 一、背景与动机

当前本地架构采用 `MCP Client -> Stdio (rpc.py) -> TCP 127.0.0.1:8765 -> service_daemon.py -> ToolService`：
1. 本地 TCP `8765` 无鉴权，存在同机越权风险；
2. 面向云端/团队远程部署时，进程内再套一层本地 TCP Daemon 徒增复杂度，且不利于水平扩缩容；
3. 子进程拉起竞态与固定接收缓冲区增加了排障成本。

---

## 二、目标架构：单进程双传输（无 IPC）

彻底移除 `service_daemon.py`、`service_client.py` 与 `ToolFacade` 的本地 TCP 转发层，统一为单进程直连 `ToolService`：

```mermaid
flowchart LR
    subgraph Local["本地模式 (Stdio)"]
        IDE["Claude / Cursor / OpenCode"] -->|stdio JSON-RPC| StdioApp["Stdio Transport"]
    end

    subgraph Remote["远程无状态模式 (Streamable HTTP)"]
        Client["Remote MCP Client / Gateway"] -->|POST /mcp + Bearer Auth| HttpApp["Streamable HTTP Transport (stateless=True)"]
    end

    StdioApp --> Core["ToolService (进程内直连，无 IPC)"]
    HttpApp --> Core

    Core --> Drivers["Protocol Drivers"]
    Drivers --> AsyncSSH["AsyncSSH (SSH PTY / Exec / SFTP)"]
    Drivers --> PyPSRP["pypsrp (WinRM Runspace / CMD / Copy)"]
```

---

## 三、无状态 Remote 版的会话处理策略

在 `--transport http --stateless` 下，负载均衡器可能将连续请求路由至不同实例，因此不可依赖单机内存中的持久连接。推荐采用 **能力分层 + 只读配置优先** 策略：

| 模式 | 暴露工具集 | 状态模型 | 适用场景 |
| :--- | :--- | :--- | :--- |
| **Local Stdio** | 完整工具集（含持久交互会话 `remctl_session_*`） | 进程内状态，随客户端生命周期自动回收 | 个人本地 IDE（Claude Code / Cursor / OpenCode） |
| **Stateless Remote HTTP（默认远程模式）** | 仅暴露天然无状态工具（`remctl_exec`、`remctl_file_upload`、`remctl_file_download`、`remctl_host_*`） | 100% 无跨请求内存状态；支持只读共享主机清单或每次请求内联连接参数 | 多副本 K8s / Cloud Run / Serverless 水平扩展 |
| **Stateful Remote HTTP（可选 `--stateful`）** | 完整工具集 | 基于 MCP `Mcp-Session-Id` + 上游网关粘性路由 | 单实例内网团队共享终端 |

---

## 四、技术选型与安全要点

1. **协议框架**：后续落地 Remote Streamable HTTP 时，迁移至官方 Python `mcp` SDK（同时托管 `stdio` 与 `Streamable HTTP`）。
2. **热加载定位**：`ServiceHost` 退化为本地开发可选标志 `--reload`，生产与远程无状态模式默认关闭。
3. **鉴权与绑定**：Remote HTTP 模式内置 `REMCTL_MCP_API_KEY` Bearer Token 校验；未配置密钥时仅允许绑定 `127.0.0.1`。
4. **容器化分发**：提供多阶段 `Dockerfile`（非 root 用户、只读根文件系统友好、`/healthz` 健康检查、默认启动 `remctl-mcp --transport http --stateless`）。
