"""Verify that Instagram drafts and their slide files stay in the owner preview."""
from __future__ import annotations

import base64
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from test_media_factory import SERVER
from test_media_publication_feed import PAGE, has_playwright


SLIDE_ENDPOINT = "/api/media/factory/carousel-slide"
OVERVIEW_ENDPOINT = "/api/media/factory"
PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNQ6jgDAAJGAXf1GcCGAAAAAElFTkSuQmCC"
)
DRAFT = {
    "platform": "instagram",
    "id": "gemini-style",
    "account": "AI Singularity",
    "title": "Заголовок",
    "text": "Подпись к карусели.",
    "slides": ["Первый кадр", "Второй кадр"],
}


class InstagramCarouselRoutesTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.db = self.root / "factory.db"
        environment = patch.dict(os.environ, {"CONTENT_FACTORY_DB": str(self.db)})
        environment.start()
        self.addCleanup(environment.stop)

    def write_drafts(self, *drafts):
        (self.root / "editorial-previews.json").write_text(
            json.dumps({"items": drafts}, ensure_ascii=False), encoding="utf-8"
        )

    def write_slide(self, draft_id, slide, content=PIXEL):
        directory = self.root / "instagram-carousels" / draft_id
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{slide:02d}.png"
        path.write_bytes(content)
        return path

    def get(self, path, *, owner, method="GET"):
        handler = SERVER.Handler.__new__(SERVER.Handler)
        handler.path, handler.command = path, method
        handler.headers = {"Host": "localhost:7777"}
        handler.extra_response_headers = None
        handler._decision_owner_authorized = lambda: owner
        handler.wfile = io.BytesIO()
        response = {"headers": {}}
        handler.send_response = lambda status: response.update(status=status)
        handler.send_header = lambda name, value: response["headers"].update({name.lower(): value})
        handler.end_headers = lambda: None
        handler.send_error = lambda status, *_: response.update(status=status)
        handler._json_response = lambda status, payload: response.update(status=status, json=payload)
        with patch.object(SERVER, "HOME", self.root):
            getattr(handler, "do_" + method)()
        response["bytes"] = handler.wfile.getvalue()
        return response

    def slide(self, draft_id, slide, *, owner=True):
        query = urlencode({"id": draft_id, "slide": slide})
        return self.get(f"{SLIDE_ENDPOINT}?{query}", owner=owner)

    def test_ac2_owner_reads_complete_manifest_and_ordered_pngs(self):
        self.write_drafts(DRAFT)
        self.write_slide(DRAFT["id"], 1)
        self.write_slide(DRAFT["id"], 2)

        overview = self.get(OVERVIEW_ENDPOINT, owner=True)
        self.assertEqual(overview["status"], 200)
        self.assertEqual(overview["json"]["editorial_previews"], [DRAFT])
        image = self.slide(DRAFT["id"], 2)
        self.assertEqual(image["status"], 200)
        self.assertEqual(image["headers"].get("content-type"), "image/png")
        self.assertIn("private", image["headers"].get("cache-control", ""))
        self.assertIn("no-store", image["headers"].get("cache-control", ""))
        self.assertEqual(image["bytes"], PIXEL)

    def test_ec1_anonymous_requests_cannot_read_manifest_or_slides(self):
        self.write_drafts(DRAFT)
        for slide in (1, 2):
            self.write_slide(DRAFT["id"], slide)
        self.assertEqual(self.get(OVERVIEW_ENDPOINT, owner=False)["status"], 401)
        result = self.slide(DRAFT["id"], 1, owner=False)
        self.assertEqual(result["status"], 401)
        self.assertEqual(result["bytes"], b"")

    def test_ec1_invalid_unlisted_or_out_of_range_slide_is_unavailable(self):
        self.write_drafts(DRAFT)
        for slide in (1, 2, 3):
            self.write_slide(DRAFT["id"], slide)
        self.write_slide("unlisted", 1)
        for draft_id, index in (
            ("../gemini-style", 1),
            ("unlisted", 1),
            (DRAFT["id"], 0),
            (DRAFT["id"], 3),
            (DRAFT["id"], "../01.png"),
        ):
            with self.subTest(draft_id=draft_id, index=index):
                result = self.slide(draft_id, index)
                self.assertIn(result["status"], (400, 404))
                self.assertEqual(result["bytes"], b"")
                self.assertNotIn(str(self.root), json.dumps(result.get("json", {})))

    def test_ec1_incomplete_draft_is_omitted_and_cannot_serve_a_slide(self):
        self.write_drafts(DRAFT)
        self.write_slide(DRAFT["id"], 1)
        overview = self.get(OVERVIEW_ENDPOINT, owner=True)
        self.assertEqual(overview["json"]["editorial_previews"], [])
        result = self.slide(DRAFT["id"], 1)
        self.assertEqual(result["status"], 404)
        self.assertEqual(result["bytes"], b"")

    def test_ec1_untrusted_image_or_symlink_is_omitted(self):
        self.write_drafts(DRAFT)
        first = self.write_slide(DRAFT["id"], 1)
        second = self.write_slide(DRAFT["id"], 2, b"not a PNG")
        for invalid_slide in ("file", "symlink"):
            with self.subTest(invalid_slide=invalid_slide):
                if invalid_slide == "symlink":
                    second.unlink()
                    second.symlink_to(first)
                self.assertEqual(self.get(OVERVIEW_ENDPOINT, owner=True)["json"]["editorial_previews"], [])
                self.assertEqual(self.slide(DRAFT["id"], 2)["status"], 404)

    def test_ec1_override_bundle_and_manifest_are_blocked_from_static_serving(self):
        self.write_drafts(DRAFT)
        first = self.write_slide(DRAFT["id"], 1)
        self.write_slide(DRAFT["id"], 2)
        (self.root / "slide-alias.png").symlink_to(first)
        (self.root / "unrelated.txt").write_text("public fixture")
        (first.parent / "outbound.png").symlink_to(self.root / "unrelated.txt")
        for method in ("GET", "HEAD"):
            for path in ("/" + first.relative_to(self.root).as_posix(), "/slide-alias.png",
                         "/instagram-carousels/", "/editorial-previews.json",
                         "/instagram-carousels/gemini-style/outbound.png"):
                with self.subTest(method=method, path=path):
                    result = self.get(path, owner=False, method=method)
                    self.assertEqual(result["status"], 403)
                    self.assertEqual(result["bytes"], b"")
        self.assertEqual(self.get("/unrelated.txt", owner=False)["status"], 200)


