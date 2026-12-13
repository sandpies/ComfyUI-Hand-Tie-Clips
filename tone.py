"""Tone compensation for chained H3 segments.

The H3 denoiser applies a tone bias to each generated segment, which shows up as
a brightness step at the seam between hops. This module estimates that bias on
the overlap -- the segment's first frames against the source frames they
reconstruct -- and undoes it across the whole segment.

The estimator, and the reasoning behind the three modes, is ported from
`rkfg/ComfyUI-MiniMaxH3-ToneCompensate` (MIT). This pack is MIT too, so the code
travels; the credit does not travel by itself, hence this paragraph. Changes
from upstream: the overlap default is our 22 frames rather than his 48, `"off"`
is a real mode so callers need no branch, and the math is split from the node so
it can be tested without a running server (same reason `plan.py` and `refs.py`
have no ComfyUI imports).

The three modes, most to least specific:

- frame_shift: per-frame per-channel additive shift. The target's first frames
  are the model's regeneration of the source (similar content, not a pixel-wise
  transform), so the bias is best captured as a per-frame shift of the mean.
  Matches the overlap exactly and applies the last overlap frame's shift to the
  continuation (no seam).
- gain_bias:   global per-channel affine  s = A*g + C. Robust, extrapolates
  cleanly; good when the drift is a roughly uniform shift/compression.
- lut:         per-pixel piecewise-linear tone curve. Captures nonlinear drift.
  Long described here as overfitting on regenerated content; MEASURED on a
  3-hop chain it tracks `gain_bias` to within 0.02/255 at both seams, so on
  that evidence the overfitting is not observable and the warning was
  inherited rather than tested. Left in the list; treat the caution as
  unproven, not established.

Alignment: source's last `overlap` frames are paired with target's first
`overlap` frames, so the whole previous segment can be passed as `source` and it
auto-crops to the tail.
"""
from __future__ import annotations

import torch
from comfy_api.latest import io

TAG = "HTCTone"
MODES = ["off", "frame_shift", "gain_bias", "lut", "anchor", "chroma"]
# The chain node's list. "anchor+carry" = anchor, plus the carried latent of a
# motion_context continuation pulled to its scene's first hop (latents.carry_pull).
# Chain-only: HTCToneCompensate works on pictures and has no carry.
# NOT LISTED (11-22): the same-seed 5-hop A/B held chroma
# (-13% -> -5% by hop 5) but the user saw B's hops shift MORE than plain anchor,
# and decoded texture rose (+39% vs +24% at hop 4). The code stays; run() still
# honours the value, so a saved graph carrying it keeps working. Flip to list it.
CARRY_MODE = "anchor+carry"
CARRY_LISTED = False
CHAIN_MODES = MODES + ([CARRY_MODE] if CARRY_LISTED else [])

# --- anchor mode ------------------------------------------------------------
# The other three modes are seam-LOCAL: they measure the denoiser's tone bias on
# the overlap and cancel it, which makes each join exact. They do not touch the
# exposure falloff that happens *inside* a hop, and that part still compounds --
# hop 2 starts where hop 1 ended, darkens across its own 362 frames, hands that
# darker tail to hop 3, and so on. The 8x15s chain measured a luma slide of
# 46 -> 11 across hops 2-6 with the seam step already corrected.
#
# `anchor` is frame_shift plus a second stage that pulls each hop's overall look
# back toward HOP 1's, which is the only tone in the chain nobody drifted into.
# Two properties make it safe to stack on top of the seam correction:
#
#   * The pull is RAMPED from zero over the first `ANCHOR_RAMP` frames, so the
#     seam itself is untouched -- frame 0 of a hop still matches the previous
#     hop's last frame exactly. Without the ramp, a per-hop constant offset
#     would re-introduce precisely the step frame_shift just removed.
#   * It is CAPPED per hop (`ANCHOR_MAX_SHIFT`) and scaled by `strength`, so it
#     corrects a slide over several hops rather than snapping one hop back and
#     visibly pumping the exposure.
#
# A scene that is *meant* to get darker looks identical to drift from here, so
# a shot can opt out (`"tone": "free"`) or move the anchor to itself
# (`"tone": "rebase"`). See plan.py's `tone` field.
#
# The anchor measures and corrects in CIE Lab, not in RGB. It used to match a
# per-channel RGB mean, and a ten-run 9-hop study showed why that is not enough:
# across every relay chain the skin lost about a fifth of its colourfulness
# (chroma 33.6 -> 23.8) and darkened (L* 52.3 -> 45.0) while the hue angle did
# not move. That is a loss of chroma plus a loss of level -- exactly the two
# things an RGB mean cannot separate, because pulling three channel means toward
# a target restores the average colour of the frame and leaves it just as grey.
# Lab splits them: L* carries the level, a*/b* carry the colour, and the SPREAD
# of L* carries how much contrast the hop has left. All four are pulled.
#
# The cap and the ramp are unchanged in spirit. `ANCHOR_MAX_SHIFT` is still
# quoted in 0..1 RGB units because it is user-facing and has muscle memory
# behind it; it is converted to Lab units on use (0.06 -> 6 Lab units, which is
# about what 15/255 is worth around mid grey).
ANCHOR_STRENGTH = 0.35   # fraction of the measured gap closed per hop
ANCHOR_MAX_SHIFT = 0.06  # hard cap per hop, in 0..1 units (~15/255, ~6 Lab units)
ANCHOR_RAMP = 48         # frames to reach full correction (2 s at 24 fps)
ANCHOR_MAX_GAIN = 0.15   # hard cap on the L* spread correction, as a ratio
ANCHOR_STAT_FRAMES = 24  # frames sampled when measuring a hop (0 = all of them)
# Seam ramp (11-22, CARRY_AB): the seam match above works on the 22-frame overlap's
# averages, so the two frames that touch at a join can still disagree; on a 5-hop
# run that left a 1-frame b* snap of 0.37-0.70 against 0.04 for an ordinary frame.
# The ramp measures that exact pair and removes the step from the INCOMING hop,
# fading out over SEAM_RAMP frames. It never touches the previous hop's frames
# (the old pixel seam bridge did, and smeared camera moves backwards over the join).
SEAM_RAMP = 24          # frames over which the removed step fades out (1 s at 24 fps)
SEAM_MAX_STEP = 3.0     # Lab units; a bigger jump at the cut is content, left alone
SEAM_MIN_STEP = 0.05    # Lab units; below this there is nothing to fix
# Pixels converted to Lab at once. The conversion needs several full-size
# intermediates (X, Y, Z, then f() of each), so a 362-frame 1344x768 hop done in
# one go would ask for tens of gigabytes it does not need. Chunking holds the
# working set at roughly one 8 MPix slab whatever the hop length.
_LAB_CHUNK_PIXELS = 8_000_000

