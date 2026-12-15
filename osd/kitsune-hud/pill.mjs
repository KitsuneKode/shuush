// What the KitsuneHud pill says, and when: pure, so tests/hud/pill.test.mjs
// can hold it to its words. The pill (KitsuneHud.qml) draws; this decides.
//
// A take is either dictation (F9, the toggles) or a command (the Do key's
// hold). Its end is one "ending": a kind, a line, a tone, a mark the meter
// gathers into, at most one line of words under it, and the buttons a card
// or a recovery offers. Command results come from shuush's do.json, the
// dictation's from the daemon's outcome.json.

export const HOLD_MS = {
    delivered: 420, raw: 1400, clipboard: 5000, closed: 4500, recovered: 12000, kept: 9000, private: 2600,
    cancelled: 1400, nothing: 2200, silent: 6000, failed: 4500, untyped: 5000, stopped: 4500,
    sent: 1400, 'send-gone': 2600, 'send-moved': 2600, 'send-unsent': 2600, 'send-none': 2200, 'send-prompt': 2600,
    'send-failed': 3000, commands: 1800,
    did: 1400, 'do-ask': 6000, 'do-miss': 3200, 'do-nothing': 4500, 'do-help': 6000, 'do-not': 2600,
    'do-failed': 3000, 'do-cancelled': 1400, 'do-status': 6000, 'wake-listening': 5000, speaking: 7000
};

// A command take shows "listening" until its key comes up and "hearing"
// while what was said is matched; past these it is a stale receipt.
export const LIVE_MS = { listening: 120000, hearing: 25000 };
// A result older than this when the pill reads it is not news.
export const FRESH_MS = 4000;
// After its take goes idle, a command waits this long for its result.
export const RESULT_WAIT_MS = 8000;
export const PRESS_MS = 1500;
export const TAP_MS = 300;

const OUTCOMES = {
    ok: 'delivered', delivered: 'delivered', output_complete: 'delivered',
    clipboard_only: 'clipboard', window_closed: 'closed', recovered: 'recovered', audio_kept: 'kept', private_not_inserted: 'private',
    cancelled: 'cancelled', no_speech: 'nothing', too_short: 'nothing', empty: 'nothing',
    no_input: 'silent', silent: 'silent', error: 'failed', failed: 'failed', output_failed: 'untyped',
    daemon_died: 'stopped'
};

// The fourth word of pp_result: the provider pool's note on this take's
// cleanup ("backup": a backup model cleaned it because the first is out of
// quota; "off": every provider is, so the words went as heard).
export function cleanupNote(raw) {
    const n = String(raw || '').trim();
    return n === 'backup' || n === 'off' ? n : '';
}

// The second word of pp_result: who cleaned the take. Rules and this
// computer's model are the usual path and say nothing; a cloud provider is named.
const CLOUD = { groq: 'Groq', groq2: 'Groq', openrouter: 'OpenRouter', cerebras: 'Cerebras', mistral: 'Mistral', opencode: 'OpenCode' };
export function cleanedBy(via) {
    return CLOUD[String(via || '').replace(/-partial$/, '')] || '';
}

export function outcome(raw) {
    return OUTCOMES[String(raw || '')] || '';
}

const TAPS = {
    sent: 'sent', gone: 'send-gone', moved: 'send-moved', unsent: 'send-unsent', none: 'send-none', prompt: 'send-prompt',
    failed: 'send-failed', commands: 'commands'
};
const COMMANDS = {
    did: 'did', ask: 'do-ask', miss: 'do-miss', nothing: 'do-nothing', help: 'do-help', not: 'do-not',
    cancelled: 'do-cancelled', status: 'do-status'
};
const CARD_ID = /^[a-z0-9]{1,40}$/;
const AGENT_VERBS = ['allow', 'allow_always', 'deny', 'stop', 'tell', 'agent', 'slash', 'status'];

function list(v, n) {
    return (Array.isArray(v) ? v : []).slice(0, n).map(x => String(x || '')).filter(x => x);
}

export function clip(text, n) {
    const t = String(text || '').replace(/\s+/g, ' ').trim();
    return t.length > n ? t.slice(0, n - 1) + '…' : t;
}

// The newest words of a long phrase, cut at a word: "…the newest words".
export function tail(text, n) {
    const t = String(text || '').replace(/\s+/g, ' ').trim();
    if (t.length <= n) return t;
    const cut = t.indexOf(' ', t.length - n + 1);
    return '…' + t.slice(cut > 0 ? cut + 1 : t.length - n + 1);
}

// A kuwai act plan's steps (do.json `steps`): each one's fixed summary and whether its
// check passed (true), failed (false) or it has not run (null). At most six.
export function stepsOf(v) {
    return (Array.isArray(v) ? v : []).slice(0, 6).filter(x => x && typeof x === 'object')
        .map(x => ({ say: clip(x.say, 60), ok: x.ok === true ? true : x.ok === false ? false : null }));
}

// The steps on one line: a tick for each check passed, a cross where it stopped, a dot
// for one not run. Hidden (no summaries), only how many were checked.
export function stepLine(steps) {
    const st = stepsOf(steps);
    if (!st.length) return '';
    if (st.every(x => !x.say)) {
        const ok = st.filter(x => x.ok === true).length;
        return ok + ' of ' + st.length + ' checked';
    }
    return st.map(x => (x.ok === true ? '✓ ' : x.ok === false ? '✕ ' : '· ') + x.say).join('   ');
}

