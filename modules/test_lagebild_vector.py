#!/usr/bin/env python3
# Vector proxy: rewrite, phosphor, zoom/region, no host leak.
# Run: python -m pytest modules/test_lagebild_vector.py -q

from __future__ import annotations

import gzip
import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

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
        self.assertEqual(out["sources"]["basemap"].get("maxzoom"), vec.VECTOR_ZOOM_MAX)
        ids = [ly["id"] for ly in out["layers"]]
        self.assertIn("bg", ids)
        self.assertIn("water", ids)
        self.assertNotIn("hs", ids)
        self.assertNotIn("em", ids)
        water = next(ly for ly in out["layers"] if ly["id"] == "water")
        self.assertNotEqual(water["paint"]["fill-color"].lower(), "#0000ff")

    def test_zoom_clamp(self) -> None:
        # MapLibre-Zoom = Leaflet-Zoom − 1: 180 km auf dem Handy braucht z5-Kacheln.
        self.assertIsNone(vec.validate_vector_xyz(4, 0, 0))
        self.assertEqual(vec.validate_vector_xyz(5, 0, 0), (5, 0, 0))
        self.assertIsNone(vec.validate_vector_xyz(15, 0, 0))
        self.assertIsNone(vec.validate_vector_xyz(12, 0, 0))
        self.assertIsNone(vec.validate_vector_xyz(14, 1, 1))
        self.assertEqual(vec.validate_vector_xyz(7, 0, 0), (7, 0, 0))
        self.assertEqual(vec.validate_vector_xyz(11, 1, 1), (11, 1, 1))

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
        self.assertTrue(c.startswith("#") or c.startswith("rgba("))
        if c.startswith("#"):
            g = int(c[3:5], 16)
            b = int(c[5:7], 16)
        else:
            inner = c[c.find("(") + 1 : c.rfind(")")]
            parts = [p.strip() for p in inner.split(",")]
            g, b = int(float(parts[1])), int(float(parts[2]))
        self.assertGreater(g, b)

    def test_phosphor_crt_inverts_land_vs_road(self) -> None:
        """Client MapToPhosphor: light land → dark, dark strokes → bright."""

        def rgba_parts(color: str) -> tuple[float, float, float, float]:
            if color.startswith("rgba"):
                inner = color[color.find("(") + 1 : color.rfind(")")]
                parts = [p.strip() for p in inner.split(",")]
                r, g, b = float(parts[0]), float(parts[1]), float(parts[2])
                a = float(parts[3]) if len(parts) > 3 else 1.0
                return r, g, b, a
            h = color.lstrip("#")
            r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
            return float(r), float(g), float(b), 1.0

        def lum(hex_color: str) -> float:
            r, g, b, _a = rgba_parts(hex_color)
            return 0.299 * r + 0.587 * g + 0.114 * b

        land = vec.phosphor_css_color("#eeeeee", dark=True, role="land")
        road = vec.phosphor_css_color("#111111", dark=True, role="road")
        major = vec.phosphor_css_color("#e892a2", dark=True, role="road_major")
        label = vec.phosphor_css_color("#333333", dark=True, role="label")
        bg = vec.phosphor_css_color("#f2efe9", dark=True, role="land")
        self.assertLess(lum(land), lum(road))
        self.assertLess(lum(bg), lum(major))
        self.assertGreater(lum(label), lum(land))
        self.assertGreater(lum(road) - lum(land), 20)
        # M1: roads must stay opaque enough (alpha-blind Luminanz alone is insufficient).
        self.assertGreaterEqual(rgba_parts(road)[3], 0.88)
        self.assertGreaterEqual(rgba_parts(major)[3], 0.9)
        faded = vec.phosphor_css_color("hsla(0, 0%, 20%, 0.05)", dark=True, role="road")
        self.assertGreaterEqual(rgba_parts(faded)[3], 0.88)
        hsl_boundary = vec.phosphor_css_color("hsl(0, 0%, 60%)", dark=True)
        self.assertNotEqual(hsl_boundary, "hsl(0, 0%, 60%)")

    def test_phosphorize_style_hides_buildings_and_sets_crt_bg(self) -> None:
        style = {
            "layers": [
                {"id": "bg", "type": "background", "paint": {"background-color": "#ffffff"}},
                {
                    "id": "building",
                    "type": "fill",
                    "source": "basemap",
                    "source-layer": "building",
                    "paint": {"fill-color": "#d9d0c9"},
                },
                {
                    "id": "highway-motorway",
                    "type": "line",
                    "source": "basemap",
                    "source-layer": "transportation",
                    "paint": {"line-color": "#e892a2", "line-width": 1.0},
                },
                {
                    "id": "place-city",
                    "type": "symbol",
                    "source": "basemap",
                    "source-layer": "place",
                    "paint": {"text-color": "#333", "text-halo-color": "#fff"},
                },
            ]
        }
        out = vec.phosphorize_style(style, dark=True)
        bg = next(ly for ly in out["layers"] if ly["id"] == "bg")
        building = next(ly for ly in out["layers"] if ly["id"] == "building")
        road = next(ly for ly in out["layers"] if ly["id"] == "highway-motorway")
        place = next(ly for ly in out["layers"] if ly["id"] == "place-city")
        self.assertEqual(bg["paint"]["background-color"], "#010503")
        self.assertEqual(building["layout"]["visibility"], "none")
        self.assertGreater(float(road["paint"]["line-width"]), 1.0)
        self.assertNotEqual(place["paint"]["text-color"].lower(), "#333")
        self.assertIn("text-halo-color", place["paint"])
        park = {
            "id": "landcover-grass-park",
            "type": "fill",
            "source-layer": "park",
            "paint": {"fill-color": "#c8facc", "fill-opacity": 0.9},
        }
        self.assertEqual(vec._layer_phosphor_role(park), "land")
        park_style = vec.phosphorize_style({"layers": [park]}, dark=True)
        park_fill = park_style["layers"][0]["paint"]["fill-color"]
        self.assertTrue(park_fill.startswith("rgba(") or park_fill.startswith("#"))
        # Must stay dark (not label-bright).
        if park_fill.startswith("#"):
            g = int(park_fill[3:5], 16)
            self.assertLess(g, 80)
        road_lbl = {
            "id": "highway-name-major",
            "type": "symbol",
            "source-layer": "transportation_name",
            "paint": {"text-color": "#333"},
        }
        muted = vec.phosphorize_style({"layers": [road_lbl]}, dark=True)["layers"][0]
        self.assertEqual(muted["layout"]["visibility"], "none")
        self.assertEqual(vec._base_kind_for("phosphor-dark"), "osm")
        self.assertEqual(vec._base_kind_for("phosphor-light"), "osm")
        wood = {
            "id": "landcover-wood",
            "type": "fill",
            "source-layer": "landcover",
            "paint": {"fill-color": "#aedfa3", "fill-opacity": 1},
        }
        wood_out = vec.phosphorize_style({"layers": [wood]}, dark=True)["layers"][0]
        bare = {
            "id": "landuse-residential",
            "type": "fill",
            "source-layer": "landuse",
            "paint": {"fill-color": "#e0dfdf", "fill-opacity": 1},
        }
        bare_out = vec.phosphorize_style({"layers": [bare]}, dark=True)["layers"][0]

        def g_of(c):
            if c.startswith("rgba"):
                parts=[p.strip() for p in c[c.find("(")+1:c.rfind(")")].split(",")]
                return float(parts[1])
            return int(c.lstrip("#")[2:4], 16)

        self.assertGreater(g_of(wood_out["paint"]["fill-color"]), g_of(bare_out["paint"]["fill-color"]))
        shield = {
            "id": "highway-shield",
            "type": "symbol",
            "source-layer": "transportation_name",
            "layout": {"icon-image": "motorway"},
            "paint": {"icon-color": "#ff0000", "text-color": "#333"},
        }
        # transportation_name muted entirely
        sh = vec.phosphorize_style({"layers": [shield]}, dark=True)["layers"][0]
        self.assertEqual(sh["layout"]["visibility"], "none")
        city_sym = {
            "id": "place-city",
            "type": "symbol",
            "source-layer": "place",
            "layout": {"icon-image": "dot", "text-field": "{name}"},
            "paint": {"icon-color": "#ff00ff", "text-color": "#333"},
        }
        city_out = vec.phosphorize_style({"layers": [city_sym]}, dark=True)["layers"][0]
        self.assertEqual(city_out["paint"].get("icon-opacity"), 0)
        major = vec.phosphor_css_color("#e892a2", dark=True, role="road_major")
        # near tip of ramp (#4ae8a8 → g≈232)
        if major.startswith("#"):
            self.assertGreaterEqual(int(major[3:5], 16), 200)

        # Late OSM road classes: still visible at Lagebild zoom.
        late = {
            "id": "highway-minor",
            "type": "line",
            "source-layer": "transportation",
            "paint": {
                "line-color": "#333",
                "line-width": {"base": 1.2, "stops": [[13, 0], [14, 1], [20, 8]]},
                "line-opacity": 0.2,
            },
        }
        late_out = vec.phosphorize_style({"layers": [late]}, dark=True)["layers"][0]
        stops = late_out["paint"]["line-width"]["stops"]
        self.assertLessEqual(float(stops[0][0]), 9.5)
        self.assertGreaterEqual(float(stops[0][1]), 0.6)
        self.assertGreaterEqual(float(late_out["paint"]["line-opacity"]), 0.9)


