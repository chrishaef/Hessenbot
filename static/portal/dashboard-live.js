/**
 * Public statistics page: refresh KPI tiles via fetch (no full page reload).
 * Polls /api/public/kpi-tiles while the tab is visible and the stats view is shown;
 * the "Aktualisieren" button on the stats view triggers an immediate refresh.
 */
(function () {
  "use strict";

  var grid = document.getElementById("dash-kpi-grid");
  if (!grid) return;

  var api = grid.getAttribute("data-api") || "/api/public/kpi-tiles";
  var pollMs = 15000;
  var last = {};
  var inflight = false;
  var btn = document.getElementById("dash-refresh-btn");

  function statsVisible() {
    var panel = grid.closest("[data-dash-panel]");
    return !panel || !panel.hidden;
  }

  function apply(data) {
    var tiles = (data && data.tiles) || {};
    Object.keys(tiles).forEach(function (key) {
      var html = tiles[key];
      if (typeof html !== "string" || last[key] === html) return;
      var el = grid.querySelector('[data-kpi="' + key + '"]');
      if (!el) return;
      var tpl = document.createElement("template");
      tpl.innerHTML = html;
      var next = tpl.content.firstElementChild;
      if (!next) return;
      el.replaceWith(next);
      last[key] = html;
    });
    var stand = document.getElementById("dash-stand-time");
    if (stand && data && data.stand) stand.textContent = data.stand;
  }

  function refresh() {
    if (inflight) return Promise.resolve();
    inflight = true;
    if (btn) btn.disabled = true;
    return fetch(api, {
      credentials: "same-origin",
      cache: "no-store",
      headers: { Accept: "application/json" },
    })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(apply)
      .catch(function () {
        /* keep the last rendered tiles */
      })
      .then(function () {
        inflight = false;
        if (btn) btn.disabled = false;
      });
  }

  function poll() {
    if (document.hidden || !statsVisible()) return;
    refresh();
  }

  window.hessenbotRefreshKpis = refresh;
  setInterval(poll, pollMs);
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) poll();
  });
})();
