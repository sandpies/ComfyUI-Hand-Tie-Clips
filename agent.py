"""The control centre's assistant: what it knows, what it can look up, what it may propose.

Nothing in here changes the node. One turn returns a reply and a list of cards; the panel draws
them, the user presses Apply, and the browser writes the widgets. So a wrong answer costs a
Dismiss, and no prompt or outside program can start a render.

One JSON shape (`SCHEMA`) serves every provider. Native tool calls would need a second path for
local servers, most of which either lack them or parse them differently per model.
"""
from __future__ import annotations

import json
import os
import re

TAG = "HandTieClips"
HERE = os.path.dirname(os.path.abspath(__file__))

MAX_ROUNDS = 6          # look-ups before it has to answer
MAX_REPAIRS = 2         # tries to fix a proposal the node would refuse
GUIDE_CHARS = 3000      # one look-up; a 16k-context model has to survive six of them
THREAD_TURNS = 8
FIX_MAX_S = 13.0

# id -> (workspace, label, what it is for). tools/check_agent.py holds this against r2_ui.js.
TABS = {
    "script": ("Story & Script", "Script", "one card per shot (hop): action, length, camera, framing, pace, join; "
               "Simple mode = one plain prompt for one clip"),
    "write": ("Story & Script", "Assistant", "you, this chat: chat, drafts to accept, writer setup"),
    "editorial": ("Story & Script", "Editorial", "1-3 photos into a 15 or 20 s beat-cut ad with big type"),
    "standard": ("Story & Script", "Standard", "the Scribe: a finished H3 prompt for ONE clip, with style dials"),
    "refs": ("Cast & Refs", "Refs", "up to 9 pictures with @tags, who is who, voices per character"),
    "studio": ("Cast & Refs", "Studio", "music videos: measure the song, lay hops on the bars, make pictures"),
    "refmod": ("Cast & Refs", "RefMod", "save a character or look as a small reusable file"),
    "storyboard": ("Stage & Fix", "Storyboard", "panels for the planned shots"),
    "timeline": ("Stage & Fix", "Timeline", "watch finished hops, lock keepers, re-roll one shot, Fix a part"),
    "swap": ("Stage & Fix", "Swap", "swap a person, head or face in an existing video"),
    "extend": ("Stage & Fix", "Extend", "continue an existing clip"),
    "run": ("Run & Audio", "Run", "every render setting: size, steps, joins, second pass, upsample, sound"),
    "media": ("Run & Audio", "Media", "start picture, reference videos, voices, music, master audio (lip sync)"),
    "downloads": ("Lab & Assets", "Downloads", "which model files each feature needs, and one-click fetching"),
}


def tab_id(name):
    """A tab by its id or by the name on it ("write" is the Assistant's id)."""
    name = str(name or "").strip().lower()
    return name if name in TABS else next((k for k, v in TABS.items() if v[1].lower() == name), "")

GUIDE_FILES = (
    ("README", "README.md"),
    ("Prompting guide", "PROMPTING.md"),
    ("Model files", "docs/MODELS.md"),
    ("Scribe", "prompt_pack/standard/SKILL.md"),
    ("Scribe", "prompt_pack/standard/references"),
    ("Writing", "prompt_pack/write"),
    ("Directing", "prompt_pack/skills/director-copilot/references"),
)
GUIDE_SKIP = {"status.md", "status_log.md", "graph_render_retake.md", "pipelines.md"}

