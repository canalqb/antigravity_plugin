"""GOOGLE INTEGRATION MANAGER — painel central de integracoes Google.

Camada central: carrega configuracoes, identifica servicos ativos, valida formatos de
identificadores, evita scripts duplicados, controla consentimento, monitora erros,
registra alteracoes e expoe status para o painel administrativo (aba Google).

Seguranca: credenciais privadas (secret/private key) sao protegidas com DPAPI
(security.protect) em private_credential_reference; nunca sao devolvidas completas
pela API nem incluidas na configuracao publica do site.
"""
from __future__ import annotations

import json
import re
from typing import Any

from . import db, notifications, security

STATUS_PENDENTE = "PENDENTE"
STATUS_CONFIGURADO = "CONFIGURADO"
STATUS_ATIVO = "ATIVO"
STATUS_ERRO = "ERRO"
STATUS_NAO_VALIDADO = "NAO_VALIDADO"
STATUS_CREDENCIAL_EXPIRADA = "CREDENCIAL_EXPIRADA"
VALID_STATUSES = [STATUS_PENDENTE, STATUS_CONFIGURADO, STATUS_ATIVO, STATUS_ERRO, STATUS_NAO_VALIDADO, STATUS_CREDENCIAL_EXPIRADA]


def _f(key, label, kind="public", required=False, pattern="", example="", default="", help_text="", options=None):
    return {"key": key, "label": label, "kind": kind, "required": required, "pattern": pattern,
            "example": example, "default": default, "help": help_text, "options": options or []}


