#!/usr/bin/env python3
# Unit tests: Lagebild basemap identity + radar.js lifecycle (node/vm).
# Run: python -m pytest modules/test_lagebild_map_life.py -q

from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest


_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_HELPER = os.path.join(_ROOT, "static", "portal", "lagebild-map-life.js")
_HARNESS = os.path.join(os.path.dirname(__file__), "lagebild_map_life_vm.js")


def _node(args: list[str]) -> str:
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node not on PATH")
    # Node schreibt UTF-8; ohne explizites encoding dekodiert Windows mit cp1252.
    return subprocess.check_output([node, *args], encoding="utf-8", cwd=_ROOT)


def _harness(scenario: str) -> dict:
    raw = _node([_HARNESS, scenario]).strip()
    return json.loads(raw)


class LagebildMapLifeHelperTests(unittest.TestCase):
    def test_identity_ignores_radius_and_zoom(self) -> None:
        script = f"""
const m = require({json.dumps(_HELPER)});
const a = m.identityKey({{ theme: "dark", lat: 50.11, lon: 8.68, tileTpl: "/t/{{z}}.png?style=dark", radiusKm: 30, zoom: 9 }});
const b = m.identityKey({{ theme: "dark", lat: 50.11, lon: 8.68, tileTpl: "/t/{{z}}.png?style=dark", radiusKm: 100, zoom: 7 }});
const c = m.identityKey({{ theme: "light", lat: 50.11, lon: 8.68, tileTpl: "/t/{{z}}.png?style=light", radiusKm: 30, zoom: 9 }});
console.log(JSON.stringify({{ same: a === b, themeDiff: a !== c }}));
"""
        row = json.loads(_node(["-e", script]).strip())
        self.assertTrue(row["same"])
        self.assertTrue(row["themeDiff"])


class LagebildRadarLifecycleTests(unittest.TestCase):
    def test_radius_ticks_keep_map_and_omit_radius_from_url(self) -> None:
        row = _harness("radius-and-unready")
        self.assertEqual(row["mapCreates"], 1)
        self.assertEqual(row["mapRemoves"], 0)
        self.assertTrue(row["sameMap"])
        self.assertTrue(row["sameLayer"])
        self.assertFalse(row["urlHasRadius"])
        self.assertFalse(row["urlAfter100"])
        self.assertNotIn("radius_km", row["url"] or "")
        self.assertTrue(row["zoomChanged"])
        self.assertEqual(row["layerCount"], 1)

    def test_theme_race_drops_orphan_layers(self) -> None:
        row = _harness("theme-race")
        self.assertEqual(row["mapCreates"], 1)
        self.assertEqual(row["mapRemoves"], 0)
        self.assertEqual(row["layerCount"], 1)
        self.assertTrue(row["currentIsLast"])
        self.assertTrue(row["firstGone"])
        self.assertIn("style=dark", row["url"] or "")

    def test_vector_radius_uses_jumpto_without_teardown(self) -> None:
        row = _harness("vector-radius")
        self.assertEqual(row["leafletCreates"], 0)
        self.assertEqual(row["glCreates"], 1)
        self.assertEqual(row["glRemoves"], 0)
        self.assertGreaterEqual(row["jumpTo"], 2)
        self.assertGreaterEqual(row["setStyle"], 1)
        self.assertTrue(row["sameGl"])
        self.assertTrue(row["zoomChanged"])
        # Regression: ungekürzter Leaflet-Zoom zeigte die Vektorkarte doppelt so groß.
        self.assertAlmostEqual(row["glZoomBelowView30"], 1.0, places=6)
        self.assertFalse(row["styleHasRadius"])
        self.assertEqual(row["engine"], "maplibre")
        self.assertNotIn("radius_km", row["styleUrl"] or "")
        self.assertTrue(row["transformRequest"])
        sample = row.get("transformSample") or {}
        self.assertTrue(
            str(sample.get("url") or "").startswith(
                "https://bot.example.invalid/api/public/lagebild/vector/tiles/"
            ),
            sample,
        )

    def test_vector_style_error_falls_back_to_raster(self) -> None:
        row = _harness("vector-style-error")
        self.assertEqual(row["glCreates"], 1)
        self.assertEqual(row["glRemoves"], 1)
        self.assertTrue(row["glGone"])
        self.assertGreaterEqual(row["leafletCreates"], 1)
        self.assertTrue(row["hasLeaflet"])

    def test_vector_tile_errors_after_load_fall_back_to_raster(self) -> None:
        row = _harness("vector-tile-errors-after-load")
        self.assertEqual(row["glCreates"], 1)
        self.assertEqual(row["glRemoves"], 1)
        self.assertTrue(row["glGone"])
        self.assertGreaterEqual(row["leafletCreates"], 1)
        self.assertTrue(row["hasLeaflet"])
        self.assertGreaterEqual(row["tileErrorsPeak"], 3)

    def test_vector_tile_abort_does_not_fall_back(self) -> None:
        row = _harness("vector-tile-abort-ignored")
        self.assertEqual(row["glCreates"], 1)
        self.assertEqual(row["glRemoves"], 0)
        self.assertFalse(row["glGone"])
        self.assertFalse(row["hasLeaflet"])
        self.assertEqual(row["tileErrors"], 0)
        self.assertEqual(row["engine"], "maplibre")

    def test_vector_fetch_without_tile_does_not_fall_back(self) -> None:
        row = _harness("vector-fetch-without-tile-ignored")
        self.assertEqual(row["glCreates"], 1)
        self.assertEqual(row["glRemoves"], 0)
        self.assertFalse(row["glGone"])
        self.assertFalse(row["hasLeaflet"])
        self.assertEqual(row["tileErrors"], 0)
        self.assertEqual(row["engine"], "maplibre")

    def test_vector_style_load_resets_tile_error_counter(self) -> None:
        row = _harness("vector-style-load-resets-tile-errors")
        self.assertEqual(row["midErrors"], 2)
        self.assertEqual(row["afterStyleLoad"], 0)
        self.assertEqual(row["finalErrors"], 2)
        self.assertFalse(row["glGone"])
        self.assertEqual(row["glRemoves"], 0)

    def test_vector_tile_error_classification(self) -> None:
        row = _harness("vector-tile-error-classify")
        self.assertTrue(row["abortName"])
        self.assertTrue(row["abortMsg"])
        self.assertTrue(row["tileFetch"])
        self.assertTrue(row["tile404"])
        self.assertFalse(row["tile200"])
        self.assertFalse(row["noTileFetch"])
        self.assertFalse(row["tileAbort"])
        self.assertTrue(row["parseUrl"])


