"""The «Пульт» of Media in a real browser, over the real queue code. Nothing is ever sent."""

import base64
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from dashboard_builder import media_schedule
from test_media_publication_feed import has_playwright


PAGE = Path(__file__).resolve().parents[1] / "mac-mini-dashboard" / "index.html"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
WEEK = {day: [{"time": time, "source": "buffer"} for time in ("09:00", "12:00", "15:00", "18:00", "21:00", "23:00")]
        for day in media_schedule.DAYS}
LINKEDIN_ID = "11111111-1111-4111-8111-111111111111"


def config(platform, account="art_test"):
    return media_schedule.validate_config(
        {"account": account, "timezone": "Europe/Paris", "week": WEEK, "platform": platform}, platform=platform)


class ConsoleServer:
    """The page, the real schedule module on a temporary database, and stand-ins for the news service."""

    def __init__(self, folder: Path, slide: bytes = PNG):
        self.db = folder / "factory.db"
        self.slide = base64.b64encode(slide).decode()
        self.configs = {name: config(name) for name in ("instagram", "x")}
        self.linkedin = "draft"
        self.numbers = {}  # posts a day of every lane
        self.requests = []
        self.denied = False
        self.ready = True
        self.news = self.queue = self.factory = self.today = self.digests = True
        self.more_digests, self.channel = [], []
        self.post_status = 200
        self.silent = False
        self.digest = None
        self.queued = []
        self.publications = [{
            "id": 7, "platform": "linkedin", "status": "published", "title": "Вышедшая новость", "views": 120,
            "external_id": "linkedin:old", "url": "https://www.linkedin.com/feed/update/urn:li:share:7/",
            "excerpt": "Вышедшая новость", "published_at": self.at(-min(3, self.day_hours())),
        }]
        self.previews = [{"platform": "x", "title": "Черновик без аккаунта", "account": "@studio_test", "text": "Черновик без аккаунта"}]
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, status, body, mime="application/json"):
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                url = urlparse(self.path)
                if url.path == "/":
                    return self.reply(200, PAGE.read_bytes(), "text/html; charset=utf-8")
                if url.path == "/dashboard-assets/hokusai-great-wave.webp":
                    return self.reply(200, (PAGE.parents[1] / url.path[1:]).read_bytes(), "image/webp")
                if outer.denied:
                    return self.reply(401, {"error": "owner_token_required"})
                return self.reply(*outer.get(url.path, {key: value[0] for key, value in parse_qs(url.query).items()}))

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append((self.path, body))
                return self.reply(*outer.post(self.path, body))

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}/?tab=media"

    @staticmethod
    def day_hours():
        """Hours since midnight in Paris: at night «three hours ago» is already yesterday."""
        now = datetime.now(media_schedule.ZoneInfo("Europe/Paris"))
        return now.hour + now.minute / 60 + now.second / 3600

    @staticmethod
    def at(hours):
        return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()

    @staticmethod
    def lane(path):
        return {"/api/media/factory/schedule": "instagram", "/api/media/factory/schedule/x": "x",
                "/api/media/factory/schedule/x-ai": "x-ai", "/api/media/factory/schedule/instagram-ai": "instagram-ai"}.get(path)

    def close(self):
        self.http.shutdown()
        self.http.server_close()

    def add(self, platform, title, text, count=2, **body):
        return media_schedule.enqueue(self.configs[platform], {
            "idempotency_key": f"console-{platform}-{len(title)}-{count}", "title": title, "caption": text,
            "images": [self.slide] * count, **body}, db_path=self.db)

    def block(self, job_id, reason):
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE media_schedule_queue SET status = 'blocked', reason = ? WHERE id = ?", (reason, job_id))
        conn.close()

    def get(self, path, query):
        if path == "/set":
            for name, value in query.items():
                setattr(self, name, int(value))
            return 200, {}
        if (path == "/api/media/linkedin" and not self.news) or (self.lane(path) in self.configs and not self.queue) or (
                path == "/api/media/factory" and not self.factory):
            return 503, {"error": "unavailable"}
        if path == "/api/media/linkedin":
            post = {"id": LINKEDIN_ID, "title": "Новость для LinkedIn", "text": "Новость для LinkedIn целиком", "preview": {}}
            return 200, {"state": "ready", "news": [], "comments": None,
                         "schedule": {"posts": [], "upcoming_slots": [], "budget": {}, "settings": {}, "slots": ["09:00"] if self.silent else []},
                         "today": None if not self.today else {"drafts": [{**post, "next_slot": self.at(30)}] if self.linkedin == "draft" else [],
                                   "cancelled": [post] if self.linkedin == "cancelled" else [],
                                   "queued": self.queued, "channel": self.channel, "handoff_minutes": 15},
                         "digests": {"items": [item for item in (self.digest, *self.more_digests) if item]} if self.digests else None}
        if path == "/api/media/factory":
            old = [{**pub, "published_at": self.at(-50)} for pub in self.publications]
            return 200, {"state": "ready", "platforms": [], "publications": old if self.silent else self.publications,
                         "editorial_previews": self.previews}
        if path == "/api/media/factory/schedule/image":
            found = media_schedule.image(self.configs[query["platform"]], query["id"], query["n"], db_path=self.db)
            return (200, *found) if found else (404, {"error": "image_not_found"})
        if self.lane(path) in self.configs:
            schedule = self.configs[self.lane(path)]
            return 200, {**self.numbers.get(self.lane(path), {}), **media_schedule.overview(schedule, db_path=self.db, provider_configured=self.ready),
                         "state": "ready", "worker_online": True, "provider_configured": self.ready, "editorial_filter": True}
        return 404, {}

    def post(self, path, body):
        if self.post_status != 200:
            return self.post_status, {"error": "owner_token_required"}
        if path.endswith("/digest-decide"):
            self.digest = None
            return 200, {"state": "published"}
        if path.startswith("/api/media/linkedin/"):
            self.linkedin = {"cancel": "cancelled", "restore": "draft"}[path.rsplit("/", 1)[1]]
            return 200, {"id": LINKEDIN_ID, "state": self.linkedin}
        if set(body) == {"per_day"}:
            self.numbers[self.lane(path)].update(body)
            return 200, self.numbers[self.lane(path)]
        try:
            return 200, media_schedule.act(self.configs[self.lane(path)], body, db_path=self.db)
        except media_schedule.ScheduleError as error:
            return error.status, {"error": error.message}


SCRIPT = r"""
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const [url, slide] = process.argv.slice(2);
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, locale: 'ru-RU' });
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(url);
  const column = name => page.locator(`[data-mc-col="${name}"]`);
  const row = (name, text) => column(name).locator('.mc-row, .mc-decide').filter({ hasText: text });
  const dialog = page.locator('#media-post-dialog');
  const toast = text => page.locator('#mc-toast').filter({ hasText: text }).waitFor().catch(async error => {
    throw new Error(`«${text}» expected, got «${await page.locator('#mc-toast').textContent()}»: ${error.message}`);
  });
  const button = (scope, name) => scope.getByRole('button', { name });

  // Every channel is on the first screen, each in the column of its real state.
  await row('plan', 'Ночной дозор').waitFor();
  await row('plan', 'Новость для LinkedIn').waitFor();
  await row('out', 'Вышедшая новость').waitFor();
  await row('decide', 'Запрещённая тема').waitFor();
  assert.match(await row('decide', 'Запрещённая тема').innerText(), /Фильтр тем остановил пост/);
  assert.match(await row('drafts', 'Черновик без аккаунта').innerText(), /аккаунт не подключён/);
  assert.equal(await column('decide').locator('.mc-n').innerText(), '1');
  assert.match(await page.locator('#mc-next').innerText(), /Выйдет через|, через/);
  assert(!await page.locator('#media-body').isVisible(), 'the old screen waits behind «Каналы»');

  // Stop from the list: it stays visible, crossed out, and returns to its own time.
  const time = await row('plan', 'Ночной дозор').locator('.mc-time').innerText();
  await button(row('plan', 'Ночной дозор'), /Остановить/).focus();
  await page.keyboard.press('Enter');
  await toast('не выйдет');
  assert.match(await row('plan', 'Ночной дозор').innerText(), /Остановлен, не выйдет/);
  assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Вернуть');
  await page.keyboard.press('Enter');
  await toast('Снова в плане');
  assert.equal(await row('plan', 'Ночной дозор').locator('.mc-time').innerText(), time);

  // The post as readers see it: slides load, text is whole, the text can be changed.
  await row('plan', 'Ночной дозор').locator('.mc-open').click();
  await dialog.locator('.mc-slide img').first().waitFor();
  assert.equal(await dialog.locator('.mc-count').innerText(), '1 / 3');
  await button(dialog, 'Следующий слайд').click();
  await dialog.locator('.mc-count').filter({ hasText: '2 / 3' }).waitFor();
  assert.match(await dialog.locator('.mc-post-text').innerText(), /<b>не тег<\/b>/);
  await button(dialog, 'Поправить').click();
  await dialog.getByLabel('Текст поста').fill('Поправленный текст');
  await button(dialog, 'Сохранить').click();
  await dialog.locator('#mc-result').filter({ hasText: 'Сохранил' }).waitFor();
  assert.match(await dialog.locator('.mc-post-text').innerText(), /Поправленный текст/);

  // Move it, then send it now: that needs a second, explicit press.
  await button(dialog, 'Перенести').click();
  const slot = await dialog.getByLabel('Новое время').locator('option').nth(3).getAttribute('value');
  await dialog.getByLabel('Новое время').selectOption(slot);
  await dialog.locator('form').getByRole('button', { name: 'Перенести' }).click();
  await dialog.locator('#mc-result').filter({ hasText: 'Перенёс' }).waitFor();
  await button(dialog, 'Опубликовать сейчас').click();
  assert.match(await dialog.locator('[data-mc-form="now"]').innerText(), /Instagram, @art_test/);
  assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Отмена');
  await button(dialog.locator('form'), 'Отмена').click();
  assert.equal(await dialog.locator('[data-mc-form]').count(), 0);
  await button(dialog, 'Опубликовать сейчас').click();
  await button(dialog.locator('form'), 'Опубликовать').click();
  await toast('Отправляю');
  assert(!await dialog.evaluate(element => element.open));

  // A refused post can be taken off the list; LinkedIn stops and returns the same way.
  await button(row('decide', 'Запрещённая тема'), 'Убрать').click();
  await toast('Убрал из списка');
  assert.equal(await row('decide', 'Запрещённая тема').count(), 0);
  await button(row('plan', 'Новость для LinkedIn'), /Остановить/).click();
  await button(row('plan', 'Новость для LinkedIn'), 'Вернуть').click();
  await toast('снова в плане');

  // A new post goes to the time that was pressed in the week.
  await page.locator('[data-mc-view="week"]').click();
  assert(await page.locator('.mc-entry').filter({ hasText: 'Вышедшая новость' }).count());
  const plus = page.locator('.mc-week [data-mc-add]').last();
  const wanted = await plus.getAttribute('data-mc-add');
  await plus.click();
  await dialog.getByLabel('Art Euphoria · X').check();
  await dialog.getByLabel('Название для себя').fill('Новый пост из недели');
  await dialog.getByLabel('Текст поста').fill('Новый текст');
  await dialog.getByLabel('Картинки по порядку').setInputFiles({ name: 'a.png', mimeType: 'image/png', buffer: Buffer.from(slide, 'base64') });
  await button(dialog, /Поставить на/).click();
  await toast('В плане');
  await page.locator('.mc-entry').filter({ hasText: 'Новый пост из недели' }).waitFor();

  // The chosen view survives a reload; the phone has the same actions at a finger's size.
  await page.reload();
  await page.locator('.mc-week').waitFor();
  await page.locator('[data-mc-view="console"]').click();
  await row('plan', 'Новость для LinkedIn').waitFor();
  for (const width of [390, 820, 1024]) {
    await page.setViewportSize({ width, height: 844 });
    for (const view of ['console', 'feed', 'week']) {
      await page.locator(`[data-mc-view="${view}"]`).click();
      const state = await page.evaluate(() => ({
        wide: document.documentElement.scrollWidth - innerWidth,
        small: [...document.querySelectorAll('#mc button, #mc a, #mc-views button')]
          .filter(node => node.offsetParent && node.getBoundingClientRect().height < (node.matches('.mc-free') ? 29 : 43.5)).map(node => node.outerHTML.slice(0, 90)),
      }));
      assert(state.wide <= 0, `horizontal scroll at ${width} in ${view}`);
      assert.deepEqual(state.small, [], `${width} ${view}`);
    }
  }
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({ wanted }));

  // Without the owner token nothing private stays on the page.
  await fetch(new URL('/deny', url));
  await page.evaluate(() => mediaLoad());
  await page.waitForFunction(() => document.getElementById('mc').hidden);
  assert(!(await page.evaluate(() => document.getElementById('mc').textContent)).includes('Новость'));
  await browser.close();
})().catch(error => { console.error(error); process.exit(1); });
"""