// do.json while a command take runs: {state: listening|hearing, take, at, cls, ask}, and
// while a plan runs, its steps (none checked yet).
export function doLive(rec, now) {
    if (!rec || typeof rec !== 'object' || rec.verb === 'wake') return null;
    const state = String(rec.result || '');
    const at = Number(rec.at_ms) || 0;
    if (!LIVE_MS[state] || !(at > 0) || (Number(now) || 0) - at > LIVE_MS[state]) return null;
    const l = { state, at, take: String(rec.take_id || ''), cls: String(rec.class || ''), ask: clip(rec.ask, 80) };
    const steps = stepsOf(rec.steps);
    if (steps.length) l.steps = steps;
    return l;
}

// do.json once a tap or a command has a result. A card keeps its whole life
// (until_ms), so a pill that reads it late still shows it to the end.
export function doEnding(rec, now) {
    if (!rec || typeof rec !== 'object') return null;
    const result = String(rec.result || '');
    const command = COMMANDS[result] || (result === 'failed' && rec.verb ? 'do-failed' : '');
    const kind = command || TAPS[result];
    if (!kind) return null;
    const at = Number(rec.at_ms) || 0;
    const until = Number(rec.until_ms) || 0;
    const card = kind === 'do-ask' && until > at;
    const life = card ? until - at : FRESH_MS;
    const t = Number(now) || 0;
    if (!(at > 0) || t - at > life || at - t > FRESH_MS) return null;
    const e = { kind, at, take: String(rec.take_id || ''), cls: String(rec.class || ''), command: !!command };
    if (!command) return e;
    const steps = stepsOf(rec.steps);
    if (steps.length) e.steps = steps;
    return Object.assign(e, {
        verb: String(rec.verb || ''), say: clip(rec.say, 80), heard: clip(rec.heard, 120), near: clip(rec.near, 60),
        hint: list(rec.hint, 12),
        options: (Array.isArray(rec.options) ? rec.options : []).slice(0, 5)
            .map((o, i) => ({ n: Number(o && o.n) || i + 1, say: clip(o && o.say, 60) })),
        voice: rec.voice === true, what: clip(rec.what, 80),
        askId: CARD_ID.test(String(rec.ask_id || '')) ? String(rec.ask_id) : '',
        choices: list(rec.choices, 5).filter(c => CARD_ID.test(c)),
        until: card ? until : 0
    });
}

// Private field or a shared screen: no words that were heard, no names, no asks.
export function redact(e) {
    if (!e || typeof e !== 'object') return e;
    const agent = AGENT_VERBS.indexOf(String(e.verb || '')) >= 0;
    const r = Object.assign({}, e, { heard: '', what: '', near: '', ask: '' });
    if (Array.isArray(e.options)) r.options = e.options.map(o => ({ n: o.n, say: '' }));
    if (Array.isArray(e.steps)) r.steps = e.steps.map(x => ({ say: '', ok: x.ok }));
    if (agent || e.kind === 'do-status') r.hint = [];
    if (agent && e.kind !== 'do-status') r.say = '';
    if (e.verb === 'teach') r.say = '';
    return r;
}

// `shuush do answer ASK OPTION` for the card shown and the option picked
// (both its own ids, so a click on a card already replaced does nothing).
export function answer(e, n) {
    if (!e || e.kind !== 'do-ask' || !e.askId) return [];
    const c = (e.choices || [])[(Number(n) || 1) - 1];
    return c ? ['answer', e.askId, c] : [];
}

export function leave(e) {
    return e && e.kind === 'do-ask' && e.askId ? ['leave', e.askId] : [];
}

export function line(kind, c) {
    const s = c || {};
    const to = s.app ? ' into ' + s.app : '';
    switch (kind) {
    case 'do-listening': return s.heard ? tail(s.heard, 40) : 'Say a command';
    case 'do-working': return (s.steps || []).length ? stepLine(s.steps) : s.heard ? tail(s.heard, 40) : 'One moment';
    case 'delivered': {
        const by = s.note === 'backup' ? 'backup cleanup' : s.by ? 'cleaned by ' + s.by : '';
        const more = [s.app && !s.onTarget ? s.app : '', soundsNote(s.sounds, s.attached), by].filter(x => x);
        return ['Typed'].concat(more).join('  ·  ');
    }
    case 'raw': return s.note === 'off' ? 'Typed as heard · cleanup is off' : 'Cleanup failed · typed as heard';
    case 'clipboard': return 'Copied · paste it';
    case 'closed': return 'Window closed · copied';
    case 'recovered': return 'Kept · the window changed';
    case 'kept': return 'Couldn’t write it · audio kept';
    case 'private': return 'Private · not typed';
    case 'cancelled': return 'Cancelled · nothing typed';
    case 'nothing': return 'Didn’t hear anything';
    case 'silent': return 'The mic sent no sound';
    case 'failed': return s.limit ? 'Too long to write out' : 'Couldn’t write that out';
    case 'untyped': return 'Couldn’t type it' + to;
    case 'stopped': return 'Stopped · nothing typed';
    case 'sent': return 'Sent' + [s.app, soundsNote(s.sounds)].filter(x => x).map(x => ' · ' + x).join('');
    case 'send-gone': return 'Not sent · window closed';
    case 'send-moved': return 'Not sent · focus moved';
    case 'send-unsent': return 'Not sent · nothing typed';
    case 'send-none': return 'Nothing to send yet';
    case 'send-prompt': return 'Not sent · not an agent’s prompt';
    case 'send-failed': return 'Couldn’t send it';
    case 'commands': return 'Commands are off';
    case 'did': return s.say || 'Done';
    case 'do-ask': return s.say || ((s.options || []).length ? 'Which one?' : 'Sure?');
    case 'do-status': return s.say || 'No agent is working';
    case 'do-miss': return 'Didn’t catch that';
    case 'do-nothing': return 'Say a command';
    case 'do-help': return 'You can say';
    case 'do-not': return s.say || 'Not done';
    case 'do-failed': return s.say || 'Couldn’t do that';
    case 'do-cancelled': return 'Cancelled · nothing done';
    case 'wake-listening': return 'Which panel?';
    case 'speaking': return s.say || '';
    }
    return '';
}

