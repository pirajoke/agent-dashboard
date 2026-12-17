"""«Спросить по звонку» (#374): live text, chats, routing, prompts, tasks and the /call page itself."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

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

    def test_markers_of_orange_audio_2_10_win_over_a_late_update(self):
        live_file(self.dir, 'Mac-A.json', session='2026-12-16T14:00:00Z', updated=NOW, recording=True)
        (self.dir / '.Mac-A.gone').write_text('')                      # «Не сохранять»: never shown
        self.assertIsNone(cc.read_live(self.dir, NOW + timedelta(seconds=1)))
        live_file(self.dir, 'Mac-B.json', session='2026-12-16T14:50:00Z', updated=NOW, recording=True,
                  lines=[{'t': '00:01', 'who': 'other', 'text': 'поздно'}])  # a late update after the final
        live_file(self.dir, '.Mac-B.final', session='2026-12-16T14:50:00Z', updated=NOW - timedelta(seconds=2),
                  recording=False, lines=[{'t': '00:01', 'who': 'other', 'text': 'итог'}])
        live = cc.read_live(self.dir, NOW + timedelta(seconds=1))
        self.assertEqual((live['session'], live['recording'], live['lines'][0]['text']), ('2026-12-16T14:50:00Z', False, 'итог'))

    def test_a_mark_made_after_the_listing_still_wins(self):
        # The writer marks the call, then a late update rewrites the JSON — both after read_live listed the folder.
        for mark, expected in (('gone', None), ('final', 'итог')):
            with self.subTest(mark=mark):
                live_file(self.dir, 'Mac-C.json', session='2026-12-16T14:30:00Z', updated=NOW, recording=True)
                for old in self.dir.glob('.Mac-C.*'):
                    old.unlink()
                real = cc._read_small
                def racing(path, limit, _mark=mark):
                    if path.name == 'Mac-C.json' and not (self.dir / f'.Mac-C.{_mark}').exists():
                        if _mark == 'gone':
                            (self.dir / '.Mac-C.gone').write_text('')
                        else:
                            live_file(self.dir, '.Mac-C.final', session='2026-12-16T14:30:00Z', updated=NOW, recording=False,
                                      lines=[{'t': '00:01', 'who': 'other', 'text': 'итог'}])
                        live_file(self.dir, 'Mac-C.json', session='2026-12-16T14:30:00Z', updated=NOW, recording=True,
                                  lines=[{'t': '00:02', 'who': 'other', 'text': 'поздно'}])
                    return real(path, limit)
                with mock.patch.object(cc, '_read_small', side_effect=racing):
                    live = cc.read_live(self.dir, NOW + timedelta(seconds=1))
                self.assertEqual(live and (live['recording'], live['lines'][0]['text']), expected and (False, expected))

    def test_a_final_alone_is_shown(self):
        live_file(self.dir, '.Mac-D.final', session='2026-12-16T14:20:00Z', updated=NOW, recording=False,
                  lines=[{'t': '00:01', 'who': 'other', 'text': 'итог'}])
        live = cc.read_live(self.dir, NOW + timedelta(seconds=1))
        self.assertEqual((live['session'], live['recording'], live['lines'][0]['text']), ('2026-12-16T14:20:00Z', False, 'итог'))

    def test_a_long_old_file_name_neither_breaks_nor_hides_the_scan(self):
        long_name = 'x' * 250 + '.json'                      # a valid name whose mark would be too long
        live_file(self.dir, long_name, session='2026-12-16T14:10:00Z', updated=NOW, recording=True)
        live_file(self.dir, 'Mac-E.json', session='2026-12-16T14:05:00Z', updated=NOW - timedelta(seconds=1), recording=True)
        self.assertEqual(cc.read_live(self.dir, NOW + timedelta(seconds=1))['session'], '2026-12-16T14:10:00Z')
        (self.dir / long_name).unlink()
        self.assertEqual(cc.read_live(self.dir, NOW + timedelta(seconds=1))['session'], '2026-12-16T14:05:00Z')

    def test_a_named_pipe_never_blocks_the_scan(self):
        import threading
        live_file(self.dir, 'Mac-F.json', session='2026-12-16T14:15:00Z', updated=NOW, recording=True)
        os.mkfifo(self.dir / '.pipe.final')
        os.mkfifo(self.dir / 'pipe2.json')
        got = []
        worker = threading.Thread(target=lambda: got.append(cc.read_live(self.dir, NOW + timedelta(seconds=1))), daemon=True)
        worker.start(); worker.join(5)
        self.assertFalse(worker.is_alive(), 'read_live blocked on a named pipe')
        self.assertEqual(got[0]['session'], '2026-12-16T14:15:00Z')

    def test_a_mark_that_cannot_be_checked_skips_only_its_call(self):
        live_file(self.dir, 'Mac-G.json', session='2026-12-16T14:25:00Z', updated=NOW, recording=True)
        live_file(self.dir, 'Mac-H.json', session='2026-12-16T14:20:00Z', updated=NOW - timedelta(seconds=1), recording=True)
        real = os.lstat
        def denied(path, *args, **kwargs):
            if str(path).endswith('.Mac-G.gone'):
                raise PermissionError(13, 'Permission denied', str(path))
            return real(path, *args, **kwargs)
        with mock.patch.object(cc.os, 'lstat', side_effect=denied):
            self.assertEqual(cc.read_live(self.dir, NOW + timedelta(seconds=1))['session'], '2026-12-16T14:20:00Z')

    def test_a_call_still_recording_wins_over_a_newer_ended_one(self):
        live_file(self.dir, 'MacBook-x.json', session='2026-12-16T14:40:00Z', updated=NOW, recording=True)
        live_file(self.dir, 'MacMini-y.json', session='2026-12-16T14:50:00Z', updated=NOW + timedelta(seconds=1), recording=False)
        self.assertEqual(cc.read_live(self.dir, NOW + timedelta(seconds=2))['session'], '2026-12-16T14:40:00Z')
        self.assertEqual(cc.read_live(self.dir, NOW + timedelta(seconds=cc.LIVE_FRESH_S + 5))['session'], '2026-12-16T14:50:00Z')

    def test_missing_folder(self):
        self.assertIsNone(cc.read_live(self.dir / 'nope', NOW))


class RequestTests(unittest.TestCase):
    def test_targets(self):
        self.assertEqual(cc.parse_request({'question': ' Что? ', 'meeting': MID_A})['key'], MID_A)
        live = cc.parse_request({'question': 'Что?', 'live': '2026-12-16T14:50:00Z', 'upto': 3, 'upto_len': 5, 'unit': 'cp', 'model': 'opus'})
        self.assertEqual((live['kind'], live['key'], live['upto'], live['model']), ('live', 'live-20261216T145000Z', 3, 'opus'))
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
        request = cc.parse_request({'question': 'Что он сказал?', 'live': live['session'], 'upto': 2, 'upto_len': 7, 'unit': 'cp'})
        prompt, is_live = cc.prompt_for(request, meetings=[], live=live, calls=[], chats=self.dir, now='сейчас')
        self.assertTrue(is_live)
        self.assertIn('[00:00] Собеседник: фраза 0', prompt)
        self.assertIn('[00:01] Макс: фраза 1', prompt)
        self.assertNotIn('фраза 2', prompt)
        self.assertIn('стоп-кадр', prompt)
        free = cc.parse_request({'question': 'Что он сказал?', 'live': live['session']})
        self.assertIn('фраза 4', cc.prompt_for(free, meetings=[], live=live, calls=[], chats=self.dir, now='x')[0])

    def test_freeze_is_a_stable_snapshot_and_later_chat_turns_stay_out(self):
        session = '2026-12-16T14:50:00Z'
        live = {'session': session, 'key': cc.live_key(session), 'app': 'Telegram', 'recording': True,
                'lines': [{'t': '00:00', 'who': 'other', 'text': 'Цена 1800 евро и ещё директор 900'}]}
        chat = cc.CallChat(lambda *a: 'Ответ про директора 900', lambda: self.dir, spawn=lambda work: work())
        # another tab, not frozen, asks when the whole line is there
        late = cc.parse_request({'question': 'А директор?', 'live': session})
        prompt, _ = cc.prompt_for(late, meetings=[], live=live, calls=[], chats=self.dir, now='x')
        chat.ask(late, prompt, True)
        early = cc.parse_request({'question': 'Цена?', 'live': session, 'upto': 1, 'upto_len': 4, 'unit': 'cp'})
        cc.append_turns(self.dir, early['key'], [{'role': 'user', 'text': 'раньше', 'id': 'e1', 'seen': [1, 3]},
                                                 {'role': 'assistant', 'text': 'Ответ раньше', 'id': 'e1'},
                                                 {'role': 'user', 'text': 'старый без seen', 'id': 'o1'},
                                                 {'role': 'assistant', 'text': 'Старый ответ', 'id': 'o1'}])
        frozen, _ = cc.prompt_for(early, meetings=[], live=live, calls=[], chats=self.dir, now='x')
        self.assertIn('Собеседник: Цена\n', frozen)
        self.assertNotIn('1800', frozen)
        self.assertNotIn('900', frozen)          # neither from the line nor from the later chat answer
        self.assertIn('Ответ раньше', frozen)
        self.assertNotIn('Старый ответ', frozen)
        self.assertEqual(early['seen'], [1, 4])

    def test_a_broken_freeze_is_refused_not_dropped(self):
        session = '2026-12-16T14:50:00Z'
        ok = cc.parse_request({'question': 'q', 'live': session, 'upto': 0, 'upto_len': 0, 'unit': 'cp'})
        self.assertEqual((ok['upto'], ok['upto_len']), (0, 0))
        self.assertIsNone(cc.parse_request({'question': 'q', 'live': session})['upto'])
        for bad in ({'upto': True, 'upto_len': 1}, {'upto': 2}, {'upto': 2, 'upto_len': True}, {'upto': 2, 'upto_len': -1},
                    {'upto': 2, 'upto_len': 2001}, {'upto_len': 3}, {'upto': -1, 'upto_len': 0}, {'upto': 0, 'upto_len': 4},
                    {'upto': '2', 'upto_len': 1}):
            with self.assertRaises(ValueError, msg=bad):
                cc.parse_request({'question': 'q', 'live': session, 'unit': 'cp', **bad})
        # a tab opened before the code-point fix counted «👍» as 2: its freeze is refused, not trusted (review #376 r3)
        for unit in (None, 'utf16', True):
            with self.assertRaises(ValueError):
                cc.parse_request({'question': 'q', 'live': session, 'upto': 1, 'upto_len': 2, **({'unit': unit} if unit else {})})

    def test_broken_chat_history_is_skipped_not_fatal(self):
        history = [{'role': 'user', 'text': 'a', 'id': [], 'seen': [1, 1]},
                   {'role': 'assistant', 'text': 'A', 'id': []},
                   {'role': 'user', 'text': 'x', 'id': ['x'], 'seen': [1, 1]},
                   {'role': 'assistant', 'text': 'X', 'id': {'x': 1}},
                   {'role': 'user', 'text': 'b', 'seen': [1, 1]},
                   {'role': 'assistant', 'text': 'B'},
                   {'role': 'user', 'text': 'c', 'id': 'c1', 'seen': [1, -5]},
                   {'role': 'user', 'text': 'd', 'id': 'd1', 'seen': [True, 1]},
                   {'role': 'user', 'text': 'e', 'id': 'e1', 'seen': [1, 2]},
                   {'role': 'assistant', 'text': 'E', 'id': 'e1'}]
        self.assertEqual([t['text'] for t in cc.within_freeze(history, 1, 3)], ['e', 'E'])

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
        request = cc.parse_request({'question': 'Что он сказал?', 'live': '2026-12-16T14:50:00Z', 'upto': 1, 'upto_len': 6, 'unit': 'cp'})
        job = chat.ask(request, 'prompt', True)
        self.assertEqual((job['model'], calls), ('haiku', ['claude-haiku-5-5']))
        self.assertEqual(chat.get(job['id'])['answer'], '**Да**, ссылка')
        self.assertEqual(job['wait_s'], cc.WAIT_S)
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
        self.assertEqual([p.name for p in self.dir.iterdir()], ['all-meetings.json'])  # «все встречи» keep their own chat

    def test_a_failed_start_frees_its_slot(self):
        blocked = self.dir / 'file-not-dir'
        blocked.write_text('x')
        chat = cc.CallChat(lambda *a: 'ok', lambda: blocked, spawn=lambda work: None)
        request = cc.parse_request({'question': 'Что?', 'meeting': MID_A})
        for _ in range(3):
            with self.assertRaises(OSError):
                chat.ask(request, 'p', False)   # never ChatBusy: the failed asks hold no slot

        def no_thread(work):
            raise RuntimeError("can't start new thread")
        spawnless = cc.CallChat(lambda *a: 'ok', lambda: self.dir, spawn=no_thread)
        for _ in range(3):
            with self.assertRaises(OSError):
                spawnless.ask(cc.parse_request({'question': 'Что?', 'scope': 'all'}), 'p', False)

    def test_meeting_shows_the_live_chat_it_came_from(self):
        cc.append_turns(self.dir, 'live-20261216T145000Z', [{'role': 'user', 'text': 'во время', 'at': '2026-12-16T14:55:00Z'}])
        cc.append_turns(self.dir, 'live-20261216T140000Z', [{'role': 'user', 'text': 'другой звонок', 'at': '2026-12-16T14:05:00Z'}])
        cc.append_turns(self.dir, MID_A, [{'role': 'user', 'text': 'после', 'at': '2026-12-16T16:00:00Z'}])
        one = meeting(MID_A, '2026-12-16T14:51:30Z')
        turns = cc.chat_for_meeting(self.dir, one, [one])
        self.assertEqual([(t['text'], t.get('live', False)) for t in turns], [('во время', True), ('после', False)])
        # two meetings within 3 min of the recording: ambiguous → the live chat goes to neither
        two = [one, meeting(MID_B, '2026-12-16T14:49:00Z')]
        self.assertEqual([t['text'] for t in cc.chat_for_meeting(self.dir, one, two)], ['после'])
        self.assertEqual(cc.chat_for_meeting(self.dir, two[1], two), [])
        self.assertIsNone(cc.match_meeting(two, '2026-12-16T14:50:00Z'))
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

    def test_a_fresh_tick_counts_before_tasks_json_is_rebuilt(self):
        built = datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc)
        (self.dir / 'tasks.json').write_text(json.dumps({'schema': 1, 'generated_at': iso(built), 'calls': [
            {'card': '2026-12-10-vlad.md', 'meeting_id': MID_B, 'title': 'Влад', 'date': '2026-12-10',
             'steps': [{'id': 'a' * 12, 'text': 'Скинуть договор', 'done': False},
                       {'id': 'b' * 12, 'text': 'Позвонить юристу', 'done': False}]}]}))
        (self.dir / 'marks.jsonl').write_text(
            json.dumps({'id': 'a' * 12, 'card': '2026-12-10-vlad.md', 'done': True, 'at': iso(built + timedelta(minutes=2))}) + '\n'
            + json.dumps({'id': 'b' * 12, 'card': '2026-12-10-vlad.md', 'done': True, 'at': iso(built - timedelta(days=1))}) + '\n')
        calls = cc.load_tasks(self.dir)
        self.assertEqual([(s['text'], s['done']) for s in calls[0]['steps']], [('Скинуть договор', True), ('Позвонить юристу', False)])
        meetings = [meeting(MID_A, '2026-12-16T14:51:00Z', ['Влад']), meeting(MID_B, '2026-12-10T11:00:00Z', ['Влад'])]
        _, steps = cc.related(meetings, meetings[0], calls)
        self.assertEqual(len(steps), 1)
        self.assertIn('Позвонить юристу', steps[0])     # the ticked step is not offered to the model as open
        self.assertEqual(cc.load_tasks(self.dir / 'nope'), [])

    def test_the_chat_sees_every_call_not_only_the_tab_limits(self):
        built = datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc)
        calls = [{'card': f'2026-12-{i % 28 + 1:02d}-c{i}.md', 'meeting_id': f'{i:032x}', 'steps': []} for i in range(320)]
        calls[-1]['steps'] = [{'id': f'{n:012x}', 'text': f'шаг {n}', 'done': False} for n in range(80)]
        (self.dir / 'tasks.json').write_text(json.dumps({'schema': 1, 'generated_at': iso(built), 'calls': calls}))
        loaded = cc.load_tasks(self.dir)
        self.assertEqual(len(loaded), 320)
        self.assertEqual(cc.card_for(loaded, f'{319:032x}'), '2026-12-12-c319.md')
        self.assertEqual(len(loaded[-1]['steps']), 80)
        (self.dir / 'tasks.json').write_text('{"calls": "x"}')
        self.assertEqual(cc.load_tasks(self.dir), [])
        (self.dir / 'tasks.json').write_text(json.dumps({'schema': 2, 'generated_at': iso(built), 'calls': calls}))
        self.assertEqual(cc.load_tasks(self.dir), [])    # an unknown format is not read, like the «Задачи» tab

    def test_the_home_chat_keeps_its_history(self):
        chat = cc.CallChat(lambda *a: 'Кипр — 1800 евро', lambda: self.dir, spawn=lambda work: work())
        first = cc.parse_request({'question': 'Сколько стоит Кипр?', 'scope': 'all'})
        prompt, _ = cc.prompt_for(first, meetings=[], live=None, calls=[], chats=self.dir, now='x')
        chat.ask(first, prompt, False)
        home = cc.view({'home': '1'}, meetings=[], live=None, chats=self.dir)
        self.assertEqual([t['role'] for t in home['turns']], ['user', 'assistant'])
        follow = cc.parse_request({'question': 'А в год?', 'scope': 'all'})
        prompt, _ = cc.prompt_for(follow, meetings=[], live=None, calls=[], chats=self.dir, now='x')
        self.assertIn('Сколько стоит Кипр?', prompt)
        self.assertIn('Кипр — 1800 евро', prompt)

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
const [search, dataJson, data2Json] = process.argv.slice(1);
const DATA = JSON.parse(dataJson);
let DATA2 = null;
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
  addEventListener(type, fn) { handlers['doc:' + type] = fn; },
  querySelector: sel => sel.includes('data-taskinput') ? { value: 'Скинуть договор' } : null };
global.Event = function (t) { this.type = t; };
global.CSS = { escape: s => String(s) };
// __runTimers: every timer fires at once; __hold: only the answer polls run, one per turn of the event loop.
global.setTimeout = (fn, ms) => { if (global.__runTimers) fn(); else if (global.__hold && ms === 1500) setImmediate(fn); return 0; };
global.clearTimeout = () => {};
const done = {};
global.fetch = async (url, opts) => {
  if (opts && opts.method === 'POST') { posts.push({ url, body: JSON.parse(opts.body) }); return { ok: true, json: async () => ({ id: 'j' + posts.length, state: 'thinking', model: 'haiku', wait_s: 360 }) }; }
  if (url.startsWith('/api/call-chat/job')) {
    if (global.__hold && !done[url.split('id=')[1]]) return { ok: true, json: async () => ({ state: 'thinking' }) };
    return { ok: true, json: async () => ({ state: 'done', answer: '**Он предложил** <b>500</b>' }) };
  }
  if (global.__slowGet) { const gate = global.__slowGet; global.__slowGet = null; await gate; }
  return { ok: true, json: async () => (DATA2 || DATA) };
};
let openGet = null;
if (search.includes('early')) global.__slowGet = new Promise(r => { openGet = r; });
const tick = () => new Promise(r => setImmediate(r));
let out_early = null;
const click = (button) => handlers['doc:click']({ target: { closest: s => s === 'button' ? button : null } });
const askNow = async (q) => { el('q').value = q; handlers['composer:submit']({ preventDefault() {} }); for (let i = 0; i < 6; i++) await tick(); };
(async () => {
  // The page's own inline script (from call_page.PAGE in this repo), run so the test checks real behaviour.
  eval(script);
  if (search.includes('early')) {               // a question typed before the saved chat has loaded
    global.__runTimers = true;
    el('q').value = 'Рано'; handlers['q:input']({});
    handlers['composer:submit']({ preventDefault() {} });
    out_early = { posts: posts.length, kept: el('q').value, disabled: el('send').disabled };
    openGet();
  }
  await tick(); await tick();
  const out = { main: el('main').innerHTML, model: el('model-btn').textContent, sugg: el('sugg').innerHTML, early: out_early };
  if (search.includes('early')) {
    await askNow('Сколько стоит Кипр в год?');
    out.posts = posts; out.log = el('log').innerHTML;
  }
  if (search === '?live=1') {
    click({ id: 'freeze', dataset: {} });
    out.frozenMain = el('main').innerHTML;
    el('q').value = 'Что он предложил?';
    global.__runTimers = true;
    handlers['composer:submit']({ preventDefault() {} });
    for (let i = 0; i < 6; i++) await tick();
    out.posts = posts; out.log = el('log').innerHTML;
  }
  if (search.includes('switch')) {
    click({ dataset: { task: 'a1' } });
    out.formA = el('log').innerHTML.includes('data-taskinput="a1"');
    DATA2 = JSON.parse(data2Json);
    await window.__orangeAsk.pollLive(false);
    out.afterSwitch = el('log').innerHTML;
    click({ dataset: { taskgo: 'a1' } });       // a stale button of call A after the switch
    for (let i = 0; i < 4; i++) await tick();
    out.posts = posts;
  }
  if (search.includes('taskA')) {
    click({ dataset: { task: 'a1' } }); click({ dataset: { taskgo: 'a1' } });
    for (let i = 0; i < 4; i++) await tick();
    out.posts = posts; out.log = el('log').innerHTML;
  }
  if (search.includes('emoji')) {               // freeze on «👍», the line then grows to «👍X»
    click({ id: 'freeze', dataset: {} });
    DATA2 = JSON.parse(data2Json);
    await window.__orangeAsk.pollLive(false);
    out.shown = el('main').innerHTML;
    global.__runTimers = true;
    await askNow('Что он ответил?');
    out.posts = posts;
  }
  if (search.includes('race')) {                // call A → no call → call B; A's answer lands while B's runs
    global.__hold = true;
    await askNow('Вопрос по A');
    DATA2 = { live: null, turns: [], models: DATA.models };
    await window.__orangeAsk.pollLive(false);
    DATA2 = JSON.parse(data2Json);
    await window.__orangeAsk.pollLive(false);
    await askNow('Вопрос по B');
    done.j1 = true;
    for (let i = 0; i < 10; i++) await tick();
    out.busyAfterA = window.__orangeAsk.S.busy;
    out.sendDisabled = el('send').disabled;
    await askNow('Ещё вопрос по B');            // must not start while B's first question still runs
    out.postsWhileB = posts.length;
    done.j2 = true;
    for (let i = 0; i < 10; i++) await tick();
    out.busyAfterB = window.__orangeAsk.S.busy;
    out.log = el('log').innerHTML;
  }
  out.md = window.__orangeAsk.md('# T <img src=x onerror=1>\n- [x] done **b**\n- item\ntext');
  console.log(JSON.stringify(out));
  process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
"""


