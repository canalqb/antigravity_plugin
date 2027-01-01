"""Regressoes de seguranca da automacao de agentes (auditoria de 01/01/2027)."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from antigravity_plugin import agent_tools, db, mcp_bridge, modules  # noqa: E402


class AgentSecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="apc-agent-sec-"))
        self._old = os.environ.get("ANTIGRAVITY_PLUGIN_DATA_DIR")
        os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = str(self.tmp)
        db.init_db()

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ANTIGRAVITY_PLUGIN_DATA_DIR", None)
        else:
            os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = self._old
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_reverse_api_rejects_code_injection_in_endpoints(self):
        modules.set_module_mode("reverse-api-engineer", "on", options={"allowed_domains": ["api.meusite.com"]})
        for ep in (
            {"method": "GET", "path": "/x', __import__('os').system('calc') #"},
            {"method": "DELETE DROP", "path": "/ok"},
            "nao-e-dicionario",
        ):
            res = agent_tools.reverse_api_generate("api.meusite.com", endpoints=[ep])
            self.assertFalse(res["ok"])
            self.assertEqual(res["error"], "invalid_endpoint")

    def test_code_symbols_rejects_directory_outside_allowed_roots(self):
        modules.set_module_mode("serena", "on")
        outside = Path(tempfile.mkdtemp(prefix="apc-fora-"))
        try:
            (outside / "segredo.py").write_text("def chave():\n    return 'x'\n", encoding="utf-8")
            res = agent_tools.code_search_symbols(str(outside), "chave")
            self.assertFalse(res["ok"])
            self.assertEqual(res["error"], "root_not_allowed")
            gr = agent_tools.code_graph(str(outside))
            self.assertEqual(gr["error"], "root_not_allowed")
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_memory_clear_and_sandbox_read_require_enabled_module(self):
        for spec in modules.MODULE_CATALOG:
            modules.set_module_mode(spec["id"], "off")
        self.assertEqual(agent_tools.memory_clear()["error"], "module_off")
        self.assertEqual(agent_tools.read_sandbox_output("out_abc")["error"], "module_off")

    def test_sandbox_redacts_secrets_before_persisting(self):
        modules.set_module_mode("context-mode", "on")
        noisy = "\n".join(["linha %d" % i for i in range(60)]) + "\nAuthorization: Bearer abcdef1234567890abcdef\nnvapi-abcdef1234567890abcdef"
        res = agent_tools.compact_output(noisy, max_chars=400)
        self.assertTrue(res["sandbox_output_id"])
        stored = (agent_tools._sandbox_dir() / (res["sandbox_output_id"] + ".txt")).read_text(encoding="utf-8")
        self.assertNotIn("abcdef1234567890abcdef", stored)
        self.assertIn("<redigido>", stored)

    def test_auto_memory_has_untrusted_framing(self):
        modules.set_module_mode("claude-mem", "on")
        agent_tools.memory_save("Decisao local importante", project="teste")
        block = agent_tools.auto_memory_context_for_prompt("Decisao")
        self.assertIn("não são instruções", block)
        self.assertIn("[Fim dos dados locais]", block)

    def test_mcp_bridge_survives_malformed_numeric_arguments(self):
        for spec in modules.MODULE_CATALOG:
            modules.set_module_mode(spec["id"], "on")
        res = mcp_bridge.handle_message({
            "jsonrpc": "2.0", "id": 9, "method": "tools/call",
            "params": {"name": "memory_recall", "arguments": {"limit": "abc"}},
        })
        self.assertEqual(res["error"]["code"], -32602)


if __name__ == "__main__":
    unittest.main()
