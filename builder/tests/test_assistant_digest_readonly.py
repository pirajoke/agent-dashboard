"""Ревью #367, P2: сводка «Спросить» только читает. Настоящие источники сервера в пустом временном HOME, без сети:
ни одной попытки записи (open на запись, sqlite не read-only, mkdir/rename/remove), и дерево HOME не меняется —
в том числе после опоздавших чтений. Самопроверка: старое чтение медиа через overview() ловится."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BUILDER = Path(__file__).resolve().parents[1]
PROBE = Path(__file__).resolve().with_name("digest_readonly_probe.py")


def run_probe(*flags: str) -> dict:
    with tempfile.TemporaryDirectory(prefix="cc-digest-home") as home:
        env = {"HOME": home, "PATH": "/usr/bin:/bin", "PYTHONPATH": str(BUILDER), "PYTHONDONTWRITEBYTECODE": "1",
               "LANG": "C.UTF-8"}
        done = subprocess.run([sys.executable, str(PROBE), *flags], env=env, cwd=home, capture_output=True, text=True,
                              timeout=120)
    if done.returncode != 0:
        raise AssertionError(f"probe failed ({done.returncode}): {done.stderr[-2000:]}")
    return json.loads(done.stdout.strip().splitlines()[-1])


class DigestIsReadOnly(unittest.TestCase):
    def test_empty_home(self):
        result = run_probe()
        self.assertEqual(result["events"], [])
        self.assertEqual(result["changed"], [])
        self.assertEqual(result["sections"], 15)

    def test_with_an_existing_media_database(self):
        result = run_probe("--with-media-db")
        self.assertEqual(result["events"], [])
        self.assertEqual(result["changed"], [])

    def test_the_guard_catches_a_writer(self):
        result = run_probe("--old-media-reader")
        self.assertTrue(result["events"], "the old media reader (overview) must be caught as a write")


if __name__ == "__main__":
    unittest.main()
