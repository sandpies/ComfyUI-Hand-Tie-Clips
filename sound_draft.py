"""The sound first, from the H3 model without Turbo.

Turbo draws a good picture in 8 steps, but its sound is rough. Here the plain H3 model
draws the clip on a tiny canvas in 30 steps, only its sound is kept, and the picture is
then drawn to that sound by the model on the MODEL wire.

For a single generation, of any duration. Films with more than one hop leave it out: hops
drafted one by one get new voices.

The plain model is loaded by the node itself, for the draft only, and it is gone before the
picture is drawn. A clip that comes from the cache never loads it. Drafts are kept on disk,
so a new sampler or step count for the picture does not draw the sound again.
"""
import gc
import hashlib
import json
import os

import torch

from . import cond_store as _cond_store
from . import store as _store

TAG = "HandTieClips"
OFF = "off"
SIZE = (128, 96)            # width, height: only the sound is used
STEPS = 30
SAMPLER = "res_multistep"
SCHEDULER = "simple"
SHIFTS = (12.0, 3.0)        # video, audio
SEED_XOR = 0x48335344       # the draft's noise is its own, but follows the hop's seed
VERSION = 1                 # bump when a draft would come out different
BUDGET_BYTES = 512 * 1024 ** 2
SUBDIR = "sound_draft"


_KIND = {}          # (path, size, mtime) -> is it an H3 model with sound


def _is_h3(path):
    """Read from the file's own list of weights, so a merge under any name is found."""
    try:
        st = os.stat(path)
        k = (path, st.st_size, int(st.st_mtime))
        if k not in _KIND:
            with open(path, "rb") as fh:
                n = int.from_bytes(fh.read(8), "little")
                _KIND[k] = 0 < n < 64 * 1024 ** 2 and b"audio_patch_proj" in fh.read(n)
        return _KIND[k]
    except OSError:
        return False


def choices():
    """The dropdown: off, then the H3 models in diffusion_models, the plain Ref2VA first."""
    names = []
    try:
        import folder_paths  # noqa: PLC0415
        for n in folder_paths.get_filename_list("diffusion_models"):
            p = folder_paths.get_full_path("diffusion_models", n)
            if p and p.lower().endswith(".safetensors") and _is_h3(p):
                names.append(n)
    except Exception as e:  # noqa: BLE001 -- no list is no feature, never a broken node
        print(f"[{TAG}] sound draft: could not list the models ({e!r})", flush=True)

    def rank(n):
        b = os.path.basename(n.replace("\\", "/")).lower()
        turbo = "turbo" in b.replace("unturbo", "")
        return (turbo, not b.startswith("minimax_h3_ref2v"), b)
    return [OFF] + sorted(names, key=rank)


def is_on(name):
    return str(name or OFF).strip().lower() not in ("", OFF, "none")


def _path(name):
    import folder_paths  # noqa: PLC0415
    p = folder_paths.get_full_path("diffusion_models", str(name))
    if not p:
        raise ValueError(f"{TAG}: sound_draft: {name} is not in models/diffusion_models. "
                         "Pick another file, or off.")
    return p


def ident(name):
    """What the drafts of this model file are drawn with, for the keys."""
    st = os.stat(_path(name))
    return [VERSION, os.path.basename(str(name).replace("\\", "/")), int(st.st_size),
            int(st.st_mtime), list(SIZE), STEPS, SAMPLER, SCHEDULER, list(SHIFTS)]


def seed_for(seed):
    return (int(seed) ^ SEED_XOR) & 0x7FFFFFFF


# ---------------------------------------------------------------- kept drafts

def _feed(h, x):
    if isinstance(x, torch.Tensor):
        for t in (x.unbind() if getattr(x, "is_nested", False) else (x,)):
            t = t.detach().cpu().contiguous()
            h.update(f"{tuple(t.shape)}{t.dtype}".encode())
            h.update(t.reshape(-1).view(torch.uint8).numpy().tobytes() if t.numel() else b"")
    elif isinstance(x, dict):
        for k in sorted(x, key=str):
            h.update(f"<{k}>".encode())
            _feed(h, x[k])
    elif isinstance(x, (list, tuple)):
        h.update(f"[{len(x)}]".encode())
        for v in x:
            _feed(h, v)
    else:
        h.update(json.dumps(x, default=str).encode())


def key(*what):
    """A key from the very things the draft is drawn from, tensors by their content."""
    h = hashlib.sha256()
    _feed(h, list(what))
    return h.hexdigest()[:24]


def root():
    return os.path.join(_store.cache_root("user"), SUBDIR)


def load(k):
    """A kept draft: the tiny joint latent, or None."""
    got = _cond_store.get(k, base=root()) if k else None
    return got[1] if got else None


def keep(k, latent):
    lat = {"samples": latent["samples"].cpu()}
    _cond_store.put(k, [], lat, base=root(), budget=BUDGET_BYTES)
    return lat


# ---------------------------------------------------------------- the model

class Plain:
    """The plain H3 model, loaded when first asked for and always let go at the end."""

    def __init__(self, name, shift, room=None):
        self.name, self._shift, self._room = name, shift, room
        self.model = None

    def __enter__(self):
        return self

    def get(self):
        if self.model is None:
            import comfy.sd  # noqa: PLC0415
            p = _path(self.name)
            if self._room is not None:
                self._room(os.path.getsize(p), "the sound draft's model")
            print(f"[{TAG}] sound draft: loading {self.name}", flush=True)
            m = comfy.sd.load_diffusion_model(p)
            dm = getattr(getattr(m, "model", None), "diffusion_model", None)
            if getattr(dm, "audio_latents_dim", None) != 32:
                del m, dm
                raise ValueError(f"{TAG}: sound_draft: {self.name} is not a MiniMax H3 model "
                                 "with sound. Pick the plain Ref2VA model, or off.")
            self.model = self._shift(m)
        return self.model

    def __exit__(self, *exc):
        if self.model is None:
            return False
        import comfy.model_management as mm  # noqa: PLC0415
        try:
            mm.unload_model_and_clones(self.model, unload_additional_models=False,
                                       all_devices=True)
        finally:
            # the caller's sampler and guider are gone by now, so this frees its RAM too
            self.model = None
            gc.collect()
            mm.soft_empty_cache()
        print(f"[{TAG}] sound draft: model released", flush=True)
        return False


def why_not(*, dry=False, swap=False, hand_tie=False, sand_tie=False, song=False, lock=False,
            hops=1, extend=False):
    """Why the draft stays out of this run, or "" when it runs."""
    for on, why in ((dry, "nothing is rendered in this run"),
                    (song, "master_audio_file is the sound of this film"),
                    (lock, "dialogue_lock holds the sound of this film"),
                    (swap, "SWAP has its own sound"),
                    (hand_tie, "pin_mech=hand_tie takes its sound from the previs"),
                    (sand_tie, "not in pin_mech=sand_tie yet"),
                    # each hop drafted alone gets new voices (chain walk_on, 12-23)
                    (hops > 1, f"it is for a single generation, and this film has {hops} hops"),
                    (extend, "it is for a single generation, and this one continues a clip")):
        if on:
            return why
    return ""
