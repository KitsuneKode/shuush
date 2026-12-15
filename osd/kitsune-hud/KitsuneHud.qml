// kitsune-hud — voxtype Quickshell style package (compact island).
//
// One small pill:  [ ▂▅█▅▂ ]  Listening            0:14
//                  [ ~~~~~ ]  "…so the idea is we cache the tokens"
//
// Signals consumed (all from the parent OsdSurface):
//   - daemonState   recording / streaming / transcribing (StateReader)
//   - audio         peak/rms/vad frames (audio-bridge sidecar)
//   - liveText      $XDG_RUNTIME_DIR/voxtype/live_text, maintained by the
//                   voxtype-live-osd watcher (journal → file transport)
//   - liveInField   $XDG_RUNTIME_DIR/voxtype/live_in_field, present while the
//                   voxtype fork shows the words in the field (preedit)
//   - recording.json / outcome.json   voxtype's own state files (stock 1.3.1
//                   has them): when the take started and how it ended. The
//                   fork's output_done marker and Shuush's session_start are
//                   the fallback for a daemon or a moment without them.
//
// With the voxtype fork's streaming preview, live words arrive while
// "streaming" (~3 updates/s); the cleanup script shows the raw text while
// "transcribing". The layout collapses to a compact pill when there is no
// text, grows to one line, then two, then scrolls like captions.
//
// The parent OsdSurface handles visibility (non-idle only) and
// click-through; this item fills the screen and positions its own card
// from the resolved config (position / margin_px / offset_x / offset_y).
//
// Four ways to show a take (pillStyle):
//   ticker  the newest words on one line (the default). Where the host
//           (kuwai) seats it: just above the focused field (a chat app's
//           composer), on the window's bottom edge (a terminal; inside its
//           corner when maximised), or under its island (fullscreen, a window
//           it can't see), where it stays one line; the whole take where the
//           field can't show it
//   field   words here only where the field can't show them
//   words   every word here, a sliding window of the newest, unless the
//           field shows them (no style ever says the field's words twice)
//   status  never words: meter, state and clock; the host shows them elsewhere
//   island  nothing here: the host (kuwai) shows the take in its island; only
//           while that host is alive, else VOXTYPE_OSD_PILL or the ticker
//
// Every take is the pill's: dictation and the Do key's commands alike. A
// command take (shuush's do.json says "listening") is drawn in the writing
// colour with the words heard, then its result; a tap's result (Enter sent)
// and a card that asks first are endings with no take behind them. What each
// ending says, its colour and the mark the meter gathers into come from
// pill.mjs. Cards and recoveries have buttons: while they show, the surface
// takes the pointer over those buttons only.

import QtQuick
import Quickshell
import Quickshell.Io
import QtQuick.Effects
import "pill.mjs" as P

