"""SandTie HTTP routes (/h3_ref_chain/sandtie/*), 128px thumb cache, Auto-Wake writer, and Reference Bible CRUD."""
from __future__ import annotations

import asyncio
import functools
import hashlib
import os

SANDTIE_OPTIONS_ROUTE = "/h3_ref_chain/sandtie/options"
SANDTIE_WRITE_ROUTE = "/h3_ref_chain/sandtie/write"
SANDTIE_EXTRACT_ROUTE = "/h3_ref_chain/sandtie/extract_video"
SANDTIE_PRESET_ROUTE = "/h3_ref_chain/sandtie/preset"
SANDTIE_REFBANK_ROUTE = "/h3_ref_chain/sandtie/ref_bank"
SANDTIE_THUMB_ROUTE = "/h3_ref_chain/sandtie/thumb"
SANDTIE_DIRECTOR_VISION_ROUTE = "/h3_ref_chain/sandtie/director_vision"
SANDTIE_TWEAK_ROUTE = "/h3_ref_chain/sandtie/tweak_shot"
SANDTIE_TIGHTEN_ROUTE = "/h3_ref_chain/sandtie/tighten"
SANDTIE_STORYBOARD_PLAN_ROUTE = "/h3_ref_chain/sandtie/storyboard_plan"
SANDTIE_STORYBOARD_STITCH_ROUTE = "/h3_ref_chain/sandtie/storyboard_stitch"
SANDTIE_EDITORIAL_COOK_ROUTE = "/h3_ref_chain/sandtie/editorial_cook"

TAG = "HandTieClips-SandTie"


def _build_ref_thumb(src_path: str, width: int = 128) -> str | None:
    from . import refs as _refs
    try:
        from PIL import Image, ImageOps
    except Exception:
        return None
    if not src_path or not os.path.isfile(src_path):
        return None
    w = max(48, min(320, int(width or 128)))
    try:
        st = os.stat(src_path)
        key = f"{os.path.basename(src_path)}|{int(st.st_mtime)}|{st.st_size}|{w}"
    except Exception:
        key = f"{src_path}|{w}"
    tdir = _refs.thumb_cache_dir()
    digest = hashlib.sha1(key.encode("utf-8", "ignore")).hexdigest()[:24]
    out_path = os.path.join(tdir, f"{digest}_{w}.jpg")
    if os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
        return out_path
    try:
        with Image.open(src_path) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode in ("RGBA", "LA", "P"):
                rgba = im.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (22, 24, 28))
                bg.paste(rgba, mask=rgba.split()[-1])
                im = bg
            elif im.mode != "RGB":
                im = im.convert("RGB")
            im.thumbnail((w, w), Image.Resampling.LANCZOS)
            tmp = out_path + ".tmp"
            im.save(tmp, format="JPEG", quality=84, optimize=True)
            os.replace(tmp, out_path)
        return out_path
    except Exception:
        return None


_WAKE_LOCKS: dict = {}


async def _start_own(_llm) -> tuple[bool, str]:
    """The user's own basalt, started the way they start it. It stays up afterwards."""
    loop = asyncio.get_running_loop()
    lock = _WAKE_LOCKS.setdefault(loop, asyncio.Lock())
    async with lock:                    # the tab opening and a message can ask together
        if await _llm.server_running_async("basalt_own"):
            return True, "running"
        proc, why = await loop.run_in_executor(None, _llm.start_own)
        if proc is None:
            return False, why
        for _ in range(60):
            await asyncio.sleep(0.5)
            if await _llm.server_running_async("basalt_own"):
                return True, "started your basalt server"
            if proc.poll() is not None:
                said = _llm.own_last_words()
                return False, "Your basalt server closed right after starting" + (f": {said}" if said else ".")
        return False, "Your basalt server did not answer within 30 s after starting."


async def ensure_writer_ready(_llm, auto_wake: bool = True) -> tuple[bool, str]:
    conn = _llm.load_conn()
    backend = _llm.backend_name(conn.get("backend"))
    if await _llm.server_running_async(backend):
        return True, "running"
    if not _llm.backend_spec(backend).get("local_vram", True):
        if not _llm.resolve_api_key(_llm.key_ref_for(backend)):
            return False, f"{_llm.active_label()} needs an API key. Add it in Assistant > Setup."
        return False, f"{_llm.active_label()} did not answer. Check the key and your connection."
    if _llm.render_blocks(backend):
        return False, _llm.RENDER_BUSY
    if backend == "basalt_own" and auto_wake:
        return await _start_own(_llm)
    if _llm._effective_conn_mode(None, backend) == "attach" or not auto_wake:
        return False, f"{_llm.active_label()} is not running. Start it, then try again."
    lbl = (_llm.backend_spec(backend)["label"] if hasattr(_llm, "backend_spec")
           else {"ninfer": "nInfer"}.get(backend, backend))
    loop = asyncio.get_running_loop()
    lock = _WAKE_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _WAKE_LOCKS[loop] = lock
    async with lock:
        if await _llm.server_running_async(backend):
            return True, "running"
        pids_before = _llm.find_server_pids(backend) if hasattr(_llm, "find_server_pids") else []
        if len(pids_before) == 1:
            already_loading = True
        else:
            already_loading = False
            ok, msg = await _llm.start_process_async(name=backend)
            if not ok:
                return False, msg
        for wait_i in range(80):
            await asyncio.sleep(1.5)
            if await _llm.server_running_async(backend):
                return True, ("running" if already_loading else f"auto-started {lbl}")
            if wait_i >= 1 and hasattr(_llm, "find_server_pids") and not _llm.find_server_pids(backend):
                err = _llm.startup_error(backend)
                return False, f"{lbl} exited during startup{': ' + err if err else '.'}"
        return False, f"{lbl} did not answer within 120s after startup."


def _wait_for_ninfer_exit(timeout_ms: int = 2500) -> int:
    stopped = 0
    try:
        import ctypes
        from ctypes import wintypes

        TH32CS_SNAPPROCESS = 0x00000002
        SYNCHRONIZE = 0x00100000
        PROCESS_TERMINATE = 0x0001
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

        class PROCESSENTRY32(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_char * 260),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap == INVALID_HANDLE_VALUE:
            return 0
        pe = PROCESSENTRY32()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32)
        try:
            ok = k32.Process32First(snap, ctypes.byref(pe))
            while ok:
                name = (pe.szExeFile or b"").decode("latin-1", "ignore").lower()
                if name == "ninfer-serve.exe":
                    h = k32.OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE, False, pe.th32ProcessID)
                    if h:
                        if k32.TerminateProcess(h, 0):
                            print(f"[{TAG}] stopped {name} (pid {pe.th32ProcessID})", flush=True)
                            stopped += 1
                        k32.WaitForSingleObject(h, int(timeout_ms))
                        k32.CloseHandle(h)
                ok = k32.Process32Next(snap, ctypes.byref(pe))
        finally:
            k32.CloseHandle(snap)
    except Exception:
        pass
    return stopped


