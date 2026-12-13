#!/usr/bin/env bash
# voxtype-toggle.sh — start and stop dictation from Hyprland binds, with the
# cleanup profile that suits the focused app.
#
#   voxtype-toggle.sh            toggle (Super+Ctrl+D, the Copilot key)
#   voxtype-toggle.sh hold       F9 down: start; while hands-free, stop
#   voxtype-toggle.sh release    F9 up: stop; double-tap to keep listening
#                                hands-free until F9 is pressed again
#   voxtype-toggle.sh command    edit the selection by voice (again to stop):
#                                say "shorter", "translate to Hindi", …
#
# Every start goes through here, so the cleanup always knows which window the
# take belongs to (target_window: class, title, pid) and which profile fits:
# terminals/editors get literal technical cleanup, chat apps casual, the rest
# the default. Stopping ignores the profile (the daemon keeps the one the
# recording started with).

set -u
set -o pipefail
umask 077

# When the key event happened, in epoch ms: when the compositor spawned this
# process, not when it got to run. A press and its release are ordered and
# timed by these, so a slow start can neither turn a hold into a tap nor run
# a release before its own press. (Ticks are USER_HZ, 100 on Linux; the
# uptime and a process's start time count from the same boot clock.)
spawned_ms() {
    local stat ticks up now=$(( ${EPOCHREALTIME/./} / 1000 ))
    if read -r stat < "/proc/$$/stat" 2>/dev/null && read -r up _ < /proc/uptime 2>/dev/null; then
        stat=${stat##*) }
        read -r _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ ticks _ <<< "$stat"
        up=${up/./}
        if [[ "$ticks" =~ ^[0-9]+$ ]] && [[ "$up" =~ ^[0-9]+$ ]] && (( up >= ticks && up - ticks < 500 )); then
            now=$(( now - (up - ticks) * 10 ))
        fi
    fi
    printf '%s' "$now"
}
event_ms=$(spawned_ms)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
verb="${1:-toggle}"
CONF="${XDG_CONFIG_HOME:-$HOME/.config}/voxtype"
rt="${XDG_RUNTIME_DIR:-/run/user/$UID}/voxtype"
mkdir -p "$rt"
# shuushd (docs/shuushd.md): with PP_DAEMON=1 the Python steps below run in
# the warm daemon through shuush-call, which runs the same `python3 -I`
# command itself whenever the daemon does not answer. Read without a fork.
if [ -z "${PP_DAEMON:-}" ] && [ -r "$CONF/postprocess.env" ]; then
    while IFS= read -r _pp_line || [ -n "$_pp_line" ]; do
        case "$_pp_line" in PP_DAEMON=[01]*|PP_DAEMON=[\"\'][01]*) _pp_line=${_pp_line#PP_DAEMON=}; PP_DAEMON=${_pp_line#[\"\']} PP_DAEMON=${PP_DAEMON:0:1} ;; esac
    done < "$CONF/postprocess.env"
fi
PY=(python3 -I)
if [ "${PP_DAEMON:-0}" = 1 ] && [ -x "${SHUUSH_CALL:=${SCRIPT_DIR%/*}/bin/shuush-call}" ]; then
    PY=("$SHUUSH_CALL")
fi
# One key event at a time: a press holds this until its `record start` is
# submitted, so its release (a quick tap, a short hold) always acts on it.
# Everything started in the background closes fd 9 (9>&-).
exec 9>"$rt/shuush-start.lock"
flock 9 || exit 1
state=$(cat "$rt/state" 2>/dev/null || echo idle)
now_ms() { date +%s%3N; }
double_ms=350

# What the running voxtype can do (shuush-caps: asked of the daemon's own
# binary, cached until it changes). Anything off falls back to what stock
# voxtype does. The cached answer is read without Python when it still fits
# the daemon's binary (same path, size and mtime): a press does not wait the
# ~60 ms a Python start costs.
cap() {
    local bin="${SHUUSH_VOXTYPE_BIN:-}" pid="" cache size mtime
    cache="${XDG_RUNTIME_DIR:-}/shuush/caps.json"
    if [ -z "$bin" ] && [ -r "$rt/pid" ]; then
        read -r pid _ < "$rt/pid" 2>/dev/null || pid=""
        [[ "$pid" =~ ^[0-9]+$ ]] && bin=$(readlink "/proc/$pid/exe" 2>/dev/null) && bin=${bin% (deleted)}
    fi
    if [ -n "$bin" ] && [ -n "${XDG_RUNTIME_DIR:-}" ] && [ -r "$cache" ] \
        && read -r size mtime < <(stat -Lc '%s %.9Y' -- "$bin" 2>/dev/null); then
        jq -e --arg b "$bin" --argjson size "$size" --arg mtime "${mtime/./}" '
            .entries[$b] | select(. != null and .size == $size and (.mtime_ns | tostring) == $mtime and .probe_ok)
            | .caps as $c | [$ARGS.positional[] | $c[.]]
            | if any(. == null) then error("unknown") else all end' "$cache" --args "$@" >/dev/null 2>&1
        case $? in 0) return 0 ;; 1) return 1 ;; esac
    fi
    "${PY[@]}" "$SCRIPT_DIR/shuush_caps.py" has "$@" </dev/null 2>/dev/null
}

