"""Contract tests for the read-only 3D mirror of the Department Campus."""
from __future__ import annotations

import http.server
import importlib
import importlib.util
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from urllib.parse import urlsplit
from campus_archive_write import without_archive_write


BUILDER_DIR = Path(__file__).resolve().parents[1]
ASSETS_DIR = BUILDER_DIR / "dashboard-assets"
SERVER_PATH = BUILDER_DIR / "dashboard-server-m4.py"
SCENE_START = "// ── Campus 3D Scene ──"
SCENE_END = "// ── End Campus 3D Scene ──"


def _block(source: str, start: str, end: str) -> str:
    begin = source.index(start)
    return source[begin:source.index(end, begin + len(start))]


class CampusThreeDimensionalSceneTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.script = without_archive_write((ASSETS_DIR / "script.js").read_text(encoding="utf-8"))
        cls.css = (ASSETS_DIR / "style.css").read_text(encoding="utf-8")
        cls.scene = _block(cls.script, SCENE_START, SCENE_END)
        cls.campus_script = _block(
            cls.script, "// ── Department Campus ──", "// ── End Department Campus ──"
        )
        cls.campus = importlib.import_module("dashboard_builder.department_campus")
        cls.html = cls.campus.build_department_campus_html()
        spec = importlib.util.spec_from_file_location("dashboard_server_campus_3d", SERVER_PATH)
        cls.server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.server)

    def test_ac_1_stage_and_toggle_are_progressive_and_hidden_by_default(self):
        stage = re.search(r"<div class=\"campus-stage-3d\"[^>]*>", self.html).group(0)
        # The picture and its mirror labels are hidden from screen readers (the 2D map keeps the semantics);
        # the stage itself is not, so the department card opened on it stays readable, and neither is the layer of
        # names, whose department buttons take the keyboard: each other name is hidden on its own.
        self.assertNotIn("aria-hidden", stage)
        self.assertIn(" hidden", stage)
        labels = re.search(r"<div[^>]*data-campus-3d-labels[^>]*>", self.html).group(0)
        self.assertNotIn("aria-hidden", labels)
        for part in ("data-campus-3d-focus", 'class="campus-3d-hint"'):
            self.assertRegex(self.html, r"<[^>]*" + re.escape(part) + r"[^>]*aria-hidden=\"true\"")
        self.assertIn("renderer.domElement.setAttribute('aria-hidden', 'true')", self.scene)
        self.assertIn("el.setAttribute('aria-hidden', 'true');", self.scene)
        self.assertRegex(self.scene, r"label\.el\.removeAttribute\('aria-hidden'\);\s*label\.el\.setAttribute\('role', 'button'\);\s*label\.el\.tabIndex = 0;")
        toggle = re.search(r"<button\b[^>]*data-campus-view-toggle[^>]*>", self.html).group(0)
        self.assertIn('type="button"', toggle)
        self.assertIn('aria-pressed="false"', toggle)
        self.assertIn(" hidden", toggle)
        self.assertIn("webglSupported", self.scene)
        self.assertRegex(self.scene, r"\.catch\(\(\) => \{[\s\S]{0,300}toggle\.hidden = true")

    def test_ac_2_renderer_is_vendored_same_origin_and_allowlisted(self):
        vendored = ASSETS_DIR / "three.module.min.js"
        self.assertTrue(vendored.is_file())
        header = vendored.read_text(encoding="utf-8")[:200]
        self.assertIn("SPDX-License-Identifier: MIT", header)
        self.assertIn("'/dashboard-assets/three.module.min.js'", self.scene)
        self.assertNotRegex(self.scene, r"https?://")
        self.assertIn("/dashboard-assets/three.module.min.js", self.server.PUBLIC_FILE_PATHS)
        deploy = (BUILDER_DIR / "deploy_to_scripts.sh").read_text(encoding="utf-8")
        self.assertIn("three.module.min.js", deploy)
        rebuild = (BUILDER_DIR / "dashboard-rebuild.sh").read_text(encoding="utf-8")
        self.assertIn('"$PUBLISH_WT/dashboard-assets/three.module.min.js"', rebuild)

    def test_standalone_office_renders_atrium_on_desktop_and_phone(self):
        chrome = (shutil.which("google-chrome") or shutil.which("chromium")
                  or shutil.which("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
        if not chrome:
            self.skipTest("Chrome or Chromium is needed for the WebGL render test")

        document = self.server._department_campus_document()
        probe = Path(__file__).with_name("campus_atrium_probe.js").read_text(encoding="utf-8")
        page = document.replace("<head>", f"<head><script>{probe}</script>", 1)
        # Iframes give exact CSS viewport widths even where Chrome clamps windows to 500px.
        fixture = b"""<!doctype html><style>iframe {flex: none; border: 0}</style><body style="display:flex">
          <iframe width="1440" height="960" src="/department-campus.html"></iframe>
          <iframe width="390" height="844" src="/department-campus.html"></iframe>
        </body>"""
        routes = {
            "/": ("text/html", fixture),
            "/dashboard-assets/pixel-verse-campus-bg.webp": (
                "image/webp", (ASSETS_DIR / "pixel-verse-campus-bg.webp").read_bytes()),
            "/department-campus.html": ("text/html; charset=utf-8", page.encode()),
            "/dashboard-assets/three.module.min.js": (
                "text/javascript", (ASSETS_DIR / "three.module.min.js").read_bytes()),
            "/api/live-sessions": ("application/json", b'{"state":"ready","sessions":[]}'),
            "/api/manager/departments": ("application/json", b'{"departments":[]}'),
            "/favicon.ico": ("image/x-icon", b""),
        }

        class Fixture(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                path = urlsplit(self.path).path
                if path not in routes:
                    self.send_error(404)
                    return
                content_type, body = routes[path]
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.end_headers()
                self.wfile.write(body)

        with (tempfile.TemporaryDirectory() as profile,
              http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                run = subprocess.run([
                    chrome, "--headless", "--use-mock-keychain", "--no-first-run", "--disable-background-networking",
                    "--enable-unsafe-swiftshader", "--use-angle=swiftshader", "--force-prefers-reduced-motion",
                    f"--user-data-dir={profile}", "--window-size=1900,1024",
                    "--virtual-time-budget=5000", "--dump-dom", f"http://127.0.0.1:{server.server_port}/",
                ], text=True, capture_output=True, timeout=45, check=True)
            finally:
                server.shutdown()
                thread.join()

        for width, expected in [(1440, "wide"), (390, "stacked")]:
            with self.subTest(width=width):
                result = re.search(fr'<output id="result-{width}">(.*?)</output>', run.stdout, re.S)
                self.assertIsNotNone(result, run.stdout[-800:])
                self.assertEqual(result.group(1), expected)

    def test_rotation_keeps_live_workstations_in_view(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        rooms = _block(self.scene, "const ROOMS =", "Object.entries(ROOMS)")
        camera = _block(self.scene, "const camera = new THREE.PerspectiveCamera", "scene.add(new THREE.HemisphereLight")
        update = _block(self.scene, "function updateCamera()", "const projected =")
        script = """
import * as THREE from './three.module.min.js';
import assert from 'node:assert/strict';
const scene = {fog: new THREE.Fog(0xd3dfed, 46, 90)};
const labelsEl = {classList: {toggle() {}}}, stage = {}, motto = {}, portraitMotto = {};
let narrowStage, smallStage;
""" + rooms + camera + update + """
for (const room of Object.values(ROOMS)) {
    room.nearZ = room.z + room.d / 2;
    room.farZ = room.z - room.d / 2;
}
for (const [width, height] of [[280, 420], [390, 487], [320, 420], [1280, 720], [844, 520]]) {
    stage.clientWidth = width;
    stage.clientHeight = height;
    for (const angle of [-0.75, -0.36, 0, 0.36, 0.75]) {
        view.azimuth = angle;
        updateCamera();
        camera.updateMatrixWorld();
        assert.equal(portraitMotto.visible, width / height < 1.1);
        assert.notEqual(portraitMotto.visible, motto.visible);
        for (const room of Object.values(ROOMS)) {
            for (const side of [-1, 1]) {
                for (const z of [room.farZ + 2.7, room.nearZ - 0.7]) {
                    const point = new THREE.Vector3(room.x + side * room.w * 0.27, 1.2, z);
                    const depth = -point.clone().applyMatrix4(camera.matrixWorldInverse).z;
                    assert.ok(THREE.MathUtils.smoothstep(depth, scene.fog.near, scene.fog.far) < 0.1);
                    point.project(camera);
                    assert.ok(Math.abs(point.x) < 1 && Math.abs(point.y) < 1, JSON.stringify({room, angle, width}));
                }
            }
        }
    }
}
"""
        subprocess.run([node, "--input-type=module", "-e", script], cwd=ASSETS_DIR, check=True, timeout=15)

    def test_ac_3_scene_has_no_network_write_or_model_paths(self):
        for pattern in (
            r"\bfetch\s*\(",
            r"XMLHttpRequest",
            r"WebSocket",
            r"EventSource",
            r"sendBeacon",
            r"\bPOST\b",
            r"\bdispatch\w*\b",
            r"\bmodel\w*\b",
            r"innerHTML",
        ):
            with self.subTest(pattern=pattern):
                self.assertNotRegex(self.scene, pattern)
        self.assertIn("MutationObserver", self.scene)
        self.assertIn("[data-campus-live-agent]", self.scene)

    def test_ac_4_only_verified_new_journeys_walk(self):
        self.assertRegex(
            self.scene,
            r"campusMoving === 'true' && !reducedMotion\.matches",
        )
        self.assertRegex(self.scene, r"if \(changed && moving[^)]*\)\s*\{\s*startJourney")
        # The 2D campus only flags new active/testing journeys as moving.
        self.assertIn("const movingStatuses = ['active', 'testing'];", self.campus_script)

    def test_ac_5_handoff_visits_main_manager_and_done_is_placed(self):
        self.assertRegex(self.scene, r"roomPath\(actor\.room, 'hq'\)")
        self.assertIn("pause: MEETING_SECONDS, taskId", self.scene)
        self.assertIn("'github-station'", self.scene)

    def test_ac_6_routes_are_capped_at_three_tasks(self):
        self.assertIn("primaryByTask.size < 3", self.scene)
        # An existing task may still switch to a higher-precedence event.
        self.assertIn("current ? rank < current.rank : primaryByTask.size < 3", self.scene)

    def test_ac_7_idle_states_return_residents_home_without_routes(self):
        self.assertIn("placeActor(actor, actor.home, actor.homeFacing);", self.scene)
        self.assertIn("ожидает задач", self.scene)
        self.assertIn("if (state === 'loading') return;", self.scene)

    def test_ac_8_frames_render_on_demand_and_respect_reduced_motion(self):
        self.assertIn("matchMedia('(prefers-reduced-motion: reduce)')", self.scene)
        self.assertRegex(
            self.scene,
            r"if \(animating && active && !document\.hidden\) \{[\s\S]{0,120}requestAnimationFrame",
        )
        self.assertRegex(self.scene, r"if \(reducedMotion\.matches\) \{[\s\S]{0,200}placeActor")
        self.assertNotIn("setAnimationLoop", self.scene)
        self.assertNotIn("setInterval", self.scene)
        # The semantic 2D campus block keeps its zero-animation-frame contract.
        self.assertNotIn("requestAnimationFrame", self.campus_script)
        reduced = self.css[self.css.index(".campus-stage-3d,\n    .campus-stage-3d *"):]
        self.assertIn("animation: none", reduced[:200])
        self.assertIn("transition: none", reduced[:200])

    def test_ac_9_map_stays_focusable_and_focus_is_mirrored(self):
        rule = re.search(r"\.department-campus\.is-3d-view \.campus-map \{([^}]*)\}", self.css).group(1)
        self.assertIn("clip-path: inset(50%)", rule)
        self.assertNotIn("display: none", rule)
        self.assertNotIn("visibility: hidden", rule)
        self.assertIn("addEventListener('focusin'", self.scene)
        self.assertIn("data-campus-3d-focus", self.html)
        self.assertRegex(self.scene, r"target\.click\(\)")

    def test_ac_10_status_chips_pair_glyphs_with_canonical_text(self):
        for glyph in ("'▶'", "'◎'", "'✓'", "'✕'"):
            self.assertIn(glyph, self.scene)
        self.assertIn("describeStatus(status, statusText)", self.scene)

    def test_ac_11_view_preference_and_department_iframe(self):
        self.assertIn("command-center.campus.view", self.scene)
        self.assertRegex(self.scene, r"get\('view'\) === 'department'\) return;")

    def test_ac_12_live_agent_buttons_expose_only_public_fields(self):
        create = _block(
            self.campus_script, "function createCampusAgent", "function renderCampusTaskLanes"
        )
        fields = set(re.findall(r"button\.dataset\.(campus\w+) = ", create))
        self.assertEqual(
            fields,
            {
                "campusLiveAgent",
                "campusAgentTrigger",
                "campusAgentId",
                "campusDepartmentId",
                "campusTaskId",
                "campusStatus",
                "campusProject",
            },
        )
        self.assertNotRegex(create, r"dataset\.\w*(?:Summary|Issue|Evidence|Next)")

    def test_standalone_document_ships_both_blocks_once(self):
        document = self.server._department_campus_document()
        self.assertEqual(document.count(SCENE_START), 1)
        self.assertEqual(document.count("// ── Department Campus ──"), 1)
        self.assertEqual(document.count('id="department-campus"'), 1)
        self.assertLess(
            document.index("// ── Department Campus ──"), document.index(SCENE_START)
        )
        self.assertIn(".campus-stage-3d", document)


if __name__ == "__main__":
    unittest.main()