// One of the host's palette roles, or "quiet" (the pill's own text colour).
export function tone(kind) {
    switch (kind) {
    case 'delivered': case 'sent': case 'did': return 'done';
    case 'raw': case 'clipboard': case 'closed': case 'recovered': case 'kept': case 'do-ask': case 'do-not':
    case 'send-gone': case 'send-moved': case 'send-unsent': case 'send-prompt': return 'warn';
    case 'failed': case 'untyped': case 'silent': case 'stopped': case 'send-failed': case 'do-failed': return 'bad';
    case 'do-listening': case 'do-working': case 'do-help': case 'do-status': case 'commands':
    case 'wake-listening': case 'speaking': return 'writing';
    }
    return 'quiet';
}

// How long an ending stays: a plan of several steps stays long enough to read its ticks.
export function hold(e) {
    const s = e || {};
    const base = HOLD_MS[s.kind] || 2000;
    const n = (s.steps || []).length;
    return n > 1 ? Math.max(base, 1200 + 700 * n) : base;
}

// What the meter gathers into: drawn strokes, never a font's glyph.
// "" keeps the bars, lying flat (cancelled, nothing heard).
export function mark(kind) {
    switch (kind) {
    case 'delivered': case 'raw': case 'clipboard': case 'closed': case 'did': return 'check';
    case 'sent': return 'send';
    case 'recovered': case 'kept': return 'back';
    case 'private': return 'lock';
    case 'do-ask': case 'do-miss': return 'question';
    case 'failed': case 'untyped': case 'silent': case 'stopped': case 'send-failed': case 'do-failed':
    case 'send-gone': case 'send-moved': case 'send-unsent': case 'send-prompt': case 'do-not': return 'bang';
    }
    return '';
}

// The line of words under the ending, if any.
export function words(kind, e) {
    const s = e || {};
    switch (kind) {
    case 'do-ask':
        if (s.verb === 'teach') return s.heard ? 'Heard “' + clip(s.heard, 60) + '”' : '';
        return (s.options || []).length ? '' : s.what || '';
    case 'do-miss': return s.heard ? '“' + clip(s.heard, 60) + '”' : '';
    case 'did': return (s.steps || []).length > 1 ? stepLine(s.steps) : '';
    case 'do-not': case 'do-failed': return (s.steps || []).length ? stepLine(s.steps) : '';
    case 'do-help': case 'do-nothing': return list(s.hint, 3).join(' · ');
    case 'do-status': return list(s.hint, 3).join(' · ');
    case 'wake-listening': return 'Try “show displays”';
    }
    return '';
}

// The card's buttons: one per option, or Leave it and Yes. A click names the
// card and the option it saw. Hidden, the options are their numbers only.
// Docked at Kuu (kuu), the pill also carries what Kuu's own card offered:
// Cancel while a wake turn listens or speaks, Open for a wake question,
// Review for any other card (the host's dictation panel).
export function buttons(kind, e, kuu) {
    const s = e || {};
    if (kind === 'recovered') return [{ id: 'bring', label: 'Bring it back', primary: true }];
    if (kuu && (kind === 'wake-listening' || kind === 'speaking')) return [{ id: 'wake-cancel', label: 'Cancel', primary: false }];
    if (kind !== 'do-ask' || !s.askId) return [];
    const opts = s.options || [];
    const out = [{ id: 'leave', label: opts.length ? 'None' : 'Leave it', primary: false }];
    if (kuu && s.verb === 'wake' && !opts.length) return out.concat([{ id: 'pick', n: 1, label: 'Open', primary: true }]);
    if (kuu) out.push({ id: 'review', label: 'Review', primary: false });
    if (opts.length) return out.concat(opts.map((o, i) => ({ id: 'pick', n: i + 1, label: o.say ? o.n + '  ' + o.say : String(o.n), primary: false })));
    return out.concat([{ id: 'pick', n: 1, label: 'Yes', primary: true }]);
}

// How else the card can be answered, beside its buttons.
export function hint(kind, e) {
    const s = e || {};
    if (kind !== 'do-ask') return '';
    if ((s.options || []).length) return 'or say a number';
    return s.voice ? 'or say yes' : 'or say yes · tap Do';
}

// shuush mic --json, in the pill's words: null when the mic is fine or unknown.
export function mic(v) {
    if (!v || typeof v !== 'object' || v.ok !== false) return null;
    const why = String(v.why || '');
    const line = why === 'muted' ? 'Your microphone is muted'
        : why === 'none' ? 'No microphone is connected'
        : 'Your microphone isn’t reaching dictation';
    return { line, detail: clip(v.detail, 70) };
}

const PRESSES = ['hold', 'release', 'toggle', 'command', 'cancel'];

