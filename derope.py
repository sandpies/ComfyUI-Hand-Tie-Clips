"""HTC De-Roper: the logic (no model calls here, so all of it is testable offline).

Why H3 smears fast motion: one latent token spans 4 frames, and H3 (trained mostly
on live action) paints motion blur when a pose moves a long way INSIDE a token. The
latent can hold four sharp poses; the model draws the blur. Give each fast pose a
token of its own (hold the frame) and H3 draws it sharp. That is the de-rope idea
(MatlowAI's MAINodes; FastDerope by tazmannner made it cheap with an absolute gate).
This module is HTC's own implementation of it -- no code from either -- with:

  * an absolute motion GATE on optical flow with the CAMERA REMOVED BY A FITTED
    SIMILARITY MODEL (pan + zoom + roll, RANSAC), not the median flow: a live-action
    push-in, dolly or roll is not "fast motion" (the median only cancels a flat pan);
  * ADAPTIVE, TOKEN-ALIGNED HOLDS: each 4-frame token takes 4, 2 or 1 source frames,
    whichever keeps the motion inside the token under budget -- the least stretch that
    de-ropes, laid exactly on H3's (1,4,4,4,4) token grid, never across a shot cut;
  * a CROP to the moving region (the redraw costs what the action covers, not the
    frame) and a STATIC mask (still cells frozen in the redraw, pass-1 pixels kept);
  * frozen HANDLES so the splice crossfades pass 1 with itself (no double image).

Units: speed = 99.5th percentile of the (5x5-smoothed) camera-removed flow, in frame
widths per frame.
"""
import numpy as np

try:
    import cv2
except Exception:  # noqa: BLE001
    cv2 = None

TAG = "HTCDeRoper"
WORK_W = 256              # flow is measured on frames scaled to this width
GRID = 17                 # H3: 17 frames = 5 tokens (1,4,4,4,4)
SPATIAL = 16              # H3 VAE: 16 px per latent cell

GATE_THR = 0.09           # 4-frame window (one token) summed speed that smears
GATE_MIN_WINDOWS = 5      # consecutive hot windows for a burst (a single spike is not)
TOKEN_BUDGET = 0.0675     # motion allowed INSIDE a token (3 transitions) = 3/4 of GATE_THR
HANDLE = 8                # frames of frozen pass 1 around a burst (2 tokens: the splice crossfade)
MIN_GAP = 0               # extra calm frames before two bursts split: 0 = merge only when their
                          # handles overlap (12-16 run 3: 12 f handles + 12 merged a 0.3 s whip-in
                          # with the 1.8 s smash and redrew the sharp roof run between them)
CUT_HIST, CUT_CORR = 0.35, 0.35
BODY_MIN_AREA = 0.005   # a moving region this share of the frame is a body (a fist at 0.7 MP ~ 60 px)
BODY_LEVEL = 0.004      # widths/frame: a pixel "moves" above this (region growing level)
SMEAR_REL = 0.6        # a frame below this share of its shot's crisp detail is roped
SMEAR_SPAN = 8         # neighbours (each side) a frame is compared with
SMEAR_W = 480          # detail measured at this width
CUT_GUARD = 2          # frames each side of a cut never count as smear (transition blur)
REDRAW_CAP = 1.0        # all redraws together never exceed this x the clip's own frame count
FLASH_SPEED = 0.06        # a clustered "cut" (flash, whip) counts as this fast
MOVE_THR = 0.008          # a cell moves (crop box) above this, widths/frame
STILL_THR = 0.003         # a cell is still (frozen, pass 1 kept) below this over the burst
CROP_MAX_AREA = 0.6       # a bigger box redraws the whole frame
CROP_MIN_SIDE = 0.4       # a crop is at least this fraction of each side
FEATHER_PX = 24


# ------------------------------------------------------------------ measuring
def _gray(frames):
    """IMAGE [N,H,W,3] float 0..1 (torch or numpy) -> list of uint8 gray at WORK_W."""
    out = []
    for f in frames:
        a = f.detach().cpu().numpy() if hasattr(f, "detach") else np.asarray(f)
        if a.dtype != np.uint8:
            a = (np.clip(a[..., :3], 0.0, 1.0) * 255.0).astype(np.uint8)
        h, w = a.shape[:2]
        a = cv2.resize(a, (WORK_W, max(8, int(round(h * WORK_W / w)))), interpolation=cv2.INTER_AREA)
        out.append(cv2.cvtColor(a, cv2.COLOR_RGB2GRAY))
    return out


