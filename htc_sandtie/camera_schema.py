"""Structured opening camera for the SandTie writer's JSON stage schema.

The model picks a shot size, an angle and up to two camera motions from fixed lists and
writes the set/light/wardrobe prose on its own (`setting`); code writes the camera sentence.
H3 predicts the resulting framing as the camera moves, so a motion is a DIRECTION only:
naming where it ends ("until her face fills the frame", "to reveal the city") makes H3
turn or cut early. With motions as an enum that sentence cannot be written at all.

Vocabulary: the H3 camera-motion terms (push/pull vs zoom, pan vs truck, tilt vs
pedestal, arc, tracking, POV, roll, shake, optional slow/fast).

Off by default (`STRUCTURED_CAMERA`) until it is proven on the user's nInfer server.
"""
from __future__ import annotations

import re
from typing import Any

STRUCTURED_CAMERA = True  # 12-20: on after the Muse Glimmer test (20/20 valid, 0 destinations vs 3/20 free text)

SHOT_SIZES: dict[str, str] = {
    "extreme close-up": "Extreme close-up",
    "close-up": "Close-up",
    "medium close-up": "Medium close-up",
    "medium shot": "Medium shot",
    "medium full shot": "Medium full shot",
    "full shot": "Full shot",
    "wide shot": "Wide shot",
    "extreme wide shot": "Extreme wide shot",
}

ANGLES: dict[str, str] = {
    "eye level": "at eye level",
    "low angle": "from a low angle",
    "high angle": "from a high angle",
    "overhead": "from directly overhead",
    "worm's-eye": "from a worm's-eye angle",
    "dutch angle": "on a dutch angle",
    "over-the-shoulder": "over the shoulder",
    "side profile": "in side profile",
    "from behind": "from behind",
}

# term -> (verb phrase, takes a speed adverb)
MOTIONS: dict[str, tuple[str, bool]] = {
    "static shot": ("the camera holds static", False),
    "push in": ("the camera pushes in", True),
    "pull out": ("the camera pulls out", True),
    "zoom in": ("the lens zooms in", True),
    "zoom out": ("the lens zooms out", True),
    "pan left": ("the camera pans left", True),
    "pan right": ("the camera pans right", True),
    "truck left": ("the camera trucks left", True),
    "truck right": ("the camera trucks right", True),
    "tilt up": ("the camera tilts up", True),
    "tilt down": ("the camera tilts down", True),
    "pedestal up": ("the camera pedestals up", True),
    "pedestal down": ("the camera pedestals down", True),
    "arc shot clockwise": ("the camera arcs clockwise around the action", True),
    "arc shot counterclockwise": ("the camera arcs counterclockwise around the action", True),
    "tracking shot": ("the camera tracks with the movement", True),
    "pov": ("point-of-view camera", False),
    "roll clockwise": ("the camera rolls clockwise", True),
    "roll counterclockwise": ("the camera rolls counterclockwise", True),
    "slight shake": ("with a slight handheld shake", False),
    "strong shake": ("with a strong handheld shake", False),
}
SPEEDS = {"": "", "slow": "slowly", "fast": "fast"}
_SHAKES = ("slight shake", "strong shake")

# What a camera sentence must never carry: where the move ends. Used to keep the
# renderer honest (tests) and to count guard hits on the free `setting` text.
DESTINATION_RE = re.compile(
    r"\b(?:until|till)\b|\bto\s+reveal\b|\brevealing\b|\bending\s+(?:on|in|at)\b|\blanding\s+on\b"
    r"|\bsettl(?:es|ing)\s+(?:on|into)\b|\bcomes?\s+to\s+rest\b|\bfills?\s+the\s+frame\b"
    r"|\bto\s+(?:a|an|the)\s+(?:extreme\s+)?(?:close[- ]up|wide|medium|full|overhead|profile)\b",
    re.I,
)
_CAMERA_VERB_RE = re.compile(
    r"\bcamera\b|\b(?:push(?:es)?|pull(?:s)?)\s+(?:in|out|back)\b|\bzoom(?:s|ing)?\b|\bpan(?:s|ning)?\b"
    r"|\btruck(?:s|ing)?\b|\btilt(?:s|ing)?\b|\bdolly\b|\bcrane\b|\borbit(?:s|ing)?\b",
    re.I,
)

STRUCT_KEYS = ("shot_size", "angle", "camera_motion")


