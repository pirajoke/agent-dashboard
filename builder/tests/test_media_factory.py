"""Tests for Command Center «Медиа» Content Factory backend, routes and UI."""
from __future__ import annotations

import errno
import fcntl
import importlib.util
import io
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import media_factory_collector
from dashboard_builder import media_factory

BUILDER = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("dashboard_factory_server_test", BUILDER / "dashboard-server-m4.py")
SERVER = importlib.util.module_from_spec(spec)
spec.loader.exec_module(SERVER)
PAGE = (BUILDER / "mac-mini-dashboard" / "index.html").read_text(encoding="utf-8")


def setUpModule():
    # collect() falls back to the live Jarvis metrics when this machine has news-control.json.
    offline = patch("dashboard_builder.media_linkedin.post_metrics", return_value={"state": "not_configured"})
    offline.start()
    unittest.addModuleCleanup(offline.stop)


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
        for bad in ({"views": -5}, {"views": True}, {"views": 1.5}, {"views": "12"}, {"likes": -1}):
            with self.assertRaises(media_factory.FactoryError) as ctx:
                media_factory.create_publication(
                    {"platform": "telegram", "external_id": "bad", "title": "Bad", **bad},
                    db_path=self.db,
                )
            self.assertEqual(ctx.exception.status, 400)
        with self.assertRaises(media_factory.FactoryError) as ctx_chain:
            media_factory.create_publication(
                {"platform": "telegram", "external_id": "badchain", "title": "BadChain", "chain_id": 99999},
                db_path=self.db,
            )
        self.assertEqual(ctx_chain.exception.status, 404)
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

    def test_manual_post_with_same_canonical_url_merges_instead_of_duplicating(self):
        first = media_factory.create_publication(
            {
                "platform": "telegram",
                "external_id": "technoosingularity/10",
                "title": "TG пост",
                "url": "https://t.me/technoosingularity/10",
                "source_kind": "telegram-live",
                "views": 100,
                "captured_at": "2026-12-08T10:00:00Z",
            },
            db_path=self.db,
        )
        second = media_factory.create_publication(
            {
                "platform": "telegram",
                "title": "TG пост",
                "url": "https://t.me/s/technoosingularity/10/",
                "views": 200,
                "captured_at": "2026-12-09T10:00:00Z",
            },
            db_path=self.db,
        )
        self.assertEqual(first["id"], second["id"])
        self.assertFalse(second["created"])
        tg_pubs = media_factory.overview(platform="telegram", db_path=self.db)["publications"]
        self.assertEqual(len(tg_pubs), 1)
        self.assertEqual(tg_pubs[0]["views"], 200)
        self.assertEqual(tg_pubs[0]["delta"], 100)
        self.assertEqual(tg_pubs[0]["source_kind"], "telegram-live")

        li1 = media_factory.create_publication(
            {"platform": "linkedin", "external_id": "linkedin:c1", "title": "LI", "url": "https://www.linkedin.com/feed/update/1", "views": 50},
            db_path=self.db,
        )
        li2 = media_factory.create_publication(
            {"platform": "linkedin", "title": "LI", "url": "https://www.linkedin.com/feed/update/1/", "views": 90},
            db_path=self.db,
        )
        li3 = media_factory.create_publication(
            {"platform": "linkedin", "title": "LI", "url": "https://linkedin.com/feed/update/1?utm_source=share&utm_medium=member_desktop&rcm=abc", "views": 120},
            db_path=self.db,
        )
        self.assertEqual(li1["id"], li2["id"])
        self.assertEqual(li1["id"], li3["id"])
        self.assertEqual(len(media_factory.overview(platform="linkedin", db_path=self.db)["publications"]), 1)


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

    def test_telegram_text_keeps_a_long_first_paragraph_whole(self):
        def excerpt(first):
            html = ('<div class="tgme_widget_message_wrap"><div class="tgme_widget_message" data-post="technoosingularity/12">'
                    f'<div class="tgme_widget_message_text">{first}<br>Второй абзац</div><span class="tgme_widget_message_views">5</span>'
                    '<time datetime="2026-12-08T10:00:00+00:00"></time></div></div>')
            return media_factory.parse_telegram_html(html)["posts"][0]["excerpt"]
        long = "слово " * 60 + "конец"
        self.assertEqual(excerpt(long), f"{long}\nВторой абзац")
        self.assertEqual(excerpt("Короткий заголовок"), "Второй абзац")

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

        # No snapshots yet -> last_snapshot.captured_at must still be None
        self.assertIsNone(media_factory.overview(db_path=db)["kpi"]["last_snapshot"]["captured_at"])

    def test_collect_imports_board_format_and_rolls_back_counters_on_error(self):
        tmp = Path(tempfile.mkdtemp())
        db = tmp / "factory.db"
        board_overview = {
            "state": "ready",
            "schedule": {
                "posts": [
                    {"id": "cand-1", "state": "sent", "title": "Bites raises $6M", "due_at": "2026-12-08T18:00:00Z", "url": "https://www.linkedin.com/feed/update/1"},
                    {"id": "cand-2", "state": "queued", "title": "Queued post", "due_at": "2026-12-09T08:00:00Z"},
                ]
            },
            "today": {
                "queued": [
                    {"id": "cand-1", "state": "queued", "title": "Bites raises $6M", "text": "Sent post text"},
                    {"id": "cand-2", "state": "queued", "title": "Queued post", "due_at": "2026-12-09T08:00:00Z", "text": "Full queued text"},
                ],
                "channel": [{"id": "tg-owner-1", "state": "sent", "title": "Owner TG post", "due_at": "2026-12-08T10:00:00Z"}],
            },
        }
        res = media_factory.collect(
            pages=1,
            db_path=db,
            corp_media_dir=tmp / "missing",
            tg_opener=lambda _u: "",
            news_overview_fn=lambda: board_overview,
        )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["sources"]["media-control"]["imported"], 3)
        pubs = {p["external_id"]: p for p in media_factory.overview(db_path=db)["publications"]}
        self.assertEqual(pubs["linkedin:cand-1"]["status"], "published")
        self.assertEqual(pubs["linkedin:cand-1"]["url"], "https://www.linkedin.com/feed/update/1")
        self.assertEqual(pubs["linkedin:cand-2"]["status"], "queued (Buffer)")
        self.assertEqual(pubs["tg-owner:tg-owner-1"]["status"], "published")

        # Manual snapshot updates last_snapshot.captured_at even without a collect snapshot
        pub_id = pubs["linkedin:cand-1"]["id"]
        media_factory.add_snapshot({"publication_id": pub_id, "views": 150, "captured_at": "2026-12-09T09:00:00Z"}, db_path=db)
        self.assertEqual(media_factory.overview(db_path=db)["kpi"]["last_snapshot"]["captured_at"], "2026-12-09T09:00:00Z")

        # If a later post inside the Telegram transaction fails, counters must stay 0
        bad_tg = """
        <div class="tgme_widget_message_wrap"><div class="tgme_widget_message" data-post="technoosingularity/99">
          <div class="tgme_widget_message_text">Good post</div>
          <time datetime="2026-12-09T08:00:00+00:00"></time>
          <span class="tgme_widget_message_views">10</span>
        </div></div>
        <div class="tgme_widget_message_wrap"><div class="tgme_widget_message" data-post="technoosingularity/100">
          <div class="tgme_widget_message_text">Second post triggers error</div>
          <time datetime="2026-12-09T09:00:00+00:00"></time>
          <span class="tgme_widget_message_views">20</span>
        </div></div>
        """
        orig_add = media_factory._add_snapshot_in_tx
        calls = 0

        def fail_second(conn, payload):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("boom on second")
            return orig_add(conn, payload)

        with patch.object(media_factory, "_add_snapshot_in_tx", side_effect=fail_second):
            res2 = media_factory.collect(
                pages=1,
                db_path=db,
                corp_media_dir=tmp / "missing",
                tg_opener=lambda _u: bad_tg,
                news_overview_fn=lambda: {"state": "not_configured"},
            )
        self.assertEqual(res2["status"], "partial")
        self.assertEqual(res2["sources"]["telegram"]["status"], "error")
        self.assertEqual(res2["items_added"], 0)
        self.assertEqual(res2["snapshots_added"], 0)
        self.assertNotIn("technoosingularity/99", {p["external_id"] for p in media_factory.overview(db_path=db)["publications"]})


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
            "mediaClearLinkedinState",
            "mediaClearFactoryState",
            "mediaFactoryPublicationCardHtml",
            "mediaFactoryStale",
            "mediaFactoryRenderStaleNotes",
            ".media-studio[hidden]",
            "mediaOwnerDenied",
            "mediaFactorySeq",
            'id="media-factory-stale"',
            "data-factory-collect",
            "data-factory-export",
        ):
            self.assertIn(needle, PAGE)