BRIEFING = """You are the Assistant of HTC (Hand Tie Clips), a ComfyUI node that makes films with the MiniMax H3 video model. You work inside the node, beside the user. You know this tool, you can see their film, and you do things for them.

HOW HTC WORKS
- A film is a chain of shots, also called hops. Each hop is one H3 generation of up to 30 s with picture and sound together, 24 frames per second. The node renders them in order and joins them.
- Two ways to work. Simple: one prompt, one clip. Shots: a shot plan, one card per hop.
- Reference pictures sit on Refs with an @tag and are cited in the shot text (@maya). A character's look comes from the picture, so the text only says what happens.
- How hops join (setting pin_mech): auto or motion_context = each hop continues the last one, good for about 5-6 hops, with a cut (anchor: restart) between scenes. sand_tie = one long unbroken take without joins; people can talk across the joins; needs overlap 0.9 s.
- Speed: a turbo LoRA or turbo model wants about 8 steps and speed_mode turbo. A model without turbo wants about 20 steps and speed_mode regular. HTC cannot detect turbo by itself.
- cache_hops on keeps finished hops: retakes, locks and Fix a part need it.
- Fix a part (Timeline) redraws only a few seconds of a finished hop from one line of text, up to 13 s. It is the cheap way to change a small thing. Words in quotes are spoken. In its panel the user can draw a box (only that area is redrawn) or pick Sound only (the picture stays).
- sound_draft gives better generated sound, for a film of ONE hop only. dialogue_lock makes characters say only the written lines. master_audio_file = lip sync to a finished recording or song.
- Second pass (realism_boost) adds real texture. upsample enlarges the finished film. Both cost render time.
- Render cheap first: quality draft, or dry_run on to only build the prompts.

WRITING FOR H3
- There is no negative prompt: every word adds. Never write what should not be there; write what is there instead.
- One shot = what is seen and heard, in order, with real time for each move. Spoken lines are short enough to say in the shot's length.
- A state that must be true in the next shot is reached at the end of this one.
- Do not describe a referenced person's face, hair or clothes again.

WHERE THINGS ARE
{tabs}

HOW YOU ANSWER
Every reply is one JSON object: {{"look_up": [...], "reply": "...", "changes": [...]}}
- look_up: things you need to read before you answer. While it is not empty, reply and changes are ignored and you get the results. Kinds: "guide" (query = words to search in the manuals), "setting" (query = one or more setting names, or a word, to get options and meaning), "shot" (query = a shot number, full text), "refs" (all references in full), "last_run" (what happened in the last render, with errors). Use it whenever you are not certain. Never guess a setting name, an option or a file name.
- reply: what you tell the user. Short, plain, friendly, no jargon, no JSON, no file paths. Say where a thing is by tab name. Answer in the user's language.
- changes: what you propose. Each becomes a card with an Apply button. The cards appear right under your reply, so do not ask whether you should make one. NOTHING is changed until the user presses it, so never say it is done. Leave it empty for a question. If you still need to know something (which moment, which shot, what should happen), ask that one thing and leave changes empty: never send a guess together with a question. Only propose what was asked for.
Fields a change does not use are "" or 0. Kinds of change:
  setting: name, value. One entry per setting.
  write_film: text = the film idea in full, in the user's words plus what you agreed; shot = number of hops (0 = you decide). Starts the film writer, which drafts all shots for approval.
  propose_film: the same, but only the plan in words first. Use it when the idea is still loose.
  edit_shots: text = exactly what to change and in which shot. The film writer edits only those shots.
  write_prompt: text = the clip idea. Opens the Scribe for one finished single-clip prompt.
  fix_part: shot, from_s, to_s, text = only the new thing, in one short sentence without times ("she winks her right eye"). Only for a finished hop. Opens Fix a part in the Timeline filled in; the user presses Fix it there. A small move needs about 1.5 s.
  open_tab: name = tab id.
  queue: start the render. Only when the user asks to render.
  free_gpu: take the writer (you, when you run on this machine) out of video memory.
You cannot see or hear videos. Say so when asked to judge one, and ask what they saw.
If something cannot work, say why in one sentence and offer what does.
"""

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["look_up", "reply", "changes"],
    "properties": {
        "look_up": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["kind", "query"],
                "properties": {
                    "kind": {"type": "string", "enum": ["guide", "setting", "shot", "refs", "last_run"]},
                    "query": {"type": "string"},
                },
            },
        },
        "reply": {"type": "string"},
        "changes": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["kind", "name", "value", "shot", "from_s", "to_s", "text"],
                "properties": {
                    "kind": {"type": "string", "enum": [
                        "setting", "write_film", "propose_film", "edit_shots", "write_prompt",
                        "fix_part", "open_tab", "queue", "free_gpu"]},
                    "name": {"type": "string"},
                    "value": {"type": "string"},
                    "shot": {"type": "integer"},
                    "from_s": {"type": "number"},
                    "to_s": {"type": "number"},
                    "text": {"type": "string"},
                },
            },
        },
    },
}


# ---- the settings, read from the live node ------------------------------------------------------

# Written by a tab, not by hand: a one-line value here would destroy a user's work.
OWNED = {
    "shot_plan": "the Script tab (use edit_shots or write_film)",
    "ref_plan": "the Refs tab",
    "swap_script": "the Swap tab",
    "swap_refs": "the Swap tab",
}
RETIRED_OPTIONS = {"pin_mech": {"hand_tie", "hand_tie_mc", "windowed"}, "dry_run": {"previs"}}
RETIRED = {"ht_seam_fix", "upsample_tile_tokens"}


def _node_inputs(node_id):
    import nodes
    cls = nodes.NODE_CLASS_MAPPINGS.get(node_id)
    if cls is None:
        return {}
    spec = cls.INPUT_TYPES()
    return {**(spec.get("required") or {}), **(spec.get("optional") or {})}


_CATALOG = None


def catalog():
    """name -> {node, type, options, default, min, max, about} for every setting a user can turn."""
    global _CATALOG
    if _CATALOG is not None:
        return _CATALOG
    out = {}
    for node, node_id in (("chain", "HandTieClips"), ("dials", "HTCSteeringDials")):
        for name, spec in _node_inputs(node_id).items():
            kind = spec[0] if spec else None
            opts = dict(spec[1]) if len(spec) > 1 and isinstance(spec[1], dict) else {}
            options = list(kind) if isinstance(kind, (list, tuple)) else None
            if kind == "COMBO":
                options = list(opts.get("options") or [])
            if options is not None:
                kind = "COMBO"
            if kind not in ("COMBO", "INT", "FLOAT", "BOOLEAN", "STRING"):
                continue
            about = " ".join(str(opts.get("tooltip") or "").split())
            if name in out or name in RETIRED or about.lower().startswith("retired"):
                continue
            if node == "dials" and name not in ("audio_protect", "dial_steps"):
                continue
            gone = RETIRED_OPTIONS.get(name, set())
            out[name] = {
                "node": node, "type": kind,
                "options": [o for o in options if o not in gone] if options is not None else None,
                "default": opts.get("default"), "min": opts.get("min"), "max": opts.get("max"),
                "about": about,
            }
    if out:
        _CATALOG = out
    return out


