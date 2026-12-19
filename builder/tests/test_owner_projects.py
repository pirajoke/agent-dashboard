"""Owner project cards in MAIN MANAGER («Личное»).

A card is a short status plus links to the documents that keep the real record.
It comes from `navigation.command_center.projects` in the private Portfolio
Registry, only for the owner, and never reaches the public page. All data here
is synthetic.
"""
from __future__ import annotations

import io
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from dashboard_builder.platform_resources import owner_projects_projection

BUILDER = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("dashboard_owner_projects_test", BUILDER / "dashboard-server-m4.py")
SERVER = importlib.util.module_from_spec(spec)
spec.loader.exec_module(SERVER)
TOOL = BUILDER / "owner_project_card.py"
SECRET = "Synthetic-private-fact-7f3a"
PUBLIC = {"state": "owner_required", "verified_at": None, "projects": []}


def card(**changes):
    result = {"id": "fixture-project", "name": "FIXTURE PROJECT", "status": "Preparing; nothing filed.",
              "checked": "2026-10-20",
              "facts": [{"label": "Route", "text": SECRET}],
              "tasks": ["Fixture task one", "Fixture task two"],
              "links": [{"label": "Inventory", "url": "https://docs.google.com/document/d/fixture-doc/edit"},
                        {"label": "Checklist", "url": "https://docs.google.com/spreadsheets/d/fixture-sheet/edit"}]}
    result.update(changes)
    return result


def registry(*cards, **block):
    return {"schema_version": 2, "projects": [{"name": "Untouched canonical record"}],
            "navigation": {"command_center": {"platforms": {}, "projects": list(cards), **block}}}


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "PORTFOLIO-REGISTRY.json"

    def project(self, data, owner=True):
        self.path.write_text(json.dumps(data), encoding="utf-8")
        return owner_projects_projection(self.path, owner=owner)

    def test_owner_sees_card_with_only_allowlisted_fields(self):
        extra = card(private_path="/Users/someone/vault", owner_email="someone@example.com")
        extra["facts"][0]["source_file"] = "/private/never"
        out = self.project(registry(extra))
        self.assertEqual(out["state"], "ready")
        self.assertEqual(out["projects"], [card()])

    def test_anonymous_gets_nothing_and_registry_is_not_read(self):
        self.path.write_text(json.dumps(registry(card())), encoding="utf-8")
        with patch.object(Path, "open", side_effect=AssertionError("read")):
            self.assertEqual(owner_projects_projection(self.path, owner=False), PUBLIC)

    def test_repeated_id_never_shows_a_second_card(self):
        out = self.project(registry(card(), card(status="Older duplicate")))
        self.assertEqual([p["status"] for p in out["projects"]], ["Preparing; nothing filed."])

    def test_unsafe_links_and_overlong_text_are_dropped_not_the_card(self):
        bad_links = [{"label": "Query", "url": "https://docs.google.com/document/d/x/edit?usp=sharing"},
                     {"label": "Other host", "url": "https://example.com/doc"},
                     {"label": "Plain http", "url": "http://docs.google.com/document/d/x"},
                     {"label": "Inventory", "url": "https://docs.google.com/document/d/fixture-doc/edit"}]
        out = self.project(registry(card(links=bad_links, tasks=["x" * 201, "ok"],
                                         facts=[{"label": "L", "text": "y" * 401}, {"label": "Fine", "text": "z"}])))
        shown = out["projects"][0]
        self.assertEqual([link["label"] for link in shown["links"]], ["Inventory"])
        self.assertEqual(shown["tasks"], ["ok"])
        self.assertEqual(shown["facts"], [{"label": "Fine", "text": "z"}])

    def test_card_without_id_name_or_status_is_skipped(self):
        out = self.project(registry(card(id="Bad Id"), card(id="no-name", name=""), card(id="no-status", status=None),
                                    card(id="kept")))
        self.assertEqual([p["id"] for p in out["projects"]], ["kept"])

    def test_missing_or_broken_registry_is_honest(self):
        self.assertEqual(owner_projects_projection(self.path, owner=True)["state"], "not_configured")
        self.assertEqual(self.project({"schema_version": 2, "navigation": {"command_center": {"projects": {}}}})["state"],
                         "unavailable")
        self.assertEqual(self.project({"schema_version": 1})["state"], "unavailable")

    def test_projects_only_registry_keeps_platform_links_ready(self):
        from dashboard_builder.platform_resources import platform_resources_projection
        self.path.write_text(json.dumps({"schema_version": 2, "navigation": {"command_center": {"projects": [card()]}}}))
        self.assertEqual(platform_resources_projection(self.path, owner=True)["state"], "ready")


