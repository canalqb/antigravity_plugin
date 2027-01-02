"""Testes do nucleo do Antigravity plugin canalqb (somente stdlib)."""
from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


class PluginTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="apc-test-"))
        self.data = self.tmp / "data"
        self.data.mkdir()
        os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = str(self.data)
        os.environ["ANTIGRAVITY_WORKBUDDY_DIR"] = str(self.tmp / "workbuddy-ai")
        # Isola o opencode.jsonc: make_server() sincroniza o OpenCode ao iniciar.
        os.environ["ANTIGRAVITY_OPENCODE_CONFIG"] = str(self.tmp / "opencode.jsonc")
        from antigravity_plugin import db, paths
        self.paths = paths
        self.db = db
        db.init_db()
        db.set_setting("addon_data_dir", str(self.data / "addon-data"), "test")
        db.set_setting("web_port", "50996", "test")

    def tearDown(self):
        os.environ.pop("ANTIGRAVITY_PLUGIN_DATA_DIR", None)
        os.environ.pop("ANTIGRAVITY_WORKBUDDY_DIR", None)
        os.environ.pop("ANTIGRAVITY_OPENCODE_CONFIG", None)
        shutil.rmtree(self.tmp, ignore_errors=True)


class SecurityTests(PluginTestBase):
    def test_dpapi_roundtrip_and_mask(self):
        from antigravity_plugin import security
        token = "nvapi-teste-1234567890ABCD"
        enc = security.protect(token)
        self.assertTrue(enc.startswith("dpapi:") or enc.startswith("lkey:v1:") or enc.startswith("b64:"))
        self.assertNotIn(token, enc)
        self.assertEqual(security.unprotect(enc), token)
        self.assertEqual(security.mask_secret(token), "...ABCD")
        self.assertEqual(security.unprotect(""), "")


class ProviderCredentialTests(PluginTestBase):
    def test_builtin_providers_seeded(self):
        from antigravity_plugin import providers
        ids = {p["id"] for p in providers.list_providers()}
        for expected in ("nvidia", "tokenrouter", "openrouter", "huggingface", "ollama"):
            self.assertIn(expected, ids)

    def test_custom_provider_crud(self):
        from antigravity_plugin import providers
        p = providers.create_provider({"name": "Meu Provedor", "base_url": "https://exemplo.test/v1",
                                       "models_url": "https://exemplo.test/v1/models", "provider_type": "custom"})
        self.assertEqual(p["id"], "meu-provedor")
        providers.update_provider(p["id"], {"notes": "teste"})
        self.assertEqual(providers.get_provider(p["id"])["notes"], "teste")
        providers.delete_provider(p["id"])
        self.assertIsNone(providers.get_provider(p["id"]))

    def test_credentials_masked_crud_and_priority(self):
        from antigravity_plugin import providers
        c1 = providers.add_credential("nvidia", "primeira", "nvapi-AAAA1111", priority=20)
        c2 = providers.add_credential("nvidia", "segunda", "nvapi-BBBB2222", priority=5)
        self.assertNotIn("secret", c1)
        listed = providers.list_credentials("nvidia")
        self.assertEqual(listed[0]["id"], c2["id"])
        for item in listed:
            self.assertNotIn("secret", item)
        self.assertEqual(providers.get_credential_secret(c1["id"]), "nvapi-AAAA1111")
        picked = providers.pick_credential("nvidia")
        self.assertEqual(picked["id"], c2["id"])
        providers.update_credential(c2["id"], {"enabled": False, "label": "off"})
        picked = providers.pick_credential("nvidia")
        self.assertEqual(picked["id"], c1["id"])
        providers.delete_credential(c1["id"])
        self.assertFalse(any(x["id"] == c1["id"] for x in providers.list_credentials("nvidia")))

    def test_validate_credential_success_mocked(self):
        from antigravity_plugin import providers
        cred = providers.add_credential("nvidia", "ok", "nvapi-OK-9999", priority=1)
        with mock.patch.object(providers, "http_request", return_value=(200, {"data": [{"id": "x"}]}, {})):
            res = providers.validate_credential(cred["id"])
        self.assertEqual(res["status"], providers.STATE_VALID)
        row = providers.get_credential_row(cred["id"])
        self.assertEqual(row["status"], "valid")

    def test_classify_errors(self):
        from antigravity_plugin import providers
        cases = {
            400: providers.STATE_CONFIG_ERROR,
            401: providers.STATE_INVALID_TOKEN,
            402: providers.STATE_NO_CREDITS,
            404: providers.STATE_MODEL_UNAVAILABLE,
            408: providers.STATE_TIMEOUT,
            422: providers.STATE_CONFIG_ERROR,
            503: providers.STATE_MODEL_UNAVAILABLE,
        }
        for code, state in cases.items():
            self.assertEqual(providers.classify_error(code, "")[0], state, code)
        self.assertEqual(providers.classify_error(429, "rate limit")[0], providers.STATE_RATE_LIMITED)
        self.assertEqual(providers.classify_error(429, "daily quota exceeded")[0], providers.STATE_QUOTA)
        self.assertEqual(providers.classify_error(403, "insufficient credits")[0], providers.STATE_QUOTA)
        self.assertEqual(providers.classify_error(403, "forbidden model")[0], providers.STATE_MODEL_NO_ACCESS)

    def test_classify_degraded_function_as_model_unavailable(self):
        from antigravity_plugin import providers
        body = '{"error":{"message":"Function id \'847b6e53-0133-452d-ab85-d7acf3ace723\': DEGRADED function cannot be invoked"}}'
        state, msg = providers.classify_error(400, body)
        self.assertEqual(state, providers.STATE_MODEL_UNAVAILABLE)
        self.assertIn("indispon", msg.lower())
        state, msg = providers.classify_error(400, '{"error":{"message":"The requested model \'x/y\' is not supported by any provider you have enabled.","code":"model_not_supported"}}')
        self.assertEqual(state, providers.STATE_MODEL_NOT_SUPPORTED)
        self.assertIn("suportado", msg.lower())
        state, msg = providers.classify_error(403, '{"error":{"message":"To use free AI Gateway credit, add a credit card in the Vercel dashboard at https://vercel.com/x/~/ai-gateway?modal=add-credit-card.","code":403}}')
        self.assertEqual(state, providers.STATE_ACCOUNT_SETUP)
        self.assertIn("vercel", msg.lower())
        self.assertIn("cartao", msg.lower())
        state, msg = providers.classify_error(403, '{"error":{"message":"Management key does not have permission for this request","code":403}}')
        self.assertEqual(state, providers.STATE_MODEL_NO_ACCESS)
        self.assertIn("management key", msg.lower())
        self.assertIn("api key", msg.lower())
        state, msg = providers.classify_error(410, '{"error":{"message":"The model has reached its end of life and is no longer available."}}')
        self.assertEqual(state, providers.STATE_MODEL_UNAVAILABLE)
        self.assertIn("410", msg)

    def test_degraded_model_does_not_poison_credentials_or_retry_tokens(self):
        from antigravity_plugin import providers, routing
        c1 = providers.add_credential("nvidia", "c1", "nvapi-AAAA1111", priority=1)
        c2 = providers.add_credential("nvidia", "c2", "nvapi-BBBB2222", priority=2)
        m = providers.create_custom_model("nvidia", {"external_model_id": "nvidia/mock-chat-model",
                                                    "display_name": "Mock"})
        body = '{"error":{"message":"Function id \'x\': DEGRADED function cannot be invoked"}}'
        def boom(*args, **kwargs):
            raise providers.HttpError(400, body)
        with mock.patch.object(providers, "http_request", side_effect=boom) as mocked:
            res = routing.test_model(m["id"])
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], providers.STATE_MODEL_UNAVAILABLE)
        self.assertEqual(mocked.call_count, 1)
        self.assertNotEqual(providers.get_credential_row(c1["id"])["status"], providers.STATE_MODEL_UNAVAILABLE)
        self.assertNotEqual(providers.get_credential_row(c2["id"])["status"], providers.STATE_MODEL_UNAVAILABLE)
        self.assertEqual(providers.get_model(m["id"])["test_status"], providers.STATE_MODEL_UNAVAILABLE)

    def test_relay_merges_configured_model_payload(self):
        from antigravity_plugin import providers, routing
        m = providers.create_custom_model("tokenrouter", {"external_model_id": "teste/modelo-payload",
                                                         "display_name": "Payload Teste"})
        raw = b'{"model":"teste/modelo-payload","messages":[{"role":"user","content":"oi"}]}'
        self.assertEqual(routing.apply_relay_model_payload("tokenrouter", raw), raw)
        providers.update_model_config(m["id"], {"payload": {"thinking": {"type": "disabled"}}})
        merged = json.loads(routing.apply_relay_model_payload("tokenrouter", raw).decode("utf-8"))
        self.assertEqual(merged["messages"], [{"role": "user", "content": "oi"}])
        self.assertEqual(merged["thinking"], {"type": "disabled"})

    def test_unavailable_model_keeps_unavailable_after_timeout(self):
        from antigravity_plugin import providers, routing
        providers.add_credential("nvidia", "c1", "nvapi-AAAA1111", priority=1)
        m = providers.create_custom_model("nvidia", {"external_model_id": "nvidia/modelo-timeout",
                                                    "display_name": "Timeout"})
        conn = self.db.connect()
        conn.execute("UPDATE models SET availability_status='unavailable' WHERE id=?", (m["id"],))
        conn.commit(); conn.close()
        with mock.patch.object(providers, "http_request", side_effect=TimeoutError("Tempo esgotado")):
            res = routing.test_model(m["id"])
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], providers.STATE_TIMEOUT)
        self.assertEqual(providers.get_model(m["id"])["availability_status"], "unavailable")

    def test_video_detector_reports_incompatible_api_without_calling_provider(self):
        from antigravity_plugin import providers, routing
        providers.add_credential("nvidia", "c1", "nvapi-AAAA1111", priority=1)
        m = providers.create_custom_model("nvidia", {"external_model_id": "nvidia/ai-synthetic-video-detector",
                                                    "display_name": "Detector"})
        with mock.patch.object(providers, "http_request") as mocked:
            res = routing.test_model(m["id"])
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], providers.STATE_UNSUPPORTED_API)
        self.assertIn("video", res["message"].lower())
        self.assertIn("gRPC".lower(), res["message"].lower())
        self.assertEqual(mocked.call_count, 0)
        self.assertEqual(providers.get_model(m["id"])["test_status"], providers.STATE_UNSUPPORTED_API)

    def test_model_test_marks_availability_and_sync_preserves_failure(self):
        from antigravity_plugin import providers, routing
        providers.add_credential("nvidia", "c1", "nvapi-AAAA1111", priority=1)
        m = providers.create_custom_model("nvidia", {"external_model_id": "nvidia/modelo-teste",
                                                    "display_name": "Modelo Teste"})
        ok_resp = (200, {"choices": [{"message": {"content": "pong"}}]}, {})
        with mock.patch.object(providers, "http_request", return_value=ok_resp):
            r = routing.test_model(m["id"])
        self.assertTrue(r["ok"])
        self.assertEqual(providers.get_model(m["id"])["availability_status"], "available")
        with mock.patch.object(providers, "http_request",
                               side_effect=providers.HttpError(400, '{"error":{"message":"Function id x: DEGRADED function cannot be invoked"}}')):
            r = routing.test_model(m["id"])
        self.assertFalse(r["ok"])
        self.assertEqual(providers.get_model(m["id"])["availability_status"], "unavailable")
        fetched = [{"external_model_id": "nvidia/modelo-teste", "display_name": "Modelo Teste",
                    "description": "", "capabilities": ["text"], "context_window": None, "input_limit": None,
                    "output_limit": None, "pricing_metadata": {}, "source_metadata": {}}]
        with mock.patch.object(providers, "fetch_provider_models", return_value=fetched):
            providers.sync_provider("nvidia", origin="test")
        self.assertEqual(providers.get_model(m["id"])["availability_status"], "unavailable")