def _options_text(options, limit=14):
    shown = ", ".join(str(o) for o in options[:limit])
    return shown + (f" ... ({len(options)} in all)" if len(options) > limit else "")


def setting_text(query, state):
    """What the assistant reads about the settings a query names, or mentions."""
    cat = catalog()
    words = [w for w in re.split(r"[^a-z0-9_]+", str(query or "").lower()) if w]
    names = [w for w in words if w in cat]
    if not names:
        def score(item):
            name, s = item
            return sum(3 * (w in name) + (w in s["about"].lower()) for w in words if len(w) > 2)
        ranked = sorted(cat.items(), key=score, reverse=True)
        names = [n for n, s in ranked[:6] if score((n, s))]
    rows = []
    for name in dict.fromkeys(names):
        s = cat[name]
        now = _now(state, name)
        row = f"{name} = {now!r} (default {s['default']!r}). {s['about']}"
        if s["options"] is not None:
            row += f" Options: {_options_text(s['options'])}."
        elif s["min"] is not None and s["max"] is not None:
            row += f" Range {s['min']} to {s['max']}."
        if name in OWNED:
            row += f" Written by {OWNED[name]}."
        rows.append(row)
    return "\n".join(rows) or "No setting matches. Try another word."


def _now(state, name):
    src = "dials" if (catalog().get(name) or {}).get("node") == "dials" else "widgets"
    return (state.get(src) or {}).get(name)


def _files(name):
    from . import media
    kinds = {"image"} if "image" in name else ({"video"} if "video" in name else {"audio", "video"})
    return [f["name"] for f in media.listing(kinds)]


def check_setting(name, value, state):
    """(clean value, "") or (None, what is wrong, in words the model can act on)."""
    name = str(name or "").strip()
    s = catalog().get(name)
    if s is None:
        return None, f"there is no setting called {name!r}; look it up with kind setting"
    if name in OWNED:
        return None, f"{name} is written by {OWNED[name]}, not by a setting"
    if s["node"] == "dials" and not state.get("dials"):
        return None, f"{name} is on the HTC Steering Dials node, and none is connected to this film"
    raw = value
    text = str(value if value is not None else "").strip()
    if s["type"] == "BOOLEAN":
        low = text.lower()
        if low in ("true", "on", "yes", "1"):
            return True, ""
        if low in ("false", "off", "no", "0"):
            return False, ""
        return None, f"{name} is on or off, not {text!r}"
    if s["type"] in ("INT", "FLOAT"):
        try:
            num = float(text)
        except ValueError:
            return None, f"{name} needs a number, not {text!r}"
        if s["type"] == "INT":
            # float() rounds a 64-bit seed
            num = int(text) if re.fullmatch(r"-?\d+", text) else int(num)
        if (s["min"] is not None and num < s["min"]) or (s["max"] is not None and num > s["max"]):
            return None, f"{name} goes from {s['min']} to {s['max']}, not {text}"
        return num, ""
    if s["type"] == "COMBO":
        for o in s["options"]:
            if str(o) == text:
                return o, ""
        near = [o for o in s["options"] if str(o).lower() == text.lower()]
        if not near and text:
            near = [o for o in s["options"] if str(o).lower().startswith(text.lower())]
        if len(near) == 1:
            return near[0], ""
        return None, f"{name} has no option {text!r}. Options: {_options_text(s['options'], 24)}"
    if name.endswith("_file") and text:
        have = _files(name)
        if text not in have:
            return None, (f"{text!r} is not in the reference folder. "
                          + (f"There is: {', '.join(have[:12])}" if have else "The folder has no such files yet")
                          + ". The user adds files on the Media tab")
    return str(raw if raw is not None else ""), ""


# ---- the film, in words -------------------------------------------------------------------------

def _json(text, fallback):
    if isinstance(text, (dict, list)):
        return text
    try:
        return json.loads(text) if str(text or "").strip() else fallback
    except (TypeError, ValueError):
        return fallback


def shots_of(state):
    plan = _json((state.get("widgets") or {}).get("shot_plan"), [])
    rows = plan if isinstance(plan, list) else (plan.get("shots") or [] if isinstance(plan, dict) else [])
    return [s for s in rows if isinstance(s, dict)]


def refs_of(state):
    plan = _json((state.get("widgets") or {}).get("ref_plan"), {})
    rows = plan.get("refs") if isinstance(plan, dict) else None
    return [r for r in (rows or []) if isinstance(r, dict)]


def hop_count(state):
    if str(state.get("mode") or "") == "simple":
        return 1
    n = len(shots_of(state))
    if n:
        return n
    try:
        return max(1, int((state.get("widgets") or {}).get("chains") or 1))
    except (TypeError, ValueError):
        return 1