# Anonymized Meshhessen vector style shape (paths only; host is example.invalid).
_REAL_SHAPE_SOURCES = (
    "openmaptiles",
    "forest",
    "extras",
    "extras_lines",
    "extras_polys",
    "labels",
    "boundaries",
    "details",
    "barriers",
    "emergency",
)


def _real_shape_style(*, osm: bool = True) -> dict:
    names = _REAL_SHAPE_SOURCES if osm else ("openmaptiles", "emergency")
    sources = {
        name: {
            "type": "vector",
            "tiles": [
                "https://tiles.example.invalid/"
                f"{'basemap' if name == 'openmaptiles' else name}/{{z}}/{{x}}/{{y}}"
            ],
        }
        for name in names
    }
    layers: list[dict] = [
        {"id": "bg", "type": "background", "paint": {"background-color": "#ffffff"}},
        {
            "id": "water",
            "type": "fill",
            "source": "openmaptiles",
            "source-layer": "water",
            "paint": {"fill-color": "#0000ff"},
        },
        {
            "id": "place",
            "type": "symbol",
            "source": "openmaptiles",
            "source-layer": "place",
            "layout": {
                "text-font": ["Noto Sans Regular", "Noto Sans Bold"],
                "text-field": "{name}",
                "icon-image": "town",
            },
        },
        {
            "id": "emergency-sym",
            "type": "symbol",
            "source": "emergency",
            "source-layer": "emergency",
            "layout": {"icon-image": "emergency"},
        },
    ]
    if osm:
        layers[3:3] = [
            {
                "id": "forest-fill",
                "type": "fill",
                "source": "forest",
                "source-layer": "forest",
                "paint": {"fill-color": "#00ff00"},
            },
            {
                "id": "labels-sym",
                "type": "symbol",
                "source": "labels",
                "source-layer": "labels",
                "layout": {
                    "text-font": ["Noto Sans Regular"],
                    "icon-image": "dot",
                },
            },
        ]
    return {
        "version": 8,
        "sources": sources,
        "layers": layers,
        "glyphs": "https://tiles.example.invalid/fonts/{fontstack}/{range}.pbf?v=2",
        "sprite": "https://tiles.example.invalid/sprites/bright-v21/sprite",
    }


