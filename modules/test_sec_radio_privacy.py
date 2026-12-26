"""M18: Standorte über Funk – fremde Nodes gerundet, fuzzConfigLocation wirkt.

Run: python -m unittest modules.test_sec_radio_privacy
"""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from modules.test_sec_radio_helpers import FakeRadio, load_bot, load_system

sysmod = load_system()
bot = load_bot()

ME = 0x0A0B0C0D
OTHER = 0x0A0B0C0E


def _info(lat=50.123456, lon=8.654321):
    return {
        "in_db": True, "from_gps": True, "from_mesh_map": False,
        "lat": lat, "lon": lon, "altitude": None, "last_heard": None, "iface": 1,
    }


class LocTests(unittest.TestCase):
    def _loc(self, text, target):
        with FakeRadio(sysmod), patch.object(bot, "get_mesh_node_position_info", return_value=_info()), patch.object(
            bot, "resolve_mesh_node_target", return_value=(target, None)
        ), patch.object(bot, "get_name_from_number", return_value="ANNA"), patch.object(
            bot.my_settings, "location_enabled", True
        ):
            return bot.handle_loc(text, ME, 1, 0)

    def test_other_node_is_rounded_to_three_decimals(self):
        reply = self._loc("loc ANNA", OTHER)
        self.assertIn("50.123,8.654 GPS", reply)
        self.assertNotIn("50.1234", reply)
        self.assertNotIn("8.6543", reply)

    def test_own_position_is_unchanged(self):
        reply = self._loc("loc", ME)
        self.assertIn("50.123456,8.654321 GPS", reply)


class FuzzConfigLocationTests(unittest.TestCase):
    def setUp(self):
        self._patches = [
            patch.object(sysmod, "latitudeValue", 50.448437),
            patch.object(sysmod, "longitudeValue", 9.509123),
            patch.object(sysmod, "location_enabled", True),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()

    def test_place_and_locator_use_rounded_position(self):
        with patch.object(sysmod, "fuzz_config_location", True), patch(
            "modules.locationdata.get_place_name", return_value="Schlüchtern"
        ) as place:
            self.assertEqual(sysmod.bot_position_for_output(), (50.45, 9.51))
            self.assertEqual(sysmod.bot_place_name(), "Schlüchtern")
            place.assert_called_once_with(50.45, 9.51)
            import maidenhead as mh

            self.assertEqual(sysmod.bot_maidenhead(), mh.to_maiden(50.45, 9.51).upper())

    def test_switch_off_keeps_exact_position(self):
        with patch.object(sysmod, "fuzz_config_location", False), patch(
            "modules.locationdata.get_place_name", return_value="Schlüchtern"
        ) as place:
            sysmod.bot_place_name()
            place.assert_called_once_with(50.448437, 9.509123)

    def test_sentry_distance_text(self):
        with patch.object(sysmod, "fuzz_config_location", True):
            self.assertEqual(sysmod.sentry_distance_text(37.52), "~100m")
            self.assertEqual(sysmod.sentry_distance_text(249.9), "~200m")
            self.assertEqual(sysmod.sentry_distance_text(951.0), "~1000m")
        with patch.object(sysmod, "fuzz_config_location", False):
            self.assertEqual(sysmod.sentry_distance_text(37.52), "37.52m")

    def test_sentry_broadcast_has_no_exact_distance(self):
        sysmod._auto_alert_times.clear()
        sysmod.handleSentinel_loop = 0
        nodes = [{"id": 0x8300001, "latitude": 50.0, "longitude": 8.0, "distance": 437.21}]
        with FakeRadio(sysmod) as iface, patch.object(sysmod, "fuzz_config_location", True), patch.object(
            sysmod, "sentry_holdoff", 1
        ), patch.object(sysmod, "sentry_radius", 1000), patch.object(
            sysmod, "sentryIgnoreList", [""]
        ), patch.object(sysmod, "sentryWatchList", [""]), patch.object(
            sysmod, "enableSMTP", False
        ), patch.object(sysmod, "cmdShellSentryAlerts", False), patch.object(
            sysmod, "node_known_long_enough", return_value=True
        ), patch.object(sysmod, "get_name_from_number", return_value="N"), patch.object(
            sysmod, "get_closest_nodes", AsyncMock(return_value=nodes)
        ):
            asyncio.run(sysmod.handleSentinel(1))
        sysmod._auto_alert_times.clear()
        sysmod.handleSentinel_loop = 0
        self.assertEqual(len(iface.sent), 1)
        self.assertIn("at ~400m (INSIDE ZONE)", iface.texts[0])
        self.assertNotIn("437", iface.texts[0])


if __name__ == "__main__":
    unittest.main()
