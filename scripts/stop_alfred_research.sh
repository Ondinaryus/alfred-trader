#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"; DATA="$ROOT/data"; pidfile="$DATA/alfred_phase10_shadow.pid"; stopfile="$DATA/alfred_phase10_shadow.stop"
if [[ -f "$pidfile" ]]; then
  pid="$(cat "$pidfile")"; if kill -0 "$pid" 2>/dev/null; then cmd="$(tr '\0' ' ' <"/proc/$pid/cmdline")"; if [[ "$cmd" == *"$ROOT"* && "$cmd" == *"alfred_trader.phase10.service"* ]]; then touch "$stopfile"; for _ in {1..80}; do kill -0 "$pid" 2>/dev/null || break; sleep .25; done; if kill -0 "$pid" 2>/dev/null; then kill -TERM "$pid"; fi; echo "Stopped validated shadow runner PID $pid."; else echo 'Refused: PID identity mismatch.'; fi; else echo 'Shadow PID is not running.'; fi
  rm -f "$pidfile"
else echo 'No validated shadow PID found.'; fi
echo 'Collector was not stopped. Use the existing service_runner stop command after a controlled cutover.'
