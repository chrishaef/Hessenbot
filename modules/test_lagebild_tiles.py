#!/usr/bin/env python3
# Unit tests: Lagebild tile proxy/cache (hit/miss, trim, offline, path safety,
# body cap, redirects, singleflight, theme styles, route).
# Run: python -m pytest modules/test_lagebild_tiles.py -q

from __future__ import annotations

import math
import os
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest import mock

from modules import lagebild_tiles as tiles

PLACEHOLDER_LIGHT = "https://tiles.example.invalid/light/{z}/{x}/{y}.png"
PLACEHOLDER_DARK = "https://tiles.example.invalid/dark/{z}/{x}/{y}.png"


def _png(n: int = 64) -> bytes:
    return tiles.PNG_MAGIC + b"\x00" * n


def _settings(root: str, **kwargs) -> SimpleNamespace:
    base = dict(
        lagebild_enabled=True,
        lagebild_tile_cache_dir=root,
        lagebild_tile_cache_mb=16,
        lagebild_tile_url_light=PLACEHOLDER_LIGHT,
        lagebild_tile_url_dark=PLACEHOLDER_DARK,
        lagebild_tile_user_agent="",
        lagebild_tile_attribution="",
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


def _frankfurt_z8() -> tuple[int, int]:
    lon, lat = 8.7, 50.1
    x = int((lon + 180.0) / 360.0 * 256)
    lat_rad = math.radians(lat)
    y = int(
        (1.0 - math.log(math.tan(lat_rad) + 1.0 / math.cos(lat_rad)) / math.pi) / 2.0 * 256
    )
    return x, y


class TileValidationTests(unittest.TestCase):
    def test_zoom_and_xy_bounds(self) -> None:
        self.assertIsNone(tiles.validate_tile_xyz(7, 0, 0))
        self.assertIsNone(tiles.validate_tile_xyz(12, 0, 0))
        self.assertEqual(tiles.validate_tile_xyz(8, 0, 0), (8, 0, 0))
        self.assertIsNone(tiles.validate_tile_xyz(8, -1, 0))
        self.assertIsNone(tiles.validate_tile_xyz(8, 256, 0))
        self.assertEqual(tiles.validate_tile_xyz(8, 255, 255), (8, 255, 255))

    def test_path_stays_in_cache_root_with_style(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = tiles.cache_file_path(9, 1, 2, root=td, style="dark")
            self.assertTrue(path.startswith(os.path.abspath(td) + os.sep))
            self.assertTrue(path.endswith(os.path.join("dark", "9", "1", "2.png")))
            self.assertIsNone(tiles.validate_tile_xyz("9", "../x", "1"))

    def test_default_user_agent_is_hessenbot_v1_0(self) -> None:
        self.assertEqual(tiles.DEFAULT_USER_AGENT, "hessenbot-v1.0")
        self.assertEqual(
            tiles.tile_user_agent(_settings("/tmp", lagebild_tile_user_agent="")),
            "hessenbot-v1.0",
        )

    def test_user_agent_strips_crlf_and_caps_length(self) -> None:
        evil = "evil\r\nX-Injected: 1"
        self.assertEqual(tiles.sanitize_user_agent(evil), "evilX-Injected: 1")
        self.assertNotIn("\r", tiles.sanitize_user_agent(evil))
        self.assertNotIn("\n", tiles.sanitize_user_agent(evil))
        long_ua = "A" * 500
        self.assertEqual(len(tiles.sanitize_user_agent(long_ua)), 200)
        self.assertEqual(tiles.sanitize_user_agent("   "), "hessenbot-v1.0")

    def test_tiles_configured_requires_http_scheme(self) -> None:
        root = "/tmp"
        self.assertFalse(
            tiles.tiles_configured(
                _settings(root, lagebild_tile_url_light="file:///tmp/{z}/{x}/{y}.png", lagebild_tile_url_dark="")
            )
        )
        self.assertFalse(
            tiles.tiles_configured(
                _settings(root, lagebild_tile_url_light="ftp://x/{z}/{x}/{y}.png", lagebild_tile_url_dark="")
            )
        )
        self.assertTrue(
            tiles.tiles_configured(
                _settings(
                    root,
                    lagebild_tile_url_light="https://tiles.example.invalid/{z}/{x}/{y}.png",
                    lagebild_tile_url_dark="",
                )
            )
        )
        info = tiles.map_payload_fields(
            center={"lat": 50.1, "lon": 8.7},
            radius_km=75,
            settings=_settings(
                root,
                lagebild_tile_url_light="not-a-url/{z}/{x}/{y}.png",
                lagebild_tile_url_dark="",
            ),
        )
        self.assertFalse(info["tile_ready"])

    def test_zoom_for_radius(self) -> None:
        from modules.lagebild_radar_geo import radar_radius_px

        z30 = tiles.zoom_for_radius_km(30, 50.0)
        z100 = tiles.zoom_for_radius_km(100, 50.0)
        self.assertGreaterEqual(z30, tiles.ZOOM_MIN)
        self.assertLessEqual(z30, tiles.ZOOM_MAX)
        # Smaller radius → higher zoom (more detail / less geographic span).
        self.assertGreaterEqual(z30, z100)
        # Regression: fixed radar ring (0.46·canvas) at R=30 must exceed zoom 8.
        r_ring = radar_radius_px(350.0, 350.0)
        z_cont = tiles.zoom_for_radar_scale(30.0, 50.35, r_ring)
        self.assertGreaterEqual(z_cont, 9.0)

    def test_radar_scale_zoom_matches_km_per_pixel(self) -> None:
        """Circle edge at radius_px must represent radius_km at lat (Web Mercator)."""
        from modules.lagebild_radar_geo import radar_radius_px

        lat = 50.1
        radius_km = 30.0
        radius_px = radar_radius_px(350.0, 350.0)
        z = tiles.zoom_for_radar_scale(radius_km, lat, radius_px)
        mpp = tiles.mercator_meters_per_pixel(lat, z)
        geo_radius_km = (mpp * radius_px) / 1000.0
        self.assertAlmostEqual(geo_radius_km, radius_km, places=2)

    def test_kassel_outside_30km_radar_scale(self) -> None:
        """Wetterau bot + 30 km: Kassel (~100 km) must lie outside the circle."""
        import math

        bot_lat, bot_lon = 50.35, 8.75
        kassel_lat, kassel_lon = 51.31, 9.49

        def hav(a_lat: float, a_lon: float, b_lat: float, b_lon: float) -> float:
            r = 6371.0
            p1, p2 = math.radians(a_lat), math.radians(b_lat)
            dphi = math.radians(b_lat - a_lat)
            dl = math.radians(b_lon - a_lon)
            h = (
                math.sin(dphi / 2) ** 2
                + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
            )
            return 2 * r * math.asin(math.sqrt(h))

        dist = hav(bot_lat, bot_lon, kassel_lat, kassel_lon)
        self.assertGreater(dist, 80.0)
        from modules.lagebild_radar_geo import radar_radius_px

        radius_km = 30.0
        radius_px = radar_radius_px(350.0, 350.0)
        # Equirectangular radar project (same as lagebild-radar.js).
        d_lat = math.radians(kassel_lat - bot_lat)
        d_lon = math.radians(kassel_lon - bot_lon)
        cos = math.cos(math.radians(bot_lat))
        north = d_lat * 6371.0
        east = d_lon * cos * 6371.0
        scale = radius_px / radius_km
        px = math.hypot(east * scale, north * scale)
        self.assertGreater(px, radius_px)
        z = tiles.zoom_for_radar_scale(radius_km, bot_lat, radius_px)
        geo_r = tiles.mercator_meters_per_pixel(bot_lat, z) * radius_px / 1000.0
        self.assertAlmostEqual(geo_r, radius_km, places=2)
        self.assertGreater(dist, geo_r)

    def test_region_pad_covers_circle_edge_tiles(self) -> None:
        pad30 = tiles.region_pad_km(30, zoom=10)
        pad100 = tiles.region_pad_km(100, zoom=8)
        self.assertGreater(pad30, 30.0)
        self.assertGreater(pad100, 100.0)
        self.assertGreater(pad30, 35.0)

    def test_frankfurt_erfurt_span_needs_wide_pad_at_wrong_old_zoom(self) -> None:
        """Regression: pad must exceed radius so circle-edge tiles are served."""
        # At radius 30 the old pad floor of 40 km was OK only when scale matched;
        # ensure pad always exceeds the radar radius itself.
        for z in (8, 9, 10, 11):
            self.assertGreater(tiles.region_pad_km(30, zoom=z), 30.0)
            self.assertGreater(tiles.region_pad_km(100, zoom=z), 100.0)


class TileCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.root = self._td.name
        tiles.reset_rate_limit_for_tests()

    def tearDown(self) -> None:
        self._td.cleanup()
        tiles.reset_rate_limit_for_tests()

    def test_cache_hit_skips_upstream(self) -> None:
        payload = _png(64)
        tiles.write_cached_tile(9, 10, 11, payload, root=self.root, max_mb=16, style="light")
        with mock.patch.object(tiles, "fetch_upstream_tile") as fetch, mock.patch.object(
            tiles, "tile_in_bot_region", return_value=True
        ):
            out = tiles.get_tile_bytes(
                9, 10, 11, lat=50.1, lon=8.7, radius_km=75, settings=_settings(self.root)
            )
            fetch.assert_not_called()
        self.assertEqual(out, payload)

    def test_styles_use_separate_cache_paths(self) -> None:
        light = _png(40)
        dark = _png(50)
        tiles.write_cached_tile(9, 1, 1, light, root=self.root, style="light")
        tiles.write_cached_tile(9, 1, 1, dark, root=self.root, style="dark")
        self.assertEqual(tiles.read_cached_tile(9, 1, 1, root=self.root, style="light"), light)
        self.assertEqual(tiles.read_cached_tile(9, 1, 1, root=self.root, style="dark"), dark)
        self.assertNotEqual(
            tiles.cache_file_path(9, 1, 1, root=self.root, style="light"),
            tiles.cache_file_path(9, 1, 1, root=self.root, style="dark"),
        )

    def test_miss_offline_returns_none(self) -> None:
        out = tiles.get_tile_bytes(
            9,
            10,
            11,
            lat=50.1,
            lon=8.7,
            radius_km=75,
            settings=_settings(self.root),
            allow_upstream=False,
        )
        self.assertIsNone(out)

    def test_miss_fetches_and_caches(self) -> None:
        blob = _png(80)

        with mock.patch.object(tiles, "fetch_upstream_tile", return_value=blob):
            with mock.patch.object(tiles, "tile_in_bot_region", return_value=True):
                out = tiles.get_tile_bytes(
                    9, 10, 11, lat=50.1, lon=8.7, radius_km=75, settings=_settings(self.root)
                )
        self.assertEqual(out, blob)
        self.assertEqual(tiles.read_cached_tile(9, 10, 11, root=self.root, style="light"), blob)

    def test_region_reject_via_get_tile_bytes_no_mock(self) -> None:
        with mock.patch.object(tiles, "fetch_upstream_tile") as fetch:
            out = tiles.get_tile_bytes(
                8, 0, 0, lat=50.1, lon=8.7, radius_km=75, settings=_settings(self.root)
            )
        self.assertIsNone(out)
        fetch.assert_not_called()

    def test_region_accepts_frankfurt_tile(self) -> None:
        x, y = _frankfurt_z8()
        blob = _png(40)
        with mock.patch.object(tiles, "fetch_upstream_tile", return_value=blob) as fetch:
            out = tiles.get_tile_bytes(
                8, x, y, lat=50.1, lon=8.7, radius_km=75, settings=_settings(self.root)
            )
        self.assertEqual(out, blob)
        fetch.assert_called_once()

    def test_trim_respects_size_cap_across_styles(self) -> None:
        big = b"X" * (300 * 1024)
        for i in range(3):
            tiles.write_cached_tile(9, i, 1, big, root=self.root, max_mb=512, style="light")
            tiles.write_cached_tile(9, i, 1, big, root=self.root, max_mb=512, style="dark")
        before = tiles._dir_size_bytes(self.root)
        self.assertGreater(before, 1 * 1024 * 1024)
        with mock.patch.object(tiles, "clamp_cache_mb", return_value=1):
            removed = tiles.trim_cache(self.root, max_mb=1)
        self.assertGreater(removed, 0)
        size = tiles._dir_size_bytes(self.root)
        self.assertLessEqual(size, 1 * 1024 * 1024 + 50_000)

    def test_trim_not_on_every_small_write(self) -> None:
        tiles.reset_rate_limit_for_tests()
        with mock.patch.object(tiles, "trim_cache", wraps=tiles.trim_cache) as trim:
            tiles.write_cached_tile(8, 0, 0, _png(100), root=self.root, max_mb=16)
            tiles.write_cached_tile(8, 1, 0, _png(100), root=self.root, max_mb=16)
        trim.assert_not_called()

    def test_fetch_sets_user_agent_and_no_redirects(self) -> None:
        tiles.reset_rate_limit_for_tests()
        captured: dict = {}

        class _Resp:
            status_code = 200
            headers = {"Content-Type": "image/png", "Content-Length": "48"}

            def iter_content(self, chunk_size=8192):
                yield _png(40)

            def close(self):
                pass

        def _get(url, timeout=0, headers=None, stream=False, allow_redirects=True):
            captured["url"] = url
            captured["headers"] = headers or {}
            captured["stream"] = stream
            captured["allow_redirects"] = allow_redirects
            return _Resp()

        with mock.patch("requests.get", side_effect=_get):
            data = tiles.fetch_upstream_tile(
                9,
                1,
                1,
                template=PLACEHOLDER_LIGHT,
                settings=_settings(self.root, lagebild_tile_user_agent="TestTileUA/1.0"),
            )
        self.assertIsNotNone(data)
        self.assertEqual(captured["headers"].get("User-Agent"), "TestTileUA/1.0")
        self.assertEqual(captured["url"], "https://tiles.example.invalid/light/9/1/1.png")
        self.assertTrue(captured["stream"])
        self.assertIs(captured["allow_redirects"], False)

    def test_redirect_returns_none(self) -> None:
        tiles.reset_rate_limit_for_tests()

        class _Resp:
            status_code = 302
            headers = {"Location": "http://169.254.169.254/latest/meta-data"}

            def iter_content(self, chunk_size=8192):
                yield b"secret"
                return
                yield  # pragma: no cover

            def close(self):
                pass

        with mock.patch("requests.get", return_value=_Resp()):
            data = tiles.fetch_upstream_tile(9, 1, 1, template=PLACEHOLDER_LIGHT)
        self.assertIsNone(data)

    def test_upstream_401_logs_throttled_warning(self) -> None:
        tiles.reset_rate_limit_for_tests()

        class _Resp:
            status_code = 401
            headers = {"Content-Type": "text/html"}

            def iter_content(self, chunk_size=8192):
                yield b"<html>401</html>"

            def close(self):
                pass

        with mock.patch("requests.get", return_value=_Resp()), mock.patch.object(
            tiles.logger, "warning"
        ) as warn:
            self.assertIsNone(
                tiles.fetch_upstream_tile(9, 1, 1, template=PLACEHOLDER_LIGHT)
            )
            self.assertIsNone(
                tiles.fetch_upstream_tile(9, 1, 2, template=PLACEHOLDER_LIGHT)
            )
        self.assertEqual(warn.call_count, 1)
        msg = warn.call_args[0][0] % warn.call_args[0][1:]
        self.assertIn("401", msg)
        self.assertNotIn("tiles.example.invalid", msg)
        self.assertNotIn("User-Agent", msg)
        self.assertNotIn("host=", msg)

    def test_oversized_body_rejected(self) -> None:
        tiles.reset_rate_limit_for_tests()

        class _Resp:
            status_code = 200
            headers = {"Content-Type": "image/png"}

            def iter_content(self, chunk_size=8192):
                remaining = tiles.MAX_TILE_BYTES + 8192
                chunk = b"A" * 8192
                while remaining > 0:
                    yield chunk
                    remaining -= len(chunk)

            def close(self):
                pass

        with mock.patch("requests.get", return_value=_Resp()):
            data = tiles.fetch_upstream_tile(9, 2, 2, template=PLACEHOLDER_LIGHT)
        self.assertIsNone(data)

    def test_content_length_over_cap_rejected(self) -> None:
        tiles.reset_rate_limit_for_tests()

        class _Resp:
            status_code = 200
            headers = {
                "Content-Type": "image/png",
                "Content-Length": str(tiles.MAX_TILE_BYTES + 1),
            }

            def iter_content(self, chunk_size=8192):
                yield _png(40)

            def close(self):
                pass

        with mock.patch("requests.get", return_value=_Resp()):
            self.assertIsNone(tiles.fetch_upstream_tile(9, 3, 3, template=PLACEHOLDER_LIGHT))

    def test_429_sets_backoff(self) -> None:
        tiles.reset_rate_limit_for_tests()

        class _Resp:
            status_code = 429
            headers = {"Retry-After": "60"}

            def iter_content(self, chunk_size=8192):
                if False:
                    yield b""

            def close(self):
                pass

        with mock.patch("requests.get", return_value=_Resp()) as get:
            self.assertIsNone(tiles.fetch_upstream_tile(9, 4, 4, template=PLACEHOLDER_LIGHT))
            self.assertIsNone(tiles.fetch_upstream_tile(9, 4, 5, template=PLACEHOLDER_LIGHT))
        self.assertEqual(get.call_count, 1)
        self.assertGreater(tiles._backoff_until, time.time())

    def test_singleflight_one_upstream_call(self) -> None:
        tiles.reset_rate_limit_for_tests()
        blob = _png(50)
        calls = {"n": 0}
        started = threading.Event()
        release = threading.Event()

        def _slow_fetch(z, x, y, **kwargs):
            calls["n"] += 1
            started.set()
            self.assertTrue(release.wait(timeout=2.0))
            return blob

        def _one():
            return tiles.get_tile_bytes(
                9,
                20,
                21,
                lat=50.1,
                lon=8.7,
                radius_km=75,
                settings=_settings(self.root),
            )

        with mock.patch.object(tiles, "fetch_upstream_tile", side_effect=_slow_fetch), mock.patch.object(
            tiles, "tile_in_bot_region", return_value=True
        ):
            with ThreadPoolExecutor(max_workers=4) as pool:
                first = pool.submit(_one)
                self.assertTrue(started.wait(timeout=2.0))
                rest = [pool.submit(_one) for _ in range(3)]
                time.sleep(0.05)
                release.set()
                results = [first.result(timeout=5.0)] + [f.result(timeout=5.0) for f in rest]

        self.assertEqual(calls["n"], 1)
        self.assertEqual(results, [blob, blob, blob, blob])

    def test_empty_tile_urls_no_upstream_and_not_ready(self) -> None:
        with mock.patch.object(tiles, "fetch_upstream_tile") as fetch:
            out = tiles.get_tile_bytes(
                9,
                10,
                11,
                lat=50.1,
                lon=8.7,
                radius_km=75,
                settings=_settings(
                    self.root, lagebild_tile_url_light="", lagebild_tile_url_dark=""
                ),
            )
        self.assertIsNone(out)
        fetch.assert_not_called()
        info = tiles.map_payload_fields(
            center={"lat": 50.1, "lon": 8.7},
            radius_km=75,
            settings=_settings(
                self.root, lagebild_tile_url_light="", lagebild_tile_url_dark=""
            ),
        )
        self.assertFalse(info["tile_ready"])
        self.assertEqual(info["tile_url"], "")
        self.assertEqual(info["tile_url_light"], "")
        self.assertEqual(info["tile_url_dark"], "")

    def test_map_payload_theme_urls(self) -> None:
        info = tiles.map_payload_fields(
            center={"lat": 50.1, "lon": 8.7},
            radius_km=75,
            settings=_settings(self.root),
        )
        self.assertTrue(info["tile_ready"])
        self.assertIn("style=light", info["tile_url_light"])
        self.assertIn("style=dark", info["tile_url_dark"])
        self.assertIn("/api/public/lagebild/tiles/", info["tile_url_light"])
        self.assertNotIn("radius_km", info["tile_url_light"])
        self.assertNotIn("radius_km", info["tile_url_dark"])


class TileRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.root = self._td.name
        tiles.reset_rate_limit_for_tests()
        from modules import admin_web as aw

        self.app = aw.create_app(
            alert_path=os.path.join(self.root, "alert.txt"),
            news_path=os.path.join(self.root, "news.txt"),
            log_dir=self.root,
            admin_username="admin",
            admin_password="test-password-xyz",
            secret_key="unit-test-secret-key-32bytes!!",
            users_db_path=os.path.join(self.root, "users.db"),
            trust_cloudflare_headers=False,
            security_headers=True,
            auth_fail_log=False,
        )
        open(os.path.join(self.root, "alert.txt"), "w", encoding="utf-8").write("x")
        open(os.path.join(self.root, "news.txt"), "w", encoding="utf-8").write("y")
        self.client = self.app.test_client()

    def tearDown(self) -> None:
        self._td.cleanup()
        tiles.reset_rate_limit_for_tests()

    def test_route_404_outside_region(self) -> None:
        with mock.patch("modules.web_lagebild.lagebild_access_allowed", return_value=True), mock.patch(
            "modules.web_lagebild.resolve_bot_center",
            return_value={"lat": 50.1, "lon": 8.7},
        ), mock.patch(
            "modules.lagebild_tiles.cache_root", return_value=self.root
        ), mock.patch(
            "modules.lagebild_tiles.tiles_configured", return_value=True
        ), mock.patch.object(
            tiles, "fetch_upstream_tile"
        ) as fetch:
            resp = self.client.get(
                "/api/public/lagebild/tiles/8/0/0.png?radius_km=75&style=light"
            )
        self.assertEqual(resp.status_code, 404)
        fetch.assert_not_called()

    def test_route_200_from_cache_respects_style(self) -> None:
        x, y = _frankfurt_z8()
        blob = _png(70)
        tiles.write_cached_tile(8, x, y, blob, root=self.root, max_mb=16, style="dark")
        with mock.patch("modules.web_lagebild.lagebild_access_allowed", return_value=True), mock.patch(
            "modules.web_lagebild.resolve_bot_center",
            return_value={"lat": 50.1, "lon": 8.7},
        ), mock.patch(
            "modules.lagebild_tiles.cache_root", return_value=self.root
        ), mock.patch.object(
            tiles, "fetch_upstream_tile"
        ) as fetch:
            resp = self.client.get(
                f"/api/public/lagebild/tiles/8/{x}/{y}.png?radius_km=75&style=dark"
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, blob)
        fetch.assert_not_called()

    def test_route_without_radius_query_uses_max_region(self) -> None:
        x, y = _frankfurt_z8()
        blob = _png(71)
        with mock.patch("modules.web_lagebild.lagebild_access_allowed", return_value=True), mock.patch(
            "modules.web_lagebild.resolve_bot_center",
            return_value={"lat": 50.1, "lon": 8.7},
        ), mock.patch(
            "modules.lagebild_tiles.get_tile_bytes", return_value=blob
        ) as getb:
            resp = self.client.get(
                f"/api/public/lagebild/tiles/8/{x}/{y}.png?style=light"
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, blob)
        kwargs = getb.call_args.kwargs
        # Feste Kachel-Region: 180 km um Bot oder Regionszentrum
        self.assertEqual(kwargs.get("radius_km"), 180)
        self.assertEqual(kwargs.get("style"), "light")

    def test_route_403_when_access_denied(self) -> None:
        with mock.patch("modules.web_lagebild.lagebild_access_allowed", return_value=False):
            resp = self.client.get("/api/public/lagebild/tiles/8/1/1.png")
        self.assertEqual(resp.status_code, 403)

    def test_lagebild_page_includes_portal_particle_background(self) -> None:
        """Same particle shell as Statistik/Befehle (bg-canvas + particles.js)."""
        with mock.patch("modules.web_lagebild.lagebild_access_allowed", return_value=True):
            resp = self.client.get("/lagebild")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn('class="bg-canvas"', html)
        self.assertIn('id="particles"', html)
        self.assertIn("/static/portal/particles.js", html)
        self.assertIn("particles-page", html)
        self.assertIn('id="lagebild-root"', html)
        self.assertIn("/static/portal/lagebild-geo.js", html)
        self.assertIn("/static/portal/lagebild-map-life.js", html)
        self.assertIn("/static/portal/lagebild-vector-layers.js", html)
        self.assertIn("/static/portal/lagebild-radar.js", html)
        self.assertIn("/static/vendor/maplibre/maplibre-gl.js", html)
        # Landesgrenze: Umriss muss vor dem Radar-Skript geladen sein.
        self.assertIn("/static/portal/lagebild-hessen.js", html)
        self.assertLess(
            html.index("/static/portal/lagebild-hessen.js"),
            html.index("/static/portal/lagebild-radar.js"),
        )
        self.assertIn("Landesgrenze Hessen", html)


class AcpConfigFieldTests(unittest.TestCase):
    def test_template_and_form_expose_tile_keys(self) -> None:
        from configparser import ConfigParser

        from modules.admin_config import build_settings_form_html

        path = os.path.join(os.path.dirname(__file__), "..", "config.template")
        tmpl = ConfigParser()
        tmpl.optionxform = str  # type: ignore[method-assign]
        tmpl.read(path, encoding="utf-8")
        self.assertIn("lagebild", tmpl)
        self.assertIn("tileUrlLight", tmpl["lagebild"])
        self.assertIn("tileUrlDark", tmpl["lagebild"])
        self.assertIn("vectorStyleOsm", tmpl["lagebild"])
        self.assertIn("vectorStyleDark", tmpl["lagebild"])
        self.assertIn("tileUserAgent", tmpl["lagebild"])
        self.assertNotIn("tileAuth", tmpl["lagebild"])
        self.assertNotIn("tileUrl", tmpl["lagebild"])
        # Empty defaults — no real host in template.
        self.assertEqual((tmpl["lagebild"].get("tileUrlLight") or "").strip(), "")
        self.assertEqual((tmpl["lagebild"].get("tileUrlDark") or "").strip(), "")
        self.assertEqual((tmpl["lagebild"].get("vectorStyleOsm") or "").strip(), "")
        self.assertEqual((tmpl["lagebild"].get("vectorStyleDark") or "").strip(), "")
        html = build_settings_form_html(tmpl)
        self.assertIn("cfg__lagebild__tileUrlLight", html)
        self.assertIn("cfg__lagebild__tileUrlDark", html)
        self.assertIn("cfg__lagebild__vectorStyleOsm", html)
        self.assertIn("cfg__lagebild__vectorStyleDark", html)
        self.assertIn("cfg__lagebild__tileUserAgent", html)
        self.assertNotIn("meshhessenclient.de", html.lower())
        self.assertNotIn("openstreetmap.org", html.lower())


if __name__ == "__main__":
    unittest.main()
