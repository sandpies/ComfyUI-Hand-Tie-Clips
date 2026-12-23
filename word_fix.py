"""Fix a part, with the voice: other words between the marks, or nobody speaking there.

The sound on both sides stays, so the prompt has to say what is really heard around the hole.
Whisper's words with their times are laid over the script (the script has the right spelling,
Whisper the right times); the marked words are swapped for the typed ones; the hole is moved to
word edges and made long enough for the new words. All times are on the clock of `prompt`.
Text and arithmetic only: hop_fix_node draws, `listen` is the one call to Whisper.
"""
import re

from . import dialogue_lock as _dlg
from . import patch_prompt as _pp
from . import take as _take

TAG = "HTCHopFix"
AROUND_S = (5.0, 3.0, 7.0, 1.5)    # seconds of film around the marks that are listened to
NEAR_S = 3.0          # the words this near to the marks decide which listen is used
FASTEST = 14.0        # letters a second the new words may need, or the speaker's own pace
BORROW = 3            # neighbouring words said again at most, to make room
SHORTEST_S = 0.6      # H3 needs this much to put a word between two held ones
COVER = 0.4           # a word is marked when this much of it is
RUN_ON = 30.0         # letters a second nobody speaks at: those script words were skipped
PAUSE_S = 0.3         # the shortest silence that can be meant by the marks
DIP_S = 0.06
_SAYS = re.compile(r"(?:\b(?:and|then)\s+)?(?:\b\w+ly\s+)?\b(?:says?|said|asks?|repl(?:y|ies)|answers?|adds?|"
                   r"whispers?|shouts?|speaks?|tells?\s+\w+)\b(?:\s+\w+ly)?\s*[,:]?\s*$", re.I)


_SHORT = re.compile(r'"[^"\n]?"|\u201c[^\u201d\n]?\u201d')     # "I", or nothing between the marks


def quoted(change):
    """(the words in quotes or None, what is said around them)."""
    text = " ".join(str(change or "").split())
    spans = _take.line_spans(text) or [m.span() for m in _SHORT.finditer(text)]
    if not spans:
        return None, text
    said = " ".join(_inner(text[a:b])[1] for a, b in spans)
    out = text
    for a, b in reversed(spans):
        out = out[:a].rstrip() + " " + out[b:].lstrip(" .,")
    return said.strip(), out.strip()


def _inner(q):
    """A line's (language tag, words) without its marks."""
    t = re.sub(r"</?d>|<\|cutoff\|>", " ", q).strip()
    m = re.match(r"\s*(\[[^\]]*\])\s*", t) if q.startswith("<d>") else None
    t = t[m.end():] if m else t
    if not q.startswith("<d>"):
        t = t[1:-1] if len(t) > 1 else t
    return (m.group(1) if m else ""), " ".join(t.split())


def letters(words):
    return sum(max(1, len(re.sub(r"\W", "", w))) for w in words)


# -- the script ----------------------------------------------------------------------------

def read(prompt, clip_s):
    """The description as (fields, body name, look, setups, rows). A row is one beat, or one
    spoken line of it: then it has `words`."""
    fields = _pp.split_fields(str(prompt or "").replace("\r\n", "\n"))
    name = next((n for n in _pp._BODY if any(f == n for f, _ in fields)), None)
    if name is None:
        raise ValueError(f"{TAG}: this hop's prompt has no detailed_description")
    body = next(t for f, t in fields if f == name).split(":", 1)[1]
    look, setups, beats, timed = _pp.parse_timeline(body, float(clip_s))
    if not timed:
        text = body.strip()
        cut = re.search(r"\[Shot\s+\d+\]\s*", text)
        look, text = (text[:cut.start()].strip(), text[cut.end():]) if cut else ("", text)
        if not cut:
            first = re.match(r"[^.!?]*[.!?]\s*", text)
            if first and not _take.line_spans(first.group(0)) and first.end() < len(text) \
                    and not re.search(r"['\"\u201c]", first.group(0)):
                look, text = first.group(0).strip(), text[first.end():]
        text = re.sub(r"\[Shot\s+\d+\]\s*", "", text)
        beats = [{"shot": 1, "start": 0.0, "end": float(clip_s), "text": text, "at": True}]
    rows = []
    for b in beats:
        text, at = b["text"], 0
        spans = _take.line_spans(text)
        if not spans:
            if timed and _take.LINE_ENDING not in text:
                rows.append({**b, "words": None})
            continue
        size, total = b["end"] - b["start"], max(1, len(text))
        for i, (x, y) in enumerate(spans):
            to = len(text) if i == len(spans) - 1 else y
            tag, words = _inner(text[x:y])
            rows.append({**b, "start": b["start"] + size * at / total, "end": b["start"] + size * to / total,
                         "pre": text[at:x], "mark": text[x:y], "tag": tag, "words": words.split(),
                         "post": text[y:to]})
            at = y
    return fields, name, look, setups, rows


