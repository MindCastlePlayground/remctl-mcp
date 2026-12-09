from enum import Enum
import os


class Meta:
    name = "remctl"
    version = "0.3.0"
    protocol = "2025-06-18"


class Store:
    dir = ".remctl_mcp"
    servers = "servers.json"
    log = "remctl_mcp.log"


class ServiceKey:
    prefix = "_mcp_service_"
    dash = "-"
    underline = "_"


class ServiceFile:
    tool = "tool_service.py"
    transfer = "transfer.py"


class ServiceName:
    tool = "tool"
    transfer = "transfer"


class ServiceEntry:
    tool = "ToolApi"
    transfer = "AsyncTransfer"


class ServiceError:
    module_spec = "cannot create service module spec"
    loader = "service module has no loader"


class Env:
    home = "REMCTL_MCP_HOME"
    service_host = "REMCTL_MCP_SERVICE_HOST"
    service_port = "REMCTL_MCP_SERVICE_PORT"
    service_start = "REMCTL_MCP_SERVICE_START"
    python = "REMCTL_MCP_PYTHON"
    log_level = "REMCTL_MCP_LOG_LEVEL"
    idle_ttl = "REMCTL_MCP_SESSION_IDLE_TTL"
    max_output = "REMCTL_MCP_MAX_OUTPUT_BYTES"
    context_profile = "REMCTL_MCP_CONTEXT_PROFILE"
    inline_max_bytes = "REMCTL_MCP_INLINE_MAX_BYTES"
    artifact_ttl = "REMCTL_MCP_ARTIFACT_TTL"
    artifact_max_bytes = "REMCTL_MCP_ARTIFACT_MAX_BYTES"
    daemon = "REMCTL_MCP_DAEMON"
    pythonpath = "PYTHONPATH"

    legacy_home = "SSH_SFTP_MCP_HOME"
    legacy_service_host = "SSH_SFTP_MCP_SERVICE_HOST"
    legacy_service_port = "SSH_SFTP_MCP_SERVICE_PORT"
    legacy_service_start = "SSH_SFTP_MCP_SERVICE_START"
    legacy_python = "SSH_SFTP_MCP_PYTHON"
    legacy_log_level = "SSH_SFTP_MCP_LOG_LEVEL"

    @staticmethod
    def get(key: str, legacy: str | None = None, default: str | None = None) -> str | None:
        val = os.environ.get(key)
        if val is not None:
            return val
        if legacy is not None:
            val = os.environ.get(legacy)
            if val is not None:
                return val
        return default


class Arg:
    service = "--service"


class ModuleName:
    package = "remctl_mcp"


class ServiceDefault:
    host = "127.0.0.1"
    port = 8765
    wait = 5.0
    connect_timeout = 1.0
    retry_sleep = 0.05
    backlog = 16
    recv = 1048576
    max_frame = 33554432


class ServiceCmd:
    ping = "ping"
    call = "call"
    resources_list = "resources_list"
    resources_read = "resources_read"


class EnvValue:
    false = "0"
    no = "false"
    off = "off"


class Default:
    port = 22
    namespace = "default"
    shell = "sh"
    read = 65536


class Protocol(Enum):
    ssh = "ssh"
    winrm = "winrm"


class Auth:
    ntlm = "ntlm"
    basic = "basic"
    credssp = "credssp"
    negotiate = "negotiate"
    values = (ntlm, basic, credssp, negotiate)


class WinrmDefault:
    port = 5985
    https = 5986
    shell = "powershell"
    auth = Auth.ntlm
    envelope = 512000
    operation_timeout = 120
    read_timeout = 180
    connect_timeout = 30
    elevate_timeout = 120
    system_accounts = ("system", "nt authority\\system", "localsystem")


