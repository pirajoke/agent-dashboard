"""Verify the channel directory through its owner routes and static boundary."""
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_media_factory import SERVER
from test_media_publication_feed import PAGE, has_playwright


DIRECTORY = "/api/media/factory/channel-directory"
CHANNELS = [
    {
        "id": "singularity-x",
        "group": "singularity",
        "name": "AI Singularity · X",
        "platform": "x",
        "url": "https://x.com/example",
        "manage_url": "https://publish.buffer.com/channels/000000000000000000000001/schedule",
    },
    {
        "id": "mars",
        "group": "mars",
        "name": "Учебный канал",
        "platform": "",
        "url": "",
        "manage_url": "",
    },
    {
        "id": "personal-linkedin",
        "group": "personal",
        "name": "LinkedIn",
        "platform": "linkedin",
        "url": "https://www.linkedin.com/in/example/",
        "manage_url": "",
    },
]


class MediaChannelDirectoryTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.factory = self.home / "custom-media-location"
        self.factory.mkdir()
        self.directory = self.factory / "channel-directory.json"
        environment = patch.dict(os.environ, {"CONTENT_FACTORY_DB": str(self.factory / "factory.db")})
        environment.start()
        self.addCleanup(environment.stop)

    def seed(self, channels=CHANNELS):
        self.directory.write_text(json.dumps({"channels": channels}, ensure_ascii=False), encoding="utf-8")

    def request(self, method="GET", path=DIRECTORY, *, owner=True, body=None, origin=None):
        handler = SERVER.Handler.__new__(SERVER.Handler)
        handler.path, handler.command = path, method
        data = json.dumps(body).encode()
        handler.headers = {
            "Host": "localhost:7777",
            "Content-Type": "application/json",
            "Content-Length": str(len(data)),
        }
        if origin is not None:
            handler.headers["Origin"] = origin
        handler.rfile = io.BytesIO(data)
        handler.wfile = io.BytesIO()
        handler.extra_response_headers = None
        handler._decision_owner_authorized = lambda: owner
        response = {"headers": {}}
        handler.send_response = lambda status: response.update(status=status)
        handler.send_header = lambda key, value: response["headers"].update({key.lower(): value})
        handler.end_headers = lambda: None
        handler.send_error = lambda status, *_: response.update(status=status)
        handler._json_response = lambda status, payload: response.update(status=status, json=payload)
        with patch.object(SERVER, "HOME", self.home):
            getattr(handler, f"do_{method}")()
        response["bytes"] = handler.wfile.getvalue()
        return response

    def test_ac1_owner_can_read_channels_including_a_row_without_a_link(self):
        # A local record may contain operational fields that are not useful to the browser.
        self.seed([{**CHANNELS[0], "internal_note": "private operations note"}, *CHANNELS[1:]])
        result = self.request()

        self.assertEqual(result["status"], 200)
        self.assertEqual(result["json"], {"channels": CHANNELS})

    def test_ec1_missing_directory_yields_an_empty_list_without_creating_data(self):
        result = self.request()

        self.assertEqual(result["status"], 200)
        self.assertEqual(result["json"], {"channels": []})
        self.assertFalse(self.directory.exists())

    def test_err1_anonymous_cannot_read_or_change_the_directory(self):
        self.seed()
        previous = self.directory.read_bytes()
        result = self.request(owner=False)
        self.assertEqual(result["status"], 401)
        self.assertNotIn("channels", result.get("json", {}))
        denied = self.request("POST", owner=False, body={"id": "mars", "url": "https://t.me/example"})
        self.assertEqual(denied["status"], 401)
        self.assertEqual(self.directory.read_bytes(), previous)

    def test_err1_cross_origin_edit_is_rejected(self):
        self.seed()
        previous = self.directory.read_bytes()
        result = self.request(
            "POST", origin="https://unrelated.example", body={"id": "mars", "url": "https://t.me/example"}
        )

        self.assertEqual(result["status"], 403)
        self.assertEqual(self.directory.read_bytes(), previous)

    def test_ac2_owner_edit_persists_and_removes_the_old_channel_management_link(self):
        self.seed()
        url = "https://x.com/new_example"
        result = self.request("POST", body={"id": "singularity-x", "url": url})
        expected = {"channels": [{**CHANNELS[0], "url": url, "manage_url": ""}, *CHANNELS[1:]]}

        self.assertEqual(result["status"], 200)
        self.assertEqual(result["json"], expected)
        self.assertEqual(self.request()["json"], expected)
        self.assertEqual(json.loads(self.directory.read_bytes()), expected)

    def test_ac2_owner_can_add_and_clear_the_link_for_a_row(self):
        self.seed()
        url = "https://t.me/mars_example"
        add = self.request("POST", body={"id": "mars", "url": url})
        self.assertEqual(add["status"], 200)
        self.assertEqual(add["json"]["channels"][1]["url"], url)
        cleared = self.request("POST", body={"id": "mars", "url": ""})
        self.assertEqual(cleared["status"], 200)
        self.assertEqual(self.request()["json"]["channels"][1]["url"], "")

    def test_err2_invalid_links_leave_the_directory_byte_identical(self):
        self.seed()
        previous = self.directory.read_bytes()
        for url in (
            "javascript:alert(1)",
            "http://x.com/example",
            "https://user:password@x.com/example",
            "https://x.com.unrelated.example/example",
            "https://instagram.com/example",  # wrong social platform for this row
            3,
        ):
            with self.subTest(url=url):
                result = self.request("POST", body={"id": "singularity-x", "url": url})
                self.assertEqual(result["status"], 400)
                self.assertEqual(self.directory.read_bytes(), previous)

    def test_err2_unknown_channel_is_not_created_by_edit(self):
        self.seed()
        previous = self.directory.read_bytes()
        result = self.request("POST", body={"id": "unknown", "url": "https://x.com/example"})

        self.assertEqual(result["status"], 404)
        self.assertEqual(self.directory.read_bytes(), previous)

    def test_err3_static_routes_refuse_a_manifest_outside_the_default_private_directory(self):
        self.seed()
        (self.home / "directory-alias.json").symlink_to(self.directory)
        (self.home / "public.txt").write_text("public fixture", encoding="utf-8")
        for method in ("GET", "HEAD"):
            for path in ("/custom-media-location/channel-directory.json", "/directory-alias.json"):
                with self.subTest(method=method, path=path):
                    result = self.request(method, path, owner=False)
                    self.assertEqual(result["status"], 403)
                    self.assertEqual(result["bytes"], b"")
        self.assertEqual(self.request(path="/public.txt", owner=False)["status"], 200)