def _spread(words, a, b, line, **kw):
    """`words` over [a, b], each as long as its letters."""
    total, t, out = letters([w for w in words]), a, []
    for w in words:
        e = t + (b - a) * letters([w]) / total
        out.append({"t0": t, "t1": e, "text": w, "line": line, **kw})
        t = e
    return out


def lay(rows, heard):
    """What is said, word by word: [{t0, t1, text, line (row index or None), skipped}]. Spelled as
    in the script where it can be matched. `heard` None = nobody listened: the script's times."""
    lines = [i for i, r in enumerate(rows) if r["words"]]
    flat = [(i, w) for i in lines for w in rows[i]["words"]]
    guess = [x for i in lines for x in _spread(rows[i]["words"], rows[i]["start"], rows[i]["end"], i)]
    own = [k for k, (_i, w) in enumerate(flat) for _ in _dlg._norm(w)]
    if heard is None or (flat and not own):         # no model, or a script Whisper's match cannot read
        return guess
    raw = [str(w).strip() for w, _a, _b in heard if _dlg._norm(w)]
    got = _dlg.align_words(heard, [w for _i, w in flat])
    if not raw:
        return []
    out, run, last = [], [], None

    def flush(upto):
        nonlocal run
        gap = flat[last + 1:upto] if last is not None and upto is not None else []
        if gap and run and letters([w for _i, w in gap]) <= RUN_ON * (run[-1]["t1"] - run[0]["t0"]):
            a, b = run[0]["t0"], run[-1]["t1"]
            some = _spread([w for _i, w in gap], a, b, None)
            for x, (i, _w) in zip(some, gap):
                x["line"] = i
            out.extend(some)
        else:
            for x in run:                   # not between two words of one line
                x["stray"] = x["stray"] or upto is None or flat[last][0] != flat[upto][0]
            out.extend(run)
            if gap:
                t = out[-1]["t1"] if out else 0.0
                out.extend({"t0": t, "t1": t, "text": w, "line": i, "skipped": True} for i, w in gap)
        run = []
    for word, (a, b, j) in zip(raw, got):
        if j is None or (last is not None and own[min(j, len(own) - 1)] <= last):
            if j is not None:                       # one script word heard as two
                out[-1]["t1"] = max(out[-1]["t1"], b)
                continue
            run.append({"t0": a, "t1": b, "text": word, "line": None, "stray": last is None})
            continue
        k = own[j]
        flush(k)
        out.append({"t0": a, "t1": b, "text": flat[k][1], "line": flat[k][0]})
        last = k
    flush(None)
    # a word that is not in the script belongs to whoever speaks next to it
    known = [x for x in out if x["line"] is not None]
    for x in out:
        if x["line"] is None and known:
            x["line"] = min(known, key=lambda y: max(y["t0"] - x["t1"], x["t0"] - y["t1"], 0.0))["line"]
    return out


# -- the hole ------------------------------------------------------------------------------

def marked(said, a, b):
    """Indices of the words between the marks."""
    hit = [i for i, x in enumerate(said)
           if (a <= x["t0"] <= b if x["t1"] <= x["t0"]
               else min(b, x["t1"]) - max(a, x["t0"]) >= COVER * (x["t1"] - x["t0"]))]
    if not hit:
        # no whole word: the one they touch most, unless they hold a pause
        part = [(min(b, x["t1"]) - max(a, x["t0"]), i) for i, x in enumerate(said)
                if min(b, x["t1"]) > max(a, x["t0"])]
        if part and (b - a) - sum(d for d, _i in part) < PAUSE_S:
            hit = [max(part)[1]]
    return list(range(hit[0], hit[-1] + 1)) if hit else []