class WinrmPriv:
    diag_begin = "===REMCTL_WINRM_DIAG_BEGIN==="
    diag_end = "===REMCTL_WINRM_DIAG_END==="
    out_begin = "===REMCTL_WINRM_OUT_BEGIN==="
    out_end = "===REMCTL_WINRM_OUT_END==="
    err_begin = "===REMCTL_WINRM_ERR_BEGIN==="
    err_end = "===REMCTL_WINRM_ERR_END==="
    code_prefix = "===REMCTL_WINRM_CODE==="
    access_denied_pattern = (
        r"(?i)(access is denied|unauthorized|0x80070005|401|拒绝访问|"
        r"requires elevation|requested operation requires elevation|"
        r"unauthorizedaccessexception|privilegenotheldexception|"
        r"must be run as an administrator|需要提升)"
    )
    key_user = "user"
    key_is_admin = "is_admin"
    key_in_admin_group = "in_admin_group"
    key_integrity = "integrity"
    key_uac_policy = "uac_remote_policy"
    hint_uac_filtered = (
        "WinRM 令牌被 Windows UAC 远程限制过滤（LocalAccountTokenFilterPolicy != 1），"
        "本地管理员权限已被剥离为 Medium 完整性。"
        "请在目标机管理员 PowerShell 执行："
        "Set-ItemProperty -Path HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Policies\\System "
        "-Name LocalAccountTokenFilterPolicy -Value 1 -Type DWord；"
        "或改用内置 Administrator，或在目标机注册 RunAs 端点后通过 configuration_name 连接。"
    )
    hint_non_admin = (
        "当前 WinRM 账号不属于 Administrators 组，无法直接提权。"
        "请在目标机管理员 PowerShell 注册受控提权端点："
        "Register-PSSessionConfiguration -Name ElevatedPS -RunAsCredential (Get-Credential) -Force，"
        "并在 remctl 中配置 configuration_name='ElevatedPS' 连接（或改用管理员凭据）。"
    )
    hint_connect_denied = (
        "WinRM 认证或端点权限被拒绝。常见原因："
        "1) 工作组本地管理员受 UAC 远程限制（需在目标机设 LocalAccountTokenFilterPolicy=1）；"
        "2) 账号不在 Administrators 或 Remote Management Users 组；"
        "3) 目标机需指定自定义 configuration_name（RunAs/JEA 端点）或切换 auth（ntlm/credssp/negotiate/basic）。"
    )
    hint_exec_denied = (
        "WinRM 命令因权限不足失败。如账号已有管理权限但受网络登录/二跳限制，可重试并传 elevate=true；"
        "如令牌被 UAC 过滤或为普通用户，请在目标机设置 LocalAccountTokenFilterPolicy=1 或配置 RunAs 端点（configuration_name）。"
    )
    hint_elevate_failed = (
        "WinRM 提权任务执行失败。请检查目标机 Task Scheduler 服务、账号权限或改用 configuration_name / auth='credssp'。"
    )


class WinrmShell:
    powershell = "powershell"
    cmd = "cmd"
    values = (powershell, cmd)


class JsonKey:
    jsonrpc = "jsonrpc"
    id = "id"
    method = "method"
    params = "params"
    result = "result"
    error = "error"
    code = "code"
    message = "message"
    protocol_version = "protocolVersion"
    capabilities = "capabilities"
    server_info = "serverInfo"
    name = "name"
    version = "version"
    tools = "tools"
    list_changed = "listChanged"
    arguments = "arguments"
    content = "content"
    type = "type"
    text = "text"
    is_error = "isError"
    structured = "structuredContent"
    input_schema = "inputSchema"
    description = "description"
    properties = "properties"
    required = "required"
    additional = "additionalProperties"
    items = "items"
    one_of = "oneOf"
    default = "default"
    enum = "enum"
    annotations = "annotations"
    read_only = "readOnlyHint"
    destructive = "destructiveHint"
    idempotent = "idempotentHint"
    open_world = "openWorldHint"
    resources = "resources"
    prompts = "prompts"
    uri = "uri"
    contents = "contents"
    mime_type = "mimeType"


