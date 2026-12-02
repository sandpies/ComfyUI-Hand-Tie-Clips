"""Chunked SWAP (overhaul CP-15): a SWAP clip longer than one window renders as
overlapping windows on the source clip's own 24 fps clock, then stitched.

Shape is a STAR, not a chain: every window is drawn from the source clip, the
identity plates and the user's painted pins only -- nothing a previous window
generated reaches the next one (the texture-ratchet law: a generated frame
handed window to window is copied, re-sampled and copied again). The one
exception is `tail5`, a research lever (off) that pins the previous window's
rendered overlap head into the next window, for an A/B against the star.

Pure helpers here (no ComfyUI imports) so the window maths is testable offline;
the dispatcher that calls the node once per window lives in h3_ref_chain.py.
"""
from __future__ import annotations

import re

GRID = 17          # H3 frame grid: a valid frame count has n % 17 == 5
FPS = 24


def aligned(n):
    """True when `n` frames sits on H3's frame grid."""
    return int(n) >= 5 and int(n) % GRID == 5


def align_up(n):
    """Smallest grid length >= n (5 at least)."""
    n = max(5, int(n))
    return n + ((5 - n) % GRID)


def windows(n_src, win, ov):
    """`[(f0, n)]` source-frame windows covering `n_src` frames.

    Full windows of `win` frames step by `win - ov`. The last window is
    anchored one frame short of the clip's end (so its trim window always holds
    `n` decodable frames, whatever the resampler rounds) and is the shortest
    grid length that still overlaps the window before it by at least `ov`.
    A clip that fits one window returns `[(0, n_src)]`.
    """
    n_src, win, ov = int(n_src), int(win), int(ov)
    if not aligned(win):
        raise ValueError(f"window {win} frames is not on the 17n+5 grid")
    if not 0 < ov < win - 5:
        raise ValueError(f"overlap {ov} must be between 1 and {win - 6} frames")
    if n_src <= win:
        return [(0, n_src)]
    n_eff = n_src - 1          # the anchor margin: the clip's last frame is not drawn
    if n_eff <= win:
        return [(0, win)]
    step = win - ov
    out, f0 = [], 0
    while f0 + win < n_eff:
        out.append((f0, win))
        f0 += step
    prev_end = out[-1][0] + win        # < n_eff: there is a remainder
    n_last = min(win, align_up(n_eff - prev_end + ov))
    out.append((n_eff - n_last, n_last))
    return out


def cut_aware_windows(n_src, cut_frames=(), max_win=158, min_win=39, ov=22):
    """Split `n_src` frames at hard shot cuts (`boundary='cut'`, `ov_in=0`) and cap
    continuous shots to `max_win` (`boundary='overlap'`, `ov_in >= ov`), aligning
    every window's length `n` to the `17n+5` H3 frame grid.

    Returns `[{"f0", "n", "boundary", "ov_in", "src_a", "src_b"}]`.
    `src_a..src_b` is the exact slice of `n_src` that this window owns in the
    final stitch (excess grid-padding frames beyond `src_b - src_a` are trimmed).
    """
    n_src = int(n_src)
    max_win = max(39, align_up(max_win))
    min_win = max(5, int(min_win))
    ov = int(ov)
    if not aligned(max_win):
        raise ValueError(f"max_win {max_win} is not on the 17n+5 grid")

    # Filter cuts that are too close together (< min_win) so micro-cuts ride cleanly
    raw_cuts = sorted({int(c) for c in (cut_frames or ()) if 0 < int(c) < n_src})
    cuts = []
    last = 0
    for c in raw_cuts:
        if (c - last) >= min_win and (n_src - c) >= min_win:
            cuts.append(c)
            last = c

    if not cuts and n_src <= max_win:
        return [{"f0": 0, "n": n_src, "boundary": "start", "ov_in": 0, "src_a": 0, "src_b": n_src}]

    edges = [0] + cuts + [n_src]
    out = []
    for shot_idx, (a, b) in enumerate(zip(edges, edges[1:])):
        dur = b - a
        b_kind = "start" if shot_idx == 0 else "cut"
        if dur <= max_win:
            n_grid = align_up(dur)
            out.append({
                "f0": a,
                "n": min(max_win, n_grid),
                "boundary": b_kind,
                "ov_in": 0,
                "src_a": a,
                "src_b": b,
            })
        else:
            sub = windows(dur, max_win, ov)
            ovs = overlaps(sub)
            for j, ((sf0, sn), sov) in enumerate(zip(sub, ovs)):
                out.append({
                    "f0": a + sf0,
                    "n": sn,
                    "boundary": b_kind if j == 0 else "overlap",
                    "ov_in": 0 if j == 0 else sov,
                    "src_a": a + sf0,
                    "src_b": min(b, a + sf0 + sn),
                })
    return out


