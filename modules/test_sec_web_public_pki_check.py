#!/usr/bin/env python3
# Sicherheit (H3-Zwilling, L8): /faq/pki-check hat ein wirksames Limit, vergleicht
# Node-Felder exakt und gibt keine Logzeilen heraus.
# Run: python -m pytest modules/test_sec_web_public_pki_check.py -q

from __future__ import annotations

import os
import tempfile
import unittest

from modules import web_faq_pki_check as pki

LOG = (
    "2026-12-20 08:15:42,123 | WARNING | System: PKI Routing Error Device:1 Channel:0 "
    "Reason:PKI_UNKNOWN_PUBKEY RequesterNode:2813308001 RequesterID:!a7b00061 "
    "RequesterShort:GEHM TargetNode:111 RequestId:1 Guidance:x\n"
    "2026-12-21 09:00:00,000 | WARNING | System: DM delivery failed (PKI) Device:1 "
    "To:GeheimName Node:424242 Reason:PKI_SEND_FAIL_PUBLIC_KEY RequestId:991 Guidance:y\n"
    "2026-12-22 10:30:00,000 | WARNING | System: DM delivery failed Device:1 "
    "To:!0192a3b4 Node:26387380 Reason:MAX_RETRANSMIT RequestId:17\n"
    "2026-12-23 11:00:00,000 | WARNING | System: DM delivery failed Device:1 "
    "To:Anderer Node:4242421 Reason:TIMEOUT RequestId:424242\n"
)


def _scan(node: str, text: str = LOG):
    with tempfile.TemporaryDirectory() as td:
        with open(os.path.join(td, "meshbot.log"), "w", encoding="utf-8") as fh:
            fh.write(text)
        return pki.scan_pki_log_for_node(node, td)


class MatchTests(unittest.TestCase):
    def test_short_number_does_not_match_inside_other_ids(self):
        # „1“ steckt in Device:1, RequestId:1, in Zeitstempeln und in fremden Node-IDs.
        for node in ("1", "11", "42", "2813308", "17", "991"):
            r = _scan(node)
            self.assertTrue(r["ok"], node)
            self.assertEqual(r["summary"], "no_hits", node)
            self.assertEqual(r["hits"], [], node)

    def test_request_id_is_not_a_node_field(self):
        r = _scan("424242")
        self.assertEqual(len(r["hits"]), 1)
        self.assertEqual(r["hits"][0]["reason"], "PKI_SEND_FAIL_PUBLIC_KEY")

    def test_exact_decimal_and_hex_fields_match_with_role(self):
        self.assertEqual(
            [(h["role"], h["reason"]) for h in _scan("111")["hits"]],
            [("Ziel", "PKI_UNKNOWN_PUBKEY")],
        )
        self.assertEqual(_scan("2813308001")["hits"][0]["role"], "Absender")
        self.assertEqual(_scan("!a7b00061")["hits"][0]["role"], "Absender")
        by_hex = _scan("!0192a3b4")["hits"]
        self.assertEqual([(h["role"], h["reason"]) for h in by_hex], [("Ziel (DM)", "MAX_RETRANSMIT")])
        self.assertEqual(_scan("26387380")["hits"], by_hex)

    def test_hits_carry_reason_role_and_time_only(self):
        r = _scan("424242")
        self.assertEqual(
            r["hits"],
            [{"reason": "PKI_SEND_FAIL_PUBLIC_KEY", "role": "Ziel (DM)", "time": "21.12.2026 09:00"}],
        )
        r["node_input"] = "424242"
        page = pki.render_pki_checker_html(r)
        self.assertIn("PKI_SEND_FAIL_PUBLIC_KEY", page)
        self.assertIn("21.12.2026 09:00", page)
        for leaked in ("GeheimName", "RequestId", "Guidance", "Device:1", "System:"):
            self.assertNotIn(leaked, page)

    def test_line_without_timestamp_still_counts(self):
        r = _scan("424242", "WARNING | System: PKI Routing Error Reason:PKI_FAILED TargetNode:424242\n")
        self.assertEqual(r["hits"], [{"reason": "PKI_FAILED", "role": "Ziel", "time": ""}])
        self.assertIn("Zeit unbekannt", pki.render_pki_checker_html({**r, "node_input": "424242"}))


def _make_app(td: str):
    from modules import admin_web as aw

    alert = os.path.join(td, "alert.txt")
    news = os.path.join(td, "news.txt")
    open(alert, "w", encoding="utf-8").write("x")
    open(news, "w", encoding="utf-8").write("y")
    os.makedirs(os.path.join(td, "logs"), exist_ok=True)
    app = aw.create_app(
        alert_path=alert,
        news_path=news,
        log_dir=os.path.join(td, "logs"),
        admin_username="admin",
        admin_password="test-password-xyz",
        secret_key="unit-test-secret-key-32bytes!!",
        users_db_path=os.path.join(td, "users.db"),
    )
    app.config["TESTING"] = True
    return app


class RouteTests(unittest.TestCase):
    def test_page_shows_no_log_line_and_limit_answers_429(self):
        with tempfile.TemporaryDirectory() as td:
            app = _make_app(td)
            with open(os.path.join(td, "logs", "meshbot.log"), "w", encoding="utf-8") as fh:
                fh.write(LOG)
            client = app.test_client()
            first = client.post("/faq/pki-check", data={"node_id": "424242"})
            self.assertEqual(first.status_code, 200)
            page = first.get_data(as_text=True)
            self.assertIn("PKI_SEND_FAIL_PUBLIC_KEY", page)
            self.assertNotIn("GeheimName", page)
            other = client.post("/faq/pki-check", data={"node_id": "1"}).get_data(as_text=True)
            self.assertNotIn("PKI_UNKNOWN_PUBKEY", other)
            self.assertNotIn("GEHM", other)
            codes = [
                client.post("/faq/pki-check", data={"node_id": "1"}).status_code
                for _ in range(19)
            ]
            # 20 je Minute: zwei oben, 18 weitere gehen durch, dann 429.
            self.assertEqual(codes[:18], [200] * 18)
            self.assertEqual(codes[18], 429)


if __name__ == "__main__":
    unittest.main()
