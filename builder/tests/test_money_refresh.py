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

const html = fs.readFileSync(process.argv[2], 'utf8')
  // Макс 25.12: вкладка открывается на «День»; эти проверки написаны для периода «Месяц» — как после нажатия «Месяц»
  .replace("moneyDays = 7, moneyCur = null, moneyPeriod = 'today'", "moneyDays = 31, moneyCur = null, moneyPeriod = 'month'")
  .replace('data-money-period="today" aria-pressed="true"', 'data-money-period="today" aria-pressed="false"')
  .replace('data-money-period="month" aria-pressed="false"', 'data-money-period="month" aria-pressed="true"')
  .replace('data-days="7" aria-pressed="true"', 'data-days="7" aria-pressed="false"')
  .replace('data-days="31" aria-pressed="false"', 'data-days="31" aria-pressed="true"');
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
  // 15.12: бюджет, кольцо, подписки, график и источники вынесены из архива в карточки пульта
  const cardIds = ['planned', 'budget', 'legend', 'subs', 'agent', 'archive-alerts', 'tips', 'delta',
    'kpi-today', 'kpi-week', 'kpi-income', 'kpi-subs', 'kpi-subs-note'];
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
    // Пульт: сверху hero с суммой периода; на широком экране справа колонка, на узком — одна колонка во всю ширину
    assert.equal(await body.locator('.money-card').first().getAttribute('aria-labelledby'), 'money-hero-title');
    assert.equal(await page.locator('.money-hero #money-period-total').count(), 1);
    const layout = await page.evaluate(() => {
      const box = document.getElementById('money-body').getBoundingClientRect();
      const cards = [...document.querySelectorAll('#money-body .money-card')].filter(card => card.getClientRects().length)
        .map(card => card.getBoundingClientRect());
      const hero = document.querySelector('.money-hero').getBoundingClientRect();
      const flow = document.querySelector('.money-flow').getBoundingClientRect();
      return {
        inside: cards.every(r => r.left >= box.left - 0.5 && r.right <= box.right + 0.5),
        full: cards.every(r => Math.abs(r.width - box.width) < 1),
        // Макс 28.12 «давай вбок»: сумма дня слева, график справа в одной полосе
        beside: flow.left >= hero.right - 0.5 && Math.abs(flow.top - hero.top) < 1 && hero.width < flow.width,
        heroFirst: cards.every(r => r.top >= hero.top - 0.5),
      };
    });
    assert.equal(layout.inside, true, `Cards inside at ${width}px`);
    assert.equal(layout.heroFirst, true, `Hero on top at ${width}px`);
    assert.equal(width > 1180 ? layout.beside : layout.full, true, `Console layout at ${width}px`);
    // Макс 28.12: «К оплате» живёт в разделе «Платежи», подписки — в «Подписках»
    await page.click('#money-views [data-money-view="payments"]');
    const buttonsFit = await page.locator('#money-due [data-status="due"] .money-due-acts').evaluate(actions => {
      const bounds = actions.getBoundingClientRect();
      const amount = actions.closest('li').querySelector('.money-due-right').getBoundingClientRect();
      return [...actions.querySelectorAll('button')].map(button => {
        const rect = button.getBoundingClientRect();
        return rect.left >= bounds.left && rect.right <= bounds.right + 0.5
          && (rect.top >= amount.bottom || rect.right <= amount.left || rect.left >= amount.right);  // ✓ и ✕ — под суммой или справа от неё
      });
    });
    assert.deepEqual(buttonsFit, [true, true], `Payment buttons at ${width}px`);
    assert.equal(await attention.isVisible(), true);
    assert.match(await attention.textContent(), /Fixture check/);
    assert.doesNotMatch(await attention.textContent(), /Fixture scheduled|Fixture renewal|Fixture price change/);
    assert.deepEqual(await attention.locator('#money-alerts b').allTextContents(), ['Fixture failed backup']);
    assert.equal(await attention.locator('#money-due [data-id="fixture-failed"][data-money-mark="paid"]').isVisible(), true);
    assert.equal(await page.locator('#money-budget').isVisible(), false, 'Budget stays in «Каждый день»');
    await page.click('#money-views [data-money-view="subs"]');
    assert.equal(await page.locator('#money-subs').isVisible(), true, 'subs');
    assert.equal(await page.locator('#money-due').isVisible(), false, 'Payments stay in «Платежи»');
    await page.click('#money-views [data-money-view="daily"]');
    assert.equal(await archive.evaluate(details => details.open), false);
    for (const id of ['budget', 'legend', 'agent']) assert.equal(await page.locator(`#money-${id}`).isVisible(), true, id);
    assert.equal(await page.locator('#money-chart').isVisible(), true);
    assert.equal(await archive.locator('#money-hero-compare').isVisible(), false);
    assert.equal(await period('month').getAttribute('aria-pressed'), 'true');
    assert.deepEqual(await totals(), ['150,25 €', '6 $']);
    await archiveSummary.evaluate(summary => summary.click());
    assert.equal(await archive.locator('#money-hero-compare b').textContent(), '-25% · EUR');
    assert.equal(await page.locator('#money-budget').isVisible(), true);
    assert.equal(await page.locator('#money-budget .money-budget-row').evaluate(row => {
      const bounds = row.closest('article').getBoundingClientRect();
      return [...row.querySelectorAll('span')].every(label => {
        const range = document.createRange();
        range.selectNodeContents(label);
        const text = range.getBoundingClientRect();
        return text.left >= bounds.left - 0.5 && text.right <= bounds.right + 0.5;
      });
    }), true, `Budget text at ${width}px`);
    await page.click('#money-views [data-money-view="subs"]');
    assert.equal(await page.locator('#money-subs').isVisible(), true);
    assert.deepEqual(await page.locator('#money-archive-alerts b').allTextContents(), ['Fixture renewal', 'Fixture price change']);
    await page.click('#money-views [data-money-view="payments"]');
    const plannedFold = page.locator('[data-money-fold="money-planned"]');
    assert.equal(await plannedFold.getAttribute('aria-expanded'), 'false');
    assert.equal(await page.locator('#money-planned > li:visible').count(), 4);
    await plannedFold.evaluate(button => button.click());
    assert.equal(await plannedFold.getAttribute('aria-expanded'), 'true');
    assert.equal(await page.locator('#money-planned > li:visible').count(), 5);
    await page.click('#money-views [data-money-view="daily"]');
    await until(() => page.locator('#money-chart svg').count(), 'Hero chart did not render');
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
    for (const id of cardIds) assert.equal(await page.locator(`#money-${id}`).textContent(), '');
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
    await page.click('#money-views [data-money-view="payments"]');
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
    await page.click('#money-views [data-money-view="daily"]');
    await selectPeriod('month');
    await render('Fixture Older 22');
    const dayGroups = ops.locator(':scope > .money-ops-day');
    assert.deepEqual(await dayGroups.locator('h4').allTextContents(),
      ['Сегодня, 8 января', 'Вчера, 7 января', '4 января', '2 января']);
    assert.equal(await dayGroups.locator('.money-day-ops > li').count(), 29);
    assert.deepEqual(await dayGroups.first().locator('.money-op-main b').allTextContents(),
      ['Fixture Cash', 'Fixture Income', 'Fixture Shop', 'Fixture Coffee', 'Fixture Refund']);
    assert.deepEqual(await dayGroups.first().locator('.money-ops-day-totals .money-muted').allTextContents(), ['Расходы', 'Возвраты', 'Поступления']);
    assert.deepEqual(await dayGroups.first().locator('.money-ops-day-totals b').allTextContents(), ['9 $', '0,30 €', '+0,05 €', '+15 €']);
    assert.equal(await dayGroups.nth(1).locator('.money-ops-day-totals b').textContent(), '7 €');
    assert.deepEqual(await dayGroups.nth(2).locator('.money-ops-day-totals .money-muted').allTextContents(), ['Возвраты']);
    assert.match(await dayGroups.nth(2).locator('.money-ops-day-totals b').textContent(), /^\+2\s450 ₽$/);
    assert.equal(await dayGroups.last().locator('.money-ops-day-note').isVisible(), true);
    assert.equal(await dayGroups.locator('.money-ops-day-note').count(), 1);
    assert.match(await page.locator('#money-ops-note').textContent(), /30 последних/);
    assert.deepEqual(await periodTotal.locator('.cc-visually-hidden').allTextContents(), ['Расходы за месяц с учётом возвратов', 'Возвраты сверх расходов']);
    assert.deepEqual((await totals()).map(text => text.replace(/\s+/g, ' ')), ['150,25 €', '6 $', '+2 450 ₽']);
    assert.match(await archive.locator('#money-hero-amount [data-credit] b').textContent(), /^\+2\s450 ₽$/);
    await selectPeriod('year');
    assert.deepEqual(await totals(), ['310,50 €', '20 $']);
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
    assert.deepEqual(await periodTotal.locator('.cc-visually-hidden').allTextContents(), ['Возвраты сверх расходов']);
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
    // Ревью #361, п. 3: операции месяца есть, итог пустой и не пересчитан — не «0», а «Итог пока недоступен»
    assert.deepEqual(await totals(), []);
    assert.match(await periodTotal.textContent(), /Итог пока недоступен/);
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


# Макс 15.12: переводы между своими, все операции периода порциями, свежесть источников.
PERIOD_SCRIPT = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { setTimeout: delay } = require('node:timers/promises');
const { chromium } = require('playwright');

const html = fs.readFileSync(process.argv[2], 'utf8')
  // Макс 25.12: вкладка открывается на «День»; эти проверки написаны для периода «Месяц» — как после нажатия «Месяц»
  .replace("moneyDays = 7, moneyCur = null, moneyPeriod = 'today'", "moneyDays = 31, moneyCur = null, moneyPeriod = 'month'")
  .replace('data-money-period="today" aria-pressed="true"', 'data-money-period="today" aria-pressed="false"')
  .replace('data-money-period="month" aria-pressed="false"', 'data-money-period="month" aria-pressed="true"')
  .replace('data-days="7" aria-pressed="true"', 'data-days="7" aria-pressed="false"')
  .replace('data-days="31" aria-pressed="false"', 'data-days="31" aria-pressed="true"');
