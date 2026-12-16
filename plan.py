"""Shot-plan schema for H3 Ref Chain.

A plan is the authored script for one chain: an ordered list of shots, one per
hop. It is carried as a single JSON string so the whole plan lives in one widget
and serializes with the workflow -- the DOM editor renders cards from this and
writes back to the same string, so the JSON stays the source of truth whether it
was typed by hand or clicked together.

The shot count IS the hop count. There is no separate `chains` number to keep in
sync, which removes a whole class of "3 blocks but chains=4" mismatches.

Shot fields (all optional except `beat`):
    beat        what happens this hop
    directives  {join, camera, framing, pace, tail} -- see directives.VOCAB
    prose       free text appended verbatim, for anything the vocabulary lacks
    seed        int override, else the chain seed
    steps       int override
    duration    str override, e.g. "8 s"
    locked      bool -- reuse this hop's cached render (hop store, step 4)
    tone        "" | "free" | "rebase" -- opt out of tone_compensate=anchor's
                chain-wide pull for this hop. "free" skips the pull once;
                "rebase" also moves the anchor to this hop, for a scene that is
                deliberately darker (or brighter) from here on.
    refs        None | [] | [tag, ...] -- which register stills ride this hop.
                None (omitted) keeps the register default: unscheduled stills
                on chain starts, off continuations. [] is explicit none --
                that is how you drop identity stills on a pin-less restart
                without changing the rest of the chain. A list is those tags
                only, in that order.
    id          stable identifier, generated if absent
    moment      pin_mech=hand_tie: what is on screen as this hop starts (a pose and
                a place; may carry a <d> line that crosses the join into this hop)
    moment_end  pin_mech=hand_tie, last shot: what is on screen as the section ends
"""

import json
import re

from . import directives as _d

TAG = "HandTieClips"

# `refs` is a choice, not a silent drop. Activation is still the ref's own
# `shots` list when this field is omitted. When it is present it is the whole
# rail for this hop, including the empty list. The editor round-trips it;
# dropping it on save was how the field died the first time.
_SHOT_KEYS = {"id", "beat", "directives", "prose",
              "seed", "steps", "duration", "locked", "tone", "anchor", "refs",
              # solo retake (CP-13): re-draw this hop, keep every later hop's last
              # render, tie this hop's tail to the kept next hop's opening
              "keep_after",
              # pin_mech=hand_tie only: the frame at the start of this hop, and
              # (last shot) at the end of it. See hand_tie.compile_previs.
              "moment", "moment_end",
              # per-hop steering dials: a `[dials: ...]` tag in the beat, or this field
              "dials"}

# `[dials: motion +0.5, sakuga +1, early]` in a beat: this hop's steering dials,
# REPLACING the HTCSteeringDials node's for this hop (`[dials: off]` = neutral).
# Stripped from the beat, so H3 never reads it.
DIALS_TAG_RE = re.compile(r"\[\s*dials?\s*:\s*([^\]]*)\]", re.I)
_DIAL_ITEM_RE = re.compile(r"^([A-Za-z][\w.\- ]*?)\s*(?:=|:)?\s*([+-]?\d+(?:\.\d+)?)$")
_DIAL_STEP_WORDS = {"early": "early", "early 50%": "early", "early50": "early", "early 50": "early",
                    "early 33%": "early33", "early33": "early33", "early 33": "early33",
                    "all": "all", "all steps": "all"}
_DIAL_OFF_WORDS = {"off", "none", "neutral"}


def parse_dials_tag(body, where=""):
    """`motion +0.5, sakuga +1, early` -> {"specs": [(name, s)], "steps": str|None, "off": bool}."""
    out = {"specs": [], "steps": None, "off": False}
    for raw in re.split(r"[,;]", str(body or "")):
        item = raw.strip()
        if not item:
            continue
        low = item.lower()
        if low in _DIAL_OFF_WORDS:
            out["off"] = True
            continue
        if low in _DIAL_STEP_WORDS:
            out["steps"] = _DIAL_STEP_WORDS[low]
            continue
        m = _DIAL_ITEM_RE.match(item)
        if not m:
            raise ValueError(
                f"{TAG}: {where}cannot read dial '{item}' in [dials: ...]. Write a name and a "
                f"strength (motion +0.5, sakuga 1), off, or early / early33 / all")
        out["specs"].append((m.group(1).strip().lower().replace(" ", "_"), float(m.group(2))))
    if out["off"] and out["specs"]:
        raise ValueError(f"{TAG}: {where}[dials: off] cannot also name dials")
    return out


def _dials_field(raw, beat, where):
    """-> (beat without tags, dials dict or None)."""
    bodies = [m.group(1) for m in DIALS_TAG_RE.finditer(beat)]
    if bodies:
        beat = re.sub(r"[ \t]{2,}", " ", DIALS_TAG_RE.sub("", beat)).strip()
    f = raw.get("dials")
    if isinstance(f, str) and f.strip():
        bodies.append(f)
    elif f not in (None, "", {}):
        raise ValueError(f"{TAG}: {where}dials must be text like \"motion +0.5, early\"")
    if not bodies:
        return beat, None
    if len(bodies) > 1:
        raise ValueError(f"{TAG}: {where}one [dials: ...] per shot (found {len(bodies)})")
    return beat, parse_dials_tag(bodies[0], where)


