#!/usr/bin/env bash
# Start the agent inside WSL and restart it if it crashes.
set -u
cd "$(dirname "$0")/.."
if [ ! -d .venv ]; then
  python3 -m venv .venv
  .venv/bin/pip install -q -r requirements.txt
fi
mkdir -p logs
while true; do
  .venv/bin/python -m lifeagent >> logs/lifeagent.log 2>&1
  echo "$(date -Is) lifeagent exited with $?, restarting in 10s" >> logs/lifeagent.log
  sleep 10
done
