"""Dialogue lock: freeze a hop's spoken lines in H3's audio latent, leave the rest live.

No ComfyUI imports; the VAE encode, splice and draft render live in
h3_ref_chain.py. This module is the arithmetic, so the checkers can prove it.

Two sources give the same thing per hop -- a waveform on the hop's own clock and
the spans where the scripted lines are spoken:

- **file** (`dialogue_audio_file`): one recording laid on the film's timeline,
  lines where they are spoken, digital silence between them. Each hop takes its
  window with `audio_lock.hop_audio_window_s`, exactly as `master_audio_file`
  does; the lines are found from the recording's own level.
- **draft** (file empty): H3 drafts the hop's sound on a small canvas, Whisper
  hears it with word timings, the words that match the beat's lines (quoted or `<d>`) are
  the lines, and every other word is babble, silenced and frozen silent.

Then, per hop, the audio latent is frozen (mask 0) over each line with margins,
optionally held quiet after it, and left generative (mask 1) everywhere else, so
H3 still makes the room, the footsteps and the music. After the decode the line
cores are spliced back sample for sample, so the delivered words are the source,
not the VAE's second reading of it. `full` freezes the whole hop, as a song is.

Mask polarity is ComfyUI's: 1 = denoise (generate), 0 = keep the latent image.
"""
from __future__ import annotations

import re

import torch

AUDIO_HZ = 40.0
MODES = ("off", "lines", "lines+hold", "full")

PRE_S = 0.20         # frozen before a line (breath, onset)
POST_S = 0.25        # frozen after a line (consonant tail)
HOLD_S = 1.5         # lines+hold: frozen quiet after a line, where tag-on babble starts
FEATHER_S = 0.10     # linear 0 -> 1 outside the frozen edge
BABBLE_PAD_S = (0.05, 0.10)
ENERGY_DB = -40.0    # a file's speech: 20 ms frames above this (dBFS)
FRAME_S = 0.02
MIN_GAP_S = 0.30     # gaps shorter than this join two pieces into one line
MIN_LEN_S = 0.12     # shorter bursts are clicks, not lines
WORD_GAP_S = 0.45    # matched words closer than this are one line
LINE_GAP_S = 0.35    # least quiet between two placed lines: a breath
SNAP_S = 0.30        # how far past Whisper's stamp a word's own sound is looked for
RUN_S = 0.80         # ...and how far a sound already running there is followed to its edge
WHOLE_LINE = 0.9     # this much of the script said, in order: words around it are only cut out
ON_TIME_S = 0.15     # a line this close to its time stays where it was drafted
JOIN_LEAD_S = 0.5    # a line waits this long after a join: 0.19 s made the head jump into it
XFADE_S = 0.01       # the core splice's edge
MAX_WORD_S = 0.8     # longer is Whisper stretching a word over the silence before it

_WORD = re.compile(r"[a-z0-9']+")


def normalize_mode(mode):
    m = str(mode or "off").strip().lower()
    return m if m in MODES else "off"


def _mono(wav):
    w = wav.detach().float().cpu()
    while w.dim() > 2:
        w = w[0]
    return w.mean(0) if w.dim() == 2 else w


def speech_spans(wav, sr, db=ENERGY_DB):
    """[(t0, t1)] seconds where a recording carries sound above `db` dBFS.

    For the file source, where silence between lines is digital silence.
    """
    m = _mono(wav)
    hop = max(1, int(round(FRAME_S * float(sr))))
    n = int(m.shape[-1]) // hop
    if n <= 0:
        return []
    fr = m[: n * hop].reshape(n, hop)
    rms = fr.pow(2).mean(1).sqrt().clamp_min(1e-9)
    on = (20.0 * torch.log10(rms)) > float(db)
    spans, start = [], None
    for k, v in enumerate(on.tolist()):
        if v and start is None:
            start = k
        elif not v and start is not None:
            spans.append([start * FRAME_S, k * FRAME_S])
            start = None
    if start is not None:
        spans.append([start * FRAME_S, n * FRAME_S])
    merged = []
    for a, b in spans:
        if merged and a - merged[-1][1] < MIN_GAP_S:
            merged[-1][1] = b
        else:
            merged.append([a, b])
    return [(round(a, 3), round(b, 3)) for a, b in merged if b - a >= MIN_LEN_S]


def _norm(w):
    return _WORD.findall(str(w or "").lower())


