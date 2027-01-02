"""Integracao com o Antigravity IDE e o complemento Node antigravity-add-model."""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any

from . import db, notifications, providers, security

NODE_HELPER = Path(__file__).resolve().parent / "addon_crypto.js"
RESERVED_PORTS = {11434}
# Evita qualquer janela de console piscando quando o servidor/CLI roda em segundo plano.
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _addon_path() -> Path:
    val = db.get_setting("addon_path", "")
    return Path(val) if val else db.paths.default_addon_dir()


def _addon_data_dir() -> Path:
    val = db.get_setting("addon_data_dir", "")
    p = Path(val) if val else db.paths.default_addon_data_dir()
    p.mkdir(parents=True, exist_ok=True)
    return p


WEB_PORT_CANDIDATES: tuple[int, ...] = (
    50998, 50997, 50996, 50995, 50994, 50993, 50992, 50991, 50990,
    51001, 51002, 51003, 51004, 51005,
)


def get_port() -> int:
    try:
        return int(db.get_setting("access_port", "50999"))
    except ValueError:
        return 50999


def get_web_port() -> int:
    try:
        return int(db.get_setting("web_port", "50998"))
    except ValueError:
        return 50998


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.5)
    try:
        return s.connect_ex((host, int(port))) == 0
    except OSError:
        return False
    finally:
        s.close()


def port_is_free(port: int, host: str = "127.0.0.1") -> bool:
    if port_in_use(port, host):
        return False
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                try:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                except OSError:
                    pass
        else:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, int(port)))
        return True
    except OSError:
        return False
    finally:
        s.close()


def pick_available_web_port(preferred: int | None = None, host: str = "127.0.0.1") -> int:
    """Escolhe uma porta livre para a API/UI local sem colidir com o proxy do IDE nem com outros apps."""
    forbidden = {get_port(), 11434}
    order: list[int] = []
    if preferred is not None and int(preferred) > 0:
        order.append(int(preferred))
    cur = get_web_port()
    if cur not in order:
        order.append(cur)
    for cand in WEB_PORT_CANDIDATES:
        if cand not in order:
            order.append(cand)
    for cand in order:
        if cand in forbidden or cand < 1024 or cand > 65535:
            continue
        if port_is_free(cand, host):
            return cand
    # Ultimo recurso: porta efemera atribuida pelo sistema operacional.
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((host, 0))
        return int(s.getsockname()[1])
    finally:
        s.close()


def _run_node(script: str, args: list[str], timeout: int = 90) -> tuple[int, str, str]:
    addon = _addon_path()
    node = shutil.which("node") or "node"
    cmd = [node, str(addon / "scripts" / script)] + list(args)
    try:
        cp = subprocess.run(cmd, cwd=str(addon), capture_output=True, text=True, timeout=timeout,
                            encoding="utf-8", errors="replace", creationflags=CREATE_NO_WINDOW)
        return cp.returncode, cp.stdout or "", cp.stderr or ""
    except FileNotFoundError:
        return 127, "", "node nao encontrado"
    except subprocess.TimeoutExpired:
        return 124, "", "tempo esgotado ao executar %s" % script
    except OSError as exc:
        return 1, "", str(exc)


def _parse_json(text: str) -> Any:
    try:
        return json.loads(text)
    except Exception:
        # alguns scripts imprimem texto antes do JSON
        m = re.search(r"\{[\s\S]*\}\s*$", text or "")
        if m:
            try:
                return json.loads(m.group(0))
            except Exception:
                return None
        return None


def addon_ready() -> bool:
    addon = _addon_path()
    return (addon / "scripts" / "desktop-service.mjs").exists() and (addon / "dist" / "standaloneService.js").exists()


_SERVICE_STATUS_TTL = 10.0
_service_status_lock = threading.Lock()
_service_status_cache: dict | None = None
_service_status_cached_at = 0.0
_service_status_refreshing = False
_service_status_generation = 0


def _probe_service_status() -> dict:
    if not addon_ready():
        return {"status": "unavailable", "message": "complemento antigravity-add-model nao encontrado", "port": get_port()}
    code, out, err = _run_node("desktop-service.mjs", ["status"], timeout=30)
    data = _parse_json(out)
    if isinstance(data, dict):
        return data
    return {"status": "stopped" if code == 0 else "error", "raw": (out + err).strip()[:400], "port": get_port()}


def _store_service_status(data: dict) -> None:
    global _service_status_cache, _service_status_cached_at, _service_status_generation
    with _service_status_lock:
        _service_status_cache = dict(data)
        _service_status_cached_at = time.monotonic()
        _service_status_generation += 1


def invalidate_service_status() -> None:
    global _service_status_cache, _service_status_cached_at, _service_status_generation
    with _service_status_lock:
        _service_status_cache = None
        _service_status_cached_at = 0.0
        _service_status_generation += 1


def _refresh_service_status_bg(generation: int) -> None:
    global _service_status_refreshing, _service_status_cache, _service_status_cached_at
    try:
        data = _probe_service_status()
    except Exception as exc:
        data = {"status": "error", "message": str(exc)[:200], "port": get_port()}
    with _service_status_lock:
        _service_status_refreshing = False
        if generation == _service_status_generation:
            _service_status_cache = dict(data)
            _service_status_cached_at = time.monotonic()