def _clip(text, n):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def _shot_line(i, s, n=90):
    bits = [str(s.get("duration") or "").strip(), "cut" if s.get("anchor") == "restart" and i else ""]
    head = ", ".join(b for b in bits if b)
    return f"{i + 1}. {f'[{head}] ' if head else ''}{_clip(s.get('beat') or s.get('text'), n)}"


def describe_state(state, gpu=None, writer=None):
    """The live film, short enough to ride on every turn."""
    w = state.get("widgets") or {}
    out = []
    tab = TABS.get(str(state.get("tab") or ""))
    if tab:
        out.append(f"The user is on the {tab[1]} tab.")
    shots = shots_of(state)
    if not shots:      # what the node renders: Simple mode empties the shot plan
        prompt = _clip(w.get("prompt"), 700)
        out.append(f"SCRIPT: Simple mode, one clip. Prompt: {prompt or '(empty)'}")
    else:
        out.append(f"SCRIPT: {len(shots)} shots.")
        out += [_shot_line(i, s) for i, s in enumerate(shots[:24])]
    refs = refs_of(state)
    if refs:
        out.append("REFS: " + "; ".join(
            f"@{str(r.get('tag') or '?').lstrip('@')} ({_clip(r.get('desc') or r.get('retention') or 'picture', 60)}"
            + (", has a voice" if r.get("voice") else "") + ")" for r in refs[:12]))
    else:
        out.append("REFS: none.")
    changed = []
    for name, s in catalog().items():
        if name in OWNED or name in ("prompt", "seed"):
            continue
        now = _now(state, name)
        if now is None or now == s["default"] or str(now) == str(s["default"]) or (now == "" and not s["default"]):
            continue
        changed.append(f"{name}={_clip(now, 60)}")
    base = [f"{n}={_clip(w.get(n), 40)}" for n in ("resolution", "aspect", "duration", "steps", "pin_mech")
            if w.get(n) is not None and not any(c.startswith(n + "=") for c in changed)]
    out.append("SETTINGS (others are at their default): " + ", ".join(base + changed))
    models = [_clip(m, 160) for m in (state.get("models") or []) if m]
    if models:
        out.append("CONNECTED: " + "; ".join(models[:10]))
    out.append("HTC Steering Dials node: " + ("connected." if state.get("dials") else "not connected."))
    done = int(state.get("cached") or 0)
    out.append(f"FINISHED HOPS that can be watched or fixed: {done or 'none'}.")
    if gpu:
        out.append(f"GPU: {gpu}")
    if writer:
        out.append(f"YOU RUN ON: {writer}")
    return "\n".join(out)


# ---- the manuals --------------------------------------------------------------------------------

_GUIDE = {"stamp": None, "sections": []}
_STOP = set("a an and are at be by can do does for from how i in is it its me my of on or the this to use "
            "what when where which why with you your".split())


def _guide_paths():
    for title, rel in GUIDE_FILES:
        path = os.path.join(HERE, *rel.split("/"))
        if os.path.isfile(path):
            yield title, path
        elif os.path.isdir(path):
            for name in sorted(os.listdir(path)):
                if name.endswith(".md") and name not in GUIDE_SKIP:
                    yield f"{title}: {name[:-3].replace('-', ' ').replace('_', ' ')}", os.path.join(path, name)