BROWSER_TEST = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium, webkit } = require('playwright');
const { draft, png, slideEndpoint } = JSON.parse(fs.readFileSync(process.argv[3]));
const html = fs.readFileSync(process.argv[2], 'utf8');

async function verify(browser, width) {
  const page = await browser.newPage({ viewport: { width, height: 900 } });
  await page.addInitScript(() => { try { localStorage.setItem('media-view', 'channels'); } catch (_) {} });
  const errors = [];
  const slides = [];
  const mutations = [];
  page.on('pageerror', error => errors.push(error.message));
  try {
    await page.route('**/*', route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.hostname !== 'dashboard.test') return route.abort();
      if (request.method() !== 'GET' && url.pathname.startsWith('/api/media/')) mutations.push(url.pathname);
      if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: html });
      if (url.pathname === '/api/media/factory') {
        const longCaption = { ...draft, text: draft.text + '\n\n' + 'Описание к выпуску. '.repeat(60) };
        return route.fulfill({ json: { state: 'ready', editorial_previews: [longCaption], publications: [] } });
      }
      if (url.pathname === slideEndpoint && url.searchParams.get('id') === draft.id) {
        slides.push(url.searchParams.get('slide'));
        return route.fulfill({ contentType: 'image/png', body: Buffer.from(png, 'base64') });
      }
      return route.fulfill({ status: 404, json: {} });
    });
    await page.goto('http://dashboard.test/?tab=media');
    await page.waitForSelector('#media-body[data-factory-ready]', { timeout: 5000 });
    const tab = page.locator('#media-tab-instagram');
    assert.equal(await tab.count(), 1, 'Instagram must have its own available tab');
    await tab.click();
    const feed = page.locator('#media-publication-list');
    const card = feed.locator('.media-card:visible').getByRole('button', { name: /Заголовок/ });
    assert.equal(await card.count(), 1, 'Instagram draft must be in the shared publication feed');
    const cover = card.locator('img');
    await cover.waitFor();
    assert(await cover.evaluate(async img => { await img.decode(); return img.naturalWidth > 0; }));
    assert.equal(slides[0], '1');

    await card.click();
    const dialog = page.locator('#media-post-dialog');
    assert(await dialog.isVisible());
    assert.match(await dialog.innerText(), /Подпись к карусели/);
    const previous = dialog.getByRole('button', { name: 'Предыдущий слайд', exact: true });
    const next = dialog.getByRole('button', { name: 'Следующий слайд', exact: true });
    const currentSlide = () => dialog.locator('img:visible');
    assert.equal(await currentSlide().getAttribute('alt'), 'Первый кадр');
    const slideBounds = await currentSlide().boundingBox();
    const nextBounds = await next.boundingBox();
    assert(nextBounds.y >= slideBounds.y + slideBounds.height, 'Slide navigation overlaps the image');
    assert.match(await dialog.innerText(), /1\s*\/\s*2/);
    await next.click();
    assert.equal(await currentSlide().getAttribute('alt'), 'Второй кадр');
    assert.match(await dialog.innerText(), /2\s*\/\s*2/);
    assert(await currentSlide().evaluate(async img => { await img.decode(); return img.naturalWidth > 0; }));
    assert(slides.includes('2'), 'The second slide must load from the owner image route');
    await previous.click();
    assert.equal(await currentSlide().getAttribute('alt'), 'Первый кадр');
    assert.equal(await dialog.getByRole('button', { name: /опубликовать|отправить|одобрить/i }).count(), 0);
    assert.deepEqual(mutations, []);
    assert.deepEqual(errors, []);
  } finally { await page.close(); }
}

(async () => {
  const engines = [[chromium, fs.existsSync(chromium.executablePath()) ? {} : { channel: 'chrome' }]];
  if (fs.existsSync(webkit.executablePath())) engines.push([webkit, {}]);
  for (const [engine, options] of engines) {
    const browser = await engine.launch(options);
    try { for (const width of [1440, 390]) await verify(browser, width); }
    finally { await browser.close(); }
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


@unittest.skipUnless(has_playwright(), "Playwright and Chromium are needed to render Media")
class InstagramCarouselPreviewTest(unittest.TestCase):
    def test_ac1_owner_can_read_and_turn_slides_in_the_existing_media_feed(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)
            script = path / "instagram-preview.cjs"
            script.write_text(BROWSER_TEST, encoding="utf-8")
            data = path / "fixture.json"
            data.write_text(json.dumps({
                "draft": DRAFT,
                "png": base64.b64encode(PIXEL).decode("ascii"),
                "slideEndpoint": SLIDE_ENDPOINT,
            }), encoding="utf-8")
            result = subprocess.run(
                ["node", str(script), str(PAGE), str(data)],
                capture_output=True, text=True, timeout=60,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