class RealServiceStyleShapeTests(unittest.TestCase):
    def setUp(self) -> None:
        vec.reset_vector_state_for_tests()
        self.st = _settings(
            lagebild_vector_style_osm="https://tiles.example.invalid/styles/osm.json",
            lagebild_vector_style_dark="https://tiles.example.invalid/styles/dark.json",
        )

    def _assert_rewritten_ok(self, raw: dict, *, name: str) -> dict:
        out = vec.rewrite_style_document(
            raw,
            name=name,
            style_url="https://tiles.example.invalid/styles/osm.json",
        )
        blob = json.dumps(out)
        self.assertEqual(out.get("version"), 8)
        self.assertEqual(list(out["sources"].keys()), ["openmaptiles"])
        self.assertNotIn("http://", blob)
        self.assertNotIn("https://", blob)
        self.assertNotIn("example.invalid", blob)
        srcs = set(out["sources"])
        dangling = [
            ly.get("id")
            for ly in out["layers"]
            if ly.get("type") != "background" and ly.get("source") not in srcs
        ]
        self.assertEqual(dangling, [])
        self.assertEqual(out["glyphs"], vec.PROXY_GLYPHS)
        if name.startswith("phosphor"):
            variant = "osm"
        elif "dark" in name:
            variant = "dark"
        else:
            variant = "osm"
        self.assertEqual(out["sprite"], vec.PROXY_SPRITE.format(variant=variant))
        return out

    def test_osm_shape_drops_extras_keeps_openmaptiles_and_fonts(self) -> None:
        raw = _real_shape_style(osm=True)
        self.assertEqual(list(raw["sources"].keys()), list(_REAL_SHAPE_SOURCES))
        out = self._assert_rewritten_ok(raw, name="phosphor-light")
        ids = [ly["id"] for ly in out["layers"]]
        self.assertEqual(ids, ["bg", "water", "place"])
        self.assertNotIn("forest-fill", ids)
        self.assertNotIn("labels-sym", ids)
        self.assertNotIn("emergency-sym", ids)
        place = next(ly for ly in out["layers"] if ly["id"] == "place")
        self.assertIn("Noto Sans Regular", place["layout"]["text-font"])
        self.assertEqual(place["layout"]["icon-image"], "town")
        meta = vec._extract_hosts_and_templates(
            raw,
            "https://tiles.example.invalid/styles/osm.json",
            settings=self.st,
        )
        self.assertEqual(
            meta["tile_templates"],
            ["https://tiles.example.invalid/basemap/{z}/{x}/{y}"],
        )
        self.assertTrue(str(meta["glyphs"]).endswith("{range}.pbf?v=2"))
        self.assertTrue(str(meta["sprite"]).endswith("/sprites/bright-v21/sprite"))

    def test_dark_shape_drops_emergency_same_bright_sprite(self) -> None:
        raw = _real_shape_style(osm=False)
        self.assertEqual(list(raw["sources"].keys()), ["openmaptiles", "emergency"])
        out = self._assert_rewritten_ok(raw, name="phosphor-dark")
        ids = [ly["id"] for ly in out["layers"]]
        self.assertIn("water", ids)
        self.assertNotIn("emergency-sym", ids)
        meta = vec._extract_hosts_and_templates(
            raw,
            "https://tiles.example.invalid/styles/dark.json",
            settings=self.st,
        )
        self.assertTrue(str(meta["sprite"]).endswith("/sprites/bright-v21/sprite"))
        # Phosphor CRT prefers OSM base → osm sprite variant.
        self.assertEqual(out["sprite"], "/api/public/lagebild/vector/sprite/osm")


