# `ssh_sftp_mcp` 长文本与交互优化审查报告

**结论：建议分阶段采用。** 紧凑 JSON 可以先合入。批量执行应先修复命令可能被重发、执行目标可能错误继承的问题。自动裁剪应与可用的分页回查一起交付。会话快速等待应先修复命令状态竞态和跨命令串读，再对 SSH 开启。

审查基线为 `baseline-pre-opt`，提交 `fe363e559d737dfe75e0a668a2416e96dddab086`，与本次读取时的 `HEAD` 相同。工作区另有未提交改动，以下结论和 diff 均以标签内容为准。本次只读检查了源码并核对了补丁上下文，未修改文件、连接远端数据库或执行运维命令。性能收益尚无实测数据。

## 1. 总体评价与风险分级

| 级别 | 发现 | 影响与处理意见 |
|---|---|---|
| **P0** | daemon 客户端遇到 `OSError` 会重发整个请求。`host_upsert` 支持执行任意命令，却声明为幂等。 | 服务端已执行、客户端读取响应时断连，就可能再次执行迁移、重启或数据修复。扩大批量入口前先取消调用层自动重发，并修正工具标注。见补丁 A、B。 |
| **P0，取决于开放的批量参数** | `parse_commands` 把字符串项和未显式给 `mode` 的对象项都解释为 `host`。对象项合并参数后仍使用合并前计算的模式。 | 如果新增的 `exec(commands)` 允许顶层 `mode=docker/k8s`，容器维护命令可能直接在宿主机运行。执行前应完成全批目标解析和校验。见补丁 C。 |
| **P1** | Safe Opt 产生截断和落盘，回查却排在 Full Opt。`artifact_path` 属于服务进程所在机器。 | 远程 MCP 客户端收到路径以后可能无法打开。若中间恰好是 SQL 错误或堆栈根因，模型只能重跑命令。首次自动裁剪就应交付有界回查；产物保存失败时保留已知执行结果。 |
| **P1** | 输出预算设在结果层，驱动和批次先收齐全文。`ToolResult` 同时返回文本和结构化数据，daemon 客户端还有约 1 MiB 的读帧限制。 | 即便最终只显示 6 KiB，服务仍可能因大输出耗尽内存。`full` 下，命令成功也可能因响应读不完整而表现为失败。模型预算、采集上限和传输帧上限需要分别处理。 |
| **P1** | SSH 快命令存在 `done → running` 竞态。SSH 和 WinRM 的命令读取只限定 `start_seq`。WinRM 的 `send` 同步执行，`read` 每页重复整段 stderr。 | 快命令可能永久显示运行中，读取命令 A 可能得到命令 B 的输出，缩小页面还会放大 stderr 的重复成本。见补丁 D。 |
| **P1** | “单连接、逐条 60 秒”在两个驱动上的含义不同。SSH 当前默认无执行时限；WinRM 批次每项新开连接。 | 静默数据库维护任务可能被误判失败，随后又被重试。WinRM 复用 runspace 还会改变变量、当前目录及 `$LASTEXITCODE` 的继承行为。 |
| **P1** | 完整输出可能含环境变量、SQL 结果、令牌和交互回显。`0600` 只限制操作系统文件访问。 | 共享 daemon 如果允许不同调用者按 ID 回查，仍需约束读取范围。磁盘满、清理竞争和超过配额的单份输出也会影响证据可用性。 |
| **P2** | CR 覆盖、空行和重复行折叠、错误词加权都会改变模型看到的证据；按字节设档也不能直接推导 token 数量。 | 保留原始流坐标、为省略区间加标记，并用目标模型和实际客户端测量输入 token、工具往返数及总耗时。 |

## 2. 分场景退化与边界条件

