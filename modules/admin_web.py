#!/usr/bin/env python3
# Small Flask admin UI: edit alert/news files, browse logs, live messages.log view.
# Started in a background thread when [webAdmin] enabled in config.ini.

import datetime
import glob
import json
import os
import secrets
import threading
import time
from html import escape as html_escape
from typing import List, Optional

from modules.paths import path_in_repo, repo_root
from modules.admin_web_theme import (
    ADMIN_TABS,
    portal_shell_end,
    portal_shell_start,
)
from modules import admin_web_auth as awa

from flask import (
    Flask,
    abort,
    flash,
    get_flashed_messages,
    jsonify,
    make_response,
    redirect,
    render_template_string,
    request,
    session,
    url_for,
)
from flask_limiter import Limiter
from flask_login import (
    LoginManager,
    current_user,
    login_required,
    login_user,
    logout_user,
)
from markupsafe import Markup

from modules import web_security as websec


def _abs_path(rel_or_abs: str) -> str:
    return path_in_repo(rel_or_abs)


def _messages_log_path(log_dir: str) -> str:
    """Path to the active messages log (handler path or logs/messages.log)."""
    try:
        from modules.log import msgLogger

        for handler in msgLogger.handlers:
            base = getattr(handler, "baseFilename", None)
            if base:
                return os.path.normpath(base)
    except Exception:
        pass
    base_dir = os.path.realpath(log_dir)
    primary = os.path.join(base_dir, "messages.log")
    if os.path.isfile(primary):
        return primary
    rotated: List[str] = sorted(
        glob.glob(os.path.join(base_dir, "messages.log*")),
        key=os.path.getmtime,
        reverse=True,
    )
    return rotated[0] if rotated else primary


def _read_messages_log_tail(log_path: str, max_lines: int = 500) -> str:
    from modules.web_dashboard import _tail_lines

    lines = _tail_lines(log_path, max_lines)
    zeilen = reversed(lines)
    gefiltert = []
    for z in zeilen:
        try:
            teile = z.strip().split(" | ")
            if len(teile) >= 4:
                if len(teile) > 0 and " " in teile[0]:
                    zeitstempel = teile[0].split(" ")[1].split(",")[0]
                else:
                    zeitstempel = "??:??:??"
                sender = teile[2] if len(teile) > 2 else "Unbekannt"
                nachricht = teile[3] if len(teile) > 3 else ""
                gefiltert.append(f"{zeitstempel} | {sender} | {nachricht}")
            else:
                gefiltert.append(z.strip())
        except Exception:
            gefiltert.append(f"[Fehler beim Parsen] → {z.strip()}")
    return "\n".join(gefiltert)


# Kürzere Sitzungsschlüssel gelten als schwach (Warnung beim Start und im ACP).
_MIN_SECRET_KEY_LEN = 32

_TEMPLATE_LITERALS: Optional[frozenset] = None


def _template_literals() -> frozenset:
    """Alle String-Literale aus create_app (samt verschachtelter Funktionen).

    Eine Vorlage, die als Literal im Quelltext steht, ist darunter; ein zur
    Laufzeit zusammengesetzter Text (f-String, Verkettung mit Daten) nicht.
    """
    global _TEMPLATE_LITERALS
    if _TEMPLATE_LITERALS is None:
        found = set()
        stack = [create_app.__code__]
        while stack:
            code = stack.pop()
            for const in code.co_consts:
                if isinstance(const, str):
                    found.add(const)
                elif hasattr(const, "co_consts"):
                    stack.append(const)
        _TEMPLATE_LITERALS = frozenset(found)
    return _TEMPLATE_LITERALS


def _editor_path_allowed(pfad: str) -> bool:
    """Die Text-Editoren (Alert, News) lesen und schreiben nur unter data/.

    Ausnahme für Altbestand: ``alert.txt`` direkt im Bot-Verzeichnis (kein Link).
    Ein per Einstellung umgebogener Pfad darf nicht dazu führen, dass das ACP
    beliebige Dateien des Bot-Benutzers anzeigt oder überschreibt.
    """
    from modules.admin_config import path_is_inside

    if not pfad:
        return False
    data_dir = path_in_repo("data")
    if path_is_inside(pfad, data_dir) and os.path.realpath(pfad) != os.path.realpath(data_dir):
        return True
    legacy = path_in_repo("alert.txt")
    same = os.path.normcase(os.path.abspath(pfad)) == os.path.normcase(os.path.abspath(legacy))
    return same and not os.path.islink(pfad)


_EDITOR_PATH_HINT = (
    "Diese Datei liegt außerhalb von data/ im Bot-Verzeichnis und wird im ACP weder "
    "angezeigt noch gespeichert. Pfad in config.ini auf data/… setzen."
)


def _safe_log_file(log_dir: str, filename: str) -> Optional[str]:
    base = os.path.realpath(log_dir)
    cand = os.path.realpath(os.path.join(log_dir, os.path.basename(filename)))
    if not cand.startswith(base + os.sep):
        return None
    return cand if os.path.isfile(cand) else None