Item {
    id: root

    // Synced by OsdSurface._syncCustomItem()
    property string daemonState: "idle"
    property var audio: null
    property var theme: null
    property var recipe: null
    property string assetRoot: ""

    // vstate = daemonState with torn reads filtered out. The daemon rewrites
    // its one-word state file in place, so readers occasionally see "" for a
    // frame; deriving flags from that blinked the clock/label and reset the
    // session. Everything below reads `vstate`, never daemonState directly.
    property string vstate: "idle"
    function _isActive(s) { return s === "recording" || s === "streaming" || s === "transcribing"; }
    readonly property bool active: _isActive(vstate)
    readonly property bool listening: vstate === "recording" || vstate === "streaming"
    readonly property bool polishing: vstate === "transcribing"
    // Motion tokens (Emil Kowalski's curves). Dictation starts from a hotkey
    // tens of times a day, so nothing bounces and nothing exceeds ~220ms;
    // the morph is the one motion with a job (same object, new state).
    readonly property var easeOut:   [0.23, 1, 0.32, 1, 1, 1]      // enter / exit
    readonly property var easeInOut: [0.77, 0, 0.175, 1, 1, 1]     // on-screen morph
    // Size and scroll use a strong ease-out (200/220/240ms), not a spring. The
    // earlier spring (K=5, damping 0.45) measured fast in isolation, but in
    // the live pill the widening read as a slow wipe in screenshot bursts and
    // cut each new word in letter by letter; ease-out covers most of the
    // distance in the first frames and 200ms finishes before the next chunk
    // (~300ms), so retargets start from rest.
    // No system-wide reduced-motion signal on Hyprland; opt in per user.
    // Reduced = opacity/color only, no scale, rise or morph.
    readonly property bool reducedMotion: Quickshell.env("VOXTYPE_OSD_REDUCED_MOTION") === "1" || hostStill
    // Liquid glass needs the compositor to blur behind the pill (Hyprland:
    // a `layerrule` with blur on and ignore_alpha 0.5 for namespace
    // voxtype-osd). Without it, or with VOXTYPE_OSD_REDUCED_TRANSPARENCY=1,
    // the tint goes back to near-solid so text never sits on raw content.
    readonly property bool reducedTransparency: Quickshell.env("VOXTYPE_OSD_REDUCED_TRANSPARENCY") === "1"

    // ------------------------------------------------------------------
    // Style, text size and target
    // A host shell that draws this pill (kuwai) states its wishes beside its
    // host pid file: {"style", "textScale", "target": {address, monitor, x, y,
    // w, h, seam, field}} in $XDG_RUNTIME_DIR/kuwai/voxtype-pill.json, the
    // target in the monitor's logical pixels; seam is the y of the line the
    // host draws under the window, when it draws one outside it; field the
    // focused field's box, when the host knows it. `seat` is where the host
    // wants the pill: "field" (just above that field), "seam" (the window's
    // bottom edge) or "island" (under its island); `wait` that it is still
    // finding the window or its field, `at` when it saw the take start. `glide` is the spring
    // the host moves its ring with ({stiffness, damping}), so the pill follows
    // a moving window the same way; `still` is the host's reduced motion.
    // Without a host: VOXTYPE_OSD_PILL and VOXTYPE_OSD_TEXT_SCALE, else the
    // default ticker style at 1x.
    readonly property var pillStyles: ["island", "field", "words", "ticker", "status"]
    function _style(v) { return pillStyles.indexOf(String(v)) >= 0 ? String(v) : ""; }
    function _scale(v) { const n = Number(v); return n > 0 ? Math.max(1, Math.min(2, n)) : 0; }
    readonly property string envStyle: _style(Quickshell.env("VOXTYPE_OSD_PILL")).replace("island", "") || "ticker"
    readonly property real envScale: _scale(Quickshell.env("VOXTYPE_OSD_TEXT_SCALE")) || 1
    property string wishStyle: envStyle
    readonly property string pillStyle: wishStyle === "island" && !hostAlive ? envStyle : wishStyle
    property real textScale: envScale
    property var targetBox: null
    property bool hostSeen: false
    // The host's dictation palette ({listening, writing, done, warn, bad} as
    // #rrggbb), so the pill, its ring and its island share one set of
    // colours. Each missing or malformed one keeps the pill's own.
    property var hostPalette: ({})
    function _pal(key, fallback) {
        const v = String(hostPalette[key] || "");
        return /^#[0-9a-fA-F]{6}$/.test(v) ? v : fallback;
    }
    property bool hostStill: false
    // The host's screen is being shared (no words, names or asks) and its
    // high contrast setting (solid glass, stronger text).
    property bool hostHide: false
    property bool hostContrast: false
    property real glideK: 1069
    property real glideC: 57.5
    FileView {
        id: wishFile
        path: root._runtimeDir.length > 0 ? root._runtimeDir + "/kuwai/voxtype-pill.json" : ""
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: {
            let w = {};
            try { w = JSON.parse(text() || "{}") || {}; } catch (e) { w = {}; }
            root.hostSeen = true;
            root.hostStill = w.still === true;
            root.hostHide = w.hide === true;
            root.hostContrast = w.contrast === true;
            root.hostPalette = w.palette && typeof w.palette === "object" ? w.palette : ({});
            root._checkHost();
            const g = w.glide || {};
            root.glideK = Number(g.stiffness) > 0 ? Number(g.stiffness) : 1069;
            root.glideC = Number(g.damping) > 0 ? Number(g.damping) : 57.5;
            const t = w.target;
            root.hostAway = w.away === true;
            root.hostWait = w.wait === true;
            root.hostTakeAt = Number(w.at) || 0;
            root._moveTo(() => {
                root.wishStyle = root._style(w.style) || root.envStyle;
                root.textScale = root._scale(w.textScale) || root.envScale;
                root.targetBox = t && t.w > 0 && t.h > 0 ? t : null;
                root.underMap = w.under && typeof w.under === "object" ? w.under : ({});
                root.hostSeat = ["field", "seam", "island"].indexOf(String(w.seat)) >= 0 ? String(w.seat) : "";
                root.kuuDock = P.kuuDock(w.seat, w.kuu, root.kuuDock);
            });
            if (entranceHold.running && !root._holdForHost()) { entranceHold.stop(); entrance.restart(); }
        }
        onLoadFailed: {
            root.hostSeen = false; root.hostStill = false; root.hostHide = false; root.hostContrast = false; root.hostPalette = ({});
            root.hostAway = false; root.hostWait = false; root.hostTakeAt = 0;
            root._moveTo(() => { root.wishStyle = root.envStyle; root.textScale = root.envScale; root.targetBox = null; root.underMap = ({}); root.hostSeat = ""; root.kuuDock = null; });
        }
    }
    readonly property real ts: textScale

    // Under the island
    // The host says where its island ends on each screen ({"<output>": y},
    // `under`, logical pixels: its notch or floating island, grown, peeking a
    // notification or holding a panel): the pill sits centred just under it,
    // on the take's screen, so it never covers a composer or a prompt, and
    // glides when the island grows or shrinks. Its top centre is its anchor:
    // it grows out of it, widens about it and folds back into it. `away`: the
    // take's window isn't the focused one any more (the words go to it only
    // once it is again; otherwise the take is kept, with Bring it back).
    property var underMap: ({})
    property bool hostAway: false
    property string hostSeat: ""
    property bool hostWait: false
    property real hostTakeAt: 0
    readonly property real underY: {
        const v = underMap ? underMap[screenName] : undefined;
        return typeof v === "number" && isFinite(v) && v >= 0 ? v : -1;
    }
    // A host that names seats (kuwai) puts the pill under its island only for
    // a fullscreen window, a window it can't see, or one the pill can't sit
    // on; one that doesn't name them keeps it there whenever it has an island.
    readonly property bool seatTop: underY >= 0 && (hostSeat === "" || hostSeat === "island" || !targetFits)

    // Docked at Kuu
    // The host's companion is out (seat "kuu", pill.mjs kuuDock): the pill is
    // its voice, beside its medallion on its monitor. It folds toward Kuu
    // while Kuu hops and says so in its seat file, so Kuu never hops away
    // from words still showing.
    property var kuuDock: null
    readonly property bool kuuHere: kuuDock !== null && kuuDock.monitor === screenName
    readonly property bool kuuFolding: kuuHere && kuuDock.state === "fold"
    property real kuuFold: kuuFolding ? 1 : 0
    Behavior on kuuFold { enabled: !root.reducedMotion; NumberAnimation { duration: 120; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut } }
    readonly property bool kuuFolded: kuuFolding && kuuFold > 0.99
    onKuuFoldedChanged: seatPush.start()
    opacity: 1 - kuuFold
    transform: Scale {
        origin.x: root.kuuHere ? root.kuuDock.anchor.x : 0
        origin.y: root.kuuHere ? root.kuuDock.anchor.y : 0
        xScale: root.reducedMotion ? 1 : 1 - root.kuuFold * 0.12
        yScale: xScale
    }
    property var kuuHeld: null
    onKuuDockChanged: {
        seatPush.start();
        if (kuuHere && kuuHeld && kuuHeld.until > Date.now() && note !== kuuHeld && !active) _showNote(kuuHeld);
        if (!kuuHere && note && (note.kind === "speaking" || note.kind === "wake-listening")) { noteHold.stop(); _leave(); }
    }
    FileView {
        path: root.kuuDock !== null && root._runtimeDir.length > 0 ? root._runtimeDir + "/voxtype/wake-speaking.json" : ""
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: root._kuuSays(P.wakeSpeech(text(), Date.now()))
        onLoadFailed: root._kuuSays(null)
    }
    function _kuuSays(e) {
        if (e) {
            kuuHeld = e;
            if (kuuHere && !active && note !== e) _showNote(e);
            return;
        }
        if (kuuHeld && kuuHeld.kind === "speaking") kuuHeld = null;
        if (note && note.kind === "speaking") { noteHold.stop(); _leave(); }
    }

    // Hidden for the island style only while the host that asked for it is
    // running: its pid file sits beside the wishes, and a host that died (the
    // wishes left behind) must never leave a take with nothing on screen.
    property bool hostAlive: false
    readonly property bool islandHidden: pillStyle === "island"
    visible: !islandHidden
    FileView { id: hostPidFile; blockAllReads: true; path: root._runtimeDir.length > 0 ? root._runtimeDir + "/kuwai/voxtype-host.pid" : ""; blockLoading: true; printErrors: false }
    FileView {
        id: hostProc
        blockAllReads: true
        blockLoading: true
        printErrors: false
        onLoaded: { const c = (text() || "").trim(); root.hostAlive = c === "qs" || c === "quickshell"; }
        onLoadFailed: root.hostAlive = false
    }
    function _checkHost() {
        hostPidFile.reload();
        const pid = (hostPidFile.text() || "").trim();
        if (!/^[0-9]+$/.test(pid)) { hostAlive = false; return; }
        const at = "/proc/" + pid + "/comm";
        if (hostProc.path !== at) hostProc.path = at;
        else hostProc.reload();
        hostProc.text();
    }
    readonly property bool calmMeter: pillStyle !== "field"
    // The ticker sits on the target window: the take's window, on this
    // screen, big enough to hold the pill with room around it. Anything else
    // (a tiny window, one on another monitor, no host) keeps the screen spot.
    property string targetAddress: ""
    property string screenName: { const w = root.QsWindow.window; return w && w.screen ? String(w.screen.name) : ""; }
    readonly property bool targetCurrent: { const t = targetBox; return !!t && (!t.address || t.address === targetAddress); }
    readonly property bool targetFits: {
        const t = targetBox;
        if (kuuHere) return false;
        if (pillStyle !== "ticker" || !targetCurrent) return false;
        if (t.monitor && screenName && t.monitor !== screenName) return false;
        return t.w >= maxCardWidth + 48 && t.h >= 160 * ts
            && t.x >= 0 && t.y >= 0 && t.x + t.w <= width + 1 && t.y + t.h <= height + 1;
    }
    readonly property bool onTarget: !seatTop && targetFits
    // Just above the focused field, when the host seats it there.
    readonly property bool onField: onTarget && hostSeat === "field" && !!targetBox.field
    // A line of the field's own text between it and the pill: the composer's
    // last row and caret stay clear, and a field growing a line has room.
    readonly property int fieldGap: Math.round(22 * ts)
    readonly property int targetInset: Math.round(8 * ts)
    // How far the pill may reach into the window from the line under it: a
    // pill at 2x text centred on the line covered a composer's last row.
    readonly property int seatReach: 8
    // Where you dragged the pill, by app (window class): its centre as a
    // fraction of the window, kept in $XDG_STATE_HOME/shuush/pill-spots.json.
    property var spotMap: ({})
    property string targetClass: ""
    readonly property var spot: onTarget && targetClass && spotMap[targetClass] ? spotMap[targetClass] : null
    FileView {
        id: spotsFile
        path: root._stateDir.length > 0 ? root._stateDir + "/shuush/pill-spots.json" : ""
        printErrors: false
        onLoaded: root.spotMap = P.spots(text(), 64)
    }
    readonly property string _stateDir: {
        const v = Quickshell.env("XDG_STATE_HOME");
        if (v && String(v).length > 0) return String(v);
        const h = Quickshell.env("HOME");
        return h ? String(h) + "/.local/state" : "";
    }
    function _keepSpot(x, y) {
        const at = P.spotOf({ x: x, y: y, w: card.width, h: card.height }, targetBox);
        if (!targetClass) return;
        const next = Object.assign({}, spotMap);
        if (at) next[targetClass] = at; else delete next[targetClass];
        spotMap = next;
        Quickshell.execDetached(["mkdir", "-p", "--", root._stateDir + "/shuush"]);
        spotsFile.setText(JSON.stringify(next) + "\n");
    }

    // ------------------------------------------------------------------
    // Glide
    // When the window moves or the host says something new about it, the
    // pill keeps its place on screen and glides to the
    // new one on the host's ring spring: the offset left over springs to
    // zero, and a new move mid-glide keeps its velocity. Only while the pill
    // is on a window and showing; reduced motion moves it at once.
    property real slideX: 0
    property real slideY: 0
    property real slideVX: 0
    property real slideVY: 0
    readonly property bool sliding: slideX !== 0 || slideY !== 0 || slideVX !== 0 || slideVY !== 0
    function _moveTo(apply) {
        // Only a pill on screen glides: one still waiting to enter (a dot not
        // yet grown, hidden while the entrance waits for the host) takes its
        // seat at once.
        const was = (onTarget || seatTop || kuuHere) && (active || lingering) && card.opacity > 0 && card.morph > 0.01 && kuuFold < 0.01;
        const fromX = card.x, fromY = card.y;
        apply();
        if (!was || !(onTarget || seatTop || kuuHere) || kuuFold > 0.01 || reducedMotion) { slideX = 0; slideY = 0; slideVX = 0; slideVY = 0; return; }
        slideX = fromX - Math.round(_cardX(card.width));
        slideY = fromY - Math.round(_cardY(card.height) + card.dropOffset);
    }
    // A frame that came late (a long take laid out at once) advances the
    // springs by one 30 Hz frame at most, so the pill never leaps after it.
    readonly property real springStepMax: 1 / 30
    function _slide(dt) {
        if (reducedMotion) { slideX = 0; slideY = 0; slideVX = 0; slideVY = 0; return; }
        const k = glideK, c = glideC;
        let t = Math.min(dt, springStepMax), x = slideX, y = slideY, vx = slideVX, vy = slideVY;
        while (t > 0) {
            const h = Math.min(t, 0.002);
            vx += (-k * x - c * vx) * h; x += vx * h;
            vy += (-k * y - c * vy) * h; y += vy * h;
            t -= h;
        }
        const rest = Math.abs(x) < 0.25 && Math.abs(y) < 0.25 && Math.abs(vx) < 5 && Math.abs(vy) < 5;
        slideX = rest ? 0 : x; slideY = rest ? 0 : y;
        slideVX = rest ? 0 : vx; slideVY = rest ? 0 : vy;
    }
    FrameAnimation { running: root.sliding; onTriggered: root._slide(frameTime) }

    // Width on the same spring: wNow follows the card's full width while it
    // is settled; wFrom is the width it grows from or folds out of.
    property real wNow: 0
    property real wVel: 0
    property real wFrom: 0
    readonly property bool widening: card.settled && !reducedMotion && (Math.abs(card.fullW - wNow) > 0.25 || Math.abs(wVel) > 5)
    function _springW(dt) {
        const k = glideK, c = glideC, goal = card.fullW;
        let t = Math.min(dt, springStepMax), x = wNow - goal, v = wVel;
        while (t > 0) {
            const h = Math.min(t, 0.002);
            v += (-k * x - c * v) * h; x += v * h;
            t -= h;
        }
        const rest = Math.abs(x) < 0.25 && Math.abs(v) < 5;
        wNow = rest ? goal : goal + x;
        wVel = rest ? 0 : v;
    }
    FrameAnimation { running: root.widening; onTriggered: root._springW(frameTime) }

    // The seat, for the host's ring
    // While this surface shows the pill (a host is there to read it), its
    // rect goes to $XDG_RUNTIME_DIR/kuwai/voxtype-pill-seat.json, written
    // atomically (a temporary file renamed over it): the ring leaves a gap
    // under it and keeps its app tag clear of it. The first rect is written at
    // once, later ones at most every 50 ms; the file goes when the pill does.
    // A surface on another output (kept for when the take moves there) never
    // writes it.
    readonly property bool surfaceShown: { const w = root.QsWindow.window; return !w || w.visible !== false; }
    readonly property bool seatShown: hostSeen && visible && surfaceShown && card.opacity > 0.01 && card.width > 0
    readonly property var seatNow: seatShown
        ? P.seatRect({ x: card.x, y: card.y, w: card.width, h: card.height },
                     { x: _cardX(card.fullW), y: _cardY(card.fullH) + card.dropOffset, w: card.fullW, h: card.fullH })
        : null
    property string _seatWritten: ""
    onSeatNowChanged: { if (seatNow && _seatWritten === "") _pushSeat(); else seatPush.start(); }
    Timer { id: seatPush; interval: 50; onTriggered: root._pushSeat() }
    function _pushSeat() {
        if (!seatNow) {
            if (_seatWritten !== "" && !seatDrop.running) { _seatWritten = ""; seatDrop.running = true; }
            return;
        }
        const t = P.seatJson(screenName, seatNow, kuuHere ? { seq: kuuDock.seq, folded: kuuFolded } : null);
        if (t === _seatWritten || seatDrop.running) return;
        _seatWritten = t;
        seatFile.setText(t + "\n");
    }
    FileView {
        id: seatFile
        path: root._runtimeDir.length > 0 ? root._runtimeDir + "/kuwai/voxtype-pill-seat.json" : ""
        atomicWrites: true
        blockWrites: true
        printErrors: false
    }
    // Removed, then written again if the pill came back while it went.
    Process {
        id: seatDrop
        command: ["rm", "-f", "--", seatFile.path]
        onExited: if (root.seatNow) root._pushSeat()
    }
    onPillStyleChanged: { _gateWords(); if (!active && !lingering) maskWords = pillStyle === "words" || pillStyle === "ticker"; }
    onWishStyleChanged: if (wishStyle === "island") _checkHost()

    // ------------------------------------------------------------------
    // Transcript transport
    property string liveText: ""
    // What the pill shows. Follows liveText while a session is active and
    // freezes through the exit, because the watcher empties live_text the
    // moment the state goes idle, which would collapse the pill mid-exit.
    property string shownText: ""
    // Change handlers test vstate directly: a sibling binding such as
    // `active` can still hold its old value while this handler runs.
    // While polishing, live_text is only ever replaced, never legitimately
    // emptied: an empty write there is the end-of-session clear, which can
    // land before the idle state does (separate file watches), and taking
    // it folded the pill back to "Polishing" under the delivered check.
    // A command's words are its label, never a transcript: they're not typed.
    onLiveTextChanged: if (_isActive(vstate) && !cmdTake && !finalShown && (liveText !== "" || vstate !== "transcribing")) shownText = liveText

    // ------------------------------------------------------------------
    // Cleaned text
    // voxtype-postprocess.sh writes pp_final ("<epoch ms>" then the text) as
    // it hands the cleaned text over. The pill swaps the heard words for it
    // and the words cleanup actually changed (a repaired name, a fixed
    // mishearing) glow in the accent colour and settle. Capitals and
    // punctuation alone do not count; a rewrite of most of the take swaps
    // without marking, since marking everything says nothing.
    property bool finalShown: false
    property var _changed: []          // per word of the cleaned text
    property double _changedAt: 0
    property int changedCount: 0
    readonly property int highlightMs: 900
    readonly property bool highlighting: _changedAt > 0 && nowMs < _changedAt + highlightMs
    function _norm(w) { return w.toLowerCase().replace(/[.,!?;:"'()\[\]{}…“”‘’*_-]/g, ""); }
    function _changedWords(heard, cleaned) {
        const a = heard.map(_norm), b = cleaned.map(_norm);
        const n = a.length, m = b.length;
        if (n === 0 || m === 0) return new Array(m).fill(false);
        // Longest common subsequence: a cleaned word on it was heard as is.
        const L = [];
        for (let i = 0; i <= n; i++) L.push(new Array(m + 1).fill(0));
        for (let i = n - 1; i >= 0; i--)
            for (let j = m - 1; j >= 0; j--)
                L[i][j] = a[i] === b[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
        const changed = new Array(m).fill(true);
        let i = 0, j = 0;
        while (i < n && j < m) {
            if (a[i] === b[j]) { changed[j] = false; i++; j++; }
            else if (L[i + 1][j] >= L[i][j + 1]) i++;
            else j++;
        }
        for (let k = 0; k < m; k++) if (b[k] === "") changed[k] = false;
        return changed;
    }
    FileView {
        path: root._runtimeDir.length > 0 ? root._runtimeDir + "/voxtype/pp_final" : ""
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: {
            sensitiveFile.reload(); sensitiveFile.text();
            if (root.hideWords) return;
            const raw = text() || "";
            const nl = raw.indexOf("\n");
            const at = Number(nl > 0 ? raw.substring(0, nl) : 0);
            const cleaned = nl > 0 ? root._cap(raw.substring(nl + 1)) : "";
            if (!(at >= Math.min(root.localStart, root.startedAt) - 100) || cleaned.length === 0) return;
            if (!(root.polishing || root.exiting || root.active)) return;
            const heard = root.transcriptShown;
            const words = cleaned.split(" ");
            let changed = heard.length > 0 ? root._changedWords(heard.split(" "), words) : [];
            const count = changed.filter(c => c).length;
            if (count === 0 || count > Math.max(2, words.length / 2)) changed = [];
            root.finalShown = true;
            root._changed = changed;
            root.changedCount = changed.length > 0 ? count : 0;
            root.shownText = cleaned;
            root._changedAt = root.changedCount > 0 ? Date.now() : 0;
            root.nowMs = Date.now();
        }
    }

    // ------------------------------------------------------------------
    // Exit and delivery confirmation
    // The surface used to vanish the instant the daemon went idle. Now the
    // pill holds it (`lingering`, read by OsdSurface) for a short exit, and
    // when the transcript was actually delivered, a check draws itself in
    // the meter's place first. "Delivered" comes from the daemon's
    // output_done marker (written only on success), never from the idle
    // edge, which also ends cancelled, empty and failed sessions.
    property bool exiting: false
    // OsdSurface keeps the surface up while this is true: a take's exit, an
    // ending or a card with no take behind it, a key the daemon hasn't
    // answered yet, a command waiting for its result.
    readonly property bool lingering: exiting || note !== null || cmdWaiting || (_isActive(vstate) && !_isActive(daemonState))
    property bool confirmed: false
    property string takeId: ""
    property string terminalLabel: ""
    property string cleanupTake: ""
    // Longer when cleanup changed words, so the marked ones can be read.
    readonly property int confirmHoldMs: changedCount > 0 ? 800 : 420
    // Delivered, but as heard: every cleanup provider failed and
    // voxtype-postprocess.sh fell through to the raw transcript. The check
    // turns amber and the pill says so, held long enough to read, instead of
    // passing for a cleaned insert ("never a silent fallback").
    property bool deliveredRaw: false
    property string ppVia: ""
    property string ppNote: ""
    // The pool's note counts only for the take it was written for.
    readonly property string takeNote: cleanupTake === takeId ? ppNote : ""
    readonly property string takeBy: cleanupTake === takeId ? P.cleanedBy(ppVia) : ""
    readonly property int rawHoldMs: 1400
    // Cancelled (Escape / SUPER+SHIFT+D via voxtype-cancel.sh, which writes
    // `cancelled`): the transcript folds away, the bars lie flat and the
    // pill says so briefly, instead of vanishing like an empty session.
    property bool wasCancelled: false
    // First Escape arms cancel for 600ms (voxtype-cancel.sh writes
    // `cancel_armed`); the pill says how to finish it.
    property bool cancelArmed: false
    FileView {
        path: root._runtimeDir.length > 0 ? root._runtimeDir + "/voxtype/cancel_armed" : ""
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: {
            const ms = Number((text() || "").trim());
            if (ms > 0 && root.active && ms >= root.localStart - 100 && Date.now() - ms < 600) {
                root.cancelArmed = true;
                armedTimer.interval = Math.max(1, 600 - (Date.now() - ms));
                armedTimer.restart();
            }
        }
    }
    Timer { id: armedTimer; onTriggered: root.cancelArmed = false }

    property double handsFreeAt: 0
    FileView {
        path: root.listening && root._runtimeDir.length > 0 ? root._runtimeDir + "/voxtype/handsfree" : ""
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: root.handsFreeAt = Number(text().trim()) || 0
        onLoadFailed: root.handsFreeAt = 0
    }

    FileView {
        id: takeFile
        blockAllReads: true
        path: root._runtimeDir + "/voxtype/take_id"
        blockLoading: true
        printErrors: false
    }
    FileView {
        id: ppResultFile
        blockAllReads: true
        blockLoading: true
        path: root._runtimeDir + "/voxtype/pp_result"
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: {
            const parts = text().trim().split(" ");
            root.ppVia = parts[1] || "";
            root.cleanupTake = parts[2] || "";
            root.ppNote = P.cleanupNote(parts[3]);
        }
    }
    FileView {
        id: outcomeFile
        blockAllReads: true
        path: root._runtimeDir + "/voxtype/outcome.json"
        blockLoading: true
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: root._settleQueue(text())
    }

    function terminalOutcome(record) {
        if (!record || !(record.at_ms >= localStart)) return "";
        if (record.take_id) {
            if (!capabilities || !capabilities.take_identity || record.take_id !== takeId) return "";
            return record.outcome;
        }
        if (!recordingStart || record.session_started_at_ms !== recordingStart) return "";
        if (record.outcome === "ok") return "output_complete";
        if (record.outcome === "cancelled") return "cancelled";
        if (record.outcome === "error" || record.outcome === "output_failed") return "failed";
        // An older daemon's ok includes a successful clipboard fallback.
        return "";
    }

    // Probe once per HUD. Hide text until the sensitive-field capability is known.
    property var capabilities: null
    Process {
        command: ["sh", "-c", "exec shuush caps"]
        running: true
        stdout: StdioCollector {
            onStreamFinished: {
                try {
                    const probe = JSON.parse(text);
                    root.capabilities = probe.probe_ok === false ? ({}) : probe.caps || ({});
                }
                catch (e) { root.capabilities = ({}); }
            }
        }
        onExited: if (root.capabilities === null) root.capabilities = ({})
    }
    property bool sensitiveField: true
    property bool privateTake: false
    // The daemon's own marker, or shuush-ime's (PP_IME=shuush), on any daemon.
    readonly property bool checkSensitive: capabilities !== null && (capabilities.sensitive_field !== false || capabilities.shuush_ime === true)
    // A private field (the daemon's marker, the take's own), or the host's
    // screen being shared: no words, and a card names nothing.
    readonly property bool privateNow: (checkSensitive && sensitiveField) || privateTake
    readonly property bool privateShown: capabilities === null || privateNow
    readonly property bool hidden: privateNow || hostHide
    readonly property bool hideWords: capabilities === null || hidden
    FileView {
        id: sensitiveFile
        blockAllReads: true
        path: root.checkSensitive ? root._runtimeDir + "/voxtype/sensitive_field" : ""
        blockLoading: true
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: {
            root.sensitiveField = true;
            if (root.active || root.exiting) root.privateTake = true;
        }
        onLoadFailed: error => { root.sensitiveField = error !== FileViewError.FileNotFound; }
    }
    FileView {
        id: privateFile
        blockAllReads: true
        path: root.capabilities && root.capabilities.take_identity && root.takeId ? root._runtimeDir + "/voxtype/takes/" + root.takeId + "/pp_private" : ""
        watchChanges: true
        blockLoading: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: root.privateTake = true
    }

    readonly property string _runtimeDir: {
        const xdg = Quickshell.env("XDG_RUNTIME_DIR");
        if (xdg && xdg.length > 0) return xdg;
        const uid = Quickshell.env("UID");
        return (uid && uid.length > 0) ? "/run/user/" + uid : "";
    }

    FileView {
        path: root._runtimeDir.length > 0 ? root._runtimeDir + "/voxtype/live_text" : ""
        watchChanges: true
        printErrors: false
        onLoaded: {
            sensitiveFile.reload(); sensitiveFile.text();
            if (root.takeId) { privateFile.reload(); privateFile.text(); }
            root.liveText = root.hideWords ? "" : (text() || "").trim();
            inFieldFile.reload();
        }
        onLoadFailed: root.liveText = ""
        onFileChanged: reload()
    }

    // Sound clips (PP_SOUND_CLIPS=1 in postprocess.env, docs/sound-clips.md).
    // A sound in the words (a word the recogniser spelled as one, or the
    // cleaned text's "[bonk]") shows as a small waveform chip in the host's
    // palette; voice that goes on with no new word adds a trailing chip while
    // it lasts. The take's sound_clips.json gives the chips their clip's
    // shape and the ending its count. Chips are glyphs inside the one Text:
    // nothing moves or redraws for them on its own.
    property bool soundsOn: false
    property string _soundRaw: ""
    readonly property var soundRec: soundsOn ? P.soundReceipt(_soundRaw, takeId) : null
    property var _soundWatch: null
    property bool likelySound: false
    readonly property string _confDir: {
        const v = Quickshell.env("XDG_CONFIG_HOME");
        if (v && String(v).length > 0) return String(v);
        const h = Quickshell.env("HOME");
        return h ? String(h) + "/.config" : "";
    }
    FileView {
        path: root._confDir.length > 0 ? root._confDir + "/voxtype/postprocess.env" : ""
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: {
            let on = false;
            for (const line of (text() || "").split("\n")) {
                const m = /^\s*(?:export\s+)?PP_SOUND_CLIPS=["']?([01])/.exec(line);
                if (m) on = m[1] === "1";
            }
            root.soundsOn = on;
        }
        onLoadFailed: root.soundsOn = false
    }
    FileView {
        path: root.soundsOn && root._runtimeDir.length > 0 ? root._runtimeDir + "/voxtype/sound_clips.json" : ""
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: root._soundRaw = text() || ""
        onLoadFailed: root._soundRaw = ""
    }
    function _soundTick(now) {
        if (!soundsOn) return;
        const st = P.soundWatch(_soundWatch, { now: now, length: liveText.length, speaking: level > speechLevel, listening: listening && !hideWords });
        _soundWatch = st;
        if (st.likely !== likelySound) likelySound = st.likely;
    }
    readonly property color chipListenColor: _pal("listening", "#66C7FF")
    function _chipColor(i, alpha) {
        const role = P.chipRole(i);
        const c = role === "listening" ? chipListenColor : role === "writing" ? cmdColor : checkColor;
        return Qt.rgba(c.r, c.g, c.b, alpha === undefined ? 1 : alpha).toString();
    }
    function _chipGlyphs(part) {
        const pk = soundRec && soundRec.peaks ? soundRec.peaks[part.name] : null;
        return P.chipBars(pk, part.name, 6);
    }
    // Words with their chips, escaped: for the transcript and the ticker.
    function _chipsMarkup(t) {
        const w = String(t || "").split(" ");
        const parts = P.soundFlags(w);
        let k = 0;
        return w.map((word, i) => parts[i].sound
            ? '<font color="' + _chipColor(k++) + '">' + _chipGlyphs(parts[i]) + '</font>' + _esc(parts[i].mark)
            : _esc(word)).join(" ");
    }
    // The same text as laid out, for measuring.
    function _chipsPlain(t) {
        const w = String(t || "").split(" ");
        const parts = P.soundFlags(w);
        return w.map((word, i) => parts[i].sound ? _chipGlyphs(parts[i]) + parts[i].mark : word).join(" ");
    }
    readonly property string _likelyChip: likelySound && !finalShown
        ? ' <font color="' + _chipColor(0, 0.55) + '">' + P.chipBars(null, "likely", 4) + '</font>' : ""

    // Words in the field
    // With `[output] preedit = true` the voxtype fork shows the take's words
    // underlined in the focused field and writes live_in_field while it does
    // (removed when the text lands). Words in both places read twice, so the
    // pill keeps its meter, label and clock and leaves the words out. The
    // daemon writes live_text a moment before live_in_field, so words wait
    // wordsWaitMs before they first show: long enough for the marker to land,
    // so the first word never flashes in a pill that is about to narrow.
    // Fields that can't show them (terminals, apps without text-input) never
    // get the marker and show words as before. The file can't be watched
    // before it exists, so every live_text update re-reads it, and the wait
    // ends with one more read: the words show only if it is still absent.
    property bool liveMarker: false
    property var liveRec: null
    readonly property bool liveInField: P.wordsInField(liveRec, takeId, liveMarker)
    FileView {
        id: liveRecFile
        path: root._runtimeDir.length > 0 ? root._runtimeDir + "/voxtype/take_live.json" : ""
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: root.liveRec = P.liveRecord(root.liveRec, text())
    }
    property bool wordsOk: false
    property bool _askedField: false
    readonly property int wordsWaitMs: 400
    FileView {
        id: inFieldFile
        path: root._runtimeDir.length > 0 ? root._runtimeDir + "/voxtype/live_in_field" : ""
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: { root._askedField = false; root.liveMarker = true; }
        onLoadFailed: {
            root.liveMarker = false;
            if (root._askedField) { root._askedField = false; root.wordsOk = root.active; }
        }
    }
    // Decided only while the take is on: the marker goes after the text
    // lands, and taking that mid-exit would flash the words under the check.
    // words: every word, no wait, unless the field shows them. status: never.
    // ticker: wordsOk gates both its forms, as field is: words already in
    // the field are never shown again in the pill.
    function _gateWords() {
        if (pillStyle === "status") { wordsWait.stop(); _askedField = false; wordsOk = false; return; }
        if (pillStyle === "words") { wordsWait.stop(); _askedField = false; if (active) wordsOk = !liveInField; return; }
        if (liveInField) { wordsWait.stop(); _askedField = false; wordsOk = false; return; }
        if (!wordsOk && active && transcriptShown !== "" && !wordsWait.running) wordsWait.restart();
    }
    Timer { id: wordsWait; interval: root.wordsWaitMs; onTriggered: { root._askedField = true; inFieldFile.reload(); } }
    onLiveInFieldChanged: _gateWords()
    onActiveChanged: _gateWords()

    // Class of the window this take will land in, written by
    // voxtype-toggle.sh when recording starts. The pill says so, because
    // "Listening" alone does not say where the text is going.
    property string destClass: ""
    onVstateChanged: if (vstate === "recording" || vstate === "streaming") targetWindowFile.reload()
    FileView {
        id: targetWindowFile
        path: root._runtimeDir.length > 0 ? root._runtimeDir + "/voxtype/target_window" : ""
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoadFailed: { root.destClass = ""; root.targetAddress = ""; root.targetClass = ""; }
        onLoaded: {
            let cls = "";
            let w = {};
            try { w = JSON.parse(text() || "{}") || {}; } catch (e) { w = {}; }
            cls = w.class || "";
            root.targetAddress = String(w.address || "");
            cls = String(cls).trim();
            root.targetClass = cls;
            const name = root._appName(cls);
            root.destClass = name.length > 24 ? name.substring(0, 23) + "…" : name;
        }
    }

    // The app's own name, not its window class: "com.t3tools.T3Code" is
    // "T3 Code" (its desktop entry); without one, the class's last part,
    // spaced and capitalised ("org.kde.dolphin" → "Dolphin", "kitty" → "Kitty").
    function _appName(cls) {
        if (!cls) return "";
        try {
            const e = DesktopEntries.heuristicLookup(cls);
            if (e && e.name) return String(e.name);
        } catch (err) {}
        const last = cls.split(".").pop().replace(/[-_]+/g, " ").replace(/([a-z])([A-Z])/g, "$1 $2");
        return last.charAt(0).toUpperCase() + last.slice(1);
    }

    // Only the last two lines are visible (the transcript scrolls inside a
    // clipped viewport), so cap what gets laid out on long dictations. The
    // cut lands far above the visible lines; it is never on screen.
    function _cap(text) {
        const t = (text || "").trim();
        if (t.length <= 600) return t;
        const cut = t.indexOf(" ", t.length - 600);
        return t.substring(cut > 0 ? cut + 1 : t.length - 600);
    }
    readonly property string transcriptShown: hideWords ? "" : _cap(shownText)
    // Under the island the ticker stays one line: the pill never grows a
    // second line mid-take.
    readonly property var wordsNow: P.wordsShown({ style: pillStyle, ok: wordsOk, inField: liveInField, length: transcriptShown.length, top: seatTop, cancelArmed: cancelArmed })
    readonly property bool hasText: wordsNow.text

    // ------------------------------------------------------------------
    // Streaming word reveal
    // Modelled on kobra.systems' streaming-word: every word that arrives
    // fades in over 180ms while its colour washes blue -> violet -> pink and
    // settles into the text colour, so the leading edge of the sentence
    // trails a short soft glow instead of words popping in. Nothing moves
    // (opacity and colour only), so it costs no layout. Words of one chunk
    // are staggered ~32ms apart (capped at 100ms for the whole chunk) to
    // read as a wave, never as added latency. A revised earlier word, a cap
    // slide, or reduced motion swaps instantly: fading rewritten words
    // reads as flicker.
    readonly property int revealMs: 180
    readonly property int revealStaggerMs: 32
    readonly property int revealStaggerCapMs: 100
    readonly property var washStops: [[115, 189, 255], [173, 141, 253], [234, 145, 188]]   // oklch 78/.13/250, 72/.16/295, 76/.12/350
    property var _words: []
    property var _births: []          // epoch ms each word starts revealing; 0 = settled
    property double _lastBirth: 0
    property double nowMs: Date.now()
    readonly property bool revealing: _lastBirth > 0 && nowMs < _lastBirth + revealMs
    function _esc(t) { return t.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); }
    function _trackWords(t) {
        const words = t.length > 0 ? t.split(" ") : [];
        const pw = _words;
        let append = !reducedMotion && words.length >= pw.length;
        for (let i = 0; append && i < pw.length; i++) {
            // the last previous word may still be growing ("hel" -> "hello")
            if (i < pw.length - 1 ? pw[i] !== words[i] : words[i].indexOf(pw[i]) !== 0) append = false;
        }
        let births = [];
        if (!append) {
            births = new Array(words.length).fill(0);
        } else {
            births = _births.slice(0, pw.length);
            const n = words.length - pw.length;
            if (n > 0) {
                const step = Math.min(revealStaggerMs, revealStaggerCapMs / n);
                const base = Date.now();
                for (let i = 0; i < n; i++) births.push(base + i * step);
                _lastBirth = births[births.length - 1];
            }
        }
        _words = words;
        _births = births;
        nowMs = Date.now();
    }
    onTranscriptShownChanged: { _trackWords(transcriptShown); _gateWords(); if (pillStyle === "ticker") _tick(transcriptShown); }
    Timer { interval: 16; repeat: true; running: !root.islandHidden && (root.revealing || (root.highlighting && !root.reducedMotion)); onTriggered: root.nowMs = Date.now() }
    // Reduced motion: the marked words hold their tint, then turn plain at once.
    Timer { interval: root.highlightMs; running: root.highlighting && root.reducedMotion; onTriggered: root._changedAt = 0 }
    readonly property var markStop: washStops[1]
    function _mark(p) {     // 0..1 progress -> accent fading into the text colour
        const f = reducedMotion ? 0 : Math.pow(Math.max(0, (p - 0.35) / 0.65), 1.6);
        const end = [fg.r * 255, fg.g * 255, fg.b * 255];
        const c = (i) => (markStop[i] + (end[i] - markStop[i]) * f) / 255;
        return Qt.rgba(c(0), c(1), c(2), 1).toString();
    }
    function _wash(p) {     // 0..1 progress -> "#aarrggbb" for that moment of the reveal
        const a = 1 - Math.pow(1 - p, 2.4);                       // ease: quick start, soft landing
        const stops = washStops;
        const end = [fg.r * 255, fg.g * 255, fg.b * 255];
        let from, to, f;
        if (p < 0.3)      { from = stops[0]; to = stops[1]; f = p / 0.3; }
        else if (p < 0.6) { from = stops[1]; to = stops[2]; f = (p - 0.3) / 0.3; }
        else              { from = stops[2]; to = end;      f = (p - 0.6) / 0.4; }
        const c = (i) => (from[i] + (to[i] - from[i]) * f) / 255;
        return Qt.rgba(c(0), c(1), c(2), a).toString();
    }
    // The i-th word's chip: its colour by its place among the take's chips,
    // arriving with its words' reveal (faded in by alpha only), or whole when
    // motion is reduced (no births then).
    function _chipAt(parts, i, births, now) {
        let k = 0;
        for (let j = 0; j < i; j++) if (parts[j].sound) k++;
        const p = births[i] > 0 ? Math.max(0, Math.min(1, (now - births[i]) / revealMs)) : 1;
        return '<font color="' + _chipColor(k, 1 - Math.pow(1 - p, 2.4)) + '">' + _chipGlyphs(parts[i]) + '</font>' + _esc(parts[i].mark);
    }
    readonly property string transcriptMarkup: {
        const w = _words, b = _births, now = nowMs;
        const parts = soundsOn ? P.soundFlags(w) : null;
        if (highlighting && _changed.length === w.length && w.join(" ") === transcriptShown) {
            const color = _mark((now - _changedAt) / highlightMs);
            return w.map((word, i) => parts && parts[i].sound ? _chipAt(parts, i, b, now) : _changed[i]
                ? '<font color="' + color + '">' + _esc(word) + '</font>' : _esc(word)).join(" ") + _likelyChip;
        }
        if (!revealing || w.length === 0 || w.join(" ") !== transcriptShown)
            return (parts ? _chipsMarkup(transcriptShown) : _esc(transcriptShown)) + _likelyChip;
        let out = "", plain = "";
        for (let i = 0; i < w.length; i++) {
            const sep = i > 0 ? " " : "";
            const p = b[i] > 0 ? Math.max(0, (now - b[i]) / revealMs) : 1;
            if (parts && parts[i].sound) { out += plain + sep + _chipAt(parts, i, b, now); plain = ""; continue; }
            if (p >= 1) { plain += sep + _esc(w[i]); continue; }
            out += plain + sep + '<font color="' + _wash(p) + '">' + _esc(w[i]) + '</font>';
            plain = "";
        }
        return out + plain + _likelyChip;
    }
    onHasTextChanged: if (!hasText) { transcript.resetOverflow(); card.peakTextW = 0; }

    // ------------------------------------------------------------------
    // Ticker (ticker style)
    // Only the newest words, one line, the same in every app: it says the
    // pill hears you without reading the field out twice. Settled words sit
    // in tickOld; the words of the newest update in tickFresh, which fades in
    // with a 4px rise while the line glides left by their width (one motion
    // for the whole update, never a stagger per word). The left edge fades
    // the oldest words out through a mask. A revised word swaps in place.
    readonly property bool tickerOn: wordsNow.ticker
    property string tickOldText: ""
    property string tickFreshText: ""
    property string _tickPrev: ""
    function _tick(t) {
        const k = P.tick(_tickPrev, t, 14);
        _tickPrev = t;
        tickOldText = k.old;
        tickFreshText = k.fresh;
        if (k.arrive) ticker.arrive(); else ticker.still();
    }
    onTickerOnChanged: if (tickerOn) _tick(transcriptShown)

    // ------------------------------------------------------------------
    // Session clock
    // localStart: when this OSD saw the session begin (late by spawn time).
    // fileStart:  watcher's timestamp (≤150ms late). Prefer fileStart when it
    // belongs to this session, i.e. lands within 3s of localStart.
    property double localStart: 0
    // voxtype's recording.json (started_at_ms) when it belongs to this take,
    // else the watcher's session_start; both are checked against localStart.
    property double recordingStart: 0
    property double watcherStart: 0
    readonly property double fileStart:
        (recordingStart > 0 && Math.abs(localStart - recordingStart) < 3000) ? recordingStart : watcherStart
    readonly property double startedAt:
        (fileStart > 0 && Math.abs(localStart - fileStart) < 3000) ? fileStart : localStart
    property int elapsed: 0

    function _clock(s) {
        const m = Math.floor(s / 60);
        const r = s % 60;
        return m + ":" + (r < 10 ? "0" : "") + r;
    }

    // Authoritative start time from the watcher (epoch ms, written on the
    // idle→active edge). The OSD process spawns ~0.2–0.6s after recording
    // starts, so a QML-side Date.now() would run late.
    FileView {
        path: root._runtimeDir.length > 0 ? root._runtimeDir + "/voxtype/session_start" : ""
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: {
            const ms = Number((text() || "").trim());
            if (ms > 0) root.watcherStart = ms;
        }
    }

    // voxtype's own start of the take: {"started_at_ms": ..., "mode", "engine", "model"}.
    FileView {
        id: sessionFile
        path: root._runtimeDir.length > 0 ? root._runtimeDir + "/voxtype/recording.json" : ""
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: {
            let o = null;
            try { o = JSON.parse(text() || "null"); } catch (e) { o = null; }
            const ms = o ? Number(o.started_at_ms) : 0;
            if (ms > 0) root.recordingStart = ms;
        }
    }

    Timer {
        interval: 250
        repeat: true
        triggeredOnStart: true
        running: root.listening
        onTriggered: {
            if (root.localStart <= 0) root.localStart = Date.now();
            root.elapsed = Math.floor((Date.now() - root.startedAt) / 1000);
        }
    }

    function _applyState(next) {
        if (next === "" || next === vstate) return;
        const wasActive = _isActive(vstate);
        const newRecording = vstate === "transcribing" && (next === "recording" || next === "streaming");
        vstate = next;
        if (!_isActive(next)) {
            pending = [];
            if (wasActive && islandHidden) {
                _finishExit();
            } else if (wasActive && cmdTake) {
                // A command's words are matched once its key is up: the
                // pill scans until shuush says what was done.
                cmdWaiting = true;
                resultWait.restart();
            } else if (wasActive) {
                exiting = true;
                exitGrace.restart();
            } else if (note === null) {
                _finishExit();
            }
        } else if (!wasActive || newRecording) {
            if (wishStyle === "island") _checkHost();
            _adopt();
            // A card still asking stays (it lives its whole time) and comes
            // back when the take is over; any other ending gives way.
            if (note && !(note.kind === "do-ask" && note.until > Date.now())) { note = null; noteHold.stop(); }
            cmdWaiting = false;
            resultWait.stop();
            micVerdict = null;
            _micAsked = false;
            sessionFile.reload();
            terminalLabel = "";
            shownAccent = _accentFor(next);
            shownLabel = _labelFor(next);
            // Fresh session (possibly cutting a previous exit short): clear
            // leftovers, restart clock, play entrance.
            exitGrace.stop();
            exitSeq.stop();
            confirmed = false;
            deliveredRaw = false;
            wasCancelled = false;
            cancelArmed = false;
            badge.gather = 0; badge.pop = 0; badge.draw = 0;
            exiting = false;
            liveText = "";
            shownText = "";
            wordsWait.stop();
            wordsOk = false;
            _askedField = false;
            finalShown = false;
            _changed = [];
            changedCount = 0;
            _changedAt = 0;
            localStart = Date.now();
            elapsed = 0;
            level = 0;
            ripple = [];
            speechAt = 0;
            signalAt = 0;
            meterState = P.meterStart();
            speaking = false;
            micDead = false;
            tick = 0;
            bars = [];
            glow = 0;
            _tickPrev = ""; tickOldText = ""; tickFreshText = ""; card.peakTickW = 0;
            maskWords = pillStyle === "words" || pillStyle === "ticker";
            sessionSeenAt = Date.now();
            if (_holdForHost()) { if (card.morph < 0.01) card.opacity = 0; entranceHold.restart(); }
            else entrance.restart();
        }
    }

    function _finishExit() {
        exiting = false;
        cmdWaiting = false;
        resultWait.stop();
        cmdTake = false;
        const card = note && note.kind === "do-ask" && note.until > Date.now() + 300 ? note : null;
        note = null;
        noteHold.stop();
        answered = false;
        badge.gather = 0; badge.pop = 0; badge.draw = 0;
        confirmed = false;
        deliveredRaw = false;
        wasCancelled = false;
        liveText = "";
        shownText = "";
        wordsWait.stop();
        wordsOk = false;
        _askedField = false;
        finalShown = false;
        _changed = [];
        changedCount = 0;
        _changedAt = 0;
        _restMeter();
        _tickPrev = ""; tickOldText = ""; tickFreshText = "";
        // A card that a take covered is still asking: it comes back.
        if (card) _showNote(card);
    }
    // The ticker waits a moment for the host to say where the window is, so
    // it opens there instead of opening on the screen and jumping.
    // The pill enters where it will stay: while the host is still finding
    // this take's window or its field (at most entranceHold), it waits, so it
    // never shows at the last take's seat or under the island first and then
    // moves. Only the ticker sits on windows; the other styles never wait. A
    // host that names no seats is waited for only until the pill is on its
    // window, as before.
    function _holdForHost() {
        if (kuuHere) return false;
        if (hostSeen && hostSeat !== "") return pillStyle === "ticker" && P.holdForHost({ seen: hostSeen, seat: hostSeat, wait: hostWait, takeAt: hostTakeAt, start: sessionSeenAt });
        return pillStyle === "ticker" && hostSeen && !onTarget && !seatTop;
    }
    // When this pill saw the take begin (localStart can be moved to the
    // daemon's own stamp later; this one isn't).
    property double sessionSeenAt: 0
    Timer { id: entranceHold; interval: 360; onTriggered: entrance.restart() }
    onOnTargetChanged: if (onTarget && entranceHold.running && !_holdForHost()) { entranceHold.stop(); entrance.restart(); }
    // Masked fades (words, ticker): latched at the start of a take, so the
    // layer never switches while the pill is drawing one.
    property bool maskWords: pillStyle === "words" || pillStyle === "ticker"

    // The output marker and the idle state arrive through separate file
    // watches, in either order; give the marker a moment before deciding.
    Timer {
        id: exitGrace
        interval: 60
        onTriggered: {
            outcomeFile.reload();
            ppResultFile.reload();
            const ppParts = (ppResultFile.text() || "").trim().split(" ");
            if (ppParts.length >= 3) {
                root.ppVia = ppParts[1] || "";
                root.cleanupTake = ppParts[2] || "";
                root.ppNote = P.cleanupNote(ppParts[3]);
            }
            let rec = null, raw = "";
            try { rec = JSON.parse(outcomeFile.text()); raw = root.terminalOutcome(rec); } catch (e) {}
            // An older daemon's "ok" may have been a clipboard fallback: no check for it.
            const kind = raw === "output_complete" ? "" : P.outcome(raw);
            const delivered = kind === "delivered";
            root.deliveredRaw = delivered && root.ppVia === "passthrough" && root.cleanupTake === root.takeId;
            root.wasCancelled = kind === "cancelled";
            // Everything but typed and cancelled is an ending of its own: a
            // mark, the words for it, and what to do (bring it back, Sound).
            if (kind && !delivered && !root.wasCancelled) {
                root._showNote({ kind: kind, at: Number(rec.at_ms) || Date.now(), take: String(rec.take_id || ""), limit: rec.limit_reached === true });
                return;
            }
            root.terminalLabel = raw === "output_complete" ? P.line("delivered") : root.wasCancelled ? P.line("cancelled") : "";
            if (root.terminalLabel) root.shownText = "";
            root.cancelArmed = false;
            root.confirmed = delivered;
            // The marks fade from here, in clear view: while the text was
            // being typed the polishing shimmer still covered them.
            if (delivered && root.changedCount > 0) { root._changedAt = Date.now(); root.nowMs = root._changedAt; }
            if (root.wasCancelled) root.shownText = "";
            // The warning replaces the transcript, so the pill folds to the
            // label while it holds.
            if (root.deliveredRaw) root.shownText = "";
            exitSeq.start();
        }
    }

    // Hold briefly on a confirmation, then leave the way it entered: the
    // contents fade, the pill shrinks back into the dot it grew from, and the
    // dot fades in the last frames. Shorter than the entrance (240 vs 280ms).
    // Reduced motion: fade only.
    SequentialAnimation {
        id: exitSeq
        PauseAnimation { duration: root.note !== null ? 0 : root.deliveredRaw || root.wasCancelled ? root.rawHoldMs : root.confirmed || root.terminalLabel ? root.confirmHoldMs : 0 }
        ScriptAction { script: { root.wFrom = card.width; card.settled = false; } }
        ParallelAnimation {
            NumberAnimation { target: card; property: "morph"; to: root.reducedMotion ? 1.0 : 0.0; duration: root.reducedMotion ? 0 : 240; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeInOut }
            SequentialAnimation {
                PauseAnimation { duration: root.reducedMotion ? 0 : 150 }
                NumberAnimation { target: card; property: "opacity"; to: 0.0; duration: root.reducedMotion ? 150 : 90; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut }
            }
        }
        ScriptAction { script: root._finishExit() }
    }
    onConfirmedChanged: if (confirmed) badge.play()
    onMarkNowChanged: if (markNow !== "" && !confirmed) badge.play()
    // The OSD process is often spawned with daemonState already "recording",
    // so the change handler alone would miss the first session's edge.
    Component.onCompleted: _applyState(daemonState)
    onDaemonStateChanged: {
        // The daemon answering a key the pill already showed: the take is
        // the daemon's now; read what the guess had to leave stale.
        if (guessed && _isActive(daemonState)) {
            guessed = false;
            pressEnd.stop();
            if (_isActive(vstate)) { _adopt(); sessionFile.reload(); targetWindowFile.reload(); }
        }
        _applyState(daemonState);
    }

    // ------------------------------------------------------------------
    // Commands, endings, cards, a key just pressed
    // The Do key's hold is a command take: the daemon's usual states, its
    // words matched at release instead of typed. shuush says how it goes in
    // do.json: "listening" (written before the daemon starts, with the take's
    // id), "hearing" once the key is up, then the result. The take is drawn in
    // the command colour with the words heard; after it the highlight orbits until
    // the result lands, and the result is an ending.
    //
    // An ending (`note`) is anything the pill says once a take is over, and
    // what a tap or a card says with no take at all. It holds the surface up
    // by itself, grows out of the dot if nothing was showing, and otherwise
    // the pill morphs into it: one object, a new state. A card lives its whole
    // time: a take that starts over it covers it, and it comes back after.
    property bool cmdTake: false
    property var doing: null
    property bool cmdWaiting: false
    property var note: null
    property double _lastDoAt: 0
    property string noteApp: ""
    readonly property color cmdColor: _pal("writing", "#A9A4FF")
    readonly property color badColor: _pal("bad", _color("error", "#F2594D"))
    function _tone(t) {
        return t === "done" ? checkColor : t === "warn" ? warnColor : t === "bad" ? badColor
             : t === "writing" ? cmdColor : t === "listening" ? _pal("listening", listenAccent) : fg;
    }
    // Until its result lands, a command keeps its own words ("One moment").
    readonly property bool commanding: cmdTake && (active || cmdWaiting)
    readonly property bool cmdProcessing: commanding && (polishing || cmdWaiting
        || (doing !== null && doing.state === "hearing" && (!takeId || doing.take === takeId)))
    readonly property bool cmdOrb: commanding && !noteOn && !marked && !flat && !cancelArmed && !terminalLabel
        && !(listening && (micDead || tooQuiet))
    readonly property string cmdLine: commanding ? P.line(cmdProcessing ? "do-working" : "do-listening", { heard: hideWords ? "" : liveText,
        steps: doing && doing.steps ? (hideWords ? P.redact({ steps: doing.steps }).steps : doing.steps) : [] }) : ""
    // While a command listens over an agent, the approval "allow" would answer.
    readonly property string cmdAsk: commanding && doing && doing.ask && !hidden ? doing.ask : ""
    readonly property bool noteOn: note !== null && !active
    readonly property var seen: noteOn ? (hidden ? P.redact(note) : note) : null
    readonly property string noteKind: seen ? seen.kind : ""
    readonly property var micSaid: P.mic(micVerdict)
    readonly property string noteLine: !seen ? ""
        : noteKind === "silent" && micSaid ? micSaid.line
        : P.line(noteKind, { app: noteApp, onTarget: onTarget, limit: seen.limit, say: seen.say, options: seen.options })
    readonly property string noteWords: !seen ? "" : noteKind === "silent" && micSaid ? micSaid.detail : P.words(noteKind, seen)
    readonly property color noteColor: _tone(seen ? P.tone(noteKind) : "")
    readonly property bool noteWarns: seen !== null && (P.tone(noteKind) === "warn" || P.tone(noteKind) === "bad")
    readonly property string markNow: seen ? P.mark(noteKind) : ""
    // Bars lie flat for an ending with no mark; they gather into one that has.
    readonly property bool flat: wasCancelled || (noteOn && markNow === "")
    readonly property bool marked: confirmed || (noteOn && markNow !== "")
    // The microphone isn't reaching the take: said while it listens, with Sound.
    readonly property bool micWarn: listening && micDead && micSaid !== null
    readonly property var buttons: micWarn || (noteKind === "silent" && micSaid) ? [{ id: "sound", label: "Open Sound", primary: true }]
        : seen ? P.buttons(noteKind, seen, kuuHere) : P.takeButtons(kuuHere && commanding, listening)
    readonly property string buttonHint: seen ? P.hint(noteKind, seen) : ""
    property bool answered: false
    readonly property string bodyWords: noteOn ? noteWords : cmdAsk
    readonly property bool bodyOn: !hasText && !tickerOn && (bodyWords !== "" || buttons.length > 0)

    FileView {
        path: root._runtimeDir.length > 0 ? root._runtimeDir + "/voxtype/do.json" : ""
        watchChanges: true
        blockLoading: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: root._settleDo(text())
    }
    function _short(name) { return name.length > 24 ? name.substring(0, 23) + "…" : name; }
    function _settleDo(raw) {
        let rec = null;
        try { rec = JSON.parse(raw || "null"); } catch (e) { rec = null; }
        const now = Date.now();
        const wake = P.wakeLive(rec, now);
        if (wake) {
            if (wake.at <= _lastDoAt) return;
            _lastDoAt = wake.at;
            kuuHeld = wake;
            if (kuuHere && !active) _showNote(wake);
            return;
        }
        const l = P.doLive(rec, now);
        if (l) {
            if (l.at < _lastDoAt) return;
            _lastDoAt = l.at;
            doing = l;
            doLiveEnd.interval = P.LIVE_MS[l.state];
            doLiveEnd.restart();
            if (l.cls) destClass = _short(_appName(l.cls));
            // "listening" lands before the daemon's state: the take that
            // starts next is this one. Arriving late, it names the take on screen.
            if (l.state === "listening" && _isActive(vstate) && (takeId ? l.take === takeId : now - l.at < 3000)) cmdTake = true;
            return;
        }
        const e = P.doEnding(rec, now);
        if (!e || e.at <= _lastDoAt) return;
        _lastDoAt = e.at;
        kuuHeld = null;
        doing = null;
        doLiveEnd.stop();
        answered = false;
        _showNote(e);
    }
    Timer { id: doLiveEnd; onTriggered: root.doing = null }
    Timer { id: resultWait; interval: P.RESULT_WAIT_MS; onTriggered: { root.cmdWaiting = false; exitSeq.start(); } }
    Timer { id: noteHold; onTriggered: root._leave() }
    function _showNote(e) {
        if (!e || islandHidden) return;
        const showing = card.opacity > 0.01 && card.morph > 0.5 && !exitSeq.running;
        exitGrace.stop();
        exitSeq.stop();
        resultWait.stop();
        cmdWaiting = false;
        exiting = false;
        confirmed = false;
        deliveredRaw = false;
        wasCancelled = false;
        terminalLabel = "";
        cancelArmed = false;
        shownText = "";
        wordsOk = false;
        noteApp = e.cls ? _short(_appName(e.cls)) : destClass;
        note = e;
        if (e.kind === "silent") _askMic();
        noteHold.interval = e.until > 0 ? Math.max(1000, e.until - Date.now()) : P.hold(e);
        noteHold.restart();
        if (active) return;
        if (!showing) { card.dropOffset = 0; entrance.restart(); }
    }
    function _leave() {
        if (active) { note = null; return; }
        exitSeq.start();
    }

    // Takes started and not ended yet: with queued takes on, one is written
    // while the next is heard ("+1").
    property var pending: []
    readonly property int queued: active && !cmdTake ? P.queued(pending, takeId) : 0
    function _settleQueue(raw) {
        let rec = null;
        try { rec = JSON.parse(raw || "null"); } catch (e) { rec = null; }
        const id = rec && rec.take_id ? String(rec.take_id) : "";
        if (id && pending.indexOf(id) >= 0) pending = pending.filter(x => x !== id);
    }
    function _adopt() {
        takeFile.reload();
        const id = takeFile.text().trim();
        takeId = /^[0-9]+$/.test(id) ? id : "";
        privateTake = false;
        sensitiveFile.reload(); sensitiveFile.text();
        if (checkSensitive && sensitiveField) privateTake = true;
        if (takeId) { privateFile.reload(); privateFile.text(); }
        cmdTake = !!doing && doing.state === "listening" && (takeId ? doing.take === takeId : Date.now() - doing.at < 3000);
        if (takeId && !cmdTake && _isActive(daemonState) && pending.indexOf(takeId) < 0) pending = pending.concat([takeId]);
    }

    // The key, before the daemon: kuwai's binds write "<kind> <n>" to
    // $XDG_RUNTIME_DIR/kuwai/vox-press before any helper starts, so the pill
    // answers F9 in a frame and adopts the take when the daemon says so. A
    // guess the daemon never confirms lapses (PRESS_MS) into what it says.
    property double pressAt: 0
    property bool guessed: false
    FileView {
        path: root._runtimeDir.length > 0 ? root._runtimeDir + "/kuwai/vox-press" : ""
        watchChanges: true
        blockLoading: true
        blockAllReads: true
        printErrors: false
        onFileChanged: { reload(); root._pressed(P.press(text())); }
    }
    Timer { id: pressEnd; interval: P.PRESS_MS; onTriggered: { root.guessed = false; root._applyState(root._isActive(root.daemonState) ? root.daemonState : "idle"); } }
    function _pressed(kind) {
        if (!kind || islandHidden) return;
        const now = Date.now();
        const g = P.guess(kind, vstate, now - pressAt);
        if (kind === "hold" || ((kind === "toggle" || kind === "command") && g === "recording")) pressAt = now;
        if (g === "") return;
        guessed = true;
        pressEnd.restart();
        if (g === "idle") {
            if (commanding) return;
            vstate = "idle";
            exiting = true;
            wasCancelled = true;
            terminalLabel = P.line("cancelled");
            shownText = "";
            cancelArmed = false;
            exitSeq.restart();
            return;
        }
        _applyState(g);
    }

    // The daemon gone mid-take (a crash, a restart) leaves its state file
    // saying "recording": the pill would listen forever. Its pid is checked
    // every 10 s while a take runs, by reading /proc (no process started).
    FileView { id: daemonPid; blockAllReads: true; path: root._runtimeDir.length > 0 ? root._runtimeDir + "/voxtype/pid" : ""; blockLoading: true; printErrors: false }
    FileView { id: daemonComm; blockLoading: true; blockAllReads: true; printErrors: false; onLoadFailed: root._daemonGone() }
    Timer { interval: 10000; repeat: true; running: root.active && !root.guessed; onTriggered: root._checkDaemon() }
    function _checkDaemon() {
        daemonPid.reload();
        const pid = (daemonPid.text() || "").trim();
        if (!/^[0-9]+$/.test(pid)) return;
        const at = "/proc/" + pid + "/comm";
        if (daemonComm.path !== at) daemonComm.path = at;
        else daemonComm.reload();
        daemonComm.text();
    }
    function _daemonGone() {
        if (!active) return;
        vstate = "idle";
        cmdTake = false;
        _showNote({ kind: "stopped", at: Date.now(), take: takeId });
    }

    // Mic health: a take that hears nothing (no signal 2.5 s in, or a silent
    // ending) asks shuush once why, in plain words, and offers Sound. A
    // virtual input with nothing feeding it (an effects chain whose
    // microphone was renamed) is the case that looked like a broken pill.
    property var micVerdict: null
    property bool _micAsked: false
    Process {
        id: micProbe
        command: ["sh", "-c", "exec shuush mic --json"]
        stdout: StdioCollector {
            onStreamFinished: {
                try { root.micVerdict = JSON.parse(text); } catch (e) { root.micVerdict = null; }
            }
        }
    }
    function _askMic() { if (_micAsked || micProbe.running) return; _micAsked = true; micProbe.running = true; }
    onMicDeadChanged: if (micDead && listening) _askMic()
    // The host opens its own Sound panel (it watches this file); without one, shuush picks a mixer.
    FileView { id: hostAsk; path: root._runtimeDir.length > 0 ? root._runtimeDir + "/kuwai/voxtype-pill-ask" : ""; printErrors: false }
    function _run(args) { Quickshell.execDetached(args); }
    function _press(b) {
        if (!b || answered) return;
        if (b.id === "sound") {
            if (hostAlive) hostAsk.setText(JSON.stringify({ open: "sound", at: Date.now() }) + "\n");
            else _run(["sh", "-c", "exec shuush mic --open"]);
            return;
        }
        if (b.id === "wake-cancel") {
            if (note && note.at > 0) _run(["sh", "-c", 'command -v shuush >/dev/null 2>&1 && exec shuush wake --cancel "$1"', "sh", String(note.at)]);
            kuuHeld = null;
            noteHold.stop();
            _leave();
            return;
        }
        if (b.id === "take-cancel") { _run(["sh", "-c", "command -v voxtype >/dev/null 2>&1 && exec voxtype record cancel"]); return; }
        if (b.id === "review") {
            if (hostAlive) hostAsk.setText(JSON.stringify({ open: "review", at: Date.now() }) + "\n");
            return;
        }
        if (b.id === "bring") {
            _run(["sh", "-c", "if command -v shuush >/dev/null 2>&1; then exec shuush recover; fi; exec voxtype record recover"]);
            noteHold.stop();
            _leave();
            return;
        }
        const args = b.id === "leave" ? P.leave(note) : P.answer(note, b.n);
        if (!args.length) return;
        answered = true;
        _run(["sh", "-c", 'command -v shuush >/dev/null 2>&1 && exec shuush do "$@"', "sh"].concat(args));
    }

    // Buttons take the pointer: while they show, the surface's input region
    // is their row and nothing else (it is click-through everywhere else).
    readonly property bool wantsPointer: bodyOn && buttons.length > 0 && card.opacity > 0.5 && visible && kuuFold < 0.5
    property var _maskWas: null
    Region {
        id: buttonsHit
        x: Math.round(card.x + inner.x + body.x + buttonRow.x)
        y: Math.round(card.y + inner.y + body.y + buttonRow.y)
        width: Math.ceil(buttonRow.childrenRect.width)
        height: Math.ceil(buttonRow.childrenRect.height)
    }
    // While a take sits on its window the card itself takes the pointer, so
    // it can be dragged; nowhere else is clickable.
    readonly property bool dragReady: onTarget && active && card.opacity > 0.5 && visible
    Region {
        id: cardHit
        x: Math.round(card.x); y: Math.round(card.y)
        width: Math.ceil(card.width); height: Math.ceil(card.height)
    }
    readonly property var pointerRegion: wantsPointer ? buttonsHit : dragReady || dragging ? cardHit : null
    onPointerRegionChanged: _syncPointer()
    function _syncPointer() {
        const w = root.QsWindow.window;
        if (!w || !("mask" in w)) return;
        const want = pointerRegion;
        if (want && _maskWas === null) { _maskWas = w.mask; w.mask = want; }
        else if (want) w.mask = want;
        else if (_maskWas !== null) { w.mask = _maskWas; _maskWas = null; }
    }
    Component.onDestruction: {
        const w = root.QsWindow.window;
        if (w && _maskWas !== null) w.mask = _maskWas;
        if (_seatWritten !== "" && seatFile.path) Quickshell.execDetached(["rm", "-f", "--", seatFile.path]);
    }

    // ------------------------------------------------------------------
    // Level meter — modelled on ElevenLabs' BarVisualizer
    // (ui.elevenlabs.io/docs/components/bar-visualizer). Bar heights come
    // from a dB-scaled level; when nothing is being said the bars rest as
    // dim dots and a highlight carries the state instead:
    //   connecting  edge pairs step toward the centre, until audio arrives
    //   listening   the centre bar blinks (500ms): mic open, waiting
    //   speaking    every bar lit in the accent, heights ripple outward
    //   thinking    (Polishing) a highlight scans back and forth
    //
    // The bridge's `peak` is linear amplitude. Speech into a desk mic peaks
    // around -30..-12 dBFS (0.03..0.25 linear), so the old `peak * 1.8` kept
    // the bars under their 3px floor and all you saw while talking was the
    // drift wobble. In dB the room (measured -48..-42 dBFS) sits on the
    // floor and normal speech spans the full height.
    readonly property int barCount: 9
    readonly property int centerBar: Math.floor(barCount / 2)
    // Auto-ranging (pill.mjs meterStep): a fixed -48..-14 dBFS window never
    // moved for the real mic chain (EasyEffects -> voxtype), where speech
    // peaks at -60..-46 dBFS and RNNoise sends exact zeros between words. The
    // window follows the session's noise floor and peaks, so room noise stays
    // on the floor while any voice level fills the bars, and silence rests at
    // exactly 0 with nothing redrawn.
    property var meterState: P.meterStart()
    readonly property real speechLevel: 0.3      // of the live window
    // Centre-weighted, indexed by distance from the centre bar.
    readonly property var profile: [1.0, 0.9, 0.78, 0.64, 0.5]
    property real level: 0
    property var ripple: []              // level history at ~30Hz, newest first
    property double speechAt: 0          // last frame with the level over speechLevel
    property double signalAt: 0          // last frame over digital silence
    property bool speaking: false        // VAD with a hold, so it doesn't flap between words
    property bool micDead: false         // nothing but digital silence: muted or wrong source
    property int tick: 0                 // step of the highlight sequence
    // Calm meter (every style but field): each bar follows its share of the
    // ripple through an envelope, quick up and slower down, set on the 30Hz
    // tick with no Behavior on top; the glow behind the bars rides the slow
    // level. Hex's indicator splits it the same way (its glow follows the
    // average power, its bloom the peak). Between words the bars settle into
    // one line that breathes.
    property var bars: []
    property real glow: 0
    // Nothing usable heard three seconds in: signal, but no word and nothing
    // over the speech line. Said in amber, in place of "Listening".
    readonly property bool tooQuiet: calmMeter && listening && feeding && !micDead && !speaking
        && liveText === "" && elapsed >= 3
    readonly property bool feeding: audio !== null && audio.running
    // `exiting`: the exit keeps the scan; without it the idle edge read
    // as "speaking" for a frame and the bars flared to full height. A
    // command being matched after its key came up scans too.
    readonly property string meterMode:
        (polishing || exiting || cmdWaiting) ? "thinking"
      : !feeding  ? "connecting"
      : speaking  ? "speaking"
      :             "listening"

    Connections {
        target: root.audio
        enabled: root.audio !== null && !root.islandHidden
        function onFrameReceived(peak, rms, vad, tsMs) {
            const m = P.meterStep(root.meterState, peak);
            if (m !== root.meterState) {
                root.meterState = m;
                if (m.level !== root.level) root.level = m.level;
            }
            const now = Date.now();
            // Not the bridge's `vad`: it fires at -40 dBFS, right on this
            // room's noise peaks, so keyboard clicks lit the whole meter.
            // The smoothed level crossing ~-38 dBFS ignores single clicks.
            if (root.level > root.speechLevel) root.speechAt = now;
            if (peak > 0.0003) root.signalAt = now;     // -70 dBFS
            root._soundTick(now);
        }
        function onDisconnected() { root._restMeter(); }
    }

    function _restMeter() {
        if (meterState.level !== 0) meterState = Object.assign({}, meterState, { level: 0 });
        level = 0;
    }

    // Shift the level into the ripple (bar d reads 2*d steps back, so a
    // syllable spreads from the centre to the edges in ~260ms) and settle
    // the speech / dead-mic holds.
    Timer {
        interval: 33
        repeat: true
        running: root.listening && !root.islandHidden
        onTriggered: {
            if (!root.cmdOrb) {
                const r = P.meterRipple(root.ripple, root.level, 2 * root.centerBar + 1);
                if (r !== root.ripple) root.ripple = r;
                if (root.calmMeter) {
                    const b = P.meterBars(root.bars, r, root.level, root.profile, root.barCount);
                    if (b !== root.bars) root.bars = b;
                    const g = P.meterGlow(root.glow, root.level);
                    if (g !== root.glow) root.glow = g;
                }
            }
            const now = Date.now();
            root.speaking = now - root.speechAt < 450;
            // Only before the first sound: RNNoise sends exact zeros in every
            // pause, so "no signal for 2s" mid-take was a normal breath.
            root.micDead = root.feeding && root.signalAt === 0 && now - root.startedAt > 2500;
        }
    }

    Timer {
        interval: root.meterMode === "connecting" ? Math.round(2000 / root.barCount)
                : root.meterMode === "thinking"   ? 90
                :                                   500
        repeat: true
        running: (root.active || root.lingering) && !root.islandHidden && !root.reducedMotion && !root.cmdOrb && root.meterMode !== "speaking" && !root.flat
        onTriggered: root.tick++
    }

    function _highlighted(i) {
        if (flat || cmdOrb) return false;
        const n = barCount;
        switch (meterMode) {
        case "speaking":
            return true;
        case "listening":
            return i === centerBar && (reducedMotion || tick % 2 === 0);
        case "connecting": {
            const k = tick % (centerBar + 1);
            return i === k || i === n - 1 - k;
        }
        case "thinking": {
            if (reducedMotion) return true;
            const p = tick % (2 * n - 2);
            return i === (p < n ? p : 2 * n - 2 - p);
        }
        }
        return false;
    }

    function _barHeight(i) {
        const maxH = 16 * ts, minH = 3;
        if (flat || cmdOrb) return minH;
        if (calmMeter && (meterMode === "speaking" || meterMode === "listening")) {
            const b = bars.length === barCount ? bars[i] : 0;
            return Math.max(minH, Math.min(maxH, minH + b * (maxH - minH)));
        }
        if (meterMode === "thinking") return _highlighted(i) && !reducedMotion ? 8 : minH;
        if (meterMode === "connecting") return minH;
        const d = Math.abs(i - centerBar);
        const v = (ripple.length > 2 * d ? ripple[2 * d] : level) * profile[d];
        return Math.max(minH, Math.min(maxH, minH + v * (maxH - minH)));
    }

    // ------------------------------------------------------------------
    // Theme + config helpers
    function _color(role, fallback) {
        return (theme && theme.color) ? theme.color(role, fallback) : fallback;
    }
    function _cfg(key, fallback) {
        return (theme && theme.config && theme.config[key] !== undefined)
            ? theme.config[key] : fallback;
    }

    readonly property color fg: _color("foreground", "#EDEDF2")
    // Success green for the delivered check: soft enough to sit next to
    // white text on the dark pill without reading as an alert.
    readonly property color checkColor: _pal("done", "#86E0B4")
    readonly property color warnColor: _pal("warn", _color("warning", "#F2CC4D"))

    // SF Pro is the Dynamic Island face. Prefer the variable "SF Pro" and
    // pin its optical size to the Text cut: "SF Pro Display" is drawn for
    // 20pt and up and reads loose and thin at 13-14px. Fall back to the
    // static Text cut, then Inter (whose opsz axis takes the same values),
    // then IBM Plex Sans, then whatever fontconfig picks.
    readonly property string uiFont: {
        const have = Qt.fontFamilies();
        const chain = ["SF Pro", "SF Pro Text", "Inter", "IBM Plex Sans"];
        for (let i = 0; i < chain.length; i++)
            if (have.indexOf(chain[i]) >= 0) return chain[i];
        return "";
    }
    // Optical size + weight for the variable faces (ignored by static ones).
    // SF Pro's opsz runs 17 (Text) to 28 (Display); Apple sets it to the
    // point size, so anything this small sits at the Text end.
    function fontAxes(px, weight) { return { "opsz": Math.max(17, Math.min(28, px)), "wght": weight }; }
    // Apple's tracking for SF Pro at these sizes, read from the font's own
    // `trak` table (track 0, 1/2048 em): 13px -12 → -0.08px, 14px -22 → -0.15px.
    readonly property real track13: -0.08
    readonly property real track14: -0.15
    // Listening accent for streaming sessions (the fork's daily mode). Empty =
    // the theme's "streaming" role.
    readonly property string listenAccent: "#FF7A98"
    // Bars keep the session's last color through the exit instead of
    // flipping to the idle fallback while they fade.
    property color shownAccent: accent
    onAccentChanged: if (_isActive(vstate)) shownAccent = accent
    function _accentFor(s) {
        if (cmdTake) return cmdColor;
        return s === "transcribing" ? _pal("writing", _color("transcribing", "#F2CC4D"))
             : s === "streaming"    ? _pal("listening", listenAccent !== "" ? listenAccent : _color("streaming", "#66C7FF"))
             :                        _pal("listening", _color("recording", "#F2594D"));
    }
    readonly property color accent: _accentFor(vstate)

    // Silence is shown by dimming the bars, not by swapping the label — VAD
    // toggles on room noise and a flickering label reads as broken.
    function _labelFor(s) {
        return P.takeLabel(s, onTarget ? "" : destClass, hostAway,
                           handsFreeAt > 0 && handsFreeAt >= startedAt - 100);
    }
    readonly property string label: { hostAway; return _labelFor(vstate); }
    property string shownLabel: label
    onLabelChanged: if (_isActive(vstate)) shownLabel = label

    // ------------------------------------------------------------------
    // Geometry
    // Placement from [osd], all in pixels: `position` picks the anchor
    // (top-/bottom- × left/center/right), `margin_px` is the gap to the
    // anchored screen edge(s) measured from the edge itself, so a top pill
    // must clear Waybar on its own, and offset_x/offset_y nudge the result
    // (+x right, +y down). The card is clamped so no offset pushes it
    // off-screen.
    readonly property string pos: String(_cfg("position", "bottom-center"))
    readonly property bool atTop: pos.indexOf("top") === 0
    function _margin() { return Math.max(0, Number(_cfg("margin_px", 10))); }
    readonly property int maxCardWidth: Math.min(Math.round(440 * ts), root.width - 2 * _margin(), kuuHere && kuuDock.maxW > 0 ? kuuDock.maxW : root.width)
    readonly property int padX: 13
    readonly property int gap: 10

    // Shared optical baseline for the single-line state. Centering each Text
    // by its bounding box put the 12px clock visibly higher than the 13px
    // label (different ascent/descent). Instead both sit on one baseline,
    // placed so the CAP height is centered in the pill: baseline = center +
    // capHeight/2 (SF/Inter cap height ≈ 0.70em of the 13px label).
    readonly property real baselineBelowCenter: 13 * ts * 0.35
    function _onBaseline(t) {
        // verticalCenterOffset that puts Text t's baseline on the shared line
        return baselineBelowCenter - (t.baselineOffset - t.implicitHeight / 2);
    }

    function _offset(key) { return Number(_cfg(key, 0)) || 0; }
    function _onScreen(v, room) { return Math.max(0, Math.min(room, v)); }
    // Every seat comes from pill.mjs's seatSpot, for dictation and commands
    // alike; the screen spot for a pill no host seats.
    function _seatFor(w, h) {
        if (kuuHere) return P.dockSpot(kuuDock, w, h);
        const fx = pos.indexOf("left") >= 0 ? _margin() : pos.indexOf("right") >= 0 ? root.width - w - _margin() : (root.width - w) / 2;
        const fy = atTop ? _margin() : root.height - h - _margin();
        return P.seatSpot({
            card: { w: w, h: h }, screen: { w: root.width, h: root.height },
            top: seatTop, underY: underY,
            target: onTarget ? targetBox : null, field: onField, spot: spot,
            fieldGap: fieldGap, inset: targetInset, reach: seatReach,
            fallback: { x: fx + _offset("offset_x"), y: fy + _offset("offset_y") }
        });
    }
    function _cardX(w) { return dragging ? dragX : _seatFor(w, card.height).x; }
    function _cardY(h) { return dragging ? dragY : _seatFor(card.width, h).y; }
    property bool dragging: false
    property real dragX: 0
    property real dragY: 0

    // ------------------------------------------------------------------
    // Card
    // Raised material, after the agency site's raised buttons (impact-
    // coaching-center app/globals.css "Raised buttons"): a crisp contact
    // shadow right under the edge (their tightest stacked shadow,
    // 0 0.5px 0.5px), the card's own soft shadow for the wider stack, a dark
    // ring drawing the edge, a light lip and glow from the top, and a faint
    // shade inside the bottom.
    // Soft shadow so the pill floats over content. Drawn analytically beside
    // the card: it was the card's own layer + MultiEffect, which re-rendered
    // the whole card offscreen and blurred it on every frame the meter or
    // the words moved (30-60 times a second while dictating).
    RectangularShadow {
        x: card.x
        y: card.y + 3
        width: card.width
        height: card.height
        radius: card.radius
        blur: 18
        color: Qt.alpha("#000000", 0.42)
        opacity: card.opacity
        visible: card.visible && card.opacity > 0
    }
    Rectangle {
        x: card.x
        y: card.y + 1
        width: card.width
        height: card.height
        radius: card.radius
        color: Qt.alpha("#000000", 0.32)
        opacity: card.opacity
        visible: card.visible && card.opacity > 0
    }
    Rectangle {
        id: card

        // Drag the pill mid-take: it stays where you drop it, and every
        // later take in the same app sits there (dropped off the window:
        // the app's own seat again).
        DragHandler {
            id: dragger
            target: null
            enabled: root.dragReady
            property real fromX: 0
            property real fromY: 0
            onActiveChanged: {
                if (active) {
                    fromX = card.x - root.slideX;
                    fromY = card.y - card.dropOffset - root.slideY;
                    root.dragX = fromX; root.dragY = fromY;
                    root.dragging = true;
                } else {
                    root._keepSpot(root.dragX, root.dragY);
                    root.dragging = false;
                }
            }
            onTranslationChanged: if (active) {
                root.dragX = Math.max(0, Math.min(root.width - card.width, fromX + translation.x));
                root.dragY = Math.max(0, Math.min(root.height - card.height, fromY + translation.y));
            }
        }
        readonly property real meterW: meter.width
        // Fixed slot for the clock, sized from the widest possible string.
        // Using clock.implicitWidth made the pill 1px wider/narrower as the
        // digits changed (tnum isn't honoured by this font/renderer), which
        // re-centred the pill and replayed the width morph every second.
        // Held for as long as a transcript is on screen, not just while the
        // clock shows: releasing it at stop widened the wrap area, so words
        // jumped back up a line the moment recording ended.
        readonly property real trailW: (clock.wanted || root.hasText || root.tickerOn) ? clock.width + root.gap + 4 + (queueTag.visible ? queueTag.width + 6 : 0) : 0
        readonly property real textMaxW: root.maxCardWidth - 2 * root.padX - meterW - root.gap - trailW

        // Targets come from the text's final layout; the ease-out animates the
        // card toward them, and the clipped content viewport follows the
        // card's *animated* size, so new words are revealed by the growing
        // edge instead of spilling past it.
        readonly property real chrome: 2 * root.padX + meterW + root.gap + trailW
        // Natural (unwrapped) width from metrics, not transcript.implicitWidth:
        // the transcript narrows its own lines to make room for the leading
        // "…", which would feed back into its implicit width (binding loop).
        // (+slack: advanceWidth omits letter-spacing, and a pixel short wraps
        // the last word of a one-line caption.)
        // (The new styles leave a negative spacing alone: advanceWidth has it
        // already, and taking it off again wrapped the last word of a line.)
        readonly property real spacingW: transcript.font.letterSpacing * root.transcriptShown.length
        readonly property real naturalW: Math.ceil(naturalText.advanceWidth + (root.calmMeter ? Math.max(0, spacingW) : spacingW)) + 2
        readonly property real textW: Math.min(naturalW, textMaxW)
        TextMetrics { id: naturalText; font: transcript.font; text: root.soundsOn ? root._chipsPlain(root.transcriptShown) + (root.likelySound ? " ▁▁▁▁" : "") : root.transcriptShown }
        // Sized from the lines' real geometry (pitch, textH), not contentHeight:
        // once a lineLaidOut handler is connected, Qt reports contentHeight
        // without the proportional line spacing, so the pill came out ~3px short
        // and the last line sat low and was clipped.
        readonly property real lineH: transcript.pitch
        readonly property real viewH: Math.min(transcript.textH, 2 * lineH)
        // Width hugs the words but moves in a few tiers, not per word: it
        // steps up through 22/42/62/82/100% of the text area, so a short
        // "Hello." gets a small pill and a long dictation resizes about four
        // times in all (each one 250ms, edges anchored in between) instead
        // of twitching on every chunk. It only ever grows (peakTextW), so a
        // revised, shorter transcript can't make the pill breathe. Reset
        // with the session (hasText -> false). (Was a flat 60% minimum: no
        // twitching, but short phrases sat in a mostly empty pill.)
        property real peakTextW: 0
        onTextWChanged: if (root.hasText && textW > peakTextW) peakTextW = textW
        readonly property var widthTiers: [0.22, 0.42, 0.62, 0.82, 1.0]
        function _tier(w) {
            for (let i = 0; i < widthTiers.length; i++)
                if (w <= widthTiers[i] * textMaxW) return Math.ceil(widthTiers[i] * textMaxW);
            return textMaxW;
        }
        readonly property real holdTextW: _tier(Math.max(textW, peakTextW))
        // The ticker's room: about five words, growing to it, never back.
        readonly property real tickMaxW: Math.round((root.seatTop ? 300 : 180) * root.ts)
        readonly property real tickW: Math.min(tickMaxW, Math.ceil(tickText.advanceWidth) + 2)
        TextMetrics { id: tickText; font: transcript.font; text: root.soundsOn ? root._chipsPlain((root.tickOldText + " " + root.tickFreshText).trim()) : (root.tickOldText + " " + root.tickFreshText).trim() }
        property real peakTickW: 0
        onTickWChanged: if (root.tickerOn && tickW > peakTickW) peakTickW = tickW
        readonly property real fullW: Math.min(root.maxCardWidth,
                        chrome + (root.hasText ? holdTextW : root.tickerOn ? Math.max(tickW, peakTickW)
                                : Math.max(status.implicitWidth, root.bodyOn ? body.naturalW : 0)))
        // One line of the pill: what an ending's words and buttons sit under.
        readonly property real rowH: root.pillStyle === "ticker" && !root.hasText ? tickH
                                   : Math.max(Math.round(34 * root.ts), status.implicitHeight + 18)
        readonly property real bodyH: root.bodyOn ? body.implicitHeight - Math.round(4 * root.ts) + Math.round(7 * root.ts) : 0
        readonly property real fullH: root.bodyOn ? rowH + bodyH
                                    : root.pillStyle === "ticker" && !root.hasText ? tickH
                                    : Math.max(Math.round(34 * root.ts), (root.hasText ? viewH : status.implicitHeight) + 18)
        // The first line stays where it was while the body opens under it.
        readonly property real lift: root.bodyOn ? Math.max(0, (inner.height - rowH) / 2) : 0
        // The ticker is one line and its padding at any text size, so at 2x it
        // still fits under a window without reaching its last row.
        FontMetrics { id: tickLine; font: transcript.font }
        FontMetrics { id: statusLine; font: status.font }
        readonly property real tickH: Math.ceil(Math.max(tickLine.height, statusLine.height, 16 * root.ts)) + 2 * Math.round(6 * root.ts)
        // Open/close morph, Dynamic Island style: 0 is a 12px dot at the
        // pill's centre, 1 the full pill. The contents only fade in over the
        // last 40% so they never ride on a half-grown pill (and the clip below
        // hides whatever does not fit yet).
        property real morph: 0
        readonly property real dot: 12
        readonly property real reveal: Math.max(0, Math.min(1, (morph - 0.6) / 0.4))
        width: settled ? (root.reducedMotion ? fullW : root.wNow) : dot + (root.wFrom - dot) * morph
        height: dot + (fullH - dot) * morph
        radius: Math.min(height / 2, 18 * root.ts)
        clip: true
        // Whole pixels: fractional centring made edges shimmer between frames.
        x: Math.round(root._cardX(width) + root.slideX)
        y: Math.round(root._cardY(height) + dropOffset + root.slideY)
        property real dropOffset: 0

        // Glass: a dark tint over the compositor's blur. 0.58 stays above
        // the blur rule's ignore_alpha (0.5), so the whole pill is blurred.
        color: Qt.alpha(root._color("background", "#111114"), root.reducedTransparency || root.hostContrast ? 0.95 : 0.58)
        border.width: 1
        // Briefly tinted by the delivered badge (flash 0..1), else a hairline.
        property real flash: 0
        // The ring is darker than the fill and draws the edge on light
        // backgrounds; the inner hairline below keeps it on dark ones.
        border.color: Qt.tint(Qt.alpha("#000000", 0.55), Qt.alpha(badge.tone, 0.5 * flash))

        // Morph only after the entrance: animating from the initial 0 width
        // showed bare text with no pill behind it for the first frames.
        property bool settled: false
        // Width moves on a spring (root.wNow), never by a jump: the host's
        // glide, so a new word, a new state or an ending widens or narrows the
        // pill about its anchor and a retarget mid-flight keeps its velocity.
        Behavior on height { enabled: card.settled && !root.reducedMotion; NumberAnimation { duration: 220; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut } }

        // Entrance: grows out of a dot (never from nothing: the dot is
        // visible from the first frame), 280ms strong ease-out, no overshoot,
        // since it's hotkey-triggered tens of times a day. No `from`, so a
        // session that starts mid-exit grows from wherever the shrink was.
        ParallelAnimation {
            id: entrance
            onStarted: { card.settled = false; if (card.morph < 0.01) root.wFrom = card.fullW; }
            onFinished: { root.wNow = card.width; root.wVel = 0; card.settled = true; }
            NumberAnimation { target: card; property: "morph";   to: 1.0; duration: root.reducedMotion ? 0 : 280; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut }
            NumberAnimation { target: card; property: "opacity"; to: 1.0; duration: 100; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut }
        }

        // Light on the glass: a sheen falling from the top edge, brightest in
        // its first pixel so the top of the rim reads lit and the bottom
        // stays dark, as if lit from above. Under the contents, inside the
        // rim (inset 1px).
        Rectangle {
            anchors.fill: parent
            anchors.margins: 1
            radius: Math.max(0, card.radius - 1)
            visible: !root.reducedTransparency
            // lip (first pixel), glow falling from the top, clear middle,
            // shade inside the bottom edge
            gradient: Gradient {
                GradientStop { position: 0.0;  color: Qt.alpha("#ffffff", 0.20) }
                GradientStop { position: 0.04; color: Qt.alpha("#ffffff", 0.10) }
                GradientStop { position: 0.4;  color: Qt.alpha("#ffffff", 0.03) }
                GradientStop { position: 0.7;  color: Qt.alpha("#ffffff", 0.0) }
                GradientStop { position: 1.0;  color: Qt.alpha("#000000", 0.12) }
            }
        }
        // Inner hairline: the light half of the edge, inside the dark ring.
        Rectangle {
            anchors.fill: parent
            anchors.margins: 1
            radius: Math.max(0, card.radius - 1)
            color: "transparent"
            border.width: 1
            border.color: Qt.alpha("#ffffff", root.hostContrast ? 0.16 : 0.07)
        }

        // Everything inside the pill fades with the open/close morph. While
        // the pill opens or closes the contents keep their full-size layout,
        // centred, and the pill's clip reveals them (squeezing them with the
        // width ran the label into the clock). Once settled they follow the
        // pill's animated size, so streaming growth still reveals new words
        // at the moving edge.
        Item {
        id: inner
        anchors.centerIn: parent
        width: card.settled ? card.width : card.fullW
        height: card.settled ? card.height : card.fullH
        opacity: root.reducedMotion ? 1 : card.reveal

        // -- meter ------------------------------------------------------
        Row {
            id: meter
            visible: !root.cmdOrb
            anchors.left: parent.left
            anchors.leftMargin: root.padX
            anchors.verticalCenter: parent.verticalCenter
            anchors.verticalCenterOffset: -card.lift
            spacing: 2.5
            // An ending with a mark: the bars converge into the badge (see
            // badge.gather), fading only as they arrive at the centre.
            opacity: root.marked ? Math.max(0, Math.min(1, (1 - badge.gather) / 0.35)) : 1.0

            Repeater {
                model: root.barCount
                delegate: Rectangle {
                    required property int index
                    width: 3
                    height: root.marked ? root._barHeight(index) + (3 - root._barHeight(index)) * badge.gather
                                        : root._barHeight(index)
                    // Slide toward the centre bar (one bar pitch = 3 + 2.5).
                    transform: Translate { x: root.marked ? (root.centerBar - index) * 5.5 * badge.gather : 0 }
                    radius: 1.5
                    anchors.verticalCenter: parent.verticalCenter
                    // Unlit bars are neutral, so "speaking" (all lit) reads
                    // clearly against the single blinking bar of "listening".
                    // The 160ms colour fade gives the thinking scan a short tail.
                    color: root.marked ? badge.tone
                         : root._highlighted(index) ? root.shownAccent : Qt.alpha(root.fg, 0.22)
                    opacity: calmLine.on ? 0 : 1
                    Behavior on opacity { NumberAnimation { duration: 160; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut } }
                    Behavior on height { enabled: !root.marked && !(root.calmMeter && root.listening); NumberAnimation { duration: 90; easing.type: Easing.OutCubic } }
                    Behavior on color  { ColorAnimation  { duration: 160; easing.type: Easing.InOutQuad } }
                }
            }
        }

        Rectangle {
            id: orb
            anchors.centerIn: meter
            visible: root.cmdOrb && card.opacity > 0 && inner.opacity > 0
            readonly property bool moving: visible && !root.reducedMotion
            readonly property real voice: moving && !root.cmdProcessing && root.feeding ? root.level : 0
            width: Math.round(22 * root.ts)
            height: width
            radius: width / 2
            color: Qt.alpha(root.cmdColor, root.reducedTransparency ? 0.48 : 0.18)
            border.color: Qt.alpha(root.cmdColor, root.hostContrast ? 1 : 0.65)
            Rectangle {
                anchors.centerIn: parent
                width: parent.width * 0.72
                height: width
                radius: width / 2
                scale: 0.58 + 0.42 * orb.voice
                color: Qt.lighter(root.cmdColor, 1.25)
                border.color: root.cmdColor
            }
            Item {
                id: orbit
                anchors.fill: parent
                visible: root.cmdProcessing
                NumberAnimation on rotation {
                    running: orbit.visible && orb.moving
                    from: 0; to: 360
                    duration: 1200
                    loops: Animation.Infinite
                }
                Rectangle {
                    anchors.horizontalCenter: parent.horizontalCenter
                    y: -height / 2
                    width: Math.round(4 * root.ts)
                    height: width
                    radius: width / 2
                    color: Qt.lighter(root.cmdColor, 1.4)
                }
            }
        }

        // Voice glow (calm meter): a soft light behind the bars that rides the
        // slow level, so loud speech reads at a glance even in the eye's corner.
        RectangularShadow {
            anchors.centerIn: meter
            width: meter.width
            height: 8 * root.ts
            radius: height / 2
            blur: 10
            color: root.shownAccent
            opacity: !root.cmdOrb && root.calmMeter && root.meterMode === "speaking" && !root.marked ? Math.min(0.35, 0.4 * root.glow) : 0
            visible: opacity > 0.01
        }
        // Between words (calm meter) the bars lie down into one line that
        // breathes, 3.6s a cycle and barely: open and calm, not a blinking bar. A mic that
        // sends nothing gets a still amber line. Reduced motion: still.
        Rectangle {
            id: calmLine
            readonly property bool on: !root.cmdOrb && root.calmMeter && root.listening && root.meterMode === "listening" && !root.wasCancelled
            property real breath: 0.5
            SequentialAnimation on breath {
                running: root.visible && calmLine.on && !root.micDead && !root.reducedMotion
                loops: Animation.Infinite
                NumberAnimation { to: 1; duration: 1800; easing.type: Easing.InOutSine }
                NumberAnimation { to: 0; duration: 1800; easing.type: Easing.InOutSine }
            }
            property real shown: on ? 1 : 0
            Behavior on shown { NumberAnimation { duration: 160; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut } }
            readonly property real b: root.micDead || root.reducedMotion ? 0.5 : breath
            anchors.verticalCenter: meter.verticalCenter
            anchors.horizontalCenter: meter.horizontalCenter
            width: meter.width * (0.7 + 0.3 * b)
            height: 2
            radius: 1
            color: root.micDead ? root.warnColor : root.tooQuiet ? root.warnColor : root.fg
            opacity: shown * (root.micDead ? 0.6 : 0.3 + 0.2 * b)
            visible: !root.cmdOrb && opacity > 0.01
        }

        // -- delivered badge ------------------------------------------
        // Plays once per dictation (tens a day) as feedback that the text
        // landed, so it stays fast and quiet: done in ~320ms, then held.
        //  - Gather (continuity): the meter becomes the badge. The bars
        //    slide into the centre, flatten to dots and take the badge's
        //    tone (130ms, strong ease-in-out: on-screen movement), fading
        //    only as they converge, so one object changes meaning instead
        //    of one fading out while another pops in.
        //  - Pop in: from that point a tinted disc scales 0.6 -> 1 with a
        //    small overshoot (OutBack 1.2, ~3% past) over 200ms.
        //  - Line drawing: the tick is one continuous stroke drawn by
        //    arc length, so the pen slows into the corner and through the
        //    short leg, then sweeps the long leg and eases onto the tip
        //    (strong ease-in-out over 220ms, starting 50ms in, once the
        //    disc is mostly there). Round caps and joins: a pen, not a wipe.
        //  - The pill's edge takes the same tone for a moment.
        // No halo ring: at this frequency it was decoration.
        // Amber instead of green when the text went in uncleaned.
        // Every other ending with a mark plays the same way in its own tone
        // and mark (pill.mjs: send, back, lock, question, bang). One ending
        // following another while the badge is up only redraws the mark,
        // in the new tone: the bars don't come back to gather again.
        // Reduced motion: disc and tick appear in place, no scale or draw.
        Item {
            id: badge
            // Grows with the text (2x text, a 36 px badge): the mark is read with the words.
            width: Math.round(18 * root.ts)
            height: width
            anchors.centerIn: meter
            visible: root.marked
            readonly property color tone: root.confirmed ? (root.deliveredRaw ? root.warnColor : root.checkColor) : root.noteColor
            readonly property string shape: root.confirmed ? "check" : root.markNow
            onShapeChanged: check.requestPaint()
            onToneChanged: check.requestPaint()
            property real gather: 0
            property real pop: 0
            property real draw: 0
            function play() {
                badgeIn.stop();
                redraw.stop();
                if (root.reducedMotion) { gather = 1; pop = 1; draw = 1; return; }
                if (gather >= 1 && pop >= 1) { draw = 0; redraw.start(); return; }
                gather = 0; pop = 0; draw = 0;
                badgeIn.start();
            }
            NumberAnimation { id: redraw; target: badge; property: "draw"; to: 1; duration: 220; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeInOut }
            Rectangle {
                anchors.centerIn: parent
                width: parent.width; height: width; radius: width / 2
                color: Qt.alpha(badge.tone, 0.2)
                scale: 0.6 + 0.4 * badge.pop
                opacity: Math.min(1, badge.pop * 2.5)
            }
            Canvas {
                id: check
                anchors.fill: parent
                property real progress: badge.draw
                visible: progress > 0
                onProgressChanged: requestPaint()
                onWidthChanged: requestPaint()
                // Each mark is strokes in the 18 px badge, drawn in order by
                // arc length; a dot is a stroke a fraction of a pixel long.
                // check: short leg down-right, corner, long leg up-right.
                readonly property var strokes: ({
                    check: [[[5.3, 9.3], [8.0, 12.0], [13.0, 6.3]]],
                    bang: [[[9, 4.6], [9, 10.3]], [[9, 13.2], [9, 13.35]]],
                    question: [[[6.4, 7.0], [6.9, 5.5], [8.0, 4.7], [9.5, 4.6], [10.9, 5.3], [11.5, 6.6], [11.1, 8.0], [9.9, 8.9], [9.1, 9.9], [9.0, 10.7]], [[9, 13.2], [9, 13.35]]],
                    send: [[[12.8, 5.0], [12.8, 10.6], [5.4, 10.6]], [[7.8, 8.2], [5.4, 10.6], [7.8, 13.0]]],
                    back: [[[12.6, 13.0], [12.6, 9.6], [12.0, 8.0], [10.6, 7.0], [9.0, 6.8], [5.6, 6.8]], [[7.8, 4.6], [5.6, 6.8], [7.8, 9.0]]],
                    lock: [[[6.0, 9.0], [12.0, 9.0], [12.0, 13.6], [6.0, 13.6], [6.0, 9.0]], [[7.3, 9.0], [7.3, 7.2], [7.8, 5.9], [9.0, 5.3], [10.2, 5.9], [10.7, 7.2], [10.7, 9.0]]]
                })
                onPaint: {
                    const ctx = getContext("2d");
                    ctx.reset();
                    ctx.scale(width / 18, height / 18);
                    const lines = strokes[badge.shape] || strokes.check;
                    const len = (a, b) => Math.hypot(b[0] - a[0], b[1] - a[1]);
                    let total = 0;
                    for (const pts of lines) for (let i = 0; i + 1 < pts.length; i++) total += len(pts[i], pts[i + 1]);
                    let left = total * progress;
                    ctx.lineWidth = 2.0;
                    ctx.lineCap = "round";
                    ctx.lineJoin = "round";
                    ctx.strokeStyle = badge.tone;
                    for (const pts of lines) {
                        if (left <= 0) break;
                        ctx.beginPath();
                        ctx.moveTo(pts[0][0], pts[0][1]);
                        for (let i = 0; i + 1 < pts.length && left > 0; i++) {
                            const seg = len(pts[i], pts[i + 1]);
                            const t = Math.min(1, left / seg);
                            ctx.lineTo(pts[i][0] + (pts[i + 1][0] - pts[i][0]) * t,
                                       pts[i][1] + (pts[i + 1][1] - pts[i][1]) * t);
                            left -= seg;
                        }
                        ctx.stroke();
                    }
                }
            }
            ParallelAnimation {
                id: badgeIn
                NumberAnimation { target: badge; property: "gather"; to: 1; duration: 130; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeInOut }
                SequentialAnimation {
                    PauseAnimation { duration: 90 }
                    NumberAnimation { target: badge; property: "pop"; to: 1; duration: 200; easing.type: Easing.OutBack; easing.overshoot: 1.2 }
                }
                SequentialAnimation {
                    PauseAnimation { duration: 130 }
                    NumberAnimation { target: badge; property: "draw"; to: 1; duration: 220; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeInOut }
                }
                SequentialAnimation {
                    NumberAnimation { target: card; property: "flash"; to: 1; duration: 80; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut }
                    NumberAnimation { target: card; property: "flash"; to: 0; duration: 320; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut }
                }
            }
        }

        // -- label or transcript ---------------------------------------
        Item {
            id: content
            anchors.left: meter.right
            anchors.leftMargin: root.gap
            anchors.verticalCenter: parent.verticalCenter
            anchors.verticalCenterOffset: root.hasText ? 0 : root._onBaseline(status) - card.lift
            // A viewport onto the transcript, sized from the card's animated
            // geometry. Clipping here works because it happens inside the
            // card's layer, before the shadow effect composites it.
            width: Math.max(0, inner.width - card.chrome)
            height: root.hasText ? Math.max(0, inner.height - 18) : status.implicitHeight
            clip: root.hasText
            // Expose the top visible line's real baseline so the clock can
            // anchor to it (Qt's own metrics; the hand-computed offset left the
            // 12px clock 1.5px above the 13px label — measured at 4x zoom).
            // Scroll position is left out on purpose: the clock stays on the
            // top line's baseline while the lines glide past.
            baselineOffset: root.hasText ? transcript.baselineOffset - transcript.lead
                                         : status.y + status.baselineOffset
            // A label wider than the room the spring has given it so far is
            // faded at the right edge, not cut.
            readonly property bool edgeFaded: card.settled && !root.hasText && status.opacity > 0.01 && status.width > width + 0.5
            layer.enabled: edgeFaded
            layer.effect: MultiEffect { maskEnabled: true; maskSource: edgeFade; maskThresholdMin: 0.5; maskSpreadAtMin: 1.0 }

            Text {
                id: status
                // Crossfade with the transcript (was a hard swap). Centered in
                // content so it doesn't ride up when content grows to 2 lines.
                anchors.verticalCenter: parent.verticalCenter
                visible: opacity > 0
                Behavior on opacity { NumberAnimation { duration: 120; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut } }
                // A muted mic or wrong source sends pure digital silence; say
                // so instead of "Listening" to nothing for the whole take.
                readonly property bool warn: root.noteOn ? root.noteWarns
                    : (root.micDead && root.listening) || root.deliveredRaw || (root.tooQuiet && !root.wasCancelled && !root.cancelArmed)
                // A long question or name ends in "…" inside the pill.
                width: Math.min(implicitWidth, Math.max(0, card.textMaxW))
                elide: Text.ElideRight
                text: root.noteOn ? root.noteLine
                    : root.terminalLabel ? root.terminalLabel
                    : root.cancelArmed ? "Esc again to cancel"
                    : root.micWarn ? root.micSaid.line
                    : root.micDead && root.listening ? "No mic input"
                    : root.commanding && !root.tooQuiet ? root.cmdLine
                    : root.privateShown ? "Private"
                    : root.deliveredRaw ? P.line("raw", { note: root.takeNote })
                    : root.tooQuiet ? "Too quiet · speak up"
                    : root.confirmed && root.calmMeter ? P.line("delivered", { app: root.destClass, onTarget: root.onTarget, note: root.takeNote, by: root.takeBy,
                                                                           sounds: root.soundRec ? root.soundRec.count : 0, attached: !!root.soundRec && root.soundRec.attached })
                    : root.shownLabel
                textFormat: Text.PlainText
                font.family: root.uiFont
                font.pixelSize: Math.round(13 * root.ts)
                font.weight: Font.Medium
                font.variableAxes: root.fontAxes(13 * root.ts, 510)
                font.letterSpacing: root.track13
                renderType: Text.NativeRendering
                color: !warn ? root.fg : root.noteOn ? root.noteColor : root.warnColor
                // The hint shows over a transcript too (it hides for 600ms).
                // An ending that only reports (nothing heard) reads quieter.
                opacity: root.cancelArmed ? 0.78 : root.hasText || root.tickerOn ? 0
                       : root.wasCancelled ? 0.55 : root.noteOn && root.flat && !warn ? 0.62 : root.hostContrast ? 1 : 0.78
            }

            Item {
                id: ticker
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.baseline: status.baseline
                baselineOffset: tickOld.baselineOffset
                height: tickOld.implicitHeight
                visible: opacity > 0
                opacity: root.tickerOn ? (root.polishing && !shimmer.on ? 0.72 : 1.0) : 0
                Behavior on opacity { NumberAnimation { duration: 140; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut } }
                clip: true
                layer.enabled: root.maskWords
                layer.effect: MultiEffect { maskEnabled: true; maskSource: tickFade; maskThresholdMin: 0.5; maskSpreadAtMin: 1.0 }
                property real rise: 1
                property real shift: 0
                function arrive() {
                    arriveAnim.stop();
                    rise = 0;
                    shift = root.reducedMotion ? 0 : tickFresh.implicitWidth + tickRow.spacing;
                    arriveAnim.restart();
                }
                function still() { arriveAnim.stop(); shift = 0; rise = 1; }
                ParallelAnimation {
                    id: arriveAnim
                    NumberAnimation { target: ticker; property: "shift"; to: 0; duration: 220; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut }
                    NumberAnimation { target: ticker; property: "rise"; to: 1; duration: 180; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut }
                }
                TextMetrics { id: tickSpace; font: transcript.font; text: " " }
                Row {
                    id: tickRow
                    anchors.right: parent.right
                    spacing: tickSpace.advanceWidth
                    transform: Translate { x: ticker.shift }
                    Text {
                        id: tickOld
                        visible: root.tickOldText !== ""
                        // Escaped words with their chips, when sound clips are on.
                        text: root.soundsOn ? root._chipsMarkup(root.tickOldText) : root.tickOldText
                        textFormat: root.soundsOn ? Text.StyledText : Text.PlainText
                        font: transcript.font
                        renderType: Text.NativeRendering
                        color: root.fg
                    }
                    Text {
                        id: tickFresh
                        visible: root.tickFreshText !== ""
                        text: root.soundsOn ? root._chipsMarkup(root.tickFreshText) : root.tickFreshText
                        textFormat: root.soundsOn ? Text.StyledText : Text.PlainText
                        font: transcript.font
                        renderType: Text.NativeRendering
                        color: root.fg
                        opacity: ticker.rise
                        transform: Translate { y: root.reducedMotion ? 0 : (1 - ticker.rise) * 4 * root.ts }
                    }
                }
            }
            Item {
                id: edgeFade
                anchors.fill: parent
                layer.enabled: content.edgeFaded
                visible: false
                Rectangle {
                    anchors.fill: parent
                    gradient: Gradient {
                        orientation: Gradient.Horizontal
                        GradientStop { position: 0.0; color: "#ffffffff" }
                        GradientStop { position: Math.max(0.5, 1 - 16 * root.ts / Math.max(1, edgeFade.width)); color: "#ffffffff" }
                        GradientStop { position: 1.0; color: "#00ffffff" }
                    }
                }
            }
            // The oldest words leave through the left edge: transparent at the
            // edge, whole by a fifth of the way in.
            Item {
                id: tickFade
                anchors.fill: ticker
                layer.enabled: true
                visible: false
                Rectangle {
                    anchors.fill: parent
                    gradient: Gradient {
                        orientation: Gradient.Horizontal
                        GradientStop { position: 0.0; color: tickRow.width > ticker.width + 1 ? "#00ffffff" : "#ffffffff" }
                        GradientStop { position: Math.min(0.5, 28 * root.ts / Math.max(1, tickFade.width)); color: "#ffffffff" }
                        GradientStop { position: 1.0; color: "#ffffffff" }
                    }
                }
            }

            // Words and ticker styles: the line leaving the top fades out through
            // a mask instead of a leading ellipsis (the words keep their places).
            Item {
            id: wordsView
            anchors.fill: parent
            layer.enabled: root.maskWords
            layer.effect: MultiEffect { maskEnabled: true; maskSource: wordsFade; maskThresholdMin: 0.5; maskSpreadAtMin: 1.0 }
            Text {
                id: transcript
                visible: !root.hideWords && opacity > 0
                // -- leading ellipsis, part of the line --------------------
                // When the dictation runs past the two visible lines, the top
                // line starts mid-sentence. That line is indented by the width
                // of "…" and the dots are drawn in the indent, so they read as
                // the first characters of the sentence, like "…component,
                // import this…". Indenting never re-wraps (only x moves), and
                // once the text wraps every line is laid out `ell` narrower, so
                // the indented line still fits the pill. When a new line begins
                // the indent hands over to the line sliding into the top slot:
                // the old dots ease out as it leaves, the new ones ease in as
                // it arrives, so nothing pops.
                readonly property real ell: Math.ceil(ellipsisSlot.advanceWidth) + 2
                // True while the text is wider than one line. A pure function of
                // the natural width, so it can't stick across sessions or flap.
                readonly property bool reserve: !root.maskWords && card.naturalW > card.textMaxW
                onReserveChanged: forceLayout()
                // Line geometry as laid out: every line is `pitch` tall, and
                // the first starts `lead` below the top (proportional spacing
                // adds its leading above the glyphs).
                property real pitch: 0
                property real lead: 0
                readonly property real textH: lineCount * pitch
                property int indentLine: -1          // line index at the top of the viewport
                property real indent: 0
                property real indentY: 0
                property int prevLine: -1            // line handing its dots back
                property real prevIndent: 0
                property real prevY: 0

                function resetOverflow() {
                    indentIn.stop(); indentOut.stop();
                    indentLine = -1; indent = 0; indentY = 0;
                    prevLine = -1; prevIndent = 0; prevY = 0;
                }
                function _retarget() {
                    const want = !root.maskWords && lineCount > 2 ? lineCount - 2 : -1;
                    if (want === indentLine) return;
                    indentOut.stop(); indentIn.stop();
                    prevLine = indentLine; prevIndent = indent; prevY = indentY;
                    indentLine = want;
                    indent = 0;
                    if (prevLine >= 0) { indentOut.from = prevIndent; indentOut.restart(); } else { prevIndent = 0; }
                    if (want >= 0) {
                        if (root.reducedMotion) indent = ell; else indentIn.restart();
                    }
                    forceLayout();
                }
                onLineCountChanged: {
                    _retarget();
                }
                onIndentChanged: forceLayout()
                onPrevIndentChanged: forceLayout()
                onLineLaidOut: line => {
                    if (line.number === 0) {
                        if (pitch !== line.height) pitch = line.height;
                        if (lead !== line.y) lead = line.y;
                    }
                    if (reserve) line.width = width - ell;
                    if (line.number === indentLine) { line.x = indent; indentY = line.y; }
                    else if (line.number === prevLine) { line.x = prevIndent; prevY = line.y; }
                }
                NumberAnimation { id: indentIn; target: transcript; property: "indent"; from: 0; to: transcript.ell; duration: 240; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut }
                NumberAnimation { id: indentOut; target: transcript; property: "prevIndent"; to: 0; duration: 240; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut }
                TextMetrics { id: ellipsisSlot; font: transcript.font; text: "\u2026" }
                Text {
                    x: 0
                    y: transcript.indentY
                    visible: opacity > 0
                    opacity: transcript.ell > 0 ? 0.62 * transcript.indent / transcript.ell : 0
                    text: "\u2026"; font: transcript.font; lineHeight: transcript.lineHeight
                    renderType: Text.NativeRendering; color: root.fg
                }
                Text {
                    x: 0
                    y: transcript.prevY
                    visible: opacity > 0
                    opacity: transcript.ell > 0 ? 0.62 * transcript.prevIndent / transcript.ell : 0
                    text: "\u2026"; font: transcript.font; lineHeight: transcript.lineHeight
                    renderType: Text.NativeRendering; color: root.fg
                }
                // The final width, not the animating viewport's: wrapping to a
                // width that changes every frame would reflow mid-glide.
                width: card.textW
                text: root.transcriptMarkup
                textFormat: Text.StyledText
                wrapMode: Text.WordWrap
                lineHeight: 1.16
                font.family: root.uiFont
                font.pixelSize: Math.round(14 * root.ts)
                font.variableAxes: root.fontAxes(14 * root.ts, 400)
                font.letterSpacing: root.track14
                renderType: Text.NativeRendering
                color: root.fg
                opacity: !root.hasText || root.cancelArmed ? 0 : (root.polishing && !shimmer.on ? 0.72 : 1.0)
                // The viewport clips the text to the opening pill, so it can
                // fade in with the morph instead of waiting for it.
                Behavior on opacity { NumberAnimation { duration: 140; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut } }

                // Caption scroll: lines keep their place and the block glides
                // up one line when a third begins, instead of words shifting
                // left on every update as a character-count tail did.
                y: root.hasText ? -lead + Math.min(0, card.viewH - textH) : 0
                Behavior on y { enabled: card.settled && !root.reducedMotion && root.hasText; NumberAnimation { duration: 240; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut } }
            }

            }
            Item {
                id: wordsFade
                anchors.fill: wordsView
                layer.enabled: true
                visible: false
                readonly property bool scrolled: root.hasText && transcript.y < -transcript.lead - 1
                readonly property real topH: scrolled ? Math.round(card.lineH) : 0
                // The top line holds the oldest words, at its left: it fades
                // in from there over two fifths of its width.
                Rectangle {
                    width: parent.width
                    height: wordsFade.topH
                    gradient: Gradient {
                        orientation: Gradient.Horizontal
                        GradientStop { position: 0.0; color: "#00ffffff" }
                        GradientStop { position: 0.4; color: "#ffffffff" }
                        GradientStop { position: 1.0; color: "#ffffffff" }
                    }
                }
                Rectangle {
                    y: wordsFade.topH
                    width: parent.width
                    height: parent.height - y
                    color: "#ffffffff"
                }
            }
            // Lines scrolled out of view leave through a short fade, not a
            // hard clip edge.
            Rectangle {
                anchors.top: parent.top
                anchors.left: parent.left
                anchors.right: parent.right
                height: 7
                visible: !root.maskWords && opacity > 0
                opacity: root.hasText && transcript.y < -transcript.lead - 1 ? 1 : 0
                Behavior on opacity { NumberAnimation { duration: 140; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut } }
                gradient: Gradient {
                    GradientStop { position: 0.0; color: card.color }
                    GradientStop { position: 1.0; color: Qt.alpha(card.color, 0) }
                }
            }
        }

        // -- an ending's words and buttons --------------------------------
        // Under the first line, aligned with its text: at most one line of
        // words (what was heard, the hints, what a card is about) and the
        // buttons a card or a recovery offers, with how else to answer. The
        // pill grows to hold them (one height morph) and the first line stays
        // where it was. Buttons are 26 px pills: 13 px radius under the card's
        // 5 px bottom padding is its 18 px corner, concentric. Press: 0.97.
        Column {
            id: body
            readonly property real naturalW: Math.max(bodyWords.visible ? Math.ceil(bodyWords.implicitWidth) : 0,
                                                      buttonRow.visible ? Math.ceil(buttonRow.childrenRect.width) : 0)
            x: root.padX + card.meterW + root.gap
            y: card.rowH - Math.round(4 * root.ts)
            width: Math.max(0, inner.width - x - root.padX)
            spacing: Math.round(6 * root.ts)
            visible: opacity > 0
            opacity: root.bodyOn ? 1 : 0
            Behavior on opacity { NumberAnimation { duration: 120; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut } }
            Text {
                id: bodyWords
                visible: text !== ""
                text: root.bodyWords
                width: Math.min(implicitWidth, Math.max(0, card.textMaxW))
                elide: Text.ElideRight
                maximumLineCount: 1
                textFormat: Text.PlainText
                font.family: root.uiFont
                font.pixelSize: Math.round(13 * root.ts)
                font.variableAxes: root.fontAxes(13 * root.ts, 400)
                font.letterSpacing: root.track13
                renderType: Text.NativeRendering
                color: root.fg
                opacity: root.hostContrast ? 0.86 : 0.62
            }
            Flow {
                id: buttonRow
                visible: root.buttons.length > 0
                width: Math.max(0, card.textMaxW)
                spacing: Math.round(6 * root.ts)
                Repeater {
                    model: root.buttons
                    delegate: Rectangle {
                        id: btn
                        required property var modelData
                        readonly property bool primary: modelData.primary === true
                        readonly property color tint: root.micWarn ? root.warnColor : root.noteColor
                        width: Math.min(Math.ceil(btnLabel.implicitWidth) + 2 * Math.round(11 * root.ts), Math.round(220 * root.ts))
                        height: Math.round(26 * root.ts)
                        radius: height / 2
                        color: primary ? Qt.alpha(tint, hit.containsMouse ? 0.36 : 0.26) : Qt.alpha("#ffffff", hit.containsMouse ? 0.16 : 0.09)
                        Behavior on color { ColorAnimation { duration: 120; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut } }
                        border.width: 1
                        border.color: Qt.alpha("#ffffff", root.hostContrast ? 0.24 : primary ? 0.12 : 0.08)
                        opacity: root.answered ? 0.45 : 1
                        scale: hit.pressed && !root.reducedMotion ? 0.97 : 1
                        Behavior on scale { NumberAnimation { duration: 120; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut } }
                        Accessible.role: Accessible.Button
                        Accessible.name: modelData.label
                        Accessible.onPressAction: root._press(modelData)
                        Text {
                            id: btnLabel
                            anchors.centerIn: parent
                            width: Math.min(implicitWidth, parent.width - 2 * Math.round(11 * root.ts))
                            elide: Text.ElideRight
                            text: btn.modelData.label
                            textFormat: Text.PlainText
                            font.family: root.uiFont
                            font.pixelSize: Math.round(13 * root.ts)
                            font.weight: Font.Medium
                            font.variableAxes: root.fontAxes(13 * root.ts, 510)
                            font.letterSpacing: root.track13
                            renderType: Text.NativeRendering
                            color: root.fg
                        }
                        MouseArea {
                            id: hit
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: root.answered ? Qt.ArrowCursor : Qt.PointingHandCursor
                            onClicked: root._press(btn.modelData)
                        }
                    }
                }
                Text {
                    visible: text !== ""
                    text: root.buttonHint
                    height: Math.round(26 * root.ts)
                    verticalAlignment: Text.AlignVCenter
                    textFormat: Text.PlainText
                    font.family: root.uiFont
                    font.pixelSize: Math.round(12 * root.ts)
                    font.variableAxes: root.fontAxes(12 * root.ts, 400)
                    renderType: Text.NativeRendering
                    color: root.fg
                    opacity: root.hostContrast ? 0.75 : 0.5
                }
            }
        }

        // -- polishing shimmer --------------------------------------------
        // ElevenLabs "Shimmering Text": while the cleanup runs, whatever the
        // pill says (transcript or "Polishing") rests dimmed and a soft band
        // of full-strength text sweeps across it, left to right, ~1.1s a
        // pass. Drawn from a live texture of `content`, so the transcript's
        // own layout (indents, scroll, ellipsis) is shimmered as-is.
        // Reduced motion: the plain 0.72 dim instead.
        ShaderEffectSource {
            id: contentTex
            sourceItem: content
            hideSource: shimmer.on
            // Only re-render the texture while the shimmer reads it: idle and
            // listening frames would otherwise redraw `content` offscreen too.
            live: shimmer.on
            visible: false
        }
        Item {
            id: shimmer
            readonly property bool on: root.visible && root.polishing && !root.commanding && !root.finalShown && !root.reducedMotion
            anchors.fill: content
            visible: on
            property real phase: 0
            NumberAnimation on phase { from: 0; to: 1; duration: 1100; loops: Animation.Infinite; running: shimmer.on }
            MultiEffect {
                anchors.fill: parent
                source: contentTex
                opacity: shimmer.on ? 0.45 : 1.0
                Behavior on opacity { NumberAnimation { duration: 200; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut } }
            }
            MultiEffect {
                anchors.fill: parent
                source: contentTex
                maskEnabled: true
                maskSource: band
                // Threshold 0 passes even fully transparent mask pixels, so
                // the whole text lit up; ramp around 0.5 instead.
                maskThresholdMin: 0.5
                maskSpreadAtMin: 1.0
            }
            Item {
                id: band
                anchors.fill: parent
                layer.enabled: true
                visible: false
                Rectangle {
                    width: Math.max(48, parent.width * 0.4)
                    height: parent.height
                    x: -width + (parent.width + width) * shimmer.phase
                    gradient: Gradient {
                        orientation: Gradient.Horizontal
                        GradientStop { position: 0.0; color: "#00ffffff" }
                        GradientStop { position: 0.5; color: "#ffffffff" }
                        GradientStop { position: 1.0; color: "#00ffffff" }
                    }
                }
            }
        }

        // -- queued takes ------------------------------------------------
        // With queued takes on, one is still being written while this one is
        // heard: "+1" beside the clock, until it lands.
        Rectangle {
            id: queueTag
            visible: root.queued > 0 && clock.wanted
            anchors.right: clock.left
            anchors.rightMargin: 6
            anchors.verticalCenter: clock.verticalCenter
            height: Math.round(18 * root.ts)
            width: queueText.implicitWidth + Math.round(12 * root.ts)
            radius: height / 2
            color: Qt.alpha(root.fg, 0.12)
            Accessible.name: root.queued === 1 ? "One more take is being written" : root.queued + " more takes are being written"
            Text {
                id: queueText
                anchors.centerIn: parent
                text: "+" + root.queued
                textFormat: Text.PlainText
                font.family: root.uiFont
                font.pixelSize: Math.round(12 * root.ts)
                font.weight: Font.Medium
                font.variableAxes: root.fontAxes(12 * root.ts, 510)
                font.features: { "tnum": 1 }
                renderType: Text.NativeRendering
                color: root.fg
                opacity: 0.8
            }
        }

        // -- clock ------------------------------------------------------
        Text {
            id: clock
            readonly property bool wanted: root.listening
            visible: opacity > 0
            opacity: wanted ? (root.hostContrast ? 0.75 : 0.5) : 0
            Behavior on opacity { NumberAnimation { duration: 160; easing.type: Easing.BezierSpline; easing.bezierCurve: root.easeOut } }
            anchors.right: parent.right
            anchors.rightMargin: root.padX
            anchors.baseline: content.baseline
            text: root._clock(root.elapsed)
            width: Math.ceil(clockSlot.advanceWidth)
            horizontalAlignment: Text.AlignRight
            font.family: root.uiFont
            // Same size as the label: at 1.6x scale a 12px clock rounded to a
            // baseline ~0.75px above the 13px label even when baseline-anchored.
            // Secondary emphasis comes from opacity, not size.
            font.pixelSize: Math.round(13 * root.ts)
            font.weight: Font.Medium
            font.variableAxes: root.fontAxes(13 * root.ts, 510)
            font.letterSpacing: root.track13
            font.features: { "tnum": 1 }
            renderType: Text.NativeRendering
            color: root.fg

            TextMetrics {
                id: clockSlot
                font: clock.font
                // widest digits for the current magnitude; grows once at 10:00
                text: root.elapsed >= 600 ? "00:00" : "0:00"
            }
        }
        }
    }
}
