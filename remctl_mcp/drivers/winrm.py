from __future__ import annotations

from ..constants import Auth, Msg, WinrmDefault
from ..log import LogFactory
from ..models import ServerInfo
from .base import ProtocolDriver


class PypsrpLink(ProtocolDriver):
    def __init__(self, info: ServerInfo):
        self.info = info
        self.client = None
        self.pool = None
        self.dead = False
        self.log = LogFactory.get()

    def alive(self) -> bool:
        return self.client is not None and not self.dead

    def open(self) -> None:
        from pypsrp.client import Client

        encryption = "auto"
        if self.info.auth == Auth.basic and not self.info.ssl:
            encryption = "never"
        self.client = Client(
            self.info.ip,
            port=self.info.port,
            username=self.info.username,
            password=self.info.password,
            ssl=self.info.ssl,
            cert_validation=False,
            auth=self.info.auth,
            encryption=encryption,
            connection_timeout=WinrmDefault.connect_timeout,
            read_timeout=WinrmDefault.read_timeout,
            operation_timeout=WinrmDefault.operation_timeout,
            max_envelope_size=WinrmDefault.envelope,
        )
        self.dead = False
        self.log.info(
            "winrm open ip=%s port=%s user=%s ssl=%s config=%s",
            self.info.ip, self.info.port, self.info.username, self.info.ssl,
            self.info.configuration_name or "default",
        )

    def close(self) -> None:
        if self.pool is not None:
            try:
                self.pool.close()
            except Exception:
                self.log.exception("winrm pool close failed ip=%s", self.info.ip)
            self.pool = None
        if self.client is not None:
            try:
                self.client.close()
            except Exception:
                self.log.exception("winrm client close failed ip=%s", self.info.ip)
            self.client = None

    def ensure(self) -> None:
        if not self.alive():
            raise RuntimeError(Msg.disconnected)
        if self.pool is None:
            from pypsrp.powershell import RunspacePool

            kwargs = {}
            if self.info.configuration_name:
                kwargs["configuration_name"] = self.info.configuration_name
            self.pool = RunspacePool(self.client.wsman, **kwargs)
            self.pool.open()

    def run_ps(self, script: str) -> tuple[str, str, int]:
        from pypsrp.powershell import PowerShell

        self.ensure()
        shell = PowerShell(self.pool)
        shell.add_script(script, use_local_scope=False)
        shell.add_cmdlet("Out-String").add_parameter("Stream")
        try:
            shell.invoke()
        except Exception:
            self.dead = True
            raise
        text = "\n".join(str(item) for item in shell.output)
        err = "\n".join(str(item) for item in shell.streams.error)
        if shell.had_errors:
            return text, err, 1
        return text, err, self.exit_code()

    def exit_code(self) -> int:
        from pypsrp.powershell import PowerShell

        shell = PowerShell(self.pool)
        shell.add_script(
            "if ($null -eq $LASTEXITCODE) { 0 } else { [int]$LASTEXITCODE }",
            use_local_scope=False,
        )
        try:
            values = shell.invoke()
        except Exception:
            self.dead = True
            raise
        if not values:
            return 0
        try:
            return int(str(values[-1]).strip())
        except ValueError:
            return 0

    def run_cmd(self, command: str) -> tuple[str, str, int]:
        if not self.alive():
            raise RuntimeError(Msg.disconnected)
        try:
            out, err, code = self.client.execute_cmd(command)
        except Exception:
            self.dead = True
            raise
        return out, err, int(code)

    def copy(self, local_path: str, remote_path: str) -> str:
        if not self.alive():
            raise RuntimeError(Msg.disconnected)
        try:
            return self.client.copy(local_path, remote_path)
        except Exception:
            self.dead = True
            raise

    def fetch(self, remote_path: str, local_path: str) -> None:
        if not self.alive():
            raise RuntimeError(Msg.disconnected)
        try:
            self.client.fetch(remote_path, local_path)
        except Exception:
            self.dead = True
            raise
