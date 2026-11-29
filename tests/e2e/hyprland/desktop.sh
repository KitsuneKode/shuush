# Sourced by commands.sh while its daemon runs: the desktop's commands said into the null
# microphone and done in the private Hyprland. First with no kuwai (Hyprland's own dispatchers,
# by window; wpctl on the world's own PipeWire), then with a stand-in kuwai whose binds leave
# marks (voice runs the bind's own function). Never brightness, lock or a real player: those
# would reach past the world.
cls_addr() { hyprctl -j clients | jq -r --arg c "$1" '[.[] | select(.class == $c)][0].address // empty'; }
w_field() { hyprctl -j clients | jq -r --arg a "$1" --arg f "$2" '.[] | select(.address == $a) | .[$f] | if type == "object" then .id else . end'; }
w_size() { hyprctl -j clients | jq -r --arg a "$1" '.[] | select(.address == $a) | "\(.size[0])x\(.size[1])"'; }
ws_now() { hyprctl -j activeworkspace | jq -r .id; }
w_mon() { local i; i=$(w_field "$1" monitor); hyprctl -j monitors | jq -r --argjson i "${i:-0}" '.[] | select(.id == $i) | .name'; }
focused_mon() { hyprctl -j monitors | jq -r '.[] | select(.focused) | .name'; }
vol_now() { e2e_env wpctl get-volume @DEFAULT_AUDIO_SINK@ 2>/dev/null; }
VOCAB="$E2E_HOME/.local/state/shuush/do-vocabulary.json"

kitty --class probe-desk -o confirm_os_window_close=0 python3 "$A/term.py" >"$LOG/kitty-desk.log" 2>&1 &
D=$(wait_win probe-desk)
[ -n "$D" ] || { say "FAIL desktop: no window to work on"; return 0; }
K=$(addr_of probe-kitty)
hyprctl dispatch "hl.dsp.window.fullscreen_state({ window = 'address:$D', internal = 0, client = 0, action = 'set' })" >/dev/null
saved_env=("${E2E_ENV[@]}")
E2E_ENV+=("SHUUSH_DO_KUWAI=0")

cmd "$D" "float this";            ok "float this" "did|true" "$(do_res)|$(w_field "$D" floating)"
probe() { say "INFO probe $1 -> $(hyprctl dispatch "$1" 2>&1 | tr '\n' ' ' | cut -c1-160)"; }
focus "$D"
say "INFO state $(hyprctl -j clients | jq -c --arg a "$D" '.[] | select(.address == $a) | {floating, fullscreen, fullscreenClient, pinned, ws: .workspace.name}') active $(hyprctl -j activewindow | jq -r .address)"
for lua in "hl.dsp.window.resize({ window = 'address:$D', x = 60, y = 40, relative = true })" \
           "hl.dsp.window.resize({ x = 60, y = 40, relative = true })" \
           "hl.dsp.window.center({ window = 'address:$D' })" "hl.dsp.window.center()" \
           "hl.dsp.window.pin({ window = 'address:$D', action = 'enable' })" "hl.dsp.window.pin({ window = 'address:$D', action = 'disable' })" \
           "hl.dsp.window.pin({ action = 'enable' })" "hl.dsp.window.pin({ action = 'disable' })"; do probe "$lua"; done