| 场景 | 容易误判的具体情况 | 应保留的证据与行为 |
|---|---|---|
| **数据库运维** | `psql` 脚本中段出现 `ERROR`、`DETAIL`、`HINT` 或 `CONTEXT`，末尾仍打印正常结果；整体退出码也可能为零。静默建索引或恢复可能超过 60 秒。 | 零退出码时也为中段诊断预留窗口；保持 `exit_code` 原值。超时标明远端最终状态是否已知，禁止响应丢失后自动重放。重复结果行和空行保留，尤其是对账、查询计划和 `COPY` 数据。 |
| **软件运维** | 包管理器通过 `\r` 刷进度，真正错误出现在最后的清理步骤之前。`docker` 或 `kubectl` 批次可能丢失顶层执行模式。 | 只在显示层折叠可识别的进度记录。执行前确定每项的主机、容器或 Pod，保留 `index`。SSH 复用连接时每条 `exec` 仍是独立进程，上一项的 `cd`、`export` 或事务不会自动延续。 |
| **环境配置** | 多行证书、YAML、带空值的环境变量和重复配置项可能依赖原始行序。配置差异和密钥可能同时出现在同一输出。 | 以 `ServerStore.root` 派生 `outputs/`，遵循 `REMCTL_MCP_HOME`。支持显式不保留敏感输出，并说明这种情况下的可回查范围。daemon 已启动时，应明确 profile 由哪个进程读取。 |
| **日志分析** | 零命中的 `grep` 与“没有日志”含义不同；一次错误风暴可能覆盖后续根因；单条 JSON 日志可能数百 KiB 而没有换行。 | 返回原始行数、匹配行数、扫描范围、两个流各自的行号。对单行再设字节上限，允许回查行内剩余内容。上下文窗口去重后按原序输出。 |
| **代码 Debug** | Python traceback 的异常类型在末尾，Java 的 `Caused by` 位于中后段，编译器还可能把诊断写到 stdout。按页 `strip` 可把相邻源码行粘在一起。 | 两个流均扫描；保留异常链、文件名、源码行和指示列。分页游标指向原始数据；`raw_output=true` 保留控制符。不要对每页独立去首尾换行。 |
| **交叉场景** | 一个批次依次执行主机巡检、容器内数据库检查和长日志读取。首项失败、末项成功且输出极大；中间还有未执行项。 | 每项先保留身份、状态和回查指针，再分配正文预算；首项失败不能被末尾权重挤掉。`stop_on_error` 后区分未执行与已成功。已完成 upsert、命令执行失败、产物保存失败也应分别呈现。 |

## 3. 改进建议与 unified diff

以下是针对基线的独立建议片段。A–D 修正现有路径，E 给出输出裁剪的可复用部分，F 收紧资源 URI 的输入边界。E、F 仍需接入下文指明的调用点。

### A. 先阻止不确定结果触发重放

`ToolClient.call()` 在发送前已经执行 `proc.ready()`。第二次调用 `ServiceWire.ask()` 时，客户端无法判断第一次请求是否已被远端执行。移除这一层重试，保留建连前的服务就绪检查。对调用者应报告“响应丢失，执行结果未知”，由其依据业务状态决定下一步。[service_client.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/service_client.py:120)

```diff
--- a/remctl_mcp/service_client.py
+++ b/remctl_mcp/service_client.py
@@ -138,7 +138,3 @@
 
     def send(self, req: dict) -> dict:
-        try:
-            return ServiceWire.ask(self.cfg, req)
-        except OSError:
-            self.proc.ready()
-            return ServiceWire.ask(self.cfg, req)
+        return ServiceWire.ask(self.cfg, req)
```

### B. 紧凑编码可以独立发布，空字段按契约处理

`ToolResult.make()` 是工具结果的公共出口。取消缩进可以保持 `content` 和 `structuredContent` 的数据语义。对空字段则应按结果类型处理：命令异常的 `exit_code:null` 表示未得到退出码，`ok:false`、`exit_code:0`、`truncated:false`、`total_lines:0` 都有意义。基线单条执行主要返回 `ip`、`name` 和 `output`，不要在瘦身时统一改名、删掉主机标签身份，或对所有工具递归删除假值。[tools.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/tools.py:281) · [session.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/session.py:520)

