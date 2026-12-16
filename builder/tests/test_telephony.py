"""«Телефония» (Mark 2026-12-03): his SIM cards — owner only, numbers never leave the Mac mini file."""
from __future__ import annotations

import json
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path

from dashboard_builder import telephony

BUILDER = Path(__file__).resolve().parents[1]
PAGE = (BUILDER / "mac-mini-dashboard" / "index.html").read_text()
SERVER = (BUILDER / "dashboard-server-m4.py").read_text()
TODAY = date(2026, 12, 3)


class OverviewTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "telephony.json"

    def test_missing_file_is_ready_and_empty(self):
        data = telephony.overview(self.path, today=TODAY)
        self.assertEqual((data["state"], data["sims"], data["problems"]), ("ready", [], 0))

    def test_cleans_sorts_and_explains(self):
        self.path.write_text(json.dumps({"sims": [
            {"id": "beeline", "operator": "beeline", "number": "+7 900 000-00-00", "status": "active",
             "balance": 50, "currency": "rub", "balance_on": "2026-12-01", "last_activity_on": "2026-09-01",
             "password": "secret"},
            {"id": "megafon", "operator": "megafon", "number": "+79000000001", "status": "cooling", "kind": "esim"},
            {"id": "bad id!", "operator": "megafon"},
            {"id": "x", "operator": "nokia"},
            {"id": "y", "operator": "t2", "number": "<script>"},
            {"id": "megafon", "operator": "megafon", "status": "active"},
        ]}))
        data = telephony.overview(self.path, today=TODAY)
        self.assertEqual([s["id"] for s in data["sims"]], ["megafon", "beeline"])  # problem first, duplicate dropped
        megafon, beeline = data["sims"]
        self.assertEqual(megafon["kind"], "esim")
        self.assertIn("0500", megafon["hints"][0]["text"])
        self.assertEqual(megafon["help"]["unlock_url"], "https://dostup.megafon.ru")
        self.assertNotIn("password", beeline)
        self.assertEqual((beeline["balance"], beeline["currency"]), (50.0, "RUB"))
        self.assertTrue(any("не пользовались 93" in h["text"] for h in beeline["hints"]))
        self.assertEqual(data["problems"], 1)
        json.dumps(data, allow_nan=False)

    def test_broken_store_gives_empty_not_crash(self):
        self.path.write_text('{"sims": {"a": 1}}')
        self.assertEqual(telephony.overview(self.path, today=TODAY)["sims"], [])
        self.path.write_text('not json')
        self.assertEqual(telephony.overview(self.path, today=TODAY)["sims"], [])

    def test_save_edit_delete_and_private_file(self):
        sim = {"id": "t2", "operator": "t2", "number": "+7 900 111-22-33", "status": "no_sms", "balance": -12.5}
        data = telephony.change({"action": "save", "sim": sim}, self.path)
        self.assertEqual(data["sims"][0]["number"], "+7 900 111-22-33")
        self.assertTrue(any(h["level"] == "bad" for h in data["sims"][0]["hints"]))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        data = telephony.change({"action": "save", "sim": {**sim, "status": "active", "balance": 100}}, self.path)
        self.assertEqual((len(data["sims"]), data["sims"][0]["status"]), (1, "active"))
        data = telephony.change({"action": "delete", "id": "t2"}, self.path)
        self.assertEqual(data["sims"], [])
        with self.assertRaises(LookupError):
            telephony.change({"action": "delete", "id": "t2"}, self.path)
        for bad in ({"action": "save", "sim": {"id": "a", "operator": "nope"}}, {"action": "drop"}, []):
            with self.assertRaises(ValueError):
                telephony.change(bad, self.path)


