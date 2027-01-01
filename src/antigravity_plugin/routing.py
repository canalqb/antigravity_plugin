"""Preferencias de modelo, selecao de credenciais, failover e teste de inferencia."""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from . import db, http_pool, notifications, providers, security, token_router

TASK_TYPES = ["general", "programming", "research", "analysis", "image", "video", "writing", "reasoning"]
MAX_TOKEN_ATTEMPTS = 20
MAX_FALLBACK_DEPTH = 2
GATEWAY_TIMEOUT_SECONDS = 180.0
CREDENTIAL_FAILOVER_STATES = {
    providers.STATE_INVALID_TOKEN,
    providers.STATE_EXPIRED,
    providers.STATE_NO_CREDITS,
    providers.STATE_QUOTA,
    providers.STATE_BUDGET,
    providers.STATE_RATE_LIMITED,
}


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


def _ordered_credentials_raw(provider_id: str) -> list[dict]:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT * FROM credentials WHERE provider_id=? AND enabled=1 ORDER BY priority ASC, created_at ASC",
            (provider_id,),
        ).fetchall()
    finally:
        conn.close()
    return [db.row_to_dict(r) for r in rows]


def _ordered_credentials(provider_id: str, prefer_id: str | None = None,
                         policy: str = "auto") -> list[dict]:
    return token_router.ordered_credentials_for_routing(
        provider_id,
        prefer_id=prefer_id,
        policy=policy,
    )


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
                c0 = choices[0] if isinstance(choices[0], dict) else {}
                msg = c0.get("message") if isinstance(c0.get("message"), dict) else None
                if isinstance(msg, dict):
                    content = msg.get("content")
                    if isinstance(content, list):
                        content = " ".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
                    if not (content and str(content).strip()):
                        content = msg.get("reasoning_content") or msg.get("reasoning") or ""
                    return str(content or "")[:300]
                text = c0.get("text")
                if text:
                    return str(text)[:300]
            # Anthropic Messages API
            if isinstance(payload.get("content"), list) and payload["content"]:
                txt = " ".join(str(b.get("text", "")) for b in payload["content"] if isinstance(b, dict) and b.get("text"))
                if txt:
                    return txt[:300]
            # OpenAI Responses API
            if payload.get("output_text"):
                return str(payload["output_text"])[:300]
            if isinstance(payload.get("output"), list):
                parts = []
                for item in payload["output"]:
                    if isinstance(item, dict) and isinstance(item.get("content"), list):
                        for b in item["content"]:
                            if isinstance(b, dict) and b.get("text"):
                                parts.append(str(b["text"]))
                if parts:
                    return " ".join(parts)[:300]
            if "message" in payload and isinstance(payload["message"], dict):
                return str(payload["message"].get("content", ""))[:300]
        return str(payload)[:200]
    except Exception:
        return ""


