"""Clean-room JSON catalog loaders, aspect/duration metadata, and domain-compatibility helpers."""
from __future__ import annotations

import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
_CACHE: dict[str, object] = {}

DIAL_FILES = {
    "camera": "dials/camera.json",
    "light": "dials/lighting.json",
    "lighting": "dials/lighting.json",
    "lens": "dials/optics.json",
    "optics": "dials/optics.json",
    "fx": "dials/fx.json",
    "style": "dials/styles.json",
    "styles": "dials/styles.json",
    "colour": "dials/colour.json",
    "place": "dials/places.json",
    "places": "dials/places.json",
    "wardrobe": "dials/wardrobe.json",
    "pose": "dials/poses.json",
    "poses": "dials/poses.json",
    "character": "dials/archetypes.json",
    "archetype": "dials/archetypes.json",
    "archetypes": "dials/archetypes.json",
    "tv_show": "dials/worlds.json",
    "world": "dials/worlds.json",
    "worlds": "dials/worlds.json",
    "talkstyle": "dials/talkstyle.json",
    "accent": "dials/accent.json",
    "ambience": "dials/ambience.json",
    "music": "dials/music.json",
    "era": "dials/era.json",
    "combat": "dials/combat.json",
    "explicit": "dials/explicit.json",
}

_COMPATIBLE_GROUPS = (
    {"bedroom", "sofa_lounge", "general"},
    {"wet_shower", "general"},
    {"wet_tub", "general"},
    {"wet_pool", "general"},
    {"office_desk", "general"},
    {"car_cabin", "general"},
    {"mirror_vanity", "bedroom", "general"},
    {"gym_sport", "general"},
    {"bdsm_dom", "bedroom", "general"},
    {"gloryhole", "general"},
    {"combat_action", "general"},
)


def _load_json(rel: str):
    path = os.path.join(DATA_DIR, rel)
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = 0.0
    hit = _CACHE.get(rel)
    if isinstance(hit, tuple) and hit[0] == mtime:
        return hit[1]
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    _CACHE[rel] = (mtime, data)
    return data


def clear_cache() -> None:
    _CACHE.clear()


def parse_multi_ids(val) -> list[str]:
    """Parse single ID, comma-separated IDs, or list into deduplicated non-empty IDs."""
    if not val:
        return []
    if isinstance(val, (list, tuple)):
        raw = [str(x or "").strip() for x in val]
    else:
        raw = [x.strip() for x in str(val).split(",")]
    out, seen = [], set()
    for x in raw:
        if not x or x.lower() == "none" or x in seen:
            continue
        seen.add(x)
        out.append(x)
    return out


def playbook_options() -> list[dict]:
    raw = _load_json("playbook.json")
    out = []
    for k, v in raw.items():
        title = v.get("title") or k.replace("_", " ").title()
        out.append({
            "id": k,
            "label": title,
            "group": "00 · Signature & Specialized" if k.startswith(("shibari_", "glass_", "bathtub_", "yacht_", "aftercare_", "office_")) else "Playbook Modules",
            "domain": v.get("domain") or "general",
            "aspect_best": v.get("aspect_best") or "either",
            "duration_best": v.get("duration_best") or "10-12 s",
            "title": title,
            "shooting": v.get("shooting") or "",
            "styling": v.get("styling") or "",
            "vocab": v.get("vocab") or "",
            "phrases": list(v.get("phrases") or []),
            "raw": v,
        })
    return out


def dial_options(name: str) -> list[dict]:
    key = str(name or "").strip().lower()
    if key in ("fetish", "playbook"):
        return playbook_options()
    if key == "cinema":
        return _load_json("dials/lighting.json").get("options", []) + _load_json("dials/optics.json").get("options", [])
    rel = DIAL_FILES.get(key)
    if not rel:
        return []
    return list(_load_json(rel).get("options", []))


def dial_option(name: str, oid: str) -> dict | None:
    oid = str(oid or "").strip()
    if not oid or oid == "none":
        return None
    for o in dial_options(name):
        if o.get("id") == oid:
            return o
    return None


def resolve_dial_opts(name: str, val) -> list[dict]:
    out = []
    for oid in parse_multi_ids(val):
        opt = dial_option(name, oid)
        if opt:
            out.append(opt)
    return out


