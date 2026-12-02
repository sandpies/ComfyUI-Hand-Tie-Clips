"""Reference register: stable @tags, subject numbers, retention tiers.

Two bugs this exists to fix.

**Ordinal instability.** Core assigns `<Picture N>` 1-based in list order
(`comfy/text_encoders/minimax.py:148-202`), and `_collect_ref_images` packs the
wired slots densely. Wire slots 1/3/5 and they become `<Picture 1/2/3>`; unplug
one and every later reference silently renumbers. Any prompt text naming a
literal ordinal is then pointing at the wrong picture. Here a ref carries a
stable `@tag` and the ordinal is *derived per hop*, so prompt prose refers to
tags and the compiler resolves them.

**Subject collapse.** H3-Multishot found that declaring every picture as a photo
of `<Subject 1>` makes the model render the average of two different people.
Subject numbers group pictures per person and state distinctness explicitly.

Phrasing here follows the same rule as `directives.py`: AFFIRMATIVE ONLY.
Sampling runs at cfg 1.0 with no negative branch, so every concept named is
additive. State what each picture IS for.
"""

from os.path import basename as _basename

TAG = "HandTieClips"

MAX_REF_IMAGES = 9

# What the model should do with a picture. Wording is deliberately about the
# *carry-over*, not about the picture, because the model is being told how much
# of it to reproduce.
RETENTION = {
    "fully_preserved": "face, bone structure, and hairstyle carry over exactly",
    "partially_copy": "the garment and its cut carry over, moving naturally with the body",
    "reference": "the layout, surfaces, and light carry over as the setting",
    # A key prop's own picture (one object on a plain backdrop). Read as a
    # setting it could pull its backdrop in as the room (2026-11-04).
    "prop": "the object's shape, material, and colour carry over, wherever the action puts it",
}

# `file` is the reference: a basename under <ComfyUI input>/h3_refs. `slot` is
# still accepted, and still *emitted*, but it means something different now --
# it is derived from the ref's position in the list rather than naming a socket,
# and it exists only so the ordinal machinery below did not have to change.
# A plan from before the sockets were removed carries an authored `slot` and no
# `file`; that is detected, kept as `legacy_slot`, and reported by check().
REF_FIELDS = ("tag", "file", "slot", "subject", "retention", "desc", "shots",
              "mp", "source", "strength", "voice", "voice_start", "voice_end",
              "qwen_mp", "step_curve", "members", "shot_strengths")
STEP_CURVES = ("full", "early_lock", "late_detail", "fade", "mid_peak")
MAX_REF_STRENGTH = 3.0
MAX_CORE_IMAGES = 20

# A video RefMod shares the encoder's three video slots with the MEDIA clips
# and, on a continuation, the pin clip. Image rows share the nine picture slots.
MAX_REF_VIDEOS = 3

# `voice` is an audio basename under h3_refs. It becomes a standalone `audio`
# block beside the row's picture or clip, cited by one timbre sentence naming
# the subject. A video row once took it as the clip's soundtrack (one fused
# `video_audio` block); the model read that as "this person saying these
# words" and recited the recording before the written line (2026-09-23).
#
# It rides the hops the row rides, and on hop 2+ of a `next` chain only as
# `voice_every_hop` lets `voice_file` ride -- a quiet hop fills its leftover
# frames with whatever recording it is shown.
MAX_REF_AUDIOS = 3

# `voice_start` / `voice_end` trim that recording, in seconds, with the
# meaning `media.clip_window` gives every other trim: an end of 0 is "to the
# end of the file", and both 0 is the whole file. Core encodes a voice whole,
# with no cap, and a hop whose lines run out replays that recording in the
# frames left over -- a 26 s take behind a 4 s exchange was recited
# (2026-09-26). The window is the author's instrument for handing over one
# sentence of timbre rather than a script.
#
# It applies to the voice the row ends up with. When the row names none and
# inherits the RefMod's, a row window outranks the one stored in the mod.
#
# Past this, a voice is longer than any reference H3 is trained on (core's
# reference clips are 2-15 s), and the chain says so on the queue.
VOICE_LONG_S = 15.0
SOURCES = ("image", "refmod")

# Per-reference pixel budget, in megapixels. 0 (or absent) means no cap.
#
# This is a TOKEN dial, not a quality one. H3 turns each reference into
# `latent_h * latent_w` entries in the DiT payload and attends over all of them
# on every step of every hop, so a location plate costing what a face costs is
# waste. The floor is a picture you can still recognise a room in.
#
# The ceiling is a sanity rail, not a capability limit: H3 only ever scales a
# reference DOWN (`min(1.0, ...)` in nodes_minimax_h3.py), so any cap above the
# file's own size is already a dial wired to nothing and does no harm at render
# time. It exists because a *model* can author this field, and one read the
# units as pixels: gemma4-26b returned mp 1000000000, which passed the floor,
# survived into the register and rendered in the rail as a dropdown full of
# zeroes. Anything past this is a units mistake, not an intention.
REF_MP_MIN = 0.3
REF_MP_MAX = 16.0

# Per-subject continuity text -- the half `HTCContinuityState` owned, moved here
# so it is keyed by the same subject number that owns the picture ordinals.
#
# The old node could not express a second character at all: `continuity_state`
# is a single forceInput STRING and the node emits exactly one `characters` key
# from one `character_id` widget, so two people were unrepresentable (its own
# docstring says so). Worse, its prose named people by an arbitrary string while
# `<Picture N>` was assigned positionally by slot order, with nothing joining
# the two -- so with two people at two refs each, `_identity_lock` emitted one
# undifferentiated pool of four "identities" and the model was free to average
# the faces. Keying continuity text by subject number closes that join.
SUBJECT_FIELDS = ("name", "locked", "context")


def _fail(msg):
    raise ValueError(f"{TAG}: {msg}")


def _norm_subject(key, raw):
    """Validate one subject entry. Errors name the subject and valid fields."""
    try:
        num = int(key)
    except (TypeError, ValueError):
        _fail(f"subject key {key!r} is not a number. Use the same subject numbers "
              f"the refs use, e.g. \"1\".")
    if num < 1:
        _fail(f"subject {key}: subject numbers start at 1")
    if not isinstance(raw, dict):
        _fail(f"subject {num}: expected an object, got {type(raw).__name__}")
    unknown = sorted(set(raw) - set(SUBJECT_FIELDS))
    if unknown:
        _fail(f"subject {num}: unknown field(s) {unknown}. "
              f"Valid: {list(SUBJECT_FIELDS)}")
    out = {
        "name": str(raw.get("name") or "").strip(),
        "locked": str(raw.get("locked") or "").strip(),
        "context": str(raw.get("context") or "").strip(),
    }
    # All three fields are PROSE that reaches the encoder verbatim -- `name`
    # is what `resolve_tags` substitutes for a subject's tag on hop 2+, and
    # `locked`/`context` are copied into the continuity line. A reference tag
    # written here therefore resolves to itself: a model that wrote
    # `"name": "@cook_face"` put a literal at-sign into the conditioning of
    # every continuation hop, and nothing anywhere caught it -- the plan
    # parsed, the tags resolved, the render completed, and two of three hops
    # were conditioned on a token no one intended. Loud here, or silent
    # forever.
    import re                       # local, as everywhere else in this module
    for field, text in out.items():
        hit = re.search(r"@[A-Za-z0-9_]+", text)
        if hit:
            _fail(f"subject {num}: `{field}` contains the reference tag "
                  f"'{hit.group(0)}'. These fields are prose that reaches the "
                  f"text encoder literally -- @tags only resolve inside a "
                  f"shot's beat. Write the plain words instead, e.g. "
                  f"\"the cook\".")
    return num, out