```diff
--- a/remctl_mcp/tools.py
+++ b/remctl_mcp/tools.py
@@ -149,5 +149,5 @@
                     Field.raw_output: flag(False),
                 }, [Field.ip, Field.username]),
-                hints(destructive=False, idempotent=True, open_world=True),
+                hints(destructive=True, open_world=True),
             ),
             cls.item(
@@ -282,5 +282,5 @@
     @staticmethod
     def make(data: dict | list, is_error: bool) -> dict:
-        text = json.dumps(data, ensure_ascii=False, indent=2)
+        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
         return {
             JsonKey.content: [{JsonKey.type: RpcValue.text, JsonKey.text: text}],
```

**预算要在两个位置核算。** 先按客户端实际送进模型的内容计算 12/24 KiB 总预算，再检查完整序列化响应能否通过 daemon。文本和结构化数据同时存在会扩大线上帧，具体是否把两份都送进模型取决于客户端。命令原文、长 `reason`、JSON 转义、32 项元数据和省略标记也占预算。若仅身份与状态就超额，应返回可分页的批次索引。`full` 仍要处理传输上限，当前 `ServiceWire.read` 可能把半帧交给 JSON 解码。[service_client.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/service_client.py:99) · [tools.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/tools.py:281)

### C. 批量解析先继承目标，再允许单项覆盖

补丁修正字符串项和对象项的 `mode` 继承。在新增 `exec(commands)` 时还应同步改工具 schema、RPC 参数校验和 `ToolApi.route`。当前 schema 必填 `command`，路由也会直接取 `args[Field.command]`。`ParamValidator` 只检查顶层简单类型，不能仅靠声明 `oneOf` 保证 `command` 与 `commands` 恰好提供一个。注册主机和内联凭证两条路径都应先得到 `ServerInfo`，再分派单条或批量；单条保留现有响应形状。[tools.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/tools.py:217) · [rpc.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/rpc.py:27) · [tool_service.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/tool_service.py:144)

```diff
--- a/remctl_mcp/session.py
+++ b/remctl_mcp/session.py
@@ -504,5 +504,6 @@
                 if not item.strip():
                     raise ValueError(Msg.bad_commands)
-                parsed.append((item, ExecMode.host, dict(base)))
+                mode = ExecMode(str(base.get(Field.mode, ExecMode.host.value)))
+                parsed.append((item, mode, dict(base)))
                 continue
             if isinstance(item, dict):
@@ -510,7 +511,7 @@
                 if not isinstance(cmd, str) or not cmd.strip():
                     raise ValueError(Msg.bad_commands)
-                mode = ExecMode(str(item.get(Field.mode, ExecMode.host.value)))
                 merged = dict(base)
                 merged.update(item)
+                mode = ExecMode(str(merged.get(Field.mode, ExecMode.host.value)))
                 parsed.append((cmd, mode, merged))
                 continue
```

**执行前校验全批。** 包括非空批次、最大 32 项、目标必需字段、协议支持的模式、每项 timeout 及过滤参数。特别是 WinRM 当前执行路径按 `shell` 分派，传入 `docker/k8s` 模式没有对应实现。`upsert(commands)` 已在登记前调用 `parse_commands`，应保留该顺序，并使校验覆盖真正执行时需要的参数。筛选只作用于采集结果；把用户的 `grep/head/tail` 拼成远程 shell 管道会改变退出码、引号和 PowerShell 行为。[tool_service.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/tool_service.py:86) · [session.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/session.py:494) · [winrm.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/winrm.py:211)

**60 秒是兼容性变更。** 基线 SSH 使用 `Limits.transfer_timeout=None`。驱动把同一 timeout 同时交给远端执行协程和本地 `future.result()`；后者超时不会自动取消前者。建议明确计时起点、停止本地等待后的通道清理和批次停止条件。远端终止未经确认时，返回未知退出码并停止后续依赖项。WinRM 的 WSMan operation/read timeout 也不能直接充当整条命令的 deadline。若要复用连接，应单独验证 PowerShell 状态隔离和上一条 `$LASTEXITCODE` 对下一条 cmdlet 的影响。[drivers/ssh.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/drivers/ssh.py:124) · [drivers/base.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/drivers/base.py:51) · [drivers/winrm.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/drivers/winrm.py:69)