def hole(said, a, b, limit, words=None):
    """(from, to, indices taken out, words to say): the marks moved to word edges, and opened up to
    the silence and then to the neighbours of the same line until `words` fit."""
    at = marked(said, a, b)
    first = at[0] if at else next((i for i, x in enumerate(said) if x["t0"] >= (a + b) / 2), len(said))
    last = at[-1] if at else first - 1
    words = list(words or [])

    def walls():
        lo = said[first - 1]["t1"] if first > 0 else limit[0]
        hi = said[last + 1]["t0"] if last + 1 < len(said) else limit[1]
        return max(limit[0], lo), min(limit[1], hi)
    lo, hi = walls()
    a0 = min([a] + [said[i]["t0"] for i in at])
    b0 = max([b] + [said[i]["t1"] for i in at])
    a, b = min(max(a0, lo), hi), max(min(b0, hi), lo)
    line = said[at[0]]["line"] if at else None
    own = [x for x in said if line is not None and x["line"] == line and x["t1"] > x["t0"]]
    pace = letters([x["text"] for x in own]) / sum(x["t1"] - x["t0"] for x in own) if own else 0.0
    pace = min(max(FASTEST, pace), RUN_ON)
    ask = letters(words) / pace             # a neighbour said again brings its own time along
    need = max(SHORTEST_S, ask) if words else PAUSE_S
    borrowed = 0
    while b - a < need - 1e-6:
        lo, hi = walls()
        more = need - (b - a)
        left, right = max(0.0, a - lo), max(0.0, hi - b)
        if left + right > 1e-6:
            x = min(left, max(more / 2, more - right))
            a, b = a - x, b + min(right, more - x)
            continue
        near = [] if not words else [(said[i]["t1"] - said[i]["t0"], i) for i in (first - 1, last + 1)
                if 0 <= i < len(said) and said[i]["line"] == line and line is not None
                and said[i]["t0"] >= limit[0] - 1e-6 and said[i]["t1"] <= limit[1] + 1e-6]
        if not near or borrowed >= BORROW or more < 0.1 * need:     # not a whole word for that little
            break
        borrowed += 1
        _d, i = min(near)
        a, b = min(a, said[i]["t0"]), max(b, said[i]["t1"])
        if i < first:
            first, words = i, [said[i]["text"]] + words
        else:
            last, words = i, words + [said[i]["text"]]
        ask += said[i]["t1"] - said[i]["t0"]
        need = max(SHORTEST_S, ask)
    return a, b, list(range(first, last + 1)), words


def dip(wav, sr, t):
    """The quietest 20 ms next to `t`: the least audible place to change over."""
    m = _dlg._mono(wav)
    f = max(1, int(round(0.02 * sr)))
    best = None
    for k in range(-int(DIP_S / 0.02), int(DIP_S / 0.02) + 1):
        i = int(round(t * sr)) + k * f - f // 2
        if i < 0 or i + f > int(m.shape[-1]):
            continue
        e = float(m[i:i + f].float().pow(2).mean())
        if best is None or e < best[0] * 0.98 or (e <= best[0] and abs(k) < abs(best[1])):
            best = (e, k)
    return t + (best[1] * 0.02 if best else 0.0)


# -- the prompt ----------------------------------------------------------------------------

def _speaker(row):
    return _take._speaker(row["pre"]) or ""


def _quote(row, words):
    text = " ".join(words)
    if row["mark"].startswith("<d>"):
        return f"<d>{row['tag'] + ' ' if row['tag'] else ''}{text}</d>"
    return row["mark"][0] + text + {"\u201c": "\u201d", "\u2018": "\u2019"}.get(row["mark"][0], row["mark"][0])


def _punctuate(words, old):
    """The new last word ends as the one it replaces did."""
    end = re.search(r"[.,!?\u2026;:]+$", old[-1]) if old else None
    if words and end and not re.search(r"[.,!?\u2026;:]$", words[-1]):
        words = words[:-1] + [words[-1] + end.group(0)]
    return words


