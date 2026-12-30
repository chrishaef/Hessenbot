#!/usr/bin/env python3
# Portal layout — design aligned with MH-Landingpage & MQTT-Webinterface.

from __future__ import annotations

import re
from html import escape as html_escape
from typing import List, Tuple

THEME_SCRIPT = """<script>(function(){var t=localStorage.getItem('theme');var dark=t==='dark'||(t!=='light'&&window.matchMedia('(prefers-color-scheme:dark)').matches);document.documentElement.setAttribute('data-bs-theme',dark?'dark':'light');}());</script>"""

# Legacy bookmarks /#bbs and /#nodedb → real routes (hash is not sent to the server).
DASH_HASH_REDIRECT = (
    '<script>(function(){var h=(location.hash||"").replace(/^#/,"");'
    'if(h==="bbs"||h==="nodedb"){location.replace("/"+h+location.search);}})();</script>'
)

THEME_TOGGLE_SCRIPT = """
<script>
(function () {
  var ICONS = { auto: 'bi-circle-half', dark: 'bi-moon-stars-fill', light: 'bi-sun-fill' };
  var TITLES = { auto: 'Automatisch – klicken für Dunkel', dark: 'Dunkel – klicken für Hell', light: 'Hell – klicken für Automatisch' };
  function getStored() { return localStorage.getItem('theme'); }
  function applyTheme() {
    var stored = getStored();
    var dark = stored === 'dark' || (stored !== 'light' && window.matchMedia('(prefers-color-scheme: dark)').matches);
    var next = dark ? 'dark' : 'light';
    document.documentElement.setAttribute('data-bs-theme', next);
    var btn = document.getElementById('theme-toggle');
    if (btn) { var icon = btn.querySelector('i'); if (icon) icon.className = 'bi ' + ICONS[stored || 'auto']; btn.title = TITLES[stored || 'auto']; }
    try { document.dispatchEvent(new CustomEvent('hb-themechange', { detail: { theme: next } })); } catch (e) {}
  }
  window.__themeToggle = function () {
    var cur = getStored();
    if (!cur) localStorage.setItem('theme', 'dark');
    else if (cur === 'dark') localStorage.setItem('theme', 'light');
    else localStorage.removeItem('theme');
    applyTheme();
  };
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', applyTheme);
  applyTheme();
})();
</script>
"""

PORTAL_ASSETS = """
<link rel="icon" href="/static/portal/lora-favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.3/font/bootstrap-icons.css">
<link rel="stylesheet" href="/static/portal/style.css?v=44">
"""

ADMIN_TABS: List[Tuple[str, str, str]] = [
    ("home", "Übersicht", "choose"),
    ("dm", "Mesh-DM", "edit_dm"),
    ("group_dm", "Group-DM", "group_dm_index"),
    ("news", "News", "edit_news"),
    ("messages", "Kanal", "live_messages"),
    ("nodes", "NodeDB", "nodes_list"),
    ("nodesettings", "Node Settings", "node_settings_index"),
    ("meshadmin", "Admin", "mesh_admin_index"),
    ("motd", "MOTD", "motd_edit"),
    ("scheduler", "Scheduler", "scheduler_edit"),
    ("channeltest", "Channel-Test", "channel_test_index"),
    ("traceroute", "Traceroute", "traceroute_index"),
    ("blitzwatch", "Blitzwatch", "blitzwatch_admin_index"),
    ("warnings", "Warnungen", "warnings_admin_index"),
    ("bbs", "BBS", "bbs_index"),
    ("polls", "Umfragen", "polls_index"),
    ("settings", "Einstellungen", "settings_index"),
    ("api", "API", "service_api_admin"),
    ("banlist", "Banliste", "banlist_index"),
    ("limits", "Limits", "limits_index"),
    ("logs", "Logs", "logs"),
    ("users", "Benutzer", "users_index"),
]


# Public link previews (Open Graph / Twitter). Square image stays readable
# when messengers crop to a small thumbnail. New filename busts cached wide cards.
SOCIAL_PREVIEW_PATH = "/static/portal/social-preview-square.png"
SOCIAL_PREVIEW_SITE = "bot.meshhessen.de"
SOCIAL_PREVIEW_TITLE = "Der Hessenbot"
SOCIAL_PREVIEW_DESCRIPTION = "Meshtastic-Bot für Mesh Hessen"
SOCIAL_PREVIEW_WIDTH = 1200
SOCIAL_PREVIEW_HEIGHT = 1200
_HOST_RE = re.compile(
    r"^(?:"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*"
    r"|(?:\d{1,3}\.){3}\d{1,3}"
    r"|\[[0-9A-Fa-f:.]+\]"
    r")(?::\d{1,5})?$"
)


def portal_head(title: str = "Hessenbot") -> str:
    return THEME_SCRIPT + PORTAL_ASSETS + f"<title>{html_escape(title)}</title>"


def _safe_request_host(host: str) -> str:
    text = (host or "").strip()
    if not text or not _HOST_RE.match(text):
        return ""
    return text