BROWSER_TEST = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium } = require('playwright');
const html = fs.readFileSync(process.argv[2], 'utf8');
const { channels, endpoint } = JSON.parse(fs.readFileSync(process.argv[3]));
const newUrl = 'https://t.me/mars_example';

(async () => {
  const browser = await chromium.launch(fs.existsSync(chromium.executablePath()) ? {} : { channel: 'chrome' });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 900 } });
    await page.addInitScript(() => { try { localStorage.setItem('media-view', 'channels'); } catch (_) {} });
    const errors = [];
    const mutations = [];
    page.on('pageerror', error => errors.push(error.message));
    let provideDirectory;
    const directoryReady = new Promise(resolve => { provideDirectory = resolve; });
    await page.route('**/*', async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.hostname !== 'dashboard.test') return route.abort();
      if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: html });
      if (url.pathname === endpoint) {
        if (request.method() === 'GET') {
          await directoryReady;
          return route.fulfill({ json: { channels } });
        }
        mutations.push(request.postDataJSON());
        return route.fulfill({
          json: { channels: channels.map(row => row.id === 'mars' ? { ...row, url: newUrl } : row) },
        });
      }
      return route.fulfill({ status: 503, json: { state: 'unavailable' } });
    });

    await page.goto('http://dashboard.test/?tab=media');
    assert.equal(await page.getByText('Учебный канал', { exact: true }).count(), 0);
    provideDirectory();

    const summary = page.locator('summary').filter({ hasText: /^Каналы(?:\s|$)/ }).first();
    await summary.waitFor({ timeout: 5000 });
    await summary.focus();
    const details = summary.locator('..');
    if (!(await details.evaluate(node => node.open))) await summary.press('Enter');
    await details.getByText('Учебный канал', { exact: true }).waitFor();
    assert.equal(
      await details.getByRole('link', { name: 'Buffer', exact: true }).getAttribute('href'),
      channels[0].manage_url
    );
    assert(await details.getByRole('link', { name: 'Открыть', exact: true }).evaluateAll(
      (links, url) => links.some(link => link.getAttribute('href') === url), channels[0].url
    ));

    await details.getByRole('button', { name: /Добавить ссылку/ }).click();
    await page.getByRole('textbox', { name: /ссылка/i }).fill(newUrl);
    await page.getByRole('button', { name: 'Сохранить', exact: true }).click();
    await details.locator(`a[href="${newUrl}"]`).waitFor();
    assert.deepEqual(mutations, [{ id: 'mars', url: newUrl }]);
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


@unittest.skipUnless(has_playwright(), "Playwright and Chromium are needed to render Media")
class MediaChannelDirectoryBrowserTest(unittest.TestCase):
    def test_ac3_owner_can_open_and_edit_the_directory_when_other_media_sources_fail(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)
            script = path / "channel-directory.cjs"
            script.write_text(BROWSER_TEST, encoding="utf-8")
            data = path / "fixture.json"
            data.write_text(json.dumps({"channels": CHANNELS, "endpoint": DIRECTORY}), encoding="utf-8")
            result = subprocess.run(
                ["node", str(script), str(PAGE), str(data)],
                capture_output=True, text=True, timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
