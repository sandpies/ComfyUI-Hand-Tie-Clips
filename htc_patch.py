"""HTC Patch node: redraw one stretch / one area / only the sound of a finished H3 clip.

A window of the clip around the stretch goes back to latents (or is read from the hop
cache), everything outside the patch is held clean (noise_mask 0) so H3 sees it on both
sides, and only the patch is drawn. The result is pasted into the original frames and
samples: past a short blend zone the clip is the input, bit for bit.

Token facts used here: a 17-frame block is 5 video latents of 1, 4, 4, 4, 4 frames; a clip
is 17k+5 frames = 5k+2 latents; the model masks whole 32 px patches; sound is 40 latents
per second, masked on its own.
"""
import os
import re
import time

import torch
import torch.nn.functional as F

from comfy_api.latest import io

TAG = "HTCPatch"
FPS = 24
GRID = 17
CELL = 16            # px per video latent cell
PATCH = 32           # px per model token (2x2 cells): the finest area the mask can hold
AUDIO_HZ = 40
MIN_WINDOW = 124     # H3's trained length starts about here
MAX_WINDOW = 362
CONTEXT = 48         # frames of held clip wanted on each side
MIN_CONTEXT = 17
MAX_PATCH = MAX_WINDOW - 2 * MIN_CONTEXT - (GRID - 1)   # 312 f: context kept on any grid offset
FADE_FRAMES = 4      # blend zone outside the patch, in time ...
FADE_PX = 8          # ... in space (reaches 2x this) ...
FADE_AUDIO_S = 0.04  # ... and in the sound
MODES = ("picture", "sound", "picture + sound")


def _log(msg):
    print(f"[{TAG}] {msg}", flush=True)


# -- geometry ---------------------------------------------------------------------------

def align(n):
    """Next 17k+5 frame count."""
    n = max(5, int(n))
    return n + (5 - n) % GRID


def latent_len(frames):
    return (int(frames) - 5) // GRID * 5 + 2


def latent_span(t):
    """(first frame, end frame) of video latent `t`."""
    block, r = divmod(int(t), 5)
    first = block * GRID + (0 if r == 0 else 1 + 4 * (r - 1))
    return first, first + (1 if r == 0 else 4)


def frame_range(n, start_s, end_s):
    """[a, b) in frames; end 0 = the end of the clip."""
    a = int(round(float(start_s) * FPS))
    b = int(n) if float(end_s) <= 0 else int(round(float(end_s) * FPS))
    b = min(b, int(n))
    if a >= n:
        raise ValueError(f"{TAG}: start_s {float(start_s):g} is past the end of the clip "
                         f"({n / FPS:.2f} s)")
    if b <= a:
        raise ValueError(f"{TAG}: end_s must be later than start_s (or 0 for the clip's end)")
    return a, b


