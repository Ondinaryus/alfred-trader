#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"; PYTHON="${ALFRED_PYTHON:-$ROOT/.venv/bin/python}"
[[ -x "$PYTHON" ]] || PYTHON="$(command -v python3)"
echo '=== ALFRED RESEARCH OPERATIONS ==='
"$PYTHON" -m alfred_trader.derivatives.service_runner status || true
echo 'SHADOW RUNNER'
pidfile="$ROOT/data/alfred_phase10_shadow.pid"; count="$(pgrep -fc "$ROOT.*-m alfred_trader.phase10.service" || true)"
echo "Validated matching processes: $count"
if [[ -f "$pidfile" ]] && kill -0 "$(cat "$pidfile")" 2>/dev/null && tr '\0' ' ' <"/proc/$(cat "$pidfile")/cmdline" | grep -Fq "$ROOT" && tr '\0' ' ' <"/proc/$(cat "$pidfile")/cmdline" | grep -Fq 'alfred_trader.phase10.service'; then echo "Process: RUNNING (PID $(cat "$pidfile"))"; else echo 'Process: NOT RUNNING or identity mismatch'; fi
"$PYTHON" -c "from alfred_trader.phase10 import EvidenceStore; from alfred_trader.phase9 import ShadowStore; s=EvidenceStore('data/phase10_shadow_evidence.sqlite3'); h=s.health(); print('Health:',h.state if h else 'UNKNOWN'); print('Heartbeat:',h.last_heartbeat.isoformat() if h else 'UNKNOWN'); print('DecisionTrace total:',ShadowStore('data/phase9_shadow.sqlite3').trace_count()); print('Outcome total:',s.outcome_count()); print('Frozen windows:',len(s.windows()))"
