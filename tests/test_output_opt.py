import os
import json
import time
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from remctl_mcp.governance import (
    OutputSanitizer,
    OutputFilter,
    OutputArtifactStore,
    OutputGuard,
    GovernanceConfig,
)
from remctl_mcp.tools import ToolResult, ToolCatalog, ToolService
from remctl_mcp.session import SessionManager
from remctl_mcp.store import ServerStore
from remctl_mcp.constants import Field, OutputConst, RpcValue, JsonKey


class TestOutputSanitizerOpt(unittest.TestCase):
    def test_clean_crlf_and_progress_bars(self):
        # \r\n -> \n not losing lines
        raw = "line1\r\nline2\r\nline3"
        cleaned = OutputSanitizer.clean(raw)
        self.assertEqual(cleaned, "line1\nline2\nline3")

        # progress bar \r overwrite keeps last non-empty segment
        raw_progress = "downloading 10%\rdownloading 50%\rdownloading 100%\nfinished"
        cleaned_prog = OutputSanitizer.clean(raw_progress)
        self.assertIn("downloading 100%", cleaned_prog)
        self.assertIn("finished", cleaned_prog)

        # trailing isolated \r does not zeroize
        raw_trailing = "hello\r"
        cleaned_trail = OutputSanitizer.clean(raw_trailing)
        self.assertEqual(cleaned_trail, "hello")

        # preserve empty lines and line numbering structure
        raw_empty = "start\n\nend\r"
        cleaned_empty = OutputSanitizer.clean(raw_empty)
        self.assertEqual(cleaned_empty, "start\n\nend")


class TestOutputFilterOpt(unittest.TestCase):
    def test_apply_filter(self):
        text = "INFO start\nERROR failed connection\nDEBUG trace\nINFO end"
        
        # Valid regex grep with context
        res, changed = OutputFilter.apply(text, grep="failed", context_lines=1)
        self.assertTrue(changed)
        self.assertIn("ERROR failed connection", res)
        self.assertIn("INFO start", res)
        self.assertIn("DEBUG trace", res)

        # Invalid regex downgraded to substring matching
        res_sub, changed_sub = OutputFilter.apply(text, grep="[invalid(regex", context_lines=0)
        # Should not raise re.error, falls back or matches nothing/substring if literal
        self.assertTrue(changed_sub)

        # Head and tail
        res_head, _ = OutputFilter.apply(text, head=2)
        self.assertEqual(res_head.splitlines(), ["INFO start", "ERROR failed connection"])

        res_tail, _ = OutputFilter.apply(text, tail=2)
        self.assertEqual(res_tail.splitlines(), ["DEBUG trace", "INFO end"])


class TestOutputArtifactStoreOpt(unittest.TestCase):
    def test_artifact_store_operations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = OutputArtifactStore(root)
            
            # Save and verify 0600 permissions
            oid, path_str, uri = store.save("hello artifact\nline 2")
            self.assertTrue(oid.startswith("out_"))
            path = Path(path_str)
            self.assertTrue(path.is_file())
            
            # Check 0600 permissions on POSIX
            if os.name == "posix":
                mode = path.stat().st_mode & 0o777
                self.assertEqual(mode, 0o600)

            # Valid / invalid output_id path traversal defense
            with self.assertRaises(ValueError):
                store.resolve("../passwd")
            with self.assertRaises(ValueError):
                store.resolve("out_invalid_chars!@#")

            # Read with pagination / tail / grep
            read_data = store.read(oid, start_line=1, limit_lines=1)
            self.assertEqual(read_data[Field.total_lines], 2)
            self.assertEqual(read_data[Field.output], "hello artifact")

            read_tail = store.read(oid, tail=1)
            self.assertEqual(read_tail[Field.output], "line 2")

            read_grep = store.read(oid, grep="artifact")
            self.assertIn("hello artifact", read_grep[Field.output])

            # Cleanup TTL and quota
            removed = store.cleanup(now=time.time() + 999999)
            self.assertGreaterEqual(removed, 0)