TONE_VALUES = ("", "free", "rebase")

# A shot's `anchor` opt-out of the relay. "" keeps the shipped behaviour: the
# hop is pinned to the previous hop's sampler latent (or its decoded pixels).
# "restart" makes the hop a CHAIN START -- `start_image` becomes its frame-0
# anchor exactly as hop 1 gets, and nothing from the previous hop reaches it.
#
# Why the field exists. Every hop inherits its predecessor's END state, and a
# clip's end is its most settled moment, so motion, lighting response and
# contrast decay hop over hop. Measured on a 6-hop chain with identical beats:
# the subject's movement fell 39%, the background's brightness swing fell 64%,
# and the correlation between lighting and head position went from +0.58 to
# -0.49 -- it inverted. No presentation lever stops that, because they all
# still hand the next hop the same settled state. A restart bounds the
# accumulation to the distance between restarts.
#
# It is a CUT, by construction: the hop opens on the reference photograph's
# pose, not where the previous hop ended.
#
# "extend" is what the TIMELINE's "+ extend" writes. Under pin_mech=hand_tie it
# opens a CHAINED section: a new previs pinned on the frames the hop before it
# actually rendered, so the hops already rendered keep their previs and their
# cache and only the new hops render. No cut. Every other pin mechanism reads
# it as "" (an ordinary continuation).
ANCHOR_VALUES = ("", "restart", "extend")


def _tone_field(v, where):
    """Validate a shot's `tone` opt-out. -> "" | "free" | "rebase"."""
    if v in (None, "", False):
        return ""
    v = str(v).strip().lower()
    if v not in TONE_VALUES:
        raise ValueError(
            f"{TAG}: {where}tone must be one of {[x for x in TONE_VALUES if x]} "
            f"(or omitted), got {v!r}"
        )
    return v


def _anchor_field(v, where):
    """Validate a shot's `anchor`. -> "" | "restart" | "extend"."""
    if v in (None, "", False):
        return ""
    v = str(v).strip().lower()
    if v not in ANCHOR_VALUES:
        raise ValueError(
            f"{TAG}: {where}anchor must be {[x for x in ANCHOR_VALUES if x]} "
            f"(or omitted), got {v!r}"
        )
    return v


def _refs_field(v, where):
    """Validate a shot's `refs`. -> None | list of tags.

    None means omitted: the register's own `shots` lists decide, plus the
    hop_script=next rule that keeps unscheduled stills off continuations.
    An empty list is explicit none -- that is the choice that drops
    identity stills on a pin-less restart. A non-empty list is those
    tags only, in that order (Picture 1 is the first tag).
    """
    if v is None or v is False:
        return None
    if isinstance(v, str):
        v = v.strip()
        if not v or v.lower() == "none":
            return [] if v.lower() == "none" else None
        v = [p for p in v.replace(",", " ").split() if p]
    if not isinstance(v, (list, tuple)):
        raise ValueError(
            f"{TAG}: {where}refs must be a list of tags (or omitted), "
            f"got {type(v).__name__}")
    out = []
    seen = set()
    for item in v:
        tag = str(item).strip().lstrip("@")
        if not tag:
            raise ValueError(f"{TAG}: {where}refs contains an empty tag")
        if tag in seen:
            continue
        seen.add(tag)
        out.append(tag)
    return out


def validate_shot_refs(shots, ref_plan_refs):
    """Refuse shot.refs that name tags the register does not have.

    A non-empty list with no register is the same class of error: there
    is nothing to pick from. An empty list is a valid 'none' even without
    a register -- it just agrees with the no-stills path.
    """
    known = {r["tag"] for r in (ref_plan_refs or [])}
    for i, sh in enumerate(shots or []):
        tags = (sh or {}).get("refs")
        if tags is None:
            continue
        if tags and not known:
            raise ValueError(
                f"{TAG}: shot {i + 1} lists refs={tags} but there is no "
                "reference register. Shot-level refs pick from the register; "
                "without one there is nothing to pick. Add a ref_plan, or "
                "omit the field.")
        unknown = [t for t in tags if t not in known]
        if unknown:
            raise ValueError(
                f"{TAG}: shot {i + 1} refs names unknown tag(s) "
                f"{', '.join('@' + t for t in unknown)}. Declared: "
                f"{', '.join('@' + t for t in sorted(known))}.")


