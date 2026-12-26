"""HTTP-Seite des Ingest: die vier Pfade der API v1.

Das Gateway baut die Verbindung auf, der Bot nimmt sie an. Es gibt zwei Wege,
beide mit denselben Pfaden und demselben Verhalten:

- über das Webportal (Standard): kein zweiter Port, siehe mount_on_portal(). Ohne HTTPS
  nimmt das Portal Meldungen nur von diesem Gerät und aus privaten Netzen an, außer
  der Betreiber erlaubt es ausdrücklich (allowInsecureHttp).
- über einen eigenen Listener (nur wenn [warnIngest] port gesetzt ist): eigener
  Port mit eigener Bind-Adresse und eigenem TLS, ohne Oberfläche. Über ein
  anderes Gerät ist er nur mit TLS erreichbar; ohne TLS bindet er ausschließlich
  an Loopback, außer der Betreiber erlaubt es ausdrücklich (allowInsecureHttp,
  für Docker-Bridge oder einen gesicherten Tunnel).
"""

from __future__ import annotations

import ipaddress
import logging
import ssl
import threading
import time
from typing import Optional

from .config import HubConfig
from .ingest import IngestService

logger = logging.getLogger("warnhub")

INGEST_PATH = "/api/v1/warnings/ingest"
STATUS_PATH = "/api/v1/warnings/receivers/status"
HEALTH_PATH = "/api/v1/warnings/health"
ACTIVE_PATH = "/api/v1/warnings/active"

# Namen der Routen; am Webportal sind die beiden POST-Routen vom CSRF-Schutz der
# Sitzungen ausgenommen (admin_web_auth.CSRF_EXEMPT_ENDPOINTS).
PORTAL_ENDPOINTS = ("warn_ingest", "warn_receiver_status", "warn_health", "warn_active")

# Eigener Listener: Fristen und Obergrenze je Verbindung. Wer nur eine Verbindung öffnet und
# schweigt, darf weder die Annahme anderer Verbindungen aufhalten noch beliebig viele Threads binden.
HANDSHAKE_TIMEOUT_S = 10.0      # TLS-Handshake
REQUEST_TIMEOUT_S = 15.0        # Lesen einer Anfrage (auch Leerlauf einer offenen Verbindung)
MAX_CONNECTIONS = 32            # gleichzeitig; weitere werden sofort geschlossen
# Von einer Anfrage, die schon an Token oder Limit scheitert, wird höchstens so viel Inhalt
# gelesen (und verworfen), damit die Antwort sauber ankommt.
UNREAD_DISCARD_BYTES = 65536


def is_loopback(host: str) -> bool:
    if host in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


# Netze, aus denen das Webportal den Ingest auch ohne HTTPS annimmt: dieses Gerät, private
# Netze (RFC 1918), Link-Local, Carrier-Grade NAT (z. B. Tailscale) und IPv6 ULA.
PRIVATE_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10",
    "::1/128", "fc00::/7", "fe80::/10",
))
# Kopfzeilen, an denen ein vorgeschalteter Proxy oder Tunnel zu erkennen ist
FORWARD_HEADERS = ("CF-Connecting-IP", "CF-Ray", "X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto",
                   "X-Real-IP", "Forwarded", "Via")
INSECURE_PORTAL_ERROR = ("plain HTTP is only accepted from this device or a private network: use HTTPS, "
                         "or set [warnIngest] allowInsecureHttp = True")


def is_private_peer(address: Optional[str]) -> bool:
    """Adresse dieses Geräts oder eines privaten Netzes?"""
    text = (address or "").strip().strip("[]").split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    return any(ip.version == net.version and ip in net for net in PRIVATE_NETWORKS)


