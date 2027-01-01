"""Banco local SQLite do Antigravity plugin canalqb."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from . import paths

_LOCK = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS providers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    provider_type TEXT NOT NULL DEFAULT 'cloud',
    base_url TEXT NOT NULL DEFAULT '',
    models_url TEXT NOT NULL DEFAULT '',
    auth_type TEXT NOT NULL DEFAULT 'bearer',
    auth_header TEXT NOT NULL DEFAULT 'Authorization',
    auth_prefix TEXT NOT NULL DEFAULT 'Bearer ',
    default_headers TEXT NOT NULL DEFAULT '{}',
    default_payload TEXT NOT NULL DEFAULT '{}',
    api_format TEXT NOT NULL DEFAULT 'openai',
    enabled INTEGER NOT NULL DEFAULT 1,
    sync_enabled INTEGER NOT NULL DEFAULT 1,
    last_sync_at TEXT,
    sync_status TEXT,
    builtin INTEGER NOT NULL DEFAULT 0,
    docs_url TEXT NOT NULL DEFAULT '',
    token_url TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS credentials (
    id TEXT PRIMARY KEY,
    provider_id TEXT NOT NULL,
    label TEXT NOT NULL,
    secret TEXT NOT NULL DEFAULT '',
    secret_mask TEXT NOT NULL DEFAULT '',
    priority INTEGER NOT NULL DEFAULT 10,
    status TEXT NOT NULL DEFAULT 'untested',
    last_validated_at TEXT,
    last_used_at TEXT,
    last_error_code TEXT,
    last_error_message_safe TEXT,
    quota_metadata TEXT NOT NULL DEFAULT '{}',
    reset_at TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS models (
    id TEXT PRIMARY KEY,
    provider_id TEXT NOT NULL,
    external_model_id TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    capabilities TEXT NOT NULL DEFAULT '[]',
    context_window INTEGER,
    input_limit INTEGER,
    output_limit INTEGER,
    pricing_metadata TEXT NOT NULL DEFAULT '{}',
    availability_status TEXT NOT NULL DEFAULT 'available',
    source_metadata TEXT NOT NULL DEFAULT '{}',
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    last_verified_at TEXT,
    missing_sync_count INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    tested INTEGER NOT NULL DEFAULT 0,
    test_status TEXT NOT NULL DEFAULT '',
    show_in_antigravity INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(provider_id, external_model_id)
);

CREATE TABLE IF NOT EXISTS model_configurations (
    id TEXT PRIMARY KEY,
    model_id TEXT NOT NULL UNIQUE,
    credential_policy TEXT NOT NULL DEFAULT 'auto',
    invoke_url TEXT NOT NULL DEFAULT '',
    stream INTEGER NOT NULL DEFAULT 0,
    payload TEXT NOT NULL DEFAULT '{}',
    model_parameter TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'enabled',
    headers TEXT NOT NULL DEFAULT '{}',
    timeout INTEGER NOT NULL DEFAULT 1800000,
    connect_timeout INTEGER NOT NULL DEFAULT 30,
    read_timeout INTEGER NOT NULL DEFAULT 1800,
    token_limits TEXT NOT NULL DEFAULT '{}',
    advanced_parameters TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    version INTEGER NOT NULL DEFAULT 1,
    custom_config INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_preferences (
    id TEXT PRIMARY KEY,
    task_type TEXT NOT NULL UNIQUE,
    primary_model_id TEXT,
    fallback_model_ids TEXT NOT NULL DEFAULT '[]',
    credential_policy TEXT NOT NULL DEFAULT 'auto',
    automatic_failover INTEGER NOT NULL DEFAULT 1,
    allow_cross_provider INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS usage_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider_id TEXT,
    credential_id TEXT,
    model_id TEXT,
    request_id TEXT,
    timestamp TEXT NOT NULL,
    input_tokens INTEGER,
    output_tokens INTEGER,
    total_tokens INTEGER,
    latency_ms INTEGER,
    status_code INTEGER,
    error_category TEXT,
    estimated_cost REAL,
    failover_attempt INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS sync_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider_id TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    models_added INTEGER NOT NULL DEFAULT 0,
    models_updated INTEGER NOT NULL DEFAULT 0,
    models_unavailable INTEGER NOT NULL DEFAULT 0,
    error_safe TEXT
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider_id TEXT,
    credential_id TEXT,
    model_id TEXT,
    severity TEXT NOT NULL DEFAULT 'info',
    title TEXT NOT NULL,
    message_safe TEXT NOT NULL,
    action_required INTEGER NOT NULL DEFAULT 0,
    read INTEGER NOT NULL DEFAULT 0,
    shown INTEGER NOT NULL DEFAULT 0,
    auto_revalidate INTEGER NOT NULL DEFAULT 0,
    next_validation_at TEXT,
    last_validation_at TEXT,
    resolved_at TEXT,
    delete_after TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notification_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    notification_id INTEGER NOT NULL,
    kind TEXT NOT NULL DEFAULT 'info',
    message_safe TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(notification_id) REFERENCES notifications(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL,
    old_value_safe TEXT,
    new_value_safe TEXT,
    changed_at TEXT NOT NULL,
    origin TEXT NOT NULL DEFAULT 'ui'
);

CREATE TABLE IF NOT EXISTS report_otp_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email_hash TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    code_hash TEXT NOT NULL DEFAULT '',
    salt TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    used_at TEXT,
    last_sent_at TEXT NOT NULL DEFAULT '',
    ip_hash TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS report_sessions (
    token_hash TEXT PRIMARY KEY,
    email_hash TEXT NOT NULL,
    email_enc TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    csrf_token TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS report_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    ip_hash TEXT NOT NULL DEFAULT '',
    email_hash TEXT NOT NULL DEFAULT '',
    detail_safe TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email_hash TEXT NOT NULL,
    tab TEXT NOT NULL,
    description TEXT NOT NULL,
    delivery_status TEXT NOT NULL DEFAULT 'sent',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS token_migrations (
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
);
CREATE INDEX IF NOT EXISTS idx_token_migrations_prov_time ON token_migrations(provider_id, created_at DESC);

"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def new_id(prefix: str = "") -> str:
    return (prefix + "_" if prefix else "") + uuid.uuid4().hex[:16]


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(paths.db_path()), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA cache_size=-4000")
    return conn


def init_db() -> None:
    with _LOCK:
        conn = connect()
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)
            conn.commit()
        finally:
            conn.close()
        _seed_defaults()


BUILTIN_PROVIDERS = [
    {
        "id": "nvidia",
        "name": "NVIDIA NIM",
        "provider_type": "cloud",
        "base_url": "https://integrate.api.nvidia.com/v1",
        "models_url": "https://integrate.api.nvidia.com/v1/models",
        "auth_type": "bearer",
        "api_format": "openai",
        "docs_url": "https://build.nvidia.com/models?filters=nimType%3Anim_type_preview",
        "notes": "Modelos NIM hospedados na API NVIDIA (build.nvidia.com).",
    },
    {
        "id": "tokenrouter",
        "name": "TokenRouter",
        "provider_type": "gateway",
        "base_url": "https://api.tokenrouter.com/v1",
        "models_url": "https://api.tokenrouter.com/v1/models",
        "auth_type": "bearer",
        "api_format": "openai",
        "docs_url": "https://www.tokenrouter.com/docs",
        "notes": "Gateway OpenAI-compativel TokenRouter.",
    },
    {
        "id": "openrouter",
        "name": "OpenRouter",
        "provider_type": "cloud",
        "base_url": "https://openrouter.ai/api/v1",
        "models_url": "https://openrouter.ai/api/v1/models",
        "auth_type": "bearer",
        "api_format": "openai",
        "docs_url": "https://openrouter.ai/docs",
        "notes": "Catalogo publico; a chave e usada na inferencia.",
    },
    {
        "id": "huggingface",
        "name": "Hugging Face",
        "provider_type": "cloud",
        "base_url": "https://router.huggingface.co/v1",
        "models_url": "https://router.huggingface.co/v1/models",
        "auth_type": "bearer",
        "api_format": "openai",
        "docs_url": "https://huggingface.co/docs/inference-providers/index",
        "notes": "Inference Providers via roteador OpenAI-compativel.",
    },
    {
        "id": "ollama",
        "name": "Ollama local",
        "provider_type": "local",
        "base_url": "http://127.0.0.1:11434/v1",
        "models_url": "http://127.0.0.1:11434/api/tags",
        "auth_type": "none",
        "auth_header": "",
        "auth_prefix": "",
        "api_format": "openai",
        "docs_url": "https://docs.ollama.com/",
        "notes": "Modelos instalados localmente; funciona offline.",
    },
    {"id": "groq", "name": "GroqCloud", "provider_type": "cloud", "base_url": "https://api.groq.com/openai/v1", "models_url": "https://api.groq.com/openai/v1/models", "auth_type": "bearer", "docs_url": "https://console.groq.com/docs/models", "notes": "Inferencia rapida; cota gratuita sujeita a regras do provedor."},
    {"id": "google", "name": "Google AI Studio (Gemini)", "provider_type": "cloud", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai", "models_url": "https://generativelanguage.googleapis.com/v1beta/openai/models", "auth_type": "bearer", "docs_url": "https://ai.google.dev/gemini-api/docs/models", "notes": "API compativel com OpenAI do Google AI Studio."},
    {"id": "cloudflare", "name": "Cloudflare Workers AI", "provider_type": "cloud", "base_url": "https://api.cloudflare.com/client/v4/accounts/SEU_ACCOUNT_ID/ai/v1", "models_url": "https://api.cloudflare.com/client/v4/accounts/SEU_ACCOUNT_ID/ai/v1/models", "auth_type": "bearer", "docs_url": "https://developers.cloudflare.com/workers-ai/models/", "notes": "Troque SEU_ACCOUNT_ID pelo ID da conta Cloudflare (Editar fornecedor)."},
    {"id": "mistral", "name": "Mistral AI", "provider_type": "cloud", "base_url": "https://api.mistral.ai/v1", "models_url": "https://api.mistral.ai/v1/models", "auth_type": "bearer", "docs_url": "https://docs.mistral.ai/getting-started/models/", "notes": "Modelos proprios Mistral."},
    {"id": "sambanova", "name": "SambaNova Cloud", "provider_type": "cloud", "base_url": "https://api.sambanova.ai/v1", "models_url": "https://api.sambanova.ai/v1/models", "auth_type": "bearer", "docs_url": "https://cloud.sambanova.ai/apis", "notes": "Modelos de grande porte."},
    {"id": "cohere", "name": "Cohere", "provider_type": "cloud", "base_url": "https://api.cohere.ai/compatibility/v1", "models_url": "https://api.cohere.ai/compatibility/v1/models", "auth_type": "bearer", "docs_url": "https://docs.cohere.com/docs/models", "notes": "Endpoint de compatibilidade OpenAI."},
    {"id": "cerebras", "name": "Cerebras", "provider_type": "cloud", "base_url": "https://api.cerebras.ai/v1", "models_url": "https://api.cerebras.ai/v1/models", "auth_type": "bearer", "docs_url": "https://cloud.cerebras.ai/", "notes": "Inferencia rapida; acesso de avaliacao."},
    {"id": "github", "name": "GitHub Models", "provider_type": "cloud", "base_url": "https://models.github.ai/inference", "models_url": "https://models.github.ai/catalog/models", "auth_type": "bearer", "docs_url": "https://github.com/marketplace/models", "notes": "Listado como descontinuado em julho de 2026; endpoint sujeito a mudanca."},
    {"id": "siliconflow", "name": "SiliconFlow", "provider_type": "cloud", "base_url": "https://api.siliconflow.com/v1", "models_url": "https://api.siliconflow.com/v1/models", "auth_type": "bearer", "docs_url": "https://cloud.siliconflow.com/models", "notes": "Diversidade de modelos open-weight."},
    {"id": "together", "name": "Together AI", "provider_type": "cloud", "base_url": "https://api.together.xyz/v1", "models_url": "https://api.together.xyz/v1/models", "auth_type": "bearer", "docs_url": "https://www.together.ai/models", "notes": "Credito promocional quando existente; verifique a conta."},
    {"id": "replicate", "name": "Replicate", "provider_type": "cloud", "base_url": "https://api.replicate.com/v1", "models_url": "https://api.replicate.com/v1/models", "auth_type": "bearer", "docs_url": "https://replicate.com/explore", "notes": "API de modelos e execucoes."},
    {"id": "chutes", "name": "Chutes AI", "provider_type": "cloud", "base_url": "https://llm.chutes.ai/v1", "models_url": "https://llm.chutes.ai/v1/models", "auth_type": "bearer", "docs_url": "https://chutes.ai/app", "notes": "Acesso gratuito nao confirmado atualmente."},
    {"id": "ai21", "name": "AI21 Labs", "provider_type": "cloud", "base_url": "https://api.ai21.com/studio/v1", "models_url": "https://api.ai21.com/studio/v1/models", "auth_type": "bearer", "docs_url": "https://docs.ai21.com/", "notes": "Modelos Jamba."},
    {"id": "ovhcloud", "name": "OVHcloud AI Endpoints", "provider_type": "cloud", "base_url": "https://endpoints.ai.cloud.ovh.net/api/openai_compat/v1", "models_url": "https://endpoints.ai.cloud.ovh.net/api/openai_compat/v1/models", "auth_type": "bearer", "docs_url": "https://endpoints.ai.cloud.ovh.net/", "notes": "Endpoints de IA da OVHcloud."},
    {"id": "vercel", "name": "Vercel AI Gateway", "provider_type": "gateway", "base_url": "https://ai-gateway.vercel.sh/v1", "models_url": "https://ai-gateway.vercel.sh/v1/models", "auth_type": "bearer", "docs_url": "https://vercel.com/ai-gateway/models", "notes": "Gateway; cotas dependem do plano."},
    {"id": "zai", "name": "Z.AI / Zhipu", "provider_type": "cloud", "base_url": "https://api.z.ai/api/paas/v4", "models_url": "https://api.z.ai/api/paas/v4/models", "auth_type": "bearer", "docs_url": "https://docs.z.ai/", "notes": "Modelos GLM."},
    {"id": "aionlabs", "name": "Aion Labs", "provider_type": "cloud", "base_url": "", "models_url": "", "auth_type": "bearer", "docs_url": "https://aionlabs.ai/", "notes": "Endpoint conforme documentacao; use Editar fornecedor para configurar."},
    {"id": "llm7", "name": "LLM7", "provider_type": "cloud", "base_url": "https://api.llm7.io/v1", "models_url": "https://api.llm7.io/v1/models", "auth_type": "bearer", "docs_url": "https://llm7.io/", "notes": "Acesso gratuito sujeito a limites."},
    {"id": "aimlapi", "name": "AI/ML API", "provider_type": "gateway", "base_url": "https://api.aimlapi.com/v1", "models_url": "https://api.aimlapi.com/v1/models", "auth_type": "bearer", "docs_url": "https://aimlapi.com/models", "notes": "Gateway com varios modelos."},
    {"id": "deepinfra", "name": "DeepInfra", "provider_type": "cloud", "base_url": "https://api.deepinfra.com/v1/openai", "models_url": "https://api.deepinfra.com/v1/openai/models", "auth_type": "bearer", "docs_url": "https://deepinfra.com/models", "notes": "Modelos open-weight."},
    {"id": "fireworks", "name": "Fireworks AI", "provider_type": "cloud", "base_url": "https://api.fireworks.ai/inference/v1", "models_url": "https://api.fireworks.ai/inference/v1/models", "auth_type": "bearer", "docs_url": "https://fireworks.ai/models", "notes": "Inferencia de modelos abertos."},
    {"id": "novita", "name": "Novita AI", "provider_type": "cloud", "base_url": "https://api.novita.ai/v3/openai", "models_url": "https://api.novita.ai/v3/openai/models", "auth_type": "bearer", "docs_url": "https://novita.ai/models", "notes": "Catalogo de modelos variados."},
    {"id": "lepton", "name": "Lepton AI", "provider_type": "cloud", "base_url": "https://api.lepton.ai/v1", "models_url": "https://api.lepton.ai/v1/models", "auth_type": "bearer", "docs_url": "https://www.lepton.ai/", "notes": "Confirme o endpoint na documentacao."},
    {"id": "hyperbolic", "name": "Hyperbolic", "provider_type": "cloud", "base_url": "https://api.hyperbolic.xyz/v1", "models_url": "https://api.hyperbolic.xyz/v1/models", "auth_type": "bearer", "docs_url": "https://docs.hyperbolic.xyz/", "notes": "Inferencia e GPU."},
    {"id": "friendli", "name": "FriendliAI", "provider_type": "cloud", "base_url": "https://api.friendli.ai/serverless/v1", "models_url": "https://api.friendli.ai/serverless/v1/models", "auth_type": "bearer", "docs_url": "https://friendli.ai/models", "notes": "Inferencia serverless."},
    {"id": "nebius", "name": "Nebius AI Studio", "provider_type": "cloud", "base_url": "https://api.studio.nebius.com/v1", "models_url": "https://api.studio.nebius.com/v1/models", "auth_type": "bearer", "docs_url": "https://docs.nebius.com/", "notes": "Modelos abertos."},
    {"id": "infermatic", "name": "Infermatic", "provider_type": "cloud", "base_url": "https://api.infermatic.ai/v1", "models_url": "https://api.infermatic.ai/v1/models", "auth_type": "bearer", "docs_url": "https://infermatic.ai/", "notes": "Confirme o endpoint na documentacao."},
    {"id": "kilo", "name": "Kilo AI Gateway", "provider_type": "gateway", "base_url": "", "models_url": "", "auth_type": "bearer", "docs_url": "https://kilo.ai/docs", "notes": "Gateway; configure o endpoint em Editar fornecedor."},
    {"id": "requesty", "name": "Requesty", "provider_type": "gateway", "base_url": "https://router.requesty.ai/v1", "models_url": "https://router.requesty.ai/v1/models", "auth_type": "bearer", "docs_url": "https://www.requesty.ai/", "notes": "Gateway multi-fornecedor."},
    {"id": "portkey", "name": "Portkey", "provider_type": "gateway", "base_url": "", "models_url": "", "auth_type": "bearer", "docs_url": "https://portkey.ai/docs", "notes": "Gateway; configure o endpoint em Editar fornecedor."},
    {"id": "litellm", "name": "LiteLLM", "provider_type": "gateway", "base_url": "", "models_url": "", "auth_type": "bearer", "docs_url": "https://docs.litellm.ai/", "notes": "Gateway open-source; configure a URL do seu servidor."},
    {"id": "hetzner", "name": "Hetzner Inference API", "provider_type": "cloud", "base_url": "https://inference.hetzner.com/api/v1", "models_url": "https://inference.hetzner.com/api/v1/models", "auth_type": "bearer", "docs_url": "https://inference.hetzner.com/", "notes": "API experimental com cota gratuita sujeita a alteracoes."},
    {"id": "anthropic", "name": "Anthropic", "provider_type": "cloud", "base_url": "https://api.anthropic.com/v1", "models_url": "https://api.anthropic.com/v1/models", "auth_type": "x-api-key", "auth_header": "x-api-key", "auth_prefix": "", "api_format": "anthropic", "docs_url": "https://docs.anthropic.com/en/docs/about-claude/models", "notes": "Formato Anthropic; credito inicial eventual, uso posterior pago."},
    {"id": "openai", "name": "OpenAI", "provider_type": "cloud", "base_url": "https://api.openai.com/v1", "models_url": "https://api.openai.com/v1/models", "auth_type": "bearer", "docs_url": "https://platform.openai.com/docs/models", "notes": "API paga; sem cota gratuita recorrente garantida."},
    {"id": "deepseek", "name": "DeepSeek API", "provider_type": "cloud", "base_url": "https://api.deepseek.com/v1", "models_url": "https://api.deepseek.com/v1/models", "auth_type": "bearer", "docs_url": "https://api-docs.deepseek.com/", "notes": "API paga; sem cota gratuita recorrente confirmada."},
    {"id": "xai", "name": "xAI / Grok API", "provider_type": "cloud", "base_url": "https://api.x.ai/v1", "models_url": "https://api.x.ai/v1/models", "auth_type": "bearer", "docs_url": "https://docs.x.ai/", "notes": "API paga."},
    {"id": "tryflama", "name": "AI by TryFlama", "provider_type": "custom", "base_url": "", "models_url": "", "auth_type": "bearer", "docs_url": "https://ai.tryflama.com/", "notes": "API gratuita declarada; configure o endpoint em Editar fornecedor."},
]

DEFAULT_SETTINGS = {
    "access_port": "50999",
    "bind_address": "127.0.0.1",
    "web_port": "50998",
    "start_with_windows": "1",
    "start_minimized": "1",
    "notification_policy": "all",
    "sync_interval": "360",
    "unavailable_retest_interval_min": "60",
    "addon_path": "",
    "addon_data_dir": "",
    "tray_click_action": "open_ui",
    "settings_version": "1",
    "installed_version": "",
    "last_sync_summary": "",
    "addon_conversion_done": "0",
    "antigravity_models_curated": "1",
    "antigravity_auto_defaults_done": "0",
    "site_url": "https://antigravity.canalqb.com.br/",
}


# Link onde o usuario obtem o token/API key de cada fornecedor integrado.
TOKEN_URLS = {
    "nvidia": "https://build.nvidia.com/",
    "tokenrouter": "https://www.tokenrouter.com/docs/authentication",
    "openrouter": "https://openrouter.ai/settings/keys",
    "huggingface": "https://huggingface.co/settings/tokens",
    "ollama": "",
    "groq": "https://console.groq.com/keys",
    "google": "https://aistudio.google.com/apikey",
    "cloudflare": "https://dash.cloudflare.com/",
    "mistral": "https://console.mistral.ai/",
    "sambanova": "https://cloud.sambanova.ai/",
    "cohere": "https://dashboard.cohere.com/api-keys",
    "cerebras": "https://cloud.cerebras.ai/",
    "github": "https://github.com/marketplace/models",
    "siliconflow": "https://cloud.siliconflow.com/",
    "together": "https://api.together.ai/settings/api-keys",
    "replicate": "https://replicate.com/account/api-tokens",
    "chutes": "https://chutes.ai/",
    "ai21": "https://studio.ai21.com/",
    "ovhcloud": "https://www.ovhcloud.com/",
    "vercel": "https://vercel.com/ai-gateway",
    "zai": "https://open.bigmodel.cn/",
    "aionlabs": "https://aionlabs.ai/",
    "llm7": "https://llm7.io/",
    "aimlapi": "https://aimlapi.com/",
    "deepinfra": "https://deepinfra.com/",
    "fireworks": "https://fireworks.ai/",
    "novita": "https://novita.ai/",
    "lepton": "https://www.lepton.ai/",
    "hyperbolic": "https://app.hyperbolic.xyz/",
    "friendli": "https://friendli.ai/",
    "nebius": "https://studio.nebius.com/",
    "infermatic": "https://infermatic.ai/",
    "kilo": "https://kilo.ai/",
    "requesty": "https://www.requesty.ai/",
    "portkey": "https://portkey.ai/",
    "litellm": "https://www.litellm.ai/",
    "hetzner": "https://console.hetzner.com/",
    "anthropic": "https://console.anthropic.com/",
    "openai": "https://platform.openai.com/api-keys",
    "deepseek": "https://platform.deepseek.com/api_keys",
    "xai": "https://console.x.ai/",
    "tryflama": "https://ai.tryflama.com/",
}


def _seed_defaults() -> None:
    conn = connect()
    try:
        # migracao leve: adiciona coluna token_url em bancos antigos
        cols = [r[1] for r in conn.execute("PRAGMA table_info(providers)").fetchall()]
        if "token_url" not in cols:
            conn.execute("ALTER TABLE providers ADD COLUMN token_url TEXT NOT NULL DEFAULT ''")
        mcols = [r[1] for r in conn.execute("PRAGMA table_info(models)").fetchall()]
        if "show_in_antigravity" not in mcols:
            conn.execute("ALTER TABLE models ADD COLUMN show_in_antigravity INTEGER NOT NULL DEFAULT 0")
        ncols = [r[1] for r in conn.execute("PRAGMA table_info(notifications)").fetchall()]
        for col, ddl in (
            ("auto_revalidate", "INTEGER NOT NULL DEFAULT 0"),
            ("next_validation_at", "TEXT"),
            ("last_validation_at", "TEXT"),
            ("resolved_at", "TEXT"),
            ("delete_after", "TEXT"),
        ):
            if col not in ncols:
                conn.execute("ALTER TABLE notifications ADD COLUMN %s %s" % (col, ddl))
        scols = [r[1] for r in conn.execute("PRAGMA table_info(report_sessions)").fetchall()]
        if scols and "email_enc" not in scols:
            conn.execute("ALTER TABLE report_sessions ADD COLUMN email_enc TEXT NOT NULL DEFAULT ''")
        conn.executescript(
            """CREATE INDEX IF NOT EXISTS idx_credentials_prov_prio
                   ON credentials(provider_id, enabled, priority, created_at);
               CREATE INDEX IF NOT EXISTS idx_models_prov_active
                   ON models(provider_id, enabled, availability_status, show_in_antigravity);
               CREATE INDEX IF NOT EXISTS idx_notifications_read_created
                   ON notifications(read, created_at);
               CREATE INDEX IF NOT EXISTS idx_notification_events_notif
                   ON notification_events(notification_id, id);
               CREATE INDEX IF NOT EXISTS idx_usage_prov_ts
                   ON usage_events(provider_id, timestamp);"""
        )
        for key, val in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO app_settings(key, value) VALUES(?, ?)", (key, val)
            )
        if not get_setting_conn(conn, "addon_path", ""):
            set_setting_conn(conn, "addon_path", str(paths.default_addon_dir()), "system", conn)
        if not get_setting_conn(conn, "addon_data_dir", ""):
            set_setting_conn(conn, "addon_data_dir", str(paths.default_addon_data_dir()), "system", conn)
        if not get_setting_conn(conn, "installed_version", ""):
            set_setting_conn(conn, "installed_version", paths.version(), "system", conn)
        ts = now_iso()
        for p in BUILTIN_PROVIDERS:
            token_url = p.get("token_url") or TOKEN_URLS.get(p["id"], "")
            conn.execute(
                """INSERT OR IGNORE INTO providers
                (id, name, provider_type, base_url, models_url, auth_type, auth_header, auth_prefix,
                 api_format, enabled, sync_enabled, builtin, docs_url, token_url, notes, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,1,1,1,?,?,?,?,?)""",
                (
                    p["id"], p["name"], p["provider_type"], p["base_url"], p["models_url"],
                    p.get("auth_type", "bearer"), p.get("auth_header", "Authorization"),
                    p.get("auth_prefix", "Bearer "), p.get("api_format", "openai"),
                    p.get("docs_url", ""), token_url, p.get("notes", ""), ts, ts,
                ),
            )
            # completa links em registros antigos que ainda estao vazios
            if token_url:
                conn.execute("UPDATE providers SET token_url=? WHERE id=? AND (token_url IS NULL OR token_url='')", (token_url, p["id"]))
            if p.get("docs_url"):
                conn.execute("UPDATE providers SET docs_url=? WHERE id=? AND (docs_url IS NULL OR docs_url='')", (p["docs_url"], p["id"]))
        conn.commit()
    finally:
        conn.close()


def get_setting_conn(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def get_setting(key: str, default: str = "") -> str:
    conn = connect()
    try:
        return get_setting_conn(conn, key, default)
    finally:
        conn.close()


def set_setting_conn(conn: sqlite3.Connection, key: str, value: str, origin: str, write_history: bool = True) -> None:
    old = get_setting_conn(conn, key, None)
    conn.execute("INSERT INTO app_settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
    if write_history and old != str(value):
        conn.execute(
            "INSERT INTO settings_history(key, old_value_safe, new_value_safe, changed_at, origin) VALUES (?,?,?,?,?)",
            (key, old if key not in ("api_key",) else "***", str(value), now_iso(), origin),
        )


def set_setting(key: str, value: str, origin: str = "ui") -> None:
    conn = connect()
    try:
        set_setting_conn(conn, key, value, origin)
        conn.commit()
    finally:
        conn.close()


def get_all_settings() -> dict[str, str]:
    conn = connect()
    try:
        rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
        return {r["key"]: r["value"] for r in rows}
    finally:
        conn.close()


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}


def rows_to_list(rows: Iterable[sqlite3.Row]) -> list[dict[str, Any]]:
    return [row_to_dict(r) for r in rows]


def json_load(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return default
