"""Regressoes de validacao e distribuicao de tokens para agentes.

O painel marcava credenciais como 'valid' apos um GET leve de modelos, mesmo
quando a conta estava sem saldo para chat (HTTP 403 'Insufficient balance'),
e o seletor de credenciais ainda exportava esses modelos para o Antigravity,
Claude, OpenCode e outros agentes, que reportavam 'token expirado/invalido'.
"""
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

from antigravity_plugin import db, providers, proxy_manager, routing  # noqa: E402


class _FakeHttpError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__("HTTP %s" % status)
        self.status = status
        self.body = body
        self.payload = json.loads(body) if body.startswith("{") else {}


class TokenDistributionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="apc-tokens-"))
        self._old = os.environ.get("ANTIGRAVITY_PLUGIN_DATA_DIR")
        os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = str(self.tmp)
        db.init_db()

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ANTIGRAVITY_PLUGIN_DATA_DIR", None)
        else:
            os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = self._old
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_pick_credential_never_returns_exhausted_token_by_default(self):
        c = providers.add_credential("tokenrouter", "sem saldo", "tr-token-1", priority=1)
        providers._update_credential_result(c["id"], providers.STATE_QUOTA, "403",
                                            "Cota/credito insuficiente (HTTP 403): Insufficient balance.")
        self.assertIsNone(providers.pick_credential("tokenrouter"))
        self.assertEqual(providers.pick_credential("tokenrouter", allow_hard_bad=True)["id"], c["id"])

    def test_addon_models_not_exported_when_all_credentials_exhausted(self):
        c = providers.add_credential("tokenrouter", "sem saldo", "tr-token-2", priority=1)
        providers._update_credential_result(c["id"], providers.STATE_QUOTA, "403", "Insufficient balance")
        providers.create_custom_model("tokenrouter", {
            "external_model_id": "deepseek/deepseek-chat",
            "display_name": "DeepSeek Chat", "show_in_antigravity": 1,
        })
        with mock.patch.object(proxy_manager, "get_web_port", return_value=50998):
            res = proxy_manager.write_addon_models()
        self.assertEqual(res.get("exported", 0), 0, "modelos sem saldo nao devem ser distribuidos")
        self.assertGreaterEqual(res.get("skipped_no_token", 0), 1)

    def test_validate_credential_chat_probe_detects_insufficient_balance(self):
        c = providers.add_credential("tokenrouter", "sem saldo", "tr-token-3", priority=1)
        providers.create_custom_model("tokenrouter", {
            "external_model_id": "deepseek/deepseek-chat",
            "display_name": "DeepSeek Chat", "show_in_antigravity": 1,
        })

        def fake_http(method, url, headers=None, body=None, timeout=None):
            if method.upper() == "GET":
                return 200, {"data": [{"id": "deepseek/deepseek-chat"}]}, {}
            raise providers.HttpError(403, '{"error":{"message":"Insufficient balance. Your account quota is running low ($0.00)"}}')

        with mock.patch.object(providers, "http_request", side_effect=fake_http):
            res = providers.validate_credential(c["id"])
        self.assertEqual(res["status"], providers.STATE_QUOTA, res)
        row = providers.get_credential_row(c["id"])
        self.assertNotEqual(row["status"], "valid")

    def test_chat_probe_skips_non_chat_models(self):
        cred = providers.add_credential("nvidia", "valida", "nvapi-OK-CHAT", priority=1)
        providers.create_custom_model("nvidia", {
            "external_model_id": "fastino/gliner2-pii",
            "display_name": "Gliner PII", "show_in_antigravity": 1,
        })
        providers.create_custom_model("nvidia", {
            "external_model_id": "nvidia/nemotron-3-ultra-550b-a55b",
            "display_name": "Nemotron Ultra", "show_in_antigravity": 1,
        })

        def fake_http(method, url, headers=None, body=None, timeout=None):
            if method.upper() == "GET":
                return 200, {"data": [{"id": "x"}]}, {}
            sent = json.loads(body.decode("utf-8")) if isinstance(body, bytes) else json.loads(body or "{}")
            if "gliner" in str(sent.get("model") or ""):
                raise TimeoutError("modelo nao conversacional travou")
            return 200, {"choices": [{"message": {"content": "ok"}}]}, {}

        with mock.patch.object(providers, "http_request", side_effect=fake_http):
            res = providers.validate_credential(cred["id"])
        self.assertEqual(res["status"], providers.STATE_VALID, res)
        self.assertIn("chat confirmado", res.get("message") or "")

    def test_chat_probe_tries_next_model_when_first_times_out(self):
        cred = providers.add_credential("nvidia", "valida", "nvapi-OK-MULTI", priority=1)
        providers.create_custom_model("nvidia", {
            "external_model_id": "minimaxai/minimax-m3.1-flash",
            "display_name": "Minimax", "show_in_antigravity": 1,
        })
        providers.create_custom_model("nvidia", {
            "external_model_id": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
            "display_name": "Nemotron Nano", "show_in_antigravity": 1,
        })

        def fake_http(method, url, headers=None, body=None, timeout=None):
            if method.upper() == "GET":
                return 200, {"data": [{"id": "x"}]}, {}
            sent = json.loads(body.decode("utf-8")) if isinstance(body, bytes) else json.loads(body or "{}")
            if "minimax" in str(sent.get("model") or ""):
                raise TimeoutError("modelo travado")
            return 200, {"choices": [{"message": {"content": "ok"}}]}, {}

        with mock.patch.object(providers, "http_request", side_effect=fake_http):
            res = providers.validate_credential(cred["id"])
        self.assertEqual(res["status"], providers.STATE_VALID, res)
        self.assertIn("chat confirmado", res.get("message") or "")

    def test_relay_does_not_retry_hard_auth_error_three_times(self):
        c = providers.add_credential("tokenrouter", "sem saldo", "tr-token-4", priority=1)
        mdl = providers.create_custom_model("tokenrouter", {
            "external_model_id": "deepseek/deepseek-chat",
            "display_name": "DeepSeek Chat",
        })
        calls = []

        def fake_open(method, url, headers=None, body=None, timeout=None):
            calls.append(url)
            return _FakeResp(403, b'{"error":{"message":"Insufficient balance"}}')

        with mock.patch.object(routing.http_pool, "open_pooled_request", side_effect=fake_open):
            status, _hdrs, _stream, err = routing.relay_upstream_open(
                "tokenrouter", "chat/completions", "POST", b"{}",
                {"Content-Type": "application/json", "X-CQb-Model-Id": mdl["id"]},
            )
        self.assertEqual(status, 403)
        self.assertEqual(len(calls), 1, "erro duro de autenticacao/cota nao deve ser retentado 3 vezes")
        self.assertIn(b"Insufficient balance", err or b"")


class _FakeResp:
    def __init__(self, status: int, body: bytes):
        self.status = status
        self._body = body
        self.headers = {"Content-Type": "application/json"}

    def read(self, n: int = -1) -> bytes:
        return self._body

    def close(self) -> None:
        pass


if __name__ == "__main__":
    unittest.main()
