"""Exercise the publisher entry point on the system Python used by the Mac mini."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest


class MediaDirectPublishMacOSRuntimeTests(unittest.TestCase):
    def test_preview_starts_on_system_python_39(self):
        python = Path("/usr/bin/python3")
        if not python.is_file():
            self.skipTest("macOS system Python is unavailable")
        version = subprocess.run([str(python), "--version"], capture_output=True, text=True, timeout=10)
        if version.returncode != 0 or not (version.stdout + version.stderr).startswith("Python 3.9."):
            self.skipTest("macOS system Python is not 3.9")

        script = Path(__file__).resolve().parents[1] / "media_direct_publish.py"
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "preview.json"
            manifest.write_text(json.dumps({
                "id": "macos-runtime-preview",
                "platform": "instagram",
                "account": "art_euphoria_club",
            }), encoding="utf-8")
            result = subprocess.run(
                [str(python), str(script), str(manifest)], env={"HOME": directory},
                capture_output=True, text=True, timeout=10,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        preview = json.loads(result.stdout)
        self.assertEqual(preview["status"], "preview")
        self.assertEqual(preview["account"], "art_euphoria_club")
        self.assertFalse(preview["provider_configured"])
