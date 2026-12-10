#!/usr/bin/env python3
"""Render real portal dashboard + Admin CP previews for LoRa logo replacement options.

Writes HTML under /opt/cursor/artifacts/lora-logo-options/ and copies draft PNGs
into a local static tree for Chrome screenshots. Does not change production assets.
"""

from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from modules.admin_web_theme import (  # noqa: E402
    portal_shell_end,
    portal_shell_start,
)
from modules.link_status import render_link_controls_bar, render_link_status_rows  # noqa: E402
from modules.web_dashboard import (  # noqa: E402
    _kpi_logo_html,
    _metric_card,
    _status_card,
    format_message_transport_badge,
)

OUT = Path("/opt/cursor/artifacts/lora-logo-options")
DRAFTS = ROOT / "static" / "portal" / "logo-drafts"
STATIC_PREVIEW = OUT / "static" / "portal"

OPTIONS = {
    "a": "A · Weiche Bögen am a (Cantarell)",
    "b": "B · Nur oben am a (JetBrains Mono)",
    "c": "C · Winkel-Pulse am a (Liberation)",
}

# Green glow for Funk mark (overrides cyan Alliance glow in preview CSS).
GLOW_OVERRIDE = """
<style>
.metric-logo--lora, .mesh-via-logo--lora { --logo-glow: 16, 185, 129; --via-logo-glow: 16, 185, 129; }
</style>
"""

SAMPLE_LINK = {
    "hardware": [{"connected": True, "tx_enabled": True, "mqtt_enabled": True}],
    "mqtt": {"state": "ok", "text": "", "node_enabled": True},
    "rates": {
        "lora": {
            "building": False,
            "in": {
                "per_hour": 504,
                "series": [2, 3, 4, 3, 5, 6, 5, 7, 8, 7, 9, 10],
            },
            "out": {
                "per_hour": 120,
                "series": [1, 1, 2, 2, 3, 2, 3, 4, 3, 4, 5, 4],
            },
        },
        "mqtt": {
            "building": False,
            "in": {
                "per_hour": 1776,
                "series": [10, 12, 11, 14, 13, 15, 16, 14, 18, 17, 19, 20],
            },
            "out": {
                "per_hour": 80,
                "series": [1, 2, 1, 2, 2, 3, 2, 3, 3, 2, 3, 4],
            },
        },
    },
}


def _rewrite_lora_srcs(html: str, option: str) -> str:
    """Point production lora-logo PNG refs at the option draft SVGs (light/dark)."""
    html = re.sub(
        r"/static/portal/lora-logo\.png(\?v=\d+)?",
        f"/static/portal/logo-drafts/option-{option}-light.svg",
        html,
    )
    html = re.sub(
        r"/static/portal/lora-logo-dark\.png(\?v=\d+)?",
        f"/static/portal/logo-drafts/option-{option}-dark.svg",
        html,
    )
    return html


def _admin_tabs() -> str:
    tabs = [
        ("Übersicht", True),
        ("Mesh-DM", False),
        ("News", False),
        ("Kanal", False),
        ("NodeDB", False),
        ("Node Settings", False),
        ("Admin", False),
        ("MOTD", False),
        ("Scheduler", False),
        ("Channel-Test", False),
        ("Blitzwatch", False),
        ("BBS", False),
        ("Umfragen", False),
        ("Einstellungen", False),
        ("API", False),
        ("Banliste", False),
        ("Limits", False),
        ("Logs", False),
        ("Benutzer", False),
    ]
    parts = ['<nav class="admin-tab-bar" aria-label="Admin-Navigation">']
    for label, active in tabs:
        cls = "admin-tab admin-tab--active" if active else "admin-tab"
        parts.append(f'<a href="#" class="{cls}">{label}</a>')
    parts.append('<span class="admin-tab-spacer"></span>')
    parts.append('<a href="#" class="admin-tab admin-tab--logout">Logout</a>')
    parts.append("</nav>")
    return "".join(parts)


