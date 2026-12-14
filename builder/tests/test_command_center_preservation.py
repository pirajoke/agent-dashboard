"""Frozen guards for the approved existing computer panels and telemetry."""
from hashlib import sha256
from pathlib import Path
import re
import unittest

HTML = Path(__file__).resolve().parents[1] / "mac-mini-dashboard" / "index.html"


def machine_panel(source, identity):
    start = source.index(f'<div id="{identity}"')
    depth = 0
    for token in re.finditer(r'<div\b[^>]*>|</div\s*>', source[start:]):
        depth += -1 if token.group().startswith('</') else 1
        if depth == 0:
            return source[start:start + token.end()]
    raise AssertionError("unclosed computer panel")


class ExistingMachinePreservationTests(unittest.TestCase):
    def test_original_machine_panels_are_preserved_verbatim(self):
        # Baseline: the owner-approved repository revision 8530103; the Mac mini services card
        # changed 2026-10-20 on Mark's word (grouped list, archive), the gauges did not. Re-baselined
        # 2026-10-24 on Mark's «го» to the rebuild plan: no metadata, gauges moved behind «i», Russian labels.
        # 2026-10-26 on Mark's ask to watch memory and disk: a plain «ок / перегружена» row under each header.
        # 2026-10-26 on Mark's «дочистить Технику»: «MacBook Pro» instead of the host name, Russian labels.
        # 2026-10-28 on Mark's «унифицированный дизайн»: «Обновить» is the same outlined button as elsewhere.
        # 2026-11-02 on Mark's «визуализируй это в технике когда я нажимаю на мак про»: MacBook Pro gets
        # «Уход и защита» (watchdog, daily check, weekly restart, firewall, updates); «Обновить» reloads it too.
        # 2026-11-06 on Mark's «по логике расположены»: the care rows sit in groups «Сейчас», «Защита», «Обслуживание».
        # 2026-11-08 on Mark's «температуру компьютера в технике … чтобы мог трекать»: Mac mini and
        # MacBook Pro get «Температура» (now, 24 h chart, peak per day for the week).
        # 2026-11-18 on Mark's «сделай переключатель для qwen в команд центре»: MacBook Pro gets the Qwen switch.
        # 2026-11-23 on Max's «закрой последнюю» to the offered tile: Mac mini gets «Здоровье каркаса».
        # 2026-12-03 on Max's «го» to «видеть, где что исполняется»: Mac mini gets «Где сейчас работа».
        expected = {
            "section-mac-mini": "ffa9fd0c3424ac793f3d504f1da160bc5ec58cf41f0d98a9f50440e33fb7deb8",
            "section-air": "744a4d48469d44a53f2b354be488131d4298312b8ade8e681c9861e2cb8ecef3",
            "section-pro": "4af065ee4834c283b1456d16a2c616e4af6ce94026362218d74a01425f0b2e54",
        }
        source = HTML.read_text()
        for identity, digest in expected.items():
            with self.subTest(machine=identity):
                self.assertEqual(sha256(machine_panel(source, identity).encode()).hexdigest(), digest)

    def test_existing_machine_renderers_refresh_and_service_controls_are_unchanged(self):
        # Re-baselined 2026-10-20 with Mark's word for the grouped service list, and 2026-10-24 on his
        # «го» to the rebuild plan (list only, no counters, Russian status words), and 2026-10-26 on his
        # ask to watch memory and disk (longer laptop timeout, «мало памяти» status, memory/disk/load words,
        # grace period so a slow laptop does not flash «Нет связи»), and the values on those tiles, and on
        # «дочистить Технику»: plain machine names, words instead of counters, services switched off on purpose.
        # 2026-10-28 on Mark's «унифицированный дизайн»: every service described in Russian.
        # 2026-11-02 on Mark's «визуализируй это в технике когда я нажимаю на мак про»: MacBook Pro care block.
        # 2026-11-08 on Mark's «температуру компьютера в технике»: the temperature block for Mac mini and MacBook Pro.
        # 2026-11-10 on the Docker Guardian task: scheduled jobs between clean runs read «Ждёт запуска», not an error.
        # 2026-11-17 on Mark's «там же есть нагрузка, видеочип, память … это не работает»: GPU tile and wired/compressed memory.
        # 2026-11-18 on Mark's «сделай переключатель для qwen в команд центре»: the Qwen switch on the MacBook Pro.
        # 2026-11-23 on Max's «закрой последнюю» to the offered tile: «Здоровье каркаса» renderer, loaded with Mac mini.
        # 2026-11-25 on Max's «убери только мусор»: the unreachable «Service Logs» page and its loaders are gone.
        # 2026-11-25 on Max's «добавь уборщика в command center»: the desktop janitor group in the MacBook Pro care block.
        # 2026-12-03 on Max's «го» to «видеть, где что исполняется»: «Где сейчас работа» renderer, loaded with Mac mini.
        # 2026-12-03 on Max's «чтобы агент решал в моменте и я видел в команд центре решения и историю»:
        # the «CPU-сторож: решения» group in the MacBook Pro care block.
        # 2026-12-11: load-driven Mac mini queue pauses and early MacBook Pro warnings.
        # 2026-12-14: show Offrys CI admission and wait time alongside the Mac mini queue.
        source = HTML.read_text()
        start = source.index('// ─── Shared: render service table')
        end = source.index('// ─── AI Island')
        self.assertEqual(sha256(source[start:end].encode()).hexdigest(),
                         "577cb098fc86eb938f99589f9eaf874d47f148a86710a4389cfe6fa4fc235e44")


if __name__ == "__main__":
    unittest.main()
