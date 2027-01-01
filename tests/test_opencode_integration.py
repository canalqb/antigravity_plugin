"""Testes da integracao do OpenCode (opencode.jsonc) ao gateway local."""
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from antigravity_plugin import db, opencode_integration as oi, proxy_manager, providers


SAMPLE_JSONC = """{
  // comentario de topo
  "$schema": "https://opencode.ai/config.json",
  "model": "ollama-local/dolphin3:8b",
  "provider": {
    "nvidia": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "NVIDIA",
      "options": {
        "baseURL": "https://integrate.api.nvidia.com/v1",
        "apiKey": "nvapi-segredo-nao-tocar"
      },
      "models": {
        "moonshotai/kimi-k2": { "name": "Kimi K2", "tool_call": true }
      }
    },
    "ollama-local": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "Ollama Local",
      "options": { "baseURL": "http://127.0.0.1:11434/v1" },
      "models": {
        "dolphin3:8b": { "name": "Dolphin 3 8B" }
      },
    }
  },
  "mcp": {
    // comentario dentro do MCP
    "exemplo": { "type": "local", "command": ["node", "server.js"] },
  }
}
"""


def _fake_gateway_models():
    return [
        {"id": "m1", "provider_id": "p-anthropic", "external_model_id": "claude-opus-5-6",
         "display_name": "Claude Opus 5.6", "capabilities": ["reasoning", "vision"],
         "pricing_metadata": "{}", "context_window": 200000, "output_limit": 32000,
         "updated_at": "", "provider_name": "Anthropic"},
        {"id": "m2", "provider_id": "p-google", "external_model_id": "gemini-3-pro",
         "display_name": "Gemini 3 Pro", "capabilities": [], "pricing_metadata": "{}",
         "context_window": 0, "output_limit": 0, "updated_at": "", "provider_name": "Google"},
    ]


def _fake_antigravity_state():
    return {"models": [
        {"id": "m1", "effective_in_antigravity": True, "chat_compatible": True},
        {"id": "m2", "effective_in_antigravity": True, "chat_compatible": True},
    ]}


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="apc-open-code-"))
        os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = str(self.tmp / "data")
        os.environ.pop("OPENCODE_CONFIG", None)
        os.environ.pop("XDG_CONFIG_HOME", None)
        db.init_db()
        db.set_setting("web_port", "50996", "test")
        self.cfg = self.tmp / "opencode.jsonc"
        os.environ["ANTIGRAVITY_OPENCODE_CONFIG"] = str(self.cfg)

    def tearDown(self):
        os.environ.pop("ANTIGRAVITY_PLUGIN_DATA_DIR", None)
        os.environ.pop("ANTIGRAVITY_OPENCODE_CONFIG", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, text, encoding="utf-8", newline=""):
        with open(self.cfg, "w", encoding=encoding, newline=newline) as fh:
            fh.write(text)

    def _read(self):
        with open(self.cfg, "r", encoding="utf-8", newline="") as fh:
            return fh.read()

    def _sync(self, repair_only=False, models=None):
        with mock.patch.object(oi, "selected_gateway_models", return_value=models if models is not None else _fake_gateway_models()):
            return oi.sync_from_antigravity(repair_only=repair_only)


