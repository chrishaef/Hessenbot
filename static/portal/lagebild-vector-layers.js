/* CRT-Ebenen für OpenMapTiles/MapLibre (Lagebild) — Sichtbarkeit folgt dem Phosphor-Stil. */
(function (root) {
  "use strict";

  var MAJOR_ROADS = ["motorway", "trunk", "primary", "motorway_link", "trunk_link", "primary_link"];
  var MID_ROADS = ["secondary", "tertiary", "secondary_link", "tertiary_link", "rail", "transit"];
  var MINOR_ROADS = ["minor", "service", "path", "track", "footway", "cycleway", "bridleway", "steps"];
  var MAJOR_PLACES = ["city", "town", "country", "state", "capital"];
  var MID_PLACES = ["village", "suburb", "hamlet"];

  function filterText(layer) {
    try {
      return JSON.stringify(layer && layer.filter ? layer.filter : []);
    } catch (e) {
      return "";
    }
  }

  function hasAny(text, names) {
    var i;
    for (i = 0; i < names.length; i++) {
      if (text.indexOf('"' + names[i] + '"') >= 0) return true;
    }
    return false;
  }

  function groupOf(layer) {
    layer = layer || {};
    var sl = String(layer["source-layer"] || "");
    var id = String(layer.id || "").toLowerCase();
    var flt = filterText(layer);
    if (sl === "building" || sl === "housenumber" || id.indexOf("building") >= 0) return "building";
    if (sl === "poi" || id.indexOf("poi") >= 0) return "poi";
    if (sl === "water" || sl === "waterway" || id.indexOf("water") >= 0) {
      return sl === "waterway" || id.indexOf("waterway") >= 0 ? "waterway" : "water";
    }
    if (sl === "transportation_name" || id.indexOf("road-label") >= 0 || id.indexOf("highway-name") >= 0) {
      return "road_labels";
    }
    if (sl === "place" || id.indexOf("place-") >= 0) {
      if (hasAny(flt, MAJOR_PLACES) || id.indexOf("city") >= 0) return "places_major";
      if (hasAny(flt, MID_PLACES)) return "places_mid";
      return "places_minor";
    }
    if (sl === "transportation" || id.indexOf("road") >= 0 || id.indexOf("highway") >= 0 || id.indexOf("rail") >= 0) {
      if (hasAny(flt, MINOR_ROADS) || id.indexOf("path") >= 0 || id.indexOf("minor") >= 0) return "roads_minor";
      if (hasAny(flt, MID_ROADS) || id.indexOf("secondary") >= 0 || id.indexOf("rail") >= 0) return "roads_mid";
      if (hasAny(flt, MAJOR_ROADS) || id.indexOf("motorway") >= 0 || id.indexOf("trunk") >= 0 || id.indexOf("primary") >= 0) {
        return "roads_major";
      }
      return "roads_mid";
    }
    if (sl === "landcover" || sl === "landuse" || sl === "park" || sl === "landcover") return "land";
    if (sl === "boundary" || sl === "aeroway") return "boundary";
    if (layer.type === "background") return "land";
    return "other";
  }

  /** Fixed CRT groups (Detail-Regler entfernt): Netz + Orte, kein Gebäude/POI/Label-Salat. */
  function groupsForCrt() {
    return {
      land: true,
      water: true,
      waterway: true,
      roads_major: true,
      roads_mid: true,
      roads_minor: true,
      places_major: true,
      places_mid: true,
      places_minor: false,
      road_labels: false,
      building: false,
      poi: false,
      boundary: true,
      other: true,
    };
  }

  /** @deprecated Detail-Stufen entfallen; Alias auf CRT-Gruppen. */
  function groupsForTier(_tier) {
    return groupsForCrt();
  }

  function visibilityFor(layer, _tier) {
    var allowed = groupsForCrt();
    var g = groupOf(layer);
    if (!allowed[g]) return "none";
    // Style-Mute (phosphorize_style) nicht wieder einschalten.
    try {
      var layout = layer && layer.layout;
      if (layout && layout.visibility === "none") return "none";
    } catch (e) {
      /* ignore */
    }
    return "visible";
  }

  var api = {
    groupOf: groupOf,
    groupsForCrt: groupsForCrt,
    groupsForTier: groupsForTier,
    visibilityFor: visibilityFor,
  };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.LagebildVectorLayers = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
