"""Disk-backed hop store: resume, single-shot re-roll, and lower peak RAM.

Hops are causally dependent -- hop N is rendered from hop N-1's tail -- so the
cache key **chains**: each hop's key mixes in the previous hop's key. Editing
shot 1 therefore invalidates 2..N automatically, which is correct and must be
surfaced in the UI, because otherwise it reads as a bug.

**Why 16-bit.** A cached hop's last frame becomes the next hop's Qwen pin and
its AddGuide guide. Round-tripping float32 through 8-bit would make a resumed
chain diverge from an uninterrupted one -- the cache would change the output,
which defeats the point. FFV1 at `rgb48le` keeps ~16 bits per channel, which is
far below the VAE's own noise floor, so a resumed hop is indistinguishable from
a fresh one. The cost is roughly 2x the bytes of an 8-bit lossless encode, and
FFV1 still compresses it well.

**On the RAM claim.** The node's IMAGE output is the whole clip, so the final
tensor is unavoidably full size. What the store removes is the *double and
triple buffering* during the loop: today `master_imgs` grows by concatenation
(which allocates a new full-size tensor every hop) while `prev_imgs` and `imgs`
are also live. Streaming to disk keeps one hop plus the overlap tail resident
and concatenates once at the end.
"""

import hashlib
import json
import os
import sys
import threading
import time

import av
import numpy as np
import safetensors
import torch
from safetensors.torch import save_file as _st_save

from . import hop_fix as _hop_fix
from . import latents as _latents


CACHE_DIRNAME = "h3_ref_chain_hops"
# temp: ComfyUI's temp folder, which ComfyUI deletes at every start (no disk left
# behind, no take survives a restart). user: ComfyUI's user folder, kept across
# restarts (retake/upsample after a restart), on disk until cleared.
CACHE_LOCATIONS = ("temp", "user")


def _prewarm_preview(hs, key):
    """Queue the timeline preview of a just-cached hop (strip.PREWARM). Never raises."""
    try:
        if __package__:
            from . import strip as _strip  # noqa: PLC0415
        else:
            import strip as _strip  # noqa: PLC0415
        _strip.prewarm_hop(hs, key)
    except Exception as exc:  # noqa: BLE001
        print(f"[{TAG}] preview prewarm skipped for hop {key[:8]}: {exc!r}", flush=True)


def cache_root(location="temp"):
    """The hop cache folder for `location` ("temp" or "user")."""
    import folder_paths  # noqa: PLC0415
    base = (folder_paths.get_user_directory() if str(location) == "user"
            else folder_paths.get_temp_directory())
    return os.path.join(base, CACHE_DIRNAME)


def cache_size(location="temp"):
    """-> (files, bytes) under the cache folder for `location`."""
    root = cache_root(location)
    files = total = 0
    for dirpath, _dirs, names in os.walk(root):
        for nm in names:
            try:
                total += os.path.getsize(os.path.join(dirpath, nm))
                files += 1
            except OSError:
                pass
    return files, total


def clear_cache(location="temp"):
    """Delete everything in the cache folder for `location`. -> (files, bytes) freed.
    The folder itself is kept. A file that cannot be removed (in use) is skipped."""
    import shutil  # noqa: PLC0415
    root = cache_root(location)
    files, total = cache_size(location)
    if not os.path.isdir(root):
        return 0, 0
    for nm in os.listdir(root):
        p = os.path.join(root, nm)
        try:
            if os.path.isdir(p) and not os.path.islink(p):
                shutil.rmtree(p, ignore_errors=True)
            else:
                os.remove(p)
        except OSError:
            pass
    left_f, left_b = cache_size(location)
    return files - left_f, total - left_b

TAG = "HandTieClips"

VIDEO_EXT = ".mkv"
AUDIO_EXT = ".npy"
META_EXT = ".json"
LATENT_EXT = ".latent.safetensors"
# What 1.1 and earlier wrote. It is never READ -- reading it back needs
# weights_only=False, which is the pickle load this pack retired on purpose --
# but it still has to be ACCOUNTED for. A cache carried across the upgrade has
# one of these beside every entry, and a cleanup path that does not know about
# a file is how the master spill leaked 9 GB a render: the sweep sized entries
# from the three current extensions, so a legacy sidecar was invisible to the
# budget AND survived the eviction of the entry it belonged to. About 15 MB
# each, forever, under a budget that could not see them.
LEGACY_LATENT_EXT = ".latent.pt"