class AutoCollectScheduleTests(unittest.TestCase):
    def test_cross_process_flock_returns_409_and_collector_handles_status(self):
        tmp = Path(tempfile.mkdtemp())
        db = tmp / "factory.db"
        no_state = tmp / "missing-state.json"
        lock_file = db.with_suffix(".collect.lock")
        fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with self.assertRaises(media_factory.FactoryError) as ctx:
                media_factory.collect(pages=1, db_path=db, corp_media_dir=tmp / "missing", tg_opener=lambda _u: "", news_overview_fn=lambda: {"state": "not_configured"})
            self.assertEqual(ctx.exception.status, 409)

            out = io.StringIO()
            with patch("sys.stdout", out):
                rc = media_factory_collector.main(["--pages", "1", "--db", str(db), "--corp-media", str(tmp / "missing")], state_file=no_state)
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out.getvalue())["status"], "skipped")
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

        # CLI contract: invalid type (--pages no) and invalid range (--pages 99) return exit 1 + JSON on stderr
        err_no = io.StringIO()
        with patch("sys.stderr", err_no):
            rc_no = media_factory_collector.main(["--pages", "no", "--db", str(db)], state_file=no_state)
        self.assertEqual(rc_no, 1)
        self.assertEqual(json.loads(err_no.getvalue())["status"], "error")

        proc_no = subprocess.run(
            ["/usr/bin/python3", str(BUILDER / "media_factory_collector.py"), "--pages", "no"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc_no.returncode, 1)
        self.assertEqual(json.loads(proc_no.stderr)["status"], "error")

        err_99 = io.StringIO()
        with patch("sys.stderr", err_99):
            rc_bad = media_factory_collector.main(["--pages", "99", "--db", str(db)], state_file=no_state)
        self.assertEqual(rc_bad, 1)
        self.assertEqual(json.loads(err_99.getvalue())["status"], "error")

        out_ok = io.StringIO()
        with patch.object(media_factory, "collect", return_value={"status": "ok", "items_added": 2, "snapshots_added": 3}):
            with patch("sys.stdout", out_ok):
                rc_ok = media_factory_collector.main(["--pages", "2", "--db", str(db)], state_file=no_state)
        self.assertEqual(rc_ok, 0)
        self.assertEqual(json.loads(out_ok.getvalue())["items_added"], 2)

        out_err = io.StringIO()
        with patch.object(media_factory, "collect", return_value={"status": "error", "error_text": "all failed"}):
            with patch("sys.stdout", out_err):
                rc_err = media_factory_collector.main(["--pages", "1", "--db", str(db)], state_file=no_state)
        self.assertEqual(rc_err, 1)

    def test_enotsup_and_cleanup_never_leak_fds_or_thread_lock(self):
        tmp = Path(tempfile.mkdtemp())
        db = tmp / "enotsup.db"
        closed: list[int] = []
        orig_close = os.close

        def track_close(fd: int):
            closed.append(fd)
            return orig_close(fd)

        with patch("fcntl.flock", side_effect=OSError(errno.ENOTSUP, "not supported")), patch("os.close", side_effect=track_close):
            for _ in range(3):
                with self.assertRaises(OSError):
                    media_factory.collect(pages=1, db_path=db, corp_media_dir=tmp / "missing", tg_opener=lambda _u: "", news_overview_fn=lambda: {"state": "not_configured"})
        self.assertEqual(len(closed), 3)
        self.assertFalse(media_factory._COLLECT_LOCK.locked())

        # Even if LOCK_UN raises inside finally, _COLLECT_LOCK is still released
        orig_flock = fcntl.flock
        def fail_unlock(fd, op):
            if op == fcntl.LOCK_UN:
                raise OSError("unlock boom")
            return orig_flock(fd, op)

        with patch("fcntl.flock", side_effect=fail_unlock):
            with self.assertRaises(OSError):
                media_factory.collect(pages=1, db_path=db, corp_media_dir=tmp / "missing", tg_opener=lambda _u: "", news_overview_fn=lambda: {"state": "not_configured"})
        self.assertFalse(media_factory._COLLECT_LOCK.locked())

    def test_rollback_removes_collector_plist_and_skips_collect(self):
        tmp = Path(tempfile.mkdtemp())
        repo = tmp / "repo"
        (repo / "builder").mkdir(parents=True)
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
        (repo / "README.md").write_text("v1\n")
        subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "v1 without collector"], check=True)
        old_sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()

        (repo / "builder" / "media_factory_collector.py").write_text("# v2\n")
        subprocess.run(["git", "-C", str(repo), "add", "builder/media_factory_collector.py"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "v2 with collector"], check=True)
        new_sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()

        state_file = tmp / "state.json"
        agents_dir = tmp / "LaunchAgents"
        agents_dir.mkdir()
        plist = agents_dir / "com.pirajoke.media-factory-collect.plist"
        plist.write_text("<plist/>")

        # On active v2 release, collector checks pass and collect runs
        state_file.write_text(json.dumps({"deployed_sha": new_sha}))
        self.assertTrue(media_factory_collector.release_has_collector(state_file=state_file, repo_dir=repo))

        # After rollback to v1 (old_sha without collector), plist is removed, bootout is called, and collect() never runs
        state_file.write_text(json.dumps({"deployed_sha": old_sha}))
        calls: list[list[str]] = []
        out = io.StringIO()
        with patch.object(media_factory, "collect", side_effect=AssertionError("must not run after rollback")), patch("sys.stdout", out):
            rc = media_factory_collector.main(
                ["--pages", "1"],
                state_file=state_file,
                repo_dir=repo,
                agents_dir=agents_dir,
                run_cmd=lambda cmd, **_kw: calls.append(cmd),
            )
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out.getvalue())["status"], "removed")
        self.assertFalse(plist.exists())
        self.assertEqual(len(calls), 1)
        self.assertIn("bootout", calls[0])

    def test_launchd_template_and_deploy_script_wiring(self):
        tpl = (BUILDER / "launchd" / "com.pirajoke.media-factory-collect.plist.template").read_text(encoding="utf-8")
        rendered = tpl.replace("__SCRIPTS_DIR__", "/Users/pirajoke/scripts").replace("__HOME__", "/Users/pirajoke")
        plist = plistlib.loads(rendered.encode("utf-8"))
        self.assertEqual(plist["Label"], "com.pirajoke.media-factory-collect")
        self.assertEqual(plist["ProgramArguments"], ["/usr/bin/python3", "/Users/pirajoke/scripts/media_factory_collector.py"])
        self.assertEqual(plist["StartInterval"], 1800)
        self.assertTrue(plist["RunAtLoad"])

        deploy = (BUILDER / "deploy_to_scripts.sh").read_text(encoding="utf-8")
        record_start = deploy.index('DEPLOYED_SHA="')
        collect_start = deploy.index('MEDIA_FACTORY_COLLECT_LABEL="com.pirajoke.media-factory-collect"')
        block = deploy[record_start:deploy.index("\nfi", collect_start) + 3]
        install_helper = (BUILDER / "launchd" / "install_agent.sh").read_text(encoding="utf-8")

        def run_install_block(disabled: bool, install_flag: str):
            root = Path(tempfile.mkdtemp())
            home = root / "home"
            scripts = root / "scripts"
            src = root / "src"
            fake_bin = root / "bin"
            calls_log = root / "calls.log"
            (home / "Library" / "LaunchAgents").mkdir(parents=True)
            scripts.mkdir()
            (src / "launchd").mkdir(parents=True)
            fake_bin.mkdir()
            (src / "media_factory_collector.py").write_text("print('ok')\n")
            (src / "launchd" / "com.pirajoke.media-factory-collect.plist.template").write_text(tpl)
            (src / "auto_deploy.py").write_text(
                f"import sys\nfrom pathlib import Path\nif sys.argv[1:] != ['--record', 'sha-new-123']:\n    raise SystemExit(f'unexpected args: {{sys.argv[1:]}}')\nwith Path({str(calls_log)!r}).open('a') as f:\n    f.write('record:' + sys.argv[2] + '\\n')\n"
            )
            (fake_bin / "plutil").write_text(
                f"#!/bin/bash\nexec {sys.executable!r} -c 'import plistlib,sys; plistlib.loads(open(sys.argv[-1],\"rb\").read())' \"$2\"\n"
            )
            (fake_bin / "plutil").chmod(0o755)
            (fake_bin / "launchctl").write_text(
                f"#!/bin/bash\nprintf 'launchctl:%s\\n' \"$*\" >> {str(calls_log)!r}\n"
                "case \"$1\" in\n"
                "  print) exit 1 ;;\n"
                "  print-disabled)\n"
                + ('    printf \'\t"com.pirajoke.media-factory-collect" => disabled\\n\'\n' if disabled else "")
                + "    ;;\n"
                "esac\nexit 0\n"
            )
            (fake_bin / "launchctl").chmod(0o755)
            script = (
                f'set -euo pipefail\nHOME="{home}"\nSCRIPTS_DIR="{scripts}"\nSRC_DIR="{src}"\nREPO_DIR="{root}"\n'
                f'AUTO_DEPLOY_DEPLOYED_SHA="sha-new-123"\n{install_helper}\n{block}\n'
            )
            env = dict(os.environ, PATH=f"{fake_bin}:{Path(sys.executable).parent}:/usr/bin:/bin", DASHBOARD_INSTALL_MEDIA_FACTORY_COLLECT=install_flag)
            subprocess.run(["bash", "-c", script], env=env, check=True)
            events = calls_log.read_text(encoding="utf-8").splitlines() if calls_log.exists() else []
            return home, scripts, events

        h_ok, s_ok, ev_ok = run_install_block(disabled=False, install_flag="1")
        self.assertTrue((s_ok / "media_factory_collector.py").exists())
        self.assertTrue((h_ok / "Library" / "Logs" / "com.pirajoke.media-factory-collect").is_dir())
        installed_plist_path = h_ok / "Library" / "LaunchAgents" / "com.pirajoke.media-factory-collect.plist"
        self.assertTrue(installed_plist_path.exists())
        installed_plist = plistlib.loads(installed_plist_path.read_bytes())
        self.assertEqual(installed_plist["ProgramArguments"], ["/usr/bin/python3", str(s_ok / "media_factory_collector.py")])
        self.assertEqual(installed_plist["StartInterval"], 1800)
        self.assertTrue(installed_plist["RunAtLoad"])
        rec_idx = next(i for i, line in enumerate(ev_ok) if line == "record:sha-new-123")
        boot_idx = next(i for i, line in enumerate(ev_ok) if line.startswith("launchctl:bootstrap ") and str(installed_plist_path) in line)
        self.assertLess(rec_idx, boot_idx)

        h0, s0, ev0 = run_install_block(disabled=False, install_flag="0")
        self.assertFalse((s0 / "media_factory_collector.py").exists())
        self.assertFalse((h0 / "Library" / "Logs" / "com.pirajoke.media-factory-collect").exists())
        self.assertFalse((h0 / "Library" / "LaunchAgents" / "com.pirajoke.media-factory-collect.plist").exists())
        self.assertFalse(any(line.startswith("launchctl:bootstrap ") for line in ev0))

        h_dis, s_dis, ev_dis = run_install_block(disabled=True, install_flag="1")
        self.assertFalse((s_dis / "media_factory_collector.py").exists())
        self.assertFalse((h_dis / "Library" / "Logs" / "com.pirajoke.media-factory-collect").exists())
        self.assertFalse((h_dis / "Library" / "LaunchAgents" / "com.pirajoke.media-factory-collect.plist").exists())
        self.assertFalse(any(line.startswith("launchctl:bootstrap ") for line in ev_dis))