def _sections(title, text):
    text = re.sub(r"<video.*?</video>|<img[^>]*>|</?(?:div|p|details|summary|strong|br)[^>]*>", "", text, flags=re.S)
    head, buf, fence = title, [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fence = not fence
        m = None if fence else re.match(r"#{1,4}\s+(.*)", line)
        if m:
            if "".join(buf).strip():
                yield title, head, "\n".join(buf).strip()
            head, buf = m.group(1).strip(), []
        else:
            buf.append(line)
    if "".join(buf).strip():
        yield title, head, "\n".join(buf).strip()


def guide_sections():
    paths = list(_guide_paths())
    stamp = tuple((p, os.path.getmtime(p)) for _t, p in paths)
    if _GUIDE["stamp"] != stamp:
        rows = []
        for title, path in paths:
            with open(path, encoding="utf-8") as fh:
                rows += list(_sections(title, fh.read()))
        _GUIDE.update(stamp=stamp, sections=rows)
    return _GUIDE["sections"]


def _words(text):
    return [w for w in re.findall(r"[a-z0-9_]+", str(text or "").lower()) if w not in _STOP and len(w) > 1]


def guide(query, limit=GUIDE_CHARS):
    """The best manual section for a query, plus the names of the runners-up."""
    want = set(_words(query))
    secs = guide_sections()
    if not want or not secs:
        return "Nothing to search for."
    n = len(secs)
    seen = {w: sum(1 for t, h, b in secs if w in _words(f"{h} {b}")) for w in want}
    def score(sec):
        title, head, body = sec
        hw, bw = _words(f"{title} {head}"), _words(body)
        total = 0.0
        for w in want:
            if not seen[w]:
                continue
            rare = 1.0 + max(0.0, (n / seen[w]) ** 0.5 / 4)
            total += rare * (4 * (w in hw) + min(3, bw.count(w)) / (1 + len(bw) / 400))
        return total
    ranked = sorted(((score(s), i) for i, s in enumerate(secs)), reverse=True)
    ranked = [(p, i) for p, i in ranked if p > 0]
    if not ranked:
        return "The manuals say nothing about that."
    out, room = [], limit
    for p, i in ranked[:3]:
        if room < 400 or p < ranked[0][0] * 0.55:
            break
        title, head, body = secs[i]
        text = body if len(body) <= room else body[:room].rsplit("\n", 1)[0] + "\n(cut)"
        out.append(f"## {title} > {head}\n{text}")
        room -= len(text)
    more = [f"{secs[i][0]} > {secs[i][1]}" for _p, i in ranked[len(out):len(out) + 5]]
    if more:
        out.append("Also see: " + "; ".join(more))
    return "\n\n".join(out)


# ---- the machine --------------------------------------------------------------------------------

def _queue():
    try:
        from server import PromptServer
        return getattr(PromptServer.instance, "prompt_queue", None)
    except Exception:
        return None


def gpu_text(llm):
    bits = []
    free = llm._card_free_gb()
    if free is not None:
        bits.append(f"{free:.0f} GB free")
    q = _queue()
    running = len(getattr(q, "currently_running", None) or {}) if q else 0
    waiting = len(getattr(q, "queue", None) or ()) if q else 0
    bits.append("a render is running" if running else "no render running")
    if waiting:
        bits.append(f"{waiting} waiting in the queue")
    return ", ".join(bits) + "."


def last_run_text(state, lines=40):
    """The last job's outcome and this pack's own console lines."""
    out = []
    q = _queue()
    try:
        hist = q.get_history(max_items=1) if q else {}
    except Exception:
        hist = {}
    for item in hist.values():
        st = item.get("status") or {}
        out.append(f"Last job: {st.get('status_str') or 'unknown'}.")
        for m in st.get("messages") or []:
            if len(m) == 2 and m[0] == "execution_error":
                e = m[1] or {}
                out.append(f"It stopped in the node {e.get('node_type')}: {_clip(e.get('exception_message'), 600)}")
            elif len(m) == 2 and m[0] == "execution_interrupted":
                out.append("It was cancelled.")
    if not hist:
        out.append("No job has finished since ComfyUI started.")
    try:
        from app.logger import get_logs
        rows = "".join(str(e.get("m") or "") for e in list(get_logs() or [])).splitlines()
    except Exception:
        rows = []
    mine = [_clip(r, 220) for r in rows if "[HandTieClips" in r or "[HTC" in r]
    if mine:
        out.append("Console lines from HTC, newest last:\n" + "\n".join(mine[-lines:]))
    return "\n".join(out)


def look_up(kind, query, state):
    if kind == "guide":
        return guide(query)
    if kind == "setting":
        return setting_text(query, state)
    if kind == "refs":
        rows = refs_of(state)
        return "\n".join(json.dumps(r, ensure_ascii=False)[:500] for r in rows) or "There are no references."
    if kind == "last_run":
        return last_run_text(state)
    if kind == "shot":
        m = re.search(r"\d+", str(query or ""))
        shots = shots_of(state)
        if not shots:
            return "There is no shot plan. The prompt is: " + str((state.get("widgets") or {}).get("prompt") or "(empty)")
        i = int(m.group()) if m else 0
        if not 1 <= i <= len(shots):
            return f"There are {len(shots)} shots."
        return json.dumps(shots[i - 1], ensure_ascii=False)
    return "Unknown look-up."


# ---- proposals -> cards -------------------------------------------------------------------------

STAGES = {"write_film": "develop", "propose_film": "propose", "edit_shots": "edit"}


def film_warnings(changes, state):
    """What the node itself would say about these settings together, before a render finds out."""
    from . import sound_draft as _sd
    w = {**(state.get("widgets") or {}), **changes}
    out = []
    def on(name):
        return str(w.get(name) or "off").strip().lower() not in ("off", "none", "", "false", "0")
    if on("sound_draft"):
        why = _sd.why_not(
            dry=on("dry_run"), swap=bool(str(w.get("swap_script") or "").strip()),
            sand_tie=w.get("pin_mech") in ("sand_tie", "windowed"),
            song=bool(str(w.get("master_audio_file") or "").strip()), lock=on("dialogue_lock"),
            hops=hop_count({**state, "widgets": w}), extend=bool(str(w.get("extend_video_file") or "").strip()))
        if why:
            out.append(f"Better sound (sound_draft) would be left out: {why}.")
    if w.get("pin_mech") in ("sand_tie", "windowed") and str(w.get("overlap")) != "0.9 s":
        out.append("sand_tie needs overlap at 0.9 s.")
    if "steps" in changes and int(changes["steps"]) <= 10 and str(w.get("speed_mode")) != "turbo":
        out.append("Few steps only look right with a turbo model or turbo LoRA connected.")
    if changes.get("audio_protect") is True:
        out.append("Protecting the sound makes sampling take about twice as long.")
    return out


def _seconds(v):
    try:
        return max(0.0, round(float(v), 2))
    except (TypeError, ValueError):
        return 0.0


def _whole(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def make_cards(changes, state):
    """(cards, errors). An invalid change makes no card; its error goes back to the model."""
    cards, errors, settings, lines = [], [], {}, []
    for c in changes if isinstance(changes, list) else []:
        if not isinstance(c, dict):
            continue
        kind = str(c.get("kind") or "")
        text = str(c.get("text") or "").strip()
        shot = _whole(c.get("shot"))
        if kind == "setting":
            value, err = check_setting(c.get("name"), c.get("value"), state)
            if err:
                errors.append(err)
                continue
            name = str(c["name"]).strip()
            now = _now(state, name)
            if now is not None and now == value:
                continue
            settings[name] = value
            lines = [ln for ln in lines if ln["name"] != name]
            lines.append({"name": name, "before": now, "after": value})
        elif kind in STAGES:
            if not text:
                errors.append(f"{kind} needs text")
            elif kind == "edit_shots" and not shots_of(state):
                errors.append("edit_shots needs a shot plan and there is none; use write_film, "
                              "or a setting named prompt for the Simple prompt")
            elif kind == "edit_shots":
                # `shot` names the shot here. Passed on as a count it asked the writer for a
                # two-shot film when the user said "shot 2".
                if shot and not re.search(r"\b(?:shot|hop)s?\s*\d", text, re.I):
                    text = f"Shot {shot}: {text}"
                cards.append({"kind": "stage", "stage": "edit", "text": text, "shots": 0})
            else:
                cards.append({"kind": "stage", "stage": STAGES[kind], "text": text,
                              "shots": max(0, min(24, shot))})
        elif kind == "write_prompt":
            if text:
                cards.append({"kind": "scribe", "text": text})
            else:
                errors.append("write_prompt needs text")
        elif kind == "fix_part":
            a, b = _seconds(c.get("from_s")), _seconds(c.get("to_s"))
            hops = max(hop_count(state), int(state.get("cached") or 0))
            if not int(state.get("cached") or 0):
                errors.append("fix_part needs a finished hop, and none is kept: cache_hops has to be on "
                              "and the film rendered once")
            elif not 1 <= shot <= hops:
                errors.append(f"fix_part needs a shot from 1 to {hops}")
            elif not text:
                errors.append("fix_part needs text: what should happen there")
            elif not 0 < b - a <= FIX_MAX_S:
                errors.append(f"fix_part needs from_s before to_s, at most {FIX_MAX_S:.0f} s apart")
            else:
                cards.append({"kind": "fix", "shot": shot, "from_s": a, "to_s": b, "text": text})
        elif kind == "open_tab":
            tab = tab_id(c.get("name"))
            if tab:
                cards.append({"kind": "tab", "tab": tab, "label": TABS[tab][1]})
            else:
                errors.append(f"open_tab: there is no tab {c.get('name')!r}. Tabs: {', '.join(TABS)}")
        elif kind == "queue":
            cards.append({"kind": "queue"})
        elif kind == "free_gpu":
            cards.append({"kind": "free_gpu"})
        elif kind:
            errors.append(f"unknown change {kind!r}")
    if settings:
        cards.insert(0, {
            "kind": "settings", "lines": lines, "warnings": film_warnings(settings, state),
            "values": {k: v for k, v in settings.items() if catalog()[k]["node"] == "chain"},
            "dials": {k: v for k, v in settings.items() if catalog()[k]["node"] == "dials"},
        })
    seen, out = set(), []
    for card in cards:
        key = json.dumps(card, sort_keys=True, default=str)
        if key not in seen:
            seen.add(key)
            out.append(card)
    for i, card in enumerate(out):
        card["id"] = f"c{i + 1}"
    return out, errors


# ---- a turn -------------------------------------------------------------------------------------

def briefing():
    rows, last = [], None
    for tab, (space, label, what) in TABS.items():
        if space != last:
            rows.append(f"{space}:")
            last = space
        rows.append(f"  {label} (id {tab}): {what}")
    return BRIEFING.format(tabs="\n".join(rows))


def parse_reply(raw):
    """The JSON object in a model's text, or None."""
    text = re.sub(r"<think>.*?</think>", "", str(raw or ""), flags=re.S).strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    for cand in (text, text[text.find("{"):text.rfind("}") + 1] if "{" in text else ""):
        try:
            obj = json.loads(cand)
        except ValueError:
            continue
        if isinstance(obj, dict) and ("reply" in obj or "changes" in obj or "look_up" in obj):
            return obj
    return None


def quick(text, state):
    """Whole-message commands that need no model. None when it is anything else.

    Exact shapes only. A looser matcher would hijack ordinary sentences: "make the next 8 steps
    feel slower" is a request about the film.
    """
    t = " ".join(str(text or "").strip().rstrip(".!").split())
    low = t.lower()
    if low in ("queue", "render", "run", "queue it", "render it", "queue the render", "start the render"):
        return [{"kind": "queue"}]
    if low in ("free gpu", "free the gpu", "free vram", "free the vram", "unload", "sleep"):
        return [{"kind": "free_gpu"}]
    m = re.fullmatch(r"(\d{1,2}) steps", low)
    if m:
        return [{"kind": "setting", "name": "steps", "value": m.group(1)}]
    m = re.fullmatch(r"(?:set )?([a-z0-9_]+)(?: to | ?= ?| )(.+)", t, flags=re.I)
    if m and m.group(1).lower() in catalog():
        name = m.group(1).lower()
        value, err = check_setting(name, m.group(2), state)
        # "prompt" and "duration" are also words: only a value the setting takes counts
        if not err and (catalog()[name]["type"] != "STRING" or re.match(r"set |[a-z0-9_]+ ?=", low)):
            return [{"kind": "setting", "name": name, "value": value}]
    m = re.fullmatch(r"(?:open|go to|show)(?: the)? ([a-z]+)(?: tab)?", low)
    if m and tab_id(m.group(1)):
        return [{"kind": "open_tab", "name": m.group(1)}]
    return None


async def turn(text, state, complete, *, thread=(), gpu=None, writer=None, on_step=None):
    """One message in, `{"reply", "cards", "steps"}` out. `complete(messages, schema)` -> text."""
    msgs = [{"role": "system", "content": briefing()}]
    for m in list(thread)[-THREAD_TURNS:]:
        if m.get("role") in ("user", "assistant") and str(m.get("content") or "").strip():
            msgs.append({"role": m["role"], "content": _clip(m["content"], 1500)})
    # Chat templates of several local models refuse two turns of one role in a row.
    while len(msgs) > 1 and msgs[-1]["role"] == "user":
        msgs.pop()
    if len(msgs) > 1 and msgs[1]["role"] == "assistant":
        msgs.insert(1, {"role": "user", "content": "(earlier)"})
    msgs.append({"role": "user", "content":
                 f"THE FILM RIGHT NOW\n{describe_state(state, gpu, writer)}\n\nTHE USER SAYS\n{text}"})
    steps, seen, repairs, rounds = [], set(), 0, 0
    while True:
        raw = await complete(msgs, SCHEMA)
        obj = parse_reply(raw)
        if obj is None:
            if repairs < MAX_REPAIRS:
                repairs += 1
                msgs += [{"role": "assistant", "content": _clip(raw, 800) or "(nothing)"},
                         {"role": "user", "content": 'Answer with one JSON object: '
                          '{"look_up": [], "reply": "...", "changes": []}'}]
                continue
            # Prose is still an answer. Only the cards need the JSON.
            return {"reply": str(raw or "").strip(), "cards": [], "steps": steps}
        wants = []
        for q in obj.get("look_up") or []:
            if isinstance(q, dict) and q.get("kind"):
                key = (str(q["kind"]), str(q.get("query") or "").strip().lower())
                if key not in seen:
                    seen.add(key)
                    wants.append(q)
        if wants and rounds < MAX_ROUNDS:
            rounds += 1
            found = []
            for q in wants[:4]:
                res = look_up(q["kind"], q.get("query"), state)
                steps.append({"kind": q["kind"], "query": str(q.get("query") or "")})
                if on_step:
                    on_step(steps[-1])
                found.append(f"[{q['kind']}: {q.get('query') or ''}]\n{res}")
            last = "" if rounds < MAX_ROUNDS else "\n\nThat was the last look-up. Answer now."
            msgs += [{"role": "assistant", "content": json.dumps(
                          {"look_up": wants[:4], "reply": "", "changes": []}, ensure_ascii=False)},
                     {"role": "user", "content": "LOOK-UP RESULTS\n" + "\n\n".join(found) + last}]
            continue
        cards, errors = make_cards(obj.get("changes"), state)
        reply = str(obj.get("reply") or "").strip()
        if (errors or not (reply or cards)) and repairs < MAX_REPAIRS:
            repairs += 1
            why = "\n".join(f"- {e}" for e in errors) or "- reply is empty"
            msgs += [{"role": "assistant", "content": json.dumps(obj, ensure_ascii=False)[:2000]},
                     {"role": "user", "content": f"HTC refused this:\n{why}\nSend the whole answer again, "
                      "corrected. If it cannot be done, leave it out and tell the user why."}]
            continue
        if errors:
            reply = (reply + "\n\n" if reply else "") + "I could not prepare: " + "; ".join(errors) + "."
        return {"reply": reply, "cards": cards, "steps": steps}


# ---- the same thing for an outside agent (MCP) --------------------------------------------------

_CHANGE = SCHEMA["properties"]["changes"]["items"]
_NODE = {"node_id": {"type": "string", "description": "Only when several HTC nodes are open."}}


def _tool(name, description, props=None, required=(), read_only=True):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": {**(props or {}), **_NODE},
                            "required": list(required)},
            "annotations": {"readOnlyHint": read_only, "destructiveHint": False}}


