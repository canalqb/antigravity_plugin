"""Testes do catálogo de MCPs: descrições reais e cobertura do LobeHub."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import build_mcp_catalog as bmc
import mcp_descriptions as md


class McpDescriptionTests(unittest.TestCase):
    def test_extracts_real_meta_description(self):
        page = '<html><head><meta property="og:description" content="Gerencia &amp; consulta bancos PostgreSQL pelo MCP."></head></html>'
        self.assertEqual(md.extract_description(page), "Gerencia & consulta bancos PostgreSQL pelo MCP.")

    def test_extracts_description_attribute_before_content(self):
        page = '<meta content="Automatiza navegadores com Playwright." name="description">'
        self.assertEqual(md.extract_description(page), "Automatiza navegadores com Playwright.")

    def test_rejects_generic_placeholder_and_empty_pages(self):
        self.assertEqual(md.extract_description(""), "")
        self.assertEqual(md.extract_description('<meta name="description" content="Servidor MCP listado em Glama. Abra o link.">'), "")
        self.assertEqual(md.extract_description('<meta name="description" content="Acesso negado">'), "")

    def test_truncates_long_description_at_word_boundary(self):
        page = '<meta name="description" content="%s">' % ("palavra " * 80)
        desc = md.extract_description(page)
        self.assertLessEqual(len(desc), 345)
        self.assertTrue(desc.endswith("..."))

    def test_fallback_uses_theme_and_never_uses_generic_listed_in(self):
        self.assertIn("repositorios", md.fallback_description("github mcp", "Servidor", "https://x/github"))
        self.assertIn("bancos de dados", md.fallback_description("postgres server", "Servidor", "https://x/postgres"))
        generic = md.fallback_description("screenward", "Servidor", "https://glama.ai/mcp/servers/x/screenward")
        self.assertIn("screenward", generic.lower())
        self.assertNotIn("listado em", generic.lower())

    def test_enrich_items_uses_real_description_and_cache(self):
        calls = []

        def fake_fetch(url, timeout=18):
            calls.append(url)
            return '<meta name="description" content="Ferramenta real para consultar documentacao e APIs.">'

        with mock.patch.object(md, "cache_file", return_value=Path("nonexistent-cache-mcp-test.json")), \
             mock.patch.object(md, "save_cache"):
            items = [{"name": "docs", "kind": "Servidor", "url": "https://example.test/mcp/docs"}]
            stats = md.enrich_items(items, fake_fetch, workers=1, verbose=False)
        self.assertEqual(stats["real_total"], 1)
        self.assertEqual(items[0]["description"], "Ferramenta real para consultar documentacao e APIs.")
        self.assertEqual(len(calls), 1)


class LobeHubCoverageTests(unittest.TestCase):
    def test_collect_lobehub_reads_mcp_sitemap(self):
        xml = '<?xml version="1.0"?><urlset><url><loc>https://lobehub.com/mcp/a</loc></url>' \
              '<url><loc>https://lobehub.com/mcp/b</loc></url></urlset>'
        with mock.patch.object(bmc, "fetch", return_value=xml) as m:
            items, status = bmc.collect_lobehub()
        self.assertEqual(status, "ok")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["source"], "LobeHub")
        self.assertEqual(items[0]["kind"], "Servidor")
        m.assert_called_once_with("https://lobehub.com/sitemap/mcp.xml", timeout=30)


if __name__ == "__main__":
    unittest.main()
