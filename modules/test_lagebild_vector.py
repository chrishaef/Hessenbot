#!/usr/bin/env python3
# Vector proxy: rewrite, phosphor, zoom/region, no host leak.
# Run: python -m pytest modules/test_lagebild_vector.py -q

from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest
from types import SimpleNamespace
from modules import lagebild_vector as vec


def _settings(**kwargs) -> SimpleNamespace:
    base = dict(
        lagebild_enabled=True,
        lagebild_vector_style_osm="",
        lagebild_vector_style_dark="",
        lagebild_tile_user_agent="",
        lagebild_tile_attribution="",
        lagebild_tile_cache_mb=16,
        lagebild_tile_cache_dir="/tmp",
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


_FIXTURE = {
    "version": 8,
    "sources": {
        "basemap": {
            "type": "vector",
            "tiles": ["https://tiles.example.invalid/data/{z}/{x}/{y}"],
        },
        "hillshade": {
            "type": "raster",
            "tiles": ["https://tiles.example.invalid/hill/{z}/{x}/{y}.png"],
        },
        "emergency": {
            "type": "vector",
            "tiles": ["https://tiles.example.invalid/emergency/{z}/{x}/{y}"],
        },
    },
    "layers": [
        {"id": "bg", "type": "background", "paint": {"background-color": "#112233"}},
        {
            "id": "water",
            "type": "fill",
            "source": "basemap",
            "source-layer": "water",
            "paint": {"fill-color": "#0000ff"},
        },
        {"id": "hs", "type": "raster", "source": "hillshade"},
        {
            "id": "em",
            "type": "fill",
            "source": "emergency",
            "source-layer": "emergency",
            "paint": {"fill-color": "#ff0000"},
        },
    ],
    "glyphs": "https://tiles.example.invalid/fonts/{fontstack}/{range}.pbf",
    "sprite": "https://tiles.example.invalid/styles/osm/sprite",
}


class VectorRewriteTests(unittest.TestCase):
    def test_unconfigured_is_not_ready(self) -> None:
        self.assertFalse(vec.vector_configured(_settings()))

    def test_rewrite_same_origin_drops_extras_and_hosts(self) -> None:
        out = vec.rewrite_style_document(
            _FIXTURE,
            name="phosphor-dark",
            style_url="https://tiles.example.invalid/styles/dark.json",
        )
        blob = json.dumps(out)
        self.assertNotIn("example.invalid", blob)
        self.assertNotIn("http://", blob)
        self.assertNotIn("https://", blob)
        self.assertIn("/api/public/lagebild/vector/tiles/{z}/{x}/{y}", blob)
        self.assertIn("/api/public/lagebild/vector/glyphs/{fontstack}/{range}.pbf", blob)
        self.assertEqual(list(out["sources"].keys()), ["basemap"])
        ids = [ly["id"] for ly in out["layers"]]
        self.assertIn("bg", ids)
        self.assertIn("water", ids)
        self.assertNotIn("hs", ids)
        self.assertNotIn("em", ids)
        water = next(ly for ly in out["layers"] if ly["id"] == "water")
        self.assertNotEqual(water["paint"]["fill-color"].lower(), "#0000ff")

    def test_zoom_clamp(self) -> None:
        self.assertIsNone(vec.validate_vector_xyz(6, 0, 0))
        self.assertIsNone(vec.validate_vector_xyz(15, 0, 0))
        self.assertEqual(vec.validate_vector_xyz(7, 0, 0), (7, 0, 0))
        self.assertEqual(vec.validate_vector_xyz(14, 1, 1), (14, 1, 1))

    def test_fontstack_rejects_traversal(self) -> None:
        self.assertIsNone(vec.get_vector_glyphs("../etc/passwd", "0-255", settings=_settings()))
        self.assertIsNone(vec.get_vector_glyphs("Noto Sans Regular", "nope", settings=_settings()))

    def test_host_allowlist(self) -> None:
        st = _settings(lagebild_vector_style_osm="https://tiles.example.invalid/styles/osm.json")
        self.assertTrue(vec._host_allowed("https://tiles.example.invalid/data/1", st))
        self.assertFalse(vec._host_allowed("https://evil.example/data/1", st))
        self.assertFalse(vec._host_allowed("file:///etc/passwd", st))

    def test_phosphor_shifts_blue_toward_green(self) -> None:
        c = vec.phosphor_css_color("#0000ff", dark=True)
        self.assertTrue(c.startswith("#"))
        g = int(c[3:5], 16)
        b = int(c[5:7], 16)
        self.assertGreater(g, b)


class VectorLayerJsTests(unittest.TestCase):
    def test_detail_hides_buildings_at_low_tier(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not on PATH")
        js = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "static", "portal", "lagebild-vector-layers.js")
        )
        script = f"""
const v = require({json.dumps(js)});
const b = {{id:"building", "source-layer":"building"}};
const m = {{id:"highway-motorway", "source-layer":"transportation", filter:["==","class","motorway"]}};
console.log(JSON.stringify({{
  lowB: v.visibilityFor(b, 0),
  highB: v.visibilityFor(b, 2),
  lowM: v.visibilityFor(m, 0),
  grpB: v.groupOf(b),
}}));
"""
        row = json.loads(subprocess.check_output([node, "-e", script], text=True).strip())
        self.assertEqual(row["lowB"], "none")
        self.assertEqual(row["highB"], "visible")
        self.assertEqual(row["lowM"], "visible")
        self.assertEqual(row["grpB"], "building")


if __name__ == "__main__":
    unittest.main()
