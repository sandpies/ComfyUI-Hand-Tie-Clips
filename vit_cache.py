"""Qwen3-VL vision-tower cache across hops (overhaul Phase 2, CP-09). Exact: no quality change.

Every hop re-encodes its prompt, and with it every reference picture goes through the
Qwen3-VL vision tower again (`preprocess_embed`: patchify + ViT -> merged tokens and
DeepStack features), though the pictures are the same from hop to hop. This caches that
output by the picture's exact bytes, on the CPU, under a byte budget, so hop 2+ skips the
ViT; the 50-layer language model still runs on every hop's own text. The patch sits on the
loaded encoder INSTANCE (no class, no core file touched) and passes anything that is not a
picture straight through.
"""
from __future__ import annotations

import hashlib
from collections import OrderedDict

import torch

TAG = "HandTieClips"
BUDGET_BYTES = 2 * 1024 ** 3


def _find(clip):
    root = getattr(clip, "cond_stage_model", None)
    if root is None or not hasattr(root, "modules"):
        return None
    for m in root.modules():
        if hasattr(m, "preprocess_embed") and hasattr(m, "visual"):
            return m
    return None


def _key(embed):
    d = embed.get("data")
    if not torch.is_tensor(d):
        return None
    h = hashlib.blake2b(digest_size=16)
    h.update(f"{embed.get('type')}|{bool(embed.get('minimax_video_block', False))}|"
             f"{tuple(d.shape)}|{d.dtype}".encode())
    h.update(d.detach().to("cpu").contiguous().numpy().tobytes())
    return h.hexdigest()


def _to(obj, device):
    if torch.is_tensor(obj):
        return obj.to(device, non_blocking=True)
    if isinstance(obj, dict):
        return {k: _to(v, device) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return type(obj)(_to(v, device) for v in obj)
    return obj


def _nbytes(obj):
    if torch.is_tensor(obj):
        return obj.numel() * obj.element_size()
    if isinstance(obj, dict):
        return sum(_nbytes(v) for v in obj.values())
    if isinstance(obj, (list, tuple)):
        return sum(_nbytes(v) for v in obj)
    return 0


def install(clip):
    """Patch the clip's Qwen3-VL instance once; -> the state dict, or None when there is
    no vision tower. The cache itself starts empty on every `reset`."""
    tgt = _find(clip)
    if tgt is None:
        return None
    st = getattr(tgt, "_htc_vit_cache", None)
    if st is not None:
        return st
    orig = tgt.preprocess_embed
    st = {"cache": OrderedDict(), "bytes": 0, "hits": 0, "misses": 0, "orig": orig, "on": True}

    def preprocess_embed(embed, device):
        if not st["on"] or not isinstance(embed, dict) or embed.get("type") != "image":
            return orig(embed, device)
        k = _key(embed)
        if k is None:
            return orig(embed, device)
        hit = st["cache"].get(k)
        if hit is not None:
            st["cache"].move_to_end(k)
            st["hits"] += 1
            return _to(hit, device)
        out = orig(embed, device)
        st["misses"] += 1
        cpu = _to(out, "cpu")
        n = _nbytes(cpu)
        if n <= BUDGET_BYTES:
            st["cache"][k] = cpu
            st["bytes"] += n
            while st["bytes"] > BUDGET_BYTES and st["cache"]:
                _k, old = st["cache"].popitem(last=False)
                st["bytes"] -= _nbytes(old)
        return out

    tgt.preprocess_embed = preprocess_embed
    tgt._htc_vit_cache = st
    return st


def reset(st, on=True):
    if st is None:
        return
    st["cache"].clear()
    st["bytes"] = st["hits"] = st["misses"] = 0
    st["on"] = bool(on)


def report(st):
    if st is None or not (st["hits"] or st["misses"]):
        return
    print(f"[{TAG}] Qwen ViT cache: {st['hits']} picture encode(s) reused, "
          f"{st['misses']} run ({st['bytes'] / 1e6:.0f} MB held)", flush=True)
