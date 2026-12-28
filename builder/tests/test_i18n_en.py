"""RU / EN switch in Command Center (Max 2026-12-28 «добавь англ на команд центр»)."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import i18n_missing  # noqa: E402

from test_money_stats import PAGE, has_playwright  # noqa: E402

SCRIPT = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium } = require('playwright');

const html = fs.readFileSync(process.argv[2], 'utf8');
const label = page => page.locator('.cc-main-nav [data-tab-label="overview"]').textContent();

async function open(context) {
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.hostname !== 'dashboard.test') return route.abort();
    if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: html });
    return route.fulfill({ status: 404, json: {} });
  });
  await page.goto('http://dashboard.test/');
  await page.locator('#cc-lang-toggle').waitFor({ state: 'attached' });
  return { page, errors };
}

async function check(browser, viewport) {
  const context = await browser.newContext({ viewport });
  const { page, errors } = await open(context);
  // Russian stays the default.
  assert.equal(await page.evaluate(() => document.documentElement.lang), 'ru');
  assert.equal(await label(page), 'Обзор');
  assert.equal(await page.locator('#cc-lang-toggle span').textContent(), 'English');
  const ruTitle = await page.locator('h1').first().textContent();

  if (viewport.width < 700) {
    // On a phone the switch sits in the «Ещё» sheet, like the theme switch.
    await page.locator('#cc-more-tab').click();
    const row = page.locator('[data-more-proxy="cc-lang-toggle"]');
    assert.equal((await row.textContent()).trim(), 'English');
    await row.click();
    assert.equal((await row.textContent()).trim(), 'Русский');
    await page.locator('#cc-more-close').click();
  } else {
    await page.locator('#cc-lang-toggle').click();
  }
  assert.equal(await page.evaluate(() => document.documentElement.lang), 'en');
  assert.equal(await label(page), 'Overview');
  assert.equal(await page.locator('h1').first().textContent(), 'Hi, Max');
  assert.equal(await page.locator('#cc-lang-toggle span').textContent(), 'Русский');
  assert.equal(await page.locator('#cc-lang-toggle').getAttribute('aria-pressed'), 'true');
  assert.equal(await page.locator('#cc-ask-input').getAttribute('placeholder'), 'E.g.: what isn\'t working right now?');

  // Text written later by the page is translated too; unknown Russian (a task title) is left as written,
  // and a line that is only partly known is not turned into a Russian-English mix.
  await page.evaluate(() => {
    const box = document.createElement('div');
    box.id = 'i18n-probe';
    box.innerHTML = '<p id="a">Загружаю задачи…</p><p id="b">Починить кран на кухне</p><p id="c">Сделано · Починить кран</p><p id="d" title="Обновить">5</p>';
    document.body.append(box);
  });
  await page.waitForFunction(() => document.getElementById('a').textContent === 'Loading tasks…');
  assert.equal(await page.locator('#b').textContent(), 'Починить кран на кухне');
  assert.equal(await page.locator('#c').textContent(), 'Сделано · Починить кран');
  assert.equal(await page.locator('#d').getAttribute('title'), 'Refresh');
  await page.evaluate(() => { document.getElementById('a').textContent = 'Обновить'; });
  await page.waitForFunction(() => document.getElementById('a').textContent === 'Refresh');

  // Code that reads the DOM back gets the Russian source: the card editor must not save the English (review #432).
  const card = await page.evaluate(() => {
    const tag = [...document.querySelectorAll('[data-platform-id] .platform-tag')].find(el => /^[A-Za-z]/.test(el.textContent.trim()));
    if (!tag) return null;
    return { shown: tag.textContent.trim(), saved: platformEditCurrent(tag.closest('[data-platform-id]')).status };
  });
  assert.ok(card, 'a translated project card');
  assert.match(card.saved, /[А-Яа-яЁё]/);
  assert.notEqual(card.saved, card.shown);

  // Nodes the page throws away are let go (review #432): rebuild the probe many times, the set stays small.
  const kept = await page.evaluate(async () => {
    const box = document.getElementById('i18n-probe');
    for (let i = 0; i < 400; i += 1) {
      box.innerHTML = '<p>Загружаю задачи…</p>'.repeat(20);
      await new Promise(r => setTimeout(r, 0));
    }
    return window.ccI18n.touchedCount();
  });
  assert.ok(kept < 6000, `touched nodes kept: ${kept}`);

  // The choice survives a reload, and switching back restores the original Russian.
  await page.reload();
  await page.locator('#cc-lang-toggle').waitFor({ state: 'attached' });
  assert.equal(await label(page), 'Overview');
  await page.evaluate(() => document.getElementById('cc-lang-toggle').click());
  assert.equal(await label(page), 'Обзор');
  assert.equal(await page.locator('h1').first().textContent(), ruTitle);
  assert.equal(await page.evaluate(() => localStorage.getItem('command-center.lang.v1')), null);
  assert.deepEqual(errors, []);
  await context.close();
}

(async () => {
  const browser = await chromium.launch();
  try {
    await check(browser, { width: 1440, height: 900 });
    await check(browser, { width: 390, height: 844 });
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exit(1); });
"""


class I18nDictionaryTest(unittest.TestCase):
    def test_dictionary_and_switch_are_on_the_page(self):
        html = PAGE.read_text(encoding="utf-8")
        _, dictionary = i18n_missing.split_page(html)
        self.assertGreater(len(dictionary), 3000)
        self.assertEqual(dictionary["Обзор"], "Overview")
        self.assertTrue(all(isinstance(value, str) for value in dictionary.values()))
        self.assertIn('id="cc-lang-toggle"', html)
        self.assertIn('data-more-proxy="cc-lang-toggle"', html)

    def test_new_russian_text_gets_english(self):
        # A few new strings may wait for English; a large gap means the dictionary was forgotten.
        left = i18n_missing.missing(PAGE.read_text(encoding="utf-8"))
        self.assertLessEqual(len(left), 40, "Add English for these to CC_I18N_EN:\n" + "\n".join(left))


@unittest.skipUnless(has_playwright(), "Playwright and Chromium are needed to render the page")
class I18nSwitchTest(unittest.TestCase):
    def test_switch_translates_and_restores(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "i18n.cjs"
            script.write_text(SCRIPT, encoding="utf-8")
            result = subprocess.run(["node", str(script), str(PAGE)], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
