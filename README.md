# remctl-mcp

`remctl-mcp` 是一个轻量级本地 stdio MCP 服务器，为 AI Agent 提供统一的 **SSH、SFTP 与 WinRM** 远程控制能力。

## 核心特性

- **统一协议栈**：SSH 交互 PTY / 单次执行 / 并发 SFTP 统一由 `asyncssh` 驱动；Windows WinRM 持久 PowerShell Runspace / CMD / 文件传输由 `pypsrp` 驱动。仅 2 个依赖，按需懒加载。
- **12 个统一 `remctl_*` 工具**：协议无关、低 Token 描述、完整 MCP Tool `annotations`（`readOnlyHint` / `destructiveHint` / `idempotentHint` / `openWorldHint`）。
- **混合主机命名 (`<ip>` / `<ip>#<tag>`)**：同一 IP 支持按标签注册多个身份（如 `10.0.0.8#root`、`10.0.0.8#app`），唯一标签主机可用裸 IP 自动解析，多标签冲突时明确提示可选 Key。
- **支持密码、SSH 私钥与 `ssh-agent` 认证**：注册和单次执行均支持 `password`、`key_path`、`use_agent`。
- **会话治理与输出清洗**：
  - 空闲会话 TTL 自动回收（`REMCTL_MCP_SESSION_IDLE_TTL`，默认 `1800` 秒，`0` 禁用）
  - 有界环形输出缓冲区（`REMCTL_MCP_MAX_OUTPUT_BYTES`，默认 `4 MiB`），单调游标 + `truncated` / `buffer_start_cursor` 标记
  - 默认自动剥离 ANSI/OSC/控制转义序列并安全折叠 `\r` 进度条覆盖行（保留 OSC 3008 退出码解析与源码行号），支持 `raw_output=true` 获取原始输出
  - 短上下文与低 TPS 模型友好：内联预算档位（`REMCTL_MCP_CONTEXT_PROFILE=compact|standard|full`，默认 `compact` 6KB/120行）、三锚点错误优先裁剪（支持 `ERROR`/`Traceback`/`Caused by`/`SQLSTATE`）、超阈输出 `0600` 原子落盘并支持 MCP `resources/read`（`remctl://outputs/<id>?start_line=&limit_lines=&tail=&grep=&context_lines=`）按需回查
  - 原生交互信号支持（`mode="signal"` 发送 `SIGINT`/`CTRL_C`/`EOF`/`CTRL_D` 等）与 `wait_ms` 快命令直出（遇交互提示自动早退）
- **SHA-256 完整性校验文件传输**：SFTP 并发分块 + 临时文件暂存 + 远端哈希/回读校验 + 原子发布；WinRM 同步 SHA-256 校验。
- **零 `cwd` 依赖、单进程低开销**：安装后直接运行 `remctl-mcp`，默认单进程 in-process stdio，默认状态目录 `~/.remctl_mcp`。

## 安装

需要 Python 3.10+。在仓库根目录执行：

```bash
pip install -e .
```

或使用一键脚本：

```bash
bash setup.sh        # Linux / macOS
.\setup.ps1          # Windows PowerShell
```

## MCP 客户端配置

安装后无需配置 `cwd` 或额外参数：

### Claude Code / Cursor / 通用 MCP 客户端 (`.mcp.json`)

```json
{
  "mcpServers": {
    "remctl": {
      "command": "remctl-mcp"
    }
  }
}
```

### OpenCode (`opencode.json`)

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "remctl": {
      "type": "local",
      "command": ["remctl-mcp"],
      "enabled": true
    }
  }
}
```

## 工具一览（12 个统一工具）

| 工具名 | 说明 |
|---|---|
| `remctl_host_upsert` | 注册或更新主机（SSH / WinRM），支持 `ip` 或 `ip#tag`、`rename_from`、`key_path`、`use_agent`，并可传入 `commands` 在注册/更新后复用单连接透传执行 |
| `remctl_host_delete` | 删除已注册主机并关闭其活跃会话 |
| `remctl_host_list` | 列出已注册主机（不含密码），支持按 `protocol` / `tag` 过滤 |
| `remctl_session_open` | 打开持久交互会话（SSH PTY 或 WinRM PowerShell Runspace） |
| `remctl_session_send` | 向持久会话发送命令、REPL 原始输入（`mode=raw`）或控制信号（`mode=signal`，如 `SIGINT`/`EOF`），支持可选 `wait_ms` 快命令直出 |
| `remctl_session_send_many` | 并发向多个持久会话发送输入 |
| `remctl_session_read` | 按游标增量读取清洗后的会话输出，支持按档位收敛默认 `limit` 及 `grep`/`context_lines`/`head`/`tail` 服务端过滤 |
| `remctl_session_info` | 查询会话/命令状态（传 `session_id`）或列出会话（传 `host` 或留空列出全部） |
| `remctl_session_close` | 关闭指定 `session_id` 或某主机的全部会话 |
| `remctl_exec` | 单次或批量（`commands` 复用单 SSH 连接）执行命令，支持 `grep`/`context_lines`/`head`/`tail`/`max_chars`/`timeout` |
| `remctl_file_upload` | SHA-256 校验文件上传（自动按协议走 AsyncSSH SFTP 或 WinRM） |
| `remctl_file_download` | SHA-256 校验文件下载（自动按协议走 AsyncSSH SFTP 或 WinRM） |

