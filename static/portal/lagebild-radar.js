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
  // 0 ist ein gültiger Wert — nie `Number(x) || default` (0 wäre falsy → Default).
  function detailValue() {
    if (!detailEl) return 100;
    var d = Number(detailEl.value);
    if (!isFinite(d)) return 100;
    return Math.max(0, Math.min(100, d));
  }
  var radiusEl = document.getElementById("lagebild-radius");
  var radiusLabel = document.getElementById("lagebild-radius-label");
  var mqttEl = document.getElementById("lagebild-mqtt");

  var attrEl = document.getElementById("lagebild-attribution");
  var tooltipEl = document.getElementById("lagebild-tooltip");
  var sideCanvas = document.getElementById("lagebild-side-canvas");
  var sideStatusEl = document.getElementById("lagebild-side-status");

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
    tileGen: 0,
    pendingOldLayers: [],
    glMap: null,
    glStyleUrl: "",
    engine: "",
    glStyleOk: false,
    vectorFailedAt: 0,
    glTileErrors: 0,
    /** Hit targets of the last frame for tooltips: {x,y,r,kind,data} */
    hits: [],
    clusterCache: { key: "", collapsed: [], skip: {} },
  };

  var PREFS_KEY = "hessenbot-lagebild-prefs";

  var geo = typeof LagebildGeo !== "undefined" ? LagebildGeo : null;
  var mapLife = typeof LagebildMapLife !== "undefined" ? LagebildMapLife : null;
  var vectorLayers =
    typeof LagebildVectorLayers !== "undefined" ? LagebildVectorLayers : null;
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

  /** Erst sichtbar nach Sweep-Überfahrt; Alpha fällt bis Fensterende auf 0. */
  function visibilityFor(kind, id, heard, angle, age, windowS, opts) {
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
    if (opts && opts.spanMul) span *= opts.spanMul;
    var alpha = 1 - age / span;
    if (alpha < 0) alpha = 0;
    if (alpha > 1) alpha = 1;
    var pow = opts && opts.steep ? 1.45 : 0.85;
    alpha = Math.pow(alpha, pow);
    if (opts && opts.floor && alpha > 0) alpha = Math.max(opts.floor, alpha);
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

  function nakColor() {
    return "#ff5c5c";
  }

  // Stabiler Pseudo-Winkel pro Node-ID (Rand-Radar ohne Position).
  function hashAngle(id) {
    var h = 2166136261;
    var s = String(id);
    for (var i = 0; i < s.length; i++) {
      h ^= s.charCodeAt(i);
      h = (h * 16777619) >>> 0;
    }
    return (h % 3600) / 3600 * Math.PI * 2;
  }

  function kmDist(aLat, aLon, bLat, bLon) {
    var kx = Math.cos((((aLat + bLat) / 2) * Math.PI) / 180) * 111.32;
    var dx = (bLon - aLon) * kx;
    var dy = (bLat - aLat) * 110.57;
    return Math.sqrt(dx * dx + dy * dy);
  }

  // Cluster-Beschriftung: Landschaften / Regionen / Kreisnamen — bewusst KEINE Städte.
  var REGIONS = [
    ["Rhein-Main", 50.1, 8.68],
    ["Main-Taunus", 50.09, 8.45],
    ["Rheingau", 50.02, 8.02],
    ["Untertaunus", 50.19, 8.15],
    ["Hochtaunus", 50.24, 8.52],
    ["Usinger Land", 50.35, 8.5],
    ["Goldener Grund", 50.33, 8.22],
    ["Lahntal", 50.47, 8.25],
    ["Westerwald", 50.62, 8.12],
    ["Lahn-Dill", 50.62, 8.38],
    ["Hinterland", 50.85, 8.5],
    ["Mittelhessen", 50.58, 8.68],
    ["Lahnberge", 50.8, 8.82],
    ["Burgwald", 50.97, 8.8],
    ["Wetterau", 50.36, 8.82],
    ["Vogelsberg", 50.52, 9.23],
    ["Kinzigtal", 50.27, 9.35],
    ["Spessart", 50.08, 9.38],
    ["Untermain", 50.06, 8.98],
    ["Ried", 49.83, 8.45],
    ["Bergstraße", 49.68, 8.63],
    ["Vorderer Odenwald", 49.8, 8.82],
    ["Odenwald", 49.62, 8.98],
    ["Osthessen", 50.58, 9.68],
    ["Rhön", 50.5, 9.93],
    ["Knüll", 50.92, 9.43],
    ["Schwalm", 50.9, 9.2],
    ["Schwalm-Eder", 51.07, 9.35],
    ["Waldhessen", 50.88, 9.72],
    ["Seulingswald", 50.9, 9.9],
    ["Kellerwald", 51.07, 9.03],
    ["Waldecker Land", 51.28, 8.92],
    ["Upland", 51.3, 8.63],
    ["Habichtswald", 51.32, 9.37],
    ["Nordhessen", 51.31, 9.5],
    ["Reinhardswald", 51.52, 9.5],
    ["Kaufunger Wald", 51.3, 9.75],
    ["Meißner", 51.22, 9.86],
    ["Werratal", 51.19, 10.06],
    ["Ringgau", 51.07, 10.07],
    // Nachbarregionen (grenznah)
    ["Rheinhessen", 49.88, 8.15],
    ["Kurpfalz", 49.45, 8.55],
    ["Mittelrhein", 50.2, 7.65],
    ["Siegerland", 50.87, 8.02],
    ["Wittgenstein", 51.05, 8.4],
    ["Sauerland", 51.2, 8.4],
    ["Eichsfeld", 51.38, 10.17],
    ["Südniedersachsen", 51.53, 9.93],
  ];
  var REGION_MAX_KM = 45;
  var CLUSTER_MIN_SIZE = 3;
  var COMPASS = ["N", "NO", "O", "SO", "S", "SW", "W", "NW"];

  // Himmelsrichtung von A nach B (8 Sektoren, deutsch abgekürzt).
  function compassDir(aLat, aLon, bLat, bLon) {
    var kx = Math.cos((((aLat + bLat) / 2) * Math.PI) / 180);
    var ang = (Math.atan2((bLon - aLon) * kx, bLat - aLat) * 180) / Math.PI;
    return COMPASS[Math.round(((ang + 360) % 360) / 45) % 8];
  }

  function regionFor(lat, lon) {
    var best = null;
    var bestKm = 1e9;
    for (var i = 0; i < REGIONS.length; i++) {
      var d = kmDist(lat, lon, REGIONS[i][1], REGIONS[i][2]);
      if (d < bestKm) {
        bestKm = d;
        best = REGIONS[i];
      }
    }
    return bestKm <= REGION_MAX_KM ? best : null;
  }

  // Zielzahl sichtbarer Einzel-Blips: mehr Detail → mehr Einzelnodes (20…80).
  function clusterBudget() {
    return Math.round(20 + detailValue() * 0.6);
  }

  // Dynamisches Clustering nach Node-Anzahl:
  //  - unter dem Budget: keine Cluster, jede Node einzeln
  //  - darüber: Distanz-Cluster, deren Zellgröße mit der Überlast wächst;
  //    eingeklappt wird ab einer Mindestgröße, die mit der Überlast sinkt.
  // Weniger Nodes (kürzeres Fenster, kleinerer Radius) → Cluster lösen sich auf.
  function computeClusters(payload, radiusKm, center) {
    var nodes = payload.nodes || [];
    var budget = clusterBudget();
    var key = String(payload.ts || 0) + "|" + radiusKm + "|" + budget;
    if (state.clusterCache.key === key) return state.clusterCache;
    var empty = { key: key, collapsed: [], skip: {} };
    if (nodes.length <= budget) {
      state.clusterCache = empty;
      return empty;
    }
    var overload = nodes.length / Math.max(1, budget);
    var cellKm = (radiusKm / 10) * Math.max(1, Math.min(3, Math.sqrt(overload)));
    var clusters = [];
    var i, j;
    for (i = 0; i < nodes.length; i++) {
      var n = nodes[i];
      if (n.lat == null || n.lon == null) continue;
      var hit = null;
      for (j = 0; j < clusters.length; j++) {
        if (kmDist(n.lat, n.lon, clusters[j].lat, clusters[j].lon) <= cellKm) {
          hit = clusters[j];
          break;
        }
      }
      if (!hit) {
        hit = { lat: n.lat, lon: n.lon, sumLat: 0, sumLon: 0, members: [], latest: null };
        clusters.push(hit);
      }
      hit.members.push(n);
      hit.sumLat += n.lat;
      hit.sumLon += n.lon;
      hit.lat = hit.sumLat / hit.members.length;
      hit.lon = hit.sumLon / hit.members.length;
      if (!hit.latest || (n.last_heard || 0) > (hit.latest.last_heard || 0)) {
        hit.latest = n;
      }
    }
    // Mindestgröße sinkt mit der Überlast: knapp über Budget klappen nur
    // große Ballungen ein (≥12), bei starker Überlast schon Dreiergruppen.
    var minSize = Math.max(
      CLUSTER_MIN_SIZE,
      Math.min(12, Math.round(12 / overload))
    );
    clusters.sort(function (a, b) {
      return b.members.length - a.members.length;
    });
    var collapsed = [];
    var skip = {};
    var usedNames = {};
    for (i = 0; i < clusters.length; i++) {
      var c = clusters[i];
      if (c.members.length < minSize) break;
      var region = regionFor(c.lat, c.lon);
      var name;
      if (region) {
        name = region[0];
        if (usedNames[name]) {
          // Gleiche Region mehrfach → Himmelsrichtung relativ zum Regionskern
          name = region[0] + " " + compassDir(region[1], region[2], c.lat, c.lon);
        }
      } else if (center) {
        name = "Sektor " + compassDir(center.lat, center.lon, c.lat, c.lon);
      } else {
        name = "Cluster";
      }
      usedNames[name] = 1;
      collapsed.push({
        lat: c.lat,
        lon: c.lon,
        count: c.members.length,
        name: name,
        latest: c.latest,
      });
      for (j = 0; j < c.members.length; j++) {
        // Der zuletzt gehörte Node bleibt als Einzel-Blip neben dem Kringel.
        if (c.latest && c.members[j].id === c.latest.id) continue;
        skip[c.members[j].id] = 1;
      }
    }
    state.clusterCache = { key: key, collapsed: collapsed, skip: skip };
    return state.clusterCache;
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
    if (geo) return geo.detailNativeZoomTier(detailValue());
    var d = detailValue();
    return d < 35 ? 9 : d < 70 ? 10 : 11;
  }

  function applyDetailVisuals() {
    if (!basemap) return;
    // Raster sharpness class follows the detail slider; vector visibility = CRT groups.
    basemap.classList.remove(
      "lagebild-basemap--detail-0",
      "lagebild-basemap--detail-1",
      "lagebild-basemap--detail-2"
    );
    var d = detailValue();
    var tier = geo ? geo.detailVisualTier(d) : d < 35 ? 0 : d < 70 ? 1 : 2;
    basemap.classList.add("lagebild-basemap--detail-" + tier);
    applyVectorCrtVisibility();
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
          detail: detailValue(),
          // 0 % Karte ist gültig — kein `|| 45` (sonst springt 0 beim Reload auf 45)
          map_opacity: mapEl && isFinite(Number(mapEl.value)) ? Number(mapEl.value) : 45,
          mqtt: mqttEl && mqttEl.checked ? "1" : "0",
        })
      );
    } catch (e) {
      /* ignore */
    }
  }

  function applyMapBrightness() {
    if (!basemap) return;
    var pct = mapEl ? Number(mapEl.value) : Number(basemap.getAttribute("data-opacity") || 0.45) * 100;
    if (!isFinite(pct)) pct = 45;
    pct = Math.max(0, Math.min(100, pct));
    var b = pct / 100;
    // Client MapToPhosphor scales RGB by brightness; over black radar this matches filter.
    basemap.style.opacity = "1";
    basemap.style.filter = "brightness(" + b + ")";
    basemap.setAttribute("data-opacity", String(b));
  }

  function updateLabels() {
    if (windowLabel && windowEl) {
      windowLabel.textContent = "Anzeige " + windowMinutes() + " min";
    }
    if (mapLabel && mapEl) mapLabel.textContent = "Karte " + mapEl.value + " %";
    if (detailLabel && detailEl) detailLabel.textContent = "Detail " + detailValue() + " %";
    if (radiusLabel && radiusEl) radiusLabel.textContent = "Radius " + radiusEl.value + " km";
    applyMapBrightness();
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

  function strokeColor(viaMqtt) {
    return viaMqtt ? mqttColor() : hfColor();
  }

  function drawArrow(ctx, x1, y1, x2, y2, size) {
    var ang = Math.atan2(y2 - y1, x2 - x1);
    var s = size || 7;
    ctx.beginPath();
    ctx.moveTo(x2, y2);
    ctx.lineTo(x2 - s * Math.cos(ang - 0.45), y2 - s * Math.sin(ang - 0.45));
    ctx.moveTo(x2, y2);
    ctx.lineTo(x2 - s * Math.cos(ang + 0.45), y2 - s * Math.sin(ang + 0.45));
    ctx.stroke();
  }

  function polylinePts(list, center, radiusKm, cx, cy, r) {
    if (!list || !list.length) return [];
    var pts = [];
    for (var i = 0; i < list.length; i++) {
      var h = list[i];
      if (!h || h.lat == null || h.lon == null) continue;
      var p = project(h.lat, h.lon, center, radiusKm, cx, cy, r);
      p.id = h.id;
      if (h.edge_via) p.edge_via = h.edge_via;
      pts.push(p);
    }
    return pts;
  }

  function strokePolyline(ctx, pts) {
    if (pts.length < 2) return;
    ctx.beginPath();
    ctx.moveTo(pts[0].x, pts[0].y);
    for (var i = 1; i < pts.length; i++) ctx.lineTo(pts[i].x, pts[i].y);
    ctx.stroke();
  }

  function drawPulse(ctx, x, y, alpha, color) {
    ctx.beginPath();
    ctx.arc(x, y, 6, 0, Math.PI * 2);
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.2;
    ctx.globalAlpha = Math.min(1, alpha * 0.85);
    ctx.setLineDash([]);
    ctx.stroke();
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
    var detailPct = detailValue();
    var showLabels = detailPct >= 35;
    var activeKeys = {};

    var events = payload.events || [];
    var nodes = payload.nodes || [];
    var nodeById = {};
    nodes.forEach(function (n) {
      if (n && n.id != null) nodeById[n.id] = n;
    });
    function addStation(id, lat, lon, viaMqtt, heard, shortName) {
      if (id == null || lat == null || lon == null) return;
      if (payload.center && id === payload.center.node_id) return;
      if (!nodeById[id]) {
        nodeById[id] = {
          id: id,
          lat: lat,
          lon: lon,
          via_mqtt: viaMqtt || 0,
          last_heard: heard,
          short_name: shortName || "",
          is_router: false,
        };
        nodes.push(nodeById[id]);
      }
    }
    events.forEach(function (ev) {
      addStation(ev.from_id, ev.from_lat, ev.from_lon, ev.via_mqtt, ev.ts);
      addStation(ev.to_id, ev.to_lat, ev.to_lon, ev.via_mqtt, ev.ts);
      (ev.route || []).concat(ev.route_back || []).forEach(function (h) {
        if (h && h.id != null) addStation(h.id, h.lat, h.lon, ev.via_mqtt, ev.ts);
      });
    });

    var chordMax = {};
    var trMax = {};
    events.forEach(function (ev) {
      var lclass = ev.line_class || (ev.port === "TRACEROUTE" ? "tr" : "heard");
      var heard = ev.ts || 0;
      var age = Math.max(0, now - heard);
      var visOpts = {};
      if (lclass === "tr" && ev.tr_scope === "overheard") visOpts = { spanMul: 0.45, steep: true };
      else if (ev.direct_rf && !ev.via_mqtt) visOpts = { floor: 0.15 };
      var ax = ev.from_lat != null ? project(ev.from_lat, ev.from_lon, center, radiusKm, cx, cy, r) : { x: cx, y: cy };
      var ang = screenAngle(ax.x, ax.y, cx, cy);
      var visId = (ev.from_id || 0) + "-" + heard + "-" + (ev.port || "") + "-" + lclass;
      activeKeys[blipKey("ev", visId, heard)] = true;
      var vis = visibilityFor("ev", visId, heard, ang, age, windowS, visOpts);
      if (!vis.show) return;
      var color = strokeColor(ev.via_mqtt);
      ctx.lineJoin = "round";
      ctx.lineCap = "round";

      if (lclass === "heard") {
        drawPulse(ctx, ax.x, ax.y, vis.alpha, color);
        ctx.globalAlpha = 1;
        return;
      }

      if (lclass === "directed") {
        var peerLat = ev.dir === "out" ? ev.to_lat : ev.from_lat;
        var peerLon = ev.dir === "out" ? ev.to_lon : ev.from_lon;
        if (peerLat == null || peerLon == null) {
          if (ev.from_id && payload.center && ev.from_id === payload.center.node_id) {
            peerLat = ev.to_lat;
            peerLon = ev.to_lon;
          } else {
            peerLat = ev.from_lat;
            peerLon = ev.from_lon;
          }
        }
        if (peerLat == null || peerLon == null) return;
        var pPeer = project(peerLat, peerLon, center, radiusKm, cx, cy, r);
        var aBot = { x: cx, y: cy };
        var fromPt = ev.dir === "out" ? aBot : pPeer;
        var toPt = ev.dir === "out" ? pPeer : aBot;
        var ck = "d:" + Math.min(ev.from_id || 0, ev.to_id || 0) + "-" + Math.max(ev.from_id || 0, ev.to_id || 0);
        if (chordMax[ck] != null && chordMax[ck] >= vis.alpha) return;
        chordMax[ck] = vis.alpha;
        // Zustellstatus (mesh-ACK) färbt ausgehende Linien: bestätigt / NAK.
        var ack = ev.ack_state || null;
        var lineColor = color;
        var lineDash = [];
        var glow = ev.direct_rf && !ev.via_mqtt;
        if (ack === "delivered") {
          lineColor = hfColor();
          glow = true;
        } else if (ack === "failed" || ack === "pki") {
          lineColor = nakColor();
          lineDash = [5, 4];
          glow = false;
        }
        ctx.globalAlpha = vis.alpha;
        ctx.strokeStyle = lineColor;
        ctx.setLineDash(lineDash);
        ctx.lineWidth = glow ? 2.4 : 1.4;
        ctx.shadowBlur = glow ? 6 : 0;
        ctx.shadowColor = glow ? lineColor : "transparent";
        ctx.beginPath();
        ctx.moveTo(fromPt.x, fromPt.y);
        ctx.lineTo(toPt.x, toPt.y);
        ctx.stroke();
        ctx.shadowBlur = 0;
        ctx.setLineDash([]);
        drawArrow(ctx, fromPt.x, fromPt.y, toPt.x, toPt.y, glow ? 9 : 7);
        ctx.globalAlpha = 1;
        return;
      }

      if (lclass === "tr") {
        var overheard = ev.tr_scope === "overheard";
        var fwd = polylinePts(ev.route, center, radiusKm, cx, cy, r);
        var back = polylinePts(ev.route_back, center, radiusKm, cx, cy, r);
        var edgeKey = function (pts) {
          var keys = [];
          var i;
          for (i = 1; i < pts.length; i++) {
            var a = pts[i - 1].id;
            var b = pts[i].id;
            if (a == null || b == null || a === b) continue;
            keys.push(a < b ? a + "-" + b : b + "-" + a);
          }
          keys.sort();
          return keys.join("|");
        };
        var pk =
          "tr:" +
          (overheard ? "oh:" : "bot:") +
          (edgeKey(fwd) ||
            fwd
              .map(function (p) {
                return p.id;
              })
              .join(">"));
        if (trMax[pk] != null && trMax[pk] >= vis.alpha) return;
        trMax[pk] = vis.alpha;
        var trAlpha = vis.alpha * (overheard ? 0.55 : 1);
        var trWidth = overheard ? 0.9 : 1.8;
        var arrowSz = overheard ? 5 : 7;
        function edgeColor(via) {
          if (via === "mqtt") return mqttColor();
          return hfColor();
        }
        function strokeTrSeg(a, b, via, dash) {
          ctx.globalAlpha = trAlpha;
          ctx.strokeStyle = edgeColor(via);
          ctx.setLineDash(dash);
          ctx.lineWidth = trWidth;
          ctx.shadowBlur = 0;
          ctx.beginPath();
          ctx.moveTo(a.x, a.y);
          ctx.lineTo(b.x, b.y);
          ctx.stroke();
          ctx.setLineDash([]);
          drawArrow(ctx, a.x, a.y, b.x, b.y, arrowSz);
        }
        var si;
        for (si = 1; si < fwd.length; si++) {
          var viaFwd =
            (ev.route && ev.route[si] && ev.route[si].edge_via) ||
            (fwd[si] && fwd[si].edge_via) ||
            "rf";
          strokeTrSeg(fwd[si - 1], fwd[si], viaFwd, [6, 4]);
        }
        var hi;
        for (hi = 0; hi < fwd.length; hi++) {
          if (payload.center && fwd[hi].id === payload.center.node_id) continue;
          var hopVia =
            (ev.route && ev.route[hi] && ev.route[hi].edge_via) ||
            (hi > 0 && ev.route && ev.route[hi] && ev.route[hi].edge_via);
          var prevVia =
            hi > 0 && ev.route && ev.route[hi] ? ev.route[hi].edge_via : null;
          var markMqtt = prevVia === "mqtt";
          if (!markMqtt && hi + 1 < (ev.route || []).length) {
            var nextVia = ev.route[hi + 1] && ev.route[hi + 1].edge_via;
            markMqtt = nextVia === "mqtt";
          }
          ctx.beginPath();
          ctx.arc(fwd[hi].x, fwd[hi].y, overheard ? 2.2 : 3.2, 0, Math.PI * 2);
          ctx.fillStyle = markMqtt ? mqttColor() : hfColor();
          ctx.globalAlpha = trAlpha;
          ctx.fill();
        }
        var fwdPairs = {};
        for (si = 1; si < fwd.length; si++) {
          var fa = fwd[si - 1].id;
          var fb = fwd[si].id;
          if (fa == null || fb == null || fa === fb) continue;
          fwdPairs[fa < fb ? fa + "-" + fb : fb + "-" + fa] = 1;
        }
        for (si = 1; si < back.length; si++) {
          var ba = back[si - 1].id;
          var bb = back[si].id;
          if (ba == null || bb == null || ba === bb) continue;
          var bk = ba < bb ? ba + "-" + bb : bb + "-" + ba;
          if (fwdPairs[bk]) continue;
          var viaBack =
            (ev.route_back && ev.route_back[si] && ev.route_back[si].edge_via) || "rf";
          var dx = back[si].x - back[si - 1].x;
          var dy = back[si].y - back[si - 1].y;
          var len = Math.hypot(dx, dy) || 1;
          var ox = (-dy / len) * 5;
          var oy = (dx / len) * 5;
          strokeTrSeg(
            { x: back[si - 1].x + ox, y: back[si - 1].y + oy },
            { x: back[si].x + ox, y: back[si].y + oy },
            viaBack,
            [3, 5]
          );
        }
        ctx.setLineDash([]);
        ctx.globalAlpha = 1;
      }
    });

    // Viele Nodes (z. B. lange Decay-Zeit) → dichte Gebiete zu benannten
    // Regionen-Kringeln zusammenfassen; die Schwelle hängt am Detail-Regler.
    var clusterInfo = computeClusters(payload, radiusKm, center);
    var hits = [];

    nodes.forEach(function (n) {
      if (clusterInfo.skip[n.id]) return;
      var p = project(n.lat, n.lon, center, radiusKm, cx, cy, r);
      var heard = n.last_heard || now;
      var age = Math.max(0, now - heard);
      var ang = screenAngle(p.x, p.y, cx, cy);
      var id = n.id != null ? n.id : n.short_name || "?";
      activeKeys[blipKey("node", id, heard)] = true;
      var vis = visibilityFor("node", id, heard, ang, age, windowS);
      if (!vis.show) return;
      var color = n.via_mqtt ? mqttColor() : hfColor();
      var dual = !!(n.rf && n.mqtt);
      var marker = n.is_router ? 6 : 3.5;
      ctx.globalAlpha = vis.alpha;
      if (n.is_router) {
        drawDiamond(ctx, p.x, p.y, marker, hfColor());
        if (dual) {
          // MQTT-Halbring um den Router-Diamanten
          ctx.beginPath();
          ctx.arc(p.x, p.y, marker + 2.5, -Math.PI / 2, Math.PI / 2);
          ctx.strokeStyle = mqttColor();
          ctx.lineWidth = 1.6;
          ctx.stroke();
        }
        if (showLabels) drawShortName(ctx, p.x, p.y, n.short_name, hfColor(), marker);
      } else if (dual) {
        // Funk + MQTT im Fenster: zweifarbiger Marker (links HF, rechts MQTT)
        ctx.beginPath();
        ctx.arc(p.x, p.y, marker, Math.PI / 2, (3 * Math.PI) / 2);
        ctx.fillStyle = hfColor();
        ctx.fill();
        ctx.beginPath();
        ctx.arc(p.x, p.y, marker, -Math.PI / 2, Math.PI / 2);
        ctx.fillStyle = mqttColor();
        ctx.fill();
        if (showLabels) drawShortName(ctx, p.x, p.y, n.short_name, hfColor(), marker);
      } else {
        ctx.beginPath();
        ctx.arc(p.x, p.y, marker, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.fill();
        if (showLabels) drawShortName(ctx, p.x, p.y, n.short_name, color, marker);
      }
      ctx.globalAlpha = 1;
      hits.push({ x: p.x, y: p.y, r: marker + 6, kind: "node", data: n });
    });

    clusterInfo.collapsed.forEach(function (c) {
      var p = project(c.lat, c.lon, center, radiusKm, cx, cy, r);
      var cr = 10 + 3 * Math.sqrt(c.count);
      ctx.beginPath();
      ctx.arc(p.x, p.y, cr, 0, Math.PI * 2);
      ctx.setLineDash([4, 3]);
      ctx.strokeStyle = hfColor();
      ctx.lineWidth = 1.4;
      ctx.globalAlpha = 0.9;
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = "rgba(32, 201, 151, 0.08)";
      ctx.fill();
      ctx.globalAlpha = 1;
      ctx.fillStyle = hfColor();
      ctx.font = "bold 11px sans-serif";
      ctx.textAlign = "center";
      ctx.fillText(c.name + " · " + c.count, p.x, p.y - cr - 4);
      ctx.textAlign = "start";
      hits.push({ x: p.x, y: p.y, r: cr + 4, kind: "cluster", data: c });
    });

    state.hits = hits;
    pruneBlips(activeKeys);
    drawSide(payload, now, windowS);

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

  // Rand-Radar: gehörte Nodes ohne Position. Stabiler Winkel per ID-Hash,
  // Abstand zur Mitte wächst mit dem Alter (frisch = innen).
  function drawSide(payload, now, windowS) {
    if (!sideCanvas) return;
    var ctx = sideCanvas.getContext("2d");
    var w = sideCanvas.width;
    var h = sideCanvas.height;
    var cx = w / 2;
    var cy = h / 2;
    var r = Math.min(w, h) * 0.46;
    ctx.clearRect(0, 0, w, h);
    ctx.strokeStyle = "rgba(32, 201, 151, 0.28)";
    ctx.lineWidth = 1;
    [0.33, 0.66, 1].forEach(function (f) {
      ctx.beginPath();
      ctx.arc(cx, cy, r * f, 0, Math.PI * 2);
      ctx.stroke();
    });
    ctx.beginPath();
    ctx.moveTo(cx - r, cy);
    ctx.lineTo(cx + r, cy);
    ctx.moveTo(cx, cy - r);
    ctx.lineTo(cx, cy + r);
    ctx.stroke();
    var list = (payload && payload.nodes_unpositioned) || [];
    list.forEach(function (n) {
      var heard = n.last_heard || now;
      var age = Math.max(0, now - heard);
      var frac = Math.min(1, age / Math.max(1, windowS));
      var alpha = Math.max(0.2, 1 - frac * 0.8);
      var ang = hashAngle(n.id);
      var rr = r * (0.18 + frac * 0.75);
      var x = cx + Math.cos(ang) * rr;
      var y = cy + Math.sin(ang) * rr;
      var color = n.rf && n.mqtt ? hfColor() : n.via_mqtt ? mqttColor() : hfColor();
      ctx.globalAlpha = alpha;
      if (n.is_router) {
        drawDiamond(ctx, x, y, 4.5, color);
      } else {
        ctx.beginPath();
        ctx.arc(x, y, 3, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.fill();
      }
      if (n.rf && n.mqtt) {
        ctx.beginPath();
        ctx.arc(x, y, 5, -Math.PI / 2, Math.PI / 2);
        ctx.strokeStyle = mqttColor();
        ctx.lineWidth = 1.3;
        ctx.stroke();
      }
      drawShortName(ctx, x, y, n.short_name, color, 3);
      ctx.globalAlpha = 1;
    });
    if (sideStatusEl) {
      sideStatusEl.textContent = list.length
        ? list.length + " Node" + (list.length === 1 ? "" : "s") + " ohne Position im Fenster"
        : "Keine Nodes ohne Position im Fenster";
    }
  }

  function ageText(sec) {
    if (sec < 60) return "<1 min";
    var m = Math.floor(sec / 60);
    if (m < 60) return m + " min";
    var hh = Math.floor(m / 60);
    return hh + " h " + (m % 60) + " min";
  }

  function hexId(id) {
    try {
      return "!" + (Number(id) >>> 0).toString(16);
    } catch (e) {
      return String(id);
    }
  }

  function hideTooltip() {
    if (tooltipEl) tooltipEl.hidden = true;
  }

  function onCanvasMove(evt) {
    if (!tooltipEl || !canvas) return;
    var rect = canvas.getBoundingClientRect();
    var sx = canvas.width / rect.width;
    var sy = canvas.height / rect.height;
    var px = (evt.clientX - rect.left) * sx;
    var py = (evt.clientY - rect.top) * sy;
    var best = null;
    var bestD = 1e9;
    (state.hits || []).forEach(function (hit) {
      var d = Math.hypot(hit.x - px, hit.y - py);
      if (d <= Math.max(hit.r, 10) * sx && d < bestD) {
        bestD = d;
        best = hit;
      }
    });
    if (!best) {
      hideTooltip();
      return;
    }
    var now = Date.now() / 1000;
    var html = "";
    if (best.kind === "cluster") {
      var c = best.data;
      html =
        '<span class="lb-tt-title">' + escapeHtml(c.name) + "</span><br>" +
        c.count + " Nodes im Cluster<br>" +
        "Zuletzt: " + escapeHtml((c.latest && c.latest.short_name) || hexId(c.latest && c.latest.id));
    } else {
      var n = best.data;
      var via = n.rf && n.mqtt
        ? 'Funk + <span class="lb-tt-mqtt">MQTT</span>'
        : n.via_mqtt
          ? '<span class="lb-tt-mqtt">MQTT</span>'
          : "Funk";
      html =
        '<span class="lb-tt-title">' +
        escapeHtml(n.short_name || hexId(n.id)) +
        "</span> " + hexId(n.id) + "<br>" +
        (n.is_router ? "Router · " : "") + via + "<br>" +
        "Gehört vor " + ageText(Math.max(0, now - (n.last_heard || now))) +
        (n.dist_km != null ? " · " + n.dist_km + " km" : "");
    }
    tooltipEl.innerHTML = html;
    tooltipEl.hidden = false;
    var wrap = canvas.parentElement;
    var wrect = wrap.getBoundingClientRect();
    var tx = evt.clientX - wrect.left + 14;
    var ty = evt.clientY - wrect.top + 10;
    tooltipEl.style.left = Math.min(tx, wrect.width - tooltipEl.offsetWidth - 8) + "px";
    tooltipEl.style.top = Math.min(ty, wrect.height - tooltipEl.offsetHeight - 8) + "px";
  }

  function escapeHtml(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (ch) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
    });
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
    q.set("detail", String(detailValue()));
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

  function mapTileTpl(baseTile) {
    return mapLife ? mapLife.tileTemplate(baseTile) : String(baseTile || "");
  }

  function mapIdentity(theme, lat, lon, tileTpl) {
    if (mapLife) {
      return mapLife.identityKey({
        theme: theme,
        lat: lat,
        lon: lon,
        tileTpl: tileTpl,
      });
    }
    return [theme, Number(lat).toFixed(5), Number(lon).toFixed(5), tileTpl].join("|");
  }

  function dropTileLayer(layer) {
    if (!layer || !state.map) return;
    try {
      state.map.removeLayer(layer);
    } catch (e) {
      /* ignore */
    }
  }

  function pruneOtherTileLayers() {
    if (!state.map || !state.tileLayer) return;
    if (typeof state.map.eachLayer !== "function") return;
    state.map.eachLayer(function (lyr) {
      if (lyr && lyr !== state.tileLayer && lyr._url != null) {
        dropTileLayer(lyr);
      }
    });
  }

  function vectorStyleUrl(mapInfo) {
    if (!mapInfo) return "";
    if (portalTheme() === "dark") {
      return mapInfo.vector_style_dark || mapInfo.vector_style_light || "";
    }
    return mapInfo.vector_style_light || mapInfo.vector_style_dark || "";
  }

  function vectorSupported() {
    if (typeof maplibregl === "undefined") return false;
    if (typeof maplibregl.supported === "function") {
      try {
        return !!maplibregl.supported();
      } catch (e) {
        return false;
      }
    }
    return true;
  }

  /** Apply CRT layer visibility (buildings/POI/dense labels stay none). */
  function applyVectorCrtVisibility() {
    if (!state.glMap || typeof state.glMap.getStyle !== "function") return;
    if (vectorLayers && typeof state.glMap.isStyleLoaded === "function" && !state.glMap.isStyleLoaded()) {
      return;
    }
    var style = state.glMap.getStyle();
    var layers = (style && style.layers) || [];
    var i;
    for (i = 0; i < layers.length; i++) {
      var ly = layers[i];
      var vis = vectorLayers ? vectorLayers.visibilityFor(ly) : "visible";
      try {
        state.glMap.setLayoutProperty(ly.id, "visibility", vis);
      } catch (e2) {
        /* ignore */
      }
    }
  }

  /** @deprecated Alias — Detail-Stufen entfernt. */
  function applyVectorDetail() {
    applyVectorCrtVisibility();
  }

  function dropGlMap() {
    if (state.glMap && typeof state.glMap.remove === "function") {
      try {
        state.glMap.remove();
      } catch (e0) {
        /* ignore */
      }
    }
    state.glMap = null;
    state.glStyleUrl = "";
    state.engine = "";
    state.glStyleOk = false;
    state.glTileErrors = 0;
  }

  function vectorBlocked() {
    return state.vectorFailedAt && Date.now() - state.vectorFailedAt < 60000;
  }

  /** MapLibre workers cannot resolve root-relative tile URLs — make them absolute. */
  function absolutizeResourceUrl(url) {
    if (!url || typeof url !== "string") return url;
    if (
      url.indexOf("http://") === 0 ||
      url.indexOf("https://") === 0 ||
      url.indexOf("blob:") === 0 ||
      url.indexOf("data:") === 0
    ) {
      return url;
    }
    var origin =
      typeof window !== "undefined" && window.location && window.location.origin
        ? window.location.origin
        : "";
    if (!origin || origin === "null") return url;
    if (url.charAt(0) === "/") return origin + url;
    return origin + "/" + url;
  }

  function vectorTransformRequest(url) {
    return { url: absolutizeResourceUrl(url) };
  }

  function onVectorStyleError(force) {
    if (state.glStyleOk && !force) return;
    state.vectorFailedAt = Date.now();
    dropGlMap();
    if (state.payload) syncBasemap(state.payload);
  }

  function vectorErrorMessage(err) {
    if (!err) return "";
    if (typeof err === "string") return err;
    return err.message || err.statusText || String(err);
  }

  /** Zoom/pan/theme cancel — never counts toward raster fallback. */
  function isAbortLike(err, msg) {
    if (err && (err.name === "AbortError" || err.code === 20)) return true;
    return /\babort(ed|ion)?\b/i.test(msg || "");
  }

  function tileHttpStatus(err) {
    if (!err || typeof err !== "object") return 0;
    var s = err.status;
    if (typeof s !== "number" || !isFinite(s)) s = err.statusCode;
    return typeof s === "number" && isFinite(s) ? s : 0;
  }

  function isHardTileHttpStatus(status) {
    return (
      status === 401 ||
      status === 403 ||
      status === 404 ||
      (status >= 500 && status < 600)
    );
  }

  function isTileNetworkFailure(msg) {
    return (
      /Failed to (parse URL|construct 'Request'|fetch)/i.test(msg) ||
      /NetworkError|ERR_NETWORK|net::ERR|ECONN|ETIMEDOUT/i.test(msg) ||
      /Unable to parse the tile/i.test(msg) ||
      /AJAXError/i.test(msg)
    );
  }

  /**
   * After style load: only hard tile failures (HTTP 401/403/404/5xx or
   * network/parse on a request that carries ev.tile). Abort and sprite/glyph
   * errors without a tile must not force raster.
   */
  function isCountableTileError(ev) {
    var err = ev && ev.error;
    var msg = vectorErrorMessage(err);
    if (isAbortLike(err, msg)) return false;
    if (!(ev && ev.tile)) return false;
    var status = tileHttpStatus(err);
    if (status > 0) return isHardTileHttpStatus(status);
    return isTileNetworkFailure(msg);
  }

  function onVectorMapError(ev) {
    var err = ev && ev.error;
    var msg = vectorErrorMessage(err);
    if (isAbortLike(err, msg)) return;
    if (!state.glStyleOk) {
      onVectorStyleError(false);
      return;
    }
    if (!isCountableTileError(ev)) return;
    state.glTileErrors = (state.glTileErrors || 0) + 1;
    if (state.glTileErrors >= 3) {
      onVectorStyleError(true);
    }
  }

  function syncVectorBasemap(data, lat, lon, zoom) {
    var mapInfo = (data && data.map) || {};
    var styleUrl = vectorStyleUrl(mapInfo);
    if (!styleUrl || !vectorSupported() || vectorBlocked()) return false;
    if (state.map && !state.glMap) return false;
    basemap.classList.add("lagebild-basemap--tiles");
    if (!state.glMap) {
      try {
        state.glMap = new maplibregl.Map({
          container: basemap,
          style: styleUrl,
          center: [lon, lat],
          zoom: zoom,
          interactive: false,
          attributionControl: false,
          fadeDuration: 0,
          maxTileCacheSize: 60,
          antialias: false,
          refreshExpiredTiles: false,
          transformRequest: vectorTransformRequest,
        });
      } catch (eCreate) {
        state.vectorFailedAt = Date.now();
        return false;
      }
      state.glStyleUrl = styleUrl;
      state.engine = "maplibre";
      state.glStyleOk = false;
      state.glTileErrors = 0;
      state.glMap.on("load", function () {
        state.glStyleOk = true;
        state.vectorFailedAt = 0;
        state.glTileErrors = 0;
        applyVectorDetail();
      });
      state.glMap.on("style.load", function () {
        state.glStyleOk = true;
        state.glTileErrors = 0;
        applyVectorDetail();
      });
      state.glMap.on("error", onVectorMapError);
      return true;
    }
    try {
      state.glMap.jumpTo({ center: [lon, lat], zoom: zoom });
    } catch (e) {
      /* ignore */
    }
    if (state.glStyleUrl !== styleUrl) {
      state.glStyleUrl = styleUrl;
      try {
        state.glMap.setStyle(styleUrl, { diff: true });
      } catch (e3) {
        /* keep previous style */
      }
    } else {
      applyVectorDetail();
    }
    return true;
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
    if (!basemap) return;
    if (data) state.payload = data;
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
    var hasGl = !!state.glMap;
    var hasLeaflet = !!state.map;
    if (!mapInfo.tile_ready && !mapInfo.vector_ready) {
      if (mapLife ? mapLife.keepMapWhenTilesUnready(hasGl || hasLeaflet) : hasGl || hasLeaflet) {
        return;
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
    if (
      mapInfo.vector_ready &&
      !vectorBlocked() &&
      (hasGl || (!hasLeaflet && vectorSupported()))
    ) {
      if (syncVectorBasemap(data, lat, lon, zoom)) return;
    }
    if (typeof L === "undefined") return;
    if (!baseTile) {
      if (hasGl || hasLeaflet) return;
      return;
    }
    var tileTpl = mapTileTpl(baseTile);
    var key = mapIdentity(portalTheme(), lat, lon, tileTpl);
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
      state.tileGen = mapLife ? mapLife.bumpGen(state.tileGen) : state.tileGen + 1;
      setTimeout(function () {
        if (!state.map) return;
        state.map.invalidateSize({ animate: false });
        state.map.setView([lat, lon], zoom, { animate: false });
      }, 50);
      return;
    }
    if (state.mapKey !== key) {
      var gen = mapLife ? mapLife.bumpGen(state.tileGen) : state.tileGen + 1;
      state.tileGen = gen;
      var oldLayer = state.tileLayer;
      var next = makeTileLayer(
        tileTpl,
        VIEW_ZOOM_MIN,
        zNativeMin,
        zNativeMax,
        VIEW_ZOOM_MAX
      );
      next.addTo(state.map);
      state.tileLayer = next;
      state.mapKey = key;
      state.detailNativeTier = zNativeMax;
      if (mapLife) {
        state.pendingOldLayers = mapLife.appendPending(state.pendingOldLayers, oldLayer);
      } else if (oldLayer) {
        state.pendingOldLayers = (state.pendingOldLayers || []).concat([oldLayer]);
      }
      next.on("load", function () {
        var plan = mapLife
          ? mapLife.retireOnLoad(
              state.pendingOldLayers,
              state.tileLayer,
              gen,
              state.tileGen,
              next
            )
          : null;
        if (plan) {
          state.pendingOldLayers = plan.pending;
          plan.drop.forEach(dropTileLayer);
        } else if (
          !(gen === state.tileGen) &&
          next
        ) {
          dropTileLayer(next);
        }
        pruneOtherTileLayers();
      });
    }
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
    if (state.map) {
      try {
        state.map.invalidateSize({ animate: false });
      } catch (e) {
        /* ignore */
      }
    }
    if (state.glMap && typeof state.glMap.resize === "function") {
      try {
        state.glMap.resize();
      } catch (eGl) {
        /* ignore */
      }
    }
    if (state.payload) syncBasemap(state.payload);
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
        if (el === detailEl) {
          applyDetailVisuals();
          applyDetailNativeZoom();
          schedulePollDebounced();
          return;
        }
        if (el === mapEl) {
          return;
        }
        if (el === radiusEl && state.payload) {
          syncBasemap(state.payload);
          schedulePollDebounced();
        }
      });
    });
  });

  if (canvas) {
    canvas.addEventListener("pointermove", onCanvasMove);
    canvas.addEventListener("pointerleave", hideTooltip);
    canvas.addEventListener("pointerdown", onCanvasMove);
  }

  window.addEventListener("resize", resize);
  window.addEventListener("pagehide", function () {
    dropGlMap();
  });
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
    detailValue: detailValue,
    clusterBudget: clusterBudget,
    computeClusters: computeClusters,
    regionFor: regionFor,
    regionNames: function () {
      return REGIONS.map(function (r) {
        return r[0];
      });
    },
    applyDetailVisuals: applyDetailVisuals,
    project: project,
    queryUrl: queryUrl,
    sweepCrossed: sweepCrossed,
    zoomForRadarScale: zoomForRadarScale,
    radarRadiusPx: radarRadiusPx,
    getState: function () {
      return state;
    },
    mapIdentity: mapIdentity,
    mapTileTpl: mapTileTpl,
    syncBasemap: syncBasemap,
    applyVectorDetail: applyVectorDetail,
    applyVectorCrtVisibility: applyVectorCrtVisibility,
    vectorStyleUrl: vectorStyleUrl,
    absolutizeResourceUrl: absolutizeResourceUrl,
    vectorTransformRequest: vectorTransformRequest,
    isCountableTileError: isCountableTileError,
    isAbortLike: isAbortLike,
  };
})();
