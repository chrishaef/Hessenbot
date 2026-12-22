# Unit tests for orderly-shutdown reconnect suppression (onDisconnect / mark_interface_for_retry).
# Run: python -m pytest modules/test_interface_reconnect.py -q
from __future__ import annotations

import os
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


def _ensure_real_geopy() -> None:
    """test_location_args may stub geopy as a non-package before this module is collected."""
    geo = sys.modules.get("geopy")
    if geo is not None and not getattr(geo, "__path__", None):
        for key in list(sys.modules):
            if key == "geopy" or key.startswith("geopy."):
                del sys.modules[key]
    import geopy.distance  # noqa: F401


_ensure_real_geopy()
from modules import system as sysmod


class TestInterfaceReconnectShutdown(unittest.TestCase):
    def setUp(self) -> None:
        self._prev_shutting_down = sysmod.bot_shutting_down
        self._prev_retry = getattr(sysmod, "retry_int1", False)
        self._prev_enabled = getattr(sysmod, "interface1_enabled", False)
        self._prev_iface = getattr(sysmod, "interface1", None)
        sysmod.bot_shutting_down = False
        sysmod.interface1_enabled = True
        sysmod.retry_int1 = False

    def tearDown(self) -> None:
        sysmod.bot_shutting_down = self._prev_shutting_down
        sysmod.retry_int1 = self._prev_retry
        sysmod.interface1_enabled = self._prev_enabled
        sysmod.interface1 = self._prev_iface

    def test_mark_interface_for_retry_queues_while_running(self) -> None:
        with patch.object(sysmod.logger, "warning") as warn:
            sysmod.mark_interface_for_retry(1, "connection.lost")
        self.assertTrue(sysmod.retry_int1)
        warn.assert_called_once()
        self.assertIn("queued for reconnect", warn.call_args[0][0])
        self.assertIn("connection.lost", warn.call_args[0][0])

    def test_mark_interface_for_retry_noop_during_shutdown(self) -> None:
        sysmod.bot_shutting_down = True
        with patch.object(sysmod.logger, "warning") as warn:
            sysmod.mark_interface_for_retry(1, "connection.lost")
        self.assertFalse(sysmod.retry_int1)
        warn.assert_not_called()

    def test_on_disconnect_warns_and_queues_while_running(self) -> None:
        iface = MagicMock()
        sysmod.interface1 = iface
        with (
            patch.object(sysmod.logger, "warning") as warn,
            patch.object(sysmod.logger, "info") as info,
        ):
            sysmod.onDisconnect(iface)
        self.assertTrue(sysmod.retry_int1)
        self.assertEqual(warn.call_count, 2)
        messages = [c[0][0] for c in warn.call_args_list]
        self.assertTrue(any("Meshtastic connection lost" in m and "scheduling reconnect" in m for m in messages))
        self.assertTrue(any("queued for reconnect" in m and "connection.lost" in m for m in messages))
        info.assert_not_called()
        iface.close.assert_called_once()

    def test_on_disconnect_info_no_reconnect_during_shutdown(self) -> None:
        iface = MagicMock()
        sysmod.interface1 = iface
        sysmod.bot_shutting_down = True
        with (
            patch.object(sysmod.logger, "warning") as warn,
            patch.object(sysmod.logger, "info") as info,
        ):
            sysmod.onDisconnect(iface)
        self.assertFalse(sysmod.retry_int1)
        warn.assert_not_called()
        info.assert_called_once()
        self.assertIn("during shutdown", info.call_args[0][0])
        iface.close.assert_not_called()

    def test_exit_handler_sets_shutdown_flag_before_close(self) -> None:
        closed: list[str] = []

        def _close() -> None:
            closed.append("closed")
            self.assertTrue(sysmod.bot_shutting_down)
            # Simulate pubsub connection.lost from interface.close()
            sysmod.onDisconnect(sysmod.interface1)

        iface = types.SimpleNamespace(close=_close)
        sysmod.interface1 = iface
        sysmod.bot_shutting_down = False

        with (
            patch.object(sysmod, "multiple_interface", False),
            patch.object(sysmod, "saveAllData"),
            patch.object(sysmod.asyncLoop, "stop"),
            patch.object(sysmod.asyncLoop, "close"),
            patch.object(sysmod.logger, "warning") as warn,
            patch.object(sysmod.logger, "info") as info,
            patch("builtins.exit"),
        ):
            sysmod.exit_handler()

        self.assertTrue(sysmod.bot_shutting_down)
        self.assertEqual(closed, ["closed"])
        self.assertFalse(sysmod.retry_int1)
        warn.assert_not_called()
        info.assert_called()
        self.assertTrue(any("during shutdown" in c[0][0] for c in info.call_args_list))


if __name__ == "__main__":
    unittest.main()
