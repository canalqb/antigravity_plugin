"""Gera a pasta site/ (pagina estatica para Cloudflare Pages) a partir da UI do plugin.

Uso: python scripts/build_site.py
- site/index.html: copia de src/antigravity_plugin/ui.html (a mesma UI, com tela de
  instalacao passo a passo quando aberta pela web sem o plugin local).
- site/assets/tray.ico: icone da marca.
- site/_headers, site/robots.txt: cabecalhos e indexacao.
"""
from __future__ import annotations

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"


def main() -> int:
    src_ui = ROOT / "src" / "antigravity_plugin" / "ui.html"
    icon = ROOT / "assets" / "tray.ico"
    if not src_ui.exists():
        raise SystemExit("ui.html nao encontrado: %s" % src_ui)
    if not icon.exists():
        raise SystemExit("assets/tray.ico nao encontrado")
    (SITE / "assets").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src_ui, SITE / "index.html")
    shutil.copyfile(icon, SITE / "assets" / "tray.ico")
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
    (SITE / "robots.txt").write_text("User-agent: *\nAllow: /\n", encoding="utf-8")
    print("site/ gerado: index.html, assets/tray.ico, _headers, robots.txt")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
