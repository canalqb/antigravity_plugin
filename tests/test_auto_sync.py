"""Testes da verificacao periodica automatica de fornecedores e modelos."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from antigravity_plugin import auto_sync, db


class AutoSyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="apc-autosync-"))
        os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = str(self.tmp)
        os.environ["ANTIGRAVITY_OPENCODE_CONFIG"] = str(self.tmp / "opencode.jsonc")
        db.init_db()

    def tearDown(self):
        os.environ.pop("ANTIGRAVITY_PLUGIN_DATA_DIR", None)
        os.environ.pop("ANTIGRAVITY_OPENCODE_CONFIG", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_defaults_and_configuration_bounds(self):
        self.assertTrue(auto_sync.enabled())
        self.assertEqual(auto_sync.interval_minutes(), 360)
        auto_sync.set_enabled(False)
        auto_sync.set_interval(5)
        self.assertFalse(auto_sync.enabled())
        self.assertEqual(auto_sync.interval_minutes(), 15)
        auto_sync.set_interval(720)
        self.assertEqual(auto_sync.interval_minutes(), 720)
        st = auto_sync.status()
        self.assertFalse(st["enabled"])
        self.assertEqual(st["interval_minutes"], 720)
        self.assertEqual(st["last_run"], "")

    def test_run_once_syncs_providers_addon_and_opencode_and_records_time(self):
        with mock.patch.object(auto_sync.providers, "sync_all", return_value={"results": [], "summary": "ok"}) as s, \
             mock.patch.object(auto_sync.proxy_manager, "write_addon_models", return_value={"ok": True}) as w, \
             mock.patch.object(auto_sync.opencode_integration, "sync_from_antigravity", return_value={"ok": True}) as o:
            res = auto_sync.run_once()
        self.assertTrue(res["ok"])
        s.assert_called_once_with(origin="agendada")
        w.assert_called_once()
        o.assert_called_once()
        self.assertTrue(auto_sync.status()["last_run"])
        self.assertIn("ok", auto_sync.status()["last_summary"])

    def test_run_once_tolerates_opencode_failure_without_losing_provider_sync(self):
        with mock.patch.object(auto_sync.providers, "sync_all", return_value={"results": [], "summary": "ok"}), \
             mock.patch.object(auto_sync.proxy_manager, "write_addon_models"), \
             mock.patch.object(auto_sync.opencode_integration, "sync_from_antigravity", side_effect=RuntimeError("x")):
            res = auto_sync.run_once()
        self.assertTrue(res["ok"])
        self.assertFalse(res["opencode_synced"])

    def test_loop_respects_stop_event_and_disabled_setting(self):
        stop = threading.Event()
        auto_sync.set_enabled(False)
        with mock.patch.object(auto_sync, "run_once") as run:
            threading.Timer(0.05, stop.set).start()
            auto_sync.loop(stop, poll_seconds=0.01, initial_delay=0.0)
        run.assert_not_called()
        stop.clear()
        auto_sync.set_enabled(True)
        with mock.patch.object(auto_sync, "run_once", return_value={"ok": True}) as run:
            threading.Timer(0.05, stop.set).start()
            auto_sync.loop(stop, poll_seconds=0.01, initial_delay=0.0)
        run.assert_called_once()


    def test_http_api_status_and_post_actions(self):
        import json
        import socket
        import threading
        import urllib.request
        from antigravity_plugin import server

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        httpd = server.make_server("127.0.0.1", port)
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()
        base = "http://127.0.0.1:%d" % port

        def call(method, path, body=None):
            data = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(base + path, data=data, method=method,
                                         headers={"Content-Type": "application/json"} if data else {})
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())

        try:
            st, status = call("GET", "/api/status")
            self.assertEqual(st, 200)
            self.assertIn("auto_sync", status)
            st, res = call("POST", "/api/auto-sync", {"action": "interval", "minutes": 45})
            self.assertEqual(st, 200)
            self.assertEqual(res["status"]["interval_minutes"], 45)
            st, res = call("POST", "/api/auto-sync", {"action": "disable"})
            self.assertFalse(res["status"]["enabled"])
            with mock.patch.object(auto_sync.providers, "sync_all", return_value={"results": [], "summary": "ok"}), \
                 mock.patch.object(auto_sync.proxy_manager, "write_addon_models"), \
                 mock.patch.object(auto_sync.opencode_integration, "sync_from_antigravity", return_value={"ok": True}):
                st, res = call("POST", "/api/auto-sync", {"action": "run_now"})
            self.assertEqual(st, 200)
            self.assertTrue(res["ok"])
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