# FFV1 through PyAV, in process. This used to shell out to an `ffmpeg` binary
# on PATH, which cost two things:
#
#   1. The cache -- the feature that makes a tone A/B 14 seconds instead of
#      164 -- hard-failed with a RuntimeError for anyone who did not happen to
#      have ffmpeg installed. ComfyUI itself never needs it on PATH, so that is
#      most users, and the failure landed on the pack's fastest path.
#   2. The Comfy registry's YARA scan flags EVERY spawn of an external command
#      from a custom node, whatever it spawns, with no taint analysis -- so a
#      static argument list and no shell still flagged all three published
#      versions. (The rule's own name and the call forms it matches are
#      deliberately not written here: this file ships, and the scan reads a
#      comment exactly as it reads code. 1.0.2 was Flagged for a class name
#      quoted in a markdown file while explaining why it had been Flagged.)
#
# `av` is a hard dependency of ComfyUI itself -- SaveVideo and CreateVideo are
# built on it -- so this trades an optional external binary for a library that
# is already guaranteed present.
#
# The format is deliberately UNCHANGED: ffv1 / rgb48le / level 3 / coder 1 /
# context 1, in matroska. Verified bit-exact in both directions, so caches
# written by the old path stay readable and a resumed chain still matches an
# uninterrupted one.
FFV1_OPTIONS = {"level": "3", "coder": "1", "context": "1"}
PIX_FMT = "rgb48le"


def tensor_digest(t):
    """Cheap, order-sensitive digest of a tensor's actual bytes."""
    if t is None:
        return "none"
    a = t.detach().cpu().contiguous().numpy()
    h = hashlib.sha256()
    h.update(str(a.shape).encode())
    h.update(str(a.dtype).encode())
    h.update(a.tobytes())
    return h.hexdigest()[:16]


def audio_digest(a):
    """Digest an AUDIO input -- ``{"waveform": Tensor, "sample_rate": int}``.

    AUDIO is a dict, not a tensor, so `tensor_digest` cannot take it: `.detach`
    on a dict raises AttributeError, which is what wiring `voice` with the hop
    cache on used to do before hop 1 ever started. Sample rate is part of the
    identity -- the same waveform at a different rate is different audio.
    """
    if a is None:
        return "none"
    if not isinstance(a, dict):
        return tensor_digest(a)
    h = hashlib.sha256()
    h.update(tensor_digest(a.get("waveform")).encode())
    h.update(str(a.get("sample_rate")).encode())
    return h.hexdigest()[:16]


_FAST_U16 = (sys.byteorder == "little" and hasattr(torch, "uint16"))


def _q16(frame):
    """One float frame [H,W,3] (or batch [K,H,W,3]) as the cache writes it: uint16, 0..65535."""
    q = (frame.clamp(0, 1) * 65535.0).round()
    if _FAST_U16:
        return q.to(torch.uint16).numpy()
    return q.to(torch.int32).numpy().astype("<u2")


def as_stored(imgs, wav):
    """`imgs` and `wav` exactly as `HopStore.get` will hand them back.

    A render goes on with these after `put`, so a fresh hop and its cache hit
    are the same bytes. Hand-tie keys every hop on digests of previs frames:
    the decoder's float frames on the render, their 16-bit copy on the hit, so
    the run after a finished one missed every hop. Frames are rewritten in
    place when they are cpu float32, so a 362-frame previs is not held twice.
    """
    out = (imgs if imgs.dtype == torch.float32 and imgs.device.type == "cpu"
           and imgs.is_contiguous() else torch.empty(imgs.shape, dtype=torch.float32))
    n = int(imgs.shape[0])
    src = imgs.detach().cpu()
    chunk = 16
    for s0 in range(0, n, chunk):
        s1 = min(n, s0 + chunk)
        q = (src[s0:s1].clamp(0, 1) * 65535.0).round().to(torch.int32)
        torch.div(q.to(torch.float32), 65535.0, out=out[s0:s1])
    wav = torch.from_numpy(wav.detach().cpu().contiguous().numpy().astype(np.float32))
    return out, wav


def hop_key(prev_key, payload):
    """Chained content key. `payload` must contain everything that changes pixels.

    Anything omitted here is something the cache will fail to notice, so err
    toward including it.
    """
    h = hashlib.sha256()
    h.update((prev_key or "root").encode())
    h.update(json.dumps(payload, sort_keys=True, default=str).encode())
    return h.hexdigest()[:24]


