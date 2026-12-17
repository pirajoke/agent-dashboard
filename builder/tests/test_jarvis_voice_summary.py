"""HQ#811 (Макс 17.12): «Джарвис, выключись» без ложных срабатываний, резюме разговора на экране и в Telegram."""
from __future__ import annotations

import importlib.util
import io
import json
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from dashboard_builder import jarvis_voice_history as H
from dashboard_builder import jarvis_voice_summary as S
from dashboard_builder.jarvis_voice_page import PAGE

BUILDER = Path(__file__).resolve().parents[1]
T0 = time.mktime((2026, 12, 17, 8, 15, 0, 0, 0, -1)) * 1000


def local(fmt, ms=T0):  # другие тесты меняют часовой пояс процесса: ожидания считаем в текущем
    return time.strftime(fmt, time.localtime(ms / 1000))


def talk():
    return [{"who": "you", "text": "Поставь агенту задачу починить резюме голосового Jarvis в командном центре", "at": T0},
            {"who": "voice", "text": "Хорошо, передаю Jarvis.", "at": T0 + 3000},
            {"who": "jarvis", "text": "Поставил задачу агенту, это #811. Нужно твоё решение по времени отправки.", "at": T0 + 9000},
            {"who": "you", "text": "Джарвис, выключись", "at": T0 + 60000}]


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "HQ/corp-crm/raw").mkdir(parents=True)
        self.patches = [patch.object(H, "ROOT", root / "conv"), patch.object(H, "CRM_DIR", root / "HQ/corp-crm/raw/jarvis-voice"),
                        patch.object(H, "ENDED_HOOK", None)]
        for p in self.patches:
            p.start()
        self.sent = []

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def sender(self, text, name, md):
        self.sent.append((text, name, md))
        return {"text": True, "file": True}

    def summaries(self, runner=None):
        return S.Summaries(runner, self.sender, settle_s=0, spawn=lambda work: work())


class StopPhraseTests(unittest.TestCase):
    def classify(self, phrases):
        if not shutil.which("node"):
            self.skipTest("node not installed")
        js = PAGE.decode().split("<script>\n", 2)[-1]
        consts = "\n".join(js.split(f"const {name} = ", 1)[1].split(";\n", 1)[0].join([f"const {name} = ", ";"])
                           for name in ("STOP_ONLY", "STOP_END", "NOT_STOP"))
        is_stop = "const isStop = " + js.split("const isStop = ", 1)[1].split("};\n", 1)[0] + "};"
        code = f"{consts}\n{is_stop}\nconsole.log(JSON.stringify({json.dumps(phrases, ensure_ascii=False)}.map(isStop)))"
        r = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_commands_end_the_talk(self):
        said = ["Джарвис, выключись", "Джарвис, выключись.", "выключись", "заверши сессию", "Джарвис, заверши сессию",
                "Заверши разговор, Джарвис", "Спасибо за работу, выключайся.", "стоп", "Хватит, Джарвис", "конец связи",
                "ну всё, заверши сессию", "Джарвис, выключись, пожалуйста", "заверши сессию, пожалуйста"]
        self.assertEqual(self.classify(said), [True] * len(said))

    def test_questions_and_other_talk_do_not(self):
        said = ["как тебя выключить", "Как тебя выключить?", "Джарвис, как тебя выключить", "а как завершить сессию",
                "а если я скажу выключись, что будет", "не выключайся", "Джарвис, не выключайся", "что значит заверши сессию?",
                "можно тебя выключить голосом", "чтобы закончить разговор, что сказать", "выключи свет в комнате",
                "стоп-лист покажи", "передай команде большое спасибо за их хорошую работу и спасибо за работу",
                "how do I turn you off?"]
        self.assertEqual(self.classify(said), [False] * len(said))


