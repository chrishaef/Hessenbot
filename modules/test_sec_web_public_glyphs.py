#!/usr/bin/env python3
# Sicherheit (L18): Glyphen-Proxy des Lagebilds — nur Schriften des geladenen Styles,
# nur 256er-Blöcke, Fehltreffer kurz merken, Retry-After gedeckelt.
# Run: python -m pytest modules/test_sec_web_public_glyphs.py -q

from __future__ import annotations

import json
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from modules import lagebild_tiles as tiles
from modules import lagebild_vector as vec

STYLE_URL = "https://tiles.example.invalid/styles/osm.json"
TILE_URL = "https://raster.example.invalid/{z}/{x}/{y}.png"
STYLE = {
    "version": 8,
    "sources": {
        "basemap": {
            "type": "vector",
            "tiles": ["https://tiles.example.invalid/data/{z}/{x}/{y}"],
        }
    },
    "layers": [
        {"id": "bg", "type": "background"},
        {
            "id": "place",
            "type": "symbol",
            "source": "basemap",
            "layout": {"text-font": ["Noto Sans Regular"], "text-field": "{name}"},
        },
        {
            "id": "road",
            "type": "symbol",
            "source": "basemap",
            "layout": {"text-font": ["literal", ["Noto Sans Bold", "Noto Sans Regular"]]},
        },
        {
            "id": "poi",
            "type": "symbol",
            "source": "basemap",
            "layout": {"text-font": {"stops": [[6, ["Noto Sans Italic"]], [10, ["Noto Sans Bold"]]]}},
        },
    ],
    "glyphs": "https://tiles.example.invalid/fonts/{fontstack}/{range}.pbf",
}
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


class _Resp:
    def __init__(self, status: int = 200, body: bytes = b"{}", headers: dict | None = None) -> None:
        self.status_code = status
        self.headers = headers or {}
        self._body = body

    def iter_content(self, chunk_size: int = 16384):
        yield self._body

    def close(self) -> None:
        pass


class _Upstream:
    """requests.get-Ersatz: liefert den Style, zählt und beantwortet Glyphen-Abrufe."""

    def __init__(self, glyph: _Resp) -> None:
        self.glyph = glyph
        self.glyph_urls: list[str] = []
        self.style_calls = 0

    def __call__(self, url, **kwargs):
        if url == STYLE_URL:
            self.style_calls += 1
            return _Resp(200, json.dumps(STYLE).encode())
        if "/fonts/" in url:
            self.glyph_urls.append(url)
            return self.glyph
        if "raster.example.invalid" in url:
            return _Resp(200, PNG, {"Content-Type": "image/png"})
        return _Resp(404, b"")