### D. 在引入 `wait_ms` 前修复状态倒退和跨命令读取

SSH 在锁外写入后才把命令设为 `running`。快速命令可在这段时间由 watcher 标记为 `done`。下列第一处修改避免覆盖终态。后两处把可读长度限制在命令的结束坐标内，并考虑环形缓冲已经淘汰开头的情况。[session.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/session.py:248) · [winrm.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/winrm.py:172)

```diff
--- a/remctl_mcp/session.py
+++ b/remctl_mcp/session.py
@@ -279,5 +279,6 @@
         else:
             with self.lock:
-                cmd.status = CommandStatus.running
+                if cmd.status == CommandStatus.queued:
+                    cmd.status = CommandStatus.running
         return cmd.data() | {Field.session_id: self.id}
 
@@ -345,4 +346,7 @@
                 cmd = self.commands[command_id]
                 start_seq = cmd.start_seq
+                if cmd.end_seq is not None:
+                    first = max(cursor, start_seq, self.buf.start_cursor)
+                    limit = min(limit, max(0, cmd.end_seq - first))
             text, next_cursor, truncated, buf_start = self.buf.read(cursor, limit, start_seq)
             self.last_seen_at = time.time()
--- a/remctl_mcp/winrm.py
+++ b/remctl_mcp/winrm.py
@@ -178,4 +178,7 @@
             cmd = self.commands[command_id]
             start_seq = cmd.start_seq
+            if cmd.end_seq is not None:
+                first = max(cursor, start_seq, self.buf.start_cursor)
+                limit = min(limit, max(0, cmd.end_seq - first))
         text, nxt, truncated, buf_start = self.buf.read(cursor, limit, start_seq)
         err = self.errors.get(command_id or "", "")
```

这段补丁修的是**正文归属**。Full Opt 的会话接口还需明确四个行为。

1. **`done` 与“还有输出可读”分别表达。** 命令可能已经完成，而 6 KiB 页面只读了前半段。`next_cursor` 应是原始流已消费的位置，过滤后零命中也应前进；仍有可取数据时返回 `has_more`。缓冲已淘汰、主动筛选和展示预算截断应能区分。基线 cursor 按 Python 字符计数，`max_bytes` 按 UTF-8 字节计数，不能把现有 cursor 改作字节偏移。[governance.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/governance.py:68)
2. **`wait_ms` 以单调时钟和条件通知实现。** 从本条命令的起点观察新输出，支持跨 chunk、带 ANSI、无换行的交互提示；只在当前未结束行尾匹配。日志里历史的 `Password:` 和程序打印的 `[y/N]` 不能改变命令终态。SSH 现有提示符正则接受以 `#`、`>`、`$`、`%` 结尾的行，快返回尤其容易把业务输出误判成 shell 已就绪。`raw` 和 `signal` 的“已发送”也不能充当原命令完成。[session.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/session.py:216)
3. **WinRM 保留独立语义。** 当前 `send()` 直接调用阻塞的 `run_ps/run_cmd`，之后返回完整 stdout/stderr；`read()` 和命令状态还能再次带回整段 stderr。只降低 `read.limit` 对该路径无效。应先让 stderr 有独立分页或受限产物，再宣称 WinRM 支持短等待。SSH 的 `send_many` 与普通 `send` 共用输入 schema，给普通发送开放等待时也要决定批量是否继承，以免一次请求同时等待多会话。[winrm.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/winrm.py:129) · [tools.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/tools.py:110)
4. **设置短等待上限，保留显式 `limit`。** stdio 主循环同步处理请求，长等待会挡住同一连接后续的 `read`、`signal`、`close`。按 profile 调整读取默认值时，schema 目前还公布固定的 `Default.read`；客户端若自动填上该值，服务端的新默认就不会生效。另应避免 idle reaper 关闭正在运行但长期无输出的命令，并在真正关闭前复核状态。[rpc.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/rpc.py:145) · [tools.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/tools.py:186) · [session.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/session.py:448)

### E. 保留原始证据，按原行号选择显示窗口