class LagebildDetailAndClusterTests(unittest.TestCase):
    def test_detail_zero_is_zero_not_default(self) -> None:
        # Regression: `Number(value) || 50` machte aus 0 % den Default.
        row = _harness("detail-zero")
        self.assertEqual(row["before"], 100)
        self.assertEqual(row["value"], 0)
        self.assertIn("detail=0", row["url"])
        self.assertEqual(row["budget"], 20)
        self.assertEqual(row["nativeZoom"], 9)

    def test_clusters_scale_with_node_count(self) -> None:
        row = _harness("cluster-dynamic")
        # Wenige, verstreute Nodes: nichts wird zusammengefasst
        self.assertEqual(row["fewCollapsed"], 0)
        # Dichte-Regel: ein Haufen, der sich auf dem Schirm überdeckt, klappt
        # auch unter dem Budget ein (Nordhessen bei kurzem Fenster) …
        self.assertEqual(row["clumpNames"], ["Nordhessen:9"])
        # … und löst sich beim Reinzoomen wieder in Einzelnodes auf.
        self.assertEqual(row["zoomCollapsed"], 0)
        # Viele Nodes: dichte Gebiete werden zu Regionen-Kringeln
        self.assertEqual(row["manyNames"], ["Rhein-Main", "Knüll"])
        self.assertEqual(row["manyCounts"], [70, 40])
        self.assertLessEqual(row["visibleMany"], row["budget100"])
        # Eine Region klappt komplett ein (kein Hof aus Einzelnodes): alle
        # Mitglieder bis auf den jeweils zuletzt gehörten sind versteckt.
        self.assertEqual(row["hiddenMany"], 69 + 39)
        self.assertEqual(row["memberOfMany"], row["hiddenMany"])
        # Der zuletzt gehörte Node bleibt neben dem Kringel sichtbar
        self.assertTrue(row["latestKept"])
        # Nodes außerhalb des Radius lösen kein Clustering aus
        self.assertEqual(row["farCollapsed"], 0)
        # Weniger Detail → kleineres Budget → 30 Nodes clustern bereits
        self.assertEqual(row["budget0"], 20)
        self.assertEqual(row["tightCollapsed"], 1)
        # Router gehören zum Kringel und werden mitgezählt; der seit Tagen
        # nicht gehörte Router wird ausgeblendet, zählt aber nicht.
        self.assertEqual(row["routerClusterCount"], 30)
        self.assertEqual(row["routerClusterRouters"], 6)
        self.assertEqual(row["routersHidden"], 7)
        # Am Kringel bleibt genau EIN Node sichtbar: der zuletzt gehörte
        self.assertEqual(row["routersVisible"], 1)

    def test_no_halo_of_single_nodes_next_to_cluster(self) -> None:
        row = _harness("cluster-dynamic")
        # 3 Nodes einer kleinen Nachbarregion kleben am Kringel → mitgezählt
        self.assertEqual(row["haloNames"], ["Rhein-Main:93"])
        self.assertEqual(row["haloVisible"], 1)

    def test_region_names_contain_no_city_names(self) -> None:
        row = _harness("cluster-dynamic")
        cities = (
            "Frankfurt", "Wiesbaden", "Kassel", "Darmstadt", "Offenbach", "Hanau",
            "Gießen", "Marburg", "Fulda", "Wetzlar", "Limburg", "Mainz",
            "Aschaffenburg", "Hersfeld", "Eschwege", "Korbach", "Friedberg",
            "Rüsselsheim", "Bensheim", "Dillenburg", "Göttingen", "Siegen",
        )
        for name in row["regionNames"]:
            for city in cities:
                self.assertNotIn(city, name, f"Städtename in Region: {name}")
        self.assertIn("Knüll", row["regionNames"])


if __name__ == "__main__":
    unittest.main()
