"""Studio's whole stylesheet: Libadwaita does the rest. A four-size type
scale, and the desktop's accent from kuwai's palette.json when there is one."""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import paths

TYPE_SCALE = """\
.t-caption { font-size: 11px; }
.t-body { font-size: 13px; }
.t-heading { font-size: 15px; font-weight: 600; }
.t-kpi { font-size: 22px; font-weight: 600; font-variant-numeric: tabular-nums; }
.t-num { font-variant-numeric: tabular-nums; }
.stage-bar { min-height: 8px; border-radius: 4px; }
.stage-bar > * { min-height: 8px; }
.stage-seg { background-color: alpha(var(--accent-bg-color), 0.9); }
.stage-seg.alt { background-color: alpha(var(--accent-bg-color), 0.45); }
.wf-track { min-height: 6px; border-radius: 3px; background-color: alpha(currentColor, 0.08); }
.wf-fill { min-height: 6px; border-radius: 3px; background-color: var(--accent-bg-color); }
.chip { padding: 2px 4px 2px 10px; border-radius: 999px; background-color: alpha(currentColor, 0.08); }
.inbox-active { background-color: alpha(var(--accent-bg-color), 0.12); border-radius: 8px; }
"""

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def _extract_palette(doc: object) -> dict:
    if not isinstance(doc, dict):
        return {}
    if doc.get("v") == 1 and isinstance(doc.get("colors"), dict):
        colors = doc["colors"]
        return {
            "accent": colors.get("accent") or "",
            "onAccent": colors.get("on_accent") or colors.get("onAccent") or "",
        }
    role = doc.get("role")
    return role if isinstance(role, dict) else {}


def read_palette(path: Path | None = None) -> dict:
    candidates = [path] if path is not None else paths.palette_candidates()
    for candidate in candidates:
        try:
            doc = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        role = _extract_palette(doc)
        if _HEX.match(str(role.get("accent") or "")):
            return role
    return {}


def accent_css(path: Path | None = None) -> str:
    """The palette's accent as Libadwaita's accent variables; nothing when
    there is no palette or its colours are not plain hex."""
    role = read_palette(path)
    accent, on = str(role.get("accent") or ""), str(role.get("onAccent") or "")
    if not _HEX.match(accent):
        return ""
    lines = [f"  --accent-bg-color: {accent};", f"  --accent-color: {accent};"]
    if _HEX.match(on):
        lines.append(f"  --accent-fg-color: {on};")
    return ":root {\n" + "\n".join(lines) + "\n}\n"


def css(path: Path | None = None) -> str:
    return accent_css(path) + TYPE_SCALE


CSS = TYPE_SCALE.encode()
