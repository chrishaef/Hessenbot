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

    def test_mobile_180km_follows_radius(self) -> None:
        """Regression: mit VIEW_ZOOM_MIN=7 blieb die Karte am Handy ab ~125 km stehen."""
        lat = 50.53
        r_px = geo.radar_radius_px(280, 280)
        z_raw = geo.zoom_for_radar_scale(180.0, lat, r_px)
        self.assertLess(z_raw, 7.0)
        z = geo.clamp_view_zoom(z_raw, geo.VIEW_ZOOM_MIN, geo.VIEW_ZOOM_MAX)
        self.assertAlmostEqual(z, z_raw, places=6)
        self.assertAlmostEqual(geo.geo_radius_km_at_view(lat, z, r_px), 180.0, places=1)

    def test_gl_zoom_is_one_below_view_zoom(self) -> None:
        # MapLibre: Welt = 512 px bei Zoom 0 → halbe Meter/Pixel gegenüber Leaflet.
        self.assertEqual(geo.gl_zoom_for_view(7.9), 6.9)
        from modules.lagebild_vector import VECTOR_ZOOM_MIN

        r_px = geo.radar_radius_px(280, 280)
        gl = geo.gl_zoom_for_view(geo.zoom_for_radar_scale(180.0, 50.53, r_px))
        self.assertGreaterEqual(math.floor(gl), VECTOR_ZOOM_MIN)

    def test_projection_matches_web_mercator_basemap(self) -> None:
        """Radar-Pixel = Kartenpixel: Vergleich mit der Mercator-Kachelformel."""
        c_lat, c_lon, radius_km, r_px = 50.53, 9.15, 135.0, 322.0
        zoom = geo.zoom_for_radar_scale(radius_km, c_lat, r_px)
        world = 256.0 * (2.0**zoom)

        def tile_px(lat: float, lon: float) -> tuple[float, float]:
            x = (lon + 180.0) / 360.0 * world
            y = (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * world
            return x, y

        cx, cy = tile_px(c_lat, c_lon)
        for lat, lon in ((51.6578, 9.4), (49.3956, 8.83), (50.0, 7.7725), (50.4, 10.2364)):
            ex, ny = geo.project_radar_px(lat, lon, c_lat, c_lon, radius_km, r_px)
            tx, ty = tile_px(lat, lon)
            self.assertAlmostEqual(ex, tx - cx, delta=0.3)
            self.assertAlmostEqual(-ny, ty - cy, delta=0.3)

    def test_hessen_outline_fits_default_view(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not on PATH")
        js = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "static", "portal", "lagebild-hessen.js")
        )
        script = f"const h = require({json.dumps(js)}); console.log(JSON.stringify(h));"
        data = json.loads(subprocess.check_output([node, "-e", script], encoding="utf-8"))
        self.assertEqual(data["name"], "Hessen")
        ring = data["rings"][0]
        self.assertGreater(len(ring), 300)
        lats = [p[0] for p in ring]
        lons = [p[1] for p in ring]
        # Bekannte Ausdehnung Hessens (Nord-/Südspitze, West-/Ostrand)
        self.assertAlmostEqual(min(lats), 49.395, delta=0.01)
        self.assertAlmostEqual(max(lats), 51.658, delta=0.01)
        self.assertAlmostEqual(min(lons), 7.772, delta=0.01)
        self.assertAlmostEqual(max(lons), 10.236, delta=0.01)
        # Default-Ansicht (viewLat/viewLon/radiusKm aus config.template) zeigt alles.
        import configparser

        cfg = configparser.ConfigParser()
        cfg.read(
            os.path.join(os.path.dirname(__file__), "..", "config.template"), encoding="utf-8"
        )
        v_lat = cfg.getfloat("lagebild", "viewLat")
        v_lon = cfg.getfloat("lagebild", "viewLon")
        radius = cfg.getfloat("lagebild", "radiusKm")
        far = max(
            math.hypot(*geo.mercator_offset_km(lat, lon, v_lat, v_lon)) for lat, lon in ring
        )
        self.assertLess(far, radius)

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
for (const [lat, lon] of [[51.66, 9.4], [49.4, 8.83], [50.0, 7.77]]) {{
  const o = g.mercatorOffsetKm(lat, lon, 50.53, 9.15);
  console.log(JSON.stringify({{ merc: [lat, lon], east: o.east, north: o.north, gl: g.glZoomForView(7.25) }}));
}}
for (const [raw, exp] of [[0, 1], [1, 1], [60, 60], [120, 90], [\"x\", 60]]) {{
  console.log(JSON.stringify({{ raw, wm: g.clampWindowMinutes(raw) }}));
}}
"""
        out = subprocess.check_output([node, "-e", script], text=True)
        for line in out.strip().splitlines():
            row = json.loads(line)
            if "merc" in row:
                east, north = geo.mercator_offset_km(row["merc"][0], row["merc"][1], 50.53, 9.15)
                self.assertAlmostEqual(east, row["east"], places=6)
                self.assertAlmostEqual(north, row["north"], places=6)
                self.assertAlmostEqual(geo.gl_zoom_for_view(7.25), row["gl"], places=9)
                continue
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