SOURCES = r"""
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const [url, slide] = process.argv.slice(2);
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, locale: 'ru-RU' });
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const set = async query => { await fetch(new URL(`/set?${query}`, url)); await page.waitForFunction(() => !mediaLoading); await page.evaluate(() => mediaLoad()); };
  await page.clock.install();
  await page.goto(url);
  const column = name => page.locator(`[data-mc-col="${name}"]`);
  const row = (name, text) => column(name).locator('.mc-row, .mc-work, .mc-decide').filter({ hasText: text });
  const dialog = page.locator('#media-post-dialog');
  const toast = text => page.locator('#mc-toast').filter({ hasText: text }).waitFor();
  const alert = page.locator('#mc-alert');

  // One material for two networks is one card; the next-post card stops both versions, each returns on its own.
  await page.locator('#mc-next').filter({ has: page.locator('.mc-signs .is-instagram + .is-x') }).first().waitFor();
  await page.locator('#mc-next').getByRole('button', { name: 'Остановить' }).click();
  await toast('Instagram и X');
  const card = row('plan', 'Тройка');
  assert.equal(await card.locator('.mc-version.is-stopped').count(), 2);
  await card.locator('.mc-version').filter({ hasText: 'Instagram' }).getByRole('button', { name: 'Вернуть' }).click();
  await toast('Снова в плане');
  assert.equal(await card.locator('.mc-version.is-stopped').count(), 1);

  // A post moved to another time says why, in the list and in its window.
  await card.locator('.mc-version').filter({ hasText: 'Instagram' }).filter({ hasText: 'слайда' }).waitFor();
  await fetch(new URL('/moved', url));
  await page.evaluate(() => mediaScheduleLoad(mediaScheduleGuard));
  await card.filter({ hasText: 'не удалось отправить' }).waitFor();
  await card.locator('.mc-version .mc-open').filter({ hasText: 'Instagram' }).click();
  assert.match(await dialog.locator('.mc-bar').innerText(), /не удалось отправить/);
  await page.keyboard.press('Escape');

  // After its time a post of the news service is no longer promised.
  assert.match(await row('plan', 'Опоздавшая новость').innerText(), /Время прошло, проверяем/);

  // A digest is approved only from the window with all its versions, and the real answer is shown.
  const digest = row('decide', 'Дайджест понедельника');
  assert.equal(await digest.getByRole('button', { name: /Утвердить/ }).count(), 0);
  await digest.getByRole('button', { name: 'Прочитать и решить' }).click();
  const text = await dialog.innerText();
  for (const part of ['Дайджест понедельника', 'Monday digest', 'Версии нет']) assert(text.includes(part), part);
  await dialog.getByRole('button', { name: 'Утвердить все версии' }).click();
  await toast('уже решён');
  assert(!await dialog.evaluate(element => element.open));

  // The feed: one column per account, the plan above «сейчас», what went out below it.
  await page.locator('[data-mc-view="feed"]').click();
  const channel = name => page.locator(`#mc-feed-columns > [aria-label="${name}"]`);
  const instagram = channel('Art Euphoria, Instagram');
  await instagram.locator('.mc-air.is-plan').filter({ hasText: 'не удалось отправить' }).waitFor();
  await instagram.locator('.mc-slide img').first().waitFor();
  assert.match(await channel('GRACHEV AI STUDIO, LinkedIn').innerText(), /сейчас \d\d:\d\d[\s\S]*Вышло/);
  assert.match(await page.locator('#mc-feed-columns').innerText(), /не подключён/);
  await page.setViewportSize({ width: 390, height: 844 });
  assert.equal(await page.locator('#mc-feed-columns > :visible').count(), 1);
  await page.locator('#mc-accounts').getByRole('button', { name: 'Art Euphoria, X' }).click();
  await channel('Art Euphoria, X').waitFor();
  assert(!await instagram.isVisible());
  await page.setViewportSize({ width: 1440, height: 900 });

  // The chosen time is taken meanwhile: nothing is planned behind the owner's back.
  const sent = [];
  await page.route('**/api/media/factory/schedule/x', async route => {
    if (route.request().method() !== 'POST') return route.continue();
    sent.push(route.request().postDataJSON());
    return sent.length === 1 ? route.fulfill({ status: 409, json: { error: 'slot_unavailable' } }) : route.continue();
  });
  await channel('Art Euphoria, X').locator('[data-mc-add]').first().click();
  await dialog.getByLabel('Название для себя').fill('Занятое время');
  await dialog.getByLabel('Текст поста').fill('Занятое время, текст');
  await dialog.getByLabel('Картинки по порядку').setInputFiles({ name: 'a.png', mimeType: 'image/png', buffer: Buffer.from(slide, 'base64') });
  await dialog.getByRole('button', { name: /Поставить на/ }).click();
  await dialog.locator('#mc-result').filter({ hasText: 'не поставлен' }).waitFor();
  await dialog.getByRole('button', { name: 'Поставить на ближайшее свободное' }).click();
  await toast('В плане');
  assert.deepEqual(sent.map(body => Boolean(body.due_at)), [true, false]);

  // A source that does not answer is not an empty plan, and it is not a stopped one either.
  await page.locator('[data-mc-view="console"]').click();
  await set('news=0');
  await alert.filter({ hasText: 'LinkedIn и Telegram' }).waitFor();
  assert(!(await alert.innerText()).includes('не выходит'));
  await page.clock.setSystemTime(new Date(Date.now() + 181_000));
  await set('queue=0');
  await column('plan').filter({ hasText: 'Данные недоступны' }).waitFor();
  assert(!(await page.locator('#mc').innerText()).includes('План пуст'));
  assert(!(await page.locator('#mc-next').innerText()).includes('плане нет'));
  await set('news=1&queue=1&ready=0');
  await alert.filter({ hasText: 'сейчас не выходит: нет доступа к Buffer' }).waitFor();
  // The service answers, but without today's posts or without the digest: that is a gap too, not an empty plan.
  await set('ready=1&today=0');
  await alert.filter({ hasText: 'LinkedIn и Telegram' }).waitFor();
  assert.match(await column('plan').locator('.mc-n').innerText(), /^(\?|\d+\+)$/);
  await set('today=1&digests=0');
  await alert.filter({ hasText: 'дайджест дня' }).waitFor();
  assert(!(await alert.innerText()).includes('LinkedIn и Telegram'));
  await set('digests=1');

  // LinkedIn has times but nothing went out for more than a day: the page says so instead of looking normal.
  assert(!(await alert.innerText().catch(() => '')).includes('ничего не выходило'));
  await set('silent=1');
  await alert.filter({ hasText: 'В LinkedIn ничего не выходило с' }).waitFor();
  await set('silent=0');
  await page.waitForFunction(() => !document.getElementById('mc-alert').textContent);

  // The list of published posts stops answering after a good load: the old list stays, marked as old.
  await set('ready=1&factory=0');
  await alert.filter({ hasText: 'Список вышедших постов не обновился' }).waitFor();
  await set('factory=1');
  await page.waitForFunction(() => !document.getElementById('mc-alert').textContent);

  // The news service refuses the owner too: private posts leave the page, the words stay readable.
  // A load still on its way would let the owner in again: in this server only writing is refused.
  await page.waitForFunction(() => !mediaLoading && !mediaFactoryLoading);
  await fetch(new URL('/set?post_status=401', url));
  await row('plan', 'Новость для LinkedIn').getByRole('button', { name: /Остановить/ }).click();
  await toast('Нужен вход владельца');
  assert(await page.locator('#mc').isHidden());
  assert.deepEqual(errors, []);
  await browser.close();
})().catch(error => { console.error(error); process.exit(1); });
"""

OWNER_INPUT = r"""
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const [url, slide] = process.argv.slice(2);
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, locale: 'ru-RU' });
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(url);
  const view = name => page.locator(`[data-mc-view="${name}"]`).click();
  const column = name => page.locator(`[data-mc-col="${name}"]`);
  const row = (name, text) => column(name).locator('.mc-row, .mc-work, .mc-decide').filter({ hasText: text });
  const dialog = page.locator('#media-post-dialog');
  const toast = text => page.locator('#mc-toast').filter({ hasText: text }).waitFor();
  const reload = () => page.evaluate(() => mediaLoad());

  // Posts of the news service that did not go out are decisions, not a silent gap.
  await row('decide', 'Упавший пост канала').filter({ hasText: 'не вышел в Telegram' }).waitFor();
  await row('decide', 'Failed digest').filter({ hasText: 'не вышел в LinkedIn' }).waitFor();
  await row('decide', 'Упавший дайджест').filter({ hasText: 'Неясно, вышел ли пост в Telegram' }).waitFor();
  assert.equal(await row('decide', 'Давний сбой').count(), 0);

  // A post whose link is still being looked up does not stand in for the next one.
  assert.match(await page.locator('#mc-next').innerText(), /Настоящий следующий/);

  // What the owner typed and did not save outlives a refresh, also when the service does not answer.
  await view('channels');
  await page.evaluate(() => mediaShowChannel('telegram'));
  const card = page.locator('.media-digest[data-channel="telegram"]').filter({ hasText: 'Дайджест понедельника' });
  await card.locator('summary').click();
  await card.locator('[data-digest-edit]').click();
  await card.locator('[data-digest-text]').fill('МОЯ ПРАВКА');
  await page.evaluate(() => { mediaSlots = [...mediaSlots, '23:45']; mediaRenderSlots(); });
  await view('console');
  await reload();
  await fetch(new URL('/set?news=0', url));
  await reload();
  await fetch(new URL('/set?news=1', url));
  await reload();
  const typed = page.locator('.media-digest[data-channel="telegram"] [data-digest-text]').first();
  assert.equal(await typed.inputValue(), 'МОЯ ПРАВКА');
  assert(await page.evaluate(() => mediaSlots.includes('23:45')));
  const decide = row('decide', 'Дайджест понедельника');
  await decide.getByRole('button', { name: 'Прочитать и решить' }).click();
  await dialog.getByRole('button', { name: /Утвердить/ }).click();
  await dialog.locator('#mc-result').filter({ hasText: 'несохранённая правка' }).waitFor();
  await page.keyboard.press('Escape');

  // Stopping one post does not wait for the upload of another; the answer of a closed form is still told.
  let release;
  const held = new Promise(resolve => { release = resolve; });
  await page.route('**/api/media/factory/schedule', async route => {
    if (route.request().method() !== 'POST' || !route.request().postDataJSON().images) return route.continue();
    await held;
    return route.fulfill({ status: 503, json: { error: 'unavailable' } });
  });
  const compose = async title => {
    await page.locator('#mc-new').click();
    await dialog.getByLabel('Art Euphoria · Instagram').check();
    await dialog.getByLabel('Название для себя').fill(title);
    await dialog.getByLabel('Текст поста').fill(`${title}, текст`);
  };
  await compose('Долгая загрузка');
  const file = { name: 'a.png', mimeType: 'image/png', buffer: Buffer.from(slide, 'base64') };
  await dialog.getByLabel('Картинки по порядку').setInputFiles([file, file]);
  await dialog.getByRole('button', { name: /Поставить/ }).click();
  await page.keyboard.press('Escape');
  await row('plan', 'Настоящий следующий').getByRole('button', { name: /Остановить/ }).click();
  await toast('не выйдет');
  await compose('Вторая форма');
  release();
  await toast('«Долгая загрузка» не в плане');
  assert.equal(await dialog.getByLabel('Название для себя').inputValue(), 'Вторая форма');
  await page.keyboard.press('Escape');

  // A button of a post that is gone answers too.
  await page.evaluate(() => { document.querySelector('[data-mc-col="plan"] [data-mc-act="restore"]').dataset.mcKey = 'queue:gone'; });
  await page.locator('[data-mc-key="queue:gone"]').click();
  await toast('Пост уже изменился');

  // The keyboard stays on the same free time when the list is drawn again.
  await view('week');
  const plus = page.locator('.mc-week [data-mc-add]').last();
  const time = await plus.getAttribute('data-mc-add');
  await plus.focus();
  await page.evaluate(() => { const box = document.getElementById('mc-calendar'); mcSet(box, `${box.mcHtml}<!-- changed -->`); });
  assert.equal(await page.evaluate(() => document.activeElement.dataset.mcAdd), time);
  assert.deepEqual(errors, []);
  await browser.close();
})().catch(error => { console.error(error); process.exit(1); });
"""


