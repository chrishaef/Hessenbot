(function () {
  "use strict";

  const cfgEl = document.getElementById("traceroute-config");
  if (!cfgEl) return;
  const cfg = JSON.parse(cfgEl.textContent || "{}");

  const statusEl = document.getElementById("tr-status");
  const liveEl = document.getElementById("tr-live");
  const historyEl = document.getElementById("tr-history");
  const detailEl = document.getElementById("tr-detail");
  const form = document.getElementById("tr-form");
  const destEl = document.getElementById("tr-dest");
  const destSearchEl = document.getElementById("tr-dest-search");
  const destListEl = document.getElementById("tr-dest-list");
  const destSelectedEl = document.getElementById("tr-dest-selected");
  const channelEl = document.getElementById("tr-channel");
  const ackEl = document.getElementById("tr-ack");

  let nodes = [];
  let nodesLoaded = false;
  let selectedNum = "";
  let selectedLabel = "";

  function escapeHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtTs(ts) {
    if (ts == null) return "—";
    const d = new Date(Number(ts) * 1000);
    if (Number.isNaN(d.getTime())) return "—";
    return d.toLocaleString("de-DE", { hour12: false });
  }

  function setAck(text, isErr) {
    if (!ackEl) return;
    if (!text) {
      ackEl.hidden = true;
      ackEl.textContent = "";
      return;
    }
    ackEl.hidden = false;
    ackEl.textContent = text;
    ackEl.classList.toggle("text-danger", !!isErr);
    ackEl.classList.toggle("text-success", !isErr);
  }

  function fillChannels() {
    if (!channelEl) return;
    channelEl.innerHTML = "";
    (cfg.channels || []).forEach(function (c) {
      const opt = document.createElement("option");
      opt.value = String(c.number);
      opt.textContent = (c.label || ("Kanal " + c.number)) + " (#" + c.number + ")";
      if (Number(c.number) === Number(cfg.defaultChannel)) opt.selected = true;
      channelEl.appendChild(opt);
    });
  }

  function updateSelectedLabel() {
    if (!destSelectedEl) return;
    if (!selectedNum) {
      destSelectedEl.hidden = true;
      destSelectedEl.textContent = "";
      return;
    }
    destSelectedEl.hidden = false;
    destSelectedEl.textContent = "Gewählt: " + (selectedLabel || selectedNum);
  }

  function selectNode(num, label) {
    selectedNum = String(num || "");
    selectedLabel = label || selectedNum;
    if (destEl) destEl.value = selectedNum;
    updateSelectedLabel();
    renderNodeList();
  }

  function renderNodeList() {
    if (!destListEl) return;
    const q = ((destSearchEl && destSearchEl.value) || "").trim().toLowerCase();
    destListEl.innerHTML = "";

    if (!nodesLoaded) {
      const li = document.createElement("li");
      li.className = "mesh-dm-user-empty";
      li.textContent = "NodeDB wird geladen …";
      destListEl.appendChild(li);
      return;
    }

    let shown = 0;
    nodes.forEach(function (n) {
      if (q && (n.search || "").indexOf(q) === -1) return;
      const li = document.createElement("li");
      li.className =
        "mesh-dm-user-item mesh-dm-user-item--nodedb" +
        (String(n.num) === selectedNum ? " is-active" : "");
      li.setAttribute("role", "option");
      li.innerHTML =
        '<span class="mesh-dm-user-name">' +
        escapeHtml(n.label || n.num) +
        '<span class="mesh-dm-user-badge">NodeDB</span></span>' +
        '<span class="mesh-dm-user-preview">' +
        escapeHtml(n.node_id || n.num) +
        "</span>";
      li.addEventListener("click", function () {
        selectNode(n.num, n.label || n.num);
        if (destSearchEl) destSearchEl.value = n.label || n.num;
        setAck("");
      });
      destListEl.appendChild(li);
      shown += 1;
    });

    if (!shown) {
      const li = document.createElement("li");
      li.className = "mesh-dm-user-empty";
      li.textContent = q ? "Kein Treffer in NodeDB" : "Keine Nodes in NodeDB";
      destListEl.appendChild(li);
    }
  }

  function loadNodes() {
    if (!cfg.apiNodes) {
      nodesLoaded = true;
      renderNodeList();
      return;
    }
    const iface = String(cfg.defaultIface || 1);
    const sep = cfg.apiNodes.indexOf("?") >= 0 ? "&" : "?";
    fetch(cfg.apiNodes + sep + "iface=" + encodeURIComponent(iface), {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (data) {
        nodes = (data.nodes || []).map(function (n) {
          return {
            num: String(n.num || ""),
            node_id: n.node_id || "",
            label: n.label || n.short || String(n.num || ""),
            search: String(
              n.search ||
                [n.short, n.long, n.num, n.node_id, n.label].join(" ")
            ).toLowerCase(),
          };
        });
        nodesLoaded = true;
        renderNodeList();
      })
      .catch(function () {
        nodes = [];
        nodesLoaded = true;
        renderNodeList();
      });
  }

  function renderStatus(stats) {
    if (!statusEl) return;
    const s = stats || {};
    const lines = [];
    lines.push(
      "Laufend: " +
        (s.running ? "ja" : "nein") +
        " · Queue: " +
        (s.queue_depth || 0) +
        " · Cooldown: " +
        Math.round(Number(s.cooldown_remaining_s || 0)) +
        "s"
    );
    if (s.current && s.current.dest_label) {
      lines.push("Aktuell: " + s.current.dest_label + " (" + (s.current.source || "?") + ")");
    }
    if (s.last_success_dest) {
      lines.push("Letzter OK: " + s.last_success_dest);
    }
    if (s.last_fail_dest) {
      lines.push(
        "Letzter Fail: " +
          s.last_fail_dest +
          (s.last_fail_reason ? " — " + String(s.last_fail_reason).slice(0, 120) : "")
      );
    }
    lines.push(
      "OK/Fail/Timeouts/Watchdog: " +
        (s.completed_ok || 0) +
        "/" +
        (s.completed_fail || 0) +
        "/" +
        (s.timeouts || 0) +
        "/" +
        (s.watchdog_recoveries || 0)
    );
    statusEl.textContent = lines.join("\n");
    statusEl.style.whiteSpace = "pre-wrap";

    if (liveEl) {
      const parts = [];
      if (s.current) {
        parts.push(
          "Laufend: " +
            (s.current.dest_label || s.current.dest_id) +
            " · src=" +
            (s.current.source || "?")
        );
      }
      (s.queued || []).forEach(function (j, idx) {
        parts.push(
          "Wartend #" +
            (idx + 1) +
            ": " +
            (j.dest_label || j.dest_id) +
            " · src=" +
            (j.source || "?")
        );
      });
      liveEl.textContent = parts.length ? parts.join("\n") : "—";
      liveEl.style.whiteSpace = "pre-wrap";
    }
  }

  function renderHistory(jobs) {
    if (!historyEl) return;
    historyEl.innerHTML = "";
    (jobs || []).forEach(function (j) {
      if (j.status === "queued" || j.status === "running") return;
      const tr = document.createElement("tr");
      const ts = j.ts_finished || j.ts_enqueued;
      tr.innerHTML =
        "<td>" +
        fmtTs(ts) +
        "</td><td>" +
        (j.status || "") +
        "</td><td>" +
        (j.dest_label || j.dest_id || "") +
        "</td><td>" +
        (j.source || "") +
        "</td><td>" +
        (j.fail_reason || "—") +
        '</td><td><button type="button" class="btn btn-link btn-sm p-0 tr-detail-btn">Detail</button></td>';
      const btn = tr.querySelector(".tr-detail-btn");
      if (btn) {
        btn.addEventListener("click", function () {
          if (!detailEl) return;
          detailEl.hidden = false;
          detailEl.textContent = j.result_text || "(kein Ergebnistext)";
        });
      }
      historyEl.appendChild(tr);
    });
  }

  function loadStatus() {
    return fetch(cfg.apiStatus, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) {
        return r.json();
      })
      .then(function (data) {
        if (data && data.ok) renderStatus(data.stats || {});
      })
      .catch(function () {});
  }

  function loadHistory() {
    return fetch(cfg.apiHistory, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) {
        return r.json();
      })
      .then(function (data) {
        if (data && data.ok) renderHistory(data.jobs || []);
      })
      .catch(function () {});
  }

  if (destSearchEl) {
    destSearchEl.addEventListener("input", function () {
      // Typing clears a prior pick unless the query still matches the label.
      if (
        selectedNum &&
        destSearchEl.value.trim().toLowerCase() !== String(selectedLabel || "").toLowerCase()
      ) {
        selectedNum = "";
        selectedLabel = "";
        if (destEl) destEl.value = "";
        updateSelectedLabel();
      }
      renderNodeList();
    });
  }

  if (form) {
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      if (!cfg.canWrite) return;
      const dest = (destEl && destEl.value) || selectedNum || "";
      if (!dest) {
        setAck("Bitte Ziel aus der NodeDB wählen.", true);
        if (destSearchEl) destSearchEl.focus();
        return;
      }
      const body = new URLSearchParams();
      body.set("csrf_token", cfg.csrfToken || "");
      body.set("dest", dest);
      body.set("channel", (channelEl && channelEl.value) || String(cfg.defaultChannel || 0));
      fetch(cfg.apiStart, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/x-www-form-urlencoded",
          Accept: "application/json",
          "X-CSRF-Token": cfg.csrfToken || "",
        },
        body: body.toString(),
      })
        .then(function (r) {
          return r.json().then(function (data) {
            return { status: r.status, data: data };
          });
        })
        .then(function (res) {
          const msg = (res.data && res.data.message) || (res.status >= 400 ? "Fehler" : "OK");
          setAck(msg, !(res.data && res.data.ok));
          loadStatus();
          loadHistory();
        })
        .catch(function () {
          setAck("Anfrage fehlgeschlagen", true);
        });
    });
  }

  fillChannels();
  loadNodes();
  loadStatus();
  loadHistory();
  setInterval(function () {
    loadStatus();
  }, 5000);
  setInterval(function () {
    loadHistory();
  }, 15000);
})();
