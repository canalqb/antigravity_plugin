"""Preferencias de modelo, selecao de credenciais, failover e teste de inferencia."""
from __future__ import annotations

import json
import time
from typing import Any

from . import db, notifications, providers, security

TASK_TYPES = ["general", "programming", "research", "analysis", "image", "video", "writing", "reasoning"]
MAX_TOKEN_ATTEMPTS = 6
MAX_FALLBACK_DEPTH = 2


def list_preferences() -> list[dict]:
    conn = db.connect()
    try:
        rows = conn.execute("SELECT * FROM model_preferences ORDER BY task_type").fetchall()
    finally:
        conn.close()
    if not rows:
        return []
    out = []
    for r in rows:
        d = db.row_to_dict(r)
        d["fallback_model_ids"] = db.json_load(d.get("fallback_model_ids"), [])
        out.append(d)
    return out


def get_preference(task_type: str = "general") -> dict | None:
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM model_preferences WHERE task_type=?", (task_type,)).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    d = db.row_to_dict(row)
    d["fallback_model_ids"] = db.json_load(d.get("fallback_model_ids"), [])
    return d


def set_preference(task_type: str, primary_model_id: str | None, fallback_model_ids: list[str] | None = None,
                   credential_policy: str = "auto", automatic_failover: bool = True,
                   allow_cross_provider: bool = True, origin: str = "ui") -> dict:
    task_type = (task_type or "general").strip().lower()
    if not task_type:
        raise ValueError("Tipo de tarefa obrigatorio")
    fallbacks = [str(x) for x in (fallback_model_ids or []) if x]
    if primary_model_id:
        if not providers.get_model(primary_model_id):
            raise ValueError("Modelo principal nao encontrado")
    # valida que nao ha duplicatas e que os alternativos existem
    seen = set()
    clean = []
    for fid in fallbacks:
        if fid in seen or fid == primary_model_id:
            continue
        if not providers.get_model(fid):
            raise ValueError("Modelo alternativo nao encontrado: %s" % fid)
        seen.add(fid)
        clean.append(fid)
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM model_preferences WHERE task_type=?", (task_type,)).fetchone()
        ts = db.now_iso()
        if row:
            conn.execute(
                """UPDATE model_preferences SET primary_model_id=?, fallback_model_ids=?, credential_policy=?,
                   automatic_failover=?, allow_cross_provider=?, updated_at=? WHERE task_type=?""",
                (primary_model_id, json.dumps(clean), credential_policy,
                 1 if automatic_failover else 0, 1 if allow_cross_provider else 0, ts, task_type),
            )
        else:
            conn.execute(
                """INSERT INTO model_preferences(id, task_type, primary_model_id, fallback_model_ids,
                   credential_policy, automatic_failover, allow_cross_provider, updated_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (db.new_id("pref"), task_type, primary_model_id, json.dumps(clean), credential_policy,
                 1 if automatic_failover else 0, 1 if allow_cross_provider else 0, ts),
            )
        conn.commit()
    finally:
        conn.close()
    pref = get_preference(task_type)
    assert pref is not None
    return pref


def _ordered_credentials(provider_id: str, prefer_id: str | None = None) -> list[dict]:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT * FROM credentials WHERE provider_id=? AND enabled=1 ORDER BY priority ASC, created_at ASC",
            (provider_id,),
        ).fetchall()
    finally:
        conn.close()
    creds = [db.row_to_dict(r) for r in rows]
    if prefer_id:
        creds.sort(key=lambda c: 0 if c["id"] == prefer_id else 1)
    else:
        # saudaveis primeiro, mantendo prioridade dentro de cada grupo
        bad = (providers.STATE_INVALID_TOKEN, providers.STATE_EXPIRED, providers.STATE_NO_CREDITS,
               providers.STATE_QUOTA, providers.STATE_BUDGET, providers.STATE_RATE_LIMITED)
        creds.sort(key=lambda c: 1 if (c.get("status") in bad) else 0)
    return creds


def _record_usage(provider_id: str, credential_id: str | None, model_id: str, status_code: int | None,
                  error_category: str | None, latency_ms: int, attempt: int) -> None:
    conn = db.connect()
    try:
        conn.execute(
            """INSERT INTO usage_events(provider_id, credential_id, model_id, request_id, timestamp,
               latency_ms, status_code, error_category, failover_attempt)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (provider_id, credential_id, model_id, db.new_id("req"), db.now_iso(),
             latency_ms, status_code, error_category, attempt),
        )
        conn.commit()
    finally:
        conn.close()


def _update_cred_after_call(credential_id: str, status: str, message: str, code: str = "") -> None:
    providers._update_credential_result(credential_id, status, code, message)