LATE_ANSWERS = r"""
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const [url] = process.argv.slice(2);
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, locale: 'ru-RU' });
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(url);
  const view = name => page.locator(`[data-mc-view="${name}"]`).click();
  const row = (name, text) => page.locator(`[data-mc-col="${name}"]`).locator('.mc-row, .mc-work, .mc-decide').filter({ hasText: text });
  const dialog = page.locator('#media-post-dialog');
  const toast = text => page.locator('#mc-toast').filter({ hasText: text }).waitFor();
  // Holds one POST until the owner has done something else meanwhile.
  const hold = async (pattern, answer) => {
    let release, seen, used = false;
    const held = new Promise(resolve => { release = resolve; });
    const started = new Promise(resolve => { seen = resolve; });
    await page.route(pattern, async route => {
      if (used || route.request().method() !== 'POST') return route.fallback();
      used = true;
      seen(route.request().postDataJSON());
      await held;
      return answer ? route.fulfill(answer) : route.continue();
    });
    return { started, release };
  };

  // A post the service is sending right now is not a failure yet.
  await row('plan', 'Уходит сейчас').filter({ hasText: 'тправля' }).waitFor();
  assert.equal(await row('decide', 'Уходит сейчас').count(), 0);

  // Closing the form does not leave the old text in the window.
  await row('plan', 'Первый').locator('[data-mc-act="open"]').first().click();
  await dialog.getByRole('button', { name: 'Поправить' }).click();
  await dialog.getByLabel('Текст поста').fill('Новый текст поста');
  let wait = await hold('**/api/media/factory/schedule');
  await dialog.getByRole('button', { name: 'Сохранить' }).click();
  await wait.started;
  await dialog.getByRole('button', { name: 'Отмена' }).click({ force: true });
  wait.release();
  await dialog.locator('#mc-result').filter({ hasText: 'Сохранил' }).waitFor();
  assert((await dialog.innerText()).includes('Новый текст поста'));

  // A second edit typed while the first one is being saved stays, and can be saved after it.
  await dialog.getByRole('button', { name: 'Поправить' }).click();
  await dialog.getByLabel('Текст поста').fill('Текст А');
  wait = await hold('**/api/media/factory/schedule');
  await dialog.getByRole('button', { name: 'Сохранить' }).click();
  await wait.started;
  await dialog.getByRole('button', { name: 'Отмена' }).click({ force: true });
  await dialog.getByRole('button', { name: 'Поправить' }).click();
  await dialog.getByLabel('Текст поста').fill('Текст Б');
  wait.release();
  await dialog.locator('#mc-result').filter({ hasText: 'ещё не сохранён' }).waitFor();
  assert.equal(await dialog.getByLabel('Текст поста').inputValue(), 'Текст Б');
  await dialog.getByRole('button', { name: 'Сохранить' }).click();
  await dialog.locator('#mc-result').filter({ hasText: 'время прежнее' }).waitFor();
  assert((await dialog.innerText()).includes('Текст Б'));
  await page.keyboard.press('Escape');

  // A time taken meanwhile: the keyboard goes to the next free one of the same account, and the page does not jump.
  await view('feed');
  const gap = page.locator('[data-mc-add][data-mc-platforms="instagram"]:visible').first();
  const gone = await gap.getAttribute('data-mc-add');
  await gap.focus();
  await page.evaluate(at => {
    const box = document.activeElement.closest('#mc-feed-columns > *');
    const redraw = document.createElement('div');
    redraw.innerHTML = box.mcHtml;
    redraw.querySelector(`[data-mc-add="${at}"]`).remove();
    window.scrolls = [];
    const focus = HTMLElement.prototype.focus;
    HTMLElement.prototype.focus = function (options) { window.scrolls.push(options?.preventScroll); focus.call(this, options); };
    mcSet(box, redraw.innerHTML);
    HTMLElement.prototype.focus = focus;
  }, gone);
  assert.equal(await page.evaluate(() => document.activeElement.dataset.mcPlatforms), 'instagram');
  assert.notEqual(await page.evaluate(() => document.activeElement.dataset.mcAdd), gone);
  assert.deepEqual(await page.evaluate(() => window.scrolls), [true]);

  // Closing «new post» returns the keyboard to the plus, on the wide grid and on the narrow list.
  await view('week');
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 900 });
    // The narrow list shows one day, and late in the evening today has no free time left.
    if (width === 390) await page.locator('[data-mc-day="1"]').click();
    const plus = page.locator('#mc-calendar [data-mc-add]:visible').last();
    const time = await plus.getAttribute('data-mc-add');
    await plus.focus();
    await page.keyboard.press('Enter');
    await dialog.getByLabel('Название для себя').waitFor();
    await page.evaluate(() => { const box = document.getElementById('mc-calendar'); mcSet(box, `${box.mcHtml}<!-- changed -->`); });
    await page.keyboard.press('Escape');
    await page.waitForFunction(at => document.activeElement.dataset.mcAdd === at, time);
  }

  // A wide photo leaves no empty bands: the whole height beside the text belongs to the picture.
  await page.setViewportSize({ width: 1440, height: 900 });
  // The post reads like a page, and «Изменить» still gets the very same text back.
  const look = await page.evaluate(() => {
    const raw = '📱 Заголовок <b>x</b>\n\nАбзац с - дефисом.\n\n💬 "Цитата"\n— Автор\n\n📦 Что внутри\n→ раз\n→ два https://example.com/a?b=1.\n→ (https://example.com/b_(c)), да\n\nSource: Сайт\n\n#Один #Два\n';
    mediaDialogShow('Вид', `<li class="media-post"><pre class="media-post-text">${mediaEsc(raw)}</pre></li>`);
    const text = document.querySelector('#media-post-dialog .media-post-text');
    const once = text.innerHTML; mediaPostPaint(text);
    const picked = getSelection(); picked.selectAllChildren(text); const copy = picked.toString().trim() === raw.trim(); picked.removeAllRanges();
    return { same: text.textContent === raw, copy, again: text.innerHTML === once, tags: text.querySelectorAll('b').length, links: [...text.querySelectorAll('a')].map(a => a.href),
      kinds: [...text.querySelectorAll('.pt')].map(row => row.className.replace('pt is-', '')).filter(kind => kind !== 'gap') };
  });
  assert.deepEqual(look, { same: true, again: true, tags: 0, copy: true, links: ['https://example.com/a?b=1', 'https://example.com/b_(c)'], kinds: ['head', 'para', 'quote', 'quote is-who', 'sub', 'item', 'item', 'item', 'from', 'tags'] });
  await page.evaluate(() => {
    const canvas = Object.assign(document.createElement('canvas'), { width: 300, height: 200 });
    canvas.getContext('2d').fillRect(0, 0, 300, 200);
    window.mediaImageUrl = async () => canvas.toDataURL();
    mediaDialogShow('Фото', `<li class="media-post"><p class="media-post-text">${'Строка\n'.repeat(30)}</p><figure class="media-post-image is-loading" data-media-image="x"></figure></li>`);
  });
  await page.locator('.media-post-image.is-wide img').waitFor();
  const photo = await page.evaluate(() => {
    const figure = document.querySelector('#media-post-dialog .media-post-image');
    const [card, box, img] = [figure.parentElement, figure, figure.firstElementChild].map(node => node.getBoundingClientRect());
    return [Math.round(card.height - box.height) <= 2, getComputedStyle(figure, '::before').backgroundImage.startsWith('url("data:'), Math.round(img.width - img.height), img.right <= box.right + 1];
  });
  assert.deepEqual(photo, [true, true, 0, true]);
  await page.locator('.media-post-image img').click();
  assert.equal(await page.evaluate(() => { const box = document.querySelector('.media-post-image img').getBoundingClientRect(); return Math.round(box.width / box.height * 10); }), 15);
  await page.keyboard.press('Escape');
  await page.setViewportSize({ width: 390, height: 900 });
  await page.setViewportSize({ width: 1440, height: 900 });

  // An edit can be taken back, and its error is told when the card has been drawn again.
  await view('channels');
  await page.evaluate(() => mediaShowChannel('telegram'));
  const card = page.locator('.media-digest[data-channel="telegram"]').filter({ hasText: 'Дайджест понедельника' });
  const area = page.locator('.media-digest[data-channel="telegram"] [data-digest-text]').first();
  const reset = page.locator('.media-digest[data-channel="telegram"] [data-digest-reset]').first();
  await card.locator('summary').click();
  await card.locator('[data-digest-edit]').click();
  assert(!await reset.isVisible());
  await area.fill('');
  await reset.click();
  assert.equal(await area.inputValue(), 'Дайджест понедельника');
  assert(!await reset.isVisible());
  assert.equal(await page.evaluate(() => mediaDigestEdits.size), 0);
  await area.fill('Правка с ошибкой');
  wait = await hold('**/api/media/linkedin/digest-text', { status: 503, json: { error: 'unavailable' } });
  await card.locator('[data-digest-save]').click();
  await wait.started;
  await page.evaluate(() => mediaLoad());
  wait.release();
  await toast('Дайджест: Не получилось');
  assert.equal(await area.inputValue(), 'Правка с ошибкой');
  wait = await hold('**/api/media/linkedin/digest-text', { status: 200, json: {} });
  await page.locator('.media-digest[data-channel="telegram"] [data-digest-save]').first().evaluate(button => button.click());
  wait.release();
  await page.waitForFunction(() => document.querySelector('.media-digest[data-channel="telegram"] [data-digest-reset]').hidden);

  // A time added while the previous list is being saved is kept as unsaved.
  await page.evaluate(() => { mediaSlots = ['09:00']; mediaRenderSlots(); });
  wait = await hold('**/api/media/linkedin/schedule', { status: 200, json: {} });
  await page.evaluate(() => document.getElementById('media-save-slots').click());
  assert.deepEqual((await wait.started).slots, ['09:00']);
  await page.evaluate(() => { mediaSlots = [...mediaSlots, '15:00']; mediaRenderSlots(); });
  const loaded = page.waitForResponse(response => new URL(response.url()).pathname === '/api/media/linkedin');
  wait.release();
  await loaded;
  await page.waitForFunction(() => !mediaLoading);
  assert(await page.evaluate(() => mediaSlots.includes('15:00')));
  assert.equal(await page.evaluate(() => document.getElementById('media-slots-status').textContent), 'Есть несохранённые изменения');

  // After a refusal nothing on the page names a private post.
  await view('console');
  await row('plan', 'Первый').locator('[data-mc-act="open"]').first().click();
  await dialog.getByRole('button', { name: 'Поправить' }).click();
  wait = await hold('**/api/media/factory/schedule', { status: 401, json: { error: 'owner_token_required' } });
  await dialog.getByRole('button', { name: 'Сохранить' }).click();
  await wait.started;
  wait.release();
  await toast('Нужен вход владельца');
  assert(!(await page.locator('#mc-toast').innerText()).includes('Первый'));
  assert.deepEqual(errors, []);
  await browser.close();
})().catch(error => { console.error(error); process.exit(1); });
"""


CHANNEL_CARDS = r"""
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const [url] = process.argv.slice(2);
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, locale: 'ru-RU' });
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => localStorage.setItem('media-channel', 'instagram'));
  await page.goto(url);
  const set = query => page.evaluate(value => fetch(`/set?${value}`), query);
  const view = name => page.locator(`[data-mc-view="${name}"]`).click();
  const list = page.locator('#media-publication-list');
  const card = text => list.locator('.media-card:visible').filter({ hasText: text });
  const dialog = page.locator('#media-post-dialog');
  await page.locator('[data-mc-col="plan"]').getByText('Карусель').first().waitFor();

  // The list is drawn while «Пульт» is open. Its pictures load when the channel is opened.
  await view('channels');
  await card('Карусель').locator('.mc-pic img, .mc-pic[style*="blob:"]').first().waitFor();

  // A post stopped long ago is in no list: its buttons would lead nowhere.
  assert.equal(await card('Старый отменённый').count(), 0);

  // A draft that is already in the queue is shown once.
  await page.evaluate(() => mediaShowChannel('x'));
  assert.equal(await card('Уже в очереди').count(), 1);
  assert.equal(await card('Черновик без аккаунта').count(), 1);

  // A change in another queue keeps the keyboard on its button and an open post open.
  await page.evaluate(() => mediaShowChannel('telegram'));
  await card('Пост канала').locator('summary').click();
  await page.evaluate(() => mediaRenderPublicationFeed({ keepDigests: true }));
  assert(await card('Пост канала').locator('details').evaluate(node => node.open));
  assert.equal(await page.evaluate(() => document.activeElement.tagName), 'SUMMARY');
  await page.evaluate(() => mediaShowChannel('x'));
  await card('Уже в очереди').locator('[data-mc-act="cancel"]').focus();
  await page.evaluate(() => mediaRenderPublicationFeed({ keepDigests: true }));
  assert.equal(await page.evaluate(() => document.activeElement.dataset.mcAct), 'cancel');

  // A queue that does not answer is not an empty plan.
  const alert = page.locator('#media-queue-alert');
  assert.equal(await alert.innerText(), '');
  await set('queue=0');
  await page.evaluate(() => { mediaScheduleData = {}; mediaRenderPublicationFeed(); });
  await page.locator('[data-media-publication-filter="planned"]').click();
  await page.locator('#media-publication-empty').filter({ hasText: 'пока нет' }).waitFor();
  await page.evaluate(() => mediaScheduleLoad(mediaScheduleGuard));
  await alert.filter({ hasText: 'не загрузился' }).waitFor();
  await page.locator('#media-publication-empty').filter({ hasText: 'не видно' }).waitFor();
  await page.locator('[data-media-stream="singularity"]').click();
  assert.equal(await alert.innerText(), '');
  await page.locator('[data-media-stream="all"]').click();
  await page.locator('[data-media-publication-filter="all"]').click();
  await set('queue=1');
  await page.evaluate(() => mediaScheduleLoad(mediaScheduleGuard));
  await page.waitForFunction(() => !document.getElementById('media-queue-alert').textContent);

  // The bot knows about a post the collector has not seen yet, so LinkedIn is not silent.
  await view('console');
  await page.locator('#mc-alert').filter({ hasText: 'В LinkedIn ничего не выходило' }).waitFor();
  await set('told=1');
  await page.evaluate(() => mediaLoad());
  await page.waitForFunction(() => !document.getElementById('mc-alert').textContent.includes('LinkedIn'));

  // The first edit is saved, the list does not load again: the second edit stays in its field.
  await page.locator('[data-mc-col="plan"], #mc-next').locator('[data-mc-act="open"]').filter({ hasText: 'Карусель' }).first().click();
  await dialog.getByRole('button', { name: 'Поправить' }).click();
  await dialog.getByLabel('Текст поста').fill('Текст А');
  let release, seen;
  const held = new Promise(resolve => { release = resolve; });
  const started = new Promise(resolve => { seen = resolve; });
  await page.route('**/api/media/factory/schedule', async route => {
    if (route.request().method() !== 'POST') return route.fallback();
    seen();
    await held;
    return route.continue();
  });
  await dialog.getByRole('button', { name: 'Сохранить' }).click();
  await started;
  await dialog.getByRole('button', { name: 'Отмена' }).click({ force: true });
  await dialog.getByRole('button', { name: 'Поправить' }).click();
  await dialog.getByLabel('Текст поста').fill('Текст Б');
  await set('queue=0');
  release();
  await dialog.locator('#mc-result').filter({ hasText: 'ещё не сохранён' }).waitFor();
  assert.equal(await dialog.getByLabel('Текст поста').inputValue(), 'Текст Б');
  await set('queue=1');
  await page.evaluate(() => mediaScheduleLoad(mediaScheduleGuard));
  await dialog.getByRole('button', { name: 'Сохранить' }).click();
  await dialog.locator('#mc-result').filter({ hasText: 'время прежнее' }).waitFor();
  assert((await dialog.innerText()).includes('Текст Б'));
  assert.deepEqual(errors, []);
  await browser.close();
})().catch(error => { console.error(error); process.exit(1); });
"""


