#!/usr/bin/env python3
"""Migrate [webAdmin] password in config.ini from plaintext to a Werkzeug hash.

Intended for update.sh (not login). Idempotent, never aborts the caller on failure:
returns a status and leaves plaintext untouched if verification fails.

Env HESSENBOT_WEB_PASSWORD is never modified (still takes precedence at runtime).
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from typing import Callable, List, Optional, Tuple

from modules.paths import repo_root

_SECTION_RE = re.compile(r"^\s*\[(?P<name>[^\]]+)\]\s*$")
_KEY_RE = re.compile(
    r"^(?P<indent>\s*)(?P<key>[^\s#;=\[][^=]*?)(?P<sep>\s*[=:]\s*)"
    r"(?P<value>.*?)(?P<nl>\r?\n?)$"
)

SECTION = "webAdmin"
KEY = "password"

# Stdlib-only prefix check (mirrors admin_web_auth); avoids importing Flask/werkzeug
# just to skip empty/already-hashed passwords under system python3.
_HASH_PREFIXES = ("pbkdf2:", "scrypt:", "argon2:")


def is_password_hash(value: str) -> bool:
    """True if value looks like a Werkzeug password hash (not plaintext)."""
    v = (value or "").strip()
    return bool(v) and v.startswith(_HASH_PREFIXES)


def _load_werkzeug_hashing() -> Tuple[
    Optional[Callable[[str], str]],
    Optional[Callable[[str, str], bool]],
    Optional[str],
]:
    """Lazy-import werkzeug. Returns (generate_password_hash, check_password_hash, err)."""
    try:
        from werkzeug.security import check_password_hash, generate_password_hash
    except ImportError as exc:
        return (
            None,
            None,
            "werkzeug not installed — run via venv "
            "(./venv/bin/python -m modules.bootstrap_pw_migrate); "
            f"ImportError: {exc}",
        )
    return generate_password_hash, check_password_hash, None


def get_ini_value(text: str, section: str, key: str) -> Optional[str]:
    current = None
    for line in text.splitlines(keepends=True):
        m = _SECTION_RE.match(line)
        if m:
            current = m.group("name").strip().lower()
            continue
        if current != section.lower():
            continue
        km = _KEY_RE.match(line)
        if km and km.group("key").strip().lower() == key.lower():
            return km.group("value").strip()
    return None


def set_ini_value(text: str, section: str, key: str, value: str) -> Tuple[str, bool]:
    """Rewrite an existing key in place (comment-preserving). Returns (text, changed)."""
    lines = text.splitlines(keepends=True)
    nl = "\n"
    for line in lines:
        if line.endswith("\r\n"):
            nl = "\r\n"
            break
        if line.endswith("\n"):
            nl = "\n"
            break

    current = None
    key_idx = None
    for i, line in enumerate(lines):
        m = _SECTION_RE.match(line)
        if m:
            current = m.group("name").strip().lower()
            continue
        if current != section.lower():
            continue
        km = _KEY_RE.match(line)
        if km and km.group("key").strip().lower() == key.lower():
            key_idx = i
            break

    if key_idx is None:
        return text, False

    km = _KEY_RE.match(lines[key_idx])
    assert km is not None
    if km.group("value").strip() == value:
        return text, False
    lines[key_idx] = (
        f"{km.group('indent')}{km.group('key')}{km.group('sep')}{value}"
        f"{km.group('nl') or nl}"
    )
    return "".join(lines), True


def atomic_write(path: str, content: str, *, mode: int = 0o600) -> None:
    directory = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".hb-pw-migrate.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
        try:
            os.chmod(path, mode)
        except OSError:
            pass
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _scrub_password_in_file(path: str, *, hashed: str, plaintext: str) -> bool:
    """Replace plaintext password with hash in a sibling INI if present. Returns True if changed."""
    if not os.path.isfile(path):
        return False
    try:
        with open(path, "r", encoding="utf-8", newline="") as fh:
            text = fh.read()
    except OSError:
        return False
    current = get_ini_value(text, SECTION, KEY)
    if current is None:
        return False
    if is_password_hash(current):
        return False
    if plaintext and current != plaintext:
        # Unrelated value — only scrub exact plaintext match.
        return False
    new_text, changed = set_ini_value(text, SECTION, KEY, hashed)
    if not changed:
        return False
    try:
        st_mode = os.stat(path).st_mode & 0o7777
        atomic_write(path, new_text, mode=st_mode if st_mode else 0o600)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return True
    except OSError:
        return False


def migrate_config_password(
    config_path: str,
    *,
    also_scrub: Optional[List[str]] = None,
) -> Tuple[str, str]:
    """Migrate plaintext [webAdmin] password → Werkzeug hash.

    Returns (status, message) with status in:
      skipped | migrated | error
    Never raises into the caller for expected failure modes.
    """
    try:
        if not os.path.isfile(config_path):
            return "skipped", f"config missing: {config_path}"
        with open(config_path, "r", encoding="utf-8", newline="") as fh:
            text = fh.read()
        if not text.strip():
            return "skipped", "config empty"

        current = get_ini_value(text, SECTION, KEY)
        if current is None:
            return "skipped", "no [webAdmin] password key"
        if not current:
            return "skipped", "password empty"
        if is_password_hash(current):
            return "skipped", "password already hashed"

        # Hashing needs werkzeug (venv). Skip paths above are stdlib-only.
        generate_password_hash, check_password_hash, dep_err = _load_werkzeug_hashing()
        if dep_err or generate_password_hash is None or check_password_hash is None:
            return "error", dep_err or "werkzeug unavailable"

        plaintext = current
        hashed = generate_password_hash(plaintext)
        if not check_password_hash(hashed, plaintext):
            return "error", "generated hash failed self-check; left plaintext"

        # Plaintext backup only for the rewrite window (mode 600).
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        bak_path = f"{config_path}.bak.pw-migrate.{ts}"
        try:
            shutil.copy2(config_path, bak_path)
            os.chmod(bak_path, 0o600)
        except OSError as exc:
            return "error", f"backup failed ({exc}); left plaintext"

        new_text, changed = set_ini_value(text, SECTION, KEY, hashed)
        if not changed:
            try:
                os.unlink(bak_path)
            except OSError:
                pass
            return "skipped", "password line unchanged"

        try:
            atomic_write(config_path, new_text, mode=0o600)
        except OSError as exc:
            # Restore from plaintext backup if write failed mid-flight.
            try:
                shutil.copy2(bak_path, config_path)
            except OSError:
                pass
            return "error", f"atomic write failed ({exc}); restored plaintext if possible"

        # Verify on-disk value accepts the original password.
        try:
            with open(config_path, "r", encoding="utf-8", newline="") as fh:
                written = fh.read()
            stored = get_ini_value(written, SECTION, KEY) or ""
            if not is_password_hash(stored) or not check_password_hash(stored, plaintext):
                shutil.copy2(bak_path, config_path)
                try:
                    os.chmod(config_path, 0o600)
                except OSError:
                    pass
                return "error", "post-write verify failed; restored plaintext from backup"
        except Exception as exc:
            try:
                shutil.copy2(bak_path, config_path)
            except OSError:
                pass
            return "error", f"verify error ({exc}); restored plaintext if possible"

        # Plaintext backup would defeat the migration — remove it after success.
        # (A hashed config.ini is enough; rollback = re-set password or restore git.)
        try:
            os.unlink(bak_path)
        except OSError:
            pass

        for scrub_path in also_scrub or []:
            _scrub_password_in_file(scrub_path, hashed=hashed, plaintext=plaintext)

        return "migrated", "hashed [webAdmin] password; plaintext backup removed after verify"
    except Exception as exc:
        return "error", f"unexpected: {exc}"


def migrate_repo(root: Optional[str] = None) -> Tuple[str, str]:
    base = root or repo_root()
    cfg = os.path.join(base, "config.ini")
    scrub = [
        os.path.join(base, "config_new.ini"),
    ]
    # Older merge/update backups: scrub exact plaintext if still present.
    try:
        for name in os.listdir(base):
            if name.startswith("config.ini.bak"):
                scrub.append(os.path.join(base, name))
    except OSError:
        pass
    return migrate_config_password(cfg, also_scrub=scrub)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--repo",
        default="",
        help="Repository root (default: detect from package layout)",
    )
    ap.add_argument(
        "--config",
        default="",
        help="Explicit config.ini path (skips repo-wide scrub list except config_new.ini beside it)",
    )
    args = ap.parse_args(argv)

    if args.config:
        cfg = os.path.abspath(args.config)
        sibling = os.path.join(os.path.dirname(cfg), "config_new.ini")
        status, msg = migrate_config_password(cfg, also_scrub=[sibling])
    else:
        root = args.repo.strip() or None
        status, msg = migrate_repo(root)

    # Never print secrets — status message is safe.
    print(f"bootstrap_pw_migrate: {status}: {msg}")
    # Always exit 0 so update.sh is not aborted; status is informational.
    return 0


if __name__ == "__main__":
    sys.exit(main())
