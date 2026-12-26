#!/usr/bin/env python3
# Warnspeicher, Sicherheit: Ein Gebiet aus einem Gateway kostet nur begrenzt Rechenzeit (Audit H8).
# Vor der Korrektur hielt ein einzelnes Ereignis die Sperre des Speichers für eine halbe Minute.
# Run: python -m unittest modules.test_sec_warnhub_geometry

from __future__ import annotations

import json
import threading
import time
import unittest
from unittest import mock

from modules.test_warnhub import HESSEN, TEXT, HubCase, env, online
from modules.warnhub import commands, geo


def multipolygon(rings):
    return {"type": "MultiPolygon", "coordinates": [[ring] for ring in rings]}


def far_triangle(points):
    """In der Hülle von Hessen, aber weiter als die Toleranz vom Umriss entfernt (Unterfranken)."""
    corners = [[10, 49.5], [10.1, 49.5], [10.1, 49.4]]
    return [corners[i % 3] for i in range(points - 1)] + [corners[0]]


def sliver(points):
    """Entartete Fläche in Hessen: alle Punkte auf einer Linie."""
    line = [[8.6 + 0.0001 * (i % 2), 50.1] for i in range(points - 1)]
    return line + [line[0]]


def comb(points):
    """Dünne Zinken über ganz Hessen: große Hülle, kaum Fläche."""
    teeth, out = (points - 2) // 4, []
    for i in range(teeth):
        x = 7.6 + 2.8 * i / teeth
        out += [[x, 49.3], [x, 51.8], [x + 1e-7, 51.8], [x + 1e-7, 49.3]]
    return out + [out[0]]