class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve()
        self.vault = self.home / "fixture-vault"
        path = self.vault / "35-Systems" / "PORTFOLIO-REGISTRY.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(registry(card())))

    def call(self, host="command.meshly.fr", token=None, cloud_owner=False, query=""):
        handler = SERVER.Handler.__new__(SERVER.Handler)
        handler.path, handler.command = "/api/owner-projects" + query, "GET"
        handler.headers = {"Host": host}
        if token is not None:
            handler.headers["X-Dashboard-Run-Token"] = token
        handler.wfile = io.BytesIO()
        out = {"headers": {}}
        handler.send_response = lambda status, *args: out.update(status=status)
        handler.send_header = lambda key, value: out["headers"].update({key.lower(): str(value)})
        handler.end_headers = lambda: None
        with patch.object(SERVER, "HOME", self.home), patch.object(SERVER, "JARVIS_VAULT_ROOT", self.vault), \
             patch.object(SERVER, "_dashboard_run_token", return_value="synthetic-owner-token"), \
             patch.object(SERVER.Handler, "_cloudflare_access_owner", return_value=cloud_owner):
            handler.do_GET()
        out["body"] = handler.wfile.getvalue().decode("utf-8")
        return out

    def test_queue_counts_only_local_states(self):
        from datetime import datetime, timezone
        path = self.home / "mac-jobs/status.json"
        path.parent.mkdir()
        data = dict(at=datetime.now(timezone.utc).isoformat(), result="paused", engine="codex",
                    resource_gate={"paused": False}, queued=list(range(20)),
                    jobs=[dict(state=s, title="never-return") for s in ("waiting", "working", "elsewhere")])
        path.write_text(json.dumps(data))
        def get():
            return json.loads(self.call(cloud_owner=True, query="?view=workspaces")["body"])["queue"]
        result = get()
        self.assertEqual((result["waiting"], result["working"], result["pause"]), (1, 1, "limit"))
        self.assertNotIn("never-return", str(result))
        self.assertEqual(json.loads(self.call(query="?view=workspaces")["body"]), {})
        path.write_text(json.dumps(dict(data, at="2020-01-01T00:00:00Z")))
        self.assertEqual(get(), {"state": "unavailable"})

    def test_workspace_projection(self):
        import time
        keys = list("abcdefg")
        config = self.home / ".config/dashboard-workspaces.json"
        config.parent.mkdir()
        self.assertIsNone(json.loads(self.call(cloud_owner=True, query="?view=workspaces")["body"])["workspaces"])
        config.write_text(json.dumps(dict(folder="sample", keys=keys, labels=["A", "B", "C"])))
        path = self.home / ".local/share/sample/overview.json"
        path.parent.mkdir(parents=True)
        now = int(time.time())
        sample = dict(at=now, cycle=now, plans={"private-ref": "private-ref"},
                      tasks=2, bad=[2, 3], rows={k: [1, 2, 3, 4] for k in keys})
        path.write_text(json.dumps(sample))
        with patch.object(SERVER, "workspace_counts", side_effect=AssertionError):
            for token in (None, "wrong"):
                self.assertEqual(json.loads(self.call(token=token, query="?view=workspaces")["body"]), {})
        def read():
            return json.loads(self.call(cloud_owner=True, query="?view=workspaces")["body"])["workspaces"]
        with patch.object(SERVER, "owner_projects_projection", side_effect=AssertionError):
            result = read()
            self.assertEqual(json.loads(self.call(token="synthetic-owner-token", query="?view=workspaces")["body"])["workspaces"], result)
        self.assertNotIn("workspaces", json.loads(self.call(cloud_owner=True)["body"]))
        self.assertEqual(result["pending"], 1)
        self.assertNotIn("private-ref", str(result))
        self.assertEqual(result["failures"], [2, 3])
        for overrides in [dict(at=now-901), dict(tasks=True), dict(rows={}), dict(bad=[5])]:
            path.write_text(json.dumps(dict(sample, **overrides)))
            self.assertEqual(read(), {"state": "unavailable"})
        target = path.with_suffix(".backup")
        target.write_text(json.dumps(sample))
        path.unlink()
        path.symlink_to(target)
        self.assertEqual(read(), {"state": "unavailable"})

    def test_crm_view_is_owner_only_and_allowlisted(self):
        import time
        def get(**kw):
            return json.loads(self.call(query="?view=crm", **kw)["body"])
        self.assertIsNone(get(cloud_owner=True)["crm"])
        path = self.home / ".local/share/crm-view/crm-view.json"
        path.parent.mkdir(parents=True)
        item = dict(id="fixture-opp", title="Fixture deal", stage="talking", updated="2026-12-19",
                    next="call back", archived=False, reason="", private_path="/Users/never")
        sample = dict(version=1, at=int(time.time()), projects=[
            dict(key="alpha", label="Alpha", meetings_30d=3, items=[item, dict(item, id="old", archived=True, next="", reason="silence")])])
        path.write_text(json.dumps(sample))
        with patch.object(SERVER, "crm_view", side_effect=AssertionError):
            for token in (None, "wrong"):
                self.assertEqual(get(token=token), {})
        result = get(cloud_owner=True)["crm"]
        self.assertEqual(get(token="synthetic-owner-token")["crm"], result)
        self.assertEqual(result["state"], "ready")
        group = result["projects"][0]
        self.assertEqual((group["key"], group["meetings"], [i["archived"] for i in group["items"]]), ("alpha", 3, [False, True]))
        self.assertNotIn("id", group["items"][0])
        self.assertNotIn("/Users/never", json.dumps(result))
        bad_items = [dict(item, updated="19.12"), dict(item, archived="no"), dict(item, title="x\u0007"), dict(item, title="  "), dict(item, updated="\u0662\u0660\u0662\u0666-12-19")]
        for overrides in [dict(at=int(time.time()) - 1801), dict(version=2), dict(projects={}),
                          *[dict(projects=[dict(sample["projects"][0], items=[b])]) for b in bad_items],
                          dict(projects=[sample["projects"][0], sample["projects"][0]])]:
            with self.subTest(overrides=list(overrides)):
                path.write_text(json.dumps(dict(sample, **overrides)))
                self.assertEqual(get(cloud_owner=True)["crm"], {"state": "unavailable"})
        target = path.with_suffix(".backup")
        target.write_text(json.dumps(sample))
        path.unlink()
        path.symlink_to(target)
        self.assertEqual(get(cloud_owner=True)["crm"], {"state": "unavailable"})

    def test_every_host_needs_strict_owner(self):
        for host in ("localhost:7777", "127.0.0.1:7777", "command.meshly.fr", "spoofed.invalid"):
            for token in (None, "wrong"):
                with self.subTest(host=host, token=token):
                    out = self.call(host=host, token=token)
                    self.assertEqual(json.loads(out["body"]), PUBLIC)
                    self.assertNotIn(SECRET, out["body"])
                    self.assertIn("no-store", out["headers"]["cache-control"])

    def test_owner_by_token_or_google_login_gets_card(self):
        for options in ({"token": "synthetic-owner-token"}, {"cloud_owner": True}):
            with self.subTest(options=options):
                out = self.call(**options)
                self.assertEqual(json.loads(out["body"])["projects"], [card()])
                self.assertNotIn("Untouched canonical record", out["body"])


class UpsertToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "PORTFOLIO-REGISTRY.json"
        self.path.write_text(json.dumps({"schema_version": 2, "projects": [{"name": "Untouched canonical record"}],
                                         "navigation": {"command_center": {"platforms": {"jarvis": {"resources": []}}}}}))

    def run_tool(self, payload):
        return subprocess.run([sys.executable, str(TOOL), "--registry", str(self.path)], input=json.dumps(payload),
                              capture_output=True, text=True, check=False)

    def test_add_then_update_keeps_one_card_and_the_rest_of_the_registry(self):
        self.assertEqual(self.run_tool(card()).returncode, 0)
        result = self.run_tool(card(status="Updated status"))
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(self.path.read_text())
        self.assertEqual(data["projects"], [{"name": "Untouched canonical record"}])
        self.assertEqual(data["navigation"]["command_center"]["platforms"], {"jarvis": {"resources": []}})
        cards = data["navigation"]["command_center"]["projects"]
        self.assertEqual([c["status"] for c in cards], ["Updated status"])
        self.assertEqual(len(list(self.path.parent.glob("PORTFOLIO-REGISTRY.json.bak-*"))) >= 1, True)
        self.assertEqual(owner_projects_projection(self.path, owner=True)["projects"], [card(status="Updated status")])

    def test_card_the_server_would_trim_is_refused_and_registry_unchanged(self):
        before = self.path.read_text()
        result = self.run_tool(card(links=[{"label": "Bad", "url": "https://docs.google.com/d?x=1"}]))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.path.read_text(), before)

    def test_card_without_checked_date_is_refused(self):
        payload = card()
        del payload["checked"]
        self.assertEqual(self.run_tool(payload).returncode, 1)

    def test_no_thirteenth_card_that_would_stay_hidden(self):
        for i in range(12):
            self.assertEqual(self.run_tool(card(id=f"card-{i}")).returncode, 0)
        self.assertEqual(self.run_tool(card(id="card-12")).returncode, 1)
        self.assertEqual(self.run_tool(card(id="card-3", status="Still updatable")).returncode, 0)

    def test_missing_registry_is_not_created(self):
        self.path.unlink()
        self.assertEqual(self.run_tool(card()).returncode, 2)
        self.assertFalse(self.path.exists())


class PageTests(unittest.TestCase):
    def test_owner_cards_are_loaded_at_runtime_never_baked_into_the_page(self):
        page = (BUILDER / "mac-mini-dashboard" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="mm-owner-projects" hidden', page)
        self.assertIn("/api/owner-projects", page)


if __name__ == "__main__":
    unittest.main()
