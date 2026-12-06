#!/bin/sh
# Start command for a single Render web service (the Free plan has no background workers):
# apply migrations, then run the API and the collector as two separate processes.
# The collector is restarted if it exits; both stop together on SIGTERM or if the API exits.
# Set COLLECT_FEEDS=VehiclePositions.pb when the database has no static schedule.
set -e
alembic upgrade head
set +e

collector_loop() {
  trap 'kill "$child" 2>/dev/null; exit 0' TERM INT
  while true; do
    python -m app.ingestion &
    child=$!
    wait "$child"
    echo "collector exited; restarting in 10 s" >&2
    sleep 10
  done
}

collector_loop &
loop_pid=$!

uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" &
api_pid=$!

trap 'kill "$api_pid" "$loop_pid" 2>/dev/null' TERM INT

wait "$api_pid"
status=$?
kill "$loop_pid" 2>/dev/null
wait "$loop_pid" 2>/dev/null
wait "$api_pid" 2>/dev/null # let the API finish a signal-triggered graceful shutdown
exit "$status"
