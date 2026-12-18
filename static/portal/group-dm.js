(function () {
  "use strict";

  const el = document.getElementById("group-dm-config");
  if (!el) return;
  const cfg = JSON.parse(el.textContent || "{}");

  const searchEl = document.getElementById("group-dm-search");
  const listEl = document.getElementById("group-dm-node-list");
  const chipsEl = document.getElementById("group-dm-chips");
  const presetsEl = document.getElementById("group-dm-presets");
  const form = document.getElementById("group-dm-form");
  const input = document.getElementById("group-dm-input");
  const sendBtn = document.getElementById("group-dm-send");
  const alertBtn = document.getElementById("group-dm-alert");
  const ackEl = document.getElementById("group-dm-ack");
  const publicEl = document.getElementById("group-dm-public");
  const statusEl = document.getElementById("group-dm-status");
  const countEl = document.getElementById("group-dm-count");
  const feedEl = document.getElementById("group-dm-feed");
  const presetNameEl = document.getElementById("group-dm-preset-name");
  const presetSaveBtn = document.getElementById("group-dm-preset-save");

  const maxN = Number(cfg.maxRecipients || 20);
  const maxChars = Number(cfg.maxChars || 480);
  if (input && maxChars > 0) input.setAttribute("maxlength", String(maxChars));
  let targets = Array.isArray(cfg.targets) ? cfg.targets.slice() : [];
  let presets = Array.isArray(cfg.presets) ? cfg.presets.slice() : [];
  const selected = new Map(); // num -> label

  function postForm(url, params) {
    const body = new URLSearchParams(params || {});
    if (cfg.csrfToken) body.set("csrf_token", cfg.csrfToken);
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/x-www-form-urlencoded",
        Accept: "application/json",
        "X-CSRF-Token": cfg.csrfToken || "",
      },
      body: body.toString(),
    }).then(function (r) {
      return r.json();
    });
  }

  function setStatus(text, isErr) {
    if (!statusEl) return;
    if (!text) {
      statusEl.hidden = true;
      statusEl.textContent = "";
      return;
    }
    statusEl.hidden = false;
    statusEl.textContent = text;
    statusEl.classList.toggle("mesh-chat-status--err", !!isErr);
  }

  function alertOn() {
    return !!(alertBtn && alertBtn.getAttribute("aria-pressed") === "true");
  }

  if (alertBtn) {
    alertBtn.addEventListener("click", function () {
      const on = !alertOn();
      alertBtn.setAttribute("aria-pressed", on ? "true" : "false");
      alertBtn.classList.toggle("is-active", on);
    });
  }

  function updateCount() {
    const n = selected.size;
    if (countEl) countEl.textContent = n + (n === 1 ? " Empfänger" : " Empfänger");
  }

  function renderChips() {
    if (!chipsEl) return;
    chipsEl.innerHTML = "";
    selected.forEach(function (label, num) {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "group-dm-chip";
      chip.textContent = label;
      chip.title = "Entfernen";
      chip.addEventListener("click", function () {
        selected.delete(num);
        renderAll();
      });
      chipsEl.appendChild(chip);
    });
    updateCount();
  }

  function addNode(num, label) {
    const key = String(num);
    if (selected.has(key)) return;
    if (selected.size >= maxN) {
      setStatus("Maximal " + maxN + " Empfänger.", true);
      return;
    }
    selected.set(key, label || key);
  }

  function renderNodes() {
    if (!listEl) return;
    const q = ((searchEl && searchEl.value) || "").trim().toLowerCase();
    listEl.innerHTML = "";
    // Like Mesh-DM: never dump the full NodeDB under the search field — only matches.
    if (!q) {
      const li = document.createElement("li");
      li.className = "mesh-dm-user-empty";
      li.textContent = "Node über Suche wählen";
      listEl.appendChild(li);
      return;
    }
    let shown = 0;
    targets.forEach(function (t) {
      if (!(t.search || "").includes(q) && !(t.label || "").toLowerCase().includes(q)) {
        return;
      }
      const li = document.createElement("li");
      li.className = "mesh-dm-user-item group-dm-node-item";
      if (selected.has(String(t.num))) li.classList.add("is-selected");
      li.setAttribute("role", "option");
      li.textContent = t.label || t.num;
      li.addEventListener("click", function () {
        const key = String(t.num);
        if (selected.has(key)) selected.delete(key);
        else addNode(t.num, t.label || t.num);
        renderAll();
      });
      listEl.appendChild(li);
      shown += 1;
    });
    if (!shown) {
      const li = document.createElement("li");
      li.className = "mesh-dm-user-empty";
      li.textContent = "Kein Treffer in der NodeDB";
      listEl.appendChild(li);
    }
  }

  function renderPresets() {
    if (!presetsEl) return;
    presetsEl.innerHTML = "";
    const head = document.createElement("div");
    head.className = "group-dm-presets-head";
    head.textContent = "Gruppen";
    presetsEl.appendChild(head);
    presets.forEach(function (p) {
      const row = document.createElement("div");
      row.className = "group-dm-preset-row";
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-sm btn-outline-success group-dm-preset-pick";
      btn.textContent = (p.name || "Gruppe") + " (" + (p.nodes || []).length + ")";
      btn.addEventListener("click", function () {
        (p.nodes || []).forEach(function (n) {
          const t = targets.find(function (x) {
            return String(x.num) === String(n);
          });
          addNode(n, t ? t.label : "!" + Number(n).toString(16));
        });
        renderAll();
      });
      const ren = document.createElement("button");
      ren.type = "button";
      ren.className = "btn btn-sm btn-outline-secondary";
      ren.textContent = "Umbenennen";
      ren.title = "Gruppe umbenennen";
      ren.addEventListener("click", function () {
        const name = window.prompt("Neuer Name", p.name || "");
        if (!name) return;
        postForm(
          "/api/admin/group-dm/presets/" + encodeURIComponent(p.id) + "/rename",
          { name: name }
        ).then(function (data) {
          if (data.ok) {
            p.name = name;
            renderPresets();
          } else setStatus(data.message || "Fehler", true);
        });
      });
      const upd = document.createElement("button");
      upd.type = "button";
      upd.className = "btn btn-sm btn-outline-secondary";
      upd.textContent = "Nodes";
      upd.title = "Nodes der Gruppe auf aktuelle Auswahl setzen";
      upd.addEventListener("click", function () {
        if (!selected.size) {
          setStatus("Keine Empfänger gewählt.", true);
          return;
        }
        const nodes = Array.from(selected.keys()).map(Number);
        postForm(
          "/api/admin/group-dm/presets/" + encodeURIComponent(p.id) + "/nodes",
          { nodes: JSON.stringify(nodes) }
        ).then(function (data) {
          if (data.ok) {
            p.nodes = nodes;
            renderPresets();
            setStatus(data.message || "Nodes aktualisiert", false);
          } else setStatus(data.message || "Fehler", true);
        });
      });
      const del = document.createElement("button");
      del.type = "button";
      del.className = "btn btn-sm btn-outline-danger";
      del.textContent = "Löschen";
      del.title = "Gruppe löschen";
      del.addEventListener("click", function () {
        if (!window.confirm("Gruppe löschen?")) return;
        postForm(
          "/api/admin/group-dm/presets/" + encodeURIComponent(p.id) + "/delete",
          {}
        ).then(function (data) {
          if (data.ok) {
            presets = presets.filter(function (x) {
              return x.id !== p.id;
            });
            renderPresets();
          } else setStatus(data.message || "Fehler", true);
        });
      });
      row.appendChild(btn);
      row.appendChild(ren);
      row.appendChild(upd);
      row.appendChild(del);
      presetsEl.appendChild(row);
    });
  }

  function renderAll() {
    renderChips();
    renderNodes();
    renderPresets();
  }

  function displayBell(t) {
    return String(t || "").replace(/\u0007/g, "🔔");
  }

  function renderFeed(groups) {
    if (!feedEl) return;
    feedEl.innerHTML = "";
    if (!groups || !groups.length) {
      const empty = document.createElement("p");
      empty.className = "text-muted small";
      empty.textContent = "Noch keine Group-DMs.";
      feedEl.appendChild(empty);
      return;
    }
    groups.forEach(function (g) {
      const art = document.createElement("article");
      art.className = "mesh-msg mesh-msg--out group-dm-card";
      const head = document.createElement("div");
      head.className = "mesh-msg-meta";
      const badge = document.createElement("span");
      badge.className = "mesh-msg-badge mesh-msg-badge--out";
      badge.textContent = "Group-DM";
      const who = document.createElement("span");
      who.textContent =
        (g.recipients || []).length +
        " Empfänger · " +
        (g.state || "") +
        (g.public ? "" : " · privat");
      head.appendChild(badge);
      head.appendChild(who);
      const body = document.createElement("div");
      body.className = "mesh-msg-body";
      body.textContent = displayBell(g.body || "");
      art.appendChild(head);
      art.appendChild(body);
      (g.recipients || []).forEach(function (r) {
        const line = document.createElement("div");
        line.className = "mesh-sys-line mesh-sys-line--stage mesh-sys-line--ok";
        const st = document.createElement("span");
        st.className = "mesh-sys-line-badge mesh-sys-line-badge--stage";
        st.textContent = "Status";
        const tx = document.createElement("span");
        tx.className = "mesh-sys-line-text";
        tx.textContent =
          "!" +
          Number(r.to || 0).toString(16) +
          " · " +
          (r.label || r.state || "");
        line.appendChild(st);
        line.appendChild(tx);
        art.appendChild(line);
      });
      const actions = document.createElement("div");
      actions.className = "group-dm-card-actions";
      if (g.state === "open") {
        const cancel = document.createElement("button");
        cancel.type = "button";
        cancel.className = "btn btn-sm btn-outline-warning";
        cancel.textContent = "Abbrechen";
        cancel.addEventListener("click", function () {
          postForm(
            "/api/admin/group-dm/" + encodeURIComponent(g.id) + "/cancel",
            {}
          ).then(function () {
            refreshFeed();
          });
        });
        actions.appendChild(cancel);
      }
      const del = document.createElement("button");
      del.type = "button";
      del.className = "btn btn-sm btn-outline-danger";
      del.textContent = "Löschen";
      del.addEventListener("click", function () {
        if (!window.confirm("Group-DM löschen?")) return;
        postForm(
          "/api/admin/group-dm/" + encodeURIComponent(g.id) + "/delete",
          {}
        ).then(function () {
          refreshFeed();
        });
      });
      actions.appendChild(del);
      art.appendChild(actions);
      feedEl.appendChild(art);
    });
  }

  function refreshFeed() {
    fetch(cfg.apiList, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) {
        return r.json();
      })
      .then(function (data) {
        if (data.ok) renderFeed(data.groups || []);
      })
      .catch(function () {});
  }

  if (searchEl) searchEl.addEventListener("input", renderNodes);

  if (presetSaveBtn) {
    presetSaveBtn.addEventListener("click", function () {
      const name = ((presetNameEl && presetNameEl.value) || "").trim();
      if (!name) {
        setStatus("Gruppenname fehlt.", true);
        return;
      }
      if (!selected.size) {
        setStatus("Keine Empfänger gewählt.", true);
        return;
      }
      postForm(cfg.apiPresetCreate, {
        name: name,
        nodes: JSON.stringify(Array.from(selected.keys()).map(Number)),
      }).then(function (data) {
        if (data.ok && data.preset) {
          presets.unshift(data.preset);
          if (presetNameEl) presetNameEl.value = "";
          renderPresets();
          setStatus(data.message || "Gespeichert", false);
        } else setStatus(data.message || "Fehler", true);
      });
    });
  }

  if (form) {
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      const text = ((input && input.value) || "").trim();
      if (!text) return;
      if (!selected.size) {
        setStatus("Bitte Empfänger wählen.", true);
        return;
      }
      if (sendBtn) sendBtn.disabled = true;
      const params = {
        text: text,
        dest_nodes: JSON.stringify(Array.from(selected.keys()).map(Number)),
        public: publicEl && !publicEl.checked ? "0" : "1",
      };
      if (ackEl && ackEl.checked && cfg.bbsAckEnabled) params.require_user_ack = "1";
      if (alertOn()) params.alert_bell = "1";
      postForm(cfg.apiSend, params)
        .then(function (data) {
          if (data.ok) {
            if (input) input.value = "";
            setStatus(data.message || "Gesendet", false);
            refreshFeed();
          } else setStatus(data.message || "Fehler", true);
        })
        .catch(function (e) {
          setStatus("Senden fehlgeschlagen: " + e.message, true);
        })
        .finally(function () {
          if (sendBtn) sendBtn.disabled = false;
        });
    });
  }

  // Refresh node list from API when available
  if (cfg.apiNodes) {
    fetch(cfg.apiNodes + (cfg.apiNodes.includes("?") ? "&" : "?") + "iface=1", {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    })
      .then(function (r) {
        return r.json();
      })
      .then(function (data) {
        const rows = data.nodes || data.targets || [];
        if (Array.isArray(rows) && rows.length) {
          targets = rows.map(function (r) {
            const num = String(r.num || r.node_num || r.id || "");
            const short = r.short || r.shortName || "";
            const longN = r.long || r.longName || "";
            const label = r.label || (short || longN ? short + " · " + longN : num);
            return {
              num: num,
              label: label,
              search: (label + " " + num).toLowerCase(),
            };
          });
        }
        renderAll();
      })
      .catch(function () {
        renderAll();
      });
  } else {
    renderAll();
  }
  refreshFeed();
  setInterval(refreshFeed, 5000);
})();
