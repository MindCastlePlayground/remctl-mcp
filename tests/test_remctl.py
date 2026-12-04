import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from remctl_mcp.constants import (
    CommandStatus,
    Env,
    ExecMode,
    Field,
    JsonKey,
    Meta,
    Msg,
    Origin,
    Protocol,
    RpcError,
    RpcMethod,
    RpcValue,
    SessionStatus,
    Store,
    Text,
    Tool,
)
from remctl_mcp.governance import OutputRingBuffer, OutputSanitizer
from remctl_mcp.models import CommandInfo, ServerInfo
from remctl_mcp.rpc import McpServer
from remctl_mcp.session import SessionManager, SshSession
from remctl_mcp.store import ServerStore
from remctl_mcp.tools import ToolCatalog, ToolFacade, ToolFactory, ToolService
from remctl_mcp.winrm import WinrmSession


class HybridHostNamingTest(unittest.TestCase):
    def test_register_multiple_tags_and_lookup_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ServerStore(Path(tmp))
            first = store.reg("10.0.0.8", 22, "root", "pw1", tag="root")
            second = store.reg("10.0.0.8#app", 2222, "app", "pw2")
            self.assertEqual(first[Field.name], "10.0.0.8#root")
            self.assertEqual(first[Field.tag], "root")
            self.assertEqual(second[Field.name], "10.0.0.8#app")
            self.assertEqual(second[Field.ip], "10.0.0.8")
            self.assertEqual(second[Field.tag], "app")
            # Exact match on hybrid keys
            self.assertEqual(store.get("10.0.0.8#root").username, "root")
            self.assertEqual(store.get("10.0.0.8#app").port, 2222)
            # Ambiguous bare IP raises ValueError listing available keys
            with self.assertRaises(ValueError) as ctx:
                store.get("10.0.0.8")
            self.assertIn("10.0.0.8#app", str(ctx.exception))
            self.assertIn("10.0.0.8#root", str(ctx.exception))
            # Delete one -> bare IP now resolves uniquely to remaining tagged host
            store.delete("10.0.0.8#root")
            resolved = store.get("10.0.0.8")
            self.assertEqual(resolved.name, "10.0.0.8#app")

    def test_legacy_servers_json_loads_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / Store.servers).write_text(json.dumps({
                Field.servers: {
                    "192.168.1.5": {
                        Field.ip: "192.168.1.5",
                        Field.port: 22,
                        Field.username: "ops",
                        Field.password: "pw",
                    }
                }
            }), encoding=Text.encoding)
            store = ServerStore(root)
            info = store.get("192.168.1.5")
            self.assertEqual(info.name, "192.168.1.5")
            self.assertEqual(info.tag, "")
            pub = info.public()
            self.assertEqual(pub[Field.name], "192.168.1.5")
            self.assertEqual(pub[Field.tag], "")

    def test_session_view_includes_name_and_tag(self):
        info = ServerInfo("10.0.0.8#prod-web", 22, "deploy", "pw")
        session = SshSession(info, Origin.registered)
        view = session.view().data()
        self.assertEqual(view[Field.name], "10.0.0.8#prod-web")
        self.assertEqual(view[Field.ip], "10.0.0.8")
        self.assertEqual(view[Field.tag], "prod-web")