def _seconds(value, where, tag, field):
    """A trim point in seconds. Absent, empty and 0 are all 0."""
    if value in (None, ""):
        return 0.0
    try:
        out = float(value)
    except (TypeError, ValueError):
        _fail(f"{where} (@{tag}): {field} {value!r} is not a number of seconds")
    if not out >= 0.0:
        _fail(f"{where} (@{tag}): {field} must be 0 or more seconds")
    return out


def window_label(start, end):
    """`[1.5s-6s]`, `[1.5s-end]`, or `` for the whole file."""
    start, end = float(start or 0.0), float(end or 0.0)
    if not start and not end:
        return ""
    return f"[{start:g}s-" + (f"{end:g}s]" if end else "end]")


def _norm_ref(raw, i):
    """Validate one ref entry. Errors name the ref and the valid options."""
    where = f"ref {i + 1}"
    if not isinstance(raw, dict):
        _fail(f"{where}: expected an object, got {type(raw).__name__}")

    if "legacy_slot" in raw:
        # The REFS rail's internal row field. The SWAP tab's Keep & Pin wrote
        # parsed rows back raw (fixed 12-02), so saved graphs carry it: a
        # number on a file-less row is the old socket slot, otherwise dropped.
        raw = dict(raw)
        ls = raw.pop("legacy_slot")
        if ls is not None and not raw.get("file") and raw.get("slot") is None:
            raw["slot"] = ls
    unknown = sorted(set(raw) - set(REF_FIELDS))
    if unknown:
        _fail(f"{where}: unknown field(s) {unknown}. Valid: {list(REF_FIELDS)}")

    tag = str(raw.get("tag") or "").strip().lstrip("@")
    if not tag:
        _fail(f"{where}: 'tag' is required (a short stable name like 'hero_face')")

    source = str(raw.get("source") or "image").strip().lower()
    if source not in SOURCES:
        _fail(f"{where} (@{tag}): source '{source}' is not valid. "
              f"Use one of: {', '.join(SOURCES)}")

    # A still is a bare filename. media.resolve refuses a directory component,
    # so accepting one here would only produce a ref that silently never loads.
    # A RefMod name may include a subfolder (`people/hero`) because that is
    # how the refmods folder is laid out. `..` is still refused.
    raw_file = str(raw.get("file") or "").strip()
    if source == "refmod":
        file = raw_file.replace("\\", "/").strip("/")
        if file.lower().endswith(".safetensors"):
            file = file[: -len(".safetensors")]
        if file and any(p in ("", ".", "..") for p in file.split("/")):
            _fail(f"{where} (@{tag}): refmod file {raw_file!r} leaves the "
                  f"refmods folder")
    else:
        file = _basename(raw_file)

    # A voice is a plain basename like a still: media.resolve refuses a
    # directory component, so a path here would only ever fail to load.
    voice = _basename(str(raw.get("voice") or "").strip())
    voice_start = _seconds(raw.get("voice_start"), where, tag, "voice_start")
    voice_end = _seconds(raw.get("voice_end"), where, tag, "voice_end")
    if voice_end and voice_end <= voice_start:
        _fail(f"{where} (@{tag}): voice_end {voice_end:g}s is not after "
              f"voice_start {voice_start:g}s. Use 0 for the end of the file.")

    strength = raw.get("strength", 1.0)
    if strength in (None, ""):
        strength = 1.0
    try:
        strength = float(strength)
    except (TypeError, ValueError):
        _fail(f"{where} (@{tag}): strength {strength!r} is not a number")
    if strength < 0.0 or strength > MAX_REF_STRENGTH:
        _fail(f"{where} (@{tag}): strength must be between 0 and {MAX_REF_STRENGTH:g}")

    step_curve = str(raw.get("step_curve") or "full").strip().lower()
    if step_curve not in STEP_CURVES:
        _fail(f"{where} (@{tag}): step_curve '{step_curve}' is not valid. "
              f"Use one of: {', '.join(STEP_CURVES)}")

    raw_members = raw.get("members")
    members = None
    if raw_members is not None:
        if not isinstance(raw_members, (list, tuple)):
            _fail(f"{where} (@{tag}): 'members' must be a list of 0-based member indices")
        members = []
        for mv in raw_members:
            try:
                mi = int(mv)
            except (TypeError, ValueError):
                _fail(f"{where} (@{tag}): member index {mv!r} is not an integer")
            if mi < 0:
                _fail(f"{where} (@{tag}): member index must be 0 or greater")
            if mi not in members:
                members.append(mi)
        if not members:
            members = None

    raw_ss = raw.get("shot_strengths")
    shot_strengths = None
    if raw_ss is not None:
        if not isinstance(raw_ss, dict):
            _fail(f"{where} (@{tag}): 'shot_strengths' must be an object mapping shot numbers to strengths")
        shot_strengths = {}
        for sk, sv in raw_ss.items():
            try:
                snum = str(int(sk))
                sval = float(sv)
            except (TypeError, ValueError):
                _fail(f"{where} (@{tag}): invalid shot_strengths entry {sk!r}: {sv!r}")
            if sval < 0.0 or sval > MAX_REF_STRENGTH:
                _fail(f"{where} (@{tag}): shot_strengths[{snum}] must be between 0 and {MAX_REF_STRENGTH:g}")
            shot_strengths[snum] = sval
        if not shot_strengths:
            shot_strengths = None

    # Legacy: a plan authored against the ref_image_N sockets. Not an error --
    # failing here would stop the editor opening the very plan the author needs
    # to repair, so it is carried through and reported by check().
    legacy_slot = None
    if not file and raw.get("slot") is not None:
        try:
            legacy_slot = int(raw["slot"])
        except (TypeError, ValueError):
            legacy_slot = None

    subject = raw.get("subject")
    if subject is not None:
        try:
            subject = int(subject)
        except (TypeError, ValueError):
            _fail(f"{where} (@{tag}): subject {subject!r} is not a number")
        if subject < 1:
            _fail(f"{where} (@{tag}): subject must be 1 or greater")

    retention = str(raw.get("retention") or "").strip()
    if not retention:
        # A ref tied to a person defaults to identity; anything else is setting.
        retention = "fully_preserved" if subject else "reference"
    if retention not in RETENTION:
        _fail(f"{where} (@{tag}): retention '{retention}' is not valid. "
              f"Use one of: {', '.join(sorted(RETENTION))}")

    # Absent and 0 are the same thing -- no cap -- so an author who never
    # opens the rail is never asked to think about this.
    mp = raw.get("mp")
    if mp in (None, "", 0, 0.0):
        mp = 0.0
    else:
        try:
            mp = float(mp)
        except (TypeError, ValueError):
            _fail(f"{where} (@{tag}): mp {mp!r} is not a number")
        if mp < REF_MP_MIN:
            _fail(f"{where} (@{tag}): mp {mp:g} is below the {REF_MP_MIN:g} MP "
                  f"floor. Use 0 for no cap.")
        if mp > REF_MP_MAX:
            _fail(f"{where} (@{tag}): mp {mp:g} is above the {REF_MP_MAX:g} MP "
                  f"ceiling -- this field is MEGApixels, not pixels. Use 0 for "
                  f"no cap.")

    # What Qwen3-VL is shown of this picture (qwen_view.py), apart from the
    # DiT copy `mp` caps. Absent and 0 are "auto": sheets and garments from
    # the original at ~1 MP, props small, everything else as Core sends it.
    # Same floor and ceiling as `mp`, for the same units-mistake reason.
    qwen_mp = raw.get("qwen_mp")
    if qwen_mp in (None, "", 0, 0.0):
        qwen_mp = 0.0
    else:
        try:
            qwen_mp = float(qwen_mp)
        except (TypeError, ValueError):
            _fail(f"{where} (@{tag}): qwen_mp {qwen_mp!r} is not a number")
        if qwen_mp < REF_MP_MIN or qwen_mp > REF_MP_MAX:
            _fail(f"{where} (@{tag}): qwen_mp {qwen_mp:g} is outside "
                  f"{REF_MP_MIN:g}-{REF_MP_MAX:g} MP (MEGApixels). Use 0 for auto.")

    shots = raw.get("shots")
    if shots is not None:
        if not isinstance(shots, (list, tuple)):
            _fail(f"{where} (@{tag}): 'shots' must be a list of 1-based shot "
                  f"numbers, e.g. [1, 2]")
        clean = []
        for s in shots:
            try:
                clean.append(int(s))
            except (TypeError, ValueError):
                _fail(f"{where} (@{tag}): shot number {s!r} is not a number")
        if not clean:
            _fail(f"{where} (@{tag}): 'shots' is empty. Omit it for every shot.")
        shots = sorted(set(clean))

    return {
        "tag": tag,
        "file": file,
        "legacy_slot": legacy_slot,
        # Filled in by parse_ref_plan from list position; see REF_FIELDS.
        "slot": 0,
        "subject": subject,
        "retention": retention,
        "desc": str(raw.get("desc") or "").strip(),
        "shots": shots,
        "mp": mp,
        "qwen_mp": qwen_mp,
        "source": source,
        "strength": strength,
        "step_curve": step_curve,
        "members": members,
        "shot_strengths": shot_strengths,
        "voice": voice,
        "voice_start": voice_start,
        "voice_end": voice_end,
    }


