#!/bin/bash
# Escape twice cancels a take, in a real Hyprland: kuwai's Escape bind (its
# hypr/kuwai/voxtype.lua) loaded into a private Hyprland 0.57 nested in tinywl,
# with shuush's real voxtype-cancel.sh behind it and a stand-in daemon.
#
#   tests/e2e/hyprland/escape.sh [KUWAI_ROOT]     (default ~/Projects/rice)
#
# Hyprland reaps the processes it starts, so os.execute never has a status
# inside it (nil, "No child processes"): a bind that asked os.execute whether
# a take was on let every Escape through. The bind's function is called inside
# the compositor's own Lua (hyprctl repl), where that is true; nothing is typed
# and nothing reaches the desktop's session (user, pid and net namespaces, a
# private runtime dir, no D-Bus, no DRM device). Run tests/e2e/hyprland/run.sh
# once first: it builds tinywl.
set -u
A="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$A/../../.." && pwd)"
KUWAI="${1:-${KUWAI_ROOT:-$HOME/Projects/rice}}"
H="${XDG_CACHE_HOME:-$HOME/.cache}/shuush-e2e/hyprland"
SP="${XDG_CACHE_HOME:-$HOME/.cache}/shuush-e2e/sway-prefix"
[ -x "$H/tinywl/tinywl" ] || { echo "run tests/e2e/hyprland/run.sh once first (it builds tinywl)" >&2; exit 2; }
[ -f "$KUWAI/hypr/kuwai/voxtype.lua" ] && [ -x "$KUWAI/bin/kuwai-dictating" ] || { echo "no kuwai at $KUWAI" >&2; exit 2; }
W=$(mktemp -d "${TMPDIR:-/tmp}/shuush-esc.XXXXXX"); chmod 700 "$W"
RUNDIR=$(mktemp -d /tmp/shuush-esc-run.XXXXXX); chmod 700 "$RUNDIR"
env RUNDIR="$RUNDIR" SWAY_PREFIX="$SP" W="$W" \
  unshare --user --map-current-user --keep-caps --net --pid --fork --mount-proc \
  sh -c 'ip link set lo up 2>/dev/null; exec setpriv --inh-caps=-all --ambient-caps=-all timeout -k 5 120 bash "$@"' sh \
  "$A/escape-inner.sh" "$A" "$H" "$ROOT" "$KUWAI"
rc=$?
cat "$W/results.txt" 2>/dev/null
grep -q '^FAIL' "$W/results.txt" 2>/dev/null && rc=1
rm -rf "$RUNDIR"
[ "${KEEP:-0}" = 1 ] && echo "kept: $W" || rm -rf "$W"
exit $rc
