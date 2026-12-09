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

mapfile -t RUNTIME_FILES < <(
  PYTHONPATH="$REPO_ROOT" python3 -c "
from modules.paths import runtime_writable_paths_from_config
for p in runtime_writable_paths_from_config('${REPO_ROOT}/config.ini'):
    print(p)
" 2>/dev/null || true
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

if [ -f "$REPO_ROOT/config.ini" ]; then
  chown "$TARGET_USER:$TARGET_USER" "$REPO_ROOT/config.ini"
  chmod 664 "$REPO_ROOT/config.ini"
fi

echo "Permissions set for $TARGET_USER on data/, logs/, config.ini, and runtime text files."
