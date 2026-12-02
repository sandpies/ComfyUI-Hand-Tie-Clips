"""hand_tie v2 pieces (overhaul Phase 2, CP-12), behind h3_ref_chain.HT_V2 (off).

Early tail release: a hand-tied hop is guided by its next window at its last 22 frames
(`frame_idx = -22`). Held to the very end, the guide is a deadline the picture lunges at,
and the closing frames flare (+10..16/255 measured). From denoising progress `prog` on, the
end guide is dropped, so the hop has its composition from the guide and finishes its own
tail. Progress is by step (refmod._denoise_progress), not raw sigma.
"""
from __future__ import annotations

TAG = "HandTieClips"
TAIL_RELEASE_PROG = 0.45


def _frames_in(latents):
    from . import wtake as _wt  # noqa: PLC0415
    return _wt.frames_in(int(latents))


def tail_keyframes(kfs, latent_t, window=22, slack=2):
    """Indices of the keyframes that are the end guide. A hand-tied hop is tied only at
    frame 0 and at its tail (`-(22 + seam-fix extra)`), so any guide resolved in the back
    half of a `latent_t`-latent target is the tail tie."""
    half = _frames_in(latent_t) // 2
    return [k for k, kf in enumerate(kfs or ())
            if int(kf.get("resolved_frame_index", -1)) >= half]


def without_tail(p, latent_t, window=22):
    """Payload `p` minus its end guide, with the cond latents and the layout rebuilt for
    the kept keyframes (same signature: SLA protection keeps working)."""
    kfs = list(p.get("keyframes") or [])
    drop = set(tail_keyframes(kfs, latent_t, window))
    if not drop:
        return p
    kept = [kf for k, kf in enumerate(kfs) if k not in drop]
    refs = p.get("refs") or []
    out = dict(p)
    out["keyframes"] = kept or None
    out["cond_video_latents"] = ([kf["latent"] for kf in kept if kf.get("latent") is not None]
                                 + [r["latent"] for r in refs if "latent" in r])
    out["cond_audio_latents"] = ([kf["audio_latent"] for kf in kept if kf.get("audio_latent") is not None]
                                 + [r["audio_latent"] for r in refs if r.get("audio_latent") is not None])
    lay = p.get("layout")
    sig = getattr(lay, "signature", None)
    out["layout"] = None
    if lay is not None and sig:
        try:
            out["layout"] = type(lay)(*sig, keyframes=kept or None, refs=refs)
        except Exception:  # noqa: BLE001 -- core rebuilds it
            out["layout"] = None
    return out


def attach_tail_release(model, prog=TAIL_RELEASE_PROG, window=22):
    if not hasattr(model, "add_wrapper_with_key"):
        return model
    from contextvars import ContextVar  # noqa: PLC0415
    import comfy.patcher_extension as _pe  # noqa: PLC0415
    from . import refmod as _refmod  # noqa: PLC0415
    start_var = ContextVar("htc_ht_v2_tail", default=1000.0)
    shift_var = ContextVar("htc_ht_v2_tail_shift", default=1.0)
    cache = {}

    def _schedule(executor, noise, latent_image, sampler, sigmas, *args, **kwargs):
        try:
            ms = executor.class_obj.model_patcher.get_model_object("model_sampling")
            start = float(ms.timestep(sigmas[0]))
        except Exception:  # noqa: BLE001
            start = 1000.0
        t1, t2 = start_var.set(start), shift_var.set(_refmod._sampling_shift(executor))
        cache.clear()
        try:
            return executor(noise, latent_image, sampler, sigmas, *args, **kwargs)
        finally:
            start_var.reset(t1)
            shift_var.reset(t2)
            cache.clear()

    def _wrapper(executor, x, timestep, context, transformer_options={}, **kwargs):
        p = kwargs.get("minimax_payload")
        if not p or not p.get("keyframes"):
            return executor(x, timestep, context, transformer_options=transformer_options, **kwargs)
        pr = _refmod._denoise_progress(transformer_options, timestep, start_var.get(),
                                       shift_var.get())
        if pr < float(prog):
            return executor(x, timestep, context, transformer_options=transformer_options, **kwargs)
        vx = x[0] if isinstance(x, (list, tuple)) else x
        try:
            lt = int(vx.shape[2])
        except Exception:  # noqa: BLE001
            return executor(x, timestep, context, transformer_options=transformer_options, **kwargs)
        hit = cache.get(id(p))
        if hit is None or hit[0] is not p:
            hit = (p, without_tail(p, lt, window))
            cache[id(p)] = hit
        return executor(x, timestep, context, transformer_options=transformer_options,
                        **dict(kwargs, minimax_payload=hit[1]))

    out = model.clone()
    out.add_wrapper_with_key(_pe.WrappersMP.OUTER_SAMPLE, "htc_ht_v2_tail_release", _schedule)
    out.add_wrapper_with_key(_pe.WrappersMP.DIFFUSION_MODEL, "htc_ht_v2_tail_release", _wrapper)
    return out
