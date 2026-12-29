"""Testes do catálogo de MCPs: descrições reais e cobertura do LobeHub."""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
import urllib.parse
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


class McpEnrichmentTests(unittest.TestCase):
    def test_item_logo_uses_existing_then_github_avatar_then_site_favicon(self):
        self.assertEqual(md.item_logo("https://x.test/page", "Glama", "https://x.test/logo.png"),
                         "https://x.test/logo.png")
        self.assertEqual(md.item_logo("https://github.com/anthropics/skills", "Glama"),
                         "https://github.com/anthropics.png?size=64")
        self.assertEqual(md.item_logo("https://glama.ai/mcp/servers/acme/notes", "Glama"),
                         "https://github.com/acme.png?size=64")
        self.assertEqual(md.item_logo("https://pulsemcp.com/servers/notes", "PulseMCP"),
                         "https://pulsemcp.com/favicon.ico")
        self.assertEqual(md.item_logo("https://x.test/page", "Glama", "javascript:alert(1)"),
                         "https://x.test/favicon.ico")
        self.assertEqual(md.item_logo("https://site.test/a\nb", "Glama"), "")

    def test_descriptive_rating_reflects_description_quality(self):
        rich = {"name": "postgres database manager", "url": "https://glama.ai/mcp/servers/acme/postgres",
                "description": "Consulta e gerencia bancos PostgreSQL com ferramentas para esquemas, consultas e índices.",
                "sources": "Glama, PulseMCP", "logo": "https://glama.ai/favicon.ico"}
        poor = {"name": "foo", "url": "https://mcpmarket.com/server/foo",
                "description": "Servidor MCP para conectar essa ferramenta.", "sources": "MCPMarket"}
        self.assertEqual(md.descriptive_rating(rich, True), 5)
        self.assertLess(md.descriptive_rating(poor, False), md.descriptive_rating(rich, True))
        self.assertGreaterEqual(md.descriptive_rating(poor, False), 1)
        self.assertLessEqual(md.descriptive_rating(dict(rich, description="x" * 5000), True), 5)

    def test_translate_items_translates_english_and_keeps_portuguese(self):
        def fake_fetch(url, timeout=18):
            if "translate" in url and "google" in url:
                return json.dumps(["Gerencia bancos PostgreSQL."])
            return None

        items = [
            {"name": "postgres", "url": "https://glama.ai/mcp/servers/a/postgres",
             "description": "Manage PostgreSQL databases.", "sources": "Glama"},
            {"name": "already pt", "url": "https://glama.ai/mcp/servers/a/pt",
             "description": "Gerencia arquivos e documentos.", "sources": "Glama"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict("os.environ", {"ANTIGRAVITY_PLUGIN_DATA_DIR": tmp}):
                stats = md.translate_items(items, fake_fetch, max_translate=10, workers=1)
        self.assertEqual(stats["translated"], 1)
        self.assertEqual(items[0]["description"], "Gerencia bancos PostgreSQL.")
        self.assertEqual(items[1]["description"], "Gerencia arquivos e documentos.")

    def test_translate_items_keeps_real_english_until_translation_is_available(self):
        def fake_fetch(url, timeout=18):
            return None

        items = [
            {"name": "postgres", "url": "https://glama.ai/mcp/servers/a/postgres",
             "description": "Manage PostgreSQL databases.", "sources": "Glama"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict("os.environ", {"ANTIGRAVITY_PLUGIN_DATA_DIR": tmp}):
                stats = md.translate_items(items, fake_fetch, max_translate=10, workers=1)
                self.assertEqual(stats["translated"], 0)
                self.assertEqual(items[0]["description"], "Manage PostgreSQL databases.")
                self.assertNotIn("Abra o link", items[0]["description"])

    def test_translate_items_limit_does_not_poison_cache_for_next_batch(self):
        def fake_fetch(url, timeout=18):
            text = urllib.parse.unquote(url)
            if "PostgreSQL" in text:
                return json.dumps(["Gerencia bancos PostgreSQL."])
            return json.dumps(["Gerencia caches Redis e filas."])

        redis_pt = "Gerencia caches Redis e filas."
        redis_en = "Manage Redis caches and queues."
        items = [
            {"name": "postgres", "url": "https://glama.ai/mcp/servers/a/postgres",
             "description": "Manage PostgreSQL databases.", "sources": "Glama"},
            {"name": "redis", "url": "https://glama.ai/mcp/servers/a/redis",
             "description": redis_en, "sources": "Glama"},
        ]
        redis_key = hashlib.sha256(redis_en.encode("utf-8")).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict("os.environ", {"ANTIGRAVITY_PLUGIN_DATA_DIR": tmp}):
                first = md.translate_items(items, fake_fetch, max_translate=1, workers=1)
                self.assertEqual(first["translated"], 1)
                self.assertNotIn(redis_key, md.sd.load_cache())
                items[1]["description"] = redis_en
                second = md.translate_items(items, fake_fetch, max_translate=10, workers=1)
        self.assertEqual(second["translated"], 1)
        self.assertEqual(items[1]["description"], redis_pt)


if __name__ == "__main__":
    unittest.main()
