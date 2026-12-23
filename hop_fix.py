"""Fixes of cached hops: one patched stretch (HTC Patch) kept beside its hop, never in it.

The hop's own frames, sound and latent stay as rendered, and its key too, so every later hop
keeps its cache and undoing is deleting a file. A fix holds the changed frames and samples
already blended: applying it is a copy. `try` is the latest attempt; `keep` makes it part of
the film. A hop that is rendered again has a new key, so its old fixes no longer apply.
"""
import json
import os
import shutil
import time

import numpy as np
import safetensors
import torch
from safetensors.torch import save_file as _save

TAG = "HandTieClips"
EXT = ".fix.safetensors"
TRY = "try"
SRC_EXT = ".src.safetensors"


def _path(store, key, name):
    return os.path.join(store.root, f"{key}.{name}{EXT}")


def _span(changed):
    on = torch.nonzero(changed).flatten()
    return (int(on[0]), int(on[-1]) + 1) if len(on) else (0, 0)


def _wav2(wav):
    return wav.reshape(-1, wav.shape[-1]).detach().float().cpu()


def save_try(store, key, before, after, sr, latent=None, info=None, at=(0, 0, None)):
    """Store the latest attempt. `before` / `after` = (images [N,H,W,3], sound [.., S]) of the
    whole hop; `latent` = (video window, sound window, first video latent, first sound latent).
    `at` = (first frame, first sample, frames of the entry) when they are a part of it."""
    (i0, w0), (i1, w1) = before, after
    if i0.shape != i1.shape or w0.shape[-1] != w1.shape[-1]:
        raise ValueError(f"{TAG}: the fix has another size than its hop")
    n = int(i0.shape[0])
    a, b = _span(torch.tensor([not torch.equal(i0[i], i1[i]) for i in range(n)], dtype=torch.bool))
    x0, x1 = _wav2(w0), _wav2(w1)
    s, e = _span((x0 != x1).any(0))
    out = {"frames": (i1[a:b].detach().cpu().clamp(0, 1) * 65535.0).round().to(torch.int32)
           .numpy().astype(np.uint16), "sound": x1[:, s:e].contiguous()}
    out["frames"] = torch.from_numpy(out["frames"].copy())
    if b > a:
        a, b = a + int(at[0]), b + int(at[0])
    if e > s:
        s, e = s + int(at[1]), e + int(at[1])
    head = {**(info or {}), "a": a, "b": b, "s": s, "e": e, "n": int(at[2] or n), "sr": int(sr),
            "written": time.time()}
    if latent is not None:
        v, snd, l0, a0 = latent
        out["latent_v"], out["latent_a"] = v.contiguous().cpu(), snd.contiguous().cpu()
        head.update(l0=int(l0), a0=int(a0))
    path = _path(store, key, TRY)
    _save(out, path + ".part", metadata={"fix": json.dumps(head)})
    os.replace(path + ".part", path)
    return head


def _load(path, tensors=True):
    with safetensors.safe_open(path, framework="pt", device="cpu") as fh:
        head = json.loads((fh.metadata() or {})["fix"])
        return head, ({k: fh.get_tensor(k) for k in fh.keys()} if tensors else {})


def _pics_u8(pictures):
    order = sorted((pictures or {}).items(), key=lambda kv: int(str(kv[0]).rsplit("_", 1)[-1]))
    return [(t[:1, ..., :3].detach().float().cpu().clamp(0, 1) * 255.0).round().to(torch.uint8).contiguous()
            for _k, t in order if t is not None]


def save_take_source(store, key, hops, info):
    """save_source for a sand_tie take: every window's prompt, as it was really drawn, and its
    pictures. `hops` = [{"prompt", "f0", "f1", "pictures"}]. Written once per key."""
    path = os.path.join(store.root, key + SRC_EXT)
    if source_info(store, key).get("take"):
        return False
    pool, rows = [], []
    for h in hops:
        ids = []
        for t in _pics_u8(h["pictures"]):
            at = next((i for i, p in enumerate(pool) if p.shape == t.shape and torch.equal(p, t)), None)
            if at is None:
                pool.append(t)
                at = len(pool) - 1
            ids.append(at)
        rows.append({"prompt": str(h["prompt"]), "f0": int(h["f0"]), "f1": int(h["f1"]), "pics": ids})
    out = {f"p{i:02d}": t for i, t in enumerate(pool)} or {"none": torch.zeros(1, dtype=torch.uint8)}
    _save(out, path + ".part", metadata={"src": json.dumps({**info, "take": rows, "n": len(pool)})})
    os.replace(path + ".part", path)
    return True


