"""Heartbeat anonimo de presenca (conta apenas instancias ativas, sem dados pessoais)."""
from __future__ import annotations

import json
import os
import threading
import urllib.request
import uuid

from . import db

PRESENCE_URL = os.environ.get(
    "ANTIGRAVITY_PRESENCE_URL", "https://antigravity-presence.qrodrigob.workers.dev"
).rstrip("/")
HEARTBEAT_INTERVAL_SECONDS = 60.0
USER_AGENT = "AntigravityCanalQb-Presence/1.0 (+https://antigravity.canalqb.com.br/)"


def _valid_id(value: str) -> bool:
    value = (value or "").strip().lower()
    return 16 <= len(value) <= 64 and all(c in "0123456789abcdef" for c in value)


def install_id() -> str:
    """Retorna um identificador aleatorio local da instalacao (nao identifica a pessoa)."""
    current = db.get_setting("presence_install_id", "").strip().lower()
    if _valid_id(current):
        return current
    new_id = uuid.uuid4().hex
    db.set_setting("presence_install_id", new_id, "presence")
    return new_id


def heartbeat_url() -> str:
    return PRESENCE_URL.rstrip("/") + "/heartbeat"


def send_heartbeat(url: str | None = None, timeout: float = 10.0) -> bool:
    """Envia apenas um ID aleatorio anonimo; nunca envia nome, e-mail, token ou IP."""
    payload = json.dumps({"id": install_id()}).encode("utf-8")
    req = urllib.request.Request(
        url or heartbeat_url(),
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read(256)
        return True
    except Exception:
        return False


def presence_loop(stop_event: threading.Event, poll_seconds: float = HEARTBEAT_INTERVAL_SECONDS) -> None:
    """Mantem a instalacao contada como ativa enquanto o servico/systray estiver rodando."""
    if stop_event.wait(4.0):
        return
    while not stop_event.is_set():
        try:
            send_heartbeat()
        except Exception:
            pass
        if stop_event.wait(poll_seconds):
            break
