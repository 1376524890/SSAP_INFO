#!/usr/bin/env bash
set -euo pipefail

if ! command -v python3 >/dev/null; then
    printf '%s\n' '未找到 python3。请安装 Python 3.10 或更高版本。' >&2
    exit 1
fi

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "$script_dir/scripts/start.py" "$@"
