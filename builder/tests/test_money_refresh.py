"""Exercise the owner Money tab with synthetic responses in a browser."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_media_publication_feed import has_playwright


PAGE = Path(__file__).resolve().parents[1] / "mac-mini-dashboard" / "index.html"
SCRIPT = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { setTimeout: delay } = require('node:timers/promises');
const { chromium } = require('playwright');

const html = fs.readFileSync(process.argv[2], 'utf8');
const day = '2025-01-08';
const sample = merchant => ({
  state: 'ready',
  spend: {
    as_of: day,
    today: { EUR: 9 },
    week: { EUR: 70 },
    month: { EUR: 150.25, USD: 6 },
    prev_month_same_days: { EUR: 200, USD: 3 },
    year: { EUR: 310.5, USD: 20 },
    daily: { EUR: [[day, 9]], USD: [[day, 3]] },
    recent: [{ date: day, amount: 9, currency: 'EUR', kind: 'purchase', merchant }],
  },
  finance: {
    updated_at: `${day}T12:00:00Z`,
    sources: { sms: { ok: true }, applepay: { ok: true } },
    due: [
      { id: 'fixture-due', kind: 'invoice', status: 'due', title: 'Fixture bill', amount: 123456.78, currency: 'RUB' },
      { kind: 'card', status: 'check', title: 'Fixture check', amount: 19, currency: 'EUR' },
      { id: 'fixture-failed', kind: 'failed', status: 'check', title: 'Не прошла оплата: Fixture failed payment' },
      ...Array.from({ length: 5 }, (_, i) => ({
        id: `fixture-plan-${i}`, kind: 'autopay', status: i ? 'plan' : 'auto',
        title: `Fixture scheduled ${i + 1}`, amount: 7, currency: 'EUR', due: '2025-01-15',
      })),
    ],
    hidden: [{ id: 'fixture-hidden', title: 'Счёт за обслуживание расчётного счёта за ноябрь', mark: 'ignored' }],
    budget: { EUR: [{ category: 'Обслуживание расчётного счёта', spent: 123456, plan: 234567 }] },
  },
  subscriptions: {
    services: [
      { service: 'Fixture streaming', status: 'active', amount: 10, currency: 'EUR' },
      { service: 'Fixture failed payment', status: 'failed' },
      { service: 'Fixture failed backup', status: 'failed' },
    ],
    alerts: [
      { kind: 'failed', service: 'Fixture failed payment', text: 'Fixture failed charge' },
      { kind: 'renewal', service: 'Fixture renewal', text: 'Fixture due soon', date: day },
      { kind: 'price', service: 'Fixture price change', text: 'Fixture new price' },
    ],
    failures: [{ kind: 'failed', service: 'Fixture failed backup', text: 'Оплата не прошла' }],
  },
});
const operation = (date, time, kind, amount, currency, merchant) => ({ date, time, kind, amount, currency, merchant });
const grouped = [
  operation(day, '12:03', 'purchase', 0.1, 'EUR', 'Fixture Coffee'),
  ...Array.from({ length: 22 }, (_, index) => operation('2025-01-02', '', 'purchase', 1, 'EUR', `Fixture Older ${index + 1}`)),
  operation('2025-01-04', '14:05', 'refund', 2450, 'RUB', 'Fixture Refund Only'),
  operation(day, '9:05', 'refund', 0.05, 'EUR', 'Fixture Refund'),
  operation('2025-01-07', '18:22', 'transfer', 7, 'EUR', 'Fixture Transfer'),
  operation(day, '13:04', 'income', 15, 'EUR', 'Fixture Income'),
  operation('2025-02-31', '', 'purchase', 2, '', 'Fixture Unknown Date'),
  operation(day, '12:04', 'purchase', 0.2, 'EUR', 'Fixture Shop'),
  operation(day, '18:35', 'cash', 9, 'USD', 'Fixture Cash'),
];

async function until(check, message) {
  for (let attempt = 0; attempt < 150; attempt++) {
    if (await check()) return;
    await delay(20);
  }
  assert.fail(message);
}

async function check(browser, width) {
  const page = await browser.newPage({ viewport: { width, height: 900 } });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => {
    Object.defineProperty(document, 'hidden', { get: () => Boolean(window.testHidden) });
  });
  const pending = [], marks = [];
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.hostname !== 'dashboard.test') return route.abort();
    if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: html });
    if (url.pathname === '/api/money') { pending.push(route); return; }
    if (url.pathname === '/api/money/mark') { marks.push(route); return; }
    return route.fulfill({ status: 404, json: {} });
  });
  const body = page.locator('#money-body');
  const ops = page.locator('#money-spend-ops');
  const archive = page.locator('#money-archive');
  const attention = page.locator('#money-attention');
  const archiveSummary = archive.locator(':scope > summary');
  const archiveIds = ['planned', 'budget', 'legend', 'subs', 'agent', 'archive-alerts'];
  const periodTotal = page.locator('#money-period-total');
  const period = key => page.locator(`#money-periods [data-money-period="${key}"]`);
  const selectPeriod = key => period(key).evaluate(button => { button.focus(); button.click(); });
  const totals = () => periodTotal.locator('b').allTextContents();
  const render = merchant => until(async () => (await ops.textContent()).includes(merchant), `Missing ${merchant}`);
  const calls = expected => until(() => pending.length >= expected, `Expected ${expected} requests`).then(() => assert.equal(pending.length, expected));
  const show = section => page.evaluate(section => showSection(section), section);
  const visible = value => page.evaluate(value => {
    window.testHidden = !value;
    document.dispatchEvent(new Event('visibilitychange'));
  }, value);
  const rotate = () => page.clock.fastForward(10001);

  try {
    const initialTime = new Date('2025-01-08T12:00:00Z');
    await page.clock.install({ time: initialTime });
    await page.clock.pauseAt(new Date(initialTime.valueOf() + 1000));
    await page.goto('http://dashboard.test/?tab=money');
    await page.clock.runFor(1);
    await calls(1);
    assert.equal(await body.isVisible(), false);
    await pending[0].fulfill({ json: sample('Fixture One') });
    await render('Fixture One');
    assert.equal(await body.isVisible(), true);
    assert.equal(await body.locator(':scope > :first-child').getAttribute('aria-labelledby'), 'money-ops-title');
    for (const card of [ops.locator('..'), attention, archive]) {
      assert.equal(await card.evaluate(node => node.clientWidth === node.parentElement.clientWidth - 2), true);
    }
    const buttonsFit = await page.locator('#money-due [data-status="due"] .money-due-acts').evaluate(actions => {
      const bounds = actions.getBoundingClientRect();
      const amount = actions.closest('li').querySelector('.money-due-right').getBoundingClientRect();
      return [...actions.querySelectorAll('button')].map(button => {
        const rect = button.getBoundingClientRect();
        return rect.left >= bounds.left && rect.right <= bounds.right + 0.5
          && (rect.top >= amount.bottom || rect.right <= amount.left);
      });
    });
    assert.deepEqual(buttonsFit, [true, true], `Payment buttons at ${width}px`);
    assert.equal(await attention.isVisible(), true);
    assert.match(await attention.textContent(), /Fixture check/);
    assert.doesNotMatch(await attention.textContent(), /Fixture scheduled|Fixture renewal|Fixture price change/);
    assert.deepEqual(await attention.locator('#money-alerts b').allTextContents(), ['Fixture failed backup']);
    assert.equal(await attention.locator('#money-due [data-id="fixture-failed"][data-money-mark="paid"]').isVisible(), true);
    assert.equal(await archive.evaluate(details => details.open), false);
    for (const id of archiveIds) assert.equal(await archive.locator(`#money-${id}`).isVisible(), false);
    assert.equal(await page.locator('#money-chart').isVisible(), false);
    assert.equal(await period('month').getAttribute('aria-pressed'), 'true');
    assert.deepEqual(await totals(), ['150,25 €', '6 $']);
    await archiveSummary.evaluate(summary => summary.click());
    assert.equal(await archive.locator('#money-hero-compare b').textContent(), '-25% · EUR');
    assert.equal(await archive.locator('#money-budget').isVisible(), true);
    assert.equal(await archive.locator('#money-budget .money-budget-row').evaluate(row => {
      const bounds = row.closest('article').getBoundingClientRect();
      return [...row.querySelectorAll('span')].every(label => {
        const range = document.createRange();
        range.selectNodeContents(label);
        const text = range.getBoundingClientRect();
        return text.left >= bounds.left - 0.5 && text.right <= bounds.right + 0.5;
      });
    }), true, `Budget text at ${width}px`);
    assert.equal(await archive.locator('#money-subs').isVisible(), true);
    assert.deepEqual(await archive.locator('#money-archive-alerts b').allTextContents(), ['Fixture renewal', 'Fixture price change']);
    const plannedFold = archive.locator('[data-money-fold="money-planned"]');
    assert.equal(await plannedFold.getAttribute('aria-expanded'), 'false');
    assert.equal(await archive.locator('#money-planned > li:visible').count(), 4);
    await plannedFold.evaluate(button => button.click());
    assert.equal(await plannedFold.getAttribute('aria-expanded'), 'true');
    assert.equal(await archive.locator('#money-planned > li:visible').count(), 5);
    await until(() => page.locator('#money-chart svg').count(), 'Archive chart did not render');
    assert.equal(await page.locator('#money-chart').evaluate(chart =>
      chart.firstElementChild.viewBox.baseVal.width === Math.max(280, chart.clientWidth)), true);

    const week = page.locator('#money-range [data-days="7"]');
    const usd = page.locator('#money-cur [data-cur="USD"]');
    await week.evaluate(button => button.click());
    await usd.evaluate(button => { button.focus(); button.click(); });
    await selectPeriod('week');
    await rotate();
    await calls(2);
    assert.equal(await body.isVisible(), true);
    await pending[1].fulfill({ json: sample('Fixture Two') });
    await render('Fixture Two');
    assert.equal(await plannedFold.getAttribute('aria-expanded'), 'true');
    assert.equal(await week.getAttribute('aria-pressed'), 'true');
    assert.equal(await usd.getAttribute('aria-pressed'), 'true');
    assert.equal(await archive.locator('#money-hero-compare b').textContent(), '+100% · USD');
    assert.equal(await period('week').getAttribute('aria-pressed'), 'true');
    assert.equal(await period('week').evaluate(button => button === document.activeElement), true);
    assert.deepEqual(await totals(), ['70 €']);

    await rotate();
    await calls(3);
    await visible(false);
    assert.equal(await ops.textContent(), '');
    assert.equal(await periodTotal.textContent(), '');
    await rotate();
    assert.equal(pending.length, 3);
    await visible(true);
    await calls(4);
    await pending[2].fulfill({ json: sample('Obsolete Response') }).catch(() => {});
    await pending[3].fulfill({ status: 401, json: { state: 'owner_required' } });
    await until(async () => (await page.locator('#money-state').textContent()).includes('только для владельца'), 'Missing denial');
    assert.equal(await body.isVisible(), false);
    assert.equal(await ops.textContent(), '');
    for (const id of archiveIds) assert.equal(await archive.locator(`#money-${id}`).textContent(), '');
    assert.equal(await body.locator('[data-money-fold]').count(), 0);
    assert.equal(await page.evaluate(() => moneyData), null);

    await rotate();
    await calls(5);
    await pending[4].fulfill({ json: sample('Fixture Recovery') });
    await render('Fixture Recovery');
    await show('telephony');
    await rotate();
    assert.equal(pending.length, 5);
    assert.equal(await ops.textContent(), '');
    await show('money');
    await calls(6);
    await pending[5].fulfill({ status: 500, json: {} });
    await until(async () => (await page.locator('#money-state').textContent()).includes('не загрузились'), 'Missing error');
    assert.equal(await body.isVisible(), false);

    await rotate();
    await calls(7);
    await pending[6].fulfill({ json: sample('Fixture Before Mark') });
    await render('Fixture Before Mark');
    await rotate();
    await calls(8);
    const mark = page.locator('#money-due [data-id="fixture-due"][data-money-mark="paid"]');
    await mark.evaluate(button => button.click());
    await until(() => marks.length === 1, 'Missing mark request');
    assert.deepEqual(marks[0].request().postDataJSON(), { id: 'fixture-due', status: 'paid' });
    await marks[0].fulfill({ json: { ok: true } });
    await calls(9);
    assert.equal(await mark.isDisabled(), true);
    await pending[7].fulfill({ json: sample('Obsolete Mark Response') }).catch(() => {});
    await pending[8].fulfill({ json: sample('Fixture After Mark') });
    await render('Fixture After Mark');
    await until(async () => !(await mark.isDisabled()), 'Mark button did not recover');

    await rotate();
    await calls(10);
    await mark.evaluate(button => button.click());
    await until(() => marks.length === 2, 'Missing second mark request');
    await marks[1].fulfill({ status: 401, json: { state: 'owner_required' } });
    await until(async () => !(await body.isVisible()), 'Denied mark kept the owner panel visible');
    await pending[9].fulfill({ json: sample('Obsolete Owner Response') }).catch(() => {});
    assert.equal(await ops.textContent(), '');
    assert.equal(await page.evaluate(() => moneyData), null);

    await rotate();
    await calls(11);
    await pending[10].fulfill({ json: sample('Fixture Before Focus') });
    await render('Fixture Before Focus');
    const hidden = page.locator('#money-hidden');
    await hidden.evaluate(details => { details.open = true; });
    const restore = hidden.getByRole('button', { name: 'Вернуть' });
    assert.equal(await restore.isVisible(), true);
    assert.equal(await restore.evaluate(button => {
      const row = button.closest('li').getBoundingClientRect();
      const control = button.getBoundingClientRect();
      return control.left >= row.left && control.right <= row.right + 0.5 && control.right <= innerWidth;
    }), true, `Restore button at ${width}px`);
    await mark.evaluate(button => button.focus());
    await rotate();
    await calls(12);
    const withFocus = sample('Fixture With Focus');
    const failed = withFocus.finance.due.find(row => row.id === 'fixture-failed');
    withFocus.finance.due = withFocus.finance.due.filter(row => row !== failed);
    withFocus.finance.hidden.push({ ...failed, mark: 'ignored' });
    await pending[11].fulfill({ json: withFocus });
    await render('Fixture With Focus');
    assert.equal(await mark.evaluate(button => document.activeElement === button), true);
    assert.equal(await hidden.locator('[data-id="fixture-failed"][data-money-mark="open"]').isVisible(), true);
    assert.doesNotMatch(await attention.textContent(), /Fixture failed payment/);
    assert.match(await attention.textContent(), /Fixture failed backup/);

    await rotate();
    await calls(13);
    const absentFinance = sample('Fixture Without Finance');
    absentFinance.finance = { updated_at: null, hidden: [] };
    absentFinance.subscriptions = {};
    await pending[12].fulfill({ json: absentFinance });
    await render('Fixture Without Finance');
    assert.equal(await hidden.isVisible(), false);
    assert.equal(await attention.isVisible(), false);
    assert.equal(await hidden.locator('#money-hidden-list').textContent(), '');
    assert.equal(await hidden.locator('#money-hidden-sum').textContent(), '');

    await rotate();
    await calls(14);
    const history = sample('Fixture History');
    history.spend.recent = grouped;
    history.spend.recent_capped = true;
    history.spend.month.RUB = -2450;
    await pending[13].fulfill({ json: history });
    await render('Fixture Shop');
    assert.equal(await ops.locator('.money-ops-day').count(), 2);
    assert.equal(await page.locator('#money-ops-note').textContent(), 'Операций без даты: 1');
    await selectPeriod('today');
    assert.equal(await ops.locator('.money-ops-day').count(), 1);
    assert.deepEqual(await totals(), ['9 €']);
    await selectPeriod('month');
    await render('Fixture Older 22');
    const dayGroups = ops.locator(':scope > .money-ops-day');
    assert.deepEqual(await dayGroups.locator('h4').allTextContents(),
      ['Сегодня, 8 января', 'Вчера, 7 января', '4 января', '2 января']);
    assert.equal(await dayGroups.locator('.money-day-ops > li').count(), 29);
    assert.deepEqual(await dayGroups.first().locator('.money-op-main b').allTextContents(),
      ['Fixture Cash', 'Fixture Income', 'Fixture Shop', 'Fixture Coffee', 'Fixture Refund']);
    assert.deepEqual(await dayGroups.first().locator('.money-ops-day-totals .money-muted').allTextContents(), ['Расходы', 'Возвраты', 'Поступления']);
    assert.deepEqual(await dayGroups.first().locator('.money-ops-day-totals b').allTextContents(), ['9 $', '0,3 €', '+0,05 €', '+15 €']);
    assert.equal(await dayGroups.nth(1).locator('.money-ops-day-totals b').textContent(), '7 €');
    assert.deepEqual(await dayGroups.nth(2).locator('.money-ops-day-totals .money-muted').allTextContents(), ['Возвраты']);
    assert.match(await dayGroups.nth(2).locator('.money-ops-day-totals b').textContent(), /^\+2\s450 ₽$/);
    assert.equal(await dayGroups.last().locator('.money-ops-day-note').isVisible(), true);
    assert.equal(await dayGroups.locator('.money-ops-day-note').count(), 1);
    assert.match(await page.locator('#money-ops-note').textContent(), /30 последних/);
    assert.deepEqual(await periodTotal.locator('.money-muted').allTextContents(), ['Расходы за месяц с учётом возвратов', 'Возвраты сверх расходов']);
    assert.deepEqual((await totals()).map(text => text.replace(/\s+/g, ' ')), ['150,25 €', '6 $', '+2 450 ₽']);
    assert.match(await archive.locator('#money-hero-amount [data-credit] b').textContent(), /^\+2\s450 ₽$/);
    await selectPeriod('year');
    assert.deepEqual(await totals(), ['310,5 €', '20 $']);
    assert.equal(pending.length, 14);

    await rotate();
    await calls(15);
    const later = sample('Fixture Uncapped');
    later.spend.as_of = '2025-02-02';
    later.spend.year = { RUB: -2450 };
    later.spend.month = {};
    later.spend.today = { RUB: -1234567.89 };
    later.spend.week = { RUB: -1234567.89 };
    later.spend.recent.push(operation('2025-02-02', '17:02', 'purchase', 2, 'EUR', 'Fixture February'));
    for (const d of ['02', '03', '04']) later.spend.recent.push(operation(`2025-01-${d}`, '12:00', 'purchase', 1, 'EUR', `Fixture January ${d}`));
    later.spend.recent.push(operation('2025-01-05', '12:00', 'income', 40, 'EUR', 'Fixture Income Only'));
    await pending[14].fulfill({ json: later });
    await render('Fixture Uncapped');
    assert.equal(await period('year').getAttribute('aria-pressed'), 'true');
    assert.deepEqual(await periodTotal.locator('.money-muted').allTextContents(), ['Возвраты сверх расходов']);
    assert.match(await periodTotal.locator('b').textContent(), /^\+2\s450 ₽$/);
    const archiveAmounts = archive.locator('#money-today b, #money-week b');
    assert.deepEqual((await archiveAmounts.allTextContents()).map(text => text.replace(/\s+/g, ' ')),
      ['+1 234 567,89 ₽', '+1 234 567,89 ₽']);
    const amountsFit = await archiveAmounts.evaluateAll(amounts => amounts.map(amount => {
      const card = amount.closest('.money-chip').getBoundingClientRect();
      const range = document.createRange();
      range.selectNodeContents(amount);
      const text = range.getBoundingClientRect();
      return text.left >= card.left && text.right <= card.right + 0.5;
    }));
    assert.deepEqual(amountsFit, [true, true], `Archive amounts at ${width}px`);
    assert.equal(await dayGroups.count(), 6);
    assert.deepEqual(await dayGroups.filter({ hasText: 'Fixture Income Only' }).locator('.money-ops-day-totals .money-muted').allTextContents(), ['Поступления']);
    const historyFold = body.locator('[data-money-fold="money-spend-ops"]');
    assert.equal(await historyFold.getAttribute('aria-expanded'), 'false');
    assert.equal(await ops.locator('.money-ops-day:visible').count(), 4);
    await historyFold.evaluate(button => { button.focus(); button.click(); });
    assert.equal(await ops.locator('.money-ops-day:visible').count(), 6);
    assert.equal(await historyFold.evaluate(button => document.activeElement === button), true);
    await selectPeriod('month');
    assert.deepEqual(await totals(), ['0']);
    assert.equal(await historyFold.count(), 0);
    assert.deepEqual(await dayGroups.locator('time').evaluateAll(nodes => nodes.map(node => node.dateTime)), ['2025-02-02']);
    assert.equal(await dayGroups.locator('.money-ops-day-note').count(), 0);
    await selectPeriod('year');
    assert.equal(await historyFold.getAttribute('aria-expanded'), 'true');
    await historyFold.evaluate(button => button.click());
    assert.equal(await ops.locator('.money-ops-day:visible').count(), 4);

    await rotate();
    await calls(16);
    const legacy = sample('Fixture Legacy');
    delete legacy.spend.as_of;
    delete legacy.spend.year;
    legacy.spend.updated_at = `${day}T12:00:00+01:00`;
    await pending[15].fulfill({ json: legacy });
    await render('Fixture Legacy');
    await selectPeriod('year');
    assert.match(await periodTotal.textContent(), /Итог пока недоступен/);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
    assert.deepEqual(errors, []);
  } finally {
    await page.close();
  }
}

(async () => {
  const browser = await chromium.launch();
  try {
    for (const width of [1440, 390, 320]) await check(browser, width);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


@unittest.skipUnless(has_playwright(), "Playwright and Chromium are needed to render Money")
class MoneyRefreshTest(unittest.TestCase):
    def test_owner_panel_refreshes_only_while_visible(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "money-refresh.cjs"
            script.write_text(SCRIPT, encoding="utf-8")
            result = subprocess.run(
                ["node", str(script), str(PAGE)], capture_output=True, text=True, timeout=60
            )
        self.assertEqual(result.returncode, 0, result.stderr)
