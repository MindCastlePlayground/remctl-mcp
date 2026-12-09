from __future__ import annotations

import re
import shlex
import threading
import time
import uuid
import weakref
from pathlib import Path

from .constants import Auth, CommandStatus, Default, ExecMode, Field, Limits, Msg, Origin, Osc, OutputConst, Prompt, Protocol, Regex, ServiceEntry, ServiceFile, ServiceName, SessionStatus, Shell, Signal, Text, WinrmDefault
from .drivers.ssh import AsyncSshDriver
from .governance import GovernanceConfig, OutputArtifactStore, OutputFilter, OutputGuard, OutputRingBuffer, OutputSanitizer, SignalResolver
from .log import LogFactory
from .models import CommandInfo, HostKey, ServerInfo, SessionView
from .service_host import ServiceHost, ServiceSpec
from .winrm import Flags, WinrmOnce, WinrmSession, WinrmTransfer


class LocalPath:
    @classmethod
    def roots(cls) -> list[Path]:
        package = Path(__file__).resolve().parent
        paths = [Path.cwd().resolve(), package, package.parent]
        roots = []
        for path in paths:
            if path not in roots:
                roots.append(path)
        return roots

    @classmethod
    def src(cls, local_path: str) -> str:
        path = Path(local_path).expanduser()
        if path.is_absolute():
            found = path
        else:
            found = cls.find(path)
        if not found.is_file():
            raise FileNotFoundError(f"{Msg.local_missing}: {found}")
        return str(found)

    @classmethod
    def dst(cls, local_path: str) -> str:
        path = Path(local_path).expanduser()
        if not path.is_absolute():
            path = Path.cwd() / path
        return str(path.resolve())

    @classmethod
    def find(cls, path: Path) -> Path:
        for root in cls.roots():
            item = (root / path).resolve()
            if item.exists():
                return item
        return (Path.cwd() / path).resolve()


class Screen:
    end = re.compile(Osc.end)
    wait_prompt = re.compile(OutputConst.prompt_wait_pattern)

    @classmethod
    def plain(cls, text: str) -> str:
        return OutputSanitizer.clean(text)

    @classmethod
    def code(cls, kind: str, status: str | None) -> int:
        if kind == Osc.success:
            return 0
        return int(status or "1")