def recommend_option_aspect(dial: str, opt: dict) -> dict:
    """Return {aspect_best, aspect_tip} cleanly from explicit metadata or framing semantics."""
    oid = str(opt.get("id") or "").lower()
    lbl = str(opt.get("label") or "").lower()
    rule = str(opt.get("rule") or "").lower()
    explicit_ab = str(opt.get("aspect_best") or "").strip()

    if explicit_ab in ("9:16", "16:9", "either"):
        ab = explicit_ab
    else:
        blob = f"{oid} {lbl} {rule}"
        if oid.startswith(("portrait_", "selfie_", "pov_")) or any(
            k in blob for k in ("vertical 9:16", "9:16", "vertical close", "pedestal", "elevator", "kneeling", "tilt up", "tilt down", "floor-to-face")
        ):
            ab = "9:16"
        elif oid.startswith(("ensemble_", "multi_pos_", "multi_orgy_", "multi_harem_", "combat_s1_s2_", "combat_goons_")) or opt.get("people", 0) >= 2 or any(
            k in blob for k in ("16:9", "widescreen", "horizontal", "two-shot", "side-by-side", "wide master", "pan left", "pan right", "truck left", "truck right")
        ):
            ab = "16:9"
        else:
            ab = "either"

    if ab == "9:16":
        tip = opt.get("aspect_tip") or "BEST FIT: 9:16 Portrait (vertical stacking, pedestal/tilt, or solo close framing)."
    elif ab == "16:9":
        tip = opt.get("aspect_tip") or "BEST FIT: 16:9 Landscape (widescreen two-shot, lateral travel, or side-profile depth)."
    else:
        tip = opt.get("aspect_tip") or "FLEXIBLE: Works cleanly in both 9:16 Portrait and 16:9 Landscape."
    return {"aspect_best": ab, "aspect_tip": tip}


_CAM_RX_POV = re.compile(
    r"\b(?:pov|first[- ]person|direct[- ]to[- ]camera|direct[- ]to[- ]lens|into\s+(?:the\s+)?lens|wink\s+over\s+lens|bodycam|helmet\s+visor|selfie|cock[- ]level|joi)\b",
    re.I,
)
_CAM_RX_MULTICUT = re.compile(
    r"\b(?:multi[_-]?(?:pos|angle|shot)|[2345][-_]?(?:cut|shot)s?|shot\s*/\s*reverse|match[- ]on[- ]action|montage\s+cuts?|hard[- ]cut|smash\s+cut|match[- ]cut|trilogy)\b",
    re.I,
)
_CAM_RX_MIRROR = re.compile(r"\b(?:mirror|vanity\s+mirror|glass\s+reflection|reflected\s+face)\b", re.I)
_CAM_RX_HIGH = re.compile(
    r"\b(?:top[- ]down|high[- ]angle|bird'?s[- ]eye|god'?s[- ]eye|look[- ]down|looking\s+down(?:\s+at)?|overhead\s+(?:descending|plunge|swing|top[- ]down|rotation|angle|shot|camera)|cctv|under[- ]desk|kneeling\s+below)\b",
    re.I,
)
_CAM_RX_LOW = re.compile(
    r"\b(?:low[- ]angle|low\s+three[- ]quarter|low\s+rear|worm'?s[- ]eye|pedestal\s+(?:up|rise)|boots[- ]to[- ]eyes|ankles[- ]to[- ]eyes|ankle[- ]height|looking\s+up|foot\s+worship|step\s+on|towering)\b",
    re.I,
)
_CAM_RX_ORBIT = re.compile(
    r"\b(?:orbit|360[- ]?degree|360°|180[- ]?degree|180°\s*(?:arc|orbit)|arc\s+shot|arc\s+left|arc\s+right|arc\s+around|sandevistan|bullet[- ]time|cypher|spiral\s+(?:orbit|descent|3axis))\b",
    re.I,
)
_CAM_RX_AERIAL = re.compile(r"\b(?:aerial|drone|fpv|skyward\s+ascent)\b", re.I)
_CAM_RX_HANDHELD = re.compile(
    r"\b(?:handheld|camcorder|hi8|vhs|home[- ]video|rear[- ]phone|phone\s+wobble|paparazzi|verite|found[- ]footage|crt\s+scanlines)\b",
    re.I,
)
_CAM_RX_TRACKING = re.compile(
    r"\b(?:tracking|steadicam|gimbal|corridor|pursuit|chasing|lead[- ]follow|whip[- ]pan|whip[- ]track|car_hood|car_chasing|walk\s+toward|lane\s+weave|parkour)\b",
    re.I,
)
_CAM_RX_CLOSE = re.compile(
    r"\b(?:extreme\s+close[- ]?up|\becu\b|\bmacro\b|close[- ]?up|closeup|ahegao|breath\s+fogging|condensation\s+on\s+the\s+camera\s+lens|85mm|105mm|135mm|shallow\s+depth|whisper|asmr|saliva|tears)\b",
    re.I,
)
_CAM_RX_CLOSE_MED = re.compile(
    r"\b(?:close[-/ ]medium|medium\s+close[- ]?up|medium\s+close|chest[- ]to[- ]hips|two[- ]shot|conversation|ots|over[- ]the[- ]shoulder|boxing|clinch|oral|titfuck|blowjob|deepthroat|missionary|cowgirl|doggy|straddle|scissoring|fingering|handjob|breast\s+press)\b",
    re.I,
)
_CAM_RX_MED_WIDE = re.compile(
    r"\b(?:medium[- ]wide|full[- ]body|full\s+body|full[- ]length|grappling|judo|katana|sword|gun[- ]fu|stunt|catsuit|evening\s+gown|kimono)\b",
    re.I,
)
_CAM_RX_WIDE = re.compile(
    r"\b(?:wide\s+shot|wide\s+master|widescreen|wide[- ]medium|establishing|extreme\s+wide|pullback|pull[- ]out|distant\s+wide|24mm|18mm|14mm|anamorphic|ensemble|v[- ]formation|1[- ]vs[- ]|goons|arena|courtyard|rooftop|skyline|penthouse|cathedral|palace|megacity)\b",
    re.I,
)
_CAM_RX_LOCKED = re.compile(r"\b(?:static|locked\s+tripod|tripod\s+pan|split[- ]diopter|vertical\s+stack|oner)\b", re.I)