def script_words(block):
    """The words a hop's block asks it to say, in order, quoted or `<d>`.

    Most plans and the writer write single-quoted lines ("says, 'Hey.'"), which
    HTC sends to H3 as they are; `hand_tie.hop_words` reads `<d>` only and saw
    no line in them (the first GPU test, 10-26).
    """
    from . import planner as _planner
    return [w for _a, _b, t in _planner.dialogue_spans(block)
            for w in _norm(str(t).replace("<|cutoff|>", " "))]


def _merge(items, gap):
    out = []
    for a, b in sorted(items):
        if out and a - out[-1][1] <= gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(float(a), float(b)) for a, b in out]


def _timed(heard):
    """[(tokens, t0, t1)] with Whisper's stretched stamps cut back.

    Whisper stretches a word over the silence beside it: a clip's first word back to
    0.00 (10-26: said at 1.5 s), a last word forward to the clip's end (10-26: 'now.'
    at 1.2 s stamped to 10.1 s). Stamped from 0.00 its end is real; otherwise its
    start is."""
    out = []
    for w, t0, t1 in heard or []:
        toks = _norm(w)
        if not toks:
            continue
        t0, t1 = float(t0), max(float(t1), float(t0))
        if t1 - t0 > MAX_WORD_S:
            if t0 <= 0.05:
                t0 = t1 - MAX_WORD_S
            else:
                t1 = t0 + MAX_WORD_S
        out.append((toks, t0, t1))
    return out


def end_words(heard, wav, sr, quiet_s=0.12):
    """Heard words with their ends where the voice stops: Whisper stretches a word over the
    silence after it (chain_00507: 'soup.' to 7.7 s, said by 7.0 s)."""
    m = _mono(wav)
    hop = max(1, int(0.02 * sr))
    k = int(m.shape[-1]) // hop
    if k < 1:
        return list(heard or [])
    loud = (m[..., :k * hop].reshape(-1, hop).pow(2).mean(-1).sqrt() > 10 ** (ENERGY_DB / 20)).tolist()
    need, out = max(1, int(round(quiet_s / 0.02))), []
    for w, t0, t1 in heard or []:
        a, b = int(float(t0) / 0.02), min(k, int(float(t1) / 0.02) + 1)
        i = next((x for x in range(a, b) if loud[x]), None)
        if i is not None:
            q = 0
            for x in range(i, b):
                q = 0 if loud[x] else q + 1
                if q >= need and x - need - i >= 4:
                    t1 = min(float(t1), (x - need + 1) * 0.02)
                    break
        out.append((w, float(t0), float(t1)))
    return out


def loud_words(heard, wav, sr):
    """Only the words with a voice under them: Whisper also writes words over silence."""
    m = _mono(wav)
    return [x for x in heard or []
            if m[..., int(float(x[1]) * sr):max(int(float(x[1]) * sr) + 1, int(float(x[2]) * sr))].abs().max()
            > 10 ** (ENERGY_DB / 20)] if m.shape[-1] else []


def join_spans(spans):
    """Spans in order, the ones that touch made one."""
    return _merge(spans, 0.0)


def align_words(heard, script):
    """Which script word each heard word is. -> [(t0, t1, script index or None)].

    The best fit over the whole hop, in order (longest common subsequence; of equal
    fits, the one whose matches sit side by side). Taking the first match that came
    along let an invented "I have not ..." claim the "I" of "So tell them I sent you",
    and the real "So tell them" was silenced (12-23, chain_00489).

    A heard word next to the line where the script still has a word missing is that
    word misheard, not babble, so a line's first or last word is not cut off."""
    words = _timed(heard)
    want = [w for s in script or [] for w in _norm(s)]
    flat = [(t, k) for k, (toks, _a, _b) in enumerate(words) for t in toks]
    n, m = len(flat), len(want)
    # M[i][j]: best score with heard i on script j; B[i][j]: best over heard < i, script < j
    M = [[None] * m for _ in range(n)]
    B = [[(0.0, None)] * (m + 1) for _ in range(n + 1)]
    for i in range(n):
        for j in range(m):
            if flat[i][0] == want[j]:
                sc, frm = B[i][j]
                if i and j and M[i - 1][j - 1] is not None and M[i - 1][j - 1][0] + 1e-3 > sc:
                    sc, frm = M[i - 1][j - 1][0] + 1e-3, (i - 1, j - 1)
                M[i][j] = (sc + 1.0, frm)
            best = max(B[i][j + 1], B[i + 1][j], key=lambda x: x[0])
            if M[i][j] is not None and M[i][j][0] > best[0]:
                best = (M[i][j][0], (i, j))
            B[i + 1][j + 1] = best
    idx = [None] * len(words)
    at = B[n][m][1]
    while at is not None:
        i, j = at
        idx[flat[i][1]] = j
        at = M[i][j][1]
    hits = [k for k, j in enumerate(idx) if j is not None]
    if hits:
        k, left = hits[0], idx[hits[0]]
        while left > 0 and k > 0 and words[k][1] - words[k - 1][2] <= WORD_GAP_S:
            k, left = k - 1, left - 1
            idx[k] = left
        k = hits[-1]
        last = idx[k] + len(words[k][0]) - 1
        while last < m - 1 and k < len(words) - 1 and words[k + 1][1] - words[k][2] <= WORD_GAP_S:
            k, last = k + 1, last + 1
            idx[k] = last
    return [(a, b, j) for (_t, a, b), j in zip(words, idx)]


