# desc: the Do key held over a Chromium page with the live preedit on: delete a word, select all, copy, press End, paste and scratch that act on the textarea; a command take never composes or types in the field
SCN_TIMEOUT=300
scn_config() { DAEMON_PREEDIT=true; }
scn_run() {
    do_reset
    target_chrome || { _rec false "the browser target starts" ok failed; return; }
    page_cmd focus:ta; sleep 0.5
    take_run "um hello world again"
    check_eq "the dictation take first" delivered "$TAKE_OUTCOME"
    sleep 0.5
    local v0 v1 v2 n0 w0
    v0="$(page_value ta)"
    check_eq "the take is in the field" "Hello world again." "$v0"
    n0=$(fake_count '.type=="compositionstart" or .type=="input"')
    w0=$(wtype_lines)

    do_hold "delete last word"
    sleep 0.3
    v1="$(page_value ta)"
    check_eq "delete last word: did" "Deleted a word" "$(do_say)"
    check_true "delete last word: the field lost its last word ($v1)" bash -c "[ \${#1} -lt \${#2} ] && [ \"\${2#\"\$1\"}\" != \"\$2\" ]" _ "$v1" "$v0"

    do_hold "select all"
    do_hold "copy that"
    sleep 0.3
    check_eq "select all, then copy: the clipboard has the field" "$v1" "$(clip_get)"
    do_hold "press end"
    do_hold "paste"
    sleep 0.3
    v2="$(page_value ta)"
    check_eq "press end, then paste: the field twice" "$v1$v1" "$v2"

    local wa wb
    wa=$(wtype_lines)
    page_cmd clear; sleep 0.3
    take_run "um scratch this one"
    sleep 0.5
    wb=$(wtype_lines)
    check_eq "a second take" "Scratch this one." "$(page_value ta)"
    do_hold "scratch that"
    sleep 0.4
    check_eq "scratch that: removed the last take" "Removed the last take|" "$(do_say)|$(page_value ta)"
    do_hold "scratch that"
    check_eq "scratch that again: nothing more to remove" "Nothing to remove here" "$(do_say)"

    do_hold "press tab"
    sleep 0.3
    page_cmd dump; sleep 0.3
    check_eq "press tab: focus moves to the next field" ce "$(fake_state | jq -r '[.target[] | select(.type=="dump")] | last | .active')"

    page_cmd focus:ta; sleep 0.3
    local before n1; before="$(page_value ta)"
    do_hold "this is not a command at all"
    sleep 0.4
    check_eq "a miss in the page: the field is untouched" "miss|$before" "$(do_res)|$(page_value ta)"
    n1=$(fake_count '(.type=="compositionstart" or .type=="input") and ((.data // "") | test("command|select|copy|paste|scratch|delete|tab|end"; "i"))')
    check_eq "no command's words were ever composed or typed in the field" 0 "$n1"
    check_true "every key a command sent was a key, never text" wtype_only_keys "$w0" "$wa"
    check_true "and after the second take too" wtype_only_keys "$wb"
}
