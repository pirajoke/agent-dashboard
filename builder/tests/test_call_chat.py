"""«Спросить по звонку» (#374): live text, chats, routing, prompts, tasks and the /call page itself."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dashboard_builder import call_chat as cc
from dashboard_builder.call_page import PAGE

NOW = datetime(2026, 12, 16, 15, 0, 0, tzinfo=timezone.utc)
MID_A = 'a' * 32
MID_B = 'b' * 32
MID_C = 'c' * 32


def iso(when: datetime) -> str:
    return when.strftime('%Y-%m-%dT%H:%M:%SZ')


def live_file(folder: Path, name: str, *, session='2026-12-16T14:50:00Z', updated=NOW, recording=True, lines=None, **extra):
    folder.mkdir(parents=True, exist_ok=True)
    data = {'schema': 1, 'session': session, 'host': 'MacBook', 'app': 'Telegram', 'updated_at': iso(updated),
            'recording': recording, 'lines': lines if lines is not None else [{'t': '00:01', 'who': 'other', 'text': 'Привет'}]}
    data.update(extra)
    (folder / name).write_text(json.dumps(data), encoding='utf-8')


def meeting(mid, start, people=(), summary='', title='Встреча', transcript=None):
    return {'id': mid, 'title': title, 'start': start, 'end': '', 'duration_min': 20, 'primary': 'orange', 'sources': ['orange'],
            'app': 'Telegram', 'people': list(people), 'summary': summary,
            'transcripts': {'orange': transcript or []}, 'preview': summary[:40]}


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class RouteTests(unittest.TestCase):
    def test_manual_choice_wins(self):
        self.assertEqual(cc.route('haiku', 'Сделай полный разбор звонка', False), ('haiku', 'claude-haiku-5-5'))

    def test_auto(self):
        self.assertEqual(cc.route('auto', 'Сделай резюме по пунктам', True)[0], 'opus')
        self.assertEqual(cc.route('auto', 'Что он сейчас предложил?', True)[0], 'haiku')
        self.assertEqual(cc.route('auto', 'Что он сейчас предложил?', False)[0], 'sonnet')
        self.assertEqual(cc.route('auto', 'а' * 300, True)[0], 'opus')
        self.assertEqual(cc.route('gpt-9', 'Что он сказал?', False)[0], 'sonnet')  # unknown choice → auto


class LiveTests(Tmp):
    def test_fresh_recording_is_live_and_lines_are_cleaned(self):
        live_file(self.dir, 'MacBook.json', lines=[{'t': '00:01', 'who': 'me', 'text': ' Привет  '}, {'who': 'x', 'text': 'Да'},
                                                   {'text': ''}, 'junk', {'who': 'me', 'text': 5}])
        live = cc.read_live(self.dir, NOW + timedelta(seconds=5))
        self.assertTrue(live['recording'])
        self.assertEqual(live['key'], 'live-20261216T145000Z')
        self.assertEqual(live['lines'], [{'t': '00:01', 'who': 'me', 'text': 'Привет'}, {'t': '', 'who': 'other', 'text': 'Да'}])

    def test_silence_ends_recording_and_old_files_are_ignored(self):
        live_file(self.dir, 'MacBook.json')
        self.assertFalse(cc.read_live(self.dir, NOW + timedelta(seconds=cc.LIVE_FRESH_S + 1))['recording'])
        self.assertIsNone(cc.read_live(self.dir, NOW + timedelta(seconds=cc.LIVE_KEEP_S + 1)))

    def test_newest_valid_file_wins_and_odd_files_are_skipped(self):
        live_file(self.dir, 'a.json', session='2026-12-16T10:00:00Z', updated=NOW - timedelta(minutes=30))
        live_file(self.dir, 'b.json', session='2026-12-16T14:50:00Z', updated=NOW)
        live_file(self.dir, 'c.json', session='not-a-date', updated=NOW + timedelta(seconds=1))
        live_file(self.dir, 'd.json', schema=2, updated=NOW + timedelta(seconds=2))
        target = self.dir / 'elsewhere.json'
        live_file(self.dir.parent / (self.dir.name + '-x'), 'elsewhere.json', session='2026-12-16T14:59:00Z', updated=NOW + timedelta(seconds=3))
        os.symlink(self.dir.parent / (self.dir.name + '-x') / 'elsewhere.json', self.dir / 'e.json')
        try:
            live = cc.read_live(self.dir, NOW + timedelta(seconds=5))
        finally:
            shutil.rmtree(self.dir.parent / (self.dir.name + '-x'), ignore_errors=True)
        self.assertEqual(live['session'], '2026-12-16T14:50:00Z')
        self.assertFalse(target.exists())

    def test_missing_folder(self):
        self.assertIsNone(cc.read_live(self.dir / 'nope', NOW))


class RequestTests(unittest.TestCase):
    def test_targets(self):
        self.assertEqual(cc.parse_request({'question': ' Что? ', 'meeting': MID_A})['key'], MID_A)
        live = cc.parse_request({'question': 'Что?', 'live': '2026-12-16T14:50:00Z', 'upto': 3, 'model': 'opus'})
        self.assertEqual((live['kind'], live['key'], live['upto'], live['model']), ('live', 'live-20261216T145000Z', 3, 'opus'))
        self.assertIsNone(cc.parse_request({'question': 'Что?', 'live': '2026-12-16T14:50:00Z', 'upto': -1})['upto'])
        self.assertEqual(cc.parse_request({'question': 'Что?', 'scope': 'all', 'model': 'gpt'})['model'], 'auto')
        for bad in ({'question': '', 'meeting': MID_A}, {'question': 'Что?'}, {'question': 'Что?', 'meeting': '../x'},
                    {'question': 'Что?', 'live': '../../etc'}, []):
            with self.assertRaises(ValueError):
                cc.parse_request(bad)


class PromptTests(Tmp):
    def lines(self, n):
        return [{'t': f'00:0{i}', 'who': 'me' if i % 2 else 'other', 'text': f'фраза {i}'} for i in range(n)]

    def test_freeze_cuts_the_call_at_the_frozen_line(self):
        live = {'session': '2026-12-16T14:50:00Z', 'key': 'live-20261216T145000Z', 'app': 'Telegram', 'recording': True,
                'lines': self.lines(5)}
        request = cc.parse_request({'question': 'Что он сказал?', 'live': live['session'], 'upto': 2})
        prompt, is_live = cc.prompt_for(request, meetings=[], live=live, calls=[], chats=self.dir, now='сейчас')
        self.assertTrue(is_live)
        self.assertIn('[00:00] Собеседник: фраза 0', prompt)
        self.assertIn('[00:01] Макс: фраза 1', prompt)
        self.assertNotIn('фраза 2', prompt)
        self.assertIn('стоп-кадр', prompt)
        free = cc.parse_request({'question': 'Что он сказал?', 'live': live['session']})
        self.assertIn('фраза 4', cc.prompt_for(free, meetings=[], live=live, calls=[], chats=self.dir, now='x')[0])

    def test_a_gone_live_call_or_meeting_is_not_found(self):
        request = cc.parse_request({'question': 'Что?', 'live': '2026-12-16T14:50:00Z'})
        with self.assertRaises(LookupError):
            cc.prompt_for(request, meetings=[], live=None, calls=[], chats=self.dir, now='x')
        with self.assertRaises(LookupError):
            cc.prompt_for(cc.parse_request({'question': 'Что?', 'meeting': MID_A}), meetings=[], live=None, calls=[], chats=self.dir, now='x')

    def test_meeting_brings_past_meetings_with_the_same_person_and_their_open_steps(self):
        meetings = [meeting(MID_A, '2026-12-16T11:00:00Z', ['Влад'], 'Итог сегодня', transcript=[{'t': '01:00', 'who': 'Макс', 'text': 'Сумма 500'}]),
                    meeting(MID_B, '2026-12-10T11:00:00Z', ['влад'], 'Прошлый раз про Кипр'),
                    meeting(MID_C, '2026-12-12T11:00:00Z', ['Эрик'], 'Чужая встреча')]
        calls = [{'meeting_id': MID_B, 'date': '2026-12-10', 'steps': [{'text': 'Скинуть договор', 'done': False},
                                                                     {'text': 'Уже сделано', 'done': True}]}]
        prompt, live = cc.prompt_for(cc.parse_request({'question': 'Что обещал?', 'meeting': MID_A}), meetings=meetings,
                                     live=None, calls=calls, chats=self.dir, now='x')
        self.assertFalse(live)
        self.assertIn('[01:00] Макс: Сумма 500', prompt)
        self.assertIn('Прошлый раз про Кипр', prompt)
        self.assertIn('Скинуть договор', prompt)
        self.assertNotIn('Уже сделано', prompt)
        self.assertNotIn('Чужая встреча', prompt)

    def test_all_meetings_lists_recent_ones_and_open_steps(self):
        meetings = [meeting(MID_A, '2026-12-16T11:00:00Z', ['Влад'], 'Кипр'), meeting(MID_B, '2026-12-10T11:00:00Z', [], 'Старое')]
        calls = [{'title': 'Звонок с Владом', 'date': '2026-12-16', 'steps': [{'text': 'Скинуть договор', 'done': False}]}]
        prompt, _ = cc.prompt_for(cc.parse_request({'question': 'Мои задачи?', 'scope': 'all'}), meetings=meetings, live=None,
                                  calls=calls, chats=self.dir, now='x')
        self.assertLess(prompt.index('2026-12-16T11:00'), prompt.index('2026-12-10T11:00'))
        self.assertIn('Звонок с Владом: Скинуть договор', prompt)


class ChatTests(Tmp):
    def test_ask_stores_question_and_answer_with_the_routed_model(self):
        calls = []
        chat = cc.CallChat(lambda system, prompt, model: calls.append(model) or '**Да**, [ссылка](https://x.example)',
                           lambda: self.dir, clock=lambda: NOW.timestamp(), spawn=lambda work: work())
        request = cc.parse_request({'question': 'Что он сказал?', 'live': '2026-12-16T14:50:00Z', 'upto': 1})
        job = chat.ask(request, 'prompt', True)
        self.assertEqual((job['model'], calls), ('haiku', ['claude-haiku-5-5']))
        self.assertEqual(chat.get(job['id'])['answer'], '**Да**, ссылка')
        turns = cc.load_chat(self.dir, 'live-20261216T145000Z')
        self.assertEqual([(t['role'], t.get('upto'), t.get('model'), t.get('auto')) for t in turns],
                         [('user', 1, None, None), ('assistant', None, 'haiku', True)])
        self.assertEqual(os.stat(self.dir / 'live-20261216T145000Z.json').st_mode & 0o777, 0o600)

    def test_failure_is_a_reason_not_a_stored_answer(self):
        def boom(*_):
            raise RuntimeError('claude_limit: out')
        chat = cc.CallChat(boom, lambda: self.dir, spawn=lambda work: work())
        job = chat.ask(cc.parse_request({'question': 'Что?', 'meeting': MID_A}), 'p', False)
        self.assertEqual(chat.get(job['id']), {'state': 'failed', 'reason': 'limit', 'model': 'sonnet'})
        self.assertEqual([t['role'] for t in cc.load_chat(self.dir, MID_A)], ['user'])

    def test_busy_when_two_are_thinking(self):
        chat = cc.CallChat(lambda *a: 'ok', lambda: self.dir, spawn=lambda work: None)
        request = cc.parse_request({'question': 'Что?', 'scope': 'all'})
        chat.ask(request, 'p', False)
        chat.ask(request, 'p', False)
        with self.assertRaises(cc.ChatBusy):
            chat.ask(request, 'p', False)
        self.assertEqual(list(self.dir.iterdir()), [])  # «все встречи» keeps no file

    def test_meeting_shows_the_live_chat_it_came_from(self):
        cc.append_turns(self.dir, 'live-20261216T145000Z', [{'role': 'user', 'text': 'во время', 'at': '2026-12-16T14:55:00Z'}])
        cc.append_turns(self.dir, 'live-20261216T140000Z', [{'role': 'user', 'text': 'другой звонок', 'at': '2026-12-16T14:05:00Z'}])
        cc.append_turns(self.dir, MID_A, [{'role': 'user', 'text': 'после', 'at': '2026-12-16T16:00:00Z'}])
        turns = cc.chat_for_meeting(self.dir, meeting(MID_A, '2026-12-16T14:51:30Z'))
        self.assertEqual([(t['text'], t.get('live', False)) for t in turns], [('во время', True), ('после', False)])
        with self.assertRaises(ValueError):
            cc.append_turns(self.dir, '../escape', [])


class ViewAndTaskTests(Tmp):
    def test_views(self):
        meetings = [meeting(MID_A, '2026-12-16T14:51:00Z', ['Влад'], 'Итог'), meeting(MID_B, '2026-12-10T11:00:00Z')]
        live_file(self.dir / 'live', 'MacBook.json')
        live = cc.read_live(self.dir / 'live', NOW)
        home = cc.view({'home': '1'}, meetings=meetings, live=live, chats=self.dir)
        self.assertEqual([m['id'] for m in home['meetings']], [MID_A, MID_B])
        self.assertTrue(home['live']['recording'])
        self.assertNotIn('summary', home['meetings'][0])
        self.assertEqual(cc.view({'home': '1'}, meetings=[meeting(MID_C, '2026-12-01T10:00:00Z', ['', ' ', 'Эрик'])], live=None,
                                 chats=self.dir)['meetings'][0]['people'], ['Эрик'])
        on_call = cc.view({'live': '1'}, meetings=meetings, live=live, chats=self.dir)
        self.assertEqual((on_call['state'], on_call['meeting_id']), ('live', MID_A))
        self.assertEqual(cc.view({'live': '1'}, meetings=meetings, live=None, chats=self.dir)['state'], 'none')
        one = cc.view({'id': MID_A}, meetings=meetings, live=None, chats=self.dir)
        self.assertEqual((one['meeting']['summary'], one['models'][0]['key']), ('Итог', 'auto'))
        self.assertEqual(cc.view({'id': 'x'}, meetings=meetings, live=None, chats=self.dir)['state'], 'not_found')

    def test_task_goes_to_the_card_or_waits_for_the_live_call(self):
        calls = [{'meeting_id': MID_A, 'card': '2026-12-16-vlad.md'}, {'meeting_id': MID_B, 'card': '../evil.md'}]
        self.assertEqual(cc.card_for(calls, MID_A), '2026-12-16-vlad.md')
        self.assertIsNone(cc.card_for(calls, MID_B))
        cc.queue_task(self.dir, cc.parse_task({'text': 'Скинуть договор\nВладу', 'meeting': MID_A}), '2026-12-16-vlad.md', NOW)
        cc.queue_task(self.dir, cc.parse_task({'text': 'Позвонить', 'live': '2026-12-16T14:50:00Z'}), None, NOW)
        lines = [json.loads(x) for x in (self.dir / 'adds.jsonl').read_text().splitlines()]
        self.assertEqual(lines[0]['card'], '2026-12-16-vlad.md')
        self.assertEqual(lines[0]['text'], 'Скинуть договор Владу')
        self.assertEqual(lines[1]['live'], '2026-12-16T14:50:00Z')
        self.assertNotIn('card', lines[1])
        self.assertEqual(os.stat(self.dir / 'adds.jsonl').st_mode & 0o777, 0o600)
        with self.assertRaises(ValueError):
            cc.parse_task({'text': 'ok', 'meeting': MID_A})


NODE = shutil.which('node')
HARNESS = r"""
const html = require('fs').readFileSync(0, 'utf8');
const script = html.slice(html.lastIndexOf('<script>') + 8, html.lastIndexOf('</script>'));
const [search, dataJson] = process.argv.slice(1);
const DATA = JSON.parse(dataJson);
const els = {}, handlers = {}, posts = [];
function el(id) {
  if (!els[id]) els[id] = { id, innerHTML: '', textContent: '', hidden: false, value: '', style: {}, dataset: {}, disabled: false, scrollTop: 0,
    scrollHeight: 0, classList: { toggle() {} }, setAttribute() {}, addEventListener(type, fn) { handlers[id + ':' + type] = fn; },
    requestSubmit() { handlers[id + ':submit']({ preventDefault() {} }); }, dispatchEvent() {} };
  return els[id];
}
global.window = global; global.innerHeight = 800; global.scrollY = 0; global.scrollTo = () => {};
global.location = { search };
global.localStorage = { getItem: () => null, setItem() {} };
global.document = { getElementById: el, hidden: false, title: '', body: { scrollHeight: 100 },
  addEventListener(type, fn) { handlers['doc:' + type] = fn; }, querySelector: () => null };
