#!/usr/bin/env python3
# Unit tests: Lagebild basemap identity / stale tile gen (node).
# Run: python -m pytest modules/test_lagebild_map_life.py -q

from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest


_JS = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "static", "portal", "lagebild-map-life.js")
)


def _node(script: str) -> str:
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node not on PATH")
    return subprocess.check_output([node, "-e", script], text=True)


class LagebildMapLifeTests(unittest.TestCase):
    def test_identity_ignores_radius_and_zoom(self) -> None:
        script = f"""
const m = require({json.dumps(_JS)});
const a = m.identityKey({{ theme: "dark", lat: 50.11, lon: 8.68, tileTpl: "/t/{{z}}.png?style=dark" }});
const b = m.identityKey({{ theme: "dark", lat: 50.11, lon: 8.68, tileTpl: "/t/{{z}}.png?style=dark" }});
const c = m.identityKey({{ theme: "light", lat: 50.11, lon: 8.68, tileTpl: "/t/{{z}}.png?style=light" }});
console.log(JSON.stringify({{ same: a === b, themeDiff: a !== c, hasR: m.templateHasRadius(a) }}));
"""
        row = json.loads(_node(script).strip())
        self.assertTrue(row["same"])
        self.assertTrue(row["themeDiff"])
        self.assertFalse(row["hasR"])

    def test_tile_template_never_appends_radius(self) -> None:
        script = f"""
const m = require({json.dumps(_JS)});
const tpl = m.tileTemplate("/api/public/lagebild/tiles/{{z}}/{{x}}/{{y}}.png?style=light");
console.log(JSON.stringify({{ tpl, hasR: m.templateHasRadius(tpl) }}));
"""
        row = json.loads(_node(script).strip())
        self.assertNotIn("radius_km", row["tpl"])
        self.assertFalse(row["hasR"])

    def test_keep_map_when_poll_says_unready(self) -> None:
        script = f"""
const m = require({json.dumps(_JS)});
console.log(JSON.stringify({{
  keep: m.keepMapWhenTilesUnready(true),
  create: m.keepMapWhenTilesUnready(false),
}}));
"""
        row = json.loads(_node(script).strip())
        self.assertTrue(row["keep"])
        self.assertFalse(row["create"])

    def test_stale_generation_race(self) -> None:
        script = f"""
const m = require({json.dumps(_JS)});
const g1 = m.bumpGen(0);
const g2 = m.bumpGen(g1);
console.log(JSON.stringify({{
  g1, g2,
  firstStale: m.genIsCurrent(g1, g2),
  secondOk: m.genIsCurrent(g2, g2),
}}));
"""
        row = json.loads(_node(script).strip())
        self.assertEqual(row["g1"], 1)
        self.assertEqual(row["g2"], 2)
        self.assertFalse(row["firstStale"])
        self.assertTrue(row["secondOk"])


if __name__ == "__main__":
    unittest.main()