def _norm_shot(raw, i):
    where = f"shot {i + 1}: "
    if isinstance(raw, str):
        raw = {"beat": raw}
    if not isinstance(raw, dict):
        raise ValueError(f"{TAG}: {where}each shot must be an object or a string")

    unknown = set(raw) - _SHOT_KEYS
    if unknown:
        raise ValueError(
            f"{TAG}: {where}unknown field(s) {sorted(unknown)}. "
            f"Valid: {sorted(_SHOT_KEYS)}"
        )

    d_raw = raw.get("directives") or {}
    if not isinstance(d_raw, dict):
        raise ValueError(f"{TAG}: {where}directives must be an object")
    bad = set(d_raw) - set(_d.AXES)
    if bad:
        raise ValueError(
            f"{TAG}: {where}unknown directive axis/axes {sorted(bad)}. "
            f"Valid: {list(_d.AXES)}"
        )
    dirs = {ax: _d.validate(ax, d_raw.get(ax), where=where) for ax in _d.AXES}
    dirs = {k: v for k, v in dirs.items() if v}

    def _int(name):
        v = raw.get(name)
        if v in (None, ""):
            return None
        try:
            return int(v)
        except (TypeError, ValueError):
            raise ValueError(f"{TAG}: {where}{name} must be a whole number, got {v!r}")

    beat, dials = _dials_field(raw, str(raw.get("beat") or "").strip(), where)
    return {
        "id": str(raw.get("id") or f"s{i + 1}"),
        "beat": beat,
        "directives": dirs,
        "prose": str(raw.get("prose") or "").strip(),
        "seed": _int("seed"),
        "steps": _int("steps"),
        "duration": (str(raw["duration"]).strip() or None) if raw.get("duration") else None,
        "locked": bool(raw.get("locked")),
        "keep_after": bool(raw.get("keep_after")),
        "tone": _tone_field(raw.get("tone"), where),
        "anchor": _anchor_field(raw.get("anchor"), where),
        "refs": _refs_field(raw.get("refs"), where),
        # Present only when written, so a plan without them parses to the
        # same dict it always did.
        **{k: str(raw[k]).strip() for k in ("moment", "moment_end")
           if str(raw.get(k) or "").strip()},
        **({"dials": dials} if dials else {}),
    }


def parse_plan(text):
    """Parse a shot-plan JSON string. Blank -> [] (caller falls back to `prompt`)."""
    text = (text or "").strip()
    if not text:
        return []
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"{TAG}: shot_plan does not parse as JSON ({e})") from e

    if isinstance(data, dict):
        shots = data.get("shots")
        if shots is None:
            raise ValueError(f'{TAG}: shot_plan object needs a "shots" array')
    elif isinstance(data, list):
        shots = data
    else:
        raise ValueError(f'{TAG}: shot_plan must be an object with "shots", or an array')

    if not isinstance(shots, list) or not shots:
        raise ValueError(f"{TAG}: shot_plan has no shots")

    out = [_norm_shot(s, i) for i, s in enumerate(shots)]
    if not any(s["beat"] or s["prose"] for s in out):
        raise ValueError(f"{TAG}: shot_plan has no beat text in any shot")
    return out


def check_coherence(shots):
    """Warn (never raise) about directive combinations that fight each other.

    A framing change asks the audience to be somewhere new. With a moving camera
    the move earns it; with a held camera the only way to get there is a cut, so
    `join=continuous` and the framing change are asking for opposite things and
    the model will pick one. Warn rather than raise -- it is a legitimate thing
    to want, it just rarely reads as continuous.

    Also warns when the camera move and the framing point opposite ways
    (push_in + wide, pull_back + close), which is a contradiction regardless of
    how the hop joins.
    """
    warnings = []
    # push_in narrows the frame, pull_back opens it. Asking for one and naming
    # the opposite destination is a physical contradiction at any join value,
    # and nothing warned about it before.
    _opposed = {("push_in", "wide"), ("pull_back", "close")}
    # The framing this shot INHERITS. `keep` and an unset axis both leave it
    # alone, so the last named value carries forward. Empty means no shot has
    # named one yet, and a first mention is not a change.
    prev_framing = ""
    for i, s in enumerate(shots):
        d = s.get("directives") or {}
        framing = d.get("framing", "")
        camera = d.get("camera", "")
        # Hop 1 has no previous hop, and directive_prose does not emit `join`
        # there, so a join warning on shot 1 points at a sentence that is never
        # compiled. The JS mirror already skips index 0.
        #
        # `framing != prev_framing` is what this check is FOR and it was
        # missing: the docstring says a framing CHANGE, but the test read
        # "framing is named and is not `keep`". Models restate the framing on
        # every shot -- the axis describes the shot, not a transition -- so a
        # plan reading medium/medium/medium tripped this on every hop after the
        # first while the framing never moved. chain_00052 was exactly that
        # shape and seamed at -0.31/255, one of the cleanest joins measured.
        if (i > 0 and d.get("join") == "continuous"
                and framing not in ("", "keep")
                and prev_framing and framing != prev_framing
                and camera in ("", "hold")):
            warnings.append(
                f"shot {i + 1}: join=continuous changes framing from "
                f"{prev_framing} to {framing} with a held camera, which implies "
                f"a cut. Use camera=push_in/pull_back/pan_follow to reach that "
                f"framing on the move, or framing=keep."
            )
        if (camera, framing) in _opposed:
            warnings.append(
                f"shot {i + 1}: camera={camera} moves the opposite way from "
                f"framing={framing}. Pick the framing the move actually lands on."
            )
        if framing not in ("", "keep"):
            prev_framing = framing
    return warnings


