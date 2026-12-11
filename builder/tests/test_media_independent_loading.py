"""The authenticated local feed must remain usable while news is unavailable."""

import json
import shutil
import subprocess
import unittest
from pathlib import Path


PAGE = Path(__file__).resolve().parents[1] / "mac-mini-dashboard" / "index.html"
HARNESS = r"""
const vm = require('node:vm');
const source = require('node:fs').readFileSync(0, 'utf8');

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}
const turn = () => new Promise(resolve => setImmediate(resolve));
function response(status, data = {}) {
  return { status, ok: status >= 200 && status < 300, json: async () => data };
}
const factoryData = {
  state: 'ready',
  editorial_previews: [
    { platform: 'linkedin', account: '@example', title: 'LinkedIn draft', text: 'Ready to review.' },
    { platform: 'x', account: '@example', title: 'X draft', text: 'One short update.' },
  ],
};

function setup(channel) {
  const nodes = new Map();
  const node = id => {
    if (!nodes.has(id)) nodes.set(id, {
      hidden: true, innerHTML: '', textContent: '', dataset: {},
      setAttribute() {}, removeAttribute() {}, toggleAttribute() {},
      classList: { add() {}, remove() {}, toggle() {} },
    });
    return nodes.get(id);
  };
  const requests = { factory: deferred(), news: deferred() };
  const context = vm.createContext({
    document: { getElementById: node, querySelectorAll: () => [] },
    MEDIA_FACTORY_API: 'factory',
    MEDIA_API: 'news',
    mediaChannel: channel,
    mediaLoading: false, mediaFactoryLoading: false, mediaFactorySeq: 0,
    mediaOwnerDenied: false, mediaFactoryData: null, mediaFactoryStale: false,
    mediaCars: [], mediaToday: [], mediaNews: [], mediaReview: [],
    mediaSettings: null, mediaDigests: null, mediaComments: [],
    mmHeaders: () => ({}),
    fetch: url => requests[url].promise,
    mediaPersonalLoad() {}, mediaFactoryRenderLinkedinPerformance() {},
    mediaFactoryRenderStaleNotes() {}, mediaRenderBoard() {}, mediaRender() {},
    mediaSetState(text) { node('media-state').textContent = text; },
  });
  context.mediaFactoryRenderPanels = () => context.mediaFactoryRenderEditorialPreviews();
  context.mediaShowChannel = next => {
    context.mediaChannel = next;
    context.mediaFactoryRenderEditorialPreviews();
  };
  vm.runInContext(source, context);
  return {
    requests, load: () => context.mediaLoad(),
    state: () => ({
      hidden: node('media-body').hidden,
      chrome: context.mediaChannel,
      preview: node('media-editorial-preview-list').innerHTML,
      previewHidden: node('media-editorial-previews').hidden,
    }),
  };
}

(async () => {
  const partial = setup('linkedin');
  const partialLoad = partial.load();
  partial.requests.factory.resolve(response(200, factoryData));
  await turn();
  const beforeNews = partial.state();
  partial.requests.news.resolve(response(503));
  await partialLoad;

  const denied = {};
  for (const [first, second] of [['factory', 'news'], ['news', 'factory']]) {
    for (const status of [401, 403]) {
      const request = setup('x');
      const done = request.load();
      request.requests[first].resolve(response(status));
      await turn();
      request.requests[second].resolve(response(200, second === 'factory' ? factoryData : { state: 'ready' }));
      await done;
      denied[first + status] = request.state();
    }
  }
  process.stdout.write(JSON.stringify({ beforeNews, afterNews: partial.state(), denied }));
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


class MediaIndependentLoadingTests(unittest.TestCase):
    @unittest.skipIf(shutil.which("node") is None, "node is not installed")
    def test_owner_feed_renders_independently_and_access_denials_win(self):
        source = PAGE.read_text(encoding="utf-8")
        script = "\n".join(
            source[source.index(start):source.index(end)]
            for start, end in (
                ("function mediaEsc(", "function mediaParis("),
                ("function mediaFactoryRenderEditorialPreviews(", "function mediaFactoryRenderPanels("),
                ("async function mediaFactoryLoad(", "async function mediaFactoryDetailHtml("),
                ("function mediaClearLinkedinState(", "function mediaRenderStats("),
            )
        )
        result = subprocess.run(
            ["node", "-e", HARNESS],
            input=script,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        states = json.loads(result.stdout)
        for phase in ("beforeNews", "afterNews"):
            with self.subTest(phase=phase):
                self.assertFalse(states[phase]["hidden"])
                self.assertFalse(states[phase]["previewHidden"])
                self.assertEqual(states[phase]["chrome"], "linkedin")
                self.assertIn("LinkedIn draft", states[phase]["preview"])
        for endpoint, state in states["denied"].items():
            with self.subTest(denied=endpoint):
                self.assertTrue(state["hidden"])
                self.assertTrue(state["previewHidden"])
                self.assertEqual(state["preview"], "")
