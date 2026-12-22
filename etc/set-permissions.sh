#!/bin/bash
# Set ownership and permissions for MeshBot / Hessenbot runtime files (data/, logs/, config.ini).
# Usage:
#   sudo ./etc/set-permissions.sh [user] [repo_path]
#   sudo MESHBOT_NONINTERACTIVE=1 ./etc/set-permissions.sh meshbot /opt/Hessenbot
# Examples:
#   sudo ./etc/set-permissions.sh meshbot /opt/Hessenbot
#   sudo ./etc/set-permissions.sh meshbot "$(pwd)"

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

echo "Repository: $REPO_ROOT"
echo "Owner:      $TARGET_USER:$TARGET_USER"

mkdir -p "$REPO_ROOT/logs" "$REPO_ROOT/data"

# Prefer venv python (same as update.sh / mesh_bot); paths helper is stdlib-only.
HB_PYTHON="$REPO_ROOT/venv/bin/python"
if [ ! -x "$HB_PYTHON" ]; then
  HB_PYTHON="$REPO_ROOT/venv/bin/python3"
fi
if [ ! -x "$HB_PYTHON" ]; then
  HB_PYTHON="$(command -v python3 || true)"
fi

mapfile -t RUNTIME_FILES < <(
  if [ -n "$HB_PYTHON" ]; then
    PYTHONPATH="$REPO_ROOT" "$HB_PYTHON" -c "
from modules.paths import runtime_writable_paths_from_config
for p in runtime_writable_paths_from_config('${REPO_ROOT}/config.ini'):
    print(p)
" 2>/dev/null || true
  fi
)

if [ "${#RUNTIME_FILES[@]}" -eq 0 ]; then
  RUNTIME_FILES=(
    "$REPO_ROOT/data/bbs_ban_list.txt"
    "$REPO_ROOT/data/alert.txt"
    "$REPO_ROOT/data/news.txt"
    "$REPO_ROOT/alert.txt"
  )
fi

for f in "${RUNTIME_FILES[@]}"; do
  [ -z "$f" ] && continue
  parent="$(dirname "$f")"
  if [ -n "$parent" ] && [ "$parent" != "." ]; then
    mkdir -p "$parent"
  fi
  # Do not `touch` structured data (json/pkl/db/pickle): an empty file breaks
  # json.load/pickle.load on next bot start (e.g. data/local_util.json).
  # Text runtime files may be created empty; JSON gets a minimal object seed.
  if [ ! -f "$f" ]; then
    case "$f" in
      *.json)
        printf '%s\n' '{}' >"$f"
        ;;
      *.pkl|*.pickle|*.db)
        # Leave missing — the bot creates these on first write.
        continue
        ;;
      *)
        touch "$f"
        ;;
    esac
  fi
  chown "$TARGET_USER:$TARGET_USER" "$f"
  chmod 664 "$f"
done

for dir in "$REPO_ROOT/logs" "$REPO_ROOT/data"; do
  chown -R "$TARGET_USER:$TARGET_USER" "$dir"
  chmod 775 "$dir"
  chmod g+s "$dir"
  find "$dir" -type f -exec chmod 664 {} \;
  find "$dir" -type d -exec chmod 775 {} \;
done

# Secrets: owner-only (service user). Idempotent; never create/overwrite these files.
# Root helpers (hostupdate/hostpower) and update.sh still work as root.
if [ -f "$REPO_ROOT/config.ini" ]; then
  chown "$TARGET_USER:$TARGET_USER" "$REPO_ROOT/config.ini"
  chmod 600 "$REPO_ROOT/config.ini"
fi

users_db_rel="$(
  if [ -n "$HB_PYTHON" ]; then
    PYTHONPATH="$REPO_ROOT" "$HB_PYTHON" -c "
import configparser, os
c = configparser.ConfigParser()
c.read('${REPO_ROOT}/config.ini', encoding='utf-8')
print((c.get('webAdmin', 'users_db', fallback='data/web_admin_users.db') or '').strip() or 'data/web_admin_users.db')
" 2>/dev/null || echo "data/web_admin_users.db"
  else
    echo "data/web_admin_users.db"
  fi
)"
case "$users_db_rel" in
  /*) users_db_path="$users_db_rel" ;;
  *) users_db_path="$REPO_ROOT/$users_db_rel" ;;
esac

# Harden known ACP user DBs if present (do not create empty DBs).
for db in \
  "$users_db_path" \
  "$REPO_ROOT/data/web_admin_users.db" \
  "$REPO_ROOT/data/web_users.db"
do
  [ -f "$db" ] || continue
  chown "$TARGET_USER:$TARGET_USER" "$db"
  chmod 600 "$db"
done

# Mesh store (Lagebild/telemetry): owner-only like users.db, incl. WAL/SHM sidecars.
mesh_store_rel="$(
  if [ -n "$HB_PYTHON" ]; then
    PYTHONPATH="$REPO_ROOT" "$HB_PYTHON" -c "
import configparser
c = configparser.ConfigParser()
c.read('${REPO_ROOT}/config.ini', encoding='utf-8')
print((c.get('meshStore', 'db', fallback='data/mesh_store.db') or '').strip() or 'data/mesh_store.db')
" 2>/dev/null || echo "data/mesh_store.db"
  else
    echo "data/mesh_store.db"
  fi
)"
case "$mesh_store_rel" in
  /*) mesh_store_path="$mesh_store_rel" ;;
  *) mesh_store_path="$REPO_ROOT/$mesh_store_rel" ;;
esac
for db in \
  "$mesh_store_path" \
  "${mesh_store_path}-wal" \
  "${mesh_store_path}-shm" \
  "$REPO_ROOT/data/mesh_store.db" \
  "$REPO_ROOT/data/mesh_store.db-wal" \
  "$REPO_ROOT/data/mesh_store.db-shm"
do
  [ -f "$db" ] || continue
  chown "$TARGET_USER:$TARGET_USER" "$db"
  chmod 600 "$db"
done

# Lagebild tile cache (PR-4): directory 700, tile files 600 when present.
maptiles_rel="$(
  if [ -n "$HB_PYTHON" ]; then
    PYTHONPATH="$REPO_ROOT" "$HB_PYTHON" -c "
import configparser
c = configparser.ConfigParser()
c.read('${REPO_ROOT}/config.ini', encoding='utf-8')
print((c.get('lagebild', 'tileCacheDir', fallback='data/maptiles') or '').strip() or 'data/maptiles')
" 2>/dev/null || echo "data/maptiles"
  else
    echo "data/maptiles"
  fi
)"
case "$maptiles_rel" in
  /*) maptiles_path="$maptiles_rel" ;;
  *) maptiles_path="$REPO_ROOT/$maptiles_rel" ;;
esac
for tiles_dir in "$maptiles_path" "$REPO_ROOT/data/maptiles"; do
  [ -d "$tiles_dir" ] || continue
  chown -R "$TARGET_USER:$TARGET_USER" "$tiles_dir"
  find "$tiles_dir" -type d -exec chmod 700 {} +
  find "$tiles_dir" -type f -exec chmod 600 {} +
done

echo "Permissions set for $TARGET_USER on data/, logs/, config.ini (600), users.db (600), mesh_store.db (600), maptiles/, and runtime text files."