def check_place_handoff(shots, ref_plan=None):
    """Warn when a hop changes location without the previous beat arriving there.

    This is the failure that put the one visible cut in the 8x15 s anime chain:
    shot 3 ended "ahead the trunks begin to thin toward open ground" and shot 4
    opened "Across the flat moonlit stone of @arena_clearing the two of them
    square off". Hop 4 was handed a live frame of a man among trees and a beat
    asserting he was already standing on open stone. It held the forest for
    3.25 s and then reset the scene -- a hard cut 78 frames into the hop, the
    single largest frame-to-frame jump in 114 seconds of film.

    Nothing warned. `check_coherence` sees only directives, and the plan was
    clean by every other check the pack has.

    The rule the warning encodes: a beat must be true from ANY plausible ending
    of the hop before it. When shot N names a place tag that shot N-1 never
    mentions, shot N-1 has to do the arriving, or the model has to cut.

    Two shapes are accepted as an arrival, because both work in practice:
    shot N-1 naming the new place tag itself, or shot N's own beat carrying the
    journey ("reaches the top of the stairs and pushes open the door"), which is
    satisfiable from a live frame that is still on the stairs.

    `ref_plan` is the parsed dict from refs.parse_ref_plan. Without it there is
    no way to tell a place tag from a face tag, so the check no-ops.
    """
    warnings = []
    if not ref_plan or len(shots) < 2:
        return warnings
    # A ref with no subject is a place plate. Faces ride people, not rooms.
    places = {r["tag"] for r in (ref_plan.get("refs") or [])
              if not r.get("subject") and r.get("retention") != "prop"}
    if not places:
        return warnings

    # Phrases that mean the beat itself carries the journey, so it is
    # satisfiable from a live frame still in the old location. The pack's own
    # Showcase is the case to keep clean: shot 5 leaves her at a window in the
    # hallway and shot 6 reads "She walks back along the hallway and through
    # the doorway to the counter in @kitchen" -- the travelling is right there
    # in the beat, and warning about it would be noise.
    #
    # Kept as travel language rather than a list of rooms: what makes a beat
    # safe is that it starts where the last hop ended and moves, not which
    # place it moves to.
    _ARRIVES = (
        "reach", "arriv", "enter", "emerg",
        "step into", "steps into", "step through", "steps through",
        "walk into", "walks into", "walk back", "walks back", "walking back",
        "walk through", "walks through", "go back", "goes back",
        "return", "returns", "returning", "head back", "heads back",
        "head toward", "heads toward", "back along", "back through",
        "push open", "pushes open", "through the door", "through the doorway",
        "through the gate", "through the entrance", "across into",
        "come out", "comes out", "break out", "breaks out",
        "cross into", "crosses into", "climb", "climbs", "descend", "descends",
        "makes her way", "makes his way", "makes their way",
    )

    # Where the film currently IS, carried forward across beats that name no
    # place at all. Comparing only against shot N-1 made a place the film never
    # left read as newly arrived the moment one beat in the middle did not
    # happen to name it: platform / (unnamed) / platform warned on shot 3, for
    # a chain that spends every hop on one platform. What matters is whether
    # this beat names somewhere OTHER than where the previous hop ended, which
    # is what the live frame at its first frame actually shows.
    #
    # Only the hop's OPENING has to agree with the live frame (2026-10-24). A
    # restart has no live frame at all -- it opens on its own refs, a cut by
    # definition -- so it never warns. And a beat written as H3 shots
    # ("[Shot 1] ... [Shot 2] At 00:03.000 a cut to @kitchen ...") cuts inside
    # the hop on purpose: only [Shot 1] opens on the pin, and the film ends the
    # hop wherever its last shot names a place.
    def _named(text):
        return {t for t in places if ("@" + t).lower() in text}

    current = set()
    for i, s in enumerate(shots):
        low = (s.get("beat") or "").lower()
        segs = [g for g in re.split(r"\[shot\s+\d+\]", low) if g.strip()] or [low]
        opening = segs[0]
        named = _named(opening)
        restart = str(s.get("anchor") or "") == "restart"
        if i and current and not restart:
            for tag in sorted(named - current):
                if any(v in opening for v in _ARRIVES):
                    continue
                warnings.append(
                    f"shot {i + 1}: @{tag} is a new place and shot {i} is "
                    f"somewhere else. The hop opens on a live frame of the old "
                    f"location, so the only way to obey is a cut. End shot {i} "
                    f"with the arrival, or have shot {i + 1} do the travelling."
                )
        for g in reversed(segs):
            if _named(g):
                current = _named(g)
                break

    # The same defect seen from the other side. Both LM Studio models plated
    # the opening location, moved the story somewhere else, and gave the new
    # place no plate at all -- then justified it with a rule that does not
    # exist ("to avoid conflicting with the frame pin of the new space"). In
    # the lighthouse plan that left the lamp room, the main setting of four of
    # six hops, carried by beat text alone.
    #
    # The test is ABANDONMENT, not gaps. A plan is free to leave a transitional
    # space unplated and come back: the pack's own Showcase plates the kitchen
    # on shots 1-3, walks her down an unplated hallway for 4-5, and returns the
    # plate on 6. What is always wrong is plating the opening and then letting
    # the plan END with no plate riding, because that is the destination -- the
    # place the film spends its last hops in -- with nothing holding it.
    #
    # A plan with no place plates at all is a legitimate shape and says nothing
    # here: the Starter ships that way so it runs before any pictures exist.
    #
    # Neither does a plan that never LEAVES. The warning above is about a
    # destination the film moves to and then holds with nothing; a chain that
    # spends every hop in one room has no destination to lose, and dropping the
    # plate after hop 1 there is the pin-only recipe the renderer is built for
    # -- `active_refs` plus the `next`-mode drop exist to take unscheduled
    # stills OFF a continue so "pin carries wardrobe and room", and
    # ref_rail.js:424 calls it by name. Firing on a single-location chain told
    # the author to undo the one thing the pack asks them to do, on every
    # 2-hop kitchen plan written today.
    #
    # Distinct places CITED IN BEATS is the test, not places in the register: a
    # plate nothing names is not a location the film goes to.
    cited = {t for t in places
             if any(("@" + t).lower() in (s.get("beat") or "").lower()
                    for s in shots)}
    if len(cited) < 2:
        return warnings

    covered = set()
    for r in (ref_plan.get("refs") or []):
        if r.get("subject"):
            continue
        covered |= set(r.get("shots") or range(1, len(shots) + 1))
    n = len(shots)
    if covered and n not in covered:
        first_bare = n
        while first_bare - 1 >= 1 and (first_bare - 1) not in covered:
            first_bare -= 1
        span = (f"shot {first_bare}" if first_bare == n
                else f"shots {first_bare}-{n}")
        warnings.append(
            f"{span}: the plan's place plates stop riding and never resume, so "
            f"the film ends somewhere no picture describes. A location "
            f"introduced part way through needs its own plate on the hop it "
            f"arrives and every hop after -- tightening a plate to its own "
            f"shots does not mean the next location goes without one."
        )
    return warnings



