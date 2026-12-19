"""Clean-room MIT steering dials for MiniMax H3 (`token_refiner` & early-block seams).

Applies compact (~14 KB) prompt-difference vectors onto H3's refined prompt
embeddings without modifying model weights or interfering with LoRAs:
  * Loads standard `.safetensors` steering dial files (`diffusion_model.token_refiner.dials_shift`
    and `diffusion_model.condition_proj.diff_b`) from `models/loras/dials/`,
    `models/dials/`, and (if installed) `custom_nodes/ComfyUI-Dials/dials/`.
  * Accumulates multiple post-refiner shifts in `float64` before casting to compute
    dtype so dial ordering never alters outputs.
  * Supports `blocks_0_24 (voice safe)` via `double_block` span injection (leaving
    late acoustic/detail blocks clean) or `all_blocks` via `token_refiner` wrap.
  * Includes a clean-room prompt-pair synthesizer (`HTCMakeSteeringDial`) with
    `{subject}` expansion, `! hold` orthogonalization, and built-in starter
    recipes for Motion, Expression, Energy, and Life.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from typing import Any

import torch
from comfy_api.latest import io

TAG = "HTCSteeringDials"

SCOPE_MODES = ("blocks_0_24 (voice safe)", "all_blocks")
# When in sampling a dial acts. Early steps set motion, layout and camera; late steps
# settle detail, lips and sound. A dial on the early steps only keeps the pace it buys
# while the plain prompt finishes the picture and the soundtrack (12-16 sweep: stacked
# dials thinned the bass and pulled shots off the plan).
STEP_MODES = ("all", "early 50% (detail + sound clean)", "early 33%")
_STEP_FRACTION = {STEP_MODES[1]: 0.5, STEP_MODES[2]: 1.0 / 3.0}
SHIPPED_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dials")
NONE = "None"
POST_KEY = "diffusion_model.token_refiner.dials_shift"
PRE_KEY = "diffusion_model.condition_proj.diff_b"
OPT_KEY = "htc_steering_dials"
RAW_OPT_KEY = "_htc_steering_specs"
CFG_OPT_KEY = "_htc_steering_cfg"   # (scope, steps, audio_protect) of the dials on this model, for per-hop tags
DIALS_OFF_OPT = "_htc_steering_off"     # set on the clean pass of audio protect: block hooks add nothing
PROTECT_OPT = "_htc_steering_audio_protect"   # step fraction (None = every step) the protect wrapper acts on
PROTECT_WRAPPER_KEY = "htc_steering_audio_protect"

_SAFE_FILE_RE = re.compile(r"[^A-Za-z0-9._-]+")
_DIAL_CACHE: dict[tuple[str, int, int], tuple[str, torch.Tensor, str, dict[str, Any]]] = {}
_CACHE_LOCK = threading.Lock()

BUILTIN_DIAL_SUBJECTS = (
    "A young woman",
    "A young man",
    "An older man",
    "An East Asian woman",
    "A tall athlete",
    "A smiling dancer",
)

BUILTIN_NUISANCE_PAIRS = (
    ("{subject} stands in a room.", "{subject} stands in a room, visible clearly."),
    ("{subject} is inside a space.", "{subject} is right there inside a detailed space."),
    ("A scene showing {subject}.", "A cinematic scene featuring {subject} in clear focus."),
    ("{subject} in everyday light.", "{subject} under ordinary natural ambient light."),
)

# v3 recipes (12-20; matlowai/ComfyUI-Dials LESSONS idea, own text): every pair is word-for-word identical
# except the quality, people + 6 scenes, 3-frame `![group]` holds for what the dial must NOT move, anchors
# written on both sides (camera keeps the pose; expression/sound from the 1-line-hold round; colour states the
# same exposure on both sides + a brightness hold). Measured vs the old set: text-space leak into other axes
# 0.19-0.37 (old 0.48-0.86); market render: old camera low band +11.6 dB -> v2-recipe camera +1.6 dB.
BUILTIN_DIAL_RECIPES: dict[str, dict[str, Any]] = {
    'motion': {
        "file": 'htc_motion.safetensors',
        "neg_label": 'Freeze / Still',
        "pos_label": 'Dynamic / Fast',
        "pairs": "\n".join([
            '{subject}, silently holding perfectly still the whole time. ||| {subject}, silently moving fast the whole time.',
            '{subject}, their whole body motionless. ||| {subject}, their whole body moving quickly and powerfully.',
            '{subject}, slow and still, barely moving. ||| {subject}, fast and energetic, constantly moving.',
            '![voice] {subject}, silent with lips closed. ||| {subject}, talking loudly.',
            '![voice] {subject}, saying nothing. ||| {subject}, shouting.',
            '![voice] {subject} in a scene with no voices. ||| {subject} in a scene full of loud voices.',
            '![crowd] {subject}, alone in the frame. ||| {subject}, surrounded by a large crowd of people.',
            '![crowd] {subject}, the only person in the scene. ||| {subject}, one of many people filling the scene.',
            '![crowd] {subject} in an empty place. ||| {subject} in a packed, crowded place.',
            '![distance] {subject}, seen in a close-up shot. ||| {subject}, seen in a wide shot.',
            '![distance] {subject}, framed tightly on their face. ||| {subject}, framed loosely with the whole room visible.',
            '![distance] A close shot of {subject}, the camera right next to them. ||| A distant shot of {subject}, the camera far away from them.',
            '![expression] {subject}, with a neutral face. ||| {subject}, with a very expressive face.',
            '![expression] {subject}, their face blank. ||| {subject}, their face full of emotion.',
            '![expression] {subject}, showing no emotion. ||| {subject}, showing strong emotion.',
        ]),
    },
    'expression': {
        "file": 'htc_expression.safetensors',
        "neg_label": 'Stoic / Deadpan',
        "pos_label": 'Vivid / Expressive',
        "pairs": "\n".join([
            '{subject}, their face calm and neutral. ||| {subject}, their face vividly expressive.',
            'A close view of {subject} with a blank, unreadable expression. ||| A close view of {subject} with a lively, animated expression.',
            '{subject}, showing very little emotion on their face. ||| {subject}, showing strong emotion on their face.',
            '![motion] {subject}, standing completely still. ||| {subject}, running fast.',
            '![voice] {subject}, silent with lips closed. ||| {subject}, talking loudly.',
            '![crowd] {subject}, alone in the frame. ||| {subject}, surrounded by a large crowd of people.',
            '![distance] {subject}, seen in a close-up shot. ||| {subject}, seen in a wide shot.',
        ]),
    },
    'energy': {
        "file": 'htc_energy.safetensors',
        "neg_label": 'Hushed / Calm',
        "pos_label": 'Charged / Intense',
        "pairs": "\n".join([
            '{subject} in a calm, low-key moment. ||| {subject} in a tense, high-stakes moment.',
            '{subject}, relaxed and unhurried. ||| {subject}, urgent and intense.',
            'A gentle, quiet scene with {subject}. ||| A fierce, charged scene with {subject}.',
            '![voice] {subject}, silent with lips closed. ||| {subject}, talking loudly.',
            '![voice] {subject}, saying nothing. ||| {subject}, shouting.',
            '![voice] {subject} in a scene with no voices. ||| {subject} in a scene full of loud voices.',
            '![crowd] {subject}, alone in the frame. ||| {subject}, surrounded by a large crowd of people.',
            '![crowd] {subject}, the only person in the scene. ||| {subject}, one of many people filling the scene.',
            '![crowd] {subject} in an empty place. ||| {subject} in a packed, crowded place.',
            '![distance] {subject}, seen in a close-up shot. ||| {subject}, seen in a wide shot.',
            '![distance] {subject}, framed tightly on their face. ||| {subject}, framed loosely with the whole room visible.',
            '![distance] A close shot of {subject}, the camera right next to them. ||| A distant shot of {subject}, the camera far away from them.',
            '![contrast] {subject}, in soft low-contrast light. ||| {subject}, in hard high-contrast light.',
            '![contrast] {subject}, lit by flat, even light. ||| {subject}, lit by hard light with deep shadows.',
            '![contrast] {subject} with gentle shadows. ||| {subject} with harsh, dark shadows.',
        ]),
    },
    'life': {
        "file": 'htc_life.safetensors',
        "neg_label": 'Locked / Spare',
        "pos_label": 'Alive / Kinetic Air',
        "pairs": "\n".join([
            '{subject}, standing in place, in still air, hair and clothes not moving. ||| {subject}, standing in place, in moving air, hair and clothes drifting.',
            '{subject}, standing in place, the background behind them frozen and unchanging. ||| {subject}, standing in place, the background behind them gently alive with drifting light and dust.',
            'A city street where nothing in the background moves. ||| A city street where steam, light and dust drift in the background.',
            'A small kitchen where nothing in the background moves. ||| A small kitchen where steam, light and dust drift in the background.',
            'A forest path where nothing in the background moves. ||| A forest path where steam, light and dust drift in the background.',
            'A boxing gym where nothing in the background moves. ||| A boxing gym where steam, light and dust drift in the background.',
            'A dance studio where nothing in the background moves. ||| A dance studio where steam, light and dust drift in the background.',
            'A train platform where nothing in the background moves. ||| A train platform where steam, light and dust drift in the background.',
            '![motion] {subject}, standing completely still. ||| {subject}, running fast.',
            '![motion] {subject}, their body motionless the whole time. ||| {subject}, their body moving quickly the whole time.',
            '![motion] {subject} in a shot with no movement at all. ||| {subject} in a shot full of fast movement.',
            '![crowd] {subject}, alone in the frame. ||| {subject}, surrounded by a large crowd of people.',
            '![crowd] {subject}, the only person in the scene. ||| {subject}, one of many people filling the scene.',
            '![crowd] {subject} in an empty place. ||| {subject} in a packed, crowded place.',
            '![distance] {subject}, seen in a close-up shot. ||| {subject}, seen in a wide shot.',
            '![distance] {subject}, framed tightly on their face. ||| {subject}, framed loosely with the whole room visible.',
            '![distance] A close shot of {subject}, the camera right next to them. ||| A distant shot of {subject}, the camera far away from them.',
            '![voice] {subject}, silent with lips closed. ||| {subject}, talking loudly.',
            '![voice] {subject}, saying nothing. ||| {subject}, shouting.',
            '![voice] {subject} in a scene with no voices. ||| {subject} in a scene full of loud voices.',
        ]),
    },
    'sound': {
        "file": 'htc_sound.safetensors',
        "neg_label": 'Hush / Quiet Air',
        "pos_label": 'Vivid / Rich Foley',
        "pairs": "\n".join([
            'overall_soundscape: quiet, soft room tone. ||| overall_soundscape: loud, crisp, close-up foley sounds.',
            '{subject} in a scene with faint, quiet sound. ||| {subject} in a scene with loud, rich, detailed sound.',
            'Soft, distant, muffled sounds around {subject}. ||| Crisp, close, punchy sounds around {subject}.',
            '![voice] {subject}, silent with lips closed. ||| {subject}, talking loudly.',
            '![motion] {subject}, standing completely still. ||| {subject}, running fast.',
            '![crowd] {subject}, alone in the frame. ||| {subject}, surrounded by a large crowd of people.',
        ]),
    },
    'crisp_lineart': {
        "file": 'htc_crisp_lineart.safetensors',
        "neg_label": 'Soft / Smeared',
        "pos_label": 'Crisp Ink / Zero Smear',
        "pairs": "\n".join([
            '{subject}, drawn with soft, blurry outlines. ||| {subject}, drawn with crisp, sharp ink outlines.',
            'An anime frame of {subject} with smeared motion blur. ||| An anime frame of {subject} with no motion blur, every line sharp.',
            'A city street in hand-drawn animation, the linework soft and fuzzy. ||| A city street in hand-drawn animation, the linework clean and crisp.',
            'A small kitchen in hand-drawn animation, the linework soft and fuzzy. ||| A small kitchen in hand-drawn animation, the linework clean and crisp.',
            'A forest path in hand-drawn animation, the linework soft and fuzzy. ||| A forest path in hand-drawn animation, the linework clean and crisp.',
            'A boxing gym in hand-drawn animation, the linework soft and fuzzy. ||| A boxing gym in hand-drawn animation, the linework clean and crisp.',
            'A dance studio in hand-drawn animation, the linework soft and fuzzy. ||| A dance studio in hand-drawn animation, the linework clean and crisp.',
            'A train platform in hand-drawn animation, the linework soft and fuzzy. ||| A train platform in hand-drawn animation, the linework clean and crisp.',
            '![motion] {subject}, standing completely still. ||| {subject}, running fast.',
            '![motion] {subject}, their body motionless the whole time. ||| {subject}, their body moving quickly the whole time.',
            '![motion] {subject} in a shot with no movement at all. ||| {subject} in a shot full of fast movement.',
            '![crowd] {subject}, alone in the frame. ||| {subject}, surrounded by a large crowd of people.',
            '![crowd] {subject}, the only person in the scene. ||| {subject}, one of many people filling the scene.',
            '![crowd] {subject} in an empty place. ||| {subject} in a packed, crowded place.',
            '![distance] {subject}, seen in a close-up shot. ||| {subject}, seen in a wide shot.',
            '![distance] {subject}, framed tightly on their face. ||| {subject}, framed loosely with the whole room visible.',
            '![distance] A close shot of {subject}, the camera right next to them. ||| A distant shot of {subject}, the camera far away from them.',
            '![contrast] {subject}, in soft low-contrast light. ||| {subject}, in hard high-contrast light.',
            '![contrast] {subject}, lit by flat, even light. ||| {subject}, lit by hard light with deep shadows.',
            '![contrast] {subject} with gentle shadows. ||| {subject} with harsh, dark shadows.',
            '![age] {subject}, in a modern setting. ||| {subject}, in an old historic setting.',
            '![age] {subject}, in the present day. ||| {subject}, a hundred years ago.',
            '![age] {subject} among new, modern things. ||| {subject} among old, antique things.',
        ]),
    },
    'sakuga_fx': {
        "file": 'htc_sakuga_fx.safetensors',
        "neg_label": 'Bare / Minimal FX',
        "pos_label": 'Explosive Sakuga FX',
        "pairs": "\n".join([
            '{subject} in a fight scene with no visual effects. ||| {subject} in a fight scene with explosive visual effects: sparks, debris and shockwaves.',
            'An anime action shot of {subject}, the air clean with no particles. ||| An anime action shot of {subject}, the air full of sparks, dust and flying debris.',
            '{subject} landing a punch with no impact effects. ||| {subject} landing a punch with a bright burst of impact effects.',
            '![motion] {subject}, standing completely still. ||| {subject}, running fast.',
            '![motion] {subject}, their body motionless the whole time. ||| {subject}, their body moving quickly the whole time.',
            '![motion] {subject} in a shot with no movement at all. ||| {subject} in a shot full of fast movement.',
            '![crowd] {subject}, alone in the frame. ||| {subject}, surrounded by a large crowd of people.',
            '![crowd] {subject}, the only person in the scene. ||| {subject}, one of many people filling the scene.',
            '![crowd] {subject} in an empty place. ||| {subject} in a packed, crowded place.',
            '![distance] {subject}, seen in a close-up shot. ||| {subject}, seen in a wide shot.',
            '![distance] {subject}, framed tightly on their face. ||| {subject}, framed loosely with the whole room visible.',
            '![distance] A close shot of {subject}, the camera right next to them. ||| A distant shot of {subject}, the camera far away from them.',
            '![voice] {subject}, silent with lips closed. ||| {subject}, talking loudly.',
            '![voice] {subject}, saying nothing. ||| {subject}, shouting.',
            '![voice] {subject} in a scene with no voices. ||| {subject} in a scene full of loud voices.',
            '![contrast] {subject}, in soft low-contrast light. ||| {subject}, in hard high-contrast light.',
            '![contrast] {subject}, lit by flat, even light. ||| {subject}, lit by hard light with deep shadows.',
            '![contrast] {subject} with gentle shadows. ||| {subject} with harsh, dark shadows.',
        ]),
    },
    'camera_kinetic': {
        "file": 'htc_camera_kinetic.safetensors',
        "neg_label": 'Static Tripod',
        "pos_label": 'Dynamic Sweeping Cam',
        "pairs": "\n".join([
            '{subject} stands in place, filmed by a locked-off camera that never moves. ||| {subject} stands in place, filmed by a camera that sweeps and swings around them.',
            '{subject} stands in place, the camera perfectly still on a tripod. ||| {subject} stands in place, the camera orbiting them constantly.',
            '{subject} stands in place, seen from a level, straight-on camera angle. ||| {subject} stands in place, seen from a dramatic low, tilted camera angle.',
            'A city street, nothing in it moving, filmed by a static camera. ||| A city street, nothing in it moving, filmed by a fast-moving camera.',
            'A small kitchen, nothing in it moving, filmed by a static camera. ||| A small kitchen, nothing in it moving, filmed by a fast-moving camera.',
            'A forest path, nothing in it moving, filmed by a static camera. ||| A forest path, nothing in it moving, filmed by a fast-moving camera.',
            'A boxing gym, nothing in it moving, filmed by a static camera. ||| A boxing gym, nothing in it moving, filmed by a fast-moving camera.',
            'A dance studio, nothing in it moving, filmed by a static camera. ||| A dance studio, nothing in it moving, filmed by a fast-moving camera.',
            'A train platform, nothing in it moving, filmed by a static camera. ||| A train platform, nothing in it moving, filmed by a fast-moving camera.',
            '![motion] {subject}, standing completely still. ||| {subject}, running fast.',
            '![motion] {subject}, their body motionless the whole time. ||| {subject}, their body moving quickly the whole time.',
            '![motion] {subject} in a shot with no movement at all. ||| {subject} in a shot full of fast movement.',
            '![crowd] {subject}, alone in the frame. ||| {subject}, surrounded by a large crowd of people.',
            '![crowd] {subject}, the only person in the scene. ||| {subject}, one of many people filling the scene.',
            '![crowd] {subject} in an empty place. ||| {subject} in a packed, crowded place.',
            '![distance] {subject}, seen in a close-up shot. ||| {subject}, seen in a wide shot.',
            '![distance] {subject}, framed tightly on their face. ||| {subject}, framed loosely with the whole room visible.',
            '![distance] A close shot of {subject}, the camera right next to them. ||| A distant shot of {subject}, the camera far away from them.',
            '![voice] {subject}, silent with lips closed. ||| {subject}, talking loudly.',
            '![voice] {subject}, saying nothing. ||| {subject}, shouting.',
            '![voice] {subject} in a scene with no voices. ||| {subject} in a scene full of loud voices.',
            '![contrast] {subject}, in soft low-contrast light. ||| {subject}, in hard high-contrast light.',
            '![contrast] {subject}, lit by flat, even light. ||| {subject}, lit by hard light with deep shadows.',
            '![contrast] {subject} with gentle shadows. ||| {subject} with harsh, dark shadows.',
            '![intensity] {subject} in a calm mood. ||| {subject} in an intense mood.',
            '![intensity] {subject}, peaceful and relaxed. ||| {subject}, tense and dramatic.',
            '![intensity] A gentle moment with {subject}. ||| A dramatic moment with {subject}.',
        ]),
    },
    'impact_contrast': {
        "file": 'htc_impact_contrast.safetensors',
        "neg_label": 'Flat / Even Light',
        "pos_label": 'MAPPA Chiaroscuro',
        "pairs": "\n".join([
            '{subject}, lit by flat, even light with soft shadows. ||| {subject}, lit by hard light with deep black shadows and bright rim light.',
            '{subject} in low-contrast lighting. ||| {subject} in high-contrast chiaroscuro lighting.',
            'A city street in soft, even lighting. ||| A city street in stark, high-contrast lighting with deep shadows.',
            'A small kitchen in soft, even lighting. ||| A small kitchen in stark, high-contrast lighting with deep shadows.',
            'A forest path in soft, even lighting. ||| A forest path in stark, high-contrast lighting with deep shadows.',
            'A boxing gym in soft, even lighting. ||| A boxing gym in stark, high-contrast lighting with deep shadows.',
            'A dance studio in soft, even lighting. ||| A dance studio in stark, high-contrast lighting with deep shadows.',
            'A train platform in soft, even lighting. ||| A train platform in stark, high-contrast lighting with deep shadows.',
            '![expression] {subject}, with a neutral face. ||| {subject}, with a very expressive face.',
            '![expression] {subject}, their face blank. ||| {subject}, their face full of emotion.',
            '![expression] {subject}, showing no emotion. ||| {subject}, showing strong emotion.',
            '![time] {subject}, in daytime. ||| {subject}, at night.',
            '![time] {subject}, in bright daylight. ||| {subject}, in the dark of night.',
            '![time] {subject} at noon. ||| {subject} at midnight.',
            '![motion] {subject}, standing completely still. ||| {subject}, running fast.',
            '![motion] {subject}, their body motionless the whole time. ||| {subject}, their body moving quickly the whole time.',
            '![motion] {subject} in a shot with no movement at all. ||| {subject} in a shot full of fast movement.',
            '![crowd] {subject}, alone in the frame. ||| {subject}, surrounded by a large crowd of people.',
            '![crowd] {subject}, the only person in the scene. ||| {subject}, one of many people filling the scene.',
            '![crowd] {subject} in an empty place. ||| {subject} in a packed, crowded place.',
            '![intensity] {subject} in a calm mood. ||| {subject} in an intense mood.',
            '![intensity] {subject}, peaceful and relaxed. ||| {subject}, tense and dramatic.',
            '![intensity] A gentle moment with {subject}. ||| A dramatic moment with {subject}.',
        ]),
    },
    'color_vivid': {
        "file": 'htc_color_vivid.safetensors',
        "neg_label": 'Muted / Desaturated',
        "pos_label": 'Vivid / Saturated',
        "pairs": "\n".join([
            '{subject}, the same normal exposure, in muted, desaturated colours. ||| {subject}, the same normal exposure, in vivid, saturated colours.',
            '{subject}, evenly exposed, a low-saturation colour grade. ||| {subject}, evenly exposed, a high-saturation colour grade.',
            '{subject}, mid-tone brightness, greyish colours. ||| {subject}, mid-tone brightness, strongly coloured.',
            'A city street at normal exposure, its colours dull and greyish. ||| A city street at normal exposure, its colours rich and saturated.',
            'A small kitchen at normal exposure, its colours dull and greyish. ||| A small kitchen at normal exposure, its colours rich and saturated.',
            'A forest path at normal exposure, its colours dull and greyish. ||| A forest path at normal exposure, its colours rich and saturated.',
            'A boxing gym at normal exposure, its colours dull and greyish. ||| A boxing gym at normal exposure, its colours rich and saturated.',
            'A dance studio at normal exposure, its colours dull and greyish. ||| A dance studio at normal exposure, its colours rich and saturated.',
            'A train platform at normal exposure, its colours dull and greyish. ||| A train platform at normal exposure, its colours rich and saturated.',
            '![brightness] {subject}, in a dim, dark scene. ||| {subject}, in a bright, well-lit scene.',
            '![brightness] {subject}, the image underexposed. ||| {subject}, the image overexposed.',
            '![brightness] {subject} in low light. ||| {subject} in strong bright light.',
            '![contrast] {subject}, in soft low-contrast light. ||| {subject}, in hard high-contrast light.',
            '![contrast] {subject}, lit by flat, even light. ||| {subject}, lit by hard light with deep shadows.',
            '![contrast] {subject} with gentle shadows. ||| {subject} with harsh, dark shadows.',
            '![warmth] {subject}, in cool bluish light. ||| {subject}, in warm golden light.',
            '![warmth] {subject}, a cold colour temperature. ||| {subject}, a warm colour temperature.',
            '![warmth] {subject} under icy blue tones. ||| {subject} under amber orange tones.',
            '![time] {subject}, in daytime. ||| {subject}, at night.',
            '![time] {subject}, in bright daylight. ||| {subject}, in the dark of night.',
            '![time] {subject} at noon. ||| {subject} at midnight.',
            '![motion] {subject}, standing completely still. ||| {subject}, running fast.',
            '![motion] {subject}, their body motionless the whole time. ||| {subject}, their body moving quickly the whole time.',
            '![motion] {subject} in a shot with no movement at all. ||| {subject} in a shot full of fast movement.',
            '![crowd] {subject}, alone in the frame. ||| {subject}, surrounded by a large crowd of people.',
            '![crowd] {subject}, the only person in the scene. ||| {subject}, one of many people filling the scene.',
            '![crowd] {subject} in an empty place. ||| {subject} in a packed, crowded place.',
            '![distance] {subject}, seen in a close-up shot. ||| {subject}, seen in a wide shot.',
            '![distance] {subject}, framed tightly on their face. ||| {subject}, framed loosely with the whole room visible.',
            '![distance] A close shot of {subject}, the camera right next to them. ||| A distant shot of {subject}, the camera far away from them.',
        ]),
    },
    'texture_tactile': {
        "file": 'htc_texture_tactile.safetensors',
        "neg_label": 'Smooth / Airbrushed',
        "pos_label": 'Tactile / Textured',
        "pairs": "\n".join([
            '{subject}, their skin smooth and airbrushed. ||| {subject}, their skin with natural pores and fine texture.',
            '{subject}, their clothes smooth and flat. ||| {subject}, their clothes with visible weave and creases.',
            'A city street, every surface smooth and glossy. ||| A city street, every surface rough and tactile.',
            'A small kitchen, every surface smooth and glossy. ||| A small kitchen, every surface rough and tactile.',
            'A forest path, every surface smooth and glossy. ||| A forest path, every surface rough and tactile.',
            'A boxing gym, every surface smooth and glossy. ||| A boxing gym, every surface rough and tactile.',
            'A dance studio, every surface smooth and glossy. ||| A dance studio, every surface rough and tactile.',
            'A train platform, every surface smooth and glossy. ||| A train platform, every surface rough and tactile.',
            '![colour] {subject}, in muted colours. ||| {subject}, in vivid colours.',
            '![colour] {subject}, a desaturated colour grade. ||| {subject}, a saturated colour grade.',
            '![colour] {subject} in pale, washed-out colours. ||| {subject} in rich, bold colours.',
            '![contrast] {subject}, in soft low-contrast light. ||| {subject}, in hard high-contrast light.',
            '![contrast] {subject}, lit by flat, even light. ||| {subject}, lit by hard light with deep shadows.',
            '![contrast] {subject} with gentle shadows. ||| {subject} with harsh, dark shadows.',
            '![age] {subject}, in a modern setting. ||| {subject}, in an old historic setting.',
            '![age] {subject}, in the present day. ||| {subject}, a hundred years ago.',
            '![age] {subject} among new, modern things. ||| {subject} among old, antique things.',
            '![motion] {subject}, standing completely still. ||| {subject}, running fast.',
            '![motion] {subject}, their body motionless the whole time. ||| {subject}, their body moving quickly the whole time.',
            '![motion] {subject} in a shot with no movement at all. ||| {subject} in a shot full of fast movement.',
            '![crowd] {subject}, alone in the frame. ||| {subject}, surrounded by a large crowd of people.',
            '![crowd] {subject}, the only person in the scene. ||| {subject}, one of many people filling the scene.',
            '![crowd] {subject} in an empty place. ||| {subject} in a packed, crowded place.',
        ]),
    },
}


def _dials_search_dirs() -> list[str]:
    dirs: list[str] = []
    try:
        import folder_paths  # noqa: PLC0415

        for base in folder_paths.get_folder_paths("loras") or ():
            dirs.append(os.path.join(base, "dials"))
        models_dir = getattr(folder_paths, "models_dir", "")
        if models_dir:
            dirs.append(os.path.join(models_dir, "dials"))
    except Exception:
        pass
    here = os.path.dirname(os.path.abspath(__file__))
    custom_nodes_dir = os.path.dirname(here)
    comfy_dials = os.path.join(custom_nodes_dir, "ComfyUI-Dials", "dials")
    if os.path.isdir(comfy_dials):
        dirs.append(comfy_dials)
    # The dials HTC ships, searched LAST: any dial a user mints (models/loras/dials)
    # or installs keeps winning over the shipped copy of the same name.
    dirs.append(SHIPPED_DIR)
    seen, out = set(), []
    for d in dirs:
        nd = os.path.normcase(os.path.abspath(d))
        if nd not in seen:
            seen.add(nd)
            out.append(d)
    return out


def default_save_dir() -> str:
    dirs = _dials_search_dirs()
    for d in dirs:
        if "ComfyUI-Dials" not in d:
            os.makedirs(d, exist_ok=True)
            return d
    fallback = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dials")
    os.makedirs(fallback, exist_ok=True)
    return fallback


def list_dial_files() -> list[str]:
    """Return sorted relative filenames of available `.safetensors` steering dials."""
    found: dict[str, str] = {}
    for root in _dials_search_dirs():
        if not os.path.isdir(root):
            continue
        for dp, dns, fns in os.walk(root):
            dns[:] = sorted(d for d in dns if not d.startswith(("_", ".")))
            for fn in sorted(fns):
                if not fn.lower().endswith(".safetensors"):
                    continue
                rel = os.path.relpath(os.path.join(dp, fn), root).replace("\\", "/")
                if rel not in found:
                    found[rel] = os.path.join(dp, fn)
    return sorted(found.keys(), key=lambda s: s.lower())


def dial_choices() -> list[str]:
    return [NONE] + list_dial_files()


def resolve_dial_path(name: str) -> str | None:
    clean = str(name or "").strip().replace("\\", "/")
    if not clean or clean == NONE:
        return None
    if os.path.isabs(clean) and os.path.isfile(clean):
        return clean
    for root in _dials_search_dirs():
        cand = os.path.abspath(os.path.join(root, clean))
        try:
            if os.path.commonpath([os.path.abspath(root), cand]) == os.path.abspath(root) and os.path.isfile(cand):
                return cand
        except ValueError:
            continue
    base = os.path.basename(clean).lower()
    for rel in list_dial_files():
        if os.path.basename(rel).lower() == base:
            for root in _dials_search_dirs():
                cand = os.path.abspath(os.path.join(root, rel))
                if os.path.isfile(cand):
                    return cand
    return None


def resolve_axis_dial(axis: str) -> str | None:
    """Resolve the best available `.safetensors` dial for a built-in performance axis."""
    ax = str(axis or "").strip().lower()
    candidates = {
        "motion": ("htc_motion.safetensors", "h3_motion.safetensors"),
        "expression": ("htc_expression.safetensors", "h3_expression.safetensors", "h3_face.safetensors"),
        "energy": ("htc_energy.safetensors", "h3_energy.safetensors"),
        "life": ("htc_life.safetensors", "h3_life.safetensors"),
        "sound": ("htc_sound.safetensors", "h3_sound.safetensors"),
    }.get(ax, ())
    found = [p for p in (resolve_dial_path(c) for c in candidates) if p]
    # A dial the user minted or installed beats the copy HTC ships, whatever its name:
    # with ComfyUI-Dials installed, Motion keeps reading its h3_motion (the user's
    # tested pace, 12-16) rather than the shipped htc_motion.
    shipped = os.path.normcase(os.path.abspath(SHIPPED_DIR))
    own = [p for p in found if os.path.normcase(os.path.dirname(os.path.abspath(p))) != shipped]
    return (own or found or [None])[0]


def load_dial_file(path: str) -> tuple[str, torch.Tensor, str, dict[str, Any]]:
    """Load `(seam, vec_f64_cpu, sha16, metadata)` from a `.safetensors` steering dial."""
    from safetensors import safe_open  # noqa: PLC0415

    ap = os.path.abspath(path)
    st = os.stat(ap)
    ck = (ap, int(st.st_mtime_ns), int(st.st_size))
    with _CACHE_LOCK:
        hit = _DIAL_CACHE.get(ck)
        if hit is not None:
            return hit

    with safe_open(ap, framework="pt", device="cpu") as f:
        meta = dict(f.metadata() or {})
        fam = str(meta.get("model_family") or "").strip().lower()
        if fam and fam not in ("minimax_h3", "h3", "minimax-h3", "minimax h3"):
            raise ValueError(f"{TAG}: dial '{os.path.basename(ap)}' belongs to model family '{fam}', not MiniMax H3.")
        keys = set(f.keys())
        if POST_KEY in keys:
            seam = "post_refiner"
            t = f.get_tensor(POST_KEY)
        elif PRE_KEY in keys:
            seam = "pre_refiner"
            t = f.get_tensor(PRE_KEY)
        elif "dials_shift" in keys:
            seam = "post_refiner"
            t = f.get_tensor("dials_shift")
        elif "delta" in keys:
            seam = "post_refiner"
            t = f.get_tensor("delta")
        else:
            raise ValueError(f"{TAG}: '{os.path.basename(ap)}' has no recognized steering vector key ({sorted(keys)}).")
        vec = t.detach().to(device="cpu", dtype=torch.float64).reshape(-1)
    sha16 = hashlib.sha256(vec.to(dtype=torch.float32).numpy().tobytes()).hexdigest()[:16]
    val = (seam, vec, sha16, meta)
    with _CACHE_LOCK:
        if len(_DIAL_CACHE) > 64:
            _DIAL_CACHE.clear()
        _DIAL_CACHE[ck] = val
    return val


def axis_files() -> dict[str, str | None]:
    """Built-in slider axis -> the dial file it would use (None = that slider does nothing)."""
    return {ax: (os.path.basename(p) if p else None)
            for ax in ("motion", "expression", "energy", "sound")
            for p in (resolve_axis_dial(ax),)}


def dial_catalog_info() -> list[dict[str, Any]]:
    """Lightweight UI list of installed dial files + labels/ranges (supports both HTC and ComfyUI-Dials v2 metadata)."""
    items = []
    for rel in list_dial_files():
        p = resolve_dial_path(rel)
        if not p:
            continue
        try:
            seam, vec, sha16, meta = load_dial_file(p)
            info_raw = meta.get("dial_info")
            dinfo = {}
            if isinstance(info_raw, str) and info_raw.strip():
                try:
                    dinfo = json.loads(info_raw)
                except Exception:
                    dinfo = {}
            pos_blk = dinfo.get("pos") if isinstance(dinfo.get("pos"), dict) else {}
            neg_blk = dinfo.get("neg") if isinstance(dinfo.get("neg"), dict) else {}
            pos_useful = float(pos_blk.get("useful") or dinfo.get("useful") or 1.0)
            pos_over = float(pos_blk.get("overcook") or dinfo.get("overcook") or 1.5)
            neg_useful = float(neg_blk.get("useful") or pos_useful)
            neg_over = float(neg_blk.get("overcook") or pos_over)
            items.append({
                "file": rel,
                "name": str(dinfo.get("name") or meta.get("name") or os.path.splitext(os.path.basename(rel))[0]),
                "seam": seam,
                "dim": int(vec.numel()),
                "sha16": sha16,
                "description": str(dinfo.get("description") or ""),
                "neg_label": str(dinfo.get("neg_label") or dinfo.get("negative") or meta.get("neg_label") or "−"),
                "pos_label": str(dinfo.get("pos_label") or dinfo.get("positive") or meta.get("pos_label") or "+"),
                "useful": pos_useful,
                "overcook": pos_over,
                "neg_useful": neg_useful,
                "neg_overcook": neg_over,
                "evidence": str(dinfo.get("evidence") or ""),
                "kind": str(dinfo.get("kind") or ""),
            })
        except Exception:
            continue
    return items


class _ShiftForwardWrapper:
    """Wraps a submodule's `.forward` method via `ModelPatcher.add_object_patch`
    so the `nn.Module` hierarchy and `named_parameters()` keys stay 100% untouched
    for ComfyUI's `ModelPatcherDynamic` weight staging, backups, and unloading."""

    def __init__(self, inner_forward, shift_f64: torch.Tensor):
        self._inner = inner_forward
        self._shift = shift_f64

    def __call__(self, *args, **kwargs):
        out = self._inner(*args, **kwargs)
        d = self._shift.to(device=out.device, dtype=out.dtype)
        return out + d