class VectorLayerJsTests(unittest.TestCase):
    def test_crt_keeps_buildings_and_poi_hidden(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not on PATH")
        js = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "static", "portal", "lagebild-vector-layers.js")
        )
        script = f"""
const v = require({json.dumps(js)});
const b = {{id:"building", "source-layer":"building"}};
const poi = {{id:"poi-park", "source-layer":"poi"}};
const muted = {{id:"building", "source-layer":"building", layout:{{visibility:"none"}}}};
const m = {{id:"highway-motorway", "source-layer":"transportation", filter:["==","class","motorway"]}};
const minor = {{id:"place-other", "source-layer":"place"}};
console.log(JSON.stringify({{
  b0: v.visibilityFor(b, 0),
  b2: v.visibilityFor(b, 2),
  poi2: v.visibilityFor(poi, 2),
  muted: v.visibilityFor(muted, 2),
  road: v.visibilityFor(m, 2),
  placeMinor: v.visibilityFor(minor, 2),
  grpB: v.groupOf(b),
  crtBuilding: v.groupsForCrt().building,
}}));
"""
        row = json.loads(subprocess.check_output([node, "-e", script], text=True).strip())
        self.assertEqual(row["b0"], "none")
        self.assertEqual(row["b2"], "none")
        self.assertEqual(row["poi2"], "none")
        self.assertEqual(row["muted"], "none")
        self.assertEqual(row["road"], "visible")
        self.assertEqual(row["placeMinor"], "none")
        self.assertEqual(row["grpB"], "building")
        self.assertFalse(row["crtBuilding"])


class _Resp:
    def __init__(self, status: int = 200, body: bytes = b"{}", headers: dict | None = None) -> None:
        self.status_code = status
        self.headers = headers or {}
        self._body = body

    def iter_content(self, chunk_size: int = 16384):
        yield self._body

    def close(self) -> None:
        pass


