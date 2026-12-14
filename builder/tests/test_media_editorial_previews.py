"""Contract tests for read-only social post previews in Content Factory."""

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from dashboard_builder import media_factory


PAGE = Path(__file__).resolve().parents[1] / "mac-mini-dashboard" / "index.html"
DELIVERY_FUNCTIONS = (
    "mediaEsc", "mediaDeliverySummary", "mediaEditorialCards", "mediaOpenEditorialPreview",
    "mediaFactoryNewsArt", "mediaFactoryPublicationCardHtml", "mediaFactoryRenderPanels",
    "mediaFactoryTelegramImage", "mediaLinkedinPublicationRows", "mediaCardAction",
    "mediaChannelPublicationRows", "mediaDigestEdit", "mediaDigestHtml", "mediaDigestCover",
    "mediaPublicationState", "mediaPublicationRow", "mediaRenderPublicationFeed",
    "mediaTelegramPublicationMatch", "mediaSafeUrl",
)


def delivery_script(source):
    definitions = re.finditer(r"^(?:async )?function (\w+)\([^\n]*\).*?^}", source, re.M | re.S)
    states = re.search(r"^const MEDIA_CHANNEL_STATES = \{.*?^\};", source, re.M | re.S)
    return "\n".join([states[0], *(match[0] for match in definitions if match[1] in DELIVERY_FUNCTIONS)])


DOM_FIXTURE = r"""
const nodes = new Map();
function node(id) {
  if (!nodes.has(id)) {
    const attributes = new Map();
    nodes.set(id, {
      hidden: true, innerHTML: '', textContent: '', dataset: {},
      replaceChildren() { this.innerHTML = ''; },
      querySelectorAll: () => [], contains: () => false,
      setAttribute: (name, value) => attributes.set(name, value),
      removeAttribute: name => attributes.delete(name),
      hasAttribute: name => attributes.has(name),
      toggleAttribute(name, on = !attributes.has(name)) {
        if (on) attributes.set(name, '');
        else attributes.delete(name);
      },
    });
  }
  return nodes.get(id);
}
"""


DELIVERY_STUBS = r"""
  mediaFactoryRenderLinkedinPerformance() {}, mediaFactoryRenderStaleNotes() {},
  mediaThumbsReady() {}, mediaFactoryMatch: () => null,
  mediaFactoryStrip: pub => pub?.views == null ? '' : `<span>${pub.views} просмотров</span>`,
  mediaDayName: () => 'Сегодня', mediaTime: () => '15:00', mediaCarTag: () => 'В очереди',
  mediaCarThumb: () => '<span class="media-car-art">in</span>',
  mediaPostHead: () => '', mediaPluralViews: () => 'просмотров',
  MEDIA_CARS: { queued: ['В очереди', 'is-info'] },
  MEDIA_CHANNELS: ['linkedin', 'telegram', 'x', 'personal'],
  mediaFilterPublications() {}, mediaConsoleRender() {}, mediaConsoleClear() {}, mediaConsoleCover: () => '',
  mediaQueuePublicationRows: () => [], mediaArtCover: () => '', mediaScheduleData: {}, MC_LANES: {}, mcLanes: () => [], mediaPubPlace: pub => [pub.platform, 'singularity'], mcStart: text => text,
  MEDIA_DIGEST_LIMITS: { telegram: 10000, linkedin: 3000, x: 280 },
  mediaDigestCount: (channel, text) => text.length, mediaDigestDay: () => 'Сегодня',
  URL,
"""


