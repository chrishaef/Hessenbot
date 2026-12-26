#!/usr/bin/env python3
"""Project-root paths (independent of process cwd / systemd WorkingDirectory)."""

import os

_REPO_ROOT: str | None = None


def repo_root() -> str:
    """Absolute path to the repository root (parent of modules/)."""
    global _REPO_ROOT
    if _REPO_ROOT is None:
        _REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    return _REPO_ROOT


def path_in_repo(rel_or_abs: str) -> str:
    if not rel_or_abs:
        return repo_root()
    if os.path.isabs(rel_or_abs):
        return os.path.normpath(rel_or_abs)
    return os.path.normpath(os.path.join(repo_root(), rel_or_abs))


def ensure_parent_dir(file_path: str) -> None:
    """Create parent directory for a file path (e.g. before open(..., 'w'))."""
    d = os.path.dirname(file_path)
    if d:
        os.makedirs(d, exist_ok=True)


# --- Paths that root hands to the bot user (etc/set-permissions.sh) ---------------------------------------------
# set-permissions.sh runs as root and chowns/chmods runtime files for the service user. Some of those paths come
# from config.ini, which the web admin can edit, so root must never act on a path outside data/ and logs/.
# The rule lives here once; the shell script asks this module (python -m modules.paths ...).

RUNTIME_DIR_NAMES = ("data", "logs")
# Legacy location of the DM alert text in the repository root (older installs).
LEGACY_RUNTIME_FILES = ("alert.txt",)


def _in_root(rel_or_abs: str, root: str) -> str:
    if os.path.isabs(rel_or_abs):
        return os.path.normpath(rel_or_abs)
    return os.path.normpath(os.path.join(root, rel_or_abs))


def runtime_base_dirs(root: str | None = None) -> list[str]:
    """Real paths of data/ and logs/.

    A symlinked data/ or logs/ counts only when root made the link (an administrator moved the directory to
    another disk). A link made by anybody else could point anywhere and yields no base.
    """
    root = os.path.realpath(root or repo_root())
    bases: list[str] = []
    for name in RUNTIME_DIR_NAMES:
        path = os.path.join(root, name)
        if os.path.islink(path):
            try:
                if os.lstat(path).st_uid != 0:
                    continue
            except OSError:
                continue
        bases.append(os.path.realpath(path))
    return bases


def is_runtime_path_allowed(path: str, root: str | None = None) -> bool:
    """True when root may chown/chmod *path* for the bot user.

    Allowed: a path that resolves (links followed) to a place below data/ or logs/ of the repository, and the
    legacy ``alert.txt`` in the repository root. Never allowed: a path that is itself a symlink, the base
    directories themselves, and anything that leaves data/ or logs/ (absolute path elsewhere, ``..``, or a link
    on the way).
    """
    if not path or "\x00" in path:
        return False
    root = os.path.realpath(root or repo_root())
    candidate = _in_root(path, root)
    if os.path.islink(candidate):
        return False
    real = os.path.realpath(candidate)
    for name in LEGACY_RUNTIME_FILES:
        if real == os.path.join(root, name):
            return True
    for base in runtime_base_dirs(root):
        try:
            if real != base and os.path.commonpath([real, base]) == base:
                return True
        except ValueError:
            continue
    return False


def runtime_paths_report(
    config_ini: str | None = None, root: str | None = None
) -> tuple[list[str], list[str]]:
    """(allowed, rejected) runtime files: the fixed set plus the path keys from config.ini."""
    import configparser

    root = os.path.abspath(root or repo_root())
    cfg_path = config_ini or os.path.join(root, "config.ini")
    paths: set[str] = set()
    for rel in (
        "data/bbs_ban_list.txt",
        "data/leaderboard.pkl",
        "data/local_util.json",
        "data/alert.txt",
        "data/news.txt",
        "alert.txt",
    ):
        paths.add(_in_root(rel, root))
    if os.path.isfile(cfg_path):
        parser = configparser.ConfigParser()
        try:
            parser.read(cfg_path, encoding="utf-8")
        except (configparser.Error, OSError, UnicodeDecodeError):
            parser = configparser.ConfigParser()
        for section, key in (
            ("fileMon", "file_path"),
            ("webAdmin", "alert_file"),
            ("fileMon", "news_file_path"),
            ("webAdmin", "news_file"),
        ):
            if parser.has_option(section, key):
                value = parser.get(section, key, raw=True).strip()
                if value:
                    paths.add(_in_root(value, root))
    allowed = sorted(p for p in paths if is_runtime_path_allowed(p, root))
    rejected = sorted(p for p in paths if p not in set(allowed))
    return allowed, rejected


def runtime_writable_paths_from_config(
    config_ini: str | None = None, root: str | None = None
) -> list[str]:
    """Paths the bot / web admin may write (DM alert, news, ban list, …).

    Only paths that pass is_runtime_path_allowed() are returned: root acts on this list.
    """
    return runtime_paths_report(config_ini, root)[0]


def config_runtime_path(
    section: str,
    key: str,
    fallback: str,
    config_ini: str | None = None,
    root: str | None = None,
) -> str:
    """Absolute path of a path key from config.ini, or "" when root must not touch it."""
    import configparser

    root = os.path.abspath(root or repo_root())
    cfg_path = config_ini or os.path.join(root, "config.ini")
    value = ""
    if os.path.isfile(cfg_path):
        parser = configparser.ConfigParser()
        try:
            parser.read(cfg_path, encoding="utf-8")
            value = (parser.get(section, key, raw=True, fallback="") or "").strip()
        except (configparser.Error, OSError, UnicodeDecodeError):
            value = ""
    path = _in_root(value or fallback, root)
    return path if is_runtime_path_allowed(path, root) else ""


def _main(argv: list[str]) -> int:
    """CLI for etc/set-permissions.sh.

    runtime-files ROOT                       allowed runtime files, one per line
    config-path ROOT SECTION KEY FALLBACK    the configured path, or nothing when it is not allowed
    check ROOT PATH                          exit 0 when PATH is allowed
    Rejected paths are reported on stderr.
    """
    import sys

    if len(argv) >= 2 and argv[0] == "runtime-files":
        allowed, rejected = runtime_paths_report(os.path.join(argv[1], "config.ini"), argv[1])
        for path in rejected:
            print(f"WARN: {path} liegt nicht unter data/ oder logs/ (oder ist ein Link), übersprungen", file=sys.stderr)
        for path in allowed:
            print(path)
        return 0
    if len(argv) == 5 and argv[0] == "config-path":
        root, section, key, fallback = argv[1:]
        path = config_runtime_path(section, key, fallback, os.path.join(root, "config.ini"), root)
        if path:
            print(path)
        else:
            print(
                f"WARN: [{section}] {key} liegt nicht unter data/ oder logs/ (oder ist ein Link), übersprungen",
                file=sys.stderr,
            )
        return 0
    if len(argv) == 3 and argv[0] == "check":
        return 0 if is_runtime_path_allowed(argv[2], argv[1]) else 1
    print(_main.__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    import sys

    sys.exit(_main(sys.argv[1:]))
