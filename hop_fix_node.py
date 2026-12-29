"""The run behind the Timeline's "Fix a part": draw one attempt for a stretch of a cached hop.

The browser queues this node on the wires of the chain node itself (model, clip, vae,
audio_vae); everything else comes from what the hop was drawn from (hop_fix.save_source).
The result is stored as the hop's `try`; nothing joins the film until it is kept.
"""
import re

from comfy_api.latest import io

from . import hop_fix as _fix
from . import htc_patch as _patch
from . import patch_prompt as _pp
from . import word_fix as _wf

TAG = "HTCHopFix"
FPS = _patch.FPS
# whole 4-frame tokens + the blend outside them: how far a fix can reach past its end
REACH = 4 + _patch.FADE_FRAMES
FULL = (0.0, 0.0, 100.0, 100.0)         # the box: left, top, width, height in % of the frame


def find_store(key):
    from . import store as _store  # noqa: PLC0415
    import os  # noqa: PLC0415
    for loc in ("user", "temp"):
        root = _store.cache_root(loc)
        if os.path.isdir(root):
            hs = _store.HopStore(root)
            if hs.has(key):
                return hs
    return None


def last_second(n, tail):
    """The latest end of a fix in a hop of `n` frames whose last `tail` carry on into the next."""
    return n / FPS if not tail else max(0.0, (n - int(tail) - REACH) / FPS)


def changed_latent(new, old, l0, a0):
    """The redrawn latents only: a second fix's window must not put the original back over this one."""
    v1, s1 = new
    v0, s0 = old
    v, s = v0[:, :, l0:l0 + v1.shape[2]].to(v1), s0[..., a0:a0 + s1.shape[-1]].to(s1)
    va, vb = _fix._span((v1 != v).flatten(3).any(-1).any(1).any(0))
    sa, sb = _fix._span((s1 != s).flatten(0, 2).any(0))
    return v1[:, :, va:vb], s1[..., sa:sb], l0 + va, a0 + sa