class _ConditionProjShift(_ShiftForwardWrapper):
    """Wraps `diffusion_model.condition_proj.forward` to add a pre-refiner bias vector."""


class _TokenRefinerShift(_ShiftForwardWrapper):
    """Wraps `diffusion_model.token_refiner.forward` to add a post-refiner steering vector."""


def _unwrap_module(mod):
    while isinstance(mod, (_ConditionProjShift, _TokenRefinerShift)):
        mod = mod._inner
    return mod


TEXT_TAGS_OPT = "_htc_text_token_tags"


def text_rows_mask(tags, n: int):
    """Bool `[n]`: the text segment's rows that are words (`minimax_token_tags
    == 1`), or None when there are no tags for exactly `n` rows. Tag 0 is a
    Qwen vision pad (a picture's patches, the video modality in the DiT)."""
    if tags is None or not torch.is_tensor(tags):
        return None
    t = tags.reshape(-1)
    if int(t.numel()) != int(n):
        return None
    return t == 1


def _add_text_span(img: torch.Tensor, layout, delta: torch.Tensor, sign: float,
                   tags=None) -> torch.Tensor:
    """Shift the text rows by `delta`, words only when `tags` say which rows are
    words: a dial is a direction in TEXT space, and the vision pads of every
    reference picture sat in the same span and took it too."""
    segs = getattr(layout, "segments", None) if layout is not None else None
    if not segs:
        return img
    out = img.clone()
    d = delta.to(device=out.device, dtype=torch.float32) * float(sign)
    for a, b, kind in segs:
        if kind == "text":
            mask = text_rows_mask(tags, b - a)
            if mask is None:
                out[a:b] = (out[a:b].float() + d).to(dtype=out.dtype)
            else:
                rows = out[a:b]
                mask = mask.to(device=rows.device)
                rows[mask] = (rows[mask].float() + d).to(dtype=out.dtype)
    return out


