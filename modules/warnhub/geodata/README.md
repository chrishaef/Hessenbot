# Geodaten des Warnspeichers

Beide Dateien werden lokal gelesen; der Bot lädt dafür nichts aus dem Netz.

| Datei | Inhalt | Herkunft | Lizenz |
|---|---|---|---|
| `hessen.geojson` | Umriss von Hessen, Standard-Zielregion | Natural Earth 1:10m, Admin 1 | gemeinfrei |
| `places.tsv` | 838 Orte ab 3000 Einwohnern in Hessen und Umgebung (49,2–51,8° N, 7,5–10,5° O) mit Koordinaten | GeoNames (`cities1000`) | CC BY 4.0, © GeoNames (geonames.org) |

`hessen.geojson` ist unverändert aus dem Repository des DAB+-Gateways übernommen
(`gateway/dabgw/geodata/`, erzeugt mit `tools/build_geodata.py`). `places.tsv` ist ein
Ausschnitt der dortigen Ortsliste.

Der Umriss ist generalisiert. Seine Eigenschaft `tolerance_km` (2 km) weitet jede
Gebietsprüfung, damit eine Zelle an der Landesgrenze als berührt gilt.

Eine eigene Zielregion: GeoJSON mit `Polygon` oder `MultiPolygon` (auch als `Feature`
oder `FeatureCollection`) ablegen und in `config.ini` unter `[warnings] regionFile`
eintragen. Optionale Eigenschaften: `name`, `tolerance_km`.
