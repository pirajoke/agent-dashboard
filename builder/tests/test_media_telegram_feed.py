from html.parser import HTMLParser
from pathlib import Path
import unittest


DASHBOARD = Path(__file__).resolve().parents[1] / "mac-mini-dashboard" / "index.html"


class _TelegramPanelParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.panels = []
        self.panel_labels = {}
        self.headings = {}
        self._depth = 0
        self._heading = None

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "div":
            if self._depth or attributes.get("id") == "media-view-telegram":
                self._depth += 1
        if not self._depth:
            return
        if tag == "article" and self._depth == 1:
            panel = attributes.get("id")
            self.panels.append(panel)
            self.panel_labels[panel] = attributes.get("aria-labelledby")
        if tag == "h3":
            self._heading = attributes.get("id")

    def handle_endtag(self, tag):
        if tag == "div" and self._depth:
            self._depth -= 1
        if tag == "h3":
            self._heading = None

    def handle_data(self, data):
        if self._heading:
            self.headings[self._heading] = self.headings.get(self._heading, "") + data

    def accessible_label(self, panel):
        return " ".join(self.headings[self.panel_labels[panel]].split())


class MediaTelegramFeedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.telegram = _TelegramPanelParser()
        cls.telegram.feed(DASHBOARD.read_text(encoding="utf-8"))

    def test_public_feed_precedes_digest_and_manual_posts(self):
        self.assertEqual(self.telegram.panels[0], "media-factory-telegram")
        self.assertLess(
            self.telegram.panels.index("media-digest-telegram"),
            self.telegram.panels.index("media-channel"),
        )

    def test_accessible_labels_distinguish_public_and_manual_posts(self):
        feed_label = self.telegram.accessible_label("media-factory-telegram")
        for expected in ("AI Singularity", "@technoosingularity"):
            with self.subTest(expected=expected):
                self.assertIn(expected, feed_label)
        self.assertIn("Ручные", self.telegram.accessible_label("media-channel"))
