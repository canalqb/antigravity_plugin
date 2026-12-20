"""Fornecedores, credenciais, modelos e sincronizacao de catalogos."""
from __future__ import annotations

import json
import re
import socket
import ssl
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any

from . import db, notifications, security

USER_AGENT = "Antigravity-plugin-canalqb/%s" % db.paths.version()

# Estados de credencial (secao 11 da especificacao)
STATE_VALID = "valid"
STATE_UNTESTED = "untested"
STATE_INVALID_TOKEN = "invalid_token"
STATE_EXPIRED = "expired_or_revoked"
STATE_NO_CREDITS = "no_credits"
STATE_QUOTA = "quota_reached"
STATE_RATE_LIMITED = "rate_limited"
STATE_BUDGET = "budget_limit"
STATE_MODEL_UNAVAILABLE = "model_unavailable"
STATE_MODEL_NO_ACCESS = "model_no_access"
STATE_UNSUPPORTED_API = "unsupported_api"
STATE_CONFIG_ERROR = "configuration_error"
STATE_NETWORK = "network_error"
STATE_TIMEOUT = "timeout"
STATE_UNKNOWN = "unknown_error"

ACTION_STATES = {STATE_INVALID_TOKEN, STATE_EXPIRED, STATE_NO_CREDITS, STATE_QUOTA, STATE_BUDGET}


class HttpError(Exception):
    def __init__(self, status: int, body: str, message: str = ""):
        super().__init__(message or "HTTP %s" % status)
        self.status = status
        self.body = body
        self.message = message or ("HTTP %s" % status)


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context()


def http_request(
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    body: dict | list | bytes | None = None,
    timeout: float = 60.0,
) -> tuple[int, Any, dict[str, str]]:
    """Requisicao HTTP com urllib; devolve (status, corpo_json_ou_texto, headers)."""
    hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    data = None
    if body is not None:
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        elif isinstance(body, str):
            data = body.encode("utf-8")
        else:
            data = body
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
            raw = resp.read()
            status = resp.status
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as exc:
        raw = exc.read() if exc.fp else b""
        text = raw.decode("utf-8", errors="replace")
        status = exc.code
        resp_headers = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
        try:
            payload = json.loads(text) if text else None
        except ValueError:
            payload = text[:2000]
        err = HttpError(status, text[:4000])
        err.payload = payload  # type: ignore[attr-defined]
        err.headers = resp_headers  # type: ignore[attr-defined]
        raise err
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in str(reason).lower():
            raise TimeoutError("Tempo esgotado ao conectar em %s" % url)
        raise ConnectionError("Falha de rede ao conectar em %s: %s" % (url, reason))
    except (TimeoutError, socket.timeout):
        raise TimeoutError("Tempo esgotado ao conectar em %s" % url)
    text = raw.decode("utf-8", errors="replace")
    try:
        payload = json.loads(text) if text else None
    except ValueError:
        payload = text
    return status, payload, resp_headers


# Modelos do catalogo NVIDIA que nao sao de chat/completions: usam gRPC/NVCF
# (ex.: detector de video sintetico, que recebe arquivo MP4 pelo cliente gRPC).
NON_CHAT_MODEL_HINTS = (
    "ai-synthetic-video-detector",
    "synthetic-video-detector",
)


def chat_incompatibility_reason(model: dict) -> str:
    ext = (model.get("external_model_id") or "").lower()
    if any(h in ext for h in NON_CHAT_MODEL_HINTS):
        return ("Este modelo e um detector de video da NVIDIA (API gRPC/NVCF, entrada MP4), "
                "nao um modelo de chat; nao funciona via chat/completions neste proxy.")
    return ""


def classify_error(status: int | None, body_text: str = "") -> tuple[str, str]:
    """Classifica erro HTTP/fornecedor em estado interno + mensagem segura."""
    if status is None:
        low = (body_text or "").lower()
        if "tempo esgotado" in low or "timed out" in low:
            return STATE_TIMEOUT, "Tempo esgotado"
        return STATE_NETWORK, "Falha de rede"
    low = (body_text or "").lower()
    quota_words = ("quota", "credit", "insufficient", "balance", "budget", "cota", "saldo")
    if status == 400:
        if ("not supported by any provider" in low or "model_not_supported" in low or
                "is not supported by any provider you have enabled" in low):
            return STATE_MODEL_UNAVAILABLE, "Modelo nao suportado pelos provedores habilitados no fornecedor"
        degraded_words = ("degraded", "function cannot be invoked", "model is not available",
                          "temporarily unavailable", "temporarily not available")
        if any(w in low for w in degraded_words):
            return STATE_MODEL_UNAVAILABLE, "Modelo temporariamente indisponivel no fornecedor (degradado)"
        return STATE_CONFIG_ERROR, "Requisicao invalida (HTTP 400)"
    if status == 401:
        return STATE_INVALID_TOKEN, "Token invalido ou expirado (HTTP 401)"
    if status == 402:
        return STATE_NO_CREDITS, "Sem creditos/saldo (HTTP 402)"
    if status == 403:
        if "management key" in low:
            return STATE_MODEL_NO_ACCESS, ("Management key do OpenRouter nao serve para inferencia; "
                                           "crie uma API key comum em openrouter.ai/settings/keys")
        if any(w in low for w in quota_words):
            return STATE_QUOTA, "Cota/credito insuficiente (HTTP 403)"
        return STATE_MODEL_NO_ACCESS, "Acesso negado ao modelo/recurso (HTTP 403)"
    if status == 404:
        return STATE_MODEL_UNAVAILABLE, "Modelo ou endpoint nao encontrado (HTTP 404)"
    if status == 408:
        return STATE_TIMEOUT, "Tempo esgotado no servidor (HTTP 408)"
    if status in (413, 422):
        return STATE_CONFIG_ERROR, "Payload invalido ou grande demais (HTTP %s)" % status
    if status == 429:
        if any(w in low for w in ("daily", "diaria", "quota", "cota", "credit", "saldo")):
            return STATE_QUOTA, "Limite/cota atingido (HTTP 429)"
        return STATE_RATE_LIMITED, "Limite temporario de requisicoes (HTTP 429)"
    if status in (500, 502, 503, 504):
        return STATE_MODEL_UNAVAILABLE, "Fornecedor indisponivel (HTTP %s)" % status
    return STATE_UNKNOWN, "Erro desconhecido (HTTP %s)" % status