def save_source(store, key, prompt, pictures, info):
    """What a hop was drawn from: its whole prompt and exactly the pictures the encoder saw, so a
    fix can ask for the same people without rebuilding the plan. Written once per key."""
    path = os.path.join(store.root, key + SRC_EXT)
    old = source_info(store, key)
    # written before the voice could be fixed: it does not say whose sound the film has
    if old.get("seed") is not None and not ("song" in info and "song" not in old):
        return False
    out = {f"p{i:02d}": t for i, t in enumerate(_pics_u8(pictures))}
    n = len(out)
    out = out or {"none": torch.zeros(1, dtype=torch.uint8)}
    _save(out, path + ".part", metadata={"src": json.dumps({**info, "prompt": str(prompt), "n": n})})
    os.replace(path + ".part", path)
    return True


def load_source(store, key):
    """-> (info with "prompt", {"ref_image_N": IMAGE}) or None."""
    path = os.path.join(store.root, key + SRC_EXT)
    try:
        with safetensors.safe_open(path, framework="pt", device="cpu") as fh:
            info = json.loads((fh.metadata() or {})["src"])
            return info, {f"ref_image_{i + 1}": fh.get_tensor(f"p{i:02d}").float() / 255.0
                          for i in range(int(info["n"]))}
    except Exception:  # noqa: BLE001 -- absent or unreadable: the caller says what to do
        return None


def source_info(store, key):
    """load_source without the pictures: {} when there is none."""
    try:
        with safetensors.safe_open(os.path.join(store.root, key + SRC_EXT), framework="pt") as fh:
            return json.loads((fh.metadata() or {})["src"])
    except Exception:  # noqa: BLE001
        return {}


def has_source(store, key):
    return os.path.exists(os.path.join(store.root, key + SRC_EXT))


def extra_bytes(root, listing=None):
    """{key: bytes of its fixes and source}, for the cache budget."""
    out = {}
    for f in (listing if listing is not None else os.listdir(root)):
        if f.endswith(EXT) or f.endswith(SRC_EXT):
            try:
                k = f.split(".", 1)[0]
                out[k] = out.get(k, 0) + os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return out


def names(store, key):
    """The kept fixes of a hop, in film order."""
    pre = key + "."
    try:
        got = [f[len(pre):-len(EXT)] for f in os.listdir(store.root)
               if f.startswith(pre) and f.endswith(EXT)]
    except OSError:
        return []
    return sorted(x for x in got if x != TRY)


def describe(store, key):
    """{"try": head or None, "kept": [{"name", ...head}]} for the browser."""
    def head(name):
        try:
            return {"name": name, **_load(_path(store, key, name), False)[0]}
        except Exception:  # noqa: BLE001 -- missing or half a file is no fix
            return None
    return {"try": head(TRY), "kept": [h for h in map(head, names(store, key)) if h]}


def pieces(store, key, with_try=False):
    """(a, b, frames, s, e, sound) of each fix, for the small preview."""
    for name in names(store, key) + ([TRY] if with_try else []):
        try:
            h, t = _load(_path(store, key, name))
        except Exception:  # noqa: BLE001
            continue
        yield (h["a"], h["b"], torch.from_numpy(t["frames"].numpy().astype(np.float32) / 65535.0),
               h["s"], h["e"], t["sound"])


def stamp(roots):
    """Changes whenever a fix is kept or taken out, so a re-queue does not serve the old film."""
    got = []
    for root in roots:
        try:
            got += [(f, os.stat(os.path.join(root, f)).st_mtime_ns) for f in os.listdir(root)
                    if f.endswith(EXT) and not f.endswith("." + TRY + EXT)]
        except OSError:
            pass
    return "|fixes:%d:%d" % (len(got), max(t for _, t in got)) if got else ""


def keep(store, key):
    """The latest attempt joins the film. Kept fixes it overlaps make room for it."""
    head, _ = _load(_path(store, key, TRY), False)
    for h in describe(store, key)["kept"]:
        if (h["a"] < head["b"] and head["a"] < h["b"]) or (h["s"] < head["e"] and head["s"] < h["e"]):
            drop(store, key, h["name"])
    name = f"{head['a']:05d}_{head['b']:05d}_{head['s']:09d}"
    os.replace(_path(store, key, TRY), _path(store, key, name))
    return name