if __name__ == "__main__":
    unittest.main()


class NewsCandidatePictureTests(unittest.TestCase):
    """Max 13.12: «ты не показываешь фотки» — LinkedIn cards must know the bot post behind them."""

    def test_linkedin_publications_carry_the_bot_post_id(self):
        conn = media_factory.open_db(":memory:")
        try:
            bot_id = "11111111-1111-4111-8111-111111111111"
            with conn:
                media_factory._upsert_publication_in_tx(conn, {
                    "platform": "linkedin", "external_id": f"linkedin:{bot_id}",
                    "title": "⚙️ Inco AI raised $45M", "status": "published"})
                media_factory._upsert_publication_in_tx(conn, {
                    "platform": "linkedin", "external_id": "buffer:share:1",
                    "url": "https://www.linkedin.com/feed/update/urn:li:share:1",
                    "title": "Inco AI raised $45M", "status": "published"})
                media_factory._upsert_publication_in_tx(conn, {
                    "platform": "linkedin", "external_id": "buffer:share:2",
                    "url": "https://www.linkedin.com/feed/update/urn:li:share:2",
                    "title": "Another post", "status": "published"})
                media_factory._upsert_publication_in_tx(conn, {
                    "platform": "linkedin", "external_id": "linkedin:not-a-uuid",
                    "title": "Odd id", "status": "published"})
            _, pubs = media_factory._query_publications(conn)
            by_ext = {p["external_id"]: p["candidate_id"] for p in pubs}
            self.assertEqual(by_ext[f"linkedin:{bot_id}"], bot_id)
            self.assertEqual(by_ext["buffer:share:1"], bot_id)
            self.assertIsNone(by_ext["buffer:share:2"])
            self.assertIsNone(by_ext["linkedin:not-a-uuid"])
        finally:
            conn.close()
