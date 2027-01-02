"""Testes do servidor MCP local do gateway."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from antigravity_plugin import mcp_bridge, modules


def _all_modules_off() -> None:
    for spec in modules.MODULE_CATALOG:
        modules.set_module_mode(spec["id"], "off")


class McpBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="apc-mcp-bridge-")
        self._old = os.environ.get("ANTIGRAVITY_PLUGIN_DATA_DIR")
        os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = self.tmp

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ANTIGRAVITY_PLUGIN_DATA_DIR", None)
        else:
            os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = self._old
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_initialize_and_tools_list(self):
        _all_modules_off()
        res = mcp_bridge.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(res["result"]["protocolVersion"], mcp_bridge.PROTOCOL_VERSION)
        self.assertEqual(res["result"]["serverInfo"]["name"], "antigravity-canalqb")
        res = mcp_bridge.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [t["name"] for t in res["result"]["tools"]]
        self.assertEqual(names, ["list_gateway_models", "ask_gateway_model", "gateway_status"])

    def test_list_gateway_models_filters_and_limits(self):
        fake = [
            {"external_model_id": "nvidia/nemotron", "provider_name": "NVIDIA NIM", "display_name": "Nemotron"},
            {"external_model_id": "mistralai/mistral-large", "provider_name": "OpenRouter", "display_name": "Mistral"},
        ]
        with mock.patch.object(mcp_bridge.providers, "list_gateway_models", return_value=fake):
            res = mcp_bridge.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                             "params": {"name": "list_gateway_models", "arguments": {"filter": "nvidia"}}})
        payload = json.loads(res["result"]["content"][0]["text"])
        self.assertEqual(payload["total_exibidos"], 1)
        self.assertEqual(payload["modelos"][0]["id"], "nvidia/nemotron")

    def test_ask_gateway_model_rejects_too_long_prompt(self):
        res = mcp_bridge.handle_message({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                         "params": {"name": "ask_gateway_model",
                                                    "arguments": {"model": "x", "prompt": "a" * 20001}}})
        self.assertTrue(res["result"]["isError"])
        self.assertIn("20000", res["result"]["content"][0]["text"])

    def test_ask_gateway_model_rejects_unknown_tool(self):
        res = mcp_bridge.handle_message({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                                         "params": {"name": "inexistente", "arguments": {}}})
        self.assertEqual(res["error"]["code"], -32601)

    def test_opencode_mcp_entry_has_generous_timeout(self):
        from antigravity_plugin import agent_tools
        entry = agent_tools._opencode_mcp_entry()
        self.assertEqual(entry["timeout"], 120000)
        self.assertTrue(entry["enabled"])

    def test_stdio_responds_with_newline_delimited_json(self):
        """Clientes MCP (OpenCode/Claude) exigem JSON por linha, sem Content-Length."""
        env = dict(os.environ)
        env["ANTIGRAVITY_PLUGIN_DATA_DIR"] = self.tmp
        env["PYTHONPATH"] = str(Path(mcp_bridge.__file__).resolve().parents[1])
        req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        proc = subprocess.run(
            [sys.executable, "-m", "antigravity_plugin.mcp_bridge"],
            input=req + "\n", capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=env, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[:400])
        first = proc.stdout.splitlines()[0]
        self.assertFalse(first.lower().startswith("content-length"), first[:80])
        reply = json.loads(first)
        self.assertEqual(reply["result"]["serverInfo"]["name"], "antigravity-canalqb")

    def test_register_mcp_writes_claude_desktop_config(self):
        from antigravity_plugin import claude_integration as ci
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "Claude" / "claude_desktop_config.json"
            cfg.parent.mkdir(parents=True)
            cfg.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
            with mock.patch.object(ci.os.path, "expandvars", side_effect=lambda s: s.replace("%APPDATA%", tmp).replace("%USERPROFILE%", tmp)):
                res = ci.register_mcp(restart_app=False)
            self.assertTrue(res["ok"])
            data = json.loads(cfg.read_text(encoding="utf-8"))
            self.assertIn("antigravity-canalqb", data["mcpServers"])
            self.assertEqual(data["mcpServers"]["antigravity-canalqb"]["args"], ["-m", "antigravity_plugin.mcp_bridge"])


if __name__ == "__main__":
    unittest.main()
