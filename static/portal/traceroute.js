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
  const ifaceEl = document.getElementById("tr-iface");
  const channelEl = document.getElementById("tr-channel");
  const ackEl = document.getElementById("tr-ack");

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

  function fillSelects() {
    if (ifaceEl) {
      ifaceEl.innerHTML = "";
      (cfg.ifaces || []).forEach(function (i) {
        const opt = document.createElement("option");
        opt.value = String(i.id);
        opt.textContent = i.label || ("Interface " + i.id);
        if (Number(i.id) === Number(cfg.defaultIface)) opt.selected = true;
        ifaceEl.appendChild(opt);
      });
    }
    if (channelEl) {
      channelEl.innerHTML = "";
      (cfg.channels || []).forEach(function (c) {
        const opt = document.createElement("option");
        opt.value = String(c.number);
        opt.textContent = (c.label || ("Kanal " + c.number)) + " (#" + c.number + ")";
        if (Number(c.number) === Number(cfg.defaultChannel)) opt.selected = true;
        channelEl.appendChild(opt);
      });
    }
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

  if (form) {
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      if (!cfg.canWrite) return;
      const body = new URLSearchParams();
      body.set("csrf_token", cfg.csrfToken || "");
      body.set("dest", (destEl && destEl.value) || "");
      body.set("iface", (ifaceEl && ifaceEl.value) || String(cfg.defaultIface || 1));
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

  fillSelects();
  loadStatus();
  loadHistory();
  setInterval(function () {
    loadStatus();
  }, 5000);
  setInterval(function () {
    loadHistory();
  }, 15000);
})();
