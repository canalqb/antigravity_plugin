"""Portabilidade fora do Windows: protecao de segredos, caminhos, startup e systray."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock


class LinuxPortabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="apc-linux-"))
        self.data = self.tmp / "data"
        self.data.mkdir()
        self._old_env = {k: os.environ.get(k) for k in (
            "ANTIGRAVITY_PLUGIN_DATA_DIR", "XDG_DATA_HOME", "LOCALAPPDATA")}
        os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = str(self.data)
        self._dir_patch = mock.patch("antigravity_plugin.paths.data_dir", return_value=self.data)
        self._dir_patch.start()

    def tearDown(self):
        self._dir_patch.stop()
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_security_module_imports_without_windows(self):
        import importlib
        from antigravity_plugin import security
        importlib.reload(security)
        self.assertIsNone(getattr(security, "_DATA_BLOB_CLS", None))

    def test_protect_non_windows_uses_local_key_not_b64(self):
        from antigravity_plugin import security
        token = "nvapi-teste-1234567890ABCD"
        with mock.patch.object(security, "_dpapi_available", return_value=False):
            enc = security.protect(token)
            self.assertTrue(enc.startswith("lkey:v1:"), enc[:16])
            self.assertNotIn(token, enc)
            self.assertNotEqual(enc, "b64:" + __import__("base64").b64encode(token.encode()).decode())
            self.assertEqual(security.unprotect(enc), token)
            key_path = self.data / "secret.key"
            self.assertTrue(key_path.exists())
            if os.name != "nt":
                self.assertEqual(os.stat(key_path).st_mode & 0o777, 0o600)

    def test_protect_is_idempotent_and_randomized(self):
        from antigravity_plugin import security
        with mock.patch.object(security, "_dpapi_available", return_value=False):
            a = security.protect("segredo-1")
            b = security.protect("segredo-1")
            self.assertEqual(security.protect(a), a)
            self.assertNotEqual(a, b, "nonce deve variar a cada protecao")
            self.assertEqual(security.unprotect(a), "segredo-1")
            self.assertEqual(security.unprotect(b), "segredo-1")

    def test_tampered_local_secret_is_rejected(self):
        from antigravity_plugin import security
        with mock.patch.object(security, "_dpapi_available", return_value=False):
            enc = security.protect("segredo-2")
            raw = bytearray(__import__("base64").b64decode(enc[len("lkey:v1:"):]))
            raw[20] ^= 0x01
            bad = "lkey:v1:" + __import__("base64").b64encode(bytes(raw)).decode()
            with self.assertRaises(security.SecretProtectionError):
                security.unprotect(bad)

    def test_legacy_b64_values_still_readable(self):
        from antigravity_plugin import security
        legacy = "b64:" + __import__("base64").b64encode(b"token-antigo").decode()
        self.assertEqual(security.unprotect(legacy), "token-antigo")
        self.assertTrue(security.is_protected(legacy))
        plain = "token-em-texto"
        self.assertEqual(security.unprotect(plain), plain)
        self.assertFalse(security.is_protected(plain))

    def test_paths_use_xdg_outside_windows(self):
        from antigravity_plugin import paths
        if os.name == "nt":
            self.skipTest("comportamento XDG somente fora do Windows")
        os.environ.pop("ANTIGRAVITY_PLUGIN_DATA_DIR", None)
        os.environ["XDG_DATA_HOME"] = str(self.tmp / "xdg")
        prev = paths.APP_ID
        base = paths._local_appdata()
        self.assertEqual(base, self.tmp / "xdg")
        self.assertEqual(paths.default_install_dir(), self.tmp / "xdg" / prev)
        self.assertEqual(paths.data_dir(), self.tmp / "xdg" / prev)
        os.environ.pop("XDG_DATA_HOME", None)
        self.assertEqual(paths._local_appdata(), Path.home() / ".local" / "share")

    def test_startup_noop_outside_windows(self):
        from antigravity_plugin import startup
        if os.name == "nt":
            self.skipTest("no-op somente fora do Windows")
        self.assertFalse(startup.is_startup_enabled())
        res = startup.set_startup(True)
        self.assertFalse(res["ok"])
        self.assertFalse(res["enabled"])
        self.assertEqual(startup.read_uninstall_info(), {})

    def test_start_tray_noop_outside_windows(self):
        from antigravity_plugin import proxy_manager
        if os.name == "nt":
            self.skipTest("no-op somente fora do Windows")
        with mock.patch.object(proxy_manager.subprocess, "Popen") as popen:
            res = proxy_manager.start_tray()
        self.assertFalse(res["ok"])
        self.assertFalse(res["running"])
        popen.assert_not_called()
        self.assertFalse(proxy_manager.tray_running())


if __name__ == "__main__":
    unittest.main(verbosity=2)