## 环境变量

所有 `REMCTL_MCP_*` 环境变量均向下兼容旧的 `SSH_SFTP_MCP_*` 前缀：

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `REMCTL_MCP_HOME` | `~/.remctl_mcp` | 主机注册表与日志目录 |
| `REMCTL_MCP_SESSION_IDLE_TTL` | `1800` | 空闲会话超时秒数（`0` 禁用自动回收） |
| `REMCTL_MCP_MAX_OUTPUT_BYTES` | `4194304` | 单会话输出环形缓冲区上限（字节） |
| `REMCTL_MCP_CONTEXT_PROFILE` | `compact` | 输出内联预算档位：`compact`(6KB/120行)、`standard`(12KB/200行)、`full`(不裁剪) |
| `REMCTL_MCP_INLINE_MAX_BYTES` | 按档位 | 显式覆盖单次内联最大字节数（`0` 不裁剪） |
| `REMCTL_MCP_ARTIFACT_TTL` | `86400` | 超阈落盘输出文件保留秒数 |
| `REMCTL_MCP_ARTIFACT_MAX_BYTES` | `209715200` | 超阈落盘目录磁盘配额上限（字节，超额按 LRU 淘汰） |
| `REMCTL_MCP_LOG_LEVEL` | `INFO` | 日志级别 |
| `REMCTL_MCP_DAEMON` | `0` | 设为 `1` 时启用可选本地 TCP 后台守护模式 |
| `REMCTL_MCP_SERVICE_HOST` | `127.0.0.1` | 后台守护监听地址（仅 daemon 模式） |
| `REMCTL_MCP_SERVICE_PORT` | `8765` | 后台守护监听端口（仅 daemon 模式） |

## WinRM 管理员权限与提权说明

WinRM 在 Windows 上常见三类权限受限场景，`remctl-mcp` 在不新增 MCP 工具的前提下通过可选参数与自动诊断覆盖：

1. **自定义受控提权/JEA 端点（`configuration_name`）**：在 `remctl_host_upsert` 或 `remctl_exec` 中传入 `configuration_name`（如 `ElevatedPS`），`RunspacePool` 会连接目标机预先注册的 PSSessionConfiguration 端点，适用于普通账号（`Remote Management Users`）或不想全局放开 UAC 的场景。目标机管理员一次性配置示例：
   ```powershell
   Register-PSSessionConfiguration -Name ElevatedPS -RunAsCredential (Get-Credential) -Force
   ```
2. **提权执行模式（`elevate=true`）**：在 `remctl_exec`、`remctl_session_send` 或 `remctl_host_upsert(commands=...)` 中传入 `elevate=true`（可选 `elevate_user` / `elevate_password`，支持 `SYSTEM`），通过临时 `RunLevel Highest` 计划任务执行并回收标准输出、错误输出和退出码，随后自动清理任务与临时文件，可解决 WinRM 网络登录（Network Logon）与二跳限制。
3. **自动权限诊断（`hint`）**：当 WinRM 连接或命令遭遇 `401` / `Access is denied`，或 `elevate=true` 因当前令牌权限不足失败时，会自动探测并提示具体原因（如工作组本地管理员被 UAC 远程令牌过滤，需在目标机管理员 PowerShell 执行 `Set-ItemProperty -Path HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System -Name LocalAccountTokenFilterPolicy -Value 1 -Type DWord`）。

## 运行测试

```bash
python3 -m unittest discover -s tests -t . -v
```
