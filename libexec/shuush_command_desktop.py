#!/usr/bin/env python3
"""The desktop's commands for the Do key: screens, workspaces, windows, apps, the
shell's panels, media and hardware, and any key bind by what it does.

The grammar half of the desktop module (shuush_do_desktop routes it): `parse(t)`
takes the normalised utterance and answers a parse or None; `PHRASES` and `WORDS`
feed the near-miss matcher; `TERMS` bias recognition; `GROUPS` is the "what can I
say" list. Nothing here touches the desktop.

Verbs (a slot in <>):
  monitor <to>              focus a screen: next, previous, left(most), right(most), other, laptop, main,
                            external, big, 1..9 (left to right, as the island shows them), or
                            "named:<word>" (its maker or model: "the Acer screen")
  workspace_monitor <n> <to> that screen's own workspace n (kuwai numbers each screen's 1..10)
  move_monitor <to>         the target window to that screen
  move_workspace <n> <stay> [<to>]  the target window to workspace n (stay: focus stays here), on
                            that screen when <to> is said
  workspace_step <step>     next (+1) / previous (-1) workspace
  workspace_empty           the first empty workspace on this screen
  workspace_back            the workspace visited before
  back                      the window used before this one
  window <op>               fullscreen, maximise, float, tile, pin, unpin, centre, bigger, smaller,
                            wider, narrower, taller, shorter, minimise, restore, scratchpad
  focus_dir <dir>           the window to the left, right, above, below
  swap <dir>                move the window that way
  scratchpad                show or hide the scratchpad
  open <name>               an app (desktop entry), a panel, a settings page
  run <name>                a key bind by its description, else an app
  new <name>                a new window of an app ("terminal" is the terminal bind)
  close_app <name>          close that app's window (asks)
  panel <name>              one of the shell's panels (launcher, notifications, clipboard, agents…)
  settings <page>           Settings, at a page ("" for the first)
  search <text>             the launcher with the words in it
  screenshot <what>         area, window, screen, all
  lock
  media <op>                play_pause, play, pause, next, previous
  volume <op> <times>       up, down, mute, unmute
  mic <op>                  mute
  brightness <op> <times>   up, down
  dnd <on>                  on, off
"""
from __future__ import annotations

import re

N = "(?P<n>[a-z0-9]+)"
THIS = r"(?:this|it|this window|the window|that|that window)"
SCREEN = r"(?:monitor|screen|display)"

ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
            "ninth": 9, "tenth": 10, "1st": 1, "2nd": 2, "3rd": 3, "4th": 4, "5th": 5, "6th": 6, "7th": 7, "8th": 8,
            "9th": 9, "10th": 10}


def _num(word: str, lo: int, hi: int):
    import shuush_command as g
    w = (word or "").strip()
    n = ORDINALS.get(w)
    if n is None:
        return g.number(w, lo, hi)
    return n if lo <= n <= hi else None


WINDOW_OPS: dict[str, tuple[str, ...]] = {
    "fullscreen": ("fullscreen", "full screen", "make it fullscreen", "make it full screen", "make this fullscreen",
                   "make this full screen", "go fullscreen", "go full screen", "fullscreen this", "full screen this",
                   "toggle fullscreen", "toggle full screen", "exit fullscreen", "exit full screen",
                   "leave full screen", "leave fullscreen"),
    "maximise": ("maximise", "maximize", "maximise this", "maximize this", "maximise it", "maximize it",
                 "maximise the window", "maximize the window", "maximise this window", "maximize this window"),
    "float": ("float", "float this", "float it", "float this window", "float the window", "make it float",
              "make this float", "make it floating", "make this floating"),
    "tile": ("tile", "tile this", "tile it", "tile this window", "tile the window", "unfloat", "unfloat this",
             "make it tiled", "make this tiled", "stop floating"),
    "pin": ("pin", "pin this", "pin it", "pin this window", "pin the window", "pin it everywhere",
            "pin this on every workspace", "pin it on every workspace"),
    "unpin": ("unpin", "unpin this", "unpin it", "unpin this window", "unpin the window"),
    "centre": ("centre", "center", "centre this", "center this", "centre it", "center it", "centre the window",
               "center the window", "centre this window", "center this window"),
    "bigger": ("bigger", "make it bigger", "make this bigger", "make the window bigger", "make this window bigger",
               "grow", "grow it", "grow this", "larger", "make it larger", "bigger window"),
    "smaller": ("smaller", "make it smaller", "make this smaller", "make the window smaller",
                "make this window smaller", "shrink", "shrink it", "shrink this", "smaller window"),
    "wider": ("wider", "make it wider", "make this wider", "make the window wider", "wider window"),
    "narrower": ("narrower", "narrow", "make it narrower", "make this narrower", "make it narrow", "make the window narrower",
                 "narrower window"),
    "taller": ("taller", "make the window taller", "make this window taller", "taller window"),
    "shorter": ("shorter", "make the window shorter", "make this window shorter", "shorter window"),
    "minimise": ("minimise", "minimize", "minimise this", "minimize this", "minimise it", "minimize it",
                 "minimise the window", "minimize the window", "hide this", "hide it", "hide this window",
                 "hide the window"),
    "restore": ("unminimise", "unminimize", "restore", "restore the window", "bring back the window",
                "show the hidden window", "bring back the hidden window"),
    "scratchpad": ("move this to the scratchpad", "move it to the scratchpad", "move this to scratchpad",
                   "move it to scratchpad", "send this to the scratchpad", "send it to the scratchpad",
                   "put this in the scratchpad", "put it in the scratchpad"),
}

