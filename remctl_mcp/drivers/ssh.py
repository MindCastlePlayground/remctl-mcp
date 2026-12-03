from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..constants import Limits, Msg, Text
from ..models import ServerInfo
from .base import AsyncLoop, ProtocolDriver

if TYPE_CHECKING:
    import asyncssh


class SshAuth:
    @staticmethod
    def kwargs(info: ServerInfo) -> dict[str, Any]:
        params: dict[str, Any] = {
            "host": info.ip,
            "port": info.port,
            "username": info.username,
            "known_hosts": None,
            "config": None,
            "login_timeout": Limits.connect_timeout,
            "connect_timeout": Limits.blocking_timeout,
            "keepalive_interval": Limits.keepalive,
        }
        if info.password:
            params["password"] = info.password
        key_path = (info.key_path or "").strip()
        if key_path:
            params["client_keys"] = [str(Path(key_path).expanduser())]
        elif info.use_agent:
            params["client_keys"] = None
        else:
            params["client_keys"] = []
        if info.use_agent:
            agent = os.environ.get("SSH_AUTH_SOCK")
            params["agent_path"] = agent if agent else None
        else:
            params["agent_path"] = None
        return params


class AsyncSshDriver(ProtocolDriver):
    def __init__(self, info: ServerInfo) -> None:
        self.info = info
        self.conn: asyncssh.SSHClientConnection | None = None
        self.proc: asyncssh.SSHClientProcess | None = None
        self._pump_task: asyncio.Task | None = None
        self._buf: list[str] = []
        self._buf_lock = threading.Lock()
        self._closed = False

    def open(self) -> None:
        AsyncLoop.run(self._open(), timeout=Limits.blocking_timeout + Limits.connect_timeout)

    def open_conn(self) -> None:
        AsyncLoop.run(self._open_conn(), timeout=Limits.blocking_timeout + Limits.connect_timeout)

    async def _open_conn(self) -> None:
        import asyncssh

        self._closed = False
        self.conn = await asyncssh.connect(**SshAuth.kwargs(self.info))

    async def _open(self) -> None:
        await self._open_conn()
        assert self.conn is not None
        self.proc = await self.conn.create_process(
            term_type="xterm-256color",
            term_size=(200, 50),
            encoding=Text.encoding,
            errors="replace",
        )
        self._pump_task = asyncio.create_task(self._pump())

    async def _pump(self) -> None:
        proc = self.proc
        if proc is None:
            return
        try:
            while not self._closed:
                chunk = await proc.stdout.read(Limits.recv)
                if not chunk:
                    break
                with self._buf_lock:
                    self._buf.append(chunk)
        except asyncio.CancelledError:
            return
        except Exception:
            self._closed = True
        finally:
            self._closed = True

    def alive(self) -> bool:
        if self._closed or self.conn is None or self.proc is None:
            return False
        if self.conn.is_closed():
            return False
        return self.proc.exit_status is None

    def write(self, text: str) -> None:
        if not self.alive():
            raise RuntimeError(Msg.disconnected)
        AsyncLoop.run(self._write(text), timeout=Limits.blocking_timeout)

    async def _write(self, text: str) -> None:
        if self.proc is None:
            raise RuntimeError(Msg.disconnected)
        self.proc.stdin.write(text)
        await self.proc.stdin.drain()

    def read(self) -> str:
        with self._buf_lock:
            if not self._buf:
                return Text.empty
            out = "".join(self._buf)
            self._buf.clear()
            return out

    def exec(self, command: str, timeout: float | None = None) -> tuple[str, str, int]:
        if self.conn is None or self.conn.is_closed():
            raise RuntimeError(Msg.disconnected)
        return AsyncLoop.run(self._exec(command, timeout), timeout=timeout)

    async def _exec(self, command: str, timeout: float | None = None) -> tuple[str, str, int]:
        if self.conn is None or self.conn.is_closed():
            raise RuntimeError(Msg.disconnected)
        res = await self.conn.run(
            command,
            check=False,
            timeout=timeout,
            encoding=Text.encoding,
            errors="replace",
        )
        code = int(res.exit_status) if res.exit_status is not None else -1
        return str(res.stdout or ""), str(res.stderr or ""), code

    def close(self) -> None:
        self._closed = True
        if self.conn is None and self.proc is None and self._pump_task is None:
            return
        try:
            AsyncLoop.run(self._close(), timeout=5.0)
        except Exception:
            pass
        finally:
            self._pump_task = None
            self.proc = None
            self.conn = None

    async def _close(self) -> None:
        if self._pump_task is not None and not self._pump_task.done():
            self._pump_task.cancel()
            try:
                await self._pump_task
            except BaseException:
                pass
        if self.proc is not None:
            try:
                self.proc.close()
            except Exception:
                pass
        if self.conn is not None:
            try:
                self.conn.close()
                await self.conn.wait_closed()
            except Exception:
                pass