def parse_ref_plan(text, *, check_load=True):
    """Parse the ref_plan widget.

    Returns {"refs": [...], "subjects": {n: {...}}}. Blank -> empty plan, and
    the caller falls back to raw slot order.
    """
    import json

    t = (text or "").strip()
    if not t:
        return {"refs": [], "subjects": {}}
    try:
        data = json.loads(t)
    except json.JSONDecodeError as e:
        _fail(f"ref_plan is not valid JSON: {e}")

    raw_subjects = {}
    if isinstance(data, list):
        raw_refs = data
    elif isinstance(data, dict):
        raw_refs = data.get("refs")
        if raw_refs is None:
            _fail("ref_plan object needs a 'refs' array")
        raw_subjects = data.get("subjects") or {}
        if not isinstance(raw_subjects, dict):
            _fail("ref_plan 'subjects' must be an object keyed by subject number, "
                  "e.g. {\"1\": {\"name\": \"...\", \"locked\": \"...\"}}")
    else:
        _fail(f"ref_plan must be an object or array, got {type(data).__name__}")

    if not isinstance(raw_refs, (list, tuple)):
        _fail("ref_plan 'refs' must be an array")

    refs = [_norm_ref(r, i) for i, r in enumerate(raw_refs)]
    if check_load:
        _check_hop_load(refs)
    # The ordinal is derived from list position, which is what the author sees
    # in the rail. This keeps `active_refs`/`ordinals` unchanged while the
    # authored identity moves from a socket number to a filename.
    for i, r in enumerate(refs):
        r["slot"] = i + 1
    subjects = dict(_norm_subject(k, v) for k, v in raw_subjects.items())

    # A subject block that no ref points at is continuity text for a person with
    # no face wired -- it would ride every hop describing someone who never
    # appears, which at cfg 1.0 is purely additive.
    used = {r["subject"] for r in refs if r["subject"] is not None}
    for num in sorted(set(subjects) - used):
        _fail(f"subject {num} has continuity text but no ref claims subject "
              f"{num}. Give one of the refs \"subject\": {num}, or remove the "
              f"subject block.")

    seen_tags = {}
    for i, r in enumerate(refs):
        if r["tag"] in seen_tags:
            _fail(f"ref {i + 1}: tag '@{r['tag']}' is already used by ref "
                  f"{seen_tags[r['tag']] + 1}. Tags must be unique.")
        seen_tags[r["tag"]] = i
    return {"refs": refs, "subjects": subjects}


def _is_video(ref):
    return ref.get("kind") == "video" or ref.get("source_kind") == "video"


def _check_hop_load(refs):
    """Fail if any single shot would carry more stills than one encode takes.

    RefMod rows are not counted here. Their kind (image or video) is a
    property of the file, which this parser does not open. `check_kind_caps`
    runs once the files have been read.

    The limit is per ENCODE, not per plan -- `active_refs` is what decides who
    turns up at each one. This counted the whole rail until 1.1, so twelve
    references scheduled three to a shot across four shots were refused against
    a ceiling no shot came near.

    `shots: null` is counted on every shot, which is the worst case rather than
    always the truth: under `hop_script=next` an unscheduled still is dropped
    from continuation hops, so it really only rides hop 1. Counting it
    everywhere can only refuse a plan that would have been fine in `next` mode,
    never accept one that would overflow -- and the ceiling is a hard encoder
    limit, so erring toward refusing is the right direction.
    """
    picture_refs = [r for r in refs if r.get("source") != "refmod"
                    and (r.get("file") or not r.get("voice"))]
    refs = picture_refs
    always = [r for r in refs if r["shots"] is None]
    by_shot = {}
    for r in refs:
        for h in (r["shots"] or []):
            by_shot.setdefault(h, []).append(r)

    worst_shot, worst = None, len(always)
    for h in sorted(by_shot):
        if len(always) + len(by_shot[h]) > worst:
            worst_shot, worst = h, len(always) + len(by_shot[h])
    if worst > MAX_REF_IMAGES:
        where = f"shot {worst_shot}" if worst_shot is not None else "every shot"
        rides = (f" {len(always)} of them have no shots set, so they are "
                 "counted on every shot." if always else "")
        _fail(f"{where} would carry {worst} references; one encode takes at "
              f"most {MAX_REF_IMAGES}.{rides}")
    # A hop that is already full has no room for the incoming frame, and
    # _attach_pin_to_qwen drops it rather than a still -- which turns a
    # continuation into a fresh generate with only the invisible latent pin
    # holding it. Better said here, once, than discovered as a hard cut.
    if worst == MAX_REF_IMAGES:
        where = f"shot {worst_shot}" if worst_shot is not None else "every shot"
        print(f"[{TAG}] note: {where} carries the full {MAX_REF_IMAGES} "
              "references, leaving no slot for the incoming frame. On a "
              "continuation hop pin_to_qwen will be skipped there; drop one "
              "reference if you want the pin shown to the encoder.", flush=True)