_CAM_META = {
    "POV": ("handheld", "First-Person POV — Places lens at eye/chest level with direct-to-camera immersion. Try: Organic Handheld Follow, Chest-Height Wide Action POV, or Extended-Arm Selfie Follow (+ POV chip)."),
    "Close": ("dolly_push_to_ecu_eyes", "Close-Up / ECU — Tight framing keeps facial micro-expressions, eyes, lips, or fine contact details crisp. Try: Slow Intensity Push-In, Locked Tripod Close-Up, or Dolly Push In."),
    "Close-Med": ("action_follow_magnet", "Close-Medium — Chest-to-hips or OTS framing keeps contact, interaction, and reactions clear. Try: Action-Follow Magnet Cam, Over-the-Shoulder Conversation Angle, or Dolly Push In."),
    "Medium": ("push_in", "Medium Shot — Balanced waist-to-head framing for character posture, lighting, and room depth. Try: Dolly Push In, Shrinking-Radius Quarter-Orbit, or Organic Handheld Follow."),
    "Med-Wide": ("coverage_match_on_action", "Medium-Wide / Full-Body — Shows head-to-heel silhouette, stance, outfit lines, or full footwork. Try: Coverage Match-on-Action Cut, One-Take Steadicam Follow, or 16:9 Landscape Blocking."),
    "Wide": ("tripod_wide", "Wide / Establishing — Captures full environment scale, multi-subject spacing, or wide choreography. Try: Locked Tripod Wide Master, Dolly Pull Out, or 16:9 Landscape Widescreen Blocking."),
    "Low-Angle": ("low_angle_power_pedestal", "Low-Angle — Tilts upward to emphasize height, footwear, power, or towering stature. Try: Low-Angle Power Pedestal Up, Low-Angle Idol Pedestal Rise, or Low-Angle Ankle Tracking."),
    "High-Angle": ("top_down_push", "High-Angle / Top-Down — Looks down onto kneeling, bed, or floor staging for clean geometry. Try: Overhead Descending Push-In, Bird's-Eye Plunge, or Overhead Top-Down Slow Rotation."),
    "Tracking": ("cam_one_take_steadicam_corridor_follow", "Tracking / Gimbal — Moves cleanly with travel, choreography, or fast action beats. Try: One-Take Steadicam Follow, K-Pop Gimbal Push-Shake, or Fight Whip-Track Ultimate."),
    "Orbit": ("orbit_push", "Orbit / Arc — Circles 90–360° around the action for strong 3D parallax and dramatic reveals. Try: Shrinking-Radius Quarter-Orbit, Full 360-Degree Circular Arc Orbit, or Bullet-Time 180° Orbit."),
    "Handheld": ("handheld", "Handheld / Verité — Organic operator sway, breath, or retro camcorder texture for raw realism. Try: Organic Handheld Follow, Rear-Phone Handheld, or Handheld Camcorder."),
    "Multi-Cut": ("multi_angle_action_close", "Multi-Angle Cut — Structures 2–3 contrasting angles across one clip (wide/medium, tight contact, climax). Try: Multi-Angle Action Coverage, Multi-Position 3-Shot Cut, or Match-on-Action Cut."),
    "Mirror": ("mirror_over_shoulder_eye_lock", "Mirror Framing — Uses reflective glass to capture posture and facial expression together. Try: Over-Shoulder into Mirror Glass, Mirror Pan-Past Reveal, or Mirror Rack-Focus Pull."),
    "Locked": ("static_close", "Locked Tripod — Rock-steady framing with clean focus and minimal camera drift. Try: Locked Tripod Close-Up, Locked Tripod Wide Master, or Static Split-Diopter."),
    "Aerial": ("aerial_wide", "Aerial / Drone — Sweeping high-altitude perspective across skylines, rooftops, and wide terrain. Try: High Elevated Aerial Vista, Rising Rooftop Reveal Orbit, or Fast Banking FPV Glide."),
    "Dolly": ("push_in", "Dolly Move — Smooth physical track forward, back, or laterally for cinematic depth parallax."),
    "Zoom": ("slow_zoom_in", "Optical Zoom — Locked camera axis with smooth or snap focal-length punch."),
    "Crane": ("pullback_rise", "Crane / Pedestal — Vertical sweep rising or descending cleanly across the subject."),
}


