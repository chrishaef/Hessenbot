#!/usr/bin/env python3
# Regression: Admin BBS templates must not leak raw url_for(...) into HTML.
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

_REPO_ROOT = Path(__file__).resolve().parents[1]
_FSTRING_OPEN = re.compile(r'f("""|\'\'\')')
_URL_FOR_BRACES = re.compile(r"\{+\s*url_for\s*\(")


def _fstring_blocks(text: str):
    """Yield (lineno_1based, block_text) for triple-quoted f-strings."""
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = _FSTRING_OPEN.search(lines[i])
        if not m:
            i += 1
            continue
        quote = m.group(1)
        start_i = i
        after = lines[i][m.end() :]
        if quote in after:
            block = after[: after.index(quote)]
            end_i = i
        else:
            parts = [after]
            j = i + 1
            while j < len(lines):
                if quote in lines[j]:
                    parts.append(lines[j][: lines[j].index(quote)])
                    break
                parts.append(lines[j])
                j += 1
            else:
                j = len(lines) - 1
            block = "\n".join(parts)
            end_i = j
        yield start_i + 1, block
        i = end_i + 1


def _under_escaped_url_for_in_fstrings(path: Path) -> list[str]:
    """{{ url_for(...) }} inside an f-string collapses to a literal — report those."""
    text = path.read_text(encoding="utf-8")
    hits: list[str] = []
    for start_line, block in _fstring_blocks(text):
        for m in _URL_FOR_BRACES.finditer(block):
            braces = 0
            k = m.start()
            while k < len(block) and block[k] == "{":
                braces += 1
                k += 1
            if braces == 2:
                lineno = start_line + block[: m.start()].count("\n")
                snippet = block[m.start() : m.start() + 48].replace("\n", " ")
                hits.append(f"{path.relative_to(_REPO_ROOT)}:{lineno}: {snippet}")
    return hits


class AdminBbsTemplateSourceScanTests(unittest.TestCase):
    def test_no_under_escaped_url_for_in_fstrings(self):
        hits: list[str] = []
        for path in sorted((_REPO_ROOT / "modules").glob("*.py")):
            hits.extend(_under_escaped_url_for_in_fstrings(path))
        self.assertEqual(
            hits,
            [],
            "f-strings must use {url_for(...)} or {{{{ url_for(...) }}}}, not {{ url_for(...) }}:\n"
            + "\n".join(hits),
        )


class AdminBbsReadTemplateTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._cwd = os.getcwd()
        os.chdir(self._tmpdir.name)
        os.makedirs("data", exist_ok=True)
        os.makedirs("logs", exist_ok=True)
        shutil.copy(str(_REPO_ROOT / "config.template"), "config.ini")

        from modules.admin_web import create_app
        import modules.bbstools as bbs

        self.bbs = bbs
        self.bbs.bbs_messages = [
            [1, "Hallo", "Body text", 0, "2026-12-10 12:00:00", 0, 0],
        ]

        self.app = create_app(
            alert_path="alert.txt",
            news_path="news.txt",
            log_dir="logs",
            admin_username="admin",
            admin_password="demopass99",
            secret_key="test-secret-key-bbs-read",
            users_db_path="data/web_users.db",
        )
        self.app.config["TESTING"] = True
        self.app.config["WTF_CSRF_ENABLED"] = False
        self.client = self.app.test_client()

    def tearDown(self):
        os.chdir(self._cwd)
        self._tmpdir.cleanup()

    def _login(self):
        return self.client.post(
            "/admin",
            data={"username": "admin", "password": "demopass99"},
            follow_redirects=True,
        )

    def test_bbs_posts_requires_login(self):
        r = self.client.get("/bbs/posts", follow_redirects=False)
        self.assertEqual(r.status_code, 302)
        loc = r.headers.get("Location") or ""
        self.assertIn("/admin", loc)
        self.assertIn("next=", loc)
        self.assertIn("bbs", loc)
        self.assertIn("posts", loc)

    def test_bbs_posts_ok_when_logged_in(self):
        self._login()
        r = self.client.get("/bbs/posts")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn("Löschen", html)

    def test_bbs_read_back_link_resolves(self):
        self._login()
        r = self.client.get("/bbs/read/1")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertNotIn("url_for(", html)
        self.assertNotIn("%7B%20url_for", html)
        self.assertIn('href="/bbs/posts"', html)
        self.assertIn("Zurück", html)
        self.assertIn("Hessenbot", html)
        self.assertNotIn("Meshhessen Web-Admin", html)


class WebAdminSenderLabelTests(unittest.TestCase):
    def test_bbs_party_display_label_is_short(self):
        from modules.locale_de import BBS_WEB_ADMIN_SENDER, BBS_WEB_ADMIN_SENDER_LEGACY, BOT_NAME
        from modules.bbstools import bbs_party_display_label

        self.assertEqual(BBS_WEB_ADMIN_SENDER, BOT_NAME)
        self.assertEqual(BBS_WEB_ADMIN_SENDER, "Hessenbot")
        self.assertIn("Web-Admin", BBS_WEB_ADMIN_SENDER_LEGACY)
        self.assertEqual(bbs_party_display_label(0), "Hessenbot")
        self.assertNotEqual(bbs_party_display_label(0), BBS_WEB_ADMIN_SENDER_LEGACY)

    def test_mesh_peer_label_accepts_legacy_web_admin(self):
        from modules.admin_mesh_chat import peer_label, _is_web_admin_send

        self.assertEqual(
            peer_label(
                {"dir": "out", "kind": "channel", "source": "web", "short": "Hessenbot"}
            ),
            "Hessenbot",
        )
        self.assertEqual(
            peer_label(
                {
                    "dir": "out",
                    "kind": "channel",
                    "short": "Web-Admin",
                    "long": "Hessenbot Web-Admin",
                }
            ),
            "Hessenbot",
        )
        self.assertTrue(_is_web_admin_send({"source": "web", "kind": "channel"}))
        self.assertTrue(
            _is_web_admin_send({"kind": "channel", "short": "Web-Admin"})
        )
        self.assertFalse(
            _is_web_admin_send({"kind": "channel", "short": "Hessenbot", "source": "bot"})
        )


if __name__ == "__main__":
    unittest.main()