def _start_service_status_refresh() -> bool:
    global _service_status_refreshing
    with _service_status_lock:
        if _service_status_refreshing:
            return False
        _service_status_refreshing = True
        generation = _service_status_generation
    threading.Thread(target=_refresh_service_status_bg, args=(generation,),
                     name="service-status-refresh", daemon=True).start()
    return True


def prewarm_service_status() -> None:
    """Dispara a verificacao do complemento em segundo plano, sem esperar o Node."""
    _start_service_status_refresh()


def service_status() -> dict:
    data = _probe_service_status()
    _store_service_status(data)
    return dict(data)


def service_status_fast() -> dict:
    """Status do complemento sem bloquear a API local.

    Mantem o ultimo resultado por alguns segundos; quando vence, responde o valor
    anterior enquanto atualiza em segundo plano. Sem cache previo, devolve
    "verificando" e dispara a primeira verificacao.
    """
    now = time.monotonic()
    with _service_status_lock:
        cached = _service_status_cache
        age = now - _service_status_cached_at
        if cached is not None and age < _SERVICE_STATUS_TTL:
            return dict(cached)
    _start_service_status_refresh()
    with _service_status_lock:
        cached = _service_status_cache
    if cached is not None:
        return dict(cached)
    return {"status": "verificando", "message": "verificando servico local", "port": get_port()}


def _status_running(data: dict | None = None) -> bool:
    if isinstance(data, dict):
        return (data.get("status") or "").lower() == "running"
    now = time.monotonic()
    with _service_status_lock:
        cached = _service_status_cache
        fresh = cached is not None and (now - _service_status_cached_at) < _SERVICE_STATUS_TTL
    d = cached if fresh else service_status()
    return (d.get("status") or "").lower() == "running"


def start_service(port: int | None = None) -> dict:
    try:
        if providers.deduplicate_credentials() > 0:
            write_addon_models()
    except Exception:
        pass
    if not addon_ready():
        return {"ok": False, "message": "complemento antigravity-add-model nao encontrado em %s" % _addon_path()}
    port = int(port or get_port())
    code, out, err = _run_node("desktop-service.mjs", ["start", "--port", str(port)], timeout=90)
    data = _parse_json(out) or {}
    ok = code == 0 and (data.get("status") or "").lower() == "running" and int(data.get("port") or port) == port
    if ok:
        _store_service_status(data)
    else:
        invalidate_service_status()
    return {"ok": ok, "message": (err or out or "").strip()[:400], "service": data, "port": port}


def stop_service() -> dict:
    if not addon_ready():
        return {"ok": True, "message": "complemento ausente", "service": {"status": "stopped"}}
    code, out, err = _run_node("desktop-service.mjs", ["stop"], timeout=60)
    data = _parse_json(out) or {}
    ok = code == 0
    if ok:
        _store_service_status(data or {"status": "stopped"})
    else:
        invalidate_service_status()
    return {"ok": ok, "message": (err or out or "").strip()[:400], "service": data}


def restart_service() -> dict:
    stop_service()
    return start_service()


def ide_status() -> dict:
    if not addon_ready():
        return {"applied": False, "message": "complemento ausente"}
    code, out, err = _run_node("ide.mjs", ["status"], timeout=30)
    data = _parse_json(out)
    return data if isinstance(data, dict) else {"applied": False, "raw": (out + err)[:400]}


def apply_ide_port(port: int) -> dict:
    if not addon_ready():
        return {"ok": False, "message": "complemento ausente"}
    code, out, err = _run_node("ide.mjs", ["apply", "--port", str(port)], timeout=60)
    data = _parse_json(out) or {}
    return {"ok": code == 0, "message": (err or out or "").strip()[:400], "result": data}


# ---------------------------------------------------------------------------
# Criptografia via helper Node do complemento
# ---------------------------------------------------------------------------
def _addon_crypto(op: str, values: list[str]) -> list[str]:
    if not values:
        return []
    addon = _addon_path()
    data_dir = _addon_data_dir()
    node = shutil.which("node") or "node"
    if not (addon / "dist" / "cryptoStore.js").exists():
        return list(values)
    try:
        cp = subprocess.run(
            [node, str(NODE_HELPER), str(addon), str(data_dir), op],
            input=json.dumps({"values": values}), capture_output=True, text=True, timeout=60,
            encoding="utf-8", errors="replace", creationflags=CREATE_NO_WINDOW,
        )
        if cp.returncode == 0:
            out = _parse_json(cp.stdout)
            if isinstance(out, dict) and isinstance(out.get("values"), list) and len(out["values"]) == len(values):
                return [str(x) if x is not None else "" for x in out["values"]]
    except Exception:
        pass
    return list(values)


# ---------------------------------------------------------------------------
# Geracao do custom_models.json do complemento a partir do banco
# ---------------------------------------------------------------------------
def _slug(text: str) -> str:
    base = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-zA-Z0-9._-]+", "-", base).strip("-").lower()
    return s[:70] or "model"