def recommend_option_camera(dial: str, opt: dict) -> dict:
    """Return {camera_best, camera_tip, camera_rec_id} for any dial option across all 19 dropdowns."""
    dkey = str(dial or "").strip().lower()
    explicit_cb = str(opt.get("camera_best") or "").strip()
    explicit_ct = str(opt.get("camera_tip") or "").strip()
    explicit_rid = str(opt.get("camera_rec_id") or "").strip()

    oid = str(opt.get("id") or "").lower()
    lbl = str(opt.get("label") or "").lower()
    grp = str(opt.get("group") or "").lower()
    shooting = str(opt.get("shooting") or "").lower()
    rule = str(opt.get("rule") or opt.get("words") or opt.get("world") or "").lower()
    head = f"{oid} {lbl} {shooting} {rule[:180]}"
    full = f"{oid} {lbl} {grp} {shooting} {rule}"

    cb = explicit_cb
    if not cb:
        if dkey == "camera":
            for rx, tag in (
                (_CAM_RX_POV, "POV"),
                (_CAM_RX_MULTICUT, "Multi-Cut"),
                (_CAM_RX_AERIAL, "Aerial"),
                (_CAM_RX_ORBIT, "Orbit"),
                (_CAM_RX_MIRROR, "Mirror"),
                (_CAM_RX_HIGH, "High-Angle"),
                (_CAM_RX_LOW, "Low-Angle"),
                (_CAM_RX_HANDHELD, "Handheld"),
                (_CAM_RX_TRACKING, "Tracking"),
                (_CAM_RX_CLOSE, "Close"),
                (_CAM_RX_CLOSE_MED, "Close-Med"),
                (_CAM_RX_WIDE, "Wide"),
                (_CAM_RX_LOCKED, "Locked"),
            ):
                if rx.search(full):
                    cb = tag
                    break
            if not cb:
                if "dynamic cuts" in grp:
                    cb = "Multi-Cut"
                elif "dolly" in grp:
                    cb = "Dolly"
                elif "zoom" in grp:
                    cb = "Zoom"
                elif "crane" in grp:
                    cb = "Crane"
                elif "tracking" in grp:
                    cb = "Tracking"
                elif "handheld" in grp:
                    cb = "Handheld"
                elif "conversation" in grp:
                    cb = "Close-Med"
                elif "locked" in grp:
                    cb = "Locked"
                else:
                    cb = "Medium"
        elif dkey in ("explicit", "combat", "fetish"):
            for rx, tag in (
                (_CAM_RX_MULTICUT, "Multi-Cut"),
                (_CAM_RX_POV, "POV"),
                (_CAM_RX_MIRROR, "Mirror"),
                (_CAM_RX_HIGH, "High-Angle"),
                (_CAM_RX_LOW, "Low-Angle"),
                (_CAM_RX_ORBIT, "Orbit"),
                (_CAM_RX_HANDHELD, "Handheld"),
                (_CAM_RX_CLOSE, "Close"),
                (_CAM_RX_CLOSE_MED, "Close-Med"),
                (_CAM_RX_TRACKING, "Tracking"),
                (_CAM_RX_WIDE, "Wide"),
                (_CAM_RX_MED_WIDE, "Med-Wide"),
            ):
                if rx.search(head):
                    cb = tag
                    break
            if not cb:
                for rx, tag in (
                    (_CAM_RX_MULTICUT, "Multi-Cut"),
                    (_CAM_RX_POV, "POV"),
                    (_CAM_RX_ORBIT, "Orbit"),
                    (_CAM_RX_TRACKING, "Tracking"),
                    (_CAM_RX_CLOSE_MED, "Close-Med"),
                    (_CAM_RX_MED_WIDE, "Med-Wide"),
                ):
                    if rx.search(full):
                        cb = tag
                        break
            if not cb:
                cb = "Close-Med" if dkey == "explicit" else ("Med-Wide" if dkey == "combat" else "Medium")
        elif dkey == "pose":
            for rx, tag in (
                (_CAM_RX_MULTICUT, "Multi-Cut"),
                (_CAM_RX_POV, "POV"),
                (_CAM_RX_ORBIT, "Orbit"),
                (_CAM_RX_WIDE, "Wide"),
                (_CAM_RX_HIGH, "High-Angle"),
                (_CAM_RX_LOW, "Low-Angle"),
                (_CAM_RX_HANDHELD, "Handheld"),
                (_CAM_RX_CLOSE, "Close"),
                (_CAM_RX_CLOSE_MED, "Close-Med"),
                (_CAM_RX_MIRROR, "Mirror"),
                (_CAM_RX_MED_WIDE, "Med-Wide"),
                (_CAM_RX_TRACKING, "Tracking"),
            ):
                if rx.search(head):
                    cb = tag
                    break
            if not cb:
                if any(k in full for k in ("kpop", "k-pop", "hip-hop", "shuffle", "house", "street", "dance", "choreo")):
                    cb = "Tracking"
                else:
                    cb = "Med-Wide"
        elif dkey == "place":
            if _CAM_RX_MIRROR.search(head) or "dressing room" in head or "bathroom vanity" in head:
                cb = "Mirror"
            elif any(k in full for k in ("corridor", "hallway", "tunnel", "alley", "highway", "street", "crosswalk", "stairwell")):
                cb = "Tracking"
            elif any(k in full for k in ("car_cabin", "car interior", "limousine", "elevator", "shower", "stall", "cockpit", "closet", "phone booth", "motel", "small_urban")):
                cb = "Close-Med"
            elif _CAM_RX_WIDE.search(full) or any(k in full for k in ("stadium", "beach", "ocean", "pool", "forest", "dojo", "gym", "warehouse", "bar ", "lounge", "ballroom", "lobby", "bridge")):
                cb = "Wide"
            else:
                cb = "Medium"
        elif dkey == "wardrobe":
            head_wr = f"{oid} {lbl}"
            if any(k in head_wr for k in ("choker", "collar", "mask", "sunglasses", "earring", "lipstick", "blindfold")):
                cb = "Close"
            elif any(k in head_wr for k in ("stiletto", "heels", "boots", "stockings", "thigh-high", "garter", "fishnet")):
                cb = "Low-Angle"
            elif any(k in full for k in ("pulled aside", "displaced", "crotchless", "cupless", "lingerie", "thong", "bikini", "nude", "oiled", "wet_shower", "topless")):
                cb = "Close-Med"
            elif _CAM_RX_MED_WIDE.search(full) or any(k in full for k in ("gown", "dress", "tactical", "armor", "bodysuit", "sport", "cheerleader", "maid")):
                cb = "Med-Wide"
            else:
                cb = "Medium"
        elif dkey == "lens":
            for rx, tag in (
                (_CAM_RX_CLOSE, "Close"),
                (_CAM_RX_WIDE, "Wide"),
                (_CAM_RX_HIGH, "High-Angle"),
                (_CAM_RX_LOW, "Low-Angle"),
                (_CAM_RX_HANDHELD, "Handheld"),
                (_CAM_RX_CLOSE_MED, "Close-Med"),
                (_CAM_RX_MIRROR, "Mirror"),
                (_CAM_RX_TRACKING, "Tracking"),
                (_CAM_RX_LOCKED, "Locked"),
            ):
                if rx.search(full):
                    cb = tag
                    break
            if not cb:
                cb = "Medium"
        elif dkey == "light":
            if any(k in head for k in ("vanity", "mirror")):
                cb = "Mirror"
            elif any(k in full for k in ("ring_light", "ring light", "candle", "screen glow", "phone glow", "under-lit", "chiaroscuro", "beauty")):
                cb = "Close"
            elif any(k in full for k in ("laser", "concert", "headlight", "fog beam", "volumetric", "god ray", "streetlamp", "moonlight", "sunset", "golden hour")):
                cb = "Med-Wide"
            elif any(k in full for k in ("boudoir", "fireplace", "amber", "window")):
                cb = "Close-Med"
            else:
                cb = "Medium"
        elif dkey == "style":
            if _CAM_RX_HANDHELD.search(full):
                cb = "Handheld"
            elif "ring_light" in oid or "influencer" in oid or "selfie" in full:
                cb = "POV"
            elif any(k in full for k in ("boudoir", "glamour", "skin micro", "beauty", "porcelain")):
                cb = "Close-Med"
            elif any(k in full for k in ("sakuga", "anime", "action", "imax", "blockbuster", "cyberpunk", "hong kong")):
                cb = "Med-Wide"
            else:
                cb = "Medium"
        elif dkey == "fx":
            if any(k in full for k in ("lens", "breath", "condensation", "droplet", "bokeh", "eye")):
                cb = "Close"
            elif _CAM_RX_ORBIT.search(full):
                cb = "Orbit"
            elif _CAM_RX_HANDHELD.search(full):
                cb = "Handheld"
            elif any(k in full for k in ("fireball", "explosion", "shatter", "shockwave", "lightning", "storm", "rain")):
                cb = "Wide"
            else:
                cb = "Medium"
        elif dkey == "colour":
            if any(k in full for k in ("boudoir", "champagne", "skin", "honey", "velvet", "peach")):
                cb = "Close-Med"
            else:
                cb = "Medium"
        elif dkey == "character":
            if any(k in full for k in ("tactical", "assassin", "samurai", "knight", "warrior", "villain", "mafia", "boss")):
                cb = "Low-Angle"
            elif any(k in full for k in ("gravure", "idol", "k-drama", "glamour", "porcelain", "glass skin", "bombshell")):
                cb = "Close-Med"
            else:
                cb = "Medium"
        elif dkey == "tv_show":
            if any(k in full for k in ("gunfu", "gun-fu", "action", "cyberpunk", "mecha")):
                cb = "Tracking"
            elif any(k in full for k in ("idol", "gravure", "k-drama", "romance", "noir", "erotic")):
                cb = "Close-Med"
            elif any(k in full for k in ("period", "fantasy", "historical", "epic", "space")):
                cb = "Wide"
            else:
                cb = "Medium"
        elif dkey == "era":
            if _CAM_RX_HANDHELD.search(full) or "90s" in oid or "y2k" in oid:
                cb = "Handheld"
            elif any(k in full for k in ("1600s", "1000", "ancient", "medieval", "victorian", "edo", "heian", "regency", "belle")):
                cb = "Wide"
            elif any(k in full for k in ("2099", "future", "cyberpunk", "sci-fi")):
                cb = "Med-Wide"
            else:
                cb = "Medium"
        elif dkey in ("talkstyle", "accent"):
            if any(k in full for k in ("whisper", "purr", "asmr", "breathy", "sultry", "soft", "sob", "intimate")):
                cb = "Close"
            elif any(k in full for k in ("command", "speech", "shout", "announcer", "battle")):
                cb = "Medium"
            else:
                cb = "Close-Med"
        elif dkey == "ambience":
            if any(k in full for k in ("skin", "breath", "whisper", "sheets", "pillow", "shower", "bath")):
                cb = "Close-Med"
            elif any(k in full for k in ("arena", "stadium", "ocean", "storm", "thunder", "rain", "street", "city", "forest", "crowd", "nightclub")):
                cb = "Wide"
            elif any(k in full for k in ("train", "car", "jet", "subway")):
                cb = "Tracking"
            else:
                cb = "Medium"
        elif dkey == "music":
            m_bpm = re.search(r"(\d+)\s*bpm", full)
            bpm = int(m_bpm.group(1)) if m_bpm else 100
            if bpm >= 125 or any(k in full for k in ("rock", "phonk", "metal", "chase", "hyper", "dnb")):
                cb = "Tracking"
            elif bpm <= 82 or any(k in full for k in ("r&b", "lofi", "lo-fi", "sensual", "rhodes", "cello", "ambient", "slow")):
                cb = "Close-Med"
            else:
                cb = "Medium"
        else:
            cb = "Medium"

    rec_id, base_desc = _CAM_META.get(cb, ("push_in", "Medium Shot — Balanced framing for subject and environment."))
    if dkey == "combat" and cb == "POV":
        rec_id = "bodycam"
    elif dkey in ("pose", "style") and cb == "POV":
        rec_id = "selfie_arm"
    elif dkey == "explicit" and cb == "Multi-Cut":
        rec_id = "multi_position_3cut_intimate"
    elif dkey == "pose" and cb == "Multi-Cut":
        rec_id = "cam_viral_dutch_90roll_wipe_cuts"
    elif dkey == "pose" and cb == "Tracking":
        rec_id = "cam_kpop_inkigayo_ronin_hand_drop"
    elif dkey == "combat" and cb == "Tracking":
        rec_id = "cam_combat_kinetic_whip_zoom_ultimate"
    elif dkey == "combat" and cb == "Orbit":
        rec_id = "sandevistan_freeze_orbit_180"
    elif dkey in ("talkstyle", "accent") and cb == "Close-Med":
        rec_id = "ots_talk"
    elif dkey in ("talkstyle", "accent") and cb == "Close":
        rec_id = "static_close"
    elif dkey in ("light", "colour", "wardrobe", "place") and cb == "Close-Med":
        rec_id = "push_in"

    if explicit_rid:
        rec_id = explicit_rid

    if explicit_ct:
        tip = explicit_ct
    elif dkey == "camera":
        short_desc = base_desc.split(" Try:", 1)[0].strip()
        tip = f"🎥 SHOT TYPE: {short_desc}"
        rec_id = ""
    else:
        tip = f"📷 CAMERA: {base_desc}"

    out = {"camera_best": cb, "camera_tip": tip}
    if rec_id:
        out["camera_rec_id"] = rec_id
    return out


