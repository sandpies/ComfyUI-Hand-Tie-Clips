"""Take = shot: one prompt layout for every window of a sand_tie take (2026-11-01).

A take is one continuous shot (pin_mech=sand_tie: one latent, its hops are context
windows). Two layers per window:

- SHOT layer, the same words in every window of the take: the take's first beat's lead
  (its untimed opening sentences: framing, place, camera) and its directives. Nothing
  tells a window it is a new shot.
- ACTION layer, on the TAKE's clock: every timed sentence ("At 00:02.000-00:06.000,
  ...") of every beat is placed on one timeline. The overlap between two windows is the
  same frames, so it is described ONCE: it belongs to the earlier beat (whose window
  draws it; the next window holds it). Each window gets its slice, re-clocked to the
  window. A line still being spoken there keeps its action in the next window but not
  its words: written out again, they ask the next window to say the whole line again.

Pure Python; no torch, no ComfyUI.
"""
import copy
import difflib
import re

try:
    from . import hand_tie as _ht
except ImportError:          # imported on its own (tools/check_take.py)
    import hand_tie as _ht

WINDOW_TAIL = "window"   # a tail value with no sentence in directives.VOCAB
SNAP_S = 0.5             # a hop's last moment ending this close to its real end ends there

_TIMED = re.compile(
    r"\bAt\s+(\d+):(\d+(?:\.\d+)?)\s*[-–]\s*(\d+):(\d+(?:\.\d+)?)\s*,\s*")


def parse_beat(text):
    """-> (lead, [(t0, t1, sentence)]) or None when the beat carries no timed sentence."""
    text = str(text or "").strip()
    ms = list(_TIMED.finditer(text))
    if not ms:
        return None
    lead = text[:ms[0].start()].strip()
    events = []
    for k, m in enumerate(ms):
        end = ms[k + 1].start() if k + 1 < len(ms) else len(text)
        t0 = int(m.group(1)) * 60 + float(m.group(2))
        t1 = int(m.group(3)) * 60 + float(m.group(4))
        body = text[m.end():end].strip()
        if body and t1 > t0:
            events.append((t0, t1, body))
    return lead, events


def _clock(t):
    t = max(0.0, float(t))
    return f"{int(t // 60):02d}:{t - 60 * int(t // 60):06.3f}"


def _render(lead, events):
    parts = [lead.strip()] if lead.strip() else []
    for t0, t1, body in events:
        parts.append(f"At {_clock(t0)}-{_clock(t1)}, {body}")
    return " ".join(parts)


_DOUBLE = re.compile(r'"[^"\n]{2,}"|\u201c[^\u201d\n]{2,}\u201d')
# Quoted lettering is something to see, not a line: "the sign reads 'OPEN'".
_LETTERING = re.compile(
    r"\b(?:signs?|posters?|banners?|labels?|logos?|lettering|text|title[ds]?|named|called|"
    r"the words?|printed|written|painted|neon|reads?|reading|says?\s+on\s+it)\b[\s,:]*$", re.I)
LINE_ENDING = "finishing the line already being spoken"


def line_spans(body):
    """[(start, end)] of every spoken line in `body`, marks included; not quoted lettering."""
    spans = [(m.start(), m.end()) for m in re.finditer(r"<d>.*?</d>", body, re.S)]
    for a, b in ([(x, y + 1) for x, y in _ht.quote_spans(body)]
                 + [m.span() for m in _DOUBLE.finditer(body)]):
        if not any(a < y and x < b for x, y in spans) and not _LETTERING.search(body[:a]):
            spans.append((a, b))
    return sorted(spans)


def without_lines(body):
    """`body` with every spoken line's words replaced by LINE_ENDING; the action, the
    speaker and any quoted lettering stay."""
    body = str(body or "")
    for a, b in reversed(line_spans(body)):
        inside = re.sub(r"</?d>|<\|cutoff\|>", "", body[a:b]).rstrip("'\"\u201d ")
        rest = body[b:]
        # The line's own full stop ended the sentence when a new one (or nothing) follows.
        stop = "." if inside[-1:] in ".!?\u2026" and re.match(r"\s*(?:$|[A-Z@<])", rest) else ""
        body = body[:a] + LINE_ENDING + stop + rest
    return body