_TABLE = 4096  # dense LUT resolution used when applying the lut mode

# Our native overlap: 0.9 s at 24 fps, the H3 continuation length. Upstream
# defaults to 48 (2 s) because that is what his workflow pins with.
DEFAULT_OVERLAP = 22


def _fit_affine(src, tgt):
    """Regress source on generated per channel: s = A*g + C. Return (A, C) as [1,1,1,C]."""
    c_out = src.shape[-1]
    gain = torch.ones(1, 1, 1, c_out, dtype=torch.float32, device=src.device)
    bias = torch.zeros(1, 1, 1, c_out, dtype=torch.float32, device=src.device)
    for c in range(c_out):
        s = src[..., c].reshape(-1).float()
        g = tgt[..., c].reshape(-1).float()
        gm = g.mean()
        sm = s.mean()
        dg = g - gm
        den = (dg * dg).sum()
        if den < 1e-12:
            A, C = 1.0, float(sm - gm)
        else:
            A = float((dg * (s - sm)).sum() / den)
            C = float(sm - A * gm)
        if abs(A) < 1e-6:
            A = 1.0
        gain[0, 0, 0, c] = A
        bias[0, 0, 0, c] = C
    return gain, bias


def _monotone(ys):
    """Make ys non-decreasing (guards against bin-mean inversions from noise)."""
    v = ys.tolist()
    best = v[0]
    out = []
    for y in v:
        if y > best:
            best = y
        out.append(best)
    return torch.tensor(out, dtype=torch.float32, device=ys.device)


def _lut_control(s, g, bins):
    """Build per-channel control points from paired pixels.

    For each generated-value bin that actually occurs, store (mean generated,
    mean source). Using the means as x keeps boundary segments exact -- bin
    centres would skew the outer slopes. Returns sorted (xs, ys).
    """
    dev = g.device
    idx = torch.clamp(torch.floor(g * bins), 0, bins - 1).long()
    sums_s = torch.zeros(bins, dtype=torch.float32, device=dev)
    sums_g = torch.zeros(bins, dtype=torch.float32, device=dev)
    counts = torch.zeros(bins, dtype=torch.float32, device=dev)
    sums_s.index_add_(0, idx, s)
    sums_g.index_add_(0, idx, g)
    counts.index_add_(0, idx, torch.ones_like(idx, dtype=torch.float32))
    nz = counts > 0
    xs = (sums_g / counts)[nz]
    ys = (sums_s / counts)[nz]
    return xs, _monotone(ys)


def _linfit(x, y):
    """Least-squares line y = slope*x + intercept. Return (slope, intercept)."""
    xm, ym = x.mean(), y.mean()
    dx = x - xm
    den = (dx * dx).sum()
    if den < 1e-12:
        return 0.0, ym.item()
    slope = float((dx * (y - ym)).sum() / den)
    return slope, float(ym - slope * xm)


def _pwl(query, xs, ys):
    """Piecewise-linear evaluation of the (xs, ys) control points at query.

    The interior is interpolated; the ends extrapolate with a robust slope
    (least-squares on the outermost K points) so a single noisy boundary bin
    cannot skew the extrapolation.
    """
    n = xs.numel()
    if n == 1:
        return torch.full_like(query, ys.item())
    k = min(5, n)
    ls, lb = _linfit(xs[:k], ys[:k])
    rs, rb = _linfit(xs[-k:], ys[-k:])
    i = torch.clamp(torch.searchsorted(xs, query), 1, n - 1)
    xl, xr = xs[i - 1], xs[i]
    yl, yr = ys[i - 1], ys[i]
    out = yl + (yr - yl) * (query - xl) / (xr - xl)
    left, right = query < xs[0], query > xs[-1]
    out = torch.where(left, ls * query + lb, out)
    out = torch.where(right, rs * query + rb, out)
    return out


def _apply_lut(x, xs, ys, table=_TABLE):
    """Apply a per-channel control LUT to x (values in [0,1])."""
    dense = _pwl(torch.linspace(0, 1, table, device=x.device), xs, ys)
    idx = torch.clamp(torch.floor(x * table), 0, table - 1).long()
    return dense[idx]


# --- sRGB <-> CIE Lab --------------------------------------------------------
# Standard sRGB D65 primaries and the CIE 1976 L*a*b* transfer, written out in
# torch rather than pulled from a library: this module deliberately imports
# nothing but torch so it can be tested without a running server, and OpenCV's
# 8-bit Lab (which quantises L* to 0..255) would throw away the precision the
# spread measurement needs.
_SRGB_TO_XYZ = (
    (0.4124564, 0.3575761, 0.1804375),
    (0.2126729, 0.7151522, 0.0721750),
    (0.0193339, 0.1191920, 0.9503041),
)
_XYZ_TO_SRGB = (
    (3.2404542, -1.5371385, -0.4985314),
    (-0.9692660, 1.8760108, 0.0415560),
    (0.0556434, -0.2040259, 1.0572252),
)
_WHITE = (0.95047, 1.00000, 1.08883)  # D65
_LAB_EPS = 216.0 / 24389.0
_LAB_KAPPA = 24389.0 / 27.0