def plan(prompt, clip_s, heard, a, b, change, limit=None):
    """Everything about one voice fix that does not need the model.
    -> {a, b (the hole), want (the words said in it), was, notes, script} for `text`."""
    script = read(prompt, clip_s)
    rows = script[4]
    said = lay(rows, heard)
    limit = limit or (0.0, float(clip_s))
    typed, extra = quoted(change)
    notes = [] if heard is not None else ["no listening model: the words' times are a guess from the script"]
    if typed is None:
        if not extra:
            raise ValueError(f"{TAG}: write what should happen there")
        lo, hi, out, _w = hole(said, a, b, limit)
        return {"a": lo, "b": hi, "want": [], "was": [said[i]["text"] for i in out], "notes": notes,
                "script": script, "said": said, "out": out, "owner": None, "extra": extra, "quiet": True}
    if not typed:
        raise ValueError(f"{TAG}: the quotes are empty. Without quotes, nobody speaks there.")
    at = marked(said, a, b)
    lines = [said[i]["line"] for i in at if said[i]["line"] is not None]
    who = sorted({_speaker(rows[i]) for i in lines})
    if len(who) > 1:
        raise ValueError(f"{TAG}: two people speak between the marks. Mark one of them at a time.")
    owner = max(set(lines), key=lines.count) if lines else None
    rest = _SAYS.sub("", extra).strip(" ,.:")
    if owner is None:
        if not _take._speaker(extra) and not re.search(r"\w", rest):
            raise ValueError(f"{TAG}: nobody speaks between the marks. Say who does, like: she says, \"{typed}\"")
        extra_line = " ".join(str(change).split())
    else:
        extra_line = ""
    words = _punctuate(typed.split(), [said[i]["text"] for i in at])
    lo, hi, out, words = hole(said, a, b, limit, words)
    old = [said[i] for i in out if said[i]["t1"] > said[i]["t0"]]
    was = letters([x["text"] for x in old]) / sum(x["t1"] - x["t0"] for x in old) if old else 0.0
    if letters(words) / max(0.05, hi - lo) > max(_take.FLOW_FAST, 1.15 * was):
        notes.append("the new words are a lot for this stretch and may sound rushed: mark more, or say less")
    return {"a": lo, "b": hi, "want": words, "was": [said[i]["text"] for i in out], "notes": notes,
            "script": script, "said": said, "out": out, "owner": owner, "new": extra_line,
            "extra": rest if owner is not None and len(rest.split()) > 2 else "", "quiet": False}


def text(p, window_s):
    """The prompt for the window: every line as it is heard there, with the new words in place."""
    fields, name, look, setups, rows = p["script"]
    w0, w1 = float(window_s[0]), float(window_s[1])
    lo, hi, said = p["a"], p["b"], p["said"]
    gone = set(p["out"])
    parts = {}                                      # (row, 0 before / 1 after a silent hole) -> words
    for i, x in enumerate(said):
        if i in gone or x.get("skipped") or x.get("stray") or x["line"] is None or x["t1"] <= w0 or x["t0"] >= w1:
            continue
        parts.setdefault((x["line"], int(p["quiet"] and x["t0"] + x["t1"] > lo + hi)), []).append(
            (x["t0"], x["t1"], x["text"]))
    if p["owner"] is not None:
        parts.setdefault((p["owner"], 0), []).append((lo, hi, " ".join(p["want"])))
    beats = []
    for (i, _after), ws in parts.items():
        r, ws = rows[i], sorted(ws)
        begun = any(x["line"] == i and x["t1"] <= ws[0][0] + 1e-6 and not x.get("skipped")
                    and k not in gone for k, x in enumerate(said))
        pre = r["pre"]
        if begun and _take._speaker(pre):
            pre = _take._onward(pre.rstrip(" ,:")).rstrip(" ,:") + ", "
        more = " " + _pp._sentence(p["extra"][:1].upper() + p["extra"][1:]) if i == p["owner"] and p["extra"] else ""
        beats.append({"shot": r["shot"], "at": r["at"], "start": max(ws[0][0], w0), "end": min(ws[-1][1], w1),
                      "text": (pre + _quote(r, [w for _a, _b, w in ws]) + r["post"]).strip() + more})
    shot = next((r for r in reversed(rows) if r["start"] <= lo + 1e-6), rows[0] if rows else None)
    mine = {"shot": shot["shot"] if shot else 1, "at": shot["at"] if shot else True, "start": lo, "end": hi}
    if p["quiet"]:
        line = p["extra"]
        if not re.search(r"\blips?\b|\bmouth\b", line, re.I):
            line = line.rstrip(" .!,") + ", lips closed"
        beats.append({**mine, "text": _pp._sentence(line)})
    elif p["owner"] is None:
        new = p["new"]
        beats.append({**mine, "text": new if re.search(r"[.!?][\"'\u201d]$", new) else _pp._sentence(new)})
    beats.sort(key=lambda x: (x["start"], x["end"]))
    for x, y in zip(beats, beats[1:]):
        x["end"] = min(x["end"], max(y["start"], x["start"] + _pp.SLIVER))
        y["start"] = max(y["start"], x["end"])
    for r in rows:                                  # what is only done keeps the time the voices leave
        if r["words"] is not None:
            continue
        free, t = [], max(r["start"], w0)
        for x in beats:
            if x.get("act"):
                continue
            if x["start"] > t:
                free.append((t, min(x["start"], r["end"], w1)))
            t = max(t, x["end"])
        free.append((t, min(r["end"], w1)))
        s, e = max(free, key=lambda f: f[1] - f[0])
        if e - s >= _pp.SLIVER:
            txt = _pp._CUT_RE.sub("", r["text"]) if r["start"] < w0 - 0.01 else r["text"]
            beats.append({"shot": r["shot"], "at": r["at"], "start": s, "end": e, "act": True, "text": txt})
    beats.sort(key=lambda x: x["start"])
    pieces = [{**x, "start": x["start"] - w0, "end": x["end"] - w0, "text": _pp._shift(x["text"], w0, w1)}
              for x in beats if x["end"] - x["start"] >= _pp.SLIVER / 2]
    setups = {k: (t, _pp._shift(x, w0, w1)) for k, (t, x) in setups.items()}
    inner, shots = _pp._emit(look, setups, pieces, w0)
    out = []
    for f, chunk in fields:
        if f == name:
            chunk = f"{name}:\n{inner}{chunk[len(chunk.rstrip()):]}"
        elif shots:
            chunk = _pp._renumber(chunk, shots)
        out.append(chunk)
    return "".join(out).strip()


