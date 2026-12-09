from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed

from remctl_mcp.constants import Auth, Default, ExecMode, Field, Limits, Msg, Protocol, Tool, WinrmDefault
from remctl_mcp.models import ServerInfo
from remctl_mcp.winrm import Flags


class BatchExec:
    @staticmethod
    def one(manager, index: int, item: dict) -> dict:
        try:
            if not isinstance(item, dict):
                raise TypeError(Msg.bad_batch)
            mode = ExecMode(str(item.get(Field.mode, ExecMode.host.value)))
            inp = item.get(Field.input)
            if inp is None:
                raise KeyError(Msg.missing)
            data = manager.send(str(item[Field.session_id]), str(inp), mode, item)
            data[Field.index] = index
            data[Field.ok] = True
            return data
        except Exception as exc:
            return {
                Field.index: index,
                Field.session_id: item.get(Field.session_id) if isinstance(item, dict) else None,
                Field.input: item.get(Field.input) if isinstance(item, dict) else None,
                Field.ok: False,
                Field.status: Msg.bad_batch if not isinstance(item, dict) else Msg.remote_failed,
                Field.reason: str(exc),
            }

    @classmethod
    def run(cls, manager, items: list) -> dict:
        if not isinstance(items, list):
            raise TypeError(Msg.bad_batch)
        if len(items) > Limits.batch:
            raise ValueError(f"{Msg.batch_too_large}: {Limits.batch}")
        results: list[dict | None] = [None] * len(items)
        workers = max(1, min(len(items), Limits.batch_workers))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(cls.one, manager, index, item): index
                for index, item in enumerate(items)
            }
            for future in as_completed(futures):
                index = futures[future]
                results[index] = future.result()
        return {Field.items: [item for item in results if item is not None]}