def _latent_to_flat(latent):
    """A latent dict -> (flat tensor dict, structure metadata), or None.

    The sidecar used to be `torch.save`, which means a pickle, which means the
    read had to pass `weights_only=False`. That is the single most obvious
    thing a registry scanner reaches for after the child-process work in
    0.4.1-0.4.3, and it is unnecessary here: `samples` is the only awkward
    member, and `latents.parts()` already decomposes it into plain tensors
    because the pin levers needed exactly that.

    Returns None when anything is not representable, which the caller already
    treats as "cache the frames, skip the latent" -- the documented
    best-effort behaviour, not a new failure mode.
    """
    if not isinstance(latent, dict) or "samples" not in latent:
        return None
    x = latent["samples"]
    parts = _latents.parts(x)
    if not parts:
        return None

    flat, extra = {}, {}
    for i, t in enumerate(parts):
        if not isinstance(t, torch.Tensor):
            return None
        # .clone() because safetensors refuses tensors that share storage, and
        # unbind() on some containers hands back views of one buffer.
        flat[f"samples.{i}"] = t.detach().cpu().contiguous().clone()

    if isinstance(x, torch.Tensor):
        container = {"kind": "tensor"}
    else:
        # `parts()` recognises exactly two shapes, so the header names which one
        # rather than a class path to import. An importable name would be more
        # general and is not worth it: dynamic import reads to the registry
        # scanner as bytecode manipulation, and the generality buys nothing
        # `parts()` can actually produce.
        cls = type(x)
        container = {"kind": "nested",
                     "cls": f"{cls.__module__}.{cls.__qualname__}"}

    nested_extra = {}
    for k, v in latent.items():
        if k == "samples":
            continue
        if isinstance(v, torch.Tensor):
            flat[f"extra.{k}"] = v.detach().cpu().contiguous().clone()
        elif isinstance(v, (str, int, float, bool)) or v is None:
            extra[k] = v
        else:
            # A member can be nested for exactly the reason `samples` is: this
            # is a joint AV latent, so anything shaped like it -- `noise_mask`
            # above all -- carries one tensor per stream. `master_audio_file`
            # sets a NestedTensor mask (ones on video, zeros on audio), and
            # refusing it here meant EVERY locked hop logged "not representable
            # without pickling" and cached no latent. A later hit then left
            # `prev_sampled` empty, the hop after it fell back to the AddGuide
            # pixel pin, and cache_hops=on became worse than off -- precisely
            # the failure this sidecar exists to prevent, reintroduced by a
            # feature that shipped after it.
            v_parts = _latents.parts(v)
            if not v_parts or not all(isinstance(t, torch.Tensor)
                                      for t in v_parts):
                # Still refused. Silently dropping a key would make a restored
                # latent quietly different from the one that was stored, which
                # is the whole class of bug the hop cache exists to avoid.
                return None
            for i, t in enumerate(v_parts):
                flat[f"nested.{k}.{i}"] = t.detach().cpu().contiguous().clone()
            cls = type(v)
            nested_extra[k] = {"n": len(v_parts),
                               "cls": f"{cls.__module__}.{cls.__qualname__}"}

    meta = {"v": 1, "n": len(parts), "container": container, "extra": extra,
            "nested": nested_extra}
    return flat, {"htc": json.dumps(meta, separators=(",", ":"))}


def _latent_from_flat(flat, meta_json):
    """Inverse of `_latent_to_flat`. -> latent dict, or None if unreadable."""
    meta = json.loads(meta_json)
    if int(meta.get("v", 0)) != 1:
        return None
    n = int(meta["n"])
    parts = [flat[f"samples.{i}"] for i in range(n)]

    c = meta["container"]
    if c["kind"] == "tensor":
        samples = parts[0]
    elif c["kind"] == "nested":
        # Static import, deliberately. If core ever renames or moves this, the
        # import raises, the caller logs it and falls back to the pixel pin --
        # a loud, already-handled failure, which is the right trade against a
        # dynamic import that a scanner reads as bytecode manipulation.
        from comfy.nested_tensor import NestedTensor
        if c.get("cls") != f"{NestedTensor.__module__}.{NestedTensor.__qualname__}":
            return None
        samples = NestedTensor(parts)
    else:
        return None

    out = {"samples": samples}
    out.update(meta.get("extra") or {})
    for k, v in flat.items():
        if k.startswith("extra."):
            out[k[len("extra."):]] = v

    # Nested members, rebuilt the same way `samples` was and refused on the
    # same terms -- a restored latent that quietly lost its noise_mask would
    # denoise the audio it was supposed to freeze.
    for k, spec in (meta.get("nested") or {}).items():
        from comfy.nested_tensor import NestedTensor
        if spec.get("cls") != f"{NestedTensor.__module__}.{NestedTensor.__qualname__}":
            return None
        try:
            out[k] = NestedTensor([flat[f"nested.{k}.{i}"]
                                   for i in range(int(spec["n"]))])
        except KeyError:
            return None
    return out