def _try_model_once(model: dict, messages: list[dict], max_tokens: int = 32,
                    credential_id: str | None = None, attempt_index: int = 0,
                    credential_policy: str | None = None) -> dict:
    """Tenta o modelo com as credenciais elegiveis (um token por tentativa)."""
    provider = providers.get_provider(model["provider_id"])
    if not provider:
        return {"ok": False, "status": "configuration_error", "message": "Fornecedor nao encontrado", "attempts": []}
    incompat = providers.chat_incompatibility_reason(model)
    if incompat:
        return {"ok": False, "status": providers.STATE_UNSUPPORTED_API, "message": incompat, "attempts": []}
    config = model.get("config") or {}
    ext = model.get("external_model_id") or ""
    api_format = (provider.get("api_format") or "openai").strip().lower()
    invoke_url = (config.get("invoke_url") or "").strip()
    if not invoke_url:
        base = (provider.get("base_url") or "").rstrip("/")
        if not base or not base.startswith(("http://", "https://")):
            return {
                "ok": False, "status": providers.STATE_CONFIG_ERROR,
                "message": "Fornecedor sem URL base configurada; defina a URL em Editar fornecedor ou invoke_url no modelo.",
                "attempts": [],
            }
        if api_format == "anthropic":
            invoke_url = base + "/messages"
        elif api_format == "responses":
            invoke_url = base + "/responses"
        else:
            invoke_url = base + "/chat/completions"
    elif not invoke_url.startswith(("http://", "https://")):
        return {
            "ok": False, "status": providers.STATE_CONFIG_ERROR,
            "message": "invoke_url invalido (deve comecar com http:// ou https://)",
            "attempts": [],
        }

    model_param = (config.get("model_parameter") or ext).strip()
    prov_default_payload = db.json_load(provider.get("default_payload"), {})
    extra_payload = config.get("payload") if isinstance(config.get("payload"), dict) else {}
    adv_params = config.get("advanced_parameters") if isinstance(config.get("advanced_parameters"), dict) else {}
    payload: dict[str, Any] = {}
    if isinstance(prov_default_payload, dict):
        payload.update(prov_default_payload)
    payload.update(extra_payload)
    payload.update(adv_params)
    payload["model"] = model_param
    if api_format == "responses":
        text_in = " ".join(str(m.get("content") or "") for m in messages if isinstance(m, dict)).strip() or "ping"
        payload.setdefault("input", text_in)
        payload.setdefault("max_output_tokens", max(16, int(max_tokens)))
    else:
        payload["messages"] = messages
        payload.setdefault("max_tokens", max_tokens)
        if api_format != "anthropic":
            payload["stream"] = False
    payload, _ = sanitize_nul_chars(payload)
    extra_headers = dict(config.get("headers")) if isinstance(config.get("headers"), dict) else {}
    if api_format == "anthropic":
        extra_headers.setdefault("anthropic-version", "2023-06-01")

    raw_timeout_ms = config.get("timeout")
    try:
        timeout_sec = float(raw_timeout_ms) / 1000.0 if raw_timeout_ms else 60.0
    except (TypeError, ValueError):
        timeout_sec = 60.0
    timeout = min(max(timeout_sec, 5.0), 120.0)

    policy = (config.get("credential_policy") or credential_policy or "auto").strip().lower()
    creds = _ordered_credentials(provider["id"], prefer_id=credential_id, policy=policy)
    auth_none = (provider.get("auth_type") or "bearer").lower() == "none"
    tried_without_token = False
    if not creds:
        # Regra: fornecedor com auth_type != 'none' sem credencial ativa com segredo decifravel
        # nao faz chamada de rede (nem "tenta sem token").
        creds = [db.row_to_dict(r) for r in _ordered_credentials_raw(provider["id"])]
        creds = [c for c in creds if providers._credential_secret_is_valid(c)]
    if not creds:
        if auth_none:
            creds = [{"id": None, "label": "(sem autenticacao)", "secret_mask": "", "secret": ""}]
        else:
            return {"ok": False, "status": providers.STATE_NO_TOKEN,
                    "message": "Fornecedor sem token ativo: cadastre um token para usar este modelo.",
                    "attempts": []}

    attempts_log = []
    failed_migrations: list[dict[str, Any]] = []
    tried_ids: set[str] = set()
    last = {"ok": False, "status": "unknown_error", "message": "Falha desconhecida"}
    no_poison_states = {
        providers.STATE_MODEL_UNAVAILABLE,
        providers.STATE_MODEL_NOT_SUPPORTED,
        providers.STATE_UNSUPPORTED_API,
        providers.STATE_CONFIG_ERROR,
        providers.STATE_NETWORK,
        providers.STATE_TIMEOUT,
    }
    for idx, cred in enumerate(creds[:MAX_TOKEN_ATTEMPTS]):
        if cred.get("id"):
            tried_ids.add(str(cred["id"]))
        secret = ""
        if cred.get("secret"):
            try:
                secret = security.unprotect(cred["secret"])
            except Exception:
                secret = ""
        headers = providers._provider_headers(provider, secret, extra=extra_headers)
        start = time.time()
        status_code = None
        err_body = ""
        resp_headers: dict[str, str] = {}
        try:
            status_code, resp, resp_headers = providers.http_request("POST", invoke_url, headers=headers, body=payload, timeout=timeout)
            latency = int((time.time() - start) * 1000)
            if 200 <= int(status_code) < 300:
                reply = _extract_reply(resp)
                rotated = len(attempts_log) > 0
                rotated_from = attempts_log[0].get("credential") if rotated else None
                token_router.record_token_success(
                    provider["id"],
                    cred if cred.get("id") else None,
                    http_status=int(status_code),
                    migrated_from=failed_migrations if rotated else None,
                    model_id=model["id"],
                    sync_addon=rotated,
                )
                _record_usage(provider["id"], cred.get("id"), model["id"], int(status_code), None, latency, attempt_index)
                return {"ok": True, "status": "valid", "http_status": status_code, "latency_ms": latency,
                        "credential_id": cred.get("id"), "credential_label": cred.get("label"),
                        "credential_mask": cred.get("secret_mask", ""), "reply_excerpt": reply,
                        "works_without_token": tried_without_token,
                        "credential_rotated": rotated, "rotated_from": rotated_from,
                        "attempts": attempts_log + [{"credential": cred.get("label"), "ok": True, "http_status": status_code}]}
            # HTTP fora de 2xx sem erro lancado (raro)
            err_body = json.dumps(resp)[:1000] if resp else ""
            state, msg = providers.classify_error(int(status_code), err_body)
            detail = providers.extract_error_detail(resp, err_body)
            if detail:
                msg = "%s: %s" % (msg, detail)
        except providers.HttpError as exc:
            latency = int((time.time() - start) * 1000)
            err_body = exc.body or ""
            resp_headers = getattr(exc, "headers", None) or {}
            state, msg = providers.classify_error(exc.status, err_body)
            status_code = exc.status
            detail = providers.extract_error_detail(getattr(exc, "payload", None), err_body)
            if detail:
                msg = "%s: %s" % (msg, detail)
        except TimeoutError as exc:
            latency = int((time.time() - start) * 1000)
            state, msg = providers.STATE_TIMEOUT, str(exc)
        except (ConnectionError, OSError) as exc:
            latency = int((time.time() - start) * 1000)
            state, msg = providers.STATE_NETWORK, str(exc)
        except Exception as exc:
            latency = int((time.time() - start) * 1000)
            state, msg = providers.STATE_UNKNOWN, "Erro interno (%s)" % type(exc).__name__

        if tried_without_token and state in (
            providers.STATE_INVALID_TOKEN, providers.STATE_EXPIRED,
            providers.STATE_MODEL_NO_ACCESS, providers.STATE_QUOTA, providers.STATE_NO_CREDITS,
        ):
            state = providers.STATE_NO_TOKEN
            msg = "Fornecedor exige token ativo (%s)" % msg

        # Falhas do modelo/payload/rede/timeout nao sao falha do token: preserva estado da credencial.
        # Em 403 de acesso negado ao modelo (sem ser management key), tambem nao invalida o token globalmente.
        is_mgmt_key_err = state == providers.STATE_MODEL_NO_ACCESS and "management key" in err_body.lower()
        should_update_cred = (
            cred.get("id")
            and state not in no_poison_states
            and (state != providers.STATE_MODEL_NO_ACCESS or is_mgmt_key_err)
        )
        if should_update_cred:
            mig_res = token_router.record_token_failure_and_migrate(
                provider_id=provider["id"],
                credential=cred,
                state=state,
                http_status=status_code,
                headers=resp_headers,
                error_body=err_body,
                message=msg,
                exclude_ids=tried_ids,
                model_id=model["id"],
            )
            exp = mig_res.get("expiration") or {}
            failed_migrations.append({
                "label": cred.get("label") or "token",
                "state": state,
                "reset_at": exp.get("reset_at"),
                "is_permanent": bool(exp.get("is_permanent")),
            })
        _record_usage(provider["id"], cred.get("id"), model["id"], status_code, state, latency, attempt_index)
        attempts_log.append({"credential": cred.get("label"), "credential_mask": cred.get("secret_mask", ""),
                             "ok": False, "http_status": status_code, "status": state, "message": msg,
                             "latency_ms": latency})
        last = {"ok": False, "status": state, "message": msg, "http_status": status_code,
                "latency_ms": latency, "credential_id": cred.get("id"),
                "credential_label": cred.get("label"), "credential_mask": cred.get("secret_mask", ""),
                "attempts": attempts_log}
        # 400/422, modelo indisponivel/manutencao e falha de rede nao se resolvem trocando token -> interrompe
        if state in (providers.STATE_CONFIG_ERROR, providers.STATE_MODEL_UNAVAILABLE,
                     providers.STATE_MODEL_NOT_SUPPORTED, providers.STATE_UNSUPPORTED_API,
                     providers.STATE_NETWORK):
            break
    if not last.get("ok") and len(attempts_log) > 1:
        last["message"] = "[%d token(s) testados] %s" % (len(attempts_log), last.get("message") or "")
    return last