def check_kind_caps(refs, media_videos=0):
    """Fail if one hop's loaded refs exceed the picture or video slot cap.

    Call after each refmod row has `kind` set from its file. Plain stills
    count as pictures. `media_videos` is how many MEDIA clips already occupy
    video slots on every hop.
    """
    media_videos = int(media_videos or 0)
    pictures = [r for r in refs if not _is_video(r)
                and (r.get("file") or not r.get("voice"))]
    # A mixed v5 RefMod bundle can be picture-kind and still carry clips
    # (`video_count`): those clips take video slots too.
    videos = [r for r in refs if _is_video(r) or int(r.get("video_count") or 0) > 0]

    def _vid_weight(r):
        vc = int(r.get("video_count") or 0)
        return max(1, vc) if _is_video(r) else vc

    def _worst(rows, weight_fn=None):
        always = [r for r in rows if r["shots"] is None]
        by_shot = {}
        for r in rows:
            for h in (r["shots"] or []):
                by_shot.setdefault(h, []).append(r)
        wf = weight_fn or (lambda _r: 1)
        always_w = sum(wf(r) for r in always)
        worst_shot, worst = None, always_w
        for h in sorted(by_shot):
            n = always_w + sum(wf(r) for r in by_shot[h])
            if n > worst:
                worst_shot, worst = h, n
        return worst_shot, worst

    shot, n = _worst(pictures, weight_fn=lambda r: max(1, int(r.get("picture_count") or 1)))
    has_expanded = any(int(r.get("picture_count") or 1) > 1 for r in pictures)
    pic_cap = MAX_CORE_IMAGES if has_expanded else MAX_REF_IMAGES
    if n > pic_cap:
        where = f"shot {shot}" if shot is not None else "every shot"
        _fail(f"{where} would carry {n} pictures; one encode takes at most "
              f"{pic_cap}.")
    shot, n = _worst(videos, weight_fn=_vid_weight)
    if media_videos + n > MAX_REF_VIDEOS:
        where = f"shot {shot}" if shot is not None else "every shot"
        _fail(f"{where} would carry {n} video RefMod(s) on top of "
              f"{media_videos} reference clip(s); one encode takes at most "
              f"{MAX_REF_VIDEOS} videos.")


def check_audio_caps(refs, media_voices=0):
    """Fail if one hop would carry more standalone voices than H3 accepts.

    Every row voice spends one, a video row's included: it is never fused
    onto the clip as a soundtrack, because that made the model recite it.

    `media_voices` is how many `voice_file` widgets are filled; those ride
    every hop the gate lets them ride, so they count as always-on.
    """
    rows = [r for r in refs if r.get("voice") or r.get("audio_latent_digest")]
    always = [r for r in rows if r["shots"] is None]
    by_shot = {}
    for r in rows:
        for h in (r["shots"] or []):
            by_shot.setdefault(h, []).append(r)
    worst_shot, worst = None, len(always)
    for h in sorted(by_shot):
        n = len(always) + len(by_shot[h])
        if n > worst:
            worst_shot, worst = h, n
    media_voices = int(media_voices or 0)
    if media_voices + worst > MAX_REF_AUDIOS:
        where = f"shot {worst_shot}" if worst_shot is not None else "every shot"
        _fail(f"{where} would carry {worst} row voice(s) on top of "
              f"{media_voices} voice_file(s); one encode takes at most "
              f"{MAX_REF_AUDIOS} standalone voices. Take a voice off a row "
              f"or schedule the rows onto different shots.")


def active_refs(refs, hop_index, wired_slots):
    """Refs live on this hop, in rail order, restricted to those whose file loaded.

    `hop_index` is 0-based; `shots` in the plan is 1-based because that is what
    the shot plan shows the author.
    """
    shot_no = hop_index + 1
    out = []
    for r in refs:
        if r["slot"] not in wired_slots:
            continue
        if r["shots"] is not None and shot_no not in r["shots"]:
            continue
        out.append(r)
    return sorted(out, key=lambda r: r["slot"])


def select_for_shot(refs, tags, wired_slots):
    """The stills a shot.refs list named, in that list's order.

    Order is the author's Picture 1, 2, 3 -- not rail order. Putting the
    room first is how you stop identity stills winning the middle of a
    pin-less hop. Tags the register does not have are the caller's
    problem (`plan.validate_shot_refs` refuses them on the queue). A
    tag whose file did not load is skipped, same as active_refs.
    """
    by_tag = {r["tag"]: r for r in refs}
    out = []
    seen = set()
    for t in tags or []:
        if t in seen:
            continue
        seen.add(t)
        r = by_tag.get(t)
        if r is None:
            continue
        if r["slot"] not in wired_slots:
            continue
        out.append(r)
    return out


def ordinals(active):
    """tag -> `<Picture N>` ordinal for this hop.

    This is the whole point: the ordinal is derived from what is active on this
    hop, so prose written against @tags stays correct when refs are added,
    removed, or scheduled off.
    """
    return {r["tag"]: i + 1 for i, r in enumerate(active)}


def resolve_tags(text, tag_map, subject_map=None, where="", declared=None,
                 subject_names=None, video_map=None):
    """Replace `@tag` in prose with what this hop calls that reference.

    A ref tied to a person resolves to `<Subject N>`, not `<Picture N>`: beat
    prose describes someone *acting*, and a picture cannot act. The
    `subject_definitions:` block binds the subject to its pictures, so the
    identity still lands. Setting and prop refs have no subject and resolve to
    their picture ordinal.

    `subject_map` may include people whose photograph is off this hop
    (continuation: pin-only). Those tags still resolve to `<Subject N>`.

    An unknown tag is a hard error -- silently leaving `@hero_face` in the
    prompt would put the literal word in front of the encoder, which at cfg 1.0
    is additive noise.

    `subject_names` maps subject number -> the name to use in prose, and is
    passed on **continuation hops only**. There, `<Subject N>` is a dangling
    token: `subject_definitions:` is hop-1 material, so on hop 4 the ordinal has
    nothing in its own encode to bind to -- the same defect that turned an
    undescribed "the bowl" into a stainless steel one. A name binds to the
    identity sentence `continuity_line` puts on every continuation hop, so the
    prose reads "The cook walks down the hallway" and every word is anchored.
    Without a name for that subject it falls back to `<Subject N>`, which is no
    worse than before.

    `declared` is every tag in the register, active on this hop or not. A tag
    that is in it has been spelled correctly and the fault lies elsewhere --
    a missing picture, or a `shots` list that leaves this hop out. Reporting
    that as "unknown reference" sent authors hunting through their beats for a
    typo that was never there.
    """
    import re

    t = str(text or "")
    if "@" not in t:
        return t
    subject_map = subject_map or {}
    declared = declared or set()
    video_map = video_map or {}

    def sub(m):
        tag = m.group(1)
        # A person tag stays <Subject N> even when that photograph is off this
        # hop (continuation: the pin carries wardrobe and room, the still does
        # not). Requiring the tag in tag_map first made @hero_face a hard error
        # the moment hop 2 dropped the face plate.
        if tag in subject_map:
            num = subject_map[tag]
            name = str((subject_names or {}).get(num) or "").strip()
            if name:
                # Sentence-initial gets a capital: "@hero_face walks" became
                # "the cook walks" mid-paragraph, which reads as a fragment.
                head = t[:m.start()].rstrip()
                if not head or head[-1] in '.!?:;':
                    return name[0].upper() + name[1:]
                return name
            return f"<Subject {num}>"
        if tag in video_map:
            return f"<Video {video_map[tag]}>"
        if tag in tag_map:
            pos = tag_map[tag]
            if isinstance(pos, (list, tuple)):
                return ", ".join(f"<Picture {p}>" for p in pos)
            return f"<Picture {pos}>"
        w = where + ": " if where else ""
        if tag in declared:
            _fail(f"{w}@{tag} is in the reference register but is not on this "
                  f"hop. Either its file is missing, or its `shots` list "
                  f"leaves this hop out.")
        known = ", ".join("@" + k for k in sorted(set(tag_map) | set(subject_map))) or "(none)"
        _fail(f"{w}unknown reference '@{tag}'. Known: {known}")

    return re.sub(r"@([A-Za-z0-9_]+)", sub, t)


