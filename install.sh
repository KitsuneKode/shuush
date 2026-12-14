#!/usr/bin/env bash
# install.sh — Install shuush on top of any voxtype installation (Arch / Omarchy / Hyprland).
# Safe & idempotent: never overwrites existing user secrets, vocabulary, or corrections.
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="${SHUUSH_PREFIX:-${XDG_DATA_HOME:-$HOME/.local/share}/shuush}"
BIN_DIR="${SHUUSH_BIN_DIR:-$HOME/.local/bin}"
CONF_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/voxtype"
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

WIRE_CONFIG=0
UNINSTALL=0
CHECK_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --wire-config) WIRE_CONFIG=1 ;;
    --uninstall)   UNINSTALL=1 ;;
    --check)       CHECK_ONLY=1 ;;
    --require-idle) REQUIRE_IDLE=1 ;;
    --no-doctor)    RUN_DOCTOR=0 ;;
    -h|--help)
      echo "Usage: ./install.sh [--wire-config] [--uninstall] [--check] [--require-idle] [--no-doctor]"
      echo "  --wire-config  Wire [output.post_process], profiles & OSD into ~/.config/voxtype/config.toml with `voxtype config set` (backed up; `shuush unwire` restores)"
      echo "  --uninstall    Remove installed shuush binaries, units, and desktop entry (keeps user data)"
      echo "  --check        Only run the tests an install runs first (pytest, bun test tests/hud, shellcheck); install nothing"
      echo "  --require-idle  Install only when the running voxtype recorder reports idle"
      echo "  --no-doctor     Skip live diagnostics after installation"
      echo "  SHUUSH_INSTALL_SKIP_TESTS=1 installs without running them"
      exit 0 ;;
  esac
done

# The tests run before anything is copied: a failing one leaves the installed
# shuush as it is. pytest gets a short --basetemp (socket paths have a length limit).
verify() (
  local t0=$SECONDS tmp rc=0
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/shuush-it.XXXXXX")" || return 1
  trap 'rm -rf -- "$tmp"' EXIT
  export HOME="$tmp/home" XDG_CONFIG_HOME="$tmp/config" XDG_STATE_HOME="$tmp/state"
  export XDG_RUNTIME_DIR="$tmp/rt" XDG_CACHE_HOME="$tmp/cache" XDG_DATA_HOME="$tmp/data"
  export DBUS_SESSION_BUS_ADDRESS="unix:path=$tmp/no-session"
  unset DISPLAY WAYLAND_DISPLAY HYPRLAND_INSTANCE_SIGNATURE SWAYSOCK NIRI_SOCKET
  mkdir -m 700 "$HOME" "$XDG_RUNTIME_DIR"
  echo "Checking shuush before installing (SHUUSH_INSTALL_SKIP_TESTS=1 skips this)"
  if command -v bun >/dev/null 2>&1; then
    (cd "$SRC" && bun test tests/hud) || { echo "FAILED: bun test tests/hud (above)"; rc=1; }
  else
    echo "note: bun isn't installed; tests/hud not run"
  fi
  command -v shellcheck >/dev/null 2>&1 || echo "note: shellcheck isn't installed; tests/test_shellcheck.py skips"
  (cd "$SRC" && PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider -rfE --basetemp="$tmp/pt" tests) \
    || { echo "FAILED: pytest (the failing tests are listed above)"; rc=1; }
  [ "$rc" = 0 ] && echo "Checks passed ($((SECONDS - t0)) s)"
  return "$rc"
)

require_idle() {
  [ "${REQUIRE_IDLE:-0}" != 1 ] && return 0
  if [ "$(cat "${XDG_RUNTIME_DIR:-/run/user/$UID}/voxtype/state" 2>/dev/null)" != idle ]; then
    echo "Installation requires voxtype to be idle." >&2
    return 1
  fi
}

if [ "$CHECK_ONLY" = 1 ]; then
  verify
  exit $?
fi
require_idle || exit 1
if [ "$UNINSTALL" != 1 ] && [ "${SHUUSH_INSTALL_SKIP_TESTS:-0}" != 1 ] && ! verify; then
  echo "Not installed: a check failed (above); the installed shuush is unchanged. SHUUSH_INSTALL_SKIP_TESTS=1 installs anyway." >&2
  exit 1
fi