def drop(store, key, name=TRY):
    """Delete one fix. The hop itself is untouched. -> was there one"""
    if name != TRY and name not in names(store, key):
        return False
    try:
        os.remove(_path(store, key, name))
        return True
    except OSError:
        return False


def carry(store, old, new, redrawn):
    """A take with some hops drawn again is a new entry: the kept fixes outside those frames go
    along. `redrawn` = [(from, to)] frames, the overlaps with the kept hops included.
    -> (heads carried, heads left behind)"""
    moved, left = [], []
    for h in describe(store, old)["kept"]:
        a, b = (h["a"], h["b"]) if h["b"] > h["a"] else (h["s"] / h["sr"] * 24, h["e"] / h["sr"] * 24)
        if any(a < y and x < b for x, y in redrawn):
            left.append(h)
            continue
        shutil.copy2(_path(store, old, h["name"]), _path(store, new, h["name"]))
        moved.append(h)
    return moved, left


def drop_all(root, key):
    """Every fix and source file of a hop that is being evicted."""
    for f in os.listdir(root):
        if f.startswith(key + ".") and (f.endswith(EXT) or f.endswith(SRC_EXT)):
            try:
                os.remove(os.path.join(root, f))
            except OSError:
                pass


def apply(store, key, imgs, wav, tail=0, with_try=False, frames=True, own=False):
    """-> (imgs, wav, notes, splices): the hop with its kept fixes. The inputs are not written to.
    `tail`: frames at the end the next hop was drawn from; a fix reaching them is left out.
    `frames=False`: `imgs` is a stand-in, only sound and latent are fixed. `own`: the caller
    gives `imgs` away, so they are fixed in place (a take is too long to hold twice)."""
    notes, splices = [], []
    todo = names(store, key) + ([TRY] if with_try else [])
    own_i, own_w = bool(own), False
    for name in todo:
        try:
            h, t = _load(_path(store, key, name))
        except Exception as e:  # noqa: BLE001
            if name != TRY:
                notes.append(f"a kept fix could not be read and is left out: {e!r}")
            continue
        at = f"{h['a'] / 24:.2f}-{h['b'] / 24:.2f} s" if h["b"] > h["a"] else (
            f"{h['s'] / h['sr']:.2f}-{h['e'] / h['sr']:.2f} s (sound)")
        n = int(imgs.shape[0])
        if (frames and (h["n"] != n or tuple(t["frames"].shape[1:3]) != tuple(imgs.shape[1:3])
                        and h["b"] > h["a"])) or h["e"] > int(wav.shape[-1]) or (
                h["e"] > h["s"] and int(t["sound"].shape[0]) != int(_wav2(wav[..., :1]).shape[0])):
            notes.append(f"fix at {at} does not fit this hop and is left out")
            continue
        if tail and (h["b"] > h["n"] - tail or h["e"] / h["sr"] > (h["n"] - tail) / 24 + 1e-6):
            notes.append(f"fix at {at} reaches the last {tail} frames, which the next hop was drawn "
                         "from; left out")
            continue
        if frames and h["b"] > h["a"]:
            imgs, own_i = (imgs if own_i else imgs.clone()), True
            px = torch.from_numpy(t["frames"].numpy().astype(np.float32) / 65535.0)
            imgs[h["a"]:h["b"]] = px.to(imgs.dtype)
        if h["e"] > h["s"]:
            wav, own_w = (wav if own_w else wav.clone()), True
            wav[..., h["s"]:h["e"]] = t["sound"].reshape(wav[..., h["s"]:h["e"]].shape).to(wav.dtype)
        if "latent_v" in t:
            splices.append((t["latent_v"], t["latent_a"], h["l0"], h["a0"]))
        notes.append(f"fix at {at}: " + str(h.get("change") or "")[:70].replace("\n", " / "))
    return imgs, wav, notes, splices


def splice(latent, splices):
    """The hop's sampler latent with the fixes in it (for the passes that redraw from latents)."""
    from . import latents as _latents  # noqa: PLC0415
    p = _latents.from_dict(latent)
    if not splices or not p or len(p) < 2:
        return latent
    v, a = p[0].clone(), p[1].clone()
    for lv, la, l0, a0 in splices:
        v[:, :, l0:l0 + lv.shape[2]] = lv.to(v)
        a[..., a0:a0 + la.shape[-1]] = la.to(a)
    import comfy.nested_tensor as nt  # noqa: PLC0415
    return {**latent, "samples": nt.NestedTensor((v, a, *p[2:]))}
