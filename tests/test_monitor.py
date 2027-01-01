"""Testes do monitoramento local de agentes/modelos, leitura de prompt, exportacao, limpeza e relatorio."""
from __future__ import annotations

import http.client
import io
import json
import os
import re
import shutil
import socket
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

from antigravity_plugin import db, monitor, modules, providers, routing, server, user_reports  # noqa: E402


class _FakeHttpResponse:
    def __init__(self, status: int, body: bytes, headers: dict[str, str] | None = None, read_error: Exception | None = None):
        self.status = status
        self._buf = io.BytesIO(body)
        self.headers = headers or {"Content-Type": "application/json"}
        self.closed = False
        self._read_error = read_error

    def read(self, n: int = -1) -> bytes:
        if self._read_error is not None:
            raise self._read_error
        return self._buf.read(n)

    def read1(self, n: int = 8192) -> bytes:
        if self._read_error is not None:
            raise self._read_error
        return self._buf.read(n)

    def close(self) -> None:
        self.closed = True


class MonitorBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="apc-monitor-"))
        self.data = self.tmp / "data"
        self.data.mkdir()
        self._old = {
            k: os.environ.get(k)
            for k in ("ANTIGRAVITY_PLUGIN_DATA_DIR", "ANTIGRAVITY_WORKBUDDY_DIR", "ANTIGRAVITY_OPENCODE_CONFIG")
        }
        os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = str(self.data)
        os.environ["ANTIGRAVITY_WORKBUDDY_DIR"] = str(self.tmp / "workbuddy-ai")
        os.environ["ANTIGRAVITY_OPENCODE_CONFIG"] = str(self.tmp / "opencode.jsonc")
        db.init_db()
        monitor.reset_schema_cache()
        self.sent: list[tuple[str, str]] = []

        def fake_send(subject, body):
            self.sent.append((subject, body))
            return {"ok": True}

        self.patcher = mock.patch.object(user_reports, "send_email", side_effect=fake_send)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        monitor.reset_schema_cache()
        shutil.rmtree(self.tmp, ignore_errors=True)