def invoke(model_id: str, messages: list[dict] | None = None, max_tokens: int = 32,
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
    pref_cred_policy = None
    if pref:
        failover = allow_failover and bool(pref.get("automatic_failover", 1))
        cross_provider = bool(pref.get("allow_cross_provider", 1))
        pref_cred_policy = pref.get("credential_policy")
    result = _try_model_once(model, messages, max_tokens=max_tokens, attempt_index=depth,
                             credential_policy=pref_cred_policy)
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
    if result.get("status") == providers.STATE_MODEL_NOT_SUPPORTED:
        hint = ("Modelo nao suportado pelos provedores habilitados neste fornecedor; "
                "escolha outro modelo ou habilite o provedor no painel do fornecedor.")
    elif result.get("status") == "model_unavailable":
        hint = "Modelo indisponivel ou em manutencao no fornecedor; tente outro modelo ou aguarde."
    elif result.get("status") in (providers.STATE_QUOTA, providers.STATE_NO_CREDITS, providers.STATE_BUDGET):
        hint = "Saldo ou cota insuficiente na conta do fornecedor para este modelo."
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
    """Testa um modelo especifico (sem fallback para outro modelo) e persiste o resultado."""
    res = invoke(model_id, messages=[{"role": "user", "content": "ping"}], max_tokens=32,
                 allow_failover=False, origin="test")
    status = "ok" if res.get("ok") else (res.get("status") or "error")
    ts = db.now_iso()
    conn = db.connect()
    try:
        prev = conn.execute("SELECT availability_status FROM models WHERE id=?", (model_id,)).fetchone()
        prev_availability = prev["availability_status"] if prev else "available"
        # Somente falhas do proprio modelo/endpoint marcam availability_status='unavailable';
        # falhas de credencial/cota/rede preservam o estado (um modelo ja indisponivel nao volta
        # a ficar disponivel so porque o re-teste falhou por timeout/rede).
        if res.get("ok"):
            availability = "available"
        elif status in providers.MODEL_FAILURE_STATES:
            availability = "unavailable"
        elif status == providers.STATE_TIMEOUT and prev_availability == "unavailable":
            availability = "unavailable"
        else:
            availability = "available"
        conn.execute(
            "UPDATE models SET tested=?, test_status=?, availability_status=?, last_verified_at=?, updated_at=? WHERE id=?",
            (1 if res.get("ok") else 0, status[:80], availability, ts, ts, model_id),
        )
        conn.commit()
    finally:
        conn.close()
    if availability == "unavailable" and status not in (
        providers.STATE_UNSUPPORTED_API, providers.STATE_MODEL_NOT_SUPPORTED, providers.STATE_NO_TOKEN
    ):
        try:
            interval_min = max(1, int(db.get_setting("unavailable_retest_interval_min", "60") or "60"))
        except ValueError:
            interval_min = 60
        res["auto_retest_scheduled"] = True
        res["auto_retest_interval_min"] = interval_min
    else:
        res["auto_retest_scheduled"] = False
    return res


def check_tokenless_providers(timeout: float = 10.0) -> dict:
    """Fornecedores sem token ficam inativos; nao executa testes de validacao neles.

    Modelos de fornecedores sem credencial ativa (exceto auth_type='none', como o Ollama local)
    sao marcados como indisponiveis/sem_token sem chamada de rede. Apenas fornecedores/modelos
    com token cadastrado participam de testes de validacao.
    """
    conn = db.connect()
    try:
        active_cred_provs = {
            r["provider_id"]
            for r in conn.execute(
                "SELECT DISTINCT provider_id FROM credentials WHERE enabled=1 AND COALESCE(secret,'')<>''"
            ).fetchall()
        }
        rows = conn.execute(
            """SELECT id FROM providers
               WHERE enabled=1 AND LOWER(COALESCE(auth_type,'bearer')) != 'none'"""
        ).fetchall()
        tokenless_ids = [r["id"] for r in rows if r["id"] not in active_cred_provs]
        ts = db.now_iso()
        marked_unavailable = 0
        if tokenless_ids:
            placeholders = ",".join("?" for _ in tokenless_ids)
            cur = conn.execute(
                """UPDATE models SET availability_status='unavailable', test_status=?,
                          last_verified_at=?, updated_at=?
                   WHERE provider_id IN (%s) AND enabled=1 AND tested=0
                     AND availability_status='available'""" % placeholders,
                [providers.STATE_NO_TOKEN, ts, ts, *tokenless_ids],
            )
            marked_unavailable = cur.rowcount
            conn.commit()
    finally:
        conn.close()
    return {
        "ok": True,
        "checked_providers": 0,
        "tokenless_ok": 0,
        "marked_unavailable": marked_unavailable,
        "skipped_tokenless": len(tokenless_ids),
    }


def _is_due_for_retest(last_verified_at: str | None, min_interval_minutes: int) -> bool:
    if min_interval_minutes <= 0 or not last_verified_at:
        return True
    try:
        dt = datetime.fromisoformat(last_verified_at)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt) >= timedelta(minutes=min_interval_minutes)
    except (ValueError, TypeError):
        return True


