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
        self.assertTrue(ga.ONLINE_STATE["ok"])

    @patch("modules.globalalert.fetch_dwd_warnapp_warnings")
    @patch("modules.globalalert.fetch_nina_dashboard")
    def test_offline_sentence_when_dwd_fails_and_nina_is_empty(self, mock_nina, mock_dwd):
        mock_nina.return_value = []
        mock_dwd.side_effect = RuntimeError("dwd down")
        parts = ga.build_warning_messages_for_ars("066310000000", "Fulda")
        text = "\n".join(parts)
        self.assertIn(ga.WARNING_OFFLINE_MSG, text)
        self.assertNotIn(ga.WARNING_NONE_MSG, text)
        self.assertFalse(ga.ONLINE_STATE["ok"])

    @patch("modules.globalalert.fetch_dwd_warnapp_warnings")
    @patch("modules.globalalert.fetch_nina_dashboard")
    def test_none_sentence_when_nina_and_dwd_succeed_empty(self, mock_nina, mock_dwd):
        mock_nina.return_value = []
        mock_dwd.return_value = {}
        parts = ga.build_warning_messages_for_ars("066310000000", "Fulda")
        text = "\n".join(parts)
        self.assertIn(ga.WARNING_NONE_MSG, text)
        self.assertNotIn(ga.WARNING_OFFLINE_MSG, text)
        self.assertTrue(ga.ONLINE_STATE["ok"])

    def test_is_hessen_dwd_cell(self):
        self.assertTrue(ga.is_hessen_dwd_cell("106631000"))
        self.assertTrue(ga.is_hessen_dwd_cell("906633999"))
        self.assertFalse(ga.is_hessen_dwd_cell("107132000"))
        self.assertEqual(len(ga.HESSEN_KREIS_ARS), 26)

    def test_format_hessen_alert_summary_groups_titles(self):
        items = [
            ga._dwd_item_to_dashboard(
                "106631000",
                {
                    "headline": "Amtliche WARNUNG vor GLÄTTE",
                    "regionName": "Kreis Fulda",
                    "description": "a",
                    "instruction": "",
                    "start": 1,
                    "end": 2,
                },
            ),
            ga._dwd_item_to_dashboard(
                "106535000",
                {
                    "headline": "Amtliche WARNUNG vor GLÄTTE",
                    "regionName": "Vogelsbergkreis",
                    "description": "b",
                    "instruction": "",
                    "start": 1,
                    "end": 2,
                },
            ),
            ga._dwd_item_to_dashboard(
                "106412000",
                {
                    "headline": "Amtliche WARNUNG vor WINDBÖEN",
                    "regionName": "Stadt Frankfurt am Main",
                    "description": "c",
                    "instruction": "",
                    "start": 3,
                    "end": 4,
                },
            ),
        ]
        text = ga.format_hessen_alert_summary(items)
        self.assertIn("⚠️ Hessen:", text)
        self.assertIn("GLÄTTE", text)
        self.assertIn("2 Gebiete", text)
        self.assertIn("WINDBÖEN", text)
        self.assertIn("Frankfurt", text)

    @patch("modules.globalalert.fetch_hessen_alert_items")
    def test_get_nina_alerts_is_hessen_summary(self, mock_items):
        mock_items.return_value = [
            ga._dwd_item_to_dashboard(
                "106631000",
                {
                    "headline": "Amtliche WARNUNG vor FROST",
                    "regionName": "Kreis Fulda",
                    "description": "Frost",
                    "instruction": "",
                    "start": 1,
                    "end": 2,
                },
            )
        ]
        text = ga.get_nina_alerts()
        self.assertIn("Hessen", text)
        self.assertIn("FROST", text)
        self.assertIn("Fulda", text)

    def test_compact_warning_detail_strips_boilerplate(self):
        item = ga._dwd_item_to_dashboard(
            "106631000",
            {
                "headline": "Amtliche WARNUNG vor GLÄTTE",
                "regionName": "Kreis Fulda",
                "description": "Es besteht oberhalb 600 m Glättegefahr.",
                "instruction": "Hinweis auf: Rutschgefahr.\nHandlungsempfehlungen:\nVorsichtig fahren",
                "start": 1,
                "end": 2,
            },
        )
        detail = ga._compact_warning_detail(item)
        self.assertIn("600 m", detail)
        self.assertNotIn("Handlungsempfehlungen", detail)
        self.assertNotIn("Hinweis auf", detail)
        self.assertFalse(detail.startswith("Es besteht"))

    def test_compact_warning_detail_keeps_exposed_wind_speeds(self):
        item = ga._dwd_item_to_dashboard(
            "106631000",
            {
                "headline": "Amtliche WARNUNG vor WINDBÖEN",
                "description": (
                    "Es treten Windböen mit Geschwindigkeiten bis 60 km/h "
                    "(17 m/s, 33 kn, Bft 7) aus nordwestlicher Richtung auf. "
                    "In exponierten Lagen muss mit Sturmböen bis 70 km/h "
                    "(20 m/s, 38 kn, Bft 8) gerechnet werden."
                ),
                "instruction": "Handlungsempfehlungen:\nlose Gegenstände sichern",
                "start": 1,
                "end": 2,
            },
        )
        detail = ga._compact_warning_detail(item)
        self.assertIn("60 km/h", detail)
        self.assertIn("70 km/h", detail)
        self.assertIn("nordwestlicher Richtung", detail)
        self.assertNotIn("…", detail)

    def test_mowas_regional_alert_compacts_title_place_and_action(self):
        item = {
            "id": "mow.DE-HE-MR-W190-20261127-000",
            "i18nTitle": {
                "de": (
                    "Abkochempfehlung wegen einer Verunreinigung des Trinkwassers "
                    "- Biedenkopf-Dexbach und Engelbach"
                )
            },
            "payload": {
                "id": "mow.DE-HE-MR-W190-20261127-000",
                "data": {
                    "provider": "MOWAS",
                    "area": "Biedenkopf-Dexbach und Engelbach",
                    "description": (
                        "Aufgrund einer Störung ist das Trinkwasser verunreinigt, "
                        "deshalb wird empfohlen, das Wasser vor Verzehr abzukochen:\n"
                        "- Leitungswasser nur im abgekochten Zustand trinken!"
                    ),
                    "instruction": "Trinken Sie kein Leitungswasser.",
                },
            },
        }
        self.assertEqual(ga._alert_provider(item), "MoWaS")
        block = ga._format_warning_block(item, include_detail=True)
        self.assertIn("MoWaS", block)
        self.assertIn("Abkochempfehlung", block)
        self.assertIn("Trinkwasser", block)
        self.assertIn("Biedenkopf", block)
        self.assertIn("abkochen", block.casefold())
        self.assertNotIn("Verunreinigung des Trinkwassers - Biedenkopf", block)
        channel = ga._format_warning_block(item, include_detail=False)
        self.assertIn("·", channel)
        self.assertLessEqual(len(channel), 160)

    def test_bomb_and_outage_titles_stay_readable(self):
        bomb = {
            "id": "mow.DE-HE-X-1",
            "i18nTitle": {"de": "Kampfmittelbeseitigung - Musterstadt Nord"},
            "payload": {
                "id": "mow.DE-HE-X-1",
                "data": {
                    "provider": "MOWAS",
                    "area": "Musterstadt Nord",
                    "description": (
                        "Wegen Bombenfund ist ein Sperrgebiet eingerichtet. "
                        "Bitte meiden Sie den Bereich bis zur Freigabe."
                    ),
                },
            },
        }
        outage = {
            "id": "katwarn.demo.1",
            "i18nTitle": {"de": "Stromausfall - Ortsteil West"},
            "payload": {
                "id": "katwarn.demo.1",
                "data": {
                    "provider": "KATWARN",
                    "description": "In Ortsteil West besteht derzeit keine Stromversorgung.",
                },
            },
        }
        bomb_block = ga._format_warning_block(bomb, include_detail=True)
        outage_block = ga._format_warning_block(outage, include_detail=True)
        self.assertIn("Kampfmittelbeseitigung", bomb_block)
        self.assertIn("Musterstadt", bomb_block)
        self.assertIn("Sperrgebiet", bomb_block)
        self.assertEqual(ga._alert_provider(outage), "Katwarn")
        self.assertIn("Stromausfall", outage_block)
        self.assertIn("Stromversorgung", outage_block)

    @patch("modules.globalalert._fetch_warning_items")
    def test_build_warning_messages_omits_gps_note_and_packs(self, mock_items):
        mock_items.return_value = [
            ga._dwd_item_to_dashboard(
                "106631000",
                {
                    "headline": "Amtliche WARNUNG vor GLÄTTE",
                    "description": "Es besteht oberhalb 600 m Glättegefahr.",
                    "instruction": "Handlungsempfehlungen:\nVorsichtig fahren",
                    "start": 1,
                    "end": 2,
                },
            ),
            ga._dwd_item_to_dashboard(
                "106631000",
                {
                    "headline": "Amtliche WARNUNG vor FROST",
                    "description": "Es tritt oberhalb 600 m leichter Frost bis -1 °C auf.",
                    "instruction": "",
                    "start": 3,
                    "end": 4,
                },
                index=1,
            ),
        ]
        parts = ga.build_warning_messages(
            50.5, 9.2, from_gps=True, include_detail=True, source="gps"
        )
        blob = "\n".join(parts)
        self.assertNotIn("Standort bekannt", blob)
        self.assertIn("GLÄTTE", blob)
        self.assertIn("FROST", blob)
        self.assertLessEqual(len(parts), 2)
        channel = ga.build_warning_messages(
            50.5, 9.2, from_gps=True, include_detail=False, source="gps"
        )
        self.assertEqual(len(channel), 1)
        self.assertIn("GLÄTTE", channel[0])
        place = ga.build_warning_messages(
            50.5,
            9.2,
            from_gps=False,
            include_detail=False,
            source="arg-place",
            label="Fulda",
        )
        self.assertTrue(place[0].startswith("📍 Standort: Fulda"))


if __name__ == "__main__":
    unittest.main()
