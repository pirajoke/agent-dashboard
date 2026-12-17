"""The authenticated local feed must remain usable while news is unavailable."""

import json
import shutil
import subprocess
import unittest
from pathlib import Path

from test_media_editorial_previews import DOM_FIXTURE, DELIVERY_STUBS, delivery_script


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
    { platform: 'linkedin', account: '@example', title: 'LinkedIn draft', text: 'LinkedIn draft\n\nReady to review.' },
    { platform: 'x', account: '@example', title: 'X draft', text: 'X draft\n\nOne short update.' },
  ],
};

function setup(channel) {
""" + DOM_FIXTURE + r"""
  const requests = { factory: deferred(), news: deferred() };
  const context = vm.createContext({
    document: { getElementById: node, querySelector: () => null, querySelectorAll: () => [] },
    MEDIA_FACTORY_API: 'factory',
    MEDIA_API: 'news',
    mediaChannel: channel,
    mediaLoading: false, mediaFactoryLoading: false, mediaFactorySeq: 0,
    mediaOwnerDenied: false, mediaFactoryData: null, mediaFactoryStale: false,
    mediaCars: [], mediaToday: [], mediaNews: [], mediaReview: [],
    mediaDigestEdits: new Map(), mediaSlots: [], mediaSavedSlots: [],
    mediaSettings: null, mediaDigests: null, mediaComments: [], mediaChannelPosts: [],
    mmHeaders: () => ({}),
    fetch: url => requests[url].promise,
    mediaStudio: { clear() { context.studioCleared = true; } },
    mediaDirectoryLoad() {}, mediaDirectoryClear() {},
    mediaScheduleLoad() {}, mediaScheduleClear() {},
    mediaDayReportLoad() {},
    mediaPersonalLoad() {}, mediaRender() {}, mediaShowChannel(next) { context.mediaChannel = next; },
    mediaSetState(text) { node('media-state').textContent = text; },
""" + DELIVERY_STUBS + r"""
  });
  vm.runInContext(source, context);
  return {
    requests, load: () => context.mediaLoad(),
    state: () => ({
      studioCleared: !!context.studioCleared,
      hidden: node('media-body').hidden,
      chrome: context.mediaChannel,
      feed: node('media-publication-list').innerHTML,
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
  const revoked = setup('x');
  const revokedLoad = revoked.load();
  revoked.requests.factory.resolve(response(200, factoryData));
  await turn();
  const beforeRevocation = revoked.state();
  revoked.requests.news.resolve(response(401));
  await revokedLoad;
  denied.afterFactorySuccess = revoked.state();
  process.stdout.write(JSON.stringify({ beforeNews, afterNews: partial.state(), denied, beforeRevocation }));
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


class MediaIndependentLoadingTests(unittest.TestCase):
    @unittest.skipIf(shutil.which("node") is None, "node is not installed")
    def test_owner_feed_renders_independently_and_access_denials_win(self):
        source = PAGE.read_text(encoding="utf-8")
        script = delivery_script(source) + "\n" + "\n".join(
            source[source.index(start):source.index(end)]
            for start, end in (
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
                self.assertEqual(states[phase]["chrome"], "linkedin")
                self.assertIn("LinkedIn draft", states[phase]["feed"])
                self.assertIn("Ready to review.", states[phase]["feed"])
        self.assertIn("X draft", states["beforeRevocation"]["feed"])
        for endpoint, state in states["denied"].items():
            with self.subTest(denied=endpoint):
                self.assertTrue(state["studioCleared"])
                self.assertTrue(state["hidden"])
                self.assertEqual(state["feed"], "")