def _known_words(heard, script):
    """align_words, and misheard words inside a line count as the script's words missing
    there: a name Whisper spells its own way was cut out of the line as invented. Only where
    they follow on from a known word and the script has words left at that place."""
    al = align_words(heard, script)
    hits = [k for k, x in enumerate(al) if x[2] is not None]
    for p, q in zip(hits, hits[1:]):
        lo, hi = al[p][2] + 1, al[q][2]          # script words missing between the two
        k = p + 1
        while k < q and lo < hi and al[k][0] - al[k - 1][1] <= WORD_GAP_S:
            al[k], k, lo = (al[k][0], al[k][1], lo), k + 1, lo + 1
        end, k = k, q - 1
        while k >= end and lo < hi and al[k + 1][0] - al[k][1] <= WORD_GAP_S:
            hi -= 1
            al[k], k = (al[k][0], al[k][1], hi), k - 1
    return al


def match_words(heard, script):
    """Split heard words into the scripted line and babble. -> (lines, babble).

    `heard` is hear.transcribe_words' [(word, t0, t1)]; `script` the beat's words in
    order (script_words). A babble word between two line words of one line (a split or
    a filler Whisper heard) is part of the line.
    """
    al = _known_words(heard, script)
    lines = _merge([(a, b) for a, b, j in al if j is not None], WORD_GAP_S)
    babble = [(a, b) for a, b, j in al if j is None
              if not any(x <= a and b <= y for x, y in lines)]
    return lines, _merge(babble, WORD_GAP_S)


def said_share(heard, script):
    """How much of the script the draft says, in order: 0-1."""
    n = sum(len(_norm(s)) for s in script or [])
    return sum(1 for _a, _b, j in align_words(heard, script) if j is not None) / float(n) if n else 1.0


# --- where a drafted line goes ------------------------------------------------
#
# H3 starts a line when it likes (12-23: asked at 1.5 s, spoken at 3-3.6 s) and fills
# spare seconds with words of its own. The picture is drawn to the locked sound, so the
# line can be moved to the time its beat asks for before any picture exists.

def cue_pieces(heard, script, cues):
    """Per cue (t0, t1, number of words), where its words were heard: [[(a, b)], ...]."""
    al = _known_words(heard, script)
    out, w0 = [], 0
    for _a, _b, n in cues:
        out.append(_merge([(a, b) for a, b, j in al if j is not None and w0 <= j < w0 + n],
                          WORD_GAP_S))
        w0 += n
    return out


