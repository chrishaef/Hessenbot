#!/usr/bin/env python3
# Sicherheit (K1): Daten dürfen in ACP-Seiten nie Jinja-Vorlagentext werden.
# Jede betroffene Seite wird mit ``{{…}}`` und ``{% x`` in Node-Namen, BBS-Texten,
# Group-DM, Umfragen, Logzeilen, Zeitplan-Feldern und Config-Werten gerendert.
# Run: python -m unittest modules.test_sec_web_core_ssti

from __future__ import annotations

import ast
import datetime
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parents[1]

# Wird der Text als Vorlage ausgewertet, steht 49 bzw. 9876616 auf der Seite (oder die
# Seite scheitert an ``{% x`` mit 500); bleibt er Text, kommt er wörtlich zurück.
PAYLOAD = "{{7*7}} {{1234577*8}} {% x"
EVALUATED = "9876616"


# modules/web_dashboard.py (und damit admin_mesh_chat) braucht Python 3.12.
_NEEDS_312 = unittest.skipIf(
    sys.version_info < (3, 12), "modules/web_dashboard.py braucht Python 3.12 (Container-Lauf)"
)


def _stub_system_module() -> types.ModuleType:
    """Ersatz für modules.system: der echte Import baut eine Funkverbindung auf."""
    mod = types.ModuleType("modules.system")
    mod.format_channel_label = lambda channel, iface=1: PAYLOAD
    mod.get_name_from_number = lambda num, kind="short", iface=1: PAYLOAD
    for i in range(1, 10):
        setattr(mod, f"interface{i}_enabled", False)
        setattr(mod, f"interface{i}", None)
        setattr(mod, f"myNodeNum{i}", 777)
    return mod


class _AcpCase(unittest.TestCase):
    SECRET_KEY = "unit-test-secret-key-0123456789abcdef"

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self._cwd = os.getcwd()
        os.chdir(self._tmpdir.name)
        self.addCleanup(os.chdir, self._cwd)
        os.makedirs("data", exist_ok=True)
        os.makedirs("logs", exist_ok=True)
        shutil.copy(str(_REPO_ROOT / "config.template"), "config.ini")

        # Bot-Verzeichnis = Temp-Ordner: die Text-Editoren arbeiten nur unter <Bot>/data/.
        # Das Logging vorher laden, sonst legt es seine Datei im Temp-Ordner an.
        import modules.log  # noqa: F401
        from modules import paths

        root_patch = mock.patch.object(paths, "_REPO_ROOT", self._tmpdir.name)
        root_patch.start()
        self.addCleanup(root_patch.stop)

        # Nur diesen einen Eintrag tauschen (patch.dict würde beim Aufräumen alle
        # inzwischen importierten Module wieder entfernen).
        self._real_system = sys.modules.get("modules.system")
        sys.modules["modules.system"] = _stub_system_module()
        self.addCleanup(self._restore_system_module)

        from modules import admin_web_ops as ops
        from modules.admin_web import create_app

        self.ops = ops
        for name, value in (
            ("iter_radio_interfaces", [1]),
            ("list_radio_channels", [{"number": 0, "label": PAYLOAD}]),
        ):
            p = mock.patch.object(ops, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)

        self.alert_path = os.path.join(self._tmpdir.name, "data", "alert.txt")
        self.news_path = os.path.join(self._tmpdir.name, "data", "news.txt")
        self.log_dir = os.path.join(self._tmpdir.name, "logs")
        self.app = create_app(
            alert_path=self.alert_path,
            news_path=self.news_path,
            log_dir=self.log_dir,
            admin_username="admin",
            admin_password="demopass99",
            secret_key=self.SECRET_KEY,
            users_db_path=os.path.join(self._tmpdir.name, "data", "web_users.db"),
        )
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        r = self.client.post("/admin", data={"username": "admin", "password": "demopass99"})
        self.assertEqual(r.status_code, 302)

    def _restore_system_module(self):
        if self._real_system is None:
            sys.modules.pop("modules.system", None)
        else:
            sys.modules["modules.system"] = self._real_system

    def assert_literal(self, path: str) -> str:
        r = self.client.get(path)
        text = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200, f"{path}: {r.status_code}")
        self.assertIn("{{7*7}} {{1234577*8}} {% x", text, path)
        self.assertNotIn(EVALUATED, text, path)
        return text


