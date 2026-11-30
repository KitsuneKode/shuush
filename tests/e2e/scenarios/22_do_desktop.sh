# desc: the Do key's desktop commands on a compositor without kuwai: an app started from its desktop entry and gone to when open, the world's own sound, a near miss offered and taught with one tap (a card that only teaches), names nothing has, and what needs kuwai says so; nothing is ever typed
# deliveries: daemon
SCN_TIMEOUT=300
scn_run() {
    do_reset
    rm -f "$E2E_HOME/.config/shuush/command-aliases.tsv" "$E2E_RT_VOX/do-vocabulary.json"
    target_kitty main "e2e-main" || { _rec false "the terminal starts" ok failed; return; }
    local main_log="$TARGET_KITTY_LOG" w0 v0 v1 probe_log="$E2E_ROOT/targets/kitty-voiceprobe.log"
    w0=$(wtype_lines)
    : > "$probe_log"
    mkdir -p "$E2E_HOME/.local/share/applications"
    cat > "$E2E_HOME/.local/share/applications/voiceprobe.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=Voice Probe
Exec=kitty --config NONE --class voiceprobe --title voiceprobe -o confirm_os_window_close=0 python3 -I $E2E_DIR/apps/term_target.py $probe_log
DESK

    do_hold "open voice probe"
    check_eq "open voice probe: started from its desktop entry" "did|Open Voice Probe" "$(do_res)|$(do_say)"
    check_true "open voice probe: its window came up" e2e_wait "the probe window" 15 bash -c "grep -q ready '$probe_log'"
    local probe_id; probe_id="$(sway_find voiceprobe voiceprobe)"
    check_true "open voice probe: in the tree" test -n "$probe_id"
    sway_focus "$TARGET_LAST_ID"; sleep 0.3
    do_hold "open voice probe"
    check_eq "open voice probe again: goes to its window, starts nothing" "did|Go to Voiceprobe|$probe_id" "$(do_res)|$(do_say)|$(sway_focused)"
    sway_focus "$TARGET_LAST_ID"; sleep 0.3

    v0=$(e2e_env wpctl get-volume @DEFAULT_AUDIO_SINK@ 2>/dev/null)
    do_hold "turn the volume down"
    v1=$(e2e_env wpctl get-volume @DEFAULT_AUDIO_SINK@ 2>/dev/null)
    check_eq "volume down: the world's own sink, through wpctl" "did|Volume down|changed" "$(do_res)|$(do_say)|$([ "$v1" != "$v0" ] && echo changed)"
    do_hold "volume up"
    check_eq "volume up: back where it was" "did|$v0" "$(do_res)|$(e2e_env wpctl get-volume @DEFAULT_AUDIO_SINK@ 2>/dev/null)"

    do_hold "sand"
    check_eq "a near miss: offered, not done" "ask|teach|Did you mean “send”?" "$(do_res)|$(jq -r .verb "$E2E_RT_VOX/do.json")|$(do_say)"
    check_eq "a near miss: nothing reached the terminal" "|" "$(kitty_text "$main_log"; printf '|')"
    e2e_env shuush do tap >/dev/null 2>&1; sleep 0.4
    check_eq "a tap on Do: done, and kept as an alias" "did|$(printf 'sand\tsend')" "$(do_res)|$(grep -v '^#' "$E2E_HOME/.config/shuush/command-aliases.tsv" 2>/dev/null)"
    check_eq "a tap on Do: Enter in the terminal" $'\n|' "$(kitty_text "$main_log"; printf '|')"
    do_hold "sand"
    check_eq "the alias: next time those words are the command" "did|Sent · kitty" "$(do_res)|$(do_say)"

    if [ "${E2E_ISOLATED:-0}" = 1 ]; then
        do_hold "what is playing on Cider"
        check_eq "Cider offline: no other player is controlled" "failed|Cider isn’t answering" "$(do_res)|$(do_say)"
        check_true "key-up through action: timed receipt" jq -es 'last.timing_ms | (.action_start | type) == "number" and .receipt >= .action_start and .action_start >= .words_ready and .words_ready >= .stop_request' "$E2E_HOME/.local/state/shuush/do.jsonl"

        local cider_log="$E2E_ROOT/targets/cider.jsonl" cider_pid
        e2e_env python3 "$E2E_DIR/apps/cider_probe.py" "$cider_log" &
        cider_pid=$!
        do_hold "play song River on Cider"
        check_eq "Cider plays the catalog item" '["/api/v2/playback/play-item",{"type":"songs","id":"42"}]' "$(jq -c 'select(.[0] == "/api/v2/playback/play-item")' "$cider_log")"
        do_hold "like this song"
        check_eq "Cider likes the track" '["/api/v2/library/now-playing/love",{}]' "$(tail -1 "$cider_log" | jq -c .)"
        kill "$cider_pid" 2>/dev/null || true
    fi

    do_hold "open the pod bay doors"
    check_eq "a name nothing has: nothing" "not" "$(do_res)"
    do_hold "open notifications"
    check_eq "a panel without kuwai: says so" "not|Needs kuwai" "$(do_res)|$(do_say)"
    check_true "no command was ever typed: keys only" wtype_only_keys "$w0"
    check_eq "the vocabulary file names the app" yes "$(grep -qiE 'voice ?probe' "$E2E_RT_VOX/do-vocabulary.json" 2>/dev/null && echo yes)"
}
