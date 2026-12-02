"""Native multi-speaker voice references (overhaul Phase 2, CP-08). No core edits.

Core packs every `<Audio N>` reference block back to back on the RoPE time axis
(`PackedLayout`: `cursor += ref_audio_t`, no gap), so two or three timbre clips sit like
one continuous recording and the model can read them as one voice. `gapped_layout`
returns a copy of the layout whose time coordinate jumps by `gap` before every audio
reference after the first (and keeps that offset for everything packed after it, the
targets included), so the clips are separate in time; segments, signature and row order
are unchanged, so SLA, token LoRA and the hop cache read the same layout.

`prepare_voice` frames a timbre clip for the audio VAE: resampled to its rate and padded
to whole 800-sample latent frames (core's crop_input otherwise cut up to 799 samples off
both ends), optionally trimmed to `trim_s` seconds of speech with long pauses closed.
`timbre_words` gives a plain pitch word for a clip (deep / low / mid-range / high-pitched)
for a beat that names none.
"""
from __future__ import annotations

import copy

import torch

TAG = "HandTieClips"
VAE_SR = 32000
FRAME = 800                      # one audio latent frame at 32 kHz (40 fps)
PITCH_WORDS = ("deep", "low", "high", "pitch", "baritone", "bass", "tenor", "soprano",
               "alto", "husky", "gravelly", "squeaky", "booming")

_GAPPED: dict = {}


def gapped_layout(layout, gap):
    """A copy of `layout` with `gap` time units before every ref_audio block after the
    first, carried to every later row. The original is untouched; cached per layout."""
    gap = float(gap or 0.0)
    if gap <= 0.0 or layout is None or getattr(layout, "position_ids", None) is None:
        return layout
    hit = _GAPPED.get(id(layout))
    if hit is not None and hit[0] is layout and hit[2] == gap:
        return hit[1]
    segs = list(getattr(layout, "segments", ()) or ())
    starts = [a for a, _b, kind in segs if kind == "ref_audio"]
    if len(starts) < 2:
        new = layout
    else:
        pos = layout.position_ids.clone()
        off = torch.zeros(pos.shape[0], dtype=pos.dtype)
        for a in starts[1:]:
            off[a:] += gap
        pos[:, 0] += off
        new = copy.copy(layout)
        new.position_ids = pos
    if len(_GAPPED) > 16:
        _GAPPED.clear()
    _GAPPED[id(layout)] = (layout, new, gap)
    return new


def attach_ref_audio_gap(model, gap):
    """A clone of `model` whose diffusion model sees `gapped_layout(layout, gap)`."""
    if not hasattr(model, "add_wrapper_with_key") or float(gap or 0.0) <= 0.0:
        return model
    import comfy.patcher_extension as _pe  # noqa: PLC0415
    logged = [False]

    def _wrapper(executor, x, timestep, context, transformer_options, *args, **kwargs):
        p = kwargs.get("minimax_payload")
        lay = (p or {}).get("layout")
        new = gapped_layout(lay, gap)
        if new is not lay:
            kwargs["minimax_payload"] = dict(p, layout=new)
            if not logged[0]:
                logged[0] = True
                n = sum(1 for _a, _b, k in lay.segments if k == "ref_audio")
                print(f"[{TAG}] voice refs: {n} <Audio> blocks {gap:g} RoPE time units apart",
                      flush=True)
        return executor(x, timestep, context, transformer_options, *args, **kwargs)

    out = model.clone()
    out.add_wrapper_with_key(_pe.WrappersMP.DIFFUSION_MODEL, "htc_ref_audio_gap", _wrapper)
    return out


def _resample(w, sr, to):
    if int(sr) == int(to):
        return w
    try:
        import comfy.audio  # noqa: PLC0415
        return comfy.audio.resample(w, int(sr), int(to))
    except Exception:  # noqa: BLE001
        import torchaudio.functional as AF  # noqa: PLC0415
        return AF.resample(w, int(sr), int(to))