def _extract_reply(payload: Any) -> str:
    try:
        if isinstance(payload, dict):
            choices = payload.get("choices")
            if isinstance(choices, list) and choices:
                msg = choices[0].get("message") if isinstance(choices[0], dict) else None
                if isinstance(msg, dict):
                    content = msg.get("content")
                    if isinstance(content, list):
                        content = " ".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
                    return str(content or "")[:300]
                text = choices[0].get("text") if isinstance(choices[0], dict) else None
                if text:
                    return str(text)[:300]
            if "message" in payload and isinstance(payload["message"], dict):
                return str(payload["message"].get("content", ""))[:300]
        return str(payload)[:200]
    except Exception:
        return ""


def _try_model_once(model: dict, messages: list[dict], max_tokens: int = 8,
                    credential_id: str | None = None, attempt_index: int = 0) -> dict:
    """Tenta o modelo com as credenciais elegiveis (um token por tentativa)."""
    provider = providers.get_provider(model["provider_id"])
    if not provider:
        return {"ok": False, "status": "configuration_error", "message": "Fornecedor nao encontrado", "attempts": []}
    incompat = providers.chat_incompatibility_reason(model)
    if incompat:
        return {"ok": False, "status": providers.STATE_UNSUPPORTED_API, "message": incompat, "attempts": []}
    config = model.get("config") or {}
    ext = model.get("external_model_id") or ""
    invoke_url = (config.get("invoke_url") or "").strip()
    if not invoke_url:
        base = (provider.get("base_url") or "").rstrip("/")
        invoke_url = base + "/chat/completions"
    model_param = (config.get("model_parameter") or ext).strip()
    extra_payload = config.get("payload") if isinstance(config.get("payload"), dict) else {}
    payload: dict[str, Any] = dict(extra_payload)
    payload["model"] = model_param
    payload["messages"] = messages
    payload.setdefault("max_tokens", max_tokens)
    payload["stream"] = False
    extra_headers = config.get("headers") if isinstance(config.get("headers"), dict) else {}
    timeout = min(float(config.get("timeout") or 60) / 1000.0, 120.0)
    if timeout <= 0:
        timeout = 60.0

    creds = _ordered_credentials(provider["id"], prefer_id=credential_id)
    auth_none = (provider.get("auth_type") or "bearer").lower() == "none"
    if auth_none:
        creds = creds or [{"id": None, "label": "(sem autenticacao)", "secret_mask": "", "secret": ""}]
    if not creds:
        return {"ok": False, "status": "configuration_error",
                "message": "Nenhuma credencial ativa para %s" % provider["name"], "attempts": []}

    attempts_log = []
    last = {"ok": False, "status": "unknown_error", "message": "Falha desconhecida"}
    for idx, cred in enumerate(creds[:MAX_TOKEN_ATTEMPTS]):
        secret = ""
        if cred.get("secret"):
            try:
                secret = security.unprotect(cred["secret"])
            except Exception:
                secret = ""
        headers = providers._provider_headers(provider, secret, extra=extra_headers)
        start = time.time()
        status_code = None
        try:
            status_code, resp, _ = providers.http_request("POST", invoke_url, headers=headers, body=payload, timeout=timeout)
            latency = int((time.time() - start) * 1000)
            if 200 <= int(status_code) < 300:
                reply = _extract_reply(resp)
                if cred.get("id"):
                    _update_cred_after_call(cred["id"], providers.STATE_VALID, "Chamada bem-sucedida", "200")
                _record_usage(provider["id"], cred.get("id"), model["id"], int(status_code), None, latency, attempt_index)
                return {"ok": True, "status": "valid", "http_status": status_code, "latency_ms": latency,
                        "credential_id": cred.get("id"), "credential_label": cred.get("label"),
                        "credential_mask": cred.get("secret_mask", ""), "reply_excerpt": reply,
                        "attempts": attempts_log + [{"credential": cred.get("label"), "ok": True, "http_status": status_code}]}
            # HTTP fora de 2xx sem erro lancado (raro)
            state, msg = providers.classify_error(int(status_code), json.dumps(resp)[:1000] if resp else "")
        except providers.HttpError as exc:
            latency = int((time.time() - start) * 1000)
            state, msg = providers.classify_error(exc.status, exc.body)
            status_code = exc.status
            try:
                p = getattr(exc, "payload", None)
                if isinstance(p, dict):
                    err_obj = p.get("error") if isinstance(p.get("error"), dict) else p
                    detail = err_obj.get("message") or err_obj.get("detail") or ""
                    if detail:
                        msg = "%s: %s" % (msg, str(detail)[:160])
            except Exception:
                pass
        except TimeoutError as exc:
            latency = int((time.time() - start) * 1000)
            state, msg = providers.STATE_TIMEOUT, str(exc)
        except (ConnectionError, OSError) as exc:
            latency = int((time.time() - start) * 1000)
            state, msg = providers.STATE_NETWORK, str(exc)
        except Exception as exc:
            latency = int((time.time() - start) * 1000)
            state, msg = providers.STATE_UNKNOWN, "Erro interno (%s)" % type(exc).__name__

        # Modelo indisponivel/degradado no fornecedor nao e falha da credencial:
        # preserva o estado dos tokens e nao tenta os demais.
        if state != providers.STATE_MODEL_UNAVAILABLE and cred.get("id"):
            _update_cred_after_call(cred["id"], state, msg, str(status_code or ""))
        _record_usage(provider["id"], cred.get("id"), model["id"], status_code, state, latency, attempt_index)
        attempts_log.append({"credential": cred.get("label"), "credential_mask": cred.get("secret_mask", ""),
                             "ok": False, "http_status": status_code, "status": state, "message": msg,
                             "latency_ms": latency})
        last = {"ok": False, "status": state, "message": msg, "http_status": status_code,
                "latency_ms": latency, "credential_id": cred.get("id"),
                "credential_label": cred.get("label"), "credential_mask": cred.get("secret_mask", ""),
                "attempts": attempts_log}
        # 400/422 e indisponibilidade do modelo nao se resolvem trocando token -> interrompe
        if state in (providers.STATE_CONFIG_ERROR, providers.STATE_MODEL_UNAVAILABLE):
            break
    return last