# ---------------------------------------------------------------------------
# Over-delivery: the defect class that survives every other check.
#
# A beat has to be true from ANY plausible ending of the previous hop, because
# the model decides where that hop actually lands. `tail=settle` and
# `tail=hold` are the two directives that promise the opposite of motion --
# settle brings the subject to rest, hold freezes the frame -- so a following
# beat that opens as though the action never stopped is asking hop N+1 to
# continue something hop N was told to end.
#
# This is what produced the one hard cut in the 8x15s chain (a 7.1-sigma jump
# at f1098) from a plan that passed coherence, place-handoff and every template
# check. Nothing structural distinguishes it: both shots are individually
# well-formed and the directives are individually legal. Only the JOIN between
# them is wrong, which is why it needs its own pass.
#
# Heuristic, and deliberately narrow. The vocabularies below are words that
# explicitly assert continuation; a beat can open mid-action without using any
# of them and this will miss it. It warns, like its neighbours -- there are
# legitimate reasons to write "she continues" after a settle, and a false
# positive that blocked a render would be worse than the defect.
# ---------------------------------------------------------------------------

# Phrases that assert the previous action is STILL RUNNING. Trailing spaces are
# load-bearing: "keeps " must not fire on "keepsake", "still " not on "stillness".
_MID_ACTION = (
    "continues", "continuing", "carries on", "carrying on",
    "keeps ", "keeping ", "still ", "goes on ", "going on ",
    "resumes", "resuming", "finishes", "finishing",
    "without stopping", "without pausing", "without breaking",
    "without looking up", "mid-sentence", "mid sentence",
    "mid-step", "mid-stride", "mid-turn", "mid-word", "mid-gesture",
)

# A beat OPENING on one of these reads as an action already in progress. Only
# checked at the very start of the beat, where a gerund is the subject of the
# sentence rather than a description of something else in the room -- which is
# why "morning", "evening" and "nothing" cannot trip it.
_MID_ACTION_LEAD = (
    "walking", "turning", "holding", "speaking", "talking", "moving",
    "reaching", "stepping", "running", "pouring", "writing", "carrying",
    "leaning", "pulling", "pushing", "climbing", "crossing", "gesturing",
    "nodding", "shaking", "waving", "pacing", "wiping", "stirring",
)

# How much of the beat counts as "the opening".
_OPEN_WINDOW = 110


def check_over_delivery(shots):
    """Warn when a beat opens mid-action after a hop told to come to rest.

    Returns a list of warning strings; never raises.
    """
    warnings = []
    for i in range(1, len(shots)):
        prev = shots[i - 1] or {}
        cur = shots[i] or {}
        tail = ((prev.get("directives") or {}).get("tail") or "").strip()
        if tail not in ("settle", "hold"):
            continue
        beat = (cur.get("beat") or "").strip()
        if not beat:
            continue
        head = beat[:_OPEN_WINDOW].lower()
        first = head.split()[0].strip(",.;:!?") if head.split() else ""

        hit = None
        if first in _MID_ACTION_LEAD:
            hit = f"opens on '{first}'"
        else:
            for phrase in _MID_ACTION:
                if phrase in head:
                    hit = f"opens with '{phrase.strip()}'"
                    break
        if not hit:
            continue

        warnings.append(
            f"shot {i + 1}: shot {i} ends on tail={tail}, which delivers a "
            f"subject at rest -- but shot {i + 1} {hit}, as if the action never "
            f"stopped. A beat has to be true from ANY ending the model picks "
            f"for the hop before it. Either set shot {i}'s tail to `ongoing`, "
            f"or rewrite this opening so it also reads from a standstill."
        )
    return warnings


