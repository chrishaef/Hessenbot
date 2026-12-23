#!/usr/bin/env python3
# ACP „Einstellungen“: lesbare Namen, sichtbare Erklärungen, Schalter, Navigation.
# Run: python -m pytest modules/test_admin_settings_page.py -q

from __future__ import annotations

import html
import os
import re
import tempfile
import unittest
from configparser import ConfigParser
from html.parser import HTMLParser
from typing import List, Tuple

from werkzeug.datastructures import MultiDict

from modules import admin_config as ac
from modules.admin_config_labels import LABELS, SECTION_GROUPS, SECTION_INTROS

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def template_config() -> ConfigParser:
    parser = ConfigParser(interpolation=None)
    parser.optionxform = str
    parser.read(os.path.join(REPO, "config.template"), encoding="utf-8")
    return parser


class _Form(HTMLParser):
    """Sammelt, was ein Browser beim Absenden des Formulars schicken würde."""

    def __init__(self) -> None:
        super().__init__()
        self.fields: List[Tuple[str, str]] = []
        self._select = None
        self._textarea = None
        self._text: List[str] = []
        self._selected = None
        self._first_option = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "input" and a.get("name"):
            kind = a.get("type", "text")
            if kind == "checkbox":
                if "checked" in a:
                    self.fields.append((a["name"], a.get("value", "on")))
            elif kind not in ("submit", "search"):
                self.fields.append((a["name"], a.get("value", "")))
        elif tag == "select" and a.get("name"):
            self._select, self._selected, self._first_option = a["name"], None, None
        elif tag == "option" and self._select:
            if self._first_option is None:
                self._first_option = a.get("value", "")
            if "selected" in a:
                self._selected = a.get("value", "")
        elif tag == "textarea" and a.get("name"):
            self._textarea, self._text = a["name"], []

    def handle_endtag(self, tag):
        if tag == "select" and self._select:
            self.fields.append((self._select, self._selected if self._selected is not None else self._first_option or ""))
            self._select = None
        elif tag == "textarea" and self._textarea:
            self.fields.append((self._textarea, "".join(self._text)))
            self._textarea = None

    def handle_data(self, data):
        if self._textarea:
            self._text.append(data)


def submitted(html_text: str) -> MultiDict:
    parser = _Form()
    parser.feed(html_text)
    return MultiDict(parser.fields)


class LabelCoverageTests(unittest.TestCase):
    def test_every_setting_of_the_template_has_a_readable_name_and_an_explanation(self):
        """Kein Feld zeigt nur den Variablennamen, und was es bewirkt, steht dabei."""
        config = template_config()
        missing_label, missing_text = [], []
        for section in config.sections():
            for key in config[section]:
                if ac.is_settings_skip_key(section, key):
                    continue
                label = ac.field_label(section, key)
                if label == key or label == ac.humanize_key(key) and (section, key) not in LABELS \
                        and not any(s == section and k.lower() == key.lower() for s, k in ac.FIELD_LABELS):
                    missing_label.append(f"{section}.{key}")
                if not ac.field_description(section, key):
                    missing_text.append(f"{section}.{key}")
        self.assertEqual(missing_label, [])
        self.assertEqual(missing_text, [])

    def test_every_section_of_the_template_has_a_title_intro_and_a_group(self):
        config = template_config()
        grouped = [name for _group, names in SECTION_GROUPS for name in names]
        self.assertEqual(len(grouped), len(set(grouped)))
        for section in config.sections():
            self.assertNotEqual(ac.section_title(section), section, section)
            self.assertIn(section, SECTION_INTROS, section)
            self.assertIn(section, grouped, section)

    def test_further_radio_interfaces_use_the_names_of_the_second(self):
        self.assertEqual(ac.field_label("interface5", "hostname"), "Adresse des Funkgeräts")
        self.assertEqual(ac.section_title("interface5"), "Funkgerät 5")
        self.assertIn("zweite", ac.field_description("interface5", "port"))

    def test_unknown_keys_get_words_instead_of_the_raw_name(self):
        self.assertEqual(ac.humanize_key("someNewOption"), "Some new option")
        self.assertEqual(ac.humanize_key("SMTP_PORT"), "SMTP PORT")
        self.assertEqual(ac.field_label("general", "brandNewSwitch"), "Brand new switch")

    def test_channel_test_and_blitzwatch_use_the_intended_descriptions(self):
        """DESCRIPTIONS greift, auch wenn der Tooltip-Fallback schon Text liefert."""
        enabled = ac.field_description("channelTest", "enabled", is_bool=True)
        self.assertIn("bloßes", enabled)
        self.assertIn("gewählten Kanälen", enabled)
        self.assertNotIn("Steuert Aspekt", enabled)
        self.assertIn("kommagetrennt", ac.field_description("channelTest", "channels"))
        self.assertNotIn("Steuert Aspekt", ac.field_description("channelTest", "channels"))
        self.assertIn("1=long", ac.field_description("channelTest", "modes"))
        self.assertNotIn("Steuert Aspekt", ac.field_description("channelTest", "modes"))
        self.assertEqual(
            ac.field_description("location", "blitzwatch_db"),
            "Datei, in der Blitzwatch Standorte und Einstellungen der Nodes speichert.",
        )

    def test_switch_descriptions_speak_of_on_and_off(self):
        text = ac.field_description("general", "autoPingInChannel", is_bool=True)
        self.assertTrue(text.startswith("An: "))
        self.assertIn("Aus: nur eine Antwort", text)
        self.assertNotIn("True", text)
        # Bei Textfeldern bleibt der Wortlaut (dort ist "False" ein einzugebender Wert)
        self.assertIn("False", ac.field_description("location", "repeaterLookup"))


