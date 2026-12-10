"""Unit tests for NINA/DWD DE alert helpers."""

from __future__ import annotations

import unittest
from unittest.mock import patch

import modules.globalalert as ga


class GlobalAlertHelpersTest(unittest.TestCase):
    def test_normalize_and_kreis_code(self):
        self.assertEqual(ga.normalize_nina_ars("066310009009"), "066310000000")
        self.assertEqual(ga.kreis_code_from_ars("066310009009"), "06631")
        self.assertEqual(ga.dwd_cell_ids_for_ars("066310009009"), ["106631000", "906631999"])

    def test_parse_dwd_warnings_payload_json_and_jsonp(self):
        plain = '{"warnings":{"106631000":[{"headline":"X"}]}}'
        data = ga._parse_dwd_warnings_payload(plain)
        self.assertEqual(data["warnings"]["106631000"][0]["headline"], "X")
        raw = 'warnWetter.loadWarnings({"warnings":{"106631000":[{"headline":"Y"}]}});'
        data = ga._parse_dwd_warnings_payload(raw)
        self.assertEqual(data["warnings"]["106631000"][0]["headline"], "Y")

    @patch("modules.globalalert.requests.get")
    def test_fetch_prefers_documented_cdn_json(self, mock_get):
        class _Resp:
            def __init__(self, text):
                self.text = text

            def raise_for_status(self):
                return None

        mock_get.return_value = _Resp(
            '{"warnings":{"106631000":[{"headline":"CDN","start":1,"end":2}]}}'
        )
        ga._dwd_warnapp_cache["ts"] = 0.0
        ga._dwd_warnapp_cache["warnings"] = {}
        warnings = ga.fetch_dwd_warnapp_warnings(force_refresh=True)
        self.assertIn("106631000", warnings)
        self.assertEqual(mock_get.call_args.args[0], ga.DWD_API_WARNINGS_URL)

    def test_merge_prefers_nina_then_dwd(self):
        nina = [
            {
                "id": "nina.1",
                "i18nTitle": {"de": "Amtliche WARNUNG vor GLÄTTE"},
                "payload": {"id": "nina.1", "data": {"area": "Kreis Fulda"}},
            }
        ]
        dwd = [
            ga._dwd_item_to_dashboard(
                "106631000",
                {
                    "headline": "Amtliche WARNUNG vor GLÄTTE",
                    "regionName": "Kreis Fulda",
                    "description": "Glätte",
                    "instruction": "",
                    "start": 1,
                    "end": 2,
                },
            ),
            ga._dwd_item_to_dashboard(
                "106631000",
                {
                    "headline": "Amtliche WARNUNG vor FROST",
                    "regionName": "Kreis Fulda",
                    "description": "Frost",
                    "instruction": "",
                    "start": 3,
                    "end": 4,
                },
            ),
        ]
        merged = ga.merge_alert_items(nina, dwd)
        self.assertEqual(len(merged), 2)
        self.assertEqual(ga._warning_id_from_item(merged[0]), "nina.1")
        self.assertIn("FROST", ga._alert_title(merged[1]))


class GlobalAlertFetchTest(unittest.TestCase):
    def setUp(self):
        ga._dwd_warnapp_cache["ts"] = 0.0
        ga._dwd_warnapp_cache["warnings"] = {}

    @patch("modules.globalalert.fetch_dwd_warnapp_warnings")
    @patch("modules.globalalert.fetch_nina_dashboard")
    def test_fetch_alerts_for_ars_uses_dwd_when_nina_empty(self, mock_nina, mock_dwd):
        mock_nina.return_value = []
        mock_dwd.return_value = {
            "106631000": [
                {
                    "headline": "Amtliche WARNUNG vor GLÄTTE",
                    "regionName": "Kreis Fulda",
                    "description": "Es besteht Glättegefahr.",
                    "instruction": "Vorsichtig fahren.",
                    "start": 100,
                    "end": 200,
                    "event": "GLÄTTE",
                }
            ]
        }
        items = ga.fetch_alerts_for_ars("066310000000")
        self.assertEqual(len(items), 1)
        self.assertEqual(ga._alert_provider(items[0]), "DWD")
        self.assertIn("GLÄTTE", ga._alert_title(items[0]))
        self.assertEqual(ga._fetch_warning_area(items[0]), "Kreis Fulda")

    @patch("modules.globalalert.fetch_dwd_warnapp_warnings")
    @patch("modules.globalalert.fetch_nina_dashboard")
    def test_get_nina_alerts_reads_configured_zones_only(self, mock_nina, mock_dwd):
        mock_nina.return_value = []
        mock_dwd.return_value = {
            "106631000": [
                {
                    "headline": "Amtliche WARNUNG vor GLÄTTE",
                    "regionName": "Kreis Fulda",
                    "description": "Glätte",
                    "instruction": "",
                    "start": 1,
                    "end": 2,
                }
            ],
            "106412000": [
                {
                    "headline": "Amtliche WARNUNG vor WINDBÖEN",
                    "regionName": "Stadt Frankfurt am Main",
                    "description": "Wind",
                    "instruction": "",
                    "start": 3,
                    "end": 4,
                }
            ],
        }
        with patch.object(
            ga,
            "myRegionalKeysDE",
            ["066310009009", "066310008008", "064120000000"],
        ):
            text = ga.get_nina_alerts()
        self.assertNotEqual(text, ga.NO_ALERTS)
        self.assertIn("GLÄTTE", text)
        self.assertIn("WINDBÖEN", text)
        # Duplicate Fulda Gemeinde keys collapse to one Kreis query + one alert line.
        self.assertEqual(text.count("GLÄTTE"), 1)


if __name__ == "__main__":
    unittest.main()
