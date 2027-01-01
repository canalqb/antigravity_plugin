"""Testes do sistema de relatorios/OTP/SMTP, endpoints HTTP e catalogo de MCPs."""
from __future__ import annotations

import http.client
import json
import os
import re
import socket
import sys
import tempfile
import threading
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


class ReportsBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="apc-reports-"))
        self.data = self.tmp / "data"
        self.data.mkdir()
        os.environ["ANTIGRAVITY_PLUGIN_DATA_DIR"] = str(self.data)
        os.environ["ANTIGRAVITY_WORKBUDDY_DIR"] = str(self.tmp / "workbuddy-ai")
        # Isola o opencode.jsonc: make_server() sincroniza o OpenCode ao iniciar.
        os.environ["ANTIGRAVITY_OPENCODE_CONFIG"] = str(self.tmp / "opencode.jsonc")
        from antigravity_plugin import db, user_reports
        self.db = db
        self.ur = user_reports
        db.init_db()
        self.sent = []

        def fake_send(subject, body):
            self.sent.append((subject, body))
            return {"ok": True}

        self.patcher = mock.patch.object(user_reports, "send_email", side_effect=fake_send)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        os.environ.pop("ANTIGRAVITY_PLUGIN_DATA_DIR", None)
        os.environ.pop("ANTIGRAVITY_WORKBUDDY_DIR", None)
        os.environ.pop("ANTIGRAVITY_OPENCODE_CONFIG", None)

    def _request(self, name="Ana Souza", email="ana@example.com", ip="127.0.0.1"):
        res = self.ur.request_code(name, email, ip=ip)
        body = self.sent[-1][1]
        code = re.search(r"\b(\d{8})\b", body).group(1)
        return res, code

    def _auth(self, email="ana@example.com"):
        _, code = self._request(email=email)
        return self.ur.verify_code(email, code, ip="127.0.0.1")