const day = '2025-01-08';
const op = (date, time, kind, amount, currency, merchant, extra = {}) => ({ date, time, kind, amount, currency, merchant, ...extra });
const many = Array.from({ length: 120 }, (_, i) => {
  const date = `2025-01-${String(8 - (i % 8)).padStart(2, '0')}`;
  return op(date, `${String(10 + (i % 12)).padStart(2, '0')}:${String(i % 60).padStart(2, '0')}`, 'purchase', 1 + i, 'RUB', `Fixture Shop ${i + 1}`);
});
const own = op(day, '23:10', 'transfer', 7600, 'RUB', 'Т-Банк → Сбер', { internal: true });
const ownIn = op(day, '23:05', 'income', 7600, 'RUB', 'Сбер ← Т-Банк', { internal: true });
const sample = (extra = {}) => ({
  state: 'ready',
  spend: {
    as_of: day, today: { RUB: 300 }, week: { RUB: 5000 }, month: { RUB: 7260 }, year: { RUB: 7260 },
    recent: [own, ownIn, ...many.slice(0, 28)], recent_capped: true,
    period_start: '2025-01-01', period_ops: [own, ownIn, ...many], period_ops_capped: false,
    internal_totals: { today: { RUB: 7600 }, month: { RUB: 7600 } },
    sources: {
      sms: { state: 'ok', checked_at: '2025-01-08T11:10:00+01:00', last_op: '2025-01-08T11:00' },
      applepay: { state: 'stale', checked_at: '2025-01-05T09:00:00+01:00', last_op: '2025-01-05' },
      bank: { state: 'ok', checked_at: '2025-01-07T20:00:00+01:00', last_op: null },
      mail: { state: 'off', checked_at: null, last_op: null },
    },
    ...extra,
  },
  finance: { updated_at: null, hidden: [] },
  subscriptions: {},
});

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
  const pending = [];
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.hostname !== 'dashboard.test') return route.abort();
    if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: html });
    if (url.pathname === '/api/money') { pending.push(route); return; }
    return route.fulfill({ status: 404, json: {} });
  });
  const ops = page.locator('#money-spend-ops');
  const note = page.locator('#money-ops-note');
  const more = page.locator('#money-ops-more');
  const sources = page.locator('#money-sources');
  const periodTotal = page.locator('#money-period-total');
  const internalNote = page.locator('#money-internal-note');
  const warning = page.locator('#money-access');
  const rows = ops.locator('.money-day-ops > li');
  const cardOf = locator => locator.evaluate(node => node.closest('.money-card')?.getAttribute('aria-labelledby') || node.closest('.money-card')?.id);
  const selectPeriod = key => page.locator(`#money-periods [data-money-period="${key}"]`).evaluate(button => button.click());
  const calls = expected => until(() => pending.length >= expected, `Expected ${expected} requests`);
  const serve = async (n, json, marker) => {
    if (n) await page.clock.fastForward(10001);
    await calls(n + 1);
    await pending[n].fulfill({ json });
    await until(async () => (await ops.textContent()).includes(marker), `Missing ${marker}`);
  };
  const inside = locator => locator.evaluateAll(nodes => nodes.every(node => {
    const card = node.closest('.money-card').getBoundingClientRect();
    const box = node.getBoundingClientRect();
    return box.left >= card.left - 0.5 && box.right <= card.right + 0.5;
  }));

  try {
    const initialTime = new Date('2025-01-08T12:00:00Z');
    await page.clock.install({ time: initialTime });
    await page.clock.pauseAt(new Date(initialTime.valueOf() + 1000));
    await page.goto('http://dashboard.test/?tab=money');
    await page.clock.runFor(1);
    await serve(0, sample(), 'Fixture Shop 1');

    // Переводы между своими: «Между своими», без знака, не в расходах и не в поступлениях
    const today = ops.locator(':scope > .money-ops-day').first();
    const ownRows = today.locator('.money-day-ops > li[data-internal]');
    assert.equal(await ownRows.count(), 2);
    assert.deepEqual(await ownRows.locator('.money-op-main b').allTextContents(), ['Между своими', 'Между своими']);
    assert.match(await ownRows.first().locator('.money-op-main span').textContent(), /Т-Банк → Сбер · 23:10/);
    const ownAmounts = (await ownRows.locator('.money-amt').allTextContents()).map(text => text.replace(/\s+/g, ' '));
    assert.deepEqual(ownAmounts, ['7 600 ₽', '7 600 ₽']);
    assert.deepEqual(await ownRows.locator('.money-amt').evaluateAll(nodes => nodes.map(node => node.dataset.sign)), ['=', '=']);
    const labels = await today.locator('.money-ops-day-totals .money-muted').allTextContents();
    assert.deepEqual(labels, ['Расходы', 'Между своими']);
    const spentToday = many.filter(o => o.date === day).reduce((sum, o) => sum + o.amount, 0);
    const headTotals = (await today.locator('.money-ops-day-totals b').allTextContents()).map(text => text.replace(/\s+/g, ' '));
    assert.deepEqual(headTotals, [`${spentToday.toLocaleString('ru-RU').replace(/\s/g, ' ')} ₽`, '7 600 ₽']);  // зачисление того же перевода в сумму дня не входит
    // Макс 15.12 «нужна просто цифра общая»: «не в расходах» и даты периода — в карточке «Операции по дням», не в hero
    assert.equal((await internalNote.textContent()).replace(/\s+/g, ' '), 'Не в расходах: переводы между своими 7 600 ₽');
    assert.equal(await cardOf(internalNote), 'money-ops-title');
    assert.equal(await cardOf(page.locator('#money-period-dates')), 'money-ops-title');
    assert.match(await page.locator('#money-period-dates').textContent(), /^1 янв.* — 8 янв/);
    assert.equal(await periodTotal.locator('.money-internal-note, .money-fx-note').count(), 0);

    // Все операции месяца порциями (Макс 21.12 «компактнее»: по 20): 122 строки → 20, кнопка «Показать ещё»
    assert.equal(await rows.count(), 20);
    assert.equal(await note.isVisible(), false);  // список полный — подсказки нет, хотя recent обрезан
    assert.equal(await page.locator('[data-money-fold="money-spend-ops"]').count(), 0);
    assert.equal(await more.textContent(), 'Показать ещё 20 из 102');
    await more.evaluate(button => { button.focus(); button.click(); });
    assert.equal(await rows.count(), 40);
    assert.equal(await more.evaluate(button => document.activeElement === button), true);
    for (let left = 5; left > 0; left--) await more.evaluate(button => button.click());
    assert.equal(await rows.count(), 122);
    assert.equal(await more.count(), 0);
    assert.equal(await ops.evaluate(list => document.activeElement === list), true);
    // Неделя — семь дней подряд (Макс 28.12); после смены периода порция снова 20
    await selectPeriod('week');
    const weekRows = [own, ownIn, ...many].filter(o => o.date >= '2025-01-02').length;
    assert.equal(await rows.count(), Math.min(weekRows, 20));
    assert.equal(await more.count(), weekRows > 20 ? 1 : 0);
    assert.match(await internalNote.textContent(), /7\s600\s₽$/);  // переводы между своими — по списку операций, один раз
    await selectPeriod('month');
    assert.equal(await rows.count(), 20);
    assert.equal(await more.textContent(), 'Показать ещё 20 из 102');

    // Нажатие на итог ведёт к списку
    await page.locator('#money-period-total [data-money-jump]').evaluate(button => button.click());
    assert.equal(await ops.evaluate(list => document.activeElement === list), true);

    // Свежесть источников — в карточке «Источники данных»; в hero только короткое предупреждение об устаревшем
    assert.equal(await cardOf(sources), 'money-sources-title');
    // Ревью #361, п. 2: одна короткая фраза; что именно устарело — в подсказке и для экранных читалок
    assert.equal(await warning.textContent(), 'Итог может быть неполным');
    assert.equal(await warning.getAttribute('aria-label'), 'Итог может быть неполным. Не обновлялось: Apple Pay');
    assert.match(await warning.getAttribute('title'), /^Не обновлялось: Apple Pay — подробности/);
    assert.equal(await warning.evaluate(node => Boolean(node.closest('.money-hero'))), true);
    assert.equal(await warning.isVisible(), true);
    assert.match(await warning.getAttribute('aria-label'), /^Итог может быть неполным/);
    assert.equal(await inside(warning), true, `Warning at ${width}px`);
    if (width >= 390) assert.equal(await warning.evaluate(node => node.getClientRects().length === 1
      && node.getBoundingClientRect().height < parseFloat(getComputedStyle(node).fontSize) * 2), true, `Warning is one line at ${width}px`);
    assert.equal(await page.locator('.money-hero #money-sources, .money-hero #money-period-dates').count(), 0);
    const parts = await sources.locator('span').evaluateAll(nodes => nodes.map(node => [node.dataset.source, node.dataset.state, node.textContent]));
    assert.deepEqual(parts, [['sms', 'ok', 'SMS — 11:10'], ['applepay', 'stale', 'Apple Pay — не обновлялось'], ['bank', 'ok', 'Банк — вчера']]);
    const [okColor, staleColor] = await sources.locator('span').evaluateAll(nodes => nodes.slice(0, 2).map(node => getComputedStyle(node).color));
    assert.notEqual(okColor, staleColor);
    assert.equal(await inside(sources), true, `Sources line at ${width}px`);
    assert.equal(await inside(more.or(page.locator('#money-period-total [data-money-jump]'))), true);
    assert.equal(await inside(ownRows), true, `Own transfers at ${width}px`);

    // Список обрезан, и период начинается раньше самой старой строки — подсказка есть
    const capped = sample({ period_ops: many.slice(0, 40), period_ops_capped: true });
    await serve(1, capped, 'Fixture Shop');  // первая порция — 20 строк, «Fixture Shop 40» за «Показать ещё»
    await until(async () => /Показаны 40 последних операций/.test(await note.textContent()), 'Capped list note missing');
    // Пометка у самого старого дня — когда до него дошла лента
    assert.equal(await ops.locator('.money-ops-day-note').count(), 0);
    await more.evaluate(button => button.click());
    assert.equal(await ops.locator('.money-ops-day-note').count(), 1);
    // Обрезан, но выбранный период (день) целиком внутри списка — подсказки нет
    await selectPeriod('today');
    assert.equal(await note.isVisible(), false);
    assert.equal(await ops.locator('.money-ops-day-note').count(), 0);
    await selectPeriod('month');

    // Нет доступа и нет источников
    const noAccess = sample();
    noAccess.spend.sources = { sms: { state: 'no_access', checked_at: null, last_op: null } };
    noAccess.spend.recent = [op(day, '09:00', 'purchase', 5, 'RUB', 'Fixture No Access')];
    noAccess.spend.period_ops = noAccess.spend.recent;
    await serve(2, noAccess, 'Fixture No Access');
    assert.deepEqual(await sources.locator('span').allTextContents(), ['SMS — нет доступа']);
    assert.equal(await warning.textContent(), 'Итог может быть неполным');
    assert.match(await warning.getAttribute('aria-label'), /Нет доступа: SMS$/);

    // Всё свежо — в hero ничего, кроме цифры и переключателей
    const fresh = sample();
    fresh.spend.sources = { sms: { state: 'ok', checked_at: '2025-01-08T11:10:00+01:00', last_op: null } };
    fresh.spend.recent = [op(day, '09:00', 'purchase', 5, 'RUB', 'Fixture All Fresh')];
    fresh.spend.period_ops = fresh.spend.recent;
    await serve(3, fresh, 'Fixture All Fresh');
    assert.equal(await warning.isVisible(), false);

    // Без новых полей — как раньше: последние 30, старая подсказка, свежести нет
    const legacy = sample();
    for (const key of ['period_start', 'period_ops', 'period_ops_capped', 'internal_totals', 'sources']) delete legacy.spend[key];
    legacy.spend.recent = many.slice(0, 30).map(o => ({ ...o, merchant: `${o.merchant} Legacy` }));
    legacy.spend.access = 'no_access';
    await serve(4, legacy, 'Legacy');
    assert.equal(await sources.isVisible(), false);
    // старое поле access без sources — то же короткое предупреждение в hero, подробности — в «Источниках»
    assert.equal(await warning.textContent(), 'Итог может быть неполным');
    assert.match(await warning.getAttribute('aria-label'), /Нет доступа: SMS$/);
    assert.match(await page.locator('#money-access-detail').textContent(), /Полный доступ к диску/);
    assert.equal(await cardOf(page.locator('#money-access-detail')), 'money-sources-title');
    assert.equal(await more.count(), 0);
    assert.match(await note.textContent(), /30 последних/);
    assert.equal(await internalNote.isVisible(), false);
    assert.equal(await page.locator('[data-money-fold="money-spend-ops"]').count(), 1);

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


# Ревью #351: день данных без as_of — по Парижу из updated_at; после парижской полуночи тот же ответ рисуется заново.
DAY_SCRIPT = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { setTimeout: delay } = require('node:timers/promises');
const { chromium } = require('playwright');

const html = fs.readFileSync(process.argv[2], 'utf8')
  // Макс 25.12: вкладка открывается на «День»; эти проверки написаны для периода «Месяц» — как после нажатия «Месяц»
  .replace("moneyDays = 7, moneyCur = null, moneyPeriod = 'today'", "moneyDays = 31, moneyCur = null, moneyPeriod = 'month'")
  .replace('data-money-period="today" aria-pressed="true"', 'data-money-period="today" aria-pressed="false"')
  .replace('data-money-period="month" aria-pressed="false"', 'data-money-period="month" aria-pressed="true"')
  .replace('data-days="7" aria-pressed="true"', 'data-days="7" aria-pressed="false"')
  .replace('data-days="31" aria-pressed="false"', 'data-days="31" aria-pressed="true"');
const op = (date, time, merchant) => ({ date, time, kind: 'purchase', amount: 1, currency: 'RUB', merchant });

async function until(check, message) {
  for (let attempt = 0; attempt < 150; attempt++) {
    if (await check()) return;
    await delay(20);
  }
  assert.fail(message);
}

async function open(browser, time) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const pending = [];
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.hostname !== 'dashboard.test') return route.abort();
    if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: html });
    if (url.pathname === '/api/money') { pending.push(route); return; }
    return route.fulfill({ status: 404, json: {} });
  });
  const initial = new Date(time);
  await page.clock.install({ time: initial });
  await page.clock.pauseAt(new Date(initial.valueOf() + 1000));
  await page.goto('http://dashboard.test/?tab=money');
  await page.clock.runFor(1);
  const serve = async (n, json) => {
    if (n) await page.clock.fastForward(10001);
    await until(() => pending.length >= n + 1, `Expected ${n + 1} requests`);
    await pending[n].fulfill({ json });
  };
  return { page, errors, serve, ops: page.locator('#money-spend-ops') };
}

