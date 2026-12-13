#!/usr/bin/env python3
# Geometry parity: Python module ↔ lagebild-geo.js (review W1–W3).
# Run: python3 -m pytest modules/test_lagebild_radar_geo.py -q

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import unittest

from modules import lagebild_radar_geo as geo


class RadarGeoPythonTests(unittest.TestCase):
    def test_radar_radius_matches_ring_fraction(self) -> None:
        self.assertAlmostEqual(geo.radar_radius_px(700, 700), 700 * geo.RADAR_RADIUS_FRAC, places=4)
        self.assertAlmostEqual(geo.radar_radius_px(280, 280), 280 * 0.46, places=4)

    def test_zoom_at_desktop_30km_ring_matches_label(self) -> None:
        lat = 50.35
        r_px = geo.radar_radius_px(350, 350)
        z = geo.clamp_view_zoom(
            geo.zoom_for_radar_scale(30.0, lat, r_px),
            geo.VIEW_ZOOM_MIN,
            geo.VIEW_ZOOM_MAX,
        )
        self.assertGreaterEqual(z, 9.0)
        geo_km = geo.geo_radius_km_at_view(lat, z, r_px)
        self.assertAlmostEqual(geo_km, 30.0, places=1)

    def test_mobile_100km_not_clamped_to_native_z8(self) -> None:
        """VIEW_ZOOM_MIN=7: 280px canvas must show ~100 km at the outer ring."""
        lat = 50.35
        r_px = geo.radar_radius_px(280, 280)
        z_raw = geo.zoom_for_radar_scale(100.0, lat, r_px)
        self.assertLess(z_raw, 8.0)
        z = geo.clamp_view_zoom(z_raw, geo.VIEW_ZOOM_MIN, geo.VIEW_ZOOM_MAX)
        self.assertLess(z, 8.0)
        geo_km = geo.geo_radius_km_at_view(lat, z, r_px)
        self.assertAlmostEqual(geo_km, 100.0, places=1)
        # Old bug: clamp to native 8 shrinks the map (−45 %).
        geo_wrong = geo.geo_radius_km_at_view(lat, 8.0, r_px)
        self.assertLess(geo_wrong, 60.0)

    def test_detail_native_zoom_tiers(self) -> None:
        self.assertEqual(geo.detail_native_zoom_tier(0), 9)
        self.assertEqual(geo.detail_native_zoom_tier(34), 9)
        self.assertEqual(geo.detail_native_zoom_tier(50), 10)
        self.assertEqual(geo.detail_native_zoom_tier(100), 11)

    def test_window_minutes_api(self) -> None:
        self.assertEqual(geo.parse_window_seconds(window_min=60), 3600)
        self.assertEqual(geo.parse_window_seconds(window_min=1), 60)
        self.assertEqual(geo.parse_window_seconds(window_s=300), 300)

    def test_kassel_outside_30km_on_ring(self) -> None:
        bot_lat, bot_lon = 50.35, 8.75
        kassel_lat, kassel_lon = 51.31, 9.49
        radius_km = 30.0
        r_px = geo.radar_radius_px(350, 350)
        ex, ny = geo.project_equirect_km(
            kassel_lat, kassel_lon, bot_lat, bot_lon, radius_km, r_px
        )
        dist_px = math.hypot(ex, ny)
        self.assertGreater(dist_px, r_px)

    def test_js_geo_module_matches_python(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not on PATH")
        js_path = os.path.join(
            os.path.dirname(__file__), "..", "static", "portal", "lagebild-geo.js"
        )
        script = f"""
const g = require({json.dumps(os.path.abspath(js_path))});
const cases = [
  [50.35, 30, 350, 350],
  [50.35, 100, 280, 280],
  [50.1, 75, 500, 480],
];
for (const [lat, rKm, w, h] of cases) {{
  const rpx = g.radarRadiusPx(w, h);
  const z = g.clampViewZoom(
    g.zoomForRadarScale(lat, rKm, rpx),
    g.VIEW_ZOOM_MIN,
    g.VIEW_ZOOM_MAX
  );
  console.log(JSON.stringify({{ lat, rKm, w, h, rpx, z, geo: g.geoRadiusKmAtView(lat, z, rpx) }}));
}}
const detailCases = [[0, 9, 0], [34, 9, 0], [35, 10, 1], [69, 10, 1], [70, 11, 2], [100, 11, 2]];
for (const [d, nz, vt] of detailCases) {{
  console.log(JSON.stringify({{ detail: d, nz: g.detailNativeZoomTier(d), vt: g.detailVisualTier(d) }}));
}}
for (const [raw, exp] of [[0, 1], [1, 1], [60, 60], [120, 90], [\"x\", 60]]) {{
  console.log(JSON.stringify({{ raw, wm: g.clampWindowMinutes(raw) }}));
}}
"""
        out = subprocess.check_output([node, "-e", script], text=True)
        for line in out.strip().splitlines():
            row = json.loads(line)
            if "wm" in row:
                self.assertEqual(geo.clamp_window_minutes(row["raw"]), row["wm"])
                continue
            if "nz" in row:
                self.assertEqual(geo.detail_native_zoom_tier(row["detail"]), row["nz"])
                self.assertEqual(geo.detail_visual_tier(row["detail"]), row["vt"])
                continue
            r_px = geo.radar_radius_px(row["w"], row["h"])
            self.assertAlmostEqual(r_px, row["rpx"], places=3)
            z = geo.clamp_view_zoom(
                geo.zoom_for_radar_scale(row["rKm"], row["lat"], r_px),
                geo.VIEW_ZOOM_MIN,
                geo.VIEW_ZOOM_MAX,
            )
            self.assertAlmostEqual(z, row["z"], places=4)
            py_geo = geo.geo_radius_km_at_view(row["lat"], z, r_px)
            self.assertAlmostEqual(py_geo, row["geo"], places=2)


if __name__ == "__main__":
    unittest.main()