def recommend_option_duration(dial: str, opt: dict) -> dict:
    """Return {duration_best, duration_tip} so 10-12s vs 13-15s pacing is crystal clear in UI & writer."""
    db = str(opt.get("duration_best") or "").strip()
    dt = str(opt.get("duration_tip") or "").strip()
    if not db:
        if dial == "explicit":
            oid = str(opt.get("id") or "").lower()
            if oid.startswith(("multi_pos_", "multi_orgy_", "multi_harem_")):
                db = "13-15 s"
            elif oid.startswith("cont_"):
                db = "12-15 s"
            elif oid.startswith(("playful_", "joi_", "edging_", "solo_")):
                db = "6-10 s"
            else:
                db = "10-12 s"
        elif dial in ("combat", "camera"):
            db = "8-12 s"
        else:
            db = "8-12 s"
    return {"duration_best": db, "duration_tip": dt}


def domains_compatible(dom_a: str, dom_b: str) -> bool:
    a = str(dom_a or "general").strip().lower() or "general"
    b = str(dom_b or "general").strip().lower() or "general"
    if a == b or a == "general" or b == "general":
        return True
    return any(a in grp and b in grp for grp in _COMPATIBLE_GROUPS)


def check_domain_conflicts(flavors: dict | None) -> list[dict]:
    """Detect mismatched scene domains (e.g. wet_shower place + gym_sport wardrobe + wet_pool staging)."""
    flavors = flavors or {}
    active: list[tuple[str, dict]] = []
    for k in ("place", "wardrobe", "explicit", "fetish"):
        for opt in resolve_dial_opts(k, flavors.get(k)):
            dom = str(opt.get("domain") or "general").lower()
            if dom != "general":
                active.append((k, {"id": opt["id"], "label": opt["label"], "domain": dom}))
    if len(active) < 2:
        return []
    conflicts = []
    for i in range(len(active)):
        k1, o1 = active[i]
        for j in range(i + 1, len(active)):
            k2, o2 = active[j]
            if not domains_compatible(o1["domain"], o2["domain"]):
                conflicts.append({
                    "a": (k1, o1["id"], o1["domain"], o1["label"]),
                    "b": (k2, o2["id"], o2["domain"], o2["label"]),
                })
    return conflicts


