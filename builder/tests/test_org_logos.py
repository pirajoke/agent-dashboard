import json
import os
import tempfile
import unittest
from unittest import mock

from dashboard_builder import org_logos

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 40


class OrgLogosTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"AGENT_BRIDGE_DIR": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_known_names_map_to_their_sites(self):
        self.assertEqual(org_logos.domain_for("URSSAF: декларация оборота"), "urssaf.fr")
        self.assertEqual(org_logos.domain_for("Госуслуги"), "gosuslugi.ru")
        self.assertEqual(org_logos.domain_for("McDonald's"), "mcdonalds.fr")
        self.assertEqual(org_logos.domain_for("ФНС"), "nalog.gov.ru")
        self.assertIsNone(org_logos.domain_for("ЖКХ"))
        self.assertIsNone(org_logos.domain_for("https://evil.example/"))

    def test_unknown_name_never_fetches(self):
        with mock.patch.object(org_logos, "_fetch") as fetch:
            self.assertIsNone(org_logos.logo("Какой-то магазин"))
            fetch.assert_not_called()

    def test_hit_and_miss_are_cached(self):
        with mock.patch.object(org_logos, "_fetch", return_value=(PNG, "image/png")) as fetch:
            self.assertEqual(org_logos.logo("Monoprix", now=1000), (PNG, "image/png"))
            self.assertEqual(org_logos.logo("Monoprix", now=2000), (PNG, "image/png"))
            self.assertEqual(fetch.call_count, 1)
        with mock.patch.object(org_logos, "_fetch", return_value=None) as fetch:
            self.assertIsNone(org_logos.logo("Netflix", now=1000))
            self.assertIsNone(org_logos.logo("Netflix", now=1000 + 3600))
            self.assertEqual(fetch.call_count, 1)
            self.assertIsNone(org_logos.logo("Netflix", now=1000 + org_logos.MISS_TTL + 1))
            self.assertEqual(fetch.call_count, 2)

    def test_only_https_on_the_listed_site(self):
        self.assertTrue(org_logos._same_site("https://www.urssaf.fr/x.png", "urssaf.fr"))
        self.assertFalse(org_logos._same_site("http://www.urssaf.fr/x.png", "urssaf.fr"))
        self.assertFalse(org_logos._same_site("https://urssaf.fr.evil.com/x.png", "urssaf.fr"))
        self.assertFalse(org_logos._same_site("https://cdn.other.com/x.png", "urssaf.fr"))

    def test_svg_with_script_is_rejected(self):
        self.assertIsNone(org_logos._looks_like_image(b"<svg onload=alert(1)><script>x</script></svg>", "image/svg+xml"))
        self.assertEqual(org_logos._looks_like_image(b'<svg xmlns="http://www.w3.org/2000/svg"></svg>', "image/svg+xml"), "image/svg+xml")
        self.assertEqual(org_logos._looks_like_image(PNG, "text/html"), "image/png")
        self.assertIsNone(org_logos._looks_like_image(b"<html>", "text/html"))


if __name__ == "__main__":
    unittest.main()