class GovernanceTest(unittest.TestCase):
    def test_ring_buffer_caps_bytes_and_reports_truncation(self):
        buf = OutputRingBuffer(max_bytes=10)
        buf.add("12345")
        buf.add("67890")
        buf.add("abcde")  # total would be 15 > 10, oldest "12345" evicted
        self.assertEqual(buf.start_cursor, 5)
        self.assertEqual(buf.seq, 15)
        text, nxt, truncated, start = buf.read(0, 100)
        self.assertTrue(truncated)
        self.assertEqual(start, 5)
        self.assertEqual(text, "67890abcde")
        self.assertEqual(nxt, 15)
        # Reading from >= start_cursor is not truncated
        text2, nxt2, truncated2, _ = buf.read(5, 5)
        self.assertFalse(truncated2)
        self.assertEqual(text2, "67890")
        self.assertEqual(nxt2, 10)

    def test_ring_buffer_trims_single_oversized_chunk(self):
        buf = OutputRingBuffer(max_bytes=4)
        buf.add("abcdefgh")
        self.assertEqual(buf.seq, 8)
        self.assertEqual(buf.start_cursor, 4)
        text, nxt, truncated, start = buf.read(0, 100)
        self.assertTrue(truncated)
        self.assertEqual(start, 4)
        self.assertEqual(text, "efgh")
        self.assertEqual(nxt, 8)

    def test_output_sanitizer_strips_ansi_preserves_newlines_and_tabs(self):
        raw = "\x1b[31mERROR\x1b[0m\tline1\n\x1b]0;title\x07\x07ok\x1b(B"
        cleaned = OutputSanitizer.clean(raw)
        self.assertEqual(cleaned, "ERROR\tline1\nok")

    def test_ssh_output_raw_vs_sanitized(self):
        session = SshSession(ServerInfo("127.0.0.1", 22, "u", "p"), Origin.temporary)
        session.add("\x1b[32mhello\x1b[0m\n")
        sanitized = session.output(None, 0, 100, raw_output=False)
        self.assertEqual(sanitized[Field.output], "hello")
        self.assertFalse(sanitized[Field.truncated])
        self.assertEqual(sanitized[Field.buffer_start_cursor], 0)
        raw = session.output(None, 0, 100, raw_output=True)
        self.assertEqual(raw[Field.output], "\x1b[32mhello\x1b[0m\n")

    def test_idle_session_reaper_closes_expired_ssh_and_winrm(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr = SessionManager(ServerStore(Path(tmp)), idle_ttl=60.0)
            ssh_sess = SshSession(ServerInfo("10.0.0.1", 22, "u", "p"), Origin.registered)
            ssh_sess.status = SessionStatus.connected
            ssh_sess.net = Mock(alive=Mock(return_value=True))
            ssh_sess.last_seen_at = 1000.0

            win_link = Mock(alive=Mock(return_value=True))
            win_sess = WinrmSession(
                ServerInfo("10.0.0.2", 5985, "admin", "p", Protocol.winrm.value),
                Origin.registered,
                win_link,
            )
            win_sess.status = SessionStatus.connected
            win_sess.last_seen_at = 1050.0  # only 20s idle at now=1070

            mgr.sessions[ssh_sess.id] = ssh_sess
            mgr.sessions[win_sess.id] = win_sess

            reaped = mgr.reap_idle(now=1070.0)
            self.assertEqual(reaped, [ssh_sess.id])
            self.assertEqual(ssh_sess.status, SessionStatus.closed)
            self.assertEqual(ssh_sess.reason, Msg.idle_expired)
            self.assertEqual(win_sess.status, SessionStatus.connected)

            reaped2 = mgr.reap_idle(now=1120.0)
            self.assertEqual(reaped2, [win_sess.id])
            self.assertEqual(win_sess.status, SessionStatus.closed)
            self.assertEqual(win_sess.reason, Msg.idle_expired)
            mgr.shutdown()

    def test_idle_reaper_disabled_when_ttl_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr = SessionManager(ServerStore(Path(tmp)), idle_ttl=0.0)
            sess = SshSession(ServerInfo("10.0.0.1", 22, "u", "p"), Origin.registered)
            sess.status = SessionStatus.connected
            sess.last_seen_at = 1.0
            mgr.sessions[sess.id] = sess
            self.assertEqual(mgr.reap_idle(now=999999.0), [])
            self.assertEqual(sess.status, SessionStatus.connected)
            mgr.shutdown()

    def test_signal_support_sends_ctrl_c_while_command_running(self):
        class Net:
            def __init__(self):
                self.writes = []

            def alive(self):
                return True

            def write(self, text):
                self.writes.append(text)

        net = Net()
        session = SshSession(ServerInfo("127.0.0.1", 22, "u", "p"), Origin.temporary)
        session.status = SessionStatus.connected
        session.net = net
        running = CommandInfo(command_id="c1", command="sleep 60", status=CommandStatus.running)
        session.commands[running.command_id] = running

        res = session.send("SIGINT", ExecMode.signal, {})
        self.assertTrue(res[Field.ok])
        self.assertEqual(net.writes, ["\x03"])
        self.assertEqual(running.status, CommandStatus.running)

        res2 = session.send("\x04", ExecMode.raw, {})
        self.assertEqual(net.writes, ["\x03", "\x04"])
        self.assertEqual(res2[Field.status], CommandStatus.done.value)


class McpProtocolAndToolsTest(unittest.TestCase):
    def test_twelve_tools_with_annotations(self):
        tools = ToolCatalog.list()
        self.assertEqual(len(tools), 12)
        by_name = {item[JsonKey.name]: item for item in tools}
        self.assertNotIn(Tool.service_start, by_name)
        self.assertNotIn(Tool.version, by_name)
        for item in tools:
            ann = item[JsonKey.annotations]
            for key in (JsonKey.read_only, JsonKey.destructive, JsonKey.idempotent, JsonKey.open_world):
                self.assertIn(key, ann)
                self.assertIsInstance(ann[key], bool)
        self.assertTrue(by_name[Tool.host_list][JsonKey.annotations][JsonKey.read_only])
        self.assertTrue(by_name[Tool.host_upsert][JsonKey.annotations][JsonKey.idempotent])
        self.assertTrue(by_name[Tool.host_delete][JsonKey.annotations][JsonKey.destructive])
        self.assertTrue(by_name[Tool.session_open][JsonKey.annotations][JsonKey.open_world])
        self.assertFalse(by_name[Tool.file_download][JsonKey.annotations][JsonKey.destructive])

    def test_notifications_return_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = McpServer(ToolService(SessionManager(ServerStore(Path(tmp)))))
            for method in (RpcMethod.initialized, RpcMethod.cancelled, "notifications/custom"):
                res = server.handle({JsonKey.jsonrpc: RpcValue.version, JsonKey.method: method})
                self.assertIsNone(res)

    def test_resources_prompts_and_initialize_capabilities(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = McpServer(ToolService(SessionManager(ServerStore(Path(tmp)))))
            init = server.handle({
                JsonKey.jsonrpc: RpcValue.version,
                JsonKey.id: 1,
                JsonKey.method: RpcMethod.initialize,
                JsonKey.params: {JsonKey.protocol_version: "2025-06-18"},
            })
            self.assertEqual(init[JsonKey.result][JsonKey.server_info][JsonKey.name], Meta.name)
            self.assertEqual(init[JsonKey.result][JsonKey.server_info][JsonKey.version], Meta.version)
            self.assertIn(JsonKey.resources, init[JsonKey.result][JsonKey.capabilities])
            self.assertIn(JsonKey.prompts, init[JsonKey.result][JsonKey.capabilities])

            res_list = server.handle({JsonKey.jsonrpc: RpcValue.version, JsonKey.id: 2, JsonKey.method: RpcMethod.resources_list})
            self.assertEqual(res_list[JsonKey.result], {JsonKey.resources: []})

            prm_list = server.handle({JsonKey.jsonrpc: RpcValue.version, JsonKey.id: 3, JsonKey.method: RpcMethod.prompts_list})
            self.assertEqual(prm_list[JsonKey.result], {JsonKey.prompts: []})

            missing = server.handle({JsonKey.jsonrpc: RpcValue.version, JsonKey.id: 4, JsonKey.method: "no/such"})
            self.assertEqual(missing[JsonKey.error][JsonKey.code], RpcError.method_not_found)

    def test_invalid_params_return_32602(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = McpServer(ToolService(SessionManager(ServerStore(Path(tmp)))))
            # Missing required argument
            res1 = server.handle({
                JsonKey.jsonrpc: RpcValue.version,
                JsonKey.id: 1,
                JsonKey.method: RpcMethod.tools_call,
                JsonKey.params: {JsonKey.name: Tool.host_delete, JsonKey.arguments: {}},
            })
            self.assertEqual(res1[JsonKey.error][JsonKey.code], RpcError.invalid_params)
            # Wrong type (string for integer port)
            res2 = server.handle({
                JsonKey.jsonrpc: RpcValue.version,
                JsonKey.id: 2,
                JsonKey.method: RpcMethod.tools_call,
                JsonKey.params: {
                    JsonKey.name: Tool.host_upsert,
                    JsonKey.arguments: {Field.ip: "10.0.0.1", Field.username: "u", Field.port: "22"},
                },
            })
            self.assertEqual(res2[JsonKey.error][JsonKey.code], RpcError.invalid_params)

    def test_host_upsert_filter_and_delete_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = ToolService(SessionManager(ServerStore(Path(tmp))))
            # Upsert create SSH + WinRM
            r1 = service.call(Tool.host_upsert, {
                Field.ip: "10.0.0.8",
                Field.tag: "web",
                Field.username: "ops",
                Field.password: "p1",
            })
            self.assertFalse(r1[JsonKey.is_error])
            self.assertEqual(r1[JsonKey.structured][Field.name], "10.0.0.8#web")
            self.assertEqual(r1[JsonKey.structured][Field.port], 22)

            # Idempotent update
            r2 = service.call(Tool.host_upsert, {
                Field.ip: "10.0.0.8#web",
                Field.port: 2222,
                Field.username: "ops",
                Field.password: "p2",
            })
            self.assertFalse(r2[JsonKey.is_error])
            self.assertEqual(r2[JsonKey.structured][Field.port], 2222)

            # WinRM default port with ssl=True -> 5986
            r3 = service.call(Tool.host_upsert, {
                Field.ip: "10.0.0.9",
                Field.tag: "win",
                Field.username: "Admin",
                Field.password: "p3",
                Field.protocol: Protocol.winrm.value,
                Field.ssl: True,
            })
            self.assertFalse(r3[JsonKey.is_error])
            self.assertEqual(r3[JsonKey.structured][Field.port], 5986)

            # Filter host list by protocol and tag
            ssh_only = service.call(Tool.host_list, {Field.protocol: Protocol.ssh.value})
            self.assertEqual(len(ssh_only[JsonKey.structured][Field.servers]), 1)
            win_only = service.call(Tool.host_list, {Field.tag: "win"})
            self.assertEqual(len(win_only[JsonKey.structured][Field.servers]), 1)

            # Delete host
            d = service.call(Tool.host_delete, {Field.host: "10.0.0.8#web"})
            self.assertFalse(d[JsonKey.is_error])
            self.assertEqual(d[JsonKey.structured][Field.status], Msg.deleted)

    def test_host_upsert_with_commands_passthrough(self):
        class FakeDriver:
            instances = []

            def __init__(self, info):
                self.info = info
                self.opened = 0
                self.closed = 0
                self.calls = []
                FakeDriver.instances.append(self)

            def open_conn(self):
                self.opened += 1

            def exec(self, target, timeout=None):
                self.calls.append(target)
                if target == "uname -a":
                    return "\x1b[32mLinux host\x1b[0m\n", "", 0
                if "docker exec" in target:
                    return "uid=0(root)\n", "", 0
                return "", "not found", 127

            def close(self):
                self.closed += 1

        with tempfile.TemporaryDirectory() as tmp, patch("remctl_mcp.session.AsyncSshDriver", FakeDriver):
            service = ToolService(SessionManager(ServerStore(Path(tmp))))
            res = service.call(Tool.host_upsert, {
                Field.ip: "10.0.0.10",
                Field.tag: "node1",
                Field.username: "ops",
                Field.password: "pw",
                Field.commands: [
                    "uname -a",
                    {Field.command: "id", Field.mode: ExecMode.docker.value, Field.container: "web"},
                    "bad_cmd",
                ],
            })
            self.assertFalse(res[JsonKey.is_error])
            body = res[JsonKey.structured]
            self.assertEqual(body[Field.name], "10.0.0.10#node1")
            self.assertFalse(body[Field.ok])
            self.assertEqual(len(body[Field.results]), 3)
            self.assertEqual(body[Field.results][0][Field.output], "Linux host\n")
            self.assertTrue(body[Field.results][0][Field.ok])
            self.assertEqual(body[Field.results][1][Field.mode], ExecMode.docker.value)
            self.assertTrue(body[Field.results][1][Field.ok])
            self.assertEqual(body[Field.results][2][Field.exit_code], 127)
            self.assertFalse(body[Field.results][2][Field.ok])
            # Reused single SSH connection for all commands
            self.assertEqual(len(FakeDriver.instances), 1)
            self.assertEqual(FakeDriver.instances[0].opened, 1)
            self.assertEqual(FakeDriver.instances[0].closed, 1)
            self.assertEqual(len(FakeDriver.instances[0].calls), 3)

    def test_host_upsert_commands_stop_on_error_and_validation(self):
        class FakeDriver:
            def __init__(self, info):
                self.calls = []

            def open_conn(self):
                pass

            def exec(self, target, timeout=None):
                self.calls.append(target)
                if target == "fail":
                    return "", "boom", 1
                return "ok", "", 0

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as tmp, patch("remctl_mcp.session.AsyncSshDriver", FakeDriver):
            store = ServerStore(Path(tmp))
            service = ToolService(SessionManager(store))
            # Invalid commands fail fast before persisting host
            bad = service.call(Tool.host_upsert, {
                Field.ip: "10.0.0.11",
                Field.username: "ops",
                Field.commands: [""],
            })
            self.assertTrue(bad[JsonKey.is_error])
            self.assertFalse(store.has("10.0.0.11"))

            # stop_on_error=True stops after first failing command
            res = service.call(Tool.host_upsert, {
                Field.ip: "10.0.0.11",
                Field.username: "ops",
                Field.commands: ["ok1", "fail", "never_run"],
                Field.stop_on_error: True,
            })
            self.assertFalse(res[JsonKey.is_error])
            body = res[JsonKey.structured]
            self.assertFalse(body[Field.ok])
            self.assertEqual([r[Field.command] for r in body[Field.results]], ["ok1", "fail"])

    def test_env_fallback_and_default_home_and_factory(self):
        old_new = os.environ.pop(Env.home, None)
        old_leg = os.environ.pop(Env.legacy_home, None)
        old_daemon = os.environ.pop(Env.daemon, None)
        try:
            os.environ[Env.legacy_home] = "/tmp/legacy-remctl-test"
            self.assertEqual(Env.get(Env.home, Env.legacy_home), "/tmp/legacy-remctl-test")
            os.environ[Env.home] = "/tmp/primary-remctl-test"
            self.assertEqual(Env.get(Env.home, Env.legacy_home), "/tmp/primary-remctl-test")
            os.environ.pop(Env.home)
            os.environ.pop(Env.legacy_home)
            with tempfile.TemporaryDirectory() as tmp:
                # Default factory is in-process ToolService
                os.environ[Env.home] = tmp
                self.assertIsInstance(ToolFactory.make(), ToolService)
                os.environ[Env.daemon] = "1"
                self.assertIsInstance(ToolFactory.make(), ToolFacade)
        finally:
            for k, v in ((Env.home, old_new), (Env.legacy_home, old_leg), (Env.daemon, old_daemon)):
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