def create_app(
    *,
    alert_path: str,
    news_path: str,
    log_dir: str,
    admin_username: str,
    admin_password: str,
    secret_key: str,
    users_db_path: Optional[str] = None,
    trust_cloudflare_headers: bool = True,
    security_headers: bool = True,
    auth_fail_log: bool = True,
    session_hours: float = 12,
):
    app = Flask(
        __name__,
        static_folder=path_in_repo("static"),
        static_url_path="/static",
    )
    app.secret_key = secret_key
    # Lax: session cookie is not sent on cross-site POSTs (CSRF), but links from other sites still log in.
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["REMEMBER_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["REMEMBER_COOKIE_HTTPONLY"] = True
    # Secure is applied per-request when the request is HTTPS (incl. behind cloudflared).
    app.config["SESSION_COOKIE_SECURE"] = False
    app.config["REMEMBER_COOKIE_SECURE"] = False
    # Sitzungen laufen nach so vielen Stunden ohne Aktivität ab ([webAdmin] sessionHours).
    try:
        session_hours = float(session_hours)
    except (TypeError, ValueError):
        session_hours = 12.0
    if not 0 < session_hours <= 24 * 31:
        session_hours = 12.0
    app.config["PERMANENT_SESSION_LIFETIME"] = datetime.timedelta(hours=session_hours)
    # Anfragen größer als 1 MiB lehnt Flask mit 413 ab (Formulare, JSON). Der Ingest
    # der Warn-Gateways hat sein eigenes Limit, siehe _ingest_keeps_own_body_limit.
    app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024
    # Ein kurzer Sitzungsschlüssel lässt sich offline erraten (Hinweis im ACP).
    app.config["HB_WEAK_SECRET"] = len(str(secret_key or "")) < _MIN_SECRET_KEY_LEN
    app.config["HB_TRUST_CLOUDFLARE_HEADERS"] = bool(trust_cloudflare_headers)
    app.config["HB_SECURITY_HEADERS"] = bool(security_headers)
    app.config["HB_AUTH_FAIL_LOG"] = bool(auth_fail_log)
    app.config["HB_LOG_DIR"] = log_dir
    app.session_interface = websec.HessenbotSessionInterface(
        trust_cloudflare=bool(trust_cloudflare_headers)
    )

    dateien = {
        "direktnachricht": alert_path,
        "news": news_path,
    }
    user_store = awa.WebUserStore(
        users_db_path or awa.resolve_users_db_path(awa.DEFAULT_USERS_DB)
    )
    app.config["ACP_USER_STORE"] = user_store
    app.config["ACP_BOOTSTRAP_USERNAME"] = admin_username

    login_manager = LoginManager()
    login_manager.init_app(app)
    login_manager.login_view = "admin_login"

    def _session_stamp(user) -> str:
        return awa.session_stamp(
            user,
            store=user_store,
            bootstrap_password=admin_password,
            secret_key=app.secret_key,
        )

    @login_manager.user_loader
    def load_user(user_id):
        user = awa.resolve_user_loader(
            user_id,
            bootstrap_username=admin_username,
            store=user_store,
        )
        if user is None:
            return None
        # Sitzung gilt nur, solange ihr Stempel zum Benutzer passt: Logout und
        # Passwortwechsel (auch des Bootstrap-Admins) beenden alte Sitzungen.
        if not awa.session_stamp_ok(session.get(awa.SESSION_STAMP_KEY), _session_stamp(user)):
            return None
        return user

    def _trust_cf() -> bool:
        return bool(app.config.get("HB_TRUST_CLOUDFLARE_HEADERS", True))

    def _client_ip() -> str:
        return websec.client_ip(request, trust_cloudflare=_trust_cf())

    limiter = Limiter(
        websec.limiter_key_func(trust_cloudflare=bool(trust_cloudflare_headers)),
        app=app,
        default_limits=[],
    )

    @app.before_request
    def _enforce_acp_capabilities():
        return awa.enforce_endpoint_access(request.endpoint)

    @app.before_request
    def _enforce_mutating_csrf():
        return awa.enforce_mutating_csrf(session, request)

    @app.before_request
    def _ingest_keeps_own_body_limit():
        # [warnIngest] maxRequestBytes darf über dem Limit der App liegen; die
        # Ingest-Routen begrenzen und verwerfen den Body selbst. (None hieße hier
        # "Limit der App", deshalb ein Wert, der nie greift.)
        if request.endpoint in ("warn_ingest", "warn_receiver_status"):
            request.max_content_length = 1 << 62

    @app.after_request
    def _apply_security_headers(response):
        for key, value in websec.security_headers_for_request(
            request,
            enabled=bool(app.config.get("HB_SECURITY_HEADERS", True)),
            trust_cloudflare=_trust_cf(),
        ).items():
            response.headers.setdefault(key, value)
        # ACP-Seiten und -APIs nicht im Browser- oder Proxy-Cache ablegen (auch der
        # einmalig angezeigte Service- oder Gateway-Token). Öffentliche Seiten und
        # statische Dateien bleiben cachebar.
        endpoint = request.endpoint
        if endpoint and endpoint not in awa.PUBLIC_ENDPOINTS and current_user.is_authenticated:
            response.headers["Cache-Control"] = "no-store"
        return response

    def _weak_secret_hint_html() -> str:
        """Hinweis für Administratoren, wenn der Sitzungsschlüssel zu kurz ist."""
        if not app.config.get("HB_WEAK_SECRET"):
            return ""
        is_admin = bool(getattr(current_user, "is_bootstrap", False)) or (
            getattr(current_user, "role", "") == awa.ROLE_ADMINISTRATOR
        )
        if not is_admin:
            return ""
        return (
            '<div class="alert alert-warning small" role="alert">'
            "<strong>Sitzungsschlüssel zu kurz:</strong> "
            "<code>[webAdmin] secret_key</code> bzw. <code>HESSENBOT_WEB_SECRET</code> hat weniger als "
            f"{_MIN_SECRET_KEY_LEN} Zeichen. Ein kurzer Schlüssel lässt sich erraten; damit ließen sich "
            "Anmeldungen fälschen. Bitte einen langen Zufallswert setzen, z. B. mit "
            "<code>python3 -c &quot;import secrets; print(secrets.token_hex(32))&quot;</code> "
            "(danach müssen sich alle neu anmelden).</div>"
        )

    def _admin_tabs_html(active: str) -> str:
        # Effective perms (role preset + per-user overrides); hide tabs without access.
        if current_user.is_authenticated and hasattr(current_user, "can_access"):
            visible = awa.tabs_for_user(current_user, ADMIN_TABS)
        else:
            role = getattr(current_user, "role", awa.ROLE_ADMINISTRATOR)
            visible = awa.tabs_for_role(role, ADMIN_TABS)
        parts = ['<nav class="admin-tab-bar" aria-label="Admin-Navigation">']
        for tab_id, label, endpoint in visible:
            cls = "admin-tab admin-tab--active" if active == tab_id else "admin-tab"
            parts.append(
                f'<a href="{url_for(endpoint)}" class="{cls}">{html_escape(label)}</a>'
            )
        parts.append('<span class="admin-tab-spacer"></span>')
        # Logout ist ein POST mit CSRF-Token (ein Link ließe sich von fremden Seiten auslösen).
        parts.append(
            f'<form method="post" action="{url_for("logout")}" class="d-flex m-0">'
            f'<input type="hidden" name="csrf_token" '
            f'value="{html_escape(awa.ensure_csrf_token(session), quote=True)}">'
            '<button type="submit" class="admin-tab admin-tab--logout" '
            'style="border-top:0;border-left:0;border-right:0;background:transparent">'
            "Logout</button></form>"
        )
        parts.append("</nav>")
        return "".join(parts)

    def _render_admin_page(inner_html: str, *, title: str, active_tab: str) -> str:
        block = f"""
<div class="portal-wrapper portal-wrapper--admin">
  <main class="portal-main">
    <div class="home-content portal-admin-content py-4">
      <h1 class="h3 section-title mb-3">
        <i class="bi bi-gear-wide-connected text-success me-2"></i>{html_escape(title)}
      </h1>
      {_admin_tabs_html(active_tab)}
      <div class="portal-card">
        {inner_html}
      </div>
    </div>
  </main>
</div>
"""
        return (
            portal_shell_start(
                title=f"{title} – Hessenbot",
                particles=False,
                active_nav="admin",
                csrf_token=awa.ensure_csrf_token(session),
            )
            + block
            + portal_shell_end()
        )

    def _render_admin_html(html: str, *, title: str, active_tab: str):
        """Fertiges HTML in die ACP-Seite setzen, ohne Jinja-Durchlauf.

        Der Normalfall für Seiten, deren HTML mit f-Strings gebaut wird: Daten
        (Node-Namen, Nachrichten, Logzeilen, Config-Werte) werden dort mit
        html_escape eingesetzt und dürfen nie Vorlagen-Quelltext werden, denn
        html_escape lässt ``{{ }}``, ``{% %}`` und ``{# #}`` stehen.
        """
        return _render_admin_page(
            _flash_markup() + str(html), title=title, active_tab=active_tab
        )

    def _render_admin_template(template: str, *, title: str, active_tab: str, **ctx):
        """Jinja-Vorlage rendern. NUR für Vorlagen, die als Literal im Quelltext stehen.

        Daten kommen ausschließlich über ``ctx`` hinein (automatisch escaped,
        fertiges HTML als ``Markup``). Ein zusammengesetzter Vorlagentext
        (f-String, ``+ html``) wird abgelehnt: Darin stünden Daten als
        Vorlagen-Quelltext (Template-Injection bis zur Codeausführung).
        Für fertiges HTML gibt es ``_render_admin_html``.
        """
        if template not in _template_literals():
            raise RuntimeError(
                "_render_admin_template nimmt nur konstante Vorlagen an; "
                "fertiges HTML gehört in _render_admin_html"
            )
        body = render_template_string(template, **ctx)
        return _render_admin_page(_flash_markup() + str(body), title=title, active_tab=active_tab)

    def _flash_markup():
        raw = """
{% with messages = get_flashed_messages(with_categories=true) %}
  {% if messages %}
    {% for category, message in messages %}
      <div class="alert alert-{{ 'danger' if category == 'error' else 'success' if category == 'success' else 'info' }}">{{ message }}</div>
    {% endfor %}
  {% endif %}
{% endwith %}
"""
        return render_template_string(raw)

    def _render_faq_page(pki_result=None):
        from modules.web_faq_help import render_faq_page_body

        body = render_faq_page_body(pki_result)
        return (
            portal_shell_start(
                title="FAQ / Hilfe – Hessenbot",
                active_nav="faq",
                particles=True,
                admin_href=url_for(
                    "choose" if current_user.is_authenticated else "admin_login"
                ),
            )
            + '<div class="portal-wrapper portal-wrapper--stats"><main class="portal-main">'
            + '<div class="home-content container-fluid py-4 cmd-help-page">'
            + body
            + "</div></main></div>"
            + portal_shell_end()
        )

    @app.route("/faq")
    @app.route("/hilfe")
    def faq_help():
        return _render_faq_page()

    # Reihenfolge zählt: app.route muss außen stehen, sonst registriert Flask die
    # Funktion ohne das Limit.
    @app.route("/faq/pki-check", methods=["POST"])
    @limiter.limit("20 per minute")
    def faq_pki_check():
        from modules.web_faq_pki_check import scan_pki_log_for_node

        node_raw = (request.form.get("node_id") or "").strip()
        result = scan_pki_log_for_node(node_raw, log_dir)
        result["node_input"] = node_raw
        return _render_faq_page(result)

    @app.route("/befehle")
    @app.route("/commands")
    def commands_help():
        from modules.web_commands_help import render_commands_page_body

        body = render_commands_page_body()
        return (
            portal_shell_start(
                title="Befehle – Hessenbot",
                active_nav="commands",
                particles=True,
                admin_href=url_for(
                    "choose" if current_user.is_authenticated else "admin_login"
                ),
            )
            + '<div class="portal-wrapper portal-wrapper--stats"><main class="portal-main">'
            + '<div class="home-content container-fluid py-4 cmd-help-page">'
            + body
            + "</div></main></div>"
            + portal_shell_end()
        )

    @app.route("/impressum")
    def impressum_page():
        from modules.web_legal import render_impressum_page_body
        import modules.settings as st

        body = render_impressum_page_body(st)
        return (
            portal_shell_start(
                title="Impressum – Hessenbot",
                active_nav="impressum",
                particles=True,
                admin_href=url_for(
                    "choose" if current_user.is_authenticated else "admin_login"
                ),
            )
            + '<div class="portal-wrapper portal-wrapper--stats"><main class="portal-main">'
            + '<div class="home-content container-fluid py-4">'
            + body
            + "</div></main></div>"
            + portal_shell_end()
        )

    @app.route("/datenschutz")
    def datenschutz_page():
        from modules.web_legal import render_datenschutz_page_body
        import modules.settings as st

        body = render_datenschutz_page_body(st)
        return (
            portal_shell_start(
                title="Datenschutz – Hessenbot",
                active_nav="datenschutz",
                particles=True,
                admin_href=url_for(
                    "choose" if current_user.is_authenticated else "admin_login"
                ),
            )
            + '<div class="portal-wrapper portal-wrapper--stats"><main class="portal-main">'
            + '<div class="home-content container-fluid py-4">'
            + body
            + "</div></main></div>"
            + portal_shell_end()
        )

    BW_PORTAL_TTL_SEC = 3600

    def _bw_portal_nid():
        nid = session.get("bw_portal_nid")
        exp = session.get("bw_portal_exp") or 0
        try:
            if nid and float(exp) > time.time():
                return int(nid)
        except (TypeError, ValueError):
            pass
        session.pop("bw_portal_nid", None)
        session.pop("bw_portal_exp", None)
        return None

    def _bw_portal_set(nid: int) -> None:
        session["bw_portal_nid"] = int(nid)
        session["bw_portal_exp"] = time.time() + BW_PORTAL_TTL_SEC

    def _bw_portal_clear() -> None:
        session.pop("bw_portal_nid", None)
        session.pop("bw_portal_exp", None)

    def _render_public_blitzwatch(body: str):
        return (
            portal_shell_start(
                title="Blitzwatch – Hessenbot",
                active_nav="blitzwatch",
                particles=True,
                admin_href=url_for(
                    "choose" if current_user.is_authenticated else "admin_login"
                ),
                # csrf.js trägt das Token in die Formulare des Editors ein.
                csrf_token=awa.ensure_csrf_token(session),
            )
            + '<div class="portal-wrapper portal-wrapper--stats"><main class="portal-main">'
            + '<div class="home-content container-fluid py-4">'
            + _flash_markup()
            + body
            + "</div></main></div>"
            + portal_shell_end()
        )

    @app.route("/mein-blitzwatch", methods=["GET", "POST"])
    @limiter.limit("25 per minute", methods=["POST"])
    def blitzwatch_public():
        from modules import admin_web_ops as ops
        from modules import blitzwatch as bw
        import modules.settings as st

        global_on = bool(getattr(st, "blitz_watch_enabled", True))
        location_on = bool(getattr(st, "location_enabled", True))

        if request.method == "POST":
            # Öffentliche Seite: CSRF auch ohne ACP-Login prüfen (Token liegt in der Session).
            if not awa.csrf_ok_request(session, request):
                flash(awa.CSRF_FAIL_MESSAGE, "error")
                return redirect(url_for("blitzwatch_public"))
            action = (request.form.get("action") or "").strip()
            if action == "logout":
                _bw_portal_clear()
                flash("Sitzung beendet.", "info")
                return redirect(url_for("blitzwatch_public"))
            if action == "unlock":
                nid, err = bw.consume_web_setup_code(request.form.get("code") or "")
                if err:
                    flash(err, "error")
                else:
                    _bw_portal_set(int(nid))
                    flash("Einstellungen geöffnet.", "success")
                return redirect(url_for("blitzwatch_public"))
            nid = _bw_portal_nid()
            if not nid:
                flash("Bitte zuerst den Code aus der Bot-DM eingeben.", "error")
                return redirect(url_for("blitzwatch_public"))
            form = request.form.to_dict()
            form["node_id"] = str(nid)
            ok, msg, _redir = ops.apply_blitzwatch_admin_form(form)
            flash(msg, "success" if ok else "error")
            # Die Sitzung endet eine Stunde nach dem Einlösen, nicht nach der letzten Eingabe.
            return redirect(url_for("blitzwatch_public"))

        body = ops.build_blitzwatch_public_html(
            node_id=_bw_portal_nid(),
            global_on=global_on,
            location_on=location_on,
            csrf_token=awa.ensure_csrf_token(session),
        )
        return _render_public_blitzwatch(body)

    ANT_PORTAL_TTL_SEC = 3600

    def _ant_portal_nid():
        nid = session.get("ant_portal_nid")
        exp = session.get("ant_portal_exp") or 0
        try:
            if nid and float(exp) > time.time():
                return int(nid)
        except (TypeError, ValueError):
            pass
        session.pop("ant_portal_nid", None)
        session.pop("ant_portal_exp", None)
        return None

    def _ant_portal_set(nid: int) -> None:
        session["ant_portal_nid"] = int(nid)
        session["ant_portal_exp"] = time.time() + ANT_PORTAL_TTL_SEC

    def _ant_portal_clear() -> None:
        session.pop("ant_portal_nid", None)
        session.pop("ant_portal_exp", None)

    def _render_public_antenna(body: str):
        return (
            portal_shell_start(
                title="Antenne – Hessenbot",
                active_nav="antenna",
                particles=True,
                admin_href=url_for(
                    "choose" if current_user.is_authenticated else "admin_login"
                ),
            )
            + '<div class="portal-wrapper portal-wrapper--stats"><main class="portal-main">'
            + '<div class="home-content container-fluid py-4">'
            + _flash_markup()
            + body
            + "</div></main></div>"
            + portal_shell_end()
        )

    @app.route("/antenne", methods=["GET", "POST"])
    @limiter.limit("25 per minute", methods=["POST"])
    def antenna_public():
        from modules import antenna as ant
        from modules.web_antenna import build_antenna_public_html
        import modules.settings as st

        if not getattr(st, "antenna_enabled", False):
            abort(404)

        if request.method == "POST":
            # Öffentliche Seite: CSRF auch ohne ACP-Login prüfen (Token liegt in der Session).
            if not awa.csrf_ok_request(session, request):
                flash(awa.CSRF_FAIL_MESSAGE, "error")
                return redirect(url_for("antenna_public"))
            action = (request.form.get("action") or "").strip()
            if action == "logout":
                _ant_portal_clear()
                flash("Sitzung beendet.", "info")
                return redirect(url_for("antenna_public"))
            if action == "unlock":
                nid, err = ant.consume_web_code(request.form.get("code") or "")
                if err:
                    flash(err, "error")
                else:
                    _ant_portal_set(int(nid))
                    flash("Antennendaten geöffnet.", "success")
                return redirect(url_for("antenna_public"))
            nid = _ant_portal_nid()
            if not nid:
                flash("Bitte zuerst den Code aus der Bot-DM eingeben.", "error")
                return redirect(url_for("antenna_public"))
            # Kein Verlängern: die Sitzung endet eine Stunde nach dem Einlösen.
            if action == "delete":
                if ant.delete_entry(nid):
                    ant.kick_sync()
                    flash("Antennendaten gelöscht.", "success")
                else:
                    flash("Für diese Node war nichts eingetragen.", "info")
                return redirect(url_for("antenna_public"))
            if action != "save":
                return redirect(url_for("antenna_public"))
            form = request.form.to_dict()
            ok, msg = ant.apply_web_form(nid, form)
            if ok:
                ant.wait_for_sync(2.0)
                flash(msg, "success")
                return redirect(url_for("antenna_public"))
            # Fehler: Eingaben stehen lassen, nichts gespeichert.
            flash(msg, "error")
            return _render_public_antenna(
                build_antenna_public_html(
                    node_id=nid,
                    csrf_token=awa.ensure_csrf_token(session),
                    form=form,
                )
            )

        body = build_antenna_public_html(
            node_id=_ant_portal_nid(),
            csrf_token=awa.ensure_csrf_token(session),
        )
        return _render_public_antenna(body)

    def _public_dashboard_response(view: str, *, title: str, active_nav: str):
        from modules.web_dashboard import LIVE_VIEWS, render_public_dashboard

        if view not in LIVE_VIEWS:
            view = "stats"
        try:
            # Kurzer Cache; Zeilen zu DMs an den Bot nur für angemeldete Betrachter.
            body = render_public_dashboard(
                log_dir, view, viewer_authenticated=bool(current_user.is_authenticated)
            )
        except Exception:
            # Ursache nur ins Log: die Seite ist ohne Anmeldung erreichbar.
            from modules.log import logger

            logger.exception("System: Public dashboard render failed (%s)", view)
            body = (
                '<p class="alert alert-danger">Das Dashboard ist gerade nicht verfügbar. '
                "Bitte später erneut versuchen.</p>"
            )
        return (
            portal_shell_start(
                title=title,
                active_nav=active_nav,
                particles=True,
                hash_redirect=(view == "stats"),
                admin_href=url_for(
                    "choose" if current_user.is_authenticated else "admin_login"
                ),
            )
            + '<div class="portal-wrapper portal-wrapper--stats"><main class="portal-main">'
            + '<div class="home-content container-fluid py-4">'
            + body
            + "</div></main></div>"
            + portal_shell_end()
        )

    @app.route("/")
    @limiter.limit("60 per minute")
    def index_dashboard():
        return _public_dashboard_response(
            "stats", title="Statistik – Hessenbot", active_nav="stats"
        )

    @app.route("/bbs")
    @limiter.limit("60 per minute")
    def public_bbs():
        return _public_dashboard_response(
            "bbs", title="BBS – Hessenbot", active_nav="bbs"
        )

    @app.route("/nodedb")
    @limiter.limit("60 per minute")
    def public_nodedb():
        return _public_dashboard_response(
            "nodedb", title="NodeDB – Hessenbot", active_nav="nodedb"
        )

    @app.route("/lagebild")
    def lagebild_page():
        from modules.web_lagebild import lagebild_access_allowed, render_lagebild_page

        if not lagebild_access_allowed(current_user=current_user):
            if current_user.is_authenticated:
                return ("Forbidden", 403)
            return redirect(url_for("admin_login", next="/lagebild"))
        body = render_lagebild_page()
        return (
            portal_shell_start(
                title="Lagebild – Hessenbot",
                active_nav="lagebild",
                particles=True,
                admin_href=url_for(
                    "choose" if current_user.is_authenticated else "admin_login"
                ),
            )
            + '<div class="portal-wrapper"><main class="portal-main">'
            + '<div class="home-content container-fluid py-3">'
            + body
            + "</div></main></div>"
            + portal_shell_end()
        )

    @app.route("/api/public/lagebild")
    @limiter.limit("60 per minute")
    def api_public_lagebild():
        from modules.web_lagebild import collect_lagebild_payload, lagebild_access_allowed

        if not lagebild_access_allowed(current_user=current_user):
            return jsonify({"error": "forbidden"}), 403
        window_min_arg = request.args.get("window_min")
        window_min: int | None = None
        if window_min_arg is not None and str(window_min_arg).strip() != "":
            try:
                window_min = int(window_min_arg)
            except (TypeError, ValueError):
                window_min = None
        try:
            window_s = int(request.args.get("window_s", "3600"))
        except (TypeError, ValueError):
            window_s = 3600
        try:
            radius_km = int(request.args.get("radius_km", "75"))
        except (TypeError, ValueError):
            radius_km = 75
        try:
            detail = int(request.args.get("detail", "100"))
        except (TypeError, ValueError):
            detail = 100
        include_mqtt = request.args.get("include_mqtt", "0") in ("1", "true", "True")
        center_arg = (request.args.get("center") or "").strip().lower()
        center_mode = center_arg if center_arg in ("bot", "region") else None
        # Ohne Anmeldung gerundete Koordinaten; angemeldete Betrachter sehen sie genau.
        precise = bool(current_user.is_authenticated)
        try:
            payload = collect_lagebild_payload(
                window_s=window_s,
                window_min=window_min,
                radius_km=radius_km,
                include_mqtt=include_mqtt,
                detail=detail,
                center_mode=center_mode,
                precise=precise,
            )
        except Exception:
            from modules.lagebild_radar_geo import parse_window_seconds
            from modules.log import logger
            from modules.lagebild_tiles import map_payload_fields
            from modules.web_lagebild import public_view_center

            logger.exception("System: lagebild API failed")
            center = public_view_center(center_mode, precise=precise)
            window_s = parse_window_seconds(window_min=window_min, window_s=window_s)
            payload = {
                "error": "lagebild_unavailable",
                "ts": __import__("time").time(),
                "live": True,
                "window_s": window_s,
                "window_min": int(round(window_s / 60)),
                "radius_km": radius_km,
                "include_mqtt": include_mqtt,
                "detail": detail,
                "center": center,
                "nodes": [],
                "events": [],
                "stats": {
                    "nodes_on_map": 0,
                    "last_packet_ts": None,
                    "packets_without_position": 0,
                    "store_enabled": False,
                },
                "map": map_payload_fields(
                    center=center,
                    radius_km=radius_km,
                    detail=detail,
                    opacity=45,
                ),
            }
        resp = jsonify(payload)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/api/public/lagebild/tiles/<int:z>/<int:x>/<int:y>.png")
    @limiter.limit("120 per minute")
    def api_public_lagebild_tile(z: int, x: int, y: int):
        """Same-origin tile proxy/cache. Fail-soft 404 → radar grid only."""
        from flask import Response

        from modules.lagebild_tiles import get_tile_bytes
        from modules.web_lagebild import lagebild_access_allowed

        if not lagebild_access_allowed(current_user=current_user):
            return ("Forbidden", 403)
        # radius_km in der URL wird ignoriert: erlaubt ist immer die feste
        # Kachel-Region (180 km um Bot oder Regionszentrum, s. tile_anchor).
        style = (request.args.get("style") or "light").strip().lower()
        if style != "dark":
            style = "light"
        from modules.web_lagebild import TILE_REGION_RADIUS_KM, tile_anchor

        center = tile_anchor(z, x, y)
        data = get_tile_bytes(
            z,
            x,
            y,
            lat=float(center.get("lat") or 50.0),
            lon=float(center.get("lon") or 9.0),
            radius_km=TILE_REGION_RADIUS_KM,
            allow_upstream=True,
            style=style,
        )
        if not data:
            return ("", 404)
        resp = Response(data, mimetype="image/png")
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp

    @app.route("/api/public/lagebild/vector/style/<name>")
    @limiter.limit("60 per minute")
    def api_public_lagebild_vector_style(name: str):
        from flask import Response

        from modules.lagebild_vector import get_rewritten_style
        from modules.web_lagebild import lagebild_access_allowed

        if not lagebild_access_allowed(current_user=current_user):
            return ("Forbidden", 403)
        data = get_rewritten_style(name)
        if not data:
            return ("", 404)
        resp = Response(data, mimetype="application/json")
        resp.headers["Cache-Control"] = "public, max-age=300"
        return resp

    @app.route("/api/public/lagebild/vector/tiles/<int:z>/<int:x>/<int:y>")
    @limiter.limit("120 per minute")
    def api_public_lagebild_vector_tile(z: int, x: int, y: int):
        from flask import Response

        from modules.lagebild_vector import get_vector_tile_bytes
        from modules.web_lagebild import lagebild_access_allowed

        if not lagebild_access_allowed(current_user=current_user):
            return ("Forbidden", 403)
        from modules.web_lagebild import TILE_REGION_RADIUS_KM, tile_anchor

        center = tile_anchor(z, x, y)
        radius_km = TILE_REGION_RADIUS_KM
        data = get_vector_tile_bytes(
            z,
            x,
            y,
            lat=float(center.get("lat") or 50.0),
            lon=float(center.get("lon") or 9.0),
            radius_km=radius_km,
        )
        if not data:
            return ("", 404)
        resp = Response(data, mimetype="application/x-protobuf")
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp

    @app.route("/api/public/lagebild/vector/glyphs/<path:fontstack>/<range_id>.pbf")
    @limiter.limit("120 per minute")
    def api_public_lagebild_vector_glyphs(fontstack: str, range_id: str):
        from flask import Response

        from modules.lagebild_vector import get_vector_glyphs
        from modules.web_lagebild import lagebild_access_allowed

        if not lagebild_access_allowed(current_user=current_user):
            return ("Forbidden", 403)
        data = get_vector_glyphs(fontstack, range_id)
        if not data:
            return ("", 404)
        resp = Response(data, mimetype="application/x-protobuf")
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp

    @app.route("/api/public/lagebild/vector/sprite/<name>@2x.png")
    @app.route("/api/public/lagebild/vector/sprite/<name>@2x.json")
    @app.route("/api/public/lagebild/vector/sprite/<name>.png")
    @app.route("/api/public/lagebild/vector/sprite/<name>.json")
    @limiter.limit("60 per minute")
    def api_public_lagebild_vector_sprite(name: str):
        from flask import Response

        from modules.lagebild_vector import get_vector_sprite
        from modules.web_lagebild import lagebild_access_allowed

        if not lagebild_access_allowed(current_user=current_user):
            return ("Forbidden", 403)
        path = request.path
        suffix = ".png"
        if path.endswith("@2x.json"):
            suffix = "@2x.json"
        elif path.endswith("@2x.png"):
            suffix = "@2x.png"
        elif path.endswith(".json"):
            suffix = ".json"
        data = get_vector_sprite(name, suffix)
        if not data:
            return ("", 404)
        mime = "image/png" if suffix.endswith(".png") else "application/json"
        resp = Response(data, mimetype=mime)
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp

    @app.route("/api/public/dashboard-live")
    @limiter.limit("30 per minute")
    def api_public_dashboard_live():
        from modules.web_dashboard import collect_live_payload

        view = request.args.get("view", "stats")
        channel_raw = request.args.get("channel")
        messages_channel = None
        if channel_raw is not None and str(channel_raw).strip() != "":
            try:
                messages_channel = int(channel_raw)
            except (TypeError, ValueError):
                messages_channel = None
        try:
            payload = collect_live_payload(
                log_dir,
                view,
                messages_channel=messages_channel,
                viewer_authenticated=bool(current_user.is_authenticated),
            )
        except Exception:
            from modules.log import logger

            logger.exception("System: dashboard live payload failed")
            resp = jsonify({"error": "unavailable"})
            resp.status_code = 503
        else:
            resp = jsonify(payload)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/login")
    @app.route("/admin/login")
    def login_legacy_redirect():
        return redirect(url_for("admin_login"), code=301)

    # Reihenfolge zählt: @app.route außen, sonst registriert Flask die Funktion
    # ohne Limit. Gezählt werden nur Anmeldeversuche (POST), nicht Seitenaufrufe.
    @app.route("/admin", methods=["GET", "POST"])
    @limiter.limit("5 per minute", methods=["POST"])
    def admin_login():
        if request.method == "GET" and current_user.is_authenticated:
            return redirect(url_for("choose"))
        error = ""
        if request.method == "POST":
            username_attempt = request.form.get("username") or ""
            ip = _client_ip()
            denied = websec.is_ip_denied(
                ip, log_dir=str(app.config.get("HB_LOG_DIR") or log_dir)
            )
            user = None
            if not denied:
                user = awa.authenticate(
                    username=username_attempt,
                    password=request.form.get("password") or "",
                    bootstrap_username=admin_username,
                    bootstrap_password=admin_password,
                    store=user_store,
                )
            if user is not None:
                login_user(user)
                session[awa.SESSION_STAMP_KEY] = _session_stamp(user)
                # Ablauf nach PERMANENT_SESSION_LIFETIME ohne Aktivität
                session.permanent = True
                return redirect(url_for("choose"))
            websec.log_login_failure(
                log_dir=str(app.config.get("HB_LOG_DIR") or log_dir),
                ip=ip,
                username=username_attempt,
                enabled=bool(app.config.get("HB_AUTH_FAIL_LOG", True)),
            )
            error = "Falsche Anmeldedaten."
        err_html = (
            f'<p class="alert alert-danger">{html_escape(error)}</p>' if error else ""
        )
        login_inner = f"""
<div class="login-page-center">
  <div class="login-card-wrap w-100" style="max-width:420px">
    <div class="card shadow-sm">
      <div class="card-body p-4">
        <div class="text-center mb-4">
          <i class="bi bi-shield-lock text-success display-6"></i>
          <h1 class="h4 mt-2 mb-1">Hessenbot Admin</h1>
          <p class="text-muted small mb-0">NodeDB, BBS, Scheduler, Logs</p>
        </div>
        {err_html}
        <form method="post">
          <label class="form-label small">Benutzername</label>
          <input type="text" name="username" autocomplete="username"
                 class="form-control mb-3" required>
          <label class="form-label small">Passwort</label>
          <input type="password" name="password" autocomplete="current-password"
                 class="form-control mb-3" required>
          <button type="submit" class="btn btn-success w-100">Anmelden</button>
        </form>
        <p class="text-center mt-3 mb-0">
          <a href="{url_for('index_dashboard')}" class="small text-muted">
            <i class="bi bi-arrow-left me-1"></i>Zur Statistik
          </a>
        </p>
      </div>
    </div>
  </div>
</div>
"""
        return (
            portal_shell_start(
                title="Admin – Hessenbot",
                body_class="page-login",
                active_nav="admin",
                particles=False,
            )
            + login_inner
            + portal_shell_end()
        )

    @app.route("/choose")
    @login_required
    def choose():
        from modules.web_dashboard import (
            collect_dashboard,
            render_admin_log_alerts_html,
            render_host_metrics_html,
        )
        from modules.link_status import (
            render_link_status_html,
            render_system_link_controls_html,
        )
        from modules import host_power

        dash = collect_dashboard(log_dir)
        # Logzeilen (mit Nachrichtentexten) nur für Benutzer mit dem Recht „Logs“.
        alerts_block = ""
        if getattr(current_user, "can_access", lambda _t: False)("logs"):
            alerts_block = (
                '<hr class="my-3">\n'
                '<h3 class="h6 section-title mb-2"><i class="bi bi-exclamation-triangle me-2 '
                'text-warning"></i>Log-Warnungen &amp; Fehler</h3>\n'
                + render_admin_log_alerts_html(dash["log"])
            )
        can_control = bool(
            getattr(current_user, "can_write", lambda _t: False)("link_control")
        )
        is_admin = bool(getattr(current_user, "is_bootstrap", False)) or (
            getattr(current_user, "role", "") == awa.ROLE_ADMINISTRATOR
        )
        dm_admin_block = ""
        if dash.get("want_ack_on_dm") and dash.get("dm_delivery_24h") is not None:
            from modules.dm_delivery_stats import render_dm_delivery_stats_html

            dm_admin_block = f"""
<h3 class="h6 section-title mb-2"><i class="bi bi-envelope-check me-2 text-success"></i>DM-Zustellung (24h)</h3>
{render_dm_delivery_stats_html(dash["dm_delivery_24h"])}
<hr class="my-3">
"""
        shutdown_btn = ""
        shutdown_form = ""
        update_form = ""
        can_host_update = bool(getattr(current_user, "can_write", lambda _t: False)("host_update"))
        can_host_reboot = bool(getattr(current_user, "can_write", lambda _t: False)("host_reboot"))
        can_host_poweroff = bool(
            getattr(current_user, "can_write", lambda _t: False)("host_poweroff")
        )
        if can_host_update or can_host_reboot or can_host_poweroff:
            from modules import host_update

            helper_ok = host_power.helper_available()
            update_helper_ok = host_update.helper_available()
            shutdown_disabled = "" if helper_ok else " disabled"
            host_power_csrf = awa.ensure_csrf_token(session)
            # Always show when right + helper exist. Ahead-check is advisory only:
            # false negatives (SSH without fetch, unknown remote tip) used to hide
            # the button permanently (chicken/egg). update.sh is safe if already current.
            update_ahead = False
            if can_host_update and update_helper_ok:
                try:
                    update_ahead = bool(
                        host_update.update_available(force=True)
                        or host_update.update_running()
                    )
                except Exception:
                    update_ahead = True
            show_update_btn = can_host_update and update_helper_ok
            update_btn = ""
            if show_update_btn:
                tip = (
                    "Neues Update auf origin/main verfügbar"
                    if update_ahead
                    else "Software aktualisieren (prüft origin/main)"
                )
                update_btn = (
                    '<button type="button" '
                    'class="btn btn-outline-primary btn-sm admin-update-btn"'
                    f' title="{html_escape(tip, quote=True)}"'
                    ' data-host-update-open>Software Update</button>'
                )
            elif can_host_update and not update_helper_ok:
                update_btn = (
                    '<button type="button" '
                    'class="btn btn-outline-secondary btn-sm admin-update-btn" disabled '
                    'title="Update-Helper fehlt — einmal manuell: sudo ./update.sh '
                    'im Bot-Verzeichnis (legt Helper an)">Software Update</button>'
                )
            reboot_btn = ""
            if can_host_reboot:
                reboot_btn = (
                    '<button type="button" '
                    'class="btn btn-outline-danger btn-sm admin-reboot-btn"'
                    f'{shutdown_disabled} data-host-power-open="reboot">'
                    "Neustarten…</button>"
                )
            poweroff_btn = ""
            if can_host_poweroff:
                poweroff_btn = (
                    '<button type="button" '
                    'class="btn btn-outline-danger btn-sm admin-shutdown-btn"'
                    f'{shutdown_disabled} data-host-power-open="poweroff">'
                    "Herunterfahren…</button>"
                )
            if update_btn or reboot_btn or poweroff_btn:
                shutdown_btn = (
                    '<div class="admin-host-power-btns" data-host-action-btns>'
                    f"{update_btn}{reboot_btn}{poweroff_btn}"
                    "</div>"
                )
            if can_host_update and update_helper_ok:
                update_form = f"""
<div id="host-update"
     data-start-api="/api/admin/host-update"
     data-status-api="/api/admin/host-update/status"
     data-log-api="/api/admin/host-update/log"
     data-csrf="{html_escape(host_power_csrf, quote=True)}">
  <div class="admin-host-action-panel" data-update-panel hidden>
    <form class="admin-update-form" data-update-form>
      <label class="form-label small" for="hostUpdatePw">Passwort bestätigen</label>
      <div class="input-group input-group-sm" style="max-width:360px">
        <input type="password" class="form-control" id="hostUpdatePw" name="password"
               autocomplete="current-password" placeholder="Admin-Passwort" required>
        <button type="submit" class="btn btn-primary btn-sm" data-update-submit>Jetzt aktualisieren</button>
      </div>
      <button type="button" class="btn btn-link btn-sm px-0 mt-1" data-update-cancel>Abbrechen</button>
      <div class="form-text text-danger mb-0 mt-1" data-update-error hidden></div>
    </form>
    <pre class="admin-update-log mt-2 mb-0" data-update-log hidden></pre>
    <div class="small text-body-secondary mt-1" data-update-state hidden></div>
  </div>
</div>
<script src="/static/portal/host-update.js?v=5"></script>
"""
            if can_host_reboot or can_host_poweroff:
                shutdown_form = f"""
<div id="host-shutdown"
     data-poweroff-api="/api/admin/host-poweroff"
     data-reboot-api="/api/admin/host-reboot"
     data-csrf="{html_escape(host_power_csrf, quote=True)}">
  <div class="admin-host-action-panel" data-shutdown-panel hidden>
    <form class="admin-shutdown-form" data-shutdown-form>
      <label class="form-label small" for="hostShutdownPw">Passwort bestätigen</label>
      <div class="input-group input-group-sm" style="max-width:360px">
        <input type="password" class="form-control" id="hostShutdownPw" name="password"
               autocomplete="current-password" placeholder="Admin-Passwort" required>
        <button type="submit" class="btn btn-danger btn-sm" data-shutdown-submit>Bestätigen</button>
      </div>
      <button type="button" class="btn btn-link btn-sm px-0 mt-1" data-shutdown-cancel>Abbrechen</button>
      <div class="form-text text-danger mb-0 mt-1" data-shutdown-error hidden></div>
    </form>
  </div>
</div>
<script src="/static/portal/host-shutdown.js?v=5"></script>
"""
        link_controls_html = render_system_link_controls_html(
            can_control=can_control,
            control_api="/api/admin/link-control",
            extra_actions_html=shutdown_btn,
            action_panels_html=f"{update_form}{shutdown_form}",
        )
        system_block = f"""
<hr class="my-3">
<h3 class="h6 section-title mb-2"><i class="bi bi-power me-2 text-danger"></i>System</h3>
{link_controls_html}
"""
        host_csrf = awa.ensure_csrf_token(session)
        host_metrics = render_host_metrics_html(
            csrf_token=host_csrf,
            can_reset_net=is_admin,
        )
        host_block = f"""
{_weak_secret_hint_html()}
<h3 class="h6 section-title mb-2"><i class="bi bi-activity me-2 text-success"></i>Verbindung</h3>
{render_link_status_html(can_control=can_control, control_api="/api/admin/link-control")}
<hr class="my-3">
{dm_admin_block}
<h3 class="h6 section-title mb-2"><i class="bi bi-pc-display me-2 text-success"></i>Host</h3>
{host_metrics}
{system_block}
{alerts_block}
"""
        return _render_admin_html(
            host_block
            + f"""
<p class="text-center mt-3 mb-0">
  <a href="{url_for('index_dashboard')}" class="btn btn-sm btn-link text-muted">
    <i class="bi bi-bar-chart me-1"></i>Öffentliche Statistik
  </a>
</p>
""",
            title="Übersicht",
            active_tab="home",
        )

    def _render_text_file_editor(
        dateiname: str,
        *,
        active_tab: str,
        page_title: str,
        file_hint: str = "",
    ):
        pfad = dateien.get(dateiname)
        if not pfad:
            return "Ungültiger Dateiname.", 404

        allowed = _editor_path_allowed(pfad)
        if not allowed:
            if request.method == "POST":
                flash(_EDITOR_PATH_HINT, "error")
                return redirect(request.url)
            return _render_admin_html(
                f'<p class="text-muted small mb-3">Datei: <code>{html_escape(pfad)}</code></p>'
                f'<p class="alert alert-danger">{html_escape(_EDITOR_PATH_HINT)}</p>',
                title=page_title,
                active_tab=active_tab,
            )

        parent = os.path.dirname(pfad)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)

        if request.method == "POST":
            try:
                with open(pfad, "w", encoding="utf-8") as f:
                    f.write(request.form.get("text", ""))
            except OSError as e:
                from modules import admin_web_ops as ops

                if getattr(e, "errno", None) == 13:
                    flash(ops.runtime_file_permission_hint(pfad), "error")
                else:
                    flash(f"Speichern fehlgeschlagen: {e!s}", "error")
                return redirect(request.url)
            flash(f"{page_title} gespeichert.", "success")
            return redirect(request.url)

        if os.path.isfile(pfad):
            with open(pfad, encoding="utf-8") as f:
                inhalt = f.read()
        else:
            inhalt = ""

        hint_html = ""
        if file_hint:
            hint_html = f'<p class="text-muted small mb-3">{html_escape(file_hint)}</p>'
        path_line = (
            f'<p class="text-muted small mb-3">Datei: <code>{html_escape(pfad)}</code></p>'
        )

        return _render_admin_html(
            f"""
{path_line}
{hint_html}
<form method="post">
  <textarea name="text" rows="9" class="form-control font-monospace mb-3 admin-text-editor">{html_escape(inhalt)}</textarea>
  <button type="submit" class="btn btn-success">Speichern</button>
</form>
""",
            title=page_title,
            active_tab=active_tab,
        )

    @app.route("/alert-text", methods=["GET", "POST"])
    @login_required
    def edit_alert_text():
        return _render_text_file_editor(
            "direktnachricht",
            active_tab="settings",
            page_title="Alert-Text",
            file_hint="Text für File-Monitor (data/alert.txt) — nicht für Mesh-DMs.",
        )

    @app.route("/dm")
    @login_required
    def edit_dm():
        return _render_mesh_chat_page(kind="dm", active_tab="dm", title="Mesh-DM")

    @app.route("/group-dm")
    @login_required
    def group_dm_index():
        import json
        import modules.settings as st
        from modules import admin_mesh_chat as chat
        from modules import bbs_group_dm as gdm
        from modules import admin_web_auth as awa

        iface = chat.default_mesh_interface()
        _err, targets = chat.list_send_targets(iface)
        ack_on = bool(getattr(st, "bbs_dm_user_ack_enabled", False))
        max_n = int(getattr(st, "bbs_group_dm_max_recipients", 20) or 20)
        csrf = awa.ensure_csrf_token(session)
        cfg = {
            "apiNodes": url_for("api_mesh_nodes"),
            "apiSend": url_for("api_group_dm_send"),
            "apiList": url_for("api_group_dm_list"),
            "apiPresets": url_for("api_group_dm_presets"),
            "apiPresetCreate": url_for("api_group_dm_preset_create"),
            "bbsAckEnabled": ack_on,
            "maxRecipients": max_n,
            "maxChars": int(getattr(gdm, "GROUP_DM_MAX_CHARS", 480) or 480),
            "csrfToken": csrf,
            "targets": targets[:500],
            "presets": gdm.list_presets(),
        }
        # Escape ``</`` so labels cannot break out of the JSON script block.
        cfg_json = json.dumps(cfg, ensure_ascii=False).replace("<", "\\u003c")
        max_chars = int(cfg["maxChars"])
        inner = f"""
<div class="mesh-chat-shell mesh-chat-shell--group-dm" id="group-dm-root">
  <div class="group-dm-layout">
    <aside class="group-dm-sidebar">
      <div class="mesh-dm-sidebar-head">
        <label class="mesh-chat-label" for="group-dm-search">Empfänger</label>
        <input type="search" id="group-dm-search" class="form-control form-control-sm"
          placeholder="Name, ID oder Node suchen …" autocomplete="off" spellcheck="false">
      </div>
      <div class="group-dm-presets" id="group-dm-presets"></div>
      <ul id="group-dm-node-list" class="mesh-dm-user-list group-dm-node-list" role="listbox"></ul>
      <div class="group-dm-preset-form">
        <input type="text" id="group-dm-preset-name" class="form-control form-control-sm"
          placeholder="Gruppenname" maxlength="64">
        <button type="button" id="group-dm-preset-save" class="btn btn-sm btn-outline-success">Speichern</button>
      </div>
    </aside>
    <div class="group-dm-panel">
      <div class="group-dm-chips" id="group-dm-chips"></div>
      <form id="group-dm-form" class="mesh-chat-compose">
        <div class="mesh-chat-compose-bar">
          <div class="mesh-chat-field mesh-chat-field--grow">
            <label class="mesh-chat-label" for="group-dm-input">Nachricht</label>
            <textarea id="group-dm-input" class="form-control mesh-chat-input" rows="3" maxlength="{max_chars}"
              placeholder="Text eingeben …" required></textarea>
          </div>
          <div class="mesh-chat-field mesh-chat-field--actions">
            <button type="button" id="group-dm-alert" class="btn mesh-chat-alert-btn"
              aria-label="Alarmglocke" title="Alarmglocke" aria-pressed="false">
              <i class="bi bi-bell-fill" aria-hidden="true"></i>
            </button>
            <button type="submit" id="group-dm-send" class="btn btn-success mesh-chat-send-btn"
              aria-label="Senden" title="Senden">
              <i class="bi bi-send-fill" aria-hidden="true"></i>
            </button>
          </div>
        </div>
        <div class="mesh-chat-bbs-opts">
          <label class="form-check form-check-inline mb-0">
            <input type="checkbox" class="form-check-input" id="group-dm-ack" value="1"
              {"disabled" if not ack_on else ""}>
            <span class="form-check-label">Lesebestätigung</span>
          </label>
          <label class="form-check form-check-inline mb-0">
            <input type="checkbox" class="form-check-input" id="group-dm-public" value="1">
            <span class="form-check-label">Öffentlich</span>
          </label>
        </div>
        <div class="mesh-chat-compose-meta">
          <span id="group-dm-status" class="mesh-chat-status" hidden></span>
          <span class="small text-muted" id="group-dm-count">0 Empfänger</span>
        </div>
      </form>
      <div class="mesh-chat-feed-head">
        <span class="mesh-chat-feed-title"><i class="bi bi-people me-1"></i>Verlauf</span>
      </div>
      <div id="group-dm-feed" class="mesh-chat-feed group-dm-feed" aria-live="polite"></div>
    </div>
  </div>
</div>
<script type="application/json" id="group-dm-config">{cfg_json}</script>
<script src="/static/portal/group-dm.js?v=4"></script>
"""
        return _render_admin_template(
            "{{ body|safe }}",
            title="Group-DM",
            active_tab="group_dm",
            body=Markup(inner),
        )

    @app.route("/api/admin/group-dm/list")
    @login_required
    def api_group_dm_list():
        from modules import bbs_group_dm as gdm

        items = []
        for g in gdm.list_group_dms():
            recs = []
            for r in g.get("recipients") or []:
                recs.append(
                    {
                        "to": r.get("to"),
                        "state": r.get("state"),
                        "label": gdm.recipient_status_label(
                            str(r.get("state") or ""),
                            r if isinstance(r, dict) else None,
                        ),
                        "status_changed_at": r.get("status_changed_at"),
                        "msg_id": r.get("msg_id") or "",
                    }
                )
            items.append(
                {
                    "id": g.get("id"),
                    "body": g.get("body"),
                    "state": g.get("state"),
                    "public": bool(g.get("public", True)),
                    "require_user_ack": bool(g.get("require_user_ack")),
                    "alert_bell": bool(g.get("alert_bell")),
                    "created_at": g.get("created_at"),
                    "recipients": recs,
                }
            )
        return jsonify({"ok": True, "groups": items})

    def _group_dm_csrf_or_400():
        from modules import admin_web_auth as awa

        if not awa.csrf_ok_request(session, request):
            return jsonify({"ok": False, "message": "CSRF ungültig."}), 400
        return None

    @app.route("/api/admin/group-dm/send", methods=["POST"])
    @login_required
    @limiter.limit("10 per minute")
    def api_group_dm_send():
        from modules import bbs_group_dm as gdm

        bad = _group_dm_csrf_or_400()
        if bad is not None:
            return bad
        text = (request.form.get("text") or "").strip()
        dests_raw = request.form.get("dest_nodes") or "[]"
        try:
            import json as _json

            dests = _json.loads(dests_raw)
        except Exception:
            dests = []
        require_ack = (request.form.get("require_user_ack") or "").lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
        public_raw = (request.form.get("public") or "1").strip().lower()
        is_public = public_raw not in ("0", "false", "no", "off")
        alert_bell = (request.form.get("alert_bell") or "").lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
        ok, msg, g = gdm.bbs_post_group_dm(
            dests,
            text,
            0,
            require_user_ack=require_ack,
            public=is_public,
            alert_bell=alert_bell,
        )
        return jsonify(
            {"ok": ok, "message": msg, "id": (g or {}).get("id")}
        ), (200 if ok else 400)

    @app.route("/api/admin/group-dm/presets", methods=["GET"])
    @login_required
    def api_group_dm_presets():
        from modules import bbs_group_dm as gdm

        return jsonify({"ok": True, "presets": gdm.list_presets()})

    @app.route("/api/admin/group-dm/presets", methods=["POST"])
    @login_required
    @limiter.limit("20 per minute")
    def api_group_dm_preset_create():
        from modules import bbs_group_dm as gdm
        import json as _json

        bad = _group_dm_csrf_or_400()
        if bad is not None:
            return bad
        name = request.form.get("name") or ""
        try:
            nodes = _json.loads(request.form.get("nodes") or "[]")
        except Exception:
            nodes = []
        ok, msg, p = gdm.create_preset(name, nodes)
        return jsonify({"ok": ok, "message": msg, "preset": p}), (200 if ok else 400)

    @app.route("/api/admin/group-dm/presets/<pid>/rename", methods=["POST"])
    @login_required
    @limiter.limit("20 per minute")
    def api_group_dm_preset_rename(pid):
        from modules import bbs_group_dm as gdm

        bad = _group_dm_csrf_or_400()
        if bad is not None:
            return bad
        ok, msg = gdm.rename_preset(pid, request.form.get("name") or "")
        return jsonify({"ok": ok, "message": msg}), (200 if ok else 400)

    @app.route("/api/admin/group-dm/presets/<pid>/nodes", methods=["POST"])
    @login_required
    @limiter.limit("20 per minute")
    def api_group_dm_preset_nodes(pid):
        from modules import bbs_group_dm as gdm
        import json as _json

        bad = _group_dm_csrf_or_400()
        if bad is not None:
            return bad
        try:
            nodes = _json.loads(request.form.get("nodes") or "[]")
        except Exception:
            nodes = []
        ok, msg = gdm.update_preset_nodes(pid, nodes)
        return jsonify({"ok": ok, "message": msg}), (200 if ok else 400)

    @app.route("/api/admin/group-dm/presets/<pid>/delete", methods=["POST"])
    @login_required
    @limiter.limit("20 per minute")
    def api_group_dm_preset_delete(pid):
        from modules import bbs_group_dm as gdm

        bad = _group_dm_csrf_or_400()
        if bad is not None:
            return bad
        ok, msg = gdm.delete_preset(pid)
        return jsonify({"ok": ok, "message": msg}), (200 if ok else 400)

    @app.route("/api/admin/group-dm/<gid>/cancel", methods=["POST"])
    @login_required
    @limiter.limit("20 per minute")
    def api_group_dm_cancel(gid):
        from modules import bbs_group_dm as gdm

        bad = _group_dm_csrf_or_400()
        if bad is not None:
            return bad
        ok, msg = gdm.cancel_group_dm(gid)
        return jsonify({"ok": ok, "message": msg}), (200 if ok else 400)

    @app.route("/api/admin/group-dm/<gid>/delete", methods=["POST"])
    @login_required
    @limiter.limit("20 per minute")
    def api_group_dm_delete(gid):
        from modules import bbs_group_dm as gdm

        bad = _group_dm_csrf_or_400()
        if bad is not None:
            return bad
        ok, msg = gdm.delete_group_dm(gid)
        return jsonify({"ok": ok, "message": msg}), (200 if ok else 400)

    @app.route("/news", methods=["GET", "POST"])
    @login_required
    def edit_news():
        from modules import admin_web_ops as ops
        import modules.settings as st

        dateiname = "news"
        pfad = dateien.get(dateiname)
        if not pfad:
            return "Ungültiger Dateiname.", 404

        allowed = _editor_path_allowed(pfad)
        if not allowed and request.method == "POST":
            flash(_EDITOR_PATH_HINT, "error")
            return redirect(url_for("edit_news"))

        parent = os.path.dirname(pfad)
        if allowed and parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)

        if request.method == "POST":
            try:
                enabled, iface, channel, mode, interval, sched_time = ops.parse_broadcast_schedule_form(
                    request.form
                )
            except ValueError:
                flash("Interface/Kanal ungültig.", "error")
                return redirect(url_for("edit_news"))
            # Format immer prüfen (auch ausgeschaltet): die Werte landen in config.ini
            # und im Formular.
            err = ops.validate_broadcast_schedule_format(mode, interval, sched_time)
            if not err and enabled:
                err = ops.validate_broadcast_schedule(mode, interval, sched_time)
            if err:
                flash(err, "error")
                return redirect(url_for("edit_news"))
            try:
                with open(pfad, "w", encoding="utf-8") as f:
                    f.write(request.form.get("text", ""))
                ops.save_news_broadcast_to_config(
                    enabled, iface, channel, mode, interval, sched_time
                )
                ops.rebuild_scheduler_jobs()
            except OSError as e:
                if getattr(e, "errno", None) == 13:
                    flash(ops.runtime_file_permission_hint(pfad), "error")
                else:
                    flash(f"Speichern fehlgeschlagen: {e!s}", "error")
                return redirect(url_for("edit_news"))
            except Exception as e:
                flash(f"Speichern fehlgeschlagen: {e!s}", "error")
                return redirect(url_for("edit_news"))
            flash("News und Versandzeit gespeichert.", "success")
            if enabled:
                flash(
                    "Zeitplan ist aktiv und greift sofort (kein Bot-Neustart nötig), solange der Bot läuft.",
                    "info",
                )
            return redirect(url_for("edit_news"))

        if allowed and os.path.isfile(pfad):
            with open(pfad, encoding="utf-8") as f:
                inhalt = f.read()
        else:
            inhalt = ""
        path_hint = (
            ""
            if allowed
            else f'<p class="alert alert-danger">{html_escape(_EDITOR_PATH_HINT)} '
            f"(<code>{html_escape(pfad)}</code>)</p>"
        )

        bc_form = ops.broadcast_schedule_form_html(
            enabled=st.news_broadcast_enabled,
            iface=st.news_broadcast_interface,
            channel=st.news_broadcast_channel,
            mode=st.news_broadcast_mode,
            interval=st.news_broadcast_interval,
            sched_time=st.news_broadcast_time,
            config_section="newsBroadcast",
            show_intro=False,
        )
        return _render_admin_html(
            f"""
{path_hint}
<form method="post">
  <h2 class="h5 mb-3">News-Text</h2>
  <textarea name="text" rows="9" class="form-control font-monospace mb-3 admin-text-editor">{html_escape(inhalt)}</textarea>
"""
            + bc_form
            + """
  <button type="submit" class="btn btn-success w-100">Speichern</button>
</form>
  <p class="small text-muted mt-3">Text in der News-Datei; Versandzeit in <code>[newsBroadcast]</code> (wie MOTD unter <code>[motdBroadcast]</code>).</p>
""",
            title="News",
            active_tab="news",
        )

    @app.route("/edit/<dateiname>", methods=["GET", "POST"])
    @login_required
    def edit(dateiname):
        if dateiname == "direktnachricht":
            return redirect(url_for("edit_alert_text"))
        if dateiname == "news":
            return redirect(url_for("edit_news"))
        return "Ungültiger Dateiname.", 404

    @app.route("/logs")
    @login_required
    def logs():
        try:
            if not os.path.isdir(log_dir):
                os.makedirs(log_dir, exist_ok=True)
            dateien_liste = [
                f
                for f in os.listdir(log_dir)
                if os.path.isfile(os.path.join(log_dir, f))
            ]
        except OSError:
            return "Fehler beim Lesen des Log-Ordners.", 500

        items = "".join(
            f'<a href="{url_for("view_log", filename=f)}" '
            f'class="btn btn-dark mb-2 w-100">📄 {html_escape(f)}</a>'
            for f in sorted(dateien_liste)
        )

        return _render_admin_html(
            f"""
<div class="text-center">
  <p class="text-muted small mb-3">Ordner: <code>{html_escape(log_dir)}</code></p>
  {items if items else "<p>Keine Dateien gefunden.</p>"}
</div>
""",
            title="Logdateien",
            active_tab="logs",
        )

    @app.route("/view/<filename>")
    @login_required
    def view_log(filename):
        pfad = _safe_log_file(log_dir, filename)
        if not pfad:
            return "Datei nicht gefunden.", 404

        try:
            with open(pfad, encoding="utf-8") as f:
                inhalt = f.read()
        except OSError:
            inhalt = "[Fehler beim Öffnen der Datei]"

        return _render_admin_html(
            f"""
<div class="admin-log-view">
  <p class="text-muted small mb-2">Datei: <code>{html_escape(filename)}</code></p>
  <pre class="admin-pre">{html_escape(inhalt)}</pre>
</div>
""",
            title=f"Log: {filename}",
            active_tab="logs",
        )

    def _render_mesh_chat_page(*, kind: str, active_tab: str, title: str):
        from modules import admin_mesh_chat as chat
        import modules.settings as st

        channel = chat.default_mesh_channel()
        iface = chat.default_mesh_interface()
        radio_channels: list = []
        try:
            from modules import admin_web_ops as ops

            # Fresh read from meshtasticd / radio channel table (single interface).
            radio_channels = ops.list_radio_channels(refresh=True)
        except Exception:
            pass
        if not radio_channels:
            try:
                from modules import admin_web_ops as ops

                radio_channels = ops.list_radio_channels(refresh=False)
            except Exception:
                radio_channels = [
                    {"number": 0, "label": "ShortSlow"},
                    {"number": channel, "label": "MeshHessen"},
                ]

        try:
            from modules.system import format_channel_label

            ch_label = format_channel_label(channel, iface)
        except Exception:
            # Prefer label from radio list
            ch_label = next(
                (c["label"] for c in radio_channels if int(c["number"]) == int(channel)),
                f"Kanal {channel}",
            )

        channel_opts = "".join(
            f'<option value="{int(c["number"])}"'
            f'{" selected" if int(c["number"]) == int(channel) else ""}>'
            f'{html_escape(str(c["label"]))} (#{int(c["number"])})</option>'
            for c in radio_channels
        )
        # Ensure current default is in the list even if cache missed it
        if not any(int(c["number"]) == int(channel) for c in radio_channels):
            channel_opts = (
                f'<option value="{int(channel)}" selected>'
                f'{html_escape(ch_label)} (#{int(channel)})</option>'
                + channel_opts
            )

        channel_field = ""
        if kind == "channel":
            channel_field = f"""
      <div class="mesh-chat-field mesh-chat-field--channel">
        <label class="mesh-chat-label" for="mesh-chat-channel">Kanal</label>
        <select id="mesh-chat-channel" class="form-select form-select-sm" title="Kanäle aus der Meshtastic-Instanz">
          {channel_opts}
        </select>
      </div>"""

        # Single radio interface — no Interface-Auswahl in DM/Kanal compose.
        compose_bar = f"""
    <div class="mesh-chat-compose-bar">
      {channel_field}
      <div class="mesh-chat-field mesh-chat-field--grow">
        <label class="mesh-chat-label" for="mesh-chat-input">Nachricht</label>
        <textarea id="mesh-chat-input" class="form-control mesh-chat-input" rows="3" maxlength="500"
          placeholder="Text eingeben …" required></textarea>
      </div>
      <div class="mesh-chat-field mesh-chat-field--actions">
        <button type="button" id="mesh-chat-alert" class="btn mesh-chat-alert-btn"
          aria-label="Alarmglocke" title="Alarmglocke" aria-pressed="false">
          <i class="bi bi-bell-fill" aria-hidden="true"></i>
        </button>
        <button type="submit" id="mesh-chat-send" class="btn btn-success mesh-chat-send-btn"
          aria-label="Senden" title="Senden">
          <i class="bi bi-send-fill" aria-hidden="true"></i>
        </button>
      </div>
    </div>"""

        feed_block = """
  <div class="mesh-chat-feed-head">
    <span class="mesh-chat-feed-title"><i class="bi bi-chat-left-text me-1"></i>Verlauf</span>
    <label class="mesh-chat-filter form-check form-check-inline mb-0">
      <input type="checkbox" class="form-check-input" id="mesh-chat-hide-bot">
      <span class="form-check-label">Bot-Antworten ausblenden</span>
    </label>
    <span id="mesh-chat-count" class="mesh-chat-count">0 Nachrichten</span>
  </div>
  <div id="mesh-chat-feed" class="mesh-chat-feed" aria-live="polite"></div>
  <div id="mesh-chat-empty" class="mesh-chat-empty" hidden>
    <i class="bi bi-inbox"></i>
    <p>Noch keine Nachrichten — Feed aktualisiert sich alle 3&nbsp;s.</p>
  </div>"""

        log_hint = ""
        if not st.syslog_to_file:
            log_hint = (
                '<div class="alert alert-warning py-2 small mb-0">'
                "Live-Feed benötigt <code>SyslogToFile = True</code> in config.ini."
                "</div>"
            )

        # Effective write on BBS (role preset + per-user overrides), not role alone.
        can_bbs_dm = bool(kind == "dm" and current_user.can_write("bbs"))
        bbs_ack_enabled = bool(
            can_bbs_dm and getattr(st, "bbs_dm_user_ack_enabled", False)
        )
        bbs_opts = ""
        if can_bbs_dm:
            ack_box = ""
            if bbs_ack_enabled:
                ack_box = (
                    '<label class="form-check form-check-inline mb-0 mesh-chat-bbs-ack-wrap" '
                    'id="mesh-chat-bbs-ack-wrap" hidden>'
                    '<input type="checkbox" class="form-check-input" id="mesh-chat-bbs-ack" value="1">'
                    '<span class="form-check-label">'
                    "Lesebestätigung (erfordert ACK Antwort durch Empfänger)"
                    "</span>"
                    "</label>"
                )
            else:
                ack_box = (
                    '<span class="small text-muted mesh-chat-bbs-ack-hint" id="mesh-chat-bbs-ack-hint" hidden>'
                    "Ack global aus (<code>bbsDmUserAckEnabled</code>)"
                    "</span>"
                )
            bbs_opts = (
                '<div class="mesh-chat-bbs-opts" id="mesh-chat-bbs-opts">'
                '<label class="form-check form-check-inline mb-0">'
                '<input type="checkbox" class="form-check-input" id="mesh-chat-bbs-dm" value="1">'
                '<span class="form-check-label">'
                "als BBS-DM (Zustellung sobald Node erreichbar)"
                "</span>"
                "</label>"
                f"{ack_box}"
                '<label class="form-check form-check-inline mb-0 mesh-chat-bbs-public-wrap" '
                'id="mesh-chat-bbs-public-wrap" hidden>'
                '<input type="checkbox" class="form-check-input" id="mesh-chat-bbs-public" '
                'value="1" checked>'
                '<span class="form-check-label">Öffentlich</span>'
                "</label>"
                f'<a class="small" href="{url_for("bbs_dm_index")}">BBS-DM-Warteschlange</a>'
                "</div>"
            )

        cfg_json = {
            "kind": kind,
            "filterChannel": channel if kind == "channel" else None,
            "sendChannel": channel,
            "interface": iface,
            "channelLabel": ch_label,
            "channels": radio_channels if kind == "channel" else [],
            "botName": "Hessenbot",
            "apiMessages": url_for("api_mesh_messages"),
            "apiSend": url_for("api_mesh_send"),
            "apiNodes": url_for("api_mesh_nodes"),
            "apiChannels": url_for("api_mesh_channels"),
            "pollMs": 3000,
            "canBbsDm": can_bbs_dm,
            "bbsAckEnabled": bbs_ack_enabled,
            "csrfToken": awa.ensure_csrf_token(session),
        }
        import json

        # ``<`` maskieren, damit ein Kanalname den JSON-Scriptblock nicht verlassen kann.
        cfg_json_text = json.dumps(cfg_json).replace("<", "\\u003c")

        if kind == "dm":
            inner = f"""
<div class="mesh-chat-shell mesh-chat-shell--dm">
  {log_hint}
  <div class="mesh-dm-layout">
    <aside class="mesh-dm-sidebar">
      <div class="mesh-dm-sidebar-head">
        <label class="mesh-chat-label" for="mesh-dm-user-search">Chats &amp; NodeDB</label>
        <input type="search" id="mesh-dm-user-search" class="form-control form-control-sm"
          placeholder="Name, ID oder Node suchen …" autocomplete="off" spellcheck="false">
        <p class="mesh-dm-search-hint small text-muted mb-0">
          Ohne Suche: bisherige DMs. Tippen: auch Nodes aus der NodeDB.
        </p>
      </div>
      <ul id="mesh-dm-user-list" class="mesh-dm-user-list" role="listbox" aria-label="DM-Chats und NodeDB"></ul>
    </aside>
    <div class="mesh-dm-panel">
      <div class="mesh-dm-panel-head">
        <span id="mesh-dm-active-label" class="mesh-dm-active-label">Bitte Nutzer links wählen</span>
      </div>
      <form id="mesh-chat-form" class="mesh-chat-compose">
        {compose_bar}
        {bbs_opts}
        <div class="mesh-chat-compose-meta">
          <span id="mesh-chat-status" class="mesh-chat-status" hidden></span>
        </div>
      </form>
      {feed_block}
    </div>
  </div>
</div>
<script type="application/json" id="mesh-chat-config">{cfg_json_text}</script>
<script>window.__MESH_CHAT__ = JSON.parse(document.getElementById('mesh-chat-config').textContent);</script>
<script src="/static/portal/mesh-chat.js?v=25"></script>
"""
        else:
            inner = f"""
<div class="mesh-chat-shell">
  {log_hint}
  <form id="mesh-chat-form" class="mesh-chat-compose">
    {compose_bar}
    <div class="mesh-chat-compose-meta">
      <span id="mesh-chat-status" class="mesh-chat-status">Lade …</span>
    </div>
  </form>
  {feed_block}
</div>
<script type="application/json" id="mesh-chat-config">{cfg_json_text}</script>
<script>window.__MESH_CHAT__ = JSON.parse(document.getElementById('mesh-chat-config').textContent);</script>
<script src="/static/portal/mesh-chat.js?v=25"></script>
"""
        return _render_admin_html(
            inner,
            title=title,
            active_tab=active_tab,
        )

    @app.route("/api/admin/host-metrics")
    @login_required
    def api_admin_host_metrics():
        from modules.web_dashboard import get_host_metrics_payload

        is_admin = bool(getattr(current_user, "is_bootstrap", False)) or (
            getattr(current_user, "role", "") == awa.ROLE_ADMINISTRATOR
        )
        payload = get_host_metrics_payload()
        payload["can_reset_net"] = is_admin
        payload["csrf_token"] = awa.ensure_csrf_token(session)
        resp = jsonify(payload)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/api/admin/host-net-reset", methods=["POST"])
    @login_required
    def api_admin_host_net_reset():
        is_admin = bool(getattr(current_user, "is_bootstrap", False)) or (
            getattr(current_user, "role", "") == awa.ROLE_ADMINISTRATOR
        )
        if not is_admin:
            return jsonify({"ok": False, "error": "Nur Administrator."}), 403
        if not awa.csrf_ok_request(session, request):
            return jsonify({"ok": False, "error": "CSRF ungültig."}), 400
        from modules import host_telemetry as ht

        try:
            net = ht.reset_net_total()
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, "net": net})

    @app.route("/api/admin/link-status")
    @login_required
    def api_admin_link_status():
        from modules.link_status import collect_link_status

        can_control = bool(
            getattr(current_user, "can_write", lambda _t: False)("link_control")
        )
        payload = collect_link_status(can_control=can_control)
        payload["csrf_token"] = awa.ensure_csrf_token(session)
        resp = jsonify(payload)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/api/admin/link-control", methods=["POST"])
    @login_required
    def api_admin_link_control():
        # ENDPOINT_TAB maps here; keep an explicit write check for the switches.
        if not bool(getattr(current_user, "can_write", lambda _t: False)("link_control")):
            return jsonify({"ok": False, "error": "Keine Berechtigung."}), 403
        denied = awa.check_tab_access("link_control", write=True)
        if denied is not None:
            return denied
        # CSRF also enforced in before_request; keep explicit check for clear API errors.
        if not awa.csrf_ok_request(session, request):
            return awa.csrf_failure_response()
        from modules import admin_link_controls as alc

        payload = request.get_json(silent=True) or {}
        control = str(payload.get("control") or "").strip()
        enabled = bool(payload.get("enabled"))
        if control == "lora_tx":
            ok, msg = alc.set_lora_tx_enabled(enabled)
        elif control == "mqtt":
            ok, msg = alc.set_mqtt_enabled(enabled)
        else:
            return jsonify({"ok": False, "error": "Unbekannte Steuerung."}), 400
        status = 200 if ok else 400
        return jsonify({"ok": ok, "message": msg, "error": None if ok else msg}), status

    def _host_can_write(tab_id: str) -> bool:
        return bool(getattr(current_user, "can_write", lambda _t: False)(tab_id))

    def _host_can_access(tab_id: str) -> bool:
        return bool(getattr(current_user, "can_access", lambda _t: False)(tab_id))

    def _host_power_action(action: str, tab_id: str):
        # ENDPOINT_TAB also gates these; keep an explicit write check for the action.
        if not _host_can_write(tab_id):
            return jsonify({"ok": False, "error": "Keine Berechtigung."}), 403
        if not awa.csrf_ok_request(session, request):
            return jsonify({"ok": False, "error": "CSRF ungültig."}), 400
        from modules import host_power
        from modules.log import logger

        payload = request.get_json(silent=True) or {}
        password = str(payload.get("password") or "")
        username = str(getattr(current_user, "username", "") or "")
        user = awa.authenticate(
            username=username,
            password=password,
            bootstrap_username=admin_username,
            bootstrap_password=admin_password,
            store=user_store,
        )
        if user is None:
            return jsonify({"ok": False, "error": "Passwort ungültig."}), 403
        ok, msg = host_power.request_action(action)
        if ok:
            logger.warning(
                "System: Host %s requested by ACP user %s", action, username
            )
        status = 200 if ok else 400
        return jsonify({"ok": ok, "message": msg, "error": None if ok else msg}), status

    @app.route("/api/admin/host-poweroff", methods=["POST"])
    @login_required
    @limiter.limit("5 per minute")
    def api_admin_host_poweroff():
        return _host_power_action("poweroff", "host_poweroff")

    @app.route("/api/admin/host-reboot", methods=["POST"])
    @login_required
    @limiter.limit("5 per minute")
    def api_admin_host_reboot():
        return _host_power_action("reboot", "host_reboot")

    @app.route("/api/admin/host-update", methods=["POST"])
    @login_required
    @limiter.limit("3 per minute")
    def api_admin_host_update():
        if not _host_can_write("host_update"):
            return jsonify({"ok": False, "error": "Keine Berechtigung."}), 403
        if not awa.csrf_ok_request(session, request):
            return jsonify({"ok": False, "error": "CSRF ungültig."}), 400
        from modules import host_update
        from modules.log import logger

        payload = request.get_json(silent=True) or {}
        password = str(payload.get("password") or "")
        username = str(getattr(current_user, "username", "") or "")
        user = awa.authenticate(
            username=username,
            password=password,
            bootstrap_username=admin_username,
            bootstrap_password=admin_password,
            store=user_store,
        )
        if user is None:
            return jsonify({"ok": False, "error": "Passwort ungültig."}), 403
        ok, msg, nonce = host_update.request_update()
        if ok:
            logger.warning(
                "System: Host update requested by ACP user %s nonce=%s",
                username,
                nonce or "-",
            )
        status = 200 if ok else 400
        return jsonify(
            {
                "ok": ok,
                "message": msg,
                "error": None if ok else msg,
                "nonce": nonce,
            }
        ), status

    @app.route("/api/admin/host-update/status")
    @login_required
    @limiter.limit("60 per minute")
    def api_admin_host_update_status():
        if not _host_can_access("host_update"):
            return jsonify({"ok": False, "error": "Keine Berechtigung."}), 403
        from modules import host_update

        st = host_update.read_status() or {}
        host_update.maybe_invalidate_available_cache(st)
        return jsonify(
            {
                "ok": True,
                "status": st,
                "update_available": host_update.update_available(),
                "update_running": host_update.update_running(),
                "helper_available": host_update.helper_available(),
            }
        )

    @app.route("/api/admin/host-update/log")
    @login_required
    @limiter.limit("60 per minute")
    def api_admin_host_update_log():
        if not _host_can_access("host_update"):
            return jsonify({"ok": False, "error": "Keine Berechtigung."}), 403
        from modules import host_update

        offset = request.args.get("offset", 0, type=int) or 0
        chunk = host_update.read_log(offset=offset)
        return jsonify({"ok": True, **chunk})

    @app.route("/api/admin/mesh/messages")
    @login_required
    def api_mesh_messages():
        from modules import admin_mesh_chat as chat

        kind = request.args.get("kind") or None
        channel = request.args.get("channel", type=int)
        limit = min(
            request.args.get("limit", chat.FEED_LIMIT_DEFAULT, type=int),
            chat.FEED_LIMIT_MAX,
        )
        after = request.args.get("after") or None

        messages, err = chat.collect_messages(
            log_dir,
            kind=kind,
            channel=channel,
            limit=limit,
            after_iso=after,
        )
        out = []
        for m in messages:
            row = {
                "mid": m.get("mid"),
                "time": m.get("time"),
                "time_short": m.get("time_short"),
                "dir": m.get("dir"),
                "kind": m.get("kind"),
                "channel": m.get("channel"),
                "channel_label": m.get("channel_label"),
                "text": m.get("text", ""),
                "source": m.get("source", "bot"),
                "peer": chat.peer_label(m),
            }
            if m.get("bbs_dm"):
                row["bbs_dm"] = True
            if m.get("bbs_stage"):
                row["bbs_stage"] = True
            tone = str(m.get("bbs_stage_tone") or "").strip().lower()
            if tone in ("pending", "ok", "info"):
                row["bbs_stage_tone"] = tone
            transport = m.get("transport")
            if transport in ("mqtt", "radio", "radio+mqtt"):
                row["transport"] = transport
            if m.get("kind") == "dm":
                row["peer_id"] = chat.dm_peer_id(m)
                row["peer_short"] = m.get("short") or ""
                row["peer_long"] = m.get("long") or ""
                numeric = m.get("id")
                if numeric not in (None, ""):
                    row["peer_num"] = str(numeric)
            out.append(row)
        return jsonify({"messages": out, "error": err})

    @app.route("/api/admin/mesh/send", methods=["POST"])
    @login_required
    @limiter.limit("15 per minute")
    def api_mesh_send():
        from modules import admin_mesh_chat as chat

        if not awa.csrf_ok_request(session, request):
            return awa.csrf_failure_response()

        text = request.form.get("text", "")
        channel = request.form.get("channel", chat.default_mesh_channel(), type=int)
        # Bot runs with a single radio interface — ignore any client-supplied value.
        interface = chat.default_mesh_interface()
        kind = (request.form.get("kind") or "").strip().lower()
        dest_raw = (request.form.get("dest_node") or "").strip()
        as_bbs_dm = (request.form.get("bbs_dm") or "").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
        require_user_ack = (request.form.get("require_user_ack") or "").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
        # Opt-out: missing/empty → public. Only explicit 0/false/off hides from portal.
        public_raw = (request.form.get("public") or "1").strip().lower()
        is_public = public_raw not in ("0", "false", "no", "off")
        alert_bell = (request.form.get("alert_bell") or "").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )

        if kind == "dm" or dest_raw or as_bbs_dm:
            dest_node, resolve_err = chat.resolve_dest_node(dest_raw, interface)
            if resolve_err or not dest_node:
                return jsonify({
                    "ok": False,
                    "message": resolve_err or "Bitte Empfänger wählen.",
                }), 400
        else:
            dest_node = 0

        # BBS-DM (bbspost): same queue as /bbs/dm/new via bbstools.bbs_post_dm
        if as_bbs_dm:
            denied = awa.check_tab_access("bbs", write=True)
            if denied is not None:
                return denied
            body = (text or "").strip()
            if not body:
                return jsonify({"ok": False, "message": "Nachricht darf nicht leer sein."}), 400
            import modules.bbstools as bbs

            try:
                reply = bbs.bbs_post_dm(
                    dest_node,
                    body,
                    0,
                    require_user_ack=require_user_ack,
                    public=is_public,
                    alert_bell=alert_bell,
                )
            except Exception as e:
                return jsonify({"ok": False, "message": f"Speichern fehlgeschlagen: {e!s}"}), 400
            soft_fail = reply.startswith("Lesebestätigung ist deaktiviert") or reply.startswith(
                "Nachricht zu lang"
            )
            return jsonify({"ok": not soft_fail, "message": reply}), (400 if soft_fail else 200)

        ok, msg = chat.send_mesh_message(
            text,
            channel=channel,
            interface=interface,
            dest_node=dest_node,
            alert_bell=alert_bell,
        )
        return jsonify({"ok": ok, "message": msg}), (200 if ok else 400)

    @app.route("/api/admin/mesh/channels")
    @login_required
    def api_mesh_channels():
        from modules import admin_mesh_chat as chat
        from modules import admin_web_ops as ops

        iface = request.args.get("iface", chat.default_mesh_interface(), type=int)
        refresh = request.args.get("refresh", "0") in ("1", "true", "yes")
        try:
            channels = ops.list_radio_channels(iface, refresh=refresh)
        except Exception as e:
            return jsonify({"channels": [], "error": str(e)})
        return jsonify({"channels": channels, "error": None})

    @app.route("/api/admin/mesh/nodes")
    @login_required
    def api_mesh_nodes():
        from modules import admin_mesh_chat as chat

        iface = request.args.get("iface", chat.default_mesh_interface(), type=int)
        err, nodes = chat.list_send_targets(iface)
        return jsonify({"nodes": nodes, "error": err})

    # ── Service-API (Token statt Browser-Login): DM-Versand für externe Dienste ──
    # Verwaltung: Admin-Tab „API“. Auth über modules.service_api (Hash / Env).
    def _service_api_client_ip() -> str:
        return _client_ip()

    # Ingest der Warn-Gateways (DAB+) über das Portal: gleiche Pfade wie am eigenen
    # Listener, Token je Gateway (ACP → Warnungen). Nimmt nur an, wenn der
    # Warnspeicher läuft und [warnIngest] portal an ist.
    try:
        from modules.warnhub.listener import mount_on_portal

        mount_on_portal(app, client_ip=_client_ip)
    except Exception as error:  # z. B. jsonschema fehlt: das Portal läuft ohne Ingest
        from modules.log import logger

        logger.warning(f"Web admin: Warn-Ingest nicht am Portal verfügbar: {error}")

    def _service_api_authorize():
        """Returns (service_api_module, None) or (None, (response, status, error_code))."""
        from modules import service_api as sapi

        if not sapi.is_active():
            body, code = sapi.auth_error_payload()
            return None, (jsonify(body), code, body.get("error", "api_disabled"))
        supplied = sapi.extract_bearer_or_header(
            request.headers.get("Authorization", ""),
            request.headers.get("X-Api-Token") or "",
        )
        if not sapi.verify_token(supplied):
            body, code = sapi.auth_error_payload()
            return None, (jsonify(body), code, body.get("error", "unauthorized"))
        return sapi, None

    @app.route("/api/v1/dm", methods=["POST"])
    @limiter.limit("30 per minute")
    def api_v1_dm():
        from modules import service_api as sapi

        sapi_mod, err = _service_api_authorize()
        client_ip = _service_api_client_ip()
        if err is not None:
            resp, code, err_code = err
            sapi.log_request(
                endpoint="/api/v1/dm",
                method="POST",
                status=code,
                client_ip=client_ip,
                error=err_code,
            )
            return resp, code

        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            sapi_mod.log_request(
                endpoint="/api/v1/dm", method="POST", status=400,
                client_ip=client_ip, error="json_body_required",
            )
            return jsonify({"ok": False, "error": "json_body_required"}), 400
        dest_raw = str(data.get("node_id") or "").strip()
        text = str(data.get("text") or "").strip()
        if not dest_raw:
            sapi_mod.log_request(
                endpoint="/api/v1/dm", method="POST", status=400,
                client_ip=client_ip, error="node_id_required",
            )
            return jsonify({"ok": False, "error": "node_id_required"}), 400
        if not text:
            sapi_mod.log_request(
                endpoint="/api/v1/dm", method="POST", status=400,
                client_ip=client_ip, error="text_required",
            )
            return jsonify({"ok": False, "error": "text_required"}), 400
        if len(text) > sapi_mod.max_text_len():
            sapi_mod.log_request(
                endpoint="/api/v1/dm", method="POST", status=400,
                client_ip=client_ip, error="text_too_long",
            )
            return jsonify({
                "ok": False,
                "error": "text_too_long",
                "message": f"Maximal {sapi_mod.max_text_len()} Zeichen.",
            }), 400
        try:
            interface = int(data["interface"]) if data.get("interface") is not None else None
            channel = int(data["channel"]) if data.get("channel") is not None else None
        except (TypeError, ValueError):
            sapi_mod.log_request(
                endpoint="/api/v1/dm", method="POST", status=400,
                client_ip=client_ip, error="invalid_channel_or_interface",
            )
            return jsonify({"ok": False, "error": "invalid_channel_or_interface"}), 400

        # Mesh-Stack erst nach kompletter Validierung laden (schwerer Import)
        from modules import admin_mesh_chat as chat

        default_interface = chat.default_mesh_interface()
        default_channel = chat.default_mesh_channel()
        if interface is None:
            interface = default_interface
        if channel is None:
            channel = default_channel
        # Vom Aufrufer gewählte Werte nur annehmen, wenn Interface und Kanal am
        # Funkgerät eingerichtet sind (kein beliebiger Kanal über den DM-Token).
        if (interface, channel) != (default_interface, default_channel):
            route_err = chat.dm_route_error(interface, channel)
            if route_err:
                sapi_mod.log_request(
                    endpoint="/api/v1/dm", method="POST", status=400,
                    client_ip=client_ip, error="invalid_channel_or_interface",
                )
                return (
                    jsonify({
                        "ok": False,
                        "error": "invalid_channel_or_interface",
                        "message": route_err,
                    }),
                    400,
                )

        dest_node, resolve_err = chat.resolve_dest_node(dest_raw, interface)
        # Der Token ist nur für DMs gedacht: 0 und die Rundrufadresse würden auf
        # dem Kanal an alle gehen (resolve_dest_node lehnt sie selbst schon ab).
        if not resolve_err and (
            not isinstance(dest_node, int) or dest_node <= 0 or dest_node >= 0xFFFFFFFF
        ):
            resolve_err = "Rundruf-Adresse ist als Empfänger nicht erlaubt."
        if resolve_err or not dest_node:
            sapi_mod.log_request(
                endpoint="/api/v1/dm", method="POST", status=400,
                client_ip=client_ip, error="dest_not_resolved", detail=dest_raw[:40],
            )
            return (
                jsonify({
                    "ok": False,
                    "error": "dest_not_resolved",
                    "message": resolve_err or "Empfänger unbekannt.",
                }),
                400,
            )

        dest_id = f"!{dest_node:08x}"
        if not sapi_mod.take_send_slot():
            retry_after = sapi_mod.send_budget_retry_after()
            sapi_mod.log_request(
                endpoint="/api/v1/dm", method="POST", status=429,
                client_ip=client_ip, error="send_budget_exceeded", dest_node_id=dest_id,
            )
            resp = jsonify({
                "ok": False,
                "error": "send_budget_exceeded",
                "message": "Sendebudget des API-Keys für diese Minute verbraucht.",
            })
            resp.headers["Retry-After"] = str(retry_after)
            return resp, 429

        ok, msg = chat.send_mesh_message(
            text,
            channel=channel,
            interface=interface,
            dest_node=dest_node,
        )
        status = 200 if ok else 502
        sapi_mod.log_request(
            endpoint="/api/v1/dm",
            method="POST",
            status=status,
            client_ip=client_ip,
            error="" if ok else "send_failed",
            dest_node_id=dest_id,
            detail=(msg or "")[:80],
        )
        return (
            jsonify({
                "ok": ok,
                "message": msg,
                "dest_node": dest_node,
                "dest_node_id": dest_id,
            }),
            status,
        )

    @app.route("/api/v1/whoami")
    @limiter.limit("30 per minute")
    def api_v1_whoami():
        from modules import service_api as sapi

        sapi_mod, err = _service_api_authorize()
        client_ip = _service_api_client_ip()
        if err is not None:
            resp, code, err_code = err
            sapi.log_request(
                endpoint="/api/v1/whoami",
                method="GET",
                status=code,
                client_ip=client_ip,
                error=err_code,
            )
            return resp, code

        import modules.system as sm
        from modules import admin_web_ops as ops

        radios = []
        for i in ops.iter_radio_interfaces():
            num = getattr(sm, f"myNodeNum{i}", None)
            # 777 = Platzhalter aus system.py für nicht initialisierte Interfaces
            if not isinstance(num, int) or num in (0, 777):
                continue
            radios.append({"interface": i, "node_num": num, "node_id": f"!{num:08x}"})
        sapi_mod.log_request(
            endpoint="/api/v1/whoami",
            method="GET",
            status=200,
            client_ip=client_ip,
            detail=f"{len(radios)} radios",
        )
        return jsonify({"ok": True, "radios": radios})

    @app.route("/admin/api", methods=["GET", "POST"])
    @login_required
    def service_api_admin():
        from modules import service_api as sapi

        # Früher lag der neue Key bis zum nächsten Seitenaufruf im (nur signierten)
        # Sitzungs-Cookie. Einen Rest davon entfernen, nicht anzeigen.
        session.pop("api_token_once", None)
        once_token = None

        if request.method == "POST":
            action = (request.form.get("action") or "").strip()
            if action == "enable":
                sapi.set_enabled(True)
                flash("Service-API eingeschaltet.", "success")
            elif action == "disable":
                sapi.set_enabled(False)
                flash("Service-API ausgeschaltet.", "success")
            elif action == "generate":
                # Der Klartext-Key steht nur in dieser einen Antwort (ohne Umleitung).
                once_token = sapi.generate_token()
                if not sapi.is_enabled():
                    sapi.set_enabled(True)
                flash(
                    "Neuer API-Key erzeugt. Kopiere ihn jetzt — er wird nicht erneut angezeigt.",
                    "success",
                )
            elif action == "revoke":
                sapi.revoke_token()
                flash("API-Key widerrufen. Die API ist ohne Key nicht nutzbar.", "success")
            elif action == "clear_logs":
                n = sapi.clear_memory_logs()
                flash(f"Anzeige-Log geleert ({n} Einträge). Datei logs/service_api.log bleibt erhalten.", "success")
            else:
                flash("Unbekannte Aktion.", "error")
            if once_token is None:
                return redirect(url_for("service_api_admin"))

        st = sapi.status_snapshot()
        logs = sapi.recent_logs(80)

        status_cls = "alert-success" if st["active"] else "alert-warning"
        if st["active"]:
            status_txt = "aktiv — Anfragen mit gültigem Token werden angenommen"
        elif st["enabled"] and not st["has_token"]:
            status_txt = "eingeschaltet, aber kein Token — bitte Key erzeugen oder Env setzen"
        elif not st["enabled"] and st["has_token"]:
            status_txt = "Token vorhanden, API ausgeschaltet"
        else:
            status_txt = "deaktiviert"

        once_block = ""
        if once_token:
            esc = html_escape(once_token)
            once_block = f"""
<div class="alert alert-danger" role="alert">
  <strong>Neuer API-Key (nur jetzt sichtbar):</strong>
  <div class="input-group mt-2">
    <input type="text" class="form-control font-monospace" id="api-token-once" readonly value="{esc}">
    <button type="button" class="btn btn-outline-light" id="api-token-copy">Kopieren</button>
  </div>
  <p class="small mb-0 mt-2">Speichere den Key im MQTT-Webadmin / Client. Nach dem Verlassen dieser Seite ist er nicht mehr abrufbar.</p>
</div>
<script>
(function () {{
  var btn = document.getElementById("api-token-copy");
  var inp = document.getElementById("api-token-once");
  if (btn && inp) btn.addEventListener("click", function () {{
    if (navigator.clipboard && navigator.clipboard.writeText) {{
      navigator.clipboard.writeText(inp.value);
    }} else {{ inp.select(); document.execCommand("copy"); }}
    btn.textContent = "Kopiert";
  }});
}})();
</script>
"""

        src = html_escape(st["token_source"])
        fp = html_escape(st["token_fingerprint"] or "—")
        env_note = (
            '<p class="small text-warning mb-2"><strong>Env-Override aktiv:</strong> '
            "<code>HESSENBOT_API_TOKEN</code> hat Vorrang vor dem Config-Hash. "
            "„Key erzeugen“ schreibt weiterhin den Hash, Auth nutzt aber das Env.</p>"
            if st["env_override"]
            else ""
        )

        log_rows = []
        for e in logs:
            log_rows.append(
                "<tr>"
                f"<td class=\"small text-nowrap\">{html_escape(str(e.get('ts', '')))}</td>"
                f"<td><code>{html_escape(str(e.get('method', '')))}</code> "
                f"{html_escape(str(e.get('endpoint', '')))}</td>"
                f"<td>{html_escape(str(e.get('status', '')))}</td>"
                f"<td class=\"small\">{html_escape(str(e.get('ip', '')))}</td>"
                f"<td class=\"small\"><code>{html_escape(str(e.get('dest', '') or '—'))}</code></td>"
                f"<td class=\"small\">{html_escape(str(e.get('error') or e.get('detail') or '—'))}</td>"
                "</tr>"
            )
        if not log_rows:
            log_rows.append(
                '<tr><td colspan="6" class="text-muted small">Noch keine API-Anfragen in dieser Laufzeit.</td></tr>'
            )

        enable_btn = (
            '<button type="submit" name="action" value="disable" class="btn btn-outline-warning">'
            "API ausschalten</button>"
            if st["enabled"]
            else '<button type="submit" name="action" value="enable" class="btn btn-success">'
            "API einschalten</button>"
        )

        body = f"""
{once_block}
<p class="alert {status_cls}">Status: <strong>{html_escape(status_txt)}</strong>
  · Token-Quelle: <code>{src}</code>
  · Hash-Präfix: <code>{fp}</code></p>
{env_note}

<h2 class="h5 section-title">Steuerung</h2>
<form method="post" class="d-flex flex-wrap gap-2 mb-3">
  {enable_btn}
  <button type="submit" name="action" value="generate" class="btn btn-primary"
          onclick="return confirm('Neuen API-Key erzeugen? Der bisherige Config-Key wird ungültig.');">
    Neuen API-Key erzeugen</button>
  <button type="submit" name="action" value="revoke" class="btn btn-outline-danger"
          onclick="return confirm('API-Key wirklich widerrufen?');">
    Key widerrufen</button>
</form>
<p class="small text-muted">Der Klartext-Key wird nur einmal nach dem Erzeugen angezeigt.
  In der Config liegt ausschließlich der SHA-256-Hash. Rate-Limit: {html_escape(st["rate_limit"])} je Client-IP,
  dazu höchstens {int(st["send_budget"])} Nachrichten pro Minute für den Key insgesamt;
  max. Textlänge: {st["max_text_len"]} Zeichen.</p>

<h2 class="h5 section-title mt-4">Dokumentation</h2>
<p class="small">Auth: Header <code>Authorization: Bearer &lt;token&gt;</code> oder
  <code>X-Api-Token: &lt;token&gt;</code>. Ohne aktiven Token bzw. bei ausgeschalteter API:
  <code>503 api_disabled</code>; falscher Token: <code>401 unauthorized</code>.</p>

<h3 class="h6 mt-3">POST /api/v1/dm</h3>
<pre class="small bg-dark text-light p-3 rounded">curl -sS -X POST "http://&lt;host&gt;:&lt;port&gt;/api/v1/dm" \\
  -H "Authorization: Bearer YOUR_TOKEN" \\
  -H "Content-Type: application/json" \\
  -d '{{"node_id":"!aabbccdd","text":"Hallo","channel":2,"interface":1}}'</pre>
<p class="small"><code>node_id</code>: <code>!hex</code>, Dezimalnummer oder NodeDB-Name.
  Nur Einzelempfänger: Rundruf (<code>!ffffffff</code>, <code>0</code>) und der Bot selbst werden abgelehnt.
  <code>channel</code>/<code>interface</code> optional (Defaults wie Admin-Chat); angenommen werden nur
  verbundene Interfaces und am Funkgerät eingerichtete Kanäle.
  Antwort <code>200</code>: <code>{{ok,message,dest_node,dest_node_id}}</code>;
  Fehler u. a. <code>400</code> Validierung / <code>dest_not_resolved</code> / <code>text_too_long</code> /
  <code>invalid_channel_or_interface</code>, <code>429</code> Limit bzw. Sendebudget
  (<code>send_budget_exceeded</code>), <code>502</code> Sendefehler.</p>

<h3 class="h6 mt-3">GET /api/v1/whoami</h3>
<pre class="small bg-dark text-light p-3 rounded">curl -sS "http://&lt;host&gt;:&lt;port&gt;/api/v1/whoami" \\
  -H "Authorization: Bearer YOUR_TOKEN"</pre>
<p class="small">Liefert <code>{{ok,radios:[{{interface,node_num,node_id}}]}}</code>
  (nicht initialisierte Interfaces / Platzhalter 777 werden gefiltert).</p>

<p class="small text-muted">Sicherheit: Token geheim halten, Web-UI nur im LAN/VPN oder hinter Reverse-Proxy,
  starken Admin-Login nutzen. Kein Delivery-Status-Endpunkt in v1 (ACK-Statistik bleibt bot-seitig).</p>

<h3 class="h6 mt-3">Warn-Gateways (DAB+): /api/v1/warnings/…</h3>
<p class="small">Am selben Port liefern die Warn-Gateways ab. Sie nutzen nicht den Key von dieser Seite:
  Jedes Gateway bekommt einen eigenen Token unter <a href="/warnungen">Warnungen</a>, und der gilt nur für
  diese Pfade. Der Schalter „Service-API“ oben wirkt auf sie nicht; zuständig sind
  <code>[warnings]</code> und <code>[warnIngest]</code>.</p>

<h2 class="h5 section-title mt-4">Request-Log</h2>
<p class="small text-muted">Laufzeit-Puffer (max. 200) und Anhang in <code>logs/service_api.log</code>.
  Tokens werden nicht geloggt.</p>
<form method="post" class="mb-2">
  <button type="submit" name="action" value="clear_logs" class="btn btn-sm btn-outline-secondary">
    Anzeige leeren</button>
</form>
<div class="table-scroll">
<table class="nodes-table table-dark table-bordered">
<thead><tr><th>Zeit</th><th>Request</th><th>Status</th><th>IP</th><th>Ziel</th><th>Info</th></tr></thead>
<tbody>{"".join(log_rows)}</tbody>
</table>
</div>
"""
        resp = make_response(
            _render_admin_template(
                """
  {{ body|safe }}
""",
                title="Service-API",
                active_tab="api",
                body=Markup(body),
            )
        )
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/live/messages")
    @login_required
    def live_messages():
        return _render_mesh_chat_page(
            kind="channel",
            active_tab="messages",
            title="Kanal-Nachrichten",
        )

    @app.route("/nodes")
    @login_required
    def nodes_list():
        from modules import admin_web_ops as ops

        try:
            ifaces = ops.iter_radio_interfaces()
        except Exception as e:
            return (_render_admin_template("""
  <p class="alert alert-danger">System-Modul: {{ err }}</p>
  <a href="{{ url_for('nodes_list') }}" class="btn btn-outline-secondary btn-sm">Zurück</a>
""",
                    title="NodeDB",
                    active_tab="nodes",
                    err=str(e),
                ),
                500,
            )

        if not ifaces:
            body = '<p class="alert alert-info">Keine aktive Meshtastic-Schnittstelle (Bot läuft ohne Radio oder noch nicht verbunden).</p>'
        else:
            try:
                q = request.args.get("iface", type=int)
            except Exception:
                q = None
            iface_id = q if q in ifaces else ifaces[0]
            err, rows = ops.list_node_rows(iface_id)
            if err:
                body = f'<p class="alert alert-danger">{err}</p>'
            else:
                from modules import admin_node_config as node_cfg

                rows = ops.sort_rows_favorites_first(rows)
                role_hint = ops.local_device_role_hint(ops._system_mod().__dict__.get(f"interface{iface_id}"))
                role_hint_html = (
                    f'<p class="alert alert-warning small py-2 mb-2">{html_escape(role_hint)}</p>'
                    if role_hint
                    else ""
                )
                csrf_token = html_escape(node_cfg.ensure_csrf_token(session), quote=True)
                can_write_nodes = current_user.can_write("nodes")
                th = ops.nodedb_sortable_th
                rows_html = []
                for r in rows:
                    del_btn = ""
                    if not can_write_nodes:
                        del_btn = ""
                    elif not r["is_self"]:
                        del_btn = (
                            f'<form method="post" action="{url_for("nodes_remove")}" style="display:inline" '
                            f'onsubmit="return confirm(\'Knoten {r["num"]} wirklich aus der NodeDB entfernen?\');">'
                            f'<input type="hidden" name="iface_id" value="{iface_id}">'
                            f'<input type="hidden" name="node_num" value="{r["num"]}">'
                            f'<button type="submit" class="btn btn-sm btn-danger">Entfernen</button></form>'
                        )
                    else:
                        del_btn = '<span class="text-muted">(lokal)</span>'
                    is_fav = bool(r.get("favorite"))
                    if not can_write_nodes:
                        fav_btn = (
                            f'<span class="{"text-warning" if is_fav else "text-muted"}" '
                            f'title="Nur Lesen">{"★" if is_fav else "☆"}</span>'
                        )
                    else:
                        fav_btn = (
                            f'<form method="post" action="{url_for("nodes_favorite")}" class="d-inline">'
                            f'<input type="hidden" name="csrf_token" value="{csrf_token}">'
                            f'<input type="hidden" name="iface_id" value="{iface_id}">'
                            f'<input type="hidden" name="node_num" value="{r["num"]}">'
                            f'<input type="hidden" name="favorite" value="{0 if is_fav else 1}">'
                            f'<button type="submit" class="btn btn-sm btn-link p-0 '
                            f'{"text-warning" if is_fav else "text-muted"}" '
                            f'title="{"Favorit entfernen" if is_fav else "Als Favorit markieren"}" '
                            f'aria-label="{"Favorit entfernen" if is_fav else "Als Favorit markieren"}" '
                            f'aria-pressed="{"true" if is_fav else "false"}">'
                            f'{"★" if is_fav else "☆"}</button></form>'
                        )
                    if r["is_self"]:
                        fav_btn = '<span class="text-muted" title="Eigene Node">—</span>'
                    rows_html.append(
                        f'<tr id="node-{r["num"]}"{ops.nodedb_row_attrs(r)}>'
                        f'<td class="cell-fav text-center">{fav_btn}</td>'
                        f'<td class="cell-num"><code>{r["num"]}</code></td>'
                        f'<td class="cell-node-id"><code>{r["node_id"]}</code></td>'
                        f'<td class="cell-short">{r["shortName"]}</td>'
                        f'<td class="cell-name"><span class="cell-value">{r["longName"]}</span></td>'
                        f'<td class="cell-location"><span class="cell-value">{r["location_html"]}</span></td>'
                        f'<td class="cell-bw"><span class="cell-value">{r.get("blitzwatch_html", "—")}</span></td>'
                        f'<td class="cell-heard">{r["lastHeard"]}</td>'
                        f'<td class="cell-hops">{r["hops_html"]}</td>'
                        f'<td class="cell-transport">{r["transport_html"]}</td>'
                        f'<td class="cell-snr">{html_escape(str(r["snr"]))}</td>'
                        f'<td class="cell-actions">{del_btn}</td>'
                        "</tr>"
                    )
                fav_hint = (
                    '<p class="small text-muted mb-1">★ = Favorit setzen · Spaltenkopf klicken zum Sortieren '
                    "(ohne Sortierung: Favoriten oben)</p>"
                    if can_write_nodes
                    else '<p class="small text-muted mb-1">Nur Lesen — Favoriten und Entfernen gesperrt. '
                    "Spaltenkopf klicken zum Sortieren.</p>"
                )
                head = (
                    "<tr>"
                    + th("★", "fav", sort_type="num", title="Favoriten stehen oben, solange keine Spalte sortiert ist")
                    + th("Nr.", "num", sort_type="num")
                    + th("Node ID", "id", sort_type="text")
                    + th("Kurz", "short", sort_type="text")
                    + th("Lang", "long", sort_type="text")
                    + th("Standort", "loc", sort_type="text")
                    + th("Blitzwatch", "bw", sort_type="num")
                    + th("Zuletzt", "heard", sort_type="num")
                    + th("Hops", "hops", sort_type="num", title="Hops bis zum Knoten (NodeInfo hopsAway)")
                    + th("Weg", "transport", sort_type="text", title="Letzter Empfangsweg: MQTT oder Funk (LoRa)")
                    + th("SNR", "snr", sort_type="num")
                    + "<th></th></tr>"
                )
                body = f"""
{role_hint_html}{fav_hint}
<div class="nodedb-search-block">
{ops.nodedb_search_toolbar_html()}
<div class="table-scroll"><table class="nodes-table table-dark table-bordered" data-nodedb-table="admin-nodes">
<thead>{head}</thead>
<tbody>{"".join(rows_html)}
<tr class="nodedb-search-empty" hidden><td colspan="12" class="text-muted small">Keine Treffer für die Suche.</td></tr>
</tbody></table></div>
</div>
<script src="/static/portal/nodedb-search.js"></script>
<script src="/static/portal/nodedb-sort.js"></script>"""

        return _render_admin_template("""
  {{ body }}
""",
            title="NodeDB",
            active_tab="nodes",
            body=Markup(body),
        )

    @app.route("/nodes/favorite", methods=["POST"])
    @login_required
    @limiter.limit("60 per minute")
    def nodes_favorite():
        from modules import admin_node_config as node_cfg
        from modules import admin_web_ops as ops

        try:
            iface_id = int(request.form.get("iface_id", "1"))
            node_num = int(request.form.get("node_num", "0"))
        except ValueError:
            flash("Ungültige Parameter.", "error")
            return redirect(url_for("nodes_list"))
        if iface_id < 1 or iface_id > 9 or node_num <= 0:
            flash("Ungültige Parameter.", "error")
            return redirect(url_for("nodes_list", iface=iface_id))
        if not node_cfg.csrf_ok(session, request.form):
            flash("Sicherheits-Token fehlt oder ist abgelaufen — bitte die Seite neu laden.", "error")
            return redirect(url_for("nodes_list", iface=iface_id))
        want = request.form.get("favorite") == "1"
        ok, msg = ops.set_node_favorite_on_radio(iface_id, node_num, want)
        flash(msg, "success" if ok else "error")
        return redirect(url_for("nodes_list", iface=iface_id) + f"#node-{node_num}")

    @app.route("/nodes/remove", methods=["POST"])
    @login_required
    @limiter.limit("30 per minute")
    def nodes_remove():
        from modules import admin_web_ops as ops

        try:
            iface_id = int(request.form.get("iface_id", "1"))
            node_num = int(request.form.get("node_num", "0"))
        except ValueError:
            flash("Ungültige Parameter.", "error")
            return redirect(url_for("nodes_list"))
        if iface_id < 1 or iface_id > 9 or node_num <= 0:
            flash("Ungültige Parameter.", "error")
            return redirect(url_for("nodes_list", iface=iface_id))
        if not awa.csrf_ok(session, request.form):
            flash(awa.CSRF_FAIL_MESSAGE, "error")
            return redirect(url_for("nodes_list", iface=iface_id))
        msg = ops.remove_node_from_radio(iface_id, node_num)
        if msg.startswith("Fehler") or msg.startswith("Der eigene") or msg.startswith("Interface"):
            flash(msg, "error")
        else:
            flash(msg, "success")
        return redirect(url_for("nodes_list", iface=iface_id))

    @app.route("/node-settings", methods=["GET", "POST"])
    @login_required
    @limiter.limit("20 per minute", methods=["POST"])
    def node_settings_index():
        from modules import admin_node_config as node_cfg
        from modules import admin_web_ops as ops

        try:
            ifaces = ops.iter_radio_interfaces()
        except Exception as e:
            return (
                _render_admin_template(
                    """
  <p class="alert alert-danger">System-Modul: {{ err }}</p>
""",
                    title="Node Settings",
                    active_tab="nodesettings",
                    err=str(e),
                ),
                500,
            )

        redirect_kw: dict = {}
        if not ifaces:
            body = (
                '<p class="alert alert-info">Keine aktive Meshtastic-Schnittstelle '
                "(Bot läuft ohne Radio oder noch nicht verbunden).</p>"
            )
        else:
            iface_id = ifaces[0]
            tab = node_cfg.tab_by_key(request.args.get("tab")).key
            if tab != node_cfg.DEFAULT_TAB:
                redirect_kw["tab"] = tab

            if request.method == "POST":
                try:
                    ok, msg = node_cfg.dispatch_post(iface_id, request.form, session)
                except Exception as e:
                    from modules.log import logger

                    logger.exception("Admin: Node Settings speichern fehlgeschlagen")
                    ok, msg = False, f"Speichern fehlgeschlagen: {e!s}"
                flash(msg, "success" if ok else "error")
                return redirect(url_for("node_settings_index", **redirect_kw))

            try:
                body = node_cfg.build_node_settings_tab_page(
                    tab,
                    iface_id=iface_id,
                    base_url=url_for("node_settings_index"),
                    csrf_token=node_cfg.ensure_csrf_token(session),
                    refresh=request.args.get("refresh") == "1",
                    read_strings=request.args.get("read") == "1",
                )
            except Exception as e:
                from modules.log import logger

                logger.exception("Admin: Node Settings laden fehlgeschlagen")
                body = (
                    '<p class="alert alert-danger">Seite konnte nicht geladen werden: '
                    f"{html_escape(str(e))}</p>"
                )

        return _render_admin_template(
            """
  {{ body }}
""",
            title="Node Settings",
            active_tab="nodesettings",
            body=Markup(body),
        )

    @app.route("/mesh-admin", methods=["GET", "POST"])
    @login_required
    def mesh_admin_index():
        from modules import admin_web_ops as ops

        iface_q = request.args.get("iface", type=int)
        redirect_kw = {"iface": iface_q} if iface_q else {}

        if request.method == "POST":
            action = (request.form.get("action") or "").strip()
            current = ops.read_mesh_admin_list()
            try:
                post_iface = int(request.form.get("iface_id") or "0")
            except (TypeError, ValueError):
                post_iface = 0
            if post_iface > 0:
                redirect_kw["iface"] = post_iface

            if action == "add":
                nid = ops.normalize_ban_node_id(request.form.get("node_id", ""))
                if not nid:
                    flash("Ungültige Knoten-ID (Dezimalzahl oder !xxxxxxxx).", "error")
                elif nid in current:
                    flash(f"Knoten {nid} ist bereits Mesh-Admin.", "info")
                else:
                    current.append(nid)
                    try:
                        ops.save_mesh_admin_list(current)
                    except OSError as e:
                        flash(f"Speichern fehlgeschlagen: {e!s}", "error")
                    else:
                        flash(f"Knoten {nid} als Mesh-Admin eingetragen.", "success")
            elif action == "remove":
                nid = (request.form.get("node_id") or "").strip()
                if nid in current:
                    current = [x for x in current if x != nid]
                    try:
                        ops.save_mesh_admin_list(current)
                    except OSError as e:
                        flash(f"Speichern fehlgeschlagen: {e!s}", "error")
                    else:
                        flash(f"Knoten {nid} ist kein Mesh-Admin mehr.", "success")
                else:
                    flash("Knoten ist kein Mesh-Admin.", "error")
            elif action == "save":
                lines = (request.form.get("admin_list_text") or "").splitlines()
                merged = [ln.strip() for ln in lines if ln.strip()]
                try:
                    ops.save_mesh_admin_list(merged)
                except OSError as e:
                    flash(f"Speichern fehlgeschlagen: {e!s}", "error")
                else:
                    flash(f"Mesh-Admin-Liste gespeichert ({len(merged)} Einträge).", "success")
            else:
                flash("Unbekannte Aktion.", "error")
            return redirect(url_for("mesh_admin_index", **redirect_kw))

        admins = ops.read_mesh_admin_list()
        admin_set = set(admins)

        admin_rows = []
        for nid in sorted(admins, key=lambda x: int(x) if x.isdigit() else 0):
            label = html_escape(ops.ban_node_label(nid))
            try:
                hex_h = html_escape(f"!{int(nid):08x}")
            except (TypeError, ValueError):
                hex_h = html_escape(nid)
            admin_rows.append(
                "<tr>"
                f"<td><code>{html_escape(nid)}</code></td>"
                f"<td><code>{hex_h}</code></td>"
                f"<td>{label}</td>"
                f'<td><form method="post" style="display:inline" '
                f'onsubmit="return confirm(\'Mesh-Admin {html_escape(nid)} entfernen?\');">'
                '<input type="hidden" name="action" value="remove">'
                f'<input type="hidden" name="node_id" value="{html_escape(nid)}">'
                '<button type="submit" class="btn btn-sm btn-outline-danger">Entfernen</button>'
                "</form></td>"
                "</tr>"
            )
        admin_table = (
            "".join(admin_rows)
            if admin_rows
            else '<tr><td colspan="4">Noch keine Mesh-Admins eingetragen.</td></tr>'
        )
        list_text = "\n".join(admins)

        nodedb_block = (
            '<p class="alert alert-info">Keine aktive Meshtastic-Schnittstelle — '
            "NodeDB-Auswahl nicht verfügbar. Knoten-ID manuell eintragen.</p>"
        )
        try:
            ifaces = ops.iter_radio_interfaces()
        except Exception as e:
            nodedb_block = f'<p class="alert alert-danger">{html_escape(str(e))}</p>'
            ifaces = []

        if ifaces:
            q = request.args.get("iface", type=int)
            iface_id = q if q in ifaces else ifaces[0]
            err, rows = ops.list_node_rows(iface_id)
            if err:
                nodedb_block = f'<p class="alert alert-danger">{html_escape(err)}</p>'
            else:
                tab_parts = []
                for i in ifaces:
                    cls = "btn-light" if i == iface_id else "btn-outline-secondary"
                    tab_parts.append(
                        f'<a class="btn btn-sm {cls}" href="{url_for("mesh_admin_index", iface=i)}">IF {i}</a>'
                    )
                tabs = " ".join(tab_parts)
                node_rows = []
                for r in rows:
                    num = str(r["num"])
                    if r["is_self"]:
                        admin_cell = '<span class="text-muted">(lokal)</span>'
                    elif num in admin_set:
                        admin_cell = (
                            '<span class="badge bg-success me-1">Admin</span>'
                            f'<form method="post" style="display:inline">'
                            '<input type="hidden" name="action" value="remove">'
                            f'<input type="hidden" name="node_id" value="{html_escape(num)}">'
                            f'<input type="hidden" name="iface_id" value="{iface_id}">'
                            '<button type="submit" class="btn btn-sm btn-outline-danger">Entfernen</button>'
                            "</form>"
                        )
                    else:
                        admin_cell = (
                            f'<form method="post" style="display:inline">'
                            '<input type="hidden" name="action" value="add">'
                            f'<input type="hidden" name="node_id" value="{html_escape(num)}">'
                            f'<input type="hidden" name="iface_id" value="{iface_id}">'
                            '<button type="submit" class="btn btn-sm btn-success">+ Admin</button>'
                            "</form>"
                        )
                    node_rows.append(
                        f"<tr{ops.nodedb_row_search_attr(r)}>"
                        f'<td class="cell-num"><code>{r["num"]}</code></td>'
                        f'<td class="cell-node-id"><code>{r["node_id"]}</code></td>'
                        f'<td class="cell-short">{r["shortName"]}</td>'
                        f'<td class="cell-name"><span class="cell-value">{r["longName"]}</span></td>'
                        f'<td class="cell-location"><span class="cell-value">{r["location_html"]}</span></td>'
                        f'<td class="cell-actions">{admin_cell}</td>'
                        "</tr>"
                    )
                nodedb_block = f"""
<p class="small text-muted mb-2">Aus NodeDB (Schnittstelle): {tabs}</p>
<div class="nodedb-search-block">
{ops.nodedb_search_toolbar_html()}
<div class="table-scroll"><table class="nodes-table table-dark table-bordered" data-nodedb-table="admin-meshadmin-nodes">
<thead><tr><th>Nr.</th><th>Node ID</th><th>Kurz</th><th>Lang</th><th>Standort</th><th>Admin</th></tr></thead>
<tbody>{"".join(node_rows) if node_rows else '<tr><td colspan="6">Keine Knoten in der NodeDB.</td></tr>'}
<tr class="nodedb-search-empty" hidden><td colspan="6" class="text-muted small">Keine Treffer für die Suche.</td></tr>
</tbody></table></div>
</div>
<script src="/static/portal/nodedb-search.js"></script>"""

        body = (
            '<p class="small text-muted">'
            "Mesh-Admins (<code>[bbs] bbs_admin_list</code>) dürfen u. a. fremde BBS-Beiträge löschen, "
            "<code>bannode</code> per DM nutzen und weitere Admin-Befehle. "
            "Web-Login (<code>[webAdmin]</code>) ist davon getrennt.</p>"
            "<h2 class=\"h5 section-title mt-3\">Aktuelle Mesh-Admins</h2>"
            '<form method="post" class="row g-2 align-items-end mb-3">'
            '<input type="hidden" name="action" value="add">'
            '<div class="col-md-8">'
            '<label class="form-label small">Knoten-ID manuell</label>'
            '<input type="text" name="node_id" class="form-control" '
            'placeholder="Dezimal-ID oder !a1b2c3d4" required>'
            "</div>"
            '<div class="col-md-4">'
            '<button type="submit" class="btn btn-success w-100">Als Admin hinzufügen</button>'
            "</div></form>"
            '<div class="table-scroll"><table class="nodes-table table-dark table-bordered">'
            "<thead><tr><th>Node-ID</th><th>Hex</th><th>Anzeige</th><th></th></tr></thead>"
            f"<tbody>{admin_table}</tbody></table></div>"
            '<form method="post" class="mt-3">'
            '<input type="hidden" name="action" value="save">'
            '<label class="form-label small">Liste bearbeiten (eine Node-ID pro Zeile)</label>'
            f'<textarea name="admin_list_text" rows="6" class="form-control font-monospace mb-2">'
            f"{html_escape(list_text)}</textarea>"
            '<button type="submit" class="btn btn-success">Speichern</button>'
            "</form>"
            '<h2 class="h5 section-title mt-4">Aus NodeDB übernehmen</h2>'
            f"{nodedb_block}"
        )

        return _render_admin_template(
            """
  {{ body|safe }}
""",
            title="Mesh-Admin",
            active_tab="meshadmin",
            body=Markup(body),
        )

    @app.route("/motd", methods=["GET", "POST"])
    @login_required
    def motd_edit():
        from modules import admin_web_ops as ops
        import modules.settings as st

        if request.method == "POST":
            text = request.form.get("motd", "")
            try:
                enabled, iface, channel, mode, interval, sched_time = ops.parse_broadcast_schedule_form(
                    request.form
                )
            except ValueError:
                flash("Interface/Kanal ungültig.", "error")
                return redirect(url_for("motd_edit"))
            # Format immer prüfen (auch ausgeschaltet): die Werte landen in config.ini
            # und im Formular.
            err = ops.validate_broadcast_schedule_format(mode, interval, sched_time)
            if not err and enabled:
                err = ops.validate_broadcast_schedule(mode, interval, sched_time)
            if err:
                flash(err, "error")
                return redirect(url_for("motd_edit"))
            try:
                ops.save_motd_to_config(text)
                ops.save_motd_broadcast_to_config(
                    enabled, iface, channel, mode, interval, sched_time
                )
                ops.rebuild_scheduler_jobs()
            except Exception as e:
                flash(f"Speichern fehlgeschlagen: {e!s}", "error")
            else:
                flash("MOTD und Versandzeit gespeichert.", "success")
                if enabled:
                    flash(
                        "Zeitplan ist aktiv und greift sofort (kein Bot-Neustart nötig), solange der Bot läuft.",
                        "info",
                    )
            return redirect(url_for("motd_edit"))

        bc_form = ops.broadcast_schedule_form_html(
            enabled=st.motd_broadcast_enabled,
            iface=st.motd_broadcast_interface,
            channel=st.motd_broadcast_channel,
            mode=st.motd_broadcast_mode,
            interval=st.motd_broadcast_interval,
            sched_time=st.motd_broadcast_time,
            config_section="motdBroadcast",
        )
        return _render_admin_html(
            f"""
  <form method="post">
    <h2 class="h5 mb-3">MOTD-Text</h2>
    <textarea name="motd" rows="8" class="form-control mb-3">{html_escape(str(st.MOTD))}</textarea>
"""
            + bc_form
            + """
    <button type="submit" class="btn btn-success w-100">Speichern</button>
  </form>
  <p class="small text-muted mt-3">Text in <code>[general] motd</code>; Versand in <code>[motdBroadcast]</code>.</p>
""",
            title="MOTD",
            active_tab="motd",
        )

    @app.route("/scheduler", methods=["GET", "POST"])
    @login_required
    def scheduler_edit():
        from modules import admin_web_ops as ops
        import modules.settings as st

        if request.method == "POST":
            try:
                enabled = request.form.get("enabled") == "on"
                iface = int(request.form.get("interface", "1"))
                channel = int(request.form.get("channel", "0"))
            except ValueError:
                flash("Interface/Kanal ungültig.", "error")
                return redirect(url_for("scheduler_edit"))
            message = request.form.get("message", "")
            sched_motd = request.form.get("schedulerMotd") == "on"
            value = (request.form.get("value") or "").strip()
            interval = request.form.get("interval", "")
            sched_time = request.form.get("time", "")
            if not value:
                flash("Bitte einen Zeitplantyp aus der Liste wählen.", "error")
                return redirect(url_for("scheduler_edit"))
            try:
                ops.save_scheduler_to_config(
                    enabled, iface, channel, message, sched_motd, value, interval, sched_time
                )
            except Exception as e:
                flash(f"Speichern fehlgeschlagen: {e!s}", "error")
                return redirect(url_for("scheduler_edit"))

            ops.rebuild_scheduler_jobs()
            if enabled:
                flash("Scheduler-Einstellungen gespeichert; Jobliste wurde neu aufgebaut und greift sofort.", "success")
            else:
                flash(
                    "Allgemeiner Scheduler deaktiviert. MOTD-/News-Versand bleibt aktiv, falls dort eingeschaltet.",
                    "info",
                )

            return redirect(url_for("scheduler_edit"))

        prev = "True" if st.scheduler_enabled else "False"
        chk_en = " checked" if st.scheduler_enabled else ""
        chk_sm = " checked" if st.schedulerMotd else ""
        schedule_fields = Markup(
            ops.scheduler_schedule_fields_html(
                value=st.schedulerValue or "",
                interval=st.schedulerInterval or "1",
                sched_time=st.schedulerTime or "",
            )
        )
        iface_sel = Markup(
            ops.iface_select_html("interface", st.schedulerInterface, element_id="sched-iface")
        )
        channel_sel = Markup(
            ops.channel_select_html(
                "channel",
                st.schedulerChannel,
                iface_id=st.schedulerInterface,
                element_id="sched-channel",
            )
        )

        return _render_admin_template("""
  <form method="post">
    <input type="hidden" name="_prev_enabled" value="{{ prev }}">
    <div class="form-check mb-3">
      <input class="form-check-input" type="checkbox" name="enabled" id="sen"{{ chk_en|safe }}>
      <label class="form-check-label" for="sen">Scheduler aktiv</label>
    </div>
    <div class="row mb-3">
      <div class="col-md-6"><label class="form-label" for="sched-iface">Interface (Radio)</label>
        {{ iface_sel }}</div>
      <div class="col-md-6"><label class="form-label" for="sched-channel">Kanal</label>
        {{ channel_sel }}</div>
    </div>
    <div class="form-check mb-2">
      <input class="form-check-input" type="checkbox" name="schedulerMotd" id="sm"{{ chk_sm|safe }}>
      <label class="form-check-label" for="sm">MOTD als geplante Nachricht verwenden (statt Textfeld)</label>
    </div>
    <label class="form-label">Nachricht (nur wenn MOTD-Haken aus)</label>
    <textarea name="message" rows="3" class="form-control mb-3">{{ msg }}</textarea>

    {{ schedule_fields }}

    <p class="small text-muted mb-3">
      Unabhängig von MOTD-/News-Versand. Die graue Zusammenfassung zeigt, wie der Zeitplan gelesen wird.
    </p>

    <input type="submit" value="Speichern" class="btn btn-success w-100">
  </form>
  <p class="small text-muted mt-3">Vollständige Optionen: <code>config.template</code> → <code>[scheduler]</code>.</p>
""",
            title="Scheduler",
            active_tab="scheduler",
            prev=prev,
            chk_en=chk_en,
            chk_sm=chk_sm,
            iface_sel=iface_sel,
            channel_sel=channel_sel,
            msg=st.schedulerMessage,
            schedule_fields=schedule_fields,
        )

    @app.route("/banlist", methods=["GET", "POST"])
    @login_required
    def banlist_index():
        from modules import admin_web_ops as ops
        import modules.settings as st

        ban_path = ops.ban_list_file_path()
        can_write_ban = current_user.can_write("banlist")

        if request.method == "POST":
            action = (request.form.get("action") or "").strip()
            current = ops.read_ban_list_file()
            if not current:
                current = list(st.bbs_ban_list)

            if action == "add":
                nid = ops.normalize_ban_node_id(request.form.get("node_id", ""))
                if not nid:
                    flash("Ungültige Knoten-ID (Dezimalzahl oder !xxxxxxxx).", "error")
                elif nid in current:
                    flash(f"Knoten {nid} steht bereits auf der Banliste.", "info")
                else:
                    current.append(nid)
                    try:
                        ops.save_ban_list(current)
                    except OSError as e:
                        flash(f"Speichern fehlgeschlagen: {e!s}", "error")
                    else:
                        flash(f"Knoten {nid} zur Banliste hinzugefügt.", "success")
            elif action == "remove":
                nid = (request.form.get("node_id") or "").strip()
                if nid in current:
                    current = [x for x in current if x != nid]
                    try:
                        ops.save_ban_list(current)
                    except OSError as e:
                        flash(f"Speichern fehlgeschlagen: {e!s}", "error")
                        return redirect(url_for("banlist_index"))
                    auto = getattr(st, "autoBanlist", None)
                    if isinstance(auto, list) and nid in auto:
                        auto.remove(nid)
                        try:
                            from modules.system import save_autoBanList
                            save_autoBanList()
                        except Exception:
                            pass
                    flash(f"Knoten {nid} von der Banliste entfernt.", "success")
                else:
                    flash("Knoten nicht auf der Banliste.", "error")
            elif action == "save":
                lines = (request.form.get("ban_list_text") or "").splitlines()
                merged = [ln.strip() for ln in lines if ln.strip()]
                try:
                    ops.save_ban_list(merged)
                except OSError as e:
                    flash(f"Speichern fehlgeschlagen: {e!s}", "error")
                else:
                    flash(f"Banliste gespeichert ({len(merged)} Einträge).", "success")
            elif action == "reload":
                ops.reload_ban_list_runtime()
                flash("Banliste von der Datei neu geladen.", "success")
            else:
                flash("Unbekannte Aktion.", "error")
            return redirect(url_for("banlist_index"))

        banned = ops.read_ban_list_file()
        if not banned:
            banned = ops.reload_ban_list_runtime()

        rows_html = []
        for nid in sorted(banned, key=lambda x: int(x) if x.isdigit() else 0):
            label = html_escape(ops.ban_node_label(nid))
            try:
                hex_h = html_escape(f"!{int(nid):08x}")
            except (TypeError, ValueError):
                hex_h = html_escape(nid)
            action_cell = "—"
            if can_write_ban:
                action_cell = (
                    f'<form method="post" style="display:inline" '
                    f'onsubmit="return confirm(\'Knoten {html_escape(nid)} von der Banliste entfernen?\');">'
                    f'<input type="hidden" name="action" value="remove">'
                    f'<input type="hidden" name="node_id" value="{html_escape(nid)}">'
                    '<button type="submit" class="btn btn-sm btn-danger">Entfernen</button>'
                    "</form>"
                )
            rows_html.append(
                "<tr>"
                f'<td class="cell-num"><code>{html_escape(nid)}</code></td>'
                f'<td class="cell-node-id"><code>{hex_h}</code></td>'
                f'<td class="cell-name"><span class="cell-value">{label}</span></td>'
                f'<td class="cell-actions">{action_cell}</td>'
                "</tr>"
            )
        table = (
            "".join(rows_html)
            if rows_html
            else '<tr><td colspan="4">Keine gesperrten Knoten.</td></tr>'
        )

        auto_rows = getattr(st, "autoBanlist", None) or []
        auto_html = ""
        if auto_rows:
            auto_items = "".join(
                f"<li><code>{html_escape(str(n))}</code></li>"
                for n in auto_rows
                if str(n).strip()
            )
            auto_html = (
                '<div class="alert alert-secondary mt-3 mb-0">'
                "<strong>Auto-Ban (laufende Sitzung):</strong> "
                f"{len(auto_rows)} Knoten · wird beim Neustart zurückgesetzt, "
                "steht nicht in <code>bbs_ban_list.txt</code>."
                f'<ul class="small mb-0 mt-2">{auto_items}</ul></div>'
            )

        list_text = "\n".join(banned)
        ro_note = (
            ""
            if can_write_ban
            else '<p class="alert alert-info small">Nur Lesen — Änderungen sind für Manager gesperrt.</p>'
        )
        write_forms = ""
        if can_write_ban:
            write_forms = (
                '<form method="post" class="row g-2 align-items-end mb-3">'
                '<input type="hidden" name="action" value="add">'
                '<div class="col-md-8">'
                '<label class="form-label small">Knoten sperren</label>'
                '<input type="text" name="node_id" class="form-control" '
                'placeholder="Dezimal-ID oder !a1b2c3d4" required>'
                "</div>"
                '<div class="col-md-4">'
                '<button type="submit" class="btn btn-danger w-100">Hinzufügen</button>'
                "</div></form>"
            )
        if can_write_ban:
            edit_block = (
                '<form method="post" class="mt-3">'
                '<input type="hidden" name="action" value="save">'
                '<label class="form-label small">Banliste bearbeiten (eine Node-ID pro Zeile)</label>'
                f'<textarea name="ban_list_text" rows="8" class="form-control font-monospace mb-2">'
                f"{html_escape(list_text)}</textarea>"
                '<div class="d-flex flex-wrap gap-2">'
                '<button type="submit" class="btn btn-success">Speichern</button>'
                "</div></form>"
                '<form method="post" class="d-inline ms-2">'
                '<input type="hidden" name="action" value="reload">'
                '<button type="submit" class="btn btn-outline-secondary">Von Datei neu laden</button>'
                "</form>"
            )
        else:
            edit_block = (
                '<label class="form-label small mt-3">Banliste (nur Anzeige)</label>'
                f'<textarea rows="8" class="form-control font-monospace mb-2" readonly>'
                f"{html_escape(list_text)}</textarea>"
            )
        body = (
            f"{ro_note}"
            f'<p class="small text-muted">Datei: <code>{html_escape(ban_path)}</code> · '
            f"Config: <code>[bbs] bbs_ban_list</code> · "
            f"{len(banned)} Eintrag/Einträge</p>"
            f"{write_forms}"
            '<div class="table-scroll"><table class="nodes-table table-dark table-bordered" '
            'data-nodedb-table="admin-banlist">'
            "<thead><tr><th>Node-ID</th><th>Hex</th><th>Anzeige</th><th></th></tr></thead>"
            f"<tbody>{table}</tbody></table></div>"
            f"{edit_block}"
            '<p class="small text-muted mt-2 mb-0">'
            "Gesperrte Knoten können keine BBS-Beiträge mehr posten. "
            "Im Mesh: <code>bannode add/remove/list</code> (nur per DM, Admin).</p>"
            f"{auto_html}"
        )
        return _render_admin_template(
            """
  {{ body|safe }}
""",
            title="Banliste",
            active_tab="banlist",
            body=Markup(body),
        )

    @app.route("/limits", methods=["GET", "POST"])
    @login_required
    def limits_index():
        from modules import admin_web_ops as ops
        import modules.settings as st

        can_write_limits = current_user.can_write("limits")

        if request.method == "POST" and (request.form.get("action") or "") == "save_limits":
            try:
                enabled = request.form.get("cmdRateLimitEnabled") in ("1", "on", "true", "True")
                notify = request.form.get("cmdRateLimitNotifyOnce") in ("1", "on", "true", "True")
                max_c = int(request.form.get("cmdRateLimitMax") or 3)
                window = int(request.form.get("cmdRateLimitWindow") or 60)
                cool = int(request.form.get("cmdExpensiveCooldownSec") or 45)
                cmds = ops.normalize_expensive_commands(
                    request.form.get("cmdExpensiveCommands") or ""
                )
                full = ops.save_rate_limit_settings_to_config(
                    enabled=enabled,
                    max_cmds=max_c,
                    window_sec=window,
                    notify_once=notify,
                    expensive_cooldown=cool,
                    expensive_commands=cmds,
                )
                msg = "Limits gespeichert und übernommen."
                if not full:
                    msg += " Einige andere Config-Werte ggf. erst nach Bot-Neustart aktiv."
                flash(msg, "success")
            except OSError as e:
                if getattr(e, "errno", None) == 13:
                    flash(ops.runtime_file_permission_hint(st.config_file), "error")
                else:
                    flash(f"Speichern fehlgeschlagen: {e!s}", "error")
            except (TypeError, ValueError) as e:
                flash(f"Ungültige Eingabe: {e!s}", "error")
            except Exception as e:
                flash(f"Speichern fehlgeschlagen: {e!s}", "error")
            return redirect(url_for("limits_index"))

        enabled = getattr(st, "cmdRateLimitEnabled", True)
        max_c = getattr(st, "cmdRateLimitMax", 3)
        window = getattr(st, "cmdRateLimitWindow", 60)
        notify = getattr(st, "cmdRateLimitNotifyOnce", True)
        cool = getattr(st, "cmdExpensiveCooldownSec", 45)
        cmds = getattr(st, "cmdExpensiveCommands", [])
        if isinstance(cmds, str):
            cmds = ops.normalize_expensive_commands(cmds)

        settings_html = ops.build_limits_settings_html(
            enabled=bool(enabled),
            max_cmds=int(max_c or 3),
            window_sec=int(window or 60),
            notify_once=bool(notify),
            expensive_cooldown=int(cool or 0),
            expensive_commands=list(cmds) if isinstance(cmds, (list, tuple)) else [],
            form_action=url_for("limits_index"),
        )
        if not can_write_limits:
            settings_html = (
                '<p class="alert alert-info small">Nur Lesen — Limit-Einstellungen und Reset gesperrt.</p>'
                + settings_html.replace("<form ", '<form onsubmit="return false;" ')
                .replace('type="submit"', 'type="button" disabled')
                .replace("<input ", "<input disabled ")
                .replace("<textarea ", "<textarea disabled ")
            )

        if can_write_limits:
            reset_all_btn = (
                '<button type="button" id="limits-reset-all" class="btn btn-sm btn-outline-danger">'
                "Alle Zähler zurücksetzen</button>"
            )
            reset_col_header = "<th></th>"
            reset_handlers = """
  function resetNode(nodeId) {
    const body = new URLSearchParams();
    body.set("node_id", nodeId || "*");
    fetch(apiReset, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/x-www-form-urlencoded", Accept: "application/json" },
      body: body.toString(),
    })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (statusEl) statusEl.textContent = data.message || "Zurückgesetzt";
        load();
      })
      .catch(function (e) {
        if (statusEl) statusEl.textContent = "Reset fehlgeschlagen: " + e.message;
      });
  }
  document.getElementById("limits-reset-all").addEventListener("click", function () {
    if (confirm("Alle Rate-Limit-Zähler zurücksetzen?")) resetNode("*");
  });
  tbody.addEventListener("click", function (ev) {
    const btn = ev.target.closest(".limits-reset-one");
    if (!btn) return;
    resetNode(btn.getAttribute("data-node"));
  });
"""
        else:
            reset_all_btn = ""
            reset_col_header = ""
            reset_handlers = ""

        body = f"""
{settings_html}
<div class="section-card">
  <div class="d-flex flex-wrap justify-content-between align-items-start gap-2 mb-2">
    <div>
      <h2 class="h5 mb-1">Live-Nutzung</h2>
      <p class="small text-muted mb-0">Aktuelle Zähler pro Node im laufenden Fenster (Auto-Refresh 5 s).</p>
    </div>
    <div class="d-flex flex-wrap gap-2 align-items-center">
      <button type="button" id="limits-refresh" class="btn btn-sm btn-outline-secondary">Aktualisieren</button>
      {reset_all_btn}
    </div>
  </div>
  <span id="limits-status" class="small text-muted d-block mb-2"></span>
  <div class="table-scroll">
    <table class="nodes-table table-dark table-bordered" id="limits-table">
      <thead>
        <tr>
          <th>Node</th><th>Hex</th><th>Befehle</th><th>Status</th><th>Teure Cooldowns</th>{reset_col_header}
        </tr>
      </thead>
      <tbody id="limits-tbody">
        <tr><td colspan="6" class="text-muted">Lade …</td></tr>
      </tbody>
    </table>
  </div>
</div>
<script>
(function () {{
  const tbody = document.getElementById("limits-tbody");
  const statusEl = document.getElementById("limits-status");
  const apiGet = {json.dumps(url_for("api_admin_rate_limits"))};
  const apiReset = {json.dumps(url_for("api_admin_rate_limits_reset"))};
  const canWrite = {json.dumps(bool(can_write_limits))};

  function esc(s) {{
    const d = document.createElement("div");
    d.textContent = s == null ? "" : String(s);
    return d.innerHTML;
  }}

  function render(rows) {{
    if (!rows || !rows.length) {{
      tbody.innerHTML = '<tr><td colspan="6" class="text-muted">Keine Aktivität im aktuellen Fenster.</td></tr>';
      return;
    }}
    tbody.innerHTML = rows.map(function (r) {{
      const label = (r.short || r.long)
        ? esc(r.short || "") + (r.long && r.short !== r.long ? " · " + esc(r.long) : "")
        : esc(r.node_id);
      const exp = (r.expensive || []).map(function (e) {{
        return "!" + esc(e.cmd) + " (" + esc(e.remaining_sec) + "s)";
      }}).join(", ") || "—";
      const resetTd = canWrite
        ? ('<td><button type="button" class="btn btn-sm btn-outline-warning limits-reset-one" data-node="'
           + esc(r.node_id) + '">Reset</button></td>')
        : "";
      return "<tr>"
        + "<td>" + label + "<br><code class=\\"small\\">" + esc(r.node_id) + "</code></td>"
        + "<td><code>" + esc(r.hex) + "</code></td>"
        + "<td>" + esc(r.cmds_in_window) + " / " + esc(r.limit_max) + "</td>"
        + "<td>" + esc(r.status) + "</td>"
        + "<td class=\\"small\\">" + exp + "</td>"
        + resetTd
        + "</tr>";
    }}).join("");
  }}

  function load() {{
    fetch(apiGet, {{ credentials: "same-origin", headers: {{ Accept: "application/json" }} }})
      .then(function (r) {{ return r.json(); }})
      .then(function (data) {{
        render(data.rows || []);
        if (statusEl) statusEl.textContent = "Aktualisiert " + new Date().toLocaleTimeString("de-DE");
      }})
      .catch(function (e) {{
        if (statusEl) statusEl.textContent = "Fehler: " + e.message;
      }});
  }}

{reset_handlers}
  document.getElementById("limits-refresh").addEventListener("click", load);
  load();
  setInterval(load, 5000);
}})();
</script>
"""
        return _render_admin_template(
            """
  {{ body|safe }}
""",
            title="Limits",
            active_tab="limits",
            body=Markup(body),
        )


    @app.route("/api/admin/rate-limits")
    @login_required
    def api_admin_rate_limits():
        from modules.system import get_rate_limit_snapshot

        return jsonify({"rows": get_rate_limit_snapshot()})

    @app.route("/api/admin/rate-limits/reset", methods=["POST"])
    @login_required
    def api_admin_rate_limits_reset():
        from modules.system import reset_rate_limit

        node_id = (request.form.get("node_id") or request.json and request.json.get("node_id") or "*").strip()
        n = reset_rate_limit(None if node_id in ("*", "") else node_id)
        if node_id in ("*", ""):
            msg = f"Alle Zähler zurückgesetzt ({n} Nodes)."
        else:
            msg = f"Zähler für {node_id} zurückgesetzt." if n else f"Keine Daten für {node_id}."
        return jsonify({"ok": True, "cleared": n, "message": msg})

    @app.route("/bbs/posts")
    @login_required
    def bbs_index():
        import modules.bbstools as bbs
        import modules.settings as st

        hint = ""
        if not st.bbs_enabled:
            hint = (
                '<p class="alert alert-info">Das Mesh-BBS ist unter <code>[bbs] enabled = False</code> '
                "deaktiviert. Bearbeitung wirkt trotzdem auf die laufende Bot-Instanz und "
                f"<code>{html_escape(st.bbsdb)}</code>.</p>"
            )

        rows_html = []
        for m in bbs.bbs_messages:
            row = bbs.normalize_bbs_public_entry(m)
            mid = row[0]
            subj = html_escape(str(row[1]))
            raw_body = row[2] if len(row) > 2 else ""
            preview = html_escape(raw_body[:120] + ("…" if len(raw_body) > 120 else ""))
            fn = row[3] if len(row) > 3 else 0
            when = html_escape(bbs.format_bbs_timestamp_display(row[4] if len(row) > 4 else ""))
            fn_h = html_escape(bbs.bbs_party_display_label(fn))
            del_form = (
                f'<form method="post" action="{url_for("bbs_delete", mid=mid)}" style="display:inline" '
                f'onsubmit="return confirm(\'Nachricht #{mid} wirklich löschen?\');">'
                '<button type="submit" class="btn btn-sm btn-danger">Löschen</button></form>'
            )
            rows_html.append(
                "<tr>"
                f"<td><code>{mid}</code></td><td>{subj}</td>"
                f'<td class="cell-bbs-preview">{preview}</td>'
                f"<td><code>{fn_h}</code></td><td>{when}</td>"
                f'<td><a class="btn btn-sm btn-outline-info" href="{url_for("bbs_read", mid=mid)}">'
                "Text</a> "
                f"{del_form}</td>"
                "</tr>"
            )
        table = "".join(rows_html) if rows_html else '<tr><td colspan="6">Keine Nachrichten.</td></tr>'

        # Compact BBS-DM section on the same Admin BBS page (with delete).
        dm_rows: list[str] = []
        for idx, dm in enumerate(bbs.bbs_dm):
            if idx == 0 or bbs.is_placeholder_dm(dm, idx):
                continue
            to_h = html_escape(bbs.bbs_party_display_label(bbs.dm_to(dm)))
            from_h = html_escape(bbs.bbs_party_display_label(bbs.dm_from(dm)))
            body_txt = bbs.dm_body(dm)
            preview = html_escape(body_txt[:80] + ("…" if len(body_txt) > 80 else ""))
            status = html_escape(bbs.bbs_dm_status_label(dm))
            want_ack = "ja" if bbs.dm_require_user_ack(dm) else "nein"
            del_dm = (
                f'<form method="post" action="{url_for("bbs_dm_delete", idx=idx)}" style="display:inline" '
                f'onsubmit="return confirm(\'BBS-DM #{idx} wirklich löschen?\');">'
                '<button type="submit" class="btn btn-sm btn-danger">Löschen</button></form>'
            )
            dm_rows.append(
                "<tr>"
                f"<td><code>{idx}</code></td>"
                f"<td><code>{from_h}</code></td>"
                f"<td><code>{to_h}</code></td>"
                f"<td>{status}</td>"
                f"<td>{want_ack}</td>"
                f'<td class="cell-dm-text">{preview}</td>'
                f"<td>{del_dm}</td>"
                "</tr>"
            )
        dm_table = (
            "".join(dm_rows) if dm_rows else '<tr><td colspan="7">Keine BBS-DMs in der Warteschlange.</td></tr>'
        )

        from modules import bbs_group_dm as gdm

        g_rows: list[str] = []
        for g in gdm.list_group_dms():
            gid = html_escape(str(g.get("id") or ""))
            preview = html_escape(str(g.get("body") or "")[:80])
            agg = html_escape(gdm.parent_aggregate_label(g))
            n_rec = len(g.get("recipients") or [])
            pub = "ja" if g.get("public", True) else "nein"
            created = html_escape(gdm.format_status_changed_display(g.get("created_at")))
            g_rows.append(
                "<tr>"
                f"<td><code>{gid}</code></td>"
                f"<td>{n_rec}</td>"
                f"<td>{agg}</td>"
                f"<td>{pub}</td>"
                f"<td>{created}</td>"
                f'<td class="cell-dm-text">{preview}</td>'
                f'<td><a class="btn btn-sm btn-outline-info" href="{url_for("bbs_group_dm_detail", gid=g.get("id"))}">'
                "Details</a></td>"
                "</tr>"
            )
        g_table = (
            "".join(g_rows) if g_rows else '<tr><td colspan="7">Keine Group-DMs.</td></tr>'
        )

        body = (
            hint
            + f'<p><a class="btn btn-success mb-3" href="{url_for("bbs_new")}">Neue Nachricht</a> '
            + f'<a class="btn btn-outline-success mb-3" href="{url_for("bbs_dm_new")}">Neue BBS-DM</a> '
            + f'<a class="btn btn-outline-success mb-3" href="{url_for("group_dm_index")}">Group-DM</a> '
            + f'<a class="btn btn-outline-secondary mb-3" href="{url_for("bbs_dm_index")}">BBS-DM Details</a></p>'
            + '<h3 class="h6 section-title mb-2"><i class="bi bi-inboxes me-2 text-success"></i>Öffentliche BBS-Nachrichten</h3>'
            + '<div class="table-scroll mb-4"><table class="nodes-table table-dark table-bordered">'
            + "<thead><tr><th>#</th><th>Betreff</th><th>Vorschau</th><th>Von (Node)</th><th>Zeit</th><th></th></tr></thead>"
            + f"<tbody>{table}</tbody></table></div>"
            + '<h3 class="h6 section-title mb-2"><i class="bi bi-envelope-paper me-2 text-success"></i>BBS-DMs (Warteschlange)</h3>'
            + '<div class="table-scroll mb-4"><table class="nodes-table table-dark table-bordered table-bbs-dm">'
            + "<thead><tr><th>#</th><th>Von</th><th>An</th><th>Status</th><th>ACK</th><th>Text</th><th></th></tr></thead>"
            + f"<tbody>{dm_table}</tbody></table></div>"
            + '<h3 class="h6 section-title mb-2"><i class="bi bi-people me-2 text-success"></i>Group-DM</h3>'
            + '<div class="table-scroll"><table class="nodes-table table-dark table-bordered">'
            + "<thead><tr><th>ID</th><th>Empfänger</th><th>Status</th><th>Öffentlich</th><th>Erstellt</th><th>Text</th><th></th></tr></thead>"
            + f"<tbody>{g_table}</tbody></table></div>"
            + f'<p class="small text-muted mt-2">Speicher: <code>{html_escape(st.bbsdb)}</code> · '
            + f'DMs: <code>data/bbsdm.pkl</code> · Group: <code>data/bbs_group_dm.pkl</code></p>'
        )

        return _render_admin_template("""
  {{ body|safe }}
  <div class="text-center mt-3"><a href="{{ url_for('bbs_index') }}" class="btn btn-outline-secondary btn-sm">Liste</a></div>
""",
            title="BBS",
            active_tab="bbs",
            body=Markup(body),
        )

    @app.route("/bbs/group-dm/<gid>")
    @login_required
    def bbs_group_dm_detail(gid):
        from modules import bbs_group_dm as gdm
        import modules.bbstools as bbs

        g = gdm.get_group_dm(gid)
        if not g:
            flash("Group-DM nicht gefunden.", "error")
            return redirect(url_for("bbs_index"))
        rows = []
        for r in g.get("recipients") or []:
            to_n = int(r.get("to") or 0)
            node_h = html_escape(bbs.bbs_party_display_label(to_n))
            st_l = html_escape(gdm.recipient_status_label(str(r.get("state") or ""), r))
            changed = html_escape(gdm.format_status_changed_display(r.get("status_changed_at")))
            rows.append(
                "<tr>"
                f"<td><code>{node_h}</code></td>"
                f"<td>{st_l}</td>"
                f"<td>{changed}</td>"
                f'<td><a class="btn btn-sm btn-outline-info" '
                f'href="{url_for("bbs_group_dm_node_detail", gid=gid, node_id=to_n)}">'
                "Details</a></td>"
                "</tr>"
            )
        table = "".join(rows) if rows else '<tr><td colspan="4">Keine Empfänger.</td></tr>'
        body_txt = html_escape(str(g.get("body") or ""))
        actions = (
            f'<form method="post" action="{url_for("bbs_group_dm_cancel", gid=gid)}" style="display:inline" '
            f'onsubmit="return confirm(\'Group-DM abbrechen?\');">'
            '<button type="submit" class="btn btn-sm btn-warning">Abbrechen</button></form> '
            f'<form method="post" action="{url_for("bbs_group_dm_delete", gid=gid)}" style="display:inline" '
            f'onsubmit="return confirm(\'Group-DM löschen?\');">'
            '<button type="submit" class="btn btn-sm btn-danger">Löschen</button></form>'
        )
        return _render_admin_html(
            f"""
  <p class="small text-muted">ID <code>{html_escape(str(gid))}</code> ·
  Status <code>{html_escape(str(g.get("state") or ""))}</code> ·
  Öffentlich: {"ja" if g.get("public", True) else "nein"} ·
  ACK: {"ja" if g.get("require_user_ack") else "nein"}</p>
  <pre class="admin-pre">{body_txt}</pre>
  <div class="mb-3">{actions}</div>
  <div class="table-scroll"><table class="nodes-table table-dark table-bordered">
  <thead><tr><th>Node</th><th>Status</th><th>Letzter Statuswechsel</th><th></th></tr></thead>
  <tbody>{table}</tbody></table></div>
  <div class="text-center mt-3">
    <a href="{url_for('bbs_index')}" class="btn btn-outline-secondary btn-sm">Zurück</a>
  </div>
""",
            title="Group-DM Details",
            active_tab="bbs",
        )

    @app.route("/bbs/group-dm/<gid>/node/<int:node_id>")
    @login_required
    def bbs_group_dm_node_detail(gid, node_id):
        from modules import bbs_group_dm as gdm
        import modules.bbstools as bbs

        g = gdm.get_group_dm(gid)
        if not g:
            flash("Group-DM nicht gefunden.", "error")
            return redirect(url_for("bbs_index"))
        rec = None
        for r in g.get("recipients") or []:
            try:
                if int(r.get("to") or 0) == int(node_id):
                    rec = r
                    break
            except (TypeError, ValueError):
                continue
        if not rec:
            flash("Empfänger nicht gefunden.", "error")
            return redirect(url_for("bbs_group_dm_detail", gid=gid))
        node_h = html_escape(bbs.bbs_party_display_label(node_id))
        st_l = html_escape(gdm.recipient_status_label(str(rec.get("state") or ""), rec))
        changed = html_escape(gdm.format_status_changed_display(rec.get("status_changed_at")))
        hist_rows = []
        for h in reversed(list(rec.get("history") or [])):
            at_h = html_escape(gdm.format_status_changed_display(h.get("at")))
            state_h = html_escape(gdm.recipient_status_label(str(h.get("state") or "")))
            note_h = html_escape(str(h.get("note") or "") or "—")
            hist_rows.append(
                f"<tr><td>{at_h}</td><td>{state_h}</td><td class=\"small\">{note_h}</td></tr>"
            )
        hist_table = (
            "".join(hist_rows) if hist_rows else '<tr><td colspan="3">Kein Verlauf.</td></tr>'
        )
        return _render_admin_html(
            f"""
  <p class="small text-muted">Group <code>{html_escape(str(gid))}</code> ·
  Node <code>{node_h}</code> · Status <code>{st_l}</code> ·
  Letzter Wechsel {changed}</p>
  <div class="table-scroll"><table class="nodes-table table-dark table-bordered">
  <thead><tr><th>Zeit</th><th>Status</th><th>Details</th></tr></thead>
  <tbody>{hist_table}</tbody></table></div>
  <div class="text-center mt-3">
    <a href="{url_for("bbs_group_dm_detail", gid=gid)}" class="btn btn-outline-secondary btn-sm">Zurück</a>
  </div>
""",
            title="Group-DM Empfänger",
            active_tab="bbs",
        )

    @app.route("/bbs/group-dm/<gid>/cancel", methods=["POST"])
    @login_required
    def bbs_group_dm_cancel(gid):
        from modules import bbs_group_dm as gdm

        ok, msg = gdm.cancel_group_dm(gid)
        flash(msg, "success" if ok else "error")
        return redirect(url_for("bbs_group_dm_detail", gid=gid))

    @app.route("/bbs/group-dm/<gid>/delete", methods=["POST"])
    @login_required
    def bbs_group_dm_delete(gid):
        from modules import bbs_group_dm as gdm

        ok, msg = gdm.delete_group_dm(gid)
        flash(msg, "success" if ok else "error")
        return redirect(url_for("bbs_index"))

    @app.route("/bbs/read/<int:mid>")
    @login_required
    def bbs_read(mid):
        import modules.bbstools as bbs

        if mid < 1 or mid > len(bbs.bbs_messages):
            flash("Nachricht nicht gefunden.", "error")
            return redirect(url_for("bbs_index"))
        row = bbs.normalize_bbs_public_entry(bbs.bbs_messages[mid - 1])
        subj = html_escape(str(row[1]))
        raw_body = row[2] if len(row) > 2 else ""
        body_esc = html_escape(raw_body)
        fn = row[3] if len(row) > 3 else 0
        fn_h = html_escape(bbs.bbs_party_display_label(fn))
        when = html_escape(bbs.format_bbs_timestamp_display(row[4] if len(row) > 4 else ""))
        return _render_admin_html(
            f"""
  <p><strong>Betreff:</strong> {subj}</p>
  <p><strong>Von:</strong> {fn_h} &nbsp; <strong>Zeit:</strong> {when}</p>
  <pre class="admin-pre">{body_esc}</pre>
  <div class="text-center mt-3">
    <a href="{url_for('bbs_index')}" class="btn btn-outline-secondary btn-sm">Zurück</a>
  </div>
""",
            title=f"BBS #{mid}",
            active_tab="bbs",
        )

    @app.route("/bbs/new", methods=["GET", "POST"])
    @login_required
    def bbs_new():
        import modules.bbstools as bbs

        if request.method == "POST":
            subj = (request.form.get("subject") or "").strip()
            body_txt = request.form.get("body") or ""
            if not subj:
                flash("Betreff darf nicht leer sein.", "error")
            else:
                try:
                    flash(bbs.bbs_post_message(subj, body_txt, 0), "success")
                except Exception as e:
                    flash(f"Speichern fehlgeschlagen: {e!s}", "error")
            return redirect(url_for("bbs_index"))

        return _render_admin_template(
            """
  <p class="small text-muted">Wird wie <code>bbspost</code> mit Absender-Node <code>0</code> (Web-Admin) eingetragen.</p>
  <form method="post">
    <label>Betreff</label>
    <input type="text" name="subject" class="form-control mb-3" required maxlength="500">
    <label>Text</label>
    <textarea name="body" rows="12" class="form-control mb-3"></textarea>
    <input type="submit" value="Veröffentlichen" class="btn btn-success w-100">
  </form>
  <div class="text-center mt-3">
    <a href="{{ url_for('bbs_index') }}" class="btn btn-outline-secondary btn-sm">Abbrechen</a>
  </div>
""",
            title="Neue BBS-Nachricht",
            active_tab="bbs",
        )

    @app.route("/bbs/delete/<int:mid>", methods=["POST"])
    @login_required
    @limiter.limit("60 per minute")
    def bbs_delete(mid):
        from modules import bbstools as bbs

        ok, txt = bbs.bbs_delete_message_system(mid)
        flash(txt, "success" if ok else "error")
        return redirect(url_for("bbs_index"))

    @app.route("/bbs/dm")
    @login_required
    def bbs_dm_index():
        import modules.bbstools as bbs
        import modules.settings as st

        hint = ""
        if not st.bbs_enabled:
            hint = (
                '<p class="alert alert-info">BBS ist unter <code>[bbs] enabled = False</code> '
                "deaktiviert. Die DM-Liste im laufenden Bot kannst du hier trotzdem bearbeiten.</p>"
            )
        ack_on = bool(getattr(st, "bbs_dm_user_ack_enabled", False))
        hint += (
            "<p class=\"small text-muted\">BBS-DM-Warteschlange (<code>data/bbsdm.pkl</code>). "
            "Zeile <strong>0</strong> ist Platzhalter und zählt nicht in <code>bbsinfo</code>. "
            f"Nutzer-Lesebestätigung: <strong>{'an' if ack_on else 'aus'}</strong> "
            "(<code>bbsDmUserAckEnabled</code>).</p>"
        )

        rows_html = []
        for idx, row in enumerate(bbs.bbs_dm):
            to_n = bbs.dm_to(row)
            text = bbs.dm_body(row)
            from_n = bbs.dm_from(row)
            to_h = html_escape(bbs.bbs_party_display_label(to_n))
            from_h = html_escape(bbs.bbs_party_display_label(from_n))
            preview = html_escape(text[:80] + ("…" if len(text) > 80 else ""))
            status = html_escape(bbs.bbs_dm_status_label(row))
            want_ack = "ja" if bbs.dm_require_user_ack(row) else "nein"
            mid = html_escape(bbs.dm_msg_id(row) or "—")
            attempts = "0"
            mesh_ack = "—"
            user_ack = "—"
            last_at = "—"
            if isinstance(row, dict):
                attempts = str(int(row.get("attempt_count") or 0))
                ma = row.get("mesh_acked")
                if ma is True:
                    mesh_ack = "ja"
                elif ma is False:
                    mesh_ack = "nein"
                user_ack = "ja" if row.get("user_acked") else "nein"
                la = row.get("last_attempt_at")
                if la:
                    try:
                        last_at = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(la)))
                    except (TypeError, ValueError, OSError):
                        last_at = "—"
            if idx == 0 or bbs.is_placeholder_dm(row, idx):
                actions = '<span class="text-muted">(Platzhalter)</span>'
                status, want_ack, mid, attempts, mesh_ack, user_ack, last_at = (
                    "—", "—", "—", "—", "—", "—", "—"
                )
            else:
                actions = (
                    f'<a class="btn btn-sm btn-outline-info" href="{url_for("bbs_dm_read", idx=idx)}">Text</a> '
                    f'<form method="post" action="{url_for("bbs_dm_redeliver", idx=idx)}" style="display:inline">'
                    '<button type="submit" class="btn btn-sm btn-outline-warning">Erneut</button></form> '
                    f'<form method="post" action="{url_for("bbs_dm_done", idx=idx)}" style="display:inline" '
                    f'onsubmit="return confirm(\'DM #{idx} als erledigt markieren?\');">'
                    '<button type="submit" class="btn btn-sm btn-outline-success">Erledigt</button></form> '
                    f'<form method="post" action="{url_for("bbs_dm_delete", idx=idx)}" style="display:inline" '
                    f'onsubmit="return confirm(\'DM-Zeile {idx} wirklich löschen?\');">'
                    '<button type="submit" class="btn btn-sm btn-danger">Löschen</button></form>'
                )
            rows_html.append(
                "<tr>"
                f"<td><code>{idx}</code></td>"
                f"<td><code>{to_h}</code></td>"
                f"<td><code>{from_h}</code></td>"
                f"<td>{status}</td>"
                f"<td>{want_ack}</td>"
                f"<td><code>{mid}</code></td>"
                f"<td>{attempts}</td>"
                f"<td>{mesh_ack}</td>"
                f"<td>{user_ack}</td>"
                f"<td>{html_escape(last_at)}</td>"
                f'<td class="cell-dm-text">{preview}</td>'
                f"<td>{actions}</td>"
                "</tr>"
            )
        table = "".join(rows_html) if rows_html else '<tr><td colspan="12">Keine Einträge.</td></tr>'

        body = (
            hint
            + f'<p><a class="btn btn-success mb-3" href="{url_for("bbs_dm_new")}">Neue DM</a> '
            + f'<a class="btn btn-outline-secondary mb-3" href="{url_for("bbs_index")}">BBS-Beiträge</a> '
            + f'<a class="btn btn-outline-secondary mb-3" href="/bbs">Öffentliches BBS</a> '
            + f'<a class="btn btn-outline-secondary mb-3" href="{url_for("edit_dm")}">Mesh-DM-Tab</a></p>'
            + '<p class="small text-muted">Im Mesh-DM-Tab kannst du beim Senden „als BBS-DM“ '
            "(optional mit Ack) wählen — gleiche Warteschlange.</p>"
            + '<div class="table-scroll"><table class="nodes-table table-dark table-bordered table-bbs-dm">'
            + "<thead><tr><th>#</th><th>An</th><th>Von</th><th>Status</th><th>ACK?</th>"
            + "<th>ID</th><th>Versuche</th><th>Node-ACK</th><th>Nutzer-ACK</th>"
            + "<th>Letzte Aktion</th><th>Text</th><th></th></tr></thead>"
            + f"<tbody>{table}</tbody></table></div>"
        )

        return _render_admin_template(
            """
  {{ body|safe }}
""",
            title="BBS Direktnachrichten",
            active_tab="bbs",
            body=Markup(body),
        )

    @app.route("/bbs/dm/read/<int:idx>")
    @login_required
    def bbs_dm_read(idx):
        import modules.bbstools as bbs

        if idx < 0 or idx >= len(bbs.bbs_dm):
            flash("Eintrag nicht gefunden.", "error")
            return redirect(url_for("bbs_dm_index"))
        row = bbs.bbs_dm[idx]
        to_n = bbs.dm_to(row)
        text = bbs.dm_body(row)
        from_n = bbs.dm_from(row)
        to_h = html_escape(bbs.bbs_party_display_label(to_n))
        from_h = html_escape(bbs.bbs_party_display_label(from_n))
        meta = ""
        if isinstance(row, dict) and not bbs.is_placeholder_dm(row, idx):
            meta = (
                f"<p class=\"small text-muted\">Status: {html_escape(bbs.bbs_dm_status_label(row))} · "
                f"ACK: {'ja' if bbs.dm_require_user_ack(row) else 'nein'} · "
                f"ID: <code>{html_escape(bbs.dm_msg_id(row) or '—')}</code> · "
                f"Versuche: {int(row.get('attempt_count') or 0)} · "
                f"Node-ACK: {row.get('mesh_acked')} · Nutzer-ACK: {bool(row.get('user_acked'))}</p>"
            )
        # Kein Jinja-Durchlauf: Text und Node-Namen kommen aus dem Mesh und werden
        # nur escaped eingesetzt (als Vorlagen-Quelltext wären sie SSTI/RCE).
        return _render_admin_html(
            f"""
  <p><strong>An:</strong> {to_h} &nbsp; <strong>Von:</strong> {from_h}</p>
  {meta}
  <pre class="admin-pre">{html_escape(str(text))}</pre>
  <div class="text-center mt-3">
    <a href="{url_for('bbs_dm_index')}" class="btn btn-outline-secondary btn-sm">Zurück</a>
  </div>
""",
            title=f"BBS-DM #{idx}",
            active_tab="bbs",
        )

    @app.route("/bbs/dm/new", methods=["GET", "POST"])
    @login_required
    def bbs_dm_new():
        import modules.bbstools as bbs
        import modules.settings as st

        if request.method == "POST":
            raw_to = (request.form.get("to_node") or "").strip()
            body_txt = request.form.get("body") or ""
            raw_from = (request.form.get("from_node") or "").strip() or "0"
            require_ack = request.form.get("require_user_ack") == "1"
            # HTML checkbox: absent when unchecked → private.
            is_public = request.form.get("public") == "1"
            alert_bell = request.form.get("alert_bell") == "1"

            to_node = 0
            if raw_to.startswith("!") and len(raw_to) >= 2:
                try:
                    to_node = int(raw_to[1:], 16)
                except ValueError:
                    to_node = 0
            else:
                try:
                    to_node = int(raw_to)
                except ValueError:
                    to_node = 0

            try:
                from_node = int(raw_from)
            except ValueError:
                from_node = 0

            # Ziel und Absender müssen Einzel-Nodes sein: An die Rundrufadresse ginge
            # die Zustellung bzw. die Statusmeldung an den Absender an alle im Kanal.
            from modules import admin_mesh_chat as chat

            dest_err = None if to_node == 0 else chat.dm_dest_error(to_node)
            if to_node == 0:
                flash("Ziel-Node ungültig (Dezimal oder !hex, z. B. !1234abcd).", "error")
            elif dest_err:
                flash(f"Ziel-Node: {dest_err}", "error")
            elif from_node != 0 and not 0 < from_node < chat.BROADCAST_NODE_NUM:
                flash("Absender-Node ungültig (0 = Web oder eine einzelne Node-ID).", "error")
            elif not body_txt.strip():
                flash("Nachricht darf nicht leer sein.", "error")
            else:
                try:
                    flash(
                        bbs.bbs_post_dm(
                            to_node,
                            body_txt.strip(),
                            from_node,
                            require_user_ack=require_ack,
                            public=is_public,
                            alert_bell=alert_bell,
                        ),
                        "success",
                    )
                except Exception as e:
                    flash(f"Speichern fehlgeschlagen: {e!s}", "error")
            return redirect(url_for("bbs_dm_index"))

        ack_enabled = bool(getattr(st, "bbs_dm_user_ack_enabled", False))
        ack_box = ""
        if ack_enabled:
            ack_box = (
                '<div class="form-check mb-3">'
                '<input class="form-check-input" type="checkbox" name="require_user_ack" value="1" id="require_user_ack">'
                '<label class="form-check-label" for="require_user_ack">'
                "Lesebestätigung verlangen (wie <code>bbspost ack @… #…</code>)"
                "</label></div>"
            )
        else:
            ack_box = (
                '<p class="small text-muted mb-3">Lesebestätigung ist global aus '
                "(<code>bbsDmUserAckEnabled = False</code>).</p>"
            )

        return _render_admin_html(
            f"""
  <p class="small text-muted">Wie <code>bbspost @Ziel #Text</code>: Ziel als Dezimal-Node-ID oder Meshtastic-<code>!hex</code>.
  Alternativ im <a href="{url_for('edit_dm')}">Mesh-DM-Tab</a> Empfänger wählen und „als BBS-DM“ anhaken.</p>
  <form method="post">
    <label>Ziel-Node</label>
    <input type="text" name="to_node" class="form-control mb-2" placeholder="z.B. 2813308004 oder !a1b2c3d4" required>
    <label>Absender-Node (optional, Standard 0 = Web)</label>
    <input type="text" name="from_node" class="form-control mb-3" value="0" placeholder="0">
    <label>Nachricht</label>
    <textarea name="body" rows="10" class="form-control mb-3" required></textarea>
    {ack_box}
    <div class="form-check mb-2">
      <input class="form-check-input" type="checkbox" name="public" value="1" id="bbs_dm_public" checked>
      <label class="form-check-label" for="bbs_dm_public">Öffentlich</label>
    </div>
    <div class="form-check mb-3">
      <input class="form-check-input" type="checkbox" name="alert_bell" value="1" id="bbs_dm_alert">
      <label class="form-check-label" for="bbs_dm_alert">Alarmglocke</label>
    </div>
    <input type="submit" value="Absenden" class="btn btn-success w-100">
  </form>
  <div class="text-center mt-3">
    <a href="{url_for('bbs_dm_index')}" class="btn btn-outline-secondary btn-sm">Abbrechen</a>
  </div>
""",
            title="Neue BBS-DM",
            active_tab="bbs",
        )

    @app.route("/bbs/dm/delete/<int:idx>", methods=["POST"])
    @login_required
    @limiter.limit("60 per minute")
    def bbs_dm_delete(idx):
        from modules import bbstools as bbs

        ok, txt = bbs.bbs_delete_dm_at_index(idx)
        flash(txt, "success" if ok else "error")
        return redirect(url_for("bbs_dm_index"))

    @app.route("/bbs/dm/redeliver/<int:idx>", methods=["POST"])
    @login_required
    @limiter.limit("60 per minute")
    def bbs_dm_redeliver(idx):
        from modules import bbstools as bbs

        ok, txt = bbs.bbs_admin_redeliver(idx)
        flash(txt, "success" if ok else "error")
        return redirect(url_for("bbs_dm_index"))

    @app.route("/bbs/dm/done/<int:idx>", methods=["POST"])
    @login_required
    @limiter.limit("60 per minute")
    def bbs_dm_done(idx):
        from modules import bbstools as bbs

        ok, txt = bbs.bbs_admin_mark_done(idx)
        flash(txt, "success" if ok else "error")
        return redirect(url_for("bbs_dm_index"))

    @app.route("/einstellungen", methods=["GET", "POST"])
    @app.route("/settings", methods=["GET", "POST"])
    @login_required
    def settings_index():
        from modules import admin_web_ops as ops
        import modules.settings as st
        from modules.admin_config import build_settings_form_html

        # Zugangsdaten des Portals ([webAdmin] password, secret_key, …) nur für
        # Administratoren, auch wenn „Einstellungen“ an andere delegiert ist.
        is_admin = bool(getattr(current_user, "is_bootstrap", False)) or (
            getattr(current_user, "role", "") == awa.ROLE_ADMINISTRATOR
        )
        if request.method == "POST":
            try:
                full_reload = ops.save_config_from_admin_form(request.form, is_admin=is_admin)
                msg = "Einstellungen gespeichert und übernommen."
                if not full_reload:
                    msg += " Einige Werte (z. B. Radio-Interface) erst nach Bot-Neustart aktiv."
                flash(msg, "success")
            except OSError as e:
                if getattr(e, "errno", None) == 13:
                    flash(ops.runtime_file_permission_hint(st.config_file), "error")
                else:
                    flash(f"Speichern fehlgeschlagen: {e!s}", "error")
            except Exception as e:
                flash(f"Speichern fehlgeschlagen: {e!s}", "error")
            return redirect(url_for("settings_index"))

        st.config.read(st.config_file, encoding="utf-8")
        if "webAdmin" in st.config:
            _ensure_keys = {
                "publicUrl": "",
                "impressumOperator": "",
                "impressumAddress": "",
                "impressumEmail": "",
                "impressumPhone": "",
                "impressumExtra": "",
                "datenschutzExtra": "",
            }
            wrote = False
            for key, default in _ensure_keys.items():
                if key not in st.config["webAdmin"]:
                    st.config["webAdmin"][key] = default
                    wrote = True
            if wrote:
                try:
                    from modules.admin_config import write_config_file

                    write_config_file(st.config, st.config_file)
                except OSError:
                    pass
            if not hasattr(st, "web_admin_public_url"):
                st.web_admin_public_url = st.config["webAdmin"].get("publicUrl", "")
        return _render_admin_html(
            _weak_secret_hint_html() + build_settings_form_html(st.config, is_admin=is_admin),
            title="Einstellungen",
            active_tab="settings",
        )

    @app.route("/channel-test", methods=["GET", "POST"])
    @login_required
    def channel_test_index():
        from modules import admin_web_ops as ops
        import modules.settings as st

        if request.method == "POST":
            enabled = request.form.get("enabled") == "on"
            channels = list(request.form.getlist("channels"))
            manual = (request.form.get("channels_manual") or "").replace(";", ",")
            channels.extend(part for part in manual.split(",") if part.strip())
            seen = []
            for c in channels:
                c = c.strip()
                if c.isdigit() and c not in seen:
                    seen.append(c)
            modes = {}
            default_em = getattr(st, "CHANNEL_TEST_DEFAULT_EMOJI", "📡")
            default_mqtt_em = getattr(st, "CHANNEL_TEST_DEFAULT_MQTT_EMOJI", "☁️")
            choices = set(getattr(st, "CHANNEL_TEST_EMOJI_CHOICES", (default_em,)))
            for ch in seen:
                mode = (request.form.get(f"mode_{ch}") or "long").strip().lower()
                if mode == "react":
                    emoji = (request.form.get(f"emoji_{ch}") or default_em).strip()
                    if emoji not in choices:
                        emoji = default_em
                    mqtt_emoji = (request.form.get(f"emojimqtt_{ch}") or default_mqtt_em).strip()
                    if mqtt_emoji not in choices:
                        mqtt_emoji = default_mqtt_em
                    hops = request.form.get(f"hops_{ch}") in ("1", "on", "true", "True")
                    modes[ch] = ("react", emoji, hops, mqtt_emoji)
                else:
                    modes[ch] = ("long", "", False, "")
            # Modes for newly typed manual channels not yet in form selects → long
            try:
                ops.save_channel_test_to_config(enabled, seen, modes)
            except OSError as e:
                if getattr(e, "errno", None) == 13:
                    flash(ops.runtime_file_permission_hint(st.config_file), "error")
                else:
                    flash(f"Speichern fehlgeschlagen: {e!s}", "error")
                return redirect(url_for("channel_test_index"))
            except Exception as e:
                flash(f"Speichern fehlgeschlagen: {e!s}", "error")
                return redirect(url_for("channel_test_index"))
            if enabled and not seen:
                flash("Funktion aktiv, aber keine Kanäle gewählt — es wird nichts beantwortet.", "info")
            else:
                flash("Channel-Test-Einstellungen gespeichert.", "success")
            return redirect(url_for("channel_test_index"))

        return _render_admin_html(
            ops.build_channel_test_html(
                st.channel_test_enabled,
                st.channel_test_channels,
                getattr(st, "channel_test_modes", ""),
            ),
            title="Channel-Test",
            active_tab="channeltest",
        )

    @app.route("/traceroute")
    @login_required
    def traceroute_index():
        import json
        from modules import admin_mesh_chat as chat
        from modules import admin_web_auth as awa
        from modules import admin_web_ops as ops

        iface = chat.default_mesh_interface()
        channel = chat.default_mesh_channel()
        try:
            radio_channels = ops.list_radio_channels(iface, refresh=False)
        except Exception:
            radio_channels = [{"number": channel, "label": f"Kanal {channel}"}]
        can_write = bool(current_user.can_write("traceroute"))
        csrf = awa.ensure_csrf_token(session)
        cfg = {
            "apiStatus": url_for("api_traceroute_status"),
            "apiHistory": url_for("api_traceroute_history"),
            "apiStart": url_for("api_traceroute_start"),
            "apiNodes": url_for("api_mesh_nodes"),
            "apiChannels": url_for("api_mesh_channels"),
            "csrfToken": csrf,
            "canWrite": can_write,
            "defaultIface": iface,
            "defaultChannel": channel,
            "channels": [
                {
                    "number": int(c.get("number") or 0),
                    "label": str(c.get("label") or f"Kanal {c.get('number')}"),
                }
                for c in radio_channels
            ],
        }
        cfg_json = json.dumps(cfg, ensure_ascii=False).replace("<", "\\u003c")
        write_block = ""
        if can_write:
            write_block = """
    <div class="col-lg-5 col-xl-4">
      <section class="section-card tr-launch h-100">
        <h2 class="h6 mb-3">Auslösen</h2>
        <form id="tr-form" class="tr-form">
          <div class="tr-form-field">
            <label class="form-label" for="tr-dest-search">Ziel</label>
            <div class="tr-dest-picker">
              <input type="search" id="tr-dest-search" class="form-control form-control-sm"
                placeholder="Name, ID oder Node suchen …" autocomplete="off" spellcheck="false"
                aria-autocomplete="list" aria-controls="tr-dest-list" aria-expanded="false">
              <input type="hidden" id="tr-dest" value="">
              <ul id="tr-dest-list" class="mesh-dm-user-list tr-dest-list" role="listbox" hidden></ul>
            </div>
          </div>
          <div class="tr-form-field">
            <label class="form-label" for="tr-channel">Kanal</label>
            <select id="tr-channel" class="form-select form-select-sm tr-channel-select"></select>
          </div>
          <div class="tr-form-actions">
            <button type="submit" id="tr-start" class="btn btn-success btn-sm">Start</button>
          </div>
        </form>
        <p id="tr-ack" class="small mt-2 mb-0" hidden></p>
      </section>
    </div>
"""
        status_col = "col-12" if not can_write else "col-lg-7 col-xl-8"
        inner = f"""
<div id="traceroute-root" class="traceroute-admin">
  <div class="row g-3 align-items-stretch tr-top mb-3">
{write_block}
    <div class="{status_col}">
      <section class="section-card tr-status-panel h-100">
        <h2 class="h6 mb-3">Status</h2>
        <div id="tr-status" class="tr-status-grid" aria-live="polite">…</div>
        <div id="tr-live" class="tr-live mt-3" aria-live="polite">—</div>
      </section>
    </div>
  </div>
  <section class="section-card tr-history-panel mb-2">
    <h2 class="h6 mb-3">Historie</h2>
    <div class="table-responsive">
      <table class="table table-sm table-striped align-middle mb-0">
        <thead>
          <tr>
            <th>Zeit</th>
            <th>Status</th>
            <th>Ziel</th>
            <th>Pfad</th>
            <th>Von</th>
            <th>Reason</th>
            <th></th>
          </tr>
        </thead>
        <tbody id="tr-history"></tbody>
      </table>
    </div>
    <div id="tr-detail" class="tr-detail mt-3 small" hidden></div>
  </section>
</div>
<script type="application/json" id="traceroute-config">{cfg_json}</script>
<script src="/static/portal/traceroute.js?v=6"></script>
"""
        return _render_admin_template(
            "{{ body|safe }}",
            title="Traceroute",
            active_tab="traceroute",
            body=Markup(inner),
        )

    @app.route("/api/admin/traceroute/status")
    @login_required
    def api_traceroute_status():
        from modules import trace as tr

        return jsonify({"ok": True, "stats": tr.get_trace_runtime_stats()})

    @app.route("/api/admin/traceroute/history")
    @login_required
    def api_traceroute_history():
        from modules import trace as tr
        from modules.system import decimal_to_hex, get_name_from_number

        rows = tr.list_trace_job_history(days=30, limit=200)
        acp_names: dict[int, str] = {}
        try:
            store = app.config.get("ACP_USER_STORE")
            if store is not None:
                for u in store.list_users():
                    try:
                        acp_names[int(u["id"])] = str(u.get("username") or "")
                    except (TypeError, ValueError, KeyError):
                        continue
        except Exception:
            acp_names = {}
        items = []
        for r in rows:
            dest = int(r.get("dest_id") or 0)
            node_int = int(r.get("node_int") or 1)
            short = get_name_from_number(dest, "short", node_int) or "?"
            rid = r.get("requester_id")
            acp_user = None
            db_id = tr.acp_db_id_from_requester(int(rid)) if rid is not None else None
            if db_id is not None:
                acp_user = acp_names.get(db_id) or None
            items.append(
                {
                    "id": r.get("id"),
                    "ts_enqueued": r.get("ts_enqueued"),
                    "ts_started": r.get("ts_started"),
                    "ts_finished": r.get("ts_finished"),
                    "status": r.get("status"),
                    "dest_id": dest,
                    "dest_label": f"{short} {decimal_to_hex(dest)}",
                    "requester_id": rid,
                    "requester_label": tr.requester_label_for_job(
                        requester_id=rid,
                        source=r.get("source"),
                        node_int=node_int,
                        acp_username=acp_user,
                    ),
                    "node_int": node_int,
                    "channel": r.get("channel"),
                    "source": r.get("source"),
                    "fail_reason": r.get("fail_reason"),
                    "result_text": r.get("result_text"),
                    "path_id": r.get("path_id"),
                }
            )
        items = tr.enrich_trace_jobs_for_acp(items)
        return jsonify({"ok": True, "jobs": items})

    @app.route("/api/admin/traceroute/start", methods=["POST"])
    @login_required
    @limiter.limit("10 per minute")
    def api_traceroute_start():
        from modules import admin_mesh_chat as chat
        from modules import admin_web_auth as awa
        from modules import trace as tr

        if not current_user.can_write("traceroute"):
            return jsonify({"ok": False, "message": "Keine Schreibrechte."}), 403
        if not awa.csrf_ok_request(session, request):
            return jsonify({"ok": False, "message": "CSRF ungültig."}), 400

        dest_raw = (request.form.get("dest") or "").strip()
        # Single radio interface per Hessenbot process — ignore any client iface.
        node_int = chat.default_mesh_interface()
        try:
            channel = int(request.form.get("channel") or chat.default_mesh_channel())
        except (TypeError, ValueError):
            channel = chat.default_mesh_channel()

        dest_id, err = chat.resolve_dest_node(dest_raw, node_int)
        if err or not dest_id:
            return jsonify({"ok": False, "message": err or "Ziel ungültig."}), 400

        requester = tr.acp_requester_id_for_user(
            db_id=getattr(current_user, "db_id", None),
            username=str(getattr(current_user, "username", "") or "admin"),
        )
        ack = tr.start_traceroute_from_acp(
            int(dest_id),
            requester_id=requester,
            node_int=node_int,
            channel=channel,
        )
        return jsonify({"ok": True, "message": ack})

    @app.route("/blitzwatch", methods=["GET", "POST"])
    @login_required
    @limiter.limit("40 per minute", methods=["POST"])
    def blitzwatch_admin_index():
        from modules import admin_web_ops as ops
        import modules.settings as st

        edit_nid = None
        try:
            q = request.args.get("node", type=int)
            if q and q > 0:
                edit_nid = q
        except Exception:
            edit_nid = None

        if request.method == "POST":
            ok, msg, redir = ops.apply_blitzwatch_admin_form(request.form)
            flash(msg, "success" if ok else "error")
            if redir:
                return redirect(url_for("blitzwatch_admin_index", node=redir) + "#bw-edit")
            return redirect(url_for("blitzwatch_admin_index"))

        body = ops.build_blitzwatch_admin_html(
            edit_nid=edit_nid,
            form_action=url_for("blitzwatch_admin_index"),
            global_on=bool(getattr(st, "blitz_watch_enabled", True)),
            location_on=bool(getattr(st, "location_enabled", True)),
        )
        return _render_admin_template(
            """
  {{ body }}
""",
            title="Blitzwatch",
            active_tab="blitzwatch",
            body=Markup(body),
        )

    @app.route("/warnungen", methods=["GET", "POST"])
    @login_required
    @limiter.limit("60 per minute", methods=["POST"])
    def warnings_admin_index():
        """Warnungsverwaltung (DAB+ und weitere Quellen): Ansicht, Freigabe, Quellen."""
        from modules.warnhub import admin as warn_admin
        from modules.warnhub.hub import get_hub

        hub = get_hub()
        if hub is None:
            return _render_admin_template(
                "{{ body }}", title="Warnungen", active_tab="warnings",
                body=Markup(warn_admin.not_enabled_html()),
            )
        can_write = bool(current_user.can_write("warnings"))
        can_admin = bool(current_user.can_write("warnings_admin"))
        args = request.args
        notice = ""
        if request.method == "POST":
            actor = str(getattr(current_user, "username", "") or "admin")
            ok, msg, back, notice = warn_admin.apply(hub, request.form, actor, can_admin, can_write)
            flash(msg, "success" if ok else "error")
            if not notice:
                return redirect(url_for("warnings_admin_index", **back))
            # Ein neuer Token wird genau einmal angezeigt, deshalb hier ohne Umleitung
            args = back
        from modules import warn_bridge

        body = warn_admin.render(
            hub, args,
            csrf=awa.ensure_csrf_token(session),
            url=url_for("warnings_admin_index"),
            can_write=can_write,
            can_admin=can_admin,
            notice=notice,
            channels=warn_bridge.channel_list(hub.config.interface),
            hints=warn_bridge.acp_hints(),
            portal_url=request.host_url.rstrip("/"),
        )
        return _render_admin_template(
            "{{ body }}", title="Warnungen", active_tab="warnings", body=Markup(body),
        )

    @app.route("/umfragen")
    @login_required
    def polls_index():
        import modules.polls as polls
        import modules.settings as st

        hint = ""
        if not st.polls_enabled:
            hint = (
                '<p class="alert alert-info">Umfragen sind unter <code>[polls] enabled = False</code> '
                "deaktiviert. Verwaltung wirkt trotzdem auf <code>data/polls.pkl</code>.</p>"
            )

        rows = []
        for poll in polls.list_polls():
            pid = poll.get("id")
            active = poll.get("active", True)
            badge = (
                '<span class="badge text-bg-success">aktiv</span>'
                if active
                else '<span class="badge text-bg-secondary">geschlossen</span>'
            )
            total = sum(polls._vote_totals(poll))
            rows.append(
                "<tr>"
                f"<td><code>{pid}</code></td>"
                f"<td>{html_escape(str(poll.get('title', '')))}</td>"
                f"<td>{html_escape(str(poll.get('question', ''))[:80])}</td>"
                f"<td>{badge}</td>"
                f"<td>{total}</td>"
                f"<td>{html_escape(str(poll.get('created', '')))}</td>"
                f'<td><a class="btn btn-sm btn-outline-info" href="{url_for("polls_view", poll_id=pid)}">'
                "Anzeigen</a></td>"
                "</tr>"
            )
        table = "".join(rows) if rows else '<tr><td colspan="7">Keine Umfragen.</td></tr>'

        body = (
            hint
            + f'<p><a class="btn btn-success mb-3" href="{url_for("polls_new")}">Neue Umfrage</a></p>'
            + '<div class="table-scroll"><table class="nodes-table table-dark table-bordered">'
            + "<thead><tr><th>#</th><th>Titel</th><th>Frage</th><th>Status</th>"
            + "<th>Stimmen</th><th>Erstellt</th><th></th></tr></thead>"
            + f"<tbody>{table}</tbody></table></div>"
            + '<p class="small text-muted">Mesh: <code>!poll</code>, <code>!poll liste</code>, '
            "<code>!poll &lt;Nr&gt;</code>, <code>!poll &lt;Nr&gt; &lt;Option&gt;</code></p>"
        )

        return _render_admin_template(
            "{{ body|safe }}",
            title="Umfragen",
            active_tab="polls",
            body=Markup(body),
        )

    @app.route("/umfragen/new", methods=["GET", "POST"])
    @login_required
    def polls_new():
        import modules.polls as polls
        import modules.settings as st

        max_opt = int(getattr(st, "polls_max_options", 8))
        if request.method == "POST":
            title = (request.form.get("title") or "").strip()
            question = (request.form.get("question") or "").strip()
            raw_opts = (request.form.get("options") or "").strip()
            options = [ln.strip() for ln in raw_opts.splitlines() if ln.strip()]
            active = request.form.get("active") == "on"
            ok, txt, _pid = polls.create_poll(title, question, options, active=active)
            flash(txt, "success" if ok else "error")
            if ok:
                return redirect(url_for("polls_view", poll_id=_pid))
            return redirect(url_for("polls_new"))

        return _render_admin_html(
            f"""
  <p class="small text-muted">Pro Zeile eine Antwortoption (mind. 2, max. {max_opt}).</p>
  <form method="post">
    <label class="form-label">Titel (optional)</label>
    <input type="text" name="title" class="form-control mb-3" maxlength="80">
    <label class="form-label">Frage</label>
    <input type="text" name="question" class="form-control mb-3" required maxlength="200">
    <label class="form-label">Optionen</label>
    <textarea name="options" rows="6" class="form-control font-monospace mb-3" required
              placeholder="Ja&#10;Nein&#10;Enthaltung"></textarea>
    <div class="form-check mb-3">
      <input class="form-check-input" type="checkbox" name="active" id="pollActive" checked>
      <label class="form-check-label" for="pollActive">Sofort aktiv (Abstimmung im Mesh)</label>
    </div>
    <button type="submit" class="btn btn-success">Anlegen</button>
    <a href="{url_for("polls_index")}" class="btn btn-outline-secondary ms-2">Abbrechen</a>
  </form>
""",
            title="Neue Umfrage",
            active_tab="polls",
        )

    @app.route("/umfragen/<int:poll_id>")
    @login_required
    def polls_view(poll_id):
        import modules.polls as polls
        from modules.bbstools import bbs_party_display_label

        poll = polls.get_poll(poll_id)
        if not poll:
            flash("Umfrage nicht gefunden.", "error")
            return redirect(url_for("polls_index"))

        options = poll.get("options") or []
        votes = poll.get("votes") or {}
        totals = polls._vote_totals(poll)
        total = sum(totals)
        rows = []
        for i, opt in enumerate(options):
            voters = votes.get(str(i), [])
            voter_labels = ", ".join(
                html_escape(bbs_party_display_label(v)[:40]) for v in voters[:12]
            )
            if len(voters) > 12:
                voter_labels += f" … +{len(voters) - 12}"
            pct = f"{round(100 * totals[i] / total)}%" if total else "0%"
            rows.append(
                "<tr>"
                f"<td>{i + 1}</td>"
                f"<td>{html_escape(opt)}</td>"
                f"<td><strong>{totals[i]}</strong></td>"
                f"<td>{pct}</td>"
                f'<td class="small">{voter_labels or "—"}</td>'
                "</tr>"
            )
        table = "".join(rows)
        state = "aktiv" if poll.get("active", True) else "geschlossen"
        mesh_preview = html_escape(polls.format_poll_detail(poll_id))

        body = f"""
  <h2 class="h5">{html_escape(str(poll.get('title', '')))} <span class="badge text-bg-secondary">#{poll_id}</span></h2>
  <p><strong>Frage:</strong> {html_escape(str(poll.get('question', '')))}</p>
  <p class="text-muted small">Status: {state} · Erstellt: {html_escape(str(poll.get('created', '')))} · Gesamt: {total} Stimmen</p>
  <div class="table-scroll mb-3">
    <table class="nodes-table table-dark table-bordered table-sm">
      <thead><tr><th>#</th><th>Option</th><th>Stimmen</th><th>%</th><th>Knoten (Auszug)</th></tr></thead>
      <tbody>{table}</tbody>
    </table>
  </div>
  <h3 class="h6">Vorschau Mesh-Antwort</h3>
  <pre class="admin-pre">{mesh_preview}</pre>
  <div class="d-flex flex-wrap gap-2 mb-3">
    <form method="post" action="{url_for('polls_toggle', poll_id=poll_id)}">
      <input type="hidden" name="active" value="{'0' if poll.get('active', True) else '1'}">
      <button type="submit" class="btn btn-sm btn-outline-warning">{'Schließen' if poll.get('active', True) else 'Aktivieren'}</button>
    </form>
    <form method="post" action="{url_for('polls_reset', poll_id=poll_id)}" onsubmit="return confirm('Alle Stimmen löschen?');">
      <button type="submit" class="btn btn-sm btn-outline-secondary">Stimmen zurücksetzen</button>
    </form>
    <form method="post" action="{url_for('polls_delete', poll_id=poll_id)}" onsubmit="return confirm('Umfrage endgültig löschen?');">
      <button type="submit" class="btn btn-sm btn-danger">Löschen</button>
    </form>
    <a href="{url_for('polls_index')}" class="btn btn-sm btn-outline-secondary">Zurück</a>
  </div>
"""
        return _render_admin_html(
            body,
            title=f"Umfrage #{poll_id}",
            active_tab="polls",
        )

    @app.route("/umfragen/<int:poll_id>/toggle", methods=["POST"])
    @login_required
    def polls_toggle(poll_id):
        import modules.polls as polls

        active = request.form.get("active") == "1"
        ok, txt = polls.set_poll_active(poll_id, active)
        flash(txt, "success" if ok else "error")
        return redirect(url_for("polls_view", poll_id=poll_id))

    @app.route("/umfragen/<int:poll_id>/reset", methods=["POST"])
    @login_required
    def polls_reset(poll_id):
        import modules.polls as polls

        ok, txt = polls.reset_poll_votes(poll_id)
        flash(txt, "success" if ok else "error")
        return redirect(url_for("polls_view", poll_id=poll_id))

    @app.route("/umfragen/<int:poll_id>/delete", methods=["POST"])
    @login_required
    def polls_delete(poll_id):
        import modules.polls as polls

        ok, txt = polls.delete_poll(poll_id)
        flash(txt, "success" if ok else "error")
        return redirect(url_for("polls_index"))

    def _users_role_options(selected: str) -> str:
        parts = []
        for role in awa.ROLES:
            sel = " selected" if role == selected else ""
            parts.append(
                f'<option value="{html_escape(role)}"{sel}>'
                f"{html_escape(awa.ROLE_LABELS_DE[role])}</option>"
            )
        return "".join(parts)

    def _users_permissions_fieldset(
        *,
        role: str,
        overrides: Optional[dict] = None,
        disabled: bool = False,
    ) -> str:
        """Checkbox matrix: Zugang + nur lesen per delegable tab."""
        matrix = awa.effective_matrix_for_display(role, overrides or {})
        admin_locked = disabled or role == awa.ROLE_ADMINISTRATOR
        dis_attr = " disabled" if admin_locked else ""
        rows_html = []
        for tab_id in awa.DELEGABLE_TABS:
            level = matrix.get(tab_id)
            access_chk = " checked" if level is not None else ""
            ro_chk = " checked" if level == awa.ACCESS_RO else ""
            label = awa.TAB_LABELS_DE.get(tab_id, tab_id)
            rows_html.append(
                "<tr>"
                f"<td>{html_escape(label)}</td>"
                "<td class=\"text-center\">"
                f'<input class="form-check-input perm-access" type="checkbox" '
                f'name="perm_access_{html_escape(tab_id)}" value="1" '
                f'id="perm_access_{html_escape(tab_id)}"{access_chk}{dis_attr}>'
                "</td>"
                "<td class=\"text-center\">"
                f'<input class="form-check-input perm-ro" type="checkbox" '
                f'name="perm_ro_{html_escape(tab_id)}" value="1" '
                f'id="perm_ro_{html_escape(tab_id)}"{ro_chk}{dis_attr}>'
                "</td>"
                "</tr>"
            )
        hint = (
            '<p class="small text-muted mb-2">Administratoren haben immer vollen Zugriff '
            "(nicht änderbar). Tab <strong>Benutzer</strong> bleibt administrator-only und "
            "ist nicht delegierbar. Rolle = Vorgabe; abweichende Häkchen werden als Override gespeichert.</p>"
        )
        if admin_locked:
            hint += (
                '<p class="small text-muted mb-2"><em>Rechte für diese Rolle sind fest '
                "und nicht editierbar.</em></p>"
            )
        presets = html_escape(awa.role_presets_json_for_ui(), quote=True)
        return f"""
<div class="mt-2" id="permMatrix" data-role-presets="{presets}">
  <h2 class="h6">Rechte pro Bereich</h2>
  {hint}
  <div class="table-scroll">
  <table class="nodes-table table-dark table-bordered" style="max-width:640px">
    <thead><tr><th>Bereich</th><th>Zugang</th><th>nur lesen</th></tr></thead>
    <tbody>{"".join(rows_html)}</tbody>
  </table>
  </div>
</div>
<script>
(function(){{
  var box = document.getElementById('permMatrix');
  if (!box) return;
  var presets = {{}};
  try {{ presets = JSON.parse(box.getAttribute('data-role-presets') || '{{}}'); }} catch (e) {{}}
  var roleSel = document.querySelector('select[name="role"]');
  function applyPreset(role) {{
    var map = presets[role] || {{}};
    var locked = role === 'administrator';
    Object.keys(map).forEach(function(tab) {{
      var level = map[tab];
      var a = document.getElementById('perm_access_' + tab);
      var r = document.getElementById('perm_ro_' + tab);
      if (!a || !r) return;
      a.checked = level !== 'none';
      r.checked = level === 'ro';
      a.disabled = locked;
      r.disabled = locked;
    }});
  }}
  if (roleSel) {{
    roleSel.addEventListener('change', function() {{ applyPreset(roleSel.value); }});
  }}
  box.querySelectorAll('.perm-access').forEach(function(a) {{
    a.addEventListener('change', function() {{
      if (!a.checked) {{
        var id = a.id.replace('perm_access_', 'perm_ro_');
        var r = document.getElementById(id);
        if (r) r.checked = false;
      }}
    }});
  }});
}})();
</script>
"""

    @app.route("/admin/users")
    @login_required
    def users_index():
        csrf = awa.ensure_csrf_token(session)
        boot = awa.make_bootstrap_user(admin_username)
        rows = [
            "<tr>"
            f"<td><code>{html_escape(boot.username)}</code> "
            '<span class="badge text-bg-secondary">Bootstrap</span></td>'
            f"<td>{html_escape(boot.role_label)}</td>"
            "<td>aktiv</td>"
            "<td class=\"small text-muted\">config.ini / Env</td>"
            "<td class=\"small text-muted\">Passwort nur via Config/Env · immer voller Zugriff</td>"
            "</tr>"
        ]
        for u in user_store.list_users():
            uid = int(u["id"])
            status = "aktiv" if int(u["enabled"]) else "gesperrt"
            role_label = awa.ROLE_LABELS_DE.get(u["role"], u["role"])
            ov = u.get("permissions") or {}
            rights_hint = "Rollen-Standard" if not ov else f"{len(ov)} Override(s)"
            rows.append(
                "<tr>"
                f"<td><code>{html_escape(str(u['username']))}</code></td>"
                f"<td>{html_escape(role_label)}</td>"
                f"<td>{html_escape(status)}</td>"
                f"<td class=\"small text-muted\">{html_escape(str(u.get('created_at') or ''))}</td>"
                "<td class=\"text-nowrap\">"
                f'<span class="small text-muted me-2">{html_escape(rights_hint)}</span>'
                f'<a class="btn btn-sm btn-outline-secondary" href="{url_for("users_edit", user_id=uid)}">'
                "Bearbeiten</a> "
                f'<form method="post" action="{url_for("users_delete", user_id=uid)}" class="d-inline" '
                f'onsubmit="return confirm(\'Benutzer {html_escape(str(u["username"]))} wirklich löschen?\');">'
                f'<input type="hidden" name="csrf_token" value="{html_escape(csrf, quote=True)}">'
                '<button type="submit" class="btn btn-sm btn-danger">Löschen</button>'
                "</form></td>"
                "</tr>"
            )
        body = f"""
<p class="small text-muted mb-3">
  Zusätzliche ACP-Logins (SQLite). Der Bootstrap-Admin aus
  <code>[webAdmin]</code> / Env bleibt unverändert, nicht löschbar und nie eingeschränkt.
  Pro Benutzer können Bereichsrechte die Rollen-Vorgabe überschreiben.
  Mesh-<code>bbs_admin_list</code> ist davon getrennt.
</p>
<p><a class="btn btn-success" href="{url_for("users_new")}">Neuer Benutzer</a></p>
<div class="table-scroll">
<table class="nodes-table table-dark table-bordered">
<thead><tr><th>Benutzername</th><th>Rolle</th><th>Status</th><th>Erstellt</th><th></th></tr></thead>
<tbody>{"".join(rows)}</tbody>
</table>
</div>
"""
        return _render_admin_template(
            "{{ body|safe }}",
            title="Benutzer",
            active_tab="users",
            body=Markup(body),
        )

    @app.route("/admin/users/new", methods=["GET", "POST"])
    @login_required
    def users_new():
        csrf = awa.ensure_csrf_token(session)
        if request.method == "POST":
            if not awa.csrf_ok(session, request.form):
                flash("Sicherheits-Token fehlt oder ist abgelaufen — bitte die Seite neu laden.", "error")
                return redirect(url_for("users_new"))
            role = request.form.get("role") or awa.ROLE_USER
            enabled = request.form.get("enabled") in ("1", "on", "true", "True")
            pw = request.form.get("password") or ""
            pw2 = request.form.get("password_confirm") or ""
            if pw != pw2:
                flash("Passwort-Bestätigung stimmt nicht überein.", "error")
                return redirect(url_for("users_new"))
            absolute = awa.parse_permissions_from_form(request.form)
            deltas = awa.permissions_deltas_from_absolute(role, absolute)
            ok, msg, _uid = user_store.create_user(
                username=request.form.get("username") or "",
                password=pw,
                role=role,
                enabled=enabled,
                reserved_usernames=[admin_username],
                permissions=deltas,
            )
            flash(msg, "success" if ok else "error")
            if ok:
                return redirect(url_for("users_index"))
            return redirect(url_for("users_new"))

        perms = _users_permissions_fieldset(role=awa.ROLE_USER, overrides={})
        body = f"""
<form method="post" class="vstack gap-3" style="max-width:720px">
  <input type="hidden" name="csrf_token" value="{html_escape(csrf, quote=True)}">
  <div style="max-width:480px">
    <label class="form-label">Benutzername</label>
    <input type="text" name="username" class="form-control" required maxlength="64"
           autocomplete="off">
  </div>
  <div style="max-width:480px">
    <label class="form-label">Passwort</label>
    <input type="password" name="password" class="form-control" required minlength="8"
           autocomplete="new-password">
  </div>
  <div style="max-width:480px">
    <label class="form-label">Passwort bestätigen</label>
    <input type="password" name="password_confirm" class="form-control" required minlength="8"
           autocomplete="new-password">
  </div>
  <div style="max-width:480px">
    <label class="form-label">Rolle</label>
    <select name="role" class="form-select" id="usrRoleNew">{_users_role_options(awa.ROLE_USER)}</select>
  </div>
  <div class="form-check">
    <input class="form-check-input" type="checkbox" name="enabled" value="1" id="usrEnabled" checked>
    <label class="form-check-label" for="usrEnabled">Aktiv</label>
  </div>
  {perms}
  <div class="d-flex gap-2">
    <button type="submit" class="btn btn-success">Anlegen</button>
    <a href="{url_for("users_index")}" class="btn btn-outline-secondary">Abbrechen</a>
  </div>
</form>
"""
        return _render_admin_template(
            "{{ body|safe }}",
            title="Benutzer anlegen",
            active_tab="users",
            body=Markup(body),
        )

    @app.route("/admin/users/<int:user_id>/edit", methods=["GET", "POST"])
    @login_required
    def users_edit(user_id: int):
        row = user_store.get_by_id(user_id)
        if not row:
            flash("Benutzer nicht gefunden.", "error")
            return redirect(url_for("users_index"))
        csrf = awa.ensure_csrf_token(session)
        if request.method == "POST":
            if not awa.csrf_ok(session, request.form):
                flash("Sicherheits-Token fehlt oder ist abgelaufen — bitte die Seite neu laden.", "error")
                return redirect(url_for("users_edit", user_id=user_id))
            role = request.form.get("role") or row["role"]
            enabled = request.form.get("enabled") in ("1", "on", "true", "True")
            pw = request.form.get("password") or ""
            pw2 = request.form.get("password_confirm") or ""
            if pw or pw2:
                if pw != pw2:
                    flash("Passwort-Bestätigung stimmt nicht überein.", "error")
                    return redirect(url_for("users_edit", user_id=user_id))
            absolute = awa.parse_permissions_from_form(request.form)
            deltas = awa.permissions_deltas_from_absolute(role, absolute)
            ok, msg = user_store.update_user(
                user_id,
                role=role,
                enabled=enabled,
                password=pw if pw else None,
                permissions=deltas,
                update_permissions=True,
            )
            flash(msg, "success" if ok else "error")
            return redirect(url_for("users_index") if ok else url_for("users_edit", user_id=user_id))

        en_chk = " checked" if int(row["enabled"]) else ""
        role = str(row["role"])
        overrides = row.get("permissions") or {}
        perms = _users_permissions_fieldset(role=role, overrides=overrides)
        reset_form = ""
        if role != awa.ROLE_ADMINISTRATOR:
            reset_form = f"""
<form method="post" action="{url_for("users_reset_permissions", user_id=user_id)}" class="d-inline"
      onsubmit="return confirm('Rechte auf Rollen-Standard zurücksetzen?');">
  <input type="hidden" name="csrf_token" value="{html_escape(csrf, quote=True)}">
  <button type="submit" class="btn btn-outline-warning">Auf Rollen-Standard zurücksetzen</button>
</form>
"""
        body = f"""
<form method="post" class="vstack gap-3" style="max-width:720px">
  <input type="hidden" name="csrf_token" value="{html_escape(csrf, quote=True)}">
  <div style="max-width:480px">
    <label class="form-label">Benutzername</label>
    <input type="text" class="form-control" value="{html_escape(str(row['username']))}" disabled>
  </div>
  <div style="max-width:480px">
    <label class="form-label">Neues Passwort (leer = unverändert)</label>
    <input type="password" name="password" class="form-control" minlength="8"
           autocomplete="new-password">
  </div>
  <div style="max-width:480px">
    <label class="form-label">Passwort bestätigen</label>
    <input type="password" name="password_confirm" class="form-control" minlength="8"
           autocomplete="new-password">
  </div>
  <div style="max-width:480px">
    <label class="form-label">Rolle</label>
    <select name="role" class="form-select" id="usrRoleEdit">{_users_role_options(role)}</select>
  </div>
  <div class="form-check">
    <input class="form-check-input" type="checkbox" name="enabled" value="1" id="usrEnabledEdit"{en_chk}>
    <label class="form-check-label" for="usrEnabledEdit">Aktiv</label>
  </div>
  {perms}
  <div class="d-flex flex-wrap gap-2">
    <button type="submit" class="btn btn-success">Speichern</button>
    <a href="{url_for("users_index")}" class="btn btn-outline-secondary">Abbrechen</a>
  </div>
</form>
<div class="mt-3">{reset_form}</div>
"""
        return _render_admin_template(
            "{{ body|safe }}",
            title="Benutzer bearbeiten",
            active_tab="users",
            body=Markup(body),
        )

    @app.route("/admin/users/<int:user_id>/reset-permissions", methods=["POST"])
    @login_required
    def users_reset_permissions(user_id: int):
        if not awa.csrf_ok(session, request.form):
            flash("Sicherheits-Token fehlt oder ist abgelaufen — bitte die Seite neu laden.", "error")
            return redirect(url_for("users_edit", user_id=user_id))
        row = user_store.get_by_id(user_id)
        if not row:
            flash("Benutzer nicht gefunden.", "error")
            return redirect(url_for("users_index"))
        ok, _msg = user_store.reset_permissions(user_id)
        flash(
            "Rechte auf Rollen-Standard zurückgesetzt." if ok else "Zurücksetzen fehlgeschlagen.",
            "success" if ok else "error",
        )
        return redirect(url_for("users_edit", user_id=user_id))

    @app.route("/admin/users/<int:user_id>/delete", methods=["POST"])
    @login_required
    def users_delete(user_id: int):
        if not awa.csrf_ok(session, request.form):
            flash("Sicherheits-Token fehlt oder ist abgelaufen — bitte die Seite neu laden.", "error")
            return redirect(url_for("users_index"))
        row = user_store.get_by_id(user_id)
        if not row:
            flash("Benutzer nicht gefunden.", "error")
            return redirect(url_for("users_index"))
        # Prevent deleting the currently logged-in DB user.
        if getattr(current_user, "db_id", None) == user_id:
            flash("Eigenen Account nicht löschen — bitte einen anderen Admin nutzen.", "error")
            return redirect(url_for("users_index"))
        if (
            row["role"] == awa.ROLE_ADMINISTRATOR
            and int(row["enabled"]) == 1
            and user_store.count_enabled_admins() <= 1
        ):
            flash(
                "Hinweis: letzter DB-Administrator wird gelöscht; Config-/Env-Admin bleibt verfügbar.",
                "info",
            )
        ok, msg = user_store.delete_user(user_id)
        flash(msg, "success" if ok else "error")
        return redirect(url_for("users_index"))

    @app.route("/logout", methods=["GET", "POST"])
    @login_required
    def logout():
        # Abmelden nur per POST (CSRF-geprüft in before_request). Ein GET, etwa aus
        # einem alten Lesezeichen oder von einer fremden Seite, meldet nicht ab.
        if request.method != "POST":
            return redirect(url_for("choose"))
        # Zähler erhöhen: damit sind alle Sitzungen dieses Kontos beendet, auch
        # kopierte Cookies und andere Geräte.
        try:
            if getattr(current_user, "is_bootstrap", False):
                user_store.bump_bootstrap_session_epoch()
            elif getattr(current_user, "db_id", None) is not None:
                user_store.bump_session_epoch(int(current_user.db_id))
        except Exception:
            from modules.log import logger

            logger.exception("Web admin: Sitzungszähler beim Logout nicht erhöht")
        logout_user()
        session.pop(awa.SESSION_STAMP_KEY, None)
        return redirect(url_for("index_dashboard"))

    return app