# Definicao dos servicos Google (campos, descricao, formato esperado e exemplo).
SERVICES: list[dict] = [
    {
        "service_name": "adsense", "integration_name": "Google AdSense",
        "description": "Publisher ID, carregamento do script, blocos de anuncios, anuncios automaticos, verificacao e ads.txt.",
        "docs_url": "https://adsense.google.com/",
        "fields": [
            _f("ADSENSE_PUBLISHER_ID", "Publisher ID (ca-pub)", "public", True, r"^ca-pub-\d{16}$", "ca-pub-0000000000000000", help_text="Formato: ca-pub- seguido de 16 digitos. Aparece em AdSense > Conta > Informacoes da conta."),
            _f("ADSENSE_SCRIPT_ENABLED", "Carregar script do AdSense", "bool", default="1", help_text="Insere o script do AdSense uma unica vez na pagina."),
            _f("ADSENSE_AUTO_ADS", "Anuncios automaticos", "bool", default="0", help_text="Ativa os anuncios automaticos do AdSense (quando habilitados na conta)."),
            _f("ADSENSE_AD_BLOCKS", "Blocos de anuncios (JSON)", "json", default="[]", help_text='Lista JSON: [{"slot":"1234567890","format":"auto","layout":"in-article"}].'),
            _f("ADSENSE_ADS_TXT", "Linha do ads.txt", "text", help_text="Ex.: google.com, pub-0000000000000000, DIRECT, f08c47fec0942fa0 (gerada para site/ads.txt quando configurada)."),
        ],
    },
    {
        "service_name": "ga4", "integration_name": "Google Analytics 4 (GA4)",
        "description": "Measurement ID, Google Tag, eventos personalizados, paginas, cliques, formularios e conversoes.",
        "docs_url": "https://developers.google.com/analytics/devguides/collection/ga4",
        "fields": [
            _f("GA4_MEASUREMENT_ID", "Measurement ID", "public", True, r"^G-[A-Z0-9]{6,}$", "G-XXXXXXXXXX", help_text="Formato: G- seguido de letras maiusculas/numeros. Admin > Fluxos de dados > ID da medicao."),
            _f("GA4_PROPERTY_ID", "Property ID (API Data)", "public", False, r"^\d+$", "123456789", help_text="Somente numeros; usado pela Analytics Data API."),
            _f("GA4_TRACK_PAGES", "Rastrear paginas", "bool", default="1"),
            _f("GA4_TRACK_CLICKS", "Rastrear cliques", "bool", default="1"),
            _f("GA4_TRACK_FORMS", "Rastrear formularios", "bool", default="1"),
            _f("GA4_TRACK_CONVERSIONS", "Rastrear conversoes", "bool", default="1"),
            _f("GA4_ADS_INTEGRATION", "Integracao com Google Ads", "bool", default="0"),
        ],
    },
    {
        "service_name": "google_tag", "integration_name": "Google Tag",
        "description": "Google Tag ID (GT-...) com carregamento centralizado e sem duplicacao.",
        "docs_url": "https://tagmanager.google.com/",
        "fields": [
            _f("GOOGLE_TAG_ID", "Google Tag ID", "public", True, r"^GT-[A-Z0-9]{5,}$", "GT-XXXXXXXX", help_text="Formato: GT- seguido de letras maiusculas/numeros."),
        ],
    },
    {
        "service_name": "gtm", "integration_name": "Google Tag Manager",
        "description": "Container GTM, gerente central de tags, acionadores, variaveis, eventos e ambiente.",
        "docs_url": "https://tagmanager.google.com/",
        "fields": [
            _f("GTM_CONTAINER_ID", "Container ID", "public", True, r"^GTM-[A-Z0-9]{5,}$", "GTM-XXXXXXX", help_text="Formato: GTM- seguido de letras maiusculas/numeros."),
            _f("GTM_ENVIRONMENT", "Ambiente", "select", default="producao", options=["producao", "teste"], help_text="Ambiente de testes ou producao."),
        ],
    },
    {
        "service_name": "search_console", "integration_name": "Google Search Console",
        "description": "Codigo de verificacao HTML/meta, propriedade, sitemap XML, robots.txt, URLs canonicas e dados estruturados.",
        "docs_url": "https://search.google.com/search-console",
        "fields": [
            _f("GOOGLE_SEARCH_CONSOLE_VERIFICATION", "Codigo de verificacao HTML", "public", True, r"^[A-Za-z0-9_-]{10,}$", "abcDEF123...", help_text="Somente o valor do content da meta tag google-site-verification (ou codigo fornecido pelo Search Console)."),
            _f("SEARCH_CONSOLE_PROPERTY_URL", "URL da propriedade", "public", False, pattern=r"^https?://", example="https://antigravity.canalqb.com.br/"),
            _f("SEARCH_CONSOLE_SITEMAP_URL", "URL do sitemap", "public", False, pattern=r"^https?://", example="https://antigravity.canalqb.com.br/sitemap.xml"),
            _f("SEARCH_CONSOLE_VERIFICATION_FILE", "Arquivo HTML de verificacao", "text", help_text="Opcional: nome do arquivo HTML fornecido pelo Google para hospedar no site."),
        ],
    },
    {
        "service_name": "google_ads", "integration_name": "Google Ads",
        "description": "Customer ID, Conversion ID/Label, conversoes, remarketing, Enhanced Conversions e consentimento.",
        "docs_url": "https://ads.google.com/",
        "fields": [
            _f("GOOGLE_ADS_CUSTOMER_ID", "Customer ID", "public", True, r"^\d{3}-?\d{3}-?\d{4}$", "123-456-7890", help_text="Formato: 123-456-7890 (ou 10 digitos)."),
            _f("GOOGLE_ADS_CONVERSION_ID", "Conversion ID", "public", True, r"^AW-\d+$", "AW-123456789", help_text="Formato: AW- seguido de numeros."),
            _f("GOOGLE_ADS_CONVERSION_LABEL", "Conversion Label", "public", False, r"^[A-Za-z0-9_-]{4,}$", "AbCdEfGhIj", help_text="Rotulo de conversao (opcional)."),
            _f("GOOGLE_ADS_ENHANCED_CONVERSIONS", "Enhanced Conversions", "bool", default="0"),
            _f("GOOGLE_ADS_REMARKETING", "Remarketing", "bool", default="0"),
        ],
    },
    {
        "service_name": "consent_mode", "integration_name": "Google Consent Mode V2",
        "description": "Banner de cookies, Consent Mode V2 (ad_storage, analytics_storage, ad_user_data, ad_personalization), preferencias e atualizacao de estado.",
        "docs_url": "https://developers.google.com/tag-platform/security/guides/consent",
        "fields": [
            _f("CONSENT_DEFAULT_AD_STORAGE", "ad_storage padrao", "select", default="denied", options=["denied", "granted"]),
            _f("CONSENT_DEFAULT_ANALYTICS_STORAGE", "analytics_storage padrao", "select", default="denied", options=["denied", "granted"]),
            _f("CONSENT_DEFAULT_AD_USER_DATA", "ad_user_data padrao", "select", default="denied", options=["denied", "granted"]),
            _f("CONSENT_DEFAULT_AD_PERSONALIZATION", "ad_personalization padrao", "select", default="denied", options=["denied", "granted"]),
            _f("CONSENT_BANNER_TITLE", "Titulo do banner", "public", default="Preferencias de cookies"),
            _f("CONSENT_BANNER_TEXT", "Texto do banner", "text", default="Usamos cookies para analytics e publicidade. Voce pode aceitar todos, recusar os opcionais ou personalizar suas preferencias."),
        ],
    },
    {
        "service_name": "merchant_center", "integration_name": "Google Merchant Center",
        "description": "Merchant ID, verificacao de dominio, feed de produtos, GTIN, disponibilidade, precos, imagens e dados estruturados.",
        "docs_url": "https://merchants.google.com/",
        "fields": [
            _f("GOOGLE_MERCHANT_ID", "Merchant ID", "public", True, r"^\d{5,}$", "123456789", help_text="Somente numeros (Merchant Center > Configuracoes)."),
            _f("MERCHANT_DOMAIN", "Dominio verificado", "public", False, pattern=r"^[A-Za-z0-9.-]+\.[A-Za-z]{2,}$", example="canalqb.com.br"),
            _f("MERCHANT_FEED_URL", "URL do feed de produtos", "public", False, pattern=r"^https?://", example="https://canalqb.com.br/feed.xml"),
        ],
    },
    {
        "service_name": "business_profile", "integration_name": "Google Business Profile",
        "description": "Identificacao da empresa, dados comerciais, localizacao, contato, horarios e sincronizacao via APIs autorizadas.",
        "docs_url": "https://business.google.com/",
        "fields": [
            _f("BUSINESS_PROFILE_ACCOUNT", "Nome da conta/empresa", "public", False, example="CanalQb"),
            _f("BUSINESS_PROFILE_LOCATION", "Localizacao", "public", False, example="Sao Paulo, SP"),
            _f("BUSINESS_PROFILE_PHONE", "Telefone", "public", False, pattern=r"^[0-9+()\-\s]{8,}$", example="+55 11 99999-0000"),
            _f("BUSINESS_PROFILE_HOURS", "Horarios de funcionamento", "text", help_text="Ex.: Seg-Sex 09:00-18:00; Sab 09:00-13:00."),
            _f("BUSINESS_PROFILE_WEBSITE", "Site", "public", False, pattern=r"^https?://", example="https://canalqb.com.br"),
        ],
    },
    {
        "service_name": "maps", "integration_name": "Google Maps Platform",
        "description": "Maps JavaScript API, Places API, Geocoding API, controle de utilizacao e restricao de chaves.",
        "docs_url": "https://developers.google.com/maps",
        "fields": [
            _f("GOOGLE_MAPS_API_KEY", "Maps API Key", "public", True, r"^AIza[0-9A-Za-z_-]{35}$", "AIzaSy...", help_text="Restrinja a chave por dominio/referrer e APIs no Google Cloud Console."),
            _f("MAPS_ENABLE_JS", "Maps JavaScript API", "bool", default="1"),
            _f("MAPS_ENABLE_PLACES", "Places API", "bool", default="0"),
            _f("MAPS_ENABLE_GEOCODING", "Geocoding API", "bool", default="0"),
            _f("MAPS_ALLOWED_REFERRERS", "Dominios permitidos", "text", help_text="Lista separada por virgula (ex.: antigravity.canalqb.com.br, canalqb.com.br)."),
        ],
    },
    {
        "service_name": "recaptcha", "integration_name": "Google reCAPTCHA",
        "description": "reCAPTCHA v2/v3, Site Key, Secret Key (privada, validada no servidor) e protecao de formularios/login.",
        "docs_url": "https://developers.google.com/recaptcha",
        "fields": [
            _f("GOOGLE_RECAPTCHA_SITE_KEY", "Site Key", "public", True, r"^6L[0-9A-Za-z_-]{30,}$", "6Lxxxxxxxxxxxxxxxxxxxxxxxxxxxx", help_text="Chave publica do reCAPTCHA."),
            _f("GOOGLE_RECAPTCHA_SECRET_KEY", "Secret Key (privada)", "private", True, help_text="Nunca e exposta no navegador nem na configuracao publica; fica cifrada por DPAPI no computador."),
            _f("RECAPTCHA_VERSION", "Versao", "select", default="v3", options=["v2", "v3"]),
            _f("RECAPTCHA_SCORE_THRESHOLD", "Score minimo (v3)", "public", False, r"^0?\.\d+$|^1(\.0+)?$", "0.5"),
        ],
    },
    {
        "service_name": "google_oauth", "integration_name": "Google OAuth 2.0 / Identity Services",
        "description": "Client ID/Secret OAuth (web e desktop), redirect URIs e Google Identity Services.",
        "docs_url": "https://developers.google.com/identity/protocols/oauth2",
        "fields": [
            _f("GOOGLE_OAUTH_CLIENT_ID", "Client ID (Web)", "public", True, r"^[0-9A-Za-z_-]+\.apps\.googleusercontent\.com$", "000000000000-xxxx.apps.googleusercontent.com"),
            _f("GOOGLE_OAUTH_CLIENT_SECRET", "Client Secret Web (privado)", "private", True, help_text="Cifrado por DPAPI; nunca vai para o site publico."),
            _f("GOOGLE_OAUTH_REDIRECT_URI", "Redirect URI (Web)", "public", False, pattern=r"^https?://", example="https://www.canalqb.com.br/p/google-callback.html"),
            _f("GOOGLE_OAUTH_DESKTOP_CLIENT_ID", "Client ID (Desktop)", "public", False, r"^[0-9A-Za-z_-]+\.apps\.googleusercontent\.com$", "000000000000-xxxx.apps.googleusercontent.com"),
            _f("GOOGLE_OAUTH_DESKTOP_CLIENT_SECRET", "Client Secret Desktop (privado)", "private", False, help_text="Cifrado por DPAPI; nunca vai para o site publico."),
            _f("GOOGLE_OAUTH_DESKTOP_REDIRECT_URI", "Redirect URI (Desktop)", "public", False, pattern=r"^https?://", example="http://localhost"),
        ],
    },
    {
        "service_name": "service_account", "integration_name": "Conta de servico Google Cloud",
        "description": "Credencial JSON da conta de servico para APIs Google autorizadas (Drive, Sheets, Calendar, Gmail, YouTube Data, Blogger etc.).",
        "docs_url": "https://cloud.google.com/iam/docs/service-accounts",
        "fields": [
            _f("GOOGLE_SERVICE_ACCOUNT_EMAIL", "E-mail da conta de servico", "public", False, pattern=r"^[^@\s]+@[^@\s]+\.iam\.gserviceaccount\.com$", example="conta@projeto.iam.gserviceaccount.com"),
            _f("GOOGLE_SERVICE_ACCOUNT_PROJECT", "Projeto", "public", False, example="meu-projeto"),
            _f("GOOGLE_SERVICE_ACCOUNT_JSON", "JSON da chave privada (privado)", "private", True, help_text="Cole o JSON completo; fica cifrado por DPAPI e nunca e exibido depois de salvo."),
        ],
    },
    {
        "service_name": "google_apis", "integration_name": "Outras APIs Google",
        "description": "PageSpeed Insights, Lighthouse, Google Cloud APIs, Drive, Sheets, Calendar, Gmail, YouTube Data, Places, Search Console API e Analytics Data API.",
        "docs_url": "https://developers.google.com/",
        "fields": [
            _f("GOOGLE_API_KEY", "Chave de API (Google Cloud)", "public", False, r"^AIza[0-9A-Za-z_-]{35}$", "AIzaSy...", help_text="Restrinja a chave por API e origem no Google Cloud Console."),
            _f("GOOGLE_APIS_ENABLED_LIST", "APIs habilitadas", "text", help_text="Ex.: pagespeed,lighthouse,drive,sheets,calendar,gmail,youtube,places,searchconsole,analyticsdata"),
            _f("GOOGLE_OAUTH_REFRESH_TOKEN", "Refresh token OAuth (privado)", "private", False, help_text="Cifrado por DPAPI; usado para renovar o acesso as APIs autorizadas."),
        ],
    },
]

