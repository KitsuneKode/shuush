#!/usr/bin/env bash
# tests/test_sandbox.sh — Multi-environment isolated sandbox test suite for Shuush.
# Never reads or modifies the caller's live ~/.config/voxtype or ~/.local/state/voxtype.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PASS=0
# Nothing here runs the real voxtype: every probe and `config set` goes to the fake
# (tests/fixtures/fake-voxtype), and its answers are cached in a throwaway runtime dir.
export SHUUSH_VOXTYPE_BIN="$ROOT/tests/fixtures/fake-voxtype"
export SHUUSH_INSTALL_SKIP_TESTS=1
RTD="$(mktemp -d)"
export XDG_RUNTIME_DIR="$RTD"
trap 'rm -rf "$RTD"' EXIT
ok() { printf '  [PASS] %s\n' "$1"; PASS=$((PASS + 1)); }

echo "=== 1. Syntax & Bytecode Checks ==="
bash -n "$ROOT/bin/shuush" "$ROOT/install.sh" "$ROOT/libexec/"*.sh
PYTHONDONTWRITEBYTECODE=1 python3 -m py_compile "$ROOT/libexec/"*.py
ok "All bash and Python modules parse cleanly"

echo "=== 2. Anti-Paraphrase Span Gate Selftest ==="
python3 -I "$ROOT/libexec/voxtype_pp_gate.py" test >/dev/null
ok "voxtype_pp_gate.py selftest passed"
python3 -I "$ROOT/libexec/voxtype_pp_stream.py" test >/dev/null
ok "voxtype_pp_stream.py gates the last streamed sentence against the whole rest"
python3 -I "$ROOT/libexec/voxtype_edit_watch.py" test >/dev/null
ok "voxtype_edit_watch.py finds hand-fixed names and ignores rewrites"
for case in "Done.|Next thing.| Next thing." "first part|And then more.| and then more." \
            $'line\n|New line.|New line.' "(|inside|inside" "|Hello.|Hello."; do
  IFS='|' read -r before text want <<<"$case"
  [ "$before" = $'line' ] && before=$'line\n'
  TMPJ="$(mktemp -d)"; mkdir -p "$TMPJ/voxtype"
  printf '%s' "$before" | jq -Rs '{before_caret: .}' > "$TMPJ/voxtype/take_screen_ctx.json"
  got=$(MODE=default RT="$TMPJ/voxtype" CONF="$TMPJ" bash -c "$(sed -n '/^smart_join() {/,/^}/p' "$ROOT/libexec/voxtype-postprocess.sh")"'
text="$1"; smart_join; printf "%s" "$text"' _ "$text")
  rm -rf "$TMPJ"
  [ "$got" = "$want" ] || { echo "smart_join: [$before]+[$text] -> [$got], want [$want]"; exit 1; }
done
TMPJ="$(mktemp -d)"; mkdir -p "$TMPJ/voxtype"
printf '{"before_caret":"("}' > "$TMPJ/voxtype/take_screen_ctx.json"
printf '{"before":"Done.","after":""}' > "$TMPJ/voxtype/field_text.json"
got=$(MODE=default RT="$TMPJ/voxtype" CONF="$TMPJ" bash -c "$(sed -n '/^smart_join() {/,/^}/p' "$ROOT/libexec/voxtype-postprocess.sh")"'
text="$1"; smart_join; printf "%s" "$text"' _ "Next.")
rm -rf "$TMPJ"
[ "$got" = " Next." ] || { echo "smart_join ignored the input method's field text: [$got]"; exit 1; }
ok "smart_join spaces and continues back-to-back takes (input-method field text first)"

echo "=== 3. Sandbox Install: Stock voxtype (Whisper / AMD-Intel Vulkan) ==="
TMP1="$(mktemp -d)"
trap 'rm -rf "$RTD" "$TMP1" "${TMP2:-}" "${TMP3:-}" "${TMP4:-}" "${TMP5:-}" "${TMP6:-}" "${TMP7:-}" "${TMP8:-}"' EXIT
mkdir -p "$TMP1/.config/voxtype"
cat > "$TMP1/.config/voxtype/config.toml" <<'TOML'
engine = "whisper"

[whisper]
model = "large-v3-turbo"

[output]
mode = "type"

[text]
replacements = { "box type" = "voxtype" }
TOML

HOME="$TMP1" XDG_CONFIG_HOME="$TMP1/.config" XDG_DATA_HOME="$TMP1/.local/share" XDG_STATE_HOME="$TMP1/.local/state" \
  "$ROOT/install.sh" --wire-config >/dev/null
test -x "$TMP1/.local/bin/shuush"
test -x "$TMP1/.local/bin/shuush-studio"
test -f "$TMP1/.local/share/shuush/libexec/studio/ui/window.py"
test -f "$TMP1/.config/voxtype/osd/kitsune-hud/KitsuneHud.qml"
test -f "$TMP1/.config/voxtype/osd/kitsune-hud/pill.mjs"
test -f "$TMP1/.local/share/applications/shuush-studio.desktop"
test -f "$TMP1/.config/systemd/user/shuush-llm-proxy.service"
test -f "$TMP1/.config/systemd/user/shuush-live-osd.service"
test -f "$TMP1/.config/systemd/user/shuush-deliver.service"
test -f "$TMP1/.config/systemd/user/shuushd.service"
test -f "$TMP1/.local/share/shuush/ime/Cargo.lock" && test -f "$TMP1/.local/share/shuush/ime/src/main.rs"
test ! -e "$TMP1/.local/share/shuush/ime/target"
{ HOME="$TMP1" "$TMP1/.local/bin/shuush" build-ime --dry-run --prefix "$TMP1/out" || true; } \
  | grep -q "source   $TMP1/.local/share/shuush/libexec/../ime (shuush-ime"
test ! -e "$TMP1/out"
grep -q '\[output\.post_process\]' "$TMP1/.config/voxtype/config.toml"
grep -q '\[profiles\.terminal\]' "$TMP1/.config/voxtype/config.toml"
grep -q '\[profiles\.command\]' "$TMP1/.config/voxtype/config.toml"
grep -q 'style = "kitsune-hud"' "$TMP1/.config/voxtype/config.toml"
grep -q '"box type" = "voxtype"' "$TMP1/.config/voxtype/config.toml"
ls "$TMP1/.config/voxtype/config.toml.bak."* >/dev/null
ok "Fresh install + --wire-config preserves existing TOML and backs up config; shuush-ime's source ships for build-ime"

HOME="$TMP1" XDG_CONFIG_HOME="$TMP1/.config" XDG_DATA_HOME="$TMP1/.local/share" XDG_STATE_HOME="$TMP1/.local/state" \
  "$ROOT/install.sh" --uninstall >/dev/null
test ! -e "$TMP1/.local/bin/shuush"
test -f "$TMP1/.config/voxtype/config.toml"
ok "Uninstall removes binaries cleanly while preserving user config"

echo "=== 4. Sandbox Install: First-Party Kuwai Detection ==="
TMP2="$(mktemp -d)"
mkdir -p "$TMP2/.local/share/kuwai" "$TMP2/.config/voxtype"
OUT_KUWAI=$(HOME="$TMP2" KUWAI_ROOT="$TMP2/.local/share/kuwai" XDG_CONFIG_HOME="$TMP2/.config" XDG_DATA_HOME="$TMP2/.local/share" XDG_STATE_HOME="$TMP2/.local/state" "$ROOT/install.sh")
grep -q "K.voxtype_scripts" <<<"$OUT_KUWAI"
ok "Kuwai installation detected and surfaced 1-line user.lua snippet"

echo "=== 5. Cross-Compositor Safety (No hyprctl / GNOME-KDE fallback) ==="
NO_HYPR_PATH="$TMP2/bin"
mkdir -p "$NO_HYPR_PATH"
for tool in bash sh jq cat mkdir rm mv date timeout head printf stat; do
  p="$(command -v "$tool" || true)"
  [ -n "$p" ] && ln -sf "$p" "$NO_HYPR_PATH/$tool"
done
PATH="$NO_HYPR_PATH" XDG_RUNTIME_DIR="$TMP2/rt" "$ROOT/libexec/voxtype-outline.sh" on
PATH="$NO_HYPR_PATH" XDG_RUNTIME_DIR="$TMP2/rt" "$ROOT/libexec/voxtype-outline.sh" off
ok "voxtype-outline.sh is a clean no-op without hyprctl"

echo "=== 6. Cross-Distro Self-Learning, Poisoning Guards & Studio Secrets (chmod 0600) ==="
TMP3="$(mktemp -d)"
HOME="$TMP3" XDG_CONFIG_HOME="$TMP3/.config" XDG_STATE_HOME="$TMP3/.local/state" python3 - "$ROOT" <<'PY'
import importlib.util, os, pathlib, stat, sys, gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk

root = pathlib.Path(sys.argv[1])
sys.path.insert(0, str(root / "libexec"))
import voxtype_learn as learn

# Simulate minimal Linux distro with NO /usr/share/dict installed
learn._DICT_PATHS = ()
learn._COMMON = None
assert "hosts" in learn._common_words() and "things" in learn._common_words()
assert learn.is_safe_auto_candidate("hosts", "hooks", "hooks") is None
assert learn.is_safe_auto_candidate("things", "tasks", "tasks") is None
assert learn.is_safe_auto_candidate("the umarchi", "Omarchy", "Omarchy") is None
assert learn.is_safe_auto_candidate("like t3 code introduced", "did t3code introduce", "t3code") is None
assert learn.is_safe_auto_candidate("t three", "T3", "T3") == "T3"
assert learn.is_safe_auto_candidate("cube ctl", "kubectl", "kubectl") == "kubectl"

# Reject / unreject roundtrip in sandbox state dir
key = learn.reject_pair("cube ctl", "kubectl")
assert learn.is_rejected("cube ctl", "kubectl")
assert learn.is_safe_auto_candidate("cube ctl", "kubectl", "kubectl") is None
learn.unreject_pair(key)
assert not learn.is_rejected("cube ctl", "kubectl")

# Studio CSS + chmod 0600 secrets writer + TOML str writer
spec = importlib.util.spec_from_file_location("vs", str(root / "libexec/voxtype-studio.py"))
vs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vs)
errs = []
p = Gtk.CssProvider()
p.connect("parsing-error", lambda _p, _s, e: errs.append(str(e)))
p.load_from_data(vs.CSS)
assert not errs, f"CSS errors: {errs}"

vs.write_secret_key("GROQ_API_KEY", "dummy-test-value")
mode = stat.S_IMODE(os.stat(vs.SECRETS_ENV).st_mode)
assert mode == 0o600, f"expected 0600 secrets.env, got {oct(mode)}"
assert "GROQ_API_KEY" in vs.configured_secret_keys()

vs.CONFIG_TOML.parent.mkdir(parents=True, exist_ok=True)
vs.CONFIG_TOML.write_text('engine = "whisper"\n\n[osd]\nposition = "bottom-center"\n')
assert vs.write_toml_str("osd", "position", "top-center")
assert vs.read_toml_str("osd", "position") == "top-center"
PY
ok "Cross-distro fallback wordlist, phonetic learning, Studio CSS, chmod 0600 secrets, and TOML writer verified"

echo "=== 7. Real Stock voxtype v1.3.1 default.toml, Proxy No-Secrets & Neutral Prompt ==="
TMP4="$(mktemp -d)"
mkdir -p "$TMP4/.config/voxtype"
cat > "$TMP4/.config/voxtype/config.toml" <<'TOML'
state_file = "auto"

[whisper]
model = "large-v3-turbo"

[output]
mode = "type"

# [output.post_process]
# command = "ollama run llama3.2:1b 'Clean up this dictation'"
# timeout_ms = 30000

[text]
# replacements = { "vox type" = "voxtype" }
filter_filler_words = true
repair_sentence_breaks = true

[osd]
frontend = "auto"
style = "default"
layout = "compact"

[history]
enabled = true
retention_days = 30
exclude_apps = ["KeePassXC", "Bitwarden"]
TOML

HOME="$TMP4" XDG_CONFIG_HOME="$TMP4/.config" XDG_DATA_HOME="$TMP4/.local/share" XDG_STATE_HOME="$TMP4/.local/state" \
  "$ROOT/install.sh" --wire-config >/dev/null

# Also test idempotency on a second --wire-config run
HOME="$TMP4" XDG_CONFIG_HOME="$TMP4/.config" XDG_DATA_HOME="$TMP4/.local/share" XDG_STATE_HOME="$TMP4/.local/state" \
  "$TMP4/.local/bin/shuush" wire-config >/dev/null

printf '\nPP_SYNC_REPLACEMENTS=1\n' >> "$TMP4/.config/voxtype/postprocess.env"
HOME="$TMP4" XDG_CONFIG_HOME="$TMP4/.config" XDG_STATE_HOME="$TMP4/.local/state" python3 - "$ROOT" "$TMP4/.config/voxtype/config.toml" <<'PY'
import importlib.util, pathlib, sys, tomllib

root = pathlib.Path(sys.argv[1])
cfg = pathlib.Path(sys.argv[2])
parsed = tomllib.loads(cfg.read_text(encoding="utf-8"))

# Verify voxtype v1.3.1 sections preserved + Shuush sections properly wired
assert parsed["output"]["post_process"]["command"].endswith("voxtype-postprocess.sh")
assert parsed["output"]["post_process"]["timeout_ms"] == 20000
for prof in ("terminal", "chat", "command"):
    assert parsed["profiles"][prof]["post_process_command"].endswith(f"voxtype-postprocess.sh {prof}")
assert parsed["osd"]["style"] == "kitsune-hud"
assert parsed["osd"]["frontend"] == "auto"  # preserves auto fallback for non-Quickshell users
assert parsed["history"]["enabled"] is True
assert parsed["history"]["exclude_apps"] == ["KeePassXC", "Bitwarden"]

# Verify sync_replacements works on stock v1.3.1 config where # replacements was commented out
sys.path.insert(0, str(root / "libexec"))
import voxtype_learn as learn
learn.remember("webar", "Waybar", "user")
added = learn.sync_replacements()
assert added >= 1, f"expected replacement added on stock v1.3.1 config, got {added}"
parsed2 = tomllib.loads(cfg.read_text(encoding="utf-8"))
assert parsed2["text"]["replacements"]["webar"] == "Waybar"

# Verify sync_replacements also supports v1.3.1 [text.replacements] sub-table format
cfg.write_text('[text]\nfilter_filler_words = true\n\n[text.replacements]\n"cone ogres" = "CODEOWNERS"\n', encoding="utf-8")
added_sub = learn.sync_replacements()
assert added_sub >= 1
parsed3 = tomllib.loads(cfg.read_text(encoding="utf-8"))
assert parsed3["text"]["replacements"]["cone ogres"] == "CODEOWNERS"
assert parsed3["text"]["replacements"]["webar"] == "Waybar"

# Verify voxtype-llm-proxy.py handles missing secrets.env cleanly (no FileNotFoundError)
spec = importlib.util.spec_from_file_location("proxy", str(root / "libexec/voxtype-llm-proxy.py"))
proxy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proxy)
assert proxy.api_keys() == []
status, body = proxy.UP.request("POST", "/openai/v1/chat/completions", b"{}")
assert status == 503 and b"no_api_key" in body
PY

