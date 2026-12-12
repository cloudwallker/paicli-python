from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class CLITests(unittest.TestCase):
    def test_recent_sessions_filter_uses_literal_prefix_and_limit(self):
        from paicli.storage import Store
        from paicli.workspace import Workspace
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Workspace(Path(tmp)))
            try:
                for session in ["a%1", "ax", "a%2"]:
                    store.append(session, {"role": "user", "content": "example"})
            finally:
                store.close()
            result = self.call("sessions", "--workspace", tmp, "--prefix", "a%", "--limit", "1")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual([r["session"] for r in json.loads(result.stdout)["sessions"]], ["a%2"])
            for limit in ("9223372036854775807", "9223372036854775808"):
                with self.subTest(limit=limit):
                    result = self.call("sessions", "--workspace", tmp, "--prefix", "a%", "--limit", limit)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual([r["session"] for r in json.loads(result.stdout)["sessions"]], ["a%2", "a%1"])
            self.assertNotEqual(self.call("sessions", "--workspace", tmp, "--limit", "0").returncode, 0)

    def test_session_pagination_counts_groups_after_filtering(self):
        from paicli.storage import Store
        from paicli.workspace import Workspace
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Workspace(Path(tmp)))
            try:
                for session in ["a1", "a2", "a1", "a3", "other"]:
                    store.append(session, {"role": "user", "content": "example"})
            finally:
                store.close()
            args = ("sessions", "--workspace", tmp, "--prefix", "a", "--offset")
            page = self.call(*args, "1", "--limit", "1")
            self.assertEqual([r["session"] for r in json.loads(page.stdout)["sessions"]], ["a1"])
            self.assertEqual(json.loads(self.call(*args, str(2**64)).stdout)["sessions"], [])
            self.assertNotEqual(self.call(*args, "-1").returncode, 0)

    def test_message_count_filter_before_pagination(self):
        from paicli.storage import Store
        from paicli.workspace import Workspace
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Workspace(Path(tmp)))
            try:
                for session in ["a1", "a1", "a2", "a2", "a3", "other", "other"]:
                    store.append(session, {"role": "user", "content": "private-example"})
            finally:
                store.close()
            args = ("sessions", "--workspace", tmp, "--prefix", "a", "--min-messages")
            page = self.call(*args, "2", "--limit", "1", "--offset", "1")
            rows = json.loads(page.stdout)["sessions"]
            self.assertEqual([(row["session"], row["messages"]) for row in rows], [("a1", 2)])
            self.assertNotIn("private-example", str(page.stdout))
            self.assertEqual(json.loads(self.call(*args, str(2**64)).stdout)["sessions"], [])
            self.assertNotEqual(self.call(*args, "0").returncode, 0)

    def test_session_maximum_and_indexed_unicode_prefix(self):
        from paicli.storage import Store
        from paicli.workspace import Workspace
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Workspace(Path(tmp)))
            try:
                for session in ["a_1", "a_2", "a_2", "aX", "\ud7ff", "\ue000", "\U0010ffffx"]:
                    store.append(session, {"role": "user", "content": "example"})
                for prefix in ["\ud7ff", "\U0010ffff"]:
                    self.assertEqual(len(store.sessions(prefix)), 1)
            finally:
                store.close()
            args = ("sessions", "--workspace", tmp, "--prefix", "a_", "--max-messages", "1")
            page = self.call(*args, "--limit", "1")
            self.assertEqual([r["session"] for r in json.loads(page.stdout)["sessions"]], ["a_1"])
            self.assertNotEqual(self.call(*args, "--min-messages", "2").returncode, 0)

    def call(self, *arguments):
        return subprocess.run([sys.executable, "-m", "paicli", *arguments], capture_output=True, text=True, encoding="utf-8", timeout=20)

    def test_offline_demo_is_real_and_needs_no_api_key(self):
        result = self.call("demo", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertTrue(data["ok"])
        self.assertGreater(data["index"]["chunks"], 0)
        self.assertEqual(data["agent"]["tool_calls"], 2)
        self.assertTrue(data["write_denied"])
        self.assertEqual(set(data["plan"]), {"inspect", "search", "summary"})

    def test_json_output_preserves_chinese_with_non_utf8_stdio(self):
        expected = "billing.py 的 refund_order 使用 request_key 查询进程内字典，重复请求返回已有结果；进程重启后记录会丢失。该结论是显式脚本回复，用于验证工具链。"
        for encoding in ("cp1252", "ascii"):
            with self.subTest(encoding=encoding):
                env = {**os.environ, "PYTHONIOENCODING": encoding, "PYTHONUTF8": "0"}
                result = subprocess.run([sys.executable, "-m", "paicli", "demo", "--json"], env=env, capture_output=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr.decode("ascii", errors="backslashreplace"))
                data = json.loads(result.stdout.decode("ascii"))
                self.assertTrue(data["ok"])
                self.assertEqual(data["agent"]["answer"], expected)
                self.assertEqual(result.stderr, b"")

    def test_scripted_write_without_interactive_approval_is_denied(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "script.json"
            script.write_text(json.dumps([
                {"role": "assistant", "content": None, "tool_calls": [{"id": "write1", "type": "function", "function": {"name": "write_file", "arguments": json.dumps({"path": "result.txt", "content": "data"})}}]},
                {"role": "assistant", "content": "write was denied"}
            ]), encoding="utf-8")
            result = self.call("agent", "write", "--workspace", tmp, "--script", str(script), "--json")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((root / "result.txt").exists())
            self.assertEqual(json.loads(result.stdout)["trace"], [{"tool": "write_file", "ok": False}])

    def test_openai_missing_key_fails_without_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {k: v for k, v in os.environ.items() if k != "OPENAI_API_KEY"}
            result = subprocess.run([sys.executable, "-m", "paicli", "agent", "inspect", "--workspace", tmp, "--provider", "openai", "--model", "test"], env=env, capture_output=True, text=True, encoding="utf-8", timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("OPENAI_API_KEY", json.loads(result.stderr)["error"])

    def test_audit_does_not_create_state_or_change_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.txt"
            path.write_text("demo", encoding="utf-8")
            mode = path.stat().st_mode
            result = self.call("audit", "--workspace", tmp, "--json")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((Path(tmp) / ".paicli").exists())
            self.assertEqual(path.stat().st_mode, mode)
            self.assertEqual(json.loads(result.stdout)["checked_files"], 1)


if __name__ == "__main__":
    unittest.main()
