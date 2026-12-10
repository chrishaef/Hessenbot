/**
 * Admin overview: Raspberry Pi poweroff with password re-entry.
 * Open button may sit in the System action row; form lives under #host-shutdown.
 */
(function () {
  "use strict";

  var root = document.getElementById("host-shutdown");
  if (!root) return;

  var api = root.getAttribute("data-api") || "/api/admin/host-poweroff";
  var openBtn =
    document.querySelector("[data-shutdown-open]") ||
    root.querySelector("[data-shutdown-open]");
  var form = root.querySelector("[data-shutdown-form]");
  var cancelBtn = root.querySelector("[data-shutdown-cancel]");
  var errEl = root.querySelector("[data-shutdown-error]");
  var pw = root.querySelector("#hostShutdownPw");

  function setError(msg) {
    if (!errEl) return;
    errEl.textContent = msg || "";
    errEl.hidden = !msg;
  }

  if (openBtn && form) {
    openBtn.addEventListener("click", function () {
      openBtn.hidden = true;
      form.hidden = false;
      setError("");
      if (pw) pw.focus();
    });
  }
  if (cancelBtn && form && openBtn) {
    cancelBtn.addEventListener("click", function () {
      form.hidden = true;
      openBtn.hidden = false;
      setError("");
      if (pw) pw.value = "";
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
      var submit = form.querySelector('button[type="submit"]');
      if (submit) submit.disabled = true;
      fetch(api, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ password: password }),
      })
        .then(function (r) {
          return r.json().then(function (data) {
            return { ok: r.ok, data: data };
          });
        })
        .then(function (res) {
          if (!res.ok || !res.data || !res.data.ok) {
            setError(
              (res.data && (res.data.error || res.data.message)) ||
                "Herunterfahren fehlgeschlagen."
            );
            return;
          }
          setError("");
          if (submit) submit.textContent = "Fährt herunter…";
        })
        .catch(function () {
          setError("Herunterfahren fehlgeschlagen.");
        })
        .finally(function () {
          if (submit) submit.disabled = false;
        });
    });
  }
})();