class OtpUnitTests(ReportsBase):
    def test_request_code_sends_8_digits_and_hides_code(self):
        res, code = self._request()
        self.assertTrue(res["ok"])
        self.assertEqual(res["message"], self.ur.GENERIC_REQUEST_MSG)
        self.assertEqual(len(code), 8)
        self.assertNotIn(code, json.dumps(res))
        self.assertEqual(self.sent[0][0], "Código de validação - Aplicativo")
        self.assertIn(code, self.sent[0][1])

    def test_otp_hash_not_plain_in_database(self):
        _, code = self._request()
        conn = self.db.connect()
        try:
            row = conn.execute("SELECT * FROM report_otp_requests").fetchone()
        finally:
            conn.close()
        self.assertNotEqual(row["code_hash"], code)
        self.assertNotIn(code, row["code_hash"])
        self.assertEqual(len(row["code_hash"]), 64)

    def test_expired_code_rejected(self):
        _, code = self._request()
        conn = self.db.connect()
        try:
            conn.execute("UPDATE report_otp_requests SET expires_at=?", ("2000-01-01T00:00:00+00:00",))
            conn.commit()
        finally:
            conn.close()
        res = self.ur.verify_code("ana@example.com", code)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "expired_code")

    def test_wrong_code_and_single_use(self):
        _, code = self._request()
        wrong = "%08d" % ((int(code) + 1) % 100000000)
        bad = self.ur.verify_code("ana@example.com", wrong)
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error"], "invalid_code")
        ok = self.ur.verify_code("ana@example.com", code)
        self.assertTrue(ok["ok"])
        self.assertTrue(ok["token"])
        self.assertTrue(ok["csrf_token"])
        self.assertNotEqual(ok["token"], ok["csrf_token"])
        reuse = self.ur.verify_code("ana@example.com", code)
        self.assertFalse(reuse["ok"])
        self.assertEqual(reuse["error"], "invalid_code")

    def test_max_attempts_exceeded(self):
        _, code = self._request()
        wrong = "%08d" % ((int(code) + 1) % 100000000)
        for _ in range(self.ur.MAX_VERIFY_ATTEMPTS):
            res = self.ur.verify_code("ana@example.com", wrong)
            self.assertEqual(res["error"], "invalid_code")
        res = self.ur.verify_code("ana@example.com", code)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "attempts_exceeded")

    def test_input_validation(self):
        self.assertEqual(self.ur.request_code("", "ana@example.com")["error"], "invalid_input")
        self.assertEqual(self.ur.request_code("Ana", "invalido")["error"], "invalid_input")
        self.assertEqual(self.ur.verify_code("ana@example.com", "123")["error"], "invalid_input")
        self.assertEqual(self.ur.resend_code("x")["error"], "invalid_input")

    def test_resend_cooldown_and_unknown_email_no_enumeration(self):
        self._request()
        cd = self.ur.resend_code("ana@example.com", ip="127.0.0.1")
        self.assertFalse(cd["ok"])
        self.assertEqual(cd["error"], "cooldown")
        unknown = self.ur.resend_code("naoexiste@example.com", ip="127.0.0.1")
        self.assertTrue(unknown["ok"])
        self.assertEqual(unknown["message"], self.ur.GENERIC_REQUEST_MSG)

    def test_resend_after_cooldown_generates_new_code(self):
        _, old_code = self._request()
        conn = self.db.connect()
        try:
            conn.execute("UPDATE report_otp_requests SET last_sent_at=?",
                         ("2000-01-01T00:00:00+00:00",))
            conn.commit()
        finally:
            conn.close()
        res = self.ur.resend_code("ana@example.com", ip="127.0.0.1")
        self.assertTrue(res["ok"])
        new_code = re.search(r"\b(\d{8})\b", self.sent[-1][1]).group(1)
        if new_code != old_code:
            old = self.ur.verify_code("ana@example.com", old_code)
            self.assertFalse(old["ok"])
        ok = self.ur.verify_code("ana@example.com", new_code)
        self.assertTrue(ok["ok"])

    def test_email_rate_limit(self):
        self.ur.MAX_REQUESTS_PER_EMAIL = 2
        try:
            for _ in range(2):
                self.assertTrue(self._request()[0]["ok"])
            res, _ = self._request()
            self.assertFalse(res["ok"])
            self.assertEqual(res["error"], "rate_limited")
        finally:
            self.ur.MAX_REQUESTS_PER_EMAIL = 5

    def test_smtp_failure_returns_502_code_without_leaking(self):
        with mock.patch.object(self.ur, "send_email", return_value={"ok": False, "error": "SMTPAuthenticationError"}):
            res = self.ur.request_code("Ana", "ana@example.com", ip="127.0.0.1")
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "email_delivery_failed")
        self.assertNotIn("SMTPAuthenticationError", json.dumps(res))

    def test_session_public_never_exposes_token_or_hash(self):
        auth = self._auth()
        session = self.ur.get_session(auth["token"])
        pub = self.ur.session_public(session)
        self.assertTrue(pub["authenticated"])
        self.assertEqual(pub["email"], "ana@example.com")
        for field in ("token_hash", "email_hash", "email_enc", "token"):
            self.assertNotIn(field, pub)
        self.assertNotIn(auth["token"], json.dumps(pub))

    def test_session_email_encrypted_at_rest(self):
        auth = self._auth()
        conn = self.db.connect()
        try:
            row = conn.execute("SELECT * FROM report_sessions").fetchone()
        finally:
            conn.close()
        self.assertNotIn("ana@example.com", row["email_enc"])
        self.assertTrue(row["email_enc"])
        self.assertNotIn(auth["token"], row["token_hash"])

    def test_session_expiration(self):
        auth = self._auth()
        conn = self.db.connect()
        try:
            conn.execute("UPDATE report_sessions SET expires_at=?", ("2000-01-01T00:00:00+00:00",))
            conn.commit()
        finally:
            conn.close()
        self.assertIsNone(self.ur.get_session(auth["token"]))