NETWORKS = r"""
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const [url, nextAt] = process.argv.slice(2);
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, locale: 'ru-RU' });
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.clock.install();
  await page.route('https://cdn4.telesco.pe/**', route => route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"/>' }));
  await page.goto(url);
  const col = name => page.locator(`[data-mc-col="${name}"]`);
  const net = name => page.locator(`[data-mc-net-only="${name}"]`);
  const next = page.locator('#mc-next');
  const dialog = page.locator('#media-post-dialog');
  await col('plan').getByText('Ночной дозор').first().waitFor();

  // One look says what goes out where.
  assert.equal(await net('').getAttribute('aria-pressed'), 'true');
  const clock = await page.evaluate(at => mcClock(at), nextAt);
  assert((await net('telegram').innerText()).includes(clock));
  assert.match(await net('x').getAttribute('aria-label'), /X: следующий пост .* ждут решения/);
  // The bot's time is not a ready post: the big card shows the post and names what comes before it.
  assert((await next.innerText()).includes('Ночной дозор'));
  assert((await next.innerText()).includes(`в ${clock}: новость в Telegram`));
  // The picture carries the signs of the networks, the words do not repeat them.
  assert.deepEqual(await next.locator('.mc-next-cover .mc-signs .mc-net').evaluateAll(nodes => nodes.map(node => node.getAttribute('aria-label')).sort()), await page.evaluate(() => mcNextGroup().map(item => MC_NETS[item.net][0]).sort()));
  assert(!/само|AI STUDIO|Art Euphoria\./.test(await next.innerText()));
  assert.match(await next.locator('[data-mc-until]').innerText(), /через/);
  // Its own picture, then squares: what the other channels send after it, one material once.
  await next.locator('.mc-next-cover img').waitFor();
  const tiles = await next.locator('.mc-next-more .mc-tile').evaluateAll(nodes => nodes.map(node => node.getAttribute('aria-label')));
  assert.equal(tiles.length, 3, tiles.join('|'));
  assert.equal(new Set(tiles.map(label => label.split(',')[0])).size, 3, tiles.join('|'));
  assert(tiles.filter(label => label.includes('Бот подберёт')).length <= 1, tiles.join('|'));
  assert(tiles.some(label => /^(Instagram|X),.*Долгая карусель/.test(label)), tiles.join('|'));
  assert(tiles.some(label => label.startsWith('LinkedIn')), tiles.join('|'));
  // The icon of a post without a picture stays above its time.
  assert(await next.locator('.mc-next-more .mc-tile').evaluateAll(nodes => nodes.every(node => {
    const icon = node.querySelector('.mc-pic > .mc-net') && node.querySelector('.mc-signs .mc-net');
    return !icon || icon.getBoundingClientRect().bottom <= (node.querySelector('b small') || node.querySelector('b')).getBoundingClientRect().top + 1;
  })));
  assert(!tiles.some(label => label.includes('Ночной дозор') || label.includes('Запрещённая')), tiles.join('|'));
  await next.locator('.mc-next-more button.mc-tile').filter({ has: page.locator('.is-instagram, .is-x') }).first().click();
  assert((await dialog.innerText()).includes('Много слайдов'));
  await page.keyboard.press('Escape');
  // A post of eight slides stays inside its column.
  await net('instagram').click();
  await page.evaluate(() => { mcItems.find(item => item.row).row.image_count = 8; mcSet(document.getElementById('mc-next'), mcNextCard()); });
  assert.equal(await next.locator('.mc-film button').count(), 7);
  // The minute goes by: the card is not drawn again, and a redraw keeps the same slide in focus.
  assert(await page.evaluate(() => { const card = document.getElementById('mc-next'); const now = Date.now; const drawn = card.mcHtml; Date.now = () => now() + 65e3; const same = mcNextCard() === drawn; Date.now = now; return same; }));
  await next.locator('.mc-film button').nth(4).focus();
  await page.evaluate(() => { const card = document.getElementById('mc-next'); const html = card.mcHtml; mcSet(card, html + ' '); mcSet(card, html); });
  assert.equal(await page.evaluate(() => document.activeElement.dataset.mcAt), '5');
  assert(await page.evaluate(() => document.querySelector('.mc-film').getBoundingClientRect().right <= document.querySelector('.mc-side[data-mc-col], [data-mc-col="plan"]').getBoundingClientRect().left));
  await net('').click();

  // One network: its plan, its results, its decisions.
  await net('x').click();
  assert.equal(await net('x').getAttribute('aria-pressed'), 'true');
  assert.equal(await page.evaluate(() => document.activeElement.dataset.mcNetOnly), 'x');
  assert((await col('plan').innerText()).includes('Выйдет в X'));
  assert.equal(await col('plan').getByText('Новость для LinkedIn').count(), 0);
  assert.equal(await col('plan').locator('.mc-version').count(), 0);
  assert((await col('decide').innerText()).includes('Запрещённая тема'));
  assert(!(await col('out').innerText()).includes('Вышедшая новость'));
  // «Stop» on the big card stops the post in this network only.
  await next.getByRole('button', { name: /Остановить/ }).click();
  await page.locator('#mc-toast').filter({ hasText: 'не выйдет: X.' }).waitFor();

  await net('instagram').click();
  assert((await next.innerText()).includes('Ночной дозор'));
  assert.equal(await col('decide').isVisible(), false);
  // The same choice holds in the week.
  await page.locator('[data-mc-view="week"]').click();
  await page.locator('#mc-calendar .mc-entry').first().waitFor();
  assert.equal(await page.locator('#mc-calendar .mc-entry:not(:has(.mc-net.is-instagram))').count(), 0);
  // A day of news is not an empty day.
  await net('telegram').click();
  assert((await page.locator('.mc-week-news').innerText()).includes('Telegram: 09:00, 13:00, 15:00, 17:00, 20:00, 22:00'));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('[data-mc-day="6"]').click();
  assert((await page.locator('#mc-calendar .mc-dayview').innerText()).includes('только новости бота'));
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.locator('[data-mc-view="console"]').click();

  await net('linkedin').click();
  assert((await next.innerText()).includes('Новость для LinkedIn'));
  await net('telegram').click();
  assert((await next.innerText()).includes('Бот подберёт свежую новость'));
  // The bot's own time comes first even when it is not on the hour, then the later hours.
  assert.equal(await col('plan').locator('.mc-row.is-slot').count(), 2);
  assert.equal(await col('plan').locator('.mc-row.is-slot .mc-time').first().innerText(), clock);
  // No post to show yet: the picture is the last one that came out, and it says so.
  assert.match(await next.locator('.mc-next-cover .mc-tile').getAttribute('aria-label'), /^Telegram, вышло .*Пост в канале/);

  // The opened post: a whole text, a link, its numbers. No raw score.
  await col('out').getByText('Пост в канале').click();
  const text = await dialog.innerText();
  assert(text.includes('Первая строка.\nВторая строка <i>как есть</i>'), text);
  assert.match(text, /41\s*\n?просмотр/);
  assert(text.includes('1,5×') && text.includes('больше обычного') && text.includes('+6'));
  assert.equal(await dialog.getByRole('link', { name: 'Открыть в Telegram' }).getAttribute('href'), 'https://t.me/technoosingularity/5');
  await dialog.getByText('Как росли просмотры').waitFor();
  assert((await dialog.locator('.mc-growth').innerText()).includes('+13'));
  await page.keyboard.press('Escape');

  // How many a day: the number, the hours it means, and only the changed number is sent.
  const bodies = [];
  let before = {};
  // The bot answers with all its numbers.
  const answered = body => ({ ...before, ...body, ...('telegram_posts_per_day' in body ? { telegram_posts_per_day: body.telegram_posts_per_day || 6, telegram_posts_per_day_set: body.telegram_posts_per_day !== null } : {}) });
  await page.route('**/api/media/linkedin/settings', route => { bodies.push(route.request().postDataJSON()); return route.fulfill({ status: 200, json: { state: 'ready', budget: { used: 1 }, posts: [], upcoming_slots: [], settings: answered(route.request().postDataJSON()) } }); });
  before = await page.evaluate(() => mediaSettings);
  await col('plan').getByRole('button', { name: /6 в день и срочные/ }).click();
  const limit = page.locator('#media-telegram-per-day');
  assert.equal(await limit.inputValue(), '6');
  const urgent = page.getByRole('switch', { name: 'Считать и срочные новости' });
  const save = page.locator('#media-settings-save');
  assert.equal(await urgent.getAttribute('aria-checked'), 'false');
  assert((await page.locator('#media-telegram-help').innerText()).includes('сверх этих постов'));
  assert(await save.isDisabled());
  // A grey step is not a way to switch urgent news on.
  await page.getByRole('button', { name: 'Telegram: на один пост больше' }).click({ force: true });
  assert.equal(await urgent.getAttribute('aria-checked'), 'false');
  assert(await save.isDisabled());
  // The same six, but with urgent news inside, is a choice of its own.
  await urgent.click();
  assert(!await save.isDisabled());
  assert.equal(await save.evaluate(node => getComputedStyle(node).opacity), '1');
  await urgent.click();
  assert(await save.isDisabled());
  await limit.fill('4');
  await urgent.click();
  assert.equal(await limit.inputValue(), '6');
  await urgent.click();
  assert.equal(await limit.inputValue(), '4');
  // At its end a step keeps the focus.
  await limit.fill('2');
  const less = page.getByRole('button', { name: 'Telegram: на один пост меньше' });
  await less.click();
  assert.equal(await less.getAttribute('aria-disabled'), 'true');
  assert.equal(await page.evaluate(() => document.activeElement.dataset.mediaStep), '-1');
  await limit.fill('6');
  await page.getByRole('button', { name: 'Telegram: на один пост меньше' }).click();
  await limit.fill('3');
  assert.equal(await urgent.getAttribute('aria-checked'), 'true');
  assert.equal(await page.locator('#media-telegram-hours').textContent(), 'Выйдут в 09:00, 15:00, 20:00.');
  assert.deepEqual(await page.locator('[data-media-limit="telegram_posts_per_day"] .media-hours li.is-on').allInnerTexts(), ['09:00', '15:00', '20:00']);
  assert.equal(await page.locator('[data-media-limit="telegram_posts_per_day"] .media-hours li').count(), 6);
  await limit.fill('9');
  await page.locator('#media-settings-save').click();
  assert.match(await page.locator('#media-settings-status').innerText(), /Проверь числа/);
  assert.equal(bodies.length, 0);
  await limit.fill('3');
  await page.locator('#media-settings-save').click();
  await page.locator('#media-settings-status').filter({ hasText: 'Сохранено.' }).waitFor();
  await page.waitForFunction(() => !document.getElementById('media-settings-dialog').open);
  assert.deepEqual(bodies, [{ telegram_posts_per_day: 3 }]);

  // Saved before: the limit can be taken away again.
  const reload = async query => { await page.evaluate(value => fetch(`/set?${value}`), query); await page.waitForFunction(() => !mediaLoading); await page.evaluate(() => mediaLoad()); };
  await reload('limit=3');
  await page.waitForFunction(() => !mediaLoading && mediaSettings?.telegram_posts_per_day_set);
  before = await page.evaluate(() => mediaSettings);
  await page.locator('#mc-settings').click();
  assert.equal(await urgent.getAttribute('aria-checked'), 'true');
  await urgent.click();
  assert.equal(await limit.inputValue(), '6');
  await page.locator('#media-settings-save').click();
  await page.waitForFunction(() => !document.getElementById('media-settings-dialog').open);
  assert.deepEqual(bodies[1], { telegram_posts_per_day: null });

  // More LinkedIn posts than times: the number is saved before the times are opened.
  await page.waitForFunction(() => !mediaLoading);
  await page.evaluate(() => { mediaSavedSlots = ['09:00', '14:00']; });
  await page.locator('#mc-settings').click();
  await page.locator('#media-per-day').fill('7');
  await page.getByRole('button', { name: 'Сохранить и добавить время' }).click();
  await page.waitForFunction(() => !document.getElementById('media-settings-dialog').open);
  assert.deepEqual(bodies[2], { posts_per_day: 7 });
  assert.equal(await page.evaluate(() => document.activeElement.id), 'media-add-time');
  await page.locator('[data-mc-view="console"]').click();

  // A number changed while the one before it is on its way is not called saved.
  const sent = [];
  let answer = () => {};
  let code = 200;
  await page.unroute('**/api/media/linkedin/settings');
  await page.route('**/api/media/linkedin/settings', async route => {
    const body = route.request().postDataJSON();
    sent.push(body);
    await new Promise(resolve => { answer = resolve; });
    return route.fulfill({ status: code, json: code === 200 ? { state: 'ready', settings: answered(body) } : {} });
  });
  const arrived = async count => { for (let i = 0; i < 100 && sent.length < count; i += 1) await page.waitForTimeout(20); assert.equal(sent.length, count); };
  const status = page.locator('#media-settings-status');
  const linkedin = page.locator('#media-per-day');
  const shut = () => page.waitForFunction(() => !document.getElementById('media-settings-dialog').open);
  await page.waitForFunction(() => !mediaLoading);
  await page.locator('#mc-settings').click();
  await linkedin.fill('3');
  await save.click();
  await arrived(1);
  await linkedin.fill('2');
  assert(await save.isDisabled());
  await status.evaluate(node => { window.said = []; new MutationObserver(() => window.said.push(node.textContent)).observe(node, { childList: true }); });
  answer();
  await status.filter({ hasText: 'новое ещё нет' }).waitFor();
  assert(!(await page.evaluate(() => window.said)).includes('Сохранено.'));
  assert(!await save.isDisabled());
  await save.click();
  await arrived(2);
  answer();
  await status.filter({ hasText: 'Сохранено.' }).waitFor();
  // Also in the moment before the window closes by itself.
  await linkedin.fill('4');
  await status.filter({ hasText: 'новое ещё нет' }).waitFor();
  assert(await page.evaluate(() => document.getElementById('media-settings-dialog').open));
  assert.deepEqual(sent, [{ posts_per_day: 3 }, { posts_per_day: 2 }]);
  // Closed by hand: the page still loads what was saved.
  await page.evaluate(() => { window.loads = 0; const load = mediaLoad; mediaLoad = () => { window.loads += 1; return load(); }; });
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => window.loads === 1);
  await page.waitForFunction(() => !mediaLoading);
  // Closed before the answer: a failure is said on the page, and the window waits for the answer.
  code = 503;
  await page.locator('#mc-settings').click();
  await linkedin.fill('9');
  await save.click();
  await arrived(3);
  await page.keyboard.press('Escape');
  await shut();
  await page.locator('#mc-settings').click();
  await page.locator('#mc-toast').filter({ hasText: 'ещё сохраняется' }).waitFor();
  assert(!await page.evaluate(() => document.getElementById('media-settings-dialog').open));
  answer();
  await page.locator('#mc-toast').filter({ hasText: 'не сохранилось' }).waitFor();
  assert.equal(await page.evaluate(() => window.loads), 1);

  // A switched off bot, and one that missed its time, are not «сам».
  await reload('limit=3&bot=1');
  await page.waitForFunction(() => mediaSettings?.telegram_next_at === null);
  await net('telegram').filter({ hasText: 'выключен' }).waitFor();
  assert((await next.innerText()).includes('Автопостинг в Telegram выключен'));
  assert((await col('plan').innerText()).includes('Автопостинг выключен'));
  await reload('bot=2');
  await page.waitForFunction(() => Date.parse(mediaSettings?.telegram_next_at) < Date.now());
  await net('telegram').filter({ hasText: 'опаздывает' }).waitFor();
  assert.match(await next.innerText(), /Бот не выпустил пост/);
  assert.match(await page.locator('#mc-alert').innerText(), /Бот не выпустил пост в Telegram/);
  await page.locator('[data-mc-view="week"]').click();
  assert.equal(await page.locator('.mc-week-news').count(), 0);
  await page.locator('[data-mc-view="console"]').click();
  // An older post says its day.
  await page.evaluate(() => { mcItems.filter(item => item.state === 'out').forEach(item => { item.at = new Date(Date.now() - 3 * 864e5).toISOString(); }); mcSet(document.getElementById('mc-next'), mcNextCard()); });
  assert.match(await next.locator('.mc-next-cover .mc-tile').innerText(), /вышло \d+ [а-я]+/);
  // A part of the plan did not load: the sum says so.
  await page.clock.setSystemTime(new Date(Date.now() + 181_000));
  await reload('bot=0&queue=0');
  await page.waitForFunction(() => mediaScheduleData.x?.state === 'unavailable');
  await net('').filter({ hasText: /не видно|\d\+/ }).waitFor();
  await page.locator('[data-mc-view="week"]').click();
  await net('instagram').click();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('[data-mc-day="6"]').click();
  assert((await page.locator('#mc-calendar .mc-dayview').innerText()).includes('не загрузилась'));
  const loading = await page.evaluate(() => { const at = mcLoadedAt; mcLoadedAt = 0; mcRenderWeek(); const text = document.querySelector('#mc-calendar .mc-dayview').innerText; mcLoadedAt = at; mcRenderWeek(); return text; });
  assert(loading.includes('Загружаю'), loading);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.locator('[data-mc-view="console"]').click();
  await net('telegram').click();
  await reload('queue=1');
  await page.waitForFunction(() => mediaScheduleData.x?.state === 'ready');

  // The bot names the story it would take: every place shows its picture and opens it, and nobody can «stop» a forecast.
  await page.route('https://news.example/**', route => route.request().url().includes('broken') ? route.fulfill({ status: 404, body: '' })
    : route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"/>' }));
  await reload('stories=1');
  await page.waitForFunction(() => mediaNextStories.length === 4);
  await net('telegram').click();
  const story = col('plan').locator('.mc-row.is-story');
  await story.first().locator('.mc-pic img').waitFor();
  assert.equal(await story.count(), 1);
  assert.equal(await col('plan').locator('.mc-row.is-slot').count(), 1);  // a story of another time is nobody's
  assert((await story.innerText()).includes('может смениться'));
  assert.equal(await page.evaluate(() => window.hacked), undefined);
  assert((await next.innerText()).includes('Новость <img src=x onerror=window.hacked=1>'));
  assert((await next.innerText()).includes('может смениться'));
  assert.equal(await next.locator('.mc-next-cover .mc-signs .is-telegram').count(), 1);
  await next.locator('.mc-next-cover img').waitFor();
  assert.equal(await next.getByRole('button', { name: /Остановить|Сейчас/ }).count(), 0);
  await story.locator('button.mc-open').click();
  assert((await dialog.innerText()).includes('Текст будущего поста'));
  assert((await dialog.innerText()).includes('Сам пост бот напишет ближе к выходу'));
  await dialog.locator('.mc-wide img').waitFor();
  assert.equal(await dialog.getByRole('link', { name: 'Источник' }).getAttribute('href'), 'https://news.example/story');
  assert.equal(await dialog.locator('[data-mc-act="cancel"], [data-mc-act="now"], [data-mc-act="edit"]').count(), 0);
  await page.keyboard.press('Escape');
  await page.locator('[data-mc-view="week"]').click();
  await page.locator('#mc-calendar .mc-entry.is-story img').waitFor();
  // A day is a column: cards of what comes, the news nobody has chosen yet, then what is out.
  await net('').click();
  assert.equal(await page.locator('.mc-week .mc-date').count(), 7);
  const joint = page.locator('.mc-week .mc-entry').filter({ hasText: 'Долгая карусель' });
  assert.equal(await joint.count(), 1);
  assert.deepEqual(await joint.locator('.mc-sub .mc-net').evaluateAll(nodes => nodes.map(node => node.getAttribute('aria-label')).sort()), ['Instagram', 'X']);
  assert.equal(await page.locator('.mc-week .mc-date').last().locator('.mc-later span:has(.is-telegram)').last().innerText(), await page.evaluate(() => mcCount(mediaSettings.telegram_posts_per_day, 'новость', 'новости', 'новостей')));
  assert(await page.evaluate(() => [...document.querySelectorAll('.mc-week .mc-date')].every(day => {
    const states = [...day.querySelectorAll('.mc-entry')].map(node => node.classList.contains('is-out'));
    return states.indexOf(true) < 0 || !states.slice(states.indexOf(true)).includes(false);
  })));
  // One card, two posts: the window shows both, and stopping one says what happens with the other.
  await joint.click();
  const twins = dialog.locator('.mc-twins button');
  assert.equal(await twins.count(), 2);
  assert.equal(await twins.locator('[aria-label="Instagram"]').count(), 1);
  await dialog.locator('[data-mc-twin][aria-pressed="false"]').click();
  assert.equal(await dialog.locator('[data-mc-view-key]').getAttribute('data-mc-platform'), 'x');
  assert.equal(await page.evaluate(() => document.activeElement.getAttribute('aria-pressed')), 'true');
  // An edit that is not saved is not lost by looking at the other version.
  await dialog.locator('[data-mc-act="edit"]').click();
  await dialog.locator('textarea').fill('Новый текст');
  await dialog.locator('[data-mc-twin][aria-pressed="false"]').click();
  assert.match(await dialog.locator('#mc-result').innerText(), /Сначала сохрани/);
  assert.equal(await dialog.locator('textarea').inputValue(), 'Новый текст');
  await dialog.locator('[data-mc-close]').click();
  // The bot's news comes earlier than this post, and sending it now still offers both networks.
  await dialog.locator('[data-mc-act="now"]').click();
  assert.equal(await dialog.locator('input[name="also"]').count(), 1);
  await dialog.locator('[data-mc-close]').click();
  // While the answer is on its way the window stays with this version: its result must not land under another one.
  await page.evaluate(() => mcRunning.add(document.querySelector('[data-mc-view-key]').dataset.mcViewKey));
  await dialog.locator('[data-mc-twin][aria-pressed="false"]').click();
  assert.match(await dialog.locator('#mc-result').innerText(), /Подожди/);
  await page.evaluate(() => mcRunning.clear());
  await dialog.locator('[data-mc-act="cancel"]').click();
  const told = page.locator('#mc-toast').filter({ hasText: 'не выйдет в X.' });
  await told.waitFor();
  assert.match(await told.innerText(), /В Instagram остаётся в плане, \d\d:\d\d\./);
  assert.equal(await joint.count(), 2);
  // Back in the plan they are one card again, and it keeps the focus.
  await joint.filter({ hasText: 'остановлен' }).click();
  await dialog.locator('[data-mc-act="restore"]').click();
  await page.waitForFunction(() => [...document.querySelectorAll('.mc-week .mc-entry')].filter(node => node.innerText.includes('Долгая карусель')).length === 1);
  await page.waitForFunction(() => document.activeElement?.dataset.mcWith?.split(' ').length === 2);
  // What can be done differs, so the cards differ too.
  const [hour, minute, second] = new Date().toLocaleTimeString('en-GB', { timeZone: 'Europe/Paris' }).split(':').map(Number);
  const sinceMidnight = ((hour * 60 + minute) * 60 + second) * 1000; // ten minutes ago, but still today
  for (const change of [{ sending: true }, { why: 'другая причина' }, { at: new Date(Date.now() - Math.min(6e5, sinceMidnight)).toISOString() }]) {
    const cards = await page.evaluate(change => {
      const item = mcItems.find(item => item.net === 'x' && item.title === 'Долгая карусель');
      const before = { ...item };
      Object.assign(item, change); mcRenderWeek();
      const count = [...document.querySelectorAll('.mc-week .mc-entry')].filter(node => node.innerText.includes('Долгая карусель')).length;
      delete item.sending; delete item.why; Object.assign(item, before); mcRenderWeek();
      return count;
    }, change);
    assert.equal(cards, 2, JSON.stringify(change));
  }
  // A digest is not one of the bot's news: it does not take a place of theirs.
  const later = await page.evaluate(() => {
    const at = new Date(Date.now() + 5 * 864e5).toISOString();
    const text = () => [...document.querySelectorAll('.mc-week .mc-date')][5].querySelector('.mc-later span:has(.is-telegram)').innerText;
    const before = text();
    mcItems.push({ key: 'digest:far:telegram', state: 'plan', net: 'telegram', account: 'AI Singularity', title: 'Дайджест', at, actions: [], handed: true }); mcRenderWeek();
    const after = text(); mcItems.pop(); mcRenderWeek();
    return [before, after];
  });
  assert.equal(later[0], later[1]);
  // Every column holds what is in it; a window too narrow for seven of them shows one day as a list.
  for (const width of [320, 390, 821, 1024, 1180, 1181, 1280, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    assert.equal(await page.locator('.mc-week').isVisible(), width > 1180, String(width));
    assert.equal(await page.locator('.mc-dayview').isVisible(), width <= 1180, String(width));
    const wide = await page.evaluate(() => [...document.querySelectorAll('.mc-week .mc-date, .mc-week .mc-date h4, .mc-week .mc-later span, .mc-week .mc-entry:not(.is-out) .mc-sub, .mc-week .mc-entry:not(.is-out) .mc-sub > span:last-child, .mc-dayview .mc-row')]
      .filter(node => node.getClientRects().length && node.scrollWidth > node.clientWidth + 1).map(node => `${node.className} ${node.innerText}`));
    assert.deepEqual(wide, [], String(width));
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), String(width));
  }
  // Turning a tablet changes the layout: the pictures of the other one were skipped while it was hidden.
  const drawn = layout => page.waitForFunction(layout => {
    const pictures = [...document.querySelectorAll(`${layout} .mc-pic[data-mc-img]:not(.is-none)`)].filter(node => node.offsetParent);
    return pictures.length && pictures.every(node => node.querySelector('img'));
  }, layout);
  await page.setViewportSize({ width: 1024, height: 900 });
  const imageDay = await page.evaluate(() => [...document.querySelectorAll('.mc-week .mc-date')].findIndex(node => node.textContent.includes('Долгая карусель')));
  await page.locator(`[data-mc-day="${imageDay}"]`).click();
  await reload('stories=1');
  await page.waitForFunction(() => mediaNextStories.length === 4 && mediaScheduleData.x?.state === 'ready');
  await page.evaluate(() => { document.getElementById('mc-calendar').mcHtml = ''; mcRenderWeek(); });
  await drawn('.mc-dayview');
  await page.setViewportSize({ width: 1366, height: 900 });
  await drawn('.mc-week');
  // A refresh with the same plan looks for the pictures that were skipped.
  await page.evaluate(() => {
    const picture = document.querySelector('.mc-week .mc-pic[data-mc-img]:not(.is-none)');
    delete picture.dataset.loaded; picture.replaceChildren(); mcRenderWeek();
  });
  await drawn('.mc-week');
  await page.setViewportSize({ width: 1024, height: 900 });
  await drawn('.mc-dayview');
  // The list of a day keeps the focus too, though the hidden columns hold the same post.
  await page.setViewportSize({ width: 390, height: 844 });
  const day = await page.evaluate(() => [...document.querySelectorAll('.mc-week .mc-date')].findIndex(node => node.textContent.includes('Долгая карусель')));
  await page.locator(`[data-mc-day="${day}"]`).click();
  await page.locator('.mc-dayview button.mc-open').filter({ hasText: 'Долгая карусель' }).first().focus();
  await page.evaluate(() => { document.getElementById('mc-calendar').mcHtml = ''; mcRenderWeek(); });
  assert(await page.evaluate(() => Boolean(document.activeElement.closest('.mc-dayview'))));
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.locator('[data-mc-view="feed"]').click();
  await page.locator('#mc-feed-columns .mc-air.is-story').filter({ hasText: 'может смениться' }).locator('.mc-wide img').waitFor();
  await page.locator('[data-mc-view="console"]').click();
  // Among all networks it is the next one out, the ready post follows as a square.
  await net('').click();
  assert((await next.innerText()).includes('Новость <img'));
  assert(await next.locator('.mc-next-more .mc-tile').evaluateAll(nodes => nodes.some(node => node.getAttribute('aria-label').includes('Ночной дозор'))));
  await net('telegram').click();
  // A picture that does not open gives its place to the network's sign; an address that is not https is never asked.
  await reload('stories=2');
  await page.waitForFunction(() => mediaNextStories[2]?.image_url?.includes('broken'));
  await story.locator('.mc-pic.is-none .mc-net').waitFor();
  // Without a picture the big card and the squares still name every network of the post, each once.
  assert.deepEqual(await page.evaluate(() => {
    const plan = { state: 'plan', key: 'a', at: new Date(Date.now() + 36e5).toISOString(), title: 'Пара', account: 'Клуб', actions: [], row: {} };
    const host = document.querySelector('#mc-next .mc-next-in').appendChild(document.createElement('div'));
    const kept = [mcItems, mcOnly];
    mcOnly = '';
    const signs = other => {
      mcItems = [{ ...plan, net: 'instagram' }, { ...plan, key: 'b', net: 'x', ...other }];
      return ['mc-next-cover', 'mc-next-more'].map(place => {
        host.className = place;
        host.innerHTML = mcTile(mcItems[0]);
        return [...host.querySelectorAll('.mc-net')].filter(node => node.getClientRects().length).map(node => node.getAttribute('aria-label')).join('+');
      });
    };
    const seen = [signs({}), signs({ state: 'decide' }), signs({ state: 'stopped' })];
    [mcItems, mcOnly] = kept;
    host.remove();
    return seen;
  }), [['Instagram+X', 'Instagram+X'], ['Instagram', 'Instagram'], ['Instagram', 'Instagram']]);
  await reload('stories=3');
  await page.waitForFunction(() => mediaNextStories[2]?.image_url?.startsWith('http:'));
  await story.locator('.mc-pic.is-none .mc-net').waitFor();
  assert.equal(await page.evaluate(() => [mcStoryImage('javascript:alert(1)'), mcStoryImage('https://a:b@news.example/1.jpg'), mcStoryImage(null)].join('')), '');
  await reload('stories=0');
  await page.waitForFunction(() => !mediaNextStories.length);

  // A bot that does not know the Telegram number yet: the LinkedIn one still works.
  await reload('limit=-1');
  await page.waitForFunction(() => mediaSettings && !mediaSettings.telegram_posts_per_day);
  assert.equal(await page.locator('[data-media-limit="telegram_posts_per_day"]').count(), 1);
  await page.locator('#mc-settings').click();
  assert(!await limit.isVisible());
  assert(await page.locator('#media-per-day').isVisible());
  await page.keyboard.press('Escape');
  assert((await net('telegram').innerText()).includes('сам'));

  // On a phone the five tiles fit.
  await page.setViewportSize({ width: 390, height: 844 });
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  for (const name of ['', 'telegram', 'linkedin', 'instagram', 'x']) {
    const box = await net(name).boundingBox();
    assert(box.x >= 0 && box.x + box.width <= 390 && box.height >= 44);
  }
  // The owner key is refused while saving: nothing private stays, the title of the last post included.
  await page.unroute('**/api/media/linkedin/settings');
  await page.route('**/api/media/linkedin/settings', route => route.fulfill({ status: 401, json: {} }));
  await page.locator('#mc-settings').click();
  await page.locator('#media-per-day').fill('8');
  await page.locator('#media-settings-save').click();
  await page.waitForFunction(() => mediaOwnerDenied && !document.getElementById('media-settings-dialog').open);
  assert.equal(await page.locator('#media-post-dialog-title').textContent(), 'Пост');
  assert.equal(await page.locator('#mc').isVisible(), false);
  assert.deepEqual(errors, []);
  await browser.close();
})().catch(error => { console.error(error); process.exit(1); });
"""