_SPATIAL_QUOTE_STRIP = re.compile(r"<d>.*?</d>|(?:^|(?<=[\s,]))'[^'\n]{2,}'", re.S | re.I)
_SPATIAL_CAM_BEAT = re.compile(
    r"\bthe camera\s+(?:\w+ly\s+)?(?:pushes|pulls|draws|arcs|orbits|tracks|pans|"
    r"tilts|pedestals|cranes|rises|drops|circles|zooms|dollies|backs away|retreats|moves)\b",
    re.I,
)
_SPATIAL_AWAY = re.compile(
    r"\b(?:runs?|running|walks?|walking|sprints?|hurr(?:y|ies)|strides?|dash(?:es)?)\b"
    r"[^.;]{0,60}\baway from (?:the )?(?:camera|lens)\b",
    re.I,
)
_SPATIAL_BACK = re.compile(
    r"\b(?:back|backs)\s+(?:is\s+|are\s+|turned\s+)?to\s+(?:the\s+)?(?:camera|lens)\b"
    r"|\bseen from behind\b|\bfacing away\b",
    re.I,
)
_SPATIAL_TOWARD = re.compile(
    r"\b(?:runs?|running|walks?|walking|rushes?|sprints?|charges?|dashes?|hurr(?:y|ies)|strides?)\b"
    r"[^.;]{0,70}\btoward(?:s)?\s+(?:the\s+(?:camera|lens)|@\w+)",
    re.I,
)
_SPATIAL_STOP = re.compile(
    r"\b(?:stops?|halts?|comes to a stop|plants?\b|arrives?\b|reaches?\b|steps? up to|"
    r"past the (?:lens|camera)|out of (?:the )?frame|keeps? walking|keeps? running|"
    r"camera (?:\w+ly )?(?:backs|tracks back(?:ward)?|pulls back|retreats))\b",
    re.I,
)
_SPATIAL_CAM_PLACE = re.compile(
    r"\bcamera\b[^.;]{0,40}\b(?:fixed|mounted|placed|set|sits?|rests?)\b[^.;]{0,30}\b(?:on|at|in)\b",
    re.I,
)
_SPATIAL_CAM_DIR = re.compile(r"\b(?:facing|faces|looking|looks|pointed|pointing|aimed|turned)\b", re.I)
_SPATIAL_BARRIER = re.compile(
    r"\b(?:bars|gate|gates|glass (?:wall|pane|door|partition)s?|railings?|fence|grille|cage)\b",
    re.I,
)
_SPATIAL_BARRIER_SIDE = re.compile(
    r"\b(?:side|stay(?:s|ing)? fixed|behind|in front|outside|inside)\b",
    re.I,
)
_SPATIAL_PRONOUN = re.compile(r"\b(?:they|them|themselves)\b", re.I)
_SPATIAL_PLURAL_CAST = re.compile(
    r"\b(?:two|three|four|five|couple|pair|duo|crowd|people|men|women|friends|both|group|team)\b",
    re.I,
)
_SPATIAL_INSERT_HINT = re.compile(
    r"\b(?:hands?|fingers?|letter|phone|card|screen|door|key|glass|cup|blade|gun|knife|bag|insert|close shot of)\b",
    re.I,
)
_SPATIAL_PERSON_HINT = re.compile(
    r"\b(?:man|woman|boy|girl|person|cook|guard|her|him|she|he|subject)\b",
    re.I,
)


