"""Required files: which are on disk, and fetching the missing ones into ComfyUI's model folders.

One manifest (downloads_manifest.json, built by tools/gen_downloads_manifest.py) drives the R2
Downloads tab, the RUN-tab drawer and the `htc_fetch.py` command line. Nothing here downloads on
its own: a fetch only starts from a click or a CLI call.

A download lands in <folder>/.htc_partial/<id>/ first (huggingface_hub resumes it there after a
restart), is checked against the manifest's sha256, and only then is moved into the folder, so
ComfyUI never lists a half-written file.

Importable both as part of the node pack and as a plain module from htc_fetch.py: no relative
imports, and folder_paths is only imported when a function needs it.
"""
import fnmatch
import glob
import hashlib
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

TAG = "HandTieClips"
HERE = os.path.dirname(os.path.abspath(__file__))
MANIFEST = os.path.join(HERE, "downloads_manifest.json")
PARTIAL = ".htc_partial"
CHUNK = 16 * 1024 * 1024

_lock = threading.Lock()
_jobs = {}        # id -> {"state", "done", "total", "error", "t0"}
_queue = []       # ids waiting, in order
_worker = None
_manifest_cache = {"mtime": None, "data": None}


# ----------------------------------------------------------------------------- manifest

def load_manifest(path=MANIFEST):
    mt = os.path.getmtime(path)
    if path == MANIFEST and _manifest_cache["mtime"] == mt:
        return _manifest_cache["data"]
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if path == MANIFEST:
        _manifest_cache.update(mtime=mt, data=data)
    return data


def entry_by_id(manifest=None):
    m = manifest or load_manifest()
    return {e["id"]: e for e in m["entries"]}


# ----------------------------------------------------------------------------- on-disk state

def _folder_paths():
    import folder_paths  # noqa: PLC0415  (ComfyUI's, imported late so the module loads anywhere)
    return folder_paths


def _listing(folder):
    """lower-case basename -> name as ComfyUI lists it (sub-folders included)."""
    try:
        names = _folder_paths().get_filename_list(folder)
    except Exception:
        return {}
    out = {}
    for n in names:
        out.setdefault(os.path.basename(n).lower(), n)
    return out


def _hf_cached(repo):
    """The rule hear.py loads by: a config and one set of weights. A download that stopped after
    the small files is not installed, and one with every copy of the weights is."""
    try:
        from huggingface_hub import try_to_load_from_cache  # noqa: PLC0415
        p = try_to_load_from_cache(repo, "config.json")
        return isinstance(p, str) and os.path.isfile(p) and any(
            os.path.isfile(os.path.join(os.path.dirname(p), w))
            for w in ("model.safetensors", "pytorch_model.bin"))
    except Exception:
        return False


def _hf_cache_bytes(repo):
    """What the cache holds of a repo so far, unfinished files included."""
    try:
        from huggingface_hub import constants  # noqa: PLC0415
        root = os.path.join(constants.HF_HUB_CACHE, "models--" + repo.replace("/", "--"))
    except Exception:
        return 0
    total = 0
    for d, _dirs, files in os.walk(root):
        for f in files:
            p = os.path.join(d, f)
            try:
                total += 0 if os.path.islink(p) else os.path.getsize(p)
            except OSError:
                pass
    return total


def _torch_hub_file(name):
    try:
        import torch.hub  # noqa: PLC0415
        root = torch.hub.get_dir()
    except Exception:
        return None
    for p in (os.path.join(root, "torchaudio", "models", name),
              os.path.join(root, "hub", "torchaudio", "models", name),
              os.path.join(root, "checkpoints", name)):
        if os.path.isfile(p):
            return p
    return None


