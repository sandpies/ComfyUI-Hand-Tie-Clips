"""One read-only endpoint: the vocabulary the editor draws its dropdowns from.

The alternative is a copy of `VOCAB` in JavaScript, and a copy is a second source
of truth that goes stale the first time a phrase is improved. `directives.py`
exists precisely so that improving a sentence improves every plan ever written;
duplicating those strings in the UI would undo that.

It also ships the *prose* each option compiles to, not just the option names, so
the editor can show what a directive actually puts in front of the encoder. That
is the whole answer to "I don't know how any of this works at a glance".

Since 2026-08-28 this module also carries the reference *files*: `POST
/h3_ref_chain/upload` streams dropped media into `<input>/h3_refs`, and `GET
/h3_ref_chain/files` lists what is there. Those replaced the nine `ref_image_N`
IMAGE sockets, which were most of a 16-socket column.

Everything that decides *where bytes land* lives in `media.py`, not here: one
prefix-checked resolver used by both the route and the loaders, so there is a
single place to be wrong about it. The route itself never joins a path.

Since 2026-08-30 it also carries the optional plan writer: `GET/POST
/h3_ref_chain/llm` reads and saves the local chat-server settings, and `POST
/h3_ref_chain/plan` runs the generate-validate-repair loop in `planner.py`.
Those are the only places in the pack that touch the network, and none of them
is reachable from a graph execution -- the button writes JSON into a widget,
and queueing reads the widget. `llm` and `planner` are imported inside the
handlers rather than at module scope so a broken or absent aiohttp client
cannot stop the pack from loading.
"""

import hashlib as _hashlib
import hmac as _hmac
import json as _json
import os as _os
import re
import secrets as _secrets

from . import directives as _d
from . import media as _media
from . import refs as _refs
from . import waveform as _waveform

TAG = "HandTieClips"
ROUTE = "/h3_ref_chain/vocab"
UPLOAD_ROUTE = "/h3_ref_chain/upload"
FILES_ROUTE = "/h3_ref_chain/files"
PEAKS_ROUTE = "/h3_ref_chain/peaks"
REFMOD_EST_ROUTE = "/h3_ref_chain/refmod_estimate"
REFMOD_PLAN_ROUTE = "/h3_ref_chain/refmod_plan"
REFMOD_THUMB_ROUTE = "/h3_ref_chain/refmod_thumb"
REFMOD_INSPECT_ROUTE = "/h3_ref_chain/refmod_inspect"
REFMOD_UPDATE_ROUTE = "/h3_ref_chain/refmod_update"
REFMOD_PREVIEW_MASK_ROUTE = "/h3_ref_chain/refmod_preview_mask"
REFMOD_CAPTION_ROUTE = "/h3_ref_chain/refmod_caption"
LLM_ROUTE = "/h3_ref_chain/llm"
PLAN_ROUTE = "/h3_ref_chain/plan"
SWAP_PLAN_ROUTE = "/h3_ref_chain/swap_plan"
SWAP_DESCRIBE_ROUTE = "/h3_ref_chain/swap_describe"
STANDARD_ROUTE = "/h3_ref_chain/standard"
UNLOAD_ROUTE = "/h3_ref_chain/llm/unload"
HOP_SPRITE_ROUTE = "/h3_ref_chain/hop_sprite"
HOP_CACHE_ROUTE = "/h3_ref_chain/hop_cache"
HOP_CLIP_ROUTE = "/h3_ref_chain/hop_clip"
HOP_FIX_ROUTE = "/h3_ref_chain/hop_fix"
SEAM_CLIP_ROUTE = "/h3_ref_chain/seam_clip"
MONITOR_ROUTE = "/h3_ref_chain/monitor"
MONITOR_STATE_ROUTE = "/h3_ref_chain/monitor/state"
MV_CAPS_ROUTE = "/h3_ref_chain/mv/capabilities"
MV_IDEATE_ROUTE = "/h3_ref_chain/mv/ideate"
MV_SONGMAP_ROUTE = "/h3_ref_chain/mv/song_map"
MV_SONGMAP_STATUS_ROUTE = "/h3_ref_chain/mv/song_map_status"
MV_SOLVE_ROUTE = "/h3_ref_chain/mv/solve"
MV_GRAPH_ROUTE = "/h3_ref_chain/mv/build_graph"
MV_EXTRACT_FRAME_ROUTE = "/h3_ref_chain/mv/extract_frame"
SWAP_PICK_ROUTE = "/h3_ref_chain/swap/pick_frames"
EXTEND_PROBE_ROUTE = "/h3_ref_chain/extend/probe"
SWAP_PAINT_PROMPT_ROUTE = "/h3_ref_chain/swap/paint_prompt"
SWAP_CHECK_PIN_ROUTE = "/h3_ref_chain/swap/check_pin"
SWAP_TRACK_SUMMARY_ROUTE = "/h3_ref_chain/swap/track_summary"
SWAP_PLAN_PINS_ROUTE = "/h3_ref_chain/swap/plan_pins"
SWAP_PREP_CROP_ROUTE = "/h3_ref_chain/swap/prep_crop"
SWAP_STITCH_CROP_ROUTE = "/h3_ref_chain/swap/stitch_crop"
MV_IMPORT_ROUTE = "/h3_ref_chain/mv/import_output"
STEERING_DIALS_ROUTE = "/h3_ref_chain/dials/list"
LLM_SCAN_ROUTE = "/h3_ref_chain/llm/scan"
AGENT_STATE_ROUTE = "/h3_ref_chain/agent/state"
AGENT_CHAT_ROUTE = "/h3_ref_chain/agent/chat"
AGENT_STOP_ROUTE = "/h3_ref_chain/agent/stop"
AGENT_CONNECT_ROUTE = "/h3_ref_chain/agent/connect"
AGENT_MCP_ROUTE = "/h3_ref_chain/agent/mcp"

AGENT_TOKEN_FILE = "htc_agent_token.json"

# Scrub sheets for the timeline, keyed (hop key, n). A hop key names content,
# so an entry can never go stale -- only the cache behind it can vanish, and
# then the route says so. Cleared wholesale, like _PEAKS; ~90 KB each.
_SPRITES = {}
_SPRITES_MAX = 64

# Decoded waveform summaries, keyed (name, mtime, n).
#
# mtime is in the key for the same reason `media.stamp` puts it in IS_CHANGED:
# a filename is a stable input even when the bytes behind it change, and a trim
# bar drawn from the previous file is a bar that lies about where the beats are.
#
# Cleared wholesale rather than evicted one at a time. The entries are ~1.5 KB
# and the working set is however many references one chain uses, so an LRU would
# be more machinery than the thing it manages.
_PEAKS = {}
_PEAKS_MAX = 48

# A batch of stills is a handful; this is a guard against a runaway multipart
# body, not a considered product limit.
MAX_UPLOAD_FILES = 32
MAX_UPLOAD_BYTES = 256 * 1024 * 1024


def _secs_or_none(value):
    """A positive trim point, or None for unset / 0 / junk."""
    try:
        out = float(value or 0)
    except (TypeError, ValueError):
        return None
    return out if out > 0 else None


def _songmap_summary(m):
    """The song map as the card wants it: the trustworthy part big, the
    uncertain part explicitly marked as uncertain.

    The bar grid is measured and reliable. Section detection is 4/9 on the
    headliner set and 2/9 with listening, so sections are SUGGESTIONS the user
    confirms or moves -- the card must not present them as measurements. And the
    whole map carries per-bar features nobody reads, so it is trimmed here
    rather than posted over a websocket.
    """
    def _f(v):
        try:
            return round(float(v), 3)
        except (TypeError, ValueError):
            return None

    secs = []
    for s in (m.get("sections") or [])[:12]:
        if not isinstance(s, dict):
            continue
        from_val = s.get("from_s") if s.get("from_s") is not None else s.get("s")
        secs.append({"bar": s.get("bar"), "from": _f(from_val),
                     "to": _f(s.get("to_s")),
                     "kind": str(s.get("kind") or ""),
                     "why": str(s.get("why") or "")[:80],
                     "confidence": _f(s.get("confidence"))})
    raw_lines = []
    for x in (m.get("lines") or [])[:24]:
        if isinstance(x, dict):
            txt = str(x.get("text") or "").strip()
            if txt:
                raw_lines.append(f"[{float(x.get('a') or 0.0):.1f}s] {txt}")
        elif str(x or "").strip():
            raw_lines.append(str(x))
    steady_val = _f(m.get("steady"))
    if steady_val is None and m.get("grid"):
        steady_val = str(m.get("grid"))
    drift_val = m.get("grid_drift_f") if m.get("grid_drift_f") is not None else m.get("drift_f")
    return {
        "bpm": _f(m.get("bpm")),
        "bar_s": _f(m.get("bar_s")),
        "beats_per_bar": m.get("beats_per_bar"),
        "dur": _f(m.get("dur")),
        # Steadiness and drift say whether the GRID can be trusted. A song that
        # wanders is why a cut lands off the bar, and the user should see that
        # before blaming the solver.
        "steady": steady_val,
        "grid_drift_f": _f(drift_val),
        "sections": secs,
        "sections_confidence":
            "measured 4/9, 2/9 with listening - confirm or move them",
        "lines": raw_lines,
    }


def _pinned_refs(raw, limit):
    """Rail rows from the Write-plan POST. Only rows with a tag and a file."""
    out = []
    if not isinstance(raw, list):
        return out
    for r in raw:
        if not isinstance(r, dict):
            continue
        tag = str(r.get("tag") or "").lstrip("@").strip()
        fname = str(r.get("file") or "").strip()
        voice = str(r.get("voice") or "").strip() or None
        if not tag or (not fname and not voice):
            continue
        subj = r.get("subject")
        try:
            subj = int(subj) if subj not in (None, "", False) else None
        except (TypeError, ValueError):
            subj = None
        # `mp` rides along so planner._restore_rail_only can put it back on the
        # written register. The model is never shown it and cannot author it,
        # but Accept overwrites the rail with what comes back, so a cap that
        # does not survive this round trip is a cap the next write deletes.
        try:
            mp = float(r.get("mp") or 0) or None
        except (TypeError, ValueError):
            mp = None
        try:
            qwen_mp = float(r.get("qwen_mp") or 0) or None
        except (TypeError, ValueError):
            qwen_mp = None
        # `source` / `strength` / `voice` ride for the same reason as `mp`:
        # planner.RAIL_ONLY_FIELDS puts them back. Defaults go up as None so a
        # plain still does not come back with `source: image` written on it.
        source = "refmod" if str(r.get("source") or "") == "refmod" else None
        try:
            strength = float(r["strength"]) if r.get("strength") not in (
                None, "") else None
        except (TypeError, ValueError):
            strength = None
        if strength == 1.0:
            strength = None
        inherited_voice = str(r.get("inherited_voice") or "").strip() or None
        if not voice and not inherited_voice and source == "refmod" and fname:
            try:
                from . import refmod as _refmod
                inherited_voice = str(
                    (_refmod.stored_voice(fname) or {}).get("file") or ""
                ).strip() or None
            except Exception:
                inherited_voice = None
        out.append({
            "tag": tag,
            "file": fname,
            "subject": subj,
            "retention": str(r.get("retention") or ""),
            "desc": str(r.get("desc") or ""),
            "mp": mp,
            "qwen_mp": qwen_mp,
            "source": source,
            "strength": strength,
            "voice": voice,
            "inherited_voice": inherited_voice,
            # None rather than 0, as for `mp`: 0 is "untrimmed", and an unset
            # field must come back absent, not written as a zero.
            "voice_start": _secs_or_none(r.get("voice_start")),
            "voice_end": _secs_or_none(r.get("voice_end")),
        })
        if len(out) >= int(limit):
            break
    return out


def _speed_mode_table():
    """`SPEED_MODES`, flattened so every mode names every key any mode touches.

    `SPEED_MODES["regular"]` is `{}` -- run() reads a missing key as "leave the
    widget alone", which is right for a server-side override but wrong for a
    panel that WRITES: picking turbo then regular would leave refine_head on
    the turbo value with the dial claiming regular. So each mode is filled out
    with the widget's own INPUT_TYPES default for anything it does not set, and
    the editor stamps the row whole.

    Served rather than retyped in JS for the reason the vocab route exists at
    all: a second copy of the table is a second thing to get wrong, and this
    one decides what renders.
    """
    from .h3_ref_chain import SPEED_MODES, HandTieClips
    opt = HandTieClips.INPUT_TYPES().get("optional") or {}

    def _default(name):
        spec = opt.get(name)
        return (spec[1] if spec and len(spec) > 1 else {}).get("default")

    keys = sorted({k for row in SPEED_MODES.values() for k in row})
    table = {}
    for mode, row in SPEED_MODES.items():
        filled = {}
        for k in keys:
            v = row.get(k, _default(k))
            if v is not None:
                filled[k] = v
        table[mode] = filled
    return table


def _payload():
    from .h3_ref_chain import (
        ASPECTS, DURATION_FRAMES, OVERLAP_FRAMES, RESOLUTIONS, FPS, _canvas)
    # Imported here, not at module top, for the same reason h3_ref_chain is:
    # planner reads the prompt pack off disk and pulls in the rest of this
    # module, so a top-level import is a cycle.
    from . import planner as _planner

    return {
        # axis -> option -> the sentence it compiles to. Order matters: AXES is
        # the order directive_prose concatenates in, so the UI shows them in the
        # order the encoder reads them.
        "axes": list(_d.AXES),
        "vocab": {axis: dict(opts) for axis, opts in _d.VOCAB.items()},
        "defaults": dict(_d.DEFAULTS),
        "establish": _d.ESTABLISH,
        # join has nothing to attach to on the first hop; the editor hides it
        # there to match directive_prose's hop_index == 0 skip.
        "join_axis": "join",

        "retention": dict(_refs.RETENTION),
        "max_ref_images": _refs.MAX_REF_IMAGES,
        "refs_subdir": _media.REFS_SUBDIR,
        "image_exts": sorted(_media.IMAGE_EXTS),
        "video_exts": sorted(_media.VIDEO_EXTS),
        "audio_exts": sorted(_media.AUDIO_EXTS),
        "ref_fields": list(_refs.REF_FIELDS),
        "ref_sources": list(_refs.SOURCES),
        "subject_fields": list(_refs.SUBJECT_FIELDS),

        # mode -> widget -> value the run panel stamps when you pick it.
        "speed_modes": _speed_mode_table(),

        "durations": {k: v for k, v in DURATION_FRAMES.items()},
        "overlaps": {k: v for k, v in OVERLAP_FRAMES.items()},
        # Resolved here rather than in the editor. The size is a function of two
        # combo labels, an area cap and a 32 px grid; a second implementation in
        # JavaScript is a second place for it to be wrong, and the run panel's
        # digest would be the thing quietly disagreeing with what rendered.
        "canvas": {res: {asp: list(_canvas(res, asp)) for asp in ASPECTS}
                   for res in RESOLUTIONS},
        "fps": FPS,

        # Duration label -> the beat's own word/line band, parsed out of the
        # writer's prompt by planner.beat_table(). The shot cards print
        # "47 / 35-60 words" under every beat, and that band is the SAME table
        # the model was given -- read from the prompt, not restated, so the
        # number the user is judged against cannot drift from the number the
        # model was asked for. Labels are whitespace-normalised here because
        # the prompt's table is aligned with spaces ("8 s" vs "8  s").
        "beat_table": {k: list(v) for k, v in _planner.beat_table().items()},
    }


async def _writer_ready(auto_wake=True):
    """(True, "") when the writer can answer, else (False, why). Wakes it when it may."""
    from . import llm as _llm
    from .htc_sandtie.routes import ensure_writer_ready
    ok, note = await ensure_writer_ready(_llm, auto_wake=auto_wake)
    return ok, "" if ok else note


def _writer_refusal(why):
    """`waiting` tells the panel to send the same request again after the render."""
    from . import llm as _llm
    out = {"ok": False, "error": str(why)}
    if str(why) == _llm.RENDER_BUSY or _llm.render_blocks():
        out.update(waiting="render", error=_llm.RENDER_BUSY)
    return out


async def _stoppable(turn, coro):
    """A long answer can be stopped: the panel names its request, `_STOP_ROUTE` cancels it."""
    from . import llm as _llm
    return await _llm.stoppable(turn, coro)