class ToolApi:
    def __init__(self, manager):
        self.manager = manager

    @staticmethod
    def proto(args: dict, default: str = Protocol.ssh.value) -> str:
        value = str(args.get(Field.protocol, default))
        if value not in (Protocol.ssh.value, Protocol.winrm.value):
            raise ValueError(Msg.bad_protocol)
        return value

    @staticmethod
    def auth(args: dict) -> str:
        if Field.auth not in args or args.get(Field.auth) in (None, ""):
            return Auth.ntlm
        value = str(args[Field.auth])
        if value not in Auth.values:
            raise ValueError(Msg.bad_auth)
        return value

    @staticmethod
    def default_port(protocol: str, ssl: bool) -> int:
        if protocol == Protocol.winrm.value:
            return WinrmDefault.https if ssl else WinrmDefault.port
        return Default.port

    def route(self, name: str, args: dict) -> dict | list:
        if name == Tool.host_upsert:
            protocol = self.proto(args, Protocol.ssh.value)
            ssl = Flags.on(args.get(Field.ssl), False)
            port_raw = args.get(Field.port)
            port = int(port_raw) if port_raw is not None else self.default_port(protocol, ssl)
            if protocol == Protocol.winrm.value and Field.ssl not in args and port == WinrmDefault.https:
                ssl = True
            commands = args.get(Field.commands)
            if commands is not None:
                self.manager.parse_commands(commands, args)
            cfg_name = str(args[Field.configuration_name]) if Field.configuration_name in args and args[Field.configuration_name] is not None else None
            data = self.manager.upsert(
                str(args[Field.ip]),
                port,
                str(args[Field.username]),
                str(args.get(Field.password, "")),
                protocol,
                ssl,
                self.auth(args),
                str(args.get(Field.key_path, "")),
                Flags.on(args.get(Field.use_agent), False),
                str(args.get(Field.tag, "")),
                str(args[Field.rename_from]) if args.get(Field.rename_from) else None,
                cfg_name,
            )
            if commands:
                info = self.manager.store.get(data[Field.name])
                results = self.manager.once_many(info, commands, args)
                data[Field.results] = results
                data[Field.ok] = all(bool(item.get(Field.ok)) for item in results)
            return data
        if name == Tool.host_delete:
            return self.manager.delete(str(args[Field.host]))
        if name == Tool.host_list:
            protocol = self.proto(args) if args.get(Field.protocol) else None
            tag = str(args[Field.tag]) if args.get(Field.tag) else None
            return {Field.servers: self.manager.store.list(protocol=protocol, tag=tag)}
        if name == Tool.session_open:
            return self.manager.conn(str(args[Field.host]))
        if name == Tool.session_send:
            mode = ExecMode(str(args.get(Field.mode, ExecMode.host.value)))
            inp = args.get(Field.input)
            if inp is None:
                raise KeyError(Msg.missing)
            return self.manager.send(str(args[Field.session_id]), str(inp), mode, args)
        if name == Tool.session_send_many:
            return BatchExec.run(self.manager, args[Field.items])
        if name == Tool.session_read:
            limit_raw = args.get(Field.limit)
            return self.manager.output(
                str(args[Field.session_id]),
                args.get(Field.command_id),
                int(args.get(Field.cursor, 0)),
                int(limit_raw) if limit_raw is not None else None,
                Flags.on(args.get(Field.raw_output), False),
                args,
            )
        if name == Tool.session_info:
            sid = args.get(Field.session_id)
            if sid:
                return self.manager.status(str(sid), args.get(Field.command_id))
            host = args.get(Field.host)
            return {Field.sessions: self.manager.list(str(host) if host else None)}
        if name == Tool.session_close:
            sid = args.get(Field.session_id)
            host = args.get(Field.host)
            if not sid and not host:
                raise ValueError(f"{Msg.missing}: {Field.session_id} or {Field.host}")
            return {Field.sessions: self.manager.close(str(host) if host else None, str(sid) if sid else None)}
        if name == Tool.exec:
            commands = args.get(Field.commands)
            command_raw = args.get(Field.command)
            if commands is None and not command_raw:
                raise ValueError(f"{Msg.missing}: {Field.command} or {Field.commands}")
            host = args.get(Field.host)
            if host:
                info = self.manager.store.get(str(host))
                if commands is not None:
                    results = self.manager.once_many(info, commands, args)
                    return {
                        Field.name: info.name,
                        Field.ip: info.ip,
                        Field.results: results,
                        Field.ok: all(bool(item.get(Field.ok)) for item in results),
                    }
                mode = ExecMode(str(args.get(Field.mode, ExecMode.host.value)))
                return self.manager.once_info(info, str(command_raw), mode, args)
            if not args.get(Field.ip) or not args.get(Field.username):
                raise ValueError(f"{Msg.missing}: {Field.host} or ({Field.ip}, {Field.username})")
            protocol = self.proto(args, Protocol.ssh.value)
            ssl = Flags.on(args.get(Field.ssl), False)
            port_raw = args.get(Field.port)
            port = int(port_raw) if port_raw is not None else self.default_port(protocol, ssl)
            if commands is not None:
                info = ServerInfo(
                    ip=str(args[Field.ip]),
                    port=port,
                    username=str(args[Field.username]),
                    password=str(args.get(Field.password, "")),
                    protocol=protocol,
                    ssl=ssl,
                    auth=self.auth(args),
                    key_path=str(args.get(Field.key_path, "")),
                    use_agent=Flags.on(args.get(Field.use_agent), False),
                    configuration_name=str(args.get(Field.configuration_name, "")),
                )
                results = self.manager.once_many(info, commands, args)
                return {
                    Field.name: info.name,
                    Field.ip: info.ip,
                    Field.results: results,
                    Field.ok: all(bool(item.get(Field.ok)) for item in results),
                }
            mode = ExecMode(str(args.get(Field.mode, ExecMode.host.value)))
            return self.manager.once(
                str(args[Field.ip]),
                port,
                str(args[Field.username]),
                str(args.get(Field.password, "")),
                str(command_raw),
                mode,
                args,
            )
        if name == Tool.file_upload:
            return self.manager.transfer(
                str(args[Field.host]),
                str(args[Field.local_path]),
                str(args[Field.remote_path]),
                True,
                args.get(Field.session_id),
                args,
            )
        if name == Tool.file_download:
            return self.manager.transfer(
                str(args[Field.host]),
                str(args[Field.local_path]),
                str(args[Field.remote_path]),
                False,
                args.get(Field.session_id),
                args,
            )
        raise KeyError(Msg.tool_not_found)
