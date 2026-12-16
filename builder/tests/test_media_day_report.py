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
from dashboard_builder import media_day_report as report, media_factory, media_schedule, media_schedule_runtime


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
        self.assertIn("Instagram 0/2", cli.render(data))
        self.assertIn("Итого вышло 0/2", cli.render(data))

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
        self.assertEqual(data["totals"], {"published": 0, "failed": 3, "cancelled": 1, "queued": 1, "pending": 1, "plan": 5})
        self.assertEqual(art["plan"], 4)
        self.assertEqual(lanes["x"]["plan"], 1)
        self.assertEqual(art["cancelled"][0]["note"], "Снято тобой")
        self.assertEqual([post["note"] for post in art["failed"]], [
            "Instagram ограничил публикации", "Не нашлось свободного времени", "Заменено новой версией поста",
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
        self.assertEqual(today["instagram"]["failed"][0]["note"],
                         "Пауза из-за ограничения Instagram · перенесено на другой день")
        self.assertEqual(today["instagram"]["queued"], [])
        self.assertEqual(today["instagram"]["plan"], 1)
        _, next_day = self.get(now=NOW + timedelta(hours=18))
        self.assertEqual(next_day["instagram"]["queued"][0]["title"], "Цветовые пятна")
        self.assertEqual(next_day["instagram"]["plan"], 1)

        with media_schedule._db(self.db) as conn, conn:
            conn.execute("UPDATE media_schedule_queue SET owner_cancelled = 1, status = 'cancelled' WHERE id = 'move'")
        _, today = self.get()
        self.assertEqual(today["instagram"]["plan"], 0)
        self.assertEqual(today["instagram"]["cancelled"][0]["title"], "Цветовые пятна")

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
        self.assertIn("Пауза из-за ограничения Instagram", today["instagram"]["failed"][0]["note"])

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
        self.assertIn("📊 Медиа · итог 17.12", sample)
        self.assertIn("AI Singularity, X · Не нашлось свободного времени — Треугольники", sample)
        self.assertIn("Итого вышло 0/1 · не вышло 1", sample)
        self.assertFalse(self.state.exists())
        loader.assert_not_called()


class SendTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name) / "day-report"
        self.route = SimpleNamespace(OWNER="fixture-owner", to_html=Mock(return_value="<b>Отчёт</b>"),
                                     is_test=Mock(return_value=False), api=Mock(return_value={"ok": True}))
        self.loader = Mock(return_value=self.route)

    def send(self, now=NOW):
        cli.notify("Отчёт", now=now, state=self.state, route_loader=self.loader)

    def test_one_send_per_paris_date(self):
        self.send()
        with self.assertRaisesRegex(cli.ReportError, "уже записана"):
            self.send()
        self.route.api.assert_called_once_with("sendMessage", {
            "chat_id": "fixture-owner", "text": "<b>Отчёт</b>",
            "parse_mode": "HTML", "disable_web_page_preview": "true",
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
        with patch.object(report, "overview", return_value=sample), redirect_stdout(stdout), redirect_stderr(stderr):
            self.assertEqual(cli.main(["--send"], now=NOW, state=self.state, route_loader=self.loader), 0)
        self.assertEqual(stderr.getvalue(), "")
        self.assertIn("подтвердил", stdout.getvalue())
        self.route.api.assert_called_once()