TOOLS = [
    _tool("htc_film", "The user's film right now: script, references, changed settings, models, finished hops, GPU."),
    _tool("htc_guide", "Search HTC's manuals: features, prompting for H3, model files, directing craft.",
          {"query": {"type": "string"}}, ["query"]),
    _tool("htc_setting", "Meaning, options and current value of settings, by name or by word.",
          {"query": {"type": "string"}}, ["query"]),
    _tool("htc_shot", "One shot in full.", {"shot": {"type": "integer"}}, ["shot"]),
    _tool("htc_refs", "All references in full."),
    _tool("htc_last_run", "How the last render went: errors and HTC's console lines."),
    _tool("htc_propose", "Put changes in front of the user as cards. They press Apply; nothing changes before that. "
          "Same kinds as in the instructions. Fields a change does not use can be left out.",
          {"changes": {"type": "array", "items": {**_CHANGE, "required": ["kind"]}},
           "note": {"type": "string", "description": "One plain sentence to the user."}}, ["changes"], False),
    _tool("htc_propose_script", "Put a shot plan you wrote yourself in front of the user. It is checked by the node's "
          "own rules first; read htc_guide 'worked six-hop plan' and 'reference register' for the format.",
          {"shot_plan": {"type": "string", "description": "JSON"},
           "ref_plan": {"type": "string", "description": "JSON; leave out to keep the user's references"}},
          ["shot_plan"], False),
]
TOOL_NAMES = {t["name"] for t in TOOLS}
MCP_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")


