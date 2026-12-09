from dataclasses import dataclass, field
from time import time

from .constants import Auth, CommandStatus, Field, HostSep, Origin, Protocol, SessionStatus


class HostKey:
    @staticmethod
    def split(raw_ip: str, tag: str = "") -> tuple[str, str, str]:
        raw = str(raw_ip).strip()
        explicit = (tag or "").strip()
        if HostSep.tag in raw:
            ip_part, inline_tag = raw.split(HostSep.tag, 1)
            ip_part = ip_part.strip()
            final_tag = explicit or inline_tag.strip()
        else:
            ip_part = raw
            final_tag = explicit
        name = f"{ip_part}{HostSep.tag}{final_tag}" if final_tag else ip_part
        return name, ip_part, final_tag

    @staticmethod
    def matches(info: "ServerInfo", key: str) -> bool:
        if info.name == key:
            return True
        return HostSep.tag not in key and info.ip == key


@dataclass
class ServerInfo:
    ip: str
    port: int
    username: str
    password: str
    protocol: str = Protocol.ssh.value
    ssl: bool = False
    auth: str = Auth.ntlm
    key_path: str = ""
    use_agent: bool = False
    configuration_name: str = ""
    tag: str = ""
    name: str = ""

    def __post_init__(self) -> None:
        canonical, clean_ip, clean_tag = HostKey.split(self.ip, self.tag)
        self.ip = clean_ip
        self.tag = clean_tag
        if not self.name:
            self.name = canonical

    def data(self) -> dict:
        row = {
            Field.name: self.name,
            Field.ip: self.ip,
            Field.tag: self.tag,
            Field.port: self.port,
            Field.username: self.username,
            Field.password: self.password,
            Field.protocol: self.protocol,
            Field.ssl: self.ssl,
            Field.auth: self.auth,
        }
        if self.key_path:
            row[Field.key_path] = self.key_path
        if self.use_agent:
            row[Field.use_agent] = self.use_agent
        if self.configuration_name:
            row[Field.configuration_name] = self.configuration_name
        return row

    def public(self) -> dict:
        row = {
            Field.name: self.name,
            Field.ip: self.ip,
            Field.tag: self.tag,
            Field.port: self.port,
            Field.username: self.username,
            Field.registered: True,
            Field.protocol: self.protocol,
            Field.ssl: self.ssl,
            Field.auth: self.auth,
        }
        if self.key_path:
            row[Field.key_path] = self.key_path
        if self.use_agent:
            row[Field.use_agent] = self.use_agent
        if self.configuration_name:
            row[Field.configuration_name] = self.configuration_name
        return row

    @classmethod
    def from_data(cls, data: dict, key: str | None = None) -> "ServerInfo":
        raw_ip = str(data[Field.ip])
        tag = str(data.get(Field.tag, ""))
        name = str(data.get(Field.name, ""))
        if not tag and not name and key and HostSep.tag in key:
            name, _, tag = HostKey.split(key)
        return cls(
            ip=raw_ip,
            port=int(data[Field.port]),
            username=str(data[Field.username]),
            password=str(data.get(Field.password, "")),
            protocol=str(data.get(Field.protocol, Protocol.ssh.value)),
            ssl=bool(data.get(Field.ssl, False)),
            auth=str(data.get(Field.auth, Auth.ntlm)),
            key_path=str(data.get(Field.key_path, "")),
            use_agent=bool(data.get(Field.use_agent, False)),
            configuration_name=str(data.get(Field.configuration_name, "")),
            tag=tag,
            name=name,
        )


@dataclass
class OutputChunk:
    seq: int
    text: str
    start: int = 0
    at: float = field(default_factory=time)

    def data(self) -> dict:
        return {
            Field.cursor: self.seq,
            Field.output: self.text,
            Field.last_seen_at: self.at,
        }


@dataclass
class CommandInfo:
    command_id: str
    command: str
    sent: str = ""
    status: CommandStatus = CommandStatus.queued
    start_seq: int = 0
    end_seq: int | None = None
    exit_code: int | None = None
    started_at: float = field(default_factory=time)
    ended_at: float | None = None
    reason: str = ""

    def data(self) -> dict:
        return {
            Field.command_id: self.command_id,
            Field.command: self.command,
            Field.status: self.status.value,
            Field.started_at: self.started_at,
            Field.ended_at: self.ended_at,
            Field.exit_code: self.exit_code,
            Field.done: self.status in (CommandStatus.done, CommandStatus.failed),
            Field.reason: self.reason,
        }


@dataclass
class SessionView:
    session_id: str
    ip: str
    port: int
    username: str
    origin: Origin
    status: SessionStatus
    reason: str
    started_at: float
    last_seen_at: float
    protocol: str = Protocol.ssh.value
    name: str = ""
    tag: str = ""

    def __post_init__(self) -> None:
        if not self.name:
            self.name = f"{self.ip}{HostSep.tag}{self.tag}" if self.tag else self.ip

    def data(self) -> dict:
        return {
            Field.session_id: self.session_id,
            Field.name: self.name,
            Field.ip: self.ip,
            Field.tag: self.tag,
            Field.port: self.port,
            Field.username: self.username,
            Field.origin: self.origin.value,
            Field.status: self.status.value,
            Field.reason: self.reason,
            Field.started_at: self.started_at,
            Field.last_seen_at: self.last_seen_at,
            Field.protocol: self.protocol,
        }