def _configured_session_hours(settings_mod) -> float:
    """[webAdmin] sessionHours (Standard 12); ungültige Werte fallen auf 12 zurück."""
    try:
        raw = settings_mod.config["webAdmin"].get("sessionHours", "12")
        hours = float(str(raw).strip() or "12")
    except Exception:
        return 12.0
    return hours if 0 < hours <= 24 * 31 else 12.0


def start_admin_web_background():
    """Spawn Flask app in a daemon thread (call from mesh_bot after settings load)."""
    from modules.log import logger
    import modules.settings as my_settings

    if not my_settings.web_admin_enabled:
        return

    pw = os.environ.get("HESSENBOT_WEB_PASSWORD", my_settings.web_admin_password)
    if not pw:
        logger.error(
            "Web admin: enabled but no password; set [webAdmin] password or HESSENBOT_WEB_PASSWORD."
        )
        return

    sk = os.environ.get("HESSENBOT_WEB_SECRET", my_settings.web_admin_secret_key)
    if not sk:
        sk = secrets.token_hex(32)
        logger.warning(
            "Web admin: no secret_key / HESSENBOT_WEB_SECRET; using a random session key (restarts log you out)."
        )
    elif len(sk) < _MIN_SECRET_KEY_LEN:
        # Nicht abweisen (das würde Betreiber aussperren), aber deutlich warnen.
        logger.warning(
            "Web admin: secret_key / HESSENBOT_WEB_SECRET hat weniger als %d Zeichen. Ein kurzer "
            "Sitzungsschlüssel lässt sich erraten; bitte einen langen Zufallswert setzen "
            "(z. B. python3 -c 'import secrets; print(secrets.token_hex(32))').",
            _MIN_SECRET_KEY_LEN,
        )

    alert_p = (
        _abs_path(my_settings.web_admin_alert_file)
        if my_settings.web_admin_alert_file
        else _abs_path(my_settings.file_monitor_file_path)
    )
    news_p = (
        _abs_path(my_settings.web_admin_news_file)
        if my_settings.web_admin_news_file
        else _abs_path(my_settings.news_file_path)
    )
    log_d = (
        _abs_path(my_settings.web_admin_log_dir)
        if my_settings.web_admin_log_dir
        else _abs_path("logs")
    )

    from modules import service_api as sapi

    env_api = os.environ.get("HESSENBOT_API_TOKEN", "").strip()
    sapi.configure(
        enabled=bool(getattr(my_settings, "web_admin_api_enabled", False)),
        token_hash=getattr(my_settings, "web_admin_api_token_hash", "") or "",
        env_token=env_api,
        log_dir=log_d,
    )

    users_db = getattr(my_settings, "web_admin_users_db", "") or awa.DEFAULT_USERS_DB
    app = create_app(
        alert_path=alert_p,
        news_path=news_p,
        log_dir=log_d,
        admin_username=my_settings.web_admin_username,
        admin_password=pw,
        secret_key=sk,
        users_db_path=awa.resolve_users_db_path(users_db),
        trust_cloudflare_headers=bool(
            getattr(my_settings, "web_admin_trust_cloudflare_headers", True)
        ),
        security_headers=bool(getattr(my_settings, "web_admin_security_headers", True)),
        auth_fail_log=bool(getattr(my_settings, "web_admin_auth_fail_log", True)),
        session_hours=_configured_session_hours(my_settings),
    )

    host = my_settings.web_admin_host
    port = my_settings.web_admin_port

    def run():
        app.run(
            host=host,
            port=port,
            debug=False,
            use_reloader=False,
            threaded=True,
        )

    threading.Thread(target=run, daemon=True, name="web_admin").start()
    logger.info(
        f"Web UI listening on http://{host}:{port}/ (stats) and http://{host}:{port}/admin (login)"
    )
    if sapi.is_active():
        logger.info(
            "Web admin: Service-API aktiv (POST /api/v1/dm, GET /api/v1/whoami) — Quelle=%s",
            sapi.token_source(),
        )
    elif sapi.is_enabled():
        logger.warning(
            "Web admin: Service-API eingeschaltet, aber kein Token (Admin → API oder HESSENBOT_API_TOKEN)."
        )
