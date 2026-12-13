/* Lagebild radar/Mercator helpers — keep in sync with modules/lagebild_radar_geo.py */
(function (root) {
  "use strict";

  var MERCATOR_MPP_Z0 = 156543.03392;
  var RADAR_RADIUS_FRAC = 0.46;
  var VIEW_ZOOM_MIN = 7;
  var VIEW_ZOOM_MAX = 14;

  function radarRadiusPx(canvasW, canvasH) {
    var w = canvasW || 350;
    var h = canvasH == null ? w : canvasH;
    return Math.max(1, Math.min(w, h) * RADAR_RADIUS_FRAC);
  }

  function zoomForRadarScale(lat, radiusKm, radiusPx) {
    var cos = Math.max(0.2, Math.abs(Math.cos((Number(lat) * Math.PI) / 180)));
    var desiredMpp =
      (Math.max(1, Number(radiusKm)) * 1000) / Math.max(1, Number(radiusPx));
    return Math.log(MERCATOR_MPP_Z0 * cos / desiredMpp) / Math.LN2;
  }

  function clampViewZoom(z, zmin, zmaxView) {
    if (!isFinite(z)) return zmin;
    return Math.max(zmin, Math.min(zmaxView, z));
  }

  function mercatorMetersPerPixel(lat, zoom) {
    var cos = Math.max(0.2, Math.abs(Math.cos((Number(lat) * Math.PI) / 180)));
    return (MERCATOR_MPP_Z0 * cos) / Math.pow(2, Number(zoom));
  }

  function geoRadiusKmAtView(lat, viewZoom, radiusPx) {
    return (mercatorMetersPerPixel(lat, viewZoom) * Number(radiusPx)) / 1000;
  }

  var WINDOW_MIN_MIN = 1;
  var WINDOW_MIN_MAX = 90;
  var WINDOW_MIN_DEFAULT = 60;

  function clampWindowMinutes(raw) {
    var val = Number(raw);
    if (!isFinite(val)) val = WINDOW_MIN_DEFAULT;
    return Math.max(WINDOW_MIN_MIN, Math.min(WINDOW_MIN_MAX, Math.round(val)));
  }

  function detailNativeZoomTier(detail) {
    var d = Math.max(0, Math.min(100, Number(detail) || 0));
    if (d < 35) return 9;
    if (d < 70) return 10;
    return 11;
  }

  function detailVisualTier(detail) {
    var d = Math.max(0, Math.min(100, Number(detail) || 0));
    if (d < 35) return 0;
    if (d < 70) return 1;
    return 2;
  }

  var api = {
    MERCATOR_MPP_Z0: MERCATOR_MPP_Z0,
    RADAR_RADIUS_FRAC: RADAR_RADIUS_FRAC,
    VIEW_ZOOM_MIN: VIEW_ZOOM_MIN,
    VIEW_ZOOM_MAX: VIEW_ZOOM_MAX,
    radarRadiusPx: radarRadiusPx,
    zoomForRadarScale: zoomForRadarScale,
    clampViewZoom: clampViewZoom,
    mercatorMetersPerPixel: mercatorMetersPerPixel,
    geoRadiusKmAtView: geoRadiusKmAtView,
    WINDOW_MIN_MIN: WINDOW_MIN_MIN,
    WINDOW_MIN_MAX: WINDOW_MIN_MAX,
    WINDOW_MIN_DEFAULT: WINDOW_MIN_DEFAULT,
    clampWindowMinutes: clampWindowMinutes,
    detailNativeZoomTier: detailNativeZoomTier,
    detailVisualTier: detailVisualTier,
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  root.LagebildGeo = api;
})(typeof globalThis !== "undefined" ? globalThis : this);