"""Testes completos das Fases 2 a 7 do plano le.txt."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from antigravity_plugin import agent_tools, db, le_extensions, mcp_bridge, modules, providers, server  # noqa: E402


class LePlanCompleteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="apc-le-plan-"))
        self._old_data_dir = os.environ.get("ANTIGRAVITY_PLUGIN_DATA_DIR")
        os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = str(self.tmp)
        db.init_db()

    def tearDown(self):
        if self._old_data_dir is None:
            os.environ.pop("ANTIGRAVITY_PLUGIN_DATA_DIR", None)
        else:
            os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = self._old_data_dir
        shutil.rmtree(self.tmp, ignore_errors=True)

    # --- Fase 2: Medicao antes/depois de economia de tokens ---
    def test_phase2_token_savings_measurement_before_and_after(self):
        modules.set_module_mode("rtk", "on")
        modules.set_module_mode("context-mode", "on")
        noisy = "\n".join(["INFO linha repetida de compilacao"] * 120 + ["ERROR falha relevante"] + ["ok %d" % i for i in range(120)])
        res = agent_tools.compact_output(noisy, kind="build", max_chars=700)
        self.assertTrue(res["ok"])
        rep = le_extensions.token_savings_report()
        self.assertEqual(rep["runs"], 1)
        self.assertGreater(rep["before_tokens_est"], rep["after_tokens_est"])
        self.assertGreater(rep["saved_tokens_est"], 0)
        self.assertGreater(rep["avg_reduction_pct"], 50.0)

    # --- Fase 3A: Serena edicao por simbolo com diff e confirmacao obrigatoria ---
    def test_phase3_serena_edit_symbol_requires_confirmation_and_applies_atomically(self):
        proj = self.tmp / "proj_serena"
        proj.mkdir()
        target = proj / "calc.py"
        target.write_text("def soma(a, b):\n    return a + b\n\ndef mult(a, b):\n    return a * b\n", encoding="utf-8")

        modules.set_module_mode("serena", "off")
        r_off = le_extensions.code_edit_symbol(str(proj), "calc.py", "soma", "def soma(a, b):\n    return a + b + 1", confirmed=True)
        self.assertFalse(r_off["ok"])
        self.assertEqual(r_off["error"], "module_off")

        modules.set_module_mode("serena", "on")
        # Preview sem confirmacao nao altera arquivo
        prev = le_extensions.code_edit_symbol(str(proj), "calc.py", "soma", "def soma(a, b):\n    return a + b + 1", confirmed=False)
        self.assertFalse(prev["ok"])
        self.assertTrue(prev["requires_confirmation"])
        self.assertIn("-    return a + b", prev["diff"])
        self.assertIn("+    return a + b + 1", prev["diff"])
        self.assertIn("return a + b\n", target.read_text(encoding="utf-8"))

        # Com confirmacao aplica e cria backup
        ok = le_extensions.code_edit_symbol(str(proj), "calc.py", "soma", "def soma(a, b):\n    return a + b + 1", confirmed=True)
        self.assertTrue(ok["ok"])
        new_txt = target.read_text(encoding="utf-8")
        self.assertIn("return a + b + 1", new_txt)
        self.assertIn("def mult(a, b):", new_txt)
        self.assertTrue((proj / "calc.py.bak-serena").is_file())

    # --- Fase 3B: Graphify indice persistente de codigo + docs + impacto transitivo ---
    def test_phase3_graphify_index_and_transitive_impact_with_docs(self):
        proj = self.tmp / "proj_graph"
        proj.mkdir()
        (proj / "core.py").write_text("def base():\n    return 1\n", encoding="utf-8")
        (proj / "service.py").write_text("from core import base\ndef run():\n    return base()\n", encoding="utf-8")
        (proj / "api.py").write_text("from service import run\ndef handler():\n    return run()\n", encoding="utf-8")
        (proj / "README.md").write_text("# Arquitetura\nO modulo `core` fornece a funcao base.\n", encoding="utf-8")

        modules.set_module_mode("graphify", "on")
        idx = le_extensions.code_graph_index(str(proj))
        self.assertTrue(idx["ok"])
        self.assertEqual(idx["code_files"], 3)
        self.assertEqual(idx["doc_files"], 1)

        q = le_extensions.code_graph_query(str(proj), "core.py")
        self.assertTrue(q["ok"])
        self.assertIn("base", q["symbols"])
        self.assertIn("service.py", q["imported_by"])
        trans_files = [x["file"] for x in q["transitive_impact"]]
        self.assertIn("service.py", trans_files)
        self.assertIn("api.py", trans_files)
        self.assertIn("README.md", q["mentioned_in_docs"])

    # --- Fase 3C & 3D: Context7 fetch + Chrome DevTools perfil isolado ---
    def test_phase3_context7_fetch_and_chrome_isolated_profile(self):
        modules.set_module_mode("context7", "on")

        class _FakeUrlResp:
            def __init__(self, body: bytes):
                self._b = body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return self._b

        with mock.patch.object(agent_tools, "docs_lookup", return_value={"ok": True, "results": [{"id": "fastapi/fastapi", "title": "FastAPI"}]}), \
             mock.patch.object(le_extensions.urllib.request, "urlopen", return_value=_FakeUrlResp(b"# FastAPI Docs v0.115")):
            doc = le_extensions.docs_fetch_content("fastapi", topic="routing", version="0.115")
        self.assertTrue(doc["ok"])
        self.assertEqual(doc["selected_id"], "fastapi/fastapi")
        self.assertIn("FastAPI Docs", doc["docs_excerpt"])

        modules.set_module_mode("chrome-devtools-mcp", "on")
        prof = le_extensions.chrome_isolated_profile(port=9225, launch=False)
        self.assertTrue(prof["ok"])
        self.assertTrue(prof["profile_isolated"])
        self.assertIn("chrome-debug-profile", prof["profile_dir"])
        # launch=True exige confirmacao explicita
        need_conf = le_extensions.chrome_isolated_profile(port=9225, launch=True, confirmed=False)
        self.assertFalse(need_conf["ok"])
        self.assertTrue(need_conf["requires_confirmation"])

    # --- Fase 4: reverse-api-engineer com parser HAR + allowlist + teste gerado executavel ---
    def test_phase4_reverse_api_import_har_respects_allowlist_and_generates_passing_test(self):
        modules.set_module_mode("reverse-api-engineer", "on", options={"allowed_domains": ["api.meusite.com"]})
        har = {
            "log": {
                "entries": [
                    {
                        "request": {"method": "GET", "url": "https://api.meusite.com/v1/orders/42"},
                        "response": {"status": 200, "content": {"text": '{"id": 42, "total": 99.5}'}},
                    },
                    {
                        "request": {
                            "method": "POST",
                            "url": "https://api.meusite.com/v1/orders",
                            "postData": {"text": '{"item": "cafe", "qty": 2}'},
                        },
                        "response": {"status": 201, "content": {"text": '{"created": true}'}},
                    },
                    # Dominio terceiro DEVE ser ignorado
                    {
                        "request": {"method": "GET", "url": "https://tracker.terceiro.com/pixel"},
                        "response": {"status": 200},
                    },
                ]
            }
        }
        # Dominio nao autorizado falha
        denied = le_extensions.reverse_api_import_har("outro.com", har)
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["error"], "domain_not_authorized")

        ok = le_extensions.reverse_api_import_har("api.meusite.com", har, language="python")
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["endpoints_inferred"], 2)
        self.assertEqual(ok["ignored_other_domains"], 1)
        paths_inferred = {ep["path"] for ep in ok["endpoints"]}
        self.assertIn("/v1/orders/{id}", paths_inferred)
        self.assertIn("/v1/orders", paths_inferred)
        self.assertTrue(Path(ok["file"]).is_file())
        self.assertTrue(Path(ok["test_file"]).is_file())

        # Executa o teste unitario gerado para comprovar que o cliente gerado funciona!
        cp = subprocess.run([sys.executable, ok["test_file"]], capture_output=True, text=True, timeout=20)
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)

        # Purge limpa artefatos gerados
        purged = agent_tools.reverse_api_purge()
        self.assertGreaterEqual(purged["removed"], 2)

    # --- Fase 5: Metodologia (Spec Kit / Superpowers / gstack) + Equipe (orquestrador unico) ---
    def test_phase5_methodology_and_team_orchestration_with_isolation(self):
        modules.set_module_mode("spec-kit", "on")
        modules.set_module_mode("superpowers", "on")
        modules.set_module_mode("gstack", "on")
        s = le_extensions.methodology_workflow("create_spec", project="demo", title="Autenticacao JWT", content="Requisitos...")
        p = le_extensions.methodology_workflow("create_plan", project="demo", title="Plano TDD JWT")
        q = le_extensions.methodology_workflow("qa_review", project="demo", title="QA JWT")
        self.assertTrue(s["ok"] and p["ok"] and q["ok"])
        lst = le_extensions.methodology_workflow("list", project="demo")
        self.assertEqual(lst["count"], 3)

        # Equipe: desliga todos -> recusa
        for oid in ("oh-my-claudecode", "ruflo", "wshobson-agents"):
            modules.set_module_mode(oid, "off")
        r_off = le_extensions.team_orchestrate("Construir API")
        self.assertFalse(r_off["ok"])
        self.assertEqual(r_off["error"], "module_off")

        # Liga 1 orquestrador -> cria plano de esquadrao e tarefas no beads
        modules.set_module_mode("ruflo", "on")
        modules.set_module_mode("beads", "on")
        r_on = le_extensions.team_orchestrate("Construir API de pagamentos", roles=["Arquiteto", "Implementador", "QA"], project="demo")
        self.assertTrue(r_on["ok"])
        self.assertEqual(r_on["orchestrator"], "ruflo")
        self.assertEqual(len(r_on["assignments"]), 3)
        self.assertTrue(all(a["task_id"] for a in r_on["assignments"]))

    # --- Fase 6 & 7: Claude HUD diario, CC Switch 1-clique, vork GPU/Blender + cena ---
    def test_phase6_and_7_hud_daily_cc_switch_vork_and_mcp_tools(self):
        providers.add_credential("nvidia", "NV", "nvapi-HUD-1", priority=1)
        mdl = providers.create_custom_model("nvidia", {"external_model_id": "meta/llama-3.3-70b-instruct", "display_name": "Llama 3.3"})
        # Registra uso no banco
        conn = db.connect()
        try:
            conn.execute(
                "INSERT INTO usage_events(provider_id, model_id, request_id, timestamp, latency_ms, status_code, total_tokens, estimated_cost) VALUES (?,?,?,?,?,?,?,?)",
                ("nvidia", mdl["id"], "req_1", db.now_iso(), 420, 200, 150, 0.0),
            )
            conn.commit()
        finally:
            conn.close()

        daily = le_extensions.hud_daily_report(days=7)
        self.assertTrue(daily["ok"])
        self.assertEqual(daily["total_requests"], 1)
        self.assertEqual(len(daily["daily"]), 1)

        # CC Switch perfis
        profs = le_extensions.list_provider_profiles()
        self.assertTrue(profs["ok"])
        self.assertTrue(any(pr["id"] == "free-smart" and pr["available"] for pr in profs["profiles"]))
        sw = le_extensions.switch_provider_profile("provider:nvidia")
        self.assertTrue(sw["ok"])
        self.assertEqual(sw["active_profile"], "provider:nvidia")
        self.assertEqual(db.get_setting("anthropic_default_model"), "meta/llama-3.3-70b-instruct")

        # vork health + cena revisavel
        modules.set_module_mode("vork", "on")
        vh = modules.check_module_health("vork")
        self.assertIn("hardware", vh)
        sc = le_extensions.vork_scene_plan("Cubo iluminado com luz de area", output_name="demo_cube")
        self.assertTrue(sc["ok"])
        self.assertTrue(Path(sc["file"]).is_file())
        self.assertIn("import bpy", sc["script"])

        # MCP expoe novas ferramentas e nao tem @latest em ruflo
        ruflo = next(m for m in modules.MODULE_CATALOG if m["id"] == "ruflo")
        self.assertNotIn("@latest", ruflo["install_hint"])
        tools = mcp_bridge.active_tools()
        tnames = {t["name"] for t in tools}
        for expected in (
            "code_edit_symbol", "code_graph_index", "docs_fetch", "chrome_isolated_profile",
            "reverse_api_import_har", "methodology_workflow", "team_orchestrate",
            "hud_daily_report", "switch_provider_profile", "vork_scene_plan",
        ):
            self.assertIn(expected, tnames)

    def test_http_endpoints_for_hud_daily_profiles_and_har(self):
        providers.add_credential("nvidia", "NV", "nvapi-HTTP-1", priority=1)
        providers.create_custom_model("nvidia", {"external_model_id": "meta/llama-3.3-70b-instruct", "display_name": "Llama 3.3"})
        modules.set_module_mode("reverse-api-engineer", "on", options={"allowed_domains": ["api.local.test"]})

        srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        base = "http://127.0.0.1:%d" % port
        try:
            with urllib.request.urlopen(base + "/api/modules/hud/daily?days=7", timeout=5) as r:
                d = json.loads(r.read().decode("utf-8"))
            self.assertTrue(d["ok"])

            with urllib.request.urlopen(base + "/api/modules/profiles", timeout=5) as r:
                pr = json.loads(r.read().decode("utf-8"))
            self.assertTrue(pr["ok"])

            req_sw = urllib.request.Request(
                base + "/api/modules/profiles/switch",
                data=json.dumps({"profile_id": "free-smart"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_sw, timeout=5) as r:
                sw = json.loads(r.read().decode("utf-8"))
            self.assertTrue(sw["ok"])

            req_har = urllib.request.Request(
                base + "/api/modules/reverse-api/har",
                data=json.dumps({
                    "domain": "api.local.test",
                    "language": "typescript",
                    "har_data": [{"method": "GET", "url": "https://api.local.test/v1/status"}],
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_har, timeout=5) as r:
                hr = json.loads(r.read().decode("utf-8"))
            self.assertTrue(hr["ok"])
            self.assertEqual(hr["endpoints_inferred"], 1)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