def shot_properties() -> dict[str, Any]:
    """Schema properties replacing `opening_camera` in a shot object."""
    return {
        "shot_size": {"type": "string", "enum": list(SHOT_SIZES), "description": "Opening shot size."},
        "angle": {"type": "string", "enum": list(ANGLES), "description": "Opening camera angle."},
        "camera_motion": {
            "type": "array",
            "minItems": 1,
            "maxItems": 2,
            "description": "1-2 camera motions for this shot, direction only (H3 works out where the move "
                           "ends). 'static shot' alone for a locked camera; a shake can join one move.",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["move", "speed"],
                "properties": {
                    "move": {"type": "string", "enum": list(MOTIONS)},
                    "speed": {"type": "string", "enum": list(SPEEDS),
                              "description": "'' = normal; slow/fast only when it matters."},
                },
            },
        },
        "setting": {
            "type": "string",
            "description": "Set, light and displaced garments at the shot's start. No camera words, "
                           "no framing, no `[Shot N]` / `At MM:SS`.",
        },
    }


SHOT_REQUIRED = ["shot_n", "shot_size", "angle", "camera_motion", "setting", "beats"]
# Placeholders, not values: 12-20 live, an example naming "medium shot / eye level / push in"
# was copied into 14 of 20 answers.
SHAPE_HINT = ('"shot_size": "<shot_size enum>", "angle": "<angle enum>", '
              '"camera_motion": [{"move": "<move enum>", "speed": "<speed enum>"}], "setting": "..."')


def has_structured(sh_obj: Any) -> bool:
    return isinstance(sh_obj, dict) and any(k in sh_obj for k in STRUCT_KEYS)


def _motion_phrases(raw) -> list[str]:
    items = raw if isinstance(raw, list) else ([raw] if raw else [])
    picked: list[tuple[str, str]] = []
    for it in items:
        if isinstance(it, str):
            mv, sp = it, ""
        elif isinstance(it, dict):
            mv, sp = it.get("move", ""), it.get("speed", "")
        else:
            continue
        mv = str(mv or "").strip().lower()
        sp = str(sp or "").strip().lower()
        if mv in MOTIONS and (mv, sp) not in picked and mv not in [p[0] for p in picked]:
            picked.append((mv, sp if sp in SPEEDS else ""))
    if len(picked) > 1:
        picked = [p for p in picked if p[0] != "static shot"] or picked[:1]
    picked = picked[:2]
    moves = [p for p in picked if p[0] not in _SHAKES]
    shakes = [p for p in picked if p[0] in _SHAKES]
    out = []
    for mv, sp in moves:
        verb, takes_speed = MOTIONS[mv]
        phrase = f"{verb} {SPEEDS[sp]}".strip() if takes_speed and SPEEDS[sp] else verb
        if out:
            # a second move joins the first: "the camera tracks ... and pushes in slowly"
            # (12-20 live: joined with a bare space it read "... movement the camera pushes in")
            for subj in ("the camera ", "the lens "):
                if phrase.startswith(subj) and out[0].startswith(subj):
                    phrase = phrase[len(subj):]
                    break
            out[-1] = f"{out[-1]} and {phrase}"
            continue
        out.append(phrase)
    for mv, _ in shakes[:1]:
        out.append(MOTIONS[mv][0] if out else "handheld camera " + MOTIONS[mv][0])
    return out


def render_opening_camera(sh_obj: dict) -> str:
    """`[Shot N]` opening line from the structured fields; unknown values are dropped
    (never passed through as free text), so the camera part is always from the lists."""
    size = SHOT_SIZES.get(str(sh_obj.get("shot_size") or "").strip().lower(), "")
    angle = ANGLES.get(str(sh_obj.get("angle") or "").strip().lower(), "")
    head = " ".join(x for x in (size or "Framed", angle) if x) if (size or angle) else ""
    motion = " ".join(_motion_phrases(sh_obj.get("camera_motion")))
    cam = ", ".join(x for x in (head, motion) if x)
    setting = str(sh_obj.get("setting") or "").strip().rstrip(".;, ")
    if cam and setting:
        return f"{cam}; {setting}."
    return f"{cam}." if cam else (f"{setting}." if setting else "")


def setting_guard_hits(text: str) -> dict[str, int]:
    """Counts for layer-3 measurement: camera words / destinations that leaked into `setting`."""
    t = str(text or "")
    return {"camera_words": len(_CAMERA_VERB_RE.findall(t)), "destinations": len(DESTINATION_RE.findall(t))}


def patch_prompt_text(text: str) -> str:
    """Writer instructions and shape hints that name `opening_camera` -> the structured fields."""
    t = text.replace('"opening_camera": "..."', SHAPE_HINT)
    return t.replace("`opening_camera` without `[Shot N]`", "`shot_size` + `angle` + `camera_motion` (direction only) + `setting`") \
            .replace("`opening_camera` +", "`shot_size` + `angle` + `camera_motion` (direction only) + `setting` +")