def request_public_origin() -> str:
    """Absolute origin from the current request host, or empty outside a request."""
    try:
        from flask import has_request_context, request
        from modules.web_security import request_is_https
    except Exception:
        return ""
    if not has_request_context():
        return ""
    host = _safe_request_host(getattr(request, "host", "") or "")
    if not host:
        return ""
    trust_cf = True
    try:
        from flask import current_app

        trust_cf = bool(current_app.config.get("HB_TRUST_CLOUDFLARE_HEADERS", True))
    except Exception:
        trust_cf = True
    scheme = "https" if request_is_https(request, trust_cloudflare=trust_cf) else "http"
    return f"{scheme}://{host}"


def portal_social_meta(*, title: str, public: bool) -> str:
    """Open Graph / Twitter tags for public pages. Admin pages stay generic."""
    origin = request_public_origin()
    if not origin:
        return ""
    image = html_escape(origin + SOCIAL_PREVIEW_PATH, quote=True)
    if public:
        try:
            from flask import request

            path = request.path or "/"
        except Exception:
            path = "/"
        if not path.startswith("/"):
            path = "/"
        page_url = origin + path
        description = SOCIAL_PREVIEW_DESCRIPTION
        # Shared homepage uses the default card title, not the Statistik page title.
        if path.rstrip("/") == "":
            page_title = SOCIAL_PREVIEW_TITLE
        else:
            page_title = title or SOCIAL_PREVIEW_TITLE
    else:
        # Login/ACP: no page title or body text in crawler previews.
        page_title = SOCIAL_PREVIEW_TITLE
        page_url = origin + "/"
        description = SOCIAL_PREVIEW_DESCRIPTION
    title_esc = html_escape(page_title, quote=True)
    desc_esc = html_escape(description, quote=True)
    url_esc = html_escape(page_url, quote=True)
    site_esc = html_escape(SOCIAL_PREVIEW_SITE, quote=True)
    return (
        f'<meta name="description" content="{desc_esc}">\n'
        f'  <meta property="og:type" content="website">\n'
        f'  <meta property="og:site_name" content="{site_esc}">\n'
        f'  <meta property="og:title" content="{title_esc}">\n'
        f'  <meta property="og:description" content="{desc_esc}">\n'
        f'  <meta property="og:url" content="{url_esc}">\n'
        f'  <meta property="og:image" content="{image}">\n'
        f'  <meta property="og:image:width" content="{SOCIAL_PREVIEW_WIDTH}">\n'
        f'  <meta property="og:image:height" content="{SOCIAL_PREVIEW_HEIGHT}">\n'
        f'  <meta property="og:image:alt" content="Hessenbot – Meshhessen">\n'
        f'  <meta name="twitter:card" content="summary">\n'
        f'  <meta name="twitter:title" content="{title_esc}">\n'
        f'  <meta name="twitter:description" content="{desc_esc}">\n'
        f'  <meta name="twitter:image" content="{image}">'
    )


def _dash_nav_link(label: str, icon: str, href: str, *, active: bool = False) -> str:
    active_cls = " dash-view-btn--active" if active else ""
    return f"""
        <li class="nav-item">
          <a class="btn btn-sm dash-view-btn{active_cls}" href="{html_escape(href)}">
            <i class="bi bi-{html_escape(icon)} me-1"></i>{html_escape(label)}
          </a>
        </li>"""


def portal_navbar(
    *,
    active: str = "stats",
    admin_href: str | None = None,
    commands_href: str = "/befehle",
    faq_href: str = "/faq",
    show_lagebild: bool = False,
    show_antenna: bool = False,
) -> str:
    admin_btn = ""
    if admin_href:
        admin_btn = (
            f'<a class="btn btn-success btn-sm" href="{html_escape(admin_href)}">'
            '<i class="bi bi-shield-lock me-1"></i>Admin</a>'
        )
    chref = commands_href or "/befehle"
    fhref = faq_href or "/faq"
    lagebild_link = (
        _dash_nav_link("Lagebild", "compass", "/lagebild", active=(active == "lagebild"))
        if show_lagebild
        else ""
    )
    antenna_link = (
        _dash_nav_link("Antenne", "broadcast", "/antenne", active=(active == "antenna"))
        if show_antenna
        else ""
    )
    nav_primary = f"""
      <ul class="navbar-nav me-auto align-items-center gap-1 dash-view-nav">
        {_dash_nav_link("Statistik", "bar-chart-line", "/", active=(active == "stats"))}
        {lagebild_link}
        {_dash_nav_link("Befehle", "terminal", chref, active=(active == "commands"))}
        {_dash_nav_link("Blitzwatch", "lightning-charge", "/mein-blitzwatch", active=(active == "blitzwatch"))}
        {antenna_link}
        {_dash_nav_link("BBS", "inboxes", "/bbs", active=(active == "bbs"))}
        {_dash_nav_link("NodeDB", "diagram-3", "/nodedb", active=(active == "nodedb"))}
        {_dash_nav_link("FAQ/Hilfe", "life-preserver", fhref, active=(active == "faq"))}
      </ul>"""
    return f"""
<nav class="navbar navbar-expand-lg sticky-top portal-navbar" data-bs-theme="dark">
  <div class="container-fluid px-3">
    <a class="navbar-brand d-flex align-items-center gap-2" href="/">
      <i class="bi bi-broadcast-pin text-success fs-4"></i>
      <span class="fw-semibold">Hessenbot</span>
    </a>
    <button class="navbar-toggler border-0" type="button" data-bs-toggle="collapse"
            data-bs-target="#portalNav" aria-label="Navigation">
      <span class="navbar-toggler-icon"></span>
    </button>
    <div class="collapse navbar-collapse" id="portalNav">
{nav_primary}
      <ul class="navbar-nav align-items-center gap-2">
        <li class="nav-item">
          <button id="theme-toggle" type="button" class="btn btn-link nav-link px-2"
                  onclick="window.__themeToggle()"><i class="bi bi-circle-half"></i></button>
        </li>
        <li class="nav-item">{admin_btn}</li>
      </ul>
    </div>
  </div>
</nav>
"""