class AcpPagesDoNotEvaluateDataTests(_AcpCase):
    def test_log_view_and_list(self):
        with open(os.path.join(self.log_dir, "meshbot.log"), "w", encoding="utf-8") as f:
            f.write(f"2026-12-26 10:00:00,000 |  WARNING | Ignoring DM: {PAYLOAD}\n")
        self.assert_literal("/view/meshbot.log")
        r = self.client.get("/logs")
        self.assertEqual(r.status_code, 200)

    def test_alert_text_editor(self):
        with open(self.alert_path, "w", encoding="utf-8") as f:
            f.write(PAYLOAD)
        self.assert_literal("/alert-text")

    def test_bbs_read(self):
        import modules.bbstools as bbs

        with mock.patch.object(
            bbs, "bbs_messages", [[1, PAYLOAD, PAYLOAD, 4711, "2026-12-10 12:00:00", 0, 0]]
        ), mock.patch.object(bbs, "bbs_party_display_label", return_value=PAYLOAD):
            text = self.assert_literal("/bbs/read/1")
        self.assertEqual(text.count("{{7*7}}"), 3)  # Betreff, Absender, Text

    def test_bbs_dm_read(self):
        import modules.bbstools as bbs

        rows = [
            {"to": 1, "from": 2, "body": "x"},
            {"to": 4711, "from": 4712, "body": PAYLOAD, "msg_id": PAYLOAD},
        ]
        with mock.patch.object(bbs, "bbs_dm", rows), mock.patch.object(
            bbs, "bbs_party_display_label", return_value=PAYLOAD
        ):
            self.assert_literal("/bbs/dm/read/1")
        r = self.client.get("/bbs/dm/new")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("url_for", r.get_data(as_text=True))

    def test_group_dm_detail_pages(self):
        import modules.bbstools as bbs
        from modules import bbs_group_dm as gdm

        group = {
            "id": "g1",
            "state": PAYLOAD,
            "body": PAYLOAD,
            "recipients": [
                {
                    "to": 4711,
                    "state": "queued",
                    "history": [{"at": 0, "state": "queued", "note": PAYLOAD}],
                }
            ],
        }
        with mock.patch.object(gdm, "get_group_dm", return_value=group), mock.patch.object(
            bbs, "bbs_party_display_label", return_value=PAYLOAD
        ):
            text = self.assert_literal("/bbs/group-dm/g1")
            self.assertNotIn("url_for", text)
            self.assert_literal("/bbs/group-dm/g1/node/4711")

    @_NEEDS_312
    def test_group_dm_compose_page(self):
        from modules import admin_mesh_chat as chat

        with mock.patch.object(
            chat, "list_send_targets", return_value=(None, [{"num": 1, "label": PAYLOAD}])
        ), mock.patch.object(chat, "default_mesh_interface", return_value=1):
            self.assert_literal("/group-dm")

    def test_poll_view(self):
        import modules.bbstools as bbs
        import modules.polls as polls

        poll = {
            "id": 1,
            "title": PAYLOAD,
            "question": PAYLOAD,
            "options": [PAYLOAD, "Nein"],
            "votes": {"0": [4711]},
            "created": PAYLOAD,
            "active": True,
        }
        with mock.patch.object(polls, "get_poll", return_value=poll), mock.patch.object(
            polls, "list_polls", return_value=[poll]
        ), mock.patch.object(bbs, "bbs_party_display_label", return_value=PAYLOAD):
            self.assert_literal("/umfragen/1")
            self.assert_literal("/umfragen")
        self.assertEqual(self.client.get("/umfragen/new").status_code, 200)

    def test_motd_and_news_schedule_fields(self):
        import modules.settings as st

        with open(self.news_path, "w", encoding="utf-8") as f:
            f.write(PAYLOAD)
        values = {
            "MOTD": PAYLOAD,
            "motd_broadcast_mode": PAYLOAD,
            "motd_broadcast_interval": PAYLOAD,
            "motd_broadcast_time": PAYLOAD,
            "news_broadcast_mode": PAYLOAD,
            "news_broadcast_interval": PAYLOAD,
            "news_broadcast_time": PAYLOAD,
        }
        with mock.patch.multiple(st, **values):
            text = self.assert_literal("/motd")
            self.assertGreaterEqual(text.count("{{7*7}}"), 3)  # Text, Intervall, Uhrzeit
            text = self.assert_literal("/news")
            self.assertGreaterEqual(text.count("{{7*7}}"), 3)

    def test_scheduler_page(self):
        import modules.settings as st

        values = {
            "schedulerMessage": PAYLOAD,
            "schedulerValue": PAYLOAD,
            "schedulerInterval": PAYLOAD,
            "schedulerTime": PAYLOAD,
        }
        with mock.patch.multiple(st, **values):
            self.assert_literal("/scheduler")

    def test_settings_page_shows_config_values_literally(self):
        import modules.settings as st

        # ``%`` vertrüge die Interpolation des Parsers nicht, deshalb hier ``{#`` statt
        # ``{%``: ein offener Jinja-Kommentar ließe die Seite ebenfalls mit 500 enden.
        value = "{{7*7}} {{1234577*8}} {# x"
        with open("config.ini", encoding="utf-8") as f:
            text = f.read()
        self.assertIn("\nmotd = ", text)
        head, _sep, rest = text.partition("\nmotd = ")
        rest = rest.split("\n", 1)[1]
        with open("config.ini", "w", encoding="utf-8") as f:
            f.write(f"{head}\nmotd = {value}\n{rest}")
        with mock.patch.object(st, "config_file", os.path.abspath("config.ini")):
            r = self.client.get("/einstellungen")
        page = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn(value, page)
        self.assertNotIn(EVALUATED, page)

    def test_channel_test_page(self):
        self.assert_literal("/channel-test")

    @_NEEDS_312
    def test_mesh_chat_pages(self):
        from modules import admin_mesh_chat as chat

        with mock.patch.object(chat, "default_mesh_interface", return_value=1), mock.patch.object(
            chat, "default_mesh_channel", return_value=0
        ):
            self.assert_literal("/live/messages")
            self.assert_literal("/dm")

    @_NEEDS_312
    def test_mesh_chat_json_cannot_leave_script_block(self):
        from modules import admin_mesh_chat as chat

        label = "</script><script>alert(1)</script>"
        with mock.patch.object(chat, "default_mesh_interface", return_value=1), mock.patch.object(
            chat, "default_mesh_channel", return_value=0
        ), mock.patch.object(
            self.ops, "list_radio_channels", return_value=[{"number": 0, "label": label}]
        ), mock.patch.object(sys.modules["modules.system"], "format_channel_label", lambda c, i=1: label):
            r = self.client.get("/live/messages")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(label, r.get_data(as_text=True))


