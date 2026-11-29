# desc: agents by voice (the Do key held, heard through the daemon): kuwai's real kuwai-agents over fake kittymux panes (two kitty windows, a permission hook) and a fake T3 approval source; allow (always a card, answered by a spoken yes) and deny by the request's own id, the island naming the approval in the focused pane while Do is held, two pending at once (numbered on a card; a number alone answers nothing; a tap answers nothing), an ask too long to show (never answered by voice), a request that changed while speaking and an agent gone (nothing answered), misheard names, tell into a pane by kitty's remote control, stop (asks by voice), status; no capture at key-down decides nothing (a request that came after is not answered); a card answers only by its own id (a click or a spoken yes on a replaced card does nothing); the Do log keeps ids, never words
SCN_TIMEOUT=480
AG=""; KUWAI_HOME=""; HOOKS=()

ag_setup() {  # main_pid main_w other_pid other_w
    local src="${E2E_KUWAI:-$HOME/Projects/rice}"
    [ -x "$src/bin/kuwai-agents" ] || return 1
    AG="$E2E_ROOT/agents"; KUWAI_HOME="$E2E_HOME/.local/share/kuwai"
    rm -rf "$AG"; mkdir -p "$AG" "$KUWAI_HOME/bin" "$KUWAI_HOME/shell/services" "$E2E_HOME/.local/state/kittymux/asks"
    cp "$src/bin/kuwai-agents" "$KUWAI_HOME/bin/"
    cp "$src/shell/services/agents.mjs" "$src/shell/services/t3.mjs" "$KUWAI_HOME/shell/services/"
    local f="$E2E_DIR/apps/fake_agents.py"
    printf '#!/bin/sh\nexec python3 -I %q t3 %q\n' "$f" "$AG" > "$KUWAI_HOME/bin/kuwai-t3"
    printf '#!/bin/sh\nexec python3 -I %q t3-answer %q "$@"\n' "$f" "$AG" > "$KUWAI_HOME/bin/kuwai-t3-answer"
    printf '#!/bin/sh\nexec python3 -I %q hooks %q\n' "$f" "$AG" > "$KUWAI_HOME/bin/kuwai-agent-hook"
    printf '#!/bin/sh\nexec python3 -I %q kittymux %q "$@"\n' "$f" "$AG" > "$E2E_BIN/kittymux"
    chmod +x "$KUWAI_HOME/bin/"* "$E2E_BIN/kittymux"
    : > "$AG/answers.log"
    jq -n --argjson mp "$1" --argjson mw "$2" --argjson op "$3" --argjson ow "$4" --argjson t "$(date +%s)" '{version: 1, agents: [
        {key: "w\($mp).\($mw)", kitty_pid: $mp, window_id: $mw, agent: "claude", brand: "claude", source: "agent", state: "waiting",
         since: ($t - 600), title: "Fix the island", project: "kuwai", question: null, action: {op: "jump", pid: $mp, w: "\($mw)"}},
        {key: "w\($op).\($ow)", kitty_pid: $op, window_id: $ow, agent: "codex", brand: "openai", source: "agent", state: "working",
         since: ($t - 300), title: "Grammar", project: "shuush", question: null, action: {op: "jump", pid: $op, w: "\($ow)"}}]}' \
        > "$E2E_HOME/.local/state/kittymux/agents.json"
    t3_set '[]'
}
t3_set() {  # items json
    jq -n --argjson items "$1" '{alive: true, running: 0, waiting: 0, finished: 0, items: $items}' > "$AG/t3.json.tmp" && mv "$AG/t3.json.tmp" "$AG/t3.json"
}
t3_ask() {  # thread req prompt project provider
    jq -nc --arg th "$1" --arg r "$2" --arg p "$3" --arg pr "$4" --arg pv "${5:-codex}" \
        '{status: "waiting", ask: "approval", request: {id: $r, kind: "command", prompt: $p}, provider: $pv, title: "Release notes",
          thread: $th, at: (now | todate), project: $pr}'
}
hook_on() {  # key id what
    e2e_spawn "hook-$2" python3 -I "$E2E_DIR/apps/fake_agents.py" hook "$AG" "$1" "$2" Bash "$3" "$E2E_HOME/.local/state/kittymux"
    HOOKS+=("$2")
    e2e_wait "the hook's request" 5 bash -c "jq -e --arg i '$2' '.id == \$i' '$E2E_HOME/.local/state/kittymux/asks/$1.json'"
}
answers() { cat "$AG/answers.log"; }
kitten_to() { e2e_env kitten @ --to "unix:$E2E_RUN/mykitty-$1" "${@:2}"; }

