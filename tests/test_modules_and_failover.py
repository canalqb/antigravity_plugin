"""Testes da Fase 1 (Orquestrador de Modulos DESLIGADO/MANUAL/AUTOMATICO) e Failover Cross-Provider nativo."""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from antigravity_plugin import db, modules, providers, routing, server  # noqa: E402


class _FakeHttpResponse:
    def __init__(self, status: int, body: bytes, headers: dict[str, str] | None = None):
        self.status = status
        self._buf = io.BytesIO(body)
        self.headers = headers or {"Content-Type": "application/json"}
        self.closed = False

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def read1(self, n: int = 8192) -> bytes:
        return self._buf.read(n)

    def close(self) -> None:
        self.closed = True


class ModulesOrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="apc-modules-"))
        self._old_data_dir = os.environ.get("ANTIGRAVITY_PLUGIN_DATA_DIR")
        os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = str(self.tmp)
        db.init_db()

    def tearDown(self):
        for mid in list(modules._RUNNING_PROCS.keys()):
            modules.stop_module(mid)
        if self._old_data_dir is None:
            os.environ.pop("ANTIGRAVITY_PLUGIN_DATA_DIR", None)
        else:
            os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = self._old_data_dir
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_catalog_has_all_21_modules_and_defaults_to_on(self):
        self.assertEqual(modules.VALID_MODES, ("off", "on"))
        data = modules.list_modules()
        self.assertEqual(data["counts"]["total"], 21)
        self.assertEqual(data["counts"]["on"], 21)
        self.assertEqual(data["counts"]["off"], 0)
        router = next(m for m in data["items"] if m["id"] == "freellmapi-router")
        self.assertTrue(router["native"])
        self.assertTrue(router["health"]["ready"])
        for spec in modules.MODULE_CATALOG:
            self.assertEqual(spec.get("suggested_mode"), "on", spec["id"])

    def test_only_on_off_modes_and_legacy_aliases_normalize_to_on(self):
        self.assertEqual(modules.VALID_MODES, ("off", "on"))
        self.assertEqual(modules.set_module_mode("context7", "auto")["mode"], "on")
        self.assertEqual(modules.set_module_mode("context7", "manual")["mode"], "on")
        self.assertEqual(modules.set_module_mode("context7", "off")["mode"], "off")
        self.assertEqual(modules.set_module_mode("context7", "on")["mode"], "on")
        with self.assertRaises(ValueError):
            modules.set_module_mode("context7", "invalido")

    def test_ui_buttons_have_fa_icons_and_text_labels(self):
        import re
        text = (ROOT / "src" / "antigravity_plugin" / "ui.html").read_text(encoding="utf-8", errors="replace")
        buttons = re.findall(r"<button[\s\S]*?</button>", text)
        self.assertGreater(len(buttons), 50)
        for btn in buttons:
            self.assertTrue("ico(" in btn or 'class="fas' in btn, "botao sem icone FA: " + btn[:160])
        self.assertIsNone(
            re.search(r'<button[^>]*class="[^"]*\bico\b[^"]*"', text),
            "nao deve restar botao somente-icone (classe ico)",
        )

    def test_mode_persists_in_modules_json_and_enforces_single_team_orchestrator(self):
        res = modules.set_module_mode("context7", "off")
        self.assertTrue(res["ok"])
        self.assertEqual(res["mode"], "off")
        cfg_file = self.tmp / "modules.json"
        self.assertTrue(cfg_file.is_file())
        self.assertEqual(modules.get_module_config("context7")["mode"], "off")
        self.assertEqual(modules.set_module_mode("context7", "on")["mode"], "on")

        # Regra: apenas UM orquestrador de equipe ativo por vez
        r1 = modules.set_module_mode("oh-my-claudecode", "on")
        self.assertEqual(r1["auto_disabled"], ["ruflo", "wshobson-agents"])
        r2 = modules.set_module_mode("ruflo", "on")
        self.assertEqual(r2["auto_disabled"], ["oh-my-claudecode"])
        self.assertEqual(modules.get_module_config("oh-my-claudecode")["mode"], "off")
        self.assertEqual(modules.get_module_config("ruflo")["mode"], "on")

    def test_trigger_rules_for_on_off_and_reverse_api_allowlist(self):
        # Desligado nunca roda
        modules.set_module_mode("freellmapi-router", "off")
        self.assertFalse(modules.should_trigger("freellmapi-router", "429 quota")["allowed"])
        self.assertEqual(modules.should_trigger("freellmapi-router", "429 quota")["reason"], "module_off")

        # Ativado dispara conforme o gatilho
        modules.set_module_mode("freellmapi-router", "on")
        self.assertTrue(modules.should_trigger("freellmapi-router", "erro 429 cota atingida")["allowed"])
        self.assertFalse(modules.should_trigger("freellmapi-router", "ola mundo")["allowed"])

        # reverse-api-engineer exige dominio autorizado
        modules.set_module_mode(
            "reverse-api-engineer", "on", options={"allowed_domains": ["api.meusite.com"]}
        )
        with mock.patch.object(modules, "check_module_health", return_value={"installed": True, "ready": True}):
            self.assertFalse(modules.should_trigger("reverse-api-engineer", domain="outro.com")["allowed"])
            self.assertTrue(modules.should_trigger("reverse-api-engineer", domain="api.meusite.com")["allowed"])

    def test_confirmation_gate_logs_and_stop_button(self):
        # Desligado bloqueia check
        modules.set_module_mode("beads", "off")
        r_off = modules.run_module_action("beads", action="check", confirmed=True)
        self.assertFalse(r_off["ok"])
        self.assertEqual(r_off["error"], "module_off")

        # Instalar e purge exigem confirmacao explicita
        r_inst = modules.run_module_action("beads", action="install", confirmed=False)
        self.assertFalse(r_inst["ok"])
        self.assertTrue(r_inst["requires_confirmation"])

        modules.set_module_mode("reverse-api-engineer", "on")
        r_purge = modules.run_module_action("reverse-api-engineer", action="purge", confirmed=False)
        self.assertFalse(r_purge["ok"])
        self.assertTrue(r_purge["requires_confirmation"])

        # Processo em execucao pode ser interrompido pelo botao Parar
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        try:
            with modules._RUNNING_LOCK:
                modules._RUNNING_PROCS["beads"] = {"proc": proc, "action": "check", "started_at": "now", "stopped": False}
            self.assertTrue(modules.is_module_running("beads"))
            stopped = modules.stop_module("beads")
            self.assertTrue(stopped["stopped"])
            self.assertFalse(modules.is_module_running("beads"))
            logs = modules.read_module_logs("beads")
            self.assertTrue(any("Parar" in line for line in logs))
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

    def test_http_api_modules_endpoints(self):
        srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        base = "http://127.0.0.1:%d" % port
        try:
            with urllib.request.urlopen(base + "/api/modules", timeout=5) as r:
                data = json.loads(r.read().decode("utf-8"))
            self.assertEqual(data["counts"]["total"], 21)

            req = urllib.request.Request(
                base + "/api/modules/freellmapi-router/mode",
                data=json.dumps({"mode": "on", "options": {"handoff_note": True}}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as r:
                res = json.loads(r.read().decode("utf-8"))
            self.assertTrue(res["ok"])
            self.assertEqual(res["mode"], "on")

            with urllib.request.urlopen(base + "/api/modules/freellmapi-router/logs", timeout=5) as r:
                log_data = json.loads(r.read().decode("utf-8"))
            self.assertTrue(len(log_data["lines"]) >= 1)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_cross_provider_failover_with_handoff_note(self):
        primary = {
            "id": "mdl_a",
            "provider_id": "prov_a",
            "provider_name": "Fornecedor A",
            "external_model_id": "a/model-free",
            "is_free": True,
            "availability_status": "available",
            "chat_compatible": True,
        }
        fallback = {
            "id": "mdl_b",
            "provider_id": "prov_b",
            "provider_name": "Fornecedor B",
            "external_model_id": "b/model-free",
            "is_free": True,
            "availability_status": "available",
            "chat_compatible": True,
        }
        raw_req = json.dumps({
            "model": "a/model-free",
            "messages": [{"role": "user", "content": "Continue a refatoracao"}],
        }).encode("utf-8")

        captured: list[tuple[str, bytes | None]] = []

        def fake_relay(provider_id, subpath, method, raw_body, incoming_headers, timeout=180.0):
            captured.append((provider_id, raw_body))
            if provider_id == "prov_a":
                return 429, {"Content-Type": "application/json"}, None, b'{"error":{"message":"rate limit"}}'
            return 200, {"Content-Type": "application/json"}, _FakeHttpResponse(200, b'{"choices":[]}'), None

        with mock.patch.object(routing, "relay_upstream_open", side_effect=fake_relay), \
             mock.patch.object(providers, "list_gateway_models", return_value=[primary, fallback]):
            # 1) Modulo desativado -> NAO faz failover cross-provider
            modules.set_module_mode("freellmapi-router", "off")
            st, _h, stream, _err, used = routing.relay_gateway_chat_open(primary, raw_req, {})
            self.assertEqual(st, 429)
            self.assertIsNone(stream)
            self.assertEqual(len(captured), 1)
            self.assertEqual(used["id"], "mdl_a")

            # 2) Modulo ativado -> faz failover com nota de contexto
            captured.clear()
            modules.set_module_mode("freellmapi-router", "on", options={"handoff_note": True})
            st_yes, hdrs_yes, stream_yes, _, used_yes = routing.relay_gateway_chat_open(primary, raw_req, {})
            self.assertEqual(st_yes, 200)
            self.assertIsNotNone(stream_yes)
            self.assertEqual(used_yes["id"], "mdl_b")
            self.assertEqual(hdrs_yes.get("X-CQb-Failover-Model"), "b/model-free")
            sent_payload = json.loads(captured[1][1].decode("utf-8"))
            self.assertEqual(sent_payload["model"], "b/model-free")
            self.assertEqual(sent_payload["messages"][0]["role"], "system")
            self.assertIn("Transferência automática de modelo", sent_payload["messages"][0]["content"])

            # 3) Modulo ativado sem nota de contexto -> faz failover sem inserir system message
            captured.clear()
            modules.set_module_mode("freellmapi-router", "on", options={"handoff_note": False})
            st_auto, hdrs_auto, stream_auto, _, used_auto = routing.relay_gateway_chat_open(primary, raw_req, {})
            self.assertEqual(st_auto, 200)
            self.assertIsNotNone(stream_auto)
            self.assertEqual(used_auto["id"], "mdl_b")
            self.assertEqual(hdrs_auto.get("X-CQb-Failover-From"), "a/model-free")
            sent_no_note = json.loads(captured[1][1].decode("utf-8"))
            self.assertEqual(len(sent_no_note["messages"]), 1)
            self.assertEqual(sent_no_note["messages"][0]["role"], "user")

    def test_ui_render_modules_in_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node ausente")
        text = (ROOT / "src" / "antigravity_plugin" / "ui.html").read_text(encoding="utf-8", errors="replace")
        start = text.find("function renderModules(")
        self.assertGreater(start, 0)
        end = text.find("\n}\n", start)
        fn = text[start:end + 3]
        script = "\n".join([
            "function esc(s){return String(s==null?'':s).replace(/[&<>\"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[c]));}",
            "function matchText(){return true;}",
            "function ico(n){return '<i>'+n+'</i>';}",
            "const els={'tab-modules':{innerHTML:''}};",
            "const document={getElementById:(id)=>els[id]||null};",
            "const modulesState={q:'',category:'',modeFilter:'',error:'',data:{config_path:'modules.json',counts:{total:2,on:1,off:1,installed:1},categories:['Roteamento e mídia','Automação de APIs'],items:[{id:'freellmapi-router',name:'Failover Cross-Provider',category:'Roteamento e mídia',phase:7,scope:'product',native:true,mode:'on',trigger:'429',license:'MIT',license_warning:'Uso pessoal',description:'Salta entre provedores',install_hint:'Nativo',options:{handoff_note:true,only_free:true},health:{status:'native_ready',installed:true,ready:true,summary:'Pronto'},running:false,log_count:2,can_install:false,can_check:true,supports_purge:false,repo_url:''},{id:'reverse-api-engineer',name:'reverse-api-engineer',category:'Automação de APIs',phase:4,scope:'product',native:false,mode:'off',trigger:'dominio',license:'MIT',license_warning:'Autorizado',description:'Captura API',install_hint:'uv tool install reverse-api-engineer',options:{allowed_domains:['meusite.com']},health:{status:'missing',installed:false,ready:false,summary:'Ausente'},running:true,log_count:0,can_install:true,can_check:true,supports_purge:true,repo_url:'https://github.com/kalil0321/reverse-api-engineer',tokens:[{id:'mtk_1',env_name:'API_KEY',mask:'sk-***'}]}]}};",
            fn,
            "renderModules();",
            "const html=els['tab-modules'].innerHTML;",
            "for(const needle of ['Ativado','Desativado','Enviar nota de transferência de contexto','Domínios autorizados','Purge','Parar','Healthcheck','<i>check</i> Ativado','<i>xmark</i> Desativado','Repositório','Remover']){",
            "  if(!html.includes(needle)) throw new Error('ausente na aba Modulos IA: '+needle);",
            "}",
            "process.stdout.write('OK');",
        ])
        cp = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace")
        self.assertEqual(cp.returncode, 0, "renderModules falhou: %s%s" % (cp.stdout, cp.stderr))
        self.assertEqual(cp.stdout, "OK")


if __name__ == "__main__":
    unittest.main(verbosity=2)