def _text_tags_wrapper(executor, x, timestep, context, transformer_options, *args, **kwargs):
    """Hand the block hooks this step's text token tags (core keeps them in the
    payload, which block hooks never see)."""
    tags = (kwargs.get("minimax_payload") or {}).get("text_token_tags")
    if tags is not None:
        transformer_options = dict(transformer_options or {})
        transformer_options[TEXT_TAGS_OPT] = tags
    return executor(x, timestep, context, transformer_options, *args, **kwargs)


def step_progress(transformer_options) -> float | None:
    """This call's place in the sampling run, 0 (first step) .. <1, from core's
    `sample_sigmas` + `sigmas`; None when either is missing."""
    to = transformer_options or {}
    ss, cur = to.get("sample_sigmas"), to.get("sigmas")
    if ss is None or cur is None or not torch.is_tensor(ss) or ss.numel() < 2:
        return None
    try:
        c = float(cur.reshape(-1)[0])
        idx = int(torch.argmin((ss.reshape(-1).float().cpu() - c).abs()))
    except Exception:  # noqa: BLE001
        return None
    return idx / float(ss.numel() - 1)


def step_active(transformer_options, fraction: float | None) -> bool:
    """True when a dial gated to the first `fraction` of the steps acts on this call
    (fraction None = every step; unknown progress = act, never silently drop a dial)."""
    if fraction is None:
        return True
    p = step_progress(transformer_options)
    return True if p is None else p < float(fraction) - 1e-6