def nearest_pins(pins, f0, n):
    """Return `(wp, fallback_tags)` for window `[f0, f0 + n)`.
    If no pin lands inside `[f0, f0 + n)`, returns `([], [closest_tag])` so the
    window still receives the nearest painted keyframe as an unpinned reference."""
    wp = window_pins(pins, f0, n)
    if wp:
        return wp, []
    if not pins:
        return [], []
    mid = f0 + 0.5 * n
    best = min(pins, key=lambda p: abs((int(p[1]) if isinstance(p, (tuple, list)) else int(p)) - mid))
    tag = best[0] if isinstance(best, (tuple, list)) else str(best)
    return [], [tag]


def overlaps(wins):
    """Frames each window shares with the one before it (first is 0)."""
    out = [0]
    for (a0, an), (b0, _bn) in zip(wins, wins[1:]):
        out.append(a0 + an - b0)
    return out


# -- pins ----------------------------------------------------------------------

_PIN_LINE = re.compile(r"^\s*pins\s*:\s*(.+?)\s*$", re.I)
_PIN_TAIL = re.compile(
    r"pins\s*[:=]\s*((?:@?[A-Za-z0-9_]+=\d+|\d+)(?:[,\s]+(?:@?[A-Za-z0-9_]+=\d+|\d+))*)",
    re.I)


def _pin_tokens(raw):
    out = []
    for tok in str(raw or "").replace(",", " ").split():
        m = re.fullmatch(r"@?([A-Za-z0-9_]+)=(\d+)", tok)
        if m:
            out.append((m.group(1), int(m.group(2))))
        elif tok.isdigit():
            out.append(int(tok))
    return out


def window_pins(pins, f0, n):
    """`pins` (as `_parse_swap_pins` returns them, global source frames) that fall
    inside window `[f0, f0 + n)`, moved to the window's own clock."""
    out = []
    for p in pins or ():
        if isinstance(p, (tuple, list)):
            tag, fr = p[0], int(p[1])
            if f0 <= fr < f0 + n:
                out.append((tag, fr - f0))
        else:
            fr = int(p)
            if f0 <= fr < f0 + n:
                out.append(fr - f0)
    return out


def pins_text(pins):
    """Pins back to the `pins=` token form (`@tag=N` / `N`)."""
    return " ".join(f"@{p[0]}={int(p[1])}" if isinstance(p, (tuple, list)) else str(int(p))
                    for p in pins)


def strip_pins(swap_script, swap_refs):
    """`(script, refs)` with every pins declaration removed: the script's
    header `pins:` line (before `subject_definitions:`) and `pins=` in the
    refs tail after `|`."""
    lines = str(swap_script or "").splitlines()
    kept, header = [], True
    for i, line in enumerate(lines):
        s = line.strip()
        if s.lower().startswith("subject_definitions:"):
            header = False
        if header and i < 6 and _PIN_LINE.match(s):
            continue
        kept.append(line)
    script = "\n".join(kept)
    refs = str(swap_refs or "")
    if "|" in refs:
        head, tail = refs.split("|", 1)
        tail = re.sub(r"\s{2,}", " ", _PIN_TAIL.sub("", tail)).strip()
        refs = head if not tail else f"{head}| {tail}"
    return script, refs


def with_pins(swap_script, swap_refs, pins):
    """`(script, refs)` carrying exactly `pins` (in the refs tail)."""
    script, refs = strip_pins(swap_script, swap_refs)
    if not pins:
        return script, refs
    tok = "pins=" + pins_text(pins)
    if "|" in refs:
        head, tail = refs.split("|", 1)
        return script, f"{head}| {(tail.strip() + ' ' + tok).strip()}"
    return script, f"{refs}| {tok}"


_SHOT_HDR_RX = re.compile(
    r"\[Shot\s+\d+\]\s*([0-9]+(?:\.[0-9]+)?)\s*(?:to|-)\s*([0-9]+(?:\.[0-9]+)?)\s*s?\b",
    re.I,
)