class RpcMethod:
    initialize = "initialize"
    initialized = "notifications/initialized"
    cancelled = "notifications/cancelled"
    ping = "ping"
    tools_list = "tools/list"
    tools_call = "tools/call"
    resources_list = "resources/list"
    resources_read = "resources/read"
    prompts_list = "prompts/list"


class RpcValue:
    version = "2.0"
    object = "object"
    string = "string"
    integer = "integer"
    boolean = "boolean"
    text = "text"
    array = "array"


class HostSep:
    tag = "#"


class Text:
    bom = "\ufeff"
    encoding = "utf-8"
    empty = ""


class Log:
    name = "remctl_mcp"
    fmt = "%(asctime)s %(levelname)s [%(name)s] %(message)s"
    date = "%Y-%m-%d %H:%M:%S"
    level = Env.log_level
    legacy_level = Env.legacy_log_level
    default = "INFO"
    ready = "logging ready"


class RpcError:
    parse = -32700
    invalid_request = -32600
    method_not_found = -32601
    invalid_params = -32602
    internal = -32603


class Field:
    ip = "ip"
    port = "port"
    username = "username"
    password = "password"
    session_id = "session_id"
    command_id = "command_id"
    command = "command"
    input = "input"
    cursor = "cursor"
    limit = "limit"
    local_path = "local_path"
    remote_path = "remote_path"
    mode = "mode"
    container = "container"
    namespace = "namespace"
    pod = "pod"
    shell = "shell"
    registered = "registered"
    sessions = "sessions"
    servers = "servers"
    status = "status"
    reason = "reason"
    exit_code = "exit_code"
    output = "output"
    stderr = "stderr"
    next_cursor = "next_cursor"
    done = "done"
    started_at = "started_at"
    ended_at = "ended_at"
    last_seen_at = "last_seen_at"
    origin = "origin"
    bytes = "bytes"
    path = "path"
    old_ip = "old_ip"
    host = "host"
    fallback = "fallback"
    method = "method"
    service = "service"
    version = "version"
    loaded_version = "loaded_version"
    mtime = "mtime"
    mtime_ns = "mtime_ns"
    size = "size"
    items = "items"
    index = "index"
    ok = "ok"
    protocol = "protocol"
    ssl = "ssl"
    auth = "auth"
    verified = "verified"
    key_path = "key_path"
    use_agent = "use_agent"
    name = "name"
    tag = "tag"
    raw_output = "raw_output"
    truncated = "truncated"
    buffer_start_cursor = "buffer_start_cursor"
    signal = "signal"
    rename_from = "rename_from"
    commands = "commands"
    results = "results"
    stop_on_error = "stop_on_error"
    grep = "grep"
    context_lines = "context_lines"
    head = "head"
    tail = "tail"
    max_chars = "max_chars"
    timeout = "timeout"
    total_bytes = "total_bytes"
    total_lines = "total_lines"
    output_id = "output_id"
    artifact_path = "artifact_path"
    artifact_uri = "artifact_uri"
    filtered = "filtered"
    wait_ms = "wait_ms"
    start_line = "start_line"
    limit_lines = "limit_lines"
    has_more = "has_more"
    configuration_name = "configuration_name"
    elevate = "elevate"
    elevate_user = "elevate_user"
    elevate_password = "elevate_password"
    hint = "hint"


class LiveEnv:
    enabled = "SSH_SFTP_MCP_E2E_REAL"
    config = "SSH_SFTP_MCP_E2E_CONFIG"


class LiveConfigKey:
    host = "host"
    user = "user"
    port = "port"
    credential_xml = "credentialXml"


class LiveRole:
    public = "public"
    private = "private"


class LiveName:
    pg_container = "ssh_sftp_mcp_pg"
    pg_image = "docker.m.daocloud.io/library/postgres:16-alpine"
    pg_user = "codex"
    pg_password = "CodexPass_2026"
    pg_db = "codex_e2e"
    pg_port = 15432


