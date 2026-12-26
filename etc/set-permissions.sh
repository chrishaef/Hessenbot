#!/bin/bash
# Set ownership and permissions for MeshBot / Hessenbot runtime files (data/, logs/, config.ini).
# Usage:
#   sudo ./etc/set-permissions.sh [user] [repo_path]
#   sudo MESHBOT_NONINTERACTIVE=1 ./etc/set-permissions.sh meshbot /opt/Hessenbot
# Examples:
#   sudo ./etc/set-permissions.sh meshbot /opt/Hessenbot
#   sudo ./etc/set-permissions.sh meshbot "$(pwd)"
#
# This script runs as root on paths that the service user (and, through config.ini, the web admin) controls.
# Rules it keeps:
#   - root only acts below data/ and logs/, plus config.ini and the legacy alert.txt in the repository root.
#     A path from config.ini that leaves them is skipped with a warning (modules/paths.py decides).
#   - Symlinks are never followed: chown -h, find -P, and a link in place of a file is skipped.
#   - Files are created and their modes set with the rights of the service user (runuser) where possible.

set -euo pipefail

if [ "$EUID" -ne 0 ]; then
  echo "Please run as root (e.g. sudo $0)"
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
TARGET_USER="${1:-meshbot}"
REPO_ROOT="${2:-$(cd "$SCRIPT_DIR/.." && pwd)}"
NONINTERACTIVE=0
if [ "${MESHBOT_NONINTERACTIVE:-0}" = "1" ] || [ ! -t 0 ]; then
  NONINTERACTIVE=1
fi

if ! id "$TARGET_USER" >/dev/null 2>&1; then
  echo "User '$TARGET_USER' does not exist."
  CUR_USER="$(logname 2>/dev/null || whoami)"
  if [ "$NONINTERACTIVE" -eq 1 ]; then
    echo "Non-interactive: refusing to guess another owner. Pass the systemd service user explicitly."
    exit 1
  fi
  printf "Use current login user (%s) instead? [y/N]: " "$CUR_USER"
  read -r yn
  if [ "$yn" = "y" ] || [ "$yn" = "Y" ]; then
    TARGET_USER="$CUR_USER"
    if ! id "$TARGET_USER" >/dev/null 2>&1; then
      echo "User '$TARGET_USER' does not exist."
      exit 1
    fi
  else
    exit 1
  fi
fi

OWNER="$TARGET_USER:$TARGET_USER"

echo "Repository: $REPO_ROOT"
echo "Owner:      $OWNER"

warn() { echo "WARN: $*" >&2; }

HAVE_RUNUSER=0
if command -v runuser >/dev/null 2>&1; then
  HAVE_RUNUSER=1
fi

# as_user CMD...: run CMD with the rights of the service user (fails when runuser is missing).
as_user() {
  [ "$HAVE_RUNUSER" -eq 1 ] || return 1
  runuser -u "$TARGET_USER" -- "$@"
}

# --- data/ and logs/ ---------------------------------------------------------------------------------------------
# RUNTIME_DIRS holds the real paths. A symlinked data/ or logs/ is used only when root made the link (an
# administrator moved the directory); a link made by anybody else could point anywhere and is skipped.
RUNTIME_DIRS=()
for name in logs data; do
  dir="$REPO_ROOT/$name"
  if [ -L "$dir" ]; then
    if [ "$(stat -c %u -- "$dir" 2>/dev/null || echo x)" != "0" ]; then
      warn "$dir is a symlink that root did not create - skipped (set ownership of its target yourself)."
      continue
    fi
  else
    mkdir -p "$dir"
  fi
  real="$(realpath -e -- "$dir" 2>/dev/null || true)"
  if [ -z "$real" ] || [ ! -d "$real" ]; then
    warn "$dir is not a directory - skipped."
    continue
  fi
  RUNTIME_DIRS+=("$real")
done