# --- talking through a join ---------------------------------------------------------
# Lines on both sides of a join are one speech. A line that ends with its hop leaves a pause
# or invented words there, and a hop that holds half a word it was never told gets it wrong
# (chain_00504 / 00505). So the words are dealt out by time, a hop always hands over in the
# middle of a sentence, and the next hop is given the words inside its overlap.
FLOW_GAP_S = 0.5         # a line starting this soon after the overlap follows on from the last
FLOW_RATE = 11.5         # letters a second: H3's own pace on the measured takes (10.9-12.6)
FLOW_SLOW = 10.0         # a hop is never filled slower than this
FLOW_FULL = 13.0         # the fastest a line is asked for
FLOW_SETTLE = (0.6, 0.25)  # after a join, before a new action / a new line starts
FLOW_NAME = 3            # held words a prompt names at most: with 4 or more H3 starts the line over
FLOW_PAST_S = 0.5        # a hop is asked for this much more of its line than fits before a join
_WORD = re.compile(r"[a-z0-9']+")
FLOW_SEEN = 0.8          # seconds a moment without a line keeps at least
FLOW_FAST = 15.0         # past this the lines do not fit the shots
FLOW_KEEP = 3            # words a hop keeps at least
_WHO = re.compile(r"@[A-Za-z0-9_]+|<Subject \d+>")
_SID = re.compile(r"\(S\d+\)")
_VOICED = re.compile(r"\b(?:laugh|giggl|chuckl|sigh|hum|sing|gasp|whisper|talk|speak|shout|cheer|scream|"
                     r"cr(?:y|ies)|sob|yawn|cough|whistl|lips?|mouth)", re.I)
_PRON = re.compile(r"\b(she|he|they)\b", re.I)


def _size(word):
    return max(1, sum(1.6 if c > "\u3040" else 1 for c in word if c.isalnum()))


def _pause(word):
    """The pause after a word, in letters: a full stop holds about 0.45 s (chain_00506)."""
    end = word.rstrip("'\"\u201d\u2019)")[-1:]
    return 5.0 if end and end in ".!?\u2026" else 1.5 if end and end in ",;:" else 0.0


def _cost(words):
    return sum(_size(w) + _pause(w) for w in words)


def _said(body):
    """(before, language tag, words, after) of a moment with exactly one spoken line whose
    words are separated by spaces; else None."""
    spans = line_spans(body)
    if len(spans) != 1:
        return None
    a, b = spans[0]
    raw = re.sub(r"</?d>|<\|cutoff\|>", " ", body[a:b]).strip().strip("'\"\u201c\u201d").strip()
    tag = re.match(r"\[[^\]]*\]", raw)
    words = (raw[tag.end():] if tag else raw).split()
    if not words or any(_size(w) > 24 or re.search(r"[\u3040-\u30ff\u3400-\u9fff\u0e00-\u0e7f]", w)
                        for w in words):
        return None
    return body[:a].rstrip(), (tag.group(0) if tag else "[English]"), words, body[b:]


def _same_speaker(p, q):
    a, b = p[0], q[0]
    for rx in (_SID, _WHO):
        x, y = rx.findall(a), rx.findall(b)
        if x and y:
            return x[-1] == y[-1]
    if len(set(_WHO.findall(a + b))) > 1:
        return False
    x, y = _PRON.findall(a), _PRON.findall(b)
    return not (x and y) or x[-1].lower() == y[-1].lower()


def _deal(words, secs):
    """Split one speech over hops lasting `secs`: every hop but the last is filled."""
    # one even pace over the whole speech, so no time is left over at its end
    rate = max(FLOW_SLOW, _cost(words) / max(0.1, sum(secs)))
    out, i = [], 0
    for k, t in enumerate(secs[:-1]):
        room = len(words) - FLOW_KEEP * (len(secs) - 1 - k)      # what the later hops need
        n, got = i, 0
        while n < room and got + 0.5 * _size(words[n]) <= t * rate:
            got += _cost(words[n:n + 1])
            n += 1
        n = max(n, min(i + FLOW_KEEP, room))
        # never hand over at or just after the end of a sentence: that is where she pauses
        n = min((m for m in range(max(i + 1, n - 4), min(room, n + 4) + 1)),
                key=lambda m: (5 * bool(_pause(words[m - 1]))
                               + 3 * any(_pause(w) > 2 for w in words[max(i, m - 3):m - 1])
                               + _cost(words[min(m, n):max(m, n)]) / 5), default=n)
        out.append(words[i:n])
        i = n
    return out + [words[i:]], rate


def _held(words, secs, ov):
    """The last words of a hop's `words` that fall in its last `ov` seconds, by letters
    (measured on chain_00505: "their cinnamon", "really have to")."""
    budget, back, got = ov * _cost(words) / max(0.1, secs), [], 0
    for w in reversed(words):
        gap = _pause(w) if back else 0.0         # the last word is cut off, no pause yet
        if got + gap + 0.5 * _size(w) > budget:
            break
        back.insert(0, w)
        got += gap + _size(w)
    return back or words[-1:]


_ONGOING = re.compile(r"\b(?:keeps?|continues?|still|while|goes on|as (?:she|he|they))\b|(?:\b(?:is|are|and)|,)\s+\w+ing\b", re.I)


def _speaker(pre):
    """Who the words before a line name as its speaker, or None."""
    last = sentences(pre)[-1:] or [""]
    m = _WHO.search(last[0]) or _PRON.search(last[0])
    return m.group(0) if m else None