class GroupsAndTravelTests(unittest.TestCase):
    """Max 2026-12-16: российские и иностранные отдельно, Новофон, eSIM из поездок."""

    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "telephony.json"

    def test_groups_by_country_with_operator_and_number_fallback(self):
        self.path.write_text(json.dumps({"sims": [
            {"id": "megafon", "operator": "megafon", "number": "+79000000001", "status": "active"},
            {"id": "novofon", "operator": "novofon", "number": "+7 495 000-00-00", "kind": "virtual",
             "status": "active", "balance": 2900, "currency": "RUB", "balance_on": "2026-12-01"},
            {"id": "other-ru", "operator": "other", "number": "+7 900 000-00-02", "status": "active"},
            {"id": "sfr", "operator": "sfr", "number": "+33 6 00 00 00 00", "status": "unknown"},
            {"id": "trip-jp", "operator": "tripcom", "country": "jp", "kind": "esim", "data_only": True,
             "status": "archived", "bought_on": "2026-08-02"},
            {"id": "bad-country", "operator": "airalo", "country": "Georgia", "status": "archived"},
        ]}))
        sims = {s["id"]: s for s in telephony.overview(self.path, today=TODAY)["sims"]}
        self.assertEqual({k: (s["country"], s["group"]) for k, s in sims.items()}, {
            "megafon": ("RU", "ru"), "novofon": ("RU", "ru"), "other-ru": ("RU", "ru"),
            "sfr": ("FR", "foreign"), "trip-jp": ("JP", "foreign"), "bad-country": ("", "foreign")})
        self.assertEqual(sims["novofon"]["kind"], "virtual")
        self.assertEqual(sims["novofon"]["help"]["cabinet_url"], "https://my.novofon.ru")
        self.assertEqual(sims["trip-jp"]["bought_on"], "2026-08-02")

    def test_travel_esim_and_archived_need_no_hints(self):
        self.path.write_text(json.dumps({"sims": [
            {"id": "trip-eu", "operator": "tripcom", "country": "EU", "kind": "esim", "data_only": True,
             "status": "unknown", "bought_on": "2026-11-27"},
            {"id": "old", "operator": "megafon", "status": "archived", "last_activity_on": "2020-01-01"},
            {"id": "cool", "operator": "megafon", "status": "cooling", "data_only": "yes"},
        ]}))
        sims = {s["id"]: s for s in telephony.overview(self.path, today=TODAY)["sims"]}
        self.assertEqual(sims["trip-eu"]["hints"], [])  # no number to lose, no balance to check
        self.assertEqual(sims["old"]["hints"], [])
        self.assertFalse(sims["cool"]["data_only"])  # only a real true counts
        self.assertIn("0500", sims["cool"]["hints"][0]["text"])

    def test_sections_and_activation_window(self):
        self.path.write_text(json.dumps({"sims": [
            {"id": "mf", "operator": "megafon", "status": "no_sms"},
            {"id": "eu-new", "operator": "tripcom", "country": "EU", "data_only": True, "status": "unknown",
             "bought_on": "2026-11-27", "activate_by": "2027-02-24"},
            {"id": "kr-old", "operator": "tripcom", "country": "KR", "data_only": True, "status": "unknown",
             "activate_by": "2026-11-02"},
            {"id": "ns", "operator": "other", "number": "+60 19-000 0000", "status": "archived"},
        ]}))
        sims = {s["id"]: s for s in telephony.overview(self.path, today=TODAY)["sims"]}
        self.assertEqual({k: (s["section"], s["usable"]) for k, s in sims.items()}, {
            "mf": ("wallet", False), "eu-new": ("trips", True), "kr-old": ("trips", False), "ns": ("trips", False)})
        self.assertIn("до 2027-02-24 (осталось 83 дн.)", sims["eu-new"]["hints"][0]["text"])
        self.assertEqual(sims["kr-old"]["hints"], [])

    def test_activation_only_for_live_plans_and_on_the_deadline_day(self):
        base = {"operator": "tripcom", "data_only": True, "activate_by": TODAY.isoformat()}
        self.path.write_text(json.dumps({"sims": [
            {**base, "id": "ok", "status": "unknown"}, {**base, "id": "blocked", "status": "blocked"},
            {**base, "id": "nosms", "status": "no_sms"},
            {"id": "ss", "operator": "sfr", "country": "ß"}, {"id": "lower", "operator": "other", "country": "fr"},
        ]}))
        sims = {s["id"]: s for s in telephony.overview(self.path, today=TODAY)["sims"]}
        self.assertTrue(sims["ok"]["usable"])
        self.assertIn("осталось 0 дн.", sims["ok"]["hints"][0]["text"])
        for sim_id in ("blocked", "nosms"):
            self.assertFalse(sims[sim_id]["usable"])
            self.assertFalse(any("активировать" in h["text"] for h in sims[sim_id]["hints"]))
        self.assertEqual((sims["ss"]["country"], sims["lower"]["country"]), ("FR", "FR"))  # "ß" falls back to SFR's FR

    def test_custom_name_only_for_other_and_newest_purchase_first(self):
        self.path.write_text(json.dumps({"sims": [
            {"id": "ns", "operator": "other", "operator_label": "Network School", "country": "MY",
             "status": "archived", "bought_on": "2026-05-02"},
            {"id": "airalo", "operator": "airalo", "operator_label": "Fake", "status": "archived",
             "bought_on": "2023-08-28"},
            {"id": "trip", "operator": "tripcom", "status": "archived", "bought_on": "2026-08-02"},
        ]}))
        sims = telephony.overview(self.path, today=TODAY)["sims"]
        self.assertEqual([s["id"] for s in sims], ["trip", "ns", "airalo"])
        self.assertEqual([s["operator_name"] for s in sims], ["Trip.com eSIM", "Network School", "Airalo"])

    def test_sfr_hint_has_no_empty_unlock_link(self):
        self.path.write_text(json.dumps({"sims": [{"id": "sfr", "operator": "sfr", "status": "no_sms"}]}))
        text = telephony.overview(self.path, today=TODAY)["sims"][0]["hints"][0]["text"]
        self.assertIn("быстрее — позвонить 1023.", text)
        self.assertNotIn("открыть", text)


