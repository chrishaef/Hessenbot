/**
 * Admin overview: live LoRa / MQTT KPI tiles + optional TX/MQTT toggles.
 */
(function () {
  "use strict";

  var root = document.getElementById("link-status");
  if (!root) return;

  var api = root.getAttribute("data-api") || "/api/admin/link-status";
  var controlApi =
    root.getAttribute("data-control-api") || "/api/admin/link-control";
  var canControl = root.getAttribute("data-can-control") === "1";
  var rows = root.querySelector("[data-link-rows]");
  var errEl = root.querySelector("[data-link-error]");
  var pollMs = 5000;
  var busy = false;

  function setError(msg) {
    if (!errEl) return;
    errEl.textContent = msg || "";
    errEl.hidden = !msg;
  }

  function bindSwitches() {
    if (!rows || !canControl) return;
    rows.querySelectorAll(".link-control-switch").forEach(function (el) {
      if (el._bound) return;
      el._bound = true;
      el.addEventListener("change", onSwitch);
    });
  }

  function onSwitch(ev) {
    var el = ev.target;
    var kind = el.getAttribute("data-link-control");
    if (!kind || busy) {
      ev.preventDefault();
      return;
    }
    busy = true;
    el.disabled = true;
    setError("");
    fetch(controlApi, {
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
        el.disabled = false;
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
        if (rows && typeof data.html === "string" && !busy) {
          rows.innerHTML = data.html;
          bindSwitches();
        }
        if (!busy) setError("");
      })
      .catch(function () {
        if (!busy) setError("Statusabfrage fehlgeschlagen.");
      });
  }

  bindSwitches();
  setInterval(function () {
    poll(false);
  }, pollMs);
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) poll(false);
  });
})();