if [ "$UNINSTALL" = 1 ]; then
  if [ -s "${XDG_CONFIG_HOME:-$HOME/.config}/shuush/wired.json" ]; then
    echo "Note: config.toml still has the keys 'shuush wire' set; 'shuush unwire' puts them back (run it first next time)."
  fi
  if command -v systemctl >/dev/null 2>&1 \
     && [ "$(systemctl --user show -p FragmentPath --value shuushd.service 2>/dev/null)" = "$UNIT_DIR/shuushd.service" ]; then
    systemctl --user disable --now shuushd.service >/dev/null 2>&1 || true
  fi
  rm -f "$BIN_DIR/shuush" "$BIN_DIR/shuush-studio" "$BIN_DIR/shuush-ime" "$APP_DIR/shuush-studio.desktop" \
        "$UNIT_DIR/shuush-llm-proxy.service" "$UNIT_DIR/shuush-live-osd.service" \
        "$UNIT_DIR/shuush-deliver.service" "$UNIT_DIR/shuushd.service"
  rm -rf "$PREFIX"
  echo "Uninstalled shuush from $PREFIX (user config & history in $CONF_DIR preserved)."
  exit 0
fi

if [ "${REQUIRE_IDLE:-0}" = 1 ]; then
  exec 9>"${XDG_RUNTIME_DIR:-/run/user/$UID}/voxtype/shuush-start.lock"
  flock -n 9 || { echo "A voxtype take is starting. Installation deferred." >&2; exit 1; }
fi
require_idle || exit 1

echo "Installing shuush -> $PREFIX"
mkdir -p "$PREFIX/bin" "$PREFIX/libexec" "$BIN_DIR" "$CONF_DIR/osd/kitsune-hud" "$APP_DIR" "$UNIT_DIR"

install -m 0755 "$SRC/bin/shuush" "$PREFIX/bin/shuush"
for f in "$SRC/libexec/"*; do
  [ -f "$f" ] || continue
  base="$(basename "$f")"
  case "$base" in
    *.sh|voxtype-studio.py|voxtype_learn.py|voxtype-review.py|voxtype-llm-proxy.py|voxtype_screen_ctx.py|voxtype_pp_gate.py|shuush-caps|shuush_caps.py|shuush_wire.py|shuush_timing.py|shuush_stats.py|shuush_reliability.py|shuush_do.py|shuush_voice.py|shuush_deliver.py|shuush_vocab_harvest.py|shuush_learn_replay.py|shuushd.py)
      install -m 0755 "$f" "$PREFIX/libexec/$base" ;;
    *)
      install -m 0644 "$f" "$PREFIX/libexec/$base" ;;
  esac
done

# What was installed, so `shuush doctor` can say when the installed copy lags
# the checkout: the commit, its date, whether the tree had uncommitted changes.
python3 -I - "$SRC" "$PREFIX/install.json" <<'MARK' || true
import json, os, subprocess, sys, time
src, out = sys.argv[1], sys.argv[2]
def git(*a):
    r = subprocess.run(["git", "-C", src, *a], capture_output=True, text=True, timeout=10)
    return r.stdout.strip() if r.returncode == 0 else ""
