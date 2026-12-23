"""Native MiniMax H3 Ref2VA chain: several generates joined into one clip.

Hop 1 is a full Ref2VA generate and may carry an official six-field H3 prompt.
Hop 2+ is a *continuation*, not a second generate: a continuation beat with the
previous hop pinned in front of it.

The pin is the whole point. Hop 2+ slices the previous hop's sampler AV latent
through MiniMaxH3MotionContext, which keeps the join in the latent domain and
end-aligns the audio window. MiniMaxH3AddGuide on decoded pixels is the
fallback -- taken when Motion-Context is missing, or when the previous hop came
from the cache and so has no sampler latent to slice.

Authoring is `shot_plan` + `ref_plan`, both JSON strings, both edited by the DOM
panel in js/ and both the single source of truth. The legacy `prompt` widget
(optional --- / JSON blocks) still runs for `hop_script=verbatim`.
"""
from __future__ import annotations

import base64
import hashlib
import queue
import threading
import contextvars
import io as pyio
import json
import logging
import math
import os
import re
import uuid

import numpy as np
import torch
from comfy_api.latest import io

try:
    from server import PromptServer
except Exception:
    PromptServer = None

import comfy.model_management as mm
import comfy.samplers
import comfy.utils
from comfy_extras.nodes_audio import vae_decode_audio
from comfy_extras.nodes_custom_sampler import (
    BasicGuider,
    BasicScheduler,
    DisableNoise,
    ExtendIntermediateSigmas,
    KSamplerSelect,
    RandomNoise,
    SamplerCustomAdvanced,
    SplitSigmas,
)
try:
    from comfy_extras.nodes_minimax_h3 import (
        MiniMaxH3AddGuide,
        MiniMaxH3ReferenceToVideo,
        MiniMaxH3SigmaShift,
        align_frame_count,
    )
except ImportError as _exc:  # pragma: no cover - depends on the host build
    # The one failure a first-time installer is actually likely to hit. Left
    # bare it surfaces as "cannot import name 'MiniMaxH3AddGuide'", which says
    # nothing about what to do. The pack cannot work without these, so it still
    # refuses to load -- it just says why.
    raise ImportError(
        "Hand Tie Clips needs MiniMax H3 support in ComfyUI itself "
        "(comfy_extras/nodes_minimax_h3.py, ComfyUI PR #15439), v0.34.0 or "
        "newer -- MiniMaxH3AddGuide does not exist before that. Update "
        "ComfyUI, then restart. Original error: %s" % _exc
    ) from _exc
from nodes import VAEDecode

from . import directives as _d
from . import plan as _plan
from . import refmod as _refmod
from . import refs as _refs
from . import voice_sep as _voice_sep
from . import vit_cache as _vit_cache
from . import mc_tier_b as _mcb
from . import ht_v2 as _htv2
from . import hop_fix as _hop_fix
from . import store as _store
from . import cond_store as _cond_store
from . import sound_draft as _sound_draft
from . import media as _media
from . import tone as _tone
from . import sheet as _sheet
from . import music as _music
from . import latents as _latents
from . import stage_timer as _st
from . import audio_lock as _alock
from . import dialogue_lock as _dlg
from . import planner as _planner
from . import refine_blend as _rblend
from . import steering_dials as _sdials
from . import tiled_upsampler as _tu
from . import upsample_ic as _ic
from . import token_lora as _tl
from . import upscale_guide as _ug
from . import hear as _hear
from . import hand_tie as _ht
from . import ht_windows as _htw
from . import face_pass as _fp
from . import wtake as _wt
from . import take as _take
from . import qwen_view as _qv
# One definition, in refs.py -- routes.py publishes that copy to the editor, so
# a second constant here meant the node's slot count and the number the UI was
# told could drift apart.
from .refs import MAX_REF_IMAGES

FPS = 24
TAG = "HandTieClips"


def _detail(text, flush=True):  # noqa: ARG001 -- called like print
    """A line only wanted when something is being looked into: ComfyUI shows it when it is
    started with --verbose DEBUG."""
    logging.getLogger(TAG).log(15, text)



# quality=draft. Low enough to be genuinely fast, high enough that blocking,
# camera and whether a join lands are all still readable. Both values are in
# the cache key already, so a draft never overwrites the matching final.
DRAFT_RESOLUTION = "448p (0.34 MP)"
DRAFT_STEPS = 6

# H3's canvas rules, mirrored from comfy_extras/nodes_minimax_h3.py
# (CANVAS_MULTIPLE, MAX_PIXELS, adapt_canvas) so the two cannot drift silently.
# Core applies them to reference VIDEOS only -- adapt_canvas has exactly one
# call site and the generation canvas is not it. What core does with the size we
# hand it is `height // 16`, which means an off-grid canvas does not raise: it
# quietly builds a latent for a smaller frame than `master_imgs` was allocated
# for. Hence _fit_canvas below, and the assertion at the call site.
CANVAS_MULTIPLE = 32
CANVAS_AREA_CAP = 768 * 1344          # 1_032_192

# Ratio per aspect label, in dropdown order: widest landscape down to square,
# then the portraits back out. LABELS ARE PART OF THE SAVED-WORKFLOW FORMAT --
# a combo widget stores its value as a string, so renaming one resets that
# widget to the default on every graph that used it. The three 1.0.x labels
# below are therefore verbatim, spacing included.
ASPECTS = {
    "21:9 landscape": (21, 9),
    "16:9 landscape": (16, 9),
    "3:2 landscape": (3, 2),
    "4:3 landscape": (4, 3),
    "5:4 landscape": (5, 4),
    "1:1 square": (1, 1),
    "4:5 portrait": (4, 5),
    "3:4 portrait": (3, 4),
    "2:3 portrait": (2, 3),
    "9:16 portrait": (9, 16),
    "9:21 portrait": (9, 21),
}
DEFAULT_ASPECT = "16:9 landscape"

# Short edge per resolution label. H3 is a 768-short-edge model: core's
# adapt_canvas pins the short edge and derives the long one from the ratio,
# capping the area at 768*1344. It does NOT work from an area budget, and the
# distinction is not cosmetic -- 16:9 at the native tier is 1344x768, which an
# area formula asking for "0.98 megapixels" of 10^6 pixels never reaches.
#
# The MP figure in each label is that tier at 16:9, in MEBIpixels (1024*1024),
# which is where the number everyone quotes comes from: 1344*768 = 1_032_192,
# and 1_032_192 / 1_048_576 = 0.984. It is quoted because people search for it.
# It is exact for 16:9 only -- the same tier at 4:3 is 1024x768, which is
# 0.75 MP -- so the label names the tier and the parenthesis is a signpost, not
# a specification. tools/check_canvas.py asserts the 16:9 figure matches.
#
# Above native the ladder climbs in 0.1 MP steps to 2.0 MP. Those rungs are
# past what H3 was trained for; the area cap scales with the tier (_area_cap),
# so each is the native canvas grown, not a different shape. Their values are
# the short edge that lands 16:9 nearest the labelled area, which is why they
# are not the round number in the label -- the label names the edge you get.
RESOLUTIONS = {
    "1088p (2.0 MP)": 1081,
    "1056p (1.9 MP)": 1062,
    "1024p (1.8 MP)": 1044,
    "992p (1.7 MP)": 1007,
    "960p (1.6 MP)": 971,
    "960p (1.5 MP)": 952,
    "896p (1.4 MP)": 917,
    "864p (1.3 MP)": 880,
    "832p (1.2 MP)": 844,
    "800p (1.1 MP)": 808,
    "768p (0.98 MP)": 768,      # native
    "640p (0.70 MP)": 640,
    "576p (0.56 MP)": 576,
    "512p (0.44 MP)": 512,
    "448p (0.34 MP)": 448,
}
DEFAULT_RESOLUTION = "768p (0.98 MP)"

# The complete 1.0.x canvas table, pinned.
#
# Through 1.0.x this was five hand-authored resolution labels by three aspects.
# Those labels are off the dropdown now and no formula here reproduces them --
# they were never derived from the short edge, and half of them are not what an
# area budget gives either. So all fifteen are pinned verbatim rather than
# approximated, because width and height are in `chain_salt`: resolving them
# differently would re-render every chain a 1.0.x user has on disk AND change
# the pixels of a graph they already signed off.
#
# Nothing new can select one of these -- this exists only so an old saved
# workflow keeps rendering what it always rendered. tools/check_canvas.py
# asserts every entry against the table as it shipped.
LEGACY_CANVAS = {}
for _mp, _cells in {
    "0.2 MP": {"16:9 landscape": (608, 352), "9:16 portrait": (352, 608),
               "1:1 square": (448, 448)},
    "0.3 MP": {"16:9 landscape": (736, 416), "9:16 portrait": (416, 736),
               "1:1 square": (544, 544)},
    "0.5 MP": {"16:9 landscape": (960, 544), "9:16 portrait": (544, 960),
               "1:1 square": (704, 704)},
    "0.7 MP": {"16:9 landscape": (1120, 640), "9:16 portrait": (640, 1120),
               "1:1 square": (832, 832)},
    "1.0 MP": {"16:9 landscape": (1280, 736), "9:16 portrait": (736, 1280),
               "1:1 square": (992, 992)},
}.items():
    for _asp, _wh in _cells.items():
        LEGACY_CANVAS[(_mp, _asp)] = _wh
# The v1.1 pre-release labels. They shipped to nobody, but this repo's own
# workflows and any graph saved while v1.1 was in progress carry them, and they
# named the right tier under a wrong arithmetic. Alias rather than pin: these
# should resolve to the tier they were trying to describe, not to the sizes the
# area formula gave them.
LEGACY_ALIAS = {
    "0.98 MP": "768p (0.98 MP)",
    "0.75 MP": "640p (0.70 MP)",
    "0.60 MP": "576p (0.56 MP)",
    "0.45 MP": "512p (0.44 MP)",
    "0.30 MP": "448p (0.34 MP)",
}
DURATION_FRAMES = {
    # Every value satisfies align_frame_count (n % 17 == 5) at FPS 24: the
    # aligned count nearest the label. That grid is 17 f (0.71 s), so a label
    # can be up to ~0.35 s off the frames rendered. The five 1.x labels keep
    # the counts they always had, so saved graphs key the same.
    "5 s": 124, "6 s": 141, "7 s": 175, "8 s": 192, "9 s": 209,
    "10 s": 243, "11 s": 260, "12 s": 294, "13 s": 311, "14 s": 328,
    "15 s": 362, "16 s": 379, "17 s": 413, "18 s": 430, "19 s": 464,
    "20 s": 481, "21 s": 498, "22 s": 532, "23 s": 549, "24 s": 583,
    "25 s": 600, "26 s": 617, "27 s": 651, "28 s": 668, "29 s": 702,
    "30 s": 719,
}
OVERLAP_FRAMES = {
    "0.9 s": 22,
    "0.2 s": 5,
    "1.6 s": 39,
}
# MiniMaxH3MotionContext.apply takes `context_length` as a *string* combo and
# accepts only these values. Derived from OVERLAP_FRAMES so the two cannot
# drift: add an overlap without a matching context_length and the pin would
# silently clamp to 22 while the master trims the real value -- a misaligned
# seam with no error. _pin_continue logs and falls back instead.
MC_CONTEXT_LENGTHS = frozenset(str(v) for v in OVERLAP_FRAMES.values())


def _area_cap(short_edge):
    """Core's 768*1344 cap at native and below; grown with the tier above it,
    so a 2.0 MP rung caps 21:9 the way 768p does rather than at 0.98 MP."""
    return CANVAS_AREA_CAP * max(1.0, short_edge / 768.0) ** 2


def _fit_canvas(ratio, short_edge):
    """comfy_extras.nodes_minimax_h3.adapt_canvas, with the short edge a knob.

    Line for line the same arithmetic as core, which is the point: pin the short
    edge, derive the long edge from the ratio, scale down if the area cap is
    exceeded, round each axis to the nearest 32. Core hard-codes BASE_SHORT_EDGE
    = 768; this takes it as an argument so the draft tiers below native run the
    identical path rather than a second implementation that agrees with it only
    at one rung.

    v1.1 briefly derived both axes from a megapixel budget instead. That is a
    different algorithm wearing the same rounding, and it disagreed with core at
    EVERY aspect ratio -- 16:9 came out 1312x736 against core's 1344x768, and
    4:3 came out 1152x864 against 1024x768. The tell was in core's own docstring
    ("768-short-edge canvas with 768*1344 area cap") the whole time.
    """
    short = max(CANVAS_MULTIPLE, int(short_edge))
    if ratio >= 1.0:
        w, h = short * ratio, float(short)
    else:
        w, h = float(short), short / ratio
    cap = _area_cap(short)
    if w * h > cap:
        scale = math.sqrt(cap / (w * h))
        w, h = w * scale, h * scale
    m = CANVAS_MULTIPLE
    return (max(m, int(round(w / m)) * m), max(m, int(round(h / m)) * m))


def _canvas(resolution, aspect):
    """(width, height) for a resolution label and an aspect label.

    Three paths, in order. A 1.0.x label is pinned to the exact tuple it shipped
    with. A v1.1 pre-release label is aliased onto the tier it was trying to
    name. Anything current goes through core's arithmetic.

    An unreadable label is worth a line of output: before 1.1 this returned
    1280x736 for any unrecognised input and said nothing, so a typo in an
    API-driven graph rendered at the wrong size with no evidence anywhere.
    """
    res, asp = str(resolution), str(aspect)
    if (res, asp) in LEGACY_CANVAS:
        w, h = LEGACY_CANVAS[(res, asp)]
        print(f"[{TAG}] resolution {res!r} is a 1.0.x label: holding {w}x{h} so "
              f"this workflow keeps the pixels it was built with. Choose a "
              f"current resolution to move onto the 768p tier ladder.",
              flush=True)
        return w, h
    if res in LEGACY_ALIAS:
        moved = LEGACY_ALIAS[res]
        print(f"[{TAG}] resolution {res!r} was a v1.1 pre-release label and its "
              f"sizes were wrong; reading it as {moved!r}.", flush=True)
        res = moved
    ratio = ASPECTS.get(asp)
    if ratio is None:
        print(f"[{TAG}] unknown aspect {asp!r}; using {DEFAULT_ASPECT}",
              flush=True)
        ratio = ASPECTS[DEFAULT_ASPECT]
    short = RESOLUTIONS.get(res)
    if short is None:
        short = RESOLUTIONS[DEFAULT_RESOLUTION]
        print(f"[{TAG}] unknown resolution {resolution!r}; using "
              f"{DEFAULT_RESOLUTION}", flush=True)
    return _fit_canvas(ratio[0] / ratio[1], short)


def _duration_frames(duration):
    return int(DURATION_FRAMES.get(str(duration), 243))


def _overlap_frames(overlap):
    key = str(overlap)
    if key in OVERLAP_FRAMES:
        return OVERLAP_FRAMES[key]
    return int(overlap)

# Prompt phrasing rule: AFFIRMATIVE ONLY.
# Sampling runs through BasicGuider at cfg 1.0 with no negative branch, so every
# concept named in the prompt is additive and cannot be subtracted -- "Do not
# restart the scene" puts `restart` in front of the encoder. State what the shot
# IS doing, never what it must not do. Keep this rule when editing below.
CONTINUE_PREFIX = (
    "The clip opens on the action already in progress from the pinned frames. "
    "The same people continue from where the pinned frames leave off, in the same "
    "wardrobe, the same room, and the same lighting. "
    "After a brief hold, the action carries forward from its current point.\n\n"
)

ADVANCE_BEAT = (
    "The action already in progress carries forward from its current point."
)

MAX_REF_VIDEOS = 3


def _result(out):
    if hasattr(out, "args"):
        return out.args
    if isinstance(out, (tuple, list)):
        return tuple(out)
    return (out,)


def _vae_fingerprint(vae):
    """Identify the video VAE, so a hop decoded by one is not served to another.

    Cached hops are stored as DECODED frames, so the decoder is part of what a
    hop is. Without this, swapping the official H3 VAE for LynnReal's 26-block
    decoder on a cached chain served the first decoder's frames to the second
    run -- an A/B that compared a VAE with itself. The Motion-Context pin is a
    latent and was never affected; the AddGuide fallback and pin_to_qwen read
    decoded frames and were.

    The MODULE LAYOUT: every submodule's name and class. Never anything read
    off a weight. Weight values, and then even weight dtypes/shapes, read back
    differently once ComfyUI's dynamic VRAM loading had made the VAE resident,
    so one VAE keyed two ways on consecutive runs and every hop missed the
    cache (2026-10-01, twice). The 26- and 36-block decoders differ in layout.
    The result is pinned on the VAE object as well, so a session cannot drift.
    Known collision: two builds of identical layout (int8 vs fp16 of the same
    decoder, or two fine-tunes) key the same. A TensorRT VAE
    (ComfyUI-H3VAE_TRT) runs compiled .engine files, so its runners' engine
    paths, sizes and mtimes are keyed too.
    """
    if vae is None:
        return "none"
    pinned = getattr(vae, "_htc_vae_fp", None)
    if pinned:
        return pinned
    h = hashlib.sha256()
    inner = getattr(vae, "first_stage_model", vae)
    h.update(type(inner).__name__.encode())
    try:
        mods = [(n, type(m).__name__) for n, m in inner.named_modules()]
    except Exception:  # noqa: BLE001 -- key what we can rather than fail
        mods = []
    h.update(str(len(mods)).encode())
    for name, kind in mods:
        h.update(f"{name}:{kind};".encode())
    for runner in ("decoder_runner", "encoder_runner"):
        path = getattr(getattr(inner, runner, None), "model_path", None)
        if path:
            try:
                st = os.stat(path)
                h.update(f"{runner}:{os.path.basename(path)}:{st.st_size}:"
                         f"{int(st.st_mtime)}".encode())
            except OSError:
                h.update(f"{runner}:{path}".encode())
    fp = h.hexdigest()[:16]
    try:
        setattr(vae, "_htc_vae_fp", fp)
    except Exception:  # noqa: BLE001 -- an object that refuses attributes still keys
        pass
    return fp


def _weight_sample_bytes(p, n=4096):
    """Bytes of the first `n` stored values of parameter `p`, for the model
    fingerprint.

    A quantized parameter (comfy_kitchen `QuantizedTensor`, int8/fp8) is read
    from its stored data (`_qdata`), raw: slicing the wrapper dispatched a
    dequantize of the WHOLE weight per run, and where that raised, the
    fallback hashed the shape only -- so two int8 checkpoints of one
    architecture shared cache keys again. A plain tensor keeps its old reading
    (float32 bytes), so its keys do not move."""
    try:
        raw = getattr(p, "_qdata", None)
        if torch.is_tensor(raw):
            flat = raw.detach().reshape(-1)[:n].to("cpu").contiguous()
            return (f"q:{type(p).__name__}:{flat.dtype}:".encode()
                    + flat.view(torch.uint8).numpy().tobytes())
        flat = p.detach().reshape(-1)[:n]
        return flat.to("cpu").float().numpy().tobytes()
    except Exception:  # noqa: BLE001 -- cannot read it: shape only, marked
        return f"{tuple(p.shape)}?".encode()


def _model_fingerprint(model):
    """Identify the incoming MODEL by what has been patched onto it.

    The hop cache has to notice when a hop was rendered under a different LoRA
    stack or a different attention path, or it will happily serve frames that
    do not belong to the current graph -- silently wrong output, which is worse
    than no cache at all. When the patch nodes were a widget on this node the
    parsed plan went into the key directly; with them drawn upstream the only
    thing available is the ModelPatcher itself.

    Cheap and content-derived: the set of weight keys any LoRA touched plus the
    per-key strength scalars, and the scalar half of `transformer_options`,
    which is where the SLA and low-VRAM attention overrides land. Patch *values*
    are tensors and are deliberately not hashed.

    `patches_uuid` is not usable here: `ModelPatcher.add_patches` assigns a
    fresh `uuid4()` on every call, so it would change every run and bust the
    cache even when nothing about the graph moved.

    Known collision: two different LoRAs touching an identical key set at
    identical strengths fingerprint the same. Rare, and the alternative costs a
    full state-dict walk per run.
    """
    h = hashlib.sha256()

    # The base checkpoint itself. Everything below describes what was PATCHED
    # onto the model and nothing identified the model underneath it, so an int8
    # build and a bf16 build of the same architecture, under the same LoRA
    # stack at the same strengths and the same attention settings, produced
    # byte-identical hop keys -- and the cache served frames rendered under the
    # other checkpoint. `model_dtype()` is ModelPatcher's own accessor
    # (comfy/model_patcher.py); it returns None when the inner model has no
    # `get_dtype`, which is hashed as a value rather than skipped so "no dtype"
    # and "some dtype" cannot collide.
    #
    # Two *different* checkpoints of the same architecture and dtype (a stock
    # int8 and a merged int8) matched on all of that and shared cache keys
    # (12-01: the Singularity arm loaded the stock render). A sample of four
    # fixed weights tells them apart: 4096 values each, a few milliseconds.
    base = getattr(model, "model", None)
    try:
        base_dtype = model.model_dtype() if hasattr(model, "model_dtype") else None
    except Exception:  # noqa: BLE001 -- a patcher that cannot answer is still a key
        base_dtype = "?"
    h.update(f"base:{type(base).__name__}:{base_dtype}".encode())
    _dm = getattr(base, "diffusion_model", None)
    if _dm is not None:
        try:
            h.update(f":n{sum(p.numel() for p in _dm.parameters()):d}".encode())
        except Exception:  # noqa: BLE001
            h.update(b":n?")
        try:
            _named = list(_dm.named_parameters())
            for _k in sorted({0, len(_named) // 3, (2 * len(_named)) // 3,
                              len(_named) - 1} if _named else ()):
                _nm, _p = _named[_k]
                h.update(_nm.encode())
                h.update(_weight_sample_bytes(_p))
        except Exception:  # noqa: BLE001
            h.update(b":w?")

    patches = getattr(model, "patches", None) or {}
    for key in sorted(patches):
        h.update(str(key).encode())
        for entry in patches[key]:
            # (strength_patch, weights, strength_model, offset, function)
            try:
                h.update(f"{float(entry[0]):.6g}".encode())
                if len(entry) > 2 and isinstance(entry[2], (int, float)):
                    h.update(f"{float(entry[2]):.6g}".encode())
            except (TypeError, ValueError, IndexError):
                h.update(b"?")

    opts = getattr(model, "model_options", None) or {}
    transformer = opts.get("transformer_options") or {}

    def _closure_scalars(fn):
        """The scalar settings a callable closed over.

        H3-SLA-Attention installs its config by closure --
        `_make_override(state, float(sparsity_ratio), blkq, blkk,
        int(min_seq_len), bool(protect_audio))` -- so a callable rendered as
        `type(fn).__name__` hashes to the bare string "function" and SLA's
        settings vanish from the key. Changing sparsity 0.90 -> 0.50 then left
        the fingerprint unmoved and the cache served hops rendered under a
        different attention path.

        Scalars only, deliberately: the first cell is a mutable `state` dict the
        sampler counts into during the run, and hashing that would change the
        fingerprint on every queue and never hit the cache at all.
        """
        parts = [getattr(fn, "__qualname__", "") or getattr(fn, "__name__", "")]
        for cell in (getattr(fn, "__closure__", None) or ()):
            try:
                v = cell.cell_contents
            except ValueError:  # empty cell, e.g. a recursive closure
                parts.append("?")
                continue
            parts.append(repr(v)
                         if isinstance(v, (str, int, float, bool)) or v is None
                         else type(v).__name__)
        return "fn(" + ",".join(parts) + ")"

    def _object_scalars(obj):
        """Public scalar attributes of something that configures itself by
        instance rather than by closure.

        `_closure_scalars` digs settings out of a callable's cells, which is how
        H3-SLA-Attention carries its config. A node that installs a configured
        *object* instead -- `set_model_patch_replace(cache, "dit", "block_loop",
        0)` with an instance on it -- has no closure at all, and an instance
        inherits neither `__qualname__` nor `__name__` from its class, so it
        rendered as the bare constant "fn()" and every setting on it vanished
        from the key. Toggling such a node moved the fingerprint (a new key
        appears in `patches_replace`); changing its settings did not. That is
        the SLA bug one type away.

        Scalars only, for the same reason the closure walk is scalars only.
        Note the tradeoff this accepts: a scalar attribute the node mutates
        during a run makes the fingerprint move between runs and the cache stop
        hitting while that node is installed. That direction is deliberate --
        this pack treats serving frames from the wrong settings as worse than
        not serving them at all.
        """
        try:
            items = vars(obj).items()
        except TypeError:  # no __dict__ (slots, builtins) -- nothing to read
            return ""
        parts = [f"{k}={v!r}" for k, v in sorted(items, key=lambda kv: str(kv[0]))
                 if not str(k).startswith("_")
                 and (isinstance(v, (str, int, float, bool)) or v is None)]
        return "{" + ",".join(parts) + "}" if parts else ""

    def _callable_scalars(fn, depth=0):
        """Settings a callable carries, whichever way it carries them.

        There are four ways a node hands a configured callable to the model and
        all four have to reach the hash, because they are interchangeable from
        the installing node's point of view and indistinguishable from here:

          * a closure          -- cells               (`_closure_scalars`)
          * a configured instance -- its attributes   (`_object_scalars`)
          * a BOUND METHOD of a configured instance -- neither. `vars()` on a
            bound method proxies to the underlying *function's* `__dict__`,
            which is empty, so the instance's settings were invisible; only
            `__qualname__` survived. A node registering `self.forward` rather
            than `self` is the object case one attribute away.
          * a `functools.partial` -- neither either. It has no `__name__`, no
            `__qualname__`, no `__closure__`, and an empty `__dict__`, so it
            collapsed to the constant "fn()" exactly as a bare instance did.
            Everything it carries is in `func`, `args` and `keywords`.

        Depth-bounded because `partial` can wrap `partial`.
        """
        parts = [_closure_scalars(fn), _object_scalars(fn)]
        if depth <= 3:
            owner = getattr(fn, "__self__", None)
            if owner is not None:
                parts.append("@" + type(owner).__name__ + _object_scalars(owner))
            inner = getattr(fn, "func", None)
            if inner is not None and callable(inner):
                bound = ["<" + _callable_scalars(inner, depth + 1)]
                for a in (getattr(fn, "args", None) or ()):
                    bound.append(repr(a) if isinstance(a, (str, int, float, bool)) or a is None
                                 else type(a).__name__)
                kw = getattr(fn, "keywords", None) or {}
                for k in sorted(kw, key=str):
                    v = kw[k]
                    bound.append(f"{k}=" + (repr(v)
                                            if isinstance(v, (str, int, float, bool)) or v is None
                                            else type(v).__name__))
                parts.append(",".join(bound) + ">")
        return "".join(parts)

    def _scalars(obj, depth=0):
        """Only names and scalars -- tensors and mutable state are not stable."""
        if depth > 3:
            return "..."
        if isinstance(obj, dict):
            # sorted(obj, key=str), not sorted(map(str, obj)): stringifying the
            # keys first drops every non-str key from the hash, because the
            # `k in obj` guard then fails against the real key.
            return "{" + ",".join(
                f"{k}:{_scalars(obj[k], depth + 1)}" for k in sorted(obj, key=str)
            ) + "}"
        if isinstance(obj, (list, tuple)):
            return "[" + ",".join(_scalars(v, depth + 1) for v in obj) + "]"
        if isinstance(obj, (str, int, float, bool)) or obj is None:
            return repr(obj)
        if callable(obj):
            return _callable_scalars(obj)
        return type(obj).__name__ + _object_scalars(obj)

    h.update(_scalars(transformer).encode())
    return h.hexdigest()[:16]


def _parse_shots(text):
    text = (text or "").strip()
    if not text:
        raise ValueError(f"{TAG}: prompt is empty")
    # Only treat as JSON when the opening delimiter is followed by a JSON token
    # (quote, brace, bracket). Plain prompts starting with `[Shot 1]`,
    # `[reference generation]`, `[00:00]`, or `{tag}` are prose, not JSON.
    if re.match(r'^(?:\{\s*["}]|\[\s*["{\[\]])', text):
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise ValueError(f"{TAG}: prompt looks like JSON but does not parse ({e})") from e
        if isinstance(data, dict):
            shots = [str(p).strip() for p in data.get("prompts", []) if str(p).strip()]
        elif isinstance(data, list):
            shots = [str(p).strip() for p in data if str(p).strip()]
        else:
            shots = []
        if shots:
            return shots
    parts = [b.strip() for b in re.split(r"(?m)^---\s*$", text) if b.strip()]
    return parts or [text]


def _continue_prompt(block):
    """Wrap a verbatim-mode block as a continuation.

    Never rewrite the official summary task types here. This used to replace
    `[keyframe completion]` with `[video continuation + reference generation]`,
    which is what made hop 2 of chain_00030/00031 a new stills generate instead
    of a first-frame continue. Combine types with ` + `; never drop one that is
    already present.
    """
    text = (block or "").strip()
    if _d.is_full_h3_prompt(text):
        text = _d.flatten_official_continue(text)
    return CONTINUE_PREFIX + (text or ADVANCE_BEAT)


def _expand_shots(blocks, chains, hop_script="verbatim"):
    original = list(blocks)
    if len(blocks) > chains:
        print(f"[{TAG}] dropping {len(blocks) - chains} extra --- block(s)", flush=True)
        blocks = blocks[:chains]
    unique = len(original) if len(original) <= chains else chains
    while len(blocks) < chains:
        if hop_script == "next" and unique == 1:
            blocks.append("")
        else:
            blocks.append(blocks[-1])
    if hop_script == "next":
        return blocks, unique
    out = []
    for i, block in enumerate(blocks):
        wrap = i > 0 and (unique == 1 or i >= unique)
        out.append(_continue_prompt(block) if wrap else block)
    return out, unique


def _identity_lock(n_stills, live_picture, identity_ordinals=None, n_subjects=None):
    """Name the pictures that are people, and only those.

    `identity_ordinals` comes from the reference register, which is the only
    thing that knows a picture is a face rather than a room. Without it this
    falls back to "every wired still is an identity", which is what it always
    did and is right when nothing better is known -- but with a register wired
    that fallback tells the encoder a photograph of a kitchen has a face and a
    hairstyle to match exactly. At cfg 1.0 there is no negative branch, so that
    is additive noise on every hop.

    `n_subjects` drives number agreement, not the picture count: two
    photographs of one person is still one identity.
    """
    ords = (list(identity_ordinals) if identity_ordinals is not None
            else list(range(1, int(n_stills) + 1)))
    if not ords:
        # A register with no subject-bearing refs -- setting plates only. There
        # is no identity to lock, and _live_cite still cites the live frame.
        return ""
    pics = ", ".join(f"<Picture {i}>" for i in ords)
    count = int(n_subjects) if n_subjects is not None else len(ords)
    # Qwen3-VL is a language encoder, so number agreement is not cosmetic:
    # "<Picture 1> are the only identities" is what a single wired ref produced.
    if count == 1:
        line = (
            f"{pics} is the only identity. That face, bone structure, and hairstyle "
            "match the photograph exactly."
        ) if len(ords) == 1 else (
            f"{pics} are the same one person, and the only identity. That face, bone "
            "structure, and hairstyle match those photographs exactly."
        )
    else:
        line = (
            f"{pics} are the only identities. Each face, bone structure, and hairstyle "
            "matches its photograph exactly."
        )
    if live_picture and live_picture not in ords:
        who = ("that same person as they stand" if count == 1
               else "those same people as they stand")
        line += f" <Picture {live_picture}> shows {who} right now, mid-action."
    return line


def _refvid_cite(desc, ordinal=1):
    """One sentence saying what the author's reference clip is for.

    The clip has always gone in as <Video 1> with nothing anywhere in the prompt
    naming it -- the same uncited-reference problem the stills had on hops after
    the first, and the same consequence: a Ref2VA model handed footage and no
    reason for it tends to render the footage. `_live_cite` covers the PINNED
    tail, which is a different video and already explained.

    Empty desc returns "", so a workflow that does not fill the new field emits
    byte-identical prompts to 1.0.x. The wording is the author's; only the
    citation is ours.
    """
    text = str(desc or "").strip().rstrip(".")
    if not text:
        return ""
    return f"<Video {ordinal}> is a reference clip: {text}."


def _live_cite(live_picture, live_video):
    bits = []
    if live_picture:
        bits.append(
            f"<Picture {live_picture}> is the live frame at the start of this clip, "
            "already in progress from the pinned tail."
        )
    if live_video:
        bits.append(
            f"<Video {live_video}> is the pinned tail of the previous clip and the first "
            "moments of this generate. The motion continues at the speed it already has."
        )
    return " ".join(bits)


def _assemble_next(beat, live_picture=None, live_video=None,
                   n_stills=0,
                   identity_ordinals=None, n_subjects=None, tail=None,
                   continuity="", retention="", wardrobe=False, refvid="", cut=False):
    """Hop 2+ in `next` mode: user text is only the new beat.

    `cut` (the shot's join is hard_cut): the pinned frames are the last moment of
    the previous shot and the hop cuts away from them at once. A continuation is
    used for a cut so frame 0 is a real picture: a restart has none, and opened on
    the character sheet's portrait for 4-10 frames (measured 2026-11-04).
    The hold / live-frame sentences would fight the cut, so they are left out."""
    text = (beat or "").strip() or ADVANCE_BEAT
    cite = _live_cite(live_picture, live_video)
    lock = _identity_lock(n_stills, live_picture,
                          identity_ordinals=identity_ordinals,
                          n_subjects=n_subjects)
    solo = (n_subjects == 1) or (n_subjects is None and identity_ordinals is not None
                                 and len(identity_ordinals) == 1)
    whoever = "The same person holds" if solo else "The same people hold"
    if _d.is_full_h3_prompt(text):
        print(
            f"[{TAG}] hop 2+ full H3 block flattened to a continuation beat "
            "(a complete Ref2VA prompt on hop 2+ starts a new scene)",
            flush=True,
        )
        text = _d.flatten_official_continue(text) or ADVANCE_BEAT
    # No identity header on hop 2+ at all: register subject_prose is a
    # subject_definitions block, and putting one here made hop 2 a second
    # Ref2VA generate (chain_00033, the short drink beat). The call site passes
    # nothing, and there is no parameter to pass.
    # Labelled blocks lead, prose follows -- the same shape hop 1 gets from
    # subject_prose. Deliberately NOT folded into `inject`: that is space-joined
    # into a single paragraph, and retention_analysis is a multi-line block that
    # carries its own label. Only retention, never subject_definitions: a
    # <Subject N> introduced on hop 4 has no antecedent in its own encode, which
    # is the dangling-token defect the call site documents.
    ret_block = str(retention or "").strip()
    ret_block = (ret_block + "\n\n") if ret_block else ""
    # Order: who the pictures are, then what stays the same, then which
    # frame is live. `continuity` carries no ordinals, so it is safe on a
    # pin-only hop where `lock` is deliberately empty.
    inject = " ".join(p for p in (lock, str(continuity or "").strip(),
                                  str(refvid or "").strip(), cite) if p)
    inject = (inject + "\n\n") if inject else "\n"
    # Pin-only hops have no identity photographs. Naming them (chain_00034)
    # sent the encoder back to the face/outfit stills — commercial kitchen,
    # grey shirt, no apron.
    # The closer used to end on "still underway" unconditionally, which made it
    # the last sentence of the prompt and so overrode the shot's own `tail`
    # directive -- `settle` and `hold` were unreachable on hop 2+. On the final
    # hop nothing absorbs that instruction and the model invents late action to
    # satisfy it (observed: a line of dialogue in the last second of a 3-hop
    # chain, and the ~23 s spike noted in CLAUDE.md). Each variant below still
    # ends on the clip's terminal *state*, never on the photographs, so the
    # ordering rule documented at the return is preserved.
    terminal = {
        "settle": "and that action eases to a rest and stays there through the "
                  "final frames.",
        "hold": "and the final position holds steady through the last moments.",
    }.get(str(tail or "").strip(), "and that action is still underway as the clip ends.")

    # "Clothing follows the live frame" and a wardrobe plate scheduled onto this
    # hop are contradictory instructions, and at cfg 1.0 both are additive --
    # there is no negative branch to resolve them, so the encoder gets each with
    # equal weight. When a `partially_copy` still is actually here, it wins;
    # otherwise the live frame does, exactly as before.
    clothing = (
        "Clothing follows the wardrobe photograph, worn on the body as it "
        "already stands. " if wardrobe else
        "Clothing follows whatever is already on them in the live frame. "
    )
    if lock:
        hold = (
            f"{whoever} their current pose, room, lighting, and camera side, "
            "and the shot continues from exactly there. "
        )
        closer = (
            "Faces and hair follow the identity photographs. "
            f"{clothing}"
            "After a brief hold on the incoming action, the shot advances "
            f"through what the next-beat describes, {terminal}"
        )
    else:
        hold = (
            "The incoming frame holds the current pose, room, lighting, and "
            "camera side, and the shot continues from exactly there. "
        )
        closer = (
            (f"{clothing}Room and lighting stay as they are in the live frame. "
             if wardrobe else
             "Wardrobe, room, and lighting stay as they are in the live frame. ")
            + "After a brief hold on the incoming action, the shot advances "
            + f"through what the next-beat describes, {terminal}"
        )
    # Official field names on hop 2+ start a new Ref2VA generate
    # (chain_00030..00034). One paragraph: airlock, then the beat.
    text = re.sub(
        r"(?m)^(overall_soundscape|non_diegetic_music):\s*", "", text).strip()
    if cut:
        faces = "Faces and hair follow the identity photographs. " if lock else ""
        return (
            f"{ret_block}"
            "The clip opens on the pinned frames, the last moment of the previous "
            "shot, and cuts away from them at once. "
            f"{inject}"
            "What happens next:\n"
            f"{text}\n\n"
            f"{faces}"
            "Clothing, room and lighting follow the next-beat. After the cut, the "
            f"shot advances through what the next-beat describes, {terminal}"
        )
    return (
        f"{ret_block}"
        "The clip opens already in progress from the pinned frames. "
        "The incoming arrangement holds for a short beat -- breath, a weight "
        "shift, an eyeline -- and only then the next action begins. "
        f"{hold}"
        f"{inject}"
        "What happens next:\n"
        f"{text}\n\n"
        # Ordering rule: the prompt must END on ongoing motion, never on the
        # photographs. The final sentence governs the terminal state of the clip,
        # and when the beat action finishes before the frames run out the model
        # renders whatever the prompt last pointed it at. Ending on "follow the
        # identity photographs" made the tail settle onto the reference image --
        # observed as the last ~3s of a 3-hop chain cutting to the ref still.
        # Hops 1..N-1 hide this because the pin consumes their tail; the final
        # hop has no successor, so its drift is what you see.
        f"{closer}"
    )


def _attach_pin_to_qwen(pin_mode, hop_images, hop_videos, last_frame, pin_clip):
    """AddGuide is invisible to Qwen. Optionally put the incoming state in ref slots.

    The live frame is <Picture 1>. Identity stills shift up. Appending it after
    the stills (chain_00034) made the pin Picture 4 against a commercial-kitchen
    face and outfit as Pictures 1–2; hop 2 hard-cut and dropped the apron.
    """
    images = dict(hop_images or {})
    videos = dict(hop_videos or {})
    live_p = live_v = None
    if pin_mode in ("last frame", "both") and last_frame is not None:
        used = len(images)
        if used >= MAX_REF_IMAGES:
            print(f"[{TAG}] pin_to_qwen last frame skipped: already {MAX_REF_IMAGES} stills",
                  flush=True)
        else:
            # Insertion order IS Picture order (core walks .values()).
            # Put the live frame in the dict first or it becomes the last picture.
            ordered = {"ref_image_1": last_frame[:1].contiguous()}
            for key, tensor in images.items():
                n = int(str(key).rsplit("_", 1)[-1])
                ordered[f"ref_image_{n + 1}"] = tensor
            images = ordered
            live_p = 1
            extra = f", {used} still(s) -> Picture 2+" if used else ""
            print(f"[{TAG}] Qwen last frame -> <Picture 1>{extra}", flush=True)
    if pin_mode in ("pin clip", "both") and pin_clip is not None:
        if pin_clip.shape[0] < 5:
            print(f"[{TAG}] pin clip too short for a video ref "
                  f"({int(pin_clip.shape[0])}f)", flush=True)
        elif len(videos) >= MAX_REF_VIDEOS:
            print(f"[{TAG}] pin_to_qwen pin clip skipped: already {MAX_REF_VIDEOS} videos",
                  flush=True)
        else:
            live_v = len(videos) + 1
            videos[f"ref_video_{live_v}"] = pin_clip.contiguous()
            print(
                f"[{TAG}] Qwen pin clip -> <Video {live_v}> "
                f"({int(pin_clip.shape[0])}f, no soundtrack — voice stays <Audio 1>)",
                flush=True,
            )
    return images, live_p, videos, live_v


def _latent_cpu(lat):
    """Keep the previous hop's sampler output off GPU between hops."""
    if not isinstance(lat, dict) or "samples" not in lat:
        return lat
    out = dict(lat)
    samples = lat["samples"]
    try:
        out["samples"] = samples.cpu()
    except Exception as e:
        # Falling back to the GPU tensor is correct -- the pin still works --
        # but it is also a per-hop VRAM leak, so it must not be silent.
        print(f"[{TAG}] could not move the hop latent to CPU ({e!r}); "
              f"keeping it on device", flush=True)
        out["samples"] = samples
    for _k in ("_vae_prefix", "noise_mask"):
        if _k in out and hasattr(out[_k], "cpu"):
            try:
                out[_k] = out[_k].cpu()
            except Exception:
                pass
    return out


def _cond_cpu(cond, keep_refs=False):
    """Move conditioning tensors (`emb`, `minimax_keyframes`, optional `minimax_refs`)
    to CPU so per-hop conditioning kept in `upsample_hops` never holds GPU VRAM."""
    if not cond:
        return cond
    out = []
    for emb, extra in cond:
        emb_c = emb.detach().cpu() if hasattr(emb, "cpu") else emb
        d = dict(extra) if isinstance(extra, dict) else {}
        if not keep_refs:
            d.pop("minimax_refs", None)
        elif d.get("minimax_refs"):
            refs_c = []
            for blk in d["minimax_refs"]:
                b = dict(blk)
                for tk in ("latent", "audio_latent"):
                    if tk in b and hasattr(b[tk], "cpu"):
                        b[tk] = b[tk].detach().cpu()
                refs_c.append(b)
            d["minimax_refs"] = refs_c
        if d.get("minimax_keyframes"):
            kfs_c = []
            for kf in d["minimax_keyframes"]:
                k = dict(kf)
                for tk in ("latent", "audio_latent"):
                    if tk in k and hasattr(k[tk], "cpu"):
                        k[tk] = k[tk].detach().cpu()
                kfs_c.append(k)
            d["minimax_keyframes"] = kfs_c
        out.append([emb_c, d])
    return out


class _HTCMotionContext:
    """Built-in latent-to-latent motion & audio pin on ComfyUI Core's `minimax_keyframes` contract.

    Slices the trailing `context_length` video tokens (`5, 22, 39, 56` frames ->
    `2, 7, 12, 17` latent steps) and end-aligned `audio_context_length` audio
    tokens directly from `context_latent`, placing them as native Core
    `minimax_keyframes` dicts at `resolved_frame_index`. Credit to NikoDemon80
    (`ComfyUI-H3-Motion-Context`) for the latent-slice + end-aligned audio
    timeline design; built in here so the chain has zero external node
    dependency and cannot be broken by upstream registry or signature changes.
    """

    def apply(self, conditioning, vae, latent, context_length,
              audio_context_length=24, context_frames=None,
              context_latent=None, audio_vae=None, context_audio=None):
        if context_latent is None:
            return (conditioning, 0)
        n = int(context_length)
        t_parts = _latents.from_dict(latent)
        s_parts = _latents.from_dict(context_latent)
        if not t_parts or not s_parts or len(s_parts) < 2:
            raise ValueError(f"{TAG}: context_latent must be a MiniMax H3 AV latent pair")
        v_tgt = _stream_5d(t_parts[0])
        v_src = _stream_5d(s_parts[0])
        a_src = _stream_audio(s_parts[1])
        tgt_t, tgt_h, tgt_w = int(v_tgt.shape[2]), int(v_tgt.shape[3]), int(v_tgt.shape[4])
        src_t, src_h, src_w = int(v_src.shape[2]), int(v_src.shape[3]), int(v_src.shape[4])
        if (src_h, src_w) != (tgt_h, tgt_w):
            raise ValueError(
                f"{TAG}: context_latent is {src_w * 16}x{src_h * 16} but this "
                f"clip is {tgt_w * 16}x{tgt_h * 16}")
        if int(v_src.shape[1]) != int(v_tgt.shape[1]):
            raise ValueError(
                f"{TAG}: context_latent has {int(v_src.shape[1])} channels, "
                f"expected {int(v_tgt.shape[1])}")
        v_steps = _rblend.whole_steps_for_frames(n)
        if v_steps is None or v_steps > src_t:
            raise ValueError(f"{TAG}: invalid context_length={n} for {src_t} latent steps")
        start = src_t - v_steps
        if start % 5 != 0:
            raise RuntimeError(
                f"{TAG}: {v_steps}-step tail of {src_t}-step latent starts at "
                f"phase {start % 5}, expected 0")
        fpt = (1, 4, 4, 4, 4)
        tgt_frames = sum(fpt[k % 5] for k in range(tgt_t))
        if n >= tgt_frames:
            raise ValueError(f"{TAG}: cannot pin {n} frames into a {tgt_frames}-frame clip")
        keyframes = []
        pos = 0
        for k in range(v_steps):
            keyframes.append({
                "resolved_frame_index": pos,
                "latent": v_src[:1, :, start + k:start + k + 1].clone(),
            })
            pos += fpt[k % 5]

        total_a = int(a_src.shape[-1])
        src_frames = sum(fpt[k % 5] for k in range(src_t))
        frame_rescale = 5.0 / 3.0
        overhang = total_a - frame_rescale * src_frames
        if not (-0.5 < overhang < 0.5):
            overhang = 0.0
        a_frames = int(audio_context_length) or n
        rt = min(total_a, int(round(a_frames / float(FPS) * 40.0)))
        if rt < 1:
            raise ValueError(f"{TAG}: audio window is empty")
        audio_tail = a_src[:1, ..., total_a - rt:].clone()
        end_frame = float(n) + overhang / frame_rescale
        end_coord = round(frame_rescale * end_frame)
        end_frame = end_coord / frame_rescale
        audio_kf = {
            "resolved_frame_index": end_frame - rt / frame_rescale,
            "audio_latent": audio_tail,
        }

        out = []
        for emb, extra in conditioning:
            d = dict(extra)
            kept = []
            for kf in (d.get("minimax_keyframes") or ()):
                p = kf.get("resolved_frame_index", 0)
                if p >= tgt_frames:
                    raise ValueError(
                        f"{TAG}: keyframe at frame {p} exceeds clip length {tgt_frames}")
                if p < n:
                    continue
                kept.append(dict(kf))
            d["minimax_keyframes"] = kept + keyframes + [audio_kf]
            out.append([emb, d])
        return (out, n)


def _motion_context_cls():
    """Built-in `_HTCMotionContext` (no external custom-node dependency)."""
    return _HTCMotionContext


def _latent_parts(x):
    """-> list of component tensors, or None. See latents.parts for the why."""
    return _latents.parts(x)


def _rebuild_latent_samples(x, parts):
    """Put conditioned components back into the container they came from."""
    return _latents.rebuild(x, parts)


def _condition_pin_latent(lat, anchor, mode="off", noise=0.0, seed=0):
    """Anti-ratchet preprocessing for the latent handed to Motion-Context.

    MiniMaxH3MotionContext.apply() takes `context_latent` as-is and exposes no
    hook, so every lever has to be applied to the latent before it goes in.

    Two rescale modes, and the difference between them is the whole point.

    `sigma` rescales the pin so its standard deviation matches the anchor hop's.
    This is the original lever and **it is measurably the wrong statistic.** On
    a 3-hop chain the pin's total sigma FELL (1.0414 -> 1.0289) while the
    picture's mid-band energy climbed 8% and its high-band fraction rose 1.6%.
    Matching sigma there scales the whole latent UP by 1.2%, lifting a high
    band that was already too hot. Kept because it is what shipped, and old
    workflows say "on".

    `band` splits each spatial component into low and high and rescales only the
    high part, so the *ratio* between them returns to the anchor hop's. That
    ratio is what the ratchet actually moves. Still a scalar per band, so it
    moves no structure and cannot blur or invent detail -- the property that
    made `sigma` safe to run blind, kept.

    `noise` mixes in a seeded perturbation, attacking the same ratchet from the
    other side; measured gains reverse above 0.10, hence the widget cap.

    **Per component, not per latent** (fixed 2026-08-27). Video and audio are
    two tensors in one NestedTensor and their statistics drift independently, so
    each carries its own anchor. Before this, `.std()` raised on the nested
    object and every lever was dead -- announced once per hop as `pin
    conditioning skipped`, which read as routine noise.

    Returns `(latent, anchor)` where `anchor` is a list, one dict per component
    -- the first pinned hop establishes what later hops are matched against.
    Every lever defaults off, in which case the latent is returned untouched.
    """
    if not isinstance(lat, dict) or "samples" not in lat:
        return lat, anchor
    x = lat["samples"]
    parts = _latent_parts(x)
    if parts is None:
        print(f"[{TAG}] pin conditioning skipped: unrecognised latent "
              f"({type(x).__name__})", flush=True)
        return lat, anchor
    mode = str(mode)
    if mode == "on":                       # pre-2026-09-01 workflows
        mode = "sigma"
    try:
        cur = []
        for t in parts:
            sig = float(t.float().std())
            cur.append({"sigma": sig, "ratio": _latents.band_ratio(t)})
    except Exception as e:  # noqa: BLE001
        print(f"[{TAG}] pin conditioning skipped ({e!r})", flush=True)
        return lat, anchor
    if not all(c["sigma"] == c["sigma"] and c["sigma"] for c in cur):
        return lat, anchor                 # zero or NaN in any stream
    if anchor is None:
        anchor = cur
    if len(anchor) != len(cur):
        # Stream count changed mid-chain. Nothing sensible to match against.
        print(f"[{TAG}] pin conditioning skipped: latent has {len(cur)} "
              f"component(s), anchor has {len(anchor)}", flush=True)
        return lat, anchor

    # Always report the drift, even with every lever off. This is the number
    # that says whether a lever is needed and whether one worked, and it costs
    # nothing to read -- the alternative is inferring it from the master after
    # a decode, which is how the wrong statistic went unnoticed for a release.
    for i, (c, a) in enumerate(zip(cur, anchor)):
        if c["ratio"] is not None and a["ratio"]:
            _detail(f"[{TAG}] pin drift[{i}]: sigma {c['sigma']:.4f} "
                  f"(x{c['sigma'] / a['sigma']:.4f} vs anchor)  "
                  f"high-band fraction {c['ratio']:.4f} "
                  f"(x{c['ratio'] / a['ratio']:.4f})", flush=True)

    if mode not in ("sigma", "band") and noise <= 0.0:
        return lat, anchor

    out_parts, notes = [], []
    for idx, (t, c, a) in enumerate(zip(parts, cur, anchor)):
        o = t
        if mode == "sigma":
            scale = a["sigma"] / c["sigma"]
            o = o * scale
            notes.append(f"sigma[{idx}] x{scale:.4f}")
        elif mode == "band":
            o, k = _latents.match_band(o, a["ratio"])
            if k is None:
                # An audio component has no bands; leaving it alone is correct,
                # not a fallback -- `sigma` on it would be a different lever
                # applied silently under this one's name.
                notes.append(f"band[{idx}] skipped (no spatial extent)")
            else:
                notes.append(f"band[{idx}] hi x{k:.4f} "
                             f"(fraction {c['ratio']:.4f} -> {a['ratio']:.4f})")
        if noise > 0.0:
            # Per component: `.shape` on the nested object reports only the
            # first component's shape, so one draw for the whole latent would
            # size its noise to the video and broadcast that onto the audio.
            g = torch.Generator(device="cpu").manual_seed((int(seed) + idx) & 0x7FFFFFFF)
            n = torch.randn(o.shape, generator=g, dtype=torch.float32)
            o = o + n.to(dtype=o.dtype, device=o.device) * (float(noise) * a["sigma"])
            notes.append(f"noise[{idx}] {float(noise):.3f}")
        out_parts.append(o)
    if notes:
        print(f"[{TAG}] pin conditioning: " + ", ".join(notes), flush=True)
    new = dict(lat)
    new["samples"] = _rebuild_latent_samples(x, out_parts)
    return new, anchor


def _core_call(node_cls, what, **kw):
    """Call a Core node by keyword, and fail readably when Core has moved.

    This pack is installed beside whatever ComfyUI the user already has, so
    Core's signature is an external interface it does not control. Passing
    arguments positionally made that fragile in a way that surfaced as a
    baffling error on someone else's machine -- "got multiple values for
    argument 'ref_image_size'" on hop 1, with nothing in the message to
    suggest a version mismatch.

    Keywords fix the misbinding. This adds the other half: if the installed
    Core does not accept an argument this pack passes, say which node, which
    argument, and what that Core actually takes, so the report names the
    problem instead of a traceback.
    """
    if getattr(node_cls, "__name__", "") == "MiniMaxH3ReferenceToVideo":
        if kw.get("ref_images"):
            # Every reference encode passes here: Qwen gets its planned views.
            kw["clip"] = _qv.wrap(kw.get("clip"), kw["ref_images"])
        for _vk in ("vae", "audio_vae"):
            _v = kw.get(_vk)
            _w = getattr(_v, "_for_ref2va", None)
            if callable(_w):
                kw[_vk] = _w(kw)
    try:
        with _st.stage(f"{getattr(node_cls, '__name__', 'node')}: {what}"):
            return node_cls.execute(**kw)
    except TypeError as e:
        import inspect
        try:
            params = [p for p in inspect.signature(node_cls.execute).parameters
                      if p not in ("cls", "self")]
        except (TypeError, ValueError):
            params = None
        raise RuntimeError(
            f"{TAG}: this ComfyUI's {node_cls.__name__} does not accept the "
            f"arguments this pack passes for {what} ({e}). "
            + (f"Its signature takes: {', '.join(params)}. " if params else "")
            + f"This pack passes: {', '.join(sorted(kw))}. "
            "That is a ComfyUI/pack version mismatch -- update ComfyUI, or "
            "report these two lists."
        ) from e


class _EncodeCache:
    """Per-run memoizing wrapper around a VAE for MiniMaxH3ReferenceToVideo.

    Core's MiniMaxH3ReferenceToVideo calls `.encode(x)` on every hop for the
    same @ref stills, clips and voices. Keying on `(id(inner), shape, dtype,
    sha1(bytes))` skips redundant VAE loads and encodes after the first miss
    while returning an identical tensor on the original result's device/dtype.
    """

    def __init__(self, inner):
        self._inner = inner
        self._cache = {}
        self.hits = 0
        self.misses = 0
        self._refmod_mode = None
        self._refmod_img_ids = None
        self._refmod_vid_ids = None
        self._refmod_aud_ids = None

    def _for_ref2va(self, kw):
        if self._refmod_mode == "vis" and (self._refmod_img_ids or self._refmod_vid_ids):
            flags = (
                [id(t) in (self._refmod_img_ids or ()) for t in (kw.get("ref_images") or {}).values() if t is not None]
                + [id(t) in (self._refmod_vid_ids or ()) for t in (kw.get("ref_videos") or {}).values() if t is not None]
            )
            if any(flags):
                return _SkipRefModEncode(self, flags, (1, 24, 1, 2, 2))
        elif self._refmod_mode == "aud" and self._refmod_aud_ids:
            flags = []
            va = kw.get("ref_video_audios") or {}
            for k, vf in (kw.get("ref_videos") or {}).items():
                if vf is None:
                    continue
                if va.get("ref_video_audio_" + str(k).rsplit("_", 1)[-1]) is not None:
                    flags.append(False)
            for a in (kw.get("ref_audios") or {}).values():
                if a is not None:
                    flags.append(id(a) in self._refmod_aud_ids)
            if any(flags):
                return _SkipRefModEncode(self, flags, (1, 32, 2, 1))
        return self

    @staticmethod
    def _key(inner_id, x):
        c = x.detach().cpu().contiguous().reshape(-1)
        digest = hashlib.sha1(memoryview(c.view(torch.uint8).numpy())).hexdigest()
        return (inner_id, tuple(x.shape), str(x.dtype), digest)

    def has_cached(self, x):
        return self._key(id(self._inner), x) in self._cache

    def encode(self, x):
        k = self._key(id(self._inner), x)
        hit = self._cache.get(k)
        if hit is not None:
            self.hits += 1
            saved, dev, dt = hit
            return saved.to(device=dev, dtype=dt).clone()
        self.misses += 1
        out = self._inner.encode(x)
        self._cache[k] = (out.detach().cpu().clone(), out.device, out.dtype)
        return out

    def __getattr__(self, name):
        return getattr(self._inner, name)


class _SkipRefModEncode:
    """Wrap a VAE/AudioVAE for MiniMaxH3ReferenceToVideo so pre-encoded RefMod
    slots return a zero-cost CPU placeholder instead of staging and running the
    VAE on GPU only for `refmod.splice_blocks()` to discard the result.
    """

    def __init__(self, inner, skip_flags, dummy_shape):
        self._inner = inner
        self._skip_flags = list(skip_flags)
        self._dummy_shape = dummy_shape
        self._idx = 0

    def encode(self, x):
        i = self._idx
        self._idx += 1
        if i < len(self._skip_flags) and self._skip_flags[i]:
            return torch.zeros(self._dummy_shape, dtype=torch.float32)
        return self._inner.encode(x)

    def __getattr__(self, name):
        return getattr(self._inner, name)


_QWEN_COND_CACHE = {}
# Least recently used goes first: a hit moves its entry to the back. 4, not more:
# each entry holds the encode plus the reference latents in system RAM, next to
# two ~30 GB models that already compete for it.
_QWEN_COND_CACHE_MAX = 4


def _clip_fingerprint(clip):
    """The text encoder as content: `_model_fingerprint` of its patcher (class,
    dtype, LoRA keys and strengths) plus its parameter count and tokenizer
    class, so a different Qwen build or a CLIP LoRA misses the disk cache."""
    patcher = getattr(clip, "patcher", None)
    if patcher is None:
        return None
    try:
        n = sum(p.numel() for p in patcher.model.parameters())
    except Exception:  # noqa: BLE001
        n = "?"
    return (f"{_model_fingerprint(patcher)}:{n}:"
            f"{type(getattr(clip, 'cond_stage_model', None)).__name__}:"
            f"{type(getattr(clip, 'tokenizer', None)).__name__}")


def _qwen_disk_key(qk, node_cls, clip, ref_vae, ref_audio_vae):
    """The memory key without its object ids (`_qwen_cond_key` elements 0-4),
    plus content fingerprints for the encoder, both VAEs and core's node file."""
    if qk is None or not _cond_store.DISK_COND_CACHE:
        return None
    try:
        clip_fp = _clip_fingerprint(clip)
        if clip_fp is None:
            return None
        vfp = (_vae_fingerprint(getattr(ref_vae, "_inner", ref_vae)) if qk[3] else "none")
        afp = (_vae_fingerprint(getattr(ref_audio_vae, "_inner", ref_audio_vae))
               if qk[4] else "none")
        return _cond_store.disk_key(qk[5:], clip_fp, vfp, afp, _cond_store.core_hash(node_cls))
    except Exception as e:  # noqa: BLE001 -- no key = no disk cache, never a failed run
        print(f"[{TAG}] cond disk cache off for this hop ({e})", flush=True)
        return None


def _qwen_cache_lookup(qk, disk_key_fn):
    """-> ((cond, latent), "memory"|"disk") or (None, None)."""
    if qk is None:
        return None, None
    hit = _QWEN_COND_CACHE.get(qk)
    if hit is not None:
        _QWEN_COND_CACHE[qk] = _QWEN_COND_CACHE.pop(qk)   # most recently used
        return hit, "memory"
    dk = disk_key_fn()
    if dk:
        with _st.stage("cond disk cache read"):
            got = _cond_store.get(dk)
        if got is not None:
            _qwen_cache_store(qk, got[0], got[1], None)
            return _QWEN_COND_CACHE.get(qk, got), "disk"
    return None, None


def _qwen_cache_store(qk, c, lat, disk_key_fn):
    """Keep an encode in memory (LRU) and, with a disk key, on disk."""
    if qk is None:
        return
    entry = (_cond_cpu(c, keep_refs=True), _clone_lat_copy(lat))
    if qk not in _QWEN_COND_CACHE and len(_QWEN_COND_CACHE) >= _QWEN_COND_CACHE_MAX:
        _QWEN_COND_CACHE.pop(next(iter(_QWEN_COND_CACHE)), None)
    _QWEN_COND_CACHE.pop(qk, None)
    _QWEN_COND_CACHE[qk] = entry
    dk = disk_key_fn() if disk_key_fn is not None else None
    if dk:
        with _st.stage("cond disk cache write"):
            _cond_store.put(dk, entry[0], entry[1])


def _clone_lat_copy(lat):
    if not isinstance(lat, dict) or "samples" not in lat:
        return lat
    out = dict(lat)
    s = lat["samples"]
    try:
        import comfy.nested_tensor as nt  # noqa: PLC0415
        if hasattr(s, "unbind"):
            out["samples"] = nt.NestedTensor([t.detach().cpu().clone() for t in s.unbind()])
        elif hasattr(s, "clone"):
            out["samples"] = s.detach().cpu().clone()
    except Exception:
        out = _latent_cpu(lat)
    return out


def _qwen_cond_key(node_cls, clip, ref_vae, ref_audio_vae, prompt, w, h, length,
                   ref_image_size, imgs, vids, vauds, auds, vis_skip, aud_skip):
    patcher = getattr(clip, "patcher", None)
    if patcher is None:
        return None
    v_id = id(getattr(ref_vae, "_inner", ref_vae)) if (ref_vae is not None and not all(vis_skip)) else 0
    a_id = id(getattr(ref_audio_vae, "_inner", ref_audio_vae)) if (ref_audio_vae is not None and not all(aud_skip)) else 0
    qvk = _qv.key(imgs)
    qvk_str = json.dumps(qvk, sort_keys=True) if qvk else ""
    puuid = getattr(patcher, "patches_uuid", None)
    return (
        id(node_cls),
        id(patcher),
        str(puuid) if puuid is not None else "",
        v_id,
        a_id,
        tuple(bool(x) for x in (vis_skip or ())),
        tuple(bool(x) for x in (aud_skip or ())),
        str(prompt),
        int(w),
        int(h),
        int(length),
        str(ref_image_size),
        qvk_str,
        tuple((str(k), _store.tensor_digest(t)) for k, t in sorted((imgs or {}).items())),
        tuple((str(k), _store.tensor_digest(t)) for k, t in sorted((vids or {}).items())),
        tuple((str(k), _store.audio_digest(a)) for k, a in sorted((vauds or {}).items())),
        tuple((str(k), _store.audio_digest(a)) for k, a in sorted((auds or {}).items())),
    )


def _validate_anchors(shots, start_image_file):
    """Refuse an unusable anchor=restart before anything samples.

    A pure function so it can be exercised: the three rules below shipped
    twice broken -- once naming a `join` value that does not exist, once
    reading `start_image` before it was assigned -- because nothing called
    them except a real render.
    """
    for i, sh in enumerate(shots or []):
        if str((sh or {}).get("anchor") or "") != "restart":
            continue
        if i == 0:
            raise ValueError(
                f"{TAG}: shot 1 cannot be anchor=restart -- hop 1 is already "
                "a chain start. Remove it, or move it to a later shot.")
        # The FILENAME, not the loaded image: this runs before any media is
        # loaded, which is the point of it. Whether the file resolves is a
        # separate check further down.
        # A restart whose shot lists its own refs needs no photograph: it
        # is a fresh generate on those refs, as hop 1 is, so each location
        # cut opens on its own place instead of on one shared start image.
        # run() already skips the frame-0 guide when no image loaded.
        if not str(start_image_file or "").strip() and not sh.get("refs"):
            raise ValueError(
                f"{TAG}: shot {i + 1} is anchor=restart with no start image "
                "and no refs. A restart opens either on the start image or "
                "as a fresh generate on the shot's own refs; this one has "
                "neither. Set start_image_file in MEDIA, give the shot refs, "
                "or remove the anchor.")
        if ((sh.get("directives") or {}).get("join")) == "continuous":
            raise ValueError(
                f"{TAG}: shot {i + 1} is anchor=restart with join=continuous. "
                "A restart is a cut -- it opens on the start image's pose, not "
                "the previous hop's last frame. Use join=hard_cut or match_cut "
                "on that shot.")


def _validate_last_frame_guide(last_frame_guide, start_image_file):
    """Refuse last_frame_guide=still with no photograph, on the queue.

    Same class as `_validate_anchors`: a guard that only a render would
    otherwise exercise. Whitespace is not a file.
    """
    if str(last_frame_guide) != "still":
        return
    if not str(start_image_file or "").strip():
        raise ValueError(
            f"{TAG}: last_frame_guide=still but no start image is set. That "
            "mode pins start_image at the last pixel frame of every hop; "
            "without one there is nothing to pin. Set start_image_file in "
            "MEDIA, or leave last_frame_guide=off.")


def _guides_last_frame(mode, hop_index, shots):
    """Does THIS hop get the still pinned at its last frame? -> bool.

    `still` guides every hop. `before_restart` guides only a hop whose
    successor is `anchor="restart"`, which is the only place the guide has
    been shown to earn its keep.

    Measured, and the reason the third option exists. Guiding every hop turns
    a restart from an obvious jump into a match cut: the four hop endings of a
    4-hop chain converge to 3.8/255 of each other against 39.1/255 unguided,
    while mid-hop frames stay as varied as ever (65.8 against 61.1). Two people
    watched that clip in motion and could not see the convergence, because a
    hop's last frame passes in a twenty-fourth of a second.

    But it plants the photograph unconditionally, and a shot authored
    `framing: close` therefore plays as a close-up and then snaps to the
    still's wide framing in about 0.6 s at its own ending -- then the next hop
    pushes back in and snaps again. Watched without prompting, that reads as
    "the camera kept cutting in and out". The directive wins the middle of the
    hop and the guide wins the end, which is the worst division of the two.

    `before_restart` keeps the match cut and drops the pumping everywhere else.
    """
    mode = str(mode or "off")
    if mode == "off":
        return False
    if mode == "still":
        return True
    if mode != "before_restart":
        return False
    nxt = shots[hop_index + 1] if hop_index + 1 < len(shots) else None
    return bool(nxt) and str((nxt or {}).get("anchor") or "") == "restart"


def _last_frame_guide_key_field(mode, hop_index, shots):
    """Per-hop cache field, or None so the key stays byte-identical when off.

    Keyed on what this hop actually GETS, not on the widget: under
    `before_restart` most hops are unguided and must keep the key they had
    when the feature did not exist. Omitting the field when a hop is unguided
    is the empty-string rule from master_audio_file -- a None or "off" field
    would move every existing cache key.
    """
    if not _guides_last_frame(mode, hop_index, shots):
        return None
    return str(mode)


def _voice_rides_hop(mode, block):
    """Whether the timbre clip stays cited as <Audio N> on a continuation.

    `off` is the shipped behaviour -- hop 1 only. The reason is in the gate
    below: a second <Audio 1> with no line to attach to put a 1.35 s male
    take into the last second of chain_00038 while the written line still
    followed the woman's face. That failure needs a QUIET hop, because what
    the clip fills is frames nothing else was assigned. So `speaking` rides
    every hop whose beat actually has a spoken line and skips the ones that
    do not, which is the whole failure class the restriction was protecting
    against -- and it is the setting to recommend. `on` rides every hop
    unconditionally, for a chain where every hop talks and the author would
    rather own that risk than annotate it.

    Two dialogue forms count, because both are authored in the wild: the
    single-quoted line the example plans and the writer use ("she says,
    'You are early.'"), and the official `<d>[English] ...</d>` tag from the
    H3 contract. The quoted-line test is `planner.spoken_spans`, not a
    second regex -- the delimiter rule (an apostrophe between two
    alphanumerics is not a quote) already lives there and a copy would
    drift. Checking only one form would silently strand half the users on
    hop-1-only while the widget said otherwise.
    """
    m = str(mode or "off")
    if m == "on":
        return True
    if m != "speaking":
        return False
    text = str(block or "")
    return bool("<d>" in text or _planner.spoken_spans(text))


def _start_carries_voice(hop_is_start, hand_tie, mode, block):
    """Whether a START hop carries the voice (a continuation asks `_voice_rides_hop`).

    Every hand-tie hop is assembled as a start, and a start carries the voice,
    so the quiet hops (a bite, a lick) got a timbre clip with no line to attach
    to: the chain_00038 failure, on every hop that eats. A hand-tie hop carries
    it where it speaks; `on` still rides every hop.
    """
    if not hop_is_start:
        return False
    if not hand_tie or str(mode or "off") == "on":
        return True
    return _voice_rides_hop("speaking", block)


def _last_pixel_guide_idx():
    """AddGuide frame_idx for the last pixel frame of this hop.

    AddGuide's index is PIXEL frames, not latent tokens. Core treats a
    negative value as counted from the end, so -1 is the last pixel frame
    regardless of this hop's duration.

    Do not pass latent_T-1. FRAME_PER_TOKEN is (1, 4, 4, 4, 4); on an 8 s
    hop (192 px frames, latent T=57) that index is pixel 56 -- about 2.3 s
    in -- not the end. That is the bug this helper exists to stop.
    """
    return -1


# Above this, the master frame buffer is spilled to disk instead of RAM. The
# number is a judgement, not a measurement: below it the mapping buys nothing
# worth the I/O, and above it the buffer is competing with the DiT and the VAE
# for the length of a run during which nothing reads it.
MASTER_SPILL_BYTES = 2 << 30            # 2 GiB
# The master is DELIVERY-ONLY: `prev_imgs` is cloned from `imgs`, never read
# back out of the master, so nothing in the conditioning path depends on its
# precision. fp16 halves both the footprint and the disk I/O for free.
#
# fp16 and not bf16, because the master is clamped to 0..1 so exponent range
# buys nothing and mantissa bits are the whole question. fp16's ten mantissa
# bits space the top octave at ~1/2048, about eight times finer than the 8-bit
# encode downstream; bf16's seven space it at 1/256 -- exactly 8-bit output
# precision with nothing in reserve, and highlights would band.
#
# Two things make it safer than it first looks. `tone_compensate` runs BEFORE
# the master write, so all correction arithmetic stays in fp32 and the
# quantisation never compounds with it. And the anchor mode's failure direction
# is crushed blacks, which is fp16's strongest region.
#
# Emphatically NOT true of the hop cache, where CLAUDE.md's 16-bit reasoning is
# load-bearing: a cached hop's last frame becomes the next hop's pin, so a
# lossy round trip there would make a resumed chain diverge from an
# uninterrupted one. Same-looking decision, opposite answer, different tensor.
MASTER_DTYPE = torch.float16
MASTER_NP_DTYPE = np.float16


def _size_sparse_nt(fh, nbytes):
    """Windows only: make `fh` sparse and set its length to `nbytes` without
    writing anything. True on success; False (caller truncates) anywhere else
    or on any failure, so the worst case is the old 18 s, never a broken run."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                        ctypes.c_void_p]
        k32.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong, ctypes.c_void_p, wintypes.DWORD]
        k32.SetEndOfFile.argtypes = [wintypes.HANDLE]
        fh.flush()
        h = wintypes.HANDLE(msvcrt.get_osfhandle(fh.fileno()))
        done = wintypes.DWORD()
        FSCTL_SET_SPARSE = 0x900C4
        # Not sparse (FAT32/exFAT temp dir) still beats _chsize: holes are
        # zero-filled lazily by the filesystem instead of written up front.
        k32.DeviceIoControl(h, FSCTL_SET_SPARSE, None, 0, None, 0, ctypes.byref(done), None)
        if not (k32.SetFilePointerEx(h, int(nbytes), None, 0) and k32.SetEndOfFile(h)):
            return False
        return os.fstat(fh.fileno()).st_size == int(nbytes)
    except Exception:  # noqa: BLE001
        return False


def _open_self_deleting(path, nbytes):
    """A file sized to `nbytes` that removes itself when its last handle closes.

    The first version of this spilled to an ordinary file and swept stale ones
    on the next run. That was wrong, and measurably so: ComfyUI holds the
    previous run's IMAGE output in its execution cache, so the mapping is still
    open when the next run starts, `os.remove` raises, and the sweep skipped it
    -- silently, because the handler passed on OSError. Two renders left two
    9 GB files behind. The docstring claimed "there is never more than one".

    Delete-on-close removes the whole problem instead of policing it. Windows
    has it natively as `O_TEMPORARY`; POSIX gets the same behaviour by
    unlinking immediately while the descriptor stays open. Either way the
    bytes live exactly as long as something is using them, the file never
    appears in a listing after that, and a crashed process cleans up on exit
    because the kernel closes its handles.

    Sizing: on Windows, Python's truncate (the CRT's _chsize) WRITES zeros up
    to the new length -- 18 s for a 20.7 GB master on the user's NVMe
    (2026-12-08), every long run, before the first step. `_size_sparse_nt`
    marks the file sparse and sets its end directly: 0.000 s, holes read as
    zeros, and nothing zero-fills 20 GB behind the render either.
    """
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_TEMPORARY", 0)
    fh = os.fdopen(os.open(path, flags), "r+b")
    try:
        if not _size_sparse_nt(fh, int(nbytes)):
            fh.truncate(int(nbytes))
        if not hasattr(os, "O_TEMPORARY"):
            os.unlink(path)          # POSIX: the inode outlives the name
    except Exception:
        fh.close()
        raise
    return fh


@_st.timed("VAE decode (streamed to disk)")
def _decode_take_streamed(vae, lat, label):
    """Decode a whole take's video into a disk-backed float32 buffer.

    The H3 decoder writes its chunks straight into a caller's output buffer (core
    `comfy_has_chunked_io`). Handing it a self-deleting memmap instead of a RAM
    tensor keeps the take's frames (~21 GB for 2 minutes at 576p) off RAM; the OS
    pages them out as they are written. Same decoder, same chunk plan, same pixels.
    -> [T, H, W, 3] float32 view of the buffer, or None (a VAE without chunked
    output: the caller decodes the usual way)."""
    fsm = getattr(vae, "first_stage_model", None)
    if not (getattr(fsm, "comfy_has_chunked_io", False) and hasattr(fsm, "decode_output_shape")):
        return None
    try:
        v = list(_latents.from_dict(lat))[0]
        shape = tuple(int(d) for d in fsm.decode_output_shape(tuple(v.shape)))
        if len(shape) != 5 or shape[0] != 1:
            return None
        nbytes = 4
        for d in shape:
            nbytes *= d
        import folder_paths  # noqa: PLC0415
        root = folder_paths.get_temp_directory()
        os.makedirs(root, exist_ok=True)
        path = os.path.join(root, f"htc_master_take_{uuid.uuid4().hex}.raw")
        fh = _open_self_deleting(path, nbytes)
        arr = np.memmap(fh, dtype=np.float32, mode="r+", shape=shape)
        buf = torch.from_numpy(arr)
    except Exception as e:  # noqa: BLE001
        print(f"[{TAG}] sand_tie {label}: disk-backed decode unavailable ({e!r}); "
              "decoding in RAM", flush=True)
        return None
    try:
        if hasattr(vae, "prepare_decode"):
            vae.prepare_decode(tuple(v.shape))
        else:
            mm.load_models_gpu([vae.patcher])
        with torch.inference_mode():
            fsm.decode(v.to(device=vae.device, dtype=vae.vae_dtype), output_buffer=buf)
    except BaseException as e:  # noqa: BLE001 -- a cancel too: the file goes with its handle
        del buf, arr
        fh.close()
        # The decoder's frames in the traceback still hold the output buffer (its mapping
        # keeps the ~20 GB file); whoever keeps the error must not keep those too.
        import traceback  # noqa: PLC0415
        traceback.clear_frames(e.__traceback__.tb_next if e.__traceback__ else None)
        if not (isinstance(e, Exception) and _tu._is_oom(e)):
            raise
        # out of VRAM: ComfyUI's own decode retries tiled; hand it back to that path
        mm.soft_empty_cache()
        print(f"[{TAG}] sand_tie {label}: disk-backed decode ran out of VRAM; "
              "using ComfyUI's tiled decode", flush=True)
        return None
    vae.process_output(buf)
    out = buf[0].movedim(0, -1)          # [T, H, W, 3], a view: nothing copied
    out._htc_mmap = (arr, fh)            # the view keeps the mapping; this names it
    print(f"[{TAG}] sand_tie {label}: decoded {shape[2]} frames to disk "
          f"({nbytes / 2 ** 30:.1f} GB, self-deleting), not RAM", flush=True)
    return out


def _release_mmap(handle):
    """Let a decode buffer's mapping go: close its file handle (the file deletes itself
    when the last handle and mapping close, _open_self_deleting), drop the array, collect."""
    import gc  # noqa: PLC0415
    fh = handle[1] if isinstance(handle, tuple) and len(handle) == 2 else None
    del handle
    if fh is not None:
        try:
            fh.close()
        except OSError:
            pass
    gc.collect()


def _sweep_master_spills(keep):
    """Remove spill files a previous BUILD or a hard kill left behind.

    Self-deleting files make this a safety net rather than the mechanism: it
    exists for files written by the version of this code that did not use
    delete-on-close, and for anything a `kill -9` orphaned before the handle
    was open. It should normally find nothing.

    A file that cannot be removed is reported rather than swallowed. Silence is
    what let 18 GB accumulate unnoticed the first time.
    """
    import folder_paths
    root = folder_paths.get_temp_directory()
    freed = stuck = 0
    try:
        names = os.listdir(root)
    except OSError:
        return
    for name in names:
        if not (name.startswith("htc_master_") and name.endswith(".raw")):
            continue
        path = os.path.join(root, name)
        if path == keep:
            continue
        try:
            n = os.path.getsize(path)
            os.remove(path)
            freed += n
        except OSError:
            try:
                stuck += os.path.getsize(path)
            except OSError:
                pass                    # gone between the listing and here
    if freed:
        print(f"[{TAG}] reclaimed {freed / 2**30:.1f} GB from an earlier "
              f"master spill", flush=True)
    if stuck:
        print(f"[{TAG}] {stuck / 2**30:.1f} GB of old master spills could not "
              f"be removed (still mapped by this process). They clear when "
              f"ComfyUI restarts; temp/ is wiped at startup.", flush=True)


def _alloc_master(total_frames, height, width):
    """The master frame buffer, in RAM or memory-mapped to disk.

    It is allocated once at full chain length, slice-written as each hop lands,
    and then not read again until the final preview frame and the return. At
    8 x 15 s and 1280x736 that is ~14.4 GB in fp16 -- it was ~29 GB in fp32 --
    resident and inactive through every sampling pass, competing with the DiT,
    the VAE decode buffers, `imgs` and `prev_imgs`.

    **This does not save 14.4 GB.** ComfyUI's IMAGE type is a dense tensor, so the
    whole master still has to exist to be returned. What moves is the peak:
    from `master + inference` to `max(master, inference)`. On the chains where
    this bites that is the difference between finishing and an OOM, and it is
    not a saving -- do not write it up as one.

    A `np.memmap` is the right primitive rather than an incremental writer: one
    tensor, shape known up front, written in contiguous ranges in order. The
    problem was first put to us in these terms by silveroxides, who proposed
    the streaming writer from `unifiedefficientloader` (MIT); the diagnosis was
    right and the writer was the wrong shape for one tensor of known size, so
    no code travelled -- but the reading did, and the credit belongs here. Every
    slice-write below is unchanged, and SaveVideo walking frames in order is
    ideal page locality on the way back out.

    The honest weakness: the OS decides when pages leave RAM. Under no memory
    pressure they simply stay and nothing has been bought; under heavy pressure
    a large dirty flush can stall at an awkward moment. Which path ran is
    printed either way -- a silent memory path is the one thing nobody could
    diagnose from a bug report.
    """
    shape = (int(total_frames), int(height), int(width), 3)
    nbytes = int(np.dtype(MASTER_NP_DTYPE).itemsize)
    for d in shape:
        nbytes *= d
    gb = nbytes / 2**30

    if nbytes < MASTER_SPILL_BYTES:
        print(f"[{TAG}] master buffer: {gb:.1f} GB in RAM", flush=True)
        return torch.empty(shape, dtype=MASTER_DTYPE)

    try:
        import folder_paths
        root = folder_paths.get_temp_directory()
        os.makedirs(root, exist_ok=True)
        path = os.path.join(root, f"htc_master_{uuid.uuid4().hex}.raw")
        _sweep_master_spills(path)
        fh = _open_self_deleting(path, nbytes)
        arr = np.memmap(fh, dtype=MASTER_NP_DTYPE, mode="r+", shape=shape)
        out = torch.from_numpy(arr)
        # Name the owner. The mapping is already kept alive by the tensor's
        # storage, so this changes no lifetime -- it gives anything that needs
        # to release the file deterministically (the offline checker today, an
        # explicit writer if the memmap ever proves too passive) a handle
        # instead of digging through gc. It does not survive the trim, which
        # makes a view.
        out._htc_mmap = arr
        print(f"[{TAG}] master buffer: {gb:.1f} GB spilled to disk "
              f"({os.path.basename(path)}, self-deleting)", flush=True)
        return out
    except Exception as e:  # noqa: BLE001
        # Falling back is correct -- a chain that renders slowly beats one that
        # refuses to start because a temp directory is read-only.
        # MASTER_DTYPE, not float32: `gb` was computed from
        # MASTER_NP_DTYPE.itemsize, so a float32 buffer here would be twice
        # what this line just told the user -- and it would land on the one
        # machine that could not spare a spill file.
        print(f"[{TAG}] master spill unavailable ({e!r}); {gb:.1f} GB in RAM",
              flush=True)
        return torch.empty(shape, dtype=MASTER_DTYPE)


def _dense_media(prefix, items):
    """Number the filled slots 1..N with no gaps. -> dict or None.

    `<Video N>` and `<Audio N>` are POSITIONAL: core numbers reference blocks
    by the order it iterates them, and the prompt cites those ordinals. A gap
    would hand core `ref_video_1` and `ref_video_3`, and a beat written about
    "the second clip" would then name something else. So slot 3 becomes
    <Video 2> when slot 2 is empty, and the tooltips say so.
    """
    out = {}
    for x in items:
        if x is not None:
            out[f"{prefix}{len(out) + 1}"] = x
    return out or None


def _pin_mech_for(hop_index, overlap_n, prev_sampled, mode="auto", extend_on=False):
    """Which mechanism `_pin_continue` will pick, without doing the work.

    The hop cache key has to be built *before* the pin runs, and the two
    mechanisms produce different frames, so the key needs the mechanism up
    front. Every condition here mirrors _pin_continue; the one thing it cannot
    predict is Motion-Context raising at call time, which the caller catches by
    comparing this against the mechanism actually used and declining to cache
    that hop.

    `mode` is the `pin_mech` widget. "auto" is the shipped behaviour and the
    four conditions below. Forcing does not add a fifth condition -- it removes
    them, which is the point: a forced setting that quietly degrades to the
    other mechanism tells you nothing, and the reason to force one is to
    compare it against the other. The two chain-wide preconditions are
    validated before any sampling starts, so the only one that can still be
    false here is the per-hop latent.
    """
    if hop_index == 0 and not extend_on:
        return "none"
    if mode == "addguide":
        return "addguide_pixels"
    if mode == "motion_context":
        if prev_sampled is None:
            raise ValueError(
                f"{TAG}: hop {hop_index + 1}: pin_mech=motion_context needs the "
                "previous hop's sampler latent, and this one came from a cache "
                "entry written before latents were stored. Re-render that hop "
                "(edit it, or turn cache_hops off for one run) or use pin_mech="
                "auto, which falls back to the AddGuide pixel pin here."
            )
        return "motion_context"
    if _motion_context_cls() is None:
        return "addguide_pixels"
    if str(overlap_n) not in MC_CONTEXT_LENGTHS:
        return "addguide_pixels"
    if prev_sampled is None:
        return "addguide_pixels"
    return "motion_context"


def _pin_continue(cond, latent, vae, audio_vae, overlap_n,
                  prev_sampled, prev_imgs, prev_audio, audio_ctx=24,
                  mode="auto", picture_only=False, sound_only=False):
    """Hop 2+ motion pin. Latent Motion-Context when possible; AddGuide otherwise.

    AddGuide re-encodes decoded pixels and anchors audio forwards from frame 0
    (cover-band soundtrack). Motion-Context slices the previous sampler AV
    latent and end-aligns the audio window on this clip's timeline.

    Returns `(conditioning, mech)` where mech is one of "motion_context",
    "addguide_pixels" or "none". The caller puts mech in the *per-hop* cache
    key: the two mechanisms produce different frames, so a hop rendered under
    the AddGuide fallback must not be served later to a run where the latent
    pin was available.
    """
    ctx_label = str(overlap_n)
    # `mode` mirrors _pin_mech_for. Both have to honour it or the mechanism in
    # the per-hop key stops matching the one on disk, which is the failure that
    # made cache_hops=on measurably worse than off before the latent sidecar
    # landed. Do not change one of these without the other.
    mc = None if mode == "addguide" else _motion_context_cls()
    if mc is not None and ctx_label not in MC_CONTEXT_LENGTHS:
        print(
            f"[{TAG}] overlap {overlap_n}f has no Motion-Context context_length "
            f"(accepts {sorted(MC_CONTEXT_LENGTHS, key=int)}); AddGuide pixel pin",
            flush=True,
        )
        mc = None
    if mc is not None and prev_sampled is not None:
        try:
            a_ctx = int(audio_ctx)
            if sound_only:
                cond = _mark_prior_keyframes(cond)
            cond, trim = mc().apply(
                conditioning=cond, vae=vae, latent=latent,
                context_length=ctx_label, audio_context_length=a_ctx,
                context_latent=prev_sampled,
            )
            if sound_only:
                # hand-tie sound carry: hop k's sound guide only. Its picture
                # keyframes are taken back out; the hop opens on its own previs
                # window (the caller's frame-0 tie). No rendered picture crosses.
                cond, _nv, _na = _strip_video_keyframes(cond)
                if _na < 1:
                    raise RuntimeError(
                        f"{TAG}: sound carry: Motion-Context added no sound keyframe")
                print(
                    f"[{TAG}] Motion-Context sound carry: previous hop's sound only "
                    f"({a_ctx}f audio guide kept, {_nv} picture keyframes dropped)",
                    flush=True,
                )
                return cond, "motion_context"
            if picture_only:
                # ht_seam_fix v2: Motion-Context has no off switch for its sound
                # (audio_context_length=0 means "follow the picture"), so the audio
                # keyframe it appended is taken back out. The hop's locked track is
                # then its only soundtrack. Keyframes already on `cond` are kept.
                cond = _strip_audio_keyframes(cond)
                a_ctx = 0
            _detail(
                f"[{TAG}] Motion-Context pin: previous hop latent "
                f"({ctx_label}f picture, {a_ctx}f audio, trim {trim})",
                flush=True,
            )
            return cond, "motion_context"
        except Exception as e:
            # This downgrade changes the join, so it is logged with the real
            # exception rather than swallowed -- repr(), because a bare
            # TypeError from a renamed upstream kwarg stringifies to nothing
            # useful.
            if mode == "motion_context":
                # Asked for explicitly, so falling back would answer a question
                # nobody asked and quietly poison an A/B against the other
                # mechanism.
                raise RuntimeError(
                    f"{TAG}: pin_mech=motion_context but Motion-Context raised "
                    f"({e!r}). Use pin_mech=auto to fall back to the AddGuide "
                    "pixel pin."
                ) from e
            print(
                f"[{TAG}] Motion-Context pin failed ({e!r}); AddGuide pixel pin",
                flush=True,
            )
    if mode == "addguide":
        # Asked for. Saying "not available" here would be false, and it is the
        # line a user would read while wondering why forcing it did nothing.
        print(
            f"[{TAG}] pin_mech=addguide: AddGuide pixel pin ({overlap_n}f)",
            flush=True,
        )
    elif mc is None:
        print(
            f"[{TAG}] Motion-Context not available; AddGuide pixel pin "
            f"({overlap_n}f). Install ComfyUI-H3-Motion-Context for a latent join.",
            flush=True,
        )
    elif prev_sampled is None:
        print(
            f"[{TAG}] previous hop has no sampler latent (cache hit); "
            f"AddGuide pixel pin ({overlap_n}f)",
            flush=True,
        )
    pin_image = prev_imgs[-overlap_n:] if prev_imgs is not None else None
    pin_audio = _tail_audio(prev_audio, overlap_n) if prev_audio is not None else None
    if pin_image is None and pin_audio is None:
        return cond, "none"
    return _result(_core_call(
        MiniMaxH3AddGuide, "the AddGuide pixel pin",
        positive=cond, latent=latent, frame_idx=0,
        vae=vae if pin_image is not None else None,
        audio_vae=audio_vae if pin_audio is not None else None,
        image=pin_image,
        audio=pin_audio,
    ))[0], "addguide_pixels"


def _collect_ref_images(slot_images):
    """Dense-pack the wired slots into <Picture N> order.

    Takes the slot -> tensor map the caller already built, rather than reading
    the nine node inputs a second time. Gathering them twice -- once here, once
    for `slot_images` -- is how a slot goes missing from one of the two and
    silently renumbers every later <Picture N>, which is the exact failure
    refs.py exists to prevent.
    """
    frames = [slot_images[s] for s in sorted(slot_images)]
    if not frames:
        return None
    bits = []
    for i, im in enumerate(frames):
        bits.append(f"<Picture {i + 1}> {int(im.shape[2])}x{int(im.shape[1])}")
    print(f"[{TAG}] {len(frames)} reference image(s) -> " + ", ".join(bits), flush=True)
    if len(frames) < 3:
        print(f"[{TAG}] warning: fewer than 3 stills. A reference with no "
              "picture chosen does not count.", flush=True)
    return {f"ref_image_{i + 1}": frames[i] for i in range(len(frames))}


def _audio_samples(frames, sr):
    return max(1, int(round(frames / float(FPS) * int(sr))))


def _strip_audio_keyframes(cond):
    """ht_seam_fix v2: drop every keyframe that carries an `audio_latent` (the
    Motion-Context timeline audio pin) from a conditioning list."""
    out = []
    for emb, extra in cond:
        d = dict(extra)
        kfs = d.get("minimax_keyframes")
        if kfs:
            d["minimax_keyframes"] = [kf for kf in kfs if "audio_latent" not in kf]
        out.append([emb, d])
    return out


_HTC_PRIOR = "_htc_prior_kf"


def _mark_prior_keyframes(cond):
    """Tag the keyframes already on `cond` so the ones Motion-Context adds can be
    told apart afterwards (it copies each prior keyframe dict, so the tag survives)."""
    out = []
    for emb, extra in cond:
        d = dict(extra)
        kfs = d.get("minimax_keyframes")
        if kfs:
            d["minimax_keyframes"] = [dict(kf, **{_HTC_PRIOR: True}) for kf in kfs]
        out.append([emb, d])
    return out


def _strip_video_keyframes(cond):
    """Hand-tie sound carry: drop the PICTURE keyframes Motion-Context just added
    (untagged, carrying `latent` and no `audio_latent`), keep its sound keyframe and
    every keyframe that was on `cond` before the call, then remove the tag.
    Returns (cond, picture keyframes dropped, sound keyframes kept)."""
    out, n_v, n_a = [], 0, 0
    for emb, extra in cond:
        d = dict(extra)
        kfs = d.get("minimax_keyframes")
        if kfs:
            kept = []
            for kf in kfs:
                prior = bool(kf.get(_HTC_PRIOR))
                if not prior and "latent" in kf and "audio_latent" not in kf:
                    n_v += 1
                    continue
                if not prior and "audio_latent" in kf:
                    n_a += 1
                kf = dict(kf)
                kf.pop(_HTC_PRIOR, None)
                kept.append(kf)
            d["minimax_keyframes"] = kept
        out.append([emb, d])
    return out, n_v, n_a


def _guide_frames_as_used(image, latent):
    """The frames MiniMaxH3AddGuide actually encodes for `image` on `latent`: the
    same 17k+5 crop and the same lanczos/center resize (comfy_extras
    nodes_minimax_h3._resize)."""
    samples = latent["samples"]
    video = samples.tensors[0] if getattr(samples, "is_nested", False) else samples[0]
    h, w = int(video.shape[3]) * 16, int(video.shape[4]) * 16
    n = int(image.shape[0])
    if n < 5:
        n = 1
    else:
        while n % 17 != 5:
            n -= 1
    x = image[:n, ..., :3].movedim(-1, 1)
    x = comfy.utils.common_upscale(x, w, h, "lanczos", "center")
    return x.movedim(1, -1)


def _save_ht_window(run_dir, hop, role, window, frames):
    """Write one hop's guide window as PNG frames; returns the folder."""
    from PIL import Image
    d = os.path.join(run_dir, f"hop{hop:02d}_{role}_window{window:02d}")
    os.makedirs(d, exist_ok=True)
    arr = (frames.detach().float().cpu().clamp(0, 1).numpy() * 255.0).round().astype("uint8")
    for j in range(arr.shape[0]):
        Image.fromarray(arr[j]).save(os.path.join(d, f"f{j:02d}.png"))
    return d


def _drop_latent_tail(lat, frames):
    """ht_seam_fix v2 (tail discard): cut the last `frames` pixel frames (a multiple
    of 4) off an AV latent dict: frames // 4 video steps and the matching 40 Hz audio
    steps; a noise_mask is cut the same way. -> latent dict"""
    if lat is None or int(frames) <= 0:
        return lat
    parts = _latents.from_dict(lat)
    if parts is None or len(parts) < 1:
        return lat
    parts = list(parts)
    v = parts[0]
    # 17 pixel frames = 5 latent steps. Only whole blocks keep the 1,4,4,4,4 phase
    # that Motion-Context (and every slice) relies on.
    if int(frames) % 17:
        raise ValueError("_drop_latent_tail: %d frames is not whole 17-frame blocks" % int(frames))
    _dsteps = int(frames) // 17 * 5
    vt = int(v.shape[2]) - _dsteps
    parts[0] = v[:, :, :vt].contiguous()
    at = None
    if len(parts) > 1:
        a = parts[1]
        at = int(a.shape[-1]) - int(round(int(frames) * _alock.AUDIO_HZ / float(FPS)))
        parts[1] = a[..., :at].contiguous()
    out = dict(lat)
    out["samples"] = _latents.rebuild(lat["samples"], parts)
    m = lat.get("noise_mask")
    if m is not None:
        try:
            import comfy.nested_tensor as nt
            ms = list(m.unbind()) if hasattr(m, "unbind") and len(parts) > 1 else [m]
            if len(ms) == len(parts):
                cut = []
                for idx, mm_ in enumerate(ms):
                    if idx == 0 and mm_.dim() >= 3 and int(mm_.shape[2]) == vt + _dsteps:
                        mm_ = mm_[:, :, :vt]
                    elif idx == 1 and at is not None and int(mm_.shape[-1]) > at:
                        mm_ = mm_[..., :at]
                    cut.append(mm_.contiguous())
                out["noise_mask"] = nt.NestedTensor(tuple(cut)) if len(cut) > 1 else cut[0]
            else:
                out.pop("noise_mask", None)
        except Exception:
            out.pop("noise_mask", None)
    return out


def _lock_audio_head(latent, carry, carry_frames, hop_frames):
    """ht_seam_fix v2: the sound draft continues the carried sound instead of
    being overwritten by it later. The draft latent's first `carry_frames` worth
    of audio steps become the previous hop's last audio steps and are frozen
    (audio noise_mask 0 there, 1 after it); video stays fully live."""
    import comfy.nested_tensor as nt
    parts = _latents.from_dict(latent)
    if parts is None or len(parts) < 2 or carry is None:
        return latent, 0
    video, audio = parts[0], parts[1]
    a_len = int(audio.shape[-1])
    k = int(round(int(carry_frames) * a_len / float(max(1, int(hop_frames)))))
    c = carry.to(device=audio.device, dtype=audio.dtype)
    while c.dim() > audio.dim():
        c = c[0]
    while c.dim() < audio.dim():
        c = c.unsqueeze(0)
    k = max(0, min(k, a_len, int(c.shape[-1])))
    if not k or tuple(c.shape[:-1]) != tuple(audio.shape[:-1]):
        return latent, 0
    audio = audio.clone()
    audio[..., :k] = c[..., -k:]
    parts = list(parts)
    parts[1] = audio
    out = dict(latent)
    out["samples"] = _latents.rebuild(latent["samples"], parts)
    vmask = torch.ones((1, 1) + tuple(int(d) for d in video.shape[2:]),
                       device=video.device, dtype=torch.float32)
    amask = torch.ones((1, 1) + tuple(int(d) for d in audio.shape[2:]),
                       device=audio.device, dtype=torch.float32)
    amask[..., :k] = 0.0
    prev = latent.get("noise_mask")
    if prev is not None:
        try:
            pv = list(prev.unbind())
            vmask = vmask * pv[0].to(device=vmask.device, dtype=vmask.dtype)
            if len(pv) > 1 and tuple(pv[1].shape[-1:]) == tuple(amask.shape[-1:]):
                amask = amask * pv[1].to(device=amask.device, dtype=amask.dtype)
        except Exception as e:
            print(f"[{TAG}] WARNING: sound draft lock could not AND the existing "
                  f"noise mask ({e!r}); using the lock mask alone", flush=True)
    out["noise_mask"] = nt.NestedTensor((vmask, amask))
    return out, k


def _tail_audio(audio, frames):
    wav = audio["waveform"]
    sr = int(audio["sample_rate"])
    n = min(_audio_samples(frames, sr), int(wav.shape[-1]))
    return {"waveform": wav[..., -n:].contiguous(), "sample_rate": sr}


def _trim_audio_head(audio, frames):
    wav = audio["waveform"]
    sr = int(audio["sample_rate"])
    n = min(_audio_samples(frames, sr), int(wav.shape[-1]))
    return {"waveform": wav[..., n:].contiguous(), "sample_rate": sr}, n


def _batch_wav(wav):
    """Comfy AUDIO is [B, C, T]. A squeezed take is [C, T]. Same rank, always.

    The lock path used to leave hop 1's master as [C, T] and hop 2's trim as
    [B, C, T]; `_xfade_audio` then died on `torch.cat` with 'got 2 and 3'.
    GPU test 1 found it: hop 1 locked [0.00s-8.00s], hop 2 never wrote.
    """
    if wav.dim() == 2:
        return wav.unsqueeze(0)
    if wav.dim() == 3:
        return wav
    raise ValueError(
        f"{TAG}: waveform must be [C, T] or [B, C, T], got {tuple(wav.shape)}")


def _xfade_audio(left, right, sr, ms=40):
    left = _batch_wav(left)
    right = _batch_wav(right)
    n = max(1, int(sr * ms / 1000.0))
    k = min(n, int(left.shape[-1]), int(right.shape[-1]))
    if k < 8:
        return torch.cat([left, right], dim=-1)
    t = torch.linspace(0, 1, k, dtype=left.dtype, device=left.device)
    fade_out = torch.cos(t * math.pi / 2)
    fade_in = torch.sin(t * math.pi / 2)
    while fade_out.ndim < left.ndim:
        fade_out = fade_out.unsqueeze(0)
        fade_in = fade_in.unsqueeze(0)
    seam = left[..., -k:] * fade_out + right[..., :k] * fade_in
    return torch.cat([left[..., :-k], seam, right[..., k:]], dim=-1)

def _xfade_keep(left, right_full, head_n, sr, ms=40):
    """Blend the seam inside the dropped head and keep the soundtrack's length.

    `_xfade_audio` overlaps 40 ms, so each join shortens the master by 40 ms.
    Here the fade sits on the last `k` samples of `right_full`'s first `head_n`
    samples. The rest of that head is discarded. The length is
    `len(left) + len(right_full) - head_n`.
    """
    left = _batch_wav(left)
    right_full = _batch_wav(right_full)
    head_n = max(0, min(int(head_n), int(right_full.shape[-1])))
    n = max(1, int(sr * ms / 1000.0))
    k = min(n, head_n, int(left.shape[-1]))
    if k < 8:
        return torch.cat([left, right_full[..., head_n:]], dim=-1)
    t = torch.linspace(0, 1, k, dtype=left.dtype, device=left.device)
    fade_out = torch.cos(t * math.pi / 2)
    fade_in = torch.sin(t * math.pi / 2)
    while fade_out.ndim < left.ndim:
        fade_out = fade_out.unsqueeze(0)
        fade_in = fade_in.unsqueeze(0)
    seam = (left[..., -k:] * fade_out
            + right_full[..., head_n - k:head_n] * fade_in)
    return torch.cat([left[..., :-k], seam, right_full[..., head_n:]], dim=-1)


def _frame_to_jpeg_b64(frame, max_side=512, quality=80):
    from PIL import Image
    arr = (frame.detach().float().cpu().numpy() * 255.0).clip(0, 255).astype("uint8")
    if arr.ndim == 3 and arr.shape[-1] > 3:
        arr = arr[..., :3]
    img = Image.fromarray(arr)
    w, h = img.size
    scale = min(1.0, float(max_side) / float(max(w, h)))
    if scale < 1.0:
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
    buf = pyio.BytesIO()
    img.save(buf, format="JPEG", quality=int(quality))
    return base64.b64encode(buf.getvalue()).decode("ascii"), img.size


class _PreviewEncoder:
    """Encode preview JPEGs off the sampling thread.

    Encoding inline cost the sampler a PIL resize plus a JPEG write at every
    push. The queue is bounded and *drops* when full: a preview frame is worth
    nothing if delivering it slows the render that produced it.
    """

    def __init__(self, depth=2):
        self._q = queue.Queue(maxsize=depth)
        self._t = None

    def _run(self):
        while True:
            job = self._q.get()
            if job is None:
                return
            payload, frames = job
            try:
                for key, frame in frames.items():
                    b64, (w, h) = _frame_to_jpeg_b64(frame)
                    payload[key] = b64
                    if key == "image":
                        payload["w"], payload["h"] = w, h
            except Exception as e:
                print(f"[{TAG}] preview encode skipped: {e!r}", flush=True)
            try:
                PromptServer.instance.send_sync(
                    "h3_refchain_preview", payload, PromptServer.instance.client_id)
            except Exception as e:
                print(f"[{TAG}] preview send skipped: {e!r}", flush=True)

    def submit(self, payload, frames):
        if self._t is None:
            self._t = threading.Thread(target=self._run, name="h3rc-preview",
                                       daemon=True)
            self._t.start()
        try:
            self._q.put_nowait((payload, frames))
        except queue.Full:
            pass  # deliberate: never block the sampler for a preview


_PREVIEW = _PreviewEncoder()


def _push_preview(unique_id, status, frame=None, hop=0, total=0,
                  pin_mech=None, frac=None, seam_frame=None, meta=None):
    """Send one preview update.

    `status` stays a SHORT label. The full per-hop prompt dump belongs on the
    `info` output -- passing it here once turned the status strip into the
    prompt. Everything structured goes in its own field instead, which is what
    a panel can actually lay out.
    """
    if not unique_id or PromptServer is None:
        return
    payload = {
        "node_id": unique_id,
        "status": status,
        "hop": int(hop),
        "total": int(total),
    }
    if pin_mech:
        payload["pin_mech"] = str(pin_mech)
    if frac is not None:
        payload["frac"] = max(0.0, min(1.0, float(frac)))
    if meta:
        payload.update(meta)
    frames = {}
    if frame is not None:
        frames["image"] = frame
    if seam_frame is not None:
        frames["seam_image"] = seam_frame
    _PREVIEW.submit(payload, frames)


def _clip_on_device(patcher, target_dev):
    if patcher is None:
        return False
    target_str = str(target_dev)
    base_uuid = getattr(patcher, "clone_base_uuid", None)
    for lm in getattr(mm, "current_loaded_models", None) or ():
        lm_m = getattr(lm, "model", None)
        if lm_m is None:
            continue
        same = (lm_m is patcher) or (
            base_uuid is not None and getattr(lm_m, "clone_base_uuid", None) == base_uuid
        )
        if not same:
            continue
        try:
            if int(lm.model_loaded_memory() or 0) > 0:
                return True
        except Exception:
            pass
        try:
            cur = lm_m.current_loaded_device()
            if cur is not None and getattr(cur, "type", "cpu") != "cpu" and str(cur) == target_str:
                return True
        except Exception:
            pass
    try:
        if int(patcher.loaded_size() or 0) > 0:
            return True
    except Exception:
        pass
    try:
        cur_dev = patcher.current_loaded_device()
        if cur_dev is not None and getattr(cur_dev, "type", "cpu") != "cpu" and str(cur_dev) == target_str:
            return True
    except Exception:
        pass
    m = getattr(patcher, "model", None)
    if m is not None and hasattr(m, "parameters"):
        try:
            for p in m.parameters():
                if getattr(p.device, "type", "cpu") != "cpu" and str(p.device) == target_str:
                    return True
        except Exception:
            pass
    return False


@_st.timed("text encoder offload")
def _offload_text_encoder(clip, model):
    if clip is None or getattr(clip, "patcher", None) is None:
        return
    patcher = clip.patcher
    te_dev = getattr(patcher, "load_device", None)
    dit_dev = getattr(model, "load_device", None)
    if te_dev is not None and dit_dev is not None and str(te_dev) != str(dit_dev):
        return
    offload_dev = mm.text_encoder_offload_device()
    if te_dev is not None and str(te_dev) == str(offload_dev):
        return
    try:
        dev = mm.get_torch_device()
    except Exception:
        dev = te_dev
    if dev is not None and getattr(dev, "type", "cpu") == "cpu":
        return
    # Guard against evicting the DiT/VAE when CLIP was never loaded onto GPU
    # (e.g., pre-encoded hops or cached runs): nothing to offload means 0 ms.
    if hasattr(patcher, "loaded_size") and not _clip_on_device(patcher, dev):
        return

    unloaded = False
    if hasattr(mm, "unload_model_and_clones") and hasattr(patcher, "clone_base_uuid"):
        try:
            mm.unload_model_and_clones(patcher)
            unloaded = True
        except Exception:
            unloaded = False

    if not unloaded:
        try:
            patcher.model.to(offload_dev)
        except Exception as e:
            print(f"[{TAG}] TE offload skipped: {e}", flush=True)
            return
        try:
            keep = []
            base_uuid = getattr(patcher, "clone_base_uuid", None)
            for lm in list(getattr(mm, "current_loaded_models", None) or ()):
                lm_m = getattr(lm, "model", None)
                if lm_m is not None and (
                    lm_m is patcher
                    or (base_uuid is not None and getattr(lm_m, "clone_base_uuid", None) == base_uuid)
                ):
                    continue
                keep.append(lm)
            mm.free_memory(1e30, dev, keep_loaded=keep)
        except Exception as e:
            print(f"[{TAG}] VRAM purge skipped: {e}", flush=True)
    else:
        try:
            m = getattr(patcher, "model", None)
            if m is not None and hasattr(m, "parameters"):
                if any(getattr(p.device, "type", "cpu") != "cpu" for p in m.parameters()):
                    m.to(offload_dev)
        except Exception:
            pass

    try:
        mm.soft_empty_cache()
        free = mm.get_free_memory(dev) / (1024 ** 3)
        _detail(f"[{TAG}] TE evicted; {free:.1f} GB free for the DiT", flush=True)
    except Exception as e:
        print(f"[{TAG}] VRAM purge skipped: {e}", flush=True)


@_st.timed("VAE offload")
def _offload_vae(vae_obj):
    if vae_obj is None:
        return
    inner = getattr(vae_obj, "_inner", vae_obj)
    patcher = getattr(inner, "patcher", None)
    if patcher is None:
        return
    try:
        dev = mm.get_torch_device()
    except Exception:
        dev = getattr(patcher, "load_device", None)
    if dev is not None and getattr(dev, "type", "cpu") == "cpu":
        return
    if hasattr(patcher, "loaded_size") and not _clip_on_device(patcher, dev):
        return
    unloaded = False
    if hasattr(mm, "unload_model_and_clones") and hasattr(patcher, "clone_base_uuid"):
        try:
            mm.unload_model_and_clones(patcher)
            unloaded = True
        except Exception:
            unloaded = False
    if not unloaded:
        try:
            patcher.unpatch_model(device_to=getattr(patcher, "offload_device", torch.device("cpu")))
            unloaded = True
        except Exception:
            pass
    if unloaded:
        try:
            mm.soft_empty_cache()
        except Exception:
            pass


@_st.timed("reference VAE prewarm")
def _prewarm_ref2va_batch(specs, ref_vae, ref_audio_vae, *, clip=None, model=None,
                          skip_img_ids=(), skip_vid_ids=(), skip_aud_ids=()):
    """Stage 1 (VideoVAE once -> offload) + Stage 2 (AudioVAE once -> offload)
    across a batch of Ref2VA specs before Qwen3-VL 32B loads into VRAM."""
    if not specs or (ref_vae is None and ref_audio_vae is None):
        return
    if getattr(MiniMaxH3ReferenceToVideo, "__module__", "") != "comfy_extras.nodes_minimax_h3":
        return
    can_vis = (ref_vae is not None
               and hasattr(ref_vae, "has_cached")
               and callable(getattr(getattr(ref_vae, "_inner", ref_vae), "encode", None)))
    can_aud = (ref_audio_vae is not None
               and hasattr(ref_audio_vae, "has_cached")
               and callable(getattr(getattr(ref_audio_vae, "_inner", ref_audio_vae), "encode", None)))
    if not can_vis and not can_aud:
        return
    has_any_vis = can_vis and any(
        any(t is not None and id(t) not in skip_img_ids for t in (sp[4] or {}).values())
        or any(t is not None and id(t) not in skip_vid_ids for t in (sp[5] or {}).values())
        for sp in specs
    )
    has_any_aud = can_aud and any(
        (can_vis and any(
            vf is not None
            and (sp[6] or {}).get("ref_video_audio_" + str(k).rsplit("_", 1)[-1]) is not None
            and id((sp[6] or {}).get("ref_video_audio_" + str(k).rsplit("_", 1)[-1])) not in skip_aud_ids
            for k, vf in (sp[5] or {}).items()
        ))
        or any(a is not None and id(a) not in skip_aud_ids for a in (sp[7] or {}).values())
        for sp in specs
    )
    if not has_any_vis and not has_any_aud:
        return
    try:
        from comfy_extras.nodes_minimax_h3 import (  # noqa: PLC0415
            CANVAS_MULTIPLE as _H3_CANVAS_MULT,
            REF_IMAGE_SHORT_EDGE as _H3_REF_SHORT,
            adapt_canvas as _h3_adapt_canvas,
            temporal_shape as _h3_temporal_shape,
            _resize as _h3_resize,
        )
    except Exception:
        return

    offloaded_te = False

    # Stage 1: VideoVAE across all entries (resident once, then offloaded)
    if has_any_vis:
        vis_misses_0 = ref_vae.misses
        seen_vis = set()
        for w_canv, h_canv, rlen, ref_sz, imgs, vids, _vauds, _auds in specs:
            for img in (imgs or {}).values():
                if img is None or id(img) in skip_img_ids:
                    continue
                op_k = ("img", id(img), int(w_canv), int(h_canv), str(ref_sz))
                if op_k in seen_vis:
                    continue
                seen_vis.add(op_k)
                ih, iw = int(img.shape[1]), int(img.shape[2])
                if str(ref_sz) == "match":
                    scale = min(1.0, math.sqrt((int(w_canv) * int(h_canv)) / (iw * ih)))
                else:
                    scale = min(1.0, float(_H3_REF_SHORT) / min(iw, ih))
                tw = max(_H3_CANVAS_MULT, round(iw * scale / _H3_CANVAS_MULT) * _H3_CANVAS_MULT)
                th = max(_H3_CANVAS_MULT, round(ih * scale / _H3_CANVAS_MULT) * _H3_CANVAS_MULT)
                resized = _h3_resize(img[:1], tw, th, "disabled")
                if not ref_vae.has_cached(resized):
                    if not offloaded_te:
                        _offload_text_encoder(clip, model)
                        offloaded_te = True
                    ref_vae.encode(resized)
                del resized
            for vf in (vids or {}).values():
                if vf is None or id(vf) in skip_vid_ids:
                    continue
                op_k = ("vid", id(vf), int(rlen))
                if op_k in seen_vis:
                    continue
                seen_vis.add(op_k)
                fc = _h3_temporal_shape(int(rlen))[0]
                vh, vw = int(vf.shape[1]), int(vf.shape[2])
                cw, ch = _h3_adapt_canvas(vw, vh)
                if vw * vh < cw * ch:
                    cw = max(_H3_CANVAS_MULT, round(vw / _H3_CANVAS_MULT) * _H3_CANVAS_MULT)
                    ch = max(_H3_CANVAS_MULT, round(vh / _H3_CANVAS_MULT) * _H3_CANVAS_MULT)
                frames = _h3_resize(vf, cw, ch, "disabled")
                if frames.shape[0] > fc:
                    frames = frames[:fc]
                nf = int(frames.shape[0])
                if nf >= 5:
                    while nf % 17 != 5:
                        nf -= 1
                    frames = frames[:nf]
                    if not ref_vae.has_cached(frames):
                        if not offloaded_te:
                            _offload_text_encoder(clip, model)
                            offloaded_te = True
                        ref_vae.encode(frames)
                del frames
        if ref_vae.misses > vis_misses_0:
            _offload_vae(ref_vae)

    # Stage 2: AudioVAE across all entries (resident once, then offloaded)
    if has_any_aud:
        aud_misses_0 = ref_audio_vae.misses
        vae_sr = int(getattr(ref_audio_vae, "audio_sample_rate", 32000))
        seen_aud = set()
        aud_items = []
        for _w_c, _h_c, _rlen, _rsz, _imgs, vids, vauds, auds in specs:
            if can_vis:
                for vk, vf in (vids or {}).items():
                    if vf is None:
                        continue
                    st = (vauds or {}).get("ref_video_audio_" + str(vk).rsplit("_", 1)[-1])
                    if st is not None and id(st) not in skip_aud_ids and isinstance(st, dict) and torch.is_tensor(st.get("waveform")):
                        ak = (id(st["waveform"]), int(st.get("sample_rate") or vae_sr), vae_sr)
                        if ak not in seen_aud:
                            seen_aud.add(ak)
                            aud_items.append(st)
            for a in (auds or {}).values():
                if a is not None and id(a) not in skip_aud_ids and isinstance(a, dict) and torch.is_tensor(a.get("waveform")):
                    ak = (id(a["waveform"]), int(a.get("sample_rate") or vae_sr), vae_sr)
                    if ak not in seen_aud:
                        seen_aud.add(ak)
                        aud_items.append(a)
        if aud_items:
            import comfy.audio as _ca  # noqa: PLC0415
            for a in aud_items:
                wf = a["waveform"]
                asr = int(a.get("sample_rate") or vae_sr)
                if asr != vae_sr:
                    wf = _ca.resample(wf, asr, vae_sr)
                x_in = wf[:1].movedim(1, -1)
                if not ref_audio_vae.has_cached(x_in):
                    if not offloaded_te:
                        _offload_text_encoder(clip, model)
                        offloaded_te = True
                    ref_audio_vae.encode(x_in)
                del x_in, wf
        if ref_audio_vae.misses > aud_misses_0:
            _offload_vae(ref_audio_vae)


def _ram_room(nbytes, label, evict_active=False):
    """Ask ComfyUI for `nbytes` of free RAM before a big allocation that is not a model.

    ComfyUI keeps RAM copies ("pins") of every model it has loaded and gives them
    back under pressure -- between nodes, or when another model is pinned. The
    whole chain runs inside ONE node, so before the take decode or the upsample
    nothing ever asks: the hop DiT and the text encoder sit pinned while the film
    buffers grow, and a box with less RAM than this one runs out. This is the same
    call ComfyUI makes for its own caches; a dropped pin reloads from disk when the
    model is next used. Older cores without it: no-op."""
    f = getattr(mm, "ensure_pin_budget", None)
    if f is None or int(nbytes) <= 0:
        return None
    try:
        import comfy.system_memory as _sm  # noqa: PLC0415
        before = _sm.virtual_memory_available()
        ok = f(int(nbytes), evict_active=bool(evict_active))
        after = _sm.virtual_memory_available()
    except Exception as e:  # noqa: BLE001
        print(f"[{TAG}] RAM for {label}: not asked ({e!r})", flush=True)
        return None
    gb = 1024.0 ** 3
    msg = (f"[{TAG}] RAM for {label}: {nbytes / gb:.1f} GB needed, "
           f"{before / gb:.1f} GB available")
    if after - before > 256 * 1024 ** 2:
        msg += (f" -> {after / gb:.1f} GB after ComfyUI dropped RAM copies of models "
                "not in use (they reload from disk when next used)")
    if not ok:
        msg += "; WARNING: could not free enough, this step may run out of RAM"
    print(msg, flush=True)
    return ok


@_st.timed("VAE decode")
def _decode_av(video_vae, audio_vae, latent, skip_audio=False):
    v_lat = latent
    drop_f = 0
    expected_f = 0
    v_pre = latent.pop("_vae_prefix", None) if isinstance(latent, dict) else None
    if isinstance(v_pre, torch.Tensor):
        try:
            l_parts = _latents.from_dict(latent)
            if l_parts and len(l_parts) >= 2:
                v_cur = _stream_5d(l_parts[0])
                v_pre = v_pre.to(device=v_cur.device, dtype=v_cur.dtype)
                t_cur = int(v_cur.shape[2])
                if (v_pre.ndim == 5 and int(v_pre.shape[2]) == 5 and t_cur >= 7
                        and tuple(v_cur.shape[1:2]) + tuple(v_cur.shape[3:])
                        == tuple(v_pre.shape[1:2]) + tuple(v_pre.shape[3:])):
                    v_cat = torch.cat([v_pre, v_cur], dim=2)
                    c_parts = list(l_parts)
                    c_parts[0] = v_cat
                    v_lat = dict(latent)
                    v_lat["samples"] = _latents.rebuild(latent["samples"], c_parts)
                    drop_f = 17
                    expected_f = ((t_cur - 2) // 5) * 17 + 5
        except Exception:
            v_lat = latent
            drop_f = 0
    imgs = VAEDecode().decode(video_vae, v_lat)[0]
    if drop_f > 0 and int(imgs.shape[0]) == expected_f + drop_f:
        imgs = imgs[drop_f:]
    if skip_audio or audio_vae is None:
        n_f = int(imgs.shape[0]) if isinstance(imgs, torch.Tensor) and imgs.ndim >= 1 else 1
        sr = int(_alock.VAE_SR)
        audio = {
            "waveform": torch.zeros((1, 2, max(1, int(round(n_f / float(FPS) * sr)))),
                                    dtype=torch.float32),
            "sample_rate": sr,
        }
    else:
        audio = vae_decode_audio(audio_vae, latent)
    return imgs, audio


def _grid_frames(latent, height, width):
    """Frames the H3 video VAE returns for this hop latent, when it sits on the
    17k+5 grid (T = 5k+2) at this canvas size (x16); else None."""
    try:
        parts = _latents.from_dict(latent)
        if not parts or len(parts) < 2:
            return None
        v = _stream_5d(parts[0])
        t, h, w = int(v.shape[2]), int(v.shape[3]), int(v.shape[4])
    except Exception:  # noqa: BLE001
        return None
    if t < 2 or (t - 2) % 5 or (h * 16, w * 16) != (int(height), int(width)):
        return None
    return ((t - 2) // 5) * 17 + 5


def _decode_audio_only(audio_vae, latent, height, width):
    """The upscale 2nd pass replaces the last hop's pass-1 frames, so only its
    sound is decoded. -> (stand-in frames, audio) or None (decode normally).
    The stand-in is one black frame expanded to the decoded length: no memory,
    never delivered (a 2nd pass that does not run decodes the hop for real)."""
    if audio_vae is None or not isinstance(latent, dict):
        return None
    nf = _grid_frames(latent, height, width)
    if nf is None:
        return None
    a_lat = {k: v for k, v in latent.items() if k != "_vae_prefix"}
    audio = vae_decode_audio(audio_vae, a_lat)
    imgs = torch.zeros((1, int(height), int(width), 3), dtype=torch.float32).expand(
        nf, int(height), int(width), 3)
    return imgs, audio


def _resample_wav(wav, src_sr, dst_sr):
    src_sr, dst_sr = int(src_sr), int(dst_sr)
    if src_sr == dst_sr:
        return wav
    return _music.resample(wav, src_sr, dst_sr)


_MASTER_AUDIO_CACHE = {}


def _prepare_master_audio(path, start_s=0.0):
    """Load the take once: stereo, native rate kept, plus a 32 kHz copy."""
    resolved = _media.resolve(path, kinds={"audio", "video"})
    off_req = max(0.0, float(start_s or 0.0))
    cache_key = None
    if resolved:
        try:
            st = os.stat(resolved)
            cache_key = (os.path.normcase(os.path.normpath(resolved)), int(st.st_mtime_ns),
                         int(st.st_size), round(off_req, 6))
            hit = _MASTER_AUDIO_CACHE.get(cache_key)
            if hit is not None:
                return dict(hit)
        except OSError:
            cache_key = None

    got = _media.load_audio(path)
    if got is None:
        raise ValueError(
            f"{TAG}: master_audio_file {path!r} did not load. The file has to "
            "resolve under h3_refs the same way voice_file does.")
    wav = _alock.force_stereo(got["waveform"].contiguous().cpu())
    sr = int(got["sample_rate"])
    full_s = float(wav.shape[-1]) / float(sr) if sr else 0.0
    off = off_req
    if off > 0.0:
        cut = int(round(off * sr))
        if cut >= int(wav.shape[-1]):
            raise ValueError(
                f"{TAG}: master_audio_start_s is {off:.2f}s but "
                f"master_audio_file is {full_s:.2f}s long, so the window "
                f"opens past the end of the take.")
        wav = wav[..., cut:].contiguous()
        off = cut / float(sr)
    wav32 = _resample_wav(wav, sr, _alock.VAE_SR)
    digest = _store.audio_digest({"waveform": wav, "sample_rate": sr})
    print(f"[{TAG}] master_audio_file: loaded {path!r} "
          f"({full_s:.2f}s at {sr} Hz, stereo)"
          + (f"; window opens at {off:.2f}s, "
             f"{wav.shape[-1] / sr:.2f}s usable" if off > 0.0 else ""),
          flush=True)
    res = {"path": path, "wav": wav, "sr": sr, "wav32": wav32,
           "wav32_driver": wav32, "driver_note": "",
           "digest": digest, "offset": off, "full_s": full_s}
    if cache_key is not None:
        if len(_MASTER_AUDIO_CACHE) >= 2:
            _MASTER_AUDIO_CACHE.pop(next(iter(_MASTER_AUDIO_CACHE)), None)
        _MASTER_AUDIO_CACHE[cache_key] = dict(res)
    return res


def _with_master_audio_driver(locked, driver_spec=""):
    """Attach optional vocal-stem lip-sync driver while keeping `wav` as unmodified mix."""
    drv_raw = str(driver_spec or "").strip()
    if locked is None or not drv_raw:
        return locked
    out = dict(locked)
    wav, sr, off = out["wav"], int(out["sr"]), float(out.get("offset") or 0.0)
    if drv_raw.lower() in ("auto:vocals", "__auto_vocals__", "vocals"):
        voc, vnote = _alock.separate_vocals_driver(wav, sr, cache_key=f"{out['digest']}:vocals")
        if voc is not None:
            out["wav32_driver"] = _resample_wav(_alock.force_stereo(voc), sr, _alock.VAE_SR)
            out["digest"] = _store.audio_digest({"waveform": voc, "sample_rate": sr}) + "+voc"
            out["driver_note"] = f"; lip-sync driver = {vnote}"
        else:
            out["driver_note"] = f"; vocal driver fallback to full mix ({vnote})"
    else:
        got_d = _media.load_audio(drv_raw)
        if got_d is None:
            raise ValueError(
                f"{TAG}: vocal lip-sync driver {drv_raw!r} did not load from h3_refs/.")
        dwav = _alock.force_stereo(got_d["waveform"].contiguous().cpu())
        dsr = int(got_d["sample_rate"])
        if off > 0.0:
            dcut = min(int(dwav.shape[-1]), int(round(off * dsr)))
            dwav = dwav[..., dcut:].contiguous()
        dwav = _alock.fit_samples(dwav, max(1, int(round(float(wav.shape[-1]) / float(sr) * dsr))))
        out["wav32_driver"] = _resample_wav(dwav, dsr, _alock.VAE_SR)
        out["digest"] = _store.audio_digest({"waveform": dwav, "sample_rate": dsr}) + "+stem"
        out["driver_note"] = f"; lip-sync driver = {drv_raw!r} (final MP4 keeps full mix)"
    print(f"[{TAG}] master_audio_file{out['driver_note']}", flush=True)
    return out


def _encode_locked_slice(audio_vae, wav32, t0, t1, audio_latent_len):
    """VAE-encode one hop's window of the 32 kHz take. -> audio latent tensor."""
    start, end = _alock.sample_range(t0, t1, _alock.VAE_SR)
    picture_n = max(1, end - start)
    grid_n = _alock.grid_samples(audio_latent_len, _alock.VAE_SR)
    enc_n = max(picture_n, grid_n)
    enc = _alock.fit_samples(wav32, start + enc_n)[..., start:start + enc_n]
    # song_lock: encode [B, T, C]. wav32 is [C, T].
    batch = enc.unsqueeze(0).movedim(1, -1)
    try:
        z = audio_vae.encode(batch)
    except Exception as e:
        raise RuntimeError(
            f"{TAG}: audio VAE encode for master_audio_file failed ({e!r}). "
            "The lock follows PromptMasterLD song_lock.py "
            "(encode at 32 kHz on the 40 Hz grid). If this ComfyUI's "
            "audio VAE uses a different signature, that is a version "
            "mismatch -- report this error."
        ) from e
    got = int(z.shape[-1])
    if got < int(audio_latent_len):
        extra = int(math.ceil(
            (int(audio_latent_len) - got + 1) * _alock.VAE_SR / _alock.AUDIO_HZ))
        enc2 = _alock.fit_samples(wav32, start + enc_n + extra)[
            ..., start:start + enc_n + extra]
        z = audio_vae.encode(enc2.unsqueeze(0).movedim(1, -1))
        got = int(z.shape[-1])
    if got < int(audio_latent_len):
        raise RuntimeError(
            f"{TAG}: audio VAE produced {got} steps, hop needs "
            f"{int(audio_latent_len)}. The take window was "
            f"{t0:.3f}s-{t1:.3f}s.")
    return z[..., :int(audio_latent_len)]


def _splice_locked_audio(latent, z_audio, carry=None, carry_frames=0, hop_frames=0):
    """Replace the hop's audio latent and freeze it. Video stays live.

    ht_seam_fix: `carry` is the previous hop's audio latent. Its last steps,
    covering `carry_frames` of this hop's `hop_frames`, replace the opening of
    `z_audio`, so the frozen sound over the overlap is the sound the film
    already has (the same tail Motion-Context pins on the conditioning), and
    the draft only speaks after it. The video mask is then ANDed with any
    existing noise_mask instead of overwriting it (the _alock pattern)."""
    import comfy.nested_tensor as nt
    parts = _latents.from_dict(latent)
    if parts is None or len(parts) < 2:
        raise RuntimeError(
            f"{TAG}: master_audio_file splice needs a joint AV latent "
            f"(video+audio); got {type((latent or {}).get('samples')).__name__}.")
    video, audio = parts[0], parts[1]
    z = z_audio.to(device=audio.device, dtype=audio.dtype)
    if int(z.shape[-1]) != int(audio.shape[-1]):
        raise RuntimeError(
            f"{TAG}: locked audio latent length {int(z.shape[-1])} != "
            f"hop audio length {int(audio.shape[-1])}.")
    # Match batch/leading dims; take the first encoded copy if we produced extra.
    while z.dim() < audio.dim():
        z = z.unsqueeze(0)
    while z.dim() > audio.dim():
        z = z[0]
    if tuple(z.shape[:-1]) != tuple(audio.shape[:-1]):
        try:
            z = z.expand(audio.shape)
        except RuntimeError as e:
            raise RuntimeError(
                f"{TAG}: locked audio shape {tuple(z.shape)} will not fit "
                f"hop audio {tuple(audio.shape)} ({e}).") from e
    if carry is not None and int(carry_frames) > 0 and int(hop_frames) > 0:
        a_len = int(z.shape[-1])
        k = int(round(int(carry_frames) * a_len / float(int(hop_frames))))
        c = carry.to(device=z.device, dtype=z.dtype)
        while c.dim() > z.dim():
            c = c[0]
        while c.dim() < z.dim():
            c = c.unsqueeze(0)
        k = max(0, min(k, a_len, int(c.shape[-1])))
        if k and tuple(c.shape[:-1]) == tuple(z.shape[:-1]):
            z = z.clone()
            z[..., :k] = c[..., -k:]
            print(f"[{TAG}] sound lock keeps the previous hop's last {k} audio steps "
                  f"({int(carry_frames)}f overlap); the draft speaks after them", flush=True)
        elif k:
            print(f"[{TAG}] WARNING: sound carry skipped, previous audio "
                  f"{tuple(c.shape)} vs {tuple(z.shape)}", flush=True)
    parts[1] = z
    out = dict(latent)
    out["samples"] = _latents.rebuild(latent["samples"], parts)
    # song_lock polarity: ones on video (denoise), zeros on audio (freeze).
    v_shape = (1, 1) + tuple(int(d) for d in video.shape[2:])
    a_shape = (1, 1) + tuple(int(d) for d in audio.shape[2:])
    vmask = torch.ones(v_shape, device=video.device, dtype=torch.float32)
    amask = torch.zeros(a_shape, device=audio.device, dtype=torch.float32)
    _alock.assert_mask_polarity(vmask, amask)
    prev = latent.get("noise_mask") if carry is not None else None
    if prev is not None:
        try:
            pv = list(prev.unbind())[0]
            vmask = vmask * pv.to(device=vmask.device, dtype=vmask.dtype)
        except Exception as e:
            raise RuntimeError(
                f"{TAG}: the sound lock could not AND with the existing noise "
                f"mask ({e}).") from e
    out["noise_mask"] = nt.NestedTensor((vmask, amask))
    return out


def _with_audio(latent, z_audio):
    """`latent` with exactly this audio latent; everything else as it is."""
    parts = _latents.from_dict(latent)
    z = z_audio.to(device=parts[1].device, dtype=parts[1].dtype)
    if tuple(z.shape) != tuple(parts[1].shape):
        raise RuntimeError(f"{TAG}: the drafted sound {tuple(z.shape)} does not fit this hop's "
                           f"{tuple(parts[1].shape)}")
    out = dict(latent)
    out["samples"] = _latents.rebuild(latent["samples"], [parts[0], z.clone()] + list(parts[2:]))
    return out


def _hold_drafted_sound(latent, z_audio):
    """The hop's latent with the drafted sound in it, held through sampling; frames already
    held from the hop before stay held. -> (latent, the mask with only the sound held)."""
    import comfy.nested_tensor as nt  # noqa: PLC0415
    held = latent.get("noise_mask")
    out = _splice_locked_audio(_with_audio(latent, z_audio), z_audio)
    sound_only = out["noise_mask"]
    if held is not None:
        v, a = list(sound_only.unbind())[:2]
        hv = list(held.unbind())[0].to(device=v.device, dtype=v.dtype)
        out["noise_mask"] = nt.NestedTensor((v * hv, a))
    return out, sound_only


def _sound_draft_hop(plain, cond, *, frames, seed, sampler, sigmas, overlap_n, audio_ctx,
                     before=None, before_audio=None):
    """One hop drawn small by the plain model -> its joint latent on the CPU.
    `before`: the small latent of the hop it continues, or None. `before_audio`: that hop's
    audio latent, held over the overlap so both hops have the same sound there; None = the
    hop does not carry the sound on."""
    from comfy_extras.nodes_minimax_h3 import _empty_av_latent  # noqa: PLC0415
    lat = _empty_av_latent(_sound_draft.SIZE[0], _sound_draft.SIZE[1], int(frames))[0]
    if not isinstance(lat, dict):
        lat = {"samples": lat}
    cond = _cond_unpinned(cond)          # those frames are full size
    if (before is not None and _motion_context_cls() is not None
            and str(overlap_n) in MC_CONTEXT_LENGTHS):
        cond, _m = _pin_continue(
            cond, lat, None, None, overlap_n, before, None, None, audio_ctx=audio_ctx,
            mode="motion_context", picture_only=before_audio is None)
        lat = _pin_inpaint_head(lat, before, overlap_n)[0]
    k = 0
    if before_audio is not None:
        lat, k = _lock_audio_head(lat, before_audio, overlap_n, int(frames))
    guider = _result(_core_call(BasicGuider, "the sound draft guider",
                                model=plain, conditioning=cond))[0]
    noise = _result(_core_call(RandomNoise, "the sound draft noise",
                               noise_seed=_sound_draft.seed_for(seed)))[0]
    out = _result(_core_call(
        SamplerCustomAdvanced, "the sound draft sampler",
        noise=noise, guider=guider, sampler=sampler, sigmas=sigmas, latent_image=lat))[0]
    out = {"samples": out["samples"].cpu()}
    if k:                                # held, but rounded on its way through the sampler
        a = _latents.from_dict(out)[1].clone()
        a[..., :k] = _latents.from_dict(lat)[1][..., :k].to(device=a.device, dtype=a.dtype)
        out = _with_audio(out, a)
    if not all(bool(torch.isfinite(t).all()) for t in out["samples"].unbind()):
        raise RuntimeError(f"{TAG}: the sound draft came out broken (not a number). Pick "
                           "another sound_draft model, or off.")
    return out


def _splice_dialogue_audio(latent, z_audio, steps_mask):
    """Freeze the hop's audio to `z_audio` where `steps_mask` < 1. Video stays live.

    `steps_mask` is dialogue_lock.mask_steps: per audio-latent step, 0 frozen,
    1 generative, feathered between. Where it is 1 the latent keeps its own
    audio (a Motion-Context head stays the carried sound). Any noise_mask
    already on the latent is combined, not replaced: video ANDed, audio by the
    minimum, so a frozen head stays frozen."""
    import comfy.nested_tensor as nt
    parts = _latents.from_dict(latent)
    if parts is None or len(parts) < 2:
        raise RuntimeError(f"{TAG}: dialogue_lock needs a joint AV latent (video+audio).")
    video, audio = parts[0], parts[1]
    z = z_audio.to(device=audio.device, dtype=audio.dtype)
    while z.dim() < audio.dim():
        z = z.unsqueeze(0)
    while z.dim() > audio.dim():
        z = z[0]
    if int(z.shape[-1]) != int(audio.shape[-1]):
        raise RuntimeError(f"{TAG}: dialogue audio latent length {int(z.shape[-1])} != "
                           f"hop audio length {int(audio.shape[-1])}.")
    if tuple(z.shape[:-1]) != tuple(audio.shape[:-1]):
        z = z.expand(audio.shape)
    m = steps_mask.to(device=audio.device, dtype=torch.float32).reshape(-1)
    if int(m.shape[0]) != int(audio.shape[-1]):
        raise RuntimeError(f"{TAG}: dialogue mask has {int(m.shape[0])} steps, audio "
                           f"{int(audio.shape[-1])}.")
    keep = (m < 1.0).view(*([1] * (audio.dim() - 1)), -1)
    parts[1] = torch.where(keep, z, audio)
    out = dict(latent)
    out["samples"] = _latents.rebuild(latent["samples"], parts)
    v_shape = (1, 1) + tuple(int(d) for d in video.shape[2:])
    a_shape = (1, 1) + tuple(int(d) for d in audio.shape[2:])
    vmask = torch.ones(v_shape, device=video.device, dtype=torch.float32)
    amask = m.view(*([1] * (len(a_shape) - 1)), -1).expand(a_shape).clone()
    prev = latent.get("noise_mask")
    if prev is not None:
        try:
            pv, pa = list(prev.unbind())[0], list(prev.unbind())[1]
            vmask = vmask * pv.to(device=vmask.device, dtype=vmask.dtype)
            amask = torch.minimum(amask, pa.to(device=amask.device, dtype=amask.dtype))
        except Exception as e:
            raise RuntimeError(f"{TAG}: dialogue_lock could not combine with the existing "
                               f"noise mask ({e}).") from e
    out["noise_mask"] = nt.NestedTensor((vmask, amask))
    return out


def _mean_anchor(sampled, ref, strength, skip=0, ramp=0):
    """ht_seam_fix: pull a hop's video latent means onto hop 1's.

    H3 packs 17 frames into 5 latents (1,4,4,4,4), and each position in that
    block sits at its own level (the 17-frame pulse), so the reference is a
    [C, 5] table: per channel, per block position. `ref=None` measures and
    returns it (hop 1). Otherwise each latent frame moves by `strength` of its
    position's offset from the reference. Mean only, video only; audio and
    any noise_mask ride through untouched. -> (sampled, table)"""
    parts = _latents.from_dict(sampled)
    if parts is None or len(parts) < 1:
        return sampled, ref
    v = parts[0]
    if v.dim() != 5:
        return sampled, ref
    t = int(v.shape[2])
    vf = v.float()
    cur = torch.zeros((int(v.shape[1]), 5), dtype=torch.float32, device=v.device)
    for p in range(5):
        idx = list(range(p, t, 5))
        if idx:
            cur[:, p] = vf[:, :, idx].mean(dim=(0, 2, 3, 4))
    if ref is None:
        return sampled, cur.detach().cpu()
    off = (ref.to(cur.device) - cur) * float(strength)
    shift = torch.stack([off[:, i % 5] for i in range(t)], dim=1)  # [C, T]
    if int(skip) > 0 or int(ramp) > 0:
        # ht_seam_fix v2: the carried overlap latents are the previous hop's
        # frames again; moving them made a step against what was just shown.
        w = torch.tensor([min(1.0, max(0.0, (i - int(skip) + 1) / float(int(ramp) + 1)))
                          for i in range(t)], dtype=shift.dtype, device=shift.device)
        shift = shift * w.view(1, t)
    parts = list(parts)
    parts[0] = (vf + shift.view(1, -1, t, 1, 1)).to(v.dtype)
    out = dict(sampled)
    out["samples"] = _latents.rebuild(sampled["samples"], parts)
    print(f"[{TAG}] latent mean anchor: max offset {float(off.abs().max()):.4f} "
          f"(x{float(strength)})", flush=True)
    return out, ref


# How many of the frozen head's last steps ramp back up to full denoise under
# refine_head=freeze. Two: enough that the held region does not end on a hard
# edge, short enough that it stays INSIDE the head and never reaches a frame
# anyone sees. It is not a lever and does not want to be one -- the lever for
# where the refine starts is `refine_blend`, which works on delivered frames.
REFINE_HEAD_RAMP = 2


# The speed preset. One table, one place: "make turbo actually work" later means
# editing a row here, not unpicking branches through the refine block.
#
# NOTHING AUTO-DETECTS. A ModelPatcher carries no name -- `_model_fingerprint`
# returns a content hash of the patched weight keys and the attention scalars,
# which can tell two checkpoints apart but cannot tell you either one is
# distilled. So the mode is DECLARED by the person on the rail, and the log
# prints the fingerprint beside it so a run can be attributed afterwards.
#
# `regular` is empty by construction -- the widgets, untouched -- so a graph
# built before this widget existed renders byte-identically.
#
# `turbo` is a distilled few-step base, and the honest state of that row is that
# MOST OF IT IS UNMEASURED. What is measured, on matched runs at a pinned seed,
# is that a turbo base is the degrader: junction MAE 8.40-10.85 and climbing hop
# over hop, against 2.07-4.02 flat for the plain hybrid over 9-10 hops. The
# turbo checkpoint went into the BASE loader only and the chain still collapsed,
# so it compounds through the conditioning path and not through the latent, and
# there is no corner of this loop where turbo is free. The preset does not claim
# to fix that.
#
# The row is ONE entry, refine_align=hop_tail: `denoise` builds an INDEPENDENT
# grid --
# int(steps/denoise) steps, keep the last steps+1 -- so the published 2/0.50 is
# the tail of a 4-step grid whatever the hop sampled, and its closing stride
# (0.8 -> 0) is wider in sigma than any step an 8-step hop takes. A distilled
# trunk is only accurate at the sigmas it was distilled for, so that stride is
# off-manifold by construction on exactly the bases this row is for; hop_tail
# re-runs the hop's own last sigmas instead, at identical cost.
#
# It belongs in the row and not in the default because the failure it fixes is
# a property of the BASE, not of the era's sampler fashion: an undistilled trunk
# is accurate everywhere, so `denoise` is fine there and stays the default --
# which also means a 2.1 graph reloads on the schedule it rendered under. That
# base-vs-fashion line is the whole admission test for this table: sampler,
# scheduler and step count are turbo-community fashion, they turn over every
# release, and a stamping preset that moved them would overwrite a choice the
# user made. They are deliberately absent and are not coming back.
#
# **refine_head=freeze was in this row and was REMOVED 2026-09-20.** Its
# evidence was a seam reading (1.9x/1.7x against 3.5x/7.3x), and CLAUDE.md is
# explicit that a seam measurement is corroboration, never the decision. The
# better reading is that freeze was compensating for the bug above: with
# `denoise` the refine entered hops 2+ at an off-grid sigma, so not refining the
# head was the lesser harm. hop_tail removes the cause, and the only end-to-end
# turbo evidence in this project -- a 7-hop chain on a turbo merge, hop_tail
# with refine_head=refine -- came out clean where the unrefined arm was crunchy.
# Freezing the head there would have cost grain for a seam fix already made.
# Every field a row leaves out passes the widget straight through.
SPEED_MODES = {
    "regular": {},
    "turbo": {"refine_align": "hop_tail"},
}

# Stated with the mode, once per run, so the console carries the cost of the
# choice next to the choice. There is no silent correction anywhere in this
# path: every field the table moves is named in the log with the value the
# widget read.
SPEED_MODE_NOTES = {
    "turbo": ("a turbo base measured ~2.5x the seam error of a plain hybrid "
              "and climbing (junction MAE 8.40-10.85 vs 2.07-4.02 over 9-10 "
              "hops); the refine pass reduces that, it does not undo it"),
}


def _apply_speed_mode(mode, values):
    """(effective_values, [(field, widget_value, preset_value)]) for one mode.

    A new dict rather than a mutation, and the report lists only what actually
    MOVED -- so `regular`, and a turbo row whose value the widget already
    carries, both print nothing and both key identically to a run without the
    preset. An unknown mode falls back to the widgets rather than raising: the
    preset is an accelerator, and a typo in it is not worth losing a queue over.
    """
    table = SPEED_MODES.get(str(mode)) or {}
    out = dict(values)
    moved = []
    for field in sorted(table):
        if field in out and out[field] != table[field]:
            moved.append((field, out[field], table[field]))
            out[field] = table[field]
    return out, moved


def _stream_5d(t):
    """Video latent as [B,C,T,H,W]."""
    if t.ndim == 4:
        t = t.unsqueeze(0)
    if t.ndim != 5:
        raise RuntimeError(
            f"{TAG}: expected video latent [B,C,T,H,W], got {tuple(t.shape)}")
    return t


def _stream_audio(t):
    """Audio latent as [B,C,2,T40]."""
    if t.ndim == 3:
        t = t.unsqueeze(0)
    if t.ndim != 4:
        raise RuntimeError(
            f"{TAG}: expected audio latent [B,C,2,T], got {tuple(t.shape)}")
    return t


def _refine_head_freeze(latent, overlap_n, freeze_head=True, freeze_audio=True):
    """Hold the pinned overlap head, the audio stream, or both, out of the
    refine.

    Measured, not assumed. On an 8x8-pooled (geometry-only) frame difference a
    stock chain's joins are indistinguishable from ordinary motion -- 1.00x
    against its own neighbourhood. Every refine mode puts them at 2.4-2.8x, and
    the size does NOT track refine_denoise: 0.20 measures 2.75x and 0.50
    measures 2.41x. Texture moves far less (0.94x -> 1.4-1.6x), so what the
    refine breaks at the join is position, not grain. What is constant across
    those runs is that the head goes through an extra, independently-noised pass
    that the tail it has to continue never saw.

    THE RAMP LIVES INSIDE THE HEAD. The head is exactly the region the writer
    discards -- `incoming = imgs[drop_n:]` -- so latent step `v_steps` is the
    FIRST DELIVERED frame. Ramping forward from there puts a partial denoise on
    the first delivered frames of every hop, which is a texture dent precisely
    at the seam. The ramp climbs across the last steps OF the head instead, so
    the mask is already 1.0 by the time it reaches a frame anyone sees. Ramping
    on the delivered side is `refine_blend`'s job, and it does it on finished
    samples where it cannot dent anything.

    AUDIO IS HELD WHOLE, AND ON EVERY HOP. Leaving audio live while the video
    head was frozen produced a strained voice at the end of each hop; mirroring
    the video mask into the audio head made it worse. The defect is not WHICH
    audio is refined, it is that the audio stream acquires a BOUNDARY at all --
    at 40 Hz a latent step is 25 ms, and a magnitude jump between a held region
    and a refined one is audible as a warble. Holding it only on hops 2+ fixes
    nothing audible either: hop 1's voice is what every later hop's context pin
    continues, so the damage is applied once and then carried. Hence the audio
    hold is gated separately from the head hold and applies to hop 1 too.

    noise_mask polarity is 1 = denoise, 0 = freeze. ANDs with whatever mask is
    already there -- under master_audio_file that is the audio lock, and
    replacing it would hand the refine a live audio stream to re-cook.

    Returns (latent, v_steps, audio_held). v_steps is 0 when no head was frozen,
    which is not an error: hop 1 has no pinned head and an off-grid overlap has
    no whole number of latent steps. Audio can still be held in both of those
    cases, so callers must test both halves of the result.
    """
    import comfy.nested_tensor as nt  # noqa: PLC0415
    parts = _latents.from_dict(latent)
    if parts is None or len(parts) < 2:
        return latent, 0, False
    video = _stream_5d(parts[0])
    audio = _stream_audio(parts[1])
    t_total = int(video.shape[2])

    # A head that is off-grid, or long enough to swallow the hop, is no head.
    # That does not stop the audio hold, which needs neither.
    v_steps = (int(_rblend.whole_steps_for_frames(overlap_n) or 0)
               if freeze_head else 0)
    if v_steps and t_total <= v_steps + 1:
        v_steps = 0
    if not v_steps and not freeze_audio:
        return latent, 0, False

    vmask = torch.ones((1, 1) + tuple(int(d) for d in video.shape[2:]),
                       device=video.device, dtype=torch.float32)
    if v_steps:
        vmask[:, :, :v_steps] = 0.0
        # Ramp across the LAST steps of the head, never past its end. At least
        # one step stays fully frozen, or there is no held head left to hold.
        v_ramp = max(0, min(int(REFINE_HEAD_RAMP), v_steps - 1))
        for k in range(v_ramp):
            # Step (v_steps - v_ramp + k) climbs toward 1.0; step v_steps, the
            # first delivered one, is already 1.0 and stays that way.
            vmask[:, :, v_steps - v_ramp + k] = float(k + 1) / float(v_ramp + 1)

    ashape = (1, 1) + tuple(int(d) for d in audio.shape[2:])
    amask = (torch.zeros(ashape, device=audio.device, dtype=torch.float32)
             if freeze_audio
             else torch.ones(ashape, device=audio.device, dtype=torch.float32))

    prev = latent.get("noise_mask")
    if prev is not None:
        try:
            pv, pa = list(prev.unbind())[:2]
            vmask = vmask * pv.to(device=vmask.device, dtype=vmask.dtype)
            amask = amask * pa.to(device=amask.device, dtype=amask.dtype)
        except Exception as e:
            raise RuntimeError(
                f"{TAG}: the refine could not AND its hold with the existing "
                f"noise mask ({e}). Refusing to drop it -- that would let the "
                "refine re-cook locked audio.") from e
    out = dict(latent)
    out["noise_mask"] = nt.NestedTensor((vmask, amask))
    return out, v_steps, bool(freeze_audio)


def _build_lowsig_schedule(model, scheduler, steps, target):
    """Build a low-sigma tail schedule starting at `<= target` with `steps` steps.

    Samples a fine full-denoise schedule (`steps=80, denoise=1.0`) on `model`'s
    own `model_sampling` (including its `shift_video` curve), finds the first
    sigma `<= target`, and resamples `steps + 1` evenly spaced entries ending
    at `0.0`. Falls back to a linear ramp `[target .. 0.0]` if `BasicScheduler`
    is unavailable (e.g. in an offline CPU unit test stub).
    """
    k = max(1, int(steps))
    tgt = max(1e-4, float(target))
    full = None
    try:
        full = _result(_core_call(
            BasicScheduler, "the low-sigma refine schedule",
            model=model, scheduler=str(scheduler), steps=80,
            denoise=1.0))[0]
    except Exception:
        ms = getattr(getattr(model, "model", model), "model_sampling", None)
        sig_attr = getattr(ms, "sigmas", None)
        if isinstance(sig_attr, torch.Tensor) and sig_attr.numel() >= 2:
            s_hi = float(sig_attr[-1].item())
            full = torch.cat([
                torch.linspace(s_hi, 0.0, 81, dtype=torch.float32)[:-1],
                torch.zeros(1, dtype=torch.float32),
            ])
    if isinstance(full, torch.Tensor) and full.numel() >= 2:
        flat = full.detach().float().reshape(-1)
        below = [idx for idx in range(flat.numel() - 1) if 0.0 < float(flat[idx].item()) <= tgt + 1e-6]
        if below:
            tail = flat[below[0]:]
            if tail.numel() == k + 1:
                out = tail.clone()
                out[-1] = 0.0
                return out.to(device=full.device, dtype=full.dtype)
            # Interpolate `k` positive steps from `tail[0]` down to `tail[-2]`,
            # then close on `0.0`.
            s0 = float(tail[0].item())
            out = torch.linspace(s0, 0.0, k + 1, device=full.device, dtype=torch.float32)
            out[-1] = 0.0
            return out.to(dtype=full.dtype)
    out = torch.linspace(tgt, 0.0, k + 1, dtype=torch.float32)
    out[-1] = 0.0
    return out


def _refine_sampled(sampled, *, model, guider, sampler, scheduler,
                    steps, denoise, seed, sigma_cache, hop_no,
                    sampler_label="same", cond_label="base",
                    own_model=False, align="hop_tail",
                    hop_sigmas=None, hop_steps=0, lowsig_target=None):
    """Second low-denoise sample of a FINISHED hop latent.

    Every ratchet lever before this one acts at the join and acts by arithmetic:
    `pin_renorm` rescales a statistic, `pin_mech=reset` blends bands of a warped
    photograph. The measured failure was always the same -- the statistics held
    while the CONTENT walked -- and arithmetic cannot put content back.
    Re-sampling can, because it runs the model. That is the whole reason this
    exists and the reason it sits here rather than at the join.

    `align` picks WHERE on the noise curve those model evals land, and it is the
    whole of the turbo story.

    `denoise` is the original path and builds an INDEPENDENT schedule:
    `BasicScheduler(steps, denoise)` asks for `int(steps/denoise)` steps and
    keeps the last `steps+1`. At the published 2 / 0.50 / shift 12 that is the
    tail of a FOUR-step grid, `[0.9231, 0.8000, 0]`. But the hop was sampled on
    an EIGHT-step grid, `[1.0, .9882, .9730, .9524, .9231, .8780, .8, .6316,
    0]`. The two grids share only their endpoints. The refine re-enters at the
    hop's step-4 sigma and then takes two strides where the hop took four --
    and its closing stride is `0.8 -> 0`, a jump 27% larger in sigma than any
    step the hop itself ever took. On a plain base that reads as the documented
    "deliberately under-converged" texture pass. On a turbo LoRA or merge it is
    a different thing entirely: a few-step distillation is only accurate AT the
    sigmas it was distilled for, so an off-grid stride of that size is taken by
    a model that was never trained to take it, from a state it was never shown.
    That is the misalignment -- not the number of evals, and not `s0`, which a
    LoRA does not move at all (the sigma transform comes from `shift_video`,
    and a LoRA does not touch `model_sampling`).

    `hop_tail` -- the default -- fixes it by construction rather than by
    tuning: the refine simply RE-RUNS THE HOP'S OWN LAST `steps` SIGMAS.
    `refine_steps=2` against that 8-step hop gives `[0.8, 0.6316, 0]` -- same
    two evals, same cost, every one of them on the grid the trunk was distilled
    for, and the closing stride is exactly the hop's own closing stride. It
    needs no re-tuning when the base changes, because it is DERIVED from
    whatever schedule the base is running; swap turbo for plain, or 8 steps for
    4, and the refine follows. `refine_denoise` is unused here and the log says
    so.

    `denoise` is kept so an archived run reproduces bit-for-bit.

    The schedule is cached under a ("refine", steps, denoise, scheduler) tuple.
    The hop schedules are cached under a bare int, so the two can never collide
    -- which matters more than it looks: a collision would hand the refine pass
    the hop's full-denoise schedule and quietly re-render the hop from noise.
    `scheduler` is in the key because refine_scheduler can differ from the hop's:
    without it, flipping simple/sgm_uniform mid-chain would be served the first
    one's sigmas and the widget would do nothing. `hop_tail` needs none of that
    -- it slices a schedule that already exists.
    """
    sched_label = str(scheduler)
    denoise_label = f"denoise={float(denoise):.2f} "
    if str(align) == "lowsig":
        tgt = float(lowsig_target if lowsig_target is not None else denoise)
        ms_obj = getattr(getattr(model, "model", model), "model_sampling", model)
        unpatched_stock = bool(own_model and not getattr(model, "patches", None))
        key = ("refine_lowsig", int(steps), round(tgt, 4), str(scheduler),
               id(ms_obj), unpatched_stock)
        if key not in sigma_cache:
            if unpatched_stock:
                # An unpatched 30-step stock `refine_model` cannot converge from
                # 80% noise (`sigma=0.80`) in 2 Euler steps without washing out
                # skin highlights and saturation; cap its 2-step entry at
                # `sigma <= 0.45` (at `denoise=0.25` -> `0.45 -> 0.225 -> 0.0`).
                cap_sig = max(0.10, min(tgt * 1.8, 0.45))
                sigma_cache[key] = _build_lowsig_schedule(
                    model, scheduler, int(steps), cap_sig)
            else:
                sigma_cache[key] = _result(_core_call(
                    BasicScheduler, "the refine sigma schedule",
                    model=model, scheduler=str(scheduler), steps=int(steps),
                    denoise=float(tgt)))[0]
        r_sigmas = sigma_cache[key]
        sched_label = f"{scheduler} denoise={tgt:.2f} x{int(steps)}"
        denoise_label = f"denoise={tgt:.2f} "
    elif str(align) == "hop_tail" and hop_sigmas is not None:
        n_hop = int(hop_sigmas.shape[-1]) - 1
        # At least one of the hop's own steps always stays untouched. Without
        # the clamp `refine_steps >= hop_steps` would slice from sigma 1.0 and
        # the "refine" would silently become a full re-render -- the exact trap
        # the sigma-cache keys above were built to avoid.
        k = max(1, min(int(steps), n_hop - 1))
        if k != int(steps):
            print(f"[{TAG}] hop {hop_no}: refine steps {int(steps)} -> {k} "
                  f"(hop_tail holds one of the hop's {n_hop} steps back; "
                  f"a refine entering at sigma 1.0 is a re-render)", flush=True)
        r_sigmas = hop_sigmas[n_hop - k:]
        sched_label = f"hop_tail[-{k}] of {n_hop}"
        denoise_label = ""
    else:
        key = ("refine", int(steps), round(float(denoise), 4), str(scheduler))
        if key not in sigma_cache:
            sigma_cache[key] = _result(_core_call(
                BasicScheduler, "the refine sigma schedule",
                model=model, scheduler=str(scheduler), steps=int(steps),
                denoise=float(denoise)))[0]
        r_sigmas = sigma_cache[key]
    # An independent seed. Re-noising on the hop's own seed would push along the
    # direction the hop already travelled, which is a weaker perturbation than a
    # fresh draw -- it would read as "refine barely did anything" and be
    # indistinguishable from the lever not working.
    r_noise = _result(_core_call(
        RandomNoise, "the refine noise source",
        noise_seed=(int(seed) ^ 0x5EF1) & 0x7FFFFFFF))[0]
    print(f"[{TAG}] hop {hop_no}: refine {int(r_sigmas.shape[-1]) - 1} steps "
          f"{denoise_label}"
          f"sigma={float(r_sigmas[0]):.4f}->0 "
          f"[{sampler_label}/{sched_label}, cond={cond_label}"
          + (", refine_model" if own_model else "") + "]", flush=True)
    return _result(_core_call(
        SamplerCustomAdvanced, "the refine sampler",
        noise=r_noise, guider=guider, sampler=sampler,
        sigmas=r_sigmas, latent_image=sampled))[0]

# Realism boost (2-Pass):
#   Pass 1: Low-Res Base/Turbo generation at canvas resolution (1.0 -> 0.0, full
#           clean audio in one shot, cached in HopStore).
#   3D Latent Upscale: Pure size-up via the 3D conv latent upscaler
#                      (models/latent_upscale_models, no LoRA / no denoise during size-up).
#   Pass 2: High-Res Refine pass on the Boost LoRA stack (LMS 0.5 + Realism-People 1.0
#           + H3AdaLNLoRAFix), paired with Pass 1's finished audio.
BOOST_DEFAULT_MEGAPIXELS = 1.0
BOOST_DEFAULT_DENOISE = 0.30


def _boost_auto_denoise(steps: int) -> float:
    """Dynamic 2nd-pass schedule fraction scaled to `steps` on H3's shift=12 curve.

    In BasicScheduler('simple'), `total = int(steps / denoise)`:
    - 1 step  -> 0.20 (sigma [0.75, 0.0], classic 1-step upscale recipe)
    - 2 steps -> 0.20 (last 2 of 10 steps: [0.75, 0.60, 0.0], LokkenJP 2-step soft recipe)
    - 3 steps -> 0.30 (last 3 of 10 steps: [0.8372, 0.75, 0.5714, 0.0], LokkenJP 3-step default)
    - 4 steps -> 0.35 (last 4 of 11 steps: [0.8615, 0.80, 0.7059, 0.5217, 0.0])
    - 5+ steps -> scales smoothly along `steps / (steps + 7)` capped at 0.50.
    """
    s = max(1, int(steps or 3))
    if s <= 2:
        return 0.20
    if s == 3:
        return 0.30
    if s == 4:
        return 0.35
    return round(min(0.50, s / (s + 7.0)), 2)
# (file, strength) per slot: LMS 0.5 under People 1.0. A default only lands
# when the file is actually installed. Slot 3 ships empty.
BOOST_LORA_DEFAULTS = (
    ("minimax_h3_lms_v1.0_r64.safetensors", 0.5),
    ("h3-realism-people-t2v-i2v-r2v.safetensors", 1.0),
    ("None", 1.0),
)
# One Core loader per slot, kept for the process, so a re-queue re-uses the
# LoRA it already read instead of going back to disk. Core caches per instance.
_BOOST_LOADERS = {}

# The chain's upsample re-draw: Open-H3-Regenerate-2K LoRA strength (0.25 by
# default; 0 skips the re-draw and only enlarges with the 3D latent upscaler).
UPSAMPLE_DENOISE = 0.8
# upsample_steps widget: the Regen2K / ic re-draw in 3 steps (the recipe) or 2
# (about a third faster; ic starts one grid point later). A wired
# HTCUpsampleSettings node keeps its own steps.
UPSAMPLE_STEPS = ("3 (recipe)", "2 (faster)")
REGEN2K_DEFAULT_LORA = "open_h3_regenerate_2k_r256pp_bf16.safetensors"
REGEN2K_REFERENCE_LORA = "open_h3_regenerate_2k_bf16.safetensors"
REGEN2K_SEED = 42

# hand_tie: render and gate every section's previs before the first hop (see run()).
_HT_PREVIS_FIRST = True


def _regen2k_lora_choices():
    # The two re-draw methods first (Regen2K default, then ic), so ic is not
    # option 100+ below every LoRA file in models/loras (user 11-11: "no option
    # to choose r2k or ic"). Order only; the saved value is the string either way.
    rest = [c for c in _boost_lora_choices()
            if c not in ("None", REGEN2K_DEFAULT_LORA, "ic")]
    choices = [REGEN2K_DEFAULT_LORA, "ic"] + rest
    choices.append("None")
    for leg in ("regen2k", "recipe"):
        if leg not in choices:
            choices.append(leg)
    return choices


def _ic_selected(upsample_redraw):
    """upsample_redraw = 'ic' or an IC LoRA file: the in-context upsample."""
    s = str(upsample_redraw or "").strip()
    return s.lower() == "ic" or _ic.is_ic_lora(s)


def _apply_upsample_steps(settings, upsample_steps, redraw_on):
    """upsample_steps -> the settings the re-draw reads. Unwired settings and 3
    steps stay None (the shipped recipe, unchanged); 2 steps become {"steps": 2}.
    A wired settings node keeps its own steps."""
    try:
        n = int(str(upsample_steps or UPSAMPLE_STEPS[0]).split()[0])
    except ValueError:
        n = 3
    if not redraw_on:
        return settings
    if settings is not None:
        if n != 3 and int(settings.get("steps", 3)) != n:
            print(f"[{TAG}] upsample_steps {n} ignored: the wired upsample_settings "
                  f"node sets steps {int(settings.get('steps', 3))}", flush=True)
        return settings
    if n == 3:
        return None
    print(f"[{TAG}] upsample: re-draw in {n} steps (upsample_steps)", flush=True)
    return {"steps": n}


def _apply_upsample_sharpness(settings, sharpness):
    """upsample_sharpness -> the settings the latent upscale reads. Tier 1 with
    unwired settings stays None (the shipped recipe, unchanged); the widget
    wins over any sharpness already in the settings."""
    n = _tu.clamp_sharpness(sharpness)
    if n == _tu.SHARPNESS and (settings is None or "sharpness" not in settings):
        return settings
    return dict(settings or {}, sharpness=n)


FACE_PASS_MODES = ("auto", "on", "off")
DEROPE_MODES = ("off", "on")
DEROPE_CACHE_V = "derope_v1"


def _derope_film(master_imgs, spans, recs, hop_keys, hop_store, vae):
    """De-rope the assembled film one hop at a time (12-16). Each hop's frames are
    redrawn with that hop's own prompt, refs, dials model and seed, and never across
    a join (a join is a cut to the De-Roper). Results are cached under a key derived
    from the hop key, so a rerun served from the hop cache gets the same frames.
    -> (master_imgs, note, cache keys to keep)."""
    from . import derope as _D  # noqa: PLC0415
    from . import derope_node as _drn  # noqa: PLC0415
    keep, notes = [], []
    for i in sorted(spans):
        a, b = spans[i]
        if b - a < 9:
            continue
        hk = hop_keys[i] if (hop_keys and i < len(hop_keys)) else None
        dkey = (_store.hop_key(None, {"derope_of": hk, "v": DEROPE_CACHE_V,
                                      "smear": _D.SMEAR_REL, "start": _drn.START_SIGMA,
                                      "n": int(b - a)})
                if (hop_store is not None and hk) else None)
        if dkey and hop_store.has(dkey):
            meta = hop_store.meta(dkey) or {}
            if meta.get("derope_untouched"):
                notes.append(f"hop {i + 1}: nothing roped (cached)")
            else:
                got = hop_store.get(dkey)
                lo = int(meta.get("derope_lo", -1))
                if got is not None and 0 <= lo and a + lo + int(got[0].shape[0]) <= b:
                    master_imgs[a + lo:a + lo + int(got[0].shape[0])] = got[0].to(master_imgs.dtype)
                    notes.append(f"hop {i + 1}: de-roped frames from cache")
                else:
                    notes.append(f"hop {i + 1}: de-rope cache entry unreadable; left raw")
            keep.append(dkey)
            continue
        rec = recs.get(i)
        if rec is None:
            notes.append(f"hop {i + 1}: served from the hop cache before de-rope was on; "
                         f"left raw (re-render it to de-rope it)")
            continue
        print(f"[{TAG}] de-rope hop {i + 1} (frames {a}-{b - 1})", flush=True)
        raw = master_imgs[a:b]
        fixed, _rep = _drn.derope_clip(raw, rec["model"], rec["cond"], vae, sampler=rec["sampler"],
                                       sigmas=rec["sigmas"], seed=rec["seed"],
                                       sample_fn=_drn._sample_h3(rec["model"]))
        diff = (fixed.float() - raw.float()).abs().flatten(1).amax(1) > 1e-6
        changed = torch.nonzero(diff).flatten()
        if len(changed):
            lo, hi = int(changed[0]), int(changed[-1]) + 1
            master_imgs[a + lo:a + hi] = fixed[lo:hi].to(master_imgs.dtype)
            notes.append(f"hop {i + 1}: frames {a + lo}-{a + hi - 1} redrawn")
        else:
            lo = hi = -1
            notes.append(f"hop {i + 1}: nothing roped")
        if dkey:
            try:
                sil = torch.zeros((1, 2, 4800))
                if lo >= 0:
                    hop_store.put(dkey, master_imgs[a + lo:a + hi].float().cpu(), sil, 48000,
                                  meta={"derope_lo": lo})
                else:
                    hop_store.put(dkey, master_imgs[a:a + 1].float().cpu(), sil, 48000,
                                  meta={"derope_untouched": True})
                keep.append(dkey)
            except Exception as e:  # noqa: BLE001 -- a cache miss next time, not a lost film
                print(f"[{TAG}] de-rope hop {i + 1}: not cached ({e})", flush=True)
    return master_imgs, "; ".join(notes), keep


def _apply_face_pass(settings, face_pass):
    """The node's face_pass widget -> the settings the upsample reads. auto leaves
    the settings as they are (a wired settings node still decides; unwired = auto);
    on/off win over the settings node."""
    v = str(face_pass or "auto")
    if v not in FACE_PASS_MODES or v == "auto":
        return settings
    return dict(settings or {}, face_pass=v)


def _resolve_regen2k_lora(val):
    s = str(val or "").strip()
    if not s or s in ("regen2k", "recipe"):
        return REGEN2K_DEFAULT_LORA
    return s


REGEN2K_TEXT_DIM = 5120
REGEN2K_COND_MODES = ("none", "hop_text")
REGEN2K_DEFAULT_COND = "hop_text"


def _validate_upsample_redraw(upsample, upsample_redraw, regen2k_model,
                              upsample_dit=None, upsample_denoise=UPSAMPLE_DENOISE,
                              width=1344, height=768, model=None,
                              regen2k_seed=REGEN2K_SEED,
                              refine_model=None,
                              regen2k_cond=REGEN2K_DEFAULT_COND):
    """Validate upsample settings before the hop loop."""
    if str(upsample) != "on":
        return False
    cond_mode = str(regen2k_cond or REGEN2K_DEFAULT_COND).strip().lower()
    if cond_mode not in REGEN2K_COND_MODES:
        raise ValueError(
            f"{TAG}: unknown regen2k_cond {regen2k_cond!r} "
            f"(expected one of {list(REGEN2K_COND_MODES)})")
    base_m = (regen2k_model if regen2k_model is not None
              else upsample_dit if upsample_dit is not None
              else refine_model if refine_model is not None
              else model)
    if base_m is None:
        raise RuntimeError(
            f"{TAG}: upsample requires regen2k_model wired "
            f"(UNETLoader with minimax_h3_fl2va_pruned_int8_convrot, "
            f"{REGEN2K_DEFAULT_LORA}, lora_strength {UPSAMPLE_DENOISE:g}).")
    if _ic_selected(upsample_redraw):
        ic_name = _ic.pick_ic_lora(None if str(upsample_redraw).strip().lower() == "ic"
                                   else str(upsample_redraw).strip())
        # IC runs on upsample_dit when it is wired (its own model for the
        # re-draw), else on the MODEL wire's DiT with the hop LoRAs stripped.
        ic_dit = "upsample_dit" if upsample_dit is not None else "MODEL wire's DiT"
        if float(upsample_denoise) > 0.0:
            # files + that DiT, before any hop renders
            _ic.preflight(None, ic_name, needs_clip=False,
                          model=(upsample_dit if upsample_dit is not None else model))
        print(f"[{TAG}] upsample: ic (in-context) with {ic_name or 'NO IC LoRA FOUND'} on the "
              f"{ic_dit}, LoRAs off, hearing the film's soundtrack "
              "(upsample_denoise, regen2k_model and regen2k_cond do not apply)", flush=True)
        if min(int(width), int(height)) < 576:
            print(f"[{TAG}] WARNING: upsample on {int(width)}x{int(height)} (< 576p); "
                  "IC was trained on 576p/768p drafts", flush=True)
        return True
    lora_name = _resolve_regen2k_lora(upsample_redraw)
    if regen2k_model is not None and upsample_dit is not None:
        print(f"[{TAG}] upsample: regen2k_model wins over the wired upsample_dit",
              flush=True)
    print(f"[{TAG}] upsample: regen2k LoRA {lora_name} at strength "
          f"{float(upsample_denoise):g} (cond={cond_mode}, seed {int(regen2k_seed)}; "
          "sigmas in the upsample log)",
          flush=True)
    if min(int(width), int(height)) < 768:
        print(f"[{TAG}] WARNING: upsample on {int(width)}x{int(height)} "
              "(< 768p); Regen2K was trained on 768p drafts", flush=True)
    return True


def _snapshot_model_state(m):
    """Record adaln_t_table shape/values and object/weight patch sets before upsample."""
    if m is None:
        return None
    obj_p = dict(getattr(m, "object_patches", None) or {})
    obj_meta = {
        k: (tuple(int(x) for x in v.shape) if hasattr(v, "shape") else id(v))
        for k, v in obj_p.items()
    }
    w_keys = set((getattr(m, "patches", None) or {}).keys())
    w_counts = {
        k: len(v) if isinstance(v, (list, tuple)) else 1
        for k, v in (getattr(m, "patches", None) or {}).items()
    }
    dm = None
    if hasattr(m, "get_model_object"):
        try:
            dm = m.get_model_object("diffusion_model")
        except Exception:
            dm = None
    if dm is None:
        dm = getattr(getattr(m, "model", None), "diffusion_model", None)
    tab = getattr(dm, "adaln_t_table", None)
    tab_shape = (tuple(int(x) for x in tab.shape)
                 if (tab is not None and hasattr(tab, "shape")) else None)
    tab_clone = tab.detach().cpu().clone() if isinstance(tab, torch.Tensor) else None
    return {
        "object_patches": obj_meta,
        "patches_keys": w_keys,
        "patches_counts": w_counts,
        "adaln_shape": tab_shape,
        "adaln_tensor": tab_clone,
    }


def _verify_model_unmutated(m, snap):
    """Raise RuntimeError if `m`'s adaln_t_table, object_patches, or patches changed."""
    if m is None or snap is None:
        return
    cur = _snapshot_model_state(m)
    if cur["adaln_shape"] != snap["adaln_shape"]:
        raise RuntimeError(
            f"{TAG}: regen2k_model adaln_t_table shape mutated: "
            f"{snap['adaln_shape']} -> {cur['adaln_shape']}")
    if (cur["adaln_tensor"] is not None and snap["adaln_tensor"] is not None
            and not torch.equal(cur["adaln_tensor"], snap["adaln_tensor"])):
        raise RuntimeError(
            f"{TAG}: regen2k_model adaln_t_table values were mutated in place")
    if cur["object_patches"] != snap["object_patches"]:
        raise RuntimeError(
            f"{TAG}: regen2k_model object_patches mutated: "
            f"{snap['object_patches']} -> {cur['object_patches']}")
    if (cur["patches_keys"] != snap["patches_keys"]
            or cur["patches_counts"] != snap["patches_counts"]):
        raise RuntimeError(
            f"{TAG}: regen2k_model weight patches mutated: "
            f"{len(snap['patches_keys'])} -> {len(cur['patches_keys'])}")


REGEN2K_TEXT_DIM = 5120


def _zero_out_cond(cond=None):
    """Zeroed-out conditioning (equivalent to ConditioningZeroOut on an empty text
    encode), with no prompt, no minimax_refs, and no minimax_keyframes."""
    if cond:
        out = []
        for emb, d in cond:
            d2 = dict(d)
            d2.pop("minimax_refs", None)
            d2.pop("minimax_keyframes", None)
            d2.pop("minimax_visual_cond_noise_aug", None)
            d2.pop("minimax_audio_cond_noise_aug", None)
            for k in ("pooled_output", "conditioning_lyrics",
                      "conditioning_scale", "direct_context"):
                v = d2.get(k, None)
                if isinstance(v, torch.Tensor):
                    d2[k] = torch.zeros_like(v)
            if "minimax_token_tags" in d2:
                d2["minimax_token_tags"] = torch.ones(1, dtype=torch.long)
            z_emb = (torch.zeros_like(emb[:, :1, :])
                     if (isinstance(emb, torch.Tensor) and emb.ndim == 3 and emb.shape[1] >= 1)
                     else torch.zeros((1, 1, REGEN2K_TEXT_DIM), dtype=torch.float32))
            out.append([z_emb, d2])
        return out
    return [[torch.zeros((1, 1, REGEN2K_TEXT_DIM), dtype=torch.float32),
             {"pooled_output": None,
              "minimax_token_tags": torch.ones(1, dtype=torch.long)}]]


def _prepare_regen2k_hops(upsample_hops, regen2k_cond=REGEN2K_DEFAULT_COND):
    """Prepare hop dicts for Regen2K:
    - 'none': zeroed-out conditioning (no prompt, no refs, no keyframes).
    - 'hop_text': keep each hop's encoded text prompt, stripping minimax_refs
      and minimax_keyframes.
    """
    mode = str(regen2k_cond or REGEN2K_DEFAULT_COND).strip().lower()
    if mode not in REGEN2K_COND_MODES:
        raise ValueError(
            f"{TAG}: unknown regen2k_cond {regen2k_cond!r} "
            f"(expected one of {list(REGEN2K_COND_MODES)})")
    out = []
    for h in upsample_hops:
        hc = dict(h)
        if mode == "hop_text" and hc.get("cond"):
            stripped = []
            for emb, d in hc["cond"]:
                d2 = dict(d)
                d2.pop("minimax_refs", None)
                d2.pop("minimax_keyframes", None)
                d2.pop("minimax_visual_cond_noise_aug", None)
                d2.pop("minimax_audio_cond_noise_aug", None)
                stripped.append([emb, d2])
            hc["cond"] = stripped
        else:
            hc["cond"] = _zero_out_cond(hc.get("cond"))
        out.append(hc)
    return out


def _log_upsample_resources(total_frames, uw, uh, regen2k=False):
    """Log free RAM (R1) and temp-dir disk vs float16 memmap size (§5d)."""
    memmap_gb = (int(total_frames) * int(uh) * int(uw) * 3 * 2) / float(1024 ** 3)
    try:
        import folder_paths
        import shutil as _shutil
        tdir = folder_paths.get_temp_directory()
        os.makedirs(tdir, exist_ok=True)
        free_disk_gb = _shutil.disk_usage(tdir).free / float(1024 ** 3)
        _detail(f"[{TAG}] upsample temp disk ({tdir}): {free_disk_gb:.1f} GB free, "
              f"master memmap {memmap_gb:.1f} GB (float16)", flush=True)
        if free_disk_gb < memmap_gb:
            print(f"[{TAG}] WARNING: temp disk free ({free_disk_gb:.1f} GB) is below "
                  f"the master memmap size ({memmap_gb:.1f} GB)", flush=True)
    except Exception:
        pass
    try:
        import psutil
        vm = psutil.virtual_memory()
        avail_gb = vm.available / float(1024 ** 3)
        total_gb = vm.total / float(1024 ** 3)
        _detail(f"[{TAG}] upsample RAM: {avail_gb:.1f} / {total_gb:.1f} GB available",
              flush=True)
        if regen2k and avail_gb < 48.0:
            print(f"[{TAG}] WARNING: < 48 GB RAM available ({avail_gb:.1f} GB) with "
                  "two DiTs (hop + Regen2K FL2VA); on low-RAM boxes you can wire "
                  "the hop base + OpenH3Regen2KLoader as regen2k_model (~4% darker)",
                  flush=True)
    except Exception:
        pass


def _regen2k_settings(settings, regen2k_seed):
    """The upsample settings as Regen2K reads them (also the face close-ups' settings
    under ic). -> a new dict."""
    r2k_settings = dict(settings) if settings is not None else {}
    # Upgrade untouched legacy recipe defaults from a pre-existing settings node on canvas
    if (r2k_settings.get("steps") == 1
            and float(r2k_settings.get("start_sigma", 0.0)) == 0.0
            and r2k_settings.get("noise") == "per_chunk"
            and r2k_settings.get("seed") == _tu.SEED):
        r2k_settings["steps"] = len(_tu.REGEN2K_SIGMAS) - 1
        r2k_settings["noise"] = "per_chunk"
        r2k_settings["seed"] = int(regen2k_seed)
    r2k_settings.setdefault("noise", "per_chunk")
    r2k_settings.setdefault("seed", int(regen2k_seed))
    r2k_settings.setdefault("steps", len(_tu.REGEN2K_SIGMAS) - 1)
    if r2k_settings.get("chunk_frames") == _tu.CHUNK_FRAMES:
        r2k_settings["chunk_frames"] = _tu._DEFAULT_CHUNK_FRAMES
    return r2k_settings


def _face_pass_mode(settings):
    """The settings node's face_pass (auto / on / off); unwired = auto."""
    v = str((settings or {}).get("face_pass", "auto"))
    return v if v in ("auto", "on", "off") else "auto"


def _run_regen2k_upsample(regen2k_model, sampler, vae, upsample_hops, megapixels,
                          master=None, upscaler=_tu.UPSCALER_FILE, decode=None,
                          alloc=None, budget=_tu.TOKEN_BUDGET, settings=None,
                          regen2k_lora=REGEN2K_DEFAULT_LORA,
                          lora_strength=UPSAMPLE_DENOISE,
                          regen2k_seed=REGEN2K_SEED,
                          strip_existing_loras=False,
                          regen2k_cond=REGEN2K_DEFAULT_COND,
                          face_src=None, face_audio=None, audio_vae=None):
    """Run the delivery-only Open-H3-Regenerate-2K stage over stitched pre-VAE hop latents.

    `face_src` (the film at canvas size, as delivered without upsample) turns on
    the small-face close-up re-draw (face_pass, as the standalone upsampler):
    faces found in it are re-drawn at close-up size with the same LoRA, sigmas
    and seed and the film's soundtrack (`face_audio`), and blended in."""
    cond_mode = str(regen2k_cond or REGEN2K_DEFAULT_COND).strip().lower()
    if cond_mode not in REGEN2K_COND_MODES:
        raise ValueError(
            f"{TAG}: unknown regen2k_cond {regen2k_cond!r} "
            f"(expected one of {list(REGEN2K_COND_MODES)})")
    snap = _snapshot_model_state(regen2k_model)
    work_model = (regen2k_model.clone() if hasattr(regen2k_model, "clone")
                  else regen2k_model)
    if strip_existing_loras and _tl.strip(work_model):
        print(f"[{TAG}] upsample: token LoRAs off for the Regen2K re-draw", flush=True)
    if strip_existing_loras and getattr(work_model, "patches", None):
        n_stripped = len(work_model.patches)
        work_model.patches = {}
        print(f"[{TAG}] upsample: stripped {n_stripped} hop LoRA patch target(s) "
              "from fallback model before loading Regen2K LoRA", flush=True)
    lora_name = _resolve_regen2k_lora(regen2k_lora)
    strength = float(lora_strength)
    if strength > 0.0 and lora_name != "None" and not getattr(work_model, "patches", None):
        try:
            # not `_fp`: that name is the face_pass module (below); a local import of the
            # same name shadowed it for the whole function and the face pass raised, so
            # the upsample was skipped and the canvas film delivered
            import folder_paths as _folder_paths
            import nodes as _nodes
            if _folder_paths.get_full_path("loras", lora_name) and hasattr(_nodes, "LoraLoaderModelOnly"):
                work_model = _nodes.LoraLoaderModelOnly().load_lora_model_only(
                    work_model, lora_name, strength)[0]
        except Exception as _le:
            print(f"[{TAG}] WARNING: could not load Regen2K LoRA {lora_name}: {_le}",
                  flush=True)
    r2k_hops = _prepare_regen2k_hops(upsample_hops, regen2k_cond=cond_mode)
    r2k_settings = _regen2k_settings(settings, regen2k_seed)
    r2k_sampler = sampler
    if r2k_settings.get("sampler") is None:
        try:
            import comfy.samplers as _cs
            r2k_sampler = _cs.sampler_object("euler")
        except Exception:
            r2k_sampler = sampler
    if strength <= 0.0:
        r2k_sigmas = None
    elif float(r2k_settings.get("start_sigma", 0.0)) > 0.0:
        r2k_sigmas = None
    elif abs(float(r2k_settings.get("redraw_start", _tu.CHAIN_DEFAULTS["redraw_start"]))
             - 0.8) > 1e-6:
        # redraw_start (HTC Upsample Settings): Regen2K's grid from another start.
        r2k_sigmas = _tu.regen2k_sigmas(float(r2k_settings.get(
            "redraw_start", _tu.CHAIN_DEFAULTS["redraw_start"])),
                                        max(1, int(r2k_settings["steps"])))
    elif int(r2k_settings["steps"]) == 2:
        r2k_sigmas = _tu.REGEN2K_SIGMAS_2STEP
    else:
        r2k_sigmas = _tu.REGEN2K_SIGMAS
    n_chunks = 0
    # For the log only: the budget upsample() will use (0 = this machine's
    # learned one); `budget` itself goes through untouched so auto stays auto.
    _plan_budget = _tu.resolve_budget(budget, _tu.memory_key(
        r2k_settings.get("attention", _tu.CHAIN_DEFAULTS["attention"]),
        r2k_settings.get("attn_chunks", 4),
        r2k_settings.get("ffn_chunks", 2)))[0]
    for seg in _tu.segments(r2k_hops):
        sv, _sa = _tu.stitch(seg)
        cf_val = r2k_settings.get("chunk_frames", _tu._DEFAULT_CHUNK_FRAMES)
        cf_plan = int(cf_val)
        co_plan = int(r2k_settings.get("chunk_overlap", _tu.CHUNK_OVERLAP))
        ov_px = r2k_settings.get("tile_overlap_px", _tu.TILE_OVERLAP_PX)
        w_px, h_px = _tu.target_size(int(sv.shape[4]) * _tu.SPATIAL,
                                     int(sv.shape[3]) * _tu.SPATIAL,
                                     float(megapixels))
        if isinstance(cf_val, _tu._DefaultInt) and r2k_sigmas is not None:
            cf_plan, _ = _tu._regen2k_chunk_frames(
                w_px, h_px, _plan_budget, overlap_px=ov_px)
        if (r2k_settings.get("chunk_join") == "windowed"
                or (r2k_settings.get("chunking") is False
                    and _tu.seq_len(w_px, h_px, int(sv.shape[2]))
                    <= _tu.WHOLE_CLIP_MAX * int(_plan_budget))):
            n_chunks += 1
        elif r2k_sigmas is not None:
            n_chunks += len(_tu.regen2k_chunks(
                int(sv.shape[2]), cf_plan, co_plan,
                w_px=w_px, h_px=h_px, budget=_plan_budget, overlap_px=ov_px))
        else:
            n_chunks += len(_tu.chunks(int(sv.shape[2]), cf_plan, co_plan))
    m_label = getattr(regen2k_model, "htc_name", None) or type(regen2k_model).__name__
    n_patches = len(getattr(work_model, "patches", None) or {})
    sig_list = ([round(float(s), 4) for s in r2k_sigmas]
                if r2k_sigmas is not None else "schedule")
    r2k_line = (f"upsample: regen2k on {m_label} ({n_patches} patched targets, "
                f"lora={lora_name}@{strength:g}, cond={cond_mode}), "
                f"seed={int(r2k_settings['seed'])}, "
                f"sigmas {sig_list}, chunks {n_chunks}")
    print(f"[{TAG}] {r2k_line}", flush=True)
    upsample_settings = r2k_settings
    try:
        frames, note = _tu.upsample_chain(
            work_model, r2k_sampler, vae, r2k_hops, float(megapixels),
            master=master, upscaler=str(upscaler), decode=decode,
            denoise=(0.0 if strength <= 0.0 else 1.0),
            alloc=alloc, guide=None, budget=budget,
            settings=upsample_settings, sigmas=r2k_sigmas)
    finally:
        _tu._free(work_model)
        _verify_model_unmutated(regen2k_model, snap)
    if (face_src is not None and r2k_sigmas is not None and _fp.FACE_PASS
            and _face_pass_mode(r2k_settings) != "off"):
        note += _chain_face_pass(
            frames, face_src, regen2k_model, vae, audio_vae, face_audio, upscaler, budget,
            r2k_settings, lora_name, strength, strip_existing_loras)
        _verify_model_unmutated(regen2k_model, snap)
    return frames, f"{note} ({r2k_line})"


def _run_ic_upsample(base_model, clip, vae, upsample_hops, megapixels, master=None,
                     upscaler=_tu.UPSCALER_FILE, alloc=None, budget=_tu.TOKEN_BUDGET,
                     settings=None, ic_lora=None, seed=REGEN2K_SEED):
    """The in-context (IC) upsample over the stitched hop latents.

    Same pipeline as Regen2K (segments, chunks, stepped joins, tiles, memory),
    with: the MODEL wire's DiT, hop LoRA weights stripped, HyperFlow + Sharp +
    IC patched on (upsample_ic.patch_model); each chunk's own hop latents ride
    as <Video 1> and Qwen sees them (ChunkConds, built before the DiT loads);
    the audio rows are the film's own generated soundtrack. No face pass here:
    IC keeps faces from the draft; the settings node's face_pass=on adds Regen2K
    close-ups of the small faces afterwards (the chain's ic branch)."""
    snap = _snapshot_model_state(base_model)
    work = base_model.clone() if hasattr(base_model, "clone") else base_model
    if _tl.strip(work):
        print(f"[{TAG}] upsample ic: token LoRAs off", flush=True)
    n_strip = len(getattr(work, "patches", None) or {})
    if n_strip:
        work.patches = {}
        print(f"[{TAG}] upsample ic: stripped {n_strip} hop LoRA patch target(s); IC runs "
              "on the plain DiT", flush=True)
    wanted = None if str(ic_lora or "").strip().lower() in ("", "ic") else str(ic_lora).strip()
    work, sigmas, ic_tag = _ic.patch_model(work, wanted)
    st = dict(settings) if settings is not None else {}
    # upsample_settings' steps (3 = the recipe, 2 = one grid point later)
    sigmas = _ic.ic_sigmas(sigmas, st.get("steps"))
    st["chunk_frames"] = int(_ic.CHUNK_FRAMES)
    st["steps"] = len(sigmas) - 1
    st["start_sigma"] = 0.0
    st["noise"] = "per_chunk"
    st["sampler"] = None
    st.setdefault("seed", int(seed))
    import comfy.samplers as _cs
    conds = _ic.ChunkConds(clip, decode=vae.decode, encode=vae.encode)
    hops = _prepare_regen2k_hops(upsample_hops, regen2k_cond="none")
    line = (f"upsample: {ic_tag}, euler, sigmas {[round(float(s), 4) for s in sigmas]}, "
            f"chunks of {_ic.CHUNK_FRAMES} f, audio rows = the film's soundtrack")
    print(f"[{TAG}] {line}", flush=True)
    try:
        frames, note = _tu.upsample_chain(
            work, _cs.sampler_object("euler"), vae, hops, float(megapixels),
            master=master, upscaler=str(upscaler), denoise=1.0, alloc=alloc, guide=None,
            budget=budget, settings=st, sigmas=sigmas, ic=conds)
    finally:
        _ic.release()
        _tu._free(work)
        _verify_model_unmutated(base_model, snap)
    misses = _ic.embedder_misses(work)
    if misses:
        print(f"[{TAG}] upsample ic: WARNING HyperFlow's endpoint missed the generated rows on "
              f"{misses} calls", flush=True)
    return frames, f"{note} ({line})"


def _chain_face_pass(frames, face_src, regen2k_model, vae, audio_vae, face_audio, upscaler,
                     budget, r2k_settings, lora_name, strength, strip_existing_loras,
                     small_only=False):
    """Small-face close-ups over the upsampled film `frames`, in place, with the
    standalone upsampler's own code (video_upsampler.close_up_fn). small_only (after
    an ic upsample): only faces under ~220 px, at most 2 (face_pass.IC_*). -> note."""
    from . import video_upsampler as _vu  # noqa: PLC0415
    try:
        base = regen2k_model.clone() if hasattr(regen2k_model, "clone") else regen2k_model
        if strip_existing_loras:
            _tl.strip(base)
        if strip_existing_loras and getattr(base, "patches", None):
            base.patches = {}
        # Already LoRA'd (a wired regen2k model) -> as is; else the chain's LoRA.
        lora = "None" if getattr(base, "patches", None) else lora_name
        n = min(int(frames.shape[0]), int(face_src.shape[0]))
        fn = _vu.close_up_fn(
            vae, base, str(upscaler), float(strength), lora, int(budget or 0), "euler",
            int(r2k_settings.get("seed", REGEN2K_SEED)), face_audio,
            audio_vae if face_audio is not None else None, float(_vu.H3_FPS),
            r2k_settings.get("attention", _tu.CHAIN_DEFAULTS["attention"]),
            r2k_settings.get("chunk_join", _tu.CHAIN_DEFAULTS["chunk_join"]),
            True, r2k_settings.get("tiling", True),
            float(r2k_settings.get("redraw_start", _tu.CHAIN_DEFAULTS["redraw_start"])),
            str(int(r2k_settings.get("steps", len(_tu.REGEN2K_SIGMAS) - 1))),
            sharpness=int(r2k_settings.get("sharpness", _tu.SHARPNESS)))
        _img, note = _fp.apply(frames[:n], face_src[:n], fn, float(_vu.H3_FPS),
                               small_only=small_only)
        return note
    except mm.InterruptProcessingException:
        raise
    except Exception as exc:  # noqa: BLE001
        print(f"[{TAG}] WARNING: small-face re-draw skipped: {exc!r}", flush=True)
        return ", small-face re-draw skipped"


def _boost_lora_choices():
    try:
        import folder_paths
        return ["None"] + list(folder_paths.get_filename_list("loras"))
    except Exception:  # noqa: BLE001 -- INPUT_TYPES must never raise
        return ["None"]


def _boost_lora_default(slot, choices):
    name = BOOST_LORA_DEFAULTS[slot][0]
    return name if name in choices else "None"


def _boost_model(model, loras):
    """The hop's own model with the boost LoRAs on top.

    Built from the model AFTER the sigma shift, so both stages sample the same
    noise curve -- the stage-2 hand-off only cancels if they do. The LoRAs
    land after the drawn speed stack, as the original's Final stack does: turbo
    stays under them. Then the built-in MIT AdaLN port (`htc_adaln.fix_model`),
    because a dense LoRA on a pruned base otherwise drops its 51 AdaLN keys
    with an error line each.
    """
    import nodes as nodes_mod
    from . import htc_adaln as _adaln
    out = model
    for slot, (name, strength) in enumerate(loras):
        if name == "None" or float(strength) == 0.0:
            continue
        loader = _BOOST_LOADERS.get(slot)
        if loader is None:
            loader = _BOOST_LOADERS[slot] = nodes_mod.LoraLoaderModelOnly()
        out = loader.load_lora_model_only(out, name, float(strength))[0]
    out, _rep = _adaln.fix_model_safe(out, mode="port")
    if _rep.get("keys"):
        print(f"[{TAG}] realism boost {_adaln.format_report(_rep)}", flush=True)
    return out


SWAP_BODY_LORA = "viggle_remake_swap_comfyui.safetensors"
SWAP_EDIT_LORA = "viggle_remake_edit_comfyui.safetensors"
SWAP_HEAD_LORA = "viggle_remake_swap_comfyui.safetensors"

REMAKE_SWAP_SIGMAS = (1.0, 0.990476, 0.965243, 0.923077, 0.8, 0.631579, 0.0)
REMAKE_EDIT_SIGMAS = (1.0, 0.983607, 0.96, 0.923077, 0.857143, 0.705882, 0.0)
REMAKE_KEYFRAME_UNTIL = 0.9


def _remake_mode_kind(swap_text):
    """Return 'edit' for Viggle Remake edit/keep_person scripts, else 'swap'."""
    low = str(swap_text or "").lstrip().lower()
    if low.startswith(("remake_edit:", "edit_swap:", "keep_person:")):
        return "edit"
    if "[video editing + scene" in low or "[video editing + object" in low:
        return "edit"
    return "swap"


def _parse_swap_pins(swap_text, swap_refs_raw=""):
    """Extract optional 0-based keyframe pins from swap_script or swap_refs.

    A bare number pins the next picture in order; `@tag=N` comes back as
    `(tag, N)` and pins that tag's own picture (a painted keyframe), resolved
    against the hop's picture order at conditioning time."""
    raw_pins = ""
    for line in str(swap_text or "").splitlines()[:6]:
        s = line.strip()
        if s.lower().startswith("subject_definitions:"):
            break
        m = re.match(r"^pins\s*:\s*(.+)$", s, flags=re.I)
        if m:
            raw_pins = m.group(1).strip()
            break
    if not raw_pins and "|" in str(swap_refs_raw or ""):
        tail = str(swap_refs_raw).split("|", 1)[1]
        m = re.search(r"pins\s*[:=]\s*((?:@?[A-Za-z0-9_]+=\d+|\d+)(?:[,\s]+(?:@?[A-Za-z0-9_]+=\d+|\d+))*)",
                      tail, flags=re.I)
        if m:
            raw_pins = m.group(1).strip()
    if not raw_pins:
        return []
    out = []
    for tok in raw_pins.replace(",", " ").split():
        mt = re.fullmatch(r"@?([A-Za-z0-9_]+)=(\d+)", tok)
        if mt:
            out.append((mt.group(1), int(mt.group(2))))
            continue
        try:
            v = int(tok)
            if v >= 0:
                out.append(v)
        except ValueError:
            continue
    return out


def _resolve_swap_pins(pins, hop_ords):
    """`pins` with every `(tag, frame)` turned into `(picture index, frame)`
    from the hop's picture ordinals (1-based); a tag not on the hop is
    dropped with a note. Bare numbers pass through."""
    out = []
    for p in (pins or ()):
        if isinstance(p, (tuple, list)) and p and isinstance(p[0], str):
            o = (hop_ords or {}).get(p[0])
            o = o[0] if isinstance(o, (list, tuple)) and o else o
            if not o:
                print(f"[{TAG}] swap: pin @{p[0]} is not on this hop; not pinned",
                      flush=True)
                continue
            out.append((int(o) - 1, int(p[1])))
        else:
            out.append(p)
    return out


def _convert_viggle_peft_lora(src_path, dst_path):
    """Repack a Viggle Remake diffusers PEFT adapter (r256/r128/r64) into ComfyUI layout."""
    from safetensors.torch import load_file, save_file
    w = load_file(src_path)
    if "proj_in.lora_A.weight" not in w:
        return False
    r = int(w["proj_in.lora_A.weight"].shape[0])
    out = {}
    qkv_dim = 7168

    def put(name, a_t, b_t, rank):
        out[f"diffusion_model.{name}.lora_A.weight"] = a_t.contiguous()
        out[f"diffusion_model.{name}.lora_B.weight"] = b_t.contiguous()
        out[f"diffusion_model.{name}.alpha"] = torch.tensor(float(rank))

    put("video_patch_proj", w["proj_in.lora_A.weight"], w["proj_in.lora_B.weight"], r)
    put("final_layer.video_out", w["proj_out.lora_A.weight"], w["proj_out.lora_B.weight"], r)
    for blk_i in range(50):
        p, q = f"transformer_blocks.{blk_i}", f"blocks.{blk_i}"
        a_cat = torch.cat([w[f"{p}.attn.to_{x}.lora_A.weight"] for x in "qkv"])
        b_cat = a_cat.new_zeros(3 * qkv_dim, 3 * r)
        for j, x in enumerate("qkv"):
            b_cat[j * qkv_dim:(j + 1) * qkv_dim, j * r:(j + 1) * r] = w[f"{p}.attn.to_{x}.lora_B.weight"]
        put(f"{q}.attn.qkv_proj", a_cat, b_cat, 3 * r)
        put(f"{q}.attn.out_proj", w[f"{p}.attn.to_out.0.lora_A.weight"], w[f"{p}.attn.to_out.0.lora_B.weight"], r)
        val, gate = w[f"{p}.ff.net.0.proj.lora_B.weight"].chunk(2)
        put(f"{q}.mlp.fc1", w[f"{p}.ff.net.0.proj.lora_A.weight"], torch.cat([gate, val]), r)
        put(f"{q}.mlp.fc2", w[f"{p}.ff.net.2.lora_A.weight"], w[f"{p}.ff.net.2.lora_B.weight"], r)
    save_file(out, dst_path, metadata={"format": "pt"})
    return True


def _resolve_viggle_remake_lora(available, mode_kind):
    """Find the Viggle Remake ComfyUI LoRA (or auto-convert a PEFT lowrank/fullrank file)."""
    primary = SWAP_EDIT_LORA if mode_kind == "edit" else SWAP_BODY_LORA
    candidates_exact = (
        [
            SWAP_EDIT_LORA,
            "viggle_remake_edit_r128_comfyui.safetensors",
            "viggle_remake_edit_r64_comfyui.safetensors",
            "viggle_remake_edit.safetensors",
        ]
        if mode_kind == "edit" else
        [
            SWAP_BODY_LORA,
            "viggle_remake_swap_r128_comfyui.safetensors",
            "viggle_remake_swap_r64_comfyui.safetensors",
            "viggle_remake_swap.safetensors",
        ]
    )
    for want in candidates_exact:
        for cand in available:
            base = str(cand).replace("\\", "/").rsplit("/", 1)[-1]
            if cand == want or base == want:
                return cand
    # Check for any Viggle Remake or PEFT adapter matching mode_kind
    for cand in available:
        norm = str(cand).replace("\\", "/").lower()
        if mode_kind in norm and ("viggle" in norm or f"{mode_kind}-r128" in norm or f"{mode_kind}-r64" in norm or f"lora/{mode_kind}" in norm):
            try:
                import folder_paths
                from safetensors import safe_open
                full_p = folder_paths.get_full_path("loras", cand)
                if full_p and os.path.isfile(full_p):
                    with safe_open(full_p, framework="pt", device="cpu") as sf:
                        keys = set(sf.keys())
                    if "proj_in.lora_A.weight" in keys:
                        dst_name = f"viggle_remake_{mode_kind}_converted_comfyui.safetensors"
                        dst_p = os.path.join(os.path.dirname(full_p), dst_name)
                        if not os.path.isfile(dst_p):
                            print(f"[{TAG}] swap: converting PEFT LoRA {cand} -> {dst_name}...", flush=True)
                            _convert_viggle_peft_lora(full_p, dst_p)
                        rel_dir = os.path.dirname(str(cand))
                        return os.path.join(rel_dir, dst_name) if rel_dir else dst_name
            except Exception as exc:  # noqa: BLE001
                print(f"[{TAG}] swap: PEFT check/convert skipped for {cand} ({exc!r})", flush=True)
            return cand
    return None


def _model_file_name(model):
    """Basename of the file a MODEL wire was loaded from, or "" when the
    patcher does not say (`cached_patcher_init` of UNETLoader / checkpoint
    loaders; GGUF and custom loaders may leave it unset)."""
    init = getattr(model, "cached_patcher_init", None)
    try:
        args = init[1] if init and len(init) > 1 else ()
    except Exception:  # noqa: BLE001
        return ""
    for a in (args if isinstance(args, (list, tuple)) else (args,)):
        if isinstance(a, str) and os.path.splitext(a)[1].lower() in (
                ".safetensors", ".gguf", ".ckpt", ".pt", ".pth", ".sft"):
            return os.path.basename(a)
    return ""


def _swap_clip_length(n_src, want):
    """The hop length a SWAP clip of `n_src` frames can cover: `want` when the
    clip is long enough, else the longest frame count <= n_src on the model's
    frame grid (`align_frame_count(f) == f`). A clip too short for even the
    smallest length keeps `want` (and the bounce pad)."""
    want = int(want)
    if int(n_src) >= want:
        return want
    f = int(n_src)
    while f >= 5 and align_frame_count(f) != f:
        f -= 1
    return f if f >= 5 else want


_RELEASED_LAYOUTS = {}


def _release_keyframes(p):
    """`p` (a minimax payload) with its keyframes dropped, as KeyframeUntil does
    once sigma < 0.9, and a layout REBUILT without them.

    It used to set `layout=None`. Core's forward rebuilds a missing layout for
    the DiT itself, but this wrapper's SLA protection reads the layout it is
    handed, so from step 5 on (sigma < 0.9 on the 6-step remake) `text` and
    `ref_img` lost their protected ranges -- the finishing steps of every SWAP
    ran with the identity plates unprotected. Same signature, no keyframes:
    exactly the layout core would build, so the DiT sees no difference.
    """
    refs = p.get("refs") or []
    old = p.get("layout")
    new = None
    sig = getattr(old, "signature", None)
    if old is not None and sig:
        hit = _RELEASED_LAYOUTS.get(id(old))
        if hit is not None and hit[0] is old:
            new = hit[1]
        else:
            try:
                new = type(old)(*sig, keyframes=None, refs=refs)
            except Exception as exc:  # noqa: BLE001 -- core rebuilds it anyway
                print(f"[{TAG}] swap: layout rebuild after keyframe release "
                      f"failed ({exc!r}); core rebuilds it unprotected", flush=True)
                new = None
            if len(_RELEASED_LAYOUTS) > 16:
                _RELEASED_LAYOUTS.clear()
            _RELEASED_LAYOUTS[id(old)] = (old, new)
    return dict(
        p,
        keyframes=None,
        layout=new,
        cond_video_latents=[r["latent"] for r in refs if "latent" in r],
        cond_audio_latents=[r["audio_latent"] for r in refs if r.get("audio_latent") is not None],
    )


def _attach_remake_wrappers(model, keyframe_until=REMAKE_KEYFRAME_UNTIL):
    """Attach Viggle Remake's KeyframeUntil(0.9) + SLA reference protection wrappers."""
    if not hasattr(model, "add_wrapper_with_key"):
        return model

    def _remake_keyframe_until_wrapper(executor, x, timestep, context,
                                       transformer_options={}, minimax_payload=None,
                                       **kwargs):
        p = minimax_payload or {}
        if p.get("keyframes") and float(timestep.flatten()[0]) / 1000.0 < float(keyframe_until):
            minimax_payload = _release_keyframes(p)
        if layout := (minimax_payload.get("layout") if minimax_payload else None):
            if "_h3sla_protected_ranges" in transformer_options:
                prot = list(transformer_options.get("_h3sla_protected_ranges") or ())
                for seg in getattr(layout, "segments", ()) or ():
                    if len(seg) == 3 and seg[2] in ("text", "ref_img"):
                        span = (int(seg[0]), int(seg[1]))
                        if span not in prot:
                            prot.append(span)
                transformer_options["_h3sla_protected_ranges"] = tuple(prot)
        if minimax_payload is not None:
            kwargs["minimax_payload"] = minimax_payload
        if not isinstance(executor, type) and callable(executor):
            return executor(x, timestep, context,
                            transformer_options=transformer_options, **kwargs)
        return executor.original(x, timestep, context,
                                 transformer_options=transformer_options, **kwargs)

    out = model.clone()
    out.model_options = dict(out.model_options or {})
    _to = dict(out.model_options.get("transformer_options") or {})
    _to["_htc_swap_force_dense"] = True
    _to["_htc_swap_bypass_token_lora"] = True
    out.model_options["transformer_options"] = _to
    out.add_wrapper_with_key("diffusion_model", "viggle_remake_keyframe_until",
                             _remake_keyframe_until_wrapper)
    return out


def _swap_lora(model, swap_text):
    """Auto-load Viggle Remake's Swap or Edit LoRA via LoraLoaderBypassModelOnly
    and attach the RemakeKeyframeUntil(0.9) wrapper.
    """
    mode_kind = _remake_mode_kind(swap_text)
    want_default = SWAP_EDIT_LORA if mode_kind == "edit" else SWAP_BODY_LORA
    fname = _model_file_name(model)
    low = fname.lower()
    if fname and any(tok in low for tok in ("turbo", "handtie", "cleantie", "silktie", "motiontie", "inktie")):
        print(f"[{TAG}] swap WARNING: '{fname}' is a turbo merge; Viggle Remake LoRA is trained on "
              "base minimax_h3_ref2va (expect blur/smear on fast cuts).", flush=True)
    if fname and "ref2va" in low and "fl2va" not in low:
        print(f"[{TAG}] swap: the MODEL wire is {fname}, a ref2va checkpoint; Viggle "
              "Remake is trained on fl2va, so the swap may not hold (wire an fl2va "
              "model for SWAP)", flush=True)
    if fname and ("viggle" in low or "remake" in low):
        # The Remake LoRA is already in these weights: a second copy on top
        # doubles it. Wrappers only.
        print(f"[{TAG}] swap: {fname} has Viggle Remake merged in; not loading "
              f"{want_default} on top (wrappers only)", flush=True)
        return _attach_remake_wrappers(model)
    try:
        import folder_paths
        available = list(folder_paths.get_filename_list("loras"))
    except Exception:
        return _attach_remake_wrappers(model)
    chosen = _resolve_viggle_remake_lora(available, mode_kind)
    if not chosen:
        print(f"[{TAG}] swap: {want_default} not found in models/loras; "
              "attaching RemakeKeyframeUntil(0.9) onto upstream model as wired",
              flush=True)
        return _attach_remake_wrappers(model)
    try:
        import nodes as nodes_mod
        key = "remake_bypass:" + chosen
        loader = _BOOST_LOADERS.get(key)
        if loader is None:
            bypass_cls = getattr(nodes_mod, "LoraLoaderBypassModelOnly", None)
            loader = _BOOST_LOADERS[key] = (
                bypass_cls() if bypass_cls is not None else nodes_mod.LoraLoaderModelOnly()
            )
        if hasattr(loader, "load_lora_model_only"):
            out = loader.load_lora_model_only(model, chosen, 1.0)[0]
        else:
            out = _result(_core_call(loader, "the Viggle Remake bypass LoRA",
                                     model=model, lora_name=chosen, strength_model=1.0))[0]
        out = _attach_remake_wrappers(out)
        print(f"[{TAG}] swap: auto-loaded {chosen} @ 1.0 via LoraLoaderBypassModelOnly "
              f"(mode={mode_kind}, keyframe_until={REMAKE_KEYFRAME_UNTIL})", flush=True)
        return out
    except Exception as exc:  # noqa: BLE001
        print(f"[{TAG}] swap: could not auto-load Viggle Remake LoRA ({exc!r}); "
              "using upstream model with RemakeKeyframeUntil(0.9)", flush=True)
        return _attach_remake_wrappers(model)


def _remake_lanczos(image, width, height):
    return comfy.utils.common_upscale(
        image.movedim(-1, 1), int(width), int(height), "lanczos", "disabled"
    ).movedim(1, -1)


def _remake_cover(image, width, height):
    h, w = int(image.shape[1]), int(image.shape[2])
    s = max(width / float(w), height / float(h))
    sw, sh = max(int(width), round(w * s)), max(int(height), round(h * s))
    left, top = (sw - int(width)) // 2, (sh - int(height)) // 2
    return _remake_lanczos(image, sw, sh)[:, top:top + int(height), left:left + int(width)]


def _remake_stamps(nf):
    """Viggle Remake's 2 fps block labels for an nf-frame clip: every 12th frame,
    merged in pairs, each pair labelled with its mean time ('%.1f').
    """
    idx, cursor = [], 0.0
    while round(cursor) < int(nf):
        if not idx or round(cursor) > idx[-1]:
            idx.append(round(cursor))
        cursor += FPS / 2.0
    t = [i / 2.0 for i in range(len(idx))]
    t += t[-1:] * (len(t) % 2)
    return [(t[i] + t[i + 1]) / 2.0 for i in range(0, len(t), 2)]


class _ViggleRemakeNoise:
    """Draws starting noise in Viggle Remake's reference script order."""

    def __init__(self, seed, skip_shapes):
        self.seed = int(seed)
        self.skip = list(skip_shapes or ())

    def generate_noise(self, input_latent):
        g = torch.Generator().manual_seed(self.seed)
        for shape in self.skip:
            torch.randn(shape, generator=g)
        samples = input_latent["samples"]
        if hasattr(samples, "unbind"):
            return comfy.nested_tensor.NestedTensor(
                [torch.randn(t.shape, generator=g) for t in samples.unbind()]
            )
        return torch.randn(samples.shape, generator=g)


def _viggle_remake_noise(positive, seed):
    """Build a _ViggleRemakeNoise object from conditioning's minimax_refs/keyframes."""
    try:
        c = positive[0][1] if (positive and len(positive[0]) > 1 and isinstance(positive[0][1], dict)) else {}
        blocks = list(c.get("minimax_refs") or ()) + list(c.get("minimax_keyframes") or ())
        skip = [b["latent"].shape for b in blocks if isinstance(b, dict) and isinstance(b.get("latent"), torch.Tensor)]
        if skip:
            return _ViggleRemakeNoise(seed, skip)
    except Exception:
        pass
    return _result(_core_call(RandomNoise, "the noise source", noise_seed=int(seed)))[0]


def _viggle_remake_conditioning(*, clip, vae, audio_vae, source, prompt,
                                hop_images, pins, width, height, length, audio=None,
                                generate_audio=False, tail=None, video_scale=1.0):
    """Viggle Remake conditioning (RemakeConditioning from ComfyUI-Viggle-Remake):
    - <Video 1> source clip in minimax_refs
    - <Picture 1..N> reference plates in minimax_refs (scaled to short_edge, no area cap)
    - Optional `pins` placed in minimax_keyframes on the output canvas
    - Text-only Qwen3-VL tokenization with 2 fps timestamp labels
    - Source soundtrack zero-padded to 800-sample blocks and held clean (noise_mask=0).
    """
    if not (hasattr(clip, "tokenize") and hasattr(clip, "encode_from_tokens_scheduled")
            and vae is not None and hasattr(vae, "encode")):
        return None, None
    import node_helpers
    import comfy.nested_tensor

    nf = int(length)
    w, h = int(width), int(height)
    se = min(w, h)
    refs = []
    for _k in sorted((hop_images or {}).keys(), key=lambda x: int(str(x).rsplit("_", 1)[-1])):
        im = hop_images[_k]
        if im is not None:
            refs.append(im[:1, ..., :3])
    # `(ref index, frame)` pairs. A bare number pins the next picture in order
    # (the Viggle Remake form); a pair names its picture (a painted keyframe
    # resolved from its tag by the caller), so it pins itself and nothing else.
    pin_pairs, _pos = [], 0
    for p in (pins or ()):
        if isinstance(p, (tuple, list)):
            ri, fr = int(p[0]), int(p[1])
        else:
            ri, fr = _pos, int(p)
            _pos += 1
        if 0 <= ri < len(refs) and 0 <= fr < nf and ri not in {a for a, _b in pin_pairs}:
            pin_pairs.append((ri, fr))
    pin_pairs.sort()

    src = source[..., :3]
    vs = float(video_scale or 1.0)
    use_vscale = (0.25 <= vs < 0.99 and bool(pin_pairs))
    vw = max(32, round(w * vs / 32) * 32) if use_vscale else w
    vh = max(32, round(h * vs / 32) * 32) if use_vscale else h
    if use_vscale:
        print(f"[{TAG}] swap: <Video 1> encoded at {vw}x{vh} (scale={vs:.2f}) for {w}x{h} output", flush=True)
    if int(src.shape[1]) != vh or int(src.shape[2]) != vw:
        src = comfy.utils.common_upscale(
            src.movedim(-1, 1), vw, vh, "bicubic", "center"
        ).movedim(1, -1)
    if int(src.shape[0]) >= nf:
        src = src[:nf]
    else:
        # Bounce-pad short clips to nf (17n+5) frames so Viggle Remake's frame grid holds
        rev = src.flip(0)
        while int(src.shape[0]) < nf:
            need = nf - int(src.shape[0])
            src = torch.cat([src, rev[:need]], dim=0)
            rev = rev.flip(0)

    segments = [
        "<Video 1>: ",
        *["<%.1f seconds>" % s for s in _remake_stamps(nf)],
        *["<Picture %d>: " % (idx + 1) for idx in range(len(refs))],
        str(prompt or ""),
    ]
    tok_list = []
    for seg_s in segments:
        t_dict = clip.tokenize(seg_s)
        tok_list.extend(t_dict["qwen3vl_32b"][0])
    tokens = {"qwen3vl_32b": [tok_list]}
    positive = clip.encode_from_tokens_scheduled(tokens)

    z = vae.encode(src)
    blocks = [{
        "kind": "video",
        "latent_t": int(z.shape[2]),
        "latent_h": vh // 16,
        "latent_w": vw // 16,
        "ref_audio_t": 0,
        "latent": z,
        "audio_latent": None,
    }]
    for r in refs:
        rh, rw = int(r.shape[1]), int(r.shape[2])
        th = max(32, round(rh * se / float(min(rh, rw)) / 32) * 32)
        tw = max(32, round(rw * se / float(min(rh, rw)) / 32) * 32)
        r_sc = r if (rh, rw) == (th, tw) else _remake_lanczos(r, tw, th)
        blocks.append({
            "kind": "image",
            "latent_h": th // 16,
            "latent_w": tw // 16,
            "latent": vae.encode(r_sc),
        })

    keyframes = []
    for idx, p_idx in pin_pairs:
        r = refs[idx]
        if (int(r.shape[1]), int(r.shape[2])) != (h, w):
            # Cover-crop every pin, the first included: a plain resize of a
            # picture whose aspect is not the render's stretched the person.
            r_kf = _remake_cover(r, w, h)
        else:
            r_kf = r
        keyframes.append({"resolved_frame_index": int(p_idx), "latent": vae.encode(r_kf)})
    if tail is not None and int(tail.shape[0]) == 5 and not any(
            int(k["resolved_frame_index"]) < 5 for k in keyframes):
        # Chunked SWAP tail5 (research lever): the previous window's render of
        # this window's first 5 source frames, one 1+4 keyframe at frame 0. A
        # painted pin in frames 0-4 wins over it.
        t_kf = tail[..., :3]
        if (int(t_kf.shape[1]), int(t_kf.shape[2])) != (h, w):
            t_kf = _remake_cover(t_kf, w, h)
        keyframes.insert(0, {"resolved_frame_index": 0, "latent": vae.encode(t_kf)})
    values ={"minimax_refs": blocks, "minimax_keyframes": keyframes} if keyframes else {"minimax_refs": blocks}
    positive = node_helpers.conditioning_set_values(positive, values)

    audio_sr, audio_latent_fps = 32000, 40
    n_samp = round((nf + 1) / float(FPS) * audio_sr)
    wav = torch.zeros(2, n_samp)
    if audio is not None and isinstance(audio, dict) and "waveform" in audio:
        w_in = audio["waveform"]
        while w_in.dim() > 2:
            w_in = w_in[0]
        w_in = w_in.detach().float().cpu()
        sr_in = int(audio.get("sample_rate", audio_sr))
        w_in = w_in.repeat(2, 1) if int(w_in.shape[0]) == 1 else w_in[:2]
        w_in = w_in[:, :round(nf / float(FPS) * sr_in)]
        if sr_in != audio_sr:
            w_in = _resample_wav(w_in, sr_in, audio_sr)
        wav = w_in
    wav = torch.nn.functional.pad(wav, (0, max(0, n_samp - int(wav.shape[1]))))[:, :n_samp]
    wav = torch.nn.functional.pad(wav, (0, -n_samp % 800))
    if audio_vae is not None and hasattr(audio_vae, "encode"):
        za = audio_vae.encode(wav[None].movedim(1, -1))[..., :round(nf / float(FPS) * audio_latent_fps)]
    else:
        za = torch.zeros(1, 64, round(nf / float(FPS) * audio_latent_fps))

    video_lat = torch.zeros(1, 24, (nf - 5) // 17 * 5 + 2, h // 16, w // 16)
    latent = {
        "samples": comfy.nested_tensor.NestedTensor((video_lat, za)),
        # held (0) = the clip's / song's sound; generate_audio (1) = the model makes it
        "noise_mask": comfy.nested_tensor.NestedTensor((
            torch.ones_like(video_lat),
            torch.ones_like(za) if generate_audio else torch.zeros_like(za))),
    }
    return positive, latent


def _swap_subject_bindings(block, hop_pictures):
    """Derive ordered `<Subject N>` -> tag mapping for SWAP even when rail rows omit `subject`."""
    raw = str(block or "")
    # Explicit subject-bearing pictures on the hop always come first in order
    explicit = [p for p in (hop_pictures or ()) if p.get("subject") is not None]
    if explicit:
        return {r["tag"]: idx + 1 for idx, r in enumerate(explicit)}
    mode_kind = _remake_mode_kind(raw)
    if mode_kind == "edit":
        return {}
    # Fallback: parse `<Subject N>` <-> `@tag` declarations in `subject_definitions:`
    pic_tags = {r["tag"]: idx + 1 for idx, r in enumerate(hop_pictures or ()) if r.get("tag")}
    defs = raw.split("summary:", 1)[0] if "summary:" in raw else raw
    out = {}
    for line in defs.splitlines():
        m_sub = re.search(r"<Subject\s*(\d+)\s*>", line, re.I)
        if not m_sub:
            continue
        s_num = int(m_sub.group(1))
        for m_tag in re.finditer(r"@([A-Za-z0-9_]+)", line):
            tg = m_tag.group(1)
            if tg in pic_tags and tg not in out:
                out[tg] = s_num
    if out:
        return out
    # Last resort for 1-picture non-edit swap when user didn't assign Role on REFERENCES
    if len(hop_pictures or ()) == 1 and hop_pictures[0].get("tag"):
        return {hop_pictures[0]["tag"]: 1}
    return {}


def _align_swap_prompt_for_guide(block, hop_pictures, hop_ords, swap_subj_map=None):
    """Align a swap/edit prompt with Viggle Remake's six-section contract:
    1. `subject_definitions:` (<Video 1> source clip, <Picture N> frames, <Subject N> character)
    2. `summary:` ([video editing + character replacement] or [video editing + scene editing])
    3. `retention_analysis:` (<Video 1> fully_preserved, <Picture N> reference, <Subject N> fully_preserved)
    4. `detailed_description:` ([Shot 1] At 00:00.000 ... + closing lock sentence)
    5. `overall_soundscape:`
    6. `non_diegetic_music:`
    """
    text = str(block or "")
    mode_kind = _remake_mode_kind(text)
    is_head = text.lstrip().lower().startswith("head_swap:")
    is_face_only = "facial features of <Subject" in text
    # Strip internal mode/pin headers before tokenizing for Qwen3-VL
    text = re.sub(
        r"^\s*(?:(?:remake_swap|remake_edit|body_swap|head_swap|edit_swap|keep_person)\s*:\s*\n?|"
        r"pins\s*:\s*[^\n]*\n?|audio\s*:\s*[a-z_]+\s*\n?|bg\s*:\s*[^\n]*\n?|"
        r"split\s*:\s*[^\n]*\n?|vscale\s*:\s*[^\n]*\n?)+\s*",
        "",
        text,
        flags=re.I,
    )
    # Collapse `(<Picture|Subject N>) (@tag)` cleanly without corrupting nested parens
    text = re.sub(
        r"(<(?:Picture|Subject)\s+\d+>)\s*\(\s*@[A-Za-z0-9_]+\s*\)",
        r"\1",
        text,
    )
    text = re.sub(
        r"@([A-Za-z0-9_]+)\s*\((<Picture\s+\d+>)\)",
        lambda m: f"{m.group(2)}" if m.group(1) in (hop_ords or {}) else m.group(0),
        text,
    )
    for tag, ord_n in (hop_ords or {}).items():
        pic_tok = f"<Picture {ord_n}>"
        text = re.sub(
            r"\b(from|in|of|like|as|matching)\s+@" + re.escape(tag) + r"\b",
            lambda m, p=pic_tok: f"{m.group(1)} {p}",
            text,
            flags=re.I,
        )
    subj_map = dict(swap_subj_map) if swap_subj_map is not None else _swap_subject_bindings(text, hop_pictures)
    id_pics = [r for r in (hop_pictures or []) if (r.get("subject") is not None or r.get("tag") in subj_map)]
    bg_replaced = (mode_kind == "edit") or bool(re.search(
        r"instead of (?:the clip|<Video 1>)|setting comes from|background plate",
        text, re.I,
    ))
    if "subject_definitions:" in text and "summary:" in text:
        pre, rest = text.split("summary:", 1)
        for tag, ord_n in (hop_ords or {}).items():
            pic_tok = f"<Picture {ord_n}>"
            pre = re.sub(r"@" + re.escape(tag) + r"\b(?:\s*\(" + re.escape(pic_tok) + r"\))?", pic_tok, pre)
            pre = re.sub(re.escape(pic_tok) + r"\s*\(\s*" + re.escape(pic_tok) + r"\s*\)", pic_tok, pre)
        if is_head:
            pre = re.sub(
                r";\s*[^.\n]*?\bwearing\b[^.\n]*?(?=\s+shown\s+in\s+<Picture|\.)",
                "",
                pre,
                flags=re.I,
            )
        defs_body = pre.split("subject_definitions:", 1)[-1].strip()
        prefix_lines = []
        has_multi_shot = bool(re.search(r"\[Shot\s+[2-9]\d*\]", text))
        if "<Video 1> is the source video" not in defs_body:
            shot_phrase = "all shots" if has_multi_shot else "one continuous shot"
            if bg_replaced:
                prefix_lines.append(
                    f"<Video 1> is the source video for the editing task: {shot_phrase} "
                    "supplying the camera movement, framing, timing and subject motion."
                )
            else:
                prefix_lines.append(
                    f"<Video 1> is the source video for the editing task: {shot_phrase} "
                    "supplying the scene, camera movement, framing, timing and performance."
                )
        if hop_ords and not re.search(r"<Picture\s+1>\s+(?:is|and\s+<Picture)", defs_body):
            ordered_tags = [t for t, _o in sorted(hop_ords.items(), key=lambda kv: kv[1])]
            pin_labels = [f"<Picture {hop_ords[t]}>" for t in ordered_tags if str(t).startswith("swap_pin_")]
            char_labels = [f"<Picture {hop_ords[t]}>" for t in ordered_tags if not str(t).startswith("swap_pin_")]
            if pin_labels:
                if len(pin_labels) == 1:
                    prefix_lines.append(f"{pin_labels[0]} is a reference frame of the target video.")
                else:
                    prefix_lines.append(
                        ", ".join(pin_labels[:-1]) + f" and {pin_labels[-1]} are reference frames "
                        "of the target video."
                    )
            if char_labels:
                if len(char_labels) == 1:
                    prefix_lines.append(f"{char_labels[0]} is a character reference image.")
                else:
                    prefix_lines.append(
                        ", ".join(char_labels[:-1]) + f" and {char_labels[-1]} are character reference images."
                    )
        has_ward_override = bool(re.search(r"\bwears\b", defs_body, re.I))
        for idx, r in enumerate(id_pics):
            p_ord = (hop_ords or {}).get(r["tag"], idx + 1)
            s_ord = subj_map.get(r["tag"], idx + 1)
            desc = str(r.get("desc") or "").strip().rstrip(".")
            already_described = bool(re.search(
                rf"<Subject\s*{s_ord}\s*>[^\n]*(?:woman|man|skin|hair|eyes|face|build|features|wearing)",
                defs_body, re.I,
            ))
            if desc and not already_described and not is_head and not is_face_only and not has_ward_override and desc.lower()[:20] not in defs_body.lower():
                prefix_lines.append(
                    f"<Subject {s_ord}> in <Picture {p_ord}> is {desc}, replacing the "
                    "performer in <Video 1>."
                )
        combined_defs = ("\n".join(prefix_lines) + ("\n" + defs_body if defs_body else "")).strip()
        text = "subject_definitions:\n" + combined_defs + "\n\nsummary:" + rest

    # Upgrade summary task prefix to Viggle Remake's [video editing + ...]
    remake_task = (
        "[video editing + scene editing]"
        if mode_kind == "edit"
        else "[video editing + character replacement]"
    )
    text = re.sub(
        r"\[video generation \+ reference(?:\s*\+\s*audio reuse)?\]",
        remake_task,
        text,
        flags=re.I,
    )

    # Inject retention_analysis: between summary: and detailed_description: if absent
    if "retention_analysis:" not in text and "detailed_description:" in text:
        ret_lines = [
            (
                "<Video 1> (source video editing): fully_preserved - the camera framing and "
                "movement, and the motion and timing of every action are copied frame for frame."
                if bg_replaced else
                "<Video 1> (source video editing): fully_preserved - the single continuous shot, "
                "the camera framing and movement, the lighting, and the motion and timing of every "
                "action are copied frame for frame."
            )
        ]
        for idx, r in enumerate(hop_pictures or []):
            p_ord = (hop_ords or {}).get(r["tag"], idx + 1)
            is_id = (r.get("subject") is not None) or (r.get("tag") in subj_map)
            is_pin = str(r.get("tag") or "").startswith("swap_pin_")
            ref_kind = "a frame of the target video" if is_pin else "a character reference image"
            s_ord = subj_map.get(r["tag"], idx + 1)
            if is_head and is_id:
                ret_lines.append(
                    f"<Picture {p_ord}> (appears in [Shot 1]): reference - {ref_kind}. "
                    f"The face, head, hair and skin tone of <Subject {s_ord}> are taken "
                    f"from <Picture {p_ord}>."
                )
            elif is_face_only and is_id:
                ret_lines.append(
                    f"<Picture {p_ord}> (appears in [Shot 1]): reference - {ref_kind}. "
                    f"The facial features of <Subject {s_ord}> are taken "
                    f"from <Picture {p_ord}>."
                )
            else:
                ret_lines.append(
                    f"<Picture {p_ord}> (appears in [Shot 1]): reference - {ref_kind}. "
                    f"The appearance and details shown in <Picture {p_ord}> are taken from "
                    f"<Picture {p_ord}>."
                )
        if id_pics:
            for idx, r in enumerate(id_pics):
                p_ord = (hop_ords or {}).get(r["tag"], idx + 1)
                s_ord = subj_map.get(r["tag"], idx + 1)
                ret_lines.append(
                    f"<Subject {s_ord}> (appears in [Shot 1]): fully_preserved - the appearance "
                    f"from <Picture {p_ord}> stays identical in every frame."
                )
        else:
            ret_lines.append(
                "<Subject 1> (appears in [Shot 1]): fully_preserved - the subject's appearance "
                "stays identical in every frame."
            )
        ret_block = "retention_analysis:\n" + "\n".join(ret_lines) + "\n\n"
        text = text.replace("detailed_description:", ret_block + "detailed_description:", 1)

    # Clean internal (VISUAL) / (SOUND) markers into Viggle Remake timestamped Shot 1 format
    text = re.sub(
        r"\[Shot 1\]\s*(?:\d+(?:\.\d+)?\s*(?:to|-)\s*\d+(?:\.\d+)?\s*s?\s*)?\n?\s*\(VISUAL\)\s*",
        "[Shot 1] At 00:00.000 ",
        text,
        flags=re.I,
    )
    text = re.sub(r"\(VISUAL\)\s*", "", text)
    text = re.sub(r"\n?\s*\(SOUND\)\s*[^\n]*", "", text)
    return text


# hop_refine=split: the refine as the hop's own finish, not a second pass. The
# hop samples its schedule down to the start of its last K steps (K =
# refine_steps), then those K steps -- each cut in SPLIT_EXTEND -- continue the
# same latent with no new noise, on refine_model / refine_sampler. Nothing is
# re-noised and there is no second copy to blend: what is decoded is what the
# next hop is pinned to. Continuity holds because both stages carry the hop's
# own conditioning, Motion-Context pin included -- the same reason a boosted
# hop still continues. SPLIT_EXTEND is BOOST_EXTEND's midpoint rule, not its
# value by coincidence: one midpoint per gap.
SPLIT_EXTEND = 2
# Below this the upsample tile budget is read as "the recipe's": 0 is the
# documented default, and a graph saved with split_finish_aug in that widget
# slot casts its 0.999 / 0.85 to 0. One widget step, so no real budget a user
# dials in is ever overridden.
UPSAMPLE_MIN_TILE_TOKENS = 1024
SPLIT_DEFAULT_K = 2         # refine_steps=0 ("the hop's steps") means this here


# Anti-Burn (Imagineer13, h3_antiburn_universal_v1, MiniMax H3 community license): a
# LoRA trained so a continuation looks like a fresh generate, which stops the
# motion_context join burn. It softens by design (10-31: no burn over 6 hops, mid band
# x0.76 at hop 2 with hop_refine on top). So: continuation hops only (hop 1 and
# restarts are fresh), every step but the last ANTIBURN_PLAIN_STEPS on the LoRA, those
# on the plain model so each hop draws its own fine detail; no refine on those hops
# (the LoRA does refine's job). Used when the file is in models/loras; no widget.
# Off while the encoded pin (MC_PIN_ENCODED) is tested: it targets the same burn at its cause.
ANTIBURN_AUTO = False
ANTIBURN_FILE = "h3_antiburn_universal_v1.safetensors"
ANTIBURN_STRENGTH = 0.5
ANTIBURN_PLAIN_STEPS = 2


def _antiburn_lora():
    """The Anti-Burn LoRA's name in models/loras (any subfolder), or None."""
    if not ANTIBURN_AUTO:
        return None
    try:
        import folder_paths  # noqa: PLC0415
        names = list(folder_paths.get_filename_list("loras"))
    except Exception:  # noqa: BLE001
        return None
    for nm in names:
        if str(nm).replace("\\", "/").rsplit("/", 1)[-1].lower() == ANTIBURN_FILE:
            return nm
    return None


def _antiburn_sampled(latent, *, noise, guider, plain_guider, sampler, hop_sigmas,
                      plain_steps, hop_no):
    """One continuation hop: the Anti-Burn model for all but the last `plain_steps`
    steps, the plain model for those. Same hand-off as _split_sampled (stage 2 adds
    no noise), but no extended finish: the schedule is the hop's own."""
    n = int(hop_sigmas.shape[-1]) - 1
    k = max(0, min(int(plain_steps), n - 1))
    if k == 0:
        return _result(_core_call(
            SamplerCustomAdvanced, "the anti-burn sampler",
            noise=noise, guider=guider, sampler=sampler,
            sigmas=hop_sigmas, latent_image=latent))[0]
    hi, lo = hop_sigmas[:n - k + 1].clone(), hop_sigmas[n - k:].clone()
    print(f"[{TAG}] hop {hop_no}: anti-burn {n - k} steps on the LoRA, last {k} on the "
          f"plain model (hand-off sigma {float(lo[0]):.4f})", flush=True)
    mid = _result(_core_call(
        SamplerCustomAdvanced, "the anti-burn sampler",
        noise=noise, guider=guider, sampler=sampler,
        sigmas=hi, latent_image=latent))[0]
    return _result(_core_call(
        SamplerCustomAdvanced, "the anti-burn plain finish",
        noise=_result(_core_call(DisableNoise, "the anti-burn finish noise"))[0],
        guider=plain_guider, sampler=sampler, sigmas=lo, latent_image=mid))[0]


# Encoded motion_context pin (10-31). The next hop used to continue from the raw sampler
# latent, which carries structure the decoder drops; each hop sharpened it further (the
# burn: DEVLOG 28, pin sigma 1.044 -> 1.061 on the raw latent, flat through the VAE round
# trip, face texture 84% vs 95%). Now the pin is the hop's delivered frames encoded again:
# what the next hop continues from is exactly what is seen. Picture only; the audio pin
# stays the raw audio latent.
MC_PIN_ENCODED = False   # 10-31 encpin_E: texture held, joins cut every hop (user) -> off


def _encoded_pin(sampled, imgs, vae, hop_no):
    """`sampled` with its video stream replaced by vae.encode(imgs). Unchanged (and
    logged) if the encode does not come back the sampled video's shape."""
    parts = _latents.from_dict(sampled) if sampled is not None else None
    if not parts or vae is None or imgs is None:
        return sampled
    try:
        z = vae.encode(imgs[..., :3])
    except Exception as e:  # noqa: BLE001
        print(f"[{TAG}] hop {hop_no}: encoded pin skipped ({type(e).__name__}); "
              "the raw latent is the pin", flush=True)
        return sampled
    v = parts[0]
    if tuple(z.shape) != tuple(v.shape):
        print(f"[{TAG}] hop {hop_no}: encoded pin skipped (encode {tuple(z.shape)} vs "
              f"sampled {tuple(v.shape)}); the raw latent is the pin", flush=True)
        return sampled
    out = dict(sampled)
    out.pop("noise_mask", None)
    out["samples"] = _latents.rebuild(sampled["samples"],
                                      [z.to(device=v.device, dtype=v.dtype)] + list(parts[1:]))
    return out


def _wt_sample(lat, plan, conds, *, model, sampler, sigmas, seed, label, song=None, voice=None):
    """Sample one (sub-)take latent over its windows. `conds`: one conditioning list per
    window, in window order. One window = the plain model on that window's conditioning.
    `song`: the take's audio latent from master_audio_file, frozen (see _wt_sample_seq).
    `voice`: (audio latent, steps mask) of dialogue_lock, frozen where the mask is < 1."""
    if voice is not None:
        lat = _splice_dialogue_audio(lat, *voice)
    if song is not None:
        import comfy.nested_tensor as nt  # noqa: PLC0415
        lat = _wt_song_lat(lat, song)
        _v, _a = list(lat["samples"].unbind())[:2]
        _vm = torch.ones((1, 1) + tuple(_v.shape[2:]), dtype=torch.float32)
        _am = torch.zeros((1, 1) + tuple(_a.shape[2:]), dtype=torch.float32)
        _old = lat.get("noise_mask")
        if _old is not None:      # a retake's held overlaps stay held
            _vm = _vm * list(_old.unbind())[0].to(_vm.dtype).cpu()
        lat["noise_mask"] = nt.NestedTensor((_vm, _am))
    flat = []
    for c in conds:
        flat.append(list(c)[0])
    one = len(plan["windows"]) == 1
    guider = _result(_core_call(
        BasicGuider, "the sand_tie guider",
        model=(model if one else _htw.install(model, plan)),
        conditioning=([flat[0]] if one else flat)))[0]
    noise = _result(_core_call(RandomNoise, "the sand_tie noise", noise_seed=int(seed)))[0]
    print(f"[{TAG}] sand_tie {label}: {plan['frames']} frames in {len(plan['windows'])} "
          f"window(s) of " + "/".join(str(w["f1"] - w["f0"]) for w in plan["windows"])
          + f" f, seed {int(seed)}", flush=True)
    out = dict(_result(_core_call(
        SamplerCustomAdvanced, "the sand_tie sampler",
        noise=noise, guider=guider, sampler=sampler, sigmas=sigmas, latent_image=lat))[0])
    out.pop("noise_mask", None)
    if song is not None:
        out = _wt_song_lat(out, song)
    return out


# Windowed take, in order (11-01). Drawing every window at once let each compose its own
# take and the overlaps cut (windowed_take_00001). So: the first steps run window by
# window, each one's overlap HELD (picture and sound) to the previous window's clean
# estimate at that step -- the motion_context hold, inside one trajectory, so no frame is
# finished twice -- then the last WT_FINISH_STEPS run blended over all windows.
WT_SEQUENTIAL = True
# A retake of 2+ hops drawn the same way as the take (window by window, head continuing
# the kept hop before by Motion-Context, tail held to the kept hop after). False = the
# old all-windows-at-once retake. Phase 1 CP-07: unproven until its 8-step A/B.
WT_RETAKE_SEQUENTIAL = False
WT_FINISH_STEPS = 2
# Finished hand-off: each window also runs its last steps alone, and the next window's
# overlap is held to those FINISHED frames instead of the step-K estimate (sharper hand-
# offs, ~+25% time). The take's blended finish still starts from the step-K states.
WT_FINISHED_HANDOFF = True    # 11-01 v2+mc: joins shifted at overlap ends (held to a rough step-K estimate)
# Overlaps kept as handed on: after the blended finish, each overlap is put back to the
# finished frames the next window continued from (11-01 v3: cut at the END of every other
# overlap, where the film switched from the blended overlap to a body built on the finished
# one). Needs WT_FINISHED_HANDOFF. A short ramp at the overlap START joins the window's own
# blended body to its own finished tail.
WT_HOLD_OVERLAPS = True
WT_HOLD_RAMP = 3          # latents
# Own finish: each window runs ALL its steps in one go, held on the finished frames before it,
# and those windows are the take: no hand-off run, no blended finish. OFF for the film: the
# blended finish smooths the joins (12-23, chain_00503: 84 s faster, but frame 192 stepped too).
# ON for the dialogue draft, whose picture nobody sees.
WT_OWN_FINISH = False
WT_DRAFT_OWN_FINISH = True
WT_REDRAWS = 1            # a hop heard saying the wrong words is drawn again, this many times
WT_TONE_RAMP = 12         # latents (~2 s): the tone pull eases in after an overlap, no step there
WT_MOTION_CONTEXT = True     # each window gets the previous window's overlap as clean keyframes
# take = shot (11-01, architecture): every window of a take gets the same shot words and its
# slice of one action timeline (take.py), all assembled as starts; the take anchor gives
# windows 2+ the take's own finished opening frame as a DiT-side reference image; cond,
# reference and anchor tokens stay at full attention under sparse-attention patches.
WT_TAKE_SHOT = True
WT_TAKE_ANCHOR = True
# Untested switches (Tier A, 11-16): OFF until a same-seed render A/B passes. Off keeps the
# 3.5.1 take keys and behaviour byte-for-byte.
WT_ANCHOR_LATE_PROG = 0.0    # Late-Lock: e.g. 0.65 = hold the Frame-0 take anchor out of the first 65% of steps
WT_PIN_MODE = "full"         # "full" = pin all overlap (3.5.1); "tail5" = Motion-Context pins only the last 5f (2 latents)
WT_PIN_ATTENTION = True
SWAP_VIDEO_FADE = None       # e.g. (0.55, 0.20): cosine V-slice fade on SWAP <Video 1> (fade_start, end_strength)

WT_TONE_LOCK = True
WT_TONE_STRENGTH = 0.5             # share of the way back to window 1's level per hand-off
WT_TONE_MATCH_STD = False          # also match the spread (00004: boosted colour on faces)
WT_TONE_CHROMA = False             # post-decode CIE Lab chroma-only lock (L* preserved)
WT_TONE_STD_CLAMP = (0.85, 1.18)   # the spread is matched within these ratios only
# The node's tone_lock widget (11-02): choice -> (strength, match spread). 0.5 = walk_night_mv_00005
# (people kept, street drift halved, one late snap); full = the 00004 lock (no drift, darker people);
# chroma = gentle 0.5 level handoff + CIE Lab chroma-only stabilization (L* face brightness preserved).
WT_TONE_CHOICES = {"0.5": (0.5, False), "0.75": (0.75, False), "full": (1.0, True), "chroma": (0.5, False)}
WT_TONE_DEFAULT = "0.5"


def _wt_set_tone(choice):
    """Set the tone lock from the node's tone_lock widget; an unknown value falls back to the default."""
    global WT_TONE_STRENGTH, WT_TONE_MATCH_STD, WT_TONE_CHROMA
    key = str(choice) if str(choice) in WT_TONE_CHOICES else WT_TONE_DEFAULT
    WT_TONE_STRENGTH, WT_TONE_MATCH_STD = WT_TONE_CHOICES[key]
    WT_TONE_CHROMA = (key == "chroma")
    return key


def _wt_tone_tag():
    """Take-key part for the tone lock; the 00004 full lock keeps its old '+tone' key."""
    if not WT_TONE_LOCK:
        return ""
    if WT_TONE_CHROMA:
        return f"+tone{float(WT_TONE_STRENGTH):g}+chroma"
    if WT_TONE_MATCH_STD and float(WT_TONE_STRENGTH) == 1.0:
        return "+tone"
    return f"+tone{float(WT_TONE_STRENGTH):g}" + ("sd" if WT_TONE_MATCH_STD else "")


def _wt_with_anchor(cond, anchor):
    """Conditioning plus the take anchor: the take's own finished opening frame (latent 0,
    a single-frame latent like any encoded reference still) as one more DiT-side
    reference image. Tagged `htc_late_anchor` so Late Lock can inject it late."""
    if anchor is None:
        return cond
    out = []
    for emb, d in cond:
        d2 = dict(d) if isinstance(d, dict) else {}
        refs = list(d2.get("minimax_refs") or [])
        refs.append({"kind": "image", "latent_h": int(anchor.shape[3]),
                     "latent_w": int(anchor.shape[4]), "latent": anchor,
                     "htc_late_anchor": True})
        d2["minimax_refs"] = refs
        out.append([emb, d2])
    return out


def _wt_tail5_keyframes(x0_v, x0_a, pw, ov_f, ova, v_dtype, a_dtype):
    """tail5 Motion-Context keyframes: the previous window's last 2 latents (1 + 4 frames)
    as ONE keyframe at `ov_f - 5`, plus the end-aligned audio overlap at frame 0.

    One keyframe, not one per latent: core lays a keyframe out with the 1,4,4,4,4 token
    pattern counted from its own first latent (PackedLayout._video_grid), so a lone
    4-frame latent would be read as a 1-frame key token. Windows start on the 5-latent
    grid and hops are 17n+5, so `l1 - 2` is a 1-frame key latent and the pair is exact."""
    l1, a1 = int(pw["l1"]), int(pw["a1"])
    return [
        {"resolved_frame_index": ov_f - 5,
         "latent": x0_v[:, :, l1 - 2:l1].to(v_dtype).clone()},
        {"resolved_frame_index": 0.0,
         "audio_latent": x0_a[..., a1 - ova:a1].to(a_dtype).clone()},
    ]


_WT_LATE_ANCHOR_SEQ = 0


def _wt_late_anchor_wrapper(model, min_prog=WT_ANCHOR_LATE_PROG):
    """Hold `htc_late_anchor` out of `minimax_payload` during early steps (`prog < min_prog`)
    so motion/pose settle freely before snapping back to Window 1's opening color/texture."""
    global _WT_LATE_ANCHOR_SEQ
    if model is None or not hasattr(model, "add_wrapper_with_key") or float(min_prog) <= 0.0:
        return model
    from contextvars import ContextVar  # noqa: PLC0415
    import comfy.patcher_extension as _pe  # noqa: PLC0415

    _WT_LATE_ANCHOR_SEQ += 1
    key = f"htc_wt_late_anchor_{_WT_LATE_ANCHOR_SEQ}"
    start_var = ContextVar(key, default=1000.0)
    shift_var = ContextVar(key + "_shift", default=1.0)
    gate = float(min_prog)

    def _schedule(executor, noise, latent_image, sampler, sigmas, *args, **kwargs):
        try:
            sampling = executor.class_obj.model_patcher.get_model_object("model_sampling")
            start = float(sampling.timestep(sigmas[0]))
        except Exception:
            start = 1000.0
        tok = start_var.set(start)
        tok_s = shift_var.set(_refmod._sampling_shift(executor))
        try:
            return executor(noise, latent_image, sampler, sigmas, *args, **kwargs)
        finally:
            start_var.reset(tok)
            shift_var.reset(tok_s)

    def _wrapper(executor, x, timestep, context, transformer_options={}, **kwargs):
        payload = kwargs.get("minimax_payload")
        refs = (payload or {}).get("refs") or ()
        if not payload or not any(isinstance(r, dict) and r.get("htc_late_anchor") for r in refs):
            return executor(x, timestep, context, transformer_options=transformer_options, **kwargs)
        # By step, not raw sigma: on the 8-step shift-12 grid raw-sigma progress
        # never passed 0.368, so a 0.65 gate held the anchor out of EVERY step.
        prog = _refmod._denoise_progress(transformer_options, timestep, start_var.get(),
                                         shift_var.get())
        if prog >= gate:
            return executor(x, timestep, context, transformer_options=transformer_options, **kwargs)
        kept_refs = [r for r in refs if not (isinstance(r, dict) and r.get("htc_late_anchor"))]
        kfs = payload.get("keyframes") or []
        mixed = {k: v for k, v in payload.items() if k != "layout"}
        mixed["refs"] = kept_refs
        mixed["cond_video_latents"] = ([kf["latent"] for kf in kfs if kf.get("latent") is not None]
                                       + [r["latent"] for r in kept_refs if "latent" in r])
        mixed["cond_audio_latents"] = ([kf["audio_latent"] for kf in kfs if kf.get("audio_latent") is not None]
                                       + [r["audio_latent"] for r in kept_refs if r.get("audio_latent") is not None])
        return executor(x, timestep, context, transformer_options=transformer_options,
                        **dict(kwargs, minimax_payload=mixed))

    out = model.clone()
    out.add_wrapper_with_key(_pe.WrappersMP.OUTER_SAMPLE, key, _schedule)
    out.add_wrapper_with_key(_pe.WrappersMP.DIFFUSION_MODEL, key, _wrapper)
    _outermost(out, _pe.WrappersMP.DIFFUSION_MODEL, key)
    return out


def _outermost(model, wrapper_type, key):
    """Move `key`'s wrappers to the front of `wrapper_type` (index 0 runs first, outside
    every other). A wrapper that edits `minimax_payload` must sit outside any wrapper that
    reads it: H3 TokenMask LoRA builds its packed layout from the payload it is handed, and
    with the late anchor stripped inside it the rows came up 576 short (keystone, 12-02)."""
    try:
        d = model.wrappers.get(wrapper_type)
        if isinstance(d, dict) and key in d:
            model.wrappers[wrapper_type] = {key: d[key], **{k: v for k, v in d.items() if k != key}}
    except Exception:  # noqa: BLE001 -- order only; never stop a run
        pass


class _WtNoise:
    """One noise field for the whole take, handed to each window as its own slice."""
    def __init__(self, seed, noise):
        self.seed = int(seed)
        self._noise = noise

    def generate_noise(self, input_latent):
        return self._noise


def _wt_song_lat(lat, song):
    """The take latent with its audio replaced by the song's (master_audio_file)."""
    import comfy.nested_tensor as nt  # noqa: PLC0415
    v, a = list(lat["samples"].unbind())[:2]
    z = song.to(device=a.device, dtype=a.dtype)
    if tuple(z.shape) != tuple(a.shape):
        raise RuntimeError(f"{TAG}: sand_tie song lock: song latent {tuple(z.shape)} "
                           f"!= take audio {tuple(a.shape)}")
    out = dict(lat)
    out["samples"] = nt.NestedTensor((v, z.clone()))
    return out


def _wt_tone_stats(v):
    """Per-channel mean/std of a video latent [B, C, T, H, W] -> ([1,C,1,1,1], [1,C,1,1,1])."""
    x = v.float()
    return (x.mean(dim=(0, 2, 3, 4), keepdim=True), x.std(dim=(0, 2, 3, 4), keepdim=True).clamp_min(1e-6))


def _wt_tone_lock(dv, ov, ref, *, start, sigma, ramp=0):
    """Pull a window's clean estimate `dv` (frames from `start` on: the held overlap is already
    the previous window's, locked) to the take's tone `ref` = window 1's per-channel mean/std,
    and move its running state `ov` toward it. Only the global level per channel moves; the
    frame-to-frame content is untouched.

    Known, kept on purpose (review 11-02): core hands `ov` back already divided by (1 - sigma)
    (CONST.inverse_noise_scaling), so adding (1 - sigma) x shift here reaches the finish as
    (1 - sigma)^2 x shift, a weaker pull on the blended finish than on the hand-off (`dv`, which
    gets the full shift). Every GPU-measured tone render (walk_night_mv_00004 / 00005) ran this
    way; the full shift on `ov` would change what each tone_lock setting looks like, so it waits
    for a render to judge it.

    `ramp` > 0: the pull grows from nothing at `start` to full over that many latents."""
    if ref is None or int(dv.shape[2]) <= int(start):
        return dv, ov
    body = dv[:, :, start:].float()
    mu, sd = _wt_tone_stats(body)
    if WT_TONE_MATCH_STD:
        lo, hi = WT_TONE_STD_CLAMP
        target = (body - mu) * (ref[1] / sd).clamp(lo, hi) + ref[0]
    else:
        target = body - mu + ref[0]
    shift = float(WT_TONE_STRENGTH) * (target - body)
    if int(ramp) > 0:
        t = torch.arange(1, int(body.shape[2]) + 1, dtype=body.dtype, device=body.device)
        shift = shift * (t / (int(ramp) + 1)).clamp(max=1.0).view(1, 1, -1, 1, 1)
    fixed = body + shift
    dv = dv.clone()
    ov = ov.clone()
    dv[:, :, start:] = fixed.to(dv.dtype)
    ov[:, :, start:] = (ov[:, :, start:].float() + (1.0 - float(sigma)) * shift).to(ov.dtype)
    return dv, ov


def _wt_sample_seq(lat, plan, conds, *, model, sampler, sigmas, seed, label, song=None,
                   seeds=None, holds=None, anchor0=None, anchor_from=1, voice=None, own=None,
                   listen=None):
    """Sample a take: steps 1..K window by window in order, each overlap held to the
    previous window's clean estimate, then the last steps blended over all windows.
    `own` (default WT_OWN_FINISH): every window runs all its steps instead, no blended finish.

    `listen(k, latent)` -> window k's conditioning, rewritten from what window k-1 really
    said (its finished latent), or None to keep the one it has.

    `song` (master_audio_file, 11-01): the take's audio latent, encoded from the song.
    It is the sound of every window, frozen (noise_mask 0 on audio, as the motion_context
    song lock), so the picture is drawn to the song; the finished take's sound is the
    song again, whatever the blended finish did to it.

    `voice` (dialogue_lock): (audio latent, steps mask) on the take's audio steps. Where the
    mask is < 1 every window holds that latent, as it holds a song; the rest is generated.

    `seeds`: per window, a shot's own seed or None. Window k's own frames (past the overlap
    it is held on) take their noise from it, so a hop seed set on a shot reaches a fresh
    take as it reaches a retake of that hop.

    `holds` (a retake, WT_RETAKE_SEQUENTIAL): `{"v", "a"}` the stored latents of the re-drawn
    range, `{"hold_v", "hold_a"}` the ranges kept from the neighbours (`wtake.sub_plan`), and
    optionally `"head_ctx"` `{"v", "a", "ov_f"}` = the kept hop before it, which window 1
    continues from by Motion-Context as every later window does. Held ranges are masked in
    every window they touch and put back exactly after the blended finish. `anchor0` is the
    take's own anchor, shown to windows `k >= anchor_from` (a retake must not re-anchor on
    its first window's frame). Without `holds` nothing changes."""
    import comfy.nested_tensor as nt  # noqa: PLC0415
    import comfy.sample as cs  # noqa: PLC0415
    wins = plan["windows"]
    n = int(sigmas.shape[-1]) - 1
    fin = max(1, min(int(WT_FINISH_STEPS), n - 1))
    k_sw = n - fin
    own = bool(WT_OWN_FINISH if own is None else own)
    if len(wins) == 1 or (k_sw < 1 and not own):
        return _wt_sample(lat, plan, conds, model=model, sampler=sampler, sigmas=sigmas,
                          seed=seed, label=label, song=song, voice=voice)
    full_v, full_a = list(lat["samples"].unbind())[:2]
    if song is not None:
        full_a = song.to(device=full_a.device, dtype=full_a.dtype)
        print(f"[{TAG}] sand_tie {label}: sound = the song, frozen in every window", flush=True)
    vz = vm_a = None
    if voice is not None:
        vz = voice[0].to(device="cpu", dtype=torch.float32)
        vm_a = voice[1].to(device="cpu", dtype=torch.float32).reshape(-1)

    def _voiced(a, a0, a1):      # the held lines put back into a clean estimate of a0..a1
        if vz is None:
            return a
        m = vm_a[a0:a1].to(device=a.device, dtype=a.dtype)
        return a * m + vz[..., a0:a1].to(device=a.device, dtype=a.dtype) * (1 - m)
    nv, na = list(cs.prepare_noise(lat["samples"], int(seed)).unbind())[:2]
    if any(sd is not None for sd in list(seeds or [])[1:len(wins)]):
        nv, na = nv.clone(), na.clone()
    for k, sd in enumerate(seeds or []):
        if k == 0 or k >= len(wins) or sd is None:
            continue
        w, pw = wins[k], wins[k - 1]
        ovl, ova = max(0, pw["l1"] - w["l0"]), max(0, pw["a1"] - w["a0"])
        ev, ea = list(cs.prepare_noise(lat["samples"], int(sd)).unbind())[:2]
        nv[:, :, w["l0"] + ovl:w["l1"]] = ev[:, :, w["l0"] + ovl:w["l1"]]
        na[..., w["a0"] + ova:w["a1"]] = ea[..., w["a0"] + ova:w["a1"]]
        print(f"[{TAG}] sand_tie {label}: window {k + 1} draws its own frames from seed {int(sd)}",
              flush=True)
        del ev, ea
    hi, lo = sigmas[:k_sw + 1].clone(), sigmas[k_sw:].clone()
    st_v = torch.zeros_like(full_v, dtype=torch.float32)
    st_a = torch.zeros_like(full_a, dtype=torch.float32)
    x0_v = torch.zeros_like(st_v)
    x0_a = torch.zeros_like(st_a)
    anchor = anchor0
    tone_ref = None
    if own:
        hi = sigmas.clone()
        print(f"[{TAG}] sand_tie {label}: {plan['frames']} frames, {len(wins)} windows in order, "
              f"all {n} steps each, every one held on the finished one before; seed {int(seed)}",
              flush=True)
    else:
        print(f"[{TAG}] sand_tie {label}: {plan['frames']} frames, {len(wins)} windows in order "
          f"for {k_sw} steps (each held on the one before"
          + (", finished" if WT_FINISHED_HANDOFF else "")
          + f"), then {fin} blended; seed {int(seed)}", flush=True)
    conds = list(conds)
    check = getattr(listen, "check", None)
    tries = []                                   # this window's drawings: (score, seed, states)
    k = -1
    while k + 1 < len(wins) or tries:
        k += 0 if tries else 1
        w = wins[k]
        l0, l1, a0, a1 = w["l0"], w["l1"], w["a0"], w["a1"]
        if listen is not None and k > 0 and not tries:
            _pw = wins[k - 1]
            _new = listen(k, {"samples": nt.NestedTensor((
                x0_v[:, :, _pw["l0"]:_pw["l1"]].clone(), x0_a[..., _pw["a0"]:_pw["a1"]].clone()))})
            if _new is not None:
                conds[k] = _new              # the blended finish reads it too
        sv = torch.zeros_like(full_v[:, :, l0:l1])
        sa = (full_a[..., a0:a1].clone() if song is not None
              else torch.zeros_like(full_a[..., a0:a1]))
        sub = {}
        ovl = ova = 0
        if k > 0:
            ovl = max(0, wins[k - 1]["l1"] - l0)
            ova = max(0, wins[k - 1]["a1"] - a0)
            sv[:, :, :ovl] = x0_v[:, :, l0:l0 + ovl].to(sv.dtype)
            if song is None:
                sa[..., :ova] = x0_a[..., a0:a0 + ova].to(sa.dtype)
        if vz is not None:       # the overlap already carries its lines in x0_a
            _vk = vm_a[a0:a1] < 1.0
            _vk[:ova] = False
            sa = torch.where(_vk.to(sa.device), vz[..., a0:a1].to(device=sa.device, dtype=sa.dtype), sa)
        _hv, _ha = [], []
        if holds:
            _hv = [(max(x, l0) - l0, min(y, l1) - l0) for x, y in holds.get("hold_v", ())
                   if min(y, l1) > max(x, l0)]
            _ha = ([(max(x, a0) - a0, min(y, a1) - a0) for x, y in holds.get("hold_a", ())
                    if min(y, a1) > max(x, a0)] if song is None else [])
            for x, y in _hv:
                sv[:, :, x:y] = holds["v"][:, :, l0 + x:l0 + y].to(device=sv.device, dtype=sv.dtype)
            for x, y in _ha:
                sa[..., x:y] = holds["a"][..., a0 + x:a0 + y].to(device=sa.device, dtype=sa.dtype)
        if k > 0 or song is not None or vz is not None or _hv or _ha:
            vm = torch.ones((1, 1) + tuple(sv.shape[2:]), dtype=torch.float32)
            am = torch.ones((1, 1) + tuple(sa.shape[2:]), dtype=torch.float32)
            pin_off = (max(0, ovl - 2) if (str(WT_PIN_MODE) == "tail5" and ovl > 2) else 0)
            vm[:, :, pin_off:ovl] = 0.0
            am[..., :ova] = 0.0
            if song is not None:
                am[...] = 0.0
            if vz is not None:
                am = torch.minimum(am, vm_a[a0:a1].expand_as(am))
            for x, y in _hv:
                vm[:, :, x:y] = 0.0
            for x, y in _ha:
                am[..., x:y] = 0.0
            sub["noise_mask"] = nt.NestedTensor((vm, am))
        sub["samples"] = nt.NestedTensor((sv, sa))
        noise = _WtNoise(seed, nt.NestedTensor((nv[:, :, l0:l1].clone(), na[..., a0:a1].clone())))
        cond_k = [list(conds[k])[0]]
        if k >= anchor_from:
            cond_k = _wt_with_anchor(cond_k, anchor)
        _hc = (holds or {}).get("head_ctx") if k == 0 else None
        if _hc is not None and WT_MOTION_CONTEXT:
            # A retake's first window continues the kept hop before it, the way every
            # later window continues the one before it.
            ctx = {"samples": nt.NestedTensor((
                _hc["v"].to(full_v.dtype).clone(), _hc["a"].to(full_a.dtype).clone()))}
            try:
                cond_k = _HTCMotionContext().apply(
                    conditioning=cond_k, vae=None, latent=sub, context_length=str(_hc["ov_f"]),
                    audio_context_length=_hc["ov_f"], context_latent=ctx)[0]
            except (ValueError, RuntimeError) as _e:
                print(f"[{TAG}] sand_tie {label}: head Motion-Context skipped ({_e}); "
                      "held by mask only", flush=True)
            del ctx
        if k > 0 and WT_MOTION_CONTEXT:
            # The hold alone is not followed: under the mask the held frames are re-noised
            # every step, so early on the model barely sees them and composes its own take.
            # tail5 pins only the final 5f (2 latents) immediately before the new body, while
            # full pins all ovl frames; audio overlap always stays pinned.
            pw = wins[k - 1]
            ov_f = int(pw["f1"] - w["f0"])
            if str(WT_PIN_MODE) == "tail5" and ovl > 2 and ov_f >= 22:
                _kfs = _wt_tail5_keyframes(x0_v, x0_a, pw, ov_f, ova, full_v.dtype, full_a.dtype)
                _emb, _ed = cond_k[0][0], dict(cond_k[0][1])
                _kept_kfs = [dict(kf) for kf in (_ed.get("minimax_keyframes") or ())
                             if kf.get("resolved_frame_index", 0) >= ov_f]
                _ed["minimax_keyframes"] = _kept_kfs + _kfs
                cond_k = [[_emb, _ed]]
            else:
                ctx = {"samples": nt.NestedTensor((
                    x0_v[:, :, pw["l0"]:pw["l1"]].to(full_v.dtype).clone(),
                    x0_a[..., pw["a0"]:pw["a1"]].to(full_a.dtype).clone()))}
                try:
                    cond_k = _HTCMotionContext().apply(
                        conditioning=cond_k, vae=None, latent=sub, context_length=str(ov_f),
                        audio_context_length=ov_f, context_latent=ctx)[0]
                except (ValueError, RuntimeError) as _e:
                    print(f"[{TAG}] sand_tie window {k + 1}: Motion-Context skipped ({_e}); "
                          "held by mask only", flush=True)
                del ctx
        guider = _result(_core_call(
            BasicGuider, "the sand_tie guider",
            model=model, conditioning=cond_k))[0]
        res = _result(_core_call(
            SamplerCustomAdvanced, "the sand_tie layout sampler",
            noise=noise, guider=guider, sampler=sampler, sigmas=hi, latent_image=sub))
        ov, oa = [t.float().cpu() for t in list(res[0]["samples"].unbind())[:2]]
        dv, da = [t.float().cpu() for t in list(res[1]["samples"].unbind())[:2]]
        if WT_FINISHED_HANDOFF and not own and k + 1 < len(wins):
            # no hold here: a mask would treat the running state as clean. Only the
            # window's tail (beyond its own held head) is handed on.
            _fm = {"samples": res[0]["samples"]}
            _fz = _result(_core_call(
                SamplerCustomAdvanced, "the sand_tie hand-off sampler",
                noise=_result(_core_call(DisableNoise, "the sand_tie hand-off noise"))[0],
                guider=guider, sampler=sampler, sigmas=lo, latent_image=_fm))[0]
            dv, da = [t.float().cpu() for t in list(_fz["samples"].unbind())[:2]]
            del _fz, _fm
        if song is not None:
            da = full_a[..., a0:a1].float().cpu()   # the clean estimate of the sound is the song
        da = _voiced(da, a0, a1)
        if WT_TONE_LOCK:
            if k == 0:
                tone_ref = _wt_tone_stats(dv)
            else:
                dv, ov = _wt_tone_lock(dv, ov, tone_ref, start=ovl, sigma=float(hi[-1]),
                                       ramp=(WT_TONE_RAMP if own else 0))
        if check is not None:
            # Heard before anything is built on it: wrong words = the same window once more
            # from other noise, and the better one stays.
            bad = check(k, {"samples": nt.NestedTensor((dv.clone(), da.clone()))})
            tries.append((bad, ov, oa, dv, da, conds[k]))
            if bad and len(tries) <= int(WT_REDRAWS):
                _new = listen.retry(k)
                if _new is not None:
                    conds[k] = _new
                pw = wins[k - 1] if k else None
                ovl_ = max(0, pw["l1"] - l0) if k else 0
                ova_ = max(0, pw["a1"] - a0) if k else 0
                ev, ea = list(cs.prepare_noise(
                    lat["samples"], int(seed) + 7919 * (k + 1) * len(tries)).unbind())[:2]
                nv, na = nv.clone(), na.clone()
                nv[:, :, l0 + ovl_:l1] = ev[:, :, l0 + ovl_:l1]
                na[..., a0 + ova_:a1] = ea[..., a0 + ova_:a1]
                del ev, ea, res, ov, oa, dv, da, sub, guider
                continue
            best = min(range(len(tries)), key=lambda q: tries[q][0])
            _bad, ov, oa, dv, da, conds[k] = tries[best]
            if len(tries) > 1:
                listen.keep(k, best, _bad)
            tries = []
        if k == 0:
            st_v[:, :, l0:l1], st_a[..., a0:a1] = ov, oa
            x0_v[:, :, l0:l1], x0_a[..., a0:a1] = dv, da
            if WT_TAKE_ANCHOR and anchor0 is None:
                anchor = dv[:, :, 0:1].to(full_v.dtype).clone()
                print(f"[{TAG}] sand_tie {label}: take anchor = window 1's "
                      + ("finished" if (own or WT_FINISHED_HANDOFF) else "step-" + str(k_sw))
                      + " opening frame, shown to windows 2+", flush=True)
        else:
            # the running state crossfades over the overlap; the clean estimate there stays
            # the previous window's (it was held to exactly that)
            if ovl:
                r = torch.linspace(0, 1, ovl + 2)[1:-1].view(1, 1, ovl, 1, 1)
                st_v[:, :, l0:l0 + ovl] = st_v[:, :, l0:l0 + ovl] * (1 - r) + ov[:, :, :ovl] * r
            if ova:
                ra = torch.linspace(0, 1, ova + 2)[1:-1].view(*([1] * (oa.ndim - 1)), ova)
                st_a[..., a0:a0 + ova] = st_a[..., a0:a0 + ova] * (1 - ra) + oa[..., :ova] * ra
            st_v[:, :, l0 + ovl:l1], st_a[..., a0 + ova:a1] = ov[:, :, ovl:], oa[..., ova:]
            x0_v[:, :, l0 + ovl:l1], x0_a[..., a0 + ova:a1] = dv[:, :, ovl:], da[..., ova:]
        del res, ov, oa, dv, da, sub, guider
    if own:
        out = dict(lat)
        out["samples"] = nt.NestedTensor((x0_v.to(full_v.dtype), x0_a.to(full_a.dtype)))
    else:
        flat = [list(c)[0] for c in conds]
        if anchor is not None:
            flat = [(_wt_with_anchor([c], anchor)[0] if k >= anchor_from else c)
                    for k, c in enumerate(flat)]
        guider = _result(_core_call(
            BasicGuider, "the sand_tie finish guider",
            model=_htw.install(model, plan), conditioning=flat))[0]
        mid = {"samples": nt.NestedTensor((st_v.to(full_v.dtype), st_a.to(full_a.dtype)))}
        out = dict(_result(_core_call(
            SamplerCustomAdvanced, "the sand_tie finish sampler",
            noise=_result(_core_call(DisableNoise, "the sand_tie finish noise"))[0],
            guider=guider, sampler=sampler, sigmas=lo, latent_image=mid))[0])
    out.pop("noise_mask", None)
    if WT_HOLD_OVERLAPS and WT_FINISHED_HANDOFF and not own:
        fv, fa = [t for t in list(out["samples"].unbind())[:2]]
        fv, fa = fv.clone(), fa.clone()
        for k in range(1, len(wins)):
            w, pw = wins[k], wins[k - 1]
            l0, ovl = w["l0"], max(0, pw["l1"] - w["l0"])
            a0, ova = w["a0"], max(0, pw["a1"] - w["a0"])
            if ovl:
                held = x0_v[:, :, l0:l0 + ovl].to(device=fv.device, dtype=fv.dtype)
                r = torch.ones(ovl, dtype=fv.dtype, device=fv.device)
                nr = min(int(WT_HOLD_RAMP), ovl)
                r[:nr] = torch.linspace(0, 1, nr + 2, dtype=fv.dtype, device=fv.device)[1:-1]
                r = r.view(1, 1, ovl, 1, 1)
                fv[:, :, l0:l0 + ovl] = fv[:, :, l0:l0 + ovl] * (1 - r) + held * r
            if ova:
                helda = x0_a[..., a0:a0 + ova].to(device=fa.device, dtype=fa.dtype)
                na_ = max(1, int(round(ova * min(int(WT_HOLD_RAMP), ovl) / max(1, ovl))))
                ra = torch.ones(ova, dtype=fa.dtype, device=fa.device)
                ra[:na_] = torch.linspace(0, 1, na_ + 2, dtype=fa.dtype, device=fa.device)[1:-1]
                ra = ra.view(*([1] * (fa.ndim - 1)), ova)
                fa[..., a0:a0 + ova] = fa[..., a0:a0 + ova] * (1 - ra) + helda * ra
        out["samples"] = _latents.rebuild(out["samples"], [fv, fa])
        print(f"[{TAG}] sand_tie {label}: {len(wins) - 1} overlap(s) kept as the next window "
              "continued from them", flush=True)
    if vz is not None and not own:
        # The blended finish runs unmasked: the lines go back as they were held.
        fv, fa = [t for t in list(out["samples"].unbind())[:2]]
        out["samples"] = _latents.rebuild(out["samples"], [fv, _voiced(fa, 0, int(fa.shape[-1]))])
    if holds and (holds.get("hold_v") or holds.get("hold_a")):
        # The blended finish runs unmasked: the kept neighbours' overlaps go back as stored.
        fv, fa = [t.clone() for t in list(out["samples"].unbind())[:2]]
        for x, y in holds.get("hold_v", ()):
            fv[:, :, x:y] = holds["v"][:, :, x:y].to(device=fv.device, dtype=fv.dtype)
        if song is None:
            for x, y in holds.get("hold_a", ()):
                fa[..., x:y] = holds["a"][..., x:y].to(device=fa.device, dtype=fa.dtype)
        out["samples"] = _latents.rebuild(out["samples"], [fv, fa])
    if song is not None:
        out = _wt_song_lat(out, song)
    return out


def _wt_retake(lat, pl, a, b, hops, *, overlap_n, model, sampler, sigmas, song=None, voice=None,
               audio_vae=None):
    """Re-draw hops a..b of a stored take: cut their windows out of the take latent, hold
    the overlaps shared with the kept neighbours (noise_mask 0), sample, put back.
    `voice` (dialogue_lock) is on the whole take's audio steps; the held overlaps keep the
    stored sound."""
    import comfy.nested_tensor as nt  # noqa: PLC0415
    sp = _wt.sub_plan(pl, a, b, overlap_n)
    parts = list(_latents.from_dict(lat))
    v, au = parts[0], parts[1]
    listen = None
    if audio_vae is not None and song is None and voice is None:
        hear = _wt_listener(hops, pl, audio_vae, overlap_n,
                            f"retake of hop(s) {hops[a]['hop']}-{hops[b]['hop']}")
        if hear is not None:
            if a > 0:                            # the kept hop before it, as it was really said
                pw = pl["windows"][a - 1]
                hear(a, {"samples": nt.NestedTensor((
                    v[:, :, pw["l0"]:pw["l1"]].clone(), au[..., pw["a0"]:pw["a1"]].clone()))})

            def listen(k, part):
                return hear(k + a, part)
            listen.check = lambda k, part: hear.check(k + a, part)
            listen.keep = lambda k, i, bad: hear.keep(k + a, i, bad)
            listen.retry = lambda k: hear.retry(k + a)
    if v.ndim != 5 or au.ndim != 4:
        raise ValueError(f"{TAG}: sand_tie retake: stored take latent has shapes "
                         f"{tuple(v.shape)} / {tuple(au.shape)}")
    sv = v[:, :, sp["l0"]:sp["l1"]].clone()
    sa = au[..., sp["a0"]:sp["a1"]].clone()
    vmask = torch.ones((1, 1) + tuple(sv.shape[2:]), dtype=torch.float32, device=sv.device)
    amask = torch.ones((1, 1) + tuple(sa.shape[2:]), dtype=torch.float32, device=sa.device)
    for x, y in sp["hold_v"]:
        vmask[:, :, x:y] = 0.0
    for x, y in sp["hold_a"]:
        amask[..., x:y] = 0.0
    sub = {"samples": nt.NestedTensor((sv, sa)), "noise_mask": nt.NestedTensor((vmask, amask))}
    if voice is not None:
        _vm = voice[1][sp["a0"]:sp["a1"]].clone()
        for x, y in sp["hold_a"]:
            _vm[x:y] = 1.0
        voice = (voice[0][..., sp["a0"]:sp["a1"]], _vm)
    _anc = v[:, :, 0:1].clone() if WT_TAKE_ANCHOR else None
    if WT_RETAKE_SEQUENTIAL and len(sp["plan"]["windows"]) > 1:
        # The way the take itself was drawn: window by window, the first continuing the
        # kept hop before it, the last held to the kept hop after it.
        holds = {"v": sv, "a": sa, "hold_v": sp["hold_v"], "hold_a": sp["hold_a"]}
        if a > 0:
            pw, w0 = pl["windows"][a - 1], pl["windows"][a]
            holds["head_ctx"] = {"v": v[:, :, pw["l0"]:pw["l1"]].clone(),
                                 "a": au[..., pw["a0"]:pw["a1"]].clone(),
                                 "ov_f": int(pw["f1"] - w0["f0"])}
        print(f"[{TAG}] sand_tie retake of hop(s) {hops[a]['hop']}-{hops[b]['hop']}: "
              f"sequential (WT_RETAKE_SEQUENTIAL), holds head={a > 0} tail={b < len(pl['windows']) - 1}",
              flush=True)
        out = _wt_sample_seq(
            sub, sp["plan"], [h["cond"] for h in hops[a:b + 1]], model=model,
            sampler=sampler, sigmas=sigmas, seed=hops[a]["seed"],
            label=f"retake of hop(s) {hops[a]['hop']}-{hops[b]['hop']}",
            song=(song[..., sp["a0"]:sp["a1"]] if song is not None else None),
            seeds=[h.get("seed_x") for h in hops[a:b + 1]], holds=holds,
            anchor0=_anc.to(v.dtype) if _anc is not None else None,
            anchor_from=0 if a > 0 else 1, voice=voice, listen=listen)
        op = list(_latents.from_dict(out))
        v = v.clone()
        au = au.clone()
        v[:, :, sp["l0"]:sp["l1"]] = op[0].to(device=v.device, dtype=v.dtype)
        au[..., sp["a0"]:sp["a1"]] = op[1].to(device=au.device, dtype=au.dtype)
        res = dict(lat)
        res.pop("noise_mask", None)
        res["samples"] = _latents.rebuild(lat["samples"], [v, au] + parts[2:])
        return res
    _rc = [(h["cond"] if (j == 0 or _anc is None) else _wt_with_anchor(h["cond"], _anc))
           for j, h in enumerate(hops[:b + 1])][a:]
    out = _wt_sample(sub, sp["plan"], _rc, model=model,
                     sampler=sampler, sigmas=sigmas, seed=hops[a]["seed"],
                     label=f"retake of hop(s) {hops[a]['hop']}-{hops[b]['hop']}",
                     song=(song[..., sp["a0"]:sp["a1"]] if song is not None else None),
                     voice=voice)
    op = list(_latents.from_dict(out))
    v = v.clone()
    au = au.clone()
    v[:, :, sp["l0"]:sp["l1"]] = op[0].to(device=v.device, dtype=v.dtype)
    au[..., sp["a0"]:sp["a1"]] = op[1].to(device=au.device, dtype=au.dtype)
    res = dict(lat)
    res.pop("noise_mask", None)
    res["samples"] = _latents.rebuild(lat["samples"], [v, au] + parts[2:])
    return res


def _pin_attention(model, kinds=("text", "ref_img", "cond"), key="htc_pin_attention"):
    """Keep the given layout segments at full attention under H3SLAAttention: added to
    its `_h3sla_protected_ranges` each call. SLA alone keeps language and audio dense but
    leaves `cond` (keyframes: pins, held context) and references sparse, competing for
    the kept blocks -- the continuity signals. No-op without SLA (the key is absent)."""
    if not hasattr(model, "add_wrapper_with_key"):
        return model
    kinds = tuple(kinds)

    def _wrapper(executor, x, timestep, context, transformer_options={},
                 minimax_payload=None, **kwargs):
        layout = minimax_payload.get("layout") if minimax_payload else None
        if layout is not None and "_h3sla_protected_ranges" in transformer_options:
            prot = list(transformer_options.get("_h3sla_protected_ranges") or ())
            for seg in getattr(layout, "segments", ()) or ():
                if len(seg) == 3 and seg[2] in kinds:
                    span = (int(seg[0]), int(seg[1]))
                    if span not in prot:
                        prot.append(span)
            transformer_options["_h3sla_protected_ranges"] = tuple(prot)
        if minimax_payload is not None:
            kwargs["minimax_payload"] = minimax_payload
        if not isinstance(executor, type) and callable(executor):
            return executor(x, timestep, context,
                            transformer_options=transformer_options, **kwargs)
        return executor.original(x, timestep, context,
                                 transformer_options=transformer_options, **kwargs)

    out = model.clone()
    out.add_wrapper_with_key("diffusion_model", key, _wrapper)
    return out


def _wt_model_fp(model):
    """Short fingerprint of what is patched onto the model (attention overrides like SLA,
    wrappers, callbacks, weight patches), so toggling one renders the take fresh."""
    import hashlib  # noqa: PLC0415
    parts = []
    try:
        mo = getattr(model, "model_options", {}) or {}
        to = mo.get("transformer_options", {}) or {}
        parts.append(sorted(str(k) for k in mo.keys()))
        parts.append(sorted(f"{k}:{type(v).__name__}" for k, v in to.items()))
        for name in ("wrappers", "callbacks"):
            d = getattr(model, name, None) or {}
            parts.append(sorted(f"{a}/{b}" for a, sub in d.items()
                                for b in (sub.keys() if isinstance(sub, dict) else [sub])))
        parts.append(len(getattr(model, "patches", {}) or {}))
    except Exception as e:  # noqa: BLE001
        parts.append(f"err:{type(e).__name__}")
    return hashlib.sha256(repr(parts).encode("utf-8")).hexdigest()[:8]


def _wt_song(locked, audio_vae, lat, pos, pl, t):
    """The take's span of master_audio_file as its audio latent, or None (no song).
    The take starts at film frame `pos` and runs pl['frames'] frames; the song's clock is
    the film's (master_audio_start_s was cut at load)."""
    if locked is None:
        return None
    parts = list(_latents.from_dict(lat) or [])
    if len(parts) < 2:
        raise RuntimeError(f"{TAG}: sand_tie take {t + 1}: master_audio_file needs a joint "
                           "AV latent")
    t0 = float(pos) / FPS
    t1 = float(pos + int(pl["frames"])) / FPS
    _drv32 = locked.get("wav32_driver", locked["wav32"])
    z = _encode_locked_slice(audio_vae, _drv32, t0, t1, int(parts[1].shape[-1]))
    while z.dim() > parts[1].dim():
        z = z[0]
    while z.dim() < parts[1].dim():
        z = z.unsqueeze(0)
    print(f"[{TAG}] sand_tie take {t + 1}: audio locked [{t0:.2f}s-{t1:.2f}s] of "
          "master_audio_file" + (locked.get("driver_note") or ""), flush=True)
    return z.to(dtype=parts[1].dtype).cpu()


def _wav32(wav, sr):
    """An AUDIO waveform as [C, T] at the audio VAE's rate, on the CPU."""
    w = wav.detach().float().cpu()
    while w.dim() > 2:
        w = w[0]
    return _resample_wav(w, int(sr), _alock.VAE_SR)


def _wt_dialogue(dlg, hops, pl, pos, *, overlap_n, model, audio_vae, sampler, sigmas, label,
                 run=None, old=None):
    """dialogue_lock on a sand_tie take: the sound its lines are held to, on the take's clock.
    -> {"src32": [C, T], "lines": every line it carries, "new": the lines to freeze now,
    "bab": babble to freeze silent, "full": spans frozen whole} in seconds, or None.

    A file is cut to the take. Without one the take is drafted small, as a sand_tie take of
    its own, so its voices carry over the hops the way the picture does; Whisper checks every
    hop against its own words and only a hop that missed is drafted again, between its kept
    neighbours; words invented around a whole line are only cut out (12-23: a new draft invented
    others, 4 of 4). A hop that never passes stays generated. In `lines` modes each line is then moved to the time its
    beat asks for (`_dlg.relay`): the picture is drawn to this sound, so nothing is drawn yet.

    `run` = (a, b), a retake: only those hops are drafted, opening on the kept sound before
    them; the rest of `src32` and `lines` comes from `old` {"src32", "lines", "audio"}. The
    overlap with the hop after them is kept, so their lines must end before it; when they
    cannot, {"grow": True}: that hop has to be drawn again too."""
    import comfy.nested_tensor as nt  # noqa: PLC0415
    from comfy_extras.nodes_minimax_h3 import _empty_av_latent  # noqa: PLC0415
    sr32 = _alock.VAE_SR
    span = int(pl["frames"]) / float(FPS)
    if dlg["src"] is not None:
        t0 = float(pos) / FPS
        s0, s1 = _alock.sample_range(t0, t0 + span, sr32)
        lines = _dlg.hop_local(dlg["spans"], t0, t0 + span)
        full = dlg["mode"] == "full"
        return {"src32": _alock.fit_samples(dlg["src"]["wav32"], s1)[..., s0:s1], "lines": lines,
                "new": lines, "bab": [], "full": [(0.0, span)] if full else []}
    a, b = run if run is not None else (0, len(hops) - 1)
    wins = pl["windows"]
    ov_s = int(overlap_n) / float(FPS)
    r0 = wins[a]["f0"] / float(FPS) + (ov_s if a > 0 else 0.0)
    r1 = wins[b]["f1"] / float(FPS) - (ov_s if b < len(hops) - 1 else 0.0)
    base = old_lines = None
    if old is not None:
        base = _alock.fit_samples(old["src32"], int(round(span * sr32)))
        old_lines = _dlg.outside(old["lines"], [(r0, r1)])
    sel = hops[a:b + 1]
    if not any(h.get("say") for h in sel):
        return None if old is None else {"src32": base, "lines": old_lines, "new": [], "bab": [],
                                         "full": []}
    sub = _wt.plan([h["len"] for h in sel], overlap_n)
    lat, _fc = _empty_av_latent(int(dlg["size"][0]), int(dlg["size"][1]), int(sub["frames"]))
    holds = None
    if a > 0 and old is not None and old.get("audio") is not None:
        sv, sa = [t.clone() for t in list(lat["samples"].unbind())[:2]]
        oa = old["audio"][..., wins[a]["a0"]:wins[a - 1]["a1"]]
        k0 = min(int(oa.shape[-1]), int(sa.shape[-1]))
        sa[..., :k0] = oa[..., :k0].to(device=sa.device, dtype=sa.dtype)
        vm = torch.ones((1, 1) + tuple(sv.shape[2:]), dtype=torch.float32)
        am = torch.ones((1, 1) + tuple(sa.shape[2:]), dtype=torch.float32)
        am[..., :k0] = 0.0
        lat = {"samples": nt.NestedTensor((sv, sa)), "noise_mask": nt.NestedTensor((vm, am))}
        holds = {"v": sv, "a": sa, "hold_v": [], "hold_a": [(0, k0)]}
    draft = [dict(h, cond=h["dcond"]) for h in sel]
    print(f"[{TAG}] sand_tie {label}: dialogue draft at {dlg['size'][0]}x{dlg['size'][1]}, "
          f"hop(s) {sel[0]['hop']}-{sel[-1]['hop']}", flush=True)
    lat = _wt_sample_seq(lat, sub, [h["cond"] for h in draft], model=model, sampler=sampler,
                         sigmas=sigmas, seed=draft[0]["seed"], label=f"{label} dialogue draft",
                         seeds=[h.get("seed_x") for h in draft], holds=holds,
                         own=WT_DRAFT_OWN_FINISH)

    def _own(k):        # hop k's own stretch of the draft: past the overlap it was held on
        w = sub["windows"][k]
        return (w["f0"] / float(FPS) + (ov_s if (k > 0 or a > 0) else 0.0), w["f1"] / float(FPS))

    def _judge(wav, k, t):
        h = draft[k]
        s, e = _own(k)
        heard = _hear.transcribe_words(wav[..., int(round(s * sr32)):int(round(e * sr32))], sr32,
                                       h.get("lang"))
        if heard is None:        # nothing listens: no line is known, none is held
            return (True, 0.0, [], [], t)
        ln, bb = _dlg.match_words(heard[1], h["say"])
        ok, score, note = _ht.judge_sound(h["say"], heard[0])
        # A whole line with words invented around it is a good draft: they are cut out.
        ok = ok or _dlg.said_share(heard[1], h["say"]) >= _dlg.WHOLE_LINE
        # A line's words, per timed moment of the beat, where they were heard.
        spots[k, t] = [[(x + s, min(y + s, e)) for x, y in ps] for ps in
                       _dlg.cue_pieces(heard[1], h["say"], h["cues"])] if h.get("cues") else None
        print(f"[{TAG}] hop {h['hop']}: dialogue draft {t}: {note} -- heard "
              f"\"{heard[0][:120]}\"", flush=True)
        return (ok, score, [(x + s, min(y + s, e)) for x, y in ln],
                [(x + s, min(y + s, e)) for x, y in bb], t)

    def _again(k, seed):
        """Hop k's sound drafted once more. Only what comes before it is held: the draft's
        next hop would hold k's old last words into the new line. -> wave on the draft's clock."""
        if k == 0:
            one = _wt.plan([sel[0]["len"]], overlap_n)
            la, _n = _empty_av_latent(int(dlg["size"][0]), int(dlg["size"][1]), int(one["frames"]))
            hd = None
            if holds is not None:
                hv, ha = [x.clone() for x in list(la["samples"].unbind())[:2]]
                q = holds["hold_a"][0][1]
                ha[..., :q] = holds["a"][..., :q].to(device=ha.device, dtype=ha.dtype)
                mv = torch.ones((1, 1) + tuple(hv.shape[2:]), dtype=torch.float32)
                ma = torch.ones((1, 1) + tuple(ha.shape[2:]), dtype=torch.float32)
                ma[..., :q] = 0.0
                la = {"samples": nt.NestedTensor((hv, ha)), "noise_mask": nt.NestedTensor((mv, ma))}
                hd = {"v": hv, "a": ha, "hold_v": [], "hold_a": [(0, q)]}
            return _wave(_wt_sample_seq(la, one, [draft[0]["cond"]], model=model, sampler=sampler,
                                        sigmas=sigmas, seed=seed, label=f"{label} dialogue draft",
                                        seeds=[None], holds=hd))
        head = _wt.plan([h["len"] for h in sel[:k + 1]], overlap_n)
        lv, la = list(_latents.from_dict(lat))[:2]
        cut = {"samples": nt.NestedTensor((lv[:, :, :int(head["latents"])],
                                           la[..., :int(head["audio"])]))}
        hs = [dict(h) for h in draft[:k + 1]]
        hs[k]["seed"] = seed
        return _wave(_wt_retake(cut, head, k, k, hs, overlap_n=overlap_n, model=model,
                                sampler=sampler, sigmas=sigmas))

    def _wave(la):
        au = vae_decode_audio(audio_vae, la)
        return _wav32(au["waveform"], au["sample_rate"])

    wav, spots = _wave(lat), {}
    best = {k: _judge(wav, k, 1) for k in range(len(draft)) if draft[k].get("say")}
    for t in range(1, int(_ht.SOUND_TRIES)):
        for k in [k for k in best if not best[k][0]]:
            cwav = _again(k, (int(draft[k]["seed"]) + t * _ht.SOUND_RETRY_STRIDE) & 0x7FFFFFFF)
            got = _judge(cwav, k, t + 1)
            if (got[0], got[1]) > (best[k][0], best[k][1]):
                best[k] = got
                wav = _dlg.splice_cores(wav, _alock.fit_samples(cwav, int(wav.shape[-1])),
                                        [_own(k)], sr32)
    lines, bab, full = [], [], []
    off = wins[a]["f0"] / float(FPS)
    ahead = max([y - off for _x, y in old_lines or [] if y <= r0 + 0.05], default=None)
    for k, (ok, _score, ln, bb, tn) in sorted(best.items()):
        if not ok:
            print(f"[{TAG}] WARNING: hop {draft[k]['hop']}: no dialogue draft passed in "
                  f"{_ht.SOUND_TRIES}; the lock is off on this hop, its sound is generated",
                  flush=True)
            continue
        s, e = _own(k)
        # Before a kept hop the line ends ahead of the overlap that hop was drawn from.
        fit = min(e, r1 - off) if k == len(draft) - 1 else e
        put = None
        if dlg["mode"] != "full" and spots.get((k, tn)):
            w0 = sub["windows"][k]["f0"] / float(FPS)
            cues = [(x + w0, y + w0, q) for x, y, q in draft[k]["cues"]]
            put = _dlg.relay(_dlg.silence(wav, sr32, bb), sr32, (s, e), cues, spots[k, tn], bb,
                             before=ahead, end=fit,
                             lead=_dlg.JOIN_LEAD_S if (k > 0 or a > 0) else 0.0)
            if put is not None and put[3]:
                was = next(p[0][0] for p in spots[k, tn] if p)
                print(f"[{TAG}] hop {draft[k]['hop']}: line moved to the time its beat asks for, "
                      f"{was + off:.2f}s -> {put[1][0][0] + off:.2f}s", flush=True)
        if put is not None:
            wav, ln, bb = put[0], put[1], put[2]
        elif fit < e and any(y > fit + 0.05 for _x, y in ln):
            return {"grow": True}
        if dlg["mode"] != "full" and ln and draft[k].get("quiet"):
            w0 = sub["windows"][k]["f0"] / float(FPS)
            own = [(max(s, x + w0), min(e, y + w0)) for x, y in draft[k]["quiet"]
                   if min(e, y + w0) > max(s, x + w0)]
            keep = [(x - _dlg.PRE_S, y + _dlg.POST_S) for x, y in ln + ([] if ahead is None else [(ahead, ahead)])]
            bb = _dlg.join_spans(bb + [q for q in _dlg.outside(own, keep) if q[1] - q[0] >= _dlg.MIN_LEN_S])
        if ln:
            ahead = max(y for _x, y in ln)
        lines += ln
        bab += bb
        if dlg["mode"] == "full":
            full.append(_own(k))
    wav = _alock.fit_samples(_dlg.silence(wav, sr32, bab), int(round(sub["frames"] / float(FPS) * sr32)))

    def _on_take(spans):         # the draft's clock -> the take's, inside what is re-drawn
        return [(max(x + off, r0), min(y + off, r1)) for x, y in spans
                if min(y + off, r1) > max(x + off, r0)]
    lines, bab, full = _on_take(lines), _on_take(bab), _on_take(full)
    if base is None:
        return {"src32": wav, "lines": lines, "new": lines, "bab": bab, "full": full}
    base = base.clone()
    s0, s1 = int(round(r0 * sr32)), min(int(round(r1 * sr32)), int(base.shape[-1]))
    if int(wav.shape[0]) != int(base.shape[0]):
        wav = wav.mean(0, keepdim=True).expand(int(base.shape[0]), -1)
    seg = wav[..., int(round((r0 - off) * sr32)):]
    base[..., s0:s1] = _alock.fit_samples(seg, s1 - s0)
    return {"src32": base, "lines": sorted(old_lines + lines), "new": lines, "bab": bab, "full": full}


def _wt_voice(d, mode, audio_vae, lat, pl, label):
    """`_wt_dialogue`'s result as the sampler's `voice`: (audio latent, steps mask), or None."""
    if d is None or not (d["new"] or d["bab"] or d["full"]):
        return None
    au = list(_latents.from_dict(lat))[1]
    n = int(au.shape[-1])
    z = _encode_locked_slice(audio_vae, d["src32"], 0.0, int(pl["frames"]) / float(FPS), n)
    while z.dim() > au.dim():
        z = z[0]
    while z.dim() < au.dim():
        z = z.unsqueeze(0)
    m = _dlg.mask_steps(n, d["new"], "lines" if mode == "full" else mode, d["bab"])
    if d["full"]:
        m = torch.minimum(m, 1.0 - _dlg.open_steps(torch.zeros(n), d["full"]))
    print(f"[{TAG}] sand_tie {label}: dialogue lock " + _dlg.describe(d["new"], d["bab"], mode)
          + f" ({int((m < 1).sum())}/{n} audio steps frozen)", flush=True)
    return z.to(dtype=au.dtype).cpu(), m


def _wt_listener(hops, pl, audio_vae, overlap_n, label):
    """`listen` for _wt_sample_seq: hear the hop just drawn, write the next hop's prompt from
    it, encode that. None when no join of the take has speech, or nothing can listen."""
    if not any(h.get("enc") for h in hops[1:]):
        return None
    if not _hear.available():
        print(f"[{TAG}] sand_tie {label}: no Whisper model, so the words at a join are estimated "
              "(Downloads tab > audio)", flush=True)
        return None
    from time import perf_counter as _clk  # noqa: PLC0415
    texts = [h.get("asked") or h.get("text") for h in hops]
    drawn, ahead = {}, {}       # hop -> what each drawing of it said; words held but not named
    asked, again = {}, {}       # hop -> (prompt, ahead) of each drawing; how to write it again

    stray = {}

    def _hear_hop(k, lat):
        """(words, sound); words None = Whisper is there but did not work."""
        au = vae_decode_audio(audio_vae, lat)
        wav = _wav32(au["waveform"], au["sample_rate"])
        got = _hear.transcribe_words(wav, _alock.VAE_SR, _ht.hop_language(texts[k]))
        return (None if got is None else _dlg.end_words(got[1], wav, _alock.VAE_SR)), wav

    def _listen(k, lat):
        h = hops[k]
        if h.get("enc") is None:
            return None
        _t0 = _clk()
        got = (drawn.pop(k - 1)[-1] if drawn.get(k - 1) else _hear_hop(k - 1, lat)[0]) or []
        w = pl["windows"][k - 1]
        span = ((w["f1"] - w["f0"]) / float(FPS), int(overlap_n) / float(FPS), _dlg.align_words)
        again[k] = (texts[k - 1], texts[k], got, *span, h.get("held"))
        new = _take.follow_on(*again[k])
        if new is None:
            ahead[k] = (_take.heard_join(texts[k - 1], got, *span) or ([],))[0]
            again.pop(k)
            return None
        texts[k], inside, left = new
        ahead[k] = _take.unnamed(texts[k], inside)
        h["asked"] = texts[k]
        h["cond"] = h["enc"](texts[k])
        print(f"[{TAG}] hop {h['hop']}: heard \"...{' '.join(inside)}\" at the join"
              + (f"; still to say: \"{' '.join(left)}\"" if left else "")
              + f" (prompt rewritten, {_clk() - _t0:.1f} s)", flush=True)
        return h["cond"]

    def _check(k, lat):
        """How many words hop k got wrong, of those that break the scene (0 = keep it)."""
        if not _take.spoken(texts[k]):
            return 0
        got, wav = _hear_hop(k, lat)
        drawn.setdefault(k, []).append(got)
        asked.setdefault(k, []).append((texts[k], ahead.get(k)))
        if got is None:                          # nothing was heard, which is not "she said nothing"
            return 0
        bad = _take.wrong(texts[k], _dlg.loud_words(got, wav, _alock.VAE_SR), _dlg.align_words,
                          ahead.get(k) or (), last=k == len(hops) - 1)
        hard = _take.breaks(bad, texts[k], ahead.get(k) or ())
        stray[k] = bool(bad) and not hard
        if bad:
            n = len(drawn[k])
            print(f"[{TAG}] hop {hops[k]['hop']}: said \"{' / '.join(bad)}\", not in its lines"
                  + ("; drawing this hop once more" if hard and n <= int(WT_REDRAWS) else
                     "; too small to draw it again" if not hard else ""), flush=True)
        return sum(len(b.split()) for b in hard)

    def _retry(k):
        """The same mistake waits in the same prompt: name only the last held word."""
        new = _take.follow_on(*again[k], name=1) if k in again else None
        if new is None or new[0] == texts[k]:
            return None
        texts[k], ahead[k] = new[0], _take.unnamed(new[0], new[1])
        hops[k]["asked"] = texts[k]
        return hops[k]["enc"](texts[k])

    def _keep(k, i, bad):
        drawn[k] = [drawn[k][i]]
        texts[k], ahead[k] = asked[k][i]
        if hops[k].get("asked"):
            hops[k]["asked"] = texts[k]
        print(f"[{TAG}] hop {hops[k]['hop']}: drawing {i + 1} kept"
              + ("" if bad or stray.get(k) else ", it says its lines"), flush=True)

    _listen.check, _listen.keep, _listen.retry = _check, _keep, _retry
    return _listen


def _wt_encoder(clip, model, ref_vae, ref_audio_vae, width, height, length, ref_image_size,
                images, videos, video_audios, audios, rm_images, rm_videos, rm_audios):
    """prompt -> conditioning, with one hop's own references bound."""
    def _enc(text):
        c = _result(_core_call(
            MiniMaxH3ReferenceToVideo, "the prompt after a join",
            clip=clip, vae=ref_vae, audio_vae=ref_audio_vae, prompt=text, width=int(width),
            height=int(height), length=length, ref_image_size=ref_image_size, ref_images=images,
            ref_videos=videos, ref_video_audios=(video_audios or None), ref_audios=audios))[0]
        if rm_images or rm_videos or rm_audios:
            c = _refmod.splice_blocks(c, images, videos, rm_images, rm_videos,
                                      hop_audios=audios, audio_ids=rm_audios)
        c = _cond_cpu(c, keep_refs=True)
        _offload_text_encoder(clip, model)
        return c
    return _enc


def _cond_unpinned(cond):
    """`cond` without its pinned frames, for the upsampler and the 2nd pass: they re-draw
    the finished take, as a chained hop does from its conditioning before the pin."""
    return [[emb, {k: v for k, v in d.items() if k != "minimax_keyframes"}] for emb, d in cond]


def _windowed_render(win_hops, master_imgs, *, model, vae, audio_vae, sampler, scheduler,
                     steps, overlap_n, width, height, hop_store, salt, up_out=None,
                     locked=None, dlg=None, fix_info=None):
    """pin_mech=sand_tie: every take as ONE latent over its hops' windows. A stored take
    whose hop digests all match is reused; one where some changed re-draws only those hops
    between the kept ones. -> (master_wav, sample_rate, frames written, store keys)."""
    from comfy_extras.nodes_minimax_h3 import _empty_av_latent  # noqa: PLC0415
    if WT_PIN_ATTENTION:
        model = _pin_attention(model)
    if WT_TAKE_ANCHOR and float(WT_ANCHOR_LATE_PROG) > 0.0:
        model = _wt_late_anchor_wrapper(model, WT_ANCHOR_LATE_PROG)
    groups = []
    for h in win_hops:
        if h["restart"] or not groups:
            groups.append([])
        groups[-1].append(h)
    sigmas = _result(_core_call(
        BasicScheduler, "the sand_tie sigma schedule",
        model=model, scheduler=scheduler, steps=int(steps), denoise=1.0))[0]
    pos, wav_all, sr_out, keys = 0, None, None, []
    for t, hops in enumerate(groups):
        pl = _wt.plan([h["len"] for h in hops], overlap_n)
        digs = [h["dig"] for h in hops]
        _own = bool(WT_OWN_FINISH and WT_SEQUENTIAL and len(hops) > 1)   # one window: same run as ever
        variant = (("own" if _own else "finished" if WT_FINISHED_HANDOFF else "")
                   + ("+mc" if WT_MOTION_CONTEXT else "")
                   + ("+pin5" if (str(WT_PIN_MODE) == "tail5" and int(overlap_n) > 5) else "")
                   + ("+hold" if (WT_HOLD_OVERLAPS and WT_FINISHED_HANDOFF and not _own) else "")
                   + ("+anchor" + (f"+late{int(round(float(WT_ANCHOR_LATE_PROG) * 100))}"
                                   if float(WT_ANCHOR_LATE_PROG) > 0.0 else "")
                      if WT_TAKE_ANCHOR else "")
                   + _wt_tone_tag()
                   + "+m" + _wt_model_fp(model)
                   # the overlap sets the window plan (22 f keeps the keys it had); a
                   # song-locked take 2+ hears the song from where it starts on the film
                   + (f"+o{int(overlap_n)}" if int(overlap_n) != 22 else "")
                   + (f"+p{int(pos)}" if (locked is not None and pos) else ""))
        # The retake path draws differently with it on; not in `env`, so a take stored
        # either way can still be retaken.
        key = _wt.take_key(salt, digs, variant + ("+rseq" if WT_RETAKE_SEQUENTIAL else "")
                           + ("+vrow" if _refmod.REFMOD_VROW_CURVE else ""))
        # A retake keeps the stored take's other hops, so it is allowed only when everything
        # but the hop digests is the same: size, model, sampler, song (chain salt), tone lock,
        # patches, overlap, where it starts on the song, and every hop's length in order.
        env = _wt.take_key(salt, [int(h["len"]) for h in hops], variant)
        name = f"__wtake_{t + 1}"
        said = None              # dialogue_lock: this take's lines (_wt_dialogue)
        _say = (dict(overlap_n=overlap_n, model=model, audio_vae=audio_vae, sampler=sampler,
                     sigmas=sigmas, label=f"take {t + 1}") if dlg is not None else None)
        if hop_store is not None and getattr(hop_store, "has", lambda _k: False)(key):
            # a hit loads the whole take as float32 frames
            _ram_room(int(pl["frames"]) * int(height) * int(width) * 3 * 4,
                      f"loading take {t + 1} from the cache")
        hit = hop_store.get(key) if hop_store is not None else None
        redrawn = None           # frames a one-hop redraw replaced; None = the whole take
        old_key = None
        if hit is not None:
            imgs, wav, sr = hit[0], hit[1], int(hit[2])
            print(f"[{TAG}] sand_tie take {t + 1}: loaded from cache (key {key[:8]})", flush=True)
        else:
            lat = (hop_store.get_pending(key)
                   if hop_store is not None and hasattr(hop_store, "get_pending") else None)
            if lat is not None:
                print(f"[{TAG}] sand_tie take {t + 1}: sampled on an earlier run (its decode did "
                      "not finish); decoding it, no sampling", flush=True)
                if dlg is not None and dlg["src"] is not None:
                    said = _wt_dialogue(dlg, hops, pl, pos, **_say)
            else:
                old_key = hop_store.get_pointer(name) if hop_store is not None else None
                old = hop_store.get(old_key) if old_key else None
                old_meta = (hop_store.meta(old_key) or {}) if old_key else {}
                runs = None
                if old is not None and old[3] is not None:
                    runs = _wt.changed_runs(old_meta.get("digs"), digs)
                    if runs == [(0, len(digs) - 1)]:
                        # every hop changed (e.g. a new seed): nothing to keep, so a fresh take on
                        # the in-order path, not a one-pass retake (11-01: 00004 went there)
                        runs = None
                    if old_meta.get("env") != env:
                        runs = None   # other size/model/song/tone/overlap/lengths: keep nothing
                    _ov = list(_latents.from_dict(old[3]) or [])
                    if not _ov or int(_ov[0].shape[2]) != int(pl["latents"]):
                        runs = None
                    if runs and old_meta.get("dlg_lines"):
                        # an old line spoken into the kept overlap would finish after the new one
                        runs = _wt.grow_runs(runs, old_meta["dlg_lines"], pl, overlap_n, FPS)
                    if runs == [(0, len(digs) - 1)]:
                        runs = None
                if runs:
                    lat = old[3]
                    # what the kept hops were really asked to say, for the hop after them
                    for _j, _tx in enumerate(old_meta.get("asked") or []):
                        if _j < len(hops) and _tx and not any(a <= _j <= b for a, b in runs):
                            hops[_j]["asked"] = _tx
                    print(f"[{TAG}] sand_tie take {t + 1}: re-drawing hop(s) "
                          + ", ".join(f"{hops[a]['hop']}-{hops[b]['hop']}" if a != b else str(hops[a]["hop"])
                                      for a, b in runs)
                          + "; the rest is kept", flush=True)
                    if dlg is not None:
                        said = {"src32": _wav32(old[1], old[2]),
                                "lines": [tuple(x) for x in old_meta.get("dlg_lines") or []]}
                    _todo = list(runs)
                    while _todo:
                        a, b = _todo.pop(0)
                        if dlg is not None:
                            _got = _wt_dialogue(
                                dlg, hops, pl, pos, run=(a, b), **_say,
                                old=dict(said, audio=list(_latents.from_dict(lat))[1]))
                            if _got is not None and _got.get("grow"):
                                b += 1
                                print(f"[{TAG}] sand_tie take {t + 1}: hop {hops[b - 1]['hop']}'s new line "
                                      f"runs into the next hop, so hop {hops[b]['hop']} is drawn again too",
                                      flush=True)
                                while _todo and _todo[0][0] <= b + 1:
                                    b = max(b, _todo.pop(0)[1])
                                if (a, b) == (0, len(hops) - 1):
                                    runs = None          # nothing is kept: the in-order path
                                    break
                                _todo.insert(0, (a, b))
                                continue
                            said = _got
                        redrawn = (redrawn or []) + [(pl["windows"][a]["f0"], pl["windows"][b]["f1"])]
                        lat = _wt_retake(lat, pl, a, b, hops, overlap_n=overlap_n, model=model,
                                         sampler=sampler, sigmas=sigmas,
                                         song=_wt_song(locked, audio_vae, lat, pos, pl, t), audio_vae=audio_vae,
                                         **({"voice": _wt_voice(said, dlg["mode"], audio_vae, lat, pl,
                                                                f"take {t + 1}")}
                                            if dlg is not None else {}))
                if not runs:
                    redrawn = None
                    lat0, _fc = _empty_av_latent(int(width), int(height), int(pl["frames"]))
                    if int(_fc) != int(pl["frames"]):
                        raise ValueError(f"{TAG}: sand_tie take {t + 1}: {pl['frames']} frames is "
                                         f"off the H3 grid ({_fc})")
                    if dlg is not None:
                        said = _wt_dialogue(dlg, hops, pl, pos, **_say)
                    lat = (_wt_sample_seq if WT_SEQUENTIAL else _wt_sample)(
                        lat0, pl, [h["cond"] for h in hops], model=model, sampler=sampler,
                        sigmas=sigmas, seed=hops[0]["seed"], label=f"take {t + 1}",
                        song=_wt_song(locked, audio_vae, lat0, pos, pl, t),
                        **({"voice": _wt_voice(said, dlg["mode"], audio_vae, lat0, pl,
                                               f"take {t + 1}")} if said is not None else {}),
                        **({"seeds": [h.get("seed_x") for h in hops]} if WT_SEQUENTIAL else {}),
                        **({"listen": _wt_listener(hops, pl, audio_vae, overlap_n, f"take {t + 1}")}
                           if WT_SEQUENTIAL and any(h.get("enc") for h in hops) else {}))
            if hop_store is not None and hasattr(hop_store, "put_pending"):
                hop_store.put_pending(key, lat)   # an out-of-memory decode must not cost the sampling
            # Into a disk-backed buffer, not RAM: a 2-minute take is ~21 GB of float32 frames.
            imgs = _decode_take_streamed(vae, lat, f"take {t + 1}")
            if imgs is not None:
                _waud = vae_decode_audio(audio_vae, lat)
            else:
                # the whole take decodes at once: float32 frames + the decoder's working set
                _ram_room(int(pl["frames"]) * int(height) * int(width) * 3 * 4 * 3 // 2,
                          f"decoding take {t + 1}")
                _wimgs, _waud = _decode_av(vae, audio_vae, lat)
                imgs = _wimgs.contiguous().cpu()
                del _wimgs
            wav, sr = _waud["waveform"], int(_waud["sample_rate"])
            del _waud
            if said is not None and said["lines"]:
                wav = _batch_wav(_dlg.splice_cores(
                    wav.contiguous().cpu(), _resample_wav(said["src32"], _alock.VAE_SR, sr),
                    said["lines"], sr))
                print(f"[{TAG}] sand_tie take {t + 1}: {len(said['lines'])} line(s) delivered "
                      "from the source, sample for sample", flush=True)
            if hop_store is not None:
                hop_store.put(key, imgs, wav, sr, meta={"digs": digs, "windowed_take": t + 1,
                                                        "mfp": _wt_model_fp(model), "env": env,
                                                **({"asked": [h.get("asked") for h in hops]}
                                                   if any(h.get("asked") for h in hops) else {}),
                                                        **({"dlg_lines": [list(x) for x in said["lines"]]}
                                                           if said is not None else {})},
                              latent=lat)
                hop_store.set_pointer(name, key)
                if hasattr(hop_store, "drop_pending"):
                    hop_store.drop_pending(key)
                if old_key and old_key != key and hasattr(hop_store, "root"):
                    _mv, _lf = _hop_fix.carry(hop_store, old_key, key,
                                              redrawn if redrawn else [(0, int(pl["frames"]))])
                    for _h in _lf:
                        print(f"[{TAG}] sand_tie take {t + 1}: the kept fix at {_h['a'] / FPS:.2f}-"
                              f"{_h['b'] / FPS:.2f} s was in a part drawn again; it is not in this film",
                              flush=True)
        fixed_lat = []
        if hop_store is not None and hasattr(hop_store, "root"):
            # The Timeline's "Fix a part". The stored take stays as rendered and its key too.
            if fix_info is not None:
                _said_t = ([h.get("asked") for h in hops] if hit is None
                           else (hop_store.meta(key) or {}).get("asked") or [])
                try:
                    _hop_fix.save_take_source(hop_store, key, [
                        {"prompt": (_said_t[_j] if _j < len(_said_t) else None) or h["src"][0],
                         "pictures": h["src"][1], "f0": w["f0"], "f1": w["f1"]}
                        for _j, (h, w) in enumerate(zip(hops, pl["windows"]))], fix_info)
                except Exception as _e:  # noqa: BLE001 -- the film does not depend on it
                    print(f"[{TAG}] sand_tie take {t + 1}: cannot be fixed later ({_e!r})", flush=True)
            imgs, wav, _fix_notes, fixed_lat = _hop_fix.apply(hop_store, key, imgs, wav, own=True)
            for _fn in _fix_notes:
                print(f"[{TAG}] sand_tie take {t + 1}: {_fn}", flush=True)
        for h in hops:
            h["status"] = "cached" if hit is not None else "rendered"
        if up_out is not None:
            # the take latent as the upsampler's per-window entries (stitch() rebuilds it)
            _tl = hit[3] if (hit is not None and len(hit) > 3) else (None if hit is not None else lat)
            if _tl is None:
                print(f"[{TAG}] sand_tie take {t + 1}: cached without its latent (older build); "
                      "it is not upsampled", flush=True)
            else:
                _tv, _ta = list(_latents.from_dict(_hop_fix.splice(_tl, fixed_lat)))[:2]
                up_out.extend(_wt.upsample_entries(
                    pl, _tv.detach().cpu(), _ta.detach().cpu(),
                    [_cond_unpinned(h["cond"]) for h in hops],
                    [h["hop"] for h in hops], overlap_n))
        keys.append(key)
        nf = min(int(imgs.shape[0]), int(master_imgs.shape[0]) - pos)
        if WT_TONE_LOCK and WT_TONE_CHROMA and nf > 8:
            _, _cnote = _tone.chroma_stabilize_take(
                imgs[:nf], ref_frames=min(int(hops[0]["len"]) if hops else 192, nf),
                in_place=True)
            if _cnote:
                print(f"[{TAG}] sand_tie take {t + 1}: {_cnote}", flush=True)
        try:
            for _c0 in range(0, nf, 64):      # in slices: imgs may be a disk-backed view
                _c1 = min(nf, _c0 + 64)
                master_imgs[pos + _c0:pos + _c1] = imgs[_c0:_c1]
        except BaseException:
            _mm = getattr(imgs, "_htc_mmap", None)
            del imgs
            if _mm is not None:
                _release_mmap(_mm)
            raise
        pos += nf
        w = _batch_wav(wav)
        need = int(round(nf / float(FPS) * sr))
        if int(w.shape[-1]) < need:
            w = torch.nn.functional.pad(w, (0, need - int(w.shape[-1])))
        w = w[..., :need]
        if wav_all is None:
            wav_all, sr_out = w, sr
        else:
            if sr != sr_out:
                w = _resample_wav(w, sr, sr_out)
            m = min(int(sr_out * 0.005), int(wav_all.shape[-1]), int(w.shape[-1]))
            if m >= 1:
                tt = torch.linspace(0, 1, m, dtype=w.dtype, device=w.device)
                wav_all = torch.cat([wav_all[..., :-m], wav_all[..., -m:] * torch.cos(tt * math.pi / 2),
                                     w[..., :m] * torch.sin(tt * math.pi / 2), w[..., m:]], dim=-1)
            else:
                wav_all = torch.cat([wav_all, w], dim=-1)
        _mm = getattr(imgs, "_htc_mmap", None)
        del imgs, wav
        if _mm is not None:
            _release_mmap(_mm)
            del _mm
    return wav_all, sr_out, pos, keys


def _split_k(refine_steps, hop_steps):
    """K for this hop: refine_steps (0 = SPLIT_DEFAULT_K), at least one step
    left for stage 1 and at least one finished finely."""
    k = int(refine_steps) or SPLIT_DEFAULT_K
    return max(1, min(k, int(hop_steps) - 1))


def _split_sigmas(hop_sigmas, sigma_cache, hop_steps, k):
    """(stage-1 sigmas, stage-2 sigmas), sharing the hand-off sigma."""
    key = ("split", int(hop_steps), int(k))
    if key not in sigma_cache:
        n = int(hop_sigmas.shape[-1]) - 1
        hi = hop_sigmas[:n - k + 1].clone()
        lo = _result(_core_call(
            ExtendIntermediateSigmas, "the split finish",
            sigmas=hop_sigmas[n - k:].clone(), steps=SPLIT_EXTEND,
            start_at_sigma=1.0, end_at_sigma=0.0, spacing="linear"))[0]
        sigma_cache[key] = (hi, lo)
    return sigma_cache[key]


def _split_sampled(latent, *, noise, guider, finish_guider, sampler,
                   finish_sampler, hop_sigmas, sigma_cache, hop_steps, k,
                   hop_no, label):
    """One hop, finished on the split. -> the sampler output dict.

    Stage 1's SamplerCustomAdvanced output is inverse-noise-scaled at the
    hand-off sigma; stage 2's DisableNoise multiplies it back by (1 - sigma) on
    the way in, so the pair cancels to the very latent stage 1 stopped at. A
    noise_mask on the latent (the audio lock) rides out of stage 1 on the
    copied dict and holds the take through stage 2 as it did through stage 1.
    """
    hi, lo = _split_sigmas(hop_sigmas, sigma_cache, hop_steps, k)
    print(f"[{TAG}] hop {hop_no}: split refine {int(hi.shape[-1]) - 1} + "
          f"{int(lo.shape[-1]) - 1} steps ({k} finished in {SPLIT_EXTEND}), "
          f"{label}, hand-off sigma {float(lo[0]):.4f}", flush=True)
    mid = _result(_core_call(
        SamplerCustomAdvanced, "the split stage-1 sampler",
        noise=noise, guider=guider, sampler=sampler,
        sigmas=hi, latent_image=latent))[0]
    return _result(_core_call(
        SamplerCustomAdvanced, "the split stage-2 sampler",
        noise=_result(_core_call(DisableNoise, "the split stage-2 noise"))[0],
        guider=finish_guider, sampler=finish_sampler, sigmas=lo,
        latent_image=mid))[0]


def _refine_blend_latent(raw, refined, keys, interp="linear", hop_no=0,
                         detail_sigma=0.0, hi_ref_box=None, is_start=False,
                         freeze_audio=False, head_steps=0):
    """Blend the refined video back onto the raw sample over the pinned head.

    Uses `refine_blend.blend_video_detail`: `x0 + w(t) * (D - G_sigma(D))` so
    `raw` (`x0`) keeps its low-frequency layout, background, and colour while
    taking only `refined` (`x_r`)'s high-frequency spatial detail, RMS-capped
    against Hop 1's clean high-band RMS (`hi_ref_box[0]`). When `detail_sigma > 0`
    and `head_steps > 0` under the default `auto` ramp, the `0 -> 1` crossover
    runs inside the discarded overlap head (`0..overlap`) so `w = 1.0` on every
    delivered frame (`step >= head_steps`), avoiding a `w=1 -> w=0` step at the
    join. When `freeze_audio` is True, restores `raw`'s untouched audio stream
    (`r_parts[1:]`) bit-for-bit so `SamplerCustomAdvanced`'s `12.0 vs 3.0` shift
    scaling can never alter the soundtrack. Setting `detail_sigma=0` (`| detail=0`)
    restores the plain crossfade lerp.
    """
    detail_sigma = float(detail_sigma or 0.0)
    r_parts = _latents.from_dict(raw)
    f_parts = _latents.from_dict(refined)
    if not keys and detail_sigma <= 0.0:
        if freeze_audio and r_parts and f_parts and len(r_parts) == len(f_parts) and len(r_parts) > 1:
            out = dict(refined)
            out["samples"] = _latents.rebuild(refined["samples"], [f_parts[0]] + list(r_parts[1:]))
            return out
        return refined
    if not r_parts or not f_parts or len(r_parts) != len(f_parts):
        print(f"[{TAG}] hop {hop_no}: refine_blend skipped (the refine did not "
              "return a matching latent); the refine ships whole", flush=True)
        return refined
    v_raw = _stream_5d(r_parts[0])
    v_ref = _stream_5d(f_parts[0])
    if hi_ref_box is not None and detail_sigma > 0.0 and (is_start or hi_ref_box[0] is None):
        hi_ref_box[0] = _rblend.high_rms_stats(v_raw, sigma=detail_sigma)
    eff_keys = keys
    if (detail_sigma > 0.0 and int(head_steps) > 0 and keys
            and len(keys) == 3 and keys[0][1] == 0.0
            and keys[1][1] == 0.0 and keys[2][1] == 1.0
            and keys[1][0] > 0.0):
        # Detail blend already preserves raw's low-frequency layout everywhere;
        # ramping inside the discarded overlap head (`0:0, overlap:1`) means
        # the first delivered frame (`step == head_steps`) is already at w=1.0,
        # matching the previous hop's tail (w=1.0) with no seam dent.
        eff_keys = [(0.0, 0.0), (float(keys[1][0]), 1.0)]
    weights = _rblend.step_weights(int(v_ref.shape[2]), eff_keys, interp)
    mixed = _rblend.blend_video_detail(
        v_raw, v_ref, weights, sigma=detail_sigma,
        cap_high=True, tone_pull=0.0,
        high_rms_ref=(hi_ref_box[0] if hi_ref_box is not None else None),
    )
    f_parts[0] = mixed.reshape(f_parts[0].shape)
    if freeze_audio and len(r_parts) > 1:
        f_parts = [f_parts[0]] + list(r_parts[1:])
    out = dict(refined)
    out["samples"] = _latents.rebuild(refined["samples"], f_parts)
    print(f"[{TAG}] hop {hop_no}: refine blend "
          + _rblend.describe(weights, eff_keys, interp, detail_sigma=detail_sigma),
          flush=True)
    return out


def _pin_inpaint_head(latent, pin_latent, overlap_n):
    """Fill the target video head with `pin_latent`'s tail and freeze it via `noise_mask`.

    Under `Motion-Context`, leaving `latent[:, :, :v_steps]` as zeros with no
    `noise_mask` causes the DiT to re-denoise `steps 0..v_steps-1` from sigma=1.0
    alongside duplicate-RoPE `cond` rows, inflating the head's std by +10..13%
    and shifting its mean up by +4..6 / 255. Filling `steps 0..v_steps-1` with
    the committed tail and holding `steps 0..v_steps-2` at `vmask=0.0` (leaving
    the final overlap step `v_steps-1` at `1.0` as a 4-frame buffer inside the
    discarded head) makes the target head agree with `cond` and generates the
    delivered body (`steps v_steps:`) against the true predecessor tail.
    """
    import comfy.nested_tensor as nt  # noqa: PLC0415
    if latent is None or pin_latent is None:
        return latent, 0, None
    t_parts = _latents.from_dict(latent)
    p_parts = _latents.from_dict(pin_latent)
    if not t_parts or not p_parts or len(t_parts) < 2 or len(p_parts) < 1:
        return latent, 0, None
    v_steps = int(_rblend.whole_steps_for_frames(overlap_n) or 0)
    if v_steps <= 1:
        return latent, 0, None
    t_vid = _stream_5d(t_parts[0])
    p_vid = _stream_5d(p_parts[0])
    t_aud = _stream_audio(t_parts[1])
    t_total = int(t_vid.shape[2])
    p_total = int(p_vid.shape[2])
    if (t_total <= v_steps + 1 or p_total < v_steps
            or (p_total - v_steps) % 5 != 0
            or tuple(t_vid.shape[1:2]) + tuple(t_vid.shape[3:])
            != tuple(p_vid.shape[1:2]) + tuple(p_vid.shape[3:])):
        return latent, 0, None
    src_tail = p_vid[:, :, -v_steps:].to(device=t_vid.device, dtype=t_vid.dtype)
    new_vid = t_vid.clone()
    new_vid[:, :, :v_steps] = src_tail
    t_parts = list(t_parts)
    t_parts[0] = new_vid.reshape(t_parts[0].shape)

    v_hold = max(1, v_steps - 1)
    vmask = torch.ones((1, 1) + tuple(int(d) for d in t_vid.shape[2:]),
                       device=t_vid.device, dtype=torch.float32)
    vmask[:, :, :v_hold] = 0.0
    amask = torch.ones((1, 1) + tuple(int(d) for d in t_aud.shape[2:]),
                       device=t_aud.device, dtype=torch.float32)
    prev_mask = latent.get("noise_mask")
    if prev_mask is not None:
        try:
            pv, pa = list(prev_mask.unbind())[:2]
            vmask = vmask * pv.to(device=vmask.device, dtype=vmask.dtype)
            amask = amask * pa.to(device=amask.device, dtype=amask.dtype)
        except Exception:
            return latent, 0, None
    out = dict(latent)
    out["samples"] = _latents.rebuild(latent["samples"], t_parts)
    out["noise_mask"] = nt.NestedTensor((vmask, amask))
    return out, v_hold, prev_mask


# The mean/std lock of _calibrate_overlap_latent on motion_context joins, OFF
# (11-08). It matched the new hop's levels to the previous hop's latent from
# about 1-1.5 s BEFORE the join (prev[-12:-7]), not at it, at full weight for
# the first ~1 s: when the previous hop darkened in its last second (it ended
# on a close), the new hop was pushed back up to the earlier level, a visible
# brightening right after the join (measured: luma 82 -> 98
# within 6 frames of the seam). Plain Motion-Context had no such lock. The
# exact causal prefix copy is kept; hand_tie's previs keeps its lock.
OVERLAP_STATS_LOCK = False

# A `motion_context` continuation with spoken lines and no song pins the previous
# hop's picture but not its sound. With the sound carried, the last voice of hop N
# opened hop N+1 and the first lines took its timbre (Sulphur EP03 v6, 12-01).
# Not yet A/B'd on a render: False restores the carried sound.
DIALOGUE_CONT_NO_AUDIO_CARRY = True

# Multi-speaker voice references (CP-08, voice_sep.py). All off until their 8-step A/B:
# REF_AUDIO_ROPE_GAP > 0 puts that many RoPE time units between <Audio N> blocks (core packs
# them back to back, one continuous "recording"); VOICE_FRAME_ALIGN frames each timbre clip
# at 32 kHz in whole 800-sample latent frames; VOICE_TRIM_S > 0 keeps that many seconds of
# speech with long pauses closed; AUTO_TIMBRE_WORDS names a clip's pitch (deep/low/...) in
# the voice map when the hop's text names none.
REF_AUDIO_ROPE_GAP = 0.0
VOICE_FRAME_ALIGN = False
VOICE_TRIM_S = 0.0
AUTO_TIMBRE_WORDS = False

# Qwen3-VL vision tower output reused across hops for the same picture bytes (CP-09,
# vit_cache.py). Exact; off until its 8-step speed/parity benchmark.
VIT_CACHE = False

# motion_context Tier B continuity (CP-11, mc_tier_b.py). All off until their 8-step
# 4+ hop A/B (texture_probe + tone.drift_report):
# MC_KEYSTONE_PROG > 0: each scene's first-hop opening latent is shown to its later
#   motion_context hops as a reference, held out until that denoising progress (late lock).
# MC_FREQ_FORCING: early steps see the Motion-Context keyframes with their high band at
#   MC_FF_W_HI, until progress MC_FF_UNTIL.
# MC_TRFLOW_SIGMA > 0: the next hop continues from this hop's x0 at that sigma, not from
#   the finished latent (the hop's own pixels still finish to sigma 0).
MC_KEYSTONE_PROG = 0.0
MC_FREQ_FORCING = False
MC_FF_W_HI = 0.35
MC_FF_UNTIL = 0.5
MC_TRFLOW_SIGMA = 0.0
# "anchor+carry" is not among tone_compensate's options, so no graph could reach the latent
# carry pull. True runs it under tone_compensate=anchor (CP-07 A/B 5, lever only).
TONE_ANCHOR_CARRY = False

# hand_tie v2 (CP-12, ht_v2.py). False = the hand_tie engine exactly as it was. True:
# the -22 end guide is released at HT_V2_TAIL_PROG (no deadline lunge / tail flare), and
# one tone authority (tone.seam_ramp at each cut) replaces seam_feather x2, tail_feather
# and deflicker. Unproven until its 8-step 4+ hop A/B.
HT_V2 = False
HT_V2_TAIL_PROG = 0.45

# SWAP audio (CP-14). An `audio:` line in swap_script's header picks the mode:
#   keep_clip_audio   - the clip's sound held through sampling and the ORIGINAL waveform
#                       spliced onto the output (no audio VAE round trip)
#   generate_audio    - the sound is generated (dubbing, (SOUND), <d> lines, voice_1)
#   master_audio_lock - master_audio_file held and spliced, as keep does with the clip
# No line: keep_clip_audio for a clip with sound. A silent clip keeps its held silence
# unless SWAP_AUDIO_AUTO_GENERATE (off until its 6-step A/B) makes it generate_audio.
SWAP_AUDIO_MODES = ("keep_clip_audio", "generate_audio", "master_audio_lock")
SWAP_AUDIO_AUTO_GENERATE = False


def _swap_audio_mode(swap_text, has_clip_audio, has_master):
    """The SWAP audio mode: the header's `audio:` line if it names one that can run,
    else the default for this clip."""
    want = None
    for line in str(swap_text or "").splitlines()[:6]:
        st = line.strip()
        if st.lower().startswith("subject_definitions:"):
            break
        m = re.match(r"^audio\s*:\s*([a-z_]+)\s*$", st, flags=re.I)
        if m and m.group(1).lower() in SWAP_AUDIO_MODES:
            want = m.group(1).lower()
            break
    if want == "master_audio_lock" and not has_master:
        print(f"[{TAG}] swap: audio: master_audio_lock but no master_audio_file; "
              "default instead", flush=True)
        want = None
    if want == "keep_clip_audio" and not has_clip_audio:
        print(f"[{TAG}] swap: audio: keep_clip_audio but the clip has no sound; "
              "generating instead", flush=True)
        want = "generate_audio"
    if want is None:
        want = ("keep_clip_audio" if has_clip_audio
                else "generate_audio" if SWAP_AUDIO_AUTO_GENERATE else "keep_clip_audio")
    return want


# SWAP background (CP-15). A `bg:` line in swap_script's header:
#   bg: keep           - the clip as it is (also: no line)
#   bg: free           - the people cut out of every source frame (rembg, or SAM from
#                        models/sams/ when SWAP_BG_BACKEND = "auto_sam"); the backdrop
#                        becomes a pull-push fill of their own edge colours, so the
#                        scene is drawn from the prompt
#   bg: picture @tag   - the people composited onto that plate (cover-cropped)
# Masks are made at SWAP_BG_MASK_SIDE and smoothed over 3 frames against flicker.
# The SWAP tab writes the line from its Background picker (clip / free / picture);
# SWAP_BG_MASK (off until its 6-step SWAP A/B) is what makes the node act on it --
# off, the line is stripped from the prompt and the clip renders as before.
SWAP_BG_MASK = False
SWAP_BG_BACKEND = "auto_rembg"
SWAP_BG_MASK_SIDE = 512


def _swap_bg_mode(swap_text):
    """`(mode, tag)` from the header's `bg:` line: ("keep", None) without one."""
    for line in str(swap_text or "").splitlines()[:8]:
        st = line.strip()
        if st.lower().startswith("subject_definitions:"):
            break
        m = re.match(r"^bg\s*:\s*(keep|free|picture)(?:\s+@?([A-Za-z0-9_]+))?\s*$", st, flags=re.I)
        if m:
            mode = m.group(1).lower()
            if mode == "picture" and not m.group(2):
                print(f"[{TAG}] swap: bg: picture names no @plate; background kept", flush=True)
                return "keep", None
            return mode, (m.group(2) if mode == "picture" else None)
    return "keep", None


def _swap_bg_masks(frames, backend=None, side=None):
    """`[T,H,W]` people masks for source frames `[T,H,W,3]`: cut out at `side`
    (long edge), scaled back, and averaged over each frame's neighbours."""
    import torch.nn.functional as _F  # noqa: PLC0415
    side = int(side or SWAP_BG_MASK_SIDE)
    t, h, w = int(frames.shape[0]), int(frames.shape[1]), int(frames.shape[2])
    s = min(1.0, side / float(max(h, w)))
    small = frames[..., :3]
    if s < 1.0:
        small = _F.interpolate(small.movedim(-1, 1).float(), size=(max(16, round(h * s)), max(16, round(w * s))),
                               mode="area").movedim(1, -1)
    m = _refmod.cutout_masks(small, backend=backend or SWAP_BG_BACKEND).float()
    if tuple(m.shape[1:]) != (h, w):
        m = _F.interpolate(m.unsqueeze(1), size=(h, w), mode="bilinear",
                           align_corners=False).squeeze(1)
    if t >= 3:
        m = _F.avg_pool1d(m.permute(1, 2, 0).reshape(-1, 1, t), 3, 1, 1,
                          count_include_pad=False).reshape(h, w, t).permute(2, 0, 1)
    return m.clamp(0.0, 1.0)


def _swap_bg_apply(frames, masks, mode, plate=None):
    """Source frames with the backdrop replaced (`free`: pull-push fill of the
    people's own edge colours; `picture`: `plate` [1,H,W,3] cover-cropped)."""
    if mode == "free":
        return _refmod.isolate_subject(frames[..., :3], masks, 0.0, mode="pull_push")
    if mode == "picture" and plate is not None:
        h, w = int(frames.shape[1]), int(frames.shape[2])
        bg = _remake_cover(plate[:1, ..., :3].float(), w, h).to(frames.device)
        m = masks.unsqueeze(-1).to(frames.device)
        return (m * frames[..., :3].float() + (1.0 - m) * bg).to(frames.dtype)
    return frames


# Chunked SWAP (CP-15). A SWAP clip longer than one window renders as overlapping
# windows of SWAP_CHUNK_FRAMES (or the hop length, if shorter) on the clip's own
# 24 fps clock, SWAP_CHUNK_OVERLAP frames shared, then stitched: overlap tone-matched
# (SWAP_CHUNK_TONE) and cross-faded, picture and sound. A STAR: every window comes
# from the source clip, the plates and its own painted pins, never from another
# window's render. SWAP_CHUNK_TAIL5 (research, off) pins the previous window's
# rendered overlap head into the next one instead (a chain: texture-ratchet risk).
# Off until its 6-step SWAP A/B on a >12 s clip.
SWAP_CHUNKED = False
SWAP_AUTO_SPLIT = True
SWAP_SPLIT_MAX_FRAMES = 192
SWAP_CHUNK_FRAMES = 294
SWAP_CHUNK_OVERLAP = 22
SWAP_CHUNK_TONE = True
SWAP_CHUNK_TAIL5 = False
SWAP_VIDEO_SCALE = 1.0
_SWAP_TAIL = contextvars.ContextVar("htc_swap_tail", default=None)


def _swap_split_mode(swap_text):
    """`auto` | `off` | `cuts` | `fixed` from header `split:` line."""
    for line in str(swap_text or "").splitlines()[:8]:
        st = line.strip()
        if st.lower().startswith("subject_definitions:"):
            break
        m = re.match(r"^split\s*:\s*(auto|off|cuts|fixed)\s*$", st, flags=re.I)
        if m:
            return m.group(1).lower()
    return "auto"


def _swap_video_scale(swap_text):
    """Optional `<Video 1>` spatial scale from header `vscale:` line or `SWAP_VIDEO_SCALE`."""
    for line in str(swap_text or "").splitlines()[:8]:
        st = line.strip()
        if st.lower().startswith("subject_definitions:"):
            break
        m = re.match(r"^vscale\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*$", st, flags=re.I)
        if m:
            return max(0.25, min(1.0, float(m.group(1))))
    return float(SWAP_VIDEO_SCALE or 1.0)


def _swap_chunk_plan(kwargs):
    """`("cut_aware", wins, max_win, cuts)` or `(wins, win)` when split, else None."""
    from . import swap_chunk as _sc  # noqa: PLC0415
    swap_script = str(kwargs.get("swap_script") or "").strip()
    if not swap_script:
        return None
    split_mode = _swap_split_mode(swap_script)
    if split_mode == "off":
        return None
    vf = str(kwargs.get("reference_video_file") or "").strip()
    if not vf:
        return None
    t0 = float(kwargs.get("reference_video_start_s") or 0.0)
    t1 = float(kwargs.get("reference_video_end_s") or 0.0)
    n_src = _media.probe_frames(vf, start=t0, end=t1)
    if not n_src:
        return None

    if split_mode == "auto" and SWAP_AUTO_SPLIT and not SWAP_CHUNKED:
        win = int(SWAP_SPLIT_MAX_FRAMES)
        wins = _sc.windows(int(n_src), win, int(SWAP_CHUNK_OVERLAP)) if int(n_src) > win else []
        if len(wins) >= 2:
            return (wins, win)
        return None

    if split_mode == "cuts" and not SWAP_CHUNKED:
        cuts = []
        try:
            from . import swap_pick as _sp  # noqa: PLC0415
            cuts = _sp.detect_cuts(vf, start_s=t0, end_s=t1, n_frames=n_src)
        except Exception:  # noqa: BLE001
            cuts = []
        max_win = int(SWAP_SPLIT_MAX_FRAMES)
        wins = _sc.cut_aware_windows(int(n_src), cuts, max_win=max_win, ov=int(SWAP_CHUNK_OVERLAP))
        if len(wins) >= 2:
            return ("cut_aware", wins, max_win, cuts)
        return None

    if not SWAP_CHUNKED and split_mode != "fixed":
        return None
    hop = _duration_frames(kwargs.get("duration", "10 s"))
    cap = int(SWAP_CHUNK_FRAMES)
    table = sorted(v for v in DURATION_FRAMES.values() if v <= cap) or [hop]
    win = min(hop, table[-1])
    wins = _sc.windows(int(n_src), win, int(SWAP_CHUNK_OVERLAP)) if int(n_src) > win else []
    if len(wins) < 2:
        return None            # one window: the plain SWAP path (hop cut to the clip)
    return wins, win


def _run_swap_chunked(run_fn, kwargs, plan):
    """Render each window through `run_fn` (the node's own run) and stitch."""
    from . import swap_chunk as _sc  # noqa: PLC0415
    t0 = float(kwargs.get("reference_video_start_s") or 0.0)
    t1 = float(kwargs.get("reference_video_end_s") or 0.0)
    pins = _parse_swap_pins(kwargs.get("swap_script"), kwargs.get("swap_refs", ""))
    dry = str(kwargs.get("dry_run", "off")) == "on"

    is_cut_aware = isinstance(plan, tuple) and len(plan) == 4 and plan[0] == "cut_aware"
    if is_cut_aware:
        _, wins, max_win, cuts = plan
        n_src = max(w["src_b"] for w in wins)
        print(f"[{TAG}] swap split: {n_src} frames -> {len(wins)} windows "
              f"(cuts={len(cuts)}, max_win={max_win}, "
              f"boundaries={[w['boundary'] for w in wins]})", flush=True)
    else:
        wins_raw, win = plan
        wins = [{"f0": f0, "n": n, "boundary": "start" if k == 0 else "overlap",
                 "ov_in": 0 if k == 0 else None, "src_a": f0, "src_b": f0 + n}
                for k, (f0, n) in enumerate(wins_raw)]
        print(f"[{TAG}] swap chunked: {len(wins)} windows of <= {win} f, overlaps "
              f"{_sc.overlaps(wins_raw)[1:]} f: "
              + ", ".join(f"{w['f0']}-{w['f0'] + w['n'] - 1}" for w in wins)
              + (" (tail5 linked)" if SWAP_CHUNK_TAIL5 else " (star: no window reads another)"),
              flush=True)

    dur_items = sorted((v, k) for k, v in DURATION_FRAMES.items())
    legacy_dur = None if is_cut_aware else next(k for k, v in DURATION_FRAMES.items() if v == plan[1])
    acc_imgs = acc_wav = sr = sheet = first = None
    scale, prev_f0, prev_cov = 1.0, 0, 0
    infos = []
    for k, winfo in enumerate(wins):
        f0, n = int(winfo["f0"]), int(winfo["n"])
        dur_key = legacy_dur if legacy_dur is not None else next((dk for dv, dk in dur_items if dv >= n), dur_items[-1][1])
        wp, _nearest = _sc.nearest_pins(pins, f0, n) if is_cut_aware else (_sc.window_pins(pins, f0, n), [])
        script, refs = _sc.with_pins(kwargs.get("swap_script"), kwargs.get("swap_refs", ""), wp)
        script = _sc.shift_prompt(script, f0 / float(FPS), n / float(FPS))
        end = t0 + (f0 + n + 2) / float(FPS)
        kw = dict(kwargs, swap_script=script, swap_refs=refs, duration=dur_key,
                  reference_video_start_s=t0 + f0 / float(FPS),
                  reference_video_end_s=(min(t1, end) if t1 > 0 else end))
        tail = None
        if SWAP_CHUNK_TAIL5 and k > 0 and winfo["boundary"] == "overlap" and acc_imgs is not None:
            ov_out = int(round((prev_f0 + prev_cov - f0) * scale))
            step = max(1, int(round(scale)))
            if ov_out >= 5 * step:
                tail = acc_imgs[-ov_out:][:5 * step:step].clone()
                kw["cache_hops"] = "off"
        print(f"[{TAG}] swap window {k + 1}/{len(wins)} [{winfo['boundary']}]: source frames "
              f"{f0}-{f0 + n - 1} ({kw['reference_video_start_s']:.3f}s), pins {wp or 'none'}"
              + (", tail5 pinned" if tail is not None else ""), flush=True)
        tok = _SWAP_TAIL.set(tail)
        try:
            imgs, audio, info, sh = run_fn(**kw)
        finally:
            _SWAP_TAIL.reset(tok)
        infos.append(f"=== SWAP window {k + 1}/{len(wins)} [{winfo['boundary']}]: "
                     f"source frames {f0}-{f0 + n - 1} ===\n{info}")
        if first is None:
            first = (imgs, audio, sh)
        if sheet is None:
            sheet = sh
        if dry:
            continue

        if is_cut_aware:
            keep_src = max(1, int(winfo["src_b"]) - int(winfo["src_a"]))
            if k == 0:
                scale = int(imgs.shape[0]) / float(n)
            keep_out = max(1, int(round(keep_src * scale)))
            imgs = imgs[:keep_out]

        n_out = int(imgs.shape[0])
        if k == 0:
            if not is_cut_aware:
                scale = n_out / float(n)
            acc_imgs = imgs
            if audio is not None:
                acc_wav, sr = audio["waveform"], int(audio["sample_rate"])
        elif is_cut_aware and winfo["boundary"] == "cut":
            acc_imgs = torch.cat([acc_imgs, imgs], dim=0)
            if acc_wav is not None and audio is not None:
                w_seg = audio["waveform"][..., :int(round((int(winfo["src_b"]) - int(winfo["src_a"])) / float(FPS) * sr))]
                acc_wav = torch.cat([acc_wav, w_seg], dim=-1)
        else:
            ov_src = (int(winfo["ov_in"]) if (is_cut_aware and winfo["ov_in"] is not None)
                      else (prev_f0 + prev_cov - f0))
            ov = int(round(ov_src * scale))
            if ov <= 0:
                raise ValueError(f"{TAG}: swap window {k + 1} leaves a gap of {-ov_src} "
                                 f"source frames after window {k}; not stitched")
            if SWAP_CHUNK_TONE:
                imgs, gains = _sc.tone_match(imgs, acc_imgs[-ov:], imgs[:ov])
                print(f"[{TAG}] swap window {k + 1}: tone matched to window {k} "
                      f"over {ov} f (gains {gains})", flush=True)
            acc_imgs = _sc.blend_images(acc_imgs, imgs, ov)
            if acc_wav is not None and audio is not None:
                acc_wav = _sc.blend_audio(acc_wav, audio["waveform"],
                                          int(round(ov_src / float(FPS) * sr)))
        prev_f0, prev_cov = f0, n_out / scale
    info = "\n\n".join(infos)
    if dry or acc_imgs is None:
        return (first[0], first[1], info, first[2])
    print(f"[{TAG}] swap chunked: stitched {len(wins)} windows -> "
          f"{int(acc_imgs.shape[0])} f", flush=True)
    audio = {"waveform": acc_wav, "sample_rate": sr} if acc_wav is not None else first[1]
    return (acc_imgs, audio, info, sheet)


def _swap_chunked_or_none(run_fn, kwargs):
    """The node's entry for chunked SWAP: the stitched result, or None when this
    run is not one (every other run goes straight to `run`, unchanged). Levers
    are applied first so the dev override file can turn SWAP_CHUNKED on; `run`
    applies them again per window (a reset to shipped + the same file)."""
    try:
        import sys as _sys  # noqa: PLC0415
        from . import levers as _levers  # noqa: PLC0415
        _levers.apply({"h3_ref_chain": _sys.modules[__name__], "latents": _latents,
                       "refmod": _refmod, "cond_store": _cond_store})
    except Exception as _le:  # noqa: BLE001
        print(f"[{TAG}] lever skipped ({_le!r})", flush=True)
    try:
        plan = _swap_chunk_plan(kwargs)
    except ValueError as exc:
        raise ValueError(f"{TAG}: chunked SWAP: {exc}") from exc
    if plan is None:
        return None
    return _run_swap_chunked(run_fn, kwargs, plan)


def _fit_wav(audio, n_frames, fps=None):
    """`audio` as `[1, C, L]` cut / zero-padded to `n_frames` of picture."""
    w = audio["waveform"]
    while w.dim() > 3:
        w = w[0]
    if w.dim() == 2:
        w = w[None]
    sr = int(audio.get("sample_rate", 32000))
    n = int(round(int(n_frames) / float(fps or FPS) * sr))
    w = w[..., :n]
    if int(w.shape[-1]) < n:
        w = torch.nn.functional.pad(w, (0, n - int(w.shape[-1])))
    return {"waveform": w.contiguous().cpu().float(), "sample_rate": sr}


def _prep_voice(audio, skip_ids=()):
    """A timbre clip as CP-08's switches frame it (unchanged with them off; a RefMod
    stand-in, looked up by id, is never touched)."""
    if audio is None or id(audio) in skip_ids or not (VOICE_FRAME_ALIGN or VOICE_TRIM_S):
        return audio
    return _voice_sep.prepare_voice(audio, align=bool(VOICE_FRAME_ALIGN),
                                    trim_s=float(VOICE_TRIM_S or 0.0))


def _calibrate_overlap_latent(sampled, pin_latent, overlap_n, hop_no=0, stats=True):
    """Lock Hop k+1's opening latent distribution (`mean + std`) and causal prefix to Hop k's tail.

    1. Compares the phase-aligned 5-step tail of `pin_latent` (`steps -5:`,
       `mod5 = 2,3,4,0,1`) against the first 5 delivered steps of `sampled`
       (`steps v_steps:v_steps+5`, also `mod5 = 2,3,4,0,1`) and pulls the
       delivered latent's per-channel `(mean, std)` into agreement (100% across
       the opening seam window, tapering to 35% across the body so drift cannot
       accumulate across hops).
    2. Overwrites `sampled[:, :, :v_steps]` with `pin_latent[:, :, -v_steps:]`
       bit-for-bit so both `_refine_sampled` and the causal 3D Video VAE decode
       (`vae.decode`) warm up on the exact tail Hop k ended on.
    """
    if sampled is None or pin_latent is None:
        return sampled
    s_parts = _latents.from_dict(sampled)
    p_parts = _latents.from_dict(pin_latent)
    if not s_parts or not p_parts or len(s_parts) < 1 or len(p_parts) < 1:
        return sampled
    v_steps = int(_rblend.whole_steps_for_frames(overlap_n) or 0)
    if v_steps <= 0:
        return sampled
    v_cur = _stream_5d(s_parts[0]).float().clone()
    v_prev = _stream_5d(p_parts[0]).float().to(device=v_cur.device)
    t_total = int(v_cur.shape[2])
    p_total = int(v_prev.shape[2])
    if (t_total <= v_steps + 5 or p_total < max(v_steps, 5)
            or tuple(v_cur.shape[1:2]) + tuple(v_cur.shape[3:])
            != tuple(v_prev.shape[1:2]) + tuple(v_prev.shape[3:])):
        return sampled

    src_5 = v_prev[:, :, -v_steps - 5:-v_steps] if p_total >= v_steps + 5 else v_prev[:, :, -5:]
    open_5 = v_cur[:, :, 5:10] if (p_total >= v_steps + 5 and t_total >= 10) else v_cur[:, :, v_steps:v_steps + 5]
    m_src = src_5.mean(dim=(2, 3, 4), keepdim=True)
    m_open = open_5.mean(dim=(2, 3, 4), keepdim=True)
    s_src = src_5.std(dim=(2, 3, 4), keepdim=True).clamp(min=1e-5)
    s_open = open_5.std(dim=(2, 3, 4), keepdim=True).clamp(min=1e-5)
    gain = (s_src / s_open).clamp(0.85, 1.15)
    if not stats:
        gain = torch.ones_like(gain)
        m_src = m_open

    body = v_cur[:, :, v_steps:]
    body_cal = (body - m_open) * gain + m_src
    n_body = int(body.shape[2])
    weights = torch.zeros((n_body,), device=v_cur.device, dtype=torch.float32)
    hold_n = min(6, n_body)
    taper_n = min(14, max(0, n_body - hold_n))
    weights[:hold_n] = 1.0
    if taper_n > 0:
        t = torch.linspace(0.0, 1.0, taper_n + 2, device=v_cur.device, dtype=torch.float32)[1:-1]
        w_cos = 0.5 * (1.0 + torch.cos(math.pi * t))
        weights[hold_n:hold_n + taper_n] = w_cos
    w_view = weights.view(1, 1, n_body, 1, 1)
    v_cur[:, :, v_steps:] = body * (1.0 - w_view) + body_cal * w_view
    v_cur[:, :, :v_steps] = v_prev[:, :, -v_steps:]

    s_parts = list(s_parts)
    s_parts[0] = v_cur.to(dtype=s_parts[0].dtype).reshape(s_parts[0].shape)
    out = dict(sampled)
    out["samples"] = _latents.rebuild(sampled["samples"], s_parts)
    _detail(f"[{TAG}] hop {hop_no}: overlap latent locked to previous tail "
          f"(gain={float(gain.mean().item()):.4f}, "
          f"dMean={float((m_src - m_open).mean().item()):+.4f}, "
          f"prefix={v_steps} steps exact)", flush=True)
    return out


# The pixel seam bridge, OFF (11-08). It pulled the 16 frames before a
# continuation join and the 28 after it toward the level of frames ~1.2 s past
# the join. Any camera move or cut in that span (a pull-back from a bright close
# into a dark room) was smeared backwards across the join: one render
# measured a V-shaped dip centred on the seam that starts in the PREVIOUS hop's
# already-rendered frames (97 -> 84 before the seam, back to 99 after), which
# only a post-process can do. The tail dip it was written for sits in the
# overlap that is trimmed anyway. Kept behind this switch, never deleted.
SEAM_BRIDGE = False

# Restart lead-in (12-12). A restart hop with no start image is a bare Ref2VA
# generate, and H3 often opens it on the place plate's own composition (the
# figure centred, full length) for ~0.3 s before cutting or moving to the framing
# the beat asks for: Nukero v6.3 restart hops 3 and 13, reproduced on their seeds
# in 1-hop A/Bs, and not removed by any wording tried (sheet labels, the cut line,
# framing first and timed from 00:00.000). So a restart renders this many extra
# frames at its head, its beat times and its song window move later by the same
# amount, and the head is dropped right after decode, before anything caches,
# measures or writes it. 17 = one H3 block (1 + 4 x 4 frames), so the drop sits on
# the latent grid the upsampler's stitch needs; the openings ran 6-8 frames at
# 24 fps. Costs ~10% more sampling on restart hops only. Not applied with a start
# image (that pin IS frame 0), under sand_tie takes, SWAP, hand_tie, a dialogue
# lock, or the chain's own upsample (its stitch restarts the latent run at every
# restart, so a head drop there would need decoded-frame trimming). 0 = off.
RESTART_LEAD_IN = 17

_TIMESTAMP_RE = re.compile(r"(?<![\d:.])(\d{2}):(\d{2})\.(\d{3})(?![\d])")


def _shift_timestamps(text, seconds):
    """Move every `MM:SS.mmm` time in a beat later by `seconds` (restart lead-in)."""
    shift_ms = int(round(float(seconds) * 1000.0))
    if not text or shift_ms <= 0:
        return text

    def _one(m):
        ms = (int(m.group(1)) * 60 + int(m.group(2))) * 1000 + int(m.group(3)) + shift_ms
        return "%02d:%02d.%03d" % (ms // 60000, (ms // 1000) % 60, ms % 1000)

    return _TIMESTAMP_RE.sub(_one, text)


def _shift_timestamps_back(text, seconds):
    """The beat times of a delivered hop: `_shift_timestamps` undone (its lead-in is cut off)."""
    shift_ms = int(round(float(seconds) * 1000.0))
    if not text or shift_ms <= 0:
        return text

    def _one(m):
        ms = max(0, (int(m.group(1)) * 60 + int(m.group(2))) * 1000 + int(m.group(3)) - shift_ms)
        return "%02d:%02d.%03d" % (ms // 60000, (ms // 1000) % 60, ms % 1000)

    return _TIMESTAMP_RE.sub(_one, text)


def _bridge_motion_seam(master_imgs, seam_idx, keep_n, pre_n=16, post_n=28):
    """Smooth any residual end-of-clip tail dip and opening rebound across `seam_idx`.

    H3's final latent block (`steps -5:`, last ~16 pixel frames) decodes with
    nothing after it and dips in brightness/contrast relative to mid-stream
    latents (`SPACE_BUNNY_FINDINGS.md:65`). Bridges per-channel `mean` and `std`
    across `[seam_idx - pre_n .. seam_idx + post_n]` between the pre-dip anchor
    and post-rebound anchor with a cosine bell window peaking at `seam_idx`.
    """
    if master_imgs is None or seam_idx <= pre_n + 4 or keep_n <= post_n + 4:
        return
    pre = min(int(pre_n), seam_idx - 4)
    post = min(int(post_n), keep_n - 4)
    if pre < 4 or post < 4:
        return
    a_slice = master_imgs[seam_idx - pre - 4:seam_idx - pre].float()
    b_slice = master_imgs[seam_idx + post:seam_idx + post + 4].float()
    a_m = a_slice.mean(dim=(0, 1, 2), keepdim=True)
    a_s = a_slice.std(dim=(0, 1, 2), keepdim=True).clamp(min=1e-5)
    b_m = b_slice.mean(dim=(0, 1, 2), keepdim=True)
    b_s = b_slice.std(dim=(0, 1, 2), keepdim=True).clamp(min=1e-5)
    total = pre + post
    for k in range(total):
        idx = seam_idx - pre + k
        t = (k + 0.5) / float(total)
        ts = t * t * (3.0 - 2.0 * t)
        want_m = (a_m * (1.0 - ts) + b_m * ts)[0]
        want_s = (a_s * (1.0 - ts) + b_s * ts)[0]
        dist = abs(k - pre) / float(pre if k < pre else post)
        w = 0.5 * (1.0 + math.cos(math.pi * min(1.0, dist)))
        f = master_imgs[idx].float()
        fm = f.mean(dim=(0, 1), keepdim=True)
        fs = f.std(dim=(0, 1), keepdim=True).clamp(min=1e-5)
        gain = (want_s / fs).clamp(0.85, 1.15)
        f_corr = (f - fm) * gain + want_m
        master_imgs[idx] = (f * (1.0 - w) + f_corr * w).clamp(0.0, 1.0).to(master_imgs.dtype)


def _ht_inpaint_head(latent, cond, prev_sampled, overlap_n):
    """Align a `hand_tie` continuation hop's head keyframe in `cond` to Hop k without touching `latent` or `noise_mask`.

    Calibrates each step `k = 0..v_steps-1` of Hop k+1's head keyframe
    (`resolved_frame_index == 0` in `cond`) in per-channel `(mean, std)` against
    Hop k's matching `mod5 = k % 5` pre-cut step (`src_5[:, :, k % 5]`,
    `steps -v_steps-5:-v_steps`). Keeps 100% of the muted previs window's spatial
    content in `cond` and leaves `latent["samples"]` and `latent["noise_mask"]`
    untouched so `SamplerCustomAdvanced` runs a pure unmasked joint Audio-Video
    DiT pass with silent mouths during the opening 0.92s window.
    """
    if latent is None or prev_sampled is None or not cond:
        return latent, cond, 0, None
    t_parts = _latents.from_dict(latent)
    p_parts = _latents.from_dict(prev_sampled)
    if not t_parts or not p_parts or len(t_parts) < 2 or len(p_parts) < 1:
        return latent, cond, 0, None
    v_steps = int(_rblend.whole_steps_for_frames(overlap_n) or 0)
    if v_steps < 2:
        return latent, cond, 0, None
    t_vid = _stream_5d(t_parts[0])
    p_vid = _stream_5d(p_parts[0])
    t_total = int(t_vid.shape[2])
    p_total = int(p_vid.shape[2])
    if (t_total <= v_steps + 5 or p_total < v_steps + 5
            or tuple(t_vid.shape[1:2]) + tuple(t_vid.shape[3:])
            != tuple(p_vid.shape[1:2]) + tuple(p_vid.shape[3:])):
        return latent, cond, 0, None

    p_f = p_vid.float().to(device=t_vid.device)
    src_5 = p_f[:, :, -v_steps - 5:-v_steps]

    out_cond = []
    aligned = 0
    for emb, extra in cond:
        d = dict(extra)
        kfs = list(d.get("minimax_keyframes") or ())
        for idx, kf in enumerate(kfs):
            pos = int(kf.get("resolved_frame_index", kf.get("frame_index", -1)))
            k_lat = kf.get("latent")
            if (pos == 0 and isinstance(k_lat, torch.Tensor)
                    and k_lat.ndim == 5 and int(k_lat.shape[2]) == v_steps
                    and tuple(k_lat.shape[1:2]) + tuple(k_lat.shape[3:])
                    == tuple(t_vid.shape[1:2]) + tuple(t_vid.shape[3:])):
                kf_f = k_lat.float().to(device=t_vid.device)
                kf_cal = kf_f.clone()
                for k in range(v_steps):
                    ref_k = src_5[:, :, k % 5:k % 5 + 1]
                    m_ref = ref_k.mean(dim=(2, 3, 4), keepdim=True)
                    s_ref = ref_k.std(dim=(2, 3, 4), keepdim=True).clamp(min=1e-5)
                    kk = kf_f[:, :, k:k + 1]
                    mk = kk.mean(dim=(2, 3, 4), keepdim=True)
                    sk = kk.std(dim=(2, 3, 4), keepdim=True).clamp(min=1e-5)
                    kf_cal[:, :, k:k + 1] = (kk - mk) * (s_ref / sk).clamp(0.85, 1.15) + m_ref
                kfs[idx] = dict(kf, latent=kf_cal.to(device=k_lat.device, dtype=k_lat.dtype))
                aligned = v_steps
                break
        d["minimax_keyframes"] = kfs
        out_cond.append([emb, d])
    return latent, out_cond, aligned, None


def _ht_mc_inpaint_head(latent, cond, prev_sampled, overlap_n, vae=None,
                        audio_ctx=24, head_speaks=False):
    """Previs-driven `_HTCMotionContext` head join (`pin_mech=hand_tie_mc`).

    Unpacks Hop k+1's 7-step Previs head window latent (`pos == 0` in `cond`,
    locally `mod5`-calibrated in `(mean, std)` to Hop k's pre-cut block `src_5`)
    into 7 per-step `minimax_keyframes` (`pos = 0, 1, 5, 9, 13, 17, 18`) and
    attaches Hop k's end-aligned `audio_kf` via `_HTCMotionContext.apply()`,
    while keeping 100% Generation-1 Previs spatial picture and preserving the
    Previs tail-window guide keyframe (`pos >= overlap_n`).
    """
    if latent is None or prev_sampled is None or not cond:
        return latent, cond, 0, None
    t_parts = _latents.from_dict(latent)
    p_parts = _latents.from_dict(prev_sampled)
    if not t_parts or not p_parts or len(t_parts) < 2 or len(p_parts) < 2:
        return _ht_inpaint_head(latent, cond, prev_sampled, overlap_n)
    v_steps = int(_rblend.whole_steps_for_frames(overlap_n) or 0)
    if v_steps < 2:
        return latent, cond, 0, None
    t_vid = _stream_5d(t_parts[0])
    p_vid = _stream_5d(p_parts[0])
    t_total = int(t_vid.shape[2])
    p_total = int(p_vid.shape[2])
    if (t_total <= v_steps + 5 or p_total < v_steps + 5
            or tuple(t_vid.shape[1:2]) + tuple(t_vid.shape[3:])
            != tuple(p_vid.shape[1:2]) + tuple(p_vid.shape[3:])):
        return _ht_inpaint_head(latent, cond, prev_sampled, overlap_n)

    p_f = p_vid.float().to(device=t_vid.device)
    src_5 = p_f[:, :, -v_steps - 5:-v_steps]

    kf_cal = None
    spoken_audio_kfs = []
    for _emb, extra in cond:
        for kf in (extra.get("minimax_keyframes") or ()):
            pos = int(kf.get("resolved_frame_index", kf.get("frame_index", -1)))
            k_lat = kf.get("latent")
            if (kf_cal is None and pos == 0 and isinstance(k_lat, torch.Tensor)
                    and k_lat.ndim == 5 and int(k_lat.shape[2]) == v_steps
                    and tuple(k_lat.shape[1:2]) + tuple(k_lat.shape[3:])
                    == tuple(t_vid.shape[1:2]) + tuple(t_vid.shape[3:])):
                kf_f = k_lat.float().to(device=t_vid.device)
                kf_cal = kf_f.clone()
                for k in range(v_steps):
                    ref_k = src_5[:, :, k % 5:k % 5 + 1]
                    m_ref = ref_k.mean(dim=(2, 3, 4), keepdim=True)
                    s_ref = ref_k.std(dim=(2, 3, 4), keepdim=True).clamp(min=1e-5)
                    kk = kf_f[:, :, k:k + 1]
                    mk = kk.mean(dim=(2, 3, 4), keepdim=True)
                    sk = kk.std(dim=(2, 3, 4), keepdim=True).clamp(min=1e-5)
                    kf_cal[:, :, k:k + 1] = (kk - mk) * (s_ref / sk).clamp(0.85, 1.15) + m_ref
                kf_cal = kf_cal.to(device=p_parts[0].device, dtype=p_parts[0].dtype)
            if head_speaks and "audio_latent" in kf and pos < int(overlap_n):
                spoken_audio_kfs.append(dict(kf))

    if kf_cal is None:
        return _ht_inpaint_head(latent, cond, prev_sampled, overlap_n)

    v_guide = _stream_5d(p_parts[0]).clone()
    v_guide[:, :, -v_steps:] = kf_cal
    g_parts = list(p_parts)
    g_parts[0] = v_guide.reshape(p_parts[0].shape)
    mc_guide_latent = dict(prev_sampled)
    mc_guide_latent["samples"] = _latents.rebuild(prev_sampled["samples"], g_parts)

    out_cond, _trim = _HTCMotionContext().apply(
        conditioning=cond, vae=vae, latent=latent,
        context_length=str(overlap_n),
        audio_context_length=(int(audio_ctx) if head_speaks else 0),
        context_latent=mc_guide_latent,
    )
    if not head_speaks:
        out_cond = _strip_audio_keyframes(out_cond)
    elif spoken_audio_kfs:
        out_cond = _strip_audio_keyframes(out_cond)
        out_cond = [
            [emb, dict(extra, minimax_keyframes=list(extra.get("minimax_keyframes") or ()) + spoken_audio_kfs)]
            for emb, extra in out_cond
        ]
    return latent, out_cond, v_steps, None


# Hand-tie tail HOLD (10-31). H3 follows a pin at a clip's start smoothly but treats a
# pin at its END as a deadline: it keeps its own take, then snaps to the pin just before
# it (Clerveu/ComfyUI-H3-Rolling documents the same; our vlog cut ~0.4 s before joins).
# So the tail window is no longer only a guide: its latent is written into the hop's last
# latents and held there with noise_mask from step 0, the way a head is held, and the hop
# is drawn INTO it. Those frames are dropped at the join (the next hop is written over
# them), so the held previs picture is never delivered.
HT_TAIL_HOLD = False   # 10-31 tailhold_4hop (user): same as usual previs, flashes MORE visible -> off


def _ht_hold_tail(latent, tail_lat, hop_no=0):
    """(latent with its last T video latents = tail_lat and held, previous noise_mask or
    None, held T). Unchanged with hold 0 if shapes don't line up."""
    import comfy.nested_tensor as nt  # noqa: PLC0415
    parts = _latents.from_dict(latent) if latent is not None else None
    if not parts or len(parts) < 2 or not isinstance(tail_lat, torch.Tensor) or tail_lat.ndim != 5:
        return latent, None, 0
    vid = _stream_5d(parts[0])
    aud = _stream_audio(parts[1])
    t = int(tail_lat.shape[2])
    if (t < 2 or int(vid.shape[2]) <= t + 2
            or tuple(vid.shape[1:2]) + tuple(vid.shape[3:])
            != tuple(tail_lat.shape[1:2]) + tuple(tail_lat.shape[3:])):
        print(f"[{TAG}] hop {hop_no}: tail hold skipped (window latent "
              f"{tuple(tail_lat.shape)} vs hop {tuple(vid.shape)})", flush=True)
        return latent, None, 0
    new_vid = vid.clone()
    new_vid[:, :, -t:] = tail_lat.to(device=vid.device, dtype=vid.dtype)
    parts = list(parts)
    parts[0] = new_vid.reshape(parts[0].shape)
    vmask = torch.ones((1, 1) + tuple(int(d) for d in vid.shape[2:]),
                       device=vid.device, dtype=torch.float32)
    vmask[:, :, -t:] = 0.0
    amask = torch.ones((1, 1) + tuple(int(d) for d in aud.shape[2:]),
                       device=aud.device, dtype=torch.float32)
    prev_mask = latent.get("noise_mask")
    if prev_mask is not None:
        try:
            pv, pa = list(prev_mask.unbind())[:2]
            vmask = vmask * pv.to(device=vmask.device, dtype=vmask.dtype)
            amask = amask * pa.to(device=amask.device, dtype=amask.dtype)
        except Exception:  # noqa: BLE001
            return latent, None, 0
    out = dict(latent)
    out["samples"] = _latents.rebuild(latent["samples"], parts)
    out["noise_mask"] = nt.NestedTensor((vmask, amask))
    return out, prev_mask, t


def _calibrate_ht_latent(sampled, prev_sampled, overlap_n, hop_no=0):
    """Lock a `hand_tie` continuation hop's opening latent `(mean, std)` and 3-step handoff to Hop k.

    1. Calibrates the opening (`steps v_steps:`) against Hop k's pre-cut 5-step block
       (`src_5 = steps -v_steps-5:-v_steps`, `mod5 = 0..4`), cosine-tapering to 0.0%
       over 14 steps so the hop's own tail (`src_5` for Hop k+2) stays 100.0% native
       with zero hop-over-hop compounding across 10+ hops.
    2. Across the 7-step head window (`steps 0..v_steps-1`), calibrates each step
       `k` against its exact `mod5 = k % 5` reference `src_5[:, :, k % 5]`, blends
       Hop k's tail tokens into `steps 0, 1, 2` with weights `[1.0, 0.5, 0.25]`,
       and attaches `src_5` as `_vae_prefix` so `_decode_av` warms up `ViT3DDecoder`
       on Hop k's 17 pre-cut frames (`self.frame_overlap = 5` across `f170..f174`).
    """
    if sampled is None or prev_sampled is None:
        return sampled
    s_parts = _latents.from_dict(sampled)
    p_parts = _latents.from_dict(prev_sampled)
    if not s_parts or not p_parts or len(s_parts) < 1 or len(p_parts) < 1:
        return sampled
    v_steps = int(_rblend.whole_steps_for_frames(overlap_n) or 0)
    if v_steps < 2:
        return sampled
    v_cur = _stream_5d(s_parts[0]).float().clone()
    v_prev = _stream_5d(p_parts[0]).float().to(device=v_cur.device)
    t_total = int(v_cur.shape[2])
    p_total = int(v_prev.shape[2])
    if (t_total <= v_steps + 5 or p_total < v_steps + 5
            or tuple(v_cur.shape[1:2]) + tuple(v_cur.shape[3:])
            != tuple(v_prev.shape[1:2]) + tuple(v_prev.shape[3:])):
        return sampled

    src_5 = v_prev[:, :, -v_steps - 5:-v_steps]
    tail_v = v_prev[:, :, -v_steps:]
    open_5 = v_cur[:, :, 5:10] if t_total >= 10 else v_cur[:, :, :5]
    m_src = src_5.mean(dim=(2, 3, 4), keepdim=True)
    m_open = open_5.mean(dim=(2, 3, 4), keepdim=True)
    s_src = src_5.std(dim=(2, 3, 4), keepdim=True).clamp(min=1e-5)
    s_open = open_5.std(dim=(2, 3, 4), keepdim=True).clamp(min=1e-5)
    gain = (s_src / s_open).clamp(0.85, 1.15)

    v_cal = (v_cur - m_open) * gain + m_src
    weights = torch.zeros((t_total,), device=v_cur.device, dtype=torch.float32)
    hold_n = min(v_steps, t_total)
    taper_n = min(14, max(0, t_total - hold_n - 12))
    weights[:hold_n] = 1.0
    if taper_n > 0:
        t = torch.linspace(0.0, 1.0, taper_n + 2, device=v_cur.device, dtype=torch.float32)[1:-1]
        w_cos = 0.5 * (1.0 + torch.cos(math.pi * t))
        weights[hold_n:hold_n + taper_n] = w_cos
    w_view = weights.view(1, 1, t_total, 1, 1)
    v_cur = v_cur * (1.0 - w_view) + v_cal * w_view

    for k in range(v_steps):
        ref_k = src_5[:, :, k % 5:k % 5 + 1]
        m_ref = ref_k.mean(dim=(2, 3, 4), keepdim=True)
        s_ref = ref_k.std(dim=(2, 3, 4), keepdim=True).clamp(min=1e-5)
        ck = v_cur[:, :, k:k + 1]
        mc = ck.mean(dim=(2, 3, 4), keepdim=True)
        sc = ck.std(dim=(2, 3, 4), keepdim=True).clamp(min=1e-5)
        v_cur[:, :, k:k + 1] = (ck - mc) * (s_ref / sc).clamp(0.85, 1.15) + m_ref

    s_parts = list(s_parts)
    s_parts[0] = v_cur.to(dtype=s_parts[0].dtype).reshape(s_parts[0].shape)
    out = dict(sampled)
    out["samples"] = _latents.rebuild(sampled["samples"], s_parts)
    out["_vae_prefix"] = src_5.to(dtype=s_parts[0].dtype).detach()
    print(f"[{TAG}] hop {hop_no}: hand-tie latent locked to pre-cut tail "
          f"(gain={float(gain.mean().item()):.4f}, "
          f"dMean={float((m_src - m_open).mean().item()):+.4f}, "
          "steps 0..2 mod5-calibrated + 17f ViT3D warm prefix)", flush=True)
    return out


_PREVIS_LLM_CACHE = {}


def _ht_qwen_previs_moments(shots_in, dry=False, seed=42):
    """Compile manual shot beats into continuous single-take previs bridge moments.

    Loads `qwen3vl_4b*.safetensors` (~4 GB) or `qwen3vl_8b*.safetensors` (~8 GB)
    from `models/text_encoders` at the very start of `run()` (before `qwen3vl_32b`
    or the H3 DiT touch VRAM), generates the 1-sentence bridge moment per shot
    under `_ht.PREVIS_LAWS_SYSTEM`, and immediately unloads/evicts the model so
    0 MB remain in VRAM. Cached in `_PREVIS_LLM_CACHE` by beat text so re-runs
    cost 0.0 s; falls back cleanly to `_ht.lead_clause` when no 4B/8B encoder is
    installed or during `dry_run`.
    """
    if not shots_in or len(shots_in) <= 1:
        return shots_in
    if all(str((s or {}).get("moment") or "").strip() for s in shots_in):
        return shots_in
    cache_key = tuple(
        (str((s or {}).get("beat") or ""), str((s or {}).get("moment") or ""))
        for s in shots_in
    )
    if cache_key in _PREVIS_LLM_CACHE:
        print(f"[{TAG}] hand-tie previs compiler: reusing cached bridge moments",
              flush=True)
        return [dict(s) for s in _PREVIS_LLM_CACHE[cache_key]]
    # Per-shot moment cache (in-memory + disk-backed in the hop cache dir): if
    # only one shot's beat was edited (e.g. soloing Shot 10) or ComfyUI was
    # restarted, keep the already-compiled moments for every unchanged shot so
    # earlier sections' previs prompts stay 100% byte-identical.
    _shot_cache = _PREVIS_LLM_CACHE.setdefault("__per_shot__", {})
    _disk_cache_path = None
    if not dry:
        try:
            import folder_paths as _fp_mc  # noqa: PLC0415
            _disk_cache_path = os.path.join(
                _fp_mc.get_temp_directory(), CACHE_SUBDIR, "_previs_moments.json"
            )
            if not _shot_cache and os.path.isfile(_disk_cache_path):
                with open(_disk_cache_path, encoding="utf-8") as _f:
                    for _b, _m in (json.load(_f) or {}).items():
                        _shot_cache[(_b, "")] = str(_m)
        except Exception:
            _disk_cache_path = None
    if _shot_cache and all(k in _shot_cache for k in cache_key):
        print(f"[{TAG}] hand-tie previs compiler: reusing per-shot cached bridge moments",
              flush=True)
        _res = []
        for s, k in zip(shots_in, cache_key):
            d = dict(s or {})
            d["moment"] = _shot_cache[k]
            _res.append(d)
        _PREVIS_LLM_CACHE[cache_key] = [dict(s) for s in _res]
        return _res
    _pre_seeded = []
    for s, k in zip(shots_in, cache_key):
        d = dict(s or {})
        if not str(d.get("moment") or "").strip() and k in _shot_cache:
            d["moment"] = _shot_cache[k]
        _pre_seeded.append(d)
    if all(str((s or {}).get("moment") or "").strip() for s in _pre_seeded):
        print(f"[{TAG}] hand-tie previs compiler: reusing cached bridge moments for unchanged shots",
              flush=True)
        _PREVIS_LLM_CACHE[cache_key] = [dict(s) for s in _pre_seeded]
        return _pre_seeded
    reply = ""
    chosen = None
    if not dry:
        try:
            import folder_paths  # noqa: PLC0415
            import comfy.sd  # noqa: PLC0415
            te_files = list(folder_paths.get_filename_list("text_encoders"))
            for pref in ("qwen3vl_4b", "qwen3vl_8b"):
                for fn in te_files:
                    base = str(fn).replace("\\", "/").rsplit("/", 1)[-1].lower()
                    if base.startswith(pref) and base.endswith(".safetensors"):
                        chosen = fn
                        break
                if chosen:
                    break
            if chosen:
                te_path = folder_paths.get_full_path("text_encoders", chosen)
                print(f"[{TAG}] hand-tie previs compiler: loading {chosen} "
                      "(will unload before H3 starts)...", flush=True)
                q_clip = comfy.sd.load_clip(
                    ckpt_paths=[te_path],
                    embedding_directory=folder_paths.get_folder_paths("embeddings"),
                )
                try:
                    prompt = _ht.format_previs_llm_prompt(shots_in)
                    tokens = q_clip.tokenize(
                        prompt,
                        system_prompt=_ht.PREVIS_LAWS_SYSTEM,
                        thinking=False,
                    )
                    ids = q_clip.generate(
                        tokens,
                        do_sample=False,
                        max_length=240,
                        temperature=0.3,
                        top_k=50,
                        top_p=0.9,
                        min_p=0.05,
                        repetition_penalty=1.05,
                        seed=int(seed) & 0x7FFFFFFF,
                    )
                    reply = str(q_clip.decode(ids) or "")
                    if "</think>" in reply:
                        reply = reply.partition("</think>")[2]
                finally:
                    del q_clip
                    mm.cleanup_models_gc()
                    mm.soft_empty_cache()
                    if torch.cuda.is_available():
                        torch.cuda.empty_cache()
                    print(f"[{TAG}] hand-tie previs compiler: {chosen} evicted from VRAM",
                          flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[{TAG}] hand-tie previs compiler: Qwen 4B/8B pass skipped ({exc!r}); "
                  "using deterministic lead-clause compiler", flush=True)
            mm.cleanup_models_gc()
            mm.soft_empty_cache()
    compiled = _ht.parse_previs_llm_moments(reply, _pre_seeded)
    if not dry and reply:
        _PREVIS_LLM_CACHE[cache_key] = [dict(s) for s in compiled]
        for orig_k, comp_s in zip(cache_key, compiled):
            m_str = str((comp_s or {}).get("moment") or "").strip()
            if m_str:
                _shot_cache[orig_k] = m_str
        if _disk_cache_path:
            try:
                os.makedirs(os.path.dirname(_disk_cache_path), exist_ok=True)
                with open(_disk_cache_path, "w", encoding="utf-8") as _f:
                    json.dump({k[0]: v for k, v in _shot_cache.items() if k[0]}, _f, indent=2)
            except Exception:
                pass
    src_label = chosen if (chosen and reply) else "lead-clause"
    for idx, sh in enumerate(compiled, 1):
        print(f"[{TAG}]   previs bridge {idx} ({src_label}): {sh.get('moment', '')}",
              flush=True)
    return compiled


def _slice_take_audio(prepared, t0, t1, sr):
    """The take window, resampled to `sr`, as an AUDIO dict. For the pin."""
    start, end = _alock.sample_range(t0, t1, prepared["sr"])
    chunk = _alock.fit_samples(prepared["wav"], end)[..., start:end]
    chunk = _resample_wav(chunk, prepared["sr"], int(sr))
    return {"waveform": chunk.unsqueeze(0), "sample_rate": int(sr)}


def _v3_accepted(fn, kwargs):
    """The kwargs a V1 hook's signature accepts (all of them if it takes **kw)."""
    import inspect as _inspect
    params = _inspect.signature(fn).parameters
    if any(p.kind is p.VAR_KEYWORD for p in params.values()):
        return dict(kwargs)
    return {k: v for k, v in kwargs.items() if k in params}


class _HandTieClipsImpl:
    """Refs + shot plan + N hops, assembled into one clip.

    Each hop after the first pins the previous hop's sampler latent through
    Motion-Context, falling back to an AddGuide pixel pin when that is not
    available. See the module docstring.
    """


    # contact_sheet is APPENDED, never inserted: a saved workflow's links name
    # an output by index, so putting it anywhere but last would silently rewire
    # every graph that already uses this node.

    @classmethod
    def IS_CHANGED(cls, ref_plan="", start_image_file="",
                   reference_video_file="", voice_file="",
                   soundtrack_file="",
                   reference_video_2_file="", reference_video_3_file="",
                   voice_2_file="", voice_3_file="",
                   master_audio_file="", extend_video_file="", **_):
        """Re-run when a reference file changes underneath its name.

        Every picture now arrives as a basename, and a basename is a stable
        input: overwrite `face.png` with a different face and ComfyUI would
        happily serve the previous render. Hashing path+mtime is the fix.

        Deliberately NOT `float("nan")` -- that is the blunt version of this and
        would force a full re-render of an expensive node on every queue.
        """
        names = [start_image_file, reference_video_file, voice_file,
                 soundtrack_file,
                 reference_video_2_file, reference_video_3_file,
                 voice_2_file, voice_3_file,
                 master_audio_file, extend_video_file]
        refmod_names = []
        try:
            for r in (_refs.parse_ref_plan(ref_plan).get("refs") or []):
                if not r.get("file"):
                    continue
                if r.get("source") == "refmod":
                    refmod_names.append(r["file"])
                else:
                    names.append(r["file"])
                # A row voice is an input like any other file: swap the wav
                # in place and the render must change.
                if r.get("voice"):
                    names.append(r["voice"])
        except Exception:
            # A malformed plan is run()'s error to report, with a message that
            # names the field. Raising here would surface as a cache failure.
            pass
        stamped = _media.stamp(names)
        extra = _refmod.stamp(refmod_names)
        out = stamped if not extra else f"{stamped}|{extra}"
        # A/B lever file (levers.py): not a graph input, so without this ComfyUI
        # served arm A's output for arm B of an identical graph. Absent = unchanged.
        try:
            from . import levers as _levers
            _lp = _levers.path()
            if _lp and os.path.isfile(_lp):
                with open(_lp, "rb") as _fh:
                    out += "|levers:" + hashlib.sha256(_fh.read()).hexdigest()[:12]
        except Exception:  # noqa: BLE001
            pass
        out += _hop_fix.stamp(_store.cache_root(loc) for loc in ("user", "temp"))
        return out

    def run(self, model, clip, vae, audio_vae, prompt,
            chains, resolution,
            aspect, duration, overlap, seed, seed_per_shot, steps,
            sampler_name, scheduler, shift_video, shift_audio, ref_image_size,
            start_image_file="", reference_video_file="", voice_file="",
            hop_script="verbatim", pin_to_qwen="last frame",
            shot_plan="", ref_plan="", cache_hops="off", cache_budget_gb=20.0,
            audio_pin_frames=24, pin_renorm="off", pin_noise=0.0,
            tone_compensate="off", establish=None,
            render_through=0, quality="final", dry_run="off",
            contact_sheet="off", tone_anchor=_tone.ANCHOR_STRENGTH,
            music_gain_db=-14.0, music_duck=0.6,
            music_fit="loop", music_fade_s=1.0, soundtrack_file="",
            voice_start_s=0.0, voice_end_s=0.0,
            reference_video_start_s=0.0, reference_video_end_s=0.0,
            music_start_s=0.0, music_end_s=0.0, render_from=0,
            reference_video_desc="",
            reference_video_size=None,
            pin_mech="auto", tone_anchor_ref="hop1",
            reference_video_2_file="", reference_video_2_start_s=0.0,
            reference_video_2_end_s=0.0,
            reference_video_3_file="", reference_video_3_start_s=0.0,
            reference_video_3_end_s=0.0,
            voice_2_file="", voice_2_start_s=0.0, voice_2_end_s=0.0,
            voice_3_file="", voice_3_start_s=0.0, voice_3_end_s=0.0,
            master_audio_file="", master_audio_start_s=0.0,
            last_frame_guide="off",
            voice_every_hop="off",
            hop_refine="off", refine_denoise=0.50, refine_steps=2,
            refine_sampler="same", refine_scheduler="simple",
            refine_align="denoise",
            refine_cond="base", refine_model=None, refine_audio="freeze",
            refine_blend=_rblend.AUTO, refine_blend_interp="linear",
            refine_head="refine", speed_mode="regular",
            realism_boost="off", boost_lora_1="None",
            boost_lora_1_strength=0.5, boost_lora_2="None",
            boost_lora_2_strength=1.0, boost_lora_3="None",
            boost_lora_3_strength=1.0,
            upsample="off", upsample_megapixels=_tu.MEGAPIXELS,
            upsample_denoise=UPSAMPLE_DENOISE, prompt_prefix="",
            prompt_suffix="", upsample_model=_tu.UPSCALER_FILE,
            boost_lora_4="None", boost_lora_4_strength=1.0,
            upsample_lora="None", upsample_lora_strength=1.0,
            upsample_tile_tokens=0, upsample_dit=None,
            swap_script="", swap_refs="",
             ht_seam_fix="off",
            audio_refine="off", audio_denoise=BOOST_DEFAULT_MEGAPIXELS, audio_steps=3,
            audio_sampler="same", audio_scheduler="same",
            audio_seed_offset=0, dialogue_lock="off", dialogue_audio_file="",
            upsample_redraw=REGEN2K_DEFAULT_LORA,
            regen2k_model=None, regen2k_seed=REGEN2K_SEED,
            regen2k_cond=REGEN2K_DEFAULT_COND,
            audio_model=None,
            upsample_settings=None, cache_location="temp", tone_lock=WT_TONE_DEFAULT,
            upsample_steps=UPSAMPLE_STEPS[0], upsample_sharpness=_tu.SHARPNESS, extend_video_file="",
            face_pass="auto", derope="off", sound_draft="off",
            unique_id=None):
        # Every argument, as called: the hand_tie previs-first pass re-runs this
        # same call with dry_run=previs before any hop renders.
        _run_args = {k: v for k, v in locals().items() if k != "self"}
        # Dev-only A/B lever overrides (levers.py): shipped values unless the local
        # htc_levers.json says otherwise, re-read every run.
        try:
            import sys as _sys
            from . import levers as _levers
            if _levers.apply({"h3_ref_chain": _sys.modules[__name__], "latents": _latents,
                              "refmod": _refmod, "cond_store": _cond_store}):
                print(f"[{TAG}] lever override active: latents.CARRY_* is not in the hop "
                      "key; A/B with cache_hops off", flush=True)
        except Exception as _le:  # noqa: BLE001 -- an override never stops a run
            print(f"[{TAG}] lever override skipped ({_le!r})", flush=True)
        _vit_st = (_vit_cache.install(clip) if VIT_CACHE
                   else getattr(_vit_cache._find(clip), "_htc_vit_cache", None))
        _vit_cache.reset(_vit_st, on=VIT_CACHE)
        _wt_set_tone(tone_lock)   # before any take key is made: the key names the setting
        if str(pin_mech) == "windowed":   # sand_tie's name until 11-02; saved graphs keep it
            pin_mech = "sand_tie"
        if str(pin_mech) in ("hand_tie", "hand_tie_mc"):
            # Retired 12-02 (user). The options stay in the schema so saved graphs
            # still validate; they render as auto (Motion-Context when installed).
            print(f"[{TAG}] pin_mech={pin_mech} is retired; rendering as auto", flush=True)
            pin_mech = "auto"
            if str(dry_run) == "previs":
                print(f"[{TAG}] dry_run=previs belonged to hand-tie; running as a dry run",
                      flush=True)
                dry_run = "on"
        # First thing, before a single model is touched: hand the writer's VRAM
        # back. The plan writer stays resident between plans now, which is the
        # right trade everywhere except here -- a 27B and an H3 render do not
        # share a card, and "write a plan, then queue" would OOM in a way that
        # reads as this node's fault.
        #
        # This BLOCKS, deliberately. `run()` is the execution worker thread, not
        # the aiohttp event loop that `llm.py`'s no-blocking rule protects, and
        # the render is precisely what the VRAM is being freed for. Costs
        # nothing when the writer was never configured or nothing is resident,
        # which is almost every render; see `llm.free_for_render`.
        try:
            from . import llm as _llm
            _llm.free_for_render()
        except Exception as _le:  # noqa: BLE001
            print(f"[{TAG}] writer unload skipped ({_le!r})", flush=True)

        dry = str(dry_run) == "on"
        ref_vae = _EncodeCache(vae) if vae is not None else None
        ref_audio_vae = _EncodeCache(audio_vae) if audio_vae is not None else None
        # SWAP is not a chain, and not a mode of one. A non-empty `swap_script`
        # replaces the plan outright: one hop, no pin, no continuation.
        #
        # The gate is re-run HERE, not only where the tab wrote the script, and
        # that is the whole point. `is_full_h3_prompt` is a substring test, so a
        # block missing `subject_definitions:` makes the register's own identity
        # prose get prepended over the swap -- the clip's person, in words, on
        # top of the contract meant to replace them -- and nothing raises. A
        # hand-edited script, a workflow saved by an older build, or any queue
        # that never touched the tab's Write button arrives with no gate run at
        # all. So this is a HARD REFUSAL: a swap that cannot be checked does
        # not render.
        swap = str(swap_script or "").strip()
        if swap:
            from . import planner as _swappl
            # Count the people first: with the default of one, a two-person
            # swap's "they" became <Subject 1> and Subject 2 lost its lines.
            _swap_n = len(set(re.findall(r"<Subject\s*(\d+)\s*>", swap))) or 1
            swap = _swappl.scrub_swap_negations(
                _swappl.scrub_swap_pronouns(swap, subject_count=_swap_n),
                aggressive=True,
            )
            try:
                _errs, _ = _swappl.swap_contract_errors(swap, shape_only=True)
            except Exception as _ge:
                _errs = ["the SWAP gate could not run: %s" % (_ge,)]
            if _errs:
                raise ValueError(
                    f"{TAG}: swap_script did not pass SWAP's gate, so it will "
                    "not render.\n  - " + "\n  - ".join(_errs)
                    + "\n\nWrite it from the SWAP tab, or fix the lines above.")
            print(f"[{TAG}] swap: gate passed, ONE hop from swap_script",
                  flush=True)
        # pin_mech=hand_tie: render each section's previs, output it, render no
        # hop. Everything a hop is, the previs is too, so this is the cheap look
        # at the one generate the whole section is tied to (chain_00135's previs
        # split between two kitchens and every hop followed it).
        ht_mc = (str(pin_mech) in ("hand_tie", "hand_tie_mc")) and not swap
        if str(pin_mech) == "hand_tie_mc" and not swap:
            pin_mech = "hand_tie"
        previs_only = str(dry_run) == "previs"
        if previs_only and str(pin_mech) != "hand_tie":
            raise ValueError(
                f"{TAG}: dry_run=previs needs pin_mech=hand_tie: only hand-tie "
                "renders a previs.")
        draft = str(quality) == "draft"
        want_sheet = str(contact_sheet) == "on" or dry
        if draft:
            # Both of these are already in the cache key, so a draft cannot
            # collide with the final it is standing in for.
            resolution, steps = DRAFT_RESOLUTION, min(int(steps), DRAFT_STEPS)
            print(f"[{TAG}] draft: {DRAFT_RESOLUTION}, {steps} steps", flush=True)
        width, height = _canvas(resolution, aspect)
        # Nothing downstream checks this. Core takes the generation canvas on
        # trust and floor-divides it by 16 for the latent, so an off-grid size
        # does not raise -- it renders a smaller frame than `master_imgs` is
        # allocated for and the mismatch surfaces later as a shape error with no
        # obvious cause. Fail here, where the size and its two inputs are known.
        if width % CANVAS_MULTIPLE or height % CANVAS_MULTIPLE:
            raise ValueError(
                f"canvas {width}x{height} from resolution={resolution!r} "
                f"aspect={aspect!r} is not a multiple of {CANVAS_MULTIPLE}; "
                "H3 cannot render it.")
        print(f"[{TAG}] canvas {width}x{height} "
              f"({width * height / 1e6:.2f} MP, {width / height:.3f}:1) "
              f"from {resolution} {aspect}", flush=True)
        length = align_frame_count(_duration_frames(duration))
        overlap_n = _overlap_frames(overlap)

        # SWAP replaces the plan wholesale. One shot, one hop, `verbatim`: a swap is
        # a single generate, and letting the chain read it as hop 1 of N would
        # start a chain underneath it.
        _swap_pins = []
        if swap:
            _swap_pins = _parse_swap_pins(swap, swap_refs)
            # `refs` is the WHITELIST of plates the hop rides, and it is load
            # bearing in BOTH directions, so the three states are distinct:
            #
            #   ""       -> None. `shot.get("refs")` is None, the hop falls to
            #               the register default and every wired picture rides.
            #               This is the SAFE default: an identity swap needs its
            #               identity on the hop.
            #   "[]"     -> []. This hop rides NO plate. keep_person needs it,
            #               or the identity rides and the face comes back --
            #               the exact failure `refs: []` existed to prevent.
            #   "a, b"   -> ["a", "b"]. The explicit whitelist.
            #
            # The first version read empty as "no plates", which is the one
            # reading that breaks a swap outright: a hand-typed swap, or any
            # tab that had not yet written swap_refs, rode nothing and rendered
            # with no identity at all. Empty now means the register default.
            _raw = str(swap_refs or "").split("|", 1)[0].strip()
            if _raw == "[]":
                _sr = []
            elif _raw:
                _sr = [t.strip().lstrip("@") for t in _raw.split(",") if t.strip()]
            else:
                _sr = None
            shots = [_plan._norm_shot({"id": "swap", "beat": swap, "refs": _sr}, 0)]
            hop_script = "verbatim"
            chains = 1
            shot_plan = ""
            render_from = 0
            render_through = 0
            print(f"[{TAG}] swap: one hop from swap_script ({len(swap)} chars), "
                  + ("plates (none)" if _sr == []
                     else ("plates " + ", ".join(_sr) if _sr
                           else "plates (register default)"))
                  + (f", pins {_swap_pins}" if _swap_pins else "")
                  + ", shot_plan ignored",
                  flush=True)

        # A shot plan is authoritative when present: its shot count is the hop
        # count, and every shot after the first is a beat, so `next` semantics
        # are the only correct reading of it.
        if not swap:
            shots = _plan.parse_plan(shot_plan)
        _wt_talk, _wt_joins = False, {}
        if shots:
            # The BRANCH still runs for a swap. It is what builds `blocks` and
            # `unique`; skipping it for a swap left both undefined and the
            # render died on a NameError rather than on a real fault. Only the
            # `next` rewrite is skipped -- a swap brings its own single shot and
            # `verbatim` is already the correct reading of one hop.
            if not swap and str(hop_script) != "next":
                print(f"[{TAG}] shot_plan present -> hop_script=next", flush=True)
                hop_script = "next"
            if int(chains) != len(shots):
                print(f"[{TAG}] shot_plan has {len(shots)} shot(s); "
                      f"chains={chains} ignored", flush=True)
            # The place-handoff check needs to know which tags are places,
            # which only the ref plan says. Parsed defensively here: the
            # authoritative parse (and its error) is still the one below, so a
            # malformed ref_plan fails in the same place it always did.
            try:
                _rp_for_check = _refs.parse_ref_plan(ref_plan)
            except Exception:
                _rp_for_check = None
            blocks = _plan.compile_blocks(shots, establish, _rp_for_check)
            if str(extend_video_file or "").strip() and not swap and shots and blocks:
                # Extend hop 1 is a continuation: drop `establish` and treat it
                # as hop_index=1 so it never opens a fresh Ref2VA scene.
                blocks[0] = _d.compile_shot(shots[0], 1, None)
            if swap:
                blocks = [swap]
            if str(pin_mech) == "hand_tie" and not swap and (len(shots) > 1 or previs_only):
                # Every hop is tied to the previs, not to the hop before it, so
                # every hop is a start: its own refs, its own subject prose, no
                # continuation airlock and no `join` sentence.
                # `and not swap`: a swap is one hop with no section behind it, so
                # the previs machinery has nothing to tie to.
                # Each hop's own line is placed after its head window (time_lines),
                # before a crossing line is split across the join (split_crossing).
                # A voice in a beat's sound sentence is left out (quiet_sounds).
                _tl_frames = [align_frame_count(_duration_frames((s or {}).get("duration") or duration))
                              for s in shots]
                blocks = [_d.compile_shot(s, 0, establish)
                          for s in _ht.split_crossing(_ht.time_lines(
                              _ht.open_lips(_ht.quiet_sounds(shots)), hop_frames=_tl_frames,
                              # ht_seam_fix v2: the line starts after the carried
                              # 0.92 s overlap with margin (v1 drafts spoke at 0 s).
                              start_s=(_ht.SEAMFIX_LINE_START_S
                                       if str(ht_seam_fix or "off") == "on"
                                       else _ht.LINE_START_S)))]
                for _w in _ht.crossing_lints(shots):
                    print(f"[{TAG}] note: {_w}", flush=True)
            if str(pin_mech) == "sand_tie" and not swap and WT_TAKE_SHOT and len(shots) > 1:
                # take = shot: every window of a take gets the take's shot layer word for
                # word and its slice of ONE action timeline (take.py); every window is
                # assembled as a start, so none is told it continues or begins anew.
                _tl_frames = [align_frame_count(_duration_frames((s or {}).get("duration") or duration))
                              for s in shots]
                # speech runs through the joins, unless the voice is given (song, lock)
                _wt_talk = (not str(master_audio_file or "").strip()
                            and str(dialogue_lock or "off") == "off")
                blocks = [_d.compile_shot(s, 0, establish) for s in _take.compile_take(
                    shots, _tl_frames, overlap_n, FPS,
                    talk=_wt_talk, joins=_wt_joins,
                past=_take.FLOW_PAST_S if _wt_talk and _hear.available() else 0.0,
                    log=lambda m: print(f"[{TAG}] {m}", flush=True))]
            unique = len(shots)
            print(f"[{TAG}] shot plan:\n" + _plan.describe(shots), flush=True)
            for i, sh in enumerate(shots):
                if (i > 0 or str(extend_video_file or "").strip()) and _d.is_full_h3_prompt((sh or {}).get("beat")):
                    print(
                        f"[{TAG}] hop {i + 1}: full H3 prompt flattened to a "
                        "continuation beat (a complete Ref2VA block on hop 2+ "
                        "starts a new scene)",
                        flush=True,
                    )
        else:
            shots = [None] * int(chains)
            blocks, unique = _expand_shots(
                _parse_shots(prompt), int(chains), hop_script=str(hop_script))
        n = len(blocks)
        if not swap and not any(shots) and not previs_only and str(pin_mech) in ("hand_tie", "hand_tie_mc"):
            print(f"[{TAG}] Simple mode (no shot_plan): pin_mech={pin_mech} -> auto", flush=True)
            pin_mech = "auto"
            ht_mc = False

        # Extend mode (Phase B): the chain continues an existing clip, so hop 1 is
        # a continuation of its tail. The mechanism must be the latent Motion-Context
        # pin; nothing that replaces, repaints or re-anchors the chain may ride along.
        extend_on = bool(str(extend_video_file or "").strip())
        if extend_on:
            if swap:
                raise ValueError(
                    f"{TAG}: extend_video_file is set but swap_script replaces the plan. "
                    "Clear swap_script (SWAP tab) to extend a clip.")
            if str(pin_mech) not in ("auto", "motion_context"):
                raise ValueError(
                    f"{TAG}: extend needs pin_mech=motion_context (or auto); got {pin_mech!r}. "
                    "Set pin_mech to motion_context in RUN.")
            if str(pin_renorm) != "off" or float(pin_noise or 0) > 0:
                raise ValueError(
                    f"{TAG}: extend does not support pin_renorm/pin_noise. "
                    "Set pin_renorm=off and pin_noise=0 in RUN.")
            if str(tone_compensate) != "off":
                raise ValueError(
                    f"{TAG}: extend v1 does not support tone_compensate={tone_compensate!r}. "
                    "Set tone_compensate=off in RUN.")
            if str(last_frame_guide) == "still":
                raise ValueError(
                    f"{TAG}: extend ignores the start image, so last_frame_guide=still has "
                    "nothing to pin. Set last_frame_guide=off in RUN.")
            if shots and isinstance(shots[0], dict) and str(shots[0].get("anchor") or "") == "restart":
                raise ValueError(
                    f"{TAG}: extend: shot 1 cannot be anchor=restart -- it would throw the clip "
                    "away. Remove the anchor; hop 1 continues the clip.")
            if str(start_image_file or "").strip():
                print(f"[{TAG}] extend: start_image_file ignored -- the clip's tail is hop 1's anchor",
                      flush=True)

        # render_through truncates the RENDER, never the plan: the shots that
        # survive keep their own indices, seeds and cache keys, so extending the
        # stop point later re-uses every hop already on disk instead of
        # renumbering them into fresh misses.
        stop_at = int(render_through or 0)
        # render_from is the other end of the same range, and unlike
        # render_through it truncates nothing at all: the hops before it still
        # run through the loop, they just have to come out of the cache instead
        # of the sampler. Validated against the store further down, once there
        # is a store to validate against.
        start_at = int(render_from or 0)
        # An impossible range is refused BEFORE anything is announced. Both
        # halves of that matter. Against the original `render_through`, because
        # `n` is truncated to it below and testing against the truncated value
        # reports an inverted range as "past the end of the plan" and then
        # renders everything. And before the print below, because that print
        # says "rendering hops 1-2" -- which was the last thing in the log
        # ahead of a refusal to render anything at all.
        if start_at > 1 and 0 < stop_at < start_at:
            raise ValueError(
                f"{TAG}: render_from={start_at} is past "
                f"render_through={stop_at}, so the range is empty. "
                "render_through is the LAST hop to render, not a count.")

        # Hand-tie previs plan (2026-10-14): the previs is planned, built and
        # keyed from the FULL plan, so render_through/render_from never change a
        # section's previs (length, canvas, windows, seed) and a solo re-render
        # reuses the cached previs instead of building a shorter one.
        _shots_full = list(shots)
        if 0 < stop_at < n:
            print(f"[{TAG}] render_through={stop_at}: rendering hops 1-{stop_at} "
                  f"of {n}; the rest of the plan is untouched", flush=True)
            blocks = blocks[:stop_at]
            shots = shots[:stop_at]
            n = stop_at
        elif stop_at > n:
            print(f"[{TAG}] render_through={stop_at} is past the end of a "
                  f"{n}-hop plan; rendering all of it", flush=True)

        if start_at > n:
            print(f"[{TAG}] render_from={start_at} is past the end of a "
                  f"{n}-hop plan; starting at hop 1", flush=True)
            start_at = 0
        replay_before = max(0, start_at - 1)
        if replay_before:
            # Checked here rather than beside the hop store, which is built much
            # further down -- after the master tensor, which at 8 x 15 s and
            # 1280x736 is ~31 GB. A misconfigured range must not cost that
            # allocation before it is told it is misconfigured.
            if dry:
                raise ValueError(
                    f"{TAG}: render_from={start_at} needs the hop cache, and a "
                    "dry run never touches it. Use render_through to limit what "
                    "a dry run compiles.")
            if str(cache_hops) != "on":
                raise ValueError(
                    f"{TAG}: render_from={start_at} replays hops 1-"
                    f"{replay_before} from the hop cache, so cache_hops must be "
                    "on. With it off there is nothing to replay from, and the "
                    f"join into hop {start_at} would be invented rather than "
                    "continued.")
            print(f"[{TAG}] render_from={start_at}: hops 1-{replay_before} come "
                  f"from the cache, {start_at}-{n} render", flush=True)

        # Per-shot duration overrides, validated up front so a bad value fails
        # before any sampling happens rather than three hops in.
        lengths = []
        for i, sh in enumerate(shots):
            dur = (sh or {}).get("duration") if sh else None
            if dur and str(dur) not in DURATION_FRAMES:
                raise ValueError(
                    f"{TAG}: shot {i + 1}: duration '{dur}' is not valid. "
                    f"Use one of: {', '.join(DURATION_FRAMES)}"
                )
            lengths.append(align_frame_count(_duration_frames(dur or duration)))
        _lengths_full = list(lengths)
        for sh in _shots_full[len(shots):]:
            # The hops past render_through: only their length, for the previs plan.
            dur = (sh or {}).get("duration") if sh else None
            _lengths_full.append(align_frame_count(_duration_frames(
                (dur if dur and str(dur) in DURATION_FRAMES else None) or duration)))
        if str(hop_script) == "next":
            for i, sh in enumerate(shots):
                if i == 0:
                    continue
                join = ((sh or {}).get("directives") or {}).get("join")
                dur = ((sh or {}).get("duration") if sh else None) or duration
                if join == "continuous" and str(dur) == "5 s":
                    print(
                        f"[{TAG}] note: shot {i + 1} is join=continuous at 5 s "
                        "(124f). That budget drops the airlock; 8 s / 15 s is "
                        "the join-validation canvas. A lucky seed can still "
                        "join at 5 s.",
                        flush=True,
                    )
        try:
            _rp_for_refs = _refs.parse_ref_plan(ref_plan)
        except Exception:
            _rp_for_refs = None
        if shots:
            if isinstance(shots[0], dict) and str(shots[0].get("anchor") or "") == "restart":
                shots[0] = dict(shots[0], anchor="")
            _reg = [r for r in ((_rp_for_refs or {}).get("refs") or [])
                    if isinstance(r, dict) and r.get("tag") and r.get("file")]
            if _reg and not str(start_image_file or "").strip():
                for _si in range(1, len(shots)):
                    _sh = shots[_si]
                    if (isinstance(_sh, dict)
                            and str(_sh.get("anchor") or "") == "restart"
                            and _sh.get("refs") is None):
                        # The refs scheduled on THIS hop (plus unscheduled ones),
                        # as on any chain start. Handing a restart every tag
                        # ignored `shots`: an MV with one plate per outfit put
                        # all four outfits on every cut, and a white-suit face
                        # surfaced mid-hop in a black-shirt section (2026-10-18).
                        # Every tag only when nothing is scheduled here.
                        _on = _refs.active_refs(_reg, _si, {r["slot"] for r in _reg})
                        shots[_si] = dict(_sh, refs=[r["tag"] for r in (_on or _reg)])
        _validate_anchors(shots, start_image_file)
        _validate_last_frame_guide(last_frame_guide, start_image_file)
        if _rp_for_refs is not None:
            _plan.validate_shot_refs(shots, _rp_for_refs.get("refs"))
        # Same rule, same reason: checked on the queue, by filename, before any
        # media is loaded. A chain that cannot reach its anchor should say so in
        # a second rather than nine hops later.
        if (str(tone_compensate) in ("anchor", _tone.CARRY_MODE) and float(tone_anchor) > 0.0
                and str(tone_anchor_ref) == "still"
                and not str(start_image_file or "").strip()):
            raise ValueError(
                f"{TAG}: tone_anchor_ref=still but no start image is set. That "
                "mode holds the chain on the photograph's colour and contrast; "
                "without one there is nothing to hold. Set start_image_file in "
                "MEDIA, or use tone_anchor_ref=hop1.")
        # pin_mech=motion_context: both chain-wide preconditions checked before
        # any sampling, so a forced setting fails on the queue rather than three
        # hops in. The per-hop one (no sampler latent) cannot be known here and
        # is raised by _pin_mech_for at the hop it affects.
        if str(pin_mech) == "hand_tie" and not swap:
            _ht_one_hop = len(lengths) <= 1 and not previs_only
            if not any(shots) and not _ht_one_hop:
                raise ValueError(
                    f"{TAG}: pin_mech=hand_tie needs a shot plan: its previs is "
                    "compiled from the shots (their beats, or `moment` where set). "
                    "Switch the editor to Shots, or use pin_mech=auto.")
            # master_audio_file (10-26): every hop's sound is the song, locked as on
            # motion_context; the previs is silent except for the song at its
            # windows, which tie picture only (hand_tie.song_windows).
            _ht_errors = _ht.settings_errors(
                _ht.WINDOW if _ht_one_hop else overlap_n,
                "off" if _ht_one_hop else last_frame_guide,
                shots, lengths,
            )
            if _ht_errors:
                raise ValueError(f"{TAG}: " + " ".join(_ht_errors))
        if str(pin_mech) == "motion_context" and not swap and len(lengths) > 1:
            if _motion_context_cls() is None:
                raise ValueError(
                    f"{TAG}: pin_mech=motion_context but ComfyUI-H3-Motion-Context "
                    "is not installed. Install it, or use pin_mech=auto for the "
                    "AddGuide pixel pin."
                )
            if str(overlap_n) not in MC_CONTEXT_LENGTHS:
                raise ValueError(
                    f"{TAG}: pin_mech=motion_context but overlap {overlap} "
                    f"({overlap_n} frames) has no Motion-Context context_length. "
                    f"It accepts {', '.join(sorted(MC_CONTEXT_LENGTHS, key=int))} "
                    "frames; pick an overlap with one of those, or use pin_mech=auto."
                )
        for i, ln in enumerate(lengths):
            if overlap_n >= ln:
                raise ValueError(
                    f"{TAG}: shot {i + 1}: overlap {overlap} ({overlap_n} frames) must "
                    f"be smaller than duration ({ln} frames)"
                )
        # The three singles first, so a name that does not resolve is reported
        # before anything expensive starts. Each returns exactly what the socket
        # it replaced delivered, so everything downstream is unchanged.
        start_image = _media.load_image(start_image_file) if start_image_file else None
        # max_frames: core truncates a reference clip to the hop's frame count
        # (`frames[:frame_count]` in nodes_minimax_h3.py) AFTER decoding all of
        # it, so a 60 s plate on a 10 s hop decodes 1440 frames to use 243. The
        # longest hop is the upper bound -- never the shortest, or a clip would
        # be cut before core had the chance not to need it.
        reference_video = (_media.load_video(
            reference_video_file,
            max_frames=max(lengths) if lengths else length,
            start=float(reference_video_start_s), end=float(reference_video_end_s),
            size=reference_video_size or _media.DEFAULT_VIDEO_SIZE)
            if reference_video_file else None)
        # A SWAP renders the clip frame for frame. A clip shorter than the hop
        # used to be ping-ponged (played back reversed) up to the hop length,
        # silently: the swap then walked backwards. The hop is cut to the
        # longest valid length the clip covers instead, and says so.
        if swap and reference_video is not None and lengths:
            _swap_len = _swap_clip_length(int(reference_video.shape[0]), lengths[0])
            if _swap_len != lengths[0]:
                print(f"[{TAG}] swap: clip has {int(reference_video.shape[0])} frames "
                      f"(at 24 fps) for a {lengths[0]}-frame hop; the hop is cut to "
                      f"{_swap_len} frames instead of playing the clip back reversed",
                      flush=True)
                lengths[0] = _swap_len
                if _lengths_full:
                    _lengths_full[0] = _swap_len
        if swap and reference_video is not None and not dry and SWAP_BG_MASK:
            _bg_mode, _bg_tag = _swap_bg_mode(swap)
            if _bg_mode != "keep":
                _bg_plate = None
                if _bg_mode == "picture":
                    _row = next((r for r in (_refs.parse_ref_plan(ref_plan).get("refs") or [])
                                 if str(r.get("tag") or "").lstrip("@") == _bg_tag), None)
                    _bg_plate = (_media.load_image(str(_row.get("file")))
                                 if _row and _row.get("file") else None)
                    if _bg_plate is None:
                        raise ValueError(f"{TAG}: swap bg: picture @{_bg_tag} is not a "
                                         "picture on the ref plan")
                _n_bg = min(int(reference_video.shape[0]), int(lengths[0]) if lengths else 10 ** 9)
                _masks = _swap_bg_masks(reference_video[:_n_bg])
                reference_video = _swap_bg_apply(reference_video[:_n_bg], _masks, _bg_mode, _bg_plate)
                print(f"[{TAG}] swap: background {_bg_mode}"
                      + (f" (@{_bg_tag})" if _bg_tag else "")
                      + f": people cut from {_n_bg} source frame(s) ({SWAP_BG_BACKEND}), "
                      f"mean coverage {float(_masks.mean()):.2f}", flush=True)
        voice = (_media.load_voice(voice_file, start=float(voice_start_s),
                                   end=float(voice_end_s))[0]
                 if voice_file else None)
        # Empty string is off. The lock is not entered, the cache key does
        # not grow a new field, delivered audio stays generated. That is
        # the byte-identical claim.
        _master_drv = (str(dialogue_audio_file or "").strip()
                       if str(dialogue_lock or "off") == "off" else "")
        locked = (_with_master_audio_driver(
                      _prepare_master_audio(master_audio_file, master_audio_start_s),
                      _master_drv)
                  if str(master_audio_file or "").strip() else None)

        # Slots 2 and 3. All three decode at the same reference_video_size --
        # it is an area budget for the decode, not a per-clip creative choice,
        # and three of them is already three times the RAM.
        def _more_video(fname, t0, t1):
            return (_media.load_video(
                fname, max_frames=max(lengths) if lengths else length,
                start=float(t0), end=float(t1),
                size=reference_video_size or _media.DEFAULT_VIDEO_SIZE)
                if fname else None)

        def _more_voice(fname, t0, t1):
            return (_media.load_voice(fname, start=float(t0), end=float(t1))[0]
                    if fname else None)

        reference_video_2 = _more_video(reference_video_2_file,
                                        reference_video_2_start_s, reference_video_2_end_s)
        reference_video_3 = _more_video(reference_video_3_file,
                                        reference_video_3_start_s, reference_video_3_end_s)
        voice_2 = _more_voice(voice_2_file, voice_2_start_s, voice_2_end_s)
        voice_3 = _more_voice(voice_3_file, voice_3_start_s, voice_3_end_s)

        # Each clip's own soundtrack, paired to the same ordinal. Core takes
        # ref_video_audios beside ref_videos and this pack never passed them,
        # so a reference clip reached the model silent even when the file had
        # sound. Trimmed to the same window as its picture.
        def _clip_audio(fname, t0, t1):
            if not fname:
                return None
            try:
                return _media.load_audio(fname, start=float(t0), end=float(t1),
                                         kinds=("audio", "video"))
            except Exception as e:  # noqa: BLE001 -- a silent clip is not a failure
                print(f"[{TAG}] reference clip {fname}: no usable audio track "
                      f"({e!r}); passing it silent", flush=True)
                return None

        _vid_slots = [
            (reference_video, _clip_audio(reference_video_file,
                                          reference_video_start_s, reference_video_end_s)),
            (reference_video_2, _clip_audio(reference_video_2_file,
                                            reference_video_2_start_s, reference_video_2_end_s)),
            (reference_video_3, _clip_audio(reference_video_3_file,
                                            reference_video_3_start_s, reference_video_3_end_s)),
        ]
        for _name, _got in (("reference_video_2", reference_video_2_file and reference_video_2 is None),
                            ("reference_video_3", reference_video_3_file and reference_video_3 is None),
                            ("voice_2", voice_2_file and voice_2 is None),
                            ("voice_3", voice_3_file and voice_3 is None),
                            ("start_image", start_image_file and start_image is None),
                            ("reference_video", reference_video_file and reference_video is None),
                            ("voice", voice_file and voice is None),
                            ("soundtrack", soundtrack_file
                             and _media.resolve(soundtrack_file, kinds={"audio"}) is None)):
            if _got:
                print(f"[{TAG}] note: {_name} file could not be read; continuing "
                      f"without it", flush=True)

        ref_plan_obj = _refs.parse_ref_plan(ref_plan, check_load=not bool(swap))
        ref_plan_refs = ref_plan_obj["refs"]
        ref_subjects = ref_plan_obj["subjects"]
        # Derived slot -> tensor. The register still needs to know which picture
        # a @tag is pinned to; the slot is now the ref's position in the rail
        # rather than a socket number, and _collect_ref_images below dense-packs
        # and throws it away.
        slot_images = {}
        slot_videos = {}
        _qv.reset()
        # id(presentation tensor) -> stored DiT block. Built once per run.
        # The hop that cites the row is the only one that receives either.
        refmod_image_blocks = {}
        refmod_video_blocks = {}
        refmod_audio_blocks = {}
        if ref_vae is not None:
            ref_vae._refmod_mode = "vis"
            ref_vae._refmod_img_ids = refmod_image_blocks
            ref_vae._refmod_vid_ids = refmod_video_blocks
        if ref_audio_vae is not None:
            ref_audio_vae._refmod_mode = "aud"
            ref_audio_vae._refmod_aud_ids = refmod_audio_blocks
        refmod_row_entries = {}
        refmod_dummy_voices = {}
        refmod_any_step_curve = False
        _refmod_hop_cache = {}
        for _r in ref_plan_refs:
            if not _r["file"]:
                continue
            if _r.get("source") == "refmod":
                _has_shot_pos = any(float(_v or 0.0) > 0.0 for _v in (_r.get("shot_strengths") or {}).values())
                if float(_r.get("strength") or 0.0) <= 0.0 and not _has_shot_pos:
                    raise ValueError(
                        f"[{TAG}] @{_r['tag']} has strength 0, which drops the "
                        f"RefMod. Remove the row, or set a strength above 0.")
                _loaded_list = _refmod.load_bundle_visuals(
                    _r["file"], members_filter=_r.get("members"))
                if not _loaded_list:
                    continue
                _audio_lat = _refmod.load_audio_latent(_r["file"])
                _all_vid = all(_x["kind"] == "video" for _x in _loaded_list)
                _r["kind"] = "video" if _all_vid else "image"
                _r["latent_digest"] = "|".join(_x["digest"] for _x in _loaded_list)
                _looks_digests = [_x.get("looks_digest") for _x in _loaded_list if _x.get("looks_digest")]
                _r["looks_digest"] = "|".join(_looks_digests) if _looks_digests else None
                _eff_sc = _refmod.norm_step_curve(_r.get("step_curve") or "full")
                if _eff_sc == "full":
                    # a third-party RefMod's (direction, shape, value) curve rides as is
                    _eff_sc = _refmod.norm_step_curve(
                        _loaded_list[0].get("default_step_curve") or "full")
                _r["step_curve"] = _eff_sc
                if _eff_sc != "full":
                    refmod_any_step_curve = True
                _inherited = _refmod.stored_voice(_r["file"])
                if not _r.get("voice") and _inherited:
                    _r["voice"] = _inherited["file"]
                    if not (_r.get("voice_start") or _r.get("voice_end")):
                        _r["voice_start"] = _inherited["start"]
                        _r["voice_end"] = _inherited["end"]
                    print(f"[{TAG}] @{_r['tag']}: voice {_inherited['file']} "
                          f"from the RefMod", flush=True)
                _items_data = []
                _total_pics = 0
                _total_vids = 0
                _total_toks = 0
                _kept_looks_total = 0
                _n_vis_mems = sum(1 for _x in _loaded_list if _x["kind"] == "image")
                _auto_qwen_mp = (max(0.38, min(0.85, 2.2 / _n_vis_mems))
                                 if _n_vis_mems >= 2 else 0.0)
                _applied_qwen_cap = 0.0
                for _item in _loaded_list:
                    _looks = _item.get("looks")
                    if _looks is not None and _item["kind"] == "video":
                        _looks = _qv.cap_refmod_looks(_looks, max_frames=4)
                    if _looks is not None:
                        _row_qmp = float(_r.get("qwen_mp") or 0.0)
                        _row_mp = float(_r.get("mp") or 0.0)
                        if _row_qmp > 0.0:
                            _cap_target = _row_qmp
                        elif _row_mp > 0.0 and _auto_qwen_mp > 0.0:
                            _cap_target = min(_row_mp, _auto_qwen_mp)
                            _applied_qwen_cap = _cap_target
                        elif _row_mp > 0.0:
                            _cap_target = _row_mp
                        else:
                            _cap_target = _auto_qwen_mp
                            if _auto_qwen_mp > 0.0:
                                _applied_qwen_cap = _auto_qwen_mp
                    else:
                        _cap_target = float(_r.get("mp") or 0.0)
                    _pixels = _refmod.presentation_pixels(
                        vae, _item["latent"], _cap_target,
                        looks=_looks, kind=_item["kind"])
                    if _item["kind"] == "image":
                        _pixels = _pixels[:1]
                        _total_pics += 1
                    else:
                        if int(_pixels.shape[0]) < 5:
                            raise ValueError(
                                f"[{TAG}] @{_r['tag']} decodes to "
                                f"{int(_pixels.shape[0])} frames. A video reference "
                                f"needs at least 5. Re-extract it with more latent "
                                f"frames, or save it as an image mod.")
                        _total_vids += 1
                    _total_toks += int(_item["tokens"])
                    if _looks is not None:
                        _kept_looks_total += int(_looks.shape[0])
                    _items_data.append({"loaded": _item, "pixels": _pixels})
                _r["picture_count"] = max(1, _total_pics) if _r["kind"] != "video" else 0
                _r["video_count"] = _total_vids
                refmod_row_entries[_r["slot"]] = {
                    "items": _items_data,
                    "audio": _audio_lat,
                    "step_curve": _eff_sc,
                }
                if _items_data[0]["loaded"]["kind"] == "image":
                    slot_images[_r["slot"]] = _items_data[0]["pixels"]
                    # The row's qwen_mp is the author's word on what Qwen
                    # sees; Core's copy under ref_image_size=match is the
                    # render's area (a 1 MP setting came out ~0.3 MP at 512p).
                    if float(_r.get("qwen_mp") or 0.0) > 0.0:
                        _qv.register_view(slot_images[_r["slot"]],
                                          _items_data[0]["pixels"], tag=_r["tag"])
                else:
                    slot_videos[_r["slot"]] = _items_data[0]["pixels"]
                _row_vfile = os.path.basename(str(_r.get("voice") or "").strip()).lower()
                _lat_vfile = os.path.basename(str((_audio_lat or {}).get("name") or "").strip()).lower()
                _inh_vfile = os.path.basename(str((_inherited or {}).get("file") or "").strip()).lower()
                _voice_matches_latent = (
                    _audio_lat is not None
                    and (
                        not _row_vfile
                        or (
                            _lat_vfile
                            and _row_vfile == _lat_vfile
                            and abs(float(_r.get("voice_start") or 0.0) - float((_inherited or {}).get("start") or 0.0)) < 1e-3
                            and abs(float(_r.get("voice_end") or 0.0) - float((_inherited or {}).get("end") or 0.0)) < 1e-3
                            and (not _inh_vfile or _row_vfile == _inh_vfile)
                        )
                    )
                )
                if _voice_matches_latent:
                    _dummy_wav = {"waveform": torch.zeros((1, 1, 3200), dtype=torch.float32), "sample_rate": 32000}
                    refmod_dummy_voices[_r["slot"]] = _dummy_wav
                    _r["audio_latent_digest"] = _audio_lat["digest"]
                    refmod_audio_blocks[id(_dummy_wav)] = _refmod.audio_block(
                        _audio_lat, strength=min(1.0, float(_r.get("strength") or 1.0)), step_curve=_eff_sc)
                    print(f"[{TAG}] @{_r['tag']}: using pre-encoded RefMod audio latent "
                          f"({_audio_lat['ref_audio_t']}f, skips AudioVAE)", flush=True)
                _view = (f"Qwen sees {_kept_looks_total} kept photo"
                         f"{'s' if _kept_looks_total != 1 else ''}"
                         + (f" ({_applied_qwen_cap:.2f} MP cap)" if _applied_qwen_cap > 0.0 else "")
                         if _kept_looks_total else
                         "Qwen sees a decode (no kept photos; rebuild to keep them)")
                _sc_note = f", curve={_eff_sc}" if _eff_sc != "full" else ""
                _mem_note = f", {len(_items_data)} members" if len(_items_data) > 1 else ""
                print(f"[{TAG}] @{_r['tag']}: RefMod {_r['kind']} "
                      f"{_total_toks} tokens, strength {_r['strength']:g}{_mem_note}{_sc_note}, "
                      f"{_view}", flush=True)
                continue
            _r["kind"] = "image"
            _im = _media.load_image(_r["file"], cap_mp=_r.get("mp") or 0.0)
            if _im is not None and _im.shape[0] > 0:
                slot_images[_r["slot"]] = _im[:1]
                # Qwen's own view of this row (qwen_view.py): sheets from the
                # original file, props small. The DiT copy above is untouched.
                _qv.register(slot_images[_r["slot"]], _r.get("retention"),
                             path=_media.resolve(_r["file"], kinds={"image"}),
                             render_area=int(width) * int(height), tag=_r["tag"],
                             qwen_mp=_r.get("qwen_mp") or 0.0)
        _wired_slots = set(slot_images) | set(slot_videos)

        # Every @tag, checked against the hop it is written on BEFORE hop 1
        # samples. resolve_tags fails a place/prop tag whose picture is off
        # that hop, but it runs per hop inside the loop -- so a stray @bedroom
        # in shot 2 surfaced only after hop 1 had rendered (2026-10-01). Same
        # routing as the loop: shot.refs wins, else the register default with
        # unscheduled refs off continuations under `next`. Person tags always
        # resolve (to a name or <Subject N>), so only the rest are checked.
        if ref_plan_refs:
            _person = _refs.subjects(ref_plan_refs)
            _declared = {r["tag"] for r in ref_plan_refs}
            _problems = []
            for _i, _blk in enumerate(blocks):
                _sh = shots[_i] if _i < len(shots) else None
                _sh = _sh or {}
                # same rule as hop_is_start in the loop: every hand_tie hop and every
                # window of a sand_tie take is assembled as a start (all its refs ride)
                _start = ((_i == 0 and not extend_on) or str(_sh.get("anchor") or "") == "restart"
                          or str(pin_mech) == "hand_tie"
                          or (str(pin_mech) == "sand_tie" and not swap and WT_TAKE_SHOT))
                if _sh.get("refs") is not None:
                    _on = _refs.select_for_shot(ref_plan_refs, _sh["refs"], _wired_slots)
                else:
                    _on = _refs.active_refs(ref_plan_refs, _i, _wired_slots)
                    if not _start and str(hop_script) == "next":
                        _on = [r for r in _on if r.get("shots") is not None]
                _here = {r["tag"] for r in _on}
                for _t in sorted(set(re.findall(r"@([A-Za-z0-9_]+)", str(_blk or "")))):
                    if _t in _person or _t in _here or _t not in _declared:
                        continue
                    _problems.append(f"shot {_i + 1}: @{_t}")
            if _problems:
                raise ValueError(
                    f"{TAG}: a place or prop tag is written on a hop its picture "
                    f"does not ride -- {', '.join(_problems)}. Write the place in "
                    f"plain words on that shot, or add the shot number to that "
                    f"reference's `shots` on the REFS tab. Nothing was rendered.")

        # Row voices. A second pass rather than a branch inside the loop
        # above, because the refmod arm returns early and a voice belongs to
        # both arms equally -- a face is a face whether it arrived as a still
        # or as a mod.
        slot_voices = dict(refmod_dummy_voices)
        for _r in ref_plan_refs:
            if _r["slot"] in refmod_dummy_voices:
                continue
            _vf = str(_r.get("voice") or "")
            if not _vf or (_r["slot"] not in _wired_slots and _r.get("file")):
                continue
            _wav, _vauto = _media.load_voice(
                _vf, start=float(_r.get("voice_start") or 0.0),
                end=float(_r.get("voice_end") or 0.0), kinds=("audio", "video"))
            if _wav is None:
                # Fatal, like a missing picture: a row voice is the thing
                # that says which face speaks, and rendering the chain with
                # it silently absent is the failure the register exists to
                # prevent.
                raise ValueError(
                    f"[{TAG}] @{_r['tag']} names voice '{_vf}' "
                    f"(ComfyUI/input/h3_refs), which could not be read. Drop "
                    f"the file onto that row, or clear the row's voice.")
            slot_voices[_r["slot"]] = _wav
            # The trimmed length, since that is what core encodes whole. The
            # hop key needs nothing new: it digests this waveform, so a
            # window moves the key and an untrimmed voice keeps its old one.
            _vsec = _wav["waveform"].shape[-1] / float(_wav["sample_rate"])
            _vwin = _refs.window_label(_r.get("voice_start"), _r.get("voice_end"))
            if _vwin:
                _vhow = f" {_vwin}"
            elif _vauto and _vsec >= _media.VOICE_DEFAULT_S - 0.05:
                _vhow = (f" (first {_media.VOICE_DEFAULT_S:g}s by default; "
                         f"trim the row's voice to choose another sentence)")
            else:
                _vhow = " (whole file)"
            print(f"[{TAG}] @{_r['tag']}: voice {_vsec:.1f}s{_vhow}", flush=True)
            if _vsec > _refs.VOICE_LONG_S:
                print(f"[{TAG}] WARNING: @{_r['tag']}'s voice runs {_vsec:.1f}s, "
                      f"past the {_refs.VOICE_LONG_S:g}s H3 reference clips are "
                      f"trained on. Core encodes it whole, and a hop whose "
                      f"lines run out replays it in the frames left over. "
                      f"Trim it to one clean sentence on the row's voice "
                      f"(or in the RefMod's voice slot).", flush=True)
        if ref_plan_refs:
            print(f"[{TAG}] reference register:", flush=True)
            print(_refs.describe(ref_plan_obj), flush=True)
            # A named picture that is not on disk stops the queue. Warning and
            # continuing renders the whole chain with that reference silently
            # inactive, which is the failure the register exists to prevent --
            # and the docs have always promised a stop here.
            _absent = _refs.missing_files(ref_plan_obj, _wired_slots)
            if _absent:
                _bits = []
                for _t, _f in _absent:
                    _row = next((r for r in ref_plan_refs if r["tag"] == _t), {})
                    _where = ("models/refmods" if _row.get("source") == "refmod"
                              else "ComfyUI/input/h3_refs")
                    _bits.append(f"@{_t} names '{_f}' ({_where})")
                raise ValueError(
                    f"[{TAG}] reference not found: " + "; ".join(_bits)
                    + ". Drop the file onto that row in the REFERENCES rail, or "
                      "clear the row to render without it.")
            _refs.check_kind_caps(
                [r for r in ref_plan_refs if r["slot"] in _wired_slots],
                media_videos=sum(1 for _v, _a in _vid_slots if _v is not None))

            _refs.check_audio_caps(
                [r for r in ref_plan_refs if r["slot"] in _wired_slots],
                media_voices=sum(1 for _v in (voice, voice_2, voice_3)
                                 if _v is not None))
            for _w in _refs.check(ref_plan_obj, _wired_slots):
                print(f"[{TAG}] note: {_w}", flush=True)
        ref_images = _collect_ref_images(slot_images)
        base_videos, base_video_audios = {}, {}
        for _v, _a in _vid_slots:
            if _v is None:
                continue
            _n = len(base_videos) + 1
            base_videos[f"ref_video_{_n}"] = _v
            if _a is not None:
                base_video_audios[f"ref_video_audio_{_n}"] = _a
        base_videos = base_videos or None
        base_video_audios = base_video_audios or None
        if base_videos and len(base_videos) > 1:
            print(f"[{TAG}] {len(base_videos)} reference clips"
                  + (f", {len(base_video_audios)} with sound" if base_video_audios else "")
                  , flush=True)
        # The author's clip is always <Video 1>: _attach_pin_to_qwen APPENDS the
        # pinned tail (`live_v = len(videos) + 1`), so unlike the stills nothing
        # shifts it. One line, built once, and empty unless the field is filled.
        refvid_line = (_refvid_cite(reference_video_desc, 1)
                       if reference_video is not None else "")
        if refvid_line:
            print(f"[{TAG}] reference clip described: {refvid_line}", flush=True)
        elif reference_video is not None:
            print(f"[{TAG}] note: a reference clip is wired but has no "
                  "description, so it goes to the encoder as <Video 1> with "
                  "nothing saying why. Fill reference_video_desc if the render "
                  "keeps drifting toward the clip.", flush=True)
        ref_audios = _dense_media("ref_audio_", [voice, voice_2, voice_3])
        if ref_audios and len(ref_audios) > 1:
            print(f"[{TAG}] {len(ref_audios)} voice references", flush=True)

        # Auto-load the Character Swap or Head Swap LoRA onto a cloned model for
        # this execution only when `swap` is active, before `_model_fingerprint`
        # hashes the patches into `chain_salt`.
        # The MODEL wire as it arrived: the upscale 2nd pass and the upsample
        # re-draw run on this, never on the Viggle Remake LoRA a swap adds.
        _model_pre_swap = model
        if swap and not dry:
            model = _swap_lora(model, swap)

        # Fingerprint the model as it arrives -- after whatever LoRA and
        # attention nodes are drawn upstream, before this node touches it.
        # Skipped on a dry run: it only feeds the hop cache key, and a dry run
        # writes no cache. Hashing patched weights is not free.
        if float(REF_AUDIO_ROPE_GAP or 0.0) > 0.0 and not dry:
            model = _voice_sep.attach_ref_audio_gap(model, float(REF_AUDIO_ROPE_GAP))
        model_fp = None if dry else _model_fingerprint(model)
        if swap and not dry and reference_video is not None and SWAP_VIDEO_FADE:
            model = _refmod.attach_ref_video_fade_wrapper(
                model, fade_start=SWAP_VIDEO_FADE[0], end_strength=SWAP_VIDEO_FADE[1])
            print(f"[{TAG}] swap: Reference Video Fade active (fade {SWAP_VIDEO_FADE[0]:g} -> "
                  f"{SWAP_VIDEO_FADE[1]:g} on <Video 1> V-rows)", flush=True)
        if not dry and refmod_any_step_curve:
            model = _refmod.attach_step_curve_wrapper(model)
            if _refmod.REFMOD_VROW_CURVE:
                model = _refmod.attach_ref_video_fade_wrapper(model, mode="curve")
                print(f"[{TAG}] RefMod step curves scale V rows (REFMOD_VROW_CURVE)", flush=True)
            print(f"[{TAG}] RefMod per-step denoising curve wrapper active", flush=True)
        vae_fp = None if dry else _vae_fingerprint(vae)
        # Same reasoning as model_fp: a hop refined under a different model is a
        # different hop, and serving it from cache is the silent-wrong-output
        # failure the fingerprint exists to stop.
        refine_model_fp = (None if (dry or refine_model is None)
                           else _model_fingerprint(refine_model))

        # The speed preset, folded in BEFORE anything reads a refine field:
        # before the ramp is parsed, before the refine sampler object is built,
        # and before the hop key is assembled. The key therefore moves because
        # the EFFECTIVE values moved, which is exactly why `speed_mode` itself
        # is deliberately absent from the hop payload -- there is no second copy
        # of the truth to desync, and flipping the preset under hop_refine=off
        # correctly keys the same, because it changed nothing.
        _speed = str(speed_mode) if str(speed_mode) in SPEED_MODES else "regular"
        if _speed != "regular":
            _fp = (model_fp or "")[:12] or "dry-run"
            _note = SPEED_MODE_NOTES.get(_speed)
            print(f"[{TAG}] speed_mode={_speed} on model {_fp}"
                  + (f" -- {_note}" if _note else ""), flush=True)
            if str(hop_refine) == "off":
                print(f"[{TAG}]   hop_refine=off, so the {_speed} row moves "
                      f"nothing this run", flush=True)
            else:
                _sv, _smoved = _apply_speed_mode(_speed, {
                    "refine_denoise": float(refine_denoise),
                    "refine_steps": int(refine_steps),
                    "refine_sampler": str(refine_sampler),
                    "refine_scheduler": str(refine_scheduler),
                    "refine_cond": str(refine_cond),
                    "refine_audio": str(refine_audio),
                    "refine_blend": str(refine_blend),
                    "refine_blend_interp": str(refine_blend_interp),
                    "refine_head": str(refine_head),
                    "refine_align": str(refine_align),
                })
                refine_denoise = _sv["refine_denoise"]
                refine_steps = _sv["refine_steps"]
                refine_sampler = _sv["refine_sampler"]
                refine_scheduler = _sv["refine_scheduler"]
                refine_cond = _sv["refine_cond"]
                refine_audio = _sv["refine_audio"]
                refine_blend = _sv["refine_blend"]
                refine_blend_interp = _sv["refine_blend_interp"]
                refine_head = _sv["refine_head"]
                refine_align = _sv["refine_align"]
                for _f, _was, _now in _smoved:
                    print(f"[{TAG}]   {_speed} sets {_f}={_now} "
                          f"(widget read {_was})", flush=True)
                if not _smoved:
                    print(f"[{TAG}]   the widgets already match the {_speed} "
                          f"row", flush=True)

        # `auto` becomes a literal here -- before parse and before the hop key,
        # so the key stores the ramp that ran and `auto` at a 22 f overlap keys
        # exactly as the published string does.
        _blend_was = str(refine_blend)
        refine_blend = _rblend.resolve(refine_blend, overlap_n)
        if str(refine_blend) != _blend_was and str(hop_refine) not in ("off", "split"):
            print(f"[{TAG}] refine_blend=auto -> {refine_blend!r} "
                  f"(raw across the {overlap_n} f pin, crossing over the "
                  f"{_rblend.CROSS_FRAMES} f after it)", flush=True)
        # Parsed up front so a malformed ramp fails on the queue rather than
        # two minutes into hop 1, and so a dry run catches it too.
        try:
            refine_keys = (_rblend.parse(refine_blend)
                           if str(hop_refine) not in ("off", "split") else [])
            refine_detail_sigma = (
                _rblend.parse_detail(refine_blend)
                if str(hop_refine) not in ("off", "split")
                else _rblend.DETAIL_SIGMA_DEFAULT
            )
        except ValueError as e:
            raise RuntimeError(f"{TAG}: {e}") from e
        # Universal Refine v2.1: shifted BasicScheduler(steps, refine_denoise)
        # (so 0.25 = hop_tail [0.80, 0.63, 0] and 0.50 = xyzDist [0.92, 0.80, 0],
        # never collapsed together) + detail-only high-pass blend (`detail=2.0`)
        # with per-frame/channel high-band RMS ceiling (`cap_high=True`) so the
        # refine pass redraws the texture band without dissolving the background
        # or baking/ratcheting high-frequency contrast.
        _lowsig_target = float(refine_denoise)
        if str(hop_refine) not in ("off", "split"):
            print(f"[{TAG}] refine v2.3 (shifted/capped denoise + RMS-capped detail blend): "
                  f"denoise={_lowsig_target:.2f}, "
                  f"{int(refine_steps) or int(steps)} step(s), "
                  f"detail={refine_detail_sigma:g} latent px (high-band RMS capped)",
                  flush=True)

        # Realism boost (2-Pass): Pass 1 samples low-res base/turbo hops with
        # full finished audio and caches them cleanly in HopStore; after the hop
        # loop, pure 3D latent upscale enlarges the film and Pass 2 runs high-res
        # refine on the Boost LoRA stack (boost_lora_1..4 + H3AdaLNLoRAFix).
        boost_on = str(realism_boost) == "on"
        boost_loras = [(str(boost_lora_1), float(boost_lora_1_strength)),
                       (str(boost_lora_2), float(boost_lora_2_strength)),
                       (str(boost_lora_3), float(boost_lora_3_strength))]
        if str(boost_lora_4) != "None" and float(boost_lora_4_strength) != 0.0:
            boost_loras.append((str(boost_lora_4), float(boost_lora_4_strength)))
        split_on = str(hop_refine) == "split" and not swap
        if swap and str(hop_refine) == "split":
            # The split finish swaps in a second model for the last steps,
            # without the Viggle LoRA and its keyframe wrapper: off on a swap.
            print(f"[{TAG}] swap: hop_refine=split is off for a swap (the finish "
                  f"model has no Viggle Remake LoRA)", flush=True)
        if split_on:
            _k_note = (f"{int(refine_steps)}" if int(refine_steps)
                       else f"{SPLIT_DEFAULT_K} (refine_steps 0)")
            print(f"[{TAG}] hop_refine=split: each hop's last {_k_note} steps are "
                  f"finished in {SPLIT_EXTEND}, with no new noise, on "
                  + ("the wired refine_model" if refine_model is not None
                     else "the MODEL wire")
                  + f" with {'the hop sampler' if str(refine_sampler) == 'same' else refine_sampler}"
                  "; the hop's conditioning carries the pin through both stages. "
                  "refine_denoise / refine_scheduler / refine_cond / refine_audio / "
                  "refine_blend / refine_head / refine_align do not apply.", flush=True)
        if boost_on:
            if str(hop_refine) != "off":
                print(f"[{TAG}] realism_boost + hop_refine={hop_refine}: each "
                      "hop is sampled in Pass 1 (with hop_refine), then sized up "
                      "and refined in Pass 2 on the Boost LoRAs.", flush=True)
            if all(nm == "None" or s == 0.0 for nm, s in boost_loras):
                raise RuntimeError(
                    f"{TAG}: realism_boost is on with no boost LoRA set -- "
                    "pick at least one of boost_lora_1..4.")
        dlg_mode = _dlg.normalize_mode(dialogue_lock)
        dlg = None
        if dlg_mode != "off" and str(pin_mech) in ("hand_tie", "hand_tie_mc"):
            # A no-op under hand_tie (user, 10-26), not a refusal: tried on HT3 at two
            # seeds, one take cut at 10.08 s where off did not, the other had a speaker say his
            # line twice. The run goes on with the lock off and off's hop keys.
            print(f"[{TAG}] dialogue_lock {dlg_mode}: off under pin_mech=hand_tie "
                  "(it does nothing there); it runs with motion_context", flush=True)
            dlg_mode = "off"
        if dlg_mode != "off":
            for _bad, _why in (
                    (str(master_audio_file or "").strip(), "master_audio_file already owns "
                     "the whole soundtrack"),
                    (str(swap_script or "").strip(), "SWAP is one hop with its own contract")):
                if _bad:
                    raise RuntimeError(f"{TAG}: dialogue_lock does not run here: {_why}.")
            if str(dialogue_audio_file or "").strip():
                _dsrc = _prepare_master_audio(dialogue_audio_file, 0.0)
                dlg = {"mode": dlg_mode, "src": _dsrc,
                       "spans": _dlg.speech_spans(_dsrc["wav32"], _alock.VAE_SR)}
                print(f"[{TAG}] dialogue_lock {dlg_mode}: {len(dlg['spans'])} line(s) found "
                      f"in {dialogue_audio_file}", flush=True)
            else:
                if not dry and _hear.available() is None:
                    raise RuntimeError(
                        f"{TAG}: dialogue_lock with no dialogue_audio_file drafts each "
                        "hop's lines and needs Whisper to tell scripted words from "
                        "invented ones, and none is in the local Hugging Face cache "
                        "(openai/whisper-small). Download it, or set "
                        "dialogue_audio_file.")
                dlg = {"mode": dlg_mode, "src": None, "spans": None,
                       "size": _canvas(_ht.SOUND_DRAFT_RESOLUTION, aspect)}
                print(f"[{TAG}] dialogue_lock {dlg_mode}: H3 drafts each dialogue hop's "
                      f"sound at {dlg['size'][0]}x{dlg['size'][1]}, Whisper keeps the "
                      "scripted words", flush=True)
        # Upscale 2nd Pass (`realism_boost`) and Upsample (`upsample`):
        # Two completely separate stages with their own settings:
        #   - Stage 1 (Upscale 2nd Pass): 3D latent upscale to `2nd pass megapixels`
        #     (`audio_denoise`, default 1.0 MP) + Pass 2 refine (`audio_steps`,
        #     default 3 steps, dynamic step-scaled denoise, `boost_lora_1..4`).
        #   - Stage 2 (Upsample): Regen2K / delivery upsample to `upsample_megapixels`
        #     (default 2.0 MP) with `upsample_redraw` and `upsample_denoise` (0.8).
        boost_chunking = str(audio_refine) == "on"
        # Unmigrated workflows saved before 11-04 carry (audio_denoise=0.5, audio_steps=5)
        # from the retired audio_refine defaults; treat that exact untouched pair as
        # the 2nd-pass defaults (1.0 MP, 3 steps).
        _unmig_2p = (abs(float(audio_denoise) - 0.5) < 1e-6 and int(audio_steps) == 5)
        boost_mp = BOOST_DEFAULT_MEGAPIXELS if _unmig_2p else max(0.1, float(audio_denoise))
        boost_steps = 3 if _unmig_2p else max(1, int(audio_steps))
        boost_pass_on = boost_on and not dry and not previs_only
        real_upsample_on = str(upsample) == "on" and not dry and not previs_only
        upsample_on = boost_pass_on or real_upsample_on
        regen2k_on = False
        upsample_hops = []
        upsample_guide_factor = 0
        if upsample_on:
            import folder_paths  # noqa: PLC0415
            _tu.register_folder()
            try:
                _found_up = _tu.resolve_upscaler(upsample_model)[0]
            except RuntimeError as _ue:
                raise RuntimeError(
                    f"{TAG}: {'upscale 2nd pass' if boost_pass_on else 'upsample'} is on "
                    f"but {_ue}") from None
            if _found_up != str(upsample_model):
                print(f"[{TAG}] upsample_model {upsample_model}: installed as {_found_up} "
                      "(the same 3D weights, renamed on HF 2026-11-10)", flush=True)
            _uw, _uh = _tu.target_size(int(width), int(height),
                                       float(upsample_megapixels))
            _bw, _bh = _tu.target_size(int(width), int(height), float(boost_mp))
            if boost_pass_on:
                _bd = _boost_auto_denoise(boost_steps)
                print(f"[{TAG}] upscale 2nd pass: Pass 1 low-res {int(width)}x{int(height)} "
                      f"-> Pure 3D Latent Upscale ({upsample_model}) -> {_bw}x{_bh} "
                      f"({float(boost_mp):g} MP) -> Pass 2 refine "
                      f"({boost_steps} steps, auto denoise={_bd:g}, chunking={'on' if boost_chunking else 'off'}).",
                      flush=True)
            if real_upsample_on:
                _src_w, _src_h = (_bw, _bh) if boost_pass_on else (int(width), int(height))
                print(f"[{TAG}] upsample on: after {'upscale 2nd pass' if boost_pass_on else 'the last hop'} "
                      f"the film goes {_src_w}x{_src_h} -> {_uw}x{_uh} "
                      f"({float(upsample_megapixels):g} MP) with {upsample_model}. "
                      "Delivery only; no hop's pin changes.", flush=True)
                regen2k_on = _validate_upsample_redraw(
                    upsample, upsample_redraw, regen2k_model,
                    upsample_dit, upsample_denoise, width, height, model=model,
                    regen2k_seed=regen2k_seed,
                    refine_model=refine_model, regen2k_cond=regen2k_cond)
                upsample_settings = _apply_upsample_steps(
                    upsample_settings, upsample_steps, regen2k_on)
                upsample_settings = _apply_upsample_sharpness(
                    upsample_settings, upsample_sharpness)
                upsample_settings = _apply_face_pass(upsample_settings, face_pass)
                _ud = float(upsample_denoise)
                if _ud <= 0.0:
                    print(f"[{TAG}] upsample_denoise 0: no re-draw, the enlarged "
                          "latent is decoded as is", flush=True)
                    if upsample_dit is not None:
                        print(f"[{TAG}] upsample_dit is wired but upsample_denoise is "
                              "0: there is no re-draw for it to run", flush=True)
            if str(upsample_lora) != "None":
                # Retired 10-25: the upsample is the original recipe, no LoRA.
                print(f"[{TAG}] upsample_lora is retired: {upsample_lora} is ignored; "
                      "the upsample runs the original recipe without a LoRA", flush=True)
                upsample_lora = "None"
            if str(upsample_lora) != "None":
                if not folder_paths.get_full_path("loras", str(upsample_lora)):
                    raise RuntimeError(f"{TAG}: upsample_lora {upsample_lora} is not "
                                       "in models/loras.")
                if _ud <= 0.0:
                    print(f"[{TAG}] upsample_lora is set but upsample_denoise is 0: "
                          "there is no re-draw for it to act on", flush=True)
                # An h3upscale LoRA (a guide LoRA, by its header) gets its guide
                # inside the same re-draw step. Read here so a LoRA with guide
                # geometry this pack cannot pack fails before any hop renders.
                upsample_guide_factor = _ug.lora_factor(
                    folder_paths.get_full_path("loras", str(upsample_lora)))
                if upsample_guide_factor and _ud > 0.0:
                    _gw, _gh = _tu.target_size(int(width), int(height),
                                               float(upsample_megapixels),
                                               align=32 * upsample_guide_factor)
                    print(f"[{TAG}] upsample: {upsample_lora} is an h3upscale guide "
                          f"LoRA (factor {upsample_guide_factor}); the re-draw follows "
                          f"the film at {_gw // upsample_guide_factor}x"
                          f"{_gh // upsample_guide_factor} under the LoRA's caption, "
                          f"output {_gw}x{_gh}", flush=True)

        sampler = base_sigmas = None
        split_model = None
        boost_model = None
        refine_sampler_obj = refine_sched = None
        antiburn_name = antiburn_model = None   # set below unless dry
        sigma_cache = {}
        _raw_model = _model_pre_swap if swap else model
        _raw_refine_model = refine_model

        def _post_pass_model():
            """`model` for the upscale 2nd pass / upsample re-draw. Under a swap,
            the MODEL wire without the Viggle Remake LoRA (same sigma shift):
            the swap LoRA is trained to copy <Video 1>, not to refine a render."""
            if not swap or _model_pre_swap is model:
                return model
            print(f"[{TAG}] swap: post pass runs on the MODEL wire without the "
                  f"Viggle Remake LoRA (wire refine_model/upsample_dit to choose "
                  f"another)", flush=True)
            return _result(_core_call(
                MiniMaxH3SigmaShift, "the sigma shift (post pass, no swap LoRA)",
                model=_model_pre_swap, shift_video=float(shift_video),
                shift_audio=float(shift_audio)))[0]
        if not dry:
            model = _result(_core_call(
                MiniMaxH3SigmaShift, "the sigma shift",
                model=model, shift_video=float(shift_video),
                shift_audio=float(shift_audio)))[0]
            sampler = _result(_core_call(
                KSamplerSelect, "the sampler",
                sampler_name=sampler_name))[0]
            # Built once, beside the hop sampler, for the same reason that one
            # is: KSamplerSelect is pure, and rebuilding it per hop would be one
            # more core call per hop for an identical object.
            refine_sampler_obj = sampler
            if str(hop_refine) != "off" and str(refine_sampler) != "same":
                refine_sampler_obj = _result(_core_call(
                    KSamplerSelect, "the refine sampler choice",
                    sampler_name=str(refine_sampler)))[0]
            refine_sched = (str(scheduler) if str(refine_scheduler) == "same"
                            else str(refine_scheduler))
            # Shift refine_model like the hops whenever refine is active (split,
            # full, or pin_only) so its schedule uses the same shift_video curve
            # as the main model (shifting an already-shifted model is a no-op).
            if str(hop_refine) != "off" and refine_model is not None:
                if not getattr(refine_model, "patches", None):
                    print(f"[{TAG}] refine_model: unpatched base (no LoRAs attached)",
                          flush=True)
                refine_model = _result(_core_call(
                    MiniMaxH3SigmaShift, "the sigma shift (split refine_model)",
                    model=refine_model, shift_video=float(shift_video),
                    shift_audio=float(shift_audio)))[0]
                if refmod_any_step_curve:
                    # The split finish runs the LAST steps, where `late_detail` and
                    # friends act; without the wrapper they never reached them.
                    refine_model = _refmod.attach_step_curve_wrapper(refine_model)
                    if _refmod.REFMOD_VROW_CURVE:
                        refine_model = _refmod.attach_ref_video_fade_wrapper(refine_model, mode="curve")
            split_model = refine_model if (split_on and refine_model is not None) else model
            base_sigmas = _result(_core_call(
                BasicScheduler, "the sigma schedule",
                model=model, scheduler=scheduler, steps=int(steps),
                denoise=1.0))[0]
            sigma_cache = {int(steps): base_sigmas}
            antiburn_name = None if (str(pin_mech).startswith("hand_tie") or boost_on or split_on) else _antiburn_lora()
            antiburn_model = None
            if antiburn_name:
                print(f"[{TAG}] anti-burn: {antiburn_name} at {ANTIBURN_STRENGTH:g} on "
                      f"motion_context continuation hops, last {ANTIBURN_PLAIN_STEPS} steps "
                      "plain, no refine on those hops", flush=True)
            elif not str(pin_mech).startswith("hand_tie") and (boost_on or split_on) and _antiburn_lora():
                print(f"[{TAG}] anti-burn: not used with "
                      + ("realism_boost" if boost_on else "hop_refine=split"), flush=True)
            if boost_on:
                print(f"[{TAG}] realism boost (Pass 2 LoRAs): "
                      + ", ".join(f"{nm} {s:g}" for nm, s in boost_loras
                                  if nm != "None" and s != 0.0), flush=True)

        # The steps each hop will really run. A shot's own `steps` outranks the
        # widget, and printing only the widget made a plan pinned to 8 look
        # like it was obeying a widget set to 2.
        _hop_steps = [int((sh or {}).get("steps") or steps) for sh in shots]
        _steps_txt = (f"{_hop_steps[0]} steps" if len(set(_hop_steps)) == 1
                      else "steps " + "/".join(str(v) for v in _hop_steps))
        if _hop_steps and all((sh or {}).get("steps") for sh in shots) \
                and set(_hop_steps) != {int(steps)}:
            _steps_txt += f" (set per shot; the steps widget's {int(steps)} is unused)"
        if boost_on:
            _steps_txt += " -> Pass 2 realism boost"
        print(
            f"[{TAG}] {n} hop(s), {length}f ({length / FPS:.1f}s) @ {width}x{height} "
            f"({resolution}, {aspect}), overlap {overlap_n}f, "
            f"hop_script={hop_script}, pin_to_qwen={pin_to_qwen}, "
            f"{unique} authored block(s), {_steps_txt} {sampler_name}/{scheduler}",
            flush=True,
        )

        # Preallocate the master instead of growing it with torch.cat. cat
        # allocates a fresh full-size tensor every hop, so at hop N the old and
        # new masters are briefly live *together* alongside prev_imgs and imgs.
        # Total length is known up front, so one allocation plus slice-writes
        # removes that doubling.
        #
        # A restart is a chain start: it overlaps with nothing, so it must
        # not be charged an overlap trim. `sum(lengths) - overlap * (n - 1)`
        # assumed every hop past the first was trimmed and silently dropped
        # 0.9 s of new content per restart.
        # Extend (Phase B): build the synthetic hop-0 seed from the clip's tail so
        # hop 1 continues it. Dry run probes only (no VAE). The seed's full frames
        # are prepended to the master below.
        _extend_seed = None
        if extend_on:
            from . import extend as _extend
            if dry or previs_only:
                _pr = _extend.probe(extend_video_file, width, height)
                _errs = [c["text"] for c in (_pr.get("checks") or []) if c.get("level") == "err"]
                if _errs:
                    raise ValueError(f"{TAG}: extend: " + "; ".join(_errs))
                print(f"[{TAG}] extend: {os.path.basename(str(extend_video_file))} "
                      f"{float(_pr.get('seconds') or 0):.1f} s, {_pr.get('frames_24')} frames "
                      f"at 24 fps -> hop 0 (dry run, probe only)", flush=True)
            else:
                _extend_seed = _extend.build_seed(extend_video_file, width, height,
                                                  vae, audio_vae, overlap_n)
                for _ln in _extend_seed.lines:
                    print(_ln, flush=True)
        hop_starts = [
            (i == 0 and not extend_on) or str((sh or {}).get("anchor") or "") == "restart"
            for i, sh in enumerate(shots)
        ]
        total_frames = _alock.master_frame_count(lengths, overlap_n, hop_starts)
        if _extend_seed is not None:
            total_frames += int(_extend_seed.frames.shape[0])
        n_trims = sum(1 for flag in hop_starts if not flag)
        if n_trims != n - 1:
            print(f"[{TAG}] master length {total_frames}f "
                  f"({n - n_trims} chain start(s), {n_trims} overlap trim(s); "
                  f"old formula would have been "
                  f"{sum(lengths) - overlap_n * (n - 1)}f)",
                  flush=True)
        # Is the take long enough for the chain it is locked to?
        #
        # Every other duration in this pack is validated on the queue, and this
        # one was not. `_prepare_master_audio` loads the file, prints how long
        # it is, and nothing ever compares that to the chain. A take shorter
        # than the render runs the last hops past its end, `fit_samples`
        # zero-pads them, and those hops come back MUTE -- discovered after
        # paying for the render.
        #
        # It is the defect the review of the contributed patch listed third
        # ("`master_audio_secs` is computed, printed, and never used again"),
        # and rebuilding that feature from its prose reproduced it faithfully.
        # It was also hit during this project's own GPU testing and worked
        # around by hand, which is the clearest possible argument for a check.
        #
        # Raises rather than warns. Trailing silence is expressible -- pad the
        # take file -- but a mute final hop that nobody asked for is not worth
        # the minutes it costs to find out about.
        if locked is not None:
            take_s = float(locked["wav"].shape[-1]) / float(locked["sr"])
            need_s = float(total_frames) / FPS
            off = float(locked.get("offset") or 0.0)
            full_s = float(locked.get("full_s") or take_s)
            _from = f" from {off:.2f}s" if off > 0.0 else ""
            if take_s + 1.0 / FPS < need_s:
                # Name the latest start that WOULD fit. "Pad the recording" is
                # the only advice this could give before the window existed,
                # and it is the wrong one when the file is long enough and the
                # window is simply too far in.
                latest = full_s - need_s
                fix = (f"Move master_audio_start_s to {latest:.2f}s or "
                       f"earlier, shorten the chain, or pad the recording."
                       if latest >= 0.0 else
                       f"Shorten the chain, or pad the recording to at least "
                       f"{need_s:.2f}s.")
                raise ValueError(
                    f"{TAG}: master_audio_file gives {take_s:.2f}s{_from} "
                    f"but this chain is {need_s:.2f}s ({total_frames}f at "
                    f"{FPS:g} fps). The last {need_s - take_s:.2f}s would be "
                    f"locked to silence the take does not contain. {fix}")
            if take_s > need_s + 1.0:
                print(f"[{TAG}] master_audio_file leaves {take_s:.2f}s{_from} "
                      f"for a {need_s:.2f}s chain; the last "
                      f"{take_s - need_s:.2f}s is not used", flush=True)

        # A dry run must not allocate the master. At 8 x 15 s and 1280x736 that
        # is 2742 full float frames -- ~31 GB -- for a feature whose entire
        # point is that it costs seconds.
        master_imgs = (None if (dry or previs_only)
                       else _alloc_master(total_frames, height, width))
        write_pos = 0
        if _extend_seed is not None and master_imgs is not None:
            _sf = _extend_seed.frames
            master_imgs[:int(_sf.shape[0])] = _sf
            write_pos = int(_sf.shape[0])
        ht_hop_start = 0           # hand-tie: where the last written hop starts
        ht_section_starts = []     # hand-tie: where each section starts, for deflicker
        ht_cuts = []               # hand-tie: where each tied join landed, for detail_settle
        # Where each join actually landed. Recorded rather than derived,
        # because it can no longer BE derived: `seam.seam_positions()` solves
        # for a uniform hop length from (total, hops, overlap), and a restart
        # hop writes its full length instead of being trimmed. On a 4-hop chain
        # with a restart on hop 4 that estimate lands on 198/373/548 where the
        # joins are at 192/362/532 -- it measures the middle of hops and calls
        # them seams. The node that writes the frames is the only thing that
        # knows for certain, so it says so on `info`.
        seam_marks = []
        drift_scene_first = []   # one bool per written hop: True where a scene starts (drift meter)
        carry_ref = None         # anchor+carry: channel stats of the current scene's first hop
        _mc_keystone = None      # MC_KEYSTONE_PROG: the scene's first-hop opening latent
        # keep_after (CP-13): the first shot marked with it is re-drawn; every later
        # shot is served from its last render (as if locked) for this run.
        _keep_after_from = next((k for k, sh in enumerate(shots or [])
                                 if (sh or {}).get("keep_after")), None)
        if _keep_after_from is not None:
            print(f"[{TAG}] keep_after on hop {_keep_after_from + 1}: hops after it are "
                  "kept from their last renders", flush=True)
        hop_motion_scores = []
        master_wav = None
        sr = None
        if _extend_seed is not None:
            master_wav = _batch_wav(_extend_seed.audio["waveform"])
            sr = int(_extend_seed.audio["sample_rate"])
        prev_imgs = None
        prev_audio = None
        prev_sampled = None
        # Extend mode (Phase B): extend_on is computed at the gate above; the seed
        # injection below sets prev_sampled/prev_key/prev_imgs/prev_audio from the clip.
        # Which subjects the relay is actually carrying. Not the register:
        # see the continuity_line call site.
        prev_subjects = set()
        # One speaker ID per person for the whole film, and who has a line on
        # each hop (refs.film_speaker_ids): every hop is handed the same IDs,
        # and a voice rides only the hops where its person speaks.
        try:
            _, _film_speakers = _refs.film_speaker_ids(
                blocks, {r["tag"]: r["subject"] for r in (ref_plan_refs or [])
                         if r.get("subject") is not None},
                names={int(k): (v or {}).get("name")
                       for k, v in (ref_subjects or {}).items() if str(k).isdigit()})
        except Exception as _e:  # noqa: BLE001 -- a plan it cannot read keeps the old way
            print(f"[{TAG}] speaker IDs: per hop ({_e})", flush=True)
            _film_speakers = []

        def _dlg_no_carry_for(i, mech):
            """A `motion_context` dialogue continuation with no song pins the
            previous hop's picture only (DIALOGUE_CONT_NO_AUDIO_CARRY). `mech`
            is the RESOLVED mechanism (`_pin_mech_for`), never the raw widget:
            the default widget is "auto", which the old raw-string test never
            matched, so the switch never ran on a default graph."""
            return bool(DIALOGUE_CONT_NO_AUDIO_CARRY and locked is None
                        and (i > 0 or extend_on) and mech == "motion_context"
                        and i < len(_film_speakers) and _film_speakers[i])
        pbar = comfy.utils.ProgressBar(n)

        hop_store = None
        # "on" is what pre-0.5 workflows saved for what is now "sigma".
        # `sigma` (saved as `on` before 0.5) matched total spread, which falls
        # across a chain whose picture is baking, so it corrected the wrong
        # way. Removed from the menu; the editor migrates old graphs to off.
        pin_renorm_mode = "band" if str(pin_renorm) == "band" else "off"
        pin_noise_v = max(0.0, min(0.10, float(pin_noise)))
        audio_ctx = int(audio_pin_frames) if int(audio_pin_frames) > 0 else int(overlap_n)
        pin_anchor = None   # the first pinned hop sets what 3+ match
        if pin_renorm_mode != "off" or pin_noise_v > 0.0:
            print(f"[{TAG}] pin conditioning enabled: "
                  f"renorm={pin_renorm_mode} "
                  f"noise={pin_noise_v:.3f}", flush=True)
        tone_mode = str(tone_compensate)
        # anchor+carry runs as anchor everywhere tone_mode is read; carry_on adds
        # the latent pull on the motion_context hand-off (latents.carry_pull).
        carry_on = (tone_mode == _tone.CARRY_MODE
                    or (TONE_ANCHOR_CARRY and tone_mode == "anchor"))
        if carry_on:
            tone_mode = "anchor"
        tone_on = tone_mode != "off" and tone_mode in _tone.MODES
        if tone_on:
            print(f"[{TAG}] tone compensation: {tone_mode} "
                  f"(overlap {overlap_n}f)", flush=True)
        if str(cache_hops) == "on" and not dry:
            import folder_paths
            hop_store = _store.HopStore(
                _store.cache_root(cache_location),
                budget_gb=float(cache_budget_gb), fps=FPS)
            # The fingerprint is printed because it is the one cache input a
            # user cannot see and cannot derive. If a run that should have hit
            # re-rendered everything, this line moving between two runs says so
            # in one glance -- and a node that mutates a public scalar attribute
            # on itself between queues (see `_object_scalars`) is exactly the
            # case that would otherwise look like the cache is simply broken.
            print(f"[{TAG}] hop cache: {hop_store.root} "
                  f"(budget {float(cache_budget_gb):.0f} GB, model {model_fp}, "
                  f"vae {vae_fp})",
                  flush=True)
        # Note on how render_from works, since this is where the store appears:
        # the leading hops are NOT seeded into prev_imgs / prev_audio /
        # prev_sampled / prev_key from here. They run through the loop like any
        # other hop and are simply required to hit the cache. The hit branch
        # already carries all four forward exactly as a render does -- the
        # sampler latent especially, which decides whether the next hop joins by
        # Motion-Context or falls back to AddGuide -- and a second copy of that
        # logic is a second thing to get subtly and silently wrong.
        # Everything constant across the chain, mixed into every hop key so a
        # resolution or sampler change invalidates the whole cache.
        chain_salt = {
            "w": int(width), "h": int(height),
            # No "overlap" here, for the reason "pin_mech" is not here either
            # and "pin_cond" is keyed only from hop 2: the trim and the pin are
            # both hop-2+ work (`hop 2: dropped 22 frames`, and _pin_mech_for
            # returns "none" for index 0), so hop 1's pixels cannot depend on
            # it. Keyed chain-wide it threw away a byte-identical cached hop 1
            # on every overlap A/B -- half the cost of the test, on the hop the
            # lever does not reach.
            "sampler": str(sampler_name), "scheduler": str(scheduler),
            "shift_v": float(shift_video), "shift_a": float(shift_audio),
            "ref_size": str(ref_image_size),
            # No "pin" here either, for the same reason as "overlap" above:
            # `_attach_pin_to_qwen` is called only under `if i > 0`, so
            # pin_to_qwen cannot reach hop 1's pixels. Keyed chain-wide it threw
            # away a byte-identical cached hop 1 on every pin_to_qwen A/B. It is
            # in the per-hop key below, from hop 2.
            # No "pin_mech" here: the mechanism is decided per hop at runtime
            # in _pin_continue (Motion-Context when a sampler latent exists,
            # AddGuide pixels otherwise), so it belongs in the per-hop key
            # below, not in the chain-wide salt.
            # No "refs" here any more -- they are keyed per hop below.
            #
            # Digesting every wired reference chain-wide meant swapping the file
            # behind @outfit moved hop 1's key even when @outfit rides only hop
            # 5, and because the key is chained that re-rendered the entire
            # chain. Changing one late reference cost a full run. A reference
            # can only change the pixels of a hop it is actually handed to, so
            # that is where it belongs.
            # All three slots, not just the first. Digesting only slot 1 would
            # let a chain rendered with a second voice be served to a run that
            # dropped it -- the silently-wrong-frames class this key exists to
            # prevent.
            "voice": [_store.audio_digest(v) for v in (voice, voice_2, voice_3)],
            "refvid": [_store.tensor_digest(v) for v in
                       (reference_video, reference_video_2, reference_video_3)],
            "refvid_audio": sorted(base_video_audios or {}),
            # tensor_digest already covers the pixels, and the pixels change
            # with the size -- but only once the clip is decoded. Naming the
            # setting keeps the key readable when a cache miss has to be
            # explained to somebody.
            "refvid_size": str(reference_video_size or _media.DEFAULT_VIDEO_SIZE),
            "start": _store.tensor_digest(start_image),
            # A cached hop rendered under different LoRAs or a different
            # attention path is not the same hop, so what has been patched onto
            # the incoming model is part of the key. See _model_fingerprint.
            "model": model_fp,
            # Cached hops are decoded frames, so the decoder is part of the
            # hop. See _vae_fingerprint.
            "vae": vae_fp,
        }
        if locked is not None:
            # Only present when the lock is on. Adding a None field while
            # off would move every existing cache key and break the
            # empty-string byte-identical claim.
            chain_salt["master_audio"] = locked["digest"]
        prev_key = None
        hop_keys = []
        if _extend_seed is not None:
            # Hop 1 continues the clip: hand the loop the seed's tail latent, key,
            # decoded frames and audio exactly as hop 2 inherits hop 1's.
            prev_sampled = _extend_seed.sampled
            prev_key = _extend_seed.key
            _tail_n = overlap_n if overlap_n else 1
            prev_imgs = _extend_seed.frames[-_tail_n:].clone()
            prev_audio = _tail_audio(_extend_seed.audio, _tail_n)
        elif extend_on and dry:
            prev_imgs = torch.zeros((max(overlap_n, 1), 8, 8, 3), dtype=torch.float32)
        # Hops served by lock pointer against a different predecessor than
        # they were generated with; see the locked branch below.
        unpaired_joins = []
        # tone_compensate=anchor state. `anchor_ref` is the Lab look every hop
        # is eased back toward. A shot with tone="rebase" moves the reference
        # onto itself, which is how a scene that is genuinely darker from here
        # on stops being fought.
        #
        # Two places it can come from. `hop1` is the original: the first hop's
        # own look, the one tone in the chain nothing has drifted into yet.
        # `still` is start_image, and for a long chain it is the better target,
        # because hop 1 is NOT the reference -- an outside 9-hop study measured
        # the photograph at chroma 33.6 and hop 1 at 30, b* 26.6 against 22,
        # before any relay had happened. Anchored on hop 1 the chain holds a
        # target that already fell short; anchored on the still it holds the
        # thing the user actually chose. The still also lets hop 1 itself be
        # pulled, which the hop1 mode cannot do by construction.
        anchor_on = tone_mode in ("anchor", "chroma") and float(tone_anchor) > 0.0
        anchor_from_still = anchor_on and str(tone_anchor_ref) == "still"
        anchor_ref = None
        if anchor_from_still:
            anchor_ref = (_tone.chroma_stats(start_image) if tone_mode == "chroma"
                          else _tone.anchor_stats(start_image))
            if anchor_ref is not None and tone_mode == "anchor":
                print(f"[{TAG}] tone anchor set from the start image: "
                      + _tone.anchor_note(anchor_ref), flush=True)
            elif anchor_ref is not None and tone_mode == "chroma":
                print(f"[{TAG}] chroma anchor set from the start image (L* preserved)", flush=True)
        sheet_rows = []

        # pin_mech=hand_tie: one previs per section, compiled here, rendered at
        # the section's first hop (it needs that hop's refs and assembly), cut
        # into 22-frame windows that guide every hop of the section at both ends.
        # See hand_tie.py. Off for a swap, which is a single guided generate.
        ht = (str(pin_mech) == "hand_tie") and not swap and (len(_shots_full) > 1 or previs_only)
        if str(pin_mech) == "hand_tie" and not swap and not ht:
            print(f"[{TAG}] single-clip run: pin_mech=hand_tie inactive (no joins)", flush=True)
        windowed = str(pin_mech) == "sand_tie" and not swap and not dry and len(_shots_full) > 1
        if ht and HT_V2 and not dry:
            model = _htv2.attach_tail_release(model, float(HT_V2_TAIL_PROG))
            print(f"[{TAG}] hand_tie v2: end guide released at progress {float(HT_V2_TAIL_PROG):g}, "
                  "one tone authority (seam_ramp)", flush=True)
        # The sound first, from the plain H3 model (sound_draft.py).
        _sd_on, _sd_done = _sound_draft.is_on(sound_draft), {}
        if _sd_on:
            _sd_why = _sound_draft.why_not(
                dry=bool(dry or previs_only), swap=bool(swap), hand_tie=ht, sand_tie=windowed,
                song=locked is not None, lock=dlg is not None,
                hops=len(_shots_full), extend=extend_on)
            if _sd_why:
                if not dry:
                    print(f"[{TAG}] sound draft: not used, {_sd_why}", flush=True)
                _sd_on = False
            else:
                chain_salt["sound_draft"] = _sound_draft.ident(sound_draft)
        # CP-11 motion_context Tier B levers: here, where ht / windowed are known.
        if not dry and not windowed and not ht:
            if float(MC_KEYSTONE_PROG) > 0.0:
                model = _wt_late_anchor_wrapper(model, float(MC_KEYSTONE_PROG))
                print(f"[{TAG}] motion_context keystone: scene opening frame held out until "
                      f"progress {float(MC_KEYSTONE_PROG):g}", flush=True)
            if MC_FREQ_FORCING:
                model = _mcb.attach_freq_forcing(model, MC_FF_W_HI, MC_FF_UNTIL)
                print(f"[{TAG}] motion_context FreqForcing: keyframe high band x{MC_FF_W_HI:g} "
                      f"until progress {MC_FF_UNTIL:g}", flush=True)
            if float(MC_TRFLOW_SIGMA) > 0.0:
                model = _mcb.attach_trflow(model, float(MC_TRFLOW_SIGMA))
                print(f"[{TAG}] motion_context T-RFlow: hand-off = x0 at sigma "
                      f"~{float(MC_TRFLOW_SIGMA):g}", flush=True)
        win_hops = []
        if not dry and not swap and not windowed and n > 1 and locked is None:
            _off3_ov = (int(overlap_n) % 3) != 0
            _off3_hops = [idx + 1 for idx, ln in enumerate(lengths) if (int(ln) % 3) != 0]
            if _off3_ov or _off3_hops:
                _detail(f"[{TAG}] audio grid note: 40 Hz audio vs 24 fps video aligns cleanly on "
                      "multiples of 3 frames (overlap 1.6 s / 39f and 6 s / 8 s / 10 s / 12 s hops) "
                      "to avoid 1/3-step audio seam rounding.", flush=True)
        if windowed:
            _w_ok, _w_why = _htw.probe()
            if not _w_ok:
                raise ValueError(f"{TAG}: pin_mech=sand_tie needs ComfyUI with MiniMax H3 context "
                                 f"windows (Comfy-Org/ComfyUI#17425): {_w_why}")
            for _tk in _wt.takes(shots):            # refuse before any text is encoded
                try:
                    _wt.plan([lengths[j] for j in _tk], overlap_n)
                except ValueError as _we:
                    raise ValueError(f"{TAG}: pin_mech=sand_tie: {_we}. Use overlap 0.9 s and "
                                     "hop lengths of 17n+5 frames (8 s = 192).") from None
            _w_off = [nm for nm, on in (
                ("hop_refine", str(hop_refine) != "off"),
                ("steps of a single shot", any(int((_s or {}).get("steps") or steps) != int(steps)
                                               for _s in shots)),
                ("tone_compensate (tone_lock is its own)", bool(tone_on)),
                ("last_frame_guide", str(last_frame_guide) == "still"),
                ("render_from", int(start_at) > 0),
                ("shot locked", any((_s or {}).get("locked") for _s in shots)),
                ("contact_sheet", str(contact_sheet) == "on")) if on]
            if _w_off:
                print(f"[{TAG}] sand_tie: not applied in this mode yet: {', '.join(_w_off)}",
                      flush=True)
        # ht_seam_source, gap_order and guide_carry were REMOVED 2026-10-14 (user): a hop
        # opens on its previs window as designed; no hop reads another hop.

        _sfix = ht and str(ht_seam_fix or "off") == "on"
        if _sfix:
            print(f"[{TAG}] hand-tie: ht_seam_fix=on (tail discard {_ht.SEAMFIX_TAIL_EXTRA}f, "
                  + "previs end guide at -(22+tail), latent mean anchor "
                  + (f"x{_ht.SEAMFIX_ANCHOR_STRENGTH_V2}" if _ht.SEAMFIX_ANCHOR else "off")
                  + f", sound first {'on' if _ht.SOUND_FIRST else 'off'})", flush=True)
        _mean_ref = [None]   # hop 1's video latent means, [C, 5] (ht_seam_fix)
        _refine_hi_ref = [None]  # hop 1's high-frequency RMS anchor, [B, C, 1, 1, 1]
        _win_dir = [None]    # output/HANDTIECLIPS_windows/<run>, made on first save

        ht_pos = {}          # hop index -> (section, position in it)
        ht_sections = []     # section -> [hop indices]
        ht_previs_keys = {}  # section -> _p_key used
        ht_layouts = []
        ht_previs_raw = []
        ht_wplans = []       # section -> ht_windows.plan when its previs is windowed, else None
        ht_previs_wraw = []  # section -> [previs block per context window] or None
        ht_windows = {}      # section -> (window pictures, window sounds)
        ht_warm_windows = {}  # section -> {win_idx: 39f (17f warm-up + 22f window)}
        ht_previs_info = []
        ht_previs_media = []
        ht_previs_warn = []     # (section, seed, cuts) of a previs cut INSIDE a window
        _ht_pv_hi_ref = [None]  # Previs 1's high-frequency RMS ceiling
        _ht_pv_lat = {}         # section -> sampled previs latent (for chained spine alignment)
        _ht_pre_ref2va = {}     # hop index -> pre-encoded (cond, latent) while Qwen 32B is in VRAM
        _dlg_pre = {}           # hop index -> the dialogue draft's (cond, latent), same batch
        # Each section's previs renders no bigger than one of its hops, and no
        # bigger than the PREVIS_RESOLUTION tier (hand_tie.previs_canvas); each
        # hop drafts its sound first unless something else owns the audio
        # (master_audio_file is refused here; the boost's DisableNoise stage
        # would break a frozen track, as it does for master audio).
        ht_pv = []           # section -> (previs width, height)
        sound_first = False
        if ht:
            pv_cap = _canvas(_ht.PREVIS_RESOLUTION, aspect)
            sound_first = bool(_ht.SOUND_FIRST) and locked is None and boost_model is None
            sd_w, sd_h = _canvas(_ht.SOUND_DRAFT_RESOLUTION, aspect)
            if previs_only or len(_shots_full) > 1:
                print(f"[{TAG}] hand-tie: previs no bigger than one hop"
                      + (", muted where no window speaks" if _ht.PREVIS_MUTE else "")
                      + (f"; each hop drafts its sound at {sd_w}x{sd_h} first ("
                         + (f"checked by {_hear.available()})" if _hear.available()
                            else "unchecked: no Whisper model in the local cache)")
                         if sound_first else "; hops render their own sound"), flush=True)
        if ht:
            # Full plan, not the render range (see _shots_full).
            _pshots, _plens = _shots_full, _lengths_full
            _pshots = _ht_qwen_previs_moments(_pshots, dry=dry, seed=seed)
            for _w in _ht.line_lints(shots, lengths):
                print(f"[{TAG}] note: {_w}", flush=True)
            ht_chained = []      # section -> continues the hop before it
            ht_speaks = []       # section -> [window carries a planned line]
            # One previs per take, sampled in context windows (hand_tie.PREVIS_WINDOWS).
            _pv_win = bool(_ht.PREVIS_WINDOWS)
            if _pv_win:
                _pw_ok, _pw_why = _htw.probe()
                if not _pw_ok:
                    print(f"[{TAG}] hand-tie: one previs per take needs ComfyUI with MiniMax H3 "
                          f"context windows (Comfy-Org/ComfyUI#17425; here: {_pw_why}); a take "
                          "past ~5 hops is split into chained previs sections instead", flush=True)
                    _pv_win = False
            if _pv_win and any(str((s or {}).get("anchor") or "") == "extend"
                               for s in _pshots[1:]):
                # `+ extend` opens its own previs section continuing the cached hop before
                # it, so only the new hop renders (PROMPTING, TIMELINE). One previs per take
                # would fold it into the take and re-render every hop of it.
                print(f"[{TAG}] hand-tie: the plan uses anchor=extend, so its previs stays in "
                      "chained sections (only the extended hops render)", flush=True)
                _pv_win = False
            if _pv_win:
                # hops too long for two in one window (22 s+): today's chained sections
                for _tk in _htw.takes(_pshots):
                    try:
                        _htw.plan([_plens[j] for j in _tk])
                    except ValueError as _pe:
                        print(f"[{TAG}] hand-tie: one previs per take is off for this run "
                              f"({_pe}); chained previs sections instead", flush=True)
                        _pv_win = False
                        break
            for _si, _sec in enumerate(_htw.takes(_pshots) if _pv_win
                                       else _ht.sections(_pshots, _plens)):
                ht_sections.append(list(_sec))
                ht_chained.append(_ht.chained(_pshots, _sec))
                _frames = [_plens[j] for j in _sec]
                _wpl = _htw.plan(_frames) if _pv_win else None
                if _wpl is not None and not _wpl["windowed"]:
                    _wpl = None          # the take fits one generate: today's previs
                ht_wplans.append(_wpl)
                _text, _lay = _ht.compile_previs([_pshots[j] for j in _sec], _frames, FPS,
                                                 chained=bool(ht_chained[-1]),
                                                 max_frames=(10 ** 9 if _wpl else None))
                if ht_chained[-1]:
                    _text = _ht.chain_previs_text(_text, [_pshots[j] for j in _sec], _lay, FPS)
                # The section's framing, once, in front: the compiled moments drop it.
                # A continuing section says "the same shot carries on" instead, so it
                # never re-states a size its pinned frames may have drifted from (10-28).
                _text = _ht.with_framing(_text, [_pshots[j] for j in _sec],
                                         chained=bool(ht_chained[-1]))
                if (previs_only or len(_shots_full) > 1) and not _ht.previs_framing([_pshots[j] for j in _sec])[1]:
                    print(f"[{TAG}] WARNING: hand-tie section {_si + 1}: no beat names a shot size "
                          "(medium shot, close shot, wide shot ...); the previs is free to drift "
                          "closer or wider and its windows carry that into the hops. Name it in "
                          "each beat's framing sentence.", flush=True)
                for _w in _ht.cut_lint_report([_pshots[j] for j in _sec]):
                    print(f"[{TAG}] hand-tie section {_si + 1}: {_w}", flush=True)
                _first, _last = _pshots[_sec[0]] or {}, _pshots[_sec[-1]] or {}
                _dirs = {a: v for a, v in (_first.get("directives") or {}).items()
                         if a in ("camera", "framing", "pace") and v}
                _tail = (_last.get("directives") or {}).get("tail")
                if _tail:
                    _dirs["tail"] = _tail
                ht_previs_raw.append(_d.compile_shot({"beat": _text, "directives": _dirs},
                                                     0, establish))
                if _wpl:
                    # One block per context window, compiled as the take's own (same
                    # directives, same establish): a frame two windows share reads alike.
                    _wtexts, _wnotes = _htw.window_texts([_pshots[j] for j in _sec], _frames, _wpl, FPS)
                    ht_previs_wraw.append([_d.compile_shot({"beat": _t, "directives": _dirs},
                                                           0, establish) for _t in _wtexts])
                    for _w in _wnotes:
                        print(f"[{TAG}] hand-tie section {_si + 1}: {_w}", flush=True)
                else:
                    ht_previs_wraw.append(None)
                ht_layouts.append(_lay)
                # Windowed, no model call sees more than one window: budget on the longest.
                ht_pv.append(_ht.previs_canvas(
                    width, height, _frames,
                    max(w["f1"] - w["f0"] for w in _wpl["windows"]) if _wpl else _lay["previs"],
                    pv_cap))
                # A master song owns every hop's sound: no window carries a line of
                # its own, so the windows tie picture only and the heads hold no
                # previs sound.
                ht_speaks.append([False] * len(_lay["windows"]) if locked is not None else
                                 _ht.window_speaks([_pshots[j] for j in _sec], len(_lay["windows"])))
                for _k, _j in enumerate(_sec):
                    ht_pos[_j] = (_si, _k)
                if previs_only or len(_shots_full) > 1:
                    print(f"[{TAG}] hand-tie section {_si + 1}: hops {_sec[0] + 1}-{_sec[-1] + 1}, "
                          f"previs {_lay['previs']}f at {ht_pv[-1][0]}x{ht_pv[-1][1]}, "
                          f"windows at {_lay['windows']}"
                          + (f", continuing hop {_sec[0]}'s last frames" if ht_chained[-1] else "")
                          + (f", sampled in {len(_wpl['windows'])} context windows of "
                             + "/".join(str(w["f1"] - w["f0"]) for w in _wpl["windows"]) + "f"
                             if _wpl else ""),
                          flush=True)
            if tone_on or anchor_on:
                print(f"[{TAG}] hand-tie: tone_compensate={tone_mode} is replaced by the "
                      f"hand-tie tone match (each hop pulled onto its windows)", flush=True)

        _ht_prewarm = [None]

        def _ht_previs(i, pre_encode_hop=None):
            """Render (or load) the hand-tie previs for hop i's section, and cut it
            into windows. Called at the section's first hop, after that hop's
            prompt is assembled: the previs carries the same references, subject
            prose, voices and prefix/suffix, so it is assembled the same way,
            from those same values (read here at call time)."""
            nonlocal prev_imgs
            _pv_s = _compiled_specs.get(i)
            _pv_hop_ords = _pv_s["hop_ords"] if _pv_s else hop_ords
            _pv_vid_ords = _pv_s["video_ords"] if _pv_s else video_ords
            _pv_subj_prose = _pv_s["hop_subject_prose"] if _pv_s else hop_subject_prose
            _pv_vord = _pv_s["_voice_ord"] if _pv_s else _voice_ord
            _pv_binds = _pv_s["_bindings"] if _pv_s else _bindings
            _pv_pre = _pv_s["_pre"] if _pv_s else _pre
            _pv_suf = _pv_s["_suf"] if _pv_s else _suf
            _pv_h_imgs = _pv_s["hop_images"] if _pv_s else hop_images
            _pv_h_vids = _pv_s["hop_videos"] if _pv_s else hop_videos
            _pv_h_vauds = _pv_s["hop_video_audios"] if _pv_s else hop_video_audios
            _pv_h_rauds = _pv_s["hop_ref_audios"] if _pv_s else hop_ref_audios
            _si = ht_pos[i][0]
            _lay = ht_layouts[_si]
            pblock = ht_previs_raw[_si]
            if len(_shots_full) <= 1 and not previs_only:
                # One hop: no join, so a previs would only be paid for. The windows
                # are all None; the ties, keys and tone match skip a None window.
                _nw = len(_lay["windows"])
                ht_windows[_si] = ([None] * _nw, [None] * _nw)
                print(f"[{TAG}] hand-tie: one-hop chain, previs skipped (no joins)", flush=True)
                return
            # A chained section continues the film: when the previous section
            # closed with a window W_end, pin directly onto W_end (at native
            # previs resolution with its 17f causal 3D-VAE warm prefix) so the
            # spine never bounces 512p -> full-res hop -> 512p. Fall back to
            # prev_imgs only when a full 6-hop section had no closing window.
            _chain = ht_chained[_si]
            _prev_sec_wins = ht_windows.get(_si - 1) if _chain else None
            _prev_sec_lay = ht_layouts[_si - 1] if (_chain and _si > 0) else None
            _prev_w_end = (_prev_sec_wins[0][-1]
                           if (_prev_sec_wins and _prev_sec_wins[0]
                               and _prev_sec_lay and _prev_sec_lay.get("closing")
                               and _prev_sec_wins[0][-1] is not None)
                           else None)
            _prev_w_warm = ((ht_warm_windows.get(_si - 1) or {}).get(len(_prev_sec_wins[0]) - 1)
                            if _prev_w_end is not None else None)
            if _chain and prev_imgs is None and _prev_w_end is None:
                if not previs_only:
                    raise RuntimeError(f"{TAG}: hand-tie section {_si + 1} continues hop {i}, "
                                       "which has no frames yet.")
                print(f"[{TAG}] hand-tie previs {_si + 1}: continues hop {i}'s frames, which "
                      "dry_run=previs does not render; skipped", flush=True)
                ht_windows[_si] = None
                return
            _chain_pin_imgs = _prev_w_end if _prev_w_end is not None else prev_imgs
            # A muted previs never reads the hop's sound (the pin passes audio=None),
            # so it is not in the key: a previs rendered up front (_HT_PREVIS_FIRST,
            # where no hop has sounded yet) is then the same entry the hops load.
            _mute_k = (bool(_ht.PREVIS_MUTE) and not any(ht_speaks[_si])) or locked is not None
            _from = ({"frames": _store.tensor_digest(_chain_pin_imgs),
                      "sound": (None if _mute_k else _store.audio_digest(prev_audio))}
                     if _chain else None)
            def _pv_assemble(pblock):
                if ref_plan_refs:
                    pblock = _refs.resolve_tags(
                        pblock, _pv_hop_ords, _refs.subjects(ref_plan_refs),
                        where=f"hand-tie previs {_si + 1}",
                        declared={r["tag"] for r in ref_plan_refs},
                        subject_names=None, video_map=_pv_vid_ords)
                if _pv_subj_prose and not _d.is_full_h3_prompt(pblock):
                    pblock = _pv_subj_prose + "\n\n" + pblock
                if refvid_line and not _d.is_full_h3_prompt(pblock):
                    pblock = pblock.rstrip() + "\n\n" + refvid_line
                if _pv_vord and f"<Audio {_pv_vord}>" not in pblock:
                    pblock = (pblock.rstrip() + f"\n\nThe speaker's voice follows "
                              f"<Audio {_pv_vord}> as a timbre reference.")
                if _pv_binds:
                    _pst = ([_m.start() for _m in re.finditer(r"<d>", pblock)]
                            + [_a for _a, _b in _planner.spoken_spans(pblock)])
                    pblock = _refs.bind_voices(pblock, _pv_binds, _pst)
                if _pv_pre:
                    pblock = _pv_pre + " " + pblock.lstrip()
                if _pv_suf:
                    pblock = pblock.rstrip() + " " + _pv_suf
                return pblock

            pblock = _pv_assemble(pblock)
            # Windowed (hand_tie.PREVIS_WINDOWS): the take's block keys the cache and
            # the gate; the model reads one block per context window.
            _wpl = ht_wplans[_si] if _si < len(ht_wplans) else None
            _wblocks = ([_pv_assemble(b) for b in ht_previs_wraw[_si]] if _wpl else None)

            _sh = shots[i] or {}
            # The run seed, never the shot's own: a shot's `seed` is how one hop
            # is retaken, and reading it here re-rolled the previs, so every hop
            # of the section, with it (00164: hop 1 could not be retaken alone).
            _p_seed0 = (((int(seed) + i) if seed_per_shot else int(seed))
                        + _ht.PREVIS_SEED_OFFSET)
            _p_steps = int(_sh.get("steps") or steps)
            _p_len = int(_lay["previs"])
            # ONE take, always (2026-10-14, user): a new seed is a whole different
            # take and re-rolling never helped (21:58 run: a cut at f179, between
            # windows, cost a whole retake). The cut detector only logs below.
            _pc = _pl = None
            # Muted unless a window speaks: that window carries the previs's words.
            _mute = (bool(_ht.PREVIS_MUTE) and not any(ht_speaks[_si])) or locked is not None
            pv_w, pv_h = ht_pv[_si]
            _p_seed = _p_seed0
            _p_key = None
            _hit = None
            if hop_store is not None:
                _p_key = _store.hop_key(None, {
                    "chain": chain_salt, "previs": pblock, "len": _p_len,
                    "fmt": ("ranges_v2_mc" if _chain else "ranges_v1"),
                    **({"windows": [[w["l0"], w["l1"]] for w in _wpl["windows"]],
                        "wblocks": _wblocks} if _wpl else {}),
                    "seed": _p_seed, "steps": _p_steps,
                    "refs": {k: _store.tensor_digest(t)
                             for k, t in sorted((_pv_h_imgs or {}).items())},
                    "videos": {k: _store.tensor_digest(t)
                               for k, t in sorted((_pv_h_vids or {}).items())},
                    "audios": {k: _store.audio_digest(a)
                               for k, a in sorted((_pv_h_rauds or {}).items())},
                    "start": _store.tensor_digest(start_image),
                    **({"from": _from} if _from else {}),
                    **({"canvas": [pv_w, pv_h]} if (pv_w, pv_h) != (int(width), int(height))
                       else {}),
                    **({"mute": True} if _mute else {}),
                    **({"song": locked["digest"]} if locked is not None else {}),
                })
                _hit = hop_store.get(_p_key)
                if _hit is None and _si < len(ht_sections):
                    _sec_idxs = ht_sections[_si]
                    _sec_has_kept = any(
                        bool((_shots_full[_j] or {}).get("locked")) or _j < replay_before
                        for _j in _sec_idxs if _j < len(_shots_full)
                    )
                    if _sec_has_kept:
                        # A section with locked or replayed hops (e.g. soloing Shot 10
                        # after changing steps, sampler, LoRAs, or Shot 10's beat) MUST
                        # reuse the cached previs those hops were tied to rather than
                        # re-rendering the previs and breaking every locked hop's windows.
                        _excl_w0 = (_store.tensor_digest(_prev_w_end)
                                    if (_chain and _prev_w_end is not None) else None)
                        _want_wins = set()
                        _cand_keys = []
                        for _j in _sec_idxs:
                            if _j >= len(_shots_full):
                                continue
                            _sh_j = _shots_full[_j] or {}
                            if not (_sh_j.get("locked") or _j < replay_before):
                                continue
                            _sname_j = str(_sh_j.get("id") or f"shot{_j + 1}")
                            _pin_j = hop_store.get_pointer(_sname_j)
                            _pm_j = (hop_store.meta(_pin_j) or {}) if _pin_j else {}
                            _pk_j = _pm_j.get("ht_previs_key")
                            if _pk_j and _pk_j not in _cand_keys:
                                _cand_keys.append(_pk_j)
                            for _wd in (_pm_j.get("ht_windows") or ()):
                                if _wd and _wd != "None" and _wd != _excl_w0:
                                    _want_wins.add(str(_wd))
                        _ptr_pv = hop_store.get_pointer(f"__previs_{_si + 1}")
                        if _ptr_pv and _ptr_pv not in _cand_keys:
                            _cand_keys.append(_ptr_pv)
                        try:
                            for _fn in sorted(
                                os.listdir(hop_store.root),
                                key=lambda x: os.path.getmtime(os.path.join(hop_store.root, x)),
                                reverse=True,
                            ):
                                if not _fn.endswith(".json") or _fn.startswith("ptr_"):
                                    continue
                                _ck = _fn[:-5]
                                if _ck in _cand_keys:
                                    continue
                                _cm = hop_store.meta(_ck) or {}
                                if _cm.get("previs") == _si + 1:
                                    _cand_keys.append(_ck)
                        except OSError:
                            pass
                        for _ck in _cand_keys:
                            _chit = hop_store.get(_ck)
                            if _chit is None:
                                continue
                            _cimgs = _chit[0]
                            if tuple(_cimgs.shape[:3]) != (int(_p_len), int(pv_h), int(pv_w)):
                                continue
                            if _want_wins:
                                _ccuts = _ht.previs_cuts(_cimgs[:_p_len])
                                _cdigs = set()
                                for _w in _lay["windows"]:
                                    if _w + _ht.WINDOW <= int(_cimgs.shape[0]):
                                        _cdigs.add(_store.tensor_digest(_cimgs[_w:_w + _ht.WINDOW]))
                                    _wc = [c for c in _ccuts if _w < c < _w + _ht.WINDOW]
                                    if _wc:
                                        _c0 = _wc[0]
                                        _we = (_c0 if (_c0 - _w) <= (_ht.WINDOW // 2) and (_c0 + _ht.WINDOW) <= _p_len
                                               else (_c0 - _ht.WINDOW if (_c0 - _ht.WINDOW) >= 0 else _w))
                                        if _we != _w and _we + _ht.WINDOW <= int(_cimgs.shape[0]):
                                            _cdigs.add(_store.tensor_digest(_cimgs[_we:_we + _ht.WINDOW]))
                                if not _want_wins.issubset(_cdigs):
                                    continue
                            _hit = _chit
                            _p_key = _ck
                            break
            if _hit is not None:
                ht_previs_keys[_si] = _p_key
                if hop_store is not None and _p_key:
                    hop_store.set_pointer(f"__previs_{_si + 1}", _p_key)
                _p_imgs, _p_wav, _p_sr, _p_cached_lat = _hit
                if _p_cached_lat is not None:
                    _ht_pv_lat[_si] = _p_cached_lat
                    if _si == 0 and _ht_pv_hi_ref[0] is None:
                        _cpv = _latents.from_dict(_p_cached_lat)
                        if _cpv:
                            _ht_pv_hi_ref[0] = _rblend.high_rms_stats(
                                _stream_5d(_cpv[0]), sigma=2.0)
                print(f"[{TAG}] hand-tie previs {_si + 1}: loaded from cache "
                      f"({int(_p_imgs.shape[0])}f, seed {_p_seed}, key {_p_key[:8]})",
                      flush=True)
            else:
                print(f"[{TAG}] hand-tie previs {_si + 1}: rendering {_p_len}f "
                      f"(seed {_p_seed}, {_p_steps} steps, {pv_w}x{pv_h}"
                      + (", muted" if _mute else "") + ")", flush=True)
                _push_preview(unique_id, f"previs {_si + 1} sampling…", hop=i + 1, total=n)
                _pv_mc_hold = 0
                if _pc is None:
                    _pv_ref_size = ("0.50 MP"
                                    if (int(pv_w) * int(pv_h) <= 524288
                                        and str(ref_image_size) in ("0.75 MP", "1.0 MP"))
                                    else ref_image_size)
                    if _ht_prewarm[0] is not None:
                        _ht_prewarm[0]((
                            int(pv_w), int(pv_h), int(_p_len), _pv_ref_size,
                            hop_images, hop_videos,
                            (hop_video_audios or None),
                            (None if _mute else hop_ref_audios),
                        ))
                    # Windowed: one conditioning entry per context window, in window
                    # order (ht_windows' handler gives window k entry k); every entry
                    # carries the same references and the take's full length.
                    _pc = []
                    for _blk in (_wblocks or [pblock]):
                        packed = _core_call(
                            MiniMaxH3ReferenceToVideo, "the hand-tie previs",
                            clip=clip, vae=ref_vae, audio_vae=ref_audio_vae, prompt=_blk,
                            width=int(pv_w), height=int(pv_h), length=_p_len,
                            ref_image_size=_pv_ref_size, ref_images=hop_images,
                            ref_videos=hop_videos,
                            ref_video_audios=(hop_video_audios or None),
                            ref_audios=(None if _mute else hop_ref_audios),
                        )
                        _pc_k, _pl = _result(packed)[0], _result(packed)[1]
                        del packed
                        if refmod_image_blocks or refmod_video_blocks or refmod_audio_blocks:
                            _pc_k = _refmod.splice_blocks(
                                _pc_k, hop_images, hop_videos,
                                refmod_image_blocks, refmod_video_blocks,
                                hop_audios=(None if _mute else hop_ref_audios),
                                audio_ids=(None if _mute else refmod_audio_blocks))
                        _pc = _pc + list(_pc_k)
                    if _wblocks:
                        print(f"[{TAG}] hand-tie previs {_si + 1}: {len(_wblocks)} window "
                              "prompts encoded", flush=True)
                    # Encode the section's first hop while Qwen 32B (`clip`) is
                    # already in VRAM (and VAEs are offloaded), then evict 32B
                    # BEFORE AddGuide / audio lock stage VAEs for the previs.
                    if pre_encode_hop is not None and not previs_only and not _sh.get("locked"):
                        _ht_pre_ref2va[i] = pre_encode_hop()
                    _offload_text_encoder(clip, model)
                    if start_image is not None and (i == 0 or str(_sh.get("anchor") or "") == "restart"):
                        # The section opens on the photograph, so window A does.
                        _pc = _result(_core_call(
                            MiniMaxH3AddGuide, "the previs start image",
                            positive=_pc, latent=_pl, frame_idx=0,
                            vae=vae, audio_vae=None, image=start_image[:1], audio=None,
                        ))[0]
                    if _chain:
                        _saved_prev_imgs = prev_imgs
                        if _prev_w_end is not None:
                            prev_imgs = _prev_w_end
                        _pc = _result(_core_call(
                            MiniMaxH3AddGuide, "the chained previs pin",
                            positive=_pc, latent=_pl, frame_idx=0,
                            vae=vae, audio_vae=None if _mute else audio_vae,
                            image=prev_imgs, audio=None if _mute else prev_audio,
                        ))[0]
                        prev_imgs = _saved_prev_imgs
                        if (_si - 1) in _ht_pv_lat and _prev_sec_lay and _prev_sec_lay.get("closing"):
                            try:
                                _pv_pin_lat = _ht_pv_lat[_si - 1]
                                if 0 in _ht_pv_lat:
                                    _, _pv_anc0 = _condition_pin_latent(
                                        _ht_pv_lat[0], None, mode="off")
                                    _pv_pin_lat, _ = _condition_pin_latent(
                                        _pv_pin_lat, _pv_anc0, mode="band")
                                _pc, _ = _HTCMotionContext().apply(
                                    conditioning=_pc, vae=vae, latent=_pl,
                                    context_length=str(_ht.WINDOW),
                                    audio_context_length=0,
                                    context_latent=_pv_pin_lat,
                                )
                                if _mute:
                                    _pc = _strip_audio_keyframes(_pc)
                                _pl, _pv_mc_hold, _ = _pin_inpaint_head(
                                    _pl, _pv_pin_lat, _ht.WINDOW)
                            except Exception:
                                _pv_mc_hold = 0
                        elif _prev_w_warm is not None and vae is not None:
                            try:
                                _w39 = _guide_frames_as_used(_prev_w_warm, _pl)
                                _wlat = vae.encode(_w39)
                                _kfs = _pc[0][1].get("minimax_keyframes") if _pc else None
                                if _kfs and isinstance(_wlat, torch.Tensor) and int(_wlat.shape[2]) > 5:
                                    _sliced = _wlat[:, :, 5:].contiguous()
                                    if _sliced.shape == _kfs[-1]["latent"].shape:
                                        _kfs[-1] = dict(_kfs[-1], latent=_sliced)
                            except Exception:
                                pass
                    if _mute:
                        # Frozen silence: the picture is denoised, the sound is
                        # not, so nobody in the previs talks.
                        _pa = _latents.from_dict(_pl)
                        _sil = torch.zeros(2, int(math.ceil(_p_len / float(FPS) * _alock.VAE_SR))
                                           + _alock.VAE_SR)
                        if locked is not None:
                            # The song at every window, silence between: each window
                            # is a seam two hops share, so its mouth sings what the
                            # film plays there.
                            _src = locked["wav32"].detach().float().cpu()
                            while _src.dim() > 2:
                                _src = _src[0]
                            if int(_src.shape[0]) == 1:
                                _src = _src.expand(2, -1)
                            _spans = [_alock.hop_audio_window_s(
                                _j, lengths[_j], overlap_n, FPS,
                                lengths=lengths, start_at=hop_starts)
                                for _j in ht_sections[_si]]
                            for _dst, _from_s, _n_s in _ht.song_windows(_lay["windows"], _spans):
                                _d0 = int(round(_dst * _alock.VAE_SR))
                                _f0 = int(round(_from_s * _alock.VAE_SR))
                                _nn = min(int(round(_n_s * _alock.VAE_SR)),
                                          int(_sil.shape[-1]) - _d0,
                                          max(0, int(_src.shape[-1]) - _f0))
                                if _nn > 0:
                                    _sil[:, _d0:_d0 + _nn] = _src[:2, _f0:_f0 + _nn]
                            print(f"[{TAG}] hand-tie previs {_si + 1}: the song at its "
                                  f"{len(_lay['windows'])} windows, silent between", flush=True)
                        _pl = _splice_locked_audio(_pl, _encode_locked_slice(
                            audio_vae, _sil, 0.0, _p_len / float(FPS), int(_pa[1].shape[-1])))
                        del _pa, _sil
                if _p_steps not in sigma_cache:
                    sigma_cache[_p_steps] = _result(_core_call(
                        BasicScheduler, "the sigma schedule",
                        model=model, scheduler=scheduler, steps=_p_steps,
                        denoise=1.0))[0]
                _pg = _result(_core_call(BasicGuider, "the previs guider",
                                         model=(_htw.install(model, _wpl) if _wpl else model),
                                         conditioning=_pc))[0]
                _pn = _result(_core_call(RandomNoise, "the previs noise",
                                         noise_seed=_p_seed))[0]
                _ps = _result(_core_call(
                    SamplerCustomAdvanced, "the previs sampler",
                    noise=_pn, guider=_pg, sampler=sampler,
                    sigmas=sigma_cache[_p_steps], latent_image=_pl))[0]
                if _pv_mc_hold > 0:
                    _ps = dict(_ps)
                    _ps.pop("noise_mask", None)
                _ps_parts = _latents.from_dict(_ps)
                if _ps_parts and len(_ps_parts) >= 1:
                    if _si == 0 and _ht_pv_hi_ref[0] is None:
                        _ht_pv_hi_ref[0] = _rblend.high_rms_stats(
                            _stream_5d(_ps_parts[0]), sigma=2.0)
                    elif _si > 0 and _chain:
                        if (_si - 1) in _ht_pv_lat:
                            _ps = _calibrate_overlap_latent(
                                _ps, _ht_pv_lat[_si - 1], _ht.WINDOW, hop_no=_si + 1)
                            _ps_parts = _latents.from_dict(_ps)
                        if _ht_pv_hi_ref[0] is not None and _ps_parts:
                            _vpv = _stream_5d(_ps_parts[0])
                            _vpv_capped = _rblend.blend_video_detail(
                                _vpv, _vpv, [1.0] * int(_vpv.shape[2]), sigma=2.0,
                                cap_high=True, high_rms_ref=_ht_pv_hi_ref[0])
                            _ps_parts = list(_ps_parts)
                            _ps_parts[0] = _vpv_capped.reshape(_ps_parts[0].shape)
                            _ps = dict(_ps)
                            _ps["samples"] = _latents.rebuild(_ps["samples"], _ps_parts)
                    _ht_pv_lat[_si] = _latent_cpu(_ps)
                _p_imgs, _p_audio = _decode_av(
                    vae, audio_vae, _ps, skip_audio=bool(_mute and not previs_only))
                _p_imgs = _p_imgs.contiguous().cpu()
                _p_wav = _p_audio["waveform"].contiguous().cpu()
                _p_sr = int(_p_audio["sample_rate"])
                del _pg, _pn, _ps
                mm.soft_empty_cache()
                if hop_store is not None:
                    hop_store.put(_p_key, _p_imgs, _p_wav, _p_sr,
                                  {"previs": _si + 1, "block": pblock[:400]},
                                  latent=_ht_pv_lat.get(_si))
                    hop_store.set_pointer(f"__previs_{_si + 1}", _p_key)
                    ht_previs_keys[_si] = _p_key
                    # The hops key on these frames' digests, so they must
                    # be the bytes a cache hit returns.
                    _p_imgs, _p_wav = _store.as_stored(_p_imgs, _p_wav)
            del _pc, _pl
            # The cut detector logs, it never re-renders. A cut inside a window
            # [w, w+WINDOW) is pinned into two hops' guides: WARNING. A cut between
            # windows is never fed to a hop: info only.
            _cuts = _ht.previs_cuts(_p_imgs[:_p_len])
            _in_win = []
            for _c in _cuts:
                _wk = next((k for k, w in enumerate(_lay["windows"]) if w <= _c < w + _ht.WINDOW), None)
                if _wk is None:
                    print(f"[{TAG}] hand-tie previs {_si + 1}: cut at f{_c} ({_c / FPS:.2f}s), "
                          "between windows (no hop is tied there)", flush=True)
                else:
                    _in_win.append(_c)
                    print(f"[{TAG}] WARNING: hand-tie previs {_si + 1}: cut at f{_c} ({_c / FPS:.2f}s) "
                          f"inside window {_wk + 1} (f{_lay['windows'][_wk]}-"
                          f"{_lay['windows'][_wk] + _ht.WINDOW - 1}); the hops tied there carry it, "
                          "check the film there.", flush=True)
            if _in_win:
                ht_previs_warn.append((_si + 1, _p_seed, _in_win))
            _gate = (_ht.gate_report(_cuts, _lay["windows"], pblock, FPS)
                     if (_ht.PREVIS_GATE and _cuts) else [])
            if _gate:
                self._htc_gate_fails = list(getattr(self, "_htc_gate_fails", []) or [])
                _gmsg = (f"hand-tie previs {_si + 1} is not one take: "
                         + "; ".join(_gate)
                         + ". Every hop is tied to the frames on both sides of it, so the hops "
                         "would lunge or flash at these joins. Rewrite that beat (one framing "
                         "sentence naming the shot size; no list of what the plate shows; no "
                         "'into the camera'; no motion word for something still), then check it "
                         "with dry_run=previs, about two minutes, before rendering the hops.")
                if previs_only:
                    print(f"[{TAG}] WARNING: {_gmsg}", flush=True)
                    self._htc_gate_fails.append(_gmsg)
                else:
                    raise RuntimeError(f"{TAG}: stopped before the hops: {_gmsg}")
            if int(_p_imgs.shape[0]) < _p_len:
                raise ValueError(
                    f"{TAG}: hand-tie previs {_si + 1} decoded {int(_p_imgs.shape[0])} "
                    f"frames, {_p_len} planned.")
            pics, snds = [], []
            warm_pics = {}
            for _wk, w in enumerate(_lay["windows"]):
                w_eff = w
                _w_cuts = [c for c in _cuts if w < c < w + _ht.WINDOW]
                if _w_cuts:
                    _c0 = _w_cuts[0]
                    if (_c0 - w) <= (_ht.WINDOW // 2) and (_c0 + _ht.WINDOW) <= _p_len:
                        w_eff = _c0
                    elif (_c0 - _ht.WINDOW) >= 0:
                        w_eff = _c0 - _ht.WINDOW
                    if w_eff != w:
                        print(f"[{TAG}] hand-tie previs {_si + 1}: shifted window {_wk + 1} "
                              f"slice f{w}-{w + _ht.WINDOW - 1} -> f{w_eff}-{w_eff + _ht.WINDOW - 1} "
                              f"to avoid internal cut at f{_c0}", flush=True)
                pics.append(_p_imgs[w_eff:w_eff + _ht.WINDOW].clone())
                if w_eff >= _ht.GRID and not any(w_eff - _ht.GRID < c <= w_eff for c in _cuts):
                    # 17-frame (5-token) causal 3D-VAE warm-up prefix before window `w`
                    # so `vae.encode` encodes the 22-frame window mid-stream rather
                    # than cold at Frame 0 (zero-padded).
                    warm_pics[_wk] = _p_imgs[w_eff - _ht.GRID:w_eff + _ht.WINDOW].clone()
                if not ht_speaks[_si][_wk]:
                    # Picture only: the previs's sound here is a line nobody wrote.
                    snds.append(None)
                    continue
                _a0, _ad = _ht.window_audio(w_eff)
                _s0 = int(round(_a0 * _p_sr))
                _s1 = _s0 + int(round(_ad * _p_sr))
                snds.append({"waveform": _p_wav[..., _s0:_s1].contiguous(),
                             "sample_rate": _p_sr})
            if _chain:
                # Window 0 is the real thing, not the previs's copy of it: hop i
                # then opens on exactly the frames the film has before the join.
                # Hand-tie sound carry: the picture stays the previs's own window 0,
                # so no rendered picture crosses into the section; only the sound
                # is the real thing.
                if not _ht.SEAM_SOUND_ONLY:
                    pics[0] = prev_imgs[-_ht.WINDOW:].clone()
                if _prev_w_end is not None and tuple(_prev_w_end.shape[1:3]) == tuple(pics[0].shape[1:3]):
                    pics[0] = _prev_w_end.clone()
                    if _prev_w_warm is not None and tuple(_prev_w_warm.shape[1:3]) == tuple(pics[0].shape[1:3]):
                        warm_pics[0] = _prev_w_warm.clone()
                if prev_audio is not None and (not bool(_ht.PREVIS_MUTE) or any(ht_speaks[_si])):
                    snds[0] = {"waveform": prev_audio["waveform"].clone(),
                               "sample_rate": int(prev_audio["sample_rate"])}
            ht_windows[_si] = (pics, snds)
            ht_warm_windows[_si] = warm_pics
            ht_previs_info.append((_si + 1, _p_len, _lay["windows"], pblock))
            if previs_only:
                ht_previs_media.append((_p_imgs, _p_wav, _p_sr))

        # Previs first (10-28). Every section's previs is rendered and gated BEFORE
        # the first hop, by running this same call as dry_run=previs: a previs that is
        # not one take stops the run in its first minutes, while someone is there,
        # and a run that passes renders its hops unattended. The hops then load each
        # previs from the cache. Only when every continuing section is muted (its
        # previs reads no hop sound) and the hop cache is on, so nothing renders twice.
        if (ht and _HT_PREVIS_FIRST and not previs_only and not dry and hop_store is not None
                and len(_shots_full) > 1
                and not getattr(self, "_htc_previs_pass", False)
                and all(not ht_chained[_s] or (bool(_ht.PREVIS_MUTE) and not any(ht_speaks[_s]))
                        or locked is not None for _s in range(len(ht_sections)))):
            print(f"[{TAG}] hand-tie: rendering all {len(ht_sections)} previs first, then the hops",
                  flush=True)
            self._htc_previs_pass, self._htc_gate_fails = True, []
            try:
                self.run(**dict(_run_args, dry_run="previs"))
            finally:
                self._htc_previs_pass = False
            _fails, self._htc_gate_fails = self._htc_gate_fails, []
            if _fails:
                raise RuntimeError(f"{TAG}: stopped before any hop rendered: " + " | ".join(_fails))
            print(f"[{TAG}] hand-tie: every previs is one take; rendering the hops", flush=True)

        _compiled_specs = {}

        def _compile_hop_step(i, block, prev_subjects, cur_prev_imgs=None):
            shot = shots[i] or {}
            hop_length = lengths[i]
            # ht_seam_fix v2 (tail discard): a hop with a next hop renders
            # SEAMFIX_TAIL_EXTRA more frames and drops them after sampling, so its
            # bright, griddy last 22 frames are never delivered or handed on.
            # hop_length stays the delivered length: beat times and the film's
            # total are unchanged. See CLAUDE.md "ht_seam_fix v2".
            _xtra = (_ht.SEAMFIX_TAIL_EXTRA
                     if (_sfix and i + 1 < len(_shots_full) and locked is None) else 0)
            render_length = hop_length + _xtra
            print(f"[{TAG}] hop {i + 1}/{n}..."
                  + (f" (renders {render_length}f, drops the last {_xtra})" if _xtra else ""),
                  flush=True)
            _vit_cache.report(_vit_st)   # running total, VIT_CACHE only
            # Computed HERE, not beside the sampler where it used to be. A
            # restart is a chain start, and almost everything that makes a hop
            # a start rather than a continuation -- which references ride it,
            # whether the previous frame is pinned as <Picture 1>, whether the
            # prompt says "opens already in progress" -- is decided in the two
            # hundred lines below this point. Deciding `hop_restart` after all
            # of them meant a restart hop was assembled as a continuation and
            # only then handed the photograph, which is how it ended up being
            # told it continues from pinned frames it does not have.
            hop_restart = i > 0 and str(shot.get("anchor") or "") == "restart"
            hop_start = (i == 0 and not extend_on) or hop_restart
            hop_is_start = hop_start
            # Whether the master drops this hop's first `overlap` frames. Equal
            # to `not hop_is_start` except under hand_tie, where every hop is
            # ASSEMBLED as a start (it reads no other hop) yet still overlaps its
            # predecessor by one window and is cut inside it.
            hop_trims = not hop_start
            _wt_window = str(pin_mech) == "sand_tie" and not swap and WT_TAKE_SHOT
            if len(_shots_full) <= 1:
                _wt_window = False
            if ht or _wt_window:
                hop_is_start = True
            # Restart lead-in: see RESTART_LEAD_IN.
            _lead = (int(RESTART_LEAD_IN)
                     if (hop_restart and int(RESTART_LEAD_IN) > 0 and not ht and not _wt_window
                         and not swap and start_image is None and dlg is None
                         and not upsample_on)
                     else 0)
            if _lead:
                render_length += _lead
                print(f"[{TAG}] hop {i + 1}: restart lead-in: renders {render_length}f, "
                      f"drops the first {_lead} (beat times +{_lead / float(FPS):.3f}s)",
                      flush=True)
            if hop_restart:
                print(f"[{TAG}] hop {i + 1}: ANCHOR RESTART -- start image is "
                      f"frame 0, the previous hop is not relayed", flush=True)
            # The same lint the writer's `validate` runs, on the queue, for a
            # plan nobody generated. A hand-written beat written in the official
            # `<d>` form overruns its hop exactly as a generated one does, and
            # here the only place left to say so is before this hop spends its
            # minutes. Warn, never raise: the seconds are an estimate at
            # SPEECH_WPS and the author is the one who knows the delivery.
            for _w in _planner.dialogue_warnings(shot.get("beat"),
                                                 hop_length / float(FPS)):
                if "run LONG" in _w and _take.flows(blocks[i]):
                    continue             # filled on purpose; take.flow says when it cannot fit
                print(f"[{TAG}] hop {i + 1}: {_w}", flush=True)

            # With a register, this hop's refs are only the ones active on it.
            # shot.refs, when present, is the whole rail for this hop --
            # including the empty list, which is how you drop identity stills
            # on a pin-less restart without changing the rest of the chain.
            # Omitted keeps the register default: unscheduled stills ride
            # chain starts and stay off continuations under hop_script=next.
            hop_active = []
            hop_subject_prose = ""
            if ref_plan_refs:
                shot_refs = shot.get("refs")
                if shot_refs is not None:
                    hop_active = _refs.select_for_shot(
                        ref_plan_refs, shot_refs, _wired_slots)
                    print(
                        f"[{TAG}] hop {i + 1}: shot.refs "
                        + (", ".join("@" + t for t in shot_refs) or "(none)"),
                        flush=True,
                    )
                else:
                    hop_active = _refs.active_refs(
                        ref_plan_refs, i, _wired_slots)
                    # Continuation: omit shots[] = hop 1 only. Face/outfit plates
                    # of a different room (chain_00034) beat the pin as Pictures 1–3
                    # and hop 2 opened a new Ref2VA generate — commercial kitchen,
                    # apron gone. List hop numbers on a ref to ride later hops.
                    if not hop_is_start and str(hop_script) == "next":
                        dropped = [r["tag"] for r in hop_active if r.get("shots") is None]
                        hop_active = [r for r in hop_active if r.get("shots") is not None]
                        if dropped:
                            print(
                                f"[{TAG}] hop {i + 1}: unscheduled stills stay off "
                                f"this continue ({', '.join('@' + t for t in dropped)}); "
                                f"pin carries wardrobe and room",
                                flush=True,
                            )
                # People in the order they first speak on this hop, then the
                # silent ones, then places and props: <Picture k>, <Audio k> and
                # (Sk) all name the k-th speaker, the form of the three-voice hop
                # that held (Sulphur vtest ghfix). Hops whose first speaker sat at
                # <Audio 2>/(S2) mixed the voices (EP03 v7 hops 1, 4, 5, 6).
                _speak_order = _film_speakers[i] if i < len(_film_speakers) else []
                # Never under SWAP: its <Picture N> order is what the pins and
                # the contract's <Subject N> bindings were written against.
                if _speak_order and hop_active and not swap:
                    _rank = {s: k for k, s in enumerate(_speak_order)}
                    _reordered = [r for _k, r in sorted(
                        enumerate(hop_active),
                        key=lambda kr: (_rank.get(kr[1].get("subject"), len(_rank)), kr[0]))]
                    if [r["tag"] for r in _reordered] != [r["tag"] for r in hop_active]:
                        print(f"[{TAG}] hop {i + 1}: refs in speaking order: "
                              + ", ".join("@" + r["tag"] for r in _reordered), flush=True)
                    hop_active = _reordered
                hop_pictures = [r for r in hop_active if r.get("kind") != "video"]
                hop_mod_videos = [r for r in hop_active if r.get("kind") == "video"]
                base_images = {}
                hop_tag_pic_ords = {}
                hop_tag_vid_ords = {}
                hop_mod_video_tensors = []

                def _shot_target_yaw(sh_obj):
                    if not isinstance(sh_obj, dict):
                        return None
                    if sh_obj.get("yaw") is not None:
                        try:
                            return float(sh_obj["yaw"])
                        except (TypeError, ValueError):
                            pass
                    txt = " ".join(str(x or "") for x in (sh_obj.get("beat"), sh_obj.get("prose")))
                    return _refmod.infer_shot_yaw(txt)

                def _resolve_refmod_hop_entries(row, hop_idx, target_yaw=None):
                    entry = refmod_row_entries[row["slot"]]
                    eff_s = float((row.get("shot_strengths") or {}).get(str(hop_idx + 1), row.get("strength", 1.0)))
                    sc = entry["step_curve"]
                    items = entry["items"]
                    picked_idx = list(range(len(items)))
                    narrowed = False
                    if not row.get("members") and len(items) > 2 and target_yaw is not None:
                        cand_meta = [dict(it["loaded"]) for it in items]
                        sel = _refmod.select_members_by_yaw(cand_meta, target_yaw=target_yaw, max_views=2)
                        if sel and len(sel) < len(items):
                            picked_idx = sel
                            narrowed = True
                            print(f"[{TAG}] hop {hop_idx + 1}: @{row['tag']} yaw={target_yaw:g}° -> "
                                  f"members {picked_idx} of {len(items)}", flush=True)
                    ck = (row["slot"], round(eff_s, 4), sc, tuple(picked_idx))
                    if ck in _refmod_hop_cache:
                        return _refmod_hop_cache[ck]
                    imgs_out, vids_out = [], []
                    same_as_row = round(eff_s, 4) == round(float(row.get("strength", 1.0)), 4)
                    for m_i, item_idx in enumerate(picked_idx):
                        item = items[item_idx]
                        blks = _refmod.visual_blocks(item["loaded"], eff_s, step_curve=sc)
                        if not blks:
                            continue
                        px = item["pixels"] if (m_i == 0 and same_as_row and not narrowed) else item["pixels"].clone()
                        if item["loaded"]["kind"] == "image":
                            refmod_image_blocks[id(px)] = blks
                            imgs_out.append(px)
                        else:
                            refmod_video_blocks[id(px)] = blks
                            vids_out.append(px)
                    res_tup = (imgs_out, vids_out, picked_idx if narrowed else None)
                    _refmod_hop_cache[ck] = res_tup
                    return res_tup

                _hop_yaw = _shot_target_yaw(shot)
                _hop_yaw_picks = {}
                for r in hop_active:
                    if r["slot"] in refmod_row_entries:
                        imgs_e, vids_e, _ypicks = _resolve_refmod_hop_entries(r, i, target_yaw=_hop_yaw)
                        if _ypicks is not None:
                            _hop_yaw_picks[r["slot"]] = _ypicks
                        if imgs_e:
                            ords_here = []
                            for px in imgs_e:
                                base_images[f"ref_image_{len(base_images) + 1}"] = px
                                ords_here.append(len(base_images))
                            hop_tag_pic_ords[r["tag"]] = ords_here[0] if len(ords_here) == 1 else ords_here
                        if vids_e:
                            for px in vids_e:
                                hop_mod_video_tensors.append((r, px))
                    elif r.get("kind") != "video":
                        base_images[f"ref_image_{len(base_images) + 1}"] = slot_images[r["slot"]]
                        hop_tag_pic_ords[r["tag"]] = len(base_images)
                    else:
                        hop_mod_video_tensors.append((r, slot_videos[r["slot"]]))
                base_images = base_images or None
            else:
                base_images = ref_images
                if not hop_is_start and str(hop_script) == "next":
                    print(
                        f"[{TAG}] hop {i + 1}: identity stills stay off this "
                        "continue (no shots[] schedule); pin carries wardrobe "
                        "and room",
                        flush=True,
                    )
                    base_images = None

            if ref_plan_refs:
                pass
            else:
                hop_pictures = []
                hop_mod_videos = []
                hop_mod_video_tensors = []
                hop_tag_pic_ords = {}
                hop_tag_vid_ords = {}
                _hop_yaw_picks = {}
            # Guided swap (Alissonerdx BFS `guide_latent_only: true`): the guide
            # clip goes onto MiniMaxH3AddGuide (minimax_keyframes), NOT into
            # MiniMaxH3ReferenceToVideo (minimax_refs). Passing the 243-frame
            # clip into minimax_refs adds ~53k identity tokens of the original
            # performer against ~720 tokens of the reference still, causing the
            # original person to overpower the swap.
            hop_video_seed = ({} if (swap and reference_video is not None)
                              else dict(base_videos or {}))
            # Soundtracks pair with clips BY ORDINAL, so this dict has to be
            # grown in lockstep with the one above -- `ref_video_audio_2`
            # belongs to `ref_video_2` and to nothing else.
            hop_video_audios = ({} if (swap and reference_video is not None)
                                else dict(base_video_audios or {}))
            # A mod's voice is NOT fused onto its clip as a soundtrack. It
            # was, and a `video_audio` block reads as "this person saying
            # these words": the woman opened a single hop with a second of
            # the ElevenLabs script before her own <d> line (2026-09-23).
            # Core also trims the clip to a fraction of a second and the
            # sound not at all. The voice goes beside, as a timbre
            # reference, the same as a still's -- see `hop_ref_audios`.
            for _vr_row, _vr_px in hop_mod_video_tensors:
                _vn = len(hop_video_seed) + 1
                hop_video_seed[f"ref_video_{_vn}"] = _vr_px
                # A multi-clip RefMod is named by its FIRST clip, as a multi-still
                # one is by its first picture; the last clip used to overwrite it.
                hop_tag_vid_ords.setdefault(_vr_row["tag"], _vn)
            video_ords = (dict(hop_tag_vid_ords) if ref_plan_refs else {})
            hop_images = base_images
            hop_videos = hop_video_seed or None
            live_p = live_v = None
            still_shift = 0
            # Not on a restart. Pinning the previous hop's last frame as
            # <Picture 1> is the definition of a continuation, and a restart
            # takes NOTHING from the previous hop -- the branch at the sampler
            # says so in as many words. It was still handing over the tail here.
            # windowed: no hop hands another its frames (they don't exist yet).
            if not hop_is_start and not windowed:
                hop_images, live_p, hop_videos, live_v = _attach_pin_to_qwen(
                    str(pin_to_qwen), base_images, hop_video_seed,
                    cur_prev_imgs[-1:] if cur_prev_imgs is not None else None,
                    cur_prev_imgs[-overlap_n:] if cur_prev_imgs is not None else None,
                )
                if live_p == 1:
                    still_shift = 1
                if not hop_images:
                    hop_images = None
                if not hop_videos:
                    hop_videos = None

            # Who this hop is holding: its own subjects, plus whoever the pin
            # hands it. A chain start is handed nobody, so it holds only its
            # own -- and because this is what seeds `prev_subjects`, a person
            # carried through a still-less hop stays carried, which is the
            # case `continuity_line` exists for.
            hop_subjects = {r["subject"] for r in hop_active
                            if r["subject"] is not None}
            # A hard cut on a continuation (the pin is only frame 0, then a new
            # scene) carries nobody across: only the people on this hop's refs.
            _hop_cut = (not hop_is_start and str((shot.get("directives") or {})
                                                .get("join") or "") == "hard_cut")
            carried_subjects = (hop_subjects if (hop_is_start or _hop_cut)
                                else hop_subjects | prev_subjects)
            prev_subjects = carried_subjects

            # One ordinal map for this hop. The prompt's <Picture N> citations
            # and the identity lock's ordinals have to agree, and computing the
            # same shift twice is exactly how they drift apart. `p`, not `n` --
            # `n` is the hop count in the enclosing scope.
            hop_ords = dict(hop_tag_pic_ords) if ref_plan_refs else _refs.ordinals(hop_pictures)
            if still_shift:
                hop_ords = {
                    t: ([x + still_shift for x in p] if isinstance(p, (list, tuple)) else p + still_shift)
                    for t, p in hop_ords.items()
                }
            if ref_plan_refs:
                # Plan-wide subjects so @hero_face still resolves when that
                # photograph is off this hop.
                # Names, not ordinals, on a CONTINUATION. `subject_definitions:`
                # rides every chain START, so a `<Subject N>` on one has its
                # antecedent in its own encode; on a continuation it does not --
                # the dangling-token defect that turned an undescribed "the
                # bowl" into a steel one. `continuity_line` rides every
                # continuation hop and is what the name binds to.
                if swap:
                    _subj_map = _swap_subject_bindings(block, hop_pictures)
                    block = _align_swap_prompt_for_guide(
                        block, hop_pictures, hop_ords, swap_subj_map=_subj_map)
                else:
                    _subj_map = _refs.subjects(ref_plan_refs)
                block = _refs.resolve_tags(
                    block, hop_ords, _subj_map,
                    where=f"shot {i + 1}",
                    declared={r["tag"] for r in ref_plan_refs},
                    subject_names=({k: (v or {}).get("name")
                                    for k, v in (ref_subjects or {}).items()}
                                   if not hop_is_start else None),
                    video_map=video_ords)
                if hop_is_start:
                    hop_subject_prose = _refs.subject_prose(
                        hop_active, ref_subjects, video_ords)
            elif swap:
                block = _align_swap_prompt_for_guide(
                    block, hop_pictures, hop_ords)
            if hop_is_start and hop_subject_prose and not _d.is_full_h3_prompt(block):
                block = hop_subject_prose + "\n\n" + block
            # Hop 1 has no _assemble_next to fold this into. A full H3 block is
            # the author's own prompt end to end, so it is left alone there --
            # the same rule subject_prose follows two lines up.
            if hop_is_start and refvid_line and not _d.is_full_h3_prompt(block):
                block = block.rstrip() + "\n\n" + refvid_line
            if str(hop_script) == "next" and not hop_is_start:
                n_stills = len(base_images or {})
                # With a register wired, only the subject-bearing refs are
                # identities; a setting or prop plate must not be declared one.
                id_ords = None
                n_subj = None
                if hop_active:
                    # `subject is not None` on its own is not enough. The
                    # canonical outfit ref (README) carries a subject AND
                    # retention `partially_copy`, so it was being declared "the
                    # only identity ... that face, bone structure, and hairstyle
                    # match the photograph exactly" -- asserted about a
                    # photograph of a garment. Only a fully_preserved still is a
                    # face plate. refs.py already defaults a subject-bearing ref
                    # to fully_preserved, so an ordinary identity reference is
                    # unaffected by this narrowing; a wardrobe or setting plate
                    # stops being called a person.
                    faces = [r for r in hop_pictures
                             if r["subject"] is not None
                             and r["retention"] == "fully_preserved"
                             and r["tag"] in hop_ords]
                    id_ords = []
                    for r in faces:
                        _p = hop_ords[r["tag"]]
                        if isinstance(_p, (list, tuple)):
                            id_ords.extend(_p)
                        else:
                            id_ords.append(_p)
                    # Counted over this hop, not the whole plan. Counting
                    # plan-wide while listing only this hop's ordinals is how a
                    # single scheduled still produced "<Picture 2> are the only
                    # identities" -- the plural that has rendered two people
                    # from one reference.
                    n_subj = len({r["subject"] for r in faces}) or None
                elif ref_plan_refs:
                    # Pin-only hop: no identity to lock. _identity_lock returns
                    # "" on an empty ordinal list whatever the count says.
                    id_ords = []
                # Plan-wide, not per-hop: a character in the chain is in
                # the chain whether or not their photograph rides this hop.
                # This is the text that has to survive hop 5 of the showcase,
                # which schedules no references at all.
                # `carried_subjects`, NOT every subject in the register.
                # This line says "X continues, <wardrobe>" about each person
                # it is given, and at cfg 1.0 there is no negative branch, so
                # every name in it is additive -- naming someone puts them in
                # the frame. Built plan-wide it was correct for a one- or
                # two-hander and catastrophic past that: an eight-character
                # register told hop 2 that all eight continue, with wardrobe,
                # and the model duly rendered the whole cast standing in a
                # row. Seed-independent, because the register is not the seed.
                #
                # The rationale for reaching beyond `hop_active` still holds
                # -- a person the pin carries with no still riding must be
                # named -- and `carried_subjects` keeps exactly that and
                # nothing more.
                hop_continuity = _refs.continuity_line(
                    ref_subjects, carried_subjects) if ref_plan_refs else ""
                # What each still riding THIS hop is for. Hop 1 gets this from
                # subject_prose; without it here a scheduled still reaches the
                # encoder as an uncited photograph with no stated role, and a
                # Ref2VA model handed a picture and no reason for it renders the
                # picture. `hop_ords`, not fresh ordinals -- the live frame is
                # <Picture 1> on every continuation hop.
                hop_retention = _refs.retention_prose(
                    hop_active, hop_ords, video_ords)
                hop_wardrobe = any(r["retention"] == "partially_copy"
                                   for r in hop_active)
                block = _assemble_next(
                    block,
                    live_picture=live_p,
                    live_video=live_v,
                    n_stills=n_stills,
                    identity_ordinals=id_ords,
                    n_subjects=n_subj,
                    tail=(shot.get("directives") or {}).get("tail"),
                    continuity=hop_continuity,
                    retention=hop_retention,
                    wardrobe=hop_wardrobe,
                    refvid=refvid_line,
                    cut=str((shot.get("directives") or {}).get("join") or "") == "hard_cut",
                )
                _detail(f"[{TAG}] hop {i + 1} next-beat assembled "
                      f"(Picture {live_p}, Video {live_v}, "
                      f"{len(id_ords or [])} identity stills of {n_stills}, "
                      f"continuity {len(hop_continuity)} chars, "
                      f"retention {len(hop_retention)} chars"
                      f"{', wardrobe plate' if hop_wardrobe else ''})",
                      flush=True)

            elif not hop_is_start and hop_active:
                # Verbatim mode assembles nothing -- the author owns the text --
                # so the retention block above is not injected here. But a still
                # scheduled onto this hop and never named in it reaches the
                # encoder as the same uncited photograph, authored rather than
                # assembled. Say so rather than silently rendering it.
                def _has_tag_cite(r_tag):
                    if r_tag not in hop_ords:
                        return False
                    _p = hop_ords[r_tag]
                    if isinstance(_p, (list, tuple)):
                        return any(f"<Picture {x}>" in block for x in _p)
                    return f"<Picture {_p}>" in block
                uncited = [r["tag"] for r in hop_active if r["tag"] in hop_ords and not _has_tag_cite(r["tag"])]
                if uncited:
                    print(f"[{TAG}] hop {i + 1}: "
                          + ", ".join("@" + t for t in uncited)
                          + " rides this hop but is never cited in its prompt. "
                          "An uncited reference tends to be rendered as the "
                          "shot; name it with its @tag, or take it off this "
                          "hop in the rail.", flush=True)

            # Voice is hop-1 only under hop_script=next. The pin already
            # carries hop 1's spoken audio; leaving the clip on hop 2 as a
            # second <Audio 1> with no line to attach to is what put a
            # 1.35 s male take into the last second of chain_00038 while
            # the written line still followed the woman's face.
            # `voice_every_hop` lifts it deliberately; `_voice_rides_hop`
            # holds the reasoning and why `speaking` is not the same risk
            # as `on`.
            _voice_lift = _voice_rides_hop(voice_every_hop, block)
            # a sand_tie window is assembled as a start like a hand-tie hop, and like one a
            # quiet window keeps the voice off (a timbre clip with no line makes it talk)
            _voice_start = _start_carries_voice(hop_is_start, ht or _wt_window,
                                                voice_every_hop, block)
            hop_voice = voice is not None and (
                _voice_start or str(hop_script) != "next" or _voice_lift)
            if (ht or _wt_window) and hop_is_start and not _voice_start and (
                    voice is not None or slot_voices):
                print(f"[{TAG}] hop {i + 1}: " + ("hand-tie hop" if ht else "sand_tie window")
                      + " with no spoken line; the voice stays off it", flush=True)
            elif not hop_is_start and voice is not None and not hop_voice:
                _why = ("no spoken line in this beat"
                        if str(voice_every_hop) == "speaking"
                        else "pin carries the spoken audio; "
                             "voice_every_hop=speaking rides it")
                print(
                    f"[{TAG}] hop {i + 1}: voice ref stays off this continue "
                    f"({_why})",
                    flush=True,
                )
            elif not hop_is_start and voice is not None and _voice_lift:
                print(
                    f"[{TAG}] hop {i + 1}: voice ref rides this continue "
                    f"(voice_every_hop={voice_every_hop})",
                    flush=True,
                )
            # <Audio N> is positional, and core emits every clip's soundtrack
            # BEFORE any standalone voice. So the global voice stops being
            # <Audio 1> the moment a reference clip carries sound -- it was
            # cited as <Audio 1> unconditionally, which pointed that sentence
            # at the clip's track instead. Walk core's own iteration order.
            _audio_n = 0
            _voice_ords = {}
            _voice_clip = {}   # tag -> the clip sent as its <Audio N> (AUTO_TIMBRE_WORDS)
            _vid_key_tag = {f"ref_video_{_v}": _t for _t, _v in video_ords.items()}
            for _k in (hop_videos or {}):
                _suffix = _k.rsplit(chr(95), 1)[-1]
                if f"ref_video_audio_{_suffix}" not in hop_video_audios:
                    continue
                _audio_n += 1
                if _k in _vid_key_tag:
                    _voice_ords[_vid_key_tag[_k]] = _audio_n
            hop_ref_audios = {}
            if hop_voice:
                for _a in (ref_audios or {}).values():
                    hop_ref_audios[f"ref_audio_{len(hop_ref_audios) + 1}"] = _prep_voice(_a)
            _voice_ord = _audio_n + 1 if hop_ref_audios else 0
            _audio_n += len(hop_ref_audios)
            # Row voices obey the same gate as `voice_file`. A row that rides
            # all seven hops used to carry its recording onto all seven, and
            # a quiet hop fills its leftover frames with whatever it is shown.
            _row_voice_on = (_voice_start or str(hop_script) != "next"
                             or _voice_lift)
            _hop_voice_tags = []
            _row_slot = {r["tag"]: r["slot"] for r in (hop_active or [])}
            _audio_only_slots = set(slot_voices) - _wired_slots
            if _audio_only_slots and ref_plan_refs:
                if shot.get("refs") is not None:
                    _hop_audio_only = _refs.select_for_shot(
                        ref_plan_refs, shot["refs"], _audio_only_slots)
                else:
                    _hop_audio_only = _refs.active_refs(
                        ref_plan_refs, i, _audio_only_slots)
                    if not hop_is_start and str(hop_script) == "next":
                        _hop_audio_only = [
                            r for r in _hop_audio_only if r.get("shots") is not None
                        ]
            else:
                _hop_audio_only = []
            _hop_voice_rows = (
                list(hop_pictures) + list(hop_mod_videos) + list(_hop_audio_only)
            )
            # <Audio k> = (Sk) across ALL voice rows, not per kind: a video
            # RefMod or an audio-only row that speaks first used to land after
            # every still, so its <Audio N> and its (Sx) disagreed.
            _vrank = {s: k for k, s in enumerate(
                _film_speakers[i] if i < len(_film_speakers) else [])}
            if _vrank:
                _hop_voice_rows = [r for _k, r in sorted(
                    enumerate(_hop_voice_rows),
                    key=lambda kr: (_vrank.get(kr[1].get("subject"), len(_vrank)), kr[0]))]
            for _pr in _hop_voice_rows:
                _rv = slot_voices.get(_pr["slot"])
                if _rv is None:
                    continue
                # A voice on a hop where its person says nothing turns into
                # speech, and shifts every <Audio N> after it. When the hop has
                # lines, only the people who say them get their voice.
                _here = _film_speakers[i] if i < len(_film_speakers) else set()
                if (_here and _pr.get("subject") is not None
                        and _pr["subject"] not in _here):
                    print(f"[{TAG}] hop {i + 1}: @{_pr['tag']} voice off: no line of "
                          f"theirs on this hop", flush=True)
                    continue
                if not _row_voice_on:
                    if hop_is_start:  # hand-tie, quiet: said once above
                        continue
                    print(f"[{TAG}] hop {i + 1}: @{_pr['tag']} voice stays off "
                          f"this continue (voice_every_hop={voice_every_hop})",
                          flush=True)
                    continue
                _hop_voice_tags.append(_pr["tag"])
                _rv = _prep_voice(_rv, refmod_audio_blocks)
                _voice_clip[_pr["tag"]] = _rv
                hop_ref_audios[f"ref_audio_{len(hop_ref_audios) + 1}"] = _rv
                _audio_n += 1
                _voice_ords[_pr["tag"]] = _audio_n
            hop_ref_audios = hop_ref_audios or None
            # One line per hop, so a lost timbre can be told from a voice never sent.
            print(f"[{TAG}] hop {i + 1}: voice ref "
                  + ((", ".join(["voice_file"] * bool(_voice_ord) + ["@" + t for t in _hop_voice_tags])
                      + f" attached ({len(hop_ref_audios)} clip(s) as <Audio>)")
                     if hop_ref_audios else "none attached")
                  + f" (voice_every_hop={voice_every_hop})", flush=True)

            if _voice_ord and f"<Audio {_voice_ord}>" not in block:
                block = (
                    block.rstrip()
                    + f"\n\nThe speaker\'s voice follows "
                      f"<Audio {_voice_ord}> as a timbre reference."
                )
            # One binding per row voice, affirmative and without pronouns,
            # tying a timbre to a person rather than leaving the model to
            # guess which of two faces owns which of two recordings. Where
            # it goes, and the speaker IDs it carries: `refs.bind_voices`.
            _bindings = []
            for _rr in list(hop_active) + list(_hop_audio_only):
                _ord = _voice_ords.get(_rr["tag"])
                if not _ord or f"<Audio {_ord}>" in block:
                    continue
                if _rr.get("subject"):
                    _who = f"<Subject {_rr['subject']}>"
                elif _rr["tag"] in video_ords:
                    _who = f"<Video {video_ords[_rr['tag']]}>"
                elif _rr["tag"] in hop_ords:
                    _op = hop_ords[_rr["tag"]]
                    _first_p = _op[0] if isinstance(_op, (list, tuple)) else _op
                    _who = f"<Picture {_first_p}>"
                else:
                    _who = "The speaker"
                _op = hop_ords.get(_rr["tag"])
                _bindings.append({"audio": _ord, "subject": _rr.get("subject"),
                                  "who": _who,
                                  "picture": (_op[0] if isinstance(_op, (list, tuple))
                                              else _op) if _op else None,
                                  # a pitch word only where the hop names none
                                  "timbre": (_voice_sep.timbre_words(_voice_clip[_rr["tag"]])
                                             if (AUTO_TIMBRE_WORDS and _rr["tag"] in _voice_clip
                                                 and not any(w in block.lower()
                                                             for w in _voice_sep.PITCH_WORDS))
                                             else None)})
            # Numbered per hop by first speech (S1 speaks first), matching the
            # speaking order the refs were put in above. Dialogue continuations
            # no longer hear the previous hop's sound, so no ID carries over.
            if _bindings:
                _starts = ([_m.start() for _m in re.finditer(r"<d>", block)]
                           + [_a for _a, _b in _planner.spoken_spans(block)])
                # A continuation's prose names people instead of <Subject N>
                # (resolve_tags), so the voice map and line IDs read the names.
                _vnames = (None if hop_is_start else
                           {int(k): (v or {}).get("name")
                            for k, v in (ref_subjects or {}).items()
                            if str(k).isdigit()})
                _spk_out = {}
                block = _refs.bind_voices(
                    block, _bindings, _starts, names=_vnames, out=_spk_out,
                    people=len({r.get("subject") for r in (hop_active or [])
                                if r.get("subject") is not None}))
                # The voice map as sent, one line per hop: read it against the
                # script when voices land on the wrong people.
                print(f"[{TAG}] hop {i + 1}: voices "
                      + ", ".join(f"<Audio {b['audio']}> = "
                                  + (f"Subject {b['subject']}" if b.get("subject") else b["who"])
                                  + (f" ({_spk_out[b['subject']]})"
                                     if b.get("subject") in _spk_out else "")
                                  for b in _bindings), flush=True)

            # Outermost, after everything the chain adds: a LoRA trigger has to
            # be the first thing the encoder reads and a trailing camera/body
            # clause the last, and on hop 2+ the airlock and closer otherwise
            # bury both. Applied here, before the key and the encode, so the
            # cache, info and the upsampler all see the same text. Empty
            # strings leave the block byte-identical, so old keys still hit.
            if _lead:
                # The delivered hop starts _lead frames into the render.
                block = _shift_timestamps(block, _lead / float(FPS))
            _pre = str(prompt_prefix or "").strip()
            _suf = str(prompt_suffix or "").strip()
            if _pre:
                # a block that opens on an official field keeps the field at a line start
                _sep = ("\n\n" if (_d.is_full_h3_prompt(block)
                                   or block.lstrip().startswith("subject_definitions:")) else " ")
                block = _pre + _sep + block.lstrip()
            if _suf:
                block = block.rstrip() + " " + _suf

            return {
                "block": block, "shot": shot, "hop_length": hop_length,
                "_xtra": _xtra, "_lead": _lead, "render_length": render_length,
                "hop_restart": hop_restart, "hop_is_start": hop_is_start,
                "hop_start": hop_start,
                "hop_trims": hop_trims, "_wt_window": _wt_window,
                "hop_active": hop_active, "hop_subject_prose": hop_subject_prose,
                "hop_pictures": hop_pictures, "hop_mod_videos": hop_mod_videos,
                "base_images": base_images, "hop_images": hop_images,
                "hop_videos": hop_videos, "hop_video_audios": hop_video_audios,
                "hop_ref_audios": hop_ref_audios, "hop_ords": hop_ords,
                "video_ords": video_ords, "hop_voice": hop_voice,
                "_hop_voice_tags": _hop_voice_tags, "_row_slot": _row_slot,
                "_voice_ord": _voice_ord, "_bindings": _bindings,
                "_pre": _pre, "_suf": _suf, "prev_subjects": prev_subjects,
                "_hop_yaw_picks": _hop_yaw_picks,
            }

        _build_hop_payload = None
        if hop_store is not None:
            def _build_hop_payload(i, sp, cur_prev_sampled):
                block = sp["block"]
                shot = sp["shot"]
                hop_length = sp["hop_length"]
                _xtra = sp["_xtra"]
                render_length = sp["render_length"]
                hop_restart = sp["hop_restart"]
                hop_is_start = sp["hop_is_start"]
                hop_active = sp["hop_active"]
                base_images = sp["base_images"]
                hop_images = sp["hop_images"]
                _hop_voice_tags = sp["_hop_voice_tags"]
                _row_slot = sp["_row_slot"]
                video_ords = sp["video_ords"]
                hop_voice = sp["hop_voice"]
                _hop_yaw_picks = sp.get("_hop_yaw_picks") or {}
                pin_mech_pred = ("hand_tie" if ht
                                 else "none" if hop_restart
                                 else _pin_mech_for(i, overlap_n, cur_prev_sampled,
                                                    mode=str(pin_mech), extend_on=extend_on))
                _ab_hop = (bool(antiburn_name) and not hop_start
                           and pin_mech_pred == "motion_context")
                # `None`, not prev_key, on a restart: the hop genuinely does
                # not depend on its predecessor, so chaining it would re-render
                # every restart whenever anything earlier moved -- and later
                # hops should chain from the restart, which they do because
                # this key becomes their prev_key.
                hop_payload = {
                    "chain": chain_salt,
                    "block": block,
                    "len": hop_length,
                    "steps": int(shot.get("steps") or steps),
                    "seed": (int(shot["seed"]) if shot.get("seed") is not None
                             else ((int(seed) + i) if seed_per_shot else int(seed))),
                    "tags": [r["tag"] for r in hop_active],
                    # The reference PIXELS this hop is handed, not the whole
                    # rail (see chain_salt). `base_images` is the pre-pin dict,
                    # which is the right thing on both paths: with a ref plan it
                    # is this hop's scheduled stills, without one it is every
                    # wired ref, and the pin frame it excludes is already
                    # accounted for by `prev_key`.
                    "refs": {k: _store.tensor_digest(t)
                             for k, t in sorted((base_images or {}).items())},
                    # Absent unless this hop cites a RefMod, so a still-only
                    # hop keeps the key it had before RefMods existed. The
                    # pixel digest above is the Qwen view; this is the stored
                    # latent and the strength that actually reach the DiT.
                    # `looks` only when the file keeps photographs: a video
                    # mod's Qwen view is not in `refs`, and a mod without
                    # looks keeps the key it had before they existed.
                    **({"refmods": [
                            {"tag": r["tag"],
                             "strength": round(float((r.get("shot_strengths") or {}).get(str(i + 1), r["strength"])), 4),
                             **({"step_curve": r["step_curve"]} if r.get("step_curve") and r.get("step_curve") != "full" else {}),
                             **({"members": r["members"]} if r.get("members") else {}),
                             **({"yaw_members": _hop_yaw_picks[r["slot"]]} if r["slot"] in _hop_yaw_picks else {}),
                             "latent": r.get("latent_digest"),
                             **({"audio_latent": r["audio_latent_digest"]} if r.get("audio_latent_digest") else {}),
                             **({"looks": r["looks_digest"]}
                                if r.get("looks_digest") else {})}
                            for r in hop_active if r.get("source") == "refmod"
                        ]} if any(r.get("source") == "refmod" for r in hop_active)
                       else {}),
                    # Same rule as the refs above: per hop, and absent when
                    # no row on this hop carries a voice, so every key
                    # written before row voices existed still hits.
                    # Only the voices this hop actually received, since the
                    # `voice_every_hop` gate can hold a row's voice back.
                    **({"voices": {t: _store.audio_digest(
                            slot_voices.get(_row_slot[t]))
                        for t in _hop_voice_tags}} if _hop_voice_tags else {}),
                    # What Qwen is shown apart from the DiT copy (qwen_view.py).
                    # Absent when nothing differs, so those keys still hit.
                    **({"qwen_view": _qv.key(hop_images)}
                       if _qv.key(hop_images) else {}),
                    # A mod voice used to be fused onto its clip. The same
                    # inputs now render it beside, so those hops must miss.
                    **({"voice_bind": "beside"}
                       if any(t in video_ords for t in _hop_voice_tags)
                       else {}),
                    # Per hop, not chain-wide: hop 2 after a hop-1 cache hit
                    # has no sampler latent and falls back to AddGuide, which
                    # is a different render of the same inputs.
                    "pin_mech": pin_mech_pred,
                    # Explicit, not implied by pin_mech="none": a restart also
                    # drops prev_key, and a key must say what produced it.
                    "restart": hop_restart,
                    # Only when it runs, so every other hop keeps its old key:
                    # a picture-only pin is a different render of the same
                    # inputs, and flipping the switch must miss.
                    **({"dlg_no_carry": True}
                       if (not hop_restart and _dlg_no_carry_for(i, pin_mech_pred))
                       else {}),
                    # CP-08 voice switches, only when one is on (old keys unchanged)
                    **({"voice_prep": [float(REF_AUDIO_ROPE_GAP or 0.0),
                                       bool(VOICE_FRAME_ALIGN), float(VOICE_TRIM_S or 0.0),
                                       bool(AUTO_TIMBRE_WORDS)]}
                       if (float(REF_AUDIO_ROPE_GAP or 0.0) > 0.0 or VOICE_FRAME_ALIGN
                           or float(VOICE_TRIM_S or 0.0) > 0.0 or AUTO_TIMBRE_WORDS)
                       else {}),
                    **({"vrow_curve": True} if _refmod.REFMOD_VROW_CURVE else {}),
                    # CP-14: keep/master now splice the source waveform (one-time miss
                    # for SWAP hops); the auto-generate switch changes silent clips.
                    **({"swap_audio": "v2" + ("+auto" if SWAP_AUDIO_AUTO_GENERATE else "")}
                       if swap else {}),
                    **({"ht_v2": float(HT_V2_TAIL_PROG)} if (ht and HT_V2) else {}),
                    # tied to a stored next hop: which one, so a re-tie re-renders
                    **({"keep_after": (hop_store.get_pointer(
                        str((shots[i + 1] or {}).get("id") or f"shot{i + 2}")) or "")}
                       if (shot.get("keep_after") and hop_store is not None
                           and i + 1 < len(shots)) else {}),
                    **({"anchor_carry": [float(_latents.CARRY_STRENGTH), bool(_latents.CARRY_MATCH_STD)]}
                       if TONE_ANCHOR_CARRY else {}),
                    **({"mc_tier_b": [float(MC_KEYSTONE_PROG), bool(MC_FREQ_FORCING),
                                      float(MC_FF_W_HI), float(MC_FF_UNTIL),
                                      float(MC_TRFLOW_SIGMA)]}
                       if (float(MC_KEYSTONE_PROG) > 0.0 or MC_FREQ_FORCING
                           or float(MC_TRFLOW_SIGMA) > 0.0) else {}),
                    # Only from hop 2. Hop 1 has no pin -- `_pin_mech_for`
                    # returns "none" for index 0 and the conditioning branch is
                    # `elif i > 0` -- so its frames cannot depend on these
                    # levers, and keying them in threw away a byte-identical
                    # cached hop 1 every time one was flipped. That is a third
                    # of the cost of every lever A/B, on the one hop nobody
                    # needed to re-render.
                    "pin_cond": ((pin_renorm_mode, round(pin_noise_v, 4), audio_ctx)
                                 if not hop_is_start else None),
                    # Same rule, moved out of chain_salt: how many frames the
                    # previous hop hands over changes this hop's conditioning
                    # and its trim, and nothing on a chain start. A restart
                    # is a start -- it neither pins nor trims -- so overlap
                    # cannot reach its pixels. `i > 0` here used to re-render
                    # every restart whenever overlap moved.
                    "overlap": (overlap_n if not hop_is_start else None),
                    # Tone, and the same "only from hop 2" rule again. The
                    # comment above `hop_store.put` explains why the mode is
                    # kept out of the key: the cache holds RAW hops, corrected
                    # afterwards, so switching modes need not invalidate them.
                    # That is true of the hop it corrects and false of the next
                    # one, because the corrected frames are what `prev_imgs`
                    # becomes and `prev_imgs` is the pin. Hop 2 rendered under
                    # anchor=still is a different render from hop 2 under
                    # anchor=off, and without this it was served either way --
                    # its key was byte-identical. Hop 1 has no pin, so it still
                    # survives every tone switch, which is the half of that
                    # claim that was always true.
                    # carry: this hop starts from a pulled pin, so its pixels
                    # differ; appended only when on, so every old key holds.
                    "tone": (((tone_mode, round(float(tone_anchor), 4),
                               str(tone_anchor_ref)) + (("carry",) if carry_on else ()))
                             if not hop_is_start else None),
                    # Same rule. `_attach_pin_to_qwen` runs only when this hop
                    # has a predecessor pin, so a restart (hop_is_start) is
                    # keyed like hop 1: the setting cannot reach its pixels.
                    "pin_qwen": (str(pin_to_qwen) if not hop_is_start else None),
                    # Whether this hop actually received the voice tensor.
                    # chain_salt already digests the file; without this a hop 2
                    # rendered with the clip on would be served to a later run
                    # that kept it off.
                    "voice_on": hop_voice,
                }
                # last_frame_guide reaches EVERY hop, including hop 1, so it
                # is not gated on hop_is_start. Only present when on: adding
                # "off" would move every existing cache key and break the
                # default-off byte-identical claim.
                _lfg = _last_frame_guide_key_field(last_frame_guide, i, shots)
                if _lfg is not None:
                    hop_payload["last_frame_guide"] = _lfg
                # The refine reaches EVERY hop, hop 1 included -- it runs after
                # every sampler, and under `full` it rewrites hop 1's delivered
                # pixels while under `pin_only` it rewrites the latent hop 1
                # hands forward. So a refine run must never be served a hop
                # cached by an `off` run; that is the whole A/B, silently void.
                # Present only when on, for the same reason last_frame_guide is:
                # adding "off" would move every existing cache key.
                if split_on:
                    # Only what split reads. Its own key space: a split hop is
                    # neither an off hop nor a refined one.
                    hop_payload["refine"] = [
                        "split", _split_k(refine_steps, hop_payload["steps"]),
                        str(refine_sampler), refine_model_fp, SPLIT_EXTEND]
                elif str(hop_refine) != "off":
                    hop_payload["refine"] = [
                        str(hop_refine), round(float(refine_denoise), 4),
                        int(refine_steps), str(refine_sampler),
                        str(refine_scheduler), str(refine_cond),
                        str(refine_head), str(refine_audio),
                        str(refine_blend).strip(), str(refine_blend_interp),
                        refine_model_fp]
                    # Appended only for hop_tail, so a run pinned back to
                    # `denoise` keys exactly as it did before this mode
                    # existed -- same key, same frames, and an archived
                    # entry still hits. hop_tail gets its own key space
                    # because it really does sample different sigmas.
                    if str(refine_align) != "denoise":
                        hop_payload["refine"].append(str(refine_align))
                    hop_payload["refine"].append(
                        f"v2.4:denoise={_lowsig_target:.4f}:detail={refine_detail_sigma:g}:cap_high")
                    if hop_is_start:
                        hop_payload["refine"].append("skipped:start")
                    # pin_only skips the refine on the LAST hop (nothing reads
                    # its pin). That render is a different hop from the same
                    # shot refined, and the key has to say so: extend the chain
                    # and the old last hop is no longer last, so without this
                    # the cache served its unrefined render and the new hop
                    # pinned from a latent an uninterrupted run never makes.
                    if str(hop_refine) == "pin_only" and i >= n - 1:
                        hop_payload["refine"].append("skipped:last")
                if dlg is not None:
                    hop_payload["dialogue_lock"] = [
                        1, dlg["mode"],
                        dlg["src"]["digest"] if dlg["src"] is not None else "draft",
                        [_dlg.PRE_S, _dlg.POST_S, _dlg.HOLD_S, _dlg.FEATHER_S,
                         _dlg.ENERGY_DB, _dlg.WORD_GAP_S],
                        (None if dlg["src"] is not None
                         else [list(dlg["size"]), _ht.SOUND_TRIES])]
                if ht:
                    # The two windows, not the previous hop: a hand-tie hop reads
                    # nothing from its predecessor, so editing an earlier beat
                    # leaves it cached, and a new previs moves both digests.
                    _si, _k = ht_pos[i]
                    _wp, _ws = ht_windows[_si]
                    _tl = _k + 1 < len(_wp)
                    _hd = not _ht.free_head(_k, ht_chained[_si], start_image is not None)
                    hop_payload.update(_ht.hop_key_fields(
                        _store.tensor_digest(_wp[_k]) if _hd else None,
                        _store.tensor_digest(_wp[_k + 1]) if _tl else None,
                        _store.audio_digest(_ws[_k]) if _hd else None,
                        _store.audio_digest(_ws[_k + 1]) if _tl else None))
                    if _tl and HT_TAIL_HOLD and _k + 1 < len(ht_sections[_si]):
                        hop_payload["ht_tail_hold"] = "v1"
                    if i > 0 and _hd:
                        hop_payload["ht_inpaint"] = "v2.6"
                        if ht_mc:
                            hop_payload["ht_mc"] = "v3"
                    if sound_first:
                        # Which draft is kept depends on the canvas, the tries and
                        # whether anything listened.
                        hop_payload["sound_first"] = [sd_w, sd_h, _ht.SOUND_TRIES,
                                                      _hear.available() or "unchecked"]
                # No hop opens on another hop (ht_seam_source removed 2026-10-14).
                # The seam-fix branches below that read the previous hop stay inert.
                if _sfix:
                    hop_payload["ht_seam_fix"] = [8, bool(_ht.SEAMFIX_END_TIE), _ht.SEAMFIX_ANCHOR_STRENGTH_V2,
                                                  int(_xtra), _ht.SEAMFIX_LINE_START_S,
                                                  bool(sound_first), bool(_ht.SEAMFIX_PICTURE_ONLY),
                                                  bool(_ht.SEAMFIX_DRAFT_LOCK),
                                                  bool(_ht.SEAMFIX_TONE_MATCH), bool(_ht.SEAMFIX_ANCHOR)]
                if swap and reference_video is not None:
                    hop_payload["swap_guide"] = [
                        "viggle_remake_v1",
                        _remake_mode_kind(swap),
                        list(_swap_pins),
                        min(int(reference_video.shape[0]), int(render_length)),
                        bool(_vid_slots and _vid_slots[0][1] is not None and audio_vae is not None),
                    ]
                    if SWAP_VIDEO_FADE:
                        hop_payload["swap_vfade"] = [float(SWAP_VIDEO_FADE[0]), float(SWAP_VIDEO_FADE[1])]
                if MC_PIN_ENCODED and pin_mech_pred == "motion_context" and (i > 0 or extend_on):
                    hop_payload["mc_pin"] = "encoded_v1"
                if _ab_hop:
                    hop_payload["antiburn"] = [str(antiburn_name), ANTIBURN_STRENGTH,
                                               ANTIBURN_PLAIN_STEPS, "no_refine"]
                # A hop's own [dials: ...] changes its model past what model_fp saw.
                if shot.get("dials") and not ht and not windowed:
                    hop_payload["dials"] = json.dumps(shot["dials"], sort_keys=True)
                return hop_payload, pin_mech_pred, _ab_hop

        def _prewarm_specs(specs_list):
            _prewarm_ref2va_batch(
                specs_list, ref_vae, ref_audio_vae, clip=clip, model=model,
                skip_img_ids=refmod_image_blocks,
                skip_vid_ids=refmod_video_blocks,
                skip_aud_ids=refmod_audio_blocks,
            )

        if windowed and not dry and not previs_only and n > 0:
            _w_cur_ps = set(prev_subjects)
            _w_specs = []
            for _wj in range(n):
                _wsp = _compiled_specs.get(_wj)
                if _wsp is None:
                    _wsp = _compile_hop_step(_wj, blocks[_wj], _w_cur_ps, None)
                    _compiled_specs[_wj] = _wsp
                _w_cur_ps = _wsp["prev_subjects"]
                _w_specs.append((
                    int(width), int(height), int(_wsp["render_length"]), ref_image_size,
                    _wsp["hop_images"], _wsp["hop_videos"],
                    _wsp["hop_video_audios"], _wsp["hop_ref_audios"],
                ))
            _prewarm_specs(_w_specs)

        assembled = []
        # Upscale 2nd pass (12-16): the 2nd pass re-draws from the hop latents
        # and replaces the pass-1 film, so the LAST hop's pass-1 frames are never
        # delivered (no later hop pins on them). Only its sound is decoded, and it
        # is cached latent-only. Off whenever something reads those frames:
        # tone/anchor (the 2nd pass's master), hand_tie, swap, sand_tie windows.
        defer_last_decode = bool(boost_pass_on and not tone_on and not anchor_on
                                 and not ht and not swap and not windowed)
        deferred_decodes = []   # {"latent", "end", "n"}: decoded for real if the 2nd pass does not land
        # Per-hop steering dials (12-16): a beat's `[dials: ...]` tag replaces the
        # HTCSteeringDials node's dials for that hop only. One patched clone per
        # distinct tag; the run's own model comes back after the loop.
        _base_model = model
        _hop_dial_models = {}
        derope_on = str(derope or "off") == "on" and not dry and not previs_only
        _dr_spans, _dr_recs = {}, {}
        derope_note = ""
        if any((sh or {}).get("dials") for sh in (shots or [])) and (windowed or ht):
            print(f"[{TAG}] WARNING: per-hop [dials: ...] tags are ignored under "
                  f"{'sand_tie' if windowed else 'hand_tie'} (one sampling for the whole take); "
                  f"the dials node's settings apply to every hop.", flush=True)
        for i, block in enumerate(blocks):
            _hop_deferred = False   # this hop's frames are a stand-in (see defer_last_decode)
            _dr_ws = int(write_pos)   # de-rope: where this hop's own frames start in the master
            mm.throw_exception_if_processing_interrupted()
            _dlg_hop = None
            _dlg_open = []      # hand_tie: hop-clock windows the lock leaves to the previs
            _ht_tail_hold, _ht_tail_prior = 0, None   # per hop: never a previous hop's mask
            _seam_prev = False
            _sp = _compiled_specs.pop(i, None)
            if _sp is None:
                _sp = _compile_hop_step(i, block, prev_subjects, prev_imgs)
            _compiled_specs[i] = _sp
            block = _sp["block"]
            shot = _sp["shot"]
            _hd = (shot or {}).get("dials") if not (windowed or ht) else None
            if _hd:
                _hd_key = json.dumps(_hd, sort_keys=True)
                if _hd_key not in _hop_dial_models:
                    _hop_dial_models[_hd_key] = _sdials.apply_hop_dials(_base_model, _hd)
                model, _hd_sum = _hop_dial_models[_hd_key]
                print(f"[{TAG}] hop {i + 1} dials: {_hd_sum}", flush=True)
            else:
                model = _base_model
            hop_length = _sp["hop_length"]
            _xtra = _sp["_xtra"]
            _lead = int(_sp.get("_lead") or 0)
            render_length = _sp["render_length"]
            hop_restart = _sp["hop_restart"]
            hop_start = _sp["hop_start"]
            hop_is_start = _sp["hop_is_start"]
            hop_trims = _sp["hop_trims"]
            _wt_window = _sp["_wt_window"]
            hop_active = _sp["hop_active"]
            hop_subject_prose = _sp["hop_subject_prose"]
            hop_pictures = _sp["hop_pictures"]
            hop_mod_videos = _sp["hop_mod_videos"]
            base_images = _sp["base_images"]
            hop_images = _sp["hop_images"]
            hop_videos = _sp["hop_videos"]
            hop_video_audios = _sp["hop_video_audios"]
            hop_ref_audios = _sp["hop_ref_audios"]
            hop_ords = _sp["hop_ords"]
            video_ords = _sp["video_ords"]
            hop_voice = _sp["hop_voice"]
            _hop_voice_tags = _sp["_hop_voice_tags"]
            _row_slot = _sp["_row_slot"]
            _voice_ord = _sp["_voice_ord"]
            _bindings = _sp["_bindings"]
            _pre = _sp["_pre"]
            _suf = _sp["_suf"]
            prev_subjects = _sp["prev_subjects"]
            _push_preview(unique_id, f"hop {i + 1}/{n} sampling…", hop=i + 1, total=n,
                           frac=(write_pos / float(total_frames)) if total_frames else None,
                          pin_mech=("sand_tie" if windowed else None))

            assembled.append((i + 1, block))

            # A dry run has everything it came for the moment the block is
            # compiled: this is the text the encoder would receive. Stop here,
            # before the key, the cache and the sampler.
            if dry:
                sheet_rows.append({
                    "hop": i + 1,
                    "first": None, "last": None,
                    "beat": (shot.get("beat") or "").strip() or "(continues)",
                    "directives": dict(shot.get("directives") or {}),
                    "meta": [f"{hop_length}f ({hop_length / FPS:.1f}s)",
                             f"{len(block)} chars compiled",
                             f"{len(hop_active)} ref(s)" if hop_active else None,
                             # NOT the pin mechanism: which one a hop gets is
                             # decided at render time by whether a sampler
                             # latent exists, and a dry run has none. Reporting
                             # the setting is honest; reporting AddGuide for
                             # every hop would not be.
                             f"pin_to_qwen={pin_to_qwen}" if (i > 0 or extend_on) else None,
                             f"tone={shot.get('tone')}" if shot.get("tone") else None],
                })
                # The next hop's prompt asks how many pictures precede it, not
                # what is in them, so a token stand-in compiles identical text
                # for none of the memory.
                prev_imgs = torch.zeros((max(overlap_n, 1), 8, 8, 3),
                                        dtype=torch.float32)
                pbar.update(1)
                continue

            _remake_cond_ready = [False]
            _swap_amode = [None]        # CP-14: the SWAP audio mode used
            _swap_src_audio = [None]    # the held source sound, spliced back after decode

            def _refmod_flags(hop_images, hop_videos, hop_video_audios, hop_ref_audios):
                _vis_flags = [id(t) in refmod_image_blocks for t in (hop_images or {}).values() if t is not None] + [id(t) in refmod_video_blocks for t in (hop_videos or {}).values() if t is not None]
                _aud_flags = []
                for _vk, _vf in (hop_videos or {}).items():
                    if _vf is not None and (hop_video_audios or {}).get("ref_video_audio_" + str(_vk).rsplit("_", 1)[-1]) is not None:
                        _aud_flags.append(False)
                for _va in (hop_ref_audios or {}).values():
                    if _va is not None:
                        _aud_flags.append(id(_va) in refmod_audio_blocks)
                return _vis_flags, _aud_flags

            def _run_ref2va(block, render_length, hop_images, hop_videos,
                            hop_video_audios, hop_ref_audios, _is_main=True):
                if _is_main and swap and reference_video is not None:
                    _sw_aud = (_vid_slots[0][1]
                               if (_vid_slots and _vid_slots[0][1] is not None and audio_vae is not None)
                               else None)
                    _amode = _swap_audio_mode(swap, _sw_aud is not None, locked is not None)
                    if _amode == "master_audio_lock":
                        _sw_aud = {"waveform": locked["wav"], "sample_rate": int(locked["sr"])}
                    _swap_amode[0] = _amode
                    _swap_src_audio[0] = _sw_aud if _amode != "generate_audio" else None
                    _rm_c, _rm_lat = _viggle_remake_conditioning(
                        clip=clip, vae=ref_vae, audio_vae=ref_audio_vae,
                        source=reference_video, prompt=block,
                        hop_images=hop_images,
                        pins=_resolve_swap_pins(_swap_pins, hop_ords),
                        width=int(width), height=int(height),
                        length=render_length,
                        audio=(_sw_aud if _amode != "generate_audio" else None),
                        generate_audio=(_amode == "generate_audio"),
                        tail=_SWAP_TAIL.get(),
                        video_scale=_swap_video_scale(swap),
                    )
                    if _rm_c is not None and _rm_lat is not None:
                        _remake_cond_ready[0] = True
                        print(f"[{TAG}] swap: audio mode {_amode}", flush=True)
                        # A RefMod plate keeps its stored identity latent in SWAP too
                        # (the remake re-encoded its presentation pixels instead).
                        if any(id(t) in refmod_image_blocks
                               for t in (hop_images or {}).values() if t is not None):
                            try:
                                _rm_c = _refmod.splice_blocks(
                                    _rm_c, {k: v for k, v in (hop_images or {}).items()
                                            if v is not None},
                                    None, refmod_image_blocks, {})
                                print(f"[{TAG}] swap: RefMod plate(s) spliced into the "
                                      "remake conditioning", flush=True)
                            except Exception as _se:  # noqa: BLE001
                                print(f"[{TAG}] swap: RefMod splice skipped ({_se}); the "
                                      "plate rides as re-encoded pixels", flush=True)
                        return _rm_c, _rm_lat
                _vis_flags, _aud_flags = _refmod_flags(hop_images, hop_videos,
                                                       hop_video_audios, hop_ref_audios)
                _qk = _qwen_cond_key(
                    MiniMaxH3ReferenceToVideo, clip, ref_vae, ref_audio_vae,
                    block, width, height, render_length, ref_image_size,
                    hop_images, hop_videos, hop_video_audios, hop_ref_audios,
                    _vis_flags, _aud_flags,
                )
                _qdk = []   # disk key, built on the first memory miss only

                def _qdisk_key(_qk=_qk):
                    if not _qdk:
                        _qdk.append(_qwen_disk_key(_qk, MiniMaxH3ReferenceToVideo, clip,
                                                   ref_vae, ref_audio_vae))
                    return _qdk[0]
                _qhit, _qsrc = _qwen_cache_lookup(_qk, _qdisk_key)
                if _qhit is not None:
                    c = _cond_cpu(_qhit[0], keep_refs=True)
                    lat = _clone_lat_copy(_qhit[1])
                    print(f"[{TAG}] ref2va cond {'disk ' if _qsrc == 'disk' else ''}"
                          f"cache hit (skipped Qwen3-VL encode)", flush=True)
                else:
                    # Every argument by NAME, none by position. Passing the first
                    # seven positionally worked here and broke for a user on a
                    # different ComfyUI build: their core orders the parameters
                    # differently, so the seventh positional landed on
                    # `ref_image_size` and the keyword collided with it --
                    # "got multiple values for argument 'ref_image_size'", raised
                    # on hop 1 before anything sampled. Core's signature is not
                    # ours to depend on; its parameter names are the contract.
                    packed = _core_call(
                        MiniMaxH3ReferenceToVideo, "the reference conditioning",
                        clip=clip, vae=ref_vae, audio_vae=ref_audio_vae, prompt=block,
                        width=int(width), height=int(height), length=render_length,
                        ref_image_size=ref_image_size,
                        ref_images=hop_images,
                        ref_videos=hop_videos,
                        # Paired by ordinal with ref_videos. The pin clip, when
                        # pin_to_qwen appends one, takes the next number and simply
                        # has no entry here -- it is the previous hop's picture and
                        # has no soundtrack of its own.
                        ref_video_audios=(hop_video_audios or None),
                        # Row voices are already folded in, at the ordinals the
                        # citations above were written against.
                        ref_audios=hop_ref_audios,
                    )
                    c, lat = _result(packed)[0], _result(packed)[1]
                    _qwen_cache_store(_qk, c, lat, _qdisk_key)
                if refmod_image_blocks or refmod_video_blocks or refmod_audio_blocks:
                    # ReferenceToVideo encoded the decode. Put the stored
                    # latent back in that slot before anything else copies it.
                    c = _refmod.splice_blocks(
                        c, hop_images, hop_videos,
                        refmod_image_blocks, refmod_video_blocks,
                        hop_audios=hop_ref_audios,
                        audio_ids=refmod_audio_blocks)
                return c, lat

            def _hop_ref2va():
                return _run_ref2va(block, render_length, hop_images, hop_videos,
                                   hop_video_audios, hop_ref_audios, _is_main=True)

            def _run_dlg_encode(block, render_length, hop_images, hop_videos,
                                hop_video_audios, hop_ref_audios, quiet_too=False):
                # The dialogue draft's conditioning, on the draft canvas. Called
                # while the text encoder is loaded: encoding it after the offload
                # reloads the 32B, the cost that turned sound-first off in hand_tie.
                if (dlg is None or dlg["src"] is not None
                        or not (quiet_too or _dlg.script_words(block))):
                    return None, None
                # On disk like the hop's own encode (12-23: every re-render of the same words
                # loaded the 32B again for this, 25 s). Disk only: the memory cache is small.
                _dw, _dh = int(dlg["size"][0]), int(dlg["size"][1])
                _ddk = _qwen_disk_key(
                    _qwen_cond_key(MiniMaxH3ReferenceToVideo, clip, ref_vae, ref_audio_vae,
                                   block, _dw, _dh, render_length, ref_image_size,
                                   hop_images, hop_videos, hop_video_audios, hop_ref_audios,
                                   *_refmod_flags(hop_images, hop_videos,
                                                  hop_video_audios, hop_ref_audios)),
                    MiniMaxH3ReferenceToVideo, clip, ref_vae, ref_audio_vae)
                _dgot = _cond_store.get(_ddk) if _ddk else None
                if _dgot is not None:
                    dc, dl = _cond_cpu(_dgot[0], keep_refs=True), _clone_lat_copy(_dgot[1])
                    print(f"[{TAG}] dialogue draft cond disk cache hit (skipped Qwen3-VL encode)",
                          flush=True)
                else:
                    _dp = _core_call(
                        MiniMaxH3ReferenceToVideo, "the dialogue draft conditioning",
                        clip=clip, vae=ref_vae, audio_vae=ref_audio_vae, prompt=block,
                        width=int(dlg["size"][0]), height=int(dlg["size"][1]),
                        length=render_length, ref_image_size=ref_image_size,
                        ref_images=hop_images, ref_videos=hop_videos,
                        ref_video_audios=(hop_video_audios or None),
                        ref_audios=hop_ref_audios)
                    dc, dl = _result(_dp)[0], _result(_dp)[1]
                    if _ddk:
                        _cond_store.put(_ddk, _cond_cpu(dc, keep_refs=True), _clone_lat_copy(dl))
                if refmod_image_blocks or refmod_video_blocks or refmod_audio_blocks:
                    dc = _refmod.splice_blocks(
                        dc, hop_images, hop_videos,
                        refmod_image_blocks, refmod_video_blocks,
                        hop_audios=hop_ref_audios,
                        audio_ids=refmod_audio_blocks)
                return dc, dl

            def _dlg_encode():
                return _run_dlg_encode(block, render_length, hop_images, hop_videos,
                                       hop_video_audios, hop_ref_audios)

            def _cache_may_serve(_j, _sp_j, _sh_j):
                # Pre-encoding with the hop cache on (2026-12-08). Keys chain on the
                # previous hop's key, so once this hop misses every later hop misses
                # too, up to a hop that does not chain: a restart (keyed on its own),
                # a locked shot or a keep_after hop (served by pointer). That hop and
                # everything after it may come from the cache, so the batch stops
                # there and they encode at their turn, as before.
                if hop_store is None or ht:
                    return False
                if (_sd_on and _sp_j.get("hop_restart") and not _sh_j.get("locked")
                        and not (_keep_after_from is not None and _j > _keep_after_from)):
                    # A new scene's key needs no hop before it, so look: not in the cache =
                    # encode it now, and one load of the plain model covers every scene.
                    return bool(hop_store.has(_store.hop_key(
                        None, _build_hop_payload(_j, _sp_j, None)[0])))
                return bool(_sp_j.get("hop_restart") or _sh_j.get("locked")
                            or (_keep_after_from is not None and _j > _keep_after_from))

            def _batch_preencode_rest(start_j):
                # Batch-encode upcoming independent hops while Qwen3-VL is hot
                # in VRAM so we avoid repeated 32B <-> 24GB DiT model swaps.
                # Under hand_tie, stay inside the current section because the
                # next section's previs depends on this section's closing hop.
                if dry or previs_only or swap or windowed:
                    return
                if not (ht or str(pin_to_qwen) == "off"):
                    return
                if start_j >= n:
                    return
                _cur_ps = set(prev_subjects)
                _encoded_n = 0
                for _j in range(start_j, n):
                    if ht:
                        _jsi = ht_pos[_j][0]
                        if _jsi != ht_pos[i][0]:
                            break
                    _sp_j = _compiled_specs.get(_j)
                    if _sp_j is None:
                        _sp_j = _compile_hop_step(_j, blocks[_j], _cur_ps, None)
                        _compiled_specs[_j] = _sp_j
                    _cur_ps = _sp_j["prev_subjects"]
                    _sh_j = shots[_j] or {}
                    if _cache_may_serve(_j, _sp_j, _sh_j):
                        break
                    if _sh_j.get("locked") or _j < replay_before or _j in _ht_pre_ref2va:
                        continue
                    if ht and _jsi in ht_windows and _build_hop_payload is not None and hop_store is not None:
                        _hp_j, _, _ = _build_hop_payload(_j, _sp_j, None)
                        _hk_j = _store.hop_key(None, _hp_j)
                        if hop_store.has(_hk_j):
                            continue
                    _c_j, _lat_j = _run_ref2va(
                        _sp_j["block"], _sp_j["render_length"],
                        _sp_j["hop_images"], _sp_j["hop_videos"],
                        _sp_j["hop_video_audios"], _sp_j["hop_ref_audios"],
                        _is_main=False,
                    )
                    _ht_pre_ref2va[_j] = (_cond_cpu(_c_j, keep_refs=True), _latent_cpu(_lat_j))
                    if dlg is not None and dlg["src"] is None and _j not in _dlg_pre:
                        _dc_j, _dl_j = _run_dlg_encode(
                            _sp_j["block"], _sp_j["render_length"],
                            _sp_j["hop_images"], _sp_j["hop_videos"],
                            _sp_j["hop_video_audios"], _sp_j["hop_ref_audios"],
                        )
                        _dlg_pre[_j] = (_cond_cpu(_dc_j, keep_refs=True) if _dc_j is not None else None,
                                        _latent_cpu(_dl_j) if _dl_j is not None else None)
                    _encoded_n += 1
                if _encoded_n:
                    print(f"[{TAG}] batched {_encoded_n} upcoming hop(s) in this Qwen pass "
                          "(eliminates per-hop TE/DiT reloads)", flush=True)

            def _sd_run(i0, cond0, block0, len0, start0, mech0, prev0, prev_key0):
                """Draft the sound of hop i0 and of the hops after it whose prompts are ready,
                so the plain model is loaded once for all of them. -> _sd_done[hop]."""
                todo = [(i0, cond0, block0, int(len0), bool(start0), mech0)]
                for _j in range(i0 + 1, n):
                    _sp_j = _compiled_specs.get(_j)
                    if _j not in _ht_pre_ref2va or _sp_j is None:
                        break
                    _m_j = ("none" if _sp_j["hop_restart"] else
                            _pin_mech_for(_j, overlap_n, True, mode=str(pin_mech), extend_on=extend_on))
                    todo.append((_j, _ht_pre_ref2va[_j][0], _sp_j["block"],
                                 int(_sp_j["render_length"]), bool(_sp_j["hop_restart"]), _m_j))
                _pp = _latents.from_dict(prev0) if (prev0 is not None and not start0) else None
                small = (None if start0 else _sd_done[i0 - 1][1] if (i0 - 1) in _sd_done
                         else _sound_draft.load(prev_key0))
                sound = _pp[1] if _pp is not None and len(_pp) > 1 else None

                def _shift(m):
                    return _result(_core_call(
                        MiniMaxH3SigmaShift, "the sigma shift (sound draft)", model=m,
                        shift_video=_sound_draft.SHIFTS[0], shift_audio=_sound_draft.SHIFTS[1]))[0]
                from time import perf_counter as _clk  # noqa: PLC0415
                _t0, _drawn = _clk(), 0
                with _sound_draft.Plain(sound_draft, _shift, _ram_room) as plain:
                    _smp = _sig = None
                    for _j, _c, _b, _len, _start, _mech in todo:
                        _sh = shots[_j] or {}
                        _sd_seed = (int(_sh["seed"]) if _sh.get("seed") is not None
                                    else (int(seed) + _j) if seed_per_shot else int(seed))
                        if _start:
                            small = sound = None
                        _carry = None if _dlg_no_carry_for(_j, _mech) else sound
                        _kw = dict(frames=_len, overlap_n=int(overlap_n), audio_ctx=int(audio_ctx))
                        _k = _sound_draft.key(
                            _sound_draft.ident(sound_draft), _sound_draft.seed_for(_sd_seed), _kw,
                            _cond_unpinned(_c), (small or {}).get("samples"), _carry)
                        _got = _sound_draft.load(_k)
                        if _got is None:
                            _push_preview(unique_id, f"hop {_j + 1}/{n} sound…", hop=_j + 1, total=n)
                            _m = plain.get()
                            if _sig is None:
                                _smp = _result(_core_call(
                                    KSamplerSelect, "the sound draft sampler choice",
                                    sampler_name=_sound_draft.SAMPLER))[0]
                                _sig = _result(_core_call(
                                    BasicScheduler, "the sound draft sigma schedule", model=_m,
                                    scheduler=_sound_draft.SCHEDULER, steps=_sound_draft.STEPS,
                                    denoise=1.0))[0]
                            _got = _sound_draft.keep(_k, _sound_draft_hop(
                                _m, _c, seed=_sd_seed, sampler=_smp, sigmas=_sig,
                                before=small, before_audio=_carry, **_kw))
                            del _m
                            _drawn += 1
                        _sd_done[_j] = (_k, _got)
                        small, sound = _got, _latents.from_dict(_got)[1]
                print(f"[{TAG}] sound draft: hop(s) {i0 + 1}-{todo[-1][0] + 1} ready, {_drawn} drawn, "
                      f"{len(todo) - _drawn} kept from before ({_clk() - _t0:.1f} s)", flush=True)

            def _collect_batch_specs(start_j, init_subjects, *, include_hop=None, include_previs=None):
                _specs = []
                if include_previs is not None:
                    _specs.append(include_previs)

                def _add_hop_specs(_sp_x):
                    _specs.append((
                        int(width), int(height), int(_sp_x["render_length"]), ref_image_size,
                        _sp_x["hop_images"], _sp_x["hop_videos"],
                        _sp_x["hop_video_audios"], _sp_x["hop_ref_audios"],
                    ))
                    if dlg is not None and dlg["src"] is None and _dlg.script_words(_sp_x["block"]):
                        _specs.append((
                            int(dlg["size"][0]), int(dlg["size"][1]),
                            int(_sp_x["render_length"]), ref_image_size,
                            _sp_x["hop_images"], _sp_x["hop_videos"],
                            _sp_x["hop_video_audios"], _sp_x["hop_ref_audios"],
                        ))
                    if sound_first and ht:
                        _specs.append((
                            int(sd_w), int(sd_h), int(_sp_x["render_length"]), ref_image_size,
                            _sp_x["hop_images"], _sp_x["hop_videos"],
                            _sp_x["hop_video_audios"], _sp_x["hop_ref_audios"],
                        ))

                if include_hop is not None:
                    _add_hop_specs(include_hop)
                if (not dry and not previs_only and not swap and not windowed
                        and (ht or str(pin_to_qwen) == "off")
                        and start_j < n):
                    _cur_ps = set(init_subjects)
                    for _j in range(start_j, n):
                        if ht:
                            _jsi = ht_pos[_j][0]
                            if _jsi != ht_pos[i][0]:
                                break
                        _sp_j = _compiled_specs.get(_j)
                        if _sp_j is None:
                            _sp_j = _compile_hop_step(_j, blocks[_j], _cur_ps, None)
                            _compiled_specs[_j] = _sp_j
                        _cur_ps = _sp_j["prev_subjects"]
                        _sh_j = shots[_j] or {}
                        if _cache_may_serve(_j, _sp_j, _sh_j):
                            break
                        if _sh_j.get("locked") or _j < replay_before or _j in _ht_pre_ref2va:
                            continue
                        if ht and _jsi in ht_windows and _build_hop_payload is not None and hop_store is not None:
                            _hp_j, _, _ = _build_hop_payload(_j, _sp_j, None)
                            _hk_j = _store.hop_key(None, _hp_j)
                            if hop_store.has(_hk_j):
                                continue
                        _add_hop_specs(_sp_j)
                return _specs

            def _hop_and_draft():
                # hand_tie encodes a section's first hop inside the previs's
                # text-encoder batch; the draft rides in the same batch.
                c = _hop_ref2va()
                _dlg_pre[i] = _dlg_encode()
                _batch_preencode_rest(i + 1)
                return c

            if ht and ht_pos[i][0] not in ht_windows:
                _ht_prewarm[0] = lambda pv_sp: _prewarm_specs(
                    _collect_batch_specs(i + 1, prev_subjects, include_hop=_sp, include_previs=pv_sp)
                )
                _ht_previs(i, pre_encode_hop=_hop_and_draft)
            _compiled_specs.pop(i, None)
            if previs_only:
                pbar.update(1)
                continue
            if windowed:
                # Only the hop's own conditioning: it is one window of the take latent,
                # sampled after the loop with every other window of its take.
                _w_seed = (int(shot["seed"]) if shot.get("seed") is not None
                           else ((int(seed) + i) if seed_per_shot else int(seed)))
                # A fresh take draws its noise from its first hop's seed, plus a hop's own
                # seed only where the shot sets one (_wt_sample_seq seeds=). The digest names
                # that seed, so flipping seed_per_shot re-draws nothing a fresh take would not.
                _w_first = hop_start
                if _w_first:
                    _wt_take_seed = _w_seed
                _w_seed_x = (int(shot["seed"]) if (shot.get("seed") is not None and not _w_first)
                             else None)
                # What else reaches the window's conditioning (as the per-hop key keys it)
                _w_extra = {}
                if hop_voice:
                    _w_extra["voice_on"] = True
                if _hop_voice_tags:
                    _w_extra["voices"] = {t: _store.audio_digest(slot_voices.get(_row_slot[t]))
                                          for t in _hop_voice_tags}
                if any(r.get("source") == "refmod" for r in hop_active):
                    _w_extra["refmods"] = [
                        {"tag": r["tag"],
                         "strength": round(float((r.get("shot_strengths") or {}).get(str(i + 1), r["strength"])), 4),
                         **({"step_curve": r["step_curve"]} if r.get("step_curve") and r.get("step_curve") != "full" else {}),
                         **({"members": r["members"]} if r.get("members") else {}),
                         # the hop key has it; a sand_tie take missed a changed yaw pick
                         **({"yaw_members": (_sp.get("_hop_yaw_picks") or {})[r["slot"]]}
                            if r["slot"] in (_sp.get("_hop_yaw_picks") or {}) else {}),
                         "latent": r.get("latent_digest"),
                         **({"audio_latent": r["audio_latent_digest"]} if r.get("audio_latent_digest") else {}),
                         **({"looks": r["looks_digest"]} if r.get("looks_digest") else {})}
                        for r in hop_active if r.get("source") == "refmod"]
                _w_cond, _w_lat = _hop_ref2va()[:2]
                if _w_first and start_image is not None:
                    # The take opens on the start image, pinned as a chain start is. The
                    # digest names it: takes cached before 2026-12-23 skipped the picture
                    # under the same key.
                    _w_cond = _result(_core_call(
                        MiniMaxH3AddGuide, "the sand_tie start image",
                        positive=_w_cond, latent=_w_lat, frame_idx=0,
                        vae=vae, audio_vae=None,
                        image=start_image[:1], audio=None,
                    ))[0]
                    _w_extra["start"] = _store.tensor_digest(start_image[:1])
                    print(f"[{TAG}] sand_tie: the take from hop {i + 1} opens on the start image",
                          flush=True)
                _w_dlg = {}
                if _wt_talk:
                    _w_dlg = {"text": block, "held": _wt_joins.get(i)}
                    if not _w_first and win_hops and _take.spoken(win_hops[-1].get("text")):
                        # a hop after a spoken one is written again from what it hears
                        _w_dlg["enc"] = _wt_encoder(
                            clip, model, ref_vae, ref_audio_vae, width, height, render_length,
                            ref_image_size, hop_images, hop_videos, hop_video_audios, hop_ref_audios,
                            dict(refmod_image_blocks or {}), dict(refmod_video_blocks or {}),
                            dict(refmod_audio_blocks or {}))
                        _w_extra["heard"] = 1
                if dlg is not None:
                    _w_c = [_dlg.PRE_S, _dlg.POST_S, _dlg.HOLD_S, _dlg.FEATHER_S, _dlg.ENERGY_DB,
                            _dlg.WORD_GAP_S]
                    if dlg["src"] is not None:
                        # the hop's own span of the recording, so a changed line re-draws its hop
                        _w_end = 0
                        for _h in win_hops:
                            _w_end += _h["len"] - (0 if _h["restart"] else int(overlap_n))
                        _w_a = max(0, _w_end - (0 if hop_start else int(overlap_n)))
                        _w_s0, _w_s1 = _alock.sample_range(
                            _w_a / float(FPS), (_w_a + int(render_length)) / float(FPS), _alock.VAE_SR)
                        _w_extra["dialogue_lock"] = [1, dlg["mode"], _store.tensor_digest(
                            _alock.fit_samples(dlg["src"]["wav32"], _w_s1)[..., _w_s0:_w_s1]), _w_c]
                    else:
                        # The hop's own words: its block also repeats the end of the hop before.
                        _w_take = next(tk for tk in _wt.takes(shots) if i in tk)
                        _w_beat = _take.parse_beat(shot.get("beat")) if not _w_first else None
                        _w_say = (_dlg.script_words(block) if _w_beat is None else
                                  [w for _t0, _t1, _b in _w_beat[1]
                                   if _t1 > overlap_n / float(FPS) for w in _dlg.script_words(_b)])
                        # When each line is asked for: (from, to, words) on the hop's clock.
                        _w_cues = [(_t0, _t1, len(_dlg.script_words(_b))) for _t0, _t1, _b in
                                   (_take.parse_beat(shot.get("beat")) or ("", []))[1]
                                   if _dlg.script_words(_b)
                                   and (_w_first or _t1 > overlap_n / float(FPS))]
                        if sum(_c[2] for _c in _w_cues) != len(_w_say):
                            _w_cues = None        # words outside the timing: lines stay as drafted
                        if any(_dlg.script_words(blocks[_j]) for _j in _w_take):
                            _w_dc = _run_dlg_encode(block, render_length, hop_images, hop_videos,
                                                    hop_video_audios, hop_ref_audios, quiet_too=True)[0]
                            _w_dlg = {"dcond": _cond_cpu(_w_dc, keep_refs=True), "say": _w_say, "cues": _w_cues,
                                      "lang": _ht.hop_language(block),
                                      "quiet": ([] if re.search(r"(?m)^(?:overall_soundscape|non_diegetic_music):\s*\S",
                                                                block) else _dlg.quiet_spans(
                                          _take.parse_beat(shot.get("beat")), shot.get("beat"),
                                          int(render_length) / float(FPS)))}
                        if _w_say:
                            _w_extra["dialogue_lock"] = [6, dlg["mode"], "draft", _w_c,
                                                         [list(dlg["size"]), _ht.SOUND_TRIES]]
                win_hops.append({
                    **_w_dlg,
                    "src": (block, dict(hop_images or {})),
                    "hop": i + 1,
                    "cond": _cond_cpu(_w_cond, keep_refs=True),
                    "len": int(render_length),
                    "restart": bool(hop_start),
                    "seed": _w_seed,
                    "seed_x": _w_seed_x,
                    "dig": _wt.digest(block,
                                      _w_seed if _w_first else (
                                          _w_seed_x if _w_seed_x is not None else _wt_take_seed),
                                      int(shot.get("steps") or steps),
                                      int(render_length),
                                      {k: _store.tensor_digest(t)
                                       for k, t in sorted((hop_images or {}).items())},
                                      _w_extra),
                })
                pbar.update(1)
                continue

            # Key this hop. prev_key makes the key chained, so editing shot 1
            # invalidates every hop after it -- correct, and the reason the UI
            # must show staleness before queuing or it reads as a bug.
            hop_key = None
            cached = None
            locked_served = False
            # A restart outranks a forced `pin_mech`: it relays nothing, so
            # there is no mechanism left to pick. Asking for motion_context on
            # a restart hop is not a contradiction to raise on, it is a setting
            # that does not reach this hop.
            pin_mech_pred = ("hand_tie" if ht
                             else "none" if hop_restart
                             else _pin_mech_for(i, overlap_n, prev_sampled,
                                                mode=str(pin_mech), extend_on=extend_on))
            pin_mech_used = pin_mech_pred
            _ab_hop = (bool(antiburn_name) and not hop_start
                       and pin_mech_pred == "motion_context")
            if hop_store is not None:
                hop_payload, pin_mech_pred, _ab_hop = _build_hop_payload(i, _sp, prev_sampled)
                pin_mech_used = pin_mech_pred
                hop_key = _store.hop_key(
                    None if (hop_restart or ht) else prev_key,
                    hop_payload)
                # A locked shot reuses its last render even though its inputs
                # changed -- that is the point of locking. The content key would
                # have moved, so the pointer is what finds it.
                shot_name = str(shot.get("id") or f"shot{i + 1}")
                content_key = hop_key
                if shot.get("locked") or (_keep_after_from is not None and i > _keep_after_from):
                    pinned = hop_store.get_pointer(shot_name)
                    if pinned:
                        if pinned != hop_key:
                            print(f"[{TAG}] hop {i + 1} is locked: reusing its "
                                  f"earlier render (inputs changed)", flush=True)
                        # A locked hop generated against a different hop i
                        # than the one this run has: the join between them
                        # was never generated. Tone correction can shift its
                        # brightness, not its content. Entries written before
                        # `prev_key` was recorded are not judged.
                        _pm = hop_store.meta(pinned) or {}
                        if ht and "ht_windows" in _pm and _pm["ht_windows"] != [
                                hop_payload["head"], hop_payload["tail"]]:
                            # A hand-tie hop's join partners are its windows. A
                            # locked hop tied to another previs meets this run's
                            # neighbours on frames it never saw.
                            unpaired_joins.append(i + 1)
                            print(f"[{TAG}] WARNING: hop {i + 1} is locked, but it was "
                                  f"tied to a different previs than this run's. Its "
                                  f"joins were never generated with these neighbours. "
                                  f"Unlock it to render it against this previs.",
                                  flush=True)
                        if (not hop_restart and not ht and "prev_key" in _pm
                                and _pm["prev_key"] != prev_key):
                            unpaired_joins.append(i + 1)
                            print(f"[{TAG}] WARNING: hop {i + 1} is locked, but "
                                  f"hop {i} is not the render it was generated "
                                  f"against. The hop {i}|{i + 1} join was never "
                                  f"generated together. Unlock hop {i + 1}, or "
                                  f"pin hop {i}'s ending with last_frame_guide "
                                  f"or anchor=restart.", flush=True)
                        hop_key = pinned
                        locked_served = True
                    else:
                        print(f"[{TAG}] hop {i + 1} is locked but has no cached "
                              f"render yet; rendering it once", flush=True)
                hop_keys.append(hop_key)
                # The last hop under the upscale 2nd pass needs only latent +
                # sound: served without reading its frames (full or latent-only).
                cached = (hop_store.get_latent_only(hop_key)
                          if (defer_last_decode and i == n - 1) else None)
                if cached is not None:
                    _hop_deferred = True
                    print(f"[{TAG}] hop {i + 1}: cache hit served from its latent "
                          "(upscale 2nd pass re-draws it; frames not read)", flush=True)
                else:
                    cached = hop_store.get(hop_key)
                if (cached is not None and locked_served
                        and tuple(cached[0].shape[1:3]) != (int(height), int(width))):
                    # A lock outranks the content key, not the canvas. Served at
                    # another size it cannot be written into this master, and
                    # under hand_tie its windows would not match (2026-10-09:
                    # hop 1 locked at 512p, re-queued at 768p).
                    print(f"[{TAG}] hop {i + 1} is locked, but its render is "
                          f"{int(cached[0].shape[2])}x{int(cached[0].shape[1])} and this "
                          f"run is {int(width)}x{int(height)}; rendering it again at "
                          f"this size", flush=True)
                    cached = None
                    _hop_deferred = False
                    locked_served = False
                    hop_key = content_key
                    hop_keys[-1] = hop_key
                    cached = hop_store.get(hop_key)
                if i < replay_before and cached is None:
                    # Name the hop. "Cache miss" on its own sends people to the
                    # temp folder to count files; what they need to know is
                    # which shot moved and that the sweep may simply have
                    # reclaimed it -- the store is under ComfyUI's temp
                    # directory, which is deleted on startup and shutdown.
                    raise ValueError(
                        f"{TAG}: render_from={start_at} needs hop {i + 1} in "
                        "the cache and it is not there. Either its inputs "
                        "changed since it rendered -- editing an earlier shot "
                        "moves every key after it -- or the cache was swept. "
                        f"Render hops 1-{replay_before} first, or set "
                        "render_from back to 0.")

            this_sampled = None
            # What upsample needs from this hop: the latent it DELIVERED and
            # the conditioning that made it.
            up_latent = up_cond = None
            if cached is not None:
                _ht_pre_ref2va.pop(i, None)
                imgs, wav, sr, cached_latent = cached
                audio = {"waveform": wav, "sample_rate": sr}
                if _hop_deferred:
                    deferred_decodes.append({"latent": dict(cached_latent)})
                # Carry the stored sampler latent forward exactly as a render
                # would. Without this the next hop sees no latent, predicts the
                # AddGuide fallback, and its key stops matching what is on disk
                # -- so nothing past hop 1 could ever hit, and the hop after a
                # hit was joined by the weaker mechanism.
                this_sampled = cached_latent
                if _sfix and (_mean_ref[0] is None or i == 0) and cached_latent is not None:
                    _, _mean_ref[0] = _mean_anchor(cached_latent, None, 0.0)
                if (str(hop_refine) not in ("off", "split")
                        and (_refine_hi_ref[0] is None or hop_is_start)
                        and cached_latent is not None
                        and float(refine_detail_sigma) > 0.0):
                    _cp = _latents.from_dict(cached_latent)
                    if _cp:
                        _refine_hi_ref[0] = _rblend.high_rms_stats(
                            _stream_5d(_cp[0]), sigma=refine_detail_sigma)
                print(f"[{TAG}] hop {i + 1}: loaded from cache "
                      f"({int(imgs.shape[0])}f, key {hop_key[:8]}"
                      f"{'' if cached_latent is not None else ', no latent'})",
                      flush=True)
                if upsample_on:
                    # A cached hop kept its latent but not its conditioning;
                    # the upsampler's re-draw wants the one that made it (unless
                    # a guide LoRA, denoise=0, or regen2k_cond=none is active).
                    up_latent = cached_latent
                    if boost_pass_on or (float(upsample_denoise) > 0.0 and not upsample_guide_factor and (
                            not regen2k_on or str(regen2k_cond) == "hop_text")):
                        if regen2k_on and not boost_pass_on:
                            _tc = _result(_core_call(
                                MiniMaxH3ReferenceToVideo, "the regen2k hop_text conditioning",
                                clip=clip, vae=None, audio_vae=None, prompt=block,
                                width=int(width), height=int(height), length=5,
                                ref_image_size=ref_image_size))[0]
                            up_cond = _cond_cpu(_tc, keep_refs=False)
                        else:
                            _prewarm_specs(_collect_batch_specs(n, prev_subjects, include_hop=_sp))
                            up_cond = _cond_cpu(_hop_ref2va()[0], keep_refs=True)
                        _offload_text_encoder(clip, model)
                    else:
                        up_cond = None
            else:
                _was_pre_encoded = i in _ht_pre_ref2va
                if not _was_pre_encoded:
                    _prewarm_specs(_collect_batch_specs(i + 1, prev_subjects, include_hop=_sp))
                cond, latent = (_ht_pre_ref2va.pop(i)
                                if i in _ht_pre_ref2va else _hop_ref2va())
                _dlg_dc, _dlg_dl = (_dlg_pre.pop(i) if i in _dlg_pre
                                    else _dlg_encode())
                if not _was_pre_encoded:
                    _batch_preencode_rest(i + 1)
                if not (ht and sound_first):
                    _offload_text_encoder(clip, model)
                # The conditioning as Ref2VA built it, before any pin or guide
                # is added to it. `refine_cond=base` pulls the second pass
                # toward this -- the references and the text, nothing about the
                # join. Captured here rather than reconstructed later because
                # every branch below rebinds `cond`.
                base_cond = cond
                _mc_inpaint_hold, _mc_prior_mask = 0, None
                if _sd_on and i not in _sd_done:
                    _sd_run(i, cond, block, render_length, hop_start, pin_mech_pred, prev_sampled,
                            (hop_store.meta(prev_key) or {}).get("sound_draft")
                            if (hop_store is not None and prev_key and not hop_start) else None)

                if ht:
                    # Window k at frame 0, window k+1 at the last 22 frames,
                    # picture and sound together. Nothing from the previous hop.
                    _si, _k = ht_pos[i]
                    _wp, _ws = ht_windows[_si]
                    # A section's last hop has no window k+1: tied at its start only.
                    # A fresh section's first hop is tied at its end only (free_head).
                    _free = _ht.free_head(_k, ht_chained[_si], start_image is not None)
                    _ties = ([] if _free else [(0, _k)]) \
                        + ([(-(_ht.WINDOW + _xtra), _k + 1)] if _k + 1 < len(_wp) else [])
                    # A skipped previs (one-hop chain) has no windows to tie to.
                    _ties = [(_fi, _w) for _fi, _w in _ties if _wp[_w] is not None]
                    if (len(_shots_full) <= 1 and not previs_only
                            and not _ties and (hop_start)
                            and start_image is not None):
                        cond = _result(_core_call(
                            MiniMaxH3AddGuide,
                            "the restart anchor" if hop_restart else "the hop-1 start image",
                            positive=cond, latent=latent, frame_idx=0,
                            vae=vae, audio_vae=None,
                            image=start_image[:1], audio=None,
                        ))[0]
                    # dialogue_lock leaves every tied window to the previs.
                    _dlg_open = [((0.0, _ht.WINDOW / float(FPS)) if _fi >= 0 else
                                  ((render_length + _fi) / float(FPS),
                                   render_length / float(FPS)))
                                 for _fi, _w in _ties]
                    _ht_tail_lat = None
                    for _fi, _w in _ties:
                        # A muted previs window's sound is recorded silence: tying it would pin the hop to silence over the voice reference, so a muted window ties picture only.
                        _pv_muted = bool(_ht.PREVIS_MUTE) and not any(ht_speaks[_si])
                        _wa = None if _pv_muted else _ws[_w]
                        _wimg = _wp[_w]
                        cond = _result(_core_call(
                            MiniMaxH3AddGuide, "the hand-tie window",
                            positive=cond, latent=latent, frame_idx=_fi,
                            vae=vae, audio_vae=audio_vae,
                            image=_wimg, audio=_wa,
                        ))[0]
                        _warm_img = (ht_warm_windows.get(_si) or {}).get(_w)
                        if _warm_img is not None and vae is not None:
                            try:
                                _w39 = _guide_frames_as_used(_warm_img, latent)
                                _wlat = vae.encode(_w39)
                                _kfs = cond[0][1].get("minimax_keyframes") if cond else None
                                if _kfs and isinstance(_wlat, torch.Tensor) and int(_wlat.shape[2]) > 5:
                                    _sliced = _wlat[:, :, 5:].contiguous()
                                    if _sliced.shape == _kfs[-1]["latent"].shape:
                                        _kfs[-1] = dict(_kfs[-1], latent=_sliced)
                                        if _fi < 0:
                                            _ht_tail_lat = _sliced
                            except Exception:
                                pass
                        if _ht.SAVE_WINDOWS:
                            try:
                                if _win_dir[0] is None:
                                    import time as _time
                                    import shutil as _shutil
                                    _wroot = os.path.join(
                                        folder_paths.get_output_directory(),
                                        "HANDTIECLIPS_windows")
                                    if os.path.isdir(_wroot):
                                        _old_runs = sorted(
                                            os.path.join(_wroot, d) for d in os.listdir(_wroot)
                                            if os.path.isdir(os.path.join(_wroot, d))
                                        )
                                        for _od in _old_runs[:-1]:
                                            _shutil.rmtree(_od, ignore_errors=True)
                                    _win_dir[0] = os.path.join(
                                        _wroot,
                                        _time.strftime("%Y%m%d_%H%M%S"))
                                _role = "head" if _fi >= 0 else "tail"
                                _wd = _save_ht_window(
                                    _win_dir[0], i + 1, _role, _w + 1,
                                    _guide_frames_as_used(_wimg, latent))
                                print(f"[{TAG}] hop {i + 1}: saved {_role} guide window "
                                      f"{_w + 1} (frame {_fi}, sound "
                                      f"{'on' if _wa is not None else 'off'}) -> {_wd}",
                                      flush=True)
                            except Exception as _e:  # noqa: BLE001 -- a debug save never fails a render
                                print(f"[{TAG}] hop {i + 1}: window save failed ({_e!r})",
                                      flush=True)
                    pin_mech_used = "hand_tie"
                    _heard = [str(_w + 1) for _fi, _w in _ties if _ws[_w] is not None]
                    print(f"[{TAG}] hop {i + 1}: hand-tie, "
                          + (f"windows {_k + 1} and {_k + 2}" if len(_ties) == 2
                             else f"window {_k + 2} (its end; the section opens free)" if _free and _ties
                             else "no window (a one-hop section opens and ends free)" if _free
                             else f"window {_k + 1} (head only, at its start)" if _ties and _ties[0][0] >= 0
                             else f"window {_k + 2} (tail only, at its end)" if _ties
                             else "no window")
                          + f" of section {_si + 1} (picture"
                          + (f"; sound at window {', '.join(_heard)}" if _heard else " only")
                          + ")", flush=True)
                    if (i > 0 or extend_on) and not _free and prev_sampled is not None:
                        if ht_mc:
                            latent, cond, _mc_inpaint_hold, _mc_prior_mask = _ht_mc_inpaint_head(
                                latent, cond, prev_sampled, overlap_n,
                                vae=vae, audio_ctx=audio_ctx,
                                head_speaks=bool(ht_speaks[_si][_k]))
                        else:
                            latent, cond, _mc_inpaint_hold, _mc_prior_mask = _ht_inpaint_head(
                                latent, cond, prev_sampled, overlap_n)
                        if _mc_inpaint_hold > 0:
                            print(f"[{TAG}] hop {i + 1}: hand-tie head aligned to Hop {i} "
                                  + ("via Previs-driven Motion-Context (7 per-step keyframes + ambient audio tail)"
                                     if ht_mc else "pre-cut block; step 0 seeded from Hop k cut token"),
                                  flush=True)
                    _ht_tail_hold, _ht_tail_prior = 0, None
                    # Only where the next hop overwrites the tail: a section's last hop keeps it.
                    if (HT_TAIL_HOLD and _ht_tail_lat is not None
                            and _k + 1 < len(ht_sections[_si])):
                        latent, _ht_tail_prior, _ht_tail_hold = _ht_hold_tail(
                            latent, _ht_tail_lat, hop_no=i + 1)
                        if _ht_tail_hold:
                            print(f"[{TAG}] hop {i + 1}: hand-tie tail HELD on window "
                                  f"{_k + 2} ({_ht_tail_hold} latents from step 0; the hop is "
                                  "drawn into it, not snapped to it)", flush=True)
                elif swap and reference_video is not None:
                    # Viggle Remake conditioning places <Video 1> into minimax_refs
                    # and optional pinned keyframes into minimax_keyframes (held until
                    # sigma < 0.9). Fallback to AddGuide only if clip/vae could not
                    # run _viggle_remake_conditioning (e.g. offline test stubs).
                    _sw_n = min(int(reference_video.shape[0]), int(render_length))
                    _sw_aud = (_vid_slots[0][1]
                               if (_vid_slots and _vid_slots[0][1] is not None and audio_vae is not None)
                               else None)
                    if _remake_cond_ready[0]:
                        base_cond = cond
                        print(f"[{TAG}] swap: Viggle Remake conditioning laid {_sw_n} source frame(s)"
                              + (" + clean audio" if _sw_aud is not None else "")
                              + (f" + pins {_swap_pins} (until sigma < {REMAKE_KEYFRAME_UNTIL})"
                                 if _swap_pins else " (unpinned refs)")
                              + f" ({int(width)}x{int(height)}, mode={_remake_mode_kind(swap)})",
                              flush=True)
                    else:
                        cond = _result(_core_call(
                            MiniMaxH3AddGuide,
                            "the swap guide clip",
                            positive=cond, latent=latent, frame_idx=0,
                            vae=vae, audio_vae=(audio_vae if _sw_aud is not None else None),
                            image=reference_video[:_sw_n], audio=_sw_aud,
                        ))[0]
                        base_cond = cond
                        print(f"[{TAG}] swap: AddGuide laid {_sw_n} guide frame(s)"
                              + (" + audio" if _sw_aud is not None else "")
                              + f" at frame_idx=0 ({int(width)}x{int(height)}, fallback)",
                              flush=True)
                elif (hop_start) and start_image is not None:
                    # A restart hop is a chain start. It gets the photograph as
                    # its frame-0 anchor exactly as hop 1 does, and NOTHING from
                    # the previous hop reaches it -- no sampler latent, no
                    # decoded tail. That is the entire point: every hop
                    # otherwise inherits its predecessor's end state, and a
                    # clip's end is its most settled moment, so motion and
                    # lighting response decay hop over hop. A restart bounds
                    # that accumulation to the distance between restarts
                    # instead of letting it run the length of the chain.
                    cond = _result(_core_call(
                        MiniMaxH3AddGuide,
                        "the restart anchor" if hop_restart else "the hop-1 start image",
                        positive=cond, latent=latent, frame_idx=0,
                        vae=vae, audio_vae=None,
                        image=start_image[:1], audio=None,
                    ))[0]
                elif not hop_start:
                    pin_latent = prev_sampled
                    if pin_latent is not None:
                        pin_latent, pin_anchor = _condition_pin_latent(
                            pin_latent, pin_anchor,
                            mode=pin_renorm_mode, noise=pin_noise_v,
                            seed=(int(seed) + i))
                    # A dialogue hop with no song does not hear the previous
                    # hop's last second of sound: whoever spoke last bled into
                    # the next hop's first lines (Sulphur EP03 v6). Picture kept.
                    _dlg_no_carry = _dlg_no_carry_for(i, pin_mech_pred)
                    if _dlg_no_carry:
                        print(f"[{TAG}] hop {i + 1}: dialogue continuation, previous "
                              f"hop's sound not carried (picture only)", flush=True)
                    cond, pin_mech_used = _pin_continue(
                        cond, latent, vae, audio_vae, overlap_n,
                        pin_latent, prev_imgs, prev_audio,
                        audio_ctx=audio_ctx, mode=str(pin_mech),
                        picture_only=_dlg_no_carry,
                    )
                    if (pin_mech_used == "motion_context" and _mc_keystone is not None
                            and float(MC_KEYSTONE_PROG) > 0.0):
                        cond = _wt_with_anchor(cond, _mc_keystone)
                    if pin_mech_used == "motion_context" and pin_latent is not None:
                        latent, _mc_inpaint_hold, _mc_prior_mask = _pin_inpaint_head(
                            latent, pin_latent, overlap_n)
                        if _mc_inpaint_hold > 0:
                            _detail(f"[{TAG}] hop {i + 1}: inpaint head holds first "
                                  f"{_mc_inpaint_hold} video steps at committed tail",
                                  flush=True)

                if (_guides_last_frame(last_frame_guide, i, shots)
                        and start_image is not None):
                    # Conservative half: pin the still at the last PIXEL
                    # frame. Does NOT become the next hop's frame 0 -- that
                    # is keyframe chaining, a v3 conversation. After the
                    # frame-0 / Motion-Context pin so both keyframes sit
                    # on `cond`; before the audio lock, which mutates the
                    # latent not the conditioning.
                    _end = _last_pixel_guide_idx()
                    cond = _result(_core_call(
                        MiniMaxH3AddGuide,
                        "the last-frame guide",
                        positive=cond, latent=latent, frame_idx=_end,
                        vae=vae, audio_vae=None,
                        image=start_image[:1], audio=None,
                    ))[0]
                    print(f"[{TAG}] hop {i + 1}: last-frame guide "
                          f"(still at pixel frame_idx={_end})",
                          flush=True)

                if ht and sound_first:
                    # The sound first (hand_tie.SOUND_FIRST): the same block, refs,
                    # voice and windows on a small canvas, sampled for its sound
                    # only. The audio latent's length depends on the hop's length,
                    # not its canvas, so the kept draft's sound is spliced into
                    # this hop and frozen, as master_audio_file is: the picture
                    # then renders to it, mouth included.
                    _dp = _core_call(
                        MiniMaxH3ReferenceToVideo, "the sound draft conditioning",
                        clip=clip, vae=ref_vae, audio_vae=ref_audio_vae, prompt=block,
                        width=int(sd_w), height=int(sd_h), length=render_length,
                        ref_image_size=ref_image_size, ref_images=hop_images,
                        ref_videos=hop_videos,
                        ref_video_audios=(hop_video_audios or None),
                        ref_audios=hop_ref_audios)
                    _dc, _dl = _result(_dp)[0], _result(_dp)[1]
                    del _dp
                    if refmod_image_blocks or refmod_video_blocks or refmod_audio_blocks:
                        _dc = _refmod.splice_blocks(
                            _dc, hop_images, hop_videos,
                            refmod_image_blocks, refmod_video_blocks,
                            hop_audios=hop_ref_audios,
                            audio_ids=refmod_audio_blocks)
                    for _fi, _w in _ties:
                        _dc = _result(_core_call(
                            MiniMaxH3AddGuide, "the sound draft window",
                            positive=_dc, latent=_dl, frame_idx=_fi,
                            vae=vae, audio_vae=audio_vae,
                            image=_wp[_w], audio=_ws[_w],
                        ))[0]
                    if _sfix and _seam_prev and prev_imgs is not None and prev_audio is not None:
                        # ht_seam_fix: the draft opens where the real hop opens, on the
                        # previous hop's last frames AND sound, so its voice continues
                        # the speech instead of starting fresh.
                        _psr = int(prev_audio["sample_rate"])
                        _pn = int(round(_ht.WINDOW / float(FPS) * _psr))
                        _dc = _result(_core_call(
                            MiniMaxH3AddGuide, "the sound draft opening (previous hop)",
                            positive=_dc, latent=_dl, frame_idx=0,
                            vae=vae, audio_vae=audio_vae,
                            image=(_wp[_k] if (_ht.SEAM_SOUND_ONLY and _wp[_k] is not None)
                                   else prev_imgs[-_ht.WINDOW:]),
                            audio={"waveform": prev_audio["waveform"][..., -_pn:].contiguous(),
                                   "sample_rate": _psr},
                        ))[0]
                        print(f"[{TAG}] hop {i + 1}: sound draft opens on the previous hop's "
                              "tail (ht_seam_fix)", flush=True)
                    if _sfix and _ht.SEAMFIX_DRAFT_LOCK and _seam_prev and prev_sampled is not None:
                        # ht_seam_fix v2: the draft's overlap audio IS the carried
                        # sound, frozen, so the draft continues from it. v1 drafted
                        # freely and overwrote the first 0.92 s afterwards, which
                        # erased "Look at" in seamAB_prev_hop_00003 hop 2.
                        _pp0 = _latents.from_dict(prev_sampled)
                        if _pp0 is not None and len(_pp0) >= 2:
                            _dl, _dk = _lock_audio_head(_dl, _pp0[1], overlap_n, render_length)
                            if _dk:
                                print(f"[{TAG}] hop {i + 1}: sound draft continues the carried "
                                      f"sound (first {_dk} audio steps frozen)", flush=True)
                        del _pp0
                    _offload_text_encoder(clip, model)
                    _d_steps = int(shot.get("steps") or steps)
                    if _d_steps not in sigma_cache:
                        sigma_cache[_d_steps] = _result(_core_call(
                            BasicScheduler, "the sigma schedule",
                            model=model, scheduler=scheduler, steps=_d_steps,
                            denoise=1.0))[0]
                    _dg = _result(_core_call(BasicGuider, "the sound draft guider",
                                             model=model, conditioning=_dc))[0]
                    _want = _ht.hop_words(block)
                    _lang = _ht.hop_language(block)
                    _d_seed0 = (int(shot["seed"]) if shot.get("seed") is not None
                                else (int(seed) + i) if seed_per_shot else int(seed))
                    _kept = None
                    for _t in range(_ht.SOUND_TRIES):
                        _d_seed = (_d_seed0 + _t * _ht.SOUND_RETRY_STRIDE) & 0x7FFFFFFF
                        _push_preview(unique_id, f"hop {i + 1}/{n} sound draft {_t + 1}…",
                                      hop=i + 1, total=n)
                        _ds = _result(_core_call(
                            SamplerCustomAdvanced, "the sound draft sampler",
                            noise=_result(_core_call(RandomNoise, "the sound draft noise",
                                                     noise_seed=_d_seed))[0],
                            guider=_dg, sampler=sampler, sigmas=sigma_cache[_d_steps],
                            latent_image=_dl))[0]
                        _da = vae_decode_audio(audio_vae, _ds)
                        _hw = None
                        if _sfix:
                            _hw = _hear.transcribe_words(_da["waveform"], _da["sample_rate"], _lang)
                            _heard = None if _hw is None else _hw[0]
                        else:
                            _heard = _hear.transcribe(_da["waveform"], _da["sample_rate"], _lang)
                        if _heard is None:
                            _ok, _score, _note = True, 0.0, "unchecked"
                        else:
                            _ok, _score, _note = _ht.judge_sound(_want, _heard)
                            if _hw is not None and i > 0 and not _want:
                                # ht_seam_fix v2: a hop with no line keeps no speech
                                # after the carried overlap.
                                _inv = _ht.invented_words(_hw[1], overlap_n / float(FPS))
                                if _inv:
                                    _ok = False
                                    _score -= _ht.SEAMFIX_EARLY_PENALTY + len(_inv)
                                    _note += ("; invents speech in a hop with no line (%s at "
                                              "%.2fs)" % (_inv[0][0], _inv[0][1]))
                            if _hw is not None and i > 0:
                                _early = _ht.early_words(_want, _hw[1], overlap_n / float(FPS))
                                if _early:
                                    _ok = False
                                    # v2: the later the first early word, the better,
                                    # so if every try starts early the latest is kept.
                                    _score -= (_ht.SEAMFIX_EARLY_PENALTY
                                               + max(0.0, overlap_n / float(FPS)
                                                     - min(t for _w0, t in _early)))
                                    _note += ("; the line starts early (%s at %.2fs, overlap ends "
                                              "%.2fs)" % (_early[0][0], _early[0][1],
                                                          overlap_n / float(FPS)))
                        _z = _latents.from_dict(_ds)[1].detach().clone()
                        if _kept is None or (_ok, _score) > (_kept[1], _kept[2]):
                            _kept = (_z, _ok, _score, _d_seed, _note, _heard)
                        print(f"[{TAG}] hop {i + 1}: sound draft {_t + 1} (seed {_d_seed}, "
                              f"{sd_w}x{sd_h}): {_note}"
                              + (f' -- heard "{_heard[:120]}"' if _heard else "")
                              + ("" if _ok or _heard is None else
                                 "; drafting again" if _t + 1 < _ht.SOUND_TRIES else ""),
                              flush=True)
                        del _ds, _da
                        if _ok:
                            break
                    del _dc, _dl, _dg
                    if not _kept[1]:
                        print(f"[{TAG}] WARNING: hop {i + 1}: no sound draft passed in "
                              f"{_ht.SOUND_TRIES}; keeping seed {_kept[3]} ({_kept[4]}). "
                              "Check this hop's line.", flush=True)
                    _carry = None
                    if _sfix and _seam_prev and prev_sampled is not None:
                        _pp = _latents.from_dict(prev_sampled)
                        if _pp is not None and len(_pp) >= 2:
                            _carry = _pp[1]
                    latent = _splice_locked_audio(
                        latent, _kept[0], carry=_carry,
                        carry_frames=(overlap_n if _carry is not None else 0),
                        hop_frames=render_length)
                    print(f"[{TAG}] hop {i + 1}: picture renders to the sound of draft "
                          f"seed {_kept[3]} (frozen)", flush=True)
                    del _kept

                if locked is not None:
                    # AFTER the pin: Motion-Context may rewrite this hop's
                    # latent. Locking first would be overwritten. BEFORE
                    # the sampler: the freeze has to be in place when
                    # denoise runs.
                    _t0, _t1 = _alock.hop_audio_window_s(
                        i, hop_length, overlap_n, FPS,
                        lengths=lengths, start_at=hop_starts)
                    if _lead:
                        # The lead-in renders before the hop's place in the song,
                        # so its window opens that much earlier; the trim after
                        # decode puts the hop back on the master clock.
                        _t0 = max(0.0, _t0 - _lead / float(FPS))
                    _parts = _latents.from_dict(latent)
                    if _parts is None or len(_parts) < 2:
                        raise RuntimeError(
                            f"{TAG}: hop {i + 1}: master_audio_file needs a "
                            "joint AV latent and this hop did not have one.")
                    _alen = int(_parts[1].shape[-1])
                    _drv32 = locked.get("wav32_driver", locked["wav32"])
                    _z = _encode_locked_slice(
                        audio_vae, _drv32, _t0, _t1, _alen)
                    latent = _splice_locked_audio(latent, _z)
                    print(f"[{TAG}] hop {i + 1}: audio locked "
                          f"[{_t0:.2f}s-{_t1:.2f}s] of master_audio_file",
                          (locked.get("driver_note") or "").lstrip("; "),
                          flush=True)

                _offload_text_encoder(clip, model)

                if _sd_on:
                    # AFTER the pin, BEFORE the sampler, as the song is. The frames held from
                    # the hop before stay held; after the sampler only the sound's hold is left.
                    _sd_z = _latents.from_dict(_sd_done[i][1])[1]
                    latent, _mc_prior_mask = _hold_drafted_sound(latent, _sd_z)
                    print(f"[{TAG}] hop {i + 1}: the picture is drawn to the drafted sound "
                          f"({int(_sd_z.shape[-1])} audio steps held)", flush=True)

                if dlg is not None:
                    # AFTER the pin (it may rewrite the latent), BEFORE the sampler.
                    _dparts = _latents.from_dict(latent)
                    _dalen = int(_dparts[1].shape[-1])
                    _dt0, _dt1 = _alock.hop_audio_window_s(
                        i, hop_length, overlap_n, FPS,
                        lengths=lengths, start_at=hop_starts)
                    _dsrc32, _dlines, _dbab = None, [], []
                    if dlg["src"] is not None:
                        _s0, _s1 = _alock.sample_range(_dt0, _dt1, _alock.VAE_SR)
                        _dsrc32 = _alock.fit_samples(dlg["src"]["wav32"], _s1)[..., _s0:_s1]
                        _dlines = _dlg.hop_local(dlg["spans"], _dt0, _dt1)
                    elif _dlg_dl is not None:
                        _ddl = _dlg_dl
                        if ((i > 0 or extend_on) and not hop_restart and prev_sampled is not None
                                and not _dlg_no_carry_for(i, pin_mech_pred)):
                            # The draft continues the sound this hop's overlap
                            # carries, so its first words follow the last hop's.
                            # A picture-only pin carries no sound, so the draft
                            # must not re-freeze the last voice into the head.
                            _pp0 = _latents.from_dict(prev_sampled)
                            if _pp0 is not None and len(_pp0) >= 2:
                                _ddl, _ = _lock_audio_head(_ddl, _pp0[1], overlap_n,
                                                           render_length)
                            del _pp0
                        _d_steps = int(shot.get("steps") or steps)
                        if _d_steps not in sigma_cache:
                            sigma_cache[_d_steps] = _result(_core_call(
                                BasicScheduler, "the sigma schedule",
                                model=model, scheduler=scheduler, steps=_d_steps,
                                denoise=1.0))[0]
                        _dg = _result(_core_call(BasicGuider, "the dialogue draft guider",
                                                 model=model, conditioning=_dlg_dc))[0]
                        _want = _dlg.script_words(block)
                        _lang = _ht.hop_language(block)
                        _d_seed0 = (int(shot["seed"]) if shot.get("seed") is not None
                                    else (int(seed) + i) if seed_per_shot else int(seed))
                        _best = None
                        _carried_s = (overlap_n / float(FPS)
                                      if not hop_start else 0.0)
                        for _t in range(_ht.SOUND_TRIES):
                            _d_seed = (_d_seed0 + _t * _ht.SOUND_RETRY_STRIDE) & 0x7FFFFFFF
                            _push_preview(unique_id, f"hop {i + 1}/{n} dialogue draft {_t + 1}…",
                                          hop=i + 1, total=n)
                            _ds = _result(_core_call(
                                SamplerCustomAdvanced, "the dialogue draft sampler",
                                noise=_result(_core_call(RandomNoise, "the dialogue draft noise",
                                                         noise_seed=_d_seed))[0],
                                guider=_dg, sampler=sampler, sigmas=sigma_cache[_d_steps],
                                latent_image=_ddl))[0]
                            _da = vae_decode_audio(audio_vae, _ds)
                            del _ds
                            _hw = _hear.transcribe_words(_da["waveform"], _da["sample_rate"], _lang)
                            if _hw is None:
                                _lines_t, _bab_t = [], []
                                _ok, _score, _note = True, 0.0, "unchecked"
                            else:
                                _lines_t, _bab_t = _dlg.match_words(_hw[1], _want)
                                # Words in the carried overlap are the last hop's.
                                _bab_t = [s for s in _bab_t if s[0] >= _carried_s]
                                _ok, _score, _note = _ht.judge_sound(_want, _hw[0])
                            if _best is None or (_ok, _score) > (_best[0], _best[1]):
                                _best = (_ok, _score, _da, _lines_t, _bab_t, _d_seed, _note)
                            print(f"[{TAG}] hop {i + 1}: dialogue draft {_t + 1} (seed "
                                  f"{_d_seed}): {_note}"
                                  + (f' -- heard "{_hw[0][:120]}"' if _hw else ""), flush=True)
                            if _ok:
                                break
                        del _dg, _ddl
                        _ok, _score, _da, _dlines, _dbab, _d_seed, _note = _best
                        _w = _da["waveform"].detach().float().cpu()
                        while _w.dim() > 2:
                            _w = _w[0]
                        _dsrc32 = _resample_wav(_w, int(_da["sample_rate"]), _alock.VAE_SR)
                        _dsrc32 = _dlg.silence(_dsrc32, _alock.VAE_SR, _dbab)
                        if not _ok:
                            # A draft that missed the script is a wrong take or a
                            # wrong reading of the script; frozen, either one cuts
                            # real words as babble (10-26). The hop stays generated.
                            print(f"[{TAG}] WARNING: hop {i + 1}: no dialogue draft passed in "
                                  f"{_ht.SOUND_TRIES} ({_note}); the lock is off on this "
                                  "hop, its sound is generated", flush=True)
                            _dsrc32, _dlines, _dbab = None, [], []
                        del _best, _da
                    _dlg_dc = _dlg_dl = None
                    # hand_tie: the previs windows keep the seams; lines and
                    # babble cuts count only between them.
                    _dlines = _dlg.outside(_dlines, _dlg_open)
                    _dbab = _dlg.outside(_dbab, _dlg_open)
                    if _dsrc32 is not None and (dlg["mode"] == "full" or _dlines or _dbab):
                        _dz = _encode_locked_slice(audio_vae, _dsrc32, 0.0,
                                                   _dt1 - _dt0, _dalen)
                        _dm = _dlg.open_steps(
                            _dlg.mask_steps(_dalen, _dlines, dlg["mode"], _dbab), _dlg_open)
                        latent = _splice_dialogue_audio(latent, _dz, _dm)
                        _dlg_hop = {"src32": _dsrc32, "lines": _dlines}
                        print(f"[{TAG}] hop {i + 1}: dialogue lock "
                              + _dlg.describe(_dlines, _dbab, dlg["mode"])
                              + f" ({int((_dm < 1).sum())}/{_dalen} audio steps frozen)",
                              flush=True)
                        del _dz, _dm
                    else:
                        print(f"[{TAG}] hop {i + 1}: dialogue lock: no line on this hop, "
                              "its sound is generated", flush=True)

                # keep_after (CP-13 solo retake): this hop is re-drawn and every
                # later hop is kept from its last render (treated as locked). So the
                # join is generated, not hoped for, this hop's last frames are guided
                # onto the kept next hop's stored opening frames.
                if (shot.get("keep_after") and hop_store is not None and i + 1 < n
                        and not ht and not windowed and not swap and vae is not None
                        and overlap_n):
                    _ka_name = str((shots[i + 1] or {}).get("id") or f"shot{i + 2}")
                    _ka_key = hop_store.get_pointer(_ka_name)
                    _ka_hit = hop_store.get(_ka_key) if _ka_key else None
                    if _ka_hit is not None:
                        _ka_imgs = _ka_hit[0][:int(overlap_n)]
                        cond = _result(_core_call(
                            MiniMaxH3AddGuide, "the keep_after tail guide",
                            positive=cond, latent=latent,
                            frame_idx=-int(_ka_imgs.shape[0]),
                            vae=vae, audio_vae=None, image=_ka_imgs, audio=None))[0]
                        print(f"[{TAG}] hop {i + 1}: keep_after: tail guided onto the kept "
                              f"hop {i + 2}'s opening {int(_ka_imgs.shape[0])} frame(s); "
                              f"hops {i + 2}+ come from their last renders", flush=True)
                        del _ka_imgs
                    else:
                        print(f"[{TAG}] hop {i + 1}: keep_after: hop {i + 2} has no stored "
                              "render to tie to; the hops after it render as usual",
                              flush=True)
                guider = _result(_core_call(
                    BasicGuider, "the guider",
                    model=model, conditioning=cond))[0]
                if shot.get("seed") is not None:
                    shot_seed = int(shot["seed"])
                else:
                    shot_seed = (int(seed) + i) if seed_per_shot else int(seed)
                hop_steps = int(shot.get("steps") or steps)
                if swap and _remake_cond_ready[0]:
                    _rm_sig_tuple = (
                        REMAKE_EDIT_SIGMAS if _remake_mode_kind(swap) == "edit"
                        else REMAKE_SWAP_SIGMAS
                    )
                    hop_sigmas = torch.tensor(_rm_sig_tuple, dtype=torch.float32)
                    hop_steps = len(_rm_sig_tuple) - 1
                    noise = _viggle_remake_noise(cond, shot_seed)
                    sampler = _result(_core_call(
                        KSamplerSelect, "the Viggle Remake euler sampler",
                        sampler_name="euler"))[0]
                    print(f"[{TAG}] swap: Viggle Remake 6-step euler schedule "
                          f"({_remake_mode_kind(swap)} sigmas, seed={shot_seed})",
                          flush=True)
                else:
                    if hop_steps not in sigma_cache:
                        sigma_cache[hop_steps] = _result(_core_call(
                            BasicScheduler, "the sigma schedule",
                            model=model, scheduler=scheduler, steps=hop_steps,
                            denoise=1.0))[0]
                    hop_sigmas = sigma_cache[hop_steps]
                    if hop_steps != int(steps) or shot.get("seed") is not None:
                        print(f"[{TAG}] hop {i + 1} override: seed={shot_seed} "
                              f"steps={hop_steps}", flush=True)
                    noise = _result(_core_call(
                        RandomNoise, "the noise source",
                        noise_seed=shot_seed))[0]
                if derope_on and not ht and not windowed:
                    # what the De-Roper redraws this hop's bursts with, after the film is built
                    _dr_recs[i] = {"cond": _cond_cpu(cond, keep_refs=True), "model": model,
                                   "sigmas": hop_sigmas, "sampler": sampler, "seed": int(shot_seed)}
                if _ab_hop and pin_mech_used == "motion_context":
                    if antiburn_model is None:
                        antiburn_model = _boost_model(
                            model, [(antiburn_name, ANTIBURN_STRENGTH)])
                    _ab_guider = _result(_core_call(
                        BasicGuider, "the anti-burn guider",
                        model=antiburn_model, conditioning=cond))[0]
                    sampled = _antiburn_sampled(
                        latent, noise=noise, guider=_ab_guider, plain_guider=guider,
                        sampler=sampler, hop_sigmas=hop_sigmas,
                        plain_steps=ANTIBURN_PLAIN_STEPS, hop_no=i + 1)
                    del _ab_guider
                elif split_on:
                    # The finish runs on its own guider only when it has its
                    # own model; the conditioning is the hop's either way, so
                    # the pin and the guides reach the finish too.
                    finish_guider = guider
                    if refine_model is not None:
                        finish_guider = _result(_core_call(
                            BasicGuider, "the split finish guider",
                            model=split_model, conditioning=cond))[0]
                    sampled = _split_sampled(
                        latent, noise=noise, guider=guider,
                        finish_guider=finish_guider, sampler=sampler,
                        finish_sampler=refine_sampler_obj,
                        hop_sigmas=hop_sigmas, sigma_cache=sigma_cache,
                        hop_steps=hop_steps,
                        k=_split_k(refine_steps, hop_steps), hop_no=i + 1,
                        label=(sampler_name if str(refine_sampler) == "same"
                               else f"{sampler_name} -> {refine_sampler}")
                              + (", refine_model" if refine_model is not None else ""))
                    del finish_guider
                else:
                    sampled = _result(_core_call(
                        SamplerCustomAdvanced, "the sampler",
                        noise=noise, guider=guider, sampler=sampler,
                        sigmas=hop_sigmas, latent_image=latent))[0]

                if ht and _ht_tail_hold > 0:
                    # The tail hold's mask must not ride into decode, refine or the cache.
                    sampled = dict(sampled)
                    if _ht_tail_prior is None:
                        sampled.pop("noise_mask", None)
                    else:
                        sampled["noise_mask"] = _ht_tail_prior
                if (not hop_start
                        and pin_mech_used == "motion_context"
                        and prev_sampled is not None):
                    if locals().get("_mc_inpaint_hold", 0) > 0:
                        sampled = dict(sampled)
                        if locals().get("_mc_prior_mask") is None and locked is None and not (ht and sound_first):
                            sampled.pop("noise_mask", None)
                        elif locals().get("_mc_prior_mask") is not None:
                            sampled["noise_mask"] = locals().get("_mc_prior_mask")
                    sampled = _calibrate_overlap_latent(
                        sampled, pin_latent, overlap_n, hop_no=i + 1,
                        stats=OVERLAP_STATS_LOCK)
                elif (ht and i > 0 and not locals().get("_free", True)
                        and prev_sampled is not None):
                    if locals().get("_mc_inpaint_hold", 0) > 0:
                        sampled = dict(sampled)
                        if locals().get("_mc_prior_mask") is None and locked is None and not (ht and sound_first):
                            sampled.pop("noise_mask", None)
                        elif locals().get("_mc_prior_mask") is not None:
                            sampled["noise_mask"] = locals().get("_mc_prior_mask")
                    sampled = _calibrate_ht_latent(
                        sampled, prev_sampled, overlap_n, hop_no=i + 1)

                # Refine, before the decode so `full` reaches the delivered
                # pixels. After the sampler, so pin_mech / the guides / the
                # audio lock are all already spent and none of them can see it.
                refined_for_pin = None
                if str(hop_refine) not in ("off", "split"):
                    if str(hop_refine) == "pin_only" and i >= n - 1:
                        # Nothing downstream would ever read it.
                        print(f"[{TAG}] hop {i + 1}: refine skipped "
                              "(pin_only, last hop teaches nobody)", flush=True)
                    elif _ab_hop:
                        print(f"[{TAG}] hop {i + 1}: refine skipped (anti-burn hop: the "
                              "LoRA keeps the join clean, refine would soften it twice)",
                              flush=True)
                    elif hop_is_start:
                        if float(refine_detail_sigma) > 0.0:
                            _sp = _latents.from_dict(sampled)
                            if _sp:
                                _refine_hi_ref[0] = _rblend.high_rms_stats(
                                    _stream_5d(_sp[0]), sigma=refine_detail_sigma)
                        print(f"[{TAG}] hop {i + 1}: refine skipped "
                              "(start hop has no Motion-Context drift; "
                              "clean high-band RMS anchor stored)", flush=True)
                    else:
                        _rguider = guider
                        _rmodel = model
                        if refine_model is not None:
                            # Its own model, so its own guider: the hop's guider
                            # is bound to the hop's model and would ignore this
                            # input entirely. Conditioning still follows
                            # refine_cond -- the model changes, not what the
                            # refine is being pulled toward.
                            _rmodel = refine_model
                            _rguider = _result(_core_call(
                                BasicGuider, "the refine guider (refine_model)",
                                model=refine_model,
                                conditioning=(base_cond
                                              if str(refine_cond) == "base"
                                              else cond)))[0]
                        elif str(refine_cond) == "base":
                            _rguider = _result(_core_call(
                                BasicGuider, "the refine guider (base cond)",
                                model=model, conditioning=base_cond))[0]
                        # Hold the pinned head out of the refine, and the audio
                        # out of it separately. Only hops 2+ have a head -- hop
                        # 1's first frames continue nothing, so freezing them
                        # would just leave the opening grainier than the rest of
                        # the chain. Audio has no such exemption: hop 1's voice
                        # is what every later hop's pin continues, so gating the
                        # two together left the whole chain sounding re-cooked.
                        _rin, _rfrozen, _rafrz = sampled, 0, False
                        _do_head = (str(refine_head) == "freeze"
                                    or float(refine_detail_sigma) > 0.0) and not hop_is_start
                        _do_aud = (str(refine_audio) == "freeze")
                        if _do_head or _do_aud:
                            _rin, _rfrozen, _rafrz = _refine_head_freeze(
                                sampled, overlap_n, freeze_head=_do_head,
                                freeze_audio=_do_aud)
                            if _do_head and not _rfrozen:
                                print(f"[{TAG}] hop {i + 1}: refine_head="
                                      "freeze had nothing to freeze "
                                      f"(overlap {overlap_n}f is off the "
                                      "latent grid)", flush=True)
                            if _rfrozen or _rafrz:
                                _held = []
                                if _rfrozen:
                                    _held.append(
                                        f"head ({overlap_n}f pin = {_rfrozen} "
                                        f"video steps, ramp "
                                        f"{REFINE_HEAD_RAMP})")
                                if _rafrz:
                                    _held.append("audio whole")
                                print(f"[{TAG}] hop {i + 1}: refine holds "
                                      + " + ".join(_held), flush=True)
                        _ref = _refine_sampled(
                            _rin, model=_rmodel, guider=_rguider,
                            sampler=refine_sampler_obj,
                            scheduler=refine_sched,
                            steps=(int(refine_steps) or int(hop_steps)),
                            denoise=float(refine_denoise), seed=shot_seed,
                            align="lowsig",
                            lowsig_target=_lowsig_target,
                            hop_sigmas=hop_sigmas, hop_steps=int(hop_steps),
                            sigma_cache=sigma_cache, hop_no=i + 1,
                            sampler_label=(sampler_name
                                           if str(refine_sampler) == "same"
                                           else str(refine_sampler)),
                            cond_label=str(refine_cond),
                            own_model=(refine_model is not None))
                        # SamplerCustomAdvanced copies the input dict, so the
                        # freeze mask would ride out on the result and into
                        # prev_sampled. Put back whatever the hop itself left
                        # there -- usually nothing, the audio lock when a master
                        # track is loaded.
                        if _rfrozen or _rafrz:
                            _ref = dict(_ref)
                            if sampled.get("noise_mask") is None:
                                _ref.pop("noise_mask", None)
                            else:
                                _ref["noise_mask"] = sampled["noise_mask"]
                        _ref = _refine_blend_latent(
                            sampled, _ref, refine_keys,
                            str(refine_blend_interp), hop_no=i + 1,
                            detail_sigma=refine_detail_sigma,
                            hi_ref_box=_refine_hi_ref,
                            is_start=hop_is_start,
                            freeze_audio=_do_aud,
                            head_steps=_rfrozen)
                        if str(hop_refine) == "full":
                            # Delivered pixels AND the next teacher.
                            sampled = _ref
                        else:
                            # pin_only: the teacher only. The decode below still
                            # runs on the first pass, so not one delivered pixel
                            # of this hop moves.
                            refined_for_pin = _latent_cpu(_ref)
                        del _ref

                if _xtra:
                    # ht_seam_fix v2: drop the extra tail (latent, picture, sound)
                    # before anything measures, decodes, caches or hands it on.
                    sampled = _drop_latent_tail(sampled, _xtra)
                    if refined_for_pin is not None:
                        refined_for_pin = _drop_latent_tail(refined_for_pin, _xtra)
                    print(f"[{TAG}] hop {i + 1}: dropped the last {_xtra} rendered frames "
                          f"(the bright tail); delivers {hop_length}f (ht_seam_fix)", flush=True)
                if _sfix and _ht.SEAMFIX_ANCHOR:
                    if _mean_ref[0] is None or i == 0:
                        _, _mean_ref[0] = _mean_anchor(sampled, None, 0.0)
                        print(f"[{TAG}] hop {i + 1}: latent mean reference stored "
                              "(ht_seam_fix)", flush=True)
                    else:
                        # v2: 0.3, and not on the carried overlap latents.
                        sampled, _ = _mean_anchor(
                            sampled, _mean_ref[0], _ht.SEAMFIX_ANCHOR_STRENGTH_V2,
                            skip=(_ht.SEAMFIX_ANCHOR_SKIP if _seam_prev else 0),
                            ramp=(_ht.SEAMFIX_ANCHOR_RAMP if _seam_prev else 0))
                if _sd_on:
                    # A refine or finish pass may have touched the sound: the draft is the sound.
                    sampled = _with_audio(sampled, _sd_z)
                    if refined_for_pin is not None:
                        refined_for_pin = _with_audio(refined_for_pin, _sd_z)
                _dv = None
                if defer_last_decode and i == n - 1 and not _lead:
                    _fallback_lat = dict(sampled)   # _vae_prefix kept for a real decode
                    _dv = _decode_audio_only(audio_vae, sampled, height, width)
                if _dv is not None:
                    imgs, audio = _dv
                    _hop_deferred = True
                    deferred_decodes.append({"latent": _fallback_lat})
                    print(f"[{TAG}] hop {i + 1}: pass-1 frames not decoded (the upscale "
                          f"2nd pass re-draws them from the latent); sound decoded, "
                          f"{int(imgs.shape[0])} frames", flush=True)
                else:
                    imgs, audio = _decode_av(vae, audio_vae, sampled)
                    imgs = imgs.contiguous().cpu()
                wav = audio["waveform"].contiguous().cpu()
                sr = int(audio["sample_rate"])
                if _lead:
                    # Restart lead-in: the head is never delivered, cached or
                    # measured. `sampled` keeps it (the next hop pins on the tail;
                    # the upsampler drops it via "drop").
                    _ls = _audio_samples(_lead, sr)
                    imgs = imgs[_lead:].contiguous()
                    wav = wav[..., _ls:].contiguous()
                    print(f"[{TAG}] hop {i + 1}: dropped the {_lead}-frame restart lead-in "
                          f"({_ls} audio samples); delivers {int(imgs.shape[0])}f", flush=True)
                audio = {"waveform": wav, "sample_rate": sr}
                if (swap and _remake_cond_ready[0] and _swap_src_audio[0] is not None
                        and _swap_amode[0] in ("keep_clip_audio", "master_audio_lock")):
                    # The sound was held, so the output's sound IS the source: the
                    # original waveform goes on, not its audio-VAE round trip.
                    audio = _fit_wav(_swap_src_audio[0], int(imgs.shape[0]))
                    wav, sr = audio["waveform"], int(audio["sample_rate"])
                    print(f"[{TAG}] swap: {_swap_amode[0]}: source waveform spliced on "
                          f"losslessly ({int(imgs.shape[0])} frames)", flush=True)
                if ht and boost_model is None and not split_on and str(hop_refine) == "off":
                    # chain_00155: hop 4 held its head window for 22 frames, then cut
                    # to another shopfront the moment the guide ran out; its previs
                    # was clean. The hop checks itself like the previs does and
                    # renders once more on a seed clear of every other. The kept take is
                    # cached under the hop's own key (its planned seed), so a hit serves it.
                    _hcuts = _ht.unplanned_cuts(_ht.previs_cuts(imgs), block)
                    if _hcuts and not _ht.HOP_RETAKE:
                        print(f"[{TAG}] WARNING: hand-tie hop {i + 1}: cuts at "
                              + ", ".join(f"f{c} ({c / FPS:.2f}s)" for c in _hcuts)
                              + " that the beat does not write; a beat that moves to a "
                              "new place asks for a cut. Retake the hop with its own "
                              "seed if it shows.", flush=True)
                    elif _hcuts:
                        _rs = (shot_seed + _ht.PREVIS_RETRY_STRIDE) & 0x7FFFFFFF
                        print(f"[{TAG}] hand-tie hop {i + 1}: seed {shot_seed} cuts at "
                              + ", ".join(f"f{c} ({c / FPS:.2f}s)" for c in _hcuts)
                              + f"; rendering it again on seed {_rs}", flush=True)
                        _n2 = _result(_core_call(RandomNoise, "the hop retake noise",
                                                 noise_seed=_rs))[0]
                        _s2 = _result(_core_call(
                            SamplerCustomAdvanced, "the hop retake sampler",
                            noise=_n2, guider=guider, sampler=sampler,
                            sigmas=hop_sigmas, latent_image=latent))[0]
                        if _xtra:
                            _s2 = _drop_latent_tail(_s2, _xtra)
                        if (i > 0 or extend_on) and not locals().get("_free", True) and prev_sampled is not None:
                            if locals().get("_mc_inpaint_hold", 0) > 0:
                                _s2 = dict(_s2)
                                if locals().get("_mc_prior_mask") is None and locked is None and not (ht and sound_first):
                                    _s2.pop("noise_mask", None)
                                elif locals().get("_mc_prior_mask") is not None:
                                    _s2["noise_mask"] = locals().get("_mc_prior_mask")
                            _s2 = _calibrate_ht_latent(
                                _s2, prev_sampled, overlap_n, hop_no=i + 1)
                        _i2, _a2 = _decode_av(vae, audio_vae, _s2)
                        _i2 = _i2.contiguous().cpu()
                        _c2 = _ht.unplanned_cuts(_ht.previs_cuts(_i2), block)
                        if len(_c2) < len(_hcuts):
                            sampled, imgs = _s2, _i2
                            wav = _a2["waveform"].contiguous().cpu()
                            sr = int(_a2["sample_rate"])
                            audio = {"waveform": wav, "sample_rate": sr}
                        if _c2:
                            print(f"[{TAG}] WARNING: hand-tie hop {i + 1}: the retake cuts too, at "
                                  + ", ".join(f"f{c}" for c in _c2) + "; keeping the take with "
                                  "fewer cuts. A beat that moves to a new place asks for a cut.",
                                  flush=True)
                        else:
                            print(f"[{TAG}] hand-tie hop {i + 1}: seed {_rs} holds one take",
                                  flush=True)
                        del _n2, _s2, _i2, _a2
                if _dlg_hop is not None and _dlg_hop["lines"]:
                    _dsr = _resample_wav(_dlg_hop["src32"], _alock.VAE_SR, sr)
                    wav = _batch_wav(_dlg.splice_cores(
                        audio["waveform"].contiguous().cpu(), _dsr, _dlg_hop["lines"], sr))
                    audio = {"waveform": wav, "sample_rate": sr}
                    print(f"[{TAG}] hop {i + 1}: {len(_dlg_hop['lines'])} line(s) delivered "
                          "from the source, sample for sample", flush=True)
                if locked is not None:
                    # The pin of the NEXT hop must carry the take, not a
                    # decoded generate. Replace this hop's audio with the
                    # matching window of the recording.
                    _t0, _t1 = _alock.hop_audio_window_s(
                        i, hop_length, overlap_n, FPS,
                        lengths=lengths, start_at=hop_starts)
                    audio = _slice_take_audio(locked, _t0, _t1, sr)
                    wav = _batch_wav(audio["waveform"].contiguous().cpu())
                    audio = {"waveform": wav, "sample_rate": sr}
                this_sampled = (refined_for_pin if refined_for_pin is not None
                                else _latent_cpu(sampled))
                if (float(MC_TRFLOW_SIGMA) > 0.0 and _mcb.SNAP.get("x0") is not None
                        and not windowed and not ht and i + 1 < n):
                    print(f"[{TAG}] hop {i + 1}: T-RFlow hand-off = x0 at sigma "
                          f"{_mcb.SNAP['sigma']:.3f}", flush=True)
                    this_sampled = dict(this_sampled, samples=_mcb.as_av(
                        _mcb.SNAP["x0"], this_sampled["samples"]))
                    this_sampled.pop("noise_mask", None)
                _mcb.SNAP.clear()
                if (float(MC_KEYSTONE_PROG) > 0.0 and (hop_start)
                        and this_sampled is not None):
                    _ks = _latents.from_dict(this_sampled)
                    if _ks:
                        _mc_keystone = _ks[0][:, :, 0:1].clone()
                _mo_src = _latents.from_dict(sampled)
                if _mo_src:
                    _mo = _latents.motion_overload_score(_mo_src[0])
                    if _mo is not None:
                        hop_motion_scores.append((i + 1, _mo))
                        if _mo["overloaded"]:
                            print(f"[{TAG}] hop {i + 1}: {_mo['note']} "
                                  "(hint: soften rapid action adjectives or raise shift_video/steps)",
                                  flush=True)
                if upsample_on:
                    # `sampled`, not `this_sampled`: under pin_only those
                    # differ, and the upsampler redraws what was delivered.
                    up_latent = (this_sampled if refined_for_pin is None
                                 else _latent_cpu(sampled))
                    up_cond = (_cond_cpu(base_cond, keep_refs=(boost_pass_on or not regen2k_on))
                               if (boost_pass_on or (float(upsample_denoise) > 0.0 and not upsample_guide_factor
                                   and (not regen2k_on or str(regen2k_cond) == "hop_text")))
                               else None)

                # base_cond is deleted with cond because it is usually the
                # same object: keeping the name alive would hold one hop's
                # conditioning resident until the next hop overwrites it.
                del sampled, latent, cond, base_cond, guider, noise
                mm.soft_empty_cache()

                if (hop_store is not None and hop_key is not None
                        and pin_mech_used != pin_mech_pred):
                    print(f"[{TAG}] hop {i + 1} pinned by {pin_mech_used} but its "
                          f"cache key says {pin_mech_pred}; not caching this hop",
                          flush=True)
                elif hop_store is not None and hop_key is not None:
                    # `prev_key` is the hop this one was generated against.
                    # A locked hop is served by pointer whatever its key, so
                    # this is the only record of which join it belongs to.
                    _put_meta = {"hop": i + 1, "of": n, "block": block[:400],
                                 "pin_mech": pin_mech_used,
                                 "prev_key": None if (hop_restart or ht) else prev_key,
                                 **({"ht_windows": [hop_payload["head"], hop_payload["tail"]],
                                     "ht_previs_key": ht_previs_keys.get(ht_pos[i][0])}
                                    if ht else {}),
                                 **({"sound_draft": _sd_done[i][0]} if _sd_on else {})}
                    if _hop_deferred:
                        # No frames to store (not decoded): latent + sound only.
                        _put_ok = hop_store.put_latent(
                            hop_key, wav, sr, _put_meta, this_sampled,
                            int(imgs.shape[0]), int(imgs.shape[1]), int(imgs.shape[2]))
                    else:
                        hop_store.put(hop_key, imgs, wav, sr, _put_meta,
                                      latent=this_sampled, background=True)
                        _put_ok = True
                    if _put_ok:
                        hop_store.set_pointer(
                            str(shot.get("id") or f"shot{i + 1}"), hop_key)
                    # Go on with what a hit returns: a chained hand-tie section
                    # keys its previs on this hop's frames.
                    if not _hop_deferred:
                        imgs, wav = _store.as_stored(imgs, wav)

            # Kept fixes of this hop (hop_fix.py, the Timeline's "Fix a part"). After the
            # store, so the cached hop stays as rendered and no key moves; the frames the
            # next hop continues from are never touched, so the hand-off below is unchanged.
            if hop_store is not None and hop_key is not None:
                if not (ht or windowed or swap or locked_served):
                    # a locked hop may be served under another prompt than this one
                    try:
                        _hop_fix.save_source(
                            hop_store, hop_key,
                            _shift_timestamps_back(block, _lead / float(FPS)), hop_images,
                            {"seed": int(seed),
                             "sampler_name": str(sampler_name), "scheduler": str(scheduler),
                             "steps": int(shot.get("steps") or steps),
                             "shift_video": float(shift_video), "shift_audio": float(shift_audio),
                             "ref_image_size": str(ref_image_size),
                             "song": bool(str(master_audio_file or "").strip())})
                    except Exception as _e:  # noqa: BLE001 -- the film does not depend on it
                        print(f"[{TAG}] hop {i + 1}: cannot be fixed later ({_e!r})", flush=True)
                _next_on = i + 1 < n and str(shots[i + 1].get("anchor") or "") != "restart"
                imgs, wav, _fix_notes, _fix_lat = _hop_fix.apply(
                    hop_store, hop_key, imgs, wav, tail=int(overlap_n) if _next_on else 0,
                    frames=not _hop_deferred)
                if _fix_notes:
                    audio = {"waveform": wav, "sample_rate": sr}
                    for _fn in _fix_notes:
                        print(f"[{TAG}] hop {i + 1}: {_fn}", flush=True)
                if _fix_lat:
                    if up_latent is not None:
                        up_latent = _hop_fix.splice(up_latent, _fix_lat)
                    if _hop_deferred and deferred_decodes:
                        deferred_decodes[-1]["latent"] = _hop_fix.splice(
                            deferred_decodes[-1]["latent"], _fix_lat)

            # Tone compensation, at the one point both the render and the
            # cache-hit paths have converged.
            #
            # It sits AFTER hop_store.put on purpose, so the cache holds raw
            # hops and the mode stays out of the hop key -- switching modes
            # then costs nothing instead of invalidating ~285 MB an entry.
            # It sits BEFORE the master write and before `prev_imgs` is taken,
            # which is the half that matters: `prev_imgs` is what feeds the next
            # hop's Qwen <Picture 1> pin and the AddGuide guide image, so
            # correcting here is what stops the drift compounding rather than
            # merely repainting the master. Each hop is measured against the
            # previous hop's ALREADY CORRECTED tail, so the whole chain lands on
            # hop 1's tone.
            tone_note = ""
            if ht:
                # The HEAD window only: the tail span is cut from the film, and
                # guided at -22 it renders ~10 /255 brighter than what is kept
                # (chain_00144), so matching it darkened the kept frames. The join
                # is closed by seam_bend at the master write.
                _si, _k = ht_pos[i]
                _wp, _ws = ht_windows[_si]
                # The hop's sound is H3's own, as rendered. calm_hop_audio (removed 10-31)
                # swapped quiet hops for a low-passed noise bed: on tokyo_walk2 every
                # silent hop sat at a 340-570 Hz centroid against 2-3 kHz on the line
                # hops, so the film switched between street sound and hum hop to hop.
                _tone_head = _wp[_k]
                # (prev-hop head tone match / SEAMFIX_TONE_MATCH skip: removed with
                # ht_seam_source; every hand-tie hop matches its previs head window.)
                if (_tone_head is None
                        or _ht.free_head(_k, ht_chained[_si], start_image is not None)):
                    # No head window to match: this hop sets the section's opening
                    # tone. The next hop's body grade is what meets it.
                    imgs = imgs.clamp(0.0, 1.0)
                else:
                    imgs, (_ho, _to) = _ht.tone_match(imgs, _tone_head, None)
                    tone_note = ("hand-tie head " + "/".join("%+.1f" % (float(v) * 255) for v in _ho)
                                 + " /255")
                    print(f"[{TAG}] hop {i + 1} tone: {tone_note}", flush=True)
            if tone_on and not ht:
                if i > 0 and prev_imgs is not None:
                    imgs, tone_note = _tone.compensate(
                        prev_imgs, imgs, tone_mode, overlap_n)
                else:
                    # Hop 1 has nothing to match against, but the corrected hops
                    # come back clamped and an unclamped hop 1 beside them would
                    # make the master inconsistent with itself.
                    imgs = imgs.clamp(0.0, 1.0)
                if tone_note:
                    print(f"[{TAG}] hop {i + 1} tone: {tone_note}", flush=True)

            # The chain-wide half of `anchor`, stacked on the seam correction
            # above. It runs here for the same reason that one does: `prev_imgs`
            # is taken below, so correcting now is what stops the drift feeding
            # the next hop rather than merely repainting the master.
            if anchor_on and not ht:
                shot_tone = str(shot.get("tone") or "")
                _is_chroma = (tone_mode == "chroma")
                _stats_fn = _tone.chroma_stats if _is_chroma else _tone.anchor_stats
                _pull_fn = _tone.chroma_pull if _is_chroma else _tone.anchor_pull
                if i == 0 and not anchor_from_still:
                    anchor_ref = _stats_fn(imgs)
                    if anchor_ref is not None:
                        print(f"[{TAG}] " + ("chroma" if _is_chroma else "tone")
                              + " anchor set from hop 1"
                              + (": " + _tone.anchor_note(anchor_ref) if not _is_chroma else " (L* preserved)"),
                              flush=True)
                elif shot_tone == "rebase":
                    anchor_ref = _stats_fn(imgs)
                    print(f"[{TAG}] hop {i + 1}: tone=rebase, anchor moved to "
                          f"this hop; later hops hold ITS level", flush=True)
                elif shot_tone == "free":
                    print(f"[{TAG}] hop {i + 1}: tone=free, anchor pull skipped",
                          flush=True)
                else:
                    imgs, anchor_note = _pull_fn(
                        imgs, anchor_ref, strength=float(tone_anchor),
                        ramp=(0 if (hop_start) else _tone.ANCHOR_RAMP))
                    if anchor_note:
                        tone_note = (tone_note + " + " + anchor_note
                                     if tone_note else anchor_note)
                        print(f"[{TAG}] hop {i + 1} tone: {anchor_note}",
                              flush=True)

            # Drift meter: which hops start a scene (measured against themselves).
            drift_scene_first.append(bool(
                hop_start or str(shot.get("tone") or "") == "rebase"))
            if not hop_trims:
                keep_n = int(imgs.shape[0])
                if write_pos + keep_n > total_frames:
                    raise ValueError(
                        f"{TAG}: hop {i + 1} overruns the preallocated master "
                        f"({write_pos + keep_n} > {total_frames}). A hop decoded a "
                        f"different length than planned.")
                if i > 0:
                    seam_marks.append(int(write_pos))
                ht_hop_start = int(write_pos)
                ht_section_starts.append(int(write_pos))
                master_imgs[write_pos:write_pos + keep_n] = imgs
                write_pos += keep_n
                if i == 0 and not extend_on:
                    master_wav = wav
                else:
                    # A cut. The last 5 ms of the master fades out and the
                    # first 5 ms of this hop fades in, then the two are
                    # concatenated with no overlap, so the soundtrack keeps
                    # its length.
                    _mw = _batch_wav(master_wav)
                    _nw = _batch_wav(wav)
                    _m = min(int(sr * 0.005), int(_mw.shape[-1]), int(_nw.shape[-1]))
                    if _m >= 1:
                        _t = torch.linspace(0, 1, _m, dtype=_mw.dtype, device=_mw.device)
                        _fo = torch.cos(_t * math.pi / 2)
                        _fi = torch.sin(_t * math.pi / 2)
                        while _fo.ndim < _mw.ndim:
                            _fo = _fo.unsqueeze(0)
                            _fi = _fi.unsqueeze(0)
                        master_wav = torch.cat([
                            _mw[..., :-_m], _mw[..., -_m:] * _fo,
                            _nw[..., :_m] * _fi, _nw[..., _m:]], dim=-1)
                    else:
                        master_wav = torch.cat([_mw, _nw], dim=-1)
                    print(
                        f"[{TAG}] hop {i + 1}: restart, wrote all {keep_n} "
                        f"frames (no overlap trim)",
                        flush=True,
                    )
            elif ht:
                # Hand-tie cuts at the START of the shared window, not its end.
                # Both hops render that window; the previous hop renders it
                # under the -22 guide, which steps its level frame to frame
                # (raw hops of chain_00142: -11/255 at frame -5, +4..+6 at -20),
                # while this hop renders it under the frame-0 guide and holds
                # (-3 at worst). So the previous hop's tail span is overwritten
                # and this hop is written whole. Same film length.
                keep_n = int(imgs.shape[0])
                write_pos -= overlap_n
                if write_pos + keep_n > total_frames:
                    raise ValueError(
                        f"{TAG}: hop {i + 1} overruns the preallocated master "
                        f"({write_pos + keep_n} > {total_frames}). A hop decoded a "
                        f"different length than planned.")
                seam_marks.append(int(write_pos))
                # No full-frame grade. body_grade added one constant per channel
                # to every pixel of the incoming hop. On seamAB_prev_hop_00029
                # (previs only, 4 hops) the body climbed R119, R137, R182, R189:
                # each hot end was copied onto the next scene, like a LUT.
                # seam_bend stays off this join: it paints the outgoing hop
                # toward the contact frame.
                ht_hop_start = int(write_pos)
                ht_cuts.append(int(write_pos))
                _prev_ht_win = master_imgs[write_pos:write_pos + overlap_n].clone()
                master_imgs[write_pos:write_pos + keep_n] = imgs
                if HT_V2:
                    # one tone authority: the Lab step at the join, ramped out
                    _fstep = None
                    if write_pos > 0:
                        _tone.seam_ramp(master_imgs, int(write_pos), int(keep_n))
                else:
                    _fstep = _ht.seam_feather(master_imgs, int(write_pos), _prev_ht_win)
                del _prev_ht_win
                if _fstep is not None:
                    print(f"[{TAG}] hop {i + 1} seam feather: "
                          + "/".join("%+.1f" % (float(v) * 255) for v in _fstep) + " /255",
                          flush=True)
                write_pos += keep_n
                master_wav = _batch_wav(master_wav)
                dropped = min(_audio_samples(overlap_n, sr), int(master_wav.shape[-1]) - 1)
                _in = _batch_wav(audio["waveform"])
                # The sound leaves the outgoing hop at its first quiet point in
                # the window, not mid-word at the picture cut (chain_00147).
                _late = _ht.audio_cut(master_wav[..., -dropped:], _in[..., :dropped], sr)
                # The 40 ms crossfade overlaps its two sides, so it used to eat 40 ms
                # of timeline at every join: 11 joins = sound 440 ms ahead of the
                # lips by hop 12 (chain_00153, HTCChainPreview "drift -440 ms").
                # The outgoing hop's dropped tail has the sound to spare, so the
                # left side runs on by the fade length and the length is kept.
                _xf = min(max(1, int(sr * 40 / 1000.0)), dropped - _late)
                master_wav = _xfade_audio(
                    master_wav[..., :int(master_wav.shape[-1]) - dropped + _late + _xf],
                    _in[..., _late:], sr)
                print(
                    f"[{TAG}] hop {i + 1}: cut at the window start, dropped hop {i}'s "
                    f"last {overlap_n} frames; its sound runs {_late / float(sr):.2f}s on "
                    f"to a quiet point",
                    flush=True,
                )
            else:
                if imgs.shape[0] <= overlap_n:
                    raise ValueError(
                        f"{TAG}: hop {i + 1} decoded {int(imgs.shape[0])} frames; "
                        f"need more than overlap {overlap_n}"
                    )
                keep_n = int(imgs.shape[0]) - overlap_n
                if write_pos + keep_n > total_frames:
                    raise ValueError(
                        f"{TAG}: hop {i + 1} overruns the preallocated master "
                        f"({write_pos + keep_n} > {total_frames}). A hop decoded a "
                        f"different length than planned.")
                seam_marks.append(int(write_pos))
                master_imgs[write_pos:write_pos + keep_n] = imgs[overlap_n:]
                # A hard cut on a continuation (_assemble_next cut=) is a new
                # scene and never takes the bridge (it pulsed the new scene
                # toward the old one). The 0.2 s freeze that used to
                # follow a cut is gone: the user saw it fix nothing (11-05).
                if SEAM_BRIDGE and str((shot.get("directives") or {}).get("join") or "") != "hard_cut":
                    _bridge_motion_seam(master_imgs, int(write_pos), int(keep_n))
                # Seam ramp under `anchor`/`chroma`: the touching frame pair still
                # disagrees after the overlap-average match; remove that step from
                # this hop's head only (tone.seam_ramp). A hard cut keeps its change.
                if anchor_on and str((shot.get("directives") or {}).get("join") or "") != "hard_cut":
                    _seam_note = _tone.seam_ramp(master_imgs, int(write_pos), int(keep_n))
                    if _seam_note:
                        print(f"[{TAG}] hop {i + 1} seam ramp: {_seam_note}", flush=True)
                write_pos += keep_n
                head_n = _audio_samples(overlap_n, sr)
                master_wav = _xfade_keep(
                    master_wav, _batch_wav(audio["waveform"]), head_n, sr)
                dropped = head_n
                print(
                    f"[{TAG}] hop {i + 1}: dropped {overlap_n} frames / {dropped} audio samples",
                    flush=True,
                )

            if upsample_on:
                _up = _latents.from_dict(up_latent) if up_latent is not None else None
                if ht and hop_trims and upsample_hops:
                    # The master cut the previous hop's tail span, not this head.
                    upsample_hops[-1]["tail"] = int(overlap_n)
                    upsample_hops[-1]["frames"] -= int(overlap_n)
                upsample_hops.append({
                    "hop": i + 1,
                    "video": (_up[0] if _up and len(_up) == 2 else None),
                    "audio": (_up[1] if _up and len(_up) == 2 else None),
                    "cond": up_cond,
                    "start": not hop_trims,
                    "drop": (int(overlap_n) if (hop_trims and not ht)
                             else 0),   # the lead-in is off under upsample (see RESTART_LEAD_IN)
                    "frames": int(keep_n),
                    # pin_only caches the REFINED latent, not the delivered one
                    "stand_in": bool(cached is not None
                                     and str(hop_refine) == "pin_only"),
                })
                del _up

            if want_sheet:
                # The frames this hop actually CONTRIBUTES: a chain start
                # (hop 1 or a restart) gives all of them, a continuation
                # gives what survives the overlap trim. Showing imgs[0] on
                # a continuation would show a frame the master never contains.
                _f0 = imgs[overlap_n] if (hop_trims and not ht) else imgs[0]
                _row_seed = (int(shot["seed"]) if shot.get("seed") is not None
                             else ((int(seed) + i) if seed_per_shot else int(seed)))
                sheet_rows.append({
                    "hop": i + 1,
                    "first": _sheet.small(_f0),
                    "last": _sheet.small(imgs[-1]),
                    "beat": (shot.get("beat") or "").strip() or "(continues)",
                    "directives": dict(shot.get("directives") or {}),
                    "note": ("tone: " + tone_note) if tone_note else None,
                    "meta": [
                        f"{int(imgs.shape[0])}f",
                        f"seed {_row_seed}",
                        f"{int(shot.get('steps') or steps)} steps",
                        "cached" if cached is not None else None,
                        f"pin {pin_mech_used}" if (i > 0 or extend_on) else None,
                        f"tone={shot.get('tone')}" if shot.get("tone") else None,
                    ],
                })

            # The join, as two pictures: the previous hop's last delivered frame
            # and this hop's first. Sent together so the panel can show the
            # actual seam rather than one frame per hop.
            seam_frame = imgs[0] if ((i > 0 or extend_on) and not _hop_deferred) else None
            if _hop_deferred and deferred_decodes:
                # Where the stand-in landed in the master: frames [end - n, end),
                # taken from the decode's last n frames.
                deferred_decodes[-1].update(end=int(write_pos), n=int(keep_n))
            # Overlap tail for Qwen; full sampler latent for Motion-Context.
            tail_n = overlap_n if overlap_n else 1
            prev_imgs = imgs[-tail_n:].clone()
            prev_audio = {"waveform": _tail_audio(audio, overlap_n)["waveform"].clone(),
                          "sample_rate": sr}
            prev_sampled = this_sampled
            if (MC_PIN_ENCODED and not ht and i + 1 < n and prev_sampled is not None
                    and str(pin_mech) in ("auto", "motion_context")):
                prev_sampled = _encoded_pin(prev_sampled, imgs, vae, i + 1)
            # anchor+carry: the pixel anchor above repaints the master, but the next
            # continuation is pinned from this latent. Pull it to the scene's first
            # hop so the drift stops compounding. A scene starts at hop 1, a restart
            # or tone=rebase; tone=free hands its latent on as rendered.
            if (carry_on and not ht and not windowed and i + 1 < n
                    and prev_sampled is not None):
                _ct = str(shot.get("tone") or "")
                if hop_start or _ct == "rebase" or carry_ref is None:
                    carry_ref = _latents.channel_stats(prev_sampled)
                    if carry_ref is not None:
                        print(f"[{TAG}] hop {i + 1}: carry anchor set from this hop "
                              "(scene start)", flush=True)
                elif _ct == "free":
                    print(f"[{TAG}] hop {i + 1}: tone=free, carry pull skipped", flush=True)
                else:
                    prev_sampled, _cnote = _latents.carry_pull(prev_sampled, carry_ref)
                    if _cnote:
                        print(f"[{TAG}] hop {i + 1} {_cnote}", flush=True)
            prev_key = hop_key
            _push_preview(
                unique_id, f"hop {i + 1}/{n} done",
                frame=(None if _hop_deferred else prev_imgs[-1]), hop=i + 1, total=n,
                pin_mech=(pin_mech_used if (i > 0 or extend_on) else None),
                frac=(write_pos / float(total_frames) if total_frames else None),
                seam_frame=seam_frame,
                meta={"cached": cached is not None,
                      "key": (hop_key[:8] if hop_key else None),
                      "frames": int(write_pos), "of_frames": int(total_frames),
                      "seed": int(shot_seed) if cached is None else None,
                      "steps": int(hop_steps) if cached is None else None,
                      "tone": tone_note or None,
                      "unpaired": (i + 1) in unpaired_joins,
                      # The retake timeline's run record: which render this
                      # hop is, how it was obtained, and where it sits on the
                      # master. Full key, because the timeline fetches the
                      # hop's pictures and playback by it.
                      "timeline": {
                          "key": hop_key,
                          "shot_id": str(shot.get("id") or f"s{i + 1}"),
                          "status": ("locked" if locked_served
                                     else "cached" if cached is not None
                                     else "rendered"),
                          "restart": bool(hop_is_start and i > 0),
                          "start": int(write_pos - keep_n),
                          "delivered": int(keep_n),
                          "overlap": int(overlap_n),
                          "fps": int(FPS),
                      }})
            if derope_on and not ht and int(write_pos) > _dr_ws:
                _dr_spans[i] = (_dr_ws, int(write_pos))
            del imgs, wav, audio
            pbar.update(1)

        model = _base_model   # per-hop dials end with the hop loop
        if previs_only:
            _imgs = torch.cat([m[0] for m in ht_previs_media], dim=0)
            _sr = int(ht_previs_media[0][2])
            _wav = torch.cat([m[1] for m in ht_previs_media], dim=-1)
            head = (f"PREVIS ONLY - {len(ht_previs_media)} section(s), "
                    f"{int(_imgs.shape[0])} frames ({_imgs.shape[0] / FPS:.1f}s) at "
                    f"{int(width)}x{int(height)}. No hop rendered; "
                    + ("the previs is cached, so the full run (dry_run=off) skips it."
                       if hop_store is not None else
                       "cache_hops is off, so the full run renders the previs again. "
                       "Turn cache_hops on to reuse this one."))
            print(f"[{TAG}] {head}", flush=True)
            _sep = chr(10) * 2
            info = head + _sep + _sep.join(
                "===== hand-tie previs %d (%d frames, windows at %s) =====\n%s" % row
                for row in ht_previs_info)
            _push_preview(unique_id, "previs done", hop=n, total=n, frac=1.0,
                          frame=_imgs[-1], meta={"done": True})
            return (_imgs, {"waveform": _wav, "sample_rate": _sr}, info,
                    _sheet.placeholder(width, height))

        if dry:
            _span = (str(lengths[0]) if len(set(lengths)) == 1
                     else "/".join(str(v) for v in lengths))
            head = (f"DRY RUN - {n} hop(s) compiled, nothing rendered. "
                    f"{_span}f each, overlap {overlap_n}, "
                    f"would deliver {total_frames} frames "
                    f"({total_frames / FPS:.1f}s) at {int(width)}x{int(height)}.")
            print(f"[{TAG}] {head}", flush=True)
            _sep = chr(10) * 2
            if extend_on:
                head = (f"extend: {os.path.basename(str(extend_video_file))} -> hop 0, "
                        f"clip prepended to the chain") + _sep + head
            info = head + _sep + _sep.join(
                ("===== hop %d prompt =====" + chr(10) + "%s") % (k, t)
                for k, t in assembled)
            sheet = _sheet.build(
                sheet_rows,
                title=f"DRY RUN - {n} hop(s), {total_frames} frames "
                      f"({total_frames / FPS:.1f}s) - nothing rendered")
            _push_preview(unique_id, f"dry run - {n} hop(s) compiled",
                          hop=n, total=n, frac=1.0,
                          meta={"dry_run": True, "hops": int(n),
                                "would_be_frames": int(total_frames),
                                "done": True})
            # Sized to the geometry the chain WOULD have produced, not 1x1:
            # the images output usually lands in a video encoder, and one black
            # frame at the real resolution both encodes cleanly and shows the
            # dimensions the plan resolved to. One frame is not the master --
            # the 31 GB allocation this mode exists to avoid is untouched.
            return (_sheet.placeholder(width, height),
                    {"waveform": torch.zeros((1, 2, 1024), dtype=torch.float32),
                     "sample_rate": 44100},
                    info,
                    sheet)

        if windowed and win_hops:
            _offload_text_encoder(clip, model)
            master_wav, sr, write_pos, _wkeys = _windowed_render(
                win_hops, master_imgs, model=model, vae=vae, audio_vae=audio_vae,
                sampler=sampler, scheduler=scheduler, steps=int(steps),
                overlap_n=int(overlap_n), width=int(width), height=int(height),
                hop_store=hop_store, salt=chain_salt,
                up_out=(upsample_hops if upsample_on else None), locked=locked, dlg=dlg,
                fix_info={"seed": int(seed), "sampler_name": str(sampler_name),
                          "scheduler": str(scheduler), "steps": int(steps),
                          "shift_video": float(shift_video), "shift_audio": float(shift_audio),
                          "ref_image_size": str(ref_image_size),
                          "song": bool(str(master_audio_file or "").strip())})
            for _row in _wt.timeline(win_hops, _wkeys, int(overlap_n)):
                _i = _row.pop("hop")
                _push_preview(unique_id, f"hop {_i}/{n} done", hop=_i, total=n, pin_mech="sand_tie", meta={
                    "timeline": {**_row, "key": (_row["key"] if hop_store is not None else None),
                                 "shot_id": str(shots[_i - 1].get("id") or f"s{_i}"), "fps": int(FPS)}})
            if upsample_on and regen2k_on:
                # the hop path hands Regen2K conditioning without references
                for _ue in upsample_hops:
                    _ue["cond"] = _cond_cpu(_ue["cond"], keep_refs=False)
            for _ue in upsample_hops:
                if _ue.get("video") is not None:
                    _mo = _latents.motion_overload_score(_ue["video"])
                    if _mo is not None:
                        hop_motion_scores.append((int(_ue.get("hop") or 1), _mo))
                        if _mo["overloaded"]:
                            print(f"[{TAG}] hop {int(_ue.get('hop') or 1)}: {_mo['note']}", flush=True)
            hop_keys.extend(_wkeys)
            win_hops = []
        if write_pos != total_frames:
            print(f"[{TAG}] note: wrote {write_pos} of {total_frames} planned "
                  f"frames; trimming", flush=True)
            master_imgs = master_imgs[:write_pos]
        if ht and master_imgs is not None and HT_V2:
            # v2: seam_ramp already took each join; the tail guide was released early,
            # so no tail swell to flatten. Detail settle stays (it is not tone).
            for _c in ht_cuts:
                _g = _ht.detail_settle(master_imgs, _c)
                if _g:
                    print(f"[{TAG}] hand-tie detail at f{_c}: softest gain {min(_g):.3f}",
                          flush=True)
        elif ht and master_imgs is not None:
            # Flatten the closing -22 tail-guide brightness swell on each
            # section's final hop (which no subsequent hop overwrites).
            _ends = ht_section_starts[1:] + [int(write_pos)]
            for _end_b in _ends:
                _ht.tail_feather(master_imgs, int(_end_b))
            # One- and two-frame level blinks (every guided head dips -3 /255
            # at its frame 17), per section: a restart is a real cut.
            _fix = max([_ht.deflicker(master_imgs[a:b])
                        for a, b in zip(ht_section_starts, _ends)] or [0.0])
            print(f"[{TAG}] hand-tie deflicker: largest correction {_fix * 255:.1f} /255",
                  flush=True)
            for _c in ht_cuts:
                _ht.seam_feather(master_imgs, _c)
                _g = _ht.detail_settle(master_imgs, _c)
                if _g:
                    print(f"[{TAG}] hand-tie detail at f{_c}: softest gain {min(_g):.3f}",
                          flush=True)
        derope_note, _dr_keep = "", []
        if derope_on and master_imgs is not None:
            if windowed or ht:
                derope_note = "skipped: sand_tie / hand_tie hops are not sampled one by one"
            elif upsample_on and upsample_hops:
                derope_note = ("skipped: the upsample / 2nd pass re-draws from the hop latents "
                               "and would replace the de-roped frames")
            else:
                master_imgs, derope_note, _dr_keep = _derope_film(
                    master_imgs, _dr_spans, _dr_recs, hop_keys, hop_store, vae)
            print(f"[{TAG}] de-rope: {derope_note}", flush=True)
            _dr_recs.clear()
        if hop_store is not None:
            hop_store.sweep(keep=list(hop_keys) + _dr_keep)

        # Upsample, once, over the whole film. After every hop, so it cannot
        # reach a pin; before `info` and the preview, so both describe what is
        # actually delivered. A failure here keeps the canvas film rather than
        # losing a render that has already cost every hop -- and says so.
        upsample_note = ""
        if upsample_on and upsample_hops:
            # Release hop-loop state (previs windows, warm prefixes, previs latents,
            # and predecessor tail tensors) and unload resident models before
            # upsampling starts so the upsampler gets clean RAM and VRAM headroom.
            ht_windows.clear()
            ht_warm_windows.clear()
            _ht_pv_lat.clear()
            _ht_pre_ref2va.clear()
            prev_imgs = prev_audio = prev_sampled = None
            _tu._free_all_gpu()
            if any(h["stand_in"] for h in upsample_hops):
                print(f"[{TAG}] upsample: hop_refine=pin_only cached the "
                      "refined latent, not the delivered one; cached hops are "
                      "upsampled from the refined version", flush=True)
            # 0 = auto (the upsampler's memory plan for this machine). Anything
            # else under a floor no tile could fit (e.g. a stale split_finish_aug
            # value cast to INT) is the recipe's budget.
            _up_budget = (int(upsample_tile_tokens)
                          if int(upsample_tile_tokens) >= UPSAMPLE_MIN_TILE_TOKENS
                          else 0 if int(upsample_tile_tokens) == 0 else _tu.TOKEN_BUDGET)
            if _up_budget not in (0, _tu.TOKEN_BUDGET):
                print(f"[{TAG}] upsample: tile budget {_up_budget} tokens (recipe "
                      f"{_tu.TOKEN_BUDGET}): more, smaller tiles", flush=True)
            _up_model = None
            _up_guide = None
            try:
                # Stage 1: Upscale 2nd Pass (independent from Stage 2 Upsample)
                if boost_pass_on:
                    _ram_room(int(master_imgs.shape[0]) * int(_bh) * int(_bw) * 3 * 2 * 2,
                              "upscale 2nd pass", evict_active=True)
                    _log_upsample_resources(int(master_imgs.shape[0]), _bw, _bh,
                                            regen2k=False)
                    _boost_base = model
                    if upsample_dit is not None:
                        _boost_base = _result(_core_call(
                            MiniMaxH3SigmaShift, "the sigma shift (upsample_dit)",
                            model=upsample_dit, shift_video=float(shift_video),
                            shift_audio=float(shift_audio)))[0]
                        print(f"[{TAG}] upscale 2nd pass: building 2nd-pass LoRA stack on "
                              "wired upsample_dit", flush=True)
                    elif refine_model is not None:
                        _boost_base = _result(_core_call(
                            MiniMaxH3SigmaShift, "the sigma shift (boost refine_model)",
                            model=_raw_refine_model if _raw_refine_model is not None else refine_model,
                            shift_video=float(shift_video),
                            shift_audio=float(shift_audio)))[0]
                        print(f"[{TAG}] upscale 2nd pass: building 2nd-pass LoRA stack on "
                              "wired refine_model", flush=True)
                    else:
                        # Under a swap: the wire without the Viggle Remake LoRA.
                        _boost_base = _post_pass_model()
                        print(f"[{TAG}] upscale 2nd pass: building 2nd-pass LoRA stack on "
                              "the MODEL wire", flush=True)
                    boost_model = _boost_model(_boost_base, boost_loras)
                    _push_preview(unique_id, "upsampling", hop=n, total=n, frac=1.0)
                    _boost_settings = {
                        "steps": int(boost_steps),
                        "chunking": bool(boost_chunking),
                        "tiling": bool(boost_chunking),
                        "sharpness": _tu.clamp_sharpness(upsample_sharpness),
                    }
                    _boost_den = _boost_auto_denoise(int(boost_steps))
                    _boost_out_hops = [] if real_upsample_on else None
                    _b_imgs, _b_note = _tu.upsample_chain(
                        boost_model, sampler, vae, upsample_hops,
                        float(boost_mp),
                        master=(master_imgs if (tone_on or anchor_on) else None),
                        upscaler=str(upsample_model),
                        denoise=_boost_den,
                        alloc=_alloc_master, guide=None,
                        budget=_up_budget, settings=_boost_settings,
                        out_hops=_boost_out_hops)
                    master_imgs = _b_imgs
                    del _b_imgs
                    deferred_decodes = []   # the 2nd pass landed: stand-ins are gone
                    upsample_note = f"2nd pass {_b_note}"
                    print(f"[{TAG}] {upsample_note}", flush=True)
                    if real_upsample_on and _boost_out_hops:
                        upsample_hops = _boost_out_hops
                        _tu._free_all_gpu()

                # Stage 2: Upsample (Regen2K or classic recipe, independent from Stage 1)
                if real_upsample_on:
                    _ram_room(int(master_imgs.shape[0]) * int(_uh) * int(_uw) * 3 * 2 * 2,
                              "the upsample", evict_active=True)
                    _log_upsample_resources(int(master_imgs.shape[0]), _uw, _uh,
                                            regen2k=regen2k_on)
                    _up_model = model if upsample_dit is not None else _post_pass_model()
                    if upsample_dit is not None and not regen2k_on:
                        _up_model = _result(_core_call(
                            MiniMaxH3SigmaShift, "the sigma shift (upsample_dit)",
                            model=upsample_dit, shift_video=float(shift_video),
                            shift_audio=float(shift_audio)))[0]
                        print(f"[{TAG}] upsample: re-drawing on the wired upsample_dit, "
                              "not the MODEL wire", flush=True)
                    if regen2k_on:
                        _up_model = (regen2k_model if regen2k_model is not None
                                     else upsample_dit if upsample_dit is not None
                                     else _raw_refine_model if _raw_refine_model is not None
                                     else _raw_model)
                    if not regen2k_on and str(upsample_lora) != "None" and float(upsample_lora_strength) != 0.0:
                        import nodes as nodes_mod  # noqa: PLC0415
                        _up_model = nodes_mod.LoraLoaderModelOnly().load_lora_model_only(
                            _up_model, str(upsample_lora), float(upsample_lora_strength))[0]
                        print(f"[{TAG}] upsample: re-draw LoRA {upsample_lora} "
                              f"{float(upsample_lora_strength):g}", flush=True)
                    _push_preview(unique_id, "upsampling", hop=n, total=n, frac=1.0)
                    _up_guide = None
                    if regen2k_on and _ic_selected(upsample_redraw) and float(upsample_denoise) > 0.0:
                        _up_model = upsample_dit if upsample_dit is not None else _raw_model
                        _up_imgs, _u_note = _run_ic_upsample(
                            _up_model, clip, vae, upsample_hops, float(upsample_megapixels),
                            master=(master_imgs if (tone_on or anchor_on) else None),
                            upscaler=str(upsample_model), alloc=_alloc_master,
                            budget=_up_budget, settings=upsample_settings,
                            ic_lora=str(upsample_redraw), seed=int(regen2k_seed))
                        if (_face_pass_mode(upsample_settings) == "on" and _fp.FACE_PASS
                                and master_imgs is not None):
                            # Regen2K close-ups of the small faces on a clean DiT: no hop
                            # LoRA, the Regen2K LoRA at its own strength (upsample_denoise
                            # is the IC strength here).
                            _u_note += _chain_face_pass(
                                _up_imgs, master_imgs,
                                regen2k_model if regen2k_model is not None else _up_model,
                                vae, audio_vae,
                                ({"waveform": _batch_wav(master_wav), "sample_rate": int(sr)}
                                 if master_wav is not None and sr else None),
                                str(upsample_model), _up_budget,
                                _regen2k_settings(upsample_settings, regen2k_seed),
                                REGEN2K_DEFAULT_LORA, UPSAMPLE_DENOISE,
                                regen2k_model is None, small_only=True)
                    elif regen2k_on:
                        _up_imgs, _u_note = _run_regen2k_upsample(
                            _up_model, sampler, vae, upsample_hops,
                            float(upsample_megapixels),
                            master=(master_imgs if (tone_on or anchor_on) else None),
                            upscaler=str(upsample_model),
                            alloc=_alloc_master, budget=_up_budget,
                            settings=upsample_settings,
                            regen2k_lora=str(upsample_redraw),
                            lora_strength=float(upsample_denoise),
                            regen2k_seed=int(regen2k_seed),
                            strip_existing_loras=(regen2k_model is None),
                            regen2k_cond=str(regen2k_cond),
                            face_src=master_imgs, audio_vae=audio_vae,
                            face_audio=({"waveform": _batch_wav(master_wav), "sample_rate": int(sr)}
                                        if master_wav is not None and sr else None))
                    else:
                        if (upsample_guide_factor and float(upsample_denoise) > 0.0
                                and float(upsample_lora_strength) != 0.0):
                            _ug.install()
                            _cap_cond = _cond_cpu(_result(_core_call(
                                MiniMaxH3ReferenceToVideo, "the h3upscale caption",
                                clip=clip, vae=ref_vae, audio_vae=ref_audio_vae,
                                prompt=_ug.CAPTION, width=int(width),
                                height=int(height), length=5,
                                ref_image_size=ref_image_size))[0], keep_refs=True)
                            _offload_text_encoder(clip, _up_model)
                            _up_guide = _tu.Guide(
                                factor=int(upsample_guide_factor), cond=_cap_cond,
                                decode=None, encode=vae.encode, pixels=_ug.guide_pixels)
                            del _cap_cond
                        _up_imgs, _u_note = _tu.upsample_chain(
                            _up_model, sampler, vae, upsample_hops,
                            float(upsample_megapixels),
                            master=(master_imgs if (tone_on or anchor_on) else None),
                            upscaler=str(upsample_model),
                            denoise=float(upsample_denoise),
                            alloc=_alloc_master, guide=_up_guide,
                            budget=_up_budget, settings=upsample_settings)
                    master_imgs = _up_imgs
                    del _up_imgs
                    upsample_note = f"{upsample_note} -> {_u_note}" if upsample_note else _u_note
                    print(f"[{TAG}] {_u_note}", flush=True)
            except mm.InterruptProcessingException:
                raise
            except Exception as _ue:  # noqa: BLE001
                upsample_note = f"upsample skipped, canvas film delivered: {_ue}"
                print(f"[{TAG}] WARNING: {upsample_note}", flush=True)
            finally:
                _tu._free(_up_model)
                _up_model = None
                _up_guide = None
                upsample_hops = []
                boost_model = None
                split_model = None
                import gc as _gc  # noqa: PLC0415
                _gc.collect()
                mm.soft_empty_cache()
        # defer_last_decode: the 2nd pass did not replace the film (it failed, or
        # never ran), so the hop decoded as sound only gets its frames now. Never
        # deliver the black stand-in.
        if deferred_decodes and master_imgs is not None:
            for _dd in deferred_decodes:
                if "end" not in _dd:
                    continue
                _ri, _ = _decode_av(vae, audio_vae, dict(_dd["latent"]), skip_audio=True)
                _e, _nn = int(_dd["end"]), int(_dd["n"])
                master_imgs[_e - _nn:_e] = _ri[-_nn:].to(master_imgs.dtype).cpu()
                del _ri
            print(f"[{TAG}] upscale 2nd pass did not replace the film: decoded the "
                  f"{len(deferred_decodes)} hop(s) whose frames were skipped", flush=True)
            deferred_decodes = []
        # lengths[0], not `length`: when every shot overrides duration to the
        # same value the set is still size 1, but `length` is the chain default.
        span = str(lengths[0]) if len(set(lengths)) == 1 else "/".join(str(v) for v in lengths)
        info = (
            f"{n} hops x {span}f overlap {overlap_n} -> "
            f"{int(master_imgs.shape[0])} frames ({master_imgs.shape[0] / FPS:.1f}s) "
            f"{int(master_imgs.shape[2])}x{int(master_imgs.shape[1])}"
        )
        # Machine-readable, on its own line, first thing after the header. The
        # seam report reads this instead of asking the user to retype `hops`
        # and `overlap` and then solving for them -- which is both a chore and,
        # since restart hops stopped being trimmed, wrong.
        seam_health_obj = None
        if not dry and seam_marks and master_imgs is not None:
            seam_health_obj = _tone.seam_health_report(master_imgs, seam_marks)
        motion_overload_obj = None
        if not dry and hop_motion_scores:
            _wh, _wm = max(hop_motion_scores, key=lambda x: x[1]["score"])
            motion_overload_obj = {"hop": int(_wh), **_wm}
        if seam_marks:
            info += chr(10) + "seams: " + ", ".join(str(f) for f in seam_marks)
        if derope_note:
            info += chr(10) + "de-rope: " + derope_note
        if seam_health_obj is not None:
            info += chr(10) + "seam health: " + seam_health_obj["note"]
        tone_drift_obj = None
        if (not dry and master_imgs is not None and seam_marks
                and len(seam_marks) + 1 == len(drift_scene_first)):
            try:
                tone_drift_obj = _tone.drift_report(
                    master_imgs, [0] + [int(s) for s in seam_marks], drift_scene_first)
            except Exception as _de:   # a meter must never cost the user the render
                print(f"[{TAG}] drift meter skipped ({type(_de).__name__}: {_de})", flush=True)
        if tone_drift_obj is not None:
            info += (chr(10) + "drift: " + tone_drift_obj["note"]
                     + chr(10) + "drift per hop: " + tone_drift_obj["table"])
        if motion_overload_obj is not None:
            info += chr(10) + f"motion overload: hop {motion_overload_obj['hop']} {motion_overload_obj['note']}"
        if unpaired_joins:
            info += chr(10) + "unpaired joins: " + ", ".join(
                f"{h - 1}|{h}" for h in unpaired_joins)
        if upsample_note:
            info += chr(10) + upsample_note
        for _sec, _seed, _cuts in ht_previs_warn:
            info += (chr(10) + f"hand-tie previs {_sec} (seed {_seed}) cuts at "
                     + ", ".join(f"f{c}" for c in _cuts) + "; check the film there")
        print(f"[{TAG}] {info}", flush=True)
        _ref_hits = ((ref_vae.hits if ref_vae is not None else 0)
                     + (ref_audio_vae.hits if ref_audio_vae is not None else 0))
        _ref_misses = ((ref_vae.misses if ref_vae is not None else 0)
                       + (ref_audio_vae.misses if ref_audio_vae is not None else 0))
        print(f"[{TAG}] ref encode cache: {_ref_hits} hits / {_ref_misses} misses",
              flush=True)
        # The assembled prompts being inspectable is the whole point of the
        # directive layer -- wire `info` to a Preview Text node to read exactly
        # what each hop sent to the text encoder.
        _sep = '\n\n'
        if extend_on:
            info = (f"extend: {os.path.basename(str(extend_video_file))} -> hop 0, "
                    f"clip prepended to the chain") + _sep + info
        info = info + _sep + _sep.join('===== hop %d prompt =====\n%s' % (k, t) for k, t in assembled)
        if ht_previs_info:
            info = info + _sep + _sep.join(
                '===== hand-tie previs %d (%d frames, windows at %s) =====\n%s' % row
                for row in ht_previs_info)
        # `info` is the third return (Preview Text). Never send it as the
        # preview status — that strip is ~22 px and will render the dump.
        _v_secs = float(master_imgs.shape[0]) / FPS
        _a_secs = float(master_wav.shape[-1]) / float(sr) if sr else 0.0
        # A10: the hand-tie previs warnings, so the node can show them. They
        # were console-only, and the user's point is that nobody would know a
        # section was cut. The cut frames are PREVIS-LOCAL (they index the
        # section's own frames, not the film), so each entry carries the first
        # hop of its section and that hop's window offsets -- enough for the
        # timeline to place every cut at the right place in the film without
        # re-deriving the section geometry here. `ht_pos[i][0]` is the section
        # of hop i, so the section's first hop is the lowest i that maps to it.
        _warn_payload = []
        if ht_previs_warn:
            _first_hop = {}
            for _hi, (_hsec, _hk) in ht_pos.items():
                if _hsec not in _first_hop or _hi < _first_hop[_hsec]:
                    _first_hop[_hsec] = _hi
            for (_sec, _seed, _cuts) in ht_previs_warn:
                _warn_payload.append({
                    "section": int(_sec), "seed": int(_seed),
                    "cuts": [int(c) for c in _cuts],
                    "first_hop": int(_first_hop.get(_sec - 1, 0)),
                    "label": (f"hand-tie previs {_sec} (seed {_seed}) cuts at "
                              + ", ".join(f"f{c}" for c in _cuts)
                              + "; check the film there"),
                })
        _push_preview(
            unique_id,
            f"done · {int(master_imgs.shape[0])}f · {_v_secs:.1f}s",
            frame=master_imgs[-1], hop=n, total=n, frac=1.0,
            meta={"video_s": round(_v_secs, 3), "audio_s": round(_a_secs, 3),
                  "drift_ms": round((_a_secs - _v_secs) * 1000.0, 1),
                  "hops": int(n), "frames": int(master_imgs.shape[0]),
                  "ht_previs_warn": _warn_payload,
                  **({"seam_health": seam_health_obj["note"]} if seam_health_obj else {}),
                  **({"tone_drift": tone_drift_obj["note"]} if tone_drift_obj else {}),
                  **({"motion_overload": f"hop {motion_overload_obj['hop']} {motion_overload_obj['note']}"}
                     if motion_overload_obj else {}),
                  "done": True})

        if locked is not None and master_wav is not None:
            _n = _alock.passthrough_n_samples(
                int(master_imgs.shape[0]), locked["sr"], FPS)
            _out = _alock.fit_samples(locked["wav"], _n)
            master_wav = _out.unsqueeze(0)
            sr = locked["sr"]
            _dur = _n / float(sr) if sr else 0.0
            print(f"[{TAG}] final audio: passthrough of master_audio_file "
                  f"[0.00s-{_dur:.2f}s]", flush=True)

        # The soundtrack goes on LAST, after every hop is joined and the seams
        # are crossfaded. That placement is the whole safety argument: it runs
        # once, downstream of every latent, every pin and every cache key, so it
        # cannot move a generated frame or sample -- it only decides what is
        # laid over them. It also means a cached chain can be re-mixed at a
        # different level for the price of the mix alone.
        # The music comes from `soundtrack_file` (the MEDIA picker). A wired
        # AUDIO socket used to sit beside it; removed 2026-10-07 as a duplicate.
        _bed = None
        if soundtrack_file:
            _bed = _media.load_audio(soundtrack_file,
                                     start=float(music_start_s),
                                     end=float(music_end_s))
        if _bed is not None and master_wav is not None:
            try:
                master_wav, _mnote = _music.apply(
                    master_wav, sr,
                    _bed.get("waveform"), _bed.get("sample_rate", sr),
                    gain_db=float(music_gain_db), duck=float(music_duck),
                    fit_mode=str(music_fit), fade_s=float(music_fade_s))
                if _mnote:
                    print(f"[{TAG}] {_mnote}", flush=True)
                    info = info + "\n" + _mnote
            except Exception as _me:  # noqa: BLE001
                # A bad music file must not destroy a render that has already
                # cost minutes of GPU. Report it and hand back the audio the
                # chain actually generated.
                print(f"[{TAG}] soundtrack skipped ({_me!r})", flush=True)
                info = info + f"\nsoundtrack skipped: {_me}"

        master_audio = {"waveform": master_wav, "sample_rate": sr}
        sheet = _sheet.placeholder()
        if want_sheet:
            sheet = _sheet.build(
                sheet_rows,
                title=(f"Hand Tie Clips - {n} hop(s), "
                       f"{int(master_imgs.shape[0])} frames ({_v_secs:.1f}s) "
                       f"@ {int(master_imgs.shape[2])}x{int(master_imgs.shape[1])}"
                       + (" - DRAFT" if draft else "")))
            print(f"[{TAG}] contact sheet: {int(sheet.shape[2])}x"
                  f"{int(sheet.shape[1])}", flush=True)
        return (master_imgs, master_audio, info, sheet)


class HandTieClips(io.ComfyNode, _HandTieClipsImpl):
    """V3 schema for HandTieClips; the implementation lives in _HandTieClipsImpl.

    Also inherits _HandTieClipsImpl so existing callers of the V1 API (HandTieClips().run(...),
    HandTieClips.<helper>) keep working; core sees only the V3 hooks below."""

    @classmethod
    def define_schema(cls):
        return io.Schema(
            node_id='HandTieClips',
            display_name='H3 Ref2VA Chain',
            category="Hand Tie Clips",
            description="MiniMax H3 Ref2VA chain. Hop 1 is a full generate; every later hop is a "
                "continuation pinned to the previous hop's sampler latent via "
                "Motion-Context, falling back to an AddGuide pixel pin when that is "
                "unavailable. Author with shot_plan + ref_plan; hop_script=next treats "
                "later blocks as what-happens-next; pin_to_qwen shows the incoming frame "
                "to the text encoder.",
            inputs=[
                io.Model.Input(
                    'model',
                    tooltip="The MiniMax H3 model, with any LoRAs already applied.",
                ),
                io.Clip.Input('clip', tooltip="The H3 text encoder."),
                io.Vae.Input('vae', tooltip="The H3 video VAE."),
                io.Vae.Input('audio_vae', tooltip="The H3 audio VAE."),
                io.String.Input(
                    'prompt',
                    multiline=True,
                    dynamic_prompts=False,
                    default="Live-action, natural indoor light. The person looks exactly "
                        "as in the reference photographs.\n\n"
                        "They sit at a table, look up, and speak one short line. "
                        "Then they settle, watching the room.",
                    tooltip="The prompt when no shot plan is set. Separate hops with --- on its own "
                                "line.",
                ),
                io.Combo.Input(
                    'chains',
                    options=["1", "2", "3", "4", "5", "6", "7", "8"],
                    default="3",
                    tooltip="How many hops to render when no shot plan is set. With a plan, the shot "
                                "count decides.",
                ),
                io.Combo.Input(
                    'resolution',
                    options=list(RESOLUTIONS),
                    default=DEFAULT_RESOLUTION,
                    tooltip="Output size, as an area. 0.98 MP is H3's native size; the 1.1-2.0 MP "
                                "rungs above it are past what the model was trained for.",
                ),
                io.Combo.Input(
                    'aspect',
                    options=list(ASPECTS),
                    default=DEFAULT_ASPECT,
                    tooltip="Frame shape. Sets width and height together with resolution.",
                ),
                io.Combo.Input(
                    'duration',
                    options=list(DURATION_FRAMES),
                    default="10 s",
                    tooltip="Length of each hop. A shot can set its own. Judge joins at 8 s or longer; "
                                "5 s is too short to show them.",
                ),
                io.Combo.Input(
                    'overlap',
                    options=["0.9 s", "0.2 s", "1.6 s"],
                    default="0.9 s",
                    tooltip="How much of the previous hop each hop continues from. 0.9 s (22f) is the "
                                "standard overlap; 1.6 s (39f) gives wider motion memory and lands cleanly "
                                "on the 40 Hz / 24 fps 3-frame audio grid.",
                ),
                io.Int.Input(
                    'seed',
                    default=0,
                    min=0,
                    max=0xffffffffffffffff,
                    control_after_generate=True,
                    tooltip="Noise seed. With seed_per_shot on, hop N uses seed + N - 1. A "
                                "shot can set its own seed on the SCRIPT tab.",
                ),
                io.Boolean.Input(
                    'seed_per_shot',
                    default=True,
                    label_on="vary per hop",
                    label_off="same seed every hop",
                    tooltip="on: each hop draws its own noise (seed + hop number - 1). off: "
                                "every hop uses seed. A sand_tie take draws from its first hop's "
                                "seed plus any seed a shot sets.",
                ),
                io.Int.Input(
                    'steps',
                    default=20,
                    min=1,
                    max=50,
                    tooltip="Sampling steps per hop. A shot can set its own. 8 with turbo, 20 without; more "
                     "steps mostly improve generated speech.",
                ),
                io.Combo.Input(
                    'sampler_name',
                    options=comfy.samplers.KSampler.SAMPLERS,
                    default="res_multistep",
                    tooltip="Sampler used for every hop.",
                ),
                io.Combo.Input(
                    'scheduler',
                    options=comfy.samplers.KSampler.SCHEDULERS,
                    default="beta",
                    tooltip="Scheduler used for every hop.",
                ),
                io.Float.Input(
                    'shift_video',
                    default=12.0,
                    min=0.01,
                    max=100.0,
                    step=0.01,
                    tooltip="Schedule shift for the picture (12 is usual). Higher spends more "
                                "of the steps on large shapes and motion, lower on fine detail.",
                ),
                io.Float.Input(
                    'shift_audio',
                    default=3.0,
                    min=0.01,
                    max=100.0,
                    step=0.01,
                    tooltip="Schedule shift for the sound (3 is usual). Same idea as "
                                "shift_video.",
                ),
                io.Combo.Input(
                    'ref_image_size',
                    options=["match", "max"],
                    tooltip="How large reference pictures go in. match is faster; max keeps more face "
                                "detail but is slower.",
                ),
                # The nine ref_image_N sockets, plus reference_video, voice
                # and start_image, used to live at the TOP of this block --
                # twelve of a sixteen-socket column that occupied a third of
                # the node before the editor started. They are files now, and
                # their replacements are appended at the BOTTOM of `optional`
                # instead. See the note beside them: widget ORDER is part of
                # the saved-workflow format.
                io.Combo.Input(
                    'hop_script',
                    options=["verbatim", "next"],
                    optional=True,
                    default="verbatim",
                    tooltip="Only without a shot plan. next: later hops get only the new part of the "
                                "prompt. verbatim: every hop gets its text as written.",
                ),
                io.Combo.Input(
                    'pin_to_qwen',
                    options=["off", "last frame", "pin clip", "both"],
                    optional=True,
                    default="last frame",
                    tooltip="Shows the text encoder where the previous hop ended. last frame (default) "
                                "adds its last frame as a picture; pin clip adds the overlap as a short "
                                "video.",
                ),
                io.String.Input(
                    'shot_plan',
                    optional=True,
                    multiline=True,
                    default="",
                    tooltip="The shot list, written by the SCRIPT tab. One shot per hop.",
                ),
                io.String.Input(
                    'ref_plan',
                    optional=True,
                    multiline=True,
                    default="",
                    tooltip="The reference list, written by the REFS tab. Beats cite each reference by "
                                "@tag.",
                ),
                io.Combo.Input(
                    'cache_hops',
                    options=["off", "on"],
                    optional=True,
                    default="off",
                    tooltip="Keep each rendered hop on disk. Unchanged hops load instead of "
                                "re-rendering. Needed for retakes, render_from and the TIMELINE film.",
                ),
                io.Float.Input(
                    'cache_budget_gb',
                    optional=True,
                    default=20.0,
                    min=1.0,
                    max=500.0,
                    step=1.0,
                    tooltip="Disk space for cached hops. The oldest are removed above this.",
                ),
                io.Int.Input(
                    'audio_pin_frames',
                    optional=True,
                    default=24,
                    min=0,
                    max=240,
                    step=24,
                    tooltip="How much of the previous hop's sound each hop continues from, in frames "
                                "(24 = 1 s). Raise it for dialogue that runs across joins. 0 matches the "
                                "overlap.",
                ),
                io.Combo.Input(
                    'pin_renorm',
                    options=["off", "band"],
                    optional=True,
                    default="off",
                    tooltip="Counters the fine detail that builds up at each join. band applies it; off "
                                "leaves the join as generated.",
                ),
                io.Float.Input(
                    'pin_noise',
                    optional=True,
                    default=0.0,
                    min=0.0,
                    max=0.10,
                    step=0.005,
                    tooltip="Adds a little noise to the join, another way to stop detail building up. "
                                "Try 0.05; 0 is off.",
                ),
                io.Combo.Input(
                    'tone_compensate',
                    options=_tone.CHAIN_MODES,
                    optional=True,
                    default="off",
                    tooltip="Evens out colour/brightness drift between hops. anchor locks whole chain "
                                "tone; chroma holds Lab color balance/saturation while keeping face brightness "
                                "untouched; anchor and chroma also fade out the colour step at each continuation "
                                "join; frame_shift / gain_bias / lut smooth each join; off leaves hops as rendered."
                                + (" anchor+carry (experimental, motion_context): anchor, and each continuation also "
                                   "starts from frames pulled back to its scene's first hop, so drift stops feeding the "
                                   "next hop; a restart or tone=rebase starts a new scene."
                                   if _tone.CARRY_LISTED else ""),
                ),
                # ---------------------------------------------------------
                # APPEND-ONLY ZONE. `widgets_values` in a saved workflow is a
                # POSITIONAL array -- ComfyUI restores value[i] into widget[i]
                # and never checks the name. A widget inserted anywhere but the
                # end renumbers everything after it, and every previously saved
                # workflow silently loads its values into the wrong widgets.
                #
                # These three were first added at the top of `optional`, which
                # shifted hop_script..tone_compensate by +3. `ref_plan` then
                # received audio_pin_frames' integer and the editor threw
                # `(text || "").trim is not a function` on load -- the only
                # visible symptom of a much wider silent corruption.
                #
                # Add new widgets HERE, at the bottom. Old workflows are then
                # short rather than misaligned, and the new widget takes its
                # default.
                # ---------------------------------------------------------
                io.String.Input(
                    'start_image_file',
                    optional=True,
                    default="",
                    tooltip="A picture for hop 1 to start on. Set it on the MEDIA tab.",
                ),
                io.String.Input(
                    'reference_video_file',
                    optional=True,
                    default="",
                    tooltip="A clip to borrow motion or look from. Set it on the MEDIA tab.",
                ),
                io.String.Input(
                    'voice_file',
                    optional=True,
                    default="",
                    tooltip="A voice sample, cited as <Audio 1>. Set it on the MEDIA tab.",
                ),
                # Appended here on 2026-08-29, per the note above: LAST, so
                # every saved workflow keeps its widget alignment and simply
                # takes the default.
                io.String.Input(
                    'establish',
                    optional=True,
                    default=_d.ESTABLISH,
                    tooltip="A line added at the start of hop 1. The default says live action; change "
                                "it for another style, or clear it.",
                ),
                # Appended 2026-08-30, still obeying the append-only rule above.
                io.Int.Input(
                    'render_through',
                    optional=True,
                    default=0,
                    min=0,
                    max=64,
                    tooltip="Stop after this hop. 0 renders every hop.",
                ),
                io.Combo.Input(
                    'quality',
                    options=["final", "draft"],
                    optional=True,
                    default="final",
                    tooltip="draft renders small and fast to check the story and the joins. final is "
                                "the real render.",
                ),
                io.Combo.Input(
                    'dry_run',
                    options=["off", "on", "previs"],
                    optional=True,
                    default="off",
                    tooltip="on: build every hop's prompt without rendering; read them on the "
                                "info output. previs (hand_tie only): render just the previews to "
                                "check them; the full run reuses them.",
                ),
                io.Combo.Input(
                    'contact_sheet',
                    options=["off", "on"],
                    optional=True,
                    default="off",
                    tooltip="Also output an image with each hop's first and last frame and its beat.",
                ),
                io.Float.Input(
                    'tone_anchor',
                    optional=True,
                    default=_tone.ANCHOR_STRENGTH,
                    min=0.0,
                    max=1.0,
                    step=0.05,
                    tooltip="How strongly anchor pulls each hop back to the reference look. 0.35 is "
                                "gentle; raise it if a long chain fades.",
                ),
                # APPENDED, never inserted -- the same rule the ref sockets at
                # the top of this block were deleted for. `widgets_values` is a
                # positional list, so a widget added anywhere but the end shifts
                # every widget after it, and a workflow saved before the change
                # reads its own settings out of the wrong slots. Silently: the
                # numbers all still parse, they are just the wrong numbers.
                io.Float.Input(
                    'music_gain_db',
                    optional=True,
                    default=-14.0,
                    min=-60.0,
                    max=6.0,
                    step=0.5,
                    tooltip="Music level. -14 sits under speech; -6 is music-led.",
                ),
                io.Float.Input(
                    'music_duck',
                    optional=True,
                    default=0.6,
                    min=0.0,
                    max=1.0,
                    step=0.05,
                    tooltip="Lowers the music while someone speaks. 0 is off; 0.6 keeps speech clear.",
                ),
                io.Combo.Input(
                    'music_fit',
                    options=["loop", "once"],
                    optional=True,
                    default="loop",
                    tooltip="loop repeats the track to fill the chain; once plays it through and then "
                                "stops.",
                ),
                io.Float.Input(
                    'music_fade_s',
                    optional=True,
                    default=1.0,
                    min=0.0,
                    max=10.0,
                    step=0.25,
                    tooltip="Fade in and out at the start and end of the music, in seconds.",
                ),
                # The picker's half of the soundtrack, and the one most people
                # use. Same shape as voice_file: a basename under h3_refs, set
                # in the panel. LAST, per the note at the top of this block.
                io.String.Input(
                    'soundtrack_file',
                    optional=True,
                    default="",
                    tooltip="A music file for the soundtrack. Set it on the MEDIA tab.",
                ),
                # Trim windows, appended 2026-09-01 -- LAST, per the note at
                # the top of this block. Six floats rather than one JSON blob
                # because these three slots are fixed and named, the same
                # reason `voice_file` is its own widget. The rail's references
                # are a LIST, which is why their per-item settings live in
                # `ref_plan` instead.
                #
                # An end of 0.0 is the sentinel for "to the end of the file",
                # so the default pair (0, 0) is untrimmed and costs nothing.
                # media.clip_window is the single definition of what they mean.
                io.Float.Input(
                    'voice_start_s',
                    optional=True,
                    default=0.0,
                    min=0.0,
                    max=3600.0,
                    step=0.1,
                    tooltip="Where the voice sample starts, in seconds. Leave both at 0 to use its "
                                "first 8 s.",
                ),
                io.Float.Input(
                    'voice_end_s',
                    optional=True,
                    default=0.0,
                    min=0.0,
                    max=3600.0,
                    step=0.1,
                    tooltip="Where the voice sample ends, in seconds. 0 is the end of the file.",
                ),
                io.Float.Input(
                    'reference_video_start_s',
                    optional=True,
                    default=0.0,
                    min=0.0,
                    max=3600.0,
                    step=0.1,
                    tooltip="Where the reference clip starts, in seconds.",
                ),
                io.Float.Input(
                    'reference_video_end_s',
                    optional=True,
                    default=0.0,
                    min=0.0,
                    max=3600.0,
                    step=0.1,
                    tooltip="Where the reference clip ends, in seconds. 0 is the end.",
                ),
                io.Float.Input(
                    'music_start_s',
                    optional=True,
                    default=0.0,
                    min=0.0,
                    max=3600.0,
                    step=0.1,
                    tooltip="Where the music starts in the file, in seconds.",
                ),
                io.Float.Input(
                    'music_end_s',
                    optional=True,
                    default=0.0,
                    min=0.0,
                    max=3600.0,
                    step=0.1,
                    tooltip="Where the music ends in the file, in seconds. 0 is the end.",
                ),
                # Appended 2026-09-03 -- LAST, per the note at the top of this
                # block. `render_through` has been here since 0.4 and stops the
                # chain; this is the other end of the same range.
                io.Int.Input(
                    'render_from',
                    optional=True,
                    default=0,
                    min=0,
                    max=64,
                    tooltip="Start rendering at this hop; earlier hops load from the cache. 0 starts at "
                                "hop 1. Needs cache_hops on.",
                ),
                io.String.Input(
                    'reference_video_desc',
                    optional=True,
                    default="",
                    tooltip="What the reference clip is for, in a few words, e.g. \"a slow dolly along "
                                "the counter\". Without it the model may copy the clip outright.",
                ),
                # Appended 2026-09-03 -- LAST, per the note at the top of this
                # block.
                io.Combo.Input(
                    'reference_video_size',
                    options=list(_media.VIDEO_SIZES),
                    optional=True,
                    default=_media.DEFAULT_VIDEO_SIZE,
                    tooltip="How large the reference clip is decoded. Lower saves memory and makes the "
                                "clip influence the result less, which helps when it fights your faces.",
                ),
                # APPENDED, never inserted. `widgets_values` is a bare ordered
                # array matched to this schema by index, so a widget added
                # anywhere but the end silently reassigns every later value in
                # every saved workflow. Adding options to an existing combo is
                # safe; adding a widget is not.
                io.Combo.Input(
                    'pin_mech',
                    options=["auto", "motion_context", "addguide", "hand_tie", "hand_tie_mc", "windowed", "sand_tie"],
                    optional=True,
                    default="auto",
                    tooltip="How hops are joined. auto (recommended): Motion-Context when "
                                "installed, else AddGuide. motion_context / addguide: force one; "
                                "it stops with an error rather than fall back. sand_tie: each take "
                                "(up to an anchor: restart) renders as one continuous video with "
                                "no joins; needs a recent ComfyUI and overlap 0.9 s. windowed is "
                                "the old name of sand_tie. hand_tie / hand_tie_mc are retired: "
                                "saved graphs that name them render as auto.",
                ),
                # APPENDED, never inserted -- see the note above `pin_mech`.
                io.Combo.Input(
                    'tone_anchor_ref',
                    options=["hop1", "still"],
                    optional=True,
                    default="hop1",
                    tooltip="What anchor holds the chain to. hop1 is the first hop's look; still is the "
                                "start image, which needs start_image_file.",
                ),
                # APPENDED after pin_mech and tone_anchor_ref. Those two already
                # shipped on this trunk; the 3x3 extra slots go last so existing
                # v2 workflows keep their last two values as pin_mech /
                # tone_anchor_ref. H3 natively takes 9 reference images, 3
                # reference videos and 3 standalone reference audios; the pack
                # matched the 9 and passed exactly one of each of the others.
                io.String.Input(
                    'reference_video_2_file',
                    optional=True,
                    default="",
                    tooltip="A second reference clip. Set it on the MEDIA tab.",
                ),
                io.Float.Input(
                    'reference_video_2_start_s',
                    optional=True,
                    default=0.0,
                    min=0.0,
                    max=3600.0,
                    step=0.1,
                    tooltip="Where reference clip 2 starts, in seconds.",
                ),
                io.Float.Input(
                    'reference_video_2_end_s',
                    optional=True,
                    default=0.0,
                    min=0.0,
                    max=3600.0,
                    step=0.1,
                    tooltip="Where reference clip 2 ends, in seconds. 0 is the end.",
                ),
                io.String.Input(
                    'reference_video_3_file',
                    optional=True,
                    default="",
                    tooltip="A third reference clip. Set it on the MEDIA tab.",
                ),
                io.Float.Input(
                    'reference_video_3_start_s',
                    optional=True,
                    default=0.0,
                    min=0.0,
                    max=3600.0,
                    step=0.1,
                    tooltip="Where reference clip 3 starts, in seconds.",
                ),
                io.Float.Input(
                    'reference_video_3_end_s',
                    optional=True,
                    default=0.0,
                    min=0.0,
                    max=3600.0,
                    step=0.1,
                    tooltip="Where reference clip 3 ends, in seconds. 0 is the end.",
                ),
                io.String.Input(
                    'voice_2_file',
                    optional=True,
                    default="",
                    tooltip="A second voice sample. Set it on the MEDIA tab.",
                ),
                io.Float.Input(
                    'voice_2_start_s',
                    optional=True,
                    default=0.0,
                    min=0.0,
                    max=3600.0,
                    step=0.1,
                    tooltip="Where voice 2 starts, in seconds. Leave both at 0 to use its first 8 s.",
                ),
                io.Float.Input(
                    'voice_2_end_s',
                    optional=True,
                    default=0.0,
                    min=0.0,
                    max=3600.0,
                    step=0.1,
                    tooltip="Where voice 2 ends, in seconds. 0 is the end.",
                ),
                io.String.Input(
                    'voice_3_file',
                    optional=True,
                    default="",
                    tooltip="A third voice sample. Set it on the MEDIA tab.",
                ),
                io.Float.Input(
                    'voice_3_start_s',
                    optional=True,
                    default=0.0,
                    min=0.0,
                    max=3600.0,
                    step=0.1,
                    tooltip="Where voice 3 starts, in seconds. Leave both at 0 to use its first 8 s.",
                ),
                io.Float.Input(
                    'voice_3_end_s',
                    optional=True,
                    default=0.0,
                    min=0.0,
                    max=3600.0,
                    step=0.1,
                    tooltip="Where voice 3 ends, in seconds. 0 is the end.",
                ),
                # APPENDED, never inserted. Empty string leaves every existing
                # path byte-identical: the lock is not called, the cache key
                # does not move, the delivered audio is still the generated
                # chain. The file is ElevenLabs (or any) TTS / a real take;
                # every hop lip-syncs to one continuous window of it.
                io.String.Input(
                    'master_audio_file',
                    optional=True,
                    default="",
                    tooltip="One recorded take for the whole chain; the picture lip-syncs to it and the "
                                "audio is used as-is. The beats still need the words. Empty is off.",
                ),
                io.Combo.Input(
                    'last_frame_guide',
                    options=["off", "before_restart", "still"],
                    optional=True,
                    default="off",
                    tooltip="Makes a hop end on the start image. before_restart does it only before a "
                                "restart, so the cut matches; still does it on every hop.",
                ),
                # APPENDED 2026-09-09, LAST for the same reason as everything
                # else down here: widgets_values is positional and a saved
                # workflow reads it by index.
                io.Combo.Input(
                    'voice_every_hop',
                    options=["off", "speaking", "on"],
                    optional=True,
                    default="off",
                    tooltip="Whether the voice samples ride after hop 1. speaking (recommended) keeps "
                                "them on hops with a spoken line; off is hop 1 only; on is every hop.",
                ),
                # APPENDED 2026-09-14 (the refine pass). Same rule again:
                # widgets_values is positional, so these go LAST and nothing
                # above them moves. Everything here ships inert -- hop_refine
                # defaults off and the hop key only carries these fields when
                # it is on, so a workflow saved before today keys byte-identical.
                io.Combo.Input(
                    'hop_refine',
                    options=["off", "full", "pin_only", "split"],
                    optional=True,
                    default="off",
                    tooltip="A light second pass per hop that restores texture. full: the "
                                "refined hop is shown and continued from. pin_only: used only for "
                                "the next hop's join. split: no extra pass; the hop's last "
                                "refine_steps are finished in finer steps (refine_model / "
                                "refine_sampler). Not with realism_boost.",
                ),
                io.Float.Input(
                    'refine_denoise',
                    optional=True,
                    default=0.50,
                    min=0.05,
                    max=1.0,
                    step=0.05,
                    tooltip="How much the second pass changes. 0.5 is the usual value.",
                ),
                io.Int.Input(
                    'refine_steps',
                    optional=True,
                    default=2,
                    min=0,
                    max=40,
                    tooltip="Steps in the second pass. 2 is the usual value; 0 uses the hop's steps.",
                ),
                io.Combo.Input(
                    'refine_sampler',
                    options=["same"] + comfy.samplers.KSampler.SAMPLERS,
                    optional=True,
                    default="same",
                    tooltip="Sampler for the second pass. same uses the hop's.",
                ),
                io.Combo.Input(
                    'refine_scheduler',
                    options=["same"] + comfy.samplers.KSampler.SCHEDULERS,
                    optional=True,
                    default="simple",
                    tooltip="Scheduler for the second pass. same uses the hop's.",
                ),
                io.Combo.Input(
                    'refine_cond',
                    options=["base", "hop"],
                    optional=True,
                    default="base",
                    tooltip="What the second pass follows. base is the prompt and references; hop also "
                                "includes the join.",
                ),
                io.Model.Input(
                    'refine_model',
                    optional=True,
                    tooltip="Optional different model for the second pass, e.g. an undistilled base "
                                "under a turbo chain.",
                ),
                io.Combo.Input(
                    'refine_audio',
                    options=["freeze", "refine"],
                    optional=True,
                    default="freeze",
                    tooltip="freeze (recommended) leaves the sound untouched by the second pass; refine "
                                "lets it change the audio too.",
                ),
                io.String.Input(
                    'refine_blend',
                    optional=True,
                    default=_rblend.AUTO,
                    multiline=False,
                    tooltip="Which frames use the second pass. auto keeps the start of each hop as "
                                "generated so joins stay clean. Empty uses the second pass everywhere.",
                ),
                io.Combo.Input(
                    'refine_blend_interp',
                    options=["linear", "smooth", "step"],
                    optional=True,
                    default="linear",
                    tooltip="How refine_blend changes between its points. linear is the usual choice.",
                ),
                io.Combo.Input(
                    'refine_head',
                    options=["refine", "freeze"],
                    optional=True,
                    default="refine",
                    tooltip="Another way to keep joins clean: freeze leaves each hop's opening out of "
                                "the second pass. refine includes it.",
                ),
                # APPENDED 2026-09-15 (the speed preset). Last slot again, for
                # the same positional reason: nothing above it moves.
                io.Combo.Input(
                    'speed_mode',
                    options=["regular", "turbo"],
                    optional=True,
                    default="regular",
                    tooltip="Set turbo when a turbo model or LoRA is on the wire; nothing detects it. "
                                "It adjusts the second pass to suit, but a turbo chain still drifts more "
                                "at the joins. regular otherwise.",
                ),
                # APPENDED 2026-09-19, LAST for the same reason as everything
                # else down here: widgets_values is positional and a saved
                # workflow reads it by index.
                io.Float.Input(
                    'master_audio_start_s',
                    optional=True,
                    default=0.0,
                    min=0.0,
                    max=3600.0,
                    step=0.01,
                    round=0.01,
                    tooltip="Where the chain starts inside master_audio_file, in seconds.",
                ),
                # APPENDED 2026-09-20, LAST, for the reason stated above:
                # inserting it beside the other refine_* widgets would have
                # renumbered refine_cond onward in every saved workflow.
                io.Combo.Input(
                    'refine_align',
                    options=["hop_tail", "denoise"],
                    optional=True,
                    default="denoise",
                    tooltip="Where the second pass starts. hop_tail re-runs the hop's own "
                                "last steps and suits turbo models; denoise starts from "
                                "refine_denoise on a schedule of its own.",
                ),
                # APPENDED 2026-09-23, LAST, same positional reason.
                io.Combo.Input(
                    'realism_boost',
                    options=["off", "on"],
                    optional=True,
                    default="off",
                    tooltip="Upscale 2nd Pass, for more realistic texture. The hops render "
                                "at the canvas size as usual, sound included; after the last hop "
                                "the film is sized up to 2nd pass megapixels and its texture is "
                                "re-drawn with the 2nd pass LoRAs below (recipe: "
                                "minimax_h3_lms_v1.0_r64 0.5 + h3-realism-people 1.0). Runs "
                                "before upsample when both are on.",
                ),
                io.Combo.Input(
                    'boost_lora_1',
                    options=_boost_lora_choices(),
                    optional=True,
                    default=_boost_lora_default(0, _boost_lora_choices()),
                    tooltip="First 2nd-pass LoRA. The recipe uses minimax_h3_lms_v1.0_r64 at 0.5. None "
                                "skips it.",
                ),
                io.Float.Input(
                    'boost_lora_1_strength',
                    optional=True,
                    default=BOOST_LORA_DEFAULTS[0][1],
                    min=-4.0,
                    max=4.0,
                    step=0.05,
                    tooltip="Strength of 2nd-pass LoRA 1. The recipe uses 0.5.",
                ),
                io.Combo.Input(
                    'boost_lora_2',
                    options=_boost_lora_choices(),
                    optional=True,
                    default=_boost_lora_default(1, _boost_lora_choices()),
                    tooltip="Second 2nd-pass LoRA. The recipe uses h3-realism-people-t2v-i2v-r2v at 1.0. "
                                "None skips it.",
                ),
                io.Float.Input(
                    'boost_lora_2_strength',
                    optional=True,
                    default=BOOST_LORA_DEFAULTS[1][1],
                    min=-4.0,
                    max=4.0,
                    step=0.05,
                    tooltip="Strength of 2nd-pass LoRA 2. The recipe uses 1.0.",
                ),
                # APPENDED 2026-09-28, LAST, same positional reason.
                io.Combo.Input(
                    'boost_lora_3',
                    options=_boost_lora_choices(),
                    optional=True,
                    default="None",
                    tooltip="Third 2nd-pass LoRA, applied on top of the first two. Not in the recipe. "
                                "None skips it.",
                ),
                io.Float.Input(
                    'boost_lora_3_strength',
                    optional=True,
                    default=BOOST_LORA_DEFAULTS[2][1],
                    min=-4.0,
                    max=4.0,
                    step=0.05,
                    tooltip="Strength of 2nd-pass LoRA 3.",
                ),
                # APPENDED 2026-09-29, LAST, same positional reason.
                io.Combo.Input(
                    'upsample',
                    options=["off", "on"],
                    optional=True,
                    default="off",
                    tooltip="After the last hop, enlarge and sharpen the finished film (H3 "
                                "latent upscaler, then one light re-draw). Only the delivered "
                                "video changes. Needs the latent upscaler (upsample_model) "
                                "in models/latent_upscale_models.",
                ),
                io.Float.Input(
                    'upsample_megapixels',
                    optional=True,
                    default=_tu.MEGAPIXELS,
                    min=0.1,
                    max=16.0,
                    step=0.05,
                    tooltip="Output size for upsample, as area with the aspect kept "
                                "(1 MP = 1024x1024). 1.5-2 is the usual range.",
                ),
                # APPENDED 2026-09-30, LAST, same positional reason.
                io.Float.Input(
                    'upsample_denoise',
                    optional=True,
                    default=UPSAMPLE_DENOISE,
                    min=0.0,
                    max=1.0,
                    step=0.005,
                    tooltip="Regen2K LoRA strength for the 3-step upsample re-draw "
                                "(0.8 is the default; 0 skips the re-draw and only "
                                "enlarges with the 3D latent upscaler).",
                ),
                # APPENDED 2026-09-30, LAST, same positional reason.
                io.String.Input(
                    'prompt_prefix',
                    optional=True,
                    default="",
                    multiline=False,
                    tooltip="Text put at the very start of every hop's prompt. For LoRA "
                                "trigger words, which work best first. @tags are not replaced "
                                "here: write plain text.",
                ),
                io.String.Input(
                    'prompt_suffix',
                    optional=True,
                    default="",
                    multiline=False,
                    tooltip="Text put at the very end of every hop's prompt, after the chain's own "
                                "closing lines. For LoRAs that want a camera angle or similar last.",
                ),
                # APPENDED 2026-10-01, LAST, same positional reason.
                io.Combo.Input(
                    'upsample_model',
                    options=_tu.choices(),
                    optional=True,
                    default=_tu.default_upscaler(),
                    tooltip="The latent upscaler upsample enlarges with, from "
                                "models/latent_upscale_models (huggingface.co/LBH-123-AI/"
                                "Minimax_h3_latent_Upscaler). The 3D file is the recipe; the 2D "
                                "one (minimax_h3_latent_upscaler_2d_conv_v1) takes "
                                "upsample_sharpness. h3_upscaler_lms_v0.1 is the 3D network "
                                "fine-tuned on Alissonerdx's sharpness data: a sharper enlarge, which "
                                "needs less re-draw (try a lower upsample_denoise).",
                ),
                # APPENDED 2026-10-01, LAST, same positional reason.
                io.Combo.Input(
                    'boost_lora_4',
                    options=_boost_lora_choices(),
                    optional=True,
                    default="None",
                    tooltip="Fourth 2nd-pass LoRA, applied on top of the other three. Not in the "
                                "recipe. None skips it.",
                ),
                io.Float.Input(
                    'boost_lora_4_strength',
                    optional=True,
                    default=1.0,
                    min=-4.0,
                    max=4.0,
                    step=0.05,
                    tooltip="Strength of 2nd-pass LoRA 4.",
                ),
                # APPENDED 2026-10-04, LAST, same positional reason.
                io.Combo.Input(
                    'upsample_lora',
                    options=_boost_lora_choices(),
                    optional=True,
                    default="None",
                    tooltip="Retired: ignored. Kept so saved graphs load with their values in "
                                "place.",
                ),
                io.Float.Input(
                    'upsample_lora_strength',
                    optional=True,
                    default=1.0,
                    min=-4.0,
                    max=4.0,
                    step=0.05,
                    tooltip="Retired with upsample_lora: ignored.",
                ),
                # The last widget (upsample_dit below is a socket and takes no
                # widgets_values slot). This slot held split_finish_aug
                # (2026-10-06, removed the same week: 0.85 burnt late hops in
                # chain_00101 and changed nothing at 0.999). A graph saved with
                # it carries 0.999 / 0.85 here, which ComfyUI casts to 0 for an
                # INT -- and 0 means the recipe value, so it still queues.
                io.Int.Input(
                    'upsample_tile_tokens',
                    optional=True,
                    default=0,
                    min=0,
                    max=1048576,
                    step=1024,
                    tooltip="How much of the upsample goes to the GPU at once. 0 = automatic "
                                "(recommended): it learns what your card can take. A number fixes "
                                "it; lower uses less VRAM and is slower. Changing it never re-"
                                "renders hops.",
                ),
                # APPENDED 2026-10-04, LAST. A socket, so it takes no widget slot.
                io.Model.Input(
                    'upsample_dit',
                    optional=True,
                    tooltip="Optional separate model for the upsample re-draw: a plain "
                                "Load Diffusion Model with no LoRAs. Unwired uses the model the "
                                "hops ran on. upsample_redraw ic runs on this model and needs "
                                "the official minimax_h3_ref2va (fl2va, pruned and merged models "
                                "cannot run it; the run stops before any hop if one is wired).",
                ),
                # APPENDED 2026-10-14, LAST (recover branch, seam-fix batch). hand_tie only.
                io.Combo.Input(
                    'ht_seam_fix',
                    options=["off", "on"],
                    optional=True,
                    default="off",
                    tooltip="hand_tie only. on: each hop opens on its preview, and the sound "
                                "at every join carries on from the previous hop, so a line is not "
                                "restarted or clipped there. off: without these fixes.",
                ),
                # APPENDED 2026-10-14, LAST. The SWAP tab's own script.
                #
                # ORDER IS LOAD BEARING and it was wrong the first time. These
                # two were inserted between `ht_seam_source` and `ht_seam_fix`,
                # while every workflow on disk stores them as the final two
                # values. `widgets_values` is POSITIONAL, so a graph saved with
                # [..., "off" (seam source), "on" (seam fix), "", ""] loaded
                # `swap_script` = "on" -- a non-empty swap script on every
                # chain workflow, so the gate refused to render the lot. The
                # count matched, which is exactly why `check_workflows` was
                # green while the node was unusable. They go last, after
                # ht_seam_fix, and a graph saved by an older build must have
                # two trailing "" for this to load.
                #
                # A widget and not a node property ON PURPOSE. `htc_lab_join` is
                # read from `extra_pnginfo`, and CLAUDE.md records that an API
                # queue drops that -- both lab nodes fall back to `rows`. A gate
                # that cannot tell a swap from a chain on an API queue is not
                # airtight, only airtight in the browser. A widget is positional
                # state the graph carries however it was queued.
                #
                # Non-empty means "this is a swap": shot_plan is ignored, one hop
                # is rendered, no pin and no continuation.
                io.String.Input(
                    'swap_script',
                    optional=True,
                    default="",
                    multiline=True,
                    tooltip="Written by the SWAP tab; leave it alone. When set, the node "
                                "renders one hop from it and ignores SCRIPT. A stale or hand-"
                                "edited swap is refused at queue time.",
                ),
                # APPENDED 2026-10-14, LAST. Which rail plates a swap's hop rides.
                # The whitelist, and it is load bearing in BOTH directions.
                io.String.Input(
                    'swap_refs',
                    optional=True,
                    default="",
                    tooltip="Written by the SWAP tab: the @tags its hop uses. Empty = every "
                                "wired picture; [] = none. Only read when swap_script is set.",
                ),
                # APPENDED 2026-10-15, LAST. Repurposed 2026-11-04 for Upscale
                # 2nd Pass settings ("2nd pass chunking", "2nd pass megapixels",
                # "2nd pass steps") so Upscale 2nd Pass and Upsample are completely
                # independent stages while saved workflows keep their positional slots.
                io.Combo.Input(
                    'audio_refine',
                    options=["off", "on"],
                    optional=True,
                    default="off",
                    tooltip="Shown as 2nd pass chunking. off (default): the 2nd pass "
                                "re-draws the film in one go, which suits 1 MP on most cards. on: "
                                "long films are cut into overlapping pieces and big frames into "
                                "tiles, for less VRAM. Turn it on if the 2nd pass runs out of "
                                "memory.",
                ),
                io.Float.Input(
                    'audio_denoise',
                    optional=True,
                    default=BOOST_DEFAULT_MEGAPIXELS,
                    min=0.1,
                    max=16.0,
                    step=0.05,
                    tooltip="Shown as 2nd pass megapixels: the size the 2nd pass re-draws "
                                "at. 1.0 (default) = about 1024x1024 worth of pixels, in the "
                                "film's own shape. Separate from upsample_megapixels, which "
                                "sets the final delivery size.",
                ),
                io.Int.Input(
                    'audio_steps',
                    optional=True,
                    default=3,
                    min=1,
                    max=30,
                    tooltip="Shown as 2nd pass steps: how many steps the 2nd pass "
                                "re-draws in (default 3). More steps change the texture more; "
                                "how much is re-drawn is set for you from this number.",
                ),
                io.Combo.Input(
                    'audio_sampler',
                    options=["same"] + comfy.samplers.KSampler.SAMPLERS,
                    optional=True,
                    default="same",
                    tooltip="Retired: ignored. Kept so saved graphs load with their values in place.",
                ),
                io.Combo.Input(
                    'audio_scheduler',
                    options=["same"] + comfy.samplers.KSampler.SCHEDULERS,
                    optional=True,
                    default="same",
                    tooltip="Retired: ignored. Kept so saved graphs load with their values in place.",
                ),
                io.Int.Input(
                    'audio_seed_offset',
                    optional=True,
                    default=0,
                    min=-1000000000,
                    max=1000000000,
                    tooltip="Retired: ignored. Kept so saved graphs load with their values in place.",
                ),
                # APPENDED 2026-10-26, LAST two widgets. Off adds no hop-key field.
                io.Combo.Input(
                    'dialogue_lock',
                    options=list(_dlg.MODES),
                    optional=True,
                    default="off",
                    tooltip="Characters say only the lines you wrote. Pick lines. "
                                "(lines+hold: also 1.5 s of quiet after each line. full: the whole hop's "
                                "sound is held.) Not with master_audio_file or SWAP; no effect under hand_tie.",
                ),
                io.String.Input(
                    'dialogue_audio_file',
                    optional=True,
                    default="",
                    tooltip="For dialogue_lock: a timed line recording (empty = H3 drafts lines). "
                                "Or with master_audio_file set and dialogue_lock=off: set 'auto:vocals' (or "
                                "a vocal stem file) to lip-sync H3 to isolated vocals while keeping the full mix in the MP4. "
                                "auto:vocals needs torchaudio's HDemucs weights fetched once (never downloaded "
                                "by the pack; see docs/MODELS.md), else it falls back to the full mix.",
                ),
                # APPENDED 2026-10-28, LAST widgets. Open-H3-Regenerate-2K LoRA selector + seed + cond.
                io.Combo.Input(
                    'upsample_redraw',
                    options=_regen2k_lora_choices(),
                    optional=True,
                    default=REGEN2K_DEFAULT_LORA,
                    tooltip="The upsample's re-draw. A Regen2K LoRA (models/loras; default "
                                "open_h3_regenerate_2k_r256pp_bf16.safetensors), or ic: the "
                                "in-context re-draw that keeps each piece's own frames and "
                                "soundtrack in view, so faces, text and mouths stay the film's "
                                "(slower; needs " + _ic.IC_LORA_SMALL + " and "
                                + _ic.HYPERFLOW_LORA + " in models/loras).",
                ),
                io.Model.Input(
                    'regen2k_model',
                    optional=True,
                    tooltip="Optional model for upsample: wire UNETLoader "
                                "(minimax_h3_fl2va_pruned_int8_convrot); HTC applies the "
                                "selected Regen2K LoRA at upsample_denoise strength.",
                ),
                # Not named seed: ComfyUI hangs a randomize control on any widget
                # called seed.
                io.Int.Input(
                    'regen2k_seed',
                    optional=True,
                    default=REGEN2K_SEED,
                    min=0,
                    max=0x7FFFFFFF,
                    tooltip="Noise seed for the Regen2K upsample re-draw (default 42).",
                ),
                io.Combo.Input(
                    'regen2k_cond',
                    options=list(REGEN2K_COND_MODES),
                    optional=True,
                    default=REGEN2K_DEFAULT_COND,
                    tooltip="What the Regen2K re-draw follows. hop_text (default): each hop's "
                                "own text, without its pictures. none: no prompt.",
                ),
                io.Model.Input(
                    'audio_model',
                    optional=True,
                    tooltip="Retired with audio_refine: ignored.",
                ),
                # A literal, as every socket here: tools read these types from source.
                io.Custom('HTC_UPSAMPLE').Input(
                    'upsample_settings',
                    optional=True,
                    tooltip="Optional HTC Upsample Settings node: steps, schedule, noise, "
                                "chunks, anchor, tiles and VRAM splits of the upsample. "
                                "Unwired keeps the shipped recipe.",
                ),
                # APPENDED 2026-11-01, LAST widget (after regen2k_cond in widgets_values).
                io.Combo.Input(
                    'cache_location',
                    options=list(_store.CACHE_LOCATIONS),
                    optional=True,
                    default="temp",
                    tooltip="Where cache_hops keeps hops. temp: emptied every time ComfyUI "
                                "starts. user: kept across restarts, so a take can still be "
                                "retaken or upsampled later; it stays until cache_budget_gb "
                                "pushes it out or you press the clear-cache button.",
                ),
                # APPENDED 2026-11-02, LAST widget (after cache_location in widgets_values).
                io.Combo.Input(
                    'tone_lock',
                    options=list(WT_TONE_CHOICES),
                    optional=True,
                    default=WT_TONE_DEFAULT,
                    tooltip="sand_tie only. Keeps long continuous takes from washing out or drifting warm. "
                                "0.5: gentle level anchor (people keep their look). 0.75: tighter level lock. "
                                "full: strongest level + spread lock (can darken faces in dark scenes). "
                                "chroma: holds color balance & saturation to the opening seconds while keeping face brightness untouched.",
                ),
                # APPENDED 2026-11-10, LAST widget (after tone_lock in widgets_values).
                io.Combo.Input(
                    'upsample_steps',
                    options=list(UPSAMPLE_STEPS),
                    optional=True,
                    default=UPSAMPLE_STEPS[0],
                    tooltip="Steps of the upsample re-draw (Regen2K or ic). 3 = the recipe. "
                                "2 = about a third faster: Regen2K looked the same in "
                                "side-by-side tests, ic starts later so a little less is "
                                "re-drawn. A wired upsample_settings node keeps its own steps.",
                ),
                # APPENDED 2026-11-12, LAST widget (after upsample_steps in widgets_values).
                io.Int.Input(
                    'upsample_sharpness',
                    optional=True,
                    default=_tu.SHARPNESS,
                    min=1,
                    max=_tu.SHARPNESS_MAX,
                    step=1,
                    tooltip="Sharpness of the latent upscaler when upsample_model is the 2D "
                                f"one ({_tu.UPSCALER_2D_FILE}): 1 = most faithful to the "
                                "render (softest), 6 = sharpest. Also used by the upscale 2nd "
                                "pass. The 3D upscaler has no tiers and ignores it.",
                ),
                # APPENDED 2026-12-04, LAST widget (slot 115, after upsample_sharpness).
                # Extend mode (Phase B): the clip the chain continues. Hidden in the
                # node body behind the R2 Extend picker, like start_image_file.
                io.String.Input(
                    'extend_video_file',
                    optional=True,
                    default="",
                    tooltip="Extend mode: an existing clip the chain continues. Hop 1 becomes a "
                                "continuation of its last frames + audio, and the output is the "
                                "clip followed by the new hops. Empty = off. Needs pin_mech "
                                "motion_context (or auto) and tone_compensate off.",
                ),
                # APPENDED 2026-12-16, LAST widget (after extend_video_file).
                io.Combo.Input(
                    'face_pass',
                    options=list(FACE_PASS_MODES),
                    optional=True,
                    default="auto",
                    tooltip="Small-face close-ups in the upsample: faces too small for the main "
                                "re-draw are cut out, re-drawn as close-ups and blended back. "
                                "auto = with Regen2K, not with ic (ic keeps the draft's faces). "
                                "on = also with ic. off = never. on/off override a wired "
                                "upsample_settings node; auto leaves it to that node.",
                ),
                # APPENDED 2026-12-16, LAST widget (after face_pass).
                io.Combo.Input(
                    'derope',
                    options=list(DEROPE_MODES),
                    optional=True,
                    default="off",
                    tooltip="De-Roper: after the film is built, finds smeared (roped) fast-motion "
                                "bursts and redraws them sharp, each with its own hop's prompt, refs "
                                "and seed, never across a join. Sound untouched. ~25-100 s per 10 s "
                                "of film, only where it finds rope. Skipped under sand_tie and when "
                                "the upsample / 2nd pass is on (it re-draws from the latents).",
                ),
                # APPENDED 2026-12-23, LAST widget (after derope).
                io.Combo.Input(
                    'sound_draft',
                    options=_sound_draft.choices(),
                    optional=True,
                    default="off",
                    tooltip="Better sound for a single generation (one hop, any duration): pick the "
                                "plain H3 Ref2VA model (not a Turbo one). It draws the sound first, "
                                "tiny and in 30 steps, then your MODEL draws the picture to that "
                                "sound. The node loads it only for that and lets it go. Not used on "
                                "films with more than one hop, or with master audio, dialogue_lock, "
                                "SWAP or an extended clip. off = the sound comes with the picture.",
                ),
            ],
            outputs=[
                io.Image.Output(display_name='images'),
                io.Audio.Output(display_name='audio'),
                io.String.Output(display_name='info'),
                io.Image.Output(display_name='contact_sheet'),
            ],
            hidden=[io.Hidden.unique_id],
        )

    @classmethod
    def execute(cls, **kwargs):
        kwargs['unique_id'] = cls.hidden.unique_id
        impl = _HandTieClipsImpl()
        result = _swap_chunked_or_none(impl.run, kwargs)
        if result is None:
            result = impl.run(**kwargs)
        if isinstance(result, dict):
            return io.NodeOutput.from_dict(result)
        return io.NodeOutput(*result) if result is not None else io.NodeOutput()

    @classmethod
    def fingerprint_inputs(cls, **kwargs):
        return _HandTieClipsImpl.IS_CHANGED(**_v3_accepted(_HandTieClipsImpl.IS_CHANGED, kwargs))


# -- pre-rename ids ----------------------------------------------------------
# A plain alias in NODE_CLASS_MAPPINGS keeps old workflows loading, but it also
# lists the node a second time in search: ComfyUI falls back to the mapping key
# when NODE_DISPLAY_NAME_MAPPINGS has no entry. Subclassing and setting
# DEPRECATED gets both -- server.py publishes `deprecated: True`, and the
# frontend's `Comfy.Node.ShowDeprecated` (off by default) hides it from search
# while leaving it fully functional in workflows that name it.


# One timing summary per run, printed when it ends (stage_timer.py).
_HandTieClipsImpl.run = _st.timed_run(_HandTieClipsImpl.run, TAG)


class _LegacyH3RefChain(HandTieClips):
    """Old node id 'H3RefChain': same node as HandTieClips, kept so old workflows load."""

    @classmethod
    def define_schema(cls):
        schema = super().define_schema()
        schema.node_id = 'H3RefChain'
        schema.display_name = 'H3RefChain'
        schema.is_deprecated = True
        return schema


NODE_CLASS_MAPPINGS = {
    "HandTieClips": HandTieClips,
    "H3RefChain": _LegacyH3RefChain,
}
NODE_DISPLAY_NAME_MAPPINGS = {
    "HandTieClips": "H3 Ref2VA Chain",
}
