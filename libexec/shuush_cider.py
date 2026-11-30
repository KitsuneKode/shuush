"""Cider v2 on loopback. Search words and the app token stay out of argv and receipts."""
import http.client
import json
import os
import re
from pathlib import Path
from urllib.parse import urlencode

KINDS = ("songs", "albums", "artists")
CONTROLS = {"play": "playback/play", "pause": "playback/pause", "play_pause": "playback/toggle",
            "next": "playback/next", "previous": "playback/previous", "like": "library/now-playing/love"}


class Cider:
    def __init__(self):
        self.config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "sh.cider.genten/spa-config.yml"

    def token(self):
        """The app token Cider lists for "shuush", else its only one; "" when none is there."""
        try:
            import yaml
        except ImportError:
            return ""
        try:
            tokens = yaml.safe_load(self.config.read_text(encoding="utf-8"))["connectivity"].get("apiTokens") or []
            named = next((t for t in tokens if str(t.get("name")).lower() == "shuush"), None)
            return str((named or (tokens[0] if len(tokens) == 1 else {})).get("token") or "")
        except (OSError, KeyError, TypeError, ValueError, AttributeError, yaml.YAMLError):
            return ""

    def request(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", 10767, timeout=2)
        try:
            headers = {"Content-Type": "application/json"}
            token = self.token()
            if token:
                headers["apptoken"] = token
            conn.request(method, "/api/v2/" + path, json.dumps(body) if body is not None else None, headers)
            r = conn.getresponse()
            if r.status in (401, 403):
                raise ValueError("Allow Shuush in Cider’s connectivity settings")
            if r.status < 200 or r.status >= 300:
                raise ValueError("Cider couldn’t do that")
            data = json.loads(r.read(262145) or "{}")
            return data.get("data") if isinstance(data, dict) else None
        finally:
            conn.close()


def run(p, ctx, client):
    do, rt, take = ctx["do"], ctx["rt"], ctx["take"]
    cls = str(ctx["win"].get("class") or "")

    def receipt(result, say):
        return do.emit(result, take, cls, rt=rt, verb="cider", say=say)

    op = p["op"]
    try:
        if op == "search":
            kind, query = p["kind"], p["query"]
            kinds = KINDS if kind == "any" else (kind,)
            if any(k not in KINDS for k in kinds) or not 0 < len(query) <= 120:
                return receipt("not", "Which music?")
            params = {"types": ",".join(kinds), "term": query, "limit": 5}
            payload = client.request("GET", "amapi/search?" + urlencode(params))
            results = (payload or {}).get("results") or {}
            plans, labels, exact = [], [], []
            for kind in kinds:
                for item in (results.get(kind, {}).get("data") or [])[:5]:
                    item_id = str(item.get("id", ""))
                    if item.get("type") != kind or not re.fullmatch(r"[0-9]{1,24}", item_id):
                        continue
                    attr = item.get("attributes") or {}
                    name = str(attr.get("name") or "")
                    if not name:
                        continue
                    label = " · ".join(str(x) for x in (name, attr.get("artistName"), kind[:-1]) if x)[:90]
                    if name.casefold() == query.casefold():
                        exact.append(len(plans))
                    plans.append({"do": "cider_item", "kind": kind, "id": item_id, "class": cls, "verb": "cider"})
                    labels.append(label)
            if not plans:
                return receipt("not", "No match in Cider")
            if len(exact) == 1:
                return play(plans[exact[0]], client, receipt)
            indices = (exact or list(range(len(plans))))[:5]
            return do.ask(rt, take, cls, "Which one in Cider?", [plans[i] for i in indices],
                          options=[labels[i] for i in indices], verb="cider", voice=True)
        if op == "now":
            data = client.request("GET", "playback/now-playing") or {}
            title = " · ".join(str(data[k]) for k in ("name", "artistName") if data.get(k))
            return receipt("did" if title else "not", title[:100] or "Nothing playing in Cider")
        client.request("POST", CONTROLS[op], {})
        return receipt("did", {"play": "Playing", "pause": "Paused", "play_pause": "Play / pause",
                               "next": "Next track", "previous": "Previous track", "like": "Liked in Cider"}[op])
    except (ConnectionError, OSError, http.client.HTTPException):
        return receipt("failed", "Cider isn’t answering")
    except (KeyError, AttributeError, TypeError, ValueError) as exc:
        message = str(exc)
        return receipt("failed", message if message.startswith("Allow Shuush") else "Cider couldn’t do that")


def play(plan, client, receipt):
    kind, item_id = plan.get("kind"), str(plan.get("id") or "")
    if kind not in KINDS or not re.fullmatch(r"[0-9]{1,24}", item_id):
        return receipt("not", "No match in Cider")
    try:
        client.request("POST", "playback/play-item", {"type": kind, "id": item_id})
    except (OSError, ValueError, http.client.HTTPException):
        return receipt("failed", "Cider couldn’t play that")
    return receipt("did", "Playing in Cider")
