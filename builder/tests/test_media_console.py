"""The «Пульт» of Media in a real browser, over the real queue code. Nothing is ever sent."""

import base64
import json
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


def config(platform):
    return media_schedule.validate_config(
        {"account": "art_test", "timezone": "Europe/Paris", "week": WEEK, "platform": platform}, platform=platform)


class ConsoleServer:
    """The page, the real schedule module on a temporary database, and stand-ins for the news service."""

    def __init__(self, folder: Path, slide: bytes = PNG):
        self.db = folder / "factory.db"
        self.slide = base64.b64encode(slide).decode()
        self.configs = {name: config(name) for name in ("instagram", "x")}
        self.linkedin = "draft"
        self.requests = []
        self.denied = False
        self.ready = True
        self.publications = [{
            "id": 7, "platform": "linkedin", "status": "published", "title": "Вышедшая новость", "views": 120,
            "external_id": "linkedin:old", "url": "https://www.linkedin.com/feed/update/urn:li:share:7/",
            "excerpt": "Вышедшая новость", "published_at": self.at(-3),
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
    def at(hours):
        return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()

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
        if path == "/api/media/linkedin":
            post = {"id": LINKEDIN_ID, "title": "Новость для LinkedIn", "text": "Новость для LinkedIn целиком", "preview": {}}
            return 200, {"state": "ready", "news": [], "comments": None,
                         "schedule": {"posts": [], "upcoming_slots": [], "budget": {}, "settings": {}, "slots": []},
                         "today": {"drafts": [{**post, "next_slot": self.at(30)}] if self.linkedin == "draft" else [],
                                   "cancelled": [post] if self.linkedin == "cancelled" else [],
                                   "queued": [], "channel": [], "handoff_minutes": 15}}
        if path == "/api/media/factory":
            return 200, {"state": "ready", "platforms": [], "publications": self.publications,
                         "editorial_previews": self.previews}
        if path == "/api/media/factory/schedule/image":
            found = media_schedule.image(self.configs[query["platform"]], query["id"], query["n"], db_path=self.db)
            return (200, *found) if found else (404, {"error": "image_not_found"})
        if path in ("/api/media/factory/schedule", "/api/media/factory/schedule/x"):
            schedule = self.configs["x" if path.endswith("/x") else "instagram"]
            return 200, {**media_schedule.overview(schedule, db_path=self.db, provider_configured=self.ready),
                         "state": "ready", "worker_online": True, "provider_configured": self.ready, "editorial_filter": True}
        return 404, {}

    def post(self, path, body):
        if path.startswith("/api/media/linkedin/"):
            self.linkedin = {"cancel": "cancelled", "restore": "draft"}[path.rsplit("/", 1)[1]]
            return 200, {"id": LINKEDIN_ID, "state": self.linkedin}
        try:
            return 200, media_schedule.act(self.configs["x" if path.endswith("/x") else "instagram"], body, db_path=self.db)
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
  assert.match(await row('decide', 'Черновик без аккаунта').innerText(), /сам он не выйдет/);
  assert.match(await page.locator('#mc-next').innerText(), /выйдет само/);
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
  await dialog.getByLabel('Куда').selectOption('x');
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
  for (const width of [390, 820]) {
    await page.setViewportSize({ width, height: 844 });
    await page.locator('[data-mc-tab="plan"]').click();
    await row('plan', 'Новость для LinkedIn').waitFor();
    assert(!await column('out').isVisible());
    const state = await page.evaluate(() => ({
      wide: document.documentElement.scrollWidth - innerWidth,
      small: [...document.querySelectorAll('#mc button, #mc a, #mc-views button')]
        .filter(node => node.offsetParent && node.getBoundingClientRect().height < 43.5).map(node => node.outerHTML.slice(0, 90)),
    }));
    assert(state.wide <= 0, `horizontal scroll at ${width}`);
    assert.deepEqual(state.small, []);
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


@unittest.skipUnless(has_playwright(), "Playwright and Chromium are needed to render Media")
class MediaConsoleTest(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