def _js(name: str) -> str:
    marker = f"function {name}("
    block = PAGE[PAGE.index(marker):]
    return block[:block.index("\n}") + 2]


@unittest.skipUnless(shutil.which("node"), "Node required for actual UI rendering")
class PageRenderTests(unittest.TestCase):
    """Runs the page's own tel* functions in Node on API output: «Мои номера» cards, then the trips timeline."""

    def run_page(self, sims: list, assertions: str):
        path = Path(tempfile.mkdtemp()) / "telephony.json"
        path.write_text(json.dumps({"sims": sims}))
        data = telephony.overview(path, today=TODAY)
        block = PAGE[PAGE.index("const TEL_STATUS"):PAGE.index("let telOpenId = null;")]
        money = next(line for line in PAGE.splitlines() if line.startswith("const MONEY_SYM"))
        functions = "\n".join(_js(n) for n in ("mediaEsc", "moneyFmt", "telCountries", "telFilterBar", "telRender",
                                                 "telListClick", "telSlug", "telOpenForm", "telFormSim"))
        script = """const assert = require('node:assert/strict');
const field = () => ({ value: '', checked: false, options: [], innerHTML: '', focus() {} });
const form = { hidden: true, reset() { for (const k of Object.keys(this)) if (this[k] && typeof this[k] === 'object') { this[k].value = ''; this[k].checked = false; } } };
for (const k of ['sim_id', 'operator', 'number', 'label', 'kind', 'status', 'currency', 'balance', 'balance_on', 'last_activity_on',
  'note', 'operator_label', 'country', 'bought_on', 'activate_by', 'data_only']) form[k] = field();
const els = { 'tel-form': form };
let focused = null;
const document = { getElementById: id => (els[id] ||= { hidden: true, innerHTML: '', textContent: '', className: '' }),
  // Only the chips exist as "elements": rebuilt from the rendered HTML, so focus lands on what telRender just drew.
  querySelectorAll: sel => sel === '#tel-list [data-tel-country]'
    ? [...(els['tel-list'] || { innerHTML: '' }).innerHTML.matchAll(/data-tel-country="([^"]*)"/g)].map(m => ({ dataset: { telCountry: m[1] }, focus() { focused = m[1]; } }))
    : [] };
let telOpenId = null; function telShow() {}
""" + money + "\n" + block + "\n" + functions + "\nconst DATA = " + json.dumps(data, ensure_ascii=False) + ";\ntelRender(DATA);\n"
        script += "const html = document.getElementById('tel-list').innerHTML;\n" + assertions
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_wallet_cards_then_trips_timeline(self):
        self.run_page([
            {"id": "sfr", "operator": "sfr", "number": "+33 6 00 00 00 00", "status": "unknown"},
            {"id": "megafon", "operator": "megafon", "number": "+79000000001", "status": "active"},
            {"id": "novofon", "operator": "novofon", "kind": "virtual", "status": "active", "balance": 2900, "currency": "RUB"},
            {"id": "jp", "operator": "tripcom", "country": "JP", "data_only": True, "status": "archived",
             "bought_on": "2026-08-02", "label": "<img src=x onerror=alert(1)>"},
            {"id": "eu", "operator": "tripcom", "country": "EU", "data_only": True, "status": "unknown",
             "bought_on": "2026-07-01", "activate_by": "2027-02-24"},
            {"id": "ge", "operator": "airalo", "country": "GE", "data_only": True, "status": "archived", "bought_on": "2023-08-28"},
        ], """
const wallet = html.slice(0, html.indexOf('tel-trips'));
const trips = html.slice(html.indexOf('tel-trips'));
assert.match(wallet, /Мои номера <span>3<\\/span>/);
const order = id => wallet.indexOf(`data-tel-open="${id}"`);
assert.ok(order('megafon') >= 0 && order('novofon') >= 0 && order('sfr') > Math.max(order('megafon'), order('novofon')), 'Russian numbers first');
assert.match(wallet, /2\u00a0900 ₽|2 900 ₽/);
assert.match(wallet, /🇫🇷/);
assert.match(trips, /🧳 Поездки <span>3<\\/span>/);
const ids = [...trips.matchAll(/data-tel-open="([^"]+)"/g)].map(m => m[1]);
assert.deepEqual(ids, ['eu', 'jp', 'ge'], 'usable eSIM on top, then newest purchase');
assert.match(trips, /data-usable="true"[^]*можно включить до/);
assert.equal((trips.match(/можно включить/g) || []).length, 1);
assert.doesNotMatch(html, /<img src=x/);
assert.match(html, /&lt;img src=x onerror=alert\\(1\\)&gt;/);
""")

    def test_edit_form_keeps_new_fields(self):
        self.run_page([
            {"id": "eu", "operator": "tripcom", "country": "EU", "data_only": True, "status": "unknown",
             "kind": "esim", "bought_on": "2026-11-27", "activate_by": "2027-02-24", "label": "Европа"},
            {"id": "ns", "operator": "other", "operator_label": "Network School", "country": "MY", "status": "archived"},
        ], """
for (const id of ['eu', 'ns']) {
  const sim = DATA.sims.find(s => s.id === id);
  telOpenForm(sim);
  assert.equal(form.hidden, false);
  const saved = telFormSim(form);
  for (const key of ['id', 'operator', 'kind', 'status', 'label', 'operator_label', 'country', 'bought_on', 'activate_by', 'data_only'])
    assert.deepEqual(saved[key] ?? null, (sim[key] === '' ? '' : sim[key]) ?? null, `${id}.${key}`);
}
form.country.value = ' fr '; assert.equal(telFormSim(form).country, 'FR');
""")

    def test_country_filter_narrows_cards_and_trips(self):
        """Max 2026-12-16 «можно сделать фильтр по странам»."""
        self.run_page([
            {"id": "megafon", "operator": "megafon", "status": "active"},
            {"id": "novofon", "operator": "novofon", "kind": "virtual", "status": "active"},
            {"id": "kz", "operator": "other", "operator_label": "Казахстан", "country": "KZ", "status": "unknown"},
            {"id": "az", "operator": "other", "operator_label": "Азербайджан", "country": "AZ", "status": "unknown"},
            {"id": "my", "operator": "other", "operator_label": "Малайзия", "country": "MY", "status": "unknown"},
            {"id": "ns", "operator": "other", "operator_label": "Network School", "country": "MY", "status": "archived",
             "bought_on": "2026-05-02"},
            {"id": "nocountry", "operator": "other", "status": "unknown"},
        ], """
const chips = [...html.matchAll(/data-tel-country="([^"]*)" aria-pressed="(true|false)">([^<]*)<span>(\\d+)<\\/span>/g)].map(m => [m[1], m[2], m[4]]);
assert.deepEqual(chips, [['', 'true', '7'], ['RU', 'false', '2'], ['MY', 'false', '2'], ['AZ', 'false', '1'], ['KZ', 'false', '1']]);
const click = code => telListClick({ target: { closest: sel => sel === '[data-tel-country]' ? { dataset: { telCountry: code } } : null } });
const ids = () => [...document.getElementById('tel-list').innerHTML.matchAll(/data-tel-open="([^"]+)"/g)].map(m => m[1]);
click('MY');
assert.deepEqual(ids(), ['my', 'ns']);
assert.equal(focused, 'MY', 'focus goes back to the pressed chip after re-render');
assert.match(document.getElementById('tel-list').innerHTML, /data-tel-country="MY" aria-pressed="true"/);
assert.match(document.getElementById('tel-list').innerHTML, /Мои номера <span>1<\\/span>[^]*Поездки <span>1<\\/span>/);
click('KZ');
assert.deepEqual(ids(), ['kz']);
assert.match(document.getElementById('tel-list').innerHTML, /data-operator="other" data-country="KZ"/);
assert.doesNotMatch(document.getElementById('tel-list').innerHTML, /tel-trips/);
click('');
assert.equal(ids().length, 7);
telCountryPick = 'KZ'; telRender({ ...DATA, sims: DATA.sims.filter(s => s.country !== 'KZ') });
assert.equal(telCountryPick, '', 'a country that disappeared resets the filter');
// Down to one country: the bar goes away, so the filter must go too — SIMs without a country stay visible.
telCountryPick = 'RU'; telRender({ ...DATA, sims: DATA.sims.filter(s => s.country === 'RU' || !s.country) });
assert.equal(telCountryPick, '');
assert.doesNotMatch(document.getElementById('tel-list').innerHTML, /tel-filter/);
assert.deepEqual(ids().sort(), ['megafon', 'nocountry', 'novofon']);
let opened = null; telShow = id => { opened = id; };
telListClick({ target: { closest: sel => sel === '[data-tel-open]' ? { dataset: { telOpen: 'az' } } : null } });
assert.equal(opened, 'az');
""")

    def test_one_country_needs_no_filter(self):
        self.run_page([{"id": "megafon", "operator": "megafon", "status": "active"}], """
assert.doesNotMatch(html, /tel-filter/);
""")

    def test_empty_list_shows_notice(self):
        self.run_page([], """
assert.equal(html, '');
assert.equal(document.getElementById('tel-state').hidden, false);
assert.match(document.getElementById('tel-state').textContent, /Пока ни одной SIM/);
""")

class RouteAndPageTests(unittest.TestCase):
    def test_routes_are_owner_only(self):
        blocks = [part[:400] for part in SERVER.split("if parsed.path == '/api/telephony':")[1:]]
        self.assertEqual(len(blocks), 2)  # one read, one write
        self.assertTrue(any("_decision_owner_authorized" in b and "telephony_view.overview" in b for b in blocks))
        self.assertTrue(any("_platform_owner_body" in b and "telephony_view.change" in b for b in blocks))

    def test_tab_section_and_loader(self):
        self.assertIn('id="section-telephony"', PAGE)
        self.assertIn("telephony: 'machines'", PAGE)
        self.assertIn("showSection('telephony')", PAGE)
        self.assertIn("if (name === 'telephony') setTimeout(telLoad, 0);", PAGE)
        self.assertIsNone(re.search(r"\+7 ?9[0-9]{2} ?[0-9]{3}", PAGE), "no phone numbers in the public page")


if __name__ == "__main__":
    unittest.main()