def _provider_headers(provider: dict, secret: str | None, extra: dict | None = None) -> dict[str, str]:
    headers: dict[str, str] = {}
    try:
        headers.update(db.json_load(provider.get("default_headers"), {}))
    except Exception:
        pass
    auth_type = (provider.get("auth_type") or "bearer").lower()
    if secret and auth_type not in ("none", ""):
        if auth_type == "bearer":
            header = provider.get("auth_header") or "Authorization"
            prefix = provider.get("auth_prefix")
            if prefix is None:
                prefix = "Bearer "
            headers[header] = prefix + secret
        elif auth_type == "header":
            header = provider.get("auth_header") or "Authorization"
            headers[header] = secret
        elif auth_type == "x-api-key":
            header = provider.get("auth_header") or "x-api-key"
            headers[header] = secret
    if extra:
        headers.update(extra)
    return headers


# ---------------------------------------------------------------------------
# Fornecedores
# ---------------------------------------------------------------------------
def list_providers() -> list[dict]:
    conn = db.connect()
    try:
        rows = conn.execute("SELECT * FROM providers ORDER BY builtin DESC, name COLLATE NOCASE").fetchall()
        result = []
        for r in rows:
            d = db.row_to_dict(r)
            d["default_headers"] = db.json_load(d.get("default_headers"), {})
            d["default_payload"] = db.json_load(d.get("default_payload"), {})
            d["credential_count"] = conn.execute(
                "SELECT COUNT(*) n FROM credentials WHERE provider_id=?", (d["id"],)
            ).fetchone()["n"]
            d["model_count"] = conn.execute(
                "SELECT COUNT(*) n FROM models WHERE provider_id=?", (d["id"],)
            ).fetchone()["n"]
            d["active_model_count"] = conn.execute(
                "SELECT COUNT(*) n FROM models WHERE provider_id=? AND enabled=1 AND availability_status='available'",
                (d["id"],),
            ).fetchone()["n"]
            result.append(d)
        return result
    finally:
        conn.close()


def get_provider(provider_id: str) -> dict | None:
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM providers WHERE id=?", (provider_id,)).fetchone()
        return db.row_to_dict(row)
    finally:
        conn.close()


