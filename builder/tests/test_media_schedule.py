"""Behavioral contract for the Instagram schedule and publishing queue."""

import copy
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from dashboard_builder import media_direct_publish, media_schedule


DAYS = ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')
ACCOUNT = 'art_euphoria_club'
RECEIPT = {
    'url': 'https://www.instagram.com/p/TEST/',
    'publication_id': 81,
    'status': 'published',
}


def utc(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(timezone.utc)


def config_input():
    return {
        'account': ACCOUNT,
        'timezone': 'Europe/Paris',
        'week': {
            day: [
                {'time': '11:31', 'source': 'buffer'},
                {'time': '14:20', 'source': 'reference'},
                {'time': '18:17', 'source': 'buffer'},
            ]
            for day in DAYS
        },
    }


class MediaScheduleTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / 'factory.db'
        self.config = media_schedule.validate_config(config_input())
        self.now = utc('2026-12-14T10:00:00Z')

    def draft(self, suffix):
        return {
            'idempotency_key': f'wave-plan-{suffix}',
            'title': f'Hokusai study {suffix}',
            'caption': f'A crest in the foreground echoes the mountain. {suffix}',
            'images': [
                f'https://images.example.com/{suffix}/wave.jpg',
                f'https://images.example.com/{suffix}/fuji.jpg',
            ],
        }

    def enqueue(self, suffix='one', *, now=None, **changes):
        body = {**self.draft(suffix), **changes}
        return media_schedule.enqueue(self.config, body, db_path=self.db, now=now or self.now)

    def overview(self, *, now=None, provider_configured=False):
        return media_schedule.overview(
            self.config, db_path=self.db, now=now or self.now,
            provider_configured=provider_configured,
        )

    def dispatch(self, publish, now, *, configured=True):
        return media_schedule.dispatch_due(
            self.config, publish, db_path=self.db, now=now,
            provider_configured=configured,
        )

    def test_ac1_assigns_next_future_slot_in_local_order_across_midnight(self):
        # A slot at exactly this instant has already started.
        now = utc('2026-12-14T10:31:00Z')
        rows = [self.enqueue(suffix, now=now) for suffix in ('one', 'two', 'three')]
        self.assertEqual([utc(row['due_at']) for row in rows], [
            utc('2026-12-14T13:20:00Z'),
            utc('2026-12-14T17:17:00Z'),
            utc('2026-12-15T10:31:00Z'),
        ])
        self.assertTrue(all(isinstance(row['id'], str) and row['id'] for row in rows))
        self.assertEqual(len({row['id'] for row in rows}), 3)
        self.assertEqual([row['status'] for row in rows], ['queued'] * 3)

    def test_ec1_paris_clock_stays_local_when_utc_offset_changes(self):
        winter = self.enqueue('winter', now=utc('2026-12-14T08:00:00Z'))
        summer = self.enqueue('summer', now=utc('2027-07-12T08:00:00Z'))
        self.assertEqual(utc(winter['due_at']), utc('2026-12-14T10:31:00Z'))
        self.assertEqual(utc(summer['due_at']), utc('2027-07-12T09:31:00Z'))

    def test_ec2_concurrent_requests_claim_distinct_calendar_slots(self):
        # Warm the database so this tests slot reservation rather than schema setup.
        occupied = self.enqueue('existing')
        start = threading.Barrier(2, timeout=5)

        def reserve(suffix):
            start.wait()
            return self.enqueue(suffix)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(reserve, 'parallel-a')
            second = pool.submit(reserve, 'parallel-b')
            rows = [first.result(timeout=10), second.result(timeout=10)]

        self.assertEqual(utc(occupied['due_at']), utc('2026-12-14T10:31:00Z'))
        self.assertEqual({utc(row['due_at']) for row in rows}, {
            utc('2026-12-14T13:20:00Z'), utc('2026-12-14T17:17:00Z'),
        })

    def test_ec3_repeat_request_reuses_original_slot_and_rejects_changed_content(self):
        first = self.enqueue()
        repeat = self.enqueue(now=self.now + timedelta(minutes=45))
        self.assertEqual((repeat['id'], repeat['due_at']), (first['id'], first['due_at']))
        with self.assertRaises(media_schedule.ScheduleError):
            self.enqueue(caption='A different edition for an existing key.')
        self.assertEqual(len(self.overview()['queue']), 1)

    def test_ac2_overview_shows_channel_source_and_status_without_image_urls(self):
        row = self.enqueue()
        display = self.overview()
        self.assertEqual(display['account'], ACCOUNT)
        self.assertEqual(display['timezone'], 'Europe/Paris')
        self.assertEqual(display['week'], config_input()['week'])
        self.assertIsInstance(display['slots'], list)
        self.assertTrue(display['slots'])
        self.assertIs(display['provider_configured'], False)
        self.assertIs(self.overview(provider_configured=True)['provider_configured'], True)
        queued, = display['queue']
        self.assertEqual((queued['id'], queued['status'], queued['due_at']),
                         (row['id'], 'queued', row['due_at']))
        for image in self.draft('one')['images']:
            self.assertNotIn(image, json.dumps(display))

    def test_err1_rejects_invalid_calendar_and_unsafe_draft(self):
        duplicate = copy.deepcopy(config_input())
        duplicate['week']['mon'][1]['time'] = '11:31'
        invalid_time = copy.deepcopy(config_input())
        invalid_time['week']['fri'][1]['time'] = '25:01'
        for invalid in ({**config_input(), 'timezone': 'Europe/Unknown'}, duplicate, invalid_time):
            with self.subTest(calendar=invalid['timezone']), self.assertRaises(media_schedule.ScheduleError):
                media_schedule.validate_config(invalid)

        for changes in (
            {'images': ['https://images.example.com/wave.jpg']},
            {'images': ['https://images.example.com/wave.jpg'] * 21},
            {'images': ['https://images.example.com/wave.jpg', 'http://images.example.com/fuji.jpg']},
            {'images': ['https://images.example.com/wave.jpg', 'https://127.0.0.1/fuji.jpg']},
            {'caption': '   '},
            {'idempotency_key': 'x'},
        ):
            with self.subTest(changes=changes), self.assertRaises(media_schedule.ScheduleError):
                self.enqueue(**changes)
        self.assertEqual(self.overview()['queue'], [])

    def test_ac3_dispatch_requires_due_slot_provider_and_verified_receipt(self):
        row = self.enqueue()
        due = utc(row['due_at'])
        publish = Mock(return_value=RECEIPT)

        self.dispatch(publish, due - timedelta(seconds=1))
        self.dispatch(publish, due, configured=False)
        publish.assert_not_called()
        self.assertEqual(self.overview(now=due)['queue'][0]['status'], 'queued')

        published, = self.dispatch(publish, due)
        publish.assert_called_once()
        manifest, = publish.call_args.args
        self.assertEqual(manifest['id'], row['id'])
        self.assertEqual(manifest['account'], ACCOUNT)
        self.assertEqual(manifest['platform'], 'instagram')
        self.assertEqual(utc(manifest['publish_at']), due)
        for field in ('title', 'caption', 'images'):
            self.assertEqual(manifest[field], self.draft('one')[field])
        self.assertEqual(published['status'], 'published')
        self.assertEqual(self.overview(now=due + timedelta(minutes=1))['queue'][0]['status'], 'published')
        self.dispatch(publish, due + timedelta(minutes=1))
        publish.assert_called_once()

    def test_ec4_concurrent_worker_ticks_cannot_publish_the_same_job_twice(self):
        due = utc(self.enqueue()['due_at'])
        publish = Mock(return_value=RECEIPT)
        start = threading.Barrier(2, timeout=5)

        def tick():
            start.wait()
            return self.dispatch(publish, due)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(tick)
            second = pool.submit(tick)
            first.result(timeout=10)
            second.result(timeout=10)

        publish.assert_called_once()
        self.assertEqual(self.overview(now=due)['queue'][0]['status'], 'published')

    def test_ec5_only_the_in_grace_slot_publishes_and_missed_slots_do_not_catch_up(self):
        expired = self.enqueue('expired')
        in_grace = self.enqueue('in-grace')
        now = utc(in_grace['due_at']) + timedelta(minutes=10)
        publish = Mock(return_value=RECEIPT)

        self.dispatch(publish, now)
        publish.assert_called_once()
        manifest, = publish.call_args.args
        self.assertEqual(manifest['id'], in_grace['id'])
        rows = {row['id']: row for row in self.overview(now=now)['queue']}
        self.assertEqual(rows[in_grace['id']]['status'], 'published')
        # The expired post waits for the next free slot instead of being lost.
        moved = rows[expired['id']]
        self.assertEqual((moved['status'], moved['reason']), ('queued', 'slot_missed'))
        self.assertGreater(utc(moved['due_at']), now)

    def test_ec5b_without_provider_posts_wait_in_order_for_the_next_free_slots(self):
        first = self.enqueue('first')
        second = self.enqueue('second')
        later = self.enqueue('later')
        # Both early slots pass while there is no API access; the third is still ahead.
        now = utc(second['due_at']) + timedelta(minutes=11)
        self.assertLess(now, utc(later['due_at']))

        self.assertEqual(self.dispatch(None, now, configured=False), [])
        rows = {row['id']: row for row in self.overview(now=now)['queue']}
        self.assertEqual(rows[later['id']]['due_at'], later['due_at'])
        self.assertNotIn('reason', rows[later['id']])
        moved = [rows[first['id']], rows[second['id']]]
        self.assertEqual({(row['status'], row['reason']) for row in moved}, {('queued', 'waiting_provider')})
        # Original order is kept, and no slot is shared with the post already planned.
        self.assertLess(utc(later['due_at']), utc(moved[0]['due_at']))
        self.assertLess(utc(moved[0]['due_at']), utc(moved[1]['due_at']))

        # A second tick before the new slot changes nothing.
        self.dispatch(None, now + timedelta(minutes=1), configured=False)
        again = {row['id']: row['due_at'] for row in self.overview(now=now)['queue']}
        self.assertEqual(again[first['id']], moved[0]['due_at'])

        # Once access appears, the waiting post goes out in its new slot exactly once.
        publish = Mock(return_value=RECEIPT)
        due = utc(moved[0]['due_at'])
        self.dispatch(publish, due)
        self.dispatch(publish, due + timedelta(minutes=1))
        publish.assert_called_once()
        manifest, = publish.call_args.args
        self.assertEqual((manifest['id'], manifest['publish_at']), (first['id'], moved[0]['due_at']))
        published = {row['id']: row for row in self.overview(now=due)['queue']}[first['id']]
        self.assertEqual(published['status'], 'published')
        self.assertNotIn('reason', published)

    def test_ec5d_editorial_filter_outage_is_reported_separately_from_missing_access(self):
        row = self.enqueue('filter')
        now = utc(row['due_at']) + timedelta(minutes=11)
        media_schedule.dispatch_due(self.config, None, db_path=self.db, now=now, provider_configured=False,
                                    unavailable_reason='editorial_filter_unavailable')
        moved, = self.overview(now=now)['queue']
        self.assertEqual((moved['status'], moved['reason']), ('queued', 'editorial_filter_unavailable'))
        with self.assertRaises(media_schedule.ScheduleError):
            media_schedule.dispatch_due(self.config, None, db_path=self.db, now=now,
                                        unavailable_reason='anything')

    def test_ec5c_post_is_marked_missed_only_when_no_free_slot_remains(self):
        row = self.enqueue('only')
        now = utc(row['due_at']) + timedelta(minutes=11)
        full = dict(self.config, week={day: [] for day in DAYS})
        media_schedule.dispatch_due(full, None, db_path=self.db, now=now, provider_configured=False)
        missed, = self.overview(now=now)['queue']
        self.assertEqual((missed['status'], missed['reason']), ('missed', 'no_free_slot'))

    def test_err2_ambiguous_network_failure_blocks_and_does_not_retry(self):
        due = utc(self.enqueue()['due_at'])
        publish = Mock(side_effect=TimeoutError('The provider may have accepted the send'))

        blocked, = self.dispatch(publish, due)
        self.assertEqual(blocked['status'], 'blocked')
        self.dispatch(publish, due + timedelta(minutes=1))
        publish.assert_called_once()
        self.assertEqual(self.overview(now=due)['queue'][0]['status'], 'blocked')

    def test_err3_invalid_receipt_never_counts_as_published(self):
        due = utc(self.enqueue()['due_at'])
        publish = Mock(return_value={**RECEIPT, 'publication_id': 0})

        self.dispatch(publish, due)
        self.dispatch(publish, due + timedelta(minutes=1))
        publish.assert_called_once()
        self.assertEqual(self.overview(now=due)['queue'][0]['status'], 'blocked')

    def test_retry_respects_day_capacity_and_the_sunday_boundary(self):
        first = self.enqueue("first")
        later = self.enqueue("later")
        due = utc(first["due_at"])
        refusal = Mock(side_effect=media_direct_publish.NotSent("provider_refused"))
        moved, = media_schedule.dispatch_due(self.config, refusal, db_path=self.db, now=due,
                                             provider_configured=True, per_day=1)
        zone = ZoneInfo(self.config["timezone"])
        self.assertGreater(utc(moved["due_at"]).astimezone(zone).date(),
                           utc(later["due_at"]).astimezone(zone).date())

        # A Saturday refusal with no room must leave Sunday's weekly fill alone.
        saturday = datetime(2026, 12, 19, 17, tzinfo=timezone.utc)
        last = self.enqueue("last", now=saturday)
        last_due = utc(last["due_at"])
        missed, = media_schedule.dispatch_due(self.config, refusal, db_path=self.db, now=last_due,
                                              provider_configured=True, per_day=1)
        self.assertEqual((missed["status"], missed["reason"], missed["due_at"]),
                         ("missed", "no_free_slot", last["due_at"]))

    def test_a_moved_post_without_room_is_missed_for_lack_of_room(self):
        row = self.enqueue('moved')
        hiccup = Mock(side_effect=media_direct_publish.NotSent('provider_http_503'))
        moved, = self.dispatch(hiccup, utc(row['due_at']))
        self.assertEqual((moved['status'], moved['reason']), ('queued', 'send_failed'))
        full = dict(self.config, week={day: [] for day in DAYS})
        due = utc(moved['due_at'])
        media_schedule.dispatch_due(full, None, db_path=self.db, now=due + timedelta(minutes=11),
                                    provider_configured=False)
        missed, = self.overview(now=due)['queue']
        self.assertEqual((missed['status'], missed['reason']), ('missed', 'no_free_slot'))

    def test_only_a_real_refusal_counts_toward_blocking(self):
        row = self.enqueue('flaky')
        hiccup = Mock(side_effect=media_direct_publish.NotSent('provider_http_503'))
        for _ in range(3):
            row, = self.dispatch(hiccup, utc(row['due_at']))
            self.assertEqual((row['status'], row['reason']), ('queued', 'send_failed'))
        self.assertEqual(hiccup.call_count, 3)
        for reason in ('provider_refused', 'provider_http_401', 'buffer_channel_disconnected',
                       'buffer_channel_mismatch', 'buffer_instagram_needs_professional_account'):
            with self.subTest(reason=reason):
                self.assertTrue(media_schedule._refused(reason))
        for reason in ('provider_http_503', 'provider_response_unavailable', 'buffer_asset_not_ready',
                       'provider_graphql_error'):
            with self.subTest(reason=reason):
                self.assertFalse(media_schedule._refused(reason))

    def test_owner_planning_gives_a_refused_post_a_fresh_start(self):
        row = self.enqueue('refused')
        refusal = Mock(side_effect=media_direct_publish.NotSent('provider_refused'))
        moved, = self.dispatch(refusal, utc(row['due_at']))
        self.assertEqual(moved['status'], 'queued')
        media_schedule.publish_now(self.config, moved['id'], db_path=self.db, now=utc(row['due_at']))
        again, = self.dispatch(refusal, utc(row['due_at']) + timedelta(minutes=1))
        # The owner's action reset the count: one more refusal moves it instead of blocking it.
        self.assertEqual((again['status'], again['reason']), ('queued', 'send_failed'))

    def test_ac4_cancelled_job_leaves_an_audit_row_and_frees_the_future_slot(self):
        cancelled = self.enqueue('cancelled')
        media_schedule.cancel(self.config, cancelled['id'], db_path=self.db, now=self.now)
        replacement = self.enqueue('replacement')
        self.assertEqual(replacement['due_at'], cancelled['due_at'])
        due = utc(replacement['due_at'])
        publish = Mock(return_value=RECEIPT)

        self.dispatch(publish, due)
        publish.assert_called_once()
        manifest, = publish.call_args.args
        self.assertEqual(manifest['id'], replacement['id'])
        rows = {row['id']: row['status'] for row in self.overview(now=due)['queue']}
        self.assertEqual(rows, {cancelled['id']: 'cancelled', replacement['id']: 'published'})
        with self.assertRaises(media_schedule.ScheduleError):
            media_schedule.cancel(self.config, replacement['id'], db_path=self.db, now=due)

    def test_ec6_claimed_job_cannot_be_cancelled_during_the_provider_call(self):
        row = self.enqueue()
        due = utc(row['due_at'])

        def publish(manifest):
            self.assertEqual(manifest['id'], row['id'])
            with self.assertRaises(media_schedule.ScheduleError):
                media_schedule.cancel(self.config, row['id'], db_path=self.db, now=due)
            return RECEIPT

        published, = self.dispatch(publish, due)
        self.assertEqual(published['status'], 'published')


if __name__ == '__main__':
    unittest.main()
