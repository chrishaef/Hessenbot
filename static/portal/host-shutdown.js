/**
 * Admin overview: host poweroff/reboot with password re-entry.
 * Compact outline buttons in the System row; panel expands only on click.
 */
(function () {
  "use strict";

  var root = document.getElementById("host-shutdown");
  if (!root) return;

  var poweroffApi =
    root.getAttribute("data-poweroff-api") || "/api/admin/host-poweroff";
  var rebootApi = root.getAttribute("data-reboot-api") || "/api/admin/host-reboot";
  var csrfToken = root.getAttribute("data-csrf") || "";
  var openBtns = document.querySelectorAll("[data-host-power-open]");
  var panel = root.querySelector("[data-shutdown-panel]");
  var form = root.querySelector("[data-shutdown-form]");
  var cancelBtn = root.querySelector("[data-shutdown-cancel]");
  var errEl = root.querySelector("[data-shutdown-error]");
  var pw = root.querySelector("#hostShutdownPw");
  var submitBtn = root.querySelector("[data-shutdown-submit]");
  var actionBtns = document.querySelector("[data-host-action-btns]");
  var updateOpen = document.querySelector("[data-host-update-open]");
  var updatePanel = document.querySelector("[data-update-panel]");
  var pendingAction = "poweroff";

  function setError(msg) {
    if (!errEl) return;
    errEl.textContent = msg || "";
    errEl.hidden = !msg;
  }

  function setActionButtonsHidden(hidden) {
    if (actionBtns) actionBtns.hidden = !!hidden;
    openBtns.forEach(function (btn) {
      btn.hidden = !!hidden;
    });
    if (updateOpen) updateOpen.hidden = !!hidden;
  }

  function submitLabel() {
    return pendingAction === "reboot" ? "Jetzt neustarten" : "Jetzt herunterfahren";
  }

  function busyLabel() {
    return pendingAction === "reboot" ? "Startet neu…" : "Fährt herunter…";
  }

  function failLabel() {
    return pendingAction === "reboot"
      ? "Neustart fehlgeschlagen."
      : "Herunterfahren fehlgeschlagen.";
  }

  function openFor(action) {
    pendingAction = action === "reboot" ? "reboot" : "poweroff";
    if (updatePanel) updatePanel.hidden = true;
    setActionButtonsHidden(true);
    if (panel) panel.hidden = false;
    if (form) form.hidden = false;
    if (submitBtn) submitBtn.textContent = submitLabel();
    setError("");
    if (pw) {
      pw.value = "";
      pw.focus();
    }
  }

  function closeForm() {
    if (panel) panel.hidden = true;
    setActionButtonsHidden(false);
    setError("");
    if (pw) pw.value = "";
    if (submitBtn) submitBtn.textContent = submitLabel();
  }

  openBtns.forEach(function (btn) {
    btn.addEventListener("click", function () {
      openFor(btn.getAttribute("data-host-power-open") || "poweroff");
    });
  });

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
      var api = pendingAction === "reboot" ? rebootApi : poweroffApi;
      if (submitBtn) submitBtn.disabled = true;
      fetch(api, {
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
        .then(function (r) {
          return r.json().then(function (data) {
            return { ok: r.ok, data: data };
          });
        })
        .then(function (res) {
          if (!res.ok || !res.data || !res.data.ok) {
            setError(
              (res.data && (res.data.error || res.data.message)) || failLabel()
            );
            return;
          }
          setError("");
          if (submitBtn) submitBtn.textContent = busyLabel();
        })
        .catch(function () {
          setError(failLabel());
        })
        .finally(function () {
          if (submitBtn) submitBtn.disabled = false;
        });
    });
  }
})();
