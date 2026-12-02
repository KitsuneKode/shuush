#!/usr/bin/env bash
# voxtype-toggle.sh — start and stop dictation from Hyprland binds, with the
# cleanup profile that suits the focused app.
#
#   voxtype-toggle.sh            toggle (Super+Ctrl+D, the Copilot key)
#   voxtype-toggle.sh hold       F9 down: start; while hands-free, stop
#   voxtype-toggle.sh release    F9 up: stop; after a tap (under 300 ms) keep
#                                listening hands-free until F9 is pressed again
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
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
verb="${1:-toggle}"
CONF="${XDG_CONFIG_HOME:-$HOME/.config}/voxtype"
rt="${XDG_RUNTIME_DIR:-/run/user/$UID}/voxtype"
mkdir -p "$rt"
state=$(cat "$rt/state" 2>/dev/null || echo idle)
now_ms() { date +%s%3N; }

# What the running voxtype can do (shuush-caps: asked of the daemon's own
# binary, cached until it changes). Anything off falls back to what stock
# voxtype does.
cap() { python3 -I "$SCRIPT_DIR/shuush_caps.py" has "$@" 2>/dev/null; }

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
    python3 -I "$SCRIPT_DIR/shuush_timing.py" mark "$dir" "$@" --take-id "$cur" --wall-ms "$(( wall / 1000 ))" \
        9>&- </dev/null >/dev/null 2>&1 &
}

# A stopped take always ends in a receipt: this waits (in the background) for
# the daemon's, and writes one when the daemon goes idle without a word
# (nothing heard, a silent microphone, the daemon gone).
settle_take() {
    local cur
    cur=$(cat "$rt/current_capture" 2>/dev/null || true)
    [[ "$cur" =~ ^[0-9]+$ ]] || return 0
    ( exec python3 -I "$SCRIPT_DIR/shuush_reliability.py" settle "$cur" ) 9>&- </dev/null >/dev/null 2>&1 &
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
    python3 -I "$SCRIPT_DIR/shuush_caps.py" ime 2>/dev/null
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
        hyprctl activewindow -j 2>/dev/null | jq -c '{address, class, title, pid}' 2>/dev/null && return
    fi
    if command -v niri >/dev/null 2>&1; then
        niri msg -j focused-window 2>/dev/null | jq -c '{address: (.id|tostring), class: (.app_id // ""), title: (.title // ""), pid: (.pid // 0)}' 2>/dev/null && return
    fi
    if command -v swaymsg >/dev/null 2>&1; then
        swaymsg -t get_tree 2>/dev/null | jq -c '.. | objects | select(.focused? == true) | {address: (.id|tostring), class: (.app_id // .window_properties.class // ""), title: (.name // ""), pid: (.pid // 0)}' 2>/dev/null | head -1 && return
    fi
    printf '{}'
}

