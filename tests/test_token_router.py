"""Testes do Motor de Direcionamento e Migracao de Tokens baseado no fornecedor."""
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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from antigravity_plugin import db, monitor, providers, routing, server, token_router  # noqa: E402


class _FakeResp:
    def __init__(self, status: int, body: bytes, headers: dict[str, str] | None = None):
        self.status = status
        self._body = body
        self.headers = headers or {"Content-Type": "application/json"}

    def read(self, n: int = -1) -> bytes:
        return self._body

    def close(self) -> None:
        pass


class TokenRouterEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="apc-tr-"))
        self._old_data_dir = os.environ.get("ANTIGRAVITY_PLUGIN_DATA_DIR")
        os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = str(self.tmp)
        db.init_db()

    def tearDown(self):
        if self._old_data_dir is None:
            os.environ.pop("ANTIGRAVITY_PLUGIN_DATA_DIR", None)
        else:
            os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = self._old_data_dir
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_calculate_expiration_by_provider_headers_and_profiles(self):
        now = datetime(2027, 1, 1, 15, 0, 0, tzinfo=timezone.utc)

        # 1) OpenRouter: X-RateLimit-Reset em epoch ms
        reset_ms = int((now + timedelta(seconds=120)).timestamp() * 1000)
        e_or = token_router.calculate_expiration(
            "openrouter", providers.STATE_RATE_LIMITED, 429,
            headers={"X-RateLimit-Reset": str(reset_ms)}, now=now,
        )
        self.assertFalse(e_or["is_permanent"])
        self.assertEqual(e_or["source"], "header:x-ratelimit-reset")
        self.assertEqual(e_or["cooldown_seconds"], 120)

        # OpenRouter: cota gratuita diaria -> proximo 00:00:30 UTC
        e_or_daily = token_router.calculate_expiration(
            "openrouter", providers.STATE_QUOTA, 429,
            error_body="Rate limit exceeded: free-models-per-day", now=now,
        )
        self.assertFalse(e_or_daily["is_permanent"])
        self.assertEqual(e_or_daily["source"], "provider_profile:utc_midnight")
        self.assertTrue((e_or_daily["reset_at"] or "").startswith("2027-01-02T00:00:30"))

        # OpenRouter: 402 sem creditos -> quarentena permanente
        e_or_paid = token_router.calculate_expiration(
            "openrouter", providers.STATE_NO_CREDITS, 402,
            error_body="Insufficient credits", now=now,
        )
        self.assertTrue(e_or_paid["is_permanent"])
        self.assertIsNone(e_or_paid["reset_at"])

        # 2) Groq: duracao Go em x-ratelimit-reset-requests ('2m30s')
        e_groq = token_router.calculate_expiration(
            "groq", providers.STATE_RATE_LIMITED, 429,
            headers={"x-ratelimit-reset-requests": "2m30s"}, now=now,
        )
        self.assertFalse(e_groq["is_permanent"])
        self.assertEqual(e_groq["source"], "header:x-ratelimit-reset-requests")
        self.assertEqual(e_groq["cooldown_seconds"], 150)

        # 3) Anthropic: timestamp ISO-8601 em anthropic-ratelimit-requests-reset
        e_anth = token_router.calculate_expiration(
            "anthropic", providers.STATE_RATE_LIMITED, 429,
            headers={"anthropic-ratelimit-requests-reset": "2027-01-01T15:05:00Z"}, now=now,
        )
        self.assertFalse(e_anth["is_permanent"])
        self.assertEqual(e_anth["source"], "header:anthropic-ratelimit-requests-reset")
        self.assertEqual(e_anth["cooldown_seconds"], 300)

        # 4) Google AI Studio (Gemini): dica de tempo no corpo de erro
        e_gem = token_router.calculate_expiration(
            "google", providers.STATE_RATE_LIMITED, 429,
            error_body="RESOURCE_EXHAUSTED: Please retry in 32.5s.", now=now,
        )
        self.assertFalse(e_gem["is_permanent"])
        self.assertEqual(e_gem["source"], "body:retry_hint")
        self.assertEqual(e_gem["cooldown_seconds"], 33)

        # 5) TokenRouter: 403 Insufficient balance -> manual_recharge permanente
        e_tr = token_router.calculate_expiration(
            "tokenrouter", providers.STATE_QUOTA, 403,
            error_body='{"error":{"message":"Insufficient balance"}}', now=now,
        )
        self.assertTrue(e_tr["is_permanent"])
        self.assertEqual(e_tr["source"], "provider_profile:manual_recharge")
        self.assertIsNone(e_tr["reset_at"])

        # 6) Hugging Face: janela horaria
        e_hf = token_router.calculate_expiration(
            "huggingface", providers.STATE_QUOTA, 429,
            error_body="quota exceeded", now=now,
        )
        self.assertFalse(e_hf["is_permanent"])
        self.assertEqual(e_hf["source"], "provider_profile:hourly")
        self.assertTrue((e_hf["reset_at"] or "").startswith("2027-01-01T16:00:15"))

        # 7) GitHub Models: epoch em segundos
        reset_s = int((now + timedelta(seconds=90)).timestamp())
        e_gh = token_router.calculate_expiration(
            "github", providers.STATE_RATE_LIMITED, 429,
            headers={"x-ratelimit-reset": str(reset_s)}, now=now,
        )
        self.assertEqual(e_gh["cooldown_seconds"], 90)

        # 8) NVIDIA: 401 expirado -> permanente; 429 sem cabecalho -> backoff exponencial
        e_nv_exp = token_router.calculate_expiration("nvidia", providers.STATE_INVALID_TOKEN, 401, now=now)
        self.assertTrue(e_nv_exp["is_permanent"])
        self.assertEqual(e_nv_exp["source"], "permanent_expiry")

        e_nv_rl0 = token_router.calculate_expiration("nvidia", providers.STATE_RATE_LIMITED, 429, consecutive_failures=0, now=now)
        e_nv_rl2 = token_router.calculate_expiration("nvidia", providers.STATE_RATE_LIMITED, 429, consecutive_failures=2, now=now)
        self.assertEqual(e_nv_rl0["cooldown_seconds"], 60)
        self.assertEqual(e_nv_rl2["cooldown_seconds"], 240)

    def test_plan_provider_route_promotes_next_and_recovers_after_cooldown(self):
        t0 = datetime(2027, 1, 1, 15, 0, 0, tzinfo=timezone.utc)
        c1 = providers.add_credential("groq", "Token 1", "gsk-AAA111", priority=1)
        c2 = providers.add_credential("groq", "Token 2", "gsk-BBB222", priority=2)
        c3 = providers.add_credential("groq", "Token 3", "gsk-CCC333", priority=3)

        # Inicial: Token 1 ativo, Token 2 proximo
        p0 = token_router.plan_provider_route("groq", now=t0)
        self.assertEqual(p0["active_credential"]["id"], c1["id"])
        self.assertEqual(p0["next_credential"]["id"], c2["id"])
        self.assertEqual(p0["eligible_count"], 3)

        # Token 1 bate 429 com reset de 60s -> migra para Token 2
        res = token_router.record_token_failure_and_migrate(
            "groq", providers.get_credential_row(c1["id"]),
            state=providers.STATE_RATE_LIMITED, http_status=429,
            headers={"x-ratelimit-reset-requests": "1m"}, now=t0,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["next_credential"]["id"], c2["id"])

        # Em t0 + 30s: Token 1 ainda em cooldown; Token 2 ativo; Token 3 proximo
        p1 = token_router.plan_provider_route("groq", now=t0 + timedelta(seconds=30))
        self.assertEqual(p1["active_credential"]["id"], c2["id"])
        self.assertEqual(p1["next_credential"]["id"], c3["id"])
        self.assertEqual(p1["cooldown_count"], 1)
        t1_view = next(t for t in p1["tokens"] if t["id"] == c1["id"])
        self.assertEqual(t1_view["role"], "cooldown")
        self.assertEqual(t1_view["remaining_cooldown_sec"], 30)

        # Em t0 + 65s: cooldown de Token 1 venceu -> recuperado automaticamente!
        p2 = token_router.plan_provider_route("groq", now=t0 + timedelta(seconds=65))
        self.assertEqual(p2["cooldown_count"], 0)
        self.assertEqual(p2["eligible_count"], 3)
        t1_rec = next(t for t in p2["tokens"] if t["id"] == c1["id"])
        self.assertTrue(t1_rec["recovered_from_cooldown"])
        self.assertTrue(t1_rec["eligible"])

    def test_relay_migrates_immediately_on_429_and_401_without_wasting_retries(self):
        c1 = providers.add_credential("nvidia", "NV Token 1", "nvapi-EXPIRED-111", priority=1)
        c2 = providers.add_credential("nvidia", "NV Token 2", "nvapi-RATE-222", priority=2)
        c3 = providers.add_credential("nvidia", "NV Token 3", "nvapi-OK-333", priority=3)
        mdl = providers.create_custom_model("nvidia", {
            "external_model_id": "meta/llama-3.3-70b-instruct",
            "display_name": "Llama 3.3",
        })
        seen_auth: list[str] = []

        def fake_open(method, url, headers=None, body=None, timeout=None):
            auth = (headers or {}).get("Authorization", "")
            seen_auth.append(auth)
            if "EXPIRED-111" in auth:
                return _FakeResp(401, b'{"error":{"message":"Invalid API key"}}')
            if "RATE-222" in auth:
                return _FakeResp(429, b'{"error":{"message":"Rate limit reached"}}',
                                 headers={"Content-Type": "application/json", "Retry-After": "90"})
            return _FakeResp(200, b'{"choices":[{"message":{"content":"ok-from-3"}}]}')

        with mock.patch.object(routing.http_pool, "open_pooled_request", side_effect=fake_open), \
             mock.patch.object(routing.time, "sleep") as sleep_mock:
            status, hdrs, stream, err = routing.relay_upstream_open(
                "nvidia", "chat/completions", "POST", b'{"model":"meta/llama-3.3-70b-instruct","messages":[]}',
                {"Content-Type": "application/json", "X-CQb-Model-Id": mdl["id"]},
            )
            if stream:
                stream.close()

        self.assertEqual(status, 200, err)
        # Apenas 3 chamadas (1 por token), ZERO sleep no 429 pois havia token alternativo pronto!
        self.assertEqual(len(seen_auth), 3)
        sleep_mock.assert_not_called()
        self.assertEqual(hdrs.get("X-CQb-Token-Migrated"), "1")
        self.assertEqual(hdrs.get("X-CQb-Token-From"), "NV Token 1")
        self.assertEqual(hdrs.get("X-CQb-Token-To"), "NV Token 3")

        # Token 1 em quarentena permanente; Token 2 com reset_at calculado; Token 3 valido com last_used_at
        r1 = providers.get_credential_row(c1["id"])
        r2 = providers.get_credential_row(c2["id"])
        r3 = providers.get_credential_row(c3["id"])
        self.assertEqual(r1["status"], providers.STATE_INVALID_TOKEN)
        self.assertIsNone(r1["reset_at"])
        self.assertEqual(r2["status"], providers.STATE_RATE_LIMITED)
        self.assertIsNotNone(r2["reset_at"])
        self.assertEqual(r3["status"], providers.STATE_VALID)
        self.assertIsNotNone(r3["last_used_at"])

        # Proxima chamada vai direto ao Token 3 (1 unica chamada)
        seen_auth.clear()
        with mock.patch.object(routing.http_pool, "open_pooled_request", side_effect=fake_open):
            st2, _h2, s2, _e2 = routing.relay_upstream_open(
                "nvidia", "chat/completions", "POST", b'{"model":"meta/llama-3.3-70b-instruct","messages":[]}',
                {"Content-Type": "application/json", "X-CQb-Model-Id": mdl["id"]},
            )
            if s2:
                s2.close()
        self.assertEqual(st2, 200)
        self.assertEqual(len(seen_auth), 1)
        self.assertIn("OK-333", seen_auth[0])

        # Historico de migracoes e monitor foram gravados
        migs = token_router.list_migrations("nvidia")
        self.assertEqual(len(migs), 2)
        mon_evs = [e for e in monitor.list_events(kind="gateway") if e.get("agent") == "Motor de Tokens"]
        self.assertGreaterEqual(len(mon_evs), 2)

    def test_relay_returns_429_with_retry_after_when_all_tokens_in_cooldown(self):
        c1 = providers.add_credential("groq", "G1", "gsk-ONLY-1", priority=1)
        token_router.record_token_failure_and_migrate(
            "groq", providers.get_credential_row(c1["id"]),
            state=providers.STATE_RATE_LIMITED, http_status=429,
            headers={"Retry-After": "120"},
        )
        with mock.patch.object(routing.http_pool, "open_pooled_request") as net_mock:
            status, hdrs, stream, err = routing.relay_upstream_open(
                "groq", "chat/completions", "POST", b"{}", {"Content-Type": "application/json"},
            )
        self.assertEqual(status, 429)
        self.assertIsNone(stream)
        self.assertIn("Retry-After", hdrs)
        self.assertIn(b"cooldown", err or b"")
        net_mock.assert_not_called()

    def test_manual_migrate_recover_and_http_api(self):
        c1 = providers.add_credential("openrouter", "OR 1", "sk-or-111", priority=1)
        c2 = providers.add_credential("openrouter", "OR 2", "sk-or-222", priority=2)

        srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        base = "http://127.0.0.1:%d" % port
        try:
            with urllib.request.urlopen(base + "/api/token-router", timeout=5) as r:
                ov = json.loads(r.read().decode("utf-8"))
            self.assertEqual(ov["totals"]["providers_with_tokens"], 1)
            self.assertEqual(ov["providers"]["openrouter"]["active_credential"]["id"], c1["id"])
            self.assertEqual(ov["providers"]["openrouter"]["next_credential"]["id"], c2["id"])

            # Migracao manual via HTTP
            req = urllib.request.Request(
                base + "/api/token-router/openrouter/migrate",
                data=json.dumps({"reason": "manual_rotation"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as r:
                mig_resp = json.loads(r.read().decode("utf-8"))
            self.assertTrue(mig_resp["ok"])
            self.assertEqual(mig_resp["plan"]["active_credential"]["id"], c2["id"])

            # Rota especifica de um fornecedor
            with urllib.request.urlopen(base + "/api/token-router/openrouter", timeout=5) as r:
                one = json.loads(r.read().decode("utf-8"))
            self.assertEqual(one["active_credential"]["id"], c2["id"])
            self.assertGreaterEqual(len(one["migrations"]), 1)

            # Coloca c2 em cooldown e recupera via HTTP /recover
            token_router.record_token_failure_and_migrate(
                "openrouter", providers.get_credential_row(c2["id"]),
                state=providers.STATE_RATE_LIMITED, http_status=429, headers={"Retry-After": "180"},
            )
            req_rec = urllib.request.Request(
                base + "/api/token-router/openrouter/recover",
                data=json.dumps({"include_quarantined": False}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_rec, timeout=5) as r:
                rec = json.loads(r.read().decode("utf-8"))
            self.assertTrue(rec["ok"])
            self.assertEqual(rec["recovered"], 1)
            self.assertEqual(rec["plan"]["cooldown_count"], 0)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_ui_renders_token_router_panel_in_providers(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node ausente")
        text = (ROOT / "src" / "antigravity_plugin" / "ui.html").read_text(encoding="utf-8", errors="replace")

        def extract(name: str) -> str:
            start = text.find("function %s(" % name)
            self.assertGreater(start, 0, name)
            end = text.find("\n}\n", start)
            return text[start:end + 3]

        script = "\n".join([
            "function esc(s){return String(s==null?'':s).replace(/[&<>\"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[c]));}",
            "function ico(n){return '<i class=\"fas fa-'+n+'\"></i>';}",
            "function fmtDate(s){return s||'—';}",
            "function statusCred(s){return '<span>'+s+'</span>';}",
            "function filterProviders(){}",
            "const els={'tab-providers':{innerHTML:''}};",
            "const document={getElementById:(id)=>els[id]||null};",
            "const starsState={loaded:true,sortByStars:{}};",
            "const state={provSearch:'',openProviderCreds:'groq',providers:[{id:'groq',name:'GroqCloud',provider_type:'cloud',base_url:'https://api.groq.com/openai/v1',model_count:10,active_model_count:10,credential_count:2,enabled:true,builtin:true}],creds:{groq:[{id:'c1',label:'Token 1',status:'rate_limited',secret_mask:'gsk-***1',priority:1,enabled:true},{id:'c2',label:'Token 2',status:'valid',secret_mask:'gsk-***2',priority:2,enabled:true}]},tokenRouter:{providers:{groq:{provider_id:'groq',active_credential:{id:'c2',label:'Token 2',secret_mask:'gsk-***2'},next_credential:{id:'c1',label:'Token 1',secret_mask:'gsk-***1'},cooldown_count:1,next_recovery_at:'2027-01-01T15:05:00+00:00',profile:{label:'Reset por duração',description:'Interpreta durações'},tokens:[{id:'c1',role:'cooldown',remaining_cooldown_sec:95,reset_at:'2027-01-01T15:05:00+00:00',reset_source:'header:x-ratelimit-reset-requests'},{id:'c2',role:'primary',remaining_cooldown_sec:0}]}},migrations:[{provider_name:'GroqCloud',from_label:'Token 1',to_label:'Token 2',to_mask:'gsk-***2',reason_state:'rate_limited',outcome:'migrated',created_at:'2027-01-01T15:00:00Z',calculated_reset_at:'2027-01-01T15:05:00Z'}]}};",
            extract("providerSearchText"),
            extract("providerLogoUrl"),
            extract("renderTokenMigrationsBox"),
            extract("renderProviders"),
            "renderProviders();",
            "const html=els['tab-providers'].innerHTML;",
            "for(const needle of ['Motor de direcionamento:','Token 2','Ativo agora','Cooldown (1m 35s)','Migrar agora','Liberar cooldown','Migrações recentes do Motor de Tokens','Reset por duração']){",
            "  if(!html.includes(needle)) throw new Error('ausente na UI de Fornecedores: '+needle);",
            "}",
            "process.stdout.write('OK');",
        ])
        cp = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace")
        self.assertEqual(cp.returncode, 0, "renderProviders falhou: %s%s" % (cp.stdout, cp.stderr))
        self.assertEqual(cp.stdout, "OK")


if __name__ == "__main__":
    unittest.main(verbosity=2)