class SubmitReportTests(ReportsBase):
    def test_submit_requires_auth_and_csrf(self):
        res = self.ur.submit_report("", "", "Geral", "Texto")
        self.assertEqual(res["error"], "unauthenticated")
        auth = self._auth()
        res = self.ur.submit_report(auth["token"], "", "Geral", "Texto")
        self.assertEqual(res["error"], "invalid_csrf")
        res = self.ur.submit_report(auth["token"], "errado", "Geral", "Texto")
        self.assertEqual(res["error"], "invalid_csrf")

    def test_submit_validation(self):
        auth = self._auth()
        t, c = auth["token"], auth["csrf_token"]
        self.assertEqual(self.ur.submit_report(t, c, "Inexistente", "Texto")["error"], "invalid_input")
        self.assertEqual(self.ur.submit_report(t, c, "Geral", "")["error"], "invalid_input")
        self.assertEqual(self.ur.submit_report(t, c, "Geral", "   \n  ")["error"], "invalid_input")
        self.assertEqual(self.ur.submit_report(t, c, "Geral", "x" * 3001)["error"], "invalid_input")
        self.assertEqual(len(self.sent), 1)  # apenas o e-mail do OTP

    def test_submit_success_email_format_and_newlines(self):
        auth = self._auth()
        desc = "Linha 1 com acento ç\nLinha 2\n\nLinha 4"
        res = self.ur.submit_report(auth["token"], auth["csrf_token"], "Modelos", desc, ip="127.0.0.1")
        self.assertTrue(res["ok"])
        self.assertEqual(res["message"], "Seu relatório foi enviado com sucesso. Obrigado por contribuir para a melhoria do aplicativo.")
        subject, body = self.sent[-1]
        self.assertEqual(subject, "[NOVO RELATÓRIO] - Modelos")
        self.assertIn("Nome: Ana Souza", body)
        self.assertIn("E-mail: ana@example.com", body)
        self.assertIn("Seção relacionada: Modelos", body)
        self.assertIn(desc, body)
        self.assertRegex(body, r"Data e horário: \d{2}/\d{2}/\d{4} \d{2}:\d{2}:\d{2}")
        conn = self.db.connect()
        try:
            row = conn.execute("SELECT * FROM user_reports").fetchone()
        finally:
            conn.close()
        self.assertEqual(row["tab"], "Modelos")
        self.assertEqual(row["description"], desc)
        self.assertEqual(row["delivery_status"], "sent")
        self.assertNotIn("ana@example.com", row["email_hash"])

    def test_submit_accepts_exactly_3000_chars(self):
        auth = self._auth()
        desc = ("A" * 2999) + "\n"
        res = self.ur.submit_report(auth["token"], auth["csrf_token"], "Geral", desc)
        self.assertTrue(res["ok"])

    def test_submit_delivery_failure_not_stored(self):
        auth = self._auth()
        with mock.patch.object(self.ur, "send_email", return_value={"ok": False, "error": "OSError"}):
            res = self.ur.submit_report(auth["token"], auth["csrf_token"], "Geral", "Texto")
        self.assertEqual(res["error"], "email_delivery_failed")
        conn = self.db.connect()
        try:
            count = conn.execute("SELECT COUNT(*) FROM user_reports").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(count, 0)

    def test_all_report_tabs_accepted(self):
        self.assertEqual(self.ur.REPORT_TABS, [
            "Geral", "Fornecedores", "Modelos", "Modelos no Antigravity",
            "Agentes de IA", "Notificações", "Monitoramento", "Configurações",
        ])
        auth = self._auth()
        for tab in self.ur.REPORT_TABS:
            res = self.ur.submit_report(auth["token"], auth["csrf_token"], tab, "Teste " + tab)
            self.assertTrue(res["ok"], tab)