start() {  # [profile]
    # Concurrent hotkey processes must publish and submit one start at a time.
    exec 9>"$rt/shuush-start.lock"
    flock -n 9 || return 0
    [ ! -e "$rt/start_requested" ] || return 0
    [ "$(cat "$rt/state" 2>/dev/null || echo idle)" = "$state" ] || return 0
    # A muted microphone records silence: say so instead of starting a take.
    if wpctl get-volume @DEFAULT_AUDIO_SOURCE@ 2>/dev/null | grep -q MUTED; then
        msg="Microphone is muted · Ctrl+Alt+M turns it on"
        qs ipc -p "${KUWAI_SHELL:-$HOME/.local/share/kuwai/shell}" call moment say "$msg" >/dev/null 2>&1 \
            || notify-send -a Voxtype -t 4000 "$msg" 2>/dev/null
        exit 0
    fi
    rm -f "$rt/handsfree"
    # What the last take ended in goes into the reliability ledger before this one
    # overwrites outcome.json (background, no text, no wait).
    python3 -I "$SCRIPT_DIR/shuush_reliability.py" record 9>&- </dev/null >/dev/null 2>&1 &
    take=$(date +%s%N)
    dir="$rt/takes/$take"
    mkdir -p "$rt/takes" && mkdir "$dir" || exit 1
    win=$(active_window_json)
    [ -n "$win" ] || win='{}'
    printf '%s' "$win" > "$dir/target_window" || exit 1
    # Nothing is read from the screen, the selection or the clipboard, and no
    # live words are shown, until the probe below knows the field.
    set_privacy "$dir" pending || exit 1
    if [ -e "$rt/sensitive_field" ] && python3 -I "$SCRIPT_DIR/shuush_caps.py" sensitive; then
        : > "$dir/pp_private"
        set_privacy "$dir" private
    fi
    # Snapshot the pane and its PTY before the recorder starts. Every
    # later reader uses this identity even if another split gains focus.
    local k_pid k_sock="" k_pane="" k_child="" k_pty="" k_info is_kitty=0
    if k_pid=$(jq -er 'select((.class // "") | test("(^|[-._])kitty($|[-._])"; "i")) | .pid // 0' <<< "$win" 2>/dev/null); then
        is_kitty=1
        k_sock="${XDG_RUNTIME_DIR:-/run/user/$UID}/mykitty-$k_pid"
        if [[ "$k_pid" =~ ^[1-9][0-9]*$ ]] && [ -S "$k_sock" ]; then
            k_info=$(timeout 0.2 kitten @ --to "unix:$k_sock" ls --match state:focused 2>/dev/null \
                | jq -er '[.[].tabs[].windows[]] | if length == 1 then .[0] | [.id, .pid] | @tsv else empty end') || k_info=""
            IFS=$'\t' read -r k_pane k_child <<< "$k_info"
            if [[ "$k_pane" =~ ^[0-9]{1,10}$ ]] && [[ "$k_child" =~ ^[1-9][0-9]*$ ]]; then
                printf '%s' "$k_pane" > "$dir/kitty_pane"
                k_pty=$(readlink "/proc/$k_child/fd/0" 2>/dev/null) || k_pty=""
                [[ "$k_pty" =~ ^/dev/pts/[0-9]+$ ]] || k_pty=""
            else
                k_pane=""
            fi
        fi
    fi
    # Readers of the original flat files include the outline and older HUDs.
    ln -s "$dir/target_window" "$dir/window.link" && mv -Tf "$dir/window.link" "$rt/target_window" || exit 1
    # A thicker border on that window until the text lands. Color is left alone.
    "$SCRIPT_DIR/voxtype-outline.sh" on >/dev/null 2>&1 || true
    # The focused field's box, for the pill to sit above it: the last take's
    # is gone before this one's can be read (voxtype_screen_ctx.py writes it).
    rm -f "$rt/field_box.json"
    # Superwhisper-style context capture at record start: highlighted primary
    # selection, clipboard baseline hash, AND AT-SPI/kitty screen+draft context
    # all run in the background while you speak, so stop->type pays 0 ms for them.
    (
        [ ! -e "$dir/pp_private" ] || exit 0
        trap 'if [ -e "$dir/pp_private" ]; then rm -f "$dir"/take_{selection,clip,clip_start,screen_ctx.json} "$dir/command_selection"; fi' EXIT
        sc_on=$(sed -n 's/^PP_SCREEN_CONTEXT=\([01]\).*/\1/p' "$CONF/postprocess.env" 2>/dev/null | tail -1)
        w_cls=$(jq -r '.class // empty' <<< "$win")
        w_title=$(jq -r '.title // empty' <<< "$win")
        w_pid=$(jq -r '.pid // 0' <<< "$win")
        # The field first: a password field, a terminal at a no-echo prompt,
        # or a field nobody can tell is private (voxtype_screen_ctx.py).
        args=()
        if [ "${sc_on:-1}" != 1 ] || [ "$is_kitty" = 1 ]; then args+=(--sensitivity-only); fi
        if [ "$is_kitty" = 1 ]; then args+=(--tty "$k_pty"); fi
        w_addr=$(jq -r '.address // empty' <<< "$win")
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
        case "$(tr '[:upper:]' '[:lower:]' <<< "$w_cls")" in
            ghostty|*.ghostty|kitty|*.kitty|probe-kitty|alacritty|*.alacritty|foot|footclient|*.foot|wezterm|*.wezterm|konsole|*.konsole|xterm|*terminal*|*-term|tilix|*.tilix|terminator|ptyxis|*.ptyxis|kgx)
                if [ "${sc_on:-1}" = 1 ] && [ -n "$ctx" ] && jq -e '(.private == false) and (.password == false)' <<< "$ctx" >/dev/null 2>&1 \
                   && shtxt=$(timeout 0.3 python3 -I "$SCRIPT_DIR/shuush_shell_ctx.py" "${shell_args[@]}" 2>/dev/null) && [ -n "$shtxt" ]; then
                    ctx=$(jq -c --arg s "$shtxt" '.screen = (if (.screen // "") == "" then $s else .screen + "\n" + $s end)' <<< "$ctx")
                fi ;;
        esac
        printf '%s' "$ctx" > "$dir/context.tmp" && mv "$dir/context.tmp" "$dir/take_screen_ctx.json"
    ) 9>&- >/dev/null 2>&1 &
    profile="${1:-}"
    if [ -z "$profile" ]; then
        class=$(printf '%s' "$win" | jq -r '.class // empty' 2>/dev/null | tr '[:upper:]' '[:lower:]')
        case "$class" in
            # Flatpak-style ids too: com.mitchellh.ghostty, org.wezfurlong.wezterm; kuwai's float-term/drop-term.
            ghostty|*.ghostty|kitty|*.kitty|probe-kitty|alacritty|*.alacritty|foot|footclient|*.foot|wezterm|*.wezterm|konsole|*.konsole|xterm|*terminal*|*-term|tilix|*.tilix|terminator|ptyxis|*.ptyxis|kgx|neovide)
                profile=terminal ;;
            # Editors and agent apps: a composer that re-renders on every key, so one paste.
            cursor|code|code-oss|zed|dev.zed*|com.t3tools.t3code|devin-desktop*|jetbrains-*|obsidian)
                profile=agent ;;
            zapzap|slack|discord|vesktop|webcord|telegram*|whatsapp*|signal*|beeper*|ferdium*|franz*)
                profile=chat ;;
            zen*|firefox*|librewolf*|chromium*|google-chrome*|brave*|vivaldi*|microsoft-edge*|thorium*)
                # A browser: the site, from its window title.
                title=$(printf '%s' "$win" | jq -r '.title // empty' 2>/dev/null | tr '[:upper:]' '[:lower:]')
                case "$title" in
                    *chatgpt*|*claude*|*gemini*|*perplexity*|*t3.chat*|*"v0 by vercel"*|*bolt.new*|*lovable*) profile=agent ;;
                    *github*|*gitlab*|*linear*|*jira*|*"stack overflow"*|*localhost*|*vercel*|*supabase*|*codepen*) profile=terminal ;;
                    *whatsapp*|*slack*|*discord*|*telegram*|*messenger*|*" / x"*|*instagram*|*reddit*) profile=chat ;;
                esac ;;
        esac
    fi
    printf '%s' "${profile:-default}" > "$dir/target_profile" || exit 1
    ln -s "$dir/target_profile" "$dir/profile.link" && mv -Tf "$dir/profile.link" "$rt/target_profile" || exit 1
    printf '%s' "$take" > "$dir/id.tmp" && mv "$dir/id.tmp" "$rt/current_capture" || exit 1
    # The durable journal's first line for this take (no text, no wait).
    ( exec python3 -I "$SCRIPT_DIR/shuush_reliability.py" start "$take" ) 9>&- </dev/null >/dev/null 2>&1 &
    if cap take_identity; then
        # The cleanup reads this answer back instead of asking again (~40 ms).
        : > "$dir/take_identity"
        printf '%s' "$take" > "$dir/id.tmp" && mv "$dir/id.tmp" "$rt/take_id" || exit 1
    else
        rm -f "$rt/take_id"
    fi
    ( start_ime "$take" "$dir"; : ) 9>&- </dev/null >/dev/null 2>&1 &
    ( if cap release_tail_ms; then echo 1; else echo 0; fi > "$dir/native_tail.tmp" \
        && mv "$dir/native_tail.tmp" "$dir/native_tail" ) 9>&- </dev/null >/dev/null 2>&1 &
    # Speculative cleanup while you speak (PP_SPECULATIVE=1, shuush_speed.py).
    if [ "${PP_SPECULATIVE:-$(sed -n 's/^PP_SPECULATIVE=\([01]\).*/\1/p' "$CONF/postprocess.env" 2>/dev/null | tail -1)}" = 1 ]; then
        ( exec python3 -I "$SCRIPT_DIR/shuush_speed.py" spawn "$take" "$dir" ) 9>&- </dev/null >/dev/null 2>&1 &
    fi
    # The terminal profile's recognition vocabulary ([profiles.terminal.vocabulary] terms_file):
    # this shell's command, script and file names. Written before the take starts, since the
    # daemon reloads it at a take's start when it changed; [] when no shell is found.
    if [ "$profile" = terminal ]; then
        tpid=$(jq -r '.pid // 0' <<< "$win" 2>/dev/null)
        term_args=("${tpid:-0}")
        if [ "$is_kitty" = 1 ]; then term_args+=(--pane "$k_child" "$k_pty"); fi
        if [ ! -e "$dir/pp_private" ]; then
            timeout 0.2 python3 -I "$SCRIPT_DIR/shuush_shell_ctx.py" --terms "${term_args[@]}" > "$dir/terminal-vocabulary.json" 2>/dev/null
        fi
        [ -s "$dir/terminal-vocabulary.json" ] || printf '[]' > "$dir/terminal-vocabulary.json"
        cp "$dir/terminal-vocabulary.json" "$rt/terminal-vocabulary.json.tmp" \
            && mv -f "$rt/terminal-vocabulary.json.tmp" "$rt/terminal-vocabulary.json"
    fi
    # Keep stopped/cancelled captures out of the runtime directory long term.
    find "$rt/takes" -mindepth 1 -maxdepth 1 -type d -name '[0-9]*' -mmin +1440 -exec rm -rf -- {} + 9>&- </dev/null >/dev/null 2>&1 &
    # In PP_DELIVERY=shuush mode, avoid --profile so stock voxtype uses
    # [output.post_process] (where fallback_on_empty = false and trim = false
    # apply; stock profiles hardcode fallback_on_empty = true). The profile is
    # already recorded in target_profile for voxtype-postprocess.sh.
    if [ "$(delivery_mode)" = shuush ] && cap handoff; then
        exec voxtype record start
    fi
    if [ -n "$profile" ]; then
        exec voxtype record start --profile "$profile"
    fi
    exec voxtype record start
}

