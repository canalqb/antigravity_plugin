"""Coleta habilidades (skills) dos diretorios publicos e gera skills_catalog.json.

Fontes: Skills.sh, SkillsMP, LobeHub, FindSkills, ClawHub, AgenticSkills,
Claude Skills, Anthropic Skills, Awesome Agent Skills, Awesome Copilot, Agensi,
SkillHub, Agent Skills Hub, Skills Playground, AI Skills, SkillMD, MCP Market
e Skill Sets. Descricoes traduzidas para portugues do Brasil com cache local.
Uso: python scripts/build_skills_catalog.py [--limit 6000] [--detail-limit 200]
"""
from __future__ import annotations

import argparse
import gzip
import html
import io
import json
import re
import time
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

try:
    from . import skill_descriptions as sd
except ImportError:
    import skill_descriptions as sd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "src" / "antigravity_plugin" / "skills_catalog.json"
MAX_ITEMS = 6000

HDRS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json,text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
}

BAD_SLUGS = {
    "skills", "skill", "index", "home", "categories", "category", "official", "free",
    "redskill", "docs", "api", "topic", "upload", "readme", "about", "pricing", "login",
    "search", "all", "all-skills", "skills-guide", "marketplace", "mcp", "tools",
    "agents", "workflows", "blog", "en", "zh", "skills-directory",
}

SMP_TERMS = (
    "design", "code", "python", "data", "security", "writing", "automation", "devops",
    "marketing", "research", "test", "web", "api", "git", "docker", "pdf", "video",
    "sql", "docs", "agent", "claude", "mcp", "image", "browser", "project",
)


def fetch(url: str, timeout: int = 18) -> str | None:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=HDRS), timeout=timeout) as r:
            raw = r.read(4 * 1024 * 1024)
            if r.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            return raw.decode("utf-8", "replace")
    except Exception:
        return None


def fetch_raw(url: str, timeout: int = 45, max_bytes: int = 12 * 1024 * 1024) -> bytes | None:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=HDRS), timeout=timeout) as r:
            return r.read(max_bytes)
    except Exception:
        return None


def locs(xml: str | None) -> list[str]:
    return [html.unescape(x) for x in re.findall(r"<loc>(.*?)</loc>", xml or "")]


def slug_from_url(url: str) -> str:
    path = url.split("?", 1)[0].rstrip("/").split("/")
    return path[-1] if path else ""


def pretty_name(slug: str) -> str:
    s = re.sub(r"[-_]+", " ", slug).strip()
    return re.sub(r"\s+", " ", s)[:80] or slug[:80]