class SmtpConfigTests(ReportsBase):
    def setUp(self):
        super().setUp()
        # Estes testes exercitam send_email de verdade (com smtplib/SMTP mockados).
        self.patcher.stop()

    def test_loads_from_env_and_ignores_partial(self):
        with mock.patch.dict(os.environ, {"EMAIL_USER": "a@b.com", "EMAIL_PASSWORD": "segredo"}, clear=False):
            with mock.patch.object(self.ur.paths, "app_root", return_value=self.tmp):
                self.assertEqual(self.ur.load_smtp_config(), ("a@b.com", "segredo"))
        env = dict(os.environ)
        env.pop("EMAIL_USER", None)
        env.pop("EMAIL_PASSWORD", None)
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(self.ur.paths, "app_root", return_value=self.tmp):
                self.assertEqual(self.ur.load_smtp_config(), ("", ""))
                d = self.tmp / "nao_enviar_para_github"
                d.mkdir()
                (d / "smtp.env").write_text('EMAIL_USER="x@y.com"\nEMAIL_PASSWORD=abc\n', encoding="utf-8")
                self.assertEqual(self.ur.load_smtp_config(), ("x@y.com", "abc"))

    def test_send_email_uses_starttls_with_verified_context(self):
        fake_smtp = mock.MagicMock()
        fake_smtp.__enter__.return_value = fake_smtp
        ctx_holder = {}

        def fake_ctx(*a, **k):
            ctx_holder["ctx"] = mock.MagicMock(name="sslctx")
            return ctx_holder["ctx"]

        with mock.patch.object(self.ur, "load_smtp_config", return_value=("u@g.com", "p")), \
             mock.patch.object(self.ur.ssl, "create_default_context", side_effect=fake_ctx), \
             mock.patch.object(self.ur.smtplib, "SMTP", return_value=fake_smtp) as smtp_cls:
            res = self.ur.send_email("Assunto", "Corpo")
        self.assertTrue(res["ok"])
        smtp_cls.assert_called_once_with("smtp.gmail.com", 587, timeout=20)
        fake_smtp.starttls.assert_called_once()
        self.assertIs(fake_smtp.starttls.call_args.kwargs.get("context"), ctx_holder["ctx"])
        fake_smtp.login.assert_called_once_with("u@g.com", "p")
        msg = fake_smtp.send_message.call_args.args[0]
        self.assertEqual(msg["To"], "u@g.com")
        self.assertEqual(msg["Subject"], "Assunto")

    def test_send_email_not_configured(self):
        with mock.patch.object(self.ur, "load_smtp_config", return_value=("", "")):
            res = self.ur.send_email("A", "B")
        self.assertEqual(res, {"ok": False, "error": "smtp_not_configured"})

    def test_configure_smtp_stores_encrypted_password_and_status_masks_it(self):
        env = dict(os.environ)
        env.pop("EMAIL_USER", None)
        env.pop("EMAIL_PASSWORD", None)
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(self.ur.paths, "app_root", return_value=self.tmp):
            res = self.ur.configure_smtp("ana@gmail.com", "senha-de-app-segreda")
            self.assertTrue(res["ok"])
            self.assertTrue(self.ur.smtp_status()["configured"])
            self.assertNotIn("ana@gmail.com", json.dumps(self.ur.smtp_status(), ensure_ascii=False))
            stored = self.db.get_setting("smtp_password_enc", "")
            self.assertNotIn("senha-de-app-segreda", stored)
            self.assertEqual(self.ur.load_smtp_config(), ("ana@gmail.com", "senha-de-app-segreda"))
            self.ur.clear_smtp_config()
            self.assertFalse(self.ur.smtp_status()["configured"])
            self.assertEqual(self.ur.load_smtp_config(), ("", ""))

    def test_configure_smtp_validates_input(self):
        self.assertFalse(self.ur.configure_smtp("invalido", "senha-de-app")["ok"])
        self.assertFalse(self.ur.configure_smtp("ana@gmail.com", "")["ok"])

    def test_environment_overrides_encrypted_setting(self):
        self.ur.configure_smtp("ana@gmail.com", "senha-local")
        with mock.patch.dict(os.environ, {"EMAIL_USER": "env@gmail.com", "EMAIL_PASSWORD": "senha-env"}, clear=False), \
             mock.patch.object(self.ur.paths, "app_root", return_value=self.tmp):
            self.assertEqual(self.ur.load_smtp_config(), ("env@gmail.com", "senha-env"))