FIXED: dict[str, dict] = {}


def _fixed(verb: dict, *phrases: str) -> None:
    for p in phrases:
        FIXED[p] = verb


for _op, _ps in WINDOW_OPS.items():
    _fixed({"verb": "window", "op": _op}, *_ps)
_fixed({"verb": "scratchpad"}, "scratchpad", "scratch pad", "show the scratchpad", "show scratchpad",
       "toggle the scratchpad", "toggle scratchpad", "open the scratchpad", "open scratchpad", "hide the scratchpad")
_fixed({"verb": "back"}, "go back", "switch back", "jump back", "back to the last window", "go back to the last window",
       "the window before", "back")
_fixed({"verb": "workspace_back"}, "last workspace", "the last workspace", "go to the last workspace",
       "back to the last workspace", "the workspace before", "go to the workspace before")
_fixed({"verb": "workspace_step", "step": 1}, "next workspace", "next desktop", "workspace right",
       "go to the next workspace", "switch to the next workspace", "the next workspace")
_fixed({"verb": "workspace_step", "step": -1}, "previous workspace", "previous desktop", "prior workspace",
       "workspace left", "go to the previous workspace", "switch to the previous workspace", "the previous workspace")
_fixed({"verb": "workspace_empty"}, "empty workspace", "an empty workspace", "new workspace", "a new workspace",
       "go to an empty workspace", "go to a new workspace", "switch to an empty workspace", "first empty workspace",
       "the first empty workspace", "fresh workspace", "a fresh workspace", "open a new workspace",
       "open an empty workspace")
_fixed({"verb": "panel", "name": "launcher"}, "launcher", "the launcher", "open the launcher", "open launcher",
       "show the launcher", "app launcher", "open the app launcher", "search", "open search")
_fixed({"verb": "panel", "name": "notifications"}, "notifications", "open notifications", "show notifications",
       "open the notifications", "show the notifications", "show my notifications", "show me my notifications",
       "notification centre", "notification center", "open notification centre", "open notification center",
       "open notification", "notification", "show notification")
_fixed({"verb": "panel", "name": "clipboard"}, "clipboard", "open clipboard", "open the clipboard",
       "show the clipboard", "show clipboard", "clipboard history", "show clipboard history")
_fixed({"verb": "panel", "name": "close"}, "close the panel", "close panel", "close the island", "hide the panel",
       "dismiss the panel", "close that panel")
_fixed({"verb": "panel", "name": "wifi"}, "wifi", "wi fi", "open wifi", "open wi fi", "wifi networks",
       "wi fi networks", "show wifi", "show wifi networks", "open the wifi menu", "wifi menu", "open wifi settings",
       "wifi settings")
_fixed({"verb": "panel", "name": "bluetooth"}, "bluetooth", "open bluetooth", "show bluetooth",
       "bluetooth settings", "open bluetooth settings", "bluetooth devices")
_fixed({"verb": "panel", "name": "sound"}, "sound", "open sound", "sound controls", "open the sound controls",
       "show sound", "audio", "open audio", "audio controls", "sound settings", "open sound settings")
_fixed({"verb": "panel", "name": "controls"}, "controls", "open controls", "quick settings", "open quick settings",
       "control centre", "control center")
