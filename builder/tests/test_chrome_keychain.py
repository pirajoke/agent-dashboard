"""Headless Chrome must never open the user's macOS keychain during checks."""
import ast
import unittest
from pathlib import Path


class ChromeKeychainTests(unittest.TestCase):
    def test_headless_commands_use_disposable_profiles_and_mock_keychain(self):
        builder = Path(__file__).resolve().parents[1]
        paths = [builder / "verify_release.py", *sorted((builder / "tests").glob("test_*.py"))]
        for path in paths:
            source = path.read_text(encoding="utf-8")
            if "--headless" not in source:
                continue
            tree = ast.parse(source, filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, (ast.List, ast.Tuple)):
                    continue
                args = [arg.value for arg in node.elts if isinstance(arg, ast.Constant)
                        and isinstance(arg.value, str)]
                if not any(arg.split("=")[0] == "--headless" for arg in args):
                    continue
                with self.subTest(file=path.name, line=node.lineno):
                    self.assertIn("--use-mock-keychain", args)
                    self.assertIn("--user-data-dir=", ast.unparse(node))
