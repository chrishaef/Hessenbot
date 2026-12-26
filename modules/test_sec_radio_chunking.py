"""H5: Antworten mit vielen Mehrbyte-Zeichen dürfen die Funkschnittstelle nicht abreißen.

Run: python -m unittest modules.test_sec_radio_chunking
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from modules.test_sec_radio_helpers import FakeRadio, load_system

sysmod = load_system()

BEE = "\U0001F41D"


def _as_list(result):
    return result if isinstance(result, list) else [result]


class ChunkerByteLimitTests(unittest.TestCase):
    def test_emoji_reply_short_in_chars_is_split_by_bytes(self):
        reply = "[#1] Willkommen\n[#2] " + BEE * 45 + "\n[#3] " + BEE * 44 + "x"
        self.assertLess(len(reply), sysmod.MESSAGE_CHUNK_SIZE)
        self.assertGreater(len(reply.encode()), 233)
        chunks = _as_list(sysmod.messageChunker(reply))
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk.encode("utf-8")), 200)
            self.assertLessEqual(len(chunk), sysmod.MESSAGE_CHUNK_SIZE)

    def test_no_character_is_torn_and_nothing_is_lost(self):
        body = "#12\nVon:abcd\n" + "ä" * 150 + " " + BEE * 120
        chunks = _as_list(sysmod.messageChunker(body))
        for chunk in chunks:
            self.assertLessEqual(len(chunk.encode("utf-8")), 200)
        joined = "".join(chunks)
        self.assertEqual(joined.count("ä"), 150)
        self.assertEqual(joined.count(BEE), 120)

    def test_ascii_behaviour_unchanged(self):
        self.assertEqual(sysmod.messageChunker("kurz"), "kurz")
        long_ascii = " ".join(["wort"] * 80)
        chunks = sysmod.messageChunker(long_ascii)
        self.assertIsInstance(chunks, list)
        self.assertEqual(" ".join(chunks), long_ascii)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), sysmod.MESSAGE_CHUNK_SIZE)

    def test_max_buffer_is_an_upper_bound(self):
        with patch.object(sysmod, "maxBuffer", 100):
            chunks = _as_list(sysmod.messageChunker("ö" * 300))
        for chunk in chunks:
            self.assertLessEqual(len(chunk.encode("utf-8")), 100)


class SendMessageKeepsInterfaceTests(unittest.TestCase):
    def _send(self, text, **kwargs):
        with FakeRadio(sysmod) as iface:
            ok = sysmod.send_message(text, 0, 12345, 1, **kwargs)
            retry = sysmod.retry_int1
        return ok, iface, retry

    def test_emoji_bbslist_reply_goes_out_in_small_packets(self):
        import modules.bbstools as bbs

        posts = [
            [1, "Willkommen", "Text", 1, "", 0, 0],
            [2, BEE * 45, "a", 2, "", 0, 0],
            [3, BEE * 44 + "x", "b", 2, "", 0, 0],
        ]
        with patch.object(bbs, "bbs_messages", posts):
            reply = bbs.bbs_list_messages()
        ok, iface, retry = self._send(reply)
        self.assertTrue(ok)
        self.assertFalse(retry, "Schnittstelle darf nicht zum Reconnect vorgemerkt werden")
        self.assertGreater(len(iface.sent), 1)
        for payload, _ in iface.sent:
            self.assertLessEqual(len(payload), 200)
        self.assertEqual("".join(iface.texts).count(BEE), 89)

    def test_non_ascii_bbsread_and_map_list(self):
        bbsread = "#7\nVon:beef\n" + "Grüße aus Hessen äöüß " * 20
        maplist = "Saved Locations (3 total):\n" + "\n".join(
            f"  • Ort{i} (50.12345, 8.12345) [🌐Public] - " + BEE * 40 for i in range(3)
        )
        for reply in (bbsread, maplist):
            ok, iface, retry = self._send(reply)
            self.assertTrue(ok)
            self.assertFalse(retry)
            for payload, _ in iface.sent:
                self.assertLessEqual(len(payload), 200)

    def test_oversized_unchunked_message_is_dropped_not_fatal(self):
        # maxBuffer höher als die Funkgrenze und Chunker ohne Wirkung: der Teil wird
        # verworfen, die Schnittstelle bleibt verbunden.
        with patch.object(sysmod, "maxBuffer", 5000), patch.object(
            sysmod, "messageChunker", lambda m: [m]
        ):
            ok, iface, retry = self._send("x" * 300, bypassChuncking=True)
        self.assertFalse(ok)
        self.assertFalse(retry)
        self.assertEqual(iface.sent, [])

    def test_connection_error_still_marks_interface(self):
        with FakeRadio(sysmod) as iface:
            def _boom(*_a, **_k):
                raise BrokenPipeError("Verbindung weg")

            iface.sendData = _boom
            ok = sysmod.send_message("hallo", 0, 12345, 1)
            self.assertFalse(ok)
            self.assertTrue(sysmod.retry_int1)


class BbsSubjectCapTests(unittest.TestCase):
    def test_subject_is_capped_in_chars_and_bytes(self):
        import modules.bbstools as bbs

        self.assertEqual(bbs.cap_bbs_subject("Hallo  Welt\nzweite"), "Hallo Welt zweite")
        self.assertEqual(len(bbs.cap_bbs_subject("a" * 200)), 60)
        capped = bbs.cap_bbs_subject(BEE * 45)
        self.assertLessEqual(len(capped.encode("utf-8")), 120)
        self.assertEqual(capped, BEE * 30)

    def test_post_stores_capped_subject(self):
        import modules.bbstools as bbs

        store = []
        with patch.object(bbs, "bbs_messages", store), patch.object(bbs, "save_bbsdb"):
            bbs.bbs_post_message(BEE * 45, "Text", 99)
        self.assertEqual(store[0][1], BEE * 30)


if __name__ == "__main__":
    unittest.main()
