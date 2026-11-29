/**
 * Public statistics page: live-refresh of KPI tiles, cards, lists and charts via fetch
 * (no full page reload). Only the active view (stats | bbs | nodedb) is polled, and only
 * while the tab is visible. Elements are replaced only when their rendered HTML changed.
 */
(function () {
  "use strict";

  var root = document.getElementById("dash-live-root");
  if (!root) return;

  var api = root.getAttribute("data-api") || "/api/public/dashboard-live";
  var pollMs = 15000;
  var inflight = false;

  function activeView() {
    var view = "stats";
    root.querySelectorAll("[data-dash-panel]").forEach(function (panel) {
      if (!panel.hidden) view = panel.getAttribute("data-dash-panel") || "stats";
    });
    return view;
  }

  function parseFragment(html) {
    var tpl = document.createElement("template");
    tpl.innerHTML = html;
    return tpl;
  }

  // Serialized DOM minus client-side state (Chart.js canvas sizing, NodeDB search "hidden" rows).
  function signature(node) {
    var clone = node.cloneNode(true);
    clone.querySelectorAll("canvas").forEach(function (c) {
      ["style", "width", "height"].forEach(function (a) {
        c.removeAttribute(a);
      });
    });
    clone.querySelectorAll("tr[hidden]").forEach(function (tr) {
      tr.removeAttribute("hidden");
    });
    clone.querySelectorAll(".nodedb-search-input").forEach(function (i) {
      i.removeAttribute("value");
    });
    clone.querySelectorAll(".nodedb-search-count").forEach(function (c) {
      c.textContent = "";
    });
    return clone.innerHTML;
  }

  function updateTile(key, html) {
    var el = root.querySelector('[data-kpi="' + key + '"]');
    if (!el || typeof html !== "string") return;
    var next = parseFragment(html).content.firstElementChild;
    if (!next || next.outerHTML === el.outerHTML) return;
    el.replaceWith(next);
  }

  function updateSection(key, html) {
    var el = root.querySelector('[data-live-section="' + key + '"]');
    if (!el || typeof html !== "string") return;
    var holder = document.createElement("div");
    holder.appendChild(parseFragment(html).content.cloneNode(true));
    if (signature(holder) === signature(el)) return;

    var input = el.querySelector(".nodedb-search-input");
    var query = input ? input.value : "";
    var hadFocus = !!input && document.activeElement === input;

    if (window.hessenbotCharts) window.hessenbotCharts.destroyIn(el);
    el.innerHTML = html;

    if (window.hessenbotNodedbSearchInit) {
      window.hessenbotNodedbSearchInit(el);
      var fresh = el.querySelector(".nodedb-search-input");
      if (fresh && query) {
        fresh.value = query;
        fresh.dispatchEvent(new Event("input", { bubbles: true }));
      }
      if (fresh && hadFocus) fresh.focus();
    }
  }

  function apply(data) {
    if (!data) return;
    var tiles = data.tiles || {};
    Object.keys(tiles).forEach(function (key) {
      updateTile(key, tiles[key]);
    });
    var sections = data.sections || {};
    Object.keys(sections).forEach(function (key) {
      updateSection(key, sections[key]);
    });
    if (data.charts && window.hessenbotCharts) window.hessenbotCharts.sync(data.charts);
  }

  function refresh() {
    if (inflight) return;
    inflight = true;
    fetch(api + "?view=" + encodeURIComponent(activeView()), {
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
        /* keep the last rendered content */
      })
      .then(function () {
        inflight = false;
      });
  }

  function poll() {
    if (!document.hidden) refresh();
  }

  setInterval(poll, pollMs);
  document.addEventListener("visibilitychange", poll);
  var seenView = null;
  document.addEventListener("hessenbot:dash-view", function (ev) {
    var view = ev.detail && ev.detail.view;
    var changed = seenView !== null && view !== seenView;
    seenView = view;
    if (changed) window.setTimeout(poll, 100);
  });
})();
