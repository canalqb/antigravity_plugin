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

from . import db, http_pool, notifications, security

USER_AGENT = "Antigravity-plugin-canalqb/%s" % db.paths.version()

# Modelo padrao escolhido pelo proprio gateway para clientes que enviam nomes claude-*
# (ex.: Claude Code), sem manter catalogo ou regras de modelo no cliente.
DEFAULT_ANTHROPIC_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"

# Sufixo das variantes que desligam o raciocinio (thinking=disabled)
THINKING_DISABLED_SUFFIX = "--thinking-disabled"
# Provedores cujo endpoint OpenAI-compativel aceita o campo "thinking": {"type": "disabled"}
THINKING_DISABLE_PAYLOAD_PROVIDERS = frozenset({"tokenrouter", "anthropic"})
THINKING_DISABLE_PAYLOAD = {"thinking": {"type": "disabled"}}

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
STATE_MODEL_NOT_SUPPORTED = "model_not_supported"
STATE_MODEL_NO_ACCESS = "model_no_access"
STATE_UNSUPPORTED_API = "unsupported_api"
STATE_CONFIG_ERROR = "configuration_error"
STATE_NETWORK = "network_error"
STATE_TIMEOUT = "timeout"
STATE_UNKNOWN = "unknown_error"

STATE_NO_TOKEN = "sem_token"
STATE_ACCOUNT_SETUP = "account_setup_required"

ACTION_STATES = {STATE_INVALID_TOKEN, STATE_EXPIRED, STATE_NO_CREDITS, STATE_QUOTA, STATE_BUDGET, STATE_ACCOUNT_SETUP}
# Falhas proprias do modelo/endpoint (justificam marcar modelo como indisponivel).
MODEL_FAILURE_STATES = {STATE_MODEL_UNAVAILABLE, STATE_MODEL_NOT_SUPPORTED, STATE_UNSUPPORTED_API, STATE_MODEL_NO_ACCESS, STATE_NO_TOKEN}
# Falhas de credencial/rede/config que nao devem trancar modelos permanentemente apos troca de token.
RECOVERABLE_MODEL_TEST_STATES = {
    STATE_INVALID_TOKEN, STATE_EXPIRED, STATE_NO_CREDITS, STATE_QUOTA, STATE_BUDGET,
    STATE_RATE_LIMITED, STATE_CONFIG_ERROR, STATE_NETWORK, STATE_TIMEOUT, STATE_UNKNOWN, STATE_NO_TOKEN, "error",
}


def extract_error_detail(payload: Any, body_text: str = "") -> str:
    """Extrai mensagem detalhada de erro de payloads variados (OpenAI, TokenRouter/NewAPI, etc.)."""
    parts: list[str] = []
    if isinstance(payload, dict):
        err_obj = payload.get("error")
        if isinstance(err_obj, dict):
            for k in ("message", "detail"):
                val = err_obj.get(k)
                if val and str(val).strip():
                    parts.append(str(val).strip())
                    break
        elif isinstance(err_obj, str) and err_obj.strip():
            parts.append(err_obj.strip())
        # Provedores como TokenRouter/NewAPI trazem detalhe extra no campo "message" de topo
        # (ex.: "Your account quota is running low ($0.00), Please recharge...").
        for k in ("message", "detail"):
            top = payload.get(k)
            if top and str(top).strip():
                t = str(top).strip()
                if not any(t.lower() in p.lower() or p.lower() in t.lower() for p in parts):
                    parts.append(t)
                break
    elif isinstance(payload, str) and payload.strip():
        parts.append(payload.strip())
    if not parts and body_text:
        clean = body_text.strip()
        if clean and not clean.startswith("<"):
            parts.append(clean)
    joined = " — ".join(parts)
    return joined[:280]


def _touch_provider(conn, provider_id: str, ts: str | None = None) -> None:
    if not provider_id:
        return
    conn.execute("UPDATE providers SET updated_at=? WHERE id=?", (ts or db.now_iso(), provider_id))


def _recover_models_after_credential_change(conn, provider_id: str, ts: str | None = None) -> None:
    """Restaura disponibilidade de modelos que falharam apenas por erro de credencial/cota/rede."""
    if not provider_id:
        return
    placeholders = ",".join("?" for _ in RECOVERABLE_MODEL_TEST_STATES)
    conn.execute(
        """UPDATE models SET availability_status='available', test_status='', updated_at=?
           WHERE provider_id=? AND tested=0 AND test_status IN (%s)""" % placeholders,
        [ts or db.now_iso(), provider_id, *RECOVERABLE_MODEL_TEST_STATES],
    )


class HttpError(Exception):
    def __init__(self, status: int, body: str, message: str = ""):
        super().__init__(message or "HTTP %s" % status)
        self.status = status
        self.body = body
        self.message = message or ("HTTP %s" % status)


def _ssl_context() -> ssl.SSLContext:
    return http_pool.get_ssl_context()


def http_request(
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    body: dict | list | bytes | None = None,
    timeout: float = 60.0,
) -> tuple[int, Any, dict[str, str]]:
    """Requisicao HTTP com Keep-Alive pool; devolve (status, corpo_json_ou_texto, headers)."""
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
    try:
        resp = http_pool.open_pooled_request(method.upper(), url, headers=hdrs, body=data, timeout=timeout)
        try:
            raw = resp.read()
            status = resp.status
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
        finally:
            resp.close()
    except (TimeoutError, socket.timeout):
        raise TimeoutError("Tempo esgotado ao conectar em %s" % url)
    except OSError as exc:
        if "timed out" in str(exc).lower():
            raise TimeoutError("Tempo esgotado ao conectar em %s" % url)
        raise ConnectionError("Falha de rede ao conectar em %s: %s" % (url, exc))

    text = raw.decode("utf-8", errors="replace")
    if status >= 400:
        try:
            payload = json.loads(text) if text else None
        except ValueError:
            payload = text[:2000]
        err = HttpError(status, text[:4000])
        err.payload = payload  # type: ignore[attr-defined]
        err.headers = resp_headers  # type: ignore[attr-defined]
        raise err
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
    caps = model.get("capabilities") or []
    if isinstance(caps, str):
        caps = db.json_load(caps, [])
    if "media" in caps or any(str(c).startswith("task:") for c in caps):
        return ("Este modelo e de geracao de midia (imagem, video ou audio), nao de chat; "
                "nao funciona via chat/completions neste gateway.")
    ext = (model.get("external_model_id") or "").lower()
    if any(h in ext for h in NON_CHAT_MODEL_HINTS):
        return ("Este modelo e um detector de video da NVIDIA (API gRPC/NVCF, entrada MP4), "
                "nao um modelo de chat; nao funciona via chat/completions neste proxy.")
    if any(h in ext for h in (
        "gliner", "pii", "embedding", "embed-", "rerank", "classifier", "moderation",
    )):
        return ("Este modelo e de classificacao, embeddings ou extracao de entidades, "
                "nao um modelo de chat; nao funciona via chat/completions neste gateway.")
    pricing = model.get("pricing_metadata") or {}
    if isinstance(pricing, str):
        pricing = db.json_load(pricing, {})
    if isinstance(pricing, dict) and (
        "speech_input_character_cost" in pricing
        or "transcription_duration_cost_per_second" in pricing
    ):
        return ("Este modelo e de audio/voz (geracao de fala ou transcricao), nao de chat; "
                "use a API de audio do fornecedor.")
    if any(h in ext for h in (
        "fish-audio/", "whisper", "transcribe-", "tts-", "/tts", "speech-", "text-to-speech",
    )):
        return ("Este modelo e de audio/voz (geracao de fala ou transcricao), nao de chat; "
                "use a API de audio do fornecedor.")
    return ""


