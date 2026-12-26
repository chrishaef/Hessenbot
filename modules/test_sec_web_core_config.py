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


if __name__ == "__main__":
    unittest.main()
