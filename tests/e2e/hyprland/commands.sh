# Sourced by inner.sh once the Do tap checks are done. The command take end to end inside the
# private Hyprland: a real daemon (a copy of the fork's) hears synthetic speech from a private
# null microphone through the fake transcriber, and `shuush do press|release` (what kuwai's F10
# bind runs) does what was said, by window, in kitty, Zen and Electron. Each target prints the
# keys it receives in its title (K ...) and how many characters it holds or was typed (V n).
E2EDIR="$(cd "$A/.." && pwd)"
. "$E2EDIR/lib/env.sh"; . "$E2EDIR/lib/daemon.sh"; . "$E2EDIR/lib/take.sh"
E2E_ROOT="$W/cmd"; E2E_RUN="$XDG_RUNTIME_DIR"; E2E_HOME="$HOME"; E2E_BIN="$E2E_ROOT/bin"; E2E_LOGS="$W/logs/cmd"
E2E_PREFIX="$E2E_ROOT/shuush"; E2E_PIDS="$E2E_ROOT/pids"; E2E_RT_VOX="$E2E_RUN/voxtype"
E2E_VOXTYPE_SRC="${E2E_VOXTYPE_BIN:-$REAL_HOME/.local/lib/voxtype-fork/voxtype}"
export E2E_ROOT E2E_RT_VOX
rm -rf "$E2E_ROOT" "$E2E_RT_VOX" "$E2E_LOGS"; mkdir -p "$E2E_BIN" "$E2E_LOGS" "$E2E_ROOT/wav" "$E2E_ROOT/pages"; : > "$E2E_PIDS"
: > "$E2E_LOGS/wtype.argv"; DO_TIMES="$E2E_ROOT/times"; : > "$DO_TIMES"
e2e_mkenv() {
    E2E_ENV=(env -i "PATH=$E2E_BIN:/usr/bin:/bin" "HOME=$E2E_HOME" "XDG_RUNTIME_DIR=$E2E_RUN"
        "XDG_CONFIG_HOME=$E2E_HOME/.config" "XDG_DATA_HOME=$E2E_HOME/.local/share" "XDG_STATE_HOME=$E2E_HOME/.local/state"
        "XDG_CACHE_HOME=$E2E_HOME/.cache" "XDG_SESSION_TYPE=wayland" "XDG_CURRENT_DESKTOP=Hyprland"
        "WAYLAND_DISPLAY=$WL" "HYPRLAND_INSTANCE_SIGNATURE=$SIG"
        "DBUS_SESSION_BUS_ADDRESS=unix:path=$E2E_RUN/bus" "PULSE_SERVER=unix:$E2E_RUN/pulse/native"
        "LANG=C.UTF-8" "LC_ALL=C.UTF-8" "TERM=xterm-256color" "KUWAI_SHELL=/nonexistent"
        "SHUUSH_PREFIX=$E2E_PREFIX" "SHUUSH_BIN_DIR=$E2E_BIN" "SHUUSH_DO_ADAPTER=hyprland" "E2E=1"
        "SHUUSH_AGENTS_BIN=$E2E_ROOT/kuwai/bin/kuwai-agents")
}
ok() { if [ "$2" = "$3" ]; then say "PASS $1 ($3)"; else say "FAIL $1: want [$2] got [$3]"; fi; }
k_of() { title_of "$1" | sed -n 's/.* · K \(.*\) · V .*/\1/p'; }
v_of() { title_of "$1" | sed -n 's/.* · V \([0-9]*\).*/\1/p'; }
last_k() { k_of "$1" | awk '{print $NF}'; }
active() { hyprctl -j activewindow | jq -r .address; }

