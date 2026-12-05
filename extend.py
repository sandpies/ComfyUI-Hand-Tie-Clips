"""Extend mode (Phase B): continue an existing clip as a synthetic hop 0.

The chain's hop 1 becomes a normal continuation of the clip's tail: an AV latent
encoded from the last T frames + audio is handed to the hop loop as `prev_sampled`
/ `prev_key`, exactly as hop 2 continues hop 1 today. The delivered video is the
source clip followed by the new hops; the audio joins with the same `_xfade_keep`
the continuation joins use.

No GPU work here beyond the VAE encodes the caller passes in. `probe` is headers
only (for the UI route + preflight); `build_seed` decodes with media.load_video
(already 24 fps) and encodes the tail the way _viggle_remake_conditioning does.

This module imports media/latents only; the cover-crop and resample helpers are
imported lazily from h3_ref_chain at call time to avoid a circular import.
"""
from __future__ import annotations

import hashlib
import os

import torch

from . import media
from . import latents as _latents

FPS = 24
AUDIO_SR = 32000
AUDIO_LATENT_FPS = 40
TAG = "HandTieClips"


class Seed:
    """The synthetic hop 0. `sampled` is the tail AV latent in the same dict form
    a real hop's `prev_sampled` has; `frames`/`audio` are the FULL source clip at
    run resolution / 24 fps and the chain audio rate, for the output prepend."""

    def __init__(self, sampled, frames, audio, key, lines):
        self.sampled = sampled
        self.frames = frames
        self.audio = audio
        self.key = key
        self.lines = lines


def tail_frames(overlap_frames):
    """Smallest H3 frame-grid length (17n+5) strictly greater than the overlap,
    so the Motion-Context slice (last context_length frames) never lands on the
    causal VAE's first latent. overlap 22 -> 39."""
    t = 5
    while t <= int(overlap_frames):
        t += 17
    return t


def _src_fps(file):
    path = media.resolve(file, kinds={"video"})
    if path is None:
        return None
    try:
        import av
        with av.open(path) as container:
            if not container.streams.video:
                return None
            vs = container.streams.video[0]
            return float(vs.average_rate or 0) or None
    except Exception:
        return None


def _cover(frames, width, height):
    from .h3_ref_chain import _remake_cover
    return _remake_cover(frames, int(width), int(height))


def _resample(wav, src_sr, dst_sr):
    from .h3_ref_chain import _resample_wav
    return _resample_wav(wav, src_sr, dst_sr)


def _decode_size(file, width, height):
    """A media.load_video size label just big enough for the cover-crop, so a long
    or 4K clip is shrunk while decoding instead of stacked at full size (a 60 s
    1080p clip at MAX is ~16 GB of float frames before the crop throws most away)."""
    size = media.probe_size(file)
    if not size:
        return "MAX"
    w, h = float(size[0]), float(size[1])
    s = max(int(width) / w, int(height) / h)
    if s >= 1.0:
        return "MAX"                     # never decode above the source
    # +5% so video_target's 32-px rounding never lands under the crop
    return "%.4f MP" % (w * h * s * s * 1.05 / 1e6)


def probe(file, width, height):
    """Headers-only facts + preflight checks for the UI route. No GPU, no VAE."""
    checks = []
    size = media.probe_size(file)
    secs, sound = media.probe_clip(file)
    n24 = media.probe_frames(file)
    src_fps = _src_fps(file)
    ok = size is not None and n24 is not None
    if not ok:
        checks.append({"level": "err", "text": f"cannot read clip {file!r}"})
        return {"ok": False, "file": file, "seconds": secs, "src_fps": src_fps,
                "src_w": None, "src_h": None, "frames_24": n24,
                "has_audio": bool(sound), "crop_note": "", "checks": checks}
    src_w, src_h = int(size[0]), int(size[1])
    crop_note = ""
    if (src_w, src_h) != (int(width), int(height)):
        crop_note = f"{src_w}x{src_h} -> {int(width)}x{int(height)} cover-crop"
        checks.append({"level": "ok", "text": crop_note})
    else:
        checks.append({"level": "ok", "text": f"{src_w}x{src_h} matches the run"})
    if not sound:
        checks.append({"level": "warn", "text": "no audio track; silence will be used"})
    t_min = tail_frames(22)
    if n24 is not None and n24 < t_min:
        checks.append({"level": "err",
                       "text": f"clip is {n24} frames at 24 fps, needs at least {t_min}"})
    else:
        checks.append({"level": "ok", "text": f"{n24} frames at 24 fps ({secs:.1f} s)"})
    return {"ok": not any(c["level"] == "err" for c in checks), "file": file,
            "seconds": secs, "src_fps": src_fps, "src_w": src_w, "src_h": src_h,
            "frames_24": n24, "has_audio": bool(sound), "crop_note": crop_note,
            "checks": checks}


