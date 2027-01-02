"""Testes para suporte Linux (systemd --user, instalar.sh), OpenCode v2, Hubs de Skills e aviso SMTP."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from antigravity_plugin import db, opencode_integration, server, startup, user_reports


class LinuxSystemdAndOpenCodeV2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "ANTIGRAVITY_PLUGIN_DATA_DIR": str(self.root / "data"),
                "XDG_CONFIG_HOME": str(self.root / "xdg_config"),
            },
        )
        self.env_patch.start()
        db.init_db()

    def tearDown(self):
        self.env_patch.stop()
        self.tmp.cleanup()

    def test_linux_systemd_startup_enable_and_disable(self):
        with mock.patch.object(startup, "_is_linux", return_value=True), \
             mock.patch.object(startup, "_try_systemctl", return_value="ok") as mock_ctl:
            self.assertFalse(startup.is_startup_enabled())
            res_on = startup.set_startup(True, origin="test")
            self.assertTrue(res_on["ok"])
            self.assertTrue(res_on["enabled"])
            self.assertEqual(res_on["platform"], "linux-systemd")
            unit = startup.systemd_unit_path()
            self.assertTrue(unit.is_file())
            txt = unit.read_text(encoding="utf-8")
            self.assertIn("ExecStart=", txt)
            self.assertIn("-m antigravity_plugin serve --port", txt)
            self.assertIn("ANTIGRAVITY_PLUGIN_DATA_DIR=", txt)
            self.assertTrue(startup.is_startup_enabled())
            self.assertGreaterEqual(mock_ctl.call_count, 2)

            res_off = startup.set_startup(False, origin="test")
            self.assertTrue(res_off["ok"])
            self.assertFalse(res_off["enabled"])
            self.assertFalse(unit.exists())
            self.assertFalse(startup.is_startup_enabled())

    def test_opencode_v2_providers_with_discovery_preserves_comments_and_other_providers(self):
        cfg = self.root / "opencode_v2.jsonc"
        cfg.write_text(
            '{\n'
            '  // Configuracao OpenCode v2\n'
            '  "$schema": "https://opencode.ai/config.json",\n'
            '  "providers": {\n'
            '    "ollama-local": {\n'
            '      "package": "@opencode/ai/providers/openai-compatible",\n'
            '      "options": { "baseURL": "http://127.0.0.1:11434/v1" }\n'
            '    }\n'
            '  }\n'
            '}\n',
            encoding="utf-8",
        )
        fake_models = [{
            "id": "m1",
            "external_model_id": "deepseek/deepseek-v4.1-flash-free",
            "display_name": "DeepSeek V4.1 Flash",
            "capabilities": ["text", "reasoning"],
            "context_window": 131072,
            "output_limit": 16384,
        }]
        with mock.patch.dict(os.environ, {"ANTIGRAVITY_OPENCODE_CONFIG": str(cfg)}), \
             mock.patch.object(opencode_integration, "selected_gateway_models", return_value=fake_models), \
             mock.patch.object(opencode_integration, "gateway_base_url", return_value="http://127.0.0.1:50998/v1"):
            res = opencode_integration.sync_from_antigravity(origin="test")
            self.assertTrue(res["ok"])
            self.assertTrue(res["changed"])
            raw = cfg.read_text(encoding="utf-8")
            self.assertIn("// Configuracao OpenCode v2", raw)
            parsed = opencode_integration.parse_jsonc(raw)
            self.assertIn("providers", parsed)
            self.assertNotIn("provider", parsed)
            self.assertIn("ollama-local", parsed["providers"])
            ag = parsed["providers"][opencode_integration.PROVIDER_ID]
            self.assertEqual(ag["package"], opencode_integration.V2_PACKAGE)
            self.assertEqual(ag["discovery"], {"format": "openai"})
            self.assertEqual(ag["options"]["baseURL"], "http://127.0.0.1:50998/v1")
            self.assertIn("deepseek/deepseek-v4.1-flash-free", ag["models"])

            st = opencode_integration.state()
            self.assertTrue(st["integrated"])
            self.assertEqual(st["schema_version"], "v2")
            self.assertTrue(st["discovery"])

    def test_api_skills_returns_all_21_official_hubs(self):
        srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/skills?page=1&page_size=5", timeout=10) as r:
                data = json.loads(r.read().decode("utf-8"))
            hubs = data.get("hubs") or []
            self.assertEqual(len(hubs), 21)
            urls = {h["url"] for h in hubs}
            for expected in (
                "https://skills.sh/",
                "https://smithery.ai/",
                "https://claude.com/skills",
                "https://claude-plugins.dev/",
                "https://mcpmarket.com/",
                "https://www.aitmpl.com/",
            ):
                self.assertIn(expected, urls)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_smtp_status_warns_safely_on_malformed_gmail_app_password(self):
        with mock.patch.object(
            user_reports,
            "_load_smtp_config_detailed",
            return_value=("user@gmail.com", "abcd efgh ijkl mnopEXTRA", "arquivo local"),
        ):
            st = user_reports.smtp_status()
            self.assertTrue(st["configured"])
            self.assertIn("16 caracteres", st["warning"])
            self.assertNotIn("mnopEXTRA", st["warning"])

        with mock.patch.object(
            user_reports,
            "_load_smtp_config_detailed",
            return_value=("user@gmail.com", "abcd efgh ijkl mnop", "arquivo local"),
        ):
            st_ok = user_reports.smtp_status()
            self.assertTrue(st_ok["configured"])
            self.assertEqual(st_ok["warning"], "")

    def test_linux_installer_script_exists_and_uses_lf(self):
        sh = Path(__file__).resolve().parents[1] / "install" / "instalar.sh"
        self.assertTrue(sh.is_file())
        raw = sh.read_bytes()
        self.assertNotIn(b"\r\n", raw)
        text = raw.decode("utf-8")
        self.assertTrue(text.startswith("#!/usr/bin/env bash"))
        self.assertIn("systemd/user/antigravity-plugin.service", text)
        self.assertIn("sync-agents", text)

    def test_make_server_falls_back_when_preferred_port_is_occupied_by_other_app(self):
        import socket
        from antigravity_plugin import proxy_manager

        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        busy_port = int(blocker.getsockname()[1])
        free_probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        free_probe.bind(("127.0.0.1", 0))
        fallback_port = int(free_probe.getsockname()[1])
        free_probe.close()

        try:
            db.set_setting("web_port", str(busy_port), "test")
            with mock.patch.object(proxy_manager, "WEB_PORT_CANDIDATES", (busy_port, fallback_port)), \
                 mock.patch.object(proxy_manager, "prewarm_service_status", return_value=None), \
                 mock.patch.object(proxy_manager, "write_addon_models", return_value=None):
                self.assertFalse(server.is_serving(busy_port))
                httpd = server.make_server("127.0.0.1", busy_port)
                try:
                    bound = int(httpd.server_address[1])
                    self.assertEqual(bound, fallback_port)
                    self.assertEqual(proxy_manager.get_web_port(), fallback_port)
                finally:
                    httpd.server_close()
        finally:
            blocker.close()


if __name__ == "__main__":
    unittest.main()
