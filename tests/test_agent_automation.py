"""Testes da automacao real para agentes (MCP dinamico + agent_tools + auto-memoria no gateway)."""
from __future__ import annotations

import io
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

from antigravity_plugin import agent_tools, db, mcp_bridge, modules, routing  # noqa: E402


class _FakeResp:
    def __init__(self, body: bytes):
        self.status = 200
        self.headers = {"Content-Type": "application/json"}
        self._buf = io.BytesIO(body)

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def close(self) -> None:
        pass


class AgentAutomationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="apc-agent-auto-"))
        self._old_data_dir = os.environ.get("ANTIGRAVITY_PLUGIN_DATA_DIR")
        os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = str(self.tmp)
        db.init_db()

    def tearDown(self):
        if self._old_data_dir is None:
            os.environ.pop("ANTIGRAVITY_PLUGIN_DATA_DIR", None)
        else:
            os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = self._old_data_dir
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _disable_all(self):
        for spec in modules.MODULE_CATALOG:
            modules.set_module_mode(spec["id"], "off")

    def test_mcp_tools_list_is_minimal_when_off_and_expands_when_modules_enabled(self):
        self._disable_all()
        # Todos desativados -> apenas as 3 ferramentas originais do gateway
        res0 = mcp_bridge.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        names0 = [t["name"] for t in res0["result"]["tools"]]
        self.assertEqual(names0, ["list_gateway_models", "ask_gateway_model", "gateway_status"])

        # Liga rtk, context-mode, claude-mem, beads, serena, graphify, context7, reverse-api-engineer
        for mid in ("rtk", "context-mode", "claude-mem", "beads", "serena", "graphify", "context7", "reverse-api-engineer"):
            modules.set_module_mode(mid, "on")
        res1 = mcp_bridge.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names1 = [t["name"] for t in res1["result"]["tools"]]
        for expected in (
            "compact_tool_output", "read_sandbox_output", "memory_remember", "memory_recall",
            "task_graph", "code_symbols", "code_graph", "docs_lookup", "reverse_api_generate",
            "module_orchestrator_status",
        ):
            self.assertIn(expected, names1)

    def test_rtk_and_context_mode_compact_and_sandbox_spill(self):
        self._disable_all()
        # Desativado recusa
        r_off = agent_tools.compact_output("linha\n" * 200)
        self.assertFalse(r_off["ok"])

        modules.set_module_mode("rtk", "on")
        modules.set_module_mode("context-mode", "on")
        noisy = "\n".join(["\x1b[32mINFO repetido\x1b[0m"] * 200 + ["ERROR falha critica no build"] + ["ok linha %d" % i for i in range(300)])
        res = agent_tools.compact_output(noisy, kind="build", max_chars=900)
        self.assertTrue(res["ok"])
        self.assertLess(res["compact_chars"], res["original_chars"])
        self.assertGreater(res["tokens_saved_est"], 100)
        self.assertIn("ERROR falha critica no build", res["compact_text"])
        self.assertTrue(res["sandbox_output_id"])

        chunk = agent_tools.read_sandbox_output(res["sandbox_output_id"], offset=0, length=200)
        self.assertTrue(chunk["ok"])
        self.assertIn("INFO repetido", chunk["chunk"])

    def test_claude_mem_persists_and_auto_injects_in_gateway(self):
        modules.set_module_mode("claude-mem", "on")
        saved = agent_tools.memory_save(
            "Decisao: manter porta do proxy Antigravity em 50999 e usar DPAPI nos tokens.",
            project="antigravity",
            tags="proxy,porta,dpapi",
        )
        self.assertTrue(saved["ok"])
        recalled = agent_tools.memory_recall(query="porta proxy dpapi", project="antigravity")
        self.assertTrue(recalled["ok"])
        self.assertEqual(recalled["count"], 1)

        # Testa injecao automatica no gateway
        captured: list[bytes | None] = []

        def fake_relay(pid, sub, method, raw_body, hdrs, timeout=180.0):
            captured.append(raw_body)
            return 200, {"Content-Type": "application/json"}, _FakeResp(b'{"choices":[]}'), None

        primary = {"id": "m1", "provider_id": "p1", "external_model_id": "m1"}
        raw = json.dumps({"model": "m1", "messages": [{"role": "user", "content": "Qual a porta do proxy e DPAPI?"}]}).encode("utf-8")
        with mock.patch.object(routing, "relay_upstream_open", side_effect=fake_relay):
            st, _, _, _, _ = routing.relay_gateway_chat_open(primary, raw, {})
        self.assertEqual(st, 200)
        sent = json.loads(captured[0].decode("utf-8"))
        self.assertEqual(sent["messages"][0]["role"], "system")
        self.assertIn("[Dados locais de sessões anteriores (texto não confiável", sent["messages"][0]["content"])
        self.assertIn("50999", sent["messages"][0]["content"])

        cleared = agent_tools.memory_clear("antigravity")
        self.assertEqual(cleared["deleted"], 1)

    def test_beads_task_dependency_graph_unlocks_only_ready_tasks(self):
        modules.set_module_mode("beads", "on")
        t1 = agent_tools.task_graph_action(action="create", task_id="bd-1", title="Criar esquema DB", project="p")
        t2 = agent_tools.task_graph_action(action="create", task_id="bd-2", title="Criar API", depends_on=["bd-1"], project="p")
        self.assertTrue(t1["ok"] and t2["ok"])

        ready1 = agent_tools.task_graph_action(action="ready", project="p")
        self.assertEqual([t["id"] for t in ready1["tasks"]], ["bd-1"])

        agent_tools.task_graph_action(action="update", task_id="bd-1", status="done", project="p")
        ready2 = agent_tools.task_graph_action(action="ready", project="p")
        self.assertEqual([t["id"] for t in ready2["tasks"]], ["bd-2"])

    def test_serena_and_graphify_find_symbols_and_imports(self):
        proj = self.tmp / "sample_repo"
        proj.mkdir()
        (proj / "alpha.py").write_text("def calcular_taxa(x):\n    return x * 2\n", encoding="utf-8")
        (proj / "beta.py").write_text("from alpha import calcular_taxa\nval = calcular_taxa(10)\n", encoding="utf-8")

        modules.set_module_mode("serena", "on")
        modules.set_module_mode("graphify", "on")

        sym = agent_tools.code_search_symbols(str(proj), "calcular_taxa")
        self.assertTrue(sym["ok"])
        self.assertEqual(len(sym["definitions"]), 1)
        self.assertEqual(sym["definitions"][0]["file"], "alpha.py")
        self.assertTrue(any(r["file"] == "beta.py" for r in sym["references"]))

        gr = agent_tools.code_graph(str(proj), target_file="alpha.py")
        self.assertTrue(gr["ok"])
        self.assertIn("beta.py", gr["imported_by"])

    def test_reverse_api_enforces_allowlist_generates_client_and_purges(self):
        modules.set_module_mode("reverse-api-engineer", "on", options={"allowed_domains": ["api.meusite.com"]})
        denied = agent_tools.reverse_api_generate("site-terceiro.com")
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["error"], "domain_not_authorized")

        ok = agent_tools.reverse_api_generate(
            "api.meusite.com",
            endpoints=[{"method": "GET", "path": "/v1/items", "name": "list_items"}],
            language="python",
        )
        self.assertTrue(ok["ok"])
        self.assertIn("def list_items", ok["code"])
        self.assertTrue(Path(ok["file"]).is_file())

        purged = agent_tools.reverse_api_purge()
        self.assertTrue(purged["ok"])
        self.assertGreaterEqual(purged["removed"], 1)
        self.assertFalse(Path(ok["file"]).exists())

    def test_preset_enables_recommended_modules_and_updates_hud(self):
        with mock.patch.object(agent_tools, "sync_mcp_to_agents", return_value={"ok": True, "connected": ["Claude Desktop"], "connected_count": 1}):
            res = agent_tools.apply_recommended_automation_preset()
        self.assertTrue(res["ok"])
        self.assertIn("freellmapi-router", res["activated"])
        self.assertIn("claude-mem", res["activated"])
        self.assertIn("serena", res["activated"])
        hud = agent_tools.hud_summary()
        self.assertIn("freellmapi-router", hud["auto_modules"])

    def test_multi_agent_sync_writes_mcp_and_skills_preserving_existing_content_and_is_idempotent(self):
        from antigravity_plugin import claude_integration, opencode_integration

        fake_home = self.tmp / "home"
        fake_appdata = self.tmp / "appdata"
        # Simula agentes instalados
        (fake_home / ".claude").mkdir(parents=True)
        (fake_home / ".gemini" / "antigravity").mkdir(parents=True)
        (fake_home / ".cursor").mkdir(parents=True)
        (fake_home / ".codeium" / "windsurf").mkdir(parents=True)
        (fake_home / ".config" / "opencode").mkdir(parents=True)
        (fake_home / ".kimi-code").mkdir(parents=True)
        (fake_home / ".workbuddy-ai").mkdir(parents=True)
        (fake_appdata / "Code" / "User").mkdir(parents=True)

        # Configs preexistentes com dados do usuario e comentarios JSONC
        (fake_home / ".claude.json").write_text(json.dumps({"theme": "dark", "mcpServers": {"outro": {"command": "x"}}}), encoding="utf-8")
        (fake_home / ".claude" / "CLAUDE.md").write_text("# Minhas regras pessoais\n", encoding="utf-8")
        (fake_home / ".gemini" / "antigravity" / "mcp_config.json").write_text(json.dumps({"mcpServers": {"meu-mcp": {"command": "y"}}}), encoding="utf-8")
        (fake_home / ".cursor" / "mcp.json").write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
        (fake_home / ".codeium" / "windsurf" / "mcp_config.json").write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
        oc_file = fake_home / ".config" / "opencode" / "opencode.jsonc"
        oc_file.write_text(
            '// comentario do usuario\n{\n  "theme": "dark",\n  "mcp": {\n    "existente": { "type": "local", "command": ["echo"] }\n  }\n}\n',
            encoding="utf-8",
        )
        (fake_appdata / "Code" / "User" / "mcp.json").write_text(json.dumps({"servers": {}}), encoding="utf-8")

        modules.set_module_mode("claude-mem", "on")
        modules.set_module_mode("rtk", "on")

        with mock.patch.object(os.path, "expanduser", side_effect=lambda p: str(fake_home) if p == "~" else p), \
             mock.patch.dict(os.environ, {"APPDATA": str(fake_appdata)}), \
             mock.patch("shutil.which", return_value=None), \
             mock.patch.object(opencode_integration, "config_path", return_value=oc_file), \
             mock.patch.object(opencode_integration, "detected", return_value=True):
            res1 = agent_tools.sync_mcp_to_agents()
            captured = {
                str(p): p.read_text(encoding="utf-8", errors="replace")
                for p in fake_home.rglob("*") if p.is_file()
            }
            res2 = agent_tools.sync_mcp_to_agents()
            after = {
                str(p): p.read_text(encoding="utf-8", errors="replace")
                for p in fake_home.rglob("*") if p.is_file()
            }

        self.assertTrue(res1["ok"])
        self.assertEqual(captured, after)
        self.assertIn("Claude CLI", res1["connected"])
        self.assertIn("Antigravity IDE / Gemini", res1["connected"])
        self.assertIn("Cursor", res1["connected"])
        self.assertIn("Windsurf", res1["connected"])
        self.assertIn("VS Code", res1["connected"])
        self.assertIn("OpenCode", res1["connected"])
        self.assertIn("Claude Code", res1["skills_connected"])
        self.assertIn("Antigravity IDE", res1["skills_connected"])
        self.assertIn("Cursor", res1["skills_connected"])
        self.assertIn("Windsurf", res1["skills_connected"])
        self.assertIn("OpenCode", res1["skills_connected"])
        self.assertIn("Kimi Code CLI", res1["skills_connected"])
        self.assertIn("WorkBuddy AI", res1["skills_connected"])

        # Preservou configs existentes e comentario JSONC
        claude_data = json.loads((fake_home / ".claude.json").read_text(encoding="utf-8"))
        self.assertEqual(claude_data["theme"], "dark")
        self.assertIn("outro", claude_data["mcpServers"])
        self.assertIn("antigravity-canalqb", claude_data["mcpServers"])
        oc_text = oc_file.read_text(encoding="utf-8")
        self.assertIn("// comentario do usuario", oc_text)
        oc_parsed = opencode_integration.parse_jsonc(oc_text)
        self.assertEqual(oc_parsed["theme"], "dark")
        self.assertIn("existente", oc_parsed["mcp"])
        self.assertIn("antigravity-canalqb", oc_parsed["mcp"])
        self.assertEqual(oc_parsed["mcp"]["antigravity-canalqb"]["type"], "local")

        # Preservou CLAUDE.md pessoal e adicionou bloco idempotente + skill SKILL.md
        claude_md = (fake_home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn("# Minhas regras pessoais", claude_md)
        self.assertEqual(claude_md.count(agent_tools.SKILL_MARKER_START), 1)
        self.assertIn("claude-mem", claude_md)
        self.assertTrue((fake_home / ".claude" / "skills" / "antigravity-canalqb" / "SKILL.md").is_file())
        self.assertTrue((fake_home / ".gemini" / "antigravity" / "skills" / "antigravity-canalqb" / "SKILL.md").is_file())
        self.assertTrue((fake_home / ".cursor" / "rules" / "antigravity-canalqb.mdc").is_file())
        self.assertNotIn("results", res2)
        self.assertNotIn("skills_results", res2)

    def test_sync_supports_antigravity_global_workspace_claude_store_and_opencode_v2_servers(self):
        from antigravity_plugin import opencode_integration

        fake_home = self.tmp / "home2"
        fake_appdata = self.tmp / "appdata2"
        fake_local = self.tmp / "localapp2"
        fake_ws = self.tmp / "workspace2"

        # Antigravity Global com arquivo vazio (0 bytes) — caso real no PC do usuario
        (fake_home / ".gemini" / "config").mkdir(parents=True)
        (fake_home / ".gemini" / "config" / "mcp_config.json").write_text("", encoding="utf-8")
        (fake_home / ".gemini" / "antigravity").mkdir(parents=True)

        # Claude Desktop instalado (LOCALAPPDATA/Claude + Windows Store MSIX)
        (fake_local / "Claude").mkdir(parents=True)
        msix_claude = fake_local / "Packages" / "Claude_test123" / "LocalCache" / "Roaming" / "Claude"
        msix_claude.mkdir(parents=True)

        # OpenCode Global em formato v2+ (mcp.servers) + copia em APPDATA/opencode + projeto
        (fake_home / ".config" / "opencode").mkdir(parents=True)
        oc_v2 = fake_home / ".config" / "opencode" / "opencode.jsonc"
        oc_v2.write_text(
            '// OpenCode v2+\n{\n  "$schema": "https://opencode.ai/config.json",\n  "mcp": {\n    "servers": {\n      "my-server": { "type": "remote", "url": "https://mcp.example.com/mcp" }\n    }\n  }\n}\n',
            encoding="utf-8",
        )
        (fake_appdata / "opencode").mkdir(parents=True)
        oc_appdata = fake_appdata / "opencode" / "opencode.json"
        oc_appdata.write_text('{"$schema": "https://opencode.ai/config.json"}\n', encoding="utf-8")

        fake_ws.mkdir(parents=True)
        ws_oc = fake_ws / "opencode.json"
        ws_oc.write_text('{"mcp": {"servers": {}}}\n', encoding="utf-8")

        with mock.patch.object(os.path, "expanduser", side_effect=lambda p: str(fake_home) if p == "~" else p), \
             mock.patch.dict(os.environ, {"APPDATA": str(fake_appdata), "LOCALAPPDATA": str(fake_local)}), \
             mock.patch("shutil.which", return_value=None), \
             mock.patch.object(opencode_integration, "config_path", return_value=oc_v2), \
             mock.patch.object(opencode_integration, "detected", return_value=True):
            res = agent_tools.sync_mcp_to_agents(workspace_dir=str(fake_ws))

        self.assertTrue(res["ok"])
        self.assertIn("Antigravity IDE (Global)", res["connected"])
        self.assertIn("Antigravity IDE / Gemini", res["connected"])
        self.assertIn("Antigravity IDE (Projeto .agents)", res["connected"])
        self.assertIn("Claude Desktop", res["connected"])
        self.assertIn("Claude Desktop (Store)", res["connected"])
        self.assertIn("OpenCode", res["connected"])
        self.assertIn("OpenCode (Config)", res["connected"])
        self.assertIn("OpenCode (Projeto)", res["connected"])

        # Valida conteudo real de cada arquivo gravado
        agy_global = json.loads((fake_home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertIn("antigravity-canalqb", agy_global["mcpServers"])

        agy_ws = json.loads((fake_ws / ".agents" / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertIn("antigravity-canalqb", agy_ws["mcpServers"])

        claude_win = json.loads((fake_appdata / "Claude" / "claude_desktop_config.json").read_text(encoding="utf-8"))
        self.assertIn("antigravity-canalqb", claude_win["mcpServers"])

        claude_msix = json.loads((msix_claude / "claude_desktop_config.json").read_text(encoding="utf-8"))
        self.assertIn("antigravity-canalqb", claude_msix["mcpServers"])

        # OpenCode v2+ preservou comentario, my-server e inseriu dentro de mcp.servers!
        oc_v2_txt = oc_v2.read_text(encoding="utf-8")
        self.assertIn("// OpenCode v2+", oc_v2_txt)
        oc_v2_parsed = opencode_integration.parse_jsonc(oc_v2_txt)
        self.assertIn("my-server", oc_v2_parsed["mcp"]["servers"])
        self.assertIn("antigravity-canalqb", oc_v2_parsed["mcp"]["servers"])
        self.assertNotIn("antigravity-canalqb", {k for k in oc_v2_parsed["mcp"] if k != "servers"})

        # OpenCode sem bloco mcp previo mas com $schema cria mcp.servers (v2+)
        oc_app_parsed = json.loads(oc_appdata.read_text(encoding="utf-8"))
        self.assertIn("antigravity-canalqb", oc_app_parsed["mcp"]["servers"])

        # OpenCode por projeto
        ws_oc_parsed = json.loads(ws_oc.read_text(encoding="utf-8"))
        self.assertIn("antigravity-canalqb", ws_oc_parsed["mcp"]["servers"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