class LiveMarker:
    private_basic = "private-basic-ok"
    public_basic = "public-basic-ok"
    escape = "ESC: space semi; dollar:$ backslash:\\ quote:\" single:' pipe:| amp:&"
    weak = "weak-done"
    prompt_password = "Password:"
    prompt_choice = "Continue? [y/n]"
    interactive_pw = "PW:codex-secret"
    interactive_choice = "YN:y"
    container = "container-ok"
    database = "db-ok"
    container_database = "container-db-ok"


class Tool:
    host_upsert = "remctl_host_upsert"
    host_delete = "remctl_host_delete"
    host_list = "remctl_host_list"
    session_open = "remctl_session_open"
    session_send = "remctl_session_send"
    session_send_many = "remctl_session_send_many"
    session_read = "remctl_session_read"
    session_info = "remctl_session_info"
    session_close = "remctl_session_close"
    exec = "remctl_exec"
    file_upload = "remctl_file_upload"
    file_download = "remctl_file_download"
    version = "service_version"
    service_start = "service_start"


class ToolDesc:
    host_upsert = "Register or update a remote host (SSH or WinRM). Key is <ip> or <ip>#<tag>; pass rename_from to rename, or commands (each runs in an isolated exec subshell, not sharing cd/env) to execute right after upsert."
    host_delete = "Delete a registered host (ip or ip#tag) and close its active sessions."
    host_list = "List registered hosts without passwords; optionally filter by protocol or tag."
    session_open = "Open a persistent interactive session (SSH PTY or WinRM runspace) for a registered host. Include session_id in replies."
    session_send = "Send command, raw REPL input, or control signal (mode=signal, e.g. SIGINT/CTRL_C/EOF) to a persistent session. Optional wait_ms returns output inline for fast host commands."
    session_send_many = "Send inputs to multiple persistent sessions concurrently."
    session_read = "Read sanitized buffered output from a persistent session by cursor, with optional tail/grep filtering (set raw_output=true for raw ANSI)."
    session_info = "Get status of a session (and optional command_id), or list sessions for a host (or all hosts)."
    session_close = "Close one session by session_id, or all sessions for a host."
    exec = "Run one-shot command or batch commands (each in an isolated exec subshell, reusing one SSH connection) on a registered host or inline credentials, with optional grep/head/tail/max_chars/timeout."
    file_upload = "Upload a file with SHA-256 verification (AsyncSSH SFTP or WinRM by host protocol)."
    file_download = "Download a file with SHA-256 verification (AsyncSSH SFTP or WinRM by host protocol)."


class Msg:
    ok = "ok"
    missing = "missing required argument"
    duplicate_ip = "ip already registered"
    unknown_ip = "ip is not registered"
    ambiguous_ip = "multiple tagged hosts match ip; specify <ip>#<tag>"
    unknown_session = "session not found"
    unknown_command = "command not found"
    disconnected = "ssh session is disconnected"
    session_mismatch = "session does not belong to requested server"
    no_credential = "no registered credentials or live session for ip"
    tool_not_found = "tool not found"
    invalid_json = "invalid json"
    invalid_request = "invalid request"
    invalid_params = "invalid params"
    bad_store = "registered server json is invalid; keeping last known registry"
    deleted = "deleted"
    updated = "updated"
    remote_failed = "remote command failed"
    local_missing = "local source file not found"
    stdio_eof = "stdio input closed"
    stdio_closed = "stdio output closed"
    server_failed = "mcp server stopped unexpectedly"
    service_down = "service process is unavailable"
    service_bad_cmd = "unknown service command"
    bad_batch = "invalid batch items"
    batch_too_large = "batch item limit exceeded"
    raw_sent = "raw input sent; completion is not tracked"
    command_running = "another command is still running in this session"
    bad_protocol = "protocol must be ssh or winrm"
    bad_auth = "auth must be ntlm, basic, credssp, or negotiate"
    bad_shell = "shell must be powershell or cmd"
    winrm_failed = "winrm command failed"
    idle_expired = "session expired due to idle timeout"
    bad_signal = "unsupported control signal"
    signal_sent = "control signal sent"
    bad_commands = "invalid commands list"


