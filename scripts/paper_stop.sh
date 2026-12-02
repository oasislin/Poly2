#!/usr/bin/env bash
# Gracefully stop all PAPER continuous daemons and the managed `caffeinate -i` guard.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/_paper_common.sh
source "$SCRIPT_DIR/_paper_common.sh"

TIMEOUT_SEC=25
while [[ $# -gt 0 ]]; do
    case "$1" in
        --timeout)
            TIMEOUT_SEC="${2:?missing seconds after --timeout}"
            shift 2
            ;;
        -h|--help)
            cat <<'EOF'
Usage: scripts/paper_stop.sh [--timeout SEC]

Gracefully stops (SIGTERM, no SIGKILL) all running PAPER daemons in safe order:
  1. run_s311_offline_scheduler.py
  2. run_passive_book_recorder_daily.py (+ child run_passive_book_recorder.py)
  3. run_live_p5_producer.py
  4. serve_m10_live.py
  5. managed caffeinate -i (from data/audit_logs/paper_caffeinate.pid)
EOF
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            exit 2
            ;;
    esac
done

failed=0

stop_pattern_graceful "S3-11 scheduler" "$PATTERN_S311" "$TIMEOUT_SEC" || failed=1
stop_pattern_graceful "M3 recorder_daily" "$PATTERN_RECORDER_DAILY" "$TIMEOUT_SEC" || failed=1
stop_pattern_graceful "M3 recorder_child" "$PATTERN_RECORDER_CHILD" "$TIMEOUT_SEC" || failed=1
stop_pattern_graceful "M1/M2 p5_producer" "$PATTERN_P5" "$TIMEOUT_SEC" || failed=1
stop_pattern_graceful "M10 live_server" "$PATTERN_M10" "$TIMEOUT_SEC" || failed=1

caff_pid="$(read_alive_caffeinate_pid "$PID_CAFFEINATE" || true)"
if [[ -n "$caff_pid" ]]; then
    echo "[STOP] caffeinate -i: sending SIGTERM to PID $caff_pid"
    kill -TERM "$caff_pid" 2>/dev/null || true
    if wait_pids_exit 5 "$caff_pid"; then
        echo "[OK]   caffeinate -i: stopped gracefully"
    else
        echo "[ERR]  caffeinate -i: still alive: $caff_pid" >&2
        failed=1
    fi
else
    echo "[OK]   caffeinate -i: not running"
fi

for pf in "$PID_RECORDER_DAILY" "$PID_P5" "$PID_S311" "$PID_M10" "$PID_CAFFEINATE"; do
    cleanup_stale_pidfile "$pf"
done

echo "=== Remaining PAPER Processes ==="
rem=0
for pat in "$PATTERN_S311" "$PATTERN_RECORDER_DAILY" "$PATTERN_RECORDER_CHILD" "$PATTERN_P5" "$PATTERN_M10"; do
    pids="$(find_pids_by_pattern "$pat" | tr '\n' ' ' | xargs || true)"
    if [[ -n "$pids" ]]; then
        echo "  [ALIVE] $pat pid=$pids"
        rem=1
    fi
done
if [[ "$rem" -eq 0 ]]; then
    echo "  (none)"
fi

exit "$(( failed || rem ))"
