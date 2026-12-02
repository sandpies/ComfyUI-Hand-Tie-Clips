"""motion_context Tier B continuity levers (overhaul Phase 2, CP-11). All off by default.

FreqForcing: in the early steps (`prog < until`) a Motion-Context keyframe's latent keeps
its low band and only `w_hi` of its high band, so pose and light carry into the next hop
without the high band (sharpening) compounding join after join.

T-RFlow: the clean estimate x0 nearest `sigma` (e.g. 0.25, before the last steps overbake
texture) is kept while the hop still finishes to sigma 0 for its own pixels; the chain can
hand THAT to the next hop as its context latent.
"""
from __future__ import annotations

import torch

TAG = "HandTieClips"

_FF_CACHE: dict = {}


def soften_high(latent, w_hi, sigma=2.0):
    """`latent` with its high band scaled by `w_hi` (latents.band_split per frame)."""
    from . import latents as _latents  # noqa: PLC0415
    split = _latents.band_split(latent.float(), sigma)
    if split is None:
        return latent
    lo, hi = split
    return (lo + float(w_hi) * hi).to(latent.dtype)


def attach_freq_forcing(model, w_hi=0.35, until=0.5):
    """Clone of `model` whose keyframe latents are high-band softened while prog < until."""
    if not hasattr(model, "add_wrapper_with_key"):
        return model
    from contextvars import ContextVar  # noqa: PLC0415
    import comfy.patcher_extension as _pe  # noqa: PLC0415
    from . import refmod as _refmod  # noqa: PLC0415
    start_var = ContextVar("htc_mc_ff", default=1000.0)
    shift_var = ContextVar("htc_mc_ff_shift", default=1.0)

    def _schedule(executor, noise, latent_image, sampler, sigmas, *args, **kwargs):
        try:
            ms = executor.class_obj.model_patcher.get_model_object("model_sampling")
            start = float(ms.timestep(sigmas[0]))
        except Exception:  # noqa: BLE001
            start = 1000.0
        t1, t2 = start_var.set(start), shift_var.set(_refmod._sampling_shift(executor))
        try:
            return executor(noise, latent_image, sampler, sigmas, *args, **kwargs)
        finally:
            start_var.reset(t1)
            shift_var.reset(t2)

    def _wrapper(executor, x, timestep, context, transformer_options={}, **kwargs):
        p = kwargs.get("minimax_payload")
        kfs = (p or {}).get("keyframes") or []
        if not kfs:
            return executor(x, timestep, context, transformer_options=transformer_options, **kwargs)
        prog = _refmod._denoise_progress(transformer_options, timestep, start_var.get(),
                                         shift_var.get())
        if prog >= float(until):
            return executor(x, timestep, context, transformer_options=transformer_options, **kwargs)
        new_kfs = []
        for kf in kfs:
            lat = kf.get("latent")
            if lat is None:
                new_kfs.append(kf)
                continue
            hit = _FF_CACHE.get(id(lat))
            if hit is None or hit[0] is not lat:
                if len(_FF_CACHE) > 32:
                    _FF_CACHE.clear()
                hit = (lat, soften_high(lat, w_hi))
                _FF_CACHE[id(lat)] = hit
            new_kfs.append(dict(kf, latent=hit[1]))
        refs = p.get("refs") or []
        mixed = dict(p)
        mixed["keyframes"] = new_kfs
        mixed["cond_video_latents"] = ([kf["latent"] for kf in new_kfs if kf.get("latent") is not None]
                                       + [r["latent"] for r in refs if "latent" in r])
        return executor(x, timestep, context, transformer_options=transformer_options,
                        **dict(kwargs, minimax_payload=mixed))

    out = model.clone()
    out.add_wrapper_with_key(_pe.WrappersMP.OUTER_SAMPLE, "htc_mc_freq_forcing", _schedule)
    out.add_wrapper_with_key(_pe.WrappersMP.DIFFUSION_MODEL, "htc_mc_freq_forcing", _wrapper)
    return out


SNAP: dict = {}


def as_av(x0, like):
    """`x0` as the joint AV latent `like` is: during sampling core packs video + audio
    into one flat tensor (comfy.utils.pack_latents), so the snapshot is unpacked with the
    shapes of the hop's own output, as the sampler unpacks its result."""
    import comfy.nested_tensor as nt  # noqa: PLC0415
    import comfy.utils  # noqa: PLC0415
    if isinstance(x0, nt.NestedTensor) or not isinstance(like, nt.NestedTensor):
        return x0
    shapes = [u.shape for u in like.unbind()]
    return nt.NestedTensor(comfy.utils.unpack_latents(x0, shapes))


def attach_trflow(model, target_sigma=0.25):
    """Clone of `model` that keeps, per sampling run, the x0 (`denoised`, latent space as the
    sampler returns it) of the step whose sigma is nearest `target_sigma` in `SNAP`."""
    if not hasattr(model, "set_model_sampler_post_cfg_function"):
        return model
    tgt = float(target_sigma)

    def _post(args):
        den = args["denoised"]
        try:
            s = float(args["sigma"].flatten()[0])
        except Exception:  # noqa: BLE001
            return den
        best = SNAP.get("sigma")
        if best is None or abs(s - tgt) < abs(best - tgt):
            try:
                out = args["model"].process_latent_out(den)
            except Exception:  # noqa: BLE001
                out = den
            SNAP["sigma"] = s
            try:   # a joint AV latent is a NestedTensor: .cpu(), as _latent_cpu does
                SNAP["x0"] = out.cpu()
            except Exception:  # noqa: BLE001
                SNAP["x0"] = out
        return den

    out = model.clone()
    out.set_model_sampler_post_cfg_function(_post)
    return out
