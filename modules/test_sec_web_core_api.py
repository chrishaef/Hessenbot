#!/usr/bin/env python3
# Sicherheit (M6): Service-API und DM-Endpunkte senden nur an Einzelempfänger,
# nur über eingerichtete Kanäle/Interfaces und mit einem Sendebudget je Token.
# Run: python -m unittest modules.test_sec_web_core_api

from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from unittest import mock

import modules as modules_pkg
from modules import service_api as sapi
from modules.admin_web import create_app

TOKEN = "test-token-123"
HDR = {"Authorization": f"Bearer {TOKEN}"}

# modules/web_dashboard.py (und damit admin_mesh_chat) braucht Python 3.12.
_NEEDS_312 = unittest.skipIf(
    sys.version_info < (3, 12), "modules/admin_mesh_chat.py braucht Python 3.12 (Container-Lauf)"
)


def _chat_stub(resolve=(0x11223344, None), route_error=None):
    stub = types.SimpleNamespace()
    stub.default_mesh_interface = lambda: 1
    stub.default_mesh_channel = lambda: 2
    stub.resolve_dest_node = mock.Mock(return_value=resolve)
    stub.dm_route_error = mock.Mock(return_value=route_error)
    stub.send_mesh_message = mock.Mock(return_value=(True, "Nachricht gesendet."))
    return stub


class _ApiCase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        td = self._td.name
        sapi.configure(
            enabled=True, token_hash=sapi.hash_token(TOKEN), env_token="",
            log_dir=os.path.join(td, "logs"),
        )
        self.addCleanup(
            sapi.configure, enabled=False, token_hash="", env_token="",
            log_dir=os.path.join(td, "logs"),
        )
        self.addCleanup(sapi.clear_memory_logs)
        self.app = create_app(
            alert_path=os.path.join(td, "alert.txt"),
            news_path=os.path.join(td, "news.txt"),
            log_dir=os.path.join(td, "logs"),
            admin_username="admin",
            admin_password="test-password-xyz",
            secret_key="unit-test-secret-key-0123456789abcdef",
            users_db_path=os.path.join(td, "users.db"),
        )
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def use_chat(self, chat):
        """admin_mesh_chat ersetzen (sys.modules und Paket-Attribut, je nach Importstand)."""
        missing = object()
        old_mod = sys.modules.get("modules.admin_mesh_chat", missing)
        old_attr = getattr(modules_pkg, "admin_mesh_chat", missing)
        sys.modules["modules.admin_mesh_chat"] = chat
        modules_pkg.admin_mesh_chat = chat

        def restore():
            if old_mod is missing:
                sys.modules.pop("modules.admin_mesh_chat", None)
            else:
                sys.modules["modules.admin_mesh_chat"] = old_mod
            if old_attr is missing:
                if hasattr(modules_pkg, "admin_mesh_chat"):
                    delattr(modules_pkg, "admin_mesh_chat")
            else:
                modules_pkg.admin_mesh_chat = old_attr

        self.addCleanup(restore)
        return chat


class ServiceApiDmOnlyTests(_ApiCase):
    def test_broadcast_destination_is_refused_even_if_resolver_returns_it(self):
        for dest in (0xFFFFFFFF, 0, -1, 0x1FFFFFFFF):
            chat = self.use_chat(_chat_stub(resolve=(dest, None)))
            r = self.client.post(
                "/api/v1/dm", json={"node_id": "!ffffffff", "text": "an alle"}, headers=HDR
            )
            self.assertEqual(r.status_code, 400, dest)
            self.assertEqual(r.get_json()["error"], "dest_not_resolved")
            chat.send_mesh_message.assert_not_called()

    def test_caller_chosen_channel_is_validated(self):
        chat = self.use_chat(_chat_stub(route_error="Kanal 5 ist auf Interface 1 nicht eingerichtet."))
        r = self.client.post(
            "/api/v1/dm",
            json={"node_id": "!11223344", "text": "hi", "channel": 5},
            headers=HDR,
        )
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()["error"], "invalid_channel_or_interface")
        chat.dm_route_error.assert_called_once_with(1, 5)
        chat.send_mesh_message.assert_not_called()

        chat = self.use_chat(_chat_stub(route_error="Interface 3 ist nicht verbunden."))
        r = self.client.post(
            "/api/v1/dm",
            json={"node_id": "!11223344", "text": "hi", "interface": 3},
            headers=HDR,
        )
        self.assertEqual(r.status_code, 400)
        chat.dm_route_error.assert_called_once_with(3, 2)
        chat.send_mesh_message.assert_not_called()

    def test_known_channel_and_defaults_still_send(self):
        chat = self.use_chat(_chat_stub())
        r = self.client.post(
            "/api/v1/dm",
            json={"node_id": "!11223344", "text": "hi", "channel": 0, "interface": 1},
            headers=HDR,
        )
        self.assertEqual(r.status_code, 200)
        chat.send_mesh_message.assert_called_once_with(
            "hi", channel=0, interface=1, dest_node=0x11223344
        )
        r = self.client.post(
            "/api/v1/dm", json={"node_id": "!11223344", "text": "hi"}, headers=HDR
        )
        self.assertEqual(r.status_code, 200)
        chat.dm_route_error.assert_called_once()  # nur beim ersten, abweichenden Aufruf

    def test_send_budget_is_shared_by_all_client_ips(self):
        chat = self.use_chat(_chat_stub())
        codes = []
        for n in range(33):
            # Jede Anfrage von einer anderen Adresse: das Limit je IP greift nicht.
            hdr = dict(HDR)
            hdr["CF-Connecting-IP"] = f"198.51.100.{n + 1}"
            r = self.client.post(
                "/api/v1/dm", json={"node_id": "!11223344", "text": "hi"}, headers=hdr
            )
            codes.append(r.status_code)
        self.assertEqual(codes[:30], [200] * 30)
        self.assertEqual(codes[30:], [429] * 3)
        self.assertEqual(r.get_json()["error"], "send_budget_exceeded")
        self.assertGreaterEqual(int(r.headers["Retry-After"]), 1)
        self.assertEqual(chat.send_mesh_message.call_count, 30)

    def test_budget_window_slides(self):
        sapi.configure(enabled=True, token_hash=sapi.hash_token(TOKEN), env_token="", log_dir="logs")
        for _ in range(30):
            self.assertTrue(sapi.take_send_slot(now=100.0))
        self.assertFalse(sapi.take_send_slot(now=159.0))
        self.assertGreaterEqual(sapi.send_budget_retry_after(now=159.0), 1)
        self.assertTrue(sapi.take_send_slot(now=160.5))