def _register_vocab_media_routes(instance, web):
    @instance.routes.get(ROUTE)
    async def _vocab(_request):
        try:
            return web.json_response(_payload())
        except Exception as exc:  # a broken payload must not take the server down
            print(f"[{TAG}] vocab route failed: {exc!r}", flush=True)
            return web.json_response({"error": str(exc)}, status=500)

    @instance.routes.get(FILES_ROUTE)
    async def _files(request):
        """What is already in the reference folder, for the editor's picker."""
        import asyncio

        try:
            folder = request.rel_url.query.get("folder") or ""
            if folder == "refmods":
                from . import refmod as _refmod
                # Off the event loop: the walk opens every LoRA header, and run
                # inline it froze websockets and /view until it finished (issue #1).
                files = await asyncio.get_running_loop().run_in_executor(
                    None, _refmod.listing)
                return web.json_response({"ok": True, "files": files})
            kinds = request.rel_url.query.get("kinds") or ""
            want = {k.strip() for k in kinds.split(",") if k.strip()} or None
            files = await asyncio.get_running_loop().run_in_executor(
                None, _media.listing, want)
            return web.json_response({"ok": True, "files": files})
        except Exception as exc:
            print(f"[{TAG}] files route failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    @instance.routes.post(PEAKS_ROUTE)
    async def _peaks(request):
        """A waveform summary for the trim bar: `{peaks: [...], seconds}`.

        The decode runs in an executor, NOT on this coroutine. These handlers
        share ComfyUI's event loop, and decoding a three-minute file on it
        freezes the canvas, the queue and the progress bar together -- the same
        constraint `llm.py`'s docstring spells out for the writer.
        """
        import asyncio

        try:
            body = await request.json()
        except Exception:
            body = {}
        name = str((body or {}).get("name") or "").strip()
        n = (body or {}).get("n") or _waveform.DEFAULT_N

        path = _media.resolve(name, kinds={"audio", "video"})
        if path is None:
            # Not an error the panel can act on -- the file is simply gone, and
            # the picker already says so. A flat line draws an empty bar.
            return web.json_response({"ok": True, "peaks": [], "seconds": 0.0})

        try:
            mtime = _os.path.getmtime(path)
        except OSError:
            mtime = 0.0
        key = (name, mtime, int(n))
        hit = _PEAKS.get(key)
        if hit is not None:
            return web.json_response({"ok": True, "peaks": hit[0],
                                      "seconds": hit[1], "cached": True})

        def work():
            audio = _media.load_audio(name)
            if audio is None:
                # A video with no audio track, or a file PyAV cannot open. The
                # bar still has to position its grips, so report the duration
                # even when there is nothing to draw.
                return [], 0.0
            return _waveform.peaks(audio, n)

        try:
            got = await asyncio.get_running_loop().run_in_executor(None, work)
        except Exception as exc:
            print(f"[{TAG}] peaks route failed for {name!r}: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

        if len(_PEAKS) >= _PEAKS_MAX:
            _PEAKS.clear()
        _PEAKS[key] = got
        return web.json_response({"ok": True, "peaks": got[0], "seconds": got[1]})

    @instance.routes.post(UPLOAD_ROUTE)
    async def _upload(request):
        """Stream dropped media into the reference folder.

        Multipart, not JSON+base64: a batch of stills should not be inflated by
        a third and held in memory twice on the way through the browser. The
        destination is fixed -- `media.refs_dir()` -- so a filename can only
        ever name a file *inside* it, and `media.resolve` re-checks that on the
        way back out.
        """
        if not (request.content_type or "").startswith("multipart/"):
            return web.json_response(
                {"ok": False, "error": "expected multipart/form-data"}, status=400)
        try:
            reader = await request.multipart()
        except Exception as exc:
            return web.json_response(
                {"ok": False, "error": f"bad multipart: {exc}"}, status=400)

        dest = _media.refs_dir(create=True)
        saved, skipped, total = [], [], 0
        try:
            while True:
                part = await reader.next()
                if part is None:
                    break
                if not getattr(part, "filename", None):
                    continue
                if len(saved) >= MAX_UPLOAD_FILES:
                    skipped.append(f"{part.filename}: batch limit "
                                   f"{MAX_UPLOAD_FILES} reached")
                    break
                # Basename only, and the extension has to be one we can open.
                # Rejecting here means nothing unreadable is ever written.
                name = _os.path.basename(part.filename or "")
                kind = _media.kind_of(name)
                if kind is None:
                    skipped.append(f"{name}: not an image, video or audio file")
                    continue
                size = 0
                digest = _hashlib.sha256()
                temp = _os.path.join(
                    dest, f".upload_{_os.getpid()}_{len(saved)}.part")
                try:
                    # D1i: hashed WHILE it streams, so a duplicate costs one
                    # pass rather than a write followed by a read. The bytes
                    # land on a temp name first, because a dedup decision
                    # cannot be made until the last byte.
                    with open(temp, "wb") as fh:
                        while True:
                            chunk = await part.read_chunk()
                            if not chunk:
                                break
                            size += len(chunk)
                            total += len(chunk)
                            if total > MAX_UPLOAD_BYTES:
                                raise ValueError("upload too large")
                            digest.update(chunk)
                            fh.write(chunk)
                except Exception:
                    # A partial file is worse than no file: it would list in
                    # the picker and fail to open.
                    try:
                        _os.remove(temp)
                    except OSError:
                        pass
                    raise

                # D1i: dedup by CONTENT, not by name. `unique_path` only
                # ever appended _1, _2, -- so dropping the same picture
                # twice left photo.png AND photo_1.png forever. Two files
                # with the same bytes ARE the same file here: nothing reads
                # a path back out, only a name, and the name is the store.
                #
                # The existing file is kept, never replaced. If the author
                # has already wired photo.png into a plan, overwriting the
                # bytes under that name would silently change what their
                # film renders from.
                hexed = digest.hexdigest()
                same = _media.find_by_hash(dest, hexed)
                if same:
                    try:
                        _os.remove(temp)
                    except OSError:
                        pass
                    print(f"[{TAG}] {name}: identical to {same}, not copied "
                          f"again", flush=True)
                    saved.append({"name": same, "size": size,
                                  "kind": kind, "deduped": True})
                    continue

                # The temp file BECOMES the real one only now, and only when
                # it is genuinely new -- which is what lets an upload land
                # under the name it asked for instead of always a suffix.
                path = _media.claim_for_hash(dest, name, hexed)
                try:
                    _os.replace(temp, path)
                except OSError:
                    # Another upload took the name between the check and
                    # here. Never overwrite it.
                    path = _media.unique_path(dest, name)
                    _os.replace(temp, path)
                w = h = 0
                if kind == "image":
                    path, w, h = _media.shrink_image(path)
                    # Oversized images re-encode on disk, changing their bytes
                    # and sha256. Re-check content hash post-shrink so dropping
                    # the same large picture twice dedups against the shrunk
                    # copy instead of spawning _1, _2, _3 clones forever.
                    shrunk_hex = _media._hash_of(path)
                    if shrunk_hex and shrunk_hex != hexed:
                        dup = _media.find_by_hash(
                            dest, shrunk_hex, exclude=_os.path.basename(path))
                        if dup:
                            try:
                                _os.remove(path)
                            except OSError:
                                pass
                            print(f"[{TAG}] {name}: shrunk copy identical to "
                                  f"{dup}, not kept", flush=True)
                            saved.append({"name": dup, "size": size,
                                          "kind": kind, "deduped": True})
                            continue
                saved.append({"name": _os.path.basename(path), "kind": kind,
                              "width": w, "height": h, "bytes": size})
        except Exception as exc:
            print(f"[{TAG}] upload failed: {exc!r}", flush=True)
            return web.json_response(
                {"ok": False, "error": str(exc), "files": saved}, status=400)

        if saved:
            print(f"[{TAG}] uploaded {len(saved)} reference file(s) -> "
                  + ", ".join(f["name"] for f in saved), flush=True)
        for note in skipped:
            print(f"[{TAG}] upload skipped {note}", flush=True)
        return web.json_response({"ok": True, "files": saved, "skipped": skipped})

    @instance.routes.get(STEERING_DIALS_ROUTE)
    async def _steering_dials_list(_request):
        import asyncio
        from . import steering_dials as _sd

        try:
            loop = asyncio.get_running_loop()
            items = await loop.run_in_executor(None, _sd.dial_catalog_info)
            axes = await loop.run_in_executor(None, _sd.axis_files)
            return web.json_response({"ok": True, "dials": items, "axes": axes})
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(exc), "dials": []})


def _register_refmod_routes(instance, web):
    @instance.routes.post(REFMOD_EST_ROUTE)
    async def _refmod_estimate(request):
        """Price a mod_plan before it is built: canvas, frames, tokens.

        The builder's own `canvas_for_hw` and `frame_tokens` answer this, so
        the panel never carries a second copy of the sizing rules. Stills are
        exact. A clip's latent frame count is the VAE's to decide, so this
        reports its pixel frames and says so rather than guessing a ratio.
        """
        try:
            from . import refmod as _refmod

            body = await request.json()
            stills, clip, voice = _refmod.parse_mod_plan({
                "stills": body.get("stills") or [],
                "clip": body.get("clip") or None,
                "voice": body.get("voice") or "",
            })
            layout = str(body.get("layout") or "separate_pictures").strip()
            first = stills[0] if stills else (clip or {}).get("file")
            if not first:
                return web.json_response({"ok": True, "empty": True})
            size = _media.probe_size(first)
            if size is None:
                return web.json_response(
                    {"ok": False,
                     "error": _refmod.source_problem(first) or
                              f"{first} could not be measured"})
            tw, th = _refmod.canvas_for_hw(size[1], size[0])
            per = _refmod.frame_tokens(tw, th)
            if layout == "separate_pictures":
                still_tokens = 0
                for sn in stills:
                    ss = _media.probe_size(sn)
                    if ss is not None:
                        stw, sth = _refmod.canvas_for_hw(ss[1], ss[0])
                        still_tokens += _refmod.frame_tokens(stw, sth)
            else:
                still_tokens = len(stills) * per
            out = {
                "ok": True,
                "layout": layout,
                "canvas": [tw, th],
                "per_frame_tokens": per,
                "stills": len(stills),
                "still_tokens": still_tokens,
                "problems": [_refmod.source_problem(n) or
                             f"{n} could not be read"
                             for n in stills
                             if _media.probe_size(n) is None],
                "voice": voice,
            }
            if clip:
                n = _media.probe_frames(clip["file"], clip["start"],
                                        clip["end"], clip["frames"])
                if n is None:
                    out["problems"] = out["problems"] + [
                        _refmod.source_problem(clip["file"], ("video",)) or
                        f"{clip['file']} could not be read"]
                else:
                    snapped = n
                    while snapped % 17 != 5 and snapped > 0:
                        snapped -= 1
                    out["clip_frames"] = snapped
                    out["clip_dropped"] = n - snapped
            if voice and _media.resolve(voice) is None:
                out["problems"] = out["problems"] + [
                    _refmod.source_problem(voice, ("audio",)) or
                    f"{voice} could not be read"]
            return web.json_response(out)
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(exc)})

    @instance.routes.post(REFMOD_PLAN_ROUTE)
    async def _refmod_plan(request):
        """The sources a saved RefMod was built from: `{ok, plan}`.

        Header read only -- no tensor is loaded and no VAE is touched, so
        this is cheap enough to call while the name field is being typed.
        An older mod, or one built through the sockets, answers `{}`; the
        panel shows that as "no source list", never as an error.
        """
        try:
            from . import refmod as _refmod

            body = await request.json()
            name = str(body.get("name") or "").strip()
            if not name:
                return web.json_response({"ok": True, "plan": {}})
            path = _refmod.resolve(name)
            return web.json_response(
                {"ok": True, "plan": _refmod.stored_plan(name),
                 "description": _refmod.description_of(
                     _refmod.read_meta(path) if path else None),
                 "inspect": _refmod.inspect_refmod(name)})
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(exc)})

    @instance.routes.get(REFMOD_THUMB_ROUTE)
    async def _refmod_thumb(request):
        import asyncio
        from . import refmod as _refmod

        name = str(request.rel_url.query.get("name") or "").strip()
        if not name:
            return web.Response(status=400, text="missing name")
        try:
            member = int(request.rel_url.query.get("member") or 0)
        except Exception:
            member = 0
        try:
            width = int(request.rel_url.query.get("w") or 192)
        except Exception:
            width = 192
        try:
            jpg = await asyncio.get_running_loop().run_in_executor(
                None, lambda: _refmod.thumb_bytes(name, member_idx=member, width=width))
            if not jpg:
                return web.Response(status=404, text="no preview")
            return web.Response(body=jpg, content_type="image/jpeg",
                                headers={"Cache-Control": "public, max-age=120"})
        except Exception as exc:  # noqa: BLE001
            return web.Response(status=404, text=str(exc))

    @instance.routes.get(REFMOD_INSPECT_ROUTE)
    async def _refmod_inspect(request):
        import asyncio
        from . import refmod as _refmod

        name = str(request.rel_url.query.get("name") or "").strip()
        if not name:
            return web.json_response({"ok": False, "error": "missing name"}, status=400)
        try:
            info = await asyncio.get_running_loop().run_in_executor(
                None, lambda: _refmod.inspect_refmod(name))
            if not info:
                return web.json_response({"ok": False, "error": f"{name} not found or not a RefMod"}, status=404)
            return web.json_response({"ok": True, **info})
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    @instance.routes.post(REFMOD_UPDATE_ROUTE)
    async def _refmod_update(request):
        import asyncio
        from . import refmod as _refmod

        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "expected JSON"}, status=400)
        body = body if isinstance(body, dict) else {}
        name = str(body.get("name") or "").strip()
        action = str(body.get("action") or "meta").strip().lower()
        if not name:
            return web.json_response({"ok": False, "error": "missing name"}, status=400)
        try:
            def _do():
                if action == "remove_member":
                    _refmod.remove_member(name, int(body.get("member_idx") or 0))
                else:
                    _refmod.update_meta(name, body)
                return _refmod.inspect_refmod(name), _refmod.listing()
            info, files = await asyncio.get_running_loop().run_in_executor(None, _do)
            return web.json_response({"ok": True, "inspect": info, "files": files})
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    @instance.routes.post(REFMOD_PREVIEW_MASK_ROUTE)
    async def _refmod_preview_mask(request):
        import asyncio
        from . import refmod as _refmod

        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "expected JSON"}, status=400)
        body = body if isinstance(body, dict) else {}
        image_name = str(body.get("image") or "").strip()
        if not image_name:
            return web.json_response({"ok": False, "error": "missing image"}, status=400)
        try:
            png = await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: _refmod.preview_mask_png(
                    image_name,
                    subject_mask=str(body.get("subject_mask") or "auto_rembg"),
                    background_retention=float(body.get("background_retention") or 0.0),
                    background_mode=str(body.get("background_mode") or "blur_bg"),
                    crop_margin=float(body.get("crop_margin") or 0.0),
                ))
            return web.Response(body=png, content_type="image/png")
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    @instance.routes.post(REFMOD_CAPTION_ROUTE)
    async def _refmod_caption(request):
        """Auto-caption staged RefMod stills or stored RefMod `looks` via the active VLM."""
        import asyncio
        from . import llm as _llm
        from . import refmod as _refmod
        from .htc_sandtie import vision_cv as _vcv

        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "expected JSON"}, status=400)
        body = body if isinstance(body, dict) else {}
        name = str(body.get("name") or "").strip()
        stills = [str(s).strip() for s in (body.get("stills") or []) if str(s or "").strip()]
        role = str(body.get("role") or "identity").strip().lower()
        auto_wake = bool(body.get("auto_wake", True))
        save_meta = bool(body.get("save_meta", False))
        unload_after = bool(body.get("unload_after", False))

        def _gather_urls():
            urls = []
            for s in stills[:4]:
                p = _media.resolve(s, kinds={"image"})
                if p:
                    try:
                        urls.append(_vcv.encode_image_mp(p, mp=2.0))
                    except Exception:
                        u = _media.vision_data_url(s)
                        if u:
                            urls.append(u)
            if not urls and name:
                urls = _refmod.vision_data_urls(name, max_images=4, max_side=1024)
            return urls

        urls = await asyncio.get_running_loop().run_in_executor(None, _gather_urls)
        if not urls:
            return web.json_response(
                {"ok": False, "error": "Add a still or select a stored RefMod with looks first."},
                status=400,
            )

        ready, why = await _writer_ready(auto_wake)
        if not ready:
            return web.json_response(_writer_refusal(why))
        conn = _llm.load_conn()

        try:
            found = await _llm.models(conn["server_url"])
        except Exception:
            found = []
        if not conn.get("model") or (found and not any(m.get("id") == conn.get("model") for m in found if isinstance(m, dict))):
            loaded = [m for m in found if isinstance(m, dict) and m.get("loaded") is True]
            pick = loaded[0] if loaded else (found[0] if found and isinstance(found[0], dict) else None)
            if pick and pick.get("id"):
                conn["model"] = str(pick["id"])
        if not conn.get("model"):
            return web.json_response({"ok": False, "error": "No LLM model selected — open LLM Settings and pick one."})

        prompt_key = _vcv.canonical_caption_role(role)
        strip_studio = prompt_key in ("subject", "auto", "wardrobe", "bodyshape")
        prompt_txt = _vcv.build_caption_prompt(prompt_key, n_images=len(urls))

        content = [{"type": "text", "text": prompt_txt}]
        for u in urls:
            content.append({"type": "image_url", "image_url": {"url": u}})
        msgs = [{"role": "user", "content": content}]

        try:
            raw = await _llm.complete(
                conn["server_url"], conn["model"], msgs,
                schema=None, temperature=0.35, max_tokens=_vcv.caption_max_tokens(prompt_key),
            )
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": f"VLM captioning failed: {exc}"})

        from .htc_sandtie import refs as _sandtie_refs
        caption = _vcv._clean_desc(raw, 860, strip_studio=strip_studio)
        if strip_studio and not caption.lower().startswith(("set:", "prop:")):
            caption = _sandtie_refs.clean_subject_scan_desc(caption) or caption
        else:
            caption = re.sub(r"^(?:Anchor|Set|Prop):\s*", "", caption, flags=re.I).strip()
        caption = _refmod._clean_desc_text(caption.strip(" \"'"))
        if not caption:
            return web.json_response({"ok": False, "error": "VLM returned an empty caption."})

        if unload_after and conn.get("unload_on_run", True):
            try:
                await _llm.unload(conn["server_url"], conn["model"])
            except Exception:
                pass

        insp = None
        if save_meta and name and _refmod.resolve(name):
            def _save():
                _refmod.update_meta(name, {"description": caption})
                return _refmod.inspect_refmod(name)
            try:
                insp = await asyncio.get_running_loop().run_in_executor(None, _save)
            except Exception as exc:  # noqa: BLE001
                return web.json_response({"ok": False, "error": f"Captioned ok, header save failed: {exc}"})

        return web.json_response({"ok": True, "description": caption, "inspect": insp})


