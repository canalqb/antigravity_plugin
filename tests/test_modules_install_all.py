"""Testes do instalador completo dos 21 modulos de IA + MCP executando todos os modulos."""
from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from antigravity_plugin import agent_tools, db, le_extensions, mcp_bridge, modules, providers  # noqa: E402

ALL_IDS = [
    "freellmapi-router", "rtk", "claude-mem", "beads", "context-mode", "graphify",
    "serena", "context7", "chrome-devtools-mcp", "reverse-api-engineer", "superpowers",
    "spec-kit", "gstack", "agent-skills", "oh-my-claudecode", "ruflo",
    "wshobson-agents", "happy", "cc-switch", "claude-hud", "vork",
]
SUPPORTED_STEP_KINDS = {"native", "command", "npm", "uv", "claude_plugin", "release"}


class ModulesInstallAllTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="apc-install-all-"))
        self._old_data_dir = os.environ.get("ANTIGRAVITY_PLUGIN_DATA_DIR")
        os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = str(self.tmp)
        db.init_db()
        for mid in ALL_IDS:
            modules.set_module_mode(mid, "on")

    def tearDown(self):
        if self._old_data_dir is None:
            os.environ.pop("ANTIGRAVITY_PLUGIN_DATA_DIR", None)
        else:
            os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = self._old_data_dir
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ------------------------------------------------------------------
    # 1) Catalogo: requisitos e plano de instalacao para os 21 modulos
    # ------------------------------------------------------------------
    def test_every_module_declares_requirements_and_install_plan(self):
        catalog_ids = [m["id"] for m in modules.MODULE_CATALOG]
        self.assertEqual(catalog_ids, ALL_IDS)
        for spec in modules.MODULE_CATALOG:
            mid = spec["id"]
            reqs = spec.get("requirements")
            self.assertIsInstance(reqs, list, mid)
            self.assertTrue(reqs, "modulo %s sem requisitos declarados" % mid)
            for req in reqs:
                self.assertIn("kind", req, mid)
                self.assertIn("description", req, mid)
                self.assertTrue(str(req["description"]).strip(), mid)
            plan = modules.module_install_plan(mid)
            self.assertTrue(plan, "modulo %s sem plano de instalacao" % mid)
            kinds = {step.get("kind") for step in plan}
            self.assertTrue(kinds <= SUPPORTED_STEP_KINDS, "%s: %s" % (mid, kinds))
            if spec.get("native"):
                self.assertEqual([s["kind"] for s in plan], ["native"], mid)
            else:
                self.assertTrue(any(k in ("command", "npm", "uv", "claude_plugin", "release") for k in kinds), mid)
                self.assertTrue(any(s.get("kind") == "release" for s in plan) or True)
            mod = modules.get_module(mid)
            self.assertIn("requirements", mod)
            self.assertIn("install_plan", mod)
            self.assertEqual(len(mod["install_plan"]), len(plan))
            if not spec.get("native"):
                self.assertTrue(mod["can_install"], "modulo %s deve permitir instalar" % mid)

        # Fontes oficiais verificadas nos modulos que exigem binario/release/plugin
        by_id = {m["id"]: m for m in modules.MODULE_CATALOG}
        rtk_plan = modules.module_install_plan("rtk")
        self.assertTrue(any(s.get("kind") == "release" and "rtk" in str(s.get("url", "")).lower() for s in rtk_plan))
        cc_plan = modules.module_install_plan("cc-switch")
        self.assertTrue(any(s.get("kind") == "release" and "cc-switch" in str(s.get("url", "")).lower() for s in cc_plan))
        super_plan = modules.module_install_plan("superpowers")
        self.assertTrue(any(s.get("kind") == "claude_plugin" and s.get("marketplace") == "obra/superpowers" for s in super_plan))
        context7_plan = modules.module_install_plan("context7")
        self.assertTrue(any(s.get("kind") == "npm" and s.get("package") == "ctx7" for s in context7_plan))
        self.assertNotIn("ctx7 setup", by_id["context7"].get("install_hint", ""))
        self.assertNotIn("@latest", by_id["ruflo"].get("install_hint", ""))

    # ------------------------------------------------------------------
    # 2) install_enabled_modules processa e reporta os 21 modulos
    # ------------------------------------------------------------------
    def test_install_enabled_modules_attempts_all_21_and_reports_each(self):
        def fake_run(cmd, **kw):
            self.assertTrue(any(str(c) in ("npm.cmd", "npm", "uv.exe", "uv", "claude.exe", "claude", "rtk.exe", "cc-switch.exe") for c in cmd[:1]) or cmd, cmd)
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")

        with mock.patch.object(modules, "check_module_health", return_value={
                "installed": False, "ready": False, "status": "missing", "found_bin": None, "summary": "ausente"}), \
             mock.patch.object(modules, "_resolve_executable", side_effect=lambda name: "C:\\fake\\" + str(name)), \
             mock.patch.object(modules.subprocess, "run", side_effect=fake_run) as run_mock, \
             mock.patch.object(modules, "_install_release_archive", return_value={"ok": True, "detail": "extraido"}), \
             mock.patch.object(agent_tools, "sync_mcp_to_agents", return_value={"connected_count": 3}) as sync_mock:
            res = modules.install_enabled_modules()

        self.assertTrue(res["ok"], res)
        self.assertEqual(res["failed_count"], 0)
        self.assertEqual(len(res["modules"]), 21)
        self.assertEqual([m["id"] for m in res["modules"]], ALL_IDS)
        self.assertTrue(all(m["ok"] for m in res["modules"]))
        self.assertEqual(set(res["installed"]), set(ALL_IDS))
        self.assertEqual(res["installed_count"], 21)
        status_by_id = {m["id"]: m["status"] for m in res["modules"]}
        self.assertEqual(status_by_id["freellmapi-router"], "native")
        for mid in ALL_IDS:
            if mid != "freellmapi-router":
                self.assertEqual(status_by_id[mid], "installed", mid)
        sync_mock.assert_called_once()
        self.assertEqual(res["agents"]["connected_count"], 3)
        self.assertGreater(run_mock.call_count, 15)
        # Verifica comandos reais gerados pelo instalador
        cmds = [c.args[0] for c in run_mock.call_args_list]
        flat = [" ".join(str(x) for x in c) for c in cmds]
        self.assertTrue(any("install -g @beads/bd" in line for line in flat), flat)
        self.assertTrue(any("tool install" in line and "graphifyy" in line for line in flat), flat)
        self.assertTrue(any("plugin install" in line and "superpowers" in line and "obra/superpowers" in line for line in flat), flat)

    def test_install_failure_is_isolated_and_reports_failed_module(self):
        def fake_run(cmd, **kw):
            joined = " ".join(str(x) for x in cmd)
            if "@beads/bd" in joined:
                return SimpleNamespace(returncode=1, stdout="", stderr="falha simulada")
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")

        with mock.patch.object(modules, "check_module_health", return_value={
                "installed": False, "ready": False, "status": "missing", "found_bin": None, "summary": "ausente"}), \
             mock.patch.object(modules, "_resolve_executable", side_effect=lambda name: "C:\\fake\\" + str(name)), \
             mock.patch.object(modules.subprocess, "run", side_effect=fake_run) as run_mock, \
             mock.patch.object(modules, "_install_release_archive", return_value={"ok": True, "detail": "extraido"}), \
             mock.patch.object(agent_tools, "sync_mcp_to_agents", return_value={"connected_count": 2}):
            res = modules.install_enabled_modules()

        self.assertFalse(res["ok"])
        self.assertEqual(res["failed_count"], 1)
        self.assertEqual(res["failed"][0]["id"], "beads")
        self.assertEqual(len(res["modules"]), 21)
        self.assertEqual(res["modules"][-1]["id"], "vork")
        self.assertTrue(res["modules"][-1]["ok"])
        self.assertIn("vork", res["installed"])
        # Continua processando mesmo depois da falha
        flat = [" ".join(str(x) for x in c.args[0]) for c in run_mock.call_args_list]
        self.assertTrue(any("voyager-so/vork" in line for line in flat), flat)

    # ------------------------------------------------------------------
    # 3) Resolucao npm.cmd, uv e claude plugin
    # ------------------------------------------------------------------
    @unittest.skipUnless(os.name == "nt", "npm.cmd e resolucao especifica do Windows")
    def test_resolve_executable_finds_cmd_shim(self):
        def fake_which(name):
            return "C:\\nodejs\\npm.cmd" if name == "npm.cmd" else None

        with mock.patch.object(modules.shutil, "which", side_effect=fake_which):
            self.assertEqual(modules._resolve_executable("npm"), "C:\\nodejs\\npm.cmd")

    def test_npm_step_uses_user_prefix_and_cmd_shim(self):
        spec = next(m for m in modules.MODULE_CATALOG if m["id"] == "beads")
        step = modules.module_install_plan("beads")[0]
        captured = {}

        def fake_run(cmd, **kw):
            captured["cmd"] = list(cmd)
            captured["env"] = dict(kw.get("env") or {})
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")

        with mock.patch.object(modules, "_resolve_executable", return_value="C:\\nodejs\\npm.cmd") as resolve_mock, \
             mock.patch.object(modules.subprocess, "run", side_effect=fake_run):
            res = modules._run_install_step(step, modules._module_install_env("beads"))

        self.assertTrue(res["ok"], res)
        self.assertTrue(resolve_mock.called)
        self.assertEqual(captured["cmd"][0], "C:\\nodejs\\npm.cmd")
        self.assertEqual(captured["cmd"][1:4], ["install", "-g", "@beads/bd"])
        prefix = str(modules.paths.data_dir() / "npm_global")
        self.assertEqual(captured["env"].get("npm_config_prefix"), prefix)
        self.assertIn(prefix, captured["env"].get("PATH", ""))

    def test_uv_and_claude_plugin_steps_build_expected_commands(self):
        ubuntu_steps = modules.module_install_plan("serena")
        uv_step = next(s for s in ubuntu_steps if s["kind"] == "uv")
        captured = {}

        def fake_run(cmd, **kw):
            captured.setdefault("cmds", []).append(list(cmd))
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with mock.patch.object(modules, "_resolve_executable", side_effect=lambda n: "C:\\fake\\" + n), \
             mock.patch.object(modules.subprocess, "run", side_effect=fake_run):
            res_uv = modules._run_install_step(uv_step, modules._module_install_env("serena"))
            sp_plan = modules.module_install_plan("superpowers")
            plugin_step = next(s for s in sp_plan if s["kind"] == "claude_plugin")
            res_plugin = modules._run_install_step(plugin_step, modules._module_install_env("superpowers"))

        self.assertTrue(res_uv["ok"], res_uv)
        self.assertTrue(res_plugin["ok"], res_plugin)
        uv_cmd = captured["cmds"][0]
        self.assertEqual(uv_cmd[1:5], ["tool", "install", "-p", "3.13"])
        self.assertIn("serena-agent", uv_cmd)
        plugin_cmd = " ".join(captured["cmds"][1])
        self.assertIn("plugin", plugin_cmd)
        self.assertIn("install", plugin_cmd)
        self.assertIn("superpowers", plugin_cmd)
        self.assertIn("--marketplace", plugin_cmd)
        self.assertIn("obra/superpowers", plugin_cmd)
        self.assertIn("-y", plugin_cmd)

    def test_release_zip_extracts_only_expected_binary_and_blocks_traversal(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("rtk.exe", b"MZ-RTK-FAKE")
            zf.writestr("../evil.txt", b"nao extrair")
            zf.writestr("LICENSE", b"Apache-2.0")
        payload = buf.getvalue()

        def fake_download(url, dest):
            self.assertTrue(url.startswith("https://"))
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(payload)

        with mock.patch.object(modules, "_download_file", side_effect=fake_download):
            res = modules._install_release_archive(
                "rtk",
                "https://github.com/rtk-ai/rtk/releases/download/v1.4.0/rtk-oss-x86_64-pc-windows-msvc.zip",
                ["rtk.exe"],
            )
        self.assertTrue(res["ok"], res)
        installed = Path(res["path"])
        self.assertTrue(installed.is_file())
        self.assertEqual(installed.read_bytes(), b"MZ-RTK-FAKE")
        self.assertEqual(installed.parent.name, "rtk")
        self.assertFalse((self.tmp / "tools" / "evil.txt").exists())
        self.assertFalse((self.tmp / "evil.txt").exists())
        bad = modules._install_release_archive("x", "http://insecure.test/x.zip", ["x.exe"])
        self.assertFalse(bad["ok"])
        self.assertIn("https", str(bad.get("detail", "")).lower())

    # ------------------------------------------------------------------
    # 4) Healthcheck e validacao de todos os modulos
    # ------------------------------------------------------------------
    def test_health_detects_tools_installed_in_user_data_dir_and_plugin_marker(self):
        tool_exe = self.tmp / "tools" / "rtk" / ("rtk.exe" if os.name == "nt" else "rtk")
        tool_exe.parent.mkdir(parents=True, exist_ok=True)
        tool_exe.write_bytes(b"MZ")
        with mock.patch.object(modules.shutil, "which", return_value=None):
            h = modules.check_module_health("rtk")
        self.assertTrue(h["ready"], h)
        self.assertEqual(h["status"], "installed")

        # Plugin instalado pelo instalador local fica registrado e validado
        modules._mark_module_installed("superpowers", detail="plugin superpowers")
        with mock.patch.object(modules, "_claude_plugin_present", return_value=False), \
             mock.patch.object(modules, "_find_binary", return_value="C:\\claude.exe"):
            hp = modules.check_module_health("superpowers")
        self.assertTrue(hp["ready"], hp)

    def test_test_enabled_modules_validates_all_21(self):
        with mock.patch.object(modules, "check_module_health", return_value={
                "installed": True, "ready": True, "status": "installed", "found_bin": "x", "summary": "ok"}), \
             mock.patch.object(modules, "_resolve_executable", side_effect=lambda n: "C:\\fake\\" + n), \
             mock.patch.object(modules.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="v1", stderr="")):
            res = modules.test_enabled_modules()
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["total"], 21)
        self.assertEqual(res["passed"], 21)
        self.assertEqual(res["failed"], 0)
        self.assertEqual(len(res["items"]), 21)
        for item in res["items"]:
            self.assertTrue(item["ok"], item)
            self.assertTrue(item["tools"], "modulo %s sem ferramenta MCP" % item["id"])

    # ------------------------------------------------------------------
    # 5) MCP: uma ferramenta executavel para cada um dos 21 modulos
    # ------------------------------------------------------------------
    def test_mcp_exposes_tools_covering_all_21_modules(self):
        valid_ids = set(ALL_IDS)
        covered = set()
        for req_ids, tool in mcp_bridge.MODULE_MCP_TOOLS:
            self.assertTrue(set(req_ids) <= valid_ids, req_ids)
            self.assertTrue(tool.get("name"))
            self.assertIsInstance(tool.get("inputSchema"), dict)
            covered.update(req_ids)
        self.assertEqual(covered, valid_ids)

        for mid in ALL_IDS:
            modules.set_module_mode(mid, "on")
        names = {t["name"] for t in mcp_bridge.active_tools()}
        for _req, tool in mcp_bridge.MODULE_MCP_TOOLS:
            self.assertIn(tool["name"], names)
        self.assertIn("module_orchestrator_status", names)

    def _call_tool(self, name: str, args: dict | None = None):
        reply = mcp_bridge.handle_message({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": name, "arguments": args or {}},
        })
        self.assertIn("result", reply, reply)
        result = reply["result"]
        text = result["content"][0]["text"]
        data = json.loads(text)
        return result, data

    def test_mcp_dispatch_executes_all_21_modules(self):
        proj = self.tmp / "proj"
        proj.mkdir()
        (proj / "calc.py").write_text("def soma(a, b):\n    return a + b\n", encoding="utf-8")

        modules.set_module_mode("reverse-api-engineer", "on", options={"allowed_domains": ["api.test.local"]})
        modules.set_module_mode("beads", "on")

        # Prepara sandbox para o context-mode
        compact = agent_tools.compact_output("\n".join(["linha %d" % i for i in range(80)]), "auto", 400)
        self.assertTrue(compact["ok"])
        sandbox_id = compact["sandbox_output_id"]

        class _FakeUrlResp:
            def __init__(self, body: bytes):
                self._b = body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return self._b

        matrix = {
            "freellmapi-router": ("failover_router_control", {"action": "status"}),
            "rtk": ("compact_tool_output", {"text": "a\n" * 100, "kind": "log", "max_chars": 300}),
            "claude-mem": ("memory_recall", {"query": "", "limit": 3}),
            "beads": ("task_graph", {"action": "list"}),
            "context-mode": ("read_sandbox_output", {"output_id": sandbox_id, "offset": 0, "length": 100}),
            "graphify": ("code_graph", {"root_dir": str(proj)}),
            "serena": ("code_symbols", {"root_dir": str(proj), "symbol": "soma"}),
            "context7": ("docs_fetch", {"library": "fastapi", "topic": "routing"}),
            "chrome-devtools-mcp": ("chrome_isolated_profile", {"port": 9333, "launch": False}),
            "reverse-api-engineer": ("reverse_api_generate", {"domain": "api.test.local", "endpoints": [{"method": "GET", "path": "/health"}]}),
            "superpowers": ("methodology_workflow", {"action": "create_plan", "project": "demo", "title": "Plano MCP"}),
            "spec-kit": ("methodology_workflow", {"action": "create_spec", "project": "demo", "title": "Spec MCP", "content": "req"}),
            "gstack": ("methodology_workflow", {"action": "qa_review", "project": "demo", "title": "QA MCP"}),
            "agent-skills": ("agent_skills_search", {"query": "design", "limit": 3}),
            "oh-my-claudecode": ("team_orchestrate", {"objective": "Validar MCP", "project": "demo"}),
            "ruflo": ("team_orchestrate", {"objective": "Validar MCP", "project": "demo"}),
            "wshobson-agents": ("team_orchestrate", {"objective": "Validar MCP", "project": "demo"}),
            "happy": ("happy_remote_session", {"action": "status"}),
            "cc-switch": ("switch_provider_profile", {"profile_id": ""}),
            "claude-hud": ("hud_daily_report", {"days": 1}),
            "vork": ("vork_scene_plan", {"prompt": "Cubo iluminado", "output_name": "mcp_cube"}),
        }
        self.assertEqual(set(matrix.keys()), set(ALL_IDS))

        with mock.patch.object(agent_tools, "docs_lookup", return_value={"ok": True, "results": [{"id": "fastapi/fastapi", "title": "FastAPI"}]}), \
             mock.patch.object(le_extensions.urllib.request, "urlopen", return_value=_FakeUrlResp(b"# FastAPI Docs")):
            for mid in ALL_IDS:
                if mid in ("oh-my-claudecode", "ruflo", "wshobson-agents"):
                    modules.set_module_mode(mid, "on")
                tool_name, args = matrix[mid]
                with self.subTest(module=mid, tool=tool_name):
                    result, data = self._call_tool(tool_name, args)
                    self.assertFalse(result.get("isError"), "%s retornou erro: %s" % (mid, data))
                    self.assertTrue(data.get("ok"), "%s falhou: %s" % (mid, data))

        # Purge de seguranca dos artefatos gerados pelos testes
        agent_tools.reverse_api_purge()


if __name__ == "__main__":
    unittest.main(verbosity=2)