const ready = spend => ({ state: 'ready', spend, finance: { updated_at: null, hidden: [] }, subscriptions: {} });

async function dataDayFromUpdatedAt(browser) {
  // В Париже уже 1 января 00:40; updated_at — 31 декабря 23:30 по UTC, as_of нет
  const { page, errors, serve, ops } = await open(browser, '2026-12-31T23:39:00Z');
  try {
    const period_ops = [op('2027-01-01', '00:20', 'Fixture January'), op('2026-12-31', '20:00', 'Fixture December')];
    await serve(0, ready({ updated_at: '2026-12-31T23:30:00Z', period_ops, period_start: '2026-12-01' }));
    await until(async () => (await ops.textContent()).includes('Fixture January'), 'January operation missing');
    assert.equal((await ops.textContent()).includes('Fixture December'), false, 'Month filter must be January in Paris');
    // Только дата — день как написан
    await serve(1, ready({ updated_at: '2026-12-31', period_ops, period_start: '2026-12-01' }));
    await until(async () => (await ops.textContent()).includes('Fixture December'), 'December operation missing');
    assert.equal((await ops.textContent()).includes('Fixture January'), false);
    assert.deepEqual(errors, []);
  } finally {
    await page.close();
  }
}

async function midnightRerender(browser) {
  // 23:50 в Париже, данные без as_of и updated_at: границы периода — по сегодняшнему парижскому дню
  const { page, errors, serve, ops } = await open(browser, '2025-01-08T22:49:00Z');
  const sources = page.locator('#money-sources');
  const dates = page.locator('#money-period-dates');
  const rows = ops.locator('.money-day-ops > li');
  const more = page.locator('#money-ops-more');
  try {
    const period_ops = Array.from({ length: 120 }, (_, i) => op(`2025-01-0${8 - (i % 8)}`, '10:00', `Fixture Shop ${i + 1}`));
    const json = ready({ period_ops, period_start: '2025-01-01',
      sources: { sms: { state: 'ok', checked_at: '2025-01-08T23:30:00+01:00', last_op: '2025-01-08T23:29' } } });
    await serve(0, json);
    await until(async () => (await sources.textContent()) === 'SMS — 23:30', 'Fresh SMS time missing');
    const before = await dates.textContent();
    await more.evaluate(button => button.click());
    assert.equal(await rows.count(), 40);
    // Полночь в Париже, ответ тот же: «вчера», новый конец периода, открытая порция остаётся
    await page.clock.setSystemTime(new Date('2025-01-08T23:05:00Z'));
    await serve(1, json);
    await until(async () => (await sources.textContent()) === 'SMS — вчера', 'Freshness must turn into «вчера» after midnight');
    assert.notEqual(await dates.textContent(), before, 'Period end must move to the new Paris day');
    assert.match(await dates.textContent(), /9 янв/);
    assert.equal(await rows.count(), 40, 'Expanded chunk must survive the midnight re-render');
    assert.equal(await more.textContent(), 'Показать ещё 20 из 80');
    assert.deepEqual(errors, []);
  } finally {
    await page.close();
  }
}

