"""Notificacoes internas do plugin (central + systray)."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from . import db


def _is_recent(created_at: str | None, minutes: int) -> bool:
    if not created_at or minutes <= 0:
        return False
    try:
        dt = datetime.fromisoformat(created_at)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt) < timedelta(minutes=minutes)
    except (ValueError, TypeError):
        return False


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
            if row and _is_recent(row["created_at"], dedupe_minutes):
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


def purge_read_older_than(hours: float = 24.0) -> int:
    """Remove notificacoes ja lidas com mais de `hours` horas."""
    hours = max(0.0, float(hours))
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    conn = db.connect()
    try:
        rows = conn.execute("SELECT id, created_at FROM notifications WHERE read=1").fetchall()
        to_delete: list[int] = []
        for r in rows:
            raw = r["created_at"]
            if not raw:
                continue
            try:
                dt = datetime.fromisoformat(raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                if dt < cutoff:
                    to_delete.append(int(r["id"]))
            except (ValueError, TypeError):
                continue
        if not to_delete:
            return 0
        placeholders = ",".join("?" for _ in to_delete)
        cur = conn.execute("DELETE FROM notifications WHERE id IN (%s)" % placeholders, to_delete)
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def clear_all() -> int:
    """Remove todas as notificacoes registradas."""
    conn = db.connect()
    try:
        cur = conn.execute("DELETE FROM notifications")
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def delete_notification(notification_id: int) -> bool:
    """Remove uma notificacao individual pelo ID."""
    conn = db.connect()
    try:
        cur = conn.execute("DELETE FROM notifications WHERE id=?", (int(notification_id),))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()
