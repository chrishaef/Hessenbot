"""
Hessenbot Cluster — read the radio's packet trace.

meshtasticd (the Linux-native Meshtastic firmware on a Raspberry Pi with a
LoRa HAT) can write every packet it receives to a file, one JSON object per
line, still encrypted:

    Logging:
      TraceFile: /var/log/meshtasticd/packets.json

    {"id":330487394,"from":2345,"to":168496141,"channel":0,"want_ack":true,
     "rssi":-97,"snr":6.25,"size":22,"bytes":"40df24ab…", …}

That includes packets for other nodes, which the radio never passes to a
connected client. A cluster slave follows the file and hands those packets
to cluster.handle_raw_packet(), which reads DMs addressed to the master
while the slave is in standalone-active mode. Nothing leaves the Pi: this
works without MQTT broker and without internet, and the radio's own MQTT
connection stays as it is.

The file also receives a second line for every packet the radio could
decode itself (no "bytes" field); those lines are skipped.
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Callable, Dict, Optional

from modules.log import logger

PacketHandler = Callable[[int, int, int, bytes, int], Any]

# Lines are a few hundred bytes; anything far longer is not a packet line.
_MAX_LINE = 8192


class TraceFollower:
    """Follows a growing file like ``tail -F``: survives truncation
    (logrotate copytruncate) and replacement (rename + new file).
    """

    def __init__(self, path: str, handler: PacketHandler) -> None:
        self.path = path
        self.handler = handler
        self.stats: Dict[str, Any] = {
            "open": False, "lines": 0, "packets": 0, "last_packet_ts": None, "error": "",
        }
        self._fh: Optional[Any] = None
        self._inode: Optional[int] = None
        self._buffer = b""
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()

    # -- file handling --------------------------------------------------------
    def _open(self, from_start: bool) -> bool:
        try:
            fh = open(self.path, "rb")
            if not from_start:
                fh.seek(0, os.SEEK_END)   # history is not replayed
            self._fh, self._inode, self._buffer = fh, os.fstat(fh.fileno()).st_ino, b""
            self.stats["open"], self.stats["error"] = True, ""
            return True
        except OSError as e:
            self._close()
            self.stats["error"] = f"{type(e).__name__}: {e.strerror or e}"
            return False

    def _close(self) -> None:
        if self._fh is not None:
            try:
                self._fh.close()
            except OSError:
                pass
        self._fh, self._inode = None, None
        self.stats["open"] = False

    def _check_rotation(self) -> None:
        """Reopen when the file was replaced, rewind when it was truncated."""
        try:
            st = os.stat(self.path)
        except OSError:
            return   # gone for a moment during rotation; keep the open handle
        if self._inode is not None and st.st_ino != self._inode:
            self._close()
            self._open(from_start=True)
        elif self._fh is not None and st.st_size < self._fh.tell():
            self._fh.seek(0)
            self._buffer = b""

    # -- reading --------------------------------------------------------------
    def read_new(self) -> int:
        """Process what was appended since the last call. Returns packets handed on."""
        if self._fh is None:
            if not self._open(from_start=False):
                return 0
        else:
            self._check_rotation()
        if self._fh is None:
            return 0
        handed = 0
        try:
            chunk = self._fh.read()
        except OSError as e:
            self.stats["error"] = f"{type(e).__name__}: {e.strerror or e}"
            self._close()
            return 0
        if not chunk:
            return 0
        lines = (self._buffer + chunk).split(b"\n")
        self._buffer = lines.pop()            # incomplete last line waits for its end
        if len(self._buffer) > _MAX_LINE:
            self._buffer = b""
        for line in lines:
            self.stats["lines"] += 1
            if self._handle_line(line):
                handed += 1
        return handed

    def _handle_line(self, line: bytes) -> bool:
        line = line.strip()
        if not line.startswith(b"{") or b'"bytes"' not in line or len(line) > _MAX_LINE:
            return False
        try:
            obj = json.loads(line)
            payload = bytes.fromhex(obj["bytes"])
            from_node, to_node = int(obj["from"]), int(obj["to"])
            packet_id, channel = int(obj["id"]), int(obj.get("channel", 0))
        except (ValueError, KeyError, TypeError):
            return False
        if not payload:
            return False
        self.stats["packets"] += 1
        self.stats["last_packet_ts"] = time.time()
        try:
            self.handler(from_node, to_node, packet_id, payload, channel)
        except Exception as e:
            logger.debug(f"ClusterTrace: handler failed: {e}")
        return True

    # -- thread ---------------------------------------------------------------
    def start(self, interval: float = 0.5) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, args=(interval,), daemon=True, name="cluster-radio-trace"
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self, interval: float) -> None:
        announced = False
        while not self._stop.is_set():
            self.read_new()
            if self.stats["open"] and not announced:
                logger.info(f"ClusterTrace: following radio trace {self.path}")
                announced = True
            # A missing file is retried slowly, a present one read promptly
            self._stop.wait(interval if self.stats["open"] else 5.0)
        self._close()


_follower: Optional[TraceFollower] = None


def start(path: str, handler: PacketHandler) -> Optional[TraceFollower]:
    """Follow ``path`` in a background thread (once)."""
    global _follower
    if not path:
        return None
    if _follower is None:
        _follower = TraceFollower(path, handler)
        _follower.start()
    return _follower


def status() -> Dict[str, Any]:
    """State for the cluster page: configured, open, when the last packet came."""
    if _follower is None:
        return {"configured": False, "open": False}
    return dict(_follower.stats, configured=True, path=_follower.path)