_fixed({"verb": "settings", "page": ""}, "settings", "open settings", "open the settings", "show settings",
       "show the settings", "system settings", "preferences", "open preferences")
_fixed({"verb": "screenshot", "what": "area"}, "screenshot", "screen shot", "take a screenshot", "take a screen shot",
       "screenshot area", "screenshot an area", "screenshot a region", "screenshot region", "screenshot part of the screen",
       "screenshot a selection", "take a screenshot of an area", "take a screenshot of a region")
_fixed({"verb": "screenshot", "what": "window"}, "screenshot this window", "screenshot the window", "screenshot window",
       "screenshot this", "take a screenshot of this window", "take a screenshot of the window", "screen shot this window")
_fixed({"verb": "screenshot", "what": "screen"}, "screenshot the screen", "screenshot this screen", "screenshot screen",
       "screenshot the monitor", "screenshot this monitor", "screenshot monitor", "take a screenshot of the screen",
       "take a screenshot of this screen", "screen shot the screen", "full screenshot")
_fixed({"verb": "screenshot", "what": "all"}, "screenshot everything", "screenshot all screens", "screenshot every screen",
       "screenshot all monitors", "screenshot every monitor", "screenshot both screens", "screenshot both monitors",
       "take a screenshot of everything")
_fixed({"verb": "lock"}, "lock", "lock the screen", "lock screen", "lock the computer", "lock my screen",
       "lock the desktop", "lock up")
_fixed({"verb": "media", "op": "play_pause"}, "play pause", "toggle play", "pause or play")
_fixed({"verb": "media", "op": "play"}, "play", "resume", "play music", "play the music", "resume music",
       "resume the music", "resume playback", "unpause", "start the music", "play it")
_fixed({"verb": "media", "op": "pause"}, "pause", "pause music", "pause the music", "stop the music", "stop music",
       "pause playback", "pause it", "pause the video", "pause video")
_fixed({"verb": "media", "op": "next"}, "next track", "next song", "skip", "skip song", "skip this song", "skip track",
       "skip this track", "skip it", "next one")
_fixed({"verb": "media", "op": "previous"}, "previous track", "previous song", "last song", "last track", "go back a song",
       "the song before", "back a song")
_fixed({"verb": "volume", "op": "mute", "times": 1}, "mute", "mute the sound", "mute sound", "mute audio",
       "mute the audio", "mute the volume", "mute everything", "silence")
_fixed({"verb": "volume", "op": "unmute", "times": 1}, "unmute", "unmute the sound", "unmute sound", "unmute audio",
       "unmute the audio", "sound on")
_fixed({"verb": "mic", "op": "mute"}, "mute the mic", "mute mic", "mute the microphone", "mute microphone",
       "mic off", "microphone off", "turn off the mic", "turn the mic off", "turn off the microphone")
_fixed({"verb": "dnd", "on": True}, "do not disturb", "do not disturb on", "turn on do not disturb",
       "turn do not disturb on", "dnd on", "silence notifications", "mute notifications", "enable do not disturb",
       "don't disturb me")
_fixed({"verb": "dnd", "on": False}, "do not disturb off", "turn off do not disturb", "turn do not disturb off",
       "dnd off", "unmute notifications", "disable do not disturb", "notifications on")

VOLUME = {
    "up": ("volume up", "louder", "turn it up", "turn up the volume", "turn the volume up", "raise the volume",
           "increase the volume", "increase volume", "sound up", "more volume"),
    "down": ("volume down", "quieter", "softer", "turn it down", "turn down the volume", "turn the volume down",
             "lower the volume", "decrease the volume", "decrease volume", "sound down", "less volume"),
}
BRIGHT = {
    "up": ("brightness up", "brighter", "make it brighter", "make the screen brighter", "turn the brightness up",
           "turn up the brightness", "increase brightness", "increase the brightness", "raise the brightness",
           "more brightness"),
    "down": ("brightness down", "dimmer", "darker", "make it darker", "make it dimmer", "make the screen darker",
             "dim the screen", "turn the brightness down", "turn down the brightness", "decrease brightness",
             "decrease the brightness", "lower the brightness", "less brightness"),
}