class SshSession:
    def __init__(self, info: ServerInfo, origin: Origin, max_output_bytes: int | None = None):
        self.id = uuid.uuid4().hex
        self.info = info
        self.origin = origin
        self.status = SessionStatus.connecting
        self.reason = ""
        self.started_at = time.time()
        self.last_seen_at = self.started_at
        self.lock = threading.RLock()
        self.net: AsyncSshDriver | None = None
        self.reader: threading.Thread | None = None
        self.stop = threading.Event()
        self.buf = OutputRingBuffer(max_bytes=max_output_bytes)
        self.tail = ""
        self.prompt = ""
        self.commands: dict[str, CommandInfo] = {}
        self.raw = ""
        self.mark_end = 0
        self.log = LogFactory.get()

    @property
    def seq(self) -> int:
        return self.buf.seq

    def conn(self) -> dict:
        try:
            self.log.info("ssh connect start ip=%s port=%s user=%s session=%s", self.info.ip, self.info.port, self.info.username, self.id)
            self.net = AsyncSshDriver(self.info)
            self.net.open()
            self.prep()
            self.status = SessionStatus.connected
            self.reader = threading.Thread(target=self.watch, daemon=True)
            self.reader.start()
            self.log.info("ssh connect ok ip=%s session=%s", self.info.ip, self.id)
            return self.view().data()
        except Exception as exc:
            self.status = SessionStatus.failed
            self.reason = str(exc)
            self.log.exception("ssh connect failed ip=%s session=%s", self.info.ip, self.id)
            raise

    def prep(self) -> None:
        if not self.net:
            return
        self.net.write(Shell.echo_off)
        time.sleep(Limits.prep_wait)
        self.drain()
        self.net.write(Shell.enter)
        time.sleep(Limits.prep_wait)
        self.prompt = self.find_prompt(self.drain())

    def drain(self) -> str:
        if not self.net:
            return Text.empty
        return self.net.read()

    def view(self) -> SessionView:
        self.probe()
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
        with self.lock:
            if self.status in (SessionStatus.closed, SessionStatus.failed, SessionStatus.disconnected):
                return False
            if not self.net or not self.net.alive():
                self.mark(SessionStatus.disconnected, Msg.disconnected)
                return False
            return True

    def mark(self, status: SessionStatus, reason: str) -> None:
        if self.status != status or self.reason != reason:
            self.log.warning("session mark session=%s ip=%s status=%s reason=%s", self.id, self.info.ip, status.value, reason)
        self.status = status
        self.reason = reason
        for cmd in self.commands.values():
            if cmd.status in (CommandStatus.queued, CommandStatus.running):
                cmd.status = CommandStatus.failed
                cmd.reason = reason
                cmd.ended_at = time.time()

    def close(self, reason: str = "") -> dict:
        with self.lock:
            self.log.info("ssh close session=%s ip=%s", self.id, self.info.ip)
            self.stop.set()
            self.mark(SessionStatus.closed, reason)
            try:
                if self.net:
                    self.net.close()
            except Exception:
                self.log.exception("ssh close failed session=%s ip=%s", self.id, self.info.ip)
            return self.view().data()

    def watch(self) -> None:
        while not self.stop.is_set():
            try:
                if not self.probe():
                    break
                if self.net:
                    text = self.net.read()
                    if text:
                        self.add(text)
                        self.scan(text)
                        self.last_seen_at = time.time()
                        continue
                time.sleep(Limits.poll)
            except Exception as exc:
                with self.lock:
                    self.mark(SessionStatus.disconnected, str(exc))
                    self.log.exception("ssh watch failed session=%s ip=%s", self.id, self.info.ip)
                break

    def add(self, text: str) -> int:
        with self.lock:
            return self.buf.add(text)

    def feed_mark(self, text: str) -> int | None:
        before = len(self.raw)
        self.raw = (self.raw + text)[-Limits.tail:]
        dropped = before + len(text) - len(self.raw)
        self.mark_end = max(0, self.mark_end - dropped)
        found = None
        last_end = 0
        for match in Screen.end.finditer(self.raw):
            last_end = match.end()
            found = Screen.code(match.group(1), match.group(2))
        if last_end <= self.mark_end:
            return None
        self.mark_end = last_end
        return found

    def scan(self, text: str) -> None:
        with self.lock:
            code = self.feed_mark(text)
            self.tail = (self.tail + Screen.plain(text))[-Limits.tail:]
            cmd = self.active()
            if cmd and (code is not None or self.prompted(self.tail)):
                cmd.status = CommandStatus.done
                cmd.ended_at = time.time()
                cmd.end_seq = self.seq
                if code is not None:
                    cmd.exit_code = code

    def signal(self, sig: str) -> dict:
        if not self.probe():
            raise RuntimeError(Msg.disconnected)
        seq = SignalResolver.resolve(sig)
        if seq is None:
            raise ValueError(f"{Msg.bad_signal}: {sig}")
        with self.lock:
            if not self.net:
                raise RuntimeError(Msg.disconnected)
            net = self.net
        self.write(net, seq)
        self.last_seen_at = time.time()
        return {
            Field.session_id: self.id,
            Field.signal: sig,
            Field.status: CommandStatus.done.value,
            Field.reason: Msg.signal_sent,
            Field.ok: True,
        }

    def send(self, command: str, mode: ExecMode, opts: dict) -> dict:
        if not self.probe():
            raise RuntimeError(Msg.disconnected)
        sig = opts.get(Field.signal) if isinstance(opts, dict) else None
        if mode == ExecMode.signal or sig:
            return self.signal(str(sig or command))
        target = self.target(command, mode, opts)
        cmd = CommandInfo(command_id=uuid.uuid4().hex, command=command, sent=target, start_seq=self.seq)
        payload = self.line(target, mode)
        with self.lock:
            if mode != ExecMode.raw and self.active():
                raise RuntimeError(Msg.command_running)
            self.commands[cmd.command_id] = cmd
            if not self.net:
                raise RuntimeError(Msg.disconnected)
            self.log.info("ssh exec session=%s command=%s mode=%s", self.id, cmd.command_id, mode.value)
            net = self.net
        try:
            self.write(net, payload)
        except Exception as exc:
            with self.lock:
                cmd.status = CommandStatus.failed
                cmd.ended_at = time.time()
                cmd.reason = str(exc)
            raise
        self.last_seen_at = time.time()
        if mode == ExecMode.raw:
            with self.lock:
                cmd.status = CommandStatus.done
                cmd.ended_at = time.time()
                cmd.reason = Msg.raw_sent
        else:
            with self.lock:
                if cmd.status == CommandStatus.queued:
                    cmd.status = CommandStatus.running
        return cmd.data() | {Field.session_id: self.id}

    def wait_command(self, command_id: str, wait_ms: int, store: OutputArtifactStore | None = None) -> dict:
        ms = max(0, min(int(wait_ms), 30000))
        deadline = time.monotonic() + (ms / 1000.0)
        interactive = False
        while True:
            with self.lock:
                cmd = self.commands.get(command_id)
                if cmd is None:
                    raise KeyError(Msg.unknown_command)
                if cmd.status in (CommandStatus.done, CommandStatus.failed):
                    break
                preview, _, _, _ = self.buf.read(cmd.start_seq, OutputConst.compact_read_limit, cmd.start_seq)
                cleaned = Screen.plain(preview)[-512:]
                tail_lines = cleaned.splitlines()
                tail_check = "\n".join(tail_lines[-2:]) if tail_lines else ""
                if tail_check and Screen.wait_prompt.search(tail_check):
                    interactive = True
                    break
            if time.monotonic() >= deadline:
                break
            time.sleep(Limits.poll)
        with self.lock:
            cmd = self.commands[command_id]
            done = cmd.status in (CommandStatus.done, CommandStatus.failed)
            base = cmd.data() | {Field.session_id: self.id, Field.done: done}
            read_limit = GovernanceConfig.default_read_limit()
            end_bound = cmd.end_seq if cmd.end_seq is not None else self.seq
            first = max(cmd.start_seq, self.buf.start_cursor)
            bounded_limit = min(read_limit, max(0, end_bound - first)) if cmd.end_seq is not None else read_limit
            text, nxt, truncated, buf_start = self.buf.read(cmd.start_seq, bounded_limit, cmd.start_seq)
            rendered = self.clean(text, cmd)
            guarded = OutputGuard.guard_text(
                rendered,
                is_error=(cmd.exit_code not in (None, 0) or cmd.status == CommandStatus.failed),
                store=store,
            )
            base[Field.output] = guarded[Field.output]
            base[Field.next_cursor] = nxt
            base[Field.has_more] = nxt < end_bound
            base[Field.truncated] = truncated or guarded[Field.truncated]
            base[Field.buffer_start_cursor] = buf_start
            base[Field.total_bytes] = guarded[Field.total_bytes]
            base[Field.total_lines] = guarded[Field.total_lines]
            for key in (Field.output_id, Field.artifact_path, Field.artifact_uri):
                if key in guarded:
                    base[key] = guarded[key]
            if interactive and not done:
                base[Field.reason] = "interactive prompt detected; send raw input"
            return base

    def active(self) -> CommandInfo | None:
        for cmd in sorted(self.commands.values(), key=lambda item: item.started_at):
            if cmd.status in (CommandStatus.queued, CommandStatus.running):
                return cmd
        return None

    def write(self, net: AsyncSshDriver, payload: str) -> None:
        net.write(payload)

    def target(self, command: str, mode: ExecMode, opts: dict) -> str:
        if mode == ExecMode.docker:
            container = str(opts.get(Field.container, ""))
            if not container:
                raise ValueError(f"{Msg.missing}: {Field.container}")
            shell = str(opts.get(Field.shell, Default.shell))
            return f"docker exec -i {shlex.quote(container)} {shlex.quote(shell)} -lc {shlex.quote(command)}"
        if mode == ExecMode.k8s:
            ns = str(opts.get(Field.namespace, Default.namespace))
            pod = str(opts.get(Field.pod, ""))
            if not pod:
                raise ValueError(f"{Msg.missing}: {Field.pod}")
            container = str(opts.get(Field.container, ""))
            shell = str(opts.get(Field.shell, Default.shell))
            part = f"kubectl exec -n {shlex.quote(ns)} {shlex.quote(pod)}"
            if container:
                part = f"{part} -c {shlex.quote(container)}"
            return f"{part} -- {shlex.quote(shell)} -lc {shlex.quote(command)}"
        return command

    def line(self, command: str, mode: ExecMode) -> str:
        if mode == ExecMode.raw:
            if command in Signal.raw_values:
                return command
            return f"{command}{Shell.enter}"
        return f"{command.rstrip()}{Shell.enter}"

    def prompted(self, text: str) -> bool:
        clean = re.sub(Regex.ansi, Text.empty, text)
        clean = clean.replace("\r\n", Shell.enter).replace("\r", Shell.enter)
        if self.prompt and clean.rstrip().endswith(self.prompt.rstrip()):
            return True
        return bool(re.search(Prompt.pattern, clean))

    def find_prompt(self, text: str) -> str:
        clean = Screen.plain(text)
        clean = clean.replace("\r\n", Shell.enter).replace("\r", Shell.enter)
        lines = [line for line in clean.split(Shell.enter) if line.strip()]
        if not lines:
            return Text.empty
        match = re.search(Prompt.line, lines[-1])
        if not match:
            return Text.empty
        return match.group(0)

    def output(
        self,
        command_id: str | None,
        cursor: int,
        limit: int,
        raw_output: bool = False,
        opts: dict | None = None,
    ) -> dict:
        with self.lock:
            start_seq = 0
            cmd = None
            end_bound = self.seq
            if command_id:
                if command_id not in self.commands:
                    raise KeyError(Msg.unknown_command)
                cmd = self.commands[command_id]
                start_seq = cmd.start_seq
                if cmd.end_seq is not None:
                    end_bound = cmd.end_seq
                    first = max(cursor, start_seq, self.buf.start_cursor)
                    limit = min(limit, max(0, cmd.end_seq - first))
            text, next_cursor, truncated, buf_start = self.buf.read(cursor, limit, start_seq)
            self.last_seen_at = time.time()
            rendered = text if raw_output else self.clean(text, cmd)
            cfg = opts if isinstance(opts, dict) else {}
            filtered_text, was_filtered = OutputFilter.apply(
                rendered,
                grep=cfg.get(Field.grep),
                context_lines=int(cfg.get(Field.context_lines, 0) or 0),
                head=cfg.get(Field.head),
                tail=cfg.get(Field.tail),
            )
            res = {
                Field.session_id: self.id,
                Field.command_id: command_id,
                Field.output: filtered_text,
                Field.cursor: cursor,
                Field.next_cursor: next_cursor,
                Field.has_more: next_cursor < end_bound,
                Field.truncated: truncated,
                Field.buffer_start_cursor: buf_start,
                Field.status: self.status.value,
            }
            if was_filtered:
                res[Field.filtered] = True
            return res

    def clean(self, text: str, cmd: CommandInfo | None = None) -> str:
        text = Screen.plain(text)
        if cmd:
            text = self.strip_echo(text, cmd.sent or cmd.command)
            text = self.strip_prompt(text)
        return text.strip("\r\n")

    def strip_echo(self, text: str, command: str) -> str:
        lines = text.splitlines()
        if lines and lines[0].strip() == command.strip():
            return Shell.enter.join(lines[1:])
        return text

    def strip_prompt(self, text: str) -> str:
        if self.prompt:
            prompt = self.prompt.rstrip()
            if text.rstrip().endswith(prompt):
                return text[:text.rfind(prompt)].rstrip("\r\n")
        lines = text.splitlines()
        while lines and not lines[-1].strip():
            lines.pop()
        if lines and re.search(Prompt.line, lines[-1]):
            lines.pop()
        return Shell.enter.join(lines)

    def cmd(self, command_id: str) -> dict:
        with self.lock:
            if command_id not in self.commands:
                raise KeyError(Msg.unknown_command)
            return self.commands[command_id].data() | {Field.session_id: self.id}

    def once(self, command: str, mode: ExecMode, opts: dict) -> dict:
        if not self.probe() or not self.net:
            raise RuntimeError(Msg.disconnected)
        target = self.target(command, mode, opts)
        self.log.info("ssh once command session=%s ip=%s mode=%s", self.id, self.info.ip, mode.value)
        out, err, code = self.net.exec(target, timeout=Limits.transfer_timeout)
        raw = Flags.on(opts.get(Field.raw_output), False)
        if not raw:
            out = OutputSanitizer.clean(out)
            err = OutputSanitizer.clean(err)
        return {
            Field.ip: self.info.ip,
            Field.name: self.info.name,
            Field.port: self.info.port,
            Field.username: self.info.username,
            Field.command: command,
            Field.mode: mode.value,
            Field.output: out,
            Field.stderr: err,
            Field.exit_code: code,
            Field.status: CommandStatus.done.value,
            Field.ok: code == 0,
        }


