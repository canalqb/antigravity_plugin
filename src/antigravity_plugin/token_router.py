"""Motor de direcionamento e migracao de tokens baseado no fornecedor.

Calcula com precisao quando um token expira, entra em cooldown ou esgota cota
conforme as regras e cabecalhos HTTP de cada fornecedor, escolhe o proximo
token elegivel de forma deterministica, promove automaticamente tokens cujo
cooldown/reset ja venceu e registra o historico de migracoes no SQLite.
"""
from __future__ import annotations

import email.utils
import json
import math
import re
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

from . import db, notifications, providers, security

_LOCK = threading.RLock()

# Estados em que o token esta permanentemente invalido/expirado ate troca ou revalidacao
PERMANENT_EXPIRY_STATES = frozenset({
    providers.STATE_INVALID_TOKEN,
    providers.STATE_EXPIRED,
    providers.STATE_ACCOUNT_SETUP,
})

# Estados de cota/credito cuja recuperacao depende do perfil do fornecedor
QUOTA_EXHAUSTION_STATES = frozenset({
    providers.STATE_QUOTA,
    providers.STATE_NO_CREDITS,
    providers.STATE_BUDGET,
})

# Estados temporarios com recuperacao automatica apos cooldown
TEMPORARY_COOLDOWN_STATES = frozenset({
    providers.STATE_RATE_LIMITED,
    providers.STATE_TIMEOUT,
    providers.STATE_NETWORK,
})

# Estados que disparam migracao para o proximo token do mesmo fornecedor
MIGRATION_TRIGGER_STATES = frozenset({
    providers.STATE_INVALID_TOKEN,
    providers.STATE_EXPIRED,
    providers.STATE_NO_CREDITS,
    providers.STATE_QUOTA,
    providers.STATE_BUDGET,
    providers.STATE_RATE_LIMITED,
    providers.STATE_ACCOUNT_SETUP,
})

_DEFAULT_RESET_HEADERS = (
    "retry-after",
    "x-ratelimit-reset-requests",
    "x-ratelimit-reset-tokens",
    "x-ratelimit-reset",
    "ratelimit-reset",
    "x-rate-limit-reset",
)

