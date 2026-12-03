"""Техника → Mac mini shows «Где сейчас работа» (Макс 2026-12-03, HQ «видеть, где что исполняется»)."""
import json
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dashboard_builder.env_routing import env_routing_projection

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / "mac-mini-dashboard" / "index.html"
SERVER = ROOT / "dashboard-server-m4.py"
NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


def item(n, state="queued", **kw):
    return dict({"repo": "pirajoke/hq", "number": n, "title": f"Задача {n}", "state": state, "queue": "mac:job",
                 "url": f"https://github.com/pirajoke/hq/issues/{n}", "needs_macmini": False, "fallback": False}, **kw)


SAMPLE = {
    "at": "2026-12-03T11:58:00Z", "offline_after_minutes": 10,
    "envs": {"cloud": {"label": "env:cloud", "icon": "☁", "name": "Облако"},
             "macmini": {"label": "env:macmini", "icon": "🖥", "name": "Mac mini"},
             "macbook": {"label": "env:macbook", "icon": "💻", "name": "MacBook"}},
    "groups": {"macmini": [item(1, "working", needs_macmini=True), item(2)],
               "cloud": [item(3, fallback=True)],
               "macbook": [item(4, "blocked", repo="pirajoke/corp-it", queue=None)],
               "none": []},
    "macmini": {"online": True, "seen_at": "2026-12-03T11:58:00Z", "slots": 3, "queued": 2, "paused": None},
}


class ProjectionTests(unittest.TestCase):
    def write(self, text):
        path = Path(tempfile.mkdtemp()) / "env-routing.json"
        path.write_text(text)
        return path

    def test_owner_sees_items(self):
        out = env_routing_projection(self.write(json.dumps(SAMPLE)), owner=True, now=NOW)
        self.assertEqual(out["state"], "fresh")
        self.assertEqual(out["groups"]["macmini"]["total"], 2)
        self.assertEqual(out["groups"]["macmini"]["working"], 1)
        self.assertEqual(out["groups"]["macbook"]["blocked"], 1)
        self.assertEqual(out["groups"]["macmini"]["items"][0]["title"], "Задача 1")
        self.assertEqual(out["macmini"], {"seen_at": "2026-12-03T11:58:00Z", "seen_age_seconds": 120, "online": True,
                                          "slots": 3, "queued": 2, "paused": False})

    def test_old_pulse_in_fresh_file_is_offline(self):
        old = dict(SAMPLE, macmini=dict(SAMPLE["macmini"], seen_at="2026-12-03T11:00:00Z"))
        out = env_routing_projection(self.write(json.dumps(old)), owner=True, now=NOW)
        self.assertEqual(out["state"], "fresh")
        self.assertFalse(out["macmini"]["online"])

    def test_wrong_envs_shape_is_ignored(self):
        out = env_routing_projection(self.write(json.dumps(dict(SAMPLE, envs=["cloud"]))), owner=True, now=NOW)
        self.assertEqual(out["envs"], {})
        self.assertEqual(out["groups"]["cloud"]["total"], 1)

    def test_public_viewer_gets_counts_only(self):
        out = env_routing_projection(self.write(json.dumps(SAMPLE)), owner=False, now=NOW)
        text = json.dumps(out, ensure_ascii=False)
        self.assertNotIn("Задача", text)
        self.assertNotIn("issues/", text)
        self.assertEqual(out["groups"]["cloud"], {"total": 1, "working": 0, "blocked": 0})

    def test_stale_after_fifteen_minutes(self):
        out = env_routing_projection(self.write(json.dumps(SAMPLE)), owner=True, now=NOW + timedelta(minutes=20))
        self.assertEqual(out["state"], "stale")

    def test_missing_broken_and_timeless(self):
        self.assertEqual(env_routing_projection(Path("/nope/x.json"), owner=True)["state"], "not_installed")
        self.assertEqual(env_routing_projection(self.write("{oops"), owner=True)["state"], "unreadable")
        self.assertEqual(env_routing_projection(self.write("[]"), owner=True)["state"], "unreadable")
        self.assertEqual(env_routing_projection(self.write("{}"), owner=True)["state"], "unreadable")

    def test_bad_items_and_urls_are_dropped(self):
        bad = dict(SAMPLE, groups={"cloud": [{"repo": 1}, item(5, url="javascript:alert(1)", state="weird")],
                                   "macmini": "x"})
        out = env_routing_projection(self.write(json.dumps(bad)), owner=True, now=NOW)
        self.assertEqual(out["groups"]["cloud"]["total"], 1)
        self.assertIsNone(out["groups"]["cloud"]["items"][0]["url"])
        self.assertEqual(out["groups"]["cloud"]["items"][0]["state"], "queued")
        self.assertEqual(out["groups"]["macmini"]["total"], 0)


class WiringTests(unittest.TestCase):
    def test_server_route_passes_owner(self):
        source = SERVER.read_text()
        start = source.index("if parsed.path == '/api/env/routing':")
        block = source[start:source.index("return", start)]
        self.assertIn("owner=self._dashboard_run_authorized()", block)
        self.assertIn("ENV_ROUTING_FILE", block)

    def test_mini_refresh_loads_the_tile(self):
        source = HTML.read_text()
        start = source.index("async function refreshMini() {")
        self.assertIn("refreshEnvRouting();", source[start:start + 200])