class Osc:
    noise = r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    end = r"\x1b\]3008;end=[^;\x07\x1b]*;exit=(success|failure)(?:;status=(\d+))?"
    success = "success"


class TransferMethod:
    sftp = "sftp"
    shell = "shell"


class ShellCmd:
    mkdir = "mkdir -p"
    cat = "cat"
    q = "sh -lc"
    and_op = " && "


class Origin(Enum):
    registered = "registered"
    temporary = "temporary"


class SessionStatus(Enum):
    connecting = "connecting"
    connected = "connected"
    disconnected = "disconnected"
    closed = "closed"
    failed = "failed"


class CommandStatus(Enum):
    queued = "queued"
    running = "running"
    done = "done"
    unknown = "unknown"
    failed = "failed"


class ExecMode(Enum):
    host = "host"
    docker = "docker"
    k8s = "k8s"
    raw = "raw"
    signal = "signal"


class Prompt:
    pattern = r"(?m)(?:^|\n)[^\n]{0,2000}[#>$%]\s*$"
    line = r"[^\n]{0,2000}[#>$%]\s*$"


class Shell:
    enter = "\n"
    echo_off = "stty -echo 2>/dev/null || true\n"


class Regex:
    ansi = r"\x1b\[[0-?]*[ -/]*[@-~]"
    esc = r"\x1b[@-Z\\-_]|\x1b[()#][0-9A-Za-z]"
    ctrl = r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]"


class Signal:
    ctrl_c = "\x03"
    ctrl_d = "\x04"
    ctrl_z = "\x1a"
    ctrl_backslash = "\x1c"
    raw_values = (ctrl_c, ctrl_d, ctrl_z, ctrl_backslash)
    named = {
        "SIGINT": ctrl_c,
        "INT": ctrl_c,
        "CTRL_C": ctrl_c,
        "CTRL+C": ctrl_c,
        "EOF": ctrl_d,
        "CTRL_D": ctrl_d,
        "CTRL+D": ctrl_d,
        "SIGTSTP": ctrl_z,
        "TSTP": ctrl_z,
        "CTRL_Z": ctrl_z,
        "CTRL+Z": ctrl_z,
        "SIGQUIT": ctrl_backslash,
        "QUIT": ctrl_backslash,
    }


class ContextProfile:
    compact = "compact"
    standard = "standard"
    full = "full"
    default = compact
    values = (compact, standard, full)


class OutputConst:
    dir = "outputs"
    uri_prefix = "remctl://outputs/"
    ext = ".log"
    id_prefix = "out_"
    compact_bytes = 6144
    compact_lines = 120
    compact_total_bytes = 12288
    compact_read_limit = 6144
    standard_bytes = 12288
    standard_lines = 200
    standard_total_bytes = 24576
    standard_read_limit = 16384
    head_lines = 15
    tail_lines = 40
    error_context = 4
    min_item_bytes = 512
    artifact_ttl = 86400.0
    artifact_max_bytes = 209715200
    exec_timeout = 60.0
    error_pattern = r"(?i)\b(error|fatal|exception|traceback|panic|failed|permission denied|denied|segfault|oom|killed|caused by|sqlstate)\b"
    prompt_wait_pattern = r"(?i)(password\s*:|passphrase\s*:|continue\?\s*\[[yn]/[yn]\]|\[[yn]/[yn]\]\s*:?\s*$|\(yes/no(?:/\[fingerprint\])?\)\??\s*$)"
    compact_omit_empty = (Field.stderr, Field.reason, Field.tag, Field.key_path)


class Limits:
    chunks = 2000
    tail = 8192
    read = Default.read
    recv = 32768
    send = 32768
    file_chunk = 1048576
    poll = 0.05
    connect_timeout = 15
    blocking_timeout = 20
    session_timeout = 60
    keepalive = 30
    prep_wait = 0.2
    batch = 32
    batch_workers = 8
    sftp_prefetch = 64
    transfer_timeout = None
    idle_ttl = 1800.0
    max_output_bytes = 4194304
    reap_interval = 30.0
