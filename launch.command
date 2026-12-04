#!/bin/sh
# If execute permission is missing, this launcher can also be run with sh.
pomera_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd) || exit 1
"$pomera_dir/launch.sh" "$@"
pomera_status=$?
if [ "$pomera_status" -ne 0 ] && [ -t 0 ]; then
    printf '\n%s' '起動できませんでした。上の表示と README.md を確認し、Enter で閉じてください。'
    read -r pomera_reply
fi
exit "$pomera_status"
