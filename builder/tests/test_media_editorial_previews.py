"""Contract tests for read-only social post previews in Content Factory."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dashboard_builder import media_factory


PAGE = Path(__file__).resolve().parents[1] / "mac-mini-dashboard" / "index.html"
CHANNEL_HARNESS = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const { script, ids, items } = JSON.parse(fs.readFileSync(0, 'utf8'));
const nodes = new Map(ids.map(id => [id, {
  hidden: true, innerHTML: '', setAttribute() {},
}]));
const context = vm.createContext({
  document: { getElementById: id => nodes.get(id) },
  localStorage: { getItem: () => null, setItem() {} },
  mediaFactoryData: { editorial_previews: items },
  mediaOwnerDenied: false,
  mediaFactoryStale: false,
});
vm.runInContext(script, context);

function show(channel) {
  context.mediaShowChannel(channel);
  return {
    hidden: nodes.get('media-editorial-previews').hidden,
    html: nodes.get('media-editorial-preview-list').innerHTML,
  };
}

const x = show('x');
const linkedin = show('linkedin');
const personal = show('personal');
const telegram = show('telegram');
context.mediaOwnerDenied = true;
const denied = show('x');
process.stdout.write(JSON.stringify({ x, linkedin, personal, telegram, denied }));
"""


class EditorialPreviewsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.db = self.root / "factory.db"
        self.previews = self.root / "editorial-previews.json"

    def test_reads_normalized_previews_without_affecting_publication_metrics(self):
        media_factory.create_publication(
            {
                "platform": "x",
                "external_id": "already-published",
                "title": "Already published",
                "views": 120,
                "captured_at": "2026-12-11T13:00:00Z",
            },
            db_path=self.db,
        )
        baseline = media_factory.overview(db_path=self.db)
        self.previews.write_text(
            json.dumps(
                {
                    "items": [
                        {
                            "platform": " x ",
                            "account": " @example ",
                            "title": " Teaser ",
                            "text": " A short fact.\n\nWhat it means. ",
                            "status": "scheduled",
                        },
                        {
                            "platform": "linkedin",
                            "account": " Example Studio",
                            "title": "Full edition",
                            "text": "Three concrete stories.",
                        },
                        {"platform": "telegram", "account": "Bot", "title": "Other", "text": "Other"},
                        {"platform": "x", "account": None, "title": "Missing account", "text": "Text"},
                        {"platform": "x", "account": "@example", "title": "Empty text", "text": "  "},
                        {"platform": "x", "account": "@example", "text": "Title omitted"},
                        False,
                    ]
                }
            ),
            encoding="utf-8",
        )
        unchanged_file = self.previews.read_bytes()

        result = media_factory.overview(db_path=self.db)

        self.assertEqual(
            result["editorial_previews"],
            [
                {
                    "platform": "x",
                    "account": "@example",
                    "title": "Teaser",
                    "text": "A short fact.\n\nWhat it means.",
                },
                {
                    "platform": "linkedin",
                    "account": "Example Studio",
                    "title": "Full edition",
                    "text": "Three concrete stories.",
                },
            ],
        )
        self.assertEqual(
            {key: value for key, value in result.items() if key != "editorial_previews"},
            {key: value for key, value in baseline.items() if key != "editorial_previews"},
        )
        self.assertEqual(self.previews.read_bytes(), unchanged_file)

    def test_missing_and_malformed_preview_file_leave_overview_available(self):
        for content in (
            None,
            b"{",
            b"\xff",
            b"null",
            b"[]",
            b"{}",
            b'{"items": {}}',
        ):
            with self.subTest(content=content):
                if content is not None:
                    self.previews.write_bytes(content)
                result = media_factory.overview(db_path=self.db)
                self.assertEqual(result["state"], "ready")
                self.assertEqual(result["editorial_previews"], [])

    def test_preview_source_follows_database_location_override(self):
        other_db = self.root / "override" / "factory.db"
        other_db.parent.mkdir()
        item = {"platform": "x", "account": "@example", "title": "Teaser", "text": "Draft copy"}
        (other_db.parent / self.previews.name).write_text(
            json.dumps({"items": [item]}),
            encoding="utf-8",
        )
        self.previews.write_text('{"items": []}', encoding="utf-8")

        with patch.dict("os.environ", {"CONTENT_FACTORY_DB": str(other_db)}):
            self.assertEqual(media_factory.overview()["editorial_previews"], [item])
            self.assertEqual(media_factory.overview(db_path=self.db)["editorial_previews"], [])

    @unittest.skipIf(shutil.which("node") is None, "node is not installed")
    def test_selecting_media_channel_renders_only_escaped_read_only_previews(self):
        source = PAGE.read_text(encoding="utf-8")
        script = "\n".join(
            source[source.index(start):source.index(end)]
            for start, end in (
                ("function mediaEsc(", "function mediaParis("),
                ("function mediaFactoryRenderEditorialPreviews(", "function mediaFactoryRenderPanels("),
                ("const MEDIA_CHANNELS", "function mediaXLength("),
            )
        )
        requested_ids = [
            "media-editorial-previews",
            "media-editorial-preview-list",
            "media-lede",
            *(
                f"media-{kind}-{name}"
                for kind in ("tab", "view")
                for name in ("x", "linkedin", "personal", "telegram")
            ),
        ]
        result = subprocess.run(
            ["node", "-e", CHANNEL_HARNESS],
            input=json.dumps(
                {
                    "script": script,
                    "ids": [id_ for id_ in requested_ids if f'id="{id_}"' in source],
                    "items": [
                        {
                            "platform": "x",
                            "account": "@example",
                            "title": "Short edition",
                            "text": "Draft <script>alert(1)</script> & more.",
                        },
                        {
                            "platform": "linkedin",
                            "account": "Example Studio",
                            "title": "Full edition",
                            "text": "Three concrete stories.",
                        },
                        {
                            "platform": "telegram",
                            "account": "Bot",
                            "title": "Other edition",
                            "text": "This platform is unsupported.",
                        },
                    ],
                }
            ),
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        states = json.loads(result.stdout)
        self.assertIn("Short edition", states["x"]["html"])
        self.assertIn("Draft &lt;script&gt;alert(1)&lt;/script&gt; &amp; more.", states["x"]["html"])
        self.assertNotIn("<script", states["x"]["html"])
        self.assertNotIn("Full edition", states["x"]["html"])
        self.assertIn("Full edition", states["linkedin"]["html"])
        self.assertIn("Example Studio", states["linkedin"]["html"])
        self.assertNotIn("Short edition", states["linkedin"]["html"])
        for channel in ("x", "linkedin"):
            self.assertFalse(states[channel]["hidden"])
            self.assertNotRegex(states[channel]["html"], r"<(?:button|form|input|textarea)\b")
        for state in ("telegram", "personal", "denied"):
            self.assertEqual(states[state], {"hidden": True, "html": ""})