def script_presets() -> list[dict]:
    raw = _load_json("scripts.json").get("scripts", [])
    return [
        {
            "id": s["id"],
            "label": s["label"],
            "group": s.get("group") or "SandTie Showcase",
            "preview": (s.get("script") or "")[:160],
        }
        for s in raw
    ]


def load_preset_script(preset_id: str) -> str:
    pid = str(preset_id or "").strip()
    for s in _load_json("scripts.json").get("scripts", []):
        if s.get("id") == pid:
            return str(s.get("script") or "")
    return ""


def knowledge_doc() -> dict:
    return dict(_load_json("knowledge.json"))


def dance_vocab_doc() -> dict:
    return dict(_load_json("dance_vocab.json"))


def _slim_ui_opts(dial: str, opts: list[dict]) -> list[dict]:
    out = []
    for o in opts:
        asp = recommend_option_aspect(dial, o)
        cam = recommend_option_camera(dial, o)
        dur = recommend_option_duration(dial, o) if dial in ("explicit", "combat", "camera", "pose", "fetish") else {"duration_best": "", "duration_tip": ""}
        item = {
            "id": o["id"],
            "label": o["label"],
            "group": o.get("group") or "",
            "domain": o.get("domain") or "general",
            "aspect_best": asp["aspect_best"],
            "aspect_tip": asp["aspect_tip"],
            "camera_best": cam["camera_best"],
            "camera_tip": cam["camera_tip"],
        }
        if cam.get("camera_rec_id"):
            item["camera_rec_id"] = cam["camera_rec_id"]
        if dur["duration_best"]:
            item["duration_best"] = dur["duration_best"]
        if dur["duration_tip"]:
            item["duration_tip"] = dur["duration_tip"]
        if o.get("multi_hop_only"):
            item["multi_hop_only"] = True
        if o.get("people"):
            item["people"] = o["people"]
        out.append(item)
    return out


