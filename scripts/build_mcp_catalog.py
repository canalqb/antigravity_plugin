"""Coleta MCPs dos diretorios publicos e gera mcps_catalog.json sem duplicatas.

Fontes: mcp.so, PulseMCP, MCPMarket, LobeHub e Glama.
Uso: python scripts/build_mcp_catalog.py [--limit 10000] [--enrich 0]
"""
from __future__ import annotations

import argparse
import html
import json
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

try:
    from . import mcp_descriptions  # quando importado como pacote
except ImportError:
    import mcp_descriptions  # execucao direta: python scripts/build_mcp_catalog.py

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "src" / "antigravity_plugin" / "mcps_catalog.json"
MAX_ITEMS = 10000

HDRS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def fetch(url: str, timeout: int = 18) -> str | None:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=HDRS), timeout=timeout) as r:
            return r.read(4 * 1024 * 1024).decode("utf-8", "replace")
    except Exception:
        return None


def locs(xml: str) -> list[str]:
    return [html.unescape(x) for x in re.findall(r"<loc>(.*?)</loc>", xml or "")]


def slug_from_url(url: str) -> str:
    path = url.split("?", 1)[0].rstrip("/").split("/")
    return path[-1] if path else ""


def pretty_name(slug: str) -> str:
    s = re.sub(r"[-_]+", " ", slug).strip()
    s = re.sub(r"\s+", " ", s)
    return s[:80] if s else slug[:80]


def collect_mcp_so(max_pages: int = 20) -> list[dict]:
    items: list[dict] = []
    idx = fetch("https://mcp.so/sitemap.xml") or ""
    for loc in locs(idx):
        if "section=clients" in loc:
            for u in locs(fetch(loc.replace("&amp;", "&")) or ""):
                slug = slug_from_url(u)
                if slug:
                    items.append({"name": pretty_name(slug), "url": u, "kind": "Cliente", "source": "mcp.so"})
    # sitemap de servidores paginado
    for page in range(1, max_pages + 1):
        xml = fetch("https://mcp.so/sitemap.xml?section=servers&page=%d" % page)
        if not xml:
            break
        found = [u for u in locs(xml) if "/servers/" in u]
        for u in found:
            slug = slug_from_url(u)
            if slug:
                items.append({"name": pretty_name(slug), "url": u, "kind": "Servidor", "source": "mcp.so"})
        if not found:
            break
    return items


def collect_pulsemcp() -> list[dict]:
    items: list[dict] = []
    xml = fetch("https://www.pulsemcp.com/sitemap.xml") or ""
    seen = set()
    for u in locs(xml):
        m = re.match(r"^https://www\.pulsemcp\.com/(servers|clients)/([a-zA-Z0-9._\-]+)$", u)
        if not m:
            continue
        kind = "Cliente" if m.group(1) == "clients" else "Servidor"
        slug = m.group(2)
        if u in seen:
            continue
        seen.add(u)
        items.append({"name": pretty_name(slug), "url": u, "kind": kind, "source": "PulseMCP"})
    return items


def collect_mcpmarket(max_files: int = 16) -> list[dict]:
    items: list[dict] = []
    idx = fetch("https://mcpmarket.com/sitemap.xml") or ""
    files = [u for u in locs(idx) if "/sitemap/tools-" in u][:max_files]
    for url in files:
        for u in locs(fetch(url) or ""):
            if "/server/" in u:
                slug = slug_from_url(u)
                if slug:
                    items.append({"name": pretty_name(slug), "url": u, "kind": "Servidor", "source": "MCPMarket"})
    return items


def collect_glama(max_pages: int = 12) -> list[dict]:
    items: list[dict] = []
    idx = fetch("https://glama.ai/sitemap.xml") or ""
    for u in locs(idx):
        if "/mcp/clients.xml" in u:
            for cli in locs(fetch(u) or ""):
                slug = slug_from_url(cli)
                if slug:
                    items.append({"name": pretty_name(slug), "url": cli, "kind": "Cliente", "source": "Glama"})
    for page in range(1, max_pages + 1):
        xml = fetch("https://glama.ai/sitemaps/mcp-servers/%d.xml" % page)
        if not xml:
            break
        found = [u for u in locs(xml) if "/mcp/servers/" in u]
        for u in found:
            slug = slug_from_url(u)
            if slug:
                items.append({"name": pretty_name(slug[:60]), "url": u, "kind": "Servidor", "source": "Glama"})
        if not found:
            break
    return items


def collect_lobehub(max_urls: int = 10000) -> tuple[list[dict], str]:
    """Sitemap publico de MCPs do LobeHub (o endpoint /mcp exige HTTP 402)."""
    xml = fetch("https://lobehub.com/sitemap/mcp.xml", timeout=30)
    if not xml:
        return [], "indisponivel (HTTP 402/403)"
    urls = [u for u in locs(xml) if "/mcp/" in u][:max_urls]
    out = []
    for u in urls:
        slug = slug_from_url(u)
        if slug:
            out.append({"name": pretty_name(slug), "url": u, "kind": "Servidor", "source": "LobeHub"})
    return out, ("ok" if out else "sem entradas MCP no sitemap publico")


def dedup_and_balance(buckets: dict[str, list[dict]], limit: int) -> tuple[list[dict], dict]:
    seen: dict[str, dict] = {}
    for source, items in buckets.items():
        for it in items:
            key = (re.sub(r"[^a-z0-9]+", "", it["name"].lower()), it["kind"])
            if not key[0]:
                continue
            cur = seen.get(key)
            if cur:
                if source not in cur["sources"]:
                    cur["sources"].append(source)
            else:
                it["sources"] = [source]
                seen[key] = it
    all_items = list(seen.values())
    # round-robin por fonte para equilibrar o catalogo
    by_src: dict[str, list[dict]] = {}
    for it in all_items:
        by_src.setdefault(it["sources"][0], []).append(it)
    balanced: list[dict] = []
    keys = sorted(by_src)
    idx = 0
    while len(balanced) < min(limit, len(all_items)):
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=MAX_ITEMS)
    ap.add_argument("--enrich", type=int, default=1, help="1=busca descricoes reais nas paginas, 0=so fallback")
    ap.add_argument("--workers", type=int, default=12)
    args = ap.parse_args()
    t = time.perf_counter()
    buckets = {}
    notes = {}
    for name, fn in (("mcp.so", collect_mcp_so), ("PulseMCP", collect_pulsemcp),
                     ("MCPMarket", collect_mcpmarket), ("Glama", collect_glama)):
        try:
            buckets[name] = fn()
            print("%-12s %d itens" % (name, len(buckets[name])), flush=True)
        except Exception as e:
            buckets[name] = []
            notes[name] = type(e).__name__
    lobe, status = collect_lobehub()
    buckets["LobeHub"] = lobe
    notes["LobeHub"] = status
    print("LobeHub     %d itens (%s)" % (len(lobe), status), flush=True)

    items, per_src = dedup_and_balance(buckets, args.limit)
    for it in items:
        srcs = ", ".join(it["sources"])
        it.pop("source")
        it.pop("sources")
        it["sources"] = srcs
    if args.enrich:
        stats = mcp_descriptions.enrich_items(items, fetch, workers=args.workers)
        print("Descricoes reais: %d/%d itens (%d fallback)" % (
            stats["real_total"], len(items), stats["fallback_total"]), flush=True)
    else:
        for it in items:
            it["description"] = mcp_descriptions.fallback_description(it["name"], it["kind"], it["url"])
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