def _make_block_text_hook(delta_f64: torch.Tensor, sign: float, prev_patch, fraction=None):
    def _hook(args: dict, orig: dict):
        to = args.get("transformer_options") or {}
        lay = args.get("layout") or to.get("minimax_h3_layout")
        if lay is not None and not to.get(DIALS_OFF_OPT) and step_active(to, fraction):
            args = dict(args)
            args["img"] = _add_text_span(args["img"], lay, delta_f64, sign,
                                         tags=to.get(TEXT_TAGS_OPT))
        if prev_patch is not None:
            return prev_patch(args, orig)
        return orig["original_block"](args)
    return _hook


_PROTECT_LOGGED: list = [None]


def _protect_log(to, msg):
    """Print `msg` once per sampling run (keyed on the run's sigma schedule)."""
    ss = to.get("sample_sigmas")
    key = (id(ss), msg)
    if _PROTECT_LOGGED[0] != key:
        _PROTECT_LOGGED[0] = key
        print(f"[{TAG}] {msg}", flush=True)


def _audio_protect_wrapper(executor, x, t, c_concat, c_crossattn, control, transformer_options, **kwargs):
    """Audio protect: on the steps a dial acts, run the model twice on the same latent,
    with the dial and without it, and keep the dialled PICTURE with the undialled SOUND.
    The sound stream still attends to the dialled picture inside the dialled pass, but
    the sound the sampler takes comes from the clean pass. Only HTC's block-hook dials
    switch off (DIALS_OFF_OPT); every other patch runs in both passes."""
    to = transformer_options or {}
    # H3 does not get latent_shapes as a cond: the sampler sets it on the model
    # (BaseModel.latent_shapes), which is the executor's class_obj here.
    shapes = kwargs.get("latent_shapes") or getattr(getattr(executor, "class_obj", None), "latent_shapes", None)
    if PROTECT_OPT in to and not to.get(DIALS_OFF_OPT) and (not shapes or len(shapes) < 2):
        _protect_log(to, "audio protect SKIPPED: this model has no separate sound stream")
    if (PROTECT_OPT not in to or to.get(DIALS_OFF_OPT) or not shapes or len(shapes) < 2
            or not step_active(to, to.get(PROTECT_OPT))):
        return executor(x, t, c_concat, c_crossattn, control, transformer_options, **kwargs)
    _protect_log(to, "audio protect on: picture from the dialled pass, sound from the plain pass")
    import comfy.utils as _cu  # noqa: PLC0415
    dialled = executor(x, t, c_concat, c_crossattn, control, transformer_options, **kwargs)
    clean_to = dict(to)
    clean_to[DIALS_OFF_OPT] = True
    clean = executor(x, t, c_concat, c_crossattn, control, clean_to, **kwargs)
    streams = list(_cu.unpack_latents(dialled, shapes))
    streams[1] = _cu.unpack_latents(clean, shapes)[1]
    return _cu.pack_latents(streams)[0]


