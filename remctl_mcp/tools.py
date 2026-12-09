import json
from pathlib import Path

from .constants import (
    Auth,
    Default,
    Env,
    ExecMode,
    Field,
    JsonKey,
    Msg,
    OutputConst,
    Protocol,
    RpcValue,
    ServiceEntry,
    ServiceFile,
    ServiceName,
    Tool,
    ToolDesc,
)
from .log import LogFactory
from .service_client import ToolClient
from .service_host import ServiceHost, ServiceSpec
from .session import SessionManager
from .store import ServerStore
from .transfer_constants import TransferOption


class Schemas:
    @staticmethod
    def obj(props: dict, req: list[str]) -> dict:
        return {
            JsonKey.type: RpcValue.object,
            JsonKey.properties: props,
            JsonKey.required: req,
            JsonKey.additional: False,
        }

    @staticmethod
    def text(desc: str = "") -> dict:
        data = {JsonKey.type: RpcValue.string}
        if desc:
            data[JsonKey.description] = desc
        return data

    @staticmethod
    def integer(default: int | None = None) -> dict:
        data = {JsonKey.type: RpcValue.integer}
        if default is not None:
            data[JsonKey.default] = default
        return data

    @staticmethod
    def array(item: dict) -> dict:
        return {JsonKey.type: RpcValue.array, JsonKey.items: item}

    @staticmethod
    def one_of(options: list[dict]) -> dict:
        return {JsonKey.one_of: options}

    @staticmethod
    def mode() -> dict:
        return {JsonKey.type: RpcValue.string, JsonKey.enum: [item.value for item in ExecMode]}

    @staticmethod
    def flag(default: bool = False) -> dict:
        return {JsonKey.type: RpcValue.boolean, JsonKey.default: default}

    @staticmethod
    def choice(values: tuple[str, ...] | list[str], default: str | None = None) -> dict:
        data = {JsonKey.type: RpcValue.string, JsonKey.enum: list(values)}
        if default is not None:
            data[JsonKey.default] = default
        return data

    @staticmethod
    def hints(*, read_only: bool = False, destructive: bool = False,
              idempotent: bool = False, open_world: bool = False) -> dict:
        return {
            JsonKey.read_only: read_only,
            JsonKey.destructive: destructive,
            JsonKey.idempotent: idempotent,
            JsonKey.open_world: open_world,
        }


