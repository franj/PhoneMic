#!/bin/sh
# Install the app for this user. Keep this directory in place after installation.
set -eu
cd "$(dirname "$0")"
if ! command -v uv >/dev/null 2>&1; then
    echo "Install uv first: https://docs.astral.sh/uv/getting-started/installation/" >&2
    exit 1
fi
uv sync --locked --no-dev --inexact
.venv/bin/python -m phonemic.utils.linux_desktop