def _static_ui_catalog() -> dict:
    hit = _CACHE.get("__static_ui_catalog__")
    if hit is not None:
        return hit  # type: ignore[return-value]
    cat = {
        "camera": _slim_ui_opts("camera", dial_options("camera")),
        "light": _slim_ui_opts("light", dial_options("light")),
        "lens": _slim_ui_opts("lens", dial_options("lens")),
        "fx": _slim_ui_opts("fx", dial_options("fx")),
        "style": _slim_ui_opts("style", dial_options("style")),
        "colour": _slim_ui_opts("colour", dial_options("colour")),
        "place": _slim_ui_opts("place", dial_options("place")),
        "wardrobe": _slim_ui_opts("wardrobe", dial_options("wardrobe")),
        "combat": _slim_ui_opts("combat", dial_options("combat")),
        "explicit": _slim_ui_opts("explicit", dial_options("explicit")),
        "fetish": _slim_ui_opts("fetish", dial_options("fetish")),
        "pose": _slim_ui_opts("pose", dial_options("pose")),
        "character": _slim_ui_opts("character", dial_options("character")),
        "tv_show": _slim_ui_opts("tv_show", dial_options("tv_show")),
        "era": _slim_ui_opts("era", dial_options("era")),
        "talkstyle": _slim_ui_opts("talkstyle", dial_options("talkstyle")),
        "accent": _slim_ui_opts("accent", dial_options("accent")),
        "ambience": _slim_ui_opts("ambience", dial_options("ambience")),
        "music": _slim_ui_opts("music", dial_options("music")),
        "scripts": script_presets(),
        "knowledge": knowledge_doc().get("know", {}),
    }
    _CACHE["__static_ui_catalog__"] = cat
    return cat


def ui_catalog() -> dict:
    from . import refs as _refs
    cat = dict(_static_ui_catalog())
    cat["ref_bank"] = _refs.load_ref_bank()
    return cat


DIRECTOR_VISION_DIALS = (
    "place", "style", "light", "lens", "colour", "camera", "ambience", "music", "fx", "era", "tv_show"
)


def _aspect_ok_for_opt(opt: dict, target_bucket: str) -> bool:
    if not target_bucket or target_bucket == "either":
        return True
    ab = str(opt.get("aspect_best") or "either").strip().lower()
    return ab in ("", "either", target_bucket)