# Verify no personal bio leaked into default postprocess script
! grep -q "Manash" "$ROOT/libexec/voxtype-postprocess.sh"
ok "Stock voxtype v1.3.1 wiring, replacements sync (inline + sub-table), proxy no-secrets & neutral prompt verified"

echo "=== 7b. Capability probe, wire --dry-run, unwire restores the config exactly ==="
TMP7="$(mktemp -d)"
mkdir -p "$TMP7/home" "$TMP7/config/voxtype"
cat > "$TMP7/config/voxtype/config.toml" <<'TOML'
# kept as is
engine = "whisper"

[output.post_process]
timeout_ms = 30000

[osd]
style = "default"
TOML
cp "$TMP7/config/voxtype/config.toml" "$TMP7/original.toml"
W7() { HOME="$TMP7/home" XDG_CONFIG_HOME="$TMP7/config" XDG_RUNTIME_DIR="$TMP7/rt" "$ROOT/bin/shuush" "$@"; }
mkdir -p "$TMP7/rt"
# stock daemon: the fork-only features are off, the stock ones on
[ "$(W7 caps | jq -r '.caps.preedit, .caps.queue_dictations, .caps.record_recover, .caps.handoff, .caps.config_set' | tr '\n' ' ')" = "false false false true true " ]
W7 caps has handoff
! W7 caps has preedit
FAKE_SCHEMA="$ROOT/tests/fixtures/schema-fork.json" W7 caps --refresh | jq -e '.caps.preedit and .caps.queue_dictations' >/dev/null
W7 wire --dry-run | grep -q 'nothing is written'
cmp "$TMP7/original.toml" "$TMP7/config/voxtype/config.toml"
test ! -e "$TMP7/config/shuush/wired.json"
W7 wire >/dev/null
grep -q 'style = "kitsune-hud"' "$TMP7/config/voxtype/config.toml"
jq -e '.keys["osd.style"].old == "default" and .keys["output.post_process.timeout_ms"].old == 30000' "$TMP7/config/shuush/wired.json" >/dev/null
W7 unwire >/dev/null
cmp "$TMP7/original.toml" "$TMP7/config/voxtype/config.toml"
test ! -e "$TMP7/config/shuush/wired.json"
ok "shuush caps tells stock from fork; wire --dry-run writes nothing; unwire gives config.toml back byte for byte"