LANES_SCRIPT = r"""
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const [url, shots] = process.argv.slice(2);
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 }, locale: 'ru-RU' });
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(url);
  const plan = page.locator('#mc-console [data-mc-col="plan"]');
  const dialog = page.locator('#media-post-dialog');
  const shot = async name => { if (shots) await page.screenshot({ path: `${shots}/${name}.png` }); };
  const toast = page.locator('#mc-toast');

  // Two projects post at the same time with the same title, and stay two posts.
  await plan.getByText('AI пост для X').waitFor();
  assert.equal(await plan.getByText('Одинаковый заголовок').count(), 2);
  assert.equal(await page.locator('#mc-alert').innerText(), '');

  // A draft of a connected account is its own draft, not one of an unknown account.
  assert.equal(await page.evaluate(() => mcItems.find(item => item.preview != null).connected), true);

  // Every channel has its number of posts a day, and only the changed ones are sent.
  await page.locator('#mc-settings').click();
  const limits = page.locator('#media-settings-dialog');
  const rows = limits.locator('.media-lanes .media-limit-top:visible');
  assert.deepEqual(await rows.locator('h4').evaluateAll(nodes => nodes.map(node => [node.firstChild.textContent, node.lastChild.textContent].join(' '))),
    ['Instagram Art Euphoria', 'X Art Euphoria', 'Instagram AI Singularity', 'X AI Singularity']);
  assert.deepEqual(await rows.locator('input').evaluateAll(nodes => nodes.map(node => node.value)), ['1', '1', '1', '3']);
  const save = limits.getByRole('button', { name: 'Сохранить' });
  const more = limits.getByRole('button', { name: 'X AI Singularity: на один пост больше' });
  const less = limits.getByRole('button', { name: 'Instagram Art Euphoria: на один пост меньше' });
  assert.equal(await more.getAttribute('aria-disabled'), 'true');
  assert.equal(await save.getAttribute('aria-disabled'), 'true');
  const sent = [];
  page.on('request', request => { if (request.method() === 'POST') sent.push([new URL(request.url()).pathname, request.postDataJSON()]); });
  await less.click();
  assert.equal(await less.getAttribute('aria-disabled'), 'true');  // none at all is a choice too
  const field = limits.getByRole('spinbutton', { name: 'Постов в X AI Singularity в день' });
  for (const wrong of ['', '4', '1.5']) {
    await field.fill(wrong);
    assert.match(await page.locator('#media-lanes-help').innerText(), /X AI Singularity: можно от 0 до 3/);
    await save.click();
    assert.match(await page.locator('#media-settings-status').innerText(), /Проверь числа/);
  }
  await field.fill('2');
  await page.route('**/schedule/x-ai', route => route.request().method() === 'POST' ? route.fulfill({ status: 503, json: {} }) : route.fallback());
  await save.click();
  await limits.getByText('Не сохранилось. Попробуй ещё раз.').waitFor();
  await page.unroute('**/schedule/x-ai');
  await shot('limits-1440');
  await save.click();
  await limits.waitFor({ state: 'hidden' });
  assert.deepEqual(sent, [['/api/media/factory/schedule', { per_day: 0 }], ['/api/media/factory/schedule/x-ai', { per_day: 2 }], ['/api/media/factory/schedule/x-ai', { per_day: 2 }]]);
  await page.locator('[data-mc-net-only="x"]').click();
  await plan.getByRole('button', { name: /Art: 1, AI: 2 в день/ }).click();
  assert.equal(await page.evaluate(() => document.activeElement.id), 'media-per-day-x');
  // A queue that stops answering while the window is open is not a change of its number.
  assert.deepEqual(await page.evaluate(() => {
    const was = mediaScheduleData['x-ai'];
    mediaScheduleData['x-ai'] = { state: 'unavailable' };
    const body = mediaSettingsBody();
    mediaScheduleData['x-ai'] = was;
    return body;
  }), {});
  await page.keyboard.press('Escape');
  await page.locator('[data-mc-net-only=""]').click();
  await shot('console-1440');

  // «Лента»: the post stands under its own account, the Art Euphoria column does not have it.
  await page.locator('[data-mc-view="feed"]').click();
  const column = label => page.locator(`#mc-feed-columns > [aria-label="${label}"]`);
  await column('AI Singularity, X').getByText('AI text for X').waitFor();
  assert.equal(await column('Art Euphoria, X').getByText('AI text for X').count(), 0);
  assert.match(await column('AI Singularity, X').innerText(), /@ai_singularitx/);
  assert.match(await column('AI Singularity, X').innerText(), /Draft for the connected account/);
  assert.match(await column('AI Singularity, Instagram').innerText(), /Вышло раньше/);
  assert.equal(await page.locator('#mc-feed-columns').getByText('не подключён').count(), 0);
  await shot('feed-1440');

  // «Неделя»: a free time says which accounts it is free for, and the form offers all of them.
  await page.locator('[data-mc-view="week"]').click();
  assert.equal(await page.locator('#mc-calendar .mc-date .mc-entry:visible', { hasText: 'Одинаковый заголовок' }).count(), 2);
  assert.equal(await page.locator('#mc-calendar .mc-week .mc-free').last().getAttribute('title'), 'Свободно: Art Euphoria в Instagram и X, AI Singularity в Instagram и X');
  await shot('week-1440');
  await page.locator('#mc-new').click();
  assert.deepEqual(await dialog.getByRole('radio').evaluateAll(all => all.map(one => one.ariaLabel)), ['Art Euphoria · Instagram', 'Art Euphoria · X', 'AI Singularity · Instagram', 'AI Singularity · X']);
  assert.equal(await dialog.getByRole('radio', { checked: true }).getAttribute('aria-label'), 'Art Euphoria · Instagram');
  assert.match(await dialog.locator('[data-mc-files]').innerText(), /^Instagram берёт от 2 до 10/);
  const picture = { name: 'a.png', mimeType: 'image/png', buffer: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==', 'base64') };
  await dialog.getByLabel('Картинки по порядку').setInputFiles(Array(5).fill(picture));
  assert.equal(await dialog.locator('.mc-thumbs img').count(), 5);
  await dialog.getByLabel('AI Singularity · X').check();
  assert.match(await dialog.locator('[data-mc-limit]').innerText(), /\/ 280/);
  assert.equal(await dialog.locator('[data-mc-files].is-bad').innerText(), 'X берёт от 1 до 4. Сейчас 5.');
  await dialog.getByRole('button', { name: 'Отмена' }).click();
  assert.equal(await dialog.isVisible(), false);
  // What is typed or chosen while the pictures are read does not change the post that was sent, and the answer names its account.
  const planned = [];
  await page.route('**/schedule/x-ai', route => {
    if (route.request().method() !== 'POST') return route.fallback();
    planned.push(route.request().postDataJSON());
    return route.fulfill({ json: { id: 901, due_at: '2030-01-02T18:00:00.000000+00:00' } });
  });
  await page.locator('#mc-new').click();
  await dialog.getByLabel('AI Singularity · X').check();
  await dialog.getByLabel('Название для себя').fill('Быстрый пост');
  await dialog.getByLabel('Текст поста').fill('Текст в момент нажатия');
  await dialog.getByLabel('Картинки по порядку').setInputFiles([picture]);
  await page.evaluate(() => {
    const form = document.querySelector('[data-mc-compose]');
    form.requestSubmit();
    form.text.value = 'Дописано позже';
    form.text.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await page.getByText(/^Правка после нажатия не вошла: открой пост и поправь\. В плане, AI Singularity в X: .*19:00/).waitFor();
  assert.deepEqual(planned.map(body => [body.caption, /^[0-9a-f]{32}$/.test(body.idempotency_key)]), [['Текст в момент нажатия', true]]);
  await page.unroute('**/schedule/x-ai');
  // A network nobody plans by hand does not take the button away.
  await page.locator('[data-mc-view="console"]').click();
  for (const net of ['telegram', 'linkedin']) {
    await page.locator(`[data-mc-net-only="${net}"]`).click();
    await page.locator('#mc-new').click();
    assert.equal(await dialog.getByRole('radio').count(), 4, net);
    await page.keyboard.press('Escape');
  }
  await page.locator('[data-mc-net-only=""]').click();
  // The form stays inside the phone with the longest words its button can say.
  for (const width of [430, 390, 360, 320]) {
    await page.setViewportSize({ width, height: 844 });
    await page.evaluate(() => mcCompose(document.getElementById('mc-new'), '2030-09-29T21:00:00.000000+00:00'));
    for (const words of ['', 'Поставить на ближайшее свободное']) {
      if (words) await dialog.locator('.mc-btn.is-pri').evaluate((node, text) => { node.textContent = text; }, words);
      const wide = await page.evaluate(() => [...document.querySelectorAll('#media-post-dialog-list, #media-post-dialog-list *')]
        .filter(node => !node.closest('.cc-visually-hidden, svg') && (node.getBoundingClientRect().right > innerWidth + 1 || (node.matches('#media-post-dialog-list, .mc-btn, small') && node.scrollWidth > node.clientWidth + 1)))
        .map(node => node.className || node.tagName));
      assert.deepEqual(wide, [], `the form is wider than ${width}`);
    }
    await shot(`compose-${width}`);
    await page.keyboard.press('Escape');
  }
  await page.setViewportSize({ width: 1440, height: 900 });

  // Stopping it speaks to the queue of that account.
  await page.locator('[data-mc-view="console"]').click();
  sent.length = 0;
  await plan.getByText('AI пост для X').click();
  await dialog.getByRole('button', { name: 'Остановить' }).click();
  await page.waitForFunction(() => mcItems.some(item => item.title === 'AI пост для X' && item.state === 'stopped'));
  assert.equal(sent[0][0], '/api/media/factory/schedule/x-ai');
  await page.keyboard.press('Escape');

  // «Каналы»: Instagram has two rubrics now, each with its own queue and timetable.
  await page.locator('[data-mc-view="channels"]').click();
  await page.evaluate(() => mediaShowChannel('instagram'));
  const list = page.locator('#media-publication-list > .media-card:visible');
  const all = await list.count();
  await page.locator('[data-media-stream="singularity"]').click();
  assert((await list.allInnerTexts()).every(text => /AI|Вышло раньше/.test(text)), await list.allInnerTexts());
  assert((await list.count()) >= 2 && (await list.count()) < all);
  await page.locator('#media-publication-tools > summary').click();
  assert.equal(await page.locator('#media-publish-schedule-title').innerText(), 'AI Singularity · Instagram');
  await page.locator('[data-media-stream="art"]').click();
  assert.equal(await page.locator('#media-publish-schedule-title').innerText(), 'Art Euphoria · Instagram');
  assert(!(await list.allInnerTexts()).some(text => text.includes('AI Singularity')));

  // On a phone the numbers fit.
  await page.locator('[data-mc-view="console"]').click();
  for (const width of [390, 320]) {
    await page.setViewportSize({ width, height: 844 });
    await page.locator('#mc-settings').click();
    assert(await page.locator('#media-settings-form').evaluate(node => node.scrollWidth <= node.clientWidth), `the numbers overflow at ${width}`);
    assert(await rows.locator('h4').evaluateAll(nodes => nodes.every(node => node.scrollWidth <= node.clientWidth)), `a network name is cut at ${width}`);
    await field.scrollIntoViewIfNeeded();
    await shot(`limits-${width}`);
    await page.keyboard.press('Escape');
    // Every word of the network bar stays whole and in its line.
    const bar = await page.locator('#mc-nets button').evaluateAll(nodes => nodes.map(node => ({
      top: node.querySelector('.mc-net')?.getBoundingClientRect().top,
      cut: [...node.querySelectorAll('b, small')].some(word => word.scrollWidth > word.clientWidth + 1 || word.getBoundingClientRect().right > node.getBoundingClientRect().right + 1),
    })));
    assert.equal(new Set(bar.map(({ top }) => top).filter(Boolean)).size, 1, `the signs left their line at ${width}`);
    assert.deepEqual(bar.filter(({ cut }) => cut), [], `a word of the bar is cut at ${width}`);
  }

  // One project without access is named, the other is not blamed for it.
  await page.route('**/schedule/x-ai', async route => { const response = await route.fetch(); await route.fulfill({ json: { ...await response.json(), provider_configured: false } }); });
  await page.evaluate(() => mediaScheduleLoad(mediaScheduleGuard));
  await page.locator('#mc-alert').getByText('AI Singularity в X сейчас не выходит: нет доступа к Buffer').waitFor();
  assert(!(await page.locator('#mc-alert').innerText()).includes('Art Euphoria'));
  assert.deepEqual(errors, []);
  await browser.close();
})().catch(error => { console.error(error); process.exit(1); });
"""


