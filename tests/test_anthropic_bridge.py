"""Testes da ponte Anthropic Messages <-> OpenAI no gateway local."""
import json
import unittest
from unittest import mock

from antigravity_plugin import anthropic_bridge as bridge


class AnthropicBridgeTests(unittest.TestCase):
    def test_to_openai_maps_system_text_and_tools(self):
        body = {
            "model": "claude-sonnet-4-5",
            "max_tokens": 64,
            "system": "Responda em portugues",
            "messages": [{"role": "user", "content": "Ola"}],
            "tools": [{"name": "ler", "description": "Le arquivo", "input_schema": {"type": "object"}}],
        }
        out = bridge.to_openai(body, "nvidia/modelo-exato")
        self.assertEqual(out["model"], "nvidia/modelo-exato")
        self.assertEqual(out["messages"][0], {"role": "system", "content": "Responda em portugues"})
        self.assertEqual(out["messages"][1], {"role": "user", "content": "Ola"})
        self.assertEqual(out["max_tokens"], 64)
        self.assertEqual(out["tools"][0]["type"], "function")
        self.assertEqual(out["tools"][0]["function"]["name"], "ler")

    def test_to_openai_maps_tool_use_and_tool_result(self):
        body = {
            "model": "claude-sonnet-4-5",
            "messages": [
                {"role": "user", "content": "Le o arquivo"},
                {"role": "assistant", "content": [
                    {"type": "tool_use", "id": "toolu_1", "name": "ler", "input": {"path": "a.txt"}}
                ]},
                {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": "toolu_1", "content": "conteudo"}
                ]},
            ],
        }
        out = bridge.to_openai(body)
        self.assertEqual(out["messages"][1]["tool_calls"][0]["id"], "toolu_1")
        self.assertEqual(out["messages"][2], {"role": "tool", "tool_call_id": "toolu_1", "content": "conteudo"})

    def test_from_openai_maps_text_reasoning_and_usage(self):
        resp = {
            "id": "chatcmpl-1",
            "model": "private/nvidia/nemotron",
            "choices": [{"finish_reason": "stop", "message": {
                "role": "assistant", "content": "OK", "reasoning_content": "pensando"
            }}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 3},
        }
        out = bridge.from_openai(resp)
        self.assertEqual(out["type"], "message")
        self.assertEqual(out["stop_reason"], "end_turn")
        self.assertEqual(out["content"][0]["type"], "thinking")
        self.assertEqual(out["content"][1], {"type": "text", "text": "OK"})
        self.assertEqual(out["usage"], {"input_tokens": 11, "output_tokens": 3})

    def test_stream_converter_emits_anthropic_events(self):
        chunks = [
            json.dumps({"model": "nvidia/modelo", "choices": [{"delta": {"content": "Ol"}}]}),
            json.dumps({"choices": [{"delta": {"content": "a"}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 5, "completion_tokens": 2}}),
            "[DONE]",
        ]
        events = []
        converter = bridge.AnthropicStreamConverter()
        for line in chunks:
            events.extend(converter.feed("data: " + line))
        events.extend(converter.finish())
        types = [json.loads(e.split(b"data: ", 1)[1])["type"] for e in events]
        self.assertEqual(types, [
            "message_start", "content_block_start", "content_block_delta",
            "content_block_delta", "content_block_stop", "message_delta", "message_stop",
        ])
        texts = [json.loads(e.split(b"data: ", 1)[1])["delta"]["text"]
                 for e in events if b"content_block_delta" in e]
        self.assertEqual("".join(texts), "Ola")

    def test_iter_anthropic_sse_handles_chunk_boundaries(self):
        raw = [
            b'data: {"choices":[{"delta":{"content":"O"}}]}\n\ndata: {',
            b'"choices":[{"delta":{"content":"K"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n',
        ]
        events = list(bridge.iter_anthropic_sse(iter(raw), "m"))
        self.assertTrue(any(b"message_start" in e for e in events))
        self.assertTrue(any(b"message_stop" in e for e in events))
        self.assertTrue(any(b'"text": "K"' in e for e in events))

    def test_count_tokens(self):
        out = bridge.count_tokens({"system": "abc", "messages": [{"role": "user", "content": "abcd"}]})
        self.assertGreaterEqual(out["input_tokens"], 1)

    def test_claude_names_resolve_to_gateway_managed_model(self):
        from antigravity_plugin import providers
        conn = mock.Mock()
        conn.execute.return_value.fetchone.return_value = {
            "id": "mdl_1", "provider_id": "nvidia", "external_model_id": "nvidia/padrao",
            "display_name": "Padrao", "capabilities": "[]", "pricing_metadata": "{}",
            "provider_name": "NVIDIA", "provider_auth_type": "bearer",
        }
        with mock.patch.object(providers.db, "get_setting", return_value="nvidia/padrao"), \
             mock.patch.object(providers.db, "connect", return_value=conn):
            resolved = providers.resolve_gateway_model("claude-opus-5-5")
        self.assertEqual(resolved["external_model_id"], "nvidia/padrao")
        self.assertEqual(conn.execute.call_args[0][1], ("nvidia/padrao", "nvidia/padrao"))

    def test_claude_slash_alias_resolves_to_real_model(self):
        from antigravity_plugin import providers
        conn = mock.Mock()
        conn.execute.return_value.fetchone.return_value = {
            "id": "mdl_2", "provider_id": "mistralai", "external_model_id": "mistralai/mistral-large-2512",
            "display_name": "Mistral Large", "capabilities": "[]", "pricing_metadata": "{}",
            "provider_name": "Mistral AI", "provider_auth_type": "bearer",
        }
        with mock.patch.object(providers.db, "connect", return_value=conn):
            resolved = providers.resolve_gateway_model("claude/mistralai/mistral-large-2512")
        self.assertEqual(resolved["external_model_id"], "mistralai/mistral-large-2512")
        self.assertEqual(conn.execute.call_args[0][1], ("mistralai/mistral-large-2512", "mistralai/mistral-large-2512"))

    def test_anthropic_route_map_resolves_to_configured_real_model(self):
        from antigravity_plugin import providers
        conn = mock.Mock()
        conn.execute.return_value.fetchone.return_value = {
            "id": "mdl_3", "provider_id": "nvidia", "external_model_id": "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "display_name": "Nemotron", "capabilities": "[]", "pricing_metadata": "{}",
            "provider_name": "NVIDIA NIM", "provider_auth_type": "bearer",
        }
        with mock.patch.object(providers.db, "get_setting", return_value='{"claude-opus-5-6": "nvidia/nemotron-3.5-super-vl-120b-a12b"}'), \
             mock.patch.object(providers.db, "connect", return_value=conn):
            resolved = providers.resolve_gateway_model("claude-opus-5-6")
        self.assertEqual(resolved["external_model_id"], "nvidia/nemotron-3.5-super-vl-120b-a12b")
        self.assertEqual(conn.execute.call_args[0][1], ("nvidia/nemotron-3.5-super-vl-120b-a12b", "nvidia/nemotron-3.5-super-vl-120b-a12b"))

    def test_anthropic_catalog_uses_claude_prefix_and_real_provider_label(self):
        from antigravity_plugin import providers
        with mock.patch.object(providers, "list_gateway_models", return_value=[
            {"external_model_id": "nvidia/nemotron-3.5-super-vl-120b-a12b",
             "provider_name": "NVIDIA", "display_name": "Nemotron 3.5 Super VL"},
            {"external_model_id": "", "provider_name": "X", "display_name": "Sem ID"},
        ]):
            catalog = providers.list_anthropic_gateway_models()
        self.assertEqual(len(catalog), 1)
        self.assertEqual(catalog[0]["id"], "claude/nvidia/nemotron-3.5-super-vl-120b-a12b")
        self.assertIn("NVIDIA", catalog[0]["display_name"])
        self.assertIn("NVIDIA", catalog[0]["description"])


if __name__ == "__main__":
    unittest.main()
