/**
 * Admin overview: run update.sh via root helper with password re-entry + live log.
 * Survives bot restart by storing nonce in sessionStorage and polling after reconnect.
 */
(function () {
  "use strict";

  var root = document.getElementById("host-update");
  if (!root) return;

  var startApi = root.getAttribute("data-start-api") || "/api/admin/host-update";
  var statusApi =
    root.getAttribute("data-status-api") || "/api/admin/host-update/status";
  var logApi = root.getAttribute("data-log-api") || "/api/admin/host-update/log";
  var csrfToken = root.getAttribute("data-csrf") || "";
  var openBtn = document.querySelector("[data-host-update-open]");
  var form = root.querySelector("[data-update-form]");
  var cancelBtn = root.querySelector("[data-update-cancel]");
  var errEl = root.querySelector("[data-update-error]");
  var pw = root.querySelector("#hostUpdatePw");
  var submitBtn = root.querySelector("[data-update-submit]");
  var logEl = root.querySelector("[data-update-log]");
  var stateEl = root.querySelector("[data-update-state]");
  var STORAGE_KEY = "hbHostUpdateNonce";
  var pollTimer = null;
  var logOffset = 0;
  var activeNonce = "";

  function setError(msg) {
    if (!errEl) return;
    errEl.textContent = msg || "";
    errEl.hidden = !msg;
  }

  function setState(msg) {
    if (!stateEl) return;
    stateEl.textContent = msg || "";
    stateEl.hidden = !msg;
  }

  function showLog(show) {
    if (!logEl) return;
    logEl.hidden = !show;
  }

  function appendLog(text) {
    if (!logEl || !text) return;
    logEl.textContent += text;
    logEl.scrollTop = logEl.scrollHeight;
  }

  function clearLog() {
    if (logEl) logEl.textContent = "";
    logOffset = 0;
  }

  function stopPoll() {
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  function schedulePoll(ms) {
    stopPoll();
    pollTimer = setTimeout(tick, ms || 1500);
  }

  function openForm() {
    if (openBtn) openBtn.hidden = true;
    if (form) form.hidden = false;
    setError("");
    if (pw) {
      pw.value = "";
      pw.focus();
    }
  }

  function closeForm() {
    if (form) form.hidden = true;
    if (openBtn) openBtn.hidden = false;
    setError("");
    if (pw) pw.value = "";
    if (submitBtn) {
      submitBtn.disabled = false;
      submitBtn.textContent = "Jetzt aktualisieren";
    }
  }

  function persistNonce(nonce) {
    activeNonce = nonce || "";
    try {
      if (nonce) sessionStorage.setItem(STORAGE_KEY, nonce);
      else sessionStorage.removeItem(STORAGE_KEY);
    } catch (_e) {
      /* ignore */
    }
  }

  function loadNonce() {
    try {
      return sessionStorage.getItem(STORAGE_KEY) || "";
    } catch (_e) {
      return "";
    }
  }

  function fetchJson(url, opts) {
    return fetch(url, opts).then(function (r) {
      return r.json().then(function (data) {
        return { ok: r.ok, status: r.status, data: data };
      });
    });
  }

  function pollLog() {
    return fetchJson(logApi + "?offset=" + encodeURIComponent(String(logOffset)), {
      method: "GET",
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    }).then(function (res) {
      if (!res.ok || !res.data || !res.data.ok) return;
      if (res.data.text) appendLog(res.data.text);
      if (typeof res.data.next_offset === "number") {
        logOffset = res.data.next_offset;
      }
    });
  }

  function finish(ok, message) {
    stopPoll();
    setState(message || (ok ? "Update beendet." : "Update fehlgeschlagen."));
    if (submitBtn) {
      submitBtn.disabled = false;
      submitBtn.textContent = "Jetzt aktualisieren";
    }
    if (ok) persistNonce("");
  }

  function tick() {
    Promise.all([
      fetchJson(statusApi, {
        method: "GET",
        credentials: "same-origin",
        headers: { Accept: "application/json" },
      }),
      pollLog().catch(function () {
        /* web may be down during service restart */
      }),
    ])
      .then(function (pair) {
        var res = pair[0];
        if (!res || !res.ok || !res.data) {
          setState("Warte auf Dienst…");
          schedulePoll(2000);
          return;
        }
        var st = res.data.status || {};
        if (activeNonce && st.nonce && st.nonce !== activeNonce) {
          schedulePoll(2000);
          return;
        }
        var state = String(st.state || "");
        if (state === "running") {
          setState(st.message || "Update läuft…");
          schedulePoll(1500);
          return;
        }
        if (state === "ok") {
          finish(true, st.message || "Update beendet.");
          return;
        }
        if (state === "fail") {
          finish(false, st.message || "Update fehlgeschlagen.");
          return;
        }
        schedulePoll(2000);
      })
      .catch(function () {
        setState("Warte auf Dienst…");
        schedulePoll(2500);
      });
  }

  function startWatching(nonce) {
    persistNonce(nonce);
    showLog(true);
    setState("Update läuft…");
    if (submitBtn) {
      submitBtn.disabled = true;
      submitBtn.textContent = "Läuft…";
    }
    if (form) form.hidden = true;
    if (openBtn) openBtn.hidden = true;
    schedulePoll(800);
  }

  if (openBtn) {
    openBtn.addEventListener("click", openForm);
  }
  if (cancelBtn) {
    cancelBtn.addEventListener("click", function () {
      if (!activeNonce) closeForm();
    });
  }

  if (form) {
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      setError("");
      var password = pw ? pw.value : "";
      if (!password) {
        setError("Passwort erforderlich.");
        return;
      }
      if (submitBtn) submitBtn.disabled = true;
      clearLog();
      showLog(true);
      fetchJson(startApi, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/json",
          "X-CSRF-Token": csrfToken || "",
        },
        body: JSON.stringify({
          password: password,
          csrf_token: csrfToken || "",
        }),
      })
        .then(function (res) {
          if (!res.ok || !res.data || !res.data.ok) {
            setError(
              (res.data && (res.data.error || res.data.message)) ||
                "Update fehlgeschlagen."
            );
            showLog(false);
            if (submitBtn) submitBtn.disabled = false;
            return;
          }
          startWatching(res.data.nonce || "");
        })
        .catch(function () {
          setError("Update fehlgeschlagen.");
          showLog(false);
          if (submitBtn) submitBtn.disabled = false;
        });
    });
  }

  // Resume after page reload / service restart.
  var existing = loadNonce();
  if (existing) {
    activeNonce = existing;
    showLog(true);
    if (openBtn) openBtn.hidden = true;
    if (form) form.hidden = true;
    setState("Update läuft…");
    schedulePoll(500);
  }
})();
