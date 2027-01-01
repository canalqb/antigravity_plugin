"""Gera a pasta site/ (pagina estatica para Cloudflare Pages) a partir da UI do plugin.

Uso: python scripts/build_site.py
- site/index.html: copia de src/antigravity_plugin/ui.html com os scripts de integracao Google.
- site/assets/tray.ico: icone da marca.
- site/google-config.js: configuracao publica Google (de google_public.json na raiz, se existir;
  nunca contem credenciais privadas).
- site/ads.txt, site/sitemap.xml, site/robots.txt: gerados conforme a configuracao publica.
"""
from __future__ import annotations

import json
import re
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
SITE_URL = "https://antigravity.canalqb.com.br/"


def _load_public_config() -> dict:
    """Le a configuracao publica do site (sem segredos): google_public.json na raiz ou
    o site/google-config.js ja existente (preservado entre builds)."""
    for nome in ("google_public.json",):
        p = ROOT / nome
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict):
                    return data
            except ValueError:
                print("aviso: google_public.json invalido; tentando site/google-config.js")
    cfg_js = SITE / "google-config.js"
    if cfg_js.exists():
        try:
            txt = cfg_js.read_text(encoding="utf-8-sig")
            start = txt.find("{")
            end = txt.rfind("}")
            if start >= 0 and end > start:
                data = json.loads(txt[start:end + 1])
                if isinstance(data, dict):
                    return data
        except ValueError:
            print("aviso: site/google-config.js invalido; usando configuracao vazia")
    return {}


