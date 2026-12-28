#!/usr/bin/env python3
"""List Russian UI text in Command Center that has no English yet (RU / EN switch, Max 2026-12-28).

The English lives in ``window.CC_I18N_EN`` inside ``mac-mini-dashboard/index.html`` (between the
``cc-i18n:start`` / ``cc-i18n:end`` markers). A line is shown in English only when every Russian word in it is
covered by a dictionary phrase, so new Russian strings without a translation simply stay Russian.

    python3 builder/i18n_missing.py          # prints the strings that still need English
    python3 builder/i18n_missing.py --count  # prints only the number
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

PAGE = Path(__file__).resolve().parent / "mac-mini-dashboard" / "index.html"
START, END = "<!-- cc-i18n:start -->", "<!-- cc-i18n:end -->"
ENGINE_START, ENGINE_END = "<!-- cc-i18n-engine:start -->", "<!-- cc-i18n-engine:end -->"
CYR = re.compile(r"[А-Яа-яЁё]")
STRINGS = re.compile(r"'((?:[^'\\\n]|\\.)*)'|\"((?:[^\"\\\n]|\\.)*)\"|`([^`]*)`|>([^<>]+)<")


def split_page(html: str) -> tuple[str, dict[str, str]]:
    """The page without the i18n blocks, and the English dictionary from the first one."""
    start, end = html.index(START), html.index(END)
    block = html[start:end]
    raw = block.split("window.CC_I18N_EN = ", 1)[1].split(";\n</script>", 1)[0]
    page = html[:start] + html[end + len(END):]
    engine_start, engine_end = page.index(ENGINE_START), page.index(ENGINE_END)
    return page[:engine_start] + page[engine_end + len(ENGINE_END):], json.loads(raw.replace("<\\/", "</"))


def variants(dictionary: dict[str, str]) -> list[str]:
    keys = set(dictionary)
    for key in dictionary:
        keys.add(key[:1].upper() + key[1:])
        keys.add(key[:1].lower() + key[1:])
    return sorted(keys, key=len, reverse=True)


def missing(html: str) -> list[str]:
    page, dictionary = split_page(html)
    covered = re.compile("(?<![А-Яа-яЁё])(?:" + "|".join(map(re.escape, variants(dictionary))) + ")(?![А-Яа-яЁё])")
    found = set()
    for line in page.split("\n"):
        stripped = line.strip()
        if stripped.startswith(("//", "/*", "*", "<!--")):
            continue
        line = re.sub(r"\s//\s.*$", "", line)
        for match in STRINGS.finditer(line):
            text = next(group for group in match.groups() if group is not None)
            for piece in re.split(r"\$\{[^}]*\}|<[^>]*>", text):
                piece = " ".join(piece.replace("&#32;", " ").split()).strip(" '\"`+:?()[],;")
                piece = re.sub(r"^[.,·—–\-:;!]+\s*", "", piece).strip()
                if CYR.search(piece) and CYR.search(covered.sub("", piece)):
                    found.add(piece)
    return sorted(found)


def main(argv: list[str]) -> int:
    left = missing(PAGE.read_text(encoding="utf-8"))
    if "--count" in argv:
        print(len(left))
    else:
        print("\n".join(left) if left else "Everything has English.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