ACCESS_EXPIRY = r"""
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const [url] = process.argv.slice(2);
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, locale: 'ru-RU' });
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.clock.install();
  const login = new URL('/sign-in', url);
  login.hostname = 'localhost';
  let state = 'ready';
  let probes = 0;
  await page.route('**/sign-in', route => route.fulfill({ contentType: 'text/html', body: 'Sign in' }));
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/site-version' && state !== 'ready') probes++;
    if (state === 'expired') return route.fulfill({ status: 302, headers: { location: login.href } });
    if (state === 'unavailable' && path.startsWith('/api/media/')) return route.fulfill({ status: 503, json: {} });
    return route.continue();
  });
  const notice = page.locator('#cc-access-notice');
  const message = 'Вход на сайт истёк. Войди снова — данные появятся.';
  const mediaWarnings = [
    page.locator('#mc-alert').getByText(/План загрузился не весь/),
    page.locator('#mc-alert').getByText(/Список вышедших постов не обновился/),
    page.locator('#media-state').filter({ hasText: 'Новости и расписание временно недоступны.' }),
  ];
  const refresh = () => page.evaluate(() => mediaLoad());
  const mediaSettled = () => page.waitForFunction(() => !mediaLoading && !mediaScheduleBusy);
  await page.goto(url);
  await page.locator('[data-mc-col="out"]').getByText('Вышедшая новость').waitFor();
  await mediaSettled();
  assert(!await notice.isVisible());

  state = 'unavailable';
  await refresh();
  for (const warning of mediaWarnings) await warning.waitFor();
  assert(!await notice.isVisible());
  assert.equal(probes, 0, 'HTTP errors do not trigger a sign-in probe');

  state = 'expired';
  await refresh();
  await notice.waitFor();
  assert.equal(await page.getByText(message, { exact: true }).count(), 1);
  for (const warning of mediaWarnings) {
    assert.equal(await warning.count(), 1);
    assert(!await warning.isVisible());
  }
  await refresh();
  assert.equal(probes, 1, 'concurrent and repeated API failures share one probe');

  await page.setViewportSize({ width: 390, height: 844 });
  await page.evaluate(() => {
    document.documentElement.dataset.theme = 'dark';
    showSection('tasks');
  });
  const button = notice.getByRole('button', { name: 'Войти снова' });
  assert(await button.isVisible());
  const box = await notice.boundingBox();
  assert(box.x >= 0 && box.x + box.width <= 390 && box.y + box.height <= 844);

  state = 'ready';
  await page.evaluate(() => showSection('media'));
  await refresh();
  await notice.waitFor({ state: 'hidden' });
  await page.locator('[data-mc-col="out"]').getByText('Вышедшая новость').waitFor();

  await page.clock.fastForward(31000);
  state = 'expired';
  await refresh();
  await notice.waitFor();
  state = 'ready';
  await button.focus();
  const before = page.url();
  const [navigation] = await Promise.all([page.waitForNavigation(), page.keyboard.press('Enter')]);
  assert.equal(navigation?.url(), before, 'the button reloads the document on the current tab');
  await mediaSettled();
  assert(!await notice.isVisible());
  assert.deepEqual(errors, []);
  await browser.close();
})().catch(error => { console.error(error); process.exit(1); });
"""