# The Do key held in parts: press, wait for the take (and the approval it shows), speak, let go.
do_press() {  # transcript
    ctl '{"stt":{"clear":true}}'; stt_queue "$1"
    e2e_env shuush do press >> "$E2E_LOGS/do.log" 2>&1
    e2e_wait "the command take to listen" 6 bash -c \
        "[ \"\$(jq -r .result '$E2E_RT_VOX/do.json' 2>/dev/null)\" = listening ] && [ \"\$(cat '$E2E_RT_VOX/state' 2>/dev/null)\" != idle ]" || true
}
do_shown() { e2e_wait "the island to name the approval" 5 bash -c "jq -e '.result == \"listening\" and (.ask // \"\") != \"\"' '$E2E_RT_VOX/do.json'" && jq -r '.ask' "$E2E_RT_VOX/do.json"; }
do_finish() {  # what is said
    mic_play "$(take_wav "$1" 330)"; mic_wait; sleep 0.15
    e2e_env shuush do release >> "$E2E_LOGS/do.log" 2>&1
}

scn_run() {
    do_reset
    TARGET_KITTY_REMOTE=1 TARGET_KITTY_AS=codex target_kitty other "e2e-codex" || { _rec false "the codex terminal starts" ok failed; return; }
    local other_log="$TARGET_KITTY_LOG" other_id="$TARGET_LAST_ID" other_pid="$TARGET_LAST_PID"
    TARGET_KITTY_REMOTE=1 TARGET_KITTY_AS=claude target_kitty main "e2e-claude" || { _rec false "the claude terminal starts" ok failed; return; }
    local main_log="$TARGET_KITTY_LOG" main_id="$TARGET_LAST_ID" main_pid="$TARGET_LAST_PID"
    local mw ow
    mw=$(kitten_to "$main_pid" ls | jq -r '.[0].tabs[0].windows[0].id')
    ow=$(kitten_to "$other_pid" ls | jq -r '.[0].tabs[0].windows[0].id')
    check_true "both kitties listen for remote control (windows $mw, $ow)" test -n "$mw" -a -n "$ow" -a "$mw" != null
    ag_setup "$main_pid" "$mw" "$other_pid" "$ow" || { _rec false "a kuwai checkout with bin/kuwai-agents (E2E_KUWAI)" present missing; return; }
    local MK="w$main_pid.$mw" OK="w$other_pid.$ow" n0
    check_eq "kuwai-agents lists both panes" "$MK $OK" "$(e2e_env "$KUWAI_HOME/bin/kuwai-agents" list | jq -r '[.agents[].key] | join(" ")')"

    # One ask, in the window Do was pressed over: the island names it, "allow" answers it by its id.
    hook_on "$MK" 1111aaaa2222bbbb "Run: npm test"
    sway_focus "$main_id"; sleep 0.2
    do_press "Allow."
    check_eq "while Do is held the island names the approval" "Claude · kuwai · Run: npm test" "$(do_shown)"
    do_finish "allow"
    check_eq "allow raises the card, answered only by voice" "ask|Allow?|true|0" "$(do_res)|$(do_say)|$(jq -r .voice "$E2E_RT_VOX/do.json")|$(answers | wc -l)"
    check_true "the take kept the pane that had focus at key-down" bash -c "grep -qx '$mw' \$(ls -td '$E2E_RT_VOX'/takes/*/ | head -1)kitty_pane"
    do_hold "yes"
    check_eq "yes: did, in the island's words" "did|Allowed · Run: npm test" "$(do_res)|$(do_say)"
    e2e_wait "the hook to take the answer" 3 grep -q "hook $MK 1111aaaa2222bbbb allow" "$AG/answers.log" || true
    check_eq "the hook got allow with its own request id" "hook $MK 1111aaaa2222bbbb allow" "$(answers)"
    check_true "the take kept the agents it saw at key-down" bash -c "ls '$E2E_RT_VOX'/takes/*/agents.json >/dev/null 2>&1"

    # A request that changed between hearing and acting: nothing is answered.
    hook_on "$MK" 3333cccc4444dddd "Run: npm run lint"
    do_press "allow"
    do_shown >/dev/null
    hook_on "$MK" 5555eeee6666ffff "Run: rm -rf node_modules"
    do_finish "allow"
    check_eq "the card names what was shown at key-down" "ask|Claude · kuwai · Run: npm run lint" "$(do_res)|$(jq -r .what "$E2E_RT_VOX/do.json")"
    do_hold "yes"
    check_eq "the request changed while speaking: not done" "not|Not done · it changed" "$(do_res)|$(do_say)"
    sleep 0.4
    check_eq "the changed request: nothing answered, the new one still waits" "hook $MK 1111aaaa2222bbbb allow|5555eeee6666ffff" \
        "$(answers)|$(jq -r .id "$E2E_HOME/.local/state/kittymux/asks/$MK.json")"
    check_true "and no answer file was written for it" test ! -e "$E2E_HOME/.local/state/kittymux/asks/$MK.answer"

    # Two pending at once, Do pressed over a window with neither: numbered, a tap answers nothing.
    t3_set "[$(t3_ask thr-1 req-77 "pnpm build" rice)]"
    sway_focus "$other_id"; sleep 0.2
    n0=$(answers | wc -l)
    do_hold "allow"
    check_eq "two pending: the island asks which, by number" "ask|Allow which?" "$(do_res)|$(do_say)"
    check_eq "two pending: both listed, longest waiting first" "1 Claude · kuwai · Run: rm -rf node_modules|2 Codex · rice · Run: pnpm build" \
        "$(jq -r '[.options[] | "\(.n) \(.say)"] | join("|")' "$E2E_RT_VOX/do.json")"
    check_eq "the card is answered only by voice" "true" "$(jq -r '.voice' "$E2E_RT_VOX/do.json")"
    e2e_env shuush do tap >/dev/null 2>&1
    check_eq "a tap on Do answers nothing" "not|Say yes to go ahead|$n0" "$(do_res)|$(do_say)|$(answers | wc -l)"
    do_hold "allow two"
    check_eq "allow two: a number alone answers nothing, the numbered card is up again" "ask|Allow which?|$n0" "$(do_res)|$(do_say)|$(answers | wc -l)"
    do_hold "two"
    check_eq "two: the T3 approval, written out on its Allow card" "ask|Allow?|Codex · rice · Run: pnpm build" \
        "$(do_res)|$(do_say)|$(jq -r .what "$E2E_RT_VOX/do.json")"
    do_hold "yes"
    check_eq "yes: the T3 approval, through kuwai-t3-answer" "did|t3 thr-1 req-77 accept" "$(do_res)|$(answers | tail -1)"
    do_hold "Deny."
    check_eq "deny outside the asking pane: the one still pending, on a numbered card" "ask|Deny which?" "$(do_res)|$(do_say)"
    do_hold "one"
    e2e_wait "the hook to take the answer" 3 grep -q "5555eeee6666ffff deny" "$AG/answers.log" || true
    check_eq "one: denied (a deny needs no second card)" "did|hook $MK 5555eeee6666ffff deny" "$(do_res)|$(answers | tail -1)"

    # The agent gone between hearing and acting.
    t3_set "[$(t3_ask thr-2 req-88 "make deploy" kittymux claudeAgent)]"
    n0=$(answers | wc -l)
    do_press "deny"
    check_eq "outside its pane the only approval anywhere is counted, not named" "1 waiting · say allow to choose" "$(do_shown)"
    do_finish "deny"
    t3_set '[]'
    do_hold "one"
    check_eq "the agent was gone: not done" "not|Not done · it’s gone" "$(do_res)|$(do_say)"
    check_eq "the agent gone: nothing answered" "$n0" "$(answers | wc -l)"

    # Misheard names.
    hook_on "$MK" 7777aaaa8888bbbb "Run: cargo test"
    t3_set "[$(t3_ask thr-3 req-99 "cargo publish" rice)]"
    do_hold "allow cloud"
    check_eq "allow cloud: Claude's ask, by sound, on its card" "ask|Claude · kuwai · Run: cargo test" "$(do_res)|$(jq -r .what "$E2E_RT_VOX/do.json")"
    do_hold "allow"
    e2e_wait "the hook to take the answer" 3 grep -q "7777aaaa8888bbbb" "$AG/answers.log" || true
    check_eq "allow said to the open Allow card answers it" "did|hook $MK 7777aaaa8888bbbb allow" "$(do_res)|$(answers | tail -1)"
    do_hold "deny code x"
    check_eq "deny code x: Codex's" "did|t3 thr-3 req-99 decline" "$(do_res)|$(answers | tail -1)"
    do_hold "go to agent kawaii"
    check_eq "go to agent kawaii: the kuwai pane, through kittymux" "did|Go to Claude · kuwai|kittymux act {\"op\":\"jump\",\"pid\":$main_pid,\"w\":\"$mw\"}" \
        "$(do_res)|$(do_say)|$(answers | tail -1)"
    t3_set '[]'
    local before; before=$(kitty_all "$other_log")
    sway_focus "$main_id"; e2e_wait "focus on the claude terminal" 3 focus_is "$main_id" || true
    do_hold "Tell codecs to run the tests again."
    check_eq "tell codecs: told Codex" "did|Told Codex · shuush" "$(do_res)|$(do_say)"
    e2e_wait "the words, then Enter, in the codex pane" 3 grep -qF '"text": "\n"' "$other_log" || true
    check_eq "the words, then Enter, in the codex pane by its window id (focus never moved)" "${before}run the tests again.
|$main_id" "$(kitty_all "$other_log"; printf '|')$(sway_focused)"
    check_eq "nothing reached the claude pane" "" "$(kitty_all "$main_log")"
    do_hold "tell gemini hello there"
    check_eq "a name that fits no agent: nothing sent" "not|No agent by that name|${before}run the tests again.
|" "$(do_res)|$(do_say)|$(kitty_all "$other_log"; printf '|')"

    # Stop asks first, by voice only.
    do_hold "stop codex"
    check_eq "stop asks first" "ask|Stop Codex · shuush?|true" "$(do_res)|$(do_say)|$(jq -r .voice "$E2E_RT_VOX/do.json")"
    e2e_env shuush do tap >/dev/null 2>&1
    check_eq "a tap does not stop it" "not" "$(do_res)"
    do_hold "yes"
    e2e_wait "escape in the codex pane" 3 grep -q 'u001b' "$other_log" || true
    check_eq "yes: Escape reached the codex pane" "did|Stopped Codex · shuush|yes" \
        "$(do_res)|$(do_say)|$(grep -q 'u001b' "$other_log" && echo yes)"

    # Status.
    do_hold "what are the agents doing"
    check_eq "status: a short summary" "status|1 needs you · 1 working" "$(do_res)|$(do_say)"
    check_eq "status: the agents by number" "1 Claude · kuwai · Needs you|2 Codex · shuush · working" "$(jq -r '.hint | join("|")' "$E2E_RT_VOX/do.json")"

    # An ask too long for the island is never answered by voice.
    sway_focus "$main_id"; sleep 0.2
    hook_on "$MK" 8888aaaa9999bbbb "Run: npm run build -- --filter=packages/a-very-long-package-name --verbose"
    n0=$(answers | wc -l)
    do_hold "allow"
    check_eq "an ask the island can't show in full: not answered by voice" "not|Can’t read it all · go to it|$n0" "$(do_res)|$(do_say)|$(answers | wc -l)"
    do_hold "deny"
    check_eq "nor denied" "not|$n0" "$(do_res)|$(answers | wc -l)"
    hook_on "$MK" 8888aaaa9999cccc "Run: true"
    do_hold "deny"
    e2e_wait "the hook to take the answer" 3 grep -q "8888aaaa9999cccc deny" "$AG/answers.log" || true

    # The capture at key-down failed (kuwai-agents could not be reached), then a request came while speaking:
    # allow decides nothing on a later listing.
    local agbin="$KUWAI_HOME/bin/kuwai-agents"
    sway_focus "$main_id"; sleep 0.2
    n0=$(answers | wc -l)
    mv "$agbin" "$agbin.off"
    do_press "allow"
    e2e_wait "the capture at key-down to start" 5 bash -c \
        "d=\$(ls -td '$E2E_RT_VOX'/takes/*/ | head -1); [ -e \"\$d/command\" ] && [ -e \"\$d/kitty_pane\" ]" || true
    sleep 0.5
    e2e_wait "the capture at key-down to give up" 5 bash -c \
        "d=\$(ls -td '$E2E_RT_VOX'/takes/*/ | head -1); [ ! -e \"\$d/agents.pending\" ] && [ ! -e \"\$d/agents.json\" ]" || true
    mv "$agbin.off" "$agbin"
    hook_on "$MK" 9999aaaa0000bbbb "Run: npm run dist"
    do_finish "allow"
    check_eq "no capture at key-down: nothing decided, the island asks again" "not|Say it again" "$(do_res)|$(do_say)"
    sleep 0.4
    check_eq "the request that came after: not answered, still waiting" "$n0|9999aaaa0000bbbb" \
        "$(answers | wc -l)|$(jq -r .id "$E2E_HOME/.local/state/kittymux/asks/$MK.json")"
    do_hold "deny"
    e2e_wait "the hook to take the answer" 3 grep -q "9999aaaa0000bbbb deny" "$AG/answers.log" || true
    check_eq "with the capture back, deny answers it by its id" "did|hook $MK 9999aaaa0000bbbb deny" "$(do_res)|$(answers | tail -1)"

    # A card answers only by its own id: a click on a card that was replaced, or a "yes" spoken over one, does nothing.
    local a_id a_opt b_id b_opt c_id esc0
    esc0=$(grep -c 'u001b' "$main_log" 2>/dev/null || true)
    do_hold "stop codex"
    a_id=$(jq -r '.ask_id // ""' "$E2E_RT_VOX/do.json"); a_opt=$(jq -r '.choices[0] // ""' "$E2E_RT_VOX/do.json")
    do_hold "stop claude"
    b_id=$(jq -r '.ask_id // ""' "$E2E_RT_VOX/do.json"); b_opt=$(jq -r '.choices[0] // ""' "$E2E_RT_VOX/do.json")
    check_true "each card has its own id ($a_id, $b_id)" test -n "$a_id" -a -n "$b_id" -a "$a_id" != "$b_id"
    e2e_env shuush do answer "$a_id" "$a_opt" >/dev/null 2>&1
    check_eq "a click on the replaced card: nothing done, the new card still up" "not|That question changed|$b_id" \
        "$(do_res)|$(do_say)|$(jq -r '.id // ""' "$E2E_RT_VOX/do_ask.json")"
    e2e_env shuush do answer "$b_id" "$a_opt" >/dev/null 2>&1
    check_eq "the right card with another card's option: nothing done" "not|That question changed" "$(do_res)|$(do_say)"
    e2e_env shuush do leave "$a_id" >/dev/null 2>&1
    check_eq "leave on the replaced card leaves the new one up" "not|$b_id" "$(do_res)|$(jq -r '.id // ""' "$E2E_RT_VOX/do_ask.json")"
    do_press "yes"
    e2e_env shuush do say "close window" >/dev/null 2>&1
    c_id=$(jq -r '.id // ""' "$E2E_RT_VOX/do_ask.json")
    do_finish "yes"
    check_eq "a yes over a card that changed while speaking: nothing done, that card still up" "not|That question changed|$c_id" \
        "$(do_res)|$(do_say)|$(jq -r '.id // ""' "$E2E_RT_VOX/do_ask.json")"
    check_eq "no Escape reached the claude pane, no window closed" "$esc0|yes" \
        "$(grep -c 'u001b' "$main_log" 2>/dev/null || true)|$(sway_tree | jq -e --argjson p "$main_pid" '[.. | objects | select(.pid? == $p)] | length > 0' >/dev/null && echo yes)"
    e2e_env shuush do leave "$c_id" >/dev/null 2>&1
    check_eq "leave by the card's own id" "cancelled" "$(do_res)"

    local led="$E2E_HOME/.local/state/shuush/do.jsonl"
    check_true "the Do log keeps the request ids" grep -q "\"ref\": \"kitty:$MK#1111aaaa2222bbbb\"" "$led"
    check_eq "the Do log keeps no words and no prompt" "" "$(grep -E "npm test|run the tests|cargo|deploy|pnpm|gemini|kawaii" "$led")"
    local h; for h in "${HOOKS[@]}"; do pkill -f "fake_agents.py hook .* $h " 2>/dev/null || true; done
}