PANELS = {
    "agents": ("agents", "agent", "the agents", "agents panel", "agent panel"),
    "usage": ("usage", "the usage", "usage panel", "limits"),
    "system": ("system", "the system panel", "system panel", "system monitor panel", "vitals"),
    "cleanup": ("cleanup", "clean up", "the cleanup panel", "cleanup panel", "sweep"),
    "meeting": ("meetings", "meeting", "the meeting panel", "meeting panel", "meetings panel"),
    "media": ("media", "now playing", "the media panel", "media panel", "music panel", "the player"),
    "calendar": ("calendar", "the calendar", "calendar panel", "my calendar"),
    "power": ("power", "power menu", "the power menu", "power panel"),
    "theme": ("themes", "the themes", "theme picker", "the theme picker", "theme"),
    "keys": ("shortcuts", "keyboard shortcuts", "the shortcuts", "the keyboard shortcuts", "key binds", "keybinds",
             "the shortcuts sheet", "shortcuts sheet"),
    "updates": ("updates", "software update", "software updates", "the updates"),
    "activities": ("activities", "more activities"),
    "switcher": ("window switcher", "the window switcher", "switcher"),
    "welcome": ("welcome", "the welcome panel", "welcome panel"),
    "read": ("read panel", "the read panel"),
    "dictation": ("dictation panel", "the dictation panel"),
    "commands": ("voice commands", "the voice commands", "all commands", "the command list", "command list",
                 "list commands", "list the commands", "show all commands"),
}
PANEL_OF = {p: name for name, ps in PANELS.items() for p in ps}

SETTINGS_PAGES = {
    "bar": ("bar", "island", "top bar", "bar and island"),
    "clock": ("clock", "date", "clock and date", "time"),
    "notifs": ("notification", "notifications"),
    "assistant": ("assistant",),
    "motion": ("accessibility", "motion", "reduce motion"),
    "keyboard": ("keyboard", "keyboard layout", "input"),
    "shortcuts": ("shortcut", "shortcuts", "keybinding", "keybindings"),
    "pointer": ("mouse", "trackpad", "touchpad", "pointer"),
    "displays": ("display", "displays", "screen", "screens", "monitor", "monitors"),
    "island": ("island behaviour", "island behavior"),
    "dictation": ("dictation", "voice", "speech", "microphone"),
    "workspaces": ("workspace", "workspaces"),
    "power": ("power", "idle", "battery", "power and idle"),
    "saver": ("screensaver", "screen saver"),
    "time": ("reminders", "alarms", "reminders and alarms"),
    "clipboard": ("clipboard",),
    "updates": ("update", "updates", "software update"),
    "about": ("about",),
}
PAGE_OF = {p: name for name, ps in SETTINGS_PAGES.items() for p in ps}

OPEN = ("open up", "open the", "open", "launch the", "launch", "start up", "start the", "start", "fire up",
        "show me the", "show me", "show the", "show", "bring up the", "bring up", "pull up the", "pull up")
CLOSE_APP = ("close all", "close the", "close", "quit the", "quit", "exit")
NOT_APP = ("this", "it", "that", "window", "this window", "the window", "that window", "app", "this app", "tab",
           "the tab", "this tab", "everything", "all")
DIRS = {"left": "left", "right": "right", "up": "up", "down": "down", "above": "up", "below": "down"}
SCREEN_TO = {"next": "next", "previous": "previous", "prior": "previous", "other": "other", "another": "other",
             "left": "left", "right": "right", "left hand": "left", "right hand": "right", "leftmost": "left",
             "rightmost": "right", "laptop": "laptop", "laptop's": "laptop", "built in": "laptop",
             "internal": "laptop", "main": "main", "external": "external", "primary": "main", "big": "big",
             "large": "big", "larger": "big", "bigger": "big", "largest": "big", "biggest": "big"}
# What the recogniser writes for "monitor" before a number ("Monday workspace", "Pointer one").
SCREEN_SLIPS = ("monday", "pointer", "monitored", "moniter", "monitor's", "manitor", "minitor", "mentor",
                "monet", "monitors")
NUMBER_WORD = (r"(?:[0-9]{1,2}|one|won|two|to|too|three|tree|free|four|for|five|six|seven|eight|ate|nine|ten|"
               r"first|second|third|fourth|fifth|1st|2nd|3rd|4th|5th)")
# Words that are never a screen's maker name ("the next screen", "this screen", "a screen").
NOT_NAMED = {"this", "that", "the", "a", "my", "your", "whole", "full", "lock", "home", "new", "same", "each",
             "every", "all", "both", "one", "current", "active", "focused", "split", "touch", "screen", "monitor",
             "display", "workspace", "window", "blank", "off", "on", "share", "sharing", "secondary", "second",
             "it", "to", "of", "in", "at", "and"}