def portal_footer() -> str:
    github = "https://github.com/chrishaef/Hessenbot"
    return f"""<footer class="portal-footer">
  <span>Hessenbot — powered by
    <a href="https://meshhessen.de" target="_blank" rel="noopener noreferrer">Meshhessen.de</a>
  </span>
  <span class="sep">·</span>
  <a href="/impressum">Impressum</a>
  <span class="sep">·</span>
  <a href="/datenschutz">Datenschutz</a>
  <span class="sep">·</span>
  <a href="{html_escape(github)}" target="_blank" rel="noopener noreferrer"
     title="Quellcode und Dokumentation auf GitHub">
    <i class="bi bi-github me-1"></i>GitHub
  </a>
</footer>"""


def portal_particles_html() -> str:
    return (
        '<div class="bg-canvas" aria-hidden="true"><canvas id="particles"></canvas></div>'
        '<script src="/static/portal/particles.js"></script>'
    )


def portal_shell_start(
    *,
    title: str,
    body_class: str = "particles-page",
    active_nav: str = "stats",
    admin_href: str | None = None,
    particles: bool = True,
    csrf_token: str | None = None,
    show_lagebild: bool | None = None,
    hash_redirect: bool = False,
) -> str:
    extra = " particles-page" if particles else ""
    bg = portal_particles_html() if particles else ""
    if show_lagebild is None:
        try:
            from flask_login import current_user
            from modules.web_lagebild import show_lagebild_nav

            show_lagebild = show_lagebild_nav(current_user=current_user)
        except Exception:
            show_lagebild = False
    try:
        import modules.settings as _st

        show_antenna = bool(getattr(_st, "antenna_enabled", False))
    except Exception:
        show_antenna = False
    nav = portal_navbar(
        active=active_nav,
        admin_href=admin_href,
        show_lagebild=bool(show_lagebild),
        show_antenna=show_antenna,
    )
    csrf_bits = ""
    if csrf_token:
        csrf_bits = (
            f'<meta name="csrf-token" content="{html_escape(csrf_token, quote=True)}">'
            '<script src="/static/portal/csrf.js?v=1"></script>'
        )
    hash_boot = DASH_HASH_REDIRECT if hash_redirect else ""
    social = portal_social_meta(title=title, public=(active_nav != "admin"))
    social_bits = f"\n  {social}" if social else ""
    return f"""<!DOCTYPE html>
<html lang="de">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">{social_bits}
  {csrf_bits}
  {hash_boot}
  {portal_head(title)}
</head>
<body class="{html_escape(body_class)}{extra}">
{bg}
{nav}
"""


def portal_shell_end() -> str:
    return (
        portal_footer()
        + '<script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js"></script>'
        + THEME_TOGGLE_SCRIPT
        + "</body></html>"
    )


def render_admin_tabs(active: str) -> str:
    parts = ['<nav class="admin-tab-bar" aria-label="Admin-Navigation">']
    for tab_id, label, endpoint in ADMIN_TABS:
        cls = "admin-tab admin-tab--active" if active == tab_id else "admin-tab"
        parts.append(
            f'<a href="{{{{ url_for(\'{endpoint}\') }}}}" class="{cls}">{html_escape(label)}</a>'
        )
    parts.append('<span class="admin-tab-spacer"></span>')
    parts.append(
        '<a href="{{ url_for(\'logout\') }}" class="admin-tab admin-tab--logout">Logout</a>'
    )
    parts.append("</nav>")
    return "".join(parts)


def admin_inner_wrap(inner_html: str, *, page_title: str, active_tab: str = "home") -> str:
    return f"""
<div class="portal-wrapper portal-wrapper--admin">
  <main class="portal-main">
    <div class="home-content portal-admin-content py-4">
      <h1 class="h3 section-title mb-3">
        <i class="bi bi-gear-wide-connected text-success me-2"></i>{html_escape(page_title)}
      </h1>
      {render_admin_tabs(active_tab)}
      <div class="portal-card">
        {inner_html}
      </div>
    </div>
  </main>
</div>
"""