def _build_package_zip() -> None:
    """Gera o pacote baixado pelo bootstrap do instalador no proprio dominio.

    Exclui historico do Git, pasta de segredos, caches e arquivos de ambiente:
    nada privado pode ser publicado junto com o pacote.
    """
    include_dirs = {"install", "src", "assets", "tray", "scripts"}
    include_files = {"VERSION", "wrangler.toml", ".gitignore"}
    skip_dirs = {".git", ".opencode", "nao_enviar_para_github", "node_modules", "__pycache__", "site"}
    skip_suffixes = (".env",)
    with zipfile.ZipFile(SITE / "antigravity_plugin.zip", "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in sorted(ROOT.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(ROOT)
            top = rel.parts[0]
            if top not in include_dirs and rel.as_posix() not in include_files:
                continue
            if any(part in skip_dirs for part in rel.parts):
                continue
            if rel.name.endswith(skip_suffixes):
                continue
            zf.write(path, "antigravity_plugin-main/" + rel.as_posix())


def _export_public_agents_catalog() -> None:
    """Exporta o catalogo publico de agentes de IA para site/agents-catalog.json (sem dados locais)."""
    src_dir = str(ROOT / "src")
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)
    try:
        from antigravity_plugin import editors
        raw_items = list(editors.AI_AGENT_APPS) + list(editors._marketplace_agents())
    except Exception:
        return
    public_items = []
    for a in raw_items:
        if not isinstance(a, dict):
            continue
        public_items.append({
            "id": str(a.get("id") or ""),
            "name": str(a.get("name") or ""),
            "vendor": str(a.get("vendor") or ""),
            "kind": str(a.get("kind") or ""),
            "description": str(a.get("description") or ""),
            "website": str(a.get("website") or ""),
            "logo": str(a.get("logo") or ""),
            "rating": int(a.get("rating") or 3),
            "rating_label": str(a.get("rating_label") or ""),
        })
    (SITE / "agents-catalog.json").write_text(
        json.dumps(public_items, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )


def main() -> int:
    src_ui = ROOT / "src" / "antigravity_plugin" / "ui.html"
    icon = ROOT / "assets" / "tray.ico"
    og_image = ROOT / "assets" / "og-image.jpg"
    if not src_ui.exists():
        raise SystemExit("ui.html nao encontrado: %s" % src_ui)
    if not icon.exists():
        raise SystemExit("assets/tray.ico nao encontrado")
    if not og_image.exists():
        raise SystemExit("assets/og-image.jpg nao encontrado")
    (SITE / "assets").mkdir(parents=True, exist_ok=True)
    ui = src_ui.read_text(encoding="utf-8")
    inject = ('<script src="google-config.js"></script>\n'
              '<script src="google-integration.js"></script>\n')
    if "google-integration.js" not in ui:
        ui = ui.replace('<script>\n"use strict";', inject + '<script>\n"use strict";', 1)
    pub_cfg = _load_public_config()
    # injeta assinaturas/meta tags dos servicos Google publicos no <head>
    ads_meta = ""
    ads = pub_cfg.get("adsense") or {}
    ads_pub_ok = bool(ads.get("ADSENSE_PUBLISHER_ID")) and not re.search(r'ca-pub-0{16}', str(ads["ADSENSE_PUBLISHER_ID"]))
    if ads_pub_ok:
        ads_meta += '  <meta name="google-adsense-account" content="%s">\n' % str(ads["ADSENSE_PUBLISHER_ID"])
        # carregamento estatico do script do AdSense (uma unica vez) + guarda para o google-integration.js nao duplicar
        ads_meta += ('  <script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=%s" crossorigin="anonymous"></script>\n'
                     '  <script>window.__CQB_GOOGLE_LOADED=Object.assign(window.__CQB_GOOGLE_LOADED||{},{adsense:true});</script>\n') % str(ads["ADSENSE_PUBLISHER_ID"])
    sc = pub_cfg.get("search_console") or {}
    if sc.get("GOOGLE_SEARCH_CONSOLE_VERIFICATION"):
        ads_meta += '  <meta name="google-site-verification" content="%s">\n' % sc["GOOGLE_SEARCH_CONSOLE_VERIFICATION"]
    if ads_meta:
        ui = ui.replace("</head>", ads_meta + "</head>", 1)

    (SITE / "index.html").write_text(ui, encoding="utf-8")
    shutil.copyfile(icon, SITE / "assets" / "tray.ico")
    shutil.copyfile(og_image, SITE / "assets" / "og-image.jpg")
    installer = ROOT / "install" / "INSTALADOR.ps1"
    shutil.copyfile(installer, SITE / "INSTALADOR.ps1")
    _export_public_agents_catalog()
    _build_package_zip()
    vf = ROOT / "VERSION"
    if vf.exists():
        shutil.copyfile(vf, SITE / "VERSION")

    (SITE / "google-config.js").write_text(
        "window.CQB_GOOGLE_CONFIG = %s;\n" % json.dumps(pub_cfg, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # ads.txt quando houver AdSense configurado publicamente
    ads = pub_cfg.get("adsense") or {}
    ads_line = ads.get("ADSENSE_ADS_TXT") or ""
    if not ads_line and ads.get("ADSENSE_PUBLISHER_ID"):
        line_parts = str(ads["ADSENSE_PUBLISHER_ID"]).replace("ca-", "")
        ads_line = "google.com, %s, DIRECT, f08c47fec0942fa0" % line_parts
    if ads_line:
        (SITE / "ads.txt").write_text(str(ads_line).strip() + "\n", encoding="utf-8")

    # robots.txt + sitemap.xml
    (SITE / "robots.txt").write_text("User-agent: *\nAllow: /\nSitemap: %ssitemap.xml\n" % SITE_URL, encoding="utf-8")
    (SITE / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        '  <url><loc>%s</loc><changefreq>weekly</changefreq><priority>1.0</priority></url>\n'
        '</urlset>\n' % SITE_URL,
        encoding="utf-8",
    )

    (SITE / "_headers").write_text(
        "/*\n"
        "  X-Content-Type-Options: nosniff\n"
        "  Referrer-Policy: strict-origin-when-cross-origin\n"
        "  X-Frame-Options: DENY\n"
        "  Permissions-Policy: camera=(), microphone=(), geolocation=()\n"
        "  Cache-Control: public, max-age=0, must-revalidate\n"
        "\n"
        "/assets/*\n"
        "  Cache-Control: public, max-age=86400\n",
        encoding="utf-8",
    )
    print("site/ gerado: index.html, google-config.js, google-integration.js, assets/tray.ico, assets/og-image.jpg, robots.txt, sitemap.xml%s" % (" , ads.txt" if ads_line else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
