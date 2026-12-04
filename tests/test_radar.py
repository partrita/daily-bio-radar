"""Unit tests for daily-bio-radar (stdlib unittest; no network)."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import radar  # noqa: E402


class SummarizeTest(unittest.TestCase):
    def test_short_text_unchanged(self) -> None:
        self.assertEqual(radar.summarize("A short abstract."), "A short abstract.")

    def test_strips_tags_and_collapses_space(self) -> None:
        self.assertEqual(
            radar.summarize("<jats:p>Hello   <b>world</b>.</jats:p>"), "Hello world."
        )

    def test_truncates_at_sentence_boundary(self) -> None:
        text = "First sentence here. Second sentence follows. Third is dropped."
        result = radar.summarize(text, limit=45)
        self.assertTrue(result.startswith("First sentence here."))
        self.assertNotIn("Third", result)
        self.assertTrue(result.endswith("…"))


class KeywordFilterTest(unittest.TestCase):
    include = ["antibody", "nanobody"]

    def test_title_match_passes(self) -> None:
        self.assertTrue(radar.keyword_filter("A nanobody study", "", self.include, []))

    def test_single_body_mention_is_not_enough(self) -> None:
        self.assertFalse(
            radar.keyword_filter("Biomarker platform", "We used an antibody assay.", self.include, [])
        )

    def test_two_body_mentions_pass(self) -> None:
        self.assertTrue(
            radar.keyword_filter(
                "Biomarker platform", "An antibody assay and a nanobody reagent.", self.include, []
            )
        )

    def test_exclude_wins(self) -> None:
        self.assertFalse(
            radar.keyword_filter("A nanobody retraction", "", self.include, ["retraction"])
        )

    def test_empty_include_accepts_everything(self) -> None:
        self.assertTrue(radar.keyword_filter("Anything", "", [], []))


class ConfigTest(unittest.TestCase):
    def test_defaults_are_merged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yml"
            path.write_text("profile: test\nsources:\n  pubmed:\n    enabled: false\n")
            config = radar.load_config(path)
        self.assertEqual(config["profile"], "test")
        self.assertFalse(config["sources"]["pubmed"]["enabled"])
        # untouched defaults survive
        self.assertEqual(config["lookback_hours"], 24)
        self.assertTrue(config["outputs"]["pages"]["enabled"])


class RenderTest(unittest.TestCase):
    def item(self, source: str = "pubmed") -> radar.Item:
        return radar.Item(
            id=f"{source}:1",
            source=source,
            title="A <tagged> title",
            url="https://example.org/1",
            summary="Summary text",
            meta="Journal · Author",
        )

    def test_html_escapes_and_groups(self) -> None:
        generated = datetime(2026, 1, 2, 3, 4, tzinfo=timezone(timedelta(hours=9)))
        page = radar.render_html(
            [self.item("pubmed"), self.item("preprint")], "Radar", generated, "profile"
        )
        self.assertIn("A &lt;tagged&gt; title", page)
        self.assertIn("PubMed", page)
        self.assertIn("Preprint", page)
        self.assertIn("2026-01-02 03:04 KST", page)

    def test_empty_page_has_message(self) -> None:
        page = radar.render_html([], "Radar", datetime.now(timezone.utc), "")
        self.assertIn("No new items today", page)

    def test_markdown_lists_links(self) -> None:
        text = radar.render_markdown([self.item()], "Radar", datetime.now(timezone.utc))
        self.assertIn("https://example.org/1", text)
        self.assertIn("Radar", text)


class StateTest(unittest.TestCase):
    def test_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".radar" / "state.json"
            radar.save_state(path, {"pubmed": ["pubmed:1", "pubmed:2"]})
            self.assertEqual(radar.load_state(path), {"pubmed": ["pubmed:1", "pubmed:2"]})

    def test_missing_and_broken_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            self.assertEqual(radar.load_state(path), {})
            path.write_text("not json")
            self.assertEqual(radar.load_state(path), {})


if __name__ == "__main__":
    unittest.main()
