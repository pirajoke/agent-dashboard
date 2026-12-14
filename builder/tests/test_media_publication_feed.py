"""Verify the publication feed through the real Media route and platform controls."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


PAGE = Path(__file__).resolve().parents[1] / "mac-mini-dashboard" / "index.html"
SCRIPT = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium, webkit } = require('playwright');

const pageSource = fs.readFileSync(process.argv[2], 'utf8');
const channels = ['linkedin', 'telegram', 'x', 'instagram'];
const publishedAt = new Date(Date.now() - 3_600_000).toISOString();
const telegramUrl = 'https://t.me/technoosingularity/1';
const thumbnail = 'https://cdn4.telesco.pe/file/cover.jpg';
const pixel = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNQ6jgDAAJGAXf1GcCGAAAAAElFTkSuQmCC', 'base64');
const overview = {
  state: 'ready',
  news: [],
  schedule: { posts: [], upcoming_slots: [], budget: {}, settings: {}, slots: [] },
  today: {
    drafts: [], queued: [{
      id: 'li-sent', title: 'LinkedIn stale Buffer row', state: 'queued', due_at: publishedAt,
    }], channel: [{
      id: 'tg-plan', title: 'Telegram queued', text: 'Telegram queued body',
      state: 'scheduled', due_at: new Date(Date.now() + 3_600_000).toISOString(),
    }, {
      id: 'tg-sent', title: 'telegram published', text: 'Telegram sent body',
      state: 'scheduled', due_at: publishedAt, telegram_message_id: 1,
    }],
  },
  digests: { x_connected: true, items: [{
    id: 'digest', editable: true, linkedin: { text: 'LinkedIn digest', state: 'draft' },
  }] },
};
const factory = {
  state: 'ready',
  platforms: channels.map(slug => ({ slug, median: 7 })),
  publications: [{
    id: 10, title: 'Telegram owner record', platform: 'telegram', external_id: 'tg-owner:tg-sent',
    status: 'scheduled', url: telegramUrl,
  }, {
    id: 11, title: 'Legacy undated plan', platform: 'telegram', source_kind: 'corp-media',
    status: 'scheduled',
  }, ...channels.map((platform, index) => ({
    id: index + 1, title: `${platform} published`, platform, status: 'published',
    external_id: platform === 'linkedin' ? 'linkedin:li-sent' : platform === 'telegram' ? 'technoosingularity/1' : platform,
    url: platform === 'telegram' ? telegramUrl
      : platform === 'instagram' ? 'https://www.instagram.com/p/TEST_carousel/' : null,
    thumbnail_url: platform === 'telegram' ? thumbnail : null,
    views: platform === 'telegram' ? 0 : 7, published_at: publishedAt,
  }))],
  editorial_previews: [
    { platform: 'linkedin', title: 'LinkedIn review', account: 'Studio', text: 'Review text for LinkedIn.' },
    { platform: 'x', title: 'X review', account: '@studio', text: 'X review\n\nReview text for X.', thumbnail_url: thumbnail },
  ],
};

async function check(browser, width) {
  const page = await browser.newPage({ viewport: { width, height: 900 } });
  await page.addInitScript(() => { try { localStorage.setItem('media-view', 'channels'); } catch (_) {} });
  const errors = [];
  const due = '2026-12-13T10:52:00.000000+00:00';
  const clockSlots = [{time: '11:52', source: 'buffer'}, {time: '18:41', source: 'buffer'}, {time: '21:41', source: 'reference'}];
  const schedule = {
    state: 'ready', account: 'art_example', timezone: 'Europe/Paris', worker_online: true, provider_configured: false,
    week: Object.fromEntries(['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'].map(day => [day, clockSlots])),
    slots: [{due_at: due, status: 'free'}], queue: [],
  };
  page.on('pageerror', error => errors.push(error.message));
  try {
    await page.route('**/*', route => {
      const { hostname, pathname } = new URL(route.request().url());
      if (route.request().url() === thumbnail) return route.fulfill({ contentType: 'image/png', body: pixel });
      if (hostname !== 'dashboard.test') return route.abort();
      const json = (status, data) => route.fulfill({ status, json: data });
      if (pathname === '/') return route.fulfill({ contentType: 'text/html', body: pageSource });
      if (pathname === '/api/media/linkedin') return json(200, overview);
      if (pathname === '/api/media/factory') return json(200, factory);
      if (pathname === '/api/media/factory/schedule') {
        if (route.request().method() === 'GET') return json(200, schedule);
        const body = route.request().postDataJSON();
        if (body.cancel_id) {
          schedule.queue[0].status = 'cancelled';
          schedule.queue[0].actions = ['restore'];
          return json(200, schedule.queue[0]);
        }
        assert.match(body.idempotency_key, /^[a-f0-9]{32}$/);
        schedule.queue.push({id: 'staged-one', title: body.title, text: body.caption, status: 'queued', due_at: due, actions: ['cancel', 'now', 'move', 'edit']});
        return json(200, schedule.queue[0]);
      }
      return json(404, {});
    });
    await page.goto('http://dashboard.test/?tab=media');
    await page.waitForSelector('#media-body[data-factory-ready]', { timeout: 5000 });
    await page.waitForSelector('#section-media[data-news-ready]', { timeout: 5000 });

    const panel = page.locator('#media-publications');
    const list = panel.locator('#media-publication-list');
    const filter = value => panel.locator(`[data-media-publication-filter="${value}"]`);
    const visibleCards = () => list.locator('.media-card:visible');
    const selectChannel = channel => page.locator(`#media-tab-${channel}`).click();
    assert.equal(await panel.count(), 1, 'Expected one shared publication feed directly below the platform tabs');
    assert.equal(await page.locator('#media-body > [role="tablist"] + #media-publications').count(), 1);
    assert.equal(await panel.getByRole('heading', { name: 'Публикации', exact: true }).count(), 1);
    assert.equal(await page.locator('#media-editorial-previews').count(), 0);

    let geometry;
    for (const channel of channels) {
      await selectChannel(channel);
      assert(await list.isVisible(), `Feed hidden on ${channel}`);
      for (const name of ['all', 'review', 'planned', 'published']) {
        assert(await filter(name).isVisible(), `Missing ${name} filter on ${channel}`);
      }

      await filter('published').click();
      assert.equal(await visibleCards().count(), 1, `Published filter includes other states on ${channel}`);
      assert.match(await visibleCards().first().innerText(), new RegExp(`${channel} published`));
      const card = visibleCards().first();
      if (channel === 'instagram') assert.equal(await card.locator('.media-ig-tab').innerText(), 'IG');
      if (channel === 'telegram') {
        assert.match(await card.innerText(), /0 просмотров/);
        const image = card.locator('.media-car-art img');
        assert.equal(await image.getAttribute('src'), thumbnail);
        assert(await image.evaluate(async img => { await img.decode(); return img.naturalWidth > 0; }));
      }
      const box = await panel.boundingBox();
      const tabs = await page.locator('#media-body > [role="tablist"]').boundingBox();
      const row = await card.boundingBox();
      const cover = await card.locator('.media-car-art').boundingBox();
      const current = [box.x, box.width, box.y - tabs.y, row.width, row.height, cover.width, cover.height];
      if (geometry) current.forEach((value, index) =>
        assert(Math.abs(value - geometry[index]) < 1, `Layout for ${channel} changed at width ${width}: ${current} vs ${geometry}`));
      else geometry = current;
    }

    await selectChannel('telegram');
    await filter('planned').click();
    assert.equal(await visibleCards().count(), 2);
    assert.match(await visibleCards().first().innerText(), /Telegram queued/);
    assert.match(await visibleCards().last().innerText(), /Legacy undated plan/);
    await visibleCards().first().locator('summary').click();
    assert.match(await visibleCards().first().innerText(), /Telegram queued body/);
    await filter('all').click();
    assert.deepEqual(await visibleCards().locator('.media-car-title').allTextContents(),
      ['Telegram queued', 'telegram published', 'Legacy undated plan'],
      'An undated plan should not push the published photo down the feed');
    const days = await list.locator('.media-publication-day:visible').allTextContents();
    assert.match(days[0], /^День \d+ · /, `Expected a numbered day line first, got ${days}`);
    assert.equal(days.at(-1), 'Без даты', 'The undated plan should sit under its own line');
    assert.equal(await list.locator('.media-publication-day:visible + .media-publication-day').count(), 0,
      'Two day lines in a row means an empty day');
    assert.equal(new Set(days).size, days.length, `A day is split into several sections: ${days}`);
    await filter('published').click();
    assert.equal(await list.locator('.media-publication-day:visible').count(), 1, 'One published card, one day line');
    await filter('all').click();
    await selectChannel('x');
    await filter('review').click();
    assert.equal(await visibleCards().count(), 1);
    const draft = visibleCards().first();
    assert.match(await draft.innerText(), /X review/);
    const cover = draft.locator('.media-car-art');
    const coverImage = cover.locator('img');
    assert.equal(await coverImage.count(), 1, 'Editorial drafts should show their cover image in the feed');
    assert.equal(await coverImage.getAttribute('src'), thumbnail);
    assert(await coverImage.evaluate(async img => { await img.decode(); return img.naturalWidth > 0; }));
    const description = draft.locator('.media-publication-description');
    assert.equal(await description.count(), 1, 'Expected a separate short description under the headline');
    assert.equal((await description.innerText()).trim(), 'Review text for X.');
    const titleBox = await draft.locator('.media-car-title').boundingBox();
    const descriptionBox = await description.boundingBox();
    const coverBox = await cover.boundingBox();
    const inset = titleBox.x - (coverBox.x + coverBox.width);
    assert(inset >= 8 && inset <= 24, `Text starts ${inset}px after the cover at width ${width}`);
    assert(Math.abs(titleBox.x - descriptionBox.x) < 1 && descriptionBox.y > titleBox.y,
      'The description should line up below the headline');
    await draft.getByRole('button').click();
    const dialog = page.locator('#media-post-dialog');
    assert(await dialog.isVisible());
    assert.match(await dialog.innerText(), /Review text for X/);
    const fullImage = dialog.locator('img');
    assert.equal(await fullImage.getAttribute('src'), thumbnail);
    assert(await fullImage.evaluate(async img => { await img.decode(); return img.naturalWidth > 0; }));
    await page.keyboard.press('Escape');
    await selectChannel('linkedin');
    const digest = list.locator('.media-digest:visible');
    await digest.locator('summary').click();
    await digest.getByRole('button', { name: 'Изменить' }).click();
    const edit = digest.locator('textarea');
    await edit.fill('Edited, still unsaved');
    await page.evaluate(() => mediaFactoryLoad());
    assert.equal(await edit.inputValue(), 'Edited, still unsaved');
    assert(await edit.isVisible(), 'A metric refresh closed the digest editor');
    await selectChannel('instagram');
    const calendar = panel.locator('#media-publish-schedule');
    await panel.getByText('Расписание и настройки').click();
    await calendar.getByText('Слоты на неделю').click();
    assert.equal(await calendar.locator('.media-publish-week time:visible').count(), 21);
    assert.match(await calendar.innerText(), /Нужен доступ Buffer/);
    await calendar.getByText('Добавить готовую карусель').click();
    await calendar.getByLabel('Заголовок').fill('Работа художника');
    await calendar.getByLabel('Подпись', {exact: true}).fill('Композиция');
    await calendar.getByLabel('Ссылки на JPEG').fill('https://example.com/1.jpg\nhttps://example.com/2.jpg');
    await calendar.getByRole('button', {name: 'Запланировать публикацию'}).click();
    await calendar.getByText('Публикация добавлена в очередь.').waitFor();
    assert.equal(schedule.queue.length, 1);
    // The queue uses the same card as every other channel: status, filter, day line, size.
    await filter('planned').click();
    const planned = visibleCards().filter({ hasText: 'Работа художника' });
    assert.match(await planned.innerText(), /В плане/);
    assert.equal(await list.locator('.media-publication-day:visible').count(), 1);
    const plannedBox = await planned.boundingBox();
    const plannedCover = await planned.locator('.media-car-art').boundingBox();
    assert(Math.abs(plannedBox.x - geometry[0]) < 60 && Math.abs(plannedBox.width - geometry[3]) < 1
      && Math.abs(plannedCover.width - geometry[5]) < 1, 'A planned Art post has its own layout');
    await planned.getByRole('button', { name: /Отменить публикацию/ }).click();
    await page.locator('#mc-toast').filter({ hasText: 'не выйдет' }).waitFor();
    assert.equal(await visibleCards().count(), 0);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await filter('published').click();
    await visibleCards().first().getByRole('button').click();
    assert.equal(await dialog.getByRole('link', { name: 'Открыть в Instagram' }).getAttribute('href'),
      'https://www.instagram.com/p/TEST_carousel/');
    assert.deepEqual(errors, [], 'Unexpected browser error');
  } finally {
    await page.close();
  }
}

(async () => {
  const options = fs.existsSync(chromium.executablePath()) ? {} : { channel: 'chrome' };
  const browsers = [[chromium, options]];
  if (fs.existsSync(webkit.executablePath())) browsers.push([webkit, {}]);
  for (const [engine, settings] of browsers) {
    const browser = await engine.launch(settings);
    try {
      for (const width of [1440, 390]) await check(browser, width);
    } finally {
      await browser.close();
    }
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


def has_playwright():
    return bool(shutil.which("node")) and subprocess.run(
        ["node", "-e", "require('playwright')"], capture_output=True
    ).returncode == 0


@unittest.skipUnless(has_playwright(), "Playwright and Chromium are needed to render Media")
class MediaPublicationFeedTest(unittest.TestCase):
    def test_platforms_share_the_feed_filters_and_card_geometry(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "media-publication-feed.cjs"
            script.write_text(SCRIPT, encoding="utf-8")
            result = subprocess.run(
                ["node", str(script), str(PAGE)], capture_output=True, text=True, timeout=60
            )
        self.assertEqual(result.returncode, 0, result.stderr)