cp "$E2E_VOXTYPE_SRC" "$E2E_BIN/voxtype" || { say "FAIL commands: no voxtype to copy ($E2E_VOXTYPE_SRC)"; return 0; }
printf '#!/bin/sh\nprintf "%%s\\n" "$*" >> "%s/wtype.argv"\nexec %s "$@"\n' "$E2E_LOGS" "$(command -v wtype)" > "$E2E_BIN/wtype"; chmod +x "$E2E_BIN/wtype"
printf '#!/bin/sh\nexit 0\n' > "$E2E_BIN/notify-send"; chmod +x "$E2E_BIN/notify-send"
e2e_mkenv
e2e_spawn dbus dbus-daemon --session --address="unix:path=$E2E_RUN/bus" --nofork --nopidfile
e2e_wait "dbus" 5 test -S "$E2E_RUN/bus" || { say "FAIL commands: private dbus"; return 0; }
cp "$E2EDIR/apps/"* "$E2E_ROOT/pages/" 2>/dev/null
e2e_spawn fake python3 -I "$E2EDIR/fake_services.py" --port-file "$E2E_ROOT/port" --pages "$E2E_ROOT/pages"
e2e_wait "fake services" 5 test -s "$E2E_ROOT/port" || { say "FAIL commands: fake services"; return 0; }
E2E_PORT="$(cat "$E2E_ROOT/port")"; FAKE="http://127.0.0.1:$E2E_PORT"; export E2E_PORT FAKE
mkdir -p "$E2E_HOME/.config/wireplumber/wireplumber.conf.d"
cat > "$E2E_HOME/.config/wireplumber/wireplumber.conf.d/90-e2e.conf" <<'CONF'
wireplumber.profiles = { main = { monitor.alsa = disabled, monitor.alsa-midi = disabled, monitor.bluez = disabled, monitor.bluez-midi = disabled, monitor.v4l2 = disabled, monitor.libcamera = disabled } }
CONF
e2e_spawn pipewire pipewire
e2e_wait "pipewire" 8 test -S "$E2E_RUN/pipewire-0" || { say "FAIL commands: private pipewire"; return 0; }
e2e_spawn wireplumber wireplumber
e2e_spawn pipewire-pulse pipewire-pulse
e2e_wait "pulse" 8 test -S "$E2E_RUN/pulse/native" || { say "FAIL commands: private pipewire-pulse"; return 0; }
e2e_env pactl load-module module-null-sink sink_name=e2e_mic >/dev/null && e2e_env pactl set-default-sink e2e_mic && e2e_env pactl set-default-source e2e_mic.monitor
others=$(e2e_env pactl list short sinks | grep -vc e2e_mic || true)
[ "$others" = 0 ] || { say "FAIL commands: the private audio server sees other sinks; refusing to go on"; return 0; }
e2e_env bash "$E2E_REPO/install.sh" > "$E2E_LOGS/install.log" 2>&1 || { say "FAIL commands: install.sh"; return 0; }
ln -sf "$E2E_PREFIX/bin/shuush" "$E2E_BIN/shuush"
daemon_defaults; DAEMON_PRE_TYPE_MS=0
daemon_start || { say "FAIL commands: the daemon did not start ($(tail -3 "$E2E_LOGS"/voxtype-*.log | tr '\n' ' '))"; return 0; }
say "INFO commands: daemon $(e2e_env voxtype --version) with [profiles.do] $(grep -c 'profiles.do' "$E2E_HOME/.config/voxtype/config.toml") in its config, private pipewire null mic, fake transcriber on $E2E_PORT"

K=$(addr_of probe-kitty); Z=$(addr_of "$ZCLS"); E=$(addr_of "$ECLS")
cmd() {  # address words: focus it, hold Do, say the words, let go
    focus "$1"; sleep 0.2
    do_hold "$2"; sleep 0.5
}
cmd "$K" "send";                     ok "kitty: send is Enter" Enter "$(last_k "$K")"
cmd "$K" "Press Escape.";            ok "kitty: press escape" Esc "$(last_k "$K")"
cmd "$K" "press tab";                ok "kitty: press tab" Tab "$(last_k "$K")"
cmd "$K" "Press Shift-Tab.";         ok "kitty: press shift tab" S-Tab "$(last_k "$K")"
cmd "$K" "press up three times";     ok "kitty: press up three times" "Up Up Up" "$(k_of "$K" | awk '{print $(NF-2), $(NF-1), $NF}')"
cmd "$K" "press left";               ok "kitty: press left" Left "$(last_k "$K")"
cmd "$K" "delete last word";         ok "kitty: delete last word is the terminal's Ctrl+W" C-w "$(last_k "$K")"
before=$(k_of "$K")
cmd "$K" "new line";                 ok "kitty: new line at a shell is refused (kitty's legacy Shift+Enter is Enter)" "not|$before" "$(do_res)|$(k_of "$K")"
before=$(k_of "$K")
cmd "$K" "press control c";          ok "kitty: Ctrl+C asks first" "ask|$before" "$(do_res)|$(k_of "$K")"
e2e_env shuush do tap >/dev/null 2>&1; sleep 0.4
ok "kitty: a tap does not confirm Ctrl+C" "not|$before" "$(do_res)|$(k_of "$K")"
cmd "$K" "yes";                      ok "kitty: a spoken yes confirms Ctrl+C" C-c "$(last_k "$K")"
ok "kitty: no command's words were typed" 0 "$(v_of "$K")"