def _onward(pre):
    """The words before a line, for the hop that carries it on: what its speaker did to open
    it is done ("sits down and says": he sat down twice, chain_00516); what goes on stays."""
    who = _speaker(pre)
    return pre if who is None or _ONGOING.search(pre) else f"{who} goes on"


def _past(words, secs):
    """The next words of a line cut by a join, asked for as well: a hop that gets to the cut
    early says the real next word, not a made-up one (chain_00511). What it did not reach is
    heard and handed on, so this needs the listening step."""
    if secs <= 0 or not all(re.search(r"[a-z0-9]", w.lower()) for w in words):
        return []
    n = 0
    while n < len(words) - 1 and _cost(words[:n]) < secs * FLOW_RATE:
        n += 1
    return words[:n]


def _line(part, words, cut=False, joined=False):
    pre, tag, _w, post = part
    if joined and not re.search(r"\bsame (?:sentence|breath)\b", pre, re.I):
        pre = pre.rstrip(" ,:") + ", in the same breath,"
    return f"{pre} <d>{tag} {' '.join(words)}{'<|cutoff|>' if cut else ''}</d>{post}"


def _need(moment):
    """The seconds a moment needs: its lines at a natural pace, or a moment to be seen."""
    words = [w for a, b in line_spans(moment[2])
             for w in re.sub(r"</?d>|<\|cutoff\|>|\[[^\]]*\]", " ", moment[2][a:b]).split()]
    span = moment[1] - moment[0]
    return _cost(words) / FLOW_FULL if words else min(span, FLOW_SEEN)


def _wait(moments, out):
    """One hop's moments when the first of them can only start at `out`: they keep their
    order, each takes what it needs, and what is left over is shared."""
    if not moments or moments[0][0] >= out:
        return moments
    end = max(m[1] for m in moments)
    out = min(out, end - 0.4 * len(moments))
    need = [_need(m) for m in moments]
    f = min(1.0, (end - out) / max(1e-6, sum(need)))
    done, cur = [], out
    for k, m in enumerate(moments):
        a = max(cur, m[0]) if f >= 1.0 else cur
        a = min(a, end - f * sum(need[k:]))
        b = end if k == len(moments) - 1 else min(max(m[1], a + f * need[k]), end - f * sum(need[k + 1:]))
        done.append((a, b) + tuple(m[2:]))
        cur = b
    return done


def flows(text):
    """Whether `text` (a compiled beat) is part of a speech dealt out over its hops."""
    return "<|cutoff|>" in str(text) or "in the same breath, <d>" in str(text)