_ADDON_PROVIDER_IDS = ("nvidia", "tokenrouter", "openrouter", "huggingface")


def _build_addon_model_list() -> tuple[list[dict], list[str], list[str]]:
    """Monta a lista de modelos para o custom_models.json, as chaves em texto puro (a cifrar) e os ids
    bloqueados por falta de token ativo.

    Regra: fornecedor com auth_type != 'none' e sem credencial ativa com segredo decifravel nunca
    exporta modelos (nem os que ja foram testados com sucesso sem token no passado).
    """
    conn = db.connect()
    try:
        curated = db.get_setting_conn(conn, "antigravity_models_curated", "0") == "1"
        prov_rows = conn.execute(
            "SELECT * FROM providers WHERE enabled=1 AND provider_type IN ('cloud','gateway','custom','local')"
        ).fetchall()
        entries: list[dict] = []
        plaintext_keys: list[str] = []
        skipped: list[str] = []
        used_names: set[str] = set()
        for prov_row in prov_rows:
            prov = db.row_to_dict(prov_row)
            if prov["id"] == "ollama" and not curated:
                continue
            base_url = (prov.get("base_url") or "").strip().rstrip("/")
            if not base_url:
                continue
            cred_count = conn.execute(
                "SELECT COUNT(*) n FROM credentials WHERE provider_id=? AND enabled=1",
                (prov["id"],),
            ).fetchone()["n"]
            cred = providers.pick_credential(prov["id"])
            secret = ""
            if cred:
                try:
                    secret = security.unprotect(cred["secret"])
                except Exception:
                    secret = ""
            auth_none = (prov.get("auth_type") or "bearer").lower() == "none"
            use_relay = (cred_count >= 2) and not auth_none
            relay_url = "http://127.0.0.1:%d/relay/%s" % (get_web_port(), prov["id"])
            curated_clause = " AND m.show_in_antigravity=1" if curated else ""
            models = conn.execute(
                """SELECT m.*,
                          c.invoke_url AS cfg_invoke_url,
                          c.model_parameter AS cfg_model_parameter,
                          c.timeout AS cfg_timeout
                   FROM models m LEFT JOIN model_configurations c ON c.model_id = m.id
                   WHERE m.provider_id=? AND m.enabled=1 AND m.availability_status != 'unavailable'
                     AND COALESCE(c.enabled, 1)=1%s
                   ORDER BY m.display_name COLLATE NOCASE""" % curated_clause,
                (prov["id"],),
            ).fetchall()
            if (not auth_none) and not secret:
                # Fornecedor sem token ativo: nenhum modelo pode ser exportado.
                for mrow in models:
                    m = db.row_to_dict(mrow)
                    if providers.chat_incompatibility_reason(m):
                        continue
                    skipped.append(m["id"])
                continue
            for mrow in models:
                m = db.row_to_dict(mrow)
                if providers.chat_incompatibility_reason(m):
                    continue
                if (m.get("test_status") and not m.get("tested")
                        and m.get("test_status") not in ("ok", "sem_token")):
                    continue
                caps = db.json_load(m.get("capabilities"), [])
                ext = m["external_model_id"]
                ext_param = (m.get("cfg_model_parameter") or "").strip()
                external_model_name = ext_param or ext
                name = "models/%s-%s" % (_slug(prov["id"]), _slug(ext))
                suffix = 1
                while name in used_names:
                    suffix += 1
                    name = "models/%s-%s-%d" % (_slug(prov["id"]), _slug(ext), suffix)
                used_names.add(name)
                invoke_url = (m.get("cfg_invoke_url") or "").strip()
                api_url = base_url
                model_uses_relay = use_relay
                if invoke_url:
                    u = invoke_url.rstrip("/")
                    for suf in ("/chat/completions", "/completions", "/responses", "/messages"):
                        if u.endswith(suf):
                            u = u[: -len(suf)]
                    if u:
                        api_url = u
                        model_uses_relay = False
                if model_uses_relay:
                    api_url = relay_url
                ctx = m.get("context_window") or 1048576
                try:
                    ctx = int(ctx)
                except (TypeError, ValueError):
                    ctx = 1048576
                out_lim = m.get("output_limit") or 32768
                try:
                    out_lim = int(out_lim)
                except (TypeError, ValueError):
                    out_lim = 32768
                if out_lim >= ctx:
                    out_lim = max(1, ctx - 1)
                entry = {
                    "name": name,
                    "displayName": m.get("display_name") or ext,
                    "description": (m.get("description") or "")[:240],
                    "provider": "nvidia" if prov["id"] == "nvidia" else "custom",
                    "apiFormat": prov.get("api_format") or "openai",
                    "apiUrl": api_url,
                    "apiKey": "none" if (model_uses_relay or auth_none) else "",
                    "externalModelName": external_model_name,
                    "enabled": True,
                    "timeout": int(m.get("cfg_timeout") or 1800000),
                    "idleTimeout": 600000,
                    "contextWindow": ctx,
                    "maxOutputTokens": out_lim,
                    "supportsVision": bool("vision" in [c.lower() for c in caps] or "image" in [c.lower() for c in caps]),
                    "supportsThinking": bool("reasoning" in [c.lower() for c in caps] or "thinking" in [c.lower() for c in caps]),
                    "encrypted": False,
                }
                if model_uses_relay or auth_none:
                    entry["allowUnauthorized"] = True
                if model_uses_relay:
                    # Identifica a variante exata (ex.: thinking enabled/disabled) no relay sem alterar o model upstream.
                    entry["customHeaders"] = {"X-CQb-Model-Id": m["id"]}
                entries.append(entry)
                plaintext_keys.append("" if (model_uses_relay or auth_none) else secret)
        return entries, plaintext_keys, skipped
    finally:
        conn.close()