@_NEEDS_312
class ResolveDestNodeTests(unittest.TestCase):
    """Der gemeinsame Auflöser von Service-API, ACP-Mesh-DM und Traceroute."""

    def setUp(self):
        from modules import admin_mesh_chat as chat
        from modules import admin_web_ops as ops

        self.chat = chat
        self.ops = ops
        sm = types.ModuleType("modules.system")
        sm.myNodeNum1 = 0x0A0B0C0D
        sm.myNodeNum2 = 777
        missing = object()
        old = sys.modules.get("modules.system", missing)
        sys.modules["modules.system"] = sm

        def restore():
            if old is missing:
                sys.modules.pop("modules.system", None)
            else:
                sys.modules["modules.system"] = old

        self.addCleanup(restore)

    def test_broadcast_zero_and_own_node_are_refused(self):
        for raw in (
            "4294967295", "!ffffffff", "!FFFFFFFF", "0", "!0", "!00000000",
            "99999999999", "!1ffffffff", "!-1", str(0x0A0B0C0D), "!0a0b0c0d",
        ):
            num, err = self.chat.resolve_dest_node(raw, 1)
            self.assertIsNone(num, raw)
            self.assertTrue(err, raw)

    def test_normal_node_ids_still_resolve(self):
        self.assertEqual(self.chat.resolve_dest_node("!11223344", 1), (0x11223344, None))
        self.assertEqual(self.chat.resolve_dest_node("287454020", 1), (287454020, None))
        # 777 ist nur der Platzhalter für nicht initialisierte Interfaces
        self.assertEqual(self.chat.resolve_dest_node("777", 1), (777, None))

    def test_name_lookup_cannot_yield_broadcast(self):
        rows = [
            {"num": 0xFFFFFFFF, "shortName": "ALL", "longName": "Alle", "node_id": "!ffffffff"},
            {"num": 0x11223344, "shortName": "ok", "longName": "Okay", "node_id": "!11223344"},
        ]
        with mock.patch.object(self.ops, "list_node_rows", return_value=(None, rows)):
            self.assertIsNone(self.chat.resolve_dest_node("ALL", 1)[0])
            self.assertEqual(self.chat.resolve_dest_node("ok", 1), (0x11223344, None))

    def test_dm_route_error(self):
        with mock.patch.object(self.ops, "iter_radio_interfaces", return_value=[1]), mock.patch.object(
            self.ops, "list_radio_channels", return_value=[{"number": 0}, {"number": 2}]
        ):
            self.assertIsNone(self.chat.dm_route_error(1, 2))
            self.assertTrue(self.chat.dm_route_error(1, 5))
            self.assertTrue(self.chat.dm_route_error(3, 2))