def retest_unavailable_models(
    min_interval_minutes: int | None = None,
    max_per_cycle: int = 25,
    force: bool = False,
) -> dict:
    """Re-testa automaticamente modelos indisponiveis cuja ultima verificacao passou de `min_interval_minutes` (padrao 60 min)."""
    if min_interval_minutes is None:
        try:
            min_interval_minutes = max(1, int(db.get_setting("unavailable_retest_interval_min", "60") or "60"))
        except ValueError:
            min_interval_minutes = 60
    conn = db.connect()
    try:
        rows = conn.execute(
            """SELECT m.id, m.provider_id, m.external_model_id, m.display_name, m.test_status,
                      m.last_verified_at, p.name AS provider_name, p.auth_type
               FROM models m
               JOIN providers p ON p.id = m.provider_id
               WHERE m.availability_status = 'unavailable'
                 AND m.enabled = 1
                 AND p.enabled = 1
                 AND COALESCE(m.test_status, '') NOT IN (?, ?)
               ORDER BY COALESCE(m.last_verified_at, '') ASC""",
            (providers.STATE_UNSUPPORTED_API, providers.STATE_MODEL_NOT_SUPPORTED),
        ).fetchall()
        token_by_prov: dict[str, bool] = {}
        for r in conn.execute("SELECT id, auth_type FROM providers").fetchall():
            token_by_prov[r["id"]] = providers._conn_has_access_token(conn, r["id"], r["auth_type"])
    finally:
        conn.close()

    due: list[dict] = []
    for r in rows:
        d = db.row_to_dict(r)
        if not token_by_prov.get(d["provider_id"], False):
            continue
        if providers.chat_incompatibility_reason(d):
            continue
        if not force and not _is_due_for_retest(d.get("last_verified_at"), int(min_interval_minutes)):
            continue
        due.append(d)
        if len(due) >= max_per_cycle:
            break

    checked = 0
    recovered = 0
    still_unavailable = 0
    results: list[dict] = []
    for m in due:
        try:
            res = test_model(m["id"])
        except Exception as exc:
            res = {"ok": False, "status": "unknown_error", "message": type(exc).__name__}
        checked += 1
        if res.get("ok"):
            recovered += 1
            notifications.notify(
                title="Modelo recuperado: %s" % (m.get("display_name") or m["external_model_id"]),
                message_safe="%s voltou a ficar disponivel no teste automatico (%s ms)." % (
                    m.get("provider_name") or m["provider_id"], res.get("latency_ms", "—")),
                severity="success",
                provider_id=m["provider_id"],
                model_id=m["id"],
            )
        else:
            still_unavailable += 1
        results.append({
            "model_id": m["id"],
            "model_name": m.get("display_name") or m["external_model_id"],
            "provider_id": m["provider_id"],
            "ok": bool(res.get("ok")),
            "status": res.get("status"),
        })

    if recovered > 0:
        try:
            from . import proxy_manager
            proxy_manager.write_addon_models()
        except Exception:
            pass

    return {
        "ok": True,
        "checked": checked,
        "recovered": recovered,
        "still_unavailable": still_unavailable,
        "interval_min": int(min_interval_minutes),
        "results": results,
    }


def test_preference_model(task_type: str = "general") -> dict:
    pref = get_preference(task_type)
    if not pref or not pref.get("primary_model_id"):
        raise ValueError("Nenhum modelo preferido definido para %s" % task_type)
    return invoke(pref["primary_model_id"], task_type=task_type, origin="test_preference")


def sanitize_nul_chars(value: Any) -> tuple[Any, int]:
    """Remove caracteres NUL (U+0000) recursivamente de strings, listas e dicionarios.

    Retorna (valor_limpo, quantidade_removida). Evita HTTP 400
    'Prompt text cannot contain a NUL (U+0000) character' em agentes como o
    OpenCode quando o historico ou leitura de arquivos UTF-16/binarios contem NUL.
    """
    if isinstance(value, str):
        if "\x00" not in value:
            return value, 0
        cnt = value.count("\x00")
        return value.replace("\x00", ""), cnt
    if isinstance(value, list):
        total = 0
        changed = False
        out_list = []
        for item in value:
            clean_item, n = sanitize_nul_chars(item)
            if n:
                total += n
                changed = True
            out_list.append(clean_item)
        return (out_list if changed else value), total
    if isinstance(value, dict):
        total = 0
        changed = False
        out_dict: dict[Any, Any] = {}
        for k, v in value.items():
            clean_k, nk = sanitize_nul_chars(k)
            clean_v, nv = sanitize_nul_chars(v)
            if nk or nv:
                total += nk + nv
                changed = True
            out_dict[clean_k] = clean_v
        return (out_dict if changed else value), total
    return value, 0


