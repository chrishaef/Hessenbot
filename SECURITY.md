# Security Policy

## Supported versions

Hessenbot is developed as **rolling code** on the `main` branch. Security fixes are applied there; please update regularly (`git pull` / your deploy process).

| Branch / release | Supported |
| ---------------- | --------- |
| `main` (latest)  | Yes       |
| Older commits / forks without updates | No |

## Reporting a vulnerability

Please **do not** open a public GitHub issue for security-sensitive findings (e.g. auth bypass, remote code execution, exposure of secrets, privilege escalation in the web admin).

Prefer one of these:

1. **GitHub Security Advisory** (private): Repository → Security → Advisories → “New draft security advisory” (if enabled for the repo)
2. **Private contact** via a GitHub issue titled `[SECURITY]` **without** exploit details, asking for a secure channel — or open a draft advisory as above

Include what you can safely share:

- Affected version / commit
- Description of the issue and impact
- Steps to reproduce (or a proof-of-concept)
- Whether you plan a public disclosure timeline

You should hear back within a few days when possible. Please give a reasonable time to fix before public disclosure.

## Scope (examples)

In scope:

- Web admin authentication / session handling
- Unauthenticated access to admin-only or node-specific settings
- Injection or path traversal in the Flask UI / file viewers
- Accidental leakage of `config.ini` secrets, API keys, or mesh credentials through the UI or logs exposed by the app

Out of scope / expected behaviour:

- Mesh traffic is radio/MQTT and **not confidential** by design of the network
- Public dashboard showing mesh-derived stats, NodeDB excerpts, BBS posts
- Issues that only affect misconfigured deployments (e.g. `webAdmin` exposed to the internet with a weak password)

## Hardening tips for operators

- Set a strong `[webAdmin]` password (or `HESSENBOT_WEB_PASSWORD`) and `secret_key` / `HESSENBOT_WEB_SECRET`
- Do not commit `config.ini`, credentials, or private keys
- Prefer binding the web UI behind a reverse proxy / VPN when exposing beyond LAN
- Keep Python dependencies and the host OS updated
- Fill in Impressum / contact fields if the portal is public
- Service-API (`/api/v1/*`): enable only when needed (Admin → **API**); generate the token there (shown once) or set `HESSENBOT_API_TOKEN`; never commit the plaintext token; treat the API like admin access (LAN/VPN / reverse proxy)
- Behind **Cloudflare Tunnel**: `[webAdmin] proxyMode = cloudflare` (default) with `trustCloudflareHeaders = True` uses `CF-Connecting-IP` only when the TCP peer is loopback (cloudflared). Behind another reverse proxy on the same host (nginx, Caddy, `tailscale serve`) set `proxyMode = forwarded` (right-most `X-Forwarded-For`); without any proxy `none`. With the wrong mode a visitor can choose the address that rate limits and the deny list see.
- Login failures go to `logs/web_auth.log` for fail2ban (`script/install/fail2ban-webadmin.sh`). The jail bans into `/var/lib/hessenbot-fail2ban/web_auth_deny.list` (root-owned, readable by the service user; Flask enforces) — **not** iptables against 127.0.0.1. After `update.sh`: `sudo fail2ban-client status hessenbot-webadmin`. Independent of fail2ban the login accepts 5 attempts per minute per address.
- Session cookie: `HttpOnly` + `SameSite=Lax`; `Secure` is set automatically on HTTPS requests (incl. behind Cloudflare). Plain `http://` on LAN/Tailscale keeps working. Sessions end after `[webAdmin] sessionHours` (default 12) without activity; logout and a password change end all sessions of the account.
- Code tree owned by root: only `data/`, `logs/` and `config.ini` belong to the service user. The ACP update button refuses to run when `update.sh` or the code below it is writable by the service user (fix: `sudo chown -R root:root /opt/Hessenbot && sudo bash /opt/Hessenbot/etc/set-permissions.sh <service user> /opt/Hessenbot`).
- Settings that make the bot run commands on the host (`[fileMon] allowXcmd`, `enable_runShellCmd`, `twoFactor_*`, `[sentry] cmdShellSentryAlerts` and its script paths) can only be changed in `config.ini`, not in the ACP. Admin commands over radio require a PKI-encrypted DM (`[bbs] adminRequirePki`).
- Public pages show only the channels listed in `[webAdmin] publicChannels` (default: the messages channel), no DM rows and positions rounded to about 100 m for visitors without login.
- After `update.sh` / `etc/set-permissions.sh`: `config.ini` and the ACP users DB are mode `600` (service user). `update.sh` hashes a plaintext `[webAdmin] password` in `config.ini` to a Werkzeug hash (`scrypt` / `pbkdf2` / `argon2`); `HESSENBOT_WEB_PASSWORD` is never rewritten and still overrides config. Extra ACP users in SQLite already store hashes only.
- ACP state-changing POSTs require a CSRF token (meta/`csrf.js` on admin pages). If an open tab fails after update, reload the page.

