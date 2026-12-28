"""«Деньги» (Макс 26.12 и 28.12): день по умолчанию, карта дня, кубики, «на что ушло» за период, общий вид с соседними разделами."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_money_stats import PAGE, has_playwright

SCRIPT = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium } = require('playwright');

const html = fs.readFileSync(process.argv[2], 'utf8');
const today = '2025-01-08';  // среда
const shift = n => new Date(Date.parse(`${today}T00:00:00Z`) + n * 864e5).toISOString().slice(0, 10);
const clean = text => text.replace(/\s+/g, ' ').trim();
const op = (date, kind, amount, currency, merchant, category = '') => ({ date, time: '12:00', kind, amount, currency, merchant, category });
// 31 день: обычный день — 20 €, сегодня 40 €, позавчера пусто
const daily = Array.from({ length: 31 }, (_, i) => [shift(i - 30), i === 30 ? 40 : i === 28 ? 0 : 20]);
const sample = () => ({ state: 'ready', finance: {}, subscriptions: {}, spend: {
  as_of: today, updated_at: `${today}T11:00:00Z`, today: { EUR: 40 }, week: { EUR: 60 }, month: { EUR: 140 }, year: { EUR: 140 },
  daily: { EUR: daily }, month_categories: { EUR: [{ label: 'Fixture Month', amount: 140 }] }, period_start: '2025-01-01',
  period_ops: [op(today, 'purchase', 30, 'EUR', 'Fixture Shop', 'Покупки'), op(today, 'purchase', 10, 'EUR', 'fixture cafe', 'Еда'),
    op(today, 'refund', 5, 'EUR', 'Fixture Back', 'Покупки'), op(shift(-1), 'purchase', 20, 'EUR', 'Fixture Bus', 'Транспорт')],
} });
const withFx = () => {
  const data = sample();
  const totals = k => ({ today: 40 * k, week: 60 * k, month: 140 * k, year: 140 * k });
  data.spend.fx = { source: 'ЦБ РФ', rates: Object.fromEntries(daily.map(([day]) => [day, { EUR: 100, USD: 50 }])) };
  data.spend.totals_fx = { RUB: totals(100), EUR: totals(1) };
  return data;
};

async function open(browser, width, data) {
  const page = await browser.newPage({ viewport: { width, height: 900 } });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.clock.setFixedTime(new Date(`${today}T12:00:00Z`));
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.hostname !== 'dashboard.test') return route.abort();
    if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: html });
    if (url.pathname === '/api/money') return route.fulfill({ json: data });
    return route.fulfill({ status: 404, json: {} });
  });
  await page.goto('http://dashboard.test/?tab=money');
  await page.locator('#money-chart svg').waitFor();
  const text = async id => clean(await page.locator(`#money-${id}`).textContent());
  const cubes = () => page.locator('#money-chart g').evaluateAll(cols => cols.map(col =>
    [col.querySelectorAll('rect:not(.money-cube-none)').length, col.hasAttribute('data-on')]));
  const pick = key => page.locator(`#money-periods [data-money-period="${key}"]`).click();
  return { page, errors, text, cubes, pick };
}

async function check(browser, width) {
  const { page, errors, text, cubes, pick } = await open(browser, width, sample());
  // Открывается на дне: «траты за день, а не за неделю»
  assert.equal(await page.locator('#money-periods [aria-pressed="true"]').textContent(), 'День');
  assert.equal(await text('hero-caption'), 'Сегодня, 8 января');
  assert.equal(clean(await page.locator('#money-period-total b').textContent()), '40 €');
  assert.equal(await text('usual'), 'Вдвое больше обычного дняОбычно 20 € в день');
  // Семь дней кубиками по 5 €; подсвечен только сегодняшний; день без трат — пустая черта
  assert.match(await text('cube-note'), /^Один кубик: 5 €/);
  assert.deepEqual(await cubes(), [[4, false], [4, false], [4, false], [4, false], [0, false], [4, false], [8, true]]);
  assert.match(await text('chart'), /ср 8/);
  // «На что ушло» — за тот же день, возврат не считается тратой
  assert.equal(await text('split-cur'), 'за день · 40 €');
  assert.deepEqual((await page.locator('#money-legend > li').allTextContents()).map(clean), ['Покупки30 €', 'Еда10 €']);
  assert.deepEqual(await page.locator('#money-spend-ops .money-ico').allTextContents(), ['F', 'F', 'F']);

  await pick('week');
  assert.equal(await text('hero-caption'), 'Неделя с 6 января');
  assert.equal(await page.locator('#money-usual').isHidden(), true);
  assert.deepEqual((await cubes()).map(col => col[1]), [false, false, false, false, true, true, true], 'Lit columns are the days of the period');
  assert.equal(await text('split-cur'), 'за неделю · 60 €');
  await pick('month');
  assert.equal(await text('hero-caption'), 'Январь');
  assert.equal((await cubes()).filter(col => col[1]).length, 8);
  assert.equal(await text('split-cur'), 'за месяц · 140 €');

  // Макс 28.12 «в общем стиле»: карточка как на «Сегодня», а меню, вкладки, заголовок и фон не меняются при переходе
  const look = (selector, names) => page.locator(selector).first().evaluate((node, keys) => {
    const style = getComputedStyle(node);
    return keys.map(key => style[key]);
  }, names);
  const card = ['backgroundColor', 'borderTopColor', 'borderTopLeftRadius', 'boxShadow', 'color', 'fontFamily'];
  const shell = async () => [
    await look('body', ['backgroundColor', 'backgroundImage', 'fontFamily']), await look('.cc-side', ['backgroundColor', 'borderRightColor']),
    await look('#cc-group-subnav', ['backgroundColor', 'borderTopLeftRadius', 'marginBottom']), await look('#cc-ask-open', ['backgroundColor', 'position']),
    await look('.section.active .cc-page-title', ['color', 'fontSize', 'fontWeight', 'fontFamily'])];
  for (const theme of ['light', 'dark']) {
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    const money = { shell: await shell(), cards: [await look('.money-hero', card), await look('.money-flow', card), await look('.money-activity', card)] };
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true, `No sideways scroll at ${width}px`);
    await page.evaluate(() => showSection('work'));
    const plain = await page.evaluate(keys => {
      const node = Object.assign(document.createElement('div'), { className: 'td-card' });
      document.getElementById('section-work').append(node);
      const values = keys.map(key => getComputedStyle(node)[key]);
      node.remove();
      return values;
    }, card);
    assert.deepEqual(money.cards, [plain, plain, plain], `Cards look like «Сегодня», ${theme}`);
    assert.deepEqual(money.shell, await shell(), `Menu, tabs and title stay the same, ${theme} at ${width}px`);
    await page.evaluate(() => showSection('money'));
  }
  assert.deepEqual(errors, []);
  await page.close();
}

async function checkFx(browser) {
  // Кубики, «обычно» и «на что ушло» — в валюте крупной суммы и меняются вместе с ней
  const { page, errors, text, cubes } = await open(browser, 390, withFx());
  assert.equal(clean(await page.locator('#money-period-total b').textContent()), '4 000 ₽');
  assert.match(await text('cube-note'), /^Один кубик: 500 ₽/);
  assert.match(await text('usual'), /Обычно 2 000 ₽ в день$/);
  assert.equal(await text('split-cur'), 'за день · 4 000 ₽');
  await page.locator('#money-fx [data-money-fx="EUR"]').click();
  assert.match(await text('cube-note'), /^Один кубик: 5 €/);
  assert.equal((await cubes()).at(-1)[0], 8);
  assert.equal(await text('split-cur'), 'за день · 40 €');
  assert.deepEqual(errors, []);
  await page.close();
  // Нет курса на один из дней — кубики в исходной валюте, «обычного дня» нет
  const broken = withFx();
  delete broken.spend.fx.rates[shift(-3)];
  for (const [day] of daily) if (day <= shift(-3)) delete broken.spend.fx.rates[day];
  const other = await open(browser, 390, broken);
  assert.match(await other.text('cube-note'), /^Один кубик: 5 €/);
  assert.equal(await other.page.locator('#money-usual').isHidden(), true);
  assert.deepEqual(other.errors, []);
  await other.page.close();
}

(async () => {
  const browser = await chromium.launch();
  try {
    await Promise.all([1440, 1024, 800, 390, 360].map(width => check(browser, width)));
    await checkFx(browser);
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exit(1); });
"""


@unittest.skipUnless(has_playwright(), "Playwright and Chromium are needed to render Money")
class MoneyDayTest(unittest.TestCase):
    def test_day_card_cubes_and_split(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "money-day.cjs"
            script.write_text(SCRIPT, encoding="utf-8")
            result = subprocess.run(["node", str(script), str(PAGE)], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
