#!/bin/bash
# laya_serve_gn100.sh: start, stop or check laya-serve on GN100 (G4).
#
# Usage:
#   bash laya_serve_gn100.sh start
#   bash laya_serve_gn100.sh status
#   bash laya_serve_gn100.sh stop
#
# Runs in its own venv, bound to 127.0.0.1 only, one checkpoint only.
# Refuses to start when the checkpoint was trained under a different
# template version than the installed alems-plugin-laya renders.
# Rules M and F: install and first start only after E2 ends and before E3.

set -euo pipefail
LAYA_HOME="${LAYA_HOME:-$HOME/laya}"
VENV="$LAYA_HOME/venv"
CKPT="${LAYA_CKPT_DIR:-$LAYA_HOME/ckpt/ear_recovery_success}"
DECISION="ear_recovery_success"
PORT="${LAYA_PORT:-8000}"
PIDFILE="$LAYA_HOME/laya-serve.pid"
LOG="$LAYA_HOME/laya-serve.log"

running() { [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; }

check_contract() {
  local trained plugin
  trained=$("$VENV/bin/python" -c "import json; print(json.load(open('$CKPT/laya_r7_meta.json'))['template_version'])")
  plugin=$("$VENV/bin/python" -c "import alems_plugin_laya as p; print(p.TEMPLATE_VERSION)")
  if [ "$trained" != "$plugin" ]; then
    echo "REFUSED: checkpoint template $trained, plugin renders $plugin"; exit 2
  fi
  echo "contract ok: template $trained"
}

case "${1:-status}" in
  start)
    if running; then echo "already running, pid $(cat "$PIDFILE")"; exit 0; fi
    [ -f "$CKPT/laya_r7_meta.json" ] || { echo "no checkpoint meta in $CKPT"; exit 2; }
    check_contract
    export LAYA_HOST=127.0.0.1 LAYA_PORT="$PORT"
    export LAYA_EXTRA_MODELS="{\"$DECISION\": \"$CKPT\"}"
    export LAYA_MODELS="$DECISION" LAYA_MAX_LOADED=1
    export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
    nohup "$VENV/bin/laya-serve" >"$LOG" 2>&1 &
    echo $! >"$PIDFILE"
    for i in $(seq 1 120); do
      if curl -sf "http://127.0.0.1:$PORT/health" >/dev/null; then
        echo "laya-serve up on 127.0.0.1:$PORT, pid $(cat "$PIDFILE"), after ${i}s"; exit 0
      fi
      running || { echo "laya-serve exited; last log lines:"; tail -20 "$LOG"; exit 1; }
      sleep 1
    done
    echo "not healthy after 120 s; see $LOG"; exit 1 ;;
  status)
    if running; then
      echo "running, pid $(cat "$PIDFILE")"
      curl -s "http://127.0.0.1:$PORT/health"; echo
    else
      echo "not running"
    fi ;;
  stop)
    if running; then kill "$(cat "$PIDFILE")" && rm -f "$PIDFILE" && echo "stopped"; else echo "not running"; fi ;;
  *) echo "usage: $0 start|status|stop"; exit 1 ;;
esac
