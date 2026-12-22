"""«Медиа → Рост → Вручную» in a real browser. All posts and numbers here are test data."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_media_publication_feed import PAGE, has_playwright

SCRIPT = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium } = require('playwright');

const pageSource = fs.readFileSync(process.argv[2], 'utf8');
const weeks = ['2026-12-14', '2026-12-07', '2026-11-30', '2026-11-23'];
const growth = { updated_at: null, metrics_state: 'empty', publications_state: 'ready', weeks, experiments: [], groups: [],
  brands: ['ai-singularity', 'art-euphoria'].map(brand => ({ brand, posts: 0, missing: 0, experiment: null,
    stats: Object.fromEntries(['reach', 'impressions', 'follows', 'saves', 'comments'].map(key => [key, { value: null, count: 0, eligible: 0 }])),
    comparison: { reel: { median: null, n: 0 }, carousel: { median: null, n: 0 } } })) };
const empty = { value: null, count: 0, eligible: 0 };
const net = (network, posts, stats = {}) => ({ network, name: null, url: null, posts, measured: posts,
  stats: { views: empty, reactions: empty, comments: empty, ...stats } });
const metrics = values => ({ views: null, reach: null, reactions: null, comments: null, shares: null, saves: null, follows: null, ...values });
const manual = {
  state: 'ready', period: 'current', weeks, updated_at: '2026-12-16T10:00:00Z', total: 2,
  networks: [net('linkedin', 1, { views: { value: 0, count: 1, eligible: 1 } }), net('instagram', 0), net('telegram', 1)],
  posts: [
    { id: 'mp-000000000001', network: 'linkedin', url: 'https://www.linkedin.com/posts/test-activity-1', title: 'Test zero post',
      published: '2026-12-15', measured_at: '2026-12-16T10:00:00Z', source: 'hand', measurements: 1, metrics: metrics({ views: 0 }) },
    { id: 'mp-000000000002', network: 'telegram', url: null, title: 'Test post without numbers',
      published: '2026-12-14', measured_at: null, source: null, measurements: 0, metrics: metrics({}) },
  ],
};

async function check(browser, width) {
  const page = await browser.newPage({ viewport: { width, height: 900 } });
  await page.addInitScript(() => { try { localStorage.setItem('media-view', 'growth'); } catch (_) {} });
  const errors = [];
  const manualCalls = [];
  const posted = [];
  page.on('pageerror', error => errors.push(error.message));
  try {
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.hostname !== 'dashboard.test') return route.abort();
      const json = (status, data) => route.fulfill({ status, json: data });
      if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: pageSource });
      if (url.pathname === '/api/media/growth') return json(200, growth);
      if (url.pathname === '/api/media/manual') {
        manualCalls.push(route.request().method());
        if (route.request().method() === 'POST') {
          posted.push(route.request().postDataJSON());
          return json(200, { post: manual.posts[0], reused: false });
        }
        return json(200, manual);
      }
      return json(404, {});
    });
    await page.goto('http://dashboard.test/?tab=media');
    await page.waitForSelector('#mg-results .mg-brand', { timeout: 8000 });

    // By default «Рост» is the autoposting report, as before; manual numbers are not even fetched.
    assert.equal(await page.locator('[data-mg-mode="auto"]').getAttribute('aria-pressed'), 'true');
    assert(await page.locator('#mg-manual').isHidden());
    assert.equal(manualCalls.length, 0);

    await page.locator('[data-mg-mode="manual"]').click();
    await page.waitForSelector('#mgm-results .mg-brand', { timeout: 5000 });
    assert(await page.locator('#mg-auto').isHidden());
    assert.equal(await page.locator('#mgm-results .mg-brand').count(), 3);
    const linkedin = page.locator('#mgm-results .mg-brand').first();
    assert.deepEqual(await linkedin.locator('dd').allInnerTexts(), ['0', '—', '—'], 'a real zero stays 0');
    const instagram = page.locator('#mgm-results .mg-brand').nth(1);
    assert.deepEqual(await instagram.locator('dd').allInnerTexts(), ['—', '—', '—'], 'unknown is a dash, never 0');
    const list = page.locator('#mgm-results .mg-list');
    assert.match(await list.innerText(), /Пока нет цифр/);

    await page.locator('[data-mg-add]:visible').click();
    const form = page.locator('[data-mg-manual-form="add"]');
    await form.waitFor();
    await form.locator('label:has(input[value="instagram"])').click();
    await form.locator('input[name="title"]').fill('Test new post');
    await form.locator('input[name="views"]').fill('1 200');
    await form.locator('input[name="comments"]').fill('0');
    await form.locator('button.is-pri').click();
    await page.waitForFunction(() => !document.getElementById('media-post-dialog').open);
    assert.equal(posted.length, 1);
    assert.deepEqual(posted[0].values, { views: 1200, comments: 0 }, 'only typed numbers are sent');
    assert.equal(posted[0].network, 'instagram');
    assert.equal(posted[0].action, 'add');

    await page.locator('[data-mg-measure]:visible').first().click();
    const update = page.locator('[data-mg-manual-form="measure"]');
    await update.waitFor();
    await update.locator('button.is-pri').click();
    assert.match(await update.locator('#mc-result').innerText(), /те же/);
    assert.equal(posted.length, 1, 'unchanged numbers are not saved again');
    await update.locator('[data-mc-cancel]').click();

    await page.locator('[data-mg-mode="auto"]').click();
    assert(await page.locator('#mg-manual').isHidden());
    assert(await page.locator('#mg-results .mg-brand').first().isVisible());
    assert.deepEqual(errors, [], 'Unexpected browser error');
  } finally {
    await page.close();
  }
}

(async () => {
  const executable = process.env.CHROME_EXE;
  const options = executable ? { executablePath: executable } : fs.existsSync(chromium.executablePath()) ? {} : { channel: 'chrome' };
  const browser = await chromium.launch(options);
  try {
    for (const width of [1440, 390]) await check(browser, width);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


@unittest.skipUnless(has_playwright(), "Playwright and Chromium are needed to render Media")
class MediaManualPageTest(unittest.TestCase):
    def test_manual_numbers_are_a_separate_view(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "media-manual-page.cjs"
            script.write_text(SCRIPT, encoding="utf-8")
            result = subprocess.run(["node", str(script), str(PAGE)], capture_output=True, text=True, timeout=90,
                                    env={**os.environ})
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