echo "=== 7c. The patched wtype build: check and dry run (no network) ==="
printf '\177ELF WTYPE_KEY_GAP_US' > "$RTD/patched-wtype"; printf '\177ELF usleep' > "$RTD/stock-wtype"
chmod +x "$RTD/patched-wtype" "$RTD/stock-wtype"
"$ROOT/libexec/shuush-build-wtype.sh" --check --bin "$RTD/patched-wtype" >/dev/null
! "$ROOT/libexec/shuush-build-wtype.sh" --check --bin "$RTD/stock-wtype" >/dev/null
git apply --numstat "$ROOT/libexec/wtype-key-gap.patch" | grep -q 'main\.c'
ok "build-wtype --check tells the patched wtype from stock; the key-gap patch parses"

echo "=== 8. System / AUR Package Layout (/usr/bin + /usr/lib/shuush + /usr/share/shuush) ==="
TMP5="$(mktemp -d)"
mkdir -p "$TMP5/root/usr/bin" "$TMP5/root/usr/lib/shuush/libexec" "$TMP5/root/usr/share/shuush/osd/kitsune-hud" "$TMP5/root/usr/share/shuush/config" "$TMP5/home/.config/voxtype"
install -m 0755 "$ROOT/bin/shuush" "$TMP5/root/usr/bin/shuush"
install -m 0755 "$ROOT/libexec/voxtype-postprocess.sh" "$TMP5/root/usr/lib/shuush/libexec/voxtype-postprocess.sh"
install -m 0644 "$ROOT/libexec/shuush_wire.py" "$ROOT/libexec/shuush_caps.py" "$TMP5/root/usr/lib/shuush/libexec/"
install -m 0644 "$ROOT/osd/kitsune-hud/KitsuneHud.qml" "$TMP5/root/usr/share/shuush/osd/kitsune-hud/KitsuneHud.qml"
install -m 0644 "$ROOT/osd/kitsune-hud/pill.mjs" "$TMP5/root/usr/share/shuush/osd/kitsune-hud/pill.mjs"
install -m 0644 "$ROOT/osd/kitsune-hud/voxtype-osd.toml" "$TMP5/root/usr/share/shuush/osd/kitsune-hud/voxtype-osd.toml"
install -m 0644 "$ROOT/config/postprocess.env.example" "$TMP5/root/usr/share/shuush/config/postprocess.env.example"
printf '[output]\nmode = "type"\n[osd]\nfrontend = "auto"\nstyle = "default"\n' > "$TMP5/home/.config/voxtype/config.toml"