@unittest.skipUnless(NODE, 'node is not installed')
class PageTests(unittest.TestCase):
    """Runs the /call page's own script against the API answers call_chat.view() gives."""

    def run_page(self, search, data, data2=None):
        result = subprocess.run([NODE, '-e', HARNESS, '--', search, json.dumps(data), json.dumps(data2)],
                                input=PAGE.decode('utf-8'),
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

    def test_back_button_returns_to_the_command_center_home(self):
        """«← Назад» (HQ#809): заметная кнопка на главную Командного центра, в этой же вкладке, на всех видах."""
        meetings = [meeting(MID_A, '2026-12-16T11:00:00Z', ['Влад'], '## Итог', title='Кипр')]
        with tempfile.TemporaryDirectory() as chats:
            views = {'': cc.view({}, meetings=meetings, live=None, chats=Path(chats)),
                     f'?id={MID_A}': cc.view({'id': MID_A}, meetings=meetings, live=None, chats=Path(chats))}
        for search, data in views.items():
            main = self.run_page(search, data)['main']
            back = main.split('<a class="home" id="home" href="/"', 1)
            self.assertEqual(len(back), 2, search)
            tag = back[1].split('</a>', 1)[0]
            self.assertIn('← Назад', tag)
            self.assertNotIn('target=', tag)
            self.assertTrue(main.startswith('<div class="top"><a class="home"'), search)  # первой, слева
        self.assertIn('<a href="/call">Orange Audio</a>', self.run_page(f'?id={MID_A}', views[f'?id={MID_A}'])['main'])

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
        self.assertEqual(out['posts'][0]['body'], {'question': 'Что он предложил?', 'model': 'auto', 'live': live['session'],
                                                   'upto': 3, 'upto_len': len('фраза 2'), 'unit': 'cp'})
        self.assertIn('<b>Он предложил</b> &lt;b&gt;500&lt;/b&gt;', out['log'])
        self.assertIn('Авто → Haiku', out['log'])
        self.assertIn('→ задача', out['log'])

    def test_freeze_on_an_emoji_keeps_later_letters_out(self):
        session = '2026-12-16T14:50:00Z'
        with tempfile.TemporaryDirectory() as tmp:
            live_file(Path(tmp), 'MacBook.json', session=session, lines=[{'t': '00:01', 'who': 'other', 'text': '👍'}])
            before = cc.view({'live': '1'}, meetings=[], live=cc.read_live(Path(tmp), NOW), chats=Path(tmp))
            live_file(Path(tmp), 'MacBook.json', session=session, lines=[{'t': '00:01', 'who': 'other', 'text': '👍X'}])
            grown = cc.read_live(Path(tmp), NOW)
            after = cc.view({'live': '1'}, meetings=[], live=grown, chats=Path(tmp))
            out = self.run_page('?live=1&emoji', before, after)
            self.assertNotIn('👍X', out['shown'])
            body = out['posts'][0]['body']
            self.assertEqual((body['upto'], body['upto_len']), (1, 1))
            request = cc.parse_request(body)
            prompt, _ = cc.prompt_for(request, meetings=[], live=grown, calls=[], chats=Path(tmp), now='x')
        self.assertIn('Собеседник: 👍\n', prompt)
        self.assertNotIn('👍X', prompt)

    def test_an_old_answer_does_not_unlock_the_next_call(self):
        a = self.live_view('2026-12-16T14:50:00Z', [])
        b = self.live_view('2026-12-16T15:30:00Z', [])
        out = self.run_page('?live=1&race', a, b)
        self.assertTrue(out['busyAfterA'])
        self.assertTrue(out['sendDisabled'])
        self.assertEqual(out['postsWhileB'], 2)       # A's question and B's first one, not the third
        self.assertFalse(out['busyAfterB'])
        self.assertIn('Вопрос по B', out['log'])
        self.assertNotIn('Вопрос по A', out['log'])

    def live_view(self, session, turns):
        with tempfile.TemporaryDirectory() as tmp:
            live_file(Path(tmp), 'MacBook.json', session=session)
            live = cc.read_live(Path(tmp), NOW)
            if turns:
                cc.append_turns(Path(tmp), live['key'], turns)
            return cc.view({'live': '1'}, meetings=[], live=live, chats=Path(tmp))

    def test_a_task_goes_to_the_call_its_answer_belongs_to(self):
        a = self.live_view('2026-12-16T14:50:00Z', [{'role': 'user', 'text': 'q', 'id': 'a1'},
                                                    {'role': 'assistant', 'text': 'Скинуть договор', 'id': 'a1', 'model': 'haiku'}])
        out = self.run_page('?live=1&taskA', a)
        self.assertEqual(out['posts'], [{'url': '/api/call-chat/task',
                                         'body': {'text': 'Скинуть договор', 'live': '2026-12-16T14:50:00Z'}}])
        self.assertIn('✓ в очереди', out['log'])
        b = self.live_view('2026-12-16T15:30:00Z', [])
        out = self.run_page('?live=1&switch', a, b)
        self.assertTrue(out['formA'])
        self.assertNotIn('a1', out['afterSwitch'])     # call A's answers and task form are gone
        self.assertEqual(out['posts'], [])             # the stale button sends nothing, least of all to call B

    def test_no_question_before_the_saved_chat_is_loaded(self):
        with tempfile.TemporaryDirectory() as tmp:
            cc.append_turns(Path(tmp), cc.HOME_KEY, [{'role': 'user', 'text': 'Прошлый вопрос', 'id': 'h1'},
                                                     {'role': 'assistant', 'text': 'Прошлый ответ', 'id': 'h1', 'model': 'haiku'}])
            data = cc.view({'home': '1'}, meetings=[], live=None, chats=Path(tmp))
        out = self.run_page('?early', data)
        self.assertEqual(out['early'], {'posts': 0, 'kept': 'Рано', 'disabled': True})   # not sent, not lost
        self.assertEqual([p['body']['question'] for p in out['posts']], ['Сколько стоит Кипр в год?'])
        for text in ('Прошлый вопрос', 'Прошлый ответ', 'Сколько стоит Кипр в год?', 'Он предложил'):
            self.assertIn(text, out['log'])

    def test_reduced_motion_stops_the_pulsing(self):
        css = PAGE.decode('utf-8')
        rule = css[css.index('@media (prefers-reduced-motion: reduce)'):]
        rule = rule[:rule.index('}') + 1]
        self.assertIn('.chip.rec::before', rule)
        self.assertIn('.thinking::after', rule)
        self.assertIn('animation:none', rule)

    def test_home_lists_meetings_and_the_live_call(self):
        meetings = [meeting(MID_A, iso(datetime.now(timezone.utc)), ['Влад'], title='Сегодняшняя')]
        with tempfile.TemporaryDirectory() as tmp:
            live_file(Path(tmp), 'MacBook.json', updated=datetime.now(timezone.utc))
            data = cc.view({'home': '1'}, meetings=meetings, live=cc.read_live(Path(tmp)), chats=Path(tmp))
        out = self.run_page('', data)
        self.assertIn('href="/call?live=1"', out['main'])
        self.assertIn('Сегодня', out['main'])
        self.assertIn(f'href="/call?id={MID_A}"', out['main'])


BUILDER = Path(__file__).resolve().parents[1]


def inline(work):
    work()


class RouteTests(Tmp):
    """The four /api/call-chat operations through the real server handler: owner, Origin, JSON, round trip."""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location('dashboard_call_chat_test', BUILDER / 'dashboard-server-m4.py')
        cls.server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.server)

    def setUp(self):
        super().setUp()
        self.prompts = []
        catalog = {'schema': 1, 'generated_at': iso(datetime.now(timezone.utc)), 'meetings': [
            {'id': MID_A, 'title': 'Кипр', 'start': '2026-12-16T11:00:00Z', 'people': ['Влад'], 'summary': 'Итог: юрлицо',
             'sources': ['orange'], 'primary': 'orange',
             'transcripts': {'orange': [{'t': '00:01', 'who': 'Макс', 'text': 'Привет'}]}}]}
        (self.dir / 'catalog.json').write_text(json.dumps(catalog), encoding='utf-8')
        (self.dir / 'tasks').mkdir()
        (self.dir / 'tasks' / 'tasks.json').write_text(json.dumps({'schema': 1, 'generated_at': iso(datetime.now(timezone.utc)),
                                                                  'calls': [{'meeting_id': MID_A, 'card': '2026-12-16-kipr.md'}]}))
        env = patch.dict(os.environ, {'COMMAND_CENTER_ORANGE_CATALOG': str(self.dir / 'catalog.json'),
                                      'COMMAND_CENTER_ORANGE_LIVE': str(self.dir / 'live'),
                                      'COMMAND_CENTER_ORANGE_CHATS': str(self.dir / 'chats'),
                                      'COMMAND_CENTER_CALL_TASKS': str(self.dir / 'tasks')})
        env.start()
        self.addCleanup(env.stop)
        self.chat = cc.CallChat(lambda s, p, m: self.prompts.append((p, m)) or 'Ответ',
                                lambda: cc.chats_dir(Path.home()), spawn=inline)

    def call(self, method, path, body=None, token='fixture-owner', origin=None, ctype='application/json'):
        server = self.server
        handler = server.Handler.__new__(server.Handler)
        handler.path, handler.command = path, method
        data = json.dumps(body).encode() if body is not None else b''
        handler.headers = {'Host': 'localhost:9999', 'Content-Length': str(len(data)), 'Content-Type': ctype}
        if token:
            handler.headers['X-Dashboard-Run-Token'] = token
        if origin:
            handler.headers['Origin'] = origin
        handler.rfile = io.BytesIO(data)
        out = {}
        handler._json_response = lambda status, payload: out.update(status=status, payload=payload)
        with (patch.object(server, '_dashboard_run_token', return_value='fixture-owner'),
              patch.object(server.Handler, '_cloudflare_access_owner', return_value=False),
              patch.object(server, 'CALL_CHAT', self.chat)):
            (handler.do_POST if method == 'POST' else handler.do_GET)()
        return out

    def test_every_operation_is_owner_only(self):
        ask = {'question': 'q', 'meeting': MID_A}
        task = {'text': 'Скинуть договор', 'meeting': MID_A}
        for method, path, body in (('GET', f'/api/call-chat?id={MID_A}', None), ('GET', '/api/call-chat/job?id=x', None),
                                   ('POST', '/api/call-chat', ask), ('POST', '/api/call-chat/task', task)):
            self.assertEqual(self.call(method, path, body, token=None)['status'], 401, path)
        for path, body in (('/api/call-chat', ask), ('/api/call-chat/task', task)):
            self.assertEqual(self.call('POST', path, body, origin='https://other.example')['status'], 403, path)
            self.assertEqual(self.call('POST', path, body, ctype='text/plain')['status'], 415, path)
        self.assertEqual(self.prompts, [])
        self.assertFalse((self.dir / 'tasks' / 'adds.jsonl').exists())
        self.assertFalse((self.dir / 'chats').exists())

    def test_round_trip(self):
        view = self.call('GET', f'/api/call-chat?id={MID_A}')
        self.assertEqual((view['status'], view['payload']['meeting']['title']), (200, 'Кипр'))
        started = self.call('POST', '/api/call-chat', {'question': 'Что решили?', 'meeting': MID_A, 'model': 'opus'})
        self.assertEqual((started['status'], started['payload']['model']), (202, 'opus'))
        self.assertIn('Итог: юрлицо', self.prompts[0][0])
        self.assertEqual(self.prompts[0][1], 'claude-opus-5-5')
        done = self.call('GET', '/api/call-chat/job?id=' + started['payload']['id'])
        self.assertEqual((done['status'], done['payload']['answer']), (200, 'Ответ'))
        self.assertEqual(self.call('GET', '/api/call-chat/job?id=nope')['status'], 404)
        self.assertEqual(self.call('POST', '/api/call-chat', {'question': '', 'meeting': MID_A})['status'], 400)
        self.assertEqual(self.call('POST', '/api/call-chat', {'question': 'q', 'meeting': 'f' * 32})['status'], 404)
        self.assertEqual(self.call('POST', '/api/call-chat', {'question': 'q', 'live': '2026-12-16T14:50:00Z'})['status'], 404)
        old_tab = {'question': 'q', 'live': '2026-12-16T14:50:00Z', 'upto': 1, 'upto_len': 2}   # UTF-16 page, no unit
        self.assertEqual(self.call('POST', '/api/call-chat', old_tab)['status'], 400)
        queued = self.call('POST', '/api/call-chat/task', {'text': 'Скинуть договор', 'meeting': MID_A})
        self.assertEqual(queued, {'status': 200, 'payload': {'queued': True, 'card': True}})
        line = json.loads((self.dir / 'tasks' / 'adds.jsonl').read_text())
        self.assertEqual((line['card'], line['text']), ('2026-12-16-kipr.md', 'Скинуть договор'))
        self.assertEqual(self.call('POST', '/api/call-chat/task', {'text': 'x', 'meeting': MID_A})['status'], 400)
        turns = self.call('GET', f'/api/call-chat?id={MID_A}')['payload']['turns']
        self.assertEqual([t['role'] for t in turns], ['user', 'assistant'])

    def test_unwritable_chats_answer_503_not_busy(self):
        blocked = self.dir / 'blocked'
        blocked.write_text('x')
        self.chat = cc.CallChat(lambda *a: 'ok', lambda: blocked, spawn=lambda work: None)
        for _ in range(3):
            self.assertEqual(self.call('POST', '/api/call-chat', {'question': 'q', 'meeting': MID_A})['status'], 503)


if __name__ == '__main__':
    unittest.main()