def apply_steering_dials(
    model,
    specs: list[tuple[Any, ...]],
    *,
    scope: str = SCOPE_MODES[0],
    steps: str = STEP_MODES[0],
    audio_protect: bool = False,
) -> tuple[Any, str]:
    """Clone `model` with stacked steering dials (and optional post-refiner `!`/Rack holds) applied cleanly.

    `specs`: list of `(display_name, file_path, strength)` or `(display_name, file_path, strength, is_hold)`.
    Returns `(patched_model, summary_str)`.
    """
    clean_specs: list[tuple[str, str, float, bool]] = []
    for item in (specs or ()):
        if len(item) >= 4:
            nm, fp, s, is_hold = item[0], item[1], float(item[2]), bool(item[3])
        else:
            nm, fp, s, is_hold = item[0], item[1], float(item[2]), False
        if fp and (is_hold or abs(s) >= 1e-5):
            clean_specs.append((str(nm), str(fp), 0.0 if is_hold else s, is_hold))

    base_to = (getattr(model, "model_options", None) or {}).get("transformer_options") or {}
    prev_raw = [
        (it[0], it[1], float(it[2]), bool(it[3]) if len(it) >= 4 else False)
        for it in (base_to.get(RAW_OPT_KEY) or ())
    ]
    combined_raw = prev_raw + clean_specs
    if not combined_raw:
        return model, "no active steering dials"

    post_terms: list[tuple[str, torch.Tensor]] = []
    pre_terms: list[tuple[str, torch.Tensor]] = []
    hold_vecs: list[torch.Tensor] = []
    fp_records: list[tuple[Any, ...]] = []
    labels: list[str] = []

    use_early = str(scope or "").startswith("blocks_0_24")
    fraction = _STEP_FRACTION.get(str(steps or ""))
    protect = bool(audio_protect)
    if use_early or fraction is not None or protect:
        # blocks_0_24 is a pair of `double_block` patches; core calls a replaced block
        # with `attention=`, which an old KJNodes block forward cannot take.
        try:
            from .sparse_attn import block_forward_takes_attention as _bfta  # noqa: PLC0415
        except ImportError:
            from sparse_attn import block_forward_takes_attention as _bfta  # noqa: PLC0415
        if not _bfta(model):
            print(f"[{TAG}] scope blocks_0_24 / early steps need a newer ComfyUI-KJNodes (its patched H3 "
                  "block forward has no `attention` argument); using all_blocks on every step.", flush=True)
            use_early = False
            fraction = None
            protect = False
    scope_tag = ("blocks_0_24" if use_early else "all_blocks") + (
        "" if fraction is None else f", first {fraction:.0%} of steps") + (
        ", audio protect" if protect else "")

    for nm, fp, strength, is_hold in combined_raw:
        seam, vec, sha16, _meta = load_dial_file(fp)
        if is_hold:
            if seam == "post_refiner":
                hold_vecs.append(vec)
                fp_records.append((os.path.basename(fp), sha16, "HOLD", scope_tag))
                labels.append(f"{nm}:HOLD")
            else:
                labels.append(f"{nm}:HOLD(skip-pre)")
            continue
        scaled = vec * float(strength)
        if seam == "pre_refiner":
            pre_terms.append((sha16, scaled))
        else:
            post_terms.append((sha16, scaled))
        fp_records.append((os.path.basename(fp), sha16, round(float(strength), 4), scope_tag))
        labels.append(f"{nm}:{strength:+.2f}")

    if not pre_terms and not post_terms:
        return model, f"[{scope_tag}] " + (", ".join(labels) if labels else "no active steering dials")

    # Sum in deterministic sorted order (float64) so row order never shifts output
    pre_sum = sum((v for _, v in sorted(pre_terms, key=lambda it: it[0])), torch.zeros_like(pre_terms[0][1])) if pre_terms else None
    post_sum = sum((v for _, v in sorted(post_terms, key=lambda it: it[0])), torch.zeros_like(post_terms[0][1])) if post_terms else None

    if post_sum is not None and hold_vecs:
        h_valid = [hv for hv in hold_vecs if int(hv.numel()) == int(post_sum.numel()) and float(hv.norm().item()) > 1e-6]
        if h_valid:
            hmat = torch.stack(h_valid, dim=1)
            uh, sh, _ = torch.linalg.svd(hmat, full_matrices=False)
            if sh.numel() > 0 and float(sh[0].item()) > 1e-8:
                qh = uh[:, sh > (float(sh[0].item()) * 1e-5)]
                post_sum = post_sum - qh @ (qh.T @ post_sum)

    m = model.clone()
    to = m.model_options.setdefault("transformer_options", {})
    to[RAW_OPT_KEY] = combined_raw
    to[OPT_KEY] = tuple(fp_records)
    to[CFG_OPT_KEY] = (str(scope or SCOPE_MODES[0]), str(steps or STEP_MODES[0]), bool(audio_protect))
    to.pop(PROTECT_OPT, None)

    dm = getattr(getattr(m, "model", None), "diffusion_model", None)
    if dm is None:
        return m, ", ".join(labels)

    hidden_dim = int(getattr(dm, "hidden_size", 5376))

    if pre_sum is not None:
        if int(pre_sum.numel()) != hidden_dim:
            raise ValueError(f"{TAG}: pre-refiner dial dim {int(pre_sum.numel())} != model hidden_size {hidden_dim}")
        orig_cp_fwd = _unwrap_module(m.get_model_object("diffusion_model.condition_proj.forward"))
        m.add_object_patch("diffusion_model.condition_proj.forward", _ConditionProjShift(orig_cp_fwd, pre_sum))

    if post_sum is not None:
        if int(post_sum.numel()) != hidden_dim:
            raise ValueError(f"{TAG}: dial dim {int(post_sum.numel())} != model hidden_size {hidden_dim}")
        n_blocks = len(getattr(dm, "blocks", ()) or ())
        if (use_early or fraction is not None or protect) and n_blocks > 25:
            # Strip any previous steering hooks if stacking multiple HTCSteeringDials nodes
            dit_rep = dict((to.get("patches_replace") or {}).get("dit") or {})
            prev0 = dit_rep.get(("double_block", 0))
            prev25 = dit_rep.get(("double_block", 25))
            if getattr(prev0, "_htc_steering_inner", None) is not None:
                prev0 = prev0._htc_steering_inner
            if getattr(prev25, "_htc_steering_inner", None) is not None:
                prev25 = prev25._htc_steering_inner
            # The refined prompt is cached across steps, so a step-gated dial cannot sit on
            # token_refiner: it rides the text rows from block 0 instead (all_blocks: never
            # taken back; blocks_0_24: taken back at block 25), gated per call.
            h0 = _make_block_text_hook(post_sum, +1.0, prev0, fraction)
            h0._htc_steering_inner = prev0  # type: ignore[attr-defined]
            m.set_model_patch_replace(h0, "dit", "double_block", 0)
            if use_early:
                h25 = _make_block_text_hook(post_sum, -1.0, prev25, fraction)
                h25._htc_steering_inner = prev25  # type: ignore[attr-defined]
                m.set_model_patch_replace(h25, "dit", "double_block", 25)
            elif prev25 is not None:
                m.set_model_patch_replace(prev25, "dit", "double_block", 25)
            # set_model_patch_replace swaps in a COPY of transformer_options: the `to` taken
            # above is stale from here on (12-20: the protect flag landed in the orphan, live
            # protect never ran). Re-read the live dict before writing anything else.
            to = m.model_options.setdefault("transformer_options", {})
            if not use_early and prev25 is None:
                # a stacked earlier blocks_0_24 node's take-back hook: nothing under it
                ((to.get("patches_replace") or {}).get("dit") or {}).pop(("double_block", 25), None)
            if hasattr(m, "add_wrapper_with_key"):
                import comfy.patcher_extension as _pe  # noqa: PLC0415
                m.add_wrapper_with_key(_pe.WrappersMP.DIFFUSION_MODEL,
                                       "htc_steering_text_tags", _text_tags_wrapper)
                if protect:
                    # one wrapper per model: a stacked second dials node re-uses it
                    m.remove_wrappers_with_key(_pe.WrappersMP.APPLY_MODEL, PROTECT_WRAPPER_KEY)
                    m.add_wrapper_with_key(_pe.WrappersMP.APPLY_MODEL, PROTECT_WRAPPER_KEY,
                                           _audio_protect_wrapper)
                    to[PROTECT_OPT] = fraction
            orig_tr_fwd = _unwrap_module(m.get_model_object("diffusion_model.token_refiner.forward"))
            m.add_object_patch("diffusion_model.token_refiner.forward", orig_tr_fwd)
        else:
            orig_tr_fwd = _unwrap_module(m.get_model_object("diffusion_model.token_refiner.forward"))
            m.add_object_patch("diffusion_model.token_refiner.forward", _TokenRefinerShift(orig_tr_fwd, post_sum))

    return m, f"[{scope_tag}] " + ", ".join(labels)