def sanitize_json_payload_bytes(raw_body: bytes | None) -> tuple[bytes | None, int]:
    """Remove bytes NUL (0x00) e escapes JSON \\u0000 de um payload HTTP antes de enviar ao upstream."""
    if not raw_body:
        return raw_body, 0
    has_raw_nul = b"\x00" in raw_body
    has_escaped_nul = b"\\u0000" in raw_body or b"\\U0000" in raw_body
    if not has_raw_nul and not has_escaped_nul:
        return raw_body, 0
    removed = raw_body.count(b"\x00")
    cleaned_bytes = raw_body.replace(b"\x00", b"") if has_raw_nul else raw_body
    try:
        parsed = json.loads(cleaned_bytes.decode("utf-8", errors="replace"))
    except Exception:
        return cleaned_bytes, removed
    clean_obj, n_str = sanitize_nul_chars(parsed)
    removed += n_str
    if removed <= 0:
        return raw_body, 0
    return json.dumps(clean_obj, ensure_ascii=False).encode("utf-8"), removed


def apply_relay_model_payload(provider_id: str, raw_body: bytes | None,
                              model_id_hint: str | None = None) -> bytes | None:
    """Mescla o payload extra configurado no modelo, sanitiza NUL (U+0000) e reescreve `model`."""
    if not raw_body or not raw_body.strip():
        return raw_body
    raw_body, _ = sanitize_json_payload_bytes(raw_body)
    try:
        body = json.loads(raw_body.decode("utf-8"))
    except Exception:
        return raw_body
    if not isinstance(body, dict):
        return raw_body
    model_name = body.get("model")
    conn = db.connect()
    try:
        row = None
        if model_id_hint:
            row = conn.execute(
                """SELECT c.payload, c.model_parameter, m.external_model_id
                   FROM model_configurations c JOIN models m ON m.id=c.model_id
                   WHERE m.id=? AND m.provider_id=? LIMIT 1""",
                (model_id_hint, provider_id),
            ).fetchone()
        if row is None:
            if not isinstance(model_name, str) or not model_name.strip():
                return raw_body
            row = conn.execute(
                """SELECT c.payload, c.model_parameter, m.external_model_id
                   FROM model_configurations c JOIN models m ON m.id=c.model_id
                   WHERE m.provider_id=? AND (m.external_model_id=? OR c.model_parameter=?)
                   ORDER BY CASE WHEN m.external_model_id=? THEN 0 ELSE 1 END LIMIT 1""",
                (provider_id, model_name, model_name, model_name),
            ).fetchone()
        if row is None:
            return raw_body
        extra = db.json_load(row["payload"], {})
        merged = dict(body)
        if isinstance(extra, dict):
            merged.update(extra)
        real = (row["model_parameter"] or row["external_model_id"] or "").strip()
        if real:
            merged["model"] = real
        return json.dumps(merged, ensure_ascii=False).encode("utf-8")
    finally:
        conn.close()


