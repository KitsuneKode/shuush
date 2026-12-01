# shellcheck shell=bash
# Sourced by voxtype-postprocess.sh: the speed paths' four hooks. Everything
# here works on the script's own variables (raw, RAW_FRAMED, DRAFT, MODE,
# VIA, STREAM, text, PP_ORDER, PP_GROQ_MODEL ...). See shuush_speed.py.
#
#   speed_context    after prepare and the private checks
#   speed_providers  after postprocess.env is sourced
#   speed_join       first thing in emit()

SPEC_PREFIX=""     # cleaned while the speaker talked; typed before the tail
SPEC_FIELD_JOIN=0
SPEC_PRINTED=0     # ... and already on stdout (a streaming consumer)

speed_setting() {  # NAME DEFAULT: the environment, else postprocess.env
  local v="${!1:-}"
  [ -n "$v" ] || v=$(sed -n "s/^$1=\"\{0,1\}\([^\"#]*\)\"\{0,1\}.*/\1/p" "$CONF/postprocess.env" 2>/dev/null | tail -1)
  printf '%s' "${v:-$2}"
}

speed_context() {
  # A segment run for the speculator: the text cleaned so far goes before
  # this segment as <draft>, the way it will sit in the field.
  if [ "${PP_SPEC_ROLE:-}" = segment ]; then
    STREAM=0
    [ -n "${PP_SPEC_DRAFT//[[:space:]]/}" ] && DRAFT="${DRAFT:+$DRAFT }$PP_SPEC_DRAFT"
    return 0
  fi
  [ "$MODE" != command ] && [ -n "$TAKE" ] && [ "$CAPTURE" != "$RT" ] \
    && [ -f "$CAPTURE/spec/state.json" ] && [ "$(speed_setting PP_SPECULATIVE 0)" = 1 ] || return 0
  local plan t0
  t0=$(date +%s%3N)
  plan=$(PPX_RAW="$RAW_ORIG" python3 -I "$SCRIPT_DIR/shuush_speed.py" stitch "$CAPTURE" "$MODE" "${cls:-}" 2>>"$PP_LOG") || return 0
  local tsv all prefix ctx tail framed reused used
  tsv=$(printf '%s' "$plan" | jq -er '[
    "x" + (if .all then "1" else "0" end), "x" + .prefix, "x" + .context,
    "x" + .tail, "x" + .tail_framed, "x" + (.reused | tostring) + "/" + (.reused_words | tostring) + "/" + (.total_words | tostring), "x" + (.context_used | tostring)
  ] | @tsv' 2>/dev/null) || return 0
  IFS=$'\t' read -r all prefix ctx tail framed reused used <<<"$tsv"
  all="${all#x}"; reused="${reused#x}"
  printf -v prefix '%b' "${prefix#x}"; printf -v ctx '%b' "${ctx#x}"
  printf -v tail '%b' "${tail#x}"; printf -v framed '%b' "${framed#x}"
  [ -n "${prefix//[[:space:]]/}" ] || return 0
  printf '%s  spec  reused %s segments/words/of  %s  stitch=%dms\n' "$(date +%T)" "$reused" \
    "$([ "$all" = 1 ] && echo all || echo tail)" "$(( $(date +%s%3N) - t0 ))" >> "$PP_LOG"
  # shellcheck disable=SC2034 # Written here, read by emit().
  [ "$used" != xtrue ] || CONTEXT_USED=true
  if [ "$all" = 1 ]; then
    VIA=spec
    FINISHED=1
    speed_field_join "$prefix"
    emit "$SPEC_JOINED_TEXT"
  fi
  SPEC_PREFIX="$prefix"
  raw="$tail"
  RAW_FRAMED="$framed"
  DRAFT="${DRAFT:+$DRAFT }$ctx"
  # Fitting text into the field happens once, on the stitched text.
  SPEC_FIELD_JOIN="${PP_JOIN:-0}"
  unset PP_JOIN
  # A streaming consumer (Shuush's delivery) checks the target per chunk:
  # the reused text can go now, while the tail is cleaned.
  if [ "$STREAM" = 1 ]; then
    printf '%s ' "$prefix"
    SPEC_PRINTED=1
  fi
}

speed_providers() {
  if [ "${PP_SPEC_ROLE:-}" = segment ]; then
    # One provider only. A separate CPU model can speculate without
    # spending requests from the cloud provider's free tier.
    case "${PP_SPEC_PROVIDER:-primary}" in
      local) PP_ORDER=local ;;
      primary) PP_ORDER="${PP_ORDER%% *}" ;;
      *) PP_ORDER="" ;;
    esac
    PP_BUDGET_MS="${PP_SPEC_BUDGET_MS:-4000}"
    return 0
  fi
  # A faster model for short takes, only where the eval holds (off unless set).
  # postprocess.env is sourced by now: its settings are shell variables.
  local fast="${PP_FAST_MODEL:-}" max="${PP_FAST_MAX_WORDS:-12}"
  if [ -n "$fast" ] && [ "$MODE" != command ] && [ -z "$SPEC_PREFIX" ] \
     && [ "$(printf '%s' "$raw" | wc -w)" -le "${max:-12}" ]; then
    PP_GROQ_MODEL="$fast"
  fi
}

speed_join() {  # in emit: the reused text goes in front of the tail's
  [ -n "$SPEC_PREFIX" ] || return 0
  local prefix="$SPEC_PREFIX" sep=" "
  SPEC_PREFIX=""
  if [ "$VIA" = private ]; then
    # Never print more; what was printed went to a field checked as safe.
    [ "$SPEC_PRINTED" = 1 ] && text=""
    return 0
  fi
  text="${text#"${text%%[![:space:]]*}"}"
  case "$prefix" in *:) sep=$'\n' ;; esac
  if [ "$SPEC_PRINTED" = 1 ] && [ "$STREAMED" != 1 ]; then
    # The prefix (and a space) is out and the tail did not stream: it goes
    # now, and emit() prints nothing more.
    { [ "$VIA" = passthrough ] || [ "$VIA" = rules ]; } && text=$(printf '%s' "$text" | python3 -I "$GATE" fallback 2>/dev/null || printf '%s' "$text")
    printf '%s' "$text"
    STREAMED=1
  fi
  text="$prefix${text:+$sep$text}"
  if [ "$SPEC_FIELD_JOIN" = 1 ] && [ "$STREAMED" != 1 ]; then
    PP_JOIN=1 speed_field_join "$text"
    text="$SPEC_JOINED_TEXT"
  fi
}

speed_field_join() {
  SPEC_JOINED_TEXT="$1"
  if [ "${PP_JOIN:-0}" = 1 ]; then
    SPEC_JOINED_TEXT=$(printf '%s' "$1" | PP_JOIN=1 PP_STYLE="" python3 -I "$GATE" join-field) || SPEC_JOINED_TEXT="$1"
    # shellcheck disable=SC2034 # Written here, read by emit().
    JOINED=1
  fi
}