delivery_mode() {
    local d="${PP_DELIVERY:-}"
    if [ -z "$d" ] && [ -f "$CONF/postprocess.env" ]; then
        d=$(sed -n 's/^PP_DELIVERY="\?\([a-zA-Z0-9_-]*\)"\?.*/\1/p' "$CONF/postprocess.env" 2>/dev/null | tail -1)
    fi
    printf '%s' "${d:-daemon}"
}

mark_timing() {  # event [event ...]
    local cur dir wall=${EPOCHREALTIME//[!0-9]/}
    cur=$(cat "$rt/current_capture" 2>/dev/null || true)
    [[ "$cur" =~ ^[0-9]+$ ]] || return 0
    dir="$rt/takes/$cur"
    [ -d "$dir" ] || return 0
    # In the background, stamped now: the stop is not held up ~50 ms for it.
    "${PY[@]}" "$SCRIPT_DIR/shuush_timing.py" mark "$dir" "$@" --take-id "$cur" --wall-ms "$(( wall / 1000 ))" \
        9>&- </dev/null >/dev/null 2>&1 &
}

# A stopped take always ends in a receipt: this waits (in the background) for
# the daemon's, and writes one when the daemon goes idle without a word
# (nothing heard, a silent microphone, the daemon gone).
settle_take() {
    local cur
    cur=$(cat "$rt/current_capture" 2>/dev/null || true)
    [[ "$cur" =~ ^[0-9]+$ ]] || return 0
    # It waits up to 180 s for the take's receipt: the client waits as long.
    ( SHUUSHD_TIMEOUT_MS=200000 exec "${PY[@]}" "$SCRIPT_DIR/shuush_reliability.py" settle "$cur" ) 9>&- </dev/null >/dev/null 2>&1 &
}

# Shuush's own input method (PP_IME=shuush in postprocess.env or the
# environment; off by default): shuush-ime binds for the take, shows the live
# words as preedit, takes the final text in one commit and reads the field.
# It needs the daemon's own `[output] preedit` and `read_field` off, which
# `shuush wire` does while PP_IME=shuush. Prints the helper when it is on.
ime_bin() {
    local on="${PP_IME:-}"
    [ -n "$on" ] || on=$(sed -n 's/^PP_IME=\([a-z]*\).*/\1/p' "$CONF/postprocess.env" 2>/dev/null | tail -1)
    [ "$on" = shuush ] || return 1
    "${PY[@]}" "$SCRIPT_DIR/shuush_caps.py" ime </dev/null 2>/dev/null
}

# Started from here so that it lives only for the take: its parent is a
# subshell that waits for it (the toggle itself execs voxtype and is gone),
# and --pdeathsig ends it with that parent. It exits by itself once the take
# is delivered or cancelled and the field it went into loses focus.
start_ime() {  # take dir
    local ime live=()
    ime=$(ime_bin) || return 0
    # The fork's preview file has the words as they are heard; a take shows
    # none until its field is known not to be private.
    if cap streaming_preview && privacy_known "$2"; then live=(--live auto); fi
    if command -v setpriv >/dev/null 2>&1; then
        setpriv --pdeathsig TERM -- "$ime" serve --take "$1" "${live[@]}"
    else
        "$ime" serve --take "$1" "${live[@]}"
    fi
}

# Whether a take's field is known not to be private: the start's probe
# (below) writes the take's `privacy` file, "pending" until it has answered,
# then "known:<how>", "unknown:<why>" or "private". Waits up to ~0.6 s.
privacy_known() {  # take dir
    local i v
    for i in 1 2 3 4 5 6 7 8 9 10 11 12; do
        [ ! -e "$1/pp_private" ] || return 1
        v=$(cat "$1/privacy" 2>/dev/null || true)
        case "$v" in
            known*) return 0 ;;
            pending|"") sleep 0.05 ;;
            *) return 1 ;;
        esac
    done
    return 1
}

set_privacy() {  # take dir, verdict
    printf '%s' "$2" > "$1/privacy.tmp" && mv -f "$1/privacy.tmp" "$1/privacy"
}

# Keep the first press's audio. The timer owns neither the lock while asleep
# nor any take other than the one that armed it.
arm_tap() {  # release ms, take
    local token="$1 $2"
    printf '%s\n' "$token" > "$rt/tap_pending" || exit 1
    (
        sleep "0.$double_ms"
        exec 9>"$rt/shuush-start.lock"
        flock 9 || exit 1
        [ -f "$rt/tap_pending" ] && [ "$(<"$rt/tap_pending")" = "$token" ] || exit 0
        rm -f "$rt/tap_pending"
        [ "$(<"$rt/current_capture")" = "$2" ] && [ ! -e "$rt/do_take" ] \
            && [ ! -e "$rt/takes/$2/disposition" ] || exit 0
        case "$(cat "$rt/state" 2>/dev/null)" in
            recording|streaming) ;;
            *) [ -e "$rt/start_requested" ] || exit 0 ;;
        esac
        voxtype record cancel || exit 1
        "$SCRIPT_DIR/voxtype-outline.sh" off
        if ime=$(ime_bin); then "$ime" release; fi
        "${PY[@]}" "$SCRIPT_DIR/shuush_reliability.py" receipt "$2" cancelled
    ) 9>&- </dev/null >/dev/null 2>&1 &
}