SERVICE_MAP = {s["service_name"]: s for s in SERVICES}


def _log(service_name: str, event_type: str, message: str, status: str = "info") -> None:
    conn = db.connect()
    try:
        row = conn.execute("SELECT id FROM google_integrations WHERE service_name=?", (service_name,)).fetchone()
        conn.execute(
            "INSERT INTO google_integration_logs(integration_id, service_name, event_type, message, status, created_at) VALUES (?,?,?,?,?,?)",
            (row["id"] if row else None, service_name, event_type, message[:1000], status, db.now_iso()),
        )
        conn.commit()
    finally:
        conn.close()


def _row_for(service_name: str) -> dict | None:
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM google_integrations WHERE service_name=?", (service_name,)).fetchone()
        return db.row_to_dict(row)
    finally:
        conn.close()


def _parse_private(row: dict | None) -> dict:
    if not row or not row.get("private_credential_reference"):
        return {}
    try:
        return json.loads(security.unprotect(row["private_credential_reference"]))
    except Exception:
        return {}


def _parsed_config(service: dict, row: dict | None) -> tuple[dict, dict, dict]:
    """Devolve (valores_publicos, booleanos_privados_presentes, has_private)."""
    public_vals: dict[str, Any] = {}
    private_present: dict[str, bool] = {}
    stored_cfg = db.json_load(row.get("configuration_json"), {}) if row else {}
    private_cfg = _parse_private(row)
    for f in service["fields"]:
        key = f["key"]
        if f["kind"] == "private":
            val = private_cfg.get(key, "")
            private_present[key] = bool(val)
            public_vals[key] = ""  # nunca devolve segredo
        elif key in stored_cfg:
            public_vals[key] = stored_cfg[key]
        elif f["key"] == "ADSENSE_PUBLISHER_ID" and row and row.get("public_identifier"):
            public_vals[key] = row.get("public_identifier")
        else:
            public_vals[key] = f.get("default", "")
    return public_vals, private_present, private_cfg