class SettingsPageTests(unittest.TestCase):
    def setUp(self):
        self.config = template_config()
        self.html = ac.build_settings_form_html(self.config)

    def test_name_explanation_and_key_are_all_visible(self):
        self.assertIn('<label class="cfg-row__title" for="', self.html)
        self.assertIn(">Befehle im Kanal nur mit „!“</label>", self.html)
        self.assertIn('<p class="cfg-row__desc">An: Im Kanal nur mit führendem !.', self.html)
        self.assertIn(">cmdBang</code>", self.html)
        self.assertIn("Auf ein bloßes", self.html)
        self.assertIn("Datei, in der Blitzwatch Standorte und Einstellungen der Nodes speichert.", self.html)
        self.assertNotIn("Steuert Aspekt", self.html)
        # nichts Wichtiges mehr hinter einem Tooltip
        self.assertNotIn('data-bs-toggle="tooltip"', self.html)
        self.assertNotIn("bi-info-circle", self.html)
        rows = self.html.count('<div class="cfg-row"')
        self.assertEqual(rows, self.html.count('class="cfg-row__title"'))
        self.assertEqual(rows, self.html.count('class="cfg-row__desc"'))
        self.assertGreater(rows, 250)

    def test_every_label_points_to_its_control(self):
        targets = re.findall(r'<label class="cfg-row__title" for="([^"]+)"', self.html)
        self.assertEqual(len(targets), len(set(targets)))
        for ident in targets:
            self.assertEqual(self.html.count(f' id="{ident}"'), 1, ident)

    def test_navigation_lists_each_section_once_in_its_group(self):
        for group, _names in SECTION_GROUPS:
            self.assertIn(f'<div class="acp-subnav__group">{html.escape(group)}</div>', self.html)
        for section in self.config.sections():
            self.assertEqual(self.html.count(f'data-cfg-nav="{section}"'), 1, section)
            self.assertEqual(self.html.count(f'id="cfg-{section}"'), 1, section)
        self.assertNotIn("Weitere", self.html)
        self.assertIn('id="cfgSearch"', self.html)

    def test_sections_unknown_to_the_bot_still_appear(self):
        self.config["myPlugin"] = {"someValue": "1"}
        html_text = ac.build_settings_form_html(self.config)
        self.assertIn('<div class="acp-subnav__group">Weitere</div>', html_text)
        self.assertIn('data-cfg-nav="myPlugin"', html_text)
        self.assertIn(">Some value</label>", html_text)

    def test_booleans_are_switches_and_fixed_values_are_lists(self):
        self.assertIn('<input type="hidden" name="cfg__general__cmdBang" value="False">'
                      '<input class="form-check-input" type="checkbox" role="switch"', self.html)
        self.assertNotIn('<option value="True"', self.html)
        self.assertIn('name="cfg__interface__type"><option value="serial">serial</option>'
                      '<option value="tcp" selected>tcp</option>', self.html)
        self.assertIn('<option value="users">users</option>', self.html)

    def test_passwords_are_never_put_into_the_page(self):
        self.config["smtp"]["SMTP_PASSWORD"] = "streng-geheim"
        html_text = ac.build_settings_form_html(self.config)
        self.assertNotIn("streng-geheim", html_text)
        self.assertIn('name="cfg__smtp__SMTP_PASSWORD" autocomplete="new-password" placeholder="(leer = unverändert)"',
                      html_text)

    def test_values_from_the_configuration_are_escaped(self):
        self.config["general"]["motd"] = '"><script>alert(1)</script>'
        html_text = ac.build_settings_form_html(self.config)
        self.assertNotIn("<script>alert(1)", html_text)
        self.assertIn("&lt;script&gt;alert(1)", html_text)

    def test_default_is_shown_only_where_the_value_differs(self):
        self.assertNotIn("cfg-row__default", self.html)
        self.config["general"]["defaultChannel"] = "3"
        self.config["general"]["cmdBang"] = "False"
        html_text = ac.build_settings_form_html(self.config)
        self.assertEqual(html_text.count("cfg-row__default"), 2)
        self.assertIn('<span class="cfg-row__default">Standard: 0</span>', html_text)
        self.assertIn('<span class="cfg-row__default">Standard: An</span>', html_text)


class SaveTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.path = os.path.join(self._td.name, "config.ini")
        self.config = template_config()

    def values(self):
        parser = ConfigParser(interpolation=None)
        parser.optionxform = str
        parser.read(self.path, encoding="utf-8")
        return {(s, k): parser[s][k] for s in parser.sections() for k in parser[s]}

    def test_saving_the_untouched_page_changes_nothing(self):
        before = {(s, k): self.config[s][k] for s in self.config.sections() for k in self.config[s]}
        form = submitted(ac.build_settings_form_html(self.config))
        ac.apply_form_to_config(self.config, form, config_file=self.path)
        after = self.values()
        changed = {key: (before[key], after.get(key)) for key in before if before[key].strip() != (after.get(key) or "").strip()}
        self.assertEqual(changed, {})

    def test_switch_off_and_on_are_saved(self):
        form = submitted(ac.build_settings_form_html(self.config))
        self.assertEqual(form.getlist("cfg__general__cmdBang"), ["False", "True"])       # an: verstecktes Feld + Haken
        self.assertEqual(form.getlist("cfg__general__autoPingInChannel"), ["False"])      # aus: nur das versteckte Feld
        form.setlist("cfg__general__cmdBang", ["False"])                                  # Haken entfernt
        form.setlist("cfg__general__autoPingInChannel", ["False", "True"])                # Haken gesetzt
        ac.apply_form_to_config(self.config, form, config_file=self.path)
        after = self.values()
        self.assertEqual(after[("general", "cmdBang")], "False")
        self.assertEqual(after[("general", "autoPingInChannel")], "True")
        self.assertEqual(after[("general", "explicitCmd")], "True")                       # unberührt

    def test_plain_dicts_still_work(self):
        ac.apply_form_to_config(self.config, {"cfg__general__defaultChannel": "4"}, config_file=self.path)
        self.assertEqual(self.values()[("general", "defaultChannel")], "4")

    def test_list_values_outside_the_choices_are_ignored(self):
        form = MultiDict({"cfg__interface__type": "telepathie", "cfg__lagebild__access": "USERS"})
        ac.apply_form_to_config(self.config, form, config_file=self.path)
        after = self.values()
        self.assertEqual(after[("interface", "type")], "tcp")
        self.assertEqual(after[("lagebild", "access")], "users")


if __name__ == "__main__":
    unittest.main()