class SummaryTextTests(unittest.TestCase):
    def test_substance(self):
        self.assertTrue(S.has_substance(talk()))
        self.assertFalse(S.has_substance([{"who": "you", "text": "привет"}, {"who": "voice", "text": "Привет!"},
                                          {"who": "you", "text": "Джарвис, выключись"}]))
        self.assertFalse(S.has_substance([{"who": "you", "text": "Поставь агенту задачу починить резюме голосового Jarvis"}]))
        self.assertFalse(S.has_substance([]))

    def test_short_request_at_the_end_still_counts(self):
        """Ревью #388 (Codex): конец кнопкой — последняя короткая просьба не фраза выключения и считается."""
        turns = [{"who": "you", "text": "Расскажи как сейчас идёт проект"}, {"who": "voice", "text": "Идёт по плану."},
                 {"who": "you", "text": "Отправь мне подробный отчёт завтра"}, {"who": "voice", "text": "Хорошо."}]
        self.assertTrue(S.has_substance(turns))

    def test_parse_answer(self):
        got = S.parse_answer('Вот: {"topic": "Резюме голоса", "talked": ["резюме", 5, ""], "done": ["Задача #811 агенту"], '
                             '"waiting": ["выбрать время"]} конец')
        self.assertEqual(got, {"topic": "Резюме голоса", "talked": ["резюме"], "done": ["Задача #811 агенту"],
                               "waiting": ["выбрать время"], "by": "model"})
        for junk in ("нет json", "{oops", "[1,2]", '{"topic": "", "talked": []}'):
            self.assertIsNone(S.parse_answer(junk), junk)
        path = S.parse_answer('{"topic": "x", "done": ["правил ~/scripts/a.py"]}')
        self.assertNotIn("~/", path["done"][0])

    def test_fallback_keeps_task_numbers_and_asks(self):
        conv = {"title": "Поставь агенту задачу", "turns": talk()}
        f = S.fallback(conv)
        self.assertEqual(f["done"], ["Поставил задачу агенту, это #811."])
        self.assertEqual(f["waiting"], ["Нужно твоё решение по времени отправки."])
        self.assertTrue(f["talked"][0].startswith("Поставь агенту"))

    def test_fallback_wait_beats_task_number(self):
        """Ревью #388 (Codex P1): «нужно твоё решение по #811» — ждёт Макса, а не «сделано»; номер — не доказательство."""
        conv = {"title": "x", "turns": [{"who": "jarvis", "text": "Нужно твоё решение по задаче #811. Задача #812 в работе."}]}
        f = S.fallback(conv)
        self.assertEqual(f["waiting"], ["Нужно твоё решение по задаче #811."])
        self.assertEqual(f["done"], [])

    def test_telegram_text_markdown_and_file_name(self):
        conv = {"title": "t", "started": T0 / 1000, "updated": T0 / 1000 + 300, "turns": talk()}
        s = {"topic": "Резюме голоса", "talked": ["резюме"], "done": ["Задача #811"], "waiting": []}
        text = S.telegram_text(conv, s)
        self.assertTrue(text.startswith(f"🎙 Jarvis голосом · {local('%d.%m, %H:%M')} · 5 мин"), text[:60])
        for part in ("**Резюме голоса**", "🗣 **О чём говорили**", "• Задача #811", "⏳ **Ждёт тебя**", "• ничего, всё закрыто"):
            self.assertIn(part, text)
        self.assertEqual(S.file_name(conv), local("%Y-%m-%d %H-%M") + " — Jarvis голос.md")
        md = S.markdown(conv, s)
        self.assertIn("## Расшифровка", md)
        self.assertIn(f"**Макс** {local('%H:%M:%S')}: Поставь агенту", md)
        self.assertIn(f"**Jarvis** {local('%H:%M:%S', T0 + 9000)}: Поставил задачу агенту, это #811.", md)


