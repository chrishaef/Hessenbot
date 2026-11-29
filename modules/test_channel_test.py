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

    def test_long_test_reply_is_qsl_cfm(self):
        for hop in ("3 Hops MQTT", "1 Hop MQTT", "2 Hops Gateway", "Direct", "2 Hops Relay:1A", "1 Hop", ""):
            out = self._fmt(hop, snr=9.5, rssi=-78)
            self.assertEqual(out, "QSL CFM - Chris")
            self.assertNotIn("\n", out)
            self.assertNotIn("🎙", out)
            self.assertNotIn("📍", out)
            self.assertNotIn("📶", out)

    def test_long_sender_truncated_to_one_packet(self):
        from modules.channel_test_reply import MAX_REPLY_BYTES, TEST_REPLY_PREFIX, build_test_reply

        for name in ("A" * 200, "Ünïcødé 🛰️ " * 20, "😀" * 80):
            out = build_test_reply(
                name,
                "Bad Homburg vor der Höhe im Hochtaunuskreis",
                "JO40FD",
                "2 Hops Relay:1A",
                -3.25,
                -104,
            )
            self.assertLessEqual(len(out.encode("utf-8")), MAX_REPLY_BYTES, name)
            self.assertTrue(out.startswith(TEST_REPLY_PREFIX))
            self.assertTrue(out.endswith("…"))
            self.assertNotIn("\n", out)
            self.assertNotIn("Bad Homburg", out)

    def test_short_sender_not_truncated(self):
        self.assertEqual(self._fmt("Direct", 9.5, -78), "QSL CFM - Chris")


if __name__ == "__main__":
    unittest.main()
