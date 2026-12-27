"""Importa catalogos publicos de provedores/modelos para o banco do plugin, sem duplicar.

Fontes: endpoints /v1/models publicos, mnfst/awesome-free-llm-apis,
OpenGPU Radar (free-offerings.json), freeinference.dev, freeaibase.com,
freellm.today, craftisle.com e fal.ai.

Uso:
  python scripts/import_public_catalogs.py            # dry-run (relatorio)
  python scripts/import_public_catalogs.py --apply    # grava no banco com backup
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import sqlite3
import sys
import urllib.request
from collections import defaultdict
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from antigravity_plugin import db, paths  # noqa: E402

RAW = Path(os.environ.get("CATALOG_RAW_DIR", r"C:\Users\Qb\AppData\Local\Temp\opencode\recon_raw"))

# Sinonimos -> ids ja existentes no banco (42 provedores)
ALIASES = {
    "nvidia nim": "nvidia", "nvidia": "nvidia", "nvidia nims": "nvidia",
    "google ai studio": "google", "google gemini": "google", "gemini": "google", "google": "google",
    "openrouter": "openrouter", "groq": "groq", "sambanova": "sambanova", "sambanova systems": "sambanova",
    "cloudflare workers ai": "cloudflare", "cloudflare": "cloudflare",
    "cerebras": "cerebras", "hugging face": "huggingface", "huggingface": "huggingface",
    "together ai": "together", "together": "together", "fireworks ai": "fireworks", "fireworks": "fireworks",
    "deepinfra": "deepinfra", "siliconflow": "siliconflow", "novita ai": "novita", "novita": "novita",
    "nebius ai studio": "nebius", "nebius": "nebius", "hyperbolic": "hyperbolic",
    "replicate": "replicate", "fal.ai": "fal", "fal": "fal", "mistral ai": "mistral", "mistral": "mistral",
    "cohere": "cohere", "github models": "github", "kilo code": "kilo", "kilo gateway": "kilo",
    "llm7.io": "llm7", "llm7": "llm7", "ovhcloud ai endpoints": "ovhcloud", "ovhcloud": "ovhcloud",
    "z ai (zhipu ai)": "zai", "z.ai": "zai", "zhipu": "zai", "aion labs": "aionlabs",
    "deepseek": "deepseek", "openai": "openai", "anthropic": "anthropic", "xai": "xai", "x-ai": "xai",
    "chutes": "chutes", "chutes.ai": "chutes", "friendli": "friendli", "friendliai": "friendli",
    "tokenrouter": "tokenrouter", "vercel": "vercel", "vercel ai gateway": "vercel",
    "aimlapi": "aimlapi", "ai/ml api": "aimlapi", "ai/ml api (aimlapi)": "aimlapi",
    "modelscope": "modelscope", "ollama": "ollama", "portkey": "portkey", "requesty": "requesty",
    "litellm": "litellm", "lepton": "lepton", "infermatic": "infermatic", "hetzner": "hetzner",
    "tryflama": "tryflama", "axforge": "axforge", "clōd": "clod", "clod": "clod",
    "gonka broker": "gonka-broker", "inpherio": "inpherio", "runcrate": "runcrate", "vaaya": "vaaya",
    "apinex": "apinex", "nvidia nim / build.nvidia.com": "nvidia",
}

_ENDPOINT_FILES = {
    "openrouter": "openrouter.json",
    "nvidia": "nvidia-nim.json",
    "sambanova": "sambanova.json",
    "huggingface": "huggingface.json",
    "deepinfra": "deepinfra.json",
    "novita": "novita-ai.json",
    "fal": "fal-ai-all.json",
}

if not (RAW / "fal-ai-all.json").is_file():
    _ENDPOINT_FILES["fal"] = "fal-ai.json"

_ENDPOINT_URLS = {
    "openrouter": "https://openrouter.ai/api/v1",
    "nvidia": "https://integrate.api.nvidia.com/v1",
    "sambanova": "https://api.sambanova.ai/v1",
    "huggingface": "https://router.huggingface.co/v1",
    "deepinfra": "https://api.deepinfra.com/v1/openai",
    "novita": "https://api.novita.ai/v3/openai",
    "fal": "https://fal.ai/api",
}


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")
    return s or "custom"


_BAD_PROVIDER_WORDS = (
    "re-checked", "last checked", "answering", "free tier", "rate-limited", "rate limited",
    "trial credits", "trial-credits", "promo", "limited time", "no card", "credit card",
    "permanent", "verified", "answer", "free-", "openai-compatible",
)


def clean_provider_name(name: str) -> str:
    """Remove badges e texto de limites que some junto ao nome em tabelas HTML."""
    s = re.sub(r"\s+", " ", (name or "").strip())
    cut = re.split(r"(?i)(re-checked|last checked|answering|free tier|rate-limited|rate limited|"
                   r"trial credits|promo|limited time|no card|credit card)", s)[0].strip()
    low = cut.lower()
    if not cut or any(w in low for w in _BAD_PROVIDER_WORDS):
        return ""
    # textos como 'GGroq' ou 'OOpenRouter' vem de badges colados ao nome
    for known in sorted(ALIASES, key=len, reverse=True):
        if len(known) >= 4 and (known in low or low.lstrip("g") == known):
            return known
    return cut


def provider_id(name: str) -> str:
    key = re.sub(r"\s+", " ", clean_provider_name(name).lower())
    return ALIASES.get(key) or slug(key)


def load_json(name: str):
    p = RAW / name
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


class TableParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables, self.cur_table, self.cur_row, self.cur_cell = [], None, None, None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.cur_table = []
        elif tag == "tr" and self.cur_table is not None:
            self.cur_row = []
        elif tag in ("td", "th") and self.cur_row is not None:
            self.cur_cell = []

    def handle_data(self, data):
        if self.cur_cell is not None:
            self.cur_cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cur_cell is not None:
            self.cur_row.append(re.sub(r"\s+", " ", html.unescape("".join(self.cur_cell))).strip())
            self.cur_cell = None
        elif tag == "tr" and self.cur_row is not None:
            if self.cur_row:
                self.cur_table.append(self.cur_row)
            self.cur_row = None
        elif tag == "table" and self.cur_table is not None:
            self.tables.append(self.cur_table)
            self.cur_table = None


def html_tables(path: Path) -> list[list[list[str]]]:
    if not path.is_file():
        return []
    p = TableParser()
    p.feed(path.read_text(encoding="utf-8", errors="replace"))
    return p.tables


def split_models(cell: str) -> list[str]:
    """Extrai IDs de modelos de uma celula 'Top Models' (com '(+N more)')."""
    out = []
    cell = re.sub(r"\(\+\d+ more\)", "", cell or "")
    for part in re.split(r",|;|\s+/\s+|\n", cell):
        tok = part.strip().strip("`\"'")
        if tok and not tok.lower().startswith(("varies", "none", "-")) and len(tok) < 120:
            out.append(tok)
    return out


def collect() -> tuple[dict[str, dict], dict[tuple[str, str], dict]]:
    provs: dict[str, dict] = {}
    models: dict[tuple[str, str], dict] = {}

    def add_prov(name: str, base_url: str = "", source: str = ""):
        cleaned = clean_provider_name(name)
        pid = provider_id(name)
        if not pid or not cleaned:
            return ""
        cur = provs.setdefault(pid, {"id": pid, "name": cleaned, "base_url": "", "sources": set()})
        if base_url and not cur["base_url"]:
            cur["base_url"] = base_url
        if source:
            cur["sources"].add(source)
        return pid

    def add_model(pid: str, ext: str, **meta):
        ext = (ext or "").strip()
        if not pid or not ext or len(ext) > 200:
            return
        key = (pid, ext.lower())
        cur = models.setdefault(key, {"provider_id": pid, "external_model_id": ext, "sources": set()})
        for k, v in meta.items():
            if v is not None and k not in cur:
                cur[k] = v
        if meta.get("source"):
            cur["sources"].add(meta["source"])

    # 1) Endpoints /v1/models publicos
    for pid, fname in _ENDPOINT_FILES.items():
        d = load_json(fname)
        if not d:
            continue
        add_prov(pid, _ENDPOINT_URLS.get(pid, ""), "endpoint")
        if pid == "fal":
            items = d.get("items") or []
            for m in items:
                ext = m.get("id")
                disc = m.get("discovery") or {}
                tasks = disc.get("tasks") or []
                caps = ["media"] + ["task:" + t for t in tasks]
                add_model(pid, ext, display_name=ext, capabilities=caps,
                          pricing_metadata={"family": disc.get("family"), "lab": disc.get("lab")},
                          source_metadata={"source": "fal.ai", "tasks": tasks}, source="fal.ai")
            continue
        arr = d.get("data") if isinstance(d, dict) else (d if isinstance(d, list) else [])
        for m in arr:
            if not isinstance(m, dict):
                continue
            ext = m.get("id")
            if not ext:
                continue
            caps = []
            arch = m.get("architecture") or {}
            if isinstance(arch, dict):
                for mod in (arch.get("input_modalities") or []):
                    if mod in ("text", "image", "audio", "video"):
                        caps.append(mod)
            if m.get("reasoning") or (m.get("supported_parameters") and "reasoning_effort" in m.get("supported_parameters")):
                caps.append("reasoning")
            ctx = m.get("context_length") or m.get("context_window") or m.get("max_context_length")
            out_lim = m.get("max_completion_tokens") or m.get("output_limit")
            pricing = m.get("pricing") or {}
            if not isinstance(pricing, dict):
                pricing = {}
            add_model(pid, ext, display_name=m.get("name") or ext,
                      description=str(m.get("description") or "")[:240],
                      capabilities=caps or None,
                      context_window=int(ctx) if isinstance(ctx, (int, float)) and 0 < ctx < 10_000_000 else None,
                      output_limit=int(out_lim) if isinstance(out_lim, (int, float)) and 0 < out_lim < 10_000_000 else None,
                      pricing_metadata=pricing if pricing else None,
                      source_metadata={"source": pid}, source=pid)

    # 2) mnfst/awesome-free-llm-apis README (Base URL + tabelas de modelos)
    readme = RAW / "mnfst-readme.md"
    if readme.is_file():
        cur_prov = ""
        cur_url = ""
        for line in readme.read_text(encoding="utf-8", errors="replace").splitlines():
            h = re.match(r"^###\s+\[([^\]]+)\]", line)
            if h:
                cur_prov, cur_url = h.group(1), ""
                add_prov(cur_prov, source="mnfst")
                continue
            u = re.search(r"`?(https?://[^\s`\)]+/v1)`?", line)
            if u and cur_prov:
                cur_url = u.group(1)
                add_prov(cur_prov, cur_url, "mnfst")
            if line.startswith("|") and cur_prov:
                cols = [c.strip() for c in line.strip("|").split("|")]
                if len(cols) >= 2 and cols[0] and not cols[0].startswith(("---", "Model", "Provider")):
                    ext = cols[0].strip("`")
                    if re.match(r"^[A-Za-z0-9_./:+\-]+$", ext):
                        ctx = None
                        mctx = re.search(r"(\d[\d,.]*)\s*[kKmM]?", cols[1] if len(cols) > 1 else "")
                        if mctx:
                            val = float(mctx.group(1).replace(",", ""))
                            mult = 1000 if "k" in (cols[1] or "").lower() else (1_000_000 if "m" in (cols[1] or "").lower() else 1)
                            if 1000 <= val * mult < 10_000_000:
                                ctx = int(val * mult)
                        caps = ["vision"] if "vision" in line.lower() else None
                        add_model(provider_id(cur_prov), ext, context_window=ctx,
                                  capabilities=caps, source_metadata={"source": "mnfst", "base_url": cur_url},
                                  source="mnfst")

    # 3) OpenGPU Radar free-offerings.json
    offers = load_json("opengpuradar-offerings.json")
    if isinstance(offers, list):
        for o in offers:
            pid = add_prov(o.get("providerDisplayName") or o.get("canonicalProviderId") or "",
                           source="opengpuradar")
            caps = [k for k, v in (o.get("capabilities") or {}).items() if v]
            add_model(pid, o.get("providerModelId"), display_name=o.get("modelDisplayName"),
                      capabilities=caps, context_window=o.get("contextLimit"),
                      description="%s | %s" % (o.get("freeStatus"), (o.get("rateLimits") or {}).get("documented", "")),
                      source_metadata={"source": "opengpuradar", "api_compatibility": o.get("apiCompatibility"),
                                       "free_status": o.get("freeStatus"), "verified": o.get("verificationStatus")},
                      source="opengpuradar")

    # 4) Tabelas HTML: freeinference.dev, freeaibase.com, freellm.today, craftisle
    html_files = {
        "freeinference.dev": RAW / "freeinference.dev.html",
        "freeaibase.com": RAW / "freeaibase.com.html",
        "freellm.today": RAW / "freellm.today.html",
        "craftisle.com": RAW / "craftisle-directory.json",
    }
    for source, path in html_files.items():
        for table in html_tables(path):
            if len(table) < 2:
                continue
            header = " | ".join(table[0]).lower()
            for row in table[1:]:
                if len(row) < 2:
                    continue
                if "top models" in header:  # freeinference.dev: Provider | Top Models | ...
                    pid = add_prov(row[0], source=source)
                    for ext in split_models(row[1]):
                        add_model(pid, ext, description=("Limits: %s | Context: %s" % (row[2] if len(row) > 2 else "",
                                                                                       row[3] if len(row) > 3 else ""))[:240],
                                  source_metadata={"source": source, "card_required": row[4] if len(row) > 4 else ""},
                                  source=source)
                elif "model" in header:  # freeaibase / freellm
                    ext = row[0].strip()
                    if not ext or not re.match(r"^[A-Za-z0-9_./:+\- ()]+$", ext) or ext.lower() in ("model", "provider"):
                        continue
                    pid = add_prov(row[1], source=source)
                    add_model(pid, ext, source_metadata={"source": source}, source=source)
    return provs, models


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    provs, models = collect()
    conn = sqlite3.connect(str(paths.db_path()))
    conn.row_factory = sqlite3.Row
    existing_provs = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM providers")}
    existing_models = {(r["provider_id"], r["external_model_id"].lower()): dict(r)
                       for r in conn.execute("SELECT provider_id, external_model_id, context_window, capabilities, source_metadata FROM models")}

    new_provs = {k: v for k, v in provs.items() if k not in existing_provs}
    new_models = {k: v for k, v in models.items() if k[0] in existing_provs or k[0] in new_provs}
    new_models = {k: v for k, v in new_models.items() if k not in existing_models}

    # enriquecimento de modelos existentes (so campos vazios)
    enrich = []
    for key, m in models.items():
        cur = existing_models.get(key)
        if not cur:
            continue
        changes = {}
        if not cur.get("context_window") and m.get("context_window"):
            changes["context_window"] = m["context_window"]
        if (not cur.get("capabilities") or cur["capabilities"] == "[]") and m.get("capabilities"):
            changes["capabilities"] = json.dumps(sorted(set(m["capabilities"])), ensure_ascii=False)
        if changes:
            enrich.append((key, changes))

    print("fontes lidas:", sorted({s for p in provs.values() for s in p["sources"]} | {s for m in models.values() for s in m["sources"]}))
    print("provedores existentes:", len(existing_provs), "| novos:", len(new_provs))
    print("modelos existentes:", len(existing_models), "| novos:", len(new_models), "| enriquecimentos:", len(enrich))
    print("novos provedores:", ", ".join(sorted(new_provs))[:400])
    by_prov = defaultdict(int)
    for pid, _ in new_models:
        by_prov[pid] += 1
    print("novos modelos por provedor:", dict(sorted(by_prov.items(), key=lambda x: -x[1])[:20]))

    if not args.apply:
        print("\n[DRY-RUN] nenhuma alteracao gravada. Use --apply para importar.")
        conn.close()
        return

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = str(paths.db_path()) + ".bak-catalog-" + stamp
    shutil.copy2(paths.db_path(), backup)
    now = db.now_iso()
    for pid, p in new_provs.items():
        conn.execute(
            """INSERT OR IGNORE INTO providers
               (id, name, provider_type, base_url, models_url, auth_type, auth_header, auth_prefix,
                api_format, enabled, sync_enabled, builtin, docs_url, notes, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,1,0,0,?,?,?,?)""",
            (pid, p["name"], "cloud", p["base_url"],
             (p["base_url"].rstrip("/") + "/models") if p["base_url"] else "",
             "bearer", "Authorization", "Bearer ", "openai", "",
             "Catalogado de: " + ", ".join(sorted(p["sources"])), now, now),
        )
    added = 0
    for (pid, ext), m in new_models.items():
        mid = db.new_id("mdl")
        try:
            conn.execute(
                """INSERT OR IGNORE INTO models
                   (id, provider_id, external_model_id, display_name, description, capabilities,
                    context_window, output_limit, pricing_metadata, availability_status, source_metadata,
                    first_seen_at, last_seen_at, enabled, tested, show_in_antigravity, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?, 'available', ?, ?, ?, 1, 0, 0, ?, ?)""",
                (mid, pid, ext, str(m.get("display_name") or ext), str(m.get("description") or "")[:240],
                 json.dumps(sorted(set(m.get("capabilities") or [])), ensure_ascii=False),
                 m.get("context_window"), m.get("output_limit"),
                 json.dumps(m.get("pricing_metadata") or {}, ensure_ascii=False),
                 json.dumps({"sources": sorted(m["sources"])}, ensure_ascii=False),
                 now, now, now, now),
            )
            conn.execute(
                """INSERT OR IGNORE INTO model_configurations
                   (id, model_id, invoke_url, model_parameter, timeout, updated_at)
                   VALUES (?,?,?,?,?,?)""",
                (db.new_id("cfg"), mid, "", ext, 1800000, now),
            )
            added += 1
        except sqlite3.IntegrityError:
            pass
    for (pid, ext), changes in enrich:
        sets = ", ".join("%s=?" % k for k in changes)
        conn.execute("UPDATE models SET %s, updated_at=? WHERE provider_id=? AND lower(external_model_id)=?" % sets,
                     [*changes.values(), now, pid, ext.lower()])
    conn.commit()
    conn.close()
    print("backup:", backup)
    print("importados:", added, "modelos;", len(new_provs), "provedores;", len(enrich), "enriquecidos")


if __name__ == "__main__":
    main()