def _status_for(service: dict, values: dict, private_present: dict, enabled: bool) -> tuple[str, list[str]]:
    errors = []
    for f in service["fields"]:
        key = f["key"]
        if f["kind"] == "private":
            if f.get("required") and not private_present.get(key):
                errors.append("Campo obrigatorio ausente: %s" % f["label"])
            continue
        val = values.get(key, "")
        if f["kind"] == "bool":
            continue
        sval = "" if val is None else str(val).strip()
        if f.get("required") and not sval:
            errors.append("Campo obrigatorio ausente: %s" % f["label"])
            continue
        if not sval:
            continue
        if f["kind"] == "json":
            try:
                json.loads(sval)
            except ValueError:
                errors.append("%s: JSON invalido" % f["label"])
        if f.get("pattern") and not re.match(f["pattern"], sval):
            errors.append("%s: formato invalido (exemplo: %s)" % (f["label"], f.get("example") or "ver descricao"))
        if f["kind"] == "select" and f.get("options") and sval not in f["options"]:
            errors.append("%s: valor deve ser um de %s" % (f["label"], ", ".join(f["options"])))
    if errors:
        return STATUS_ERRO, errors
    if enabled:
        return STATUS_ATIVO, []
    return STATUS_CONFIGURADO, []


def list_services() -> dict:
    """Lista servicos com valores publicos, mascaras de privados e status."""
    rows = {}
    conn = db.connect()
    try:
        for r in conn.execute("SELECT * FROM google_integrations").fetchall():
            rows[r["service_name"]] = db.row_to_dict(r)
    finally:
        conn.close()
    result = []
    for svc in SERVICES:
        row = rows.get(svc["service_name"])
        values, priv_present, _ = _parsed_config(svc, row)
        status = (row or {}).get("validation_status") or STATUS_PENDENTE
        result.append({
            "service_name": svc["service_name"], "integration_name": svc["integration_name"],
            "description": svc["description"], "docs_url": svc["docs_url"], "fields": svc["fields"],
            "values": values, "private_present": priv_present,
            "enabled": bool(row and row.get("enabled")), "status": status,
            "public_identifier": (row or {}).get("public_identifier", ""),
            "last_validation": (row or {}).get("last_validation"),
            "last_sync": (row or {}).get("last_sync"),
            "updated_at": (row or {}).get("updated_at"),
        })
    return {"services": result, "statuses": VALID_STATUSES}


