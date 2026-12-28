"""Вечерний отчёт и статистика «Медиа» (27.12). Без сети и живых файлов."""
import datetime as dt
import json
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import media_day_report as R  # noqa: E402
import media_stats as S  # noqa: E402

NOW = dt.datetime(2026, 12, 27, 22, 30, tzinfo=PARIS)


def ago(days):
    return (NOW - dt.timedelta(days=days)).astimezone(dt.timezone.utc).isoformat()


class Stats(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.m, self.db = Path(tmp.name) / "m.jsonl", Path(tmp.name) / "c.db"
        con = sqlite3.connect(self.db)
        con.executescript("CREATE TABLE platforms(id, slug); CREATE TABLE publications(id, platform_id, url, published_at);"
                          "CREATE TABLE metric_snapshots(publication_id, captured_at, views, likes);"
                          "INSERT INTO platforms VALUES (1,'telegram'),(3,'x')")
        con.commit(); con.close()
        self.m.write_text("")

    def buffer(self, post, sent, seen, network="instagram", kind="reel", brand="ai-singularity"):
        key = "views" if network == "instagram" else "impressions"
        with self.m.open("a") as fh:
            for days, views, likes in seen:
                fh.write(json.dumps({"brand": brand, "network": network, "buffer_post_id": post, "sentAt": ago(sent),
                                     "permalink": f"https://www.instagram.com/{kind}/{post}/", "captured_at": ago(days),
                                     "metrics": {key: views, "reactions": likes}}) + "\n")

    def go(self):
        return S.lines(NOW, self.m, self.db)

    def test_week_counts_what_was_added(self):
        self.buffer("old", 10, [(8, 100, 1), (0.1, 130, 2)])
        self.buffer("new", 3, [(2, 50, 0), (0.1, 600, 4)])
        self.assertEqual(self.go(), [
            "• AI Singularity, Instagram: 1 пост, 630 просмотров, 5 реакций",
            "• Больше всего просмотров: [ролик от 24.12 (AI Singularity, Instagram)](https://www.instagram.com/reel/new/), 600 просмотров"])

    def test_previous_week_shown_when_measured(self):
        self.buffer("a", 20, [(15, 10, 0), (7, 1210, 0), (0.1, 1212, 0)], network="x")
        self.assertEqual(self.go()[0], "• AI Singularity, X: новых постов нет, 2 просмотра (неделей раньше 1 200)")

    def test_short_history_gives_no_week_total(self):
        self.buffer("new", 3, [(2, 50, 0), (0.1, 60, 0)])
        self.assertEqual(self.go()[0], "• AI Singularity, Instagram: 1 пост")

    def test_studio_and_missing_file(self):
        con = sqlite3.connect(self.db)
        con.execute("INSERT INTO publications VALUES (5, 1, 'https://t.me/c/5', ?)", (ago(9),))
        for days, views in ((8, 3), (0.1, 24)):
            con.execute("INSERT INTO metric_snapshots VALUES (5, ?, ?, NULL)", (ago(days)[:19] + "Z", views))
        con.commit(); con.close()
        self.m.unlink()
        got = self.go()
        self.assertEqual(got[0], "• Telegram-канал: новых постов нет, 21 просмотр")
        self.assertEqual(got[-1], "• Instagram и X: цифры сегодня не прочитались")

    def test_broken_rows_are_skipped(self):
        self.m.write_text('{\n{"brand": "x"}\n[]\n')
        self.assertEqual(self.go(), [])


def lane(brand="Art Euphoria", net="X", **kw):
    return {"brand": brand, "network_label": net, "published": [], "failed": [], "moved": [], "cancelled": [],
            "queued": [], "pending": [], **kw}


class Report(unittest.TestCase):
    def report(self, *lanes, closed=True, progress="6 из 7", plan=7):
        return {"date": "2026-12-27", "closed": closed, "status": "s", "lanes": list(lanes),
                "totals": {"progress": progress, "plan": plan}}

    def test_one_structure_with_links(self):
        text = R.render(self.report(
            lane(published=[{"title": "The [Ship] of Fools", "url": "https://x.com/a/1"}, {"title": "Без ссылки"}]),
            lane("AI Singularity", "Instagram", pause="28.12 20:05", failed=[{"title": "Ролик", "note": "Не вышло: лимит"}])),
            ["• AI Singularity, X: 10 постов"])
        self.assertEqual(text, "📋 **Медиа 27.12: вышло 6 из 7**\n\n"
                               "✅ **Вышло**\n• Art Euphoria, X: [The (Ship) of Fools](https://x.com/a/1); Без ссылки\n\n"
                               "⚠️ **Не вышло**\n• AI Singularity, Instagram: Ролик. Причина: лимит\n\n"
                               "🔢 **Статистика за 7 дней**\n• AI Singularity, X: 10 постов\n\n"
                               "⏳ **Ждёт**\n• AI Singularity, Instagram: пауза до 28.12 20:05")

    def test_ended_pause_is_not_shown_and_one_line_per_account(self):
        queued = [{"title": "Пост"}]
        text = R.render(self.report(lane(pause="27.12 16:05", queued=queued), lane("B", "X", pause="02.01 09:00", queued=queued)),
                        (), dt.datetime(2026, 12, 27, 22, 30, tzinfo=ZoneInfo("Europe/Paris")))
        self.assertIn("⏳ **Ждёт**\n• Art Euphoria, X, в очереди: Пост\n"
                      "• B, X (пауза до 02.01 09:00), в очереди: Пост", text)

    def test_moved_post_shows_its_new_day(self):
        moved = [{"title": "Northern Renaissance", "note": "Перенесено на 31.12: Instagram ограничил публикации"}]
        self.assertIn("• Art Euphoria, Instagram, перенесено на 31.12: Northern Renaissance",
                      R.render(self.report(lane(net="Instagram", moved=moved))))

    def test_empty_day_open_day_and_length(self):
        self.assertEqual(R.render(self.report(plan=0)), "📋 **Медиа 27.12: постов в плане нет**")
        self.assertIn("27.12: вышло 2 из 2 · впереди 5**", R.render(self.report(closed=False, progress="Вышло 2 из 2 · впереди 5")))
        many = [lane(f"B{i}", published=[{"title": "т" * 60, "url": "https://x.com/" + "a" * 90}] * 3) for i in range(20)]
        self.assertLessEqual(len(R.render(self.report(*many), ["• x"])), R.LIMIT)

    def send(self, text, now=NOW):
        sent = []
        route = types.SimpleNamespace(target=lambda t: "telegram:-100:900", to_html=lambda t: t, is_test=lambda t: False,
                                      api=lambda m, p: sent.append(p) or {"ok": True})
        with tempfile.TemporaryDirectory() as t:
            R.notify(text, now=now, state=Path(t), route_loader=lambda: route)
            with self.assertRaises(R.ReportError):
                R.notify(text, now=now, state=Path(t), route_loader=lambda: route)  # второй раз за день не шлём
        return sent[0]

    def test_goes_to_the_topic_and_rings_only_on_failure(self):
        p = self.send("ок")
        self.assertEqual((p["chat_id"], p["message_thread_id"], p["disable_notification"]), ("-100", "900", "true"))
        self.assertNotIn("disable_notification", self.send("⚠️ **Не вышло**\n• x"))
        with self.assertRaises(R.ReportError):
            self.send("ок", NOW.replace(hour=12))


if __name__ == "__main__":
    unittest.main()