# Perfis de direcionamento e expiracao por fornecedor
PROVIDER_TOKEN_PROFILES: dict[str, dict[str, Any]] = {
    "ollama": {
        "quota_reset_mode": "none",
        "rate_limit_cooldown_sec": 5,
        "quota_cooldown_sec": 0,
        "max_backoff_sec": 30,
        "reset_headers": (),
        "failover_immediate_on_429": False,
        "label": "Local (sem token)",
        "description": "Fornecedor local sem necessidade de token.",
    },
    "nvidia": {
        "quota_reset_mode": "manual_recharge",
        "rate_limit_cooldown_sec": 60,
        "quota_cooldown_sec": 0,
        "max_backoff_sec": 600,
        "reset_headers": ("retry-after", "x-ratelimit-reset", "ratelimit-reset"),
        "failover_immediate_on_429": True,
        "label": "RPM 60s · Créditos/Chave por conta",
        "description": "Migra imediatamente em 429 (cooldown 60s) e coloca em quarentena tokens 401/402/403 expirados ou sem créditos.",
    },
    "openrouter": {
        "quota_reset_mode": "utc_midnight",
        "rate_limit_cooldown_sec": 60,
        "quota_cooldown_sec": 3600,
        "max_backoff_sec": 900,
        "reset_headers": ("x-ratelimit-reset", "retry-after", "ratelimit-reset"),
        "failover_immediate_on_429": True,
        "label": "Reset diário 00:00 UTC (free) · X-RateLimit-Reset",
        "description": "Usa X-RateLimit-Reset (epoch ms/s) e reset às 00:00 UTC para cota gratuita; 402 sem saldo entra em quarentena.",
    },
    "tokenrouter": {
        "quota_reset_mode": "manual_recharge",
        "rate_limit_cooldown_sec": 60,
        "quota_cooldown_sec": 0,
        "max_backoff_sec": 600,
        "reset_headers": ("retry-after", "x-ratelimit-reset"),
        "failover_immediate_on_429": True,
        "label": "Saldo/recarga por chave · Migração imediata",
        "description": "HTTP 403/402 (saldo insuficiente) ou 401 coloca o token em quarentena e migra para o próximo token ativo.",
    },
    "groq": {
        "quota_reset_mode": "utc_midnight",
        "rate_limit_cooldown_sec": 60,
        "quota_cooldown_sec": 3600,
        "max_backoff_sec": 900,
        "reset_headers": ("retry-after", "x-ratelimit-reset-requests", "x-ratelimit-reset-tokens", "x-ratelimit-reset"),
        "failover_immediate_on_429": True,
        "label": "Reset por duração (x-ratelimit-reset-*) · RPD 00:00 UTC",
        "description": "Interpreta durações (ex.: 2m30s) dos cabeçalhos Groq e reset diário 00:00 UTC para RPD/TPD.",
    },
    "google": {
        "quota_reset_mode": "utc_midnight",
        "rate_limit_cooldown_sec": 60,
        "quota_cooldown_sec": 3600,
        "max_backoff_sec": 900,
        "reset_headers": ("retry-after", "x-ratelimit-reset"),
        "failover_immediate_on_429": True,
        "label": "RPM 60s · RPD diário (Gemini)",
        "description": "Interpreta 'retry in Xs' no erro do Gemini; cota diária (RPD) migra para o próximo token até o próximo reset.",
    },
    "anthropic": {
        "quota_reset_mode": "manual_recharge",
        "rate_limit_cooldown_sec": 60,
        "quota_cooldown_sec": 0,
        "max_backoff_sec": 900,
        "reset_headers": (
            "anthropic-ratelimit-requests-reset",
            "anthropic-ratelimit-tokens-reset",
            "retry-after",
            "x-ratelimit-reset",
        ),
        "failover_immediate_on_429": True,
        "label": "ISO reset (anthropic-ratelimit-*-reset) · Saldo por conta",
        "description": "Lê timestamps ISO-8601 da Anthropic para cooldown exato; sem saldo/401 entra em quarentena.",
    },
    "openai": {
        "quota_reset_mode": "manual_recharge",
        "rate_limit_cooldown_sec": 60,
        "quota_cooldown_sec": 0,
        "max_backoff_sec": 900,
        "reset_headers": ("retry-after", "x-ratelimit-reset-requests", "x-ratelimit-reset-tokens", "x-ratelimit-reset"),
        "failover_immediate_on_429": True,
        "label": "x-ratelimit-reset-* · Faturamento por chave",
        "description": "Calcula cooldown exato de RPM/TPM pelos cabeçalhos OpenAI e coloca em quarentena chaves sem saldo ou expiradas.",
    },
    "huggingface": {
        "quota_reset_mode": "hourly",
        "rate_limit_cooldown_sec": 60,
        "quota_cooldown_sec": 3600,
        "max_backoff_sec": 900,
        "reset_headers": ("retry-after", "x-ratelimit-reset", "ratelimit-reset"),
        "failover_immediate_on_429": True,
        "label": "Janela horária / créditos mensais",
        "description": "Migra em 429/402 com janela horária (ou quarentena em 402 sem créditos) e retorno automático após o reset.",
    },
    "cloudflare": {
        "quota_reset_mode": "utc_midnight",
        "rate_limit_cooldown_sec": 60,
        "quota_cooldown_sec": 3600,
        "max_backoff_sec": 900,
        "reset_headers": ("retry-after", "x-ratelimit-reset"),
        "failover_immediate_on_429": True,
        "label": "Neurons diários (reset 00:00 UTC)",
        "description": "Cota diária de neurons reseta às 00:00 UTC; migra para a próxima conta/token até o reset.",
    },
    "github": {
        "quota_reset_mode": "utc_midnight",
        "rate_limit_cooldown_sec": 60,
        "quota_cooldown_sec": 3600,
        "max_backoff_sec": 900,
        "reset_headers": ("retry-after", "x-ratelimit-reset"),
        "failover_immediate_on_429": True,
        "label": "Cota diária · X-RateLimit-Reset (epoch)",
        "description": "Usa X-RateLimit-Reset e janela diária 00:00 UTC para rotacionar tokens GitHub Models.",
    },
    "cerebras": {
        "quota_reset_mode": "utc_midnight",
        "rate_limit_cooldown_sec": 60,
        "quota_cooldown_sec": 3600,
        "max_backoff_sec": 900,
        "reset_headers": ("retry-after", "x-ratelimit-reset-requests", "x-ratelimit-reset-tokens", "x-ratelimit-reset"),
        "failover_immediate_on_429": True,
        "label": "RPM/TPM por cabeçalho · Cota diária 00:00 UTC",
        "description": "Calcula cooldown a partir dos cabeçalhos Cerebras e migra para o próximo token em caso de limite.",
    },
    "sambanova": {
        "quota_reset_mode": "utc_midnight",
        "rate_limit_cooldown_sec": 60,
        "quota_cooldown_sec": 3600,
        "max_backoff_sec": 900,
        "reset_headers": ("retry-after", "x-ratelimit-reset"),
        "failover_immediate_on_429": True,
        "label": "RPM 60s · Cota diária 00:00 UTC",
        "description": "Alterna automaticamente para o próximo token quando atingir limite de taxa ou cota diária.",
    },
    "mistral": {
        "quota_reset_mode": "manual_recharge",
        "rate_limit_cooldown_sec": 60,
        "quota_cooldown_sec": 0,
        "max_backoff_sec": 900,
        "reset_headers": ("retry-after", "x-ratelimit-reset"),
        "failover_immediate_on_429": True,
        "label": "RPM 60s · Plano/créditos por chave",
        "description": "Migra em 429 com cooldown calculado e isola chaves 401/402 expiradas ou sem créditos.",
    },
    "deepseek": {
        "quota_reset_mode": "manual_recharge",
        "rate_limit_cooldown_sec": 60,
        "quota_cooldown_sec": 0,
        "max_backoff_sec": 600,
        "reset_headers": ("retry-after", "x-ratelimit-reset"),
        "failover_immediate_on_429": True,
        "label": "Saldo pré-pago · Migração por saldo",
        "description": "Saldo insuficiente (402/403) ou token expirado (401) migra imediatamente para o próximo token com saldo.",
    },
    "xai": {
        "quota_reset_mode": "manual_recharge",
        "rate_limit_cooldown_sec": 60,
        "quota_cooldown_sec": 0,
        "max_backoff_sec": 600,
        "reset_headers": ("retry-after", "x-ratelimit-reset"),
        "failover_immediate_on_429": True,
        "label": "Créditos/plano por chave",
        "description": "Migra em 429 com cooldown e isola tokens expirados ou sem créditos.",
    },
    "vercel": {
        "quota_reset_mode": "manual_recharge",
        "rate_limit_cooldown_sec": 60,
        "quota_cooldown_sec": 0,
        "max_backoff_sec": 600,
        "reset_headers": ("retry-after", "x-ratelimit-reset"),
        "failover_immediate_on_429": True,
        "label": "Gateway Vercel · Crédito/cartão por conta",
        "description": "Isola chaves sem cartão/crédito ou expiradas e migra para o próximo token válido.",
    },
    "cohere": {
        "quota_reset_mode": "utc_midnight",
        "rate_limit_cooldown_sec": 60,
        "quota_cooldown_sec": 3600,
        "max_backoff_sec": 900,
        "reset_headers": ("retry-after", "x-ratelimit-reset"),
        "failover_immediate_on_429": True,
        "label": "Trial/RPM · Reset diário",
        "description": "Calcula cooldown de taxa e migra automaticamente quando a cota trial/RPM é atingida.",
    },
    "llm7": {
        "quota_reset_mode": "utc_midnight",
        "rate_limit_cooldown_sec": 60,
        "quota_cooldown_sec": 3600,
        "max_backoff_sec": 600,
        "reset_headers": ("retry-after", "x-ratelimit-reset"),
        "failover_immediate_on_429": True,
        "label": "RPM 60s · Reset diário 00:00 UTC",
        "description": "Alterna entre tokens em caso de limite de taxa ou cota diária.",
    },
    "hetzner": {
        "quota_reset_mode": "utc_midnight",
        "rate_limit_cooldown_sec": 60,
        "quota_cooldown_sec": 3600,
        "max_backoff_sec": 600,
        "reset_headers": ("retry-after", "x-ratelimit-reset"),
        "failover_immediate_on_429": True,
        "label": "RPM 60s · Reset diário 00:00 UTC",
        "description": "Alterna automaticamente entre tokens quando o limite diário/RPM é atingido.",
    },
    "ovhcloud": {
        "quota_reset_mode": "utc_midnight",
        "rate_limit_cooldown_sec": 60,
        "quota_cooldown_sec": 3600,
        "max_backoff_sec": 600,
        "reset_headers": ("retry-after", "x-ratelimit-reset"),
        "failover_immediate_on_429": True,
        "label": "RPM 60s · Reset diário 00:00 UTC",
        "description": "Alterna automaticamente entre tokens em limite de taxa ou cota.",
    },
}