def strip_steering(model):
    """A clone of `model` with every HTC steering dial taken off (LoRAs, attention
    patches and anything else untouched). A model without dials comes back as is."""
    to = (getattr(model, "model_options", None) or {}).get("transformer_options") or {}
    if not to.get(RAW_OPT_KEY) and not to.get(OPT_KEY):
        return model
    m = model.clone()
    to = m.model_options.setdefault("transformer_options", {})
    for k in (RAW_OPT_KEY, OPT_KEY, CFG_OPT_KEY, PROTECT_OPT):
        to.pop(k, None)
    if hasattr(m, "remove_wrappers_with_key"):
        import comfy.patcher_extension as _pe  # noqa: PLC0415
        m.remove_wrappers_with_key(_pe.WrappersMP.APPLY_MODEL, PROTECT_WRAPPER_KEY)
    for name in ("diffusion_model.condition_proj.forward", "diffusion_model.token_refiner.forward"):
        try:
            cur = m.get_model_object(name)
        except AttributeError:
            continue
        plain = _unwrap_module(cur)
        if plain is not cur:
            m.add_object_patch(name, plain)
    dit = (to.get("patches_replace") or {}).get("dit")
    if dit:
        for key in (("double_block", 0), ("double_block", 25)):
            hook = dit.get(key)
            if hook is None or not hasattr(hook, "_htc_steering_inner"):
                continue
            inner = hook._htc_steering_inner
            if inner is None:
                dit.pop(key, None)
            else:
                dit[key] = inner
    return m


HOP_STEPS = {"early": STEP_MODES[1], "early50": STEP_MODES[1], "early_50": STEP_MODES[1],
             "early33": STEP_MODES[2], "early_33": STEP_MODES[2], "all": STEP_MODES[0]}
_HOP_AXES = ("motion", "expression", "energy", "sound", "life")


def resolve_hop_dial(name: str) -> str | None:
    """A per-hop tag name -> dial file. Axis names use the slider's own file; otherwise
    an exact file name, `htc_<name>`, then the one dial whose name starts with it
    (`sakuga` -> htc_sakuga_fx, `impact` -> htc_impact_contrast)."""
    nm = str(name or "").strip().lower().replace(" ", "_")
    if not nm:
        return None
    if nm in _HOP_AXES:
        return resolve_axis_dial(nm)
    stem = nm[:-12] if nm.endswith(".safetensors") else nm
    for cand in (stem, "htc_" + stem):
        p = resolve_dial_path(cand + ".safetensors")
        if p:
            return p
    pool = sorted({os.path.basename(f) for f in list_dial_files()})
    for pre in ("htc_" + stem, stem):
        hits = [f for f in pool if f.lower().startswith(pre)]
        if hits:
            # an installed dial beats HTC's shipped copy of the same name
            paths = [p for p in (resolve_dial_path(h) for h in hits) if p]
            if paths:
                return paths[0]
    return None


def apply_hop_dials(model, hop_dials: dict) -> tuple[Any, str]:
    """The model for one hop: its `[dials: ...]` tag REPLACES the node's dials.
    `hop_dials` = plan.parse_dials_tag output. Scope comes from the dials node (or
    blocks_0_24); steps from the tag, else the node's."""
    to = (getattr(model, "model_options", None) or {}).get("transformer_options") or {}
    cfg = tuple(to.get(CFG_OPT_KEY) or (SCOPE_MODES[0], STEP_MODES[0]))
    node_scope, node_steps = cfg[0], cfg[1]
    node_protect = bool(cfg[2]) if len(cfg) > 2 else False
    base = strip_steering(model)
    if hop_dials.get("off"):
        return base, "dials off (neutral)"
    specs, missing = [], []
    for nm, strength in hop_dials.get("specs") or ():
        p = resolve_hop_dial(nm)
        if p is None:
            missing.append(nm)
            continue
        specs.append((nm, p, float(strength)))
    for nm in missing:
        print(f"[{TAG}] hop dial '{nm}' SKIPPED: no dial file matches (mint it, or check the name)", flush=True)
    steps = HOP_STEPS.get(str(hop_dials.get("steps") or ""), node_steps)
    m, summary = apply_steering_dials(base, specs, scope=node_scope, steps=steps,
                                      audio_protect=node_protect)
    if missing:
        summary += "; SKIPPED " + ", ".join(missing)
    return m, summary


_SET_LINE_RX = re.compile(r"([+-])\s*(\d+(?:\.\d+)?)?\s+(.+)")
_WEIGHTED_SPAN_RX = re.compile(r"\(([^():]+):\s*(-?\d+(?:\.\d+)?)\)")


def _weighted_terms(text: str) -> list[tuple[str, float]]:
    """Expand `(words:w)` spans inside one prompt side into `[(prompt, coeff)]`."""
    spans = list(_WEIGHTED_SPAN_RX.finditer(text))
    if not spans:
        return [(text, 1.0)]

    def _keep(idx: int | None) -> str:
        out, pos = [], 0
        for j, m in enumerate(spans):
            out.append(text[pos:m.start()])
            out.append(m.group(1) if j == idx else "")
            pos = m.end()
        out.append(text[pos:])
        return re.sub(r" ([,.;:!?])", r"\1", re.sub(r"\s+", " ", "".join(out))).strip()

    weights = [float(m.group(2)) for m in spans]
    terms = [(_keep(None), 1.0 - sum(weights))] + [(_keep(i), w) for i, w in enumerate(weights)]
    return [(t, c) for t, c in terms if t and abs(c) > 1e-9]


def _side_terms(side) -> list[tuple[str, float]]:
    if isinstance(side, str):
        return _weighted_terms(side)
    return [(t, float(w) * float(c)) for text, w in side for t, c in _weighted_terms(text)]


def _parse_dial_pairs(pairs_text: str) -> tuple[list[tuple[Any, Any, float]], dict[str, list[tuple[str, str]]]]:
    """Parse `A ||| B [:: weight]`, `![group] A ||| B`, `+w/-w` prompt sets, and `{subject}` expansion."""
    main_pairs: list[tuple[Any, Any, float]] = []
    hold_groups: dict[str, list[tuple[str, str]]] = {}
    set_members: list[tuple[float, str]] = []

    for raw_ln in str(pairs_text or "").splitlines():
        ln = raw_ln.strip()
        if not ln or ln.startswith("#"):
            continue
        if "|||" not in ln:
            ms = _SET_LINE_RX.fullmatch(ln)
            if ms:
                w_set = float(ms.group(2) or 1.0)
                if w_set > 0:
                    set_members.append((w_set if ms.group(1) == "+" else -w_set, ms.group(3).strip()))
            continue
        is_hold = ln.startswith("!")
        group = ""
        if is_hold:
            ln = ln.lstrip("!").strip()
            if ln.startswith("[") and "]" in ln:
                group, ln = ln[1:].split("]", 1)
                group, ln = group.strip(), ln.strip()
        if "|||" not in ln:
            continue
        weight = 1.0
        if not is_hold and "::" in ln:
            body, w_str = ln.rsplit("::", 1)
            try:
                weight = float(w_str.strip())
                ln = body.strip()
            except ValueError:
                pass
        a, b = (part.strip() for part in ln.split("|||", 1))
        if not a or not b:
            continue
        if "{subject}" in a or "{subject}" in b:
            for subj in BUILTIN_DIAL_SUBJECTS:
                ea = a.replace("{subject}", subj)
                eb = b.replace("{subject}", subj)
                if is_hold:
                    hold_groups.setdefault(group, []).append((ea, eb))
                else:
                    main_pairs.append((ea, eb, weight))
        else:
            if is_hold:
                hold_groups.setdefault(group, []).append((a, b))
            else:
                main_pairs.append((a, b, weight))

    if set_members:
        neg_m = [(-w, t) for w, t in set_members if w < 0]
        pos_m = [(w, t) for w, t in set_members if w > 0]
        if neg_m and pos_m:
            has_subj = any("{subject}" in t for _, t in neg_m + pos_m)
            subjs = BUILTIN_DIAL_SUBJECTS if has_subj else (None,)
            neg_sum = sum(w for w, _ in neg_m) or 1.0
            pos_sum = sum(w for w, _ in pos_m) or 1.0
            for subj in subjs:
                side_n = [(t.replace("{subject}", subj) if subj else t, w / neg_sum) for w, t in neg_m]
                side_p = [(t.replace("{subject}", subj) if subj else t, w / pos_sum) for w, t in pos_m]
                main_pairs.append((side_n, side_p, 1.0))

    return main_pairs, hold_groups


def _expand_pair_lines(pairs_text: str) -> tuple[list[tuple[Any, Any, float]], list[tuple[str, str]]]:
    """Legacy wrapper returning `(main_pairs, flat_hold_pairs)`."""
    main_pairs, hold_groups = _parse_dial_pairs(pairs_text)
    flat_holds = [pair for plist in hold_groups.values() for pair in plist]
    return main_pairs, flat_holds


def _encode_prompt_mean(clip, dm, text: str) -> torch.Tensor:
    """Encode prompt -> H3 refined token mean `[hidden]` in float64."""
    tokens = clip.tokenize(text)
    cond = clip.encode_from_tokens_scheduled(tokens)
    qwen_states = cond[0][0]
    import comfy.model_management as mm  # noqa: PLC0415
    dev = mm.get_torch_device()   # compute device (weights may live on the CPU under dynamic VRAM)
    dt = getattr(dm, "dtype", None) or qwen_states.dtype
    with torch.no_grad():
        refined = dm.preprocess_text_embeds(qwen_states.to(device=dev, dtype=dt))
        mean_vec = refined[0].float().mean(dim=0).to(device="cpu", dtype=torch.float64)
    return mean_vec