class ModelSyncPreferenceTests(PluginTestBase):
    def test_custom_model_and_config_validation(self):
        from antigravity_plugin import providers
        m = providers.create_custom_model("nvidia", {"external_model_id": "teste/modelo", "display_name": "Modelo Teste",
                                                    "context_window": 8192, "output_limit": 2048})
        detail = providers.get_model(m["id"])
        self.assertEqual(detail["display_name"], "Modelo Teste")
        cfg = providers.update_model_config(m["id"], {"timeout": 5000, "payload": {"temperature": 0.1},
                                                      "invoke_url": "https://exemplo/v1/chat/completions"})
        self.assertEqual(cfg["timeout"], 5000)
        self.assertEqual(cfg["payload"], {"temperature": 0.1})
        self.assertEqual(cfg["version"], 2)
        with self.assertRaises(ValueError):
            providers.update_model_config(m["id"], {"payload": "{invalido"})
        with self.assertRaises(ValueError):
            providers.update_model_config(m["id"], {"timeout": 0})
        reset = providers.reset_model_config(m["id"])
        self.assertEqual(reset["timeout"], 1800000)
        self.assertEqual(reset["payload"], {})

    def test_preference_and_fallbacks(self):
        from antigravity_plugin import providers, routing
        m1 = providers.create_custom_model("nvidia", {"external_model_id": "m1", "display_name": "M1"})
        m2 = providers.create_custom_model("nvidia", {"external_model_id": "m2", "display_name": "M2"})
        pref = routing.set_preference("programming", m1["id"], [m2["id"], m1["id"]], automatic_failover=True)
        self.assertEqual(pref["task_type"], "programming")
        self.assertEqual(pref["fallback_model_ids"], [m2["id"]])
        self.assertEqual(routing.list_preferences()[0]["primary_model_id"], m1["id"])

    def test_sync_carencia_and_error_keeps_catalog(self):
        from antigravity_plugin import providers
        pid = "custom-sync"
        providers.create_provider({"id": pid, "name": "Sync Teste", "base_url": "https://sync.test/v1",
                                   "models_url": "https://sync.test/v1/models", "provider_type": "custom"})
        providers.add_credential(pid, "t1", "sk-sync-1111")
        batch1 = [
            {"external_model_id": "m/a", "display_name": "A", "description": "", "capabilities": ["text"],
             "context_window": 1000, "input_limit": None, "output_limit": 100,
             "pricing_metadata": {}, "source_metadata": {}},
            {"external_model_id": "m/b", "display_name": "B", "description": "", "capabilities": ["text"],
             "context_window": 1000, "input_limit": None, "output_limit": 100,
             "pricing_metadata": {}, "source_metadata": {}},
        ]
        with mock.patch.object(providers, "fetch_provider_models", return_value=batch1):
            r = providers.sync_provider(pid)
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["added"], 2)
        # segunda sincronizacao: b ausente (1a falta -> continua disponivel)
        with mock.patch.object(providers, "fetch_provider_models", return_value=batch1[:1]):
            r = providers.sync_provider(pid)
        models = {m["external_model_id"]: m for m in providers.list_models({"provider": pid})}
        self.assertEqual(models["m/b"]["availability_status"], "available")
        self.assertEqual(models["m/b"]["missing_sync_count"], 1)
        # terceira: b ausente de novo -> indisponivel
        with mock.patch.object(providers, "fetch_provider_models", return_value=batch1[:1]):
            providers.sync_provider(pid)
        models = {m["external_model_id"]: m for m in providers.list_models({"provider": pid})}
        self.assertEqual(models["m/b"]["availability_status"], "unavailable")
        # erro de rede: preserva catalogo
        with mock.patch.object(providers, "fetch_provider_models", side_effect=ConnectionError("sem rede")):
            r = providers.sync_provider(pid)
        self.assertEqual(r["status"], "error")
        self.assertEqual(len(providers.list_models({"provider": pid})), 2)

    def test_provider_ordering_most_recent_first(self):
        from antigravity_plugin import providers
        # Novo fornecedor custom deve ir para o primeiro lugar
        p1 = providers.create_provider({"name": "Alpha Custom", "base_url": "https://a.test/v1"})
        self.assertEqual(providers.list_providers()[0]["id"], p1["id"])
        # Outro fornecedor criado depois assume o primeiro lugar
        p2 = providers.create_provider({"name": "Beta Custom", "base_url": "https://b.test/v1"})
        self.assertEqual(providers.list_providers()[0]["id"], p2["id"])
        # Editar fornecedor antigo move ele para o primeiro lugar
        providers.update_provider("tokenrouter", {"notes": "editado agora"})
        self.assertEqual(providers.list_providers()[0]["id"], "tokenrouter")
        # Adicionar token em outro fornecedor move esse fornecedor para o primeiro lugar
        cred = providers.add_credential("nvidia", "", "nvapi-REC-1111")
        self.assertEqual(cred["label"], "Token 1")
        self.assertEqual(providers.list_providers()[0]["id"], "nvidia")
        # Substituir token em p1 move p1 para o primeiro lugar e limpa erro antigo
        c1 = providers.add_credential(p1["id"], "t1", "sk-OLD-0001")
        providers._update_credential_result(c1["id"], providers.STATE_QUOTA, "403", "erro antigo")
        updated = providers.update_credential(c1["id"], {"token": "sk-NEW-9999"})
        self.assertEqual(updated["status"], providers.STATE_UNTESTED)
        self.assertIsNone(updated["last_error_message_safe"])
        self.assertIsNone(updated["last_error_code"])
        self.assertEqual(providers.list_providers()[0]["id"], p1["id"])

    def test_tokenrouter_errors_detail_and_maintenance(self):
        from antigravity_plugin import providers, routing
        c1 = providers.add_credential("tokenrouter", "t1", "sk-TR-1111", priority=1)
        c2 = providers.add_credential("tokenrouter", "t2", "sk-TR-2222", priority=2)
        m = providers.create_custom_model("tokenrouter", {
            "external_model_id": "deepseek/deepseek-v4.1-flash-1214-free",
            "display_name": "DeepSeek Free",
        })
        # 503 model_maintenance: classifica como indisponivel/manutencao sem envenenar credenciais nem tentar o 2o token
        maint_payload = {
            "error": {
                "message": "This model is undergoing maintenance. Please try again later.",
                "type": "server_error",
                "code": "model_maintenance",
            }
        }
        err503 = providers.HttpError(503, json.dumps(maint_payload))
        err503.payload = maint_payload
        with mock.patch.object(providers, "http_request", side_effect=err503) as mocked:
            res = routing.test_model(m["id"])
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], providers.STATE_MODEL_UNAVAILABLE)
        self.assertIn("manutencao", res["message"].lower())
        self.assertEqual(mocked.call_count, 1)
        self.assertEqual(providers.get_credential_row(c1["id"])["status"], providers.STATE_UNTESTED)
        self.assertEqual(providers.get_model(m["id"])["availability_status"], "unavailable")

        # 403 insufficient_user_quota com mensagem de topo: extrai mensagem completa, tenta todos os tokens,
        # e NAO trava o modelo como unavailable para sempre.
        quota_payload = {
            "error": {"message": "Insufficient balance.", "code": "insufficient_user_quota"},
            "message": "Your account quota is running low ($0.00), Please recharge to continue using the service.",
        }
        err403 = providers.HttpError(403, json.dumps(quota_payload))
        err403.payload = quota_payload
        with mock.patch.object(providers, "http_request", side_effect=err403) as mocked:
            res2 = routing.test_model(m["id"])
        self.assertFalse(res2["ok"])
        self.assertEqual(res2["status"], providers.STATE_QUOTA)
        self.assertIn("Your account quota is running low ($0.00)", res2["message"])
        self.assertIn("2 token(s) testados", res2["message"])
        self.assertEqual(mocked.call_count, 2)
        self.assertEqual(providers.get_model(m["id"])["availability_status"], "available")

    def test_model_test_no_cross_model_failover_and_credential_policy_first(self):
        from antigravity_plugin import providers, routing
        providers.add_credential("tokenrouter", "t1", "sk-TR-1111", priority=1)
        providers.add_credential("tokenrouter", "t2", "sk-TR-2222", priority=2)
        providers.add_credential("nvidia", "n1", "nvapi-OK-1111", priority=1)
        m_bad = providers.create_custom_model("tokenrouter", {"external_model_id": "deepseek/bad"})
        m_ok = providers.create_custom_model("nvidia", {"external_model_id": "nvidia/ok"})
        routing.set_preference("general", m_bad["id"], [m_ok["id"]], automatic_failover=True)
        # Mesmo com fallback configurado em general, test_model NAO deve aprovar m_bad via fallback m_ok
        err401 = providers.HttpError(401, '{"error":{"message":"Unauthorized"}}')
        err401.payload = {"error": {"message": "Unauthorized"}}
        with mock.patch.object(providers, "http_request", side_effect=err401):
            res = routing.test_model(m_bad["id"])
        self.assertFalse(res["ok"])
        self.assertEqual(providers.get_model(m_bad["id"])["tested"], 0)
        # credential_policy = 'first' tenta apenas 1 token
        providers.update_model_config(m_bad["id"], {"credential_policy": "first"})
        with mock.patch.object(providers, "http_request", side_effect=err401) as mocked:
            routing.test_model(m_bad["id"])
        self.assertEqual(mocked.call_count, 1)

    def test_sync_provider_failover_across_credentials(self):
        from antigravity_plugin import providers
        c_bad = providers.add_credential("tokenrouter", "bad", "sk-BAD-1111", priority=1)
        providers.add_credential("tokenrouter", "good", "sk-GOOD-2222", priority=2)
        calls = []
        def fake_fetch(prov, secret):
            calls.append(secret)
            if secret == "sk-BAD-1111":
                err = providers.HttpError(401, '{"error":{"message":"Unauthorized"}}')
                err.payload = {"error": {"message": "Unauthorized"}}
                raise err
            return [{"external_model_id": "deepseek/ok", "display_name": "OK", "description": "",
                     "capabilities": ["text"], "context_window": None, "input_limit": None,
                     "output_limit": None, "pricing_metadata": {}, "source_metadata": {}}]
        with mock.patch.object(providers, "fetch_provider_models", side_effect=fake_fetch):
            res = providers.sync_provider("tokenrouter")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["added"], 1)
        self.assertEqual(calls, ["sk-BAD-1111", "sk-GOOD-2222"])
        self.assertEqual(providers.get_credential_row(c_bad["id"])["status"], providers.STATE_INVALID_TOKEN)

    def test_auto_priority_and_quota_failover_to_second_token(self):
        from antigravity_plugin import providers, routing
        # Sem informar prioridade: atribuicao automatica 1, 2, 3
        c1 = providers.add_credential("tokenrouter", "", "sk-QUOTA-1111")
        c2 = providers.add_credential("tokenrouter", "", "sk-VALID-2222")
        c3 = providers.add_credential("tokenrouter", "", "sk-BACKUP-3333")
        self.assertEqual([c1["priority"], c2["priority"], c3["priority"]], [1, 2, 3])
        self.assertEqual([c1["label"], c2["label"], c3["label"]], ["Token 1", "Token 2", "Token 3"])

        m = providers.create_custom_model("tokenrouter", {"external_model_id": "deepseek/free-model"})
        seen_auth = []

        def fake_http(method, url, headers=None, body=None, timeout=60.0):
            auth = (headers or {}).get("Authorization", "")
            seen_auth.append(auth)
            if "sk-QUOTA-1111" in auth:
                p = {"error": {"message": "Insufficient balance.", "code": "insufficient_user_quota"}}
                err = providers.HttpError(403, json.dumps(p))
                err.payload = p
                raise err
            return 200, {"choices": [{"message": {"content": "ok-from-token-2"}}]}, {}

        with mock.patch.object(providers, "http_request", side_effect=fake_http):
            res = routing.test_model(m["id"])

        self.assertTrue(res["ok"])
        self.assertEqual(res["credential_id"], c2["id"])
        self.assertTrue(res["credential_rotated"])
        self.assertEqual(res["rotated_from"], "Token 1")
        self.assertEqual(res["reply_excerpt"], "ok-from-token-2")
        self.assertEqual(len(seen_auth), 2)
        self.assertEqual(providers.get_credential_row(c1["id"])["status"], providers.STATE_QUOTA)
        self.assertEqual(providers.get_credential_row(c2["id"])["status"], providers.STATE_VALID)

        # Proxima chamada vai direto para o Token 2 saudavel (1 unica chamada)
        seen_auth.clear()
        with mock.patch.object(providers, "http_request", side_effect=fake_http):
            res2 = routing.test_model(m["id"])
        self.assertTrue(res2["ok"])
        self.assertEqual(len(seen_auth), 1)
        self.assertIn("sk-VALID-2222", seen_auth[0])

    def test_write_addon_models_uses_relay_for_multi_token_provider(self):
        from antigravity_plugin import providers, proxy_manager
        addon = self.tmp / "addon"
        (addon / "scripts").mkdir(parents=True)
        (addon / "dist").mkdir(parents=True)
        (addon / "scripts" / "desktop-service.mjs").write_text("// dummy", encoding="utf-8")
        (addon / "dist" / "standaloneService.js").write_text("// dummy", encoding="utf-8")
        self.db.set_setting("addon_path", str(addon), "test")
        providers.add_credential("tokenrouter", "", "sk-T1-1111")
        providers.add_credential("tokenrouter", "", "sk-T2-2222")
        providers.create_custom_model("tokenrouter", {"external_model_id": "deepseek/free-model"})
        res = proxy_manager.write_addon_models()
        self.assertTrue(res["ok"])
        data = json.loads((self.data / "addon-data" / "custom_models.json").read_text(encoding="utf-8"))
        self.assertEqual(len(data["models"]), 1)
        self.assertEqual(data["models"][0]["apiUrl"], "http://127.0.0.1:50996/relay/tokenrouter")
        self.assertEqual(data["models"][0]["apiKey"], "none")
        self.assertTrue(data["models"][0]["allowUnauthorized"])

    def test_duplicate_tokens_accepted_and_deduplicated_on_insert_replace_and_startup(self):
        from antigravity_plugin import db, providers, security, server
        # 1. Inserir token repetido no mesmo fornecedor: aceita e remove a duplicidade preservando prioridade 1
        c1 = providers.add_credential("tokenrouter", "Primeiro", "sk-DUP-1111")
        self.assertEqual(c1["priority"], 1)
        self.assertEqual(c1["duplicates_removed"], 0)
        c2 = providers.add_credential("tokenrouter", "Segundo", "sk-OUTRO-2222")
        self.assertEqual(c2["priority"], 2)
        c3 = providers.add_credential("tokenrouter", "Reinserido", "sk-DUP-1111")
        self.assertEqual(c3["duplicates_removed"], 1)
        self.assertEqual(c3["priority"], 1)  # herdou a menor prioridade do grupo duplicado
        listed = providers.list_credentials("tokenrouter")
        self.assertEqual(len(listed), 2)
        self.assertEqual([c["id"] for c in listed], [c3["id"], c2["id"]])

        # Mesmo token em OUTRO fornecedor nao e tratado como duplicidade
        other = providers.add_credential("nvidia", "OutroProv", "sk-DUP-1111")
        self.assertEqual(other["duplicates_removed"], 0)
        self.assertEqual(len(providers.list_credentials("tokenrouter")), 2)
        self.assertEqual(len(providers.list_credentials("nvidia")), 1)

        # 2. Trocar token para um valor ja existente no mesmo fornecedor remove a duplicidade
        upd = providers.update_credential(c2["id"], {"token": "sk-DUP-1111"})
        self.assertEqual(upd["duplicates_removed"], 1)
        self.assertEqual(len(providers.list_credentials("tokenrouter")), 1)

        # 3. Duplicidades preexistentes no banco sao limpas automaticamente ao iniciar/reiniciar o servidor
        conn = db.connect()
        ts = db.now_iso()
        try:
            conn.execute(
                """INSERT INTO credentials
                (id, provider_id, label, secret, secret_mask, priority, status, enabled, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,1,?,?)""",
                ("cred_legacy_dup", "tokenrouter", "Legado", security.protect("sk-DUP-1111"), "...1111",
                 99, providers.STATE_UNTESTED, ts, ts),
            )
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(len(providers.list_credentials("tokenrouter")), 2)
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        httpd = server.make_server("127.0.0.1", port)
        httpd.server_close()
        remaining = providers.list_credentials("tokenrouter")
        self.assertEqual(len(remaining), 1)
        self.assertNotEqual(remaining[0]["id"], "cred_legacy_dup")

    def test_antigravity_models_curation_and_free_release(self):
        from antigravity_plugin import providers, proxy_manager
        addon = self.tmp / "addon"
        (addon / "scripts").mkdir(parents=True)
        (addon / "dist").mkdir(parents=True)
        (addon / "scripts" / "desktop-service.mjs").write_text("// dummy", encoding="utf-8")
        (addon / "dist" / "standaloneService.js").write_text("// dummy", encoding="utf-8")
        self.db.set_setting("addon_path", str(addon), "test")

        providers.add_credential("openrouter", "or1", "sk-or-1111")
        # Sincroniza 1 modelo free e 1 pago no OpenRouter
        batch = [
            {"external_model_id": "deepseek/r1:free", "display_name": "DeepSeek R1 (free)",
             "description": "", "capabilities": ["text"], "context_window": 32768,
             "input_limit": None, "output_limit": 4096,
             "pricing_metadata": {"prompt": "0", "completion": "0"}, "source_metadata": {}},
            {"external_model_id": "openai/gpt-pro", "display_name": "GPT Pro",
             "description": "", "capabilities": ["text"], "context_window": 128000,
             "input_limit": None, "output_limit": 8192,
             "pricing_metadata": {"prompt": "0.000005", "completion": "0.000015"}, "source_metadata": {}},
        ]
        with mock.patch.object(providers, "fetch_provider_models", return_value=batch):
            providers.sync_provider("openrouter")

        models = {m["external_model_id"]: m for m in providers.list_models({"provider": "openrouter"})}
        self.assertTrue(models["deepseek/r1:free"]["is_free"])
        self.assertFalse(models["openai/gpt-pro"]["is_free"])

        # Liberar apenas modelos free para o Antigravity
        r_free = providers.enable_free_models_in_antigravity(only_with_credentials=True)
        self.assertEqual(r_free["added"], 1)
        with mock.patch.object(proxy_manager, "_addon_crypto", side_effect=lambda op, vals: ["local-gcm:ENC" for _ in vals]):
            w1 = proxy_manager.write_addon_models()
        self.assertTrue(w1["ok"])
        self.assertEqual(w1["count"], 1)
        exported = json.loads((self.data / "addon-data" / "custom_models.json").read_text(encoding="utf-8"))["models"]
        self.assertEqual([e["externalModelName"] for e in exported], ["deepseek/r1:free"])

        # Adicionar modelo pago manualmente e depois remover o free
        providers.set_antigravity_models([models["openai/gpt-pro"]["id"]], True)
        providers.set_antigravity_models([models["deepseek/r1:free"]["id"]], False)
        with mock.patch.object(proxy_manager, "_addon_crypto", side_effect=lambda op, vals: ["local-gcm:ENC" for _ in vals]):
            w2 = proxy_manager.write_addon_models()
        self.assertEqual(w2["count"], 1)
        exported2 = json.loads((self.data / "addon-data" / "custom_models.json").read_text(encoding="utf-8"))["models"]
        self.assertEqual([e["externalModelName"] for e in exported2], ["openai/gpt-pro"])

        # Limpar listagem deixa 0 modelos exportados
        providers.clear_antigravity_models()
        with mock.patch.object(proxy_manager, "_addon_crypto", side_effect=lambda op, vals: ["local-gcm:ENC" for _ in vals]):
            w3 = proxy_manager.write_addon_models()
        self.assertEqual(w3["count"], 0)

    def test_antigravity_tab_syncs_existing_custom_models_json_entries(self):
        from antigravity_plugin import providers
        providers.add_credential("nvidia", "n1", "nvapi-1111")
        providers.add_credential("tokenrouter", "t1", "sk-TR-1111")
        addon_dir = self.data / "addon-data"
        addon_dir.mkdir(parents=True, exist_ok=True)
        # Simula modelos ja existentes no Antigravity IDE (incluindo um via relay e um ainda ausente no banco)
        cm_data = {
            "models": [
                {
                    "name": "models/nvidia-mistralai-mistral-large-4-1t-a52b",
                    "displayName": "Mistral Large 4 1T (recomendado)",
                    "provider": "nvidia",
                    "apiFormat": "openai",
                    "apiUrl": "http://127.0.0.1:50998/relay/nvidia",
                    "apiKey": "none",
                    "externalModelName": "mistralai/mistral-large-4-1t-a52b",
                    "enabled": True,
                },
                {
                    "name": "models/tokenrouter-deepseek-deepseek-v4.1-flash-1214-free",
                    "displayName": "deepseek/deepseek-v4.1-flash-1214-free",
                    "provider": "custom",
                    "apiFormat": "openai",
                    "apiUrl": "https://api.tokenrouter.com/v1",
                    "apiKey": "local-gcm:FAKE",
                    "externalModelName": "deepseek/deepseek-v4.1-flash-1214-free",
                    "enabled": True,
                },
            ]
        }
        (addon_dir / "custom_models.json").write_text(json.dumps(cm_data), encoding="utf-8")

        st = providers.list_antigravity_models_state()
        self.assertEqual(st["in_file_count"], 2)
        self.assertEqual(st["synced_imported"], 2)
        in_file = [m for m in st["models"] if m.get("in_antigravity_file")]
        self.assertEqual(len(in_file), 2)
        exts = {m["external_model_id"] for m in in_file}
        self.assertIn("mistralai/mistral-large-4-1t-a52b", exts)
        self.assertIn("deepseek/deepseek-v4.1-flash-1214-free", exts)
        # Devem aparecer primeiro na ordenacao da aba
        self.assertTrue(st["models"][0]["in_antigravity_file"])
        self.assertTrue(st["models"][1]["in_antigravity_file"])

    def test_unavailable_model_auto_retest_hourly_and_recovery(self):
        from datetime import datetime, timedelta, timezone
        from antigravity_plugin import db, notifications, providers, routing

        providers.add_credential("tokenrouter", "t1", "sk-TR-1111")
        m = providers.create_custom_model("tokenrouter", {"external_model_id": "deepseek/maint-model"})
        # Modelo incompativel (gRPC video) nunca entra no re-teste automatico
        providers.add_credential("nvidia", "n1", "nvapi-1111")
        m_vid = providers.create_custom_model("nvidia", {"external_model_id": "nvidia/ai-synthetic-video-detector"})
        r_vid = routing.test_model(m_vid["id"])
        self.assertFalse(r_vid["auto_retest_scheduled"])

        # 1. Falha com 503 maintenance -> marca indisponivel e agenda re-teste automatico de 60 min
        maint = providers.HttpError(503, '{"error":{"message":"This model is undergoing maintenance.","code":"model_maintenance"}}')
        maint.payload = {"error": {"message": "This model is undergoing maintenance.", "code": "model_maintenance"}}
        with mock.patch.object(providers, "http_request", side_effect=maint):
            r_fail = routing.test_model(m["id"])
        self.assertFalse(r_fail["ok"])
        self.assertTrue(r_fail["auto_retest_scheduled"])
        self.assertEqual(r_fail["auto_retest_interval_min"], 60)
        self.assertEqual(providers.get_model(m["id"])["availability_status"], "unavailable")

        # 2. Antes de completar 1 hora, o re-teste automatico NAO executa chamada (evita spam)
        with mock.patch.object(providers, "http_request") as mocked:
            r_early = routing.retest_unavailable_models(min_interval_minutes=60, force=False)
        self.assertEqual(r_early["checked"], 0)
        self.assertEqual(mocked.call_count, 0)

        # 3. Apos 1 hora (65 min atras), o re-teste automatico roda e recupera o modelo
        old_ts = (datetime.now(timezone.utc) - timedelta(minutes=65)).isoformat(timespec="microseconds")
        conn = db.connect()
        try:
            conn.execute("UPDATE models SET last_verified_at=? WHERE id=?", (old_ts, m["id"]))
            conn.commit()
        finally:
            conn.close()

        ok_resp = (200, {"choices": [{"message": {"content": "voltou"}}]}, {})
        with mock.patch.object(providers, "http_request", return_value=ok_resp) as mocked:
            r_rec = routing.retest_unavailable_models(min_interval_minutes=60, force=False)
        self.assertEqual(r_rec["checked"], 1)
        self.assertEqual(r_rec["recovered"], 1)
        self.assertEqual(r_rec["still_unavailable"], 0)
        self.assertEqual(mocked.call_count, 1)
        self.assertEqual(providers.get_model(m["id"])["availability_status"], "available")
        self.assertEqual(providers.get_model(m["id"])["tested"], 1)
        self.assertTrue(any("Modelo recuperado" in n["title"] for n in notifications.list_notifications()))

    def test_workbuddy_sync_replicates_antigravity_selected_models_preserving_personal(self):
        from antigravity_plugin import editors, providers, proxy_manager

        wbdir = self.tmp / "wb-config"
        wbdir.mkdir()
        path = wbdir / "models.json"
        personal = {
            "id": "pessoal", "name": "Pessoal", "vendor": "Custom",
            "url": "https://exemplo.test/v1/chat/completions", "apiKey": "chave-pessoal",
        }
        old_managed = {
            "id": "antigo", "name": "Antigo", "vendor": "Custom",
            "url": "http://127.0.0.1:50996/v1/chat/completions", "apiKey": "none",
        }
        path.write_text(json.dumps([personal, old_managed]), encoding="utf-8")
        providers.add_credential("tokenrouter", "t1", "sk-TR-1111")
        m1 = providers.create_custom_model("tokenrouter", {
            "external_model_id": "deepseek/modelo-a", "display_name": "Modelo A",
            "context_window": 65536, "output_limit": 8192, "capabilities": ["text", "reasoning"],
        })
        m2 = providers.create_custom_model("tokenrouter", {
            "external_model_id": "deepseek/modelo-b", "display_name": "Modelo B",
            "context_window": 131072, "output_limit": 16384, "capabilities": ["text", "vision"],
            "show_in_antigravity": False,
        })
        self.db.set_setting("antigravity_models_curated", "1", "test")
        providers.set_antigravity_models([m1["id"]], True)
        providers.set_antigravity_models([m2["id"]], False)

        sync_file = {"matched_ids": set(), "display_by_id": {}}
        with mock.patch.object(editors, "_workbuddy_dir", return_value=wbdir), \
             mock.patch.object(proxy_manager, "sync_antigravity_models_from_file", return_value=sync_file):
            res = editors.sync_workbuddy_from_antigravity()
            self.assertTrue(res["ok"])
            self.assertFalse(res["skipped"])
            self.assertTrue(res["changed"])
            self.assertEqual(res["managed"], 1)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data[0], personal)
            self.assertEqual(len(data), 2)
            entry = data[1]
            self.assertEqual(entry["id"], "deepseek/modelo-a")
            self.assertEqual(entry["name"], "Modelo A")
            self.assertEqual(entry["vendor"], "Custom")
            self.assertTrue(entry["url"].endswith("/v1/chat/completions"))
            self.assertEqual(entry["apiKey"], "none")
            self.assertEqual(entry["maxInputTokens"], 65536)
            self.assertEqual(entry["maxOutputTokens"], 8192)
            self.assertTrue(entry["supportsReasoning"])
            self.assertEqual(entry["reasoning"]["defaultEffort"], "medium")
            self.assertTrue(entry["supportsToolCall"])
            self.assertFalse(entry["supportsImages"])
            self.assertEqual(entry["useCustomProtocol"], False)

            # Sem mudanças, não reescreve nem cria backup novo.
            res_same = editors.sync_workbuddy_from_antigravity()
            self.assertFalse(res_same["changed"])

            # Alterar a seleção no Antigravity reflete no WorkBuddy (mantendo a entrada pessoal).
            providers.set_antigravity_models([m2["id"]], True)
            providers.set_antigravity_models([m1["id"]], False)
            res2 = editors.sync_workbuddy_from_antigravity()
            self.assertTrue(res2["changed"])
            data2 = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual([x["id"] for x in data2], ["pessoal", "deepseek/modelo-b"])
            self.assertTrue(data2[1]["supportsImages"])
            self.assertFalse(data2[1]["supportsReasoning"])

    def test_workbuddy_sync_resolves_gateway_url_once_per_sync(self):
        """Regressao: a URL do gateway era resolvida por entrada (lendo o banco milhares de vezes)."""
        from antigravity_plugin import editors, providers, proxy_manager
        wbdir = self.tmp / "wb-config-fast"
        wbdir.mkdir()
        providers.add_credential("tokenrouter", "t1", "sk-TR-1111")
        ids = []
        for i in range(5):
            m = providers.create_custom_model("tokenrouter", {
                "external_model_id": "deepseek/modelo-fast-%d" % i,
                "display_name": "Modelo Fast %d" % i,
                "capabilities": ["text"],
            })
            ids.append(m["id"])
        self.db.set_setting("antigravity_models_curated", "1", "test")
        providers.set_antigravity_models(ids, True)
        sync_file = {"matched_ids": set(), "display_by_id": {}}
        with mock.patch.object(editors, "_workbuddy_dir", return_value=wbdir), \
             mock.patch.object(proxy_manager, "sync_antigravity_models_from_file", return_value=sync_file), \
             mock.patch.object(editors, "_gateway_chat_url", wraps=editors._gateway_chat_url) as gw:
            res = editors.sync_workbuddy_from_antigravity()
            self.assertTrue(res["ok"])
            self.assertEqual(res["managed"], 5)
            self.assertEqual(gw.call_count, 1)
            res2 = editors.sync_workbuddy_from_antigravity()
            self.assertFalse(res2["changed"])
            self.assertEqual(gw.call_count, 2)

    def test_kimi_sync_adds_gateway_provider_preserving_existing_config(self):
        import tomllib
        from antigravity_plugin import editors, providers, proxy_manager
        providers.add_credential("tokenrouter", "t1", "sk-TR-1111")
        m = providers.create_custom_model("tokenrouter", {
            "external_model_id": "deepseek/modelo-kimi", "display_name": "Modelo Kimi",
            "context_window": 65536, "capabilities": ["text", "reasoning"],
        })
        self.db.set_setting("antigravity_models_curated", "1", "test")
        providers.set_antigravity_models([m["id"]], True)
        cfg = self.tmp / "kimi-config.toml"
        cfg.write_text('default_model = "canalqb/deepseek/modelo-kimi"\n[providers.nvidia]\ntype = "openai"\nbase_url = "https://exemplo.test/v1"\napi_key = "teste"\n', encoding="utf-8")
        sync_file = {"matched_ids": set(), "display_by_id": {}}
        with mock.patch.object(editors, "_kimi_config_path", return_value=cfg), \
             mock.patch.object(editors, "_detect_ai_app", return_value=("/fake/kimi.exe", "CLI")), \
             mock.patch.object(proxy_manager, "sync_antigravity_models_from_file", return_value=sync_file):
            res = editors.sync_kimi_from_antigravity()
            self.assertTrue(res["ok"])
            self.assertTrue(res["changed"])
            self.assertEqual(res["models"], 1)
            text = cfg.read_text(encoding="utf-8")
            self.assertIn(editors.KIMI_BLOCK_BEGIN, text)
            self.assertIn("[providers.antigravity-canalqb]", text)
            self.assertIn("[models.\"canalqb/deepseek/modelo-kimi\"]", text)
            data = tomllib.loads(text)
            self.assertEqual(data["default_model"], "canalqb/deepseek/modelo-kimi")
            self.assertEqual(data["providers"]["nvidia"]["base_url"], "https://exemplo.test/v1")
            self.assertEqual(data["providers"]["antigravity-canalqb"]["type"], "openai")
            self.assertEqual(data["models"]["canalqb/deepseek/modelo-kimi"]["provider"], "antigravity-canalqb")
            self.assertEqual(data["models"]["canalqb/deepseek/modelo-kimi"]["model"], "deepseek/modelo-kimi")
            # Segunda execucao sem mudancas nao altera.
            res2 = editors.sync_kimi_from_antigravity()
            self.assertFalse(res2["changed"])
            self.assertEqual(cfg.read_text(encoding="utf-8"), text)

    def test_workbuddy_sync_is_skipped_when_not_detected(self):
        from antigravity_plugin import editors
        wbdir = self.tmp / "wb-ausente"
        with mock.patch.object(editors, "_workbuddy_dir", return_value=wbdir), \
             mock.patch.object(editors, "_workbuddy_detected", return_value=False):
            res = editors.sync_workbuddy_from_antigravity()
        self.assertTrue(res["skipped"])
        self.assertFalse((wbdir / "models.json").exists())

    def test_ai_apps_catalog_has_all_agents_detected_first_with_ratings(self):
        from antigravity_plugin import editors
        exe = self.tmp / "Antigravity IDE.exe"
        exe.write_text("", encoding="utf-8")
        claude_cli = self.tmp / "claude.exe"
        claude_cli.write_text("", encoding="utf-8")
        def fake_candidates(folders, exes):
            if "Antigravity IDE" in folders and "Antigravity IDE.exe" in exes:
                return [exe]
            return []
        def fake_which(command):
            if command == "claude":
                return str(claude_cli)
            return None
        extensions = [("saoudrizwan.claude-dev-3.0.0", str(self.tmp / "ext-cline"))]
        with mock.patch.object(editors, "_exe_candidates", side_effect=fake_candidates), \
             mock.patch.object(editors, "_detect_extra_path", return_value=""), \
             mock.patch.object(editors, "_cli_candidates", return_value=[]), \
             mock.patch.object(editors.shutil, "which", side_effect=fake_which), \
             mock.patch.object(editors, "_installed_extension_dirs", return_value=extensions), \
             mock.patch.object(editors, "_workbuddy_detected", return_value=False), \
             mock.patch.object(editors, "_opencode_detected", return_value=False):
            apps = editors.ai_apps_state()
        self.assertGreaterEqual(len(apps), 290)
        ids = {a["id"] for a in apps}
        self.assertIn("cline", ids)
        self.assertIn("github-copilot", ids)
        self.assertIn("antigravity", ids)
        self.assertIn("claude-code", ids)
        self.assertEqual(len(apps), len(ids))
        detected = [a for a in apps if a["detected"]]
        not_detected = [a for a in apps if not a["detected"]]
        self.assertEqual([a["id"] for a in detected], ["antigravity", "claude-code", "cline"])
        self.assertEqual(apps[:len(detected)], detected)
        self.assertEqual(detected[1]["detected_source"], "CLI")
        self.assertEqual(detected[2]["detected_source"], "extensão")
        self.assertTrue(all(a["logo"] for a in apps))
        self.assertTrue(all(a["website"].startswith("https://") for a in apps))
        self.assertTrue(all(1 <= a["rating"] <= 5 for a in apps))
        self.assertEqual(detected[0]["rating"], 5)
        self.assertEqual(detected[0]["rating_label"], "excelente")
        self.assertTrue(all("kind" in a and a["description"] for a in not_detected))

    def test_audio_speech_model_is_not_chat_compatible(self):
        from antigravity_plugin import providers, routing
        providers.add_credential("vercel", "v1", "vck_TESTE-1234")
        m = providers.create_custom_model("vercel", {
            "external_model_id": "fish-audio/s3-pro-free",
            "display_name": "S3 Pro Free",
            "capabilities": ["audio", "text"],
            "pricing_metadata": {"input": "0", "speech_input_character_cost": "0"},
        })
        found = next(x for x in providers.list_models({"provider": "vercel"}) if x["id"] == m["id"])
        self.assertFalse(found["chat_compatible"])
        self.assertIn("audio", providers.chat_incompatibility_reason(found).lower())
        with mock.patch.object(providers, "http_request") as mocked:
            res = routing.test_model(m["id"])
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], providers.STATE_UNSUPPORTED_API)
        self.assertEqual(mocked.call_count, 0)
        saved = providers.get_model(m["id"])
        self.assertEqual(saved["availability_status"], "unavailable")
        self.assertEqual(saved["test_status"], providers.STATE_UNSUPPORTED_API)

    def test_media_generation_model_is_not_chat_compatible(self):
        from antigravity_plugin import providers
        reason = providers.chat_incompatibility_reason({
            "external_model_id": "google/nano-banana-3/edit",
            "capabilities": ["media", "task:image-editing"],
        })
        self.assertIn("midia", reason.lower())
        self.assertEqual(providers.chat_incompatibility_reason({"external_model_id": "nvidia/llama-3.1-nemotron"}), "")

    def test_model_not_supported_is_permanent_and_not_auto_retested(self):
        from antigravity_plugin import db, providers, routing
        providers.add_credential("huggingface", "hf", "hf_TESTE-1234")
        m = providers.create_custom_model("huggingface", {
            "external_model_id": "deepseek-ai/DeepSeek-R1",
            "display_name": "deepseek-ai/DeepSeek-R1",
        })
        body = ('{"error":{"message":"The requested model \'deepseek-ai/DeepSeek-R1\' is not supported '
                'by any provider you have enabled.","code":"model_not_supported"}}')
        err = providers.HttpError(400, body)
        err.payload = {"error": {"message": "The requested model 'deepseek-ai/DeepSeek-R1' is not supported by any provider you have enabled.", "code": "model_not_supported"}}
        with mock.patch.object(providers, "http_request", side_effect=err):
            res = routing.test_model(m["id"])
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], providers.STATE_MODEL_NOT_SUPPORTED)
        self.assertFalse(res.get("auto_retest_scheduled", False))
        saved = providers.get_model(m["id"])
        self.assertEqual(saved["availability_status"], "unavailable")
        self.assertEqual(saved["test_status"], providers.STATE_MODEL_NOT_SUPPORTED)
        # Re-teste automatico ignora falha permanente de modelo nao suportado.
        old_ts = "2026-01-01T00:00:00+00:00"
        conn = db.connect()
        try:
            conn.execute("UPDATE models SET last_verified_at=? WHERE id=?", (old_ts, m["id"]))
            conn.commit()
        finally:
            conn.close()
        with mock.patch.object(providers, "http_request") as mocked:
            rt = routing.retest_unavailable_models(min_interval_minutes=1, force=False)
        self.assertEqual(rt["checked"], 0)
        self.assertEqual(mocked.call_count, 0)

    def test_tokenless_providers_are_inactive_without_validation_tests(self):
        from antigravity_plugin import providers, proxy_manager, routing
        # Fornecedores sem token ficam inativos e nao participam de testes de validacao.
        m_or = providers.create_custom_model("openrouter", {"external_model_id": "deepseek/r1:free"})
        m_llm7 = providers.create_custom_model("llm7", {"external_model_id": "gpt-free-open"})
        self.assertEqual(providers.get_model(m_or["id"])["availability_status"], "available")
        self.assertEqual(providers.get_model(m_llm7["id"])["availability_status"], "available")

        with mock.patch.object(providers, "http_request") as mocked:
            chk = routing.check_tokenless_providers()
        self.assertEqual(mocked.call_count, 0)
        self.assertEqual(chk["checked_providers"], 0)
        self.assertEqual(chk["tokenless_ok"], 0)
        self.assertGreaterEqual(chk["marked_unavailable"], 2)

        or_after = providers.get_model(m_or["id"])
        llm7_after = providers.get_model(m_llm7["id"])
        self.assertEqual(or_after["availability_status"], "unavailable")
        self.assertEqual(or_after["unavailable_reason"], "sem_token")
        self.assertEqual(llm7_after["availability_status"], "unavailable")
        self.assertEqual(llm7_after["unavailable_reason"], "sem_token")

        # Modelos sem token nao sao exportados para o custom_models.json.
        addon = self.tmp / "addon"
        (addon / "scripts").mkdir(parents=True)
        (addon / "dist").mkdir(parents=True)
        (addon / "scripts" / "desktop-service.mjs").write_text("// dummy", encoding="utf-8")
        (addon / "dist" / "standaloneService.js").write_text("// dummy", encoding="utf-8")
        self.db.set_setting("addon_path", str(addon), "test")
        w = proxy_manager.write_addon_models()
        self.assertTrue(w["ok"])
        exported = json.loads((self.data / "addon-data" / "custom_models.json").read_text(encoding="utf-8"))["models"]
        self.assertEqual(exported, [])

        # Ao adicionar token ativo em openrouter, o modelo 'sem_token' volta a ficar available automaticamente
        c = providers.add_credential("openrouter", "or1", "sk-or-OK-1111")
        self.assertEqual(providers.get_model(m_or["id"])["availability_status"], "available")
        # llm7 continua sem token e inativo
        self.assertEqual(providers.get_model(m_llm7["id"])["availability_status"], "unavailable")

        # Revalidacao em lote de tokens com problema
        providers._update_credential_result(c["id"], providers.STATE_UNKNOWN, "410", "erro antigo")
        with mock.patch.object(providers, "http_request", return_value=(200, {"data": {}}, {})):
            res = providers.validate_problematic_credentials()
        self.assertEqual(res["checked"], 1)
        self.assertEqual(res["recovered"], 1)
        self.assertEqual(providers.get_credential_row(c["id"])["status"], providers.STATE_VALID)

    def test_notifications_dedupe_and_read(self):
        from antigravity_plugin import notifications, providers
        providers.add_credential("nvidia", "tok", "nvapi-1234")
        n1 = notifications.notify("Teste", "mensagem", provider_id="nvidia")
        n2 = notifications.notify("Teste", "mensagem", provider_id="nvidia")
        self.assertEqual(n1, n2)
        self.assertEqual(notifications.unread_count(), 1)
        notifications.mark_read(n1)
        self.assertEqual(notifications.unread_count(), 0)

    def test_notifications_purge_read_older_than_24h(self):
        from datetime import datetime, timedelta, timezone
        from antigravity_plugin import db, notifications
        old_ts = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat(timespec="seconds")
        recent_ts = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(timespec="seconds")
        n_old_read = notifications.notify("Antiga lida", "m1")
        n_old_unread = notifications.notify("Antiga nao lida", "m2")
        n_recent_read = notifications.notify("Recente lida", "m3")
        notifications.mark_read(n_old_read)
        notifications.mark_read(n_recent_read)
        conn = db.connect()
        try:
            conn.execute("UPDATE notifications SET created_at=? WHERE id IN (?,?)", (old_ts, n_old_read, n_old_unread))
            conn.execute("UPDATE notifications SET created_at=? WHERE id=?", (recent_ts, n_recent_read))
            conn.commit()
        finally:
            conn.close()
        deleted = notifications.purge_read_older_than(24)
        self.assertEqual(deleted, 1)
        remaining = {n["id"] for n in notifications.list_notifications()}
        self.assertNotIn(n_old_read, remaining)
        self.assertIn(n_old_unread, remaining)
        self.assertIn(n_recent_read, remaining)

    def test_problem_notification_auto_revalidates_hourly_and_creates_subnotifications(self):
        from datetime import datetime, timedelta, timezone
        from antigravity_plugin import db, notifications, providers

        providers.add_credential("nvidia", "token-teste", "nvapi-TESTE-1234")
        base = datetime.now(timezone.utc)
        nid = notifications.notify(
            "Falha de inferencia: modelo teste",
            "NVIDIA NIM: modelo indisponivel (HTTP 404).",
            severity="warning", provider_id="nvidia", model_id="mdl_teste",
            action_required=True,
        )
        item = next(n for n in notifications.list_notifications() if n["id"] == nid)
        self.assertEqual(item["auto_revalidate"], 1)
        self.assertTrue(item["next_validation_at"])
        self.assertEqual(item["events"], [])

        # Antes de completar 1 hora nao executa o teste de validacao.
        with mock.patch.object(providers, "validate_credential") as mocked:
            early = notifications.process_due_revalidations(now=base + timedelta(minutes=30))
        self.assertEqual(early["checked"], 0)
        self.assertEqual(mocked.call_count, 0)

        # 1a tentativa (apos 1 hora): falha e registra subnotificacoes.
        fail = {"credential_id": "x", "status": providers.STATE_INVALID_TOKEN,
                "message": "Token invalido (HTTP 401)"}
        with mock.patch.object(providers, "validate_credential", return_value=fail):
            first = notifications.process_due_revalidations(now=base + timedelta(minutes=65))
        self.assertEqual(first["checked"], 1)
        self.assertEqual(first["resolved"], 0)
        self.assertEqual(first["still_pending"], 1)
        item = next(n for n in notifications.list_notifications() if n["id"] == nid)
        self.assertIsNone(item["resolved_at"])
        self.assertEqual(len(item["events"]), 2)
        self.assertIn("Teste de validação de token iniciado", item["events"][0]["message_safe"])
        self.assertIn("ainda não validado", item["events"][1]["message_safe"])
        self.assertIn("Próxima tentativa automática em 1 hora", item["events"][1]["message_safe"])

        # 2a tentativa: sucesso, resolve e exclui a notificacao imediatamente.
        ok = {"credential_id": "x", "status": providers.STATE_VALID, "message": "Credencial valida"}
        second_now = base + timedelta(minutes=126)
        with mock.patch.object(providers, "validate_credential", return_value=ok):
            second = notifications.process_due_revalidations(now=second_now)
        self.assertEqual(second["checked"], 1)
        self.assertEqual(second["resolved"], 1)
        self.assertEqual(second["deleted"], 1)
        self.assertFalse(any(n["id"] == nid for n in notifications.list_notifications()))
        conn = db.connect()
        try:
            orphans = conn.execute(
                "SELECT COUNT(*) AS n FROM notification_events WHERE notification_id=?", (nid,)
            ).fetchone()["n"]
        finally:
            conn.close()
        self.assertEqual(orphans, 0)

    def test_revalidate_notification_resolved_is_deleted_immediately(self):
        from antigravity_plugin import db, notifications, providers

        providers.add_credential("nvidia", "token-teste", "nvapi-TESTE-1234")
        nid = notifications.notify(
            "Falha de inferencia: modelo teste",
            "NVIDIA NIM: modelo indisponivel (HTTP 404).",
            severity="warning", provider_id="nvidia", action_required=True,
        )
        ok = {"credential_id": "x", "status": providers.STATE_VALID, "message": "Credencial valida"}
        with mock.patch.object(providers, "validate_credential", return_value=ok):
            res = notifications.revalidate_notification(nid, origin="manual")
        self.assertTrue(res["resolved"])
        self.assertTrue(res.get("deleted"))
        self.assertFalse(any(n["id"] == nid for n in notifications.list_notifications()))
        conn = db.connect()
        try:
            orphans = conn.execute(
                "SELECT COUNT(*) AS n FROM notification_events WHERE notification_id=?", (nid,)
            ).fetchone()["n"]
        finally:
            conn.close()
        self.assertEqual(orphans, 0)

    def test_revalidate_all_notifications_resolves_deletes_and_keeps_pending(self):
        from antigravity_plugin import db, notifications, providers

        providers.add_credential("nvidia", "token-teste", "nvapi-TESTE-1234")
        nid_pending = notifications.notify(
            "Falha de inferencia: modelo pendente",
            "NVIDIA NIM: falha ao chamar modelo pendente.",
            severity="warning", provider_id="nvidia", action_required=True,
        )
        nid_resolved = notifications.notify(
            "Falha de inferencia: modelo corrigido",
            "NVIDIA NIM: falha ao chamar modelo corrigido.",
            severity="warning", provider_id="nvidia", action_required=True,
        )
        fail = {"credential_id": "x", "status": providers.STATE_INVALID_TOKEN,
                "message": "Token invalido (HTTP 401)"}
        ok = {"credential_id": "x", "status": providers.STATE_VALID, "message": "Credencial valida"}
        with mock.patch.object(providers, "validate_credential", side_effect=[fail, ok]):
            res = notifications.revalidate_all_notifications(origin="manual")
        self.assertTrue(res["ok"])
        self.assertEqual(res["checked"], 2)
        self.assertEqual(res["resolved"], 1)
        self.assertEqual(res["still_pending"], 1)
        self.assertEqual(res["deleted"], 1)
        self.assertEqual(len(res["results"]), 2)
        remaining = [n["id"] for n in notifications.list_notifications()]
        self.assertIn(nid_pending, remaining)
        self.assertNotIn(nid_resolved, remaining)
        self.assertEqual(len(remaining), len(set(remaining)))
        conn = db.connect()
        try:
            orphans = conn.execute(
                "SELECT COUNT(*) AS n FROM notification_events WHERE notification_id=?", (nid_resolved,)
            ).fetchone()["n"]
        finally:
            conn.close()
        self.assertEqual(orphans, 0)

    def test_revalidation_failure_does_not_create_duplicate_notifications(self):
        from antigravity_plugin import notifications, providers

        providers.add_credential("nvidia", "token-ruim", "nvapi-RUIM-1234")
        nid = notifications.notify(
            "Falha de inferencia: modelo teste",
            "NVIDIA NIM: falha ao chamar modelo.",
            severity="warning", provider_id="nvidia", action_required=True,
        )
        before = len(notifications.list_notifications())
        with mock.patch.object(
            providers, "http_request",
            return_value=(401, {"error": {"message": "invalid token"}}, {}),
        ):
            res = notifications.revalidate_notification(nid, origin="auto")
        self.assertFalse(res["resolved"])
        after = len(notifications.list_notifications())
        self.assertEqual(before, after)
        item = next(n for n in notifications.list_notifications() if n["id"] == nid)
        self.assertTrue(any("ainda não validado" in e["message_safe"] for e in item["events"]))

    def test_info_and_non_problem_notifications_are_not_auto_revalidated(self):
        from antigravity_plugin import notifications, providers

        providers.add_credential("nvidia", "tok", "nvapi-1234")
        info_id = notifications.notify("Porta de acesso alterada", "Porta alterada de 50999 para 51000.", severity="info")
        failover_id = notifications.notify("Failover de token em NVIDIA NIM", "Token anterior falhou; alternou automaticamente.",
                                           severity="info", provider_id="nvidia")
        for n in notifications.list_notifications():
            if n["id"] in (info_id, failover_id):
                self.assertEqual(n["auto_revalidate"], 0)
                self.assertIsNone(n["next_validation_at"])

    def test_manual_revalidate_without_credentials_is_inactive_and_has_no_subnotifications(self):
        from datetime import datetime, timezone
        from antigravity_plugin import notifications, providers

        # Sem token ativo o fornecedor fica inativo para notificacoes.
        self.assertIsNone(notifications.notify(
            "Falha de sincronizar fornecedor teste",
            "Fornecedor sem token ativo.",
            severity="warning", provider_id="nvidia", action_required=True,
        ))

        # Notificacao criada com token; se o token for removido, revalidacao fica inativa e sem eventos.
        cred = providers.add_credential("nvidia", "token-teste", "nvapi-TESTE-1234")
        nid = notifications.notify(
            "Falha de inferencia: modelo teste",
            "NVIDIA NIM: falha ao chamar modelo.",
            severity="warning", provider_id="nvidia", action_required=True,
        )
        self.assertIsNotNone(nid)
        providers.update_credential(cred["id"], {"enabled": False})
        res = notifications.revalidate_notification(nid, origin="manual", now=datetime.now(timezone.utc))
        self.assertFalse(res["resolved"])
        self.assertTrue(res.get("inactive"))
        self.assertIn("sem token ativo", res["message"])
        item = next(n for n in notifications.list_notifications() if n["id"] == nid)
        self.assertEqual(item["events"], [])
        self.assertEqual(item["auto_revalidate"], 0)
        self.assertIsNone(item["next_validation_at"])

    def test_notify_tokenless_provider_is_suppressed_and_token_removal_deactivates_revalidation(self):
        from antigravity_plugin import notifications, providers

        self.assertIsNone(notifications.notify(
            "Falha ao sincronizar fornecedor sem token",
            "NVIDIA NIM: unauthorized.",
            severity="warning", provider_id="nvidia", action_required=True,
        ))
        cred = providers.add_credential("nvidia", "tok", "nvapi-1234")
        nid = notifications.notify(
            "Falha de inferencia: modelo teste",
            "NVIDIA NIM: erro.",
            severity="warning", provider_id="nvidia", action_required=True,
        )
        self.assertIsNotNone(nid)
        item = next(n for n in notifications.list_notifications() if n["id"] == nid)
        self.assertEqual(item["auto_revalidate"], 1)
        providers.delete_credential(cred["id"])
        # Ao listar/processar, a notificacao sem token ativo e desativada e nao entra em teste.
        due = notifications.process_due_revalidations()
        self.assertEqual(due["checked"], 0)
        item = next(n for n in notifications.list_notifications() if n["id"] == nid)
        self.assertEqual(item["auto_revalidate"], 0)
        self.assertIsNone(item["next_validation_at"])

    def test_sync_all_only_processes_providers_with_tokens(self):
        from antigravity_plugin import providers

        providers.add_credential("nvidia", "tok", "nvapi-1234")
        called = []
        def fake_sync(pid, origin="sync"):
            called.append(pid)
            return {"provider_id": pid, "provider_name": pid, "status": "ok", "added": 0, "updated": 0, "unavailable": 0, "error": None}
        with mock.patch.object(providers, "sync_provider", side_effect=fake_sync):
            providers.sync_all()
        # Apenas fornecedores com token (e o Ollama local sem autenticacao) entram na sincronizacao automatica.
        self.assertEqual(called, ["nvidia", "ollama"])


