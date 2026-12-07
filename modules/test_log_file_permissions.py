# File log attach must not crash the bot when the path is not writable.
# Run: python3 -m unittest modules.test_log_file_permissions -q
from __future__ import annotations

import logging
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from modules import log as log_mod


class LogFilePermissionTests(unittest.TestCase):
    def test_attach_rotating_file_survives_permission_error(self):
        target = logging.getLogger("MeshBot Test Logger Permissions")
        target.handlers.clear()
        target.propagate = False
        with tempfile.TemporaryDirectory() as td:
            blocked = os.path.join(td, "meshbot.log")

            def _boom(*_a, **_k):
                raise PermissionError(13, "Permission denied", blocked)

            with mock.patch.object(log_mod, "TimedRotatingFileHandler", side_effect=_boom):
                with mock.patch.object(log_mod, "path_in_repo", return_value=blocked):
                    log_mod._attach_rotating_file(
                        target,
                        "logs/meshbot.log",
                        level=logging.INFO,
                        formatter=logging.Formatter("%(message)s"),
                        label="meshbot.log",
                    )
        self.assertEqual(target.handlers, [])


if __name__ == "__main__":
    unittest.main()