class GeometryLoadTests(HubCase):
    MODE = "automatic"

    def process(self, envelope):
        """Ein Ereignis verarbeiten; währenddessen stellt ein anderer Thread eine fremde Anfrage.

        Gibt (Dauer der Verarbeitung, längste Wartezeit der fremden Anfrage) zurück.
        """
        raw = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.assertLess(len(raw), self.hub.config.max_request_bytes)        # eine einzige zulässige Anfrage
        self.assertEqual(self.hub.ingest.ingest(self.tokens[envelope["gateway_id"]], raw)[0], 201)
        waits, done = [], threading.Event()

        def other_request():
            while not done.is_set():
                start = time.perf_counter()
                self.hub.ingest.health("kein-token", "198.51.100.7")
                waits.append(time.perf_counter() - start)
                time.sleep(0.005)

        thread = threading.Thread(target=other_request)
        thread.start()
        start = time.perf_counter()
        try:
            self.hub.processor.process_pending()
        finally:
            took = time.perf_counter() - start
            done.set()
            thread.join()
        return took, max(waits or [0.0])

    def with_geometry(self, geometry, **kw):
        envelope = env(text=TEXT, **kw)
        envelope["warning"]["area"]["geometry"] = geometry
        return envelope

    def test_oversized_area_is_not_evaluated_and_does_not_block_the_store(self):
        """Form A des Audits: 22.600 Punkte in der Hülle der Zielregion, kein früher Treffer."""
        envelope = self.with_geometry(multipolygon([far_triangle(10000), far_triangle(10000), far_triangle(2600)]))
        took, waited = self.process(envelope)
        self.assertLess(took, 1.0)
        self.assertLess(waited, 1.0)
        sw = self.sw(envelope)
        self.assertEqual(sw["relevance"], geo.UNKNOWN)
        self.assertIn("22600 Punkten nicht ausgewertet", sw["relevance_note"])
        self.assertIsNone(sw["geometry"])                                   # nicht übernommen ...
        stored = json.loads(self.hub.store.one("SELECT payload FROM events")["payload"])
        self.assertEqual(geo.point_count(stored["warning"]["area"]["geometry"]), 22600)   # ... aber aufbewahrt
        candidate = self.candidates()[0]
        self.assertEqual(candidate["state"], "held")                        # unbekanntes Gebiet: nie von selbst
        self.assertIn("area_unknown", self.reasons(candidate))
        self.assertEqual(self.sent, [])

    def test_duplicate_comparison_of_oversized_areas_does_not_block_the_store(self):
        """Form B des Audits: zwei Ereignisse mit ähnlichem Text und je 20.000 Punkten auf einer Linie."""
        for number in range(2):
            geometry = multipolygon([sliver(10000), sliver(10000)])
            took, waited = self.process(self.with_geometry(geometry, iid=number))
            self.assertLess(took, 1.0, number)
            self.assertLess(waited, 1.0, number)
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM source_warnings WHERE geometry IS NULL"), 2)

    def test_crafted_areas_below_the_point_limit_stay_cheap(self):
        shapes = [
            multipolygon([far_triangle(geo.MAX_EVENT_POINTS)]),
            multipolygon([far_triangle(4)] * (geo.MAX_EVENT_POINTS // 4)),
            multipolygon([sliver(2500), sliver(2500)]),
            multipolygon([sliver(2500), sliver(2500)]),
            multipolygon([comb(geo.MAX_EVENT_POINTS)]),
            multipolygon([comb(geo.MAX_EVENT_POINTS)]),
        ]
        for number, geometry in enumerate(shapes):
            self.assertLessEqual(geo.point_count(geometry), geo.MAX_EVENT_POINTS)
            took, waited = self.process(self.with_geometry(geometry, iid=number))
            self.assertLess(took, 2.0, number)
            self.assertLess(waited, 1.0, number)
        self.assertEqual(self.hub.store.scalar("SELECT COUNT(*) FROM source_warnings WHERE geometry IS NULL"), 0)
        # Jede Ansicht (ACP-Liste, !warning) nennt das Gebiet in Worten: je Fassung nur einmal gerechnet
        start = time.perf_counter()
        views = self.hub.incidents(scope="all")
        self.assertEqual(len(views), len(shapes))
        with mock.patch.object(self.hub.places, "within", side_effect=AssertionError("erneut gerechnet")):
            self.hub.incidents(scope="all")
            commands.location_lines(self.hub, 50.11, 8.68)
        self.assertLess(time.perf_counter() - start, 2.0)
        for view in views:                                                  # ACP-Detailseite: berührte Kreise
            start = time.perf_counter()
            self.hub.districts_touched(view["primary"])
            self.assertLess(time.perf_counter() - start, 2.0)
        start = time.perf_counter()
        commands.district_lines(self.hub, self.hub.districts.lookup("Wetteraukreis"))
        self.assertLess(time.perf_counter() - start, 2.0)

    def test_ordinary_areas_are_evaluated_as_before(self):
        inside = self.with_geometry(multipolygon([HESSEN[1]]))
        took, _waited = self.process(inside)
        self.assertLess(took, 1.0)
        sw = self.sw(inside)
        self.assertEqual(sw["relevance"], geo.INTERSECTS)
        self.assertEqual(geo.point_count(json.loads(sw["geometry"])), 5)
        self.assertEqual(self.candidates()[0]["state"], "approved")
        # Eine Onlinewarnung für ganz Hessen trägt mehr Punkte als die Grenze; für sie gilt sie nicht
        self.hub.processor.sync_online([online(id="dwd:sturm", provider="DWD", title="Amtliche WARNUNG vor STURM",
                                               ars=[d.ars for d in self.hub.districts.items])])
        row = self.hub.store.one("SELECT * FROM source_warnings WHERE transport = 'online'")
        self.assertGreater(geo.point_count(json.loads(row["geometry"])), geo.MAX_EVENT_POINTS)
        self.assertEqual(row["relevance"], geo.INTERSECTS)
        self.assertEqual(self.hub.processor.area_label(row), "ganz Hessen")


class EffortTests(unittest.TestCase):
    def setUp(self):
        self.region = geo.load_region()

    def test_exhausted_effort_never_reads_as_not_affected(self):
        far = multipolygon([far_triangle(40)])
        self.assertEqual(geo.relevance("coded", "known", far, self.region)[0], geo.OUTSIDE)
        result, note = geo.relevance("coded", "known", far, self.region, geo.Effort(10))
        self.assertEqual(result, geo.UNKNOWN)
        self.assertIn("nicht ausgewertet", note)
        # ein Winkel und ein Quadrat in dessen Hülle, 50 km entfernt: gerechnet "nein", ohne Aufwand im Zweifel "ja"
        angle = [(8.0, 50.0), (9.0, 50.0), (9.0, 50.1), (8.1, 50.1), (8.1, 51.0), (8.0, 51.0), (8.0, 50.0)]
        square = [(8.6, 50.6), (8.7, 50.6), (8.7, 50.7), (8.6, 50.7), (8.6, 50.6)]
        self.assertFalse(geo.rings_touch(angle, square, 0.5))
        self.assertTrue(geo.rings_touch(angle, square, 0.5, geo.Effort(1)))

    def test_overlap_guards_on_points_and_effort(self):
        frankfurt = multipolygon([HESSEN[1]])
        kassel = multipolygon([[[9.3, 51.2], [9.7, 51.2], [9.7, 51.4], [9.3, 51.4], [9.3, 51.2]]])
        self.assertFalse(geo.geometries_overlap(frankfurt, kassel))
        self.assertTrue(geo.geometries_overlap(frankfurt, frankfurt))
        self.assertFalse(geo.geometries_overlap(frankfurt, None))
        huge = multipolygon([[[9.3 + 0.00001 * i, 51.2] for i in range(4 * geo.MAX_EVENT_POINTS)] + [[9.3, 51.2]]])
        start = time.perf_counter()
        self.assertTrue(geo.geometries_overlap(frankfurt, huge))            # nicht gerechnet: gilt als überlappend
        self.assertLess(time.perf_counter() - start, 1.0)
        many = multipolygon([[[9.3, 51.2], [9.31, 51.2], [9.31, 51.21], [9.3, 51.2]]] * 300)
        effort = geo.Effort(50)
        self.assertFalse(geo.geometries_overlap(many, multipolygon([sliver(40)] * 300)))
        self.assertTrue(geo.geometries_overlap(many, multipolygon([sliver(40)] * 300), effort=effort))
        self.assertTrue(effort.exhausted)

    def test_place_names_stop_when_the_effort_is_used_up(self):
        places = geo.Places()
        frankfurt = multipolygon([HESSEN[1]])
        self.assertIn("Frankfurt am Main", places.within(frankfurt, 3))
        self.assertEqual(places.within(frankfurt, 3, geo.Effort(0)), [])
        start = time.perf_counter()
        self.assertEqual(places.within(multipolygon([comb(20000)]), 3), [])
        self.assertLess(time.perf_counter() - start, 2.0)


if __name__ == "__main__":
    unittest.main()