def screen_words(t: str) -> str:
    """'pointer one' -> 'monitor one': a slip for "monitor" only right before a number."""
    return re.sub(r"\b(?:%s)(?= (?:number )?%s\b)" % ("|".join(SCREEN_SLIPS), NUMBER_WORD), "monitor", t)


def _screen_target(words: str):
    """'the left screen' -> 'left'; 'monitor two' -> 2; 'the second screen' -> 2; 'the laptop' ->
    'laptop'; 'the acer monitor' -> 'named:acer'; None."""
    w = re.sub(r"^(?:on |to |onto )?(?:the |my |a )?", "", words.strip())
    w = re.sub(r"\b(%s) \1$" % SCREEN, r"\1", w)
    w = re.sub(r"^(%s (?:number )?)(%s) \2$" % (SCREEN, NUMBER_WORD), r"\1\2", w)
    w = re.sub(r"^(?P<a>[a-z]+)'s (?=%s)" % SCREEN, r"\g<a> ", w)
    if w in ("laptop", "laptop screen", "laptop display", "laptop monitor", "built in screen", "built in display"):
        return "laptop"
    m = re.fullmatch(r"(?P<a>[a-z' ]+?) (?:one|%s)" % SCREEN, w)
    if m and m.group("a") in SCREEN_TO and (w.endswith(("monitor", "screen", "display")) or m.group("a") == "other"):
        return SCREEN_TO[m.group("a")]
    m = re.fullmatch(r"%s (?:number )?%s" % (SCREEN, N), w)
    if m:
        return _num(m.group("n"), 1, 9)
    m = re.fullmatch(r"(?P<o>[a-z0-9]+) %s" % SCREEN, w)
    if m and m.group("o") in ORDINALS:
        return _num(m.group("o"), 1, 9)
    m = re.fullmatch(r"(?P<a>[a-z][a-z0-9]{1,15}) %s" % SCREEN, w)
    if m and m.group("a") not in NOT_NAMED and m.group("a") not in SCREEN_TO and not _num(m.group("a"), 0, 99):
        return "named:" + m.group("a")
    return None


def _workspace_target(words: str):
    w = re.sub(r"^(?:on |to |onto )?(?:the |my )?", "", words.strip())
    m = re.fullmatch(r"(?:workspace|desktop|space) (?:number )?%s" % N, w)
    if m:
        return _num(m.group("n"), 1, 10)
    m = re.fullmatch(r"(?P<o>[a-z0-9]+) (?:workspace|desktop)", w)
    if m and m.group("o") in ORDINALS:
        return _num(m.group("o"), 1, 10)
    return None


JOIN = ("on", "of", "in", "at", "and", "then", "for")


def _screen_and_workspace(words: str):
    """(n, screen) for a workspace and a screen said in either order, joined or not:
    "monitor 2 workspace 3", "workspace 3 on the laptop screen", "second monitor's workspace 3"."""
    toks = words.split()
    if not 3 <= len(toks) <= 9:
        return None
    for i in range(1, len(toks)):
        left, right = toks[:i], toks[i:]
        while right and right[0] in JOIN:
            right = right[1:]
        while left and left[-1] in JOIN:
            left = left[:-1]
        if not left or not right:
            continue
        a, b = " ".join(left), " ".join(right)
        n, screen = _workspace_target(a), _screen_target(b)
        if n and screen is not None:
            return n, screen
        n, screen = _workspace_target(b), _screen_target(re.sub(r"'s$", "", a))
        if n and screen is not None:
            return n, screen
    return None


def _times(t: str) -> tuple[str, int]:
    import shuush_command as g
    m = re.fullmatch(r"(?P<rest>.+?) (?:(?P<n>[a-z0-9]+) times|(?P<w>once|twice|thrice)|by (?P<b>[a-z0-9]+))", t)
    if not m:
        return t, 1
    if m.group("w"):
        return m.group("rest"), {"once": 1, "twice": 2, "thrice": 3}[m.group("w")]
    n = g.number(m.group("n") or m.group("b") or "", 1, 10)
    return (m.group("rest"), n) if n else (t, 0)


def _strip_the(s: str) -> str:
    s = s.strip()
    for a in ("the ", "a ", "an ", "my "):
        if s.startswith(a):
            return s[len(a):]
    return s


