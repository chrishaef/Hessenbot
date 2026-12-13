#!/usr/bin/env python3
# Unit tests: Lagebild tile proxy/cache (hit/miss, trim, offline, path safety).
# Run: python -m pytest modules/test_lagebild_tiles.py -q

from __future__ import annotations

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from modules import lagebild_tiles as tiles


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
            # Non-int / out-of-range IDs never reach the filesystem.
            self.assertIsNone(tiles.validate_tile_xyz("9", "../x", "1"))
            self.assertIsNone(tiles.validate_tile_xyz(9, "1;rm", 2))

    def test_zoom_for_radius(self) -> None:
        z30 = tiles.zoom_for_radius_km(30, 50.0)
        z100 = tiles.zoom_for_radius_km(100, 50.0)
        self.assertGreaterEqual(z30, tiles.ZOOM_MIN)
        self.assertLessEqual(z30, tiles.ZOOM_MAX)
        self.assertLessEqual(z100, z30)  # wider radius → lower or equal zoom


class TileCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.root = self._td.name
        tiles.reset_rate_limit_for_tests()

    def tearDown(self) -> None:
        self._td.cleanup()
        tiles.reset_rate_limit_for_tests()

    def test_cache_hit_skips_upstream(self) -> None:
        payload = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
        tiles.write_cached_tile(9, 10, 11, payload, root=self.root, max_mb=16)
        with mock.patch.object(tiles, "fetch_upstream_tile") as fetch, mock.patch.object(
            tiles, "tile_in_bot_region", return_value=True
        ):
            out = tiles.get_tile_bytes(
                9,
                10,
                11,
                lat=50.1,
                lon=8.7,
                radius_km=75,
                settings=SimpleNamespace(
                    lagebild_tile_cache_dir=self.root,
                    lagebild_tile_cache_mb=16,
                    lagebild_tile_url="https://example.test/{z}/{x}/{y}.png",
                ),
                allow_upstream=True,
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
            settings=SimpleNamespace(
                lagebild_tile_cache_dir=self.root,
                lagebild_tile_cache_mb=16,
                lagebild_tile_url="https://example.test/{z}/{x}/{y}.png",
            ),
            allow_upstream=False,
        )
        self.assertIsNone(out)

    def test_miss_fetches_and_caches(self) -> None:
        blob = b"\x89PNG\r\n\x1a\n" + b"\x11" * 80

        def _fake_fetch(z, x, y, **kwargs):
            return blob

        settings = SimpleNamespace(
            lagebild_tile_cache_dir=self.root,
            lagebild_tile_cache_mb=16,
            lagebild_tile_url="https://example.test/{z}/{x}/{y}.png",
        )
        with mock.patch.object(tiles, "fetch_upstream_tile", side_effect=_fake_fetch):
            # Bypass region check for fixed xyz near Frankfurt-ish tiles.
            with mock.patch.object(tiles, "tile_in_bot_region", return_value=True):
                out = tiles.get_tile_bytes(
                    9, 10, 11, lat=50.1, lon=8.7, radius_km=75, settings=settings
                )
        self.assertEqual(out, blob)
        self.assertEqual(tiles.read_cached_tile(9, 10, 11, root=self.root), blob)

    def test_trim_respects_size_cap(self) -> None:
        # Write several small tiles then trim aggressively.
        for i in range(8):
            tiles.write_cached_tile(
                8, i, 0, b"\x89PNG" + bytes([i]) * 2000, root=self.root, max_mb=512
            )
        before = tiles._dir_size_bytes(self.root)
        self.assertGreater(before, 0)
        # Cap ~1 KiB effectively by using max_mb via monkey — trim with tiny limit
        # by patching: write uses MiB; call trim with max_mb=0 clamped to 16.
        # Instead delete manually via trim after setting a very small custom limit
        # by temporarily writing oversized and using direct trim with max_mb=16
        # then check that trim with max_mb still works when over.
        removed = tiles.trim_cache(self.root, max_mb=16)
        # 16 MiB is large for our test files — force by calling with fractional via
        # internal byte limit: write huge files.
        big = b"X" * (300 * 1024)
        for i in range(6):
            tiles.write_cached_tile(9, i, 1, big, root=self.root, max_mb=1)
        size = tiles._dir_size_bytes(self.root)
        self.assertLessEqual(size, 1 * 1024 * 1024 + 50_000)
        self.assertGreaterEqual(removed, 0)

    def test_region_rejects_far_tile(self) -> None:
        # Tile on other side of world should not intersect Hessen bot circle.
        self.assertFalse(
            tiles.tile_in_bot_region(8, 0, 0, lat=50.1, lon=8.7, radius_km=75)
        )
        # Tile containing Frankfurt area at z8.
        # Rough: lon 8.7 → x ≈ (8.7+180)/360 * 256
        x = int((8.7 + 180.0) / 360.0 * 256)
        import math

        lat_rad = math.radians(50.1)
        y = int(
            (1.0 - math.log(math.tan(lat_rad) + 1.0 / math.cos(lat_rad)) / math.pi)
            / 2.0
            * 256
        )
        self.assertTrue(
            tiles.tile_in_bot_region(8, x, y, lat=50.1, lon=8.7, radius_km=75)
        )

    def test_fetch_sets_user_agent(self) -> None:
        tiles.reset_rate_limit_for_tests()
        captured = {}

        class _Resp:
            status_code = 200
            headers = {"Content-Type": "image/png"}
            content = b"\x89PNG\r\n\x1a\n" + b"\x22" * 40

        def _get(url, timeout=0, headers=None):
            captured["url"] = url
            captured["headers"] = headers or {}
            return _Resp()

        with mock.patch("requests.get", side_effect=_get):
            data = tiles.fetch_upstream_tile(
                9,
                1,
                1,
                template="https://example.test/{z}/{x}/{y}.png",
            )
        self.assertIsNotNone(data)
        self.assertIn("HessenbotLagebild", captured["headers"].get("User-Agent", ""))
        self.assertEqual(captured["url"], "https://example.test/9/1/1.png")

    def test_map_payload_tile_ready(self) -> None:
        info = tiles.map_payload_fields(
            center={"lat": 50.1, "lon": 8.7},
            radius_km=75,
            detail=50,
            opacity=45,
            settings=SimpleNamespace(lagebild_enabled=True, lagebild_tile_url=""),
        )
        self.assertTrue(info["tile_ready"])
        self.assertIn("{z}", info["tile_url"])
        self.assertIn("/api/public/lagebild/tiles/", info["tile_url"])
        self.assertIn("OpenStreetMap", info["attribution"])


if __name__ == "__main__":
    unittest.main()