def _messages_preview() -> str:
    rows = []
    for transport, who, text in (
        ("radio", "SKCR", "QSL !ping"),
        ("radio+mqtt", "BS1", "Wetter OK"),
        ("mqtt", "GWCR", "Node online"),
    ):
        badge = format_message_transport_badge(transport)
        rows.append(
            f'<li class="dash-toplist-msg">'
            f'<span class="dash-toplist-msg__via">{badge}</span> '
            f'<strong>{who}</strong> · {text}</li>'
        )
    return (
        '<div class="section-card mb-0">'
        '<h2 class="section-title h5"><i class="bi bi-chat-left-text me-2 text-success"></i>'
        "Letzte Nachrichten</h2>"
        f'<ul class="list-unstyled mb-0 dash-toplist">{"".join(rows)}</ul></div>'
    )


def _dashboard_body() -> str:
    from modules.web_dashboard import _hardware_status_card, _mqtt_status_card

    cards = [
        _metric_card("Nachrichten", "448", "letzte 24h", key="messages"),
        _metric_card("Befehle", "25", "94 Aufrufe (24h)", "text-success", key="commands"),
        _metric_card("Nutzer", "30", "letzte 24h", "text-info", key="users"),
        _metric_card("BBS öffentlich", "1", "live", key="bbs_public"),
        _metric_card("BBS DMs", "0", key="bbs_dm"),
        _metric_card("Mesh-Knoten", "543", "", "text-success", key="nodes"),
        _hardware_status_card(SAMPLE_LINK),
        _mqtt_status_card(SAMPLE_LINK),
    ]
    return f"""
<div class="portal-wrapper">
  <main class="portal-main">
    <div class="home-content py-4 px-3">
      <div class="hero-section mb-4">
        <h1 class="display-6 fw-bold mb-0">
          <i class="bi bi-broadcast text-success me-2"></i>Hessenbot
        </h1>
      </div>
      <div class="stat-grid mb-4">{"".join(cards)}</div>
      {_messages_preview()}
    </div>
  </main>
</div>
"""


def _admin_body() -> str:
    rows = render_link_status_rows(SAMPLE_LINK, can_control=True)
    controls = render_link_controls_bar(
        {"lora_tx_enabled": True, "mqtt_enabled": True}, can_control=True
    )
    return f"""
<div class="portal-wrapper portal-wrapper--admin">
  <main class="portal-main">
    <div class="home-content portal-admin-content py-4">
      <h1 class="h3 section-title mb-3">
        <i class="bi bi-gear-wide-connected text-success me-2"></i>Übersicht
      </h1>
      {_admin_tabs()}
      <div class="portal-card">
        <h3 class="h6 section-title mb-2"><i class="bi bi-activity me-2 text-success"></i>Verbindung</h3>
        {rows}
        <hr class="my-3">
        <h3 class="h6 section-title mb-2"><i class="bi bi-pc-display me-2 text-success"></i>Host</h3>
        <div class="row g-2 mb-2">
          <div class="col-md-4"><div class="metric-card"><div class="metric-label">Uptime</div><div class="metric-value small">3d 14h 22m</div></div></div>
          <div class="col-md-4"><div class="metric-card"><div class="metric-label">RAM</div><div class="metric-value small">1.18 / 1.81 GB</div></div></div>
          <div class="col-md-4"><div class="metric-card"><div class="metric-label">Disk</div><div class="metric-value small">42 %</div></div></div>
        </div>
        <hr class="my-3">
        <h3 class="h6 section-title mb-2"><i class="bi bi-cpu me-2 text-success"></i>System</h3>
        {controls}
        <div class="admin-shutdown-box mb-0 mt-3">
          <div class="fw-semibold">Raspberry Pi herunterfahren</div>
          <div class="form-text mb-0">Nur Administrator · Passwort erneut eingeben</div>
        </div>
      </div>
    </div>
  </main>
</div>
"""


def _page(title: str, body: str, *, theme: str, active_nav: str, admin: bool) -> str:
    start = portal_shell_start(
        title=title,
        active_nav=active_nav,
        admin_href="/admin" if not admin else None,
        particles=True,
        dash_view_tabs=not admin,
    )
    # Force theme for deterministic screenshots + green glow for drafts
    force = (
        f"<script>localStorage.setItem('theme','{theme}');"
        f"document.documentElement.setAttribute('data-bs-theme','{theme}');</script>"
        + GLOW_OVERRIDE
    )
    return start.replace("</head>", force + "</head>") + body + portal_shell_end()