def _sampler(info, text, pics, notes, model, clip, vae, audio_vae, w, h, length, seed, sample, where,
             change):
    """The function that redraws the hole, on the hop's own settings."""
    asked = {int(x) for x in re.findall(r"<Picture (\d+)>", text)}
    if asked and max(asked) > len(pics):
        raise ValueError(f"{TAG}: the hop's prompt names <Picture {max(asked)}> but {len(pics)} "
                         "picture(s) were saved with it")
    if re.search(r"<(?:Audio|Video) \d+>", text):
        notes.append("the prompt names a reference voice or video; only pictures are used here")
    _patch._log(f"fix of {where}, seed {int(seed)}: " + " / ".join(str(change).split("\n"))[:160])
    if sample is not None:
        return sample(info, text, pics)
    from .h3_ref_chain import (  # noqa: PLC0415
        MiniMaxH3ReferenceToVideo, MiniMaxH3SigmaShift, _core_call, _result)
    positive = _result(_core_call(
        MiniMaxH3ReferenceToVideo, "the fix prompt", clip=clip, vae=vae, audio_vae=audio_vae,
        prompt=text, width=-(-w // _patch.PATCH) * _patch.PATCH,
        height=-(-h // _patch.PATCH) * _patch.PATCH, length=length,
        ref_image_size=info["ref_image_size"], ref_images=pics or None))[0]
    model = _result(_core_call(
        MiniMaxH3SigmaShift, "the sigma shift", model=model,
        shift_video=float(info["shift_video"]), shift_audio=float(info["shift_audio"])))[0]
    return _patch._sample_h3(model, positive, info["sampler_name"], info["scheduler"],
                             int(info["steps"]), 1.0, int(seed))


def spoken_plan(hs, key, info, start_s, end_s, change, tail=0):
    """word_fix.plan for a stretch of a stored clip: listens to it, moves the hole to word edges.
    -> (plan on the prompt's clock, seconds that clock is behind the clip)."""
    from . import hand_tie as _ht  # noqa: PLC0415
    if "song" not in info:
        raise ValueError(f"{TAG}: this film was made before a voice could be fixed. Queue it once: "
                         "cached hops are only read, not rendered again, and then it can be.")
    if info.get("song"):
        raise ValueError(f"{TAG}: this film's sound is your own audio file, so the voice stays as it is")
    n = int((hs.meta(key) or {})["frames"])
    wav, sr = hs.sound(key)
    wav = _patch._stereo(wav)
    near = (start_s - _patch.MAX_WINDOW / FPS / 2, end_s + _patch.MAX_WINDOW / FPS / 2)
    if info.get("take"):
        prompt, _hop, off, clip_s = _pp.take_text(info["take"], start_s, end_s, near, whole=True)
    else:
        prompt, off, clip_s = _pp.hop_text(info["prompt"]), 0.0, n / FPS
    heard = _wf.listen(wav, sr, start_s, end_s, _ht.hop_language(prompt), _wf.script_words(prompt, clip_s))
    if heard is not None:
        heard = [(w, a - off, b - off) for w, a, b in heard]
    limit = (-off, (last_second(n, tail) if tail else n / FPS) - off)
    p = _wf.plan(prompt, clip_s, heard, start_s - off, end_s - off, change, limit)
    p["edges"] = (p["a"], p["b"])       # the words' own edges: the marks the panel gets
    if heard is not None:
        a, b = _wf.dip(wav, sr, p["a"] + off) - off, _wf.dip(wav, sr, p["b"] + off) - off
        if b - a > 0.2:
            p["a"], p["b"] = max(limit[0], a), min(limit[1], b)
    p["heard"] = _wf.heard_in(heard, p["a"], p["b"]) if heard is not None else ""
    return p, off


def words_between(hs, key, info, start_s, end_s, tail=0):
    """For the panel: the line between the marks, to be corrected, and the marks on its edges."""
    p, off = spoken_plan(hs, key, info, start_s, end_s, "lips closed", tail)
    if not p["was"]:
        raise ValueError("I hear no words between the marks. Move them over the words, or type: "
                         "she says, \"...\"")
    return {"change": '"' + " ".join(p["was"]) + '"', "heard": p["heard"],
            "start_s": round(p["edges"][0] + off, 3), "end_s": round(p["edges"][1] + off, 3)}


def _said(p, off, aud, sr, at_s):
    """What the new version says in the hole. -> for the panel."""
    if p is None:
        return {}
    from . import hand_tie as _ht  # noqa: PLC0415
    wav = _patch._stereo(aud["waveform"])
    # the words' own edges: the cut can lie a little inside a neighbour, which is not ours to judge
    a, b = (t + off - at_s for t in p["edges"])
    got = _wf.listen(wav, sr, a, b, _ht.hop_language("".join(t for _f, t in p["script"][0])),
                     [w for r in p["script"][4] for w in r["words"] or []])
    want = " ".join(p["want"])
    if got is None:
        return {"want": want}
    said = _wf.heard_in(got, a, b)
    _patch._log(f"asked for {want!r}, heard {said!r}")
    return {"want": want, "said": said, "right": _wf.same(want, said)}


def _boxed(mode, box):
    """What the panel is told about the area: nothing when it was the whole frame."""
    whole = box[0] <= 0 and box[1] <= 0 and box[0] + box[2] >= 100 and box[1] + box[3] >= 100
    return {} if mode == "sound" or whole else {"box": [float(v) for v in box]}


def _try_in_take(hs, key, info, pics, model, clip, vae, audio_vae, *, start_s, end_s, change, seed,
                 mode, box, sample):
    """make_try on a sand_tie film: one finished entry, so any stretch can be redrawn, joins
    included. Only the window H3 is shown is loaded."""
    from . import latents as _latents  # noqa: PLC0415
    take = info["take"]
    n = int((hs.meta(key) or {})["frames"])
    voice, v_off = (spoken_plan(hs, key, info, start_s, end_s, change) if mode != "picture"
                    else (None, 0.0))
    if voice:
        start_s, end_s = voice["a"] + v_off, voice["b"] + v_off
    a, b = _patch.frame_range(n, start_s, end_s)
    f0, length = _patch.plan_window(n, a, b)
    f1 = min(n, f0 + length)
    images, wav, sr, lat = hs.clip(key, f0, f1)
    h, w = int(images.shape[1]), int(images.shape[2])
    s0 = int(round(f0 / FPS * sr))
    wav = _patch._stereo(wav)
    snd = wav[:, s0:int(round(f1 / FPS * sr))]
    parts = _latents.from_dict(lat) if lat is not None else None
    latents, l0, a0 = None, f0 // _patch.GRID * 5, 0
    if parts and len(parts) >= 2 and parts[0].ndim == 5 and parts[1].ndim == 4 and f1 - f0 == length:
        steps = round(length / FPS * _patch.AUDIO_HZ)
        a0 = min(int(round(f0 / FPS * _patch.AUDIO_HZ)), int(parts[1].shape[-1]) - steps)
        latents = (parts[0][:, :, l0:l0 + _patch.latent_len(length)].float().cpu(),
                   parts[1][..., a0:a0 + steps].float().cpu())
        # a sound latent is 25 ms, a window starts on any frame: cut the sound where the latent starts
        s0 = int(round(a0 / _patch.AUDIO_HZ * sr))
        snd = wav[:, s0:s0 + int(round((f1 - f0) / FPS * sr))]
    prompt, hop, off, clip_s = _pp.take_text(take, a / FPS, b / FPS, (f0 / FPS, f1 / FPS))
    if voice:
        text, notes = _wf.text(voice, (f0 / FPS - v_off, (f0 + length) / FPS - v_off)), list(voice["notes"])
    else:
        text, notes = _pp.build(prompt, change, start_s=a / FPS - off, end_s=b / FPS - off,
                                window_s=(f0 / FPS - off, (f0 + length) / FPS - off), clip_s=clip_s,
                                to_end=b == n)
    mine = {f"ref_image_{j + 1}": pics[f"ref_image_{i + 1}"] for j, i in enumerate(take[hop]["pics"])}
    fn = _sampler(info, text, mine, notes, model, clip, vae, audio_vae, w, h, length, seed, sample,
                  f"the film, {a / FPS:.2f}-{b / FPS:.2f} s (hop {hop + 1}'s pictures)", change)
    audio = {"waveform": snd[None], "sample_rate": int(sr)}
    img, aud, new, rep = _patch.patch_clip(
        images, audio, vae, audio_vae, fn, start_s=(a - f0) / FPS, end_s=(b - f0) / FPS, mode=mode,
        box=box, latents=latents)
    piece = None
    if latents is not None and "cached hop latent" in rep:
        v1, s1, lv, la = changed_latent(list(new["samples"].unbind())[:2], latents, 0, 0)
        piece = (v1, s1, lv + l0, la + a0)
    _fix.save_try(hs, key, (images, snd), (img, aud["waveform"]), sr, latent=piece, at=(f0, s0, n),
                  info={"change": str(change).strip(), "start_s": float(start_s),
                        "end_s": float(end_s), "seed": int(seed), "mode": mode,
                        **_boxed(mode, box), **_said(voice, v_off, aud, sr, s0 / sr)})
    return "\n".join([f"{TAG}: {a / FPS:.2f}-{b / FPS:.2f} s of the film; the times below count from "
                      f"{f0 / FPS:.2f} s", rep] + [f"note: {x}" for x in notes] + ["", text])


def window_prompt(info, frames, start_s, end_s):
    """(prompt, start, end, length) for the writer, on the clock the prompt uses."""
    if not info.get("take"):
        return _pp.hop_text(info["prompt"]), start_s, end_s, frames / FPS
    text, _hop, off, clip_s = _pp.take_text(info["take"], start_s, end_s,
                                            (start_s - _patch.CONTEXT / FPS, end_s + _patch.CONTEXT / FPS))
    return text, start_s - off, end_s - off, clip_s


def make_try(hs, key, model, clip, vae, audio_vae, *, start_s, end_s, change, seed, tail=0,
             mode="picture", box=FULL, sample=None):
    """Draw one attempt and store it. -> report. `sample(info, positive)` replaces the model in tests."""
    from . import latents as _latents  # noqa: PLC0415
    src = _fix.load_source(hs, key)
    if src is None:
        raise ValueError(f"{TAG}: this hop was rendered before fixes existed (or under hand_tie, "
                         "which cannot be fixed yet). Queue the film once: cached hops are "
                         "only read, not rendered again, and then it can be fixed.")
    info, pics = src
    take = info.get("take")
    if take:
        return _try_in_take(hs, key, info, pics, model, clip, vae, audio_vae, start_s=start_s,
                            end_s=end_s, change=change, seed=seed, mode=mode, box=box, sample=sample)
    images, wav, sr, lat = hs.get(key)
    n, h, w = (int(v) for v in images.shape[:3])
    if tail and float(end_s) > last_second(n, tail) + 1e-6:
        raise ValueError(f"{TAG}: the next hop was drawn from the end of this one, so a fix can run "
                         f"to {last_second(n, tail):.2f} s at most")
    parts = _latents.from_dict(lat) if lat is not None else None
    latents = ((parts[0].float().cpu(), parts[1].float().cpu())
               if parts and len(parts) >= 2 and parts[0].ndim == 5 and parts[1].ndim == 4 else None)
    voice, v_off = (spoken_plan(hs, key, info, start_s, end_s, change, tail) if mode != "picture"
                    else (None, 0.0))
    if voice:
        start_s, end_s = voice["a"], voice["b"]
    a, b = _patch.frame_range(n, start_s, end_s)
    f0, length = _patch.plan_window(n, a, b)
    if voice:
        text, notes = _wf.text(voice, (f0 / FPS, (f0 + length) / FPS)), list(voice["notes"])
    else:
        text, notes = _pp.build(_pp.hop_text(info["prompt"]), change, start_s=a / FPS, end_s=b / FPS,
                                window_s=(f0 / FPS, (f0 + length) / FPS), clip_s=n / FPS, to_end=b == n)
    fn = _sampler(info, text, pics, notes, model, clip, vae, audio_vae, w, h, length, seed, sample,
                  f"hop {key[:8]}, {a / FPS:.2f}-{b / FPS:.2f} s", change)
    audio = {"waveform": _patch._stereo(wav)[None], "sample_rate": int(sr)}
    img, aud, new, rep = _patch.patch_clip(images, audio, vae, audio_vae, fn, start_s=start_s,
                                           end_s=end_s, mode=mode, box=box, latents=latents)
    piece = None
    if latents is not None and "cached hop latent" in rep:
        v1, s1 = list(new["samples"].unbind())[:2]
        l0 = f0 // _patch.GRID * 5
        a0 = min(int(round(f0 / FPS * _patch.AUDIO_HZ)), int(latents[1].shape[-1]) - int(s1.shape[-1]))
        piece = changed_latent((v1, s1), latents, l0, a0)
    # the same channel layout as the stored sound, or every sample would count as changed
    before = audio["waveform"]
    head = _fix.save_try(hs, key, (images, before), (img, aud["waveform"]), sr, latent=piece,
                         info={"change": str(change).strip(), "start_s": float(start_s),
                               "end_s": float(end_s), "seed": int(seed), "mode": mode,
                               **_boxed(mode, box), **_said(voice, v_off, aud, sr, 0.0)})
    if tail and (head["b"] > n - int(tail) or head["e"] / head["sr"] > (n - int(tail)) / FPS + 1e-6):
        _fix.drop(hs, key)
        raise RuntimeError(f"{TAG}: the redrawn part reaches the next hop's opening; end it earlier")
    return "\n".join([rep] + [f"note: {x}" for x in notes] + ["", text])


def draft_video(hs, key):
    """The clip with this attempt in it, for ComfyUI's job list. A small temp file: the film
    itself is written by the chain node once the fix is kept."""
    import os  # noqa: PLC0415
    import time  # noqa: PLC0415
    import folder_paths  # noqa: PLC0415
    from . import strip as _strip  # noqa: PLC0415
    name = f"hop_fix_draft_{key[:8]}_{time.time_ns() // 1000000}.mp4"
    try:
        d = folder_paths.get_temp_directory()
        os.makedirs(d, exist_ok=True)
        if not _strip.build_fixed_clip(hs, key, os.path.join(d, name), with_try=True):
            return {}
    except Exception as e:  # noqa: BLE001 -- the attempt is stored; only its thumbnail is missing
        _patch._log(f"no draft video for the job list: {e!r}")
        return {}
    return {"images": [{"filename": name, "subfolder": "", "type": "temp"}], "animated": (True,)}


class HTCHopFix(io.ComfyNode):
    @classmethod
    def define_schema(cls):
        return io.Schema(
            node_id="HTCHopFix", display_name="HTC Hop Fix (queued by the Timeline)",
            category="HandTieClips", is_output_node=True, is_dev_only=True, not_idempotent=True,
            description="Runs when you press Fix it in the Timeline tab. Not meant to be placed by hand; "
                        "for a finished video file use HTC Patch.",
            inputs=[
                io.Model.Input("model"), io.Clip.Input("clip"), io.Vae.Input("vae"),
                io.Vae.Input("audio_vae"),
                io.String.Input("key", default=""),
                io.Float.Input("start_s", default=0.0, min=0.0, max=3600.0, step=0.01),
                io.Float.Input("end_s", default=1.0, min=0.0, max=3600.0, step=0.01),
                io.String.Input("change", default="", multiline=True),
                io.Int.Input("seed", default=0, min=0, max=0xffffffffffffffff),
                io.Int.Input("tail", default=0, min=0, max=200),
                io.Combo.Input("mode", options=list(_patch.MODES), default="picture"),
                # optional: a browser tab from before the box existed does not send them
                *[io.Float.Input(k, default=d, min=0.0, max=100.0, step=0.01, optional=True)
                  for k, d in zip(("box_x", "box_y", "box_w", "box_h"), FULL)],
            ], outputs=[])

    @classmethod
    def execute(cls, model, clip, vae, audio_vae, key, start_s, end_s, change, seed, tail=0,
                mode="picture", box_x=0.0, box_y=0.0, box_w=100.0, box_h=100.0):
        key = str(key or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{8,128}", key):
            raise ValueError(f"{TAG}: press Fix it in the Timeline tab; this node does not run by hand")
        from . import llm as _llm  # noqa: PLC0415
        note = _llm.free_for_render()
        if note:
            _patch._log(note)
        hs = find_store(key)
        if hs is None:
            raise ValueError(f"{TAG}: this hop is no longer in the cache. Queue the film again first.")
        rep = make_try(hs, key, model, clip, vae, audio_vae, start_s=start_s, end_s=end_s,
                       change=change, seed=seed, tail=int(tail), mode=mode,
                       box=(box_x, box_y, box_w, box_h))
        return io.NodeOutput(ui={"text": [rep], **draft_video(hs, key)})


NODE_CLASS_MAPPINGS = {"HTCHopFix": HTCHopFix}
NODE_DISPLAY_NAME_MAPPINGS = {"HTCHopFix": "HTC Hop Fix (queued by the Timeline)"}