def snap(wav, sr, span, lo, hi, db=ENERGY_DB):
    """`span` moved onto the sound itself: up to SNAP_S outward, inside [lo, hi]. A sound
    still running there is followed to where it really starts or ends (up to RUN_S more; a
    draft with no quiet edge, as under loud room sound, keeps SNAP_S). Whisper stamped a
    word 0.2 s into its sound, so a line asked for 0.5 s after a join was heard at 0.3 s and
    the picture jumped (12-23, chain_00500)."""
    a, b = max(lo, span[0] - SNAP_S), min(hi, span[1] + SNAP_S)
    f = max(1, int(round(FRAME_S * sr)))
    i0, i1 = int(round(a * sr)), int(round(b * sr))
    x = _mono(wav)[i0:i1]
    n = int(x.shape[-1]) // f
    if n < 1:
        return span
    lvl = x[:n * f].reshape(n, f).pow(2).mean(-1).sqrt()
    on = (lvl > 10.0 ** (float(db) / 20.0)).nonzero().flatten()
    if not len(on):
        return span
    s, e = a + int(on[0]) * FRAME_S, min(b, a + (int(on[-1]) + 1) * FRAME_S)

    def follow(t, step, wall):
        x, m = _mono(wav), int(round(RUN_S / FRAME_S))
        for q in range(1, m + 1):
            u = t + step * q * FRAME_S
            if (u - wall) * step >= 0:
                return wall
            i = int(round((u if step < 0 else u - FRAME_S) * sr))
            if float(x[max(0, i):i + f].pow(2).mean().sqrt()) <= 10.0 ** (float(db) / 20.0):
                return u - step * FRAME_S
        return t
    if int(on[0]) == 0 and a > lo:
        s = follow(a, -1, lo)
    if int(on[-1]) == n - 1 and b < hi:
        e = follow(b, 1, hi)
    return s, e


def place(targets, lengths, start, end, before=None):
    """Start times for blocks in order: at their targets, or as near as fits between
    `start` and `end` with a breath between blocks and after `before` (where the line
    ahead ends). None when they do not fit."""
    lo = float(start) if before is None else max(float(start), float(before) + LINE_GAP_S)
    late, lim = [], float(end)
    for t, n in reversed(list(zip(targets, lengths))):
        late.append(min(float(t), lim - n))
        lim = late[-1] - LINE_GAP_S
    out = []
    for t, n in zip(reversed(late), lengths):
        out.append(max(t, lo))
        lo = out[-1] + n + LINE_GAP_S
    if out and out[-1] + lengths[-1] > float(end) + 1e-6:
        return None
    return out


