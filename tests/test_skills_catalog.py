"""Testes do coletor de skills: traducao para portugues, deduplicacao e logos."""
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

import build_skills_catalog as bsc
import skill_descriptions as sd


class SkillDescriptionTests(unittest.TestCase):
    def test_clean_description_unescapes_and_truncates_at_word_boundary(self):
        self.assertEqual(sd.clean_description("  Cria &amp; edita documentos.  "), "Cria & edita documentos.")
        self.assertEqual(sd.clean_description("> Pare e verifique antes de responder."), "Pare e verifique antes de responder.")
        long_text = "Ajuda a " + ("criar documentos " * 40)
        desc = sd.clean_description(long_text)
        self.assertLessEqual(len(desc), 345)
        self.assertTrue(desc.endswith("..."))

    def test_looks_portuguese_detects_language(self):
        self.assertTrue(sd.looks_portuguese("Cria e edita documentos com orientações claras."))
        self.assertTrue(sd.looks_portuguese("Gerencia arquivos de dados e relatórios."))
        self.assertFalse(sd.looks_portuguese("Create and edit documents for your project."))
        self.assertFalse(sd.looks_portuguese("Manage Jira Agile boards and sprints."))
        self.assertFalse(sd.looks_portuguese("A simple server."))

    def test_translate_description_uses_portuguese_endpoint(self):
        calls = []

        def fake_fetch(url, timeout=18):
            calls.append(url)
            return json.dumps(["Gerencia quadros e sprints do Jira Agile."])

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict("os.environ", {"ANTIGRAVITY_PLUGIN_DATA_DIR": tmp}):
                out = sd.translate_description("Manage Jira Agile boards and sprints.", fake_fetch)
        self.assertEqual(out, "Gerencia quadros e sprints do Jira Agile.")
        self.assertTrue(calls[0].startswith(sd.TRANSLATE_URL))

    def test_translate_batch_sends_multiple_queries_in_one_request_and_caches(self):
        calls = []

        def fake_fetch(url, timeout=18):
            calls.append(url)
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("q", [])
            return json.dumps(["Cria apresentações.", "Extrai texto de documentos."][:len(qs)])

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict("os.environ", {"ANTIGRAVITY_PLUGIN_DATA_DIR": tmp}):
                out = sd.translate_batch(["Create presentations.", "Extract text from documents."], fake_fetch)
                again = sd.translate_batch(["Create presentations."], fake_fetch)
        self.assertEqual(out, ["Cria apresentações.", "Extrai texto de documentos."])
        self.assertEqual(again, ["Cria apresentações."])
        self.assertEqual(len(calls), 1)
        self.assertIn("q=Create%20presentations.", calls[0])
        self.assertIn("q=Extract%20text%20from%20documents.", calls[0])

    def test_translate_description_accepts_legacy_nested_payload(self):
        def fake_fetch(url, timeout=18):
            return json.dumps([[["Gerencia quadros e sprints do Jira Agile.", "Manage Jira Agile boards and sprints.", None, None, 1]]])

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict("os.environ", {"ANTIGRAVITY_PLUGIN_DATA_DIR": tmp}):
                out = sd.translate_description("Manage Jira Agile boards and sprints.", fake_fetch)
        self.assertEqual(out, "Gerencia quadros e sprints do Jira Agile.")

    def test_translate_description_reuses_cache(self):
        calls = []

        def fake_fetch(url, timeout=18):
            calls.append(url)
            return json.dumps(["Orienta o projeto de interfaces."])

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict("os.environ", {"ANTIGRAVITY_PLUGIN_DATA_DIR": tmp}):
                sd.translate_description("Guides interface design.", fake_fetch)
                sd.translate_description("Guides interface design.", fake_fetch)
        self.assertEqual(len(calls), 1)

    def test_translate_description_does_not_poison_cache_on_transient_failure(self):
        calls = []
        responses = [None, None, None, json.dumps(["Cria um documento."])]

        def fake_fetch(url, timeout=18):
            calls.append(url)
            return responses.pop(0) if responses else None

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict("os.environ", {"ANTIGRAVITY_PLUGIN_DATA_DIR": tmp}):
                self.assertEqual(sd.translate_description("Create a document.", fake_fetch), "")
                self.assertNotIn(hashlib.sha256(b"Create a document.").hexdigest(), sd.load_cache())
                self.assertEqual(sd.translate_description("Create a document.", fake_fetch), "Cria um documento.")
        self.assertEqual(len(calls), 4)

    def test_fallback_description_is_portuguese_and_names_skill(self):
        desc = sd.fallback_description("pdf-extractor", "https://example.test/skills/pdf-extractor")
        self.assertIn("pdf extractor", desc.lower())
        self.assertIn("documentos", desc.lower())
        self.assertNotIn("listado em", desc.lower())

    def test_source_logo_prefers_page_image_then_owner_avatar_then_favicon(self):
        self.assertEqual(sd.source_logo("SkillMD", "anthropic", "https://img.test/skill.png"), "https://img.test/skill.png")
        self.assertEqual(sd.source_logo("SkillMD", "anthropic", ""), "https://github.com/anthropic.png?size=64")
        self.assertEqual(sd.source_logo("LobeHub", "", ""), "https://lobehub.com/favicon.ico")
        self.assertEqual(sd.source_logo("Desconhecida", "", "javascript:alert(1)"), "")

    def test_enrich_items_translates_english_and_keeps_portuguese(self):
        def fake_fetch(url, timeout=18):
            if "translate" in url and "google" in url:
                return json.dumps(["Cria apresentações em PowerPoint."])
            return None

        items = [
            {"name": "pptx", "url": "https://x/pptx", "description": "Create PowerPoint presentations.",
             "sources": ["SkillMD"], "owner": "anthropic"},
            {"name": "pdf", "url": "https://x/pdf", "description": "Extrai texto de arquivos PDF.",
             "sources": ["SkillMD"], "owner": "anthropic"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict("os.environ", {"ANTIGRAVITY_PLUGIN_DATA_DIR": tmp}):
                stats = sd.enrich_items(items, fake_fetch, workers=1)
        self.assertEqual(stats["real_total"], 2)
        self.assertEqual(items[0]["description"], "Cria apresentações em PowerPoint.")
        self.assertEqual(items[1]["description"], "Extrai texto de arquivos PDF.")
        self.assertEqual(items[0]["logo"], "https://github.com/anthropic.png?size=64")
        self.assertNotIn("owner", items[0])


class SkillsCollectorTests(unittest.TestCase):
    def test_collect_skillmd_reads_api_and_owner(self):
        payload = {"items": [{"slug": "anthropic/frontend-design", "title": "frontend-design",
                              "description": "Guides visual design.", "category": "Design"}]}
        with mock.patch.object(bsc, "fetch", side_effect=[json.dumps(payload), None]):
            items = bsc.collect_skillmd()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["url"], "https://skillmd.com/skills/anthropic/frontend-design")
        self.assertEqual(items[0]["owner"], "anthropic")
        self.assertEqual(items[0]["source"], "SkillMD")

    def test_collect_clawhub_builds_detail_url_and_owner_logo(self):
        payload = {"entries": [{"id": "@alipay/alipay-aipay", "title": "Pagamentos",
                                "description": "Integra pagamentos.", "state": "available"}]}
        with mock.patch.object(bsc, "fetch", return_value=json.dumps(payload)):
            items = bsc.collect_clawhub()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["url"], "https://clawhub.ai/alipay/skills/alipay-aipay")
        self.assertEqual(items[0]["owner"], "alipay")
        self.assertEqual(sd.source_logo("ClawHub", items[0]["owner"]), "https://github.com/alipay.png?size=64")

    def test_collect_voltagent_parses_readme_links_and_descriptions(self):
        readme = "- **[anthropic/pdf](https://officialskills.sh/anthropics/skills/pdf)** - Create and extract PDFs\n" \
                 "- **[acme/lint](https://github.com/acme/skills/blob/main/lint/SKILL.md)** - Revisa código\n"
        with mock.patch.object(bsc, "fetch", return_value=readme):
            items = bsc.collect_voltagent()
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["slug"], "pdf")
        self.assertEqual(items[0]["description"], "Create and extract PDFs")

    def test_parse_frontmatter_reads_folded_description(self):
        text = "---\nname: docx\ndescription: >\n  Create and edit\n  Word documents.\n---\n# Docx\n"
        fm = bsc.parse_frontmatter(text)
        self.assertEqual(fm["name"], "docx")
        self.assertIn("Create and edit Word documents.", fm["description"])
        self.assertFalse(fm["description"].startswith(">"))

    def test_extract_detail_reads_meta_and_image(self):
        page = '<html><head><title>Frontend Design | SkillMD</title>' \
               '<meta property="og:title" content="Frontend Design">' \
               '<meta name="description" content="Orienta criação de interfacesvisuais.">' \
               '<meta property="og:image" content="https://img.test/front.png"></head></html>'
        item = bsc.extract_detail(page, "https://skillmd.com/skills/anthropic/frontend-design", "SkillMD")
        self.assertEqual(item["name"], "Frontend Design")
        self.assertEqual(item["logo"], "https://img.test/front.png")
        self.assertIn("interfaces", item["description"])

    def test_dedup_merges_sources_and_never_repeats_slug(self):
        buckets = {
            "SkillMD": [{"name": "frontend design", "slug": "frontend-design",
                         "url": "https://skillmd.com/skills/anthropic/frontend-design",
                         "description": "Guides visual design.", "logo": "https://skillmd.com/favicon.svg",
                         "source": "SkillMD"}],
            "Skills.sh": [{"name": "Frontend Design", "slug": "frontend-design",
                           "url": "https://www.skills.sh/anthropics/skills/frontend-design",
                           "description": "Guidance for distinctive visual design when building UI.",
                           "logo": "https://github.com/anthropics.png?size=64", "source": "Skills.sh"}],
            "ClawHub": [{"name": "pdf reader", "slug": "pdf-reader",
                         "url": "https://clawhub.ai/acme/skills/pdf-reader",
                         "description": "Extrai texto de PDF.", "logo": "", "source": "ClawHub"}],
        }
        items, per_src = bsc.dedup_and_balance(buckets, 10)
        keys = [bsc.canon_key(i) for i in items]
        self.assertEqual(len(keys), len(set(keys)))
        front = next(i for i in items if i["slug"] == "frontend-design")
        self.assertEqual(set(front["sources"]), {"SkillMD", "Skills.sh"})
        self.assertEqual(front["logo"], "https://github.com/anthropics.png?size=64")
        self.assertIn("distinctive", front["description"])
        self.assertEqual(per_src["SkillMD"], 1)
        self.assertEqual(per_src["ClawHub"], 1)

    def test_dedup_merges_prefixed_slugs_and_duplicate_urls_with_priority(self):
        buckets = {
            "SkillsMP": [{"name": "frontend design", "slug": "skills-frontend-design",
                          "url": "https://skillsmp.com/skills/anthropics/skills-frontend-design",
                          "description": "Guides interface design.", "logo": "", "source": "SkillsMP",
                          "owner": "anthropic"}],
            "SkillMD": [{"name": "frontend-design", "slug": "frontend-design",
                         "url": "https://skillmd.com/skills/anthropic/frontend-design",
                         "description": "Guides distinctive visual design for interfaces.",
                         "logo": "https://github.com/anthropics.png?size=64", "source": "SkillMD",
                         "owner": "anthropic"}],
            "ClawHub": [{"name": "frontend-design", "slug": "frontend-design",
                         "url": "https://clawhub.ai/anthropic/skills/frontend-design",
                         "description": "Outra fonte com a mesma URL.", "logo": "", "source": "ClawHub",
                         "owner": "anthropic"}],
        }
        buckets["ClawHub"].append(dict(buckets["SkillMD"][0], source="ClawHub"))
        items, _ = bsc.dedup_and_balance(buckets, 10)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["url"], "https://skillmd.com/skills/anthropic/frontend-design")
        self.assertEqual(set(items[0]["sources"]), {"SkillsMP", "SkillMD", "ClawHub"})

    def test_is_http_url_rejects_non_http_and_control_characters(self):
        self.assertTrue(sd.is_http_url("https://skillmd.com/skills/anthropic/frontend-design"))
        self.assertFalse(sd.is_http_url("javascript:alert(1)"))
        self.assertFalse(sd.is_http_url("httpx://example.test/skill"))
        self.assertFalse(sd.is_http_url("http://user:pass@example.test/skill"))
        self.assertFalse(sd.is_http_url("https://example.test/a\nb"))
        self.assertFalse(sd.is_http_url("https://localhost/x"))
        self.assertEqual(sd.source_logo("SkillMD", "", "http://img.test/logo.png"), "https://img.test/logo.png")

    def test_restore_blocked_sources_keeps_previous_items(self):
        buckets = {"SkillMD": [{"name": "a", "slug": "a", "url": "https://x/a", "source": "SkillMD"}]}
        notes: dict[str, str] = {}
        prev = {"items": [
            {"name": "FindSkills Item", "slug": "findskills-item", "url": "https://x/f",
             "description": "Explica o uso.", "sources": "FindSkills, SkillMD"},
        ]}
        bsc.restore_blocked_sources(buckets, prev, notes)
        self.assertEqual(len(buckets["FindSkills"]), 1)
        self.assertEqual(buckets["FindSkills"][0]["name"], "FindSkills Item")
        self.assertIn("preservados", notes["FindSkills"])


if __name__ == "__main__":
    unittest.main()