# Queued dictation (voxtype-fork, [audio] queue_dictations): allow a new hold
# take while the previous one is still transcribing. Only on a daemon that has
# the feature and an active queue_pid. VOXTYPE_QUEUE=0 opts out.
daemon_supports_queue() {
    # Older queue builds publish queue_pid even with queue_dictations off
    # and do not pass an identity to a queued take's postprocessor.
    cap queue_dictations take_identity || return 1
    local flag="${VOXTYPE_QUEUE:-}"
    if [ -z "$flag" ] && [ -f "$CONF/postprocess.env" ]; then
        flag=$(sed -n 's/^VOXTYPE_QUEUE=\([01]\).*/\1/p' "$CONF/postprocess.env" 2>/dev/null | tail -1)
    fi
    case "$flag" in
        0) return 1 ;;
    esac
    local qpid dpid
    [ -r "$rt/queue_pid" ] && [ -r "$rt/pid" ] || return 1
    IFS= read -r qpid < "$rt/queue_pid" || true
    [[ "$qpid" =~ ^[0-9]+$ ]] || return 1
    kill -0 "$qpid" 2>/dev/null || return 1
    IFS= read -r dpid < "$rt/pid" || true
    [ "$qpid" = "$dpid" ] || return 1
    return 0
}

# Pressed while "Polishing": skip the cleanup script and type the raw
# transcript now. (A plain toggle here would queue a NEW recording that
# starts the moment the text lands.) Stock voxtype has no way to skip a cleanup
# that is running (`record stop --no-post-process` is the fork's): the press is
# ignored and the text lands when the cleanup finishes.
polishing_now() {
    if [ "$(delivery_mode)" = shuush ]; then
        python3 -I "$SCRIPT_DIR/shuush_deliver.py" skip >/dev/null 2>&1 && exit 0
    fi
    cap skip_post_process || exit 0
    # Only the identified daemon can check a captured target on the raw bypass.
    [ ! -e "$rt/current_capture" ] || cap take_identity || exit 0
    # This path skips the cleanup script, so the script will not clear the border.
    "$SCRIPT_DIR/voxtype-outline.sh" off >/dev/null 2>&1 || true
    # voxtype types the raw text now: the live words leave the field first.
    local ime
    if ime=$(ime_bin); then "$ime" end >/dev/null 2>&1 || true; fi
    exec voxtype record stop --no-post-process
}

active_window_json() {
    if command -v hyprctl >/dev/null 2>&1; then
        timeout 0.3 hyprctl activewindow -j 2>/dev/null | jq -c '{address, class, title, pid}' 2>/dev/null && return
    fi
    if command -v niri >/dev/null 2>&1; then
        timeout 0.3 niri msg -j focused-window 2>/dev/null | jq -c '{address: (.id|tostring), class: (.app_id // ""), title: (.title // ""), pid: (.pid // 0)}' 2>/dev/null && return
    fi
    if command -v swaymsg >/dev/null 2>&1; then
        timeout 0.3 swaymsg -t get_tree 2>/dev/null | jq -c '.. | objects | select(.focused? == true) | {address: (.id|tostring), class: (.app_id // .window_properties.class // ""), title: (.name // ""), pid: (.pid // 0)}' 2>/dev/null | head -1 && return
    fi
    printf '{}'
}

# The window the take started in still has focus (its address and process).
same_window() {  # address pid
    [ -n "$1" ] || return 1
    jq -ne --arg a "$1" --arg p "$2" --argjson w "$(active_window_json)" \
        '$w.address == $a and ($w.pid | tostring) == $p' >/dev/null 2>&1
}

is_terminal_class() {
    case "${1,,}" in
        # Flatpak-style ids too: com.mitchellh.ghostty, org.wezfurlong.wezterm; kuwai's float-term/drop-term.
        ghostty|*.ghostty|kitty|*.kitty|probe-kitty|alacritty|*.alacritty|foot|footclient|*.foot|wezterm|*.wezterm|konsole|*.konsole|xterm|*terminal*|*-term|tilix|*.tilix|terminator|ptyxis|*.ptyxis|kgx) return 0 ;;
    esac
    return 1
}

