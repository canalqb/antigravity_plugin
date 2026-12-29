"""Extrai descricoes reais das paginas dos MCPs e gera explicacoes em portugues.

O cache fica fora do repositorio (pasta de dados local) para nao versionar
milhares de paginas nem credenciais. Uso via build_mcp_catalog.py.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

try:
    from . import skill_descriptions as sd
except ImportError:
    import skill_descriptions as sd

_META_A = re.compile(
    r'<meta[^>]+(?:name|property)=["\'](?:description|og:description)["\'][^>]*content=["\']([^"\']*)["\']',
    re.I,
)
_META_B = re.compile(
    r'<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:name|property)=["\'](?:description|og:description)["\']',
    re.I,
)
_TAGS = re.compile(r"<[^>]+>")

# Temas comuns em slugs de MCPs => explicacao simples em portugues do Brasil.
_THEMES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("github", "gitlab", "bitbucket"), "consultar repositorios, codigo, issues e pull requests"),
    (("jira", "linear", "asana", "trello", "clickup"), "gerenciar tarefas, quadros e chamados"),
    (("notion", "obsidian", "confluence", "wiki"), "ler e organizar notas e documentos"),
    (("slack", "discord", "telegram", "teams"), "enviar mensagens e consultar conversas de equipe"),
    (("postgres", "mysql", "sqlite", "mongodb", "redis", "snowflake", "bigquery", "database", "sql", "db"),
     "consultar bancos de dados e executar queries"),
    (("filesystem", "file", "files", "drive", "dropbox", "s3"), "ler, gravar e organizar arquivos"),
    (("browser", "playwright", "puppeteer", "chrome", "selenium"), "automatizar navegador e paginas web"),
    (("fetch", "http", "web", "request", "curl", "api"), "consultar paginas e interfaces HTTP"),
    (("search", "brave", "tavily", "exa", "perplexity", "google"), "pesquisar informacoes na web"),
    (("memory", "knowledge", "rag", "vector", "embedding", "qdrant", "pinecone", "chroma"),
     "guardar e recuperar memoria e conhecimento vetorial"),
    (("docker", "kubernetes", "k8s", "terraform", "ansible"), "gerenciar containers e infraestrutura"),
    (("aws", "gcp", "azure", "cloudflare"), "operar recursos de nuvem"),
    (("gmail", "email", "mail", "outlook", "calendar"), "ler e enviar e-mails e agendar eventos"),
    (("figma", "adobe", "canva", "blender", "image", "design", "ui"), "criar ou inspecionar artefatos visuais"),
    (("terminal", "shell", "bash", "cmd", "powershell", "ssh"), "executar comandos no sistema"),
    (("python", "node", "npm", "git", "code", "dev", "ide", "vscode"), "apoiar desenvolvimento de software"),
    (("stripe", "paypal", "billing", "invoice"), "consultar pagamentos e faturamento"),
    (("spotify", "youtube", "music", "video", "audio"), "consultar ou manipular midia"),
    (("weather", "maps", "geo", "location"), "consultar clima e informacoes geograficas"),
    (("twitter", "x.com", "linkedin", "reddit", "social"), "consultar e publicar em redes sociais"),
)


def extract_description(page: str | None) -> str:
    """Devolve a descricao real da meta tag da pagina, ou '' quando ausente."""
    if not page:
        return ""
    m = _META_A.search(page) or _META_B.search(page)
    if not m:
        return ""
    text = html.unescape(m.group(1))
    text = re.sub(r"\s+", " ", _TAGS.sub(" ", text)).strip()
    if len(text) < 24:
        return ""
    low = text.lower()
    if any(bad in low for bad in ("listado em", "enable javascript", "just a moment", "access denied",
                                  "pagina nao encontrada", "404 not found")):
        return ""
    if len(text) > 340:
        cut = text[:340].rfind(" ")
        text = text[: cut if cut > 180 else 340].rstrip(" ,;:-") + "..."
    return text


def fallback_description(name: str, kind: str, url: str) -> str:
    """Explicacao util em pt-BR quando a pagina de origem nao fornece descricao."""
    raw = " ".join([name, url.split("?", 1)[0]]).lower()
    for keys, action in _THEMES:
        if any(re.search(r"(?:^|[^a-z0-9])%s(?:[^a-z0-9]|$)" % re.escape(k), raw) for k in keys):
            return "%s MCP para %s. Abra o link para ver as ferramentas e instrucoes de uso." % (kind, action)
    clean = re.sub(r"\s+", " ", (name or "").strip())[:80]
    return ("%s MCP '%s' para conectar essa ferramenta ou servico a assistentes de IA compatíveis com MCP. "
            "Abra o link para conferir os comandos de instalacao e as ferramentas disponiveis." % (kind, clean))


def cache_file() -> Path:
    override = os.environ.get("ANTIGRAVITY_PLUGIN_DATA_DIR", "").strip()
    base = Path(override) if override else Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return base / "antigravity-plugin-canalqb" / "mcp_desc_cache.json"


def load_cache(path: Path) -> dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_cache(path: Path, cache: dict[str, str]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def enrich_items(items: list[dict], fetch_fn: Callable[[str, int], str | None],
                 workers: int = 12, verbose: bool = True) -> dict:
    """Preenche `description` real para cada item, com cache e tentativa dupla."""
    path = cache_file()
    cache = load_cache(path)
    todo = [it for it in items if it["url"] not in cache]
    if verbose:
        print("Descricoes: %d em cache, %d para buscar (%d threads)" % (len(items) - len(todo), len(todo), workers), flush=True)

    def one(it: dict) -> tuple[str, str]:
        url = it["url"]
        for attempt in (0, 1):
            page = fetch_fn(url, 18 if attempt == 0 else 24)
            desc = extract_description(page)
            if desc:
                return url, desc
            if page is None and attempt == 0:
                time.sleep(0.4)
        return url, ""

    real = 0
    done = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for url, desc in ex.map(one, todo):
            done += 1
            if desc:
                cache[url] = desc
                real += 1
            if verbose and done % 250 == 0:
                save_cache(path, cache)
                print("  descricoes: %d/%d paginas processadas (%d reais nesta passada)" % (done, len(todo), real), flush=True)
    save_cache(path, cache)
    for it in items:
        desc = cache.get(it["url"], "")
        it["description"] = desc if desc else fallback_description(it["name"], it["kind"], it["url"])
    return {"cached": len(items) - len(todo), "fetched": len(todo), "real": real,
            "real_total": sum(1 for it in items if it["url"] in cache),
            "fallback_total": sum(1 for it in items if it["url"] not in cache)}


def item_logo(url: str, source: str = "", logo: str = "") -> str:
    """Logo proprio do item: avatar do autor no GitHub ou favicon direto do site da fonte."""
    cand = str(logo or "").strip().replace("&amp;", "&")[:400]
    if sd.is_http_url(cand):
        return "https://" + cand.split("://", 1)[1] if cand.lower().startswith("http://") else cand
    if not sd.is_http_url(url):
        fallback = sd.SOURCE_FAVICONS.get(str(source or ""), "")
        return fallback if sd.is_http_url(fallback) else ""
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    segments = [p for p in parts.path.split("/") if p]
    owner = ""
    if host in ("github.com", "www.github.com") and segments:
        owner = segments[0]
    elif host == "glama.ai" and len(segments) >= 4 and segments[:2] == ["mcp", "servers"]:
        owner = segments[2]
    if re.fullmatch(r"[A-Za-z0-9_.-]{1,60}", owner):
        return "https://github.com/%s.png?size=64" % owner
    favicon = "https://%s/favicon.ico" % host
    return favicon if sd.is_http_url(favicon) else ""


def descriptive_rating(it: dict, real_description: bool = False) -> int:
    """Nota de 1 a 5 baseada em sinais objetivos do catalogo (descricao, logo e fonte)."""
    desc = sd.clean_description(it.get("description"))
    score = 1
    if real_description:
        score += 2
    if len(desc) >= 90:
        score += 1
    if desc and not desc.lower().startswith("servidor mcp") and it.get("logo"):
        score += 1
    raw_sources = it.get("sources") or ""
    sources = raw_sources if isinstance(raw_sources, list) else [s.strip() for s in str(raw_sources).split(",") if s.strip()]
    if len(sources) >= 2 or raw_sources in ("Glama", "PulseMCP"):
        score += 1
    return max(1, min(5, score))


def translate_items(items: list[dict], fetch_fn: Callable[[str, int], str | None],
                    max_translate: int = 300, workers: int = 8) -> dict[str, int]:
    """Traduz descricoes em ingles para portugues reaproveitando o cache compartilhado."""
    cache = sd.load_cache()
    pending: dict[str, list[str]] = {}
    for it in items:
        desc = sd.clean_description(it.get("description"))
        if not desc or sd.looks_portuguese(desc):
            continue
        key = hashlib.sha256(desc.encode("utf-8")).hexdigest()
        if key in cache:
            continue
        pending.setdefault(desc, []).append(key)
    # Traduz apenas um lote por execucao em requisicoes agrupadas: o restante permanece
    # sem registro no cache, para que a proxima execucao possa traduzi-lo.
    translated = 0
    batch = list(pending)[:max(1, max_translate)]
    if batch:
        results = sd.translate_batch(batch, fetch_fn)
        translated = sum(1 for r in results if r)
    cache = sd.load_cache()
    untranslated = 0
    for it in items:
        desc = sd.clean_description(it.get("description"))
        if desc and not sd.looks_portuguese(desc):
            key = hashlib.sha256(desc.encode("utf-8")).hexdigest()
            pt = sd.clean_description(cache.get(key, ""))
            if pt:
                it["description"] = pt
            else:
                # Preserva a descricao real em ingles ate a traducao ficar disponivel;
                # nunca troca por texto generico de fallback.
                untranslated += 1
    return {"translated": translated, "fallback": untranslated}
