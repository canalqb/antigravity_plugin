"""Regressoes da tela inicial: conexao automatica pela systray e ausencia de links do GitHub.

O site em HTTPS nao consegue buscar http://127.0.0.1 sem um gesto do usuario
(politica de acesso a rede local do navegador). Quando a systray abre a pagina
com ?api_port, a interface precisa acionar retryConnect() automaticamente e
aproveitar o primeiro gesto do usuario para liberar a conexao, sem exigir que
ele encontre o botao especifico (que pode estar coberto pelo aviso de cookies).

Alem disso, nenhum link do repositorio do GitHub pode aparecer na interface ou
no bootstrap do instalador: tudo e servido pelo proprio dominio do projeto.
"""
from __future__ import annotations

import runpy
import zipfile
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "src" / "antigravity_plugin" / "ui.html"
SITE_INDEX = ROOT / "site" / "index.html"
INSTALLER = ROOT / "install" / "INSTALADOR.ps1"
BUILD_SITE = ROOT / "scripts" / "build_site.py"
OWN_INSTALLER_URL = "https://antigravity.canalqb.com.br/INSTALADOR.ps1"


class OnboardingAutoConnectTests(unittest.TestCase):
    def test_ui_and_site_have_no_github_traces(self):
        for path in (UI, SITE_INDEX):
            text = path.read_text(encoding="utf-8", errors="replace")
            self.assertNotIn("github.com", text.lower(), "%s ainda menciona o dominio do GitHub" % path.name)
            self.assertNotIn("raw.githubusercontent", text.lower(), "%s ainda menciona raw.githubusercontent" % path.name)
            self.assertNotIn("Alternativa: clonar o repositório", text, "%s ainda mostra clonagem" % path.name)
            self.assertNotIn("Baixar repositório (.zip)", text, "%s ainda mostra zip do GitHub" % path.name)
            self.assertIn(OWN_INSTALLER_URL, text, "%s nao usa o instalador do proprio dominio" % path.name)

    def test_init_app_auto_invokes_retry_connect_for_explicit_port(self):
        text = UI.read_text(encoding="utf-8", errors="replace")
        start = text.find("async function initApp()")
        self.assertGreater(start, 0)
        body = text[start:text.find("initApp();", start)]
        self.assertIn("retryConnect(true)", body, "initApp nao aciona retryConnect automaticamente")
        self.assertIn("armAutoRetryOnGesture", body, "initApp nao arma tentativa no primeiro gesto")
        setup_start = text.find("function armAutoRetryOnGesture()")
        setup = text[setup_start:setup_start + 600]
        self.assertIn("pointerdown", setup, "sem tentativa no primeiro gesto do usuario")
        self.assertIn("keydown", setup, "sem tentativa na primeira tecla")
        fn_start = text.find("async function retryConnect(")
        fn = text[fn_start:fn_start + 1100]
        self.assertIn("disarmAutoRetryOnGesture", fn, "retryConnect nao limpa os ouvintes de gesto ao conectar")
        self.assertIn("removeEventListener", text[text.find("function disarmAutoRetryOnGesture()"):], "nao remove ouvintes")

    def test_installer_bootstrap_uses_own_domain(self):
        text = INSTALLER.read_text(encoding="utf-8", errors="replace")
        self.assertIn("https://antigravity.canalqb.com.br/antigravity_plugin.zip", text)
        self.assertNotIn("github.com/canalqb/antigravity_plugin", text)
        self.assertNotIn("baixando o repositorio Antigravity plugin canalqb do GitHub", text)

    def test_build_site_publishes_installer_and_package(self):
        ns = runpy.run_path(str(BUILD_SITE), run_name="build_site_test")
        ns["main"]()
        site = ROOT / "site"
        ps1 = site / "INSTALADOR.ps1"
        zip_path = site / "antigravity_plugin.zip"
        self.assertTrue(ps1.exists(), "site/INSTALADOR.ps1 nao gerado")
        self.assertEqual(ps1.read_bytes(), INSTALLER.read_bytes())
        self.assertTrue(zip_path.exists(), "site/antigravity_plugin.zip nao gerado")
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            self.assertTrue(any(n.endswith("src/antigravity_plugin/__main__.py") for n in names))
            self.assertFalse(any("nao_enviar_para_github" in n for n in names))
            self.assertFalse(any(n.endswith(".env") for n in names))
            for name in names:
                if name.endswith((".md", ".txt", ".html", ".ps1")):
                    body = zf.read(name).decode("utf-8", "ignore").lower()
                    self.assertNotIn("canalqb/antigravity_plugin", body, "%s menciona o repositorio" % name)


if __name__ == "__main__":
    unittest.main()
