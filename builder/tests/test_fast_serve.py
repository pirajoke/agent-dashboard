import gzip
import tempfile
import threading
import time
import unittest
from pathlib import Path

from dashboard_builder.fast_serve import ShortCache, StaticFile, accepts_gzip, etag_matches, gzip_body
from dashboard_builder.personal_kanban import Board, IssueCache, marker


class GzipAndEtag(unittest.TestCase):
    def test_accept_encoding(self):
        self.assertTrue(accepts_gzip("gzip, deflate, br"))
        self.assertTrue(accepts_gzip("br;q=1.0, gzip;q=0.8"))
        self.assertFalse(accepts_gzip("gzip;q=0"))
        self.assertFalse(accepts_gzip("br"))
        self.assertFalse(accepts_gzip(None))

    def test_small_bodies_stay_plain_and_large_ones_round_trip(self):
        self.assertEqual(gzip_body(b"{}", "gzip"), (b"{}", False))
        big = b'{"a": "' + b"x" * 5000 + b'"}'
        body, zipped = gzip_body(big, "gzip")
        self.assertTrue(zipped)
        self.assertEqual(gzip.decompress(body), big)
        self.assertEqual(gzip_body(big, "br"), (big, False))

    def test_etag_compare_is_weak(self):
        self.assertTrue(etag_matches('W/"abc"', '"abc"'))
        self.assertTrue(etag_matches('"x", "abc"', '"abc"'))
        self.assertFalse(etag_matches('"abd"', '"abc"'))
        self.assertFalse(etag_matches(None, '"abc"'))

    def test_static_file_reloads_on_change(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "index.html"
            path.write_text("<p>one</p>" * 500)
            page = StaticFile(path).load()
            first = page.etag
            body, zipped = page.body("gzip")
            self.assertTrue(zipped)
            self.assertEqual(gzip.decompress(body), path.read_bytes())
            self.assertEqual(page.load().etag, first)
            path.write_text("<p>two</p>" * 500)
            self.assertNotEqual(page.load().etag, first)
            self.assertEqual(page.body(None)[0], path.read_bytes())


class ShortCacheTests(unittest.TestCase):
    def test_one_load_for_concurrent_callers_and_expiry(self):
        now = [0.0]
        cache = ShortCache(5, clock=lambda: now[0])
        calls = []

        def load():
            calls.append(1)
            time.sleep(0.05)
            return {"n": len(calls)}

        threads = [threading.Thread(target=cache.get, args=("k", load)) for _ in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(calls), 1)
        now[0] = 6
        self.assertEqual(cache.get("k", load), {"n": 2})
        cache.clear()
        self.assertEqual(cache.get("k", load), {"n": 3})

    def test_errors_are_not_kept(self):
        cache = ShortCache(5)
        with self.assertRaises(RuntimeError):
            cache.get("k", lambda: (_ for _ in ()).throw(RuntimeError("down")))
        self.assertEqual(cache.get("k", lambda: 1), 1)


def issue(number, lane="todo", state="open", updated="2026-12-01T10:00:00Z"):
    meta = {"project": "Личное", "lane": lane, "plan": "", "due": ""}
    return {"number": number, "title": f"T{number}", "state": state, "updated_at": updated,
            "body": "x\n" + marker(meta)}


class IssueCacheTests(unittest.TestCase):
    def setUp(self):
        self.now = [0.0]
        self.jobs = []
        self.cache = IssueCache(clock=lambda: self.now[0], background=self.jobs.append)
        self.rows = {1: issue(1), 2: issue(2, state="closed")}
        self.lists = 0

        def api(method, path, payload=None):
            if path == "repos/o/HQ":
                return {"private": True}
            if method == "GET" and "?" in path:
                self.lists += 1
                return [dict(r) for r in self.rows.values()] if "page=1" in path else []
            number = int(path.rsplit("/", 1)[1])
            if method == "PATCH":
                self.rows[number].update(payload, updated_at="2026-12-02T10:00:00Z")
            return dict(self.rows[number])

        self.board = lambda: Board(api=api, repo="o/HQ", cache=self.cache)

    def test_fresh_reads_come_from_memory_and_stale_ones_refresh_in_background(self):
        self.assertEqual([c["id"] for c in self.board().list(True)], [2, 1])
        self.assertEqual(self.lists, 1)
        self.now[0] = 10
        board = self.board()
        self.assertEqual(len(board.list()), 1)
        self.assertEqual((self.lists, board.stale), (1, False))
        self.rows[3] = issue(3)
        self.now[0] = 100
        board = self.board()
        self.assertEqual(len(board.list(True)), 2, "old copy answered at once")
        self.assertTrue(board.stale)
        self.assertEqual(len(self.jobs), 1)
        self.board().list(True)
        self.assertEqual(len(self.jobs), 1, "one refresh at a time")
        self.jobs.pop()()
        board = self.board()
        self.assertEqual([c["id"] for c in board.list(True)], [3, 2, 1])
        self.assertFalse(board.stale)

    def test_a_write_updates_the_copy_and_survives_an_older_refresh(self):
        board = self.board()
        card = board.list()[0]
        old_rows = [dict(r) for r in self.rows.values()]
        board.apply("update_task", {"id": card["id"], "revision": card["revision"], "status": "doing"})
        self.assertEqual(self.board().list()[0]["status"], "doing")
        self.cache.store("o/HQ", old_rows, self.now[0])  # a list that was loading before the click
        self.assertEqual(self.board().list()[0]["status"], "doing")

    def test_conflict_rereads_the_card_into_the_copy(self):
        board = self.board()
        card = board.list()[0]
        self.rows[1].update(issue(1, lane="doing", updated="2026-12-03T00:00:00Z"))
        with self.assertRaises(Exception):
            board.apply("update_task", {"id": 1, "revision": card["revision"], "status": "done"})
        self.assertEqual(self.board().list()[0]["status"], "doing")


if __name__ == "__main__":
    unittest.main()


class ServerIndexTests(unittest.TestCase):
    """The real server: page from memory, gzip, 304 for an unchanged page."""

    def test_burst_of_connections_is_not_reset(self):
        # Страница шлёт пачку из ~50 запросов; при очереди 5 и занятом сервере лишние подключения сбрасывались.
        # Сервер слушает, но пока не принимает: все 60 подключений должны встать в очередь и потом получить ответ.
        import http.client
        import importlib.util
        import socket
        spec = importlib.util.spec_from_file_location(
            "dashboard_server_burst", Path(__file__).resolve().parents[1] / "dashboard-server-m4.py")
        server_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server_module)
        self.assertGreaterEqual(server_module.DashboardHTTPServer.request_queue_size, 64)
        with tempfile.TemporaryDirectory() as folder:
            page = Path(folder) / "index.html"
            page.write_text("<!doctype html><p>Командный центр</p>", encoding="utf-8")
            server_module.INDEX_PAGE = StaticFile(page)
            httpd = server_module.DashboardHTTPServer(("127.0.0.1", 0), server_module.Handler)
            self.addCleanup(httpd.server_close)
            port = httpd.server_address[1]
            socks = []
            for _ in range(60):
                sock = socket.create_connection(("127.0.0.1", port), timeout=5)
                self.addCleanup(sock.close)
                sock.sendall(b"GET /?tab=tasks HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
                socks.append(sock)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            self.addCleanup(httpd.shutdown)
            for sock in socks:
                response = http.client.HTTPResponse(sock)
                response.begin()
                self.assertEqual(response.status, 200)
                response.read()

    def test_index_gzip_etag_and_304(self):
        import http.client
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "dashboard_server_fast", Path(__file__).resolve().parents[1] / "dashboard-server-m4.py")
        server_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server_module)
        with tempfile.TemporaryDirectory() as folder:
            page = Path(folder) / "index.html"
            page.write_text("<!doctype html>" + "<p>Командный центр</p>" * 400, encoding="utf-8")
            server_module.INDEX_PAGE = StaticFile(page)
            httpd = server_module.DashboardHTTPServer(("127.0.0.1", 0), server_module.Handler)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            self.addCleanup(httpd.server_close)
            self.addCleanup(httpd.shutdown)

            def get(headers):
                conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                conn.request("GET", "/?tab=tasks", headers=headers)
                response = conn.getresponse()
                body = response.read()
                conn.close()
                return response, body

            response, body = get({"Accept-Encoding": "gzip"})
            self.assertEqual(response.status, 200)
            self.assertEqual(response.getheader("Content-Encoding"), "gzip")
            self.assertEqual(gzip.decompress(body), page.read_bytes())
            self.assertIn("no-cache", response.getheader("Cache-Control"))
            etag = response.getheader("ETag")
            response, body = get({"If-None-Match": "W/" + etag})
            self.assertEqual((response.status, body), (304, b""))
            page.write_text("<p>новая версия</p>", encoding="utf-8")
            response, body = get({"If-None-Match": etag})
            self.assertEqual((response.status, body), (200, page.read_bytes()))


class IssueCacheRaceTests(unittest.TestCase):
    def test_card_created_while_a_refresh_was_loading_survives_it(self):
        now = [0.0]
        cache = IssueCache(clock=lambda: now[0], background=lambda work: None)
        cache.store("o/HQ", [issue(1)], 0.0)
        now[0] = 20.0
        started = now[0]          # a background list starts loading…
        now[0] = 21.0
        cache.remember("o/HQ", issue(2))   # …a card is created meanwhile…
        cache.store("o/HQ", [issue(1)], started)  # …and the older list lands
        rows, _ = cache.read("o/HQ", lambda: [])
        self.assertEqual([r["number"] for r in rows], [2, 1])
        now[0] = 40.0
        cache.store("o/HQ", [issue(1)], 30.0)  # a list started after the write is the truth
        rows, _ = cache.read("o/HQ", lambda: [])
        self.assertEqual([r["number"] for r in rows], [1])
