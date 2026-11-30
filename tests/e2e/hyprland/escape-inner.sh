#!/bin/bash
# Inside escape.sh's namespaces: tinywl, a private Hyprland, kuwai's Escape bind.
set -u
A="$1"; H="$2"; ROOT="$3"; KUWAI="$4"
export HOME="$W/home" XDG_RUNTIME_DIR="$RUNDIR" XDG_CONFIG_HOME="$W/home/.config" XDG_STATE_HOME="$W/home/.local/state"
export XDG_CACHE_HOME="$W/home/.cache" XDG_DATA_HOME="$W/home/.local/share"
export DBUS_SESSION_BUS_ADDRESS="disabled:" DBUS_SYSTEM_BUS_ADDRESS="unix:path=/nonexistent"
unset WAYLAND_DISPLAY DISPLAY HYPRLAND_INSTANCE_SIGNATURE SWAYSOCK NIRI_SOCKET
mkdir -p "$HOME" "$W/logs" "$W/shim" "$W/daemon" "$W/lua/kuwai" "$RUNDIR/voxtype" "$RUNDIR/kuwai"
R="$W/results.txt"; : > "$R"
say() { echo "$*" | tee -a "$R" >/dev/null; }
RT="$RUNDIR/voxtype"

# `voxtype record cancel` and the rest of the CLI: a log, nothing else.
cat > "$W/shim/voxtype" <<SH
#!/bin/sh
echo "\$*" >> "$W/voxtype-cli.log"
SH
chmod +x "$W/shim/voxtype"
export PATH="$W/shim:$PATH"

# The daemon: a process whose name is voxtype, as kuwai-dictating asks.
cp /usr/bin/sleep "$W/daemon/voxtype"
"$W/daemon/voxtype" 300 &
echo $! > "$RT/pid"

# kuwai.core, the parts voxtype.lua uses; Escape's function is kept for the repl.
cat > "$W/lua/kuwai/core.lua" <<LUA
local K = { home = "$HOME", runtime = "$RUNDIR", bin = "$KUWAI/bin", voxtype_scripts = "$ROOT/libexec/" }
function K.has() return true end
function K.exists(p) local f = io.open(p) if f then f:close() return true end return false end
function K.q(s) return "'" .. s:gsub("'", "'\\\\''") .. "'" end
function K.read_line(p) local f = io.open(p) if not f then return nil end local l = f:read("l") f:close() return l end
function K.bind(keys, _, fn) if keys == "Escape" then kuwai_e2e_escape = fn end end
function K.bind_hold() end
function K.group() end
function K.submap() end
return K
LUA
cat > "$W/hyprland.lua" <<LUA
hl.config({
	xwayland = { enabled = false },
	misc = { disable_hyprland_logo = true, disable_splash_rendering = true },
	ecosystem = { no_update_news = true, no_donation_nag = true },
})
package.path = "$W/lua/?.lua;" .. package.path
dofile("$KUWAI/hypr/kuwai/voxtype.lua")
LUA

SP="$SWAY_PREFIX"
WLR_RENDERER=gles2 WLR_RENDER_DRM_DEVICE=/dev/dri/renderD128 LD_LIBRARY_PATH="$SP/usr/lib" "$H/tinywl/tinywl" >"$W/logs/tinywl.log" 2>&1 &
for i in $(seq 50); do PW=$(ls "$XDG_RUNTIME_DIR" | grep -E '^wayland-[0-9]+$' | head -1); [ -n "$PW" ] && break; sleep 0.1; done
[ -n "${PW:-}" ] || { say "FAIL tinywl did not start"; exit 2; }
WAYLAND_DISPLAY="$PW" HYPRLAND_NO_SD_VARS=1 HYPRLAND_NO_SD_TARGET=1 AQ_DRM_DEVICES=/nonexistent \
  Hyprland -c "$W/hyprland.lua" >"$W/logs/hyprland.log" 2>&1 &
for i in $(seq 100); do SIG=$(ls "$XDG_RUNTIME_DIR/hypr" 2>/dev/null | head -1); [ -n "$SIG" ] && [ -S "$XDG_RUNTIME_DIR/hypr/$SIG/.socket.sock" ] && break; sleep 0.1; done
[ -n "${SIG:-}" ] || { say "FAIL Hyprland did not start"; tail -20 "$W/logs/hyprland.log" >> "$R"; exit 2; }
export HYPRLAND_INSTANCE_SIGNATURE="$SIG"
for i in $(seq 50); do hyprctl -j monitors 2>/dev/null | jq -e 'length > 0' >/dev/null && break; sleep 0.1; done
say "INFO Hyprland $(hyprctl -j version | jq -r .tag) nested in tinywl, private; kuwai's bind from $KUWAI"
say "INFO inside it, os.execute('true') returns $(hyprctl repl 'return tostring(os.execute("true"))')"
[ "$(hyprctl repl 'return type(kuwai_e2e_escape)')" = function ] || { say "FAIL kuwai's voxtype.lua bound no Escape"; tail -20 "$W/logs/hyprland.log" >> "$R"; exit 1; }

esc() { hyprctl repl 'local r = kuwai_e2e_escape(); return type(r) == "table" and "passed" or "taken"'; }
settle() { for i in $(seq 40); do [ -e "$1" ] && return 0; sleep 0.05; done; return 1; }

echo recording > "$RT/state"
rm -f "$RT/cancel_armed" "$RT/cancelled" "$W/voxtype-cli.log"
first=$(esc)
settle "$RT/cancel_armed"
if [ "$first" = taken ] && [ -e "$RT/cancel_armed" ] && [ ! -e "$RT/cancelled" ]; then
  say "PASS one Escape during a take: kept from the app, cancel armed (the pill says Esc again to cancel)"
else
  say "FAIL one Escape during a take: $first, armed=$([ -e "$RT/cancel_armed" ] && echo yes || echo no)"
fi
second=$(esc)
settle "$RT/cancelled"; sleep 0.3
if [ "$second" = taken ] && [ -e "$RT/cancelled" ] && grep -qx 'record cancel' "$W/voxtype-cli.log" 2>/dev/null; then
  say "PASS Escape again within 600 ms: the take is cancelled (voxtype record cancel)"
else
  say "FAIL Escape again: $second, cancelled=$([ -e "$RT/cancelled" ] && echo yes || echo no), cli: $(tr '\n' ';' 2>/dev/null < "$W/voxtype-cli.log")"
fi

echo idle > "$RT/state"
rm -f "$RT/cancel_armed" "$RT/cancelled" "$W/voxtype-cli.log"
r=$(esc)
[ "$r" = passed ] && [ ! -e "$RT/cancel_armed" ] && say "PASS no take: Escape goes to the app" || say "FAIL no take: $r"

echo streaming > "$RT/state"
kill "$(cat "$RT/pid")" 2>/dev/null; sleep 0.2
r=$(esc)
[ "$r" = passed ] && [ ! -e "$RT/cancel_armed" ] && say "PASS a state file left by a dead daemon: Escape goes to the app" || say "FAIL dead daemon: $r"

hyprctl dispatch 'hl.dsp.exit()' >/dev/null 2>&1
exit 0