def portal_transport_ok(request, is_https=None) -> bool:
    """Darf eine Anfrage am Webportal den Ingest nutzen, gemessen an ihrem Übertragungsweg?

    Über HTTPS immer. Ohne HTTPS nur, wenn die Gegenstelle der TCP-Verbindung dieses Gerät
    oder ein privates Netz ist: Sonst ginge der Token des Gateways im Klartext durchs Internet.
    Maßgeblich ist die Adresse der Verbindung, keine mitgeschickte Kopfzeile. Kommt die
    Verbindung von diesem Gerät und trägt Kopfzeilen eines Proxys, steht dahinter womöglich
    ein Absender aus dem Internet (Reverse-Proxy, Tunnel); dann zählt nur, ob der Proxy HTTPS meldet.
    """
    try:
        if is_https(request) if is_https is not None else request.is_secure:
            return True
    except Exception:
        pass
    peer = request.environ.get("REMOTE_ADDR") or ""
    if not is_private_peer(peer):
        return False
    if is_loopback(peer.strip("[]")) and any(request.headers.get(name) for name in FORWARD_HEADERS):
        return False
    return True


class Unavailable(Exception):
    """Der Ingest wird an dieser Stelle gerade nicht angeboten."""

    def __init__(self, status: int, error: str) -> None:
        super().__init__(error)
        self.status = status
        self.error = error


