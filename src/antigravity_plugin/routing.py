"""Preferencias de modelo, selecao de credenciais, failover e teste de inferencia."""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from . import db, http_pool, notifications, providers, security

TASK_TYPES = ["general", "programming", "research", "analysis", "image", "video", "writing", "reasoning"]
MAX_TOKEN_ATTEMPTS = 20
MAX_FALLBACK_DEPTH = 2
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


def _ordered_credentials(provider_id: str, prefer_id: str | None = None,
                         policy: str = "auto") -> list[dict]:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT * FROM credentials WHERE provider_id=? AND enabled=1 ORDER BY priority ASC, created_at ASC",
            (provider_id,),
        ).fetchall()
    finally:
        conn.close()
    creds = [db.row_to_dict(r) for r in rows]
    if (policy or "auto").lower() == "first":
        return creds[:1]
    if prefer_id:
        creds.sort(key=lambda c: 0 if c["id"] == prefer_id else 1)
    else:
        # saudaveis primeiro, mantendo prioridade dentro de cada grupo
        hard_bad = (providers.STATE_INVALID_TOKEN, providers.STATE_EXPIRED, providers.STATE_NO_CREDITS,
                    providers.STATE_QUOTA, providers.STATE_BUDGET)
        soft_bad = (providers.STATE_RATE_LIMITED, providers.STATE_TIMEOUT, providers.STATE_NETWORK)
        creds.sort(key=lambda c: 2 if (c.get("status") in hard_bad) else (1 if (c.get("status") in soft_bad) else 0))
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
        # Mesmo quando auth_type != 'none', tenta 1 chamada sem token:
        # alguns modelos/fornecedores gratuitos funcionam sem autenticacao.
        tried_without_token = not auth_none
        creds = [{"id": None, "label": "(sem token)" if tried_without_token else "(sem autenticacao)", "secret_mask": "", "secret": ""}]

    attempts_log = []
    last = {"ok": False, "status": "unknown_error", "message": "Falha desconhecida"}
    no_poison_states = {
        providers.STATE_MODEL_UNAVAILABLE,
        providers.STATE_UNSUPPORTED_API,
        providers.STATE_CONFIG_ERROR,
        providers.STATE_NETWORK,
        providers.STATE_TIMEOUT,
    }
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
        err_body = ""
        try:
            status_code, resp, _ = providers.http_request("POST", invoke_url, headers=headers, body=payload, timeout=timeout)
            latency = int((time.time() - start) * 1000)
            if 200 <= int(status_code) < 300:
                reply = _extract_reply(resp)
                if cred.get("id"):
                    _update_cred_after_call(cred["id"], providers.STATE_VALID, "Chamada bem-sucedida", "200")
                _record_usage(provider["id"], cred.get("id"), model["id"], int(status_code), None, latency, attempt_index)
                rotated = len(attempts_log) > 0
                rotated_from = attempts_log[0].get("credential") if rotated else None
                if rotated:
                    notifications.notify(
                        title="Failover de token em %s" % provider["name"],
                        message_safe="%s falhou (%s); modelo alternou automaticamente para %s." % (
                            rotated_from or "token anterior",
                            attempts_log[0].get("status") or "cota/erro",
                            cred.get("label") or "proximo token",
                        ),
                        severity="info",
                        provider_id=provider["id"],
                        credential_id=cred.get("id"),
                        model_id=model["id"],
                    )
                    try:
                        from . import proxy_manager
                        proxy_manager.write_addon_models()
                    except Exception:
                        pass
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
            _update_cred_after_call(cred["id"], state, msg, str(status_code or ""))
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
                     providers.STATE_UNSUPPORTED_API, providers.STATE_NETWORK):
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
    if result.get("status") == "model_unavailable":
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
    if availability == "unavailable" and status not in (providers.STATE_UNSUPPORTED_API, providers.STATE_NO_TOKEN):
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
    """Primeira checagem ao ligar para fornecedores sem token ativo.

    Modelos/fornecedores que respondem 200 sem token permanecem ativos e disponiveis.
    Fornecedores que exigem autenticacao (401/403/sem URL) tem seus modelos nao testados
    marcados automaticamente como indisponiveis (test_status='sem_token') ate receberem token.
    """
    from concurrent.futures import ThreadPoolExecutor

    conn = db.connect()
    try:
        active_cred_provs = {
            r["provider_id"]
            for r in conn.execute("SELECT DISTINCT provider_id FROM credentials WHERE enabled=1").fetchall()
        }
        provs = [
            db.row_to_dict(r)
            for r in conn.execute(
                "SELECT * FROM providers WHERE enabled=1 AND LOWER(COALESCE(auth_type, 'bearer')) != 'none'"
            ).fetchall()
        ]
        targets: list[tuple[dict, dict]] = []
        for p in provs:
            if p["id"] in active_cred_provs:
                continue
            rows = conn.execute(
                """SELECT id, provider_id, external_model_id, display_name, pricing_metadata,
                          availability_status, tested, test_status
                   FROM models
                   WHERE provider_id=? AND enabled=1 AND availability_status='available' AND tested=0
                   ORDER BY display_name COLLATE NOCASE""",
                (p["id"],),
            ).fetchall()
            if not rows:
                continue
            # Escolhe 1 modelo representativo compativel com chat (preferindo modelos free)
            cand = None
            for r in rows:
                d = db.row_to_dict(r)
                if providers.chat_incompatibility_reason(d):
                    continue
                if providers.is_free_model(d):
                    cand = d
                    break
                if cand is None:
                    cand = d
            if cand is not None:
                targets.append((p, cand))
    finally:
        conn.close()

    if not targets:
        return {"ok": True, "checked_providers": 0, "tokenless_ok": 0, "marked_unavailable": 0}

    def _probe_one(pair: tuple[dict, dict]) -> tuple[str, str, bool, str]:
        prov, sample = pair
        base = (prov.get("base_url") or "").strip()
        if not base or not base.startswith(("http://", "https://")):
            return prov["id"], sample["id"], False, providers.STATE_NO_TOKEN
        model_full = providers.get_model(sample["id"])
        if not model_full:
            return prov["id"], sample["id"], False, providers.STATE_NO_TOKEN
        # Ajusta timeout curto apenas para esta sonda inicial
        cfg = dict(model_full.get("config") or {})
        cfg["timeout"] = int(max(5.0, float(timeout)) * 1000)
        model_full["config"] = cfg
        res = _try_model_once(model_full, [{"role": "user", "content": "ping"}], max_tokens=8)
        return prov["id"], sample["id"], bool(res.get("ok")), str(res.get("status") or "")

    tokenless_ok = 0
    marked_unavailable = 0
    ts = db.now_iso()
    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(_probe_one, targets))

    conn = db.connect()
    try:
        for pid, sample_id, ok, st in outcomes:
            if ok:
                tokenless_ok += 1
                conn.execute(
                    "UPDATE models SET tested=1, test_status='ok', availability_status='available', last_verified_at=?, updated_at=? WHERE id=?",
                    (ts, ts, sample_id),
                )
            elif st in (
                providers.STATE_NO_TOKEN, providers.STATE_INVALID_TOKEN,
                providers.STATE_EXPIRED, providers.STATE_MODEL_NO_ACCESS,
                providers.STATE_QUOTA, providers.STATE_NO_CREDITS,
            ):
                cur = conn.execute(
                    """UPDATE models SET availability_status='unavailable', test_status=?, last_verified_at=?, updated_at=?
                       WHERE provider_id=? AND tested=0 AND availability_status='available'""",
                    (providers.STATE_NO_TOKEN, ts, ts, pid),
                )
                marked_unavailable += cur.rowcount
        conn.commit()
    finally:
        conn.close()

    return {
        "ok": True,
        "checked_providers": len(targets),
        "tokenless_ok": tokenless_ok,
        "marked_unavailable": marked_unavailable,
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
                 AND COALESCE(m.test_status, '') != ?
               ORDER BY COALESCE(m.last_verified_at, '') ASC""",
            (providers.STATE_UNSUPPORTED_API,),
        ).fetchall()
        cred_provs = {
            r["provider_id"]
            for r in conn.execute("SELECT DISTINCT provider_id FROM credentials WHERE enabled=1").fetchall()
        }
    finally:
        conn.close()

    due: list[dict] = []
    for r in rows:
        d = db.row_to_dict(r)
        auth_none = (d.get("auth_type") or "bearer").lower() == "none"
        if not auth_none and d["provider_id"] not in cred_provs:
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


def apply_relay_model_payload(provider_id: str, raw_body: bytes | None,
                              model_id_hint: str | None = None) -> bytes | None:
    """Mescla o payload extra configurado no modelo e reescreve `model` para o parametro real do upstream."""
    if not raw_body or not raw_body.strip():
        return raw_body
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
    raw_body = apply_relay_model_payload(provider_id, raw_body, model_id_hint=model_hint or None)
    creds = _ordered_credentials(provider_id, policy="auto")
    auth_none = (provider.get("auth_type") or "bearer").lower() == "none"
    if auth_none:
        creds = creds or [{"id": None, "label": "(sem autenticacao)", "secret": ""}]
    if not creds:
        err = json.dumps({"error": {"message": "Nenhuma credencial ativa para %s" % provider["name"]}}).encode("utf-8")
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
    failed_labels: list[tuple[str, str]] = []

    transient_statuses = {408, 425, 429, 500, 502, 503, 504}
    for cred in creds[:MAX_TOKEN_ATTEMPTS]:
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
        for attempt in range(3):
            try:
                resp = http_pool.open_pooled_request(
                    method.upper(), target_url, headers=headers, body=raw_body, timeout=timeout
                )
            except (TimeoutError, ConnectionError, OSError) as exc:
                last_status = 504 if "timed out" in str(exc).lower() else 502
                last_body = json.dumps({"error": {"message": str(exc)}}).encode("utf-8")
                resp = None
                if attempt < 2:
                    time.sleep(0.5 * (2 ** attempt))
                    continue
                return last_status, last_headers, None, last_body

            if 200 <= resp.status < 300:
                # Evita escrita redundante no SQLite quando o token ja esta marcado como valid
                if cred.get("id") and cred.get("status") != providers.STATE_VALID:
                    _update_cred_after_call(cred["id"], providers.STATE_VALID, "Chamada via relay bem-sucedida", str(resp.status))
                if failed_labels:
                    notifications.notify(
                        title="Failover de token em %s" % provider["name"],
                        message_safe="%s atingiu %s; requisicao alternada automaticamente para %s." % (
                            failed_labels[0][0], failed_labels[0][1], cred.get("label") or "proximo token"),
                        severity="info",
                        provider_id=provider_id,
                        credential_id=cred.get("id"),
                    )
                resp_hdrs = {k: v for k, v in resp.headers.items()}
                return int(resp.status), resp_hdrs, resp, None

            # Resposta HTTP >= 300: le corpo de erro e fecha (devolvendo conexao ao pool se possivel)
            try:
                err_bytes = resp.read()
            finally:
                resp.close()
            if int(resp.status) in transient_statuses and attempt < 2:
                time.sleep(0.5 * (2 ** attempt))
                continue
            break

        if resp is None:
            return last_status, last_headers, None, last_body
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
            _update_cred_after_call(cred["id"], state, msg, str(resp.status))
            failed_labels.append((cred.get("label") or "token", state))
            continue
        return last_status, last_headers, None, last_body

    return last_status, last_headers, None, last_body