for T in Z E; do
    a=${!T}; nm=$([ "$T" = Z ] && echo Zen || echo Electron)
    [ -n "$a" ] || { say "FAIL $nm: no window for the commands"; continue; }
    v0=$(v_of "$a")
    cmd "$a" "send";                 ok "$nm: send is Enter" Enter "$(last_k "$a")"
    cmd "$a" "Press Escape.";        ok "$nm: press escape" Escape "$(last_k "$a")"
    cmd "$a" "new line";             ok "$nm: new line is Shift+Enter" S-Enter "$(last_k "$a")"
    cmd "$a" "press down";           ok "$nm: press down" ArrowDown "$(last_k "$a")"
    cmd "$a" "select all";           ok "$nm: select all" C-a "$(last_k "$a")"
    cmd "$a" "copy that";            ok "$nm: copy that" C-c "$(last_k "$a")"
    cmd "$a" "press end";            ok "$nm: press end" End "$(last_k "$a")"
    cmd "$a" "paste";                ok "$nm: paste doubles the field" "C-v|$(( v0 * 2 ))" "$(last_k "$a")|$(v_of "$a")"
    cmd "$a" "delete last word";     ok "$nm: delete last word" C-Backspace "$(last_k "$a")"
    vd=$(v_of "$a"); [ "$vd" -lt "$(( v0 * 2 ))" ] && say "PASS $nm: the word is gone ($(( v0 * 2 )) -> $vd)" || say "FAIL $nm: delete last word left $vd"
    cmd "$a" "undo";                 ok "$nm: undo" C-z "$(last_k "$a")"
    cmd "$a" "scroll down";          ok "$nm: scroll down" PageDown "$(last_k "$a")"
    cmd "$a" "press tab";            ok "$nm: press tab moves on to the button" "Tab|out" "$(last_k "$a")|$(title_of "$a" | sed -n 's/.* · \(in\|out\).*/\1/p')"
    cmd "$a" "press shift tab";      ok "$nm: press shift tab comes back to the field" "S-Tab|in" "$(last_k "$a")|$(title_of "$a" | sed -n 's/.* · \(in\|out\).*/\1/p')"
done

# The target is fixed at the press: focus moves while speaking, the keys still go to the window it was.
focus "$Z"; sleep 0.2
kb=$(title_of "$K"); ctl '{"stt":{"clear":true}}'; stt_queue "press escape"
e2e_env shuush do press >/dev/null 2>&1
e2e_wait "the command take" 6 bash -c "[ \"\$(jq -r .result '$E2E_RT_VOX/do.json')\" = listening ] && [ \"\$(cat '$E2E_RT_VOX/state')\" != idle ]"
zk=$(k_of "$Z")
focus "$K"
mic_play "$(take_wav "press escape" 330)"; mic_wait; sleep 0.15
e2e_env shuush do release >/dev/null 2>&1; sleep 0.5
ok "focus moved during the take: nothing pressed, a card names Zen and asks" "ask|true|$zk|$kb" \
    "$(do_res)|$(jq -r .voice "$RT/do.json")|$(k_of "$Z")|$(title_of "$K")"
cmd "$K" "yes"
ok "yes: Escape went to Zen, by window" "Escape|$kb" "$(last_k "$Z")|$(title_of "$K")"
ok "focus moved during the take: focus stayed where it was moved" "$K" "$(active)"