def write_addon_models() -> dict:
    """Escreve custom_models.json (chaves cifradas em local-gcm) para o complemento.

    Deduplica as chaves unicas antes de acionar o helper Node para manter baixa latencia e memoria.
    """
    entries, keys, skipped = _build_addon_model_list()
    if not addon_ready():
        return {"ok": False, "message": "complemento antigravity-add-model nao encontrado", "count": 0,
                "skipped_no_token": len(skipped)}
    unique_keys: list[str] = []
    key_index: dict[str, int] = {}
    for k in keys:
        if k and k not in key_index:
            key_index[k] = len(unique_keys)
            unique_keys.append(k)
    enc_unique = _addon_crypto("encrypt", unique_keys) if unique_keys else []
    enc_map = {k: enc_unique[i] for k, i in key_index.items()}
    for entry, raw_key in zip(entries, keys):
        enc = enc_map.get(raw_key, "") if raw_key else ""
        if entry.get("apiKey") == "none" and not enc:
            entry["encrypted"] = False
            continue
        is_enc = bool(enc and (enc.startswith("local-gcm:") or enc.startswith("enc:")))
        if enc and not is_enc:
            # nunca grava chave em texto puro se o complemento nao conseguiu cifrar
            entry["enabled"] = False
            entry["apiKey"] = ""
            entry["encrypted"] = False
        else:
            entry["apiKey"] = enc
            entry["encrypted"] = is_enc
    dest = _addon_data_dir() / "custom_models.json"
    try:
        if dest.exists():
            shutil.copyfile(dest, str(dest) + ".bak-plugin")
        tmp = dest.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"models": entries}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, dest)
        return {"ok": True, "count": len(entries), "path": str(dest), "skipped_no_token": len(skipped)}
    except OSError as exc:
        return {"ok": False, "message": str(exc), "count": 0, "skipped_no_token": len(skipped)}


# ---------------------------------------------------------------------------
# Porta de acesso
# ---------------------------------------------------------------------------
def validate_port(port: Any, allow_same: bool = False) -> tuple[bool, str]:
    try:
        p = int(port)
    except (TypeError, ValueError):
        return False, "Porta deve ser um numero inteiro"
    if not isinstance(port, (int, str)) or (isinstance(port, str) and not re.match(r"^\d+$", port.strip())):
        return False, "Porta deve ser um numero inteiro"
    if p < 1024 or p > 65535:
        return False, "Porta deve estar entre 1024 e 65535"
    current = get_port()
    if p == current and not allow_same:
        return False, "Essa ja e a porta atual (%d)" % current
    if p in RESERVED_PORTS:
        return False, "Porta %d e reservada pelo Ollama local; escolha outra" % p
    if p == get_web_port():
        return False, "Porta %d e usada pela interface do plugin; escolha outra" % p
    return True, ""


def set_port(new_port: int, origin: str = "tray") -> dict:
    ok, msg = validate_port(new_port)
    if not ok:
        return {"ok": False, "message": msg}
    new_port = int(new_port)
    old_port = get_port()
    if not port_is_free(new_port):
        return {"ok": False, "message": "Porta %d ocupada por outro processo; escolha outra" % new_port}
    was_running = _status_running()
    if was_running:
        stop_service()
    # atualiza a configuracao e o ajuste do IDE
    db.set_setting("access_port", str(new_port), origin)
    ide_res = apply_ide_port(new_port)
    start_res = start_service(new_port)
    if not start_res.get("ok"):
        # reverte
        db.set_setting("access_port", str(old_port), origin)
        apply_ide_port(old_port)
        if was_running:
            start_service(old_port)
        notifications.notify(
            title="Porta %d em conflito" % new_port,
            message_safe="Nao foi possivel abrir a porta %d; o plugin voltou para a porta %d." % (new_port, old_port),
            severity="error", action_required=True,
        )
        return {"ok": False, "message": "Falha ao abrir a porta %d; revertido para %d. %s" % (
            new_port, old_port, start_res.get("message", ""))}
    notifications.notify(
        title="Porta de acesso alterada",
        message_safe="Porta alterada de %d para %d." % (old_port, new_port),
        severity="info",
    )
    return {"ok": True, "port": new_port, "old_port": old_port,
            "ide": ide_res.get("ok", False), "service": start_res.get("service")}