def relay_upstream_open(
    provider_id: str,
    subpath: str,
    method: str,
    raw_body: bytes | None,
    incoming_headers: dict[str, str],
    timeout: float = 180.0,
) -> tuple[int, dict[str, str], Any, bytes | None]:
    """Repassa requisicao HTTP ao fornecedor via Keep-Alive pool com failover automatico entre tokens.

    Retorna (status, resp_headers, open_response_or_None, error_body_bytes_or_None).
    Quando `open_response` e nao-nulo, o chamador deve ler com `read1()` e fechar o stream.
    """
    provider = providers.get_provider(provider_id)
    if not provider:
        err = json.dumps({"error": {"message": "Fornecedor nao encontrado"}}).encode("utf-8")
        return 404, {"Content-Type": "application/json"}, None, err
    base = (provider.get("base_url") or "").strip().rstrip("/")
    if not base or not base.startswith(("http://", "https://")):
        err = json.dumps({"error": {"message": "Fornecedor sem URL base configurada"}}).encode("utf-8")
        return 502, {"Content-Type": "application/json"}, None, err

    clean_sub = "/" + subpath.lstrip("/") if subpath else ""
    target_url = base + clean_sub
    model_hint = ""
    for hk, hv in incoming_headers.items():
        if hk.lower() == "x-cqb-model-id" and hv:
            model_hint = str(hv).strip()
            break
    raw_body, nuls_removed = sanitize_json_payload_bytes(raw_body)
    raw_body = apply_relay_model_payload(provider_id, raw_body, model_id_hint=model_hint or None)
    if nuls_removed > 0:
        try:
            from . import monitor
            monitor.record_event(
                kind="gateway", severity="info", agent="Gateway",
                provider_id=provider_id, provider_name=str(provider.get("name") or provider_id),
                message="Removido(s) %d caractere(s) NUL (U+0000) do prompt antes de enviar ao fornecedor." % nuls_removed,
            )
        except Exception:
            pass
    auth_none = (provider.get("auth_type") or "bearer").lower() == "none"
    plan = token_router.plan_provider_route(provider_id, policy="auto", include_raw=True)
    initial_creds = list(plan.get("ordered_rows") or [])
    if auth_none:
        initial_creds = initial_creds or [{"id": None, "label": "(sem autenticacao)", "secret": ""}]
    if not initial_creds:
        if plan.get("cooldown_count", 0) > 0:
            rec_at = plan.get("next_recovery_at") or ""
            rec_sec = int(plan.get("next_recovery_sec") or 60)
            err = json.dumps({
                "error": {
                    "message": "Todos os tokens de %s estão em cooldown (próxima recuperação em %ds%s)" % (
                        provider["name"], rec_sec, (" — " + rec_at) if rec_at else ""
                    ),
                    "next_recovery_at": rec_at,
                }
            }).encode("utf-8")
            return 429, {"Content-Type": "application/json", "Retry-After": str(rec_sec)}, None, err
        err = json.dumps({"error": {"message": "Nenhuma credencial ativa/saudável para %s" % provider["name"]}}).encode("utf-8")
        return 401, {"Content-Type": "application/json"}, None, err

    skip_hdrs = {
        "host", "content-length", "connection", "keep-alive", "transfer-encoding",
        "proxy-authenticate", "proxy-authorization", "te", "trailer", "upgrade",
        "authorization", "x-api-key", "accept-encoding", "x-cqb-model-id",
    }
    base_extra: dict[str, str] = {}
    for k, v in incoming_headers.items():
        lk = k.lower()
        if lk not in skip_hdrs and v is not None:
            base_extra[k] = v

    last_status = 502
    last_headers: dict[str, str] = {"Content-Type": "application/json"}
    last_body = b'{"error":{"message":"Falha ao conectar ao fornecedor"}}'
    failed_migrations: list[dict[str, Any]] = []
    tried_ids: set[str] = set()
    model_hint_name = ""
    try:
        if raw_body:
            _parsed_body = json.loads(raw_body.decode("utf-8"))
            if isinstance(_parsed_body, dict):
                model_hint_name = str(_parsed_body.get("model") or "")
    except Exception:
        model_hint_name = ""

    profile = plan.get("profile") or token_router.get_provider_profile(provider_id, provider_row=provider)
    immediate_429 = bool(profile.get("failover_immediate_on_429", True))
    transient_statuses = {408, 425, 429, 500, 502, 503, 504}
    next_cred: dict | None = initial_creds[0]
    attempts_used = 0
    while next_cred is not None and attempts_used < MAX_TOKEN_ATTEMPTS:
        cred = next_cred
        next_cred = None
        attempts_used += 1
        if cred.get("id"):
            tried_ids.add(str(cred["id"]))
        secret = ""
        if cred.get("secret"):
            try:
                secret = security.unprotect(cred["secret"])
            except Exception:
                secret = ""
        headers = providers._provider_headers(provider, secret, extra=base_extra)
        headers.setdefault("User-Agent", providers.USER_AGENT)
        resp = None
        err_bytes = b""
        net_exc: Exception | None = None
        has_alt = (
            bool(cred.get("id"))
            and token_router.has_alternate_token(provider_id, cred.get("id"), exclude_ids=tried_ids)
        )
        for attempt in range(3):
            try:
                resp = http_pool.open_pooled_request(
                    method.upper(), target_url, headers=headers, body=raw_body, timeout=timeout
                )
            except (TimeoutError, ConnectionError, OSError) as exc:
                net_exc = exc
                last_status = 504 if "timed out" in str(exc).lower() else 502
                last_body = json.dumps({"error": {"message": str(exc)}}).encode("utf-8")
                resp = None
                if attempt < 2 and not has_alt:
                    time.sleep(0.5 * (2 ** attempt))
                    continue
                break

            if 200 <= resp.status < 300:
                token_router.record_token_success(
                    provider_id,
                    cred if cred.get("id") else None,
                    http_status=int(resp.status),
                    migrated_from=failed_migrations or None,
                    model_id=model_hint or None,
                    sync_addon=bool(failed_migrations),
                )
                resp_hdrs = {k: v for k, v in resp.headers.items()}
                if failed_migrations:
                    resp_hdrs["X-CQb-Token-Migrated"] = "1"
                    resp_hdrs["X-CQb-Token-From"] = str(failed_migrations[0].get("label") or "")
                    resp_hdrs["X-CQb-Token-To"] = str(cred.get("label") or "")
                return int(resp.status), resp_hdrs, resp, None

            # Resposta HTTP >= 300: le corpo de erro e fecha (devolvendo conexao ao pool se possivel)
            try:
                err_bytes = resp.read()
            finally:
                resp.close()
            # Em 429 com outro token elegivel no mesmo fornecedor, migra imediatamente sem dormir
            if int(resp.status) == 429 and immediate_429 and has_alt:
                break
            if int(resp.status) in transient_statuses and attempt < 2:
                time.sleep(0.5 * (2 ** attempt))
                continue
            break

        if resp is None:
            if net_exc is not None:
                try:
                    from . import monitor
                    monitor.record_event(
                        kind="gateway", severity="error", agent="Gateway",
                        model_name=model_hint_name, provider_id=provider_id,
                        provider_name=str(provider.get("name") or provider_id),
                        status_code=last_status,
                        message="Falha de rede/timeout ao chamar %s (%s): %s" % (
                            provider.get("name") or provider_id, model_hint_name or "modelo", type(net_exc).__name__),
                        detail=str(net_exc),
                    )
                except Exception:
                    pass
            if cred.get("id"):
                remaining = token_router.ordered_credentials_for_routing(provider_id, policy="auto", exclude_ids=tried_ids)
                next_cred = remaining[0] if remaining else None
            continue
        err_text = err_bytes.decode("utf-8", errors="replace")
        try:
            err_payload = json.loads(err_text) if err_text else None
        except ValueError:
            err_payload = None
        state, msg = providers.classify_error(resp.status, err_text)
        detail = providers.extract_error_detail(err_payload, err_text)
        if detail:
            msg = "%s: %s" % (msg, detail)
        last_status = int(resp.status)
        last_headers = {k: v for k, v in resp.headers.items()}
        last_headers.setdefault("Content-Type", "application/json")
        last_body = err_bytes or json.dumps({"error": {"message": msg}}).encode("utf-8")

        is_mgmt_key_err = state == providers.STATE_MODEL_NO_ACCESS and "management key" in err_text.lower()
        if cred.get("id") and (state in CREDENTIAL_FAILOVER_STATES or is_mgmt_key_err):
            mig_res = token_router.record_token_failure_and_migrate(
                provider_id=provider_id,
                credential=cred,
                state=state,
                http_status=int(resp.status),
                headers=last_headers,
                error_body=err_text,
                message=msg,
                exclude_ids=tried_ids,
                model_id=model_hint or None,
            )
            exp = mig_res.get("expiration") or {}
            failed_migrations.append({
                "label": cred.get("label") or "token",
                "state": state,
                "reset_at": exp.get("reset_at"),
                "is_permanent": bool(exp.get("is_permanent")),
            })
            next_cred = mig_res.get("next_credential")
            continue
        return last_status, last_headers, None, last_body

    return last_status, last_headers, None, last_body


