#!/bin/sh
set -e

cd /app

python manage.py migrate --noinput
python manage.py seed_data --if-empty

exec gunicorn config.wsgi:application \
  --bind "0.0.0.0:${PORT:-8080}" \
  --workers 2 \
  --threads 2 \
  --timeout 30 \
  --graceful-timeout 20 \
  --no-control-socket \
  --access-logfile - \
  --error-logfile -