GO_SCREEN = r"(?:go to|switch to|jump to|take me to|show me|show|focus(?: on)?|open|go)"
MOVE = r"(?:move|send|put|throw|take)(?! me)"
THIS_WIN = r"(?: this| it| this window| the window| window| that| that window)?"


def parse(t: str) -> dict | None:
    t = screen_words(t)
    m = re.fullmatch(r"(?:%s )?(?P<s>.+)" % GO_SCREEN, t)
    if m and not re.match(MOVE + " ", t):
        both = _screen_and_workspace(m.group("s"))
        if both:
            return {"verb": "workspace_monitor", "n": both[0], "to": both[1]}
    m = re.fullmatch(r"%s%s (?:to|onto|on|over to) (?P<s>.+)" % (MOVE, THIS_WIN), t)
    if m:
        both = _screen_and_workspace(m.group("s"))
        if both:
            return {"verb": "move_workspace", "n": both[0], "stay": t.startswith(("send", "throw")), "to": both[1]}
    cider = t.endswith(" on cider")
    music = t.removesuffix(" on cider")
    if cider and music.startswith("place on "):
        music = "play song " + music[len("place on "):]
    if t == "next":
        return {"verb": "media", "op": "next"}
    if music in ("what's playing", "whats playing", "what is playing", "what song is this", "now playing"):
        return {"verb": "cider", "op": "now"}
    if music in ("like", "like this", "like this song", "like this track", "love this song"):
        return {"verb": "cider", "op": "like"}
    if cider:
        transport = FIXED.get(music, {})
        if transport.get("verb") == "media":
            return {"verb": "cider", "op": transport["op"]}
        if music in ("next", "previous"):
            return {"verb": "cider", "op": music}
        m = re.fullmatch(r"play (?:(?:the )?(song|artist|album) |(?:music |songs )?by )?(.{1,120})", music)
        if m:
            kind = m[1] or ("artist" if re.match(r"play (?:(?:music|songs) )?by ", music) else "")
            return {"verb": "cider", "op": "search", "kind": kind + "s" if kind else "any", "query": m[2]}
    if t in FIXED:
        return dict(FIXED[t])
    base, n = _times(t)
    if n:
        for op, ps in VOLUME.items():
            if base in ps:
                return {"verb": "volume", "op": op, "times": n}
        for op, ps in BRIGHT.items():
            if base in ps:
                return {"verb": "brightness", "op": op, "times": n}
        m = re.fullmatch(r"(?:volume|sound) (?P<op>up|down) (?P<n>[a-z0-9]+)", t)
        if m and _num(m.group("n"), 1, 10):
            return {"verb": "volume", "op": m.group("op"), "times": _num(m.group("n"), 1, 10)}

    m = re.fullmatch(r"(?:focus|go to|switch to|jump to|move to)?(?: the)? ?(?P<to>next|previous|prior|other) (?:%s|one)" % SCREEN, t)
    if m and (m.group("to") != "other" or not t.endswith(" one") or t.startswith(("focus", "go", "switch", "jump"))):
        return {"verb": "monitor", "to": SCREEN_TO[m.group("to")]}
    m = re.fullmatch(r"(?:%s )?(?P<s>.+)" % GO_SCREEN, t)
    if m and re.search(SCREEN + "|laptop", m.group("s")) and not re.match(MOVE + " ", t):
        to = _screen_target(m.group("s"))
        if to is not None:
            return {"verb": "monitor", "to": to}
    m = re.fullmatch(r"%s%s (?:to|onto|on|over to) (?P<s>.+)" % (MOVE, THIS_WIN), t)
    if m:
        s = m.group("s")
        if re.search(SCREEN + "|laptop", s):
            to = _screen_target(s)
            if to is not None:
                return {"verb": "move_monitor", "to": to}
        if s in ("the scratchpad", "scratchpad", "the scratch pad"):
            return {"verb": "window", "op": "scratchpad"}
        ws = _workspace_target(s)
        if ws is not None:
            return {"verb": "move_workspace", "n": ws, "stay": t.startswith(("send", "throw"))}
    m = re.fullmatch(r"(?:focus|go to|switch to|jump to|move focus) (?:the )?(?P<d>left|right|up|down|above|below)(?: window)?", t)
    if m:
        return {"verb": "focus_dir", "dir": DIRS[m.group("d")]}
    m = re.fullmatch(r"(?:focus )?(?:the )?(?:window )?(?P<d>left|right|above|below)(?: window)?", t)
    if m and t not in ("left", "right") and ("window" in t or t.startswith("focus")):
        return {"verb": "focus_dir", "dir": DIRS[m.group("d")]}
    m = re.fullmatch(r"(?:swap(?: it| this| this window)?(?: with the)?|move(?: it| this| this window| the window| window)) (?P<d>left|right|up|down)(?: window)?", t)
    if m:
        return {"verb": "swap", "dir": DIRS[m.group("d")]}

    for op, ps in VOLUME.items():
        if t in ps:
            return {"verb": "volume", "op": op, "times": 1}
    for op, ps in BRIGHT.items():
        if t in ps:
            return {"verb": "brightness", "op": op, "times": 1}

    m = re.fullmatch(r"(?:search the launcher for|search for|look up|find app|search) (?P<q>.+)", t)
    if m and set(m.group("q").split()) - {"the", "a", "an", "me", "it", "this", "that", "for", "to", "of", "my", "up"}:
        return {"verb": "search", "text": m.group("q")[:120]}

    m = re.fullmatch(r"(?P<p>.+?) (?:settings|preferences)", t)
    if m:
        page = _strip_the(re.sub(r"^(?:open|show|go to)(?: the)? ", "", m.group("p")))
        if page in PAGE_OF:
            return {"verb": "settings", "page": PAGE_OF[page]}
    m = re.fullmatch(r"(?:open|show|go to)(?: the)? (?P<p>.+)", t)
    if m:
        p = _strip_the(m.group("p"))
        if p in ("display", "displays", "screens", "monitors"):
            return {"verb": "settings", "page": "displays"}

    p = re.sub(r"\b(\w+?)s?'s\b", r"\1s", _strip_the(re.sub(r"^(?:show me|open up|open|show|go to|switch to) ", "", t)))
    if p in PANEL_OF and (p != t or len(p.split()) > 1 or p in ("agents", "usage", "calendar", "media", "cleanup",
                                                                  "meetings", "updates", "shortcuts", "themes")):
        return {"verb": "panel", "name": PANEL_OF[p]}

    m = re.fullmatch(r"(?:open |launch |start )?(?:a |another )?(?:new )(?P<a>.+?)(?: window)?", t)
    if m and (t.startswith(("new ", "open a new", "open another", "launch a new", "start a new", "another "))):
        a = m.group("a").strip()
        if a in ("terminal", "terminal window", "shell", "console"):
            return {"verb": "new", "name": "terminal"}
        if t.endswith(" window") and a and a not in NOT_APP:
            return {"verb": "new", "name": a}
    m = re.fullmatch(r"(?:another|one more) (?P<a>.+?) window", t)
    if m:
        return {"verb": "new", "name": m.group("a")}
    if t in ("new terminal", "a new terminal", "open a terminal", "open terminal", "open a new terminal",
             "another terminal", "new shell"):
        return {"verb": "new", "name": "terminal"}

    m = re.fullmatch(r"run (?P<d>.+)", t)
    if m:
        return {"verb": "run", "name": _strip_the(m.group("d"))}
    for head in CLOSE_APP:
        if t.startswith(head + " "):
            name = t[len(head) + 1:].strip()
            name = re.sub(r" (?:windows?|app)$", "", name)
            if name and name not in NOT_APP and not name.startswith(("this ", "the window", "that ")):
                return {"verb": "close_app", "name": name}
    for head in OPEN:
        if t.startswith(head + " "):
            name = _strip_the(t[len(head) + 1:])
            name = re.sub(r" (?:app|application|please)$", "", name)
            if name and name not in NOT_APP:
                return {"verb": "open", "name": name}
            break
    return None