CROSS_PROVIDER_FAILOVER_STATUSES = {401, 402, 403, 408, 425, 429, 500, 502, 503, 504}


def build_handoff_payload(
    raw_body: bytes | None,
    target_model_id: str,
    from_model_label: str,
    from_provider_label: str,
    include_handoff_note: bool = True,
) -> bytes:
    """Prepara payload JSON para failover cross-provider com nota opcional de transferencia de contexto."""
    try:
        body = json.loads((raw_body or b"{}").decode("utf-8"))
    except Exception:
        return raw_body or b"{}"
    if not isinstance(body, dict):
        return raw_body or b"{}"
    merged = dict(body)
    merged["model"] = target_model_id
    if include_handoff_note and isinstance(merged.get("messages"), list):
        note_text = (
            "[Transferência automática de modelo] A conversa foi continuada a partir de %s (%s) "
            "devido a limite de cota/taxa. Continue exatamente de onde parou, preservando idioma, "
            "estilo e objetivo do usuário sem mencionar a troca técnica, salvo se perguntado."
            % (from_model_label, from_provider_label)
        )
        msgs = list(merged["messages"])
        already = any(
            isinstance(m, dict) and "[Transferência automática de modelo]" in str(m.get("content") or "")
            for m in msgs
        )
        if not already:
            msgs.insert(0, {"role": "system", "content": note_text})
        merged["messages"] = msgs
    return json.dumps(merged, ensure_ascii=False).encode("utf-8")


def _select_cross_provider_candidates(
    primary_model: dict[str, Any],
    only_free: bool = True,
    max_candidates: int = 3,
) -> list[dict[str, Any]]:
    """Seleciona modelos alternativos saudaveis de outros fornecedores com token ativo."""
    primary_id = str(primary_model.get("id") or "")
    primary_pid = str(primary_model.get("provider_id") or "")
    pool = providers.list_gateway_models() or []
    picked: list[dict[str, Any]] = []
    seen_provs = {primary_pid}

    def _is_candidate(m: dict[str, Any], require_free: bool) -> bool:
        if not isinstance(m, dict):
            return False
        if str(m.get("id") or "") == primary_id:
            return False
        pid = str(m.get("provider_id") or "")
        if not pid or pid in seen_provs:
            return False
        if m.get("availability_status") == "unavailable":
            return False
        if m.get("chat_compatible") is False:
            return False
        if require_free and not m.get("is_free"):
            return False
        return True

    # 1a passada: prioriza modelos gratuitos de provedores distintos
    for m in pool:
        if len(picked) >= max_candidates:
            break
        if _is_candidate(m, require_free=True):
            seen_provs.add(str(m.get("provider_id") or ""))
            picked.append(m)
    # 2a passada: se only_free=False e ainda ha vagas, completa com outros provedores ativos
    if not only_free and len(picked) < max_candidates:
        for m in pool:
            if len(picked) >= max_candidates:
                break
            if _is_candidate(m, require_free=False):
                seen_provs.add(str(m.get("provider_id") or ""))
                picked.append(m)
    return picked


def _inject_auto_memory_into_body(raw_body: bytes | None) -> bytes | None:
    """Se claude-mem estiver em modo 'auto', injeta memorias locais relevantes no payload do gateway."""
    try:
        from . import agent_tools
        body = json.loads((raw_body or b"{}").decode("utf-8"))
        if not isinstance(body, dict) or not isinstance(body.get("messages"), list):
            return raw_body
        msgs = list(body["messages"])
        if any(isinstance(m, dict) and "[Memória local de sessões anteriores" in str(m.get("content") or "") for m in msgs):
            return raw_body
        user_text = " ".join(
            str(m.get("content") or "") for m in msgs[-3:] if isinstance(m, dict) and m.get("role") == "user"
        ).strip()
        if not user_text:
            return raw_body
        mem_block = agent_tools.auto_memory_context_for_prompt(user_text)
        if not mem_block:
            return raw_body
        msgs.insert(0, {"role": "system", "content": mem_block})
        body["messages"] = msgs
        return json.dumps(body, ensure_ascii=False).encode("utf-8")
    except Exception:
        return raw_body