class WeakSecretHintTests(_AcpCase):
    """L10: kurzer Sitzungsschlüssel wird im ACP gemeldet, sperrt aber niemanden aus."""

    SECRET_KEY = "kurz"

    def test_settings_page_shows_hint_to_admin(self):
        import modules.settings as st

        with mock.patch.object(st, "config_file", os.path.abspath("config.ini")):
            r = self.client.get("/einstellungen")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Sitzungsschlüssel zu kurz", r.get_data(as_text=True))

    @_NEEDS_312
    def test_overview_shows_hint_to_admin_only(self):
        from modules import admin_web_auth as awa

        self.assertIn("Sitzungsschlüssel zu kurz", self.client.get("/choose").get_data(as_text=True))
        store = self.app.config["ACP_USER_STORE"]
        store.create_user(username="uwe", password="ein-passwort-123", role=awa.ROLE_USER)
        user = self.app.test_client()
        user.post("/admin", data={"username": "uwe", "password": "ein-passwort-123"})
        page = user.get("/choose")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("Sitzungsschlüssel zu kurz", page.get_data(as_text=True))


class StrongSecretNoHintTests(_AcpCase):
    def test_no_hint_with_long_key(self):
        import modules.settings as st

        with mock.patch.object(st, "config_file", os.path.abspath("config.ini")):
            r = self.client.get("/einstellungen")
        self.assertNotIn("Sitzungsschlüssel zu kurz", r.get_data(as_text=True))


