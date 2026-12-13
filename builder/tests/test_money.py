"""«Деньги» (Max 2026-12-03): подписки из почты и траты из SMS банков — owner only, read only."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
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
        self.assertIsNone(data["reconciliation"])

    def test_reconciliation_returns_only_validated_counts(self):
        report = self.base / "statement-reconciliation.json"
        counts = {"rows": 12, "matched": 8, "missing": 1, "disputed": 1, "not_covered": 2}
        payload = {
            "schema": "statement-reconcile/1", "month": "2026-11",
            "snapshot": {"kind": "local_state", "account": "private account"},
            "coverage": {"month_days_covered": 19},
            "spend": counts,
            "rows": [{"description": "private description", "amount": 12.34}],
        }
        report.write_text(json.dumps(payload))
        self.assertEqual(money.overview(self.base)["reconciliation"], {
            "month": "2026-11", "source": "local_state", "covered_days": 19, "days_in_month": 30, **counts,
        })

        for invalid in (
            {"month": "2026-13"},
            {"snapshot": {"kind": "unexpected"}},
            {"coverage": {"month_days_covered": 31}},
            {"spend": {**counts, "rows": 11}},
            {"spend": {**counts, "matched": -1}},
            {"spend": {**counts, "disputed": True}},
            {"spend": {**counts, "missing": "3"}},
        ):
            with self.subTest(invalid=invalid):
                report.write_text(json.dumps({**payload, **invalid}))
                self.assertIsNone(money.overview(self.base)["reconciliation"])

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
        json.dumps(data, allow_nan=False)  # ответ — валидный JSON для браузера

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


class PageTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is required for money view behavior checks")
    def test_owner_access_loss_clears_the_reconciliation_card(self):
        render = PAGE[PAGE.index("function moneyRenderReconciliation("):PAGE.index("function moneyRender(data)")]
        load = PAGE[PAGE.index("async function moneyLoad()"):PAGE.index("const MEDIA_PERSONAL_API")]
        subprocess.run(["node", "-e", render + load + """
            const assert = require('node:assert/strict');
            const elements = new Map();
            const document = { getElementById(id) {
              if (!elements.has(id)) elements.set(id, {hidden: false, textContent: ''});
              return elements.get(id);
            } };
            const MONEY_MONTHS = Array(12).fill('month');
            const MONEY_API = '/api/money';
            const mmHeaders = () => ({});
            let moneyData = {private: true}, moneyLoading = false;
            const number = document.getElementById('money-reconciliation-matched');
            async function verify() {
              for (const unauthorised of [true, false]) {
                moneyData = {private: true};
                moneyRenderReconciliation({month:'2026-11',source:'recent',rows:3,matched:3,missing:0,
                  disputed:0,not_covered:0,covered_days:30,days_in_month:30});
                assert.equal(number.textContent, '3');
                globalThis.fetch = async () => ({status: unauthorised ? 401 : 500,
                  ok: false, json: async () => ({})});
                await moneyLoad();
                assert.equal(document.getElementById('money-body').hidden, true);
                assert.equal(document.getElementById('money-reconciliation').hidden, true);
                assert.equal(number.textContent, '');
                assert.equal(moneyData, null);
              }
            }
            verify().catch(error => { console.error(error); process.exitCode = 1; });
        """], check=True, capture_output=True, text=True, timeout=10)

    def test_tab_section_and_loader(self):
        self.assertIn('id="section-money"', PAGE)
        self.assertIn("['money', 'Деньги']", PAGE)
        self.assertIn("if (name === 'money') setTimeout(moneyLoad, 0);", PAGE)
        self.assertIn("/api/money", PAGE)

    def test_neighbour_tabs_survive(self):
        # 03.12: правка «Денег» однажды стёрла код соседней «Телефонии» — сторож
        for marker in ("async function telLoad", "function telRender", ".tel-card {", "const TEL_API"):
            self.assertIn(marker, PAGE)

    def test_no_money_actions_on_page(self):
        section = PAGE.split('id="section-money"', 1)[1].split("</section>", 1)[0]
        self.assertNotIn("<form", section)
        # Кнопки только переключают период графика; действий с деньгами нет
        buttons = re.findall(r"<button[^>]*>", section)
        self.assertTrue(buttons)
        self.assertTrue(all("data-days=" in b for b in buttons), buttons)


if __name__ == "__main__":
    unittest.main()