# f(XYZ/white) -> Lab and back are linear, so they fold into the same matmul
# form as the colour primaries. Written as matrices rather than as three
# expressions and a `torch.stack` because on a full 1344x768 frame the matmul is
# an order of magnitude quicker (0.003 s against 0.032 s measured), and this
# runs six times over every hop.
_F_TO_LAB = ((0.0, 116.0, 0.0), (500.0, -500.0, 0.0), (0.0, 200.0, -200.0))
_LAB_TO_F = ((1.0 / 116.0, 1.0 / 500.0, 0.0),
             (1.0 / 116.0, 0.0, 0.0),
             (1.0 / 116.0, 0.0, -1.0 / 200.0))
_LAB_BIAS = (-16.0, 0.0, 0.0)
_F_BIAS = (16.0 / 116.0, 16.0 / 116.0, 16.0 / 116.0)

_CACHE = {}


def _const(name, values, like):
    """A [3] or [3,3] constant on the right device and dtype, made once."""
    key = (name, like.device, like.dtype)
    hit = _CACHE.get(key)
    if hit is None:
        hit = torch.tensor(values, dtype=like.dtype, device=like.device)
        if hit.dim() == 2:
            hit = hit.transpose(0, 1).contiguous()  # row-major -> x @ m
        _CACHE[key] = hit
    return hit


def _srgb_to_lab(rgb):
    """[..., 3] sRGB in 0..1 -> [..., 3] Lab (L* 0..100, a*/b* roughly +-128)."""
    c = rgb.clamp(0.0, 1.0)
    lin = torch.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    t = (lin @ _const("srgb2xyz", _SRGB_TO_XYZ, lin)
         / _const("white", _WHITE, lin)).clamp_min(0.0)
    f = torch.where(t > _LAB_EPS,
                    t.clamp_min(1e-12) ** (1.0 / 3.0),
                    (_LAB_KAPPA * t + 16.0) / 116.0)
    return f @ _const("f2lab", _F_TO_LAB, f) + _const("labbias", _LAB_BIAS, f)


def _lab_to_srgb(lab):
    """Inverse of `_srgb_to_lab`, clamped back into 0..1."""
    f = lab @ _const("lab2f", _LAB_TO_F, lab) + _const("fbias", _F_BIAS, lab)
    f3 = f ** 3
    t = torch.where(f3 > _LAB_EPS, f3, (116.0 * f - 16.0) / _LAB_KAPPA)
    lin = ((t * _const("white", _WHITE, t))
           @ _const("xyz2srgb", _XYZ_TO_SRGB, t)).clamp_min(0.0)
    srgb = torch.where(lin <= 0.0031308,
                       12.92 * lin,
                       1.055 * lin.clamp_min(1e-12) ** (1.0 / 2.4) - 0.055)
    return srgb.clamp(0.0, 1.0)