def _people_ok_for_opt(opt: dict, n_subj: int) -> bool:
    ppl = int(opt.get("people") or 0)
    if ppl <= 0:
        return True
    if n_subj <= 1 and ppl >= 2:
        return False
    if n_subj >= 2 and ppl == 1:
        return False
    return True


def director_vision_candidates(
    *,
    brief: str = "",
    flavors: dict | None = None,
    locked_dials: dict | None = None,
    aspect_bucket: str = "either",
    n_subj: int = 1,
    per_dial_cap: int = 16,
) -> dict[str, list[dict]]:
    """Return domain-, aspect-, and cast-filtered top candidates per Director Vision dial."""
    flavors = dict(flavors or {})
    locked = dict(locked_dials or {})
    active_doms: set[str] = set()
    for dk in (*DIRECTOR_VISION_DIALS, "explicit", "combat", "pose", "wardrobe"):
        if flavors.get(dk):
            for opt in resolve_dial_opts(dk, flavors.get(dk)):
                d = str(opt.get("domain") or "").strip().lower()
                if d and d != "general":
                    active_doms.add(d)

    tokens = [
        t for t in re.findall(r"[a-z0-9]{3,}", str(brief or "").lower())
        if t not in {"the", "and", "with", "from", "into", "that", "this", "for", "are", "her", "his", "she", "him"}
    ]
    out: dict[str, list[dict]] = {}
    for dk in DIRECTOR_VISION_DIALS:
        if locked.get(dk):
            continue
        scored = []
        for opt in dial_options(dk):
            if not _aspect_ok_for_opt(opt, aspect_bucket):
                continue
            if not _people_ok_for_opt(opt, n_subj):
                continue
            od = str(opt.get("domain") or "general").strip().lower()
            if active_doms and od != "general" and not all(domains_compatible(od, ad) for ad in active_doms):
                continue
            hay = f"{opt.get('id', '')} {opt.get('label', '')} {opt.get('group', '')} {opt.get('rule', '')} {opt.get('world', '')}".lower()
            sc = 0.0
            if od in active_doms:
                sc += 3.0
            if str(opt.get("group") or "").startswith("00 "):
                sc += 0.6
            for tk in tokens:
                if tk in hay:
                    sc += 2.0
            scored.append((sc, opt))
        scored.sort(key=lambda x: x[0], reverse=True)
        # Keep top matches + a few diverse general picks so the LLM has breadth
        top = [o for _, o in scored[:per_dial_cap]]
        if len(top) < per_dial_cap:
            seen_ids = {o["id"] for o in top}
            for _, o in scored:
                if o["id"] not in seen_ids:
                    top.append(o)
                    seen_ids.add(o["id"])
                if len(top) >= per_dial_cap:
                    break
        out[dk] = top
    return out


def recommend_director_treatments(
    *,
    brief: str = "",
    flavors: dict | None = None,
    locked_dials: dict | None = None,
    aspect_bucket: str = "either",
    n_subj: int = 1,
) -> list[dict]:
    """Deterministic instant fallback returning 3 cohesive Director Treatments."""
    cands = director_vision_candidates(
        brief=brief,
        flavors=flavors,
        locked_dials=locked_dials,
        aspect_bucket=aspect_bucket,
        n_subj=n_subj,
        per_dial_cap=20,
    )
    archetype_profiles = [
        ("Grounded Cinema Realism", "Naturalistic 35mm lens, motivated practicals, and cohesive diegetic atmosphere.", ("35mm", "natural", "kodak", "practical", "indie", "a24", "diner", "espresso", "overcast")),
        ("Kinetic Neon / Stage Energy", "High-contrast stylized color, dynamic camera movement, and punchy musical drive.", ("neon", "kpop", "cyber", "strobe", "anamorphic", "electro", "hyper", "led", "tracking")),
        ("Moody Nocturne / Thriller", "Deep chiaroscuro contrast, atmospheric haze or rain, and slow-burn tension.", ("noir", "chiaroscuro", "candle", "rain", "moon", "thriller", "cello", "midnight", "bleach")),
    ]
    treatments = []
    for title, rationale, kws in archetype_profiles:
        picks: dict[str, str] = {}
        for dk, opts in cands.items():
            if not opts:
                continue
            best_opt = None
            best_sc = -1.0
            for idx, o in enumerate(opts):
                hay = f"{o.get('id', '')} {o.get('label', '')} {o.get('rule', '')} {o.get('world', '')}".lower()
                sc = sum(2.0 for kw in kws if kw in hay) + max(0.0, 1.0 - idx * 0.05)
                if sc > best_sc:
                    best_sc = sc
                    best_opt = o
            if best_opt and best_opt.get("id"):
                picks[dk] = str(best_opt["id"])
        if picks:
            treatments.append({
                "title": title,
                "rationale": rationale,
                "source": "heuristic",
                "dials": picks,
            })
    return treatments