// kuwai's key binds write "<kind> <n>" to $XDG_RUNTIME_DIR/kuwai/vox-press
// before any helper runs, so the pill can answer the key in a frame.
export function press(raw) {
    const word = String(raw || '').trim().split(/\s+/)[0];
    return PRESSES.indexOf(word) >= 0 ? word : '';
}

// The state a press will lead to, before the daemon says so ("" none).
export function guess(kind, real, heldMs) {
    const idle = !real || real === 'idle';
    const live = real === 'recording' || real === 'streaming';
    switch (kind) {
    case 'hold': return idle ? 'recording' : '';
    case 'toggle': return idle ? 'recording' : live ? 'transcribing' : '';
    case 'command': return idle ? 'recording' : '';
    case 'release': return live && heldMs >= TAP_MS ? 'transcribing' : '';
    case 'cancel': return live || real === 'transcribing' ? 'idle' : '';
    }
    return '';
}

// Takes started and not yet ended, beyond the one on screen ("+1").
export function queued(pending, current) {
    return (pending || []).filter(id => id && id !== String(current || '')).length;
}

// The newest `n` words of a phrase ("" for none).
export function last(text, n) {
    const w = String(text || '').split(' ').filter(x => x !== '');
    return n > 0 ? w.slice(-n).join(' ') : '';
}

// The ticker's line after the words went from `prev` to `next`: the settled
// words (old) and the newest update's (fresh, which arrives with a rise), at
// most `n` words in all. Words only added at the end arrive; anything else (a
// revised word, the cleaned text replacing what was heard, a new take) is set
// still. The line never holds a word twice that the take says once.
export function tick(prev, next, n) {
    const p = String(prev || ''), t = String(next || '');
    const max = n > 0 ? n : 14;
    if (p.length > 0 && t.length > p.length + 1 && t.indexOf(p + ' ') === 0) {
        const fresh = last(t.substring(p.length + 1), max);
        const room = max - fresh.split(' ').filter(x => x !== '').length;
        return { old: last(p, room), fresh, arrive: true };
    }
    return { old: last(t, max), fresh: '', arrive: false };
}

// What the pill says while a take runs: where it goes. The text goes there
// even when you are somewhere else by then ("→ App").
export function takeLabel(state, app, away, handsFree) {
    const base = state === 'transcribing' ? 'Polishing' : handsFree ? 'Hands-free  ·  F9 to finish' : 'Listening';
    if (!app) return base;
    return base + '  ·  ' + (away ? '→ ' + app : app);
}