def get_service(service_name: str) -> dict:
    for item in list_services()["services"]:
        if item["service_name"] == service_name:
            return item
    raise KeyError("Servico Google nao encontrado")


def save_service(service_name: str, data: dict, origin: str = "ui") -> dict:
    svc = SERVICE_MAP.get(service_name)
    if not svc:
        raise KeyError("Servico Google nao encontrado")
    row = _row_for(service_name)
    values, priv_present, private_cfg = _parsed_config(svc, row)
    # aceita valores enviados (campos private vazios nao apagam o existente, a menos que clear_private=True)
    for f in svc["fields"]:
        key = f["key"]
        if key in data:
            val = data[key]
            if f["kind"] == "bool":
                values[key] = 1 if val in (True, 1, "1", "true", "on") else 0
            elif f["kind"] == "private":
                if val not in (None, ""):
                    private_cfg[key] = str(val)
            else:
                values[key] = val
    if data.get("clear_private"):
        for f in svc["fields"]:
            if f["kind"] == "private":
                private_cfg.pop(f["key"], None)
    # reavalia presenca dos privados
    priv_present = {f["key"]: bool(private_cfg.get(f["key"])) for f in svc["fields"] if f["kind"] == "private"}
    enabled = bool(data.get("enabled")) if "enabled" in data else bool(row and row.get("enabled"))
    status, errors = _status_for(svc, values, priv_present, enabled)
    if "enabled" in data and enabled and errors:
        status = STATUS_ERRO
    ts = db.now_iso()
    public_identifier = ""
    for f in svc["fields"]:
        if f["kind"] == "public":
            v = values.get(f["key"])
            if v not in (None, ""):
                public_identifier = str(v)
                break
    private_blob = security.protect(json.dumps(private_cfg)) if private_cfg else ""
    conn = db.connect()
    try:
        if row:
            conn.execute(
                """UPDATE google_integrations SET integration_name=?, public_identifier=?, private_credential_reference=?,
                   configuration_json=?, enabled=?, validation_status=?, updated_at=? WHERE service_name=?""",
                (svc["integration_name"], public_identifier, private_blob,
                 json.dumps(values, ensure_ascii=False), 1 if enabled else 0, status, ts, service_name),
            )
        else:
            conn.execute(
                """INSERT INTO google_integrations(id, service_name, integration_name, public_identifier,
                   private_credential_reference, configuration_json, enabled, validation_status, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (db.new_id("ggl"), service_name, svc["integration_name"], public_identifier, private_blob,
                 json.dumps(values, ensure_ascii=False), 1 if enabled else 0, status, ts, ts),
            )
        conn.commit()
    finally:
        conn.close()
    _log(service_name, "configuracao_salva", "Configuracao salva (%s)%s" % (
        "ativada" if enabled else "desativada", (" — erros: " + "; ".join(errors)) if errors else ""),
        "ok" if not errors else "warning")
    item = get_service(service_name)
    item["errors"] = errors
    return item


def validate_service(service_name: str) -> dict:
    svc = SERVICE_MAP.get(service_name)
    if not svc:
        raise KeyError("Servico Google nao encontrado")
    row = _row_for(service_name)
    values, priv_present, _ = _parsed_config(svc, row)
    enabled = bool(row and row.get("enabled"))
    status, errors = _status_for(svc, values, priv_present, enabled)
    # validacao local de credenciais privadas (JSON de conta de servico)
    if service_name == "service_account" and priv_present.get("GOOGLE_SERVICE_ACCOUNT_JSON"):
        try:
            _, _, private_cfg = _parsed_config(svc, row)
            blob = json.loads(private_cfg.get("GOOGLE_SERVICE_ACCOUNT_JSON", "{}"))
            if not isinstance(blob, dict) or not blob.get("client_email") or not blob.get("private_key"):
                errors.append("JSON da conta de servico sem client_email/private_key")
                status = STATUS_ERRO
        except Exception:
            errors.append("JSON da conta de servico invalido")
            status = STATUS_ERRO
    if errors:
        status = STATUS_ERRO
    ts = db.now_iso()
    conn = db.connect()
    try:
        conn.execute("UPDATE google_integrations SET validation_status=?, last_validation=?, updated_at=? WHERE service_name=?",
                     (status, ts, ts, service_name))
        conn.commit()
    finally:
        conn.close()
    _log(service_name, "validacao", "Validacao: %s%s" % (status, (" — " + "; ".join(errors)) if errors else ""),
         "ok" if not errors else "warning")
    if errors:
        notifications.notify(title="Configuracoes Google: %s" % svc["integration_name"],
                             message_safe="Falha de validacao: %s" % "; ".join(errors)[:200],
                             severity="warning", action_required=True)
    res = get_service(service_name)
    res["errors"] = errors
    return res


def set_enabled(service_name: str, enabled: bool) -> dict:
    svc = SERVICE_MAP.get(service_name)
    if not svc:
        raise KeyError("Servico Google nao encontrado")
    row = _row_for(service_name)
    values, priv_present, _ = _parsed_config(svc, row)
    status, errors = _status_for(svc, values, priv_present, bool(enabled))
    if enabled and errors:
        status = STATUS_ERRO
    conn = db.connect()
    try:
        conn.execute("UPDATE google_integrations SET enabled=?, validation_status=?, updated_at=? WHERE service_name=?",
                     (1 if enabled else 0, status, db.now_iso(), service_name))
        conn.commit()
    finally:
        conn.close()
    _log(service_name, "ativacao" if enabled else "desativacao",
         ("Integracao ativada" if enabled else "Integracao desativada") + ((" — " + "; ".join(errors)) if errors else ""),
         "ok" if not errors else "warning")
    res = get_service(service_name)
    res["errors"] = errors
    return res


def revoke_credentials(service_name: str) -> dict:
    svc = SERVICE_MAP.get(service_name)
    if not svc:
        raise KeyError("Servico Google nao encontrado")
    conn = db.connect()
    try:
        conn.execute("UPDATE google_integrations SET private_credential_reference='', validation_status=?, updated_at=? WHERE service_name=?",
                     (STATUS_NAO_VALIDADO, db.now_iso(), service_name))
        conn.commit()
    finally:
        conn.close()
    _log(service_name, "credencial_revogada", "Credenciais privadas removidas do armazenamento local.", "ok")
    return get_service(service_name)


def list_logs(service_name: str | None = None, limit: int = 200) -> list[dict]:
    conn = db.connect()
    try:
        if service_name:
            rows = conn.execute("SELECT * FROM google_integration_logs WHERE service_name=? ORDER BY id DESC LIMIT ?",
                                (service_name, int(limit))).fetchall()
        else:
            rows = conn.execute("SELECT * FROM google_integration_logs ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
        return db.rows_to_list(rows)
    finally:
        conn.close()


def dashboard() -> dict:
    data = list_services()
    svcs = data["services"]
    counts = {"total": len(svcs), "ativos": 0, "configurados": 0, "pendentes": 0, "erro": 0, "nao_validados": 0}
    for s in svcs:
        if s["enabled"] and s["status"] == STATUS_ATIVO:
            counts["ativos"] += 1
        elif s["status"] == STATUS_ERRO:
            counts["erro"] += 1
        elif s["status"] == STATUS_CONFIGURADO:
            counts["configurados"] += 1
        elif s["status"] == STATUS_NAO_VALIDADO:
            counts["nao_validados"] += 1
        else:
            counts["pendentes"] += 1
    last = None
    last_val = None
    for s in svcs:
        if s.get("updated_at") and (last is None or s["updated_at"] > last):
            last = s["updated_at"]
        if s.get("last_validation") and (last_val is None or s["last_validation"] > last_val):
            last_val = s["last_validation"]
    return {"counts": counts, "last_change": last, "last_validation": last_val, "services": svcs,
            "logs": list_logs(limit=50)}


def export_public() -> dict:
    """Exporta somente configuracao publica dos servicos habilitados/validos (sem segredos)."""
    out: dict[str, Any] = {}
    for svc in SERVICES:
        row = _row_for(svc["service_name"])
        if not row or not row.get("enabled") or row.get("validation_status") not in (STATUS_ATIVO, STATUS_CONFIGURADO):
            continue
        values, _, _ = _parsed_config(svc, row)
        pub = {}
        for f in svc["fields"]:
            if f["kind"] == "private":
                continue
            v = values.get(f["key"])
            if f["kind"] == "bool":
                pub[f["key"]] = bool(int(v or 0)) if str(v) not in ("True", "true") else True
            elif v not in (None, ""):
                pub[f["key"]] = str(v)
        if pub:
            out[svc["service_name"]] = pub
    _log("", "exportacao_publica", "Configuracao publica exportada (sem credenciais privadas).", "ok")
    return out


def import_config(data: dict, origin: str = "ui") -> dict:
    """Importa configuracao (publica e, se presente, privada) para os servicos conhecidos."""
    if not isinstance(data, dict):
        raise ValueError("JSON de importacao invalido")
    services = data.get("services") if isinstance(data.get("services"), dict) else data
    saved = []
    errors = []
    for name, payload in services.items():
        if name not in SERVICE_MAP or not isinstance(payload, dict):
            continue
        try:
            save_service(name, payload, origin=origin)
            saved.append(name)
        except Exception as exc:
            errors.append("%s: %s" % (name, type(exc).__name__))
    _log("", "importacao", "Configuracao importada: %s%s" % (", ".join(saved) or "nada",
                                                             (" — erros: " + "; ".join(errors)) if errors else ""),
         "ok" if not errors else "warning")
    return {"ok": not errors, "imported": saved, "errors": errors}


def build_public_js() -> str:
    """Gera o JS de configuracao publica para o site (sem credenciais privadas)."""
    cfg = export_public()
    return "window.CQB_GOOGLE_CONFIG = %s;\n" % json.dumps(cfg, ensure_ascii=False, indent=2)
