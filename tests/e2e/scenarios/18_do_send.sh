# desc: the Do key: a tap sends Enter into the take's own window once the take is typed; a tap in a hands-free take finishes it and sends; with focus elsewhere nothing is sent
# deliveries: daemon shuush
do_said() { jq -r '.result + (if .why then " (" + .why + ")" else "" end)' "$E2E_RT_VOX/do.json" 2>/dev/null; }
scn_run() {
    target_kitty other "e2e-other" || { _rec false "the second terminal starts" ok failed; return; }
    local other_log="$TARGET_KITTY_LOG" other_id="$TARGET_LAST_ID"
    target_kitty main "e2e-main" || { _rec false "the first terminal starts" ok failed; return; }
    local main_log="$TARGET_KITTY_LOG"
    local first second
    first=$(expect_clean "um this is a short take")
    second=$(expect_clean "um and send this one too")

    take_run "um this is a short take"
    check_eq "outcome" delivered "$TAKE_OUTCOME"
    local t1="$TAKE_ID"
    sleep 0.3
    e2e_env shuush do tap >/dev/null 2>&1
    sleep 0.5
    check_eq "a tap after the take: Enter follows the text" "$first"$'\n|' "$(kitty_text "$main_log"; printf '|')"
    check_eq "the Do receipt says sent" sent "$(do_said)"

    stt_queue "um and send this one too"
    take_start || { _rec false "the hands-free take starts" ok failed; return; }
    mic_play "$(take_wav "and send this one too" "${TAKE_SPEED:-330}")"; mic_wait; sleep 0.2
    e2e_env shuush do tap >/dev/null 2>&1
    check_eq "a tap in a take finishes it and sends it once typed" "$first"$'\n'"$second"$'\n|' "$(kitty_text "$main_log"; printf '|')"
    check_eq "that take was delivered first" delivered "$(wait_outcome "$TAKE_ID" 5)"
    local t2="$TAKE_ID"
    check_eq "the Do receipt says sent" sent "$(do_said)"

    sway_focus "$other_id"
    sleep 0.3
    e2e_env shuush do tap >/dev/null 2>&1
    sleep 0.5
    check_eq "focus elsewhere: the receipt says so" moved "$(do_said)"
    check_eq "focus elsewhere: nothing reaches the window that has focus" "" "$(kitty_text "$other_log")"
    check_eq "focus elsewhere: nothing more in the take's window" "$first"$'\n'"$second"$'\n|' "$(kitty_text "$main_log"; printf '|')"

    e2e_env shuush stats reliability --days 1 --json >/dev/null 2>&1
    local t got
    for t in "$t1" "$t2"; do
        got=$(jq -r --arg t "$t" 'select(.take_id == $t and .outcome != null and .outcome != "started") | .outcome' \
            "$E2E_HOME/.local/state/shuush/outcomes.jsonl" "$(history_file)" 2>/dev/null | sort -u | tr '\n' ' ')
        check_eq "the journal has the take's start and its receipt" "delivered " "$got"
        check_eq "the journal's start row for the take" 1 "$(jq -r --arg t "$t" 'select(.take_id == $t and .source == "start") | .take_id' "$E2E_HOME/.local/state/shuush/outcomes.jsonl" | wc -l)"
    done
    check_eq "the Do log keeps no text" "" "$(grep -F "send this one" "$E2E_HOME/.local/state/shuush/do.jsonl" 2>/dev/null)"
}
