# desc: the Do key held: a command take, heard through the daemon from the null microphone, does what was said in the window that had focus at the press (send, keys, new line, delete word, copy, scroll, go to, next window, workspace); a miss, a nothing, a cancel and a window that closed do nothing; Ctrl+C and close ask first; nothing is ever typed
# deliveries: daemon shuush
SCN_TIMEOUT=420
scn_run() {
    do_reset
    target_kitty other "e2e-other" || { _rec false "the second terminal starts" ok failed; return; }
    local other_log="$TARGET_KITTY_LOG" other_id="$TARGET_LAST_ID"
    target_kitty main "e2e-main" || { _rec false "the first terminal starts" ok failed; return; }
    local main_log="$TARGET_KITTY_LOG" main_id="$TARGET_LAST_ID"
    local first expect w0
    first=$(expect_clean "um this is a short take")
    take_run "um this is a short take"
    check_eq "the dictation take first" delivered "$TAKE_OUTCOME"
    local dict_take="$TAKE_ID"
    sleep 0.4
    expect="$first"
    w0=$(wtype_lines)

    do_hold "send"
    expect+=$'\n'
    check_eq "send: did" did "$(do_res)"
    check_eq "send: the island's words" "Sent · kitty" "$(do_say)"
    check_eq "send: Enter in the window that had focus" "$expect|" "$(kitty_text "$main_log"; printf '|')"

    do_hold "Press Escape."
    expect+=$'\e'
    check_eq "press escape" "Pressed Escape|$expect|" "$(do_say)|$(kitty_text "$main_log"; printf '|')"

    do_hold "press up three times"
    expect+=$'\e[A\e[A\e[A'
    check_eq "press up three times" "Pressed Up ×3|$expect|" "$(do_say)|$(kitty_text "$main_log"; printf '|')"

    do_hold "Delete last word."
    expect+=$'\x17'
    check_eq "delete last word: the terminal's own Ctrl+W" "Deleted a word|$expect|" "$(do_say)|$(kitty_text "$main_log"; printf '|')"

    do_hold "new line"
    check_eq "new line in a shell's terminal: refused (its Shift+Enter is Enter)" "not|Not in this terminal|$expect|" "$(do_res)|$(do_say)|$(kitty_text "$main_log"; printf '|')"

    do_hold "Press Control C."
    check_eq "ctrl+c into a terminal that may run an agent: asks first" "ask|Press Ctrl+C in kitty?" "$(do_res)|$(do_say)"
    check_eq "ctrl+c: nothing pressed while it asks" "$expect|" "$(kitty_text "$main_log"; printf '|')"
    e2e_env shuush do tap >/dev/null 2>&1
    check_eq "ctrl+c: a tap on Do does not confirm it" "not|$expect|" "$(do_res)|$(kitty_text "$main_log"; printf '|')"
    do_hold "Press Control C."
    do_hold "yes"
    expect+=$'\x03'
    check_eq "ctrl+c: a spoken yes confirms" "did|$expect|" "$(do_res)|$(kitty_text "$main_log"; printf '|')"

    do_hold "copy that"
    check_eq "copy in a terminal: Ctrl+Shift+C, which the terminal keeps" "Copied|$expect|" "$(do_say)|$(kitty_text "$main_log"; printf '|')"
    do_hold "scroll up"
    check_eq "scroll up in kitty: its own Ctrl+Shift+Page Up" "Scrolled up|$expect|" "$(do_say)|$(kitty_text "$main_log"; printf '|')"
    check_true "scroll up: sent as Ctrl+Shift+Prior" grep -q -- "-M ctrl -M shift -k Prior -m shift -m ctrl" "$E2E_LOGS/wtype.argv"

    local wn; wn=$(wtype_lines)
    do_hold "send this to the team tomorrow"
    check_eq "a miss: does nothing" miss "$(do_res)"
    check_eq "a miss: the island has what was heard" "send this to the team tomorrow" "$(jq -r '.heard // ""' "$E2E_RT_VOX/do.json")"
    check_eq "a miss: nothing reached either terminal" "$expect||" "$(kitty_text "$main_log"; printf '|'; kitty_text "$other_log"; printf '|')"
    check_eq "a miss: no key was sent at all" "$wn" "$(wtype_lines)"
    check_eq "a miss: kept for aliases" 1 "$(grep -c "team tomorrow" "$E2E_HOME/.local/state/shuush/do-misses.jsonl" 2>/dev/null)"

    do_hold "" "a short sound"
    check_eq "nothing heard: does nothing, shows what can be said" "nothing|$expect|" "$(do_res)|$(kitty_text "$main_log"; printf '|')"

    do_hold "go to e2e other"
    check_eq "go to: by the window's title" "Go to kitty · e2e-other" "$(do_say)"
    check_eq "go to: focus moved there" "$other_id" "$(sway_focused)"
    do_hold "next window"
    check_eq "next window" "Next window · kitty|$main_id" "$(do_say)|$(sway_focused)"
    do_hold "workspace two"
    check_eq "workspace 2" "Workspace 2|2" "$(do_say)|$(sway_ws)"
    do_hold "Workspace 1."
    check_eq "workspace 1" "1" "$(sway_ws)"
    e2e_wait "focus back on the first terminal" 3 focus_is "$main_id" || true

    local tap1 tap2 w1 w2
    check_true "every key a command sent was a key, never text" wtype_only_keys "$w0"
    tap1=$(expect_clean "um tap this one")
    take_run "um tap this one"; expect+="$tap1"; sleep 0.4
    e2e_env shuush do press >/dev/null 2>&1; sleep 0.05; e2e_env shuush do release >/dev/null 2>&1
    expect+=$'\n'
    check_eq "a tap still sends" "sent|$expect|" "$(do_res)|$(kitty_text "$main_log"; printf '|')"
    e2e_env shuush do press >/dev/null 2>&1; sleep 0.05; e2e_env shuush do release >/dev/null 2>&1
    check_eq "a second tap for the same take sends nothing" "none|$expect|" "$(do_res)|$(kitty_text "$main_log"; printf '|')"
    tap2=$(expect_clean "um and this one")
    take_run "um and this one"; expect+="$tap2"; sleep 0.4
    w1=$(wtype_lines)
    e2e_env shuush do press >/dev/null 2>&1; sleep 0.17; e2e_env shuush do release >/dev/null 2>&1
    expect+=$'\n'
    check_eq "a tap that outlived the arm: its command take is dropped, and it sends" "sent|$expect|" "$(do_res)|$(kitty_text "$main_log"; printf '|')"
    sleep 0.5
    check_eq "the dropped command take typed nothing" "$expect|" "$(kitty_text "$main_log"; printf '|')"

    ctl '{"stt":{"clear":true}}'; stt_queue "press escape"
    e2e_env shuush do press >/dev/null 2>&1
    e2e_wait "the command take to listen" 6 bash -c "[ \"\$(jq -r .result '$E2E_RT_VOX/do.json')\" = listening ] && [ \"\$(cat '$E2E_RT_VOX/state')\" != idle ]"
    mic_play "$(take_wav "press escape" 330)"; mic_wait
    e2e_env shuush cancel now >/dev/null 2>&1
    e2e_env shuush do release >/dev/null 2>&1
    sleep 0.8
    check_eq "escape cancels a command take: nothing done" "cancelled|$expect|" "$(do_res)|$(kitty_text "$main_log"; printf '|')"

    : > "$E2E_RT_VOX/sensitive_field"
    do_hold "my secret words here"
    rm -f "$E2E_RT_VOX/sensitive_field"
    check_eq "a private field: a miss keeps no words" "miss|" "$(do_res)|$(jq -r '.heard // ""' "$E2E_RT_VOX/do.json")"
    check_eq "a private field: none in the miss log" 0 "$(grep -c "secret words" "$E2E_HOME/.local/state/shuush/do-misses.jsonl" 2>/dev/null || true)"

    sway_focus "$other_id"; e2e_wait "focus on the second terminal" 3 focus_is "$other_id" || true
    ctl '{"stt":{"clear":true}}'; stt_queue "press enter"
    e2e_env shuush do press >/dev/null 2>&1
    e2e_wait "the command take to listen" 6 bash -c "[ \"\$(jq -r .result '$E2E_RT_VOX/do.json')\" = listening ] && [ \"\$(cat '$E2E_RT_VOX/state')\" != idle ]"
    sway "[con_id=$other_id] kill" >/dev/null 2>&1
    mic_play "$(take_wav "press enter" 330)"; mic_wait; sleep 0.15
    e2e_env shuush do release >/dev/null 2>&1
    check_eq "the window closed after the press: nothing done" "not|Not done · window closed" "$(do_res)|$(do_say)"
    check_eq "the window closed: nothing reached the one that has focus now" "$expect|" "$(kitty_text "$main_log"; printf '|')"

    sway_focus "$main_id"; sleep 0.2
    do_hold "close window"
    check_eq "close asks first" "ask|Close kitty?" "$(do_res)|$(do_say)"
    do_hold "never mind"
    check_eq "never mind: the card goes, the window stays" "cancelled|$main_id" "$(do_res)|$(sway_find kitty e2e-main)"
    do_hold "close this"
    e2e_env shuush do tap >/dev/null 2>&1
    check_eq "close, then a tap: nothing closed" "not|$main_id" "$(do_res)|$(sway_find kitty e2e-main)"
    do_hold "close this"
    do_hold "yes"
    e2e_wait "the window to close" 3 bash -c "[ -z \"\$(sway -t get_tree | jq -r '.. | objects | select(.id? == $main_id) | .id')\" ]"
    check_eq "close, then a spoken yes: closed" "did|Closed kitty|" "$(do_res)|$(do_say)|$(sway_find kitty e2e-main)"

    check_true "and after the taps' own takes, still only keys" wtype_only_keys "$w1"
    e2e_env shuush stats reliability --days 1 --json >/dev/null 2>&1
    local cmds journal
    cmds=$(for d in "$E2E_RT_VOX"/takes/*/; do [ -e "$d/command" ] && basename "$d"; done | sort -u | tr '\n' ' ')
    journal=$(jq -r 'select(.take_id != null) | .take_id' "$E2E_HOME/.local/state/shuush/outcomes.jsonl" "$(history_file)" 2>/dev/null | sort -u | tr '\n' ' ')
    check_true "there were command takes ($(wc -w <<< "$cmds"))" test -n "$cmds"
    check_eq "the journal and history hold no command take" "" "$(comm -12 <(tr ' ' '\n' <<< "$cmds" | sort -u | grep .) <(tr ' ' '\n' <<< "$journal" | sort -u | grep .))"
    check_true "the journal has the dictation take" grep -qw "$dict_take" <<< "$journal"
    check_eq "the Do log keeps no words" "" "$(grep -E "team tomorrow|secret" "$E2E_HOME/.local/state/shuush/do.jsonl" 2>/dev/null)"
}