def register_routes(app, resolve, client_ip=None) -> None:
    """Die vier Pfade der API v1 an einer Flask-App anmelden.

    resolve() liefert (IngestService, active_provider) oder wirft Unavailable.
    client_ip() liefert die Adresse des Absenders (hinter einem Proxy die echte).
    Dieselbe Funktion bedient den eigenen Listener und das Webportal, damit beide
    Wege sich gleich verhalten.
    """
    from flask import jsonify, request
    from werkzeug.exceptions import HTTPException

    def _remote() -> str:
        try:
            return (client_ip() if client_ip else request.remote_addr) or ""
        except Exception:
            return request.remote_addr or ""

    def _token() -> Optional[str]:
        header = request.headers.get("Authorization", "")
        if header[:7].lower() == "bearer ":
            return header[7:].strip() or None
        return None

    def _body(limit: int) -> bytes:
        # Höchstens ein Byte über dem Limit lesen: reicht, um "zu groß" zu erkennen.
        request.environ["warnhub.body_read"] = True
        declared = request.content_length
        if declared is not None and declared > limit:
            # Rest verwerfen (begrenzt), damit die Antwort 413 beim Absender ankommt
            # und nicht als abgebrochene Verbindung endet.
            remaining = min(declared, 8 * limit)
            while remaining > 0:
                chunk = request.stream.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
            return b"x" * (limit + 1)
        return request.stream.read(limit + 1)

    def _reply(result):
        status, body, headers = result
        response = jsonify(body)
        response.status_code = status
        for key, value in headers.items():
            response.headers[key] = value
        response.headers["Cache-Control"] = "no-store"
        return response

    def _guarded(handler):
        def view():
            try:
                service, active_provider = resolve()
            except Unavailable as off:
                return _reply((off.status, {"error": off.error}, {}))
            try:
                return _reply(handler(service, active_provider))
            except HTTPException:
                raise
            except Exception as error:
                # 5xx: das Gateway wiederholt mit Backoff und verliert nichts.
                logger.exception("warnhub: Ingest-Fehler: %s", error)
                return _reply((503, {"error": "temporary failure"}, {"Retry-After": "5"}))
        return view

    def _answered_unread(result):
        # Abgelehnt, bevor der Inhalt gelesen wurde (Token, Limit, Kontingent): höchstens einen
        # kleinen Rest verwerfen, damit die Antwort beim Absender ankommt, und nicht mehr.
        if not request.environ.get("warnhub.body_read"):
            remaining = min(request.content_length or 0, UNREAD_DISCARD_BYTES)
            while remaining > 0:
                chunk = request.stream.read(min(16384, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
        return result

    def ingest(service, _active):
        # Der Inhalt wird erst gelesen, wenn Token und Limits geprüft sind.
        limit = service.config.max_request_bytes
        return _answered_unread(service.ingest(_token(), lambda: _body(limit), _remote()))

    def receiver_status(service, _active):
        limit = service.config.max_request_bytes
        return _answered_unread(service.receiver_status(_token(), lambda: _body(limit), _remote()))

    def health(service, _active):
        return service.health(_token(), _remote())

    def active(service, active_provider):
        status, body, headers = service.health(_token(), _remote())
        if status != 200:
            return status, body, headers
        try:
            page = max(1, int(request.args.get("page", "1")))
        except ValueError:
            page = 1
        items = active_provider(page) if active_provider else {"items": [], "page": page, "pages": 1}
        return 200, items, {}

    app.add_url_rule(INGEST_PATH, PORTAL_ENDPOINTS[0], _guarded(ingest), methods=["POST"])
    app.add_url_rule(STATUS_PATH, PORTAL_ENDPOINTS[1], _guarded(receiver_status), methods=["POST"])
    app.add_url_rule(HEALTH_PATH, PORTAL_ENDPOINTS[2], _guarded(health), methods=["GET"])
    app.add_url_rule(ACTIVE_PATH, PORTAL_ENDPOINTS[3], _guarded(active), methods=["GET"])


def mount_on_portal(app, client_ip=None, is_https=None) -> None:
    """Ingest über das Webportal anbieten (derselbe Port wie Portal und ACP).

    Die Pfade sind immer angemeldet. Ob sie etwas annehmen, entscheidet sich je
    Anfrage: Der Warnspeicher muss laufen und [warnIngest] enabled und portal
    müssen an sein. Sonst 404 – ein Gateway behält seine Ereignisse und versucht
    es weiter. Ohne HTTPS gibt es den Ingest nur für dieses Gerät und private
    Netze (portal_transport_ok); alles andere bekommt 403, bis der Betreiber
    allowInsecureHttp setzt.

    is_https(request): erkennt HTTPS auch hinter einem Proxy auf diesem Gerät;
    ohne Angabe die Funktion des Webportals (modules.web_security).
    """
    from flask import request

    if is_https is None:
        try:
            from modules.web_security import request_is_https as is_https
        except Exception:   # ohne das Webportal-Modul zählt nur eine echte TLS-Verbindung
            is_https = None
    refused = {"logged": 0.0}

    def resolve():
        from . import hub as hub_module

        hub = hub_module.get_hub()
        if hub is None or not hub.config.ingest_enabled or not hub.config.via_portal:
            raise Unavailable(404, "warning ingest is not enabled on this port")
        if not hub.config.allow_insecure_http and not portal_transport_ok(request, is_https):
            if time.monotonic() - refused["logged"] > 60.0:   # höchstens ein Eintrag je Minute
                refused["logged"] = time.monotonic()
                peer = request.environ.get("REMOTE_ADDR") or "Adresse unbekannt"
                logger.warning(
                    "warnhub: Ingest über das Webportal abgelehnt (%s): ohne HTTPS nur von diesem Gerät und aus "
                    "privaten Netzen. HTTPS einrichten oder [warnIngest] allowInsecureHttp = True setzen.",
                    f"{peer}, über einen Proxy ohne HTTPS" if is_private_peer(peer) else peer)
            raise Unavailable(403, INSECURE_PORTAL_ERROR)
        return hub.ingest, hub.active_page

    register_routes(app, resolve, client_ip=client_ip)


def create_app(service: IngestService, active_provider=None):
    """App des eigenen Listeners: nur die vier Pfade, keine Oberfläche."""
    from flask import Flask, Response

    app = Flask("warnhub_ingest")
    register_routes(app, lambda: (service, active_provider))

    @app.errorhandler(404)
    def not_found(_error):
        return Response('{"error":"not found"}', status=404, mimetype="application/json")

    @app.errorhandler(405)
    def not_allowed(_error):
        return Response('{"error":"method not allowed"}', status=405, mimetype="application/json")

    @app.errorhandler(Exception)
    def failed(error):
        from werkzeug.exceptions import HTTPException

        if isinstance(error, HTTPException) and error.code and error.code < 500:
            return Response('{"error":"bad request"}', status=error.code, mimetype="application/json")
        # 5xx: das Gateway wiederholt mit Backoff und verliert nichts.
        logger.exception("warnhub: Ingest-Fehler: %s", error)
        return Response('{"error":"temporary failure"}', status=503, mimetype="application/json",
                        headers={"Retry-After": "5"})

    return app


def make_ingest_server(host: str, port: int, app, context: Optional[ssl.SSLContext] = None):
    """Werkzeug-Server des eigenen Listeners, ein Thread je Verbindung.

    Der TLS-Handshake läuft je Verbindung in deren Thread und mit Frist. Werkzeug würde den
    lauschenden Socket verschlüsseln; der Handshake fände dann in accept() statt, und eine
    einzige stumme Verbindung hielte alle weiteren auf.
    """
    from werkzeug.serving import ThreadedWSGIServer, WSGIRequestHandler

    handshake_timeout = HANDSHAKE_TIMEOUT_S

    class Handler(WSGIRequestHandler):
        timeout = REQUEST_TIMEOUT_S     # socketserver setzt die Frist auf jede Verbindung

    class Server(ThreadedWSGIServer):
        daemon_threads = True

        def __init__(self) -> None:
            self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
            super().__init__(host, port, app, Handler)
            # Nur für das Schema der Anfragen (https); der lauschende Socket bleibt unverschlüsselt.
            self.ssl_context = context

        def process_request(self, request, client_address) -> None:
            if not self._slots.acquire(blocking=False):
                self.shutdown_request(request)
                return
            try:
                super().process_request(request, client_address)
            except BaseException:
                self._slots.release()
                raise

        def process_request_thread(self, request, client_address) -> None:
            try:
                if context is not None:
                    try:
                        request.settimeout(handshake_timeout)
                        request = context.wrap_socket(request, server_side=True)
                    except (OSError, ssl.SSLError):     # stumm, abgebrochen oder kein TLS: schließen
                        self.shutdown_request(request)
                        return
                super().process_request_thread(request, client_address)
            finally:
                self._slots.release()

    return Server()


class IngestListener:
    def __init__(self, service: IngestService, config: HubConfig, active_provider=None) -> None:
        self.service = service
        self.config = config
        self.active_provider = active_provider
        self._server = None
        self._thread: Optional[threading.Thread] = None
        self.error = ""

    @property
    def running(self) -> bool:
        return self._server is not None

    @property
    def url(self) -> str:
        scheme = "https" if self.config.tls else "http"
        return f"{scheme}://{self.config.host}:{self.port}"

    @property
    def port(self) -> int:
        return self._server.server_port if self._server is not None else self.config.port

    def start(self) -> bool:
        cfg = self.config
        if not cfg.tls and not is_loopback(cfg.host) and not cfg.allow_insecure_http:
            self.error = (
                f"Ingest-Listener nicht gestartet: {cfg.host} ist von anderen Geräten erreichbar, aber TLS ist "
                "nicht eingerichtet. tlsCert/tlsKey setzen oder allowInsecureHttp = True (nur Docker-Bridge oder "
                "gesicherter Tunnel)."
            )
            logger.error("warnhub: %s", self.error)
            return False
        context = None
        if cfg.tls:
            try:
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.minimum_version = ssl.TLSVersion.TLSv1_2
                context.load_cert_chain(cfg.tls_cert, cfg.tls_key)
            except (OSError, ssl.SSLError) as error:
                self.error = f"Ingest-Listener nicht gestartet: TLS-Zertifikat nicht ladbar ({error})"
                logger.error("warnhub: %s", self.error)
                return False
        try:
            self._server = make_ingest_server(cfg.host, cfg.port,
                                              create_app(self.service, self.active_provider), context)
        except OSError as error:
            self.error = f"Ingest-Listener nicht gestartet: {cfg.host}:{cfg.port} nicht verfügbar ({error})"
            logger.error("warnhub: %s", self.error)
            return False
        except SystemExit:
            # Werkzeug-Server: Bind-Fehler (z. B. EADDRNOTAVAIL) → strerror auf stderr, sys.exit(1).
            # Das darf den Bot nicht beenden; Mesh und Webportal laufen ohne Ingest weiter.
            self.error = (
                f"Ingest-Listener nicht gestartet: {cfg.host}:{cfg.port} nicht verfügbar "
                "(Adresse nicht lokal oder Port belegt)"
            )
            logger.error("warnhub: %s", self.error)
            return False
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True, name="warnhub_ingest")
        self._thread.start()
        logger.info("warnhub: Ingest lauscht auf %s", self.url)
        return True

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