def camera_model(flow, step=8):
    """Fit the camera's similarity motion (translation + zoom + roll) to a flow field.
    -> 2x3 matrix M with dst = M @ [x, y, 1]. RANSAC: the moving subject is the outlier."""
    h, w = flow.shape[:2]
    ys, xs = np.mgrid[step // 2:h:step, step // 2:w:step]
    src = np.stack([xs.ravel(), ys.ravel()], 1).astype(np.float32)
    dst = src + flow[ys.ravel(), xs.ravel()].astype(np.float32)
    m = None
    if len(src) >= 6:
        m, _ = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC,
                                           ransacReprojThreshold=1.0, maxIters=500,
                                           confidence=0.99, refineIters=5)
    if m is None:
        med = np.median(flow.reshape(-1, 2), axis=0)
        m = np.array([[1, 0, med[0]], [0, 1, med[1]]], np.float32)
    return m.astype(np.float32)


def residual_flow(flow, m):
    """The flow minus what the camera explains."""
    h, w = flow.shape[:2]
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    px = m[0, 0] * xs + m[0, 1] * ys + m[0, 2] - xs
    py = m[1, 0] * xs + m[1, 1] * ys + m[1, 2] - ys
    return flow - np.stack([px, py], 2)


def body_speed(vec, min_area=BODY_MIN_AREA, level=BODY_LEVEL):
    """Speed of the fastest moving BODY in one frame (widths/frame), from the camera-
    removed flow field vec[h, w, 2]: connected regions moving faster than `level`, at
    least `min_area` of the frame, each read as the length of its MEDIAN motion vector --
    what the region does together. A body (fist, limb, torso) moves as one and reads its
    speed; sparks, embers and fire flecks fly every which way, so even when their flow
    halos join into one big region its median cancels to ~0. (A whole-frame percentile
    read every ember: the 12-16 fire fight read p50 0.104 and flagged all 243 frames.)"""
    mag = np.linalg.norm(vec, axis=2)
    mv = (mag > level).astype(np.uint8)
    if not mv.any():
        return 0.0
    k, lab, stats, _ = cv2.connectedComponentsWithStats(mv, connectivity=8)
    need = max(4, int(min_area * mag.size))
    best = 0.0
    for c in range(1, k):
        if stats[c, cv2.CC_STAT_AREA] < need:
            continue
        v = vec[lab == c]
        m = mag[lab == c]
        core = v[m >= 0.5 * float(np.percentile(m, 90))]   # the fast part, not its slow halo
        best = max(best, float(np.linalg.norm(np.median(core, axis=0))))
    return best