**CR 折叠应放在显示层。** 对已组装完整的文本，先归一化 CRLF，再处理明确的进度更新。孤立行尾 `\r` 要保留前文。`abcdef\rXY` 在终端覆盖语义下还可能显示 `XYcdef`，简单取最后一个片段会丢失信息。SSH 会话按页调用清洗，CRLF、ANSI 或 OSC 序列均可跨页，因此不能把“对完整字符串成立”的算法直接套在每页。SSH 自己的 `clean/strip_echo/strip_prompt` 也会删换行、拆行；只改 `OutputSanitizer` 达不到“不破坏行号”的目标。[governance.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/governance.py:32) · [session.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/session.py:361)

下列建议片段返回**原始行的半开区间**，便于生成如 `stderr 第 21–83 行已省略` 的标记。即使退出码为零，也保留中段疑似错误窗口。关键词只改变展示优先级，不能覆盖命令状态。此函数供已受采集上限约束的输入使用；大日志应在流式采集时维护对应行号和有限窗口。

```diff
--- a/remctl_mcp/governance.py
+++ b/remctl_mcp/governance.py
@@ -44,6 +44,41 @@
         text = cls.esc.sub(Text.empty, text)
         text = cls.ctrl.sub(Text.empty, text)
         return text
+
+
+class OutputWindows:
+    error = re.compile(
+        r"\b(?:error|fatal|panic|failed|traceback|caused by|sqlstate)\b",
+        re.IGNORECASE,
+    )
+
+    @classmethod
+    def ranges(cls, lines: list[str], failed: bool, width: int) -> list[tuple[int, int]]:
+        if not lines or width <= 0:
+            return []
+        end = len(lines)
+        spans = [(max(0, end - width), end)]
+        first = last = None
+        for index, line in enumerate(lines):
+            if cls.error.search(line):
+                if first is None:
+                    first = index
+                last = index
+        if first is None:
+            spans.append((0, min(width, end)))
+        else:
+            for hit in (first, last):
+                start = max(0, hit - width // 2)
+                spans.append((start, min(end, start + width)))
+            if not failed:
+                spans.append((0, min(width, end)))
+        merged = []
+        for start, stop in sorted(spans):
+            if merged and start <= merged[-1][1]:
+                merged[-1] = (merged[-1][0], max(stop, merged[-1][1]))
+            else:
+                merged.append((start, stop))
+        return merged
 
 
 class SignalResolver:
```

**接入顺序决定能否回查。** SSH 和 WinRM 当前都在结果返回前清洗输出，SSH 驱动还会以 `errors="replace"` 解码。若在 `ToolResult` 才保存产物，能保存的只是已处理文本。应在驱动交付 stdout/stderr 后、清洗和用户过滤前保存或分流，明确产物是“完整解码文本”还是“原始字节”。按流独立计行，最后一行没有换行也要计数。对 SSH 的无界输出，应边读两条流边落盘和计数；仅在 `conn.run()` 返回后写文件无法限制峰值内存。[drivers/ssh.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/drivers/ssh.py:129) · [session.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/session.py:600) · [winrm.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/winrm.py:226)

**筛选和总预算需要同一份契约。** 建议定义为原流编号 → 字面量 `grep` → 合并 `context_lines` → `head/tail` → 字符或字节上限，并明确同时给 `head`、`tail` 时取首尾并集。批次先给每项留退出状态和证据指针，余量按真实失败、疑似错误、末尾顺序分配。按最终 UTF-8 序列化大小复核，单条超长行允许行内截断。异常项常缺 `exit_code`，必须同时看 `ok/status/reason`。`full` 应关闭自动摘要，同时仍尊重调用者显式筛选。

### F. 让产物可安全分页，并能在服务重启后清理

基线宣告了 resources capability，`resources/list` 返回空数组，`resources/read` 没有路由。建议资源 URI 只接收固定格式的随机 ID。以下入口在基线上可单独应用；若同时采用补丁 E，可将两个类相邻放置。URI 校验之后仍需按调用者范围解析产物。[rpc.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/rpc.py:88)