def flow(line, starts, ends, ov, say=lambda _m: None, joins=None, past=0.0):
    """Let speech run through the joins. `line` = the take's moments [(t0, t1, body, hop)],
    sorted. -> (moments, {hop: (moment before, moment, its text with the overlap's words)})."""
    line, n = list(line), len(starts)
    says = [_said(e[2]) for e in line]

    def _pair(j):          # (last moment of hop j, first spoken moment of hop j + 1) or None
        mine = [i for i, e in enumerate(line) if e[3] == j]
        nxt = [i for i, e in enumerate(line) if e[3] == j + 1]
        if not mine or not nxt or not says[mine[-1]] or line[mine[-1]][1] < ends[j] - 0.05:
            return None
        b = next((i for i in nxt if line_spans(line[i][2])), None)
        if b is None or not says[b] or line[b][0] - ends[j] > FLOW_GAP_S:
            return None
        return (mine[-1], b) if _same_speaker(says[mine[-1]], says[b]) else None

    runs, j = [], 0
    while j < n - 1:
        p = _pair(j)
        if p is None:
            j += 1
            continue
        run = [p[0], p[1]]
        j += 1
        while j < n - 1:
            q = _pair(j)
            if q is None or q[0] != run[-1]:
                break
            run.append(q[1])
            j += 1
        runs.append(run)
    carry, drop = {}, set()
    for run in runs:
        words = [w for i in run for w in says[i][2]]
        if len(words) < FLOW_KEEP * len(run):
            continue
        for i in run[1:]:            # the speech goes on from the join itself
            t0 = ends[line[i][3] - 1]
            drop |= {k for k, e in enumerate(line) if e[3] == line[i][3] and e[0] < line[i][0]}
            line[i] = (t0,) + line[i][1:]
        secs = [line[i][1] - line[i][0] for i in run]
        parts, rate = _deal(words, secs)
        if rate > FLOW_FAST:
            say(f"hops {line[run[0]][3] + 1}-{line[run[-1]][3] + 1}: the lines need about "
                f"{_cost(words) / FLOW_RATE:.0f} s and have {sum(secs):.0f} s; "
                "shorten them or give the shots more time")
        # words dealt forward can leave the last line short: what follows it starts sooner
        z, end = run[-1], line[run[-1]][0] + _cost(parts[-1]) / FLOW_FULL
        if (z + 1 < len(line) and line[z + 1][3] == line[z][3] and line[z][1] - end > 0.5
                and line[z + 1][0] >= line[z][1] - 0.05):
            line[z + 1] = (end,) + line[z + 1][1:]
            line[z] = (line[z][0], end) + line[z][2:]
        elif z + 1 == len(line) and ends[line[z][3]] - end > 0.5:   # nothing follows: she would talk on
            line.append((end, ends[line[z][3]], "the look holds", line[z][3]))
            says.append(None)
            line[z] = (line[z][0], end) + line[z][2:]
        # what comes after the last word is given closed lips, or H3 fills it with talk
        if (z + 1 < len(line) and line[z + 1][3] == line[z][3]
                and not any(line_spans(e[2]) or _VOICED.search(e[2]) for e in line[z + 1:])):
            e = line[z + 1]
            line[z + 1] = e[:2] + (e[2].rstrip().rstrip(".") + ", with closed lips, and the room is quiet.", e[3])
        more = [_past(p, past) for p in parts[1:]] + [[]]
        for k, i in enumerate(run):
            last = k == len(run) - 1
            old = line[i]
            if k:
                back = _held(parts[k - 1], secs[k - 1], ov)
                if joins is not None:
                    joins[old[3]] = len(back) + len(more[k - 1])
                carry[old[3]] = (run[k - 1], i, _line(says[i], back + parts[k] + more[k], not last, True))
                say(f"hop {old[3] + 1}: the speech runs through the join: \"...{' '.join(back)} | "
                    f"{' '.join(parts[k][:3])}...\"")
            line[i] = old[:2] + (_line(says[i], parts[k] + more[k], not last, bool(k)), old[3])
    # One timeline for the whole take: a line gets the seconds it needs, what comes after it
    # waits, and a line that is being said when a join comes is carried over it.
    inside = {i for run in runs for i in run}
    order = sorted((i for i in range(len(line)) if i not in drop), key=lambda i: (line[i][0], i))
    total, cur = max(ends), 0.0
    need = {i: _need(line[i]) for i in order}
    late = sum(need[i] for i in order)
    if late > total:
        say(f"the lines and moments need about {late:.0f} s and the take has {total:.0f} s; "
            "shorten them or give the shots more time")
        need = {i: x * total / late for i, x in need.items()}       # every moment gives a little
    rest = sum(need.values())                    # what is still to come needs this long
    for i in order:
        t0, t1, body, _j = line[i]
        t0 = min(t0, total - rest)               # it may have to start early, never crushed
        rest -= need[i]
        if i in inside:                          # one speech over the joins: already dealt out
            line[i] = (min(max(t0, cur), t1 - 0.4),) + line[i][1:]
            cur = t1
            continue
        a = max(t0, cur)
        if a <= t0 + 1e-6 and t1 - t0 >= need[i] - 1e-6:
            b = t1                               # on time and long enough: as written
        else:
            b = max(t1, a + need[i])
        b = min(b, max(a + need[i], total - rest))
        j = next((k for k in range(n) if a < ends[k] - 1e-6), n - 1)
        cut = ends[j]
        if not says[i] and line_spans(body) and j < n - 1 and a < cut - 0.05 and b > cut + 0.05:
            # a line that cannot be split stays whole, on one side of the join
            if cut - a >= 0.8 * need[i]:
                b = cut
            else:
                a, b, j = cut, cut + (b - a), j + 1
        elif says[i] and j < n - 1 and a < cut - 0.05 and b > cut + 0.05:
            words, m, got = says[i][2], 0, 0.0
            pace = _cost(words) / (b - a)
            while m < len(words) and got + 0.5 * _size(words[m]) <= pace * (cut - a):
                got += _cost(words[m:m + 1])
                m += 1
            if m < FLOW_KEEP:                    # hardly begun: it starts with the next hop
                a, b, j = cut, cut + (b - a), j + 1
            elif len(words) - m < FLOW_KEEP:     # nearly done: it ends with this one
                b = cut
            else:
                back, ext = _held(words[:m], cut - a, ov), _past(words[m:], past)
                if joins is not None:
                    joins[j + 1] = len(back) + len(ext)
                on = (_onward(says[i][0]),) + tuple(says[i][1:])
                carry[j + 1] = (i, len(line), _line(on, back + words[m:], False, True))
                line.append((cut, b, _line(on, words[m:], False, True), j + 1))
                line[i] = (a, cut, _line(says[i], words[:m] + ext, True), j)
                cur = b
                say(f"hop {j + 2}: the line goes on over the join: \"...{' '.join(back)} | "
                    f"{' '.join(words[m:][:3])}...\"")
                continue
        line[i], cur = (a, b, body, j), b
    keep = sorted((i for i in range(len(line)) if i not in drop), key=lambda i: (line[i][0], line[i][1]))
    at = {i: k for k, i in enumerate(keep)}
    return [line[i] for i in keep], {h: (at[a], at[b], t) for h, (a, b, t) in carry.items()}