# ---------------------------------------------------------------------------
# Migracao do custom_models.json existente (complemento) para o banco
# ---------------------------------------------------------------------------
def _provider_for_url(api_url: str, entry: dict | None = None, known_providers: list[dict] | None = None) -> str:
    u = (api_url or "").strip().lower()
    # 1) Fornecedor explicito da entrada (quando e um id conhecido e nao "custom"/generico).
    if isinstance(entry, dict):
        ep = (entry.get("provider") or "").strip().lower()
        if ep and ep != "custom" and known_providers and any(p.get("id") == ep for p in known_providers):
            return ep
    m_relay = re.search(r"/relay/([a-z0-9_-]+)", u)
    if m_relay:
        return m_relay.group(1)
    if "integrate.api.nvidia.com" in u:
        return "nvidia"
    if "api.tokenrouter.com" in u:
        return "tokenrouter"
    if "openrouter.ai" in u:
        return "openrouter"
    if "huggingface.co" in u:
        return "huggingface"
    if "11434" in u or ("localhost" in u and "/relay/" not in u) or ("127.0.0.1" in u and "/relay/" not in u):
        return "ollama"
    if known_providers and u:
        u_clean = u.rstrip("/")
        for p in known_providers:
            bu = (p.get("base_url") or "").strip().lower().rstrip("/")
            if bu and (u_clean == bu or u_clean.startswith(bu + "/")):
                return str(p["id"])
    if isinstance(entry, dict):
        ep = (entry.get("provider") or "").strip().lower()
        if ep and ep != "custom":
            if known_providers is None or any(p.get("id") == ep for p in known_providers):
                return ep
        name = str(entry.get("name") or "")
        if name.startswith("models/") and known_providers:
            rest = name[len("models/"):]
            for p in sorted(known_providers, key=lambda x: -len(str(x.get("id") or ""))):
                pid = str(p.get("id") or "")
                if pid and rest.startswith(_slug(pid) + "-"):
                    return pid
    return ""


def read_addon_models() -> tuple[list[dict], Path]:
    """Le os modelos atualmente presentes em custom_models.json (sem expor apiKey)."""
    src = _addon_data_dir() / "custom_models.json"
    if not src.exists():
        return [], src
    try:
        raw = src.read_text(encoding="utf-8-sig", errors="replace")
        data = json.loads(raw)
    except Exception:
        return [], src
    items = data.get("models") if isinstance(data, dict) else (data if isinstance(data, list) else [])
    if not isinstance(items, list):
        return [], src
    out: list[dict] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        clean = dict(it)
        clean.pop("apiKey", None)
        out.append(clean)
    return out, src


