"""Daily Media delivery with temporary queue data and a fake Jarvis transport."""

from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import media_day_report as cli
from dashboard_builder import media_buffer, media_day_report as report, media_factory, media_schedule, media_schedule_runtime


NOW = datetime(2026, 12, 17, 21, 30, tzinfo=timezone.utc)
DAY = NOW.astimezone(report.PARIS).date()
WEEK = {day: [{"time": at, "source": "buffer"} for at in ("09:00", "18:00", "23:00")]
        for day in media_schedule.DAYS}


class ReportTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.db = self.folder / "factory.db"
        self.state = self.folder / "day-report"
        self.metrics = self.folder / "metrics.jsonl"
        env = patch.dict(os.environ, {"CONTENT_FACTORY_DB": str(self.db)})
        env.start()
        self.addCleanup(env.stop)
        stats = patch.object(cli, "stats_lines", return_value=[])  # live measurements stay out of tests
        stats.start()
        self.addCleanup(stats.stop)
        self.config = {}
        for key, lane in media_schedule_runtime.LANES.items():
            raw = {"account": lane.account or "fixture_art", "timezone": "Europe/Paris", "week": WEEK}
            config_file = self.folder / lane.config
            config_file.write_text(json.dumps(raw))
            config_file.chmod(0o600)
            self.config[key] = media_schedule.validate_config(raw, platform=lane.network)

    def put(self, lane, key, title, due, status="queued", reason=None, url=None, publication_id=None,
            cancelled=False):
        with media_schedule._db(self.db) as conn, conn:
            conn.execute("""
                INSERT INTO media_schedule_queue
                    (id, account, request_key, title, due_at, status, reason, url, publication_id,
                     owner_cancelled, payload, text)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '')
            """, (key, media_schedule._queue_account(self.config[lane]), key, title,
                  media_schedule._stamp(due), status, reason, url, publication_id, int(cancelled)))

    def publication(self, lane, url, at):
        return media_factory.create_publication({
            "platform": media_schedule_runtime.LANES[lane].publication,
            "title": "Карточка", "url": url, "published_at": at.isoformat(),
        }, db_path=self.db)["id"]

    def get(self, period="today", now=NOW):
        data = report.overview(period, now=now, metrics_path=self.metrics)
        return data, {lane["id"]: lane for lane in data["lanes"]}

    def dispatch_restriction(self, per_day):
        day = NOW.astimezone(report.PARIS).replace(hour=0, minute=0)
        config = {**self.config["instagram"],
                  "week": {weekday: [{"time": at, "source": "buffer"} for at in ("09:00", "18:00", "20:00")]
                           for weekday in media_schedule.DAYS}}
        for hour in (9, 18, 20):
            slot = (day + timedelta(hours=hour)).astimezone(timezone.utc)
            media_schedule.enqueue(config, {
                "idempotency_key": f"restriction-{hour}", "title": f"Пост на {hour:02d}:00",
                "caption": f"Учебная карусель {hour}",
                "images": ["https://example.test/one.jpg", "https://example.test/two.jpg"],
                "due_at": media_schedule._stamp(slot),
            }, db_path=self.db, now=day + timedelta(hours=8))
        refused = Mock(side_effect=media_buffer.ProviderRestricted())
        attempted_at = day + timedelta(hours=9, minutes=1)
        result, = media_schedule.dispatch_due(config, refused, db_path=self.db, now=attempted_at,
                                              provider_configured=True, per_day=per_day)
        refused.assert_called_once()
        self.assertEqual(result["reason"], "provider_restricted")
        with media_schedule._db(self.db) as conn:
            row = conn.execute("SELECT paused_until FROM media_schedule_pauses WHERE account = ?",
                               (media_schedule._queue_account(config),)).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(datetime.fromisoformat(row["paused_until"]), attempted_at + timedelta(days=1))
        return day

    def test_receipts_use_paris_date_and_attach_only_measured_metrics(self):
        url = "https://www.instagram.com/p/FixtureA/"
        sent = datetime(2026, 12, 16, 23, 3, tzinfo=timezone.utc)
        yesterdays_due = sent - timedelta(minutes=10)
        publication_id = self.publication("instagram", url, sent)
        self.put("instagram", "out", "Абстрактный рисунок", yesterdays_due, "published",
                 url=url, publication_id=publication_id)
        legacy_url = "https://example.test/other"
        self.put("instagram", "legacy", "Другой рисунок", NOW - timedelta(hours=5), "published",
                 url=legacy_url)
        self.metrics.write_text(json.dumps({
            "brand": "art-euphoria", "network": "instagram", "sentAt": sent.isoformat(),
            "captured_at": NOW.isoformat(), "buffer_post_id": "fixture",
            "permalink": url + "?igsh=fixture", "metrics": {"views": 21, "comments": 0, "shares": None},
        }) + "\n")

        data, lanes = self.get()
        self.assertEqual(data["date"], DAY.isoformat())
        # Two deliveries today, but the first belonged to yesterday's plan.
        self.assertEqual(data["totals"]["plan"], 1)
        self.assertEqual(data["totals"]["published"], 2)
        first, legacy = lanes["instagram"]["published"]
        self.assertEqual((first["time"], first["url"], first["metrics"]), ("00:03", url, {"views": 21, "comments": 0}))
        self.assertEqual(first["note"], "Из вчерашнего плана")
        self.assertEqual(data["totals"]["progress"], "Вышло 1/1 · +1 из вчерашнего плана")
        self.assertIn("**Медиа 17.12: вышло 1/1 · +1 из вчерашнего плана**", cli.render(data))
        self.assertNotIn("metrics", legacy)
        self.assertEqual(legacy["note"], "Время по расписанию")
        self.assertEqual(lanes["instagram-ai"]["plan"], 0)

        data, lanes = self.get("yesterday")
        self.assertEqual(data["totals"]["published"], 0)
        self.assertEqual(data["totals"]["plan"], 1)
        self.assertEqual(lanes["instagram"]["failed"][0]["note"], "Опубликовано позже · 17.12 00:03")

    def test_lane_with_only_failures_counts_every_scheduled_post(self):
        self.put("instagram-ai", "blocked", "Учебная карусель", NOW - timedelta(hours=4),
                 "blocked", "provider_restricted")
        self.put("instagram-ai", "missed", "Этюд", NOW - timedelta(hours=2), "missed", "no_free_slot")
        data, lanes = self.get()
        lane = lanes["instagram-ai"]
        self.assertEqual(lane["plan"], 2)
        self.assertEqual(len(lane["failed"]), 2)
        self.assertEqual(lane["published"], [])
        text = cli.render(data)
        self.assertTrue(text.startswith("📋 **Медиа 17.12: вышло 0 из 2**"))
        self.assertIn("⚠️ **Не вышло**\n• AI Singularity, Instagram: ", text)

    def test_at_0045_only_future_slots_and_no_failure_warning(self):
        night = datetime(2026, 12, 16, 23, 45, tzinfo=timezone.utc)
        noon = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
        self.put("instagram", "later", "Позже", noon)
        self.put("instagram", "blocked-ahead", "Следом", noon + timedelta(hours=4),
                 "blocked", "provider_restricted")
        self.put("x", "yesterday-miss", "Вчера", night - timedelta(hours=2), "missed", "no_free_slot")
        today, lanes = self.get(now=night)
        self.assertEqual(today["status"], "✅ Всё по плану")
        self.assertEqual(today["totals"]["due"], 0)
        self.assertEqual(today["totals"]["failed"], 0)
        self.assertEqual(lanes["instagram"]["progress"], "Впереди 2 · ближайший 13:00")
        self.assertEqual(len(lanes["instagram"]["queued"]), 2)
        self.assertNotIn("Не вышло", cli.render(today))
        self.assertNotIn("0/2", cli.render(today))
        yesterday, _ = self.get("yesterday", now=night)
        self.assertEqual(yesterday["totals"]["progress"], "0/1")
        self.assertTrue(yesterday["status"].startswith("⚠️ Не вышло 1"))

        later, _ = self.get(now=noon + timedelta(hours=4))
        self.assertEqual(later["totals"]["due"], 2)
        self.assertTrue(later["status"].startswith("⚠️ Не вышло 2"))

    def test_early_publish_is_visible_on_receipt_day_and_on_scheduled_day(self):
        sent = datetime(2026, 12, 16, 22, 55, tzinfo=timezone.utc)
        due = sent + timedelta(hours=12)
        url = "https://x.com/example/status/555"
        publication_id = self.publication("x", url, sent)
        self.put("x", "early", "Раньше слота", due, "published", url=url, publication_id=publication_id)
        closed, lanes = self.get("yesterday")
        self.assertEqual(lanes["x"]["published"][0]["note"], "Из плана следующих дней")
        self.assertEqual(closed["totals"]["progress"], "0/0 · +1 из плана следующих дней")
        today, lanes = self.get()
        self.assertEqual(lanes["x"]["published"][0]["note"], "Вышло заранее · 16.12 23:55")
        self.assertEqual(today["totals"]["progress"], "Вышло 1 из 1")
        self.assertEqual(today["status"], "✅ Всё по плану")

    def test_title_strips_only_its_brand_or_display_name(self):
        (self.folder / "channel-directory.json").write_text(json.dumps({"channels": [{
            "id": "fixture-instagram", "group": "personal", "name": "Учебная студия",
            "platform": "instagram", "url": "https://www.instagram.com/fixture_art/",
        }]}))
        for offset, title in (
            (4, "Art Euphoria Club · Surprised!"),
            (3, "Учебная студия · Пейзаж"),
            (2, "Другая студия · Название"),
            (1, "· Часть названия"),
        ):
            self.put("instagram", str(offset), title, NOW - timedelta(hours=offset), "missed", "no_free_slot")
        data, lanes = self.get()
        self.assertEqual([item["title"] for item in lanes["instagram"]["failed"]],
                         ["Surprised!", "Пейзаж", "Другая студия · Название", "· Часть названия"])
        message = cli.render(data)
        self.assertIn("Surprised!; Пейзаж", message)
        self.assertNotIn("Art Euphoria Club", message)

    def test_legacy_no_free_slot_matches_only_its_lanes_recorded_restriction(self):
        due = NOW - timedelta(hours=4)
        self.put("instagram-ai", "during", "Пост во время паузы", due, "missed", "no_free_slot")
        self.put("instagram-ai", "before", "Пост до паузы", due - timedelta(hours=2), "missed", "no_free_slot")
        self.put("instagram-ai", "explicit", "Другая причина", due + timedelta(minutes=5), "missed", "no_free_slot")
        self.put("instagram", "other", "Другой аккаунт", due, "missed", "no_free_slot")
        with media_schedule._db(self.db) as conn, conn:
            media_schedule._pause_lane(conn, self.config["instagram-ai"]["account"], due - timedelta(minutes=5))
            conn.execute("UPDATE media_schedule_queue SET missed_reason = 'send_failed' WHERE id = 'explicit'")
        current, lanes = self.get()
        self.assertEqual([post["note"] for post in lanes["instagram-ai"]["failed"]],
                         ["Не нашлось свободного времени", "Не вышло: Instagram ограничил публикации",
                          "Не удалось отправить пост"])
        self.assertEqual(lanes["instagram"]["failed"][0]["note"], "Не нашлось свободного времени")
        self.assertIn("Пост во время паузы. Причина: Instagram ограничил публикации", cli.render(current))
        _, historical = self.get("yesterday", now=NOW + timedelta(days=1, hours=1))
        self.assertEqual(historical["instagram-ai"]["failed"][1]["note"], "Не вышло: Instagram ограничил публикации")

    def test_day_plan_follows_its_rows_after_daily_limit_changes(self):
        schedule = self.config["x"]
        media_schedule_runtime.set_per_day("x", schedule, 3)
        for offset in (-30, -29, -28, -5, -4):
            self.put("x", f"post-{offset}", "Учебный пост", NOW + timedelta(hours=offset),
                     "missed", "no_free_slot")
        self.assertEqual(self.get("yesterday")[1]["x"]["plan"], 3)
        media_schedule_runtime.set_per_day("x", schedule, 2)
        self.assertEqual(media_schedule_runtime.per_day("x", 3), 2)
        self.assertEqual(self.get("yesterday")[1]["x"]["plan"], 3)
        self.assertEqual(self.get("today")[1]["x"]["plan"], 2)

    def test_queue_states_and_restriction_do_not_count_owner_cancellations_as_failures(self):
        for key, status, offset, reason in (
            ("stopped", "cancelled", -5, "delivery_failed"),
            ("blocked", "blocked", -4, "provider_restricted"),
            ("missed", "missed", -3, "no_free_slot"),
            ("replaced", "cancelled", -2, "replaced"),
            ("later", "queued", 0.5, None),
        ):
            self.put("instagram", key, key, NOW + timedelta(hours=offset), status, reason, cancelled=key == "stopped")
        self.put("x", "sending", "Точки", NOW - timedelta(minutes=5), "sending", "awaiting_confirmation")
        with media_schedule._db(self.db) as conn, conn:
            media_schedule._pause_lane(conn, self.config["instagram"]["account"], NOW - timedelta(hours=4))
        data, lanes = self.get()
        art = lanes["instagram"]
        totals = data["totals"]
        expected = {"published": 0, "failed": 3, "cancelled": 1, "queued": 1, "pending": 1,
                    "plan": 5, "due": 4, "ahead": 1, "next_time": "23:00"}
        self.assertEqual({key: totals[key] for key in expected}, expected)
        self.assertEqual(totals["progress"], "Вышло 0 из 4 · впереди 1 · ближайший 23:00")
        self.assertEqual(art["plan"], 4)
        self.assertEqual(lanes["x"]["plan"], 1)
        self.assertEqual(art["cancelled"][0]["note"], "Снято тобой")
        self.assertEqual([post["note"] for post in art["failed"]], [
            "Instagram ограничил публикации", "Не вышло: Instagram ограничил публикации", "Заменено новой версией поста",
        ])
        self.assertIn("ограничения Instagram", art["queued"][0]["note"])
        self.assertEqual(art["pause"], "18.12 18:30")
        self.assertNotIn("pause", lanes["x"])

    def test_automatic_move_preserves_original_paris_day_and_reason(self):
        due = NOW - timedelta(hours=6)
        self.put("instagram", "move", "Цветовые пятна", due)
        with media_schedule._db(self.db) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            media_schedule._pause_lane(conn, self.config["instagram"]["account"], NOW - timedelta(hours=5))
            until = media_schedule._pause_deadline(conn, self.config["instagram"]["account"])
            media_schedule._defer_paused(conn, self.config["instagram"], self.config["instagram"]["account"],
                                        NOW, until, 2)
        _, today = self.get()
        self.assertEqual(today["instagram"]["moved"][0]["note"],
                         "Перенесено на 18.12: Instagram ограничил публикации")
        self.assertEqual(today["instagram"]["queued"], [])
        self.assertEqual(today["instagram"]["plan"], 0)
        _, next_day = self.get(now=NOW + timedelta(hours=18))
        self.assertEqual(next_day["instagram"]["queued"][0]["title"], "Цветовые пятна")
        self.assertEqual(next_day["instagram"]["plan"], 1)

        with media_schedule._db(self.db) as conn, conn:
            conn.execute("UPDATE media_schedule_queue SET owner_cancelled = 1, status = 'cancelled' WHERE id = 'move'")
        _, today = self.get()
        self.assertEqual(today["instagram"]["plan"], 0)
        self.assertEqual(today["instagram"]["cancelled"][0]["title"], "Цветовые пятна")

    def test_long_pause_at_one_post_a_day_reports_the_move_not_a_failure(self):
        # Thursday's post, one post a day, and a pause that runs past Saturday's planning week.
        due = NOW - timedelta(hours=4)
        self.put("instagram", "long", "Длинная пауза", due)
        account = self.config["instagram"]["account"]
        until = datetime(2026, 12, 20, 10, tzinfo=report.PARIS).astimezone(timezone.utc)
        with media_schedule._db(self.db) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            media_schedule._pause_lane(conn, account, until - media_schedule.RESTRICTION_PAUSE)
            media_schedule._defer_paused(conn, self.config["instagram"], account, NOW, until, 1)
        _, today = self.get()
        self.assertEqual(today["instagram"]["failed"], [])
        self.assertEqual(today["instagram"]["moved"][0]["note"],
                         "Перенесено на 20.12: Instagram ограничил публикации")

    def test_scheduled_2000_move_is_already_visible_at_1500_during_pause(self):
        day = NOW.astimezone(report.PARIS).replace(hour=0, minute=0)
        planned_at = day + timedelta(hours=20)
        now = day + timedelta(hours=15)
        config = {**self.config["instagram"],
                  "week": {weekday: [{"time": at, "source": "buffer"} for at in ("09:00", "18:00", "20:00")]
                           for weekday in media_schedule.DAYS}}
        row = media_schedule.enqueue(config, {
            "idempotency_key": "pause-15-20", "title": "Пост на вечер", "caption": "Учебная карусель",
            "images": ["https://example.test/one.jpg", "https://example.test/two.jpg"],
            "due_at": media_schedule._stamp(planned_at.astimezone(timezone.utc)),
        }, db_path=self.db, now=day + timedelta(hours=10))
        account = media_schedule._queue_account(config)
        with media_schedule._db(self.db) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            media_schedule._pause_lane(conn, account, (day + timedelta(hours=11)).astimezone(timezone.utc))
            until = media_schedule._pause_deadline(conn, account)
            media_schedule._defer_paused(conn, config, account, now.astimezone(timezone.utc), until, 2)
            stored_due = conn.execute("SELECT due_at FROM media_schedule_queue WHERE id = ?", (row["id"],)).fetchone()[0]
        self.assertEqual(datetime.fromisoformat(stored_due).astimezone(report.PARIS),
                         day + timedelta(days=1, hours=18))

        data, lanes = self.get(now=now)
        art = lanes["instagram"]
        self.assertEqual(art["queued"], [])
        self.assertEqual(art["failed"], [])
        self.assertEqual(data["totals"]["ahead"], 0)
        self.assertEqual(data["totals"]["moved"], 1)
        self.assertEqual(data["status"], "⏸ Instagram на паузе до 11:00 завтра · Art Euphoria")
        self.assertEqual(data["tone"], "pause")
        self.assertEqual(art["moved"][0]["note"], "Перенесено на 18.12: Instagram ограничил публикации")
        telegram = cli.render(data, (), now)
        self.assertIn("Art Euphoria, Instagram (пауза до 18.12 11:00), перенесено на 18.12: Пост на вечер", telegram)
        self.assertNotIn("ближайший 20:00", telegram)
        _, later = self.get(now=day + timedelta(hours=21))
        self.assertEqual(later["instagram"]["moved"], art["moved"])
        _, tomorrow = self.get(now=day + timedelta(days=1, hours=12))
        self.assertEqual(tomorrow["instagram"]["queued"][0]["time"], "18:00")

    def test_active_pause_without_moved_or_failed_posts_is_yellow(self):
        account = media_schedule._queue_account(self.config["instagram-ai"])
        with media_schedule._db(self.db) as conn, conn:
            media_schedule._pause_lane(conn, account, NOW - timedelta(hours=23))
        data, _ = self.get()
        self.assertEqual(data["status"], "⏸ Instagram на паузе до 23:30 · AI Singularity")
        self.assertEqual(data["tone"], "pause")
        yesterday, _ = self.get("yesterday")
        self.assertEqual(yesterday["status"], data["status"])
        after, _ = self.get(now=NOW + timedelta(hours=1))
        self.assertEqual(after["status"], "✅ Всё по плану")

    def test_dispatch_moves_slots_into_only_the_destination_days_plan(self):
        day = self.dispatch_restriction(per_day=3)
        for hour in (15, 19, 21, 23):
            with self.subTest(hour=hour):
                current, lanes = self.get(now=day + timedelta(hours=hour))
                totals = current["totals"]
                self.assertEqual((totals["plan"], totals["due"], totals["moved"]), (1, 1, 2))
                self.assertEqual(lanes["instagram"]["queued"], [])
                self.assertEqual(totals["progress"], "Вышло 0 из 1 · перенесено 2")
        next_day = day + timedelta(days=1, hours=12)
        yesterday, _ = self.get("yesterday", now=next_day)
        self.assertEqual(yesterday["totals"]["progress"], "0/1 · перенесено 2")
        today, lanes = self.get(now=next_day)
        self.assertEqual(today["totals"]["plan"], 2)
        self.assertEqual(today["totals"]["progress"], "Впереди 2 · ближайший 18:00")
        self.assertEqual([item["time"] for item in lanes["instagram"]["queued"]], ["18:00", "20:00"])

    def test_dispatch_counts_terminal_misses_before_the_slot_and_dedupes_the_reason(self):
        day = self.dispatch_restriction(per_day=0)
        report_data, _ = self.get(now=day + timedelta(hours=15))
        # Until the network check ends, the refused post is not counted as missed.
        self.assertEqual((report_data["totals"]["failed"], report_data["totals"]["pending"]), (2, 1))
        with media_schedule._db(self.db) as conn, conn:  # the check found no copy of the post
            conn.execute("UPDATE media_schedule_queue SET network_check_at = NULL")
        report_data, lanes = self.get(now=day + timedelta(hours=15))
        totals = report_data["totals"]
        self.assertEqual((totals["plan"], totals["due"], totals["failed"], totals["ahead"]), (3, 3, 3, 0))
        self.assertEqual(totals["progress"], "Вышло 0 из 3")
        self.assertEqual([item["note"] for item in lanes["instagram"]["failed"]],
                         ["Instagram ограничил публикации", "Не вышло: Instagram ограничил публикации",
                          "Не вышло: Instagram ограничил публикации"])
        text = cli.render(report_data)
        self.assertIn("⚠️ **Не вышло**\n• Art Euphoria, Instagram: ", text)
        self.assertEqual(text.count("Instagram ограничил публикации"), 1)

    def test_restriction_without_a_free_slot_keeps_the_schedule_reason(self):
        self.put("instagram", "no-room", "Линии", NOW - timedelta(hours=5))
        with media_schedule._db(self.db) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            media_schedule._pause_lane(conn, self.config["instagram"]["account"], NOW)
            until = media_schedule._pause_deadline(conn, self.config["instagram"]["account"])
            media_schedule._defer_paused(conn, self.config["instagram"], self.config["instagram"]["account"],
                                        NOW, until, 0)
            saved = conn.execute("SELECT reason FROM media_schedule_queue WHERE id = 'no-room'").fetchone()
            self.assertEqual(saved["reason"], "no_free_slot")
        _, today = self.get()
        self.assertEqual(today["instagram"]["moved"], [])
        self.assertEqual(today["instagram"]["failed"][0]["note"], "Не вышло: Instagram ограничил публикации")

    def test_daylight_saving_fallback_covers_both_0230_publications(self):
        first = datetime(2026, 10, 25, 0, 30, tzinfo=timezone.utc)
        second = first + timedelta(hours=1)
        # Input order cannot stand in for chronological order in the repeated local hour.
        self.put("x", "second", "Вторая", second, "published")
        self.put("x", "first", "Первая", first, "published")
        _, lanes = self.get(now=second + timedelta(hours=2))
        self.assertEqual([post["title"] for post in lanes["x"]["published"]], ["Первая", "Вторая"])
        self.assertEqual([post["time"] for post in lanes["x"]["published"]], ["02:30", "02:30"])

    def test_legacy_queue_is_read_only(self):
        with sqlite3.connect(self.db) as conn:
            conn.execute("""CREATE TABLE media_schedule_queue
                         (id TEXT, account TEXT, title TEXT, due_at TEXT, status TEXT, reason TEXT,
                          url TEXT, claimed_at TEXT, publication_id INTEGER)""")
            conn.execute("INSERT INTO media_schedule_queue VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         ("legacy", "fixture_art", "Старый пост", media_schedule._stamp(NOW - timedelta(hours=2)),
                          "cancelled", "owner_cancelled", None, None, None))
        conn.close()
        before = self.db.read_bytes()
        data, _ = self.get()
        self.assertEqual(data["totals"]["cancelled"], 1)
        self.assertEqual(data["totals"]["plan"], 0)
        self.assertEqual(self.db.read_bytes(), before)

    def test_dry_run_does_not_load_route_or_create_receipt(self):
        self.put("x-ai", "miss", "Треугольники", NOW - timedelta(hours=1), "missed", "no_free_slot")
        stdout, loader = StringIO(), Mock(side_effect=AssertionError("unexpected route load"))
        with redirect_stdout(stdout):
            self.assertEqual(cli.main(["--dry-run"], now=NOW, state=self.state, route_loader=loader), 0)
        sample = stdout.getvalue()
        self.assertIn("**Медиа 17.12: вышло 0 из 1**", sample)
        self.assertIn("• AI Singularity, X: Треугольники. Причина: Не нашлось свободного времени", sample)
        self.assertFalse(self.state.exists())
        loader.assert_not_called()

    def test_yesterday_dry_run_shows_the_closed_denominator(self):
        self.put("x", "miss", "Заметка", NOW - timedelta(days=1), "missed", "no_free_slot")
        stdout, loader = StringIO(), Mock(side_effect=AssertionError("unexpected route load"))
        with redirect_stdout(stdout):
            self.assertEqual(cli.main(["--dry-run", "--yesterday"], now=NOW, state=self.state, route_loader=loader), 0)
        self.assertIn("**Медиа 16.12: вышло 0/1**", stdout.getvalue())
        self.assertFalse(self.state.exists())
        loader.assert_not_called()


class SendTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name) / "day-report"
        self.route = SimpleNamespace(target=Mock(return_value="telegram:-100:900"), to_html=Mock(return_value="<b>Отчёт</b>"),
                                     is_test=Mock(return_value=False), api=Mock(return_value={"ok": True}))
        self.loader = Mock(return_value=self.route)

    def send(self, now=NOW):
        cli.notify("Отчёт", now=now, state=self.state, route_loader=self.loader)

    def test_one_send_per_paris_date(self):
        self.send()
        with self.assertRaisesRegex(cli.ReportError, "уже записана"):
            self.send()
        self.route.api.assert_called_once_with("sendMessage", {
            "chat_id": "-100", "message_thread_id": "900", "text": "<b>Отчёт</b>",
            "parse_mode": "HTML", "disable_web_page_preview": "true", "disable_notification": "true",
        })
        self.assertEqual((self.state / "2026-12-17.txt").read_text(), "sent\n")
        self.send(NOW + timedelta(days=1))
        self.assertEqual(self.route.api.call_count, 2)

    def test_paris_quiet_hours_and_both_test_checks(self):
        # 07:30, a morning catch-up run at 09:30, 21:59 and 23:00 Paris are all refused.
        for now in (NOW - timedelta(hours=15), NOW - timedelta(hours=13),
                    NOW - timedelta(minutes=31), NOW + timedelta(minutes=30)):
            with self.assertRaisesRegex(cli.ReportError, "с 22:00 до 23:00"):
                self.send(now)
        self.loader.assert_not_called()
        for answers in ((True,), (False, True)):
            self.route.is_test.side_effect = answers
            with self.assertRaisesRegex(cli.ReportError, "Тестовое сообщение"):
                self.send()
        self.assertFalse(self.state.exists())
        self.route.api.assert_not_called()

    def test_uncertain_receipt_prevents_retry_and_error_redacts_transport_payload(self):
        self.route.api.side_effect = RuntimeError("transport response fixture")
        with self.assertRaisesRegex(cli.ReportError, "^Результат отправки неизвестен"):
            self.send()
        self.assertEqual((self.state / "2026-12-17.txt").read_text(), "attempted\n")
        with self.assertRaisesRegex(cli.ReportError, "уже записана"):
            self.send()
        self.route.api.assert_called_once()

    def test_cli_send_refreshes_today_and_uses_fake_transport(self):
        stderr, stdout = StringIO(), StringIO()
        sample = report.summarize(DAY, now=NOW, rows=[], pauses={}, metrics={})
        with patch.object(report, "overview", return_value=sample), patch.object(cli, "stats_lines", return_value=[]), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            self.assertEqual(cli.main(["--send"], now=NOW, state=self.state, route_loader=self.loader), 0)
        self.assertEqual(stderr.getvalue(), "")
        self.assertIn("подтвердил", stdout.getvalue())
        self.route.api.assert_called_once()