mark = {"commit": git("rev-parse", "HEAD"), "commit_date": git("log", "-1", "--format=%cI", "HEAD"),
        "branch": git("rev-parse", "--abbrev-ref", "HEAD"), "source": src,
        "dirty": bool(git("status", "--porcelain", "--untracked-files=no")),
        "installed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
with open(out + ".tmp", "w", encoding="utf-8") as f:
    json.dump(mark, f, indent=1)
os.replace(out + ".tmp", out)
MARK

# Studio's pages are a package next to voxtype-studio.py: replace it whole so a
# page removed from the source doesn't linger in the install.
rm -rf "$PREFIX/libexec/studio"
(cd "$SRC/libexec" && find studio -name '*.py' -not -path '*/__pycache__/*') | while IFS= read -r rel; do
  install -D -m 0644 "$SRC/libexec/$rel" "$PREFIX/libexec/$rel"
done

# shuush-call, the cleanup's client for shuushd (PP_DAEMON=1, docs/shuushd.md):
# standard library only, so rustc alone builds it in a second. Without it the
# cleanup runs every step as a command, as before.
RUSTC=$(command -v rustc || { [ -x "$HOME/.cargo/bin/rustc" ] && echo "$HOME/.cargo/bin/rustc"; } || true)
if [ -n "$RUSTC" ] && "$RUSTC" --edition 2021 -C opt-level=2 -C strip=symbols -C panic=abort \
     -o "$PREFIX/bin/shuush-call.new" "$SRC/ime/src/bin/shuush-call.rs" >/dev/null 2>&1; then
  mv -f "$PREFIX/bin/shuush-call.new" "$PREFIX/bin/shuush-call"
else
  rm -f "$PREFIX/bin/shuush-call.new"
  echo "note: shuush-call not built (needs rustc); with PP_DAEMON=1 each cleanup step still runs as a command"
fi

# shuush-ime's source, for `shuush build-ime` (optional; built on demand with cargo).
rm -rf "$PREFIX/ime"
mkdir -p "$PREFIX/ime"
cp -r "$SRC/ime/Cargo.toml" "$SRC/ime/Cargo.lock" "$SRC/ime/LICENSE" "$SRC/ime/src" "$SRC/ime/tests" "$PREFIX/ime/"

ln -sfn "$PREFIX/bin/shuush" "$BIN_DIR/shuush"
cat > "$BIN_DIR/shuush-studio" <<EOF
#!/usr/bin/env bash
exec "$BIN_DIR/shuush" studio "\$@"
EOF
chmod 0755 "$BIN_DIR/shuush-studio"

# Install KitsuneHud Quickshell OSD style package
install -m 0644 "$SRC/osd/kitsune-hud/KitsuneHud.qml" "$CONF_DIR/osd/kitsune-hud/KitsuneHud.qml"
install -m 0644 "$SRC/osd/kitsune-hud/pill.mjs" "$CONF_DIR/osd/kitsune-hud/pill.mjs"
install -m 0644 "$SRC/osd/kitsune-hud/voxtype-osd.toml" "$CONF_DIR/osd/kitsune-hud/voxtype-osd.toml"

# Seed starter config files only if missing
[ -f "$CONF_DIR/postprocess.env" ] || install -m 0644 "$SRC/config/postprocess.env.example" "$CONF_DIR/postprocess.env"
[ -f "$CONF_DIR/vocabulary.txt" ] || printf '# Exact spellings for technical terms & proper nouns (one per line)\n' > "$CONF_DIR/vocabulary.txt"
[ -f "$CONF_DIR/snippets" ] || printf '# Voice snippets: trigger -> expansion text\n' > "$CONF_DIR/snippets"

# Desktop entry & systemd user services
sed "s|@BIN_DIR@|$BIN_DIR|g" "$SRC/config/shuush-studio.desktop" > "$APP_DIR/shuush-studio.desktop"
sed "s|@LIBEXEC@|$PREFIX/libexec|g" "$SRC/config/shuush-llm-proxy.service" > "$UNIT_DIR/shuush-llm-proxy.service"
sed "s|@LIBEXEC@|$PREFIX/libexec|g" "$SRC/config/shuush-live-osd.service" > "$UNIT_DIR/shuush-live-osd.service"
sed "s|@LIBEXEC@|$PREFIX/libexec|g" "$SRC/config/shuush-deliver.service" > "$UNIT_DIR/shuush-deliver.service"
sed "s|@LIBEXEC@|$PREFIX/libexec|g" "$SRC/config/shuushd.service" > "$UNIT_DIR/shuushd.service"
if command -v systemctl >/dev/null 2>&1; then
  systemctl --user daemon-reload >/dev/null 2>&1 || true
  # The warm steps' service runs whether or not PP_DAEMON=1 uses it; restarted
  # so it serves the code just installed (a take in flight runs its steps as
  # commands). Only when this unit is the one the user's manager loads: an
  # install into a sandbox never touches the running session's services.
  if [ "$(systemctl --user show -p FragmentPath --value shuushd.service 2>/dev/null)" = "$UNIT_DIR/shuushd.service" ]; then
    systemctl --user enable shuushd.service >/dev/null 2>&1 || true
    systemctl --user restart shuushd.service >/dev/null 2>&1 || true
  fi
fi

if [ "$WIRE_CONFIG" = 1 ]; then
  "$BIN_DIR/shuush" wire-config
fi

echo ""
echo "Installed shuush successfully!"
echo "  CLI:     $BIN_DIR/shuush"
echo "  Studio:  $BIN_DIR/shuush-studio"
case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) echo "  PATH:    Add $BIN_DIR to your PATH (e.g. export PATH=\"$BIN_DIR:\$PATH\")" ;;
esac
if [ -d "${KUWAI_ROOT:-$HOME/.local/share/kuwai}" ] || [ -d "$HOME/Projects/rice/hypr/kuwai" ]; then
  echo "  Kuwai:   Detected! Add to ~/.config/hypr/user.lua:"
  echo "           K.voxtype_scripts = K.home .. \"/.local/share/shuush/libexec/\""
else
  echo "  Binds:   $SRC/config/hyprland-binds.conf"
fi
echo ""
if [ "${RUN_DOCTOR:-1}" = 1 ]; then "$BIN_DIR/shuush" doctor || true; fi