def _ensure_migrations_table(conn) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS token_migrations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider_id TEXT NOT NULL,
            provider_name TEXT NOT NULL DEFAULT '',
            model_id TEXT,
            from_credential_id TEXT,
            from_label TEXT NOT NULL DEFAULT '',
            from_mask TEXT NOT NULL DEFAULT '',
            to_credential_id TEXT,
            to_label TEXT NOT NULL DEFAULT '',
            to_mask TEXT NOT NULL DEFAULT '',
            reason_state TEXT NOT NULL,
            http_status INTEGER,
            detail_safe TEXT NOT NULL DEFAULT '',
            calculated_reset_at TEXT,
            cooldown_seconds INTEGER NOT NULL DEFAULT 0,
            reset_source TEXT NOT NULL DEFAULT '',
            outcome TEXT NOT NULL DEFAULT 'migrated',
            created_at TEXT NOT NULL
        )"""
    )


def _now_utc(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    s = ts.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def get_provider_profile(provider_id: str, provider_row: dict | None = None) -> dict[str, Any]:
    """Retorna o perfil de roteamento e calculo de expiracao para o fornecedor."""
    pid = str(provider_id or "").strip().lower()
    if pid in PROVIDER_TOKEN_PROFILES:
        prof = dict(PROVIDER_TOKEN_PROFILES[pid])
        prof["provider_id"] = pid
        return prof
    prov = provider_row
    if prov is None and pid:
        try:
            prov = providers.get_provider(pid)
        except Exception:
            prov = None
    auth_type = str((prov or {}).get("auth_type") or "bearer").lower()
    ptype = str((prov or {}).get("provider_type") or "cloud").lower()
    if auth_type == "none" or ptype == "local":
        prof = dict(PROVIDER_TOKEN_PROFILES["ollama"])
        prof["provider_id"] = pid
        return prof
    if ptype == "gateway":
        return {
            "provider_id": pid,
            "quota_reset_mode": "manual_recharge",
            "rate_limit_cooldown_sec": 60,
            "quota_cooldown_sec": 0,
            "max_backoff_sec": 600,
            "reset_headers": _DEFAULT_RESET_HEADERS,
            "failover_immediate_on_429": True,
            "label": "Gateway · Saldo/recarga por chave",
            "description": "Em 429 migra com cooldown pelos cabeçalhos; em 401/402/403 sem saldo isola o token e passa ao próximo.",
        }
    return {
        "provider_id": pid,
        "quota_reset_mode": "manual_recharge",
        "rate_limit_cooldown_sec": 60,
        "quota_cooldown_sec": 0,
        "max_backoff_sec": 900,
        "reset_headers": _DEFAULT_RESET_HEADERS,
        "failover_immediate_on_429": True,
        "label": "Padrão · Cabeçalhos HTTP + quarentena em expiração",
        "description": "Calcula cooldown a partir de Retry-After/X-RateLimit-Reset e migra para o próximo token quando expira.",
    }


_DURATION_PART_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(ms|s|m|h|d)", re.IGNORECASE)


def parse_duration_seconds(raw: str) -> float | None:
    """Converte duracoes estilo Go/Groq/OpenAI ('2m59.56s', '1h5m', '500ms', '45s') em segundos."""
    s = str(raw or "").strip()
    if not s:
        return None
    matches = _DURATION_PART_RE.findall(s)
    if not matches:
        return None
    # Garante que a string inteira e composta de unidades de duracao (nao texto arbitrario)
    consumed = _DURATION_PART_RE.sub("", s).strip()
    if consumed:
        return None
    total = 0.0
    for val_str, unit in matches:
        val = float(val_str)
        u = unit.lower()
        if u == "ms":
            total += val / 1000.0
        elif u == "s":
            total += val
        elif u == "m":
            total += val * 60.0
        elif u == "h":
            total += val * 3600.0
        elif u == "d":
            total += val * 86400.0
    return total if total > 0 else None


def parse_reset_header_value(raw: str, now: datetime) -> tuple[datetime, int] | None:
    """Interpreta um valor de cabecalho de reset/cooldown (segundos, epoch s/ms, ISO, HTTP-date ou duracao)."""
    s = str(raw or "").strip()
    if not s:
        return None
    # 1) Numero puro: segundos relativos, epoch em segundos ou epoch em milissegundos
    try:
        num = float(s)
        if num <= 0 or math.isnan(num) or math.isinf(num):
            return None
        if num >= 1e12:
            # epoch milissegundos (ex.: OpenRouter X-RateLimit-Reset)
            target = datetime.fromtimestamp(num / 1000.0, tz=timezone.utc)
            sec = max(1, int(math.ceil((target - now).total_seconds())))
            if target <= now:
                target = now + timedelta(seconds=5)
                sec = 5
            return target, sec
        if num >= 1e9:
            # epoch segundos (ex.: GitHub / OpenAI / standard Unix timestamp)
            target = datetime.fromtimestamp(num, tz=timezone.utc)
            sec = max(1, int(math.ceil((target - now).total_seconds())))
            if target <= now:
                target = now + timedelta(seconds=5)
                sec = 5
            return target, sec
        sec = max(1, int(math.ceil(num)))
        return now + timedelta(seconds=sec), sec
    except ValueError:
        pass

    # 2) Duracao estilo '2m59.56s', '1h10m', '45s'
    dur = parse_duration_seconds(s)
    if dur is not None:
        sec = max(1, int(math.ceil(dur)))
        return now + timedelta(seconds=sec), sec

    # 3) Timestamp ISO-8601 (ex.: Anthropic '2027-01-01T19:30:00Z')
    iso_dt = _parse_iso(s)
    if iso_dt is not None:
        sec = max(1, int(math.ceil((iso_dt - now).total_seconds())))
        if iso_dt <= now:
            iso_dt = now + timedelta(seconds=5)
            sec = 5
        return iso_dt, sec

    # 4) HTTP-date (ex.: 'Retry-After: Wed, 21 Oct 2027 07:28:00 GMT')
    try:
        dt = email.utils.parsedate_to_datetime(s)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt = dt.astimezone(timezone.utc)
            sec = max(1, int(math.ceil((dt - now).total_seconds())))
            if dt <= now:
                dt = now + timedelta(seconds=5)
                sec = 5
            return dt, sec
    except Exception:
        pass
    return None


_BODY_RETRY_RE = re.compile(
    r"(?:retry|try\s+again|wait|reset(?:s)?|available)\s+(?:in|after)\s+"
    r"(?:about\s+|approximately\s+)?(\d+(?:\.\d+)?)\s*"
    r"(milliseconds?|ms|seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h|days?|d)\b",
    re.IGNORECASE,
)


def parse_body_retry_hint(error_body: str, now: datetime) -> tuple[datetime, int] | None:
    """Extrai dica de tempo de espera do corpo de erro (ex.: Gemini 'Please retry in 32.5s')."""
    text = str(error_body or "")
    if not text:
        return None
    m = _BODY_RETRY_RE.search(text)
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2).lower()
    if unit.startswith("ms") or unit.startswith("millisecond"):
        sec = max(1, int(math.ceil(val / 1000.0)))
    elif unit.startswith("s"):
        sec = max(1, int(math.ceil(val)))
    elif unit.startswith("m"):
        sec = max(1, int(math.ceil(val * 60.0)))
    elif unit.startswith("h"):
        sec = max(1, int(math.ceil(val * 3600.0)))
    elif unit.startswith("d"):
        sec = max(1, int(math.ceil(val * 86400.0)))
    else:
        return None
    sec = min(sec, 86400 * 7)
    return now + timedelta(seconds=sec), sec


def _next_utc_midnight(now: datetime) -> tuple[datetime, int]:
    nxt = (now + timedelta(days=1)).replace(hour=0, minute=0, second=30, microsecond=0)
    sec = max(60, int(math.ceil((nxt - now).total_seconds())))
    return nxt, sec


def _next_utc_hour(now: datetime) -> tuple[datetime, int]:
    nxt = (now + timedelta(hours=1)).replace(minute=0, second=15, microsecond=0)
    sec = max(60, int(math.ceil((nxt - now).total_seconds())))
    return nxt, sec


def calculate_expiration(
    provider_id: str,
    state: str,
    http_status: int | None = None,
    headers: dict[str, str] | None = None,
    error_body: str = "",
    consecutive_failures: int = 0,
    now: datetime | None = None,
    provider_row: dict | None = None,
) -> dict[str, Any]:
    """Calcula a janela de expiracao/cooldown de um token com base no fornecedor, cabecalhos e erro.

    Retorna:
      {
        "provider_id": str,
        "state": str,
        "is_permanent": bool,
        "reset_at": str | None,        # ISO-8601 UTC quando ha recuperacao prevista
        "cooldown_seconds": int,
        "source": str,
        "quota_reset_mode": str,
      }
    """
    ref_now = _now_utc(now)
    profile = get_provider_profile(provider_id, provider_row=provider_row)
    low_body = str(error_body or "").lower()
    norm_headers = {str(k).lower(): str(v) for k, v in (headers or {}).items() if k and v is not None}
    qmode = str(profile.get("quota_reset_mode") or "manual_recharge")
    fails = max(0, int(consecutive_failures or 0))

    # 1) Expiracao/invalidacao permanente (401, revoked, management key, setup obrigatorio)
    is_mgmt_key = state == providers.STATE_MODEL_NO_ACCESS and "management key" in low_body
    if state in PERMANENT_EXPIRY_STATES or is_mgmt_key:
        return {
            "provider_id": profile["provider_id"],
            "state": state,
            "is_permanent": True,
            "reset_at": None,
            "cooldown_seconds": 0,
            "source": "permanent_expiry",
            "quota_reset_mode": qmode,
        }

    # 2) Tenta cabecalhos especificos do fornecedor primeiro (exceto 402/no_credits em provedor manual)
    allow_header_recovery = not (
        state in (providers.STATE_NO_CREDITS, providers.STATE_BUDGET)
        and qmode == "manual_recharge"
        and "daily" not in low_body
        and "reset" not in low_body
    )
    if allow_header_recovery and norm_headers:
        for hdr_name in profile.get("reset_headers") or _DEFAULT_RESET_HEADERS:
            raw_val = norm_headers.get(str(hdr_name).lower())
            if not raw_val:
                continue
            parsed = parse_reset_header_value(raw_val, ref_now)
            if parsed is not None:
                target_dt, sec = parsed
                # Limita a 31 dias para evitar valores corrompidos
                if sec > 86400 * 31:
                    sec = 86400 * 31
                    target_dt = ref_now + timedelta(seconds=sec)
                return {
                    "provider_id": profile["provider_id"],
                    "state": state,
                    "is_permanent": False,
                    "reset_at": target_dt.isoformat(timespec="seconds"),
                    "cooldown_seconds": sec,
                    "source": "header:%s" % hdr_name,
                    "quota_reset_mode": qmode,
                }

    # 3) Dica explicita de tempo no corpo de erro (ex.: Gemini 'Please retry in 32.5s')
    if allow_header_recovery:
        body_hint = parse_body_retry_hint(error_body, ref_now)
        if body_hint is not None:
            target_dt, sec = body_hint
            return {
                "provider_id": profile["provider_id"],
                "state": state,
                "is_permanent": False,
                "reset_at": target_dt.isoformat(timespec="seconds"),
                "cooldown_seconds": sec,
                "source": "body:retry_hint",
                "quota_reset_mode": qmode,
            }

    # 4) Cota/saldo esgotado — calculo especifico pelo perfil do fornecedor
    if state in QUOTA_EXHAUSTION_STATES:
        # 402 (sem creditos/saldo) ou 'insufficient balance' em saldo pago -> quarentena ate recarga
        looks_paid_empty = (
            state in (providers.STATE_NO_CREDITS, providers.STATE_BUDGET)
            or any(w in low_body for w in ("insufficient balance", "recharge", "billing", "payment required", "out of credits"))
        )
        looks_daily = any(w in low_body for w in ("daily", "diaria", "per day", "rpd", "tpd", "midnight", "tomorrow", "free-models-per-day"))
        looks_hourly = any(w in low_body for w in ("hourly", "per hour", "this hour"))

        if looks_daily or (qmode == "utc_midnight" and not looks_paid_empty):
            target_dt, sec = _next_utc_midnight(ref_now)
            return {
                "provider_id": profile["provider_id"],
                "state": state,
                "is_permanent": False,
                "reset_at": target_dt.isoformat(timespec="seconds"),
                "cooldown_seconds": sec,
                "source": "provider_profile:utc_midnight",
                "quota_reset_mode": qmode,
            }
        if looks_hourly or (qmode == "hourly" and not looks_paid_empty):
            target_dt, sec = _next_utc_hour(ref_now)
            return {
                "provider_id": profile["provider_id"],
                "state": state,
                "is_permanent": False,
                "reset_at": target_dt.isoformat(timespec="seconds"),
                "cooldown_seconds": sec,
                "source": "provider_profile:hourly",
                "quota_reset_mode": qmode,
            }
        # Fornecedor por saldo/recarga manual (ex.: TokenRouter, OpenAI, DeepSeek, Anthropic, NVIDIA sem creditos)
        return {
            "provider_id": profile["provider_id"],
            "state": state,
            "is_permanent": True,
            "reset_at": None,
            "cooldown_seconds": 0,
            "source": "provider_profile:manual_recharge",
            "quota_reset_mode": qmode,
        }

    # 5) Rate limit temporario (HTTP 429) sem cabecalho explicito -> backoff progressivo por fornecedor
    if state == providers.STATE_RATE_LIMITED:
        base_cd = max(5, int(profile.get("rate_limit_cooldown_sec") or 60))
        max_cd = max(base_cd, int(profile.get("max_backoff_sec") or 900))
        sec = min(max_cd, int(base_cd * (2 ** min(fails, 4))))
        target_dt = ref_now + timedelta(seconds=sec)
        return {
            "provider_id": profile["provider_id"],
            "state": state,
            "is_permanent": False,
            "reset_at": target_dt.isoformat(timespec="seconds"),
            "cooldown_seconds": sec,
            "source": "provider_profile:rate_limit_backoff",
            "quota_reset_mode": qmode,
        }

    # 6) Falhas transitorias (timeout/rede) -> cooldown curto para favorecer tokens irmaos saudaveis
    if state in (providers.STATE_TIMEOUT, providers.STATE_NETWORK):
        sec = min(300, int(15 * (2 ** min(fails, 4))))
        target_dt = ref_now + timedelta(seconds=sec)
        return {
            "provider_id": profile["provider_id"],
            "state": state,
            "is_permanent": False,
            "reset_at": target_dt.isoformat(timespec="seconds"),
            "cooldown_seconds": sec,
            "source": "provider_profile:transient_backoff",
            "quota_reset_mode": qmode,
        }

    return {
        "provider_id": profile["provider_id"],
        "state": state,
        "is_permanent": False,
        "reset_at": None,
        "cooldown_seconds": 0,
        "source": "none",
        "quota_reset_mode": qmode,
    }


def _evaluate_credential(cred: dict, now: datetime) -> dict[str, Any]:
    """Avalia o estado vivo de roteamento de uma credencial no instante `now`."""
    status = str(cred.get("status") or providers.STATE_UNTESTED).strip().lower()
    reset_dt = _parse_iso(cred.get("reset_at"))
    qmeta = cred.get("quota_metadata")
    if isinstance(qmeta, str):
        qmeta = db.json_load(qmeta, {})
    if not isinstance(qmeta, dict):
        qmeta = {}
    tr_meta = qmeta.get("token_router") if isinstance(qmeta.get("token_router"), dict) else {}
    reset_source = str(tr_meta.get("source") or "")
    is_perm_flag = bool(tr_meta.get("is_permanent", False))

    # Tier 0: saudavel / nao testada
    if status in (providers.STATE_VALID, providers.STATE_UNTESTED, ""):
        return {
            "tier": 0,
            "eligible": True,
            "routing_state": "active_ready",
            "recovered_from_cooldown": False,
            "permanently_expired": False,
            "remaining_cooldown_sec": 0,
            "reset_at": cred.get("reset_at"),
            "reset_source": reset_source,
        }

    # Tier 3: expirada / invalida permanentemente
    if status in PERMANENT_EXPIRY_STATES:
        return {
            "tier": 3,
            "eligible": False,
            "routing_state": "expired_quarantined",
            "recovered_from_cooldown": False,
            "permanently_expired": True,
            "remaining_cooldown_sec": 0,
            "reset_at": None,
            "reset_source": reset_source or "permanent_expiry",
        }

    # Cota / creditos / budget: pode recuperar automaticamente se tiver reset_at vencido
    if status in QUOTA_EXHAUSTION_STATES:
        if reset_dt is not None and not is_perm_flag:
            if now >= reset_dt:
                return {
                    "tier": 1,
                    "eligible": True,
                    "routing_state": "recovered",
                    "recovered_from_cooldown": True,
                    "permanently_expired": False,
                    "remaining_cooldown_sec": 0,
                    "reset_at": cred.get("reset_at"),
                    "reset_source": reset_source,
                }
            rem = max(1, int(math.ceil((reset_dt - now).total_seconds())))
            return {
                "tier": 2,
                "eligible": False,
                "routing_state": "cooldown",
                "recovered_from_cooldown": False,
                "permanently_expired": False,
                "remaining_cooldown_sec": rem,
                "reset_at": cred.get("reset_at"),
                "reset_source": reset_source,
            }
        return {
            "tier": 3,
            "eligible": False,
            "routing_state": "expired_quarantined",
            "recovered_from_cooldown": False,
            "permanently_expired": True,
            "remaining_cooldown_sec": 0,
            "reset_at": None,
            "reset_source": reset_source or "provider_profile:manual_recharge",
        }

    # Rate limit / timeout / network: verifica cooldown
    if status in TEMPORARY_COOLDOWN_STATES:
        if reset_dt is not None:
            if now >= reset_dt:
                return {
                    "tier": 1,
                    "eligible": True,
                    "routing_state": "recovered",
                    "recovered_from_cooldown": True,
                    "permanently_expired": False,
                    "remaining_cooldown_sec": 0,
                    "reset_at": cred.get("reset_at"),
                    "reset_source": reset_source,
                }
            rem = max(1, int(math.ceil((reset_dt - now).total_seconds())))
            return {
                "tier": 2,
                "eligible": False,
                "routing_state": "cooldown",
                "recovered_from_cooldown": False,
                "permanently_expired": False,
                "remaining_cooldown_sec": rem,
                "reset_at": cred.get("reset_at"),
                "reset_source": reset_source,
            }
        return {
            "tier": 1,
            "eligible": True,
            "routing_state": "degraded_retry",
            "recovered_from_cooldown": False,
            "permanently_expired": False,
            "remaining_cooldown_sec": 0,
            "reset_at": None,
            "reset_source": reset_source,
        }

    # Outros estados desconhecidos: trata como degradado (elegivel depois dos saudaveis)
    return {
        "tier": 1,
        "eligible": True,
        "routing_state": "degraded_retry",
        "recovered_from_cooldown": False,
        "permanently_expired": False,
        "remaining_cooldown_sec": 0,
        "reset_at": cred.get("reset_at"),
        "reset_source": reset_source,
    }


def _sanitize_token_view(cred: dict, ev: dict, role: str) -> dict[str, Any]:
    return {
        "id": cred["id"],
        "provider_id": cred["provider_id"],
        "label": cred.get("label") or "",
        "secret_mask": cred.get("secret_mask") or "",
        "priority": int(cred.get("priority") or 0),
        "status": cred.get("status") or providers.STATE_UNTESTED,
        "enabled": bool(cred.get("enabled")),
        "role": role,
        "tier": ev["tier"],
        "eligible": ev["eligible"],
        "routing_state": ev["routing_state"],
        "recovered_from_cooldown": ev["recovered_from_cooldown"],
        "permanently_expired": ev["permanently_expired"],
        "remaining_cooldown_sec": ev["remaining_cooldown_sec"],
        "reset_at": ev["reset_at"],
        "reset_source": ev["reset_source"],
        "last_used_at": cred.get("last_used_at"),
        "last_validated_at": cred.get("last_validated_at"),
        "last_error_code": cred.get("last_error_code"),
        "last_error_message_safe": cred.get("last_error_message_safe"),
        "consecutive_failures": int(cred.get("consecutive_failures") or 0),
    }


def plan_provider_route(
    provider_id: str,
    prefer_id: str | None = None,
    policy: str = "auto",
    exclude_ids: set[str] | list[str] | None = None,
    now: datetime | None = None,
    include_raw: bool = False,
) -> dict[str, Any]:
    """Calcula a ordem exata de roteamento e o proximo token de migracao para um fornecedor."""
    ref_now = _now_utc(now)
    excluded = {str(x) for x in (exclude_ids or []) if x}
    prov = providers.get_provider(provider_id)
    profile = get_provider_profile(provider_id, provider_row=prov)
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT * FROM credentials WHERE provider_id=? AND enabled=1 ORDER BY priority ASC, created_at ASC",
            (provider_id,),
        ).fetchall()
    finally:
        conn.close()

    valid_rows: list[dict] = []
    for r in rows:
        d = db.row_to_dict(r)
        if providers._credential_secret_is_valid(d):
            valid_rows.append(d)

    evaluated: list[tuple[dict, dict[str, Any]]] = []
    for d in valid_rows:
        ev = _evaluate_credential(d, ref_now)
        evaluated.append((d, ev))

    def _sort_key(pair: tuple[dict, dict[str, Any]]) -> tuple:
        d, ev = pair
        prefer_rank = 0 if (prefer_id and d["id"] == prefer_id and ev["eligible"]) else 1
        return (
            prefer_rank,
            ev["tier"],
            int(d.get("priority") or 0),
            int(d.get("consecutive_failures") or 0),
            ev["remaining_cooldown_sec"],
            str(d.get("created_at") or ""),
            d["id"],
        )

    evaluated.sort(key=_sort_key)

    eligible_pairs = [(d, ev) for d, ev in evaluated if ev["eligible"] and d["id"] not in excluded]
    cooldown_pairs = [(d, ev) for d, ev in evaluated if ev["routing_state"] == "cooldown" and d["id"] not in excluded]
    quarantined_pairs = [(d, ev) for d, ev in evaluated if ev["permanently_expired"] and d["id"] not in excluded]

    if (policy or "auto").strip().lower() == "first":
        # Modo estrito: usa somente a credencial de menor prioridade
        ordered_raw = [valid_rows[0]] if valid_rows and valid_rows[0]["id"] not in excluded else []
    else:
        ordered_raw = [d for d, _ in eligible_pairs]

    # Monta visao limpa (sem segredos) com papeis claros
    token_views: list[dict[str, Any]] = []
    active_view = None
    next_view = None
    eligible_idx = 0
    for d, ev in evaluated:
        if d["id"] in excluded:
            role = "tried"
        elif ev["eligible"]:
            if eligible_idx == 0:
                role = "primary"
            elif eligible_idx == 1:
                role = "next_backup"
            else:
                role = "backup"
            eligible_idx += 1
        elif ev["routing_state"] == "cooldown":
            role = "cooldown"
        else:
            role = "expired"
        view = _sanitize_token_view(d, ev, role)
        token_views.append(view)
        if role == "primary":
            active_view = view
        elif role == "next_backup":
            next_view = view

    # Proxima recuperacao automatica prevista entre tokens em cooldown
    next_recovery_at = None
    next_recovery_sec = None
    for _d, ev in cooldown_pairs:
        if ev["reset_at"]:
            rem = ev["remaining_cooldown_sec"]
            if next_recovery_sec is None or rem < next_recovery_sec:
                next_recovery_sec = rem
                next_recovery_at = ev["reset_at"]

    result: dict[str, Any] = {
        "provider_id": provider_id,
        "provider_name": (prov or {}).get("name") or provider_id,
        "auth_type": (prov or {}).get("auth_type") or "bearer",
        "profile": profile,
        "total_enabled": len(valid_rows),
        "eligible_count": len(eligible_pairs),
        "cooldown_count": len(cooldown_pairs),
        "quarantined_count": len(quarantined_pairs),
        "active_credential": active_view,
        "next_credential": next_view,
        "next_recovery_at": next_recovery_at,
        "next_recovery_sec": next_recovery_sec,
        "tokens": token_views,
    }
    if include_raw:
        result["ordered_rows"] = ordered_raw
        result["cooldown_rows"] = [d for d, _ in cooldown_pairs]
        result["quarantined_rows"] = [d for d, _ in quarantined_pairs]
    return result


def ordered_credentials_for_routing(
    provider_id: str,
    prefer_id: str | None = None,
    policy: str = "auto",
    exclude_ids: set[str] | list[str] | None = None,
    include_cooldown_fallback: bool = False,
    now: datetime | None = None,
) -> list[dict]:
    """Retorna credenciais ordenadas pelo motor (elegiveis primeiro; nunca retorna expiradas permanentes)."""
    plan = plan_provider_route(
        provider_id,
        prefer_id=prefer_id,
        policy=policy,
        exclude_ids=exclude_ids,
        now=now,
        include_raw=True,
    )
    rows = list(plan.get("ordered_rows") or [])
    if not rows and include_cooldown_fallback:
        rows = list(plan.get("cooldown_rows") or [])
    return rows


def pick_active_credential(
    provider_id: str,
    prefer_healthy: bool = True,
    allow_hard_bad: bool = False,
    now: datetime | None = None,
) -> dict | None:
    """Seleciona o token ativo atual do fornecedor conforme o motor de direcionamento."""
    plan = plan_provider_route(provider_id, policy="auto", now=now, include_raw=True)
    ordered = plan.get("ordered_rows") or []
    if ordered:
        return ordered[0]
    cooldown = plan.get("cooldown_rows") or []
    if not prefer_healthy and cooldown:
        return cooldown[0]
    if allow_hard_bad:
        if cooldown:
            return cooldown[0]
        quarantined = plan.get("quarantined_rows") or []
        if quarantined:
            return quarantined[0]
    return None


def has_alternate_token(
    provider_id: str,
    current_credential_id: str | None,
    exclude_ids: set[str] | list[str] | None = None,
    now: datetime | None = None,
) -> bool:
    """Verifica se ha outro token elegivel pronto para assumir imediatamente no mesmo fornecedor."""
    excl = {str(x) for x in (exclude_ids or []) if x}
    if current_credential_id:
        excl.add(str(current_credential_id))
    alts = ordered_credentials_for_routing(provider_id, exclude_ids=excl, now=now)
    return len(alts) > 0


def _persist_migration_event(
    provider_id: str,
    provider_name: str,
    from_cred: dict | None,
    to_cred: dict | None,
    reason_state: str,
    http_status: int | None,
    detail_safe: str,
    expiration: dict[str, Any],
    outcome: str,
    model_id: str | None = None,
) -> dict[str, Any]:
    ts = db.now_iso()
    conn = db.connect()
    try:
        _ensure_migrations_table(conn)
        cur = conn.execute(
            """INSERT INTO token_migrations (
                provider_id, provider_name, model_id,
                from_credential_id, from_label, from_mask,
                to_credential_id, to_label, to_mask,
                reason_state, http_status, detail_safe,
                calculated_reset_at, cooldown_seconds, reset_source,
                outcome, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                provider_id,
                provider_name,
                model_id,
                (from_cred or {}).get("id"),
                str((from_cred or {}).get("label") or ""),
                str((from_cred or {}).get("secret_mask") or ""),
                (to_cred or {}).get("id"),
                str((to_cred or {}).get("label") or ""),
                str((to_cred or {}).get("secret_mask") or ""),
                str(reason_state or ""),
                int(http_status) if http_status is not None else None,
                str(detail_safe or "")[:400],
                expiration.get("reset_at"),
                int(expiration.get("cooldown_seconds") or 0),
                str(expiration.get("source") or ""),
                str(outcome or "migrated"),
                ts,
            ),
        )
        conn.commit()
        mid = cur.lastrowid
    finally:
        conn.close()
    return {
        "id": mid,
        "provider_id": provider_id,
        "provider_name": provider_name,
        "model_id": model_id,
        "from_credential_id": (from_cred or {}).get("id"),
        "from_label": str((from_cred or {}).get("label") or ""),
        "from_mask": str((from_cred or {}).get("secret_mask") or ""),
        "to_credential_id": (to_cred or {}).get("id"),
        "to_label": str((to_cred or {}).get("label") or ""),
        "to_mask": str((to_cred or {}).get("secret_mask") or ""),
        "reason_state": reason_state,
        "http_status": http_status,
        "detail_safe": str(detail_safe or "")[:400],
        "calculated_reset_at": expiration.get("reset_at"),
        "cooldown_seconds": int(expiration.get("cooldown_seconds") or 0),
        "reset_source": str(expiration.get("source") or ""),
        "outcome": outcome,
        "created_at": ts,
    }


