"""Unit tests for highfly OpenSky matching and alert formatting (#128)."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from modules.locationdata import (
    enrich_highfly_flight_info,
    format_highfly_alert,
    get_adsbdb_route,
    get_openskynetwork,
    parse_adsbdb_flightroute,
    select_nearest_opensky_aircraft,
)


def _state(
    icao24: str,
    callsign: str,
    country: str,
    lon: float,
    lat: float,
    baro: float | None,
    on_ground: bool,
    velocity: float | None,
    track: float | None,
    geo: float | None,
):
    """Minimal OpenSky state vector (indices 0–14)."""
    return [
        icao24,
        callsign,
        country,
        None,
        None,
        lon,
        lat,
        baro,
        on_ground,
        velocity,
        track,
        None,
        None,
        geo,
        "7000",
    ]


class TestSelectNearestOpensky(unittest.TestCase):
    def test_prefers_near_over_far_same_altitude(self):
        # Node near Frankfurt; far Qatar-like plane must lose to a local match.
        node_lat, node_lon, node_alt = 50.11, 8.68, 1800.0
        local = _state(
            "abc123", "DLH1A  ", "Germany", 8.70, 50.12, 1750, False, 150.0, 90.0, 1780
        )
        far = _state(
            "qtr999", "QTR7T  ", "Qatar", 9.20, 50.40, 1800, False, 155.0, 132.0, 1943
        )
        picked = select_nearest_opensky_aircraft(
            [far, local], node_lat, node_lon, node_alt
        )
        self.assertIsInstance(picked, dict)
        self.assertEqual(picked["icao24"], "abc123")
        self.assertEqual(picked["callsign"].strip(), "DLH1A")
        self.assertLess(picked["distance_km"], 5.0)

    def test_rejects_beyond_horizontal_limit(self):
        node_lat, node_lon, node_alt = 50.11, 8.68, 1800.0
        # ~55 km east — outside 20 km max even if altitude matches.
        far = _state(
            "far001", "FAR1   ", "Germany", 9.45, 50.11, 1800, False, 100.0, 0.0, 1800
        )
        self.assertFalse(
            select_nearest_opensky_aircraft([far], node_lat, node_lon, node_alt)
        )

    def test_rejects_altitude_outside_window(self):
        node_lat, node_lon, node_alt = 50.11, 8.68, 1800.0
        low = _state(
            "low001", "LOW1   ", "Germany", 8.69, 50.11, 200, False, 50.0, 0.0, 200
        )
        self.assertFalse(
            select_nearest_opensky_aircraft([low], node_lat, node_lon, node_alt)
        )

    def test_rejects_on_ground(self):
        node_lat, node_lon, node_alt = 50.11, 8.68, 1800.0
        gnd = _state(
            "gnd001", "GND1   ", "Germany", 8.69, 50.11, 1800, True, 0.0, 0.0, 1800
        )
        self.assertFalse(
            select_nearest_opensky_aircraft([gnd], node_lat, node_lon, node_alt)
        )

    def test_single_aircraft_still_filtered(self):
        # Regression: old code returned the only aircraft without distance/alt checks.
        node_lat, node_lon, node_alt = 50.11, 8.68, 1800.0
        alone = _state(
            "qtr999", "QTR7T  ", "Qatar", 9.20, 50.40, 1800, False, 155.0, 132.0, 1943
        )
        self.assertFalse(
            select_nearest_opensky_aircraft([alone], node_lat, node_lon, node_alt)
        )

    def test_prefer_icao24_within_score_budget(self):
        node_lat, node_lon, node_alt = 50.11, 8.68, 1800.0
        a = _state(
            "aaa111", "AAA1   ", "Germany", 8.69, 50.115, 1790, False, 120.0, 10.0, 1790
        )
        b = _state(
            "bbb222", "BBB2   ", "Germany", 8.685, 50.112, 1800, False, 110.0, 20.0, 1800
        )
        # Without preference, b is slightly closer; with prefer aaa111 still wins.
        picked = select_nearest_opensky_aircraft(
            [a, b], node_lat, node_lon, node_alt, prefer_icao24="aaa111"
        )
        self.assertEqual(picked["icao24"], "aaa111")

    def test_prefer_icao24_outside_budget_returns_best(self):
        # W1 regression: preferred ~14 km must not beat a near aircraft (~0.8 km).
        node_lat, node_lon, node_alt = 50.11, 8.68, 1800.0
        preferred = _state(
            "aaa111",
            "AAA1   ",
            "Germany",
            8.875,
            50.11,
            1800,
            False,
            120.0,
            10.0,
            1800,
        )
        better = _state(
            "bbb222",
            "BBB2   ",
            "Germany",
            8.69,
            50.115,
            1800,
            False,
            110.0,
            20.0,
            1800,
        )
        picked = select_nearest_opensky_aircraft(
            [preferred, better],
            node_lat,
            node_lon,
            node_alt,
            prefer_icao24="aaa111",
        )
        self.assertEqual(picked["icao24"], "bbb222")
        self.assertLess(picked["distance_km"], 5.0)


class TestFormatHighflyAlert(unittest.TestCase):
    def test_format_with_flight_kmh_and_land(self):
        msg = format_highfly_alert(
            "NODE",
            "!4ef0abcd",
            1778,
            {
                "callsign": "QTR7T",
                "geo_altitude": 1943,
                "velocity": 155,  # m/s → 558 km/h
                "true_track": 132,
                "origin_country": "Qatar",
            },
        )
        self.assertIn("🚀 High Altitude Detected!", msg)
        self.assertIn("NODE !4ef0abcd", msg)
        self.assertIn("Alt:5,833ft/1,778m", msg)
        self.assertIn("QTR7T", msg)
        self.assertIn("Vel:558km/h", msg)
        self.assertIn("Heading:132°", msg)
        self.assertIn("Land:Qatar", msg)
        self.assertNotIn("m/s", msg)
        # No adsbdb route attached → no From/To
        self.assertNotIn("From:", msg)
        self.assertNotIn("To:", msg)

    def test_format_with_adsbdb_route(self):
        msg = format_highfly_alert(
            "NODE",
            "!4ef0abcd",
            1778,
            {
                "callsign": "DLH400",
                "geo_altitude": 10000,
                "velocity": 220,
                "true_track": 280,
                "origin_country": "Germany",
                "route_from": "FRA",
                "route_to": "JFK",
            },
        )
        self.assertIn("Land:Germany", msg)
        self.assertIn("From:FRA To:JFK", msg)

    def test_format_without_flight(self):
        msg = format_highfly_alert("AB12", "!12345678", 2100, None)
        self.assertIn("AB12 !12345678", msg)
        self.assertNotIn("Detected near", msg)

    def test_hex_fallback_when_short_is_hex(self):
        msg = format_highfly_alert("!12345678", "!12345678", 2100, None)
        self.assertIn("!12345678 Alt:", msg)
        # Avoid duplicating the same hex as short + id
        self.assertEqual(msg.count("!12345678"), 1)


class TestAdsbdbRoute(unittest.TestCase):
    def test_parse_prefers_iata(self):
        payload = {
            "response": {
                "flightroute": {
                    "origin": {
                        "iata_code": "FRA",
                        "icao_code": "EDDF",
                    },
                    "destination": {
                        "iata_code": "TXL",
                        "icao_code": "EDDT",
                    },
                }
            }
        }
        self.assertEqual(
            parse_adsbdb_flightroute(payload), {"from": "FRA", "to": "TXL"}
        )

    def test_parse_falls_back_to_icao(self):
        payload = {
            "response": {
                "flightroute": {
                    "origin": {"icao_code": "EDDF"},
                    "destination": {"icao_code": "EDDT"},
                }
            }
        }
        self.assertEqual(
            parse_adsbdb_flightroute(payload), {"from": "EDDF", "to": "EDDT"}
        )

    def test_parse_incomplete_returns_none(self):
        self.assertIsNone(
            parse_adsbdb_flightroute(
                {"response": {"flightroute": {"origin": {"iata_code": "FRA"}}}}
            )
        )
        self.assertIsNone(parse_adsbdb_flightroute({"response": "unknown callsign"}))

    @patch("modules.locationdata.requests.get")
    def test_get_adsbdb_route_ok(self, mock_get):
        resp = MagicMock()
        resp.status_code = 200
        resp.ok = True
        resp.json.return_value = {
            "response": {
                "flightroute": {
                    "origin": {"iata_code": "FRA", "icao_code": "EDDF"},
                    "destination": {"iata_code": "TXL", "icao_code": "EDDT"},
                }
            }
        }
        mock_get.return_value = resp
        self.assertEqual(get_adsbdb_route(" dlh1a "), {"from": "FRA", "to": "TXL"})
        url = mock_get.call_args[0][0]
        self.assertIn("/v0/callsign/DLH1A", url)

    @patch("modules.locationdata.requests.get")
    def test_get_adsbdb_route_unknown_or_bad_callsign(self, mock_get):
        self.assertIsNone(get_adsbdb_route(None))
        self.assertIsNone(get_adsbdb_route("N/A"))
        self.assertIsNone(get_adsbdb_route("  "))
        mock_get.assert_not_called()

        resp = MagicMock()
        resp.status_code = 404
        resp.ok = False
        mock_get.return_value = resp
        self.assertIsNone(get_adsbdb_route("ZZZZ999"))

    @patch("modules.locationdata.get_adsbdb_route")
    def test_enrich_adds_route_without_persisting_side_effects(self, mock_route):
        mock_route.return_value = {"from": "FRA", "to": "TXL"}
        info = {"callsign": "DLH400", "origin_country": "Germany"}
        enriched = enrich_highfly_flight_info(info)
        self.assertEqual(enriched["route_from"], "FRA")
        self.assertEqual(enriched["route_to"], "TXL")
        # Original dict not mutated (shallow copy)
        self.assertNotIn("route_from", info)


class TestGetOpenskyNetworkHttp(unittest.TestCase):
    @patch("modules.locationdata.requests.get")
    def test_get_openskynetwork_uses_selector(self, mock_get):
        node_lat, node_lon, node_alt = 50.11, 8.68, 1800.0
        local = _state(
            "abc123", "DLH1A  ", "Germany", 8.70, 50.12, 1750, False, 150.0, 90.0, 1780
        )
        resp = MagicMock()
        resp.ok = True
        resp.json.return_value = {"states": [local]}
        mock_get.return_value = resp
        out = get_openskynetwork(node_lat, node_lon, node_altitude=node_alt)
        self.assertIsInstance(out, dict)
        self.assertEqual(out["icao24"], "abc123")
        mock_get.assert_called_once()
        url = mock_get.call_args[0][0]
        self.assertIn("lamin=", url)
        # Tighter box than legacy 0.45°
        self.assertIn("lamin=49.91", url)


if __name__ == "__main__":
    unittest.main()
