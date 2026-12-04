import json
import sys

from .constants import JsonKey, Meta, Msg, RpcError, RpcMethod, RpcValue, Text
from .log import LogFactory
from .tools import ToolCatalog, ToolFactory, ToolService


class StdioClosed(Exception):
    pass


class Response:
    @staticmethod
    def ok(req_id, result: dict) -> dict:
        return {JsonKey.jsonrpc: RpcValue.version, JsonKey.id: req_id, JsonKey.result: result}

    @staticmethod
    def err(req_id, code: int, message: str) -> dict:
        return {
            JsonKey.jsonrpc: RpcValue.version,
            JsonKey.id: req_id,
            JsonKey.error: {JsonKey.code: code, JsonKey.message: message},
        }


class ParamValidator:
    @staticmethod
    def check(schema: dict, args: dict) -> str | None:
        required = schema.get(JsonKey.required, [])
        for key in required:
            if key not in args or args[key] is None:
                return f"{Msg.missing}: {key}"
        props = schema.get(JsonKey.properties, {})
        for key, value in args.items():
            if key not in props or value is None:
                continue
            prop = props[key]
            expected = prop.get(JsonKey.type)
            if not ParamValidator._match_type(expected, value):
                return f"{Msg.invalid_params}: {key} must be {expected}"
            enum = prop.get(JsonKey.enum)
            if enum is not None and value not in enum:
                return f"{Msg.invalid_params}: {key} must be one of {enum}"
        return None

    @staticmethod
    def _match_type(expected: str | None, value) -> bool:
        if expected is None:
            return True
        if expected == RpcValue.string:
            return isinstance(value, str)
        if expected == RpcValue.integer:
            return isinstance(value, int) and not isinstance(value, bool)
        if expected == RpcValue.boolean:
            return isinstance(value, bool)
        if expected == RpcValue.array:
            return isinstance(value, list)
        if expected == RpcValue.object:
            return isinstance(value, dict)
        return True


class McpServer:
    def __init__(self, service: ToolService | None = None):
        self.service = service or ToolFactory.make()
        self.log = LogFactory.get()

    def handle(self, req: dict) -> dict | None:
        try:
            if not isinstance(req, dict):
                return Response.err(None, RpcError.invalid_request, Msg.invalid_request)
            is_notification = JsonKey.id not in req
            req_id = req.get(JsonKey.id)
            method = req.get(JsonKey.method)
            if not isinstance(method, str) or not method:
                return None if is_notification else Response.err(req_id, RpcError.invalid_request, Msg.invalid_request)
            self.log.info("rpc request method=%s id=%s", method, req_id)
            if is_notification or method in (RpcMethod.initialized, RpcMethod.cancelled):
                return None
            raw_params = req.get(JsonKey.params)
            if raw_params is None:
                params: dict = {}
            elif isinstance(raw_params, dict):
                params = raw_params
            else:
                return Response.err(req_id, RpcError.invalid_params, Msg.invalid_params)
            if method == RpcMethod.initialize:
                return Response.ok(req_id, self.init(params))
            if method == RpcMethod.ping:
                return Response.ok(req_id, {})
            if method == RpcMethod.tools_list:
                return Response.ok(req_id, {JsonKey.tools: ToolCatalog.list()})
            if method == RpcMethod.resources_list:
                items = self.service.list_resources() if hasattr(self.service, "list_resources") else []
                return Response.ok(req_id, {JsonKey.resources: items})
            if method == RpcMethod.resources_read:
                uri = params.get(JsonKey.uri)
                if not isinstance(uri, str) or not uri.strip():
                    return Response.err(req_id, RpcError.invalid_params, f"{Msg.missing}: {JsonKey.uri}")
                if not hasattr(self.service, "read_resource"):
                    return Response.err(req_id, RpcError.method_not_found, str(method))
                try:
                    return Response.ok(req_id, self.service.read_resource(uri))
                except ValueError as exc:
                    return Response.err(req_id, RpcError.invalid_params, str(exc))
                except FileNotFoundError as exc:
                    return Response.err(req_id, RpcError.invalid_params, str(exc))
            if method == RpcMethod.prompts_list:
                return Response.ok(req_id, {JsonKey.prompts: []})
            if method == RpcMethod.tools_call:
                return self.call(req_id, params)
            return Response.err(req_id, RpcError.method_not_found, str(method))
        except Exception as exc:
            self.log.exception("rpc request failed")
            if isinstance(req, dict) and JsonKey.id not in req:
                return None
            req_id = req.get(JsonKey.id) if isinstance(req, dict) else None
            return Response.err(req_id, RpcError.internal, str(exc))

    def init(self, params: dict) -> dict:
        requested = params.get(JsonKey.protocol_version) if isinstance(params, dict) else None
        version = requested if isinstance(requested, str) and requested.strip() else Meta.protocol
        return {
            JsonKey.protocol_version: version,
            JsonKey.capabilities: {
                JsonKey.tools: {JsonKey.list_changed: False},
                JsonKey.resources: {JsonKey.list_changed: False},
                JsonKey.prompts: {JsonKey.list_changed: False},
            },
            JsonKey.server_info: {JsonKey.name: Meta.name, JsonKey.version: Meta.version},
        }

    def call(self, req_id, params: dict) -> dict:
        if not isinstance(params, dict):
            return Response.err(req_id, RpcError.invalid_params, Msg.invalid_params)
        name = params.get(JsonKey.name)
        if not isinstance(name, str) or not name:
            return Response.err(req_id, RpcError.invalid_params, f"{Msg.missing}: {JsonKey.name}")
        args = params.get(JsonKey.arguments)
        if args is None:
            args = {}
        elif not isinstance(args, dict):
            return Response.err(req_id, RpcError.invalid_params, f"{Msg.invalid_params}: {JsonKey.arguments}")
        schema = ToolCatalog.schema(name)
        if schema is not None:
            err = ParamValidator.check(schema, args)
            if err is not None:
                return Response.err(req_id, RpcError.invalid_params, err)
        return Response.ok(req_id, self.service.call(name, args))


class StdioApp:
    def __init__(self, server: McpServer | None = None):
        self.server = server or McpServer()
        self.log = LogFactory.get()

    def run(self) -> None:
        while True:
            try:
                line = sys.stdin.readline()
                if not line:
                    self.log.info(Msg.stdio_eof)
                    break
                line = line.strip().lstrip(Text.bom)
                if not line:
                    continue
                self.once(line)
            except StdioClosed:
                self.log.warning(Msg.stdio_closed)
                break
            except Exception:
                self.log.exception("stdio loop recovered from error")

    def once(self, line: str) -> None:
        try:
            req = json.loads(line)
            res = self.server.handle(req)
            if res is not None:
                self.write(res)
        except json.JSONDecodeError:
            self.write(Response.err(None, RpcError.parse, Msg.invalid_json))
        except StdioClosed:
            raise
        except Exception as exc:
            self.log.exception("stdio request failed")
            self.write(Response.err(None, RpcError.internal, str(exc)))

    def write(self, res: dict) -> None:
        try:
            sys.stdout.write(json.dumps(res, ensure_ascii=False, separators=(",", ":")) + "\n")
            sys.stdout.flush()
        except (BrokenPipeError, OSError) as exc:
            self.log.exception(Msg.stdio_closed)
            raise StdioClosed(str(exc)) from exc
