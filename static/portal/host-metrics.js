/**
 * Admin overview: host CPU % / temp sparklines + live refresh.
 * RAM/Disk gauges; Netz month/total; optional throttle badges; total reset (admin).
 */
(function () {
  "use strict";

  var root = document.getElementById("host-metrics");
  if (!root) return;

  var api = root.getAttribute("data-api") || "/api/admin/host-metrics";
  var resetApi =
    root.getAttribute("data-net-reset-api") || "/api/admin/host-net-reset";
  var bootEl = document.getElementById("host-metrics-bootstrap");
  var pollMs = 5000;
  var lastData = null;
  var csrfToken = root.getAttribute("data-csrf") || "";
  var canReset = root.getAttribute("data-can-reset-net") === "1";
  var resetPanel = root.querySelector("[data-host-net-reset]");
  var resetBusy = false;

  function fmtCpu(v) {
    return v == null || v === "" ? "—" : Number(v).toFixed(1) + " %";
  }
  function fmtTemp(v) {
    return v == null || v === "" ? "—" : Number(v).toFixed(1) + " °C";
  }
  function fmtPct(v) {
    if (v == null || v === "") return "—";
    var n = Number(v);
    if (isNaN(n)) return "—";
    return Math.round(n) + " %";
  }

  function applyGauge(kind, pct) {
    var cards = root.querySelectorAll(".host-metric-tile");
    var card = null;
    cards.forEach(function (el) {
      if (el.querySelector('[data-host="' + kind + '"]')) card = el;
    });
    if (!card) return;
    var fill = card.querySelector("[data-host-gauge-fill]");
    var meter = card.querySelector("[data-host-gauge]");
    var n = pct == null || pct === "" ? null : Number(pct);
    var width = n == null || isNaN(n) ? 0 : Math.max(0, Math.min(100, n));
    if (fill) fill.style.width = width.toFixed(1) + "%";
    if (meter) meter.setAttribute("aria-valuenow", width.toFixed(1));
  }

  function applyNet(data) {
    var net = data.net || {};
    var month = root.querySelector('[data-host="net_month"]');
    if (month) month.textContent = net.month_label || "";
    var totalRates = root.querySelector('[data-host="net_total_rates"]');
    if (totalRates) totalRates.textContent = net.total_label || "";
    var total = root.querySelector('[data-host="net_total"]');
    var onlineWrap = root.querySelector('[data-host="net_online"]');
    var onlineText = root.querySelector('[data-host="net_online_text"]');
    if (onlineWrap) {
      var dot = onlineWrap.querySelector(".status-dot");
      var online = net.online;
      if (dot) {
        dot.classList.remove("status-up", "status-down");
        if (online === true) dot.classList.add("status-up");
        else if (online === false) dot.classList.add("status-down");
      }
      if (onlineText) {
        onlineText.textContent =
          online === true ? "Online" : online === false ? "Offline" : "—";
      }
    }
    if (typeof data.can_reset_net === "boolean") {
      canReset = data.can_reset_net;
      root.setAttribute("data-can-reset-net", canReset ? "1" : "0");
      if (total) {
        total.classList.toggle("host-net-total--resettable", canReset);
        if (canReset) {
          total.setAttribute("role", "button");
          total.setAttribute("tabindex", "0");
        } else {
          total.removeAttribute("role");
          total.removeAttribute("tabindex");
        }
      }
    }
    if (data.csrf_token) {
      csrfToken = data.csrf_token;
      root.setAttribute("data-csrf", csrfToken);
    }
  }

  function applyThrottle(data) {
    var spark = root.querySelector("[data-host-cpu-spark]");
    if (!spark) return;
    var row = spark.querySelector('[data-host="throttle"]');
    var throttle = data.throttle || {};
    var active = throttle.active || [];
    var occurred = throttle.occurred || [];
    if (!active.length && !occurred.length) {
      if (row) row.remove();
      return;
    }
    if (!row) {
      row = document.createElement("div");
      row.className = "host-throttle-row";
      row.setAttribute("data-host", "throttle");
      var canvas = spark.querySelector("canvas");
      if (canvas) spark.insertBefore(row, canvas);
      else spark.appendChild(row);
    }
    var html = "";
    active.forEach(function (label) {
      html +=
        '<span class="host-throttle-badge host-throttle-badge--now">' +
        label +
        "</span>";
    });
    occurred.forEach(function (label) {
      if (active.indexOf(label) >= 0) return;
      html +=
        '<span class="host-throttle-badge host-throttle-badge--boot">' +
        label +
        " · seit Boot</span>";
    });
    row.innerHTML = html;
  }

  function applyText(data) {
    var map = {
      uptime: data.uptime_compact || data.uptime,
      memory: data.memory,
      disk: data.disk,
      memory_pct: fmtPct(data.memory_pct),
      disk_pct: fmtPct(data.disk_pct),
      cpu_pct: fmtCpu(data.cpu_pct),
      cpu_temp_c: fmtTemp(data.cpu_temp_c),
    };
    Object.keys(map).forEach(function (key) {
      var el = root.querySelector('[data-host="' + key + '"]');
      if (el && map[key] != null) el.textContent = map[key];
    });
    applyGauge("memory", data.memory_pct);
    applyGauge("disk", data.disk_pct);
    applyNet(data);
    applyThrottle(data);
  }

  function sparkColor() {
    var dark =
      document.documentElement.getAttribute("data-bs-theme") === "dark";
    return dark ? "#75b798" : "#198754";
  }

  function drawSpark(canvas, values, fixedMin, fixedMax) {
    if (!canvas || !canvas.getContext) return;
    var dpr = window.devicePixelRatio || 1;
    var cssW = canvas.clientWidth || 320;
    var cssH = canvas.clientHeight || 48;
    canvas.width = Math.max(1, Math.floor(cssW * dpr));
    canvas.height = Math.max(1, Math.floor(cssH * dpr));
    var ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);

    var nums = (values || []).filter(function (v) {
      return typeof v === "number" && !isNaN(v);
    });
    if (nums.length < 2) {
      ctx.fillStyle = "rgba(108,117,125,0.45)";
      ctx.font = "11px system-ui,sans-serif";
      ctx.fillText("Verlauf wird aufgebaut …", 4, cssH / 2 + 4);
      return;
    }

    var min = fixedMin != null ? fixedMin : Math.min.apply(null, nums);
    var max = fixedMax != null ? fixedMax : Math.max.apply(null, nums);
    if (max - min < 1e-6) {
      min -= 1;
      max += 1;
    }
    var pad = 3;
    var w = cssW - pad * 2;
    var h = cssH - pad * 2;
    var color = sparkColor();

    ctx.beginPath();
    nums.forEach(function (v, i) {
      var x = pad + (i / (nums.length - 1)) * w;
      var y = pad + h - ((v - min) / (max - min)) * h;
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.75;
    ctx.lineJoin = "round";
    ctx.stroke();

    ctx.lineTo(pad + w, pad + h);
    ctx.lineTo(pad, pad + h);
    ctx.closePath();
    if (color.charAt(0) === "#") {
      var hex = color.slice(1);
      var r = parseInt(hex.slice(0, 2), 16);
      var g = parseInt(hex.slice(2, 4), 16);
      var b = parseInt(hex.slice(4, 6), 16);
      ctx.fillStyle = "rgba(" + r + "," + g + "," + b + ",0.12)";
    } else {
      ctx.fillStyle = "rgba(25,135,84,0.12)";
    }
    ctx.fill();
  }

  function render(data) {
    lastData = data;
    applyText(data);
    var hist = data.history || [];
    var cpuVals = hist.map(function (h) {
      return h.cpu_pct;
    });
    var tempVals = hist.map(function (h) {
      return h.cpu_temp_c;
    });
    drawSpark(root.querySelector('[data-spark="cpu_pct"]'), cpuVals, 0, 100);
    var tNums = tempVals.filter(function (v) {
      return typeof v === "number";
    });
    var tMin = tNums.length ? Math.min.apply(null, tNums) - 2 : 0;
    var tMax = tNums.length ? Math.max.apply(null, tNums) + 2 : 100;
    drawSpark(
      root.querySelector('[data-spark="cpu_temp_c"]'),
      tempVals,
      tMin,
      tMax
    );
  }

  function hideReset() {
    if (resetPanel) resetPanel.hidden = true;
  }

  function showReset() {
    if (!canReset || !resetPanel) return;
    resetPanel.hidden = false;
  }

  function doReset() {
    if (!canReset || resetBusy) return;
    resetBusy = true;
    fetch(resetApi, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/json",
        "X-CSRF-Token": csrfToken || "",
      },
      body: JSON.stringify({ csrf_token: csrfToken || "" }),
    })
      .then(function (r) {
        return r.json().then(function (data) {
          return { ok: r.ok, data: data };
        });
      })
      .then(function (res) {
        hideReset();
        if (!res.ok || !res.data || !res.data.ok) return;
        if (lastData && res.data.net) {
          lastData.net = Object.assign({}, lastData.net || {}, res.data.net);
          applyNet(lastData);
        } else {
          poll();
        }
      })
      .catch(function () {})
      .finally(function () {
        resetBusy = false;
      });
  }

  function poll() {
    fetch(api, {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(render)
      .catch(function () {});
  }

  var totalEl = root.querySelector('[data-host="net_total"]');
  if (totalEl) {
    totalEl.addEventListener("click", function () {
      if (!canReset) return;
      showReset();
    });
    totalEl.addEventListener("keydown", function (ev) {
      if (!canReset) return;
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        showReset();
      }
    });
  }
  if (resetPanel) {
    var confirmBtn = resetPanel.querySelector("[data-net-reset-confirm]");
    var cancelBtn = resetPanel.querySelector("[data-net-reset-cancel]");
    if (confirmBtn) confirmBtn.addEventListener("click", doReset);
    if (cancelBtn) cancelBtn.addEventListener("click", hideReset);
  }

  try {
    if (bootEl && bootEl.textContent) {
      var boot = JSON.parse(bootEl.textContent);
      if (boot.sample_sec) {
        pollMs = Math.max(3000, Number(boot.sample_sec) * 1000);
      }
      if (boot.csrf_token) csrfToken = boot.csrf_token;
      if (typeof boot.can_reset_net === "boolean") canReset = boot.can_reset_net;
      render(boot);
    }
  } catch (e) {}

  setInterval(poll, pollMs);
  window.addEventListener("resize", function () {
    if (lastData) render(lastData);
  });
})();
