"""Агенты → Сейчас and День (Max 2026-12-14): his two pictures over the sessions open on his Macs."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

BUILDER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BUILDER))

import live_sessions_collector as collector  # noqa: E402
from dashboard_builder.live_sessions import projection  # noqa: E402
from test_media_publication_feed import has_playwright  # noqa: E402

PAGE = BUILDER / "mac-mini-dashboard" / "index.html"
ASSET = "/dashboard-assets/hokusai-red-fuji.webp"
# Three o'clock in Paris.
NOW = datetime(2026, 12, 14, 14, 0, tzinfo=timezone.utc)


def at(hours: float) -> str:
    """A moment of that Paris day: 9.5 is half past nine."""
    return collector.iso_z(datetime(2026, 12, 13, 23, 0, tzinfo=timezone.utc) + timedelta(hours=hours))


class SpanTests(unittest.TestCase):
    """A session stays open for days: «День» draws only the hours it had steps in."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.log = Path(temp.name) / "c1a2b3c4-0000.jsonl"
        self.since = datetime(2026, 12, 13, 23, 0, tzinfo=timezone.utc)

    def add(self, *hours, end="\n"):
        with self.log.open("a", encoding="utf-8") as handle:
            for hour in hours:
                handle.write(json.dumps({"type": "user", "timestamp": at(hour).replace("Z", ".123Z")}, separators=(",", ":")) + end)

    def spans(self, known=None):
        return collector.work_spans(self.log, self.since, known)

    def test_a_pause_ends_a_stretch_and_yesterday_is_left_out(self):
        self.add(-8, -7.9, 9, 9.2, 9.4, 11, 11.1)
        self.assertEqual(self.spans()["spans"], [[at(9), at(9.4)], [at(11), at(11.1)]])

    def test_only_what_was_added_is_read_again(self):
        self.add(9, 9.2)
        first = self.spans()
        self.assertEqual(first["offset"], self.log.stat().st_size)
        self.add(9.4, 12)
        with patch.object(collector, "STAMP_RE", wraps=collector.STAMP_RE) as pattern:
            second = self.spans(json.loads(json.dumps(first)))
        self.assertEqual(pattern.findall.call_count, 2)
        self.assertEqual(second["spans"], [[at(9), at(9.4)], [at(12), at(12)]])
        self.assertEqual(self.spans(second), second)

    def test_a_line_still_being_written_waits_for_its_end(self):
        self.add(9)
        self.add(9.1, end="")
        first = self.spans()
        self.assertEqual(first["spans"], [[at(9), at(9)]])
        with self.log.open("a", encoding="utf-8") as handle:
            handle.write("\n")
        self.assertEqual(self.spans(first)["spans"], [[at(9), at(9.1)]])

    def test_a_rewritten_log_and_a_broken_state_start_over(self):
        self.add(9, 12)
        for known in ({"offset": 10**9, "spans": [[at(1), at(2)]]}, {"offset": "1", "spans": []}, [], {"offset": 5},
                      {"offset": 0, "spans": [1]}, {"offset": 0, "spans": [None, ["a"], [None, 7]]}):
            self.assertEqual(self.spans(known)["spans"], [[at(9), at(9)], [at(12), at(12)]], known)

    def test_quoted_times_of_a_tool_result_do_not_count(self):
        self.log.write_text(json.dumps({"timestamp": at(9), "content": json.dumps({"timestamp": at(13)}, separators=(",", ":"))},
                                       separators=(",", ":")) + "\n", encoding="utf-8")
        self.assertEqual(self.spans()["spans"], [[at(9), at(9)]])

    def test_the_page_gets_only_whole_stretches(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = {"id": "one", "tool": "claude", "state": "working", "last_at": at(14.9), "title": "t", "project": "p",
                       "spans": [[at(9), at(10)], [at(12), at(11)], ["<b>", at(12)], [at(13)], None, [at(14), at(14.9)]]}
            (Path(tmp) / "mac-mini.json").write_text(json.dumps({"machine": "mac-mini", "collected_at": at(15), "sessions": [
                session, {**session, "id": "old", "spans": None}]}))
            found = {s["id"]: s["spans"] for s in projection(Path(tmp), NOW)["sessions"]}
        self.assertEqual(found, {"one": [[at(9), at(10)], [at(14), at(14.9)]], "old": []})


def session(sid, state, title, last, spans=(), **extra):
    return {"id": sid, "tool": "claude", "app": "Терминал", "title": title, "project": "без проекта", "branch": None, "state": state,
            "started_at": at(-40), "last_at": at(last), "reply": None, "need": None, "quiet": state == "done", "link": None,
            "resume": f"claude --resume {sid}", "machine": "MacBook Pro", "spans": [[at(a), at(b)] for a, b in spans], **extra}


LONG = "Оченьдлинноеназваниесессиибезпробелов" * 3
SESSIONS = [
    # Claude's long step looks like a question, so a real question stands first.
    session("perm", "approve", "OFFRYS PROD", 14.75, [(10.2, 14.75)], need="Разрешить команду: npm test", link="https://claude.ai/code/session_1"),
    session("ask", "waiting", "Ревью пульта #336", 14.5, [(14, 14.5)], need="Какой вариант **оставить**?", tool="codex", link="codex://threads/ask"),
    session("media", "working", "MEDIA CORP", 14.95, [(9.5, 11), (12.5, 14.95)], project="corp-media", reply="## Итог\n**Рисую** макеты, см. https://example.com/x `[скрыто]`"),
    session("long", "working", LONG, 14.98, [(14.9, 14.98)], reply=LONG),
    *[session(f"done-{n}", "done", f"Art Euphoria, пост {n}", 13 - n / 10, [(12.5 - n / 10, 13 - n / 10)], reply="Готово") for n in range(11)],
    session("yesterday", "done", "Вчерашняя", -2, reply="Готово вчера"),
    session("quiet", "waiting", "Затихшая", 9.2, [(9.1, 9.2)], need="Отвечать?", quiet=True),
]

SCRIPT = r"""
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
(async () => {
  const [url, now] = process.argv.slice(2);
  const browser = await chromium.launch();
  const context = await browser.newContext({ viewport: { width: 1480, height: 1000 }, timezoneId: 'Europe/Paris', reducedMotion: 'reduce' });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.clock.setFixedTime(new Date(now));
  const put = mode => page.request.get(`${url}set?${mode}`);
  const open = async (view = '&view=sessions') => { await page.goto(`${url}?tab=agents${view}`); await page.waitForFunction(() => liveSessionsData && !liveSessionsBusy);
    // The hours are fitted to the width right before a frame is painted.
    await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))); };
  const shot = async name => { if (process.env.CONSOLE_SHOTS) await page.screenshot({ path: `${process.env.CONSOLE_SHOTS}/agents-${name}.png`, fullPage: true }); };
  // Nothing leaves the screen and no word is cut in the middle by its own box.
  const slipped = () => page.evaluate(() => {
    const width = document.documentElement.clientWidth;
    const bad = document.documentElement.scrollWidth > width ? ['the page scrolls sideways'] : [];
    for (const node of document.querySelectorAll('#section-agents > *:not([hidden]) *')) {
      if (node.closest('svg, .agents-pipeline') || !node.checkVisibility()) continue;
      const box = node.getBoundingClientRect();
      const text = node.textContent.trim().slice(0, 30);
      if (box.width && (box.right > width + 1 || box.left < -1)) bad.push(`outside: ${node.className} ${text}`);
      if (node.matches('button, a, time, strong, summary, .ag-h, .ag-bar > span, .ag-clock') && node.scrollWidth > node.clientWidth + 1 && getComputedStyle(node).display !== 'inline') bad.push(`cut: ${node.className || node.tagName} ${text}`);
      if (node.matches('.ag-bar > span') && box.right > node.parentElement.getBoundingClientRect().right + 1) bad.push(`bar: ${text}`);
    }
    const hours = [...document.querySelectorAll('.ag-hours > *')].filter(node => node.checkVisibility({ visibilityProperty: true })).map(node => node.getBoundingClientRect()).sort((a, b) => a.left - b.left);
    hours.forEach((box, at) => { if (at && box.left < hours[at - 1].right) bad.push('hours stand on each other'); });
    return bad;
  });

  // The page opens on «День», the one Max liked more.
  await open('');
  assert.equal(await page.locator('.ag-day').isVisible() && await page.locator('#agents-sessions').isHidden(), true);

  // «Сейчас»: the question first, what it asks, the way into it.
  await open();
  const hero = page.locator('.ag-hero');
  assert.equal(await hero.locator('h3').innerText(), 'Ревью пульта #336');
  assert.match(await hero.locator('.mc-next-head').innerText(), /Ждёт тебя\s*30\s*мин/);
  assert.equal(await hero.locator('.ag-need').innerText(), 'Какой вариант оставить?');
  assert.equal(await hero.getByRole('link').getAttribute('href'), 'codex://threads/ask');
  assert.deepEqual(await hero.locator('.mc-next-more b').allInnerTexts(), ['OFFRYS PROD', 'MEDIA CORP', await page.evaluate(() => liveSessionsData.sessions[3].title)]);
  assert.deepEqual(await page.locator('.ag-h').allInnerTexts().then(all => all.map(text => text.replace(/\s+/g, ' '))), ['Работают 2', 'Ещё ждёт тебя 1', 'Готово сегодня 11']);
  const side = page.locator('.ag-side .ag-row');
  assert.match(await side.nth(0).innerText(), /MEDIA CORP\s+Итог Рисую макеты, см\. …\s+2.ч.30.мин/);
  assert.match(await side.nth(2).innerText(), /OFFRYS PROD\s+Просит разрешить команду\s+15.мин/);
  // The signs are those of the projects; a session of no project shows who works in it.
  assert.deepEqual(await side.locator('.ag-logo').evaluateAll(all => all.map(node => node.dataset.logo || node.firstChild.dataset.tool)), ['GRACHEV AI STUDIO', 'claude', 'Offrys']);
  // Max 28.12 «один стиль на все вкладки»: no painting behind «Сейчас», the same warm page as «Сегодня».
  assert.equal(await page.evaluate(() => getComputedStyle(document.getElementById('section-agents'), '::before').backgroundImage), 'none');
  // A row and «Что просит» open the window of their own session.
  await hero.getByRole('button', { name: 'Что просит' }).click();
  assert.equal(await page.locator('#cc-info-title').innerText(), 'Ревью пульта #336');
  await page.keyboard.press('Escape');
  await side.nth(2).click();
  assert.match(await page.locator('#cc-info-dialog').innerText(), /OFFRYS PROD[\s\S]*Разрешить команду: npm test/);
  await page.keyboard.press('Escape');
  // The list is drawn again every half a minute: what was unfolded and who holds the keyboard stay.
  const done = page.locator('.ag-done');
  assert.equal(await done.locator(':scope > .ag-row').count(), 5);
  await done.getByRole('button', { name: 'Показать ещё 6' }).click();
  await done.locator('summary').click();
  await side.nth(1).focus();
  await page.evaluate(() => liveSessionsLoad());
  await page.waitForFunction(() => !liveSessionsBusy);
  assert.equal(await done.locator(':scope > .ag-row').count(), 11);
  assert.deepEqual(await done.locator('.ag-rest .ag-text b').allInnerTexts(), ['Вчерашняя', 'Затихшая']);
  assert.equal(await page.evaluate(() => document.activeElement.dataset.agKey), 'ag-row:long');

  // «День»: every stretch on its hours, what waits reaches from its last step to the edge.
  await page.getByRole('button', { name: 'День', exact: true }).click();
  assert.deepEqual((await page.locator('.ag-sums > div').allInnerTexts()).map(text => text.replace(/\s+/g, ' ')), ['1 ждёт тебя 30 мин · ещё 1 под вопросом Открыть', '2 работают сейчас Claude 2', '11 закончили сегодня 5 ч 30 мин работы']);
  assert.equal(await page.locator('.ag-clock').innerText(), '15:00');
  const bars = title => page.locator('.ag-line').filter({ hasText: title }).locator('.ag-bar').evaluateAll(all => all.map(node => [Math.round(parseFloat(node.style.left)), Math.round(parseFloat(node.style.width)), node.innerText]));
  // Nine hours on the line, 09:00 to 18:00.
  assert.deepEqual(await bars('MEDIA CORP'), [[6, 17, '1 ч 30 мин'], [39, 27, '2 ч 27 мин']]);
  assert.deepEqual(await bars('OFFRYS PROD'), [[13, 51, '4 ч 33 мин'], [64, 36, 'Ждёт?']]);
  assert.deepEqual((await bars('Ревью пульта'))[1], [61, 39, 'Ждёт']);
  assert.deepEqual(await page.locator('.ag-line').filter({ hasText: 'MEDIA CORP' }).locator('small').allInnerTexts().then(all => all.map(text => text.replace(/\s/g, ' '))), ['Claude · MacBook Pro · corp-media', '3 ч 57 мин в 2 захода']);
  assert.match(await page.locator('.ag-line').filter({ hasText: 'OFFRYS PROD' }).innerText(), /Ждёт.15.мин · работал 4.ч.33.мин/);
  assert.equal(await page.locator('.ag-line').count(), 10);
  await page.getByRole('button', { name: 'Показать ещё 6' }).click();
  assert.equal(await page.locator('.ag-line').count(), 16);
  assert.equal(await page.locator('.ag-line').filter({ hasText: 'Вчерашняя' }).count(), 0);
  await page.locator('.ag-sums').getByRole('button', { name: 'Открыть' }).click();
  assert.equal(await page.locator('#agents-day').isHidden(), true);
  await hero.waitFor();

  for (const theme of ['light', 'dark']) {
    await page.evaluate(value => localStorage.setItem('command-center.theme.v3', value), theme);
    for (const width of [1480, 1180, 1024, 820, 760, 430, 360, 320]) {
      await page.setViewportSize({ width, height: 900 });
      for (const view of ['&view=sessions', '']) {
        await open(view);
        assert.deepEqual(await slipped(), [], `${theme} ${width} ${view}`);
        if ([1480, 430].includes(width)) await shot(`${theme}-${width}${view ? '' : '-day'}`);
      }
    }
  }

  // The hours never stand on each other or on the clock: not in the evening, not before midnight.
  await page.evaluate(value => localStorage.setItem('command-center.theme.v3', value), 'light');
  for (const at of ['2026-12-14T20:38:00Z', '2026-12-14T21:38:00Z', '2026-12-14T22:57:00Z']) {
    await page.clock.setFixedTime(new Date(at));
    for (const width of [1480, 1200, 1024, 821, 390, 320]) {
      await page.setViewportSize({ width, height: 900 });
      await open('');
      assert.deepEqual(await slipped(), [], `${at} ${width}`);
      assert.ok(await page.locator('.ag-hours > span').evaluateAll(all => all.filter(node => node.checkVisibility({ visibilityProperty: true })).length) > 1, `${at} ${width}: hours are drawn`);
    }
  }
  await page.clock.setFixedTime(new Date(now));

  // «Сегодня» calls Max only when an agent surely waits, and takes him to its question.
  const pill = page.locator('#mm-agents');
  const today = async mode => { await put(mode); await page.goto(url); await page.waitForFunction(() => liveSessionsData && !liveSessionsBusy); };
  for (const width of [1480, 820, 390, 320]) {
    await page.setViewportSize({ width, height: 900 });
    await today('all');
    assert.equal((await pill.innerText()).replace(/\s/g, ' '), '1 агент ждёт тебя ›');
    assert.deepEqual(await page.evaluate(() => { const box = document.getElementById('mm-agents').getBoundingClientRect(); return [document.documentElement.scrollWidth > innerWidth, box.left < 0 || box.right > innerWidth, box.height > 46]; }), [false, false, false], `pill ${width}`);
  }
  await pill.click();
  assert.equal(await hero.locator('h3').innerText(), 'Ревью пульта #336');
  // Nobody asked lately, but an old question is never called «никто не ждёт».
  await put('old');
  await open();
  assert.match(await hero.innerText(), /Новых вопросов нет[\s\S]*Давно без ответа: 1\. Открой «Затихли» ниже/);
  await open('');
  assert.match((await page.locator('.ag-sums > div').first().innerText()).replace(/\s+/g, ' '), /^0 ждут тебя давно без ответа 1$/);
  for (const mode of ['maybe', 'calm', 'denied', 'down']) { await today(mode); assert.equal(await pill.isHidden(), true, mode); }

  // Short finished checks do not crowd the day.
  await put('short');
  await open('');
  assert.deepEqual(await page.locator('.ag-line b').allInnerTexts(), ['MEDIA CORP', 'Пост 1', 'Пост 2']);
  await page.getByRole('button', { name: 'Показать ещё 4' }).click();
  assert.equal(await page.locator('.ag-line').count(), 7);

  // Nobody waits, nobody works, no answer, a stranger.
  await put('calm');
  await open();
  assert.match(await hero.innerText(), /Тебя никто не ждёт\s*2\s*работают\s*Ответ от тебя не нужен/);
  assert.equal(await hero.getByRole('button', { name: 'Что просит' }).count(), 0);
  await put('idle');
  await open();
  assert.match(await hero.innerText(), /11\s*готово\s*Сейчас никто не работает/);
  assert.match(await page.locator('#live-sessions').innerText(), /Нет связи с MacBook Pro/);
  await put('empty');
  await open();
  assert.equal(await page.locator('#live-sessions').innerText(), 'Сейчас ни одна сессия не открыта.');
  for (const [mode, text] of [['denied', 'Сессии видны только тебе, когда ты вошёл на сайт.'], ['down', 'Mac mini сейчас не отвечает. Попробую ещё раз через минуту.']]) {
    await put(mode);
    await open('');
    await page.getByText(text).waitFor();
  }
  assert.deepEqual(errors, []);
  await browser.close();
})().catch(error => { console.error(error); process.exit(1); });
"""

def card(title, project, hours, kind="pr", url="https://github.com/pirajoke/offrys/pull/1", **extra):
    return {"kind": kind, "title": title, "project": project, "tag": "Слит #1", "need": None, "where": "GitHub", "at": at(hours), "url": url, **extra}


BOARD = {"state": "ready", "sources": {"github": {"ok": True}, "sessions": {"machines": [{"label": "MacBook Pro", "fresh": True}]}}, "columns": [
    {"id": "wait", "title": "Ждёт тебя", "cards": [card("HQ FIXING", "t3-1", 14, "session", None, need="Разрешить команду: cd ~/x && git push")]},
    {"id": "work", "title": "В работе", "cards": [card("MEDIA CORP", "corp-media", 14, "session", None), card("Новый экран", "offrys", 13)]},
    {"id": "stuck", "title": "Застряло", "cards": [card("Старая правка", "agent-dashboard", -300), card("Offrys: правка стоит", "askyourgit", -50, "session", None)]},
    {"id": "done", "title": "Готово", "cards": [card("Экран входа", "offrys", 12), card("Ревью #677 на 8ed85d1", "HQ", 11, "session", None), card("<b>Письма</b>", "offrys", 10, url=None),
                                              card("Свой скрипт", "askyourgit", 9), card("Codex — ревью PR 12", "offrys", 8, "session", None), card("Независимое ревью PR 12", "offrys", 7, "session", None), card("Claude Code — проверка PR 12", "offrys", 7, "session", None), card("Code review screen of Offrys", "jarvis", -2), *[card(f"День {n}", "offrys", -24 * n) for n in range(2, 6)]]}]}

SYSTEM = r"""
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
(async () => {
  const [url, now] = process.argv.slice(2);
  const browser = await chromium.launch();
  const page = await (await browser.newContext({ viewport: { width: 1480, height: 1000 }, timezoneId: 'Europe/Paris', reducedMotion: 'reduce' })).newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.clock.setFixedTime(new Date(now));
  const tabs = page.locator('#cc-group-subnav button');
  const pressed = () => page.locator('#cc-group-subnav [aria-pressed="true"]').innerText();
  const back = page.locator('#cc-group-back');
  const words = async place => (await place.innerText()).replace(/\s+/g, ' ').trim();

  // Three tabs, «День» first; what was a tab opens from inside, and a way back stands above it.
  await page.goto(url);
  await page.locator('.cc-main-nav [data-group="system"]').click();
  assert.deepEqual(await tabs.allInnerTexts(), ['Агенты', 'Техника', 'Настройки']);
  assert.equal(await page.locator('#agents-day').isVisible() && await back.isHidden(), true);
  const more = page.locator('#live-more .ag-row');
  await page.waitForFunction(() => workBoardLast);
  assert.deepEqual([await more.count(), await words(more)], [1, '📚 История Что сделано, что не закончено: 3 ›']);
  await more.click();
  assert.deepEqual([await pressed(), await words(back)], ['Агенты', '‹ Агенты']);

  // One line for a project a day: no commands, no checks, no folders; what is not finished stands last.
  const board = page.locator('#work-board');
  assert.deepEqual(await board.locator('h3').allInnerTexts(), ['Сегодня', 'Вчера', 'Суббота, 12 декабря', 'Не закончено']);
  assert.deepEqual(await Promise.all((await board.locator('.ag-list').all()).map(words)), ['Offrys 2 Другое 1', 'Jarvis 1', 'Offrys 1', 'Offrys 2 Командный центр и штаб 1']);
  assert.doesNotMatch(await page.locator('#section-decisions').evaluate(node => node.textContent), /Разрешить команду|git push|MEDIA CORP|8ed85d1|PR 12|t3-1/);
  assert.match(await board.locator('.ag-list').nth(1).evaluate(node => node.textContent), /Code review screen of Offrys/);
  const opens = page.locator('#live-more b');
  for (const [count, text] of [[1, '1 решение ждёт тебя'], [3, '3 решения ждут тебя'], [5, '5 решений ждут тебя']]) {
    await page.evaluate(n => liveMoreRender(n), count);
    assert.equal((await opens.first().textContent()).replace(/\s/g, ' '), text);
  }
  await page.evaluate(() => liveMoreRender(0));
  const first = board.locator('details').first();
  await first.locator('summary').click();
  assert.deepEqual(await first.locator('li').allInnerTexts(), ['Экран входа', '<b>Письма</b>']);
  assert.equal(await first.locator('li a').count(), 1);
  // Drawn again every minute: what is open stays open, and the keyboard keeps its place.
  await page.evaluate(() => workBoardLoad(true));
  assert.equal(await first.evaluate(node => node.open && node.contains(document.activeElement)), true);
  await first.locator('a').focus();
  await page.evaluate(() => workBoardLoad(true));
  assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Экран входа');
  const earlier = board.getByRole('button', { name: 'Показать раньше' });
  await earlier.focus();
  await page.evaluate(() => workBoardLoad(true));
  assert.equal(await earlier.evaluate(node => node === document.activeElement), true);
  await earlier.click();
  assert.equal(await page.evaluate(() => document.activeElement.tagName), 'SUMMARY');
  assert.equal(await board.locator('h3').count(), 7);
  await back.click();
  assert.equal(await page.locator('#agents-day').isVisible() && await back.isHidden(), true);

  // SIM cards open from «Техника», the two reference pages from «Настройки»; old links still work.
  for (const [tab, name, section] of [['Техника', 'SIM-карты', 'telephony'], ['Настройки', /Архитектура/, 'architecture'], ['Настройки', /Кто за чем следит/, 'watchers']]) {
    await tabs.filter({ hasText: tab }).click();
    assert.equal(await page.evaluate(() => document.activeElement.textContent), tab);
    await page.locator('.section.active').getByRole('button', { name }).click();
    assert.deepEqual([await page.locator(`#section-${section}`).isVisible(), await pressed(), await words(back)], [true, tab, `‹ ${tab}`]);
    assert.equal(await page.evaluate(() => document.activeElement.id), 'cc-group-back');
  }
  // The menu opens the tab he was on, not the page inside it.
  await page.locator('.cc-main-nav [data-group="overview"]').click();
  await page.locator('.cc-main-nav [data-group="system"]').click();
  assert.equal(await page.locator('#section-rules').isVisible(), true);
  for (const link of ['tab=decisions', 'tab=agents&view=decisions', 'tab=agents&view=watchers', 'tab=watchers', 'tab=telephony', 'tab=architecture']) {
    await page.goto(`${url}?${link}`);
    assert.equal(await back.isVisible(), true, link);
  }
  // On a phone a page inside opens from its top, and the SIM button leaves the switch of the computers its width.
  await page.setViewportSize({ width: 390, height: 700 });
  await page.evaluate(() => { showSection('rules'); document.body.style.paddingBottom = '2000px'; scrollTo(0, 600); showSection('watchers'); });
  assert.equal(await page.evaluate(() => scrollY), 0);
  await page.evaluate(() => { document.body.style.paddingBottom = ''; showSection('machines'); });
  const box = place => page.locator(place).boundingBox();
  const [nav, archive, sim] = [await box('.cc-machine-nav'), await box('#machine-archive-open'), await box('.cc-machine-bar > .platform-archive-open')];
  assert.equal(nav.width + archive.width > 320 && sim.y >= nav.y + nav.height, true);
  for (const width of [1480, 820, 390, 320]) {
    await page.setViewportSize({ width, height: 900 });
    for (const section of ['agents', 'decisions', 'rules', 'watchers']) {
      await page.evaluate(name => showSection(name), section);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false, `${section} ${width}`);
      assert.equal(new Set(await tabs.evaluateAll(all => all.map(node => Math.round(node.getBoundingClientRect().top)))).size, 1, `tabs in one line ${width}`);
    }
  }
  assert.deepEqual(errors, []);
  await browser.close();
})().catch(error => { console.error(error); process.exit(1); });
"""


@unittest.skipUnless(has_playwright(), "Playwright and Chromium are needed to render Агенты")
class PageTests(unittest.TestCase):
    def test_now_and_day(self):
        self.run_page(SCRIPT)

    def test_three_tabs_and_a_plain_history(self):
        """Max 2026-12-15: «остальное три вкладки», «минимализм, упрости, а что не нужно убери»."""
        self.run_page(SYSTEM)

    def run_page(self, code):
        mode = ["all"]
        machines = [{"machine": "macbook-pro", "label": "MacBook Pro", "fresh": True, "collected_at": at(15)}]
        answers = {
            "all": (200, {"state": "ready", "sessions": SESSIONS, "machines": machines}),
            "calm": (200, {"state": "ready", "sessions": [s for s in SESSIONS if s["state"] in {"working", "done"}], "machines": machines}),
            "old": (200, {"state": "ready", "sessions": [SESSIONS[2], SESSIONS[-1]], "machines": machines}),
            "maybe": (200, {"state": "ready", "sessions": SESSIONS[:1], "machines": machines}),
            "short": (200, {"state": "ready", "machines": machines, "sessions": [SESSIONS[2], *[
                session(f"short-{n}", "done", f"Ревью {n}", 11 + n / 10, [(11 + n / 10 - .03, 11 + n / 10)]) for n in range(4)], *[
                session(f"post-{n}", "done", f"Пост {n}", 12, [(11 + n / 5, 12)]) for n in (1, 2)]]}),
            "idle": (200, {"state": "ready", "sessions": [s for s in SESSIONS if s["state"] == "done"], "machines": [{**machines[0], "fresh": False}]}),
            "empty": (200, {"state": "ready", "sessions": [], "machines": machines}),
            "denied": (401, {"state": "owner_required", "sessions": []}),
            "down": (503, {}),
        }

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                url = urlparse(self.path)
                status, body, mime = 503, b"{}", "application/json"
                if url.path == "/":
                    status, body, mime = 200, PAGE.read_bytes(), "text/html; charset=utf-8"
                elif url.path == ASSET:
                    status, body, mime = 200, (BUILDER / ASSET[1:]).read_bytes(), "image/webp"
                elif url.path == "/set":
                    mode[0], status = url.query, 200
                elif url.path == "/api/live-sessions":
                    status, body = answers[mode[0]][0], json.dumps(answers[mode[0]][1]).encode()
                elif url.path == "/api/work/board":
                    status, body = 200, json.dumps(BOARD).encode()
                self.send_response(status)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "agents.cjs"
            script.write_text(code, encoding="utf-8")
            result = subprocess.run([shutil.which("node"), str(script), f"http://127.0.0.1:{server.server_address[1]}/", at(15)],
                                    capture_output=True, text=True, timeout=180, env=os.environ)
        self.assertEqual(result.returncode, 0, result.stderr)


class WiringTests(unittest.TestCase):
    def test_the_painting_is_deployed_and_public(self):
        self.assertTrue((BUILDER / ASSET[1:]).is_file())
        self.assertIn(Path(ASSET).name, (BUILDER / "deploy_to_scripts.sh").read_text(encoding="utf-8"))
        self.assertIn(f'"{ASSET}"', (BUILDER / "dashboard-server-m4.py").read_text(encoding="utf-8"))
        self.assertIn(ASSET, PAGE.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