def create_provider(data: dict, origin: str = "ui") -> dict:
    name = (data.get("name") or "").strip()
    if not name:
        raise ValueError("Nome do fornecedor e obrigatorio")
    pid = (data.get("id") or "").strip()
    if pid:
        if not re.match(r"^[a-z0-9][a-z0-9_-]{0,40}$", pid):
            raise ValueError("Identificador interno invalido (use letras minusculas, numeros, _ ou -)")
    else:
        base = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
        pid = re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-") or "custom"
        while get_provider(pid):
            pid += "-2"
    ts = db.now_iso()
    conn = db.connect()
    try:
        conn.execute(
            """INSERT INTO providers
            (id, name, provider_type, base_url, models_url, auth_type, auth_header, auth_prefix,
             default_headers, default_payload, api_format, enabled, sync_enabled, builtin, docs_url, token_url, notes, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,1,?,0,?,?,?,?,?)""",
            (
                pid, name, data.get("provider_type") or "custom",
                (data.get("base_url") or "").strip(),
                (data.get("models_url") or "").strip(),
                (data.get("auth_type") or "bearer").lower(),
                data.get("auth_header") or "Authorization",
                data.get("auth_prefix") if data.get("auth_prefix") is not None else "Bearer ",
                json.dumps(data.get("default_headers") or {}),
                json.dumps(data.get("default_payload") or {}),
                data.get("api_format") or "openai",
                1 if data.get("sync_enabled", True) else 0,
                data.get("docs_url") or "",
                data.get("token_url") or "",
                data.get("notes") or "", ts, ts,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    result = get_provider(pid)
    assert result is not None
    return result


def update_provider(provider_id: str, data: dict) -> dict:
    allowed = ["name", "provider_type", "base_url", "models_url", "auth_type", "auth_header",
               "auth_prefix", "api_format", "enabled", "sync_enabled", "docs_url", "token_url", "notes"]
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM providers WHERE id=?", (provider_id,)).fetchone()
        if not row:
            raise KeyError("Fornecedor nao encontrado")
        sets, vals = [], []
        for k in allowed:
            if k in data:
                v = data[k]
                if k in ("enabled", "sync_enabled"):
                    v = 1 if v else 0
                sets.append("%s=?" % k)
                vals.append(v)
        for jf in ("default_headers", "default_payload"):
            if jf in data:
                sets.append("%s=?" % jf)
                vals.append(json.dumps(data[jf] or {}))
        if not sets:
            return db.row_to_dict(row)
        sets.append("updated_at=?")
        vals.append(db.now_iso())
        vals.append(provider_id)
        conn.execute("UPDATE providers SET %s WHERE id=?" % ", ".join(sets), vals)
        conn.commit()
        return db.row_to_dict(conn.execute("SELECT * FROM providers WHERE id=?", (provider_id,)).fetchone())
    finally:
        conn.close()


def delete_provider(provider_id: str) -> None:
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM providers WHERE id=?", (provider_id,)).fetchone()
        if not row:
            raise KeyError("Fornecedor nao encontrado")
        if row["builtin"]:
            raise ValueError("Fornecedores integrados nao podem ser removidos; desative-os se necessario")
        conn.execute("DELETE FROM model_configurations WHERE model_id IN (SELECT id FROM models WHERE provider_id=?)", (provider_id,))
        conn.execute("DELETE FROM models WHERE provider_id=?", (provider_id,))
        conn.execute("DELETE FROM credentials WHERE provider_id=?", (provider_id,))
        conn.execute("DELETE FROM providers WHERE id=?", (provider_id,))
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Credenciais
# ---------------------------------------------------------------------------
def list_credentials(provider_id: str | None = None) -> list[dict]:
    conn = db.connect()
    try:
        if provider_id:
            rows = conn.execute(
                "SELECT * FROM credentials WHERE provider_id=? ORDER BY priority ASC, created_at ASC",
                (provider_id,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM credentials ORDER BY provider_id, priority ASC").fetchall()
        result = []
        for r in rows:
            d = db.row_to_dict(r)
            d.pop("secret", None)  # nunca devolve segredo
            d["quota_metadata"] = db.json_load(d.get("quota_metadata"), {})
            result.append(d)
        return result
    finally:
        conn.close()


def get_credential_row(credential_id: str) -> dict | None:
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM credentials WHERE id=?", (credential_id,)).fetchone()
        return db.row_to_dict(row)
    finally:
        conn.close()


def get_credential_secret(credential_id: str) -> str:
    row = get_credential_row(credential_id)
    if not row:
        raise KeyError("Credencial nao encontrada")
    return security.unprotect(row["secret"])


def add_credential(provider_id: str, label: str, token: str, priority: int = 10, origin: str = "ui") -> dict:
    token = (token or "").strip()
    if not token:
        raise ValueError("Token/API key e obrigatorio")
    if not get_provider(provider_id):
        raise KeyError("Fornecedor nao encontrado")
    if not label or not label.strip():
        label = "Token %d" % len(list_credentials(provider_id))
    cid = db.new_id("cred")
    ts = db.now_iso()
    conn = db.connect()
    try:
        conn.execute(
            """INSERT INTO credentials
            (id, provider_id, label, secret, secret_mask, priority, status, enabled, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,1,?,?)""",
            (cid, provider_id, label.strip(), security.protect(token), security.mask_secret(token),
             int(priority), STATE_UNTESTED, ts, ts),
        )
        conn.commit()
    finally:
        conn.close()
    row = get_credential_row(cid)
    assert row is not None
    row.pop("secret", None)
    return row


def update_credential(credential_id: str, data: dict) -> dict:
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM credentials WHERE id=?", (credential_id,)).fetchone()
        if not row:
            raise KeyError("Credencial nao encontrada")
        sets, vals = [], []
        for k in ("label", "priority", "enabled"):
            if k in data:
                v = data[k]
                if k == "enabled":
                    v = 1 if v else 0
                if k == "priority":
                    v = int(v)
                sets.append("%s=?" % k)
                vals.append(v)
        if data.get("token"):
            token = str(data["token"]).strip()
            sets += ["secret=?", "secret_mask=?", "status=?", "consecutive_failures=0"]
            vals += [security.protect(token), security.mask_secret(token), STATE_UNTESTED]
        if not sets:
            d = db.row_to_dict(row)
            d.pop("secret", None)
            return d
        sets.append("updated_at=?")
        vals.append(db.now_iso())
        vals.append(credential_id)
        conn.execute("UPDATE credentials SET %s WHERE id=?" % ", ".join(sets), vals)
        conn.commit()
        d = db.row_to_dict(conn.execute("SELECT * FROM credentials WHERE id=?", (credential_id,)).fetchone())
        d.pop("secret", None)
        return d
    finally:
        conn.close()


def delete_credential(credential_id: str) -> None:
    conn = db.connect()
    try:
        cur = conn.execute("DELETE FROM credentials WHERE id=?", (credential_id,))
        if cur.rowcount == 0:
            raise KeyError("Credencial nao encontrada")
        conn.commit()
    finally:
        conn.close()


def pick_credential(provider_id: str, prefer_healthy: bool = True) -> dict | None:
    """Escolhe credencial ativa por prioridade (menor numero primeiro)."""
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT * FROM credentials WHERE provider_id=? AND enabled=1 ORDER BY priority ASC, created_at ASC",
            (provider_id,),
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        return None
    if prefer_healthy:
        for r in rows:
            if r["status"] not in (STATE_INVALID_TOKEN, STATE_EXPIRED, STATE_NO_CREDITS, STATE_QUOTA, STATE_BUDGET):
                return db.row_to_dict(r)
    return db.row_to_dict(rows[0])


def _update_credential_result(credential_id: str, status: str, code: str = "", message: str = "",
                              quota: dict | None = None, reset_at: str | None = None) -> None:
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM credentials WHERE id=?", (credential_id,)).fetchone()
        if not row:
            return
        now = db.now_iso()
        fails = 0 if status == STATE_VALID else int(row["consecutive_failures"] or 0) + 1
        conn.execute(
            """UPDATE credentials SET status=?, last_validated_at=?, last_error_code=?, last_error_message_safe=?,
               quota_metadata=COALESCE(?, quota_metadata), reset_at=COALESCE(?, reset_at),
               consecutive_failures=?, updated_at=? WHERE id=?""",
            (status, now, code or None, message or None,
             json.dumps(quota or {}) if quota is not None else None,
             reset_at, fails, now, credential_id),
        )
        conn.commit()
    finally:
        conn.close()


def _validation_url(provider: dict) -> str:
    pid = provider["id"]
    if pid == "openrouter":
        return "https://openrouter.ai/api/v1/auth/key"
    if pid == "huggingface":
        return "https://huggingface.co/api/whoami-v2"
    return provider.get("models_url") or (provider.get("base_url", "").rstrip("/") + "/models")


def validate_credential(credential_id: str) -> dict:
    """Valida a credencial com chamada leve e atualiza o estado."""
    row = get_credential_row(credential_id)
    if not row:
        raise KeyError("Credencial nao encontrada")
    provider = get_provider(row["provider_id"])
    if not provider:
        raise KeyError("Fornecedor nao encontrado")
    status_code = None
    body_text = ""
    result: dict[str, Any] = {"credential_id": credential_id, "provider_id": provider["id"], "status": STATE_UNTESTED}
    try:
        secret = security.unprotect(row["secret"])
        if provider["id"] == "ollama" or (provider.get("auth_type") or "").lower() == "none":
            url = provider.get("models_url") or "http://127.0.0.1:11434/api/tags"
            headers = _provider_headers(provider, None)
            status_code, payload, _ = http_request("GET", url, headers=headers, timeout=20)
        else:
            url = _validation_url(provider)
            headers = _provider_headers(provider, secret)
            status_code, payload, _ = http_request("GET", url, headers=headers, timeout=25)
        if 200 <= int(status_code) < 300:
            state = STATE_VALID
            msg = "Credencial valida"
        else:
            state, msg = classify_error(int(status_code), json.dumps(payload)[:1000] if payload else "")
        result["status"] = state
        result["message"] = msg
        result["http_status"] = status_code
        if state == STATE_VALID and isinstance(payload, dict):
            quota = {}
            if provider["id"] == "openrouter":
                quota = {k: payload.get(k) for k in ("limit", "usage", "limit_remaining", "is_free_tier") if k in payload}
            if quota:
                result["quota"] = quota
            _update_credential_result(credential_id, state, "ok", msg, quota=quota or None)
        else:
            _update_credential_result(credential_id, state, str(status_code or ""), msg)
    except HttpError as exc:
        state, msg = classify_error(exc.status, exc.body)
        try:
            payload = getattr(exc, "payload", None)
            if isinstance(payload, dict):
                err_obj = payload.get("error") if isinstance(payload.get("error"), dict) else payload
                detail = err_obj.get("message") or err_obj.get("detail") or ""
                if detail:
                    msg = "%s: %s" % (msg, str(detail)[:160])
        except Exception:
            pass
        result.update({"status": state, "message": msg, "http_status": exc.status})
        _update_credential_result(credential_id, state, str(exc.status), msg)
    except TimeoutError as exc:
        result.update({"status": STATE_TIMEOUT, "message": str(exc)})
        _update_credential_result(credential_id, STATE_TIMEOUT, "timeout", str(exc))
    except (ConnectionError, OSError) as exc:
        result.update({"status": STATE_NETWORK, "message": str(exc)})
        _update_credential_result(credential_id, STATE_NETWORK, "network", str(exc))
    except Exception as exc:  # nunca deixa escapar segredo; mensagem generica
        result.update({"status": STATE_UNKNOWN, "message": "Erro ao validar credencial (%s)" % type(exc).__name__})
        _update_credential_result(credential_id, STATE_UNKNOWN, "unknown", result["message"])

    state = result["status"]
    if state in ACTION_STATES:
        notifications.notify(
            title="%s: credencial '%s' exige acao" % (provider["name"], row["label"]),
            message_safe="%s (token %s). %s" % (provider["name"], row["secret_mask"] or security.mask_secret(""), result["message"]),
            severity="warning",
            provider_id=provider["id"],
            credential_id=credential_id,
            action_required=True,
        )
    return result


# ---------------------------------------------------------------------------
# Modelos
# ---------------------------------------------------------------------------
def _norm(text: str) -> str:
    base = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return base.lower()


def _infer_capabilities(model_id: str, meta: str = "") -> list[str]:
    blob = _norm(model_id + " " + meta)
    caps = ["text"]
    if any(k in blob for k in ("vision", "-vl", "vl-", "image", "multimodal", "omni", "pixtral", "llava", "minicpm-v")):
        caps.append("vision")
    if any(k in blob for k in ("embed", "embedding")):
        caps.append("embedding")
    if any(k in blob for k in ("rerank", "reranker")):
        caps.append("rerank")
    if any(k in blob for k in ("whisper", "audio", "speech", "tts")):
        caps.append("audio")
    if any(k in blob for k in ("video", "sora", "veo", "cosmos")):
        caps.append("video")
    if any(k in blob for k in ("coder", "code", "starcoder", "codestral")):
        caps.append("coding")
    if any(k in blob for k in ("reason", "r1", "thinking", "o1", "o3", "nemotron", "ultra")):
        caps.append("reasoning")
    return sorted(set(caps))


def _parse_openai_models(payload: Any) -> list[dict]:
    items = []
    if isinstance(payload, dict):
        data = payload.get("data")
        if data is None:
            data = payload.get("models")
        if isinstance(data, dict):
            items = list(data.values())
        elif isinstance(data, list):
            items = data
        else:
            items = [payload] if payload.get("id") else []
    elif isinstance(payload, list):
        items = payload
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        ext = it.get("id") or it.get("model") or it.get("name")
        if not ext:
            continue
        name = it.get("name") or it.get("display_name") or ext
        desc = it.get("description") or ""
        caps = None
        ctx = it.get("context_length") or it.get("context_window") or it.get("max_context_tokens")
        out_lim = it.get("max_output_tokens") or it.get("output_limit")
        pricing = {}
        meta_extra = {}
        if isinstance(it.get("architecture"), dict):
            arch = it["architecture"]
            mods = " ".join(str(x) for x in (arch.get("input_modalities") or []))
            mods += " " + str(arch.get("modality") or "")
            if "image" in mods.lower():
                caps = ["text", "vision"]
            meta_extra["modality"] = arch.get("modality")
        if isinstance(it.get("pricing"), dict):
            pricing = it["pricing"]
        params = it.get("supported_parameters") or it.get("capabilities") or []
        if params:
            plist = [str(x).lower() for x in params] if isinstance(params, (list, tuple)) else [str(params).lower()]
            caps = set(caps or ["text"])
            if any("tool" in p or "function" in p for p in plist):
                caps.add("tools")
            if any("reason" in p or "thinking" in p for p in plist):
                caps.add("reasoning")
            if any("vision" in p or "image" in p for p in plist):
                caps.add("vision")
            caps = sorted(caps)
        if not caps:
            caps = _infer_capabilities(ext, desc)
        if not ctx:
            ctx = it.get("max_tokens") or it.get("context")
        out.append({
            "external_model_id": str(ext),
            "display_name": str(name),
            "description": desc[:500] if isinstance(desc, str) else "",
            "capabilities": caps,
            "context_window": int(ctx) if isinstance(ctx, (int, float)) and ctx else None,
            "input_limit": int(it.get("input_limit") or 0) or None,
            "output_limit": int(out_lim) if isinstance(out_lim, (int, float)) and out_lim else None,
            "pricing_metadata": pricing,
            "source_metadata": {"provider_payload": {k: it.get(k) for k in ("owned_by", "created", "object") if k in it}, **meta_extra},
        })
    return out


def _parse_ollama_models(payload: Any) -> list[dict]:
    out = []
    items = payload.get("models") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        return out
    for it in items:
        if not isinstance(it, dict):
            continue
        name = it.get("name") or it.get("model")
        if not name:
            continue
        details = it.get("details") if isinstance(it.get("details"), dict) else {}
        size = it.get("size")
        out.append({
            "external_model_id": str(name),
            "display_name": str(name),
            "description": ("Local: %s %s %s" % (details.get("family", ""), details.get("parameter_size", ""), details.get("quantization_level", ""))).strip(),
            "capabilities": _infer_capabilities(str(name)),
            "context_window": None,
            "input_limit": None,
            "output_limit": None,
            "pricing_metadata": {},
            "source_metadata": {"size_bytes": size, "details": details, "modified_at": it.get("modified_at")},
        })
    return out


def _parse_hf_models(payload: Any) -> list[dict]:
    out = []
    items = payload if isinstance(payload, list) else (payload.get("models") if isinstance(payload, dict) else [])
    if not isinstance(items, list):
        return out
    for it in items:
        if not isinstance(it, dict) or not it.get("id"):
            continue
        tags = [str(t).lower() for t in (it.get("tags") or [])]
        pipe = str(it.get("pipeline_tag") or "")
        caps = _infer_capabilities(str(it["id"]), pipe + " " + " ".join(tags))
        if "text-generation" in pipe and "text" not in caps:
            caps.append("text")
        out.append({
            "external_model_id": str(it["id"]),
            "display_name": str(it.get("id")),
            "description": ("Hugging Face: %s" % pipe).strip(": "),
            "capabilities": sorted(set(caps)),
            "context_window": None,
            "input_limit": None,
            "output_limit": None,
            "pricing_metadata": {},
            "source_metadata": {"likes": it.get("likes"), "downloads": it.get("downloads"),
                                "pipeline_tag": pipe, "library": it.get("library_name")},
        })
    return out


def fetch_provider_models(provider: dict, secret: str | None) -> list[dict]:
    url = provider.get("models_url") or (provider.get("base_url", "").rstrip("/") + "/models")
    headers = _provider_headers(provider, secret)
    timeout = 25 if provider["id"] in ("ollama", "huggingface") else 45
    status, payload, _ = http_request("GET", url, headers=headers, timeout=timeout)
    if provider["id"] == "ollama":
        return _parse_ollama_models(payload)
    if provider["id"] == "huggingface" and isinstance(payload, list):
        return _parse_hf_models(payload)
    return _parse_openai_models(payload)


def sync_provider(provider_id: str, origin: str = "sync") -> dict:
    """Sincroniza o catalogo de um fornecedor (adiciona novos, atualiza, marca ausentes com carencia)."""
    provider = get_provider(provider_id)
    if not provider:
        raise KeyError("Fornecedor nao encontrado")
    started = db.now_iso()
    added = updated = unavailable = 0
    status = "ok"
    error_safe = None
    conn = db.connect()
    try:
        all_rows = conn.execute("SELECT * FROM models WHERE provider_id=?", (provider_id,)).fetchall()
        existing_all = {r["external_model_id"]: db.row_to_dict(r) for r in all_rows}
        existing = {
            ext: row for ext, row in existing_all.items()
            if not db.json_load(row.get("source_metadata"), {}).get("manual")
        }
    finally:
        conn.close()

    secret = None
    cred = pick_credential(provider_id)
    if cred:
        try:
            secret = security.unprotect(cred["secret"])
        except Exception:
            secret = None
    fetched = None
    if not ((provider.get("models_url") or "").strip() or (provider.get("base_url") or "").strip()):
        status = "error"
        error_safe = "Fornecedor sem URL base/endpoint de modelos configurado"
    else:
        try:
            fetched = fetch_provider_models(provider, secret)
        except HttpError as exc:
            state, msg = classify_error(exc.status, exc.body)
            status = "error"
            error_safe = "%s: %s" % (state, msg)
            fetched = None
        except TimeoutError as exc:
            status = "error"
            error_safe = "timeout: %s" % exc
            fetched = None
        except (ConnectionError, OSError) as exc:
            status = "error"
            error_safe = "network: %s" % exc
            fetched = None
        except Exception as exc:
            status = "error"
            error_safe = "erro ao consultar catalogo (%s)" % type(exc).__name__
            fetched = None

    if fetched is not None:
        # Remove duplicatas e entradas invalidas retornadas pelo provedor
        unicos = []
        vistos_fetch = set()
        for m in fetched:
            if not isinstance(m, dict):
                continue
            ext = m.get("external_model_id")
            if not ext or ext in vistos_fetch:
                continue
            vistos_fetch.add(ext)
            unicos.append(m)
        fetched = unicos
        if not fetched and existing:
            status = "error"
            error_safe = "catalogo vazio retornado; lista anterior preservada"
        elif existing and len(existing) >= 4 and len(fetched) < len(existing) * 0.5:
            status = "suspicious"
            error_safe = "queda brusca de modelos (%d -> %d); remocao suspensa" % (len(existing), len(fetched))
            notifications.notify(
                title="Sincronizacao suspeita em %s" % provider["name"],
                message_safe=error_safe,
                severity="warning", provider_id=provider_id,
            )
        else:
            ts = db.now_iso()
            seen = set()
            conn = db.connect()
            try:
                for m in fetched:
                    ext = m["external_model_id"]
                    seen.add(ext)
                    cur = existing_all.get(ext)
                    if cur:
                        manual = db.json_load(cur.get("source_metadata"), {}).get("manual")
                        src_meta = dict(m.get("source_metadata") or {})
                        if manual:
                            src_meta["manual"] = True
                        # teste reprovado continua indisponivel ate um novo teste passar
                        failed_test = (int(cur.get("tested") or 0) == 0 and
                                       (cur.get("test_status") or "") not in ("", "ok"))
                        new_avail = "unavailable" if failed_test else "available"
                        conn.execute(
                            """UPDATE models SET display_name=?, description=?, capabilities=?, context_window=?,
                               input_limit=?, output_limit=?, pricing_metadata=?, source_metadata=?,
                               availability_status=?, last_seen_at=?, missing_sync_count=0, updated_at=?
                               WHERE id=?""",
                            (m["display_name"], m["description"], json.dumps(m["capabilities"]),
                             m["context_window"], m["input_limit"], m["output_limit"],
                             json.dumps(m.get("pricing_metadata") or {}),
                             json.dumps(src_meta), new_avail, ts, ts, cur["id"]),
                        )
                        updated += 1
                    else:
                        mid = db.new_id("mdl")
                        conn.execute(
                            """INSERT INTO models
                            (id, provider_id, external_model_id, display_name, description, capabilities,
                             context_window, input_limit, output_limit, pricing_metadata, source_metadata,
                             availability_status, first_seen_at, last_seen_at, created_at, updated_at)
                            VALUES (?,?,?,?,?,?,?,?,?,?,?,'available',?,?,?,?)""",
                            (mid, provider_id, ext, m["display_name"], m["description"],
                             json.dumps(m["capabilities"]), m["context_window"], m["input_limit"],
                             m["output_limit"], json.dumps(m.get("pricing_metadata") or {}),
                             json.dumps(m.get("source_metadata") or {}), ts, ts, ts, ts),
                        )
                        existing_all[ext] = {"id": mid, "external_model_id": ext, "missing_sync_count": 0,
                                             "availability_status": "available",
                                             "source_metadata": json.dumps(m.get("source_metadata") or {})}
                        added += 1
                # ausentes: carencia de 2 sincronizacoes bem-sucedidas (somente modelos de catalogo)
                for ext, cur in existing.items():
                    if ext in seen:
                        continue
                    misses = int(cur.get("missing_sync_count") or 0) + 1
                    new_status = cur.get("availability_status")
                    if misses >= 2:
                        new_status = "unavailable"
                        unavailable += 1
                    conn.execute(
                        "UPDATE models SET missing_sync_count=?, availability_status=?, updated_at=? WHERE id=?",
                        (misses, new_status, ts, cur["id"]),
                    )
                conn.execute(
                    "UPDATE providers SET last_sync_at=?, sync_status=? WHERE id=?",
                    (ts, "ok", provider_id),
                )
                conn.commit()
            finally:
                conn.close()
    else:
        conn = db.connect()
        try:
            conn.execute("UPDATE providers SET last_sync_at=?, sync_status=? WHERE id=?", (started, status, provider_id))
            conn.commit()
        finally:
            conn.close()
        if error_safe:
            notifications.notify(
                title="Falha ao sincronizar %s" % provider["name"],
                message_safe="Catalogo anterior mantido. %s" % (error_safe or ""),
                severity="warning", provider_id=provider_id,
            )

    finished = db.now_iso()
    conn = db.connect()
    try:
        conn.execute(
            """INSERT INTO sync_history(provider_id, started_at, finished_at, status, models_added,
               models_updated, models_unavailable, error_safe) VALUES (?,?,?,?,?,?,?,?)""",
            (provider_id, started, finished, status, added, updated, unavailable, error_safe),
        )
        conn.commit()
    finally:
        conn.close()
    return {"provider_id": provider_id, "provider_name": provider["name"], "status": status,
            "added": added, "updated": updated, "unavailable": unavailable, "error": error_safe}


def sync_all(origin: str = "sync") -> dict:
    results = []
    conn = db.connect()
    try:
        provs = conn.execute("SELECT id, name FROM providers WHERE enabled=1 AND sync_enabled=1").fetchall()
    finally:
        conn.close()
    for p in provs:
        try:
            results.append(sync_provider(p["id"], origin=origin))
        except Exception as exc:
            results.append({"provider_id": p["id"], "provider_name": p["name"], "status": "error",
                            "added": 0, "updated": 0, "unavailable": 0,
                            "error": "erro interno (%s)" % type(exc).__name__})
    summary = "; ".join("%s: +%d, %d atualizados, %d indisponiveis (%s)" % (
        r["provider_name"], r["added"], r["updated"], r["unavailable"], r["status"]) for r in results)
    db.set_setting("last_sync_summary", summary[:1000], origin)
    # tenta refletir no proxy do Antigravity
    try:
        from . import proxy_manager
        proxy_manager.write_addon_models()
    except Exception:
        pass
    return {"results": results, "summary": summary}


# ---------------------------------------------------------------------------
# Consulta/edicao de modelos
# ---------------------------------------------------------------------------
def list_models(filters: dict | None = None) -> list[dict]:
    filters = filters or {}
    conn = db.connect()
    try:
        rows = conn.execute(
            """SELECT m.*, p.name AS provider_name, p.provider_type AS provider_type, p.base_url AS provider_base_url,
                      p.api_format AS api_format
               FROM models m JOIN providers p ON p.id = m.provider_id
               ORDER BY p.name COLLATE NOCASE, m.display_name COLLATE NOCASE"""
        ).fetchall()
        prefs = conn.execute("SELECT primary_model_id FROM model_preferences WHERE primary_model_id IS NOT NULL").fetchall()
        preferred_ids = {r["primary_model_id"] for r in prefs}
        # fallbacks tambem contam como modelos de contingencia
        for r in conn.execute("SELECT fallback_model_ids FROM model_preferences").fetchall():
            for mid in db.json_load(r["fallback_model_ids"], []):
                preferred_ids.add(mid)
    finally:
        conn.close()
    q = _norm(filters.get("query", ""))
    provider = (filters.get("provider") or "").strip()
    capability = (filters.get("capability") or "").strip().lower()
    status_f = (filters.get("status") or "").strip().lower()
    local_f = filters.get("local")
    active_f = filters.get("active")
    out = []
    for r in rows:
        d = db.row_to_dict(r)
        d["capabilities"] = db.json_load(d.get("capabilities"), [])
        d["pricing_metadata"] = db.json_load(d.get("pricing_metadata"), {})
        d["source_metadata"] = db.json_load(d.get("source_metadata"), {})
        d["is_preferred"] = d["id"] in preferred_ids
        d["is_local"] = d.get("provider_type") == "local" or d["provider_id"] == "ollama"
        if q:
            hay = _norm(" ".join([d.get("display_name", ""), d.get("external_model_id", ""),
                                  d.get("provider_name", ""), d.get("description", ""),
                                  " ".join(d["capabilities"])]))
            if q not in hay:
                continue
        if provider and d["provider_id"] != provider:
            continue
        if capability and capability not in [c.lower() for c in d["capabilities"]]:
            continue
        if status_f and (d.get("availability_status") or "").lower() != status_f:
            continue
        if local_f in (True, "1", "true", 1):
            if not d["is_local"]:
                continue
        if local_f in (False, "0", "false", 0):
            if d["is_local"]:
                continue
        if active_f in (True, "1", "true", 1) and not d["enabled"]:
            continue
        if active_f in (False, "0", "false", 0) and d["enabled"]:
            continue
        out.append(d)
    return out


def get_model(model_id: str) -> dict | None:
    conn = db.connect()
    try:
        row = conn.execute(
            """SELECT m.*, p.name AS provider_name, p.provider_type AS provider_type,
                      p.base_url AS provider_base_url, p.models_url AS provider_models_url,
                      p.api_format AS provider_api_format
               FROM models m JOIN providers p ON p.id=m.provider_id WHERE m.id=?""",
            (model_id,),
        ).fetchone()
        if not row:
            return None
        d = db.row_to_dict(row)
        d["capabilities"] = db.json_load(d.get("capabilities"), [])
        d["pricing_metadata"] = db.json_load(d.get("pricing_metadata"), {})
        d["source_metadata"] = db.json_load(d.get("source_metadata"), {})
        cfg = conn.execute("SELECT * FROM model_configurations WHERE model_id=?", (model_id,)).fetchone()
        if not cfg:
            ts = db.now_iso()
            conn.execute(
                """INSERT INTO model_configurations(id, model_id, invoke_url, model_parameter, updated_at)
                VALUES (?,?,?,?,?)""",
                (db.new_id("cfg"), model_id, "", d.get("external_model_id") or "", ts),
            )
            conn.commit()
            cfg = conn.execute("SELECT * FROM model_configurations WHERE model_id=?", (model_id,)).fetchone()
        c = db.row_to_dict(cfg)
        for jf in ("payload", "headers", "token_limits", "advanced_parameters"):
            c[jf] = db.json_load(c.get(jf), {})
        d["config"] = c
        # credenciais associadas (mascaradas)
        d["credentials"] = list_credentials(d["provider_id"])
        return d
    finally:
        conn.close()


def update_model(model_id: str, data: dict) -> dict:
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone()
        if not row:
            raise KeyError("Modelo nao encontrado")
        sets, vals = [], []
        for k in ("display_name", "description", "enabled", "tested", "test_status"):
            if k in data:
                v = data[k]
                if k in ("enabled", "tested"):
                    v = 1 if v else 0
                sets.append("%s=?" % k)
                vals.append(v)
        if not sets:
            return db.row_to_dict(row)
        sets.append("updated_at=?")
        vals.append(db.now_iso())
        vals.append(model_id)
        conn.execute("UPDATE models SET %s WHERE id=?" % ", ".join(sets), vals)
        conn.commit()
        return db.row_to_dict(conn.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone())
    finally:
        conn.close()


def create_custom_model(provider_id: str, data: dict) -> dict:
    ext = (data.get("external_model_id") or "").strip()
    if not ext:
        raise ValueError("Identificador do modelo (external_model_id) e obrigatorio")
    if not get_provider(provider_id):
        raise KeyError("Fornecedor nao encontrado")
    conn = db.connect()
    try:
        found = conn.execute("SELECT id FROM models WHERE provider_id=? AND external_model_id=?", (provider_id, ext)).fetchone()
        if found:
            mid = found["id"]
            conn.execute("UPDATE models SET updated_at=? WHERE id=?", (db.now_iso(), mid))
            conn.commit()
            return db.row_to_dict(conn.execute("SELECT * FROM models WHERE id=?", (mid,)).fetchone())
        mid = db.new_id("mdl")
        ts = db.now_iso()
        caps = data.get("capabilities") or _infer_capabilities(ext)
        conn.execute(
            """INSERT INTO models (id, provider_id, external_model_id, display_name, description, capabilities,
               context_window, output_limit, availability_status, source_metadata, first_seen_at, last_seen_at,
               enabled, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,'available',?,?,?,?,?,?)""",
            (mid, provider_id, ext, data.get("display_name") or ext, data.get("description") or "",
             json.dumps(caps), data.get("context_window") or None, data.get("output_limit") or None,
             json.dumps({"manual": True}), ts, ts, 1 if data.get("enabled", True) else 0, ts, ts),
        )
        conn.commit()
        return db.row_to_dict(conn.execute("SELECT * FROM models WHERE id=?", (mid,)).fetchone())
    finally:
        conn.close()


def delete_custom_model(model_id: str) -> None:
    """Remove apenas modelos manuais (nunca apaga historico de modelo de catalogo)."""
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone()
        if not row:
            raise KeyError("Modelo nao encontrado")
        meta = db.json_load(row["source_metadata"], {})
        if not meta.get("manual"):
            raise ValueError("Modelos de catalogo nao sao apagados; podem ser desativados")
        conn.execute("DELETE FROM model_configurations WHERE model_id=?", (model_id,))
        conn.execute("DELETE FROM models WHERE id=?", (model_id,))
        conn.commit()
    finally:
        conn.close()


def update_model_config(model_id: str, data: dict) -> dict:
    if not get_model(model_id):
        raise KeyError("Modelo nao encontrado")
    json_fields = ("payload", "headers", "token_limits", "advanced_parameters")
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM model_configurations WHERE model_id=?", (model_id,)).fetchone()
        if not row:
            ts = db.now_iso()
            conn.execute(
                "INSERT INTO model_configurations(id, model_id, updated_at) VALUES (?,?,?)",
                (db.new_id("cfg"), model_id, ts),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM model_configurations WHERE model_id=?", (model_id,)).fetchone()
        sets, vals = [], []
        plain = ["credential_policy", "invoke_url", "model_parameter", "state",
                 "timeout", "connect_timeout", "read_timeout", "enabled"]
        for k in plain:
            if k in data:
                v = data[k]
                if k == "enabled":
                    v = 1 if v else 0
                elif k in ("timeout", "connect_timeout", "read_timeout"):
                    try:
                        v = int(v)
                    except (TypeError, ValueError):
                        raise ValueError("Campo %s deve ser numerico" % k)
                    if v <= 0:
                        raise ValueError("Campo %s deve ser maior que zero" % k)
                sets.append("%s=?" % k)
                vals.append(v)
        if "stream" in data:
            sets.append("stream=?")
            vals.append(1 if data["stream"] else 0)
        for k in json_fields:
            if k in data:
                v = data[k]
                if isinstance(v, str):
                    try:
                        json.loads(v)
                    except ValueError:
                        raise ValueError("Campo %s contem JSON invalido" % k)
                    v = json.loads(v)
                if not isinstance(v, (dict, list)):
                    raise ValueError("Campo %s deve ser objeto/lista JSON" % k)
                sets.append("%s=?" % k)
                vals.append(json.dumps(v))
        if not sets:
            c = db.row_to_dict(row)
            for jf in json_fields:
                c[jf] = db.json_load(c.get(jf), {})
            return c
        sets += ["version=version+1", "custom_config=1", "updated_at=?"]
        vals.append(db.now_iso())
        vals.append(model_id)
        conn.execute("UPDATE model_configurations SET %s WHERE model_id=?" % ", ".join(sets), vals)
        conn.commit()
        c = db.row_to_dict(conn.execute("SELECT * FROM model_configurations WHERE model_id=?", (model_id,)).fetchone())
        for jf in json_fields:
            c[jf] = db.json_load(c.get(jf), {})
        return c
    finally:
        conn.close()


def reset_model_config(model_id: str) -> dict:
    conn = db.connect()
    try:
        conn.execute(
            """UPDATE model_configurations SET credential_policy='auto', invoke_url='', stream=0,
               payload='{}', headers='{}', timeout=1800000, connect_timeout=30, read_timeout=1800,
               token_limits='{}', advanced_parameters='{}', state='enabled', enabled=1,
               custom_config=0, version=version+1, updated_at=? WHERE model_id=?""",
            (db.now_iso(), model_id),
        )
        conn.commit()
    finally:
        conn.close()
    m = get_model(model_id)
    assert m is not None
    return m["config"]