# The cleanup profile that suits the window (class, title).
profile_for() {
    local class="${1,,}" title="${2,,}"
    if is_terminal_class "$class" || [ "$class" = neovide ]; then printf terminal; return; fi
    case "$class" in
        # Editors and agent apps: a composer that re-renders on every key, so one paste.
        cursor|code|code-oss|zed|dev.zed*|com.t3tools.t3code|t3-code|t3code|devin-desktop*|claude|claude-desktop|chatgpt|codex|warp|jetbrains-*|obsidian) printf agent ;;
        zapzap|slack|discord|vesktop|webcord|telegram*|whatsapp*|signal*|beeper*|ferdium*|franz*|element|fractal|teams*|zulip|mattermost*|caprine|*messenger*) printf chat ;;
        zen*|firefox*|librewolf*|chromium*|google-chrome*|brave*|vivaldi*|microsoft-edge*|thorium*)
            # A browser: the site, from its window title.
            case "$title" in
                *chatgpt*|*claude*|*gemini*|*perplexity*|*t3.chat*|*"v0 by vercel"*|*bolt.new*|*lovable*) printf agent ;;
                *github*|*gitlab*|*linear*|*jira*|*"stack overflow"*|*localhost*|*vercel*|*supabase*|*codepen*) printf terminal ;;
                *whatsapp*|*slack*|*discord*|*telegram*|*messenger*|*" / x"*|*instagram*|*reddit*) printf chat ;;
            esac ;;
    esac
}