def find(entry, listings=None):
    """-> (state, found_name). state: installed | alt | missing."""
    kind = entry.get("kind", "hf")
    if kind == "hf_cache":
        if _hf_cached(entry["repo"]):
            return "installed", entry["repo"]
        for alt in entry.get("satisfied_by") or []:
            if _hf_cached(alt):
                return "alt", alt
        return "missing", None
    if kind == "torch_hub":
        p = _torch_hub_file(entry["file"])
        return ("installed", os.path.basename(p)) if p else ("missing", None)
    listings = listings if listings is not None else {}
    if entry["folder"] not in listings:
        listings[entry["folder"]] = _listing(entry["folder"])
    names = listings[entry["folder"]]
    hit = names.get(entry["file"].lower())
    if hit:
        return "installed", hit
    for pat in entry.get("satisfied_by") or []:
        for low, name in sorted(names.items()):
            if fnmatch.fnmatch(low, pat.lower()):
                return "alt", name
    return "missing", None


def target_dir(entry):
    """Where a fetch of this entry lands: the folder's first configured path."""
    paths = _folder_paths().get_folder_paths(entry["folder"])
    if not paths:
        raise RuntimeError(f"ComfyUI has no '{entry['folder']}' model folder")
    return paths[0]


def _free_bytes(path):
    p = path
    while p and not os.path.exists(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    try:
        return shutil.disk_usage(p).free
    except Exception:
        return None


def status(manifest=None):
    """Everything the UI and CLI show: groups, each entry with its state, and the target folders."""
    m = manifest or load_manifest()
    listings = {}
    folders = {}
    entries = []
    for e in m["entries"]:
        state, found = find(e, listings)
        with _lock:
            job = dict(_jobs[e["id"]]) if e["id"] in _jobs else None
        if job and job["state"] in ("queued", "downloading", "verifying", "error"):
            if job["state"] == "downloading":
                job["done"] = _partial_bytes(e) or job.get("done", 0)
        else:
            job = None
        x = dict(e, state=state, found=found, job=job)
        if e.get("kind", "hf") in ("hf", "civitai") and e["folder"] not in folders:
            try:
                d = target_dir(e)
                folders[e["folder"]] = {"path": d, "free": _free_bytes(d)}
            except Exception as exc:
                folders[e["folder"]] = {"path": None, "free": None, "error": str(exc)}
        entries.append(x)
    return {"version": m.get("version", 1), "groups": m["groups"], "entries": entries, "folders": folders,
            "civitai_key": bool(civitai_key())}


# ----------------------------------------------------------------------------- civitai key

def civitai_key_path():
    return os.path.join(_folder_paths().get_user_directory(), "default", "htc_civitai_key.txt")


def civitai_key():
    try:
        with open(civitai_key_path(), encoding="utf-8") as f:
            return f.read().strip() or None
    except (OSError, Exception):
        return None


def set_civitai_key(key):
    key = (key or "").strip()
    if key and not re.fullmatch(r"[A-Za-z0-9_\-]{16,128}", key):
        raise ValueError("that does not look like a Civitai API key")
    p = civitai_key_path()
    if not key:
        if os.path.isfile(p):
            os.remove(p)
        return False
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(key)
    return True


def _civitai_download(entry, part_dir, key):
    """Resumable HTTP download of a Civitai file -> path of the finished part file."""
    os.makedirs(part_dir, exist_ok=True)
    part = os.path.join(part_dir, entry["file"] + ".part")
    have = os.path.getsize(part) if os.path.isfile(part) else 0
    url = entry["path"] + ("&" if "?" in entry["path"] else "?") + urllib.parse.urlencode({"token": key})
    headers = {"User-Agent": "htc-fetch"}
    if have:
        headers["Range"] = f"bytes={have}-"
    try:
        resp = urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise PermissionError("civitai-login") from None
        if exc.code == 416 and have:
            return part
        raise RuntimeError(f"Civitai answered HTTP {exc.code}") from None
    if have and resp.status != 206:
        have = 0          # server ignored the range: start over
    with resp, open(part, "ab" if have else "wb") as f:
        while True:
            b = resp.read(CHUNK // 4)
            if not b:
                break
            f.write(b)
    return part


# ----------------------------------------------------------------------------- fetching

def _partial_dir(entry):
    return os.path.join(target_dir(entry), PARTIAL, entry["id"])


def _partial_bytes(entry):
    if entry.get("kind") == "hf_cache":
        return _hf_cache_bytes(entry["repo"])
    try:
        root = _partial_dir(entry)
    except Exception:
        return 0
    total = 0
    for p in glob.glob(os.path.join(root, "*.part")):
        try:
            total += os.path.getsize(p)
        except OSError:
            pass
    for p in glob.glob(os.path.join(root, ".cache", "huggingface", "download", "**", "*.incomplete"), recursive=True):
        try:
            total += os.path.getsize(p)
        except OSError:
            pass
    return total


def sha256_file(path, on_progress=None):
    h = hashlib.sha256()
    done = 0
    with open(path, "rb") as f:
        while True:
            b = f.read(CHUNK)
            if not b:
                break
            h.update(b)
            done += len(b)
            if on_progress:
                on_progress(done)
    return h.hexdigest()


def _set(eid, **kw):
    with _lock:
        _jobs.setdefault(eid, {"state": "queued", "done": 0, "total": None, "error": None, "t0": time.time()}).update(kw)


def _friendly(exc, entry):
    name = type(exc).__name__
    text = str(exc)
    if text == "civitai-login":
        return ("Civitai wants a login for this file: paste your free API key "
                "(civitai.com/user/account -> API Keys) in the Downloads tab, or run "
                "`python htc_fetch.py --civitai-key KEY`")
    text = re.sub(r"token=[^&\s]+", "token=***", text)
    if "Gated" in name or "401" in text or "403" in text:
        return (f"{entry['repo']} needs you to accept its licence on huggingface.co and be logged in "
                f"(run `hf auth login` once). {name}")
    if "EntryNotFound" in name or "404" in text:
        return f"{entry['repo']}/{entry['path']} is no longer on Hugging Face ({name})"
    return f"{name}: {text[:300]}"


def fetch_one(entry):
    """Download one entry synchronously. Raises on failure; the job record says why."""
    eid = entry["id"]
    kind = entry.get("kind", "hf")
    if kind == "hf_cache":
        from huggingface_hub import snapshot_download  # noqa: PLC0415
        _set(eid, state="downloading", total=entry.get("size"))
        # `files`: the repo carries the same weights for four frameworks
        snapshot_download(entry["repo"], allow_patterns=entry.get("files") or None)
        return entry["repo"]
    if kind == "torch_hub":
        _set(eid, state="downloading", total=None)
        import torchaudio  # noqa: PLC0415
        getattr(torchaudio.pipelines, entry["path"]).get_model()
        return entry["file"]
    if kind == "hf":
        from huggingface_hub import hf_hub_download  # noqa: PLC0415
    dest = target_dir(entry)
    final = os.path.join(dest, entry["file"])
    if os.path.isfile(final):
        return final
    os.makedirs(dest, exist_ok=True)
    free = _free_bytes(dest)
    need = (entry.get("size") or 0) - _partial_bytes(entry)
    if free is not None and need > free:
        raise RuntimeError(f"not enough space in {dest}: needs {need/1e9:.1f} GB, {free/1e9:.1f} GB free")
    _set(eid, state="downloading", total=entry.get("size"))
    part = _partial_dir(entry)
    if kind == "civitai":
        key = civitai_key()
        if not key:
            raise PermissionError("civitai-login")
        got = _civitai_download(entry, part, key)
    else:
        got = hf_hub_download(entry["repo"], entry["path"], local_dir=part)
    if entry.get("sha256"):
        _set(eid, state="verifying", done=0)
        digest = sha256_file(got, lambda n: _set(eid, done=n))
        if digest.lower() != entry["sha256"].lower():
            os.remove(got)
            raise RuntimeError(f"checksum mismatch for {entry['file']} (deleted; fetch again)")
    os.replace(got, final)
    shutil.rmtree(part, ignore_errors=True)
    try:
        os.rmdir(os.path.join(dest, PARTIAL))
    except OSError:
        pass
    return final


def _run_queue():
    global _worker
    while True:
        with _lock:
            if not _queue:
                _worker = None
                return
            eid = _queue.pop(0)
        entry = entry_by_id().get(eid)
        if entry is None:
            continue
        try:
            where = fetch_one(entry)
            with _lock:
                _jobs.pop(eid, None)
            print(f"[{TAG}] downloads: {entry['file']} ready ({where})", flush=True)
        except Exception as exc:  # noqa: BLE001  (one failed file must not stop the queue)
            msg = _friendly(exc, entry)
            _set(eid, state="error", error=msg)
            print(f"[{TAG}] downloads: {entry['file']} failed: {msg}", flush=True)


def enqueue(ids):
    """Queue missing entries for download; returns the ids actually queued."""
    global _worker
    entries = entry_by_id()
    listings = {}
    queued = []
    with _lock:
        busy = set(_queue) | {k for k, j in _jobs.items() if j["state"] in ("downloading", "verifying")}
    for eid in ids:
        e = entries.get(eid)
        if e is None or eid in busy:
            continue
        if find(e, listings)[0] != "missing":
            continue
        _set(eid, state="queued", done=0, error=None, t0=time.time())
        with _lock:
            _queue.append(eid)
        queued.append(eid)
    with _lock:
        if queued and _worker is None:
            _worker = threading.Thread(target=_run_queue, name="htc-downloads", daemon=True)
            _worker.start()
    return queued


def active():
    with _lock:
        return bool(_queue) or _worker is not None


def dismiss(eid):
    with _lock:
        j = _jobs.get(eid)
        if j and j["state"] == "error":
            _jobs.pop(eid, None)


# ----------------------------------------------------------------------------- triggers (shared with JS)

def clause_true(c, widgets, tab=None):
    if "tab" in c:
        return tab == c["tab"]
    v = widgets.get(c["w"])
    s = "" if v is None else str(v)
    if "eq" in c:
        return s == c["eq"]
    if "ne" in c:
        return s != c["ne"]
    if "prefix" in c:
        return s.startswith(c["prefix"])
    if "empty" in c:
        return (s.strip() == "") == bool(c["empty"])
    return False


def triggered(entry, widgets, tab=None):
    """`when` is a list of AND-groups; any group true -> the entry is needed now."""
    return any(all(clause_true(c, widgets, tab) for c in group) for group in entry.get("when") or [])


# ----------------------------------------------------------------------------- routes

def register():
    try:
        from aiohttp import web  # noqa: PLC0415
        from server import PromptServer  # noqa: PLC0415
    except ImportError:
        return False
    instance = getattr(PromptServer, "instance", None)
    if instance is None or not hasattr(instance, "routes"):
        return False
    import asyncio  # noqa: PLC0415

    @instance.routes.get("/htc/downloads")
    async def _status(_request):
        try:
            data = await asyncio.get_running_loop().run_in_executor(None, status)
            return web.json_response(data)
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"error": str(exc)}, status=500)

    @instance.routes.post("/htc/downloads/fetch")
    async def _fetch(request):
        try:
            body = await request.json()
            ids = [str(i) for i in (body.get("ids") or [])]
            queued = await asyncio.get_running_loop().run_in_executor(None, enqueue, ids)
            return web.json_response({"queued": queued})
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"error": str(exc)}, status=500)

    @instance.routes.post("/htc/downloads/civitai_key")
    async def _civkey(request):
        try:
            body = await request.json()
            return web.json_response({"civitai_key": set_civitai_key(body.get("key", ""))})
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)

    @instance.routes.post("/htc/downloads/dismiss")
    async def _dismiss(request):
        body = await request.json()
        dismiss(str(body.get("id", "")))
        return web.json_response({"ok": True})

    return True