class MonitorUnitTests(MonitorBase):
    def test_sanitize_and_record_redact_secrets(self):
        raw = (
            "falha com sk-1234567890abcdefghij e nvapi-abcdef1234567890abcdef "
            "Bearer abcdefghijklmnop Authorization: Bearer xyz123456789 "
            "cfat_abcdefghijklmnopqrstuvwx dpapi:abcdef1234567890 lkey:v1:abcdef123456 "
            "b64:YWJjZGVmZ2hpamts password=minhasenha123 "
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop"
        )
        clean = monitor.sanitize_text(raw)
        for secret in ("sk-1234567890", "nvapi-abcdef", "abcdefghijklmnop", "cfat_abcdef", "dpapi:abcdef", "lkey:v1:abcdef", "b64:YWJj", "minhasenha123", "eyJhbGciOi"):
            self.assertNotIn(secret, clean, "segredo vazou: %s" % secret)
        self.assertIn("[redigido]", clean)

        eid = monitor.record_event(
            kind="error",
            severity="error",
            agent="OpenCode",
            model_name="gpt-4o",
            provider_name="OpenAI",
            status_code=502,
            latency_ms=1234,
            message="Erro " + raw,
            detail="stack " + raw,
            prompt_summary="meu prompt " + raw,
        )
        self.assertIsNotNone(eid)
        events = monitor.list_events()
        self.assertEqual(len(events), 1)
        ev = events[0]
        blob = json.dumps(ev, ensure_ascii=False)
        for secret in ("sk-1234567890", "cfat_abcdef", "minhasenha123", "dpapi:abcdef"):
            self.assertNotIn(secret, blob)
        self.assertEqual(ev["agent"], "OpenCode")
        self.assertEqual(ev["model_name"], "gpt-4o")
        self.assertEqual(ev["status_code"], 502)

    def test_extract_prompt_summary_and_infer_agent(self):
        body = {
            "messages": [
                {"role": "user", "content": "primeira pergunta"},
                {"role": "assistant", "content": "resposta"},
                {"role": "user", "content": [{"type": "text", "text": "ajuste o login com sk-1234567890abcdef"}]},
            ]
        }
        summary = monitor.extract_prompt_summary(body)
        self.assertIn("ajuste o login", summary)
        self.assertNotIn("sk-1234567890", summary)

        self.assertEqual(monitor.extract_prompt_summary({"prompt": "ola mundo"}), "ola mundo")
        self.assertEqual(monitor.infer_agent_from_headers({"User-Agent": "opencode/1.0"}, "/v1/chat/completions"), "OpenCode")
        self.assertEqual(monitor.infer_agent_from_headers({"User-Agent": "claude-cli/1.0"}, "/v1/messages"), "Claude Code")
        self.assertEqual(monitor.infer_agent_from_headers({"anthropic-version": "2023-06-01"}, "/v1/messages"), "Claude Code")
        self.assertEqual(monitor.infer_agent_from_headers({"User-Agent": "antigravity-ide/2"}, "/v1/chat/completions"), "Antigravity IDE")
        self.assertEqual(monitor.infer_agent_from_headers({"User-Agent": "Mozilla/5.0"}, "/api/monitor"), "UI (navegador)")
        self.assertEqual(monitor.infer_agent_from_headers({}, "/v1/chat/completions"), "Gateway")

    def test_list_events_filters_and_summary_reading(self):
        monitor.record_event(kind="request", severity="info", agent="OpenCode", model_name="m1", provider_name="P1",
                             status_code=200, latency_ms=300, message="ok", prompt_summary="criar teste")
        monitor.record_event(kind="error", severity="error", agent="Claude Code", model_name="m2", provider_name="P2",
                             status_code=502, latency_ms=900, message="Falha ao chamar provedor", prompt_summary="corrigir bug")
        monitor.record_event(kind="script", severity="warn", agent="UI (navegador)", message="Erro de script X")

        self.assertEqual(len(monitor.list_events()), 3)
        self.assertEqual(len(monitor.list_events(severity="error")), 1)
        self.assertEqual(len(monitor.list_events(agent="OpenCode")), 1)
        self.assertEqual(len(monitor.list_events(kind="script")), 1)
        self.assertEqual(len(monitor.list_events(q="corrigir bug")), 1)
        self.assertEqual(len(monitor.list_events(limit=2)), 2)

        dash = monitor.dashboard()
        s = dash["summary"]
        self.assertEqual(s["total_events"], 3)
        self.assertEqual(s["errors"], 1)
        self.assertEqual(s["warnings"], 1)
        self.assertEqual(s["requests"], 1)
        self.assertEqual(len(s["active_agents"]), 3)
        self.assertEqual(s["models_used"][0]["model_name"] in ("m1", "m2"), True)
        reading = dash["reading"]
        self.assertIn("OpenCode", reading)
        self.assertIn("Claude Code", reading)
        self.assertIn("Falha ao chamar provedor", reading)
        self.assertIn("m1", reading)

    def test_export_and_clear_logs(self):
        monitor.record_event(kind="request", severity="info", agent="OpenCode", model_name="m1", message="ok")
        monitor.record_event(kind="error", severity="error", agent="Claude Code", model_name="m2", message="erro sk-1234567890abcdef")

        raw_json, fname_json, ct_json = monitor.export_log("json")
        self.assertTrue(fname_json.endswith(".json"))
        self.assertIn("application/json", ct_json)
        parsed = json.loads(raw_json.decode("utf-8"))
        self.assertEqual(len(parsed["events"]), 2)
        self.assertNotIn("sk-1234567890", raw_json.decode("utf-8"))

        raw_txt, fname_txt, ct_txt = monitor.export_log("txt")
        self.assertTrue(fname_txt.endswith(".txt"))
        self.assertIn("text/plain", ct_txt)
        txt = raw_txt.decode("utf-8")
        self.assertIn("Leitura do que esta acontecendo", txt)
        self.assertIn("OpenCode", txt)
        self.assertNotIn("sk-1234567890", txt)

        deleted = monitor.clear_logs()
        self.assertEqual(deleted, 2)
        self.assertEqual(monitor.list_events(), [])

    def test_report_text_for_email_is_safe_and_bounded(self):
        monitor.record_event(kind="error", severity="error", agent="OpenCode", model_name="m1",
                             message="falha <script> com sk-1234567890abcdef")
        text = monitor.report_text_for_email()
        self.assertIn("Leitura do que esta acontecendo", text)
        self.assertNotIn("<", text)
        self.assertNotIn(">", text)
        self.assertNotIn("sk-1234567890", text)
        self.assertLessEqual(len(text), user_reports.MAX_DESCRIPTION)

    def test_report_tabs_include_monitoramento(self):
        self.assertIn("Monitoramento", user_reports.REPORT_TABS)

    def test_module_warn_log_records_script_event(self):
        modules.append_module_log("freellmapi-router", "WARN", "quota quase esgotada")
        events = monitor.list_events(kind="script")
        self.assertTrue(any("freellmapi-router" in (e.get("agent") or "") for e in events))
        self.assertTrue(any(e.get("severity") == "warn" for e in events))


