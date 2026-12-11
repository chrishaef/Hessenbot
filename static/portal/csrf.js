/**
 * ACP CSRF helpers: meta token, auto-fill POST forms, same-origin fetch header.
 * After updates, stale open tabs get a clear 400 — reload the page.
 */
(function (exports) {
  "use strict";

  function readMetaToken() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? String(meta.getAttribute("content") || "") : "";
  }

  function getToken() {
    return readMetaToken();
  }

  function injectForms(root) {
    var token = getToken();
    if (!token) return;
    var scope = root || document;
    var forms = scope.querySelectorAll ? scope.querySelectorAll("form") : [];
    for (var i = 0; i < forms.length; i++) {
      var form = forms[i];
      var method = String(form.getAttribute("method") || "get").toLowerCase();
      if (method !== "post") continue;
      if (form.querySelector('input[name="csrf_token"]')) continue;
      var input = document.createElement("input");
      input.type = "hidden";
      input.name = "csrf_token";
      input.value = token;
      form.appendChild(input);
    }
  }

  function ensureFetchPatched() {
    if (typeof window === "undefined" || !window.fetch || window.__hbCsrfFetchPatched) {
      return;
    }
    window.__hbCsrfFetchPatched = true;
    var orig = window.fetch.bind(window);
    window.fetch = function (input, init) {
      init = init ? Object.assign({}, init) : {};
      var method = String(init.method || "GET").toUpperCase();
      if (method !== "GET" && method !== "HEAD" && method !== "OPTIONS") {
        var headers;
        try {
          headers = new Headers(init.headers || {});
        } catch (_e) {
          headers = new Headers();
        }
        if (!headers.has("X-CSRF-Token") && !headers.has("X-CSRFToken")) {
          var token = getToken();
          if (token) headers.set("X-CSRF-Token", token);
        }
        init.headers = headers;
      }
      return orig(input, init);
    };
  }

  function boot() {
    ensureFetchPatched();
    injectForms(document);
  }

  exports.getToken = getToken;
  exports.injectForms = injectForms;

  if (typeof document !== "undefined") {
    ensureFetchPatched();
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", boot);
    } else {
      boot();
    }
  }
})(
  typeof module !== "undefined" && module.exports
    ? module.exports
    : typeof window !== "undefined"
      ? (window.hbCsrf = window.hbCsrf || {})
      : {}
);
