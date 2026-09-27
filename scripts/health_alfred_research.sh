#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"; PYTHON="${ALFRED_PYTHON:-$ROOT/.venv/bin/python}"
[[ -x "$PYTHON" ]] || PYTHON="$(command -v python3)"
collector="$($PYTHON -m alfred_trader.derivatives.service_runner health --json)"
shadow_pid="$ROOT/data/alfred_phase10_shadow.pid"; shadow_ok=false
if [[ -f "$shadow_pid" ]] && kill -0 "$(cat "$shadow_pid")" 2>/dev/null; then cmd="$(tr '\0' ' ' <"/proc/$(cat "$shadow_pid")/cmdline")"; [[ "$cmd" == *"$ROOT"* && "$cmd" == *"alfred_trader.phase10.service"* ]] && shadow_ok=true; fi
export COLLECTOR_JSON="$collector"; export SHADOW_OK="$shadow_ok"
"$PYTHON" -c 'import json,os,sys; s=json.loads(os.environ["COLLECTOR_JSON"])["service"]; from alfred_trader.phase10 import EvidenceStore; from alfred_trader.phase9 import ShadowStore; e=EvidenceStore("data/phase10_shadow_evidence.sqlite3"); h=e.health(); ok=s.get("health_ok") and s.get("service_state")=="RUNNING" and s.get("collector_status")=="RUNNING" and os.environ["SHADOW_OK"]=="true" and h and h.state=="RUNNING"; print({"healthy":ok,"collector":s.get("collector_status"),"service":s.get("service_state"),"shadow":h.state if h else "UNKNOWN","traces":ShadowStore("data/phase9_shadow.sqlite3").trace_count(),"outcomes":e.outcome_count(),"windows":len(e.windows())}); sys.exit(0 if ok else 1)'