# --- the next hop is written from what was really said ------------------------------
def _timeline(text):
    """(before, [[t0, t1, sentence]], after) of an assembled prompt's action line, or None."""
    text = str(text or "")
    m = _TIMED.search(text)
    if not m:
        return None
    end = text.find("\n", m.start())
    end = len(text) if end < 0 else end
    return text[:m.start()], [list(e) for e in parse_beat(text[m.start():end])[1]], text[end:]


def spoken(text):
    """The lines of an assembled prompt in order: [(moment index, [words])]."""
    tl = _timeline(text)
    out = []
    for i, (_a, _b, body) in enumerate(tl[1] if tl else []):
        for a, b in line_spans(body):
            raw = re.sub(r"</?d>|<\|cutoff\|>", " ", body[a:b]).strip().strip("'\"\u201c\u201d").strip()
            out.append((i, re.sub(r"^\[[^\]]*\]\s*", "", raw).split()))
    return out


def _placed(heard, words, align):
    """align(), and two more things known about a hop: misheard words between two known ones
    are those words; a sound after the last known word is only the next word if it sounds
    like it (chain_00511: "calf" is not "already")."""
    flat = [t for w in words for t in _WORD.findall(w.lower())]
    said = [_WORD.findall(str(w).lower()) for w, _a, _b in heard]
    said = [t for t in said if t]                # align() leaves out what has no letters
    got = [list(x) for x in align(heard, words)]
    if len(said) != len(got):
        return got
    exact = [k for k, x in enumerate(got) if x[2] is not None and x[2] < len(flat) and said[k][0] == flat[x[2]]]
    for k in range(exact[-1] + 1 if exact else 0, len(got)):
        j = got[k][2]
        if j is not None and (j >= len(flat) or difflib.SequenceMatcher(None, said[k][0], flat[j]).ratio() < 0.5):
            for x in got[k:]:
                x[2] = None
            break
    known = [k for k, x in enumerate(got) if x[2] is not None]
    for a, b in zip(known, known[1:]):
        if b - a > 1 and got[b][2] - got[a][2] == b - a:
            for k in range(a + 1, b):
                got[k][2] = got[a][2] + k - a
    return got


_SOUNDS = re.compile(r"^(?:(?:ha|he|hi|ah|oh|uh|um|mm|hm)+[ahm]*|o+h+|a+h+)$")


def unnamed(text, inside):
    """The held words a rewritten prompt does not name: they are in the hop's sound all the
    same, so `wrong` must expect them (chain_00517: two hops drawn again for nothing)."""
    first = (spoken(text) or [(0, [])])[0][1]
    n = next((q for q in range(len(inside), 0, -1) if first[:q] == list(inside)[-q:]), 0)
    return list(inside)[:len(inside) - n]


def breaks(bad, text, ahead=()):
    """The part of `wrong`'s list worth a minute of drawing the hop again: script words said
    twice, words skipped, or three or more invented in a row. A stray word or two is not."""
    flat = [t for w in list(ahead) + [w for _i, ws in spoken(text) for w in ws]
            for t in _WORD.findall(w.lower())]
    pairs = set(zip(flat, flat[1:]))

    def _hard(phrase):
        t = _WORD.findall(phrase.lower())
        return phrase.startswith("(") or len(t) > 2 or any(p in pairs for p in zip(t, t[1:]))
    return [b for b in bad if _hard(b)]


def wrong(text, heard, align, ahead=(), last=False):
    """What a drawn hop says that its prompt does not ask for, as phrases: two or more
    invented or repeated words in a row, or three or more skipped. `ahead` = words the hop
    before it said into the overlap that `text` does not name. [] = it said its lines."""
    lines = spoken(text)
    words = list(ahead) + [w for _i, ws in lines for w in ws]
    if not lines or not words or not all(re.search(r"[a-z0-9]", w.lower()) for w in words):
        return []                                # nothing to say, or not a script to compare
    heard = [x for x in heard or [] if _WORD.findall(str(x[0]).lower())]
    flat = [t for w in words for t in _WORD.findall(w.lower())]
    if not heard:
        return ["(no speech)"]
    got = _placed(heard, words, align)
    if len(got) != len(heard):
        return []
    bad, run = [], []
    for (w, _a, _b), (_c, _d, j) in zip(heard, got):
        if j is not None:
            bad, run = bad + ([run] if len(run) > 1 else []), []
        elif not _SOUNDS.match(_WORD.findall(str(w).lower())[0]):
            run.append(str(w).strip())
    bad = [" ".join(r) for r in bad + ([run] if len(run) > 1 else [])]
    idx = [j for _a, _b, j in got if j is not None]
    if not idx:
        return (bad or [" ".join(str(w).strip() for w, _a, _b in heard)]) + ["(skipped) " + " ".join(flat)]
    ends = [-1] + idx
    if last and not re.search(r"<\|cutoff\|></d>[^<]*$", _action(text)):
        ends = ends + [len(flat)]
    return bad + ["(skipped) " + " ".join(flat[a + 1:b]) for a, b in zip(ends, ends[1:]) if b - a > 3]


