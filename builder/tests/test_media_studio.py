"""Private studio drafts never share a queue with the publisher."""
from pathlib import Path
import subprocess
import unittest
import uuid

import test_media_channel_directory as directory
from test_media_console import ConsoleServer
from test_media_publication_feed import has_playwright

PATH = "/api/media/studio"


class StudioTest(unittest.TestCase):
    request = directory.MediaChannelDirectoryTest.request

    def post(self, action="create", rev=0, **extra):
        return self.request("POST", PATH, body=dict(self.draft, action=action, rev=rev, **extra))

    def setUp(self):
        directory.MediaChannelDirectoryTest.setUp(self)
        self.draft = dict(id=str(uuid.uuid4()), product="Brand", network="X", audience="Managers",
                          title="Demo", goal="Lead", scenes=["first", "demo", "action"])

    def test_owner_and_links(self):
        for method in ("GET", "POST"):
            self.assertEqual(self.request(method, PATH, owner=False, body={})["status"], 401)
        self.assertEqual(self.request("POST", PATH, origin="https://invalid.test", body={})["status"], 403)
        for link in ("javascript:alert(1)", "https://x@evil.test", "file:///tmp/x", "https://"):
            self.assertEqual(self.post(reference=link)["status"], 400)
        self.assertEqual(self.post(scenes=[""])["status"], 400)
        self.assertEqual(self.request(path=PATH)["json"]["items"], [])

    def test_directed_replacement_preserves_the_other_scenes(self):
        self.post()
        change = dict(index=1, feedback="Focus on demo", replacement="Updated demo")
        result = self.post("replace", 1, **change)["json"]
        self.assertEqual(result["versions"][1]["scenes"], ["first", "Updated demo", "action"])
        self.assertEqual(result["versions"][1]["feedback"], change["feedback"])
        self.assertEqual(self.post("replace", 1, **change)["status"], 409)
        self.assertEqual(self.post("replace", 2, **dict(change, index=-1))["status"], 400)

    def test_replay_conflict_history_metrics_and_isolation(self):
        self.assertEqual(self.post()["status"], 200)
        self.assertEqual(self.post()["status"], 409)
        self.assertEqual(self.post("comment", 1, feedback="revise")["status"], 200)
        self.assertEqual(self.post("approve", 2)["status"], 409)
        self.assertEqual(self.post("revise", 2)["status"], 400)
        self.assertEqual(self.post("revise", 2, scenes=["changed","demo","action"])["status"], 200)
        self.assertEqual(self.post("approve", 3)["status"], 200)
        self.assertEqual(self.post("metrics", 4, views=-1, clicks=0, leads=0, sales=0)["status"], 400)
        self.assertEqual(self.post("metrics", 4, views=10, clicks=0, leads=None, sales=None)["status"], 200)
        item, = self.request(path=PATH)["json"]["items"]
        self.assertTrue(item["approved"])
        past, current = item["versions"]
        self.assertEqual(past["scenes"][0], "first")
        self.assertEqual(current["feedback"], "revise")
        self.assertEqual(current["metrics"]["clicks"], 0)
        self.assertIsNone(current["metrics"]["leads"])
        self.assertFalse((self.factory / "factory.db").exists())
        self.assertEqual((self.factory / "factory.studio.sqlite").stat().st_mode & 0o777, 0o600)

    @unittest.skipUnless(has_playwright(), "Playwright is needed")
    def test_studio_ui(self):
        server = ConsoleServer(self.home)
        self.addCleanup(server.close)
        other = server.get
        other("/api/media/factory/schedule", {})

        def route(method, body=None):
            result = self.request(method, PATH, body=body)
            return result["status"], result["json"]

        server.get = lambda path, query: route("GET") if path == PATH else other(path, query)
        server.post = lambda path, body: route("POST", body) if path == PATH else (403, {})
        script = self.home / "studio.cjs"
        script.write_text(SCRIPT)
        result = subprocess.run(["node", str(script), server.url], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual({path for path, _ in server.requests}, {PATH})


SCRIPT = r"""
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({viewport:{width:1366,height:900}, reducedMotion:'reduce'});
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on('pageerror', err => errors.push(err.message));
  const shot = async name => {
    if (process.env.STUDIO_SHOTS) await page.screenshot({path:process.env.STUDIO_SHOTS+'/'+name+'.png'});
  };
  await page.goto(process.argv[2]);
  const studio = page.locator('#mc-studio');
  const tab = page.locator('[data-mc-view="studio"]');
  await tab.focus();
  await page.keyboard.press('Enter');
  await studio.locator('[data-do="sample"]').waitFor();
  await shot('welcome');
  await studio.locator('[data-do="sample"]').click();
  await studio.locator('[name=reference]').fill('https://example.test/clip');
  await studio.locator('[name=note]').fill('Сначала вопрос, затем результат на экране.');
  await studio.locator('[name=landing]').fill('https://example.test/demo?a=1');
  await studio.locator('form[data-action=create] button').click();
  await studio.locator('[name=feedback]').fill('Сначала покажи, что все заявки прочитаны');
  await studio.locator('form[data-action=comment] button').click();
  await studio.locator('[name=scene0]').fill('Анна взяла первую заявку. Лео — вторую. А третья?');
  await studio.locator('form[data-action=revise] button').click();
  await studio.locator('[data-compare]').waitFor();
  await page.reload();
  await studio.locator('[data-compare]').waitFor();
  assert.equal(await studio.locator('.is-different').count(),1);
  assert.equal(await studio.locator('img').count(),0);
  assert.match(await studio.locator('input[readonly]').inputValue(),/utm_content=v2/);
  assert(!await page.locator('#mc-new').isVisible());
  await shot('compare');
  if (process.env.STUDIO_VIDEO) {
    const download = page.waitForEvent('download', {timeout:30000});
    await studio.locator('[data-do=video]').click();
    await (await download).saveAs(process.env.STUDIO_VIDEO);
  }
  await studio.locator('[data-do=play]').click();
  await studio.locator('canvas').waitFor();
  await shot('play');
  await page.reload();
  await studio.locator('[data-compare]').waitFor();
  await page.setViewportSize({width:390,height:844});
  await shot('mobile');
  assert(await studio.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
  await studio.locator('[data-do=approve]').click();
  await studio.locator('.st-tag').filter({hasText:'принят'}).waitFor();
  await studio.locator('[name=feedback]').fill('Изменить призыв');
  await studio.locator('[name=edit]').selectOption('2');
  await studio.locator('[name=replacement]').fill('Оставьте заявку <img src=x>');
  await studio.locator('form[data-action=comment] button').click();
  await studio.locator('.st-tag').filter({hasText:'v3'}).waitFor();
  assert.equal(await studio.locator('img').count(),0);
  await page.route('**/api/media/studio',route=>route.fulfill({status:401, json:{}}));
  await page.locator('#media-refresh').click();
  await studio.getByText('Студия доступна владельцу.').waitFor();
  assert.equal(await studio.locator('.st-take').count(),0);
  await page.locator('[data-mc-view=console]').click();
  assert(!await studio.isVisible());
  assert.deepEqual(errors,[]);
  await browser.close();
})().catch(err=>{console.error(err); process.exit(1)});
"""
