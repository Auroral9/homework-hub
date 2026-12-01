#!/usr/bin/env sh
set -e
python seed.py
exec waitress-serve --port="${PORT:-5000}" app:app