class ToolCatalog:
    _cache: list[dict] | None = None
    _schemas: dict[str, dict] | None = None

    @staticmethod
    def item(name: str, desc: str, schema: dict, annotations: dict) -> dict:
        return {
            JsonKey.name: name,
            JsonKey.description: desc,
            JsonKey.input_schema: schema,
            JsonKey.annotations: annotations,
        }

    @classmethod
    def list(cls) -> list[dict]:
        if cls._cache is not None:
            return cls._cache
        text = Schemas.text
        integer = Schemas.integer
        flag = Schemas.flag
        choice = Schemas.choice
        hints = Schemas.hints
        protos = (Protocol.ssh.value, Protocol.winrm.value)
        verify_opt = {JsonKey.type: RpcValue.string, JsonKey.enum: [TransferOption.auto, TransferOption.readback]}
        send_item = Schemas.obj({
            Field.session_id: text(),
            Field.input: text(),
            Field.mode: Schemas.mode(),
            Field.container: text(),
            Field.namespace: text(),
            Field.pod: text(),
            Field.shell: text(),
            Field.wait_ms: integer(0),
            Field.elevate: flag(False),
            Field.elevate_user: text("Optional WinRM elevated account (default host username, or SYSTEM)."),
            Field.elevate_password: text("Optional WinRM elevated account password."),
        }, [Field.session_id, Field.input])
        upsert_cmd_item = Schemas.one_of([
            text("Command string to execute on host."),
            Schemas.obj({
                Field.command: text("Command string to execute."),
                Field.mode: Schemas.mode(),
                Field.container: text(),
                Field.namespace: text(),
                Field.pod: text(),
                Field.shell: text(),
                Field.raw_output: flag(False),
                Field.grep: text("Regex or substring filter."),
                Field.context_lines: integer(0),
                Field.head: integer(),
                Field.tail: integer(),
                Field.max_chars: integer(),
                Field.timeout: integer(),
                Field.elevate: flag(False),
                Field.elevate_user: text("Optional WinRM elevated account."),
                Field.elevate_password: text("Optional WinRM elevated account password."),
            }, [Field.command]),
        ])
        cls._cache = [
            cls.item(
                Tool.host_upsert,
                ToolDesc.host_upsert,
                Schemas.obj({
                    Field.ip: text("IP or <ip>#<tag>."),
                    Field.tag: text("Optional host tag/alias."),
                    Field.port: integer(),
                    Field.username: text(),
                    Field.password: text(),
                    Field.key_path: text("SSH private key path."),
                    Field.use_agent: flag(False),
                    Field.protocol: choice(protos, Protocol.ssh.value),
                    Field.ssl: flag(False),
                    Field.auth: choice(Auth.values, Auth.ntlm),
                    Field.configuration_name: text("Optional WinRM PSSessionConfiguration name (e.g. RunAs/JEA endpoint)."),
                    Field.rename_from: text("Existing ip or ip#tag to rename."),
                    Field.commands: Schemas.array(upsert_cmd_item),
                    Field.stop_on_error: flag(False),
                    Field.raw_output: flag(False),
                    Field.grep: text("Regex or substring filter for command outputs."),
                    Field.context_lines: integer(0),
                    Field.head: integer(),
                    Field.tail: integer(),
                    Field.max_chars: integer(),
                    Field.timeout: integer(),
                    Field.elevate: flag(False),
                    Field.elevate_user: text("Optional WinRM elevated account."),
                    Field.elevate_password: text("Optional WinRM elevated account password."),
                }, [Field.ip, Field.username]),
                hints(destructive=False, idempotent=True, open_world=True),
            ),
            cls.item(
                Tool.host_delete,
                ToolDesc.host_delete,
                Schemas.obj({Field.host: text("ip or ip#tag.")}, [Field.host]),
                hints(destructive=True),
            ),
            cls.item(
                Tool.host_list,
                ToolDesc.host_list,
                Schemas.obj({
                    Field.protocol: choice(protos),
                    Field.tag: text(),
                }, []),
                hints(read_only=True, idempotent=True),
            ),
            cls.item(
                Tool.session_open,
                ToolDesc.session_open,
                Schemas.obj({Field.host: text("ip or ip#tag.")}, [Field.host]),
                hints(open_world=True),
            ),
            cls.item(
                Tool.session_send,
                ToolDesc.session_send,
                send_item,
                hints(destructive=True, open_world=True),
            ),
            cls.item(
                Tool.session_send_many,
                ToolDesc.session_send_many,
                Schemas.obj({Field.items: Schemas.array(send_item)}, [Field.items]),
                hints(destructive=True, open_world=True),
            ),
            cls.item(
                Tool.session_read,
                ToolDesc.session_read,
                Schemas.obj({
                    Field.session_id: text(),
                    Field.command_id: text(),
                    Field.cursor: integer(0),
                    Field.limit: integer(),
                    Field.raw_output: flag(False),
                    Field.grep: text("Regex or substring filter."),
                    Field.context_lines: integer(0),
                    Field.head: integer(),
                    Field.tail: integer(),
                }, [Field.session_id]),
                hints(read_only=True, idempotent=True),
            ),
            cls.item(
                Tool.session_info,
                ToolDesc.session_info,
                Schemas.obj({
                    Field.session_id: text(),
                    Field.command_id: text(),
                    Field.host: text("ip or ip#tag."),
                }, []),
                hints(read_only=True, idempotent=True),
            ),
            cls.item(
                Tool.session_close,
                ToolDesc.session_close,
                Schemas.obj({
                    Field.session_id: text(),
                    Field.host: text("ip or ip#tag."),
                }, []),
                hints(destructive=True, idempotent=True),
            ),
            cls.item(
                Tool.exec,
                ToolDesc.exec,
                Schemas.obj({
                    Field.host: text("Registered ip or ip#tag."),
                    Field.ip: text("Inline host IP."),
                    Field.port: integer(),
                    Field.username: text(),
                    Field.password: text(),
                    Field.key_path: text(),
                    Field.use_agent: flag(False),
                    Field.protocol: choice(protos, Protocol.ssh.value),
                    Field.ssl: flag(False),
                    Field.auth: choice(Auth.values, Auth.ntlm),
                    Field.configuration_name: text("Optional WinRM PSSessionConfiguration name (e.g. RunAs/JEA endpoint)."),
                    Field.command: text("Single command to execute."),
                    Field.commands: Schemas.array(upsert_cmd_item),
                    Field.stop_on_error: flag(False),
                    Field.mode: Schemas.mode(),
                    Field.container: text(),
                    Field.namespace: text(),
                    Field.pod: text(),
                    Field.shell: text(),
                    Field.raw_output: flag(False),
                    Field.grep: text("Regex or substring filter."),
                    Field.context_lines: integer(0),
                    Field.head: integer(),
                    Field.tail: integer(),
                    Field.max_chars: integer(),
                    Field.timeout: integer(),
                    Field.elevate: flag(False),
                    Field.elevate_user: text("Optional WinRM elevated account (default host username, or SYSTEM)."),
                    Field.elevate_password: text("Optional WinRM elevated account password."),
                }, []),
                hints(destructive=True, open_world=True),
            ),
            cls.item(
                Tool.file_upload,
                ToolDesc.file_upload,
                Schemas.obj({
                    Field.host: text("ip or ip#tag."),
                    Field.local_path: text(),
                    Field.remote_path: text(),
                    Field.session_id: text(),
                    TransferOption.workers: integer(32),
                    TransferOption.block_size: integer(131072),
                    TransferOption.verify: verify_opt,
                }, [Field.host, Field.local_path, Field.remote_path]),
                hints(destructive=True, open_world=True),
            ),
            cls.item(
                Tool.file_download,
                ToolDesc.file_download,
                Schemas.obj({
                    Field.host: text("ip or ip#tag."),
                    Field.remote_path: text(),
                    Field.local_path: text(),
                    Field.session_id: text(),
                    TransferOption.workers: integer(32),
                    TransferOption.block_size: integer(131072),
                    TransferOption.verify: verify_opt,
                }, [Field.host, Field.remote_path, Field.local_path]),
                hints(destructive=False, idempotent=True, open_world=True),
            ),
        ]
        cls._schemas = {item[JsonKey.name]: item[JsonKey.input_schema] for item in cls._cache}
        return cls._cache

    @classmethod
    def schema(cls, name: str) -> dict | None:
        if cls._schemas is None:
            cls.list()
        assert cls._schemas is not None
        return cls._schemas.get(name)