def _lab_chunk(n_frames, h, w):
    """How many frames to convert at a time, given the frame size."""
    per = max(1, int(h) * int(w))
    return max(1, min(int(n_frames), int(_LAB_CHUNK_PIXELS // per) or 1))


def anchor_stats(imgs, sample=ANCHOR_STAT_FRAMES):
    """The tone reference for `anchor` mode: a hop's Lab moments.

    Four numbers, not a per-frame curve: the thing being corrected is the hop's
    overall look, and anything finer would start fighting the content.

        [0] mean L*  -- how light the hop is
        [1] mean a*  -- red/green
        [2] mean b*  -- yellow/blue
        [3] std  L*  -- how much contrast it has left

    a* and b* are the pair that a per-channel RGB mean could not hold on its
    own, and the L* spread is what hardens when a face bakes. Accumulated in
    frame chunks so a long hop never materialises its own Lab copy.

    Read from at most `sample` evenly spaced frames. These are four moments over
    tens of millions of pixels; a 362-frame hop and 24 frames drawn from it
    agree to well under a tenth of a Lab unit, and the Lab conversion is the
    expensive part of the whole mode. Pass `sample=0` to read every frame.

    Returns a [4] float32 CPU tensor, or None for an empty input.
    """
    if imgs is None or int(imgs.shape[0]) == 0:
        return None
    x = imgs
    n = int(x.shape[0])
    k = int(sample or 0)
    if 0 < k < n:
        x = x[torch.linspace(0, n - 1, k).round().long().unique()]
    n, h, w = int(x.shape[0]), int(x.shape[1]), int(x.shape[2])
    step = _lab_chunk(n, h, w)
    tot = torch.zeros(3, dtype=torch.float64)
    sq = torch.zeros((), dtype=torch.float64)
    count = 0
    for s in range(0, n, step):
        lab = _srgb_to_lab(x[s:s + step].float())
        flat = lab.reshape(-1, 3).double()
        tot += flat.sum(dim=0).cpu()
        sq += (flat[:, 0] * flat[:, 0]).sum().cpu()
        count += int(flat.shape[0])
    if count == 0:
        return None
    mean = tot / count
    var = max(0.0, float(sq / count - mean[0] * mean[0]))
    return torch.tensor([float(mean[0]), float(mean[1]), float(mean[2]),
                         var ** 0.5], dtype=torch.float32)


def anchor_note(stats):
    """One line describing an anchor reference, for the hop-1 log."""
    if stats is None:
        return "none"
    v = [float(t) for t in stats.reshape(-1).tolist()]
    return (f"L*{v[0]:.1f} a*{v[1]:+.1f} b*{v[2]:+.1f} "
            f"(chroma {(v[1] * v[1] + v[2] * v[2]) ** 0.5:.1f}, "
            f"L* spread {v[3]:.1f})")


def anchor_pull(target, ref_stats, strength=ANCHOR_STRENGTH,
                max_shift=ANCHOR_MAX_SHIFT, ramp=ANCHOR_RAMP,
                max_gain=ANCHOR_MAX_GAIN):
    """Ease `target`'s look back toward `ref_stats`. -> (images, note).

    Applied AFTER the seam correction, so `target` is already continuous with
    the previous hop. The correction ramps in from zero across the first `ramp`
    frames and holds after that, which is what keeps the seam exact: frame 0 is
    returned unchanged, and by the hop's tail the full (capped) correction is in
    effect. The next hop's seam correction then matches that corrected tail, so
    the offset carries forward on its own and never has to be tracked.

    Four corrections, each closing `strength` of its own measured gap:

      * L* mean   -- shifted, capped at `max_shift` in Lab units
      * a*, b*    -- shifted, same cap; this is the chroma the chain loses
      * L* spread -- scaled about the hop's own mean, capped at `max_gain`

    The spread is a gain rather than a shift, which is why it has its own cap:
    a ratio applied to a hop whose contrast has genuinely collapsed (a fade, a
    cut to a flat wall) would otherwise stretch it hard.

    Returns `(target, "")` unchanged when there is nothing worth doing, so the
    caller needs no branch.
    """
    if target is None or ref_stats is None:
        return target, ""
    strength = float(strength)
    if strength <= 0.0:
        return target, ""

    n = int(target.shape[0])
    if n == 0:
        return target, ""

    cur = anchor_stats(target)
    if cur is None:
        return target, ""
    ref = ref_stats.reshape(-1).float().cpu()

    cap = abs(float(max_shift)) * 100.0  # 0..1 RGB units -> Lab units
    want = (ref[:3] - cur[:3]) * strength
    # Whether the cap bound is worth saying out loud. A capped hop prints the
    # same number on every axis -- a 10-hop run logged "anchor r-0.0600 g-0.0600
    # b-0.0600" at a location cut -- which reads like a measurement of the scene
    # and is actually the limit, identical because it is one constant. The
    # correction is right; the line was not, so it names itself.
    capped = float((want.abs() - cap).max())
    want = want.clamp(-cap, cap)

    # Spread: ratio toward the reference, eased by the same strength.
    gcap = abs(float(max_gain))
    if float(cur[3]) > 1e-3 and float(ref[3]) > 1e-3:
        gain = 1.0 + (float(ref[3]) / float(cur[3]) - 1.0) * strength
        g_capped = abs(gain - 1.0) > gcap + 1e-9
        gain = min(1.0 + gcap, max(1.0 - gcap, gain))
    else:
        gain, g_capped = 1.0, False

    # Below ~0.1 Lab units the correction is not visible and not worth the copy.
    if float(want.abs().max()) < 0.1 and abs(gain - 1.0) < 1e-3:
        return target, ""

    # `ramp=0` means there is no join to protect -- a chain's first hop, or a
    # restart hop, which opens on the photograph rather than on a previous
    # frame. Those take the correction whole from frame 0; ramping them would
    # spend the opening seconds fading into the look.
    w = torch.ones(n, dtype=torch.float32)
    r = 0 if int(ramp) <= 0 else max(2, min(int(ramp), n))
    if n > 1 and r:
        w[:r] = torch.linspace(0.0, 1.0, r, dtype=torch.float32)

    h, wd = int(target.shape[1]), int(target.shape[2])
    step = _lab_chunk(n, h, wd)
    out = torch.empty_like(target)
    # The whole correction is diagonal in Lab -- L* scaled about the hop's own
    # mean then shifted, a* and b* shifted -- so it is one multiply and one add,
    # not three expressions and a stack.
    L0 = float(cur[0])
    lab_gain = torch.tensor([gain, 1.0, 1.0], dtype=torch.float32)
    lab_bias = torch.tensor([L0 * (1.0 - gain) + float(want[0]),
                             float(want[1]), float(want[2])],
                            dtype=torch.float32)
    for s in range(0, n, step):
        src = target[s:s + step].float()
        g_ = lab_gain.to(device=src.device)
        b_ = lab_bias.to(device=src.device)
        rgb = _lab_to_srgb(_srgb_to_lab(src) * g_ + b_)
        if s >= r:
            # Past the ramp every frame takes the correction whole, and the
            # blend below would be a full-size multiply-add for nothing. That is
            # most of a hop.
            out[s:s + step] = rgb.to(target.dtype)
            continue
        # Blend in RGB, not in Lab: the ramp exists to keep frame 0 EXACTLY as
        # it came in, and only a blend against the untouched source guarantees
        # that through a non-linear round trip.
        wt = w[s:s + step].to(device=src.device).view(-1, 1, 1, 1)
        out[s:s + step] = (src * (1.0 - wt) + rgb * wt).to(target.dtype)

    d = [float(t) for t in want.tolist()]
    gap = float((ref[0] - cur[0]))
    note = (f"anchor L*{d[0]:+.2f} a*{d[1]:+.2f} b*{d[2]:+.2f} "
            f"spread x{gain:.3f} (L* gap {gap:+.1f}, ramp {r}f)")
    if capped > 1e-6 or g_capped:
        note += (f" -- CAPPED at {cap:.1f} Lab / x{1 + gcap:.2f}, "
                 f"{max(capped, 0.0):.1f} Lab short of the pull it asked for. "
                 f"A gap this size is usually the shot genuinely changing, not "
                 f"drift; the cap is what stops it chasing that.")
    return out, note


def chroma_stats(imgs, sample=ANCHOR_STAT_FRAMES):
    """CIE Lab chroma moments `[mean_a, mean_b, std_a, std_b]` (chunked, flat RAM)."""
    if imgs is None or int(imgs.shape[0]) == 0:
        return None
    x = imgs
    n = int(x.shape[0])
    k = int(sample or 0)
    if 0 < k < n:
        x = x[torch.linspace(0, n - 1, k).round().long().unique()]
    n, h, w = int(x.shape[0]), int(x.shape[1]), int(x.shape[2])
    step = _lab_chunk(n, h, w)
    tot_ab = torch.zeros(2, dtype=torch.float64)
    sq_ab = torch.zeros(2, dtype=torch.float64)
    count = 0
    for s in range(0, n, step):
        lab = _srgb_to_lab(x[s:s + step].float())
        ab = lab[..., 1:3].reshape(-1, 2).double()
        tot_ab += ab.sum(dim=0).cpu()
        sq_ab += (ab * ab).sum(dim=0).cpu()
        count += int(ab.shape[0])
    if count == 0:
        return None
    mean_ab = tot_ab / count
    var_ab = (sq_ab / count - mean_ab * mean_ab).clamp_min(0.0)
    std_ab = var_ab.sqrt()
    return torch.tensor(
        [float(mean_ab[0]), float(mean_ab[1]), float(std_ab[0]), float(std_ab[1])],
        dtype=torch.float32,
    )


def chroma_pull(target, ref_stats, strength=0.85, max_shift=ANCHOR_MAX_SHIFT,
                ramp=ANCHOR_RAMP, max_gain=0.18, in_place=False):
    """Match CIE Lab chroma (`a*`, `b*` mean & spread) toward `ref_stats` while
    leaving `L*` brightness completely untouched (fixes global tone_lock face darkening).
    """
    if target is None or ref_stats is None:
        return target, ""
    strength = float(strength)
    if strength <= 0.0:
        return target, ""
    n = int(target.shape[0])
    if n == 0:
        return target, ""
    cur = chroma_stats(target)
    if cur is None:
        return target, ""
    ref = ref_stats.reshape(-1).float().cpu()

    cap = abs(float(max_shift)) * 120.0
    want_ab = ((ref[:2] - cur[:2]) * strength).clamp(-cap, cap)
    gcap = abs(float(max_gain))
    gains = [1.0, 1.0]
    for ci in range(2):
        c_sd, r_sd = float(cur[2 + ci]), float(ref[2 + ci])
        if c_sd > 0.5 and r_sd > 0.5:
            g = 1.0 + (r_sd / c_sd - 1.0) * strength
            gains[ci] = min(1.0 + gcap, max(1.0 - gcap, g))

    if float(want_ab.abs().max()) < 0.08 and max(abs(g - 1.0) for g in gains) < 1e-3:
        return target, ""

    w = torch.ones(n, dtype=torch.float32)
    r = 0 if int(ramp) <= 0 else max(2, min(int(ramp), n))
    if n > 1 and r:
        w[:r] = torch.linspace(0.0, 1.0, r, dtype=torch.float32)

    h, wd = int(target.shape[1]), int(target.shape[2])
    step = _lab_chunk(n, h, wd)
    out = target if in_place else torch.empty_like(target)
    ab0 = cur[:2]
    g_vec = torch.tensor([1.0, gains[0], gains[1]], dtype=torch.float32)
    b_vec = torch.tensor([
        0.0,
        float(ab0[0]) * (1.0 - gains[0]) + float(want_ab[0]),
        float(ab0[1]) * (1.0 - gains[1]) + float(want_ab[1]),
    ], dtype=torch.float32)
    for s in range(0, n, step):
        src = target[s:s + step].float()
        g_ = g_vec.to(device=src.device)
        b_ = b_vec.to(device=src.device)
        rgb = _lab_to_srgb(_srgb_to_lab(src) * g_ + b_)
        if s >= r:
            out[s:s + step] = rgb.to(target.dtype)
            continue
        wt = w[s:s + step].to(device=src.device).view(-1, 1, 1, 1)
        out[s:s + step] = (src * (1.0 - wt) + rgb * wt).to(target.dtype)

    note = (f"chroma a*{float(want_ab[0]):+.2f} b*{float(want_ab[1]):+.2f} "
            f"spread x{gains[0]:.3f}/{gains[1]:.3f} (L* untouched, ramp {r}f)")
    return out, note


def chroma_stabilize_take(imgs, *, ref_start=0, ref_frames=192, window=192,
                          strength=0.85, max_shift=ANCHOR_MAX_SHIFT,
                          ramp=ANCHOR_RAMP, in_place=True):
    """Streamed per-window Lab chroma stabilization for long `sand_tie` takes
    (works safely over disk-backed mmap views without allocating a full-film Lab copy).
    """
    if imgs is None or int(imgs.shape[0]) <= int(ref_frames):
        return imgs, ""
    n = int(imgs.shape[0])
    r0 = max(0, min(int(ref_start), n - 1))
    r1 = min(n, max(r0 + 8, int(ref_frames)))
    ref = chroma_stats(imgs[r0:r1], sample=min(32, r1 - r0))
    if ref is None:
        return imgs, ""
    win = max(48, int(window))
    applied = 0
    for s in range(r1, n, win):
        e = min(n, s + win)
        _, w_note = chroma_pull(
            imgs[s:e], ref, strength=strength, max_shift=max_shift,
            ramp=(ramp if s == r1 else 0), in_place=in_place,
        )
        if w_note:
            applied += 1
    if not applied:
        return imgs, ""
    return imgs, f"chroma stabilized {applied} tail window(s) toward opening {r1 - r0}f (L* preserved)"


def seam_health_report(frames, seam_marks, radius=2):
    """Streamed CIE Lab + MAD seam continuity health check across `seam_marks`.

    Reads only tiny `[m-radius:m+radius]` slices around each seam index so RAM
    stays flat even over disk-backed mmap films. -> dict or None.
    """
    if frames is None or not seam_marks:
        return None
    n = int(frames.shape[0])
    r = max(2, int(radius))
    entries = []
    for raw_m in seam_marks:
        m = int(raw_m)
        if m < r or m + r > n:
            continue
        sl = frames[m - r:m + r].float()
        # Downsample spatially if large so Lab conversion takes <2ms per seam
        h, w = int(sl.shape[1]), int(sl.shape[2])
        if max(h, w) > 256:
            scale = 256.0 / float(max(h, w))
            nh, nw = max(32, int(round(h * scale))), max(32, int(round(w * scale)))
            sl = torch.nn.functional.interpolate(
                sl.movedim(-1, 1), size=(nh, nw), mode="bilinear", align_corners=False
            ).movedim(1, -1)
        lab = _srgb_to_lab(sl.clamp(0.0, 1.0))
        means = lab.mean(dim=(1, 2))  # [2*r, 3]
        dl = float((means[r, 0] - means[r - 1, 0]).abs())
        dc = float(((means[r, 1] - means[r - 1, 1]).pow(2) + (means[r, 2] - means[r - 1, 2]).pow(2)).sqrt())
        seam_mad = float((sl[r] - sl[r - 1]).abs().mean())
        base_mad = max(
            1e-4,
            0.5 * (
                float((sl[r - 1] - sl[r - 2]).abs().mean())
                + float((sl[r + 1] - sl[r]).abs().mean())
            ),
        )
        mad_ratio = seam_mad / base_mad
        entries.append({
            "frame": m,
            "luma_delta": round(dl, 2),
            "chroma_delta": round(dc, 2),
            "mad_ratio": round(mad_ratio, 2),
        })
    if not entries:
        return None
    worst = max(entries, key=lambda e: (e["mad_ratio"], e["luma_delta"] + e["chroma_delta"]))
    max_dl = max(e["luma_delta"] for e in entries)
    max_dc = max(e["chroma_delta"] for e in entries)
    max_mr = max(e["mad_ratio"] for e in entries)
    if max_dl >= 6.0 or max_dc >= 5.0 or max_mr >= 2.2:
        status = "seam_jump"
    elif max_dl >= 3.0 or max_dc >= 2.5 or max_mr >= 1.55:
        status = "noticeable"
    else:
        status = "clean"
    note = (
        f"{status} (max dL* {max_dl:.1f}, dC* {max_dc:.1f}, MAD {max_mr:.2f}x "
        f"across {len(entries)} seam(s); peak f{worst['frame']})"
    )
    return {
        "seams": entries,
        "max_luma_delta": round(max_dl, 2),
        "max_chroma_delta": round(max_dc, 2),
        "max_mad_ratio": round(max_mr, 2),
        "worst_frame": int(worst["frame"]),
        "status": status,
        "note": note,
    }


# --- drift meter (11-22) -----------------------------------------------------
# One set of numbers for every chain A/B: each hop against the FIRST hop of its
# scene (hop 1, a restart, or tone=rebase), so an intended new look is never
# counted as drift. Colour and light in CIE Lab on a small copy; texture as the
# tools/texture_probe.py mid band (Gaussian 1.0 - 2.5 px) on a native-resolution
# centre crop -- downscaling first would erase the very band that ratchets --
# divided by the crop's mean luma, so an exposure change is not read as texture.
# Reads a handful of frames per hop, so a disk-backed master stays cheap.
DRIFT_FRAMES_PER_HOP = 5
DRIFT_TEX_CROP = 384
DRIFT_SIGMAS = (1.0, 2.5)


def _drift_blur(g, sigma):
    import torch.nn.functional as F  # noqa: PLC0415
    r = max(1, int(round(3.0 * sigma)))
    x = torch.arange(-r, r + 1, dtype=torch.float32)
    k = torch.exp(-(x * x) / (2.0 * sigma * sigma))
    k = k / k.sum()
    y = g.unsqueeze(1)
    y = F.conv2d(F.pad(y, (r, r, 0, 0), mode="reflect"), k.view(1, 1, 1, -1))
    y = F.conv2d(F.pad(y, (0, 0, r, r), mode="reflect"), k.view(1, 1, -1, 1))
    return y.squeeze(1)


def _drift_hop_stats(frames, a, b):
    """(L*, C*, mid-band texture / luma) of frames [a, b), from a few frames in its middle 80 %."""
    span = b - a
    if span < 1:
        return None
    lo = a + int(span * 0.1)
    hi = max(lo + 1, a + int(span * 0.9))
    n = min(DRIFT_FRAMES_PER_HOP, hi - lo)
    idx = sorted({lo + int(round(j * (hi - lo - 1) / max(1, n - 1))) for j in range(n)})
    sl = torch.stack([frames[i] for i in idx]).float().clamp(0.0, 1.0)   # [k,H,W,3]
    h, w = int(sl.shape[1]), int(sl.shape[2])
    small = sl
    if max(h, w) > 256:
        sc = 256.0 / float(max(h, w))
        small = torch.nn.functional.interpolate(
            sl.movedim(-1, 1), size=(max(16, int(round(h * sc))), max(16, int(round(w * sc)))),
            mode="bilinear", align_corners=False).movedim(1, -1)
    lab = _srgb_to_lab(small)
    big_l = float(lab[..., 0].mean())
    big_c = float((lab[..., 1].pow(2) + lab[..., 2].pow(2)).sqrt().mean())
    c = min(DRIFT_TEX_CROP, h, w)
    y0, x0 = (h - c) // 2, (w - c) // 2
    crop = sl[:, y0:y0 + c, x0:x0 + c]
    g = (crop * torch.tensor([0.2126, 0.7152, 0.0722])).sum(dim=-1)
    tex = None
    if c >= 4 * int(round(3.0 * DRIFT_SIGMAS[1])):
        mid = (_drift_blur(g, DRIFT_SIGMAS[0]) - _drift_blur(g, DRIFT_SIGMAS[1])).abs().mean()
        tex = float(mid) / max(1e-4, float(g.mean()))
    return big_l, big_c, tex


def seam_ramp(frames, seam, keep_n, ramp=SEAM_RAMP, max_step=SEAM_MAX_STEP,
              min_step=SEAM_MIN_STEP):
    """Remove the colour step at a continuation join, in place, on the incoming side.

    `frames` is the master [N, H, W, 3] in 0..1; `seam` the index of the incoming
    hop's first kept frame; `keep_n` how many frames that hop contributes. The Lab
    mean step between frames `seam - 1` and `seam` is subtracted from the incoming
    frames with a smoothstep weight that is 1 at the cut and 0 after `ramp` frames.
    Frames before `seam` are never written. Returns a note, or "" when skipped
    (step too small, or any channel over `max_step`: a real change at the cut).
    """
    seam, keep_n = int(seam), int(keep_n)
    if frames is None or seam < 1 or keep_n < 2 or seam >= int(frames.shape[0]):
        return ""
    a = _srgb_to_lab(frames[seam - 1].float()).reshape(-1, 3).mean(0)
    b = _srgb_to_lab(frames[seam].float()).reshape(-1, 3).mean(0)
    step = b - a
    big = float(step.abs().max())
    if big < float(min_step):
        return ""
    if big > float(max_step):
        return ("skipped: step L%+.2f a%+.2f b%+.2f is over %.1f, a change in the shot"
                % (float(step[0]), float(step[1]), float(step[2]), float(max_step)))
    r = max(1, min(int(ramp), keep_n, int(frames.shape[0]) - seam))
    for k in range(r):
        t = k / float(r)
        w = 1.0 - (3.0 * t * t - 2.0 * t * t * t)
        f = frames[seam + k]
        lab = _srgb_to_lab(f.float()) - step.to(f.device) * w
        frames[seam + k] = _lab_to_srgb(lab).to(frames.dtype)
    return ("removed L%+.2f a%+.2f b%+.2f at the cut, faded over %d frames"
            % (float(step[0]), float(step[1]), float(step[2]), r))


def drift_report(frames, hop_starts, scene_first):
    """Per-hop drift against the first hop of each scene.

    `hop_starts`: master frame index where each hop begins (hop 1 = 0).
    `scene_first`: one bool per hop, True where a scene starts. -> dict or None."""
    if frames is None or not hop_starts:
        return None
    n = int(frames.shape[0])
    starts = [int(s) for s in hop_starts]
    flags = list(scene_first or [])
    flags = (flags + [False] * len(starts))[:len(starts)]
    flags[0] = True
    rows, ref = [], None
    for k, a in enumerate(starts):
        b = starts[k + 1] if k + 1 < len(starts) else n
        st = _drift_hop_stats(frames, a, min(b, n))
        if st is None:
            continue
        if flags[k] or ref is None:
            ref = st
            rows.append({"hop": k + 1, "ref": True})
            continue
        L, C, T = st
        rL, rC, rT = ref
        rows.append({
            "hop": k + 1, "ref": False,
            "dL": round(L - rL, 2),
            "chroma_pct": round(100.0 * (C - rC) / max(1e-3, rC), 1),
            "texture_pct": (round(100.0 * (T - rT) / max(1e-6, rT), 1)
                            if T is not None and rT is not None else None),
        })
    meas = [r for r in rows if not r["ref"]]
    if not meas:
        return None
    w_c = max(meas, key=lambda r: abs(r["chroma_pct"]))
    w_t = max(meas, key=lambda r: abs(r["texture_pct"] or 0.0))
    w_l = max(meas, key=lambda r: abs(r["dL"]))

    def _cell(r):
        if r["ref"]:
            return f"h{r['hop']} ref"
        t = "" if r["texture_pct"] is None else f" T{r['texture_pct']:+.0f}%"
        return f"h{r['hop']} C{r['chroma_pct']:+.0f}%{t} L{r['dL']:+.1f}"

    note = (f"worst chroma h{w_c['hop']} {w_c['chroma_pct']:+.1f}%, "
            + (f"texture h{w_t['hop']} {w_t['texture_pct']:+.1f}%, "
               if w_t["texture_pct"] is not None else "")
            + f"L* h{w_l['hop']} {w_l['dL']:+.1f} (each hop vs its scene's first hop)")
    return {"hops": rows, "note": note, "table": " | ".join(_cell(r) for r in rows),
            "worst_chroma_pct": w_c["chroma_pct"],
            "worst_texture_pct": w_t["texture_pct"], "worst_dL": w_l["dL"]}


def compensate(source, target, mode, overlap=DEFAULT_OVERLAP, lut_bins=64):
    """Correct `target`'s tone to match `source`. -> (images, note).

    `source` is the previous segment (or just its tail); `target` is the whole
    generated segment. Both float [N,H,W,3] in 0..1. Returns the corrected
    target and a short human-readable note for the log, or (target, "") when
    there is nothing to do.

    `mode="off"` returns `target` untouched, so a caller can pass the widget
    value straight through without branching on it. Anything unrecognised is
    treated the same way rather than raising: a bad mode should not lose a
    render that has already been sampled.
    """
    if mode is None or str(mode) == "off" or str(mode) not in MODES:
        return target, ""
    if source is None or target is None:
        return target, ""

    src = source.float()
    tgt = target.float()
    n = min(int(overlap), int(src.shape[0]), int(tgt.shape[0]))
    if n <= 0:
        return target, ""
    fit_src = src[-n:]
    fit_tgt = tgt[:n]

    mode = str(mode)
    if mode == "anchor":
        # The seam half of `anchor` IS frame_shift. The chain-wide half lives in
        # `anchor_pull`, which the caller stages separately because it needs
        # hop 1's statistics -- state this function has never carried.
        mode = "frame_shift"
    if mode == "frame_shift":
        # Per-frame per-channel drift (mean target - mean source), applied
        # per-frame on the overlap and as the last overlap frame's value on the
        # continuation -- which is what makes the seam itself exact.
        drift = fit_tgt.mean(dim=(1, 2), keepdim=True) - fit_src.mean(dim=(1, 2), keepdim=True)
        out = tgt.clone()
        out[:n] = out[:n] - drift
        out[n:] = out[n:] - drift[-1]
        d = drift[-1].reshape(-1)
        note = ("frame_shift " + " ".join(f"{c}{v:+.4f}" for c, v in zip("rgb", d.tolist())))
    elif mode == "chroma":
        ref = chroma_stats(fit_src, sample=0)
        out, note = chroma_pull(tgt, ref, strength=1.0, max_shift=0.10, ramp=0)
        return out.to(target.dtype), (note or "chroma (already matched)")
    elif mode == "gain_bias":
        gain, bias = _fit_affine(fit_src, fit_tgt)
        out = gain * tgt + bias
        g = gain.reshape(-1).tolist()
        b = bias.reshape(-1).tolist()
        note = ("gain_bias " + " ".join(f"{c}x{gv:.4f}{bv:+.4f}"
                                        for c, gv, bv in zip("rgb", g, b)))
    else:  # lut
        out = torch.empty_like(tgt)
        for c in range(tgt.shape[-1]):
            xs, ys = _lut_control(fit_src[..., c].reshape(-1),
                                  fit_tgt[..., c].reshape(-1), int(lut_bins))
            out[..., c] = _apply_lut(tgt[..., c], xs, ys)
        before = float(tgt.mean())
        after = float(out.mean())
        note = f"lut mean {before:.4f} -> {after:.4f} ({int(lut_bins)} bins)"

    out = out.clamp_(0.0, 1.0).to(target.dtype)
    return out, note


class _HTCToneCompensateImpl:
    """Undo the denoiser's tone bias on a generated H3 segment.

    Wire it between two hand-chained H3 generations: `source` is the previous
    segment, `target` the one to correct.

    Note this cannot do the same job downstream of `HandTieClips`. That node joins
    its hops internally and drops each hop's first `overlap` frames at the seam,
    so the regenerated copies this estimator needs no longer exist by the time
    images leave it. Use the chain node's own `tone_compensate` widget for that;
    this node is for hand-built chains, and for A/B-ing the correction.
    """


    def run(self, source, target, mode, overlap, lut_bins):
        out, note = compensate(source, target, mode, overlap, lut_bins)
        if note:
            print(f"[{TAG}] {note}", flush=True)
        return (out,)


class HTCToneCompensate(io.ComfyNode, _HTCToneCompensateImpl):
    """V3 schema for HTCToneCompensate; the implementation lives in _HTCToneCompensateImpl.

    Also inherits _HTCToneCompensateImpl so existing callers of the V1 API (HTCToneCompensate().run(...),
    HTCToneCompensate.<helper>) keep working; core sees only the V3 hooks below."""

    @classmethod
    def define_schema(cls):
        return io.Schema(
            node_id='HTCToneCompensate',
            display_name='H3 Tone Compensate',
            category="Hand Tie Clips",
            description="Matches the colour and brightness of one clip to an earlier one, for chains you build "
                "by hand. The H3 Ref2VA Chain node does this itself (tone_compensate), so you only need this "
                "node outside it.",
            inputs=[
                io.Image.Input('source', tooltip="The earlier clip."),
                io.Image.Input('target', tooltip="The clip to correct."),
                io.Combo.Input(
                    'mode',
                    options=MODES,
                    default="frame_shift",
                    tooltip="How to correct tone drift: frame_shift smooths brightness/RGB per frame; "
                                "chroma locks Lab color balance/saturation while leaving brightness untouched; "
                                "gain_bias & lut match contrast curve; anchor locks chain-wide.",
                ),
                io.Int.Input(
                    'overlap',
                    default=DEFAULT_OVERLAP,
                    min=1,
                    max=4096,
                    tooltip="Frames the two clips share at the join. 22 matches the chain's default.",
                ),
                io.Int.Input(
                    'lut_bins',
                    default=64,
                    min=16,
                    max=512,
                    tooltip="Detail of the tone curve in lut mode.",
                ),
            ],
            outputs=[
                io.Image.Output(display_name='images'),
            ],
        )

    @classmethod
    def execute(cls, **kwargs):
        result = _HTCToneCompensateImpl().run(**kwargs)
        if isinstance(result, dict):
            return io.NodeOutput.from_dict(result)
        return io.NodeOutput(*result) if result is not None else io.NodeOutput()


# -- pre-rename ids ----------------------------------------------------------
# A plain alias in NODE_CLASS_MAPPINGS keeps old workflows loading, but it also
# lists the node a second time in search: ComfyUI falls back to the mapping key
# when NODE_DISPLAY_NAME_MAPPINGS has no entry. Subclassing and setting
# DEPRECATED gets both -- server.py publishes `deprecated: True`, and the
# frontend's `Comfy.Node.ShowDeprecated` (off by default) hides it from search
# while leaving it fully functional in workflows that name it.


class _LegacyH3ToneCompensate(HTCToneCompensate):
    """Old node id 'H3ToneCompensate': same node as HTCToneCompensate, kept so old workflows load."""

    @classmethod
    def define_schema(cls):
        schema = super().define_schema()
        schema.node_id = 'H3ToneCompensate'
        schema.display_name = 'H3ToneCompensate'
        schema.is_deprecated = True
        return schema


NODE_CLASS_MAPPINGS = {
    "HTCToneCompensate": HTCToneCompensate,
    "H3ToneCompensate": _LegacyH3ToneCompensate,
}
NODE_DISPLAY_NAME_MAPPINGS = {"HTCToneCompensate": "H3 Tone Compensate"}