class SessionManager:
    def __init__(self, store, idle_ttl: float | None = None):
        self.store = store
        self.artifacts = OutputArtifactStore(store.root)
        self.lock = threading.RLock()
        self.sessions: dict[str, SshSession] = {}
        self.idle_ttl = idle_ttl
        self._stop_reaper = threading.Event()
        self.transfers = ServiceHost(ServiceSpec(
            ServiceName.transfer, Path(__file__).with_name(ServiceFile.transfer), ServiceEntry.transfer,
        ))
        self._start_reaper()

    def _start_reaper(self) -> None:
        ref = weakref.ref(self)
        stop = self._stop_reaper

        def sweep() -> None:
            while not stop.wait(Limits.reap_interval):
                mgr = ref()
                if mgr is None:
                    break
                try:
                    mgr.reap_idle()
                except Exception:
                    pass

        threading.Thread(target=sweep, name="remctl-idle-reaper", daemon=True).start()

    def shutdown(self) -> None:
        self._stop_reaper.set()

    def reap_idle(self, now: float | None = None) -> list[str]:
        current = time.time() if now is None else now
        try:
            self.artifacts.cleanup(now=current)
        except Exception:
            pass
        ttl = self.idle_ttl if self.idle_ttl is not None else GovernanceConfig.idle_ttl()
        if ttl <= 0:
            return []
        expired = []
        with self.lock:
            for session in self.sessions.values():
                if session.status == SessionStatus.connected and (current - session.last_seen_at) >= ttl:
                    expired.append(session)
        reaped = []
        for session in expired:
            session.close(reason=Msg.idle_expired)
            reaped.append(session.id)
        return reaped

    def reg(self, ip: str, port: int, username: str, password: str,
            protocol: str = Protocol.ssh.value, ssl: bool = False, auth: str = Auth.ntlm,
            key_path: str = "", use_agent: bool = False, tag: str = "",
            configuration_name: str = "") -> dict:
        return self.store.reg(
            ip, port, username, password, protocol, ssl, auth, key_path, use_agent, tag, configuration_name,
        )

    def upd(self, old_ip: str, ip: str, port: int, username: str, password: str,
            protocol: str | None = None, ssl: bool | None = None, auth: str | None = None,
            key_path: str | None = None, use_agent: bool | None = None, tag: str | None = None,
            configuration_name: str | None = None) -> dict:
        return self.store.upd(
            old_ip, ip, port, username, password, protocol, ssl, auth, key_path, use_agent, tag, configuration_name,
        )

    def upsert(self, ip: str, port: int, username: str, password: str = "",
               protocol: str = Protocol.ssh.value, ssl: bool = False, auth: str = Auth.ntlm,
               key_path: str = "", use_agent: bool = False, tag: str = "",
               rename_from: str | None = None, configuration_name: str | None = None) -> dict:
        return self.store.upsert(
            ip, port, username, password, protocol, ssl, auth, key_path, use_agent, tag,
            rename_from, configuration_name,
        )

    def delete(self, ip: str) -> dict:
        closed = self.close(ip)
        data = self.store.delete(ip)
        data[Field.sessions] = closed
        return data

    def conn(self, ip: str) -> dict:
        return self.open(self.store.get(ip), Origin.registered)

    def temp(self, ip: str, port: int, username: str, password: str) -> dict:
        return self.open(ServerInfo(ip=ip, port=port, username=username, password=password), Origin.temporary)

    @staticmethod
    def _validate_target(mode: ExecMode, opts: dict) -> None:
        if mode == ExecMode.docker and not str(opts.get(Field.container, "")):
            raise ValueError(f"{Msg.missing}: {Field.container}")
        if mode == ExecMode.k8s and not str(opts.get(Field.pod, "")):
            raise ValueError(f"{Msg.missing}: {Field.pod}")

    @classmethod
    def parse_commands(cls, commands: list, base_opts: dict | None = None) -> list[tuple[str, ExecMode, dict]]:
        if not isinstance(commands, list):
            raise TypeError(Msg.bad_commands)
        if len(commands) > Limits.batch:
            raise ValueError(f"{Msg.batch_too_large}: {Limits.batch}")
        base = base_opts if isinstance(base_opts, dict) else {}
        parsed: list[tuple[str, ExecMode, dict]] = []
        for item in commands:
            if isinstance(item, str):
                if not item.strip():
                    raise ValueError(Msg.bad_commands)
                mode = ExecMode(str(base.get(Field.mode, ExecMode.host.value)))
                merged = dict(base)
                cls._validate_target(mode, merged)
                parsed.append((item, mode, merged))
                continue
            if isinstance(item, dict):
                cmd = item.get(Field.command)
                if not isinstance(cmd, str) or not cmd.strip():
                    raise ValueError(Msg.bad_commands)
                merged = dict(base)
                merged.update(item)
                mode = ExecMode(str(merged.get(Field.mode, ExecMode.host.value)))
                cls._validate_target(mode, merged)
                parsed.append((cmd, mode, merged))
                continue
            raise TypeError(Msg.bad_commands)
        return parsed

    @staticmethod
    def _exec_result(info: ServerInfo, command: str, mode: ExecMode, out: str, err: str, code: int) -> dict:
        return {
            Field.ip: info.ip,
            Field.name: info.name,
            Field.port: info.port,
            Field.username: info.username,
            Field.command: command,
            Field.mode: mode.value,
            Field.output: out,
            Field.stderr: err,
            Field.exit_code: code,
            Field.status: CommandStatus.done.value,
            Field.ok: code == 0,
        }

    @staticmethod
    def _exec_timeout(opts: dict | None) -> float | None:
        if not isinstance(opts, dict) or Field.timeout not in opts or opts[Field.timeout] is None:
            return OutputConst.exec_timeout
        val = float(opts[Field.timeout])
        return None if val <= 0 else val

    def once_info(self, info: ServerInfo, command: str, mode: ExecMode, opts: dict) -> dict:
        if info.protocol == Protocol.winrm.value:
            res = WinrmOnce.run(info, command, opts)
            return OutputGuard.guard_exec_result(res, opts, store=self.artifacts)
        session = SshSession(info, Origin.temporary)
        driver = AsyncSshDriver(info)
        driver.open_conn()
        session.net = driver
        session.status = SessionStatus.connected
        try:
            target = session.target(command, mode, opts)
            out, err, code = driver.exec(target, timeout=self._exec_timeout(opts))
            raw = Flags.on(opts.get(Field.raw_output), False)
            if not raw:
                out = OutputSanitizer.clean(out)
                err = OutputSanitizer.clean(err)
            res = self._exec_result(info, command, mode, out, err, code)
            return OutputGuard.guard_exec_result(res, opts, store=self.artifacts)
        finally:
            driver.close()

    def once_many(self, info: ServerInfo, commands: list, opts: dict | None = None) -> list[dict]:
        parsed = self.parse_commands(commands, opts)
        if not parsed:
            return []
        stop_on_error = Flags.on((opts or {}).get(Field.stop_on_error), False)
        results: list[dict] = []
        if info.protocol == Protocol.winrm.value:
            for index, (command, mode, item_opts) in enumerate(parsed):
                try:
                    res = WinrmOnce.run(info, command, item_opts)
                    res[Field.index] = index
                except Exception as exc:
                    res = {
                        Field.index: index,
                        Field.ip: info.ip,
                        Field.name: info.name,
                        Field.command: command,
                        Field.mode: mode.value,
                        Field.status: CommandStatus.failed.value,
                        Field.ok: False,
                        Field.reason: str(exc),
                    }
                results.append(res)
                if stop_on_error and not res.get(Field.ok):
                    break
            return OutputGuard.guard_batch(results, opts, store=self.artifacts)
        session = SshSession(info, Origin.temporary)
        driver = AsyncSshDriver(info)
        try:
            driver.open_conn()
        except Exception as exc:
            first_cmd, first_mode, _ = parsed[0]
            return [{
                Field.index: 0,
                Field.ip: info.ip,
                Field.name: info.name,
                Field.command: first_cmd,
                Field.mode: first_mode.value,
                Field.status: CommandStatus.failed.value,
                Field.ok: False,
                Field.reason: str(exc),
            }]
        session.net = driver
        session.status = SessionStatus.connected
        try:
            for index, (command, mode, item_opts) in enumerate(parsed):
                try:
                    target = session.target(command, mode, item_opts)
                    out, err, code = driver.exec(target, timeout=self._exec_timeout(item_opts))
                    raw = Flags.on(item_opts.get(Field.raw_output), False)
                    if not raw:
                        out = OutputSanitizer.clean(out)
                        err = OutputSanitizer.clean(err)
                    res = self._exec_result(info, command, mode, out, err, code)
                    res[Field.index] = index
                except Exception as exc:
                    res = {
                        Field.index: index,
                        Field.ip: info.ip,
                        Field.name: info.name,
                        Field.command: command,
                        Field.mode: mode.value,
                        Field.status: CommandStatus.failed.value,
                        Field.ok: False,
                        Field.reason: str(exc),
                    }
                results.append(res)
                if stop_on_error and not res.get(Field.ok):
                    break
            return OutputGuard.guard_batch(results, opts, store=self.artifacts)
        finally:
            driver.close()

    def once(self, ip: str, port: int, username: str, password: str, command: str, mode: ExecMode, opts: dict) -> dict:
        protocol = str(opts.get(Field.protocol, Protocol.ssh.value))
        info = ServerInfo(
            ip=ip,
            port=port,
            username=username,
            password=password,
            protocol=protocol,
            ssl=Flags.on(opts.get(Field.ssl), port == WinrmDefault.https),
            auth=str(opts.get(Field.auth, Auth.ntlm)),
            key_path=str(opts.get(Field.key_path, "")),
            use_agent=Flags.on(opts.get(Field.use_agent), False),
            configuration_name=str(opts.get(Field.configuration_name, "")),
        )
        return self.once_info(info, command, mode, opts)

    def open(self, info: ServerInfo, origin: Origin) -> dict:
        if info.protocol == Protocol.winrm.value:
            session = WinrmSession(info, origin)
        else:
            session = SshSession(info, origin)
        data = session.conn()
        with self.lock:
            self.sessions[session.id] = session
        return data

    def list(self, ip: str | None = None) -> list[dict]:
        self.reap_idle()
        with self.lock:
            if ip is None or ip == "":
                return [item.view().data() for item in self.sessions.values()]
            return [item.view().data() for item in self.sessions.values() if HostKey.matches(item.info, ip)]

    def close(self, ip: str | None = None, session_id: str | None = None) -> list[dict]:
        self.reap_idle()
        with self.lock:
            if session_id is not None and not ip:
                target = self.sessions.get(session_id)
                items = [target] if target is not None else []
            else:
                items = [
                    item for sid, item in self.sessions.items()
                    if (ip is None or HostKey.matches(item.info, ip)) and (session_id is None or sid == session_id)
                ]
        return [item.close() for item in items]

    def get(self, session_id: str) -> SshSession:
        self.reap_idle()
        with self.lock:
            if session_id not in self.sessions:
                raise KeyError(Msg.unknown_session)
            return self.sessions[session_id]

    def send(self, session_id: str, command: str, mode: ExecMode, opts: dict) -> dict:
        session = self.get(session_id)
        res = session.send(command, mode, opts)
        wait_raw = opts.get(Field.wait_ms) if isinstance(opts, dict) else None
        if (
            wait_raw is not None
            and int(wait_raw) > 0
            and mode not in (ExecMode.raw, ExecMode.signal)
            and Field.command_id in res
            and hasattr(session, "wait_command")
        ):
            return session.wait_command(str(res[Field.command_id]), int(wait_raw), store=self.artifacts)
        return res

    def output(
        self,
        session_id: str,
        command_id: str | None,
        cursor: int,
        limit: int | None = None,
        raw_output: bool = False,
        opts: dict | None = None,
    ) -> dict:
        eff_limit = GovernanceConfig.default_read_limit() if limit is None else limit
        session = self.get(session_id)
        if isinstance(session, SshSession):
            return session.output(command_id, cursor, eff_limit, raw_output=raw_output, opts=opts)
        res = session.output(command_id, cursor, eff_limit, raw_output=raw_output)
        if isinstance(opts, dict):
            filtered, was_filtered = OutputFilter.apply(
                str(res.get(Field.output, "")),
                grep=opts.get(Field.grep),
                context_lines=int(opts.get(Field.context_lines, 0) or 0),
                head=opts.get(Field.head),
                tail=opts.get(Field.tail),
            )
            if was_filtered:
                res[Field.output] = filtered
                res[Field.filtered] = True
        return res

    def status(self, session_id: str, command_id: str | None) -> dict:
        session = self.get(session_id)
        data = session.view().data()
        if command_id:
            data[Field.command] = session.cmd(command_id)
        return data

    def pick(self, ip: str, session_id: str | None) -> SshSession | None:
        self.reap_idle()
        if session_id:
            return self.get(session_id)
        with self.lock:
            for session in self.sessions.values():
                if HostKey.matches(session.info, ip) and session.probe():
                    return session
        return None

    def transfer(self, ip: str, local_path: str, remote_path: str, upload: bool,
                 session_id: str | None, opts: dict | None = None) -> dict:
        session = self.pick(ip, session_id)
        info = session.info if session else None
        if info is None and self.store.has(ip):
            info = self.store.get(ip)
        if info is not None and info.protocol == Protocol.winrm.value:
            if session and not HostKey.matches(session.info, ip):
                raise ValueError(Msg.session_mismatch)
            if session and not session.probe():
                raise RuntimeError(Msg.disconnected)
            if info is None:
                raise KeyError(Msg.no_credential)
            local = LocalPath.src(local_path) if upload else LocalPath.dst(local_path)
            link = session.link if session else None
            data = WinrmTransfer(info, link).run(local, remote_path, upload)
            data.update({
                Field.ip: info.ip,
                Field.name: info.name,
                Field.session_id: session.id if session else None,
                Field.local_path: local,
                Field.remote_path: remote_path,
            })
            return data
        if session:
            if not HostKey.matches(session.info, ip):
                raise ValueError(Msg.session_mismatch)
            if not session.probe():
                raise RuntimeError(Msg.disconnected)
            return self.transfer_session(session, local_path, remote_path, upload, opts)
        if not self.store.has(ip):
            raise KeyError(Msg.no_credential)
        return self.transfer_info(self.store.get(ip), None, local_path, remote_path, upload, opts)

    def transfer_session(self, session: SshSession, local_path: str, remote_path: str,
                         upload: bool, opts: dict | None = None) -> dict:
        return self.transfer_info(session.info, session.id, local_path, remote_path, upload, opts)

    def transfer_info(self, info: ServerInfo, session_id: str | None, local_path: str,
                      remote_path: str, upload: bool, opts: dict | None = None) -> dict:
        local_path = LocalPath.src(local_path) if upload else LocalPath.dst(local_path)
        with self.lock:
            service = self.transfers.api(info, opts)
        data = service.run(local_path, remote_path, upload)
        data.update({
            Field.ip: info.ip,
            Field.session_id: session_id,
            Field.local_path: local_path,
            Field.remote_path: remote_path,
        })
        return data