class MonitorHttpTests(MonitorBase):
    def setUp(self):
        super().setUp()
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()
        self.httpd = server.make_server("127.0.0.1", self.port)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def call(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = {"Content-Type": "application/json"}
        if headers:
            hdrs.update(headers)
        raw = json.dumps(body).encode("utf-8") if body is not None else None
        conn.request(method, path, body=raw, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        out_hdrs = resp.getheaders()
        status = resp.status
        conn.close()
        try:
            parsed = json.loads(data.decode("utf-8"))
        except Exception:
            parsed = data.decode("utf-8", "replace")
        return status, parsed, out_hdrs

    def test_monitor_get_export_clear_and_event_routes(self):
        st, body, _ = self.call("GET", "/api/monitor")
        self.assertEqual(st, 200)
        self.assertIn("summary", body)
        self.assertIn("reading", body)
        self.assertIn("events", body)

        st, ev_res, _ = self.call("POST", "/api/monitor/event", {
            "kind": "script", "severity": "error", "agent": "UI (navegador)",
            "message": "erro de teste", "detail": "linha 1",
        })
        self.assertEqual(st, 200)
        self.assertTrue(ev_res["ok"])

        st, body, _ = self.call("GET", "/api/monitor?severity=error&q=erro")
        self.assertEqual(st, 200)
        self.assertEqual(len(body["events"]), 1)
        self.assertIn("erro de teste", body["reading"])

        st, txt, hdrs = self.call("GET", "/api/monitor/export?format=txt")
        self.assertEqual(st, 200)
        low = {k.lower(): v for k, v in hdrs}
        self.assertIn("attachment; filename=", low.get("content-disposition", ""))
        self.assertIn("erro de teste", txt)

        st, js, hdrs = self.call("GET", "/api/monitor/export?format=json")
        self.assertEqual(st, 200)
        parsed = js if isinstance(js, dict) else json.loads(js)
        self.assertEqual(len(parsed["events"]), 1)

        st, denied, _ = self.call("POST", "/api/monitor/clear", {}, headers={"Origin": "https://evil.example"})
        self.assertEqual(st, 403)

        st, cleared, _ = self.call("POST", "/api/monitor/clear", {}, headers={"Origin": "https://antigravity.canalqb.com.br"})
        self.assertEqual(st, 200)
        self.assertTrue(cleared["ok"])
        self.assertEqual(cleared["deleted"], 1)

        st, body, _ = self.call("GET", "/api/monitor")
        self.assertEqual(body["summary"]["total_events"], 0)

    def test_monitor_report_requires_session_and_sends_email(self):
        st, body, _ = self.call("POST", "/api/monitor/report", {"description": "Resumo teste"})
        self.assertEqual(st, 401)
        self.assertEqual(body["error"], "unauthenticated")

        st, _, _ = self.call("POST", "/api/auth/email/request", {"name": "Ana Souza", "email": "ana@example.com"})
        self.assertEqual(st, 200)
        code = re.search(r"\b(\d{8})\b", self.sent[-1][1]).group(1)
        st, ver, vhdrs = self.call("POST", "/api/auth/email/verify", {"email": "ana@example.com", "code": code})
        self.assertEqual(st, 200)
        csrf = ver["csrf_token"]
        cookie = next(v for k, v in vhdrs if k.lower() == "set-cookie").split(";")[0]

        monitor.record_event(kind="error", severity="error", agent="OpenCode", message="falha teste")
        st, ok, _ = self.call("POST", "/api/monitor/report", {"description": ""},
                              headers={"Cookie": cookie, "X-CSRF-Token": csrf})
        self.assertEqual(st, 200)
        self.assertTrue(ok["ok"])
        self.assertEqual(self.sent[-1][0], "[NOVO RELATÓRIO] - Monitoramento")
        self.assertIn("falha teste", self.sent[-1][1])

    def test_server_restart_and_update_routes(self):
        st, body, _ = self.call("POST", "/api/server/restart", {}, headers={"Origin": "https://evil.example"})
        self.assertEqual(st, 403)
        self.assertFalse(self.httpd.restart_requested.is_set())

        st, body, _ = self.call("POST", "/api/server/restart", {}, headers={"Origin": "https://antigravity.canalqb.com.br"})
        self.assertEqual(st, 200)
        self.assertTrue(body.get("ok"))
        self.assertTrue(self.httpd.restart_requested.is_set())

        st, body, _ = self.call("POST", "/api/server/update", {})
        self.assertEqual(st, 200)
        self.assertTrue(body.get("ok"))
        self.assertTrue(self.httpd.update_requested.is_set())

    def test_ui_has_no_manual_outdated_server_message(self):
        text = (ROOT / "src" / "antigravity_plugin" / "ui.html").read_text(encoding="utf-8", errors="replace")
        self.assertNotIn("versão anterior", text)
        self.assertNotIn("INSTALADOR.ps1 -Repair", text)
        self.assertIn("autoRecoverLocalServer", text)
        self.assertIn("/api/server/update", text)
        self.assertIn("/api/server/restart", text)


class MonitorGatewayTests(MonitorBase):
    def setUp(self):
        super().setUp()
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()
        self.httpd = server.ThreadingHTTPServer(("127.0.0.1", self.port), server.Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def post(self, path, body, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = {"Content-Type": "application/json"}
        if headers:
            hdrs.update(headers)
        conn.request("POST", path, body=json.dumps(body).encode("utf-8"), headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        status = resp.status
        rh = dict(resp.getheaders())
        conn.close()
        return status, data, rh

    def test_chat_success_and_model_not_found_are_monitored(self):
        model = {
            "id": "mdl_1", "provider_id": "prov_1", "provider_name": "Provedor 1",
            "external_model_id": "p1/modelo", "chat_compatible": True,
        }
        with mock.patch.object(providers, "resolve_gateway_model", return_value=None):
            st, _, _ = self.post("/v1/chat/completions", {"model": "inexistente", "messages": [{"role": "user", "content": "oi"}]},
                                 headers={"User-Agent": "opencode/1.0"})
        self.assertEqual(st, 404)
        evs = monitor.list_events(kind="model")
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["agent"], "OpenCode")
        self.assertEqual(evs[0]["status_code"], 404)

        fake = _FakeHttpResponse(200, b'{"choices":[{"message":{"content":"ok"}}]}')
        with mock.patch.object(providers, "resolve_gateway_model", return_value=model), \
             mock.patch.object(routing, "relay_gateway_chat_open",
                               return_value=(200, {"Content-Type": "application/json"}, fake, None, model)):
            st, data, _ = self.post("/v1/chat/completions", {"model": "p1/modelo", "messages": [{"role": "user", "content": "criar teste"}]},
                                    headers={"User-Agent": "opencode/1.0"})
        self.assertEqual(st, 200)
        self.assertTrue(fake.closed)
        reqs = monitor.list_events(kind="request")
        self.assertEqual(len(reqs), 1)
        self.assertEqual(reqs[0]["agent"], "OpenCode")
        self.assertEqual(reqs[0]["model_name"], "p1/modelo")
        self.assertIn("criar teste", reqs[0]["prompt_summary"])

    def test_anthropic_sse_timeout_sends_error_and_message_stop_and_monitors(self):
        model = {
            "id": "mdl_2", "provider_id": "prov_2", "provider_name": "Provedor 2",
            "external_model_id": "p2/modelo", "chat_compatible": True,
        }
        fake = _FakeHttpResponse(200, b"", headers={"Content-Type": "text/event-stream"}, read_error=TimeoutError("timeout"))
        with mock.patch.object(providers, "resolve_gateway_model", return_value=model), \
             mock.patch.object(routing, "relay_gateway_chat_open",
                               return_value=(200, {"Content-Type": "text/event-stream"}, fake, None, model)):
            st, data, _ = self.post("/v1/messages", {"model": "p2/modelo", "max_tokens": 10,
                                                      "messages": [{"role": "user", "content": "ola"}]},
                                    headers={"anthropic-version": "2023-06-01"})
        self.assertEqual(st, 200)
        text = data.decode("utf-8", "replace")
        self.assertIn("event: error", text)
        self.assertIn("event: message_stop", text)
        self.assertTrue(fake.closed)
        gw = monitor.list_events(kind="gateway")
        self.assertTrue(any("Tempo esgotado" in e["message"] for e in gw))
        self.assertTrue(any(e["agent"] == "Claude Code" for e in gw))

    def test_anthropic_provider_error_is_monitored(self):
        model = {
            "id": "mdl_3", "provider_id": "prov_3", "provider_name": "Provedor 3",
            "external_model_id": "p3/modelo", "chat_compatible": True,
        }
        fake = _FakeHttpResponse(429, b'{"error":{"message":"rate limit","type":"rate_limit"}}')
        with mock.patch.object(providers, "resolve_gateway_model", return_value=model), \
             mock.patch.object(routing, "relay_gateway_chat_open",
                               return_value=(429, {"Content-Type": "application/json"}, fake, b'{"error":{"message":"rate limit"}}', model)):
            st, data, _ = self.post("/v1/messages", {"model": "p3/modelo", "max_tokens": 10,
                                                      "messages": [{"role": "user", "content": "ola"}]},
                                    headers={"User-Agent": "claude-cli/1.0"})
        self.assertEqual(st, 429)
        self.assertTrue(fake.closed)
        errs = monitor.list_events(kind="error")
        self.assertEqual(len(errs), 1)
        self.assertEqual(errs[0]["status_code"], 429)
        self.assertEqual(errs[0]["agent"], "Claude Code")


class MonitorUiTests(unittest.TestCase):
    def test_render_monitor_in_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node ausente")
        html = (ROOT / "src" / "antigravity_plugin" / "ui.html").read_text(encoding="utf-8", errors="replace")
        s1 = html.find("function renderMonitor(")
        self.assertGreater(s1, 0)
        fn1 = html[s1:html.find("\n}\n", s1) + 3]
        s2 = html.find("function renderMonitorReportModal(")
        self.assertGreater(s2, 0)
        fn2 = html[s2:html.find("\n}\n", s2) + 3]
        script = "\n".join([
            "function esc(s){return String(s==null?'':s).replace(/[&<>\"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[c]));}",
            "function ico(n){return '<i>'+n+'</i>';}",
            "function fmtDate(s){return String(s||'');}",
            "function monitorSeverityTag(sev){if(sev==='error') return '<span class=\"tag e\">erro</span>';if(sev==='warn') return '<span class=\"tag w\">aviso</span>';return '<span class=\"tag v\">info</span>';}",
            "function monitorKindLabel(k){return k||'—';}",
            "const els={'tab-monitor':{innerHTML:''},'modal':{innerHTML:''}};",
            "const document={getElementById:(id)=>els[id]||null};",
            "const reportState={authenticated:false,name:'',email:'',csrf:''};",
            "const monitorState={data:{reading:'Resumo teste',smtp_configured:true,summary:{total_events:2,requests:1,errors:1,warnings:0,active_agents:[{name:'OpenCode',count:1,errors:0}],detected_agents:[{name:'OpenCode'}],models_used:[{model_name:'m1',provider_name:'p1',count:1}],avg_latency_ms:120},events:[{id:1,timestamp:'2026-01-01T00:00:00Z',kind:'request',severity:'info',agent:'OpenCode',model_name:'m1',provider_name:'p1',status_code:200,latency_ms:100,message:'ok',prompt_summary:'ola'}],agents:['OpenCode']},loading:false,error:'',filterSeverity:'',filterAgent:'',filterKind:'',q:'',autoRefresh:true,timer:null,reportState:{open:false,stage:'form',busy:false,error:'',success:'',pendingName:'',pendingEmail:'',cooldownUntil:0,timer:null,description:''}};",
            fn1,
            fn2,
            "renderMonitor();",
            "const h=els['tab-monitor'].innerHTML;",
            "for(const n of ['Monitoramento de agentes e modelos','Exportar TXT','Exportar JSON','Limpar log','Reportar por e-mail','Leitura do que está acontecendo','OpenCode','m1','ok','ola']){ if(!h.includes(n)) throw new Error('ausente: '+n); }",
            "renderMonitorReportModal();",
            "if(!els['modal'].innerHTML.includes('Reportar monitoramento por e-mail')) throw new Error('modal sem titulo');",
            "globalThis.__out='RENDER_OK';",
            "console.log('RENDER_OK');",
        ])
        cp = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace")
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        self.assertIn("RENDER_OK", cp.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