def _speech_only(w, sr, trim_s, frame_s=0.02, max_pause_s=0.25, keep_pause_s=0.12):
    """`w` `[B,C,L]` down to `trim_s` seconds of speech: frames 40 dB under the peak
    count as pause; a pause longer than `max_pause_s` is cut to `keep_pause_s`."""
    hop = max(1, int(sr * frame_s))
    mono = w[0].float().mean(0)
    n = mono.shape[-1] // hop
    if n < 2:
        return w
    rms = mono[: n * hop].view(n, hop).pow(2).mean(1).sqrt()
    thr = float(rms.max()) * 10 ** (-40 / 20)
    voiced = rms > thr
    keep, pause = [], []
    max_run, keep_run = int(max_pause_s / frame_s), int(keep_pause_s / frame_s)
    for i in range(n):
        if voiced[i]:
            if keep:   # an inner pause: short ones stay whole, long ones are shortened
                keep.extend(pause if len(pause) <= max_run else pause[:keep_run])
            pause = []
            keep.append(i)
        else:
            pause.append(i)   # leading and trailing pauses are dropped
    limit = int(float(trim_s) / frame_s)
    keep = keep[:limit] if limit > 0 else keep
    if not keep:
        return w
    idx = torch.cat([torch.arange(i * hop, (i + 1) * hop) for i in keep])
    return w[..., idx]


def prepare_voice(audio, align=True, trim_s=0.0):
    """A copy of `audio` (`{"waveform" [B,C,L], "sample_rate"}`) framed for the audio
    VAE. Unchanged when both options are off."""
    if not isinstance(audio, dict) or "waveform" not in audio or not (align or trim_s):
        return audio
    w = audio["waveform"]
    sr = int(audio.get("sample_rate", VAE_SR))
    if trim_s and float(trim_s) > 0:
        w = _speech_only(w, sr, float(trim_s))
    if align:
        w = _resample(w.float(), sr, VAE_SR)
        sr = VAE_SR
        pad = (-int(w.shape[-1])) % FRAME
        if pad:
            w = torch.nn.functional.pad(w, (0, pad))
    out = dict(audio)
    out["waveform"], out["sample_rate"] = w, sr
    return out


def median_f0(audio, fmin=60.0, fmax=400.0):
    """Median pitch (Hz) of the voiced 40 ms frames by autocorrelation, or None."""
    w = audio["waveform"][0].float().mean(0)
    sr = int(audio.get("sample_rate", VAE_SR))
    if sr != 16000:
        w = _resample(w[None, None], sr, 16000)[0, 0]
        sr = 16000
    hop, win = int(sr * 0.02), int(sr * 0.04)
    lo, hi = int(sr / fmax), int(sr / fmin)
    peak = float(w.abs().max()) or 1.0
    f0s = []
    for s in range(0, int(w.shape[-1]) - win, hop):
        x = w[s:s + win]
        if float(x.pow(2).mean().sqrt()) < peak * 0.05:
            continue
        x = x - x.mean()
        ac = torch.fft.irfft(torch.fft.rfft(x, n=2 * win).abs().pow(2))[:win]
        if float(ac[0]) <= 0:
            continue
        seg = ac[lo:hi]
        k = int(seg.argmax())
        if float(seg[k]) / float(ac[0]) > 0.3:
            f0s.append(sr / float(lo + k))
    if len(f0s) < 5:
        return None
    return float(torch.tensor(f0s).median())


def timbre_words(audio):
    """'deep' / 'low' / 'mid-range' / 'high-pitched', or None when no pitch is found."""
    try:
        f0 = median_f0(audio)
    except Exception:  # noqa: BLE001
        return None
    if f0 is None:
        return None
    return ("deep" if f0 < 110 else "low" if f0 < 160 else "mid-range" if f0 < 220
            else "high-pitched")
