"""The KitsuneHud pill's styles: what it reads, and that the default is the ticker."""
import re
from pathlib import Path

HUD = Path(__file__).resolve().parents[1] / "osd/kitsune-hud/KitsuneHud.qml"
SRC = HUD.read_text()


def test_styles_and_their_default():
    assert 'readonly property var pillStyles: ["island", "field", "words", "ticker", "status"]' in SRC
    assert 'envStyle: _style(Quickshell.env("VOXTYPE_OSD_PILL")).replace("island", "") || "ticker"' in SRC


def test_the_host_wishes_are_read_beside_its_pid_file():
    assert '"/kuwai/voxtype-pill.json"' in SRC
    assert "root.targetBox = t && t.w > 0 && t.h > 0 ? t : null" in SRC


def test_the_field_style_keeps_its_meter_and_width_math():
    assert "readonly property bool calmMeter: pillStyle !== \"field\"" in SRC
    assert "root.calmMeter ? Math.max(0, spacingW) : spacingW" in SRC


def test_text_scale_is_clamped():
    assert "Math.max(1, Math.min(2, n))" in SRC


def test_words_style_never_waits_and_status_never_shows_words():
    gate = SRC[SRC.index("function _gateWords()"):]
    gate = gate[: gate.index("\n    }\n")]
    assert 'pillStyle === "status"' in gate and "wordsOk = false" in gate
    # words: no wait, but never the words the field already shows.
    assert 'pillStyle === "words"' in gate and "wordsOk = !liveInField" in gate


def test_the_ticker_is_one_line_at_every_text_size():
    assert 'root.pillStyle === "ticker" && !root.hasText ? tickH' in SRC
    assert "readonly property real tickH: Math.ceil(Math.max(tickLine.height, statusLine.height, 16 * root.ts)) + 2 * Math.round(6 * root.ts)" in SRC


def test_every_seat_comes_from_the_one_seat_rule():
    # Dictation and commands alike: pill.mjs seatSpot decides (bun test tests/hud
    # holds its geometry: centred on the bottom edge, never a corner).
    seat = SRC[SRC.index("function _seatFor(w, h) {"):]
    seat = seat[: seat.index("\n    }\n")]
    assert "return P.seatSpot({" in seat
    assert "target: onTarget ? targetBox : null, field: onField, spot: spot," in seat
    assert "fieldGap: fieldGap, inset: targetInset, reach: seatReach," in seat
    assert "function _cardX(w) { return dragging ? dragX : _seatFor(w, card.height).x; }" in SRC
    assert "function _cardY(h) { return dragging ? dragY : _seatFor(card.width, h).y; }" in SRC
    assert "readonly property int seatReach: 8" in SRC
    assert "insideSeat" not in SRC


def test_a_composer_keeps_a_line_between_it_and_the_pill():
    assert "readonly property int fieldGap: Math.round(22 * ts)" in SRC


def test_a_dragged_pill_is_remembered_by_app():
    assert '"/shuush/pill-spots.json"' in SRC
    assert "root._keepSpot(root.dragX, root.dragY);" in SRC
    assert "readonly property var spot: onTarget && targetClass && spotMap[targetClass] ? spotMap[targetClass] : null" in SRC


def test_it_glides_on_the_hosts_spring_and_stops_for_reduced_motion():
    assert "const g = w.glide || {};" in SRC
    assert "root.hostStill = w.still === true;" in SRC
    assert '=== "1" || hostStill' in SRC
    assert "FrameAnimation { running: root.sliding; onTriggered: root._slide(frameTime) }" in SRC
    move = SRC[SRC.index("function _moveTo(apply)"):]
    move = move[: move.index("\n    }\n")]
    assert "reducedMotion" in move and "slideX = fromX - Math.round(_cardX(card.width));" in move
    assert "x: Math.round(root._cardX(width) + root.slideX)" in SRC


def test_the_ticker_draws_words_as_plain_text():
    # Plain text, or (sound clips on) markup built only from escaped words and chip glyphs.
    for name in ("tickOld", "tickFresh"):
        block = SRC[SRC.index("id: " + name):]
        block = block[: block.index("}")]
        assert "textFormat: root.soundsOn ? Text.StyledText : Text.PlainText" in block
        assert "text: root.soundsOn ? root._chipsMarkup(root.tick" in block
    chips = SRC[SRC.index("function _chipsMarkup(t)"):]
    chips = chips[: chips.index("\n    }\n")]
    assert ": _esc(word)).join" in chips and "_esc(parts[i].mark)" in chips


def test_no_host_no_wait_for_one():
    # A host that names no seats: under the island the seat is known before the take starts,
    # no wait for a window either. One that names them is waited for only by the ticker.
    hold = SRC[SRC.index("function _holdForHost() {"):]
    hold = hold[: hold.index("\n    }\n")]
    assert 'return pillStyle === "ticker" && hostSeen && !onTarget && !seatTop;' in hold
    assert 'if (hostSeen && hostSeat !== "") return pillStyle === "ticker" && P.holdForHost(' in hold
    assert "if (_holdForHost()) { if (card.morph < 0.01) card.opacity = 0; entranceHold.restart(); }" in SRC