// Where the pill is, for the host's ring ($XDG_RUNTIME_DIR/kuwai/
// voxtype-pill-seat.json, {monitor, x, y, w, h} in the monitor's logical
// pixels): the ring cuts a gap under it and its app tag keeps clear of it.
// The union of where the card is now and where it is going, in whole pixels
// outward, so a growing, folding or gliding pill is always inside it and the
// file changes with the state, not every frame. null: nothing to say.
export function seatRect(now, goal) {
    const rs = [now, goal].filter(r => r && r.w > 0 && r.h > 0 && [r.x, r.y, r.w, r.h].every(Number.isFinite));
    if (!rs.length) return null;
    const x0 = Math.floor(Math.min(...rs.map(r => r.x))), y0 = Math.floor(Math.min(...rs.map(r => r.y)));
    const x1 = Math.ceil(Math.max(...rs.map(r => r.x + r.w))), y1 = Math.ceil(Math.max(...rs.map(r => r.y + r.h)));
    return { x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
}

// Docked at Kuu, the rect also says so (docks: 1), which of the host's
// wishes it answers (kuu_seq) and whether it has folded away for a hop.
export function seatJson(monitor, r, dock) {
    if (!r) return '';
    const o = { monitor: String(monitor || ''), x: r.x, y: r.y, w: r.w, h: r.h };
    if (dock) Object.assign(o, { docks: 1, kuu_seq: dock.seq, state: dock.folded ? 'folded' : 'open' });
    return JSON.stringify(o);
}

// Kuu, kuwai's companion, out of its home: the host's wish names seat
// "kuu" and where Kuu's medallion is ({v: 1, turn, seq, state, monitor,
// anchor {x, y}, side, room {x, y, w, h}, maxW}, the monitor's logical
// pixels). The pill is Kuu's voice then: it docks beside the anchor, grows
// into the room, folds while Kuu hops (state "fold") and takes its usual
// seats again once Kuu is gone. Anything else (an older host, another seat,
// a malformed wish) is no dock: the pill's usual seats. A fold that names no
// place keeps the one it folds from.
export function kuuDock(seat, raw, held) {
    if (String(seat || '') !== 'kuu' || !raw || typeof raw !== 'object' || raw.v !== 1) return null;
    const state = String(raw.state || '');
    if (state !== 'open' && state !== 'fold') return null;
    const monitor = String(raw.monitor || '');
    const turn = String(raw.turn || '');
    const seq = Number.isSafeInteger(raw.seq) ? raw.seq : 0;
    const a = raw.anchor, r = raw.room;
    const num = v => typeof v === 'number' && Number.isFinite(v);
    const placed = a && r && num(a.x) && num(a.y) && num(r.x) && num(r.y) && num(r.w) && num(r.h) && r.w > 0 && r.h > 0;
    if (!monitor) return null;
    if (!placed) {
        if (state !== 'fold' || !held || held.monitor !== monitor || held.turn !== turn) return null;
        return Object.assign({}, held, { seq, state });
    }
    return {
        turn, seq, state, monitor,
        anchor: { x: a.x, y: a.y },
        side: ['left', 'right', 'below'].includes(raw.side) ? raw.side : 'left',
        room: { x: r.x, y: r.y, w: r.w, h: r.h },
        maxW: num(raw.maxW) && raw.maxW > 0 ? raw.maxW : 0
    };
}

// Where the docked pill sits: against the anchor's side of the room,
// centred on the anchor along that side, inside the room. It grows away from
// Kuu, so it unfolds from beside the medallion.
export function dockSpot(d, w, h) {
    const r = d.room;
    w = Math.max(0, Number(w) || 0); h = Math.max(0, Number(h) || 0);
    const inX = x => Math.max(r.x, Math.min(r.x + r.w - w, x));
    const inY = y => Math.max(r.y, Math.min(r.y + r.h - h, y));
    if (d.side === 'right') return { x: r.x, y: inY(d.anchor.y - h / 2) };
    if (d.side === 'below') return { x: inX(d.anchor.x - w / 2), y: r.y };
    return { x: Math.max(r.x, r.x + r.w - w), y: inY(d.anchor.y - h / 2) };
}

// What the wake turn's reply says, as shuush_wake.py's REPLIES does: the
// pill shows the line while it plays (wake-speaking.json, {at_ms, command}).
export const WAKE_REPLIES = Object.freeze({
    'open launcher': 'What shall we open?', 'open settings': 'Settings are open.',
    'show shortcuts': 'Here are your shortcuts.', 'show system': 'Here’s your system.',
    'show calendar': 'Here’s your calendar.', 'show displays': 'Here are your displays.',
    'open controls': 'Here are your controls.', 'show sound': 'Here are your sound controls.'
});
export const WAKE_SPEAK_MS = 7000;
export const WAKE_LISTEN_MS = 5000;

export function wakeSpeech(raw, now) {
    let r = null;
    try { r = JSON.parse(String(raw || '')); } catch (e) { r = null; }
    if (!r || typeof r !== 'object' || !Number.isSafeInteger(r.at_ms)) return null;
    const say = Object.prototype.hasOwnProperty.call(WAKE_REPLIES, r.command) ? WAKE_REPLIES[r.command] : '';
    const left = r.at_ms + WAKE_SPEAK_MS - (Number(now) || 0);
    if (!say || !(left > 0) || left > WAKE_SPEAK_MS) return null;
    return { kind: 'speaking', at: r.at_ms, take: '', cls: '', command: true, verb: 'wake', say, until: r.at_ms + WAKE_SPEAK_MS };
}

// do.json while the wake phrase's window listens for a command.
export function wakeLive(rec, now) {
    if (!rec || typeof rec !== 'object' || rec.verb !== 'wake' || rec.result !== 'listening') return null;
    const at = Number(rec.at_ms) || 0;
    const t = Number(now) || 0;
    if (!(at > 0) || t - at > WAKE_LISTEN_MS || at - t > FRESH_MS) return null;
    return { kind: 'wake-listening', at, take: '', cls: '', command: true, verb: 'wake', until: at + WAKE_LISTEN_MS };
}

// What the pill may show of the take's words, for every style. `text`: the
// words in the pill itself; `ticker`: the ticker's one line of the newest.
// Never while the words are in the field (live_in_field), whatever the style:
// the field shows them, and the pill saying them again is the double reading.
// ok: the take's words have passed the pill's own wait (wordsOk); top: the
// pill sits under the island (the ticker stays one line there).
export function wordsShown(o) {
    const s = o || {};
    const some = !!s.ok && !s.inField && (Number(s.length) || 0) > 0;
    const style = String(s.style || '');
    const text = some && style !== 'status' && style !== 'island' && !(style === 'ticker' && s.top);
    return { text, ticker: some && style === 'ticker' && !text && !s.cancelArmed };
}

// Where the pill sits over a window the host has seated it on (logical
// pixels of the take's monitor). field: its bottom just above the focused
// field (`gap` over it), centred on the field, kept inside the window; the
// pill grows upward from there, away from the field (a card not yet sized
// sits as a point there). No field, or no room for the pill and its gap
// above it inside the window (a field near the top, large text): null, the
// pill's own seam and inside-corner rules apply, never over the field.
export function aboveField(t, w, h, gap, inset) {
    const f = t && t.field;
    if (!f || !(f.w > 0) || !(f.h > 0)) return null;
    w = Math.max(0, Number(w) || 0); h = Math.max(0, Number(h) || 0);
    const lo = t.x + inset, hi = t.x + t.w - inset - w;
    const x = hi < lo ? t.x + (t.w - w) / 2 : Math.max(lo, Math.min(hi, f.x + (f.w - w) / 2));
    const y = f.y - gap - h;
    return y < t.y + inset ? null : { x, y };
}

// Whether the pill waits before it enters: the host (kuwai) said where the
// take's pill sits only for an earlier take, or is still finding the window
// or its field. A host that says nothing of seats is never waited for.
export function holdForHost(o) {
    const s = o || {};
    if (!s.seen || !s.seat) return false;
    if (s.wait) return true;
    return !(s.takeAt > 0 && Math.abs(s.takeAt - (Number(s.start) || 0)) < 1500);
}

// The daemon's live record of the running take ($XDG_RUNTIME_DIR/voxtype/
// take_live.json: {take, seq, pid, target, words}). Its one writer numbers
// every change; a record from the same daemon with a sequence not past the
// one already held is old news and changes nothing. null: no record.
export function liveRecord(held, raw) {
    let r = null;
    try { r = JSON.parse(String(raw || '')); } catch (e) { r = null; }
    if (!r || typeof r !== 'object' || !Number.isFinite(r.seq) || !['field', 'pill', 'none'].includes(r.words)) return held || null;
    if (held && held.pid === r.pid && r.seq <= held.seq) return held;
    return { take: r.take == null ? '' : String(r.take), seq: r.seq, pid: r.pid, target: String(r.target || ''), words: r.words };
}

// Where the take's words are: in the field (the pill leaves them out), or
// the pill's. The record decides when it is about this take; the older
// live_in_field marker otherwise.
export function wordsInField(record, take, marker) {
    if (record && record.words !== 'none' && (!take || !record.take || record.take === String(take))) return record.words === 'field';
    return !!marker;
}

// Where the pill sits: the one place every take's seat is decided, dictation
// and commands alike (logical pixels of the monitor it is on).
//   o.card {w, h}        the pill's size
//   o.screen {w, h}      the monitor
//   o.top                under the host's island (fullscreen, no target here)
//   o.underY             the island's lower edge
//   o.target             the take's window {x, y, w, h, seam, field}, when
//                        the pill sits on it (else the corner rules below)
//   o.field              sit above target.field
//   o.spot {fx, fy}      where you dragged it in this app: its centre as a
//                        fraction of the window
//   o.gap / o.fieldGap / o.inset / o.reach
//   o.fallback {x, y}    where a pill with no host goes
// On the window: above its field with a line's gap; else centred on the
// window's bottom edge, on the host's seam when there is room under it, just
// inside the edge when there is none (maximised): never in a corner. Every
// seat stays below the island's lower edge (underY), so a peek, card or panel
// growing out of the island mid-take pushes the pill down instead of hiding it.
export function seatSpot(o) {
    const s = o || {};
    const W = Number(s.screen && s.screen.w) || 0, H = Number(s.screen && s.screen.h) || 0;
    const w = Math.max(0, Number(s.card && s.card.w) || 0), h = Math.max(0, Number(s.card && s.card.h) || 0);
    const floor = Math.max(0, Math.min(Number(s.underY) || 0, H - h));
    const fit = (x, y) => ({ x: Math.max(0, Math.min(W - w, x)), y: Math.max(floor, Math.min(H - h, y)) });
    if (s.top) return fit((W - w) / 2, Number(s.underY) || 0);
    const t = s.target;
    if (!t) return fit(Number(s.fallback && s.fallback.x) || 0, Number(s.fallback && s.fallback.y) || 0);
    const inset = Number(s.inset) || 0;
    const spot = s.spot;
    if (spot && Number.isFinite(spot.fx) && Number.isFinite(spot.fy)) {
        const cx = t.x + Math.max(0, Math.min(1, spot.fx)) * t.w, cy = t.y + Math.max(0, Math.min(1, spot.fy)) * t.h;
        return fit(cx - w / 2, cy - h / 2);
    }
    const above = s.field ? aboveField(t, w, h, Number(s.fieldGap) || 0, inset) : null;
    if (above) return fit(above.x, above.y);
    const bottom = t.y + t.h, seam = Number(t.seam), reach = Number(s.reach) || 0;
    const onSeam = seam > 0 && seam - reach + h <= H;
    const y = onSeam ? Math.max(seam - h / 2, bottom - reach) : Math.min(H, bottom) - inset - h;
    return fit(t.x + (t.w - w) / 2, y);
}

// A drag's end as the spot to remember for the app: the card's centre as a
// fraction of its window. null when it was dropped off the window.
export function spotOf(card, t) {
    if (!card || !t || !(t.w > 0) || !(t.h > 0)) return null;
    const fx = (card.x + card.w / 2 - t.x) / t.w, fy = (card.y + card.h / 2 - t.y) / t.h;
    if (!(fx >= 0 && fx <= 1 && fy >= 0 && fy <= 1)) return null;
    return { fx: Math.round(fx * 1000) / 1000, fy: Math.round(fy * 1000) / 1000 };
}

// The remembered spots, by window class, at most `max` of them.
export function spots(raw, max) {
    let m = {};
    try { m = JSON.parse(String(raw || '{}')) || {}; } catch (e) { m = {}; }
    const out = {};
    for (const [k, v] of Object.entries(m).slice(0, max || 64)) {
        if (k && v && Number.isFinite(v.fx) && Number.isFinite(v.fy)) out[k] = { fx: v.fx, fy: v.fy };
    }
    return out;
}

// The meter's level, auto-ranged to the room and the mic (frames at ~100Hz).
// The window's bottom follows the noise floor (down at once, up `noiseRiseDb`
// a frame) plus a `gateDb` gate; its top jumps to each new peak and sinks
// `topFallDb` a frame, never closer than `minSpanDb` to the bottom, so a quiet
// mic still fills the bars and a loud room rests near the floor. A soft knee
// keeps the room's own hum low; the level rises fast and falls slowly, and
// digital silence settles it to exactly 0. A step that changes nothing hands
// back the same state, so a pill at rest writes no property and draws nothing.
export const METER = Object.freeze({
    floorDb: -72, minSpanDb: 18, gateDb: 3, noiseRiseDb: 0.02, topFallDb: 0.04,
    attack: 0.7, release: 0.2, rest: 0.004, silence: 0.00001,
    barAttack: 0.65, barRelease: 0.22, glowAttack: 0.35, glowRelease: 0.08
});

export function meterStart(o) {
    const m = o || METER;
    return { noiseDb: -60, topDb: -60 + m.minSpanDb, level: 0 };
}

function knee(x) {
    return x * x * (3 - 2 * x);
}

function ease(v, t, up, down, rest) {
    const n = v + (t - v) * (t > v ? up : down);
    return t === 0 && n < rest ? 0 : n;
}

export function meterStep(s, peak, o) {
    const m = o || METER;
    const p = Number(peak);
    const silent = !(p > m.silence && Number.isFinite(p));
    const db = silent ? m.floorDb : Math.max(m.floorDb, 20 * Math.log10(p));
    const noiseDb = db <= s.noiseDb ? db : s.noiseDb + m.noiseRiseDb;
    const lo = Math.max(m.floorDb, noiseDb + m.gateDb);
    const topDb = Math.max(db, s.topDb - m.topFallDb, lo + m.minSpanDb);
    const x = silent ? 0 : Math.max(0, Math.min(1, (db - lo) / (topDb - lo)));
    const level = ease(s.level, knee(x), m.attack, m.release, m.rest);
    if (level === s.level && noiseDb === s.noiseDb && topDb === s.topDb) return s;
    return { noiseDb, topDb, level };
}

// The level's history, newest first, `depth` long; unchanged at rest.
export function meterRipple(ripple, level, depth) {
    const r = Array.isArray(ripple) ? ripple : [];
    if (level === 0 && r.length >= depth && r.every(v => v === 0)) return r;
    return [level].concat(r.slice(0, depth - 1));
}

// Each bar follows its share of the ripple, centre-weighted by `profile`
// (indexed by distance from the centre bar); unchanged at rest.
export function meterBars(prev, ripple, level, profile, n, o) {
    const m = o || METER;
    const c = Math.floor(n / 2);
    const p = Array.isArray(prev) && prev.length === n ? prev : null;
    const r = Array.isArray(ripple) ? ripple : [];
    const out = [];
    let changed = !p;
    for (let i = 0; i < n; i++) {
        const d = Math.abs(i - c);
        const w = profile[Math.min(d, profile.length - 1)];
        const t = (r.length > 2 * d ? r[2 * d] : level) * w;
        const v = p ? p[i] : 0;
        const b = ease(v, t, m.barAttack, m.barRelease, m.rest);
        if (b !== v) changed = true;
        out.push(b);
    }
    return changed ? out : p;
}

// The soft light behind the bars rides the level slower than the bars do.
export function meterGlow(glow, level, o) {
    const m = o || METER;
    return ease(Number(glow) || 0, level, m.glowAttack, m.glowRelease, m.rest);
}

// A command take docked at Kuu can be called off from the pill, as from Kuu's card.
export function takeButtons(kuu, listening) {
    return kuu && listening ? [{ id: 'take-cancel', label: 'Cancel', primary: false }] : [];
}

// ------------------------------------------------------------------
// Sound clips (PP_SOUND_CLIPS=1, docs/sound-clips.md). A sound said in a
// take (a growl, "bonk") shows in the words as a small waveform chip, in the
// host's palette, cycling listening / writing / done. The rules for what the
// recogniser's word is a sound mirror libexec/shuush_sound_clips.py
// (is_sound_token); tests/fixtures/sound-tokens.json holds both to the same
// answers.

const FILLERS = new Set('um umm uh uhh uhm erm er ah ahh eh oh ohh hmm hm mm mmm mhm uh-huh huh ha haha hah'.split(' '));
const PURE_SOUNDS = new Set(('bonk boink boing kaboom kablam kablooey kablow kablowie kapow kerplunk kerplop pew zoink whoosh swoosh woosh ' +
    'whoomp thwack shpank ka-ching kaching bleep boop bloop vroom zing rawr ribbit oink woof meow brrt pfft psst ' +
    'tsk yeet hiyah hyah ratatat rat-a-tat ding-dong ba-dum badum tsss bwah bwahaha nyoom zoop').split(' '));
const WORD_SOUNDS = new Set(('bang bam blam boom pow zap zoom thud thump thunk clunk clank clang clink crash smash splat splash plop drip ' +
    'whack smack wham slap biff bop pop snap crunch chomp gulp hiss buzz honk beep ding dong ping toot tick tock ' +
    'roar growl moo quack tweet whir whirr zip').split(' '));
const EMPHASIS = new Set('so no yes yeah yay oh ah wow cool nice please what why hey hi okay ok sure really very too go good soo noo yess heyy'.split(' '));
const SOUND_LEADS = new Set('like goes go went says say said'.split(' '));
const VOWELLESS = /^(?:[bgkptv]r{2,}t?|s?h{2,}|sh{2,}|p?s{2,}t?|pf+t+|pf{2,}|tsk|ts{2,}|z{3,}|bz{2,})$/;
const FILLER_SHAPE = /^(?:h+m+|m+h*m*|u+h+m*|u+m+|a+h+|o+h+|e+h+|e+r+m*|h+a+(?:h+a+)*)$/;
const PLACEHOLDER = /^\[([a-z0-9][a-z0-9-]{0,40})\]([.,!?;:…]*)$/;

function soundNorm(t) {
    return String(t || '').normalize('NFKD').replace(/[̀-ͯ]/g, '').toLowerCase()
        .replace(/[^a-z0-9'-]/g, '').replace(/^['-]+|['-]+$/g, '');
}

export function isSoundToken(token, before, after) {
    const raw = String(token || '').trim();
    const t = soundNorm(raw);
    const letters = t.replace(/[^a-z]/g, '');
    if (letters.length < 2 || FILLERS.has(t) || FILLER_SHAPE.test(letters)) return false;
    if (/([b-df-hj-np-tv-xz])\1\1/.test(letters)) return true;
    if (/([aeiouy])\1\1\1/.test(letters) && !EMPHASIS.has(letters.replace(/(.)\1+/g, '$1'))) return true;
    if (VOWELLESS.test(letters)) return true;
    if (PURE_SOUNDS.has(letters)) return true;
    if (WORD_SOUNDS.has(letters)) {
        const b = String(before || '');
        const ownMark = /[!…]$/.test(raw) || (/[,.;:?]$/.test(raw) && (!b || /[!,.…?;:—-]$/.test(b)));
        const lead = SOUND_LEADS.has(soundNorm(b));
        return ownMark || (lead && (!after || /[!,.…?;:]$/.test(raw)));
    }
    return false;
}

// The take's words as parts: {text, sound, name, mark}. A sound is a word the
// recogniser spelled as one, or a placeholder of the cleaned text ("[bonk]",
// its trailing punctuation kept as `mark`).
export function soundParts(text) {
    return soundFlags(String(text || '').split(' ').filter(x => x !== ''));
}

// The same for words already split (the pill's own word list, index for index).
export function soundFlags(words) {
    const w = Array.isArray(words) ? words.map(x => String(x)) : [];
    return w.map((word, i) => {
        const ph = PLACEHOLDER.exec(word);
        if (ph) return { text: word, sound: true, name: ph[1], mark: ph[2] };
        const sound = isSoundToken(word, i > 0 ? w[i - 1] : '', i + 1 < w.length ? w[i + 1] : '');
        return { text: word, sound, name: sound ? soundNorm(word).replace(/[^a-z0-9-]/g, '') : '', mark: sound ? (/[.,!?;:…]+$/.exec(word) || [''])[0] : '' };
    });
}

const BARS = '▁▂▃▄▅▆▇█';
// A chip's bars: the clip's own shape (peaks 0..7 from sound_clips.json) or,
// before the clip is cut, one drawn from its name so it never jumps around.
export function chipBars(peaks, name, n) {
    const k = n > 0 ? n : 8;
    const p = Array.isArray(peaks) && peaks.length ? peaks : null;
    let out = '';
    let h = 2166136261;
    const seed = String(name || 'sound');
    for (let i = 0; i < seed.length; i++) h = Math.imul(h ^ seed.charCodeAt(i), 16777619) >>> 0;
    for (let i = 0; i < k; i++) {
        let v;
        if (p) v = Math.max(0, Math.min(7, Math.round(Number(p[Math.floor(i * p.length / k)]) || 0)));
        else {
            h = Math.imul(h ^ (h >>> 13), 1274126177) >>> 0;
            const arch = Math.sin(Math.PI * (i + 0.5) / k);
            v = Math.max(1, Math.min(7, Math.round(2 + 4 * arch + ((h & 7) - 3.5) / 2.5)));
        }
        out += BARS[v];
    }
    return out;
}

// Which palette role the n-th chip of a take takes.
export function chipRole(i) {
    return ['listening', 'writing', 'done'][((Number(i) || 0) % 3 + 3) % 3];
}

export function soundsNote(n, attached) {
    const k = Number(n) || 0;
    if (k <= 0) return '';
    return k + (k === 1 ? ' sound' : ' sounds') + (attached ? ' attached' : '');
}

// sound_clips.json, for the take the pill shows: {count, attached, peaks by
// name}. Another take's, or none, is null.
export function soundReceipt(raw, take) {
    let r;
    try { r = typeof raw === 'string' ? JSON.parse(raw || '{}') : raw; } catch (e) { return null; }
    if (!r || typeof r !== 'object' || !take || String(r.take || '') !== String(take)) return null;
    const names = Array.isArray(r.names) ? r.names.map(String) : [];
    const peaks = {};
    names.forEach((n, i) => { peaks[n] = Array.isArray(r.peaks) && Array.isArray(r.peaks[i]) ? r.peaks[i] : []; });
    return { count: Math.max(0, Number(r.count) || 0), attached: r.dest === 'attach', peaks };
}

// While a take records: the voice has gone on for `ms` with no new word, so
// what is being said is likely a sound, not words (the recogniser shows
// words within about a second). A hint only; the chips that stay come from
// the words and, after the take, from its audio.
export const LIKELY_MS = 1500;
export function soundWatch(prev, o) {
    const s = prev || { len: 0, quietAt: 0, voicedMs: 0, at: 0, likely: false };
    const now = Number(o.now) || 0;
    const len = Number(o.length) || 0;
    if (len !== s.len || !o.listening) {
        const next = { len, quietAt: now, voicedMs: 0, at: now, likely: false };
        return s.likely || s.len !== len || s.voicedMs ? next : s;
    }
    const dt = s.at > 0 ? Math.min(100, Math.max(0, now - s.at)) : 0;
    const voicedMs = s.voicedMs + (o.speaking ? dt : 0);
    const likely = voicedMs >= LIKELY_MS && now - s.quietAt >= LIKELY_MS;
    return { len, quietAt: s.quietAt, voicedMs, at: now, likely };
}
