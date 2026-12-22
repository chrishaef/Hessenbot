# Geodaten des Warnspeichers

Alle Dateien werden lokal gelesen; der Bot lädt dafür nichts aus dem Netz.

| Datei | Inhalt | Herkunft | Lizenz |
|---|---|---|---|
| `hessen.geojson` | Umriss von Hessen, Standard-Zielregion | Natural Earth 1:10m, Admin 1 | gemeinfrei |
| `kreise_hessen.geojson` | Grenzen der 21 Landkreise und 6 kreisfreien Städte in Hessen (Gebietsstand mit kreisfreiem Hanau), je Kreis Schlüssel, Name und Art | BKG, VG250 (Verwaltungsgebiete 1:250 000), abgerufen am 22.12.2026 über den WFS `wfs_vg250` | Datenlizenz Deutschland – Namensnennung – Version 2.0 (dl-de/by-2-0), © GeoBasis-DE / BKG 2026 |
| `places.tsv` | 838 Orte ab 3000 Einwohnern in Hessen und Umgebung (49,2–51,8° N, 7,5–10,5° O) mit Koordinaten | GeoNames (`cities1000`) | CC BY 4.0, © GeoNames (geonames.org) |

`hessen.geojson` ist unverändert aus dem Repository des DAB+-Gateways übernommen
(`gateway/dabgw/geodata/`, erzeugt mit `tools/build_geodata.py`). `places.tsv` ist ein
Ausschnitt der dortigen Ortsliste.

Die Kreisgrenzen sind gegenüber dem Original vereinfacht (Douglas-Peucker, rund 100 m; Flächen unter etwa 1,5 Hektar entfallen). An einer Kreisgrenze kann ein Punkt deshalb um diese Größenordnung dem Nachbarkreis zufallen. Die Datei ist ein bearbeiteter Auszug im Sinne der Lizenz.

Der Umriss ist generalisiert. Seine Eigenschaft `tolerance_km` (2 km) weitet jede
Gebietsprüfung, damit eine Zelle an der Landesgrenze als berührt gilt.

Zielregion aus einzelnen Kreisen: `[warnings] regionDistricts` (Namen oder Schlüssel,
kommagetrennt). Eine eigene Zielregion als Datei: GeoJSON mit `Polygon` oder `MultiPolygon` (auch als `Feature`
oder `FeatureCollection`) ablegen und in `config.ini` unter `[warnings] regionFile`
eintragen. Optionale Eigenschaften: `name`, `tolerance_km`.
