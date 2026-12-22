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
  const channelEl = document.getElementById("tr-channel");
  const ackEl = document.getElementById("tr-ack");

  let nodes = [];
  let nodesLoaded = false;
  let selectedNum = "";
  let selectedLabel = "";
  let listOpen = false;
  let blurTimer = null;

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

  function setListOpen(open) {
    listOpen = !!open;
    if (!destListEl) return;
    destListEl.hidden = !listOpen;
    destListEl.classList.toggle("is-open", listOpen);
    if (destSearchEl) {
      destSearchEl.setAttribute("aria-expanded", listOpen ? "true" : "false");
    }
  }

  function selectNode(num, label) {
    selectedNum = String(num || "");
    selectedLabel = label || selectedNum;
    if (destEl) destEl.value = selectedNum;
    setListOpen(false);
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
      li.addEventListener("mousedown", function (ev) {
        // Keep focus handling from closing before click registers.
        ev.preventDefault();
      });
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

  function metricCard(label, valueHtml, subHtml, extraClass) {
    const card = document.createElement("div");
    card.className =
      "metric-card metric-card-sm tr-metric" + (extraClass ? " " + extraClass : "");
    const lab = document.createElement("div");
    lab.className = "metric-label";
    lab.textContent = label;
    card.appendChild(lab);
    const val = document.createElement("div");
    val.className = "metric-value metric-value-sm tr-metric-value";
    if (typeof valueHtml === "string") {
      val.textContent = valueHtml;
    } else if (valueHtml) {
      val.appendChild(valueHtml);
    } else {
      val.textContent = "—";
    }
    card.appendChild(val);
    if (subHtml) {
      const sub = document.createElement("div");
      sub.className = "metric-label metric-sub tr-metric-sub";
      if (typeof subHtml === "string") {
        sub.textContent = subHtml;
      } else {
        sub.appendChild(subHtml);
      }
      card.appendChild(sub);
    }
    return card;
  }

  function statusDot(running) {
    const wrap = document.createElement("span");
    wrap.className = "metric-value--status tr-metric-running";
    const dot = document.createElement("span");
    dot.className = "status-dot " + (running ? "status-up" : "status-down");
    dot.setAttribute("aria-hidden", "true");
    const text = document.createElement("span");
    text.className = "metric-status-text";
    text.textContent = running ? "ja" : "nein";
    wrap.appendChild(dot);
    wrap.appendChild(text);
    return wrap;
  }

  function renderStatus(stats) {
    if (!statusEl) return;
    const s = stats || {};
    const running = !!s.running;
    const cooldown = Math.round(Number(s.cooldown_remaining_s || 0));
    const currentLabel =
      s.current && (s.current.dest_label || s.current.dest_id)
        ? String(s.current.dest_label || s.current.dest_id)
        : "";

    statusEl.innerHTML = "";
    statusEl.appendChild(
      metricCard(
        "Laufend",
        statusDot(running),
        currentLabel || null,
        "tr-metric--status"
      )
    );
    statusEl.appendChild(
      metricCard("Queue", String(s.queue_depth || 0), null, "tr-metric--queue")
    );
    statusEl.appendChild(
      metricCard(
        "Cooldown",
        String(cooldown) + "s",
        null,
        "tr-metric--cooldown"
      )
    );
    statusEl.appendChild(
      metricCard(
        "OK",
        String(s.completed_ok || 0),
        s.last_success_dest ? "zuletzt " + s.last_success_dest : null,
        "tr-metric--ok"
      )
    );
    statusEl.appendChild(
      metricCard(
        "Fail",
        String(s.completed_fail || 0),
        s.last_fail_dest
          ? "zuletzt " +
              s.last_fail_dest +
              (s.last_fail_reason
                ? " — " + String(s.last_fail_reason).slice(0, 48)
                : "")
          : null,
        "tr-metric--fail"
      )
    );
    statusEl.appendChild(
      metricCard(
        "Timeouts",
        String(s.timeouts || 0),
        (s.watchdog_recoveries || 0) > 0
          ? "Watchdog " + String(s.watchdog_recoveries || 0)
          : null,
        "tr-metric--timeouts"
      )
    );

    if (liveEl) {
      liveEl.innerHTML = "";
      const items = [];
      if (s.current) {
        items.push({
          kind: "running",
          label: s.current.dest_label || s.current.dest_id || "?",
          source: s.current.source || "?",
        });
      }
      (s.queued || []).forEach(function (j, idx) {
        items.push({
          kind: "queued",
          label: j.dest_label || j.dest_id || "?",
          source: j.source || "?",
          idx: idx + 1,
        });
      });
      if (!items.length) {
        liveEl.textContent = "—";
        liveEl.classList.add("text-muted");
        return;
      }
      liveEl.classList.remove("text-muted");
      const list = document.createElement("ul");
      list.className = "tr-live-list";
      items.forEach(function (it) {
        const li = document.createElement("li");
        li.className = "tr-live-item tr-live-item--" + it.kind;
        const badge = document.createElement("span");
        badge.className = "tr-live-badge";
        badge.textContent = it.kind === "running" ? "Laufend" : "Wartend #" + it.idx;
        const name = document.createElement("span");
        name.className = "tr-live-name";
        name.textContent = it.label;
        const src = document.createElement("span");
        src.className = "tr-live-src text-muted";
        src.textContent = it.source;
        li.appendChild(badge);
        li.appendChild(name);
        li.appendChild(src);
        list.appendChild(li);
      });
      liveEl.appendChild(list);
    }
  }

  /** Inline LoRa/MQTT logos (same assets as Mesh-DM / KPI). */
  function transportLogoBadge(kind, title) {
    const el = document.createElement("span");
    el.className = "mesh-via-logo mesh-via-logo--" + kind;
    el.title = title || "";
    ["", "-dark"].forEach(function (suffix) {
      const img = document.createElement("img");
      img.className =
        "mesh-via-logo-img mesh-via-logo-img--" + (suffix ? "dark" : "light");
      img.src =
        "/static/portal/" +
        kind +
        "-logo" +
        suffix +
        ".png?v=" +
        (kind === "lora" ? "2" : "1");
      img.alt = "";
      img.decoding = "async";
      el.appendChild(img);
    });
    return el;
  }

  function transportLogoBadges(transport) {
    const wrap = document.createElement("span");
    wrap.className = "mesh-via-logos";
    if (transport === "mqtt") {
      wrap.appendChild(transportLogoBadge("mqtt", "Pfad über MQTT"));
      return wrap;
    }
    if (transport === "lora") {
      wrap.appendChild(transportLogoBadge("lora", "Pfad über Funk (LoRa)"));
      return wrap;
    }
    if (transport === "both") {
      wrap.title = "Gemischt: LoRa und MQTT";
      wrap.appendChild(transportLogoBadge("lora", "Funk (LoRa)"));
      wrap.appendChild(transportLogoBadge("mqtt", "MQTT"));
      return wrap;
    }
    wrap.textContent = "—";
    wrap.className = "text-muted";
    return wrap;
  }

  function hopCountLabel(n) {
    if (n == null || n === "") return "—";
    const v = Number(n);
    if (Number.isNaN(v)) return "—";
    if (v === 0) return "0 Hops";
    return v + (v === 1 ? " Hop" : " Hops");
  }

  function renderPathCell(job) {
    const cell = document.createElement("td");
    cell.className = "tr-path-cell";
    const logos = transportLogoBadges(job.transport);
    cell.appendChild(logos);
    const hops = document.createElement("span");
    hops.className = "tr-hop-badge";
    hops.textContent = hopCountLabel(job.hop_count);
    cell.appendChild(hops);
    return cell;
  }

  function renderNodeBadge(node) {
    const el = document.createElement("span");
    el.className = "tr-node-badge";
    el.title = (node && node.label) || "";
    const short = document.createElement("span");
    short.className = "tr-node-badge__short";
    short.textContent = (node && node.short) || "?";
    const hex = document.createElement("span");
    hex.className = "tr-node-badge__hex";
    hex.textContent = (node && node.hex) || "";
    el.appendChild(short);
    el.appendChild(hex);
    return el;
  }

  function renderEdgeMeta(edge) {
    const el = document.createElement("span");
    el.className = "tr-edge-meta";
    const kind = (edge && edge.transport) || "unknown";
    if (kind === "lora") {
      el.appendChild(transportLogoBadge("lora", "LoRa"));
    } else if (kind === "mqtt") {
      el.appendChild(transportLogoBadge("mqtt", "MQTT"));
    } else {
      const unk = document.createElement("span");
      unk.className = "tr-edge-unk";
      unk.textContent = "·";
      el.appendChild(unk);
    }
    const snr = document.createElement("span");
    snr.className = "tr-edge-snr";
    snr.textContent = ((edge && edge.snr_db) || "?") + " dB";
    el.appendChild(snr);
    return el;
  }

  function renderRouteLeg(title, leg, direction) {
    const dir = direction === "back" ? "back" : "forward";
    const block = document.createElement("div");
    block.className = "tr-route-leg tr-route-leg--" + dir;
    const head = document.createElement("div");
    head.className = "tr-route-leg__title";
    head.textContent = title;
    block.appendChild(head);
    const flow = document.createElement("div");
    flow.className = "tr-route-flow tr-route-flow--" + dir;
    flow.setAttribute(
      "aria-label",
      dir === "back" ? "Zurück, rechts nach links" : "Hin, links nach rechts"
    );
    const nodes = (leg && leg.nodes) || [];
    const edges = (leg && leg.edges) || [];
    nodes.forEach(function (n, idx) {
      const step = document.createElement("div");
      step.className = "tr-route-step";
      step.appendChild(renderNodeBadge(n));
      flow.appendChild(step);
      if (idx < edges.length) {
        const conn = document.createElement("div");
        conn.className = "tr-route-connector tr-route-connector--" + dir;
        const arrow = document.createElement("span");
        arrow.className = "tr-route-arrow";
        arrow.setAttribute("aria-hidden", "true");
        conn.appendChild(arrow);
        conn.appendChild(renderEdgeMeta(edges[idx]));
        flow.appendChild(conn);
      }
    });
    block.appendChild(flow);
    return block;
  }

  function renderDetail(job) {
    if (!detailEl) return;
    detailEl.hidden = false;
    detailEl.innerHTML = "";
    const route = job && job.route;
    if (route && route.forward && (route.forward.nodes || []).length) {
      const head = document.createElement("div");
      head.className = "tr-detail-head";
      const logos = transportLogoBadges(route.transport || job.transport);
      head.appendChild(logos);
      const hops = document.createElement("span");
      hops.className = "tr-hop-badge";
      hops.textContent = hopCountLabel(
        route.hop_count != null ? route.hop_count : job.hop_count
      );
      head.appendChild(hops);
      if (job.requester_label) {
        const who = document.createElement("span");
        who.className = "tr-detail-who text-muted";
        who.textContent = "Von " + job.requester_label;
        head.appendChild(who);
      }
      detailEl.appendChild(head);
      detailEl.appendChild(renderRouteLeg("Hin", route.forward, "forward"));
      if (route.back && (route.back.nodes || []).length) {
        detailEl.appendChild(renderRouteLeg("Zurück", route.back, "back"));
      }
      return;
    }
    const pre = document.createElement("pre");
    pre.className = "tr-detail-raw mb-0";
    pre.textContent = (job && job.result_text) || "(kein Ergebnistext)";
    detailEl.appendChild(pre);
  }

  function renderHistory(jobs) {
    if (!historyEl) return;
    historyEl.innerHTML = "";
    (jobs || []).forEach(function (j) {
      if (j.status === "queued" || j.status === "running") return;
      const tr = document.createElement("tr");
      const ts = j.ts_finished || j.ts_enqueued;

      const tdTime = document.createElement("td");
      tdTime.textContent = fmtTs(ts);
      tr.appendChild(tdTime);

      const tdStatus = document.createElement("td");
      tdStatus.textContent = j.status || "";
      tr.appendChild(tdStatus);

      const tdDest = document.createElement("td");
      tdDest.textContent = j.dest_label || j.dest_id || "";
      tr.appendChild(tdDest);

      tr.appendChild(renderPathCell(j));

      const tdSrc = document.createElement("td");
      tdSrc.textContent = j.requester_label || j.source || "";
      tr.appendChild(tdSrc);

      const tdReason = document.createElement("td");
      tdReason.textContent = j.fail_reason || "—";
      tr.appendChild(tdReason);

      const tdBtn = document.createElement("td");
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-link btn-sm p-0 tr-detail-btn";
      btn.textContent = "Detail";
      btn.addEventListener("click", function () {
        renderDetail(j);
      });
      tdBtn.appendChild(btn);
      tr.appendChild(tdBtn);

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
    destSearchEl.addEventListener("focus", function () {
      if (blurTimer) {
        clearTimeout(blurTimer);
        blurTimer = null;
      }
      renderNodeList();
      setListOpen(true);
    });
    destSearchEl.addEventListener("input", function () {
      // Typing clears a prior pick unless the query still matches the label.
      if (
        selectedNum &&
        destSearchEl.value.trim().toLowerCase() !== String(selectedLabel || "").toLowerCase()
      ) {
        selectedNum = "";
        selectedLabel = "";
        if (destEl) destEl.value = "";
      }
      renderNodeList();
      setListOpen(true);
    });
    destSearchEl.addEventListener("blur", function () {
      blurTimer = setTimeout(function () {
        setListOpen(false);
      }, 150);
    });
    destSearchEl.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") {
        setListOpen(false);
        destSearchEl.blur();
      }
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
