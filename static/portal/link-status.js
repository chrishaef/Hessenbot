/**
 * Admin overview: live LoRa / MQTT KPI tiles + System-section TX/MQTT toggles.
 *
 * Script may appear in #link-status (above Host) while the switches live in
 * #link-controls (System, below Host). Bind only after the full document is
 * parsed so those switches exist.
 */
(function () {
  "use strict";

  var root = document.getElementById("link-status");
  if (!root) return;

  var api = root.getAttribute("data-api") || "/api/admin/link-status";
  var pollMs = 5000;
  var busy = false;
  var started = false;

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
    fetch(controlApi(), {
      method: "POST",
      credentials: "same-origin",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ control: kind, enabled: !!el.checked }),
    })
      .then(function (r) {
        return r.json().then(function (data) {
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

  function poll(force) {
    if (document.hidden && !force) return Promise.resolve();
    return fetch(api, {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (data) {
        var rows = rowsEl();
        if (rows && typeof data.html === "string" && !busy) {
          rows.innerHTML = data.html;
        }
        bindSwitches();
        if (!busy) {
          syncSwitches(data.controls);
          setError("");
        }
      })
      .catch(function () {
        if (!busy) setError("Statusabfrage fehlgeschlagen.");
      });
  }

  function start() {
    if (started) return;
    started = true;
    bindSwitches();
    setInterval(function () {
      poll(false);
    }, pollMs);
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
})();