# Everything the take needs before the recorder starts is cheap: the window,
# its profile, the take's id. Reading the field, the screen, the selection,
# the clipboard and the shell, and publishing the take's recognition terms,
# run after `voxtype record start`, in the background, bound to this take's
# directory and the window and pane focused at the press.
start() {  # [profile]
    [ ! -e "$rt/start_requested" ] || return 0
    local released="" early_tap=0 muted="" mute_pid
    if [ "$verb" = hold ] && [ -r "$rt/released" ]; then
        read -r released < "$rt/released" || released=""
        rm -f "$rt/released"
    fi
    if [[ "$released" =~ ^[0-9]+$ ]] && [ "$released" -ge "$event_ms" ]; then
        # A hold that was already over before its press ran records nothing.
        [ $(( released - event_ms )) -lt "${VOXTYPE_TAP_MS:-300}" ] || exit 0
        early_tap=1
    fi
    # A muted microphone records silence: say so instead of starting a take.
    # Asked alongside the compositor, so it costs no time of its own.
    muted=$(mktemp "$rt/.muted.XXXXXX") || muted=""
    if [ -n "$muted" ]; then
        { timeout 0.3 wpctl get-volume @DEFAULT_AUDIO_SOURCE@ > "$muted" 2>/dev/null; } 9>&- &
        mute_pid=$!
    fi
    take="${EPOCHREALTIME/./}000"
    dir="$rt/takes/$take"
    mkdir -p "$rt/takes" && mkdir "$dir" || exit 1
    win=$(active_window_json)
    [ -n "$win" ] || win='{}'
    if [ -n "$muted" ]; then
        wait "$mute_pid" 2>/dev/null
        local level=""
        read -r level < "$muted" 2>/dev/null || true
        rm -f "$muted"
        if [[ "$level" == *MUTED* ]]; then
            rm -rf -- "$dir"
            msg="Microphone is muted · Ctrl+Alt+M turns it on"
            { qs ipc -p "${KUWAI_SHELL:-$HOME/.local/share/kuwai/shell}" call moment say "$msg" >/dev/null 2>&1 \
                || notify-send -a Voxtype -t 4000 "$msg" 2>/dev/null; } 9>&-
            exit 0
        fi
    fi
    rm -f "$rt/handsfree" "$rt/tap_pending"
    # What the last take ended in goes into the reliability ledger before this one
    # overwrites outcome.json (background, no text, no wait).
    "${PY[@]}" "$SCRIPT_DIR/shuush_reliability.py" record 9>&- </dev/null >/dev/null 2>&1 &
    printf '%s' "$win" > "$dir/target_window" || exit 1
    # Nothing is read from the screen, the selection or the clipboard, and no
    # live words are shown, until the probe below knows the field.
    set_privacy "$dir" pending || exit 1
    if [ -e "$rt/sensitive_field" ] && "${PY[@]}" "$SCRIPT_DIR/shuush_caps.py" sensitive </dev/null; then
        : > "$dir/pp_private"
        set_privacy "$dir" private
    fi
    local w_addr="" w_cls="" w_title="" w_pid=0
    # A non-blank separator: an empty title must not shift the fields.
    IFS=$'\x1f' read -r w_addr w_cls w_title w_pid < <(jq -r '[.address // "", .class // "", (.title // "" | gsub("[\\n\\r\\u001f]"; " ")), (.pid // 0 | tostring)] | join("\u001f")' <<< "$win" 2>/dev/null) || true
    [[ "$w_pid" =~ ^[0-9]+$ ]] || w_pid=0
    # Readers of the original flat files include the outline and older HUDs.
    ln -s "$dir/target_window" "$dir/window.link" && mv -Tf "$dir/window.link" "$rt/target_window" || exit 1
    # The focused field's box, for the pill to sit above it: the last take's
    # is gone before this one's can be read (voxtype_screen_ctx.py writes it).
    rm -f "$rt/field_box.json"
    profile="${1:-}"
    [ -n "$profile" ] || profile=$(profile_for "$w_cls" "$w_title")
    printf '%s' "${profile:-default}" > "$dir/target_profile" || exit 1
    ln -s "$dir/target_profile" "$dir/profile.link" && mv -Tf "$dir/profile.link" "$rt/target_profile" || exit 1
    printf '%s' "$take" > "$dir/id.tmp" && mv "$dir/id.tmp" "$rt/current_capture" || exit 1
    # The durable journal's first line for this take (no text, no wait).
    ( exec "${PY[@]}" "$SCRIPT_DIR/shuush_reliability.py" start "$take" ) 9>&- </dev/null >/dev/null 2>&1 &
    if cap take_identity; then
        # The cleanup reads this answer back instead of asking again.
        : > "$dir/take_identity"
        printf '%s' "$take" > "$dir/id.tmp" && mv "$dir/id.tmp" "$rt/take_id" || exit 1
    else
        rm -f "$rt/take_id"
    fi
    # The profile voxtype records with. In PP_DELIVERY=shuush mode a stock
    # daemon gets none, so it uses [output.post_process] (fallback_on_empty =
    # false and trim = false apply there; stock profiles hardcode
    # fallback_on_empty = true); the cleanup reads target_profile instead. A
    # [profiles.default] (its vocabulary) is used when no other profile is.
    local record_profile=""
    if [ -n "$profile" ] && { [ "$(delivery_mode)" != shuush ] || ! cap handoff; }; then
        record_profile=$profile
    elif grep -qE '^[[:space:]]*\[profiles\.default[].]' "$CONF/config.toml" 2>/dev/null; then
        record_profile=default
    fi
    if [ "$verb" = hold ]; then
        printf '%s %s\n' "$event_ms" "$take" > "$rt/hold_start"
    fi
    if ! voxtype record start ${record_profile:+--profile "$record_profile"}; then
        rm -f "$rt/hold_start"
        exit 1
    fi
    # Counts only: how long the press waited for the recorder.
    printf '%s\n' "$(( ${EPOCHREALTIME/./} / 1000 - event_ms ))" > "$dir/start_ms"
    if [ "$early_tap" = 1 ]; then
        rm -f "$rt/hold_start"
        arm_tap "$released" "$take"
    fi

    local terminal=0 is_kitty=0
    if is_terminal_class "$w_cls"; then terminal=1; fi
    [[ "${w_cls,,}" =~ (^|[-._])kitty($|[-._]) ]] && is_kitty=1
    # Superwhisper-style context capture: highlighted primary selection,
    # clipboard baseline hash, AT-SPI/kitty screen+draft context and the
    # take's recognition terms, while you speak, so neither the press nor the
    # stop waits for them.
    (
        trap ': > "$dir/context_done"; if [ -e "$dir/pp_private" ]; then rm -f "$dir"/take_{selection,clip,clip_start,screen_ctx.json} "$dir/command_selection" "$dir/context-vocabulary.json" "$dir/terminal-vocabulary.json"; fi' EXIT
        # A previous take's terms must not bias this one: empty them now
        # (unless a newer take has started), then publish this take's own.
        { flock 8 && [ "$(cat "$rt/current_capture" 2>/dev/null)" = "$take" ] \
            && printf '[]\n' > "$rt/.terms.$take" && mv -f "$rt/.terms.$take" "$rt/terminal-vocabulary.json"; } 8>"$rt/terms.lock"
        vocab_args=(--profile "$record_profile" --config "$CONF/config.toml")
        [ "$terminal" = 0 ] || vocab_args+=(--terminal)
        "${PY[@]}" "$SCRIPT_DIR/shuush_take_vocab.py" "$dir" "${vocab_args[@]}" </dev/null >/dev/null 2>&1 &
        [ ! -e "$dir/pp_private" ] || exit 0
        sc_on=$(sed -n 's/^PP_SCREEN_CONTEXT=\([01]\).*/\1/p' "$CONF/postprocess.env" 2>/dev/null | tail -1)
        # The pane and its PTY, as focused at the press: every later reader
        # uses this identity even if another split gains focus.
        k_sock="" k_pane="" k_child="" k_pty=""
        if [ "$is_kitty" = 1 ]; then
            k_sock="${XDG_RUNTIME_DIR:-/run/user/$UID}/mykitty-$w_pid"
            if [[ "$w_pid" =~ ^[1-9][0-9]*$ ]] && [ -S "$k_sock" ]; then
                k_info=$(timeout 0.2 kitten @ --to "unix:$k_sock" ls --match state:focused 2>/dev/null \
                    | jq -er '[.[].tabs[].windows[]] | if length == 1 then .[0] | [.id, .pid] | @tsv else empty end') || k_info=""
                IFS=$'\t' read -r k_pane k_child <<< "$k_info"
                if [[ "$k_pane" =~ ^[0-9]{1,10}$ ]] && [[ "$k_child" =~ ^[1-9][0-9]*$ ]]; then
                    printf '%s' "$k_pane" > "$dir/kitty_pane"
                    k_pty=$(readlink "/proc/$k_child/fd/0" 2>/dev/null) || k_pty=""
                    [[ "$k_pty" =~ ^/dev/pts/[0-9]+$ ]] || k_pty=""
                    printf '%s\t%s\n' "$k_child" "$k_pty" > "$dir/shell_pane"
                else
                    k_pane=""
                fi
            fi
        fi
        # Focus that moved on since the press: the field is not this take's.
        if [ -n "$w_addr" ] && ! same_window "$w_addr" "$w_pid"; then
            [ "$(cat "$dir/privacy" 2>/dev/null)" != pending ] || set_privacy "$dir" "unknown:focus moved"
            exit 0
        fi
        # The field first: a password field, a terminal at a no-echo prompt,
        # or a field nobody can tell is private (voxtype_screen_ctx.py).
        args=()
        if [ "${sc_on:-1}" != 1 ] || [ "$is_kitty" = 1 ]; then args+=(--sensitivity-only); fi
        if [ "$is_kitty" = 1 ]; then args+=(--tty "$k_pty"); fi
        [ -n "$w_addr" ] && args+=(--field-box "$rt/field_box.json" --address "$w_addr")
        ctx=$(timeout 0.45 python3 -I "$SCRIPT_DIR/voxtype_screen_ctx.py" "$w_pid" "$w_cls" "$w_title" "${args[@]}") || ctx=""
        verdict=$(jq -r 'if (.private | type) != "boolean" then "unknown:no answer"
                         elif .password == true then "private"
                         elif .private then "unknown:" + (.why // "")
                         else "known:" + (.known // "") end' <<< "$ctx" 2>/dev/null) || verdict=""
        # A verdict already given (the sensitive marker) is never replaced.
        [ "$(cat "$dir/privacy" 2>/dev/null)" = pending ] || exit 0
        case "$verdict" in
            known:*) ;;
            private)
                : > "$dir/pp_private"
                set_privacy "$dir" private
                exit 0 ;;
            *)
                # The cleanup may still learn the field from the input method;
                # it reads why here.
                [ -n "$ctx" ] && printf '%s' "$ctx" > "$dir/context.tmp" && mv "$dir/context.tmp" "$dir/take_screen_ctx.json"
                set_privacy "$dir" "${verdict:-unknown:no answer}"
                exit 0 ;;
        esac
        [ ! -e "$dir/pp_private" ] || exit 0
        if [ -n "$w_addr" ] && ! same_window "$w_addr" "$w_pid"; then
            set_privacy "$dir" "unknown:focus moved"
            exit 0
        fi
        if field=$(jq -ce '.field | objects' <<< "$ctx"); then
            printf '%s' "$field" > "$dir/target_field.tmp" && mv "$dir/target_field.tmp" "$dir/target_field"
        fi
        set_privacy "$dir" "$verdict"
        if [ "${1:-}" = command ]; then
            timeout 0.4 wl-paste --primary --no-newline 2>/dev/null | head -c 12000 > "$dir/command_selection"
        fi
        sel=$(timeout 0.15 wl-paste --primary --no-newline 2>/dev/null | head -c 600 || true)
        if [ -n "${sel//[[:space:]]/}" ]; then
            printf '%s' "$sel" > "$dir/take_selection"
        else
            rm -f "$dir/take_selection"
        fi
        now_s=$(date +%s)
        clip_types=""
        clip=""
        if clip_types=$(timeout 0.15 wl-paste --list-types 2>/dev/null); then
            if grep -qx 'x-kde-passwordManagerHint' <<<"$clip_types"; then
                rm -f "$dir/take_clip"
                printf 'secret\n%s\n' "$now_s" > "$dir/take_clip_start"
            else
                clip=$(timeout 0.15 wl-paste --no-newline 2>/dev/null | head -c 800 || true)
                if [ -n "${clip//[[:space:]]/}" ]; then
                    chash=$(printf '%s' "$clip" | sha256sum | awk '{print $1}')
                    self_hash=$(awk 'NR==1{print $1}' "$rt/clip_self_hash" 2>/dev/null || true)
                    prev_hash=$(awk 'NR==1{print $1}' "$rt/clip_seen" 2>/dev/null || true)
                    prev_ts=$(awk 'NR==2{print $1}' "$rt/clip_seen" 2>/dev/null || echo 0)
                    if [ "$chash" != "$self_hash" ] && [ "$chash" != "$prev_hash" ]; then
                        printf '%s\n%s\n' "$chash" "$now_s" > "$rt/clip_seen"
                        prev_ts=$now_s
                    fi
                    if [ "$chash" != "$self_hash" ] && [ $(( now_s - prev_ts )) -le 15 ]; then
                        printf '%s' "$clip" > "$dir/take_clip"
                    else
                        rm -f "$dir/take_clip"
                    fi
                    printf '%s\n%s\n' "$chash" "$now_s" > "$dir/take_clip_start"
                else
                    rm -f "$dir/take_clip"
                    printf 'empty\n%s\n' "$now_s" > "$dir/take_clip_start"
                fi
            fi
        else
            rm -f "$dir/take_clip" "$dir/take_clip_start"
        fi
        if [ "${sc_on:-1}" = 1 ] && [ "$is_kitty" = 1 ] && [ -n "$k_pane" ] && [ -n "$k_pty" ]; then
            ktxt=$(timeout 0.35 kitten @ --to "unix:$k_sock" get-text --match "id:$k_pane" --extent screen)
            ctx=$(jq -c --arg s "$ktxt" '.screen=$s' <<< "$ctx")
        fi
        # Any terminal (Ghostty can't be read at all): the shell's folder, branch, file and script
        # names and recent command names, added to an answer the privacy check already gave.
        shell_args=("$w_pid")
        if [ "$is_kitty" = 1 ]; then shell_args+=(--pane "$k_child" "$k_pty"); fi
        if [ "$terminal" = 1 ] && [ "${sc_on:-1}" = 1 ] && [ -n "$ctx" ] \
            && jq -e '(.private == false) and (.password == false)' <<< "$ctx" >/dev/null 2>&1 \
            && shtxt=$(timeout 0.3 "${PY[@]}" "$SCRIPT_DIR/shuush_shell_ctx.py" "${shell_args[@]}" </dev/null 2>/dev/null) && [ -n "$shtxt" ]; then
            ctx=$(jq -c --arg s "$shtxt" '.screen = (if (.screen // "") == "" then $s else .screen + "\n" + $s end)' <<< "$ctx")
        fi
        printf '%s' "$ctx" > "$dir/context.tmp" && mv "$dir/context.tmp" "$dir/take_screen_ctx.json"
    ) 9>&- >/dev/null 2>&1 &
    # A thicker border on that window until the text lands. Color is left alone.
    ( "$SCRIPT_DIR/voxtype-outline.sh" on ) 9>&- </dev/null >/dev/null 2>&1 &
    ( start_ime "$take" "$dir"; : ) 9>&- </dev/null >/dev/null 2>&1 &
    ( if cap release_tail_ms; then echo 1; else echo 0; fi > "$dir/native_tail.tmp" \
        && mv "$dir/native_tail.tmp" "$dir/native_tail" ) 9>&- </dev/null >/dev/null 2>&1 &
    # Speculative cleanup while you speak (PP_SPECULATIVE=1, shuush_speed.py).
    if [ "${PP_SPECULATIVE:-$(sed -n 's/^PP_SPECULATIVE=\([01]\).*/\1/p' "$CONF/postprocess.env" 2>/dev/null | tail -1)}" = 1 ]; then
        ( exec python3 -I "$SCRIPT_DIR/shuush_speed.py" spawn "$take" "$dir" ) 9>&- </dev/null >/dev/null 2>&1 &
    fi
    # Keep stopped/cancelled captures out of the runtime directory long term.
    find "$rt/takes" -mindepth 1 -maxdepth 1 -type d -name '[0-9]*' -mmin +1440 -exec rm -rf -- {} + 9>&- </dev/null >/dev/null 2>&1 &
    exit 0
}