```diff
--- a/remctl_mcp/governance.py
+++ b/remctl_mcp/governance.py
@@ -44,6 +44,17 @@
         text = cls.esc.sub(Text.empty, text)
         text = cls.ctrl.sub(Text.empty, text)
         return text
+
+
+class OutputResource:
+    uri = re.compile(r"remctl://outputs/([0-9a-f]{32})")
+
+    @classmethod
+    def output_id(cls, uri: str) -> str:
+        match = cls.uri.fullmatch(uri)
+        if match is None:
+            raise ValueError("invalid output resource URI")
+        return match.group(1)
 
 
 class SignalResolver:
```

| 实施位置 | 需要落实的行为 |
|---|---|
| `SessionManager`、`ServerStore.root` | 由稳定层持有产物存储和生命周期状态。`ServiceHost.api()` 每次可构造新的 `ToolApi`，若把索引或锁放在 `ToolApi` 实例里，下一调用便无法复用。目录用 `0700`，文件创建时即用 `0600`；使用独占创建、临时文件与原子发布。 |
| `rpc.py`、`tools.py`、`service_daemon.py` | `resources/read` 通过拥有产物的服务读取，在 local 和 daemon 两种模式返回一致结果。资源默认返回有上限的内容；需要 `cursor/grep/context_lines` 的模型客户端可使用参数明确的分页工具。响应给出 URI、原流范围和下一游标。共享服务避免全局枚举其他调用者的产物。 |
| `session.py` 的 `remctl-idle-reaper` | 将产物清理与会话 TTL 独立调度。当前 `reap_idle()` 在会话 TTL ≤ 0 时直接返回，后台循环还吞掉全部异常。按创建时间做 24 h TTL，按独立记录的最近访问时间做 200 MiB 淘汰；不要用同一时间戳同时表达两者。重启后应能发现旧文件。 |
| 写入与读取路径 | 在写入时约束单产物和并发总量；每 30 秒清理一次不能防止瞬时写满磁盘。读者与清理竞争时，要么完成已打开的读取，要么明确返回产物已过期。`ENOSPC`、权限失败及产物超过配额时，保留命令真实的 `ok/exit_code`，单列产物状态；只有发布成功才返回可用 ID。 |

相关基线入口见 [store.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/store.py:11)、[service_host.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/service_host.py:107)、[service_daemon.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/service_daemon.py:67) 和 [session.py](/mnt/mcps/ssh_sftp_mcp/remctl_mcp/session.py:429)。

## 4. 最小验收范围

| 用例 | 可以直接判定通过的结果 |
|---|---|
| 数据库操作完成后模拟 daemon 回包断连 | 计数只增加一次；客户端报告执行结果未知；无自动重放。 |
| 32 项混合批次，首项失败、末项输出巨大，中间含容器目标 | 目标和顺序准确；失败原因可见；未执行项明确；最终模型可见结果符合 profile 总预算。 |
| 零退出码、中段 SQL 错误、中文长行、CRLF 跨块及孤立 `\r` | 摘要保留中段诊断；原流行号可定位；单行无法突破字节预算；产物分页可取回省略内容。 |
| SSH 快命令、跨块密码提示、紧接着发送命令 B | A 的状态不会倒退；提示早退时 `done:false`；A 的分页不会返回 B 的正文；快命令大输出可继续读取。 |
| WinRM 大 stderr、产物磁盘满、会话 TTL 关闭、daemon 重启 | 各页不重复整段 stderr；保存失败仍保留执行状态；关闭会话回收不妨碍产物过期；重启后旧文件仍受配额约束。 |
| 8K 与 32K 目标模型回放相同排障记录 | 分别记录模型实际输入 token、工具调用次数、首个可用诊断时间和完成耗时，同时核对根因判断。仅响应字节下降不足以证明高 TTFT 场景获益。 |

建议的交付顺序为 **A/B → C/D → 有分页回查的裁剪 → SSH 快速等待 → WinRM 等价能力**。其中最值得调整的是原方案的第 7 项：**有界回查应随第一次自动截断上线**。这能让模型在一次读取内补齐关键证据，也避免为了看被省略的一行而重跑有副作用的命令。