def subjects(active):
    """tag -> subject number, for refs that name a person."""
    return {r["tag"]: r["subject"] for r in active if r["subject"] is not None}


def subject_prose(active, subjects=None, video_ords=None):
    """Build `subject_definitions:` and `retention_analysis:` for this hop.

    Pictures are grouped by subject number so two people stay two people, and
    each subject's continuity text is emitted *inside its own block*, directly
    after the ordinals that subject owns. That adjacency is the whole fix: the
    old split put identity prose in one place (keyed by an arbitrary string) and
    picture ordinals in another (assigned positionally), so the encoder was
    never told which face belonged to which description.

    A ref with no subject is a setting or prop and appears only in retention.

    **A subject is not always a picture.** A character RefMod assembled from
    several stills is stored and encoded as one clip, so the reference the
    encoder receives is `<Video N>` -- and it is still that person. Each
    subject-bearing ref is cited at whichever slot it actually occupies;
    citing `<Picture 2>` for a reference that arrived as a video defines the
    subject against nothing, which is worse than leaving it undefined.
    """
    if not active:
        return ""

    subjects = subjects or {}
    pictures = [r for r in active if not _is_video(r)]
    ords = ordinals(pictures)
    video_ords = video_ords or {}
    cites = {}
    for r in active:
        if _is_video(r):
            pos = video_ords.get(r["tag"])
            cites[r["tag"]] = f"<Video {pos}>" if pos is not None else None
        else:
            pos = ords.get(r["tag"])
            if isinstance(pos, (list, tuple)):
                cites[r["tag"]] = ", ".join(f"<Picture {p}>" for p in pos) if pos else None
            else:
                cites[r["tag"]] = f"<Picture {pos}>" if pos is not None else None
    by_subject = {}
    for r in active:
        # No ordinal means the reference is not in this hop's payload, so
        # there is nothing to define the subject against.
        if r["subject"] is not None and cites.get(r["tag"]):
            by_subject.setdefault(r["subject"], []).append(r)

    parts = []
    if by_subject:
        lines = []
        # In the hop's own picture order (the order `active` arrives in), never
        # sorted by subject number: <Picture N> and <Audio N> are numbered in
        # that order, and a list sorted otherwise paired the voices with the
        # wrong people (Sulphur EP03 hop 5: Subject 2 silent first, Audio 1 =
        # Subject 4 -- Silver and Ghosty swapped, twice).
        for subj in by_subject:
            pics = ", ".join(cites[r["tag"]] for r in by_subject[subj])
            info = subjects.get(subj) or {}
            name = info.get("name")
            who = f"{name}, the person in {pics}" if name else f"the person in {pics}"
            lines.append(f"<Subject {subj}> is {who}.")
            for extra in (info.get("locked"), info.get("context")):
                if extra:
                    lines.append(f"<Subject {subj}>: {extra}")
        if len(by_subject) > 1:
            names = ", ".join(f"<Subject {s}>" for s in by_subject)
            lines.append(
                f"{names} are separate people. Each one keeps the face from its "
                f"own pictures throughout."
            )
        parts.append("subject_definitions:\n" + "\n".join(lines))

    parts.append(retention_prose(active, ords, video_ords))

    return "\n\n".join(parts)


def retention_prose(active, ords=None, video_ords=None):
    """`retention_analysis:` alone, at the ordinals this hop actually uses.

    Split out of `subject_prose` so a continuation hop can emit it too. This
    block is what tells the encoder what a picture is FOR, and it used to be
    hop-1 only because `subject_prose` is -- so a still scheduled onto hop 3
    arrived as an uncited image with no stated role. A Ref2VA model handed a
    photograph and no reason for it renders the photograph: that is the
    "pinning outfit to anything but the first hop throws the actual image in"
    report.

    `ords` is passed in rather than derived. On hop 2+ the pinned live frame is
    <Picture 1> and every still shifts up by one; deriving the map here would
    reproduce the off-by-one the caller has already solved once, which is
    exactly the drift the comment above `hop_ords` warns about.
    """
    if not active:
        return ""
    ords = ords if ords is not None else ordinals(active)
    video_ords = video_ords or {}
    ret = []
    for r in active:
        # A tag with no ordinal is not in this hop's payload at all. Citing a
        # <Picture N> the encoder cannot see is worse than saying nothing.
        if _is_video(r):
            pos = video_ords.get(r["tag"])
            pic = f"<Video {pos}>" if pos is not None else None
        else:
            pos = ords.get(r["tag"])
            if isinstance(pos, (list, tuple)):
                pic = ", ".join(f"<Picture {p}>" for p in pos) if pos else None
            else:
                pic = f"<Picture {pos}>" if pos is not None else None
        if pic is None:
            continue
        detail = RETENTION[r["retention"]]
        desc = f" ({r['desc']})" if r["desc"] else ""
        ret.append(f"{pic}{desc}: {detail}.")
    if not ret:
        return ""
    return "retention_analysis:\n" + "\n".join(ret)


# Every spoken line carries its speaker ID, `(S1) <d>[English] ...</d>`, and a
# continuation hop gets the voice map up front with the names its prose uses
# (Sulphur EP03, 12-01: on hops 2+ the prose said "the barista ..." while the
# trailing map said "<Subject 2>", a label that hop never shows, and the lines
# carried no ID at all, so the voices wandered between faces). False restores
# the old text byte for byte.
TAG_LINES = True

# Speaker IDs: S1 is whoever speaks first in the clip, as in every example of the
# official contract, and the chain puts each hop's people in that same order
# (pictures and voices), so <Picture k>, <Audio k> and (Sk) are the k-th speaker.
# That is the form of the one three-voice hop that held (Sulphur vtest ghfix);
# hops where the first speaker was <Audio 2>/(S2) mixed voices (EP03 v7).


# Labelled header blocks: who the pictures and voices are, not who acts. A name
# or <Subject N> there is never the speaker of a line in the prose.
_HEADER_LABELS = ("subject_definitions:", "retention_analysis:", "Voices:")