def measure(frames, cells=None):
    """-> dict(speed[n], cut[n], camera[n], cells[n, gh, gw]).

    speed[i]: motion between frame i-1 and i, camera removed (widths/frame, body_speed).
    cut[i]: frame i starts a new shot (an isolated wholesale change).
    camera[i]: how far the camera model moved the frame centre (widths, report only).
    cells: per-frame residual speed on the latent grid (gh, gw), for crop + still mask."""
    if cv2 is None:
        raise RuntimeError(f"{TAG}: needs OpenCV (opencv-python)")
    g = _gray(frames)
    n = len(g)
    gh, gw = cells if cells else (max(1, g[0].shape[0] // 8), max(1, WORK_W // 8))
    speed = np.zeros(n, np.float32)
    cam = np.zeros(n, np.float32)
    cut = np.zeros(n, bool)
    cmap = np.zeros((n, gh, gw), np.float32)
    hist = [cv2.calcHist([x], [0], None, [32], [0, 256]).ravel() for x in g]
    hist = [h / (h.sum() + 1e-6) for h in hist]
    # Refined down to full resolution with a small patch: the coarse presets lose a
    # small object that moves far (a fist, a blade) -- exactly what smears. Measured on
    # a 28 px square whipping 0.055 widths/frame: preset MEDIUM read 0.019, this 0.042.
    dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
    dis.setFinestScale(0)
    dis.setPatchSize(8)
    for i in range(1, n):
        a, b = g[i - 1], g[i]
        hh, ww = a.shape
        flow = dis.calc(a, b, None)
        m = camera_model(flow)
        # A cut is a change the camera cannot explain: frame i-1 is aligned by the
        # camera model first, so a fast zoom / whip pan (raw frames decorrelate) is not one.
        hd = 0.5 * float(np.abs(hist[i] - hist[i - 1]).sum())
        bd = max(2, int(0.08 * ww))
        wa = cv2.warpAffine(a, m, (ww, hh), flags=cv2.INTER_LINEAR,
                            borderMode=cv2.BORDER_REPLICATE)[bd:hh - bd, bd:ww - bd]
        sa, sb = wa.astype(np.float32), b[bd:hh - bd, bd:ww - bd].astype(np.float32)
        corr = float(np.corrcoef(sa.ravel(), sb.ravel())[0, 1]) if sa.std() > 1 and sb.std() > 1 else 1.0
        if hd > CUT_HIST or corr < CUT_CORR:
            cut[i] = True
            continue
        c = np.array([ww / 2.0, hh / 2.0, 1.0], np.float32)
        cam[i] = float(np.linalg.norm(m @ c - c[:2])) / ww
        res = residual_flow(flow, m) / ww
        mag = np.linalg.norm(res, axis=2)
        speed[i] = body_speed(cv2.blur(res, (5, 5)))
        cmap[i] = cv2.resize(mag, (gw, gh), interpolation=cv2.INTER_AREA)
    # An isolated wholesale change is a cut; clustered ones are flashes / whips in action.
    cand = np.where(cut)[0]
    for i in cand:
        if np.any((np.abs(cand - i) <= 3) & (cand != i)):
            cut[i] = False
            speed[i] = max(speed[i], FLASH_SPEED)
    return {"speed": speed, "cut": cut, "camera": cam, "cells": cmap}


# ------------------------------------------------------------------ gate
def _runs(mask):
    out, s = [], None
    for i, v in enumerate(list(mask) + [False]):
        if v and s is None:
            s = i
        if not v and s is not None:
            out.append((s, i - s))
            s = None
    return out


def hot_frames(speed, cut, thr=GATE_THR, min_windows=GATE_MIN_WINDOWS):
    """Frames inside SUSTAINED fast motion: one-token windows (4 frames) whose summed
    speed is over `thr`, in runs of >= min_windows windows. Cuts never count, and a
    window never sums across a cut (each shot is measured on its own)."""
    s = np.asarray(speed, np.float32).copy()
    cut = np.asarray(cut, bool)
    s[cut] = 0.0
    n = len(s)
    hot = np.zeros(n, bool)
    starts = [0] + [int(i) for i in np.where(cut)[0] if i > 0] + [n]
    for f0, f1 in zip(starts[:-1], starts[1:]):
        seg = s[f0:f1]
        if len(seg) < 4:
            continue
        w = np.convolve(seg, np.ones(4), "valid")
        for a, ln in _runs(w > thr):
            if ln >= min_windows:
                hot[f0 + a:f0 + a + ln + 3] = True
    return hot


def segments(hot, cut, handle=HANDLE, min_gap=MIN_GAP):
    """Hot runs -> redraw segments [a, b] (inclusive) with their core [ca, cb].
    Handles are `handle` frames each side, cut short AT a shot cut (the switch then
    hides in the cut, no crossfade). Runs closer than 2*handle + min_gap merge."""
    n = len(hot)
    cut = np.asarray(cut, bool)
    runs = [(a, a + ln - 1) for a, ln in _runs(hot)]
    merged = []
    for a, b in runs:
        if merged and a - merged[-1][1] - 1 < 2 * handle + min_gap:
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    out = []
    for ca, cb in merged:
        a = max(0, ca - handle)
        b = min(n - 1, cb + handle)
        cl = [i for i in range(a + 1, ca + 1) if cut[i]]
        cr = [i for i in range(cb + 1, b + 1) if cut[i]]
        if cl:
            a = cl[-1]          # the segment starts ON the cut
        if cr:
            b = cr[0] - 1       # and ends on the frame before the next cut
        out.append({"a": int(a), "b": int(b), "ca": int(max(a, ca)), "cb": int(min(b, cb)),
                    "cut_left": bool(cl) or a == 0, "cut_right": bool(cr) or b == n - 1})
    return out


def smear_score(frames, cut, span=SMEAR_SPAN, width=SMEAR_W):
    """Per frame: its fine detail (1-2.5 px band) over the sharpest of its neighbours
    (p90 of +-span frames, same shot only). ~1 = as crisp as the shot around it; a
    roped frame (H3 drew a long move inside one token: ghosted, smeared) dips to
    0.3-0.5. Relative, so a soft-looking style, smoke or a night scene is not a smear;
    measured on the defect itself, so embers, fire and an orbiting camera do not count
    (12-16: speed read the whole fire fight as fast, this found the wall smash)."""
    x = frames.detach().cpu().float().numpy() if hasattr(frames, "detach") else np.asarray(frames, np.float32)
    n = len(x)
    det = np.zeros(n, np.float32)
    for i in range(n):
        f = x[i][..., :3]
        h, w = f.shape[:2]
        g = cv2.cvtColor((np.clip(f, 0, 1) * 255).astype(np.uint8), cv2.COLOR_RGB2GRAY)
        g = cv2.resize(g, (width, max(16, int(round(h * width / w)))), interpolation=cv2.INTER_AREA).astype(np.float32)
        det[i] = float(np.abs(cv2.GaussianBlur(g, (0, 0), 1.0) - cv2.GaussianBlur(g, (0, 0), 2.5)).mean())
    cut = np.asarray(cut, bool)
    starts = [0] + [int(i) for i in np.where(cut)[0] if i > 0] + [n]
    rel = np.ones(n, np.float32)
    for a, b in zip(starts[:-1], starts[1:]):
        for i in range(a, b):
            ref = float(np.percentile(det[max(a, i - span):min(b, i + span + 1)], 90))
            rel[i] = det[i] / ref if ref > 1e-6 else 1.0
    return rel


def smear_frames(rel, cut, thr=SMEAR_REL, guard=CUT_GUARD):
    """Frames to redraw: roped frames (rel < thr) widened by 2 frames each side (a
    smear spans its token), runs of >= 4. The `guard` frames on each side of a cut are
    never a smear (a cut's own transition frame often blurs)."""
    rel = np.asarray(rel, np.float32)
    cut = np.asarray(cut, bool)
    n = len(rel)
    bad = rel < float(thr)
    for c in np.where(cut)[0]:
        bad[max(0, c - guard):min(n, c + guard)] = False
    hot = np.zeros(n, bool)
    for i in np.where(bad)[0]:
        hot[max(0, i - 2):min(n, i + 3)] = True
    out = np.zeros(n, bool)
    for a, ln in _runs(hot):
        if ln >= 4:
            out[a:a + ln] = True
    return out


def budget_plans(segs, speed, cut, n, on_2s=False, cap=REDRAW_CAP, min_windows=GATE_MIN_WINDOWS):
    """-> (kept [(seg, plan)] in clip order, notes). The redraws together stay within
    `cap` x n frames: bursts are taken fastest first; one that does not fit is trimmed
    from its calmer end (4 frames at a time) down to its fastest stretch, or skipped.
    HTC never pays more than one generate the size of the clip it was given."""
    speed = np.asarray(speed, np.float32)
    cut = np.asarray(cut, bool)
    left = int(cap * n)
    kept, notes = [], []
    peak = lambda s: float(speed[s["ca"]:s["cb"] + 1].max()) if s["cb"] >= s["ca"] else 0.0  # noqa: E731
    for seg in sorted(segs, key=peak, reverse=True):
        orig = seg
        pl = plan(seg, speed, cut, on_2s=on_2s)
        ca, cb = seg["ca"], seg["cb"]
        trimmed = False
        while len(pl["smap"]) > left:
            if cb - ca + 1 - 4 < min_windows + 3:
                pl = None
                break
            if float(speed[ca:ca + 4].sum()) <= float(speed[cb - 3:cb + 1].sum()):
                ca += 4
            else:
                cb -= 4
            hot = np.zeros(n, bool)
            hot[ca:cb + 1] = True
            seg = segments(hot, cut)[0]
            pl = plan(seg, speed, cut, on_2s=on_2s)
            trimmed = True
        if pl is None:
            notes.append(f"skipped {orig['ca'] / 24.0:.2f}-{(orig['cb'] + 1) / 24.0:.2f}s (over the "
                         f"redraw cap of {int(cap * n)} frames)")
            continue
        if trimmed:
            notes.append(f"trimmed to its fastest {(seg['cb'] - seg['ca'] + 1) / 24.0:.2f}s "
                         f"({seg['ca'] / 24.0:.2f}-{(seg['cb'] + 1) / 24.0:.2f}s) to fit the cap")
        left -= len(pl["smap"])
        kept.append((seg, pl))
    kept.sort(key=lambda sp: sp[0]["a"])
    return kept, notes


# ------------------------------------------------------------------ holds (smear / recover)
def valid_length(n):
    n = max(5, int(n))
    return n if (n - 5) % GRID == 0 else GRID * ((n - 5) // GRID + 1) + 5


def token_of(p):
    """Stretched frame p -> its latent token index on H3's (1,4,4,4,4) grid."""
    q, r = divmod(int(p), GRID)
    return q * 5 + (0 if r == 0 else 1 + (r - 1) // 4)


def n_tokens(length):
    return token_of(int(length) - 1) + 1


def _token_k(speed, i, b, cut, budget, on_2s):
    """Source frames the next 4-frame token takes from frame i: 4 / 2 / 1 (1 = held 4x)."""
    left = b - i + 1
    lim = left
    for j in range(1, min(4, left)):
        if cut[i + j]:
            lim = j            # never across a shot cut
            break
    if on_2s:
        return min(2, lim)
    for k in (4, 2, 1):
        if k > lim:
            continue
        if k == 1 or float(np.sum(speed[i + 1:i + k])) <= budget:
            return k
    return 1


def plan(seg, speed, cut, budget=TOKEN_BUDGET, on_2s=False):
    """The slowed clip for one segment.

    -> dict(smap: source frame per stretched frame (len = a valid H3 length),
            frozen: per stretched frame (handle or padding: kept from pass 1),
            rmap: source frame -> stretched frame to read back,
            stretch: stretched length / source length).
    Handles run at normal speed (4 frames per token). In the core each token takes
    4, 2 or 1 frames (the most whose motion stays under `budget`); on_2s: one
    drawing per 2 frames, each drawing its own token (anime cadence)."""
    a, b, ca, cb = seg["a"], seg["b"], seg["ca"], seg["cb"]
    speed = np.asarray(speed, np.float32)
    cut = np.asarray(cut, bool)
    smap, frozen, rmap = [], [], {}
    i, p = a, 0
    while i <= b:
        handle = i < ca or i > cb
        if p % GRID == 0:                       # the single-frame token
            smap.append(i)
            frozen.append(handle)
            rmap[i] = p
            i += 1
            p += 1
            continue
        if handle:
            k = 4
            lim = min(4, b - i + 1)
            for j in range(1, lim):
                if cut[i + j] or (i < ca <= i + j) or (i <= cb < i + j):
                    lim = j            # a handle token ends at a cut or the core edge
                    break
            k = max(x for x in (4, 2, 1) if x <= lim)
        else:
            k = _token_k(speed, i, min(b, cb), cut, budget, on_2s)
        h = 4 // k
        two = on_2s and not handle and k == 2
        for j in range(k):
            src = i if two else i + j          # on 2s: the drawing is the first frame
            for _ in range(h if not two else 2):
                smap.append(src)
                frozen.append(handle)
        for j in range(k):
            rmap[i + j] = p + ((0 if two else j * h) + ((h if not two else 2) - 1) // 2)
        i += k
        p += 4
    length = valid_length(len(smap))
    while len(smap) < length:                   # pad: hold the last frame, frozen
        smap.append(b)
        frozen.append(True)
    return {"smap": smap, "frozen": frozen, "rmap": rmap,
            "stretch": len(smap) / float(b - a + 1)}


def frozen_tokens(frozen):
    """Per latent token: True when every stretched frame in it is frozen."""
    toks = {}
    for p, f in enumerate(frozen):
        t = token_of(p)
        toks[t] = toks.get(t, True) and bool(f)
    return [toks[t] for t in range(len(toks))]


# ------------------------------------------------------------------ crop, still mask, blend
def crop_box(cells, width, height, move_thr=MOVE_THR):
    """Box (x0, y0, x1, y1) in pixels around everything that moves in `cells`
    [n, gh, gw] (camera removed), with margin, on the 16 px grid. The whole frame when
    the box would cover most of it, or nothing moves."""
    if cells is None or len(cells) == 0:
        return (0, 0, int(width), int(height)), False
    mx = np.asarray(cells).max(0)
    ys, xs = np.where(mx > move_thr)
    if len(xs) == 0:
        return (0, 0, int(width), int(height)), False
    gh, gw = mx.shape
    x0, x1 = xs.min() / gw * width, (xs.max() + 1) / gw * width
    y0, y1 = ys.min() / gh * height, (ys.max() + 1) / gh * height
    bw, bh = x1 - x0, y1 - y0
    bw2 = max(bw * 1.5 + 2 * SPATIAL, CROP_MIN_SIDE * width)
    bh2 = max(bh * 1.5 + 2 * SPATIAL, CROP_MIN_SIDE * height)
    if bw2 * bh2 > CROP_MAX_AREA * width * height:
        return (0, 0, int(width), int(height)), False
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    w16 = min(int(width) // SPATIAL * SPATIAL, int(np.ceil(bw2 / SPATIAL)) * SPATIAL)
    h16 = min(int(height) // SPATIAL * SPATIAL, int(np.ceil(bh2 / SPATIAL)) * SPATIAL)
    xa = int(np.clip(round((cx - w16 / 2.0) / SPATIAL) * SPATIAL, 0, int(width) - w16))
    ya = int(np.clip(round((cy - h16 / 2.0) / SPATIAL) * SPATIAL, 0, int(height) - h16))
    return (xa, ya, xa + w16, ya + h16), True


def still_cells(cells, box, width, height, still_thr=STILL_THR):
    """Latent-cell mask [h16, w16] of the crop: True where nothing moved over the burst."""
    x0, y0, x1, y1 = box
    hc, wc = (y1 - y0) // SPATIAL, (x1 - x0) // SPATIAL
    mx = np.asarray(cells).max(0) if len(cells) else None
    if mx is None:
        return np.zeros((hc, wc), bool)
    full = cv2.resize(mx, (int(width) // SPATIAL, int(height) // SPATIAL),
                      interpolation=cv2.INTER_NEAREST)
    sub = full[y0 // SPATIAL:y0 // SPATIAL + hc, x0 // SPATIAL:x0 // SPATIAL + wc]
    still = sub < still_thr
    # never freeze the whole crop (then there is nothing to redraw)
    if still.all():
        still[:] = False
    return still


def _smooth(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3 - 2 * x)


def time_weights(seg):
    """Per source frame of the segment: 1 in the core, ramping 0 -> 1 across each handle.
    Handles are frozen pass 1 in the redraw, so the ramp blends pass 1 with (re-encoded)
    pass 1 -- never two takes of one moment. A handle cut short by a shot cut ramps over
    what is left (the segment never reaches into the other shot)."""
    a, b, ca, cb = seg["a"], seg["b"], seg["ca"], seg["cb"]
    w = np.ones(b - a + 1, np.float32)
    if ca > a:
        ln = ca - a
        w[:ln] = _smooth((np.arange(ln) + 1) / float(ln + 1))
    if cb < b:
        ln = b - cb
        w[-ln:] = _smooth((np.arange(ln, 0, -1)) / float(ln + 1))
    return w


def space_weights(box, still, feather=FEATHER_PX, full_frame=False):
    """Paste mask [h, w] for the crop: feathered at the crop edge (not at frame edges)
    and 0 on still cells (pass 1's own pixels come back there)."""
    x0, y0, x1, y1 = box
    h, w = y1 - y0, x1 - x0
    m = np.ones((h, w), np.float32)
    if not full_frame:
        ramp = _smooth((np.arange(feather) + 1) / float(feather + 1)).astype(np.float32)
        f = min(feather, h // 4, w // 4)
        if f > 0:
            r = ramp[-f:] if f < feather else ramp
            m[:f] *= r[:, None]
            m[-f:] *= r[::-1][:, None]
            m[:, :f] *= r[None, :]
            m[:, -f:] *= r[::-1][None, :]
    if still is not None and still.any():
        # Feather OUTWARD into the still cells: the moving cells are dilated one cell
        # first, so every moving pixel keeps weight 1 (no pass-1 smear ghost under it).
        mov = cv2.dilate((~still).astype(np.uint8), np.ones((3, 3), np.uint8)).astype(np.float32)
        s = cv2.resize(mov, (w, h), interpolation=cv2.INTER_NEAREST)
        s = cv2.GaussianBlur(s, (0, 0), SPATIAL / 3.0)
        moving_px = cv2.resize((~still).astype(np.uint8), (w, h),
                               interpolation=cv2.INTER_NEAREST).astype(bool)
        s[moving_px] = 1.0
        m *= np.clip(s, 0.0, 1.0)
    return m