def check_spatial_continuity(shots, ref_plan=None, pin_mech=""):
    """Warn (never raise) on spatial, directional, framing, or cut-join hazards
    learned from `director-copilot` renders."""
    warnings = []
    if not shots:
        return warnings
    refs = (ref_plan or {}).get("refs") or []
    people_tags = [r["tag"] for r in refs if r.get("subject") is not None]
    subj_nums = {r.get("subject") for r in refs if r.get("subject") is not None}

    def _tags_in(seg):
        found = []
        for t in people_tags:
            for mt in re.finditer(r"@" + re.escape(t) + r"(?![A-Za-z0-9_])", seg, re.I):
                found.append((mt.start(), t))
        return sorted(found)

    for i, s in enumerate(shots):
        s = s or {}
        d = s.get("directives") or {}
        beat = str(s.get("beat") or "").strip()
        if not beat:
            continue
        narr = _SPATIAL_QUOTE_STRIP.sub(" ", beat)
        anchor = str(s.get("anchor") or "").strip().lower()
        join = str(d.get("join") or "").strip().lower()

        if i > 0:
            if join == "hard_cut" and anchor != "restart":
                warnings.append(
                    f"shot {i + 1}: join=hard_cut without anchor='restart' still hands the previous hop's "
                    f"last frame to frame 0 before cutting. Set anchor='restart' for a clean cut to a new "
                    f"setup, or use join='continuous'/'match_cut'."
                )
            elif anchor == "restart" and join == "continuous":
                warnings.append(
                    f"shot {i + 1}: anchor='restart' opens fresh from its own refs and contradicts "
                    f"join='continuous'. Set join='hard_cut' or 'match_cut'."
                )

        if d.get("camera") == "hold" and (re.search(r"\[Shot\s+2\]", beat, re.I) or _SPATIAL_CAM_BEAT.search(narr)):
            warnings.append(
                f"shot {i + 1}: directives.camera='hold' emits 'The camera holds its position throughout', "
                f"fighting the camera move or [Shot N] cut in the beat. Omit directives.camera and "
                f"directives.framing so the beat directs the camera."
            )

        segs = re.split(r"\[Shot\s+\d+\]", beat, flags=re.I)
        has_subshots = len(segs) > 2
        if has_subshots and i > 0 and anchor != "restart" and join != "hard_cut":
            m2 = re.search(r"\[Shot\s+2\]\s*At\s+(\d{1,2}):(\d\d(?:\.\d+)?)", beat, re.I)
            if m2 and (int(m2.group(1)) * 60 + float(m2.group(2))) < 2.0:
                warnings.append(
                    f"shot {i + 1}: [Shot 2] cuts at {int(m2.group(1)):02d}:{float(m2.group(2)):06.3f} "
                    f"on a continuation hop; [Shot 1] continues the pinned frame and should hold at least "
                    f"2.0s before cutting."
                )

        exits = {}
        iter_segs = segs[1:] if has_subshots else [beat]
        for k, seg in enumerate(iter_segs, 1):
            where = f"[Shot {k}]" if has_subshots else "the beat"
            seg_narr = _SPATIAL_QUOTE_STRIP.sub(" ", seg)

            if has_subshots and people_tags:
                if not _tags_in(seg) and not _SPATIAL_PERSON_HINT.search(seg_narr) and not _SPATIAL_INSERT_HINT.search(seg_narr):
                    warnings.append(
                        f"shot {i + 1}: [Shot {k}] names no person; every cut redraws the frame, so "
                        f"re-place everyone visible in screen terms (left/right, near/far, facing, action)."
                    )
            if _SPATIAL_AWAY.search(seg_narr) and not _SPATIAL_BACK.search(seg_narr):
                warnings.append(
                    f"shot {i + 1}: {where} walks/runs away from the camera without 'back to the camera', "
                    f"which can render them walking backwards facing the lens."
                )
            if _SPATIAL_TOWARD.search(seg_narr) and not _SPATIAL_STOP.search(seg_narr):
                warnings.append(
                    f"shot {i + 1}: {where} walks/runs toward the camera or a person with no end mark; "
                    f"state where they stop or exit past the lens."
                )
            if _SPATIAL_CAM_PLACE.search(seg_narr) and not _SPATIAL_CAM_DIR.search(seg_narr):
                warnings.append(
                    f"shot {i + 1}: {where} places the camera on/at something with no facing direction; "
                    f"state where it sits, which way it faces, and who fills the frame."
                )
            if _SPATIAL_BARRIER.search(seg_narr) and not _SPATIAL_BARRIER_SIDE.search(seg_narr):
                warnings.append(
                    f"shot {i + 1}: {where} names a barrier without fixing which side the camera and each "
                    f"person sit on; name their sides and keep the barrier fixed."
                )
            if (re.search(r"\bfrom beside @\w+", seg_narr, re.I)
                    and not re.search(r"\balone in (?:the )?frame\b|\bnobody else\b", seg_narr, re.I)):
                warnings.append(
                    f"shot {i + 1}: {where} places the camera 'from beside @tag' without 'alone in the frame', "
                    f"which can pull that person into the frame."
                )
            elif (re.search(r"\b(?:medium close|close)(?:-up| shot| view)\b", seg_narr, re.I)
                    and re.search(r"@\w+[^.;]{0,40}?\boff (?:the )?frame", seg_narr, re.I)
                    and not re.search(r"\balone in (?:the )?frame\b|\bnobody else\b", seg_narr, re.I)):
                warnings.append(
                    f"shot {i + 1}: {where} is a close shot naming an off-frame @tag without 'alone in the frame', "
                    f"which can pull that person into the close-up."
                )
            oa = re.search(
                r"(@\w+)[^.;@]{0,30}?\b(run\w*|walk\w*|rac\w*|sprint\w*|flee\w*|climb\w*|driv\w*)\b"
                r"[^.;@]{0,60}?\boff (?:the )?frame",
                seg_narr, re.I,
            )
            if oa:
                warnings.append(
                    f"shot {i + 1}: {where} gives off-frame {oa.group(1)} an action ('{oa.group(2)}'); "
                    f"name off-frame people only as eyeline targets or sounds."
                )
            for em_ in re.finditer(r"\bout of (?:the )?frame to the (left|right)\b", seg_narr, re.I):
                before = re.findall(r"@\w+", seg_narr[:em_.start()])
                if before:
                    exits[before[-1].lower()] = (em_.group(1).lower(), k)
            for tm in re.finditer(r"(@\w+)[^.;@]{0,40}?\boff (?:the )?frame to the (left|right)\b", seg_narr, re.I):
                was = exits.get(tm.group(1).lower())
                if was and was[1] < k and was[0] != tm.group(2).lower():
                    warnings.append(
                        f"shot {i + 1}: {tm.group(1)} exited to the {was[0]} in [Shot {was[1]}] but is placed "
                        f"off-frame to the {tm.group(2).lower()} in {where}. Keep screen exit sides consistent."
                    )

        if len(subj_nums) == 1 and _SPATIAL_PRONOUN.search(narr) and not _SPATIAL_PLURAL_CAST.search(narr):
            warnings.append(
                f"shot {i + 1}: 'they/them' in a one-person scene can render two people from one reference; "
                f"use the @tag or he/she."
            )

    if str(pin_mech or "") in ("sand_tie", "windowed"):
        try:
            from . import take as _take
            _arc = re.compile(r"\bfirst\b[^.]*\bthen\b", re.I)
            _slope = re.compile(r"\b(?:stairs?|staircase|stairway|steps up|escalator|slope|ramp|hillside|uphill|downhill)\b", re.I)
            _rise = re.compile(r"\b(?:toward|towards|away from)\s+(?:the\s+)?(?:camera|lens)\b|\bcamera\s+(?:above|below)\b", re.I)
            _q = re.compile(r"<d>.*?</d>|(?:^|(?<=[\s,]))'[A-Z][^']{2,}'", re.S)
            for grp in _take.takes(shots):
                lead0 = None
                for j, h in enumerate(grp):
                    pb = _take.parse_beat(str((shots[h] or {}).get("beat") or ""))
                    if pb is None:
                        warnings.append(f"shot {h + 1}: sand_tie take hop has no `At mm:ss-mm:ss,` timeline.")
                        continue
                    lead, events = pb
                    if j == 0:
                        lead0 = lead
                    elif lead and lead0 is not None and lead != lead0:
                        warnings.append(
                            f"shot {h + 1}: sand_tie opening differs from shot {grp[0] + 1}; keep the take's opening sentence identical or set anchor='restart'."
                        )
                    if j < len(grp) - 1 and events and _q.search(events[-1][2]):
                        warnings.append(
                            f"shot {h + 1}: sand_tie hop ends on a timed sentence with speech; end on a line-free action so the next window does not repeat the line."
                        )
                    for _t0, _t1, body in events:
                        if len(grp) > 1 and len(_q.findall(body)) >= 2:
                            warnings.append(f"shot {h + 1}: sand_tie timed sentence packs multiple spoken lines; give each line its own timed sentence.")
                        if _arc.search(body):
                            warnings.append(f"shot {h + 1}: sand_tie timed sentence puts a 'first ... then' arc in one sentence; split it across timed sentences.")
                        if _slope.search(body) and not _rise.search(body):
                            warnings.append(f"shot {h + 1}: sand_tie stairs/slope has no direction relative to the camera (e.g. 'rises toward the camera').")
        except Exception:
            pass

    return warnings


