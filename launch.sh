#!/bin/sh
# If a ZIP extraction lost execute permission, run: sh ./launch.sh [arguments]
# Use an existing interpreter; installation is an explicit setup step.
set -eu
pomera_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$pomera_dir"

if [ -x "$pomera_dir/.venv/bin/python3" ]; then
    pomera_python="$pomera_dir/.venv/bin/python3"
elif [ -x "$pomera_dir/../../work/venv/bin/python" ]; then
    pomera_python="$pomera_dir/../../work/venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
    pomera_python=$(command -v python3)
elif [ -x /opt/homebrew/bin/python3 ]; then
    pomera_python=/opt/homebrew/bin/python3
else
    printf '%s\n' 'Python 3 が見つかりません。README.md の初回設定を行ってください。' >&2
    exit 1
fi

if ! "$pomera_python" -c 'from PyQt5 import QtCore, QtGui, QtWidgets; import yaml' >/dev/null 2>&1; then
    printf '%s\n' 'PyQt5 または PyYAML が見つかりません。README.md の初回設定を行ってください。' >&2
    printf '%s\n' "使用中の Python: $pomera_python" >&2
    exit 1
fi

exec "$pomera_python" -m pomera "$@"