SCHEDULE_RETRY = r"""
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const [url] = process.argv.slice(2);
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, locale: 'ru-RU' });
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const start = Date.now();
  await page.clock.install({ time: new Date(start) });
  await page.clock.pauseAt(new Date(start + 1_000));
  const schedule = /\/api\/media\/factory\/schedule\/x$/;
  let failure = '';
  await page.route(schedule, route => {
    if (failure === 'network') return route.abort();
    if (failure === 'server') return route.fulfill({ status: 503, json: {} });
    return route.continue();
  });
  const warning = page.locator('#mc-alert').getByText(/План загрузился не весь/);
  const next = page.locator('#mc-next').getByText('Следующий пост', { exact: true });
  const poll = () => page.evaluate(() => mediaScheduleLoad(mediaScheduleGuard));

  await page.goto(url);
  await next.waitFor();
  failure = 'network';
  await poll();
  assert(await next.isVisible());
  assert(!await warning.isVisible());

  // The next two attempts fail too. Neither failure renews the last successful timestamp.
  failure = 'server';
  for (const delay of [5_000, 15_000]) {
    const retry = page.waitForResponse(response => schedule.test(response.url()) && response.status() === 503);
    await page.clock.runFor(delay);
    await retry;
    assert(!await warning.isVisible());
  }
  await page.clock.setSystemTime(new Date(start + 182_000));
  await poll();
  await warning.waitFor();
  assert(!await next.isVisible());

  // A fresh page has no previous result, but can recover before the next regular poll.
  await page.reload();
  await warning.waitFor();
  failure = '';
  await page.clock.runFor(5_000);
  await next.waitFor();
  assert(!await warning.isVisible());
  assert.deepEqual(errors, []);
  await browser.close();
})().catch(error => { console.error(error); process.exit(1); });
"""