def _action(text):
    tl = _timeline(text)
    return " ".join(e[2] for e in tl[1]) if tl else ""


def heard_join(prev, heard, secs, ov, align):
    """What hop k really said, against its own prompt. `heard` = [(word, t0, t1)] over the
    hop's `secs`. -> (words of its last line inside the overlap, words of it never said),
    or None when nothing it said is recognised."""
    lines = spoken(prev)
    if not lines or not heard:
        return None
    words = [w for _i, ws in lines for w in ws]
    first = len(words) - len(lines[-1][1])
    toks = [_WORD.findall(w.lower()) for w in words]
    at = [k for k, t in enumerate(toks) for _ in t]          # script token -> written word
    got = _placed(heard, words, align)
    hits = [(t0, t1, j) for t0, t1, j in got if j is not None and j < len(at)]
    if not hits:
        return None
    done = max(at[j] for _a, _b, j in hits) + 1
    inside = [at[j] for _a, t1, j in hits if t1 > secs - ov + 0.1 and at[j] >= first]
    return words[min(inside):done] if inside else [], words[max(first, done):]


def follow_on(prev, text, heard, secs, ov, align, held=None, name=FLOW_NAME):
    """The next hop's prompt, given what was heard at the end of the hop before it: the
    overlap's words as they were said, then what is still to be said, then its own lines.
    `held` = how many words of its first line `flow` had estimated for the overlap (None:
    another moment follows, another speaker or a pause). -> (text, held words, words left)
    or None to leave the prompt as it is."""
    got, tl = heard_join(prev, heard, secs, ov, align), _timeline(text)
    if got is None or tl is None or not tl[1]:
        return None
    inside, left = got
    head, ev, rest = tl
    if held is not None:
        # a line begun inside the overlap comes after what was going on before it
        q = next((i for i, e in enumerate(ev) if line_spans(e[2])), 0)
        before, ev = ev[:q], ev[q:]
        part = _said(ev[0][2])
        if part is None:
            return None
        words = inside[-name:] + left + part[2][int(held):]
        if not words:
            return None
        pre, tag, _w, post = part
        cut = "<|cutoff|>" in ev[0][2]
        ev[0][2] = f"{pre} <d>{tag} {' '.join(words)}{'<|cutoff|>' if cut else ''}</d>{post}"
        end = ev[0][0] + ov * (len(inside) > name) + _cost(words) / FLOW_FULL     # more or fewer words than planned
        quiet = not any(line_spans(e[2]) for e in ev[1:])
        if not cut and ev[1:] and (end > ev[0][1] + 0.1 or (quiet and end < ev[0][1] - 0.5
                                                           and ev[1][0] <= ev[0][1] + 0.05)):
            if end > ev[0][1]:
                after = _wait([tuple(e) for e in ev[1:]], end)
                ev = [[ev[0][0], min(end, after[0][0]), ev[0][2]]] + [list(e) for e in after]
            else:
                ev[0][1] = ev[1][0] = end
        ev = before + ev
    else:
        if not (left or LINE_ENDING in ev[0][2]):
            return None
        src = _timeline(prev)[1][spoken(prev)[-1][0]][2]
        a, b = line_spans(src)[-1]
        tag = re.search(r"<d>\s*(\[[^\]]*\])", src[a:b])
        said = f"<d>{tag.group(1) if tag else '[English]'} {' '.join(inside[-name:] + left)}</d>"
        end = ov + (_cost(left) / FLOW_RATE + 0.2 if left else 0.0)
        if LINE_ENDING in ev[0][2]:
            who = _speaker(src[:a])
            if left or not who or (inside and secs - float(heard[-1][2]) < 0.1):
                # still being said (a last word cut by the join is named, no more than that)
                if inside and not left:
                    said = f"<d>{tag.group(1) if tag else '[English]'} {inside[-1]}</d>"
                ev[0][2] = ev[0][2].replace(LINE_ENDING, said if inside or left else "just done speaking")
            else:                                # said: nothing of it is asked for again
                ev[0][2] = f"{who} has finished the line and listens, lips closed."
            ev[0][1] = max(ev[0][1], end)
            at = 1
        else:
            ev = [[0.0, end, _onward(src[:a].rstrip(" ,")) + ", " + said]] + ev
            at = 1
        after = _wait([tuple(e) for e in ev[at:]], ev[0][1])   # it starts once the line is out
        if after:
            ev[0][1] = min(ev[0][1], after[0][0])
        ev = ev[:at] + [list(e) for e in after]
    return _render(head, ev).lstrip() + rest if not head.strip() else (
        head + _render("", ev) + rest), inside, left