cmd "$D" "float this";            ok "float this, already floating, does nothing" "not|Already floating" "$(do_res)|$(do_say)"
hyprctl dispatch "hl.dsp.window.fullscreen_state({ window = 'address:$D', internal = 1, client = 1, action = 'set' })" >/dev/null; sleep 0.2
cmd "$D" "make it bigger";        ok "make it bigger while it fills the screen: nothing" "not|Not while it fills the screen" "$(do_res)|$(do_say)"
hyprctl dispatch "hl.dsp.window.fullscreen_state({ window = 'address:$D', internal = 0, client = 0, action = 'set' })" >/dev/null; sleep 0.2
s0=$(w_size "$D")
cmd "$D" "make it bigger";        s1=$(w_size "$D"); [ "$(do_res)" = did ] && [ "$s1" != "$s0" ] && say "PASS make it bigger ($s0 -> $s1)" || say "FAIL make it bigger: $(do_res) $(do_say) ($s0 -> $s1)"
cmd "$D" "centre this";           ok "centre this" "did" "$(do_res)"
cmd "$D" "pin this";              ok "pin this" "did|true" "$(do_res)|$(w_field "$D" pinned)"
cmd "$D" "unpin this";            ok "unpin this" "did|false" "$(do_res)|$(w_field "$D" pinned)"
cmd "$D" "tile this";             ok "tile this" "did|false" "$(do_res)|$(w_field "$D" floating)"
cmd "$D" "fullscreen";            f1=$(w_field "$D" fullscreen); [ "$(do_res)" = did ] && [ "$f1" != 0 ] && say "PASS fullscreen ($f1)" || say "FAIL fullscreen: $(do_res) $(do_say) ($f1)"
cmd "$D" "fullscreen";            ok "fullscreen again leaves it" "did|0" "$(do_res)|$(w_field "$D" fullscreen)"
w0=$(ws_now)
cmd "$D" "send this to workspace five"; ok "send this to workspace five: the window goes, focus stays" "did|5|$w0" "$(do_res)|$(w_field "$D" workspace)|$(ws_now)"
do_hold "workspace five"; sleep 0.5
cmd "$D" "move this to workspace four"; ok "move this to workspace four: the window goes, and you with it" "did|4|4" "$(do_res)|$(w_field "$D" workspace)|$(ws_now)"
do_hold "next workspace"; sleep 0.5; ok "next workspace" "did|5" "$(do_res)|$(ws_now)"
do_hold "previous workspace"; sleep 0.5; ok "previous workspace" "did|4" "$(do_res)|$(ws_now)"
do_hold "an empty workspace"; sleep 0.5
e=$(ws_now); busy=$(hyprctl -j clients | jq -r "[.[] | select(.workspace.id == $e)] | length")
[ "$(do_res)" = did ] && [ "$busy" = 0 ] && say "PASS an empty workspace ($e, no windows)" || say "FAIL an empty workspace: $(do_res) $(do_say) ws $e with $busy windows"
focus "$K"; sleep 0.2; focus "$D"; sleep 0.2
cmd "$D" "go back";               ok "go back: the window used before" "did|$K" "$(do_res)|$(active)"
focus "$D"; sleep 0.2
cmd "$D" "move this to workspace one"; sleep 0.3
cmd "$D" "focus left";            l=$(active); [ "$(do_res)" = did ] && [ "$l" != "$D" ] && say "PASS focus left ($(do_say))" || say "FAIL focus left: $(do_res) $(do_say)"
cmd "$l" "focus right";           ok "focus right comes back" "did|$D" "$(do_res)|$(active)"
focus "$D"
for lua in "hl.dsp.window.swap({ direction = 'left' })" "hl.dsp.window.swap({ direction = 'right' })" \
           "hl.dsp.window.swap({ window = 'address:$D', direction = 'left' })" "hl.dsp.window.swap({ window = 'address:$D', direction = 'right' })" \
           "hl.dsp.window.move({ direction = 'left' })" "hl.dsp.window.move({ direction = 'right' })"; do
    a0=$(hyprctl -j clients | jq -r --arg a "$D" '.[] | select(.address == $a) | .at[0]'); probe "$lua"
    say "INFO   x $a0 -> $(hyprctl -j clients | jq -r --arg a "$D" '.[] | select(.address == $a) | .at[0]')"
done
x0=$(hyprctl -j clients | jq -r --arg a "$D" '.[] | select(.address == $a) | .at[0]')
cmd "$D" "swap left";             x1=$(hyprctl -j clients | jq -r --arg a "$D" '.[] | select(.address == $a) | .at[0]')
[ "$(do_res)" = did ] && [ "$x1" != "$x0" ] && say "PASS swap left (x $x0 -> $x1)" || say "FAIL swap left: $(do_res) $(do_say) (x $x0 -> $x1)"
cmd "$D" "minimise this";         ok "minimise this: into the scratchpad" "did|special:special" "$(do_res)|$(hyprctl -j clients | jq -r --arg a "$D" '.[] | select(.address == $a) | .workspace.name')"
do_hold "show the scratchpad"; sleep 0.5; ok "show the scratchpad" "did" "$(do_res)"
do_hold "show the scratchpad"; sleep 0.5
focus "$D"; sleep 0.2
hyprctl dispatch "hl.dsp.window.move({ workspace = 1, window = 'address:$D' })" >/dev/null; sleep 0.3

