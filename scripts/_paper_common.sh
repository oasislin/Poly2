#!/usr/bin/env bash
# Shared process-control helpers for PAPER operational start/stop scripts.

if [[ -z "${PAPER_COMMON_LOADED:-}" ]]; then
    PAPER_COMMON_LOADED=1
else
    return 0
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [[ -x "/opt/miniconda3/bin/python3" ]]; then
    PYTHON_BIN="/opt/miniconda3/bin/python3"
else
    PYTHON_BIN="$(command -v python3)"
fi

PATTERN_RECORDER_DAILY="scripts/run_passive_book_recorder_daily.py"
PATTERN_RECORDER_CHILD="scripts/run_passive_book_recorder.py"
PATTERN_P5="scripts/run_live_p5_producer.py"
PATTERN_S311="scripts/run_s311_offline_scheduler.py"
PATTERN_M10="scripts/serve_m10_live.py"

PID_RECORDER_DAILY="$ROOT_DIR/logs/market_recorder/daily_supervisor.pid"
PID_P5="$ROOT_DIR/data/live_p5/live_p5_producer.pid"
PID_S311="$ROOT_DIR/data/audit_logs/offline_scheduler.pid"
PID_M10="$ROOT_DIR/data/audit_logs/m10_live.pid"
PID_CAFFEINATE="$ROOT_DIR/data/audit_logs/paper_caffeinate.pid"

LOG_RECORDER_DAILY="$ROOT_DIR/logs/market_recorder/daily_supervisor.log"
LOG_P5="$ROOT_DIR/data/live_p5/producer.log"
LOG_S311="$ROOT_DIR/data/audit_logs/scheduler.log"
LOG_M10="$ROOT_DIR/data/audit_logs/m10_live.log"

find_pids_by_pattern() {
    local pattern="$1"
    [[ -n "$pattern" ]] || return 1
    ps -axo pid=,command= | PAT="$pattern" ME="$$" awk '
        length(ENVIRON["PAT"]) > 0 && $1 != ENVIRON["ME"] && index($0, ENVIRON["PAT"]) > 0 { print $1 }
    '
}

is_pid_alive() {
    local pid="$1"
    [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null
}

read_alive_caffeinate_pid() {
    local pid_file="$1"
    [[ -f "$pid_file" ]] || return 1
    local pid
    pid="$(tr -d '[:space:]' <"$pid_file" 2>/dev/null || true)"
    is_pid_alive "$pid" || return 1
    local comm
    comm="$(ps -p "$pid" -o comm= 2>/dev/null || true)"
    [[ "$(basename "$comm")" == "caffeinate" ]] || return 1
    printf '%s\n' "$pid"
}

spawn_detached() {
    local pid_file="$1"
    local log_file="$2"
    shift 2
    mkdir -p "$(dirname "$pid_file")"
    if [[ "$log_file" != "/dev/null" ]]; then
        mkdir -p "$(dirname "$log_file")"
    fi
    (
        cd "$ROOT_DIR"
        nohup "$@" </dev/null >>"$log_file" 2>&1 &
        printf '%s\n' "$!" >"$pid_file"
    )
}

wait_pids_exit() {
    local timeout_sec="$1"
    shift
    local pids=("$@")
    local steps=$(( timeout_sec * 2 ))
    local i alive pid
    for (( i = 0; i < steps; i++ )); do
        alive=0
        for pid in "${pids[@]}"; do
            if is_pid_alive "$pid"; then
                alive=1
                break
            fi
        done
        if [[ "$alive" -eq 0 ]]; then
            return 0
        fi
        sleep 0.5
    done
    return 1
}

stop_pattern_graceful() {
    local label="$1"
    local pattern="$2"
    local timeout_sec="$3"
    local pids_str
    pids_str="$(find_pids_by_pattern "$pattern")"
    if [[ -z "$pids_str" ]]; then
        echo "[OK]   $label: not running"
        return 0
    fi
    local pids=()
    local pid
    while IFS= read -r pid; do
        [[ -n "$pid" ]] && pids+=("$pid")
    done <<<"$pids_str"

    echo "[STOP] $label: sending SIGTERM to PID(s): ${pids[*]}"
    for pid in "${pids[@]}"; do
        kill -TERM "$pid" 2>/dev/null || true
    done

    if wait_pids_exit "$timeout_sec" "${pids[@]}"; then
        echo "[OK]   $label: stopped gracefully"
        return 0
    fi
    echo "[ERR]  $label: still alive after ${timeout_sec}s: ${pids[*]}" >&2
    return 1
}

cleanup_stale_pidfile() {
    local pid_file="$1"
    [[ -f "$pid_file" ]] || return 0
    local pid
    pid="$(tr -d '[:space:]' <"$pid_file" 2>/dev/null || true)"
    if ! is_pid_alive "$pid"; then
        rm -f "$pid_file"
    fi
}