def takes(shots):
    """Hop indices per take; a take starts at hop 0 and at every anchor=restart."""
    out = []
    for i, s in enumerate(shots):
        if i == 0 or str((s or {}).get("anchor") or "") == "restart" or not out:
            out.append([])
        out[-1].append(i)
    return out


_FRAMING = re.compile(r"\b(?:shot|close-?up|two-shot|wide|camera|lens|framing|framed|angle|view|\d+\s?mm)\b", re.I)
# a beat written as a whole H3 prompt: its sections are not moments (directives.is_full_h3_prompt)
_FULL = re.compile(r"subject_definitions:|integrated_multimodal_description:")
_ABBR = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|St|vs|No)\.$")


def sentences(text):
    """An untimed beat's sentences; a full stop inside a spoken line ends nothing, one that
    closes it does."""
    text = str(text or "").strip()
    spans, out, at = line_spans(text), [], 0
    for m in re.finditer(r"\s+(?=[A-Z@<\"\u201c\u00c0-\u00de])", text):
        p = m.start()
        if any(a < p < b for a, b in spans):
            continue
        closed = next((text[a:b] for a, b in spans if b == p), None)
        before = re.sub(r"(?:<\|cutoff\|>|</d>|['\"\u201d\u2019\s])+$", "", closed) if closed else text[at:p]
        if before[-1:] in list(".!?\u2026") and not _ABBR.search(before):
            out.append(text[at:p].strip())
            at = m.end()
    return [x for x in out + [text[at:].strip()] if x]


def time_beat(text, own, dur, first):
    """A beat written without times, put on its hop's clock: (lead, [(t0, t1, moment)]) as
    parse_beat gives. Every spoken line is a moment of the length its words take; what
    happens between lines shares the rest. The first hop's framing sentences are the lead."""
    parts, lead = sentences(text), []
    while first and len(parts) > 1 and _FRAMING.search(parts[0]) and not line_spans(parts[0]):
        lead.append(parts.pop(0))
    moments = []                                 # [text, has a line, seconds]
    for p in parts:
        talk = bool(line_spans(p))
        if moments and not talk and not moments[-1][1]:
            moments[-1][0] += " " + p
        else:
            moments.append([p, talk, 0.0])
    for m in moments:
        words = [w for a, b in line_spans(m[0])
                 for w in re.sub(r"</?d>|<\|cutoff\|>|\[[^\]]*\]", " ", m[0][a:b]).split()]
        m[2] = _cost(words) / FLOW_RATE + 0.3 if m[1] else min(3.0, max(1.0, 0.12 * len(m[0].split())))
    room, need = dur - own, sum(m[2] for m in moments)
    acts = sum(m[2] for m in moments if not m[1])
    spare = room - need
    for m in moments:
        if spare < 0:
            m[2] *= room / need
        elif not m[1]:                           # an action takes the time that is left ...
            m[2] += min(spare * m[2] / acts, 1.5 * m[2])
    left = room - sum(m[2] for m in moments)
    if left > 1e-6:                              # ... and all of them what is left after that
        k = sum(m[2] for m in moments)
        for m in moments:
            m[2] *= 1 + left / k
    ev, t = [], own
    for k, m in enumerate(moments):
        end = dur if k == len(moments) - 1 else t + m[2]
        ev.append((t, end, m[0]))
        t = end
    return " ".join(lead), ev


