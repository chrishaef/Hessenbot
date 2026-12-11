# Unit tests for Channel-Test modes (parse/serialize) and the `test` reply formatter.
import os
import sys
import unittest
from unittest import mock

parent_path = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, parent_path)


class _ConfigTemplateCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._cfg = os.path.join(parent_path, "config.ini")
        cls._had_cfg = None
        if os.path.isfile(cls._cfg):
            with open(cls._cfg, "rb") as f:
                cls._had_cfg = f.read()
        with open(os.path.join(parent_path, "config.template"), "rb") as src, open(cls._cfg, "wb") as dst:
            dst.write(src.read())

    @classmethod
    def tearDownClass(cls):
        if cls._had_cfg is None:
            try:
                os.remove(cls._cfg)
            except OSError:
                pass
        else:
            with open(cls._cfg, "wb") as f:
                f.write(cls._had_cfg)


class TestChannelTestModes(_ConfigTemplateCase):
    def setUp(self):
        import modules.settings as st

        self.st = st

    def test_parse_new_format(self):
        m = self.st.parse_channel_test_modes("1=long,2=react:📡:mqtt=☁️,3=react:✅:mqtt=🌐:hops")
        self.assertEqual(m["1"], ("long", "", False, ""))
        self.assertEqual(m["2"], ("react", "📡", False, "☁️"))
        self.assertEqual(m["3"], ("react", "✅", True, "🌐"))

    def test_parse_legacy_keeps_funk_emoji_and_defaults_mqtt(self):
        m = self.st.parse_channel_test_modes("2=react:👍,3=react:✅:hops,4=react")
        self.assertEqual(m["2"], ("react", "👍", False, "☁️"))
        self.assertEqual(m["3"], ("react", "✅", True, "☁️"))
        self.assertEqual(m["4"], ("react", "📡", False, "☁️"))

    def test_parse_rejects_unknown_emoji(self):
        m = self.st.parse_channel_test_modes("2=react:🍕:mqtt=🍔")
        self.assertEqual(m["2"], ("react", "📡", False, "☁️"))

    def test_serialize_roundtrip(self):
        modes = {
            "1": ("long", "", False, ""),
            "2": ("react", "📡", False, "☁️"),
            "10": ("react", "👍", True, "🛜"),
        }
        raw = self.st.serialize_channel_test_modes(modes)
        self.assertEqual(raw, "1=long,2=react:📡:mqtt=☁️,10=react:👍:mqtt=🛜:hops")
        self.assertEqual(self.st.parse_channel_test_modes(raw), modes)

    def test_serialize_accepts_short_tuples(self):
        raw = self.st.serialize_channel_test_modes({"2": ("react", "👍", True)})
        self.assertEqual(raw, "2=react:👍:mqtt=☁️:hops")

    def test_channel_test_mode_lookup(self):
        patcher = mock.patch.object(self.st, "channel_test_modes", "2=react:📡:mqtt=☁️", create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.assertEqual(self.st.channel_test_mode(2), ("react", "📡", False, "☁️"))
        self.assertEqual(self.st.channel_test_mode(5), ("long", "", False, ""))

    def test_emoji_for_transport(self):
        self.assertEqual(self.st.channel_test_emoji_for("📡", "☁️", False), "📡")
        self.assertEqual(self.st.channel_test_emoji_for("📡", "☁️", True), "☁️")
        self.assertEqual(self.st.channel_test_emoji_for("", "", True), "☁️")
        self.assertEqual(self.st.channel_test_emoji_for("", "", False), "📡")


class TestFormatTestReply(unittest.TestCase):
    def _fmt(self, hop, snr=0, rssi=0):
        from modules.channel_test_reply import build_test_reply

        return build_test_reply("Chris", "Wiesbaden", "JO40FD", hop, snr, rssi)

    def test_mqtt_multi_hop_without_signal(self):
        self.assertEqual(
            self._fmt("3 Hops MQTT"),
            "🎙 QSL - Chris\n📍 Wiesbaden · JO40FD\n☁️ MQTT · 3 Hops",
        )

    def test_mqtt_direct_without_signal(self):
        self.assertEqual(
            self._fmt("MQTT"),
            "🎙 QSL - Chris\n📍 Wiesbaden · JO40FD\n☁️ MQTT · direkt",
        )

    def test_mqtt_with_signal_values_shows_line(self):
        out = self._fmt("1 Hop MQTT", snr=7.5, rssi=-90)
        self.assertTrue(out.endswith("☁️ MQTT · 1 Hop\n📶 SNR 7.5 dB · RSSI -90 dBm"))

    def test_gateway_counts_as_mqtt(self):
        self.assertIn("☁️ MQTT · 2 Hops", self._fmt("2 Hops Gateway"))

    def test_direct_lora(self):
        self.assertEqual(
            self._fmt("Direct", snr=9.5, rssi=-78),
            "🎙 QSL - Chris\n📍 Wiesbaden · JO40FD\n📡 Funk · direkt\n📶 SNR 9.5 dB · RSSI -78 dBm",
        )

    def test_lora_with_hops_and_relay_suffix(self):
        out = self._fmt("2 Hops Relay:1A", snr=-3.25, rssi=-104)
        self.assertIn("📡 Funk · 2 Hops", out)
        self.assertIn("📶 SNR -3.2 dB · RSSI -104 dBm", out)

    def test_funk_with_mqtt_on_path(self):
        out = self._fmt("3 Hops viaMQTT", snr=5.0, rssi=-95)
        self.assertIn("📡 Funk & ☁️ MQTT · 3 Hops", out)
        self.assertIn("📶 SNR 5 dB · RSSI -95 dBm", out)
        self.assertEqual(
            self._fmt("Direct viaMQTT"),
            "🎙 QSL - Chris\n📍 Wiesbaden · JO40FD\n📡 Funk & ☁️ MQTT · direkt",
        )

    def test_lora_snr_missing_keeps_rssi(self):
        out = self._fmt("2 Hops", snr=0, rssi=-104)
        self.assertTrue(out.endswith("📶 RSSI -104 dBm"))

    def test_lora_signal_missing_omits_line(self):
        out = self._fmt("1 Hop")
        self.assertEqual(out, "🎙 QSL - Chris\n📍 Wiesbaden · JO40FD\n📡 Funk · 1 Hop")

    def test_lora_unknown_hops(self):
        self.assertIn("\n📡 Funk\n", self._fmt("", snr=5, rssi=-80))

    def test_long_sender_truncated_to_one_packet(self):
        from modules.channel_test_reply import MAX_REPLY_BYTES, build_test_reply

        for name in ("A" * 39, "Ünïcødé 🛰️ " * 4, "😀" * 20):
            out = build_test_reply(name, "Bad Homburg vor der Höhe im Hochtaunuskreis", "JO40FD", "2 Hops Relay:1A", -3.25, -104)
            self.assertLessEqual(len(out.encode("utf-8")), MAX_REPLY_BYTES, name)
            self.assertLess(len(out), 160)
            first = out.split("\n")[0]
            self.assertTrue(first.startswith("🎙 QSL - "))
            self.assertTrue(first.endswith("…"))
            self.assertIn("\n📍 Bad Homburg vor der Höhe im Hochtaunuskreis · JO40FD\n📡 Funk · 2 Hops\n📶 SNR -3.2 dB", out)

    def test_short_sender_not_truncated(self):
        self.assertTrue(self._fmt("Direct", 9.5, -78).startswith("🎙 QSL - Chris\n"))

    def test_fits_single_packet(self):
        out = self._fmt("Direct", snr=9.5, rssi=-78)
        self.assertLess(len(out.encode("utf-8")), 160)


class TestCommandsPageReplyOverview(_ConfigTemplateCase):
    def test_rows_follow_channel_settings(self):
        import modules.settings as st
        from modules import web_commands_help as wch

        channels = [
            {"number": 0, "label": "LongFast"},
            {"number": 1, "label": "MeshHessen"},
            {"number": 2, "label": "Regional"},
            {"number": 3, "label": "Privat"},
        ]
        with mock.patch.multiple(
            st,
            publicChannel=0,
            ignoreDefaultChannel=True,
            ignoreChannels=["3"],
            useDMForResponse=True,
            channel_test_enabled=True,
            channel_test_channels=["0", "2"],
            channel_test_modes="0=react:👍:mqtt=🌐:hops",
        ):
            rows = {r[0]: r for r in wch._channel_reply_rows(channels)}

        long_fast = rows["<strong>LongFast</strong>"]
        self.assertNotIn("Befehle", long_fast[1])
        self.assertIn("Emoji-Reaktion", long_fast[1])
        self.assertIn("👍 (Funk) / 🌐 (MQTT) + Hop-Zahl", long_fast[2])

        mesh = rows["<strong>MeshHessen</strong>"]
        self.assertIn("Antwort per <strong>DM</strong>", mesh[1])
        self.assertNotIn("test", mesh[1])

        regional = rows["<strong>Regional</strong>"]
        self.assertIn("DM", regional[1])
        self.assertIn("Langantwort", regional[1])

        self.assertIn("nicht überwacht", rows["<strong>Privat</strong>"][1])

    def test_channel_reply_when_dm_only_off(self):
        import modules.settings as st
        from modules import web_commands_help as wch

        with mock.patch.multiple(
            st,
            publicChannel=0,
            ignoreDefaultChannel=False,
            ignoreChannels=[""],
            useDMForResponse=False,
            antiSpam=True,
            channel_test_enabled=False,
        ):
            rows = wch._channel_reply_rows(
                [{"number": 0, "label": "LongFast"}, {"number": 1, "label": "MeshHessen"}]
            )
        self.assertIn("per <strong>DM</strong>", rows[0][1])
        self.assertIn("im <strong>Kanal</strong>", rows[1][1])


if __name__ == "__main__":
    unittest.main()