# in_runtime_dirs PATH: PATH resolves (links followed) to a place below data/ or logs/.
in_runtime_dirs() {
  local real base
  real="$(realpath -m -- "$1" 2>/dev/null || true)"
  [ -n "$real" ] || return 1
  for base in "${RUNTIME_DIRS[@]}"; do
    case "$real" in
      "$base"/*) return 0 ;;
    esac
  done
  return 1
}

# set_modes DIR DIRMODE FILEMODE: directories and plain files below DIR; links are left alone (find -P, -type).
# Done as the service user (everything below DIR belongs to it after the chown), as root only when that fails.
set_modes() {
  local dir="$1" dmode="$2" fmode="$3"
  if as_user find -P "$dir" -type d -exec chmod "$dmode" {} + 2>/dev/null \
    && as_user find -P "$dir" -type f -exec chmod "$fmode" {} + 2>/dev/null; then
    return 0
  fi
  find -P "$dir" -type d -exec chmod "$dmode" {} +
  find -P "$dir" -type f -exec chmod "$fmode" {} +
}

for dir in "${RUNTIME_DIRS[@]}"; do
  # -h: change a link itself, never its target; -R does not walk through links.
  chown -hR "$OWNER" "$dir"
  chmod 775 "$dir"
  chmod g+s "$dir"
  set_modes "$dir" 775 664
done

# --- runtime text files ------------------------------------------------------------------------------------------
# Prefer venv python (same as update.sh / mesh_bot); paths helper is stdlib-only.
HB_PYTHON="$REPO_ROOT/venv/bin/python"
if [ ! -x "$HB_PYTHON" ]; then
  HB_PYTHON="$REPO_ROOT/venv/bin/python3"
fi
if [ ! -x "$HB_PYTHON" ]; then
  HB_PYTHON="$(command -v python3 || true)"
fi

# paths_helper ARGS...: modules/paths.py reads config.ini and returns only paths root may touch.
HAVE_PATHS_HELPER=0
if [ -n "$HB_PYTHON" ] && [ -f "$REPO_ROOT/modules/paths.py" ]; then
  HAVE_PATHS_HELPER=1
fi
paths_helper() {
  (cd "$REPO_ROOT" && PYTHONPATH="$REPO_ROOT" "$HB_PYTHON" -m modules.paths "$@")
}

RUNTIME_FILES=()
if [ "$HAVE_PATHS_HELPER" -eq 1 ]; then
  mapfile -t RUNTIME_FILES < <(paths_helper runtime-files "$REPO_ROOT" || true)
fi
if [ "${#RUNTIME_FILES[@]}" -eq 0 ]; then
  RUNTIME_FILES=(
    "$REPO_ROOT/data/bbs_ban_list.txt"
    "$REPO_ROOT/data/alert.txt"
    "$REPO_ROOT/data/news.txt"
    "$REPO_ROOT/alert.txt"
  )
fi

# create_file PATH [CONTENT]: new file made by the service user. Root only steps in where that user may not write
# (alert.txt in a root-owned repository root); install(1) then replaces the name instead of following a link.
create_file() {
  local f="$1" content="${2:-}" tmp
  # shellcheck disable=SC2016
  if as_user sh -c 'umask 002; set -C; if [ -n "$2" ]; then printf "%s\n" "$2" >"$1"; else : >"$1"; fi' sh "$f" "$content" 2>/dev/null; then
    return 0
  fi
  tmp="$(mktemp)"
  if [ -n "$content" ]; then
    printf '%s\n' "$content" >"$tmp"
  fi
  install -T -o "$TARGET_USER" -g "$TARGET_USER" -m 664 "$tmp" "$f"
  rm -f "$tmp"
}

for f in "${RUNTIME_FILES[@]}"; do
  [ -z "$f" ] && continue
  if [ -L "$f" ]; then
    warn "$f is a symlink - skipped."
    continue
  fi
  if [ "$f" != "$REPO_ROOT/alert.txt" ] && ! in_runtime_dirs "$f"; then
    warn "$f is not below data/ or logs/ - skipped."
    continue
  fi
  parent="$(dirname "$f")"
  if [ ! -d "$parent" ]; then
    as_user mkdir -p -- "$parent" 2>/dev/null || mkdir -p -- "$parent"
  fi
  # Do not create structured data (pkl/db/pickle) empty: an empty file breaks
  # pickle.load on next bot start. Text runtime files may be created empty;
  # JSON gets a minimal object seed (e.g. data/local_util.json).
  if [ ! -e "$f" ]; then
    case "$f" in
      *.json)
        create_file "$f" '{}'
        ;;
      *.pkl|*.pickle|*.db)
        # Leave missing — the bot creates these on first write.
        continue
        ;;
      *)
        create_file "$f"
        ;;
    esac
  fi
  if [ ! -f "$f" ] || [ -L "$f" ]; then
    continue
  fi
  chown -h "$OWNER" "$f"
  as_user chmod 664 -- "$f" 2>/dev/null || chmod 664 -- "$f"
done

# Secrets: owner-only (service user). Idempotent; never create/overwrite these files.
# Root helpers (hostupdate/hostpower) and update.sh still work as root.
if [ -L "$REPO_ROOT/config.ini" ]; then
  warn "$REPO_ROOT/config.ini is a symlink - skipped (set owner and mode 600 of its target yourself)."
elif [ -f "$REPO_ROOT/config.ini" ]; then
  chown -h "$OWNER" "$REPO_ROOT/config.ini"
  as_user chmod 600 -- "$REPO_ROOT/config.ini" 2>/dev/null || chmod 600 -- "$REPO_ROOT/config.ini"
fi

# cfg_path SECTION KEY FALLBACK: absolute path of a path key from config.ini; empty when root must not touch it.
cfg_path() {
  if [ "$HAVE_PATHS_HELPER" -eq 1 ]; then
    paths_helper config-path "$REPO_ROOT" "$1" "$2" "$3" || true
  else
    printf '%s\n' "$REPO_ROOT/$3"
  fi
}

# harden_file PATH: owner-only for an existing plain file below data/ or logs/ (never created here).
harden_file() {
  local f="$1"
  [ -n "$f" ] || return 0
  if [ -L "$f" ]; then
    warn "$f is a symlink - skipped."
    return 0
  fi
  [ -f "$f" ] || return 0
  if ! in_runtime_dirs "$f"; then
    warn "$f is not below data/ or logs/ - skipped."
    return 0
  fi
  chown -h "$OWNER" "$f"
  as_user chmod 600 -- "$f" 2>/dev/null || chmod 600 -- "$f"
}

# Harden known ACP user DBs if present (do not create empty DBs).
users_db_path="$(cfg_path webAdmin users_db data/web_admin_users.db)"
for db in \
  "$users_db_path" \
  "$REPO_ROOT/data/web_admin_users.db" \
  "$REPO_ROOT/data/web_users.db"
do
  harden_file "$db"
done

# Mesh store (Lagebild/telemetry): owner-only like users.db, incl. WAL/SHM sidecars.
mesh_store_path="$(cfg_path meshStore db data/mesh_store.db)"
for db in \
  "$mesh_store_path" \
  "${mesh_store_path:+${mesh_store_path}-wal}" \
  "${mesh_store_path:+${mesh_store_path}-shm}" \
  "$REPO_ROOT/data/mesh_store.db" \
  "$REPO_ROOT/data/mesh_store.db-wal" \
  "$REPO_ROOT/data/mesh_store.db-shm"
do
  harden_file "$db"
done

# Lagebild tile cache (PR-4): directory 700, tile files 600 when present.
# Only below data/: a tileCacheDir elsewhere is never chowned recursively by root.
maptiles_path="$(cfg_path lagebild tileCacheDir data/maptiles)"
for tiles_dir in "$maptiles_path" "$REPO_ROOT/data/maptiles"; do
  [ -n "$tiles_dir" ] || continue
  if [ -L "$tiles_dir" ]; then
    warn "$tiles_dir is a symlink - skipped."
    continue
  fi
  [ -d "$tiles_dir" ] || continue
  if ! in_runtime_dirs "$tiles_dir"; then
    warn "$tiles_dir is not below data/ or logs/ - skipped."
    continue
  fi
  chown -hR "$OWNER" "$tiles_dir"
  set_modes "$tiles_dir" 700 600
done

echo "Permissions set for $TARGET_USER on data/, logs/, config.ini (600), users.db (600), mesh_store.db (600), maptiles/, and runtime text files."