def _encode_tail_audio(audio, t, sr):
    """The last t frames' worth of audio, stereo at AUDIO_SR, padded to 800-sample
    blocks and encoded then trimmed to audio_latent_fps -- the Viggle recipe."""
    import comfy.nested_tensor
    n_samp = round((t + 1) / float(FPS) * AUDIO_SR)
    wav = torch.zeros(2, n_samp)
    if audio is not None and isinstance(audio, dict) and "waveform" in audio:
        w_in = audio["waveform"]
        while w_in.dim() > 2:
            w_in = w_in[0]
        w_in = w_in.detach().float().cpu()
        sr_in = int(audio.get("sample_rate", AUDIO_SR))
        w_in = w_in.repeat(2, 1) if int(w_in.shape[0]) == 1 else w_in[:2]
        # keep only the tail t frames' worth
        keep = round(t / float(FPS) * sr_in)
        w_in = w_in[:, -keep:] if int(w_in.shape[1]) >= keep else w_in
        if sr_in != AUDIO_SR:
            w_in = _resample(w_in, sr_in, AUDIO_SR)
        wav = w_in
    wav = torch.nn.functional.pad(wav, (0, max(0, n_samp - int(wav.shape[1]))))[:, :n_samp]
    wav = torch.nn.functional.pad(wav, (0, -n_samp % 800))
    return wav


def build_seed(file, width, height, vae, audio_vae, overlap_frames):
    """Decode the clip, cover-crop to the run res, encode the tail T frames + audio
    into the synthetic hop-0 AV latent. Returns a Seed."""
    import comfy.nested_tensor
    lines = []
    frames = media.load_video(file, size=_decode_size(file, width, height))
    if frames is None or int(frames.shape[0]) == 0:
        raise ValueError(f"{TAG}: extend: cannot decode clip {file!r}")
    src_fps = _src_fps(file) or FPS
    n = int(frames.shape[0])
    src_h, src_w = int(frames.shape[1]), int(frames.shape[2])
    frames = _cover(frames, width, height)
    t = tail_frames(overlap_frames)
    if n < t:
        raise ValueError(f"{TAG}: extend: clip is {n} frames at 24 fps, needs at least {t}")

    audio = media.load_audio(file, kinds=("video",))
    has_audio = audio is not None and isinstance(audio, dict) and "waveform" in audio
    if not has_audio:
        secs = n / float(FPS)
        audio = {"waveform": torch.zeros(1, 2, int(round(secs * AUDIO_SR))),
                 "sample_rate": AUDIO_SR}
        lines.append(f"[{TAG}] extend: {file} has no audio track; using silence")
    # full-clip audio at the chain rate, stereo, for the output join
    full_wav = audio["waveform"]
    while full_wav.dim() > 2:
        full_wav = full_wav[0]
    full_wav = full_wav.detach().float().cpu()
    sr_in = int(audio.get("sample_rate", AUDIO_SR))
    full_wav = full_wav.repeat(2, 1) if int(full_wav.shape[0]) == 1 else full_wav[:2]
    if sr_in != AUDIO_SR:
        full_wav = _resample(full_wav, sr_in, AUDIO_SR)
    # Lock the clip's soundtrack to its picture: exactly n/24 s. A container whose
    # audio runs long or short would otherwise shift every new hop's sound.
    n_full = int(round(n / float(FPS) * AUDIO_SR))
    full_wav = torch.nn.functional.pad(full_wav, (0, max(0, n_full - int(full_wav.shape[1]))))[:, :n_full]
    full_audio = {"waveform": full_wav[None], "sample_rate": AUDIO_SR}

    tail = frames[-t:]
    z = vae.encode(tail)
    wav = _encode_tail_audio(audio if has_audio else None, t, AUDIO_SR)
    if audio_vae is not None and hasattr(audio_vae, "encode"):
        za = audio_vae.encode(wav[None].movedim(1, -1))[..., :round(t / float(FPS) * AUDIO_LATENT_FPS)]
    else:
        za = torch.zeros(1, 64, round(t / float(FPS) * AUDIO_LATENT_FPS))
    sampled = {"samples": comfy.nested_tensor.NestedTensor((z, za))}

    path = media.resolve(file, kinds={"video"})
    _h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            _h.update(chunk)
    digest = _h.hexdigest()[:16]
    key = f"extend:{digest}:{int(width)}x{int(height)}:{t}"

    secs = n / float(FPS)
    fps_note = (f"{src_fps:.3g} -> {FPS} fps" if abs(src_fps - FPS) > 0.05
                else f"{FPS} fps")
    crop_note = (f"{src_w}x{src_h} -> {int(width)}x{int(height)} cover-crop"
                 if (src_w, src_h) != (int(width), int(height))
                 else f"{int(width)}x{int(height)}")
    tail_audio_s = t / float(FPS)
    lines.append(f"[{TAG}] extend: {os.path.basename(file)} {secs:.1f} s, {fps_note}, "
                 f"{crop_note}, tail {t} f + {tail_audio_s:.1f} s audio -> hop 0")
    return Seed(sampled, frames, full_audio, key, lines)