class ToolResult:
    @classmethod
    def _compact(cls, obj):
        if isinstance(obj, list):
            return [cls._compact(item) for item in obj]
        if isinstance(obj, dict):
            out = {}
            for key, val in obj.items():
                if key in OutputConst.compact_omit_empty and val == "":
                    continue
                out[key] = cls._compact(val)
            return out
        return obj

    @classmethod
    def make(cls, data: dict | list, is_error: bool) -> dict:
        compact = cls._compact(data)
        text = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
        return {
            JsonKey.content: [{JsonKey.type: RpcValue.text, JsonKey.text: text}],
            JsonKey.structured: data if isinstance(data, dict) else {JsonKey.items: data},
            JsonKey.is_error: is_error,
        }


class ToolService:
    def __init__(self, manager: SessionManager):
        self.manager = manager
        self.host = ServiceHost(ServiceSpec(
            ServiceName.tool,
            Path(__file__).resolve().with_name(ServiceFile.tool),
            ServiceEntry.tool,
        ))
        self.log = LogFactory.get()

    def call(self, name: str, args: dict) -> dict:
        try:
            self.log.info("tool call start name=%s", name)
            data = self.route(name, args or {})
            self.log.info("tool call ok name=%s", name)
            return self.result(data, False)
        except Exception as exc:
            self.log.exception("tool call failed name=%s", name)
            return self.result({Field.reason: str(exc)}, True)

    def route(self, name: str, args: dict) -> dict | list:
        if name == Tool.service_start:
            return {Field.status: Msg.ok}
        if name == Tool.version:
            return self.host.info()
        return self.host.api(self.manager).route(name, args)

    def result(self, data: dict | list, is_error: bool) -> dict:
        return ToolResult.make(data, is_error)

    def list_resources(self) -> list[dict]:
        return self.manager.artifacts.list_uris()

    def read_resource(self, uri: str) -> dict:
        from urllib.parse import parse_qs, urlsplit
        parsed = urlsplit(uri)
        base_uri = f"{parsed.scheme}://{parsed.netloc}{parsed.path}" if parsed.scheme else uri
        qs = parse_qs(parsed.query)
        start_line = int(qs["start_line"][0]) if "start_line" in qs else 1
        limit_lines = int(qs["limit_lines"][0]) if "limit_lines" in qs else 120
        tail = int(qs["tail"][0]) if "tail" in qs else None
        grep = qs["grep"][0] if "grep" in qs else None
        ctx = int(qs["context_lines"][0]) if "context_lines" in qs else 0
        data = self.manager.artifacts.read(
            base_uri,
            start_line=start_line,
            limit_lines=limit_lines,
            tail=tail,
            grep=grep,
            context_lines=ctx,
        )
        return {
            JsonKey.contents: [{
                JsonKey.uri: uri,
                JsonKey.mime_type: "text/plain",
                JsonKey.text: data[Field.output],
            }]
        }


class ToolFacade:
    def __init__(self, client: ToolClient | None = None):
        self.client = client or ToolClient()
        self.log = LogFactory.get()

    def call(self, name: str, args: dict) -> dict:
        try:
            self.log.info("facade call start name=%s", name)
            if name == Tool.service_start:
                data = ToolResult.make(self.client.start(), False)
            else:
                data = self.client.call(name, args or {})
            self.log.info("facade call ok name=%s", name)
            return data
        except Exception as exc:
            self.log.exception("facade call failed name=%s", name)
            return self.result({Field.reason: str(exc)}, True)

    def result(self, data: dict | list, is_error: bool) -> dict:
        return ToolResult.make(data, is_error)

    def list_resources(self) -> list[dict]:
        return self.client.list_resources()

    def read_resource(self, uri: str) -> dict:
        return self.client.read_resource(uri)


class ToolFactory:
    @staticmethod
    def make() -> ToolService | ToolFacade:
        if (Env.get(Env.daemon) or "").strip().lower() in ("1", "true", "yes", "on"):
            return ToolFacade()
        return ToolFactory.make_local()

    @staticmethod
    def make_local() -> ToolService:
        return ToolService(SessionManager(ServerStore()))
