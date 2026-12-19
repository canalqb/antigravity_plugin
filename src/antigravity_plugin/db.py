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
    created_at TEXT NOT NULL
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
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str = "") -> str:
    return (prefix + "_" if prefix else "") + uuid.uuid4().hex[:16]


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(paths.db_path()), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    with _LOCK:
        conn = connect()
        try:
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
        "models_url": "https://huggingface.co/api/models?limit=100&sort=downloads&filter=text-generation",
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
]

DEFAULT_SETTINGS = {
    "access_port": "50999",
    "bind_address": "127.0.0.1",
    "web_port": "50998",
    "start_with_windows": "1",
    "start_minimized": "1",
    "notification_policy": "all",
    "sync_interval": "360",
    "addon_path": "",
    "addon_data_dir": "",
    "tray_click_action": "open_ui",
    "settings_version": "1",
    "installed_version": "",
    "last_sync_summary": "",
    "addon_conversion_done": "0",
}


def _seed_defaults() -> None:
    conn = connect()
    try:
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
            conn.execute(
                """INSERT OR IGNORE INTO providers
                (id, name, provider_type, base_url, models_url, auth_type, auth_header, auth_prefix,
                 api_format, enabled, sync_enabled, builtin, docs_url, notes, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,1,1,1,?,?,?,?)""",
                (
                    p["id"], p["name"], p["provider_type"], p["base_url"], p["models_url"],
                    p.get("auth_type", "bearer"), p.get("auth_header", "Authorization"),
                    p.get("auth_prefix", "Bearer "), p.get("api_format", "openai"),
                    p.get("docs_url", ""), p.get("notes", ""), ts, ts,
                ),
            )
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