def _prepare_static() -> None:
    STATIC_PREVIEW.mkdir(parents=True, exist_ok=True)
    # Real CSS + MQTT logos for comparison context
    for name in (
        "style.css",
        "mqtt-logo.png",
        "mqtt-logo-dark.png",
        "messages-logo.png",
        "messages-logo-dark.png",
        "commands-logo.png",
        "commands-logo-dark.png",
        "users-logo.png",
        "users-logo-dark.png",
        "bbs-public-logo.png",
        "bbs-public-logo-dark.png",
        "crypted-logo.png",
        "crypted-logo-dark.png",
        "mesh-logo.png",
        "mesh-logo-dark.png",
        "particles.js",
    ):
        src = ROOT / "static" / "portal" / name
        if src.exists():
            shutil.copy2(src, STATIC_PREVIEW / name)
    drafts_out = STATIC_PREVIEW / "logo-drafts"
    drafts_out.mkdir(exist_ok=True)
    for p in DRAFTS.glob("option-*.svg"):
        shutil.copy2(p, drafts_out / p.name)
    # Current LoRa for side-by-side on index
    shutil.copy2(ROOT / "static/portal/lora-logo.png", STATIC_PREVIEW / "lora-logo.png")
    shutil.copy2(
        ROOT / "static/portal/lora-logo-dark.png", STATIC_PREVIEW / "lora-logo-dark.png"
    )


def _index_html() -> str:
    cards = []
    for key, label in OPTIONS.items():
        cards.append(
            f"""
            <div class="col-md-4">
              <div class="portal-card h-100 text-center">
                <div class="fw-semibold mb-2">{label}</div>
                <img src="/static/portal/logo-drafts/option-{key}-dark.svg" alt="{label}"
                     width="96" height="96" style="background:#0f1419;border-radius:12px;padding:12px">
                <div class="small text-muted mt-2">Favicon 16×16</div>
                <img src="/static/portal/logo-drafts/option-{key}-dark.svg" alt=""
                     width="16" height="16" style="image-rendering:auto">
                <div class="mt-3 d-flex gap-2 justify-content-center">
                  <a class="btn btn-sm btn-success" href="dashboard-{key}-dark.html">Dashboard</a>
                  <a class="btn btn-sm btn-outline-success" href="admin-{key}-dark.html">Admin</a>
                </div>
              </div>
            </div>"""
        )
    return f"""<!DOCTYPE html>
<html lang="de" data-bs-theme="dark">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css">
  <link rel="stylesheet" href="/static/portal/style.css">
  <title>LoRa-Logo Alternativen</title>
</head>
<body class="p-4" style="background:var(--body-bg)">
  <h1 class="h3 mb-2">LoRa-Logo Alternativen</h1>
  <p class="text-muted">Originalmarke ersetzen — Entwürfe im echten Portal-Layout.</p>
  <div class="row g-3 mb-4">{"".join(cards)}</div>
  <div class="portal-card">
    <div class="fw-semibold mb-2">Aktuell (Trademark — zum Vergleich)</div>
    <img src="/static/portal/lora-logo-dark.png" alt="current" height="48">
  </div>
</body></html>
"""


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    _prepare_static()
    (OUT / "index.html").write_text(_index_html(), encoding="utf-8")
    for key in OPTIONS:
        for theme in ("dark", "light"):
            dash = _rewrite_lora_srcs(
                _page(
                    f"Dashboard Option {key.upper()}",
                    _dashboard_body(),
                    theme=theme,
                    active_nav="stats",
                    admin=False,
                ),
                key,
            )
            admin = _rewrite_lora_srcs(
                _page(
                    f"Admin Option {key.upper()}",
                    _admin_body(),
                    theme=theme,
                    active_nav="stats",
                    admin=True,
                ),
                key,
            )
            (OUT / f"dashboard-{key}-{theme}.html").write_text(dash, encoding="utf-8")
            (OUT / f"admin-{key}-{theme}.html").write_text(admin, encoding="utf-8")
    print(f"Wrote previews to {OUT}")


if __name__ == "__main__":
    main()