# Titles whose stop does not end a sentence ("Dr. Chen says, 'Sit.'").
_ABBREV = frozenset({"Dr", "Mr", "Mrs", "Ms", "St", "Jr", "Sr", "Prof", "Mt"})

# The verb that introduces a line, and what opens the clause it sits in. The
# speaker is the first person named in that clause: "Focus pulls from <A>'s
# hands to <B>'s face as <B> says" is B's line, while "<A> turns to <B> and
# says" stays A's. Commas do not open a clause here: plans hang long
# descriptions between commas ("<A>, jacket open, turns to <B> and says").
_SPEECH_VERB = (
    r"\b(?:says?|said|saying|asks?|asked|asking|repl(?:y|ies|ied|ying)|"
    r"answers?|answered|whispers?|whispered|shouts?|shouted|yells?|yelled|"
    r"calls?|called|mutters?|muttered|murmurs?|murmured|snaps?|snapped|"
    r"adds?|added|continues|continued|speaks?|spoke|tells?|told|mumbles?|"
    r"mumbled|exclaims?|exclaimed|announces?|announced|declares?|declared|"
    r"insists?|insisted|interrupts?|interrupted|protests?|protested|"
    r"blurts?|blurted|stammers?|stammered|pleads?|pleaded|growls?|growled|"
    r"screams?|screamed|sings?|sang|raps?|rapped)\b")
_CLAUSE_OPEN = (r"[;:]\s|\b(?:as|while|when|whereupon|until|before|after|"
                r"because|then|but|and|so|once)\b")


def _sentence_bounds(text):
    """Offsets where a sentence starts: after `. ` / `! ` / `? ` (a quote may
    sit between, `.' `), a line break, or a `</d>`; never after a title's
    stop (`Dr. `, `Mrs. `)."""
    import re
    out = []
    for m in re.finditer(r"[.!?]['\"’”]?\s|\n|</d>", text):
        if text[m.start()] == ".":
            w = re.search(r"(\w+)$", text[:m.start()])
            if w and w.group(1) in _ABBREV:
                continue
        out.append(m.end())
    return out


def _header_spans(text):
    """`[(start, end)]` of the labelled header blocks: the label line and the
    `<...>` lines under it, up to the first line that is anything else."""
    spans, pos, start = [], 0, None
    for line in str(text).splitlines(keepends=True):
        s = line.strip()
        if s.startswith(_HEADER_LABELS):
            if start is None:
                start = pos
        elif start is not None and not s.startswith("<"):
            spans.append((start, pos))
            start = None
        pos += len(line)
    if start is not None:
        spans.append((start, pos))
    return spans


def _subject_marks(text, names=None):
    """`[(offset, subject number, end)]` for every `<Subject N>` and, when
    `names` (`{num: prose name}`, continuation hops) is given, every use of a
    name as a whole word ("Al" is not in "walking"). Where two marks overlap
    the longer wins ("Mary Jo" over "Mary"); marks inside the labelled header
    blocks are left out."""
    import re
    marks = [(m.start(), int(m.group(1)), m.end())
             for m in re.finditer(r"<Subject (\d+)>", text)]
    for num, name in (names or {}).items():
        name = str(name or "").strip()
        if not name:
            continue
        try:
            num = int(num)
        except (TypeError, ValueError):
            continue
        for m in re.finditer(r"(?<![\w@])" + re.escape(name) + r"(?!\w)", text, re.I):
            marks.append((m.start(), num, m.end()))
    heads = _header_spans(text)
    marks = [mk for mk in marks if not any(a <= mk[0] < b for a, b in heads)]
    out, last_end = [], -1
    for mk in sorted(marks, key=lambda t: (t[0], -(t[2] - t[0]))):
        if mk[0] >= last_end:
            out.append(mk)
            last_end = mk[2]
    return out


def _clause_speaker(text, opens, start, marks):
    """`(subject, end)` of the speaker among `marks` (all inside the sentence
    `text[opens:start]`): the first person named in the clause of the last
    speech verb before the line, else the first person in the sentence."""
    import re
    seg = text[opens:start]
    verbs = list(re.finditer(_SPEECH_VERB, seg, re.I))
    first = (marks[0][1], marks[0][2])
    if not verbs:
        return first
    v = opens + verbs[-1].start()
    before_v = [mk for mk in marks if mk[0] < v]
    if not before_v:
        return first
    # An opener starts a new speaker's clause only when a person follows it
    # straight away ("then <A> says", "as the barista says"): "<A> turns to
    # <B> and laughs, his eyes on <B>, and says" is one clause, A's.
    starts = {mk[0]: mk for mk in before_v}
    for m in reversed(list(re.finditer(_CLAUSE_OPEN, seg, re.I))):
        o = opens + m.end()
        if o > v:
            continue
        lead = re.match(r"\s*(?:(?:the|a|an)\s+)?", text[o:v], re.I)
        hit = starts.get(o + lead.end()) or starts.get(o + len(text[o:v]) - len(text[o:v].lstrip()))
        if hit:
            return (hit[1], hit[2])
    return first


def _line_speakers(text, speech_starts=(), names=None, seed=None):
    """`(ids, by_start)`: `{subject: "Sx"}` and `{line start: (subject, end)}`,
    `end` being where the speaker's naming phrase ends in the line's own
    sentence (None when the speaker was found in the sentence before).
    `seed` (`{subject: "Sx"}`) fixes IDs before any are numbered afresh; an ID
    already written in the text wins over it."""
    import re                       # local, as everywhere else in this module

    ids = {}
    for m in re.finditer(r"<Subject (\d+)>\s*\((S\d+)\)", text):
        ids.setdefault(int(m.group(1)), m.group(2))
    taken = set(ids.values())
    for subj, sx in (seed or {}).items():
        try:
            subj = int(subj)
        except (TypeError, ValueError):
            continue
        if subj not in ids and sx and sx not in taken:
            ids[subj] = sx
            taken.add(sx)
    # `.'` too: a quoted line ends its sentence on the quote, not the stop.
    bounds = _sentence_bounds(text)
    subjects = _subject_marks(text, names)
    by_start = {}
    n = 0
    for start in sorted(speech_starts):
        opens = max([b for b in bounds if b <= start], default=0)
        here = [mk for mk in subjects if opens <= mk[0] < start]
        sx = None
        if here:
            who = [_clause_speaker(text, opens, start, here)]
        else:
            # The nearest sentence before that names someone, in this
            # paragraph only: a header block is never the speaker.
            para = text.rfind("\n\n", 0, start)
            para = 0 if para < 0 else para + 2
            sx = re.search(r"\((S\d+)\)", text[opens:start])
            before = [pos for pos, _s, _e in subjects if para <= pos < opens]
            if not sx or not before:
                continue
            prev = max([b for b in bounds if b <= before[-1]], default=0)
            who = [(s, None) for pos, s, _e in subjects if prev <= pos < opens]
            sx = sx.group(1)
        if not who:
            continue
        by_start[start] = who[0]
        subj = who[0][0]
        if subj in ids:
            continue
        if sx and sx not in taken:
            ids[subj] = sx
            taken.add(sx)
            continue
        n += 1
        while f"S{n}" in taken:
            n += 1
        ids[subj] = f"S{n}"
        taken.add(f"S{n}")
    return ids, by_start


