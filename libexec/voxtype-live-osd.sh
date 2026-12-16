#!/usr/bin/env bash
# voxtype-live-osd — session bookkeeping for the OSD pill and Waybar widget.
#
# Owns four things, driven by the daemon's one-word state file:
#   - cloud warm      keeps an upstream TLS connection ready during a take
#   - session_start   epoch ms of recording start (OSD clock + Waybar tooltip);
#                     the fallback for voxtype's own recording.json
#   - live_text       cleared at session start and at idle; the text itself is
#                     written by voxtype-postprocess.sh (it receives the raw
#                     transcript on stdin) — no journal scraping anymore
#   - idle inhibitor  `systemd-inhibit --what=idle` while not idle; hypridle
#                     honours it, so long dictations don't dim/lock the screen
#
# History: this used to tail `journalctl -f` per session. Killing the tail's
# subshell orphaned the journalctl|while pipeline, and every orphan kept
# writing its stale accumulated text into live_text — the "previous
# transcription shows up in the pill" bug (12 orphans found 2026-10-10).

set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RT="${XDG_RUNTIME_DIR:-/run/user/$UID}/voxtype"
CONF="${XDG_CONFIG_HOME:-$HOME/.config}/voxtype"
STATE="$RT/state"
LIVE="$RT/live_text"
SESSION_START="$RT/session_start"
POLL=0.1

INHIBIT_PID=""
INOTIFY_PID=""
ACTIVE=""

# Reload the provider order per take so changes in Studio apply at once.
warm_cloud() {
  PP_ORDER="local"
  PP_LOCAL_URL="${SHUUSH_LOCAL_URL:-http://127.0.0.1:11434}"
  PP_LOCAL_MODEL="hf.co/superwhisper/s1-mini-GGUF:Q4_K_M"
  PP_LOCAL_NUM_GPU="0"
  PP_LOCAL_KEEP_ALIVE=""
  # shellcheck source=/dev/null
  [ -f "$CONF/postprocess.env" ] && . "$CONF/postprocess.env"
  # The cleanup's route policy: local first unless PP_ROUTE_POLICY=order, and
  # nothing but local with PP_OFFLINE=1 (voxtype-postprocess.sh route_policy).
  local offline=0 first
  case "${PP_OFFLINE:-0}" in 1|on|true|yes) offline=1 ;; esac
  if [ "$offline" = 1 ]; then
    case " $PP_ORDER " in *" local "*) PP_ORDER=local ;; *) PP_ORDER="" ;; esac
  fi
  first=${PP_ORDER%% *}
  if [ "${PP_ROUTE_POLICY:-local-first}" != order ] && [[ " $PP_ORDER " == *" local "* ]]; then
    first=local
  fi
  # Load the local model while the user speaks only when local is first, with
  # the options the take's own call sends (shuush_speed.local_load: the same
  # context and placement, keep_alive matched to voxtype's idle_unload_secs),
  # so the take finds it loaded as it will ask for it and nothing reloads.
  case "$first" in
    local)
      if [[ "$PP_LOCAL_URL" =~ ^http://(127\.0\.0\.1|\[::1\]|localhost)(:[0-9]+)?$ ]] \
         && [[ "${PP_LOCAL_MODEL,,}" != *-cloud && "${PP_LOCAL_MODEL,,}" != *:cloud ]]; then
        { PP_LOCAL_NUM_GPU="${PP_LOCAL_NUM_GPU:-0}" PP_LOCAL_KEEP_ALIVE="${PP_LOCAL_KEEP_ALIVE:-}" \
            python3 -I "$SCRIPT_DIR/shuush_speed.py" prewarm-body "$PP_LOCAL_MODEL" \
          | curl -fsS --noproxy '*' --connect-timeout 0.2 --max-time 15 "$PP_LOCAL_URL/api/generate" \
              -H "Content-Type: application/json" --data-binary @-; } >/dev/null 2>&1 &
      fi
      ;;
  esac
  # Groq: open/refresh the proxy's keep-alive TLS connection while the user talks
  # only when a cloud provider is configured in PP_ORDER.
  local also=""
  case " $PP_ORDER " in *" openrouter "*) also="&also=openrouter" ;; esac
  case " $PP_ORDER " in *" groq "*|*" groq2 "*|*" openrouter "*)
    { curl -fsS --max-time 5 "http://127.0.0.1:11435/warm?hold=900$also" \
        || curl -fsS --max-time 5 http://127.0.0.1:11435/warm; } >/dev/null 2>&1 & ;;
  esac

}

inhibit_on() {
  [ -n "$INHIBIT_PID" ] && kill -0 "$INHIBIT_PID" 2>/dev/null && return
  command -v systemd-inhibit >/dev/null 2>&1 || return 0
  systemd-inhibit --what=idle --who=voxtype --why="Dictation in progress" \
    --mode=block sleep infinity >/dev/null 2>&1 &
  INHIBIT_PID=$!
}
inhibit_off() {
  [ -n "$INHIBIT_PID" ] && kill "$INHIBIT_PID" 2>/dev/null
  INHIBIT_PID=""
}

cleanup() {
  [ -n "$INOTIFY_PID" ] && kill "$INOTIFY_PID" 2>/dev/null || true
  inhibit_off
  : > "$LIVE"
  exit 0
}
trap cleanup TERM INT

handle_state() {
  local state
  if [ -r "$STATE" ]; then IFS= read -r state < "$STATE" || true; else state=idle; fi
  case "$state" in
    "")
      ;;   # torn read during the daemon's rewrite — not a state change
    recording|streaming|transcribing)
      if [ -z "$ACTIVE" ]; then
        ACTIVE=1
        : > "$LIVE"                       # never show the last session's text
        date +%s%3N > "$SESSION_START"
        warm_cloud
      fi
      inhibit_on
      ;;
    *)
      if [ -n "$ACTIVE" ]; then
        ACTIVE=""
        : > "$LIVE"
        curl -fsS --max-time 2 "http://127.0.0.1:11435/warm?hold=0" >/dev/null 2>&1 &
      fi
      inhibit_off
      ;;
  esac
}

poll_loop() {
  # Fallback 10 Hz poll without a process per tick when inotifywait is absent:
  # bash's own read handles both reading the state file and the timed wait.
  exec {TICK}<> <(:)
  while true; do
    handle_state
    read -r -t "$POLL" -u "$TICK" _ || true
  done
}

mkdir -p "$RT"
: > "$LIVE"

handle_state

# Prefer kernel inotify on $RT (watching the directory survives atomic renames
# of $STATE and works even before $STATE exists) with zero idle wakeups.
if [ "${VOXTYPE_OSD_POLL:-0}" != 1 ] && command -v inotifywait >/dev/null 2>&1; then
  coproc INOT { inotifywait -m -q -e close_write,moved_to,create,delete --format '%f' "$RT" 2>/dev/null; }
  INOTIFY_PID=$INOT_PID
  while IFS= read -r fname <&"${INOT[0]}"; do
    [ "$fname" = "state" ] && handle_state
  done
  INOTIFY_PID=""
fi

poll_loop