async def _free_one(_llm, body):
    """Free the current job's writer. -> {"ok", "unloaded", "note"}"""
    import asyncio
    conn = _llm.load_conn()
    backend = _llm.backend_name(conn.get("backend"))
    spec = _llm.backend_spec(backend)
    conn_mode = _llm._effective_conn_mode(None, backend)
    if body.get("auto") and not conn.get("unload_on_run", True):
        return {"ok": True, "unloaded": 0, "note": "unload_on_run is off"}
    if not spec.get("local_vram", True):
        return {"ok": True, "unloaded": 0, "note": "this writer runs online and uses no video memory"}
    if not spec.get("evictable", True):
        if conn_mode == "attach":
            return {
                "ok": True,
                "unloaded": 0,
                "note": f"you run {spec['label']} yourself, so HTC leaves it running; close it to free its memory",
            }
        if not _llm.shares_this_gpu(conn["server_url"]):
            return {"ok": True, "unloaded": 0, "note": "writer is remote"}
        stopped = _llm.stop_process(backend)
        if stopped:
            await asyncio.sleep(min(1.5, float(conn.get("vram_settle_s") or 1.0)))
        return {
            "ok": True,
            "unloaded": int(stopped),
            "note": f"stopped {stopped} {spec['label']} process(es)" if stopped else f"{spec['label']} is not running",
        }
    n, note = await _llm.unload_all(conn["server_url"], conn["model"])
    return {"ok": True, "unloaded": n, "note": note}


def _for_job(handler):
    """`?job=scribe`: the same settings, seen from the Scribe's own writer."""
    import functools

    @functools.wraps(handler)
    async def run(request):
        from . import llm as _llm
        with _llm.job("scribe" if request.query.get("job") == "scribe" else ""):
            return await handler(request)
    return run