if hyprctl output create headless VOICE-2 >/dev/null 2>&1 && sleep 1 && [ "$(hyprctl -j monitors | jq length)" -ge 2 ]; then
    names=$(hyprctl -j monitors | jq -r 'sort_by(.x) | map(.name) | join(" ")')
    focus "$D"
    one=$(echo "$names" | cut -d' ' -f1); two=$(echo "$names" | cut -d' ' -f2)
    focus "$D"
    cmd "$D" "monitor two";       ok "monitor two (left to right: $names)" "did|$two" "$(do_res)|$(focused_mon)"
    cmd "$D" "monitor one";       ok "monitor one" "did|$one" "$(do_res)|$(focused_mon)"
    cmd "$D" "focus the left screen"; ok "focus the left screen from the leftmost: nothing" "not|$one" "$(do_res)|$(focused_mon)"
    focus "$D"
    cmd "$D" "move this to the other screen"; ok "move this to the other screen" "did|$two" "$(do_res)|$(w_mon "$D")"
    focus "$D"
    cmd "$D" "move this to monitor one"; ok "move this to monitor one" "did|$one" "$(do_res)|$(w_mon "$D")"
else
    say "INFO screens: this Hyprland would not add a second output; screen commands were checked against the fake desk only"
fi

v0=$(vol_now)
cmd "$D" "volume down";           v1=$(vol_now); [ "$(do_res)" = did ] && [ "$v1" != "$v0" ] && say "PASS volume down, wpctl on the world's own sink ($v0 -> $v1)" || say "FAIL volume down: $(do_res) $(do_say) $v0 -> $v1"
cmd "$D" "volume up";             v2=$(vol_now); [ "$(do_res)" = did ] && [ "$v2" = "$v0" ] && say "PASS volume up ($v1 -> $v2)" || say "FAIL volume up: $(do_res) $(do_say) $v1 -> $v2"
cmd "$D" "unmute";                ok "unmute, not muted: nothing" "not|Not muted" "$(do_res)|$(do_say)"
cmd "$D" "mute";                  ok "mute" "did" "$(do_res)"; case "$(vol_now)" in *MUTED*) say "PASS muted ($(vol_now))" ;; *) say "FAIL mute: $(vol_now)" ;; esac
e2e_env wpctl set-mute @DEFAULT_AUDIO_SINK@ 0

mkdir -p "$E2E_HOME/.local/share/applications"
cat > "$E2E_HOME/.local/share/applications/voiceprobe.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=Voice Probe
Exec=kitty --class voiceprobe -o confirm_os_window_close=0 python3 $A/term.py
DESK
cmd "$D" "open voice probe";      P=$(wait_win voiceprobe); ok "open voice probe: started from its desktop entry" "did|yes" "$(do_res)|$([ -n "$P" ] && echo yes)"
focus "$D"
cmd "$D" "open voice probe";      ok "open voice probe again: goes to its window" "did|$P|Go to Voiceprobe" "$(do_res)|$(active)|$(do_say)"
cmd "$D" "close voice probe";     ok "close voice probe asks first" "ask|$P" "$(do_res)|$(cls_addr voiceprobe)"
e2e_env shuush do tap >/dev/null 2>&1; sleep 0.4
ok "a tap does not close it" "not|$P" "$(do_res)|$(cls_addr voiceprobe)"
cmd "$D" "yes";                   sleep 0.8
ok "a spoken yes closes it" "did|" "$(do_res)|$(cls_addr voiceprobe)"
s0=$(printf '%s|%s' "$(title_of "$K")" "$(title_of "$D")")
cmd "$D" "open the pod bay doors"; ok "open a name nothing has: nothing" "not|$s0" "$(do_res)|$(printf '%s|%s' "$(title_of "$K")" "$(title_of "$D")")"

