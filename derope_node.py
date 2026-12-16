"""HTC De-Roper node: redraw only the fast bursts of a finished H3 clip, sharp.

Pass 1 in (frames + sound), the de-roped film out. The gate finds the roped frames
themselves (derope.smear_score: fine detail dips against the same shot's crisp
frames); nothing roped = the clip comes back untouched (+0 s of sampling). Motion
(derope.measure, camera removed) only sets how long each frame is held. Each burst is slowed on H3's token
grid (derope.plan), cropped to where it moves, encoded (taeh3 when installed: the
redraw starts from ~92% noise, so full VAE precision is wasted there), redrawn
with the wired model + conditioning (references kept, start-frame keyframes
dropped: a burst does not start the film), decoded with the full VAE, read back
at real time and pasted over pass 1 with frozen-handle crossfades and the still
background kept. The soundtrack is pass 1's, sample for sample.
"""
import time

import numpy as np
import torch

from comfy_api.latest import io

from . import derope as D

TAG = D.TAG
START_SIGMA = 0.85   # 12-16 run 3: 0.92 fixed the smash but re-cast faces/poses around it
MODES = ("auto", "on_2s")
CROP_MODES = ("auto", "off")
_TAE = {}


def _log(msg):
    print(f"[{TAG}] {msg}", flush=True)


def redraw_cond(conditioning):
    """The wired conditioning without frame-pinned guides (a start image would pin
    the burst's first frame) or their noise-aug; text and references stay."""
    out = []
    for emb, d in conditioning or []:
        d = dict(d)
        for k in ("minimax_keyframes", "minimax_visual_cond_noise_aug"):
            d.pop(k, None)
        out.append([emb, d])
    return out


def redraw_sigmas(sigmas, start):
    """The schedule from `start` down: every step below it, `start` prepended."""
    s = sigmas.flatten().float().cpu()
    keep = s[s < float(start) - 1e-6]
    if len(keep) == 0 or float(keep[-1]) != 0.0:
        keep = torch.cat([keep, torch.zeros(1)])
    return torch.cat([torch.tensor([float(start)]), keep])


def _taeh3():
    """The tiny H3 autoencoder (encoder + decoder) as a VAE, or None."""
    if "vae" in _TAE:
        return _TAE["vae"]
    vae = None
    try:
        import comfy.sd  # noqa: PLC0415
        import comfy.utils  # noqa: PLC0415
        import folder_paths  # noqa: PLC0415
        name = next((f for f in folder_paths.get_filename_list("vae_approx")
                     if f.lower().startswith("taeh3")), None)
        if name:
            sd = comfy.utils.load_torch_file(folder_paths.get_full_path_or_raise("vae_approx", name))
            if any(k.startswith("encoder.") for k in sd):
                vae = comfy.sd.VAE(sd=sd)
                vae.throw_exception_if_invalid()
                _log(f"encode with {name} (tiny H3 autoencoder)")
    except Exception as e:  # noqa: BLE001
        _log(f"taeh3 not usable ({e}); encoding with the full VAE")
        vae = None
    _TAE["vae"] = vae
    return vae


def _frames(x, h, w):
    return x.reshape(-1, h, w, x.shape[-1])[..., :3]