def _update_credential_with_expiration(
    credential_id: str,
    state: str,
    http_status: int | None,
    message: str,
    expiration: dict[str, Any],
) -> None:
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM credentials WHERE id=?", (credential_id,)).fetchone()
        if not row:
            return
        now = db.now_iso()
        qmeta = db.json_load(row["quota_metadata"], {})
        if not isinstance(qmeta, dict):
            qmeta = {}
        qmeta["token_router"] = {
            "is_permanent": bool(expiration.get("is_permanent")),
            "cooldown_seconds": int(expiration.get("cooldown_seconds") or 0),
            "source": str(expiration.get("source") or ""),
            "quota_reset_mode": str(expiration.get("quota_reset_mode") or ""),
            "failed_at": now,
        }
        fails = 0 if state == providers.STATE_VALID else int(row["consecutive_failures"] or 0) + 1
        reset_at = expiration.get("reset_at")
        conn.execute(
            """UPDATE credentials
               SET status=?, last_validated_at=?, last_error_code=?, last_error_message_safe=?,
                   quota_metadata=?, reset_at=?, consecutive_failures=?, updated_at=?
               WHERE id=?""",
            (
                state,
                now,
                str(http_status or "") or None,
                str(message or "")[:500] or None,
                json.dumps(qmeta, ensure_ascii=False),
                reset_at,
                fails,
                now,
                credential_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def record_token_failure_and_migrate(
    provider_id: str,
    credential: dict,
    state: str,
    http_status: int | None = None,
    headers: dict[str, str] | None = None,
    error_body: str = "",
    message: str = "",
    exclude_ids: set[str] | list[str] | None = None,
    model_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Processa falha/expiracao de um token, calcula reset pelo fornecedor e decide o proximo token."""
    with _LOCK:
        prov = providers.get_provider(provider_id)
        prov_name = (prov or {}).get("name") or provider_id
        cred_id = credential.get("id")
        fails = int(credential.get("consecutive_failures") or 0)
        expiration = calculate_expiration(
            provider_id=provider_id,
            state=state,
            http_status=http_status,
            headers=headers,
            error_body=error_body,
            consecutive_failures=fails,
            now=now,
            provider_row=prov,
        )
        if cred_id:
            _update_credential_with_expiration(
                cred_id,
                state=state,
                http_status=http_status,
                message=message or state,
                expiration=expiration,
            )

        tried = {str(x) for x in (exclude_ids or []) if x}
        if cred_id:
            tried.add(str(cred_id))
        plan = plan_provider_route(provider_id, exclude_ids=tried, now=now, include_raw=True)
        next_rows = plan.get("ordered_rows") or []
        next_cred = next_rows[0] if next_rows else None
        outcome = "migrated" if next_cred is not None else "provider_exhausted"

        mig = _persist_migration_event(
            provider_id=provider_id,
            provider_name=prov_name,
            from_cred=credential,
            to_cred=next_cred,
            reason_state=state,
            http_status=http_status,
            detail_safe=message or state,
            expiration=expiration,
            outcome=outcome,
            model_id=model_id,
        )

        # Registra no monitor para visibilidade imediata do usuario
        try:
            from . import monitor
            if next_cred is not None:
                extra_reset = (
                    " (reset previsto: %s)" % expiration["reset_at"]
                    if expiration.get("reset_at")
                    else " (expirado/quarentena)"
                )
                mon_msg = "Migração de token em %s: %s (%s) → %s%s" % (
                    prov_name,
                    credential.get("label") or "token",
                    state,
                    next_cred.get("label") or "próximo token",
                    extra_reset,
                )
                sev = "warn"
            else:
                mon_msg = "Todos os tokens de %s indisponíveis após %s em %s%s" % (
                    prov_name,
                    state,
                    credential.get("label") or "token",
                    (" (próxima recuperação: %s)" % plan["next_recovery_at"]) if plan.get("next_recovery_at") else "",
                )
                sev = "error"
            monitor.record_event(
                kind="gateway",
                severity=sev,
                agent="Motor de Tokens",
                model_id=str(model_id or ""),
                provider_id=provider_id,
                provider_name=prov_name,
                status_code=http_status,
                message=mon_msg,
                detail=str(message or "")[:300],
            )
        except Exception:
            pass

        return {
            "ok": next_cred is not None,
            "next_credential": next_cred,
            "provider_exhausted": next_cred is None,
            "expiration": expiration,
            "migration": mig,
            "next_recovery_at": plan.get("next_recovery_at"),
            "next_recovery_sec": plan.get("next_recovery_sec"),
        }


def record_token_success(
    provider_id: str,
    credential: dict | None,
    http_status: int = 200,
    migrated_from: list[dict[str, Any]] | None = None,
    model_id: str | None = None,
    sync_addon: bool = False,
) -> None:
    """Marca o token utilizado como ativo/saudavel, atualiza last_used_at e notifica migracoes concluidas."""
    cred_id = (credential or {}).get("id")
    if cred_id:
        conn = db.connect()
        try:
            now = db.now_iso()
            cur_status = str((credential or {}).get("status") or "").lower()
            if cur_status != providers.STATE_VALID or (credential or {}).get("reset_at") or int((credential or {}).get("consecutive_failures") or 0) > 0:
                row = conn.execute("SELECT quota_metadata FROM credentials WHERE id=?", (cred_id,)).fetchone()
                qmeta = db.json_load(row["quota_metadata"], {}) if row else {}
                if not isinstance(qmeta, dict):
                    qmeta = {}
                qmeta.pop("token_router", None)
                conn.execute(
                    """UPDATE credentials
                       SET status=?, last_validated_at=?, last_used_at=?, last_error_code=?,
                           last_error_message_safe=NULL, reset_at=NULL, consecutive_failures=0,
                           quota_metadata=?, updated_at=?
                       WHERE id=?""",
                    (
                        providers.STATE_VALID,
                        now,
                        now,
                        str(http_status),
                        json.dumps(qmeta, ensure_ascii=False),
                        now,
                        cred_id,
                    ),
                )
            else:
                conn.execute("UPDATE credentials SET last_used_at=? WHERE id=?", (now, cred_id))
            conn.commit()
        finally:
            conn.close()

    if migrated_from:
        prov = providers.get_provider(provider_id)
        prov_name = (prov or {}).get("name") or provider_id
        first = migrated_from[0]
        reset_info = ""
        if first.get("reset_at"):
            reset_info = " (anterior retorna após %s)" % first["reset_at"]
        elif first.get("is_permanent"):
            reset_info = " (anterior colocado em quarentena)"
        notifications.notify(
            title="Failover de token em %s" % prov_name,
            message_safe="%s atingiu %s; migrado automaticamente para %s%s." % (
                first.get("label") or "token anterior",
                first.get("state") or "expiracao/cota",
                (credential or {}).get("label") or "próximo token",
                reset_info,
            ),
            severity="info",
            provider_id=provider_id,
            credential_id=cred_id,
            model_id=model_id,
        )
        if sync_addon:
            try:
                from . import proxy_manager
                proxy_manager.write_addon_models()
            except Exception:
                pass


def manual_migrate_provider_token(
    provider_id: str,
    reason: str = "manual_rotation",
    from_credential_id: str | None = None,
    cooldown_seconds: int = 300,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Migra manualmente o token ativo de um fornecedor para o proximo elegivel na fila."""
    with _LOCK:
        prov = providers.get_provider(provider_id)
        if not prov:
            raise KeyError("Fornecedor nao encontrado")
        ref_now = _now_utc(now)
        plan = plan_provider_route(provider_id, now=ref_now, include_raw=True)
        ordered = plan.get("ordered_rows") or []
        if not ordered:
            return {
                "ok": False,
                "error": "no_eligible_tokens",
                "message": "Nenhum token elegível disponível em %s." % prov["name"],
                "plan": plan_provider_route(provider_id, now=ref_now),
            }
        source_cred = None
        if from_credential_id:
            source_cred = next((c for c in ordered if c["id"] == from_credential_id), None)
        if source_cred is None:
            source_cred = ordered[0]
        remaining = [c for c in ordered if c["id"] != source_cred["id"]]
        if not remaining:
            return {
                "ok": False,
                "error": "no_backup_token",
                "message": "Não há outro token elegível em %s para migrar." % prov["name"],
                "plan": plan_provider_route(provider_id, now=ref_now),
            }
        target_cred = remaining[0]
        # Ajusta prioridades/cooldown para que target assuma imediatamente como principal
        cd_sec = max(30, min(int(cooldown_seconds or 300), 86400))
        reset_dt = ref_now + timedelta(seconds=cd_sec)
        exp = {
            "provider_id": provider_id,
            "state": providers.STATE_RATE_LIMITED if reason == "manual_rotation" else reason,
            "is_permanent": reason in PERMANENT_EXPIRY_STATES,
            "reset_at": None if reason in PERMANENT_EXPIRY_STATES else reset_dt.isoformat(timespec="seconds"),
            "cooldown_seconds": 0 if reason in PERMANENT_EXPIRY_STATES else cd_sec,
            "source": "manual_migration",
            "quota_reset_mode": plan["profile"]["quota_reset_mode"],
        }
        # Se rotacao manual simples, troca a prioridade para promover o alvo sem marcar erro no anterior
        if reason == "manual_rotation":
            conn = db.connect()
            try:
                src_p = int(source_cred.get("priority") or 1)
                tgt_p = int(target_cred.get("priority") or 2)
                max_p = int(
                    conn.execute(
                        "SELECT COALESCE(MAX(priority), 0) FROM credentials WHERE provider_id=?",
                        (provider_id,),
                    ).fetchone()[0] or 0
                )
                new_src_p = max(max_p + 1, tgt_p + 1)
                new_tgt_p = min(src_p, tgt_p)
                ts = db.now_iso()
                conn.execute("UPDATE credentials SET priority=?, updated_at=? WHERE id=?", (new_tgt_p, ts, target_cred["id"]))
                conn.execute("UPDATE credentials SET priority=?, updated_at=? WHERE id=?", (new_src_p, ts, source_cred["id"]))
                conn.commit()
            finally:
                conn.close()
            exp["reset_at"] = None
            exp["cooldown_seconds"] = 0
            detail = "Rotação manual de prioridade: %s → %s" % (source_cred.get("label"), target_cred.get("label"))
        else:
            _update_credential_with_expiration(
                source_cred["id"],
                state=exp["state"],
                http_status=401 if exp["is_permanent"] else 429,
                message="Migrado (%s)" % reason,
                expiration=exp,
            )
            detail = "Migração por %s: %s → %s" % (reason, source_cred.get("label"), target_cred.get("label"))

        mig = _persist_migration_event(
            provider_id=provider_id,
            provider_name=prov["name"],
            from_cred=source_cred,
            to_cred=target_cred,
            reason_state=reason,
            http_status=None,
            detail_safe=detail,
            expiration=exp,
            outcome="migrated",
        )
        try:
            from . import proxy_manager
            proxy_manager.write_addon_models()
        except Exception:
            pass
        return {
            "ok": True,
            "message": "Token migrado em %s: %s → %s." % (prov["name"], source_cred.get("label"), target_cred.get("label")),
            "migration": mig,
            "plan": plan_provider_route(provider_id, now=ref_now),
        }


def recover_provider_cooldowns(provider_id: str, include_quarantined: bool = False) -> dict[str, Any]:
    """Libera cooldowns (e opcionalmente quarentenas) de um fornecedor para nova tentativa."""
    prov = providers.get_provider(provider_id)
    if not prov:
        raise KeyError("Fornecedor nao encontrado")
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT * FROM credentials WHERE provider_id=? AND enabled=1",
            (provider_id,),
        ).fetchall()
        recovered = 0
        ts = db.now_iso()
        for r in rows:
            d = db.row_to_dict(r)
            st = str(d.get("status") or "").lower()
            if st in (providers.STATE_VALID, providers.STATE_UNTESTED, ""):
                continue
            if not include_quarantined and st in PERMANENT_EXPIRY_STATES:
                continue
            qmeta = db.json_load(d.get("quota_metadata"), {})
            if not isinstance(qmeta, dict):
                qmeta = {}
            qmeta.pop("token_router", None)
            conn.execute(
                """UPDATE credentials
                   SET status=?, reset_at=NULL, consecutive_failures=0,
                       quota_metadata=?, updated_at=?
                   WHERE id=?""",
                (providers.STATE_UNTESTED, json.dumps(qmeta, ensure_ascii=False), ts, d["id"]),
            )
            recovered += 1
        if recovered > 0:
            providers._recover_models_after_credential_change(conn, provider_id, ts)
        conn.commit()
    finally:
        conn.close()
    return {
        "ok": True,
        "provider_id": provider_id,
        "recovered": recovered,
        "plan": plan_provider_route(provider_id),
    }


def list_migrations(provider_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    """Lista historico recente de migracoes de tokens."""
    lim = max(1, min(int(limit or 50), 200))
    conn = db.connect()
    try:
        _ensure_migrations_table(conn)
        if provider_id:
            rows = conn.execute(
                "SELECT * FROM token_migrations WHERE provider_id=? ORDER BY id DESC LIMIT ?",
                (provider_id, lim),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM token_migrations ORDER BY id DESC LIMIT ?",
                (lim,),
            ).fetchall()
        return [db.row_to_dict(r) for r in rows]
    finally:
        conn.close()


def routing_overview(limit_migrations: int = 30, now: datetime | None = None) -> dict[str, Any]:
    """Resumo completo do motor de direcionamento de tokens para todos os fornecedores com credenciais."""
    ref_now = _now_utc(now)
    conn = db.connect()
    try:
        prov_ids = [
            r["provider_id"]
            for r in conn.execute(
                "SELECT DISTINCT provider_id FROM credentials ORDER BY provider_id"
            ).fetchall()
        ]
    finally:
        conn.close()
    plans: dict[str, dict[str, Any]] = {}
    totals = {
        "providers_with_tokens": 0,
        "total_tokens": 0,
        "eligible_tokens": 0,
        "cooldown_tokens": 0,
        "quarantined_tokens": 0,
        "providers_ready": 0,
        "providers_with_backup": 0,
        "providers_exhausted": 0,
    }
    for pid in prov_ids:
        pl = plan_provider_route(pid, now=ref_now)
        plans[pid] = pl
        totals["providers_with_tokens"] += 1
        totals["total_tokens"] += pl["total_enabled"]
        totals["eligible_tokens"] += pl["eligible_count"]
        totals["cooldown_tokens"] += pl["cooldown_count"]
        totals["quarantined_tokens"] += pl["quarantined_count"]
        if pl["active_credential"]:
            totals["providers_ready"] += 1
        elif pl["total_enabled"] > 0:
            totals["providers_exhausted"] += 1
        if pl["next_credential"]:
            totals["providers_with_backup"] += 1
    return {
        "generated_at": ref_now.isoformat(timespec="seconds"),
        "totals": totals,
        "providers": plans,
        "migrations": list_migrations(limit=limit_migrations),
    }
