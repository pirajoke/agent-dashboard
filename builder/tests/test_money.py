"""«Деньги» (Max 2026-12-03): подписки из почты и траты из SMS банков — owner only, read only."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import unittest
from pathlib import Path

from dashboard_builder import money

BUILDER = Path(__file__).resolve().parents[1]
PAGE = (BUILDER / "mac-mini-dashboard" / "index.html").read_text()


class OverviewTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp())

    def test_empty_files_give_ready_and_empty(self):
        data = money.overview(self.base)
        self.assertEqual(data["state"], "ready")
        self.assertEqual(data["subscriptions"]["services"], [])
        self.assertEqual(data["spend"]["access"], "never")

    def test_reads_and_sanitizes(self):
        (self.base / "subscriptions-mail.json").write_text(json.dumps({
            "updated_at": "2026-12-03T16:00:00+01:00",
            "services": [
                {"service": "Krisp", "status": "active", "cycle": "monthly", "amount": 8, "currency": "usd",
                 "monthly": 8, "last_paid": "2026-11-05", "next_on": "2026-12-05", "price_changed": False,
                 "mail_id": "secret-id", "last_event": {"subject": "Your receipt"}},
                {"service": "Bad", "status": "hacked"},
            ],
            "alerts": [{"service": "Krisp", "kind": "renewal", "date": "2026-12-05", "text": "продление"},
                       {"service": "X", "kind": "<script>"}],
            "monthly_totals": {"USD": 8, "<b>": 1},
        }))
        (self.base / "spend-sms.json").write_text(json.dumps({
            "access": "ok", "today": {"RUB": 1450}, "week": {"RUB": 1450}, "month": {"RUB": 1450},
            "as_of": "2026-12-03", "year": {"RUB": 18123.123, "eur": -5.5, "ZZZ": 1e400, "<b>": 1},
            "top_month": [{"merchant": "PYATEROCHKA", "currency": "RUB", "amount": 450}],
            "recent": [{"date": "2026-12-03", "time": "14:35", "kind": "purchase", "amount": 450, "currency": "RUB",
                        "merchant": "PYATEROCHKA", "card": "1234", "bank": "Сбербанк", "balance": 9000, "source": "evil"}],
            "daily": {"RUB": [["2026-12-02", 0], ["2026-12-03", 450], ["bad", 1], ["2026-12-04"]], "<x>": [["2026-12-03", 1]]},
            "month_categories": {"RUB": [{"label": "🍽 Еда", "amount": 450}, {"label": "минус", "amount": -1}], "bad": [1]},
            "month_split": {"RUB": [{"label": "PYATEROCHKA", "amount": 450}, {"label": "x", "amount": "NaN"},
                                    {"label": "минус", "amount": -10}]},
            "prev_month_same_days": {"RUB": 300},
        }))
        data = money.overview(self.base)
        subs = data["subscriptions"]
        self.assertEqual([s["service"] for s in subs["services"]], ["Krisp"])
        self.assertNotIn("mail_id", subs["services"][0])
        self.assertEqual(subs["services"][0]["currency"], "USD")
        self.assertEqual([a["kind"] for a in subs["alerts"]], ["renewal"])
        self.assertEqual(subs["monthly_totals"], {"USD": 8.0})
        op = data["spend"]["recent"][0]
        self.assertNotIn("card", op)  # номер карты в Command Center не уходит
        self.assertNotIn("balance", op)
        self.assertEqual((op["merchant"], op["amount"], op["bank"]), ("PYATEROCHKA", 450.0, "Сбербанк"))
        self.assertEqual(data["spend"]["access"], "ok")
        self.assertEqual(data["spend"]["as_of"], "2026-12-03")
        self.assertEqual(data["spend"]["year"], {"RUB": 18123.12, "EUR": -5.5})
        self.assertEqual(op["source"], "sms")  # неизвестный источник — «sms»
        self.assertEqual(data["spend"]["daily"], {"RUB": [["2026-12-02", 0.0], ["2026-12-03", 450.0]]})
        self.assertEqual(data["spend"]["month_split"], {"RUB": [{"label": "PYATEROCHKA", "amount": 450.0}]})
        self.assertEqual(data["spend"]["prev_month_same_days"], {"RUB": 300.0})
        self.assertEqual(data["spend"]["month_categories"], {"RUB": [{"label": "🍽 Еда", "amount": 450.0}]})
        self.assertEqual(op["category"], "")

    def test_broken_store_gives_empty_not_crash(self):
        (self.base / "subscriptions-mail.json").write_text(json.dumps({
            "services": {"oops": 1}, "alerts": [{"kind": ["x"]}], "monthly_totals": {"EUR": 1e400}}))
        (self.base / "spend-sms.json").write_text(
            '{"recent": {"a": 1}, "top_month": "x", "access": ["ok"], "today": {"RUB": NaN}, "month": {"EUR": Infinity}}')
        data = money.overview(self.base)
        self.assertEqual(data["subscriptions"]["services"], [])
        self.assertEqual(data["subscriptions"]["alerts"], [])
        self.assertEqual(data["spend"]["access"], "never")
        self.assertEqual((data["spend"]["today"], data["spend"]["month"]), ({}, {}))
        self.assertIsNone(data["spend"]["as_of"])
        self.assertIsNone(data["spend"]["year"])
        json.dumps(data, allow_nan=False)  # ответ — валидный JSON для браузера

    def test_recent_capped_uses_source_length_before_sanitizing(self):
        path = self.base / "spend-sms.json"
        valid = {"kind": "purchase", "amount": 2.5, "currency": "EUR"}
        path.write_text(json.dumps({"recent": [valid] * (money.MAX_RECENT - 1)}))
        self.assertFalse(money.spend(self.base)["recent_capped"])
        path.write_text(json.dumps({"recent": [valid] * (money.MAX_RECENT - 1) + [{"kind": "bad"}]}))
        spend = money.spend(self.base)
        self.assertTrue(spend["recent_capped"])
        self.assertEqual(len(spend["recent"]), money.MAX_RECENT - 1)

    def test_new_spend_fields_are_absent_safe(self):
        (self.base / "spend-sms.json").write_text(json.dumps({"recent": [{"kind": "transfer", "amount": 5}]}))
        spend = money.spend(self.base)
        self.assertEqual((spend["period_start"], spend["period_ops"], spend["period_ops_capped"]), (None, None, False))
        self.assertEqual((spend["internal_totals"], spend["sources"]), ({}, {}))
        self.assertIs(spend["recent"][0]["internal"], False)

    def test_own_transfers_period_ops_and_sources_sanitized(self):
        own = {"date": "2026-12-15", "time": "10:00", "kind": "transfer", "amount": 7600, "currency": "rub",
               "merchant": "Т-Банк → Сбер", "internal": True, "card": "1234", "balance": 1, "text": "SMS"}
        (self.base / "spend-sms.json").write_text(json.dumps({
            "recent": [own, dict(own, internal="yes"), dict(own, internal=1)],
            "period_start": "2026-12-01",
            "period_ops": [own] * 3 + [{"kind": "bad", "amount": 1}, {"kind": "purchase", "amount": "NaN"}, "x"],
            "period_ops_capped": "true",
            "internal_totals": {"today": {"RUB": 7600, "<b>": 1}, "week": {"RUB": -5}, "month": {"RUB": 1e400},
                                "year": "x", "decade": {"RUB": 1}},
            "sources": {
                "sms": {"state": "ok", "checked_at": "2026-12-15T18:42:00+01:00", "last_op": "2026-12-15T18:40"},
                "applepay": {"state": "stale", "checked_at": "вчера", "last_op": "2026-12-15T25:61"},
                "bank": {"state": "no_access", "checked_at": None, "last_op": "2026-12-14"},
                "mail": {"state": "broken"}, "telegram": {"state": "ok"}, "evil": "x",
            },
        }))
        spend = money.spend(self.base)
        self.assertEqual([o["internal"] for o in spend["recent"]], [True, False, False])  # только настоящий true
        op = spend["period_ops"][0]
        self.assertNotIn("card", op)
        self.assertNotIn("balance", op)
        self.assertNotIn("text", op)
        self.assertEqual((op["currency"], op["internal"]), ("RUB", True))
        self.assertEqual(len(spend["period_ops"]), 3)
        self.assertEqual(spend["period_start"], "2026-12-01")
        self.assertFalse(spend["period_ops_capped"])  # строка «true» не считается
        self.assertEqual(spend["internal_totals"], {"today": {"RUB": 7600.0}})
        self.assertEqual(spend["sources"], {
            "sms": {"state": "ok", "checked_at": "2026-12-15T18:42:00+01:00", "last_op": "2026-12-15T18:40"},
            "applepay": {"state": "stale", "checked_at": None, "last_op": None},
            "bank": {"state": "no_access", "checked_at": None, "last_op": "2026-12-14"},
        })
        json.dumps(spend, allow_nan=False)

    def test_fx_absent_or_broken_hides_switch(self):
        path = self.base / "spend-sms.json"
        path.write_text(json.dumps({"recent": []}))
        spend = money.spend(self.base)
        self.assertEqual((spend["fx"], spend["totals_fx"], spend["internal_totals_fx"]), (None, {}, {}))
        for broken in ("x", [], {"rates": []}, {"rates": {}}, {"rates": {"2026-02-31": {"EUR": 98}, "вчера": {"EUR": 1}}},
                       {"rates": {"2026-12-15": {"EUR": -1, "USD": 0, "GBP": "98", "KZT": float("inf"), "RUB": 1}}}):
            path.write_text(json.dumps({"fx": broken, "totals_fx": "x", "internal_totals_fx": [1]}))
            spend = money.spend(self.base)
            self.assertEqual((spend["fx"], spend["totals_fx"], spend["internal_totals_fx"]), (None, {}, {}), broken)

    def test_fx_rates_and_totals_sanitized(self):
        rates = {f"{y}-{m:02d}-{d:02d}": {"EUR": 98.123456789, "usd": 90.5} for y in (2024, 2025) for m in range(1, 13) for d in range(1, 29)}
        rates["2026-12-15"] = {"EUR": 99, "USD": 91, "RUB": 1, "ЕВР": 5, "EURO": 1, "GBP": True, "JPY": 0.61,
                               **{c: 1.5 for c in ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG")}}
        rates["2026-12-14"] = "x"
        (self.base / "spend-sms.json").write_text(json.dumps({
            "fx": {"source": {"evil": 1}, "updated_at": "2026-12-15T09:00:00+01:00", "rates": rates, "extra": "x"},
            "totals_fx": {"EUR": {"today": 9.456, "week": None, "month": "12", "year": 1e400, "decade": 1},
                          "usd": {"today": 1}, "GBP": {"today": 1}, "RUB": "x", "USD": {"month": -5}},
            "internal_totals_fx": {"RUB": {"today": 7600, "week": None}},
        }))
        spend = money.spend(self.base)
        fx = spend["fx"]
        self.assertEqual((fx["source"], fx["updated_at"]), ("", "2026-12-15T09:00:00+01:00"))
        self.assertEqual(len(fx["rates"]), money.MAX_FX_DATES)  # последние 400 дат
        self.assertEqual(max(fx["rates"]), "2026-12-15")
        self.assertNotIn("2026-12-14", fx["rates"])
        self.assertEqual(fx["rates"]["2025-12-28"], {"EUR": 98.123456789, "USD": 90.5})  # курс без округления
        today = fx["rates"]["2026-12-15"]
        self.assertEqual(len(today), money.MAX_FX_CURRENCIES)
        self.assertEqual(list(today)[:3], ["EUR", "USD", "JPY"])
        self.assertNotIn("RUB", today)
        self.assertNotIn("GBP", today)
        self.assertEqual(spend["totals_fx"], {
            "EUR": {"today": 9.46, "week": None, "month": None, "year": None},
            "USD": {"today": None, "week": None, "month": -5.0, "year": None},
        })
        self.assertEqual(spend["internal_totals_fx"], {"RUB": {"today": 7600.0, "week": None, "month": None, "year": None}})
        (self.base / "spend-sms.json").write_text(json.dumps({"fx": {"source": "ЦБ РФ", "updated_at": "вчера",
                                                                      "rates": {"2026-12-15": {"EUR": 99}}}}))
        fx = money.spend(self.base)["fx"]
        self.assertEqual(fx, {"source": "ЦБ РФ", "updated_at": None, "rates": {"2026-12-15": {"EUR": 99.0}}})
        json.dumps(spend, allow_nan=False)

    def test_fx_keeps_currencies_of_ops_and_amount_cents(self):
        row = {c: 1.5 for c in ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG")}
        row.update({"EUR": 98, "USD": 92, "VND": 2})  # VND — десятой, но по ней есть операция
        ops = [{"date": "2026-12-15", "kind": "purchase", "amount": 1, "currency": "VND"},
               {"date": "2026-12-15", "kind": "purchase", "amount": 1.005, "currency": "EUR"}]
        (self.base / "spend-sms.json").write_text(json.dumps({"period_ops": ops, "fx": {"rates": {"2026-12-15": row}}}))
        spend = money.spend(self.base)
        today = spend["fx"]["rates"]["2026-12-15"]
        self.assertEqual(today["VND"], 2.0)
        self.assertEqual(list(today)[:3], ["EUR", "USD", "VND"])
        self.assertEqual(len(today), money.MAX_FX_CURRENCIES)
        self.assertEqual([o["amount"] for o in spend["period_ops"]], [1.0, 1.01])  # как fx.cents у Jarvis, не round()

    def test_fx_keeps_currencies_used_on_that_date(self):
        curs = [f"Q{chr(65 + i // 26)}{chr(65 + i % 26)}" for i in range(40)]  # 40 синтетических валют за период
        ops = [{"date": "2026-12-14", "kind": "purchase", "amount": 1, "currency": c} for c in curs]
        ops.append({"date": "2026-12-15", "kind": "purchase", "amount": 1, "currency": "VND"})
        rates = {"2026-12-14": {c: 2 for c in curs}, "2026-12-15": {**{c: 2 for c in curs}, "VND": 2}}
        (self.base / "spend-sms.json").write_text(json.dumps({"period_ops": ops, "fx": {"rates": rates}}))
        fx = money.spend(self.base)["fx"]["rates"]
        self.assertEqual(list(fx["2026-12-15"])[0], "VND")  # единственная валюта операций этого дня — первой
        self.assertEqual(len(fx["2026-12-15"]), money.MAX_FX_CURRENCIES)
        self.assertEqual(len(fx["2026-12-14"]), money.MAX_FX_USED)

    def test_fx_limit_keeps_eur_and_usd(self):
        row = {c: 1.5 for c in ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG", "HHH")}
        row.update({"USD": 92, "EUR": 98})  # девятой и десятой — после восьми других
        (self.base / "spend-sms.json").write_text(json.dumps({"fx": {"rates": {"2026-12-15": row}}}))
        today = money.spend(self.base)["fx"]["rates"]["2026-12-15"]
        self.assertEqual(len(today), money.MAX_FX_CURRENCIES)
        self.assertEqual(list(today)[:2], ["EUR", "USD"])
        self.assertEqual((today["EUR"], today["USD"]), (98.0, 92.0))

    def test_period_ops_cap(self):
        path = self.base / "spend-sms.json"
        row = {"date": "2026-12-15", "kind": "purchase", "amount": 1, "currency": "EUR"}
        path.write_text(json.dumps({"recent": [row] * 40, "period_ops": [row] * (money.MAX_PERIOD_OPS + 5),
                                    "period_ops_capped": False}))
        spend = money.spend(self.base)
        self.assertEqual(len(spend["recent"]), money.MAX_RECENT)
        self.assertEqual(len(spend["period_ops"]), money.MAX_PERIOD_OPS)
        self.assertTrue(spend["period_ops_capped"])  # обрезали сами — список неполный
        path.write_text(json.dumps({"period_ops": [row] * 10, "period_ops_capped": True}))
        self.assertTrue(money.spend(self.base)["period_ops_capped"])
        path.write_text(json.dumps({"period_ops": {"a": 1}, "period_ops_capped": True}))
        spend = money.spend(self.base)
        self.assertEqual((spend["period_ops"], spend["period_ops_capped"]), (None, False))

    def test_bad_dates_drop_one_field_not_the_tab(self):
        # ревью #351: «²» в часах ломал int(), 31 февраля проходило по форме
        (self.base / "spend-sms.json").write_text(json.dumps({
            "as_of": "2026-02-30", "period_start": "2026-02-31", "period_ops": [],
            "sources": {
                "sms": {"state": "ok", "checked_at": "2026-12-15T18:42:00+01:00", "last_op": "2026-12-15T\u00b23:00"},
                "applepay": {"state": "ok", "checked_at": "2026-02-30T10:00:00Z", "last_op": "2026-02-31T10:00"},
                "bank": {"state": "ok", "checked_at": "2026-12-15T\u0661\u0661:00:00", "last_op": "2026-02-31"},
                "mail": {"state": "ok", "checked_at": "2026-12-15T18:42Z", "last_op": "2026-12-15T23:59"},
            },
        }))
        spend = money.spend(self.base)
        self.assertEqual((spend["as_of"], spend["period_start"]), (None, None))
        self.assertEqual(spend["sources"], {
            "sms": {"state": "ok", "checked_at": "2026-12-15T18:42:00+01:00", "last_op": None},
            "applepay": {"state": "ok", "checked_at": None, "last_op": None},
            "bank": {"state": "ok", "checked_at": None, "last_op": None},
            "mail": {"state": "ok", "checked_at": "2026-12-15T18:42Z", "last_op": "2026-12-15T23:59"},
        })
        for bad in ("2026-1-05", "2026-12-15 ", "2026-12-15T24:00", "2026-12-15T10:60", "2026-12-15T1:00", 20261215):
            self.assertIsNone(money._op_stamp(bad), bad)
        self.assertEqual([money._clock(t) for t in ("9:05", "23:59", "24:00", "\u00b29:00", "12:5", 1205)],
                         ["9:05", "23:59", "", "", "", ""])

    def test_operation_text_fields_accept_only_strings(self):
        # ревью #351: объект или список в merchant/bank/category не превращается в строку на странице
        op = {"date": "2026-12-15", "time": {"h": 1}, "kind": "purchase", "amount": 5, "currency": ["EUR"],
              "merchant": {"card": "1234 5678"}, "bank": ["balance", 900], "category": {"nested": "secret"}}
        (self.base / "spend-sms.json").write_text(json.dumps({
            "recent": [op, dict(op, merchant="  Кафе   у  дома  ", bank="Т" * 50, category=7)],
            "period_ops": [op], "top_month": [{"merchant": {"card": "1234"}, "amount": 3, "currency": "EUR"}],
        }))
        spend = money.spend(self.base)
        for row in (spend["recent"][0], spend["period_ops"][0]):
            self.assertEqual((row["merchant"], row["bank"], row["category"], row["time"], row["currency"]), ("", "", "", "", ""))
        second = spend["recent"][1]
        self.assertEqual((second["merchant"], second["bank"], second["category"]), ("Кафе у дома", "Т" * 30, ""))
        self.assertEqual(spend["top_month"][0]["merchant"], "")
        self.assertNotIn("1234", json.dumps(spend))
        self.assertNotIn("secret", json.dumps(spend))

    def test_finance_agent_sanitized(self):
        (self.base / "finance-agent.json").write_text(json.dumps({
            "updated_at": "2026-12-05T14:00:00+01:00",
            "sources": {"sms": {"ok": True, "items": 2}, "mail": {"ok": False, "error": "X"}, "evil": {"ok": True},
                        "telegram": {"ok": True, "items": -1}},
            "due": [{"kind": "card", "status": "due", "title": "Кредитка", "amount": 11116.61, "currency": "rub",
                     "due": "2026-12-31", "source": "sms", "note": "до 31.12", "id": "x"},
                    {"kind": "hack", "status": "due", "title": "<script>"},
                    {"kind": "tax", "status": "paid", "title": "x"}],
            "budget": {"RUB": [{"category": "🍽 Еда", "spent": 2000, "plan": 6000, "plan_source": "среднее за 3 месяца"},
                               {"category": "x", "spent": "NaN", "plan": None}], "<b>": [{"category": "y", "spent": 1}]},
        }))
        fin = money.overview(self.base)["finance"]
        self.assertEqual(set(fin["sources"]), {"sms", "mail", "telegram"})
        self.assertEqual(fin["sources"]["telegram"], {"ok": True})
        self.assertEqual(money.overview(Path(tempfile.mkdtemp()))["finance"]["updated_at"], None)  # агент не запускался
        self.assertEqual(fin["due"], [{"kind": "card", "status": "due", "title": "Кредитка", "amount": 11116.61,
                                       "currency": "RUB", "due": "2026-12-31", "source": "sms", "note": "до 31.12"}])
        self.assertEqual(fin["budget"]["RUB"][0], {"category": "🍽 Еда", "spent": 2000.0, "plan": 6000.0,
                                                    "plan_source": "среднее за 3 месяца"})
        self.assertEqual(fin["budget"]["RUB"][1]["spent"], 0.0)
        self.assertNotIn("<B>", fin["budget"])
        json.dumps(fin, allow_nan=False)

    def test_finance_marks_hide_and_return(self):
        a, b = "0123456789ab", "ba9876543210"
        (self.base / "finance-agent.json").write_text(json.dumps({
            "updated_at": "2026-12-05T14:00:00+01:00", "sources": {},
            "due": [{"id": a, "kind": "utility", "status": "overdue", "title": "ЖКХ: Свет · Дом", "amount": 1200,
                     "currency": "RUB", "due": "2026-11-10", "source": "financial-os"},
                    {"id": b, "kind": "fine", "status": "due", "title": "Штраф: ГИБДД", "amount": 500, "currency": "RUB",
                     "source": "sms"}]}))
        self.assertEqual(money.mark({"id": a, "status": "paid"}, self.base), {"state": "ready", "id": a, "status": "paid"})
        fin = money.finance(self.base)
        self.assertEqual([d["id"] for d in fin["due"]], [b])
        self.assertEqual([(d["id"], d["mark"]) for d in fin["hidden"]], [(a, "paid")])  # сразу, без прохода агента
        self.assertEqual(oct((self.base / "finance-marks.json").stat().st_mode & 0o777), "0o600")
        money.mark({"id": a, "status": "open"}, self.base)  # «Вернуть»
        self.assertEqual([d["id"] for d in money.finance(self.base)["due"]], [a, b])
        for bad in ({"id": a, "status": "pay"}, {"id": "../../etc", "status": "paid"}, [], {"status": "paid"}):
            with self.assertRaises(ValueError):
                money.mark(bad, self.base)
        with self.assertRaises(LookupError):
            money.mark({"id": "ffffffffffff", "status": "paid"}, self.base)

    def test_failed_subscriptions_use_full_identity_before_display_truncation(self):
        prefix = "A" * 85
        covered, independent = prefix + " first", prefix + " second"
        day = "2026-12-10"
        payment_id = hashlib.sha1(f"failed|{covered}|{day}".encode()).hexdigest()[:12]
        (self.base / "subscriptions-mail.json").write_text(json.dumps({
            "services": [
                {"service": covered, "status": "failed"},
                {"service": independent, "status": "failed"},
                {"service": "Fixture without an alert", "status": "failed"},
            ],
            "alerts": [
                {"service": covered, "kind": "failed", "text": "first"},
                {"service": independent, "kind": "failed", "text": "second"},
            ],
        }))
        (self.base / "finance-agent.json").write_text(json.dumps({
            "updated_at": "2026-12-11T09:00:00+01:00",
            "due": [{"id": payment_id, "kind": "failed", "status": "due", "source": "mail",
                     "title": f"Не прошла оплата: {covered}"[:80], "due": day}],
        }))
        for mark in ("open", "ignored", "open"):
            with self.subTest(mark=mark):
                money.mark({"id": payment_id, "status": mark}, self.base)
                data = money.overview(self.base)
                subs = data["subscriptions"]
                self.assertEqual([a["service"] for a in subs["alerts"]], [prefix[:40], prefix[:40]])
                self.assertCountEqual(
                    [f["text"] for f in subs["failures"]], ["second", "Оплата не прошла"],
                )
                bucket = "hidden" if mark == "ignored" else "due"
                self.assertEqual([d["id"] for d in data["finance"][bucket]], [payment_id])

    def test_parallel_marks_are_not_lost(self):
        import threading
        ids = [f"{i:012x}" for i in range(16)]
        (self.base / "finance-agent.json").write_text(json.dumps({
            "updated_at": "x", "due": [{"id": i, "kind": "bill", "status": "due", "title": i} for i in ids]}))
        errors = []

        def hit(i):
            try:
                money.mark({"id": i, "status": "ignored"}, self.base)
            except Exception as e:  # noqa: BLE001
                errors.append(e)
        threads = [threading.Thread(target=hit, args=(i,)) for i in ids]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errors, [])
        self.assertEqual(set(json.loads((self.base / "finance-marks.json").read_text())), set(ids))
        self.assertEqual(list(self.base.glob("*.tmp")), [])

    def test_returned_item_goes_back_to_its_place(self):
        a, b = "0123456789ab", "ba9876543210"
        (self.base / "finance-agent.json").write_text(json.dumps({"updated_at": "x",
            "due": [{"id": b, "kind": "card", "status": "due", "title": "b", "due": "2026-12-20"}],
            "hidden": [{"id": a, "kind": "debt", "status": "overdue", "title": "a", "due": "2026-11-01"}]}))
        self.assertEqual([d["id"] for d in money.finance(self.base)["due"]], [a, b])  # отметки в файле нет — вернули

    def test_mark_route_is_owner_only(self):
        """Через настоящий обработчик: без владельца 401, чужой Origin 403, владелец 200 (ревью Codex #270)."""
        import importlib.util
        import io
        from unittest.mock import patch
        spec = importlib.util.spec_from_file_location("dashboard_money_mark_test", BUILDER / "dashboard-server-m4.py")
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
        did = "0123456789ab"
        (self.base / "finance-agent.json").write_text(json.dumps({"updated_at": "x", "due": [
            {"id": did, "kind": "bill", "status": "due", "title": "Счёт"}]}))

        def call(token="fixture-owner", origin=None):
            handler = server.Handler.__new__(server.Handler)
            handler.path, handler.command = "/api/money/mark", "POST"
            data = json.dumps({"id": did, "status": "paid"}).encode()
            handler.headers = {"Host": "localhost:9999", "Content-Length": str(len(data)), "Content-Type": "application/json"}
            if token:
                handler.headers["X-Dashboard-Run-Token"] = token
            if origin:
                handler.headers["Origin"] = origin
            handler.rfile = io.BytesIO(data)
            out = {}
            handler._json_response = lambda status, payload: out.update(status=status, payload=payload)
            with (patch.dict(os.environ, {"DASHBOARD_MONEY_DIR": str(self.base)}),
                  patch.object(server, "_dashboard_run_token", return_value="fixture-owner"),
                  patch.object(server.Handler, "_cloudflare_access_owner", return_value=False)):
                handler.do_POST()
            return out

        self.assertEqual(call(token=None)["status"], 401)
        self.assertEqual(call(token="wrong")["status"], 401)
        self.assertEqual(call(origin="https://evil.example")["status"], 403)
        self.assertFalse((self.base / "finance-marks.json").exists())  # отказы ничего не записали
        self.assertEqual(call(origin="http://localhost:9999")["status"], 200)
        self.assertEqual(json.loads((self.base / "finance-marks.json").read_text())[did]["status"], "paid")

    def test_route_is_owner_only(self):
        source = (BUILDER / "dashboard-server-m4.py").read_text()
        block = source.split("if parsed.path == '/api/money':", 1)[1][:300]
        self.assertIn("_decision_owner_authorized", block)


class StatsAdviceTests(unittest.TestCase):
    """Статистика по месяцам и советы агента (Макс 16.12) — синтетика, только форма и лимиты."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp())

    def write(self, name, data):
        (self.base / name).write_text(data if isinstance(data, str) else json.dumps(data))

    def test_missing_or_broken_files_give_null(self):
        data = money.overview(self.base)
        self.assertIsNone(data["stats"])
        self.assertIsNone(data["advice"])
        for broken in ("{", "[1, 2]", '"x"', "null"):
            self.write("money-stats.json", broken)
            self.write("money-advice.json", broken)
            data = money.overview(self.base)
            self.assertEqual((data["stats"], data["advice"]), (None, None), broken)
        self.write("money-stats.json", {"currency": "EUR", "months": []})  # статистика только в рублях
        self.assertIsNone(money.stats(self.base))
        # Ревью #364: слишком глубокий JSON (RecursionError в декодере) — тоже null, а не ошибка всего /api/money
        self.write("money-stats.json", "[" * 200000 + "]" * 200000)
        self.write("money-advice.json", "[" * 200000)
        data = money.overview(self.base)
        self.assertEqual((data["stats"], data["advice"]), (None, None))

    def test_stats_sanitized(self):
        month = lambda m, total, complete=True: {"month": m, "total_cents": total, "complete": complete, "days_with_data": 30,
                                                  "categories": [{"label": "Fixture Food", "cents": 1000}], "top": []}
        self.write("money-stats.json", {
            "updated_at": "2026-12-16T08:00:00+01:00", "currency": "rub", "since": "2026-10-01", "secret": "x",
            "months": [
                month("2026-10", 1234567),
                month("2026-13", 5),  # нет такого месяца
                month("2026-11", 7654321),
                {"month": "2026-09", "total_cents": 1.5},  # не целые копейки
                {"month": "2026-08", "total_cents": True},
                {"month": "2026-07", "total_cents": 10 ** 16},
                dict(month("2026-12", 50000, complete="yes"), days_with_data=40,
                     categories=[{"label": {"x": 1}, "cents": 5}, {"label": "Fixture Rent", "cents": "10"}, {"label": "Fixture Bus", "cents": 300}],
                     top=[{"merchant": "Fixture Shop", "cents": 200, "card": "1234"}, {"merchant": "", "cents": 1}]),
                "oops",
            ],
            "average_month_cents": 4444444,
            "categories": [
                {"label": "Fixture Food", "avg_cents": 300000, "last_cents": 120000, "change_pct": 12.345, "share_pct": 40},
                {"label": "Fixture Bus", "avg_cents": 1000, "last_cents": 0, "change_pct": None, "share_pct": 250},
                {"label": "Fixture Bad", "avg_cents": "1", "last_cents": 0},
                {"label": "", "avg_cents": 1, "last_cents": 1},
                {"label": "Fixture Inf", "avg_cents": 1, "last_cents": 1, "change_pct": 1e400},
            ],
            "unconverted": [{"currency": "eur", "cents": 1250}, {"currency": "RUB", "cents": 5}, {"currency": "<b>", "cents": 1},
                            {"currency": "USD", "cents": 0}],
        })
        stats = money.overview(self.base)["stats"]
        self.assertEqual([m["month"] for m in stats["months"]], ["2026-10", "2026-11", "2026-12"])  # по возрастанию
        last = stats["months"][-1]
        self.assertEqual((last["complete"], last["days_with_data"], last["total_cents"]), (False, None, 50000))
        self.assertEqual(last["categories"], [{"label": "Fixture Bus", "cents": 300}])
        self.assertEqual(last["top"], [{"merchant": "Fixture Shop", "cents": 200}])
        self.assertEqual((stats["currency"], stats["since"], stats["average_month_cents"]), ("RUB", "2026-10-01", 4444444))
        self.assertNotIn("secret", stats)
        self.assertEqual([c["label"] for c in stats["categories"]], ["Fixture Food", "Fixture Bus", "Fixture Inf"])
        self.assertEqual(stats["categories"][0]["change_pct"], 12.35)
        self.assertIsNone(stats["categories"][1]["share_pct"])  # больше 100 % — не верим
        self.assertIsNone(stats["categories"][2]["change_pct"])
        self.assertEqual(stats["unconverted"], [{"currency": "EUR", "cents": 1250}])
        json.dumps(stats, allow_nan=False)

    def test_stats_month_without_fx_keeps_converted_part(self):
        # #380, ревью #389: итог null (у части операций нет курса) — месяц остаётся с converted_cents, неполный;
        # ноль и минус — тоже суммы; без обеих сумм месяца нет.
        row = lambda m, total, conv, complete=True: {"month": m, "total_cents": total, "converted_cents": conv,
                                                      "complete": complete, "days_with_data": 30, "categories": [], "top": []}
        self.write("money-stats.json", {"currency": "RUB", "months": [
            row("2026-08", 400000, 400000), row("2026-09", None, 120000), row("2026-10", None, 0),
            row("2026-11", None, -500), row("2026-12", None, None), row("2027-01", None, 1.5)]})
        months = money.stats(self.base)["months"]
        self.assertEqual([(m["month"], m["total_cents"], m["converted_cents"], m["complete"]) for m in months], [
            ("2026-08", 400000, 400000, True), ("2026-09", None, 120000, False), ("2026-10", None, 0, False),
            ("2026-11", None, -500, False)])

    def test_stats_change_keeps_sign_and_precision(self):
        # Ревью #364: −0,04% из файла доходит до страницы как −0,04, а не −0,0
        self.write("money-stats.json", {"currency": "RUB", "since": "2024-10-01", "months": [],
                                        "categories": [{"label": "Fixture", "avg_cents": 100, "last_cents": 50,
                                                        "change_pct": -0.04, "share_pct": 1}]})
        self.assertEqual(money.stats(self.base)["categories"][0]["change_pct"], -0.04)

    def test_stats_limits(self):
        months = [{"month": f"{2020 + i // 12}-{i % 12 + 1:02d}", "total_cents": i, "complete": True} for i in range(40)]
        cats = [{"label": f"Fixture {i}", "avg_cents": i, "last_cents": i} for i in range(50)]
        self.write("money-stats.json", {"currency": "RUB", "months": months, "categories": cats,
                                        "average_month_cents": None, "unconverted": "x"})
        stats = money.stats(self.base)
        self.assertEqual(len(stats["months"]), money.MAX_STAT_MONTHS)
        self.assertEqual(stats["months"][-1]["month"], "2023-04")  # последние месяцы, не первые
        self.assertEqual(len(stats["categories"]), money.MAX_STAT_CATEGORIES)
        self.assertEqual((stats["average_month_cents"], stats["unconverted"], stats["since"]), (None, [], None))

    def test_advice_sanitized(self):
        self.write("money-advice.json", {
            "updated_at": "2026-12-16T09:00:00+01:00", "based_on": "2026-12-15", "status": "ok", "model": "fixture-model", "templates": 2,
            "prompt": "секрет", "error": "не показывать при ok",
            "items": [{"title": "Fixture title " + "x" * 200, "text": "Fixture  text\nwith   spaces", "category": "Fixture Food",
                       "saving_cents": 150000, "raw": 1}]
                     + [{"title": "", "text": ""}, "x", {"title": "Fixture bad saving", "saving_cents": -5}]
                     + [{"title": f"Fixture {i}", "saving_cents": 1.5} for i in range(10)],
        })
        advice = money.overview(self.base)["advice"]
        self.assertEqual((advice["status"], advice["based_on"], advice["model"]), ("ok", "2026-12-15", "fixture-model"))
        self.assertNotIn("prompt", advice)
        self.assertNotIn("error", advice)
        self.assertEqual(len(advice["items"]), money.MAX_ADVICE)
        first = advice["items"][0]
        self.assertEqual(len(first["title"]), 80)
        self.assertEqual(first["text"], "Fixture text with spaces")
        self.assertEqual((first["category"], first["saving_cents"]), ("Fixture Food", 150000))
        self.assertNotIn("raw", first)
        self.assertEqual((advice["items"][1]["saving_cents"], advice["items"][1]["category"]), (None, None))
        self.assertIsNone(advice["items"][2]["saving_cents"])

    def test_advice_error_and_unknown_status(self):
        self.write("money-advice.json", {"status": "error", "error": "Fixture timeout", "updated_at": "вчера", "items": "x", "templates": 2})
        advice = money.advice(self.base)
        self.assertEqual((advice["status"], advice["error"], advice["updated_at"], advice["items"]),
                         ("error", "Fixture timeout", None, []))
        self.write("money-advice.json", {"status": "great", "items": [{"title": "Fixture"}], "templates": 3})
        self.assertEqual(money.advice(self.base)["status"], "stale")  # неизвестный статус — честно «устарели»

    def test_advice_without_templates_mark_hidden(self):
        # HQ #791: советы старой версии (текст писала модель) без «templates: 2» вкладка не показывает
        item = {"title": "Fixture old model text", "text": "Fixture", "saving_cents": 100}
        for mark in (None, 1, "2", True, 2.0):
            data = {"status": "ok", "items": [item]}
            if mark is not None:
                data["templates"] = mark
            self.write("money-advice.json", data)
            self.assertIsNone(money.advice(self.base), mark)
        self.write("money-advice.json", {"status": "ok", "items": [item], "templates": 2})
        self.assertEqual(money.advice(self.base)["items"][0]["title"], "Fixture old model text")


class PageTests(unittest.TestCase):
    def test_tab_section_and_loader(self):
        self.assertIn('id="section-money"', PAGE)
        self.assertIn("['money', 'Деньги']", PAGE)
        self.assertIn("/api/money", PAGE)

    def test_neighbour_tabs_survive(self):
        # 03.12: правка «Денег» однажды стёрла код соседней «Телефонии» — сторож
        for marker in ("async function telLoad", "function telRender", ".tel-card {", "const TEL_API"):
            self.assertIn(marker, PAGE)

    def test_money_console_without_paintings(self):
        # 15.12: без картин Хокусая; 28.12 «в общем стиле»: ни картинок, ни своего шрифта, ни своих цветов акцента
        css = PAGE.split("/* «Деньги» (Макс 28.12", 1)[1].split("/* «Телефония»", 1)[0]
        self.assertNotIn("hokusai", css)
        self.assertNotIn("url(", css)
        self.assertNotIn("font-family", css)
        self.assertNotRegex(css, r"#[0-9a-fA-F]{6}\b")
        # меню, вкладки и «Спросить» «Деньги» не перекрашивают
        self.assertNotIn("body:has(#section-money", PAGE)

    def test_no_money_actions_on_page(self):
        section = PAGE.split('id="section-money"', 1)[1].split("</section>", 1)[0]
        self.assertNotIn("<form", section)
        # Статические кнопки только переключают период и день , раздел («Каждый день / Подписки / Платежи») или ведут к карточке на этой же странице.
        buttons = re.findall(r"<button[^>]*>", section)
        self.assertTrue(buttons)
        self.assertTrue(all("data-days=" in b or "data-money-period=" in b or "data-money-step=" in b or "data-money-view=" in b or "data-money-goto=" in b for b in buttons), buttons)


if __name__ == "__main__":
    unittest.main()
