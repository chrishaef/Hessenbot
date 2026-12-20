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
  /** Detail-Regler entfernt — fest volle Detailstufe (früher Slider = 100). */
  function detailValue() {
    return 100;
  }
  var radiusEl = document.getElementById("lagebild-radius");
  var radiusLabel = document.getElementById("lagebild-radius-label");
  var mqttEl = document.getElementById("lagebild-mqtt");
  var centerBotEl = document.getElementById("lagebild-center-bot");

  var attrEl = document.getElementById("lagebild-attribution");
  var tooltipEl = document.getElementById("lagebild-tooltip");
  var unposBody = document.getElementById("lagebild-unpos-body");
  var unposTable = document.getElementById("lagebild-unpos-table");
  var unposEmpty = document.getElementById("lagebild-unpos-empty");
  var unposCount = document.getElementById("lagebild-unpos-count");
  var trBody = document.getElementById("lagebild-tr-body");
  var trTable = document.getElementById("lagebild-tr-table");
  var trEmpty = document.getElementById("lagebild-tr-empty");
  var trCount = document.getElementById("lagebild-tr-count");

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
    pollDebounceTimer: null,
    tileGen: 0,
    pendingOldLayers: [],
    glMap: null,
    glStyleUrl: "",
    engine: "",
    glStyleOk: false,
    vectorFailedAt: 0,
    glTileErrors: 0,
    dpr: 1,
    ui: 1,
    /** Hit targets of the last frame for tooltips: {x,y,r,kind,data} */
    hits: [],
    clusterCache: { key: "", collapsed: [], skip: {} },
  };

  var PREFS_KEY = "hessenbot-lagebild-prefs-v2";

  var geo = typeof LagebildGeo !== "undefined" ? LagebildGeo : null;
  var mapLife = typeof LagebildMapLife !== "undefined" ? LagebildMapLife : null;
  var vectorLayers =
    typeof LagebildVectorLayers !== "undefined" ? LagebildVectorLayers : null;
  var stateBorder = typeof LagebildHessen !== "undefined" ? LagebildHessen : null;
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

  function botColor() {
    return "#ffd23f";
  }

  // Router rot, ROUTER_LATE (Rolle 11) orange.
  function routerColor(n) {
    return n && n.role === 11 ? "#ff9f1c" : "#ff4d4d";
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

  // Zielzahl sichtbarer Einzel-Blips bei festem Detail 100.
  function clusterBudget() {
    return 80;
  }

  // Ab welchem mittleren Node-Abstand (Anteil des Radar-Radius) eine Region als
  // "überlappt" gilt (fester Detail-100-Wert: 5 %).
  function clusterDenseLimit() {
    return 0.05;
  }

  // Dynamisches Clustering nach Node-Anzahl im Radar:
  //  - unter dem Budget: keine Cluster, jede Node einzeln
  //  - darüber: jede Node gehört zur nächstgelegenen Region; eine Region klappt
  //    KOMPLETT zu einem Kringel ein, sobald sie die Mindestgröße erreicht
  //    (sinkt mit der Überlast, 12 → 3). Router und Einzelnodes im Einzugs-
  //    bereich gehören dazu — am Kringel bleibt nur der zuletzt gehörte Node.
  // Weniger Nodes (kürzeres Fenster, kleinerer Radius) → Cluster lösen sich auf.
  function computeClusters(payload, radiusKm, center, uiScale) {
    var all = payload.nodes || [];
    var budget = clusterBudget();
    // Kleiner Scope → Marker relativ größer → früher zusammenfassen/verschmelzen.
    var ui = Math.max(0.5, Math.min(1, uiScale || 1));
    var key =
      String(payload.ts || 0) + "|" + radiusKm + "|" + budget + "|" + all.length +
      "|" + Math.round(ui * 20);
    if (state.clusterCache.key === key) return state.clusterCache;
    var empty = { key: key, collapsed: [], skip: {}, memberOf: {} };
    var botId = (payload.bot && payload.bot.node_id) || 0;
    var nodes = []; // im Fenster gehört, im Scope → zählen gegen das Budget
    var stale = []; // dauerhafte Router, im Fenster nicht gehört → zählen nicht
    var i, j;
    for (i = 0; i < all.length; i++) {
      var a = all[i];
      if (!a || a.lat == null || a.lon == null) continue;
      if (botId && a.id === botId) continue; // der Bot hat seinen Turm
      if (center && kmDist(center.lat, center.lon, a.lat, a.lon) > radiusKm) continue;
      if (a.in_window === false) stale.push(a);
      else nodes.push(a);
    }
    if (nodes.length < CLUSTER_MIN_SIZE) {
      state.clusterCache = empty;
      return empty;
    }
    // Regel 1 (Anzahl): über dem Budget klappen Regionen ab minSize ein.
    var overBudget = nodes.length > budget;
    var overload = nodes.length / Math.max(1, budget);
    var minSize = Math.max(
      CLUSTER_MIN_SIZE,
      Math.min(12, Math.round(12 / overload))
    );
    // Regel 2 (Dichte): liegen die Nodes einer Region auf dem Schirm so eng,
    // dass sich Marker und Labels überdecken, wird sie immer eingeklappt —
    // auch unter dem Budget. Reinzoomen (kleinerer Radius) löst sie wieder auf.
    var denseLimit = clusterDenseLimit() / ui;
    var groups = {};
    var order = [];
    var loose = []; // keiner eingeklappten Region zugeordnet
    for (i = 0; i < nodes.length; i++) {
      var n = nodes[i];
      var region = regionFor(n.lat, n.lon);
      if (!region) {
        loose.push(n);
        continue;
      }
      var g = groups[region[0]];
      if (!g) {
        g = { name: region[0], sumLat: 0, sumLon: 0, members: [] };
        groups[region[0]] = g;
        order.push(g);
      }
      g.members.push(n);
      g.sumLat += n.lat;
      g.sumLon += n.lon;
    }
    order.sort(function (x, y) {
      return y.members.length - x.members.length;
    });
    var collapsed = [];
    function nearestCluster(lat, lon) {
      var best = null;
      var bestKm = 1e9;
      for (var ci = 0; ci < collapsed.length; ci++) {
        var d = kmDist(lat, lon, collapsed[ci].lat, collapsed[ci].lon);
        if (d <= collapsed[ci].reachKm && d < bestKm) {
          bestKm = d;
          best = collapsed[ci];
        }
      }
      return best;
    }
    for (i = 0; i < order.length; i++) {
      var grp = order[i];
      var cLat = grp.sumLat / grp.members.length;
      var cLon = grp.sumLon / grp.members.length;
      var extentKm = 0;
      for (j = 0; j < grp.members.length; j++) {
        extentKm = Math.max(
          extentKm,
          kmDist(cLat, cLon, grp.members[j].lat, grp.members[j].lon)
        );
      }
      // Mittlerer Node-Abstand als Anteil des Radar-Radius
      var spacing = extentKm / Math.sqrt(grp.members.length) / Math.max(1, radiusKm);
      var byCount = overBudget && grp.members.length >= minSize;
      var byDensity = grp.members.length >= CLUSTER_MIN_SIZE && spacing < denseLimit;
      if (!byCount && !byDensity) {
        loose = loose.concat(grp.members);
        continue;
      }
      // Liegt die Gruppe im Einzugsbereich eines größeren Kringels (order ist
      // absteigend sortiert), geht sie darin auf — keine Ringe ineinander.
      var host = nearestCluster(cLat, cLon);
      if (host) {
        host.members = host.members.concat(grp.members);
        continue;
      }
      collapsed.push({
        lat: cLat,
        lon: cLon,
        name: grp.name,
        members: grp.members.slice(),
        hidden: [],
        extentKm: extentKm,
        // Einzugsbereich: alles, was optisch am Kringel klebt, gehört dazu.
        reachKm: Math.max(extentKm, (radiusKm * 0.14) / ui) * 1.25,
        pulse: 0,
      });
    }
    // Einzelnodes kleiner Nachbarregionen direkt am Kringel werden mitgezählt —
    // sonst bleibt um jeden Kringel ein Hof aus Punkten stehen.
    for (i = 0; i < loose.length; i++) {
      var near = nearestCluster(loose[i].lat, loose[i].lon);
      if (near) near.members.push(loose[i]);
    }
    // Nicht mehr gehörte Router im Einzugsbereich: ausgeblendet, nicht mitgezählt.
    for (i = 0; i < stale.length; i++) {
      var nearStale = nearestCluster(stale[i].lat, stale[i].lon);
      if (nearStale) nearStale.hidden.push(stale[i]);
    }
    var skip = {};
    var memberOf = {};
    for (i = 0; i < collapsed.length; i++) {
      var c = collapsed[i];
      c.latest = null;
      c.routers = 0;
      for (j = 0; j < c.members.length; j++) {
        var m = c.members[j];
        if (m.is_router) c.routers += 1;
        if (!c.latest || (m.last_heard || 0) > (c.latest.last_heard || 0)) c.latest = m;
      }
      c.count = c.members.length;
      // Am Kringel bleibt NUR der zuletzt gehörte Node sichtbar.
      for (j = 0; j < c.members.length; j++) {
        if (c.latest && c.members[j].id === c.latest.id) continue;
        skip[c.members[j].id] = 1;
        memberOf[c.members[j].id] = c;
      }
      for (j = 0; j < c.hidden.length; j++) {
        skip[c.hidden[j].id] = 1;
        memberOf[c.hidden[j].id] = c;
      }
    }
    state.clusterCache = { key: key, collapsed: collapsed, skip: skip, memberOf: memberOf };
    return state.clusterCache;
  }

  // Kringel-Radius in Pixeln: wächst mit Anzahl und Ausdehnung, bleibt aber lesbar.
  function clusterRadiusPx(c, radiusKm, r) {
    var byCount = (10 + 3 * Math.sqrt(c.count)) * (state.ui || 1);
    var byExtent = ((c.extentKm || 0) / Math.max(1, radiusKm)) * r * 0.5;
    return Math.min(r * 0.16, Math.max(byCount, byExtent));
  }

  function mqttColor() {
    return cssColor("--lb-mqtt", "#a03cb0");
  }

  // Je Traceroute eine Farbe (Index kommt vom Server, Anzahl = TR_COLOR_COUNT in
  // modules/lagebild_lines.py, Werte wie --lb-tr-N in lagebild.css). Violett und Magenta
  // bleiben MQTT vorbehalten, Rot den Fehlern. Die Reihenfolge ist die Rangfolge: Die ersten
  // Farben liegen am weitesten auseinander und werden zuerst vergeben.
  var TR_COLORS = [
    "#20c997", "#ffc107", "#0dcaf0", "#fd7e14", "#a3e635", "#4c6ef5", "#f8f9fa", "#b08968",
    "#d6f2a6", "#1ff97e", "#397fc6", "#27f91f", "#f3c068", "#a6c2f2", "#7cc0b0", "#f9f21f",
    "#1ff9f2", "#c1c639", "#f2d1a6", "#c68039", "#51c639", "#83c07c", "#adb5bd", "#68f39b",
  ];

  function trColor(idx) {
    var n = TR_COLORS.length;
    var i = (((Number(idx) || 0) % n) + n) % n;
    return cssColor("--lb-tr-" + i, TR_COLORS[i]);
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
    return 11;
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
      if (q.has("map_opacity")) prefs.map_opacity = q.get("map_opacity");
      if (q.has("mqtt")) prefs.mqtt = q.get("mqtt");
      if (q.has("center")) prefs.center_bot = q.get("center") === "bot" ? "1" : "0";
    } catch (e2) {
      /* ignore */
    }
    return prefs;
  }

  function applyPrefs(prefs) {
    if (!prefs) return;
    if (windowEl && prefs.window_min != null) windowEl.value = String(prefs.window_min);
    if (radiusEl && prefs.radius_km != null) radiusEl.value = String(prefs.radius_km);
    if (mapEl && prefs.map_opacity != null) mapEl.value = String(prefs.map_opacity);
    if (mqttEl && prefs.mqtt != null) mqttEl.checked = prefs.mqtt === "1" || prefs.mqtt === true;
    if (centerBotEl && prefs.center_bot != null) {
      centerBotEl.checked = prefs.center_bot === "1" || prefs.center_bot === true;
    }
  }

  function savePrefs() {
    try {
      localStorage.setItem(
        PREFS_KEY,
        JSON.stringify({
          window_min: windowMinutes(),
          radius_km: Number(radiusEl && radiusEl.value) || 75,
          // 0 % Karte ist gültig — kein `|| 45` (sonst springt 0 beim Reload auf 45)
          map_opacity: mapEl && isFinite(Number(mapEl.value)) ? Number(mapEl.value) : 45,
          mqtt: mqttEl && mqttEl.checked ? "1" : "0",
          center_bot: centerBotEl && centerBotEl.checked ? "1" : "0",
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

  function mercY(latDeg) {
    var p = (Math.max(-85, Math.min(85, latDeg)) * Math.PI) / 180;
    return Math.log(Math.tan(Math.PI / 4 + p / 2));
  }

  // Web-Mercator mit Maßstab am Mittelpunkt — dieselbe Ebene wie die Hintergrundkarte.
  function project(lat, lon, center, radiusKm, cx, cy, r) {
    var off;
    if (geo && geo.mercatorOffsetKm) {
      off = geo.mercatorOffsetKm(lat, lon, center.lat, center.lon);
    } else {
      var cos = Math.cos((center.lat * Math.PI) / 180);
      off = {
        east: (((lon - center.lon) * Math.PI) / 180) * cos * 6378.137,
        north: (mercY(lat) - mercY(center.lat)) * cos * 6378.137,
      };
    }
    var scale = r / Math.max(1, radiusKm);
    return { x: cx + off.east * scale, y: cy - off.north * scale };
  }

  function borderColor() {
    return "#e5383b";
  }

  /** Landesgrenze (static/portal/lagebild-hessen.js) als Linie; Aufrufer clippt auf den Scope. */
  function drawStateBorder(ctx, center, radiusKm, cx, cy, r, ui) {
    if (!stateBorder || !stateBorder.rings || !stateBorder.rings.length) return;
    var key = [center.lat, center.lon, radiusKm, cx, cy, r].join("|");
    var cache = state.borderCache;
    if (!cache || cache.key !== key) {
      var paths = [];
      for (var ri = 0; ri < stateBorder.rings.length; ri++) {
        var ring = stateBorder.rings[ri];
        var pts = new Array(ring.length);
        for (var pi = 0; pi < ring.length; pi++) {
          pts[pi] = project(ring[pi][0], ring[pi][1], center, radiusKm, cx, cy, r);
        }
        paths.push(pts);
      }
      cache = state.borderCache = { key: key, paths: paths };
    }
    ctx.save();
    ctx.setLineDash([]);
    ctx.lineJoin = "round";
    ctx.strokeStyle = borderColor();
    ctx.lineWidth = 2 * ui;
    ctx.globalAlpha = 0.92;
    ctx.shadowColor = "rgba(229, 56, 59, 0.55)";
    ctx.shadowBlur = 4;
    for (var k = 0; k < cache.paths.length; k++) {
      var path = cache.paths[k];
      if (path.length < 2) continue;
      ctx.beginPath();
      ctx.moveTo(path[0].x, path[0].y);
      for (var q = 1; q < path.length; q++) ctx.lineTo(path[q].x, path[q].y);
      ctx.closePath();
      ctx.stroke();
    }
    ctx.restore();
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

  function drawDiamondOutline(ctx, x, y, size, color) {
    ctx.beginPath();
    ctx.moveTo(x, y - size);
    ctx.lineTo(x + size, y);
    ctx.lineTo(x, y + size);
    ctx.lineTo(x - size, y);
    ctx.closePath();
    ctx.setLineDash([]);
    ctx.lineWidth = 1.6;
    ctx.strokeStyle = color;
    ctx.stroke();
  }

  // Bot-Marker: kleiner Funkturm mit Wellen, an der echten Bot-Position.
  var TOWER_SCALE = 0.62;
  function drawTower(ctx, x, y, color) {
    var k = TOWER_SCALE;
    ctx.save();
    ctx.setLineDash([]);
    ctx.globalAlpha = 1;
    ctx.beginPath();
    ctx.arc(x, y, 14 * k, 0, Math.PI * 2);
    ctx.fillStyle = "rgba(5, 8, 7, 0.78)";
    ctx.fill();
    ctx.lineCap = "round";
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.shadowColor = color;
    ctx.shadowBlur = 4;
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    ctx.moveTo(x, y - 4 * k);
    ctx.lineTo(x, y + 10 * k);
    ctx.moveTo(x, y - 3 * k);
    ctx.lineTo(x - 6 * k, y + 10 * k);
    ctx.moveTo(x, y - 3 * k);
    ctx.lineTo(x + 6 * k, y + 10 * k);
    ctx.moveTo(x - 3.4 * k, y + 4.5 * k);
    ctx.lineTo(x + 3.4 * k, y + 4.5 * k);
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(x, y - 6 * k, 2.2 * k, 0, Math.PI * 2);
    ctx.fill();
    ctx.lineWidth = 1.1;
    ctx.beginPath();
    ctx.arc(x, y - 6 * k, 6 * k, Math.PI * 0.78, Math.PI * 1.22);
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(x, y - 6 * k, 6 * k, -Math.PI * 0.22, Math.PI * 0.22);
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(x, y - 6 * k, 10 * k, Math.PI * 0.82, Math.PI * 1.18);
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(x, y - 6 * k, 10 * k, -Math.PI * 0.18, Math.PI * 0.18);
    ctx.stroke();
    ctx.restore();
  }

  function drawShortName(ctx, x, y, name, color, markerSize) {
    if (!name) return;
    var label = String(name).slice(0, 4);
    var fpx = Math.max(8, Math.round(10 * Math.max(0.85, state.ui || 1)));
    ctx.font = "600 " + fpx + "px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";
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
    var dpr = state.dpr || 1;
    var w = canvas.width / dpr;
    var h = canvas.height / dpr;
    if (ctx.setTransform) ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    var cx = w / 2;
    var cy = h / 2;
    var r = Math.min(w, h) * RADAR_RADIUS_FRAC;
    // Kleine Scopes (Handy): Kringel und Schrift proportional verkleinern.
    var ui = Math.max(0.7, Math.min(1, r / 300));
    state.ui = ui;
    ctx.clearRect(0, 0, w, h);

    var radiusKm = Number(radiusEl && radiusEl.value) || 75;
    var payload = state.payload || {};
    var center = payload.center || { lat: 50.1, lon: 8.7 };
    // Ansichtsmittelpunkt (center) ≠ Bot: der Bot hat seine eigene Position.
    var bot = payload.bot || null;
    var botId = (bot && bot.node_id) || (payload.center && payload.center.node_id) || 0;
    var botPt =
      bot && bot.lat != null && bot.lon != null
        ? project(bot.lat, bot.lon, center, radiusKm, cx, cy, r)
        : { x: cx, y: cy };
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

    // Entfernungsringe konzentrisch um die Bildmitte (klassisches Radarbild).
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
    drawStateBorder(ctx, center, radiusKm, cx, cy, r, ui);
    // Regionsansicht: kleiner Punkt markiert die Bildmitte (der Bot steht woanders).
    if (Math.abs(botPt.x - cx) > 3 || Math.abs(botPt.y - cy) > 3) {
      ctx.beginPath();
      ctx.arc(cx, cy, 2.2, 0, Math.PI * 2);
      ctx.fillStyle = hfColor();
      ctx.globalAlpha = 0.8;
      ctx.fill();
      ctx.globalAlpha = 1;
    }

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
    var showLabels = true;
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

    // Cluster vor den Ereignissen bestimmen: Linien und Pulse eingeklappter
    // Mitglieder hängen am Kringel, nicht an unsichtbaren Einzelpunkten.
    var clusterInfo = computeClusters(payload, radiusKm, center, ui);
    // Auch der sichtbare "letzte Node" gehört für Linien zu seinem Kringel.
    var latestOf = {};
    clusterInfo.collapsed.forEach(function (c) {
      c.pulse = 0;
      if (c.latest && c.latest.id != null) latestOf[c.latest.id] = c;
    });
    function clusterOf(id) {
      return id != null && clusterInfo.memberOf ? clusterInfo.memberOf[id] || null : null;
    }
    function snapPts(pts) {
      for (var si2 = 0; si2 < pts.length; si2++) {
        var sc = clusterOf(pts[si2].id);
        if (!sc) continue;
        var sp = project(sc.lat, sc.lon, center, radiusKm, cx, cy, r);
        pts[si2].x = sp.x;
        pts[si2].y = sp.y;
      }
      return pts;
    }
    // Ziel außerhalb des Radius → Linie endet am Scope-Rand (mit Pfeil dort).
    function clampToScope(p) {
      var ddx = p.x - cx;
      var ddy = p.y - cy;
      var dd = Math.sqrt(ddx * ddx + ddy * ddy);
      var lim = r - 6;
      if (dd <= lim) return { x: p.x, y: p.y, off: false };
      return { x: cx + (ddx * lim) / dd, y: cy + (ddy * lim) / dd, off: true };
    }

    // Bot außerhalb des Scopes (Regionsansicht, reingezoomt): Linien starten am Rand.
    var botDraw = clampToScope(botPt);
    // Strecke Bot→Ziel am Scope-Rand kappen (Schnittpunkt, nicht radial verschoben).
    function clipToScope(p) {
      var lim = r - 6;
      var ex = p.x - cx;
      var ey = p.y - cy;
      if (ex * ex + ey * ey <= lim * lim) return { x: p.x, y: p.y, off: false };
      var bx = botDraw.x - cx;
      var by = botDraw.y - cy;
      var dx2 = p.x - botDraw.x;
      var dy2 = p.y - botDraw.y;
      var qa = dx2 * dx2 + dy2 * dy2;
      var qb = 2 * (bx * dx2 + by * dy2);
      var qc = bx * bx + by * by - lim * lim;
      var disc = qb * qb - 4 * qa * qc;
      if (qa <= 0 || disc < 0) {
        var c0 = clampToScope(p);
        return { x: c0.x, y: c0.y, off: true };
      }
      var t = (-qb + Math.sqrt(disc)) / (2 * qa);
      t = Math.max(0, Math.min(1, t));
      return { x: botDraw.x + dx2 * t, y: botDraw.y + dy2 * t, off: true };
    }
    // Traceroute aus Teilstrecken. Farbe = Traceroute, Strichart = Übertragungsweg:
    // gestrichelt Funk (Rückweg kürzer gestrichelt), gepunktet violett MQTT, dünn und blass
    // ein Abschnitt, den nur ein Gateway gehört hat, fein gepunktet eine Lücke
    // (Hop unbekannt oder ohne Position).
    function drawTrSegments(ev, vis) {
      var overheard = ev.tr_scope === "overheard";
      var color = trColor(ev.tr_color);
      var alpha = vis.alpha * (overheard ? 0.75 : 1);
      var width = overheard ? 1.2 : 1.9;
      var arrowSz = overheard ? 5 : 7;
      var dots = {};
      function note(pt, isMqtt) {
        var d = dots[pt.id];
        if (!d) d = dots[pt.id] = { x: pt.x, y: pt.y, mqtt: false };
        if (isMqtt) d.mqtt = true;
      }
      ev.segments.forEach(function (sg) {
        if (!sg || !sg.a || !sg.b) return;
        var pa = project(sg.a.lat, sg.a.lon, center, radiusKm, cx, cy, r);
        var pb = project(sg.b.lat, sg.b.lon, center, radiusKm, cx, cy, r);
        pa.id = sg.a.id;
        pb.id = sg.b.id;
        snapPts([pa, pb]);
        var dx = pb.x - pa.x;
        var dy = pb.y - pa.y;
        var len = Math.hypot(dx, dy);
        if (len < 1) return; // beide Enden im selben Kringel
        var via = sg.via || "rf";
        // Spur quer zur Strecke: mehrere Traceroutes auf derselben Strecke liegen nebeneinander.
        // Die Querrichtung hängt an der Node-Reihenfolge, nicht an der Laufrichtung.
        var nx = -dy / len;
        var ny = dx / len;
        if (sg.a.id > sg.b.id) {
          nx = -nx;
          ny = -ny;
        }
        var lane = Number(sg.lane) || 0;
        var off = lane ? Math.ceil(lane / 2) * 4 * (lane % 2 ? 1 : -1) : 0;
        var p1 = { x: pa.x + nx * off, y: pa.y + ny * off };
        var p2 = { x: pb.x + nx * off, y: pb.y + ny * off };
        var dash = sg.dir === "back" ? [3, 5] : [7, 4];
        var segColor = color;
        var segAlpha = alpha;
        var segWidth = width;
        if (via === "mqtt") {
          segColor = mqttColor();
          dash = [2, 5];
        } else if (via === "gap") {
          dash = [1, 6];
          segAlpha = alpha * 0.55;
          segWidth = Math.max(1, width - 0.5);
        } else if (via === "unknown") {
          dash = [4, 6];
          segAlpha = alpha * 0.75;
        } else if (via === "heard") {
          // Von einem Gateway gehört; ob es auf der Route weiterging, ist nicht belegt
          dash = [2, 3];
          segAlpha = alpha * 0.6;
          segWidth = Math.max(0.8, width - 0.7);
        }
        ctx.globalAlpha = segAlpha;
        ctx.strokeStyle = segColor;
        ctx.lineWidth = segWidth;
        ctx.shadowBlur = 0;
        ctx.setLineDash(dash);
        ctx.beginPath();
        ctx.moveTo(p1.x, p1.y);
        ctx.lineTo(p2.x, p2.y);
        ctx.stroke();
        ctx.setLineDash([]);
        if (via !== "gap") {
          // Pfeilspitze immer in der Farbe der Traceroute, auch auf MQTT-Abschnitten
          ctx.strokeStyle = color;
          drawArrow(ctx, p1.x, p1.y, p2.x, p2.y, arrowSz);
        }
        note(pa, via === "mqtt");
        note(pb, via === "mqtt");
      });
      Object.keys(dots).forEach(function (id) {
        if (payload.center && Number(id) === payload.center.node_id) return;
        var d = dots[id];
        ctx.beginPath();
        ctx.arc(d.x, d.y, overheard ? 2.4 : 3.2, 0, Math.PI * 2);
        ctx.fillStyle = d.mqtt ? mqttColor() : color;
        ctx.globalAlpha = alpha;
        ctx.fill();
      });
      ctx.setLineDash([]);
      ctx.globalAlpha = 1;
    }

    var chords = {};
    var trMax = {};
    events.forEach(function (ev) {
      var lclass = ev.line_class || (ev.port === "TRACEROUTE" ? "tr" : "heard");
      var heard = ev.ts || 0;
      var age = Math.max(0, now - heard);
      var visOpts = {};
      var trSession = lclass === "tr" && ev.tr_key && ev.segments && ev.segments.length;
      if (trSession && ev.tr_scope === "overheard") visOpts = { spanMul: 0.7 };
      else if (lclass === "tr" && ev.tr_scope === "overheard") visOpts = { spanMul: 0.45, steep: true };
      else if (ev.direct_rf && !ev.via_mqtt) visOpts = { floor: 0.15 };
      var ax = ev.from_lat != null ? project(ev.from_lat, ev.from_lon, center, radiusKm, cx, cy, r) : { x: botPt.x, y: botPt.y };
      if (trSession && ev.from_lat == null) {
        // Anfragender ohne Position: der Sweep deckt die Traceroute am ersten bekannten Punkt auf
        var firstSeg = ev.segments[0].a;
        ax = project(firstSeg.lat, firstSeg.lon, center, radiusKm, cx, cy, r);
      }
      var ang = screenAngle(ax.x, ax.y, cx, cy);
      var visId = (ev.from_id || 0) + "-" + heard + "-" + (ev.port || "") + "-" + lclass;
      // Eine Traceroute bekommt laufend neue Teilstücke (ts wandert): Kennung und
      // Aufdeck-Zeitpunkt hängen am ersten Stück, das Verblassen am letzten.
      var blipHeard = heard;
      if (trSession) {
        visId = "tr-" + ev.tr_key;
        blipHeard = ev.tr_ts_first || heard;
      }
      activeKeys[blipKey("ev", visId, blipHeard)] = true;
      var vis = visibilityFor("ev", visId, blipHeard, ang, age, windowS, visOpts);
      if (!vis.show) return;
      var color = strokeColor(ev.via_mqtt);
      ctx.lineJoin = "round";
      ctx.lineCap = "round";

      if (lclass === "heard") {
        var heardCluster = clusterOf(ev.from_id);
        if (heardCluster) {
          // Eingeklapptes Mitglied: der Kringel pulsiert statt eines Einzelpulses
          heardCluster.pulse = Math.max(heardCluster.pulse || 0, vis.alpha);
          return;
        }
        drawPulse(ctx, ax.x, ax.y, vis.alpha, color);
        ctx.globalAlpha = 1;
        return;
      }

      if (lclass === "directed") {
        // Direktverkehr wird nicht einzeln gezeichnet, sondern pro Ziel gebündelt
        // (ein Strich je Kringel/Node, Dicke nach Anzahl) — s. chords unten.
        var peerLat = ev.dir === "out" ? ev.to_lat : ev.from_lat;
        var peerLon = ev.dir === "out" ? ev.to_lon : ev.from_lon;
        var peerId = ev.dir === "out" ? ev.to_id : ev.from_id;
        if (peerLat == null || peerLon == null) {
          if (ev.from_id && botId && ev.from_id === botId) {
            peerLat = ev.to_lat;
            peerLon = ev.to_lon;
            peerId = ev.to_id;
          } else {
            peerLat = ev.from_lat;
            peerLon = ev.from_lon;
            peerId = ev.from_id;
          }
        }
        if (peerLat == null || peerLon == null) return;
        var peerCluster = clusterOf(peerId) || (peerId != null ? latestOf[peerId] : null) || null;
        if (peerCluster) {
          peerLat = peerCluster.lat;
          peerLon = peerCluster.lon;
        }
        var end = clipToScope(project(peerLat, peerLon, center, radiusKm, cx, cy, r));
        var ck;
        if (peerCluster) ck = "c:" + peerCluster.name;
        else if (end.off) {
          // Ziele außerhalb des Radius: je Richtung (15°-Sektor) ein Strich
          ck = "off:" + Math.round(Math.atan2(end.y - botDraw.y, end.x - botDraw.x) / 0.26);
        } else ck = "n:" + peerId;
        var ch = chords[ck];
        if (!ch) {
          ch = chords[ck] = {
            x: end.x, y: end.y, off: end.off, n: 0, alpha: 0,
            out: false, inn: false, delivered: 0, failed: 0, other: 0, mqttOnly: true,
          };
        }
        ch.n += 1;
        ch.alpha = Math.max(ch.alpha, vis.alpha);
        if (ev.dir === "out") ch.out = true;
        else ch.inn = true;
        if (ev.ack_state === "delivered") ch.delivered += 1;
        else if (ev.ack_state === "failed" || ev.ack_state === "pki") ch.failed += 1;
        else ch.other += 1;
        if (!ev.via_mqtt) ch.mqttOnly = false;
        return;
      }

      if (trSession) {
        drawTrSegments(ev, vis);
        return;
      }

      if (lclass === "tr") {
        var overheard = ev.tr_scope === "overheard";
        var fwd = snapPts(polylinePts(ev.route, center, radiusKm, cx, cy, r));
        var back = snapPts(polylinePts(ev.route_back, center, radiusKm, cx, cy, r));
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

    // Gebündelter Direktverkehr: ein Strich je Ziel. Grunddicke dünn, mit der
    // Anzahl der Nachrichten dicker (log). Pfeilspitze je Richtung; rot
    // gestrichelt nur, wenn ALLE Zustellungen fehlschlugen, sonst rote Spitze.
    Object.keys(chords).forEach(function (key) {
      var ch = chords[key];
      var width = Math.min(3.4, 1 + 0.6 * (Math.log(ch.n) / Math.LN2));
      var allFailed = ch.failed > 0 && ch.delivered === 0 && ch.other === 0;
      var lineColor = allFailed ? nakColor() : ch.mqttOnly ? mqttColor() : hfColor();
      var glow = ch.delivered > 0 && !ch.off;
      ctx.lineJoin = "round";
      ctx.lineCap = "round";
      ctx.globalAlpha = ch.off ? ch.alpha * 0.55 : ch.alpha;
      ctx.strokeStyle = lineColor;
      ctx.setLineDash(allFailed ? [5, 4] : []);
      ctx.lineWidth = width;
      ctx.shadowBlur = glow ? 4 : 0;
      ctx.shadowColor = glow ? lineColor : "transparent";
      ctx.beginPath();
      ctx.moveTo(botDraw.x, botDraw.y);
      ctx.lineTo(ch.x, ch.y);
      ctx.stroke();
      ctx.shadowBlur = 0;
      ctx.setLineDash([]);
      var head = 5.5 + width;
      ctx.lineWidth = Math.max(1.2, width * 0.8);
      if (ch.out || !ch.inn) {
        ctx.strokeStyle = ch.failed > 0 ? nakColor() : lineColor;
        drawArrow(ctx, botDraw.x, botDraw.y, ch.x, ch.y, head);
      }
      if (ch.inn) {
        ctx.strokeStyle = lineColor;
        // Spitze kurz vor dem Turm, damit sie nicht unter dem Marker liegt
        var dxh = botDraw.x - ch.x;
        var dyh = botDraw.y - ch.y;
        var lenh = Math.sqrt(dxh * dxh + dyh * dyh) || 1;
        var back = Math.min(lenh * 0.4, 11);
        drawArrow(
          ctx, ch.x, ch.y,
          botDraw.x - (dxh / lenh) * back, botDraw.y - (dyh / lenh) * back, head
        );
      }
      ctx.globalAlpha = 1;
    });

    var hits = [];
    // Label-Entzerrung: ein Label wird nur gezeichnet, wenn sein Kasten frei ist.
    // Reihenfolge = Priorität: Kringel, dann Router, dann zuletzt gehörte Nodes.
    var labelBoxes = [];
    function reserveBox(x, y, w, h) {
      for (var bi = 0; bi < labelBoxes.length; bi++) {
        var b = labelBoxes[bi];
        if (x < b.x + b.w && x + w > b.x && y < b.y + b.h && y + h > b.y) return false;
      }
      labelBoxes.push({ x: x, y: y, w: w, h: h });
      return true;
    }
    function labelIfFree(x, y, name, color, marker) {
      if (!showLabels || !name) return;
      var text = String(name).slice(0, 4);
      if (!reserveBox(x + marker + 3, y - 6, text.length * 6.4 + 4, 12)) return;
      drawShortName(ctx, x, y, name, color, marker);
    }

    // Der Funkturm belegt seinen Platz zuerst — kein Label darf ihn kreuzen.
    reserveBox(botPt.x - 10, botPt.y - 12, 20, 22);

    // Kringel zuerst: Region · Anzahl. Ihre Beschriftung hat Vorrang.
    var clusterLabels = [];
    clusterInfo.collapsed.forEach(function (c) {
      var p = project(c.lat, c.lon, center, radiusKm, cx, cy, r);
      var cr = clusterRadiusPx(c, radiusKm, r);
      ctx.beginPath();
      ctx.arc(p.x, p.y, cr, 0, Math.PI * 2);
      ctx.fillStyle = "rgba(32, 201, 151, 0.08)";
      ctx.fill();
      ctx.setLineDash([4, 3]);
      ctx.strokeStyle = hfColor();
      ctx.lineWidth = 1.4;
      ctx.globalAlpha = 0.9;
      ctx.stroke();
      ctx.setLineDash([]);
      if (c.pulse > 0) {
        // Ein eingeklapptes Mitglied wurde gehört → der Kringel pulsiert
        ctx.beginPath();
        ctx.arc(p.x, p.y, cr + 5, 0, Math.PI * 2);
        ctx.globalAlpha = Math.min(1, c.pulse * 0.8);
        ctx.lineWidth = 1.2;
        ctx.stroke();
      }
      ctx.globalAlpha = 1;
      // Beschriftung: Platz jetzt reservieren, Text erst nach den Nodes zeichnen
      // (liegt dann obenauf und wird von keinem Punkt überdeckt).
      var text = c.name + " · " + c.count;
      var cfpx = ui < 0.9 ? 9 : 11;
      var tw = text.length * (cfpx * 0.6) + 6;
      // Ausweichen, wenn ein Nachbar-Kringel den Platz schon belegt:
      // oben → unten → rechts → links; notfalls trotzdem oben.
      var spots = [
        { x: p.x, y: p.y - cr - 6, align: "center", bx: p.x - tw / 2, by: p.y - cr - 18 },
        { x: p.x, y: p.y + cr + 15, align: "center", bx: p.x - tw / 2, by: p.y + cr + 3 },
        { x: p.x + cr + 6, y: p.y + 4, align: "left", bx: p.x + cr + 4, by: p.y - 8 },
        { x: p.x - cr - 6, y: p.y + 4, align: "right", bx: p.x - cr - 4 - tw, by: p.y - 8 },
      ];
      var spot = null;
      for (var sp2 = 0; sp2 < spots.length; sp2++) {
        if (reserveBox(spots[sp2].bx, spots[sp2].by, tw, 15)) {
          spot = spots[sp2];
          break;
        }
      }
      if (!spot) spot = spots[0];
      clusterLabels.push({ text: text, x: spot.x, y: spot.y, align: spot.align, fpx: cfpx });
      hits.push({ x: p.x, y: p.y, r: cr + 4, kind: "cluster", data: c });
    });

    nodes.forEach(function (n) {
      if (clusterInfo.skip[n.id]) return;
      if (botId && n.id === botId) return; // Bot bekommt den Funkturm
      var p = project(n.lat, n.lon, center, radiusKm, cx, cy, r);
      var heard = n.last_heard || now;
      var age = Math.max(0, now - heard);
      var ang = screenAngle(p.x, p.y, cx, cy);
      var id = n.id != null ? n.id : n.short_name || "?";
      activeKeys[blipKey("node", id, heard)] = true;
      var vis = visibilityFor("node", id, heard, ang, age, windowS);
      // Router sind dauerhaft sichtbar: kein Sweep-Reveal, kein Ausaltern.
      if (n.is_router) vis = { show: true, alpha: 1 };
      if (!vis.show) return;
      var color = n.via_mqtt ? mqttColor() : hfColor();
      var dual = !!(n.rf && n.mqtt);
      var marker = n.is_router ? 6 : 3.5;
      ctx.globalAlpha = vis.alpha;
      if (n.is_router) {
        var rColor = routerColor(n);
        // Im Fenster gehört = gefüllt; länger nicht gehört = nur Umriss.
        if (n.in_window === false) drawDiamondOutline(ctx, p.x, p.y, marker, rColor);
        else drawDiamond(ctx, p.x, p.y, marker, rColor);
        if (dual) {
          // MQTT-Halbring um den Router-Diamanten
          ctx.beginPath();
          ctx.arc(p.x, p.y, marker + 2.5, -Math.PI / 2, Math.PI / 2);
          ctx.strokeStyle = mqttColor();
          ctx.lineWidth = 1.6;
          ctx.stroke();
        }
        labelIfFree(p.x, p.y, n.short_name, rColor, marker);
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
        labelIfFree(p.x, p.y, n.short_name, hfColor(), marker);
      } else {
        ctx.beginPath();
        ctx.arc(p.x, p.y, marker, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.fill();
        labelIfFree(p.x, p.y, n.short_name, color, marker);
      }
      ctx.globalAlpha = 1;
      hits.push({ x: p.x, y: p.y, r: marker + 6, kind: "node", data: n });
    });

    clusterLabels.forEach(function (cl) {
      ctx.font = "bold " + (cl.fpx || 11) + "px sans-serif";
      ctx.textAlign = cl.align || "center";
      ctx.textBaseline = "alphabetic";
      ctx.lineWidth = 4;
      ctx.strokeStyle = "rgba(5, 8, 7, 0.92)";
      ctx.strokeText(cl.text, cl.x, cl.y);
      ctx.fillStyle = hfColor();
      ctx.fillText(cl.text, cl.x, cl.y);
      ctx.textAlign = "start";
    });

    state.hits = hits;
    pruneBlips(activeKeys);

    // Bot: gelber Funkturm an seiner echten Position
    drawTower(ctx, botPt.x, botPt.y, botColor());
    state.hits.push({ x: botPt.x, y: botPt.y, r: 10, kind: "bot", data: bot || {} });

    ctx.restore();
    if (typeof document !== "undefined" && document.hidden) {
      state.raf = null;
      return;
    }
    state.raf = requestAnimationFrame(draw);
  }

  // Tabelle „Gehört · ohne Position": ohne Standort ergibt ein Radar keinen
  // Sinn — Name, ID, Weg, Hops und Alter stehen als Liste unter dem Scope.
  function renderUnpositioned(payload) {
    if (!unposBody) return;
    var list = (payload && payload.nodes_unpositioned) || [];
    var now = Date.now() / 1000;
    var rows = list.map(function (n) {
      var via = n.rf && n.mqtt
        ? 'Funk + <span class="lb-via-mqtt">MQTT</span>'
        : n.via_mqtt
          ? '<span class="lb-via-mqtt">MQTT</span>'
          : "Funk";
      var name = escapeHtml(n.short_name || "—");
      if (n.long_name) {
        name += ' <span class="lb-unpos-long">' + escapeHtml(n.long_name) + "</span>";
      }
      return (
        "<tr><td>" + name + "</td>" +
        "<td>" + hexId(n.id) + "</td>" +
        "<td>" +
        (n.is_router
          ? n.role === 11
            ? '<span class="lb-type-router-late">Router Late</span>'
            : '<span class="lb-type-router">Router</span>'
          : "Node") +
        "</td>" +
        "<td>" + via + "</td>" +
        "<td>" + (n.hops_away != null ? n.hops_away : "—") + "</td>" +
        "<td>vor " + ageText(Math.max(0, now - (n.last_heard || now))) + "</td></tr>"
      );
    });
    unposBody.innerHTML = rows.join("");
    if (unposEmpty) unposEmpty.hidden = list.length > 0;
    if (unposTable) unposTable.hidden = list.length === 0;
    if (unposCount) unposCount.textContent = String(list.length);
  }

  // Liste der Traceroutes im Fenster: Farbe wie auf dem Radar, Stand und Weg in Worten.
  function renderTraceroutes(payload) {
    if (!trBody) return;
    var names = {};
    ((payload && payload.nodes) || []).concat((payload && payload.nodes_unpositioned) || []).forEach(function (n) {
      if (n && n.id != null && n.short_name) names[n.id] = n.short_name;
    });
    var botId = (payload && payload.bot && payload.bot.node_id) || 0;
    function label(id) {
      if (botId && id === botId) return "Bot";
      return names[id] ? escapeHtml(names[id]) : hexId(id);
    }
    var list = ((payload && payload.events) || []).filter(function (ev) {
      return ev && ev.line_class === "tr" && ev.tr_key;
    });
    list.sort(function (a, b) {
      return (b.ts || 0) - (a.ts || 0);
    });
    var now = Date.now() / 1000;
    var rows = list.map(function (ev) {
      var stand = ev.tr_complete
        ? "vollständig"
        : ev.tr_reply
          ? "Rückweg teils"
          : "Teilstrecke";
      var weg = ev.tr_mqtt ? 'Funk + <span class="lb-via-mqtt">MQTT</span>' : "Funk";
      if (ev.tr_gap) weg += " · Lücke";
      var seen = (ev.tr_sources || [])
        .map(function (s) {
          return s === "mqtt" ? '<span class="lb-via-mqtt">MQTT</span>' : "Funk";
        })
        .join(" + ");
      seen += " ×" + (Number(ev.tr_parts) || 1);
      return (
        '<tr><td><span class="lb-tr-swatch" style="border-top-color:' + trColor(ev.tr_color) + '"></span></td>' +
        "<td>" + label(ev.from_id) + " → " + label(ev.to_id) +
        // Dieselbe Strecke mehrfach geprüft: gezeigt wird die neueste, die Zahl nennt alle im Fenster
        (ev.tr_repeats > 1
          ? ' <span class="lb-unpos-long" title="' + ev.tr_repeats +
            ' Traceroutes im Fenster, gezeigt wird die neueste">' + ev.tr_repeats + "×</span>"
          : "") +
        "</td>" +
        "<td>" + stand + "</td>" +
        "<td>" + weg + "</td>" +
        "<td>" + seen + "</td>" +
        "<td>vor " + ageText(Math.max(0, now - (ev.ts || now))) + "</td></tr>"
      );
    });
    trBody.innerHTML = rows.join("");
    if (trEmpty) trEmpty.hidden = list.length > 0;
    if (trTable) trTable.hidden = list.length === 0;
    if (trCount) trCount.textContent = String(list.length);
  }

  function ageText(sec) {
    if (sec < 60) return "<1 min";
    var m = Math.floor(sec / 60);
    if (m < 60) return m + " min";
    var hh = Math.floor(m / 60);
    if (hh >= 48) return Math.floor(hh / 24) + " Tagen";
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
    var hitDpr = state.dpr || 1;
    var sx = canvas.width / hitDpr / rect.width;
    var sy = canvas.height / hitDpr / rect.height;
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
    if (best.kind === "bot") {
      html =
        '<span class="lb-tt-title" style="color:' + botColor() + '">Bot</span> ' +
        (best.data && best.data.node_id ? hexId(best.data.node_id) : "") +
        "<br>Standort des Bots";
    } else if (best.kind === "cluster") {
      var c = best.data;
      // Aktive Nodes des Kringels, zuletzt gehörte zuerst
      var members = (c.members || []).slice().sort(function (m1, m2) {
        return (m2.last_heard || 0) - (m1.last_heard || 0);
      });
      var maxShown = (state.ui || 1) < 0.9 ? 12 : 24;
      var names = members.slice(0, maxShown).map(function (m) {
        var label = escapeHtml(m.short_name || hexId(m.id));
        if (m.is_router) {
          return '<span style="color:' + routerColor(m) + '">' + label + "</span>";
        }
        if (m.via_mqtt) return '<span class="lb-tt-mqtt">' + label + "</span>";
        return label;
      });
      html =
        '<span class="lb-tt-title">' + escapeHtml(c.name) + "</span><br>" +
        c.count + " Nodes im Cluster" +
        (c.routers ? " · davon " + c.routers + " Router" : "") + "<br>" +
        "Zuletzt: " + escapeHtml((c.latest && c.latest.short_name) || hexId(c.latest && c.latest.id)) +
        '<div class="lb-tt-members">' + names.join(" ") +
        (members.length > maxShown
          ? ' <span class="lb-tt-more">+' + (members.length - maxShown) + " weitere</span>"
          : "") +
        "</div>";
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
        (n.is_router ? (n.role === 11 ? "Router Late · " : "Router · ") : "") + via + "<br>" +
        "Gehört vor " + ageText(Math.max(0, now - (n.last_heard || now))) +
        (n.dist_km != null ? " · " + n.dist_km + " km zum Bot" : "");
    }
    tooltipEl.innerHTML = html;
    tooltipEl.hidden = false;
    // Relativ zum Lagebild-Container (nicht zum runden Scope — der schneidet ab).
    var wrect = root.getBoundingClientRect();
    var tw = tooltipEl.offsetWidth;
    var th = tooltipEl.offsetHeight;
    var tx = evt.clientX - wrect.left + 14;
    var ty = evt.clientY - wrect.top + 12;
    // Kein Platz rechts/unten → links bzw. über dem Finger/Cursor anzeigen
    if (tx + tw > wrect.width - 4) tx = evt.clientX - wrect.left - tw - 14;
    if (ty + th > wrect.height - 4) ty = evt.clientY - wrect.top - th - 12;
    tooltipEl.style.left = Math.max(4, Math.min(tx, wrect.width - tw - 4)) + "px";
    tooltipEl.style.top = Math.max(4, ty) + "px";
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
    var ml = s.mqtt_listener;
    if (ml && ml.enabled) {
      statusEl.textContent += ml.connected ? " · MQTT-Mithörer verbunden" : " · MQTT-Mithörer getrennt";
    }
  }

  function queryUrl() {
    var q = new URLSearchParams();
    q.set("window_min", String(windowMinutes()));
    q.set("radius_km", String(radiusEl.value || 75));
    q.set("include_mqtt", mqttEl && mqttEl.checked ? "1" : "0");
    if (centerBotEl) q.set("center", centerBotEl.checked ? "bot" : "region");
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

  var VIEW_ZOOM_MIN = geo ? geo.VIEW_ZOOM_MIN : 5;
  var VIEW_ZOOM_MAX = geo ? geo.VIEW_ZOOM_MAX : 14;

  function radarRadiusPx() {
    if (canvas && canvas.width > 0) {
      var rDpr = state.dpr || 1;
      var lw = canvas.width / rDpr;
      var lh = canvas.height / rDpr;
      return geo
        ? geo.radarRadiusPx(lw, lh)
        : Math.max(1, Math.min(lw, lh) * RADAR_RADIUS_FRAC);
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

  function syncVectorBasemap(data, lat, lon, viewZoom) {
    // viewZoom ist Leaflet-Maßstab (256-px-Kacheln); MapLibre zählt eine Stufe tiefer.
    var zoom = geo && geo.glZoomForView ? geo.glZoomForView(viewZoom) : viewZoom - 1;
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
        applyVectorCrtVisibility();
      });
      state.glMap.on("style.load", function () {
        state.glStyleOk = true;
        state.glTileErrors = 0;
        applyVectorCrtVisibility();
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
      applyVectorCrtVisibility();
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
      } else if (stateBorder && stateBorder.attribution) {
        attrEl.textContent = "Landesgrenze: " + stateBorder.attribution;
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
        renderUnpositioned(data);
        renderTraceroutes(data);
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
    // Backing-Store in Gerätepixeln (scharf auf HiDPI/Handy); gezeichnet wird
    // weiter in CSS-Pixeln (setTransform in draw()).
    var dpr = Math.max(1, Math.min(3, (typeof window !== "undefined" && window.devicePixelRatio) || 1));
    state.dpr = dpr;
    canvas.width = Math.round(size * dpr);
    canvas.height = Math.round(size * dpr);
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
    [windowEl, mapEl, radiusEl, mqttEl, centerBotEl].forEach(function (el) {
      if (!el) return;
      el.addEventListener(ev, function () {
        updateLabels();
        savePrefs();
        if (el === windowEl || el === mqttEl || el === centerBotEl) {
          state.blips = {};
          schedulePoll();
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
  applyVectorCrtVisibility();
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
    applyVectorCrtVisibility: applyVectorCrtVisibility,
    vectorStyleUrl: vectorStyleUrl,
    absolutizeResourceUrl: absolutizeResourceUrl,
    vectorTransformRequest: vectorTransformRequest,
    isCountableTileError: isCountableTileError,
    isAbortLike: isAbortLike,
  };
})();
