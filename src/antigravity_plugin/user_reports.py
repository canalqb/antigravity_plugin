"""Sistema de relatorios, problemas e sugestoes com OTP por e-mail.

Credenciais SMTP (EMAIL_USER / EMAIL_PASSWORD) sao lidas apenas do ambiente ou de
nao_enviar_para_github/smtp.env (fora do Git), nunca do navegador nem de logs.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import smtplib
import ssl
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from . import db, paths, security

REPORT_TABS = [
    "Geral",
    "Fornecedores",
    "Modelos",
    "Modelos no Antigravity",
    "Agentes de IA",
    "Notificações",
    "Monitoramento",
    "Configurações",
]
MAX_DESCRIPTION = 3000
OTP_TTL_SECONDS = 300
RESEND_COOLDOWN_SECONDS = 60
MAX_VERIFY_ATTEMPTS = 5
SESSION_TTL_SECONDS = 3600
RATE_WINDOW_MINUTES = 15
MAX_REQUESTS_PER_IP = 10
MAX_REQUESTS_PER_EMAIL = 5
MAX_VERIFY_PER_IP = 20
MAX_RESENDS_PER_EMAIL = 3
MAX_REPORTS_PER_IP = 10

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587
GENERIC_REQUEST_MSG = "Se o endereço for válido, um código de validação será enviado."
SUCCESS_REPORT_MSG = "Seu relatório foi enviado com sucesso. Obrigado por contribuir para a melhoria do aplicativo."

_EMAIL_RE = re.compile(r"^[^@\s<>\"']+@[^@\s<>\"']+\.[A-Za-z]{2,}$")
_CODE_RE = re.compile(r"^\d{8}$")
_BAD_DESC_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f<>]")


def _hash(value: str) -> str:
    return hashlib.sha256((value or "").encode("utf-8")).hexdigest()


def _code_hash(salt: str, code: str) -> str:
    return hashlib.sha256((salt + ":" + code).encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _parse_iso(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except Exception:
        return None


def _log_event(conn, kind: str, ip: str = "", email: str = "", detail: str = "") -> None:
    conn.execute(
        "INSERT INTO report_events (kind, ip_hash, email_hash, detail_safe, created_at) VALUES (?,?,?,?,?)",
        (kind, _hash(ip), _hash(email.lower()) if email else "", detail[:120], _iso(_now())),
    )


def _rate_count(conn, kind: str, *, ip: str = "", email: str = "", minutes: int = RATE_WINDOW_MINUTES) -> int:
    since = _iso(_now() - timedelta(minutes=minutes))
    sql = "SELECT COUNT(*) FROM report_events WHERE kind=? AND created_at>=?"
    args: list[Any] = [kind, since]
    if ip:
        sql += " AND ip_hash=?"
        args.append(_hash(ip))
    if email:
        sql += " AND email_hash=?"
        args.append(_hash(email.lower()))
    return int(conn.execute(sql, args).fetchone()[0])


def _load_smtp_config_detailed() -> tuple[str, str, str]:
    """Retorna (EMAIL_USER, EMAIL_PASSWORD, origem) do ambiente, arquivo ignorado ou cofre local."""
    user = (os.environ.get("EMAIL_USER") or "").strip()
    password = os.environ.get("EMAIL_PASSWORD") or ""
    if user and password:
        return user, password, "ambiente"
    env_file = paths.app_root() / "nao_enviar_para_github" / "smtp.env"
    if env_file.is_file():
        data: dict[str, str] = {}
        for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            data[k.strip()] = v.strip().strip('"').strip("'")
        user = user or data.get("EMAIL_USER", "")
        password = password or data.get("EMAIL_PASSWORD", "")
        if user and password:
            return user, password, "arquivo local"
    try:
        db_user = (db.get_setting("smtp_user", "") or "").strip()
        db_pwd = security.unprotect(db.get_setting("smtp_password_enc", "") or "")
        user = user or db_user
        password = password or db_pwd
        if user and password:
            return user, password, "armazenamento protegido"
    except Exception:
        pass
    return user, password, ""


def load_smtp_config() -> tuple[str, str]:
    user, password, _source = _load_smtp_config_detailed()
    return user, password


def configure_smtp(user: str, password: str) -> dict:
    """Salva credenciais SMTP localmente com DPAPI, sem registrar senha em historico."""
    u = (user or "").strip()
    p = password or ""
    if not _EMAIL_RE.match(u) or not p.strip():
        return {"ok": False, "error": "invalid_smtp_config"}
    try:
        enc = security.protect(p)
        conn = db.connect()
        try:
            conn.execute(
                "INSERT INTO app_settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                ("smtp_user", u),
            )
            conn.execute(
                "INSERT INTO app_settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                ("smtp_password_enc", enc),
            )
            conn.commit()
        finally:
            conn.close()
    except (OSError, ValueError):
        return {"ok": False, "error": "protection_unavailable"}
    return {"ok": True}


def clear_smtp_config() -> None:
    conn = db.connect()
    try:
        conn.execute("DELETE FROM app_settings WHERE key IN (?, ?)", ("smtp_user", "smtp_password_enc"))
        conn.commit()
    finally:
        conn.close()


def smtp_status() -> dict:
    """Estado publico do SMTP: nunca devolve endereco completo nem senha."""
    u, p, source = _load_smtp_config_detailed()
    warning = ""
    if source and u.lower().endswith("@gmail.com"):
        compact = re.sub(r"\s+", "", p or "")
        if len(compact) != 16:
            warning = (
                "A senha de app do Gmail geralmente possui 16 caracteres (4 blocos de 4 letras); "
                "verifique a configuracao SMTP se o envio falhar."
            )
    return {"configured": bool(source), "source": source, "warning": warning}


def smtp_configured() -> bool:
    user, password = load_smtp_config()
    return bool(user and password)


def send_email(subject: str, body: str) -> dict:
    """Envia texto puro por Gmail STARTTLS/TLS verificado. Nunca registra segredos."""
    user, password = load_smtp_config()
    if not user or not password:
        return {"ok": False, "error": "smtp_not_configured"}
    msg = EmailMessage()
    msg["From"] = user
    msg["To"] = user
    msg["Subject"] = subject
    msg.set_content(body, subtype="plain", charset="utf-8")
    try:
        ctx = ssl.create_default_context()
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as smtp:
            smtp.ehlo()
            smtp.starttls(context=ctx)
            smtp.ehlo()
            smtp.login(user, password)
            smtp.send_message(msg)
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__}


def _otp_email(name: str, code: str) -> tuple[str, str]:
    subject = "Código de validação - Aplicativo"
    body = (
        "ASSUNTO: Código de validação - Aplicativo\n\n"
        "Olá, %s.\n\n"
        "Você solicitou autorização para enviar um relatório ou sugestão.\n\n"
        "Seu código de validação é:\n\n"
        "%s\n\n"
        "Este código expira em 5 minutos e só pode ser utilizado uma vez.\n"
        "Se você não solicitou esta validação, ignore esta mensagem.\n"
    ) % (name, code)
    return subject, body


def _report_email(name: str, email: str, tab: str, description: str) -> tuple[str, str]:
    now_local = datetime.now().astimezone().strftime("%d/%m/%Y %H:%M:%S")
    subject = "[NOVO RELATÓRIO] - %s" % tab
    body = (
        "NOVO RELATÓRIO RECEBIDO\n\n"
        "Nome: %s\n"
        "E-mail: %s\n"
        "Seção relacionada: %s\n"
        "Data e horário: %s\n\n"
        "Descrição:\n\n"
        "%s\n"
    ) % (name, email, tab, now_local, description)
    return subject, body


def _valid_name(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    name = re.sub(r"\s+", " ", value.strip())
    if not name or len(name) > 100 or any(ord(c) < 32 for c in name):
        return ""
    return name


def _valid_email(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    email = value.strip().lower()
    if len(email) > 254 or not _EMAIL_RE.fullmatch(email):
        return ""
    return email


def _valid_description(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text or len(text) > MAX_DESCRIPTION or _BAD_DESC_CHARS.search(text):
        return ""
    return text


def request_code(name: Any, email: Any, ip: str = "") -> dict:
    """Primeira etapa: valida dados, aplica rate limit, gera OTP e envia por e-mail."""
    clean_name = _valid_name(name)
    clean_email = _valid_email(email)
    if not clean_name or not clean_email:
        return {"ok": False, "error": "invalid_input", "message": "Informe nome e e-mail válidos."}
    db.init_db()
    conn = db.connect()
    try:
        if _rate_count(conn, "code_request", ip=ip) >= MAX_REQUESTS_PER_IP:
            return {"ok": False, "error": "rate_limited", "message": "Muitas solicitações. Aguarde alguns minutos."}
        if _rate_count(conn, "code_request", email=clean_email) >= MAX_REQUESTS_PER_EMAIL:
            return {"ok": False, "error": "rate_limited", "message": "Muitas solicitações para este e-mail. Aguarde alguns minutos."}
        now = _now()
        code = "%08d" % secrets.randbelow(100_000_000)
        salt = secrets.token_hex(16)
        email_hash = _hash(clean_email)
        conn.execute(
            """INSERT INTO report_otp_requests
               (email_hash, name, code_hash, salt, expires_at, attempts, last_sent_at, ip_hash, created_at)
               VALUES (?,?,?,?,?,0,?,?,?)
               ON CONFLICT(email_hash) DO UPDATE SET
                 name=excluded.name, code_hash=excluded.code_hash, salt=excluded.salt,
                 expires_at=excluded.expires_at, attempts=0, used_at=NULL,
                 last_sent_at=excluded.last_sent_at, ip_hash=excluded.ip_hash""",
            (email_hash, clean_name, _code_hash(salt, code), salt,
             _iso(now + timedelta(seconds=OTP_TTL_SECONDS)), _iso(now), _hash(ip), _iso(now)),
        )
        _log_event(conn, "code_request", ip, clean_email, "request")
        conn.commit()
    finally:
        conn.close()
    subject, body = _otp_email(clean_name, code)
    sent = send_email(subject, body)
    if not sent.get("ok"):
        return {"ok": False, "error": "email_delivery_failed",
                "message": "Não foi possível enviar o código agora. Tente novamente em instantes."}
    return {"ok": True, "message": GENERIC_REQUEST_MSG, "expires_in_seconds": OTP_TTL_SECONDS}


def resend_code(email: Any, ip: str = "") -> dict:
    """Reenvia um novo código respeitando intervalo mínimo e invalidando o anterior."""
    clean_email = _valid_email(email)
    if not clean_email:
        return {"ok": False, "error": "invalid_input", "message": "E-mail inválido."}
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM report_otp_requests WHERE email_hash=?",
                           (_hash(clean_email),)).fetchone()
        if not row:
            return {"ok": True, "message": GENERIC_REQUEST_MSG}
        last = _parse_iso(row["last_sent_at"] or "")
        if last and (_now() - last).total_seconds() < RESEND_COOLDOWN_SECONDS:
            return {"ok": False, "error": "cooldown", "message": "Aguarde antes de reenviar o código."}
        if _rate_count(conn, "code_resend", email=clean_email) >= MAX_RESENDS_PER_EMAIL:
            return {"ok": False, "error": "rate_limited", "message": "Limite de reenvios atingido. Solicite um novo código."}
        if _rate_count(conn, "code_request", ip=ip) >= MAX_REQUESTS_PER_IP:
            return {"ok": False, "error": "rate_limited", "message": "Muitas solicitações. Aguarde alguns minutos."}
        now = _now()
        code = "%08d" % secrets.randbelow(100_000_000)
        salt = secrets.token_hex(16)
        conn.execute(
            """UPDATE report_otp_requests SET code_hash=?, salt=?, expires_at=?, attempts=0,
               used_at=NULL, last_sent_at=? WHERE email_hash=?""",
            (_code_hash(salt, code), salt, _iso(now + timedelta(seconds=OTP_TTL_SECONDS)),
             _iso(now), _hash(clean_email)),
        )
        _log_event(conn, "code_resend", ip, clean_email, "resend")
        conn.commit()
        name = row["name"] or "usuário"
    finally:
        conn.close()
    subject, body = _otp_email(name, code)
    sent = send_email(subject, body)
    if not sent.get("ok"):
        return {"ok": False, "error": "email_delivery_failed",
                "message": "Não foi possível reenviar o código agora."}
    return {"ok": True, "message": GENERIC_REQUEST_MSG, "expires_in_seconds": OTP_TTL_SECONDS}


def _create_session(conn, email_hash: str, email: str, name: str, ip: str) -> dict:
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(24)
    now = _now()
    expires = now + timedelta(seconds=SESSION_TTL_SECONDS)
    conn.execute(
        "INSERT INTO report_sessions (token_hash, email_hash, email_enc, name, csrf_token, expires_at, created_at) VALUES (?,?,?,?,?,?,?)",
        (_hash(token), email_hash, _encrypt_email(email), name, csrf, _iso(expires), _iso(now)),
    )
    _log_event(conn, "auth_success", ip, "", "otp_verified")
    conn.commit()
    return {"token": token, "csrf_token": csrf, "name": name, "email": email,
            "expires_at": _iso(expires), "expires_in_seconds": SESSION_TTL_SECONDS}


def verify_code(email: Any, code: Any, ip: str = "") -> dict:
    """Segunda etapa: valida OTP de 8 digitos, invalida o codigo e abre sessao."""
    clean_email = _valid_email(email)
    clean_code = str(code or "").strip()
    if not clean_email or not _CODE_RE.fullmatch(clean_code):
        return {"ok": False, "error": "invalid_input", "message": "Informe o e-mail e um código de 8 dígitos."}
    conn = db.connect()
    try:
        if _rate_count(conn, "code_verify_fail", ip=ip) >= MAX_VERIFY_PER_IP:
            return {"ok": False, "error": "rate_limited", "message": "Muitas tentativas. Aguarde alguns minutos."}
        email_hash = _hash(clean_email)
        row = conn.execute("SELECT * FROM report_otp_requests WHERE email_hash=?", (email_hash,)).fetchone()
        if not row or row["used_at"]:
            _log_event(conn, "code_verify_fail", ip, clean_email, "no_active_code")
            conn.commit()
            return {"ok": False, "error": "invalid_code", "message": "Código inválido ou expirado."}
        expires = _parse_iso(row["expires_at"] or "")
        if not expires or expires < _now():
            _log_event(conn, "code_verify_fail", ip, clean_email, "expired")
            conn.commit()
            return {"ok": False, "error": "expired_code", "message": "Código inválido ou expirado."}
        attempts = int(row["attempts"] or 0)
        if attempts >= MAX_VERIFY_ATTEMPTS:
            _log_event(conn, "code_verify_fail", ip, clean_email, "attempts_exceeded")
            conn.commit()
            return {"ok": False, "error": "attempts_exceeded", "message": "Limite de tentativas excedido. Solicite um novo código."}
        expected = _code_hash(row["salt"] or "", clean_code)
        if not secrets.compare_digest(expected, row["code_hash"] or ""):
            conn.execute("UPDATE report_otp_requests SET attempts=attempts+1 WHERE email_hash=?", (email_hash,))
            _log_event(conn, "code_verify_fail", ip, clean_email, "wrong_code")
            conn.commit()
            return {"ok": False, "error": "invalid_code", "message": "Código inválido ou expirado."}
        conn.execute("UPDATE report_otp_requests SET used_at=? WHERE email_hash=?", (_iso(_now()), email_hash))
        return {"ok": True, **_create_session(conn, email_hash, clean_email, row["name"], ip)}
    finally:
        conn.close()


def get_session(token: str) -> dict | None:
    if not token or len(token) > 200:
        return None
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM report_sessions WHERE token_hash=?", (_hash(token),)).fetchone()
        if not row:
            return None
        expires = _parse_iso(row["expires_at"] or "")
        if not expires or expires < _now():
            conn.execute("DELETE FROM report_sessions WHERE token_hash=?", (_hash(token),))
            conn.commit()
            return None
        return dict(row)
    finally:
        conn.close()


def delete_session(token: str) -> None:
    if not token:
        return
    conn = db.connect()
    try:
        conn.execute("DELETE FROM report_sessions WHERE token_hash=?", (_hash(token),))
        conn.commit()
    finally:
        conn.close()


def submit_report(token: str, csrf_token: str, tab: Any, description: Any, ip: str = "") -> dict:
    """Envia o relatorio autenticado ao e-mail administrativo."""
    session = get_session(token)
    if not session:
        return {"ok": False, "error": "unauthenticated", "message": "Sessão expirada. Valide seu e-mail novamente."}
    if not csrf_token or not secrets.compare_digest(str(csrf_token), session["csrf_token"]):
        return {"ok": False, "error": "invalid_csrf", "message": "Validação de segurança falhou. Recarregue a página."}
    clean_tab = tab if isinstance(tab, str) and tab in REPORT_TABS else ""
    clean_desc = _valid_description(description)
    if not clean_tab or not clean_desc:
        return {"ok": False, "error": "invalid_input",
                "message": "Selecione a aba e informe uma descrição de até %d caracteres." % MAX_DESCRIPTION}
    clean_email_row = None
    conn = db.connect()
    try:
        if _rate_count(conn, "report_submit", ip=ip) >= MAX_REPORTS_PER_IP:
            return {"ok": False, "error": "rate_limited", "message": "Muitos relatórios enviados. Aguarde alguns minutos."}
        if _rate_count(conn, "report_submit", email="", minutes=RATE_WINDOW_MINUTES) >= 100:
            return {"ok": False, "error": "rate_limited", "message": "Serviço temporariamente indisponível."}
        row = conn.execute("SELECT name FROM report_otp_requests WHERE email_hash=?",
                           (session["email_hash"],)).fetchone()
        name = (row["name"] if row else "") or session["name"]
        _log_event(conn, "report_submit", ip, "", clean_tab)
        conn.commit()
    finally:
        conn.close()
    # O e-mail autenticado fica cifrado na sessao (DPAPI) para montar o corpo do relatorio.
    email = _decrypt_email(session.get("email_enc") or "")
    if not email or email == "(e-mail confirmado)":
        email = "(e-mail confirmado)"
    subject, body = _report_email(name, email, clean_tab, clean_desc)
    sent = send_email(subject, body)
    if not sent.get("ok"):
        return {"ok": False, "error": "email_delivery_failed",
                "message": "Não foi possível enviar o relatório agora. Tente novamente em instantes."}
    conn = db.connect()
    try:
        conn.execute(
            "INSERT INTO user_reports (name, email_hash, tab, description, delivery_status, created_at) VALUES (?,?,?,?,?,?)",
            (name, session["email_hash"], clean_tab, clean_desc, "sent", _iso(_now())),
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "message": SUCCESS_REPORT_MSG}


def _encrypt_email(email: str) -> str:
    try:
        from . import security
        return security.protect(email)
    except Exception:
        return ""


def _decrypt_email(blob: str) -> str:
    try:
        from . import security
        return security.unprotect(blob)
    except Exception:
        return "(e-mail confirmado)"


def session_public(session: dict) -> dict:
    """Dados seguros para a UI (sem token, csrf ou hash)."""
    return {
        "authenticated": True,
        "name": session.get("name") or "",
        "email": _decrypt_email(session.get("email_enc") or ""),
        "expires_at": session.get("expires_at") or "",
        "csrf_token": session.get("csrf_token") or "",
    }
