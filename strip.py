"""Pictures and playback of cached hops, for the retake timeline.

The timeline shows what the hop cache holds: a scrub sheet per hop, the hop
itself as a small playable clip, and a join -- the tail of one hop and the head
of the next, trimmed the way the master is -- as a clip. All three are built
from `HopStore.get()` output and nothing else, so they show exactly what the
next run would replay.

**No ComfyUI import.** Same rule as `waveform.py`, `plan.py` and `refs.py`: the
math runs on a CPU with no server, which is what `tools/check_timeline.py`
does. PyAV is already a ComfyUI dependency and encodes H.264 + AAC in process,
so nothing shells out.

Two things these are not, stated because they are easy to mistake:

**Not the master.** The cache holds hops *before* tone correction (the chain
corrects after `put` so the mode stays out of the key), so with
`tone_compensate` on, a seam can play a little brighter or darker here than in
the delivered video. The 40 ms audio crossfade at each join is not reproduced
either.

**Not evidence about drift.** They are small H.264 previews. Judge texture and
tone on the master with `texture_probe` / `tone_probe`, never on these.
"""
from __future__ import annotations

import io
import os
import threading
from fractions import Fraction

import av
import numpy as np
import torch

FPS = 24
SPRITE_N = 24          # frames in a scrub sheet
SPRITE_H = 144         # scrub cell height, px
CLIP_H = 360           # preview clip height, px
SEAM_SECONDS = 2.0     # each side of a join
AUDIO_RATE = 48000     # AAC-friendly; the cache's own rate is resampled

# Preview builds (hop + seam clips) run on their own small pool. Unbounded, a
# wall of 14 tiles started 14 FFV1 decodes + 14 all-core x264 encodes at once:
# measured 11-26, first tile 10.9 s and the machine pegged; two wide, first
# tile 1.7 s, the whole wall in about the same total time.
PREVIEW_WORKERS = 2
ENCODE_THREADS = "2"   # x264 threads per preview encode
# Off: a background build holds the hop's .mkv open, and on Windows a cache clear or
# retake of that hop then fails (WinError 32; check_timeline/check_wtake caught it
# 11-26). It also competes with a render for CPU. The pool + on-screen-only loading
# carry the speed-up; turn this on only with a lock-safe store.
PREWARM = False        # build a hop's preview in the background when the hop is cached
_POOL = None
_POOL_LOCK = threading.Lock()
_PENDING = {}           # path -> Future, so a request joins a build already queued


def preview_pool():
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            from concurrent.futures import ThreadPoolExecutor
            _POOL = ThreadPoolExecutor(PREVIEW_WORKERS, thread_name_prefix="htc-preview")
        return _POOL


def hop_clip_name(key):
    return "hop_" + key


def preview_path(hs, name):
    d = os.path.join(hs.root, "previews")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, name + ".mp4")


def build_hop_clip(hs, key, path):
    """One cached hop, whole, with its audio, as a small MP4 at `path`."""
    frames = hs.frames(key, CLIP_H)
    sound = hs.audio(key)
    if frames is None or sound is None:
        return False
    encode_clip(frames, sound[0], sound[1], path, fps=hs.fps)
    return True


def build_fixed_clip(hs, key, path, with_try=False):
    """The hop with its kept fixes (and the latest try) as a small MP4: what the film will show."""
    import torch
    import torch.nn.functional as F
    from . import hop_fix as _fix
    frames, sound = hs.frames(key, CLIP_H), hs.audio(key)
    if frames is None or sound is None:
        return False
    frames, wav = frames.copy(), torch.from_numpy(sound[0].copy())
    for a, b, px, s, e, snd in _fix.pieces(hs, key, with_try):
        if b > a:
            small = F.interpolate(px.permute(0, 3, 1, 2), size=frames.shape[1:3], mode="area")
            frames[a:b] = (small.permute(0, 2, 3, 1).clamp(0, 1) * 255).round().byte().numpy()
        if e > s:
            wav[..., s:e] = snd.reshape(wav[..., s:e].shape).to(wav.dtype)
    encode_clip(frames, wav.numpy(), sound[1], path, fps=hs.fps)
    return True