def relay_gateway_chat_open(
    primary_model: dict[str, Any],
    raw_body: bytes | None,
    incoming_headers: dict[str, str],
    timeout: float = GATEWAY_TIMEOUT_SECONDS,
) -> tuple[int, dict[str, str], Any, bytes | None, dict[str, Any]]:
    """Executa relay de chat do gateway com memoria automatica (claude-mem) e failover cross-provider (freellmapi-router)."""
    from . import agent_tools, modules, monitor

    t0 = time.time()
    raw_body = _inject_auto_memory_into_body(raw_body)
    headers = dict(incoming_headers or {})
    headers["X-CQb-Model-Id"] = str(primary_model.get("id") or "")
    primary_pid = str(primary_model.get("provider_id") or "")
    primary_mid = str(primary_model.get("id") or "")
    primary_name = str(primary_model.get("external_model_id") or primary_model.get("display_name") or primary_mid)
    status, resp_hdrs, stream_resp, err_body = relay_upstream_open(
        primary_pid,
        "chat/completions",
        "POST",
        raw_body,
        headers,
        timeout=timeout,
    )
    latency_ms = max(0, int((time.time() - t0) * 1000))
    try:
        _record_usage(primary_pid, None, primary_mid, int(status), None if int(status) < 400 else "http_%s" % status, latency_ms, 0)
    except Exception:
        pass
    if 200 <= int(status) < 300 and stream_resp is not None:
        return status, resp_hdrs, stream_resp, err_body, primary_model

    if int(status) not in CROSS_PROVIDER_FAILOVER_STATUSES:
        return status, resp_hdrs, stream_resp, err_body, primary_model

    cfg = modules.cross_provider_router_settings()
    mode = cfg.get("mode", "off")
    manual_hdr = ""
    for hk, hv in headers.items():
        if hk.lower() == "x-cqb-cross-failover":
            manual_hdr = str(hv or "").strip().lower()
            break
    allow_cross = (mode == "on")
    if not allow_cross:
        return status, resp_hdrs, stream_resp, err_body, primary_model

    candidates = _select_cross_provider_candidates(
        primary_model,
        only_free=bool(cfg.get("only_free", True)),
        max_candidates=int(cfg.get("max_fallbacks", 3)),
    )
    if not candidates:
        modules.append_module_log(
            "freellmapi-router",
            "WARN",
            "Failover cross-provider acionado apos HTTP %s em %s, mas nao ha outro fornecedor disponivel."
            % (status, primary_model.get("external_model_id") or primary_model.get("id")),
        )
        return status, resp_hdrs, stream_resp, err_body, primary_model

    from_model_label = str(primary_model.get("external_model_id") or primary_model.get("id") or "")
    from_prov_label = str(primary_model.get("provider_name") or primary_model.get("provider_id") or "")
    handoff = bool(cfg.get("handoff_note", True))

    for cand in candidates:
        cand_ext = str(cand.get("external_model_id") or cand.get("id") or "")
        fb_body = build_handoff_payload(
            raw_body,
            target_model_id=cand_ext,
            from_model_label=from_model_label,
            from_provider_label=from_prov_label,
            include_handoff_note=handoff,
        )
        # Nunca repassa memoria local a outro fornecedor no failover cross-provider
        try:
            fb_obj = json.loads(fb_body.decode("utf-8"))
            if isinstance(fb_obj, dict) and isinstance(fb_obj.get("messages"), list):
                fb_obj["messages"] = [
                    m for m in fb_obj["messages"]
                    if "[Dados locais de sessões anteriores" not in str(m.get("content") or "")
                ]
                fb_body = json.dumps(fb_obj, ensure_ascii=False).encode("utf-8")
        except Exception:
            pass
        fb_headers = dict(headers)
        fb_headers["X-CQb-Model-Id"] = str(cand.get("id") or "")
        fb_t0 = time.time()
        fb_status, fb_hdrs, fb_stream, fb_err = relay_upstream_open(
            str(cand.get("provider_id") or ""),
            "chat/completions",
            "POST",
            fb_body,
            fb_headers,
            timeout=timeout,
        )
        fb_latency = max(0, int((time.time() - fb_t0) * 1000))
        try:
            _record_usage(
                str(cand.get("provider_id") or ""), None, str(cand.get("id") or ""),
                int(fb_status), None if int(fb_status) < 400 else "http_%s" % fb_status, fb_latency, 1,
            )
        except Exception:
            pass
        if 200 <= int(fb_status) < 300 and fb_stream is not None:
            agent_tools.record_hud_metric("cross_failovers", 1)
            out_hdrs = dict(fb_hdrs or {})
            out_hdrs["X-CQb-Failover-From"] = from_model_label
            out_hdrs["X-CQb-Failover-Model"] = cand_ext
            modules.append_module_log(
                "freellmapi-router",
                "INFO",
                "Failover cross-provider: %s (%s, HTTP %s) -> %s (%s)%s." % (
                    from_model_label, from_prov_label, status,
                    cand_ext, cand.get("provider_name") or cand.get("provider_id"),
                    " [com nota de contexto]" if handoff else "",
                ),
            )
            try:
                monitor.record_event(
                    kind="gateway", severity="warn", agent="Gateway",
                    model_id=str(cand.get("id") or ""), model_name=cand_ext,
                    provider_id=str(cand.get("provider_id") or ""),
                    provider_name=str(cand.get("provider_name") or cand.get("provider_id") or ""),
                    status_code=int(fb_status), latency_ms=fb_latency,
                    message="Failover cross-provider: %s (%s, HTTP %s) -> %s (%s)" % (
                        from_model_label, from_prov_label, status,
                        cand_ext, cand.get("provider_name") or cand.get("provider_id"),
                    ),
                )
            except Exception:
                pass
            notifications.notify(
                title="Failover automático entre fornecedores",
                message_safe="%s (%s) atingiu HTTP %s; sessão transferida automaticamente para %s (%s)." % (
                    from_model_label, from_prov_label, status,
                    cand_ext, cand.get("provider_name") or cand.get("provider_id"),
                ),
                severity="info",
                provider_id=cand.get("provider_id"),
                model_id=cand.get("id"),
            )
            return fb_status, out_hdrs, fb_stream, fb_err, cand

    modules.append_module_log(
        "freellmapi-router",
        "WARN",
        "Failover cross-provider tentou %d alternativa(s) apos HTTP %s em %s, sem sucesso."
        % (len(candidates), status, from_model_label),
    )
    return status, resp_hdrs, stream_resp, err_body, primary_model