@_NEEDS_312
class AcpMeshSendTests(_ApiCase):
    """ACP: DM an die Rundrufadresse wird abgelehnt, der Kanal-Chat sendet weiter."""

    def _login(self):
        from modules import admin_web_auth as awa

        r = self.client.post("/admin", data={"username": "admin", "password": "test-password-xyz"})
        self.assertEqual(r.status_code, 302)
        with self.client.session_transaction() as sess:
            return awa.ensure_csrf_token(sess)

    def test_dm_to_broadcast_refused_channel_send_ok(self):
        from modules import admin_mesh_chat as chat

        token = self._login()
        with mock.patch.object(chat, "default_mesh_interface", return_value=1), mock.patch.object(
            chat, "send_mesh_message", return_value=(True, "Nachricht gesendet.")
        ) as send:
            r = self.client.post(
                "/api/admin/mesh/send",
                data={"text": "an alle", "kind": "dm", "dest_node": "!ffffffff", "csrf_token": token},
            )
            self.assertEqual(r.status_code, 400)
            send.assert_not_called()
            r = self.client.post(
                "/api/admin/mesh/send",
                data={"text": "hallo Kanal", "kind": "channel", "channel": "0", "csrf_token": token},
            )
            self.assertEqual(r.status_code, 200)
            send.assert_called_once()
            self.assertEqual(send.call_args.kwargs["dest_node"], 0)


@_NEEDS_312
class BbsDmFormTests(_ApiCase):
    """ACP „Neue BBS-DM“: weder Ziel noch Absender dürfen die Rundrufadresse sein."""

    def _post(self, **fields):
        from modules import admin_web_auth as awa

        with self.client.session_transaction() as sess:
            token = awa.ensure_csrf_token(sess)
        data = {"to_node": "!11223344", "from_node": "0", "body": "hallo", "csrf_token": token}
        data.update(fields)
        return self.client.post("/bbs/dm/new", data=data)

    def test_broadcast_target_and_sender_are_refused(self):
        import modules.bbstools as bbs

        r = self.client.post("/admin", data={"username": "admin", "password": "test-password-xyz"})
        self.assertEqual(r.status_code, 302)
        with mock.patch.object(bbs, "bbs_post_dm", return_value="DM gespeichert.") as post_dm:
            for bad in (
                {"to_node": "!ffffffff"},
                {"to_node": "4294967295"},
                {"to_node": "99999999999"},
                {"from_node": "4294967295"},
                {"from_node": "-5"},
            ):
                self.assertEqual(self._post(**bad).status_code, 302, bad)
                post_dm.assert_not_called()
            self.assertEqual(self._post().status_code, 302)
            post_dm.assert_called_once()
            self.assertEqual(post_dm.call_args.args[0], 0x11223344)
            self.assertEqual(self._post(from_node="287454021").status_code, 302)
            self.assertEqual(post_dm.call_count, 2)


try:  # braucht jsonschema (im CI vorhanden, lokal nur mit PYTHONPATH)
    from modules.test_warnhub import HubCase
    from modules.warnhub import hub as hub_module

    _HUB_OK = True
except Exception:  # pragma: no cover - lokale Minimalumgebung
    HubCase = unittest.TestCase  # type: ignore[assignment,misc]
    _HUB_OK = False


@unittest.skipUnless(_HUB_OK, "Warnspeicher nicht importierbar (jsonschema fehlt)")
class IngestBodyLimitTests(HubCase):
    """L9: das 1-MiB-Limit der App gilt nicht für den Ingest, der sein eigenes Limit hat."""

    CONFIG = {"max_request_bytes": 2 * 1024 * 1024}

    def setUp(self):
        super().setUp()
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        td = self._td.name
        self.app = create_app(
            alert_path=os.path.join(td, "alert.txt"),
            news_path=os.path.join(td, "news.txt"),
            log_dir=os.path.join(td, "logs"),
            admin_username="admin",
            admin_password="test-password-xyz",
            secret_key="unit-test-secret-key-0123456789abcdef",
            users_db_path=os.path.join(td, "users.db"),
        )
        self.app.config["TESTING"] = True
        hub_module.set_hub(self.hub)
        self.addCleanup(hub_module.set_hub, None)
        self.gateway = self.app.test_client()
        self.auth = {"Authorization": f"Bearer {self.tokens['gw-a']}"}

    def test_ingest_accepts_bodies_above_the_app_limit_up_to_its_own(self):
        self.assertEqual(self.hub.config.max_request_bytes, 2 * 1024 * 1024)
        between = b"x" * (1024 * 1024 + 4096)       # über dem App-Limit, unter dem Ingest-Limit
        r = self.gateway.post("/api/v1/warnings/ingest", data=between, headers=self.auth)
        self.assertEqual(r.status_code, 400)          # gelesen und als "kein JSON" abgelehnt
        too_big = b"x" * (2 * 1024 * 1024 + 1)
        r = self.gateway.post("/api/v1/warnings/ingest", data=too_big, headers=self.auth)
        self.assertEqual(r.status_code, 413)
        self.assertEqual(r.get_json()["limit"], 2 * 1024 * 1024)

    def test_other_routes_keep_the_app_limit(self):
        big = {"username": "admin", "password": "x" * (1024 * 1024 + 10)}
        self.assertEqual(self.gateway.post("/admin", data=big).status_code, 413)


if __name__ == "__main__":
    unittest.main()