PHRASES: dict[str, tuple[str, ...]] = {
    "desktop": tuple(FIXED) + VOLUME["up"] + VOLUME["down"] + BRIGHT["up"] + BRIGHT["down"] + tuple(PANEL_OF),
}

WORDS = (
    "monitor", "screen", "display", "move", "send", "put", "this", "window", "workspace", "desktop", "next",
    "previous", "other", "left", "right", "up", "down", "focus", "swap", "open", "launch", "start", "close",
    "quit", "run", "new", "another", "terminal", "settings", "search", "screenshot", "lock", "play", "pause",
    "track", "song", "skip", "volume", "louder", "quieter", "mute", "unmute", "mic", "microphone", "brightness",
    "brighter", "dimmer", "darker", "disturb", "fullscreen", "full", "maximise", "maximize", "float", "tile",
    "pin", "unpin", "centre", "center", "bigger", "smaller", "wider", "narrower", "taller", "shorter", "minimise",
    "minimize", "hide", "restore", "scratchpad", "back", "empty", "launcher", "notifications", "clipboard",
    "panel", "island", "wifi", "bluetooth", "sound", "agents", "usage", "system", "cleanup", "meetings", "media",
    "calendar", "power", "themes", "shortcuts", "updates", "region", "area", "everything",
)

