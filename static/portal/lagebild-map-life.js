/* Lagebild basemap identity — keep in sync with lagebild-radar.js syncBasemap.
 * Radius/zoom must not force a new tile layer (PR-B). Leaflet-specific swap stays in radar.js.
 */
(function (root) {
  "use strict";

  function tileTemplate(baseTile) {
    return String(baseTile || "");
  }

  function templateHasRadius(tpl) {
    return /(?:\?|&)radius_km=/.test(String(tpl || ""));
  }

  function identityKey(opts) {
    opts = opts || {};
    var lat = Number(opts.lat);
    var lon = Number(opts.lon);
    if (!isFinite(lat)) lat = 0;
    if (!isFinite(lon)) lon = 0;
    return [
      String(opts.theme || ""),
      lat.toFixed(5),
      lon.toFixed(5),
      String(opts.tileTpl || ""),
    ].join("|");
  }

  function keepMapWhenTilesUnready(hasMap) {
    return !!hasMap;
  }

  function bumpGen(prev) {
    return (Number(prev) || 0) + 1;
  }

  function genIsCurrent(applied, current) {
    return applied === current;
  }

  var api = {
    tileTemplate: tileTemplate,
    templateHasRadius: templateHasRadius,
    identityKey: identityKey,
    keepMapWhenTilesUnready: keepMapWhenTilesUnready,
    bumpGen: bumpGen,
    genIsCurrent: genIsCurrent,
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  root.LagebildMapLife = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
