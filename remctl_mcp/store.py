import json
import os
from pathlib import Path
from threading import RLock

from .constants import Auth, Env, Field, HostSep, Msg, Protocol, Store, Text
from .log import LogFactory
from .models import HostKey, ServerInfo


class ServerStore:
    def __init__(self, root: Path | None = None):
        env = Env.get(Env.home, Env.legacy_home)
        if root:
            self.root = root
        elif env:
            self.root = Path(env)
        else:
            self.root = Path.home() / Store.dir
        self.path = self.root / Store.servers
        self.lock = RLock()
        self.items: dict[str, ServerInfo] = {}
        self.mtime = 0
        self.log = LogFactory.setup(self.root)
        self.load()

    def load(self) -> None:
        with self.lock:
            self.root.mkdir(parents=True, exist_ok=True)
            if not self.path.exists():
                self.items = {}
                self.mtime = 0
                return
            try:
                data = json.loads(self.path.read_text(encoding=Text.encoding))
                loaded: dict[str, ServerInfo] = {}
                for raw_key, row in data.get(Field.servers, {}).items():
                    info = ServerInfo.from_data(row, key=str(raw_key))
                    loaded[info.name] = info
                self.items = loaded
                self.mtime = self.path.stat().st_mtime_ns
                self.log.info("registry loaded path=%s servers=%s", self.path, len(self.items))
            except Exception:
                self.log.exception(Msg.bad_store)

    def save(self) -> None:
        with self.lock:
            data = {Field.servers: {ip: info.data() for ip, info in self.items.items()}}
            self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding=Text.encoding)
            self.mtime = self.path.stat().st_mtime_ns
            self.log.info("registry saved path=%s servers=%s", self.path, len(self.items))

    def sync(self) -> None:
        with self.lock:
            if not self.path.exists():
                if self.mtime:
                    self.items = {}
                    self.mtime = 0
                    self.log.info("registry cleared path=%s", self.path)
                return
            mtime = self.path.stat().st_mtime_ns
            if mtime != self.mtime:
                self.load()

    def _resolve_key(self, key: str) -> str:
        if key in self.items:
            return key
        if HostSep.tag not in key:
            matches = [name for name, info in self.items.items() if info.ip == key]
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                opts = ", ".join(sorted(matches))
                raise ValueError(f"{Msg.ambiguous_ip}: {key} ({opts})")
        raise KeyError(Msg.unknown_ip)

    def reg(self, ip: str, port: int, username: str, password: str,
            protocol: str = Protocol.ssh.value, ssl: bool = False, auth: str = Auth.ntlm,
            key_path: str = "", use_agent: bool = False, tag: str = "",
            configuration_name: str = "") -> dict:
        with self.lock:
            self.sync()
            name, clean_ip, clean_tag = HostKey.split(ip, tag)
            if name in self.items:
                raise ValueError(Msg.duplicate_ip)
            self.items[name] = ServerInfo(
                ip=clean_ip, port=port, username=username, password=password,
                protocol=protocol, ssl=ssl, auth=auth,
                key_path=key_path, use_agent=use_agent,
                configuration_name=configuration_name, tag=clean_tag, name=name,
            )
            self.save()
            return self.items[name].public()

    def upd(self, old_ip: str, ip: str, port: int, username: str, password: str,
            protocol: str | None = None, ssl: bool | None = None, auth: str | None = None,
            key_path: str | None = None, use_agent: bool | None = None, tag: str | None = None,
            configuration_name: str | None = None) -> dict:
        with self.lock:
            self.sync()
            old_key = self._resolve_key(old_ip)
            old = self.items[old_key]
            if tag is not None:
                new_name, new_ip, new_tag = HostKey.split(ip, tag)
            elif HostSep.tag in ip:
                new_name, new_ip, new_tag = HostKey.split(ip, "")
            elif ip == old.ip:
                new_name, new_ip, new_tag = HostKey.split(ip, old.tag)
            else:
                new_name, new_ip, new_tag = HostKey.split(ip, "")
            if old_key != new_name and new_name in self.items:
                raise ValueError(Msg.duplicate_ip)
            if old_key != new_name:
                del self.items[old_key]
            self.items[new_name] = ServerInfo(
                ip=new_ip, port=port, username=username, password=password,
                protocol=old.protocol if protocol is None else protocol,
                ssl=old.ssl if ssl is None else ssl,
                auth=old.auth if auth is None else auth,
                key_path=old.key_path if key_path is None else key_path,
                use_agent=old.use_agent if use_agent is None else use_agent,
                configuration_name=old.configuration_name if configuration_name is None else configuration_name,
                tag=new_tag, name=new_name,
            )
            self.save()
            data = self.items[new_name].public()
            data[Field.status] = Msg.updated
            return data

    def delete(self, ip: str) -> dict:
        with self.lock:
            self.sync()
            key = self._resolve_key(ip)
            info = self.items.pop(key)
            self.save()
            return {Field.name: info.name, Field.ip: info.ip, Field.tag: info.tag, Field.status: Msg.deleted}

    def get(self, ip: str) -> ServerInfo:
        with self.lock:
            self.sync()
            return self.items[self._resolve_key(ip)]

    def has(self, ip: str) -> bool:
        with self.lock:
            self.sync()
            if ip in self.items:
                return True
            return HostSep.tag not in ip and any(info.ip == ip for info in self.items.values())

    def list(self, protocol: str | None = None, tag: str | None = None) -> list[dict]:
        with self.lock:
            self.sync()
            rows = []
            for item in self.items.values():
                if protocol and item.protocol != protocol:
                    continue
                if tag is not None and tag != "" and item.tag != tag:
                    continue
                rows.append(item.public())
            return rows

    def upsert(self, ip: str, port: int, username: str, password: str = "",
               protocol: str = Protocol.ssh.value, ssl: bool = False, auth: str = Auth.ntlm,
               key_path: str = "", use_agent: bool = False, tag: str = "",
               rename_from: str | None = None, configuration_name: str | None = None) -> dict:
        with self.lock:
            self.sync()
            name, _, _ = HostKey.split(ip, tag)
            if rename_from:
                return self.upd(
                    rename_from, ip, port, username, password,
                    protocol=protocol, ssl=ssl, auth=auth,
                    key_path=key_path, use_agent=use_agent, tag=tag,
                    configuration_name=configuration_name,
                )
            if name in self.items:
                return self.upd(
                    name, ip, port, username, password,
                    protocol=protocol, ssl=ssl, auth=auth,
                    key_path=key_path, use_agent=use_agent, tag=tag,
                    configuration_name=configuration_name,
                )
            return self.reg(
                ip, port, username, password,
                protocol=protocol, ssl=ssl, auth=auth,
                key_path=key_path, use_agent=use_agent, tag=tag,
                configuration_name=configuration_name or "",
            )
