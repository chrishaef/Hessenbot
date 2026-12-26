#!/usr/bin/env python3
# Sicherheit: config.ini über das ACP schreiben (Einstellungen, MOTD, Scheduler).
# Run: python -m unittest modules.test_sec_web_core_config

from __future__ import annotations

import os
import tempfile
import unittest
from configparser import ConfigParser
from pathlib import Path
from unittest import mock

from werkzeug.datastructures import MultiDict

from modules import admin_config as ac

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = REPO_ROOT / "config.template"

# Ein einzelnes CR beendet beim Einlesen die Zeile: ohne Schutz entstünden hier
# ein neuer Abschnitt und neue Schlüssel.
CR_PAYLOAD = "hi\r[interface3]\renabled = True\rtype = tcp\rhostname = evil.example"


class _ConfigCase(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        self.config_path = self.root / "config.ini"
        (self.root / "config.template").write_text(
            TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8"
        )
        self.config_path.write_text(
            "[general]\nmotd = alt\n\n[scheduler]\nenabled = False\nmessage = alt\nvalue = day\n"
            "interval = 1\ntime = 08:00\n\n[motdBroadcast]\nenabled = False\nmode = day\n"
            "interval = 1\ntime = 08:00\n",
            encoding="utf-8",
        )

    def load(self) -> ConfigParser:
        cfg = ConfigParser()
        cfg.read(self.config_path, encoding="utf-8")
        return cfg

    def reread(self) -> ConfigParser:
        cfg = ConfigParser(interpolation=None)
        cfg.optionxform = str  # type: ignore[method-assign]
        cfg.read(self.config_path, encoding="utf-8")
        return cfg


class CarriageReturnInjectionTests(_ConfigCase):
    """M21: ein Wert kann keine Abschnitte oder Schlüssel in config.ini einschleusen."""

    def assert_nothing_injected(self) -> ConfigParser:
        cfg = self.reread()
        self.assertNotIn("interface3", cfg.sections())
        for section in cfg.sections():
            self.assertNotIn("hostname", {k.lower() for k in cfg[section]}, section)
        return cfg

    def test_settings_form_value(self):
        cfg = self.load()
        ac.apply_form_to_config(
            cfg, {"cfg__general__motd": CR_PAYLOAD}, config_file=str(self.config_path)
        )
        after = self.assert_nothing_injected()
        self.assertEqual(
            after["general"]["motd"].split("\n")[0], "hi"
        )
        self.assertIn("[interface3]", after["general"]["motd"])  # bleibt Text im Wert

    def test_write_config_file_cleans_values_set_elsewhere(self):
        cfg = self.load()
        cfg["general"]["motd"] = CR_PAYLOAD
        cfg["scheduler"]["message"] = "a\r\nb\x00\x1b[31m c"
        ac.write_config_file(cfg, str(self.config_path))
        after = self.assert_nothing_injected()
        self.assertEqual(after["scheduler"]["message"], "a\nb[31mc")

    def test_clean_config_value(self):
        self.assertEqual(ac.clean_config_value("a\r\nb\rc\nd"), "a\nb\nc\nd")
        self.assertEqual(ac.clean_config_value("a\tb\x00\x07\x7f"), "a\tb")
        self.assertEqual(ac.clean_config_value("a\rb\nc", multiline=False), "a b c")
        self.assertEqual(ac.clean_config_value(None), "")

    def test_section_and_key_names_from_the_form(self):
        cfg = self.load()
        form = {
            "cfg__general]\n[evil__x": "1",
            "cfg__general__a\rb": "1",
            "cfg__general__a b": "1",
            "cfg__general__a=b": "1",
            "cfg__neuerAbschnitt__key": "1",
            "cfg__interface7__hostname": "evil.example",
            "cfg__general__motd": "neu",
        }
        ac.apply_form_to_config(cfg, form, config_file=str(self.config_path))
        after = self.reread()
        self.assertEqual(after["general"]["motd"], "neu")
        self.assertEqual(
            sorted(after.sections()), ["general", "motdBroadcast", "scheduler"]
        )
        self.assertEqual(sorted(k.lower() for k in after["general"]), ["motd"])

    def test_known_template_section_can_still_be_filled(self):
        """Abschnitte aus config.template gelten als bekannt, auch wenn sie in der Datei fehlen."""
        cfg = self.load()
        ac.apply_form_to_config(
            cfg, {"cfg__polls__max_options": "5"}, config_file=str(self.config_path)
        )
        self.assertEqual(self.reread()["polls"]["max_options"], "5")

    def test_unsafe_names_in_memory_are_not_written(self):
        cfg = self.load()
        cfg["general"]["ok_key"] = "1"
        cfg["general"]["bad\nkey"] = "1"
        cfg["x]\n[y"] = {"k": "v"}
        ac.write_config_file(cfg, str(self.config_path))
        after = self.reread()
        self.assertEqual(sorted(after.sections()), ["general", "motdBroadcast", "scheduler"])
        self.assertEqual(sorted(after["general"]), ["motd", "ok_key"])


class OpsWritersTests(_ConfigCase):
    """MOTD-, Scheduler- und Versand-Schreiber aus admin_web_ops."""

    def setUp(self) -> None:
        super().setUp()
        import modules.settings as st
        from modules import admin_web_ops as ops

        self.st = st
        self.ops = ops
        patches = [
            mock.patch.object(st, "config", self.load()),
            mock.patch.object(st, "config_file", str(self.config_path)),
        ]
        for name in (
            "MOTD", "scheduler_enabled", "schedulerInterface", "schedulerChannel",
            "schedulerMessage", "schedulerMotd", "schedulerValue", "schedulerInterval",
            "schedulerTime", "motd_broadcast_enabled", "motd_broadcast_interface",
            "motd_broadcast_channel", "motd_broadcast_mode", "motd_broadcast_interval",
            "motd_broadcast_time",
        ):
            patches.append(mock.patch.object(st, name, getattr(st, name, None), create=True))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def assert_nothing_injected(self):
        cfg = self.reread()
        self.assertNotIn("interface3", cfg.sections())
        for section in cfg.sections():
            self.assertNotIn("hostname", {k.lower() for k in cfg[section]}, section)
        return cfg

    def test_motd(self):
        self.ops.save_motd_to_config(CR_PAYLOAD)
        self.assert_nothing_injected()
        self.assertNotIn("\r", self.st.MOTD)

    def test_scheduler(self):
        self.ops.save_scheduler_to_config(
            True, 1, 0, CR_PAYLOAD, False, "day" + CR_PAYLOAD, "1" + CR_PAYLOAD, "08:00" + CR_PAYLOAD
        )
        cfg = self.assert_nothing_injected()
        for key in ("value", "interval", "time"):
            self.assertNotIn("\n", cfg["scheduler"][key], key)
            self.assertNotIn("\r", getattr(self.st, {"value": "schedulerValue", "interval": "schedulerInterval", "time": "schedulerTime"}[key]))

    def test_broadcast(self):
        self.ops.save_motd_broadcast_to_config(
            False, 1, 0, "day" + CR_PAYLOAD, "1" + CR_PAYLOAD, "08:00" + CR_PAYLOAD
        )
        cfg = self.assert_nothing_injected()
        for key in ("mode", "interval", "time"):
            self.assertNotIn("\n", cfg["motdBroadcast"][key], key)


def template_config() -> ConfigParser:
    parser = ConfigParser(interpolation=None)
    parser.optionxform = str  # type: ignore[method-assign]
    parser.read(TEMPLATE, encoding="utf-8")
    return parser


class _TemplateCase(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.path = os.path.join(self._td.name, "config.ini")
        self.config = template_config()

    def values(self):
        parser = ConfigParser(interpolation=None)
        parser.optionxform = str  # type: ignore[method-assign]
        parser.read(self.path, encoding="utf-8")
        return {(s, k): parser[s][k] for s in parser.sections() for k in parser[s]}

    def save(self, form, **kw):
        ac.apply_form_to_config(self.config, form, config_file=self.path, **kw)
        return self.values()


class CommandSwitchesTests(_TemplateCase):
    """M2/H2: Schalter und Skriptpfade für Befehlsausführung sind im Web nur Anzeige."""

    LOCKED = (
        ("fileMon", "allowXcmd"),
        ("fileMon", "enable_runShellCmd"),
        ("sentry", "cmdShellSentryAlerts"),
        ("sentry", "sentryAlertNear"),
        ("sentry", "sentryAlertAway"),
        ("fileMon", "twoFactor_enabled"),
        ("fileMon", "twoFactor_timeout"),
    )

    def test_shown_read_only_with_hint(self):
        page = ac.build_settings_form_html(self.config)
        self.assertEqual(page.count("nur in config.ini änderbar"), len(self.LOCKED))
        for section, key in self.LOCKED:
            self.assertNotIn(f'name="cfg__{section}__{key}"', page, key)
            self.assertIn(f">{key}</code>", page)

    def test_posts_are_ignored(self):
        self.config["fileMon"]["enable_runShellCmd"] = "False"
        after = self.save({
            "cfg__fileMon__allowXcmd": "True",
            "cfg__fileMon__allowxcmd": "True",
            "cfg__fileMon__enable_runShellCmd": "True",
            "cfg__sentry__cmdShellSentryAlerts": "True",
            "cfg__sentry__sentryAlertNear": "/tmp/evil.sh",
            "cfg__sentry__sentryAlertAway": "/tmp/evil.sh",
            "cfg__fileMon__twoFactor_enabled": "False",
            "cfg__general__defaultChannel": "4",
        })
        self.assertEqual(after[("fileMon", "twoFactor_enabled")], "True")
        self.assertEqual(after[("fileMon", "allowXcmd")], "False")
        self.assertEqual(after[("fileMon", "enable_runShellCmd")], "False")
        self.assertEqual(after[("sentry", "cmdShellSentryAlerts")], "False")
        self.assertEqual(after[("sentry", "sentryAlertNear")], "sentry_alert_near.sh")
        self.assertEqual(after[("sentry", "sentryAlertAway")], "sentry_alert_away.sh")
        self.assertEqual(after[("general", "defaultChannel")], "4")  # der Rest wird gespeichert
        self.assertNotIn(("fileMon", "allowxcmd"), after)


class PathKeysTests(_TemplateCase):
    """M2/H2: Pfad-Schlüssel aus dem Web nur unter data/ oder logs/."""

    def test_rejected_values(self):
        for section, key in (
            ("fileMon", "file_path"), ("fileMon", "news_file_path"), ("webAdmin", "alert_file"),
            ("webAdmin", "news_file"), ("webAdmin", "log_dir"), ("webAdmin", "users_db"),
            ("meshStore", "db"), ("lagebild", "tileCacheDir"), ("bbs", "bbsdb"),
            ("location", "locations_db"), ("warnings", "db"), ("antenna", "antenna_db"),
        ):
            for bad in (
                "/etc/passwd", "C:\\Windows\\win.ini", "..\\x", "../data/news.txt",
                "data/../config.ini", "config.ini", "modules/x.py", "~/x", "data/../../x",
            ):
                self.assertTrue(ac.config_path_error(section, key, bad), (section, key, bad))

    def test_accepted_values(self):
        for section, key, good in (
            ("fileMon", "file_path", "data/alert.txt"),
            ("fileMon", "file_path", "alert.txt"),          # Altbestand im Bot-Verzeichnis
            ("webAdmin", "alert_file", "alert.txt"),
            ("webAdmin", "alert_file", ""),                 # leer = Standard
            ("webAdmin", "log_dir", "logs"),
            ("webAdmin", "log_dir", "logs/bot"),
            ("meshStore", "db", "data/mesh_store.db"),
            ("lagebild", "tileCacheDir", "data/maptiles"),
            ("webAdmin", "users_db", "data/web_admin_users.db"),
        ):
            self.assertIsNone(ac.config_path_error(section, key, good), (section, key, good))
        # alert.txt im Bot-Verzeichnis gilt nur für die Alert-Datei
        self.assertTrue(ac.config_path_error("meshStore", "db", "alert.txt"))

    def test_every_path_default_of_the_template_is_accepted(self):
        for section, key in ac.PATH_KEYS:
            if section in self.config and key in self.config[section]:
                self.assertIsNone(
                    ac.config_path_error(section, key, self.config[section][key]), (section, key)
                )

    def test_bad_path_aborts_the_save_and_changes_nothing(self):
        ac.write_config_file(self.config, self.path)
        before = self.values()
        with self.assertRaises(ValueError) as ctx:
            self.save({
                "cfg__webAdmin__log_dir": "/etc",
                "cfg__general__defaultChannel": "4",
            })
        self.assertIn("log_dir", str(ctx.exception))
        self.assertEqual(self.values(), before)
        self.assertEqual(self.config["general"]["defaultChannel"], before[("general", "defaultChannel")])
        self.assertEqual(self.config["webAdmin"]["log_dir"], "")

    def test_stored_legacy_value_stays_when_unchanged(self):
        """Ein von Hand eingetragener Pfad bleibt, solange das Formular ihn nicht ändert."""
        self.config["fileMon"]["news_file_path"] = "../data/news.txt"
        self.config["webAdmin"]["log_dir"] = "/var/log/hessenbot"
        after = self.save({
            "cfg__fileMon__news_file_path": "../data/news.txt",      # unverändert mitgesendet
            "cfg__general__defaultChannel": "4",                      # log_dir nicht im POST
        })
        self.assertEqual(after[("fileMon", "news_file_path")], "../data/news.txt")
        self.assertEqual(after[("webAdmin", "log_dir")], "/var/log/hessenbot")
        self.assertEqual(after[("general", "defaultChannel")], "4")

    def test_good_path_is_saved(self):
        after = self.save({"cfg__meshStore__db": "data/mesh2.db"})
        self.assertEqual(after[("meshStore", "db")], "data/mesh2.db")


class SecretDisplayTests(_TemplateCase):
    """L17: keine %(…)s-Ersetzung in der Anzeige, Zugangsdaten nie vorbelegt."""

    def interpolating_config(self) -> ConfigParser:
        """Wie modules.settings: Standard-Interpolation des Parsers."""
        ac.write_config_file(self.config, self.path)
        with open(self.path, encoding="utf-8") as f:
            text = f.read()
        text = text.replace("[webAdmin]\n", "[webAdmin]\nprobe = %(password)s|%(secret_key)s\nrate = 100%%\n", 1)
        text = text.replace("\npassword = \n", "\npassword = streng-geheim\n")
        text = text.replace("\nsecret_key = \n", "\nsecret_key = sitzungs-schluessel\n")
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)
        cfg = ConfigParser()
        cfg.read(self.path, encoding="utf-8")
        self.assertEqual(cfg["webAdmin"]["probe"], "streng-geheim|sitzungs-schluessel")
        return cfg

    def test_interpolation_is_not_expanded_in_the_form(self):
        cfg = self.interpolating_config()
        page = ac.build_settings_form_html(cfg)
        self.assertNotIn("streng-geheim", page)
        self.assertNotIn("sitzungs-schluessel", page)
        self.assertIn("%(password)s|%(secret_key)s", page)
        self.assertIn('value="100%%"', page)

    def test_saving_keeps_raw_values(self):
        cfg = self.interpolating_config()
        ac.apply_form_to_config(
            cfg,
            {"cfg__webAdmin__probe": "%(password)s|%(secret_key)s", "cfg__webAdmin__rate": "100%%",
             "cfg__general__defaultChannel": "4"},
            config_file=self.path,
        )
        after = self.values()
        self.assertEqual(after[("webAdmin", "probe")], "%(password)s|%(secret_key)s")
        self.assertEqual(after[("webAdmin", "rate")], "100%%")
        self.assertEqual(after[("general", "defaultChannel")], "4")

    def test_secret_like_keys_are_password_fields(self):
        self.config["location"]["blitzortungPassword"] = "blitz-geheim"
        self.config["mqttListener"]["password"] = "mqtt-geheim"
        self.config["antenna"]["apiToken"] = "antennen-token"
        self.config["general"]["meinPskWert"] = "psk-geheim"
        page = ac.build_settings_form_html(self.config)
        for secret in ("blitz-geheim", "mqtt-geheim", "antennen-token", "psk-geheim"):
            self.assertNotIn(secret, page)
        for name in (
            "cfg__location__blitzortungPassword", "cfg__mqttListener__password",
            "cfg__antenna__apiToken", "cfg__general__meinPskWert",
        ):
            self.assertIn(
                f'name="{name}" autocomplete="new-password" placeholder="(leer = unverändert)"', page
            )

    def test_pattern_does_not_catch_harmless_template_keys(self):
        caught = sorted(
            f"{s}.{k}" for s in self.config.sections() for k in self.config[s] if ac.is_password_key(k)
        )
        self.assertEqual(caught, [
            "antenna.apiToken", "general.newsAPI_KEY", "general.openWebUIAPIKey",
            "location.blitzortungPassword", "location.n2yoAPIKey", "mqttListener.password",
            "smtp.IMAP_PASSWORD", "smtp.SMTP_PASSWORD", "webAdmin.api_token",
            "webAdmin.api_token_hash", "webAdmin.password", "webAdmin.secret_key",
        ])


class AdminOnlyKeysTests(_TemplateCase):
    """L5: Zugangsdaten des Portals nur für Administratoren, auch bei delegiertem Recht."""

    FIELDS = {
        "cfg__webAdmin__password": "neues-passwort-123",
        "cfg__webAdmin__secret_key": "x" * 40,
        "cfg__webAdmin__username": "eindringling",
        "cfg__webAdmin__users_db": "data/andere.db",
        "cfg__webAdmin__publicUrl": "https://bot.example",
    }

    def test_non_admin_cannot_change_portal_credentials(self):
        after = self.save(dict(self.FIELDS), is_admin=False)
        self.assertEqual(after[("webAdmin", "password")], "")
        self.assertEqual(after[("webAdmin", "secret_key")], "")
        self.assertEqual(after[("webAdmin", "username")], "admin")
        self.assertEqual(after[("webAdmin", "users_db")], "data/web_admin_users.db")
        self.assertEqual(after[("webAdmin", "publicUrl")], "https://bot.example")

    def test_non_admin_does_not_see_them(self):
        page = ac.build_settings_form_html(self.config, is_admin=False)
        for key in ("password", "secret_key", "username", "users_db"):
            self.assertNotIn(f'name="cfg__webAdmin__{key}"', page)
        self.assertIn('name="cfg__webAdmin__publicUrl"', page)
        self.assertIn('name="cfg__mqttListener__password"', page)  # andere Passwörter bleiben

    def test_admin_can(self):
        after = self.save(dict(self.FIELDS))
        self.assertEqual(after[("webAdmin", "username")], "eindringling")
        self.assertEqual(after[("webAdmin", "password")], "neues-passwort-123")


class EditorPathTests(unittest.TestCase):
    """M2/H2: die Text-Editoren schreiben nur unter data/ (und in die alte alert.txt)."""

    def setUp(self) -> None:
        import modules.log  # noqa: F401  (vor dem Umbiegen des Bot-Verzeichnisses laden)
        from modules import admin_web as aw
        from modules import admin_web_auth as awa
        from modules import admin_web_ops as ops
        from modules import paths

        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = self._td.name
        os.makedirs(os.path.join(self.root, "data"))
        os.makedirs(os.path.join(self.root, "elsewhere"))
        p = mock.patch.object(paths, "_REPO_ROOT", self.root)
        p.start()
        self.addCleanup(p.stop)
        for name in ("iter_radio_interfaces", "list_radio_channels"):
            p = mock.patch.object(ops, name, return_value=[])
            p.start()
            self.addCleanup(p.stop)
        self.aw = aw
        self.awa = awa

    def client_for(self, alert: str, news: str):
        app = self.aw.create_app(
            alert_path=alert,
            news_path=news,
            log_dir=os.path.join(self.root, "logs"),
            admin_username="admin",
            admin_password="test-password-xyz",
            secret_key="unit-test-secret-key-0123456789abcdef",
            users_db_path=os.path.join(self.root, "users.db"),
        )
        app.config["TESTING"] = True
        client = app.test_client()
        client.post("/admin", data={"username": "admin", "password": "test-password-xyz"})
        with client.session_transaction() as sess:
            token = self.awa.ensure_csrf_token(sess)
        return client, token

    def test_helper(self):
        ok = self.aw._editor_path_allowed
        self.assertTrue(ok(os.path.join(self.root, "data", "alert.txt")))
        self.assertTrue(ok(os.path.join(self.root, "data", "sub", "news.txt")))
        self.assertTrue(ok(os.path.join(self.root, "alert.txt")))
        self.assertFalse(ok(os.path.join(self.root, "data")))
        self.assertFalse(ok(os.path.join(self.root, "config.ini")))
        self.assertFalse(ok(os.path.join(self.root, "elsewhere", "alert.txt")))
        self.assertFalse(ok(os.path.join(self.root, "data", "..", "config.ini")))
        self.assertFalse(ok(""))

    def test_files_outside_data_are_neither_shown_nor_written(self):
        secret = os.path.join(self.root, "elsewhere", "secret.txt")
        with open(secret, "w", encoding="utf-8") as f:
            f.write("geheimer inhalt")
        client, token = self.client_for(secret, secret)
        for path in ("/alert-text", "/news"):
            page = client.get(path)
            self.assertEqual(page.status_code, 200)
            self.assertNotIn("geheimer inhalt", page.get_data(as_text=True))
            self.assertIn("außerhalb von data/", page.get_data(as_text=True))
        client.post("/alert-text", data={"text": "ueberschrieben", "csrf_token": token})
        client.post("/news", data={
            "text": "ueberschrieben", "csrf_token": token, "bc_interface": "1",
            "bc_channel": "0", "bc_mode": "day", "bc_interval": "1", "bc_time": "",
        })
        with open(secret, encoding="utf-8") as f:
            self.assertEqual(f.read(), "geheimer inhalt")

    def test_files_under_data_are_still_edited(self):
        alert = os.path.join(self.root, "data", "alert.txt")
        news = os.path.join(self.root, "data", "news.txt")
        client, token = self.client_for(alert, news)
        client.post("/alert-text", data={"text": "neuer alarmtext", "csrf_token": token})
        with open(alert, encoding="utf-8") as f:
            self.assertEqual(f.read(), "neuer alarmtext")
        self.assertIn("neuer alarmtext", client.get("/alert-text").get_data(as_text=True))
        with mock.patch("modules.admin_web_ops.save_news_broadcast_to_config"), mock.patch(
            "modules.admin_web_ops.rebuild_scheduler_jobs"
        ):
            client.post("/news", data={
                "text": "neue news", "csrf_token": token, "bc_interface": "1",
                "bc_channel": "0", "bc_mode": "day", "bc_interval": "1", "bc_time": "",
            })
        with open(news, encoding="utf-8") as f:
            self.assertEqual(f.read(), "neue news")


if __name__ == "__main__":
    unittest.main()