def synthesize_dial_file(
    *,
    clip,
    model,
    dial_name: str,
    pairs_text: str,
    neg_label: str = "−",
    pos_label: str = "+",
    debias: bool = True,
) -> tuple[str, dict[str, Any]]:
    """Compute a clean-room post-refiner steering vector from prompt pairs/sets/holds & save `.safetensors`."""
    from safetensors.torch import save_file  # noqa: PLC0415
    import comfy.model_management as mm  # noqa: PLC0415

    main_pairs, hold_groups = _parse_dial_pairs(pairs_text)
    if not main_pairs:
        raise ValueError(f"{TAG}: need at least one valid `A ||| B` prompt pair or `+`/`-` prompt set.")

    clean_stem = _SAFE_FILE_RE.sub("_", os.path.splitext(os.path.basename(str(dial_name or "custom_dial")))[0]).strip("_")
    if not clean_stem:
        clean_stem = "custom_dial"
    out_dir = default_save_dir()
    out_path = os.path.join(out_dir, clean_stem + ".safetensors")

    dm = getattr(getattr(model, "model", None), "diffusion_model", None)
    if dm is None or not hasattr(dm, "preprocess_text_embeds"):
        raise ValueError(f"{TAG}: MODEL must be a MiniMax H3 diffusion model.")

    # Pre-encode all unique prompts through Qwen/CLIP before loading the DiT onto GPU
    nuisance_expanded: list[tuple[str, str]] = []
    if debias:
        for na, nb in BUILTIN_NUISANCE_PAIRS:
            nuisance_expanded.append((
                na.replace("{subject}", BUILTIN_DIAL_SUBJECTS[0]),
                nb.replace("{subject}", BUILTIN_DIAL_SUBJECTS[0]),
            ))

    all_texts: list[str] = []
    for a, b, _ in main_pairs:
        for t, _ in _side_terms(a) + _side_terms(b):
            all_texts.append(t)
    for na, nb in nuisance_expanded:
        all_texts.extend((na, nb))
    for plist in hold_groups.values():
        for ha, hb in plist:
            all_texts.extend((ha, hb))
    unique_texts = list(dict.fromkeys(all_texts))

    mm.load_models_gpu([clip.patcher])
    raw_states = {t: clip.encode_from_tokens_scheduled(clip.tokenize(t))[0][0] for t in unique_texts}

    mm.load_models_gpu([model])
    # The compute device, not the weights' home: under dynamic VRAM loading the
    # parameters stay on the CPU and are cast per op, so a parameter's device sent
    # the text states to the CPU and the int8 attention kernel (CUDA only) refused
    # them ("q, k, and v must be on the same CUDA device", 12-16 dial mint).
    dev = mm.get_torch_device()
    dt = getattr(dm, "dtype", None)
    mean_cache: dict[str, torch.Tensor] = {}
    with torch.no_grad():
        for t, qs in raw_states.items():
            eff_dt = dt or qs.dtype
            refined = dm.preprocess_text_embeds(qs.to(device=dev, dtype=eff_dt))
            mean_cache[t] = refined[0].float().mean(dim=0).to(device="cpu", dtype=torch.float64)

    def _side_vec(side) -> torch.Tensor:
        terms = _side_terms(side)
        acc = torch.zeros_like(next(iter(mean_cache.values())))
        for txt, coeff in terms:
            acc = acc + mean_cache[txt] * float(coeff)
        return acc

    diffs: list[torch.Tensor] = []
    weights: list[float] = []
    for a, b, w in main_pairs:
        diffs.append(_side_vec(b) - _side_vec(a))
        weights.append(float(w))

    w_sum = sum(abs(w) for w in weights) or 1.0
    raw_vec = sum(d * (w / w_sum) for d, w in zip(diffs, weights))

    # Pair agreement cosine
    raw_norm = float(raw_vec.norm().item()) or 1.0
    cos_vals = [float(torch.dot(d, raw_vec).item() / ((float(d.norm().item()) or 1.0) * raw_norm)) for d in diffs]
    pair_agree = sum(cos_vals) / max(1, len(cos_vals))

    # Collect nuisance + per-group ! hold mean directions and orthogonalize via QR
    nuis_vecs: list[torch.Tensor] = [mean_cache[nb] - mean_cache[na] for na, nb in nuisance_expanded]
    for g_pairs in hold_groups.values():
        if g_pairs:
            g_diffs = torch.stack([mean_cache[hb] - mean_cache[ha] for ha, hb in g_pairs])
            nuis_vecs.append(g_diffs.mean(dim=0))

    vec = raw_vec.clone()
    debias_frac = 0.0
    if nuis_vecs:
        mat = torch.stack([v for v in nuis_vecs if float(v.norm().item()) > 1e-6], dim=1)
        if mat.numel() > 0 and mat.shape[1] > 0:
            u, s_vals, _ = torch.linalg.svd(mat, full_matrices=False)
            if s_vals.numel() > 0 and float(s_vals[0].item()) > 1e-8:
                q = u[:, s_vals > (float(s_vals[0].item()) * 1e-5)]
                proj = q @ (q.T @ vec)
                before_sq = float(torch.dot(vec, vec).item()) or 1.0
                vec = vec - proj
                after_sq = float(torch.dot(vec, vec).item())
                debias_frac = max(0.0, 1.0 - (after_sq / before_sq))

    n_holds = sum(len(v) for v in hold_groups.values())
    neg_s = str(neg_label or "−")
    pos_s = str(pos_label or "+")
    meta = {
        "format": "HTC-SteeringDial v1",
        "model_family": "MiniMax H3",
        "name": clean_stem,
        "inject": "post_refiner (hook)",
        "n_pairs": str(len(main_pairs)),
        "pair_agreement_cos": f"{pair_agree:.3f}",
        "debias_removed": f"{debias_frac:.3f}",
        "dial_info": json.dumps({
            "version": 2,
            "name": clean_stem,
            "description": f"{neg_s} ↔ {pos_s} ({len(main_pairs)} pairs)",
            "negative": neg_s[:60],
            "positive": pos_s[:60],
            "neg_label": neg_s,
            "pos_label": pos_s,
            "useful": 1.0,
            "overcook": 1.5,
            "neg": {"useful": 1.0, "overcook": 1.5},
            "pos": {"useful": 1.0, "overcook": 1.5},
            "evidence": "creator",
            "pipeline": "MiniMax H3",
        }),
    }
    tmp_path = out_path + ".tmp"
    save_file({POST_KEY: vec.to(dtype=torch.bfloat16).contiguous()}, tmp_path, metadata=meta)
    os.replace(tmp_path, out_path)
    with _CACHE_LOCK:
        _DIAL_CACHE.clear()
    return out_path, {
        "path": out_path,
        "file": os.path.basename(out_path),
        "n_pairs": len(main_pairs),
        "n_holds": n_holds,
        "pair_agreement": round(pair_agree, 3),
        "debias_removed": round(debias_frac, 3),
    }