grep -q '"Voice Probe"' "$VOCAB" 2>/dev/null && say "PASS the command take's vocabulary names the apps there are now ($(jq length "$VOCAB") terms)" || say "FAIL vocabulary file: $(head -c 200 "$VOCAB" 2>/dev/null)"
if grep -q "terms_file" "$E2E_HOME/.config/voxtype/config.toml"; then
    grep -h "Profile vocabulary reloaded" "$E2E_LOGS"/voxtype-*.log | tail -1 | grep -q reloaded \
        && say "PASS the daemon read the command vocabulary again at a take's start ($(grep -h 'Profile vocabulary reloaded' "$E2E_LOGS"/voxtype-*.log | wc -l) times)" \
        || say "FAIL the daemon never reloaded the command vocabulary"
else
    say "INFO this voxtype does not reload a profile's terms file: the vocabulary stays inline"
fi

E2E_ENV=("${saved_env[@]}")
MARKS="$E2E_ROOT/marks"; mkdir -p "$MARKS"
sed "s|MARKS_DIR|$MARKS|" "$A/kuwai_standin.lua" > "$E2E_ROOT/kuwai_standin.lua"
hyprctl eval "dofile('$E2E_ROOT/kuwai_standin.lua')" >/dev/null 2>&1
if hyprctl repl 'return kuwai.palette()' | grep -q Fullscreen; then
    focus "$D"
    cmd "$D" "next wallpaper";    ok "kuwai: next wallpaper runs its bind" "did|1" "$(do_res)|$(wc -l < "$MARKS/next-wallpaper" 2>/dev/null)"
    cmd "$D" "run next wall paper"; ok "kuwai: run next wall paper" "did|2" "$(do_res)|$(wc -l < "$MARKS/next-wallpaper" 2>/dev/null)"
    cmd "$D" "volume up";         ok "kuwai: volume up is its bind, not wpctl" "did|1" "$(do_res)|$(wc -l < "$MARKS/volume-up" 2>/dev/null)"
    cmd "$D" "next monitor";      ok "kuwai: next monitor is its bind" "did|1" "$(do_res)|$(wc -l < "$MARKS/next-screen" 2>/dev/null)"
    cmd "$D" "fullscreen";        f1=$(w_field "$D" fullscreen); [ "$(do_res)" = did ] && [ "$f1" != 0 ] && say "PASS kuwai: fullscreen is its bind ($f1)" || say "FAIL kuwai fullscreen: $(do_res) $(do_say) ($f1)"
    cmd "$D" "fullscreen"
    focus "$D"
    ctl '{"stt":{"clear":true}}'; stt_queue "fullscreen"
    e2e_env shuush do press >/dev/null 2>&1
    e2e_wait "the command take" 6 bash -c "[ \"\$(jq -r .result '$E2E_RT_VOX/do.json')\" = listening ]"
    focus "$K"
    mic_play "$(take_wav "fullscreen" 330)"; mic_wait; sleep 0.15
    e2e_env shuush do release >/dev/null 2>&1; sleep 0.5
    ok "kuwai: a window's bind whose window lost focus during the take asks first, by voice" "ask|true|0|0" "$(do_res)|$(jq -r .voice "$RT/do.json")|$(w_field "$K" fullscreen)|$(w_field "$D" fullscreen)"
    cmd "$K" "yes";               f1=$(w_field "$D" fullscreen)
    [ "$(do_res)" = did ] && [ "$(active)" = "$D" ] && [ "$f1" != 0 ] && say "PASS kuwai: a spoken yes goes back to the window and runs its bind ($f1)" || say "FAIL kuwai: yes after focus moved: $(do_res) $(do_say) active $(active) fullscreen $f1"
    cmd "$D" "fullscreen"
    cmd "$D" "run quit hyprland"; ok "kuwai: run quit hyprland asks first, by voice" "ask|true|" "$(do_res)|$(jq -r .voice "$RT/do.json")|$(cat "$MARKS/quit" 2>/dev/null)"
    e2e_env shuush do tap >/dev/null 2>&1; sleep 0.3
    ok "kuwai: a tap does not answer it" "not|" "$(do_res)|$(cat "$MARKS/quit" 2>/dev/null)"
    cmd "$D" "no";                ok "kuwai: no, and nothing ran" "cancelled|" "$(do_res)|$(cat "$MARKS/quit" 2>/dev/null)"
else
    say "FAIL kuwai stand-in: could not load into the private Hyprland"
fi
