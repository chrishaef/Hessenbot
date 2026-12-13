#!/usr/bin/env python3
# Unit tests: Lagebild tile proxy/cache (hit/miss, trim, offline, path safety,
# body cap, redirects, singleflight, route).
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


def _png(n: int = 64) -> bytes:
    return tiles.PNG_MAGIC + b"\x00" * n


def _settings(root: str, **kwargs) -> SimpleNamespace:
    base = dict(
        lagebild_enabled=True,
        lagebild_tile_cache_dir=root,
        lagebild_tile_cache_mb=16,
        lagebild_tile_url="https://example.test/{z}/{x}/{y}.png",
        lagebild_tile_user_agent="",
        lagebild_tile_auth="",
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
        self.assertIsNone(tiles.validate_tile_xyz(8, 256, 0))  # 2^8 = 256
        self.assertEqual(tiles.validate_tile_xyz(8, 255, 255), (8, 255, 255))

    def test_path_stays_in_cache_root(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = tiles.cache_file_path(9, 1, 2, root=td)
            self.assertTrue(path.startswith(os.path.abspath(td) + os.sep))
            self.assertTrue(path.endswith(os.path.join("9", "1", "2.png")))
            self.assertIsNone(tiles.validate_tile_xyz("9", "../x", "1"))
            self.assertIsNone(tiles.validate_tile_xyz(9, "1;rm", 2))

    def test_zoom_for_radius(self) -> None:
        z30 = tiles.zoom_for_radius_km(30, 50.0)
        z100 = tiles.zoom_for_radius_km(100, 50.0)
        self.assertGreaterEqual(z30, tiles.ZOOM_MIN)
        self.assertLessEqual(z30, tiles.ZOOM_MAX)
        self.assertLessEqual(z100, z30)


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
        tiles.write_cached_tile(9, 10, 11, payload, root=self.root, max_mb=16)
        with mock.patch.object(tiles, "fetch_upstream_tile") as fetch, mock.patch.object(
            tiles, "tile_in_bot_region", return_value=True
        ):
            out = tiles.get_tile_bytes(
                9, 10, 11, lat=50.1, lon=8.7, radius_km=75, settings=_settings(self.root)
            )
            fetch.assert_not_called()
        self.assertEqual(out, payload)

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

        def _fake_fetch(z, x, y, **kwargs):
            return blob

        with mock.patch.object(tiles, "fetch_upstream_tile", side_effect=_fake_fetch):
            with mock.patch.object(tiles, "tile_in_bot_region", return_value=True):
                out = tiles.get_tile_bytes(
                    9, 10, 11, lat=50.1, lon=8.7, radius_km=75, settings=_settings(self.root)
                )
        self.assertEqual(out, blob)
        self.assertEqual(tiles.read_cached_tile(9, 10, 11, root=self.root), blob)

    def test_region_reject_via_get_tile_bytes_no_mock(self) -> None:
        """Production gate: far XYZ must not fetch (W7)."""
        with mock.patch.object(tiles, "fetch_upstream_tile") as fetch:
            out = tiles.get_tile_bytes(
                8, 0, 0, lat=50.1, lon=8.7, radius_km=75, settings=_settings(self.root)
            )
        self.assertIsNone(out)
        fetch.assert_not_called()

    def test_region_accepts_frankfurt_tile(self) -> None:
        x, y = _frankfurt_z8()
        self.assertTrue(tiles.tile_in_bot_region(8, x, y, lat=50.1, lon=8.7, radius_km=75))
        blob = _png(40)
        with mock.patch.object(tiles, "fetch_upstream_tile", return_value=blob) as fetch:
            out = tiles.get_tile_bytes(
                8, x, y, lat=50.1, lon=8.7, radius_km=75, settings=_settings(self.root)
            )
        self.assertEqual(out, blob)
        fetch.assert_called_once()

    def test_trim_respects_size_cap(self) -> None:
        big = b"X" * (300 * 1024)
        for i in range(6):
            tiles.write_cached_tile(9, i, 1, big, root=self.root, max_mb=512)
        before = tiles._dir_size_bytes(self.root)
        self.assertGreater(before, 1 * 1024 * 1024)
        # Production clamps to ≥16 MiB; patch for a 1 MiB budget in this unit test.
        with mock.patch.object(tiles, "clamp_cache_mb", return_value=1):
            removed = tiles.trim_cache(self.root, max_mb=1)
        self.assertGreater(removed, 0)
        size = tiles._dir_size_bytes(self.root)
        self.assertLessEqual(size, 1 * 1024 * 1024 + 50_000)

    def test_trim_not_on_every_small_write(self) -> None:
        """W5: small writes under cap skip full trim_cache walk."""
        tiles.reset_rate_limit_for_tests()
        with mock.patch.object(tiles, "trim_cache", wraps=tiles.trim_cache) as trim:
            tiles.write_cached_tile(8, 0, 0, _png(100), root=self.root, max_mb=16)
            tiles.write_cached_tile(8, 1, 0, _png(100), root=self.root, max_mb=16)
        # Under estimate and under N writes → trim_cache should not run.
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
                template="https://example.test/{z}/{x}/{y}.png",
                settings=_settings(self.root, lagebild_tile_user_agent="HessenbotTest/9"),
            )
        self.assertIsNotNone(data)
        self.assertEqual(captured["headers"].get("User-Agent"), "HessenbotTest/9")
        self.assertEqual(captured["url"], "https://example.test/9/1/1.png")
        self.assertTrue(captured["stream"])
        self.assertIs(captured["allow_redirects"], False)

    def test_redirect_returns_none(self) -> None:
        """W2: 302 must not be followed / cached."""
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
            data = tiles.fetch_upstream_tile(
                9, 1, 1, template="https://example.test/{z}/{x}/{y}.png"
            )
        self.assertIsNone(data)

    def test_oversized_body_rejected(self) -> None:
        """W1: body over MAX_TILE_BYTES → None, nothing cached."""
        tiles.reset_rate_limit_for_tests()

        class _Resp:
            status_code = 200
            headers = {"Content-Type": "image/png"}

            def iter_content(self, chunk_size=8192):
                # Stream past cap without Content-Length.
                remaining = tiles.MAX_TILE_BYTES + 8192
                chunk = b"A" * 8192
                while remaining > 0:
                    yield chunk
                    remaining -= len(chunk)

            def close(self):
                pass

        with mock.patch("requests.get", return_value=_Resp()):
            data = tiles.fetch_upstream_tile(
                9, 2, 2, template="https://example.test/{z}/{x}/{y}.png"
            )
        self.assertIsNone(data)
        self.assertIsNone(tiles.read_cached_tile(9, 2, 2, root=self.root))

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
            self.assertIsNone(
                tiles.fetch_upstream_tile(
                    9, 3, 3, template="https://example.test/{z}/{x}/{y}.png"
                )
            )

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
            self.assertIsNone(
                tiles.fetch_upstream_tile(
                    9, 4, 4, template="https://example.test/{z}/{x}/{y}.png"
                )
            )
            # Second call during backoff should not hit network again.
            self.assertIsNone(
                tiles.fetch_upstream_tile(
                    9, 4, 5, template="https://example.test/{z}/{x}/{y}.png"
                )
            )
        self.assertEqual(get.call_count, 1)
        self.assertGreater(tiles._backoff_until, time.time())

    def test_singleflight_one_upstream_call(self) -> None:
        """W3/W7: parallel misses for same tile → one upstream fetch."""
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
        self.assertEqual(tiles.read_cached_tile(9, 20, 21, root=self.root), blob)

    def test_empty_tile_url_no_upstream_and_not_ready(self) -> None:
        """W4: empty tileUrl → no OSM, tile_ready False."""
        with mock.patch.object(tiles, "fetch_upstream_tile") as fetch:
            out = tiles.get_tile_bytes(
                9,
                10,
                11,
                lat=50.1,
                lon=8.7,
                radius_km=75,
                settings=_settings(self.root, lagebild_tile_url=""),
            )
        self.assertIsNone(out)
        fetch.assert_not_called()
        info = tiles.map_payload_fields(
            center={"lat": 50.1, "lon": 8.7},
            radius_km=75,
            settings=_settings(self.root, lagebild_tile_url=""),
        )
        self.assertFalse(info["tile_ready"])
        self.assertEqual(info["tile_url"], "")
        self.assertFalse(info["upstream_configured"])

    def test_map_payload_tile_ready_when_configured(self) -> None:
        info = tiles.map_payload_fields(
            center={"lat": 50.1, "lon": 8.7},
            radius_km=75,
            detail=50,
            opacity=45,
            settings=_settings(self.root),
        )
        self.assertTrue(info["tile_ready"])
        self.assertIn("{z}", info["tile_url"])
        self.assertIn("/api/public/lagebild/tiles/", info["tile_url"])
        self.assertIn("OpenStreetMap", info["attribution"])

    def test_auth_header_forms(self) -> None:
        self.assertEqual(
            tiles._request_headers(_settings(self.root, lagebild_tile_auth="secret")).get(
                "Authorization"
            ),
            "Bearer secret",
        )
        self.assertEqual(
            tiles._request_headers(
                _settings(self.root, lagebild_tile_auth="Bearer abc")
            ).get("Authorization"),
            "Bearer abc",
        )
        h = tiles._request_headers(
            _settings(self.root, lagebild_tile_auth="X-Api-Key: tok")
        )
        self.assertEqual(h.get("X-Api-Key"), "tok")
        self.assertNotIn("Authorization", h)


class TileRouteTests(unittest.TestCase):
    """W7: Flask route against production order (access → region → cache/upstream)."""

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
            "modules.lagebild_tiles.upstream_template",
            return_value="https://example.test/{z}/{x}/{y}.png",
        ), mock.patch(
            "modules.lagebild_tiles.tiles_configured", return_value=True
        ), mock.patch.object(
            tiles, "fetch_upstream_tile"
        ) as fetch:
            # get_tile_bytes is imported inside the route from lagebild_tiles
            resp = self.client.get("/api/public/lagebild/tiles/8/0/0.png?radius_km=75")
        self.assertEqual(resp.status_code, 404)
        fetch.assert_not_called()

    def test_route_200_from_cache(self) -> None:
        x, y = _frankfurt_z8()
        blob = _png(70)
        tiles.write_cached_tile(8, x, y, blob, root=self.root, max_mb=16)
        with mock.patch("modules.web_lagebild.lagebild_access_allowed", return_value=True), mock.patch(
            "modules.web_lagebild.resolve_bot_center",
            return_value={"lat": 50.1, "lon": 8.7},
        ), mock.patch(
            "modules.settings.lagebild_tile_cache_dir", self.root, create=True
        ), mock.patch(
            "modules.lagebild_tiles.cache_root", return_value=self.root
        ), mock.patch.object(
            tiles, "fetch_upstream_tile"
        ) as fetch:
            resp = self.client.get(f"/api/public/lagebild/tiles/8/{x}/{y}.png?radius_km=75")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, blob)
        self.assertEqual(resp.mimetype, "image/png")
        self.assertIn("max-age", (resp.headers.get("Cache-Control") or "").lower())
        fetch.assert_not_called()

    def test_route_403_when_access_denied(self) -> None:
        with mock.patch("modules.web_lagebild.lagebild_access_allowed", return_value=False):
            resp = self.client.get("/api/public/lagebild/tiles/8/1/1.png")
        self.assertEqual(resp.status_code, 403)


if __name__ == "__main__":
    unittest.main()
