#!/usr/bin/env python3
"""Prune and harden config.ini backup files in the repository root.

Keeps the newest KEEP backups per kind, sets mode 600 (owner like config.ini).
Never touches the live config.ini, users.db, or anything under data/.

Intended for update.sh / installer / configMerge. Idempotent; never raises to
the caller (main always exits 0).
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from modules.paths import repo_root

# Ops constant: fixed retention (no config key — avoids keep=0 wiping backups).
KEEP = 2

# Trailing UTC-style stamp used by configMerge and the installer (YYYYmmdd-HHMMSS).
_STAMP_RE = re.compile(r"(\d{8}-\d{6})$")

# Rotating backup kinds (basename must match exactly one kind).
_KIND_PATTERNS: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    # configMerge timestamped: config.ini.bak.20241211-153045 (also leftover .bak.pw-migrate.*)
    ("config.ini.bak.*", re.compile(r"^config\.ini\.bak\..+$")),
    # Installer backup_file on config.ini: config.ini.hessenbot-20241211-153045
    ("config.ini.hessenbot-*", re.compile(r"^config\.ini\.hessenbot-.+$")),
    # Legacy / gitignored short name variants: config.bak or config.bak.<anything>
    ("config.bak*", re.compile(r"^config\.bak(?:\..+)?$")),
)

# Singletons: harden only (overwritten each merge/update; do not accumulate).
_HARDEN_ONLY_NAMES = frozenset(
    {
        "config.ini.bak",
        "config_new.ini",
        "ini_merge_log.txt",
    }
)

_PROTECTED_BASENAMES = frozenset(
    {
        "config.ini",
        "config.template",
        "users.db",
        "web_admin_users.db",
        "web_users.db",
        "mesh_store.db",
    }
)


def harden_secret_file(path: str, *, ref_path: Optional[str] = None) -> None:
    """Set mode 600; copy owner/group from ref_path (typically config.ini) when possible."""
    if not path or not os.path.isfile(path) or os.path.islink(path):
        return
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    if not ref_path or not os.path.isfile(ref_path):
        return
    try:
        st = os.stat(ref_path)
        os.chown(path, st.st_uid, st.st_gid)
    except (OSError, AttributeError):
        # Non-root / non-Unix: mode 600 is enough.
        pass


def _realpath_under_root(path: str, root: str) -> Optional[str]:
    try:
        real = os.path.realpath(path)
        root_real = os.path.realpath(root)
    except OSError:
        return None
    if real == root_real:
        return None
    prefix = root_real + os.sep
    if not real.startswith(prefix):
        return None
    return real


def _is_under_data(real_path: str, root: str) -> bool:
    try:
        data_root = os.path.realpath(os.path.join(root, "data"))
    except OSError:
        return False
    if real_path == data_root:
        return True
    return real_path.startswith(data_root + os.sep)


def is_safe_backup_candidate(path: str, root: str) -> bool:
    """True only for a regular file directly in root matching a known backup basename."""
    if not path:
        return False
    # Symlinks are never deleted or chmod'd via this helper.
    if os.path.islink(path):
        return False
    real = _realpath_under_root(path, root)
    if real is None:
        return False
    if _is_under_data(real, root):
        return False
    try:
        if os.path.dirname(real) != os.path.realpath(root):
            return False
    except OSError:
        return False
    if not os.path.isfile(real):
        return False
    base = os.path.basename(real)
    if base in _PROTECTED_BASENAMES or base.endswith(".db"):
        return False
    if base in _HARDEN_ONLY_NAMES:
        return True
    return any(pat.match(base) for _kind, pat in _KIND_PATTERNS)


def classify_backup(basename: str) -> Optional[str]:
    """Return kind id for a rotating backup, or None for harden-only / unknown."""
    for kind, pat in _KIND_PATTERNS:
        if pat.match(basename):
            return kind
    return None


def _mtime(path: str) -> float:
    try:
        return float(os.path.getmtime(path))
    except OSError:
        return 0.0


def order_newest_first(paths: Sequence[str]) -> List[str]:
    """Sort backups newest-first: name stamp when all have one, else mtime."""
    stamped: List[Tuple[str, str]] = []
    for p in paths:
        m = _STAMP_RE.search(os.path.basename(p))
        if not m:
            stamped = []
            break
        stamped.append((m.group(1), p))
    if stamped and len(stamped) == len(paths):
        stamped.sort(key=lambda t: t[0], reverse=True)
        return [p for _s, p in stamped]
    return sorted(
        paths,
        key=lambda p: (_mtime(p), os.path.basename(p)),
        reverse=True,
    )


def list_repo_backup_files(root: str) -> Dict[str, List[str]]:
    """Map kind → absolute paths for rotating backups present in root."""
    out: Dict[str, List[str]] = {kind: [] for kind, _ in _KIND_PATTERNS}
    try:
        names = os.listdir(root)
    except OSError:
        return out
    for name in names:
        kind = classify_backup(name)
        if kind is None:
            continue
        path = os.path.join(root, name)
        if not is_safe_backup_candidate(path, root):
            continue
        out[kind].append(os.path.realpath(path))
    return out


def prune_kind(
    paths: Sequence[str],
    *,
    keep: int = KEEP,
    root: str,
    delete: Optional[Callable[[str], None]] = None,
) -> Tuple[List[str], List[str]]:
    """Keep newest ``keep`` paths; delete the rest. Returns (kept, deleted)."""
    if keep < 0:
        keep = 0
    ordered = order_newest_first(list(paths))
    kept = ordered[:keep]
    doomed = ordered[keep:]
    deleted: List[str] = []
    remover = delete or os.remove
    for path in doomed:
        if not is_safe_backup_candidate(path, root):
            continue
        try:
            remover(path)
            deleted.append(path)
        except OSError:
            continue
    return kept, deleted


def harden_known_files(root: str, *, ref_path: Optional[str] = None) -> List[str]:
    """chmod/chown known backup + work files; returns paths touched."""
    ref = ref_path or os.path.join(root, "config.ini")
    ref_ok = os.path.isfile(ref) and not os.path.islink(ref)
    touched: List[str] = []
    candidates = set(_HARDEN_ONLY_NAMES)
    for paths in list_repo_backup_files(root).values():
        for p in paths:
            candidates.add(os.path.basename(p))
    for name in sorted(candidates):
        path = os.path.join(root, name)
        if not os.path.isfile(path) or os.path.islink(path):
            continue
        if not is_safe_backup_candidate(path, root):
            continue
        harden_secret_file(path, ref_path=ref if ref_ok else None)
        touched.append(path)
    return touched


def prune_repo_config_backups(
    root: Optional[str] = None,
    *,
    keep: int = KEEP,
) -> Dict[str, object]:
    """Prune rotating backups and harden survivors + work files under ``root``.

    Never raises. Returns a small summary dict (safe for logging; no file contents).
    """
    base = os.path.abspath(root or repo_root())
    summary: Dict[str, object] = {
        "root": base,
        "keep": keep,
        "deleted": [],
        "kept": {},
        "hardened": [],
        "errors": [],
    }
    try:
        by_kind = list_repo_backup_files(base)
        deleted_all: List[str] = []
        kept_map: Dict[str, List[str]] = {}
        for kind, paths in by_kind.items():
            kept, deleted = prune_kind(paths, keep=keep, root=base)
            kept_map[kind] = [os.path.basename(p) for p in kept]
            deleted_all.extend(os.path.basename(p) for p in deleted)
        summary["deleted"] = deleted_all
        summary["kept"] = kept_map
        # Re-list after deletes so harden only sees survivors.
        summary["hardened"] = [
            os.path.basename(p) for p in harden_known_files(base)
        ]
    except Exception as exc:  # noqa: BLE001 — must never abort update.sh
        summary["errors"] = [f"{type(exc).__name__}: {exc}"]
    return summary


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "root",
        nargs="?",
        default="",
        help="Repository root (default: detect from package layout)",
    )
    ap.add_argument(
        "--keep",
        type=int,
        default=KEEP,
        help=f"Backups to keep per kind (default {KEEP})",
    )
    args = ap.parse_args(list(argv) if argv is not None else None)
    root = (args.root or "").strip() or None
    keep = KEEP if args.keep is None else int(args.keep)
    if keep < 0:
        keep = KEEP
    summary = prune_repo_config_backups(root, keep=keep)
    deleted = summary.get("deleted") or []
    errors = summary.get("errors") or []
    print(
        f"config_backup_prune: keep={summary.get('keep')} "
        f"deleted={len(deleted)} hardened={len(summary.get('hardened') or [])}"
        + (f" errors={errors}" if errors else "")
    )
    if deleted:
        print("config_backup_prune: removed " + ", ".join(str(x) for x in deleted))
    # Always 0 so update.sh / installer are never aborted.
    return 0


if __name__ == "__main__":
    sys.exit(main())
