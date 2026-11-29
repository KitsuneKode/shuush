#!/bin/bash
# Runs inside private user/pid/net namespaces (run.sh): its own runtime dir, no D-Bus, no DRM
# device, nothing of the live display. tinywl is the parent; Hyprland runs nested in it.
set -u
A="$1"; H="$2"; DO="$3"
W="${HYPR_WORLD:-$H/world}"
export HOME="$W/home" XDG_RUNTIME_DIR="$RUNDIR" XDG_CONFIG_HOME="$W/home/.config" XDG_STATE_HOME="$W/home/.local/state"
export XDG_CACHE_HOME="$W/home/.cache" XDG_DATA_HOME="$W/home/.local/share"
export DBUS_SESSION_BUS_ADDRESS="disabled:" DBUS_SYSTEM_BUS_ADDRESS="unix:path=/nonexistent"
unset WAYLAND_DISPLAY DISPLAY HYPRLAND_INSTANCE_SIGNATURE SWAYSOCK NIRI_SOCKET
LOG="$W/logs"; R="$W/results.txt"
say() { echo "$*" | tee -a "$R"; }
SP="${SWAY_PREFIX}"
WLR_RENDERER=gles2 WLR_RENDER_DRM_DEVICE=/dev/dri/renderD128 LD_LIBRARY_PATH="$SP/usr/lib" "$H/tinywl/tinywl" >"$LOG/tinywl.log" 2>&1 &
for i in $(seq 50); do PW=$(ls "$XDG_RUNTIME_DIR" | grep -E '^wayland-[0-9]+$' | head -1); [ -n "$PW" ] && break; sleep 0.1; done
[ -n "${PW:-}" ] || { say "FAIL tinywl did not start"; tail -20 "$LOG/tinywl.log"; exit 2; }
say "tinywl (wlroots 0.20 headless, xdg-shell v6, private) on $PW"
WAYLAND_DISPLAY="$PW" HYPRLAND_NO_SD_VARS=1 HYPRLAND_NO_SD_TARGET=1 AQ_DRM_DEVICES=/nonexistent \
  Hyprland -c "$A/hyprland.lua" >"$LOG/hyprland.log" 2>&1 &
for i in $(seq 100); do SIG=$(ls "$XDG_RUNTIME_DIR/hypr" 2>/dev/null | head -1); [ -n "$SIG" ] && [ -S "$XDG_RUNTIME_DIR/hypr/$SIG/.socket.sock" ] && break; sleep 0.1; done
[ -n "${SIG:-}" ] || { say "FAIL Hyprland did not start"; tail -30 "$LOG/hyprland.log"; exit 2; }
export HYPRLAND_INSTANCE_SIGNATURE="$SIG"
for i in $(seq 50); do hyprctl -j monitors 2>/dev/null | jq -e 'length > 0' >/dev/null && break; sleep 0.1; done
WL=$(ls "$XDG_RUNTIME_DIR" | grep -E '^wayland-[0-9]+$' | grep -vx "$PW" | head -1)
say "Hyprland $(hyprctl -j version | jq -r .tag) nested in tinywl, private: $SIG on $WL, monitors $(hyprctl -j monitors | jq length)"
export WAYLAND_DISPLAY="$WL"
say "keyboards in the world: $(hyprctl -j devices | jq -c "[.keyboards[].name]")"

addr_of() { hyprctl -j clients | jq -r --arg c "$1" '[.[] | select(.class == $c)][0].address // empty'; }
title_of() { hyprctl -j clients | jq -r --arg a "$1" '.[] | select(.address == $a) | .title'; }
wait_win() { for i in $(seq 300); do a=$(addr_of "$1"); [ -n "$a" ] && { echo "$a"; return 0; }; sleep 0.1; done; return 1; }
wait_title() { for i in $(seq 100); do t=$(title_of "$1"); case "$t" in *"$2"*) return 0;; esac; sleep 0.1; done; return 1; }
focus() { hyprctl dispatch "hl.dsp.focus({ window = 'address:$1' })" >/dev/null; sleep 0.3; }
RT="$XDG_RUNTIME_DIR/voxtype"; mkdir -p "$RT"
tap_into() {  # address class -> the real shuush do tap, with a take bound to that window
  local t; t=$(date +%s%N); mkdir -p "$RT/takes/$t"
  printf '{"address":"%s","class":"%s","title":"x","pid":1}' "$1" "$2" > "$RT/takes/$t/target_window"
  echo delivered > "$RT/takes/$t/disposition"
  echo "$t" > "$RT/current_capture"; echo idle > "$RT/state"
  python3 -I "$DO" tap >/dev/null 2>&1
  jq -r '.result' "$RT/do.json"
}
check() {  # name class
  local name="$1" cls="$2" a other r
  a=$(wait_win "$cls") || { say "FAIL $name: no window"; return; }
  wait_title "$a" READY || { say "FAIL $name: never ready (title: $(title_of "$a"))"; return; }
  focus "$a"; sleep 1
  r=$(tap_into "$a" "$cls")
  if wait_title "$a" "ENTER 1"; then say "PASS $name: tap -> $r, the window saw Enter (title: $(title_of "$a"))"; else say "FAIL $name: tap -> $r, title still: $(title_of "$a")"; fi
  r=$(tap_into "$a" "$cls")
  if wait_title "$a" "ENTER 2"; then say "PASS $name: a second tap -> $r, Enter again (title: $(title_of "$a"))"; else say "FAIL $name: second tap -> $r, title: $(title_of "$a")"; fi
}