global.Event = function (t) { this.type = t; };
global.setTimeout = (fn) => { if (global.__runTimers) fn(); return 0; }; global.clearTimeout = () => {};
global.fetch = async (url, opts) => {
  if (opts && opts.method === 'POST') { posts.push({ url, body: JSON.parse(opts.body) }); return { ok: true, json: async () => ({ id: 'j1', state: 'thinking', model: 'haiku' }) }; }
  if (url.startsWith('/api/call-chat/job')) return { ok: true, json: async () => ({ state: 'done', answer: '**Он предложил** <b>500</b>' }) };
  return { ok: true, json: async () => DATA };
};
const tick = () => new Promise(r => setImmediate(r));
const click = (button) => handlers['doc:click']({ target: { closest: s => s === 'button' ? button : null } });
(async () => {
  // The page's own inline script (from call_page.PAGE in this repo), run so the test checks real behaviour.
  eval(script);
  await tick(); await tick();
  const out = { main: el('main').innerHTML, model: el('model-btn').textContent, sugg: el('sugg').innerHTML };
  if (search.includes('live')) {
    click({ id: 'freeze', dataset: {} });
    out.frozenMain = el('main').innerHTML;
    el('q').value = 'Что он предложил?';
    global.__runTimers = true;
    handlers['composer:submit']({ preventDefault() {} });
    for (let i = 0; i < 6; i++) await tick();
    out.posts = posts; out.log = el('log').innerHTML;
  }
  out.md = window.__orangeAsk.md('# T <img src=x onerror=1>\n- [x] done **b**\n- item\ntext');
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""


@unittest.skipUnless(NODE, 'node is not installed')
class PageTests(unittest.TestCase):
    """Runs the /call page's own script against the API answers call_chat.view() gives."""

    def run_page(self, search, data):
        result = subprocess.run([NODE, '-e', HARNESS, '--', search, json.dumps(data)], input=PAGE.decode('utf-8'),
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_meeting_view_escapes_and_renders_notes(self):
        meetings = [meeting(MID_A, '2026-12-16T11:00:00Z', ['Влад <img>'], '## Итог\n- [ ] Скинуть **договор**', title='Кипр <script>')]
        with tempfile.TemporaryDirectory() as chats:
            data = cc.view({'id': MID_A}, meetings=meetings, live=None, chats=Path(chats))
        out = self.run_page(f'?id={MID_A}', data)
        self.assertIn('<h1>Кипр &lt;script&gt;</h1>', out['main'])
        self.assertIn('👤 Влад &lt;img&gt;', out['main'])
        self.assertIn('<li class="task">Скинуть <b>договор</b></li>', out['main'])
        self.assertEqual(out['model'], 'Авто ▾')
        self.assertIn('Какие договорённости?', out['sugg'])
        self.assertEqual(out['md'], '<h2>T &lt;img src=x onerror=1&gt;</h2><ul><li class="task done">done <b>b</b></li>'
                                    '<li>item</li></ul><p>text</p>')

    def test_live_freeze_sends_only_the_frozen_part(self):
        with tempfile.TemporaryDirectory() as tmp:
            live_file(Path(tmp), 'MacBook.json', lines=[{'t': f'00:0{i}', 'who': 'other', 'text': f'фраза {i}'} for i in range(3)])
            live = cc.read_live(Path(tmp), NOW)
            data = cc.view({'live': '1'}, meetings=[], live=live, chats=Path(tmp))
        out = self.run_page('?live=1', data)
        self.assertIn('Идёт запись', out['main'])
        self.assertIn('⏸ Стоп-кадр', out['main'])
        self.assertIn('▶ К живому', out['frozenMain'])
        self.assertEqual(out['posts'][0]['url'], '/api/call-chat')
        self.assertEqual(out['posts'][0]['body'], {'question': 'Что он предложил?', 'model': 'auto', 'live': live['session'], 'upto': 3})
        self.assertIn('<b>Он предложил</b> &lt;b&gt;500&lt;/b&gt;', out['log'])
        self.assertIn('Авто → Haiku', out['log'])
        self.assertIn('→ задача', out['log'])

    def test_home_lists_meetings_and_the_live_call(self):
        meetings = [meeting(MID_A, iso(datetime.now(timezone.utc)), ['Влад'], title='Сегодняшняя')]
        with tempfile.TemporaryDirectory() as tmp:
            live_file(Path(tmp), 'MacBook.json', updated=datetime.now(timezone.utc))
            data = cc.view({'home': '1'}, meetings=meetings, live=cc.read_live(Path(tmp)), chats=Path(tmp))
        out = self.run_page('', data)
        self.assertIn('href="/call?live=1"', out['main'])
        self.assertIn('Сегодня', out['main'])
        self.assertIn(f'href="/call?id={MID_A}"', out['main'])


if __name__ == '__main__':
    unittest.main()