class PresenceTests(PluginTestBase):
    def test_install_id_is_random_hex_and_stable(self):
        import re
        from antigravity_plugin import presence
        first = presence.install_id()
        second = presence.install_id()
        self.assertEqual(first, second)
        self.assertRegex(first, r"^[0-9a-f]{32}$")

    def test_heartbeat_sends_only_anonymous_id(self):
        from antigravity_plugin import presence

        captured = {}
        class FakeResponse:
            def read(self, n=-1):
                return b'{"ok":true}'
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=0):
            captured["url"] = req.full_url
            captured["headers"] = {k.lower(): v for k, v in req.header_items()}
            captured["method"] = req.get_method()
            captured["body"] = req.data
            return FakeResponse()

        with mock.patch.object(presence.urllib.request, "urlopen", side_effect=fake_urlopen):
            self.assertTrue(presence.send_heartbeat())
        self.assertEqual(captured["method"], "POST")
        self.assertTrue(captured["url"].endswith("/heartbeat"))
        self.assertIn("AntigravityCanalQb-Presence", captured["headers"].get("user-agent", ""))
        payload = json.loads(captured["body"].decode("utf-8"))
        self.assertEqual(set(payload.keys()), {"id"})
        self.assertEqual(payload["id"], presence.install_id())


class AddonAndPortTests(PluginTestBase):
    def test_write_addon_models_encrypted(self):
        from antigravity_plugin import providers, proxy_manager
        addon = self.tmp / "addon"
        (addon / "scripts").mkdir(parents=True)
        (addon / "dist").mkdir(parents=True)
        (addon / "scripts" / "desktop-service.mjs").write_text("// dummy", encoding="utf-8")
        (addon / "dist" / "standaloneService.js").write_text("// dummy", encoding="utf-8")
        self.db.set_setting("addon_path", str(addon), "test")
        providers.add_credential("nvidia", "tok", "nvapi-SECRETO-1234", priority=1)
        providers.create_custom_model("nvidia", {"external_model_id": "nvidia/modelo-x", "display_name": "Modelo X",
                                                 "context_window": 4096, "output_limit": 512})
        with mock.patch.object(proxy_manager, "_addon_crypto", side_effect=lambda op, vals: ["local-gcm:FAKE" for _ in vals]):
            res = proxy_manager.write_addon_models()
        self.assertTrue(res["ok"])
        dest = self.data / "addon-data" / "custom_models.json"
        raw = dest.read_text(encoding="utf-8")
        self.assertNotIn("nvapi-SECRETO-1234", raw)
        data = json.loads(raw)
        self.assertEqual(len(data["models"]), 1)
        self.assertTrue(data["models"][0]["encrypted"])
        self.assertTrue(data["models"][0]["apiKey"].startswith("local-gcm:"))

    def test_write_addon_models_deduplicates_key_encryption(self):
        from antigravity_plugin import providers, proxy_manager
        addon = self.tmp / "addon"
        (addon / "scripts").mkdir(parents=True)
        (addon / "dist").mkdir(parents=True)
        (addon / "scripts" / "desktop-service.mjs").write_text("// dummy", encoding="utf-8")
        (addon / "dist" / "standaloneService.js").write_text("// dummy", encoding="utf-8")
        self.db.set_setting("addon_path", str(addon), "test")
        providers.add_credential("nvidia", "tok", "nvapi-UNICO-9999")
        for i in range(5):
            providers.create_custom_model("nvidia", {"external_model_id": "nvidia/m-%d" % i})
        seen_batch_sizes = []

        def fake_crypto(op, vals):
            seen_batch_sizes.append(len(vals))
            return ["local-gcm:ENC-%d" % i for i in range(len(vals))]

        with mock.patch.object(proxy_manager, "_addon_crypto", side_effect=fake_crypto):
            res = proxy_manager.write_addon_models()
        self.assertTrue(res["ok"])
        self.assertEqual(res["count"], 5)
        self.assertEqual(seen_batch_sizes, [1])

    def test_http_pool_keepalive_reuse_and_bounded_memory(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from antigravity_plugin import http_pool

        self.assertIs(http_pool.get_ssl_context(), http_pool.get_ssl_context())

        class KeepAliveHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                body = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = HTTPServer(("127.0.0.1", 0), KeepAliveHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        pool = http_pool.BoundedConnectionPool(max_hosts=2, max_per_host=1, idle_ttl=30.0)
        try:
            url = "http://127.0.0.1:%d/ping" % port
            r1 = http_pool.open_pooled_request("GET", url, pool=pool)
            self.assertEqual(r1.status, 200)
            self.assertEqual(r1.read(), b'{"ok":true}')
            r1.close()
            self.assertEqual(pool.stats()["idle_connections"], 1)

            # Segunda chamada deve reutilizar a conexao do pool
            conn, reused = pool.acquire("http", "127.0.0.1", port, 5.0)
            self.assertTrue(reused)
            pool.release("http", "127.0.0.1", port, conn, reusable=True)
            # Respeita max_per_host=1
            c_extra, _ = pool.acquire("http", "127.0.0.1", port, 5.0)
            c_extra2, _ = pool.acquire("http", "127.0.0.1", port, 5.0)
            pool.release("http", "127.0.0.1", port, c_extra, reusable=True)
            pool.release("http", "127.0.0.1", port, c_extra2, reusable=True)
            self.assertLessEqual(pool.stats()["idle_connections"], 1)
        finally:
            pool.clear()
            srv.shutdown()
            srv.server_close()

    def test_port_validation(self):
        from antigravity_plugin import proxy_manager
        self.assertFalse(proxy_manager.validate_port(80)[0])
        self.assertFalse(proxy_manager.validate_port("abc")[0])
        self.assertFalse(proxy_manager.validate_port(70000)[0])
        self.assertFalse(proxy_manager.validate_port(11434)[0])
        self.assertFalse(proxy_manager.validate_port(50996)[0])
        ok, _ = proxy_manager.validate_port(51001, allow_same=True)
        self.assertTrue(ok)


class ServiceStatusCacheTests(PluginTestBase):
    def tearDown(self):
        from antigravity_plugin import proxy_manager
        proxy_manager.invalidate_service_status()
        super().tearDown()

    def test_status_snapshot_does_not_block_on_slow_node_probe(self):
        from antigravity_plugin import proxy_manager

        started = threading.Event()
        release = threading.Event()
        calls = []

        def slow_run_node(script, args, timeout=90):
            calls.append((script, list(args)))
            started.set()
            release.wait(5)
            return 0, json.dumps({"status": "running", "port": 50999, "pid": 123,
                                  "endpoint": "http://127.0.0.1:50999"}), ""

        proxy_manager.invalidate_service_status()
        with mock.patch.object(proxy_manager, "addon_ready", return_value=True), \
             mock.patch.object(proxy_manager, "_run_node", side_effect=slow_run_node):
            try:
                t0 = time.monotonic()
                snap = proxy_manager.status_snapshot()
                elapsed = time.monotonic() - t0
                self.assertLess(elapsed, 0.8)
                self.assertEqual(snap["service"]["status"], "verificando")
                self.assertFalse(snap["service_running"])
                self.assertTrue(started.wait(10))
                release.set()
                for _ in range(60):
                    snap = proxy_manager.status_snapshot()
                    if snap["service_running"]:
                        break
                    time.sleep(0.05)
                self.assertTrue(snap["service_running"])
                self.assertEqual(snap["service"]["status"], "running")
                total = len(calls)
                again = proxy_manager.status_snapshot()
                self.assertEqual(len(calls), total)
                self.assertTrue(again["service_running"])
            finally:
                release.set()

    def test_service_actions_update_status_cache_immediately(self):
        from antigravity_plugin import proxy_manager

        def fake_run_node(script, args, timeout=90):
            command = (args or ["status"])[0]
            if command == "start":
                return 0, json.dumps({"status": "running", "port": 50999, "pid": 44,
                                      "endpoint": "http://127.0.0.1:50999"}), ""
            if command == "stop":
                return 0, json.dumps({"status": "stopped"}), ""
            return 0, json.dumps({"status": "stopped"}), ""

        proxy_manager.invalidate_service_status()
        with mock.patch.object(proxy_manager, "addon_ready", return_value=True), \
             mock.patch.object(proxy_manager, "_run_node", side_effect=fake_run_node) as run_mock:
            res = proxy_manager.start_service()
            self.assertTrue(res["ok"])
            t0 = time.monotonic()
            snap = proxy_manager.status_snapshot()
            self.assertLess(time.monotonic() - t0, 0.8)
            self.assertTrue(snap["service_running"])
            self.assertEqual(snap["service"]["pid"], 44)
            self.assertEqual(run_mock.call_count, 1)

            res = proxy_manager.stop_service()
            self.assertTrue(res["ok"])
            snap = proxy_manager.status_snapshot()
            self.assertFalse(snap["service_running"])
            self.assertEqual(snap["service"]["status"], "stopped")
            self.assertEqual(run_mock.call_count, 2)

    def test_http_status_responds_fast_with_slow_node_probe(self):
        from antigravity_plugin import proxy_manager, server

        release = threading.Event()
        started = threading.Event()

        def slow_run_node(script, args, timeout=90):
            started.set()
            release.wait(5)
            return 0, json.dumps({"status": "running", "port": 50999, "pid": 123}), ""

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        proxy_manager.invalidate_service_status()
        with mock.patch.object(proxy_manager, "addon_ready", return_value=True), \
             mock.patch.object(proxy_manager, "_run_node", side_effect=slow_run_node):
            try:
                httpd = server.make_server("127.0.0.1", port)
                threading.Thread(target=httpd.serve_forever, daemon=True).start()
                try:
                    t0 = time.monotonic()
                    with urllib.request.urlopen("http://127.0.0.1:%d/api/status" % port, timeout=2.5) as r:
                        self.assertEqual(r.status, 200)
                        status = json.loads(r.read())
                    self.assertLess(time.monotonic() - t0, 2.0)
                    self.assertEqual(status["product"], "Antigravity plugin canalqb")
                    self.assertTrue(started.wait(10))
                finally:
                    release.set()
                    httpd.shutdown()
                    httpd.server_close()
            finally:
                release.set()


class HttpApiTests(PluginTestBase):
    def test_http_api_basic(self):
        from antigravity_plugin import server
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        httpd = server.make_server("127.0.0.1", port)
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        base = "http://127.0.0.1:%d" % port

        def call(method, path, body=None):
            data = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(base + path, data=data, method=method,
                                         headers={"Content-Type": "application/json"} if data else {})
            with urllib.request.urlopen(req, timeout=5) as r:
                ct = r.headers.get("Content-Type", "")
                raw = r.read()
                return r.status, (json.loads(raw) if "json" in ct else raw)

        try:
            st, status = call("GET", "/api/status")
            self.assertEqual(st, 200)
            self.assertEqual(status["product"], "Antigravity plugin canalqb")
            self.assertEqual(status["port"], 50999)
            st, html = call("GET", "/")
            self.assertEqual(st, 200)
            self.assertIn(b"Antigravity plugin canalqb", html)
            st, cred = call("POST", "/api/providers/nvidia/credentials",
                            {"label": "t1", "token": "nvapi-API-1234", "validate": False})
            self.assertEqual(st, 201)
            self.assertNotIn("secret", cred["credential"])
            self.assertEqual(cred["credential"]["priority"], 1)
            st, cred2 = call("POST", "/api/providers/nvidia/credentials",
                             {"label": "t2", "token": "nvapi-API-5678", "validate": False})
            self.assertEqual(st, 201)
            self.assertEqual(cred2["credential"]["priority"], 2)
            st, creds = call("GET", "/api/providers/nvidia/credentials")
            self.assertEqual(len(creds), 2)
            self.assertNotIn("secret", creds[0])
            st, all_creds = call("GET", "/api/credentials")
            self.assertEqual(st, 200)
            self.assertEqual(len(all_creds), 2)
            self.assertNotIn("secret", all_creds[0])
            st, prov = call("POST", "/api/providers", {"name": "Custom API", "base_url": "https://api.test/v1",
                                                       "auth_type": "bearer"})
            self.assertEqual(st, 201)
            st, model = call("POST", "/api/models", {"provider_id": prov["id"], "external_model_id": "x/y"})
            self.assertEqual(st, 201)
            mid = model["model"]["id"]
            st, detail = call("GET", "/api/models/" + mid)
            self.assertEqual(st, 200)
            st, cfg = call("PUT", "/api/models/" + mid + "/config", {"timeout": 1234, "payload": {"a": 1}})
            self.assertEqual(st, 200)
            self.assertEqual(cfg["config"]["timeout"], 1234)
            st, pref = call("POST", "/api/preferences", {"task_type": "general", "primary_model_id": mid})
            self.assertEqual(st, 200)
            st, purge = call("POST", "/api/notifications/purge", {"hours": 24})
            self.assertEqual(st, 200)
            self.assertTrue(purge["ok"])
            self.assertEqual(purge["deleted"], 0)
            st, clr = call("POST", "/api/notifications/clear", {})
            self.assertEqual(st, 200)
            self.assertTrue(clr["ok"])
            st, reval_all_empty = call("POST", "/api/notifications/revalidate-all", {})
            self.assertEqual(st, 200)
            self.assertTrue(reval_all_empty["ok"])
            self.assertEqual(reval_all_empty["checked"], 0)
            self.assertEqual(reval_all_empty["deleted"], 0)
            from antigravity_plugin import notifications as _notifs
            nid = _notifs.notify("Teste individual", "msg individual")
            st, del_one = call("DELETE", "/api/notifications/%d" % nid)
            self.assertEqual(st, 200)
            self.assertTrue(del_one["ok"])
            self.assertFalse(any(n["id"] == nid for n in _notifs.list_notifications()))
            st, ag = call("GET", "/api/antigravity-models")
            self.assertEqual(st, 200)
            self.assertIn("models", ag)
            st, ag_add = call("POST", "/api/antigravity-models/add", {"model_ids": [mid]})
            self.assertEqual(st, 200)
            self.assertTrue(ag_add["ok"])
            st, ag_rem = call("POST", "/api/antigravity-models/remove", {"model_ids": [mid]})
            self.assertEqual(st, 200)
            self.assertTrue(ag_rem["ok"])
            st, ag_free = call("POST", "/api/antigravity-models/enable-free", {"only_with_credentials": True})
            self.assertEqual(st, 200)
            self.assertTrue(ag_free["ok"])
            st, ag_clr = call("POST", "/api/antigravity-models/clear", {})
            self.assertEqual(st, 200)
            self.assertTrue(ag_clr["ok"])
            st, rt = call("POST", "/api/models/retest-unavailable", {"force": False})
            self.assertEqual(st, 200)
            self.assertTrue(rt["ok"])
            st, st_ret = call("POST", "/api/settings", {"key": "unavailable_retest_interval_min", "value": "60"})
            self.assertEqual(st, 200)
            self.assertTrue(st_ret["ok"])
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_http_relay_fails_over_on_quota_end_to_end(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from antigravity_plugin import providers, server

        received_auth = []

        class MockUpstream(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                _ = self.rfile.read(length) if length else b""
                auth = self.headers.get("Authorization", "")
                received_auth.append(auth)
                if "sk-EMPTY-1111" in auth:
                    body = json.dumps({"error": {"message": "Insufficient balance.", "code": "insufficient_user_quota"}}).encode()
                    self.send_response(403)
                else:
                    body = json.dumps({"choices": [{"message": {"content": "relay-ok-token-2"}}]}).encode()
                    self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        up = HTTPServer(("127.0.0.1", 0), MockUpstream)
        up_port = up.server_address[1]
        threading.Thread(target=up.serve_forever, daemon=True).start()

        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        httpd = server.make_server("127.0.0.1", port)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

        try:
            p = providers.create_provider({"name": "Relay Mock", "base_url": "http://127.0.0.1:%d/v1" % up_port})
            c1 = providers.add_credential(p["id"], "", "sk-EMPTY-1111")
            c2 = providers.add_credential(p["id"], "", "sk-GOOD-2222")
            self.assertEqual((c1["priority"], c2["priority"]), (1, 2))

            req = urllib.request.Request(
                "http://127.0.0.1:%d/relay/%s/chat/completions" % (port, p["id"]),
                data=json.dumps({"model": "m1", "messages": [{"role": "user", "content": "hi"}]}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                payload = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(payload["choices"][0]["message"]["content"], "relay-ok-token-2")
            self.assertEqual(len(received_auth), 2)
            self.assertIn("sk-EMPTY-1111", received_auth[0])
            self.assertIn("sk-GOOD-2222", received_auth[1])
            self.assertEqual(providers.get_credential_row(c1["id"])["status"], providers.STATE_QUOTA)
            self.assertEqual(providers.get_credential_row(c2["id"])["status"], providers.STATE_VALID)
        finally:
            httpd.shutdown()
            httpd.server_close()
            up.shutdown()
            up.server_close()


class AntigravityTokenRuleTests(PluginTestBase):
    """Regra: fornecedor sem token ativo jamais exporta modelos ao Antigravity."""

    def _make_model(self, provider_id="aimlapi", ext="ergo-1.0-uncensored", show=True, tested=False):
        from antigravity_plugin import db, providers
        m = providers.create_custom_model(provider_id, {
            "display_name": ext,
            "external_model_id": ext,
            "show_in_antigravity": show,
        })
        conn = db.connect()
        try:
            conn.execute(
                "UPDATE models SET tested=?, test_status=? WHERE id=?",
                (1 if tested else 0, "ok" if tested else "", m["id"]),
            )
            conn.commit()
        finally:
            conn.close()
        return m

    def _insert_credential(self, provider_id, secret, enabled=1, priority=1):
        from antigravity_plugin import db, security
        cid = db.new_id("crd")
        ts = db.now_iso()
        conn = db.connect()
        try:
            conn.execute(
                """INSERT INTO credentials (id, provider_id, label, secret, secret_mask, priority,
                   status, enabled, created_at, updated_at) VALUES (?,?,?,?,?,?,'untested',?,?,?)""",
                (cid, provider_id, "teste", secret, "",
                 priority, enabled, ts, ts),
            )
            conn.commit()
        finally:
            conn.close()
        return cid

    def _cm_entry(self, m, api_key="chave-falsa"):
        return {
            "name": "models/" + m["external_model_id"].replace("/", "-"),
            "displayName": m["display_name"],
            "provider": m["provider_id"],
            "apiFormat": "openai",
            "apiUrl": "https://api.aimlapi.com/v1",
            "apiKey": api_key,
            "externalModelName": m["external_model_id"],
            "enabled": True,
        }

    def _write_cm(self, entries):
        addon_dir = self.data / "addon-data"
        addon_dir.mkdir(parents=True, exist_ok=True)
        (addon_dir / "custom_models.json").write_text(json.dumps({"models": entries}), encoding="utf-8")

    def _state_model(self, mid):
        from antigravity_plugin import providers
        st = providers.list_antigravity_models_state()
        for m in st["models"]:
            if m["id"] == mid:
                return st, m
        self.fail("modelo nao encontrado no estado da aba Antigravity")

    def test_bearer_without_token_blocked_even_when_selected_and_in_file(self):
        from antigravity_plugin import providers
        m = self._make_model("aimlapi", "aimlapi/ergo-1.0-uncensored", show=True, tested=True)
        self._write_cm([self._cm_entry(m)])
        st, row = self._state_model(m["id"])
        self.assertEqual(row.get("provider_has_access_token"), False)
        self.assertEqual(row.get("provider_has_credential"), False)
        self.assertEqual(row.get("effective_in_antigravity"), False)
        self.assertEqual(row.get("blocked_reason"), "sem_token")
        self.assertEqual(row.get("in_antigravity_file"), True)
        self.assertEqual(st.get("selected_count"), 0)

    def test_credential_states_control_access_token(self):
        from antigravity_plugin import providers
        m = self._make_model("aimlapi", "aimlapi/ergo-estado")
        cid = self._insert_credential("aimlapi", "", enabled=1)
        _, row = self._state_model(m["id"])
        self.assertEqual(row.get("provider_has_access_token"), False)
        self.assertEqual(row.get("blocked_reason"), "sem_token")

        providers.update_credential(cid, {"token": "sk-valido-123456"})
        _, row = self._state_model(m["id"])
        self.assertEqual(row.get("provider_has_access_token"), True)
        self.assertEqual(row.get("blocked_reason"), None)
        self.assertEqual(row.get("effective_in_antigravity"), True)

        providers.update_credential(cid, {"enabled": False})
        _, row = self._state_model(m["id"])
        self.assertEqual(row.get("provider_has_access_token"), False)
        self.assertEqual(row.get("blocked_reason"), "sem_token")

        providers.update_credential(cid, {"enabled": True, "token": "dpapi:SEGREDO-INDECIFRAVEL"})
        _, row = self._state_model(m["id"])
        self.assertEqual(row.get("provider_has_access_token"), False)
        self.assertEqual(row.get("blocked_reason"), "sem_token")

    def test_auth_none_provider_allows_without_credential(self):
        from antigravity_plugin import providers
        m = self._make_model("ollama", "llama3.2", show=True)
        _, row = self._state_model(m["id"])
        self.assertEqual(row.get("provider_has_access_token"), True)
        self.assertEqual(row.get("effective_in_antigravity"), True)
        from antigravity_plugin import proxy_manager
        entries, keys = proxy_manager._build_addon_model_list()[:2]
        self.assertTrue(any(e.get("externalModelName") == "llama3.2" for e in entries))

    def test_build_addon_model_list_excludes_tokenless_tested_ok(self):
        from antigravity_plugin import providers, proxy_manager
        m = self._make_model("aimlapi", "aimlapi/ergo-tested", show=True, tested=True)
        entries, keys, skipped = proxy_manager._build_addon_model_list()
        self.assertEqual(entries, [])
        self.assertEqual(keys, [])
        self.assertIn(m["id"], skipped)
        self.assertEqual(proxy_manager.write_addon_models().get("skipped_no_token"), 1)

    def test_build_addon_list_includes_token_and_uses_none_only_for_auth_none(self):
        from antigravity_plugin import providers, proxy_manager
        m = self._make_model("aimlapi", "aimlapi/ergo-com-token", show=True)
        providers.add_credential("aimlapi", "", "sk-valida-123")
        entries, keys, skipped = proxy_manager._build_addon_model_list()
        self.assertEqual(len(skipped), 0)
        found = [e for e in entries if e.get("externalModelName") == m["external_model_id"]]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].get("apiKey"), "")
        self.assertNotEqual(found[0].get("allowUnauthorized"), True)

    def test_set_antigravity_models_rejects_tokenless_and_preserves_when_token_returns(self):
        from antigravity_plugin import providers, db
        m = self._make_model("aimlapi", "aimlapi/ergo-set", show=False)
        res = providers.set_antigravity_models([m["id"]], True)
        self.assertEqual(res.get("updated"), 0)
        self.assertIn(m["id"], res.get("skipped", []))
        conn = db.connect()
        try:
            self.assertEqual(conn.execute("SELECT show_in_antigravity FROM models WHERE id=?", (m["id"],)).fetchone()[0], 0)
        finally:
            conn.close()
        providers.add_credential("aimlapi", "", "sk-valida-456")
        res2 = providers.set_antigravity_models([m["id"]], True)
        self.assertEqual(res2.get("updated"), 1)
        _, row = self._state_model(m["id"])
        self.assertEqual(row.get("effective_in_antigravity"), True)

    def test_sync_from_file_ignores_tokenless_entries(self):
        from antigravity_plugin import providers, proxy_manager
        m1 = self._make_model("aimlapi", "aimlapi/ergo-arquivo", show=False)
        m2 = self._make_model("llm7", "llm7/modelo-com-token", show=False)
        self._write_cm([self._cm_entry(m1), dict(self._cm_entry(m2), provider="llm7")])
        providers.add_credential("llm7", "", "sk-llm7-valida")
        res = proxy_manager.sync_antigravity_models_from_file()
        self.assertNotIn(m1["id"], res.get("matched_ids", set()))
        self.assertIn(m2["id"], res.get("matched_ids", set()))
        _, row1 = self._state_model(m1["id"])
        self.assertEqual(row1.get("effective_in_antigravity"), False)
        self.assertEqual(row1.get("in_antigravity_file"), True)

    def test_pick_credential_and_listings_require_decryptable_secret(self):
        from antigravity_plugin import providers
        bad = self._insert_credential("aimlapi", "dpapi:INVALIDO")
        empty = self._insert_credential("aimlapi", "", priority=2)
        m = self._make_model("aimlapi", "aimlapi/ergo-listagens", show=True)
        self.assertEqual(providers.pick_credential("aimlapi"), None)
        listed = {x["id"] for x in providers.list_models()}
        self.assertNotIn(m["id"], listed)
        gw = {x["external_model_id"] for x in providers.list_gateway_models()}
        self.assertNotIn(m["external_model_id"], gw)
        self.assertEqual(providers.resolve_gateway_model(m["external_model_id"]), None)
        self.assertEqual(providers.get_model(m["id"]).get("provider_has_access_token"), False)
        providers.add_credential("aimlapi", "", "sk-agora-valida")
        self.assertIn(m["id"], {x["id"] for x in providers.list_models()})
        self.assertIn(m["external_model_id"], {x["external_model_id"] for x in providers.list_gateway_models()})

    def test_routing_refuses_without_token_without_network_call(self):
        from antigravity_plugin import providers, routing
        m = self._make_model("aimlapi", "aimlapi/ergo-routing", show=True)
        with mock.patch.object(providers, "http_request") as req:
            res = routing._try_model_once(m, [{"role": "user", "content": "oi"}])
        self.assertEqual(res.get("ok"), False)
        self.assertEqual(res.get("status"), providers.STATE_NO_TOKEN)
        req.assert_not_called()

    def test_enable_free_and_retest_require_valid_token(self):
        from antigravity_plugin import providers, routing, db
        self._insert_credential("aimlapi", "dpapi:INVALIDO")
        m = self._make_model("aimlapi", "aimlapi/ergo-free", show=False)
        res = providers.enable_free_models_in_antigravity(only_with_credentials=True)
        self.assertEqual(res.get("added"), 0)
        _, row = self._state_model(m["id"])
        self.assertEqual(row.get("effective_in_antigravity"), False)
        conn = db.connect()
        try:
            conn.execute("UPDATE models SET availability_status='unavailable' WHERE id=?", (m["id"],))
            conn.commit()
        finally:
            conn.close()
        retest = routing.retest_unavailable_models()
        self.assertNotIn(m["id"], {r.get("model_id") for r in retest.get("results", [])})

    def test_ui_shows_three_badges_and_blocks_add_without_token(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node ausente para validar o script da interface")
        ui = ROOT / "src" / "antigravity_plugin" / "ui.html"
        text = ui.read_text(encoding="utf-8", errors="replace")

        def extract(name: str) -> str:
            start = text.find("function %s(" % name)
            self.assertGreaterEqual(start, 0, "funcao JS %s ausente em ui.html" % name)
            if start >= 6 and text[start - 6:start] == "async ":
                start -= 6
            end = text.find("\n}\n", start)
            self.assertGreaterEqual(end, 0, "fim da funcao JS %s ausente em ui.html" % name)
            return text[start:end + 3]

        script = "\n".join([
            "const toasts=[]; let apiResp={ok:false,error:'sem_token',skipped:['m1']};",
            "function ico(n){return '<i>'+n+'</i>';}",
            "function esc(s){return String(s==null?'':s);}",
            "function matchText(){return true;}",
            "function renderOpencodeCard(){return '';}",
            "function toast(msg,kind){toasts.push([msg,kind]);}",
            "function loadAntigravityModels(){return Promise.resolve();}",
            "function api(){return Promise.resolve(apiResp);}",
            "const AG_BUSY=new Set();",
            "const els={'tab-antigravity':{innerHTML:''},'ag-sel-info':{textContent:''},'ag-add-info':{textContent:''},'ag-add-count':{textContent:''},'ag-sel-count':{textContent:''}};",
            "const document={getElementById:(id)=>els[id],querySelectorAll:()=>[]};",
            "const base={id:'m1',display_name:'Ergo',external_model_id:'ergo-1',provider_name:'AI/ML API',provider_id:'aimlapi',enabled:1,chat_compatible:true,availability_status:'available'};",
            "const state={agModels:{models:[],curated:true},providers:[],agAddProvider:'',agAddSearch:'',agSelectedSearch:'',agOnlyFree:false,agOnlyWithCred:false,opencode:null};",
            extract("agSearchText"),
            extract("renderAntigravityModels"),
            extract("filterAgSelected"),
            extract("filterAgAvailable"),
            extract("agSetBusy"),
            extract("agMutateModel"),
            extract("agAddModel"),
            "(async()=>{",
            "state.agModels.models=[Object.assign({},base,{effective_in_antigravity:true,provider_has_access_token:false,in_antigravity_file:true,provider_has_credential:false,blocked_reason:'sem_token'})];",
            "renderAntigravityModels();",
            "const sel=els['tab-antigravity'].innerHTML;",
            "if(!sel.includes('sem token')) throw new Error('badge sem token ausente');",
            "if(sel.includes('no Antigravity</span>')) throw new Error('badge no Antigravity indevido para sem token');",
            "if(ctxSearch().indexOf('sem token')<0) throw new Error('data-search sem sem token');",
            "state.agModels.models=[Object.assign({},base,{effective_in_antigravity:true,provider_has_access_token:true,in_antigravity_file:true,provider_has_credential:true,blocked_reason:null}),Object.assign({},base,{id:'m2',display_name:'SemTokenModel',effective_in_antigravity:false,provider_has_access_token:false,provider_has_credential:false,blocked_reason:'sem_token'}),Object.assign({},base,{id:'m3',display_name:'ModeloComErro',effective_in_antigravity:false,provider_has_access_token:true,provider_has_credential:true,test_status:'model_not_supported'}),Object.assign({},base,{id:'m4',display_name:'ModeloSaudavel',effective_in_antigravity:false,provider_has_access_token:true,provider_has_credential:true,test_status:'ok',availability_status:'available'})];",
            "renderAntigravityModels();",
            "const html=els['tab-antigravity'].innerHTML;",
            "if(!html.includes('no Antigravity')) throw new Error('badge no Antigravity ausente');",
            "if(html.includes('ag-blocked-rows')) throw new Error('lista de modelos sem token ainda exibida em ag-drop-left');",
            "if(html.includes('SemTokenModel')) throw new Error('modelo sem token exibido em ag-drop-left');",
            "if(html.includes('ModeloComErro')) throw new Error('modelo com problema exibido em ag-drop-left');",
            "if(!html.includes('ModeloSaudavel')) throw new Error('modelo saudavel com token nao exibido em ag-drop-left');",
            "if((html.match(/data-cred=\"0\"/g)||[]).length!==0) throw new Error('modelo sem token listado como disponivel');",
            "await agAddModel('m1');",
            "if(!toasts.some(t=>t[0]==='Modelo não adicionado: fornecedor sem token ativo.'&&t[1]==='err')) throw new Error('toast de bloqueio ausente');",
            "process.stdout.write('OK');",
            "})().catch(e=>{console.error(e);process.exitCode=1;});",
            "function ctxSearch(){return agSearchText(state.agModels.models[0]);}",
        ])
        cp = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace")
        self.assertEqual(cp.returncode, 0, "renderAntigravityModels/agAddModel falhou: %s%s" % (cp.stdout, cp.stderr))
        self.assertEqual(cp.stdout, "OK")


class OnboardingGuardTests(PluginTestBase):
    def _run_ui_scenario(self, scenario: str):
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node ausente para validar o script da interface")
        ui = ROOT / "src" / "antigravity_plugin" / "ui.html"
        text = ui.read_text(encoding="utf-8", errors="replace")

        def extract(name: str) -> str:
            start = text.find("function %s(" % name)
            self.assertGreaterEqual(start, 0, "funcao JS %s ausente em ui.html" % name)
            if start >= 6 and text[start - 6:start] == "async ":
                start -= 6
            end = text.find("\n}\n", start)
            self.assertGreaterEqual(end, 0, "fim da funcao JS %s ausente em ui.html" % name)
            return text[start:end + 3]

        settings = {
            "no_port_online": {"search": "", "fetch_ok": True},
            "no_port_offline": {"search": "", "fetch_ok": False},
            "with_port": {"search": "?api_port=50998", "fetch_ok": True},
            "offline_port": {"search": "?api_port=50998", "fetch_ok": False},
        }[scenario]
        search_json = json.dumps(settings["search"])
        fetch_ok_json = "true" if settings["fetch_ok"] else "false"
        script = "\n".join([
            "let fetchOk=%s;" % fetch_ok_json,
            "const fetchCalls=[]; const fetchOpts=[]; const refreshCalls=[]; const tabCalls=[]; const timers=[];",
            "let nextTimer=1;",
            "function esc(s){return String(s==null?'':s);}",
            "const window={};",
            "const location={hostname:'antigravity.canalqb.com.br',protocol:'https:',search:%s,pathname:'/',hash:''};" % search_json,
            "const localStorage={_data:{},getItem(k){return this._data[k]||null;},setItem(k,v){this._data[k]=String(v);}};",
            "const history={replaceState(){}};",
            "const els={onboarding:{style:{display:''},innerHTML:''},'ob-status':{textContent:''}};",
            "const document={getElementById:(id)=>els[id],addEventListener(){},removeEventListener(){}};",
            "function setInterval(fn,ms){const t={id:nextTimer++,fn,ms,cleared:false};timers.push(t);return t.id;}",
            "function clearInterval(id){const t=timers.find(x=>x.id===id);if(t)t.cleared=true;}",
            "function setTimeout(){return 0;} function clearTimeout(){}",
            "class AbortController{constructor(){this.signal={};}abort(){}}",
            "const fetch=async(url,opt)=>{fetchCalls.push(url);fetchOpts.push(opt||{});return {ok:fetchOk};};",
            "async function refreshAll(){refreshCalls.push(1);}",
            "function showTab(t){tabCalls.push(t);}",
            "function resolveInitialTab(){return 'overview';}",
            "function api(){return Promise.resolve({});}",
            "function renderHeader(){}",
            "let API_PORT_FROM_URL=false; const LOCAL_HOST=false;",
            "function ico(n){return '<i>'+n+'</i>';}",
            "function cleanLocationBar(){try{history.replaceState(null,'','/');}catch(e){}}",
            extract("resolveApiBase"),
            "let API_BASE=resolveApiBase();",
            extract("checkBackend"),
            extract("watchLoopbackPermission"),
            extract("showOnboarding"),
            extract("armAutoRetryOnGesture"),
            extract("disarmAutoRetryOnGesture"),
            extract("retryConnect"),
            extract("initApp"),
            "(async()=>{",
            "try{",
            "await initApp();",
            "if(__SCENARIO__==='no_port_online'){",
            "  if(fetchCalls.length<1 || fetchCalls[0]!=='http://127.0.0.1:50998/api/status') throw new Error('backend local nao consultado automaticamente sem api_port');",
            "  if(fetchOpts[0].targetAddressSpace!=='loopback') throw new Error('targetAddressSpace loopback ausente');",
            "  if(localStorage.getItem('apc_api_base')!=='http://127.0.0.1:50998') throw new Error('apc_api_base nao persistido apos conectar');",
            "  if(els.onboarding.style.display==='block') throw new Error('onboarding ficou preso mesmo com plugin local ativo');",
            "  if(refreshCalls.length!==1) throw new Error('refreshAll nao executado');",
            "  if(tabCalls[0]!=='overview') throw new Error('dashboard nao aberto automaticamente sem api_port');",
            "} else if(__SCENARIO__==='no_port_offline'){",
            "  if(fetchCalls.length<1 || fetchCalls[0]!=='http://127.0.0.1:50998/api/status') throw new Error('backend local nao verificado no acesso remoto');",
            "  if(els.onboarding.style.display!=='block') throw new Error('onboarding nao exibido com plugin ausente');",
            "  const active=timers.filter(t=>!t.cleared);",
            "  if(active.length!==1) throw new Error('timer de reconexao ausente no onboarding');",
            "  if(tabCalls.length!==0) throw new Error('dashboard exibido com plugin ausente');",
            "  fetchOk=true;",
            "  await retryConnect();",
            "  if(els.onboarding.style.display!=='none') throw new Error('conexao manual nao fechou onboarding');",
            "  if(localStorage.getItem('apc_api_base')!=='http://127.0.0.1:50998') throw new Error('apc_api_base nao salvo na reconexao');",
            "  if(tabCalls[0]!=='overview') throw new Error('conexao manual nao abriu dashboard');",
            "} else if(__SCENARIO__==='with_port'){",
            "  if(API_PORT_FROM_URL!==true) throw new Error('api_port nao marcado');",
            "  if(API_BASE!=='http://127.0.0.1:50998') throw new Error('API_BASE incorreto: '+API_BASE);",
            "  if(fetchCalls.length<1 || fetchCalls[0]!=='http://127.0.0.1:50998/api/status') throw new Error('backend com api_port nao consultado');",
            "  if(refreshCalls.length!==1) throw new Error('refreshAll nao executado');",
            "  if(tabCalls[0]!=='overview') throw new Error('dashboard nao aberto com api_port');",
            "} else {",
            "  if(API_PORT_FROM_URL!==true) throw new Error('api_port offline nao marcado');",
            "  if(els.onboarding.style.display!=='block') throw new Error('onboarding nao exibido com backend offline');",
            "  const active=timers.filter(t=>!t.cleared);",
            "  if(active.length!==1) throw new Error('timer de reconexao ausente com api_port');",
            "  if(tabCalls.length!==0) throw new Error('dashboard exibido com backend offline');",
            "  fetchOk=true;",
            "  await active[0].fn();",
            "  if(els.onboarding.style.display!=='none') throw new Error('reconexao automatica nao fechou onboarding');",
            "  if(tabCalls[0]!=='overview') throw new Error('reconexao automatica nao abriu dashboard');",
            "}",
            "process.stdout.write('OK');",
            "}catch(e){console.error(e);process.exitCode=1;}",
            "})();",
        ])
        script = script.replace("__SCENARIO__", json.dumps(scenario))
        cp = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace")
        self.assertEqual(cp.returncode, 0, "cenario %s falhou: %s%s" % (scenario, cp.stdout, cp.stderr))
        self.assertEqual(cp.stdout, "OK")

    def test_remote_without_api_port_connects_automatically_when_plugin_is_running(self):
        self._run_ui_scenario("no_port_online")

    def test_remote_without_api_port_shows_onboarding_when_plugin_is_offline_and_reconnects(self):
        self._run_ui_scenario("no_port_offline")

    def test_remote_with_api_port_connects_when_backend_is_online(self):
        self._run_ui_scenario("with_port")

    def test_remote_with_api_port_polls_and_reconnects_when_backend_comes_online(self):
        self._run_ui_scenario("offline_port")


class SettingsMcpsDirectoryTests(PluginTestBase):
    """Aba Configurações: MCPs localizados/cadastrados com aparencia de diretorio de plugins."""

    def _ui_text(self):
        return (ROOT / "src" / "antigravity_plugin" / "ui.html").read_text(encoding="utf-8", errors="replace")

    def _extract_func(self, text, name):
        start = text.find("function %s(" % name)
        self.assertGreaterEqual(start, 0, "funcao JS %s ausente em ui.html" % name)
        if start >= 6 and text[start - 6:start] == "async ":
            start -= 6
        end = text.find("\n}\n", start)
        self.assertGreaterEqual(end, 0, "fim da funcao JS %s ausente em ui.html" % name)
        return text[start:end + 3]

    def _run_node(self, script):
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node ausente para validar o script da interface")
        cp = subprocess.run([node, "-e", script], capture_output=True, text=True,
                            timeout=30, encoding="utf-8", errors="replace")
        self.assertEqual(cp.returncode, 0, "script JS falhou: %s%s" % (cp.stdout, cp.stderr))
        self.assertEqual(cp.stdout, "OK")

    def _node_wrap(self, body, functions, prelude=""):
        text = self._ui_text()
        parts = [
            "function esc(s){return String(s==null?'':s).replace(/[&<>\"']/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[c]));}",
            "function ico(n){return '<i class=\"fas fa-'+(n||'info')+'\" aria-hidden=\"true\"></i>';}",
            prelude,
        ]
        for fn in functions:
            parts.append(self._extract_func(text, fn))
        parts.append("(async()=>{try{")
        parts.append(body)
        parts.append("process.stdout.write('OK');}catch(e){console.error(e&&e.stack||e);process.exitCode=1;}})();")
        return "\n".join(parts)

    def test_settings_renders_mcp_directory_shell_and_loads_catalog(self):
        script = self._node_wrap(
            "renderSettings();"
            "const html=els['tab-settings'].innerHTML;"
            "if(!html.includes('st-mcps-shell')) throw new Error('secao de MCPs ausente em Configuracoes');"
            "if(mcpsLoaded!==1) throw new Error('catalogo de MCPs nao carregado ao abrir Configuracoes');"
            "if(reportRendered!==1 || reportLoaded!==1) throw new Error('caixa de relatorio nao preservada');",
            ["renderSettings"],
            prelude=(
                "const state={status:{},settings:{},about:{},probe:{}};"
                "function ico(){return '';}"
                "const els={'tab-settings':{innerHTML:''}};"
                "const document={getElementById:id=>els[id]||null};"
                "let reportRendered=0, reportLoaded=0, mcpsLoaded=0;"
                "function renderReportBox(){reportRendered++;}"
                "function loadReportBox(){reportLoaded++;}"
                "function renderSettingsMcpsShell(){return '<div id=\"st-mcps-shell\">MCPs</div>';}"
                "function loadSettingsMcps(){mcpsLoaded++;}"
            ),
        )
        self._run_node(script)

    def test_settings_mcp_shell_has_directory_controls_and_internal_markup(self):
        script = self._node_wrap(
            "const html=renderSettingsMcpsShell();"
            "for(const label of ['Todos','Clientes','Servidores'])"
            "  if(!html.includes(label)) throw new Error('aba ausente: '+label);"
            "if(!html.includes('Procurar MCP')) throw new Error('busca Procurar MCP ausente');"
            "if(!html.includes('onSettingsMcpsQuery(')) throw new Error('busca nao chama onSettingsMcpsQuery');"
            "if(!html.includes(\"setSettingsMcpsKind('Cliente')\")) throw new Error('filtro Cliente ausente');"
            "if(!html.includes(\"setSettingsMcpsKind('Servidor')\")) throw new Error('filtro Servidor ausente');"
            "if(!html.includes(\"showTab('mcps')\")) throw new Error('atalho para o catalogo completo ausente');"
            "if(!html.includes('id=\"st-mcps-body\"')) throw new Error('corpo dos cards ausente');"
            "if(html.includes('<link')||html.includes('cds-')||html.includes('tailwind')) throw new Error('CSS externo da referencia usado');",
            ["renderSettingsMcpsShell"],
            prelude="const settingsMcpsState={q:'',kind:'',data:null,error:'',timer:null,pageSize:24};",
        )
        self._run_node(script)

    def test_settings_mcp_cards_show_name_description_type_vendor_and_link(self):
        prelude = (
            "const settingsMcpsState={q:'',kind:'',timer:null,pageSize:24,error:'',data:{"
            "available:true,total:2,catalog_total:10000,"
            "items:["
            "{name:'openrpc mcp server',kind:'Servidor',sources:['Glama'],description:'JSON-RPC pelo OpenRPC.',url:'https://glama.ai/mcp/servers/shanejonas/openrpc-mcp-server'},"
            "{name:'0226chester <ollama>',kind:'Cliente',sources:['PulseMCP'],description:'Conecta o Ollama local.',url:'javascript:alert(1)'}"
            "]}};"
            "const els={'st-mcps-body':{innerHTML:''}};"
            "const document={getElementById:id=>els[id]||null};"
        )
        script = self._node_wrap(
            "renderSettingsMcps();"
            "const html=els['st-mcps-body'].innerHTML;"
            "if(!html.includes('agents-grid')) throw new Error('grade de cards ausente');"
            "if(!html.includes('class=\"card\"')) throw new Error('cards internos ausentes');"
            "if(!html.includes('openrpc mcp server')) throw new Error('nome do MCP ausente');"
            "if(!html.includes('JSON-RPC pelo OpenRPC.')) throw new Error('explicacao simples ausente');"
            "if(!html.includes('Servidor')) throw new Error('tipo Servidor ausente');"
            "if(!html.includes('Por Glama')) throw new Error('fornecedor Por Glama ausente');"
            "if(!html.includes('Cliente') || !html.includes('Por PulseMCP')) throw new Error('tipo/fornecedor do cliente ausente');"
            "if(!html.includes('href=\"https://glama.ai/mcp/servers/shanejonas/openrpc-mcp-server\"')) throw new Error('link do MCP ausente');"
            "if(!html.includes('target=\"_blank\"')) throw new Error('link nao abre em nova aba');"
            "if(!html.includes('rel=\"noopener noreferrer\"')) throw new Error('link sem rel seguro');"
            "if(html.includes('<ollama>')) throw new Error('nome nao escapado');"
            "if(!html.includes('&lt;ollama&gt;')) throw new Error('escape de nome ausente');"
            "if(html.includes('javascript:alert')) throw new Error('URL perigosa renderizada');"
            "if(html.includes('cds-')||html.includes('<link')) throw new Error('CSS externo da referencia usado');"
            "if(!html.includes('10.000') && !html.includes('10000')) throw new Error('contagem do catalogo ausente');",
            ["settingsMcpInitials", "settingsMcpVendor", "renderSettingsMcps",
             "mcpRatingHtml", "mcpLogoHtml", "mcpInitials", "skillsSafeUrl"],
            prelude=prelude,
        )
        self._run_node(script)

    def test_settings_mcp_directory_handles_empty_missing_and_error_states(self):
        prelude = (
            "let settingsMcpsState={q:'',kind:'',timer:null,pageSize:24,error:'',data:null};"
            "const els={'st-mcps-body':{innerHTML:''}};"
            "const document={getElementById:id=>els[id]||null};"
        )
        body = (
            "settingsMcpsState.data=null; settingsMcpsState.error='Falha ao carregar o catalogo.';"
            "renderSettingsMcps();"
            "if(!els['st-mcps-body'].innerHTML.includes('Falha ao carregar o catalogo.')) throw new Error('erro nao exibido');"
            "settingsMcpsState.data={available:false,total:0,catalog_total:0,items:[]}; settingsMcpsState.error='';"
            "renderSettingsMcps();"
            "if(!els['st-mcps-body'].innerHTML.includes('Catalogo de MCPs nao encontrado')) throw new Error('catalogo ausente nao informado');"
            "settingsMcpsState.data={available:true,total:0,catalog_total:10000,items:[]};"
            "renderSettingsMcps();"
            "if(!els['st-mcps-body'].innerHTML.includes('Nenhum MCP encontrado')) throw new Error('estado vazio ausente');"
        )
        self._run_node(self._node_wrap(body, ["renderSettingsMcps"], prelude=prelude))

    def test_settings_mcp_loader_queries_catalog_with_search_and_kind_filter(self):
        prelude = (
            "const settingsMcpsState={q:'',kind:'',timer:null,pageSize:24,error:'',data:null};"
            "const calls=[]; let renders=0; let timers=[];"
            "async function api(method,url){calls.push(url); return {available:true,total:0,catalog_total:10000,items:[]};}"
            "function renderSettingsMcps(){renders++;}"
            "function setTimeout(fn,ms){timers.push({fn,ms}); return timers.length;}"
            "function clearTimeout(){}"
        )
        body = (
            "settingsMcpsState.q='openrpc'; settingsMcpsState.kind='Cliente';"
            "await loadSettingsMcps();"
            "if(calls.length!==1) throw new Error('loadSettingsMcps nao consultou /api/mcps');"
            "const u=calls[0];"
            "if(!u.startsWith('/api/mcps?')) throw new Error('rota incorreta: '+u);"
            "if(!u.includes('page=1') || !u.includes('page_size=24')) throw new Error('paginacao da secao incorreta: '+u);"
            "if(!u.includes('kind=Cliente') || !u.includes('q=openrpc')) throw new Error('filtros nao enviados: '+u);"
            "if(renders!==1) throw new Error('cards nao renderizados apos carregar');"
            "setSettingsMcpsKind('Servidor'); await Promise.resolve(); await Promise.resolve();"
            "if(!calls[1].includes('kind=Servidor')) throw new Error('filtro de tipo nao refeito: '+calls[1]);"
            "settingsMcpsState.q=''; timers=[];"
            "onSettingsMcpsQuery('notion');"
            "if(settingsMcpsState.q!=='notion') throw new Error('busca nao atualizada');"
            "if(timers.length!==1 || timers[0].ms!==350) throw new Error('debounce da busca ausente');"
            "timers[0].fn(); await Promise.resolve(); await Promise.resolve();"
            "if(!calls[2].includes('q=notion')) throw new Error('busca nao consultada: '+calls[2]);"
        )
        self._run_node(self._node_wrap(
            body,
            ["loadSettingsMcps", "setSettingsMcpsKind", "onSettingsMcpsQuery"],
            prelude=prelude,
        ))

    def test_settings_mcp_kind_filter_updates_buttons_without_recreating_shell(self):
        prelude = (
            "const settingsMcpsState={q:'',kind:'',timer:null,pageSize:24,error:'',data:null};"
            "const calls=[]; const toggled=[]; const attrs=[];"
            "async function api(method,url){calls.push(url); return {available:true,total:0,catalog_total:10000,items:[]};}"
            "function renderSettingsMcps(){}"
            "const buttons=['','Cliente','Servidor'].map(k=>({"
            "getAttribute:()=>k,"
            "classList:{toggle:(cls,on)=>{toggled.push([k,cls,on]);}},"
            "setAttribute:(n,v)=>{attrs.push([k,n,v]);}"
            "}));"
            "const document={"
            "getElementById:()=>({set outerHTML(v){throw new Error('shell recriado ao filtrar');},innerHTML:''}),"
            "querySelectorAll:(sel)=>sel==='#st-mcps-shell [data-mcp-kind]'?buttons:[]"
            "};"
        )
        body = (
            "setSettingsMcpsKind('Servidor'); await Promise.resolve(); await Promise.resolve();"
            "if(!calls[0].includes('kind=Servidor')) throw new Error('filtro nao aplicado');"
            "if(!attrs.some(a=>a[0]==='Servidor' && a[1]==='aria-pressed' && a[2]==='true')) throw new Error('botao ativo sem aria-pressed');"
            "if(!toggled.some(t=>t[0]==='Servidor' && t[1]==='sec' && t[2]===false)) throw new Error('botao ativo sem destaque');"
            "if(!toggled.some(t=>t[0]==='' && t[1]==='sec' && t[2]===true)) throw new Error('botao inativo sem estilo secundario');"
        )
        self._run_node(self._node_wrap(
            body,
            ["loadSettingsMcps", "setSettingsMcpsKind"],
            prelude=prelude,
        ))

    def test_ui_keeps_single_internal_style_block_and_does_not_copy_reference_css(self):
        text = self._ui_text()
        low = text.lower()
        self.assertNotIn("cds-card", low)
        self.assertNotIn("bg-surface-1", low)
        self.assertNotIn("data-cds=", low)
        self.assertEqual(text.count("<style"), 1)
        self.assertEqual(text.count('rel="stylesheet"'), text.count('href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/'))
        section = text[text.find("function renderSettingsMcpsShell("):]
        self.assertNotIn("<style", section)


class SkillsCatalogTabTests(PluginTestBase):
    """Aba skill / Habilidades: catalogo real em portugues, sem duplicidades."""

    _ui_text = SettingsMcpsDirectoryTests._ui_text
    _extract_func = SettingsMcpsDirectoryTests._extract_func
    _run_node = SettingsMcpsDirectoryTests._run_node
    _node_wrap = SettingsMcpsDirectoryTests._node_wrap

    def test_skills_loader_queries_catalog_with_search_source_and_debounce(self):
        prelude = (
            "const skillsState={q:'',source:'',page:1,pageSize:24,data:null,timer:null,error:'',seq:0};"
            "const calls=[]; let renders=0; let timers=[];"
            "async function api(method,url){calls.push(url); return {available:true,total:1,catalog_total:100,page:1,total_pages:1,items:[]};}"
            "function renderSkill(){renders++;}"
            "function setTimeout(fn,ms){timers.push({fn,ms}); return timers.length;}"
            "function clearTimeout(){}"
        )
        body = (
            "skillsState.q='design'; skillsState.source='SkillMD';"
            "await loadSkill();"
            "if(calls.length!==1 || !calls[0].startsWith('/api/skills?')) throw new Error('loadSkill nao consultou /api/skills');"
            "if(!calls[0].includes('page=1') || !calls[0].includes('page_size=24')) throw new Error('paginacao ausente: '+calls[0]);"
            "if(!calls[0].includes('q=design') || !calls[0].includes('source=SkillMD')) throw new Error('filtros ausentes: '+calls[0]);"
            "if(renders!==1) throw new Error('renderSkill nao executado');"
            "setSkillsFilter('source','ClawHub'); await Promise.resolve(); await Promise.resolve();"
            "if(!calls[1].includes('source=ClawHub')) throw new Error('filtro de fonte nao aplicado');"
            "timers=[]; onSkillsQuery('pdf');"
            "if(skillsState.q!=='pdf' || timers.length!==1 || timers[0].ms!==350) throw new Error('debounce da busca ausente');"
            "timers[0].fn(); await Promise.resolve(); await Promise.resolve();"
            "if(!calls[2].includes('q=pdf')) throw new Error('busca nao consultada: '+calls[2]);"
        )
        self._run_node(self._node_wrap(
            body, ["loadSkill", "onSkillsQuery", "setSkillsFilter"], prelude=prelude,
        ))

    def test_skills_cards_show_logo_name_description_link_and_sources(self):
        prelude = (
            "const els={'tab-skill':{innerHTML:''},'skills-body':{innerHTML:''}};"
            "const document={getElementById:(id)=>els[id]||null};"
            "const skillsState={q:'',source:'',page:2,pageSize:24,data:null,timer:null,error:''};"
        )
        body = (
            "skillsState.data={available:true,total:1,catalog_total:3210,page:2,total_pages:5,"
            "sources:['SkillMD','Skills.sh','ClawHub'],"
            "items:[{name:'Frontend Design',url:'https://skillmd.com/skills/anthropic/frontend-design',"
            "description:'Orienta criação de interfaces visuais marcantes.',"
            "logo:'https://github.com/anthropics.png?size=64',sources:['SkillMD','Skills.sh']}]};"
            "renderSkill();"
            "const html=els['tab-skill'].innerHTML+els['skills-body'].innerHTML;"
            "for(const needle of ['agents-grid','agent-logo-box','<img','https://github.com/anthropics.png',"
            "'onerror','agent-logo-fallback','Frontend Design','Orienta criação de interfaces','SkillMD','Skills.sh',"
            "'https://skillmd.com/skills/anthropic/frontend-design','página 2 de 5','gotoSkillsPage',"
            "'referrerpolicy=\"no-referrer\"','aria-label=\"Abrir página original de Frontend Design\"','aria-live=\"polite\"']){"
            "  if(!html.includes(needle)) throw new Error('ausente no card: '+needle);"
            "}"
            "if(html.includes('SKILL_ITEMS')) throw new Error('lista estatica ainda presente');"
            "skillsState.data={available:false,total:0,catalog_total:0,page:1,total_pages:1,items:[]};"
            "renderSkill();"
            "if(!els['tab-skill'].innerHTML.includes('não encontrado')) throw new Error('catalogo ausente nao informado');"
        )
        self._run_node(self._node_wrap(body, ["renderSkill", "skillsInitials", "skillsLogoHtml", "skillsSafeUrl"], prelude=prelude))

    def test_skills_cards_escape_malicious_payloads(self):
        prelude = (
            "const els={'tab-skill':{innerHTML:''},'skills-body':{innerHTML:''}};"
            "const document={getElementById:(id)=>els[id]||null};"
            "const skillsState={q:'',source:'',page:1,pageSize:24,data:null,timer:null,error:'',seq:0};"
        )
        body = (
            "skillsState.data={available:true,total:1,catalog_total:1,page:1,total_pages:1,sources:['X'],"
            "items:[{name:'\"><img src=x onerror=alert(1)>',"
            "description:'<script>alert(2)</script> Descrição segura.',"
            "logo:'javascript:alert(3)',url:'data:text/html,<script>alert(4)</script>',sources:['X']}]};"
            "renderSkill();"
            "const html=els['tab-skill'].innerHTML+els['skills-body'].innerHTML;"
            "if(html.includes('<img src=x onerror=alert(1)>')) throw new Error('nome sem escape');"
            "if(html.includes('<script>alert(2)')) throw new Error('descricao sem escape');"
            "if(html.includes('href=\"javascript:') || html.includes('src=\"javascript:')) throw new Error('URL perigosa no card');"
            "if(html.includes('href=\"data:')) throw new Error('URL data no card');"
            "if(!html.includes('&lt;script&gt;')) throw new Error('escape HTML ausente');"
        )
        self._run_node(self._node_wrap(body, ["renderSkill", "skillsInitials", "skillsLogoHtml", "skillsSafeUrl"], prelude=prelude))

    def test_skills_filter_cancels_debounce_and_ignores_stale_response(self):
        prelude = (
            "const skillsState={q:'',source:'',page:1,pageSize:24,data:null,timer:null,error:'',seq:0};"
            "const calls=[]; let cleared=0; let pending=[];"
            "async function api(method,url){calls.push(url); return new Promise(r=>pending.push(r));}"
            "function renderSkill(){}"
            "function setTimeout(fn,ms){return {fn,ms};}"
            "function clearTimeout(){cleared++;}"
        )
        body = (
            "onSkillsQuery('design');"
            "setSkillsFilter('source','SkillMD');"
            "if(cleared!==1) throw new Error('debounce nao cancelado ao filtrar');"
            "if(calls.length!==1 || !calls[0].includes('source=SkillMD')) throw new Error('filtro nao consultado');"
            "onSkillsQuery('pdf');"
            "onSkillsQuery('python');"
            "setSkillsFilter('source','ClawHub');"
            "if(calls.length!==2 || !calls[1].includes('source=ClawHub')) throw new Error('nova consulta ausente');"
            "pending[0]({available:true,total:999,page:1,total_pages:1,items:[]});"
            "await Promise.resolve(); await Promise.resolve();"
            "if(skillsState.data && skillsState.data.total===999) throw new Error('resposta antiga sobrescreveu a atual');"
            "pending[1]({available:true,total:7,page:1,total_pages:1,items:[]});"
            "await Promise.resolve(); await Promise.resolve();"
            "if(!skillsState.data || skillsState.data.total!==7) throw new Error('resposta atual nao aplicada');"
        )
        self._run_node(self._node_wrap(
            body, ["loadSkill", "onSkillsQuery", "setSkillsFilter"], prelude=prelude,
        ))

    def test_overview_counts_reads_skills_catalog(self):
        prelude = (
            "const els={'ov-mcps':{textContent:''},'ov-skills':{textContent:''}};"
            "const document={getElementById:(id)=>els[id]||null};"
            "const calls=[];"
            "async function api(method,url){calls.push(url);"
            "  if(url.startsWith('/api/mcps')) return {total:10000};"
            "  if(url.startsWith('/api/skills')) return {total:4321,catalog_total:4321};"
            "  return [];}"
        )
        body = (
            "await loadOverviewCounts();"
            "if(!calls.some(u=>u.startsWith('/api/skills?page_size=1'))) throw new Error('contagem de skills nao consultou /api/skills');"
            "if(els['ov-skills'].textContent!=='4.321') throw new Error('contagem de skills incorreta: '+els['ov-skills'].textContent);"
            "if(els['ov-mcps'].textContent!=='10.000') throw new Error('contagem de MCPs alterada');"
        )
        self._run_node(self._node_wrap(body, ["loadOverviewCounts"], prelude=prelude))

    def test_skills_tab_uses_internal_css_and_no_static_items(self):
        text = self._ui_text()
        self.assertNotIn("const SKILL_ITEMS", text)
        self.assertIn("const skillsState", text)
        self.assertIn("/api/skills", text)
        self.assertEqual(text.count("<style"), 1)


class McpsRatingAndLogoTests(PluginTestBase):
    """Catalogo de conectores: logotipo proprio e nota de qualidade de 1 a 5."""

    _ui_text = SettingsMcpsDirectoryTests._ui_text
    _extract_func = SettingsMcpsDirectoryTests._extract_func
    _run_node = SettingsMcpsDirectoryTests._run_node
    _node_wrap = SettingsMcpsDirectoryTests._node_wrap

    def test_mcp_cards_show_logo_and_quality_rating(self):
        prelude = (
            "const els={'tab-mcps':{innerHTML:''},'mcps-body':{innerHTML:''}};"
            "const document={getElementById:(id)=>els[id]||null};"
            "const mcpsState={q:'',kind:'',source:'',page:1,pageSize:50,data:null,timer:null,error:''};"
        )
        body = (
            "mcpsState.data={available:true,total:1,catalog_total:10000,page:1,total_pages:1,"
            "kinds:['Servidor'],sources:['Glama'],"
            "items:[{name:'postgres manager',url:'https://glama.ai/mcp/servers/acme/postgres',kind:'Servidor',"
            "description:'Gerencia bancos PostgreSQL.',logo:'https://github.com/acme.png?size=64',"
            "sources:['Glama'],rating:5}]};"
            "renderMcps();"
            "const html=els['tab-mcps'].innerHTML+els['mcps-body'].innerHTML;"
            "for(const needle of ['agent-logo-box','<img','https://github.com/acme.png',"
            "'referrerpolicy=\"no-referrer\"','agent-logo-fallback','agent-rating','Nota 5 de 5']){"
            "  if(!html.includes(needle)) throw new Error('ausente no card de conector: '+needle);"
            "}"
        )
        self._run_node(self._node_wrap(
            body, ["renderMcps", "mcpRatingHtml", "mcpLogoHtml", "mcpInitials", "skillsSafeUrl"], prelude=prelude,
        ))

    def test_settings_mcp_cards_show_logo_rating_and_escape_bad_logo(self):
        prelude = (
            "const els={'st-mcps-body':{innerHTML:''}};"
            "const document={getElementById:(id)=>els[id]||null};"
            "const settingsMcpsState={q:'',kind:'',data:null,error:'',timer:null,pageSize:24};"
        )
        body = (
            "settingsMcpsState.data={available:true,total:2,catalog_total:10000,"
            "items:[{name:'postgres',url:'https://glama.ai/mcp/servers/acme/postgres',kind:'Servidor',"
            "description:'Gerencia bancos.',logo:'https://github.com/acme.png?size=64',"
            "sources:'Glama',rating:4},"
            "{name:'ruim',url:'https://glama.ai/mcp/servers/acme/ruim',kind:'Servidor',"
            "description:'Teste.',logo:'javascript:alert(1)',sources:'Glama',rating:2}]};"
            "renderSettingsMcps();"
            "const html=els['st-mcps-body'].innerHTML;"
            "for(const needle of ['<img','https://github.com/acme.png','agent-rating','Nota 4 de 5','Nota 2 de 5']){"
            "  if(!html.includes(needle)) throw new Error('ausente: '+needle);"
            "}"
            "if(html.includes('src=\"javascript:')) throw new Error('logo inseguro aceito');"
        )
        self._run_node(self._node_wrap(
            body, ["renderSettingsMcps", "mcpRatingHtml", "mcpLogoHtml", "mcpInitials", "skillsSafeUrl",
                   "settingsMcpInitials", "settingsMcpVendor"],
            prelude=prelude,
        ))


class FloatingNotifDockTests(unittest.TestCase):
    """Icone circular flutuante de notificacoes de problemas na lateral direita."""

    def _ui_text(self):
        return (ROOT / "src" / "antigravity_plugin" / "ui.html").read_text(encoding="utf-8", errors="replace")

    def _extract_func(self, text, name):
        start = text.find("function %s(" % name)
        self.assertGreaterEqual(start, 0, "funcao JS %s ausente em ui.html" % name)
        if start >= 6 and text[start - 6:start] == "async ":
            start -= 6
        end = text.find("\n}\n", start)
        self.assertGreaterEqual(end, 0, "fim da funcao JS %s ausente em ui.html" % name)
        return text[start:end + 3]

    def test_floating_notif_dock_lifecycle_and_navigation(self):
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node ausente para validar o script da interface")
        text = self._ui_text()
        self.assertIn('id="notif-dock"', text)
        self.assertIn(".notif-dock-fab", text)
        self.assertIn("fa-bell", text)
        self.assertIn("fa-chevron-down", text)

        funcs = [
            "buildNotifExplanation",
            "isProblemNotifItem",
            "getProblemNotifications",
            "resolveNotifTarget",
            "expandNotifDock",
            "collapseNotifDock",
            "goToNotifFix",
            "renderNotifDock",
        ]
        extracted = "\n".join(self._extract_func(text, fn) for fn in funcs)
        script = "\n".join([
            "function esc(s){return String(s==null?'':s).replace(/[&<>\"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[c]));}",
            "function fmtDate(s){return String(s||'');}",
            "const ICONS={bell:'fa-bell',chevronDown:'fa-chevron-down',arrowRight:'fa-arrow-right',refresh:'fa-rotate',info:'fa-circle-info',trash:'fa-trash'};",
            "function ico(name){return '<i class=\"fas '+(ICONS[name]||'fa-circle-info')+'\" aria-hidden=\"true\"></i>';}",
            "function makeClassList(){const s=new Set(['hidden']);return {add(c){s.add(c);},remove(c){s.delete(c);},toggle(c,f){if(f)s.add(c);else s.delete(c);},contains(c){return s.has(c);}};}",
            "const dock={innerHTML:'',classList:makeClassList()};",
            "const body={classList:makeClassList()};",
            "const els={'notif-dock':dock,onboarding:{style:{display:'none'}}};",
            "const document={body,getElementById:(id)=>els[id]||null,querySelector:()=>null};",
            "function setTimeout(fn){return 0;}",
            "const tabCalls=[];",
            "function showTab(t){tabCalls.push(t);}",
            "const state={notifications:[],providers:[{id:'tokenrouter',name:'TokenRouter'}],models:[{id:'mdl_1',external_model_id:'deepseek/deepseek-v4',display_name:'DeepSeek V4'}],provSearch:'',openProviderCreds:null,notifSearch:'',filters:{q:'',provider:''}};",
            "const notifDockState={expanded:false,loading:false};",
            extracted,
            # 1) Sem problemas (somente info/success/resolvida) -> invisivel
            "state.notifications=[{id:1,severity:'info',title:'Failover ok',message_safe:'ok',action_required:0,resolved_at:null},{id:2,severity:'success',title:'Modelo recuperado',message_safe:'ok',action_required:0,resolved_at:null},{id:3,severity:'error',title:'Ja resolvida',message_safe:'401',action_required:1,resolved_at:'2027-01-01'}];",
            "renderNotifDock();",
            "if(!dock.classList.contains('hidden')) throw new Error('dock deveria ficar invisivel sem problemas');",
            "if(dock.innerHTML!=='') throw new Error('dock deveria ficar vazio sem problemas');",
            # 2) Com problemas -> icone circular colapsado com fa-bell e contagem exata (2)
            "state.notifications.push({id:10,provider_id:'tokenrouter',credential_id:'cred_1',severity:'error',title:'Token invalido',message_safe:'HTTP 401 unauthorized',action_required:1,auto_revalidate:1,resolved_at:null,created_at:'2027-01-01'});",
            "state.notifications.push({id:11,provider_id:'openrouter',model_id:'mdl_1',severity:'warning',title:'Modelo indisponivel: deepseek/deepseek-v4',message_safe:'HTTP 503 maintenance',action_required:0,auto_revalidate:0,resolved_at:null,created_at:'2027-01-01'});",
            "renderNotifDock();",
            "if(dock.classList.contains('hidden')) throw new Error('dock nao ficou visivel com problemas');",
            "if(!dock.innerHTML.includes('notif-dock-fab')) throw new Error('botao circular ausente');",
            "if(!dock.innerHTML.includes('fa-bell')) throw new Error('icone fa-bell ausente');",
            "if(!dock.innerHTML.includes('>2<')) throw new Error('contagem de problemas incorreta: '+dock.innerHTML);",
            # 3) Expandir -> mostra painel com head e seta para baixo (fa-chevron-down)
            "expandNotifDock();",
            "if(!notifDockState.expanded) throw new Error('dock nao expandiu');",
            "if(!dock.innerHTML.includes('notif-dock-panel')) throw new Error('painel expandido ausente');",
            "if(!dock.innerHTML.includes('notif-dock-head')) throw new Error('head do painel ausente');",
            "if(!dock.innerHTML.includes('fa-chevron-down')) throw new Error('icone seta para baixo ausente');",
            # 4) Clique na notificacao direciona para o local de correcao SEM colapsar
            "goToNotifFix(10);",
            "if(tabCalls[0]!=='providers') throw new Error('nao direcionou para providers: '+tabCalls[0]);",
            "if(state.provSearch!=='TokenRouter') throw new Error('provSearch nao preenchido: '+state.provSearch);",
            "if(state.openProviderCreds!=='tokenrouter') throw new Error('tokens do fornecedor nao expandidos');",
            "if(!notifDockState.expanded) throw new Error('painel colapsou indevidamente ao clicar em notificacao');",
            "goToNotifFix(11);",
            "if(tabCalls[1]!=='models') throw new Error('nao direcionou para models: '+tabCalls[1]);",
            "if(state.filters.q!=='deepseek/deepseek-v4') throw new Error('filtro do modelo incorreto: '+state.filters.q);",
            "if(!notifDockState.expanded) throw new Error('painel colapsou indevidamente ao ir para modelos');",
            # 5) Colapsar somente pelo head/seta para baixo
            "collapseNotifDock();",
            "if(notifDockState.expanded) throw new Error('painel nao colapsou ao acionar collapseNotifDock');",
            "if(!dock.innerHTML.includes('notif-dock-fab')) throw new Error('nao voltou ao icone circular');",
            # 6) Quando todos os problemas sao resolvidos -> some automaticamente
            "state.notifications=[];",
            "renderNotifDock();",
            "if(!dock.classList.contains('hidden')) throw new Error('dock nao sumiu ao zerar problemas');",
            "process.stdout.write('OK');",
        ])
        cp = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace")
        self.assertEqual(cp.returncode, 0, "FloatingNotifDockTests falhou: %s%s" % (cp.stdout, cp.stderr))
        self.assertEqual(cp.stdout, "OK")


class UiEnhancementsAndStarsTests(unittest.TestCase):
    """Testes de estrelas globais, ordenacao Melhores indicacoes, layout MCP, Ajuda/Ollama e onboarding Agentes."""

    def _ui_text(self):
        return (ROOT / "src" / "antigravity_plugin" / "ui.html").read_text(encoding="utf-8", errors="replace")

    def _extract_func(self, text, name):
        start = text.find("function %s(" % name)
        self.assertGreaterEqual(start, 0, "funcao JS %s ausente em ui.html" % name)
        if start >= 6 and text[start - 6:start] == "async ":
            start -= 6
        end = text.find("\n}\n", start)
        self.assertGreaterEqual(end, 0, "fim da funcao JS %s ausente em ui.html" % name)
        return text[start:end + 3]

    def test_ui_contains_icons_help_ollama_agents_caption_and_mcp_head_row(self):
        text = self._ui_text()
        self.assertIn('data-tab="help"', text)
        self.assertIn('id="tab-help"', text)
        self.assertIn("Escolha seu cérebro para usar com nosso sistema na instalação.", text)
        self.assertIn("Como usar o Ollama", text)
        self.assertIn("ollama pull", text)
        self.assertIn(".provider-card.no-icon", text)
        self.assertIn(".mcp-head-row", text)
        self.assertIn("Melhores indicações", text)
        self.assertIn("Conexão local com o Antigravity IDE", text)

    def test_help_documents_mcp_server_and_agent_connection(self):
        text = self._ui_text()
        for needle in (
            "Servidor MCP antigravity-canalqb",
            "antigravity_plugin.mcp_bridge",
            "pythonw.exe",
            "list_gateway_models",
            "ask_gateway_model",
            "gateway_status",
            "opencode.jsonc",
            "mcp.servers",
            "mcpServers",
            "Antigravity",
            "sync-agents",
            "timeout",
        ):
            self.assertIn(needle, text)

    def test_stars_toggle_and_sort_by_best_recommendations(self):
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node ausente para validar o script da interface")
        text = self._ui_text()
        funcs = [
            "getStarClientId",
            "saveLocalStarsMine",
            "starKey",
            "starCount",
            "isStarred",
            "starBtnHtml",
            "sortByStarsBtnHtml",
            "sortItemsByStars",
            "updateStarButtonsDom",
            "toggleStar",
            "providerLogoUrl",
        ]
        extracted = "\n".join(self._extract_func(text, fn) for fn in funcs)
        script = "\n".join([
            "function esc(s){return String(s==null?'':s).replace(/[&<>\"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[c]));}",
            "const localStorage={_d:{},getItem(k){return this._d[k]||null;},setItem(k,v){this._d[k]=String(v);}};",
            "const document={querySelectorAll:()=>[]};",
            "const STARS_API_BASE='https://antigravity-presence.qrodrigob.workers.dev';",
            "const fetchCalls=[];",
            "const fetch=async(url,opt)=>{fetchCalls.push({url,opt});return {ok:true,json:async()=>({ok:true,count:5})};};",
            "function rerenderStarredKind(){}",
            "const starsState={counts:{'provider:nvidia':12,'provider:openrouter':3},mine:new Set(),loaded:true,loading:false,sortByStars:{provider:true,model:false,mcp:false,skill:false}};",
            extracted,
            "(async()=>{",
            "const btnOff=starBtnHtml('provider','openrouter');",
            "if(btnOff.includes(' starred')) throw new Error('estrela nao clicada deveria iniciar cinza');",
            "if(!btnOff.includes('>3<')) throw new Error('contador inicial incorreto');",
            "await toggleStar('provider','openrouter');",
            "if(!isStarred('provider','openrouter')) throw new Error('estrela nao ficou marcada apos clique');",
            "if(starCount('provider','openrouter')!==5) throw new Error('contador remoto nao aplicado');",
            "const btnOn=starBtnHtml('provider','openrouter');",
            "if(!btnOn.includes(' starred')) throw new Error('classe starred ausente apos clique');",
            "const ranked=sortItemsByStars('provider',[{id:'custom'},{id:'openrouter'},{id:'nvidia'}],p=>p.id);",
            "if(ranked[0].id!=='nvidia' || ranked[1].id!=='openrouter' || ranked[2].id!=='custom') throw new Error('ordenacao Melhores indicacoes incorreta: '+ranked.map(x=>x.id).join(','));",
            "if(providerLogoUrl({id:'local',base_url:'http://127.0.0.1:11434'})!=='') throw new Error('local sem dominio deveria ficar sem icone');",
            "if(!providerLogoUrl({id:'nvidia',token_url:'https://build.nvidia.com/'}).includes('nvidia.com')) throw new Error('logo nvidia nao resolvido');",
            "process.stdout.write('OK');",
            "})().catch(e=>{console.error(e);process.exitCode=1;});",
        ])
        cp = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace")
        self.assertEqual(cp.returncode, 0, "UiEnhancementsAndStarsTests falhou: %s%s" % (cp.stdout, cp.stderr))
        self.assertEqual(cp.stdout, "OK")


if __name__ == "__main__":
    unittest.main()