def speaker_ids(text, speech_starts=(), names=None):
    """`{subject number: "S1"}` for the people who speak in `text`.

    The official contract names speakers `(S1)`, `(S2)` in order of who talks
    first. An author who wrote `<Subject 2> (S1)` is taken at their word.
    Anyone else who speaks is numbered after them, in order of first line.

    The speaker of a line is the FIRST person named in the sentence the line
    sits in, not the nearest one before it: in "<Subject 1> raises an eyebrow
    at <Subject 2>: <d>..." the nearest is the person spoken TO. A sentence
    starts after `. ` / `! ` / `? ` (or `.' `), a line break, or the previous
    line's `</d>`. `speech_starts` are the offsets where lines begin, from the
    caller, so the quoted-line rule is not copied here. `names` (`{num: name}`)
    lets a continuation hop, whose prose uses names, be read the same way.

    A line whose sentence names no one but writes the ID, "<Subject 1> walks
    on. (S1) says, <d>...", is spoken by the first person of the nearest
    sentence before it that names one, under the author's ID. Every vlog plan
    is written that way, and this returned nothing for it: the voice was bound
    without `(S1)` and `(S1)` was tied to no face (chain_00164-166).
    """
    return _line_speakers(text, speech_starts, names)[0]


def _quote_spans(text):
    """The single-quoted spoken lines, by `hand_tie.quote_spans`'s rule
    (copied so this module imports nothing from the chain): a line never opens
    after a letter ("the girls' room"), and `<d>...</d>` is skipped."""
    import re
    text = str(text or "")
    dspans = [(m.start(), m.end()) for m in re.finditer(r"<d>.*?</d>", text, re.S)]
    out, open_at = [], None
    for i, c in enumerate(text):
        if c != "'" or any(a <= i < b for a, b in dspans):
            continue
        prev = text[i - 1] if i > 0 else ""
        nxt = text[i + 1] if i + 1 < len(text) else ""
        if (prev.isalnum() or prev == ">") and nxt.isalnum():
            continue
        if open_at is None:
            if prev.isalnum():
                continue
            open_at = i
        else:
            out.append((open_at, i))
            open_at = None
    return out


def film_speaker_ids(beats, tag_subjects, names=None):
    """`(ids, speakers)`: one speaker ID per person for the whole film, and for
    each hop the subjects with a line there, in the order they first speak.

    `beats` are the hops' texts as written (`@tag` form), `tag_subjects` maps
    every ref tag (voiceless rows too) to its subject number. IDs are given in
    the order people first speak across the film; an ID written in a beat
    (`@a (S2) says ...`) is kept when it is still free. `names`
    (`{num: prose name}`) finds a speaker the beat names in plain words
    ("Silver says") -- without it that person counted as silent and their
    voice was switched off on the hop.
    """
    import re
    film, speakers = {}, []
    for beat in beats:
        text = re.sub(
            r"@(\w+)",
            lambda m: (f"<Subject {tag_subjects[m.group(1)]}>"
                       if m.group(1) in tag_subjects else m.group(0)),
            str(beat or ""))
        starts = ([m.start() for m in re.finditer(r"<d>", text)]
                  + [a for a, _b in _quote_spans(text)])
        ids, by_start = _line_speakers(text, starts, names, seed=film)
        taken = set(film.values())
        for subj, sx in ids.items():
            if subj not in film and sx not in taken:
                film[subj] = sx
                taken.add(sx)
        order = []
        for start in sorted(by_start):
            subj = by_start[start][0]
            if subj not in order:
                order.append(subj)
        speakers.append(order)
    return film, speakers


def tag_lines(block, ids, by_start):
    """Every spoken line in the official form (base-en.md 4.4):
    `<speaker phrase> (Sx) ... says ..., <d>[English] words</d>`.

    The ID goes right after the phrase that names the speaker in the line's own
    sentence (skipped when that sentence already carries an ID); a
    single-quoted line becomes `<d>[English] ...</d>` with nothing but the
    language tag and the words inside. Delivery and accent stay in the prose,
    outside `<d>`, where the beat already writes them. A line whose speaker is
    unknown is left as it is.
    """
    import re
    bounds = _sentence_bounds(block)
    # Quoted lines outside any `<d>` are tagged even when the block has some
    # `<d>` lines already (_quote_spans skips the inside of `<d>`).
    starts = [(a, b) for a, b in _quote_spans(block)]
    starts += [(m.start(), None) for m in re.finditer(r"<d>", block)]
    edits, tagged = [], set()
    for a, b in starts:
        who = by_start.get(a)
        if not who or who[0] not in ids:
            continue
        subj, end = who
        opens = max([x for x in bounds if x <= a], default=0)
        if (end is not None and end not in tagged
                and not re.search(r"\(S\d+\)", block[opens:a])):
            edits.append((end, end, f" ({ids[subj]})"))
            tagged.add(end)
        if b is not None:
            inner = block[a + 1:b].strip()
            if inner:
                # A language the author wrote (`'[Spanish] Hola'`) is kept.
                lang = "" if re.match(r"\[[^\]]+\]", inner) else "[English] "
                edits.append((a, b + 1, f"<d>{lang}{inner}</d>"))
    for a, b, rep in sorted(edits, reverse=True):
        block = block[:a] + rep + block[b:]
    return block


def bind_voices(block, bindings, speech_starts=(), names=None, seed=None,
                out=None, people=None):
    """Tie each voice to its person, inside `subject_definitions` when there is one.

    `bindings` is `[{"audio": n, "subject": num or None, "who": label}]`.

    In the definitions it is the contract's own form, `<Audio N> is the
    voice-timbre reference for <Subject N> (Sx).`, which joins the three
    labels a speaking person has -- face, voice and speaker ID -- in the one
    block where people are defined. Appended after the soundscape fields,
    without the speaker ID, two voiced people in a five-line exchange came
    back as one voice saying every line after the first (2026-09-26).

    A hop with no definitions block (a continuation) gets the same map as one
    `Voices:` paragraph before the action, naming each person as its prose
    does (`names`, `{num: name}`), with the speaker IDs. A voice on a row with
    no subject or no name keeps a trailing sentence. With `TAG_LINES` every
    spoken line also carries its ID: `(S1) <d>[English] ...</d>`.

    `seed` is the film's speaker IDs (`film_speaker_ids`); `out`, a dict,
    receives this hop's IDs.

    With more than one person on a continuation (`people` > 1) each mapped
    name is also tied to its face, when the binding carries its `picture`
    ordinal: `The barista (S1) is <Picture 1> and speaks with the voice in
    <Audio 1> ...` -- face, name and voice in one sentence, the triangle hop 1
    gets from its definitions block.
    """
    if not bindings:
        return block
    if not TAG_LINES:
        names = None
    ids, by_start = _line_speakers(block, speech_starts, names, seed)
    if isinstance(out, dict):
        out.update(ids)
    head = "subject_definitions:\n"
    at = block.find(head)
    inline, mapped, trailing = [], [], []
    for b in bindings:
        subj = b.get("subject")
        sx = f" ({ids[subj]})" if subj in ids else ""
        nm = str((names or {}).get(subj) or "").strip()
        # AUTO_TIMBRE_WORDS (chain): the clip's measured pitch, when the hop names none
        tw = f" The voice in <Audio {b['audio']}> is {b['timbre']}." if b.get("timbre") else ""
        if subj and at >= 0:
            inline.append(f"<Audio {b['audio']}> is the voice-timbre reference "
                          f"for <Subject {subj}>{sx}.{tw}")
        elif TAG_LINES and subj and nm:
            face = (f" is <Picture {b['picture']}> and"
                    if b.get("picture") and (people or 0) > 1 else "")
            mapped.append(f"{nm[0].upper() + nm[1:]}{sx}{face} speaks with the voice "
                          f"in <Audio {b['audio']}> as a timbre reference.{tw}")
        else:
            trailing.append(f"{b['who']}{sx} speaks with the voice in "
                            f"<Audio {b['audio']}> as a timbre reference.{tw}")
    if TAG_LINES:
        block = tag_lines(block, ids, by_start)
    if inline:
        at = block.find(head)
        end = block.find("\n\n", at + len(head))
        end = len(block.rstrip()) if end < 0 else end
        block = block[:end] + "\n" + "\n".join(inline) + block[end:]
    if mapped:
        para = "Voices: " + " ".join(mapped)
        ret = block.find("retention_analysis:")
        if ret >= 0:
            end = block.find("\n\n", ret)
            end = len(block.rstrip()) if end < 0 else end
            block = block[:end] + "\n\n" + para + block[end:]
        else:
            block = para + "\n\n" + block.lstrip()
    for line in trailing:
        block = block.rstrip() + "\n\n" + line
    return block