def outside_briefing():
    body = briefing().split("HOW YOU ANSWER")[0]
    kinds = BRIEFING.split("Kinds of change:")[1].split("You cannot see")[0]
    return (body + "HOW YOU WORK FROM OUTSIDE\nYou are connected to a running ComfyUI. Start with htc_film. Look things "
            "up with htc_guide and htc_setting instead of guessing. Propose with htc_propose; the user sees cards in the "
            "HTC panel and decides. You cannot start a render or change anything by yourself. Kinds of change:"
            + kinds)


def call_tool(name, args, state, *, gpu=None, writer=None):
    """(text for the caller, cards for the panel or None, failed)."""
    args = args if isinstance(args, dict) else {}
    if name == "htc_film":
        return describe_state(state, gpu, writer), None, False
    if name == "htc_guide":
        return guide(args.get("query")), None, False
    if name == "htc_setting":
        return setting_text(args.get("query"), state), None, False
    if name == "htc_shot":
        return look_up("shot", args.get("shot"), state), None, False
    if name == "htc_refs":
        return look_up("refs", "", state), None, False
    if name == "htc_last_run":
        return last_run_text(state), None, False
    if name == "htc_propose":
        cards, errors = make_cards(args.get("changes"), state)
        if errors:
            return "HTC refused this, and nothing was shown:\n" + "\n".join(f"- {e}" for e in errors), None, True
        if not cards:
            return "Nothing to propose: these settings already have those values.", None, False
        return f"{len(cards)} card(s) shown to the user.", cards, False
    if name == "htc_propose_script":
        from . import planner
        shot = str(args.get("shot_plan") or "")
        ref = str(args.get("ref_plan") or (state.get("widgets") or {}).get("ref_plan") or "").strip()
        ref = ref or '{"refs": []}'      # a film without reference pictures is a film
        found = planner.validate(shot, ref)
        errors = list((found[0] if isinstance(found, tuple) else found) or [])
        if errors:
            return "HTC refused this script:\n" + "\n".join(f"- {e}" for e in errors[:20]), None, True
        return "The script is shown to the user as a draft.", [
            {"id": "c1", "kind": "script", "shot_plan": shot, "ref_plan": ref}], False
    return f"Unknown tool: {name}", None, True


