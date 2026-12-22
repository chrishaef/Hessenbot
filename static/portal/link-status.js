/**
 * Admin overview: live LoRa / MQTT KPI tiles + System-section TX/MQTT toggles.
 *
 * Script may appear in #link-status (above Host) while the switches live in
 * #link-controls (System, below Host). Bind only after the full document is
 * parsed so those switches exist.
 *
 * Transient web downtime (e.g. mesh_bot restart during Admin CP update) is
 * retried silently; "Statusabfrage fehlgeschlagen" only after a long gap.
 */
(function (exports) {
  "use strict";

  var POLL_MS = 5000;
  var ERROR_AFTER_MS = 90 * 1000;

  function shouldShowStatusError(lastOkAt, nowMs, limitMs) {
    var last = Number(lastOkAt) || 0;
    var now = Number(nowMs) || 0;
    var limit = Number(limitMs);
    if (!isFinite(limit) || limit <= 0) limit = ERROR_AFTER_MS;
    if (!last) return now - 0 >= limit;
    return now - last >= limit;
  }

  exports.shouldShowStatusError = shouldShowStatusError;
  exports.ERROR_AFTER_MS = ERROR_AFTER_MS;
  exports.POLL_MS = POLL_MS;

  if (typeof document === "undefined") return;

  var root = document.getElementById("link-status");
  if (!root) return;

  var api = root.getAttribute("data-api") || "/api/admin/link-status";
  var pollMs = POLL_MS;
  var busy = false;
  var started = false;
  var lastOkAt = Date.now();
  var pollTimer = null;
  var failDelay = pollMs;

  function controlsRoot() {
    return document.getElementById("link-controls");
  }

  function controlApi() {
    var cr = controlsRoot();
    return (
      (cr && cr.getAttribute("data-control-api")) ||
      root.getAttribute("data-control-api") ||
      "/api/admin/link-control"
    );
  }

  function canControl() {
    var cr = controlsRoot();
    return (
      (cr && cr.getAttribute("data-can-control") === "1") ||
      root.getAttribute("data-can-control") === "1"
    );
  }

  function errEl() {
    var cr = controlsRoot();
    return (
      (cr && cr.querySelector("[data-link-control-error]")) ||
      root.querySelector("[data-link-error]")
    );
  }

  function rowsEl() {
    return root.querySelector("[data-link-rows]");
  }

  function setError(msg) {
    var el = errEl();
    if (!el) return;
    el.textContent = msg || "";
    el.hidden = !msg;
  }

  function switchEls() {
    var scope = controlsRoot() || root;
    return scope.querySelectorAll(".link-control-switch");
  }

  function bindSwitches() {
    if (!canControl()) return;
    switchEls().forEach(function (el) {
      if (el._bound) return;
      el._bound = true;
      el.addEventListener("change", onSwitch);
    });
  }

  function syncSwitches(controls) {
    if (!controls || typeof controls !== "object") return;
    var map = {
      lora_tx: controls.lora_tx_enabled,
      mqtt: controls.mqtt_enabled,
    };
    var allow = canControl();
    switchEls().forEach(function (el) {
      var kind = el.getAttribute("data-link-control");
      if (!(kind in map)) return;
      var enabled = map[kind];
      var known = enabled !== null && enabled !== undefined;
      el.disabled = !(allow && known) || busy;
      if (!busy) {
        el.checked = enabled === true;
      }
    });
  }

  function csrfToken() {
    var cr = controlsRoot();
    var fromCtrl = cr && cr.getAttribute("data-csrf");
    if (fromCtrl) return fromCtrl;
    var fromRoot = root.getAttribute("data-csrf");
    if (fromRoot) return fromRoot;
    if (window.hbCsrf && typeof window.hbCsrf.getToken === "function") {
      return window.hbCsrf.getToken() || "";
    }
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? String(meta.getAttribute("content") || "") : "";
  }

  function rememberCsrf(token) {
    if (!token) return;
    root.setAttribute("data-csrf", token);
    var cr = controlsRoot();
    if (cr) cr.setAttribute("data-csrf", token);
    var meta = document.querySelector('meta[name="csrf-token"]');
    if (meta) meta.setAttribute("content", token);
  }

  function onSwitch(ev) {
    var el = ev.target;
    var kind = el.getAttribute("data-link-control");
    if (!kind || busy) {
      ev.preventDefault();
      if (kind && busy) el.checked = !el.checked;
      return;
    }
    busy = true;
    el.disabled = true;
    setError("");
    var token = csrfToken();
    fetch(controlApi(), {
      method: "POST",
      credentials: "same-origin",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/json",
        "X-CSRF-Token": token || "",
      },
      body: JSON.stringify({
        control: kind,
        enabled: !!el.checked,
        csrf_token: token || "",
      }),
    })
      .then(function (r) {
        return r.text().then(function (text) {
          var data = null;
          if (text) {
            try {
              data = JSON.parse(text);
            } catch (_e) {
              data = null;
            }
          }
          return { ok: r.ok, data: data };
        });
      })
      .then(function (res) {
        if (!res.ok || !res.data || !res.data.ok) {
          el.checked = !el.checked;
          setError(
            (res.data && (res.data.error || res.data.message)) ||
              "Schalten fehlgeschlagen."
          );
        }
        return poll(true);
      })
      .catch(function () {
        el.checked = !el.checked;
        setError("Schalten fehlgeschlagen.");
      })
      .finally(function () {
        busy = false;
        bindSwitches();
      });
  }

  function scheduleNext(ms) {
    if (pollTimer) clearTimeout(pollTimer);
    pollTimer = setTimeout(function () {
      poll(false);
    }, ms);
  }

  function poll(force) {
    if (document.hidden && !force) {
      scheduleNext(failDelay);
      return Promise.resolve();
    }
    return fetch(api, {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.text().then(function (text) {
          var data = null;
          if (text) {
            try {
              data = JSON.parse(text);
            } catch (_e) {
              throw new Error("bad json");
            }
          }
          if (!data) throw new Error("empty");
          return data;
        });
      })
      .then(function (data) {
        lastOkAt = Date.now();
        failDelay = pollMs;
        if (data && data.csrf_token) rememberCsrf(data.csrf_token);
        var rows = rowsEl();
        if (rows && typeof data.html === "string" && !busy) {
          rows.innerHTML = data.html;
        }
        bindSwitches();
        if (!busy) {
          syncSwitches(data.controls);
          setError("");
        }
        scheduleNext(pollMs);
      })
      .catch(function () {
        if (!busy) {
          if (shouldShowStatusError(lastOkAt, Date.now(), ERROR_AFTER_MS)) {
            setError("Statusabfrage fehlgeschlagen.");
          }
        }
        failDelay = Math.min(15000, Math.round(failDelay * 1.5));
        scheduleNext(failDelay);
      });
  }

  function start() {
    if (started) return;
    started = true;
    bindSwitches();
    poll(true);
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) poll(false);
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    // Blocking script mid-parse: #link-controls may still be below — wait a tick.
    setTimeout(start, 0);
  }
})(
  typeof module !== "undefined" && module.exports
    ? module.exports
    : typeof window !== "undefined"
      ? (window.hbLinkStatus = window.hbLinkStatus || {})
      : {}
);