def sync_antigravity_models_from_file() -> dict:
    """Sincroniza o custom_models.json do Antigravity IDE para o banco do plugin.

    - Todo modelo ativo em custom_models.json e importado (se ausente no banco) e marcado com
      show_in_antigravity=1 para aparecer fielmente na aba 'Modelos no Antigravity'.
    - Devolve o conjunto de model_ids presentes no arquivo e metadados por modelo.
    """
    entries, src = read_addon_models()
    if not entries:
        return {"path": str(src), "file_count": 0, "matched_ids": set(), "file_ids": set(),
                "display_by_id": {}, "imported": 0, "tokenless_skipped": 0}
    conn = db.connect()
    matched_ids: set[str] = set()
    file_ids: set[str] = set()
    display_by_id: dict[str, str] = {}
    imported = 0
    tokenless_skipped = 0
    try:
        prov_rows = [db.row_to_dict(r) for r in conn.execute("SELECT id, name, base_url, auth_type FROM providers").fetchall()]
        known_pids = {p["id"] for p in prov_rows}
        token_by_prov: dict[str, bool] = {}
        ts = db.now_iso()
        for entry in entries:
            if entry.get("enabled") is False:
                continue
            api_url = str(entry.get("apiUrl") or "")
            pid = _provider_for_url(api_url, entry=entry, known_providers=prov_rows)
            if not pid or pid not in known_pids:
                base = _slug(api_url.replace("https://", "").replace("http://", "").split("/")[0] or "custom")
                cid = "custom-" + base
                if cid not in known_pids:
                    nm = str(entry.get("provider") or ("Custom %s" % base))
                    conn.execute(
                        """INSERT OR IGNORE INTO providers (id, name, provider_type, base_url, models_url, auth_type,
                           auth_header, auth_prefix, api_format, enabled, sync_enabled, builtin, notes, created_at, updated_at)
                           VALUES (?,?,?,?,?,?,?,?,?,1,0,0,?,?,?)""",
                        (cid, nm, "custom", api_url.rstrip("/"),
                         (api_url.rstrip("/") + "/models") if api_url.strip() else "",
                         "none" if entry.get("allowUnauthorized") else "bearer",
                         "Authorization", "Bearer ", str(entry.get("apiFormat") or "openai"),
                         "Sincronizado do custom_models.json do Antigravity", ts, ts),
                    )
                    known_pids.add(cid)
                    prov_rows.append({"id": cid, "name": nm, "base_url": api_url.rstrip("/"),
                                      "auth_type": "none" if entry.get("allowUnauthorized") else "bearer"})
                pid = cid

            if pid not in token_by_prov:
                auth_row = conn.execute("SELECT auth_type FROM providers WHERE id=?", (pid,)).fetchone()
                token_by_prov[pid] = providers._conn_has_access_token(
                    conn, pid, auth_row["auth_type"] if auth_row else "bearer")
            provider_has_token = bool(token_by_prov.get(pid))

            ext = str(entry.get("externalModelName") or "").strip()
            if not ext:
                nm = str(entry.get("name") or "")
                ext = nm.replace("models/", "", 1).strip()
            if not ext:
                continue

            row = conn.execute(
                "SELECT id, show_in_antigravity FROM models WHERE provider_id=? AND external_model_id=?",
                (pid, ext),
            ).fetchone()
            if not row:
                # Tenta casar por model_parameter em model_configurations dentro do mesmo fornecedor
                row = conn.execute(
                    """SELECT m.id, m.show_in_antigravity FROM models m
                       JOIN model_configurations c ON c.model_id = m.id
                       WHERE m.provider_id=? AND c.model_parameter=?""",
                    (pid, ext),
                ).fetchone()
            if not provider_has_token:
                # Entrada de fornecedor sem token ativo: nao importa nem altera selecao; apenas
                # registra que existe no arquivo para a UI mostrar "sem token — fora da lista".
                tokenless_skipped += 1
                if row:
                    file_ids.add(row["id"])
                    if entry.get("displayName"):
                        display_by_id[row["id"]] = str(entry["displayName"])
                continue
            if not row:
                # Importa modelo presente no Antigravity que ainda nao estava no banco do plugin
                mid = db.new_id("mdl")
                caps = ["text"]
                if entry.get("supportsVision"):
                    caps.append("vision")
                if entry.get("supportsThinking"):
                    caps.append("reasoning")
                conn.execute(
                    """INSERT INTO models (id, provider_id, external_model_id, display_name, description, capabilities,
                       context_window, output_limit, availability_status, source_metadata, first_seen_at, last_seen_at,
                       enabled, show_in_antigravity, created_at, updated_at)
                       VALUES (?,?,?,?,?,?,?,?,'available',?,?,?,1,1,?,?)""",
                    (mid, pid, ext, str(entry.get("displayName") or ext), str(entry.get("description") or ""),
                     json.dumps(sorted(set(caps))), entry.get("contextWindow"), entry.get("maxOutputTokens"),
                     json.dumps({"manual": True, "synced_from": "antigravity"}), ts, ts, ts, ts),
                )
                conn.execute(
                    """INSERT OR IGNORE INTO model_configurations (id, model_id, invoke_url, model_parameter, timeout, updated_at)
                       VALUES (?,?,?,?,?,?)""",
                    (db.new_id("cfg"), mid, "", ext, int(entry.get("timeout") or 1800000), ts),
                )
                imported += 1
            else:
                mid = row["id"]
                if not int(row["show_in_antigravity"] or 0):
                    conn.execute("UPDATE models SET show_in_antigravity=1, enabled=1 WHERE id=?", (mid,))
            file_ids.add(mid)
            matched_ids.add(mid)
            if entry.get("displayName"):
                display_by_id[mid] = str(entry["displayName"])

        # Se o usuario ainda nao tinha ativado o modo curado mas ja existe custom_models.json,
        # alinha automaticamente com o que ja esta no Antigravity.
        if file_ids and db.get_setting_conn(conn, "antigravity_models_curated", "0") != "1":
            db.set_setting_conn(conn, "antigravity_models_curated", "1", "sync_antigravity")
        conn.commit()
        return {
            "path": str(src),
            "file_count": len(file_ids),
            "matched_ids": matched_ids,
            "file_ids": file_ids,
            "display_by_id": display_by_id,
            "imported": imported,
            "tokenless_skipped": tokenless_skipped,
        }
    finally:
        conn.close()