def compile_blocks(shots, establish=None, ref_plan=None):
    """Compile a plan into one body string per hop, ready for the chain loop."""
    for w in check_coherence(shots):
        print(f"[{TAG}] note: {w}", flush=True)
    for w in check_place_handoff(shots, ref_plan):
        print(f"[{TAG}] note: {w}", flush=True)
    for w in check_over_delivery(shots):
        print(f"[{TAG}] note: {w}", flush=True)
    for w in check_spatial_continuity(shots, ref_plan):
        print(f"[{TAG}] note: {w}", flush=True)
    return [_d.compile_shot(s, i, establish) for i, s in enumerate(mark_new_places(shots, ref_plan))]


def mark_new_places(shots, ref_plan=None):
    """Copy of `shots` with directives["_new_place"] on every restart whose place
    refs share nothing with the hop before it, so its hard_cut reads as a new
    scene rather than "the same place a moment later". Places are refs with no
    subject that are not props; a hop's places are its own refs (a restart) or,
    failing that, the @places its beat names; a continuation keeps the last ones."""
    if not ref_plan:
        return list(shots)
    places = {r["tag"] for r in (ref_plan.get("refs") or [])
              if not r.get("subject") and r.get("retention") != "prop"}
    out, current = [], set()
    for i, s in enumerate(shots):
        here = {t for t in (s.get("refs") or []) if t in places}
        if not here:
            low = (s.get("beat") or "").lower()
            here = {t for t in places if ("@" + t).lower() in low}
        restart = str(s.get("anchor") or "") == "restart"
        if i and restart and here and current and not (here & current):
            s = dict(s)
            s["directives"] = dict(s.get("directives") or {}, _new_place=True)
        if here:
            current = here
        out.append(s)
    return out


def describe(shots):
    """One-line-per-shot summary for the console, so the plan is auditable."""
    rows = []
    for i, s in enumerate(shots):
        bits = [f"{k}={v}" for k, v in s["directives"].items()]
        extra = []
        if s["seed"] is not None:
            extra.append(f"seed={s['seed']}")
        if s["steps"] is not None:
            extra.append(f"steps={s['steps']}")
        if s["duration"]:
            extra.append(f"duration={s['duration']}")
        if s["locked"]:
            extra.append("locked")
        if s.get("tone"):
            extra.append(f"tone={s['tone']}")
        if s.get("anchor"):
            extra.append(f"anchor={s['anchor']}")
        if s.get("refs") is not None:
            extra.append("refs=" + (",".join("@" + t for t in s["refs"]) or "none"))
        beat = (s["beat"] or "").replace(chr(10), " ")
        if len(beat) > 60:
            beat = beat[:57] + "..."
        rows.append(
            f"  shot {i + 1} [{s['id']}] {' '.join(bits + extra) or '(no directives)'}"
            + chr(10) + f"      beat: {beat or '(continues)'}"
        )
    return chr(10).join(rows)