case "$verb" in
    toggle)
        case "$state" in
            transcribing) polishing_now ;;
            idle|"") start ;;
            *)
                rm -f "$rt/handsfree"
                mark_timing key_release daemon_stop
                settle_take
                exec voxtype record toggle ;;
        esac ;;

    hold)
        case "$state" in
            idle|"")
                rm -f "$rt/hold_ignore_release"
                now_ms > "$rt/hold_start"
                start ;;
            transcribing)
                if daemon_supports_queue; then
                    rm -f "$rt/hold_ignore_release"
                    now_ms > "$rt/hold_start"
                    start
                else
                    : > "$rt/hold_ignore_release"
                    exit 0
                fi ;;
            recording|streaming)
                # Hands-free (or a toggle take): this press ends it, and
                # its release must not count as a tap.
                : > "$rt/hold_ignore_release"
                rm -f "$rt/handsfree"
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
        held=$(( $(now_ms) - $(cat "$rt/hold_start" 2>/dev/null || echo 0) ))
        if [ "$held" -lt "${VOXTYPE_TAP_MS:-300}" ]; then
            # A tap: nothing worth transcribing was said yet, so it means
            # "keep listening". The pill reads handsfree.
            now_ms > "$rt/handsfree"
            exit 0
        fi
        # Short release tail so the last syllable isn't clipped when lifting off F9.
        # Skipped when the daemon has its own adaptive tail (voxtype-fork's
        # release_tail_ms) and it is configured, in its config file or through
        # its environment variable (VOXTYPE_RELEASE_TAIL_MS is the daemon's; this
        # script's own length is PP_RELEASE_TAIL_MS). A daemon without the
        # feature ignores both, so this script's tail applies.
        CONF="${XDG_CONFIG_HOME:-$HOME/.config}/voxtype"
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
                let_go=$(now_ms)
                sleep "$(awk -v m="$tail_ms" 'BEGIN{printf "%.3f", m/1000}')"
                # Cancelled while the tail ran: that take is gone, and a new one isn't ours to stop.
                [ "$(cat "$rt/cancelled" 2>/dev/null || echo 0)" -ge "$let_go" ] 2>/dev/null && exit 0
                mark_timing daemon_stop
            else
                mark_timing key_release daemon_stop
            fi
        else
            mark_timing key_release daemon_stop
        fi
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
