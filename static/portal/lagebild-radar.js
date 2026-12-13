/* Lagebild radar canvas — polls /api/public/lagebild, Portal HF/MQTT colors. */
(function () {
  "use strict";

  var root = document.getElementById("lagebild-root");
  if (!root) return;

  var api = root.getAttribute("data-api") || "/api/public/lagebild";
  var canvas = document.getElementById("lagebild-canvas");
  var basemap = document.getElementById("lagebild-basemap");
  var statusEl = document.getElementById("lagebild-status");
  var modeEl = document.getElementById("lagebild-mode");
  var windowEl = document.getElementById("lagebild-window");
  var windowLabel = document.getElementById("lagebild-window-label");
  var mapEl = document.getElementById("lagebild-map-opacity");
  var mapLabel = document.getElementById("lagebild-map-label");
  var detailEl = document.getElementById("lagebild-detail");
  var detailLabel = document.getElementById("lagebild-detail-label");
  var radiusEl = document.getElementById("lagebild-radius");
  var radiusLabel = document.getElementById("lagebild-radius-label");
  var routersEl = document.getElementById("lagebild-routers");
  var mqttEl = document.getElementById("lagebild-mqtt");

  var state = {
    payload: null,
    sweep: 0,
    pollTimer: null,
    raf: null,
  };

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

  function isLive() {
    return !modeEl || modeEl.value !== "history";
  }

  var lastMode = isLive() ? "live" : "history";

  function syncWindowRange() {
    if (!windowEl || !windowLabel) return;
    var mode = isLive() ? "live" : "history";
    if (mode !== lastMode) {
      windowEl.value = mode === "live" ? "60" : "1";
      lastMode = mode;
    }
    if (isLive()) {
      windowEl.min = "30";
      windowEl.max = "300";
      windowEl.step = "30";
      if (Number(windowEl.value) > 300 || Number(windowEl.value) < 30) windowEl.value = "60";
      windowLabel.textContent = "Anzeige " + windowEl.value + " s";
    } else {
      windowEl.min = "1";
      windowEl.max = "24";
      windowEl.step = "1";
      if (Number(windowEl.value) > 24 || Number(windowEl.value) < 1) windowEl.value = "1";
      windowLabel.textContent = "Anzeige " + windowEl.value + " h";
    }
  }

  function windowSeconds() {
    if (isLive()) return Number(windowEl.value) || 60;
    return (Number(windowEl.value) || 1) * 3600;
  }

  function updateLabels() {
    syncWindowRange();
    if (mapLabel && mapEl) mapLabel.textContent = "Karte " + mapEl.value + " %";
    if (detailLabel && detailEl) detailLabel.textContent = "Detail " + detailEl.value + " %";
    if (radiusLabel && radiusEl) radiusLabel.textContent = "Radius " + radiusEl.value + " km";
    if (basemap && mapEl) basemap.style.opacity = String(Number(mapEl.value) / 100);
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

  function draw() {
    if (!canvas) return;
    var ctx = canvas.getContext("2d");
    var w = canvas.width;
    var h = canvas.height;
    var cx = w / 2;
    var cy = h / 2;
    var r = Math.min(w, h) * 0.46;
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

    // Sweep
    state.sweep = (state.sweep + 0.012) % (Math.PI * 2);
    var grad = ctx.createConicalGradient
      ? null
      : null;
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
    });

    var nodes = payload.nodes || [];
    var now = Date.now() / 1000;
    var windowS = windowSeconds();
    nodes.forEach(function (n) {
      var p = project(n.lat, n.lon, center, radiusKm, cx, cy, r);
      var age = Math.max(0, now - (n.last_heard || now));
      var fade = isLive() ? Math.max(0.25, 1 - age / Math.max(30, windowS)) : 0.9;
      var color = n.via_mqtt ? mqttColor() : hfColor();
      ctx.globalAlpha = fade;
      if (n.is_router) {
        drawDiamond(ctx, p.x, p.y, 6, hfColor());
      } else {
        ctx.beginPath();
        ctx.arc(p.x, p.y, 3.5, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.fill();
      }
      ctx.globalAlpha = 1;
    });

    // Bot center
    ctx.beginPath();
    ctx.moveTo(cx, cy - 7);
    ctx.lineTo(cx + 6, cy + 5);
    ctx.lineTo(cx - 6, cy + 5);
    ctx.closePath();
    ctx.fillStyle = hfColor();
    ctx.fill();

    ctx.restore();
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
    q.set("live", isLive() ? "1" : "0");
    q.set("window_s", String(windowSeconds()));
    q.set("radius_km", String(radiusEl.value || 75));
    q.set("include_mqtt", mqttEl && mqttEl.checked ? "1" : "0");
    q.set("show_routers", routersEl && routersEl.checked ? "1" : "0");
    q.set("detail", String(detailEl.value || 50));
    return api + "?" + q.toString();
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
        if (basemap && data.map && data.map.tile_ready && data.map.tile_url) {
          basemap.setAttribute("data-tile-url", data.map.tile_url);
          basemap.classList.add("lagebild-basemap--tiles");
        }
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
  }

  function schedulePoll() {
    if (state.pollTimer) clearInterval(state.pollTimer);
    poll();
    state.pollTimer = setInterval(poll, isLive() ? 5000 : 15000);
  }

  ["input", "change"].forEach(function (ev) {
    [modeEl, windowEl, mapEl, detailEl, radiusEl, routersEl, mqttEl].forEach(function (el) {
      if (!el) return;
      el.addEventListener(ev, function () {
        updateLabels();
        if (el === modeEl) syncWindowRange();
        schedulePoll();
      });
    });
  });

  window.addEventListener("resize", resize);
  updateLabels();
  resize();
  schedulePoll();
  state.raf = requestAnimationFrame(draw);

  // Test hooks
  window.__lagebild = {
    windowSeconds: windowSeconds,
    project: project,
    queryUrl: queryUrl,
    syncWindowRange: syncWindowRange,
    getState: function () {
      return state;
    },
  };
})();
