"""Notificacoes internas do plugin (central + systray)."""
from __future__ import annotations

import sqlite3

from . import db


def notify(
    title: str,
    message_safe: str,
    severity: str = "info",
    provider_id: str | None = None,
    credential_id: str | None = None,
    model_id: str | None = None,
    action_required: bool = False,
    dedupe_minutes: int = 10,
) -> int | None:
    """Registra notificacao; evita enxurrada de eventos identicos recentes."""
    conn = db.connect()
    try:
        if dedupe_minutes > 0:
            row = conn.execute(
                """SELECT id, created_at FROM notifications
                WHERE title=? AND message_safe=? AND COALESCE(provider_id,'')=COALESCE(?,'')
                  AND COALESCE(credential_id,'')=COALESCE(?,'')
                ORDER BY id DESC LIMIT 1""",
                (title, message_safe, provider_id, credential_id),
            ).fetchone()
            if row:
                return int(row["id"])
        cur = conn.execute(
            """INSERT INTO notifications
            (provider_id, credential_id, model_id, severity, title, message_safe, action_required, read, shown, created_at)
            VALUES (?,?,?,?,?,?,?,0,0,?)""",
            (provider_id, credential_id, model_id, severity, title, message_safe,
             1 if action_required else 0, db.now_iso()),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def list_notifications(unread_only: bool = False, limit: int = 100) -> list[dict]:
    conn = db.connect()
    try:
        sql = "SELECT * FROM notifications"
        if unread_only:
            sql += " WHERE read=0"
        sql += " ORDER BY id DESC LIMIT ?"
        rows = conn.execute(sql, (int(limit),)).fetchall()
        return db.rows_to_list(rows)
    finally:
        conn.close()


def unread_count() -> int:
    conn = db.connect()
    try:
        row = conn.execute("SELECT COUNT(*) AS n FROM notifications WHERE read=0").fetchone()
        return int(row["n"]) if row else 0
    finally:
        conn.close()


def mark_read(notification_id: int | None = None, all_items: bool = False) -> int:
    conn = db.connect()
    try:
        if all_items:
            cur = conn.execute("UPDATE notifications SET read=1")
        elif notification_id is not None:
            cur = conn.execute("UPDATE notifications SET read=1 WHERE id=?", (int(notification_id),))
        else:
            return 0
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def mark_shown(notification_id: int) -> None:
    conn = db.connect()
    try:
        conn.execute("UPDATE notifications SET shown=1 WHERE id=?", (int(notification_id),))
        conn.commit()
    finally:
        conn.close()