TERMS = (
    "monitor", "monitor one", "monitor two", "laptop screen", "other monitor", "fullscreen", "maximise", "float this", "tile this", "pin this", "centre this", "minimise",
    "scratchpad", "launcher", "notifications", "clipboard", "screenshot", "Wi-Fi", "Bluetooth", "brightness",
    "volume", "mute", "microphone", "settings", "terminal", "track", "agents", "usage", "calendar",
)

GROUPS: list[tuple[str, list[tuple[str, str]]]] = [
    ("Screens", [
        ("next monitor · the other monitor · previous monitor", "Focus the next or previous screen"),
        ("monitor 2 · second screen · laptop screen · main screen · Acer screen",
         "Focus a screen: by number from the left (as the island shows them), the laptop, the external one, or its maker"),
        ("move this to monitor 2 · to the other screen", "Move the window to another screen"),
    ]),
    ("Workspaces", [
        ("workspace 4", "This screen’s workspace 4 (each screen has its own 1 to 10)"),
        ("monitor 2 workspace 3 · workspace 3 on the laptop screen", "That screen’s workspace 3, in either order"),
        ("move this to workspace 4", "Move the window there, and follow it"),
        ("move this to workspace 4 on the laptop screen", "Move the window to that screen’s workspace 4"),
        ("send this to workspace 4", "Move the window there, and stay here"),
        ("next workspace · previous workspace", "The workspace beside this one"),
        ("empty workspace", "The first empty workspace on this screen"),
        ("go back · last workspace", "The window, or the workspace, you were on before"),
    ]),
    ("Windows", [
        ("fullscreen · maximise", "Fill the screen, or the space between bar and gaps"),
        ("float this · tile this", "Float or tile the window"),
        ("pin this · unpin this", "Keep the window on every workspace"),
        ("centre this", "Centre the window"),
        ("bigger · smaller · wider · narrower · taller · shorter", "Resize the window"),
        ("focus left · focus right · focus up · focus down", "The window beside this one"),
        ("swap left · swap right", "Move the window that way"),
        ("minimise this · restore", "Hide the window, bring the last one back"),
        ("scratchpad · move this to the scratchpad", "Show the scratchpad, put the window in it"),
    ]),
    ("Apps", [
        ("open Firefox · launch Spotify", "Go to the app, or start it when it isn't open"),
        ("new terminal · new Zen window", "A new window"),
        ("close Spotify", "Close the app's window (asks first)"),
    ]),
    ("Shell", [
        ("open the launcher · search for …", "The launcher, with words in it if you say them"),
        ("notifications · clipboard", "Open them"),
        ("open settings · keyboard settings", "Settings, at a page"),
        ("open Wi-Fi · open Bluetooth · open sound · open displays", "Their controls"),
        ("open agents · usage · system · cleanup · meetings · media · calendar", "The island's panels"),
        ("close the panel", "Close what the island shows"),
        ("screenshot · screenshot this window · screenshot the screen · screenshot everything", "Capture"),
        ("lock the screen", "Lock"),
    ]),
    ("Media and hardware", [
        ("play · pause · next track · previous track", "Cider when configured, otherwise the current player"),
        ("play album Abbey Road on Cider · like this song · what’s playing", "Find music and control Cider"),
        ("volume up · volume down · mute · unmute", "Sound (add \"three times\" for more)"),
        ("mute the mic", "The microphone"),
        ("brightness up · brightness down", "The screen"),
        ("do not disturb · turn off do not disturb", "Notifications"),
    ]),
    ("Any shortcut", [
        ("run next wallpaper", "Any key bind, by what the shortcuts sheet calls it"),
        ("next wallpaper · mission control · emoji", "The description alone, when only one bind has it"),
    ]),
]