# Windows by name, workspaces, the next window.
cmd "$K" "Go to Zen.";               ok "go to zen" "$Z|Go to Zen" "$(active)|$(do_say)"
cmd "$Z" "go to kitty";              ok "go to kitty" "$K|Go to kitty" "$(active)|$(do_say)"
[ -n "$E" ] && { cmd "$K" "go to enter probe"; ok "go to the Electron window by its app name" "$E" "$(active)"; }
cmd "$K" "workspace three";          ok "workspace 3" "3" "$(hyprctl -j activeworkspace | jq -r .id)"
do_hold "workspace one"; sleep 0.5;  ok "workspace 1" "1" "$(hyprctl -j activeworkspace | jq -r .id)"
cmd "$K" "next window";              n1=$(active); [ "$n1" != "$K" ] && [ -n "$n1" ] && say "PASS next window: kitty -> $(hyprctl -j clients | jq -r --arg a "$n1" '.[]|select(.address==$a)|.class') ($(do_say))" || say "FAIL next window: $n1"
cmd "$n1" "previous window";         ok "previous window comes back" "$K" "$(active)"

# A miss, and nothing heard: nothing anywhere.
snap() { printf '%s|%s|%s' "$(title_of "$K")" "$(title_of "$Z")" "$(title_of "$E")"; }
s0=$(snap); w0=$(wtype_lines)
cmd "$K" "send this to the team tomorrow"
ok "a miss does nothing in any window" "miss|$s0" "$(do_res)|$(snap)"
cmd "$K" ""
ok "nothing heard does nothing" "nothing|$s0" "$(do_res)|$(snap)"
ok "no command ever called wtype" "$w0" "$(wtype_lines)"

# Close asks first.
kitty --class probe-close -o confirm_os_window_close=0 python3 "$A/term.py" >"$LOG/kitty-close.log" 2>&1 &
C=$(wait_win probe-close)
cmd "$C" "close window";             ok "close asks first" "ask|Close Probe close?|$C" "$(do_res)|$(do_say)|$(addr_of probe-close)"
e2e_env shuush do tap >/dev/null 2>&1; sleep 0.4
ok "a tap on Do does not close it" "not|$C" "$(do_res)|$(addr_of probe-close)"
cmd "$C" "yes";                      sleep 0.8
ok "a spoken yes closes it" "did|" "$(do_res)|$(addr_of probe-close)"

# How long from the key's release to the thing done (the fake transcriber answers at once:
# this is the daemon's stop and release tail, the file hand-over and the router).
jq -r 'select(.result=="hearing" or .result=="did" or .result=="ask" or .result=="miss" or .result=="nothing" or .result=="not") | "\(.at_ms) \(.result)"' \
    "$E2E_HOME/.local/state/shuush/do.jsonl" >/dev/null 2>&1
grep -h '"result"' "$E2E_LOGS/do.log" >/dev/null 2>&1
python3 -I - "$E2E_HOME/.local/state/shuush/do.jsonl" <<'PY' | while read -r l; do say "$l"; done
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
res = [r["result"] for r in rows]
print("INFO commands: %d done, %d asked, %d missed, %d heard nothing, %d refused (do.jsonl: verbs and app classes only, never words: %s)"
      % (res.count("did"), res.count("ask"), res.count("miss"), res.count("nothing"), res.count("not"),
         "yes" if not any("heard" in r for r in rows) else "NO"))
PY
python3 -I - "$DO_TIMES" <<'PY' | while read -r l; do say "$l"; done
import sys
ms = sorted(int(l.split()[0]) for l in open(sys.argv[1]) if l.split() and l.split()[1] in ("did", "ask", "miss", "nothing", "not"))
if ms:
    p = lambda q: ms[min(len(ms) - 1, int(q * len(ms)))]
    print("INFO key-up to done (shuush do release, with the daemon's 400 ms adaptive release tail and an instant fake transcriber): "
          "p50 %d ms, p90 %d ms, max %d ms over %d commands" % (p(0.5), p(0.9), ms[-1], len(ms)))
