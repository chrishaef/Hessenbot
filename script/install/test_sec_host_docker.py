#!/usr/bin/env python3
"""Security regressions for the Docker build context and compose.yaml."""

from __future__ import annotations

import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class DockerBuildContextTests(unittest.TestCase):
    """M27: local secrets and runtime data must not be copied into an image layer."""

    def setUp(self):
        self.patterns = [
            line.strip()
            for line in _text(_ROOT / ".dockerignore").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]

    def test_secrets_and_runtime_data_are_excluded(self):
        for needed in (
            "config.ini",
            "config.ini.*",
            "data/",
            "logs/",
            ".git/",
            "venv/",
            "**/__pycache__/",
            "**/*.pkl",
            "**/*.db",
            ".claude/",
            "CLAUDE.md",
        ):
            self.assertIn(needed, self.patterns)

    def test_build_still_gets_what_the_dockerfile_copies(self):
        dockerfile = _text(_ROOT / "Dockerfile")
        self.assertIn("COPY requirements.txt", dockerfile)
        self.assertIn("COPY config.template", dockerfile)
        for must_stay in ("requirements.txt", "config.template", "etc/", "etc/data/", "script/", "modules/", "*"):
            self.assertNotIn(must_stay, self.patterns)
        # data/ is excluded, so the image creates the empty runtime directories itself
        self.assertRegex(dockerfile, r"mkdir -p /app/data /app/logs")

    def test_compose_keeps_ports_and_says_what_they_expose(self):
        compose = _text(_ROOT / "compose.yaml")
        for port in ("- 4403:4403", "- 443:443", "- 11434:11434"):
            self.assertIn(port, compose)
        self.assertIn("127.0.0.1:4403:4403", compose)
        self.assertIn("127.0.0.1:11434:11434", compose)


if __name__ == "__main__":
    unittest.main()
