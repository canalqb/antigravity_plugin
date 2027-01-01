"""Cofre de tokens por modulo e saneamento da sincronizacao com agentes."""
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

from antigravity_plugin import agent_tools, db, modules, security  # noqa: E402


class ModuleTokenVaultTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="apc-modtokens-"))
        self._old = os.environ.get("ANTIGRAVITY_PLUGIN_DATA_DIR")
        os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = str(self.tmp)
        db.init_db()

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ANTIGRAVITY_PLUGIN_DATA_DIR", None)
        else:
            os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = self._old
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_save_list_and_resolve_module_token_without_exposing_secret(self):
        saved = modules.save_module_token("freellmapi-router", "OPENROUTER_API_KEY", "sk-teste-secreto-123456")
        self.assertTrue(saved["ok"])
        self.assertNotIn("sk-teste-secreto-123456", json.dumps(saved))
        listed = modules.list_module_tokens()
        self.assertEqual(len(listed), 1)
        self.assertNotIn("sk-teste-secreto-123456", json.dumps(listed))
        env = modules.module_token_env("freellmapi-router")
        self.assertEqual(env["OPENROUTER_API_KEY"], "sk-teste-secreto-123456")
        self.assertEqual(modules.module_token_env("context7"), {})
        self.assertTrue(modules.delete_module_token(saved["id"])["ok"])
        self.assertEqual(modules.module_token_env("freellmapi-router"), {})

    def test_install_enabled_modules_uses_only_static_commands_and_syncs_agents(self):
        fake_home = self.tmp / "home"
        fake_appdata = self.tmp / "appdata"
        (fake_home / ".claude").mkdir(parents=True)
        (fake_appdata / "Claude").mkdir(parents=True)
        calls = []

        def fake_run(argv, **kw):
            calls.append((argv, kw.get("env") or {}))
            return type("P", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        with mock.patch.dict(os.environ, {"USERPROFILE": str(fake_home), "APPDATA": str(fake_appdata)}), \
             mock.patch.object(agent_tools.Path, "home", return_value=fake_home), \
             mock.patch.object(modules.shutil, "which", return_value="fake-tool"), \
             mock.patch.object(modules.subprocess, "run", side_effect=fake_run):
            res = modules.install_enabled_modules()
        self.assertTrue(res["ok"])
        self.assertGreater(res["installed_count"], 0)
        self.assertGreaterEqual(res["agents"]["connected_count"], 1)
        for argv, env in calls:
            self.assertIsInstance(argv, list)
            self.assertFalse(any("&&" in str(a) or "|" in str(a) for a in argv))
            if argv[0] in ("npm", "npx"):
                self.assertEqual(env.get("npm_config_prefix"), str(self.tmp / "npm_global"))
                self.assertIn(str(self.tmp / "npm_global"), env.get("PATH", ""))

    def test_cli_commands_are_wired(self):
        from antigravity_plugin import cli
        ns = type("N", (), {"json": True})()
        with mock.patch.object(modules, "install_enabled_modules", return_value={"ok": True, "installed_count": 0}), \
             mock.patch.object(agent_tools, "sync_mcp_to_agents", return_value={"ok": True, "connected": []}), \
             mock.patch.object(modules, "save_module_token", return_value={"ok": True}), \
             mock.patch("builtins.print"):
            self.assertEqual(cli.cmd_install_modules(ns), 0)
            self.assertEqual(cli.cmd_sync_agents(ns), 0)
            self.assertEqual(cli.cmd_set_module_token(type("N", (), {"module": "context7", "env": "CONTEXT7_API_KEY", "value": "x", "json": True})()), 0)

    def test_sync_agents_response_does_not_leak_absolute_paths(self):
        fake_home = self.tmp / "home"
        fake_appdata = self.tmp / "appdata"
        (fake_home / ".claude").mkdir(parents=True)
        (fake_appdata / "Claude").mkdir(parents=True)
        with mock.patch.dict(os.environ, {"USERPROFILE": str(fake_home), "APPDATA": str(fake_appdata)}), \
             mock.patch.object(agent_tools.Path, "home", return_value=fake_home):
            res = agent_tools.sync_mcp_to_agents()
        self.assertTrue(res["ok"])
        self.assertNotIn("path", json.dumps(res))
        self.assertNotIn("results", res)
        self.assertNotIn("skills_results", res)
        self.assertIn("connected", res)
        self.assertIn("skills_connected", res)


if __name__ == "__main__":
    unittest.main()
