import tempfile
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path
from dashboard_builder.personal_kanban import Board, Conflict, RequestRejected


class Issues:
    def __init__(self):
        self.rows = {}
        self.private = True
        self.lose_response = False

    def __call__(self, method, path, data=None):
        if path in ('repos/owner/tasks', 'repos/owner/other'):
            return {'private': self.private}
        if method == 'GET' and '?' in path:
            return [i.copy() for i in self.rows.values() if 'state=all' in path or i['state'] == 'open']
        if method == 'POST':
            n = len(self.rows) + 1
            self.rows[n] = dict(data, number=n, state='open')
            if self.lose_response:
                raise TimeoutError()
            return self.rows[n].copy()
        n = int(path.rsplit('/', 1)[1])
        if method == 'PATCH':
            self.rows[n].update(data)
        return self.rows[n].copy()


class BoardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.issues = Issues()
        self.board = Board(api=self.issues, repo='owner/tasks', ledger=Path(temp.name)/'requests.db')
        self.draft = dict(title='Test card', project='Studio', plan='2026-11-20', source_key='voice:1')

    def test_single_card_across_status_plan_close_and_reopen(self):
        card = self.board.apply('create_task', self.draft)
        self.assertEqual(card['due'], '')
        again = self.board.apply('create_task', self.draft)
        self.assertEqual(again, card)
        def change(status):
            return self.board.apply('update_task', dict(id=card['id'], revision=card['revision'], status=status))
        old = card.copy()
        card = change('doing')
        with self.assertRaises(Conflict):
            self.board.apply('update_task', dict(id=old['id'], revision=old['revision'], status='done'))
        card = change('done')
        self.assertFalse(self.board.list())
        self.assertEqual(self.board.list(True), [card])
        card = change('todo')
        self.assertEqual(self.board.list(), [card])

    def test_unknown_create_reconciles_closed_issue(self):
        self.issues.lose_response = True
        with self.assertRaises(TimeoutError):
            self.board.apply('create_task', self.draft)
        self.issues.rows[1]['state'] = 'closed'
        self.assertEqual(self.board.apply('create_task', self.draft)['status'], 'done')
        self.assertEqual(len(self.issues.rows), 1)
        with self.assertRaises(Conflict):
            self.board.apply('create_task', dict(self.draft, title='Different card'))

    def test_confirmed_rejection_retries_original_key(self):
        def rejected(method, path, data=None):
            if method == 'POST':
                raise RequestRejected('HTTP 422')
            return self.issues(method, path, data)
        self.board.api = rejected
        with self.assertRaises(RequestRejected):
            self.board.apply('create_task', self.draft)
        self.board.api = self.issues
        self.assertEqual(self.board.apply('create_task', self.draft)['id'], 1)
        self.assertEqual(len(self.issues.rows), 1)

    def test_request_ledger_scoped_to_repo(self):
        self.board.apply('create_task', self.draft)
        other_api = Issues()
        other = Board(api=other_api, repo='owner/other', ledger=self.board.ledger)
        other_api.rows[1] = {'body': 'unrelated', 'number': 1, 'state': 'open'}
        card = other.apply('create_task', self.draft)
        self.assertEqual(card['id'], 2)
        self.assertIn('/owner/other/', card['url'])
        self.assertEqual(len(other_api.rows), 2)

    def test_private_only_and_nonboard_issue(self):
        self.issues.rows[99] = dict(body='ordinary issue', state='open')
        self.assertFalse(self.board.list())
        with self.assertRaises(Conflict):
            self.board.apply('update_task', dict(id=99, revision='x', status='done'))
        self.issues.private = False
        with self.assertRaises(RuntimeError):
            Board(api=self.issues, repo='owner/tasks')


class CardKindTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.issues = Issues()
        self.board = Board(api=self.issues, repo='owner/tasks', ledger=Path(temp.name)/'requests.db')

    def make(self, key, **extra):
        return self.board.apply('create_task', dict(title='Card ' + key, source_key=key, **extra))

    def test_kind_from_labels_with_legacy_idea_and_default_task(self):
        plain = self.make('a')
        self.assertEqual(plain['kind'], 'task')
        self.assertEqual(self.issues.rows[1]['labels'], ['command-center'])
        for number, labels, kind in ((1, [{'name': 'command-center'}, {'name': 'idea'}], 'idea'),
                                     (1, ['command-center', 'type:goal'], 'goal'),
                                     (1, [{'name': 'type:waiting'}], 'waiting'),
                                     (1, [{'name': 'bug'}], 'task')):
            self.issues.rows[number]['labels'] = labels
            self.assertEqual(self.board.list()[0]['kind'], kind)

    def test_revision_ignores_labels(self):
        card = self.make('a')
        self.issues.rows[1]['labels'] = ['command-center', 'type:idea']
        again = self.board.list()[0]
        self.assertEqual(again['revision'], card['revision'])
        self.assertEqual(again['kind'], 'idea')

    def test_create_with_kind_sets_label_and_keeps_retry(self):
        card = self.make('w', kind='waiting')
        self.assertEqual(card['kind'], 'waiting')
        self.assertEqual(self.issues.rows[1]['labels'], ['command-center', 'type:waiting'])
        self.assertEqual(self.make('w', kind='waiting'), card)
        with self.assertRaises(Conflict):
            self.make('w', kind='idea')
        for bad in ('bogus', '', None):
            with self.assertRaises(ValueError):
                self.make('x', kind=bad)
        self.assertEqual(len(self.issues.rows), 1)

    def test_list_kind_filter_and_day_overdue_only_tasks(self):
        today = datetime.now(ZoneInfo('Europe/Paris')).date().isoformat()
        self.make('t', plan=today, due='2020-01-01')
        self.make('i', kind='idea', plan=today, due='2020-01-01')
        self.make('g', kind='goal')
        kinds = lambda **f: [c['kind'] for c in self.board.apply('list_tasks', f)]
        self.assertEqual(sorted(kinds()), ['goal', 'idea', 'task'])
        self.assertEqual(kinds(kind='idea'), ['idea'])
        self.assertEqual(kinds(kind='task'), ['task'])
        self.assertEqual(kinds(view='day'), ['task'])
        self.assertEqual(kinds(view='overdue'), ['task'])
        self.assertEqual(kinds(view='day', kind='idea'), [])
        with self.assertRaises(ValueError):
            self.board.apply('list_tasks', {'kind': 'bogus'})

    def test_update_kind_swaps_type_labels_and_keeps_others(self):
        card = self.make('a')
        self.issues.rows[1]['labels'] = [{'name': 'command-center'}, {'name': 'idea'}, {'name': 'type:goal'}, {'name': 'keep'}]
        card = self.board.list()[0]
        card = self.board.apply('update_task', dict(id=1, revision=card['revision'], kind='waiting'))
        self.assertEqual(card['kind'], 'waiting')
        self.assertEqual(self.issues.rows[1]['labels'], ['command-center', 'keep', 'type:waiting'])
        self.assertEqual(card['status'], 'todo')
        stale = card['revision']
        self.issues.rows[1]['updated_at'] = 'later'
        with self.assertRaises(Conflict):
            self.board.apply('update_task', dict(id=1, revision=stale, kind='idea'))
        card = self.board.list()[0]
        card = self.board.apply('update_task', dict(id=1, revision=card['revision'], kind='task'))
        self.assertEqual(card['kind'], 'task')
        self.assertEqual(self.issues.rows[1]['labels'], ['command-center', 'keep'])
        with self.assertRaises(ValueError):
            self.board.apply('update_task', dict(id=1, revision=card['revision'], kind='bogus'))
        self.assertEqual(self.issues.rows[1]['labels'], ['command-center', 'keep'])

    def test_same_kind_does_not_send_labels(self):
        card = self.make('g', kind='goal')
        sent = []
        def spy(method, path, data=None):
            if method == 'PATCH':
                sent.append(data)
            return self.issues(method, path, data)
        self.board.api = spy
        self.board.apply('update_task', dict(id=1, revision=card['revision'], kind='goal'))
        self.assertNotIn('labels', sent[0])
        self.assertEqual(self.issues.rows[1]['labels'], ['command-center', 'type:goal'])

    def test_update_without_kind_leaves_labels_alone(self):
        card = self.make('g', kind='goal')
        self.board.apply('update_task', dict(id=1, revision=card['revision'], status='doing'))
        self.assertEqual(self.issues.rows[1]['labels'], ['command-center', 'type:goal'])
