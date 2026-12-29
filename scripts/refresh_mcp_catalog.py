"""Atualiza mcps_catalog.json preservando fontes temporariamente indisponiveis.

Uso:
  python scripts/refresh_mcp_catalog.py --stage collect --limit 10000
  python scripts/refresh_mcp_catalog.py --stage enrich --batch 2000   (repetir ate cache completo)
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import build_mcp_catalog as bmc
import mcp_descriptions as md

PREVIOUS = Path(__file__).resolve().parent / ".mcp_catalog_previous.json"


def _dedup_balance(items: list[dict], limit: int) -> tuple[list[dict], dict]:
    buckets = {}
    for it in items:
        buckets.setdefault(it["sources"][0], []).append(it)
    keys = sorted(buckets)
    out: list[dict] = []
    idx = 0
    while len(out) < min(limit, len(items)):
        added = False
        for k in keys:
            if idx < len(buckets[k]):
                out.append(buckets[k][idx])
                added = True
                if len(out) >= limit:
                    break
        if not added:
            break
        idx += 1
    return out, {k: len(v) for k, v in buckets.items()}


def stage_collect(limit: int) -> None:
    """Reconstrói o catalogo a partir dos sitemaps + itens MCPMarket ja conhecidos."""
    previous: list[dict] = []
    if bmc.OUT.is_file():
        old = json.loads(bmc.OUT.read_text(encoding="utf-8"))
        previous = old.get("items") or []
        PREVIOUS.write_text(json.dumps({"items": previous}, ensure_ascii=False), encoding="utf-8")
    elif PREVIOUS.is_file():
        previous = json.loads(PREVIOUS.read_text(encoding="utf-8")).get("items") or []

    buckets = {}
    notes = {}
    for name, fn in (("mcp.so", bmc.collect_mcp_so), ("PulseMCP", bmc.collect_pulsemcp),
                     ("MCPMarket", bmc.collect_mcpmarket), ("Glama", bmc.collect_glama)):
        try:
            buckets[name] = fn()
            print("%-12s %d itens" % (name, len(buckets[name])), flush=True)
        except Exception as exc:
            buckets[name] = []
            notes[name] = type(exc).__name__
    if not buckets.get("MCPMarket") and previous:
        # MCPMarket bloqueia o sitemap temporariamente: preserva entradas ja catalogadas
        buckets["MCPMarket"] = [
            {"name": it["name"], "url": it["url"], "kind": it["kind"], "source": "MCPMarket"}
            for it in previous if "MCPMarket" in it.get("sources", "")
        ]
        notes["MCPMarket"] = "sitemap indisponivel; itens preservados do catalogo anterior"
        print("MCPMarket    %d itens preservados do catalogo anterior" % len(buckets["MCPMarket"]), flush=True)
    lobe, lobe_status = bmc.collect_lobehub()
    buckets["LobeHub"] = lobe
    notes["LobeHub"] = lobe_status
    print("LobeHub      %d itens (%s)" % (len(lobe), lobe_status), flush=True)

    items, _ = bmc.dedup_and_balance(buckets, limit)
    for it in items:
        srcs = ", ".join(it["sources"])
        it.pop("source", None)
        it.pop("sources", None)
        it["sources"] = srcs
    data = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sources": sorted({s for it in items for s in it["sources"].split(", ")}),
        "source_notes": notes,
        "total": len(items),
        "items": items,
    }
    _write(data)
    print("coletados:", len(items), "fontes:", data["sources"], flush=True)


def stage_enrich(batch: int, workers: int, max_translate: int = 300) -> None:
    data = json.loads(bmc.OUT.read_text(encoding="utf-8"))
    items = data.get("items") or []
    cache = md.load_cache(md.cache_file())
    todo = [it for it in items if it["url"] not in cache][:batch]
    print("cache: %d/%d | lote: %d itens" % (len(cache), len(items), len(todo)), flush=True)
    if todo:
        md.enrich_items(todo, bmc.fetch, workers=workers, verbose=True)
        cache = md.load_cache(md.cache_file())
    real = 0
    for it in items:
        desc = cache.get(it["url"], "")
        if desc:
            it["description"] = desc
            real += 1
        else:
            it["description"] = md.fallback_description(it["name"], it["kind"], it["url"])
        it["logo"] = md.item_logo(it["url"], it.get("sources", ""), it.get("logo", ""))
        it["rating"] = md.descriptive_rating(it, bool(desc))
    trans = md.translate_items(items, bmc.fetch, max_translate=max_translate, workers=workers)
    for it in items:
        it["rating"] = md.descriptive_rating(it, bool(cache.get(it["url"])))
    data["generated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    data["real_descriptions"] = real
    data["fallback_descriptions"] = len(items) - real
    _write(data)
    print("catalogo gravado: %d itens | descricoes reais: %d | fallback: %d | traduzidas agora: %d | fallback pt: %d" % (
        len(items), real, len(items) - real, trans["translated"], trans["fallback"]), flush=True)


def _write(data: dict) -> None:
    tmp = bmc.OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(bmc.OUT)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", choices=("collect", "enrich"), required=True)
    ap.add_argument("--limit", type=int, default=bmc.MAX_ITEMS)
    ap.add_argument("--batch", type=int, default=2000)
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--max-translate", type=int, default=300)
    args = ap.parse_args()
    if args.stage == "collect":
        stage_collect(args.limit)
    else:
        stage_enrich(args.batch, args.workers, max_translate=args.max_translate)


if __name__ == "__main__":
    main()