def _register_llm_routes(instance, web):
    @instance.routes.get(LLM_ROUTE)
    @_for_job
    async def _llm_get(_request):
        """Saved settings plus whatever models the server currently offers."""
        try:
            from . import llm as _llm
            conn = _llm.load_conn()
            backend = _llm.backend_name(conn.get("backend"))
            spec = _llm.backend_spec(backend)
            conn_mode = _llm._effective_conn_mode(None, backend)
            clamp_max = (conn_mode == "spawn")
            found = await _llm.models(conn["server_url"])
            starts_own = False
            if backend == "basalt_own":
                import asyncio
                starts_own = await asyncio.get_running_loop().run_in_executor(
                    None, _llm.remember_own if found else (lambda: bool(_llm.own_command())))
            return web.json_response({
                "ok": True,
                "starts_own": bool(starts_own),
                "server_url": conn["server_url"],
                # The saved model goes back with the list so the panel can
                # PRESELECT it. Without this the dropdown lands on option[0]
                # and the next save silently rewrites the configured model to
                # whatever happens to be first -- the exact bug recorded at
                # PromptMasterLD's h3_studio_ui.js:5007.
                "model": conn["model"],
                "temperature": conn["temperature"],
                "keep_warm": conn["keep_warm"],
                "unload_on_run": conn["unload_on_run"],
                "vram_settle_s": conn["vram_settle_s"],
                "conn_mode": conn_mode,
                "key_set": bool(_llm.resolve_api_key(_llm.key_ref_for(backend))),
                "asleep": _llm.is_asleep(backend),
                "rendering": _llm.render_running(),
                "wake_after_run": bool(conn.get("wake_after_run")),
                "scribe_backend": str(conn.get("scribe_backend") or ""),
                "same_gpu": bool(spec.get("local_vram", True)) and _llm.shares_this_gpu(conn["server_url"]),
                "api_format": spec.get("api_format", "openai"),
                "local_vram": bool(spec.get("local_vram", True)),
                "evictable": bool(spec.get("evictable", True)),
                "attach_only": bool(spec.get("attach_only", False)),
                "backend": backend,
                "backend_label": spec["label"],
                "model_optional": bool(spec["model_optional"]),
                "backends": [{
                    "id": k,
                    "label": v["label"],
                    "program": _llm.can_start(k),
                    "default_base": v["default_base"],
                    "attach_only": bool(v.get("attach_only", False)),
                    "local_vram": bool(v.get("local_vram", True)),
                    "evictable": bool(v.get("evictable", True)),
                    "api_format": v.get("api_format", "openai"),
                    "key_set": bool(_llm.resolve_api_key(_llm.key_ref_for(k))),
                } for k, v in _llm.BACKENDS.items()],
                "server_paths": {
                    name: {
                        "exe": str((conn.get("servers") or {}).get(name, {})
                                   .get("exe") or ""),
                        "model_file": str((conn.get("servers") or {}).get(name, {})
                                          .get("model_file") or ""),
                        "found_exe": _llm._server_exe(name) or "",
                        "ctx_size": _llm._server_ctx_size(name, clamp_max=clamp_max),
                    }
                    for name in _llm.BACKENDS
                },
                "ctx_size": _llm._server_ctx_size(backend, clamp_max=clamp_max),
                "ctx_choices": list(_llm.CTX_SIZE_CHOICES),
                # Whether the writer is up. The panel's Start button is disabled
                # when it is, so a second click cannot launch a second 27B --
                # which is a real way to end up with two processes fighting over
                # 32 GB.
                "running": await _llm.server_running_async(),
                # Why the last Start died, from the server's own log ("" when
                # it did not). The panel polls this after Start.
                "startup_error": _llm.startup_error(),
                # [{id, loaded}] -- `loaded` is None on servers with no
                # native state route. The panel marks the difference, because
                # picking an unloaded model is picking a 400.
                "models": found,
                "online": bool(found),
                "any_loaded": _llm.any_loaded(found),
            })
        except Exception as exc:
            print(f"[{TAG}] llm route failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    @instance.routes.post(LLM_ROUTE)
    @_for_job
    async def _llm_set(request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "expected a JSON body"}, status=400)
        try:
            from . import llm as _llm
            if isinstance(body, dict):
                body = dict(body)
                body.pop("api_key", None)
            if isinstance(body, dict) and body.get("action") == "key":
                _name = str(body.get("backend") or "")
                if _name not in _llm.BACKENDS:
                    return web.json_response({"ok": False, "error": "unknown provider"}, status=400)
                try:
                    _llm.set_api_key(_name, body.get("key"))
                except OSError as exc:
                    return web.json_response({"ok": False, "error": f"The key could not be saved: {exc}"})
                return web.json_response({
                    "ok": True, "key_set": bool(_llm.resolve_api_key(_llm.key_ref_for(_name)))})
            if isinstance(body, dict) and body.get("action") == "wake":
                from .htc_sandtie.routes import ensure_writer_ready
                _ok, _msg = await ensure_writer_ready(_llm)
                return web.json_response({"ok": _ok, "note": _msg, "error": "" if _ok else _msg})
            if isinstance(body, dict) and body.get("action") == "start":
                conn = _llm.load_conn()
                backend = _llm.backend_name(conn.get("backend"))
                _ok, _msg = await _llm.start_process_async(
                    model_file=str(body.get("model_file") or "").strip() or None,
                    ctx_size=body.get("ctx_size"),
                )
                _run = await _llm.server_running_async()
                return web.json_response({"ok": _ok, "error": "" if _ok else _msg,
                                          "note": _msg,
                                          "running": _run,
                                          "startup_error": "" if _run else _llm.startup_error(),
                                          **_llm.load_conn()})
            if isinstance(body, dict) and body.get("action") == "stop":
                conn = _llm.load_conn()
                backend = _llm.backend_name(conn.get("backend"))
                if _llm._effective_conn_mode(None, backend) == "attach":
                    return web.json_response({
                        "ok": False,
                        "error": "You run this server yourself, so stop it where you started it.",
                        "running": await _llm.server_running_async(),
                        "startup_error": "",
                        **conn,
                    })
                _n = _llm.stop_process()
                return web.json_response({"ok": True,
                                          "note": f"stopped {_n} process(es)",
                                          "running": await _llm.server_running_async(),
                                          "startup_error": "",
                                          **_llm.load_conn()})
            if isinstance(body, dict) and body.get("action") == "status":
                _run = await _llm.server_running_async()
                return web.json_response({"ok": True,
                                          "running": _run,
                                          "startup_error": "" if _run else _llm.startup_error(),
                                          **_llm.load_conn()})
            conn = _llm.save_conn(body if isinstance(body, dict) else {})
            return web.json_response({"ok": True, **conn})
        except Exception as exc:
            print(f"[{TAG}] llm save failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    @instance.routes.get(LLM_SCAN_ROUTE)
    async def _llm_scan(_request):
        try:
            from . import llm as _llm
            servers = await _llm.scan_local_ports_async()
            return web.json_response({"ok": True, "servers": servers})
        except Exception as exc:
            print(f"[{TAG}] llm scan failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc), "servers": []}, status=500)

    @instance.routes.post(UNLOAD_ROUTE)
    @_for_job
    async def _llm_unload(request):
        """Free the writer's VRAM on demand. Never kills attached user-owned servers."""
        import asyncio
        try:
            from . import llm as _llm
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)})
        try:
            try:
                body = await request.json()
            except Exception:
                body = {}
            body = body if isinstance(body, dict) else {}
            parts = []
            for name in ("", "scribe")[:len(_llm.writers_in_use())]:
                with _llm.job(name):
                    parts.append(await _free_one(_llm, body))
            return web.json_response({"ok": True, "unloaded": sum(p["unloaded"] for p in parts),
                                      "note": "; ".join(dict.fromkeys(p["note"] for p in parts))})
        except Exception as exc:
            print(f"[{TAG}] unload failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)})


def _register_plan_routes(instance, web):

    @instance.routes.post(PLAN_ROUTE)
    async def _plan(request):
        """Write a plan, and make the model repair it until the node accepts it.

        Returns `ok: false` with a readable `error` for every failure mode --
        no server, no model, a model that will not converge. None of them is a
        500: they are all ordinary states of a machine the user controls, and
        an exception page in a status line helps nobody.
        """
        try:
            body = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "expected a JSON body"}, status=400)

        brief = str(body.get("brief") or "").strip()
        try:
            hops = max(1, min(24, int(body.get("hops") or 3)))
        except (TypeError, ValueError):
            hops = 3
        # Phase B: which of the three stages this is. One route, three jobs,
        # because they share the connection, the stills and the rail -- and a
        # second route is a second place for the "no model selected" answer and
        # the unload policy to drift apart.
        stage = str(body.get("stage") or "develop").strip().lower()
        if stage not in ("ask", "solve", "propose", "develop", "edit", "song"):
            return web.json_response(
                {"ok": False,
                 "error": f"unknown stage {stage!r}: "
                          f"ask, solve, propose, develop, edit, song"},
                status=400)
        # The conversation. Bounded server-side as well as in the panel: a
        # hand-rolled client that posts a thousand turns gets the last twelve,
        # not a request nobody can answer.
        thread = [m for m in (body.get("thread") or [])
                  if isinstance(m, dict) and m.get("role") in ("user", "assistant")]
        proposal = body.get("proposal") or None
        if proposal is not None and not isinstance(proposal, (dict, str)):
            proposal = None
        pin_mech = str(body.get("pin_mech") or "").strip()
        if pin_mech == "hand_tie_mc":
            pin_mech = "hand_tie"
        # MV is decided ONCE, here, and reaches every stage.
        #
        # It used to be decided per-stage from `bool(skeleton)`, so the MV
        # rules existed only on the Lay out -> Write beats path. A develop
        # with `master_audio_file` wired and no layout got the ordinary
        # dialogue instructions and wrote <d> lines over a music video --
        # which is what the user saw. Same treatment `pin_mech` already gets:
        # one flag, computed from the node, passed everywhere.
        mv = bool(str(body.get("song_file") or "").strip())

        # MV layout. A list of BAR NUMBERS, e.g. [{"bar": 17}]. The
        # solver is arithmetic over a bar grid, so this plus the song is
        # all it needs -- and it is the one number the user confirms: the
        # section detector suggests, it does not decide.
        mv_sections = []
        for _sec in (body.get("sections") or []):
            if isinstance(_sec, dict) and _sec.get("bar") is not None:
                try:
                    mv_sections.append({"bar": int(_sec["bar"])})
                except (TypeError, ValueError):
                    continue
        # Stage 3 edits what is already on the node. It reads shot_plan /
        # ref_plan straight off the request rather than the rail alone, so an
        # edit never depends on the panel having re-sent a register the user
        # has since hand-edited.
        cur_shots = str(body.get("shot_plan") or "").strip()
        cur_refs = str(body.get("ref_plan") or "").strip()
        if stage == "edit" and not cur_shots:
            return web.json_response(
                {"ok": False, "error": "there is no plan on the node to edit"},
                status=400)
        # The node's `duration` widget. The prompt's length table has a row per
        # hop length and the model was never told which row it was writing to
        # -- the prompt says to ASK, which a button cannot answer. Unknown or
        # absent is fine: `build_user_turn` adds nothing and the lint no-ops.
        duration = str(body.get("duration") or "").strip()

        # SONG and SOLVE make no model call, so they run BEFORE anything about
        # the writer: no "no model is selected", no VRAM guard (which refused
        # a song measurement whenever the writer server could not be stopped).
        # A song is measured with no LLM configured at all.
        if stage in ("song", "solve"):
            import asyncio
            try:
                if stage == "solve":
                    # No model call anywhere in here. `solve()` is arithmetic over
                    # a bar grid, so this stage is deterministic and a checker can
                    # assert its exact output -- which is why it is a stage of its
                    # own rather than a side effect of `song`.
                    from . import mv_solver as _mv
                    from . import songmap as _songmap
                    _mvsong = str(body.get("song_file") or "").strip()
                    if not _mvsong:
                        return web.json_response(
                            {"ok": False,
                             "error": "no song file -- pick one in MEDIA, or set "
                                      "a master_audio_file, then press Lay out."})
                    if not mv_sections:
                        return web.json_response(
                            {"ok": False,
                             "error": "no bars to cut on -- confirm at least one "
                                      "section on the SONG card first."})
                    # The widget holds a name under h3_refs, as run() reads it
                    # (`media.load_audio`). song_map opens what it is given, so the
                    # bare name failed from ComfyUI's working directory.
                    _mvsong_path = _media.resolve(_mvsong, kinds={"audio", "video"})
                    if not _mvsong_path:
                        return web.json_response(
                            {"ok": False,
                             "error": f"{_mvsong} is not in h3_refs -- pick the song "
                                      "in MEDIA so the node and the layout read the "
                                      "same file."})
                    _mvsecs = list(mv_sections)
                    _mvlisten = bool(body.get("listen"))

                    def _lay_out():
                        # song_map has its own cache, so a second Lay out on the
                        # same song is arithmetic over a warm map.
                        _map = _songmap.song_map(
                            _mvsong_path, listen=_mvlisten,
                            status=lambda m: print(f"[{TAG}] {m}", flush=True),
                            allow_download=False)
                        _det = [s for s in (_map.get("sections") or [])
                                if isinstance(s, dict) and s.get("bar") is not None]
                        for _s in _mvsecs:
                            if not _s.get("kind") and _det:
                                _b = int(_s.get("bar", 1))
                                _match = None
                                for _d in _det:
                                    _da = int(_d.get("bar", 1))
                                    _db = int(_d.get("b", _da + 8))
                                    if _da <= _b < _db:
                                        _match = _d.get("kind")
                                        break
                                if not _match:
                                    _near = min(_det, key=lambda d: abs(int(d.get("bar", 1)) - _b))
                                    _match = _near.get("kind")
                                if _match:
                                    _s["kind"] = _match
                        return _mv.solve(_map, _mvsecs)

                    _out = await asyncio.get_running_loop().run_in_executor(
                        None, _lay_out)
                    # Only what the card shows and Write beats needs. A solver hop
                    # also carries frames, film/song spans, sung flags and lyric
                    # lines; the lyric lines are a listening-path artefact and have
                    # no business riding a plan request.
                    _hops = [{
                        "kind": _h.get("kind"),
                        "duration": _h.get("duration"),
                        "frames": _h.get("frames"),
                        "section": _h.get("section"),
                        "section_kind": _h.get("section_kind"),
                    } for _h in (_out.get("hops") or [])]
                    out = {"ok": True,
                           "skeleton": {
                               "hops": _hops,
                               "master_audio_start_s": _out.get("master_audio_start_s"),
                               "worst_cut_f": _out.get("worst_cut_f"),
                               "end_s": _out.get("end_s"),
                               "total_frames": _out.get("total_frames"),
                               "labels": _out.get("labels"),
                               "sections": _mvsecs,
                               # The NAME, as the widget holds it: Accept compares
                               # this with master_audio_file and writes it there.
                               "song_file": _mvsong,
                           }}
                else:
                    # MV mode's entry point. Measures a song and returns it; writes
                    # nothing. `listen` is off by default and stays off unless the
                    # user asks, because it downloads a stem -- 4/9 sections become
                    # 2/9 WITH listening, which is a real but small improvement for
                    # a fetch, so it is the user's call rather than a default.
                    from . import songmap as _songmap
                    _song = str(body.get("song_file") or "").strip()
                    if not _song:
                        return web.json_response(
                            {"ok": False,
                             "error": "no song file -- pick one in MEDIA, or set a "
                                      "master_audio_file, then ask for the song "
                                      "again."})
                    _song_path = _media.resolve(_song, kinds={"audio", "video"})
                    if not _song_path:
                        return web.json_response(
                            {"ok": False,
                             "error": f"{_song} is not in h3_refs -- pick the song "
                                      "in MEDIA."})
                    out = await asyncio.get_running_loop().run_in_executor(
                        None, lambda: _songmap.song_map(
                            _song_path, listen=bool(body.get("listen")),
                            status=lambda m: print(f"[{TAG}] {m}", flush=True),
                            allow_download=False))
                    out = {"ok": True, "song": _songmap_summary(out)}
            except Exception as exc:
                print(f"[{TAG}] plan route ({stage}) failed: {exc!r}", flush=True)
                return web.json_response({"ok": False, "error": str(exc)})
            return web.json_response(out)

        try:
            from . import llm as _llm
            from . import planner as _planner
            from . import refs as _refs
        except Exception as exc:
            return web.json_response(
                {"ok": False, "error": f"the plan writer failed to load: {exc}"})

        conn = _llm.load_conn()
        # Only while it is down: a serving writer has already proven it fits.
        ready, why = await _writer_ready()
        if not ready:
            return web.json_response(_writer_refusal(why))

        pinned = _pinned_refs(body.get("refs"), _refs.MAX_REF_IMAGES)
        # A filled rail is the scene. The folder listing is only the fallback
        # for a brief-only write with empty boxes -- that listing is what made
        # the model pick files the user never chose.
        if pinned:
            files = [p["file"] for p in pinned]
        else:
            files = [f["name"] for f in _media.listing({"image", "video"})]

        start_file = str(body.get("start_image_file") or "").strip()
        import asyncio
        from . import refmod as _refmod
        images = []
        missing_mod_vision = []
        start_url = None
        if pinned or start_file:
            def encode():
                out = []
                miss_mods = []
                for p in pinned:
                    if p.get("source") == "refmod":
                        mems = p.get("members") if isinstance(p.get("members"), list) else None
                        m_idx = mems[0] if mems else 0
                        url = _refmod.vision_data_url(p["file"], member_idx=m_idx)
                        if url:
                            out.append({"tag": p["tag"], "data_url": url})
                        else:
                            miss_mods.append(p["tag"])
                        continue
                    url = _media.vision_data_url(p["file"])
                    if url:
                        out.append({"tag": p["tag"], "data_url": url})
                s_url = _media.vision_data_url(start_file) if start_file else None
                return out, miss_mods, s_url
            try:
                images, missing_mod_vision, start_url = await asyncio.get_running_loop().run_in_executor(
                    None, encode)
            except Exception as exc:
                print(f"[{TAG}] could not attach rail stills: {exc!r}",
                      flush=True)
                images, missing_mod_vision, start_url = [], [], None

        vision_notes = []
        if start_file and not start_url:
            vision_notes.append(
                f"the start image '{start_file}' could not be read; the draft ignores it")
        if missing_mod_vision:
            vision_notes.append(
                "the writer read the description of "
                + ", ".join("@" + t for t in missing_mod_vision)
                + " (no stored looks frame)")

        _plan_calls = 0
        turn = str(body.get("turn") or "")

        async def complete_fn(messages, schema=None):
            nonlocal _plan_calls
            _temp = min(1.2, float(conn["temperature"]) + 0.1 * _plan_calls)
            _plan_calls += 1
            try:
                return await _stoppable(turn, _llm.complete(
                    conn["server_url"], conn["model"], messages,
                    schema=schema, temperature=_temp))
            except _llm.LLMError as exc:
                if _llm.has_images(messages) and "HTTP 4" in str(exc):
                    print(f"[{TAG}] server rejected the attached stills; "
                          f"retrying from filenames only", flush=True)
                    vision_notes.append(
                        "the model could not look at the pictures; "
                        "the draft used filenames only")
                    return await _stoppable(turn, _llm.complete(
                        conn["server_url"], conn["model"],
                        _llm.text_only(messages),
                        schema=schema, temperature=_temp))
                raise

        try:
            # ASK comes first: it is the only stage with no special setup at
            # all, so placing it last would bury it under three branches of
            # ceremony it does not need.
            if stage == "ask":
                out = await _planner.write_ask(
                    brief, complete_fn=complete_fn, thread=thread,
                    proposal=proposal, shot_text=cur_shots,
                    ref_text=cur_refs, images=images,
                    duration=duration, pin_mech=pin_mech, mv=mv,
                    start_image=start_url)
            elif stage == "propose":
                out = await _planner.write_propose(
                    brief, complete_fn=complete_fn, hops=hops, files=files,
                    pinned=pinned, images=images, duration=duration,
                    thread=thread, pin_mech=pin_mech, mv=mv,
                    start_image=start_url)
            elif stage == "edit":
                out = await _planner.write_edit(
                    brief, cur_shots, cur_refs, complete_fn=complete_fn,
                    hops=hops, files=files, pinned=pinned, duration=duration,
                    thread=thread, pin_mech=pin_mech, mv=mv,
                    proposal=proposal, images=images, start_image=start_url)
            else:
                out = await _planner.write_plan(
                    brief, hops, complete_fn=complete_fn, files=files,
                    pinned=pinned, images=images, duration=duration,
                    thread=thread, proposal=proposal, pin_mech=pin_mech,
                    # The MV layout, when Write beats came off a Layout card.
                    # Built and never passed on, it was ignored: the panel's
                    # hop count, the writer's own lengths, dialogue over the
                    # song (user, 2026-10-11: 60 s track, 50 s plan).
                    skeleton=(body.get("skeleton")
                              if isinstance(body.get("skeleton"), dict) else None),
                    mv=mv, start_image=start_url)
        except _llm.LLMError as exc:
            return web.json_response(_writer_refusal(exc))
        except Exception as exc:
            print(f"[{TAG}] plan route ({stage}) failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)})
        if vision_notes:
            out["warnings"] = list(out.get("warnings") or []) + vision_notes

        # Stay resident by default. The render is where the card is actually
        # contended, and the node evicts there (`llm.free_for_render`), so
        # unloading here only makes the NEXT plan pay a full model load --
        # and nobody writes exactly one plan. `keep_warm` off restores the old
        # unload-immediately behaviour for a machine too tight to hold both.
        # A courtesy either way, never a failure: `unload` swallows its own
        # errors and returns False when no endpoint answers.
        if not conn.get("keep_warm"):
            try:
                await _llm.unload(conn["server_url"], conn["model"])
            except Exception:
                pass

        if out["ok"]:
            print(f"[{TAG}] wrote a {stage} ({hops}-hop) in "
                  f"{out.get('attempts', 1)} attempt(s)", flush=True)
        return web.json_response(out)

def _swap_conn():
    from . import llm as _llm
    from . import planner as _planner
    conn = _llm.load_conn()
    return _llm, _planner, conn


def _register_swap_routes(instance, web):
    _SWAP_LOOK_CACHE = {}

    def _resolve_swap_sandtie_rules(body):
        style_rule = str(body.get("style_rule") or "").strip()
        talkstyle_rule = str(body.get("talkstyle_rule") or "").strip()
        s_id = str(body.get("sandtie_style") or "").strip()
        t_id = str(body.get("sandtie_talkstyle") or "").strip()
        if (s_id and not style_rule) or (t_id and not talkstyle_rule):
            try:
                from .htc_sandtie import catalogs as _st_cat
                if s_id and not style_rule:
                    st = _st_cat.dial_option("style", s_id)
                    if st:
                        style_rule = str(st.get("rule") or st.get("prompt") or st.get("label") or "").strip()
                if t_id and not talkstyle_rule:
                    tk = _st_cat.dial_option("talkstyle", t_id)
                    if tk:
                        talkstyle_rule = str(tk.get("words") or tk.get("small") or tk.get("label") or "").strip()
            except Exception:
                pass
        return style_rule, talkstyle_rule

    def _swap_clip_vision(video_name, start_s, end_s, max_s=15.0):
        """Build dense OpenCV timestamped strips + camera telemetry, falling back to 5 frames."""
        try:
            vpath = _media.resolve(video_name, kinds={"video"})
            if vpath:
                from .htc_sandtie import vision_cv as _vcv
                bundle = _vcv.build_swap_vision_bundle(
                    vpath, start=start_s, end=end_s, max_seconds=max(1.0, float(max_s or 15.0)))
                urls = []
                caps = []
                if bundle.get("anchor_url"):
                    urls.append(bundle["anchor_url"])
                    caps.append(
                        "Reference clip IN frame (0.00s, crisp starting frame). "
                        "This is NOT a @tag. Do not write @reference_video."
                    )
                for su, sl in zip(bundle.get("strip_urls") or (), bundle.get("strip_labels") or ()):
                    urls.append(su)
                    caps.append(f"{sl} Not a @tag. Do not write @reference_video.")
                if urls:
                    return urls, caps, str(bundle.get("telemetry") or "")
        except Exception as exc:
            print(f"[{TAG}] SWAP OpenCV vision fallback ({exc!r})", flush=True)
        raw = _media.video_frame_data_urls(video_name, start=start_s, end=end_s, count=5)
        caps = [
            (f"Reference clip, frame {k} of {len(raw)}, in time order"
             f"{' (the trim IN point)' if k == 1 else ''}. Read them together to "
             "see what the clip is DOING -- the movement between them is the action "
             "to describe. These are NOT a @tag. Do not write @reference_video.")
            for k in range(1, len(raw) + 1)
        ]
        return raw, caps, ""

    @instance.routes.post(SWAP_DESCRIBE_ROUTE)
    async def _swap_describe(request):
        """Caption the clip across its trimmed window. No plan, no rail."""
        try:
            body = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "expected a JSON body"}, status=400)
        video = str(body.get("video") or "").strip()
        if not video:
            return web.json_response(
                {"ok": False, "error": "pick a reference clip first"})
        try:
            start = float(body.get("video_start_s") or 0.0)
        except (TypeError, ValueError):
            start = 0.0
        try:
            end = float(body.get("video_end_s") or 0.0)
        except (TypeError, ValueError):
            end = 0.0
        try:
            _llm, _planner, conn = _swap_conn()
        except Exception as exc:
            return web.json_response(
                {"ok": False, "error": f"SWAP failed to load: {exc}"})
        if (await _writer_ready())[0]:
            conn = _llm.load_conn()
        if not conn.get("model"):
            try:
                found = await _llm.models(conn["server_url"])
                if found:
                    conn["model"] = found[0]["id"]
            except Exception:
                pass
        if not conn.get("model"):
            return web.json_response(
                {"ok": False, "error": "no model is selected -- open Assistant, "
                                       "Setup, and pick one."})

        import asyncio

        def encode():
            return _swap_clip_vision(video, start, end, max_s=15.0)

        try:
            frames, captions, telemetry = await asyncio.get_running_loop().run_in_executor(
                None, encode)
        except Exception as exc:
            return web.json_response(
                {"ok": False, "error": f"could not read the clip: {exc}"})
        if not frames:
            return web.json_response(
                {"ok": False, "error": "could not extract frames from that "
                                       "window. Trim the clip on MEDIA."})

        async def complete_fn(messages, schema=None):
            return await _llm.complete(
                conn["server_url"], conn["model"], messages,
                schema=schema, temperature=min(float(conn["temperature"]), 0.25))

        try:
            out = await _planner.describe_frame(
                complete_fn=complete_fn, frames=frames,
                captions=captions, telemetry=telemetry)
        except _llm.LLMError as exc:
            return web.json_response({"ok": False, "error": str(exc)})
        except Exception as exc:
            print(f"[{TAG}] swap_describe failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)})
        if not conn.get("keep_warm"):
            try:
                await _llm.unload(conn["server_url"], conn["model"])
            except Exception:
                pass
        return web.json_response(out)

    @instance.routes.post(SWAP_PLAN_ROUTE)
    async def _swap_plan(request):
        """One-hop identity swap. Never returns a ref_plan key."""
        try:
            body = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "expected a JSON body"}, status=400)
        brief = str(body.get("brief") or "").strip()
        duration = str(body.get("duration") or "").strip()
        video = str(body.get("video") or "").strip()
        raw_idents = body.get("identities")
        ident_list = []
        if isinstance(raw_idents, list):
            for item in raw_idents:
                if isinstance(item, dict):
                    t = str(item.get("tag") or "").lstrip("@").strip()
                    f = str(item.get("file") or "").strip()
                else:
                    t = str(item or "").lstrip("@").strip()
                    f = ""
                if t and not any(x["tag"] == t for x in ident_list):
                    ident_list.append({"tag": t, "file": f})
        if not ident_list:
            identity = body.get("identity") if isinstance(body.get("identity"), dict) else {}
            t = str(identity.get("tag") or "").lstrip("@").strip()
            f = str(identity.get("file") or "").strip()
            if t:
                ident_list.append({"tag": t, "file": f})
        ident_tags = [x["tag"] for x in ident_list]
        ident_tag = ident_tags[0] if ident_tags else ""
        if not video:
            return web.json_response(
                {"ok": False, "error": "pick a reference clip first"})
        mode_raw = str(body.get("mode") or "").strip().lower()
        background = str(body.get("background") or "").strip().lower()
        background_tag = str(body.get("background_tag") or "").lstrip("@").strip()
        wardrobe_tag = str(body.get("wardrobe_tag") or "").lstrip("@").strip()
        wardrobe_text = str(body.get("wardrobe_text") or "").strip()
        pins = str(body.get("pins") or "").strip()
        place_rule = str(body.get("place_rule") or "").strip()
        light_rule = str(body.get("light_rule") or "").strip()
        style_rule, talkstyle_rule = _resolve_swap_sandtie_rules(body)
        colour_rule = str(body.get("colour_rule") or "").strip()
        # Optional look overrides arrive as finished text (a local add-on may
        # send them); a place override moves the setting off the clip.
        if place_rule and background in ("", "clip"):
            background = "free"
        try:
            start = float(body.get("video_start_s") or 0.0)
        except (TypeError, ValueError):
            start = 0.0
        try:
            end = float(body.get("video_end_s") or 0.0)
        except (TypeError, ValueError):
            end = 0.0
        rail_tags = body.get("rail_tags")
        if not isinstance(rail_tags, list):
            rail_tags = list(ident_tags)
        # If the user typed `@tag` in the wardrobe text box and that tag exists
        # on the rail, treat it as `wardrobe_tag`; otherwise keep it as free-text
        # `wardrobe_text` so the user can invent any wardrobe purely from text.
        if wardrobe_text and not wardrobe_tag:
            cand_w = wardrobe_text.lstrip("@").strip()
            if wardrobe_text.startswith("@") and cand_w in rail_tags:
                wardrobe_tag = cand_w
                wardrobe_text = ""
        try:
            _llm, _planner, conn = _swap_conn()
        except Exception as exc:
            return web.json_response(
                {"ok": False, "error": f"SWAP failed to load: {exc}"})
        if (await _writer_ready())[0]:
            conn = _llm.load_conn()
        if not conn.get("model"):
            try:
                found = await _llm.models(conn["server_url"])
                if found:
                    conn["model"] = found[0]["id"]
            except Exception:
                pass
        if not conn.get("model"):
            return web.json_response(
                {"ok": False, "error": "no model is selected -- open Assistant, "
                                       "Setup, and pick one."})
        mode = _planner.normalise_swap_mode(mode_raw)
        # Checked here rather than with the other body fields because it needs
        # the planner, and the planner arrives with the connection.
        # keep_person uses the clip as a scene plate and swaps nobody, so
        # requiring an identity there would make the user pick a face the
        # instruct then tells the model to leave alone.
        if not ident_tags and _planner.swap_mode_needs_identity(mode):
            return web.json_response(
                {"ok": False, "error": "pick an identity picture from the rail"})
        if not _planner.swap_mode_needs_identity(mode):
            ident_list = []
            ident_tags = []
            ident_tag = ""
        # Say what was actually used. A mode picked in the browser and a mode
        # the server acted on are two different things whenever ComfyUI has not
        # been restarted since the Python changed -- an older route ignores the
        # field entirely and silently writes the default, which reads exactly
        # like "the mode does not work".
        print(f"[{TAG}] SWAP: mode={mode} background={background or 'clip'}"
              + (f" background_tag=@{background_tag}" if background_tag else "")
              + (f" wardrobe=@{wardrobe_tag}" if wardrobe_tag else "")
              + (f" pins={pins}" if pins else "")
              + (f" identities={','.join('@' + t for t in ident_tags)}"
                 if ident_tags else " identity=none"),
              flush=True)

        import asyncio

        clip = {}
        vision_notes = []

        try:
            from .h3_ref_chain import DURATION_FRAMES as _DUR_F, FPS as _DUR_FPS
            hop_s = _DUR_F.get(str(duration).strip(), 0) / float(_DUR_FPS or 24)
        except Exception:
            hop_s = 0.0

        rail_rows = body.get("rail_rows") if isinstance(body.get("rail_rows"), list) else []
        rail_by_tag = {
            str(r.get("tag") or "").lstrip("@").strip(): r
            for r in rail_rows if isinstance(r, dict) and r.get("tag") and r.get("file")
        }

        def _row_vision_url(row):
            if not isinstance(row, dict) or not row.get("file"):
                return None
            if row.get("source") == "refmod":
                from . import refmod as _refmod
                mems = row.get("members") if isinstance(row.get("members"), list) else None
                return _refmod.vision_data_url(row["file"], member_idx=(mems[0] if mems else 0))
            return _media.vision_data_url(row["file"])

        def encode():
            images = []
            seen_tags = set()
            for item in ident_list:
                row = rail_by_tag.get(item.get("tag")) or item
                url = _row_vision_url(row)
                if url:
                    images.append({
                        "tag": item["tag"],
                        "file": row.get("file") or item.get("file") or "",
                        "source": row.get("source") or "",
                        "members": row.get("members"),
                        "data_url": url,
                    })
                    seen_tags.add(item["tag"])
            for extra_tag, role_label in (
                (background_tag if background == "picture" else "", "background setting plate"),
                (wardrobe_tag, "wardrobe / outfit plate"),
            ):
                if extra_tag and extra_tag not in seen_tags:
                    row_extra = rail_by_tag.get(extra_tag)
                    url = _row_vision_url(row_extra)
                    if url:
                        images.append({
                            "tag": extra_tag,
                            "file": (row_extra or {}).get("file") or "",
                            "source": (row_extra or {}).get("source") or "",
                            "members": (row_extra or {}).get("members"),
                            "caption": f"@{extra_tag} ({role_label}) is this picture:",
                            "data_url": url,
                        })
                        seen_tags.add(extra_tag)

            raw_clip_s, has_sound = _media.probe_clip(video, start=start, end=end)
            clip["seconds"] = raw_clip_s
            clip["sound"] = has_sound
            eff_end = end
            clip_window_s = None
            if hop_s > 0 and raw_clip_s and raw_clip_s > hop_s + 0.35:
                eff_end = start + hop_s
                clip_window_s = hop_s
                if end > start + 0.1 and (end - start) > hop_s + 0.5:
                    vision_notes.append(
                        f"Trimmed clip window ({end - start:.1f}s) exceeds the {duration} hop "
                        f"({hop_s:.1f}s); <Video 1> ends at {hop_s:.1f}s."
                    )
            clip["window_s"] = clip_window_s

            frames, caps, telemetry = _swap_clip_vision(
                video, start, eff_end, max_s=(hop_s if hop_s > 0 else 15.0))
            clip["telemetry"] = telemetry
            first = frames[0] if frames else None
            for frame_u, cap_txt in zip(frames, caps):
                images.append({"caption": cap_txt, "data_url": frame_u})
            return images, first

        try:
            images, frame = await asyncio.get_running_loop().run_in_executor(
                None, encode)
        except Exception as exc:
            print(f"[{TAG}] SWAP could not attach stills: {exc!r}", flush=True)
            images, frame = [], None
        if not frame:
            return web.json_response(
                {"ok": False, "error": "could not extract a frame at that "
                                       "IN point. Trim the clip on MEDIA."})

        _swap_calls = 0

        async def complete_fn(messages, schema=None):
            nonlocal _swap_calls
            base_temp = min(float(conn["temperature"]), 0.25)
            _temp = min(0.55, base_temp + 0.1 * _swap_calls)
            _swap_calls += 1
            try:
                return await _llm.complete(
                    conn["server_url"], conn["model"], messages,
                    schema=schema, temperature=_temp)
            except _llm.LLMError as exc:
                if _llm.has_images(messages) and "HTTP 4" in str(exc):
                    print(f"[{TAG}] server rejected SWAP stills; "
                          f"retrying from filenames only", flush=True)
                    vision_notes.append(
                        "the model could not look at the pictures; "
                        "the draft used filenames only")
                    return await _llm.complete(
                        conn["server_url"], conn["model"],
                        _llm.text_only(messages),
                        schema=schema, temperature=_temp)
                raise

        # Automatically describe each identity reference image (`@tag` -> `<Picture N>`)
        # before writing the swap plan, caching by (file, mtime, mode, has_wardrobe) and
        # scoping strictly to what `mode` transfers while stripping studio backdrop/pose prose.
        ident_looks = {}
        plate_notes = []
        ident_tag_set = set(ident_tags)
        pic_idx = 0
        has_ward_override = bool(wardrobe_tag or wardrobe_text)
        for im in images:
            t_name = str(im.get("tag") or "").lstrip("@").strip()
            if not t_name or not im.get("data_url"):
                continue
            pic_idx += 1
            if t_name in ident_tag_set:
                if mode == "head_swap":
                    look_sys = (
                        "Describe ONLY this person's visual rendering style (when stylized such as 2D anime or 3D CGI, else omit photo boilerplate), "
                        "racial/ethnic profile and gender (e.g. East Asian woman, Latina woman, Black woman, Caucasian woman, Middle Eastern man, judged strictly from facial bone structure regardless of dyed/cosplay hair), "
                        "actual skin tone/undertone and any distinctive marks (moles, freckles, makeup), individual face/jawline/cheekbone/nose/lip geometry, "
                        "ACTUAL observed eye shape/lid type/iris color and brow shape (never default to 'almond' or 'dark'), and exact hair color, texture, parting, and cut "
                        "in one compact noun phrase (26-44 words). NEVER mention background, walls, studio lighting, pose, or clothes/collar. "
                        "State ONLY what is present using positive words (never write no, not, without, never, or pronouns he, she, him, her, his, they, their). "
                        "Open directly with the style (if stylized) plus racial/ethnic profile and gender (e.g. 'an East Asian woman', 'a 2D anime Latina woman', 'a Black man')."
                    )
                elif mode == "face_only":
                    look_sys = (
                        "Describe ONLY this person's visual rendering style (when stylized such as 2D anime or 3D CGI), "
                        "racial/ethnic profile and gender (judged strictly from facial bone structure), actual skin tone/undertone and marks (freckles, moles, makeup), "
                        "individual face shape, jawline, cheekbones, nose bridge/tip, lips, eyebrows, and ACTUAL observed eye shape/lid type/iris color "
                        "(never default to 'almond' or 'dark') in one compact noun phrase (22-38 words). NEVER mention hair, clothing, background, studio lighting, or pose. "
                        "State ONLY what is present using positive words (never write no, not, without, never, or pronouns he, she, him, her, his, they, their). "
                        "Open directly with the style (if stylized) plus racial/ethnic profile and gender."
                    )
                else:
                    cloth_clause = (
                        ""
                        if has_ward_override
                        else ", and exact visible clothing/outfit worn (cut, layers, fabrics, colors — if lower body is cropped out, describe ONLY visible upper garments without inventing lower clothes)"
                    )
                    look_sys = (
                        "Describe ONLY the physical appearance and rendering style of this person in one compact noun phrase (35-65 words): "
                        "visual medium/style (if stylized such as 2D anime, 3D CGI, or illustration), explicit racial/ethnic profile and gender "
                        "(judged strictly from facial bone structure regardless of dyed/cosplay hair), actual skin tone/undertone and distinctive marks or makeup, "
                        "individual face/jaw/nose/lip geometry, ACTUAL observed eye geometry/lid type/iris color and brow shape (never default to 'almond' or 'dark'), "
                        "honest body build/silhouette (curvy hourglass, full/modest bust, waist taper, wide/narrow hips, muscularity, or slender frame — never default to 'slim'/'petite' when curvy), and exact hair color, length, texture, bangs/sidelocks, and hairstyle" + cloth_clause
                        + ". NEVER mention the photo's background, studio walls, lighting, camera angle, or static pose, and never list absent items ('no jewelry', 'no tattoos'). "
                        "State ONLY what is present using positive words (never write no, not, without, never, or pronouns he, she, him, her, his, they, their). "
                        "Open directly with the style (if stylized) plus racial/ethnic profile and gender."
                    )
                cache_scope = f"v3|{mode}|ward={int(has_ward_override)}"
            elif t_name == background_tag and background == "picture":
                look_sys = (
                    "Describe ONLY the rendering style (if stylized), room/environment, foreground-to-background layout, key furniture, surface materials, "
                    "and light direction/color temperature of this background setting image in one compact noun phrase (25-45 words). "
                    "State ONLY what is present using positive words (never mention people, pronouns, or negations)."
                )
                cache_scope = "v3|bg_plate"
            elif t_name == wardrobe_tag:
                look_sys = (
                    "Describe ONLY the rendering style (if stylized), garment silhouette, inner/outer layers, fabric drape/sheen/knit, colors, straps/closures, "
                    "and footwear shown in this wardrobe reference image in one compact noun phrase (20-40 words). "
                    "State ONLY what is present using positive words (never mention face, hair, background, pronouns, or negations)."
                )
                cache_scope = "v3|ward_plate"
            else:
                continue

            ref_file = str(im.get("file") or "")
            resolved_ref = _media.resolve(ref_file) if ref_file else None
            mtime_ref = int(_os.path.getmtime(resolved_ref)) if (resolved_ref and _os.path.isfile(resolved_ref)) else 0
            mem_key = (
                resolved_ref or ref_file or t_name,
                mtime_ref,
                cache_scope,
                str(im.get("source") or ""),
                tuple(im.get("members") or ()) if isinstance(im.get("members"), list) else (),
            )
            clean_look = _SWAP_LOOK_CACHE.get(mem_key, "")
            if not clean_look:
                try:
                    look_msg = [
                        {"role": "system", "content": look_sys},
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": f"Reference image @{t_name}:"},
                                {"type": "image_url", "image_url": {"url": im["data_url"]}},
                            ],
                        },
                    ]
                    raw_look = await _llm.complete(
                        conn["server_url"], conn["model"], look_msg,
                        temperature=0.3, max_tokens=260,
                    )
                    clean_look = " ".join(str(raw_look or "").split()).strip(" .\"'")
                    try:
                        from .htc_sandtie import vision_cv as _vcv
                        clean_look = _vcv._clean_desc(clean_look, cap=460, strip_studio=(t_name in ident_tag_set))
                    except Exception:
                        pass
                    clean_look = _planner.scrub_swap_negations(
                        _planner.scrub_swap_pronouns(clean_look)
                    ).strip(" .")
                    if clean_look:
                        if len(_SWAP_LOOK_CACHE) >= 256:
                            _SWAP_LOOK_CACHE.clear()
                        _SWAP_LOOK_CACHE[mem_key] = clean_look
                except Exception as _le:
                    print(f"[{TAG}] SWAP could not auto-describe @{t_name}: {_le!r}",
                          flush=True)
            if clean_look:
                if t_name in ident_tag_set:
                    ident_looks[t_name] = clean_look
                    print(f"[{TAG}] SWAP @{t_name} (<Picture {pic_idx}>, {mode}) look: {clean_look}",
                          flush=True)
                elif t_name == background_tag:
                    plate_notes.append(f"Background plate @{t_name} (<Picture {pic_idx}>): {clean_look}.")
                elif t_name == wardrobe_tag:
                    plate_notes.append(f"Wardrobe plate @{t_name} (<Picture {pic_idx}>): {clean_look}.")

        extracted_video = body.get("extracted_video") if isinstance(body.get("extracted_video"), dict) else None
        raw_cuts = (
            body.get("cuts")
            if isinstance(body.get("cuts"), list) and body.get("cuts")
            else None
        )
        if raw_cuts is None and extracted_video:
            ev_frames = extracted_video.get("cut_frames")
            if isinstance(ev_frames, list) and ev_frames:
                raw_cuts = [int(f) for f in ev_frames if int(f) > 0]
            elif isinstance(extracted_video.get("cuts"), list) and extracted_video["cuts"]:
                raw_cuts = [max(1, int(round(float(t) * 24.0))) for t in extracted_video["cuts"] if float(t) > 0.1]
        opening_n = 0
        if video and (raw_cuts is None or len(ident_tags) >= 2):
            try:
                from . import swap_pick as _sp
                if raw_cuts is None:
                    raw_cuts = await asyncio.get_running_loop().run_in_executor(
                        None, lambda: _sp.detect_cuts(video, start_s=start, end_s=end))
                if len(ident_tags) >= 2:
                    opening_n = await asyncio.get_running_loop().run_in_executor(
                        None, lambda: _sp.opening_person_count(video, start_s=start, end_s=end))
            except Exception:
                pass

        # Fuse Clip -> Beats OpenCV telemetry, transitions, and shot notes cleanly into
        # write_swap_plan's video_telemetry (preserving Viggle's [Shot N] a to b s + _VIGGLE_LOCK).
        merged_telem_parts = [str(clip.get("telemetry") or "").strip()]
        if extracted_video:
            ev_tel = str(extracted_video.get("telemetry") or "").strip()
            if ev_tel and ev_tel not in merged_telem_parts[0]:
                merged_telem_parts.append(f"OPENCV MOTION TELEMETRY:\n{ev_tel[:900]}")
            ev_tr = extracted_video.get("transitions")
            if isinstance(ev_tr, list) and ev_tr:
                tr_str = ", ".join(
                    f"{float(x.get('t') or 0):.2f}s ({x.get('type') or 'cut'}, f{int(x.get('frame_idx') or round(float(x.get('t') or 0) * 24))})"
                    for x in ev_tr[:12] if isinstance(x, dict)
                )
                if tr_str:
                    merged_telem_parts.append(f"DETECTED TRANSITIONS: {tr_str}")
            ev_beats = extracted_video.get("beats")
            if isinstance(ev_beats, list) and ev_beats:
                beat_notes = "\n".join(f"- {str(b).strip()[:160]}" for b in ev_beats[:12] if str(b).strip())
                if beat_notes:
                    merged_telem_parts.append(f"CLIP ACTION BEATS (translate into Viggle [Shot N] a to b s prose):\n{beat_notes}")
        merged_telemetry = "\n\n".join(p for p in merged_telem_parts if p)

        clean_wtext = _planner.scrub_swap_negations(_planner.scrub_swap_pronouns(wardrobe_text))
        try:
            out = await _planner.write_swap_plan(
                brief, complete_fn=complete_fn, identity_tag=ident_tag,
                identities=ident_tags,
                rail_tags=rail_tags, images=images, duration=duration,
                mode=mode, background=background,
                background_tag=background_tag, wardrobe_tag=wardrobe_tag,
                wardrobe_text=clean_wtext,
                clip_s=clip.get("seconds"), clip_sound=clip.get("sound"),
                pins=pins,
                place_rule=place_rule,
                light_rule=light_rule,
                style_rule=style_rule,
                colour_rule=colour_rule,
                talkstyle_rule=talkstyle_rule,
                ident_looks=ident_looks,
                plate_looks=plate_notes,
                video_telemetry=merged_telemetry,
                clip_window_s=clip.get("window_s"),
                painted_pins=body.get("painted_pins") if isinstance(body.get("painted_pins"), list) else None,
                cuts=raw_cuts,
                include_raw_sheets=bool(body.get("include_raw_sheets")),
                opening_count=opening_n)
        except _llm.LLMError as exc:
            return web.json_response({"ok": False, "error": str(exc)})
        except Exception as exc:
            print(f"[{TAG}] swap_plan failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)})
        if ident_looks and out.get("swap_script") and "subject_definitions:" in out["swap_script"]:
            out["ident_looks"] = ident_looks
            # Verify look details landed inside subject_definitions: ONLY (never inject
            # static appearance paragraphs into detailed_description:!)
            _sc = out["swap_script"]
            if "summary:" in _sc:
                _pre, _rest = _sc.split("summary:", 1)
                for idx, (t, lk) in enumerate(ident_looks.items(), 1):
                    _lk_head = lk.lower()[:20]
                    _has_traits = bool(re.search(
                        rf"<Subject\s*{idx}\s*>[^\n]*(?:woman|man|skin|hair|eyes|wearing|features)",
                        _pre, re.I,
                    ))
                    if _lk_head not in _pre.lower() and not _has_traits:
                        w_note = f", wearing {clean_wtext}" if clean_wtext else ""
                        if re.search(r"@" + re.escape(t) + r"\b", _pre):
                            _pre = re.sub(
                                r"(@" + re.escape(t) + r"\b(?:\s*\(<Picture\s*\d+>\))?)",
                                lambda m, l_s=lk, wn=w_note: f"{m.group(1)} ({l_s}{wn})",
                                _pre,
                                count=1,
                            )
                        else:
                            _pre = _pre.rstrip() + f"\n<Subject {idx}> (@{t}) is {lk}{w_note}.\n\n"
                    elif clean_wtext and clean_wtext.lower() not in _pre.lower():
                        _pre = _pre.rstrip() + f"\n<Subject {idx}> wears {clean_wtext}.\n\n"
                out["swap_script"] = _planner.scrub_swap_negations(
                    _planner.scrub_swap_pronouns(_pre + "summary:" + _rest, subject_count=max(1, len(ident_tags)))
                )
        if vision_notes:
            out["warnings"] = list(out.get("warnings") or []) + vision_notes
        if "ref_plan" in out:
            out.pop("ref_plan", None)
        if not conn.get("keep_warm"):
            try:
                await _llm.unload(conn["server_url"], conn["model"])
            except Exception:
                pass
        if out.get("ok"):
            print(f"[{TAG}] SWAP wrote a 1-hop plan in {out.get('attempts')} "
                  f"attempt(s)", flush=True)
        return web.json_response(out)

def _register_standard_routes(instance, web):
    @instance.routes.post(STANDARD_ROUTE)
    async def _standard(request):
        """One standard H3 prompt for Simple mode: stage `plan`, then `write`."""
        try:
            body = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "expected a JSON body"}, status=400)
        stage = str(body.get("stage") or "plan").strip().lower()
        brief = str(body.get("brief") or "").strip()
        plan = str(body.get("plan") or "").strip()
        ref_plan = str(body.get("ref_plan") or "")
        start_file = str(body.get("start_image_file") or "").strip()
        prev_hop_context = str(body.get("prev_hop_context") or "").strip()
        raw_vf = body.get("voice_files")
        if isinstance(raw_vf, list):
            voice_files = [str(v or "").strip() for v in raw_vf if str(v or "").strip()]
        else:
            vf1 = str(body.get("voice_file") or "").strip()
            voice_files = [vf1] if vf1 else []
        dur_label = str(body.get("duration") or "10 s").strip()
        if not brief and stage == "plan":
            return web.json_response({"ok": False, "error": "write a brief first"})
        try:
            from . import mv_solver as _mvs
            from . import standard as _std
            _llm, _planner, conn = _swap_conn()
        except Exception as exc:
            return web.json_response(
                {"ok": False, "error": f"STANDARD failed to load: {exc}"})
        if not conn.get("model"):
            return web.json_response(
                {"ok": False, "error": "no model is selected -- open Assistant, "
                                       "Setup, and pick one."})
        frames = _mvs.DURATION_FRAMES.get(dur_label)
        try:
            duration_s = (frames / 24.0) if frames else float(dur_label.split()[0])
        except (TypeError, ValueError, IndexError):
            duration_s = 10.0

        import asyncio

        def encode():
            from . import refmod as _refmod
            try:
                lab = _std.labels(ref_plan, voice_files=voice_files)
            except Exception:
                lab = {"pictures": [], "audios": []}
            ims = []
            for p in lab.get("pictures") or []:
                if not p.get("file"):
                    continue
                if p.get("source") == "refmod":
                    mems = p.get("members") if isinstance(p.get("members"), list) else None
                    url = _refmod.vision_data_url(p["file"], member_idx=(mems[0] if mems else 0))
                else:
                    url = _media.vision_data_url(p["file"])
                if url:
                    ims.append({"tag": p["tag"], "data_url": url})
            start = _media.vision_data_url(start_file) if start_file else None
            return ims, start

        try:
            images, start_url = await asyncio.get_running_loop().run_in_executor(
                None, encode)
        except Exception as exc:
            print(f"[{TAG}] STANDARD could not attach stills: {exc!r}", flush=True)
            images, start_url = [], None
        notes = []
        if start_file and not start_url:
            notes.append("the start image could not be read; the plan ignores it")

        async def complete_fn(messages, schema=None):
            try:
                return await _llm.complete(conn["server_url"], conn["model"], messages,
                                           schema=schema, temperature=conn["temperature"])
            except _llm.LLMError as exc:
                if _llm.has_images(messages) and "HTTP 4" in str(exc):
                    notes.append("the model could not look at the pictures; "
                                 "it wrote from the labels only")
                    return await _llm.complete(
                        conn["server_url"], conn["model"], _llm.text_only(messages),
                        schema=schema, temperature=conn["temperature"])
                raise

        try:
            out = await _std.write(stage, brief, complete_fn=complete_fn,
                                   ref_plan=ref_plan, duration_s=duration_s,
                                   images=images, start_image=start_url, plan=plan,
                                   voice_files=voice_files,
                                   prev_hop_context=prev_hop_context)
        except _llm.LLMError as exc:
            return web.json_response({"ok": False, "error": str(exc)})
        except Exception as exc:
            print(f"[{TAG}] standard failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)})
        if notes:
            out["warnings"] = list(out.get("warnings") or []) + notes
        out["duration_s"] = round(duration_s, 3)
        if not conn.get("keep_warm"):
            try:
                await _llm.unload(conn["server_url"], conn["model"])
            except Exception:
                pass
        print(f"[{TAG}] STANDARD {out.get('stage')} ({out.get('mode')}): "
              + ("ok" if out.get("ok") else f"{len(out.get('errors') or [])} error(s)")
              + (f", {len(out['notes'])} note(s)" if out.get("notes") else "")
              + f", system {out.get('system_sha', '?')}"
              + f", files {', '.join(out.get('files') or [])}", flush=True)
        return web.json_response(out)

    # -- the retake timeline: pictures and playback of cached hops --------
    #
    # Read-only views of the hop store, shaped like /peaks: the decode and
    # the encode run in an executor, never on the event loop. A key the store
    # does not hold is a 404 with `missing: true` -- the cache lives in
    # ComfyUI's temp folder, which is wiped on every start, so "not there" is
    # the ordinary state after a restart, not an error.

def _register_hop_monitor_routes(instance, web):
    def _hop_store(*keys):
        """The store holding `keys` (all of them), looking in every cache_location
        (user, then temp). With no keys: the first one that exists."""
        from . import store as _store

        for loc in ("user", "temp"):
            root = _store.cache_root(loc)
            if not _os.path.isdir(root):
                continue
            hs = _store.HopStore(root)
            if all(hs.has(k) for k in keys if k):
                return hs
        return None

    def _key_arg(request, name="key"):
        key = str(request.query.get(name) or "").strip().lower()
        # Hex only: the key becomes a filename, so nothing else gets near a path.
        if not key or len(key) > 128 or any(c not in "0123456789abcdef" for c in key):
            return None
        return key

    def _missing(what):
        return web.json_response(
            {"ok": False, "missing": True,
             "error": f"{what} is not in the hop cache (ComfyUI restarted, the "
                      f"cache was swept, or cache_hops is off). Queue once."},
            status=404)

    async def _run(work):
        import asyncio

        return await asyncio.get_running_loop().run_in_executor(None, work)

    def _cache_loc(v):
        from . import store as _store
        v = str(v or "temp")
        return v if v in _store.CACHE_LOCATIONS else None

    @instance.routes.get(HOP_CACHE_ROUTE)
    async def hop_cache_size(request):
        """Size of the hop cache at ?location=temp|user."""
        from . import store as _store
        loc = _cache_loc(request.query.get("location"))
        if loc is None:
            return web.json_response({"ok": False, "error": "bad location"}, status=400)
        files, size = await _run(lambda: _store.cache_size(loc))
        return web.json_response({"ok": True, "location": loc, "root": _store.cache_root(loc),
                                  "files": files, "bytes": size})

    @instance.routes.post(HOP_CACHE_ROUTE)
    async def hop_cache_clear(request):
        """Delete the hop cache at {"location": "temp"|"user"}."""
        from . import store as _store
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        loc = _cache_loc((body or {}).get("location"))
        if loc is None:
            return web.json_response({"ok": False, "error": "bad location"}, status=400)
        files, size = await _run(lambda: _store.clear_cache(loc))
        _SPRITES.clear()
        print(f"[{TAG}] hop cache ({loc}) cleared: {files} files, "
              f"{size / 1073741824:.2f} GB freed", flush=True)
        return web.json_response({"ok": True, "location": loc, "files": files, "bytes": size})

    @instance.routes.get(HOP_SPRITE_ROUTE)
    async def _hop_sprite(request):
        """A hop's scrub sheet: `n` frames side by side, JPEG."""
        from . import strip as _strip

        key = _key_arg(request)
        if key is None:
            return web.json_response({"ok": False, "error": "bad key"}, status=400)
        try:
            n = max(1, min(64, int(request.query.get("n") or _strip.SPRITE_N)))
            # a stretch of the entry (a hop of a sand_tie take), in frames
            lo, hi = int(request.query.get("from") or 0), int(request.query.get("to") or 0)
        except ValueError:
            n, lo, hi = _strip.SPRITE_N, 0, 0
        hit = _SPRITES.get((key, n, lo, hi))
        if hit is None:
            hs = _hop_store(key)
            if hs is None or not hs.has(key):
                return _missing(f"hop {key[:8]}")

            def work():
                # Only the n frames the sheet shows, decoded small. `get()`
                # would build a full-resolution float copy of the whole hop.
                info = hs.meta(key)
                if info is None:
                    return None
                total = int(info["frames"])
                a = max(0, min(lo, total - 1))
                b = min(total, hi) if hi > a else total
                idx = [a + round(j * (b - a - 1) / max(1, n - 1)) for j in range(n)]
                frames = hs.frames(key, _strip.SPRITE_H, idx)
                return None if frames is None else _strip.sprite(frames, n)

            try:
                hit = await _run(work)
            except Exception as exc:  # noqa: BLE001
                print(f"[{TAG}] hop_sprite failed for {key[:8]}: {exc!r}", flush=True)
                return web.json_response({"ok": False, "error": str(exc)}, status=500)
            if hit is None:
                return _missing(f"hop {key[:8]}")
            if len(_SPRITES) >= _SPRITES_MAX:
                _SPRITES.clear()
            _SPRITES[(key, n, lo, hi)] = hit
        return web.Response(body=hit[0], content_type="image/jpeg",
                            headers={"X-Cells": str(hit[1]),
                                     "Cache-Control": "max-age=3600"})

    async def _serve_clip(name, build, *keys):
        """Encode once into the store's preview folder, then serve the file.

        A file response, because a browser `<video>` seeks with byte ranges.
        The folder sits inside the hop store, so it is wiped with it.
        """
        import asyncio
        from . import strip as _strip
        hs = _hop_store(*keys)
        if hs is None:
            return None
        path = _strip.preview_path(hs, name)
        if not _os.path.exists(path):
            # The small preview pool (strip.PREVIEW_WORKERS), shared with the
            # background prewarm: a wall of tiles queues instead of pegging every core.
            fut = _strip.submit_preview(path, lambda p: build(hs, p))
            if not await asyncio.wrap_future(fut):
                return None
        return web.FileResponse(path, headers={"Content-Type": "video/mp4"})

    @instance.routes.get(HOP_CLIP_ROUTE)
    async def _hop_clip(request):
        """One cached hop, whole, with its audio, as a small MP4."""
        from . import strip as _strip

        key = _key_arg(request)
        if key is None:
            return web.json_response({"ok": False, "error": "bad key"}, status=400)

        def build(hs, path):
            return _strip.build_hop_clip(hs, key, path)

        name = _strip.hop_clip_name(key)
        # `fix` = "kept" or "try", `v` = the fixes' own time stamp, so a new try is a new file
        fix = str(request.query.get("fix") or "")
        if fix in ("kept", "try"):
            ver = "".join(c for c in str(request.query.get("v") or "") if c.isdigit())[:20]
            name = f"{name}_{fix}{ver}"

            def build(hs, path):  # noqa: F811
                return _strip.build_fixed_clip(hs, key, path, with_try=fix == "try")

        try:
            resp = await _serve_clip(name, build, key)
        except Exception as exc:  # noqa: BLE001
            print(f"[{TAG}] hop_clip failed for {key[:8]}: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        return resp or _missing(f"hop {key[:8]}")

    @instance.routes.get(HOP_FIX_ROUTE)
    async def _hop_fix_get(request):
        """The fixes of one cached hop, and whether it can take one."""
        from . import hop_fix as _fix
        key = _key_arg(request)
        if key is None:
            return web.json_response({"ok": False, "error": "bad key"}, status=400)
        hs = _hop_store(key)
        if hs is None:
            return _missing(f"hop {key[:8]}")
        from . import patch_prompt as _pp
        meta = hs.meta(key) or {}
        info = _fix.source_info(hs, key)
        return web.json_response({"ok": True, "ready": _fix.has_source(hs, key),
                                  # as text: a seed can be larger than a browser number holds
                                  "seed": str(info.get("seed", "")),
                                  "talk": _pp.take_talk(info["take"]) if info.get("take") else [],
                                  "song": bool(info.get("song")),
                                  "frames": int(meta.get("frames") or 0),
                                  "size": [int(meta.get("width") or 0), int(meta.get("height") or 0)],
                                  **_fix.describe(hs, key)})

    @instance.routes.post(HOP_FIX_ROUTE)
    async def _hop_fix_post(request):
        """keep the latest try / drop a fix / spell one line out as three steps."""
        from . import hop_fix as _fix
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = None
        body = body if isinstance(body, dict) else {}
        key = str(body.get("key") or "").strip().lower()
        if not key or len(key) > 128 or any(c not in "0123456789abcdef" for c in key):
            return web.json_response({"ok": False, "error": "bad key"}, status=400)
        hs = _hop_store(key)
        if hs is None:
            return _missing(f"hop {key[:8]}")
        action = body.get("action")
        try:
            if action == "keep":
                _fix.keep(hs, key)
            elif action == "drop":
                if not _fix.drop(hs, key, str(body.get("name") or _fix.TRY)):
                    return web.json_response({"ok": False, "error": "that fix is already gone"})
            elif action == "words":
                from . import hop_fix_node as _node
                info = _fix.source_info(hs, key)
                if not info:
                    return web.json_response({"ok": False, "error":
                                              "Queue the film once more, then this hop can be fixed."})
                if instance.prompt_queue.get_tasks_remaining():
                    # listening takes the graphics card for a moment: never beside a render
                    return web.json_response({"ok": False, "error":
                                              "Wait until the running job is done, then press it again."})
                got = await _run(lambda: _node.words_between(
                    hs, key, info, float(body.get("start_s") or 0), float(body.get("end_s") or 0),
                    int(body.get("tail") or 0)))
                return web.json_response({"ok": True, **got})
            elif action == "spell":
                from . import llm as _llm
                from . import patch_prompt as _pp
                from .hop_fix_node import window_prompt
                line = " ".join(str(body.get("change") or "").split())
                src = _fix.load_source(hs, key)
                if not line or src is None:
                    return web.json_response({"ok": False, "error": (
                        "Write what should happen first." if not line
                        else "Queue the film once more, then this hop can be fixed.")})
                ready, why = await _writer_ready()
                if not ready:
                    return web.json_response({"ok": False, "error": (
                        f"{why} Or type the steps yourself, one per line.")})
                conn = _llm.load_conn()
                text, t0, t1, clip_s = window_prompt(
                    src[0], int((hs.meta(key) or {}).get("frames") or 0),
                    float(body.get("start_s") or 0), float(body.get("end_s") or 0))
                raw = await _llm.complete(
                    conn["server_url"], conn["model"],
                    _pp.expand_messages(text, line, t0, t1, clip_s),
                    schema=_pp.EXPAND_SCHEMA, max_tokens=700)
                return web.json_response({"ok": True, "change": _pp.parse_expansion(raw)})
            else:
                return web.json_response({"ok": False, "error": "unknown action"}, status=400)
        except Exception as exc:  # noqa: BLE001
            print(f"[{TAG}] hop_fix {action} failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)})
        return web.json_response({"ok": True, **_fix.describe(hs, key)})

    # -- render monitor: a phone-friendly page that follows a run from the hop cache --
    # (works whoever queued the run; open http://<pc>:8188/h3_ref_chain/monitor with --listen)
    @instance.routes.get(MONITOR_ROUTE)
    async def _monitor_page(request):
        from . import monitor as _monitor
        return web.Response(text=_monitor.PAGE, content_type="text/html")

    @instance.routes.get(MONITOR_STATE_ROUTE)
    async def _monitor_state(request):
        from . import monitor as _monitor
        try:
            out = await _run(_monitor.run_state)
            out["links"] = _monitor.links()
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        return web.json_response(out)

    @instance.routes.get(SEAM_CLIP_ROUTE)
    async def _seam_clip(request):
        """A join as the master delivers it: `a`'s tail, then `b` past the trim.

        `trim` is the overlap in frames, 0 for a restart. The timeline passes
        the value the run itself used, from the run record.
        """
        from . import strip as _strip

        a = _key_arg(request, "a")
        b = _key_arg(request, "b")
        if a is None or b is None:
            return web.json_response({"ok": False, "error": "bad key"}, status=400)
        try:
            trim = max(0, min(240, int(request.query.get("trim") or 0)))
        except ValueError:
            trim = 0
        try:
            tail = max(0, min(240, int(request.query.get("tail") or 0)))
        except ValueError:
            tail = 0

        def build(hs, path):
            ma, mb = hs.meta(a), hs.meta(b)
            sa, sb = hs.audio(a), hs.audio(b)
            if None in (ma, mb, sa, sb):
                return False
            ia, ib = _strip.seam_indices(ma["frames"], mb["frames"], trim, fps=hs.fps,
                                         tail_frames=tail)
            fa = hs.frames(a, _strip.CLIP_H, ia)
            fb = hs.frames(b, _strip.CLIP_H, ib)
            if fa is None or fb is None:
                return False
            imgs, wav = _strip.seam(fa, sa[0], fb, sb[0], sa[1], trim, fps=hs.fps,
                                    tail_frames=tail)
            _strip.encode_clip(imgs, wav, sa[1], path, fps=hs.fps)
            return True

        try:
            resp = await _serve_clip(f"seam_{a}_{b}_{trim}_{tail}", build, a, b)
        except Exception as exc:  # noqa: BLE001
            print(f"[{TAG}] seam_clip failed for {a[:8]}|{b[:8]}: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        return resp or _missing(f"the {a[:8]}|{b[:8]} join")

def _register_mv_routes(instance, web):
    @instance.routes.get(MV_CAPS_ROUTE)
    async def _mv_capabilities(_request):
        import asyncio
        from . import mv_studio as _mvs

        try:
            got = await asyncio.get_running_loop().run_in_executor(
                None, _mvs.capabilities)
            return web.json_response(got)
        except Exception as exc:  # noqa: BLE001
            print(f"[{TAG}] mv capabilities failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    @instance.routes.get(MV_SONGMAP_STATUS_ROUTE)
    async def _mv_songmap_status(request):
        from . import mv_studio as _mvs

        song = str(request.rel_url.query.get("song") or "").strip()
        return web.json_response(_mvs.song_map_status(song))

    @instance.routes.post(MV_SONGMAP_ROUTE)
    async def _mv_songmap(request):
        import asyncio
        from . import mv_studio as _mvs

        try:
            body = await request.json()
        except Exception:
            body = {}
        body = body if isinstance(body, dict) else {}
        song = str(body.get("song") or "").strip()
        listen = bool(body.get("listen"))
        secs = body.get("sections") if isinstance(body.get("sections"), list) else None
        pat = body.get("pattern") if isinstance(body.get("pattern"), list) else None
        end_s = _secs_or_none(body.get("end_s"))
        try:
            got = await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: _mvs.analyze_song(
                    song, listen=listen, sections=secs, pattern=pat, end_s=end_s,
                    lyrics=str(body.get("lyrics") or "")))
            return web.json_response(got)
        except Exception as exc:  # noqa: BLE001
            print(f"[{TAG}] mv song_map failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    @instance.routes.post(MV_SOLVE_ROUTE)
    async def _mv_solve(request):
        import asyncio
        from . import mv_studio as _mvs

        try:
            body = await request.json()
        except Exception:
            body = {}
        body = body if isinstance(body, dict) else {}
        song = str(body.get("song") or "").strip()
        secs = body.get("sections") if isinstance(body.get("sections"), list) else []
        listen = bool(body.get("listen"))
        pat = body.get("pattern") if isinstance(body.get("pattern"), list) else None
        end_s = _secs_or_none(body.get("end_s"))
        try:
            got = await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: _mvs.solve_mv(
                    song, secs, listen=listen, pattern=pat, end_s=end_s,
                    lyrics=str(body.get("lyrics") or "")))
            return web.json_response(got)
        except Exception as exc:  # noqa: BLE001
            print(f"[{TAG}] mv solve failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    @instance.routes.post(MV_GRAPH_ROUTE)
    async def _mv_build_graph(request):
        import asyncio
        from . import mv_studio as _mvs

        try:
            body = await request.json()
        except Exception:
            body = {}
        body = body if isinstance(body, dict) else {}
        kind = str(body.get("kind") or "image").strip().lower()
        try:
            if kind == "refmod":
                got = await asyncio.get_running_loop().run_in_executor(
                    None,
                    lambda: _mvs.build_refmod_graph(
                        name=str(body.get("name") or "hero"),
                        stills=list(body.get("stills") or []),
                        clip=body.get("clip") if isinstance(body.get("clip"), dict) else None,
                        voice=str(body.get("voice") or ""),
                        subfolder=str(body.get("subfolder") or ""),
                        description=str(body.get("description") or ""),
                        layout=str(body.get("layout") or "separate_pictures"),
                        role=str(body.get("role") or "identity"),
                        default_step_curve=str(body.get("default_step_curve") or "full"),
                        subject_mask=str(body.get("subject_mask") or "off"),
                        background_retention=float(body.get("background_retention") or 0.0),
                        background_mode=str(body.get("background_mode") or "blur_bg"),
                        fit_mode=str(body.get("fit_mode") or "crop"),
                        crop_margin=float(body.get("crop_margin") or 0.0),
                        max_tokens=int(body.get("max_tokens") or 0),
                    ))
            elif kind == "song":
                got = await asyncio.get_running_loop().run_in_executor(
                    None,
                    lambda: _mvs.build_song_graph(
                        engine=str(body.get("engine") or ""),
                        style=str(body.get("style") or ""),
                        lyrics=str(body.get("lyrics") or ""),
                        mode=str(body.get("mode") or "full"),
                        max_duration=float(body.get("max_duration") or 120.0),
                        seed=int(body.get("seed") or 0),
                        vocals_only=bool(body.get("vocals_only")),
                        filename_prefix=str(body.get("filename_prefix") or "audio/mv_yue2"),
                    ))
            elif kind == "sam3_track":
                got = await asyncio.get_running_loop().run_in_executor(
                    None,
                    lambda: _mvs.build_sam3_track_graph(
                        video=str(body.get("video") or "").strip(),
                        start_s=float(body.get("start_s") or 0.0),
                        end_s=float(body.get("end_s") or 0.0),
                        aspect=str(body.get("aspect") or "").strip(),
                        max_objects=int(body.get("max_objects") or 6),
                        threshold=float(body.get("threshold") or 0.5),
                        force=bool(body.get("force")),
                    ))
            else:
                got = await asyncio.get_running_loop().run_in_executor(
                    None,
                    lambda: _mvs.build_image_graph(
                        profile_id=str(body.get("profile_id") or ""),
                        prompt=str(body.get("prompt") or ""),
                        negative_prompt=str(body.get("negative_prompt") or ""),
                        ref_files=list(body.get("ref_files") or []),
                        aspect=str(body.get("aspect") or "16:9"),
                        width=int(body.get("width") or 0),
                        height=int(body.get("height") or 0),
                        megapixels=float(body.get("megapixels") or 0.0),
                        seed=int(body.get("seed") or 0),
                        steps=int(body.get("steps") or 0),
                        filename_prefix=str(body.get("filename_prefix") or "mv_forge/asset"),
                    ))
            return web.json_response({"ok": True, **got})
        except Exception as exc:  # noqa: BLE001
            print(f"[{TAG}] mv build_graph failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    @instance.routes.post(MV_EXTRACT_FRAME_ROUTE)
    async def _mv_extract_frame(request):
        import asyncio
        from . import mv_studio as _mvs

        try:
            body = await request.json()
        except Exception:
            body = {}
        body = body if isinstance(body, dict) else {}
        video = str(body.get("video") or "").strip()
        fidx = int(body.get("frame_idx") or 0)
        ts = _secs_or_none(body.get("time_s"))
        out_name = str(body.get("out_name") or "").strip()
        # The SWAP's own clip window and aspect: frame N here is source[N].
        start_s = _secs_or_none(body.get("start_s")) or 0.0
        end_s = _secs_or_none(body.get("end_s")) or 0.0
        aspect = str(body.get("aspect") or "").strip()
        try:
            got = await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: _mvs.extract_clip_frame(
                    video, frame_idx=fidx, time_s=ts, out_name=out_name,
                    start_s=start_s, end_s=end_s, aspect=aspect))
            return web.json_response(got)
        except Exception as exc:  # noqa: BLE001
            print(f"[{TAG}] mv extract_frame failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    @instance.routes.post(SWAP_PICK_ROUTE)
    async def _swap_pick_frames(request):
        import asyncio
        from . import swap_pick as _sp

        try:
            body = await request.json()
        except Exception:
            body = {}
        body = body if isinstance(body, dict) else {}
        try:
            got = await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: _sp.pick_frames(
                    str(body.get("video") or "").strip(),
                    start_s=_secs_or_none(body.get("start_s")) or 0.0,
                    end_s=_secs_or_none(body.get("end_s")) or 0.0,
                    aspect=str(body.get("aspect") or "").strip(),
                    max_pins=int(body.get("max_pins") or 3),
                    identities=[i for i in (body.get("identities") or []) if isinstance(i, dict)],
                    who=[str(w or "") for w in (body.get("who") or [])]))
            return web.json_response(got)
        except Exception as exc:  # noqa: BLE001
            print(f"[{TAG}] swap pick_frames failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    @instance.routes.post(EXTEND_PROBE_ROUTE)
    async def _extend_probe(request):
        import asyncio
        from . import extend as _extend

        try:
            body = await request.json()
        except Exception:
            body = {}
        body = body if isinstance(body, dict) else {}
        try:
            got = await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: _extend.probe(
                    str(body.get("file") or "").strip(),
                    int(body.get("width") or 0),
                    int(body.get("height") or 0)))
            return web.json_response(got)
        except Exception as exc:  # noqa: BLE001
            print(f"[{TAG}] extend probe failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    @instance.routes.post(SWAP_PAINT_PROMPT_ROUTE)
    async def _swap_paint_prompt(request):
        from . import swap_pick as _sp

        try:
            body = await request.json()
        except Exception:
            body = {}
        body = body if isinstance(body, dict) else {}
        try:
            ids = [i for i in (body.get("identities") or []) if isinstance(i, dict)]
            who = [str(w or "") for w in (body.get("who") or [])]
            ppl = int(body.get("people") or 0)
            return web.json_response({"ok": True, "prompt": _sp.paint_prompt(ids, who, ppl),
                                      "prompts": _sp.pass_prompts(ids, who, ppl)})
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    @instance.routes.post(SWAP_CHECK_PIN_ROUTE)
    async def _swap_check_pin(request):
        import asyncio
        from . import swap_pick as _sp

        try:
            body = await request.json()
        except Exception:
            body = {}
        body = body if isinstance(body, dict) else {}
        try:
            got = await asyncio.get_running_loop().run_in_executor(
                None, lambda: _sp.check_paint(str(body.get("src") or ""),
                                              dict(body.get("file") or {})))
            return web.json_response(got)
        except Exception as exc:  # noqa: BLE001
            print(f"[{TAG}] swap check_pin failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "problem": str(exc)}, status=400)

    @instance.routes.post(SWAP_TRACK_SUMMARY_ROUTE)
    async def _swap_track_summary(request):
        import asyncio
        from . import swap_pick as _sp

        try:
            body = await request.json()
        except Exception:
            body = {}
        body = body if isinstance(body, dict) else {}
        try:
            got = await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: _sp.track_summary(
                    str(body.get("track_key") or "").strip(),
                    video_name=str(body.get("video") or "").strip(),
                    start_s=_secs_or_none(body.get("start_s")),
                    end_s=_secs_or_none(body.get("end_s")),
                    aspect=str(body.get("aspect") or "").strip()))
            return web.json_response(got)
        except Exception as exc:  # noqa: BLE001
            print(f"[{TAG}] swap track_summary failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    @instance.routes.post(SWAP_PLAN_PINS_ROUTE)
    async def _swap_plan_pins(request):
        import asyncio
        from . import swap_pick as _sp

        try:
            body = await request.json()
        except Exception:
            body = {}
        body = body if isinstance(body, dict) else {}
        try:
            def _run():
                key = str(body.get("track_key") or "").strip()
                meta, _masks = _sp.load_track(key)
                if meta is None:
                    raise FileNotFoundError(f"SAM3 track '{key}' not found")
                vid = str(body.get("video") or meta.get("video") or "").strip()
                ss = float(_secs_or_none(body.get("start_s")) or meta.get("start_s") or 0.0)
                es = float(_secs_or_none(body.get("end_s")) or meta.get("end_s") or 0.0)
                raw_cuts = body.get("cuts")
                cuts = ([int(c) for c in raw_cuts] if isinstance(raw_cuts, list)
                        else (_sp.detect_cuts(vid, start_s=ss, end_s=es, n_frames=meta.get("n_frames", 0)) if vid else []))
                ids = [i for i in (body.get("identities") or []) if isinstance(i, dict)]
                who = [str(w or "") for w in (body.get("who") or [])]
                cast = body.get("cast") if isinstance(body.get("cast"), dict) else None
                max_pins = max(1, min(6, int(body.get("max_pins") or 4)))
                plan = _sp.plan_from_track(meta, cuts, ids, who=who, max_pins=max_pins, cast=cast)
                return {"ok": True, "track_key": key, "cuts": cuts, **plan}

            got = await asyncio.get_running_loop().run_in_executor(None, _run)
            return web.json_response(got)
        except Exception as exc:  # noqa: BLE001
            print(f"[{TAG}] swap plan_pins failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    @instance.routes.post(SWAP_PREP_CROP_ROUTE)
    async def _swap_prep_crop(request):
        import asyncio
        from . import swap_pick as _sp

        try:
            body = await request.json()
        except Exception:
            body = {}
        body = body if isinstance(body, dict) else {}
        try:
            got = await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: _sp.prep_crop_job(
                    str(body.get("base_file") or "").strip(),
                    int(body.get("frame_idx") or 0),
                    str(body.get("track_key") or "").strip(),
                    int(body.get("obj_id") or 0),
                    str(body.get("ref_file") or "").strip(),
                    dict(body.get("ident") or {}),
                    who_text=str(body.get("who") or ""),
                    mode=str(body.get("mode") or "replace_person"),
                    pad=float(body.get("pad") or 0.30)))
            return web.json_response(got)
        except Exception as exc:  # noqa: BLE001
            print(f"[{TAG}] swap prep_crop failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    @instance.routes.post(SWAP_STITCH_CROP_ROUTE)
    async def _swap_stitch_crop(request):
        import asyncio
        from . import swap_pick as _sp

        try:
            body = await request.json()
        except Exception:
            body = {}
        body = body if isinstance(body, dict) else {}
        try:
            got = await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: _sp.stitch_crop_job(
                    str(body.get("base_file") or "").strip(),
                    dict(body.get("painted_file") or {}),
                    str(body.get("track_key") or "").strip(),
                    int(body.get("frame_idx") or 0),
                    int(body.get("obj_id") or 0),
                    list(body.get("crop_rect") or []),
                    out_name=str(body.get("out_name") or "").strip()))
            return web.json_response(got)
        except Exception as exc:  # noqa: BLE001
            print(f"[{TAG}] swap stitch_crop failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    @instance.routes.post(MV_IMPORT_ROUTE)
    async def _mv_import_output(request):
        import asyncio
        from . import mv_studio as _mvs

        try:
            body = await request.json()
        except Exception:
            body = {}
        body = body if isinstance(body, dict) else {}
        try:
            got = await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: _mvs.import_output(
                    filename=str(body.get("filename") or ""),
                    subfolder=str(body.get("subfolder") or ""),
                    output_type=str(body.get("output_type") or "output"),
                    dest_name=str(body.get("dest_name") or ""),
                    kind=str(body.get("kind") or "image"),
                    tag=str(body.get("tag") or ""),
                    desc=str(body.get("desc") or ""),
                    role=str(body.get("role") or "cast"),
                    register_bible=bool(body.get("register_bible")),
                ))
            return web.json_response(got)
        except Exception as exc:  # noqa: BLE001
            print(f"[{TAG}] mv import_output failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    @instance.routes.post(MV_IDEATE_ROUTE)
    async def _mv_ideate(request):
        from . import llm as _llm
        from . import mv_studio as _mvs

        try:
            body = await request.json()
        except Exception:
            body = {}
        body = body if isinstance(body, dict) else {}
        idea = str(body.get("idea") or "").strip()
        if not idea:
            return web.json_response({"ok": False, "error": "Write a short MV concept or vibe first."})

        auto_wake = bool(body.get("auto_wake", True))
        ready, why = await _writer_ready(auto_wake)
        if not ready:
            return web.json_response(_writer_refusal(why))
        conn = _llm.load_conn()

        try:
            found = await _llm.models(conn["server_url"])
        except Exception:
            found = []
        if not conn.get("model") or (found and not any(m.get("id") == conn.get("model") for m in found if isinstance(m, dict))):
            loaded = [m for m in found if isinstance(m, dict) and m.get("loaded") is True]
            pick = loaded[0] if loaded else (found[0] if found and isinstance(found[0], dict) else None)
            if pick and pick.get("id"):
                conn["model"] = str(pick["id"])
        if not conn.get("model"):
            return web.json_response(
                {"ok": False, "error": "No LLM model selected / loaded — open Studio's ⚙ LLM Settings and pick one."})

        async def complete_fn(messages, schema=None):
            return await _llm.complete(
                conn["server_url"],
                conn["model"],
                messages,
                schema=schema,
                temperature=float(conn.get("temperature") or 0.6),
            )

        try:
            got = await _mvs.ideate_mv(
                idea,
                complete_fn=complete_fn,
                cast_rows=body.get("cast_rows") if isinstance(body.get("cast_rows"), list) else None,
                aspect=str(body.get("aspect") or "16:9"),
                duration_target_s=int(body.get("duration_target_s") or 105),
                image_profile=str(body.get("image_profile") or "qwen_viggle_6step"),
                language=str(body.get("language") or "auto"),
                vocal_mode=str(body.get("vocal_mode") or "auto"),
                lyrics_only=bool(body.get("lyrics_only")),
                existing_style=str(body.get("song_style") or ""),
                existing_title=str(body.get("title") or ""),
                backdrop=str(body.get("backdrop") or "black"),
            )
            if not conn.get("keep_warm"):
                try:
                    await _llm.unload(conn["server_url"], conn["model"])
                except Exception:
                    pass
            return web.json_response(got)
        except Exception as exc:  # noqa: BLE001
            print(f"[{TAG}] mv ideate failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)})


def _agent_token_path():
    return _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), AGENT_TOKEN_FILE)


def _agent_token():
    """The key other agents connect with, or "" while that is switched off."""
    try:
        with open(_agent_token_path(), encoding="utf-8") as fh:
            return str((_json.load(fh) or {}).get("token") or "").strip()
    except (OSError, ValueError, AttributeError):
        return ""


def _set_agent_token(on):
    path = _agent_token_path()
    if not on:
        if _os.path.isfile(path):
            _os.remove(path)
        return ""
    tok = _agent_token() or _secrets.token_urlsafe(32)
    with open(path, "w", encoding="utf-8") as fh:
        _json.dump({"token": tok}, fh, indent=2)
    return tok


def _is_loopback_request(request):
    """Strict loopback verification on Host header (stripping :port / [::1]:port) and remote peer."""
    raw_host = str(request.headers.get("Host") or "").strip().lower()
    if not raw_host:
        return False
    if raw_host.startswith("["):
        end_b = raw_host.find("]")
        if end_b < 0:
            return False
        host_only = raw_host[1:end_b]
        rest = raw_host[end_b + 1:]
        if rest and not (rest.startswith(":") and rest[1:].isdigit()):
            return False
    elif ":" in raw_host:
        h_part, p_part = raw_host.rsplit(":", 1)
        host_only = h_part if p_part.isdigit() else raw_host
    else:
        host_only = raw_host
    if host_only not in {"127.0.0.1", "localhost", "::1"}:
        return False

    remote = getattr(request, "remote", None)
    transport = getattr(request, "transport", None)
    if remote is None:
        return transport is None
    return str(remote).strip().lower() in {"127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1"}


def _check_agent_token(request):
    auth = str(request.headers.get("Authorization") or "").strip()
    expected = _agent_token()
    if not expected or not auth.lower().startswith("bearer "):
        return False
    return _hmac.compare_digest(auth[7:].strip().encode(), expected.encode())


_FILMS = {"nodes": {}, "latest": "", "asks": {}}     # the panels' last word on each node


def _keep_film(state):
    """Store what a panel says about its node. Only known fields: this text reaches a model."""
    state = state if isinstance(state, dict) else {}
    from . import agent as _agent
    known = _agent.catalog()
    def pick(key, node):
        src = state.get(key)
        if not isinstance(src, dict):
            return {} if key == "widgets" else None
        return {k: v for k, v in src.items() if (known.get(k) or {}).get("node") == node}
    film = {"node_id": str(state.get("node_id") or "default"), "widgets": pick("widgets", "chain"),
            "dials": pick("dials", "dials"), "tab": str(state.get("tab") or ""),
            "mode": str(state.get("mode") or ""), "cached": int(state.get("cached") or 0),
            "models": [str(m)[:200] for m in (state.get("models") or [])[:12]]}
    _FILMS["nodes"].pop(film["node_id"], None)
    _FILMS["nodes"][film["node_id"]] = film
    while len(_FILMS["nodes"]) > 12:
        _FILMS["nodes"].pop(next(iter(_FILMS["nodes"])))
    _FILMS["latest"] = film["node_id"]
    return film


def _tell_panels(event, data):
    try:
        from server import PromptServer
        PromptServer.instance.send_sync(event, data)
        return True
    except Exception:
        return False


async def _ask_panel(node_id="", wait=2.5):
    """The film as it stands in the browser this second, or None when no panel answers."""
    import asyncio
    ask = _secrets.token_hex(6)
    fut = asyncio.get_running_loop().create_future()
    _FILMS["asks"][ask] = fut
    try:
        if not _tell_panels("htc_agent_ask", {"ask": ask, "node_id": str(node_id or "")}):
            return None
        return await asyncio.wait_for(fut, wait)
    except asyncio.TimeoutError:
        return None
    finally:
        _FILMS["asks"].pop(ask, None)


def _writer_line(_llm):
    conn = _llm.load_conn()
    spec = _llm.backend_spec(conn.get("backend"))
    if not spec.get("local_vram", True):
        return f"{spec['label']}, model {conn.get('model')}, online. You can answer during a render."
    return (f"{spec['label']}, model {conn.get('model')}, on the user's own machine. You share the graphics "
            "card with the render: you sleep while it runs and wake after it.")


def _register_agent_routes(instance, web):
    from . import agent as _agent

    async def _body(request):
        try:
            body = await request.json()
        except Exception:
            return {}
        return body if isinstance(body, dict) else {}

    @instance.routes.post(AGENT_STATE_ROUTE)
    async def _agent_state(request):
        body = await _body(request)
        film = _keep_film(body.get("state"))
        fut = _FILMS["asks"].get(str(body.get("ask") or ""))
        if fut is not None and not fut.done():
            fut.set_result(film)
        return web.json_response({"ok": True})

    @instance.routes.post(AGENT_CHAT_ROUTE)
    async def _agent_chat(request):
        """One message to the control centre: a reply and cards, never a change."""
        from . import llm as _llm
        body = await _body(request)
        text = str(body.get("text") or "").strip()
        if not text:
            return web.json_response({"ok": False, "error": "Write something first."})
        film = _keep_film(body.get("state"))
        turn = str(body.get("turn") or "")
        direct = _agent.quick(text, film)
        if direct is not None:
            cards, errors = _agent.make_cards(direct, film)
            return web.json_response({"ok": True, "reply": "; ".join(errors) if errors else
                                      ("" if cards else "It is already set that way."), "cards": cards, "steps": []})
        ready, why = await _writer_ready()
        if not ready:
            return web.json_response(_writer_refusal(why))
        conn = _llm.load_conn()

        async def complete(messages, schema):
            return await _stoppable(turn, _llm.complete(
                conn["server_url"], conn["model"], messages, schema=schema, temperature=0.3, max_tokens=4096))

        def on_step(step):
            _tell_panels("htc_agent_step", {"turn": turn, **step})
        try:
            out = await _agent.turn(text, film, complete, thread=body.get("thread") or [],
                                    gpu=_agent.gpu_text(_llm), writer=_writer_line(_llm), on_step=on_step)
        except _llm.LLMError as exc:
            return web.json_response(_writer_refusal(exc))
        except Exception as exc:
            print(f"[{TAG}] control centre failed: {exc!r}", flush=True)
            return web.json_response({"ok": False, "error": str(exc)})
        return web.json_response({"ok": True, **out})

    @instance.routes.post(AGENT_STOP_ROUTE)
    async def _agent_stop(request):
        from . import llm as _llm
        task = _llm.ANSWERS.get(str((await _body(request)).get("turn") or ""), (None,))[0]
        if task is not None:
            task.cancel()
        return web.json_response({"ok": True, "stopped": task is not None})

    @instance.routes.post(AGENT_CONNECT_ROUTE)
    async def _agent_connect(request):
        """Switch the door for other agents on or off. The key is shown to this computer only."""
        if not _is_loopback_request(request):
            return web.json_response({"ok": False, "error": "Open ComfyUI on this computer to use this."}, status=403)
        body = await _body(request)
        try:
            tok = _set_agent_token(bool(body["on"])) if "on" in body else _agent_token()
        except OSError as exc:
            return web.json_response({"ok": False, "error": f"The key could not be saved: {exc}"})
        return web.json_response({"ok": True, "on": bool(tok), "token": tok})

    @instance.routes.get(AGENT_MCP_ROUTE)
    async def _agent_mcp_stream(request):
        # The protocol's answer for "this server never speaks first".
        return web.Response(status=405, headers={"Allow": "POST"})

    @instance.routes.post(AGENT_MCP_ROUTE)
    async def _agent_mcp(request):
        if not _is_loopback_request(request):
            return web.json_response({"error": "this computer only"}, status=403)
        if not _check_agent_token(request):
            return web.json_response({"error": "wrong or missing key"}, status=401)
        try:
            req = await request.json()
        except Exception:
            return web.json_response({"jsonrpc": "2.0", "id": None,
                                      "error": {"code": -32700, "message": "Parse error"}}, status=400)
        film, args = None, {}
        if isinstance(req, dict) and req.get("method") == "tools/call":
            params = req.get("params") if isinstance(req.get("params"), dict) else {}
            args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            if params.get("name") in _agent.TOOL_NAMES - {"htc_guide"}:
                film = await _ask_panel(args.get("node_id"))
                if film is None:
                    return web.json_response({"jsonrpc": "2.0", "id": req.get("id"), "result": {
                        "isError": True, "content": [{"type": "text", "text":
                        "No HTC panel answered. Ask the user to open ComfyUI in the browser with an "
                        "H3 Ref2VA Chain node in the graph."}]}})

        def call(name, arguments):
            from . import llm as _llm
            text, cards, failed = _agent.call_tool(name, arguments, film or {}, gpu=_agent.gpu_text(_llm))
            if cards:
                _tell_panels("htc_agent_cards", {"node_id": film["node_id"], "cards": cards,
                                                 "note": str(arguments.get("note") or "")[:400]})
            return text, failed
        out = _agent.mcp(req, call)
        return web.Response(status=202) if out is None else web.json_response(out)


def register():
    """Attach the route if a PromptServer exists. Never raises on import."""
    try:
        from aiohttp import web
        from server import PromptServer
    except ImportError:
        return False
    instance = getattr(PromptServer, "instance", None)
    if instance is None or not hasattr(instance, "routes"):
        return False

    _register_vocab_media_routes(instance, web)
    _register_refmod_routes(instance, web)
    _register_llm_routes(instance, web)
    _register_plan_routes(instance, web)
    _register_swap_routes(instance, web)
    _register_standard_routes(instance, web)
    _register_hop_monitor_routes(instance, web)
    _register_mv_routes(instance, web)
    _register_agent_routes(instance, web)

    try:
        from .htc_sandtie import routes as _st_routes
        _st_routes.register_sandtie_routes(instance, web)
    except Exception as exc:  # noqa: BLE001
        print(f"[{TAG}] SandTie routes skipped: {exc!r}", flush=True)

    return True
