#!/bin/sh
# Starts everything in one container, for hosts where the dashboard and the agent must share one disk.
# RUN_AGENT=0 starts the dashboard only.
set -e
python manage.py migrate --noinput
if [ "${RUN_AGENT:-1}" = "1" ]; then
  (while true; do python manage.py worker || true; echo "Agent stopped; starting again in 10 seconds"; sleep 10; done) &
fi
exec gunicorn config.wsgi --bind "0.0.0.0:${PORT:-8000}" --workers 1 --threads 4 --timeout 300