def relay(wav, sr, region, cues, pieces, babble=(), before=None, end=None, lead=0.0):
    """One hop's drafted lines moved to their times. -> (wav, lines, babble, moved), or
    None when they do not fit before `end` (default the region's end).

    `wav` [C, T] is the draft with its babble already silenced; `region` the hop's own
    stretch; `cues` [(t0, t1, words)] and every time on the draft's clock. A pause H3
    filled with words of its own closes to a breath; any other pause stays as spoken.
    `lead`: room after the region's start for the picture to move into the first word,
    given up only when the line would not fit otherwise.
    Where the hop had babble, the rest of its talking time is held silent, or H3 fills
    it again while the picture is drawn."""
    r0, r1 = float(region[0]), float(region[1])
    end = r1 if end is None else min(r1, float(end))
    flat = [p for ps in pieces for p in ps]
    if not flat:
        return wav, [], list(babble), False
    walls = sorted([(r0, r0), (r1, r1)] + [tuple(b) for b in babble])
    snapped, k = [], 0
    for ps in pieces:
        row = []
        for a, b in ps:
            lo = max([y for _x, y in walls if y <= a + 1e-6] + ([flat[k - 1][1]] if k else [r0]))
            hi = min([x for x, _y in walls if x >= b - 1e-6] + ([flat[k + 1][0]] if k + 1 < len(flat) else [r1]))
            row.append((snap(wav, sr, (a, b), lo, hi), lo, hi))
            k += 1
        snapped.append(row)
    blocks = []                      # per cue with words: its target, its pieces' offsets, length
    for (t0, _t1, _n), row in zip(cues, snapped):
        if not row:
            continue
        off, offs, prev = 0.0, [], None
        for (a, b), _lo, _hi in row:
            if prev is not None:
                gap = a - prev
                if any(x < a and y > prev for x, y in babble):
                    gap = min(gap, LINE_GAP_S)
                off += gap
            offs.append(off)
            off += b - a
            prev = b
        blocks.append((max(float(t0), r0 + float(lead)), offs, off, row))
    starts = place([b[0] for b in blocks], [b[2] for b in blocks], r0, end, before)
    if starts is None:
        return None
    if (all(abs(s - b[3][0][0][0]) <= ON_TIME_S for s, b in zip(starts, blocks))
            and blocks[-1][3][-1][0][1] <= end + 1e-6):
        lines = [x[0] for b in blocks for x in b[3]]
        return wav, lines, list(babble), False
    out = wav.clone()
    n = int(out.shape[-1])
    keep = r0 if before is None else max(r0, min(r1, float(before) + POST_S))
    out = silence(out, sr, [(keep, r1)])     # the line ahead keeps its tail
    lines = []
    for s, (_t, offs, _len, row) in zip(starts, blocks):
        for off, ((a, b), lo, hi) in zip(offs, row):
            pa, pb = max(lo, a - PRE_S), min(hi, b + POST_S)     # breath and tail travel along
            i0, i1 = int(round(pa * sr)), int(round(pb * sr))
            seg = wav[..., i0:i1].clone()
            f = min(max(1, int(round(XFADE_S * sr))), (i1 - i0) // 2)
            if f:
                seg[..., :f] = seg[..., :f] * torch.linspace(0.0, 1.0, f, dtype=seg.dtype)
                seg[..., -f:] = seg[..., -f:] * torch.linspace(1.0, 0.0, f, dtype=seg.dtype)
            j0 = int(round((s + off) * sr)) - (int(round(a * sr)) - i0)
            c0, c1 = max(0, int(round(r0 * sr)) - j0), min(i1 - i0, n - j0, int(round(r1 * sr)) - j0)
            if c1 > c0:
                out[..., j0 + c0:j0 + c1] = out[..., j0 + c0:j0 + c1] + seg[..., c0:c1]
            lines.append((s + off, s + off + b - a))
    rest = []
    if babble:
        rest = outside([(max(r0, t0), min(r1, t1)) for t0, t1, _n in cues if min(r1, t1) > max(r0, t0)],
                       [(a - PRE_S, b + POST_S) for a, b in lines])
        rest = [(a, b) for a, b in rest if b - a >= MIN_LEN_S]
    return out, lines, rest, True


# Sounds planner._SOUND does not name, and its words that are as often a look or a thing.
_MORE_SOUND = re.compile(
    r"\b(?:laugh\w*|giggl\w*|chuckl\w*|gasp\w*|cough\w*|sneez\w*|sob\w*|cr(?:y|ies|ying)|scream\w*|"
    r"yell\w*|cheer(?:s|ing)|applau\w*|clap\w*|slam\w*|bang(?:s|ing|ed)\b(?!\s+(?:frame|hair))|crash\w*|"
    r"sing(?:s|ing)?|songs?|soundscape|ambien\w*|thunder\w*|bark\w*|snor\w*|moan\w*|groan\w*|"
    r"explo\w*|gunshots?|waves)\b", re.I)
_NOT_SOUND = re.compile(r"^(?:tones?|rings?|ringed|boots?|static|breath\w*|winds?)$", re.I)


def asks_sound(text):
    """Whether a beat's text, its spoken lines left out, asks for a sound."""
    from . import hand_tie as _ht, planner as _planner
    t = str(text or "")
    for a, b, _w in reversed(_planner.dialogue_spans(t)):
        t = t[:a] + " " + t[b:]
    return bool(_MORE_SOUND.search(t) or _ht._sound_sentence(t)
                or any(not _NOT_SOUND.match(m.group(0)) for m in _planner._SOUND.finditer(t)))


def quiet_spans(beat, text, length):
    """Where a hop that speaks is held quiet around its lines: [(from, to)], hop clock.

    With no sound asked for, H3 fills the time after a line with a voice (12-23,
    chain_00500: "hi, hi, hi" over a closing grin; not in the draft, so nothing cut it).
    `beat` is take.parse_beat's (lead, timed moments) or None for an untimed `text`. A
    moment that asks for a sound stays open; a sound set for the whole hop opens it all."""
    if asks_sound(text if beat is None else beat[0]):
        return []
    return outside([(0.0, float(length))],
                   [(a, b) for a, b, t in (beat[1] if beat else []) if asks_sound(t)])


def frozen_spans(lines, mode, babble=()):
    """The intervals the mask freezes, before feathering. -> [(t0, t1)]."""
    mode = normalize_mode(mode)
    post = POST_S + (HOLD_S if mode == "lines+hold" else 0.0)
    out = [(a - PRE_S, b + post) for a, b in lines or []]
    out += [(a - BABBLE_PAD_S[0], b + BABBLE_PAD_S[1]) for a, b in babble or []]
    return _merge(out, 0.0)


def mask_steps(n_steps, lines, mode, babble=(), hz=AUDIO_HZ):
    """Per audio-latent step: 0 frozen, 1 generative, feathered between.

    `full` freezes every step. A hop with no line and no babble is all 1.
    """
    mode = normalize_mode(mode)
    n = int(n_steps)
    if mode == "full":
        return torch.zeros(n)
    spans = frozen_spans(lines, mode, babble)
    t = (torch.arange(n, dtype=torch.float32) + 0.5) / float(hz)
    m = torch.ones(n)
    for a, b in spans:
        d = torch.maximum(a - t, t - b)              # <= 0 inside, distance outside
        m = torch.minimum(m, (d / FEATHER_S).clamp(0.0, 1.0))
    return m


def outside(spans, opens):
    """`spans` minus every `opens` interval. -> [(t0, t1)]

    Under hand_tie the previs windows own a hop's head and tail, picture and
    sound; a line, or a babble cut, is kept only where no window is.
    """
    out = [tuple(s) for s in spans or []]
    for o0, o1 in opens or []:
        nxt = []
        for a, b in out:
            if b <= o0 or a >= o1:
                nxt.append((a, b))
                continue
            if a < o0:
                nxt.append((a, o0))
            if b > o1:
                nxt.append((o1, b))
        out = nxt
    return [(a, b) for a, b in out if b - a > 1e-6]


def open_steps(m, opens, hz=AUDIO_HZ):
    """The steps mask with every `opens` interval forced generative (1),
    feathered inward over FEATHER_S so a line's frozen edge never meets a
    window as a step."""
    m = m.clone()
    t = (torch.arange(int(m.shape[0]), dtype=torch.float32) + 0.5) / float(hz)
    for a, b in opens or []:
        d = torch.maximum(a - t, t - b)          # <= 0 inside the window
        m = torch.maximum(m, (1.0 - d / FEATHER_S).clamp(0.0, 1.0))
    return m


def silence(wav, sr, spans, fade_s=XFADE_S):
    """A copy with each span zeroed, faded in and out over `fade_s`."""
    out = wav.clone()
    n = int(out.shape[-1])
    f = max(1, int(round(fade_s * float(sr))))
    for a, b in spans or []:
        s0 = max(0, int(round(a * sr)))
        s1 = min(n, int(round(b * sr)))
        if s1 <= s0:
            continue
        g = torch.zeros(s1 - s0, dtype=out.dtype)
        k = min(f, (s1 - s0) // 2)
        if k:
            g[:k] = torch.linspace(1.0, 0.0, k, dtype=out.dtype)
            g[-k:] = torch.linspace(0.0, 1.0, k, dtype=out.dtype)
        out[..., s0:s1] = out[..., s0:s1] * g
    return out


def splice_cores(hop_wav, src_wav, cores, sr, xfade_s=XFADE_S):
    """`hop_wav` with each core replaced by `src_wav`, crossfaded at the edges.

    Both on the hop's own clock and sample rate; `src_wav` is padded or cut to
    `hop_wav`'s length. Outside the cores `hop_wav` is untouched.
    """
    out = hop_wav.clone()
    n = int(out.shape[-1])
    src = src_wav.to(dtype=out.dtype)
    while src.dim() < out.dim():
        src = src.unsqueeze(0)
    if int(src.shape[-1]) < n:
        src = torch.nn.functional.pad(src, (0, n - int(src.shape[-1])))
    src = src[..., :n]
    if int(src.shape[-2]) != int(out.shape[-2]):
        src = src.mean(-2, keepdim=True).expand_as(out)
    f = max(1, int(round(xfade_s * float(sr))))
    for a, b in cores or []:
        s0 = max(0, int(round(a * sr)))
        s1 = min(n, int(round(b * sr)))
        if s1 <= s0:
            continue
        w = torch.ones(s1 - s0, dtype=out.dtype)
        k = min(f, (s1 - s0) // 2)
        if k:
            w[:k] = torch.linspace(0.0, 1.0, k, dtype=out.dtype)
            w[-k:] = torch.linspace(1.0, 0.0, k, dtype=out.dtype)
        out[..., s0:s1] = out[..., s0:s1] * (1 - w) + src[..., s0:s1] * w
    return out


def hop_local(spans, t0, t1):
    """Film-clock spans clipped to [t0, t1) and moved onto the hop's clock."""
    out = []
    for a, b in spans or []:
        a2, b2 = max(a, t0), min(b, t1)
        if b2 > a2:
            out.append((round(a2 - t0, 4), round(b2 - t0, 4)))
    return out


def describe(lines, babble, mode):
    def f(sp):
        return ", ".join(f"{a:.2f}-{b:.2f}s" for a, b in sp) or "none"
    return f"{normalize_mode(mode)}: lines {f(lines)}; babble silenced {f(babble)}"