class JsoncRepairTests(unittest.TestCase):
    def test_valid_jsonc_with_comments_and_trailing_commas_is_accepted(self):
        fixed, fixes = oi.repair_jsonc(SAMPLE_JSONC)
        self.assertEqual(fixes, [])
        self.assertEqual(fixed, SAMPLE_JSONC)
        data = oi.parse_jsonc(SAMPLE_JSONC)
        self.assertIn("nvidia", data["provider"])
        self.assertIn("ollama-local", data["provider"])

    def test_missing_comma_between_members_is_fixed(self):
        broken = '{\n  "a": 1\n  "b": 2\n}\n'
        fixed, fixes = oi.repair_jsonc(broken)
        self.assertTrue(any("ausente" in f for f in fixes))
        self.assertEqual(json.loads(oi.jsonc_to_json(fixed)), {"a": 1, "b": 2})
        self.assertNotIn("\"a\": 1,", broken)

    def test_duplicate_and_leading_commas_are_removed(self):
        broken = '{\n  "a": 1,,\n  , "b": [1,, 2,],\n}\n'
        fixed, fixes = oi.repair_jsonc(broken)
        self.assertGreaterEqual(len(fixes), 3)
        self.assertEqual(json.loads(oi.jsonc_to_json(fixed)), {"a": 1, "b": [1, 2]})

    def test_bom_is_removed(self):
        fixed, fixes = oi.repair_jsonc("\ufeff{\"a\": 1}")
        self.assertTrue(fixed.startswith("{"))
        self.assertTrue(any("BOM" in f for f in fixes))

    def test_unclosed_string_raises_with_location(self):
        with self.assertRaises(oi.JSONCError) as ctx:
            oi.repair_jsonc('{\n  "a": "sem fim\n}\n')
        self.assertGreaterEqual(ctx.exception.line, 2)

    def test_missing_brace_raises(self):
        with self.assertRaises(oi.JSONCError):
            oi.repair_jsonc('{"a": {"b": 1}')