def import_existing_addon() -> dict:
    """Migra modelos/chaves do custom_models.json existente para o banco do plugin."""
    src = _addon_data_dir() / "custom_models.json"
    if not src.exists():
        return {"ok": True, "imported": 0, "message": "custom_models.json inexistente"}
    try:
        raw = src.read_text(encoding="utf-8-sig", errors="replace")
        data = json.loads(raw)
    except Exception as exc:
        return {"ok": False, "imported": 0, "message": "JSON invalido: %s" % type(exc).__name__}
    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, list):
        return {"ok": True, "imported": 0, "message": "sem lista de modelos"}
    keys = [str(m.get("apiKey") or "") for m in models if isinstance(m, dict)]
    decrypted = _addon_crypto("decrypt", keys)
    imported = 0
    creds_added = 0
    seen_keys: dict[str, set[str]] = {}
    conn = db.connect()
    try:
        for m, key_plain in zip(models, decrypted):
            if not isinstance(m, dict):
                continue
            api_url = str(m.get("apiUrl") or "")
            pid = _provider_for_url(api_url)
            ts = db.now_iso()
            if not pid:
                base = _slug(api_url.replace("https://", "").replace("http://", "").split("/")[0] or "custom")
                cid = "custom-" + base
                if not conn.execute("SELECT 1 FROM providers WHERE id=?", (cid,)).fetchone():
                    nm = str(m.get("displayName") or "Custom %s" % base)
                    conn.execute(
                        """INSERT INTO providers (id, name, provider_type, base_url, models_url, auth_type,
                           auth_header, auth_prefix, api_format, enabled, sync_enabled, builtin, notes, created_at, updated_at)
                           VALUES (?,?,?,?,?,?,?,?,?,1,0,0,?,?,?)""",
                        (cid, nm, "custom", api_url.rstrip("/"), api_url.rstrip("/").rstrip("/") + "/models"
                         if api_url.rstrip("/").endswith("/v1") else api_url.rstrip("/") + "/models",
                         "bearer", "Authorization", "Bearer ", "openai", "Importado do complemento", ts, ts),
                    )
                pid = cid
            ext = str(m.get("externalModelName") or str(m.get("name") or "").replace("models/", "", 1))
            if not ext:
                continue
            found = conn.execute("SELECT id FROM models WHERE provider_id=? AND external_model_id=?", (pid, ext)).fetchone()
            caps = ["text"]
            if m.get("supportsVision"):
                caps.append("vision")
            if m.get("supportsThinking"):
                caps.append("reasoning")
            if found:
                mid = found["id"]
            else:
                mid = db.new_id("mdl")
                conn.execute(
                    """INSERT INTO models (id, provider_id, external_model_id, display_name, description, capabilities,
                       context_window, output_limit, availability_status, source_metadata, first_seen_at, last_seen_at,
                       enabled, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,'available',?,?,?,?,?,?)""",
                    (mid, pid, ext, str(m.get("displayName") or ext), str(m.get("description") or ""),
                     json.dumps(sorted(set(caps))), m.get("contextWindow"), m.get("maxOutputTokens"),
                     json.dumps({"manual": True, "imported_from": "addon"}), ts, ts,
                     1 if m.get("enabled", True) else 0, ts, ts),
                )
                imported += 1
            if not conn.execute("SELECT 1 FROM model_configurations WHERE model_id=?", (mid,)).fetchone():
                conn.execute(
                    """INSERT INTO model_configurations (id, model_id, invoke_url, model_parameter, timeout,
                       updated_at) VALUES (?,?,?,?,?,?)""",
                    (db.new_id("cfg"), mid, "", ext, int(m.get("timeout") or 1800000), ts),
                )
            if key_plain and key_plain not in ("DECRYPTION_FAILED", "none"):
                seen_keys.setdefault(pid, set())
                if key_plain not in seen_keys[pid]:
                    seen_keys[pid].add(key_plain)
                    mask = security.mask_secret(key_plain)
                    dup = conn.execute(
                        "SELECT 1 FROM credentials WHERE provider_id=? AND secret_mask=?", (pid, mask)
                    ).fetchone()
                    if not dup:
                        conn.execute(
                            """INSERT INTO credentials (id, provider_id, label, secret, secret_mask, priority, status,
                               enabled, created_at, updated_at) VALUES (?,?,?,?,?,?,?,1,?,?)""",
                            (db.new_id("cred"), pid, "Migrado do complemento", security.protect(key_plain),
                             mask, 10 + creds_added, providers.STATE_UNTESTED, ts, ts),
                        )
                        creds_added += 1
        conn.commit()
    finally:
        conn.close()
    db.set_setting("addon_conversion_done", "1", "migration")
    return {"ok": True, "imported": imported, "credentials_added": creds_added}


def import_env_tokens() -> dict:
    """Importa tokens das variaveis de ambiente conhecidas para o banco (DPAPI)."""
    mapping = {
        "nvidia": ["NVIDIA_API_KEY"] + ["NVIDIA_API_KEY_%d" % i for i in range(2, 10)],
        "tokenrouter": ["TOKENROUTER_API_KEY"],
        "openrouter": ["OPENROUTER_API_KEY"],
        "huggingface": ["HF_TOKEN", "HUGGINGFACE_API_KEY"],
    }
    added = 0
    conn = db.connect()
    try:
        ts = db.now_iso()
        for pid, names in mapping.items():
            seen_masks = {r["secret_mask"] for r in conn.execute("SELECT secret_mask FROM credentials WHERE provider_id=?", (pid,))}
            for name in names:
                val = (os.environ.get(name) or "").strip()
                if not val:
                    continue
                mask = security.mask_secret(val)
                if mask in seen_masks:
                    continue
                seen_masks.add(mask)
                conn.execute(
                    """INSERT INTO credentials (id, provider_id, label, secret, secret_mask, priority, status,
                       enabled, created_at, updated_at) VALUES (?,?,?,?,?,?,?,1,?,?)""",
                    (db.new_id("cred"), pid, "Ambiente %s" % name, security.protect(val), mask, 20 + added,
                     providers.STATE_UNTESTED, ts, ts),
                )
                added += 1
        conn.commit()
    finally:
        conn.close()
    return {"added": added}


