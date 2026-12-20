"""«Статистика» и «Советы агента» на вкладке «Деньги» (Макс 16.12) — синтетика в браузере."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_media_publication_feed import has_playwright


PAGE = Path(__file__).resolve().parents[1] / "mac-mini-dashboard" / "index.html"
SCRIPT = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');
const { chromium } = require('playwright');

const html = fs.readFileSync(process.argv[2], 'utf8');
const shots = process.argv[3] || '';
const day = '2025-01-08';
const month = (m, total, complete = true, days = 31) => ({ month: m, total_cents: total, complete, days_with_data: days, categories: [], top: [] });
const cat = (label, avg, last, change, share = 10) => ({ label, avg_cents: avg, last_cents: last, change_pct: change, share_pct: share });
const stats = () => ({
  updated_at: `${day}T07:00:00+01:00`, currency: 'RUB', since: '2024-10-01',
  months: [month('2024-10', 4512345), month('2024-11', 5230000), month('2024-12', 4877799), month('2025-01', 1234567, false, 8)],
  average_month_cents: 4873381,
  categories: [
    cat('Fixture Food', 1800000, 600000, 12.4, 37), cat('Fixture Transport', 600000, 100000, -20, 12), cat('Fixture New', 0, 50000, null, 1),
    cat('Fixture Home', 900000, 300000, 0), cat('Fixture Fun', 400000, 200000, 55.5), cat('Fixture Health', 300000, 10000, -80),
    cat('Fixture Gifts', 200000, 0, -100), cat('Fixture Other', 100000, 40000, 5),
  ],
  unconverted: [{ currency: 'EUR', cents: 1250 }],
});
const advice = () => ({
  updated_at: `${day}T09:00:00+01:00`, based_on: '2025-01-07', status: 'ok', model: 'fixture-model',
  items: [
    { title: 'Fixture: еда дороже обычного', text: 'Fixture text about food spending this month.', category: 'Fixture Food', saving_cents: 150000 },
    { title: 'Fixture: без суммы', text: 'Fixture text without saving.', category: null, saving_cents: null },
  ],
});
const base = () => ({
  state: 'ready',
  spend: {
    as_of: day, today: { RUB: 1000 }, week: { RUB: 2000 }, month: { RUB: 12345.67 }, year: { RUB: 12345.67 },
    prev_month_same_days: { RUB: 10000 }, period_start: '2025-01-01', period_ops_capped: false,
    period_ops: [{ date: day, time: '12:00', kind: 'purchase', amount: 1000, currency: 'RUB', merchant: 'Fixture Shop' }],
    daily: { RUB: [['2025-01-07', 1000], [day, 1000]] },
    fx: { source: 'ЦБ РФ', updated_at: null, rates: { [day]: { EUR: 100, USD: 90 } } },
    totals_fx: { RUB: { today: 1000, week: 2000, month: 12345.67, year: 12345.67 }, EUR: { today: 10, week: 20, month: 123.46, year: 123.46 },
      USD: { today: 11.11, week: 22.22, month: 137.17, year: 137.17 } },
  },
  finance: { updated_at: `${day}T09:00:00Z`, hidden: [], due: [], budget: { RUB: [{ category: 'Fixture Food', spent: 3000, plan: 2000 }] } },
  subscriptions: { updated_at: `${day}T08:00:00Z`, services: [], alerts: [], monthly_totals: {} },
  stats: stats(),
  advice: advice(),
});

async function until(check, message) {
  for (let attempt = 0; attempt < 150; attempt++) {
    if (await check()) return;
    await delay(20);
  }
  assert.fail(message);
}
const clean = text => (text || '').replace(/\s+/g, ' ').trim();

// Контраст текста карточки: стекло карточки поверх самого светлого места фона темы (худший случай для белого текста)
function contrast({ backdrop, selectors }) {
  const parse = value => { const n = value.match(/[\d.]+/g).map(Number); return { r: n[0], g: n[1], b: n[2], a: n.length > 3 ? n[3] : 1 }; };
  const over = (top, bottom) => ({ r: top.r * top.a + bottom.r * (1 - top.a), g: top.g * top.a + bottom.g * (1 - top.a), b: top.b * top.a + bottom.b * (1 - top.a), a: 1 });
  const lum = c => [c.r, c.g, c.b].map(v => { v /= 255; return v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; })
    .reduce((acc, v, i) => acc + v * [.2126, .7152, .0722][i], 0);
  return selectors.map(selector => {
    const node = document.querySelector(selector);
    if (!node) return [selector, 0];
    const bg = over(parse(getComputedStyle(node.closest('.money-card')).backgroundColor), parse(backdrop));
    const fg = over(parse(getComputedStyle(node).color), bg);
    const [a, b] = [lum(fg), lum(bg)].sort((x, y) => y - x);
    return [selector, (a + .05) / (b + .05)];
  });
}

async function check(browser, width, scheme) {
  const page = await browser.newPage({ viewport: { width, height: 900 }, colorScheme: scheme });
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
  const card = page.locator('#money-stats');
  const adviceBox = page.locator('#money-advice-box');
  const open = async () => {
    await page.goto('http://dashboard.test/?tab=money');
    await until(async () => (await page.locator('#money-body').isVisible()) && (await page.locator('#money-tips li').count()) > 0, 'Money did not render');
    // «Советы» — свёрнутая карточка внизу (Макс 21.12): раскрываем, чтобы проверить содержимое
    assert.equal(await page.locator('#money-tips-card').evaluate(details => details.open), false);
    await page.locator('#money-tips-card').evaluate(details => { details.open = true; });
  };

  try {
    await page.clock.install({ time: new Date(`${day}T12:00:00Z`) });
    await page.addInitScript(dark => {
      localStorage.removeItem('money-fx-currency');
      // Тема Command Center живёт в localStorage («command-center.theme.v3»), по умолчанию светлая
      if (dark) localStorage.setItem('command-center.theme.v3', 'dark'); else localStorage.removeItem('command-center.theme.v3');
    }, scheme === 'dark');
    await open();

    // Статистика: карточка сразу после графика, в рублях, с датой начала
    assert.equal(await card.isVisible(), true);
    assert.equal(await page.evaluate(() => document.querySelector('.money-console').nextElementSibling.id), 'money-stats');
    assert.equal(clean(await page.locator('#money-stats-note').textContent()), 'в ₽ · с 1 окт. 2024 г.');
    assert.deepEqual((await page.locator('#money-stats-sum > div').allInnerTexts()).map(clean),
      ['В среднем за месяц 48 734 ₽', 'январь 2025, неполный 12 346 ₽']);
    // Столбики по месяцам: неполный месяц пунктиром и подписан, среднее — пунктирная линия
    const chart = page.locator('#money-stats-chart svg');
    assert.equal(await chart.locator('rect').count(), 4);
    assert.equal(await chart.locator('rect[data-partial]').count(), 1);
    assert.equal(await chart.locator('line[data-avg]').count(), 1);
    assert.ok((await chart.locator('text').allTextContents()).includes('неполный'), 'Partial month labelled in the chart');
    assert.match(clean(await chart.locator('g title').last().textContent()), /^январь 2025: 12 345,67 ₽ — неполный, данные за 8 дн\.$/);
    assert.equal(clean(await page.locator('#money-stats-legend').textContent()), 'полный месяц неполный среднее 48 734 ₽');
    assert.match(clean(await page.locator('#money-stats-chart').getAttribute('aria-label')), /январь 2025 12 345,67 ₽ \(неполный\)\. В среднем за полный месяц 48 733,81 ₽$/);
    // Категории: среднее, этот месяц, ▲ рост — цвет внимания, ▼ падение — спокойный, null — «—»
    const rows = page.locator('#money-stats-cats > li');
    assert.equal(await rows.count(), 8);
    assert.equal(clean(await rows.nth(0).textContent()), 'Fixture Food ▲ 12,4% больше среднего в среднем 18 000 ₽ в месяц · в этом месяце 6 000 ₽');
    assert.deepEqual(await page.locator('#money-stats-cats .money-stats-chg').evaluateAll(nodes => nodes.slice(0, 4).map(n => n.dataset.dir)),
      ['up', 'down', 'none', 'same']);
    assert.equal(clean(await rows.nth(2).locator('.money-stats-chg').textContent()), '— нет сравнения');
    // #380: категория без истории — «раньше не было», а не «в среднем 0 ₽»
    assert.equal(clean(await rows.nth(2).textContent()), 'Fixture New — нет сравнения раньше не было · в этом месяце 500 ₽');
    const tone = await page.evaluate(() => {
      const color = sel => getComputedStyle(document.querySelector(sel)).color;
      return { up: color('.money-stats-chg[data-dir="up"]'), down: color('.money-stats-chg[data-dir="down"]') };
    });
    assert.notEqual(tone.up, tone.down);
    assert.equal(tone.up, 'rgb(255, 224, 138)', 'Growth in the attention colour (--mm-warning)');
    assert.equal(tone.down, 'rgb(169, 236, 192)', 'Drop in the calm colour (--mm-success)');
    // Длинный список сворачивается: видно 6, кнопка «Ещё 2»
    assert.equal(await rows.nth(6).isVisible(), false);
    const fold = page.locator('#money-stats button[data-money-fold="money-stats-cats"]');
    assert.equal(clean(await fold.textContent()), 'Ещё 2');
    assert.equal(clean(await page.locator('#money-stats-fx').textContent()), 'Нет курса — не вошло в суммы: 12,5 €');

    // Советы агента — своей группой над правилами, с подписью и суммой экономии
    assert.equal(await adviceBox.isVisible(), true);
    assert.equal(clean(await page.locator('#money-advice-meta').textContent()), 'агент · обновлено 8 янв., 09:00');
    assert.equal(await page.locator('#money-advice-stale').isVisible(), false);
    assert.deepEqual((await page.locator('#money-advice > li p').allInnerTexts()).map(clean), [
      'Fixture: еда дороже обычного Fixture text about food spending this month. Fixture Food · можно сэкономить ≈ 1 500 ₽',
      'Fixture: без суммы Fixture text without saving.',
    ]);
    // В заголовке свёрнутой карточки: 2 совета агента + 2 по правилам, самая большая экономия
    assert.equal(clean(await page.locator('#money-tips-card > summary').textContent()), 'Советы 4 · самый крупный совет ≈ 1 500 ₽');
    const order = await page.evaluate(() => document.getElementById('money-advice-box').getBoundingClientRect().bottom
      <= document.getElementById('money-tips').getBoundingClientRect().top + .5);
    assert.equal(order, true, 'Agent advice above rule tips');
    assert.deepEqual((await page.locator('#money-tips > li p').allTextContents()).map(clean),
      ['«Fixture Food» — уже на 1 000 ₽ больше плана месяца', 'Тратишь на 23% больше, чем в те же дни прошлого месяца']);

    assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), scheme);
    // Раскладка: без горизонтальной прокрутки, кнопки ≥44px на телефоне, карточка в ширину страницы
    const layout = await page.evaluate(() => {
      const box = document.getElementById('money-body').getBoundingClientRect();
      const stats = document.getElementById('money-stats').getBoundingClientRect();
      const flow = document.querySelector('.money-flow').getBoundingClientRect();
      const svg = document.querySelector('#money-stats-chart svg').getBoundingClientRect();
      return { scroll: document.documentElement.scrollWidth <= window.innerWidth, below: stats.top >= flow.bottom - .5,
        inside: stats.left >= box.left - .5 && stats.right <= box.right + .5 && svg.right <= stats.right + .5,
        fold: document.querySelector('#money-stats button[data-money-fold]').getBoundingClientRect().height };
    });
    assert.equal(layout.scroll, true, `No horizontal scroll at ${width}px`);
    assert.equal(layout.below, true, 'Stats card below the chart card');
    assert.equal(layout.inside, true, 'Stats card and chart inside the page');
    assert.ok(layout.fold >= 44, `Fold button ≥44px at ${width}px: ${layout.fold}`);

    // Контраст ≥ 4.5 в светлой и тёмной теме: стекло поверх самого светлого места фона
    const backdrop = scheme === 'dark' ? 'rgb(11, 29, 54)' : 'rgb(255, 255, 255)';
    const ratios = await page.evaluate(contrast, { backdrop, selectors: [
      '#money-stats-note', '#money-stats-sum span', '#money-stats-legend', '#money-stats-cats > li > b', '#money-stats-cats > li > span:last-child',
      '.money-stats-chg[data-dir="up"]', '.money-stats-chg[data-dir="down"]', '.money-stats-chg[data-dir="none"]', '#money-stats-fx',
      '#money-advice-meta', '#money-advice > li p', '.money-advice-foot', '.money-advice-foot b', '#money-tips-sum'] });
    for (const [selector, ratio] of ratios) assert.ok(ratio >= 4.5, `Contrast ${selector} ${ratio.toFixed(2)} in ${scheme}`);

    if (shots) {
      await page.screenshot({ path: path.join(shots, `money-stats-${width}-${scheme}.png`), fullPage: true });
      await card.screenshot({ path: path.join(shots, `money-stats-card-${width}-${scheme}.png`) });
      await page.locator('.money-tips').screenshot({ path: path.join(shots, `money-advice-card-${width}-${scheme}.png`) });
    }

    // «€»: статистика остаётся в рублях и так и подписана
    await page.locator('#money-fx [data-money-fx="EUR"]').evaluate(button => button.click());
    assert.match(clean(await page.locator('#money-stats-note').textContent()), /^в ₽/);
    assert.match(clean(await page.locator('#money-stats-sum').textContent()), /48 734 ₽/);

    // #380: месяц, где у части операций нет курса (total null), виден — посчитанной частью, пунктиром, «нет курса»
    payload = base();
    payload.stats.months[3] = { ...payload.stats.months[3], total_cents: null, converted_cents: 1000000 };
    await open();
    assert.equal(await chart.locator('rect').count(), 4);
    assert.equal(await chart.locator('rect[data-partial]').count(), 1);
    assert.ok((await chart.locator('text').allTextContents()).includes('нет курса'), 'No-FX month labelled in the chart');
    assert.match(clean(await chart.locator('g title').last().textContent()), /^январь 2025: 10 000 ₽ — посчитано без операций, для которых нет курса$/);
    assert.deepEqual((await page.locator('#money-stats-sum > div').allInnerTexts()).map(clean),
      ['В среднем за месяц 48 734 ₽', 'январь 2025, часть без курса 10 000 ₽']);
    assert.equal(clean(await page.locator('#money-stats-legend').textContent()), 'полный месяц нет курса среднее 48 734 ₽');
    assert.equal(await chart.locator('circle[data-nofx]').count(), 1);
    // Ревью #389, круг 2: узкий график, 12 месяцев, неполный и без курса вместе — у месяца без курса своя точка,
    // в легенде оба состояния отдельно, точка внутри графика
    payload = base();
    payload.stats.months = Array.from({ length: 12 }, (_, i) => month(`2024-${String(i + 1).padStart(2, '0')}`, 4000000 + i * 10000));
    payload.stats.months[10] = { ...payload.stats.months[10], total_cents: null, converted_cents: 9000000, complete: false };
    payload.stats.months[11] = month('2024-12', 1000000, false, 8);
    await page.setViewportSize({ width: 320, height: 900 });
    await open();
    const dots = await page.evaluate(() => [...document.querySelectorAll('#money-stats-chart svg circle[data-nofx]')].map(c => +c.getAttribute('cy') - +c.getAttribute('r')));
    assert.equal(dots.length, 1, 'Exactly one no-FX marker');
    assert.ok(dots[0] >= 0, 'Marker inside the chart');
    assert.equal(await chart.locator('text').filter({ hasText: /^(нет курса|неполный)$/ }).count(), 0, 'Narrow chart has no bar labels');
    assert.equal(clean(await page.locator('#money-stats-legend').textContent()), 'полный месяц неполный нет курса среднее 48 734 ₽');
    await page.setViewportSize({ width, height: 900 });
    // #390: линия среднего проходит прямо по точке «нет курса» — точка поверх линии
    payload = base();
    payload.stats.months = [month('2024-12', 4000000), { ...month('2025-01', null, false, 8), converted_cents: 3000000 }];
    payload.stats.average_month_cents = 3230000;  // линия на высоте точки: столбик 3 000 000 коп. + 6px отступа ≈ 230 000 коп. на этой шкале
    await open();
    const overlap = await page.evaluate(() => {
      const svg = document.querySelector('#money-stats-chart svg');
      const dot = svg.querySelector('circle[data-nofx]'), avg = svg.querySelector('line[data-avg]');
      const cy = +dot.getAttribute('cy'), ay = +avg.getAttribute('y1');
      const style = getComputedStyle(dot);
      return { cy, ay, dotLast: !!(avg.compareDocumentPosition(dot) & Node.DOCUMENT_POSITION_FOLLOWING),
        stroke: style.stroke, fill: style.fill, width: parseFloat(style.strokeWidth) };
    });
    assert.equal(overlap.dotLast, true, 'Marker above the average line in the SVG order');
    assert.notEqual(overlap.stroke, 'none');
    assert.notEqual(overlap.stroke, overlap.fill);
    assert.ok(overlap.width >= 1.5, 'Marker outline is visible');
    assert.ok(Math.abs(overlap.cy - overlap.ay) <= 2, `Average line passes through the marker: ${JSON.stringify(overlap)}`);
    // Месяц без итога и без посчитанной части не рисуется
    payload = base();
    payload.stats.months[3] = { ...payload.stats.months[3], total_cents: null, converted_cents: null };
    await open();
    assert.equal(await chart.locator('rect').count(), 3);

    // Советы устарели: ошибка агента или снимок старше 48 часов — пометка, старые советы на месте
    payload = base();
    payload.advice.status = 'error';
    await open();
    assert.equal(await page.locator('#money-advice-stale').isVisible(), true);
    assert.equal(clean(await page.locator('#money-advice-stale').textContent()), 'советы агента устарели');
    assert.equal(await page.locator('#money-advice > li').count(), 2);
    // Ревью #408: в заголовке свёрнутой карточки у устаревших советов нет суммы экономии — только пометка
    assert.equal(clean(await page.locator('#money-tips-sum').textContent()), '4 · советы агента устарели');
    payload = base();
    payload.advice.updated_at = '2025-01-06T09:00:00+01:00';
    await open();
    assert.equal(await page.locator('#money-advice-stale').isVisible(), true);
    assert.doesNotMatch(await page.locator('#money-tips-sum').textContent(), /₽/, 'No saving from advice older than 48 hours');
    payload = base();
    payload.advice.updated_at = '2025-01-06T14:00:00+01:00';  // 47 часов — ещё свежие
    await open();
    assert.equal(await page.locator('#money-advice-stale').isVisible(), false);
    // Через два часа те же данные — пометка появляется без новой отрисовки всей вкладки
    await page.clock.fastForward(2 * 3600 * 1000);
    await until(() => page.locator('#money-advice-stale').isVisible(), 'Stale mark after 48 hours');

    // Нет файла советов — только советы-правила, как раньше
    payload = base();
    payload.advice = null;
    await open();
    assert.equal(await adviceBox.isVisible(), false);
    assert.equal(await page.locator('#money-tips > li').count(), 2);
    assert.equal(clean(await page.locator('#money-tips-sum').textContent()), '2');

    // Нет ни одного полного месяца — пометка «копится», но график и суммы уже видны; без среднего (ревью #389)
    payload = base();
    payload.stats.months = [month('2025-01', 1234567, false, 8)];
    payload.stats.average_month_cents = null;
    payload.stats.categories = [cat('Fixture Food', 0, 600000, null, null)];
    payload.stats.unconverted = [];
    await open();
    assert.equal(await page.locator('#money-stats-empty').isVisible(), true);
    assert.equal(clean(await page.locator('#money-stats-empty').textContent()), 'Статистика копится: нужен хотя бы один полный месяц');
    assert.equal(await page.locator('#money-stats-body').isVisible(), true);
    assert.equal(await page.locator('#money-stats-chart svg rect').count(), 1);
    assert.equal(clean(await page.locator('#money-stats-legend').textContent()), 'неполный', '#390: no «полный месяц» without a complete month');
    assert.deepEqual((await page.locator('#money-stats-sum > div').allInnerTexts()).map(clean), ['январь 2025, неполный 12 346 ₽']);
    assert.equal(clean(await page.locator('#money-stats-cats > li').first().textContent()), 'Fixture Food — нет сравнения в этом месяце 6 000 ₽');
    assert.equal(await page.locator('#money-stats-fx').isVisible(), false);
    // У всех месяцев нет курса — посчитанные части всё равно видны
    payload = base();
    payload.stats.months = [{ ...month('2024-12', null, false), converted_cents: 300000 }, { ...month('2025-01', null, false, 8), converted_cents: 0 }];
    payload.stats.average_month_cents = null;
    await open();
    assert.equal(await page.locator('#money-stats-body').isVisible(), true);
    assert.equal(await page.locator('#money-stats-chart svg rect[data-partial]').count(), 2, 'Zero no-FX month still has an outline');
    assert.deepEqual((await page.locator('#money-stats-sum > div').allInnerTexts()).map(clean), ['январь 2025, часть без курса 0 ₽']);
    // #390: полных месяцев нет — «полный месяц» в легенде не показывается, «нет курса» остаётся
    assert.equal(clean(await page.locator('#money-stats-legend').textContent()), 'нет курса');
    // Нет месяцев вовсе — только пометка
    payload = base();
    payload.stats.months = [];
    payload.stats.average_month_cents = null;
    await open();
    assert.equal(await page.locator('#money-stats-empty').isVisible(), true);
    assert.equal(await page.locator('#money-stats-body').isVisible(), false);
    // Малый минус в целых рублях — «0 ₽», а не «-0 ₽»
    payload = base();
    payload.stats.months[3] = month('2025-01', -25, false, 8);
    await open();
    assert.deepEqual((await page.locator('#money-stats-sum > div').allInnerTexts()).map(clean),
      ['В среднем за месяц 48 734 ₽', 'январь 2025, неполный 0 ₽']);
    // Граница округления как у обычного формата: −49 коп. → 0 ₽, −50 и −51 → −1 ₽
    for (const [cents, shown] of [[-49, '0 ₽'], [-50, '-1 ₽'], [-51, '-1 ₽']]) {
      payload = base();
      payload.stats.months[3] = month('2025-01', cents, false, 8);
      await open();
      assert.equal(clean(await page.locator('#money-stats-sum > div b').last().textContent()).replace('−', '-'), shown, `${cents} коп.`);
    }
    // Полных месяцев нет, а в снимке среднее 0 — среднего нет нигде
    payload = base();
    payload.stats.months = [month('2025-01', 1234567, false, 8)];
    payload.stats.average_month_cents = 0;
    await open();
    assert.equal(await page.locator('#money-stats-chart svg line[data-avg]').count(), 0);
    assert.doesNotMatch(clean(await page.locator('#money-stats-sum').textContent()), /В среднем/);
    assert.doesNotMatch(clean(await page.locator('#money-stats-legend').textContent()), /среднее/);

    // Ревью #364: месяц ниже нуля виден под нулём, среднее 0 ₽ — тоже линия, 0,4% — рост, а не «как обычно»
    payload = base();
    payload.stats.months = [month('2024-11', -4050), month('2024-12', 4050), month('2025-01', 1000, false, 8)];
    payload.stats.average_month_cents = 0;
    payload.stats.categories = [cat('Fixture Small', 100000, 40000, 0.4), cat('Fixture Tiny', 100000, 40000, -0.04)];
    await open();
    const neg = await page.evaluate(() => {
      const rects = [...document.querySelectorAll('#money-stats-chart svg rect')].map(r => ({ y: +r.getAttribute('y'), h: +r.getAttribute('height') }));
      const zero = [...document.querySelectorAll('#money-stats-chart svg text')].find(t => t.textContent.trim() === '0 ₽');
      return { rects, zeroY: zero ? +zero.getAttribute('y') - 4 : null };
    });
    assert.ok(neg.rects[0].h > 1, `Negative month has a bar: ${JSON.stringify(neg.rects[0])}`);
    assert.ok(neg.zeroY !== null && Math.abs(neg.rects[0].y - neg.zeroY) < 1, 'Negative bar starts at zero and goes down');
    assert.ok(neg.rects[1].y + neg.rects[1].h <= neg.zeroY + 1, 'Positive bar ends at zero');
    assert.equal(await page.locator('#money-stats-chart svg line[data-avg]').count(), 1, 'Zero average still drawn');
    assert.deepEqual((await page.locator('#money-stats-cats .money-stats-chg').allTextContents()).map(clean),
      ['▲ 0,4% больше среднего', '▼ 0,04% меньше среднего']);
    // Все месяцы ниже нуля и неполный −1 коп.: подписи шкалы не налезают, крошечный столбик всё равно виден
    payload = base();
    payload.stats.months = [month('2024-11', -4050), month('2024-12', -900), month('2025-01', -1, false, 8)];
    payload.stats.average_month_cents = -2475;
    await open();
    const allNeg = await page.evaluate(() => {
      const ys = [...document.querySelectorAll('#money-stats-chart svg > text[text-anchor="end"]')].map(t => +t.getAttribute('y')).sort((a, b) => a - b);
      const partial = document.querySelector('#money-stats-chart svg rect[data-partial]');
      return { gaps: ys.slice(1).map((v, i) => v - ys[i]), partial: +partial.getAttribute('height') };
    });
    assert.ok(allNeg.gaps.length >= 1 && allNeg.gaps.every(g => g >= 16), `Tick labels apart: ${allNeg.gaps}`);
    assert.ok(allNeg.partial > 0, 'Partial −1 kopeck bar has height');

    // Ревью #364, круг 3: крошечный столбик (±1 коп.) растёт от нуля в свою сторону и за ноль не заходит
    const bars = async () => page.evaluate(() => {
      const zero = [...document.querySelectorAll('#money-stats-chart svg > text[text-anchor="end"]')].find(t => t.textContent.trim() === '0 ₽');
      return { zero: zero ? +zero.getAttribute('y') - 4 : null,
        rects: [...document.querySelectorAll('#money-stats-chart svg rect')].map(r => ({ y: +r.getAttribute('y'), h: +r.getAttribute('height') })) };
    });
    const labels = async () => (await page.locator('#money-stats-chart svg > text[text-anchor="end"]').allTextContents())
      .map(t => clean(t).replace(/−/g, '-'));
    payload = base();
    payload.stats.months = [month('2024-11', 4050), month('2024-12', 1), month('2025-01', 1, false, 8)];
    payload.stats.average_month_cents = 2025;
    await open();
    let tiny = await bars();
    assert.ok(tiny.zero !== null, 'Zero tick present');
    for (const r of tiny.rects.slice(1)) {
      assert.ok(r.h > 0, `Tiny positive bar visible: ${JSON.stringify(r)}`);
      assert.ok(r.y + r.h <= tiny.zero + 0.05, `Tiny positive bar stays above zero: ${JSON.stringify(r)} zero ${tiny.zero}`);
      assert.ok(r.y < tiny.zero, 'Tiny positive bar grows up');
    }
    payload = base();
    payload.stats.months = [month('2024-11', -4050), month('2024-12', -1), month('2025-01', -1, false, 8)];
    payload.stats.average_month_cents = -2025;
    await open();
    tiny = await bars();
    for (const r of tiny.rects.slice(1)) {
      assert.ok(r.h > 0 && r.y >= tiny.zero - 0.05, `Tiny negative bar starts at zero and goes down: ${JSON.stringify(r)} zero ${tiny.zero}`);
    }
    // Подписи шкалы на диапазоне меньше рубля — с копейками, без «−0 ₽» и без повторов
    payload = base();
    payload.stats.months = [month('2024-11', 40), month('2024-12', -30), month('2025-01', 5, false, 8)];
    payload.stats.average_month_cents = 5;
    await open();
    let ticks = await labels();
    assert.deepEqual([...ticks].sort(), ['-0,5 ₽', '0 ₽', '0,5 ₽'], `Sub-ruble ticks: ${ticks}`);
    payload = base();
    payload.stats.months = [month('2024-12', 1), month('2025-01', 2)];
    payload.stats.average_month_cents = 1;
    await open();
    ticks = await labels();
    assert.deepEqual([...ticks].sort(), ['0 ₽', '0,01 ₽', '0,02 ₽'], `Kopeck ticks: ${ticks}`);
    payload = base();
    payload.stats.months = [month('2024-12', -1), month('2025-01', -1)];
    payload.stats.average_month_cents = -1;
    await open();
    ticks = await labels();
    assert.deepEqual([...ticks].sort(), ['-0,01 ₽', '0 ₽'], `No «−0 ₽»: ${ticks}`);
    payload = base();
    payload.stats.months = [month('2024-12', 450000), month('2025-01', 520000)];
    payload.stats.average_month_cents = 485000;
    await open();
    ticks = await labels();
    assert.equal(new Set(ticks).size, ticks.length, `Ticks unique: ${ticks}`);
    assert.ok(ticks.every(t => !/,/.test(t)), `Whole roubles on a large range: ${ticks}`);

    // Нет файла статистики — карточки нет
    payload = base();
    payload.stats = null;
    await open();
    assert.equal(await card.isVisible(), false);
    assert.deepEqual(errors, []);
  } finally {
    await page.close();
  }
}

(async () => {
  const browser = await chromium.launch();
  try {
    for (const width of [1440, 390]) for (const scheme of ['light', 'dark']) await check(browser, width, scheme);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


@unittest.skipUnless(has_playwright(), "Playwright and Chromium are needed to render Money")
class MoneyStatsAdviceTest(unittest.TestCase):
    def test_stats_card_and_agent_advice(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "money-stats.cjs"
            script.write_text(SCRIPT, encoding="utf-8")
            # MONEY_SHOTS=<папка> — сохранить снимки 1440 и 390 px (для PR), в обычном прогоне не пишется ничего
            args = ["node", str(script), str(PAGE)] + ([os.environ["MONEY_SHOTS"]] if os.environ.get("MONEY_SHOTS") else [])
            result = subprocess.run(args, capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