class HopStore:
    def __init__(self, root, budget_gb=20.0, fps=24):
        self.root = str(root)
        self.budget = float(budget_gb) * (1024 ** 3)
        self.fps = int(fps)
        self._writes = []   # background put() threads, joined by _drain()
        os.makedirs(self.root, exist_ok=True)

    def _drain(self):
        """Wait for every background put() of this store. Every read calls it
        first, so a hop written in the background is never read half-made."""
        while self._writes:
            self._writes.pop(0).join()

    # -- paths ------------------------------------------------------------
    def _p(self, key, ext):
        return os.path.join(self.root, key + ext)

    def has(self, key):
        """A full entry (frames on disk). Latent-only entries are not: every
        reader that needs pixels sees them as a miss and renders the hop."""
        self._drain()
        return all(os.path.exists(self._p(key, e))
                   for e in (VIDEO_EXT, AUDIO_EXT, META_EXT))

    def has_latent(self, key):
        """Sound, meta and the sampler latent are on disk (full or latent-only)."""
        self._drain()
        return all(os.path.exists(self._p(key, e))
                   for e in (AUDIO_EXT, META_EXT, LATENT_EXT))

    # -- latent-only entries (12-16) --------------------------------------
    # Under the upscale 2nd pass the last hop's pass-1 pixels are never
    # delivered: the 2nd pass re-draws from the latent and replaces them. The
    # hop is cached as latent + sound + meta (no FFV1 frames), which is all a
    # later 2nd-pass run reads. has() stays False for it, so anything that
    # needs the frames renders the hop again and writes a full entry.
    def put_latent(self, key, wav, sr, meta, latent, frames, height, width):
        """-> True when written. No latent = nothing worth caching."""
        self._drain()
        packed = _latent_to_flat(latent) if latent is not None else None
        if packed is None:
            print(f"[{TAG}] hop {key[:8]}: latent not representable; the hop "
                  "is not cached (latent-only entry)", flush=True)
            return False
        try:
            os.remove(self._p(key, VIDEO_EXT))   # a stale full entry under this key
        except OSError:
            pass
        flat, st_meta = packed
        tmp = self._p(key, LATENT_EXT + ".part")
        _st_save(flat, tmp, metadata=st_meta)
        os.replace(tmp, self._p(key, LATENT_EXT))
        np.save(self._p(key, AUDIO_EXT),
                wav.detach().cpu().contiguous().numpy().astype(np.float32))
        info = dict(meta or {})
        info.update({"frames": int(frames), "height": int(height), "width": int(width),
                     "sample_rate": int(sr), "fps": self.fps, "latent_only": True,
                     "written": time.time()})
        with open(self._p(key, META_EXT), "w", encoding="utf-8") as fh:
            json.dump(info, fh, indent=1)
        return True

    def get_latent_only(self, key):
        """(stand-in frames, wav, sample_rate, latent) without reading any frames,
        or None. The stand-in is one black frame expanded to the entry's length
        (no memory): only for callers whose pixels are replaced downstream."""
        if not self.has_latent(key):
            return None
        info = self.meta(key)
        latent = self._get_latent(key)
        if info is None or latent is None:
            return None
        n, hgt, wid = int(info["frames"]), int(info["height"]), int(info["width"])
        imgs = torch.zeros((1, hgt, wid, 3), dtype=torch.float32).expand(n, hgt, wid, 3)
        wav = torch.from_numpy(np.load(self._p(key, AUDIO_EXT)))
        os.utime(self._p(key, META_EXT), None)  # LRU touch
        return imgs, wav, int(info["sample_rate"]), latent

    # -- write ------------------------------------------------------------
    def put(self, key, imgs, wav, sr, meta=None, latent=None, background=False):
        """imgs: float [N,H,W,3] in 0..1 on cpu. wav: float [.., C, S].

        `latent` is this hop's sampler output and is optional; see the comment
        at the write below for why storing it is what makes the cache useful
        past hop 1.

        background=True: snapshot everything now (16-bit frames, sound, latent
        copy) and run the FFV1 encode on a thread, so the ~10 s lossless write
        of a 15 s hop runs under the next hop's sampling instead of before it.
        The caller may change or free `imgs` the moment this returns. A failed
        background write is reported and the hop simply is not cached.
        """
        self._drain()   # one write in flight at most: bounded RAM, ordered files
        if background:
            n = int(imgs.shape[0])
            u16 = np.empty(tuple(imgs.shape), dtype=np.uint16)
            src = imgs.detach()
            for s0 in range(0, n, 16):
                u16[s0:s0 + 16] = _q16(src[s0:s0 + 16].cpu())
            wav_np = wav.detach().cpu().contiguous().numpy().astype(np.float32)
            packed = _latent_to_flat(latent) if latent is not None else None
            lat_note = (None if latent is None or packed is not None else
                        "latent is not representable without pickling")

            def _job():
                try:
                    self._write(key, u16, wav_np, sr, meta, packed, lat_note)
                except Exception as e:  # noqa: BLE001
                    print(f"[{TAG}] background cache write of hop {key[:8]} failed "
                          f"({e}); that hop is not cached", flush=True)
            th = threading.Thread(target=_job, name=f"htc-hop-cache-{key[:8]}", daemon=False)
            th.start()
            self._writes.append(th)
            return None
        packed = _latent_to_flat(latent) if latent is not None else None
        lat_note = (None if latent is None or packed is not None else
                    "latent is not representable without pickling (unrecognised "
                    "samples container, or a non-scalar non-tensor member)")
        return self._write(key, imgs, wav.detach().cpu().contiguous().numpy().astype(np.float32),
                           sr, meta, packed, lat_note)

    def _write(self, key, imgs, wav_np, sr, meta, packed, lat_note):
        """The disk half of put(). `imgs` is float frames or a uint16 array."""
        n, hgt, wid = int(imgs.shape[0]), int(imgs.shape[1]), int(imgs.shape[2])
        # The .part suffix defeats extension-based format detection, so the
        # muxer is named explicitly. Writing to .part and renaming on success
        # keeps a killed render from leaving a half-file that `has()` trusts.
        vid_tmp = self._p(key, VIDEO_EXT + ".part")
        try:
            container = av.open(vid_tmp, mode="w", format="matroska")
            try:
                stream = container.add_stream("ffv1", rate=self.fps)
                stream.width, stream.height = wid, hgt
                stream.pix_fmt = PIX_FMT
                stream.options = dict(FFV1_OPTIONS)
                # Slice-batched quantize to uint16: faster than per-frame PyTorch calls
                # while keeping memory bounded to 16 frames.
                chunk = 16
                for s0 in range(0, n, chunk):
                    s1 = min(n, s0 + chunk)
                    u16 = (imgs[s0:s1] if isinstance(imgs, np.ndarray)
                           else _q16(imgs[s0:s1].detach().cpu()))
                    for k in range(s1 - s0):
                        frame = av.VideoFrame.from_ndarray(u16[k], format=PIX_FMT)
                        for packet in stream.encode(frame):
                            container.mux(packet)
                for packet in stream.encode():          # flush the encoder
                    container.mux(packet)
            finally:
                container.close()
        except Exception as e:                          # noqa: BLE001
            # Leave no .part behind for the next run to trip over.
            try:
                os.remove(vid_tmp)
            except OSError:
                pass
            raise RuntimeError(f"{TAG}: FFV1 encode failed for hop {key}: {e}") from e
        os.replace(vid_tmp, self._p(key, VIDEO_EXT))

        np.save(self._p(key, AUDIO_EXT), wav_np)

        # The sampler latent, not just the decoded frames. Without it a cache
        # hit leaves the caller's `prev_sampled` empty, so the *next* hop
        # predicts the AddGuide pixel fallback instead of Motion-Context --
        # which is part of its key, so that key stops matching what was stored.
        # The cache could therefore never hit past hop 1, and the hop after a
        # hit was joined by the inferior mechanism, making `cache_hops=on`
        # actively worse than off. Optional and best-effort: a hop whose latent
        # will not serialise is still worth caching for its frames, it just
        # cannot seed a latent join.
        if packed is not None or lat_note:
            tmp = self._p(key, LATENT_EXT + ".part")
            try:
                if packed is None:
                    raise ValueError(lat_note)
                flat, st_meta = packed
                _st_save(flat, tmp, metadata=st_meta)
                os.replace(tmp, self._p(key, LATENT_EXT))
            except Exception as e:  # noqa: BLE001
                print(f"[{TAG}] hop {key[:8]}: latent not cached ({e!r}); a hit "
                      f"on this hop will fall back to the pixel pin", flush=True)
                try:
                    os.remove(tmp)
                except OSError:
                    pass

        info = dict(meta or {})
        info.update({"frames": n, "height": hgt, "width": wid,
                     "sample_rate": int(sr), "fps": self.fps,
                     "written": time.time()})
        with open(self._p(key, META_EXT), "w", encoding="utf-8") as fh:
            json.dump(info, fh, indent=1)
        _prewarm_preview(self, key)
        return info

    # -- a sampled take waiting for its decode ----------------------------
    # A sand_tie take is sampled for many minutes and only then decoded, and the
    # entry above needs the decoded frames. Its latent is written here first, so a
    # decode that runs out of memory costs the decode on the re-queue, not the
    # sampling. One at a time: writing one drops any other left behind.
    PENDING_EXT = ".pending" + LATENT_EXT

    def put_pending(self, key, latent):
        self._drain()
        try:
            for fn in os.listdir(self.root):
                if fn.endswith(self.PENDING_EXT) and fn != key + self.PENDING_EXT:
                    try:
                        os.remove(os.path.join(self.root, fn))
                    except OSError:
                        pass
            packed = _latent_to_flat(latent)
            if packed is None:
                return False
            flat, st_meta = packed
            tmp = self._p(key, self.PENDING_EXT + ".part")
            _st_save(flat, tmp, metadata=st_meta)
            os.replace(tmp, self._p(key, self.PENDING_EXT))
            return True
        except Exception as e:  # noqa: BLE001
            print(f"[{TAG}] take {key[:8]}: sampled latent not saved before the decode "
                  f"({e!r})", flush=True)
            return False

    def get_pending(self, key):
        self._drain()
        path = self._p(key, self.PENDING_EXT)
        if not os.path.exists(path):
            return None
        try:
            with safetensors.safe_open(path, framework="pt", device="cpu") as fh:
                meta = (fh.metadata() or {}).get("htc")
                flat = {k: fh.get_tensor(k) for k in fh.keys()}
            return _latent_from_flat(flat, meta) if meta is not None else None
        except Exception as e:  # noqa: BLE001
            print(f"[{TAG}] take {key[:8]}: saved latent unreadable ({e!r})", flush=True)
            return None

    def drop_pending(self, key):
        self._drain()
        try:
            os.remove(self._p(key, self.PENDING_EXT))
        except OSError:
            pass

    # -- read -------------------------------------------------------------
    def _get_latent(self, key):
        """The stored sampler latent, or None when this entry has none.

        None is always safe: the caller falls back to the pixel pin, which is
        what every cache hit did before latents were stored. Entries written by
        an older build simply have no sidecar, so they keep working.
        """
        path = self._p(key, LATENT_EXT)
        if not os.path.exists(path):
            return None
        try:
            # safetensors, deliberately: the previous format was torch.save,
            # and reading it back needed weights_only=False -- a pickle load of
            # a file on disk, which is the next thing a registry scanner
            # reaches for and is not something this pack needs. Nothing here is
            # unrepresentable as plain tensors plus a small JSON header.
            with safetensors.safe_open(path, framework="pt", device="cpu") as fh:
                meta = (fh.metadata() or {}).get("htc")
                if meta is None:
                    raise ValueError("sidecar has no htc header")
                flat = {k: fh.get_tensor(k) for k in fh.keys()}
            out = _latent_from_flat(flat, meta)
            if out is None:
                raise ValueError("sidecar header is a version this build "
                                 "does not read")
            return out
        except Exception as e:  # noqa: BLE001
            print(f"[{TAG}] hop {key[:8]}: cached latent unreadable ({e!r}); "
                  f"falling back to the pixel pin", flush=True)
            return None

    def get(self, key):
        """-> (imgs float32 [N,H,W,3], wav, sample_rate, latent|None) or None."""
        if not self.has(key):
            return None
        with open(self._p(key, META_EXT), encoding="utf-8") as fh:
            info = json.load(fh)
        n, hgt, wid = int(info["frames"]), int(info["height"]), int(info["width"])
        # Decode straight into the final float32 tensor in small 16-frame uint16
        # batches so we never allocate a second 1.5-6 GB full-clip staging copy.
        imgs = torch.empty((n, hgt, wid, 3), dtype=torch.float32)
        chunk = min(16, max(1, n))
        buf_np = np.empty((chunk, hgt, wid, 3), dtype=np.uint16)
        buf_t = torch.from_numpy(buf_np) if _FAST_U16 else None
        seen = 0
        pos = 0
        try:
            container = av.open(self._p(key, VIDEO_EXT))
            try:
                for frame in container.decode(container.streams.video[0]):
                    if seen >= n:                      # more frames than meta
                        seen += 1
                        break
                    buf_np[pos] = frame.to_ndarray(format=PIX_FMT)
                    pos += 1
                    seen += 1
                    if pos == chunk:
                        if buf_t is not None:
                            torch.div(buf_t.to(torch.float32), 65535.0, out=imgs[seen - pos:seen])
                        else:
                            imgs[seen - pos:seen].copy_(torch.from_numpy(buf_np.astype(np.float32) / 65535.0))
                        pos = 0
            finally:
                container.close()
        except Exception as e:                         # noqa: BLE001
            raise RuntimeError(f"{TAG}: FFV1 decode failed for hop {key}: {e}") from e
        if seen != n:
            # Same contract as the old byte-count check: a truncated or
            # over-long cache entry is a hard error, not a short clip, because
            # a hop silently missing its tail would poison every hop after it.
            raise RuntimeError(
                f"{TAG}: cached hop {key} decoded {seen} frame(s), expected {n}. "
                f"Delete the cache entry and re-render.")
        if pos:
            if buf_t is not None:
                torch.div(buf_t[:pos].to(torch.float32), 65535.0, out=imgs[seen - pos:seen])
            else:
                imgs[seen - pos:seen].copy_(torch.from_numpy(buf_np[:pos].astype(np.float32) / 65535.0))
        wav = torch.from_numpy(np.load(self._p(key, AUDIO_EXT)))
        os.utime(self._p(key, VIDEO_EXT), None)  # LRU touch
        return imgs, wav, int(info["sample_rate"]), self._get_latent(key)

    def sound(self, key):
        """An entry's whole sound and its sample rate, without its frames."""
        info = self.meta(key)
        if info is None or not self.has(key):
            return None
        return torch.from_numpy(np.load(self._p(key, AUDIO_EXT))), int(info["sample_rate"])

    def clip(self, key, a, b):
        """Frames [a, b) of an entry as get() gives them, plus its whole sound, sample rate and
        latent. A sand_tie take is one entry of a whole film: get() would hold all of it."""
        info = self.meta(key)
        if info is None or not self.has(key):
            return None
        a, b = max(0, int(a)), min(int(info["frames"]), int(b))
        imgs = torch.empty((b - a, int(info["height"]), int(info["width"]), 3), dtype=torch.float32)
        got = 0
        with av.open(self._p(key, VIDEO_EXT)) as container:
            vstream = container.streams.video[0]
            vstream.thread_type = "AUTO"
            vstream.thread_count = 2
            for i, frame in enumerate(container.decode(vstream)):
                if i >= b:
                    break
                if i >= a:
                    imgs[i - a] = torch.from_numpy(
                        frame.to_ndarray(format=PIX_FMT).astype(np.float32) / 65535.0)
                    got += 1
        if got != b - a:
            raise RuntimeError(f"{TAG}: cached hop {key} holds {got} of the frames {a}-{b}. "
                               "Delete the cache entry and re-render.")
        return (imgs, torch.from_numpy(np.load(self._p(key, AUDIO_EXT))), int(info["sample_rate"]),
                self._get_latent(key))

    def frames(self, key, height, indices=None):
        """8-bit RGB frames of a cached hop, scaled to `height`, or None.

        For the timeline's pictures and previews, never for rendering: `get()`
        is the lossless path. Scaled while decoding and kept only at
        `indices` (all frames when None), so a 24-frame scrub sheet of a 10 s
        768p hop holds 24 small frames instead of the ~3 GB float copy `get()`
        builds.
        """
        self._drain()
        info = self.meta(key)
        if info is None or not self.has(key):
            return None
        n = int(info["frames"])
        hgt, wid = int(info["height"]), int(info["width"])
        th = max(2, min(int(height), hgt) // 2 * 2)
        tw = max(2, int(round(wid * th / float(hgt))) // 2 * 2)
        want = None if indices is None else {int(i) for i in indices if 0 <= int(i) < n}
        out = {}
        container = av.open(self._p(key, VIDEO_EXT))
        try:
            vstream = container.streams.video[0]
            vstream.thread_type = "AUTO"   # FFV1 slices: ~30% faster on 2 threads
            vstream.thread_count = 2
            for i, frame in enumerate(container.decode(vstream)):
                if i >= n:
                    break
                if want is not None and i not in want:
                    continue
                out[i] = frame.to_ndarray(width=tw, height=th, format="rgb24")
                if want is not None and len(out) == len(want):
                    break
        finally:
            container.close()
        if not out:
            return None
        order = sorted(out) if indices is None else [int(i) for i in indices if int(i) in out]
        return np.stack([out[i] for i in order])

    def audio(self, key):
        """`(waveform numpy, sample_rate)` of a cached hop, or None."""
        self._drain()
        info = self.meta(key)
        if info is None or not self.has(key):
            return None
        return np.load(self._p(key, AUDIO_EXT)), int(info["sample_rate"])

    def meta(self, key):
        """The entry's meta JSON, or None. Reads no frames."""
        self._drain()
        try:
            with open(self._p(key, META_EXT), encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    # -- shot locks -------------------------------------------------------
    # A locked shot reuses whatever it last rendered even when its inputs
    # change, so it needs a name that survives an edit -- the content key by
    # definition does not. The pointer maps a stable shot name to the key that
    # shot last produced.
    def _ptr(self, name):
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(name))
        return os.path.join(self.root, "ptr_" + safe + ".json")

    def set_pointer(self, name, key):
        self._drain()
        with open(self._ptr(name), "w", encoding="utf-8") as fh:
            json.dump({"key": key, "written": time.time()}, fh)

    def get_pointer(self, name):
        try:
            with open(self._ptr(name), encoding="utf-8") as fh:
                key = json.load(fh).get("key")
        except (OSError, ValueError):
            return None
        return key if key and self.has(key) else None

    # -- housekeeping -----------------------------------------------------
    def entries(self):
        self._drain()
        out = []
        names = os.listdir(self.root)
        have_video = {fn[: -len(VIDEO_EXT)] for fn in names if fn.endswith(VIDEO_EXT)}
        # Latent-only entries (put_latent) have no .mkv: listed by their latent
        # so the sweep can evict them too. Pending take latents end in
        # PENDING_EXT and are not entries.
        latent_only = {fn[: -len(LATENT_EXT)] for fn in names
                       if fn.endswith(LATENT_EXT) and not fn.endswith(self.PENDING_EXT)
                       and fn[: -len(LATENT_EXT)] not in have_video
                       and fn[: -len(LATENT_EXT)] + META_EXT in names}
        extra = _hop_fix.extra_bytes(self.root, names)
        for key in sorted(have_video) + sorted(latent_only):
            main = VIDEO_EXT if key in have_video else LATENT_EXT
            try:
                st = os.stat(self._p(key, main))
            except OSError:
                continue
            if main == LATENT_EXT:
                try:
                    st = os.stat(self._p(key, META_EXT))   # LRU touch lands here
                except OSError:
                    continue
            size = (0 if main == LATENT_EXT else st.st_size) + extra.get(key, 0)
            for e in (AUDIO_EXT, META_EXT, LATENT_EXT, LEGACY_LATENT_EXT):
                try:
                    size += os.path.getsize(self._p(key, e))
                except OSError:
                    pass
            out.append((key, size, st.st_mtime))
        return out

    def sweep(self, keep=()):
        """Evict least-recently-used entries until under budget.

        `keep` names hops this run still needs, so a budget smaller than one
        chain cannot delete the hop that is about to be read back.
        """
        items = self.entries()
        total = sum(s for _, s, _ in items)
        if total <= self.budget:
            return 0
        keep = set(keep)
        freed = 0
        # hops with a kept fix go last: the fix is work the next run would not redo
        for key, size, _ in sorted(items, key=lambda r: (bool(_hop_fix.names(self, r[0])), r[2])):
            if total - freed <= self.budget:
                break
            if key in keep:
                continue
            for e in (VIDEO_EXT, AUDIO_EXT, META_EXT, LATENT_EXT,
                      LEGACY_LATENT_EXT):
                try:
                    os.remove(self._p(key, e))
                except OSError:
                    pass
            _hop_fix.drop_all(self.root, key)
            freed += size
        if freed:
            print(f"[{TAG}] cache: evicted {freed / 1024 ** 3:.2f} GB "
                  f"(budget {self.budget / 1024 ** 3:.1f} GB)", flush=True)
        return freed