@unittest.skipUnless(has_playwright(), "Playwright and Chromium are needed to render Media")
class MediaConsoleTest(unittest.TestCase):
    def test_move_picker_shows_full_day_slots_only_for_posts_reserved_on_that_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = ConsoleServer(Path(tmp))
            self.addCleanup(server.close)
            schedule = media_schedule.validate_config({**server.configs["instagram"], "timezone": "America/New_York"})
            server.configs["instagram"] = schedule
            now = datetime.now(timezone.utc)
            slots = [slot for _, slot in media_schedule._calendar(schedule, now, 3)]
            for index, title in ((6, "Первый пост"), (7, "Второй пост"), (12, "Пост другого дня")):
                media_schedule.enqueue(schedule, {
                    "idempotency_key": f"quota-picker-{index}", "title": title, "caption": title,
                    "images": ["https://example.test/one.jpg", "https://example.test/two.jpg"],
                    "due_at": slots[index]["due_at"],
                }, db_path=server.db, now=now)
            get = server.get

            def route(path, query):
                if server.lane(path) == "instagram":
                    data = media_schedule.overview(schedule, db_path=server.db, now=now, per_day=2)
                    return 200, {**data, "state": "ready", "per_day": 2}
                return get(path, query)

            server.get = route
            script = Path(tmp) / "quota-picker.cjs"
            script.write_text(r"""
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const [url, sameDaySlot] = process.argv.slice(2);
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();
  page.setDefaultTimeout(8000);
  await page.goto(url);
  const dialog = page.locator('#media-post-dialog');
  const choices = async title => {
    await page.locator('[data-mc-col="plan"] .mc-open').filter({ hasText: title }).click();
    await dialog.getByRole('button', { name: 'Перенести', exact: true }).click();
    const picker = dialog.getByLabel('Новое время');
    await picker.waitFor();
    return picker.locator('option').evaluateAll(options => options.map(option => option.value));
  };
  assert((await choices('Первый пост')).includes(sameDaySlot));
  await page.keyboard.press('Escape');
  await dialog.waitFor({ state: 'hidden' });
  assert(!(await choices('Пост другого дня')).includes(sameDaySlot));
  await browser.close();
})().catch(error => { console.error(error); process.exit(1); });
""", encoding="utf-8")
            result = subprocess.run([shutil.which("node"), str(script), server.url, slots[11]["due_at"]],
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_expired_access_replaces_media_data_warnings_until_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = ConsoleServer(Path(tmp))
            self.addCleanup(server.close)
            server.add("x", "Запланированный пост", "Текст публикации", 1)
            script = Path(tmp) / "access-expiry.cjs"
            script.write_text(ACCESS_EXPIRY, encoding="utf-8")
            result = subprocess.run([shutil.which("node"), str(script), server.url],
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_schedule_poll_keeps_recent_data_and_retries_failed_lanes(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = ConsoleServer(Path(tmp))
            self.addCleanup(server.close)
            server.add("x", "Следующий пост", "Текст публикации", 1)
            server.linkedin = None
            script = Path(tmp) / "schedule-retry.cjs"
            script.write_text(SCHEDULE_RETRY, encoding="utf-8")
            result = subprocess.run([shutil.which("node"), str(script), server.url],
                                    capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_owner_runs_every_channel_from_one_screen(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = ConsoleServer(Path(tmp))
            self.addCleanup(server.close)
            first = server.add("instagram", "Ночной дозор", "Текст про дозор <b>не тег</b>", 3)
            banned = server.add("x", "Запрещённая тема", "Текст, который не прошёл фильтр", 1)
            server.block(banned["id"], "editorial_topic_blocked")
            get = server.get

            def route(path, query):
                if path == "/deny":
                    server.denied = True
                    return 200, {}
                return get(path, query)
            server.get = route
            script = Path(tmp) / "console.cjs"
            script.write_text(SCRIPT, encoding="utf-8")
            result = subprocess.run([shutil.which("node"), str(script), server.url, server.slide],
                                    capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr)
            wanted = json.loads(result.stdout)["wanted"]

            queue = media_schedule.overview(server.configs["instagram"], db_path=server.db)["queue"]
            sent_now, = [row for row in queue if row["status"] == "queued"]
            self.assertEqual(sent_now["text"], "Поправленный текст")
            self.assertLessEqual(datetime.fromisoformat(sent_now["due_at"]), datetime.now(timezone.utc))
            self.assertNotEqual(sent_now["id"], first["id"])
            added, = [row for row in media_schedule.overview(server.configs["x"], db_path=server.db)["queue"]
                      if row["status"] == "queued"]
            self.assertEqual((added["title"], added["due_at"]), ("Новый пост из недели", wanted))
            self.assertEqual(sum("now_id" in body for _, body in server.requests), 1)

    def test_one_card_per_material_feed_by_account_and_honest_gaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = ConsoleServer(Path(tmp))
            self.addCleanup(server.close)
            for platform in ("instagram", "x"):
                server.add(platform, "Тройка", "Три брата и одна дорога", 3)
            server.queued = [{"id": "22222222-2222-4222-8222-222222222222", "title": "Опоздавшая новость",
                              "text": "Опоздавшая новость", "state": "queued", "due_at": server.at(-0.2)}]
            server.digest = {"id": "33333333-3333-4333-8333-333333333333", "editable": True,
                             "telegram": {"state": "draft", "text": "Дайджест понедельника"},
                             "linkedin": {"state": "draft", "text": "Monday digest"},
                             "x": {"state": "missing", "text": "", "reason": "no_english_version"}}
            get = server.get

            def route(path, query):
                if path == "/moved":
                    with sqlite3.connect(server.db) as conn:
                        conn.execute("UPDATE media_schedule_queue SET reason = 'send_failed' WHERE status = 'queued'")
                    conn.close()
                    return 200, {}
                return get(path, query)
            server.get = route
            script = Path(tmp) / "sources.cjs"
            script.write_text(SOURCES, encoding="utf-8")
            result = subprocess.run([shutil.which("node"), str(script), server.url, server.slide],
                                    capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_owner_input_survives_and_every_failure_is_told(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = ConsoleServer(Path(tmp))
            self.addCleanup(server.close)
            stuck = server.add("instagram", "Ждёт ссылку", "Ушёл, ссылку ещё ищем", 3)
            server.add("x", "Настоящий следующий", "Выйдет следующим", 1)
            with sqlite3.connect(server.db) as conn:
                now = datetime.now(timezone.utc)
                conn.execute("UPDATE media_schedule_queue SET status = 'sending', due_at = ?, claimed_at = ?, lease_until = ? WHERE id = ?",
                             (*[(now + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%S.%f+00:00") for h in (-2, -2, 1)], stuck["id"]))
            conn.close()
            server.digest = {"id": "33333333-3333-4333-8333-333333333333", "editable": True,
                             "telegram": {"state": "draft", "text": "Дайджест понедельника"}}
            server.more_digests = [{"id": "44444444-4444-4444-8444-444444444444", "editable": False,
                                    "telegram": {"state": "reconcile_required", "text": "Упавший дайджест", "due_at": server.at(-3)}},
                                   {"id": "55555555-5555-4555-8555-555555555555", "editable": False,
                                    "linkedin": {"state": "failed", "text": "Failed digest", "due_at": server.at(-3)}}]
            server.channel = [{"id": "66666666-6666-4666-8666-666666666666", "state": "failed", "text": "Упавший пост канала", "due_at": server.at(-5)},
                              {"id": "77777777-7777-4777-8777-777777777777", "state": "failed", "text": "Давний сбой", "due_at": server.at(-200)}]
            script = Path(tmp) / "input.cjs"
            script.write_text(OWNER_INPUT, encoding="utf-8")
            result = subprocess.run([shutil.which("node"), str(script), server.url, server.slide],
                                    capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_late_answers_keep_the_owners_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = ConsoleServer(Path(tmp))
            self.addCleanup(server.close)
            server.add("instagram", "Первый", "Первый, старый текст", 3)
            server.digest = {"id": "33333333-3333-4333-8333-333333333333", "editable": True,
                             "telegram": {"state": "draft", "text": "Дайджест понедельника"}}
            server.channel = [{"id": "66666666-6666-4666-8666-666666666666", "state": "reconcile_required",
                               "text": "Уходит сейчас", "due_at": server.at(-.001)}]
            script = Path(tmp) / "late.cjs"
            script.write_text(LATE_ANSWERS, encoding="utf-8")
            result = subprocess.run([shutil.which("node"), str(script), server.url],
                                    capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_two_projects_share_the_console_and_never_each_other(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = ConsoleServer(Path(tmp))
            self.addCleanup(server.close)
            server.configs.update({"instagram-ai": config("instagram", "ai_singularitinst"), "x-ai": config("x", "ai_singularitx")})
            server.numbers = {lane: {"per_day": 3 if lane == "x-ai" else 1, "max_per_day": 3} for lane in server.configs}
            server.previews = [{"platform": "x", "title": "Черновик", "account": "@ai_singularitx", "text": "Draft for the connected account"}]
            server.publications = [{
                "id": 8, "platform": "instagram_ai", "status": "published", "title": "Вышло раньше", "views": 5, "external_id": "ig8",
                "url": "https://www.instagram.com/p/AbC/", "excerpt": "Вышло раньше", "published_at": server.at(-3)}]
            server.add("x", "Одинаковый заголовок", "Один текст", 1)
            server.add("x-ai", "Одинаковый заголовок", "Один текст", 1)
            server.add("x-ai", "AI пост для X", "AI text for X", 1)
            server.add("instagram", "Кувшинки", "Моне", 2)
            server.add("instagram-ai", "AI карусель", "Как работает память модели", 2)
            script = Path(tmp) / "lanes.cjs"
            script.write_text(LANES_SCRIPT, encoding="utf-8")
            result = subprocess.run([shutil.which("node"), str(script), server.url, os.environ.get("CONSOLE_SHOTS", "")],
                                    capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_channel_cards_say_what_the_console_says(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = ConsoleServer(Path(tmp))
            self.addCleanup(server.close)
            server.silent, server.told = True, False
            server.add("instagram", "Карусель", "Текст карусели", 3)
            old = server.add("instagram", "Старый отменённый", "Его время давно прошло", 2)
            with sqlite3.connect(server.db) as conn:
                past = (datetime.now(timezone.utc) - timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")
                conn.execute("UPDATE media_schedule_queue SET status = 'cancelled', due_at = ? WHERE id = ?", (past, old["id"]))
            conn.close()
            stopped, = [row for row in media_schedule.overview(server.configs["instagram"], db_path=server.db)["queue"]
                        if row["id"] == old["id"]]
            self.assertIn("restore", stopped["actions"])
            server.add("x", "Уже в очереди", "Уже в очереди, текст поста", 1)
            server.previews.append({"platform": "x", "title": "Уже в очереди", "account": "@art_test", "text": "Уже в очереди, текст поста"})
            server.channel = [{"id": "66666666-6666-4666-8666-666666666666", "state": "scheduled",
                               "text": "Пост канала", "due_at": server.at(2)}]
            get = server.get

            def route(path, query):
                server.queued = [{"id": "22222222-2222-4222-8222-222222222222", "title": "Сегодняшняя новость", "text": "Сегодняшняя новость",
                                  "state": "sent", "due_at": server.at(-1)}] if server.told else []
                return get(path, query)
            server.get = route
            script = Path(tmp) / "channels.cjs"
            script.write_text(CHANNEL_CARDS, encoding="utf-8")
            result = subprocess.run([shutil.which("node"), str(script), server.url],
                                    capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_owner_sees_one_network_and_sets_its_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = ConsoleServer(Path(tmp))
            self.addCleanup(server.close)
            for platform in ("instagram", "x"):
                server.add(platform, "Ночной дозор", "Текст про дозор", 2)
                server.add(platform, "Долгая карусель", "Много слайдов", 3)
                server.add(platform, "Третий пост подряд", "Ещё один пост того же канала", 2)
            banned = server.add("x", "Запрещённая тема", "Текст, который не прошёл фильтр", 1)
            server.block(banned["id"], "editorial_topic_blocked")
            server.publications.append({
                "id": 9, "platform": "telegram", "metric_label": "просмотры", "status": "published", "title": "Пост в канале",
                "excerpt": "Первая строка.\nВторая строка <i>как есть</i>", "external_id": "technoosingularity/5",
                "url": "https://t.me/technoosingularity/5", "published_at": server.at(-1), "thumbnail_url": "https://cdn4.telesco.pe/file/own.jpg",
                "views": 41, "delta": 6, "ratio": 1.46, "log2Score": .54, "bar": .3})
            server.limit = server.bot = server.stories = 0
            hours = ["09:00", "13:00", "15:00", "17:00", "20:00", "22:00"]
            # Before the first free time of the test calendar, whatever the clock says now.
            first = min(row["due_at"] for row in media_schedule.overview(server.configs["instagram"], db_path=server.db)["queue"])
            next_at = datetime.now(timezone.utc) + (datetime.fromisoformat(first) - datetime.now(timezone.utc)) / 2
            clock = next_at.astimezone(media_schedule.ZoneInfo("Europe/Paris")).strftime("%H:%M")
            get = server.get

            def route(path, query):
                if path == "/api/media/factory/item":
                    return 200, {"publication": server.publications[-1], "materials": [], "related": [], "snapshots": [
                        {"captured_at": server.at(-.9), "views": 22, "delta": None}, {"captured_at": server.at(-.5), "views": 35, "delta": 13},
                        {"captured_at": server.at(-.1), "views": 41, "delta": 6}]}
                answer = get(path, query)
                if path == "/api/media/linkedin":
                    answer[1]["schedule"]["settings"] = {
                        "posts_per_day": 5, "slots": 3, "telegram_posts_per_day": server.limit or 6, "telegram_posts_per_day_set": server.limit > 0,
                        "max_telegram_posts_per_day": 6, "telegram_hours": ["00:00", clock, "23:59"], "telegram_next_at": [next_at.isoformat(), None, server.at(-3)][server.bot],
                        "telegram_hours_by_count": {str(n): [hours[i * 6 // n] for i in range(n)] for n in range(1, 7)}} if server.limit >= 0 else {"posts_per_day": 5, "slots": 3}
                    if server.stories:
                        picture = ["https://news.example/1.svg", "https://news.example/broken.svg", "http://news.example/1.svg"][server.stories - 1]
                        answer[1]["schedule"]["telegram_next_stories"] = [None, {"at": "soon", "title": "Без времени"}, {
                            "at": next_at.isoformat(), "title": "Новость <img src=x onerror=window.hacked=1>", "text": "Текст будущего поста", "written": False,
                            "source": "Example", "url": "https://news.example/story", "image_url": picture},
                            {"at": server.at(40), "title": "Чужое время", "text": "", "written": True, "source": "Example", "url": None, "image_url": None}]
                return answer
            server.get = route
            script = Path(tmp) / "networks.cjs"
            script.write_text(NETWORKS, encoding="utf-8")
            result = subprocess.run([shutil.which("node"), str(script), server.url, next_at.isoformat()],
                                    capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