HOME="$TMP5/home" XDG_CONFIG_HOME="$TMP5/home/.config" "$TMP5/root/usr/bin/shuush" wire-config >/dev/null
test -f "$TMP5/home/.config/voxtype/osd/kitsune-hud/KitsuneHud.qml"
test -f "$TMP5/home/.config/voxtype/osd/kitsune-hud/pill.mjs"
test -f "$TMP5/home/.config/voxtype/postprocess.env"
grep -q 'lib/shuush/libexec/voxtype-postprocess\.sh' "$TMP5/home/.config/voxtype/config.toml"
grep -q 'style = "kitsune-hud"' "$TMP5/home/.config/voxtype/config.toml"
bash -n "$ROOT/packaging/aur/shuush-git/PKGBUILD" "$ROOT/packaging/aur/shuush-git/shuush-git.install"
ok "AUR /usr layout resolves libexec/share cleanly, seeds KitsuneHud + postprocess.env, and PKGBUILD syntax passes"

echo "=== 9. F9 release tail defers to the daemon's native release_tail_ms, only on a daemon that has it ==="
TMP6="$(mktemp -d)"
mkdir -p "$TMP6/bin" "$TMP6/run/voxtype" "$TMP6/conf/voxtype" "$TMP6/with" "$TMP6/without"
printf '#!/bin/sh\necho "voxtype $*" >> "%s/calls"\n' "$TMP6" > "$TMP6/bin/voxtype"
printf '#!/bin/sh\necho "sleep $*" >> "%s/calls"\n' "$TMP6" > "$TMP6/bin/sleep"
chmod +x "$TMP6/bin/voxtype" "$TMP6/bin/sleep"
# Two daemons that differ in one key: the fork-style one lists audio.release_tail_ms in its schema.
jq '.keys += [{"key":"audio.release_tail_ms","type":"int","compiled":true}]' "$ROOT/tests/fixtures/schema-stock.json" > "$TMP6/with/schema.json"
cp "$ROOT/tests/fixtures/schema-stock.json" "$TMP6/without/schema.json"
for d in with without; do cp "$ROOT/tests/fixtures/fake-voxtype" "$TMP6/$d/voxtype-daemon"; done
release_calls() {  # with|without, then the env to run under
  local daemon="$1"; shift
  rm -f "$TMP6/calls" "$TMP6/run/voxtype/hold_ignore_release"
  echo recording > "$TMP6/run/voxtype/state"
  echo $(( $(date +%s%3N) - 2000 )) > "$TMP6/run/voxtype/hold_start"
  env PATH="$TMP6/bin:$PATH" XDG_RUNTIME_DIR="$TMP6/run" XDG_CONFIG_HOME="$TMP6/conf" \
    SHUUSH_VOXTYPE_BIN="$TMP6/$daemon/voxtype-daemon" FAKE_SCHEMA="$TMP6/$daemon/schema.json" "$@" \
    bash "$ROOT/libexec/voxtype-toggle.sh" release
  tr '\n' ';' < "$TMP6/calls"
}
for d in with without; do
  [ "$(release_calls $d env -u VOXTYPE_RELEASE_TAIL_MS)" = "sleep 0.200;voxtype record stop;" ]