kitty --class probe-kitty -o confirm_os_window_close=0 python3 "$A/term.py" >"$LOG/kitty.log" 2>&1 &
check kitty probe-kitty
MOZ_ENABLE_WAYLAND=1 zen-browser --no-remote --profile "$W/zen" "file://$A/page.html" >"$LOG/zen.log" 2>&1 &
ZCLS=""; for i in $(seq 300); do ZCLS=$(hyprctl -j clients | jq -r '[.[] | select(.class | test("zen"; "i"))][0].class // empty'); [ -n "$ZCLS" ] && break; sleep 0.1; done
[ -n "$ZCLS" ] && check "Zen ($ZCLS)" "$ZCLS" || say "FAIL Zen: no window ($(tail -3 "$LOG/zen.log" | tr '\n' ' '))"
PROBE_PAGE="$A/page.html" "$H/electron/t3code" --no-sandbox --ozone-platform=wayland --enable-features=UseOzonePlatform \
  --user-data-dir="$W/electron-data" >"$LOG/electron.log" 2>&1 &
ECLS=""; for i in $(seq 300); do ECLS=$(hyprctl -j clients | jq -r '[.[] | select(.title == "READY" and (.class | test("kitty|zen"; "i") | not))][0].class // empty'); [ -n "$ECLS" ] && break; sleep 0.1; done
[ -n "$ECLS" ] && check "Electron, T3 Code's build ($ECLS)" "$ECLS" || say "FAIL Electron: no window ($(tail -3 "$LOG/electron.log" | tr '\n' ' '))"

# The refusals: focus elsewhere, then a window that is gone.
K=$(addr_of probe-kitty); Z=$(addr_of "$ZCLS")
if [ -n "$K" ] && [ -n "$Z" ]; then
  focus "$K"; before=$(title_of "$Z")
  r=$(tap_into "$Z" "$ZCLS"); sleep 0.5
  [ "$r" = moved ] && [ "$(title_of "$Z")" = "$before" ] && say "PASS moved: the take's window lost focus -> $r, nothing sent ($before)" || say "FAIL moved: $r, title $(title_of "$Z")"
  kbefore=$(title_of "$K")
  r=$(tap_into "0xdead00" "$ZCLS"); sleep 0.5
  [ "$r" = gone ] && [ "$(title_of "$K")" = "$kbefore" ] && say "PASS gone: the take's window closed -> $r, nothing sent anywhere" || say "FAIL gone: $r"
  # For phase 2: send_shortcut to a window that is NOT focused (the tap never does this).
  focus "$K"; zb=$(title_of "$Z")
  hyprctl dispatch "hl.dsp.send_shortcut({ mods = '', key = 'Return', window = 'address:$Z' })" >/dev/null; sleep 0.8
  say "INFO unfocused send_shortcut into Zen: title $zb -> $(title_of "$Z"); focus stayed on $( [ "$(hyprctl -j activewindow | jq -r .address)" = "$K" ] && echo kitty || echo another window)"
  E=$(addr_of "$ECLS")
  if [ -n "$E" ]; then
    focus "$K"; eb=$(title_of "$E")
    hyprctl dispatch "hl.dsp.send_shortcut({ mods = '', key = 'Return', window = 'address:$E' })" >/dev/null; sleep 0.8
    say "INFO unfocused send_shortcut into Electron: title $eb -> $(title_of "$E")"
  fi
fi
[ "${HYPR_COMMANDS:-1}" = 1 ] && . "$A/commands.sh"
hyprctl dispatch 'hl.dsp.exit()' >/dev/null 2>&1
exit 0
