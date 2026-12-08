"""Tests for Command Center «Медиа» Content Factory backend, routes and UI."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dashboard_builder import media_factory

BUILDER = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("dashboard_factory_server_test", BUILDER / "dashboard-server-m4.py")
SERVER = importlib.util.module_from_spec(spec)
spec.loader.exec_module(SERVER)
PAGE = (BUILDER / "mac-mini-dashboard" / "index.html").read_text(encoding="utf-8")


class MathAndRepoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "factory.db"

    def test_median_excludes_drafts_zero_and_mixes_nothing(self):
        pub = media_factory.create_publication(
            {"platform": "telegram", "external_id": "tg1", "title": "Опубл", "status": "published", "views": 100},
            db_path=self.db,
        )
        media_factory.create_publication(
            {"platform": "telegram", "external_id": "tg2", "title": "Черновик", "status": "draft", "views": 1000},
            db_path=self.db,
        )
        media_factory.create_publication(
            {"platform": "linkedin", "external_id": "li1", "title": "LI", "status": "published", "views": 500},
            db_path=self.db,
        )
        ov = media_factory.overview(db_path=self.db)
        plats = {p["slug"]: p for p in ov["platforms"]}
        self.assertEqual(plats["telegram"]["median"], 100.0)
        self.assertEqual(plats["linkedin"]["median"], 500.0)
        self.assertIsNone(plats["x"]["median"])
        det = media_factory.detail(pub["id"], db_path=self.db)
        self.assertEqual(det["publication"]["log2Score"], 0.0)

    def test_atomic_create_publication_rolls_back_on_bad_metrics(self):
        for bad in ({"views": -5}, {"views": True}, {"views": 1.5}, {"likes": -1}):
            with self.assertRaises(media_factory.FactoryError) as ctx:
                media_factory.create_publication(
                    {"platform": "telegram", "external_id": "bad", "title": "Bad", **bad},
                    db_path=self.db,
                )
            self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(media_factory.overview(db_path=self.db)["kpi"]["publications"]["total"], 0)

    def test_snapshot_rejects_bool_id_and_computes_delta(self):
        with self.assertRaises(media_factory.FactoryError) as ctx:
            media_factory.add_snapshot({"publication_id": True, "views": 5}, db_path=self.db)
        self.assertEqual(ctx.exception.status, 400)
        pub = media_factory.create_publication(
            {"platform": "x", "external_id": "x1", "title": "Москва ЦОД", "views": 300, "captured_at": "2026-12-01T10:00:00Z"},
            db_path=self.db,
        )
        media_factory.add_snapshot(
            {"publication_id": pub["id"], "views": 200, "captured_at": "2026-12-02T10:00:00Z"},
            db_path=self.db,
        )
        media_factory.create_publication(
            {"platform": "x", "external_id": "x2", "title": "=cmd|' /C calc'!A0", "views": 800},
            db_path=self.db,
        )
        # Cyrillic search case-insensitive & ё=е
        found = media_factory.overview(q="москва", db_path=self.db)["publications"]
        self.assertEqual([p["external_id"] for p in found], ["x1"])
        self.assertEqual(found[0]["delta"], -100)

        # CSV formula escaping & negative numbers stay numbers
        csv_text = media_factory.export_csv(db_path=self.db).decode("utf-8-sig")
        self.assertIn("'=cmd|' /C calc'!A0", csv_text)
        self.assertIn(",-100,", csv_text)


class CollectorTests(unittest.TestCase):
    def test_telegram_parser_skips_bad_date_and_parses_views(self):
        sample = """
        <div class="tgme_widget_message_wrap"><div class="tgme_widget_message" data-post="technoosingularity/10">
          <div class="tgme_widget_message_text">Первый пост про GPU</div>
          <time datetime="2026-12-08T10:00:00+00:00"></time>
          <span class="tgme_widget_message_views">1.2K</span>
        </div></div>
        <div class="tgme_widget_message_wrap"><div class="tgme_widget_message" data-post="technoosingularity/11">
          <div class="tgme_widget_message_text">Битая дата</div>
          <time datetime="not-a-date"></time>
          <span class="tgme_widget_message_views">5</span>
        </div></div>
        """
        parsed = media_factory.parse_telegram_html(sample)
        self.assertEqual(len(parsed["posts"]), 1)
        self.assertEqual(parsed["posts"][0]["views"], 1200)
        self.assertEqual(len(parsed["warnings"]), 1)

    def test_corp_media_rejects_symlink_dir_escape(self):
        tmp = Path(tempfile.mkdtemp())
        cm = tmp / "corp-media"
        outside = tmp / "outside"
        cm.mkdir()
        outside.mkdir()
        (outside / "secret-leak.md").write_text("# Секрет\n**Мысль:** утечка")
        os.symlink(outside, cm / "briefs")
        res = media_factory.parse_corp_media(cm)
        self.assertEqual(res["chains"], [])
        self.assertTrue(any("briefs" in w for w in res["warnings"]))

    def test_collect_handles_partial_failure_and_concurrent_lock(self):
        tmp = Path(tempfile.mkdtemp())
        db = tmp / "factory.db"
        cm = tmp / "corp-media"
        (cm / "briefs").mkdir(parents=True)
        (cm / "briefs" / "2026-12-08-test.md").write_text("# Тест\n**Мысль:** идея")

        def broken_tg(_url):
            raise OSError("network down")

        res = media_factory.collect(
            pages=1,
            db_path=db,
            corp_media_dir=cm,
            tg_opener=broken_tg,
            news_overview_fn=lambda: {"state": "not_configured"},
        )
        self.assertEqual(res["status"], "partial")
        self.assertEqual(res["sources"]["corp-media"]["status"], "ok")
        self.assertEqual(res["sources"]["telegram"]["status"], "error")

        # Concurrent lock returns 409
        with media_factory._COLLECT_LOCK:
            with self.assertRaises(media_factory.FactoryError) as ctx:
                media_factory.collect(pages=1, db_path=db)
            self.assertEqual(ctx.exception.status, 409)


class ServerAndUiTests(unittest.TestCase):
    def _call(self, method: str, path: str, body: dict | None = None, owner: bool = True):
        handler = SERVER.Handler.__new__(SERVER.Handler)
        handler.path = path
        handler.headers = {"Content-Length": "0"}
        handler._decision_owner_authorized = lambda: owner
        handler._platform_owner_body = (lambda _limit: body) if owner else (lambda _limit: handler._json_response(401, {"error": "owner"}) or None)
        sent = []
        handler._json_response = lambda code, payload: sent.append((code, payload))
        out = io.BytesIO()
        handler.wfile = out
        handler.send_response = lambda code: sent.append(("raw_status", code))
        handler.send_header = lambda k, v: None
        handler.end_headers = lambda: None
        if method == "GET":
            SERVER.Handler.do_GET(handler)
        else:
            SERVER.Handler.do_POST(handler)
        return sent, out.getvalue()

    def test_routes_require_owner_and_work_with_temp_db(self):
        tmp = Path(tempfile.mkdtemp())
        db = tmp / "factory.db"
        with patch.dict(os.environ, {"CONTENT_FACTORY_DB": str(db)}):
            sent, _ = self._call("GET", "/api/media/factory", owner=False)
            self.assertEqual(sent[0][0], 401)
            sent, _ = self._call("POST", "/api/media/factory/publication", body={"platform": "x", "title": "Hi", "views": 12}, owner=False)
            self.assertEqual(sent[0][0], 401)

            sent, _ = self._call("POST", "/api/media/factory/publication", body={"platform": "x", "title": "Hi", "views": 12}, owner=True)
            self.assertEqual(sent[0][0], 201)
            pub_id = sent[0][1]["id"]

            sent, _ = self._call("GET", "/api/media/factory", owner=True)
            self.assertEqual(sent[0][0], 200)
            self.assertEqual(sent[0][1]["kpi"]["publications"]["total"], 1)

            sent, _ = self._call("GET", f"/api/media/factory/item?id={pub_id}", owner=True)
            self.assertEqual(sent[0][0], 200)

            sent, csv_raw = self._call("GET", "/api/media/factory/export.csv", owner=True)
            self.assertEqual(sent[0], ("raw_status", 200))
            self.assertTrue(csv_raw.startswith(b"\xef\xbb\xbf"))

    def test_page_has_native_factory_controls_and_safe_url_check(self):
        for needle in (
            "media-factory-telegram",
            "media-factory-x",
            "media-factory-add-dialog",
            "mediaFactoryLoad",
            "mediaFactoryStrip",
            "mediaSafeUrl",
            "data-factory-collect",
            "data-factory-export",
        ):
            self.assertIn(needle, PAGE)


if __name__ == "__main__":
    unittest.main()