# Uptime and process start are quantized to 10 ms. Adjacent events can
# appear a few ms reversed even when both handlers ran in the right order.
if [ "$verb" = hold ] && [ -f "$rt/tap_pending" ]; then
    read -r tap_at tap_take < "$rt/tap_pending"
    if [[ "$tap_at" =~ ^[0-9]+$ && "$tap_take" =~ ^[0-9]+$ ]] \
        && [ "$(<"$rt/current_capture")" = "$tap_take" ] && [ ! -e "$rt/do_take" ] \
        && [ ! -e "$rt/takes/$tap_take/disposition" ] \
        && (( event_ms + 10 >= tap_at && event_ms - tap_at <= double_ms )); then
        rm -f "$rt/tap_pending"
        printf '%s %s second\n' "$event_ms" "$tap_take" > "$rt/hold_start"
        released=""
        [ -r "$rt/released" ] && read -r released < "$rt/released"
        rm -f "$rt/released"
        [[ "$released" =~ ^[0-9]+$ ]] && (( released + 10 >= event_ms )) || exit 0
        event_ms=$released
        verb=release
    fi
fi

case "$verb" in
    toggle)
        case "$state" in
            transcribing) polishing_now ;;
            idle|"") start ;;
            *)
                rm -f "$rt/handsfree" "$rt/hold_start" "$rt/tap_pending"
                mark_timing key_release daemon_stop
                settle_take
                exec voxtype record toggle ;;
        esac ;;

    hold|finish)
        if [ "$verb" = finish ]; then
            [[ "$state" = recording || "$state" = streaming ]] && [ -n "${2:-}" ] \
                && [ "$(<"$rt/current_capture")" = "$2" ] || exit 0
        fi
        case "$state" in
            idle|"")
                rm -f "$rt/hold_ignore_release"
                start ;;
            transcribing)
                if daemon_supports_queue; then
                    rm -f "$rt/hold_ignore_release"
                    start
                else
                    : > "$rt/hold_ignore_release"
                    exit 0
                fi ;;
            recording|streaming)
                [ ! -e "$rt/do_take" ] || exit 0
                if [ "$verb" = hold ] && [ -f "$rt/hold_start" ]; then
                    read -r _ down_take _ < "$rt/hold_start"
                    [ -n "$down_take" ] && [ "$down_take" = "$(<"$rt/current_capture")" ] && exit 0
                fi
                # Hands-free (or a toggle take): this press ends it, and
                # its release must not count as a tap.
                : > "$rt/hold_ignore_release"
                rm -f "$rt/handsfree" "$rt/hold_start" "$rt/tap_pending"
                mark_timing key_release daemon_stop
                settle_take
                exec voxtype record stop ;;
            *)
                : > "$rt/hold_ignore_release"
                exit 0 ;;
        esac ;;

    release)
        if [ -f "$rt/hold_ignore_release" ]; then
            rm -f "$rt/hold_ignore_release"
            exit 0
        fi
        # The press this release belongs to (its event time and take). The
        # press held the lock until its start was submitted, so it is here
        # unless the press had not run yet: then it reads `released`.
        pressed="" hold_take="" phase=""
        [ -r "$rt/hold_start" ] && read -r pressed hold_take phase < "$rt/hold_start"
        if ! [[ "$pressed" =~ ^[0-9]+$ ]] || (( event_ms + 10 < pressed )); then
            printf '%s\n' "$event_ms" > "$rt/released"
            exit 0
        fi
        rm -f "$rt/hold_start"
        # A take that is no longer the current one is not this release's to stop.
        if [ -n "$hold_take" ] && [ "$(cat "$rt/current_capture" 2>/dev/null)" != "$hold_take" ]; then
            exit 0
        fi
        [ "$(cat "$rt/cancelled" 2>/dev/null || echo 0)" -ge "$pressed" ] 2>/dev/null && exit 0
        held=$(( event_ms - pressed ))
        if [ "$held" -lt "${VOXTYPE_TAP_MS:-300}" ] && [[ "$hold_take" =~ ^[0-9]+$ ]]; then
            if [ "$phase" = second ]; then
                now_ms > "$rt/handsfree"
            else
                arm_tap "$event_ms" "$hold_take"
            fi
            exit 0
        fi
        # Signals coalesce: a stop sent before the daemon has taken the start
        # (it removes start_requested then) could be handled while idle.
        if [ -e "$rt/start_requested" ]; then
            deadline=$(( $(now_ms) + 10000 ))
            while [ -e "$rt/start_requested" ] && [ "$(now_ms)" -lt "$deadline" ]; do
                sleep 0.005
            done
        fi
        # Short release tail so the last syllable isn't clipped when lifting off F9.
        # Skipped when the daemon has its own adaptive tail (voxtype-fork's
        # release_tail_ms) and it is configured, in its config file or through
        # its environment variable (VOXTYPE_RELEASE_TAIL_MS is the daemon's; this
        # script's own length is PP_RELEASE_TAIL_MS). A daemon without the
        # feature ignores both, so this script's tail applies.
        native_tail=0
        if [ -n "${VOXTYPE_RELEASE_TAIL_MS:-}" ] || grep -qE '^\s*release_tail_ms\s*=' "$CONF/config.toml" 2>/dev/null; then
            # Asked at record start (start), so the release does not wait on the probe.
            cur_dir="$rt/takes/$(cat "$rt/current_capture" 2>/dev/null)"
            if [ -f "$cur_dir/native_tail" ]; then
                native_tail=$(cat "$cur_dir/native_tail")
            else
                cap release_tail_ms && native_tail=1
            fi
        fi
        if [ "$native_tail" = 0 ]; then
            tail_ms=$(sed -n 's/^PP_RELEASE_TAIL_MS=\([0-9]*\).*/\1/p' "$CONF/postprocess.env" 2>/dev/null | tail -1)
            tail_ms="${tail_ms:-200}"
            if [ "$tail_ms" -gt 0 ] 2>/dev/null; then
                mark_timing key_release
                sleep "$(awk -v m="$tail_ms" 'BEGIN{printf "%.3f", m/1000}')"
                mark_timing daemon_stop
            else
                mark_timing key_release daemon_stop
            fi
        else
            mark_timing key_release daemon_stop
        fi
        # Cancelled since the press: that take is gone, and a new one isn't ours to stop.
        [ "$(cat "$rt/cancelled" 2>/dev/null || echo 0)" -ge "$pressed" ] 2>/dev/null && exit 0
        settle_take
        exec voxtype record stop ;;

    command)
        case "$state" in
            transcribing) polishing_now ;;
            idle|"") ;;
            *)
                mark_timing key_release daemon_stop
                settle_take
                exec voxtype record stop ;;
        esac
        start command ;;

    *)
        echo "usage: voxtype-toggle.sh [toggle|hold|release|command]" >&2
        exit 2 ;;
esac