def page_info(page: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    if not page:
        return out
    m = re.search(r"<title[^>]*>(.*?)</title>", page, re.S | re.I)
    if m:
        out["title"] = html.unescape(re.sub(r"\s+", " ", m.group(1))).strip()[:140]
    for tag in re.findall(r"<meta[^>]+>", page, re.I):
        p = re.search(r'(?:name|property)=["\']([^"\']+)["\']', tag, re.I)
        c = re.search(r'content=["\']([^"\']*)["\']', tag, re.I)
        if p and c:
            key = p.group(1).lower()
            if key in ("description", "og:description", "og:image", "twitter:image", "og:title"):
                out.setdefault(key, html.unescape(c.group(1)).strip()[:400])
    return out


def title_name(title: str, site_suffix: str) -> str:
    s = html.unescape(title or "").strip()
    s = re.split(r"\s+[|–—]\s+|\s+-\s+", s)[0]
    s = re.sub(r"\s+by\s+.*$", "", s, flags=re.I)
    s = s.replace(site_suffix, "").strip(" -|–—")
    return re.sub(r"\s+", " ", s)[:80]


def make_item(name: str, url: str, description: str, source: str,
              owner: str = "", logo: str = "", slug: str = "", category: str = "") -> dict:
    return {
        "name": pretty_name(name or slug or slug_from_url(url)),
        "slug": slug or slug_from_url(url),
        "url": url,
        "description": sd.clean_description(description),
        "owner": owner,
        "logo": logo.replace("&amp;", "&"),
        "category": category,
        "source": source,
    }


# ---------------- FONTES ESTRUTURADAS (API / JSON / MARKDOWN)

def collect_skillmd(fetch_fn=None) -> list[dict]:
    fetch_fn = fetch_fn or fetch
    out: list[dict] = []
    for off in range(0, 1100, 100):
        raw = fetch_fn("https://api.skillmd.com/v1/skills?limit=100&offset=%d" % off)
        if not raw:
            break
        try:
            items = json.loads(raw).get("items") or []
        except Exception:
            break
        for it in items:
            slug = str(it.get("slug") or "")
            if "/" not in slug:
                continue
            owner, short = slug.split("/", 1)
            out.append(make_item(
                it.get("title") or pretty_name(short),
                "https://skillmd.com/skills/" + slug,
                it.get("description") or "",
                "SkillMD", owner=owner, slug=short, category=str(it.get("category") or ""),
            ))
        if len(items) < 100:
            break
    return out


def collect_clawhub(fetch_fn=None) -> list[dict]:
    fetch_fn = fetch_fn or fetch
    raw = fetch_fn("https://clawhub.ai/v1/feeds/skills", timeout=30)
    if not raw:
        return []
    try:
        entries = json.loads(raw).get("entries") or []
    except Exception:
        return []
    out: list[dict] = []
    for e in entries:
        ident = str(e.get("id") or "").lstrip("@")
        if "/" not in ident or e.get("state") not in (None, "available"):
            continue
        owner, slug = ident.split("/", 1)
        out.append(make_item(
            e.get("title") or pretty_name(slug),
            "https://clawhub.ai/%s/skills/%s" % (owner, slug),
            e.get("description") or "",
            "ClawHub", owner=owner, slug=slug,
        ))
    return out


def collect_findskills(fetch_fn=None) -> list[dict]:
    fetch_fn = fetch_fn or fetch
    raw = fetch_fn("https://www.findskills.org/api/v1/skills?limit=100&sort=updated")
    if not raw:
        return []
    try:
        items = json.loads(raw).get("skills") or []
    except Exception:
        return []
    out = []
    for it in items:
        url = str(it.get("url") or "")
        if not sd.is_http_url(url):
            continue
        out.append(make_item(
            it.get("name") or "", url, it.get("description") or "", "FindSkills",
            owner=str(it.get("author") or ""), category=str(it.get("category") or ""),
        ))
    return out


def collect_skillsmp(fetch_fn=None, terms=SMP_TERMS, pages: int = 3) -> list[dict]:
    fetch_fn = fetch_fn or fetch
    out: list[dict] = []
    for term in terms:
        for page in range(1, pages + 1):
            url = "https://skillsmp.com/api/v1/skills/search?q=%s&limit=50&page=%d" % (term, page)
            raw = fetch_fn(url)
            if not raw:
                break
            try:
                body = json.loads(raw)
                items = body.get("data", {}).get("skills") or []
            except Exception:
                break
            if not items:
                break
            for it in items:
                link = str(it.get("skillUrl") or it.get("githubUrl") or "")
                if not sd.is_http_url(link):
                    continue
                out.append(make_item(
                    it.get("name") or "", link, it.get("description") or "", "SkillsMP",
                    owner=str(it.get("author") or ""),
                ))
            if len(items) < 50:
                break
    return out


def collect_voltagent(fetch_fn=None) -> list[dict]:
    """README do diretorio Awesome Agent Skills contem links e descricoes reais."""
    fetch_fn = fetch_fn or fetch
    text = fetch_fn("https://raw.githubusercontent.com/VoltAgent/claude-code-skills/main/README.md")
    if not text:
        return []
    out = []
    for m in re.finditer(r"^- \*\*\[([^\]]+)\]\((https?://[^)]+)\)\*\*\s*-\s*(.+)$", text, re.M):
        label, url, desc = m.group(1), m.group(2), m.group(3).strip()
        short = label.split("/")[-1]
        owner = label.split("/")[0] if "/" in label else ""
        if not owner:
            parts = urllib.parse.urlparse(url).path.strip("/").split("/")
            owner = parts[0] if parts else ""
        out.append(make_item(short, url, desc, "Awesome Agent Skills",
                             owner=owner, slug=short))
    return out


def parse_frontmatter(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    if not text.startswith("---"):
        return out
    end = text.find("\n---", 3)
    block = text[3:end if end > 0 else 3000]
    key = ""
    for line in block.splitlines():
        m = re.match(r"^([a-zA-Z_]+):\s*(.*)$", line)
        if m:
            key = m.group(1).lower()
            val = m.group(2).strip().strip('"').strip("'")
            out[key] = "" if val in (">", ">-", "|", "|-") else val
        elif key and line.startswith(("  ", "\t")) and line.strip():
            out[key] = (out.get(key, "") + " " + line.strip()).strip()
    return out


def collect_anthropic_github(fetch_raw_fn=None) -> list[dict]:
    fetch_raw_fn = fetch_raw_fn or fetch_raw
    raw = fetch_raw_fn("https://codeload.github.com/anthropics/skills/zip/refs/heads/main", max_bytes=10 * 1024 * 1024)
    if not raw:
        return []
    out = []
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
    except Exception:
        return []
    for name in z.namelist():
        if not name.lower().endswith("/skill.md"):
            continue
        parts = name.split("/")
        short = parts[-2]
        fm = parse_frontmatter(z.read(name).decode("utf-8", "replace")[:4000])
        out.append(make_item(
            fm.get("name") or pretty_name(short),
            "https://github.com/anthropics/skills/tree/main/" + "/".join(parts[1:-1]),
            fm.get("description") or "", "Anthropic Skills",
            owner="anthropics", slug=short,
        ))
    return out


def _tree_items(page: str) -> list[dict]:
    m = re.search(r'<script type="application/json" data-target="react-app.embeddedData">(.*?)</script>', page, re.S)
    if not m:
        return []
    try:
        d = json.loads(m.group(1))
        payload = d.get("payload", {})
        for key in ("codeViewTreeRoute", "codeViewRepoRoute"):
            items = payload.get(key, {}).get("tree", {}).get("items") or []
            if items:
                return items
        return []
    except Exception:
        return []


def collect_awesome_copilot(fetch_fn=None, max_skills: int = 80, workers: int = 10) -> list[dict]:
    """Lista SKILL.md do repositorio github/awesome-copilot via arvore HTML e raw."""
    fetch_fn = fetch_fn or fetch
    page = fetch_fn("https://github.com/github/awesome-copilot/tree/main/skills")
    dirs = [x.get("name") for x in _tree_items(page or "") if x.get("contentType") == "directory"]
    if not dirs:
        return []
    dirs = [d for d in dirs if re.fullmatch(r"[A-Za-z0-9._-]+", str(d))][:max_skills]

    def one(directory: str) -> list[dict]:
        sub = fetch_fn("https://github.com/github/awesome-copilot/tree/main/skills/%s" % directory)
        files = [x.get("name") for x in _tree_items(sub or "")
                 if str(x.get("name") or "").lower() in ("skill.md", ".skill.md")]
        if not files:
            return []
        raw = fetch_fn("https://raw.githubusercontent.com/github/awesome-copilot/main/skills/%s/%s" % (directory, files[0]))
        fm = parse_frontmatter(raw or "")
        return [make_item(
            fm.get("name") or pretty_name(directory),
            "https://github.com/github/awesome-copilot/tree/main/skills/%s" % directory,
            fm.get("description") or "", "Awesome Copilot", owner="github", slug=directory,
        )]

    out: list[dict] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for fut in as_completed([pool.submit(one, d) for d in dirs]):
            try:
                out.extend(fut.result())
            except Exception:
                pass
    return out


def collect_mcpmarket(fetch_fn=None) -> list[dict]:
    fetch_fn = fetch_fn or fetch
    out: list[dict] = []
    pages = ["https://mcpmarket.com/tools/skills"]
    main = fetch_fn(pages[0])
    if main:
        cats = list(dict.fromkeys(re.findall(r'href="(/tools/skills/categories/[a-z0-9-]+)"', main)))
        pages += ["https://mcpmarket.com" + c for c in cats[:18]]
    for url in pages:
        page = main if url == pages[0] else fetch_fn(url)
        for block in re.findall(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', page or "", re.S):
            if "ItemList" not in block:
                continue
            try:
                elems = json.loads(block).get("itemListElement") or []
            except Exception:
                continue
            for wrap in elems:
                it = wrap.get("item") if isinstance(wrap, dict) else None
                if not isinstance(it, dict) or not sd.is_http_url(it.get("url")):
                    continue
                out.append(make_item(
                    it.get("name") or "", it["url"], it.get("description") or "", "MCP Market",
                ))
    return out


# ---------------- SITEMAPS E PAGINAS DE DETALHE

def extract_detail(page: str | None, url: str, source: str) -> dict | None:
    info = page_info(page)
    desc = info.get("og:description") or info.get("description") or ""
    if not desc or len(desc) < 20 or "payment_required" in desc.lower():
        return None
    slug = slug_from_url(url)
    name = title_name(info.get("og:title") or info.get("title") or "", source)
    if not name or len(name) < 2:
        name = pretty_name(slug)
    logo = info.get("og:image") or ""
    if not logo:
        img = re.search(r'<img[^>]+src="([^"]*(?:avatars\.githubusercontent|product-media)[^"]+)"', page or "")
        if img:
            logo = html.unescape(img.group(1))
    return make_item(name, url, desc, source, logo=logo, slug=slug)


def collect_sitemap_details(fetch_fn, source: str, urls: list[str], max_urls: int,
                            workers: int = 10, verbose: bool = False) -> list[dict]:
    seen = set()
    targets = []
    for u in urls:
        u = u.split("?", 1)[0]
        if u in seen or not u.startswith("https://"):
            continue
        seen.add(u)
        targets.append(u)
        if len(targets) >= max_urls:
            break
    out: list[dict] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(fetch_fn, u): u for u in targets}
        done = 0
        for fut in as_completed(futures):
            done += 1
            if verbose and done % 200 == 0:
                print("  %s: %d/%d" % (source, done, len(targets)), flush=True)
            try:
                item = extract_detail(fut.result(), futures[fut], source)
                if item:
                    out.append(item)
            except Exception:
                pass
    return out


def collect_skills_sh(fetch_fn=fetch, max_urls: int = 400, workers: int = 10) -> list[dict]:
    urls = []
    for i in (1, 2):
        urls += locs(fetch_fn("https://www.skills.sh/sitemap-skills-%d.xml" % i))
    urls = [u for u in urls if len(u.rstrip("/").split("/")) == 6 and "/skills/" not in u]
    return collect_sitemap_details(fetch_fn, "Skills.sh", urls, max_urls, workers)


def collect_agensi(fetch_fn=fetch, max_urls: int = 300, workers: int = 10) -> list[dict]:
    urls = [u for u in locs(fetch_fn("https://www.agensi.io/sitemap-skills-1.xml"))
            if re.match(r"^https://www\.agensi\.io/skills/[a-z0-9][a-z0-9-]+$", u)
            and slug_from_url(u) not in BAD_SLUGS]
    return collect_sitemap_details(fetch_fn, "Agensi", urls, max_urls, workers)


def collect_agenticskills(fetch_fn=fetch, max_urls: int = 250, workers: int = 10) -> list[dict]:
    page = fetch_fn("https://agenticskills.io/skills") or ""
    urls = ["https://agenticskills.io" + p for p in
            dict.fromkeys(re.findall(r'href="(/skills/[a-z0-9][a-z0-9-]*)"', page))]
    return collect_sitemap_details(fetch_fn, "AgenticSkills", urls, max_urls, workers)


def collect_aiskills(fetch_fn=fetch, max_urls: int = 100, workers: int = 10) -> list[dict]:
    urls = [u for u in locs(fetch_fn("https://www.aiskills.one/sitemap.xml")) if "/skill/" in u]
    return collect_sitemap_details(fetch_fn, "AI Skills", urls, max_urls, workers)


def collect_skillhub(fetch_fn=fetch, max_urls: int = 300, workers: int = 10) -> list[dict]:
    urls = [u for u in locs(fetch_fn("https://www.skillhub.club/sitemap.xml"))
            if re.match(r"^https://www\.skillhub\.club/skills/[a-z0-9][a-z0-9-]*$", u)]
    return collect_sitemap_details(fetch_fn, "SkillHub", urls, max_urls, workers)


def collect_skillsplayground(fetch_fn=fetch, max_urls: int = 300, workers: int = 10) -> list[dict]:
    urls = []
    for i in (1, 2, 3):
        urls += locs(fetch_fn("https://skillsplayground.com/sitemaps/skills/%d.xml" % i))
    return collect_sitemap_details(fetch_fn, "Skills Playground", urls, max_urls, workers)


def collect_skillsets(fetch_fn=fetch, max_urls: int = 120, workers: int = 10) -> list[dict]:
    urls = []
    for path in ("/skills", "/skills/topic/code-authoring/", "/skills/topic/agent-operations/",
                 "/skills/topic/design-ui/", "/skills/topic/security/", "/skills/topic/testing/"):
        page = fetch_fn("https://skill-sets.md" + path) or ""
        urls += ["https://skill-sets.md" + p for p in
                 re.findall(r'href="(/skills/[^"#?]+/)"', page) if p.count("/") >= 5]
    return collect_sitemap_details(fetch_fn, "Skill Sets", urls, max_urls, workers)


def collect_agentskillshub(fetch_fn=fetch, max_urls: int = 120, workers: int = 10) -> list[dict]:
    urls = []
    for owner in ("anthropics/skills", "vercel-labs/skills", "openai/skills", "cloudflare/skills"):
        page = fetch_fn("https://agentskillshub.top/skill/%s/" % owner) or ""
        urls += ["https://agentskillshub.top" + p for p in
                 dict.fromkeys(re.findall(r'href="(/skill/%s/[^"#?]+/)"' % owner, page))]
    return collect_sitemap_details(fetch_fn, "Agent Skills Hub", urls, max_urls, workers)


def collect_lobehub(fetch_fn=fetch, max_urls: int = 250) -> list[dict]:
    urls = [u for u in locs(fetch_fn("https://lobehub.com/sitemap/skills.xml")) if "/skills/" in u]
    out = []
    for u in urls[:max_urls]:
        slug = slug_from_url(u)
        if slug:
            out.append(make_item(pretty_name(slug), u, "", "LobeHub", slug=slug))
    return out


# ---------------- DEDUPLICACAO E EQUILIBRIO

SLUG_PREFIXES = ("openclawskills", "skillsengineering", "anthropicskills", "official", "skills")
URL_PRIORITY = {
    "Anthropic Skills": 10,
    "SkillMD": 9,
    "Skills.sh": 8,
    "Awesome Agent Skills": 7,
    "ClawHub": 7,
    "SkillsMP": 6,
    "LobeHub": 2,
}


def canon_key(it: dict) -> str:
    slug = re.sub(r"[^a-z0-9]+", "", str(it.get("slug") or "").lower())
    name = re.sub(r"[^a-z0-9]+", "", str(it.get("name") or "").lower())
    for prefix in SLUG_PREFIXES:
        if slug.startswith(prefix) and len(slug) - len(prefix) >= 4:
            slug = slug[len(prefix):]
            break
    return slug if len(slug) >= 3 and slug not in BAD_SLUGS else name


def canonical_url(url: str) -> str:
    try:
        p = urllib.parse.urlsplit(str(url or "").strip())
        return (p.scheme.lower() + "://" + p.netloc.lower() + p.path.rstrip("/")).lower()
    except ValueError:
        return str(url or "").strip().lower()


def url_priority(source: str) -> int:
    return URL_PRIORITY.get(str(source or ""), 5)


def logo_score(logo: str) -> int:
    if not logo:
        return 0
    if "favicon" in logo.lower():
        return 1
    if "avatars.githubusercontent" in logo or "github.com/" in logo:
        return 3
    return 2


def dedup_and_balance(buckets: dict[str, list[dict]], limit: int) -> tuple[list[dict], dict]:
    seen: dict[str, dict] = {}
    by_url: dict[str, str] = {}
    by_name_owner: dict[tuple[str, str], str] = {}
    for source, items in buckets.items():
        for it in items:
            url = str(it.get("url") or "")
            if not sd.is_http_url(url):
                continue
            key = canon_key(it)
            if not key or key in BAD_SLUGS:
                continue
            src = it.get("source") or source
            norm_name = re.sub(r"[^a-z0-9]+", "", str(it.get("name") or "").lower())
            norm_owner = re.sub(r"[^a-z0-9]+", "", str(it.get("owner") or "").lower())
            cur_key = by_url.get(canonical_url(url)) or (
                by_name_owner.get((norm_name, norm_owner)) if norm_owner and len(norm_name) >= 4 else None
            ) or key
            cur = seen.get(cur_key)
            if cur is None:
                copy = dict(it)
                copy["sources"] = [src]
                copy["_prio"] = url_priority(src)
                seen[cur_key] = copy
                by_url[canonical_url(url)] = cur_key
                if norm_owner and len(norm_name) >= 4:
                    by_name_owner[(norm_name, norm_owner)] = cur_key
                continue
            if src not in cur["sources"]:
                cur["sources"].append(src)
            if len(sd.clean_description(it.get("description"))) > len(sd.clean_description(cur.get("description"))):
                cur["description"] = it.get("description") or ""
            if logo_score(it.get("logo", "")) > logo_score(cur.get("logo", "")):
                cur["logo"] = it.get("logo", "")
            new_prio = url_priority(src)
            if new_prio > cur.get("_prio", 0):
                cur["url"] = url
                cur["_prio"] = new_prio
                by_url[canonical_url(url)] = cur_key

    for it in seen.values():
        it.pop("_prio", None)
    by_src: dict[str, list[dict]] = {}
    for it in seen.values():
        by_src.setdefault(it["sources"][0], []).append(it)
    balanced: list[dict] = []
    keys = sorted(by_src)
    idx = 0
    while len(balanced) < min(limit, len(seen)):
        added = False
        for k in keys:
            if idx < len(by_src[k]):
                balanced.append(by_src[k][idx])
                added = True
                if len(balanced) >= limit:
                    break
        if not added:
            break
        idx += 1
    return balanced, {k: len(v) for k, v in by_src.items()}


def restore_blocked_sources(buckets: dict[str, list[dict]], previous: dict, notes: dict[str, str]) -> None:
    """Recupera itens de fontes que falharam nesta execucao a partir do catalogo anterior."""
    for old in (previous or {}).get("items") or []:
        if not isinstance(old, dict):
            continue
        srcs = [s.strip() for s in str(old.get("sources") or "").split(",") if s.strip()]
        primary = srcs[0] if srcs else ""
        if primary and not buckets.get(primary):
            copy = dict(old)
            copy["source"] = primary
            copy.pop("sources", None)
            buckets.setdefault(primary, []).append(copy)
            notes[primary] = "itens preservados do catalogo anterior (acesso temporariamente bloqueado)"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=MAX_ITEMS)
    ap.add_argument("--detail-limit", type=int, default=250)
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--translate", type=int, default=1)
    ap.add_argument("--max-translate", type=int, default=1200)
    args = ap.parse_args()
    t = time.perf_counter()
    dl = args.detail_limit
    w = args.workers
    jobs = (
        ("SkillMD", lambda: collect_skillmd()),
        ("ClawHub", lambda: collect_clawhub()),
        ("FindSkills", lambda: collect_findskills()),
        ("SkillsMP", lambda: collect_skillsmp(pages=3)),
        ("Awesome Agent Skills", lambda: collect_voltagent()),
        ("Anthropic Skills", lambda: collect_anthropic_github()),
        ("Awesome Copilot", lambda: collect_awesome_copilot(max_skills=80, workers=w)),
        ("MCP Market", lambda: collect_mcpmarket()),
        ("Skill Sets", lambda: collect_skillsets(max_urls=dl, workers=w)),
        ("Agent Skills Hub", lambda: collect_agentskillshub(max_urls=dl, workers=w)),
        ("Skills.sh", lambda: collect_skills_sh(max_urls=dl, workers=w)),
        ("Agensi", lambda: collect_agensi(max_urls=dl, workers=w)),
        ("AgenticSkills", lambda: collect_agenticskills(max_urls=dl, workers=w)),
        ("AI Skills", lambda: collect_aiskills(max_urls=dl, workers=w)),
        ("SkillHub", lambda: collect_skillhub(max_urls=dl, workers=w)),
        ("Skills Playground", lambda: collect_skillsplayground(max_urls=dl, workers=w)),
        ("LobeHub", lambda: collect_lobehub(max_urls=dl)),
    )
    buckets: dict[str, list[dict]] = {}
    notes: dict[str, str] = {}
    for name, fn in jobs:
        try:
            items = fn()
            buckets[name] = items
            print("%-22s %d itens" % (name, len(items)), flush=True)
        except Exception as e:
            buckets[name] = []
            notes[name] = "indisponivel (%s)" % type(e).__name__
            print("%-22s erro %s" % (name, type(e).__name__), flush=True)

    # Preserva itens de fontes temporariamente bloqueadas (429/403) do catalogo anterior.
    if OUT.is_file():
        try:
            restore_blocked_sources(buckets, json.loads(OUT.read_text(encoding="utf-8")), notes)
        except Exception:
            pass

    items, per_src = dedup_and_balance(buckets, args.limit)
    for it in items:
        it["sources"] = ", ".join(it["sources"])
    if args.translate:
        stats = sd.enrich_items(items, fetch, workers=w, verbose=True, max_translate=args.max_translate)
        print("Descricoes em portugues: %d reais, %d fallback" % (
            stats["real_total"], stats["fallback_total"]), flush=True)
    else:
        for it in items:
            src = it["sources"].split(", ")[0]
            it["description"] = sd.fallback_description(it["name"], it["url"])
            it["logo"] = sd.source_logo(src, it.get("owner", ""), it.get("logo", ""))
    for it in items:
        it.pop("source", None)
        it.pop("owner", None)
        if not it.get("category"):
            it.pop("category", None)
    notes.setdefault("Claude Skills", "skills oficiais cobertas pelo repositorio Anthropic Skills")
    notes.setdefault("Smithery", "diretorio de skills sem pagina publica; itens indexados por FindSkills")
    notes.setdefault("Claude Plugins", "acesso automatizado bloqueado (HTTP 402)")
    data = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sources": sorted({s for it in items for s in it["sources"].split(", ")}),
        "source_notes": notes,
        "total": len(items),
        "items": items,
    }
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("TOTAL UNICOS:", len(items), "| por fonte:", per_src, "| %.1fs" % (time.perf_counter() - t))
    print("arquivo:", OUT, "%.2f MB" % (OUT.stat().st_size / 1024 / 1024))


if __name__ == "__main__":
    main()
