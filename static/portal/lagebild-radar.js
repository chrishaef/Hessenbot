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
    tileGen: 0,
    pendingOldLayers: [],
    glMap: null,
    glStyleUrl: "",
    engine: "",
    glStyleOk: false,
    vectorFailedAt: 0,
    glTileErrors: 0,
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
    applyVectorDetail(tier);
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
    var detailPct = Number(detailEl && detailEl.value) || 50;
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
        ctx.globalAlpha = vis.alpha;
        ctx.strokeStyle = color;
        ctx.setLineDash([]);
        var glow = ev.direct_rf && !ev.via_mqtt;
        ctx.lineWidth = glow ? 2.4 : 1.4;
        ctx.shadowBlur = glow ? 6 : 0;
        ctx.shadowColor = glow ? hfColor() : "transparent";
        ctx.beginPath();
        ctx.moveTo(fromPt.x, fromPt.y);
        ctx.lineTo(toPt.x, toPt.y);
        ctx.stroke();
        ctx.shadowBlur = 0;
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

  function applyVectorDetail(tier) {
    if (!state.glMap || typeof state.glMap.getStyle !== "function") return;
    if (vectorLayers && typeof state.glMap.isStyleLoaded === "function" && !state.glMap.isStyleLoaded()) {
      return;
    }
    var t = tier;
    if (t == null) t = geo ? geo.detailVisualTier(detailEl && detailEl.value) : 1;
    var style = state.glMap.getStyle();
    var layers = (style && style.layers) || [];
    var i;
    for (i = 0; i < layers.length; i++) {
      var vis = vectorLayers ? vectorLayers.visibilityFor(layers[i], t) : "visible";
      try {
        state.glMap.setLayoutProperty(layers[i].id, "visibility", vis);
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
          schedulePollDebounced();
        }
      });
    });
  });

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
    vectorStyleUrl: vectorStyleUrl,
    absolutizeResourceUrl: absolutizeResourceUrl,
    vectorTransformRequest: vectorTransformRequest,
    isCountableTileError: isCountableTileError,
    isAbortLike: isAbortLike,
  };
})();
