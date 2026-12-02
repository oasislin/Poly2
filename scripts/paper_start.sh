#!/usr/bin/env bash
# Start all PAPER continuous daemons (M3 recorder, M1/M2 P5 producer, S3-11 scheduler, M10 UI)
# along with macOS `caffeinate -i` idle-sleep prevention by default.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/_paper_common.sh
source "$SCRIPT_DIR/_paper_common.sh"

USE_CAFFEINATE=1
while [[ $# -gt 0 ]]; do
    case "$1" in
        --no-caffeinate)
            USE_CAFFEINATE=0
            shift
            ;;
        -h|--help)
            cat <<'EOF'
Usage: scripts/paper_start.sh [--no-caffeinate]

Starts the PAPER daemon stack in dependency order if not already running:
  1. run_passive_book_recorder_daily.py (logs/market_recorder/daily_supervisor.log)
  2. run_live_p5_producer.py            (data/live_p5/producer.log)
  3. run_s311_offline_scheduler.py      (data/audit_logs/scheduler.log)
  4. serve_m10_live.py                  (data/audit_logs/m10_live.log, 127.0.0.1:8765)
  5. caffeinate -i                      (unless --no-caffeinate is passed)
EOF
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            exit 2
            ;;
    esac
done

STARTED_UPSTREAM=0
start_if_absent() {
    local label="$1"
    local pattern="$2"
    local pid_file="$3"
    local log_file="$4"
    local mark_upstream="$5"
    shift 5
    local existing
    existing="$(find_pids_by_pattern "$pattern" | tr '\n' ' ' | xargs || true)"
    if [[ -n "$existing" ]]; then
        echo "[SKIP] $label already running (pid=$existing)"
        printf '%s\n' "${existing%% *}" >"$pid_file"
        return 0
    fi
    cleanup_stale_pidfile "$pid_file"
    spawn_detached "$pid_file" "$log_file" "$@"
    local new_pid
    new_pid="$(tr -d '[:space:]' <"$pid_file")"
    echo "[START] $label started (pid=$new_pid, log=$log_file)"
    if [[ "$mark_upstream" -eq 1 ]]; then
        STARTED_UPSTREAM=1
    fi
    return 0
}

start_if_absent "M3 recorder_daily" "$PATTERN_RECORDER_DAILY" "$PID_RECORDER_DAILY" "$LOG_RECORDER_DAILY" 1 \
    "$PYTHON_BIN" -u scripts/run_passive_book_recorder_daily.py \
    --config configs/passive_book_recorder.example.yaml \
    --rotate-utc 00:05

start_if_absent "M1/M2 p5_producer" "$PATTERN_P5" "$PID_P5" "$LOG_P5" 1 \
    "$PYTHON_BIN" -u scripts/run_live_p5_producer.py \
    --interval-sec 1800

if [[ "$STARTED_UPSTREAM" -eq 1 ]]; then
    sleep 2
fi

start_if_absent "S3-11 scheduler" "$PATTERN_S311" "$PID_S311" "$LOG_S311" 0 \
    "$PYTHON_BIN" -u scripts/run_s311_offline_scheduler.py \
    --active-session \
    --recordings-root data/market_recordings \
    --audit-output-root data/audit_logs \
    --p5-dir data/live_p5 \
    --policy-ledger-path configs/policy_ledger.json \
    --start-from-utc 2026-11-26T14:11:37Z \
    --replay-delay-ms 0 \
    --execute \
    --watch-interval-sec 60 \
    --p1-no-depth-heartbeat-sec 900 \
    --allow-resting-book-fallback \
    --enable-adaptive-event-gate \
    --enable-paper-safety-gate \
    --paper-daily-ledger data/gateway/paper_daily_usage.json \
    --initial-pool-usd 6000 \
    --disable-paper-loss-brakes \
    --enable-p18-matching \
    --enable-m9-settlement

start_if_absent "M10 live_server" "$PATTERN_M10" "$PID_M10" "$LOG_M10" 0 \
    "$PYTHON_BIN" -u scripts/serve_m10_live.py \
    --host 127.0.0.1 \
    --port 8765

if [[ "$USE_CAFFEINATE" -eq 1 ]]; then
    if command -v caffeinate >/dev/null 2>&1; then
        caff_pid="$(read_alive_caffeinate_pid "$PID_CAFFEINATE" || true)"
        if [[ -n "$caff_pid" ]]; then
            echo "[SKIP] caffeinate -i already running (pid=$caff_pid)"
        else
            rm -f "$PID_CAFFEINATE"
            spawn_detached "$PID_CAFFEINATE" "/dev/null" caffeinate -i
            caff_pid="$(tr -d '[:space:]' <"$PID_CAFFEINATE")"
            echo "[START] caffeinate -i started (pid=$caff_pid, idle sleep prevented)"
        fi
    else
        echo "[WARN] caffeinate binary not found; skipping idle-sleep guard" >&2
    fi
fi

sleep 2
echo "=== PAPER Stack Status ==="
for entry in \
    "M3 recorder_daily:$PATTERN_RECORDER_DAILY" \
    "M3 recorder_child:$PATTERN_RECORDER_CHILD" \
    "M1/M2 p5_producer:$PATTERN_P5" \
    "S3-11 scheduler:$PATTERN_S311" \
    "M10 live_server:$PATTERN_M10"; do
    label="${entry%%:*}"
    pat="${entry#*:}"
    pids="$(find_pids_by_pattern "$pat" | tr '\n' ' ' | xargs || true)"
    if [[ -n "$pids" ]]; then
        echo "  [UP]   $label pid=$pids"
    else
        echo "  [DOWN] $label"
    fi
done

if [[ "$USE_CAFFEINATE" -eq 1 ]]; then
    caff_pid="$(read_alive_caffeinate_pid "$PID_CAFFEINATE" || true)"
    if [[ -n "$caff_pid" ]]; then
        echo "  [UP]   caffeinate -i pid=$caff_pid"
    else
        echo "  [DOWN] caffeinate -i"
    fi
fi

if command -v curl >/dev/null 2>&1; then
    http_code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 http://127.0.0.1:8765/ || true)"
    echo "  [HTTP] http://127.0.0.1:8765/ -> ${http_code:-000}"
fi
