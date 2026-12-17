"""Check actual Chrome arguments, including on CI machines without Chrome."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_department_campus_3d as campus
import test_jarvis_voice as voice
from test_verify_release import VERIFY


class LaunchCaptured(Exception):
    pass


class ChromeKeychainTests(unittest.TestCase):
    def check_launch(self, launch):
        with tempfile.TemporaryDirectory() as root:
            with patch.object(tempfile, "tempdir", root), \
                 patch("subprocess.run", side_effect=LaunchCaptured) as run, \
                 self.assertRaises(LaunchCaptured):
                launch()
            run.assert_called_once()
            self.check_args(run.call_args.args[0], root)
            self.assertEqual(list(Path(root).iterdir()), [])

    def check_args(self, args, root):
        self.assertIn("--use-mock-keychain", args)
        profiles = [Path(arg.split("=", 1)[1]) for arg in args if arg.startswith("--user-data-dir=")]
        self.assertEqual(len(profiles), 1)
        self.assertIn(Path(root).resolve(), profiles[0].resolve().parents)

    def test_voice(self):
        with patch.object(voice, "_chrome", return_value="chrome"):
            for case in (voice.OrangeAudioButtonTests, voice.ChatsPageBrowserTests):
                with self.subTest(case=case.__name__):
                    self.check_launch(lambda: case().render(1200))

    def test_campus(self):
        case = campus.CampusThreeDimensionalSceneTests()
        with patch.object(case, "server", create=True) as server, \
             patch.object(campus.shutil, "which", return_value="chrome"):
            server._department_campus_document.return_value = "<head></head>"
            self.check_launch(case.test_standalone_office_renders_atrium_on_desktop_and_phone)

    def test_release(self):
        with tempfile.TemporaryDirectory() as root, patch.object(tempfile, "tempdir", root), \
             patch.object(VERIFY.subprocess, "Popen") as start:
            chrome = VERIFY.Chrome("chrome")
            try:
                start.assert_called_once()
                self.check_args(start.call_args.args[0], root)
                self.assertTrue(Path(chrome.profile).is_dir())
            finally:
                with patch.object(chrome, "send"):
                    chrome.close()
            self.assertFalse(Path(chrome.profile).exists())