class SummaryFlowTests(Fixture):
    def test_end_makes_summary_and_one_telegram(self):
        calls = []
        runner = lambda system, prompt, model: calls.append(prompt) or json.dumps(
            {"topic": "Резюме голоса", "talked": ["резюме Jarvis"], "done": ["Задача агенту #811"], "waiting": ["время"]})
        sm = self.summaries(runner)
        with patch.object(H, "ENDED_HOOK", sm.start):
            H.save("v811aaa", talk()[:3])
            self.assertEqual(self.sent, [])  # ещё идёт — ничего
            H.save("v811aaa", talk()[3:], start=3, ended=True)
            H.save("v811aaa", [], start=4, ended=True)  # повторный «ended» (pagehide) второй отправки не даёт
        self.assertEqual(len(calls), 1)
        self.assertIn("Макс: Джарвис, выключись", calls[0])
        self.assertEqual(len(self.sent), 1)
        text, name, md = self.sent[0]
        self.assertIn("Задача агенту #811", text)
        self.assertEqual(name, local("%Y-%m-%d %H-%M") + " — Jarvis голос.md")
        self.assertIn("Нужно твоё решение", md)
        view = sm.view("v811aaa")
        self.assertEqual(view["summary"]["state"], "ready")
        self.assertEqual(view["summary"]["done"], ["Задача агенту #811"])
        self.assertTrue(view["telegram"])
        self.assertEqual(len(H.get("v811aaa")["turns"]), 4)  # резюме не стёрло реплики
        self.assertFalse(sm.start("v811aaa"))

    def test_short_talk_is_skipped_without_telegram(self):
        sm = self.summaries(lambda *a: self.fail("model must not run"))
        H.save("v811bbb", [{"who": "you", "text": "привет", "at": T0}, {"who": "voice", "text": "Привет!", "at": T0},
                           {"who": "you", "text": "выключись", "at": T0}], ended=True)
        self.assertTrue(sm.start("v811bbb"))
        self.assertEqual(sm.view("v811bbb")["summary"]["state"], "skipped")
        self.assertEqual(self.sent, [])

    def test_model_failure_falls_back_to_rules(self):
        def boom(*a):
            raise RuntimeError("claude_limit")
        sm = self.summaries(boom)
        H.save("v811ccc", talk(), ended=True)
        sm.start("v811ccc")
        s = sm.view("v811ccc")["summary"]
        self.assertEqual((s["state"], s["by"]), ("ready", "rules"))
        self.assertIn("#811", s["done"][0])
        self.assertEqual(len(self.sent), 1)

    def test_not_ended_and_unknown(self):
        sm = self.summaries()
        H.save("v811ddd", talk())
        self.assertFalse(sm.start("v811ddd"))
        self.assertFalse(sm.start("nope-nope"))
        self.assertIsNone(sm.view("../etc"))
        self.assertEqual(sm.view("v811ddd")["summary"]["state"], "waiting")

    def test_telegram_switch_off(self):
        sm = self.summaries()
        H.save("v811eee", talk(), ended=True)
        with patch.dict("os.environ", {"JARVIS_VOICE_SUMMARY_TELEGRAM": "0"}):
            sm.start("v811eee")
        self.assertEqual(sm.view("v811eee")["summary"]["state"], "ready")
        self.assertEqual(self.sent, [])

    def test_tab_closed_talk_gets_summary_too(self):
        sm = self.summaries()
        now = time.time()
        H.save("v811fff", talk(), now=now - 2 * H.STALE_S)
        with patch.object(H, "ENDED_HOOK", sm.start):
            H.listing(now=now)
        self.assertEqual(sm.view("v811fff")["summary"]["state"], "ready")
        self.assertEqual(len(self.sent), 1)

    def test_restart_during_thinking_is_recovered(self):
        """Ревью #388: рестарт сервера (автодеплой) посреди «думаю» — резюме и Telegram всё равно доходят."""
        H.save("v811hhh", talk(), ended=True)
        H.update("v811hhh", {"summary": {"state": "thinking", "at": time.time() - 30}})
        sm = self.summaries()
        self.assertFalse(sm.start("v811hhh"))  # свежий «думаю» обычный вызов не трогает
        self.assertEqual(sm.recover(), ["v811hhh"])  # а новый процесс знает, что прошлый поток умер
        self.assertEqual(sm.view("v811hhh")["summary"]["state"], "ready")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(sm.recover(), [])

    def test_stale_thinking_restarts_on_view(self):
        H.save("v811iii", talk(), ended=True)
        H.update("v811iii", {"summary": {"state": "thinking", "at": time.time() - S.STALE_THINKING_S - 5}})
        sm = self.summaries()
        self.assertEqual(sm.view("v811iii")["summary"]["state"], "ready")
        self.assertEqual(len(self.sent), 1)

    def test_real_sender_never_sends_from_tests(self):
        self.assertEqual(S.route_sender("x", "a.md", "y")["error"], "test_run")


class SummaryRouteTests(Fixture):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("dashboard_jarvis_voice_summary_test", BUILDER / "dashboard-server-m4.py")
        cls.server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.server)
        cls.hook_after_load = H.ENDED_HOOK

    def call(self, path, token="fixture-owner"):
        server = self.server
        handler = server.Handler.__new__(server.Handler)
        handler.path, handler.command = path, "GET"
        handler.headers = {"Host": "localhost:9999", "Content-Length": "0"}
        if token:
            handler.headers["X-Dashboard-Run-Token"] = token
        handler.rfile = io.BytesIO(b"")
        out = {}
        handler._json_response = lambda status, payload: out.update(status=status, payload=payload)
        with (patch.object(server, "_dashboard_run_token", return_value="fixture-owner"),
              patch.object(server.Handler, "_cloudflare_access_owner", return_value=False),
              patch.object(server.local_owner, "is_owner_window", return_value=False)):
            handler.do_GET()
        return out

    def test_server_does_not_hook_summaries_in_tests(self):
        self.assertIsNone(self.hook_after_load)

    def test_summary_route_owner_only(self):
        H.save("v811ggg", talk(), ended=True)
        self.assertEqual(self.call("/api/jarvis-voice/summary?id=v811ggg", token=None)["status"], 401)
        self.assertEqual(self.call("/api/jarvis-voice/summary?id=v811ggg", token="wrong")["status"], 401)
        out = self.call("/api/jarvis-voice/summary?id=v811ggg")
        self.assertEqual(out["status"], 200)
        self.assertEqual(out["payload"]["id"], "v811ggg")
        self.assertEqual(self.call("/api/jarvis-voice/summary?id=../x")["status"], 404)


class PageSummaryTests(unittest.TestCase):
    def test_summary_view_wiring(self):
        page = PAGE.decode()
        for needle in ('id="v-sum"', "/api/jarvis-voice/summary?id=", "showSummary(convId)", "🗣 О чём говорили",
                       "✅ Что сделано", "⏳ Ждёт тебя", "«Джарвис, выключись»"):
            self.assertIn(needle, page)
        self.assertNotIn("setTimeout(() => toParent({ type: 'jarvis-dock-minimize' }), 1200)", page)  # фраза больше не прячет резюме
        self.assertNotIn("byPhrase", page)
        self.assertIn("finished = false; view('talk'); start();", page)  # новый разговор уводит с экрана резюме


if __name__ == "__main__":
    unittest.main()
