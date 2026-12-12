"""The Mac mini suggests a library folder for each «Нужен разбор» document from its content."""
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

BUILDER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BUILDER))

import hashlib  # noqa: E402

import daily_work_summarizer  # noqa: E402
import docxx_suggest as SUGGEST  # noqa: E402
from dashboard_builder.docxx import docxx_projection  # noqa: E402
from dashboard_builder.docxx_actions import load_suggestions  # noqa: E402

REVIEW = '10 — 📥 To review/Documents to review'
SHA = 'a' * 64

FAKE_CLAUDE = '''#!/usr/bin/env python3
import json, os, re, sys
prompt = sys.stdin.read()
with open(os.environ["FAKE_CLAUDE_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"argv": sys.argv[1:], "prompt": prompt}) + "\\n")
if os.environ.get("FAKE_CLAUDE_LIMIT"):
    print(json.dumps({"is_error": True, "result": f"You've hit your {os.environ['FAKE_CLAUDE_LIMIT']} limit · resets 1pm (Europe/Paris)"}))
    sys.exit(1)
data = json.loads(prompt[prompt.index("{"):])
answer = {}
for doc in data["documents"]:
    if doc["name"] == "ticket.pdf":
        answer[doc["id"]] = {"folder": "France/Médiathèque", "junk": False, "why": "Билет медиатеки"}
    elif doc["name"] == "scan.pdf":
        answer[doc["id"]] = {"folder": "Invented/Folder", "junk": True, "why": "Пустой скан"}
    elif doc["name"] == "letter.pdf":
        answer[doc["id"]] = {"folder": None, "junk": False, "why": "Непонятно"}
print(json.dumps({"result": json.dumps(answer, ensure_ascii=False)}))
'''


class SuggestTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        base = Path(t.name)
        self.home = base / 'home'
        self.state = base / 'state'
        self.state.mkdir(parents=True)
        self.library = base / 'Drive' / 'DOCXXx'
        for folder in (REVIEW, 'France/Médiathèque', 'France/Impôts', '90 — Archive'):
            (self.library / folder).mkdir(parents=True)
        status = {'checked_at': time.time() - 5, 'phase': 'needs_review', 'model_calls': 0,
                  'catalog': {'status': 'ready', 'documents': 2}, 'results': [],
                  'drive_ingress': {'status': 'idle', 'pending': 0, 'results': []}, 'review_pending': []}
        (self.state / 'status.json').write_text(json.dumps(status), encoding='utf-8')
        for name in ('journal.json', 'drive-ingress-journal.json', 'config.json'):
            (self.state / name).write_text('{}', encoding='utf-8')
        (self.state / 'runner.lock').touch()
        attachments = {}
        for name in ('ticket.pdf', 'scan.pdf'):
            path = self.library / REVIEW / name
            path.write_bytes(b'%PDF synthetic')
            attachments[name] = {'state': 'delivered', 'needs_review': True, 'name': name,
                                 'destination': str(path), 'delivered_at': time.time() - 60}
        attachments['ticket.pdf'].update(sha256=SHA, size=14)
        (self.state / 'gmail-journal.json').write_text(
            json.dumps({'schema_version': 1, 'attachments': attachments}), encoding='utf-8')
        db = sqlite3.connect(self.state / 'operations.sqlite3')
        db.execute('CREATE TABLE extractions (sha256 TEXT, extractor_id TEXT, created_at TEXT, text TEXT)')
        db.execute('INSERT INTO extractions VALUES (?,?,?,?)', (SHA, 'pdf', '2026-10-24T10:00:00Z',
                   'Médiathèque Ormesson\nTicket de connexion\nIdentifiant : mark42\nMot de passe : hunter2\nValable 1h'))
        db.commit()
        db.close()
        self.cli = base / 'claude'
        self.cli.write_text(FAKE_CLAUDE, encoding='utf-8')
        self.cli.chmod(0o755)
        self.log = base / 'calls.log'
        env = patch.dict(os.environ, {'FAKE_CLAUDE_LOG': str(self.log)})
        env.start()
        self.addCleanup(env.stop)
        # Never the real HQ pause file on the Mac mini: no helper unless a test installs the stub.
        self.helper = base / 'claude_limit.py'
        self.helper_log = base / 'limit.jsonl'
        limit = patch.object(daily_work_summarizer, 'LIMIT_PY', self.helper)
        limit.start()
        self.addCleanup(limit.stop)

    def stub_limit(self, paused=False):
        self.helper.write_text(f"""
import json
from datetime import datetime, timezone
UNTIL = datetime(2099, 1, 1, 12, tzinfo=timezone.utc)
def _w(*call):
    with open({str(self.helper_log)!r}, 'a') as f:
        f.write(json.dumps(call) + '\\n')
def paused():
    return UNTIL if {paused!r} else None
def hit(source, text):
    _w('hit', source, text)
    return UNTIL
def clear(source):
    _w('clear', source)
""", encoding='utf-8')

    def limit_calls(self):
        return [json.loads(x) for x in self.helper_log.read_text().splitlines()] if self.helper_log.exists() else []

    def status(self):
        return json.loads((self.home / '.agent-bridge' / 'docxx-suggestions.json').read_text())['status']

    def run_main(self, sort=False):
        return SUGGEST.main(['--state', str(self.state), '--home', str(self.home), '--claude', str(self.cli)]
                            + ([] if sort else ['--no-sort']))

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def test_suggestions_use_the_text_without_passwords_and_only_real_folders(self):
        self.assertEqual(self.run_main(), 0)
        call = self.calls()[0]
        self.assertIn('Médiathèque Ormesson', call['prompt'])
        self.assertNotIn('hunter2', call['prompt'])
        self.assertNotIn('mark42', call['prompt'])
        self.assertNotIn(str(self.library), call['prompt'])
        self.assertEqual(call['argv'][call['argv'].index('--tools') + 1], '')
        out = self.home / '.agent-bridge' / 'docxx-suggestions.json'
        self.assertEqual(out.stat().st_mode & 0o777, 0o600)
        items = load_suggestions(out)
        by_name = {v['name']: v for v in items.values()}
        self.assertEqual(by_name['ticket.pdf']['folder'], 'France/Médiathèque')
        self.assertEqual((by_name['scan.pdf']['folder'], by_name['scan.pdf']['junk']), (None, True))
        rows = {r['original_name']: r for r in docxx_projection(self.state, owner=True, suggestions=items)['records']}
        self.assertEqual(rows['ticket.pdf']['suggest'], {'folder': 'France/Médiathèque', 'why': 'Билет медиатеки'})
        self.assertEqual(rows['scan.pdf']['suggest'], {'junk': True, 'why': 'Пустой скан'})

        self.run_main()
        self.assertEqual(len(self.calls()), 1)  # Documents already guessed are not asked again.

    def test_mark_2026_11_02_documents_sort_themselves_and_copies_go_to_trash(self):
        journal = json.loads((self.state / 'gmail-journal.json').read_text())
        for name, extra in (('letter.pdf', {}), ('ticket copy.pdf', {'sha256': SHA, 'size': 14})):
            path = self.library / REVIEW / name
            path.write_bytes(b'%PDF ' + name.encode())
            journal['attachments'][name] = {'state': 'delivered', 'needs_review': True, 'name': name,
                                            'destination': str(path), 'delivered_at': time.time() - 30, **extra}
        (self.state / 'gmail-journal.json').write_text(json.dumps(journal), encoding='utf-8')
        self.assertEqual(self.run_main(sort=True), 0)
        self.assertTrue((self.library / 'France/Médiathèque/ticket.pdf').exists())
        self.assertTrue((self.library / '90 — Archive/letter.pdf').exists())
        left = sorted(p.name for p in (self.library / REVIEW).iterdir() if p.is_file())
        self.assertEqual(left, [])  # Junk and the second copy of the ticket went to the trash folder.
        trash = sorted(p.name for p in (self.library / '10 — 📥 To review' / 'Корзина').iterdir())
        self.assertEqual(trash, ['scan.pdf', 'ticket copy.pdf'])
        status = json.loads((self.home / '.agent-bridge' / 'docxx-suggestions.json').read_text())['status']
        self.assertEqual(status['sorted'], {'move': 1, 'archive': 1, 'trash': 2})

    def test_documents_without_a_guess_wait_and_nothing_moves_with_no_sort(self):
        self.run_main()
        self.assertTrue((self.library / REVIEW / 'ticket.pdf').exists())

    def test_credential_values_on_their_own_line_are_dropped_too(self):
        cleaned = SUGGEST.clean_text('Bibliothèque\nMot de passe\nprivate-secret\nIdentifiant :\nmark42\nValable 1h')
        self.assertEqual(cleaned, 'Bibliothèque\nValable 1h')

    def test_documents_without_a_journal_hash_use_the_file_itself(self):
        db = sqlite3.connect(self.state / 'operations.sqlite3')
        db.execute('INSERT INTO extractions VALUES (?,?,?,?)', (hashlib.sha256(b'%PDF synthetic').hexdigest(), 'pdf',
                   '2026-10-24T10:00:00Z', 'Avis d impôt sur le revenu 2026'))
        db.commit()
        db.close()
        self.run_main()
        self.assertIn('Avis d impôt sur le revenu', self.calls()[0]['prompt'])

    def test_a_guess_whose_folder_disappeared_is_asked_again(self):
        self.run_main()
        (self.library / 'France/Médiathèque').rename(self.library / 'France/Bibliothèque')
        self.run_main()
        self.assertEqual(len(self.calls()), 2)
        self.assertIn('ticket.pdf', self.calls()[1]['prompt'])
        self.assertNotIn('scan.pdf', self.calls()[1]['prompt'])

    def test_public_projection_never_carries_suggestions(self):
        self.run_main()
        items = load_suggestions(self.home / '.agent-bridge' / 'docxx-suggestions.json')
        self.assertEqual(docxx_projection(self.state, owner=False, suggestions=items), {'state': 'owner_required'})

    def test_reply_with_a_trailing_object_or_prose_uses_the_first_object(self):
        # Bead hermes-jarvis-0h5.4.11: «Extra data: line 3 column 1» from a reply with two objects.
        first = '{"a": {"folder": "Банк", "why": "выписка"}}'
        for reply in (first + '\n\n{"note": 1}', 'Вот ответ:\n' + first + '\nГотово {без JSON}'):
            got = SUGGEST.parse_reply(reply, {'a'}, {'Банк'})
            self.assertEqual(got['a']['folder'], 'Банк')
        got = SUGGEST.parse_reply('Пример: {"x": 1}\n' + first, {'a'}, {'Банк'})
        self.assertEqual(got['a']['folder'], 'Банк')
        for broken in ('нет ответа {сломано', '{"a": {"folder": "Ба', '{}'):
            with self.assertRaises(ValueError):
                SUGGEST.parse_reply(broken, {'a'}, {'Банк'})

    def test_claude_limit_starts_the_shared_pause_and_is_not_a_failed_job(self):
        # Bead hermes-jarvis-0h5.157: 219 runs in a row hit the weekly limit and exited 1.
        self.stub_limit()
        with patch.dict(os.environ, {'FAKE_CLAUDE_LIMIT': 'weekly'}):
            self.assertEqual(self.run_main(), 0)
        self.assertEqual([c[:2] for c in self.limit_calls()], [['hit', 'docxx-suggest']])
        self.assertFalse(self.status()['ok'])
        self.assertTrue(self.status()['reason'].startswith("claude_limit: You've hit your weekly limit"))

    def test_limit_of_one_model_does_not_pause_the_other_jobs(self):
        self.stub_limit()
        with patch.dict(os.environ, {'FAKE_CLAUDE_LIMIT': 'Sonnet'}):
            self.assertEqual(self.run_main(), 1)
        self.assertTrue(self.status()['reason'].startswith('claude_limit:'))
        self.assertEqual(self.limit_calls(), [])

    def test_paused_run_does_not_call_claude(self):
        self.stub_limit(paused=True)
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.status()['reason'], 'claude_limit_paused until 2099-01-01T12:00:00Z')
        self.assertEqual(self.status()['pending'], 2)

    def test_first_good_answer_clears_the_pause(self):
        self.stub_limit()
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.limit_calls(), [['clear', 'docxx-suggest']])

    def test_limit_without_a_working_helper_is_still_a_failed_job(self):
        with patch.dict(os.environ, {'FAKE_CLAUDE_LIMIT': 'weekly'}):
            self.assertEqual(self.run_main(), 1)
            self.helper.write_text('def paused():\n    raise OSError\ndef hit(source, text):\n    raise OSError\n')
            self.assertEqual(self.run_main(), 1)

    def test_deploy_installs_the_job(self):
        deploy = (BUILDER / 'deploy_to_scripts.sh').read_text()
        self.assertIn('cp "$SRC_DIR/docxx_suggest.py"', deploy)
        self.assertIn('py_compile docxx_suggest.py', deploy)
        plist = (BUILDER / 'launchd' / 'com.pirajoke.docxx-suggest.plist.template').read_text()
        self.assertIn('__SCRIPTS_DIR__/docxx_suggest.py', plist)
        # 22.11: an auto-deploy re-rendered the plist with bare python3 and dropped hq-runner (Drive access).
        self.assertIn('<string>__DOCXX_LAUNCHER__</string>', plist)
        self.assertIn('$HOME/Applications/hq-runner/hq-runner', deploy)
        self.assertIn('s|__DOCXX_LAUNCHER__|$SUGGEST_LAUNCHER|g', deploy)


if __name__ == '__main__':
    unittest.main()