class OpenCodeSyncTests(_Base):
    def test_state_before_integration(self):
        self._write(SAMPLE_JSONC)
        st = oi.state()
        self.assertTrue(st["detected"])
        self.assertTrue(st["valid"])
        self.assertEqual(st["fixes_needed"], 0)
        self.assertFalse(st["integrated"])
        self.assertEqual(st["gateway_base_url"], "http://127.0.0.1:50996/v1")

    def test_sync_inserts_provider_preserving_original_providers_and_comments(self):
        self._write(SAMPLE_JSONC)
        res = self._sync()
        self.assertTrue(res["ok"])
        self.assertTrue(res["changed"])
        self.assertEqual(res["models"], 2)
        self.assertTrue(Path(res["backup"]).is_file())
        self.assertEqual(Path(res["backup"]).read_text(encoding="utf-8"), SAMPLE_JSONC)
        text = self._read()
        # comentarios e provedores originais intactos
        self.assertIn("// comentario de topo", text)
        self.assertIn("// comentario dentro do MCP", text)
        self.assertIn("nvapi-segredo-nao-tocar", text)
        data = oi.parse_jsonc(text)
        self.assertEqual(set(data["provider"]), {"nvidia", "ollama-local", "antigravity-canalqb"})
        block = data["provider"]["antigravity-canalqb"]
        self.assertEqual(block["npm"], "@ai-sdk/openai-compatible")
        self.assertEqual(block["options"]["baseURL"], "http://127.0.0.1:50996/v1")
        self.assertEqual(block["options"]["apiKey"], "antigravity-local")
        self.assertEqual(set(block["models"]),
                         {"claude-opus-5-6", "claude-opus-5-6--thinking-disabled", "gemini-3-pro"})
        opus = block["models"]["claude-opus-5-6"]
        self.assertEqual(opus["name"], "Claude Opus 5.6")
        self.assertEqual(opus["limit"], {"context": 200000, "output": 32000})
        self.assertTrue(opus["reasoning"])
        self.assertTrue(opus["tool_call"])
        self.assertTrue(opus["attachment"])
        gem = block["models"]["gemini-3-pro"]
        self.assertEqual(gem["limit"], {"context": 131072, "output": 32768})
        self.assertFalse(gem["reasoning"])
        self.assertNotIn("attachment", gem)
        # estado reflete a integracao
        self.assertTrue(oi.is_integrated())
        st = oi.state()
        self.assertEqual(st["models_in_block"], 3)
        self.assertEqual(st["base_url"], "http://127.0.0.1:50996/v1")

    def test_sync_sorts_provider_keys_alphabetically_keeping_comments_attached(self):
        original = (
            '{\n'
            '  "provider": {\n'
            '    // comentario do zeta\n'
            '    "zeta": { "name": "Zeta" },\n'
            '    // comentario do alpha\n'
            '    "alpha": { "name": "Alpha" },\n'
            '    "nvidia": { "name": "NVIDIA" }\n'
            '  }\n'
            '}\n'
        )
        self._write(original)
        res = self._sync()
        self.assertTrue(res["ok"])
        self.assertTrue(res["changed"])
        text = self._read()
        data = oi.parse_jsonc(text)
        self.assertEqual(list(data["provider"]),
                         ["alpha", "antigravity-canalqb", "nvidia", "zeta"])
        self.assertIn('// comentario do alpha\n    "alpha"', text)
        self.assertIn('// comentario do zeta\n    "zeta"', text)
        second = self._sync()
        self.assertFalse(second["changed"])
        self.assertEqual(self._read(), text)

    def test_sync_orders_managed_models_alphabetically_by_model_id(self):
        def model(mid, ext):
            return {"id": mid, "provider_id": "p-" + mid, "external_model_id": ext,
                    "display_name": ext, "capabilities": ["text"],
                    "pricing_metadata": "{}", "context_window": 0, "output_limit": 0,
                    "updated_at": "", "provider_name": "Gateway"}
        self._write(SAMPLE_JSONC)
        models = [
            model("m1", "z-ai/glm-5.3-flash"),
            model("m2", "anthropic/claude-opus-5-6"),
            model("m3", "Beta/model"),
        ]
        res = self._sync(models=models)
        self.assertTrue(res["ok"])
        text = self._read()
        data = json.loads(oi.jsonc_to_json(text))
        self.assertEqual(list(data["provider"]["antigravity-canalqb"]["models"]),
                         ["anthropic/claude-opus-5-6", "Beta/model", "z-ai/glm-5.3-flash"])

    def test_selected_gateway_models_sorted_alphabetically_by_model_id(self):
        gateway = [
            {"id": "m1", "provider_id": "p", "external_model_id": "z-ai/glm-5.3-flash",
             "display_name": "AAA", "capabilities": ["text"], "pricing_metadata": "{}",
             "context_window": 0, "output_limit": 0, "updated_at": "",
             "provider_name": "Alpha"},
            {"id": "m2", "provider_id": "p", "external_model_id": "anthropic/claude-opus-5-6",
             "display_name": "ZZZ", "capabilities": ["text"], "pricing_metadata": "{}",
             "context_window": 0, "output_limit": 0, "updated_at": "",
             "provider_name": "Zeta"},
            {"id": "m3", "provider_id": "p", "external_model_id": "Beta/model",
             "display_name": "MMM", "capabilities": ["text"], "pricing_metadata": "{}",
             "context_window": 0, "output_limit": 0, "updated_at": "",
             "provider_name": "Aaa"},
        ]
        state = {"models": [
            {"id": m["id"], "effective_in_antigravity": True, "chat_compatible": True}
            for m in gateway
        ]}
        with mock.patch.object(providers, "list_gateway_models", return_value=gateway), \
             mock.patch.object(providers, "list_antigravity_models_state", return_value=state):
            selected = oi.selected_gateway_models()
        self.assertEqual([m["external_model_id"] for m in selected],
                         ["anthropic/claude-opus-5-6", "Beta/model", "z-ai/glm-5.3-flash"])

    def test_resolve_gateway_model_accepts_thinking_disabled_suffix(self):
        from antigravity_plugin import providers
        providers.add_credential("tokenrouter", "t1", "sk-TR-1111")
        conn = db.connect()
        try:
            ts = db.now_iso()
            conn.execute(
                "INSERT OR IGNORE INTO providers (id, name, base_url, auth_type, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                ("tokenrouter", "TokenRouter", "https://api.tokenrouter.com/v1", "none", ts, ts),
            )
            conn.execute(
                """INSERT INTO models (id, provider_id, external_model_id, display_name, capabilities,
                   first_seen_at, last_seen_at, enabled, show_in_antigravity, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                ("m1", "tokenrouter", "deepseek/deepseek-v4.1-flash-1214-free",
                 "DeepSeek Free", json.dumps(["reasoning", "text"]), ts, ts, 1, 1, ts, ts),
            )
            conn.commit()
        finally:
            conn.close()
        base = providers.resolve_gateway_model("deepseek/deepseek-v4.1-flash-1214-free")
        suffix = providers.THINKING_DISABLED_SUFFIX
        disabled = providers.resolve_gateway_model("deepseek/deepseek-v4.1-flash-1214-free" + suffix)
        self.assertEqual(base["id"], "m1")
        self.assertEqual(disabled["id"], "m1")
        self.assertFalse(base.get("thinking_disabled"))
        self.assertTrue(disabled.get("thinking_disabled"))

    def test_render_provider_block_adds_thinking_disabled_variant_for_reasoning_models(self):
        def model(mid, ext, caps, name):
            return {"id": mid, "provider_id": "p-" + mid, "external_model_id": ext,
                    "display_name": name, "capabilities": caps,
                    "pricing_metadata": "{}", "context_window": 0, "output_limit": 0,
                    "updated_at": "", "provider_name": "Gateway"}
        models = [
            model("m1", "z-ai/reasoning", ["reasoning", "text"], "Z Raciocina"),
            model("m2", "alpha/plain", ["text"], "Alpha Simples"),
        ]
        self._write(SAMPLE_JSONC)
        res = self._sync(models=models)
        self.assertTrue(res["ok"])
        block = json.loads(oi.jsonc_to_json(self._read()))["provider"]["antigravity-canalqb"]["models"]
        keys = list(block)
        self.assertEqual(keys, sorted(keys, key=str.casefold))
        self.assertEqual(keys, [
            "alpha/plain", "z-ai/reasoning", "z-ai/reasoning--thinking-disabled",
        ])
        self.assertTrue(block["z-ai/reasoning"]["reasoning"])
        self.assertEqual(block["z-ai/reasoning"]["name"], "Z Raciocina")
        disabled = block["z-ai/reasoning--thinking-disabled"]
        self.assertFalse(disabled["reasoning"])
        self.assertEqual(disabled["name"], "Z Raciocina (thinking=disabled)")
        self.assertEqual(disabled["limit"], block["z-ai/reasoning"]["limit"])
        self.assertNotIn("alpha/plain--thinking-disabled", block)
        second = self._sync(models=models)
        self.assertFalse(second["changed"])

    def test_second_sync_is_idempotent(self):
        self._write(SAMPLE_JSONC)
        first = self._sync()
        self.assertTrue(first["changed"])
        after_first = self._read()
        second = self._sync()
        self.assertTrue(second["ok"])
        self.assertFalse(second["changed"])
        self.assertEqual(second["backup"], "")
        self.assertEqual(self._read(), after_first)

    def test_sync_updates_existing_managed_block_when_models_change(self):
        self._write(SAMPLE_JSONC)
        self._sync()
        models = _fake_gateway_models()[:1]
        res = self._sync(models=models)
        self.assertTrue(res["changed"])
        data = oi.parse_jsonc(self._read())
        self.assertEqual(set(data["provider"]["antigravity-canalqb"]["models"]),
                         {"claude-opus-5-6", "claude-opus-5-6--thinking-disabled"})
        self.assertIn("nvidia", data["provider"])

    def test_sync_preserves_crlf(self):
        self._write(SAMPLE_JSONC.replace("\n", "\r\n"), newline="")
        res = self._sync()
        self.assertTrue(res["changed"])
        raw = self.cfg.read_bytes()
        self.assertGreater(raw.count(b"\r\n"), 0)
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))

    def test_repair_only_fixes_syntax_without_adding_provider(self):
        broken = SAMPLE_JSONC + '\n// extra'
        # remove a virgula do ultimo membro e duplica outra -> JSONC ainda tolerado,
        # mas com virgula duplicada que precisa de correcao
        broken = broken.replace('"model": "ollama-local/dolphin3:8b",', '"model": "ollama-local/dolphin3:8b",,')
        self._write(broken)
        res = self._sync(repair_only=True)
        self.assertTrue(res["ok"])
        self.assertTrue(res["changed"])
        self.assertTrue(res["fixes"])
        text = self._read()
        self.assertNotIn(",,", text)
        data = oi.parse_jsonc(text)
        self.assertEqual(set(data["provider"]), {"nvidia", "ollama-local"})
        self.assertFalse(oi.is_integrated())

    def test_sync_fixes_broken_syntax_and_integrates_in_one_pass(self):
        broken = SAMPLE_JSONC.replace('"model": "ollama-local/dolphin3:8b",', '"model": "ollama-local/dolphin3:8b",,')
        self._write(broken)
        res = self._sync()
        self.assertTrue(res["ok"])
        self.assertTrue(res["changed"])
        self.assertTrue(res["fixes"])
        data = oi.parse_jsonc(self._read())
        self.assertIn("antigravity-canalqb", data["provider"])
        self.assertIn("nvidia", data["provider"])

    def test_unsafe_syntax_error_is_reported_and_file_untouched(self):
        broken = '{\n  "provider": {\n    "nvidia": { "name": "x" \n}\n'
        self._write(broken)
        res = self._sync()
        self.assertFalse(res["ok"])
        self.assertIn("error", res)
        self.assertEqual(self._read(), broken)
        self.assertFalse(oi.state()["valid"])

    def test_not_detected_is_skipped(self):
        res = self._sync()
        self.assertTrue(res["skipped"])
        self.assertEqual(res["reason"], "opencode_not_detected")

    def test_config_without_provider_key_gets_provider_inserted(self):
        original = '{\n  // so comentario\n  "model": "x/y"\n}\n'
        self._write(original)
        res = self._sync()
        self.assertTrue(res["ok"])
        self.assertTrue(res["changed"])
        data = oi.parse_jsonc(self._read())
        self.assertEqual(data["model"], "x/y")
        self.assertIn("antigravity-canalqb", data["provider"])
        self.assertIn("// so comentario", self._read())

    def test_parse_does_not_duplicate_models_when_selected_empty(self):
        # sem modelos liberados: nao cria provedor vazio, apenas nao altera
        original = '{\n  "provider": {\n    "nvidia": { "name": "NVIDIA" }\n  }\n}\n'
        self._write(original)
        res = self._sync(models=[])
        self.assertTrue(res["ok"])
        self.assertFalse(res["changed"])
        self.assertEqual(self._read(), original)

    def test_selected_gateway_models_uses_effective_in_antigravity(self):
        gateway = _fake_gateway_models()
        state = {"models": [
            {"id": "m1", "effective_in_antigravity": True, "chat_compatible": True},
            {"id": "m2", "effective_in_antigravity": False, "chat_compatible": True},
            {"id": "m3", "effective_in_antigravity": True, "chat_compatible": False},
        ]}
        with mock.patch.object(providers, "list_gateway_models", return_value=gateway), \
             mock.patch.object(providers, "list_antigravity_models_state", return_value=state):
            selected = oi.selected_gateway_models()
        self.assertEqual([m["external_model_id"] for m in selected], ["claude-opus-5-6"])

    def test_selected_gateway_models_excludes_non_chat_and_batch(self):
        exts = [
            "openai/gpt-5.4", "openai/gpt-5.4:batch", "openai/gpt-5.4-batch",
            "google/gemini-3-pro-image-preview", "alibaba/qwen-image-3",
            "alibaba/wan2.2-t2v-plus", "flux/dev", "minimax/music-2.0",
            "x-ai/grok-voice-think-fast-2.0", "deepgram/nova-2-voicemail",
            "text-embedding-3-large", "thinkingmachines/inkling",
        ]
        gateway = [
            {"id": "m%d" % i, "provider_id": "p", "external_model_id": ext,
             "display_name": ext, "capabilities": ["text"],
             "pricing_metadata": "{}", "context_window": 0, "output_limit": 0,
             "updated_at": "", "provider_name": "Gateway"}
            for i, ext in enumerate(exts)
        ]
        state = {"models": [
            {"id": m["id"], "effective_in_antigravity": True, "chat_compatible": True}
            for m in gateway
        ]}
        with mock.patch.object(providers, "list_gateway_models", return_value=gateway), \
             mock.patch.object(providers, "list_antigravity_models_state", return_value=state):
            selected = oi.selected_gateway_models()
        self.assertEqual([m["external_model_id"] for m in selected],
                         ["openai/gpt-5.4", "thinkingmachines/inkling"])

    def test_editors_state_exposes_opencode(self):
        from antigravity_plugin import editors
        self._write(SAMPLE_JSONC)
        def fake_detect(app, extensions):
            return ("/fake/opencode", "CLI") if app.get("id") == "opencode" else ("", "")
        with mock.patch.object(editors, "detect_editors", return_value=[]), \
             mock.patch.object(editors, "_workbuddy_detected", return_value=False), \
             mock.patch.object(editors, "_detect_ai_app", side_effect=fake_detect):
            st = editors.editors_state()
            self.assertIn("opencode", st)
            self.assertTrue(st["opencode"]["detected"])
            self.assertFalse(st["opencode"]["integrated"])
            self._sync()
            st2 = editors.editors_state()
            self.assertIn("opencode", st2)
            self.assertTrue(st2["opencode"]["integrated"])
            apps = {a["id"]: a for a in st2["ai_apps"]}
            self.assertTrue(apps["opencode"]["integrated"])

    def test_sync_failure_on_readonly_file_reports_error(self):
        self._write(SAMPLE_JSONC)
        with mock.patch.object(oi.os, "replace", side_effect=OSError("negado")):
            res = self._sync()
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "falha ao gravar o arquivo (OSError)")
        self.assertEqual(self._read(), SAMPLE_JSONC)


class OpenCodeServerRouteTests(_Base):
    def test_api_routes(self):
        import socket
        import threading
        import urllib.request
        from antigravity_plugin import server

        self._write(SAMPLE_JSONC)
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        with mock.patch.object(oi, "selected_gateway_models", return_value=_fake_gateway_models()):
            httpd = server.make_server("127.0.0.1", port)
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            base = "http://127.0.0.1:%d" % port

            def call(method, path, body=None):
                data = json.dumps(body).encode() if body is not None else None
                req = urllib.request.Request(base + path, data=data, method=method,
                                             headers={"Content-Type": "application/json"} if data else {})
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read())

            try:
                self.assertTrue(oi.is_integrated(), "make_server deve sincronizar o OpenCode ao iniciar")
                st, data = call("GET", "/api/opencode")
                self.assertEqual(st, 200)
                self.assertTrue(data["detected"])
                self.assertTrue(data["integrated"])
                self.assertEqual(data["models_in_block"], 3)

                st, res = call("POST", "/api/opencode/sync", {"repair_only": True})
                self.assertEqual(st, 200)
                self.assertTrue(res["ok"])
                self.assertFalse(res["changed"])
                self.assertTrue(res["state"]["integrated"])

                from antigravity_plugin import editors
                with mock.patch.object(editors, "detect_editors", return_value=[]), \
                     mock.patch.object(editors, "_workbuddy_detected", return_value=False), \
                     mock.patch.object(editors, "_detect_ai_app", return_value=("", "")):
                    st, ed = call("GET", "/api/editors")
                self.assertEqual(st, 200)
                self.assertIn("opencode", ed)
                self.assertTrue(ed["opencode"]["integrated"])
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_gateway_sanitizes_nul_chars_from_opencode_prompts(self):
        """Regressao: OpenCode enviava NUL (U+0000) em prompts/tool outputs para qualquer modelo."""
        import io
        import socket
        import threading
        import urllib.request
        from antigravity_plugin import routing, server

        # 1) Teste unitario de sanitize_nul_chars e sanitize_json_payload_bytes
        clean_obj, n = routing.sanitize_nul_chars({
            "messages": [
                {"role": "system", "content": "ok\x00system"},
                {"role": "tool", "content": [{"type": "text", "text": "a\x00\x00b"}]},
            ],
            "k\x00ey": "val\x00",
        })
        self.assertEqual(n, 5)
        self.assertEqual(clean_obj["messages"][0]["content"], "oksystem")
        self.assertEqual(clean_obj["messages"][1]["content"][0]["text"], "ab")
        self.assertEqual(clean_obj["key"], "val")

        # Fast-path limpo nao altera bytes
        clean_raw = b'{"model":"x","messages":[{"role":"user","content":"ola"}]}'
        out_clean, n0 = routing.sanitize_json_payload_bytes(clean_raw)
        self.assertEqual(n0, 0)
        self.assertEqual(out_clean, clean_raw)

        # JSON com \u0000 escapado E byte 0x00 cru
        dirty_raw = b'{"model":"deepseek/deepseek-v4.1-flash-1214-free","messages":[{"role":"user","content":"oi\\u0000mundo\x00!"}]}'
        sanitized_bytes, n1 = routing.sanitize_json_payload_bytes(dirty_raw)
        self.assertGreaterEqual(n1, 2)
        self.assertNotIn(b"\x00", sanitized_bytes)
        self.assertNotIn(b"\\u0000", sanitized_bytes)
        self.assertEqual(json.loads(sanitized_bytes)["messages"][0]["content"], "oimundo!")

        # 2) Teste ponta a ponta via HTTP /v1/chat/completions (exatamente como o OpenCode chama)
        providers.add_credential("tokenrouter", "TR OK", "sk-tr-nul-test", priority=1)
        providers.create_custom_model("tokenrouter", {
            "external_model_id": "deepseek/deepseek-v4.1-flash-1214-free",
            "display_name": "DeepSeek v4.1 Flash",
            "capabilities": ["text", "reasoning"],
        })

        captured_bodies: list[bytes] = []

        class _FakeUpstreamResp:
            def __init__(self):
                self.status = 200
                self.headers = {"Content-Type": "application/json"}
                self._buf = io.BytesIO(b'{"id":"chatcmpl-1","choices":[{"message":{"role":"assistant","content":"ok"}}]}')

            def read(self, n: int = -1) -> bytes:
                return self._buf.read(n)

            def read1(self, n: int = 8192) -> bytes:
                return self._buf.read(n)

            def close(self) -> None:
                pass

        def fake_open(method, url, headers=None, body=None, timeout=None):
            captured_bodies.append(body or b"")
            return _FakeUpstreamResp()

        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        httpd = server.make_server("127.0.0.1", port)
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            payload = {
                "model": "deepseek/deepseek-v4.1-flash-1214-free--thinking-disabled",
                "messages": [
                    {"role": "system", "content": "Prompt com NUL\x00no meio"},
                    {"role": "user", "content": "Arquivo UTF-16\x00\x00lido"},
                ],
                "tools": [{"type": "function", "function": {"name": "read", "description": "desc\x00x"}}],
            }
            raw_req = json.dumps(payload).encode("utf-8") + b""
            # Tambem injeta um byte cru 0x00 dentro do texto JSON
            raw_req = raw_req.replace(b"lido", b"li\x00do")
            req = urllib.request.Request(
                "http://127.0.0.1:%d/v1/chat/completions" % port,
                data=raw_req,
                headers={"Content-Type": "application/json", "User-Agent": "opencode/1.19"},
                method="POST",
            )
            with mock.patch.object(routing.http_pool, "open_pooled_request", side_effect=fake_open):
                with urllib.request.urlopen(req, timeout=5) as r:
                    self.assertEqual(r.status, 200)
                    resp_data = json.loads(r.read().decode("utf-8"))
            self.assertEqual(resp_data["choices"][0]["message"]["content"], "ok")
            self.assertEqual(len(captured_bodies), 1)
            sent = captured_bodies[0]
            self.assertNotIn(b"\x00", sent)
            self.assertNotIn(b"\\u0000", sent)
            sent_obj = json.loads(sent.decode("utf-8"))
            self.assertEqual(sent_obj["messages"][0]["content"], "Prompt com NULno meio")
            self.assertEqual(sent_obj["messages"][1]["content"], "Arquivo UTF-16lido")
            self.assertEqual(sent_obj["tools"][0]["function"]["description"], "descx")
            self.assertEqual(sent_obj.get("thinking"), {"type": "disabled"})
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
