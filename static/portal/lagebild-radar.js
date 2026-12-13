/* Lagebild radar canvas — polls /api/public/lagebild, Portal HF/MQTT colors. */
(function () {
  "use strict";

  var root = document.getElementById("lagebild-root");
  if (!root) return;

  var api = root.getAttribute("data-api") || "/api/public/lagebild";
  var canvas = document.getElementById("lagebild-canvas");
  var basemap = document.getElementById("lagebild-basemap");
  var statusEl = document.getElementById("lagebild-status");
  var windowEl = document.getElementById("lagebild-window");
  var windowLabel = document.getElementById("lagebild-window-label");
  var mapEl = document.getElementById("lagebild-map-opacity");
  var mapLabel = document.getElementById("lagebild-map-label");
  var detailEl = document.getElementById("lagebild-detail");
  var detailLabel = document.getElementById("lagebild-detail-label");
  var radiusEl = document.getElementById("lagebild-radius");
  var radiusLabel = document.getElementById("lagebild-radius-label");
  var mqttEl = document.getElementById("lagebild-mqtt");

  var attrEl = document.getElementById("lagebild-attribution");

  var state = {
    payload: null,
    sweep: 0,
    lastSweep: 0,
    /** @type {Object.<string, {heard: number, revealed: boolean}>} */
    blips: {},
    pollTimer: null,
    raf: null,
    map: null,
    tileLayer: null,
    mapKey: "",
    detailNativeTier: -1,
    detailApplyTimer: null,
    pollDebounceTimer: null,
  };

  var PREFS_KEY = "hessenbot-lagebild-prefs";

  var geo = typeof LagebildGeo !== "undefined" ? LagebildGeo : null;
  var TWO_PI = Math.PI * 2;
  var SWEEP_STEP = 0.012;
  var RADAR_RADIUS_FRAC = geo ? geo.RADAR_RADIUS_FRAC : 0.46;

  function normAngle(a) {
    a = a % TWO_PI;
    if (a < 0) a += TWO_PI;
    return a;
  }

  /** True if sweep moved from prev→curr across target (handles wrap). */
  function sweepCrossed(prev, curr, target) {
    prev = normAngle(prev);
    curr = normAngle(curr);
    target = normAngle(target);
    if (prev <= curr) return target >= prev && target < curr;
    return target >= prev || target < curr;
  }

  function blipKey(kind, id, heard) {
    return kind + ":" + id + ":" + String(heard || 0);
  }

  function screenAngle(x, y, cx, cy) {
    return normAngle(Math.atan2(y - cy, x - cx));
  }

  /**
   * Live: erst sichtbar nach Sweep-Überfahrt; Alpha fällt bis Fensterende auf 0.
   * Historie: sofort sichtbar, leicht abgedunkelt.
   */
  function visibilityFor(kind, id, heard, angle, age, windowS) {
    var key = blipKey(kind, id, heard);
    var blip = state.blips[key];
    if (!blip) {
      blip = { heard: heard, revealed: false };
      state.blips[key] = blip;
    }
    if (!blip.revealed && sweepCrossed(state.lastSweep, state.sweep, angle)) {
      blip.revealed = true;
    }
    if (!blip.revealed) return { show: false, alpha: 0 };
    var span = Math.max(60, windowS);
    var alpha = 1 - age / span;
    if (alpha < 0) alpha = 0;
    if (alpha > 1) alpha = 1;
    // leicht langsamer Start, stärker gegen Ende
    alpha = Math.pow(alpha, 0.85);
    return { show: alpha > 0.02, alpha: alpha };
  }

  function pruneBlips(activeKeys) {
    Object.keys(state.blips).forEach(function (k) {
      if (!activeKeys[k]) delete state.blips[k];
    });
  }

  function cssColor(name, fallback) {
    var v = getComputedStyle(root).getPropertyValue(name).trim();
    return v || fallback;
  }

  function hfColor() {
    return cssColor("--lb-hf", "#20c997");
  }

  function mqttColor() {
    return cssColor("--lb-mqtt", "#a03cb0");
  }

  function windowMinutes() {
    if (geo) return geo.clampWindowMinutes(windowEl && windowEl.value);
    var m = Number(windowEl && windowEl.value) || 60;
    return Math.max(1, Math.min(90, Math.round(m)));
  }

  function windowSeconds() {
    return windowMinutes() * 60;
  }

  function detailNativeZoom() {
    if (geo) return geo.detailNativeZoomTier(detailEl && detailEl.value);
    var d = Number(detailEl && detailEl.value) || 50;
    if (d < 35) return 9;
    if (d < 70) return 10;
    return 11;
  }

  function applyDetailVisuals() {
    if (!basemap) return;
    var tier = geo ? geo.detailVisualTier(detailEl && detailEl.value) : 1;
    basemap.classList.remove(
      "lagebild-basemap--detail-0",
      "lagebild-basemap--detail-1",
      "lagebild-basemap--detail-2"
    );
    basemap.classList.add("lagebild-basemap--detail-" + tier);
  }

  function applyDetailNativeZoom() {
    var zNat = detailNativeZoom();
    if (state.detailNativeTier === zNat) return;
    state.detailNativeTier = zNat;
    if (!state.tileLayer || !state.map) return;
    if (typeof state.tileLayer.setMaxNativeZoom === "function") {
      state.tileLayer.setMaxNativeZoom(zNat);
    } else {
      state.tileLayer.options.maxNativeZoom = zNat;
    }
    state.tileLayer.redraw();
  }

  function scheduleDetailNativeZoom() {
    if (state.detailApplyTimer) clearTimeout(state.detailApplyTimer);
    state.detailApplyTimer = setTimeout(function () {
      state.detailApplyTimer = null;
      applyDetailNativeZoom();
    }, 400);
  }

  function schedulePollDebounced() {
    if (state.pollDebounceTimer) clearTimeout(state.pollDebounceTimer);
    state.pollDebounceTimer = setTimeout(function () {
      state.pollDebounceTimer = null;
      schedulePoll();
    }, 500);
  }

  function readPrefs() {
    var prefs = {};
    try {
      prefs = JSON.parse(localStorage.getItem(PREFS_KEY) || "{}") || {};
    } catch (e) {
      prefs = {};
    }
    try {
      var q = new URLSearchParams(window.location.search);
      if (q.has("window_min")) prefs.window_min = q.get("window_min");
      if (q.has("radius_km")) prefs.radius_km = q.get("radius_km");
      if (q.has("detail")) prefs.detail = q.get("detail");
      if (q.has("map_opacity")) prefs.map_opacity = q.get("map_opacity");
      if (q.has("mqtt")) prefs.mqtt = q.get("mqtt");
    } catch (e2) {
      /* ignore */
    }
    return prefs;
  }

  function applyPrefs(prefs) {
    if (!prefs) return;
    if (windowEl && prefs.window_min != null) windowEl.value = String(prefs.window_min);
    if (radiusEl && prefs.radius_km != null) radiusEl.value = String(prefs.radius_km);
    if (detailEl && prefs.detail != null) detailEl.value = String(prefs.detail);
    if (mapEl && prefs.map_opacity != null) mapEl.value = String(prefs.map_opacity);
    if (mqttEl && prefs.mqtt != null) mqttEl.checked = prefs.mqtt === "1" || prefs.mqtt === true;
  }

  function savePrefs() {
    try {
      localStorage.setItem(
        PREFS_KEY,
        JSON.stringify({
          window_min: windowMinutes(),
          radius_km: Number(radiusEl && radiusEl.value) || 75,
          detail: Number(detailEl && detailEl.value) || 50,
          map_opacity: Number(mapEl && mapEl.value) || 45,
          mqtt: mqttEl && mqttEl.checked ? "1" : "0",
        })
      );
    } catch (e) {
      /* ignore */
    }
  }

  function updateLabels() {
    if (windowLabel && windowEl) {
      windowLabel.textContent = "Anzeige " + windowMinutes() + " min";
    }
    if (mapLabel && mapEl) mapLabel.textContent = "Karte " + mapEl.value + " %";
    if (detailLabel && detailEl) detailLabel.textContent = "Detail " + detailEl.value + " %";
    if (radiusLabel && radiusEl) radiusLabel.textContent = "Radius " + radiusEl.value + " km";
    if (basemap && mapEl) {
      var op = String(Number(mapEl.value) / 100);
      basemap.style.opacity = op;
      basemap.setAttribute("data-opacity", op);
    } else if (basemap && basemap.getAttribute("data-opacity")) {
      basemap.style.opacity = basemap.getAttribute("data-opacity");
    }
  }

  function formatClock(ts) {
    if (!ts) return "—";
    var d = new Date(ts * 1000);
    function pad(n) {
      return n < 10 ? "0" + n : String(n);
    }
    return pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds());
  }

  function project(lat, lon, center, radiusKm, cx, cy, r) {
    var dLat = ((lat - center.lat) * Math.PI) / 180;
    var dLon = ((lon - center.lon) * Math.PI) / 180;
    var cos = Math.cos((center.lat * Math.PI) / 180);
    var north = dLat * 6371;
    var east = dLon * cos * 6371;
    var scale = r / Math.max(1, radiusKm);
    return { x: cx + east * scale, y: cy - north * scale };
  }

  function ringKm(radiusKm) {
    if (radiusKm <= 40) return [10, 20, radiusKm];
    if (radiusKm <= 70) return [25, 50, radiusKm];
    return [25, 75, radiusKm];
  }

  function lineStyle(port, viaMqtt, ctx) {
    var color = viaMqtt ? mqttColor() : hfColor();
    ctx.strokeStyle = color;
    if (port === "TRACEROUTE") {
      ctx.lineWidth = 2.2;
      ctx.setLineDash([]);
    } else if (port === "NODEINFO") {
      ctx.lineWidth = 1;
      ctx.setLineDash([2, 4]);
    } else {
      ctx.lineWidth = 1.4;
      ctx.setLineDash([]);
    }
  }

  function drawDiamond(ctx, x, y, size, color) {
    ctx.beginPath();
    ctx.moveTo(x, y - size);
    ctx.lineTo(x + size, y);
    ctx.lineTo(x, y + size);
    ctx.lineTo(x - size, y);
    ctx.closePath();
    ctx.fillStyle = color;
    ctx.fill();
  }

  function drawShortName(ctx, x, y, name, color, markerSize) {
    if (!name) return;
    var label = String(name).slice(0, 4);
    ctx.font = "600 10px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    var tx = x + markerSize + 4;
    var ty = y;
    ctx.lineWidth = 3;
    ctx.strokeStyle = "rgba(5, 8, 7, 0.85)";
    ctx.strokeText(label, tx, ty);
    ctx.fillStyle = color;
    ctx.fillText(label, tx, ty);
  }

  function draw() {
    if (!canvas) return;
    var ctx = canvas.getContext("2d");
    var w = canvas.width;
    var h = canvas.height;
    var cx = w / 2;
    var cy = h / 2;
    var r = Math.min(w, h) * RADAR_RADIUS_FRAC;
    ctx.clearRect(0, 0, w, h);

    var radiusKm = Number(radiusEl && radiusEl.value) || 75;
    var payload = state.payload || {};
    var center = payload.center || { lat: 50.1, lon: 8.7 };
    var rings = ringKm(radiusKm);
    var ringColor = "rgba(32, 201, 151, 0.28)";

    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.clip();

    // Crosshair
    ctx.strokeStyle = ringColor;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(cx - r, cy);
    ctx.lineTo(cx + r, cy);
    ctx.moveTo(cx, cy - r);
    ctx.lineTo(cx, cy + r);
    ctx.stroke();

    rings.forEach(function (km) {
      var rr = (km / radiusKm) * r;
      ctx.beginPath();
      ctx.arc(cx, cy, rr, 0, Math.PI * 2);
      ctx.strokeStyle = ringColor;
      ctx.stroke();
      ctx.fillStyle = hfColor();
      ctx.globalAlpha = 0.75;
      ctx.font = "11px sans-serif";
      ctx.fillText(String(Math.round(km)) + " km", cx + 4, cy - rr + 12);
      ctx.globalAlpha = 1;
    });

    // Sweep — Winkel vor dem Schritt merken, damit Überfahrt erkannt wird
    state.lastSweep = state.sweep;
    state.sweep = normAngle(state.sweep + SWEEP_STEP);
    ctx.beginPath();
    ctx.moveTo(cx, cy);
    ctx.arc(cx, cy, r, state.sweep - 0.35, state.sweep);
    ctx.closePath();
    ctx.fillStyle = "rgba(32, 201, 151, 0.12)";
    ctx.fill();
    ctx.beginPath();
    ctx.moveTo(cx, cy);
    ctx.lineTo(cx + Math.cos(state.sweep) * r, cy + Math.sin(state.sweep) * r);
    ctx.strokeStyle = hfColor();
    ctx.lineWidth = 1.5;
    ctx.setLineDash([]);
    ctx.stroke();

    var now = Date.now() / 1000;
    var windowS = windowSeconds();
    var detailPct = Number(detailEl && detailEl.value) || 50;
    var showLabels = detailPct >= 35;
    var activeKeys = {};

    var events = payload.events || [];
    events.forEach(function (ev) {
      if (ev.from_lat == null || ev.from_lon == null) return;
      var a = project(ev.from_lat, ev.from_lon, center, radiusKm, cx, cy, r);
      var b = null;
      if (ev.to_lat != null && ev.to_lon != null) {
        b = project(ev.to_lat, ev.to_lon, center, radiusKm, cx, cy, r);
      } else {
        b = { x: cx, y: cy };
      }
      var ang = screenAngle(a.x, a.y, cx, cy);
      var heard = ev.ts || 0;
      var age = Math.max(0, now - heard);
      var key = blipKey("ev", (ev.from_id || 0) + "-" + heard + "-" + (ev.port || ""), heard);
      activeKeys[key] = true;
      // visibilityFor nutzt denselben Key-Aufbau — hier manuell via Kind/Id
      var vis = visibilityFor(
        "ev",
        (ev.from_id || 0) + "-" + heard + "-" + (ev.port || ""),
        heard,
        ang,
        age,
        windowS
      );
      if (!vis.show) return;
      ctx.globalAlpha = vis.alpha;
      lineStyle(ev.port, ev.via_mqtt, ctx);
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      ctx.stroke();
      ctx.setLineDash([]);
      if (ev.port === "TRACEROUTE" && Array.isArray(ev.route_back) && ev.route_back.length) {
        ctx.setLineDash([6, 4]);
        ctx.beginPath();
        ctx.moveTo(b.x, b.y);
        ctx.lineTo(a.x, a.y);
        ctx.stroke();
        ctx.setLineDash([]);
      }
      ctx.globalAlpha = 1;
    });

    var nodes = payload.nodes || [];
    nodes.forEach(function (n) {
      var p = project(n.lat, n.lon, center, radiusKm, cx, cy, r);
      var heard = n.last_heard || now;
      var age = Math.max(0, now - heard);
      var ang = screenAngle(p.x, p.y, cx, cy);
      var id = n.id != null ? n.id : n.short_name || "?";
      activeKeys[blipKey("node", id, heard)] = true;
      var vis = visibilityFor("node", id, heard, ang, age, windowS);
      if (!vis.show) return;
      var color = n.via_mqtt ? mqttColor() : hfColor();
      var marker = n.is_router ? 6 : 3.5;
      ctx.globalAlpha = vis.alpha;
      if (n.is_router) {
        drawDiamond(ctx, p.x, p.y, marker, hfColor());
        if (showLabels) drawShortName(ctx, p.x, p.y, n.short_name, hfColor(), marker);
      } else {
        ctx.beginPath();
        ctx.arc(p.x, p.y, marker, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.fill();
        if (showLabels) drawShortName(ctx, p.x, p.y, n.short_name, color, marker);
      }
      ctx.globalAlpha = 1;
    });

    pruneBlips(activeKeys);

    // Bot center
    ctx.beginPath();
    ctx.moveTo(cx, cy - 7);
    ctx.lineTo(cx + 6, cy + 5);
    ctx.lineTo(cx - 6, cy + 5);
    ctx.closePath();
    ctx.fillStyle = hfColor();
    ctx.fill();

    ctx.restore();
    if (typeof document !== "undefined" && document.hidden) {
      state.raf = null;
      return;
    }
    state.raf = requestAnimationFrame(draw);
  }

  function updateStatus(payload) {
    if (!statusEl) return;
    var s = (payload && payload.stats) || {};
    var n = s.nodes_on_map || 0;
    var last = formatClock(s.last_packet_ts);
    var miss = s.packets_without_position || 0;
    statusEl.textContent =
      n +
      " Nodes auf dem Lagebild · Letztes Paket " +
      last +
      " · " +
      miss +
      " Pakete ohne Standort";
  }

  function queryUrl() {
    var q = new URLSearchParams();
    q.set("window_min", String(windowMinutes()));
    q.set("radius_km", String(radiusEl.value || 75));
    q.set("include_mqtt", mqttEl && mqttEl.checked ? "1" : "0");
    q.set("detail", String(detailEl.value || 50));
    return api + "?" + q.toString();
  }

  function portalTheme() {
    return document.documentElement.getAttribute("data-bs-theme") === "dark"
      ? "dark"
      : "light";
  }

  function tileUrlForTheme(mapInfo) {
    var theme = portalTheme();
    var url =
      theme === "dark"
        ? mapInfo.tile_url_dark || mapInfo.tile_url_light || mapInfo.tile_url || ""
        : mapInfo.tile_url_light || mapInfo.tile_url_dark || mapInfo.tile_url || "";
    return url || "";
  }

  var VIEW_ZOOM_MIN = geo ? geo.VIEW_ZOOM_MIN : 7;
  var VIEW_ZOOM_MAX = geo ? geo.VIEW_ZOOM_MAX : 14;

  function radarRadiusPx() {
    if (canvas && canvas.width > 0) {
      return geo
        ? geo.radarRadiusPx(canvas.width, canvas.height)
        : Math.max(1, Math.min(canvas.width, canvas.height) * RADAR_RADIUS_FRAC);
    }
    var el = basemap || (canvas && canvas.parentElement);
    if (!el) return geo ? geo.radarRadiusPx(350, 350) : 161;
    var box = el.getBoundingClientRect();
    var side = Math.min(box.width, box.height);
    return geo
      ? geo.radarRadiusPx(side, side)
      : Math.max(1, side * RADAR_RADIUS_FRAC);
  }

  function zoomForRadarScale(lat, radiusKm, radiusPx) {
    if (geo) return geo.zoomForRadarScale(lat, radiusKm, radiusPx);
    var cos = Math.max(0.2, Math.abs(Math.cos((Number(lat) * Math.PI) / 180)));
    var desiredMpp =
      (Math.max(1, Number(radiusKm)) * 1000) / Math.max(1, Number(radiusPx));
    return Math.log(156543.03392 * cos / desiredMpp) / Math.LN2;
  }

  function clampViewZoom(z, zminView, zmaxView) {
    if (geo) return geo.clampViewZoom(z, zminView, zmaxView);
    if (!isFinite(z)) return zminView;
    return Math.max(zminView, Math.min(zmaxView, z));
  }

  function makeTileLayer(tileTpl, zminView, zNativeMin, zNativeMax, zmaxView) {
    return L.tileLayer(tileTpl, {
      minZoom: zminView,
      maxZoom: zmaxView,
      minNativeZoom: zNativeMin,
      maxNativeZoom: zNativeMax,
      opacity: 1,
      keepBuffer: 2,
      updateWhenIdle: false,
      updateWhenZooming: false,
      errorTileUrl:
        "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7",
    });
  }

  function syncBasemap(data) {
    if (!basemap || typeof L === "undefined") return;
    var mapInfo = (data && data.map) || {};
    if (attrEl) {
      if (mapInfo.attribution) {
        attrEl.textContent = mapInfo.attribution;
        attrEl.hidden = false;
      } else {
        attrEl.textContent = "";
        attrEl.hidden = true;
      }
    }
    var baseTile = tileUrlForTheme(mapInfo);
    if (!mapInfo.tile_ready || !baseTile) {
      if (state.map) {
        try {
          state.map.remove();
        } catch (e) {
          /* ignore */
        }
        state.map = null;
        state.tileLayer = null;
        state.mapKey = "";
      }
      basemap.classList.remove("lagebild-basemap--tiles");
      return;
    }
    var lat = Number(mapInfo.center_lat);
    var lon = Number(mapInfo.center_lon);
    if (!isFinite(lat) || !isFinite(lon)) {
      lat = data.center && data.center.lat;
      lon = data.center && data.center.lon;
    }
    if (!isFinite(lat) || !isFinite(lon)) return;
    var zNativeMin = Number(mapInfo.zoom_min);
    var zNativeMax = detailNativeZoom();
    if (!isFinite(zNativeMin)) zNativeMin = 8;
    zNativeMin = Math.max(8, Math.min(11, zNativeMin));
    zNativeMax = Math.max(zNativeMin, Math.min(11, zNativeMax));
    var radiusKm =
      Number(radiusEl && radiusEl.value) ||
      Number(mapInfo.radius_km) ||
      75;
    var radiusPx = radarRadiusPx();
    // Continuous zoom: circle edge = radiusKm (same km/px as radar rings).
    var zoom = clampViewZoom(
      zoomForRadarScale(lat, radiusKm, radiusPx),
      VIEW_ZOOM_MIN,
      VIEW_ZOOM_MAX
    );
    var tileTpl =
      baseTile +
      (baseTile.indexOf("?") >= 0 ? "&" : "?") +
      "radius_km=" +
      encodeURIComponent(String(radiusKm));
    var key = [
      portalTheme(),
      lat.toFixed(5),
      lon.toFixed(5),
      zoom.toFixed(3),
      radiusPx.toFixed(1),
      radiusKm,
      VIEW_ZOOM_MIN,
      zNativeMin,
      tileTpl,
    ].join("|");
    basemap.classList.add("lagebild-basemap--tiles");
    if (!state.map) {
      state.map = L.map(basemap, {
        zoomControl: false,
        attributionControl: false,
        dragging: false,
        scrollWheelZoom: false,
        doubleClickZoom: false,
        boxZoom: false,
        keyboard: false,
        tap: false,
        touchZoom: false,
        zoomSnap: 0,
        zoomDelta: 0.25,
      });
      state.tileLayer = makeTileLayer(
        tileTpl,
        VIEW_ZOOM_MIN,
        zNativeMin,
        zNativeMax,
        VIEW_ZOOM_MAX
      );
      state.tileLayer.addTo(state.map);
      state.map.setView([lat, lon], zoom, { animate: false });
      state.mapKey = key;
      state.detailNativeTier = zNativeMax;
      // Redraw after layout / async tile decode so the circle fills.
      setTimeout(function () {
        if (!state.map) return;
        state.map.invalidateSize({ animate: false });
        state.map.setView([lat, lon], zoom, { animate: false });
      }, 50);
      return;
    }
    if (state.mapKey !== key) {
      if (state.tileLayer) {
        state.map.removeLayer(state.tileLayer);
      }
      state.tileLayer = makeTileLayer(
        tileTpl,
        VIEW_ZOOM_MIN,
        zNativeMin,
        zNativeMax,
        VIEW_ZOOM_MAX
      );
      state.tileLayer.addTo(state.map);
      state.map.setMinZoom(VIEW_ZOOM_MIN);
      state.map.setMaxZoom(VIEW_ZOOM_MAX);
      state.map.setView([lat, lon], zoom, { animate: false });
      state.mapKey = key;
      state.detailNativeTier = zNativeMax;
    }
    state.map.invalidateSize({ animate: false });
    // Keep scale matched after resize/radius without waiting for a new poll body.
    state.map.setView([lat, lon], zoom, { animate: false });
  }

  function poll() {
    fetch(queryUrl(), { credentials: "same-origin", cache: "no-store" })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (data) {
        state.payload = data;
        updateStatus(data);
        syncBasemap(data);
      })
      .catch(function () {
        /* keep last frame */
      });
  }

  function resize() {
    if (!canvas || !canvas.parentElement) return;
    var box = canvas.parentElement.getBoundingClientRect();
    var size = Math.max(280, Math.floor(Math.min(box.width, box.height)));
    canvas.width = size;
    canvas.height = size;
    // Recalculate radar-matched Mercator zoom for the new pixel radius.
    if (state.payload) syncBasemap(state.payload);
    else if (state.map) {
      try {
        state.map.invalidateSize({ animate: false });
      } catch (e) {
        /* ignore */
      }
    }
  }

  function schedulePoll() {
    if (state.pollTimer) clearInterval(state.pollTimer);
    state.pollTimer = null;
    if (typeof document !== "undefined" && document.hidden) return;
    poll();
    state.pollTimer = setInterval(poll, 5000);
  }

  function stopAnim() {
    if (state.raf) {
      cancelAnimationFrame(state.raf);
      state.raf = null;
    }
  }

  function startAnim() {
    stopAnim();
    if (typeof document !== "undefined" && document.hidden) return;
    state.raf = requestAnimationFrame(draw);
  }

  function onVisibility() {
    if (typeof document !== "undefined" && document.hidden) {
      stopAnim();
      if (state.pollTimer) {
        clearInterval(state.pollTimer);
        state.pollTimer = null;
      }
    } else {
      schedulePoll();
      startAnim();
    }
  }

  ["input", "change"].forEach(function (ev) {
    [windowEl, mapEl, detailEl, radiusEl, mqttEl].forEach(function (el) {
      if (!el) return;
      el.addEventListener(ev, function () {
        updateLabels();
        savePrefs();
        if (el === windowEl || el === mqttEl) {
          state.blips = {};
          schedulePoll();
          return;
        }
        if (el === mapEl) {
          return;
        }
        if (el === detailEl) {
          applyDetailVisuals();
          scheduleDetailNativeZoom();
          schedulePollDebounced();
          return;
        }
        if (el === radiusEl && state.payload) {
          syncBasemap(state.payload);
          schedulePoll();
        }
      });
    });
  });

  window.addEventListener("resize", resize);
  document.addEventListener("visibilitychange", onVisibility);
  document.addEventListener("hb-themechange", function () {
    if (state.payload) syncBasemap(state.payload);
  });
  if (typeof MutationObserver !== "undefined") {
    try {
      new MutationObserver(function () {
        if (state.payload) syncBasemap(state.payload);
      }).observe(document.documentElement, {
        attributes: true,
        attributeFilter: ["data-bs-theme"],
      });
    } catch (e) {
      /* ignore */
    }
  }
  applyPrefs(readPrefs());
  updateLabels();
  applyDetailVisuals();
  state.detailNativeTier = detailNativeZoom();
  resize();
  schedulePoll();
  startAnim();

  // Test hooks
  window.__lagebild = {
    windowSeconds: windowSeconds,
    windowMinutes: windowMinutes,
    detailNativeZoom: detailNativeZoom,
    applyDetailVisuals: applyDetailVisuals,
    project: project,
    queryUrl: queryUrl,
    sweepCrossed: sweepCrossed,
    zoomForRadarScale: zoomForRadarScale,
    radarRadiusPx: radarRadiusPx,
    getState: function () {
      return state;
    },
  };
})();
