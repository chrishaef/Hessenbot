/**
 * Client-side column sorting for NodeDB tables (public dashboard + admin).
 * Favorites-on-top remains the server default until a column sort is active;
 * then rows sort purely by that column (empty/unknown values last).
 * Sort state is kept in memory per table id so live refreshes can re-apply it.
 */
(function () {
  "use strict";

  var state = (window.hessenbotNodedbSortState = window.hessenbotNodedbSortState || {});

  function tableId(table) {
    return table.getAttribute("data-nodedb-table") || "default";
  }

  function sortValue(tr, col) {
    return tr.getAttribute("data-s-" + col) || "";
  }

  function compareValues(a, b, type, dir) {
    var aEmpty = a === "";
    var bEmpty = b === "";
    if (aEmpty && bEmpty) {
      return 0;
    }
    if (aEmpty) {
      return 1;
    }
    if (bEmpty) {
      return -1;
    }
    var cmp = 0;
    if (type === "num") {
      var na = Number(a);
      var nb = Number(b);
      if (!isNaN(na) && !isNaN(nb)) {
        cmp = na < nb ? -1 : na > nb ? 1 : 0;
      } else {
        cmp = a < b ? -1 : a > b ? 1 : 0;
      }
    } else {
      cmp = a < b ? -1 : a > b ? 1 : 0;
    }
    return dir === "desc" ? -cmp : cmp;
  }

  function applySort(table, col, dir) {
    var type = "text";
    var headers = table.querySelectorAll("thead th.nodedb-sortable");
    headers.forEach(function (th) {
      var active = th.getAttribute("data-sort-col") === col;
      th.setAttribute("aria-sort", active ? (dir === "asc" ? "ascending" : "descending") : "none");
      th.classList.toggle("is-sorted", active);
      th.classList.toggle("is-sorted-asc", active && dir === "asc");
      th.classList.toggle("is-sorted-desc", active && dir === "desc");
      if (active) {
        type = th.getAttribute("data-sort-type") || "text";
      }
    });

    var tbody = table.tBodies[0];
    if (!tbody) {
      return;
    }
    var emptyRows = [];
    var dataRows = [];
    Array.prototype.forEach.call(tbody.children, function (tr) {
      if (tr.classList.contains("nodedb-search-empty")) {
        emptyRows.push(tr);
      } else if (tr.hasAttribute("data-search") || tr.hasAttribute("data-s-" + col) || tr.id) {
        dataRows.push(tr);
      } else {
        dataRows.push(tr);
      }
    });
    dataRows.sort(function (ra, rb) {
      return compareValues(sortValue(ra, col), sortValue(rb, col), type, dir);
    });
    dataRows.forEach(function (tr) {
      tbody.appendChild(tr);
    });
    emptyRows.forEach(function (tr) {
      tbody.appendChild(tr);
    });
  }

  function clearSortUi(table) {
    table.querySelectorAll("thead th.nodedb-sortable").forEach(function (th) {
      th.setAttribute("aria-sort", "none");
      th.classList.remove("is-sorted", "is-sorted-asc", "is-sorted-desc");
    });
  }

  function restore(table) {
    var saved = state[tableId(table)];
    if (!saved || !saved.col) {
      clearSortUi(table);
      return;
    }
    applySort(table, saved.col, saved.dir === "asc" ? "asc" : "desc");
  }

  function onHeaderActivate(table, th) {
    var col = th.getAttribute("data-sort-col");
    if (!col) {
      return;
    }
    var id = tableId(table);
    var prev = state[id] || {};
    var dir = "asc";
    if (prev.col === col && prev.dir === "asc") {
      dir = "desc";
    }
    state[id] = { col: col, dir: dir };
    applySort(table, col, dir);
  }

  function initTable(table) {
    if (table.getAttribute("data-nodedb-sort-init")) {
      restore(table);
      return;
    }
    table.setAttribute("data-nodedb-sort-init", "1");
    table.querySelectorAll("thead th.nodedb-sortable").forEach(function (th) {
      var btn = th.querySelector(".nodedb-sort-btn") || th;
      btn.addEventListener("click", function (ev) {
        ev.preventDefault();
        onHeaderActivate(table, th);
      });
    });
    restore(table);
  }

  function boot(root) {
    (root || document).querySelectorAll("table.nodes-table").forEach(function (table) {
      if (table.querySelector("thead th.nodedb-sortable")) {
        initTable(table);
      }
    });
  }

  window.hessenbotNodedbSortInit = boot;

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      boot();
    });
  } else {
    boot();
  }
})();
