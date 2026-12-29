"""Descricoes em portugues, traducao com cache local e logo para o catalogo de skills.

O cache fica fora do repositorio (mesmo padrao de mcp_descriptions.py) para que
reexecucoes do coletor nao repitam traducoes ja feitas.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

TRANSLATE_URL = (
    "https://clients5.google.com/translate_a/t"
    "?client=dict-chrome-ex&sl=auto&tl=pt-BR&"
)
TRANSLATE_TIMEOUT = 20
TRANSLATE_MAX_QUERIES = 20
TRANSLATE_MAX_URL_CHARS = 5000

SOURCE_FAVICONS = {
    "Skills.sh": "https://www.skills.sh/favicon.ico",
    "SkillsMP": "https://skillsmp.com/favicon.ico",
    "LobeHub": "https://lobehub.com/favicon.ico",
    "FindSkills": "https://www.findskills.org/favicon.ico",
    "ClawHub": "https://clawhub.ai/favicon.ico",
    "AgenticSkills": "",
    "Claude Skills": "https://claude.com/favicon.ico",
    "Anthropic Skills": "https://github.com/anthropics.png?size=64",
    "Awesome Agent Skills": "https://github.com/VoltAgent.png?size=64",
    "Awesome Copilot": "https://github.com/github.png?size=64",
    "Claude Plugins": "https://claude-plugins.dev/favicon.ico",
    "Agensi": "https://www.agensi.io/agensi-logo-256.webp",
    "SkillHub": "https://www.skillhub.club/favicon.ico",
    "Agent Skills Hub": "https://agentskillshub.top/og-image.png",
    "Skills Playground": "https://skillsplayground.com/favicon.ico",
    "AI Skills": "https://aiskills.one/favicon.ico",
    "SkillMD": "https://skillmd.com/favicon.svg",
    "MCP Market": "",
    "Skill Sets": "https://skill-sets.md/og/default.png",
    "Smithery": "https://smithery.ai/favicon.ico",
}

PT_HINTS = (
    " de ", " para ", " com ", " que ", " e ", " o ", " a ", " em ", " no ", " na ",
    " usar ", " criar ", " gerenciar ", " habilidade ", " ferramenta ", " arquivo ",
    " código ", " dados ", " documento ", " página ", " imagem ", " texto ", " busca ",
    " análise ", " automação ", " você ", " quando ", " ajuda ", " orienta ", " permite ",
)
EN_HINTS = (
    " the ", " and ", " for ", " with ", " to ", " of ", " use ", " create ", " manage ",
    " your ", " this ", " when ", " helps ", " provides ", " guide ", " tool ", " skill ",
    " build ", " from ", " files ", " data ", " document ", " image ", " search ",
)
# Verbos e substantivos frequentes em descricoes em pt-BR que nao aparecem em ingles.
PT_WORDS = re.compile(
    r"\b(gerencia|gerenciar|gerencie|consulta|consultar|consulte|cria|criar|crie|"
    r"edita|editar|edite|organiza|organizar|automatiza|automatizar|integra|integrar|"
    r"traduz|traduzir|pesquisa|pesquisar|analisa|analisar|monitora|monitorar|"
    r"executa|executar|valida|validar|extrai|extrair|envia|enviar|recebe|receber|"
    r"acessa|acessar|acesse|fornece|fornecer|oferece|oferecer|permite|permitir|"
    r"ajuda|ajudar|apoia|apoiar|suporta|suportar|conecta|conectar|controla|controlar|"
    r"leia|abra|abrir|busca|buscar|salva|salvar|baixa|baixar|instala|instalar|"
    r"configura|configurar|arquivos|documentos|dados|banco|bancos|consultas|esquemas|"
    r"servidor|ferramenta|ferramentas|habilidade|habilidades|usuario|projeto|codigo|"
    r"pagina|imagem|imagens|texto|textos|notas|mensagens|tarefas|relatorios|indices)\b"
)

THEMES = (
    (("design", "ui", "ux", "frontend", "css", "layout", "web", "interface", "theme", "brand"),
     "apoia criação de interfaces, identidade visual e páginas web com orientações de design."),
    (("pdf", "docx", "xlsx", "pptx", "document", "docx", "word", "excel", "slide", "spreadsheet", "markdown"),
     "ajuda a criar, editar e analisar documentos, planilhas, apresentações e arquivos em texto."),
    (("test", "playwright", "qa", "debug", "lint", "review", "audit", "quality", "check"),
     "auxilia na revisão, depuração e validação de código e fluxos de aplicativos."),
    (("git", "github", "repo", "pr", "commit", "release", "deploy", "devops", "docker", "ci"),
     "organiza rotinas de versionamento, publicação e operação de projetos de software."),
    (("data", "sql", "database", "postgres", "analytics", "chart", "csv", "excel", "query"),
     "auxilia na consulta, análise e organização de dados e relatórios."),
    (("security", "sec", "auth", "crypto", "vulnerab", "safe", "audit", "owasp", "secret"),
     "apoia práticas de segurança, proteção de credenciais e revisão de riscos."),
    (("image", "video", "audio", "music", "photo", "media", "render", "animation", "3d", "ocr"),
     "ajuda a produzir e tratar imagens, vídeos, áudio e outros conteúdos multimídia."),
    (("research", "search", "web", "crawl", "scrape", "fetch", "browser", "find", "news"),
     "facilita pesquisas, coleta e organização de informações na internet."),
    (("write", "writing", "copy", "blog", "content", "translate", "text", "comms", "doc"),
     "apoia redação, revisão de texto, tradução e produção de conteúdo."),
    (("mcp", "api", "integration", "server", "connector", "plugin", "sdk", "cli", "agent"),
     "orienta integrações, ferramentas e conexões entre agentes e serviços."),
    (("python", "javascript", "typescript", "java", "go", "rust", "code", "program", "refactor"),
     "auxilia no desenvolvimento, refatoração e manutenção de código."),
    (("product", "plan", "project", "task", "workflow", "automation", "ops", "agile", "jira"),
     "organiza planejamento, tarefas e fluxos de trabalho automatizados."),
)


def cache_file() -> Path:
    base = os.environ.get("ANTIGRAVITY_PLUGIN_DATA_DIR")
    root = Path(base) if base else (Path(os.environ.get("LOCALAPPDATA", Path.home())) / "antigravity-plugin-canalqb")
    return root / "skill_desc_cache.json"


def load_cache() -> dict[str, str]:
    try:
        data = json.loads(cache_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


_CACHE_LOCK = threading.Lock()


def save_cache(cache: dict[str, str]) -> None:
    path = cache_file()
    with _CACHE_LOCK:
        try:
            merged = load_cache()
            merged.update(cache)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(merged, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except Exception:
            pass


def clean_description(text: str | None, limit: int = 340) -> str:
    """Limpa e corta a descricao em limite de palavra, sem quebrar entidades HTML."""
    s = html.unescape(str(text or ""))
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r'^[>\s"\'#*\-]+', "", s).strip().strip('"').strip("'")
    if not s or len(s) < 12:
        return ""
    if len(s) > limit:
        cut = s[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-")
        s = (cut or s[:limit]) + "..."
    return s


def looks_portuguese(text: str) -> bool:
    low = " " + re.sub(r"\s+", " ", text.lower().strip()) + " "
    weak = sum(low.count(h) for h in (" a ", " o ", " e ", " em ", " no ", " na "))
    strong = sum(low.count(h) for h in PT_HINTS if h.strip() not in ("a", "o", "e", "em", "no", "na"))
    strong += len(re.findall(r"[áâãéêíóôõúç]", low)) + len(PT_WORDS.findall(low))
    en = sum(low.count(h) for h in EN_HINTS)
    pt = strong + weak
    return strong >= 1 and ((pt >= 2 and pt > en) or en == 0)


def _parse_translate_payload(raw) -> list[str]:
    """Aceita resposta do endpoint em lote e o formato antigo da traducao do Google."""
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(data, list) or not data:
        return []
    first = data[0]
    # Formato antigo: [[["texto traduzido", "texto original", ...], ...]]
    if isinstance(first, list) and first and isinstance(first[0], list):
        parts = [str(seg[0]) for seg in first if isinstance(seg, list) and seg and isinstance(seg[0], str)]
        merged = clean_description("".join(parts))
        return [merged] if merged else []
    out: list[str] = []
    for item in data:
        if isinstance(item, str):
            out.append(clean_description(item))
        elif isinstance(item, list) and item and isinstance(item[0], str):
            out.append(clean_description(item[0]))
    return out


def translate_batch(texts: list[str], fetch) -> list[str]:
    """Traduz varios textos em uma unica requisicao por lote, com cache e novas tentativas."""
    cleaned = [clean_description(t) for t in texts]
    out = ["" for _ in cleaned]
    pending: dict[str, list[int]] = {}
    cache = load_cache()
    for idx, s in enumerate(cleaned):
        if not s:
            continue
        if looks_portuguese(s):
            out[idx] = s
            continue
        key = hashlib.sha256(s.encode("utf-8")).hexdigest()
        if key in cache:
            out[idx] = clean_description(cache[key])
            continue
        pending.setdefault(s, []).append(idx)

    unique = list(pending)
    chunks: list[list[str]] = []
    current: list[str] = []
    current_len = len(TRANSLATE_URL)
    for text in unique:
        piece = len(urllib.parse.quote(text, safe="")) + 3
        if current and (len(current) >= TRANSLATE_MAX_QUERIES or current_len + piece > TRANSLATE_MAX_URL_CHARS):
            chunks.append(current)
            current, current_len = [], len(TRANSLATE_URL)
        current.append(text)
        current_len += piece
    if current:
        chunks.append(current)

    newly: dict[str, str] = {}
    for chunk in chunks:
        url = TRANSLATE_URL + "&".join("q=" + urllib.parse.quote(t, safe="") for t in chunk)
        for attempt in range(3):
            translated: list[str] = []
            try:
                translated = _parse_translate_payload(fetch(url, timeout=TRANSLATE_TIMEOUT))
            except Exception:
                translated = []
            if translated and len(translated) >= len(chunk):
                for src, dst in zip(chunk, translated):
                    if dst:
                        out[pending[src][0]] = dst
                        key = hashlib.sha256(src.encode("utf-8")).hexdigest()
                        newly[key] = dst
                        cache = load_cache()
                        cache[key] = dst
                        save_cache(cache)
                break
            if attempt < 2:
                time.sleep(0.5 * (2 ** attempt))

    if newly:
        cache = load_cache()
        cache.update(newly)
        save_cache(cache)
        for src in unique:
            key = hashlib.sha256(src.encode("utf-8")).hexdigest()
            if key in newly:
                for idx in pending[src]:
                    out[idx] = newly[key]
    return out


def translate_description(text: str, fetch) -> str:
    """Traduz um texto para portugues do Brasil; reaproveita cache local em caso de repeticao."""
    return translate_batch([text], fetch)[0]


def fallback_description(name: str, url: str = "") -> str:
    """Descricao em portugues baseada no nome e no endereco, sem texto generico."""
    label = re.sub(r"[-_]+", " ", str(name or "")).strip()
    label = re.sub(r"\s+", " ", label)[:70] or "esta habilidade"
    hay = " ".join(str(x or "").lower() for x in (name, url))
    hint = ""
    for keys, phrase in THEMES:
        if any(k in hay for k in keys):
            hint = phrase
            break
    if not hint:
        hint = "oferece instruções e recursos para apoiar tarefas especializadas com agentes de IA."
    return "Habilidade %s: %s Abra o link para conferir instruções e uso." % (label, hint)


def is_http_url(value: str) -> bool:
    """Valida URL externa HTTP(S) com host valido, sem credenciais nem caracteres de controle."""
    text = str(value or "").strip()
    if not text or any(ord(c) < 32 for c in text):
        return False
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return False
    if parts.scheme.lower() not in ("https", "http") or not parts.netloc:
        return False
    if parts.username or parts.password or not parts.hostname or "." not in parts.hostname:
        return False
    return True


def source_logo(primary_source: str, owner: str = "", logo: str = "") -> str:
    """Resolve o logo do item: imagem da pagina, avatar do autor no GitHub ou icone da fonte."""
    candidate = str(logo or "").strip().replace("&amp;", "&")[:400]
    if is_http_url(candidate):
        return "https://" + candidate.split("://", 1)[1] if candidate.lower().startswith("http://") else candidate
    owner_clean = re.sub(r"^@", "", str(owner or "").strip())
    if re.fullmatch(r"[A-Za-z0-9_.-]{1,60}", owner_clean):
        return "https://github.com/%s.png?size=64" % owner_clean
    favicon = SOURCE_FAVICONS.get(str(primary_source or ""), "")
    return favicon if is_http_url(favicon) else ""


def enrich_items(items: list[dict], fetch, workers: int = 10, verbose: bool = False,
                 max_translate: int = 1200) -> dict[str, int]:
    """Traduz descricoes para pt-BR (com cache) e preenche logo e descricao de fallback."""
    cache = load_cache()
    pending: dict[str, list[str]] = {}

    for it in items:
        desc = clean_description(it.get("description"))
        it["description_raw"] = desc
        if not desc or looks_portuguese(desc):
            continue
        key = hashlib.sha256(desc.encode("utf-8")).hexdigest()
        if key in cache:
            cached = clean_description(cache[key])
            if cached:
                it["description"] = cached
            continue
        pending.setdefault(desc, []).append(key)

    def translate_one(text: str) -> tuple[str, str]:
        return text, translate_description(text, fetch)

    # Traduz apenas um lote por execucao: o restante fica sem registro no cache,
    # para que a proxima execucao possa traduzi-lo.
    batch = dict(list(pending.items())[:max(1, max_translate)])
    done = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(translate_one, t) for t in batch]
        for fut in as_completed(futures):
            orig, tr = fut.result()
            keys = pending.get(orig, [])
            if tr:
                for key in keys:
                    cache[key] = tr
            done += 1
            if verbose and done % 200 == 0:
                print("  traduzidas: %d/%d" % (done, len(batch)), flush=True)

    save_cache(cache)
    real = 0
    fallback = 0
    for it in items:
        desc = clean_description(it.get("description"))
        if desc and not looks_portuguese(desc):
            key = hashlib.sha256(desc.encode("utf-8")).hexdigest()
            desc = clean_description(cache.get(key, ""))
        if desc and looks_portuguese(desc):
            it["description"] = desc
            real += 1
        else:
            it["description"] = fallback_description(it.get("name") or it.get("slug") or "", it.get("url", ""))
            fallback += 1
        it.pop("description_raw", None)
        primary = (it.get("sources") or [""])[0] if isinstance(it.get("sources"), list) else str(it.get("sources") or "")
        it["logo"] = source_logo(primary, it.get("owner", ""), it.get("logo", ""))
        it.pop("owner", None)
    return {"real_total": real, "fallback_total": fallback}