class ReportHttpTests(ReportsBase):
    def setUp(self):
        super().setUp()
        from antigravity_plugin import server
        self.server_mod = server
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()
        self.httpd = server.make_server("127.0.0.1", self.port)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def call(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = {"Content-Type": "application/json"}
        if headers:
            hdrs.update(headers)
        raw = json.dumps(body).encode("utf-8") if body is not None else None
        conn.request(method, path, body=raw, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        out_hdrs = resp.getheaders()
        status = resp.status
        conn.close()
        try:
            parsed = json.loads(data.decode("utf-8"))
        except Exception:
            parsed = data.decode("utf-8", "replace")
        return status, parsed, out_hdrs

    def _cookie_from(self, hdrs, name="aqb_report_session"):
        for k, v in hdrs:
            if k.lower() == "set-cookie" and v.startswith(name + "="):
                return v.split(";")[0]
        return ""

    def test_full_http_flow(self):
        st, body, hdrs = self.call("POST", "/api/auth/email/request",
                                   {"name": "Ana Souza", "email": "ana@example.com"})
        self.assertEqual(st, 200)
        self.assertTrue(body["ok"])
        self.assertNotIn("csrf_token", body)
        code = re.search(r"\b(\d{8})\b", self.sent[-1][1]).group(1)

        st, bad, _ = self.call("POST", "/api/auth/email/verify",
                               {"email": "ana@example.com", "code": "00000000"})
        self.assertEqual(st, 400)
        self.assertEqual(bad["error"], "invalid_code")
        self.assertNotIn("code", bad)

        st, ver, vhdrs = self.call("POST", "/api/auth/email/verify",
                                   {"email": "ana@example.com", "code": code})
        self.assertEqual(st, 200)
        self.assertTrue(ver["authenticated"])
        self.assertEqual(ver["name"], "Ana Souza")
        self.assertEqual(ver["email"], "ana@example.com")
        csrf = ver["csrf_token"]
        self.assertTrue(csrf)
        cookie_hdr = next(v for k, v in vhdrs if k.lower() == "set-cookie")
        self.assertIn("HttpOnly", cookie_hdr)
        self.assertIn("SameSite=Strict", cookie_hdr)
        self.assertIn("Path=/api", cookie_hdr)
        self.assertIn("Max-Age=", cookie_hdr)
        self.assertIn("X-CSRF-Token", [k for k, _ in vhdrs])
        cookie = self._cookie_from(vhdrs)

        st, ses, _ = self.call("GET", "/api/reports/session", headers={"Cookie": cookie})
        self.assertEqual(st, 200)
        self.assertTrue(ses["authenticated"])
        self.assertEqual(ses["email"], "ana@example.com")

        st, no_csrf, _ = self.call("POST", "/api/reports/submit",
                                   {"tab": "Geral", "description": "Teste"},
                                   headers={"Cookie": cookie})
        self.assertEqual(st, 403)
        self.assertEqual(no_csrf["error"], "invalid_csrf")

        st, ok, _ = self.call("POST", "/api/reports/submit",
                              {"tab": "Configurações", "description": "Linha 1\nLinha 2"},
                              headers={"Cookie": cookie, "X-CSRF-Token": csrf})
        self.assertEqual(st, 200)
        self.assertEqual(ok["message"], self.ur.SUCCESS_REPORT_MSG)
        self.assertEqual(self.sent[-1][0], "[NOVO RELATÓRIO] - Configurações")
        self.assertIn("Linha 1\nLinha 2", self.sent[-1][1])

        st, out, ohdrs = self.call("POST", "/api/auth/logout", {}, headers={"Cookie": cookie})
        self.assertEqual(st, 200)
        clear = next(v for k, v in ohdrs if k.lower() == "set-cookie")
        self.assertIn("Max-Age=0", clear)
        st, ses2, _ = self.call("GET", "/api/reports/session", headers={"Cookie": cookie})
        self.assertEqual(st, 200)
        self.assertFalse(ses2["authenticated"])

    def test_unauthenticated_submit_returns_401_and_clears_cookie(self):
        st, body, hdrs = self.call("POST", "/api/reports/submit",
                                   {"tab": "Geral", "description": "Teste"},
                                   headers={"Cookie": "aqb_report_session=invalido"})
        self.assertEqual(st, 401)
        self.assertEqual(body["error"], "unauthenticated")
        clear = next(v for k, v in hdrs if k.lower() == "set-cookie")
        self.assertIn("Max-Age=0", clear)

    def test_session_endpoint_clears_invalid_cookie(self):
        st, body, hdrs = self.call("GET", "/api/reports/session",
                                   headers={"Cookie": "aqb_report_session=invalido"})
        self.assertEqual(st, 200)
        self.assertFalse(body["authenticated"])
        clear = next(v for k, v in hdrs if k.lower() == "set-cookie")
        self.assertIn("Max-Age=0", clear)

    def test_secure_cookie_only_behind_https(self):
        st, _, hdrs = self.call("POST", "/api/auth/email/request",
                                {"name": "Ana", "email": "ana@example.com"},
                                headers={"X-Forwarded-Proto": "https"})
        # request nao define cookie; verifica no verify
        code = re.search(r"\b(\d{8})\b", self.sent[-1][1]).group(1)
        st, _, vhdrs = self.call("POST", "/api/auth/email/verify",
                                 {"email": "ana@example.com", "code": code},
                                 headers={"X-Forwarded-Proto": "https"})
        cookie_hdr = next(v for k, v in vhdrs if k.lower() == "set-cookie")
        self.assertIn("Secure", cookie_hdr)

    def test_cors_preflight_allows_csrf_and_credentials(self):
        st, _, hdrs = self.call("OPTIONS", "/api/reports/submit", headers={
            "Origin": "https://antigravity.canalqb.com.br",
            "Access-Control-Request-Method": "POST",
        })
        self.assertEqual(st, 204)
        low = {k.lower(): v for k, v in hdrs}
        self.assertIn("X-CSRF-Token", low.get("access-control-allow-headers", ""))
        self.assertEqual(low.get("access-control-allow-credentials"), "true")
        self.assertEqual(low.get("access-control-allow-origin"), "https://antigravity.canalqb.com.br")
        self.assertEqual(low.get("vary"), "Origin")

    def test_report_error_statuses(self):
        st, _, _ = self.call("POST", "/api/auth/email/request", {"name": "", "email": "x"})
        self.assertEqual(st, 400)
        with mock.patch.object(self.ur, "send_email", return_value={"ok": False, "error": "X"}):
            st, _, _ = self.call("POST", "/api/auth/email/request",
                                 {"name": "Ana", "email": "ana2@example.com"})
        self.assertEqual(st, 502)

    def test_mcps_catalog_endpoint(self):
        st, body, _ = self.call("GET", "/api/mcps?page=1&page_size=50")
        self.assertEqual(st, 200)
        self.assertTrue(body["available"])
        self.assertEqual(body["catalog_total"], 10000)
        self.assertEqual(body["page"], 1)
        self.assertEqual(body["page_size"], 50)
        self.assertEqual(len(body["items"]), 50)
        self.assertEqual(body["total"], 10000)
        self.assertEqual(body["total_pages"], 200)
        self.assertEqual(set(body["kinds"]), {"Cliente", "Servidor"})
        self.assertEqual(body["sources"], ["Glama", "LobeHub", "MCPMarket", "PulseMCP", "mcp.so"])
        item = body["items"][0]
        self.assertTrue(item["name"])
        self.assertTrue(item["url"])
        self.assertIn(item["kind"], ("Cliente", "Servidor"))
        self.assertIsInstance(item["sources"], list)
        self.assertTrue(item["sources"])
        self.assertTrue(item["logo"].startswith("https://"))
        self.assertIsInstance(item["rating"], int)
        self.assertGreaterEqual(item["rating"], 1)
        self.assertLessEqual(item["rating"], 5)

    def test_mcps_filters_and_pagination_bounds(self):
        st, body, _ = self.call("GET", "/api/mcps?kind=Cliente&page_size=10&page=1")
        self.assertEqual(st, 200)
        self.assertGreater(body["total"], 0)
        self.assertLess(body["total"], 10000)
        self.assertTrue(all(i["kind"] == "Cliente" for i in body["items"]))
        self.assertLessEqual(len(body["items"]), 10)
        st, clamped, _ = self.call("GET", "/api/mcps?page_size=999")
        self.assertEqual(clamped["page_size"], 100)
        st, high, _ = self.call("GET", "/api/mcps?page=999999")
        self.assertEqual(high["page"], high["total_pages"])
        st, src, _ = self.call("GET", "/api/mcps?source=glama&page_size=5")
        self.assertTrue(all("Glama" in i["sources"] for i in src["items"]))
        st, q, _ = self.call("GET", "/api/mcps?q=openrpc&page_size=10")
        self.assertGreater(q["total"], 0)
        for it in q["items"]:
            self.assertIn("openrpc", (it["name"] + " " + it["description"]).lower())

    def test_mcps_endpoint_when_catalog_missing(self):
        with mock.patch.object(self.server_mod, "MCPS_FILE", self.tmp / "nao_existe.json"):
            self.server_mod._MCPS_CACHE["mtime"] = None
            self.server_mod._MCPS_CACHE["data"] = None
            try:
                st, body, _ = self.call("GET", "/api/mcps")
            finally:
                self.server_mod._MCPS_CACHE["mtime"] = None
                self.server_mod._MCPS_CACHE["data"] = None
        self.assertEqual(st, 200)
        self.assertFalse(body["available"])
        self.assertEqual(body["total"], 0)
        self.assertEqual(body["items"], [])

    def test_skills_catalog_endpoint(self):
        st, body, _ = self.call("GET", "/api/skills?page=1&page_size=50")
        self.assertEqual(st, 200)
        self.assertTrue(body["available"])
        self.assertEqual(body["page"], 1)
        self.assertEqual(body["page_size"], 50)
        self.assertEqual(len(body["items"]), 50)
        self.assertGreaterEqual(body["catalog_total"], 1000)
        self.assertEqual(body["total"], body["catalog_total"])
        self.assertEqual(body["total_pages"], (body["total"] + 49) // 50)
        self.assertTrue(body["sources"])
        item = body["items"][0]
        self.assertTrue(item["name"])
        self.assertTrue(item["url"].startswith("https://"))
        self.assertTrue(item["description"])
        self.assertGreater(len(item["description"]), 12)
        self.assertTrue(item["logo"].startswith("https://"))
        self.assertIsInstance(item["sources"], list)
        self.assertTrue(item["sources"])

    def test_skills_filters_and_pagination_bounds(self):
        st, body, _ = self.call("GET", "/api/skills?page_size=100")
        self.assertEqual(st, 200)
        term = body["items"][0]["name"].split()[0].lower()
        st, q, _ = self.call("GET", "/api/skills?q=%s&page_size=20" % term)
        self.assertEqual(st, 200)
        self.assertGreater(q["total"], 0)
        for it in q["items"]:
            self.assertIn(term, (it["name"] + " " + it["description"]).lower())

        import urllib.parse
        src = body["sources"][0]
        st, by_src, _ = self.call("GET", "/api/skills?source=%s&page_size=10" % urllib.parse.quote(src.lower()))
        self.assertEqual(st, 200)
        self.assertTrue(all(src in i["sources"] for i in by_src["items"]))

        st, clamped, _ = self.call("GET", "/api/skills?page_size=999")
        self.assertEqual(clamped["page_size"], 100)
        st, high, _ = self.call("GET", "/api/skills?page=999999")
        self.assertEqual(high["page"], high["total_pages"])

    def test_skills_rejects_malicious_urls_and_bounds(self):
        fake = {
            "generated_at": "2026-12-28T00:00:00+00:00",
            "sources": ["SkillMD"],
            "total": 2,
            "items": [
                {"name": "Bom", "url": "https://skillmd.com/skills/a/b",
                 "description": "Descrição segura.", "logo": "https://github.com/a.png?size=64",
                 "sources": "SkillMD"},
                {"name": "Ruim", "url": "javascript:alert(1)",
                 "description": "Payload", "logo": "data:text/html,<script>x</script>", "sources": "SkillMD"},
                {"name": "Invalido", "url": "http://user:pass@evil.test/x",
                 "description": "Credenciais", "logo": "http://evil.test/logo.png", "sources": "SkillMD"},
                "nao-e-dicionario",
            ],
        }
        fake_file = self.tmp / "skills_fake.json"
        fake_file.write_text("{}", encoding="utf-8")
        cache = {"mtime": fake_file.stat().st_mtime, "data": fake}
        with mock.patch.object(self.server_mod, "SKILLS_FILE", fake_file), \
             mock.patch.object(self.server_mod, "_SKILLS_CACHE", cache):
            st, body, _ = self.call("GET", "/api/skills?page_size=0&page=-5")
        self.assertEqual(st, 200)
        self.assertEqual(body["page"], 1)
        self.assertEqual(body["page_size"], 1)
        self.assertEqual(body["total"], 1)
        self.assertEqual(len(body["items"]), 1)
        self.assertEqual(body["items"][0]["url"], "https://skillmd.com/skills/a/b")
        self.assertEqual(body["items"][0]["logo"], "https://github.com/a.png?size=64")

    def test_skills_endpoint_when_catalog_missing(self):
        with mock.patch.object(self.server_mod, "SKILLS_FILE", self.tmp / "nao_existe.json"):
            self.server_mod._SKILLS_CACHE["mtime"] = None
            self.server_mod._SKILLS_CACHE["data"] = None
            try:
                st, body, _ = self.call("GET", "/api/skills")
            finally:
                self.server_mod._SKILLS_CACHE["mtime"] = None
                self.server_mod._SKILLS_CACHE["data"] = None
        self.assertEqual(st, 200)
        self.assertFalse(body["available"])
        self.assertEqual(body["total"], 0)
        self.assertEqual(body["items"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