_FREE_MARKER_RE = re.compile(r"(?:^|[:/\-\s(\[])free(?:$|[:/\-\s)\]])", re.IGNORECASE)


def is_free_model(model: dict) -> bool:
    """Identifica se o modelo e gratuito (local, marcador :free/-free/(free), preco 0 ou NIM)."""
    pid = (model.get("provider_id") or "").lower()
    ptype = (model.get("provider_type") or "").lower()
    if ptype == "local" or pid in ("ollama", "nvidia"):
        return True
    ext = str(model.get("external_model_id") or "")
    name = str(model.get("display_name") or "")
    if _FREE_MARKER_RE.search(ext) or _FREE_MARKER_RE.search(name):
        return True
    pricing = model.get("pricing_metadata")
    if isinstance(pricing, str):
        pricing = db.json_load(pricing, {})
    if isinstance(pricing, dict) and pricing:
        price_vals = []
        for k in ("prompt", "completion", "input", "output"):
            if k in pricing and pricing[k] not in (None, ""):
                try:
                    price_vals.append(float(pricing[k]))
                except (TypeError, ValueError):
                    pass
        if price_vals and all(v == 0.0 for v in price_vals):
            return True
    return False


def classify_error(status: int | None, body_text: str = "") -> tuple[str, str]:
    """Classifica erro HTTP/fornecedor em estado interno + mensagem segura."""
    if status is None:
        low = (body_text or "").lower()
        if "tempo esgotado" in low or "timed out" in low:
            return STATE_TIMEOUT, "Tempo esgotado"
        return STATE_NETWORK, "Falha de rede"
    low = (body_text or "").lower()
    quota_words = (
        "quota", "credit", "insufficient", "balance", "budget", "cota", "saldo",
        "billing", "recharge", "payment", "exhausted", "depleted",
        "usage limit", "limit exceeded", "plan limit",
    )
    if status == 400:
        if any(w in low for w in quota_words):
            return STATE_QUOTA, "Cota/credito insuficiente (HTTP 400)"
        if ("not supported by any provider" in low or "model_not_supported" in low or
                "is not supported by any provider you have enabled" in low):
            return STATE_MODEL_NOT_SUPPORTED, "Modelo nao suportado pelos provedores habilitados no fornecedor"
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
        if ("to use free ai gateway credit" in low
                or ("add a credit card" in low and ("ai-gateway" in low or "vercel" in low))):
            return STATE_ACCOUNT_SETUP, ("Cartao necessario no Vercel AI Gateway para liberar o credito "
                                         "gratuito (inclui modelos free); adicione um cartao no painel da Vercel")
        if any(w in low for w in quota_words):
            return STATE_QUOTA, "Cota/credito insuficiente (HTTP 403)"
        return STATE_MODEL_NO_ACCESS, "Acesso negado ao modelo/recurso (HTTP 403)"
    if status == 404:
        return STATE_MODEL_UNAVAILABLE, "Modelo ou endpoint nao encontrado (HTTP 404)"
    if status == 410:
        return STATE_MODEL_UNAVAILABLE, "Modelo descontinuado no fornecedor (HTTP 410)"
    if status == 408:
        return STATE_TIMEOUT, "Tempo esgotado no servidor (HTTP 408)"
    if status in (413, 422):
        return STATE_CONFIG_ERROR, "Payload invalido ou grande demais (HTTP %s)" % status
    if status == 429:
        if any(w in low for w in ("daily", "diaria", "quota", "cota", "credit", "saldo")):
            return STATE_QUOTA, "Limite/cota atingido (HTTP 429)"
        return STATE_RATE_LIMITED, "Limite temporario de requisicoes (HTTP 429)"
    if status in (500, 502, 503, 504):
        if "maintenance" in low or "model_maintenance" in low or "manutencao" in low:
            return STATE_MODEL_UNAVAILABLE, "Modelo em manutencao no fornecedor (HTTP %s)" % status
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
        rows = conn.execute(
            """SELECT p.*,
                      MAX(
                          COALESCE(p.updated_at, ''),
                          COALESCE(p.created_at, ''),
                          COALESCE((SELECT MAX(c.updated_at) FROM credentials c WHERE c.provider_id = p.id), '')
                      ) AS last_activity_at
               FROM providers p
               ORDER BY last_activity_at DESC, p.created_at DESC, p.builtin DESC, p.name COLLATE NOCASE"""
        ).fetchall()
        cred_counts = {
            r["provider_id"]: r["n"]
            for r in conn.execute("SELECT provider_id, COUNT(*) n FROM credentials GROUP BY provider_id").fetchall()
        }
        active_cred_provs = {
            r["provider_id"]
            for r in conn.execute("SELECT DISTINCT provider_id FROM credentials WHERE enabled=1").fetchall()
        }
        model_counts = {
            r["provider_id"]: (r["total"], r["active"])
            for r in conn.execute(
                """SELECT provider_id,
                          COUNT(*) AS total,
                          SUM(CASE WHEN enabled=1 AND availability_status='available' THEN 1 ELSE 0 END) AS active
                   FROM models GROUP BY provider_id"""
            ).fetchall()
        }
        result = []
        for r in rows:
            d = db.row_to_dict(r)
            d["default_headers"] = db.json_load(d.get("default_headers"), {})
            d["default_payload"] = db.json_load(d.get("default_payload"), {})
            d["credential_count"] = int(cred_counts.get(d["id"], 0))
            mc = model_counts.get(d["id"], (0, 0))
            d["model_count"] = int(mc[0] or 0)
            d["active_model_count"] = int(mc[1] or 0)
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


def next_credential_priority(provider_id: str) -> int:
    """Retorna a proxima prioridade sequencial automatica (1, 2, 3...) do fornecedor."""
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT COALESCE(MAX(priority), 0) AS m FROM credentials WHERE provider_id=?",
            (provider_id,),
        ).fetchone()
        return int(row["m"] or 0) + 1
    finally:
        conn.close()