def invoke(model_id: str, messages: list[dict] | None = None, max_tokens: int = 8,
           task_type: str = "general", allow_failover: bool = True, origin: str = "test",
           depth: int = 0) -> dict:
    """Executa uma chamada de inferencia com failover de token e de modelo."""
    model = providers.get_model(model_id)
    if not model:
        raise KeyError("Modelo nao encontrado")
    messages = messages or [{"role": "user", "content": "ping"}]
    pref = get_preference(task_type) or (get_preference("general") if task_type != "general" else None)
    failover = allow_failover
    cross_provider = True
    if pref:
        failover = allow_failover and bool(pref.get("automatic_failover", 1))
        cross_provider = bool(pref.get("allow_cross_provider", 1))
    result = _try_model_once(model, messages, max_tokens=max_tokens, attempt_index=depth)
    if result.get("ok"):
        result.update({"model_id": model["id"], "model_name": model.get("display_name") or model.get("external_model_id"),
                       "provider_id": model["provider_id"], "provider_name": model.get("provider_name"),
                       "used_fallback": depth > 0})
        return result
    # tenta alternativos, se autorizado
    if failover and depth < MAX_FALLBACK_DEPTH and pref:
        for fid in pref.get("fallback_model_ids") or []:
            if fid == model_id:
                continue
            fm = providers.get_model(fid)
            if not fm:
                continue
            if not cross_provider and fm["provider_id"] != model["provider_id"]:
                continue
            alt = invoke(fid, messages=messages, max_tokens=max_tokens, task_type=task_type,
                         allow_failover=True, origin=origin, depth=depth + 1)
            if alt.get("ok"):
                alt["used_fallback"] = True
                alt["primary_failure"] = {"status": result.get("status"), "message": result.get("message")}
                return alt
    # registra alerta quando todos falharam
    if result.get("status") == "model_unavailable":
        hint = "Modelo indisponivel no fornecedor; tente outro modelo ou aguarde."
    else:
        hint = "Verifique o token em Provedores e Modelos."
    notifications.notify(
        title="Falha de inferencia: %s" % (model.get("display_name") or model.get("external_model_id")),
        message_safe="%s: %s. %s" % (
            model.get("provider_name") or model["provider_id"], result.get("message") or result.get("status"), hint),
        severity="warning", provider_id=model["provider_id"], model_id=model_id,
        credential_id=result.get("credential_id"), action_required=True,
    )
    result.update({"model_id": model["id"], "model_name": model.get("display_name") or model.get("external_model_id"),
                   "provider_id": model["provider_id"], "provider_name": model.get("provider_name"),
                   "used_fallback": False})
    return result


def test_model(model_id: str) -> dict:
    """Testa um modelo e persiste o resultado em models.tested/test_status."""
    res = invoke(model_id, messages=[{"role": "user", "content": "ping"}], max_tokens=8, origin="test")
    status = "ok" if res.get("ok") else (res.get("status") or "error")
    availability = "available" if res.get("ok") else "unavailable"
    conn = db.connect()
    try:
        conn.execute(
            "UPDATE models SET tested=?, test_status=?, availability_status=?, last_verified_at=?, updated_at=? WHERE id=?",
            (1 if res.get("ok") else 0, status[:80], availability, db.now_iso(), db.now_iso(), model_id),
        )
        conn.commit()
    finally:
        conn.close()
    return res


def test_preference_model(task_type: str = "general") -> dict:
    pref = get_preference(task_type)
    if not pref or not pref.get("primary_model_id"):
        raise ValueError("Nenhum modelo preferido definido para %s" % task_type)
    return invoke(pref["primary_model_id"], task_type=task_type, origin="test_preference")