(async () => {
  const browser = await chromium.launch();
  try {
    await dataDayFromUpdatedAt(browser);
    await midnightRerender(browser);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


# Макс 15.12: «пишу не в строчку валюту», «лучше конвертить по запросу в валюту одну», затем
# «много инфы нужна просто цифра общая» — по умолчанию в рублях. «₽ · € · $» без «Как есть»: в hero одна цифра
# по курсу ЦБ на день операции; без курса — суммы по валютам, каждая своей строкой.
FX_SCRIPT = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');
const { chromium } = require('playwright');

const html = fs.readFileSync(process.argv[2], 'utf8')
  // Макс 25.12: вкладка открывается на «День»; эти проверки написаны для периода «Месяц» — как после нажатия «Месяц»
  .replace("moneyDays = 7, moneyCur = null, moneyPeriod = 'today'", "moneyDays = 31, moneyCur = null, moneyPeriod = 'month'")
  .replace('data-money-period="today" aria-pressed="true"', 'data-money-period="today" aria-pressed="false"')
  .replace('data-money-period="month" aria-pressed="false"', 'data-money-period="month" aria-pressed="true"')
  .replace('data-days="7" aria-pressed="true"', 'data-days="7" aria-pressed="false"')
  .replace('data-days="31" aria-pressed="false"', 'data-days="31" aria-pressed="true"');
const shots = process.env.MONEY_FX_SHOTS || '';
const day = '2025-01-08';
const op = (date, time, kind, amount, currency, merchant) => ({ date, time, kind, amount, currency, merchant });
const ops = [
  op(day, '12:00', 'purchase', 9800, 'RUB', 'Fixture Rub Shop'),
  op(day, '11:00', 'purchase', 10, 'EUR', 'Fixture Euro Cafe'),
  op(day, '10:00', 'refund', 5, 'USD', 'Fixture Usd Refund'),
  op('2025-01-07', '09:00', 'purchase', 2000, 'RUB', 'Fixture Jan Seven'),
  op('2025-01-06', '09:00', 'purchase', 300, 'RUB', 'Fixture No Rate Rub'),
  op('2025-01-06', '08:00', 'purchase', 4, 'EUR', 'Fixture No Rate Eur'),
];
const sample = () => ({
  state: 'ready',
  spend: {
    as_of: day, today: { RUB: 9800, EUR: 10, USD: -5 }, week: { RUB: 12100, EUR: 14, USD: -5 },
    month: { RUB: 12100, EUR: 14, USD: -5 }, year: { RUB: 12100, EUR: 14, USD: -5 },
    recent: ops, period_start: '2025-01-01', period_ops: ops, period_ops_capped: false,
    internal_totals: { month: { RUB: 7600, EUR: 50 } },
    fx: { source: 'ЦБ РФ', updated_at: '2025-01-08T09:00:00+01:00',
      rates: { '2025-01-07': { EUR: 100, USD: 90 }, '2025-01-08': { EUR: 98, USD: 92 } } },
    totals_fx: {
      RUB: { today: 9450, week: 11750.5, month: 11750.5, year: null },
      EUR: { today: 105.31, week: 128.37, month: 128.37, year: null },
      USD: { today: 112.04, week: 136.6, month: 136.6, year: null },
    },
    internal_totals_fx: { EUR: { today: null, week: null, month: 126.5, year: null } },
  },
  finance: { updated_at: null, hidden: [] },
  subscriptions: {},
});

async function until(check, message) {
  for (let attempt = 0; attempt < 150; attempt++) {
    if (await check()) return;
    await delay(20);
  }
  assert.fail(message);
}
const clean = texts => texts.map(text => text.replace(/\s+/g, ' '));

async function check(browser, width) {
  const page = await browser.newPage({ viewport: { width, height: 900 } });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  let payload = sample();
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.hostname !== 'dashboard.test') return route.abort();
    if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: html });
    if (url.pathname === '/api/money') return route.fulfill({ json: payload });
    return route.fulfill({ status: 404, json: {} });
  });
  const list = page.locator('#money-spend-ops');
  const total = page.locator('#money-period-total');
  const note = page.locator('#money-internal-note');
  const fxNote = page.locator('#money-fx-note');
  const switcher = page.locator('#money-fx');
  // Что видно в hero глазами, кроме подписи периода («Январь»)
  const heroText = () => page.evaluate(() => {
    const hero = document.querySelector('.money-hero').cloneNode(true);
    hero.querySelectorAll('.money-hero-caption, .cc-visually-hidden, [hidden]').forEach(node => node.remove());
    return hero.textContent.replace(/\s+/g, ' ').trim();
  });
  const pick = label => switcher.locator(`button[data-money-fx="${label}"]`).evaluate(button => { button.focus(); button.click(); });
  const dayGroup = date => list.locator(':scope > .money-ops-day').filter({ has: page.locator(`time[datetime="${date}"]`) });
  const headAmounts = date => dayGroup(date).locator('.money-ops-day-totals b').allTextContents().then(clean);
  const row = merchant => list.locator('.money-day-ops > li').filter({ hasText: merchant });
  const text = async locator => clean([await locator.textContent()])[0];
  const stacked = locator => locator.evaluateAll(nodes => nodes.length > 1 && nodes.every((node, i) => !i
    || node.getBoundingClientRect().top >= nodes[i - 1].getBoundingClientRect().bottom - 0.5));
  const fits = () => page.evaluate(() => {
    const card = document.querySelector('.money-activity').getBoundingClientRect();
    const parts = document.querySelectorAll('.money-activity .money-seg, .money-ops-day-totals, .money-amt-cell, #money-period-total');
    const inside = [...parts].every(node => {
      const box = node.getBoundingClientRect();
      return !box.width || (box.left >= card.left - 0.5 && box.right <= card.right + 0.5);
    });
    return inside && document.documentElement.scrollWidth <= window.innerWidth;
  });
  const open = async () => {
    await page.goto('http://dashboard.test/?tab=money');
    await until(async () => (await list.textContent()).includes('Fixture Rub Shop'), 'Money list did not render');
  };
  const shot = async name => {
    if (!shots || width !== 390) return;
    await page.evaluate(() => {
      document.activeElement?.blur();
      const top = document.querySelector('.money-activity').getBoundingClientRect().top + window.scrollY;
      window.scrollTo(0, Math.max(0, top - 70));
    });
    await page.screenshot({ path: path.join(shots, `money-fx-${name}-390.png`) });
  };

  try {
    await page.clock.install({ time: new Date('2025-01-08T12:00:00Z') });
    await open();

    // По умолчанию ₽: в hero одна цифра без «≈» и без подписей; подпись — только для экранных читалок
    assert.equal(await switcher.isVisible(), true);
    assert.deepEqual(await switcher.locator('button').allTextContents(), ['₽', '€', '$']);
    assert.deepEqual(await switcher.locator('button').evaluateAll(nodes => nodes.map(node => node.getAttribute('aria-pressed'))),
      ['true', 'false', 'false']);
    assert.deepEqual(clean(await total.locator('b').allTextContents()), ['11 750,50 ₽']);
    assert.equal(await heroText(), '11 750,50 ₽');
    assert.match(await total.locator('.cc-visually-hidden').first().textContent(), /^Расходы за месяц с учётом возвратов, примерно, по курсу ЦБ РФ/);
    assert.equal(await total.getAttribute('title'), '≈ по курсу ЦБ РФ на день операции');
    assert.equal(await page.evaluate(() => localStorage.getItem('money-fx-currency')), null);
    // Курс, «не в расходах» и даты — в карточках ниже
    assert.equal(await fxNote.textContent(), 'Итог в ₽ — по курсу ЦБ РФ на день операции');
    assert.equal(await fxNote.evaluate(node => Boolean(node.closest('.money-src'))), true);
    assert.equal(await text(note), 'Не в расходах: переводы между своими 7 600 ₽50 €');  // итога переводов в рублях нет — как есть
    assert.equal(await stacked(note.locator('span')), true);
    assert.deepEqual(await headAmounts(day), ['≈ 10 780 ₽', '≈ +460 ₽']);  // 9800 + 10 × 98; 5 × 92
    assert.deepEqual(await headAmounts('2025-01-07'), ['2 000 ₽']);  // рублёвый день точный, без «≈»
    assert.deepEqual(await headAmounts('2025-01-06'), ['300 ₽', '4 €']);  // курса на 6-е нет — день как есть
    assert.equal(await text(row('Fixture Euro Cafe').locator('.money-amt')), '−10 €');
    assert.equal(await text(row('Fixture Euro Cafe').locator('.money-amt-fx')), '≈ 980 ₽');
    assert.equal(await row('Fixture Rub Shop').locator('.money-amt-fx').count(), 0);
    assert.equal(await fits(), true, `Rouble layout at ${width}px`);
    await shot('rub');

    // «€»: итог из totals_fx, шапки дней по курсу дня, строки — в своей валюте с подсказкой
    await pick('EUR');
    assert.deepEqual(clean(await total.locator('b').allTextContents()), ['128,37 €']);
    assert.equal(await heroText(), '128,37 €');
    assert.equal(await fxNote.textContent(), 'Итог в € — по курсу ЦБ РФ на день операции');
    assert.equal(await text(note), 'Не в расходах: переводы между своими ≈ 126,50 €');
    assert.deepEqual(await headAmounts(day), ['≈ 110 €', '≈ +4,69 €']);  // 9800 / 98 + 10; 5 × 92 / 98
    assert.deepEqual(await headAmounts('2025-01-07'), ['≈ 20 €']);  // 2000 / 100
    assert.deepEqual(await headAmounts('2025-01-06'), ['300 ₽', '4 €']);
    assert.equal(await text(row('Fixture Rub Shop').locator('.money-amt')), '−9 800 ₽');
    assert.equal(await text(row('Fixture Rub Shop').locator('.money-amt-fx')), '≈ 100 €');
    assert.equal(await row('Fixture Euro Cafe').locator('.money-amt-fx').count(), 0);
    assert.equal(await text(row('Fixture Usd Refund').locator('.money-amt-fx')), '≈ 4,69 €');
    assert.equal(await row('Fixture No Rate Rub').locator('.money-amt-fx').count(), 0);
    const pressed = switcher.locator('button[aria-pressed="true"]');
    assert.equal(await pressed.textContent(), '€');
    assert.equal(await pressed.evaluate(button => document.activeElement === button), true);
    assert.equal(await page.evaluate(() => localStorage.getItem('money-fx-currency')), 'EUR');
    assert.equal(await fits(), true, `Euro layout at ${width}px`);
    await shot('eur');

    await pick('RUB');
    assert.deepEqual(clean(await total.locator('b').allTextContents()), ['11 750,50 ₽']);
    assert.equal(await page.evaluate(() => localStorage.getItem('money-fx-currency')), 'RUB');

    // Год: у части операций нет курса — суммы по валютам, каждая своей строкой; цифру не выдумываем
    await pick('EUR');
    await page.locator('#money-periods [data-money-period="year"]').evaluate(button => button.click());
    assert.equal(await fxNote.textContent(), 'Итог по валютам: нет курса для части операций');
    assert.deepEqual(clean(await total.locator('b').allTextContents()), ['12 100 ₽', '14 €', '+5 $']);
    assert.equal(await stacked(total.locator('.money-summary-line').first().locator('b')), true, `Total stacked at ${width}px`);
    assert.equal(await total.getAttribute('title'), 'Нет курса для части операций — суммы по валютам');
    assert.equal(await heroText(), '12 100 ₽14 €+5 $');
    assert.equal(await fits(), true, `As-is layout at ${width}px`);

    // Выбор переживает перезагрузку; сохранённое «» (бывшее «Как есть») и пустая память — это ₽
    await open();
    assert.equal(await pressed.textContent(), '€');
    assert.deepEqual(clean(await total.locator('b').allTextContents()), ['128,37 €']);
    await page.evaluate(() => localStorage.setItem('money-fx-currency', ''));
    await open();
    assert.equal(await pressed.textContent(), '₽');
    assert.deepEqual(clean(await total.locator('b').allTextContents()), ['11 750,50 ₽']);
    await page.evaluate(() => localStorage.removeItem('money-fx-currency'));
    await open();
    assert.equal(await pressed.textContent(), '₽');

    // Только € в totals_fx — нажатым становится €, не пустота
    payload = sample();
    delete payload.spend.totals_fx.RUB;
    delete payload.spend.totals_fx.USD;
    await open();
    assert.deepEqual(await switcher.locator('button').allTextContents(), ['€']);
    assert.equal(await pressed.textContent(), '€');
    assert.deepEqual(clean(await total.locator('b').allTextContents()), ['128,37 €']);

    // Без курсов от Jarvis переключателя нет, даже если в памяти «€»
    await page.evaluate(() => localStorage.setItem('money-fx-currency', 'EUR'));
    payload = sample();
    delete payload.spend.fx;
    await open();
    assert.equal(await switcher.isVisible(), false);
    assert.deepEqual(clean(await total.locator('b').allTextContents()), ['12 100 ₽', '14 €', '+5 $']);
    assert.equal(await list.locator('.money-amt-fx').count(), 0);
    assert.equal(await fxNote.isVisible(), false);
    assert.equal(await total.getAttribute('title'), null);
    payload = sample();
    delete payload.spend.totals_fx;
    await open();
    assert.equal(await switcher.isVisible(), false);
    assert.equal(await fits(), true, `No-fx layout at ${width}px`);
    // Одна покупка — одна сумма в итоге периода, шапке дня и подсказке строки (курс без округления, половина копейки вверх)
    for (const [amount, currency, rate, expected] of [[1, 'EUR', 98.125, '≈ 98,13 ₽'], [1000000, 'VND', 0.00345678, '≈ 3 456,78 ₽'],
                                                      [1, 'EUR', 98.115, '≈ 98,12 ₽']]) {
      const one = [op(day, '12:00', 'purchase', amount, currency, 'Fixture One Buy')];
      payload = sample();
      Object.assign(payload.spend, { today: { [currency]: amount }, week: { [currency]: amount }, month: { [currency]: amount },
        year: { [currency]: amount }, recent: one, period_ops: one, internal_totals: {},
        fx: { source: 'ЦБ РФ', updated_at: null, rates: { [day]: { [currency]: rate } } },
        totals_fx: { RUB: { today: Number(expected.replace(/[^0-9,]/g, '').replace(',', '.')), week: null, month: Number(expected.replace(/[^0-9,]/g, '').replace(',', '.')), year: null } },
        internal_totals_fx: {} });
      await page.evaluate(() => localStorage.setItem('money-fx-currency', 'RUB'));
      await page.goto('http://dashboard.test/?tab=money');
      await until(async () => (await list.textContent()).includes('Fixture One Buy'), 'One-buy list did not render');
      assert.deepEqual(clean(await total.locator('b').allTextContents()), [expected.replace('≈ ', '')], `period ${currency}`);
      assert.deepEqual(await headAmounts(day), [expected], `day head ${currency}`);
      assert.equal(await text(row('Fixture One Buy').locator('.money-amt-fx')), expected, `row hint ${currency}`);
    }
    // Две покупки за день: каждая округляется отдельно (4,93 + 9,85), шапка дня = итог периода = сумма подсказок
    {
      const two = [op(day, '12:00', 'purchase', 0.05, 'EUR', 'Fixture Small One'), op(day, '11:00', 'purchase', 0.1, 'EUR', 'Fixture Small Two')];
      payload = sample();
      Object.assign(payload.spend, { today: { EUR: 0.15 }, week: { EUR: 0.15 }, month: { EUR: 0.15 }, year: { EUR: 0.15 },
        recent: two, period_ops: two, internal_totals: {}, fx: { source: 'ЦБ РФ', updated_at: null, rates: { [day]: { EUR: 98.5 } } },
        totals_fx: { RUB: { today: 14.78, week: null, month: 14.78, year: null } }, internal_totals_fx: {} });
      await page.evaluate(() => localStorage.setItem('money-fx-currency', 'RUB'));
      await page.goto('http://dashboard.test/?tab=money');
      await until(async () => (await list.textContent()).includes('Fixture Small Two'), 'Two-buy list did not render');
      assert.deepEqual(clean(await total.locator('b').allTextContents()), ['14,78 ₽']);
      assert.deepEqual(await headAmounts(day), ['≈ 14,78 ₽']);
      assert.equal(await text(row('Fixture Small One').locator('.money-amt-fx')), '≈ 4,93 ₽');
      assert.equal(await text(row('Fixture Small Two').locator('.money-amt-fx')), '≈ 9,85 ₽');
      assert.deepEqual(await page.evaluate(() => [98.115, 4.925000000000001, 1.005, 0.1, 1e21, -2.675].map(moneyCents)),
        [9812, 493, 101, 10, 1e23, -268]);
    }
    // Сумма дня за пределом 10 трлн или пересчёт в inf — день как есть, без «≈» и без подсказок (у Jarvis тогда null);
    // сумма за пределом в шапке — «—»
    for (const [items, rate, head, hints] of [
      [[[5e13, 'RUB'], [5e13, 'RUB'], [0.01, 'EUR']], 1, ['0,01 €', '100 000 000 000 000 ₽'], []],
      [[[2, 'EUR']], 1e308, ['2 €'], []],
    ]) {
      const many = items.map(([amount, currency], i) => op(day, `1${i}:00`, 'purchase', amount, currency, `Fixture Edge ${i}`));
      payload = sample();
      Object.assign(payload.spend, { today: {}, week: {}, month: {}, year: {}, recent: many, period_ops: many, internal_totals: {},
        fx: { source: 'ЦБ РФ', updated_at: null, rates: { [day]: { EUR: rate } } },
        totals_fx: { RUB: { today: null, week: null, month: null, year: null } }, internal_totals_fx: {} });
      await page.evaluate(() => localStorage.setItem('money-fx-currency', 'RUB'));
      await page.goto('http://dashboard.test/?tab=money');
      await until(async () => (await list.textContent()).includes('Fixture Edge 0'), 'Edge list did not render');
      assert.deepEqual(await headAmounts(day), head);
      assert.deepEqual(clean(await list.locator('.money-amt-fx').allTextContents()), hints);
      assert.match(await total.textContent(), /Итог пока недоступен/);  // итоги пусты, пересчёта нет — не ложный «0»
    }
    // EUR и CHF за день, курс только EUR: шапка как есть — и строки без «≈»; 1e308 как есть — «—», не «∞»
    {
      const mixed = [op(day, '12:00', 'purchase', 1, 'EUR', 'Fixture Mix Eur'), op(day, '11:00', 'purchase', 1, 'CHF', 'Fixture Mix Chf')];
      payload = sample();
      Object.assign(payload.spend, { today: {}, week: {}, month: {}, year: {}, recent: mixed, period_ops: mixed, internal_totals: {},
        fx: { source: 'ЦБ РФ', updated_at: null, rates: { [day]: { EUR: 100 } } },
        totals_fx: { RUB: { today: null, week: null, month: null, year: null } }, internal_totals_fx: {} });
      await page.evaluate(() => localStorage.setItem('money-fx-currency', 'RUB'));
      await page.goto('http://dashboard.test/?tab=money');
      await until(async () => (await list.textContent()).includes('Fixture Mix Chf'), 'Mixed list did not render');
      assert.deepEqual(await headAmounts(day), ['1 €', '1 CHF']);
      assert.equal(await list.locator('.money-amt-fx').count(), 0);
      const huge = [op(day, '12:00', 'purchase', 1e308, 'EUR', 'Fixture Huge')];
      Object.assign(payload.spend, { recent: huge, period_ops: huge });
      await page.evaluate(() => localStorage.removeItem('money-fx-currency'));
      await page.goto('http://dashboard.test/?tab=money');
      await until(async () => (await list.textContent()).includes('Fixture Huge'), 'Huge list did not render');
      assert.equal((await headAmounts(day)).some(text => text.includes('∞')), false);
    }
    // Крупная цифра до 9 999 999,99 ₽ — одной строкой и внутри hero (на 390 и шире)
    {
      payload = sample();
      payload.spend.totals_fx.RUB.month = 9999999.99;
      await page.evaluate(() => localStorage.setItem('money-fx-currency', 'RUB'));
      await open();
      const big = total.locator('b').first();
      assert.equal(await text(big), '9 999 999,99 ₽');
      const box = await big.evaluate(node => {
        const hero = node.closest('.money-hero').getBoundingClientRect();
        const rect = node.getBoundingClientRect();
        const size = parseFloat(getComputedStyle(node).fontSize);
        return { lines: Math.round(rect.height / (size * 1.0)), inside: rect.left >= hero.left && rect.right <= hero.right, size };
      });
      if (width >= 390) {
        assert.equal(box.lines, 1, `Big number wraps at ${width}px (${box.size}px)`);
        assert.equal(box.inside, true, `Big number overflows at ${width}px`);
      }
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
    }
    // Входящая часть перевода между своими без курса — весь день как есть, без «≈»
    {
      const ownDay = [op(day, '12:00', 'purchase', 1, 'EUR', 'Fixture Own Buy'),
        { ...op(day, '11:00', 'income', 5, 'CHF', 'Fixture Own In'), internal: true }];
      payload = sample();
      Object.assign(payload.spend, { today: { EUR: 1 }, week: { EUR: 1 }, month: { EUR: 1 }, year: { EUR: 1 }, recent: ownDay,
        period_ops: ownDay, internal_totals: {}, fx: { source: 'ЦБ РФ', updated_at: null, rates: { [day]: { EUR: 100 } } },
        totals_fx: { RUB: { today: 100, week: null, month: 100, year: null } }, internal_totals_fx: {} });
      await page.evaluate(() => localStorage.setItem('money-fx-currency', 'RUB'));
      await page.goto('http://dashboard.test/?tab=money');
      await until(async () => (await list.textContent()).includes('Fixture Own Buy'), 'Own list did not render');
      assert.deepEqual(await headAmounts(day), ['1 €']);
      assert.equal(await list.locator('.money-amt-fx').count(), 0);
    }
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


# Макс 15.12 «денежный отдел»: под главной цифрой — «Сегодня», «Неделя», «Доход», «Подписки» и «Советы».
# Пересчёт тем же кодом, что и итоги; без курса — по валютам как есть; без данных — «—», не ложный 0.
DEPT_SCRIPT = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { setTimeout: delay } = require('node:timers/promises');
const { chromium } = require('playwright');

const html = fs.readFileSync(process.argv[2], 'utf8')
  // Макс 25.12: вкладка открывается на «День»; эти проверки написаны для периода «Месяц» — как после нажатия «Месяц»
  .replace("moneyDays = 7, moneyCur = null, moneyPeriod = 'today'", "moneyDays = 31, moneyCur = null, moneyPeriod = 'month'")
  .replace('data-money-period="today" aria-pressed="true"', 'data-money-period="today" aria-pressed="false"')
  .replace('data-money-period="month" aria-pressed="false"', 'data-money-period="month" aria-pressed="true"')
  .replace('data-days="7" aria-pressed="true"', 'data-days="7" aria-pressed="false"')
  .replace('data-days="31" aria-pressed="false"', 'data-days="31" aria-pressed="true"');
const day = '2025-01-08';  // среда; понедельник — 6 января
const op = (date, kind, amount, currency, merchant, extra = {}) => ({ date, time: '12:00', kind, amount, currency, merchant, ...extra });
const base = () => ({
  state: 'ready',
  spend: {
    as_of: day, today: { RUB: 1000, EUR: 10 }, week: { RUB: 2000, EUR: 10 }, month: { RUB: 5000, EUR: 20 }, year: { RUB: 5000, EUR: 20 },
    prev_month_same_days: { RUB: 4000, EUR: 10 },
    period_start: '2025-01-01', period_ops_capped: false,
    period_ops: [
      op(day, 'purchase', 1000, 'RUB', 'Fixture Rub Buy'),
      op(day, 'purchase', 10, 'EUR', 'Fixture Eur Buy'),
      op('2025-01-07', 'income', 100, 'EUR', 'Fixture Eur Salary', { category: '💰 Поступления' }),
      op('2025-01-03', 'income', 50000, 'RUB', 'Fixture Rub Salary', { category: '💰 Поступления' }),
      op('2025-01-05', 'income', 7600, 'RUB', 'Сбер ← Т-Банк', { internal: true }),
      op('2025-01-05', 'transfer', 7600, 'RUB', 'Т-Банк → Сбер', { internal: true }),
    ],
    fx: { source: 'ЦБ РФ', updated_at: null, rates: { '2025-01-07': { EUR: 100, USD: 90 }, [day]: { EUR: 98, USD: 92 } } },
    totals_fx: {
      RUB: { today: 1980, week: 2980, month: 6960, year: null },
      EUR: { today: 20.2, week: 30.4, month: 71.02, year: null },
      USD: { today: 21.52, week: 32.39, month: 75.65, year: null },
    },
  },
  finance: { updated_at: `${day}T09:00:00Z`, hidden: [], due: [],
    budget: { RUB: [{ category: 'Fixture Food', spent: 3000, plan: 2000 }, { category: 'Fixture Home', spent: 100, plan: 500 }] } },
  subscriptions: {
    updated_at: `${day}T08:00:00Z`,
    monthly_totals: { EUR: 30, RUB: 500 },
    services: [
      { service: 'Fixture Soon', status: 'active', amount: 10, currency: 'EUR', cycle: 'monthly', next_on: '2025-01-10' },
      { service: 'Fixture Later', status: 'active', amount: 500, currency: 'RUB', next_on: '2025-02-20' },
      { service: 'Fixture Trial', status: 'trial', amount: 20, currency: 'EUR' },
      { service: 'Fixture Price', status: 'active', amount: 5, currency: 'EUR', price_changed: true },
      { service: 'Fixture Old', status: 'stale', amount: 3, currency: 'EUR' },
      { service: 'Fixture Gone', status: 'canceled', amount: 3, currency: 'EUR', price_changed: true },
    ],
    alerts: [],
  },
});

async function until(check, message) {
  for (let attempt = 0; attempt < 150; attempt++) {
    if (await check()) return;
    await delay(20);
  }
  assert.fail(message);
}
const clean = text => (text || '').replace(/\s+/g, ' ').trim();

async function check(browser, width) {
  const page = await browser.newPage({ viewport: { width, height: 900 } });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  let payload = base();
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.hostname !== 'dashboard.test') return route.abort();
    if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: html });
    if (url.pathname === '/api/money') return route.fulfill({ json: payload });
    return route.fulfill({ status: 404, json: {} });
  });
  const tile = id => page.locator(`#money-kpi-${id}`);
  const value = async id => (await tile(id).locator('b, .money-tile-empty').allTextContents()).map(clean);
  const note = async id => clean(await page.locator(`#money-kpi-${id}-note`).textContent());
  const tips = () => page.locator('#money-tips > li p').allTextContents().then(texts => texts.map(clean));
  const delta = page.locator('#money-delta');
  const open = async () => {
    await page.goto('http://dashboard.test/?tab=money');
    await until(async () => (await page.locator('#money-body').isVisible()) && (await page.locator('#money-tips li').count()) > 0, 'Money did not render');
  };
  const pick = currency => page.locator(`#money-fx [data-money-fx="${currency}"]`).evaluate(button => button.click());
  const period = key => page.locator(`#money-periods [data-money-period="${key}"]`).evaluate(button => button.click());

  try {
    await page.clock.install({ time: new Date('2025-01-08T12:00:00Z') });
    await page.addInitScript(() => localStorage.removeItem('money-fx-currency'));
    await open();

    // Обычное состояние, ₽ по умолчанию
    assert.deepEqual(await value('today'), ['1 980 ₽']);
    assert.equal(await note('today'), '');
    // Неделя — семь дней по списку операций: 1 000 ₽ + 10 € × 98
    assert.deepEqual(await value('week'), ['1 980 ₽']);
    assert.equal(await note('week'), 'последние 7 дней');
    // Доход: 50 000 ₽ + 100 € × 100 (курс 7-го); переводы между своими не входят
    assert.deepEqual(await value('income'), ['+60 000 ₽']);
    assert.equal(await note('income'), 'поступления на карты за месяц');
    // Подписки: 30 € × 98 + 500 ₽ по последнему курсу; активных 4 (с пробной); ближайшее 10 января
    assert.deepEqual(await value('subs'), ['3 440 ₽']);
    assert.match(await page.locator('#money-kpi-subs-note').textContent(), /^в месяц · 4 активные\nближайшее 10 янв/);
    assert.match(await page.locator('#money-kpi-subs-tile').getAttribute('title'), /по курсу ЦБ РФ на 8 янв/);
    // К прошлому месяцу: (5000 + 20 × 98) / (4000 + 10 × 98) − 1 = +40 %
    assert.equal(await delta.isVisible(), true);
    assert.equal(await delta.getAttribute('data-dir'), 'up');
    assert.equal(clean(await delta.textContent()), '▲40% больше к тем же дням прошлого месяца');
    assert.equal(await delta.evaluate(node => Boolean(node.closest('.money-hero'))), true);
    // Советы: бюджет, рост, пробный период, скорое списание (цена — пятая, не влезает в четыре)
    assert.deepEqual(await tips(), [
      '«Fixture Food» — уже на 1 000 ₽ больше плана месяца',
      'Тратишь на 40% больше, чем в те же дни прошлого месяца',
      'Пробный период: Fixture Trial — отмени заранее, если не нужна',
      'Скоро списание: Fixture Soon — 10 €, 10 янв.',
    ]);
    assert.deepEqual(await page.locator('#money-tips .money-tip-go').allTextContents(), ['К бюджету', 'К графику', 'К подпискам', 'К подпискам']);
    // Макс 21.12: «Советы» — одна свёрнутая карточка внизу; в заголовке — сколько советов
    const tipsCard = page.locator('#money-tips-card');
    assert.equal(await tipsCard.evaluate(details => details.open), false, 'Tips collapsed by default');
    assert.equal(clean(await page.locator('#money-tips-card > summary').textContent()), 'Советы 4');
    await page.locator('#money-tips-card > summary').click();
    assert.equal(await page.locator('#money-tips').isVisible(), true);

    // Раскладка (Макс 26.12, макет Ц4): карта дня и кубики по дням, под ними плитки (2×2 на телефоне, четыре в ряд на широком);
    // «Советы» — внизу, после подписок, перед «Источниками данных»
    const layout = await page.evaluate(() => {
      const rect = node => node.getBoundingClientRect();
      const tiles = [...document.querySelectorAll('.money-kpis > .money-tile')].map(rect);
      const hero = rect(document.querySelector('.money-hero'));
      const tipsCard = rect(document.querySelector('.money-tips'));
      const flow = rect(document.querySelector('.money-flow'));
      const subs = rect(document.querySelector('.money-subs'));
      const src = rect(document.querySelector('.money-src'));
      // Ряд плиток высотой по самой высокой: у неё от последней строки до низа — только отступ, без пустого места
      const rowGap = new Map();
      for (const tile of document.querySelectorAll('.money-kpis > .money-tile')) {
        const last = [...tile.children].filter(child => child.getClientRects().length).pop();
        const top = Math.round(rect(tile).top);
        rowGap.set(top, Math.min(rowGap.get(top) ?? Infinity, rect(tile).bottom - rect(last).bottom));
      }
      return {
        rows: new Set(tiles.map(r => Math.round(r.top))).size,
        cols: new Set(tiles.map(r => Math.round(r.left))).size,
        under: tiles.every(r => r.top >= Math.max(hero.bottom, flow.bottom) - 0.5) && !document.querySelector('.money-hero .money-flow, .money-hero #money-chart'),
        side: flow.left > hero.right && Math.abs(flow.top - hero.top) < 1,
        below: flow.top >= hero.bottom - 0.5,
        tipsLast: (subs.right < tipsCard.left || tipsCard.top >= subs.bottom - 0.5) && src.top >= tipsCard.bottom - 0.5,
        tall: tiles.every(r => r.height >= 44),
        compact: [...rowGap.values()].every(gap => gap <= 20),
        scroll: document.documentElement.scrollWidth <= window.innerWidth,
        tipButtons: [...document.querySelectorAll('#money-tips .money-tip-go')].map(b => b.getBoundingClientRect().height),
      };
    });
    if (width > 1180) {
      assert.deepEqual([layout.rows, layout.cols], [1, 4], 'Four tiles in a row');
      assert.equal(layout.side, true, 'Cubes beside the day sum');
    } else {
      assert.equal(layout.below, true, 'Cubes right under the hero');
      assert.deepEqual([layout.rows, layout.cols], [2, 2], 'Tiles 2×2 on a phone');
      assert.ok(layout.tipButtons.every(h => h >= 44), `Tip buttons ≥44px: ${layout.tipButtons}`);
    }
    assert.equal(layout.under, true, 'Tiles under the hero and the cubes');
    assert.equal(layout.tipsLast, true, 'Tips at the bottom, before data sources');
    assert.equal(layout.tall, true);
    assert.equal(layout.compact, true, 'No tall empty bottoms in the tiles');
    assert.equal(layout.scroll, true, `No horizontal scroll at ${width}px`);

    // Плитка «Подписки» и кнопка совета ведут к карточке
    await page.locator('#money-kpi-subs-tile').evaluate(button => button.click());
    assert.equal(await page.evaluate(() => document.activeElement?.getAttribute('aria-labelledby')), 'money-subs-title');
    await page.locator('#money-tips [data-money-goto="money-budget"]').evaluate(button => button.click());
    assert.equal(await page.evaluate(() => document.activeElement?.getAttribute('aria-labelledby')), 'money-budget-title');

    // «€»: плитки пересчитываются; доход без курса на 3-е — по валютам как есть
    await pick('EUR');
    assert.deepEqual(await value('today'), ['20,20 €']);
    assert.deepEqual(await value('week'), ['20,20 €']);
    assert.deepEqual(await value('income'), ['+50 000 ₽', '+100 €']);
    assert.deepEqual(await value('subs'), ['35,10 €']);  // 30 € + 500 ₽ / 98 = 5,10 €
    assert.equal(clean(await delta.textContent()), '▲40% больше к тем же дням прошлого месяца');
    // Неделя: в доходе поступления семи дней; сравнение с прошлым месяцем — только при «Месяц»
    await pick('RUB');
    await period('week');
    assert.deepEqual(await value('income'), ['+60 000 ₽']);
    assert.equal(await note('income'), 'поступления на карты за неделю');
    assert.equal(await delta.isVisible(), false);
    await period('today');
    assert.deepEqual(await value('income'), ['Нет поступлений']);
    await period('month');

    // Нет курса на сегодня: «Сегодня» по валютам как есть, без выдуманной цифры
    payload = base();
    payload.spend.totals_fx.RUB.today = null;
    await open();
    assert.deepEqual(await value('today'), ['1 000 ₽', '10 €']);
    assert.equal(await page.locator('#money-kpi-today-tile').getAttribute('title'), null);

    // Без курсов вовсе: подписки и доход по валютам, сравнение по разным валютам не считаем
    payload = base();
    delete payload.spend.fx;
    delete payload.spend.totals_fx;
    await open();
    assert.deepEqual(await value('today'), ['1 000 ₽', '10 €']);
    assert.deepEqual(await value('income'), ['+50 000 ₽', '+100 €']);
    assert.deepEqual(await value('subs'), ['30 €', '500 ₽']);
    assert.equal(await delta.isVisible(), false);
    assert.equal((await tips()).some(text => text.includes('больше, чем в те же дни')), false);

    // Одна валюта без курса — сравнение всё равно есть; падение — зелёная стрелка, совета нет
    payload = base();
    delete payload.spend.fx;
    delete payload.spend.totals_fx;
    Object.assign(payload.spend, { month: { RUB: 3000 }, prev_month_same_days: { RUB: 4000 } });
    await open();
    assert.equal(clean(await delta.textContent()), '▼25% меньше к тем же дням прошлого месяца');
    assert.equal(await delta.getAttribute('data-dir'), 'down');

    // Итоги пусты, а расходы сегодня есть — не «0», а «Итог пока недоступен»
    payload = base();
    delete payload.spend.fx;
    delete payload.spend.totals_fx;
    payload.spend.today = {};
    await open();
    assert.deepEqual(await value('today'), ['Итог пока недоступен']);

    // Тихо: трат нет, подписок нет, бюджет в плане — «Пока всё спокойно», без нулей и прочерков в цифрах
    payload = { state: 'ready',
      spend: { as_of: day, today: {}, week: {}, month: {}, year: {}, period_start: '2025-01-01', period_ops: [], period_ops_capped: false },
      finance: { updated_at: `${day}T09:00:00Z`, hidden: [], due: [], budget: { RUB: [{ category: 'Fixture Home', spent: 100, plan: 500 }] } },
      subscriptions: { updated_at: `${day}T08:00:00Z`, services: [], alerts: [], monthly_totals: {} } };
    await open();
    assert.deepEqual(await value('today'), ['Трат нет']);
    assert.deepEqual(await value('week'), ['Трат нет']);
    assert.deepEqual(await value('income'), ['Нет поступлений']);
    assert.deepEqual(await value('subs'), ['Активных нет']);
    assert.deepEqual(await tips(), ['Пока всё спокойно']);
    assert.equal(await page.locator('#money-tips .money-tip-go').count(), 0);
    assert.equal(await delta.isVisible(), false);

    // Данных нет совсем — «—» и «нет данных», а не 0
    payload = { state: 'ready', spend: {}, finance: { updated_at: null, hidden: [] }, subscriptions: {} };
    await open();
    for (const id of ['today', 'week', 'income', 'subs']) assert.deepEqual(await value(id), ['—'], id);
    assert.equal(await note('income'), 'нет данных о поступлениях');
    assert.equal(await note('subs'), 'нет данных');
    assert.deepEqual(await tips(), ['Пока всё спокойно']);

    // Данные за вчера: «Сегодня» честно подписан датой
    payload = base();
    payload.spend.as_of = '2025-01-07';
    await open();
    assert.equal(await note('today'), 'за 7 янв.');

    // Ревью #361 r2: копейки в плитках как у главного итога
    payload = base();
    delete payload.spend.fx;
    delete payload.spend.totals_fx;
    payload.spend.today = { RUB: 123.51 };
    await open();
    assert.deepEqual(await value('today'), ['123,51 ₽']);

    // Ревью #361 r2: старый формат без period_ops — покупка из recent, итогов нет → не «Трат нет»
    payload = base();
    delete payload.spend.fx;
    delete payload.spend.totals_fx;
    Object.assign(payload.spend, { today: {}, week: {}, period_ops: null, recent: [op(day, 'purchase', 10, 'EUR', 'Fixture Recent')] });
    await open();
    assert.deepEqual(await value('today'), ['Итог пока недоступен']);
    assert.deepEqual(await value('week'), ['Итог пока недоступен']);

    // Ревью #361 r2: список обрезан или есть операция без даты — не «Нет поступлений», а «данных недостаточно»
    for (const tweak of [
      spend => Object.assign(spend, { period_ops_capped: true, period_ops: [op(day, 'purchase', 1, 'RUB', 'Fixture Cap')] }),
      spend => Object.assign(spend, { period_ops: [op(day, 'purchase', 1, 'RUB', 'Fixture Buy'), op('', 'income', 5, 'RUB', 'Fixture Undated')] }),
    ]) {
      payload = base();
      tweak(payload.spend);
      await open();
      assert.deepEqual(await value('income'), ['—']);
      assert.equal(await note('income'), 'данных недостаточно за месяц');
    }

    // Ревью #361 r2: снимок за прошлую неделю — у «Недели» даты, а не «с понедельника»
    payload = base();
    payload.spend.as_of = '2024-12-29';
    await open();
    assert.equal(await note('week'), '23 дек. — 29 дек.');

    // Цена изменилась и крупный получатель — свои советы; отменённая подписка с новой ценой не в счёт
    payload = base();
    payload.finance.budget = {};
    payload.spend.prev_month_same_days = {};
    payload.subscriptions.services = payload.subscriptions.services.filter(s => s.service === 'Fixture Price' || s.service === 'Fixture Gone');
    payload.spend.month = { RUB: 5000 };
    payload.spend.top_month = [{ merchant: 'Fixture Big Shop', amount: 3000, currency: 'RUB' }];
    await open();
    assert.deepEqual(await tips(), [
      'Изменилась цена: Fixture Price — проверь, нужна ли ещё',
      'Больше всего в этом месяце — Fixture Big Shop: 3 000 ₽, 60% всех трат',
    ]);
    // Небольшая доля крупнейшего получателя — не повод для совета
    payload.spend.top_month = [{ merchant: 'Fixture Small Shop', amount: 500, currency: 'RUB' }];
    payload.subscriptions.services = [];
    await open();
    assert.deepEqual(await tips(), ['Пока всё спокойно']);
    // Несколько пробных и категорий сверх плана — одной строкой каждое
    payload = base();
    payload.spend.prev_month_same_days = {};
    payload.finance.budget.EUR = [{ category: 'Fixture Trips', spent: 90, plan: 30 }, { category: 'Fixture Bars', spent: 31, plan: 30 }];
    payload.subscriptions.services = [1, 2, 3].map(i => ({ service: `Fixture Trial ${i}`, status: 'trial' }));
    await open();
    assert.deepEqual(await tips(), [
      '«Fixture Trips» и ещё 2 категории — больше плана месяца',
      'Пробный период у 3 подписок: Fixture Trial 1, Fixture Trial 2 и ещё 1 — отмени лишние заранее',
    ]);

    // Макс 21.12 «пропали расходы»: день только начался — у «Сегодня» вчерашние траты из графика по дням,
    // в выбранной валюте по курсу дня (7-го: 1 € = 100 ₽): 300 ₽ + 2 € = 500 ₽
    const hint = page.locator('#money-hero-hint');
    const quietDay = () => {
      const data = base();
      Object.assign(data.spend, { today: {}, daily: { RUB: [['2025-01-06', 100], ['2025-01-07', 300], [day, 0]], EUR: [['2025-01-06', 0], ['2025-01-07', 2], [day, 0]] } });
      data.spend.period_ops = data.spend.period_ops.filter(item => item.date !== day);
      for (const cur of ['RUB', 'EUR', 'USD']) data.spend.totals_fx[cur].today = 0;
      return data;
    };
    payload = quietDay();
    await open();
    assert.equal(await note('today'), 'вчера 500 ₽');
    assert.equal(await note('week'), 'последние 7 дней', 'No daily data for the week before: no hint');
    assert.equal(await hint.isVisible(), false, 'Month total is not empty: no hint in the hero');
    await period('today');
    assert.equal(await hint.isVisible(), true);
    assert.equal(clean(await hint.textContent()), 'Вчера 500 ₽');
    await pick('EUR');
    assert.equal(await note('today'), 'вчера 5 €');
    assert.equal(clean(await hint.textContent()), 'Вчера 5 €');
    await pick('RUB');
    await period('month');
    assert.equal(await hint.isVisible(), false);
    // Без курсов — по валютам как есть; вчерашнего дня нет в данных — подсказки нет (неизвестно ≠ 0)
    payload = quietDay();
    delete payload.spend.fx;
    delete payload.spend.totals_fx;
    await open();
    assert.equal(await note('today'), 'вчера 300 ₽ + 2 €');
    payload = quietDay();
    payload.spend.daily = { RUB: [[day, 0]] };
    await open();
    assert.equal(await note('today'), '');
    // Вчера трат не было — так и сказано
    payload = quietDay();
    payload.spend.daily = { RUB: [['2025-01-07', 0], [day, 0]] };
    await open();
    assert.equal(await note('today'), 'вчера трат нет');

    // Понедельник, а список операций не покрывает семь дней (начинается 1 января): неделя с понедельника.
    // У «Недели» — прошлая неделя (30 дек. — 5 янв.), с понедельника и в hero при «Неделя»
    await page.clock.setSystemTime(new Date('2025-01-06T12:00:00Z'));
    payload = base();
    Object.assign(payload.spend, { as_of: '2025-01-06', today: {}, week: {},
      // Сплошной ряд с нулями, как у Jarvis (sms_spend.py): 29 дек. — до прошлой недели, в сумму не входит
      daily: { RUB: [['2024-12-29', 999], ['2024-12-30', 100], ['2024-12-31', 0], ['2025-01-01', 0], ['2025-01-02', 0],
        ['2025-01-03', 250], ['2025-01-04', 0], ['2025-01-05', 50], ['2025-01-06', 0]] } });
    payload.spend.period_ops = payload.spend.period_ops.filter(item => item.date < '2025-01-06');
    for (const cur of ['RUB', 'EUR', 'USD']) Object.assign(payload.spend.totals_fx[cur], { today: 0, week: 0 });
    await open();
    assert.equal(await page.locator('#money-kpi-week-note').textContent(), 'прошлая неделя 400 ₽');
    assert.equal(await note('today'), 'вчера 50 ₽');
    await period('week');
    assert.equal(clean(await hint.textContent()), 'Прошлая неделя 400 ₽');
    // Макс 21.12: неделя без операций — в ленте прошлая неделя с подписью, строки те же (описание и сумма)
    const fallback = page.locator('#money-ops-fallback');
    const opsText = async () => (await page.locator('#money-spend-ops .money-op-main b').allTextContents()).map(clean);
    assert.equal(await fallback.isVisible(), true);
    assert.equal(clean(await fallback.textContent()), 'На этой неделе операций нет · прошлая неделя, 30 дек. — 5 янв.');
    assert.deepEqual((await opsText()).sort(), ['Fixture Rub Salary', 'Между своими', 'Между своими'].sort());
    assert.equal(clean(await page.locator('#money-period-dates').textContent()), '30 дек. 2024 г. — 5 янв. 2025 г.');
    assert.equal(await page.locator('#money-period-total [data-money-jump]').count(), 0, 'Zero total does not jump to last week');
    // «День»: вчерашние операции, подсказка в hero ведёт к ним
    await period('today');
    assert.equal(clean(await fallback.textContent()), 'Сегодня операций нет · вчера, 5 янв.');
    assert.deepEqual((await opsText()).sort(), ['Между своими', 'Между своими']);
    assert.match(clean(await page.locator('#money-spend-ops time').first().textContent()), /^Вчера, 5 января/);
    await hint.locator('[data-money-jump]').click();
    assert.equal(await page.evaluate(() => document.activeElement?.id), 'money-spend-ops');
    // Месяц: свои операции, без подписи о прошлом периоде
    await period('month');
    assert.equal(await fallback.isVisible(), false);
    // Сегодня операция есть — только сегодняшние строки, вчерашние не подмешиваются
    payload.spend.period_ops.push(op('2025-01-06', 'purchase', 5, 'RUB', 'Fixture Monday Buy'));
    await open();
    await period('today');
    assert.equal(await fallback.isVisible(), false);
    assert.deepEqual(await opsText(), ['Fixture Monday Buy']);
    await period('week');
    assert.equal(await page.locator('#money-range [data-days="7"]').getAttribute('aria-pressed'), 'true', 'Chart follows the period');
    await period('month');
    assert.equal(await page.locator('#money-range [data-days="31"]').getAttribute('aria-pressed'), 'true');
    // Ревью #409: в прошлой неделе больше 20 операций — «Показать ещё» листает и её, итог дня сходится со строками
    payload.spend.period_ops = payload.spend.period_ops.filter(item => item.date < '2025-01-06')
      .concat(Array.from({ length: 25 }, (_, i) => op('2025-01-02', 'purchase', 1, 'RUB', `Fixture Last Week ${i + 1}`)));
    await open();
    await period('week');
    const lastWeekMore = page.locator('#money-ops-more');
    assert.equal(clean(await lastWeekMore.textContent()), 'Показать ещё 8 из 8');
    assert.equal(await page.locator('#money-spend-ops .money-day-ops > li').count(), 20);
    await lastWeekMore.click();
    assert.equal(await page.locator('#money-spend-ops .money-day-ops > li').count(), 28);
    assert.equal(await lastWeekMore.count(), 0);
    // Среда, за семь дней операций нет — прошлая неделя не подставляется
    await page.clock.setSystemTime(new Date('2025-01-08T12:00:00Z'));
    payload = base();
    payload.spend.period_ops = payload.spend.period_ops.filter(item => item.date < '2025-01-02');
    await open();
    await period('week');
    assert.equal(await page.locator('#money-ops-fallback').isVisible(), false);
    assert.match(clean(await page.locator('#money-spend-ops').textContent()), /В ленте нет операций за этот период/);
    assert.deepEqual(errors, []);
  } finally {
    await page.close();
  }
}

(async () => {
  const browser = await chromium.launch();
  try {
    for (const width of [1440, 390]) await check(browser, width);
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

    def test_own_transfers_period_list_and_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "money-period.cjs"
            script.write_text(PERIOD_SCRIPT, encoding="utf-8")
            result = subprocess.run(
                ["node", str(script), str(PAGE)], capture_output=True, text=True, timeout=60
            )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_data_day_in_paris_and_midnight_rerender(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "money-day.cjs"
            script.write_text(DAY_SCRIPT, encoding="utf-8")
            result = subprocess.run(
                ["node", str(script), str(PAGE)], capture_output=True, text=True, timeout=60
            )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_currency_lines_and_one_currency_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "money-fx.cjs"
            script.write_text(FX_SCRIPT, encoding="utf-8")
            result = subprocess.run(
                ["node", str(script), str(PAGE)], capture_output=True, text=True, timeout=90
            )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_money_department_tiles_and_tips(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "money-dept.cjs"
            script.write_text(DEPT_SCRIPT, encoding="utf-8")
            result = subprocess.run(
                ["node", str(script), str(PAGE)], capture_output=True, text=True, timeout=90
            )
        self.assertEqual(result.returncode, 0, result.stderr)
