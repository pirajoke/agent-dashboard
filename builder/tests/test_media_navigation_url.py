import json
import shutil
import subprocess
import unittest
from pathlib import Path


PAGE = Path(__file__).resolve().parents[1] / "mac-mini-dashboard" / "index.html"
HARNESS = r"""
const vm = require('node:vm');

function openPage(href) {
  const sections = Object.fromEntries(
    ['work', 'weekly', 'growth', 'money', 'platforms', 'documents', 'media'].map(route => [
      'section-' + route, {classList: new Set()},
    ])
  );
  for (const section of Object.values(sections)) {
    section.classList.remove = name => section.classList.delete(name);
  }
  const location = new URL(href);
  const writes = [];
  const history = {
    replaceState(_state, _title, url) {
      location.href = new URL(url, location.href).href;
      writes.push('replace');
    },
    pushState() { writes.push('push'); },
  };
  const document = {
    getElementById: name => sections[name],
    querySelectorAll: selector => selector === '.section' ? Object.values(sections) : [],
    querySelector: () => null,
    documentElement: {classList: {remove() {}}},
  };
  const context = vm.createContext({
    URL, URLSearchParams, location, history, document, Event: class {},
    window: {location, history, dispatchEvent() {}},
    IS_FILE_DASHBOARD: location.protocol === 'file:',
    tabOrderButtons: () => [],
    setTimeout() {},
    openMainManager() {},
    ccLoadPlatformResources() {},
    ccLoadWorkTools() {},
    mediaLoad() {},
  });
  vm.runInContext(NAVIGATION, context);
  return {
    navigate: route => context.showSection(route),
    snapshot() {
      const active = Object.entries(sections).find(([, node]) => node.classList.has('active'));
      return {url: location.href, active: active?.[0], writes: [...writes]};
    },
  };
}

const page = openPage('https://command.meshly.fr/?keep=1#anchor');
const initial = page.snapshot();
page.navigate('media');
const media = page.snapshot();
const refreshed = openPage(media.url).snapshot();
page.navigate('platforms');
const departed = page.snapshot();

const other = openPage('https://command.meshly.fr/?tab=work');
other.navigate('platforms');
const file = openPage('file:///tmp/index.html');
file.navigate('media');

process.stdout.write(JSON.stringify({
  initial, media, refreshed, departed, other: other.snapshot(), file: file.snapshot()
}));
"""


@unittest.skipIf(shutil.which("node") is None, "node is not installed")
class MediaNavigationUrlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = PAGE.read_text(encoding="utf-8")
        start = source.index("const CC_GROUPS = Object.freeze(")
        end = source.index("function initPixelAgentsFrame()", start)
        result = subprocess.run(
            ["node", "-e", "const NAVIGATION = " + json.dumps(source[start:end]) + ";\n" + HARNESS],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        cls.states = json.loads(result.stdout)

    def test_selecting_media_updates_address_and_refresh_reopens_media(self):
        self.assertEqual(self.states["initial"]["active"], "section-work")
        self.assertEqual(self.states["initial"]["writes"], [])
        self.assertEqual(self.states["media"]["active"], "section-media")
        self.assertEqual(self.states["media"]["url"], "https://command.meshly.fr/?keep=1&tab=media#anchor")
        self.assertEqual(self.states["media"]["writes"], ["replace"])
        self.assertEqual(self.states["refreshed"]["active"], "section-media")
        self.assertEqual(self.states["refreshed"]["writes"], [])

    def test_leaving_media_removes_only_its_tab(self):
        self.assertEqual(self.states["departed"]["active"], "section-platforms")
        self.assertEqual(self.states["departed"]["url"], "https://command.meshly.fr/?keep=1#anchor")
        self.assertEqual(self.states["departed"]["writes"], ["replace", "replace"])

    def test_non_media_navigation_and_file_mode_leave_address_unchanged(self):
        for key, route, url in [
            ("other", "section-platforms", "https://command.meshly.fr/?tab=work"),
            ("file", "section-media", "file:///tmp/index.html"),
        ]:
            with self.subTest(key=key):
                self.assertEqual(self.states[key], {"url": url, "active": route, "writes": []})