def plan_window(n, a, b):
    """(f0, length): the 17k+5 window H3 is shown, starting on a 17-frame block."""
    r = b - a
    if r > MAX_PATCH:
        raise ValueError(f"{TAG}: the patch is {r / FPS:.1f} s; the longest one pass can do is "
                         f"{MAX_PATCH / FPS:.1f} s. Split it.")
    length = min(MAX_WINDOW, align(max(MIN_WINDOW, r + 2 * CONTEXT)))
    if n <= length:
        return 0, align(n)
    f0 = int(round((a + b - length) / 2 / GRID)) * GRID
    f0 = max(0, min(f0, (n - length) // GRID * GRID))
    # the clip's last frames can sit off the block grid: never stop the window short of them
    while f0 + length < min(n, b + MIN_CONTEXT):
        f0 += GRID
    return f0, length


def area_cells(mask, box, h, w, n, f0, length, a, b):
    """[length, h/16, w/16] bool, whole 32 px patches: where the picture may be redrawn.
    `mask` (MASK, 1 frame / the clip's / the stretch's) wins over `box` (x, y, w, h in %)."""
    ph, pw = h // PATCH, w // PATCH
    if mask is not None:
        m = mask if mask.ndim == 3 else mask.reshape(-1, mask.shape[-2], mask.shape[-1])
        m = m.float().cpu()
        k = int(m.shape[0])
        if k == 1:
            idx = torch.zeros(length, dtype=torch.long)
        elif k == n:
            idx = (torch.arange(length) + f0).clamp(max=n - 1)
        elif k == b - a:
            idx = (torch.arange(length) + f0 - a).clamp(0, k - 1)
        else:
            raise ValueError(f"{TAG}: the mask has {k} frames; it needs 1, the clip's {n} or the "
                             f"patched stretch's {b - a}")
        used, inv = torch.unique(idx, return_inverse=True)
        g = F.adaptive_max_pool2d(m[used][:, None], (ph, pw))[:, 0] > 0.5
        g = g[inv]
    else:
        x, y, bw, bh = (float(v) / 100.0 for v in box)
        x0, x1 = max(0.0, x) * w, min(1.0, x + bw) * w
        y0, y1 = max(0.0, y) * h, min(1.0, y + bh) * h
        g = torch.zeros((ph, pw), dtype=torch.bool)
        if x1 > x0 and y1 > y0:
            g[int(y0 // PATCH):int(-(-y1 // PATCH)), int(x0 // PATCH):int(-(-x1 // PATCH))] = True
        g = g[None].expand(length, ph, pw)
    if not bool(g[a - f0:b - f0].any()):
        raise ValueError(f"{TAG}: the area to patch is empty")
    return g.repeat_interleave(2, 1).repeat_interleave(2, 2)


def video_mask(cells, a, b):
    """[T, hc, wc] float, 1 = redraw. A latent is redrawn when any of its frames is in
    [a, b) (window frames), over the union of the area those frames cover."""
    t_n = latent_len(cells.shape[0])
    out = torch.zeros((t_n,) + tuple(cells.shape[1:]), dtype=torch.float32)
    for t in range(t_n):
        s, e = latent_span(t)
        s, e = max(s, a), min(e, b)
        if e > s:
            out[t] = cells[s:e].any(0).float()
    return out


def audio_steps(length, t0, a_s, b_s):
    """[lo, hi) audio latents touching a_s..b_s seconds; the window starts at t0 seconds."""
    total = round(length / FPS * AUDIO_HZ)
    lo = int((a_s - t0) * AUDIO_HZ + 1e-6)
    hi = int(-(-((b_s - t0) * AUDIO_HZ - 1e-6) // 1))
    return max(0, lo), min(total, hi)


def space_weight(cells2d, h, w):
    """[h, w] paste weight: 1 on the area, falling to 0 within 2 x FADE_PX outside it."""
    m = cells2d.float().repeat_interleave(CELL, 0).repeat_interleave(CELL, 1)[None, None]
    if bool((m > 0).all()):
        return torch.ones((h, w))
    k, r = 2 * FADE_PX + 1, FADE_PX
    d = F.max_pool2d(m, k, stride=1, padding=r)
    d = F.avg_pool2d(F.pad(d, (r, r, r, r), mode="replicate"), k, stride=1)
    return torch.maximum(m, d)[0, 0, :h, :w].clamp(0, 1)


def paste_picture(images, red, vmask, f0):
    """A copy of `images` with the redrawn latents' frames pasted in. Frames more than
    FADE_FRAMES from a redrawn one, and pixels outside the blend zone, stay the input."""
    out = images.clone()
    n, h, w = int(images.shape[0]), int(images.shape[1]), int(images.shape[2])
    hit = [t for t in range(vmask.shape[0]) if bool(vmask[t].any())]
    jobs = {}
    for t in hit:
        s, e = latent_span(t)
        for i in range(s, e):
            jobs[i] = [(t, 1.0)]
    solid = set(jobs)
    for t in hit:
        s, e = latent_span(t)
        for d in range(1, FADE_FRAMES + 1):
            g = 1.0 - d / (FADE_FRAMES + 1.0)
            for i in (s - d, e - 1 + d):
                if i not in solid:
                    jobs.setdefault(i, []).append((t, g))
    weights = {t: space_weight(vmask[t] > 0, h, w) for t in hit}
    for i, parts in jobs.items():
        if not (0 <= i < red.shape[0] and 0 <= i + f0 < n):
            continue
        sw = torch.stack([weights[t] * g for t, g in parts]).amax(0)[..., None].to(out.dtype)
        dst = out[i + f0]
        src = red[i, :h, :w, :3].to(device=dst.device, dtype=dst.dtype)
        sw = sw.to(dst.device)
        dst[..., :3] = torch.where(sw > 0, dst[..., :3] * (1 - sw) + src * sw, dst[..., :3])
    return out


def paste_sound(wav, sr, red, t0, lo, hi):
    """`wav` [C, S] with `red` [C, s] (same rate, starting at t0 s) pasted over audio
    latents lo..hi and a FADE_AUDIO_S crossfade outside them."""
    out = wav.clone()
    base = int(round(t0 * sr))
    s0, s1 = int(round(lo / AUDIO_HZ * sr)), int(round(hi / AUDIO_HZ * sr))
    s1 = min(s1, int(red.shape[-1]))
    f = max(1, int(round(FADE_AUDIO_S * sr)))
    pos = torch.arange(int(red.shape[-1]), dtype=torch.float32)
    g = torch.minimum((pos - (s0 - f)) / f, ((s1 - 1 + f) - pos) / f).clamp(0, 1)
    x0, x1 = max(0, -base, s0 - f), min(int(red.shape[-1]), out.shape[-1] - base, s1 + f)
    if x1 > x0:
        d = out[:, base + x0:base + x1]
        gg = g[x0:x1].to(d.dtype)
        out[:, base + x0:base + x1] = torch.where(
            gg > 0, d * (1 - gg) + red[:, x0:x1].to(d.dtype) * gg, d)
    return out


# -- hop cache --------------------------------------------------------------------------

def find_cached_hop(hop, roots=None):
    """(store, key, meta) of the newest cached render of chain hop `hop`, or None.
    meta["age_s"] is how long ago it was rendered."""
    from . import store as _store  # noqa: PLC0415
    if roots is None:
        roots = [_store.cache_root(loc) for loc in _store.CACHE_LOCATIONS]
    best = None
    for root in roots:
        if not os.path.isdir(root):
            continue
        hs = _store.HopStore(root)
        for key, _size, mtime in hs.entries():
            meta = hs.meta(key) or {}
            if meta.get("hop") != int(hop) or not hs.has(key):
                continue
            if best is None or mtime > best[0]:
                best = (mtime, hs, key, {**meta, "age_s": max(0.0, time.time() - mtime)})
    return best[1:] if best else None


# -- the one-line prompt ----------------------------------------------------------------

def saved_graph(video):
    """The API workflow saved in a loaded video file (JSON text), or None."""
    import av  # noqa: PLC0415
    try:
        with av.open(video.get_stream_source()) as c:
            return c.metadata.get("prompt")
    except Exception as e:  # noqa: BLE001 -- no file behind it / not readable = no workflow
        _log(f"no saved workflow could be read from the video: {e!r}")
        return None


def ref_pictures(ref_plan):
    """({"ref_image_N": IMAGE}, names) of the clip's reference pictures, in <Picture N> order,
    loaded from input/h3_refs like the chain does."""
    from . import media as _media, refs as _refs  # noqa: PLC0415
    rows = [r for r in (_refs.parse_ref_plan(ref_plan, check_load=False).get("refs") or [])
            if r["file"] and (r["shots"] is None or 1 in r["shots"])]
    pics, names = {}, []
    for r in sorted(rows, key=lambda r: r["slot"]):
        if r.get("source") != "image":
            raise ValueError(f"{TAG}: the clip's reference @{r['tag']} is a {r.get('source')}, and "
                             "the one-line prompt only loads pictures so far. Leave `change` empty "
                             "and wire `positive` instead.")
        im = _media.load_image(r["file"], cap_mp=r.get("mp") or 0.0)
        if im is None:
            raise ValueError(f"{TAG}: the clip's reference picture {r['file']} is not in "
                             "ComfyUI/input/h3_refs any more. Put it back, or leave `change` empty "
                             "and wire `positive` instead.")
        pics[f"ref_image_{len(pics)}"] = im[:1]
        names.append(r["file"])
    return pics, names


def one_line_positive(clip, vae, audio_vae, video, change, clip_prompt, n, h, w, start_s, end_s):
    """-> (conditioning, report text): the clip's own prompt and pictures, one line changed."""
    from . import patch_prompt as _pp  # noqa: PLC0415
    from .h3_ref_chain import MiniMaxH3ReferenceToVideo, _core_call, _result  # noqa: PLC0415
    if clip is None:
        raise ValueError(f"{TAG}: `change` needs `clip` wired (the H3 text encoder)")
    graph = saved_graph(video) if video is not None else None
    if str(clip_prompt or "").strip():
        src = {"prompt": clip_prompt, "ref_plan": "", "ref_image_size": None}
        try:
            src = {**_pp.from_graph(graph), "prompt": clip_prompt}
        except ValueError as e:
            _log(f"clip_prompt is used without the video's references: {e}")
    elif video is None:
        raise ValueError(f"{TAG}: `change` needs the clip's own prompt: wire `video` (Load Video), "
                         "or paste it into clip_prompt")
    else:
        src = _pp.from_graph(graph)
    a, b = frame_range(n, start_s, end_s)
    f0, length = plan_window(n, a, b)
    text, notes = _pp.build(src["prompt"], change, start_s=a / FPS, end_s=b / FPS,
                            window_s=(f0 / FPS, (f0 + length) / FPS), clip_s=n / FPS,
                            to_end=b == n)
    pics, names = ref_pictures(src["ref_plan"]) if src["ref_plan"] else ({}, [])
    asked = {int(x) for x in re.findall(r"<Picture (\d+)>", text)}
    if asked and max(asked) > len(pics):
        raise ValueError(f"{TAG}: the prompt names <Picture {max(asked)}> but {len(pics)} reference "
                         "picture(s) came with the clip. Wire `video`, or use `positive` instead.")
    if re.search(r"<(?:Audio|Video) \d+>", text):
        notes.append("the prompt names a reference voice or video; only pictures are loaded here")
    size = src["ref_image_size"] if src["ref_image_size"] in ("match", "max") else "match"
    _log(f"one-line prompt: {len(text)} characters, pictures {names or 'none'}")
    for x in notes:
        _log(f"note: {x}")
    pos = _result(_core_call(
        MiniMaxH3ReferenceToVideo, "the patch prompt", clip=clip, vae=vae, audio_vae=audio_vae,
        prompt=text, width=-(-w // PATCH) * PATCH, height=-(-h // PATCH) * PATCH, length=length,
        ref_image_size=size, ref_images=pics or None))[0]
    return pos, "\n".join([f"one-line prompt; pictures: {', '.join(names) or 'none'}"]
                          + [f"note: {x}" for x in notes] + ["", text])


# -- the patch --------------------------------------------------------------------------

def _stereo(wav):
    w = wav.detach().float().cpu()
    while w.ndim > 2:
        w = w[0]
    return w


def _resample(wav, a, b):
    if int(a) == int(b):
        return wav
    import comfy.audio  # noqa: PLC0415
    return comfy.audio.resample(wav[None], int(a), int(b))[0]


def _encode_picture(vae, images, f0, length, h32, w32):
    n = int(images.shape[0])
    idx = (torch.arange(length) + f0).clamp(max=n - 1)
    x = images[idx, :, :, :3].movedim(-1, 1).float()
    pad = (0, w32 - x.shape[-1], 0, h32 - x.shape[-2])
    if any(pad):
        x = F.pad(x, pad, mode="replicate")
    return vae.encode(x.movedim(1, -1))


def _encode_sound(audio_vae, wav, sr, f0, length, steps):
    vsr = int(getattr(audio_vae, "audio_sample_rate", 32000))
    s0 = int(round(f0 / FPS * sr))
    w = wav[:, s0:s0 + int(round(length / FPS * sr))]
    w = w.repeat(2, 1) if w.shape[0] == 1 else w[:2]
    if w.shape[-1]:
        w = _resample(w, sr, vsr)
    need = steps * (vsr // AUDIO_HZ)
    w = F.pad(w, (0, max(0, need - w.shape[-1])))[:, :need]
    return audio_vae.encode(w[None].movedim(1, -1))[..., :steps]


def patch_clip(images, audio, vae, audio_vae, sample_fn, *, start_s, end_s, mode="picture",
               box=(0, 0, 100, 100), mask=None, latents=None):
    """-> (images, audio, latent, report). `latents` = (video, sound) sampler latents of
    exactly this clip (skips the encode). `sample_fn(latent dict)` -> sampled latent dict."""
    if mode not in MODES:
        raise ValueError(f"{TAG}: unknown mode {mode!r}")
    t_start = time.time()
    do_pic, do_snd = mode != "sound", mode != "picture"
    n, h, w = (int(v) for v in images.shape[:3])
    a, b = frame_range(n, start_s, end_s)
    f0, length = plan_window(n, a, b)
    # a patch that runs to the clip's end also owns the padding behind it
    wa, wb = a - f0, (length if b == n else b - f0)
    t_n, steps = latent_len(length), round(length / FPS * AUDIO_HZ)
    h32, w32 = -(-h // PATCH) * PATCH, -(-w // PATCH) * PATCH

    if latents is not None:
        v_all, a_all = latents
        if (tuple(v_all.shape[-2:]) != (h // CELL, w // CELL) or (h, w) != (h32, w32)
                or n != align(n) or v_all.shape[2] != latent_len(n)
                or a_all.shape[-1] != round(n / FPS * AUDIO_HZ)):
            _log("the cached latent does not line up with the cached frames; encoding instead")
            latents = None
    if latents is not None:
        l0, a0 = f0 // GRID * 5, int(round(f0 / FPS * AUDIO_HZ))
        a0 = min(a0, int(a_all.shape[-1]) - steps)
        v0 = v_all[:, :, l0:l0 + t_n].clone().float()
        s0 = a_all[..., a0:a0 + steps].clone().float()
        t0 = a0 / AUDIO_HZ
    else:
        t0 = f0 / FPS
        v0 = _encode_picture(vae, images, f0, length, h32, w32).float().cpu()
        if int(v0.shape[2]) != t_n:
            raise RuntimeError(f"{TAG}: {length} frames encoded to {int(v0.shape[2])} latents, "
                               f"expected {t_n}. Is `vae` the MiniMax H3 video VAE?")
        s0 = None

    sr = int(audio["sample_rate"]) if audio is not None else 32000
    wav = (_stereo(audio["waveform"]) if audio is not None
           else torch.zeros(2, int(round(n / FPS * sr))))
    if audio is not None and latents is None and n >= FPS:
        rate = n / max(1e-6, wav.shape[-1] / sr)      # a frame-doubled save: 48 fps
        if rate > FPS * 1.4:
            raise ValueError(f"{TAG}: {n} frames for {wav.shape[-1] / sr:.2f} s of sound is about "
                             f"{rate:.0f} fps, and H3 works at {FPS}. Wire `video` instead: it keeps the "
                             "real frames of a frame_gen save.")
    if s0 is None:
        s0 = _encode_sound(audio_vae, wav, sr, f0, length, steps).float().cpu()

    if do_pic:
        cells = area_cells(mask, box, h32, w32, n, f0, length, a, b)
        vm = video_mask(cells, wa, wb)
    else:
        vm = torch.zeros((t_n, h32 // CELL, w32 // CELL))
    lo, hi = audio_steps(length, t0, a / FPS, (f0 + wb) / FPS)
    am = torch.zeros(steps)
    if do_snd:
        am[lo:hi] = 1.0

    import comfy.nested_tensor as nt  # noqa: PLC0415
    lat = {"samples": nt.NestedTensor((v0, s0)),
           "noise_mask": nt.NestedTensor((vm[None, None].clone(),
                                          am.expand(1, 1, s0.shape[2], steps).clone()))}
    _log(f"{mode}: {a / FPS:.2f}-{b / FPS:.2f} s, shown to H3 inside {f0 / FPS:.2f}-"
         f"{min(n, f0 + length) / FPS:.2f} s ({length} frames); redrawing "
         f"{float(vm.mean()):.0%} of the picture tokens, {float(am.mean()):.0%} of the sound; "
         f"rest held")
    got = [x.float().cpu() for x in list(sample_fn(lat)["samples"].unbind())[:2]]
    # Held tokens are put back exactly, whatever the sampler's own blend rounded them to.
    v1 = torch.where(vm[None, None] > 0, got[0], v0)
    s1 = torch.where(am > 0, got[1], s0)

    out_img, out_audio = images, audio
    if do_pic:
        with torch.no_grad():
            red = vae.decode(v1)
        red = red.reshape(-1, red.shape[-3], red.shape[-2], red.shape[-1]).float().cpu()
        if int(red.shape[0]) != length:
            raise RuntimeError(f"{TAG}: decoded {int(red.shape[0])} frames, expected {length}")
        out_img = paste_picture(images, red, vm, f0)
        del red
    gain = 1.0
    if do_snd:
        # audio_vae.decode, not core's vae_decode_audio: that one turns the whole window
        # down when it is loud, and the patch would sit at another level than its clip.
        with torch.no_grad():
            snd = audio_vae.decode(s1).movedim(-1, 1).float().cpu()[0]
        vsr = int(getattr(audio_vae, "audio_sample_rate_output",
                          getattr(audio_vae, "audio_sample_rate", 32000)))
        snd = _resample(snd, vsr, sr)
        if wav.shape[0] == 1:
            snd = snd.mean(0, keepdim=True)
        elif wav.shape[0] > snd.shape[0]:
            snd = snd.repeat(wav.shape[0] // snd.shape[0] + 1, 1)
        snd = snd[:wav.shape[0]]
        if latents is not None:
            gain = held_gain(wav, snd, sr, t0, lo, hi)
            snd = snd * gain
        fixed = paste_sound(wav, sr, snd, t0, lo, hi)
        out_audio = {"waveform": fixed[None], "sample_rate": sr}
    if out_audio is None:
        out_audio = {"waveform": wav[None], "sample_rate": sr}
    rep = [f"{TAG}: {mode}, {a / FPS:.2f}-{b / FPS:.2f} s of {n / FPS:.2f} s, {w}x{h}",
           f"H3 saw {f0 / FPS:.2f}-{min(n, f0 + length) / FPS:.2f} s ({length} frames); on its "
           f"clock the patch is {wa / FPS:.2f}-{(b - f0) / FPS:.2f} s (use these if the prompt "
           f"has timestamps)"]
    if do_pic:
        on = [t for t in range(t_n) if bool(vm[t].any())]
        p0, p1 = latent_span(on[0])[0] + f0, min(n, latent_span(on[-1])[1] + f0)
        rep.append(f"picture redrawn {p0 / FPS:.2f}-{p1 / FPS:.2f} s (whole 4-frame tokens), "
                   f"{float(vm[on].mean()):.0%} of the frame, + {FADE_FRAMES}-frame blends")
    if do_snd:
        rep.append(f"sound redrawn {t0 + lo / AUDIO_HZ:.2f}-{t0 + hi / AUDIO_HZ:.2f} s, "
                   f"+ {FADE_AUDIO_S * 1000:.0f} ms blends"
                   + (f", level x{gain:.2f}" if latents is not None else ""))
    rep.append("source: " + ("cached hop latent (no re-encode)" if latents is not None
                             else "frames + sound, encoded"))
    rep.append(f"{time.time() - t_start:.1f} s")
    _log("done: " + "; ".join(rep[2:]))
    return out_img, out_audio, {"samples": nt.NestedTensor((v1, s1))}, "\n".join(rep)


def held_gain(wav, snd, sr, t0, lo, hi):
    """Level of the delivered sound over the raw decode, read on the held part: a cached
    hop's wav went through core's loudness step, its latent did not."""
    base = int(round(t0 * sr))
    m = min(int(snd.shape[-1]), int(wav.shape[-1]) - base)
    keep = torch.ones(max(0, m), dtype=torch.bool)
    keep[int(lo / AUDIO_HZ * sr):int(hi / AUDIO_HZ * sr) + 1] = False
    if int(keep.sum()) < sr // 4:
        return 1.0
    x, y = snd[:, :m][:, keep], wav[:, base:base + m][:, keep]
    e = float((x * x).sum())
    if e < 1e-6:
        return 1.0
    # by loudness, not by matching the waves: those need not line up to the sample
    return min(2.0, max(0.1, (float((y * y).sum()) / e) ** 0.5))


def _sample_h3(model, positive, sampler_name, scheduler, steps, strength, seed,
               sampler=None, sigmas=None):
    """The model call: BasicGuider (cfg 1) on the wired conditioning, its frame-pinned
    guides dropped (they belong to the clip's own frame 0, not the window's)."""
    def fn(lat):
        import comfy.samplers  # noqa: PLC0415
        from .derope_node import redraw_cond  # noqa: PLC0415
        from .h3_ref_chain import (  # noqa: PLC0415
            BasicGuider, RandomNoise, SamplerCustomAdvanced, _core_call, _result)
        sig = sigmas
        if sig is None:
            total = max(int(steps), int(int(steps) / max(0.05, float(strength))))
            ms = model.get_model_object("model_sampling")
            sig = comfy.samplers.calculate_sigmas(ms, scheduler, total).cpu()[-(int(steps) + 1):]
        smp = sampler if sampler is not None else comfy.samplers.sampler_object(sampler_name)
        noise = _result(_core_call(RandomNoise, "the patch noise", noise_seed=int(seed)))[0]
        guider = _result(_core_call(BasicGuider, "the patch guider", model=model,
                                    conditioning=redraw_cond(positive)))[0]
        _log(f"{len(sig) - 1} step(s) from sigma {float(sig[0]):.3f}, seed {int(seed)}")
        return _result(_core_call(SamplerCustomAdvanced, "the patch sampler", noise=noise,
                                  guider=guider, sampler=smp, sigmas=sig, latent_image=lat))[0]
    return fn


def _names(attr, fallback):
    try:
        import comfy.samplers  # noqa: PLC0415
        return list(getattr(comfy.samplers.KSampler, attr))
    except Exception:  # noqa: BLE001
        return [fallback]


class HTCPatch(io.ComfyNode):
    @classmethod
    def define_schema(cls):
        pct = dict(min=0.0, max=100.0, step=0.5)
        return io.Schema(
            node_id="HTCPatch",
            display_name="HTC Patch (fix part of a clip)",
            category="Hand Tie Clips",
            description="Redraws one stretch of a finished H3 clip: the whole frame, one area of "
                "it, or only the sound. H3 sees the clip around the patch and has to meet it on "
                "both sides; everything outside the patch and its short blend stays your "
                "original. Works on a loaded video or on a hop still in the hop cache.",
            inputs=[
                io.Model.Input("model", tooltip="The H3 model the clip was made with, LoRAs included."),
                io.Conditioning.Input("positive", optional=True, tooltip="Only when `change` is "
                                      "empty: H3 conditioning for the patch, with the same "
                                      "references and a prompt that says what this stretch should "
                                      "show and sound like. Start-frame guides are dropped."),
                io.Vae.Input("vae", tooltip="The H3 video VAE."),
                io.Vae.Input("audio_vae", tooltip="The H3 audio VAE."),
                io.Image.Input("images", optional=True, tooltip="The finished clip, 24 fps. Not "
                               "needed with cached_hop."),
                io.Audio.Input("audio", optional=True, tooltip="The clip's sound. Unwired = silence."),
                io.Mask.Input("mask", optional=True, tooltip="Area to redraw (white), instead of the "
                              "box: one mask, or one per frame of the clip or of the stretch (a "
                              "tracked hand). Grows to whole 32 px blocks."),
                io.Combo.Input("mode", options=list(MODES), default="picture",
                               tooltip="What is redrawn. The other half is held, so sound follows "
                               "the picture you kept, and picture follows the sound you kept."),
                io.Float.Input("start_s", default=0.0, min=0.0, max=36000.0, step=0.01,
                               tooltip="Where the patch starts, in seconds of the clip."),
                io.Float.Input("end_s", default=1.0, min=0.0, max=36000.0, step=0.01,
                               tooltip="Where it ends. 0 = the end of the clip. The picture is "
                               "redrawn in whole 4-frame steps, so it can reach 0.13 s further."),
                io.Float.Input("box_x", default=0.0, tooltip="Area to redraw: left edge, % of the "
                               "width. Ignored when a mask is wired.", **pct),
                io.Float.Input("box_y", default=0.0, tooltip="Top edge, % of the height.", **pct),
                io.Float.Input("box_w", default=100.0, tooltip="Width, % of the frame.", **pct),
                io.Float.Input("box_h", default=100.0, tooltip="Height, % of the frame.", **pct),
                io.Int.Input("steps", default=8, min=1, max=100),
                io.Combo.Input("sampler_name", options=_names("SAMPLERS", "euler"), default="euler",
                               tooltip="Use what the clip was rendered with."),
                io.Combo.Input("scheduler", options=_names("SCHEDULERS", "simple"), default="simple",
                               tooltip="Use what the clip was rendered with."),
                io.Float.Input("strength", default=1.0, min=0.05, max=1.0, step=0.01,
                               tooltip="1 = draw the patch new. Lower keeps more of what is there, "
                               "the fault included. H3 decides most of the picture early: small "
                               "changes below 1 already keep a lot."),
                io.Int.Input("seed", default=0, min=0, max=0xFFFFFFFFFFFFFFFF,
                             control_after_generate=False),
                io.Int.Input("cached_hop", default=0, min=0, max=999,
                             tooltip="0 = patch the wired images. N = patch hop N of the last chain "
                             "render, read from the hop cache with its own latent (nothing is "
                             "re-encoded). Times are then seconds of that hop. sand_tie takes are "
                             "not found this way: wire the video."),
                io.Sampler.Input("sampler", optional=True, tooltip="Replaces sampler_name."),
                io.Sigmas.Input("sigmas", optional=True,
                                tooltip="Replaces steps, scheduler and strength."),
                io.String.Input("change", default="", multiline=True, optional=True,
                                tooltip="One line: what should happen in this stretch, like `she "
                                "winks her right eye`. A big move goes in steps, one line each: "
                                "how it begins, how it holds, how they return. The rest of the prompt, its times and the "
                                "reference pictures come from the video's saved workflow. Needs "
                                "`clip` and `video`. Empty = use `positive`."),
                io.String.Input("clip_prompt", default="", multiline=True, optional=True,
                                tooltip="Only when the video does not carry its prompt: the full H3 "
                                "prompt the clip was made with."),
                io.Clip.Input("clip", optional=True, tooltip="H3 text encoder, for `change`."),
                io.Video.Input("video", optional=True, tooltip="The finished clip from Load Video: "
                               "picture, sound and its saved prompt in one wire. Replaces `images` "
                               "and `audio`."),
            ],
            outputs=[
                io.Image.Output(display_name="images"),
                io.Audio.Output(display_name="audio"),
                io.Latent.Output(display_name="window_latent",
                                 tooltip="The latent of the stretch H3 saw, patched."),
                io.String.Output(display_name="report"),
            ],
        )

    @classmethod
    def fingerprint_inputs(cls, cached_hop=0, **_kw):
        if not int(cached_hop or 0):
            return ""
        hit = find_cached_hop(int(cached_hop))
        return hit[1] if hit else "none"

    @classmethod
    def execute(cls, model, vae, audio_vae, mode, start_s, end_s, box_x, box_y, box_w,
                box_h, steps, sampler_name, scheduler, strength, seed, cached_hop=0, positive=None,
                images=None, audio=None, mask=None, sampler=None, sigmas=None, change="",
                clip_prompt="", clip=None, video=None):
        latents, extra = None, ""
        one_line = bool(str(change or "").strip())
        if not one_line and positive is None:
            raise ValueError(f"{TAG}: write what should happen in `change` (with `clip` and `video` "
                             "wired), or wire `positive`.")
        if video is not None:
            got = video.get_components()
            rate = float(got.frame_rate)
            every = max(1, round(rate / FPS))
            if abs(rate - FPS * every) > 0.5:
                raise ValueError(f"{TAG}: the video is {rate:g} fps and H3 works at {FPS}. Use the "
                                 f"clip as the chain saved it ({FPS} fps, or frame_gen x2 / x3 / x4).")
            images, audio = got.images[::every, ..., :3], got.audio
            if every > 1:
                # Save Video's frame_gen puts its made-up frames BETWEEN the real ones
                extra = (f"the video is {rate:g} fps: its {int(images.shape[0])} real frames are used "
                         f"and the result is {FPS} fps. Save it with frame_gen x{every} to match")
                _log(extra)
        if int(cached_hop):
            hit = find_cached_hop(int(cached_hop))
            if hit is None:
                raise ValueError(f"{TAG}: hop {int(cached_hop)} is not in the hop cache (it is "
                                 "emptied at restart unless the cache is kept). Set cached_hop to 0 "
                                 "and wire the video instead.")
            hs, key, meta = hit
            wired = None if images is None else tuple(images.shape[:3])
            images, wav, sr, lat = hs.get(key)
            if wired is not None and wired != tuple(images.shape[:3]):
                raise ValueError(
                    f"{TAG}: cached hop {int(cached_hop)} is another clip than the wired video "
                    f"({images.shape[2]}x{images.shape[1]}, {images.shape[0]} frames against "
                    f"{wired[2]}x{wired[1]}, {wired[0]}). Set cached_hop to 0 to use the video.")
            age = meta["age_s"] / 3600
            old = (f"cached hop {int(cached_hop)}: rendered "
                     + (f"{age / 24:.0f} day(s) ago -- CHECK it is the clip you mean" if age >= 24
                        else f"{age:.1f} h ago"))
            _log(old)
            extra = "\n".join(x for x in (extra, old) if x)
            audio = {"waveform": _stereo(wav)[None], "sample_rate": int(sr)}
            _log(f"cached hop {meta.get('hop')} of {meta.get('of')}, {int(images.shape[0])} frames: "
                 + " ".join(str(meta.get("block") or "").split())[:120])
            if lat is not None:
                from . import latents as _latents  # noqa: PLC0415
                parts = _latents.from_dict(lat)
                if parts and len(parts) >= 2 and parts[0].ndim == 5 and parts[1].ndim == 4:
                    latents = (parts[0], parts[1])
        if images is None:
            raise ValueError(f"{TAG}: wire `images` (the finished clip) or `video`, or set "
                             "cached_hop.")
        if one_line:
            positive, said = one_line_positive(
                clip, vae, audio_vae, video, change, clip_prompt,
                *(int(v) for v in images.shape[:3]), start_s, end_s)
            extra = "\n".join(x for x in (extra, said) if x)
        img, aud, lat, rep = patch_clip(
            images, audio, vae, audio_vae,
            _sample_h3(model, positive, sampler_name, scheduler, steps, strength, seed,
                       sampler=sampler, sigmas=sigmas),
            start_s=start_s, end_s=end_s, mode=mode, box=(box_x, box_y, box_w, box_h),
            mask=mask, latents=latents)
        return io.NodeOutput(img, aud, lat, rep + (f"\n{extra}" if extra else ""))


NODE_CLASS_MAPPINGS = {"HTCPatch": HTCPatch}
NODE_DISPLAY_NAME_MAPPINGS = {"HTCPatch": "HTC Patch (fix part of a clip)"}