class ScheduleFieldValidationTests(_AcpCase):
    """Zeitplan-Felder von /motd und /news werden auch bei ausgeschaltetem Versand geprüft."""

    def _csrf(self) -> str:
        from modules import admin_web_auth as awa

        with self.client.session_transaction() as sess:
            return awa.ensure_csrf_token(sess)

    def _post(self, path: str, **fields):
        data = {
            "motd": "hi",
            "text": "hi",
            "bc_interface": "1",
            "bc_channel": "0",
            "bc_mode": "day",
            "bc_interval": "1",
            "bc_time": "",
            "csrf_token": self._csrf(),
        }
        data.update(fields)
        return self.client.post(path, data=data)

    def test_format_helper(self):
        check = self.ops.validate_broadcast_schedule_format
        self.assertIsNone(check("day", "1", ""))
        self.assertIsNone(check("mon", "3", "06:00, 18:30"))
        self.assertIsNotNone(check("evil", "1", ""))
        self.assertIsNotNone(check("day", "{{7*7}}", ""))
        self.assertIsNotNone(check("mon", "{{7*7}}", "06:00"))
        self.assertIsNotNone(check("day", "0", ""))
        self.assertIsNotNone(check("day", "1", "{{7*7}}"))
        self.assertIsNotNone(check("day", "1", "25:00"))

    def test_disabled_schedule_is_still_validated(self):
        ops = self.ops
        for path, saver in (
            ("/motd", "save_motd_broadcast_to_config"),
            ("/news", "save_news_broadcast_to_config"),
        ):
            with mock.patch.object(ops, saver) as save_bc, mock.patch.object(
                ops, "save_motd_to_config"
            ), mock.patch.object(ops, "rebuild_scheduler_jobs"):
                for bad in (
                    {"bc_interval": "{{7*7}}"},
                    {"bc_mode": "mon", "bc_interval": "{{7*7}}"},
                    {"bc_mode": "{{7*7}}"},
                    {"bc_time": "{{7*7}}"},
                ):
                    r = self._post(path, **bad)
                    self.assertEqual(r.status_code, 302, (path, bad))
                    save_bc.assert_not_called()
                r = self._post(path, bc_mode="mon", bc_interval="2", bc_time="06:00")
                self.assertEqual(r.status_code, 302)
                save_bc.assert_called_once()


@_NEEDS_312
class AcpOverviewLogAlertTests(_AcpCase):
    """``Ignoring DM: <Text>`` aus meshbot.log steht auf der Startseite nach dem Login."""

    def test_ignored_dm_line_on_overview(self):
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(os.path.join(self.log_dir, "meshbot.log"), "w", encoding="utf-8") as f:
            f.write(f"{now},000 |  WARNING | Ignoring DM: {PAYLOAD}\n")
            f.write(f"{now},001 |    ERROR | System: kaputt {PAYLOAD}\n")
        text = self.assert_literal("/choose")
        self.assertIn("Ignoring DM", text)


class TemplateHelperMisuseTests(unittest.TestCase):
    """_render_admin_template bekommt nur Literale; alles andere wäre Vorlagen-Quelltext."""

    def setUp(self):
        source = (_REPO_ROOT / "modules" / "admin_web.py").read_text(encoding="utf-8")
        self.tree = ast.parse(source)

    def _calls(self, name: str):
        for node in ast.walk(self.tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == name
            ):
                yield node

    def test_every_template_argument_is_a_string_literal(self):
        calls = list(self._calls("_render_admin_template"))
        self.assertGreater(len(calls), 10)
        bad = [
            call.lineno
            for call in calls
            if not (
                call.args
                and isinstance(call.args[0], ast.Constant)
                and isinstance(call.args[0].value, str)
            )
        ]
        self.assertEqual(bad, [], f"admin_web.py: Vorlage ist kein Literal in Zeile {bad}")

    def test_render_template_string_only_in_the_two_helpers(self):
        owners = set()
        for func in ast.walk(self.tree):
            if not isinstance(func, ast.FunctionDef):
                continue
            for node in ast.walk(func):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "render_template_string"
                ):
                    owners.add(func.name)
        self.assertEqual(owners, {"create_app", "_render_admin_template", "_flash_markup"})

    def test_runtime_guard_rejects_composed_template(self):
        import modules.admin_web as aw

        literals = aw._template_literals()
        self.assertIn("{{ body|safe }}", literals)
        self.assertNotIn("{{ body|safe }}" + PAYLOAD, literals)


if __name__ == "__main__":
    unittest.main()
