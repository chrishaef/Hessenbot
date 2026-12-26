"""Gebiete: Zielregion, Überschneidung mit Warngebieten, Ortsnamen. Alles offline.

Die mitgelieferte Zielregion ist der Umriss von Hessen (Natural Earth 1:10m,
gemeinfrei). Er ist generalisiert; seine Toleranz (tolerance_km) weitet jede
Prüfung, damit ein Gebiet an der Grenze als berührt gilt. Im Zweifel heißt das
Ergebnis "berührt" oder "unbekannt", nie fälschlich "nicht betroffen".

Die Ortsliste (GeoNames, CC BY 4.0) dient nur dazu, ein signalisiertes Gebiet
in Worten zu beschreiben und Ortsangaben ohne Internet aufzulösen. Zellen einer
DAB-Signalisierung sind keine Verwaltungsgrenzen.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

GEODATA = Path(__file__).resolve().parent / "geodata"
Ring = List[Tuple[float, float]]  # (lon, lat)
BBox = Tuple[float, float, float, float]  # west, south, east, north

# Mehr Flächen als diese Zahl werden nicht einzeln geprüft (Schutz vor Last).
MAX_DETAILED_POLYGONS = 3000
# Höchstzahl der Punkte über alle Flächen eines Ereignisses. Ein Gebiet mit mehr Punkten wird
# nicht ausgewertet und gilt als unbekannt (signalisierte Zellen brauchen je Fläche fünf Punkte).
MAX_EVENT_POINTS = 5000
# Rechenschritte, die eine Gebietsprüfung höchstens kosten darf (siehe Effort). Der Vergleich
# zweier Warngebiete läuft unter der Sperre des Speichers und bekommt deshalb weniger.
MAX_EFFORT = 1000000
MAX_OVERLAP_EFFORT = 100000

INTERSECTS = "intersects"
OUTSIDE = "outside"
ENSEMBLE = "ensemble"
UNKNOWN = "unknown"


class Effort:
    """Vorrat an Rechenschritten für eine Gebietsprüfung.

    Die Prüfungen laufen in reinem Python, und ein Gebiet kommt aus fremder Hand. Es darf
    deshalb nur begrenzt Rechenzeit kosten. Ist der Vorrat aufgebraucht, bricht die Prüfung
    ab; das Ergebnis heißt dann "nicht geprüft" (berührt bzw. unbekannt), nie "nicht betroffen".
    """

    __slots__ = ("left",)

    def __init__(self, steps: int = MAX_EFFORT) -> None:
        self.left = steps

    def spend(self, steps: int) -> bool:
        """Schritte abbuchen. False, wenn der Vorrat damit aufgebraucht ist."""
        self.left -= steps
        return self.left >= 0

    @property
    def exhausted(self) -> bool:
        return self.left < 0


def rings_of(geojson: Optional[dict]) -> List[Ring]:
    """Außenringe aller Flächen. Löcher bleiben unbeachtet (konservativ)."""
    if not isinstance(geojson, dict):
        return []
    kind = geojson.get("type")
    try:
        if kind == "FeatureCollection":
            return [r for f in geojson.get("features", []) for r in rings_of(f)]
        if kind == "Feature":
            return rings_of(geojson.get("geometry"))
        if kind == "Polygon":
            return [[(float(p[0]), float(p[1])) for p in geojson["coordinates"][0]]]
        if kind == "MultiPolygon":
            return [[(float(p[0]), float(p[1])) for p in poly[0]] for poly in geojson["coordinates"]]
    except (KeyError, IndexError, TypeError, ValueError):
        return []
    return []


def point_count(geojson: Optional[dict]) -> int:
    """Zahl der Punkte über alle Außenringe."""
    return sum(len(ring) for ring in rings_of(geojson))


def bbox_of(ring: Sequence[Tuple[float, float]]) -> BBox:
    xs = [p[0] for p in ring]
    ys = [p[1] for p in ring]
    return min(xs), min(ys), max(xs), max(ys)


def _bbox_overlap(a: BBox, b: BBox, pad_x: float = 0.0, pad_y: float = 0.0) -> bool:
    return not (a[2] + pad_x < b[0] or b[2] + pad_x < a[0] or a[3] + pad_y < b[1] or b[3] + pad_y < a[1])


def point_in_ring(lon: float, lat: float, ring: Sequence[Tuple[float, float]]) -> bool:
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _segments_cross(p1, p2, p3, p4) -> bool:
    def orient(a, b, c) -> float:
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    d1, d2 = orient(p3, p4, p1), orient(p3, p4, p2)
    d3, d4 = orient(p1, p2, p3), orient(p1, p2, p4)
    return (d1 > 0) != (d2 > 0) and (d3 > 0) != (d4 > 0)


def _point_segment_km(p, a, b) -> float:
    """Abstand Punkt–Strecke in km (ebene Näherung, für kurze Distanzen genau genug)."""
    kx = 111.32 * math.cos(math.radians(p[1]))
    ky = 110.57
    px, py = p[0] * kx, p[1] * ky
    ax, ay = a[0] * kx, a[1] * ky
    bx, by = b[0] * kx, b[1] * ky
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _segments_near(ring: Ring, box: BBox, pad_x: float, pad_y: float) -> List[tuple]:
    """Strecken eines Rings, die in ein (um die Toleranz geweitetes) Rechteck reichen.

    Je Strecke: (x1, y1, x2, y2, west, south, east, north).
    """
    west, south, east, north = box[0] - pad_x, box[1] - pad_y, box[2] + pad_x, box[3] + pad_y
    out = []
    x1, y1 = ring[0]
    for x2, y2 in ring[1:]:
        lo_x, hi_x = (x1, x2) if x1 <= x2 else (x2, x1)
        lo_y, hi_y = (y1, y2) if y1 <= y2 else (y2, y1)
        if hi_x >= west and lo_x <= east and hi_y >= south and lo_y <= north:
            out.append((x1, y1, x2, y2, lo_x, lo_y, hi_x, hi_y))
        x1, y1 = x2, y2
    return out


def _points_near_segments(segments: List[tuple], others: List[tuple], pad_x: float, pad_y: float,
                          tolerance_km: float, effort: Effort) -> bool:
    """Liegt ein Endpunkt der einen Strecken näher als die Toleranz an einer der anderen?"""
    points = {(s[0], s[1]) for s in segments} | {(s[2], s[3]) for s in segments}
    for p in points:
        if not effort.spend(4 * len(others)):
            return True
        x, y = p
        for o in others:
            if x < o[4] - pad_x or x > o[6] + pad_x or y < o[5] - pad_y or y > o[7] + pad_y:
                continue
            if _point_segment_km(p, (o[0], o[1]), (o[2], o[3])) <= tolerance_km:
                return True
    return False


def _touch(a: Ring, b: Ring, box_a: BBox, box_b: BBox, tolerance_km: float, effort: Effort) -> bool:
    """rings_touch für zwei Ringe, deren Hüllen sich berühren. True auch, wenn der Aufwand nicht reicht."""
    if not effort.spend((len(a) + len(b)) // 2 + 1):
        return True
    if point_in_ring(a[0][0], a[0][1], b) or point_in_ring(b[0][0], b[0][1], a):
        return True
    # Nur Strecken, die in die Hülle der anderen Fläche reichen, können sie schneiden oder ihr
    # nahekommen. Die Weitung rechnet mit dem höchsten Breitengrad beider Hüllen (sichere Seite).
    pad_y = tolerance_km / 110.57
    top = min(89.0, max(abs(box_a[1]), abs(box_a[3]), abs(box_b[1]), abs(box_b[3])))
    pad_x = tolerance_km / max(1.0, 111.32 * math.cos(math.radians(top)))
    near_a = _segments_near(a, box_b, pad_x, pad_y)
    near_b = _segments_near(b, box_a, pad_x, pad_y)
    if not near_a or not near_b:
        return False
    for x1, y1, x2, y2, lo_x, lo_y, hi_x, hi_y in near_a:
        if not effort.spend(4 * len(near_b)):
            return True
        for o in near_b:
            if o[4] > hi_x or o[6] < lo_x or o[5] > hi_y or o[7] < lo_y:
                continue
            if _segments_cross((x1, y1), (x2, y2), (o[0], o[1]), (o[2], o[3])):
                return True
    if tolerance_km > 0:
        return (_points_near_segments(near_a, near_b, pad_x, pad_y, tolerance_km, effort)
                or _points_near_segments(near_b, near_a, pad_x, pad_y, tolerance_km, effort))
    return False


def rings_touch(a: Ring, b: Ring, tolerance_km: float = 0.0, effort: Optional[Effort] = None) -> bool:
    """Überschneiden sich zwei Flächen oder liegen sie näher als die Toleranz?

    Reicht der Aufwand nicht (effort), gilt das als berührt.
    """
    if len(a) < 3 or len(b) < 3:
        return False
    pad_y = tolerance_km / 110.57
    pad_x = tolerance_km / max(20.0, 111.32 * math.cos(math.radians(a[0][1])))
    box_a, box_b = bbox_of(a), bbox_of(b)
    if not _bbox_overlap(box_a, box_b, pad_x, pad_y):
        return False
    return _touch(a, b, box_a, box_b, tolerance_km, effort if effort is not None else Effort())


class Region:
    """Zielgebiet des Bots (ein oder mehrere Flächen)."""

    def __init__(self, geojson: dict, name: str = "") -> None:
        props = geojson.get("properties") or {} if isinstance(geojson, dict) else {}
        self.name = name or str(props.get("name") or "Zielgebiet")
        self.source = str(props.get("source") or "")
        try:
            self.tolerance_km = max(0.0, float(props.get("tolerance_km", 2.0)))
        except (TypeError, ValueError):
            self.tolerance_km = 2.0
        self.rings = [r for r in rings_of(geojson) if len(r) >= 4]
        if not self.rings:
            raise ValueError("Zielregion enthält keine Fläche")
        boxes = [bbox_of(r) for r in self.rings]
        self.bbox: BBox = (min(b[0] for b in boxes), min(b[1] for b in boxes),
                           max(b[2] for b in boxes), max(b[3] for b in boxes))

    def touches(self, ring: Ring, effort: Optional[Effort] = None) -> bool:
        return any(rings_touch(ring, own, self.tolerance_km, effort) for own in self.rings)

    def contains_point(self, lat: float, lon: float) -> bool:
        return any(point_in_ring(lon, lat, r) for r in self.rings)


def load_region(path: str = "") -> Region:
    """Zielregion aus einer GeoJSON-Datei, sonst der mitgelieferte Umriss von Hessen."""
    source = Path(path) if path else GEODATA / "hessen.geojson"
    return Region(json.loads(source.read_text(encoding="utf-8")))


def relevance(area_scope: Optional[str], area_status: Optional[str], geometry: Optional[dict],
              region: Region, effort: Optional[Effort] = None) -> Tuple[str, str]:
    """Betrifft das signalisierte Gebiet die Zielregion?

    intersects  mindestens eine Fläche berührt die Region
    outside     es gibt Flächen, und keine berührt die Region
    ensemble    Alarm für das ganze Sendegebiet; dessen Ausdehnung wird nicht übertragen
    unknown     keine verwertbare Gebietsangabe — weder "betroffen" noch "nicht betroffen";
                auch ein Gebiet, dessen Prüfung den Aufwand (effort) übersteigt
    """
    if area_scope == "ensemble":
        return ENSEMBLE, "Alarm für das gesamte Sendegebiet; Ausdehnung nicht übertragen"
    rings = rings_of(geometry)
    if not rings:
        return UNKNOWN, "keine Geometrie empfangen"
    pad_y = region.tolerance_km / 110.57
    pad_x = region.tolerance_km / 60.0
    near = [r for r in rings if len(r) >= 4 and _bbox_overlap(bbox_of(r), region.bbox, pad_x, pad_y)]
    partial = area_status != "known"
    if not near:
        if partial:
            return UNKNOWN, "Gebiet unvollständig empfangen; empfangene Flächen liegen außerhalb"
        return OUTSIDE, f"{len(rings)} Fläche(n), keine berührt {region.name}"
    if len(near) > MAX_DETAILED_POLYGONS:
        return INTERSECTS, f"{len(near)} Flächen im Umfeld von {region.name} (nicht einzeln geprüft)"
    effort = effort if effort is not None else Effort()
    hits = sum(1 for r in near if region.touches(r, effort))
    if effort.exhausted:
        return UNKNOWN, f"Gebiet zu aufwendig für die Prüfung gegen {region.name}; nicht ausgewertet"
    if hits:
        note = f"{hits} von {len(rings)} Fläche(n) berühren {region.name}"
        return INTERSECTS, note + ("; Gebiet unvollständig empfangen" if partial else "")
    if partial:
        return UNKNOWN, "Gebiet unvollständig empfangen; empfangene Flächen liegen außerhalb"
    return OUTSIDE, f"{len(rings)} Fläche(n), keine berührt {region.name}"


def point_in_geometry(lat: float, lon: float, geometry: Optional[dict], tolerance_km: float = 1.0) -> bool:
    """Liegt ein Standort im Warngebiet (mit kleiner Toleranz am Rand)?"""
    for ring in rings_of(geometry):
        if len(ring) < 4:
            continue
        if point_in_ring(lon, lat, ring):
            return True
        if tolerance_km > 0:
            for i in range(len(ring) - 1):
                if _point_segment_km((lon, lat), ring[i], ring[i + 1]) <= tolerance_km:
                    return True
    return False


def geometries_overlap(a: Optional[dict], b: Optional[dict], tolerance_km: float = 0.5,
                       effort: Optional[Effort] = None) -> bool:
    """Berühren sich zwei Warngebiete?

    Zu viele Flächen oder Punkte, oder ein Vergleich, der den Aufwand (effort) übersteigt:
    Dann wird nicht gerechnet, und die Gebiete gelten als überlappend.
    """
    rings_a = [r for r in rings_of(a) if len(r) >= 3]
    rings_b = [r for r in rings_of(b) if len(r) >= 3]
    if not rings_a or not rings_b:
        return False
    if len(rings_a) * len(rings_b) > 250000:
        return True
    if sum(len(r) for r in rings_a) + sum(len(r) for r in rings_b) > 4 * MAX_EVENT_POINTS:
        return True
    effort = effort if effort is not None else Effort(MAX_OVERLAP_EFFORT)
    boxes_b = [bbox_of(r) for r in rings_b]
    pad_y = tolerance_km / 110.57
    for ring in rings_a:
        if not effort.spend(len(rings_b) // 4 + 1):
            return True
        box = bbox_of(ring)
        pad_x = tolerance_km / max(20.0, 111.32 * math.cos(math.radians(ring[0][1])))
        for other, other_box in zip(rings_b, boxes_b):
            if _bbox_overlap(box, other_box, pad_x, pad_y) and _touch(ring, other, box, other_box,
                                                                      tolerance_km, effort):
                return True
    return False


# --------------------------------------------------------------------------- Orte


class Places:
    """Ortsnamen mit Koordinaten (Hessen und Umgebung), nach Einwohnerzahl sortiert."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.rows: List[Tuple[str, float, float, str, int]] = []
        source = path or GEODATA / "places.tsv"
        try:
            lines = source.read_text(encoding="utf-8").splitlines()[1:]
        except OSError:
            lines = []
        for line in lines:
            parts = line.split("\t")
            if len(parts) < 5:
                continue
            try:
                self.rows.append((parts[0], float(parts[1]), float(parts[2]), parts[3], int(parts[4] or 0)))
            except ValueError:
                continue
        self.rows.sort(key=lambda r: -r[4])

    def within(self, geometry: Optional[dict], limit: int = 3, effort: Optional[Effort] = None) -> List[str]:
        """Die größten Orte, die in den Flächen liegen (soweit der Aufwand reicht)."""
        rings = [r for r in rings_of(geometry) if len(r) >= 4]
        if not rings:
            return []
        boxes = [bbox_of(r) for r in rings]
        # Die größten Orte stehen vorn; ein Gebiet mit Orten ist nach wenigen Zeilen benannt.
        # Der Vorrat begrenzt die Suche in Flächen, die keinen Ort enthalten.
        effort = effort if effort is not None else Effort(MAX_OVERLAP_EFFORT)
        out: List[str] = []
        for name, lat, lon, _state, _pop in self.rows:
            if not effort.spend(len(rings) // 4 + 1):
                break
            for ring, box in zip(rings, boxes):
                if not (box[0] <= lon <= box[2] and box[1] <= lat <= box[3]):
                    continue
                if not effort.spend(len(ring) // 4 + 1):
                    break
                if point_in_ring(lon, lat, ring):
                    out.append(name)
                    break
            if len(out) >= limit:
                break
        return out

    def lookup(self, query: str) -> Optional[Tuple[str, float, float]]:
        """Ort nach Name: exakt, sonst eindeutiger Anfang. None, wenn unbekannt."""
        wanted = _fold(query)
        if len(wanted) < 3:
            return None
        starts = []
        for name, lat, lon, _state, _pop in self.rows:
            folded = _fold(name)
            if folded == wanted:
                return name, lat, lon
            if folded.startswith(wanted):
                starts.append((name, lat, lon))
        return starts[0] if len(starts) == 1 else None


def _fold(text: str) -> str:
    out = (text or "").strip().casefold()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        out = out.replace(a, b)
    return " ".join(out.split())


def center_of(geometry: Optional[dict]) -> Optional[Tuple[float, float]]:
    """Mitte des umschließenden Rechtecks als (lat, lon) — nur zur groben Angabe."""
    rings = [r for r in rings_of(geometry) if r]
    if not rings:
        return None
    boxes = [bbox_of(r) for r in rings]
    west, south = min(b[0] for b in boxes), min(b[1] for b in boxes)
    east, north = max(b[2] for b in boxes), max(b[3] for b in boxes)
    return (south + north) / 2.0, (west + east) / 2.0


def all_points(rings: Iterable[Ring]) -> List[Tuple[float, float]]:
    return [p for ring in rings for p in ring]


# --------------------------------------------------------------------------- Kreise


class District:
    __slots__ = ("ars", "name", "kind", "rings", "boxes")

    def __init__(self, ars: str, name: str, kind: str, rings: List[Ring]) -> None:
        self.ars = ars
        self.name = name
        self.kind = kind
        self.rings = rings
        self.boxes = [bbox_of(r) for r in rings]

    @property
    def is_city(self) -> bool:
        return "stadt" in self.kind.casefold()

    @property
    def title(self) -> str:
        """Name mit Art, wo der Name allein mehrdeutig wäre (Kassel, Offenbach)."""
        if self.is_city:
            return f"Stadt {self.name}"
        return self.name if "kreis" in self.name.casefold() else f"Kreis {self.name}"

    @property
    def short(self) -> str:
        """Knappe, eindeutige Form für Funknachrichten: Städte mit Namen, Landkreise als "Kr. Fulda"."""
        if self.is_city or "kreis" in self.name.casefold():
            return self.name
        return f"Kr. {self.name}"

    def contains(self, lat: float, lon: float) -> bool:
        return any(b[0] <= lon <= b[2] and b[1] <= lat <= b[3] and point_in_ring(lon, lat, r)
                   for r, b in zip(self.rings, self.boxes))

    def touches(self, ring: Ring, tolerance_km: float = 0.0, effort: Optional[Effort] = None) -> bool:
        return any(rings_touch(ring, own, tolerance_km, effort) for own in self.rings)


class Districts:
    """Kreise und kreisfreie Städte (mitgeliefert: Hessen, BKG VG250, vereinfacht auf rund 100 m)."""

    # NINA führt Hanau (seit 2026 kreisfrei, 06415) weiter unter dem Main-Kinzig-Kreis.
    ONLINE_ALIASES = {"06435": ("06435", "06415")}

    def __init__(self, path: Optional[Path] = None) -> None:
        self.items: List[District] = []
        self.source = ""
        try:
            data = json.loads((path or GEODATA / "kreise_hessen.geojson").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        self.source = str((data.get("properties") or {}).get("source") or "")
        for feature in data.get("features") or []:
            props = feature.get("properties") or {}
            rings = [r for r in rings_of(feature) if len(r) >= 4]
            if props.get("ars") and rings:
                self.items.append(District(str(props["ars"]), str(props.get("name") or ""),
                                           str(props.get("kind") or ""), rings))
        self._by_ars = {d.ars: d for d in self.items}

    def get(self, ars: str) -> Optional[District]:
        return self._by_ars.get(str(ars or "")[:5])

    def of_point(self, lat: float, lon: float) -> Optional[District]:
        return next((d for d in self.items if d.contains(lat, lon)), None)

    def touching(self, geometry: Optional[dict], tolerance_km: float = 0.0) -> List[District]:
        """Kreise, die von den Flächen berührt werden."""
        rings = [r for r in rings_of(geometry) if len(r) >= 4]
        if not rings or len(rings) > MAX_DETAILED_POLYGONS:
            return []
        effort = Effort()   # ein Vorrat für alle Kreise: begrenzt die Rechenzeit je Gebiet
        out: List[District] = []
        for district in self.items:
            hit = any(district.touches(r, tolerance_km, effort) for r in rings)
            if effort.exhausted:
                break       # nicht zu Ende geprüft: lieber weniger nennen als geratene Kreise
            if hit:
                out.append(district)
        return out

    def lookup(self, query: str) -> Optional[District]:
        """Kreis nach Name. Vorsätze wie "Kreis", "Landkreis", "Lkr", "Stadt" sind erlaubt."""
        wanted = _fold(query)
        prefix = ""
        for candidate in ("landkreis ", "lkr. ", "lkr ", "kreis ", "kreisfreie stadt ", "stadt "):
            if wanted.startswith(candidate):
                prefix, wanted = candidate.strip(), wanted[len(candidate):].strip()
                break
        if len(wanted) < 3:
            return None
        matches = [d for d in self.items if _fold(d.name) == wanted]
        if not matches:
            matches = [d for d in self.items if _fold(d.name).startswith(wanted)]
        if prefix in ("stadt", "kreisfreie stadt"):
            matches = [d for d in matches if d.is_city]
        elif prefix:
            matches = [d for d in matches if not d.is_city]
        return matches[0] if len(matches) == 1 else None

    def geometry_for(self, ars_list: Iterable[str], online: bool = False) -> Optional[dict]:
        """MultiPolygon der genannten Kreise; None, wenn keiner bekannt ist."""
        polygons = []
        for ars in self.expand(ars_list, online):
            district = self.get(ars)
            if district is not None:
                polygons.extend([[[list(p) for p in ring]] for ring in district.rings])
        return {"type": "MultiPolygon", "coordinates": polygons} if polygons else None

    def expand(self, ars_list: Iterable[str], online: bool = False) -> List[str]:
        out: List[str] = []
        for ars in ars_list:
            key = str(ars or "")[:5]
            for item in (self.ONLINE_ALIASES.get(key, (key,)) if online else (key,)):
                if item not in out:
                    out.append(item)
        return out

    def region(self, keys: Iterable[str]) -> Optional["Region"]:
        """Zielregion aus Kreisen (ARS oder Name). None, wenn keiner erkannt wird."""
        chosen = []
        for key in keys:
            district = self.get(key) if str(key).strip().isdigit() else self.lookup(str(key))
            if district is not None and district not in chosen:
                chosen.append(district)
        if not chosen:
            return None
        geojson = {
            "type": "Feature",
            "properties": {"name": "/".join(d.name for d in chosen), "source": self.source, "tolerance_km": 0.5},
            "geometry": {"type": "MultiPolygon",
                         "coordinates": [[[list(p) for p in ring]] for d in chosen for ring in d.rings]},
        }
        return Region(geojson)
