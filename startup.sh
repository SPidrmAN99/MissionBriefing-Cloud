#!/bin/sh
set -eu
cd /home/site/wwwroot/backend
exec python -m uvicorn app:app --host 0.0.0.0 --port "${PORT:-8000}" --workers 1