import base64
import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path

from .constants import (
    CommandStatus,
    Field,
    Msg,
    Origin,
    SessionStatus,
    WinrmDefault,
    WinrmPriv,
    WinrmShell,
)
from .drivers.winrm import PypsrpLink
from .governance import OutputRingBuffer, OutputSanitizer
from .log import LogFactory
from .models import CommandInfo, ServerInfo, SessionView
from .transfer_constants import TransferError, TransferMode, TransferResult


class Flags:
    @staticmethod
    def on(value: object, default: bool = False) -> bool:
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)


class Ps:
    @staticmethod
    def quote(value: str) -> str:
        return "'" + value.replace("'", "''") + "'"


class HashText:
    pattern = re.compile(r"[0-9a-fA-F]{64}")

    @classmethod
    def read(cls, text: str) -> str:
        match = cls.pattern.search(text or "")
        if not match:
            raise RuntimeError(Msg.winrm_failed)
        return match.group(0).lower()

    @staticmethod
    def file(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            while True:
                block = handle.read(1048576)
                if not block:
                    break
                digest.update(block)
        return digest.hexdigest()


class WinrmPrivilege:
    denied_re = re.compile(WinrmPriv.access_denied_pattern)

    @classmethod
    def is_access_denied(cls, text: str) -> bool:
        return bool(cls.denied_re.search(text or ""))

    @classmethod
    def connect_hint(cls, err_text: str, info: ServerInfo) -> str:
        if not cls.is_access_denied(err_text):
            return ""
        extra = f" (configuration_name={info.configuration_name})" if info.configuration_name else ""
        return f"{WinrmPriv.hint_connect_denied}{extra}"

    @classmethod
    def exec_hint(cls, out: str, err: str, info: ServerInfo, elevated: bool = False) -> str:
        del info
        if not cls.is_access_denied(f"{out}\n{err}"):
            return ""
        return WinrmPriv.hint_elevate_failed if elevated else WinrmPriv.hint_exec_denied

    @staticmethod
    def _extract_block(text: str, begin: str, end: str) -> tuple[str, str | None]:
        start = text.find(begin)
        if start < 0:
            return text, None
        finish = text.find(end, start + len(begin))
        if finish < 0:
            return text, None
        inner = text[start + len(begin):finish].strip("\r\n")
        rest = (text[:start] + text[finish + len(end):]).strip("\r\n")
        return rest, inner

    @classmethod
    def parse_probe(cls, text: str) -> tuple[str, dict | None]:
        rest, raw = cls._extract_block(text, WinrmPriv.diag_begin, WinrmPriv.diag_end)
        if raw is None:
            return text, None
        try:
            data = json.loads(raw)
            return rest, data if isinstance(data, dict) else None
        except Exception:
            return rest, None

    @staticmethod
    def probe_hint(probe: dict, info: ServerInfo) -> str:
        user = probe.get(WinrmPriv.key_user) or info.username
        is_admin = bool(probe.get(WinrmPriv.key_is_admin))
        in_group = bool(probe.get(WinrmPriv.key_in_admin_group))
        integrity = probe.get(WinrmPriv.key_integrity) or "unknown"
        policy = probe.get(WinrmPriv.key_uac_policy)
        summary = (
            f"[winrm_diag user={user} integrity={integrity} "
            f"is_admin={is_admin} in_admin_group={in_group} uac_policy={policy}] "
        )
        if in_group and not is_admin:
            return summary + WinrmPriv.hint_uac_filtered
        if not in_group and not is_admin:
            return summary + WinrmPriv.hint_non_admin
        return summary + WinrmPriv.hint_elevate_failed


class WinrmElevate:
    @staticmethod
    def enabled(opts: dict | None) -> bool:
        return isinstance(opts, dict) and Flags.on(opts.get(Field.elevate), False)

    @staticmethod
    def timeout(opts: dict | None) -> int:
        if not isinstance(opts, dict) or opts.get(Field.timeout) is None:
            return WinrmDefault.elevate_timeout
        val = int(opts[Field.timeout])
        return val if val > 0 else WinrmDefault.elevate_timeout

    @staticmethod
    def build_script(command: str, shell: str, user: str, password: str, timeout: int) -> str:
        token = uuid.uuid4().hex[:12]
        payload_b64 = base64.b64encode(command.encode("utf-8")).decode("ascii")
        is_system = user.strip().lower() in WinrmDefault.system_accounts
        q_user = Ps.quote(user)
        q_pass = Ps.quote(password)
        q_shell = Ps.quote(shell)
        lines = [
            "$ErrorActionPreference = 'Stop'",
            f"$task = 'remctl_elev_{token}'",
            f"$dir = Join-Path $env:TEMP 'remctl_elev_{token}'",
            "$outFile = Join-Path $dir 'out.txt'",
            "$errFile = Join-Path $dir 'err.txt'",
            "$codeFile = Join-Path $dir 'code.txt'",
            f"$payloadB64 = '{payload_b64}'",
            f"$shellKind = {q_shell}",
            f"$timeoutSec = {int(timeout)}",
            "$utf8NoBom = New-Object System.Text.UTF8Encoding($false)",
            "New-Item -ItemType Directory -Force -Path $dir | Out-Null",
            "try {",
            "  $rawCmd = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String($payloadB64))",
            "  if ($shellKind -eq 'cmd') {",
            "    $payloadFile = Join-Path $dir 'run.cmd'",
            "    $wrapFile = Join-Path $dir 'wrap.cmd'",
            "    [System.IO.File]::WriteAllText($payloadFile, $rawCmd, $utf8NoBom)",
            "    $wrapBody = \"@echo off`r`ncall `\"$payloadFile`\" 1>`\"$outFile`\" 2>`\"$errFile`\"`r`necho %ERRORLEVEL% >`\"$codeFile`\"`r`n\"",
            "    [System.IO.File]::WriteAllText($wrapFile, $wrapBody, $utf8NoBom)",
            "    $action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument \"/d /c `\"$wrapFile`\"\"",
            "  } else {",
            "    $payloadFile = Join-Path $dir 'run.ps1'",
            "    $wrapFile = Join-Path $dir 'wrap.ps1'",
            "    [System.IO.File]::WriteAllText($payloadFile, $rawCmd, $utf8NoBom)",
            "    $wrapLines = @(",
            "      '$ErrorActionPreference = ''Continue'''",
            "      ('$out = ' + \"'\" + $outFile.Replace(\"'\", \"''\") + \"'\")",
            "      ('$err = ' + \"'\" + $errFile.Replace(\"'\", \"''\") + \"'\")",
            "      ('$code = ' + \"'\" + $codeFile.Replace(\"'\", \"''\") + \"'\")",
            "      ('$script = ' + \"'\" + $payloadFile.Replace(\"'\", \"''\") + \"'\")",
            "      'try {'",
            "      '  & $script 1> $out 2> $err'",
            "      '  $rc = if ($LASTEXITCODE -is [int] -and $LASTEXITCODE -ne 0) { $LASTEXITCODE } elseif (-not $?) { 1 } else { 0 }'",
            "      '} catch {'",
            "      '  ($_ | Out-String) | Out-File -LiteralPath $err -Encoding utf8 -Append'",
            "      '  $rc = 1'",
            "      '}'",
            "      '[System.IO.File]::WriteAllText($code, [string]$rc)'",
            "    )",
            "    [System.IO.File]::WriteAllText($wrapFile, ($wrapLines -join \"`r`n\"), $utf8NoBom)",
            "    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument \"-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `\"$wrapFile`\"\"",
            "  }",
        ]
        if is_system:
            lines.extend([
                "  $principal = New-ScheduledTaskPrincipal -UserId 'NT AUTHORITY\\SYSTEM' -LogonType ServiceAccount -RunLevel Highest",
                "  Register-ScheduledTask -TaskName $task -Action $action -Principal $principal -Force | Out-Null",
            ])
        else:
            lines.extend([
                f"  $ru = {q_user}",
                f"  $rp = {q_pass}",
                "  Register-ScheduledTask -TaskName $task -Action $action -User $ru -Password $rp -RunLevel Highest -Force | Out-Null",
            ])
        lines.extend([
            "  Start-ScheduledTask -TaskName $task",
            "  $deadline = (Get-Date).AddSeconds($timeoutSec)",
            "  $timedOut = $false",
            "  while ((Get-Date) -lt $deadline) {",
            "    $st = (Get-ScheduledTask -TaskName $task).State",
            "    if ($st -ne 'Running' -and $st -ne 'Queued') { break }",
            "    if (Test-Path -LiteralPath $codeFile) { break }",
            "    Start-Sleep -Milliseconds 200",
            "  }",
            "  if (-not (Test-Path -LiteralPath $codeFile)) {",
            "    $st = (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue).State",
            "    if ($st -eq 'Running') {",
            "      Stop-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue",
            "      $timedOut = $true",
            "    }",
            "  }",
            "  $o = if (Test-Path -LiteralPath $outFile) { [System.IO.File]::ReadAllText($outFile) } else { '' }",
            "  $e = if (Test-Path -LiteralPath $errFile) { [System.IO.File]::ReadAllText($errFile) } else { '' }",
            "  if ($timedOut) {",
            "    $c = '124'",
            "    $e = ($e + \"`nElevated task timed out after ${timeoutSec}s\").Trim()",
            "  } elseif (Test-Path -LiteralPath $codeFile) {",
            "    $c = ([System.IO.File]::ReadAllText($codeFile)).Trim()",
            "  } else {",
            "    $info = Get-ScheduledTaskInfo -TaskName $task -ErrorAction SilentlyContinue",
            "    $c = if ($info) { [string]$info.LastTaskResult } else { '1' }",
            "  }",
            f"  Write-Output '{WinrmPriv.out_begin}'",
            "  Write-Output $o",
            f"  Write-Output '{WinrmPriv.out_end}'",
            f"  Write-Output '{WinrmPriv.err_begin}'",
            "  Write-Output $e",
            f"  Write-Output '{WinrmPriv.err_end}'",
            f"  Write-Output ('{WinrmPriv.code_prefix}' + $c)",
            "} catch {",
            "  $errMsg = $_.Exception.Message",
            "  $id = [Security.Principal.WindowsIdentity]::GetCurrent()",
            "  $pr = New-Object Security.Principal.WindowsPrincipal($id)",
            "  $isAdmin = $pr.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)",
            "  $groups = ''",
            "  try { $groups = (whoami /groups /fo csv 2>$null) -join \"`n\" } catch {}",
            "  $inAdminGroup = $groups -match 'S-1-5-32-544'",
            "  $integrity = if ($groups -match 'S-1-16-16384') { 'System' } elseif ($groups -match 'S-1-16-12288') { 'High' } elseif ($groups -match 'S-1-16-8192') { 'Medium' } elseif ($groups -match 'S-1-16-4096') { 'Low' } else { 'Unknown' }",
            "  $policy = $null",
            "  try { $policy = (Get-ItemProperty -Path 'HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Policies\\System' -Name LocalAccountTokenFilterPolicy -ErrorAction Stop).LocalAccountTokenFilterPolicy } catch {}",
            "  $diag = @{",
            f"    '{WinrmPriv.key_user}' = $id.Name",
            f"    '{WinrmPriv.key_is_admin}' = $isAdmin",
            f"    '{WinrmPriv.key_in_admin_group}' = $inAdminGroup",
            f"    '{WinrmPriv.key_integrity}' = $integrity",
            f"    '{WinrmPriv.key_uac_policy}' = $policy",
            "  } | ConvertTo-Json -Compress",
            f"  Write-Output '{WinrmPriv.diag_begin}'",
            "  Write-Output $diag",
            f"  Write-Output '{WinrmPriv.diag_end}'",
            f"  Write-Output '{WinrmPriv.err_begin}'",
            "  Write-Output $errMsg",
            f"  Write-Output '{WinrmPriv.err_end}'",
            f"  Write-Output '{WinrmPriv.code_prefix}1'",
            "} finally {",
            "  Unregister-ScheduledTask -TaskName $task -Confirm:$false -ErrorAction SilentlyContinue | Out-Null",
            "  Remove-Item -LiteralPath $dir -Recurse -Force -ErrorAction SilentlyContinue",
            "}",
        ])
        return "\n".join(lines)

    @classmethod
    def parse_result(cls, text: str, err: str, code: int, info: ServerInfo) -> tuple[str, str, int, str]:
        rest, probe = WinrmPrivilege.parse_probe(text or "")
        rest, out_block = WinrmPrivilege._extract_block(rest, WinrmPriv.out_begin, WinrmPriv.out_end)
        rest, err_block = WinrmPrivilege._extract_block(rest, WinrmPriv.err_begin, WinrmPriv.err_end)
        parsed_code = code
        for line in rest.splitlines():
            stripped = line.strip()
            if stripped.startswith(WinrmPriv.code_prefix):
                raw_code = stripped[len(WinrmPriv.code_prefix):].strip()
                try:
                    parsed_code = int(raw_code)
                except ValueError:
                    parsed_code = 1
                break
        final_out = out_block if out_block is not None else ("" if probe is not None else rest)
        final_err = err_block if err_block is not None else err
        if err and err_block and err.strip() not in err_block:
            final_err = f"{err_block}\n{err}".strip()
        hint = ""
        if probe is not None:
            hint = WinrmPrivilege.probe_hint(probe, info)
        elif parsed_code != 0:
            hint = WinrmPrivilege.exec_hint(final_out, final_err, info, elevated=True)
        return final_out, final_err, parsed_code, hint

    @classmethod
    def run(cls, link: PypsrpLink, info: ServerInfo, command: str, shell: str, opts: dict) -> tuple[str, str, int, str]:
        user = str(opts.get(Field.elevate_user) or info.username)
        password = str(opts.get(Field.elevate_password) if opts.get(Field.elevate_password) is not None else info.password)
        script = cls.build_script(command, shell, user, password, cls.timeout(opts))
        out, err, code = link.run_ps(script)
        return cls.parse_result(out, err, code, info)


class WinrmSession:
    def __init__(self, info: ServerInfo, origin: Origin, link: PypsrpLink | None = None, max_output_bytes: int | None = None):
        self.id = uuid.uuid4().hex
        self.info = info
        self.origin = origin
        self.link = link or PypsrpLink(info)
        self.status = SessionStatus.connecting
        self.reason = ""
        self.started_at = time.time()
        self.last_seen_at = self.started_at
        self.commands: dict[str, CommandInfo] = {}
        self.errors: dict[str, str] = {}
        self.buf = OutputRingBuffer(max_bytes=max_output_bytes)
        self.log = LogFactory.get()

    def conn(self) -> dict:
        try:
            self.log.info("winrm connect start ip=%s session=%s", self.info.ip, self.id)
            self.link.open()
            self.status = SessionStatus.connected
            self.last_seen_at = time.time()
            self.log.info("winrm connect ok ip=%s session=%s", self.info.ip, self.id)
            return self.view().data()
        except Exception as exc:
            hint = WinrmPrivilege.connect_hint(str(exc), self.info)
            reason = f"{exc} | {hint}" if hint else str(exc)
            self.status = SessionStatus.failed
            self.reason = reason
            self.log.exception("winrm connect failed ip=%s session=%s", self.info.ip, self.id)
            if hint:
                raise RuntimeError(reason) from exc
            raise

    def view(self) -> SessionView:
        return SessionView(
            session_id=self.id,
            ip=self.info.ip,
            port=self.info.port,
            username=self.info.username,
            origin=self.origin,
            status=self.status,
            reason=self.reason,
            started_at=self.started_at,
            last_seen_at=self.last_seen_at,
            protocol=self.info.protocol,
            name=self.info.name,
            tag=self.info.tag,
        )

    def probe(self) -> bool:
        if self.status in (SessionStatus.closed, SessionStatus.failed, SessionStatus.disconnected):
            return False
        if not self.link.alive():
            self.status = SessionStatus.disconnected
            self.reason = Msg.disconnected
            return False
        return True

    def close(self, reason: str = "") -> dict:
        self.log.info("winrm close session=%s ip=%s", self.id, self.info.ip)
        self.status = SessionStatus.closed
        if reason:
            self.reason = reason
        try:
            self.link.close()
        except Exception:
            self.log.exception("winrm close failed session=%s", self.id)
        return self.view().data()

    def send(self, command: str, mode, opts: dict) -> dict:
        del mode
        if not self.probe():
            raise RuntimeError(Msg.disconnected)
        shell = str(opts.get(Field.shell, WinrmDefault.shell))
        if shell not in WinrmShell.values:
            raise ValueError(Msg.bad_shell)
        elevate = WinrmElevate.enabled(opts)
        cmd = CommandInfo(
            command_id=uuid.uuid4().hex,
            command=command,
            sent=command,
            status=CommandStatus.running,
            start_seq=self.buf.seq,
        )
        self.commands[cmd.command_id] = cmd
        self.log.info(
            "winrm exec session=%s command=%s shell=%s elevate=%s",
            self.id, cmd.command_id, shell, elevate,
        )
        hint = ""
        try:
            if elevate:
                out, err, code, hint = WinrmElevate.run(self.link, self.info, command, shell, opts)
            elif shell == WinrmShell.cmd:
                out, err, code = self.link.run_cmd(command)
            else:
                out, err, code = self.link.run_ps(command)
        except Exception as exc:
            conn_hint = WinrmPrivilege.connect_hint(str(exc), self.info)
            reason = f"{exc} | {conn_hint}" if conn_hint else str(exc)
            cmd.status = CommandStatus.failed
            cmd.ended_at = time.time()
            cmd.reason = reason
            self.status = SessionStatus.disconnected
            self.reason = reason
            if conn_hint:
                raise RuntimeError(reason) from exc
            raise
        if not elevate and code != 0:
            hint = WinrmPrivilege.exec_hint(out, err, self.info, elevated=False)
        self.errors[cmd.command_id] = err
        self.buf.add(out)
        cmd.exit_code = code
        cmd.status = CommandStatus.done
        cmd.ended_at = time.time()
        cmd.end_seq = self.buf.seq
        self.last_seen_at = time.time()
        data = cmd.data()
        data[Field.session_id] = self.id
        data[Field.output] = out
        data[Field.stderr] = err
        data[Field.ok] = code == 0
        data[Field.shell] = shell
        if hint:
            data[Field.hint] = hint
        return data

    def output(self, command_id: str | None, cursor: int, limit: int, raw_output: bool = False) -> dict:
        start_seq = 0
        cmd = None
        end_bound = self.buf.seq
        if command_id:
            if command_id not in self.commands:
                raise KeyError(Msg.unknown_command)
            cmd = self.commands[command_id]
            start_seq = cmd.start_seq
            if cmd.end_seq is not None:
                end_bound = cmd.end_seq
                first = max(cursor, start_seq, self.buf.start_cursor)
                limit = min(limit, max(0, cmd.end_seq - first))
        text, nxt, truncated, buf_start = self.buf.read(cursor, limit, start_seq)
        err = self.errors.get(command_id or "", "") if cursor <= start_seq else ""
        if not raw_output:
            text = OutputSanitizer.clean(text)
            err = OutputSanitizer.clean(err)
        self.last_seen_at = time.time()
        data = {
            Field.session_id: self.id,
            Field.command_id: command_id,
            Field.output: text,
            Field.cursor: cursor,
            Field.next_cursor: nxt,
            Field.has_more: nxt < end_bound,
            Field.truncated: truncated,
            Field.buffer_start_cursor: buf_start,
            Field.status: self.status.value,
            Field.stderr: err,
        }
        if cmd:
            data[Field.exit_code] = cmd.exit_code
            data[Field.done] = cmd.status in (CommandStatus.done, CommandStatus.failed)
        return data

    def cmd(self, command_id: str) -> dict:
        if command_id not in self.commands:
            raise KeyError(Msg.unknown_command)
        data = self.commands[command_id].data()
        data[Field.session_id] = self.id
        data[Field.stderr] = self.errors.get(command_id, "")
        return data


class WinrmOnce:
    @staticmethod
    def run(info: ServerInfo, command: str, opts: dict, link: PypsrpLink | None = None) -> dict:
        shell = str(opts.get(Field.shell, WinrmDefault.shell))
        if shell not in WinrmShell.values:
            raise ValueError(Msg.bad_shell)
        elevate = WinrmElevate.enabled(opts)
        owned = link is None
        conn = link or PypsrpLink(info)
        hint = ""
        try:
            if owned:
                conn.open()
            if elevate:
                out, err, code, hint = WinrmElevate.run(conn, info, command, shell, opts)
            elif shell == WinrmShell.cmd:
                out, err, code = conn.run_cmd(command)
            else:
                out, err, code = conn.run_ps(command)
        except Exception as exc:
            conn_hint = WinrmPrivilege.connect_hint(str(exc), info)
            if conn_hint:
                raise RuntimeError(f"{exc} | {conn_hint}") from exc
            raise
        finally:
            if owned:
                conn.close()
        if not elevate and code != 0:
            hint = WinrmPrivilege.exec_hint(out, err, info, elevated=False)
        raw = Flags.on(opts.get(Field.raw_output), False)
        if not raw:
            out = OutputSanitizer.clean(out)
            err = OutputSanitizer.clean(err)
        data = {
            Field.ip: info.ip,
            Field.name: info.name,
            Field.port: info.port,
            Field.username: info.username,
            Field.protocol: info.protocol,
            Field.command: command,
            Field.shell: shell,
            Field.output: out,
            Field.stderr: err,
            Field.exit_code: code,
            Field.status: CommandStatus.done.value,
            Field.ok: code == 0,
        }
        if hint:
            data[Field.hint] = hint
        return data


class WinrmTransfer:
    def __init__(self, info: ServerInfo, link: PypsrpLink | None = None):
        self.info = info
        self.link = link
        self.owned = link is None

    def run(self, local_path: str, remote_path: str, upload: bool) -> dict:
        if self.link is None:
            self.link = PypsrpLink(self.info)
            try:
                self.link.open()
            except Exception as exc:
                hint = WinrmPrivilege.connect_hint(str(exc), self.info)
                if hint:
                    raise RuntimeError(f"{exc} | {hint}") from exc
                raise
        started = time.perf_counter()
        try:
            if upload:
                data = self.upload(local_path, remote_path)
            else:
                data = self.download(local_path, remote_path)
        finally:
            if self.owned and self.link is not None:
                self.link.close()
        data[TransferResult.total_seconds] = time.perf_counter() - started
        return data

    def upload(self, local_path: str, remote_path: str) -> dict:
        local = Path(local_path)
        digest = HashText.file(local)
        target = self.resolve(remote_path, True)
        started = time.perf_counter()
        self.link.copy(str(local), target)
        transfer_seconds = time.perf_counter() - started
        started = time.perf_counter()
        remote = self.remote_hash(target)
        verify_seconds = time.perf_counter() - started
        if remote != digest:
            raise IOError(TransferError.verify)
        return self.result(local.stat().st_size, digest, remote, transfer_seconds, verify_seconds)

    def download(self, local_path: str, remote_path: str) -> dict:
        target = self.resolve(remote_path, False)
        started = time.perf_counter()
        remote = self.remote_hash(target)
        verify_head = time.perf_counter() - started
        local = Path(local_path)
        local.parent.mkdir(parents=True, exist_ok=True)
        part = Path(str(local) + ".part-" + uuid.uuid4().hex)
        started = time.perf_counter()
        try:
            self.link.fetch(target, str(part))
            transfer_seconds = time.perf_counter() - started
            digest = HashText.file(part)
            if digest != remote:
                raise IOError(TransferError.verify)
            os.replace(part, local)
        finally:
            if part.exists():
                part.unlink()
        return self.result(local.stat().st_size, digest, remote, transfer_seconds, verify_head)

    def resolve(self, path: str, mkdir: bool) -> str:
        quoted = Ps.quote(path)
        lines = [
            f"$dest = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath({quoted})",
        ]
        if mkdir:
            lines.extend([
                "$parent = Split-Path -Parent $dest",
                "if ($parent -and -not (Test-Path -LiteralPath $parent)) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }",
            ])
        lines.append("$dest")
        text, err, code = self.link.run_ps("\n".join(lines))
        if code != 0:
            raise RuntimeError(err.strip() or Msg.winrm_failed)
        rows = [row.strip() for row in text.splitlines() if row.strip()]
        if not rows:
            raise RuntimeError(err.strip() or Msg.winrm_failed)
        return rows[-1]

    def remote_hash(self, path: str) -> str:
        script = f"(Get-FileHash -Algorithm SHA256 -LiteralPath {Ps.quote(path)}).Hash"
        text, err, code = self.link.run_ps(script)
        if code != 0:
            raise RuntimeError(err.strip() or Msg.winrm_failed)
        return HashText.read(text)

    @staticmethod
    def result(size: int, digest: str, remote: str, transfer_seconds: float, verify_seconds: float) -> dict:
        return {
            TransferResult.bytes: size,
            TransferResult.method: TransferMode.winrm,
            TransferResult.sha256: digest,
            TransferResult.remote_sha256: remote,
            TransferResult.verified: True,
            TransferResult.verification: "sha256",
            TransferResult.workers: 1,
            TransferResult.block_size: 0,
            TransferResult.transfer_seconds: transfer_seconds,
            TransferResult.verify_seconds: verify_seconds,
        }
