"""Eigener HTTP(S)-Listener für den Ingest, getrennt vom Webportal.

Das Gateway baut die Verbindung auf, der Bot nimmt sie an. Der Listener hat nur
die vier Pfade der API v1 und keine Oberfläche. Über ein anderes Gerät ist er
nur mit TLS erreichbar; ohne TLS bindet er ausschließlich an Loopback, außer
der Betreiber erlaubt es ausdrücklich (allowInsecureHttp, für Docker-Bridge oder
einen gesicherten Tunnel).
"""

from __future__ import annotations

import ipaddress
import logging
import ssl
import threading
from typing import Optional

from .config import HubConfig
from .ingest import IngestService

logger = logging.getLogger("warnhub")

INGEST_PATH = "/api/v1/warnings/ingest"
STATUS_PATH = "/api/v1/warnings/receivers/status"
HEALTH_PATH = "/api/v1/warnings/health"
ACTIVE_PATH = "/api/v1/warnings/active"


def is_loopback(host: str) -> bool:
    if host in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def create_app(service: IngestService, active_provider=None):
    from flask import Flask, Response, jsonify, request

    app = Flask("warnhub_ingest")
    limit = service.config.max_request_bytes

    def _token() -> Optional[str]:
        header = request.headers.get("Authorization", "")
        if header[:7].lower() == "bearer ":
            return header[7:].strip() or None
        return None

    def _body() -> bytes:
        # Höchstens ein Byte über dem Limit lesen: reicht, um "zu groß" zu erkennen.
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

    @app.post(INGEST_PATH)
    def ingest():
        return _reply(service.ingest(_token(), _body(), request.remote_addr or ""))

    @app.post(STATUS_PATH)
    def receiver_status():
        return _reply(service.receiver_status(_token(), _body(), request.remote_addr or ""))

    @app.get(HEALTH_PATH)
    def health():
        return _reply(service.health(_token(), request.remote_addr or ""))

    @app.get(ACTIVE_PATH)
    def active():
        status, body, headers = service.health(_token(), request.remote_addr or "")
        if status != 200:
            return _reply((status, body, headers))
        try:
            page = max(1, int(request.args.get("page", "1")))
        except ValueError:
            page = 1
        items = active_provider(page) if active_provider else {"items": [], "page": page, "pages": 1}
        return _reply((200, items, {}))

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


class IngestListener:
    def __init__(self, service: IngestService, config: HubConfig, active_provider=None) -> None:
        self.service = service
        self.config = config
        self.active_provider = active_provider
        self._server = None
        self._thread: Optional[threading.Thread] = None
        self.error = ""

    @property
    def url(self) -> str:
        scheme = "https" if self.config.tls else "http"
        return f"{scheme}://{self.config.host}:{self.port}"

    @property
    def port(self) -> int:
        return self._server.server_port if self._server is not None else self.config.port

    def start(self) -> bool:
        from werkzeug.serving import make_server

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
            self._server = make_server(cfg.host, cfg.port, create_app(self.service, self.active_provider),
                                       threaded=True, ssl_context=context)
        except OSError as error:
            self.error = f"Ingest-Listener nicht gestartet: {cfg.host}:{cfg.port} nicht verfügbar ({error})"
            logger.error("warnhub: %s", self.error)
            return False
        except SystemExit:
            # Werkzeug make_server: Bind-Fehler (z. B. EADDRNOTAVAIL) → strerror auf stderr, sys.exit(1).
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