def test_under_the_island_the_pill_sits_top_centre_on_its_screen():
    assert "root.underMap = w.under && typeof w.under === \"object\" ? w.under : ({});" in SRC
    assert "top: seatTop, underY: underY," in SRC
    assert "const v = underMap ? underMap[screenName] : undefined;" in SRC
    # The window seat never applies under the island, and the ticker stays one line there.
    assert "readonly property bool onTarget: !seatTop && targetFits" in SRC
    assert 'if (pillStyle !== "ticker" || !targetCurrent) return false;' in SRC
    assert "top: seatTop" in SRC
    # A host that names seats puts it there only when it says so, or when the window won't hold it.
    assert 'readonly property bool seatTop: underY >= 0 && (hostSeat === "" || hostSeat === "island" || !targetFits)' in SRC


def test_width_moves_on_the_hosts_spring_never_a_jump():
    assert "Behavior on width" not in SRC
    assert "width: settled ? (root.reducedMotion ? fullW : root.wNow) : dot + (root.wFrom - dot) * morph" in SRC
    spring = SRC[SRC.index("function _springW(dt) {"):]
    spring = spring[: spring.index("\n    }\n")]
    assert "const k = glideK, c = glideC, goal = card.fullW;" in spring
    assert "onFinished: { root.wNow = card.width; root.wVel = 0; card.settled = true; }" in SRC
    assert "ScriptAction { script: { root.wFrom = card.width; card.settled = false; } }" in SRC


def test_the_pill_reads_the_target_window_again_when_a_take_starts():
    # voxtype-toggle.sh swaps target_window (a link moved into place), so a
    # watch on the old file goes stale and the pill named the previous app.
    assert 'onVstateChanged: if (vstate === "recording" || vstate === "streaming") targetWindowFile.reload()' in SRC
    assert "id: targetWindowFile" in SRC


def test_the_island_style_hides_the_pill_only_while_its_host_lives():
    assert 'readonly property string pillStyle: wishStyle === "island" && !hostAlive ? envStyle : wishStyle' in SRC
    assert 'readonly property bool islandHidden: pillStyle === "island"' in SRC
    assert "visible: !islandHidden" in SRC
    assert '"/kuwai/voxtype-host.pid"' in SRC
    check = SRC[SRC.index("function _checkHost()"):]
    check = check[: check.index("\n    }\n")]
    assert '"/proc/" + pid + "/comm"' in check
    assert 'root.hostAlive = c === "qs" || c === "quickshell"' in SRC


def test_a_hidden_pill_does_no_per_frame_work_and_never_lingers():
    assert "enabled: root.audio !== null && !root.islandHidden" in SRC
    assert "running: root.listening && !root.islandHidden" in SRC
    assert "if (wasActive && islandHidden) {\n                _finishExit();" in SRC


def test_without_a_host_the_default_is_still_the_ticker():
    assert 'envStyle: _style(Quickshell.env("VOXTYPE_OSD_PILL")).replace("island", "") || "ticker"' in SRC
    assert "root.wishStyle = root._style(w.style) || root.envStyle;" in SRC


def test_the_host_palette_colours_the_pill_and_only_well_formed_ones():
    assert 'root.hostPalette = w.palette && typeof w.palette === "object" ? w.palette : ({});' in SRC
    assert "return /^#[0-9a-fA-F]{6}$/.test(v) ? v : fallback;" in SRC
    assert 'readonly property color checkColor: _pal("done", "#86E0B4")' in SRC
    assert 'readonly property color warnColor: _pal("warn", _color("warning", "#F2CC4D"))' in SRC
    accent = SRC[SRC.index("function _accentFor(s)"):]
    accent = accent[: accent.index("\n    }\n")]
    for key in ("writing", "listening"):
        assert '_pal("%s"' % key in accent


def test_the_seat_is_written_atomically_while_shown_and_removed_with_the_pill():
    view = SRC[SRC.index("id: seatFile"):]
    view = view[: view.index("}")]
    assert 'path: root._runtimeDir.length > 0 ? root._runtimeDir + "/kuwai/voxtype-pill-seat.json" : ""' in view
    assert "atomicWrites: true" in view and "blockWrites: true" in view
    assert "readonly property bool seatShown: hostSeen && visible && surfaceShown && card.opacity > 0.01 && card.width > 0" in SRC
    push = SRC[SRC.index("function _pushSeat() {"):]
    push = push[: push.index("\n    }\n")]
    assert "seatDrop.running = true" in push and "seatFile.setText(t + " in push
    assert 'command: ["rm", "-f", "--", seatFile.path]' in SRC
    assert "onExited: if (root.seatNow) root._pushSeat()" in SRC
    assert "P.seatRect({ x: card.x, y: card.y, w: card.width, h: card.height }," in SRC


def test_a_late_frame_never_makes_the_pill_leap():
    # A long take laid out at once stalls a frame; the glide and the width spring
    # advance by one 30 Hz frame at most after it (a 64 px leap in 18 ms was seen).
    assert "readonly property real springStepMax: 1 / 30" in SRC
    assert SRC.count("Math.min(dt, springStepMax)") == 2
    assert "Math.min(dt, 0.05)" not in SRC