class GlyphProxyTests(unittest.TestCase):
    def setUp(self) -> None:
        vec.reset_vector_state_for_tests()
        tiles.reset_rate_limit_for_tests()
        self._td = tempfile.TemporaryDirectory()
        self.st = SimpleNamespace(
            lagebild_enabled=True,
            lagebild_vector_style_osm=STYLE_URL,
            lagebild_vector_style_dark="",
            lagebild_tile_url_light=TILE_URL,
            lagebild_tile_url_dark="",
            lagebild_tile_user_agent="",
            lagebild_tile_attribution="",
            lagebild_tile_cache_mb=16,
            lagebild_tile_cache_dir=self._td.name,
        )

    def tearDown(self) -> None:
        vec.reset_vector_state_for_tests()
        tiles.reset_rate_limit_for_tests()
        self._td.cleanup()

    def test_fontstacks_are_read_from_the_style(self) -> None:
        self.assertEqual(
            vec._style_fontstacks(STYLE),
            ["Noto Sans Bold", "Noto Sans Bold,Noto Sans Regular", "Noto Sans Italic", "Noto Sans Regular"],
        )

    def test_only_aligned_256_blocks_are_ranges(self) -> None:
        for ok in ("0-255", "256-511", "1024-1279", "65280-65535"):
            self.assertTrue(vec._glyph_range_ok(ok), ok)
        for bad in ("0-0", "0-256", "1-256", "255-510", "0-511", "65536-65791", "00-255", "0-0255", "nope", ""):
            self.assertFalse(vec._glyph_range_ok(bad), bad)

    def test_style_font_is_fetched_and_then_served_from_cache(self) -> None:
        up = _Upstream(_Resp(200, b"glyph-data"))
        with mock.patch("requests.get", side_effect=up):
            for _ in range(3):
                self.assertEqual(
                    vec.get_vector_glyphs("Noto Sans Regular", "0-255", settings=self.st), b"glyph-data"
                )
            self.assertEqual(
                vec.get_vector_glyphs("Noto Sans Bold,Noto Sans Regular", "256-511", settings=self.st),
                b"glyph-data",
            )
        self.assertEqual(len(up.glyph_urls), 2)
        self.assertEqual(up.style_calls, 1)

    def test_unknown_font_or_range_never_reaches_the_upstream(self) -> None:
        up = _Upstream(_Resp(200, b"glyph-data"))
        with mock.patch("requests.get", side_effect=up):
            for i in range(20):
                self.assertIsNone(vec.get_vector_glyphs(f"Erfunden {i}", "0-255", settings=self.st))
            self.assertIsNone(vec.get_vector_glyphs("Noto Sans Regular,Erfunden", "0-255", settings=self.st))
            for bad in ("0-0", "1-256", "7-999999", "65536-65791"):
                self.assertIsNone(vec.get_vector_glyphs("Noto Sans Regular", bad, settings=self.st))
        self.assertEqual(up.glyph_urls, [])
        # Der Style wird dafür höchstens einmal geholt.
        self.assertEqual(up.style_calls, 1)

    def test_without_a_style_nothing_is_fetched_and_the_style_is_not_hammered(self) -> None:
        calls = []

        def _down(url, **kwargs):
            calls.append(url)
            return _Resp(404, b"")

        with mock.patch("requests.get", side_effect=_down):
            for i in range(10):
                self.assertIsNone(vec.get_vector_glyphs("Noto Sans Regular", "0-255", settings=self.st))
        self.assertEqual(calls, [STYLE_URL])

    def test_missing_glyph_block_is_remembered_for_a_few_minutes(self) -> None:
        up = _Upstream(_Resp(404, b""))
        with mock.patch("requests.get", side_effect=up):
            for _ in range(5):
                self.assertIsNone(vec.get_vector_glyphs("Noto Sans Regular", "512-767", settings=self.st))
            self.assertEqual(len(up.glyph_urls), 1)
            later = time.time() + vec.GLYPH_MISS_TTL_S + 1
            with mock.patch.object(vec.time, "time", return_value=later):
                self.assertIsNone(vec.get_vector_glyphs("Noto Sans Regular", "512-767", settings=self.st))
            self.assertEqual(len(up.glyph_urls), 2)

    def test_retry_after_is_capped(self) -> None:
        up = _Upstream(_Resp(429, b"", {"Retry-After": "86400"}))
        before = time.time()
        with mock.patch("requests.get", side_effect=up):
            self.assertIsNone(vec.get_vector_glyphs("Noto Sans Regular", "0-255", settings=self.st))
        self.assertGreater(vec._backoff_until, before)
        self.assertLessEqual(vec._backoff_until, time.time() + vec.BACKOFF_MAX_S)
        self.assertEqual(vec.BACKOFF_MAX_S, 60.0)
        # Ein 429 ist kein Fehltreffer: nach der Pause wird wieder gefragt.
        self.assertEqual(vec._glyph_miss, {})

    def test_glyph_429_does_not_stop_raster_tiles(self) -> None:
        up = _Upstream(_Resp(429, b"", {"Retry-After": "86400"}))
        with mock.patch("requests.get", side_effect=up):
            self.assertIsNone(vec.get_vector_glyphs("Noto Sans Regular", "0-255", settings=self.st))
            self.assertGreater(vec._backoff_until, time.time())
            self.assertEqual(tiles._backoff_until, 0.0)
            self.assertEqual(
                tiles.fetch_upstream_tile(9, 268, 173, template=TILE_URL, settings=self.st), PNG
            )

    def test_raster_retry_after_is_capped_too(self) -> None:
        resp = _Resp(429, b"", {"Retry-After": "86400"})
        with mock.patch("requests.get", return_value=resp):
            self.assertIsNone(tiles.fetch_upstream_tile(9, 268, 173, template=TILE_URL, settings=self.st))
        self.assertGreater(tiles._backoff_until, time.time())
        self.assertLessEqual(tiles._backoff_until, time.time() + tiles.BACKOFF_MAX_S)


if __name__ == "__main__":
    unittest.main()
