"""Testes da integracao portatil do Claude ao gateway local."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from antigravity_plugin import claude_integration as ci


class ClaudeIntegrationTests(unittest.TestCase):
    def test_anthropic_names_from_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cat = root / "model-catalog" / "catalog.json"
            cat.parent.mkdir(parents=True)
            ids = ["claude-sonnet-5-6", "claude-opus-5-6", "claude-haiku-5-5"]
            cat.write_text(json.dumps({"surfaces": {
                "chat": {"model_selector_config": [{"models": [{"id": i} for i in ids]}]},
                "cowork": {"model_selector_config": [{"models": [{"id": i} for i in ids]}]},
            }}), encoding="utf-8")
            self.assertEqual(ci.anthropic_names(root), ids)

    def test_build_catalog_is_unique_diverse_and_sorted(self):
        fake = []
        for i in range(24):
            fake.append({"external_model_id": "prov%d/model-%02d" % (i // 3, i),
                         "provider_name": "Prov %d" % (i // 3),
                         "display_name": "Model %02d" % i})
        fake.append({"external_model_id": "prov0/model-01--thinking-disabled",
                     "provider_name": "Prov 0", "display_name": "Disabled"})
        with mock.patch.object(ci.providers, "list_gateway_models", return_value=fake), \
             mock.patch.object(ci.proxy_manager, "get_web_port", return_value=50998), \
             mock.patch.object(ci, "anthropic_names", return_value=ci.DEFAULT_ANTHROPIC_NAMES):
            route_map, entries, validated = ci.build_catalog(validate=False)
        self.assertEqual(len(route_map), 15)
        self.assertEqual(len(set(route_map.values())), 15)
        self.assertFalse(validated)
        labels = [e["labelOverride"] for e in entries]
        self.assertEqual(labels, sorted(labels, key=str.casefold))
        self.assertTrue(all("thinking-disabled" not in v for v in route_map.values()))

    def test_detect_desktop_profile_ignores_non_3p(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Claude-3p"
            lib = root / "configLibrary"
            lib.mkdir(parents=True)
            (lib / "plain.json").write_text(json.dumps({"theme": "auto"}), encoding="utf-8")
            with mock.patch.object(ci, "_desktop_root", return_value=root):
                self.assertIsNone(ci.detect_desktop_profile())
            cfg = {"inferenceGatewayBaseUrl": "http://127.0.0.1:3456", "inferenceProvider": "gateway",
                   "inferenceModels": [{"name": "anthropic/claude-ccr-abc"}]}
            (lib / "3p.json").write_text(json.dumps(cfg), encoding="utf-8")
            (lib / "_meta.json").write_text(json.dumps({"appliedId": "3p"}), encoding="utf-8")
            with mock.patch.object(ci, "_desktop_root", return_value=root):
                path, _, found = ci.detect_desktop_profile()
            self.assertEqual(path.name, "3p.json")
            self.assertEqual(found["inferenceGatewayBaseUrl"], "http://127.0.0.1:3456")

    def test_integrate_writes_map_and_backups_without_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = tmp
            try:
                cli = Path(tmp) / "settings.json"
                cli.write_text(json.dumps({"env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1:3456"},
                                           "apiKeyHelper": "ccr.cmd"}), encoding="utf-8")
                desktop = Path(tmp) / "config.json"
                desktop.write_text(json.dumps({"inferenceGatewayBaseUrl": "http://127.0.0.1:3456",
                                               "inferenceProvider": "gateway",
                                               "inferenceModels": [{"name": "anthropic/claude-ccr-abc"}]}), encoding="utf-8")
                meta = Path(tmp) / "_meta.json"
                meta.write_text(json.dumps({"entries": [{"id": "config", "name": "Claude Code Router"}]}), encoding="utf-8")
                with mock.patch.object(ci, "detect_cli_settings", return_value=cli), \
                     mock.patch.object(ci, "detect_desktop_profile", return_value=(desktop, meta, json.loads(desktop.read_text(encoding="utf-8")))), \
                     mock.patch.object(ci, "build_catalog", return_value=(
                         {"claude-opus-5-6": "prov/model"},
                         [{"name": "claude-opus-5-6", "labelOverride": "Prov - model"}],
                         False)), \
                     mock.patch.object(ci.proxy_manager, "get_web_port", return_value=50998):
                    res = ci.integrate(validate=False, restart_app=False)
                self.assertTrue(res["ok"])
                self.assertEqual(json.loads(cli.read_text(encoding="utf-8"))["env"]["ANTHROPIC_BASE_URL"],
                                 "http://127.0.0.1:50998")
                self.assertNotIn("apiKeyHelper", json.loads(cli.read_text(encoding="utf-8")))
                d = json.loads(desktop.read_text(encoding="utf-8"))
                self.assertEqual(d["inferenceGatewayBaseUrl"], "http://127.0.0.1:50998")
                self.assertEqual(d["inferenceModels"], [{"name": "claude-opus-5-6", "labelOverride": "Prov - model"}])
                self.assertFalse(d["modelDiscoveryEnabled"])
                self.assertIn("antigravity-local", d["inferenceGatewayApiKey"])
                self.assertTrue(any(".bak-claude-" in p.name for p in Path(tmp).iterdir()))
            finally:
                os.environ.pop("ANTIGRAVITY_PLUGIN_DATA_DIR", None)

    def test_sync_gateway_url_repairs_interactive_and_stale_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli = Path(tmp) / "settings.json"
            cli.write_text(json.dumps({"env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1:50998"}}), encoding="utf-8")
            desktop = Path(tmp) / "profile.json"
            desktop.write_text(json.dumps({
                "inferenceGatewayBaseUrl": "http://127.0.0.1:50998",
                "inferenceProvider": "gateway",
                "inferenceCredentialKind": "interactive",
                "inferenceModels": [{"name": "claude-opus-5-6", "labelOverride": "Test"}],
            }), encoding="utf-8")
            meta = Path(tmp) / "_meta.json"
            meta.write_text(json.dumps({"appliedId": "profile"}), encoding="utf-8")
            with mock.patch.object(ci, "detect_cli_settings", return_value=cli), \
                 mock.patch.object(ci, "detect_desktop_profile", return_value=(desktop, meta, json.loads(desktop.read_text(encoding="utf-8")))), \
                 mock.patch.object(ci.proxy_manager, "get_web_port", return_value=50997):
                res = ci.sync_gateway_url()
            self.assertTrue(res["ok"])
            self.assertTrue(res["cli_updated"])
            self.assertTrue(res["desktop_updated"])
            self.assertEqual(json.loads(cli.read_text(encoding="utf-8"))["env"]["ANTHROPIC_BASE_URL"], "http://127.0.0.1:50997")
            d = json.loads(desktop.read_text(encoding="utf-8"))
            self.assertEqual(d["inferenceGatewayBaseUrl"], "http://127.0.0.1:50997")
            self.assertEqual(d["inferenceCredentialKind"], "static")
            self.assertEqual(d["inferenceGatewayAuthScheme"], "x-api-key")
            self.assertEqual(d["inferenceGatewayApiKey"], ci.PLACEHOLDER_KEY)

    def test_local_oauth_device_sso_endpoints_for_claude_3p(self):
        import threading
        import urllib.parse
        import urllib.request
        from antigravity_plugin import server

        srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/.well-known/oauth-authorization-server", timeout=5) as r:
                meta = json.loads(r.read().decode("utf-8"))
            self.assertEqual(meta["issuer"], f"http://127.0.0.1:{port}")
            self.assertTrue(meta["device_authorization_endpoint"].endswith("/oauth/device/code"))
            self.assertTrue(meta["token_endpoint"].endswith("/oauth/token"))

            req_dev = urllib.request.Request(
                meta["device_authorization_endpoint"],
                data=urllib.parse.urlencode({"client_id": "claude-desktop", "scope": "user:inference"}).encode("utf-8"),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            with urllib.request.urlopen(req_dev, timeout=5) as r:
                dev = json.loads(r.read().decode("utf-8"))
            self.assertTrue(dev["device_code"].startswith("agdev_"))
            self.assertIn("verification_uri", dev)

            req_tok = urllib.request.Request(
                meta["token_endpoint"],
                data=urllib.parse.urlencode({
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                    "device_code": dev["device_code"],
                }).encode("utf-8"),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            with urllib.request.urlopen(req_tok, timeout=5) as r:
                tok = json.loads(r.read().decode("utf-8"))
            self.assertEqual(tok["access_token"], "antigravity-local")
            self.assertEqual(tok["token_type"], "Bearer")
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