done
echo 'PP_RELEASE_TAIL_MS=350' > "$TMP6/conf/voxtype/postprocess.env"
for d in with without; do
  [ "$(release_calls $d env -u VOXTYPE_RELEASE_TAIL_MS)" = "sleep 0.350;voxtype record stop;" ]
done
[ "$(release_calls with env VOXTYPE_RELEASE_TAIL_MS=400)" = "voxtype record stop;" ]
[ "$(release_calls without env VOXTYPE_RELEASE_TAIL_MS=400)" = "sleep 0.350;voxtype record stop;" ]
printf '[audio]\nrelease_tail_ms = 400\n' > "$TMP6/conf/voxtype/config.toml"
[ "$(release_calls with env -u VOXTYPE_RELEASE_TAIL_MS)" = "voxtype record stop;" ]
[ "$(release_calls without env -u VOXTYPE_RELEASE_TAIL_MS)" = "sleep 0.350;voxtype record stop;" ]
printf '[audio]\n# release_tail_ms = 400\n' > "$TMP6/conf/voxtype/config.toml"
echo 'PP_RELEASE_TAIL_MS=0' > "$TMP6/conf/voxtype/postprocess.env"
for d in with without; do
  [ "$(release_calls $d env -u VOXTYPE_RELEASE_TAIL_MS)" = "voxtype record stop;" ]
done
ok "F9 release sleeps PP_RELEASE_TAIL_MS (default 200) unless a daemon that has release_tail_ms is told to use it (config or environment); a daemon without it ignores both"

if python3 -m pytest --version >/dev/null 2>&1; then
  echo "=== 10. Pytest Suite (Queue, Single-jq, WPM, Re-clean, Clipboard Snippet, Inotify OSD) ==="
  env -u SHUUSH_INSTALL_SKIP_TESTS python3 -m pytest -q -p no:cacheprovider "$ROOT/tests"
  ok "Pytest dictation, capabilities, privacy and delivery suites passed"
fi

echo ""
echo "ALL $PASS SANDBOX TEST SUITES PASSED"