PY
# Agents by voice, by Hyprland window: kuwai's real kuwai-agents over a fake kittymux pane in a kitty
# whose title names Claude, a permission hook on it, and a fake T3 with nothing waiting.
KU="${E2E_KUWAI:-$REAL_HOME/Projects/rice}"
if [ -x "$KU/bin/kuwai-agents" ]; then
    AG="$E2E_ROOT/agents"; KB="$E2E_ROOT/kuwai"; MS="$E2E_HOME/.local/state/kittymux"
    mkdir -p "$AG" "$KB/bin" "$KB/shell/services" "$MS/asks"; : > "$AG/answers.log"
    cp "$KU/bin/kuwai-agents" "$KB/bin/"; cp "$KU/shell/services/agents.mjs" "$KU/shell/services/t3.mjs" "$KB/shell/services/"
    FA="$E2EDIR/apps/fake_agents.py"
    printf '{"alive":true,"items":[]}' > "$AG/t3.json"
    for m in t3 t3-answer hooks; do
        n=$([ "$m" = hooks ] && echo kuwai-agent-hook || echo "kuwai-$m")
        printf '#!/bin/sh\nexec python3 -I %q %s %q "$@"\n' "$FA" "$m" "$AG" > "$KB/bin/$n"; chmod +x "$KB/bin/$n"
    done
    printf '#!/bin/sh\nexec python3 -I %q kittymux %q "$@"\n' "$FA" "$AG" > "$E2E_BIN/kittymux"; chmod +x "$E2E_BIN/kittymux"
    PROBE_NAME="claude · " kitty --class probe-kitty-claude -o confirm_os_window_close=0 python3 "$A/term.py" >"$LOG/kitty-claude.log" 2>&1 &
    CPID=$!
    C=$(wait_win probe-kitty-claude); wait_title "$C" READY
    CPID=$(hyprctl -j clients | jq -r --arg a "$C" '.[] | select(.address == $a) | .pid')
    jq -n --argjson p "$CPID" '{version: 1, agents: [{key: "w\($p).1", kitty_pid: $p, window_id: 1, agent: "claude", state: "waiting",
        since: (now - 60), title: "Fix the island", project: "kuwai", question: null, action: {op: "jump", pid: $p, w: "1"}}]}' > "$MS/agents.json"
    e2e_env python3 -I "$FA" hook "$AG" "w$CPID.1" 9999aaaa0000bbbb Bash "Run: npm test" "$MS" &
    HPID=$!
    for i in $(seq 50); do [ -s "$MS/asks/w$CPID.1.json" ] && break; sleep 0.1; done
    before=$(title_of "$C")
    cmd "$C" "slash compact";         ok "a pane that is asking: slash compact refused, nothing typed" "not|$before" "$(do_res)|$(title_of "$C")"
    cmd "$C" "allow"
    [ "$(do_say)" = "Allow which?" ] && cmd "$C" "one"
    ok "allow raises the card, by voice" "ask|Allow?|true" "$(do_res)|$(do_say)|$(jq -r .voice "$RT/do.json")"
    cmd "$C" "yes";                   sleep 0.4
    ok "allow over the agent's window: its hook got allow with the request's id" "did|Allowed · Run: npm test|hook w$CPID.1 9999aaaa0000bbbb allow" \
        "$(do_res)|$(do_say)|$(tail -1 "$AG/answers.log")"
    cmd "$C" "slash compact";         ok "slash compact asks before typing" "ask|true" "$(do_res)|$(jq -r .voice "$RT/do.json")"
    cmd "$C" "yes";                   sleep 0.4
    ok "slash compact: /compact and Enter into the agent's window, by window" "did|ENTER 1 · V 8" "$(do_res)|$(title_of "$C" | sed -n 's/.*\(ENTER [0-9]*\) · K .* · \(V [0-9]*\)$/\1 · \2/p')"
    cmd "$C" "slash clear";           ok "slash clear asks first, by voice" "ask|true|ENTER 1" "$(do_res)|$(jq -r .voice "$RT/do.json")|$(title_of "$C" | grep -o 'ENTER [0-9]*')"
    e2e_env shuush do tap >/dev/null 2>&1; sleep 0.4
    ok "a tap does not send it" "not|ENTER 1" "$(do_res)|$(title_of "$C" | grep -o 'ENTER [0-9]*')"
    cmd "$C" "yes";                   sleep 0.4
    ok "yes: /clear and Enter" "did|ENTER 2 · V 14" "$(do_res)|$(title_of "$C" | sed -n 's/.*\(ENTER [0-9]*\) · K .* · \(V [0-9]*\)$/\1 · \2/p')"
    kill "$HPID" 2>/dev/null
else
    say "INFO agents: no kuwai checkout with bin/kuwai-agents at $KU (E2E_KUWAI); skipped"
fi

[ "${HYPR_DESKTOP:-1}" = 1 ] && . "$A/desktop.sh"
daemon_stop
e2e_down