# -- listening -----------------------------------------------------------------------------

def _ear(wav, sr, i, j, language):
    """Whisper's words in samples [i, j) of `wav`, on the clock of `wav`; None = it did not work."""
    from . import hear as _hear  # noqa: PLC0415
    part = wav[..., i:j].float()
    got = _hear.transcribe_words(part, sr, language)
    if got is None:
        return None
    words = _dlg.end_words(_dlg.loud_words(got[1], part, sr), part, sr)
    return [(w, t0 + i / sr, t1 + i / sr) for w, t0, t1 in words]


def listen(wav, sr, a, b, language=None, script=()):
    """[(word, from, to)] around [a, b] seconds of `wav` ([C, T]), or None without a model.
    Whisper can stop at a pause and leave out all that follows, depending on where its piece of
    sound starts (chain_00521: a whole line unheard). So a piece that does not reach past the
    marks is tried again from other starts, and the one with most of the `script` counts."""
    from . import hear as _hear  # noqa: PLC0415
    if not _hear.available():
        return None
    best, end = None, float(wav.shape[-1]) / sr
    for around in AROUND_S:
        t0, t1 = max(0.0, a - around), min(end, b + around)
        got = _ear(wav, sr, int(t0 * sr), int(t1 * sr), language)
        if got is None:
            continue
        near = [x for x in got if x[2] > a - NEAR_S and x[1] < b + NEAR_S]
        score = sum(1 for _a, _b, j in _dlg.align_words(near, script) if j is not None) if script else len(near)
        # a hole inside a sentence, a word of a second: its times are off (heard: "This is" 2 s early)
        odd = sum(1 for x, y in zip(near, near[1:]) if y[1] - x[2] > 1.0 and str(x[0]).strip()[-1:] not in ".,!?\u2026") \
            + sum(1 for x in near if x[2] - x[1] > _dlg.MAX_WORD_S)
        score -= 2 * odd
        if best is None or score > best[0]:
            best = (score, got)
        if not odd and heard_in(got, a, b) and got[-1][2] >= min(b + 1.5, end - 1.0):
            break
    return best[1] if best else None


def script_words(prompt, clip_s):
    return [w for r in read(prompt, clip_s)[4] for w in r["words"] or []]


def heard_in(heard, a, b):
    return " ".join(str(w).strip() for w, t0, t1 in heard or []
                    if min(b, t1) - max(a, t0) >= COVER * max(0.02, t1 - t0))


def same(x, y):
    return _dlg._norm(x) == _dlg._norm(y)