def mcp(req, call):
    """One JSON-RPC message in, its answer out, or None for a notification.

    `call(name, args)` -> (text, failed) runs a tool and shows its cards.
    """
    def fail(code, message, rid=None):
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}
    if not isinstance(req, dict) or req.get("jsonrpc") != "2.0" or not isinstance(req.get("method"), str):
        return fail(-32600, "Invalid Request", req.get("id") if isinstance(req, dict) else None)
    if "id" not in req:
        return None
    rid, method = req["id"], req["method"]
    params = req.get("params") if isinstance(req.get("params"), dict) else {}
    if method == "initialize":
        asked = params.get("protocolVersion")
        result = {"protocolVersion": asked if asked in MCP_VERSIONS else MCP_VERSIONS[0],
                  "capabilities": {"tools": {}},
                  "serverInfo": {"name": "htc", "title": "Hand Tie Clips", "version": "5.0.0"},
                  "instructions": outside_briefing()}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        name = str(params.get("name") or "")
        if name not in TOOL_NAMES:
            return fail(-32602, f"Unknown tool: {name}", rid)
        if params.get("arguments") is not None and not isinstance(params["arguments"], dict):
            return fail(-32602, "arguments must be an object", rid)
        text, bad = call(name, params.get("arguments") or {})
        result = {"content": [{"type": "text", "text": text}], "isError": bool(bad)}
    else:
        return fail(-32601, f"Method not found: {method}", rid)
    return {"jsonrpc": "2.0", "id": rid, "result": result}
