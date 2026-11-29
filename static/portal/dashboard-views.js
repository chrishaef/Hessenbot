(function () {
  var STORAGE_KEY = "hessenbot-dash-view";
  var VALID_VIEWS = ["stats", "bbs", "nodedb"];

  function panels() {
    return document.querySelectorAll("[data-dash-panel]");
  }

  function buttons() {
    return document.querySelectorAll(".dash-view-btn[data-dash-view]");
  }

  function normalizeView(view) {
    return VALID_VIEWS.indexOf(view) >= 0 ? view : "stats";
  }

  function resizeCharts() {
    if (typeof Chart === "undefined") return;
    document.querySelectorAll("canvas").forEach(function (canvas) {
      var chart = Chart.getChart(canvas);
      if (chart) chart.resize();
    });
  }

  function refreshButton() {
    return document.getElementById("dash-refresh-btn");
  }

  function currentView() {
    var hash = (window.location.hash || "").replace("#", "");
    if (VALID_VIEWS.indexOf(hash) >= 0) {
      return hash;
    }
    var visible = "stats";
    panels().forEach(function (panel) {
      if (!panel.hidden) {
        visible = panel.getAttribute("data-dash-panel") || "stats";
      }
    });
    if (VALID_VIEWS.indexOf(visible) >= 0) {
      return visible;
    }
    try {
      var stored = localStorage.getItem(STORAGE_KEY);
      if (VALID_VIEWS.indexOf(stored) >= 0) {
        return stored;
      }
    } catch (e) {
      /* ignore */
    }
    return "stats";
  }

  function refreshDashboard() {
    var target = normalizeView(currentView());
    if (target === "stats" && typeof window.hessenbotRefreshKpis === "function") {
      window.hessenbotRefreshKpis();
      return;
    }
    var path = window.location.pathname || "/";
    var nextHash = target === "stats" ? "" : "#" + target;
    var nextUrl = path + nextHash;
    var currentUrl = path + (window.location.hash || "");
    if (currentUrl === nextUrl) {
      window.location.reload();
      return;
    }
    window.location.href = nextUrl;
  }

  function setView(view) {
    var target = normalizeView(view);
    panels().forEach(function (panel) {
      var show = panel.getAttribute("data-dash-panel") === target;
      panel.hidden = !show;
    });
    buttons().forEach(function (btn) {
      var active = btn.getAttribute("data-dash-view") === target;
      btn.classList.toggle("dash-view-btn--active", active);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
    });
    try {
      localStorage.setItem(STORAGE_KEY, target);
    } catch (e) {
      /* ignore */
    }
    if (window.location.pathname === "/" || window.location.pathname === "") {
      var nextHash = target === "stats" ? "" : "#" + target;
      if (window.location.hash !== nextHash) {
        history.replaceState(null, "", window.location.pathname + nextHash);
      }
    }
    window.setTimeout(resizeCharts, 50);
  }

  function viewFromHash() {
    var hash = (window.location.hash || "").replace("#", "");
    return VALID_VIEWS.indexOf(hash) >= 0 ? hash : "stats";
  }

  function init() {
    if (!panels().length) return;
    buttons().forEach(function (btn) {
      btn.addEventListener("click", function () {
        setView(btn.getAttribute("data-dash-view"));
      });
    });
    var refreshBtn = refreshButton();
    if (refreshBtn) {
      refreshBtn.addEventListener("click", function () {
        refreshDashboard();
      });
    }
    window.addEventListener("hashchange", function () {
      setView(viewFromHash());
    });
    setView(viewFromHash());
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