def _parse_rack_json(raw: str) -> list[tuple[str, str, float, bool]]:
    if not raw or not str(raw).strip():
        return []
    try:
        rows = json.loads(str(raw))
    except Exception:
        return []
    if not isinstance(rows, list):
        return []
    any_solo = any(isinstance(r, dict) and r.get("on", True) and r.get("solo") for r in rows)
    out: list[tuple[str, str, float, bool]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        if not r.get("on", True):
            continue
        if any_solo and not r.get("solo"):
            continue
        fn = str(r.get("file") or r.get("dial") or "").strip()
        is_hold = bool(r.get("hold", False))
        try:
            s = float(r.get("strength") or 0.0)
        except (TypeError, ValueError):
            s = 0.0
        if not fn or fn == NONE or (not is_hold and abs(s) < 1e-5):
            continue
        p = resolve_dial_path(fn)
        if p:
            out.append((os.path.splitext(os.path.basename(fn))[0], p, s, is_hold))
        else:
            print(f"[{TAG}] rack dial '{fn}' {s:+.2f} SKIPPED: file not found", flush=True)
    return out


class _HTCSteeringDialsImpl:
    """Apply signed steering dial vectors to MiniMax H3 (`Motion / Expr / Energy + Rack`)."""


    def apply(
        self,
        model,
        motion: float = 0.0,
        expression: float = 0.0,
        energy: float = 0.0,
        mood_dial: str = NONE,
        mood_strength: float = 0.0,
        scope: str = SCOPE_MODES[0],
        clip=None,
        rack_json: str = "[]",
        sound: float = 0.0,
        dial_steps: str = STEP_MODES[0],
        audio_protect: bool = False,
    ):
        specs: list[tuple[Any, ...]] = []
        notes: list[str] = []

        for ax, val in (("motion", motion), ("expression", expression), ("energy", energy), ("sound", sound)):
            s = float(val or 0.0)
            if abs(s) < 1e-5:
                continue
            p = resolve_axis_dial(ax)
            if p is None and clip is not None and ax in BUILTIN_DIAL_RECIPES:
                rec = BUILTIN_DIAL_RECIPES[ax]
                try:
                    p, _ = synthesize_dial_file(
                        clip=clip, model=model,
                        dial_name=rec["file"],
                        pairs_text=rec["pairs"],
                        neg_label=rec["neg_label"],
                        pos_label=rec["pos_label"],
                    )
                    notes.append(f"synthesized {os.path.basename(p)}")
                except Exception as exc:
                    notes.append(f"{ax} synth skipped ({exc})")
                    p = None
            if p is not None:
                specs.append((ax, p, s, False))
            else:
                # Loud: a slider that moves and does nothing is worse than no slider
                # (12-16: Expression +1, Energy +1, Sound -0.5 all skipped silently).
                msg = (f"{ax} {s:+.2f} SKIPPED: no htc_{ax}.safetensors found "
                       f"(wire CLIP into this node once, or mint it with HTC Make Steering Dial)")
                print(f"[{TAG}] {msg}", flush=True)
                notes.append(msg)

        if mood_dial and mood_dial != NONE and abs(float(mood_strength or 0.0)) >= 1e-5:
            mp = resolve_dial_path(mood_dial)
            if mp:
                specs.append((os.path.splitext(os.path.basename(mood_dial))[0], mp, float(mood_strength), False))
            else:
                msg = f"extra dial '{mood_dial}' SKIPPED: file not found"
                print(f"[{TAG}] {msg}", flush=True)
                notes.append(msg)

        specs.extend(_parse_rack_json(rack_json))
        patched, summary = apply_steering_dials(model, specs, scope=scope, steps=dial_steps,
                                                audio_protect=audio_protect)
        if specs:
            print(f"[{TAG}] {summary}", flush=True)
        if notes:
            summary = "; ".join(notes) + " | " + summary
        return (patched, summary)


class HTCSteeringDials(io.ComfyNode, _HTCSteeringDialsImpl):
    """V3 schema for HTCSteeringDials; the implementation lives in _HTCSteeringDialsImpl.

    Also inherits _HTCSteeringDialsImpl so existing callers of the V1 API (HTCSteeringDials().apply(...),
    HTCSteeringDials.<helper>) keep working; core sees only the V3 hooks below."""

    @classmethod
    def define_schema(cls):
        choices = dial_choices()
        return io.Schema(
            node_id='HTCSteeringDials',
            display_name='HTC Steering Dials (H3)',
            category="Hand Tie Clips",
            description="Clean-room MIT steering dials for MiniMax H3. Steers Motion, Expression, "
                "Energy, and Mood vectors directly in H3's prompt space with float64 order-independent "
                "addition and optional Blocks 0-24 voice-safe protection.",
            inputs=[
                io.Model.Input(
                    'model',
                    tooltip="MiniMax-H3 model to steer in prompt space (chains cleanly before or after HTCTokenLoRA / HTCSparseAttention).",
                ),
                io.Float.Input(
                    'motion',
                    default=0.0,
                    min=-2.5,
                    max=2.5,
                    step=0.05,
                    tooltip="Motion energy steering (-2 calmer/held <-> +2 dynamic action). Uses htc_motion or h3_motion dial; auto-synthesizes if CLIP is wired.",
                ),
                io.Float.Input(
                    'expression',
                    default=0.0,
                    min=-2.5,
                    max=2.5,
                    step=0.05,
                    tooltip="Facial expression steering (-2 stoic/restrained <-> +2 vivid/expressive). Auto-synthesizes htc_expression.safetensors if CLIP is wired.",
                ),
                io.Float.Input(
                    'energy',
                    default=0.0,
                    min=-2.5,
                    max=2.5,
                    step=0.05,
                    tooltip="Vocal & dramatic intensity steering (-2 soft/hushed <-> +2 high-energy delivery). Auto-synthesizes htc_energy.safetensors if CLIP is wired.",
                ),
                io.Combo.Input(
                    'mood_dial',
                    options=choices,
                    default=NONE,
                    tooltip="Optional custom .safetensors dial vector from models/loras/dials/ (e.g. a dial created by HTC Make Steering Dial).",
                ),
                io.Float.Input(
                    'mood_strength',
                    default=0.0,
                    min=-2.5,
                    max=2.5,
                    step=0.05,
                    tooltip="Signed strength for mood_dial (-2.5 pushes toward A side, +2.5 pushes toward B side; 0 = off).",
                ),
                io.Combo.Input(
                    'scope',
                    options=list(SCOPE_MODES),
                    default=SCOPE_MODES[0],
                    tooltip="Where the steering vector applies in H3's 50 DiT blocks: "
                        "blocks_0_24 (voice safe) steers early composition/motion blocks and leaves blocks 25-49 untouched for clean voice & skin; "
                        "all_blocks shifts the refined prompt once across the whole stack.",
                ),
                io.Clip.Input(
                    'clip',
                    optional=True,
                    tooltip="Optional H3 CLIP (Qwen3-VL). Only needed once to auto-mint missing built-in Motion/Expression/Energy/Sound .safetensors dials.",
                ),
                io.String.Input(
                    'rack_json',
                    optional=True,
                    default="[]",
                    multiline=False,
                    tooltip="JSON list of extra stacked dial rows managed by the node's Dial Rack & Map panel (supports 'hold': true QR projection).",
                ),
                io.Float.Input(
                    'sound',
                    optional=True,
                    default=0.0,
                    min=-2.5,
                    max=2.5,
                    step=0.05,
                    tooltip="Acoustic & foley richness steering (-2.5 hushed quiet air <-> +2.5 vivid crisp foley). Auto-synthesizes htc_sound.safetensors if CLIP is wired; pair with All-50 scope and prompt overall_soundscape for strongest audio shift.",
                ),
                io.Combo.Input(
                    'dial_steps',
                    options=list(STEP_MODES),
                    default=STEP_MODES[0],
                    optional=True,
                    tooltip="When in sampling the dials act. all = every step. early 50% = only the first half "
                        "of the steps, where H3 decides motion, layout and camera: keeps the pace and energy a "
                        "dial buys while the plain prompt finishes detail, particles, lips and sound (stacked "
                        "dials otherwise thin the sound and drift off the shot list). early 33% = lighter still.",
                ),
                io.Boolean.Input(
                    'audio_protect',
                    default=False,
                    optional=True,
                    tooltip="Keep the dials off the generated sound: on the steps a dial acts, H3 runs twice "
                        "(with and without the dials) and the sound comes from the plain pass, the picture from "
                        "the dialled one. Costs one extra model call on every dialled step: about 2x sampling time "
                        "with dial_steps 'all' (measured 118 s vs 62 s), about 1.5x with 'early 50%'. "
                        "Sound still hears the dialled picture, so a little change remains (market test: "
                        "camera dial bass +11.6 dB -> +4.9 dB).",
                ),
            ],
            outputs=[
                io.Model.Output(display_name='model'),
                io.String.Output(display_name='info'),
            ],
        )

    @classmethod
    def execute(cls, **kwargs):
        result = _HTCSteeringDialsImpl().apply(**kwargs)
        if isinstance(result, dict):
            return io.NodeOutput.from_dict(result)
        return io.NodeOutput(*result) if result is not None else io.NodeOutput()


class _HTCMakeSteeringDialImpl:
    """Clean-room MIT prompt-pair steering vector builder (`models/loras/dials/*.safetensors`)."""


    def build(
        self,
        clip,
        model,
        recipe: str = "custom",
        dial_name: str = "htc_expression",
        neg_label: str = "−",
        pos_label: str = "+",
        pairs_text: str = "",
        debias: bool = True,
    ):
        rec = BUILTIN_DIAL_RECIPES.get(str(recipe or "").strip().lower())
        # The recipe wins unless pairs_text was edited away from EVERY built-in text:
        # the widget defaults to the expression pairs, so `recipe=motion` with the
        # default text used to mint an expression vector (under a motion name).
        builtin_pairs = {r["pairs"].strip() for r in BUILTIN_DIAL_RECIPES.values()}
        builtin_stems = {os.path.splitext(r["file"])[0] for r in BUILTIN_DIAL_RECIPES.values()}
        if rec is not None and (not str(pairs_text or "").strip()
                                or str(pairs_text).strip() in builtin_pairs):
            pairs_text = rec["pairs"]
            if not str(dial_name or "").strip() or os.path.splitext(str(dial_name).strip())[0] in builtin_stems:
                dial_name = rec["file"]
            neg_label = rec["neg_label"]
            pos_label = rec["pos_label"]
        out_path, rep = synthesize_dial_file(
            clip=clip,
            model=model,
            dial_name=dial_name,
            pairs_text=pairs_text,
            neg_label=neg_label,
            pos_label=pos_label,
            debias=bool(debias),
        )
        msg = (
            f"Saved {rep['file']} ({rep['n_pairs']} pairs, {rep['n_holds']} holds, "
            f"agreement={rep['pair_agreement']}, debias_removed={rep['debias_removed']})"
        )
        return (rep["file"], msg)


class HTCMakeSteeringDial(io.ComfyNode, _HTCMakeSteeringDialImpl):
    """V3 schema for HTCMakeSteeringDial; the implementation lives in _HTCMakeSteeringDialImpl.

    Also inherits _HTCMakeSteeringDialImpl so existing callers of the V1 API (HTCMakeSteeringDial().build(...),
    HTCMakeSteeringDial.<helper>) keep working; core sees only the V3 hooks below."""

    @classmethod
    def define_schema(cls):
        return io.Schema(
            node_id='HTCMakeSteeringDial',
            display_name='HTC Make Steering Dial (H3)',
            category="Hand Tie Clips",
            description="Build a compact ~14 KB H3 steering dial from `A ||| B` prompt pairs, `+w/-w` prompt sets, or `(words:w)` weighted spans "
                "(supports `{subject}` expansion and `!` / `![group]` hold orthogonalization). Saves to models/loras/dials/.",
            is_output_node=True,
            inputs=[
                io.Clip.Input(
                    'clip',
                    tooltip="MiniMax-H3 text encoder (Qwen3-VL) used to encode each contrast prompt pair.",
                ),
                io.Model.Input(
                    'model',
                    tooltip="MiniMax-H3 model whose token_refiner + condition_proj project the prompt pair difference into a compact ~14 KB dial.",
                ),
                io.Combo.Input(
                    'recipe',
                    options=["custom", "motion", "expression", "energy", "life", "sound", "crisp_lineart", "sakuga_fx", "camera_kinetic", "impact_contrast", "color_vivid", "texture_tactile"],
                    default="expression",
                    tooltip="Pick a built-in contrast recipe (motion, expression, energy, life, sound, crisp_lineart, sakuga_fx, camera_kinetic, impact_contrast, color_vivid, texture_tactile) or custom to use pairs_text below.",
                ),
                io.String.Input(
                    'dial_name',
                    default="htc_expression",
                    multiline=False,
                    tooltip="Output filename saved in models/loras/dials/ (.safetensors added automatically).",
                ),
                io.String.Input(
                    'neg_label',
                    default="Stoic / Calm",
                    multiline=False,
                    tooltip="Human label shown on the negative (-1) end of this dial in HTC Steering Dials.",
                ),
                io.String.Input(
                    'pos_label',
                    default="Vivid / Expressive",
                    multiline=False,
                    tooltip="Human label shown on the positive (+1) end of this dial in HTC Steering Dials.",
                ),
                io.String.Input(
                    'pairs_text',
                    multiline=True,
                    default=BUILTIN_DIAL_RECIPES["expression"]["pairs"],
                    tooltip="Contrast prompt pairs (`negative A ||| positive B`), `+w`/`-w` prompt sets, or `(words:w)` weighted spans. "
                        "Supports `{subject}` expansion and `!` / `![group]` hold lines to project out unwanted traits (like motion or voice loudness).",
                ),
                io.Boolean.Input(
                    'debias',
                    default=True,
                    tooltip="Orthogonalize the dial direction against any '! hold' lines and remove shared prompt drift so only the target trait moves.",
                ),
            ],
            outputs=[
                io.String.Output(display_name='dial_file'),
                io.String.Output(display_name='report'),
            ],
        )

    @classmethod
    def execute(cls, **kwargs):
        result = _HTCMakeSteeringDialImpl().build(**kwargs)
        if isinstance(result, dict):
            return io.NodeOutput.from_dict(result)
        return io.NodeOutput(*result) if result is not None else io.NodeOutput()


NODE_CLASS_MAPPINGS = {
    "HTCSteeringDials": HTCSteeringDials,
    "HTCMakeSteeringDial": HTCMakeSteeringDial,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "HTCSteeringDials": "HTC Steering Dials (H3)",
    "HTCMakeSteeringDial": "HTC Make Steering Dial (H3)",
}
