#!/bin/sh
# If execute permission is missing, run: sh ./update.sh [arguments]
# Git is not required. This script never installs system packages.
set -eu
pomera_update_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ -x "$pomera_update_dir/.venv/bin/python3" ]; then
    pomera_update_python="$pomera_update_dir/.venv/bin/python3"
elif [ -x "$pomera_update_dir/../../work/venv/bin/python" ]; then
    pomera_update_python="$pomera_update_dir/../../work/venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
    pomera_update_python=$(command -v python3)
else
    printf '%s\n' 'Python 3 が見つかりません。' >&2
    exit 1
fi
exec "$pomera_update_python" "$pomera_update_dir/update.py" --app-dir "$pomera_update_dir" "$@"