RENDER_SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const browser = await chromium.launch();
  const out = {};
  for (const [name, width] of [['desktop', 1200], ['phone', 390]]) {
    const page = await browser.newPage({ viewport: { width, height: 900 } });
    const errors = [];
    page.on('pageerror', e => errors.push(String(e)));
    await page.route('**/*', route => route.request().url().startsWith('file:') ? route.continue() : route.abort());
    await page.goto(process.argv[2], { waitUntil: 'domcontentloaded' });
    out[name] = await page.evaluate((sample) => {
      const el = document.getElementById('mini-env');
      let n = el; while (n && n !== document.body) { n.hidden = false; n.style.display = 'block'; n = n.parentElement; }
      const read = () => ({
        hidden: el.hidden, note: document.getElementById('mini-env-note').textContent,
        when: document.getElementById('mini-env-when').textContent,
        chips: [...el.querySelectorAll('.env-routing-chip')].map(c => c.textContent),
        rows: [...el.querySelectorAll('.machine-care-row')].map(r => [r.className, r.querySelector('.machine-care-label').textContent, r.querySelector('.machine-care-word').textContent, r.querySelector('.machine-care-detail').textContent]),
        links: [...el.querySelectorAll('.machine-care-label a')].map(a => a.href),
        overflow: el.getBoundingClientRect().right > document.documentElement.clientWidth + 1,
      });
      const r = {};
      renderEnvRouting({ ...sample, state: 'fresh', owner: true, generated_at: new Date(Date.now() - 60000).toISOString(),
        macmini: { ...sample.macmini, seen_at: new Date(Date.now() - 60000).toISOString() } });
      r.fresh = read();
      renderEnvRouting({ ...sample, state: 'stale', owner: true, generated_at: new Date(Date.now() - 40 * 60000).toISOString(),
        macmini: { ...sample.macmini, seen_at: new Date(Date.now() - 40 * 60000).toISOString() } });
      r.stale = read();
      renderEnvRouting({ ...sample, state: 'fresh', owner: true, generated_at: new Date().toISOString(),
        macmini: { ...sample.macmini, online: false, seen_at: new Date(Date.now() - 60 * 60000).toISOString() } });
      r.pulseOld = read();
      renderEnvRouting({ state: 'not_installed' });
      r.missing = read();
      renderEnvRouting(null);
      r.offline = read();
      return r;
    }, JSON.parse(process.argv[3]));
    out[name].errors = errors.filter(e => !/fetch|network|Failed to load/i.test(e));
    if (process.argv[4]) {
      await page.evaluate((sample) => renderEnvRouting({ ...sample, state: 'fresh', owner: true,
        generated_at: new Date(Date.now() - 60000).toISOString(),
        macmini: { ...sample.macmini, seen_at: new Date(Date.now() - 60000).toISOString() } }), JSON.parse(process.argv[3]));
      await page.evaluate(() => { document.querySelectorAll('.section').forEach(s => { if (!s.contains(document.getElementById('mini-env'))) s.style.display = 'none'; }); document.querySelectorAll('body *').forEach(x => { if (['fixed','sticky'].includes(getComputedStyle(x).position) && !x.contains(document.getElementById('mini-env'))) x.style.display = 'none'; }); document.getElementById('mini-env').scrollIntoView(); });
      await page.locator('#mini-env').screenshot({ path: `${process.argv[4]}/env-tile-${name}.png` });
    }
    await page.close();
  }
  await browser.close();
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""


def _has_playwright():
    if not shutil.which("node"):
        return False
    return subprocess.run(["node", "-e", "require('playwright')"], capture_output=True).returncode == 0


def project_sample():
    path = Path(tempfile.mkdtemp()) / "env-routing.json"
    path.write_text(json.dumps(SAMPLE))
    return env_routing_projection(path, owner=True, now=NOW)


@unittest.skipUnless(_has_playwright(), "playwright + chromium are needed to render the page")
class RenderTests(unittest.TestCase):
    def test_tile_renders_on_desktop_and_phone(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "render.js"
            script.write_text(RENDER_SCRIPT)
            shots = __import__("os").environ.get("ENV_TILE_SHOTS", "")
            result = subprocess.run(["node", str(script), HTML.as_uri(), json.dumps(project_sample()), shots],
                                    capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        for name in ("desktop", "phone"):
            view = out[name]
            self.assertEqual(view["errors"], [], name)
            fresh = view["fresh"]
            self.assertFalse(fresh["hidden"])
            self.assertIn("Mac mini на связи", fresh["note"])
            self.assertEqual(fresh["chips"][:3], ["🖥 Mac mini: 2в работе 1", "☁ Облако: 1ждут", "💻 MacBook: 1ждут"])
            rows = {row[1]: row for row in fresh["rows"]}
            self.assertIn("is-ok", rows["#1 Задача 1"][0])
            self.assertIn("только Mac mini", rows["#1 Задача 1"][3])
            self.assertIn("пока Mac mini спал", rows["#3 Задача 3"][3])
            self.assertIn("is-bad", rows["#4 Задача 4"][0])
            self.assertEqual(rows["#4 Задача 4"][3], "corp-it")
            self.assertTrue(all(u.startswith("https://github.com/") for u in fresh["links"]))
            self.assertFalse(fresh["overflow"], name)
            stale = view["stale"]
            self.assertIn("молчит", stale["when"])
            self.assertIn("облако заберёт", stale["note"])
            self.assertFalse([row for row in stale["rows"] if "is-ok" in row[0]])
            self.assertIn("молчит 60", view["pulseOld"]["when"])
            self.assertIn("не на связи", view["pulseOld"]["note"])
            self.assertFalse([row for row in view["pulseOld"]["rows"] if "is-ok" in row[0]])
            self.assertIn("ещё не присылал", view["missing"]["note"])
            self.assertIn("Нет связи", view["offline"]["note"])


if __name__ == "__main__":
    unittest.main()