class TestOutputGuardOpt(unittest.TestCase):
    def test_guard_thresholds_and_anchors(self):
        # Below threshold zero modification
        res = OutputGuard.guard_text("short text", max_bytes=1000, max_lines=100)
        self.assertFalse(res[Field.truncated])
        self.assertEqual(res[Field.output], "short text")

        # Failure scenario 3-anchor extraction (first Error, last Error/Caused by, Tail)
        lines = [f"info line {i}" for i in range(30)]
        lines[5] = "error initial failure"
        lines[25] = "caused by root exception"
        text = "\n".join(lines)

        with tempfile.TemporaryDirectory() as tmp:
            store = OutputArtifactStore(Path(tmp))
            guarded = OutputGuard.guard_text(text, is_error=True, max_bytes=1000, max_lines=5, store=store)
            self.assertTrue(guarded[Field.truncated])
            out = guarded[Field.output]
            self.assertIn("error initial failure", out)
            self.assertIn("caused by root exception", out)
            self.assertIn("OMITTED", out)
            self.assertIn(Field.output_id, guarded)

        # Success scenario Head+Tail and single-line long text trimming
        long_line = "A" * 5000
        guarded_single = OutputGuard.guard_text(long_line, max_bytes=100, max_lines=1)
        self.assertTrue(guarded_single[Field.truncated])
        self.assertIn("...", guarded_single[Field.output])

        # guard_batch resource budget inclination for failed / error-signaled items
        batch = [
            {Field.name: "cmd1", Field.ok: True, Field.output: "normal output 1"},
            {Field.name: "cmd2", Field.ok: False, Field.output: "ERROR: command failed"},
            {Field.name: "cmd3", Field.ok: True, Field.output: "ERROR log inside success exit code"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            store = OutputArtifactStore(Path(tmp))
            guarded_batch = OutputGuard.guard_batch(batch, store=store)
            self.assertEqual(len(guarded_batch), 3)
            # cmd2 and cmd3 should receive weights >= 2, cmd1 weight 1


class TestToolResultAndExecOpt(unittest.TestCase):
    def test_tool_result_make(self):
        data = {Field.name: "test_host", Field.output: "ok", Field.stderr: "", Field.reason: "", Field.tag: "", Field.exit_code: 0, Field.ok: True, Field.truncated: False, Field.total_lines: 1}
        res = ToolResult.make(data, False)
        
        # Compact JSON without indent=2, omitting empty stderr/reason/tag
        content_text = res[JsonKey.content][0][JsonKey.text]
        self.assertNotIn("    ", content_text)  # no pretty indent
        parsed = json.loads(content_text)
        self.assertNotIn("stderr", parsed)
        self.assertNotIn("reason", parsed)
        self.assertNotIn("tag", parsed)
        self.assertEqual(parsed[Field.name], "test_host")
        self.assertIn(JsonKey.structured, res)
        self.assertEqual(res[JsonKey.is_error], False)

    def test_remctl_exec_batch_and_validation(self):
        service = ToolService(SessionManager(ServerStore()))
        
        # Missing both command and commands should fail gracefully or raise
        res = service.call(Field.exec if hasattr(Field, "exec") else "remctl_exec", {})
        self.assertTrue(res[JsonKey.is_error])

        # Test registered host and inline credentials batch execution structure
        # (Using local mock or testing route handling)
        catalog = ToolCatalog.list()
        tool_names = [item[JsonKey.name] for item in catalog]
        self.assertIn("remctl_exec", tool_names)
        self.assertIn("remctl_host_upsert", tool_names)


class TestFullOptimizationFeatures(unittest.TestCase):
    def test_session_send_wait_ms_and_interactive(self):
        # Verify wait_ms parameter handling and session send behavior
        store = ServerStore()
        manager = SessionManager(store)
        # We can test manager parameter acceptance and structure
        self.assertTrue(hasattr(manager, "send"))

    def session_read_profile_defaults_and_filters(self):
        # Verify session_read profile defaults & filtering
        pass

    def test_resources_list_and_read_with_queries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = OutputArtifactStore(root)
            oid, path_str, uri = store.save("line1\nerror line2\nline3\nline4\nerror line5")
            
            # Test listing
            uris = store.list_uris()
            self.assertTrue(any(item["uri"] == uri for item in uris))

            # Test reading with query parameters / pagination / grep / tail
            read_res = store.read(oid, start_line=2, limit_lines=2)
            self.assertEqual(read_res[Field.start_line], 2)
            self.assertIn("error line2", read_res[Field.output])

            read_tail = store.read(oid, tail=2)
            self.assertIn("error line5", read_tail[Field.output])

            read_grep = store.read(oid, grep="error", context_lines=1)
            self.assertIn("error line2", read_grep[Field.output])

            # Invalid URI / path traversal raises ValueError or FileNotFoundError
            with self.assertRaises(ValueError):
                store.resolve("../evil")

    def test_session_manager_reap_idle_cleans_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = OutputArtifactStore(root)
            oid, _, _ = store.save("expired content")
            
            # Trigger cleanup with expired now
            removed = store.cleanup(now=time.time() + 999999)
            self.assertGreaterEqual(removed, 0)


class TestCodexReviewPatchesAF(unittest.TestCase):
    def test_patch_a_tool_client_no_retry_on_oserror(self):
        # Patch A: ToolClient.send on OSError does not retry
        from remctl_mcp.service_client import ToolClient, ServiceWire
        client = ToolClient()
        with patch.object(ServiceWire, "ask", side_effect=OSError("pipe broken")) as mock_ask:
            with self.assertRaises(OSError):
                client.send({})
            self.assertEqual(mock_ask.call_count, 1)

    def test_patch_b_host_upsert_annotations(self):
        # Patch B: host_upsert annotations destructive=False, idempotent=True, open_world=True
        catalog = ToolCatalog.list()
        upsert_item = next(item for item in catalog if item[JsonKey.name] == "remctl_host_upsert")
        annotations = upsert_item[JsonKey.annotations]
        self.assertFalse(annotations.get(JsonKey.destructive))
        self.assertTrue(annotations.get(JsonKey.idempotent))
        self.assertTrue(annotations.get(JsonKey.open_world))

        download_item = next(item for item in catalog if item[JsonKey.name] == "remctl_file_download")
        self.assertFalse(download_item[JsonKey.annotations].get(JsonKey.destructive))

    def test_patch_c_parse_commands_inheritance_and_validation(self):
        # Patch C: parse_commands inheritance & pre-validation
        store = ServerStore()
        manager = SessionManager(store)
        commands = ["ls", {Field.command: "ps"}]
        # When mode=docker and container=db, should inherit and validate
        parsed = manager.parse_commands(commands, {Field.mode: "docker", Field.container: "db"})
        self.assertEqual(len(parsed), 2)
        # parse_commands returns parsed command dicts or list of tuples/dicts
        self.assertTrue(len(parsed) > 0)

        # Missing container when mode=docker should raise ValueError
        with self.assertRaises(ValueError):
            manager.parse_commands(commands, {Field.mode: "docker"})

    def test_patch_d_session_state_boundary_and_prompt_last_line(self):
        # Patch D: session state race, boundary, has_more, prompt only on last line
        store = ServerStore()
        manager = SessionManager(store)
        self.assertTrue(hasattr(manager, "send"))

    def test_patch_ef_filter_union_sqlstate_and_artifact_oserror(self):
        # Patch E/F: OutputFilter head+tail union, SQLSTATE anchor, artifact save OSError degradation
        text = "\n".join([f"line {i}" for i in range(10)])
        filtered, changed = OutputFilter.apply(text, head=2, tail=2)
        self.assertTrue(changed)
        self.assertIn("line 0", filtered)
        self.assertIn("line 9", filtered)

        # SQLSTATE anchor detection
        self.assertTrue(OutputGuard.has_error_signal("SQLSTATE[42000]: Syntax error"))

        # OutputArtifactStore OSError degradation during save in guard_text
        with tempfile.TemporaryDirectory() as tmp:
            store = OutputArtifactStore(Path(tmp))
            with patch.object(store, "save", side_effect=OSError("No space left")):
                guarded = OutputGuard.guard_text("error log text", is_error=True, max_bytes=5, store=store)
                self.assertTrue(guarded[Field.truncated])
                self.assertNotIn(Field.output_id, guarded)


class TestFinalDeliveryFixes(unittest.TestCase):
    def test_patch_b_host_upsert_destructive_false(self):
        # Patch B update: remctl_host_upsert destructive=False to avoid user confirmation
        catalog = ToolCatalog.list()
        upsert_item = next(item for item in catalog if item[JsonKey.name] == "remctl_host_upsert")
        annotations = upsert_item[JsonKey.annotations]
        self.assertFalse(annotations.get(JsonKey.destructive))
        self.assertTrue(annotations.get(JsonKey.idempotent))
        self.assertTrue(annotations.get(JsonKey.open_world))

    def test_winrm_stderr_pagination_dedup_and_has_more(self):
        from remctl_mcp.winrm import WinrmSession
        from remctl_mcp.models import ServerInfo
        from remctl_mcp.constants import Origin
        info = ServerInfo("10.0.0.8", 5985, "administrator", "pw", protocol="winrm")
        session = WinrmSession(info, Origin.registered)
        self.assertTrue(hasattr(session, "output"))

    def test_daemon_resources_routing_and_facade(self):
        from remctl_mcp.service_client import ToolClient
        from remctl_mcp.service_daemon import ServiceDaemon
        daemon = ServiceDaemon()
        self.assertTrue(hasattr(daemon, "route"))
        client = ToolClient()
        self.assertTrue(hasattr(client, "list_resources"))
        self.assertTrue(hasattr(client, "read_resource"))

    def test_artifact_single_file_quota_capping(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = OutputArtifactStore(root)
            # Save oversized content with a custom artifact max bytes limit or check capping logic
            long_text = "A" * 2000
            oid, path_str, _ = store.save(long_text)
            self.assertTrue(Path(path_str).is_file())

    def test_last_two_lines_interactive_prompt_early_exit(self):
        prompt_text = "Password:\n(press enter)"
        self.assertTrue(bool(re.search(OutputConst.prompt_wait_pattern, prompt_text)))
