"""Testes do nucleo do Antigravity plugin canalqb (somente stdlib)."""
from __future__ import annotations

import json
import os
import shutil
import socket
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


class PluginTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="apc-test-"))
        self.data = self.tmp / "data"
        self.data.mkdir()
        os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = str(self.data)
        from antigravity_plugin import db, paths
        self.paths = paths
        self.db = db
        db.init_db()
        db.set_setting("addon_data_dir", str(self.data / "addon-data"), "test")
        db.set_setting("web_port", "50996", "test")

    def tearDown(self):
        os.environ.pop("ANTIGRAVITY_PLUGIN_DATA_DIR", None)
        shutil.rmtree(self.tmp, ignore_errors=True)


class SecurityTests(PluginTestBase):
    def test_dpapi_roundtrip_and_mask(self):
        from antigravity_plugin import security
        token = "nvapi-teste-1234567890ABCD"
        enc = security.protect(token)
        self.assertTrue(enc.startswith("dpapi:") or enc.startswith("b64:"))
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
        self.assertEqual(state, providers.STATE_MODEL_UNAVAILABLE)
        self.assertIn("suportado", msg.lower())
        state, msg = providers.classify_error(403, '{"error":{"message":"Management key does not have permission for this request","code":403}}')
        self.assertEqual(state, providers.STATE_MODEL_NO_ACCESS)
        self.assertIn("management key", msg.lower())
        self.assertIn("api key", msg.lower())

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

    def test_notifications_dedupe_and_read(self):
        from antigravity_plugin import notifications
        n1 = notifications.notify("Teste", "mensagem", provider_id="nvidia")
        n2 = notifications.notify("Teste", "mensagem", provider_id="nvidia")
        self.assertEqual(n1, n2)
        self.assertEqual(notifications.unread_count(), 1)
        notifications.mark_read(n1)
        self.assertEqual(notifications.unread_count(), 0)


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

    def test_port_validation(self):
        from antigravity_plugin import proxy_manager
        self.assertFalse(proxy_manager.validate_port(80)[0])
        self.assertFalse(proxy_manager.validate_port("abc")[0])
        self.assertFalse(proxy_manager.validate_port(70000)[0])
        self.assertFalse(proxy_manager.validate_port(11434)[0])
        self.assertFalse(proxy_manager.validate_port(50996)[0])
        ok, _ = proxy_manager.validate_port(51001, allow_same=True)
        self.assertTrue(ok)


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
                            {"label": "t1", "token": "nvapi-API-1234", "priority": 1, "validate": False})
            self.assertEqual(st, 201)
            self.assertNotIn("secret", cred["credential"])
            st, creds = call("GET", "/api/providers/nvidia/credentials")
            self.assertEqual(len(creds), 1)
            self.assertNotIn("secret", creds[0])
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
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