class VectorProxyFetchTests(unittest.TestCase):
    def setUp(self) -> None:
        vec.reset_vector_state_for_tests()
        self._td = tempfile.TemporaryDirectory()
        self.st = _settings(
            lagebild_vector_style_osm="https://tiles.example.invalid/styles/osm.json",
            lagebild_tile_cache_dir=self._td.name,
            lagebild_tile_cache_mb=8,
        )

    def tearDown(self) -> None:
        vec.reset_vector_state_for_tests()
        self._td.cleanup()

    def test_host_allowlist_ignores_style_extra_hosts(self) -> None:
        with vec._meta_lock:
            vec._style_meta["osm"] = {"hosts": ("evil.example",)}
        self.assertFalse(vec._host_allowed("https://evil.example/data/1", self.st))
        self.assertTrue(
            vec._host_allowed("https://tiles.example.invalid/data/1", self.st)
        )

    def test_basemap_template_not_emergency(self) -> None:
        meta = vec._extract_hosts_and_templates(
            _FIXTURE,
            "https://tiles.example.invalid/styles/osm.json",
            settings=self.st,
        )
        self.assertTrue(meta["tile_templates"])
        self.assertIn("/data/{z}/{x}/{y}", meta["tile_templates"][0])
        self.assertNotIn("emergency", meta["tile_templates"][0])
        self.assertNotIn("hill", meta["tile_templates"][0])

    def test_tilejson_resolved_on_allowlisted_host(self) -> None:
        style = {
            "version": 8,
            "sources": {
                "basemap": {
                    "type": "vector",
                    "url": "https://tiles.example.invalid/data/v3.json",
                }
            },
            "layers": [],
        }
        tilejson = json.dumps(
            {"tiles": ["https://tiles.example.invalid/data/{z}/{x}/{y}.pbf"]}
        ).encode()

        def _get(url, **kwargs):
            if url.endswith("v3.json"):
                return _Resp(200, tilejson)
            return _Resp(404, b"")

        with mock.patch("requests.get", side_effect=_get):
            meta = vec._extract_hosts_and_templates(
                style,
                "https://tiles.example.invalid/styles/osm.json",
                settings=self.st,
            )
        self.assertEqual(
            meta["tile_templates"][0],
            "https://tiles.example.invalid/data/{z}/{x}/{y}.pbf",
        )

    def test_tilejson_foreign_host_rejected(self) -> None:
        style = {
            "version": 8,
            "sources": {
                "basemap": {
                    "type": "vector",
                    "url": "https://evil.example/data/v3.json",
                }
            },
            "layers": [],
        }
        with mock.patch("requests.get") as get:
            meta = vec._extract_hosts_and_templates(
                style,
                "https://tiles.example.invalid/styles/osm.json",
                settings=self.st,
            )
        get.assert_not_called()
        self.assertEqual(meta["tile_templates"], [])

    def test_401_style_returns_none(self) -> None:
        with mock.patch("requests.get", return_value=_Resp(401, b"")):
            self.assertIsNone(vec.get_rewritten_style("phosphor-light", settings=self.st))

    def test_429_sets_backoff_and_skips_next_fetch(self) -> None:
        with mock.patch("requests.get", return_value=_Resp(429, b"", {"Retry-After": "60"})) as get:
            self.assertIsNone(
                vec._fetch_url(
                    "https://tiles.example.invalid/styles/osm.json",
                    settings=self.st,
                    cap=vec.MAX_JSON_BYTES,
                    accept="*/*",
                )
            )
            self.assertIsNone(
                vec._fetch_url(
                    "https://tiles.example.invalid/styles/osm.json",
                    settings=self.st,
                    cap=vec.MAX_JSON_BYTES,
                    accept="*/*",
                )
            )
        self.assertEqual(get.call_count, 1)
        self.assertGreater(vec._backoff_until, time.time())

    def test_gzip_inflate_cap(self) -> None:
        raw = b"\x00" * (vec.MAX_VECTOR_BYTES + 80000)
        buf = io.BytesIO()
        with gzip.GzipFile(fileobj=buf, mode="wb") as gz:
            gz.write(raw)
        compressed = buf.getvalue()
        self.assertLess(len(compressed), vec.MAX_VECTOR_BYTES)
        self.assertIsNone(vec._inflate_gzip_capped(compressed, vec.MAX_VECTOR_BYTES))
        small = gzip.compress(b"ok-vector")
        self.assertEqual(vec._inflate_gzip_capped(small, vec.MAX_VECTOR_BYTES), b"ok-vector")

    def test_region_and_zoom_reject_fetch(self) -> None:
        with vec._meta_lock:
            vec._style_meta["osm"] = {
                "tile_templates": ["https://tiles.example.invalid/data/{z}/{x}/{y}"]
            }
        with mock.patch("requests.get") as get:
            self.assertIsNone(
                vec.get_vector_tile_bytes(
                    14, 1, 1, lat=50.35, lon=8.75, radius_km=75, settings=self.st
                )
            )
            self.assertIsNone(
                vec.get_vector_tile_bytes(
                    11, 0, 0, lat=50.35, lon=8.75, radius_km=30, settings=self.st
                )
            )
        get.assert_not_called()

    def test_redirect_ignored(self) -> None:
        with mock.patch("requests.get", return_value=_Resp(302, b"", {"Location": "https://evil.example/x"})):
            self.assertIsNone(
                vec._fetch_url(
                    "https://tiles.example.invalid/styles/osm.json",
                    settings=self.st,
                    cap=vec.MAX_JSON_BYTES,
                    accept="*/*",
                )
            )

    def test_sprite_unknown_variant_rejected(self) -> None:
        self.assertIsNone(vec.get_vector_sprite("emergency", ".png", settings=self.st))


if __name__ == "__main__":
    unittest.main()