def initialize(origin: str = "init") -> dict:
    """Inicializa o banco: migra configuracao existente, tokens de ambiente e remove duplicidades."""
    db.init_db()
    out: dict[str, Any] = {}
    if db.get_setting("addon_conversion_done", "0") != "1":
        try:
            out["addon_migration"] = import_existing_addon()
        except Exception as exc:
            out["addon_migration"] = {"ok": False, "message": "falha na migracao (%s)" % type(exc).__name__}
        try:
            out["env_tokens"] = import_env_tokens()
        except Exception as exc:
            out["env_tokens"] = {"added": 0, "message": type(exc).__name__}
        try:
            out["addon_write"] = write_addon_models()
        except Exception as exc:
            out["addon_write"] = {"ok": False, "message": type(exc).__name__}
    try:
        removed = providers.deduplicate_credentials()
        out["duplicates_removed"] = removed
        if removed > 0:
            out["addon_write"] = write_addon_models()
    except Exception:
        pass
    return out


def tray_running() -> bool:
    """True se o mutex da systray (antigravity-plugin-canalqb) existir na sessao atual."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        HANDLE = ctypes.c_void_p
        k32 = ctypes.windll.kernel32
        k32.OpenMutexW.restype = HANDLE
        k32.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
        h = k32.OpenMutexW(0x00100000, 0, "antigravity-plugin-canalqb")  # SYNCHRONIZE
        if h:
            k32.CloseHandle(h)
            return True
    except Exception:
        pass
    return False


def start_tray() -> dict:
    """Inicia o icone da systray (se ainda nao estiver carregado)."""
    if os.name != "nt":
        return {"ok": False, "running": False, "message": "Systray suportado apenas no Windows"}
    if tray_running():
        return {"ok": True, "running": True, "message": "Systray ja esta em execucao"}
    wscript = shutil.which("wscript.exe") or shutil.which("wscript") or "wscript.exe"
    candidatos = [
        db.paths.default_install_dir() / "tray" / "launch_tray.vbs",
        db.paths.app_root() / "tray" / "launch_tray.vbs",
    ]
    vbs = next((p for p in candidatos if p.exists()), None)
    if vbs is None:
        return {"ok": False, "running": False, "message": "launch_tray.vbs nao encontrado"}
    try:
        subprocess.Popen([wscript, str(vbs)], cwd=str(vbs.parent),
                         creationflags=CREATE_NO_WINDOW, close_fds=True)
    except Exception as exc:
        return {"ok": False, "running": False, "message": "Falha ao iniciar systray (%s)" % type(exc).__name__}
    for _ in range(24):
        time.sleep(0.25)
        if tray_running():
            return {"ok": True, "running": True, "message": "Systray iniciado"}
    return {"ok": True, "running": tray_running(), "message": "Systray solicitado; aguarde o icone aparecer"}


def status_snapshot() -> dict:
    """Resumo completo para CLI/systray/UI."""
    conn = db.connect()
    try:
        counts = {
            "providers": conn.execute("SELECT COUNT(*) n FROM providers").fetchone()["n"],
            "credentials": conn.execute("SELECT COUNT(*) n FROM credentials").fetchone()["n"],
            "models": conn.execute("SELECT COUNT(*) n FROM models").fetchone()["n"],
            "models_active": conn.execute("SELECT COUNT(*) n FROM models WHERE enabled=1").fetchone()["n"],
            "models_available": conn.execute(
                "SELECT COUNT(*) n FROM models WHERE availability_status='available' AND enabled=1"
            ).fetchone()["n"],
            "models_local": conn.execute(
                "SELECT COUNT(*) n FROM models m JOIN providers p ON p.id=m.provider_id WHERE p.provider_type='local'"
            ).fetchone()["n"],
            "models_preferred": conn.execute(
                "SELECT COUNT(*) n FROM model_preferences WHERE primary_model_id IS NOT NULL"
            ).fetchone()["n"],
            "notifications_unread": conn.execute("SELECT COUNT(*) n FROM notifications WHERE read=0").fetchone()["n"],
        }
        last_sync = conn.execute("SELECT finished_at FROM sync_history ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    svc = service_status_fast()
    from . import routing
    prefs = routing.list_preferences()
    pref_general = next((p for p in prefs if p.get("task_type") == "general"), None)
    preferred_model = None
    if pref_general and pref_general.get("primary_model_id"):
        m = providers.get_model(pref_general["primary_model_id"])
        if m:
            preferred_model = m.get("display_name") or m.get("external_model_id")
    return {
        "product": db.paths.PRODUCT_NAME,
        "version": db.paths.version(),
        "port": get_port(),
        "web_port": get_web_port(),
        "bind_address": db.get_setting("bind_address", "127.0.0.1"),
        "service": svc,
        "service_running": (svc.get("status") or "").lower() == "running",
        "counts": counts,
        "preferred_model": preferred_model,
        "last_sync": last_sync["finished_at"] if last_sync else None,
        "start_with_windows": db.get_setting("start_with_windows", "1") == "1",
        "addon_path": str(_addon_path()),
        "addon_ready": addon_ready(),
        "data_dir": str(db.paths.data_dir()),
        "site_url": db.get_setting("site_url", "https://antigravity.canalqb.com.br/"),
        "tray_running": tray_running(),
    }
