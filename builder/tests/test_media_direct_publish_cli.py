import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import media_direct_publish as cli


class MediaDirectPublishCliTests(unittest.TestCase):
    def setUp(self):
        previous_umask = os.umask(0o077)
        os.umask(previous_umask)
        self.addCleanup(os.umask, previous_umask)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.file = Path(directory.name) / "manifest.json"
        self.manifest = {
            "id": "test-instagram",
            "platform": "instagram",
            "account": "example",
        }

    def call_cli(self, *args):
        self.file.write_text(json.dumps(self.manifest), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main([str(self.file), *args])
        return code, out.getvalue(), err.getvalue()

    @patch.object(cli, "api_request")
    def test_preview_does_not_contact_provider_or_print_token(self, request):
        with patch.dict(os.environ, {"MEDIA_INSTAGRAM_ACCESS_TOKEN": "fake-secret-for-test"}):
            code, out, err = self.call_cli()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["status"], "preview")
        self.assertTrue(json.loads(out)["provider_configured"])
        self.assertNotIn("fake-secret-for-test", out + err)
        request.assert_not_called()

    @patch.object(cli, "api_request")
    def test_future_and_unconfigured_jobs_make_no_provider_request(self, request):
        future = datetime.now(timezone.utc) + timedelta(days=1)
        self.manifest["publish_at"] = future.isoformat()
        with patch.dict(os.environ, {"MEDIA_INSTAGRAM_ACCESS_TOKEN": ""}):
            code, out, _ = self.call_cli("--execute")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["status"], "not_due")
            del self.manifest["publish_at"]
            code, _, err = self.call_cli("--execute")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(err)["reason"], "missing_configuration:MEDIA_INSTAGRAM_ACCESS_TOKEN")
        request.assert_not_called()