def continuity_line(subjects, subject_nums=None):
    """Identity prose for a hop that cites no photographs.

    `subject_prose` binds continuity text to picture ordinals, which makes it
    hop-1 material: repeating a `<Subject N> is the person in <Picture M>`
    block on a later hop makes that hop a second Ref2VA generate. But the text
    itself -- `locked` and `context` -- is not about a photograph. It is what
    must not change, and a hop with no reference scheduled is exactly where the
    encoder has nothing else to go on.

    So this emits the same text with **no ordinals of any kind**. No
    `<Picture N>` (which sends the encoder back to the plates -- chain_00034)
    and no `<Subject N>` (which would dangle, with no definitions block on this
    hop to bind it). One person is "The same person"; several are named, and
    fall back to "one person" only when a subject has no name.

    Returns "" when nothing is worth saying, so callers can `if p` it away.
    """
    subjects = subjects or {}
    nums = sorted(subject_nums if subject_nums is not None else subjects)
    nums = [n for n in nums if (subjects.get(n) or {})]
    if not nums:
        return ""

    solo = len(nums) == 1
    lines = []
    for num in nums:
        info = subjects.get(num) or {}
        bits = [t.strip() for t in (info.get("locked"), info.get("context"))
                if t and t.strip()]
        if not bits:
            continue
        # "The same person" reads as continuation; a bare name reads as an
        # introduction, which on a continuation hop is a new scene. With more
        # than one subject there is no way round naming them, and a `name`
        # carries its own article in practice ("the cook") -- so it is used as
        # written rather than glued behind "The same", which produced "The same
        # the cook continues".
        name = (info.get("name") or "").strip()
        if solo or not name:
            who = "The same person"
        else:
            who = name[0].upper() + name[1:]
        body = "; ".join(b.rstrip(".") for b in bits)
        lines.append(f"{who} continues, with {body}.")
    return " ".join(lines)


def describe(plan):
    """Console-auditable summary, printed once at chain start."""
    refs = plan.get("refs") or []
    subjects = plan.get("subjects") or {}
    if not refs:
        return "(no ref plan)"
    out = []
    for num in sorted(subjects):
        info = subjects[num]
        label = info.get("name") or "(unnamed)"
        out.append(f"  <Subject {num}> {label}")
    for r in refs:
        subj = f"subject {r['subject']}" if r["subject"] else "setting"
        when = "all shots" if r["shots"] is None else "shots " + ",".join(
            str(s) for s in r["shots"])
        src = r["file"] or (f"(was slot {r['legacy_slot']}, no file)"
                            if r["legacy_slot"]
                            else ("(audio only)" if r.get("voice") else "(no file)"))
        if r.get("source") == "refmod":
            src = "refmod:" + src
            if float(r.get("strength") or 1.0) != 1.0:
                src += f" @{float(r['strength']):g}"
        line = (f"  @{r['tag']:<16} {src:<28} {subj:<10} "
                f"{r['retention']:<16} {when}")
        if r.get("voice"):
            # Always its own audio block now, a video mod included: fused as
            # a clip soundtrack, the model recited the recording.
            window = window_label(r.get("voice_start"), r.get("voice_end"))
            line += ("  + voice " + r["voice"] + (" " + window if window else "")
                     + " (beside)")
        out.append(line)
    return "\n".join(out)


def missing_files(plan, wired_slots):
    """Refs that name a picture which did not load. Fatal, unlike `check`.

    A ref with no `file` at all is a legitimate half-built plan -- the Starter
    ships that way on purpose, so it runs before you have supplied anything. A
    ref that *names* `ref_face.jpg` when no such file is in `h3_refs` is a typo
    or a missing asset, and there is no reading of it under which rendering six
    hops without that picture is what the author wanted: it produces exactly the
    uncontrolled output the register exists to prevent, and the only signal used
    to be one console line under the sampler output.

    Returns a list of `(tag, file)`. The caller raises; this stays free of disk
    access, like `check`.
    """
    out = []
    for r in plan.get("refs") or []:
        if r["slot"] in wired_slots or not r["file"]:
            continue
        out.append((r["tag"], r["file"]))
    return out


def check(plan, wired_slots):
    """Warn (never raise) about refs whose picture is missing or never chosen.

    `wired_slots` is the set of derived slots whose file actually loaded, so
    the caller does the resolving and this stays free of disk access.
    """
    refs = plan.get("refs") or []
    subjects = plan.get("subjects") or {}
    warnings = []
    # A person with pictures but no continuity text still renders, but nothing
    # carries their state across the seam -- which is the failure this register
    # exists to fix, so it is worth naming.
    for num in sorted({r["subject"] for r in refs if r["subject"] is not None}):
        if num not in subjects:
            warnings.append(
                f"subject {num} has pictures but no continuity text. Add "
                f"subjects.{num}.locked to carry their identity across seams.")
    for r in refs:
        if r["slot"] in wired_slots:
            continue
        if r["legacy_slot"]:
            warnings.append(
                f"@{r['tag']} was wired to ref_image_{r['legacy_slot']}, which no "
                f"longer exists. Pick its picture in the REFERENCES rail -- this "
                f"ref is inactive until you do.")
        elif not r["file"] and not r.get("voice"):
            warnings.append(
                f"@{r['tag']} has no picture chosen. This ref is inactive.")
        elif not r["file"]:
            continue
        else:
            folder = ("models/refmods" if r.get("source") == "refmod"
                      else "the reference folder")
            warnings.append(
                f"@{r['tag']} names '{r['file']}', which is not in {folder} "
                f"or could not be read. This ref is inactive.")
    return warnings