class _ScribeRoutes:
    """The server's route table, with every handler answering as the Scribe's writer."""

    def __init__(self, instance, llm):
        self._real, self._llm = instance, llm
        self.routes = self

    def __getattr__(self, name):
        return getattr(self._real, name)

    def _wrap(self, method, path):
        def add(handler):
            @functools.wraps(handler)
            async def run(request):
                with self._llm.job("scribe"):
                    return await handler(request)
            return getattr(self._real.routes, method)(path)(run)
        return add

    def get(self, path):
        return self._wrap("get", path)

    def post(self, path):
        return self._wrap("post", path)


def register_sandtie_routes(instance, web) -> None:
    from .. import llm as _llm
    instance = _ScribeRoutes(instance, _llm)
    from .. import media as _media
    from .. import mv_solver as _mvs
    from . import catalogs as _cat
    from . import finisher as _fin
    from . import refs as _refs
    from . import vision_cv as _vcv
    from . import writer as _wr

    def _is_dry_only_prompt(json_data) -> bool:
        if not isinstance(json_data, dict):
            return False
        prompt_map = json_data.get("prompt")
        if not isinstance(prompt_map, dict) or not prompt_map:
            return False
        htc_nodes = [
            n for n in prompt_map.values()
            if isinstance(n, dict) and n.get("class_type") == "HandTieClips"
        ]
        if not htc_nodes:
            return False
        all_dry = all(
            isinstance(n.get("inputs"), dict) and str(n["inputs"].get("dry_run") or "off") == "on"
            for n in htc_nodes
        )
        if not all_dry:
            return False
        gpu_types = ("MiniMaxH3", "KSampler", "SamplerCustom", "VAEDecode", "VAEEncode")
        return not any(
            isinstance(n, dict) and any(gt in str(n.get("class_type") or "") for gt in gpu_types)
            for n in prompt_map.values()
        )

    def _free_writer_on_prompt(json_data):
        for name in ("", "scribe")[:len(_llm.writers_in_use())]:
            with _llm.job(name):
                _free_one_writer(json_data)
        return json_data

    def _free_one_writer(json_data):
        try:
            if not _llm.configured():
                return json_data
            if _is_dry_only_prompt(json_data):
                return json_data
            conn = _llm.load_conn()
            if conn.get("unload_on_run", True):
                spec = _llm.backend_spec(conn.get("backend"))
                if not spec.get("local_vram", True):
                    return json_data
                if _llm.shares_this_gpu(conn.get("server_url")):
                    _llm.cut_answers(_llm.backend_name(conn.get("backend")))
                if not spec.get("evictable", True):
                    if (_llm._effective_conn_mode(None, conn.get("backend")) == "spawn"
                            and _llm.shares_this_gpu(conn.get("server_url"))):
                        n_stopped = _llm.stop_process(conn.get("backend"))
                        n_waited = _wait_for_ninfer_exit(1500) if spec["label"] == "nInfer" else 0 if spec["label"] == "nInfer" else 0
                        if n_stopped or n_waited:
                            _llm.fell_asleep(conn.get("backend"))
                            print(f"[{TAG}] auto-stopped {spec['label']} before render", flush=True)
                else:
                    # Never block ComfyUI's aiohttp event loop waiting on HTTP unload
                    # + VRAM settle; dispatch asynchronously when inside an active loop.
                    try:
                        loop = asyncio.get_running_loop()
                    except RuntimeError:
                        loop = None
                    if loop is not None:
                        async def _bg_unload(url=conn.get("server_url") or "", mdl=conn.get("model") or ""):
                            try:
                                if (await _llm.unload_all(url, mdl))[0]:
                                    _llm.fell_asleep()
                            except Exception:
                                pass
                        loop.create_task(_bg_unload())
                    else:
                        _llm.free_for_render()
        except Exception as exc:
            print(f"[{TAG}] on_prompt writer stop skipped: {exc!r}", flush=True)
        return json_data

    if hasattr(instance, "add_on_prompt_handler"):
        instance.add_on_prompt_handler(_free_writer_on_prompt)

    def _list_sandtie_videos():
        seen = set()
        out = []
        for f in _media.listing({"video"}):
            nm = str(f.get("name") or "").strip()
            if nm and nm not in seen:
                seen.add(nm)
                out.append(nm)
        try:
            inp_dir = _media.input_dir()
            if os.path.isdir(inp_dir):
                for nm in sorted(os.listdir(inp_dir)):
                    if nm in seen or _media.kind_of(nm) != "video":
                        continue
                    p = os.path.join(inp_dir, nm)
                    if os.path.isfile(p):
                        seen.add(nm)
                        out.append(nm)
        except Exception:
            pass
        return out

    def _resolve_sandtie_video(raw_name: str) -> str | None:
        clean = str(raw_name or "").strip().replace("\\", "/")
        if not clean:
            return None
        if clean.lower().startswith("h3_refs/"):
            clean = clean[len("h3_refs/"):]
        hit = _media.resolve(clean, kinds={"video"})
        if hit and os.path.isfile(hit):
            return hit
        base = os.path.basename(clean)
        if _media.kind_of(base) != "video":
            return None
        inp_dir = os.path.abspath(_media.input_dir())
        cand = os.path.abspath(os.path.join(inp_dir, base))
        if (cand == inp_dir or cand.startswith(inp_dir + os.sep)) and os.path.isfile(cand):
            return cand
        return None

    @instance.routes.get(SANDTIE_OPTIONS_ROUTE)
    async def _sandtie_options(request):
        try:
            conn = _llm.load_conn()
            running = await _llm.server_running_async(conn.get("backend"))
            loading = (not running) and bool(
                hasattr(_llm, "find_server_pids") and _llm.find_server_pids(conn.get("backend"))
            )
            lite = str(request.query.get("lite") or "").strip().lower() in ("1", "true", "yes")
            payload = {
                "ok": True,
                "running": running,
                "loading": loading,
                "backend": conn.get("backend") or "lmstudio",
                "backend_label": _llm.backend_spec(conn.get("backend"))["label"],
                "model": conn.get("model") or "",
                "startup_error": "" if (running or loading) else _llm.startup_error(conn.get("backend")),
            }
            if not lite:
                payload["catalog"] = _cat.ui_catalog()
            payload["audio_files"] = [f["name"] for f in _media.listing({"audio"})]
            payload["video_files"] = _list_sandtie_videos()
            return web.json_response(payload)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    @instance.routes.post(SANDTIE_PRESET_ROUTE)
    async def _sandtie_preset(request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "expected JSON"}, status=400)
        body = body if isinstance(body, dict) else {}
        pid = str(body.get("id") or "").strip()
        raw_script = str(body.get("script") or "").strip()
        text = raw_script or _cat.load_preset_script(pid)
        if not text:
            return web.json_response({"ok": False, "error": f"Preset not found: {pid}"})
        if body.get("adapt"):
            dur_label = str(body.get("duration") or "").strip()
            frames = _mvs.DURATION_FRAMES.get(dur_label)
            try:
                duration_s = (frames / 24.0) if frames else float(dur_label.split()[0])
            except Exception:
                duration_s = 10.0
            raw_vf = body.get("voice_files")
            voice_files = [str(v or "").strip() for v in (raw_vf if isinstance(raw_vf, list) else ()) if str(v or "").strip()]
            flavors = body.get("flavors") if isinstance(body.get("flavors"), dict) else {}
            adapted = _fin.adapt_preset_script(
                text, ref_plan=str(body.get("ref_plan") or ""),
                duration_s=duration_s, voice_files=voice_files,
                flavors=flavors, brief=str(body.get("brief") or ""),
            )
            adapted["id"] = pid
            return web.json_response(adapted)
        return web.json_response({"ok": True, "id": pid, "script": text})

    @instance.routes.get(SANDTIE_THUMB_ROUTE)
    async def _sandtie_thumb(request):
        raw_file = str(request.query.get("file") or "").strip()
        src_kind = str(request.query.get("source") or "").strip().lower()
        if not raw_file:
            return web.Response(status=400, text="missing file")
        try:
            width = int(request.query.get("w") or 128)
        except Exception:
            width = 128
        if src_kind == "refmod" or _media.resolve(os.path.basename(raw_file), kinds={"image"}) is None:
            rm_mod = _refs._refmod_module()
            if rm_mod is not None and rm_mod.resolve(raw_file) is not None:
                jpg = await asyncio.get_running_loop().run_in_executor(
                    None, lambda: rm_mod.thumb_bytes(raw_file, member_idx=0, width=width)
                )
                if jpg:
                    headers = {"Cache-Control": "public, max-age=31536000, immutable" if request.query.get("v") else "public, max-age=300"}
                    return web.Response(body=jpg, content_type="image/jpeg", headers=headers)
                if src_kind == "refmod":
                    return web.Response(status=404, text="no preview")
        fname = os.path.basename(raw_file)
        fpath = _media.resolve(fname, kinds={"image"})
        if not fpath or not os.path.isfile(fpath):
            return web.Response(status=404, text="not found")
        thumb_path = await asyncio.get_running_loop().run_in_executor(None, _build_ref_thumb, fpath, width)
        target = thumb_path if (thumb_path and os.path.isfile(thumb_path)) else fpath
        headers = {"Cache-Control": "public, max-age=31536000, immutable" if request.query.get("v") else "public, max-age=300"}
        return web.FileResponse(target, headers=headers)

    def _refbank_payload(**extra):
        return {
            "ok": True,
            "items": _refs.load_ref_bank(),
            "audio_files": [f["name"] for f in _media.listing({"audio"})],
            "has_refmods": bool(_refs._refmod_module() is not None),
            **extra,
        }

    async def _refbank_payload_async(**extra):
        # load_ref_bank() reads refmod.listing(), which opens every RefMod and
        # LoRA header. Run inline it froze websockets and /view until the walk
        # finished (HTC issue #1), so it goes to the executor.
        return await asyncio.get_running_loop().run_in_executor(
            None, lambda: _refbank_payload(**extra))

    @instance.routes.get(SANDTIE_REFBANK_ROUTE)
    async def _sandtie_refbank_get(_request):
        try:
            return web.json_response(await _refbank_payload_async())
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    @instance.routes.post(SANDTIE_REFBANK_ROUTE)
    async def _sandtie_refbank_post(request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "expected JSON"}, status=400)
        body = body if isinstance(body, dict) else {}
        action = str(body.get("action") or "list").strip().lower()
        try:
            if action == "list":
                return web.json_response(await _refbank_payload_async())
            if action == "sync_refmods":
                return web.json_response({
                    "ok": True,
                    "items": await asyncio.get_running_loop().run_in_executor(
                        None, _refs.sync_refmods_to_bank),
                    "audio_files": [f["name"] for f in _media.listing({"audio"})],
                    "has_refmods": bool(_refs._refmod_module() is not None),
                })
            if action == "save":
                saved = _refs.upsert_ref_bank_item(body.get("item") if isinstance(body.get("item"), dict) else body, user_edited=True)
                return web.json_response(await _refbank_payload_async(item=saved))
            if action == "delete":
                removed = _refs.delete_ref_bank_item(
                    str(body.get("id") or ""),
                    file_name=str(body.get("file") or ""),
                    source=str(body.get("source") or ""),
                )
                return web.json_response(await _refbank_payload_async(removed=removed))
            if action == "import_rail":
                items = _refs.import_rail_to_ref_bank(str(body.get("ref_plan") or ""), voice_files=body.get("voice_files") or ())
                return web.json_response({
                    "ok": True,
                    "items": items,
                    "audio_files": [f["name"] for f in _media.listing({"audio"})],
                    "has_refmods": bool(_refs._refmod_module() is not None),
                })
            if action == "scan":
                raw_file = str(body.get("file") or "").strip()
                src_kind = str(body.get("source") or "image").strip().lower()
                role = str(body.get("role") or "subject").strip().lower()
                auto_wake = bool(body.get("auto_wake", True))
                rm_mod = _refs._refmod_module()
                is_rm = (src_kind == "refmod") or (
                    _media.resolve(os.path.basename(raw_file)) is None
                    and rm_mod is not None
                    and rm_mod.resolve(raw_file) is not None
                )
                ready, wake_msg = await ensure_writer_ready(_llm, auto_wake=auto_wake)
                if not ready:
                    return web.json_response({"ok": False, "error": wake_msg})
                conn = _llm.load_conn()
                if not conn.get("model"):
                    found = await _llm.models(conn["server_url"])
                    if found:
                        conn["model"] = found[0]["id"]

                async def complete_fn(messages, schema=None, temperature=0.1, max_tokens=320):
                    return await _llm.complete(conn["server_url"], conn["model"], messages, schema=schema, temperature=temperature, max_tokens=max_tokens)

                if is_rm:
                    if rm_mod is None or rm_mod.resolve(raw_file) is None:
                        return web.json_response({"ok": False, "error": f"Could not resolve RefMod: {raw_file}"})
                    urls = await asyncio.get_running_loop().run_in_executor(
                        None, lambda: rm_mod.vision_data_urls(raw_file, max_images=4, max_side=1024)
                    )
                    if not urls:
                        return web.json_response({"ok": False, "error": f"RefMod {raw_file} has no kept look photos to Eye Scan."})
                    rm_meta = await asyncio.get_running_loop().run_in_executor(
                        None, lambda: rm_mod.read_meta(rm_mod.resolve(raw_file)) or {}
                    )
                    rm_role_raw = str(body.get("refmod_role") or rm_meta.get("role") or "").strip().lower()
                    if rm_role_raw in ("wardrobe", "style", "bodyshape", "pose_motion", "background", "helper"):
                        prompt_key = _vcv.canonical_caption_role(rm_role_raw)
                    elif role in ("place", "prop", "subject", "storyboard", "auto", "wardrobe", "style", "bodyshape", "pose_motion"):
                        prompt_key = _vcv.canonical_caption_role(role)
                    else:
                        prompt_key = _vcv.canonical_caption_role(rm_role_raw)
                    fname = _refs._clean_ref_file(raw_file, "refmod")
                    rm_path = rm_mod.resolve(raw_file)
                    rm_mtime = int(os.path.getmtime(rm_path)) if (rm_path and os.path.isfile(rm_path)) else 0
                    rm_ck = f"refscan_v6|refmod:{fname}|{rm_mtime}|{prompt_key}"
                    scanned = await _vcv.scan_reference_urls(urls, prompt_key, complete_fn, cache_key=rm_ck)
                    src_save = "refmod"
                else:
                    fname = os.path.basename(raw_file)
                    fpath = _media.resolve(fname)
                    if not fpath or not os.path.isfile(fpath):
                        return web.json_response({"ok": False, "error": f"Could not resolve image in h3_refs: {fname}"})
                    img_role = role if role in _vcv.ROLE_PROMPTS else "auto"
                    scanned = await _vcv.scan_reference_file(fpath, img_role, complete_fn)
                    prompt_key = img_role
                    src_save = "image"
                if not scanned:
                    return web.json_response({"ok": False, "error": "Eye Scan returned empty description."})
                import re
                cleaned = (
                    _refs.clean_subject_scan_desc(scanned)
                    if prompt_key in ("subject", "wardrobe", "bodyshape", "auto") and not scanned.lower().startswith(("set:", "prop:", "storyboard:"))
                    else re.sub(r"^(?:Set|Prop|Storyboard):\s*", "", scanned, flags=re.I).strip()
                )
                existing = _refs.find_ref_bank_entry(file_name=fname, source=src_save) or {}
                saved_payload = {
                    "id": body.get("id") or existing.get("id") or "",
                    "name": body.get("name") or existing.get("name") or "",
                    "tag": body.get("tag") or existing.get("tag") or "",
                    "role": role,
                    "file": fname,
                    "source": src_save,
                    "voice": body.get("voice") if "voice" in body else (existing.get("voice") or ""),
                    "desc": cleaned or scanned,
                    "locked": body.get("locked") or existing.get("locked") or "",
                    "context": body.get("context") or existing.get("context") or "",
                }
                if src_save == "refmod":
                    saved_payload["strength"] = body.get("strength") if "strength" in body else existing.get("strength", 1.0)
                    saved_payload["step_curve"] = body.get("step_curve") or existing.get("step_curve") or "full"
                saved = _refs.upsert_ref_bank_item(saved_payload, user_edited=True)
                return web.json_response(await _refbank_payload_async(item=saved))
            return web.json_response({"ok": False, "error": f"Unknown ref_bank action: {action}"}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)})

    @instance.routes.post(SANDTIE_EXTRACT_ROUTE)
    async def _sandtie_extract(request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "expected JSON"}, status=400)
        video_file = str((body or {}).get("video_file") or "").strip()
        in_sec = float((body or {}).get("in_sec") or 0.0)
        out_sec = float((body or {}).get("out_sec") or 0.0)
        auto_wake = bool((body or {}).get("auto_wake", True))
        if not video_file:
            return web.json_response({"ok": False, "error": "Pick, drop, or upload a video file first."})
        vpath = _resolve_sandtie_video(video_file)
        if not vpath or not os.path.isfile(vpath):
            return web.json_response({"ok": False, "error": f"Could not resolve video file in input/ or h3_refs/: {video_file}"})
        ready, wake_msg = await ensure_writer_ready(_llm, auto_wake=auto_wake)
        if not ready:
            return web.json_response({"ok": False, "error": wake_msg})
        conn = _llm.load_conn()
        if not conn.get("model"):
            found = await _llm.models(conn["server_url"])
            if found:
                conn["model"] = found[0]["id"]

        async def complete_fn(messages, schema=None, temperature=0.2, max_tokens=3600):
            return await _llm.complete(conn["server_url"], conn["model"], messages, schema=schema, temperature=temperature, max_tokens=max_tokens)

        try:
            res = await _vcv.extract_video_to_plan(vpath, complete_fn, in_sec=in_sec, out_sec=out_sec)
            res["woke_writer"] = str(wake_msg or "").startswith("auto-started")
            return web.json_response(res)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)})

    @instance.routes.post(SANDTIE_WRITE_ROUTE)
    async def _sandtie_write(request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "expected JSON"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "expected JSON object"}, status=400)

        stage = str(body.get("stage") or "write").strip().lower()
        brief = str(body.get("brief") or "").strip()
        plan = str(body.get("plan") or "").strip()
        dur_label = str(body.get("duration") or "").strip()
        ref_plan = str(body.get("ref_plan") or "")
        start_file = str(body.get("start_image_file") or "").strip()
        raw_vf = body.get("voice_files")
        voice_files = [str(v or "").strip() for v in (raw_vf if isinstance(raw_vf, list) else ()) if str(v or "").strip()]
        flavors = body.get("flavors") if isinstance(body.get("flavors"), dict) else {}
        extracted_video = body.get("extracted_video") if isinstance(body.get("extracted_video"), dict) else None
        prev_hop_context = str(body.get("prev_hop_context") or "").strip()
        auto_wake = bool(flavors.get("wake_writer", flavors.get("auto_wake", True)))

        frames = _mvs.DURATION_FRAMES.get(dur_label)
        try:
            duration_s = (frames / 24.0) if frames else float(dur_label.split()[0])
        except Exception:
            duration_s = 10.0

        if stage in ("skeleton", "cpu"):
            try:
                out = await _wr.run_sandtie_write(
                    stage, brief or "Perform the configured scene.", complete_fn=None,
                    ref_plan=ref_plan, duration_s=duration_s,
                    start_image="1" if start_file else None, plan=plan,
                    voice_files=voice_files, flavors=flavors, extracted_video=extracted_video,
                    prev_hop_context=prev_hop_context,
                )
                out["duration_s"] = round(duration_s, 3)
                return web.json_response(out)
            except Exception as exc:
                return web.json_response({"ok": False, "error": str(exc)})

        if not brief and not extracted_video and not (stage == "dialogue" and str(flavors.get("current_block") or plan or "").strip()):
            auto_bits = []
            for dk in ("explicit", "combat", "pose", "style", "fx", "place", "wardrobe", "character", "camera", "light", "colour", "lens", "music", "ambience", "era", "tv_show"):
                for opt in _cat.resolve_dial_opts(dk, flavors.get(dk)):
                    lbl = _wr._clean_ui_label(opt.get("label") or "")
                    if lbl:
                        auto_bits.append(lbl)
                        break
            if auto_bits:
                brief = "; ".join(auto_bits[:4])
            elif ref_plan.strip() or start_file:
                brief = "Perform a cohesive, visually dynamic scene featuring the wired reference subjects."
            else:
                return web.json_response({"ok": False, "error": "Type a scene brief (or pick SandTie dials / wire a ref / extract a video) first."})

        ready, wake_msg = await ensure_writer_ready(_llm, auto_wake=auto_wake)
        if not ready:
            return web.json_response({"ok": False, "error": wake_msg})

        conn = _llm.load_conn()
        if not conn.get("model"):
            found = await _llm.models(conn["server_url"])
            if found:
                conn["model"] = found[0]["id"]
            else:
                return web.json_response({"ok": False, "error": "no model selected -- click ⚙ beside Writer status (or Assistant > Setup) and pick one."})

        def encode():
            try:
                lab = _refs.sandtie_labels(ref_plan, voice_files=voice_files)
            except Exception:
                lab = {"pictures": [], "audios": []}
            ims = []
            for p in lab.get("pictures") or []:
                if not p.get("file"):
                    continue
                url = None
                if p.get("source") == "refmod":
                    try:
                        from .. import refmod as _refmod
                        mems = p.get("members") if isinstance(p.get("members"), list) else None
                        url = _refmod.vision_data_url(p["file"], member_idx=(mems[0] if mems else 0))
                    except Exception:
                        url = None
                else:
                    url = _media.vision_data_url(p["file"])
                if url:
                    ims.append({"tag": p["tag"], "data_url": url})
            start_url = _media.vision_data_url(start_file) if start_file else None
            start_path = _media.resolve(start_file) if start_file else ""
            return ims, start_url, start_path

        try:
            images, start_url, start_path = await asyncio.get_running_loop().run_in_executor(None, encode)
        except Exception:
            images, start_url, start_path = [], None, ""

        notes = []
        if str(wake_msg or "").startswith("auto-started"):
            notes.append(f"{_llm.active_label()} was stopped after your last render — auto-started it in VRAM.")
        write_temp = max(0.9, float(conn.get("temperature") or 0.95)) if conn.get("backend") == "ninfer" else float(conn.get("temperature") or 0.8)

        async def complete_fn(messages, schema=None, temperature=None, max_tokens=None):
            t_use = write_temp if temperature is None else float(temperature)
            kw = {"schema": schema, "temperature": t_use}
            if max_tokens is not None:
                kw["max_tokens"] = int(max_tokens)
            try:
                return await _llm.complete(conn["server_url"], conn["model"], messages, **kw)
            except _llm.LLMError as exc:
                if _llm.has_images(messages) and "HTTP 4" in str(exc):
                    notes.append("model processed labels as text-only")
                    return await _llm.complete(conn["server_url"], conn["model"], _llm.text_only(messages), **kw)
                raise

        try:
            out = await _wr.run_sandtie_write(
                stage, brief, complete_fn=complete_fn, ref_plan=ref_plan,
                duration_s=duration_s, images=images, start_image=start_url,
                start_image_path=start_path or "", plan=plan, voice_files=voice_files,
                flavors=flavors, extracted_video=extracted_video,
                prev_hop_context=prev_hop_context, resolve_file_fn=_media.resolve,
                structured_schema=bool(_llm.structured_supported()),
            )
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)})

        if notes:
            out["warnings"] = list(out.get("warnings") or []) + notes
        out["duration_s"] = round(duration_s, 3)
        out["running"] = await _llm.server_running_async(conn.get("backend"))
        if not conn.get("keep_warm") and _llm.backend_spec(conn.get("backend")).get("evictable", True):
            try:
                await _llm.unload(conn["server_url"], conn["model"])
            except Exception:
                pass
        return web.json_response(out)

    @instance.routes.post(SANDTIE_DIRECTOR_VISION_ROUTE)
    async def _sandtie_director_vision(request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "expected JSON"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "expected JSON object"}, status=400)

        from .. import llm as _llm
        from . import beat_grid as _bg
        from . import catalogs as _cat
        from . import refs as _refs
        from . import writer as _wr

        brief = str(body.get("brief") or "").strip()
        flavors = body.get("flavors") if isinstance(body.get("flavors"), dict) else {}
        locked_dials = body.get("locked_dials") if isinstance(body.get("locked_dials"), dict) else (flavors.get("locked_dials") if isinstance(flavors.get("locked_dials"), dict) else {})
        aspect_str = str(body.get("aspect") or "").strip()
        ref_plan = str(body.get("ref_plan") or "")
        raw_vf = body.get("voice_files")
        voice_files = [str(v or "").strip() for v in (raw_vf if isinstance(raw_vf, list) else ()) if str(v or "").strip()]
        use_llm = bool(body.get("use_llm", True))

        asp_bucket = _bg.aspect_bucket(aspect_str)
        try:
            lab = _refs.sandtie_labels(ref_plan, voice_files=voice_files)
        except Exception:
            lab = {"subjects": {}, "pictures": []}
        n_subj = max(1, len(lab.get("subjects") or {}))

        cands = _cat.director_vision_candidates(
            brief=brief,
            flavors=flavors,
            locked_dials=locked_dials,
            aspect_bucket=asp_bucket,
            n_subj=n_subj,
            per_dial_cap=14,
        )

        treatments = []
        mode_used = "heuristic"
        conn = _llm.load_conn()
        llm_ready = use_llm and await _llm.server_running_async(conn.get("backend"))
        if llm_ready and not conn.get("model"):
            try:
                found = await _llm.models(conn["server_url"])
                if found:
                    conn["model"] = found[0]["id"]
            except Exception:
                pass

        if llm_ready and conn.get("model"):
            menu_lines = []
            for dk, opts in cands.items():
                if not opts:
                    continue
                pairs = ", ".join(f"{o['id']} ({_wr._clean_ui_label(o.get('label') or o['id'])})" for o in opts[:12])
                menu_lines.append(f"- {dk}: {pairs}")

            locked_summary = []
            for dk in _cat.DIRECTOR_VISION_DIALS:
                if flavors.get(dk):
                    lbls = [_wr._clean_ui_label(o.get("label") or o["id"]) for o in _cat.resolve_dial_opts(dk, flavors.get(dk))]
                    if lbls:
                        locked_summary.append(f"{dk}={', '.join(lbls)}")
            for dk in ("explicit", "combat", "pose", "wardrobe"):
                if flavors.get(dk):
                    lbls = [_wr._clean_ui_label(o.get("label") or o["id"]) for o in _cat.resolve_dial_opts(dk, flavors.get(dk))]
                    if lbls:
                        locked_summary.append(f"{dk}={', '.join(lbls)}")

            schema = {
                "type": "object",
                "properties": {
                    "treatments": {
                        "type": "array",
                        "minItems": 2,
                        "maxItems": 3,
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string"},
                                "rationale": {"type": "string"},
                                "dials": {
                                    "type": "object",
                                    # each dial = an enum of the exact menu IDs (same opts[:12] the menu shows), so a
                                    # treatment can never carry an ID the filter below would silently drop
                                    "properties": {dk: {"type": "string", "enum": [o["id"] for o in opts[:12]]}
                                                   for dk, opts in cands.items() if opts},
                                    "additionalProperties": False,
                                },
                            },
                            "required": ["title", "rationale", "dials"],
                        },
                    }
                },
                "required": ["treatments"],
            }
            prompt_msg = (
                f"Scene Brief: {brief or '(none — infer from locked dials & cast)'}\n"
                f"Aspect: {aspect_str or asp_bucket} | Cast Count: {n_subj}\n"
                f"Active / Locked Dials: {'; '.join(locked_summary) or 'none'}\n\n"
                "Choose 3 distinct, cohesive Director Treatments (e.g. Grounded Cinema, Stylized/High-Energy, Moody/Atmospheric) "
                "using ONLY exact option IDs from the Candidate Menu below. Leave a dial key out if it is not in the menu.\n\n"
                "CANDIDATE MENU:\n" + "\n".join(menu_lines)
            )
            try:
                raw_reply = await _llm.complete(
                    conn["server_url"],
                    conn["model"],
                    [
                        {"role": "system", "content": "You are an elite Film Director & Cinematographer curating cohesive visual/audio dial packages. Reply with ONLY valid JSON."},
                        {"role": "user", "content": prompt_msg},
                    ],
                    temperature=0.45,
                    max_tokens=1200,
                    schema=schema,
                )
                parsed = _wr._parse_json_obj(raw_reply)
                raw_treats = (parsed or {}).get("treatments") if isinstance(parsed, dict) else None
                if isinstance(raw_treats, list):
                    for tr in raw_treats[:3]:
                        if not isinstance(tr, dict):
                            continue
                        raw_dials = tr.get("dials") if isinstance(tr.get("dials"), dict) else {}
                        clean_dials = {}
                        for dk, oid in raw_dials.items():
                            if dk not in cands:
                                continue
                            s_oid = str(oid or "").strip()
                            if _cat.dial_option(dk, s_oid) is not None:
                                clean_dials[dk] = s_oid
                        if clean_dials:
                            treatments.append({
                                "title": str(tr.get("title") or "Director Treatment").strip(),
                                "rationale": str(tr.get("rationale") or "").strip(),
                                "source": "llm",
                                "dials": clean_dials,
                            })
                    if treatments:
                        mode_used = "llm"
            except Exception:
                treatments = []

        if not treatments:
            treatments = _cat.recommend_director_treatments(
                brief=brief,
                flavors=flavors,
                locked_dials=locked_dials,
                aspect_bucket=asp_bucket,
                n_subj=n_subj,
            )
            mode_used = "heuristic"

        return web.json_response({"ok": True, "mode": mode_used, "treatments": treatments})

    @instance.routes.post(SANDTIE_TWEAK_ROUTE)
    async def _sandtie_tweak_shot(request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "expected JSON"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "expected JSON object"}, status=400)

        from .. import llm as _llm
        from .. import mv_studio as _mvs
        from . import writer as _wr

        current_block = str(body.get("current_block") or "").strip()
        target_label = str(body.get("target_label") or "").strip()
        instruction = str(body.get("instruction") or "").strip()
        ref_plan = str(body.get("ref_plan") or "")
        dur_label = str(body.get("duration") or "").strip()
        raw_vf = body.get("voice_files")
        voice_files = [str(v or "").strip() for v in (raw_vf if isinstance(raw_vf, list) else ()) if str(v or "").strip()]
        flavors = body.get("flavors") if isinstance(body.get("flavors"), dict) else {}
        auto_wake = bool(flavors.get("wake_writer", flavors.get("auto_wake", True)))

        frames = _mvs.DURATION_FRAMES.get(dur_label)
        try:
            duration_s = (frames / 24.0) if frames else float(dur_label.split()[0])
        except Exception:
            duration_s = 10.0

        ready, wake_msg = await ensure_writer_ready(_llm, auto_wake=auto_wake)
        if not ready:
            return web.json_response({"ok": False, "error": wake_msg})

        conn = _llm.load_conn()
        if not conn.get("model"):
            found = await _llm.models(conn["server_url"])
            if found:
                conn["model"] = found[0]["id"]
            else:
                return web.json_response({"ok": False, "error": "no model selected — pick one in Writer settings."})

        async def complete_fn(messages, schema=None, temperature=None, max_tokens=None):
            return await _llm.complete(
                conn["server_url"],
                conn["model"],
                messages,
                temperature=temperature if temperature is not None else 0.35,
                max_tokens=max_tokens or 2600,
                schema=schema,
            )

        try:
            res = await _wr.tweak_shot_in_block(
                current_block=current_block,
                target_label=target_label,
                instruction=instruction,
                complete_fn=complete_fn,
                ref_plan=ref_plan,
                voice_files=voice_files,
                duration_s=duration_s,
                flavors=flavors,
            )
            return web.json_response(res)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)})

    @instance.routes.post(SANDTIE_TIGHTEN_ROUTE)
    async def _sandtie_tighten(request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "expected JSON"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "expected JSON object"}, status=400)

        from .. import llm as _llm
        from .. import mv_studio as _mvs
        from . import writer as _wr

        current_block = str(body.get("current_block") or "").strip()
        target_chars = int(body.get("target_chars") or 6300)
        ref_plan = str(body.get("ref_plan") or "")
        dur_label = str(body.get("duration") or "").strip()
        raw_vf = body.get("voice_files")
        voice_files = [str(v or "").strip() for v in (raw_vf if isinstance(raw_vf, list) else ()) if str(v or "").strip()]
        flavors = body.get("flavors") if isinstance(body.get("flavors"), dict) else {}
        auto_wake = bool(flavors.get("wake_writer", flavors.get("auto_wake", True)))

        frames = _mvs.DURATION_FRAMES.get(dur_label)
        try:
            duration_s = (frames / 24.0) if frames else float(dur_label.split()[0])
        except Exception:
            duration_s = 10.0

        ready, wake_msg = await ensure_writer_ready(_llm, auto_wake=auto_wake)
        if not ready:
            return web.json_response({"ok": False, "error": wake_msg})

        conn = _llm.load_conn()
        if not conn.get("model"):
            found = await _llm.models(conn["server_url"])
            if found:
                conn["model"] = found[0]["id"]
            else:
                return web.json_response({"ok": False, "error": "no model selected — pick one in Writer settings."})

        async def complete_fn(messages, schema=None, temperature=None, max_tokens=None):
            return await _llm.complete(
                conn["server_url"],
                conn["model"],
                messages,
                temperature=temperature if temperature is not None else 0.25,
                max_tokens=max_tokens or 2800,
                schema=schema,
            )

        try:
            res = await _wr.tighten_block(
                current_block=current_block,
                target_chars=target_chars,
                complete_fn=complete_fn,
                ref_plan=ref_plan,
                voice_files=voice_files,
                duration_s=duration_s,
                flavors=flavors,
            )
            return web.json_response(res)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)})

    @instance.routes.post(SANDTIE_STORYBOARD_PLAN_ROUTE)
    async def _sandtie_storyboard_plan(request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "expected JSON"}, status=400)
        body = body if isinstance(body, dict) else {}
        image1 = str(body.get("image1") or "").strip()
        image2 = str(body.get("image2") or "").strip()
        brief = str(body.get("brief") or "").strip()
        count = int(body.get("count") or 6)
        duration_s = float(body.get("duration_s") or 20.0)
        pacing = str(body.get("pacing") or "one_take").strip()
        chain_room = bool(body.get("chain_room", False))
        director_arc = str(body.get("director_arc") or "auto").strip()
        flavors = body.get("flavors") if isinstance(body.get("flavors"), dict) else {}
        pov_mode = str(flavors.get("pov") or body.get("pov") or "").strip().lower()
        auto_wake = bool(body.get("auto_wake", True))

        hint_lines = []
        for dk, title in (("style", "Visual Style"), ("light", "Lighting"), ("place", "Place / Set"), ("wardrobe", "Wardrobe"), ("pose", "Dance / Action"), ("explicit", "Explicit Staging")):
            val = str(flavors.get(dk) or "").strip()
            if not val:
                continue
            opts = _cat.resolve_dial_opts(dk, val)
            if opts:
                rule_txt = "; ".join(str(o.get("rule") or o.get("label") or "").strip() for o in opts if o)
                if rule_txt:
                    hint_lines.append(f"- {title}: {rule_txt[:260]}")
        dial_hints = "\n".join(hint_lines)

        if not image1:
            return web.json_response({"ok": False, "error": "Pick or drop a character reference into <IMAGE1> first."})
        p1 = _media.resolve(os.path.basename(image1)) or _media.resolve(image1)
        if not p1 or not os.path.isfile(p1):
            return web.json_response({"ok": False, "error": f"Could not resolve <IMAGE1>: {image1}"})
        p2 = (_media.resolve(os.path.basename(image2)) or _media.resolve(image2)) if image2 else ""

        ready, wake_msg = await ensure_writer_ready(_llm, auto_wake=auto_wake)
        if not ready:
            return web.json_response({"ok": False, "error": wake_msg})
        conn = _llm.load_conn()
        if not conn.get("model"):
            found = await _llm.models(conn["server_url"])
            if found:
                conn["model"] = found[0]["id"]
            else:
                return web.json_response({"ok": False, "error": "no model selected — pick one in Writer settings."})

        async def complete_fn(messages, schema=None, temperature=None, max_tokens=None):
            return await _llm.complete(
                conn["server_url"],
                conn["model"],
                messages,
                temperature=temperature if temperature is not None else 0.4,
                max_tokens=max_tokens or 2800,
                schema=schema,
            )

        try:
            res = await _vcv.plan_storyboard_panels(
                p1,
                brief,
                complete_fn,
                image2_path=p2 or "",
                count=count,
                duration_s=duration_s,
                pacing=pacing,
                chain_room=chain_room,
                director_arc=director_arc,
                dial_hints=dial_hints,
                pov=pov_mode,
                auto_moves=not str(flavors.get("pose") or "").strip(),
            )
            res["woke_writer"] = str(wake_msg or "").startswith("auto-started")
            return web.json_response(res)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)})

    @instance.routes.post(SANDTIE_STORYBOARD_STITCH_ROUTE)
    async def _sandtie_storyboard_stitch(request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "expected JSON"}, status=400)
        body = body if isinstance(body, dict) else {}
        files = [str(x or "").strip() for x in (body.get("files") or []) if str(x or "").strip()]
        ts_labels = [str(x or "").strip() for x in (body.get("ts_labels") or [])]
        captions = [str(x or "").strip() for x in (body.get("captions") or [])]
        cols = int(body.get("cols") or (2 if len(files) <= 4 else 3))
        rows = int(body.get("rows") or max(1, (len(files) + cols - 1) // cols))
        burn_stamps = bool(body.get("burn_stamps", True))
        raw_name = str(body.get("name") or "storyboard").strip()
        brief = str(body.get("brief") or "").strip()

        resolved = []
        for fn in files:
            fp = _media.resolve(os.path.basename(fn)) or _media.resolve(fn)
            if fp and os.path.isfile(fp):
                resolved.append(fp)
        if not resolved:
            return web.json_response({"ok": False, "error": "Paint at least one panel before stitching."})

        import re
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", raw_name).strip("_")[:36] or "storyboard"
        layout = f"{rows}x{cols}"
        out_fname = f"storyboard_{slug}_{layout}.png"
        refs_d = _media.refs_dir()
        if not refs_d:
            return web.json_response({"ok": False, "error": "h3_refs directory unavailable."})
        os.makedirs(refs_d, exist_ok=True)
        out_path = os.path.join(refs_d, out_fname)

        try:
            st = await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: _vcv.stitch_storyboard_sheet(
                    resolved,
                    out_path,
                    cols=cols,
                    rows=rows,
                    ts_labels=ts_labels,
                    captions=captions,
                    burn_stamps=burn_stamps,
                ),
            )
            clean_brief = re.sub(r"<image\s*\d+>", "", brief, flags=re.I)
            clean_brief = re.sub(r"\s{2,}", " ", clean_brief).strip()
            desc_str = f"Storyboard: {layout} {len(resolved)}-panel sequence. {clean_brief[:160]}".strip()
            saved = _refs.upsert_ref_bank_item({
                "name": f"Storyboard {slug}",
                "tag": f"sb_{slug}",
                "role": "storyboard",
                "file": out_fname,
                "source": "image",
                "desc": desc_str,
            }, user_edited=True)
            return web.json_response({
                "ok": True,
                "filename": out_fname,
                "width": st["width"],
                "height": st["height"],
                "cols": st["cols"],
                "rows": st["rows"],
                "panel_count": st["panel_count"],
                "bank_item": saved,
            })
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)})

    @instance.routes.post(SANDTIE_EDITORIAL_COOK_ROUTE)
    async def _sandtie_editorial_cook(request):
        import json as _json
        import re

        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "expected JSON"}, status=400)
        body = body if isinstance(body, dict) else {}

        shot_count = max(3, min(12, int(body.get("shot_count") or 8)))
        layouts = body.get("layouts") if isinstance(body.get("layouts"), list) else []
        brief = str(body.get("brief") or "").strip()
        tone = str(body.get("tone") or "edgy").strip()
        language = str(body.get("language") or "en").strip().lower()
        cast_mode = str(body.get("cast_mode") or "solo").strip()
        vocal_mode = str(body.get("vocal_mode") or "rap_lipsync").strip()
        brand = str(body.get("brand") or "").strip()
        cta = str(body.get("cta") or "").strip()
        palette_name = str(body.get("palette_name") or "Swiss Crimson").strip()
        hop_index = max(1, int(body.get("hop_index") or 1))
        hop_count = max(1, int(body.get("hop_count") or 1))
        auto_wake = bool(body.get("auto_wake", True))

        ready, wake_msg = await ensure_writer_ready(_llm, auto_wake=auto_wake)
        if not ready:
            return web.json_response({"ok": False, "error": wake_msg})
        conn = _llm.load_conn()
        if not conn.get("model"):
            found = await _llm.models(conn["server_url"])
            if found:
                conn["model"] = found[0]["id"]
            else:
                return web.json_response({"ok": False, "error": "no model selected — pick one in Studio/Writer settings."})

        slot_spec = []
        for idx in range(shot_count):
            lay = str(layouts[idx] if idx < len(layouts) else "void_backtype").strip()
            if lay == "intertitle_black":
                slot_spec.append(f"Shot {idx+1} ({lay}): 1-2 word punchy intertitle in title; bar MUST be empty string \"\".")
            elif lay == "eyebar_finale":
                slot_spec.append(f"Shot {idx+1} ({lay}): title MUST use \"BACK WORDS -> FRONT SLAM\" format (2 parts separated by ->); bar is the decisive closing punchline.")
            elif lay in ("fg_closeup", "dual_split"):
                slot_spec.append(f"Shot {idx+1} ({lay}): title is 2 stacked words separated by \" / \" (e.g. \"COLD / BLOOD\"); bar is a crisp 4-6 word line using those exact words.")
            else:
                slot_spec.append(f"Shot {idx+1} ({lay}): title is 1-3 bold uppercase words; bar is a crisp 4-7 word line weaving those exact words into the rhythmic arc.")

        arc_note = ""
        if hop_count > 1:
            act_map = {1: "Act 1 (Hook & Attitude)", 2: "Act 2 (Escalation & Visual Flex)", 3: "Act 3 (Climax & Brand Drop Finale)"}
            arc_note = f"This is Campaign Hop {hop_index} of {hop_count}: {act_map.get(hop_index, 'Escalation')}."

        silent_rule = (
            "Vocal mode is silent_type: set bar=\"\" and delivery=\"\" on EVERY shot, and make title ultra-punchy graphic headlines."
            if vocal_mode == "silent_type"
            else "Make consecutive spoken bars flow with tight rhythm, internal rhyme or punchy parallel cadence, 100% thematic and coherent from Shot 1 to the finale. Match every shot's title word(s) 1:1 with its bar."
        )

        lang_map = {
            "en": "Write spoken bars in punchy natural English.",
            "ko": "Write spoken bars in natural rhythmic Korean (한국어) — keep giant screen `title` in crisp short uppercase English/Latin words so typography renders cleanly without garble.",
            "ja": "Write spoken bars in natural rhythmic Japanese (日本語) — keep giant screen `title` in crisp short uppercase English/Latin words so typography renders cleanly without garble.",
            "zh": "Write spoken bars in natural rhythmic Mandarin Chinese (中文) — keep giant screen `title` in crisp short uppercase English/Latin words so typography renders cleanly without garble.",
            "es": "Write spoken bars in punchy rhythmic Spanish (Español); keep screen `title` in short uppercase Spanish or English.",
            "fr": "Write spoken bars in chic rhythmic French (Français); keep screen `title` in short uppercase French or English.",
            "en_ko": "Write spoken bars in K-pop bilingual English + Korean (한국어) code-switching; keep screen `title` in crisp short uppercase English.",
            "en_ja": "Write spoken bars in stylish bilingual English + Japanese (日本語) code-switching; keep screen `title` in crisp short uppercase English.",
        }
        lang_rule = lang_map.get(language, lang_map["en"])

        tone_map = {
            "perfume_ad": "Luxury perfume / fragrance commercial: sensual, nocturnal, tactile notes (glass, mist, skin, trail), hypnotic high-fashion cadence.",
            "jewelry_bling": "High-jewelry / diamond bling campaign: prism light, molten gold, timeless radiance, poised luxury cadence.",
            "sneaker_drop": "Sneaker / streetwear hype launch: kinetic, aggressive drop energy, spec callouts, sole/stitch/limited-run swagger.",
            "surveillance_street": "Underground surveillance / thermal streetwear teaser: edgy, coded, radar/heat/cam imagery, gritty rhythm.",
            "tech_keynote": "Flagship tech gadget / Apple-style keynote reveal: razor-sharp precision, machined metal, zero-lag speed, bold minimalist spec claims.",
            "beverage_pour": "Craft beverage / cafe commercial: crisp ice clink, dark roast / citrus fizz, refreshing kinetic punch.",
            "beauty_skin": "Luxury beauty / skincare campaign: luminous glass-skin radiance, clean clinical confidence, effortless glow.",
            "watch_jewelry": "Haute horlogerie / fine jewelry macro spot: obsidian precision, timeless weight, hand-finished heritage.",
            "fashion_morph": "Zero-cut high-fashion lookbook morph: instant wardrobe transformation, crisp confidence, runway attitude.",
            "surreal_concept": "Avant-garde surreal MV / brand film: reverse time, ultraviolet glow, dreamlike poetic punchlines.",
        }
        tone_hint = tone_map.get(tone, "")

        karaoke_rule = (
            "Vocal mode is syllable_karaoke: write concise 4-6 syllable rhythmic lines with crisp even cadence so every syllable can pop progressively on screen."
            if vocal_mode == "syllable_karaoke"
            else ""
        )

        sys_prompt = (
            "You are an elite creative director writing kinetic typography + 1:1 rhythmic vocal copy for a high-fashion Swiss editorial commercial.\n"
            "Output ONLY valid JSON matching {\"shots\": [{\"title\": \"...\", \"bar\": \"...\", \"delivery\": \"...\"}]}.\n"
            "Rules:\n"
            f"- Return EXACTLY {shot_count} shot objects.\n"
            "- Every title is concise uppercase graphic display type (1-3 words max).\n"
            "- Keep copy 100% unisex (avoid gendered pronouns unless explicitly requested in the brief).\n"
            "- Never mention 'synth' or hardware rigs.\n"
            "- Avoid English homographs in spoken bars (never use 'live', 'read', 'lead', 'wind', or 'tear' — use unambiguous words like 'on air', 'glow', 'rush', 'drop').\n"
            f"- Language: {lang_rule}\n"
            f"- {silent_rule}\n"
            f"{('- ' + karaoke_rule + chr(10)) if karaoke_rule else ''}"
            "- delivery is a 2-3 word English vocal performance tag (e.g. 'cold rhythmic rap', 'crisp velvet voice', 'staccato fierce rap', 'dry commercial voiceover')."
        )

        user_prompt = (
            f"Visual Palette: {palette_name}\n"
            f"Cast Mode: {cast_mode}\n"
            f"Vocal Mode: {vocal_mode}\n"
            f"Language: {language}\n"
            f"Copy Tone: {tone}{(' — ' + tone_hint) if tone_hint else ''}\n"
            f"Brand / Drop Tag: {brand or '(none)'} | CTA: {cta or '(none)'}\n"
            f"User Hook / Theme Brief: {brief or '(none — invent a razor-sharp, memorable, cohesive thematic concept matching the tone)'}\n"
            f"{arc_note}\n"
            "Shot slots:\n" + "\n".join(slot_spec) + "\n"
            "Return ONLY the JSON object."
        )

        schema = {
            "type": "object",
            "properties": {
                "shots": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "bar": {"type": "string"},
                            "delivery": {"type": "string"},
                        },
                        "required": ["title", "bar", "delivery"],
                    },
                }
            },
            "required": ["shots"],
        }

        try:
            raw = await _llm.complete(
                conn["server_url"],
                conn["model"],
                [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.85,
                max_tokens=1100,
                schema=schema,
            )
            txt = str(raw or "").strip()
            txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.I | re.S).strip()
            m_obj = re.search(r"\{[\s\S]*\}", txt)
            parsed = _json.loads(m_obj.group(0) if m_obj else txt)
            raw_shots = parsed.get("shots") if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
            if not isinstance(raw_shots, list) or not raw_shots:
                return web.json_response({"ok": False, "error": "LLM returned empty shots list."})

            cleaned = []
            for idx in range(shot_count):
                src = raw_shots[idx] if idx < len(raw_shots) and isinstance(raw_shots[idx], dict) else {}
                lay = str(layouts[idx] if idx < len(layouts) else "void_backtype").strip()
                title = re.sub(r"\s+", " ", str(src.get("title") or f"CUT {idx+1}")).strip().upper()[:42]
                is_silent = (vocal_mode == "silent_type" or lay == "intertitle_black")
                bar = "" if is_silent else re.sub(r"\s+", " ", str(src.get("bar") or "")).strip()[:110]
                delivery = "" if is_silent else re.sub(r"\s+", " ", str(src.get("delivery") or ("crisp commercial voiceover" if cast_mode == "product_only" else "sharp rhythmic rap"))).strip()[:40]
                cleaned.append({"title": title, "bar": bar, "delivery": delivery})

            notes = []
            if str(wake_msg or "").startswith("auto-started"):
                notes.append(f"{_llm.active_label()} auto-started in VRAM.")
            print(f"[{TAG}] editorial_cook ok: {shot_count} shots ({tone}/{cast_mode}/{language}) via {conn.get('model')}")
            return web.json_response({
                "ok": True,
                "shots": cleaned,
                "model": conn.get("model") or "",
                "notes": notes,
            })
        except Exception as exc:
            return web.json_response({"ok": False, "error": f"Editorial cook failed: {exc}"})

    print(f"[{TAG}] Editorial Ad Studio route ready: {SANDTIE_EDITORIAL_COOK_ROUTE}")