def shift_prompt(swap_script, t0, dur):
    """Slice multi-shot `[Shot N] a to b s` blocks inside `detailed_description:` to `[t0, t0 + dur)`
    and shift their timestamps onto the window's own `0.00s` clock (preserving the closing Viggle lock)."""
    raw = str(swap_script or "")
    if not raw or "detailed_description:" not in raw or "overall_soundscape:" not in raw:
        return raw
    m_dd = re.search(r"(detailed_description:\s*\n)(.*?)(\n+overall_soundscape:)", raw, re.S)
    if not m_dd:
        return raw
    dd_body = m_dd.group(2)
    matches = list(_SHOT_HDR_RX.finditer(dd_body))
    if len(matches) <= 1:
        return raw
    t0 = float(t0 or 0.0)
    dur = max(0.5, float(dur or 0.0))
    t1 = t0 + dur
    # Separate trailing Viggle lock paragraph (if present after the last shot's (SOUND) line)
    tail_lock = ""
    m_lock = re.search(
        r"\n(In every frame, from the first to the last,[^\n]*?everything else stays as in <Video 1>\..*)$",
        dd_body,
        re.S | re.I,
    )
    shots_region = dd_body[:m_lock.start()] if m_lock else dd_body
    if m_lock:
        tail_lock = "\n" + m_lock.group(1).strip()
    matches = list(_SHOT_HDR_RX.finditer(shots_region))
    if len(matches) <= 1:
        return raw
    kept = []
    for idx, m in enumerate(matches):
        a = float(m.group(1))
        b = float(m.group(2))
        end_pos = matches[idx + 1].start() if idx + 1 < len(matches) else len(shots_region)
        chunk = shots_region[m.end():end_pos].strip()
        if b > t0 + 0.15 and a < t1 - 0.15:
            sa = max(0.0, round(a - t0, 2))
            sb = max(sa + 0.1, min(round(dur, 2), round(b - t0, 2)))
            kept.append(f"[Shot {len(kept) + 1}] {sa:g} to {sb:g} s\n{chunk}")
    if not kept:
        return raw
    # Ensure at least one kept (VISUAL) block closes on the required drift clause so
    # dropping [Shot 1] on Window 2+ never trips swap_contract_errors' drift check.
    _drift_rx = re.compile(
        r"stable in every frame|steady in every frame|holds? steady|"
        r"texture crawl\w*|identity drift|no flicker|prevent\w*[^.;]{0,40}(?:drift|flicker|crawl)",
        re.I,
    )
    _vlock_rx = re.compile(
        r"In every frame, from the first to the last,[^\n]*?everything else stays as in <Video 1>\.",
        re.I,
    )
    def _has_closing_drift(shot_chunk):
        m_vis = re.search(r"\(VISUAL\)(.*?)(?=\(SOUND\)|$)", shot_chunk, re.S)
        vis_txt = _vlock_rx.sub("", (m_vis.group(1) if m_vis else shot_chunk)).strip()
        parts_s = [p for p in re.split(r"(?<=[.!?])\s+", vis_txt) if p.strip()]
        return bool(parts_s and _drift_rx.search(parts_s[-1]))

    if not any(_has_closing_drift(k) for k in kept):
        last_k = kept[-1]
        m_snd = re.search(r"(\n\s*\(SOUND\))", last_k)
        drift_sent = " Face, build and fine surface texture stay stable in every frame, with no texture crawling."
        m_lk = _vlock_rx.search(last_k)
        if m_lk:
            kept[-1] = last_k[:m_lk.start()].rstrip(". ") + "." + drift_sent + " " + last_k[m_lk.start():]
        elif m_snd:
            kept[-1] = last_k[:m_snd.start()].rstrip(". ") + "." + drift_sent + last_k[m_snd.start():]
        else:
            kept[-1] = last_k.rstrip(". ") + "." + drift_sent
    new_dd = "\n".join(kept) + tail_lock
    return raw[:m_dd.start()] + m_dd.group(1) + new_dd + m_dd.group(3) + raw[m_dd.end():]


# -- stitching (torch, imported lazily) ----------------------------------------

def tone_match(cur, prev_ov, cur_ov, max_gain=1.25):
    """Per-channel mean/std match of `cur` (IMAGE [N,H,W,3]) so its overlap head
    `cur_ov` agrees with the previous window's overlap tail `prev_ov`: both render
    the same source frames, so their colour statistics should be equal. Gains
    clipped to [1/max_gain, max_gain]. -> (matched, gains list)."""
    import torch  # noqa: PLC0415
    dims = (0, 1, 2)
    pm, ps = prev_ov.float().mean(dims), prev_ov.float().std(dims)
    cm, cs = cur_ov.float().mean(dims), cur_ov.float().std(dims)
    g = (ps / cs.clamp_min(1e-4)).clamp(1.0 / max_gain, max_gain)
    out = ((cur.float() - cm) * g + pm).clamp(0.0, 1.0).to(cur.dtype)
    return out, [round(float(x), 4) for x in g]


def blend_images(left, right, ov):
    """`left` then `right`, the last `ov` frames of `left` cross-faded linearly
    into the first `ov` of `right`."""
    import torch  # noqa: PLC0415
    ov = int(ov)
    if ov <= 0:
        return torch.cat([left, right], 0)
    ov = min(ov, int(left.shape[0]), int(right.shape[0]))
    w = torch.linspace(0.0, 1.0, ov + 2, dtype=torch.float32)[1:-1].view(-1, 1, 1, 1)
    seam = left[-ov:].float() * (1.0 - w) + right[:ov].float() * w
    return torch.cat([left[:-ov], seam.to(left.dtype), right[ov:]], 0)


def blend_audio(left, right, ov_samples):
    """Waveforms `[B,C,S]`, linear cross-fade over `ov_samples` (linear, not
    equal-power: in keep_clip_audio both sides carry the SAME source sound, and
    an equal-power fade of correlated signals bumps +3 dB at the seam)."""
    import torch  # noqa: PLC0415
    k = min(int(ov_samples), int(left.shape[-1]), int(right.shape[-1]))
    if k < 8:
        return torch.cat([left, right], -1)
    w = torch.linspace(0.0, 1.0, k, dtype=left.dtype, device=left.device)
    seam = left[..., -k:] * (1.0 - w) + right[..., :k] * w
    return torch.cat([left[..., :-k], seam, right[..., k:]], -1)