def submit_preview(path, build):
    """Queue `build(path) -> bool` on the preview pool once per path; returns the Future.
    A path already on disk resolves at once; a path already queued returns that build."""
    from concurrent.futures import Future
    pool = preview_pool()
    with _POOL_LOCK:
        fut = _PENDING.get(path)
        if fut is not None:
            return fut
        if os.path.exists(path):
            fut = Future()
            fut.set_result(True)
            return fut

        def job():
            try:
                return bool(os.path.exists(path) or build(path))
            finally:
                with _POOL_LOCK:
                    _PENDING.pop(path, None)
        fut = pool.submit(job)
        _PENDING[path] = fut
        return fut


def prewarm_hop(hs, key):
    """Queue this hop's preview so the timeline/wall finds it ready. Never raises."""
    if not PREWARM:
        return
    try:
        path = preview_path(hs, hop_clip_name(key))
        fut = submit_preview(path, lambda p: build_hop_clip(hs, key, p))

        def _report(f):
            exc = f.exception()
            if exc is not None:
                print(f"[HandTieClips] preview prewarm for hop {key[:8]} failed: {exc!r}", flush=True)
        fut.add_done_callback(_report)
    except Exception as exc:  # noqa: BLE001 -- a preview must never cost a render
        print(f"[HandTieClips] preview prewarm for hop {key[:8]} not queued: {exc!r}", flush=True)