def deduplicate_credentials(
    provider_id: str | None = None,
    keep_id: str | None = None,
    touch_provider: bool = False,
) -> int:
    """Remove tokens duplicados dentro do mesmo fornecedor (comparacao segura em memoria).

    Se `keep_id` for informado, preserva esse registro no grupo duplicado (herdando a menor
    prioridade do grupo quando conveniente) e remove as demais duplicidades.
    No inicio/reinicio do sistema (`keep_id=None`), preserva a credencial ativa/valida de menor prioridade.
    """
    conn = db.connect()
    try:
        if provider_id:
            rows = conn.execute(
                "SELECT * FROM credentials WHERE provider_id=? ORDER BY priority ASC, created_at ASC, id ASC",
                (provider_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM credentials ORDER BY provider_id ASC, priority ASC, created_at ASC, id ASC"
            ).fetchall()
        groups: dict[tuple[str, str], list[dict]] = {}
        for r in rows:
            d = db.row_to_dict(r)
            try:
                plain = security.unprotect(d.get("secret") or "").strip()
            except Exception:
                continue
            if not plain:
                continue
            groups.setdefault((d["provider_id"], plain), []).append(d)

        delete_ids: list[str] = []
        touched_provs: set[str] = set()
        for (pid, _plain), items in groups.items():
            if len(items) < 2:
                continue
            keeper = None
            if keep_id:
                keeper = next((x for x in items if x["id"] == keep_id), None)
            if keeper is None:
                # Prefere ativa > valida > menor prioridade > mais antiga
                items_sorted = sorted(
                    items,
                    key=lambda x: (
                        0 if int(x.get("enabled") or 0) else 1,
                        0 if x.get("status") == STATE_VALID else 1,
                        int(x.get("priority") or 0),
                        x.get("created_at") or "",
                        x["id"],
                    ),
                )
                keeper = items_sorted[0]
            else:
                # Se o usuario reinseriu um token que ja tinha prioridade menor (melhor), preserva a menor prioridade
                min_prio = min(int(x.get("priority") or 1) for x in items)
                if min_prio < int(keeper.get("priority") or 1):
                    conn.execute("UPDATE credentials SET priority=? WHERE id=?", (min_prio, keeper["id"]))
            for item in items:
                if item["id"] != keeper["id"]:
                    delete_ids.append(item["id"])
            touched_provs.add(pid)

        if not delete_ids:
            return 0
        placeholders = ",".join("?" for _ in delete_ids)
        cur = conn.execute("DELETE FROM credentials WHERE id IN (%s)" % placeholders, delete_ids)
        if touch_provider:
            ts = db.now_iso()
            for pid in touched_provs:
                _touch_provider(conn, pid, ts)
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def add_credential(provider_id: str, label: str, token: str, priority: int | None = None, origin: str = "ui") -> dict:
    token = (token or "").strip()
    if not token:
        raise ValueError("Token/API key e obrigatorio")
    if not get_provider(provider_id):
        raise KeyError("Fornecedor nao encontrado")
    if priority is None or int(priority) <= 0:
        prio = next_credential_priority(provider_id)
    else:
        prio = int(priority)
    if not label or not label.strip():
        existing = list_credentials(provider_id)
        existing_labels = {c.get("label") for c in existing}
        n = len(existing) + 1
        while ("Token %d" % n) in existing_labels:
            n += 1
        label = "Token %d" % n
    cid = db.new_id("cred")
    ts = db.now_iso()
    conn = db.connect()
    try:
        conn.execute(
            """INSERT INTO credentials
            (id, provider_id, label, secret, secret_mask, priority, status, enabled, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,1,?,?)""",
            (cid, provider_id, label.strip(), security.protect(token), security.mask_secret(token),
             prio, STATE_UNTESTED, ts, ts),
        )
        _touch_provider(conn, provider_id, ts)
        _recover_models_after_credential_change(conn, provider_id, ts)
        conn.commit()
    finally:
        conn.close()
    removed = deduplicate_credentials(provider_id=provider_id, keep_id=cid, touch_provider=False)
    row = get_credential_row(cid)
    assert row is not None
    row.pop("secret", None)
    row["duplicates_removed"] = removed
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
        token_changed = bool(data.get("token"))
        if token_changed:
            token = str(data["token"]).strip()
            sets += [
                "secret=?", "secret_mask=?", "status=?", "consecutive_failures=0",
                "last_validated_at=NULL", "last_error_code=NULL", "last_error_message_safe=NULL",
                "quota_metadata='{}'", "reset_at=NULL",
            ]
            vals += [security.protect(token), security.mask_secret(token), STATE_UNTESTED]
        if not sets:
            d = db.row_to_dict(row)
            d.pop("secret", None)
            return d
        ts = db.now_iso()
        sets.append("updated_at=?")
        vals.append(ts)
        vals.append(credential_id)
        conn.execute("UPDATE credentials SET %s WHERE id=?" % ", ".join(sets), vals)
        _touch_provider(conn, row["provider_id"], ts)
        if token_changed or (data.get("enabled") is True):
            _recover_models_after_credential_change(conn, row["provider_id"], ts)
        conn.commit()
        prov_id = row["provider_id"]
    finally:
        conn.close()
    removed = 0
    if token_changed:
        removed = deduplicate_credentials(provider_id=prov_id, keep_id=credential_id, touch_provider=False)
    d = get_credential_row(credential_id)
    assert d is not None
    d.pop("secret", None)
    d["duplicates_removed"] = removed
    return d


def delete_credential(credential_id: str) -> None:
    conn = db.connect()
    try:
        row = conn.execute("SELECT provider_id FROM credentials WHERE id=?", (credential_id,)).fetchone()
        if not row:
            raise KeyError("Credencial nao encontrada")
        conn.execute("DELETE FROM credentials WHERE id=?", (credential_id,))
        _touch_provider(conn, row["provider_id"])
        conn.commit()
    finally:
        conn.close()


def pick_credential(provider_id: str, prefer_healthy: bool = True, allow_hard_bad: bool = False) -> dict | None:
    """Escolhe credencial ativa pelo motor de direcionamento de tokens (baseado no fornecedor).

    So considera credenciais com segredo decifravel e nao vazio. Promove
    automaticamente tokens cujo cooldown/reset ja venceu e nunca devolve tokens
    expirados/esgotados em chamadas normais (salvo com allow_hard_bad=True).
    """
    from . import token_router
    return token_router.pick_active_credential(
        provider_id,
        prefer_healthy=prefer_healthy,
        allow_hard_bad=allow_hard_bad,
    )


def _credential_secret_is_valid(credential: dict) -> bool:
    """Verifica se uma linha de credencial tem segredo decifravel e nao vazio."""
    secret = credential.get("secret") or ""
    try:
        plain = security.unprotect(secret).strip()
    except Exception:
        return False
    return bool(plain)


def _conn_has_access_token(conn, provider_id: str, auth_type: str | None = None) -> bool:
    """Versao interna: usa a conexao ja aberta e o auth_type informado (sem nova consulta a providers)."""
    if not provider_id:
        return False
    if (auth_type or "bearer").lower() == "none":
        return True
    try:
        cur = conn.cursor()
        rows = cur.execute(
            "SELECT secret FROM credentials WHERE provider_id=? AND enabled=1 ORDER BY priority ASC, created_at ASC",
            (provider_id,),
        ).fetchall()
        for r in rows:
            if _credential_secret_is_valid(db.row_to_dict(r)):
                return True
        return False
    except TypeError:
        # Conexao simulada em testes antigos (mock sem linhas reais): nao bloqueia.
        return True


def has_access_token(provider_id: str, conn=None) -> bool:
    """Retorna True apenas se o fornecedor tem uma credencial ativa, decifravel e com segredo nao vazio.

    auth_type='none' (fornecedores locais como Ollama) nao precisa de token e retorna True.
    """
    if not provider_id:
        return False
    own_conn = conn is None
    if own_conn:
        conn = db.connect()
    try:
        try:
            provider = get_provider(provider_id)
        except Exception:
            provider = None
        auth_type = (provider or {}).get("auth_type") or "bearer"
        return _conn_has_access_token(conn, provider_id, auth_type)
    finally:
        if own_conn:
            conn.close()


def _update_credential_result(credential_id: str, status: str, code: str = "", message: str = "",
                              quota: dict | None = None, reset_at: str | None = None) -> None:
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM credentials WHERE id=?", (credential_id,)).fetchone()
        if not row:
            return
        now = db.now_iso()
        fails = 0 if status == STATE_VALID else int(row["consecutive_failures"] or 0) + 1
        if status == STATE_VALID:
            qmeta = db.json_load(row["quota_metadata"], {})
            if not isinstance(qmeta, dict):
                qmeta = {}
            qmeta.pop("token_router", None)
            if isinstance(quota, dict):
                qmeta.update(quota)
            conn.execute(
                """UPDATE credentials SET status=?, last_validated_at=?, last_used_at=?, last_error_code=?,
                   last_error_message_safe=?, quota_metadata=?, reset_at=NULL,
                   consecutive_failures=0, updated_at=? WHERE id=?""",
                (status, now, now, code or None, message or None,
                 json.dumps(qmeta, ensure_ascii=False), now, credential_id),
            )
        else:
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


def _chat_probe(provider: dict, secret: str | None) -> tuple[int, str] | None:
    """Confirma que o token realmente atende chamadas de chat, nao apenas GET /models.

    Contas sem saldo respondem 200 na listagem de modelos e 403 'Insufficient
    balance' no chat. Sem essa sondagem o painel marca a credencial como valida
    e distribui modelos que falham em todos os agentes.
    """
    conn = db.connect()
    try:
        rows = conn.execute(
            """SELECT * FROM models
               WHERE provider_id=? AND enabled=1 AND COALESCE(availability_status,'available')!='unavailable'
               ORDER BY CASE WHEN test_status='ok' THEN 0 ELSE 1 END, show_in_antigravity DESC, last_verified_at DESC
               LIMIT 25""",
            (provider["id"],),
        ).fetchall()
    finally:
        conn.close()
    # Modelos nao compativeis com chat (ex.: classificador PII, embedding) ou
    # descontinuados podem travar/retornar 404 e gerar falso 'timeout' ou
    # 'invalido' para uma credencial que funciona em outros modelos.
    candidates: list[str] = []
    for r in rows:
        m = db.row_to_dict(r)
        if chat_incompatibility_reason(m):
            continue
        model_id = str(m.get("external_model_id") or "").strip()
        if model_id and model_id not in candidates:
            candidates.append(model_id)
        if len(candidates) >= 6:
            break
    if not candidates:
        return None
    base = (provider.get("base_url") or "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        return None
    suffix = "/messages" if (provider.get("api_format") or "openai").lower() == "anthropic" else "/chat/completions"
    url = base + suffix
    headers = _provider_headers(provider, secret, extra={"Content-Type": "application/json"})
    last_problem = (504, "Nenhum modelo de chat respondeu na sondagem.")
    for model_id in candidates:
        body = {"model": model_id, "max_tokens": 1, "messages": [{"role": "user", "content": "ok"}]}
        try:
            status, payload, _ = http_request("POST", url, headers=headers, body=json.dumps(body).encode("utf-8"), timeout=12)
            if 200 <= int(status) < 300:
                return 200, ""
            text = json.dumps(payload)[:1000] if payload else ""
            # Erros de autenticacao ou cota valem para a credencial inteira.
            if int(status) in (401, 402, 403, 429):
                return int(status), text
            last_problem = (int(status), text)
        except HttpError as exc:
            if exc.status in (401, 402, 403, 429):
                return exc.status, exc.body[:1000]
            last_problem = (exc.status, exc.body[:1000])
        except (TimeoutError, ConnectionError, OSError) as exc:
            last_problem = (504 if isinstance(exc, TimeoutError) else 502, str(exc))
    return last_problem


def validate_credential(credential_id: str, notify_problem: bool = True, chat_probe: bool = True) -> dict:
    """Valida a credencial com chamada leve e atualiza o estado e janela de reset."""
    from . import token_router
    row = get_credential_row(credential_id)
    if not row:
        raise KeyError("Credencial nao encontrada")
    provider = get_provider(row["provider_id"])
    if not provider:
        raise KeyError("Fornecedor nao encontrado")
    status_code = None
    body_text = ""
    resp_headers: dict[str, str] = {}
    result: dict[str, Any] = {"credential_id": credential_id, "provider_id": provider["id"], "status": STATE_UNTESTED}
    try:
        secret = security.unprotect(row["secret"])
        if provider["id"] == "ollama" or (provider.get("auth_type") or "").lower() == "none":
            url = provider.get("models_url") or "http://127.0.0.1:11434/api/tags"
            headers = _provider_headers(provider, None)
            status_code, payload, resp_headers = http_request("GET", url, headers=headers, timeout=20)
        else:
            url = _validation_url(provider)
            headers = _provider_headers(provider, secret)
            status_code, payload, resp_headers = http_request("GET", url, headers=headers, timeout=25)
        if 200 <= int(status_code) < 300:
            state = STATE_VALID
            msg = "Credencial valida"
            if chat_probe and provider["id"] != "ollama" and (provider.get("auth_type") or "").lower() != "none":
                probe = _chat_probe(provider, secret)
                if probe is not None:
                    probe_status, probe_body = probe
                    status_code = probe_status
                    body_text = probe_body
                    if 200 <= int(probe_status) < 300:
                        msg = "Credencial valida (chat confirmado)"
                    else:
                        state, msg = classify_error(int(probe_status), probe_body)
        else:
            body_text = json.dumps(payload)[:1000] if payload else ""
            state, msg = classify_error(int(status_code), body_text)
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
        elif state == STATE_VALID:
            _update_credential_result(credential_id, state, "ok", msg)
        else:
            exp = token_router.calculate_expiration(
                provider["id"], state, http_status=status_code, headers=resp_headers,
                error_body=body_text, consecutive_failures=int(row.get("consecutive_failures") or 0),
                provider_row=provider,
            )
            token_router._update_credential_with_expiration(credential_id, state, status_code, msg, exp)
            result["reset_at"] = exp.get("reset_at")
            result["cooldown_seconds"] = exp.get("cooldown_seconds")
        if state == STATE_VALID:
            conn = db.connect()
            try:
                _recover_models_after_credential_change(conn, provider["id"])
                conn.commit()
            finally:
                conn.close()
    except HttpError as exc:
        state, msg = classify_error(exc.status, exc.body)
        detail = extract_error_detail(getattr(exc, "payload", None), exc.body)
        if detail:
            msg = "%s: %s" % (msg, detail)
        result.update({"status": state, "message": msg, "http_status": exc.status})
        exp = token_router.calculate_expiration(
            provider["id"], state, http_status=exc.status, headers=getattr(exc, "headers", None),
            error_body=exc.body, consecutive_failures=int(row.get("consecutive_failures") or 0),
            provider_row=provider,
        )
        token_router._update_credential_with_expiration(credential_id, state, exc.status, msg, exp)
        result["reset_at"] = exp.get("reset_at")
        result["cooldown_seconds"] = exp.get("cooldown_seconds")
    except TimeoutError as exc:
        result.update({"status": STATE_TIMEOUT, "message": str(exc)})
        exp = token_router.calculate_expiration(
            provider["id"], STATE_TIMEOUT, error_body=str(exc),
            consecutive_failures=int(row.get("consecutive_failures") or 0), provider_row=provider,
        )
        token_router._update_credential_with_expiration(credential_id, STATE_TIMEOUT, None, str(exc), exp)
    except (ConnectionError, OSError) as exc:
        result.update({"status": STATE_NETWORK, "message": str(exc)})
        exp = token_router.calculate_expiration(
            provider["id"], STATE_NETWORK, error_body=str(exc),
            consecutive_failures=int(row.get("consecutive_failures") or 0), provider_row=provider,
        )
        token_router._update_credential_with_expiration(credential_id, STATE_NETWORK, None, str(exc), exp)
    except Exception as exc:  # nunca deixa escapar segredo; mensagem generica
        result.update({"status": STATE_UNKNOWN, "message": "Erro ao validar credencial (%s)" % type(exc).__name__})
        _update_credential_result(credential_id, STATE_UNKNOWN, "unknown", result["message"])

    state = result["status"]
    if state in ACTION_STATES and notify_problem:
        notifications.notify(
            title="%s: credencial '%s' exige acao" % (provider["name"], row["label"]),
            message_safe="%s (token %s). %s" % (provider["name"], row["secret_mask"] or security.mask_secret(""), result["message"]),
            severity="warning",
            provider_id=provider["id"],
            credential_id=credential_id,
            action_required=True,
        )
    return result


def validate_problematic_credentials() -> dict:
    """Revalida todas as credenciais com estado de erro/problema."""
    conn = db.connect()
    try:
        rows = conn.execute(
            """SELECT id FROM credentials
               WHERE LOWER(COALESCE(status, '')) NOT IN ('valid', 'untested', '')
               ORDER BY provider_id, priority ASC"""
        ).fetchall()
    finally:
        conn.close()
    checked = 0
    recovered = 0
    still_bad = 0
    results = []
    for r in rows:
        res = validate_credential(r["id"])
        checked += 1
        if res.get("status") == STATE_VALID:
            recovered += 1
        else:
            still_bad += 1
        results.append(res)
    return {"ok": True, "checked": checked, "recovered": recovered, "still_bad": still_bad, "results": results}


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

    # Coleta credenciais ativas ordenadas pelo motor de direcionamento de tokens
    from . import token_router
    creds = token_router.ordered_credentials_for_routing(provider_id, include_cooldown_fallback=True)
    if not creds:
        conn = db.connect()
        try:
            cred_rows = conn.execute(
                "SELECT * FROM credentials WHERE provider_id=? AND enabled=1 ORDER BY priority ASC, created_at ASC",
                (provider_id,),
            ).fetchall()
        finally:
            conn.close()
        creds = [db.row_to_dict(r) for r in cred_rows if _credential_secret_is_valid(db.row_to_dict(r))]

    fetched = None
    if not ((provider.get("models_url") or "").strip() or (provider.get("base_url") or "").strip()):
        status = "error"
        error_safe = "Fornecedor sem URL base/endpoint de modelos configurado"
    else:
        candidates: list[dict | None] = creds[:6] if creds else [None]
        tried_sync_ids: set[str] = set()
        for cand in candidates:
            if cand and cand.get("id"):
                tried_sync_ids.add(str(cand["id"]))
            secret = None
            if cand and cand.get("secret"):
                try:
                    secret = security.unprotect(cand["secret"])
                except Exception:
                    secret = None
            try:
                fetched = fetch_provider_models(provider, secret)
                status = "ok"
                error_safe = None
                break
            except HttpError as exc:
                state, msg = classify_error(exc.status, exc.body)
                detail = extract_error_detail(getattr(exc, "payload", None), exc.body)
                if detail:
                    msg = "%s: %s" % (msg, detail)
                if cand and cand.get("id") and state in (STATE_INVALID_TOKEN, STATE_EXPIRED, STATE_QUOTA, STATE_RATE_LIMITED):
                    token_router.record_token_failure_and_migrate(
                        provider_id=provider_id,
                        credential=cand,
                        state=state,
                        http_status=exc.status,
                        headers=getattr(exc, "headers", None),
                        error_body=exc.body,
                        message=msg,
                        exclude_ids=tried_sync_ids,
                    )
                status = "error"
                error_safe = "%s: %s" % (state, msg)
                fetched = None
                if exc.status not in (401, 403, 429):
                    break
            except TimeoutError as exc:
                status = "error"
                error_safe = "timeout: %s" % exc
                fetched = None
                break
            except (ConnectionError, OSError) as exc:
                status = "error"
                error_safe = "network: %s" % exc
                fetched = None
                break
            except Exception as exc:
                status = "error"
                error_safe = "erro ao consultar catalogo (%s)" % type(exc).__name__
                fetched = None
                break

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
                        # teste reprovado por falha do proprio modelo continua indisponivel ate novo teste passar
                        failed_test = (int(cur.get("tested") or 0) == 0 and
                                       (cur.get("test_status") or "") in MODEL_FAILURE_STATES)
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
                if origin not in ("sync_all", "agendada"):
                    conn.execute(
                        "UPDATE providers SET last_sync_at=?, sync_status=?, updated_at=? WHERE id=?",
                        (ts, "ok", ts, provider_id),
                    )
                else:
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
        provs = conn.execute(
            """SELECT id, name FROM providers p
               WHERE p.enabled=1 AND p.sync_enabled=1
                 AND (LOWER(COALESCE(p.auth_type,'bearer'))='none'
                      OR EXISTS (SELECT 1 FROM credentials c
                                 WHERE c.provider_id=p.id AND c.enabled=1
                                   AND COALESCE(c.secret,'')<>''))"""
        ).fetchall()
    finally:
        conn.close()
    sync_origin = origin if origin == "agendada" else "sync_all"
    for p in provs:
        try:
            results.append(sync_provider(p["id"], origin=sync_origin))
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
def list_models(filters: dict | None = None, include_tokenless: bool = False) -> list[dict]:
    """Lista modelos. Por padrao exclui fornecedores sem token ativo (exceto auth_type='none').

    include_tokenless=True e usado internamente pela aba Antigravity, que precisa mostrar tambem os
    modelos bloqueados (badge "sem token — fora da lista").
    """
    filters = filters or {}
    conn = db.connect()
    try:
        rows = conn.execute(
            """SELECT m.*, p.name AS provider_name, p.provider_type AS provider_type, p.base_url AS provider_base_url,
                      p.api_format AS api_format, p.auth_type AS provider_auth_type, p.enabled AS provider_enabled
               FROM models m JOIN providers p ON p.id = m.provider_id
               ORDER BY p.name COLLATE NOCASE, m.display_name COLLATE NOCASE"""
        ).fetchall()
        active_cred_provs = {
            r["id"]
            for r in conn.execute("SELECT id, auth_type FROM providers").fetchall()
            if _conn_has_access_token(conn, r["id"], r["auth_type"])
        }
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
        d["is_free"] = is_free_model(d)
        d["show_in_antigravity"] = bool(d.get("show_in_antigravity"))
        d["chat_compatible"] = not bool(chat_incompatibility_reason(d))
        has_cred = d["provider_id"] in active_cred_provs
        d["provider_has_credential"] = has_cred
        d["provider_has_access_token"] = has_cred
        d["blocked_reason"] = None if has_cred else STATE_NO_TOKEN
        d["catalog_availability_status"] = d.get("availability_status") or "available"
        if not include_tokenless and not has_cred:
            continue
        # Nao forca indisponibilidade antes da primeira checagem: modelos que funcionam sem token
        # podem existir e continuar ativos; apos a checagem sem token falhar (test_status='sem_token'),
        # ficam marcados como unavailable com motivo 'sem_token'.
        if d.get("test_status") == STATE_NO_TOKEN and d.get("availability_status") == "unavailable":
            d["unavailable_reason"] = "sem_token"
        else:
            d["unavailable_reason"] = ""
        if q:
            hay = _norm(" ".join([d.get("display_name", ""), d.get("external_model_id", ""),
                                  d.get("provider_name", ""), d.get("description", ""),
                                  " ".join(d["capabilities"]),
                                  "sem token" if not has_cred else "com token"]))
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


def anthropic_route_map() -> dict[str, str]:
    """Mapa de nomes Anthropic (usados pelo app Claude) para modelos reais do gateway."""
    try:
        data = json.loads(db.get_setting("anthropic_route_map", "{}") or "{}")
        return {str(k): str(v) for k, v in data.items() if str(k) and str(v)} if isinstance(data, dict) else {}
    except Exception:
        return {}


def resolve_gateway_model(model_ref: str) -> dict | None:
    """Resolve um modelo para o gateway OpenAI unificado (/v1) por external_model_id ou id interno."""
    ref = (model_ref or "").strip()
    if not ref:
        return None
    mapped = anthropic_route_map().get(ref)
    if mapped:
        ref = mapped
    # Alias gerado para o Claude Code Gateway Discovery: claude/<modelo real>
    elif ref.lower().startswith("claude/"):
        inner = ref[7:].strip()
        if inner:
            ref = inner
    elif ref.lower().startswith("claude-"):
        preferred = (db.get_setting("anthropic_default_model", DEFAULT_ANTHROPIC_MODEL) or "").strip()
        if preferred and preferred.lower() != ref.lower() and not preferred.lower().startswith("claude-"):
            ref = preferred
    conn = db.connect()
    try:
        def _lookup(value: str):
            return conn.execute(
                """SELECT m.id, m.provider_id, m.external_model_id, m.display_name, m.capabilities,
                          m.pricing_metadata, p.name AS provider_name, p.auth_type AS provider_auth_type
                   FROM models m JOIN providers p ON p.id=m.provider_id
                   WHERE (m.external_model_id=? OR m.id=?)
                     AND m.enabled=1 AND COALESCE(m.availability_status,'available')!='unavailable'
                     AND p.enabled=1
                     AND (LOWER(COALESCE(p.auth_type,'bearer'))='none'
                          OR EXISTS (SELECT 1 FROM credentials c WHERE c.provider_id=p.id AND c.enabled=1 AND COALESCE(c.secret,'')<>''))
                   ORDER BY CASE WHEN LOWER(COALESCE(p.auth_type,'bearer'))='none'
                                 THEN 0 ELSE 1 END, m.updated_at DESC
                   LIMIT 1""",
                (value, value),
            ).fetchone()

        def _usable(row) -> bool:
            if not row:
                return False
            dd = db.row_to_dict(row)
            return _conn_has_access_token(conn, dd.get("provider_id"), dd.get("provider_auth_type"))

        row = _lookup(ref)
        thinking_disabled = False
        if row is not None and not _usable(row):
            row = None
        if row is None and ref.endswith(THINKING_DISABLED_SUFFIX):
            cand = _lookup(ref[:-len(THINKING_DISABLED_SUFFIX)])
            if cand is not None and _usable(cand):
                row = cand
                thinking_disabled = True
        if not row:
            return None
        d = db.row_to_dict(row)
        if chat_incompatibility_reason(d):
            return None
        if thinking_disabled:
            d["thinking_disabled"] = True
        return d
    finally:
        conn.close()


def list_gateway_models() -> list[dict]:
    """Lista modelos utilizaveis no gateway OpenAI unificado."""
    conn = db.connect()
    try:
        rows = conn.execute(
            """SELECT m.id, m.provider_id, m.external_model_id, m.display_name, m.capabilities,
                      m.pricing_metadata, m.context_window, m.output_limit, m.updated_at, p.name AS provider_name,
                      p.auth_type AS provider_auth_type
               FROM models m JOIN providers p ON p.id=m.provider_id
               WHERE m.enabled=1 AND COALESCE(m.availability_status,'available')!='unavailable'
                 AND p.enabled=1
                 AND (LOWER(COALESCE(p.auth_type,'bearer'))='none'
                      OR EXISTS (SELECT 1 FROM credentials c WHERE c.provider_id=p.id AND c.enabled=1 AND COALESCE(c.secret,'')<>''))
               ORDER BY p.id, m.external_model_id"""
        ).fetchall()
        token_ok: dict[str, bool] = {}
        out = []
        for r in rows:
            d = db.row_to_dict(r)
            pid = d["provider_id"]
            if pid not in token_ok:
                token_ok[pid] = _conn_has_access_token(conn, pid, d.get("provider_auth_type"))
            if not token_ok[pid]:
                continue
            d["capabilities"] = db.json_load(d.get("capabilities"), [])
            d["pricing_metadata"] = db.json_load(d.get("pricing_metadata"), {})
            if chat_incompatibility_reason(d):
                continue
            d.pop("provider_auth_type", None)
            out.append(d)
        return out
    finally:
        conn.close()


def list_anthropic_gateway_models() -> list[dict]:
    """Catalogo no formato exigido pelo Claude Code Gateway Discovery (/v1/models?limit=1000).

    O Claude descarta qualquer modelo cujo ID nao contenha 'claude' ou 'anthropic'.
    Expomos aliases 'claude/<modelo real>' rotulados com o fornecedor real, que o
    gateway resolve de volta ao modelo correspondente em resolve_gateway_model.
    """
    out: list[dict] = []
    seen: set[str] = set()
    for m in list_gateway_models():
        ext = m.get("external_model_id") or ""
        if not ext or ext in seen:
            continue
        seen.add(ext)
        provider = m.get("provider_name") or m.get("provider_id") or ""
        display = m.get("display_name") or ext
        out.append({
            "id": "claude/" + ext,
            "display_name": ("%s - %s" % (provider, display)) if provider else display,
            "description": "Fornecedor: %s | Modelo: %s" % (provider, ext),
        })
    return out


def get_model(model_id: str) -> dict | None:
    conn = db.connect()
    try:
        row = conn.execute(
            """SELECT m.*, p.name AS provider_name, p.provider_type AS provider_type,
                      p.base_url AS provider_base_url, p.models_url AS provider_models_url,
                      p.api_format AS provider_api_format, p.auth_type AS provider_auth_type
               FROM models m JOIN providers p ON p.id=m.provider_id WHERE m.id=?""",
            (model_id,),
        ).fetchone()
        if not row:
            return None
        d = db.row_to_dict(row)
        d["capabilities"] = db.json_load(d.get("capabilities"), [])
        d["pricing_metadata"] = db.json_load(d.get("pricing_metadata"), {})
        d["source_metadata"] = db.json_load(d.get("source_metadata"), {})
        d["is_free"] = is_free_model(d)
        d["show_in_antigravity"] = bool(d.get("show_in_antigravity"))
        d["chat_compatible"] = not bool(chat_incompatibility_reason(d))
        # credenciais associadas (mascaradas)
        d["credentials"] = list_credentials(d["provider_id"])
        has_cred = _conn_has_access_token(conn, d["provider_id"], d.get("provider_auth_type"))
        d["provider_has_credential"] = has_cred
        d["provider_has_access_token"] = has_cred
        d["blocked_reason"] = None if has_cred else STATE_NO_TOKEN
        d["catalog_availability_status"] = d.get("availability_status") or "available"
        if d.get("test_status") == STATE_NO_TOKEN and d.get("availability_status") == "unavailable":
            d["unavailable_reason"] = "sem_token"
        else:
            d["unavailable_reason"] = ""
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
        for k in ("display_name", "description", "enabled", "tested", "test_status", "show_in_antigravity"):
            if k in data:
                v = data[k]
                if k in ("enabled", "tested", "show_in_antigravity"):
                    v = 1 if v else 0
                sets.append("%s=?" % k)
                vals.append(v)
        if not sets:
            return db.row_to_dict(row)
        ts = db.now_iso()
        sets.append("updated_at=?")
        vals.append(ts)
        vals.append(model_id)
        conn.execute("UPDATE models SET %s WHERE id=?" % ", ".join(sets), vals)
        _touch_provider(conn, row["provider_id"], ts)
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
            ts = db.now_iso()
            conn.execute("UPDATE models SET updated_at=? WHERE id=?", (ts, mid))
            _touch_provider(conn, provider_id, ts)
            conn.commit()
            return db.row_to_dict(conn.execute("SELECT * FROM models WHERE id=?", (mid,)).fetchone())
        mid = db.new_id("mdl")
        ts = db.now_iso()
        caps = data.get("capabilities") or _infer_capabilities(ext)
        conn.execute(
            """INSERT INTO models (id, provider_id, external_model_id, display_name, description, capabilities,
               context_window, output_limit, availability_status, source_metadata, first_seen_at, last_seen_at,
               enabled, show_in_antigravity, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,'available',?,?,?,?,?,?,?)""",
            (mid, provider_id, ext, data.get("display_name") or ext, data.get("description") or "",
             json.dumps(caps), data.get("context_window") or None, data.get("output_limit") or None,
             json.dumps({"manual": True}), ts, ts, 1 if data.get("enabled", True) else 0,
             1 if data.get("show_in_antigravity", True) else 0, ts, ts),
        )
        _touch_provider(conn, provider_id, ts)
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
        _touch_provider(conn, row["provider_id"])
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
        ts = db.now_iso()
        sets += ["version=version+1", "custom_config=1", "updated_at=?"]
        vals.append(ts)
        vals.append(model_id)
        conn.execute("UPDATE model_configurations SET %s WHERE model_id=?" % ", ".join(sets), vals)
        mrow = conn.execute("SELECT provider_id FROM models WHERE id=?", (model_id,)).fetchone()
        if mrow:
            _touch_provider(conn, mrow["provider_id"], ts)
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
        ts = db.now_iso()
        conn.execute(
            """UPDATE model_configurations SET credential_policy='auto', invoke_url='', stream=0,
               payload='{}', headers='{}', timeout=1800000, connect_timeout=30, read_timeout=1800,
               token_limits='{}', advanced_parameters='{}', state='enabled', enabled=1,
               custom_config=0, version=version+1, updated_at=? WHERE model_id=?""",
            (ts, model_id),
        )
        mrow = conn.execute("SELECT provider_id FROM models WHERE id=?", (model_id,)).fetchone()
        if mrow:
            _touch_provider(conn, mrow["provider_id"], ts)
        conn.commit()
    finally:
        conn.close()
    m = get_model(model_id)
    assert m is not None
    return m["config"]


# ---------------------------------------------------------------------------
# Curadoria de modelos exibidos no Antigravity IDE (custom_models.json)
# ---------------------------------------------------------------------------
AUTO_RECOMMENDED_ANTIGRAVITY = (
    ("nvidia", "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"),
    ("nvidia", "nvidia/nemotron-3.5-lightning-30b-a3b"),
    ("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b"),
    ("nvidia", "poolside/laguna-xs-2.1"),
    ("nvidia", "qwen/qwen4-35b-a3b"),
    ("nvidia", "thinkingmachines/inkling-2-mini"),
    ("nvidia", "thinkingmachines/inkling-2-small"),
    ("tokenrouter", "deepseek/deepseek-v4.1-flash-1214-free"),
    ("ollama", "dolphin3:8b"),
)


def ensure_thinking_variants() -> int:
    """Garante a duplicata thinking=disabled do DeepSeek free (original thinking=enabled mantem o nome)."""
    real = "deepseek/deepseek-v4.1-flash-1214-free"
    alias = real + "--thinking-disabled"
    conn = db.connect()
    try:
        orig = conn.execute(
            "SELECT id FROM models WHERE provider_id='tokenrouter' AND external_model_id=?", (real,)
        ).fetchone()
        if not orig:
            return 0
        created = 0
        dup = conn.execute(
            "SELECT id FROM models WHERE provider_id='tokenrouter' AND external_model_id=?", (alias,)
        ).fetchone()
        ts = db.now_iso()
        if not dup:
            mid = db.new_id("mdl")
            conn.execute(
                """INSERT INTO models (id, provider_id, external_model_id, display_name, description, capabilities,
                   context_window, output_limit, availability_status, source_metadata, first_seen_at, last_seen_at,
                   enabled, show_in_antigravity, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (mid, "tokenrouter", alias, real + " (thinking=disabled)",
                 "DeepSeek V4.1 Flash 1214 Free com thinking desabilitado (respostas mais rapidas).",
                 json.dumps(["text"]), 1048576, 65536, "available", json.dumps({"manual": True}), ts, ts, 1, 1, ts, ts),
            )
            conn.execute(
                """INSERT INTO model_configurations (id, model_id, model_parameter, payload, timeout, updated_at)
                   VALUES (?,?,?,?,?,?)""",
                (db.new_id("cfg"), mid, real, json.dumps({"thinking": {"type": "disabled"}}), 1800000, ts),
            )
            created = 1
        conn.commit()
        return created
    finally:
        conn.close()


def ensure_fresh_antigravity_defaults() -> dict:
    """Instalacao nova: modo curado + selecao automatica dos modelos saudaveis ate o usuario personalizar."""
    created = ensure_thinking_variants()
    conn = db.connect()
    try:
        done = get_setting_conn(conn, "antigravity_auto_defaults_done", "0") == "1"
        curated = get_setting_conn(conn, "antigravity_models_curated", "1")
        changed = 0
        if not done:
            if curated != "1":
                set_setting_conn(conn, "antigravity_models_curated", "1", "init")
                curated = "1"
            ts = db.now_iso()
            for provider_id, ext in AUTO_RECOMMENDED_ANTIGRAVITY:
                cur = conn.execute(
                    """UPDATE models SET show_in_antigravity=1, updated_at=?
                       WHERE provider_id=? AND external_model_id=? AND enabled=1
                         AND COALESCE(availability_status,'available')!='unavailable' AND show_in_antigravity=0""",
                    (ts, provider_id, ext),
                )
                changed += cur.rowcount
            cur = conn.execute(
                """UPDATE models SET show_in_antigravity=1, updated_at=?
                   WHERE provider_id='tokenrouter' AND external_model_id=? AND show_in_antigravity=0""",
                (ts, "deepseek/deepseek-v4.1-flash-1214-free--thinking-disabled"),
            )
            changed += cur.rowcount
        conn.commit()
        return {"curated": curated == "1", "selected": changed, "thinking_variants_created": created, "auto_defaults_done": done}
    finally:
        conn.close()


_ANTIGRAVITY_SYNC_CACHE: dict[str, tuple[tuple[int, int], dict]] = {}


def _antigravity_sync_cached() -> dict:
    """Reaproveita a sincronização do custom_models.json enquanto o arquivo não muda."""
    from . import proxy_manager

    dest = proxy_manager._addon_data_dir() / "custom_models.json"
    try:
        st = dest.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        sig = (0, 0)
    cached = _ANTIGRAVITY_SYNC_CACHE.get(str(dest))
    if cached and cached[0] == sig:
        return cached[1]
    res = proxy_manager.sync_antigravity_models_from_file()
    _ANTIGRAVITY_SYNC_CACHE[str(dest)] = (sig, res)
    return res


def list_antigravity_models_state() -> dict:
    """Retorna todos os modelos sincronizados com o custom_models.json real do Antigravity IDE.

    Regra: fornecedor sem token ativo (auth_type != 'none' e nenhuma credencial ativa com segredo
    decifravel) nunca tem effective_in_antigravity=True; fica com blocked_reason='sem_token'.
    """
    from . import proxy_manager

    sync_info = _antigravity_sync_cached()
    in_file_ids: set[str] = sync_info.get("file_ids") or sync_info.get("matched_ids") or set()
    display_by_id: dict[str, str] = sync_info.get("display_by_id") or {}

    models = list_models(include_tokenless=True)
    curated = db.get_setting("antigravity_models_curated", "0") == "1"
    conn = db.connect()
    try:
        enabled_provs = {
            r["id"]: dict(r)
            for r in conn.execute("SELECT id, enabled, auth_type, base_url FROM providers").fetchall()
        }
        token_by_prov = {
            pid: _conn_has_access_token(conn, pid, pinfo.get("auth_type"))
            for pid, pinfo in enabled_provs.items()
        }
    finally:
        conn.close()

    selected_count = 0
    free_count = 0
    exportable_count = 0
    in_file_count = 0
    for m in models:
        pinfo = enabled_provs.get(m["provider_id"], {})
        has_cred = bool(token_by_prov.get(m["provider_id"], False))
        prov_enabled = bool(pinfo.get("enabled", 0))
        has_url = bool((pinfo.get("base_url") or "").strip())
        m["provider_has_credential"] = has_cred
        m["provider_has_access_token"] = has_cred
        m["blocked_reason"] = None if has_cred else STATE_NO_TOKEN
        m["provider_enabled"] = prov_enabled
        m["in_antigravity_file"] = m["id"] in in_file_ids
        if m["id"] in display_by_id:
            m["antigravity_display_name"] = display_by_id[m["id"]]
        if m["in_antigravity_file"]:
            in_file_count += 1
        if not has_cred:
            m["effective_in_antigravity"] = False
        elif not curated:
            effective_in_ag = bool(
                m.get("chat_compatible") and (
                    m["in_antigravity_file"] or (
                        prov_enabled and has_url and m["provider_id"] != "ollama"
                        and m.get("enabled") and m.get("availability_status") != "unavailable"
                    )
                )
            )
            m["effective_in_antigravity"] = effective_in_ag
        else:
            m["effective_in_antigravity"] = bool(
                m.get("chat_compatible") and (m.get("show_in_antigravity") or m["in_antigravity_file"])
            )
        if m["effective_in_antigravity"]:
            selected_count += 1
            if (prov_enabled and has_cred and has_url
                    and m.get("enabled") and m.get("availability_status") != "unavailable"
                    and m.get("chat_compatible")):
                exportable_count += 1
        if m.get("is_free"):
            free_count += 1
    # Coloca primeiro os modelos que estao literalmente no custom_models.json do Antigravity
    models.sort(
        key=lambda x: (
            0 if x.get("in_antigravity_file") else 1,
            0 if x.get("effective_in_antigravity") else 1,
            (x.get("provider_name") or "").lower(),
            (x.get("display_name") or "").lower(),
        )
    )
    return {
        "curated": curated,
        "selected_count": selected_count,
        "exportable_count": exportable_count,
        "in_file_count": in_file_count,
        "addon_file_path": sync_info.get("path", ""),
        "synced_imported": int(sync_info.get("imported") or 0),
        "free_count": free_count,
        "total_count": len(models),
        "models": models,
    }


def _seed_curated_from_current(conn) -> None:
    """Ao entrar no modo curado pela primeira vez sem selecao previa, preserva modelos ja marcados."""
    db.set_setting_conn(conn, "antigravity_models_curated", "1", "ui")
    db.set_setting_conn(conn, "antigravity_auto_defaults_done", "1", "ui")


def set_antigravity_models(model_ids: list[str], show: bool) -> dict:
    """Adiciona (show=True) ou remove (show=False) modelos da listagem do Antigravity IDE.

    Ao adicionar, modelos de fornecedor sem token ativo sao rejeitados e devolvidos em `skipped`
    (a selecao original nao e alterada).
    """
    ids = [str(x).strip() for x in (model_ids or []) if str(x).strip()]
    if not ids:
        return {"ok": True, "updated": 0, "skipped": []}
    ts = db.now_iso()
    conn = db.connect()
    try:
        skipped: list[str] = []
        if show:
            ph = ",".join("?" for _ in ids)
            rows = conn.execute(
                """SELECT m.id, m.provider_id, p.auth_type AS provider_auth_type
                   FROM models m JOIN providers p ON p.id = m.provider_id
                   WHERE m.id IN (%s)""" % ph,
                ids,
            ).fetchall()
            token_cache: dict[str, bool] = {}
            allowed: list[str] = []
            for r in rows:
                pid = r["provider_id"]
                if pid not in token_cache:
                    token_cache[pid] = _conn_has_access_token(conn, pid, r["provider_auth_type"])
                if token_cache[pid]:
                    allowed.append(r["id"])
                else:
                    skipped.append(r["id"])
            found = {r["id"] for r in rows}
            ids = [i for i in ids if i in found and i not in skipped]
        was_curated = db.get_setting_conn(conn, "antigravity_models_curated", "0") == "1"
        if not was_curated and not show:
            # Se o usuario removeu um modelo enquanto ainda estava no modo padrao,
            # primeiro materializa os modelos atualmente exportados como selecionados
            # para que apenas o modelo escolhido seja removido (sem sumir os demais).
            cred_provs = [
                r["id"]
                for r in conn.execute("SELECT id, auth_type FROM providers").fetchall()
                if _conn_has_access_token(conn, r["id"], r["auth_type"])
            ]
            if cred_provs:
                ph = ",".join("?" for _ in cred_provs)
                conn.execute(
                    """UPDATE models SET show_in_antigravity=1
                       WHERE provider_id IN (%s) AND enabled=1 AND availability_status != 'unavailable'""" % ph,
                    cred_provs,
                )
        _seed_curated_from_current(conn)
        updated = 0
        if ids:
            placeholders = ",".join("?" for _ in ids)
            cur = conn.execute(
                "UPDATE models SET show_in_antigravity=?, updated_at=? WHERE id IN (%s)" % placeholders,
                [1 if show else 0, ts, *ids],
            )
            updated = cur.rowcount
        conn.commit()
        return {"ok": True, "updated": updated, "skipped": skipped, "show": bool(show)}
    finally:
        conn.close()


def enable_free_models_in_antigravity(
    provider_id: str | None = None,
    only_with_credentials: bool = True,
) -> dict:
    """Libera os modelos gratuitos (free) para aparecerem na listagem do Antigravity IDE.

    Exige sempre token ativo (ou auth_type='none'); `only_with_credentials` e mantido por
    compatibilidade com a API.
    """
    models = list_models({"provider": provider_id} if provider_id else None, include_tokenless=True)
    conn = db.connect()
    try:
        auth_by_prov = {
            r["id"]: r["auth_type"]
            for r in conn.execute("SELECT id, auth_type FROM providers").fetchall()
        }
        token_cache: dict[str, bool] = {}
        eligible_ids: list[str] = []
        for m in models:
            pid = m["provider_id"]
            if pid not in token_cache:
                token_cache[pid] = _conn_has_access_token(conn, pid, auth_by_prov.get(pid))
            if not token_cache[pid]:
                continue
            if not m.get("is_free") or not m.get("chat_compatible"):
                continue
            if not m.get("enabled") or m.get("catalog_availability_status", m.get("availability_status")) == "unavailable":
                continue
            eligible_ids.append(m["id"])
        ts = db.now_iso()
        _seed_curated_from_current(conn)
        updated = 0
        if eligible_ids:
            placeholders = ",".join("?" for _ in eligible_ids)
            cur = conn.execute(
                "UPDATE models SET show_in_antigravity=1, updated_at=? WHERE id IN (%s)" % placeholders,
                [ts, *eligible_ids],
            )
            updated = cur.rowcount
        conn.commit()
        return {"ok": True, "added": updated, "provider_id": provider_id or ""}
    finally:
        conn.close()


def clear_antigravity_models() -> dict:
    """Limpa todos os modelos selecionados para o Antigravity IDE (entra em modo curado vazio)."""
    ts = db.now_iso()
    conn = db.connect()
    try:
        _seed_curated_from_current(conn)
        cur = conn.execute("UPDATE models SET show_in_antigravity=0, updated_at=? WHERE show_in_antigravity=1", (ts,))
        conn.commit()
        return {"ok": True, "removed": cur.rowcount}
    finally:
        conn.close()
