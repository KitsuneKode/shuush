#!/bin/bash
# Does Hyprland's send_shortcut put Enter into kitty, Zen and Electron? The Do key's
# question (docs/VOICE-FIRST.md, phase 1), answered in a world that is not the desktop's:
#
#   tests/e2e/hyprland/run.sh            results in ~/.cache/shuush-e2e/hyprland/world/results.txt
#
# - user + pid + net namespaces, a private runtime dir, no D-Bus (so no logind session and
#   no DRM master), AQ_DRM_DEVICES pointing nowhere: it cannot reach the live session.
# - The parent compositor is tinywl (wlroots' public-domain example) built once against the
#   wlroots the e2e harness already fetched, with xdg-shell and wl_compositor at v6 (what
#   Hyprland 0.57 asks for; sway offers v5), a headless output and a virtual keyboard.
# - Electron is T3 Code's own binary (copied; its fuses let it load an app folder) showing
#   a probe page. Zen and kitty are the system ones with private profiles.
# Every target shows "ENTER n" in its title once it has seen n Enters; the real `shuush do
# tap` sends them, through its Hyprland adapter.
set -u
A="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$A/../../.." && pwd)"
H="${XDG_CACHE_HOME:-$HOME/.cache}/shuush-e2e/hyprland"
SP="${XDG_CACHE_HOME:-$HOME/.cache}/shuush-e2e/sway-prefix"
T3="${T3CODE_DIR:-/opt/t3code-nightly-bin}"
[ -d "$SP/usr/include/wlroots-0.20" ] || { echo "run tests/e2e/run.sh once first (it fetches wlroots)" >&2; exit 2; }
mkdir -p "$H/tinywl"
if [ ! -x "$H/tinywl/tinywl" ]; then
    curl -fsSL -o "$H/tinywl/tinywl.c" https://gitlab.freedesktop.org/wlroots/wlroots/-/raw/0.20.2/tinywl/tinywl.c || exit 2
    python3 -I - "$H/tinywl/tinywl.c" <<'PY'
import sys
from pathlib import Path
p = Path(sys.argv[1]); s = p.read_text()
for a, b in [
    ('#include <wlr/backend.h>', '#include <wlr/backend.h>\n#include <wlr/backend/headless.h>\n#include <wlr/interfaces/wlr_keyboard.h>\n'
     'static const struct wlr_keyboard_impl probe_kb_impl = { .name = "probe-keyboard" };\nstatic struct wlr_keyboard probe_kb;'),
    ('server.backend = wlr_backend_autocreate(wl_display_get_event_loop(server.wl_display), NULL);',
     'server.backend = wlr_headless_backend_create(wl_display_get_event_loop(server.wl_display));'),
    ('wlr_xdg_shell_create(server.wl_display, 3);', 'wlr_xdg_shell_create(server.wl_display, 6);'),
    ('wlr_compositor_create(server.wl_display, 5, server.renderer);', 'wlr_compositor_create(server.wl_display, 6, server.renderer);'),
    ('server.seat = wlr_seat_create(server.wl_display, "seat0");', 'server.seat = wlr_seat_create(server.wl_display, "seat0");\n'
     '\twlr_keyboard_init(&probe_kb, &probe_kb_impl, "probe-keyboard");\n'
     '\t{ struct xkb_context *c = xkb_context_new(XKB_CONTEXT_NO_FLAGS); struct xkb_keymap *k = xkb_keymap_new_from_names(c, NULL, XKB_KEYMAP_COMPILE_NO_FLAGS);\n'
     '\t  wlr_keyboard_set_keymap(&probe_kb, k); xkb_keymap_unref(k); xkb_context_unref(c); }\n'
     '\twlr_seat_set_keyboard(server.seat, &probe_kb);\n'
     '\twlr_seat_set_capabilities(server.seat, WL_SEAT_CAPABILITY_POINTER | WL_SEAT_CAPABILITY_KEYBOARD);'),
]:
    assert s.count(a) == 1, a
    s = s.replace(a, b)
i = s.index('if (!wlr_backend_start(server.backend)) {'); j = s.index('}', i) + 1
s = s[:j] + '\n\twlr_headless_add_output(server.backend, 1920, 1080);' + s[j:]
p.write_text(s)
PY
    ( cd "$H/tinywl" && wayland-scanner server-header /usr/share/wayland-protocols/stable/xdg-shell/xdg-shell.xml xdg-shell-protocol.h \
      && cc -O1 -o tinywl tinywl.c -I. -I"$SP/usr/include/wlroots-0.20" -DWLR_USE_UNSTABLE \
         $(pkg-config --cflags wayland-server xkbcommon pixman-1 libdrm) -L"$SP/usr/lib" -lwlroots-0.20 \
         $(pkg-config --libs wayland-server xkbcommon pixman-1) -Wl,-rpath,"$SP/usr/lib" ) || exit 2
fi
if [ ! -x "$H/electron/t3code" ] && [ -x "$T3/t3code" ]; then
    mkdir -p "$H/electron/resources"
    for f in "$T3"/*; do b=$(basename "$f"); case "$b" in t3code|resources) ;; *) ln -sf "$f" "$H/electron/$b" ;; esac; done
    cp "$T3/t3code" "$H/electron/t3code"
fi
rm -rf "$H/electron/resources/app"; mkdir -p "$H/electron/resources"; cp -r "$A/eapp" "$H/electron/resources/app"
rm -rf "$H/world"; mkdir -p "$H/world/home" "$H/world/logs" "$H/world/zen" "$H/world/electron-data"
cp "$A/user.js" "$H/world/zen/user.js"
RUNDIR=$(mktemp -d /tmp/shuush-hypr.XXXXXX); chmod 700 "$RUNDIR"
env RUNDIR="$RUNDIR" SWAY_PREFIX="$SP" REAL_HOME="$HOME" \
  unshare --user --map-current-user --keep-caps --net --pid --fork --mount-proc \
  sh -c 'ip link set lo up 2>/dev/null; exec setpriv --inh-caps=-all --ambient-caps=-all timeout -k 5 600 bash "$@"' sh \
  "$A/inner.sh" "$A" "$H" "$ROOT/libexec/shuush_do.py"
rc=$?
rm -rf "$RUNDIR"
cat "$H/world/results.txt"
grep -q '^FAIL' "$H/world/results.txt" && exit 1
exit $rc