def _frames_u8(imgs):
    """[N,H,W,3] -> uint8 numpy. uint8 passes through (`HopStore.frames`);
    float 0..1, torch or numpy, is quantised."""
    if torch.is_tensor(imgs):
        imgs = imgs.detach().cpu()
        if imgs.dtype == torch.uint8:
            return imgs.numpy()[..., :3]
        imgs = imgs.float().numpy()
    imgs = np.asarray(imgs)
    if imgs.dtype == np.uint8:
        return imgs[..., :3]
    return (np.clip(imgs[..., :3], 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)


def _even(n):
    return max(2, int(n) // 2 * 2)


def _fit(h, w, target_h):
    """(th, tw) for a frame scaled to `target_h`, never up, both even."""
    th = min(int(h), int(target_h))
    tw = int(round(w * th / float(h)))
    return _even(th), _even(tw)


def _resize(frame_u8, th, tw):
    from PIL import Image

    if frame_u8.shape[0] == th and frame_u8.shape[1] == tw:
        return frame_u8
    return np.asarray(Image.fromarray(frame_u8).resize((tw, th), Image.BILINEAR))


def sprite(imgs, n=SPRITE_N, height=SPRITE_H, quality=80):
    """A scrub sheet: `n` frames evenly across the hop, side by side, as JPEG.

    Returns `(jpeg_bytes, n_cells)`. The first and last cells are the hop's
    first and last frames -- the two that meet the neighbours at a join.
    """
    from PIL import Image

    total = int(imgs.shape[0])
    if total < 1:
        raise ValueError("a hop with no frames has no sheet")
    n = max(1, min(int(n), total))
    idx = np.linspace(0, total - 1, n).round().astype(int)
    th, tw = _fit(imgs.shape[1], imgs.shape[2], height)
    cells = [_resize(_frames_u8(imgs[int(i):int(i) + 1])[0], th, tw) for i in idx]
    sheet = np.concatenate(cells, axis=1)
    buf = io.BytesIO()
    Image.fromarray(sheet).save(buf, format="JPEG", quality=int(quality))
    return buf.getvalue(), n


def _mono_or_stereo(wav):
    """Any of [S], [C,S], [B,C,S] -> float32 numpy [C,S] with C in (1, 2)."""
    if torch.is_tensor(wav):
        wav = wav.detach().cpu().float().numpy()
    wav = np.asarray(wav, dtype=np.float32)
    while wav.ndim > 2:
        wav = wav[0]
    if wav.ndim == 1:
        wav = wav[None, :]
    return np.ascontiguousarray(wav[:2])


def seam(prev_tail, prev_wav, next_head, next_wav, sr, trim_frames, fps=FPS, tail_frames=0):
    """The join as the master delivers it: `(frames uint8, wav [C,S])`.

    `prev_tail` is the last frames of the previous hop; `next_head` is the
    next hop's frames starting AFTER its first `trim_frames` -- the overlap a
    continuation regenerates and the master throws away (0 for a restart).
    The audio is cut to match: the previous hop's last `len(prev_tail)`
    frames of sound, then the next hop's from `trim_frames` on. Hand-tie cuts
    the other side: `tail_frames` of the previous hop's sound are dropped
    from its end and `trim_frames` is 0. Pass the
    hops' whole waveforms; the windows are taken here, so picture and sound
    come from the same arithmetic.
    """
    a = _frames_u8(prev_tail)
    b = _frames_u8(next_head)
    if a.shape[0] < 1 or b.shape[0] < 1:
        raise ValueError("a join needs frames on both sides")
    per = sr / float(fps)
    a_wav = _mono_or_stereo(prev_wav)
    b_wav = _mono_or_stereo(next_wav)
    a_n = int(round(a.shape[0] * per))
    b_skip = int(round(max(0, int(trim_frames)) * per))
    b_n = int(round(b.shape[0] * per))
    a_end = a_wav.shape[1] - int(round(max(0, int(tail_frames)) * per))
    a_part = a_wav[:, max(0, a_end - a_n):a_end]
    b_part = b_wav[:, b_skip:b_skip + b_n]
    ch = max(a_part.shape[0], b_part.shape[0])
    if a_part.shape[0] < ch:
        a_part = np.repeat(a_part, ch, axis=0)
    if b_part.shape[0] < ch:
        b_part = np.repeat(b_part, ch, axis=0)
    return np.concatenate([a, b], axis=0), np.concatenate([a_part, b_part], axis=1)


def seam_indices(prev_frames, next_frames, trim_frames, seconds=SEAM_SECONDS, fps=FPS,
                 tail_frames=0):
    """Which frames of each hop a join clip shows: `(prev_idx, next_idx)`.

    `tail_frames` is hand-tie's cut: the previous hop's last frames are dropped
    instead of the next hop's first."""
    k = max(1, int(round(seconds * fps)))
    trim = max(0, int(trim_frames))
    end = int(prev_frames) - max(0, int(tail_frames))
    prev_idx = list(range(max(0, end - k), end))
    next_idx = list(range(trim, min(int(next_frames), trim + k)))
    return prev_idx, next_idx


def encode_clip(imgs, wav, sr, path, fps=FPS, height=CLIP_H):
    """Write a small H.264 + AAC MP4 to `path`. Returns `path`.

    To a file, not to memory: the route serves it with a file response, which
    answers the byte-range requests a browser `<video>` makes to seek.
    Written to `.part` and renamed, so a half-encoded preview is never served.
    """
    n = int(imgs.shape[0])
    if n < 1:
        raise ValueError("nothing to encode")
    th, tw = _fit(imgs.shape[1], imgs.shape[2], height)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.part"
    container = av.open(tmp, mode="w", format="mp4")
    ok = False
    try:
        vs = container.add_stream("libx264", rate=int(fps))
        vs.width, vs.height = tw, th
        vs.pix_fmt = "yuv420p"
        vs.options = {"crf": "26", "preset": "veryfast", "threads": ENCODE_THREADS}
        audio = _mono_or_stereo(wav) if wav is not None else None
        a_s = None
        if audio is not None and audio.shape[-1] > 0:
            layout = "stereo" if audio.shape[0] == 2 else "mono"
            a_s = container.add_stream("aac", rate=AUDIO_RATE)
            a_s.layout = layout
            resampler = av.AudioResampler(format="fltp", layout=layout,
                                          rate=AUDIO_RATE)
        v_tb = Fraction(1, int(fps))
        for i in range(n):
            frame = _resize(_frames_u8(imgs[i:i + 1])[0], th, tw)
            vf = av.VideoFrame.from_ndarray(np.ascontiguousarray(frame), format="rgb24")
            vf.pts = i
            vf.time_base = v_tb
            for packet in vs.encode(vf):
                container.mux(packet)
        for packet in vs.encode():
            container.mux(packet)
        if a_s is not None:
            # Packed `flt` is interleaved L R L R, so [C,S] goes in transposed.
            # Stamp pts/time_base so AudioResampler.resample(None) flush frames
            # never emit out-of-order PTS against AAC auto-incremented packets.
            af = av.AudioFrame.from_ndarray(
                np.ascontiguousarray(audio.T.reshape(1, -1)), format="flt",
                layout=layout)
            af.sample_rate = int(sr)
            af.pts = 0
            af.time_base = Fraction(1, int(sr))
            for out in resampler.resample(af) + resampler.resample(None):
                for packet in a_s.encode(out):
                    container.mux(packet)
            for packet in a_s.encode(None):
                container.mux(packet)
        ok = True
    finally:
        container.close()
        if not ok:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
    os.replace(tmp, path)
    return path
