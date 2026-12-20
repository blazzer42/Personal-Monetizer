#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
echo "Starting Personal Monetizer Workflow Studio on http://127.0.0.1:8000 ..."
./venv/bin/python -m src.web.app