CHANNEL_HARNESS = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const { script, items } = JSON.parse(fs.readFileSync(0, 'utf8'));
""" + DOM_FIXTURE + r"""
const publications = [
  { platform: 'x', title: 'X published', external_id: 'p1', id: 11, status: 'published', views: 101 },
  { platform: 'x', title: 'X legacy status', external_id: 'p4', id: 14, status: 'constructor' },
  { platform: 'linkedin', title: 'LinkedIn published', external_id: 'p2', id: 12, status: 'published', views: 102 },
  { platform: 'telegram', title: 'Telegram published', external_id: 'p3', id: 13, status: 'published',
    thumbnail_url: 'https://cdn4.telesco.pe/file/telegram-cover.jpg', views: 103 },
  { platform: 'telegram', title: 'Telegram duplicate digest', external_id: 'technoosingularity/20',
    id: 20, status: 'published', views: 9 },
];
let dialog = null;
const context = vm.createContext({
  document: { getElementById: node, querySelector: () => null },
  MEDIA_API: 'news', mediaChannel: 'x',
  mediaDigestEdits: new Map(),
  mediaDigests: { items: [{ id: 22, telegram: { message_id: 20, text: 'Telegram digest', state: 'sent' } }] },
  mediaChannelPosts: [
    { id: 21, title: 'Telegram scheduled', text: 'Telegram message body', state: 'scheduled' },
    { id: 22, title: 'Telegram duplicate owner row', telegram_message_id: 20, state: 'sent' },
  ],
  mediaFactoryData: { editorial_previews: items, publications },
  mediaCars: [{ id: 'queued-1', title: 'LinkedIn queued', kind: 'queued' }],
  mediaOwnerDenied: false,
  mediaFactoryStale: false,
  mediaDialogShow(title, html) { dialog = { title, html }; },
""" + DELIVERY_STUBS + r"""
});
vm.runInContext(script, context);
context.mediaFactoryRenderPanels();
context.mediaRenderPublicationFeed();
const rows = node('media-publication-list').innerHTML.split(/(?=<li class="media-card)/);
const channelRows = channel => rows.filter(row => row.includes(`data-publication-channel="${channel}"`)).join('');
const cards = {
  x: channelRows('x'),
  linkedin: channelRows('linkedin'),
  telegram: channelRows('telegram'),
  digest: context.mediaDigestHtml({ id: 31, editable: true, x: {
    state: 'draft', text: 'X digest body', due_at: '2026-12-11T16:00:00Z',
  } }, 'x').html,
};
context.mediaOpenEditorialPreview(1, {});
const wrongChannel = dialog;
context.mediaOpenEditorialPreview(0, {});
const opened = dialog;
context.mediaChannel = 'linkedin';
context.mediaOpenEditorialPreview(1, {});
const openedLinkedin = dialog;
context.mediaChannel = 'x';
context.mediaOwnerDenied = true;
dialog = null;
context.mediaOpenEditorialPreview(0, {});
const denied = context.mediaEditorialCards('x');
const deniedDialog = dialog;
context.mediaOwnerDenied = false;
context.mediaFactoryStale = true;
const stale = context.mediaEditorialCards('x');
process.stdout.write(JSON.stringify({ cards, wrongChannel, opened, openedLinkedin, denied, deniedDialog, stale }));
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
                            "text": "Full edition\n\nThree concrete stories.",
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
                    "text": "Full edition\n\nThree concrete stories.",
                },
            ],
        )
        self.assertEqual(
            {key: value for key, value in result.items() if key != "editorial_previews"},
            {key: value for key, value in baseline.items() if key != "editorial_previews"},
        )
        self.assertEqual(self.previews.read_bytes(), unchanged_file)

    def test_editorial_cover_uses_saved_telegram_post_even_in_platform_filtered_overview(self):
        source_id = "technoosingularity/1239"
        image = "https://cdn4.telesco.pe/file/cover.jpg"
        for external_id, thumbnail in (
            (source_id, image),
            ("technoosingularity/1240", "https://example.com/image.jpg"),
        ):
            post = media_factory.create_publication(
                {"platform": "telegram", "external_id": external_id, "title": "Source post"},
                db_path=self.db,
            )
            with closing(media_factory.open_db(self.db)) as conn, conn:
                conn.execute(
                    "INSERT INTO telegram_post_images (publication_id, thumbnail_url) VALUES (?, ?)",
                    (post["id"], thumbnail),
                )
        self.previews.write_text(json.dumps({"items": [
            {"platform": "x", "account": "@example", "title": "First", "text": "Draft", "cover_post": source_id},
            {"platform": "x", "account": "@example", "title": "Second", "text": "Draft",
             "cover_post": "technoosingularity/1240", "thumbnail_url": image},
        ]}), encoding="utf-8")
        previews = media_factory.overview(platform="x", db_path=self.db)["editorial_previews"]
        self.assertEqual(previews[0]["thumbnail_url"], image)
        self.assertNotIn("thumbnail_url", previews[1])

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

    def test_page_has_no_standalone_editorial_preview_panel(self):
        source = PAGE.read_text(encoding="utf-8")
        self.assertIsNone(re.search(r'id="media-editorial-previews"', source))

    @unittest.skipIf(shutil.which("node") is None, "node is not installed")
    def test_delivery_lists_use_shared_cards_and_open_private_draft_read_only(self):
        source = PAGE.read_text(encoding="utf-8")
        result = subprocess.run(
            ["node", "-e", CHANNEL_HARNESS],
            input=json.dumps(
                {
                    "script": delivery_script(source),
                    "items": [
                        {
                            "platform": "x",
                            "account": "@example",
                            "title": "Short edition",
                            "text": "Short edition\n\nDraft <script>alert(1)</script> & more.",
                        },
                        {
                            "platform": "linkedin",
                            "account": "Example Studio",
                            "title": "Full edition",
                            "text": "Full edition\n\nThree concrete stories.",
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
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        states = json.loads(result.stdout)
        cards = states["cards"]
        for channel in cards:
            with self.subTest(channel=channel):
                self.assertIn('class="media-card-open"', cards[channel])
                self.assertIn('class="media-car-title"', cards[channel])
                self.assertIn('class="media-car-tag media-chip ', cards[channel])
        self.assertIn('data-editorial-open="0"', cards["x"])
        self.assertIn("Short edition", cards["x"])
        self.assertIn("X published", cards["x"])
        self.assertIn("X legacy status", cards["x"])
        self.assertIn("Draft &lt;script&gt;", cards["x"])
        self.assertNotIn("<script>", cards["x"])
        self.assertNotIn("Full edition", cards["x"])
        self.assertIn('data-editorial-open="1"', cards["linkedin"])
        self.assertIn("Full edition", cards["linkedin"])
        self.assertIn("Example Studio", states["openedLinkedin"]["html"])
        self.assertIn("LinkedIn queued", cards["linkedin"])
        self.assertNotIn("Short edition", cards["linkedin"])
        self.assertIn("Three concrete stories.", cards["linkedin"])
        self.assertIn("LinkedIn published", cards["linkedin"])
        self.assertIn("https://cdn4.telesco.pe/file/telegram-cover.jpg", cards["telegram"])
        self.assertIn("103 просмотров", cards["telegram"])
        self.assertNotIn("Other edition", cards["telegram"])
        self.assertIn("Telegram scheduled", cards["telegram"])
        self.assertIn("В плане", cards["telegram"])
        self.assertIn("Telegram message body", cards["telegram"])
        self.assertIn("Telegram digest", cards["telegram"])
        self.assertIn("9 просмотров", cards["telegram"])
        self.assertNotIn("Telegram duplicate", cards["telegram"])
        self.assertIn("X digest body", cards["digest"])
        self.assertIn('data-digest-decide="yes"', cards["digest"])
        summary, separator, details = cards["digest"].partition("</summary>")
        self.assertTrue(separator)
        self.assertNotIn("data-digest-decide", summary)
        self.assertIn('data-digest-decide="yes"', details)
        self.assertIsNone(states["wrongChannel"])
        self.assertEqual(states["opened"]["title"], "Short edition")
        self.assertIn("Draft &lt;script&gt;alert(1)&lt;/script&gt; &amp; more.", states["opened"]["html"])
        self.assertNotIn("<script", states["opened"]["html"])
        self.assertNotRegex(states["opened"]["html"], r"<(?:button|form|input|textarea)\b")
        self.assertEqual(states["denied"], [])
        self.assertIsNone(states["deniedDialog"])
        self.assertEqual(states["stale"], [])
