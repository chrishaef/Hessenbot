/**
 * Admin overview: run update.sh via root helper with password re-entry + live log.
 * Panel expands only on click; survives bot restart via sessionStorage nonce.
 * During mesh_bot restart the UI keeps polling silently (backoff) until status
 * reports ok/fail or a long timeout elapses.
 */
(function (exports) {
  "use strict";

  var POLL_MIN_MS = 1000;
  var POLL_MAX_MS = 8000;
  var POLL_OK_MS = 1500;
  var WATCH_TIMEOUT_MS = 20 * 60 * 1000;

  function nextPollDelay(prevMs, failed) {
    var prev = Number(prevMs) || POLL_OK_MS;
    if (!failed) return POLL_OK_MS;
    return Math.min(POLL_MAX_MS, Math.max(POLL_MIN_MS, Math.round(prev * 1.6)));
  }

  function watchTimedOut(startedAt, nowMs, limitMs) {
    var start = Number(startedAt) || 0;
    var now = Number(nowMs) || 0;
    var limit = Number(limitMs);
    if (!isFinite(limit) || limit <= 0) limit = WATCH_TIMEOUT_MS;
    if (!start) return false;
    return now - start >= limit;
  }

  function parseJsonResponse(text) {
    if (!text) return null;
    try {
      return JSON.parse(text);
    } catch (_e) {
      return null;
    }
  }

  exports.nextPollDelay = nextPollDelay;
  exports.watchTimedOut = watchTimedOut;
  exports.parseJsonResponse = parseJsonResponse;
  exports.POLL_MIN_MS = POLL_MIN_MS;
  exports.POLL_MAX_MS = POLL_MAX_MS;
  exports.POLL_OK_MS = POLL_OK_MS;
  exports.WATCH_TIMEOUT_MS = WATCH_TIMEOUT_MS;

  if (typeof document === "undefined") return;

  var root = document.getElementById("host-update");
  if (!root) return;

  var startApi = root.getAttribute("data-start-api") || "/api/admin/host-update";
  var statusApi =
    root.getAttribute("data-status-api") || "/api/admin/host-update/status";
  var logApi = root.getAttribute("data-log-api") || "/api/admin/host-update/log";
  var csrfToken = root.getAttribute("data-csrf") || "";
  var openBtn = document.querySelector("[data-host-update-open]");
  var panel = root.querySelector("[data-update-panel]");
  var form = root.querySelector("[data-update-form]");
  var cancelBtn = root.querySelector("[data-update-cancel]");
  var errEl = root.querySelector("[data-update-error]");
  var pw = root.querySelector("#hostUpdatePw");
  var submitBtn = root.querySelector("[data-update-submit]");
  var logEl = root.querySelector("[data-update-log]");
  var stateEl = root.querySelector("[data-update-state]");
  var actionBtns = document.querySelector("[data-host-action-btns]");
  var shutdownPanel = document.querySelector("[data-shutdown-panel]");
  var STORAGE_KEY = "hbHostUpdateNonce";
  var pollTimer = null;
  var logOffset = 0;
  var activeNonce = "";
  var pollDelay = POLL_OK_MS;
  var watchStartedAt = 0;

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
    pollTimer = setTimeout(tick, ms != null ? ms : pollDelay);
  }

  function setActionButtonsHidden(hidden) {
    if (actionBtns) actionBtns.hidden = !!hidden;
    if (openBtn) openBtn.hidden = !!hidden;
  }

  function openForm() {
    if (shutdownPanel) shutdownPanel.hidden = true;
    setActionButtonsHidden(true);
    if (panel) panel.hidden = false;
    if (form) form.hidden = false;
    setError("");
    setState("");
    showLog(false);
    if (pw) {
      pw.value = "";
      pw.focus();
    }
  }

  function closeForm() {
    if (activeNonce) return;
    if (panel) panel.hidden = true;
    setActionButtonsHidden(false);
    setError("");
    setState("");
    showLog(false);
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
      return r.text().then(function (text) {
        return {
          ok: r.ok,
          status: r.status,
          data: parseJsonResponse(text),
        };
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
    watchStartedAt = 0;
    pollDelay = POLL_OK_MS;
    setState(message || (ok ? "Update beendet." : "Update fehlgeschlagen."));
    if (submitBtn) {
      submitBtn.disabled = false;
      submitBtn.textContent = "Jetzt aktualisieren";
    }
    if (ok) {
      persistNonce("");
      if (form) form.hidden = true;
    }
  }

  function onTransientGap() {
    if (watchTimedOut(watchStartedAt, Date.now(), WATCH_TIMEOUT_MS)) {
      finish(false, "Update fehlgeschlagen.");
      return;
    }
    pollDelay = nextPollDelay(pollDelay, true);
    schedulePoll(pollDelay);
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
          onTransientGap();
          return;
        }
        pollDelay = nextPollDelay(pollDelay, false);
        var st = res.data.status || {};
        if (activeNonce && st.nonce && st.nonce !== activeNonce) {
          schedulePoll(pollDelay);
          return;
        }
        var state = String(st.state || "");
        if (state === "running") {
          setState(st.message || "Update läuft…");
          schedulePoll(pollDelay);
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
        // Empty/unknown status while watching — keep waiting through restart gap.
        if (activeNonce) {
          onTransientGap();
          return;
        }
        schedulePoll(pollDelay);
      })
      .catch(function () {
        onTransientGap();
      });
  }

  function startWatching(nonce) {
    persistNonce(nonce);
    watchStartedAt = Date.now();
    pollDelay = 800;
    if (panel) panel.hidden = false;
    showLog(true);
    setState("Update läuft…");
    if (submitBtn) {
      submitBtn.disabled = true;
      submitBtn.textContent = "Läuft…";
    }
    if (form) form.hidden = true;
    setActionButtonsHidden(true);
    schedulePoll(800);
  }

  if (openBtn) {
    openBtn.addEventListener("click", openForm);
  }
  if (cancelBtn) {
    cancelBtn.addEventListener("click", closeForm);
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

  var existing = loadNonce();
  if (existing) {
    activeNonce = existing;
    watchStartedAt = Date.now();
    pollDelay = 800;
    if (panel) panel.hidden = false;
    showLog(true);
    setActionButtonsHidden(true);
    if (form) form.hidden = true;
    setState("Update läuft…");
    schedulePoll(500);
  }
})(
  typeof module !== "undefined" && module.exports
    ? module.exports
    : typeof window !== "undefined"
      ? (window.hbHostUpdate = window.hbHostUpdate || {})
      : {}
);
