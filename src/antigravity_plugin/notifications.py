"""Notificacoes internas do plugin (central + systray)."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from . import db

REVALIDATE_INTERVAL_HOURS = 1.0
AUTO_DELETE_HOURS = 1.0
REVALIDATE_SUGGESTION = "Possível solução: revalidar o token de acesso."


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _is_recent(created_at: str | None, minutes: int) -> bool:
    dt = _parse_dt(created_at)
    if dt is None or minutes <= 0:
        return False
    return (_now() - dt) < timedelta(minutes=minutes)


def is_problem_notification(
    title: str,
    message_safe: str,
    severity: str = "info",
    provider_id: str | None = None,
    credential_id: str | None = None,
    model_id: str | None = None,
    action_required: bool = False,
) -> bool:
    """Indica se a notificação é um problema ligado a token, modelo ou fornecedor."""
    if (severity or "").lower() not in ("warning", "error") and not action_required:
        return False
    if provider_id or credential_id or model_id:
        return True
    blob = ((title or "") + " " + (message_safe or "")).lower()
    return any(k in blob for k in (
        "token", "credencial", "chave", "api key", "modelo", "model",
        "fornecedor", "provider",
    ))


def _has_active_token_ctx(conn: sqlite3.Connection, provider_id: str | None = None,
                          credential_id: str | None = None, model_id: str | None = None) -> bool:
    """True somente quando o fornecedor/modelo referenciado possui token ativo cadastrado."""
    pid = provider_id
    if not pid and credential_id:
        row = conn.execute(
            "SELECT provider_id FROM credentials WHERE id=?", (credential_id,)
        ).fetchone()
        if row:
            pid = row["provider_id"]
    if not pid and model_id:
        row = conn.execute(
            "SELECT provider_id FROM models WHERE id=?", (model_id,)
        ).fetchone()
        if row:
            pid = row["provider_id"]
    if pid:
        row = conn.execute(
            """SELECT 1 FROM credentials c JOIN providers p ON p.id=c.provider_id
               WHERE c.provider_id=? AND c.enabled=1 AND COALESCE(c.secret,'')<>''
                 AND p.enabled=1 LIMIT 1""",
            (pid,),
        ).fetchone()
        if row:
            return True
    if credential_id:
        row = conn.execute(
            """SELECT 1 FROM credentials c JOIN providers p ON p.id=c.provider_id
               WHERE c.id=? AND c.enabled=1 AND COALESCE(c.secret,'')<>''
                 AND p.enabled=1 LIMIT 1""",
            (credential_id,),
        ).fetchone()
        return bool(row)
    return False


def _backfill_candidates(conn: sqlite3.Connection) -> None:
    """Ativa revalidação só para notificações ligadas a fornecedores/modelos com token."""
    changed = False
    rows = conn.execute(
        "SELECT * FROM notifications WHERE auto_revalidate=0 AND resolved_at IS NULL"
    ).fetchall()
    for r in rows:
        if not is_problem_notification(
            r["title"], r["message_safe"], r["severity"], r["provider_id"],
            r["credential_id"], r["model_id"], bool(r["action_required"]),
        ):
            continue
        if not _has_active_token_ctx(
            conn, r["provider_id"], r["credential_id"], r["model_id"]
        ):
            continue
        created = _parse_dt(r["created_at"]) or _now()
        next_at = _iso(created + timedelta(hours=REVALIDATE_INTERVAL_HOURS))
        conn.execute(
            """UPDATE notifications SET auto_revalidate=1,
               next_validation_at=COALESCE(next_validation_at, ?) WHERE id=?""",
            (next_at, int(r["id"])),
        )
        changed = True
    # Desativa notificações antigas que ficaram sem token ativo (token removido/desativado).
    rows = conn.execute(
        """SELECT id, provider_id, credential_id, model_id FROM notifications
           WHERE auto_revalidate=1 AND resolved_at IS NULL"""
    ).fetchall()
    for r in rows:
        if _has_active_token_ctx(conn, r["provider_id"], r["credential_id"], r["model_id"]):
            continue
        conn.execute(
            """UPDATE notifications SET auto_revalidate=0, next_validation_at=NULL
               WHERE id=?""",
            (int(r["id"]),),
        )
        changed = True
    rows = conn.execute(
        """SELECT id, created_at, provider_id, credential_id, model_id FROM notifications
           WHERE auto_revalidate=1 AND resolved_at IS NULL AND next_validation_at IS NULL"""
    ).fetchall()
    for r in rows:
        if not _has_active_token_ctx(conn, r["provider_id"], r["credential_id"], r["model_id"]):
            continue
        created = _parse_dt(r["created_at"]) or _now()
        conn.execute(
            "UPDATE notifications SET next_validation_at=? WHERE id=?",
            (_iso(created + timedelta(hours=REVALIDATE_INTERVAL_HOURS)), int(r["id"])),
        )
        changed = True
    if changed:
        conn.commit()


def _add_event(notification_id: int, kind: str, message_safe: str,
               created_at: str | None = None) -> None:
    conn = db.connect()
    try:
        exists = conn.execute(
            "SELECT 1 FROM notifications WHERE id=?", (int(notification_id),)
        ).fetchone()
        if not exists:
            return
        conn.execute(
            """INSERT INTO notification_events(notification_id, kind, message_safe, created_at)
               VALUES (?,?,?,?)""",
            (int(notification_id), kind, message_safe, created_at or db.now_iso()),
        )
        conn.commit()
    finally:
        conn.close()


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
    problem = is_problem_notification(
        title, message_safe, severity, provider_id, credential_id, model_id, action_required
    )
    now_dt = _now()
    now_iso = _iso(now_dt)
    conn = db.connect()
    try:
        has_ref = bool(provider_id or credential_id or model_id)
        token_ok = _has_active_token_ctx(conn, provider_id, credential_id, model_id)
        # Fornecedores/modelos sem token ativo ficam inativos para notificações.
        if has_ref and not token_ok:
            return None
        candidate = problem and token_ok
        next_validation = (
            _iso(now_dt + timedelta(hours=REVALIDATE_INTERVAL_HOURS)) if candidate else None
        )
        if dedupe_minutes > 0:
            row = conn.execute(
                """SELECT id, created_at FROM notifications
                WHERE title=? AND message_safe=? AND COALESCE(provider_id,'')=COALESCE(?,'')
                  AND COALESCE(credential_id,'')=COALESCE(?,'')
                ORDER BY id DESC LIMIT 1""",
                (title, message_safe, provider_id, credential_id),
            ).fetchone()
            if row and _is_recent(row["created_at"], dedupe_minutes):
                nid = int(row["id"])
                if candidate:
                    conn.execute(
                        """UPDATE notifications SET auto_revalidate=1,
                           next_validation_at=COALESCE(next_validation_at, ?),
                           resolved_at=NULL, delete_after=NULL WHERE id=?""",
                        (next_validation, nid),
                    )
                    conn.commit()
                return nid
        cur = conn.execute(
            """INSERT INTO notifications
            (provider_id, credential_id, model_id, severity, title, message_safe, action_required,
             read, shown, auto_revalidate, next_validation_at, created_at)
            VALUES (?,?,?,?,?,?,?,0,0,?,?,?)""",
            (provider_id, credential_id, model_id, severity, title, message_safe,
             1 if action_required else 0, 1 if candidate else 0, next_validation, now_iso),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def list_notifications(unread_only: bool = False, limit: int = 100) -> list[dict]:
    conn = db.connect()
    try:
        _backfill_candidates(conn)
        sql = "SELECT * FROM notifications"
        if unread_only:
            sql += " WHERE read=0"
        sql += " ORDER BY id DESC LIMIT ?"
        rows = conn.execute(sql, (int(limit),)).fetchall()
        items = db.rows_to_list(rows)
        if not items:
            return []
        ids = [int(n["id"]) for n in items]
        placeholders = ",".join("?" for _ in ids)
        ev_rows = conn.execute(
            """SELECT * FROM notification_events
               WHERE notification_id IN (%s) ORDER BY id ASC""" % placeholders,
            ids,
        ).fetchall()
        events_by: dict[int, list[dict]] = {}
        for ev in db.rows_to_list(ev_rows):
            events_by.setdefault(int(ev["notification_id"]), []).append(ev)
        for n in items:
            n["events"] = events_by.get(int(n["id"]), [])
        return items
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


def _target_credentials(row: dict) -> list[str]:
    """Descobre quais credenciais ativas (com token) devem ser revalidadas."""
    conn = db.connect()
    try:
        provider_id = row.get("provider_id")
        credential_id = row.get("credential_id")
        model_id = row.get("model_id")
        if not provider_id and credential_id:
            r = conn.execute(
                "SELECT provider_id FROM credentials WHERE id=?", (credential_id,)
            ).fetchone()
            if r:
                provider_id = r["provider_id"]
        if not provider_id and model_id:
            r = conn.execute(
                "SELECT provider_id FROM models WHERE id=?", (model_id,)
            ).fetchone()
            if r:
                provider_id = r["provider_id"]
        if credential_id:
            r = conn.execute(
                """SELECT c.id FROM credentials c JOIN providers p ON p.id=c.provider_id
                   WHERE c.id=? AND c.enabled=1 AND COALESCE(c.secret,'')<>''
                     AND p.enabled=1""",
                (credential_id,),
            ).fetchone()
            return [credential_id] if r else []
        if not provider_id:
            return []
        rows = conn.execute(
            """SELECT c.id, c.status FROM credentials c JOIN providers p ON p.id=c.provider_id
               WHERE c.provider_id=? AND c.enabled=1 AND COALESCE(c.secret,'')<>''
                 AND p.enabled=1
               ORDER BY c.priority ASC, c.created_at ASC""",
            (provider_id,),
        ).fetchall()
        creds = [{"id": r["id"], "status": r["status"]} for r in rows]
    finally:
        conn.close()
    if not creds:
        return []
    valid = ("valid", "")
    bad = [c for c in creds if (c.get("status") or "") not in valid]
    ordered = bad + [c for c in creds if c not in bad]
    return [c["id"] for c in ordered]


def revalidate_notification(notification_id: int, origin: str = "manual",
                            now: datetime | None = None) -> dict:
    """Executa a validação do token ligado à notificação e registra subnotificações."""
    now_dt = now or _now()
    now_iso = _iso(now_dt)
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT * FROM notifications WHERE id=?", (int(notification_id),)
        ).fetchone()
        if not row:
            return {"ok": False, "found": False, "notification_id": int(notification_id),
                    "message": "Notificação não encontrada."}
        item = db.row_to_dict(row)
    finally:
        conn.close()

    if item.get("resolved_at"):
        delete_notification(int(notification_id))
        return {
            "ok": True, "found": True, "resolved": True, "already_resolved": True,
            "deleted": True, "notification_id": int(notification_id),
            "delete_after": item.get("delete_after"),
            "message": "Token já validado; notificação resolvida foi excluída.",
        }

    candidate = bool(item.get("auto_revalidate")) or is_problem_notification(
        item.get("title") or "", item.get("message_safe") or "", item.get("severity") or "info",
        item.get("provider_id"), item.get("credential_id"), item.get("model_id"),
        bool(item.get("action_required")),
    )
    if not candidate:
        return {"ok": False, "found": True, "resolved": False,
                "notification_id": int(notification_id),
                "message": "Esta notificação não está relacionada a token, modelo ou fornecedor."}

    from . import providers
    cred_ids = _target_credentials(item)
    conn = db.connect()
    try:
        token_ok = _has_active_token_ctx(
            conn, item.get("provider_id"), item.get("credential_id"), item.get("model_id")
        )
        if not token_ok or not cred_ids:
            # Fornecedor sem token ativo: inativo para notificações e testes de validação.
            conn.execute(
                """UPDATE notifications SET auto_revalidate=0, next_validation_at=NULL
                   WHERE id=?""",
                (int(notification_id),),
            )
            conn.commit()
            return {"ok": True, "found": True, "resolved": False, "inactive": True,
                    "notification_id": int(notification_id),
                    "message": "Fornecedor/modelo sem token ativo: notificação inativa para testes de validação."}
        if not item.get("auto_revalidate"):
            conn.execute(
                "UPDATE notifications SET auto_revalidate=1 WHERE id=?",
                (int(notification_id),),
            )
            conn.commit()
    finally:
        conn.close()

    origem_txt = "automática" if origin == "auto" else "manual"
    _add_event(
        int(notification_id), "info",
        "Teste de validação de token iniciado (%s)." % origem_txt,
        now_iso,
    )

    last_res: dict | None = None
    validated_cred: str | None = None
    for cid in cred_ids:
        try:
            res = providers.validate_credential(cid, notify_problem=False)
        except Exception as exc:
            res = {"credential_id": cid, "status": "unknown_error",
                   "message": "Erro ao validar credencial (%s)" % type(exc).__name__}
        last_res = res
        if res.get("status") == providers.STATE_VALID:
            validated_cred = cid
            break

    if validated_cred:
        msg = "Token validado com sucesso. A notificação resolvida foi excluída."
        _add_event(int(notification_id), "success", msg, now_iso)
        conn = db.connect()
        try:
            conn.execute(
                """UPDATE notifications SET last_validation_at=?, next_validation_at=NULL,
                   resolved_at=?, delete_after=?, action_required=0 WHERE id=?""",
                (now_iso, now_iso, now_iso, int(notification_id)),
            )
            conn.commit()
        finally:
            conn.close()
        delete_notification(int(notification_id))
        return {
            "ok": True, "found": True, "resolved": True, "already_resolved": False,
            "deleted": True, "notification_id": int(notification_id),
            "delete_after": now_iso, "message": msg, "validation": last_res,
            "credential_id": validated_cred,
        }

    detail = ""
    if isinstance(last_res, dict):
        detail = str(last_res.get("message") or last_res.get("status") or "").strip()
    detail = (": " + detail[:300]) if detail else ""
    next_iso = _iso(now_dt + timedelta(hours=REVALIDATE_INTERVAL_HOURS))
    msg = ("Token ainda não validado%s. Próxima tentativa automática em 1 hora." % detail)
    _add_event(int(notification_id), "warning", msg, now_iso)
    conn = db.connect()
    try:
        conn.execute(
            """UPDATE notifications SET last_validation_at=?, next_validation_at=?
               WHERE id=?""",
            (now_iso, next_iso, int(notification_id)),
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": False, "found": True, "resolved": False,
            "notification_id": int(notification_id), "message": msg,
            "next_validation_at": next_iso, "validation": last_res}


def purge_resolved_expired(now: datetime | None = None) -> int:
    """Exclui notificações resolvidas cujo prazo de 1 hora após a validação venceu."""
    cutoff = _iso(now or _now())
    conn = db.connect()
    try:
        rows = conn.execute(
            """SELECT id FROM notifications
               WHERE delete_after IS NOT NULL AND delete_after <> '' AND delete_after <= ?""",
            (cutoff,),
        ).fetchall()
        ids = [int(r["id"]) for r in rows]
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        conn.execute(
            "DELETE FROM notification_events WHERE notification_id IN (%s)" % placeholders, ids
        )
        cur = conn.execute(
            "DELETE FROM notifications WHERE id IN (%s)" % placeholders, ids
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def revalidate_all_notifications(origin: str = "manual",
                                 now: datetime | None = None) -> dict:
    """Revalida todas as notificações pendentes e exclui as que forem resolvidas."""
    now_dt = now or _now()
    conn = db.connect()
    try:
        _backfill_candidates(conn)
        rows = conn.execute(
            """SELECT id FROM notifications
               WHERE auto_revalidate=1 AND resolved_at IS NULL
               ORDER BY id ASC"""
        ).fetchall()
    finally:
        conn.close()

    checked = resolved = still_pending = deleted = 0
    results: list[dict] = []
    seen: set[int] = set()
    for r in rows:
        nid = int(r["id"])
        if nid in seen:
            continue
        seen.add(nid)
        try:
            res = revalidate_notification(nid, origin=origin, now=now_dt)
        except Exception as exc:
            res = {"ok": False, "resolved": False, "deleted": False,
                   "notification_id": nid,
                   "message": "Falha interna na revalidação (%s)" % type(exc).__name__}
        checked += 1
        if res.get("resolved"):
            resolved += 1
            if res.get("deleted"):
                deleted += 1
        else:
            still_pending += 1
        results.append(res)
    return {
        "ok": True, "checked": checked, "resolved": resolved,
        "still_pending": still_pending, "deleted": deleted, "results": results,
    }


def process_due_revalidations(now: datetime | None = None) -> dict:
    """Revalida notificações vencidas (a cada 1 hora) e exclui as resolvidas."""
    now_dt = now or _now()
    now_iso = _iso(now_dt)
    deleted = purge_resolved_expired(now=now_dt)
    conn = db.connect()
    try:
        _backfill_candidates(conn)
        rows = conn.execute(
            """SELECT id FROM notifications
               WHERE auto_revalidate=1 AND resolved_at IS NULL
                 AND (next_validation_at IS NULL OR next_validation_at = ''
                      OR next_validation_at <= ?)
               ORDER BY id ASC""",
            (now_iso,),
        ).fetchall()
    finally:
        conn.close()

    checked = resolved = still_pending = 0
    results: list[dict] = []
    for r in rows:
        nid = int(r["id"])
        try:
            res = revalidate_notification(nid, origin="auto", now=now_dt)
        except Exception as exc:
            res = {"ok": False, "resolved": False, "notification_id": nid,
                   "message": "Falha interna na revalidação (%s)" % type(exc).__name__}
        checked += 1
        if res.get("resolved") and not res.get("already_resolved"):
            resolved += 1
            if res.get("deleted"):
                deleted += 1
        elif not res.get("resolved"):
            still_pending += 1
        results.append(res)
    return {
        "ok": True, "checked": checked, "resolved": resolved,
        "still_pending": still_pending, "deleted": deleted, "results": results,
    }


def purge_read_older_than(hours: float = 24.0) -> int:
    """Remove notificacoes ja lidas com mais de `hours` horas."""
    hours = max(0.0, float(hours))
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    conn = db.connect()
    try:
        rows = conn.execute("SELECT id, created_at FROM notifications WHERE read=1").fetchall()
        to_delete: list[int] = []
        for r in rows:
            dt = _parse_dt(r["created_at"])
            if dt is not None and dt < cutoff:
                to_delete.append(int(r["id"]))
        if not to_delete:
            return 0
        placeholders = ",".join("?" for _ in to_delete)
        conn.execute(
            "DELETE FROM notification_events WHERE notification_id IN (%s)" % placeholders,
            to_delete,
        )
        cur = conn.execute("DELETE FROM notifications WHERE id IN (%s)" % placeholders, to_delete)
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def clear_all() -> int:
    """Remove todas as notificacoes registradas."""
    conn = db.connect()
    try:
        conn.execute("DELETE FROM notification_events")
        cur = conn.execute("DELETE FROM notifications")
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def delete_notification(notification_id: int) -> bool:
    """Remove uma notificacao individual pelo ID."""
    conn = db.connect()
    try:
        conn.execute(
            "DELETE FROM notification_events WHERE notification_id=?", (int(notification_id),)
        )
        cur = conn.execute("DELETE FROM notifications WHERE id=?", (int(notification_id),))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()