def derope_clip(images, model, conditioning, vae, sampler=None, sigmas=None, mode="auto",
                smear=D.SMEAR_REL, start=START_SIGMA, seed=0, crop="auto", sample_fn=None):
    """-> (frames, report). `sample_fn(latent, cond, sigmas, sampler, seed)` -> sampled
    latent dict is the model call (injected by tests)."""
    t0 = time.time()
    n, H, W = int(images.shape[0]), int(images.shape[1]), int(images.shape[2])
    if n < 9:
        return images, f"{TAG}: {n} frames, nothing to do"
    m = D.measure(images, cells=(max(1, H // D.SPATIAL), max(1, W // D.SPATIAL)))
    rel = D.smear_score(images, m["cut"])
    hot = D.smear_frames(rel, m["cut"], thr=float(smear))
    segs = D.segments(hot, m["cut"])
    t_gate = time.time() - t0
    head = (f"gate {t_gate:.1f} s: speed p50 {np.median(m['speed']):.3f} max "
            f"{m['speed'].max():.3f} widths/frame (camera removed), {int(m['cut'].sum())} cut(s), "
            f"sharpness min {float(rel.min()):.2f}, {int(hot.sum())} roped frame(s)")
    if not segs:
        _log(head + " -> nothing smears; clip returned untouched")
        return images, f"{TAG}: {head}; nothing to redraw"
    plans, cap_notes = D.budget_plans(segs, m["speed"], m["cut"], n, on_2s=(str(mode) == "on_2s"))
    _log(head + f" -> {len(segs)} burst(s): " + ", ".join(
        f"{s['ca'] / 24.0:.2f}-{(s['cb'] + 1) / 24.0:.2f}s" for s in segs))
    for c in cap_notes:
        _log(c)
    if not plans:
        return images, f"{TAG}: {head}\n" + "\n".join(cap_notes) + "\nnothing fit the redraw cap"
    out = images.clone()
    cond = redraw_cond(conditioning)
    enc = _taeh3() or vae
    notes = list(cap_notes)
    for k, (seg, pl) in enumerate(plans):
        ts = time.time()
        a, b = seg["a"], seg["b"]
        cells = m["cells"][seg["ca"]:seg["cb"] + 1]
        if str(crop) == "auto":
            box, cropped = D.crop_box(cells, W, H)
        else:
            box, cropped = (0, 0, W, H), False
        if not cropped:     # the whole frame, on the 16 px grid
            box = (0, 0, W // D.SPATIAL * D.SPATIAL, H // D.SPATIAL * D.SPATIAL)
        x0, y0, x1, y1 = box
        still = D.still_cells(cells, box, W, H)
        idx = torch.tensor(pl["smap"], dtype=torch.long)
        slow = images[idx, y0:y1, x0:x1, :3].contiguous()
        L = int(slow.shape[0])
        with torch.no_grad():
            vid = enc.encode(slow)
        del slow
        T, hc, wc = int(vid.shape[2]), int(vid.shape[3]), int(vid.shape[4])
        if T != D.n_tokens(L):
            raise RuntimeError(f"{TAG}: {L} frames encoded to {T} latent steps, "
                               f"expected {D.n_tokens(L)}")
        frz = D.frozen_tokens(pl["frozen"])
        vmask = torch.ones((1, 1, T, hc, wc), dtype=torch.float32)
        for t, f in enumerate(frz):
            if f:
                vmask[:, :, t] = 0.0
        if still.shape == (hc, wc) and still.any():
            vmask[:, :, :, torch.from_numpy(still)] = 0.0
        sig = redraw_sigmas(sigmas, start) if sigmas is not None else None
        red_lat = sample_fn(vid, vmask, cond, sig, sampler, int(seed) + k, L, float(start))
        with torch.no_grad():
            red = vae.decode(red_lat)
        red = _frames(red, y1 - y0, x1 - x0).float().cpu()
        tw = D.time_weights(seg)
        sw = torch.from_numpy(D.space_weights(box, still, full_frame=not cropped))[..., None]
        for i in range(a, b + 1):
            r = red[pl["rmap"][i]]
            w = float(tw[i - a]) * sw
            reg = out[i, y0:y1, x0:x1, :3]
            out[i, y0:y1, x0:x1, :3] = reg * (1.0 - w) + r.to(reg.dtype) * w
        del red, red_lat, vid
        dt = time.time() - ts
        area = (x1 - x0) * (y1 - y0) / float(W * H)
        notes.append(f"burst {k + 1} {a / 24.0:.2f}-{(b + 1) / 24.0:.2f}s: {b - a + 1}f -> "
                     f"{L}f (x{pl['stretch']:.2f}), {'crop' if cropped else 'full frame'} "
                     f"{x1 - x0}x{y1 - y0} ({area:.0%}), {int(still.sum())} still cell(s), "
                     f"{sum(frz)}/{T} frozen token(s), {dt:.1f} s")
        _log(notes[-1])
    total = time.time() - t0
    _log(f"done in {total:.1f} s ({len(plans)} burst(s) redrawn)")
    return out, f"{TAG}: {head}\n" + "\n".join(notes) + f"\ntotal {total:.1f} s"


def _sample_h3(model, audio_vae_unused=None):
    """The real model call: the slowed burst latent redrawn from `start` with BasicGuider
    at cfg 1, the AV latent's audio frozen as silence."""
    def fn(vid, vmask, cond, sig, sampler, seed, length, start=START_SIGMA):
        import comfy.nested_tensor as nt  # noqa: PLC0415
        import comfy.samplers  # noqa: PLC0415
        from comfy_extras.nodes_minimax_h3 import temporal_shape  # noqa: PLC0415
        from .h3_ref_chain import (  # noqa: PLC0415
            BasicGuider, RandomNoise, SamplerCustomAdvanced, _core_call, _result)
        _, _, audio_t = temporal_shape(int(length))
        a_lat = torch.zeros((1, 32, 2, audio_t), dtype=vid.dtype)
        lat = {"samples": nt.NestedTensor((vid, a_lat.to(vid.device, vid.dtype))),
               "noise_mask": nt.NestedTensor((vmask.to(vid.device),
                                              torch.zeros((1, 1, 2, audio_t),
                                                          device=vid.device)))}
        if sig is None:
            ms = model.get_model_object("model_sampling")
            sig = redraw_sigmas(comfy.samplers.calculate_sigmas(ms, "simple", 8), start)
        smp = sampler if sampler is not None else comfy.samplers.sampler_object("euler")
        noise = _result(_core_call(RandomNoise, "the de-rope noise", noise_seed=int(seed)))[0]
        guider = _result(_core_call(BasicGuider, "the de-rope guider", model=model,
                                    conditioning=cond))[0]
        _log(f"redraw {int(length)}f, {len(sig) - 1} step(s) from sigma {float(sig[0]):.3f}")
        out = _result(_core_call(SamplerCustomAdvanced, "the de-rope sampler", noise=noise,
                                 guider=guider, sampler=smp, sigmas=sig,
                                 latent_image=lat))[0]
        return list(out["samples"].unbind())[0]
    return fn


class HTCDeRoper(io.ComfyNode):
    @classmethod
    def define_schema(cls):
        return io.Schema(
            node_id="HTCDeRoper",
            display_name="HTC De-Roper (fast motion, sharp)",
            category="Hand Tie Clips",
            description="Fixes H3's smeared fast motion (whips, kicks, sakuga) on a finished clip. "
                "Finds the frames that came out smeared (detail dips against the crisp frames of "
                "the same shot), slows only "
                "those onto H3's token grid, redraws them cropped to where they move and pastes "
                "them back sharp. A calm clip comes back untouched; the sound is never changed.",
            inputs=[
                io.Image.Input("images", tooltip="The finished frames (24 fps), e.g. the chain's images."),
                io.Model.Input("model", tooltip="The H3 model the clip was rendered with (its LoRAs and "
                               "attention patches are used for the redraw)."),
                io.Conditioning.Input("positive", tooltip="The clip's H3 conditioning (text + references). "
                                      "Start-frame guides are dropped for the redraw."),
                io.Vae.Input("vae", tooltip="The H3 video VAE (decodes the redrawn bursts)."),
                io.Combo.Input("mode", options=list(MODES), default="auto",
                               tooltip="auto = each burst slowed just enough that no 4-frame token "
                               "holds more motion than H3 draws sharp (any style). on_2s = one "
                               "drawing per 2 frames, each its own token: anime cadence, cheaper."),
                io.Float.Input("smear", default=D.SMEAR_REL, min=0.2, max=0.95, step=0.01,
                               tooltip="A frame counts as roped when its fine detail falls below this "
                               "share of the crisp frames around it in the same shot. Higher = more "
                               "redrawn; 0.6 catches ghosted / smeared moves, not soft styles."),
                io.Float.Input("start", default=START_SIGMA, min=0.5, max=1.0, step=0.01,
                               tooltip="Noise level the redraw starts from. 0.85 redraws the smeared motion "
                               "fresh; lower keeps more of pass 1 (and more of its smear)."),
                io.Int.Input("seed", default=0, min=0, max=0xFFFFFFFF, control_after_generate=False),
                io.Combo.Input("crop", options=list(CROP_MODES), default="auto",
                               tooltip="auto = redraw only the region that moves (much cheaper when "
                               "the action fills part of the frame). off = always the whole frame."),
                io.Sampler.Input("sampler", optional=True,
                                 tooltip="Unwired: euler."),
                io.Sigmas.Input("sigmas", optional=True,
                                tooltip="Your full schedule (e.g. 8-step turbo); the redraw runs the "
                                "part below `start`. Unwired: simple, 8 steps."),
            ],
            outputs=[
                io.Image.Output(display_name="images"),
                io.String.Output(display_name="report"),
            ],
        )

    @classmethod
    def execute(cls, images, model, positive, vae, mode="auto", smear=D.SMEAR_REL,
                start=START_SIGMA, seed=0, crop="auto", sampler=None, sigmas=None):
        frames, report = derope_clip(images, model, positive, vae, sampler=sampler,
                                     sigmas=sigmas, mode=mode, smear=smear,
                                     start=start, seed=seed, crop=crop,
                                     sample_fn=_sample_h3(model))
        return io.NodeOutput(frames, report)


NODE_CLASS_MAPPINGS = {"HTCDeRoper": HTCDeRoper}
NODE_DISPLAY_NAME_MAPPINGS = {"HTCDeRoper": "HTC De-Roper (fast motion, sharp)"}
