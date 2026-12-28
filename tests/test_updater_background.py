"""Testes do atualizador em segundo plano (Abordagem 1 do design doc de 2026-12-27).

Sem rede: o ZIP e montado localmente e o alvo da copia e um diretorio temporario.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def _make_zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for rel, content in files.items():
            zf.writestr("antigravity_plugin-main/" + rel, content)
    return buf.getvalue()


class UpdaterBackgroundBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="apc-upd-test-"))
        self.data = self.tmp / "data"
        self.data.mkdir()
        self.target = self.tmp / "install"
        (self.target / "src" / "antigravity_plugin").mkdir(parents=True)
        (self.target / "src" / "antigravity_plugin" / "__main__.py").write_text("# v1\n", encoding="utf-8")
        (self.target / "VERSION").write_text("1.0.0\n", encoding="utf-8")
        (self.target / "tray").mkdir()
        (self.target / "tray" / "keep.ps1").write_text("# keep\n", encoding="utf-8")

        self._old_env = {k: os.environ.get(k) for k in
                         ("ANTIGRAVITY_PLUGIN_DATA_DIR", "ANTIGRAVITY_UPDATE_TARGET")}
        os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = str(self.data)
        os.environ["ANTIGRAVITY_UPDATE_TARGET"] = str(self.target)

        from antigravity_plugin import updater
        self.updater = updater
        from antigravity_plugin import db
        db.init_db()

    def tearDown(self):
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write_state(self, **kw):
        (self.data / "update_state.json").write_text(json.dumps(kw), encoding="utf-8")

    def _zip(self, extra: dict[str, str] | None = None) -> bytes:
        files = {
            "src/antigravity_plugin/__main__.py": "# v2\n",
            "src/antigravity_plugin/novo.py": "X = 1\n",
            "VERSION": "2.0.0\n",
            "README.md": "novo readme\n",
        }
        if extra:
            files.update(extra)
        return _make_zip(files)

    def _patch_remote(self, zip_bytes: bytes, sha: str = "b" * 40, current: str = ""):
        chk = {"ok": True, "current": current, "remote": sha, "update_available": True,
               "message": "obs", "date": ""}

        class _Resp(io.BytesIO):
            headers = {"Content-Length": str(len(zip_bytes))}

        return (
            mock.patch.object(self.updater, "check_update", return_value=chk),
            mock.patch.object(self.updater, "_http_get", side_effect=lambda *a, **k: _Resp(zip_bytes)),
        )


class UpdaterStateTests(UpdaterBackgroundBase):
    def test_state_defaults(self):
        st = self.updater.state()
        self.assertEqual(st["commit"], "")
        self.assertFalse(st["pending_restart"])
        self.assertFalse(st["busy"])

    def test_apply_success_writes_marker_manifest_and_pending_restart(self):
        p1, p2 = self._patch_remote(self._zip())
        with p1, p2, mock.patch.object(self.updater, "_run_init", return_value=0):
            res = self.updater.apply_update()
        self.assertTrue(res["ok"])
        self.assertTrue(res["updated"])
        self.assertTrue(res["pending_restart"])
        self.assertEqual(res["commit"], "b" * 40)
        self.assertEqual(res["warnings"], [])
        st = self.updater.state()
        self.assertTrue(st["pending_restart"])
        self.assertEqual(st["commit"], "b" * 40)
        self.assertEqual(st["version"], "2.0.0")
        self.assertTrue(st["updated_at"])
        self.assertEqual((self.target / "src" / "antigravity_plugin" / "__main__.py").read_text(encoding="utf-8"), "# v2\n")
        self.assertTrue((self.target / "src" / "antigravity_plugin" / "novo.py").exists())
        manifest = json.loads((self.data / "update_manifest.json").read_text(encoding="utf-8"))
        self.assertIn("src/antigravity_plugin/novo.py", manifest["files"])
        self.assertIn("VERSION", manifest["files"])

    def test_init_failure_is_a_warning_and_marker_is_written(self):
        p1, p2 = self._patch_remote(self._zip())
        with p1, p2, mock.patch.object(self.updater, "_run_init", return_value=3):
            res = self.updater.apply_update()
        self.assertTrue(res["ok"])
        self.assertEqual(res["init_code"], 3)
        self.assertTrue(any("init" in w for w in res["warnings"]))
        self.assertTrue(self.updater.state()["pending_restart"])

    def test_copy_failure_does_not_advance_marker(self):
        p1, p2 = self._patch_remote(self._zip())
        self._write_state(commit="a" * 40, version="1.0.0")
        with p1, p2, mock.patch.object(self.updater, "_run_init", return_value=0), \
             mock.patch.object(self.updater, "_copy_file_with_retry", side_effect=OSError("bloqueado")):
            res = self.updater.apply_update()
        self.assertFalse(res["ok"])
        st = self.updater.state()
        self.assertEqual(st["commit"], "a" * 40)
        self.assertFalse(st["pending_restart"])
        self.assertIn("bloqueado", st["last_error"])

    def test_obsolete_files_from_manifest_are_removed_and_untracked_kept(self):
        old_file = self.target / "src" / "antigravity_plugin" / "antigo.py"
        old_file.write_text("# antigo\n", encoding="utf-8")
        untracked = self.target / "src" / "antigravity_plugin" / "pessoal.py"
        untracked.write_text("# meu\n", encoding="utf-8")
        (self.target / "tray" / "keep.ps1").write_text("# keep\n", encoding="utf-8")
        (self.data / "update_manifest.json").write_text(
            json.dumps({"files": ["src/antigravity_plugin/antigo.py", "src/antigravity_plugin/__main__.py"]}),
            encoding="utf-8")
        p1, p2 = self._patch_remote(self._zip())
        with p1, p2, mock.patch.object(self.updater, "_run_init", return_value=0):
            res = self.updater.apply_update()
        self.assertTrue(res["ok"])
        self.assertFalse(old_file.exists())
        self.assertTrue(untracked.exists())
        self.assertTrue((self.target / "tray" / "keep.ps1").exists())

    def test_busy_when_run_lock_held_by_live_process(self):
        (self.data / "update_run.lock").write_text(json.dumps({"pid": os.getpid(), "ts": 9e18}), encoding="utf-8")
        res = self.updater.apply_update()
        self.assertFalse(res["ok"])
        self.assertTrue(res.get("busy"))
        self.assertNotIn("error", res)
        st = self.updater.state()
        self.assertTrue(st["busy"])

    def test_stale_run_lock_is_recovered(self):
        dead_pid = 99999999
        self.assertFalse(self.updater._pid_alive(dead_pid))
        (self.data / "update_run.lock").write_text(json.dumps({"pid": dead_pid, "ts": 1.0}), encoding="utf-8")
        p1, p2 = self._patch_remote(self._zip())
        with p1, p2, mock.patch.object(self.updater, "_run_init", return_value=0):
            res = self.updater.apply_update()
        self.assertTrue(res["ok"])
        self.assertFalse((self.data / "update_run.lock").exists())

    def test_busy_copy_lock_returns_busy(self):
        (self.data / "update_copy.lock").write_text(json.dumps({"pid": os.getpid(), "ts": 9e18}), encoding="utf-8")
        p1, p2 = self._patch_remote(self._zip())
        with p1, p2, mock.patch.object(self.updater, "COPY_LOCK_WAIT_SECONDS", 0.0), \
             mock.patch.object(self.updater, "_run_init", return_value=0):
            res = self.updater.apply_update()
        self.assertFalse(res["ok"])
        self.assertTrue(res.get("busy"))
        self.assertFalse((self.data / "update_run.lock").exists())
        self.assertFalse(self.updater.state()["pending_restart"])

    def test_mark_current_clears_pending_restart(self):
        self._write_state(commit="a" * 40, pending_restart=True)
        with mock.patch.object(self.updater, "remote_commit", return_value={"sha": "c" * 40}):
            res = self.updater.mark_current()
        self.assertTrue(res["ok"])
        st = self.updater.state()
        self.assertEqual(st["commit"], "c" * 40)
        self.assertFalse(st["pending_restart"])

    def test_clear_pending_and_mark_notified(self):
        self._write_state(commit="a" * 40, pending_restart=True)
        self.updater.mark_notified("a" * 40)
        self.assertEqual(self.updater.state()["notified_commit"], "a" * 40)
        self.updater.clear_pending_restart()
        st = self.updater.state()
        self.assertFalse(st["pending_restart"])
        self.assertEqual(st["commit"], "a" * 40)

    def test_already_current_returns_updated_false(self):
        chk = {"ok": True, "current": "a" * 40, "remote": "a" * 40, "update_available": False}
        with mock.patch.object(self.updater, "check_update", return_value=chk):
            res = self.updater.apply_update()
        self.assertTrue(res["ok"])
        self.assertFalse(res["updated"])

    def test_check_update_records_last_check(self):
        with mock.patch.object(self.updater, "remote_commit", return_value={"sha": "d" * 40, "message": "m", "date": ""}):
            res = self.updater.check_update()
        self.assertTrue(res["ok"])
        self.assertTrue(res["update_available"])
        self.assertTrue(self.updater.state()["last_check_at"])


class UpdaterCliTests(UpdaterBackgroundBase):
    def _run_cli(self, *argv):
        import contextlib
        from antigravity_plugin import cli
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["update", *argv, "--json"])
        return code, json.loads(buf.getvalue() or "{}")

    def test_cli_state_and_flags(self):
        self._write_state(commit="a" * 40, pending_restart=True)
        code, out = self._run_cli("--state")
        self.assertEqual(code, 0)
        self.assertTrue(out["pending_restart"])
        code, out = self._run_cli("--mark-notified", "a" * 40)
        self.assertEqual(code, 0)
        self.assertEqual(out["notified_commit"], "a" * 40)
        code, out = self._run_cli("--clear-pending")
        self.assertEqual(code, 0)
        self.assertFalse(out["pending_restart"])

    def test_cli_busy_exits_zero(self):
        with mock.patch.object(self.updater, "apply_update", return_value={"ok": False, "updated": False, "busy": True}):
            code, out = self._run_cli()
        self.assertEqual(code, 0)
        self.assertTrue(out["busy"])


class EnsureServerTests(UpdaterBackgroundBase):
    def test_ensure_server_waits_copy_lock_and_clears_pending(self):
        from antigravity_plugin import server
        self._write_state(commit="a" * 40, pending_restart=True)
        calls = []

        class _FakeProc:
            pass

        def fake_popen(*a, **k):
            calls.append("popen")
            return _FakeProc()

        serving = {"n": 0}

        def fake_is_serving(port=None):
            serving["n"] += 1
            return serving["n"] > 1

        def fake_wait(timeout=15.0):
            calls.append(("wait", timeout))
            return True

        with mock.patch.object(self.updater, "wait_copy_lock", side_effect=fake_wait), \
             mock.patch.object(server, "is_serving", side_effect=fake_is_serving), \
             mock.patch("subprocess.Popen", side_effect=fake_popen):
            url = server.ensure_server()
        self.assertTrue(url.startswith("http://127.0.0.1:"))
        self.assertEqual(calls[0][0], "wait")
        self.assertIn("popen", calls)
        self.assertFalse(self.updater.state()["pending_restart"])

    def test_wait_copy_lock_returns_when_no_lock(self):
        self.assertTrue(self.updater.wait_copy_lock(timeout=0.1))
        self.assertFalse(self.updater.copy_lock_active())

    def test_copy_lock_active_true_for_live_pid(self):
        (self.data / "update_copy.lock").write_text(json.dumps({"pid": os.getpid(), "ts": 9e18}), encoding="utf-8")
        self.assertTrue(self.updater.copy_lock_active())
        self.assertFalse(self.updater.wait_copy_lock(timeout=0.2))


if __name__ == "__main__":
    unittest.main()
