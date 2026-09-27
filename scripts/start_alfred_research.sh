#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${ALFRED_PYTHON:-$ROOT/.venv/bin/python}"
[[ -x "$PYTHON" ]] || PYTHON="$(command -v python3)"
DATA="$ROOT/data"; LOGS="$ROOT/logs"; mkdir -p "$DATA" "$LOGS"

collector_healthy() {
  "$PYTHON" -m alfred_trader.derivatives.service_runner health --json 2>/dev/null | "$PYTHON" -c 'import json,sys; s=json.load(sys.stdin)["service"]; raise SystemExit(0 if s.get("health_ok") and s.get("service_state")=="RUNNING" and s.get("collector_status")=="RUNNING" else 1)'
}
if ! collector_healthy; then
  nohup "$PYTHON" -m alfred_trader.derivatives.service_runner run >>"$LOGS/alfred_collector.log" 2>&1 &
fi
shadow_pids="$(pgrep -f "$ROOT.*-m alfred_trader.phase10.service" || true)"
if [[ -z "$shadow_pids" ]]; then
  nohup "$PYTHON" -m alfred_trader.phase10.service --interval-seconds "${ALFRED_SHADOW_INTERVAL_SECONDS:-60}" >>"$LOGS/alfred_shadow.log" 2>&1 &
  echo $! > "$DATA/alfred_phase10_shadow.pid"
fi
"$ROOT/scripts/status_alfred_research.sh"
