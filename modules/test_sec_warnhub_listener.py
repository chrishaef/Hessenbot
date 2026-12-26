#!/usr/bin/env python3
# Warnspeicher, Sicherheit: eigener Ingest-Listener mit TLS (Audit M25).
# Eine Verbindung, die nur geöffnet wird und schweigt, hält die Annahme anderer nicht mehr auf.
# Alles hier läuft auf Loopback.
# Run: python -m unittest modules.test_sec_warnhub_listener

from __future__ import annotations

import datetime
import ipaddress
import json
import os
import socket
import ssl
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from modules.warnhub import listener as listener_module
from modules.warnhub.config import HubConfig
from modules.warnhub.hub import WarnHub

HEALTH = "/api/v1/warnings/health"


def write_test_certificate(directory: str):
    """Selbst ausgestelltes Zertifikat für 127.0.0.1. None, wenn cryptography fehlt."""
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID
    except ImportError:
        return None
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "hessenbot-test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = os.path.join(directory, "cert.pem"), os.path.join(directory, "key.pem")
    with open(cert_path, "wb") as fh:
        fh.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(key_path, "wb") as fh:
        fh.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                   serialization.NoEncryption()))
    return cert_path, key_path


def closed_by_peer(sock: socket.socket, within: float) -> bool:
    """Hat die Gegenseite die Verbindung innerhalb der Frist geschlossen?"""
    sock.settimeout(within)
    try:
        return sock.recv(1) == b""
    except socket.timeout:
        return False
    except OSError:
        return True


class TlsListenerTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        paths = write_test_certificate(self._td.name)
        if paths is None:
            self.skipTest("cryptography nicht installiert")
        self.cert_path, key_path = paths
        self.hub = WarnHub(HubConfig(enabled=True, db_path=":memory:", port=0, tls_cert=self.cert_path,
                                     tls_key=key_path))
        self.addCleanup(self.hub.store.close)
        self.token = self.hub.ingest.add_gateway("gw-a")
        self.trusted = ssl.create_default_context(cafile=self.cert_path)

    def start(self):
        self.assertTrue(self.hub.listener.start())
        self.addCleanup(self.hub.listener.stop)
        self.port = self.hub.listener.port

    def connect(self) -> socket.socket:
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        # Später angemeldet heißt früher aufgeräumt: erst die Verbindungen schließen, dann den
        # Listener stoppen. Sonst hinge ein Rückfall in das alte Verhalten beim Aufräumen fest.
        self.addCleanup(sock.close)
        return sock

    def health(self, timeout=5.0):
        request = urllib.request.Request(f"https://127.0.0.1:{self.port}{HEALTH}",
                                         headers={"Authorization": f"Bearer {self.token}"})
        start = time.perf_counter()
        try:
            with urllib.request.urlopen(request, timeout=timeout, context=self.trusted) as response:
                result = (response.status, json.loads(response.read()))
        except (urllib.error.URLError, OSError) as error:
            result = (None, str(error))
        return result, time.perf_counter() - start

    def test_an_idle_connection_does_not_block_other_gateways(self):
        self.start()
        self.assertEqual(self.health()[0], (200, {"status": "ok", "api": "v1"}))
        for _ in range(3):
            self.connect()                                                  # öffnen und schweigen
        time.sleep(0.3)
        for _ in range(2):
            result, took = self.health()
            self.assertEqual(result[0], 200, result)
            self.assertLess(took, 3.0)

    def test_a_silent_connection_is_closed_after_the_handshake_timeout(self):
        with mock.patch.object(listener_module, "HANDSHAKE_TIMEOUT_S", 0.4):
            self.start()
            silent = self.connect()
            self.assertTrue(closed_by_peer(silent, 5.0))
        self.assertEqual(self.health()[0][0], 200)

    def test_a_connection_without_a_request_is_closed_after_the_read_timeout(self):
        with mock.patch.object(listener_module, "REQUEST_TIMEOUT_S", 0.4):
            self.start()
        secure = self.trusted.wrap_socket(self.connect(), server_hostname="127.0.0.1")   # Handshake, dann Stille
        self.addCleanup(secure.close)
        self.assertTrue(closed_by_peer(secure, 5.0))
        self.assertEqual(self.health()[0][0], 200)

    def test_plain_http_on_the_tls_port_is_dropped_without_harm(self):
        self.start()
        plain = self.connect()
        plain.sendall(b"GET " + HEALTH.encode() + b" HTTP/1.1\r\nHost: x\r\n\r\n")
        self.assertTrue(closed_by_peer(plain, 5.0))
        self.assertEqual(self.health()[0][0], 200)

    def test_connections_are_limited_and_slots_are_returned(self):
        with mock.patch.object(listener_module, "MAX_CONNECTIONS", 4), \
                mock.patch.object(listener_module, "HANDSHAKE_TIMEOUT_S", 1.0):
            self.start()
        held = [self.connect() for _ in range(4)]
        time.sleep(0.3)
        extra = self.connect()
        self.assertTrue(closed_by_peer(extra, 0.5))                         # über der Grenze: sofort geschlossen
        for sock in held:
            self.assertTrue(closed_by_peer(sock, 5.0))                      # Frist abgelaufen, Plätze wieder frei
        self.assertEqual(self.health()[0][0], 200)


class PlainListenerTests(unittest.TestCase):
    def test_an_idle_connection_on_the_plain_listener_is_closed_too(self):
        hub = WarnHub(HubConfig(enabled=True, db_path=":memory:", port=0))
        self.addCleanup(hub.store.close)
        token = hub.ingest.add_gateway("gw-a")
        with mock.patch.object(listener_module, "REQUEST_TIMEOUT_S", 0.4):
            self.assertTrue(hub.listener.start())
        self.addCleanup(hub.listener.stop)
        idle = socket.create_connection(("127.0.0.1", hub.listener.port), timeout=5)
        self.addCleanup(idle.close)
        request = urllib.request.Request(f"http://127.0.0.1:{hub.listener.port}{HEALTH}",
                                         headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(request, timeout=5) as response:
            self.assertEqual(response.status, 200)
        self.assertTrue(closed_by_peer(idle, 5.0))


if __name__ == "__main__":
    unittest.main()