def compile_take(shots, hop_frames, overlap_frames, fps=24, log=None, talk=False, joins=None, past=0.0):
    """Rewrite every hop's beat as its window of the take. -> new list of shots.

    A take whose beats are not all timed is left as written (logged): there is no
    clock to put them on. Hop k's window covers its own frames; window k starts
    (len_{k-1} - overlap) frames after window k-1. `talk`: speech runs through the joins (flow);
    `joins` is filled with {hop: how many words of its line are the overlap's, as estimated}.
    """
    say = log or (lambda _m: None)
    out = [copy.deepcopy(s) for s in shots]
    ov = float(overlap_frames) / float(fps)
    for idx in takes(shots):
        parsed = [parse_beat((shots[i] or {}).get("beat")) for i in idx]
        beats = [str((shots[i] or {}).get("beat") or "") for i in idx]
        if talk and len(idx) > 1 and any(p is None for p in parsed) and any(line_spans(b) for b in beats) \
                and all(b.strip() for b in beats) and not any(_FULL.search(b) for b in beats):
            # people talk and no times are written: the take still needs one clock
            new = [idx[j] + 1 for j, p in enumerate(parsed) if p is None]
            parsed = [p or time_beat(beats[j], ov if j else 0.0, float(hop_frames[idx[j]]) / float(fps), j == 0)
                      for j, p in enumerate(parsed)]
            say(f"hop(s) {new}: no times written, so the lines and actions are timed by their length")
        if any(p is None for p in parsed):
            bad = [idx[j] + 1 for j, p in enumerate(parsed) if p is None]
            say(f"take hop(s) {idx[0] + 1}-{idx[-1] + 1}: hop(s) {bad} have no 'At mm:ss-mm:ss,' "
                "timing, so the take keeps each hop's own beat")
            continue
        lead0 = parsed[0][0]
        dirs0 = dict((shots[idx[0]] or {}).get("directives") or {})
        starts, s = [], 0.0
        for j, i in enumerate(idx):
            starts.append(s)
            s += float(hop_frames[i]) / float(fps) - ov
        # one timeline: hop j owns its local time from its head's end (0 for the first)
        line = []
        for j, i in enumerate(idx):
            if parsed[j][0] and parsed[j][0] != lead0:
                say(f"hop {i + 1}: its lead differs from the take's ('{parsed[j][0][:60]}'); a take "
                    "is one shot, so it uses hop "
                    f"{idx[0] + 1}'s. Write a framing/place change as a cut (anchor = restart)")
            own0 = ov if j > 0 else 0.0
            # A hop is 17n+5 frames, so "6 s" is 5.875 s and "7 s" 7.292 s, while a writer
            # ends the hop on the whole second. The hop's last moment ends at its real end
            # (when within SNAP_S of it), and nothing runs past it into the next hop's time.
            dur = float(hop_frames[i]) / float(fps)
            last = max((t1 for _t0, t1, _b in parsed[j][1]), default=None)
            for t0, t1, body in parsed[j][1]:
                if last is not None and t1 == last and abs(t1 - dur) <= SNAP_S:
                    t1 = dur
                a, b = max(t0, own0), min(t1, dur)
                if b - a > 1e-6:
                    line.append((starts[j] + a, starts[j] + b, body, j))
        line.sort(key=lambda e: e[0])
        carry, _est = {}, {}
        if talk and len(idx) > 1:
            line, carry = flow(line, starts, [starts[j] + float(hop_frames[i]) / float(fps)
                                              for j, i in enumerate(idx)], ov, say, _est, past)
            if joins is not None:
                joins.update({idx[j]: c for j, c in _est.items()})
        for j, i in enumerate(idx):
            w0 = starts[j]
            w1 = w0 + float(hop_frames[i]) / float(fps)
            ev = []
            prev, own, text = carry.get(j, (None, None, None))
            for k, (t0, t1, body, owner) in enumerate(line):
                a, b = max(t0, w0), min(t1, w1)
                if k == prev:                # held here; its words open this hop's own line
                    continue
                if k == own:
                    a, body = max(line[prev][0], w0), text
                if b - a > 1e-6:
                    if owner < j:            # the overlap: hop owner's line, already spoken
                        kept = without_lines(body)
                        if kept != body:
                            say(f"hop {i + 1}: hop {idx[owner] + 1} is still talking at the join; "
                                "its words are not repeated")
                        if talk and LINE_ENDING in kept:
                            a_ = kept.index(LINE_ENDING)
                            kept = _onward(kept[:a_].rstrip(" ,")) + ", " + kept[a_:]
                        body = kept
                    if ev and ev[-1][2] == body and abs(ev[-1][1] - (a - w0)) < 1e-3:
                        ev[-1] = (ev[-1][0], b - w0, body)   # same moment across the seam
                    else:
                        ev.append((a - w0, b - w0, body))
            sh = out[i] if out[i] is not None else {}
            if talk and j and len(ev) > 1 and LINE_ENDING in ev[0][2] and ev[0][0] < 1e-3 and abs(ev[0][1] - ov) < 0.05:
                # Nothing new starts on the join itself: H3 snaps to it there ("opens the
                # box", and the box was in her hands one frame later, chain_00517).
                after = _wait(list(ev[1:]), ov + FLOW_SETTLE[bool(line_spans(ev[1][2]))])
                ev = [(ev[0][0], after[0][0], ev[0][2])] + [tuple(e) for e in after]
            sh["beat"] = _render(lead0, ev)
            d = dict(dirs0)
            tail = ((shots[i] or {}).get("directives") or {}).get("tail")
            if j + 1 < len(idx):
                # a window's end is mid-take: no closing sentence ("still underway as the
                # clip ends" made every window invent action after its calm edge). Its own
                # timeline says how it ends. Only the take's last window keeps its tail.
                d["tail"] = WINDOW_TAIL
            elif tail is not None:
                d["tail"] = tail
            d.pop("join", None)
            sh["directives"] = d
            out[i] = sh
        say(f"take hop(s) {idx[0] + 1}-{idx[-1] + 1}: one shot, {len(line)} timed moment(s) on the "
            f"take clock, overlaps described once")
    return out
