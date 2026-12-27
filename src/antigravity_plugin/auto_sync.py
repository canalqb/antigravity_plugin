"""Verificacao periodica automatica de fornecedores e modelos.

Usa providers.sync_all(origin='agendada'): adiciona modelos novos, atualiza os
existentes e marca os que sumiram como 'unavailable' apos duas sincronizacoes
bem-sucedidas (remocao reversivel; retest_unavailable_models pode restaura-los).
Nenhum modelo e excluido do banco automaticamente.
"""
from __future__ import annotations

import threading
from typing import Any

from . import db, opencode_integration, providers, proxy_manager

DEFAULT_INTERVAL_MINUTES = 360
MIN_INTERVAL_MINUTES = 15


def enabled() -> bool:
    return (db.get_setting("auto_sync_enabled", "1") or "1").strip().lower() not in ("0", "false", "no", "off")


def set_enabled(value: bool) -> None:
    db.set_setting("auto_sync_enabled", "1" if value else "0", "auto_sync")


def interval_minutes() -> int:
    try:
        minutes = int(db.get_setting("sync_interval", str(DEFAULT_INTERVAL_MINUTES)) or DEFAULT_INTERVAL_MINUTES)
    except (TypeError, ValueError):
        minutes = DEFAULT_INTERVAL_MINUTES
    return max(MIN_INTERVAL_MINUTES, min(24 * 60, minutes))


def set_interval(minutes: int) -> None:
    bounded = max(MIN_INTERVAL_MINUTES, min(24 * 60, int(minutes)))
    db.set_setting("sync_interval", str(bounded), "auto_sync")


def status() -> dict[str, Any]:
    return {
        "enabled": enabled(),
        "interval_minutes": interval_minutes(),
        "last_run": db.get_setting("last_auto_sync_at", ""),
        "last_summary": db.get_setting("last_auto_sync_summary", ""),
        "policy": "adiciona e atualiza modelos; ausentes ficam unavailable (reversivel), nunca excluidos",
    }


def run_once(origin: str = "agendada") -> dict[str, Any]:
    """Executa uma verificacao completa e registra horario/resultado sem expor segredos."""
    result: dict[str, Any] = {"ok": True, "origin": origin, "summary": "", "addon_synced": False,
                              "opencode_synced": False, "error": ""}
    try:
        sync = providers.sync_all(origin=origin)
        result["summary"] = str(sync.get("summary") or "")[:1000]
    except Exception as exc:
        result.update({"ok": False, "error": "falha na sincronizacao (%s)" % type(exc).__name__})
        db.set_setting("last_auto_sync_at", db.now_iso(), "auto_sync")
        db.set_setting("last_auto_sync_summary", result["error"], "auto_sync")
        return result
    try:
        proxy_manager.write_addon_models()
        result["addon_synced"] = True
    except Exception:
        pass
    try:
        opencode_integration.sync_from_antigravity(origin=origin)
        result["opencode_synced"] = True
    except Exception:
        pass
    db.set_setting("last_auto_sync_at", db.now_iso(), "auto_sync")
    db.set_setting("last_auto_sync_summary", result["summary"] or "sincronizacao concluida", "auto_sync")
    return result


def loop(stop_event: threading.Event, poll_seconds: float = 60.0, initial_delay: float | None = None) -> None:
    """Worker do servidor local: roda apenas quando habilitado, respeitando o intervalo."""
    delay = float(initial_delay if initial_delay is not None else interval_minutes() * 60)
    if stop_event.wait(delay):
        return
    while not stop_event.is_set():
        if enabled():
            try:
                run_once()
            except Exception:
                pass
        # checa a cada minuto para respeitar mudancas de intervalo/habilitacao sem reiniciar
        deadline = interval_minutes() * 60
        waited = 0.0
        while waited < deadline and not stop_event.is_set():
            step = min(poll_seconds, deadline - waited)
            if stop_event.wait(step):
                return
            waited += step
