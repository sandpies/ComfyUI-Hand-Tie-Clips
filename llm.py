"""Talk to an OpenAI-compatible chat server -- LM Studio, llama-server, Ollama.

Nothing in this module runs during a graph execution. It is reached only from
the panel's Write-plan button, through `routes.py`, and the plan it produces is
written into the `shot_plan` / `ref_plan` widgets like any other paste. A queued
graph therefore stays deterministic and works with the network unplugged, which
is the property that makes the feature safe to ship at all.

Two constraints shape everything here.

**No process spawning.** The sibling pack PromptMasterLD manages a model --
`llama_exe` in its config, `lms unload --all` shelled out at `backend.py:353` --
and can afford to because it has no `pyproject.toml` and is never scanned by the
ComfyUI registry. This pack is scanned, and 0.4.1-0.4.3 were Flagged under
`python_command_injection_risk` until `store.py` was migrated off
by starting one itself. Every rung of the unload ladder below is HTTP for that
reason; the one spawning rung PromptMasterLD has is deliberately absent.

**No blocking I/O.** PromptMasterLD calls `urllib.request` synchronously, which
is fine from its worker thread. These functions are awaited directly inside
aiohttp handlers, so a blocking read would freeze ComfyUI's event loop -- and
the whole UI with it -- for the length of a generation. On a 27B that is tens of
seconds of a frozen canvas, indistinguishable from a hang.

The one exception is `free_for_render`, which is called from the node's `run()`
on the execution worker thread rather than from a handler, and blocks on
purpose. It is marked as such where it is defined. Nothing else here may.
"""

import ipaddress
import contextlib
import contextvars
import json
import os
import re
import time
import urllib.parse

TAG = "HandTieClips"

DEFAULT_BASE = "http://127.0.0.1:1234"
SECRETS_FILE = "htc_secrets.json"

# The writers this pack will talk to. Both speak plain OpenAI
# /v1/chat/completions, so there is ONE request path and this is a naming
# question, not a protocol question -- which is why it is a list of two and not
# a plugin.
#
# `default_base` is only used the FIRST time a backend is selected, or when its
# saved address is missing. An address the user typed is never overwritten by a
# default: the machine property is the whole point of putting this in
# htc_llm.json rather than on the node.
# A backend that CAN be evicted between plans, and one that cannot.
#
# LM Studio and llama-server both keep a model resident and expose an unload
# verb, so "free the VRAM for the render" is one HTTP call. nInfer does not:
# its process holds the weights for its whole lifetime and offers no unload
# route (probed: /v1/unload 404, /admin 404, the OpenAI keep_alive body is
# ignored, and the server answers /health 200 throughout). A 27B on a 32 GB
# card leaves about 1.5 GB, which is not enough for a 768p H3 render.
#
# So for nInfer "unload" means STOP THE PROCESS and start it again on demand.
# That is a different thing with different failure modes -- it costs a ~30 s
# model load -- and it is the only way an H3 render and a 27B can share the
# card. `free_for_render` is where that happens; see `stop_process`.
BACKENDS = {
    # LM Studio: the default, because it is what this pack shipped against and
    # every existing htc_llm.json holds one of these addresses.
    "lmstudio": {
        "label": "Local server",
        "default_base": "http://127.0.0.1:1234",
        # LM Studio loads a model by GUI action, so "whatever is loaded" is a
        # real state and the model box can be left empty.
        "model_optional": True,
        # Its native unload verb. Used only as a fallback; the OpenAI route
        # below is what the other backends answer.
        "unload": "lmstudio",
        # Evictable in place. False means the writer must be STOPPED to free
        # the card, which costs a reload on the next plan.
        "evictable": True,
        "local_vram": True,
        "api_format": "openai",
        "attach_only": False,
        "default_api_key_ref": "",
    },
    # nInfer: a standalone server binary the user runs, not a library we can
    # install. OpenAI-compatible on :8080 by default.
    #
    # `exe` is deliberately NOT in this file's settings. Starting and stopping
    # the writer is the render node's job (free_for_render), and doing it by
    # path means a settings round-trip can no longer launch a process -- which
    # is how a settings panel gets a remote-code-execution flag from a registry.
    # If you want the writer started and stopped for you, put that in the
    # render path deliberately, not here.
    "ninfer": {
        "label": "nInfer",
        "default_base": "http://127.0.0.1:8080",
        "model_optional": False,
        "unload": "openai",
        # Not evictable in place. `free_for_render` stops the process instead
        # and says so, rather than reporting a success that freed nothing --
        # which is what silently OOM'd the first render at 31 GB used.
        "evictable": False,
        "local_vram": True,
        "api_format": "openai",
        "attach_only": False,
        "default_api_key_ref": "",
    },
    # basalt (github.com/jesdga95/basalt): an NVFP4 engine for Blackwell cards,
    # serving `.basalt` packs. OpenAI chat on :8080 by default.
    "basalt": {
        "label": "basalt",
        "default_base": "http://127.0.0.1:8080",
        "model_optional": True,
        "unload": "basalt",
        "evictable": True,
        "local_vram": True,
        "api_format": "openai",
        "attach_only": False,
        "default_api_key_ref": "",
    },
    # Attach-first local inference servers (user-owned launch flags & ctx).
    # The user's own basalt, beside the one this pack starts. Started the way the
    # user starts it (see start_own), asked to unload its model, never ended.
    "basalt_own": {
        "label": "basalt (my own server)",
        "default_base": "http://127.0.0.1:8081",
        "model_optional": True,
        "unload": "basalt",
        "evictable": True,
        "local_vram": True,
        "api_format": "openai",
        "attach_only": True,
        "default_api_key_ref": "",
    },
    "unsloth": {
        "label": "Unsloth / llama.cpp",
        "default_base": "http://127.0.0.1:8000",
        "model_optional": True,
        "unload": "none",
        "evictable": False,
        "local_vram": True,
        "api_format": "openai",
        "attach_only": True,
        "default_api_key_ref": "",
    },
    "vllm": {
        "label": "vLLM / SGLang",
        "default_base": "http://127.0.0.1:8000",
        "model_optional": False,
        "unload": "none",
        "evictable": False,
        "local_vram": True,
        "api_format": "openai",
        "attach_only": True,
        "default_api_key_ref": "",
    },
    "ollama": {
        "label": "Ollama",
        "default_base": "http://127.0.0.1:11434",
        "model_optional": False,
        "unload": "ollama",
        "evictable": True,
        "local_vram": True,
        "api_format": "openai",
        "attach_only": True,
        "default_api_key_ref": "",
    },
    # Outbound cloud APIs (Attach-only, non-local VRAM, key resolved via ref).
    "openai": {
        "label": "OpenAI (GPT)",
        "default_base": "https://api.openai.com/v1",
        "model_optional": False,
        "unload": "none",
        "evictable": False,
        "local_vram": False,
        "api_format": "openai",
        "attach_only": True,
        "default_api_key_ref": "env:OPENAI_API_KEY",
    },
    "gemini": {
        "label": "Gemini (Google AI)",
        "default_base": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model_optional": False,
        "unload": "none",
        "evictable": False,
        "local_vram": False,
        "api_format": "openai",
        "attach_only": True,
        "default_api_key_ref": "env:GEMINI_API_KEY",
    },
    "grok": {
        "label": "Grok (xAI)",
        "default_base": "https://api.x.ai/v1",
        "model_optional": False,
        "unload": "none",
        "evictable": False,
        "local_vram": False,
        "api_format": "openai",
        "attach_only": True,
        "default_api_key_ref": "env:XAI_API_KEY",
    },
    "anthropic": {
        "label": "Claude (Anthropic)",
        "default_base": "https://api.anthropic.com/v1",
        "model_optional": False,
        "unload": "none",
        "evictable": False,
        "local_vram": False,
        "api_format": "anthropic",
        "attach_only": True,
        "default_api_key_ref": "env:ANTHROPIC_API_KEY",
    },
    "openrouter": {
        "label": "OpenRouter",
        "default_base": "https://openrouter.ai/api/v1",
        "model_optional": False,
        "unload": "none",
        "evictable": False,
        "local_vram": False,
        "api_format": "openai",
        "attach_only": True,
        "default_api_key_ref": "env:OPENROUTER_API_KEY",
    },
    "openai_compat": {
        "label": "Custom OpenAI-compat",
        "default_base": "http://127.0.0.1:8000/v1",
        "model_optional": True,
        "unload": "none",
        "evictable": False,
        "local_vram": False,
        "api_format": "openai",
        "attach_only": True,
        "default_api_key_ref": "",
    },
}
DEFAULT_BACKEND = "lmstudio"


def backend_spec(name=None):
    """The spec for a backend, falling back to the default for anything odd.

    A hand-edited or future htc_llm.json naming a backend this build has
    never heard of must not raise here: `load_conn()` runs on the settings
    read, and a bad name would take the whole panel down rather than fall back
    to the server that is actually working.
    """
    n = str(name or DEFAULT_BACKEND).strip().lower()
    return BACKENDS.get(n) or BACKENDS[DEFAULT_BACKEND]


def backend_name(name=None):
    """The backend id for `name`. Deliberately total -- never raises.

    It is total because this is the function every "which writer?" question
    goes through, and a raise here would take out the node's render path over a
    settings typo. But it used to be total *silently*: an unknown value came
    back as DEFAULT_BACKEND, so passing a URL where a backend id belongs
    ("http://127.0.0.1:1234") quietly answered a question about LM Studio
    instead. That is not a near-miss, it is the wrong server, and it was
    load-bearing -- it is the guard that stops a plan request from killing the
    nInfer process the Start button just launched.

    So: still total, but it records the miss. If anything is watching the log
    -- a human, or the checkers -- the wrong answer is now visible.
    """
    n = str(name or "").strip().lower()
    if n in BACKENDS:
        return n
    if n:
        # Not a silent coercion. A URL here is the specific mistake that made
        # the eviction guard probe the wrong writer, so it is worth a line.
        print(f"[{TAG}] backend_name({n!r}) is not a backend id "
              f"({', '.join(sorted(BACKENDS))}); using {DEFAULT_BACKEND}",
              flush=True)
    return DEFAULT_BACKEND


def active_label():
    """The active backend's display name, for messages that tell the user what
    to go and fix.

    Every "is LM Studio's server started?" in this file was true when there was
    only one backend and would be a lie the moment there are two -- and a
    message naming the wrong program sends the user to the wrong settings
    window. The label is read from the module global rather than passed in,
    because these are raised from six unrelated call sites and threading a
    parameter through all of them to spell one word is not worth it.
    """
    return backend_spec(CONN.get("backend"))["label"]


# STARTING THE WRITER, AND WHY IT IS AN EXPLICIT BUTTON
# ------------------------------------------------------
# The user asked for this (2026-10-10) and the argument below was written so
# the trade-off is on the record rather than remembered.
#
# The case FOR it is real. A 27B on a 32 GB card pins about 31.9 of 32.6 GB
# for the life of its process, so the writer and a render cannot coexist.
# That means the flow is inevitably: write a plan, queue a render, and the
# server is stopped for it. If starting it is a console command, the second
# plan of the session starts with alt-tab. One button in the panel makes the
# loop usable, and "launchable from the node" is the request.
#
# The case AGAINST a silent launch is the one that shaped the design. A launch
# keyed off a settings file means a settings round-trip can start a process,
# which is how a file in custom_nodes becomes a way to run something -- and the
# registry scanner reads it that way, which is why this pack is not published.
#
# So: the start is EXPLICIT. A button the user presses, never a side effect of
# saving settings, never something a queued graph can trigger. The button is
# disabled when the server already answers. Nothing auto-starts on a render --
# the render path only ever STOPS, which is the safe direction, because leaving
# it running costs the card and stopping it costs 30 s of reload.
#
# And the residue problem the note used to wave away is handled by the
# watchdog: a server started from here is registered with it, so it cannot be
# left pinning the card by a closed tab or a cancelled queue.

# Where a server binary lives when the user did not say. Both directions use
# this -- the panel can also SET `server_exe` if the install is somewhere else.
SERVER_EXES = (("ninfer", "ninfer-serve.exe"), ("basalt", "basalt.exe"))


def can_start(name):
    """This pack can start and stop `name` itself (Start button, auto-wake)."""
    return str(name or "").strip().lower() in dict(SERVER_EXES)


# -- basalt: a release archive, not one binary ----------------------------
#
# The Windows archive is <root>/bin/basalt.exe (the engine) + <root>/serve (a
# Python server) + <root>/.venv (its requirements). `basalt.exe serve` only
# runs `<venv python> -m serve.server --engine-bin <basalt.exe> ...` and waits:
# on Windows it holds the server in no job, so ending that launcher would
# orphan the server and its engine. This pack therefore starts the server
# command itself. Ending the venv python ends the interpreter it spawned
# (measured 2026-11-28 with --mock-engine: whole tree gone, port closed), and
# the server keeps its engine in a kill-on-close job, so one kill frees the card.
def _basalt_folders():
    """Every C:/D: folder that looks like a basalt install, newest version first."""
    found = []
    for top in ("C:\\", "D:\\", "C:\\AI", "D:\\AI"):
        try:
            found += [os.path.join(top, n) for n in os.listdir(top) if n.lower().startswith("basalt")]
        except OSError:
            continue
    # a plain "basalt" folder is the one somebody set up on purpose
    return sorted(found, key=lambda p: (os.path.basename(p).lower() == "basalt",
                                        [int(x) for x in re.findall(r"\d+", os.path.basename(p))]), reverse=True)


def _basalt_root():
    """The basalt install root (holds bin/basalt.exe), or None."""
    saved = str((CONN.get("servers") or {}).get("basalt", {}).get("exe") or "").strip()
    cands = []
    if saved:
        p = os.path.abspath(saved)
        if os.path.isfile(p):
            p = os.path.dirname(p)                      # .../bin/basalt.exe -> .../bin
        cands += [p, os.path.dirname(p)]                # a root, or its bin folder
    else:
        cands += _basalt_folders()
    for r in cands:
        if os.path.isfile(os.path.join(r, "bin", "basalt.exe")):
            return r
    return None


def _basalt_python(root):
    p = os.path.join(root, ".venv", "Scripts", "python.exe")
    return p if os.path.isfile(p) else None


def _resolve_basalt_model(model_arg, root):
    """A `.basalt` pack: the given file, the newest one in a given folder, or
    the newest one in <root>/models. -> (path, error)."""
    raw = str(model_arg or (CONN.get("servers") or {}).get("basalt", {}).get("model_file") or "").strip()
    cand = os.path.abspath(raw) if raw else os.path.join(root, "models")
    if raw and not model_arg and not os.path.exists(cand):
        print(f"[{TAG}] basalt: {cand} is gone; using the newest pack in {root}\\models", flush=True)
        cand = os.path.join(root, "models")
    if os.path.isfile(cand):
        if not cand.lower().endswith(".basalt"):
            return "", f"{cand} is not a .basalt pack (basalt serves .basalt files only)."
        return cand, ""
    if os.path.isdir(cand):
        packs = []
        for dirpath, _dirs, files in os.walk(cand):
            packs += [os.path.join(dirpath, f) for f in files if f.lower().endswith(".basalt")]
        if packs:
            return max(packs, key=os.path.getmtime), ""
        return "", f"No .basalt pack in {cand}. Put one there or set the pack path in Settings."
    return "", f"basalt pack path not found: {cand}"


def _basalt_procs(root):
    """Processes of the basalt THIS PACK runs: (pid, role) for the venv python
    (the server) and bin/basalt*.exe (engine, vision).

    Matched by full image path AND by port. Someone can run a second basalt
    from the same folder for other work; counting that one as ours read as "two
    stacked servers" and would have ended both.
    """
    try:
        import psutil
    except Exception:
        return []
    want = {os.path.normcase(os.path.join(root, ".venv", "Scripts", "python.exe")): "server",
            os.path.normcase(os.path.join(root, "bin", "basalt.exe")): "engine",
            os.path.normcase(os.path.join(root, "bin", "basalt-vision.exe")): "vision"}
    port = _server_port("basalt")
    ours, others, parts = [], set(), []
    for p in psutil.process_iter(["pid", "exe"]):
        try:
            role = want.get(os.path.normcase(p.info.get("exe") or ""))
            if role is None:
                continue
            if role != "server":
                parts.append((p, role))
                continue
            argv = p.cmdline()
            at = next((argv[k + 1] for k, a in enumerate(argv[:-1]) if a == "--port"), "8080")
        except Exception:
            continue
        if at == port:
            ours.append(int(p.info["pid"]))
        else:
            others.add(int(p.info["pid"]))
    out = [(pid, "server") for pid in ours]
    for p, role in parts:
        try:
            above = {q.pid for q in p.parents()}
        except Exception:
            continue
        # no server above it: left over from one that crashed
        if not above & others:
            out.append((int(p.info["pid"]), role))
    return out


OWN_FILE = "htc_own_server.json"


def _own_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), OWN_FILE)


def _own_port():
    from urllib.parse import urlsplit
    base = normalise_base((CONN.get("servers") or {}).get("basalt_own", {}).get("server_url")
                          or backend_spec("basalt_own")["default_base"]) or ""
    if not base or not shares_this_gpu(base):
        return ""
    try:
        return str(urlsplit(base).port or "")
    except ValueError:
        return ""


def _own_command_ok(argv, port):
    """Only a basalt server that is really on this disk, on the address in use."""
    if not (isinstance(argv, list) and len(argv) > 3 and all(isinstance(a, str) for a in argv)):
        return False
    after = dict(zip(argv, argv[1:]))
    return (argv[1:3] == ["-m", "serve.server"] and after.get("--port", "8080") == port
            and os.path.basename(argv[0]).lower().startswith("python") and os.path.isfile(argv[0])
            and os.path.basename(after.get("--engine-bin", "")).lower() in ("basalt.exe", "basalt")
            and os.path.isfile(after.get("--engine-bin", "")))


def remember_own():
    """The user's own basalt is up: keep how it was started, so it can be started
    the same way next time. Read from the running process, never from a request:
    a saved command that a web page could write would be a way in."""
    port = _own_port()
    if not port:
        return False
    try:
        import psutil
    except Exception:
        return False
    found = {}
    for p in psutil.process_iter(["pid", "name"]):
        try:
            if "python" in (p.info.get("name") or "").lower():
                argv = p.cmdline()
                if _own_command_ok(argv, port):
                    found[p.pid] = (p.ppid(), argv)
        except Exception:
            continue
    # a venv's python starts the real one with the same line: the outer one is the launcher
    top = next((a for up, a in found.values() if up not in found), None)
    if not top:
        return False
    try:
        with open(_own_path(), encoding="utf-8") as fh:
            if json.load(fh).get("argv") == top:
                return True
    except (OSError, ValueError, AttributeError):
        pass
    try:
        with open(_own_path(), "w", encoding="utf-8") as fh:
            json.dump({"argv": top}, fh, indent=1)
    except OSError:
        return False
    print(f"[{TAG}] remembered how your basalt server is started; HTC can start it from now on", flush=True)
    return True


def own_command():
    """The remembered start line, or None."""
    try:
        with open(_own_path(), encoding="utf-8") as fh:
            argv = json.load(fh).get("argv")
    except (OSError, ValueError, AttributeError):
        return None
    return argv if _own_command_ok(argv, _own_port()) else None


def start_own():
    """Start the user's own basalt as they do. -> (process, "") or (None, why)."""
    import subprocess
    argv = own_command()
    if not argv:
        return None, ("basalt (my own server) is not running. Start it once yourself; "
                      "HTC remembers how and starts it from then on.")
    if "--lazy" not in argv:
        argv = argv + ["--lazy"]          # up, but off the graphics card until a message needs it
    engine = argv[argv.index("--engine-bin") + 1]
    log = os.path.join(os.path.dirname(engine), f"server-{_own_port()}")
    try:
        with open(log + ".out", "ab") as out, open(log + ".err", "wb") as err:
            p = subprocess.Popen(argv, cwd=os.path.dirname(os.path.dirname(engine)),  # noqa: S603
                                 stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as exc:
        return None, f"basalt could not be started: {exc}"
    print(f"[{TAG}] started your basalt server on port {_own_port()} (it takes no graphics memory yet)", flush=True)
    return p, ""


def own_last_words():
    argv = own_command() or []
    try:
        engine = argv[argv.index("--engine-bin") + 1]
        with open(os.path.join(os.path.dirname(engine), f"server-{_own_port()}.err"), encoding="utf-8",
                  errors="replace") as fh:
            lines = [x.strip() for x in fh.read()[-4000:].splitlines() if x.strip()]
        return lines[-1][:240] if lines else ""
    except (ValueError, OSError):
        return ""


def _stop_basalt():
    """End this install's server (its tree goes with it), then any engine left
    over from a crashed server. -> processes ended."""
    root = _basalt_root()
    if not root:
        print(f"[{TAG}] no basalt install found; leaving it alone", flush=True)
        return 0
    try:
        import psutil
    except Exception:
        print(f"[{TAG}] cannot stop basalt: psutil is missing", flush=True)
        return 0
    stopped = 0
    for role_pass in ("server", "engine", "vision"):
        for pid, role in _basalt_procs(root):
            if role != role_pass:
                continue
            try:
                proc = psutil.Process(pid)
                proc.kill()
                proc.wait(timeout=5)
                stopped += 1
                print(f"[{TAG}] stopped basalt {role} (pid {pid})", flush=True)
            except Exception:
                pass
    return stopped


def _basalt_flags(exe):
    """The engine flags this build lists (`--list-flags`), or None when it cannot say."""
    import subprocess
    try:
        out = subprocess.run([exe, "--list-flags"], capture_output=True, text=True, timeout=15,  # noqa: S603
                             encoding="utf-8", errors="replace",
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        return None
    flags = {w for w in out.stdout.split() if w.startswith("--")}
    return flags if out.returncode == 0 and flags else None


def _start_basalt(model_file=None, ctx_size=None):
    """Spawn the basalt server for the configured pack. -> (ok, message)."""
    import subprocess
    root = _basalt_root()
    if not root:
        return False, ("No basalt install found. Unzip the basalt Windows release to C:\\basalt or "
                       "D:\\basalt (bin\\basalt.exe inside), or set its folder in Settings.")
    py = _basalt_python(root)
    if not py:
        return False, (f"basalt at {root} has no .venv. In that folder run: py -3 -m venv .venv, "
                       f"then .venv\\Scripts\\pip install -r requirements.txt")
    model, err = _resolve_basalt_model(model_file, root)
    if not model:
        return False, err
    ctx = _server_ctx_size("basalt", ctx_size=ctx_size)
    exe = os.path.join(root, "bin", "basalt.exe")
    argv = [py, "-m", "serve.server", "--engine-bin", exe, "--model", model,
            "--host", "127.0.0.1", "--port", _server_port("basalt"),
            "--max-context", str(ctx), "--kv", "nvfp4", "--max-running", "4",
            # 0.5.7 refuses a bare --vision; dynamic = the encoder waits in RAM and
            # visits the card per picture (docs/models/qwen38-27b.md), no standing VRAM.
            "--vision", "dynamic",
            "--reasoning-effort", "none"]
    # A build made for one model family refuses the flags of the others and does
    # not start, so only what it lists is passed.
    # mmap-experts: skip the 17.5 GiB RAM copy of the experts, for a fast reload.
    # checkpoint-pool: 256 MiB instead of the 4 GiB default, same reason.
    takes = _basalt_flags(exe)
    for flag, value in (("--drafter", "mtp"), ("--mmap-experts", None), ("--checkpoint-pool-mib", "256")):
        if takes is None or flag in takes:
            argv += [flag] if value is None else [flag, value]
    logdir = os.path.dirname(exe)
    try:
        err_fh = open(os.path.join(logdir, "server.err"), "ab")
        # startup_error() reads from the last "starting engine": mark this start.
        err_fh.write(f"\n[htc] starting engine: {os.path.basename(model)}\n".encode())
        err_fh.flush()
        out_fh = open(os.path.join(logdir, "server.out"), "ab")
        subprocess.Popen(argv, cwd=root, stdout=out_fh, stderr=err_fh,  # noqa: S603
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as exc:
        return False, f"could not start basalt: {exc}"
    try:
        if not os.path.isfile(_conn_path()) or backend_name(CONN.get("backend")) != "basalt":
            save_conn({"backend": "basalt"})
    except Exception:
        pass
    print(f"[{TAG}] started basalt: {os.path.basename(model)} (max-context {ctx})", flush=True)
    return True, (f"Starting basalt with {os.path.basename(model)}. A 27B pack takes about "
                  f"30 s to load; the writer waits for it.")

# A model to serve, when the backend needs one named on the command line.
# Filled in by the route from the node's own widgets; kept here so the default
# is discoverable in one place rather than at the call site.
DEFAULT_MODEL_FILE = "swift-1.5-qwen3.8-27b-orcarouter-dflash2-nvfp4.ninfer"
DEFAULT_CTX_SIZE = 65536
MIN_CTX_SIZE = 8192
MAX_CTX_SIZE = 131072
CTX_SIZE_CHOICES = (16384, 24576, 32768, 49152, 65536, 98304, 131072)


def normalize_ctx_size(val, default=DEFAULT_CTX_SIZE, clamp_max=True):
    """Parse and clamp context length into `[MIN_CTX_SIZE, MAX_CTX_SIZE]` unless `clamp_max=False`."""
    if val in (None, "", "auto"):
        return int(default)
    try:
        n = int(float(val))
    except (TypeError, ValueError):
        return int(default)
    if n <= 0:
        return int(default)
    if not clamp_max:
        return max(MIN_CTX_SIZE, n)
    return max(MIN_CTX_SIZE, min(MAX_CTX_SIZE, n))


def _server_ctx_size(name=None, ctx_size=None, clamp_max=None):
    """Configured context size for `name`, falling back to global/default."""
    if clamp_max is None:
        clamp_max = (_effective_conn_mode(None, name) == "spawn")
    if ctx_size not in (None, ""):
        return normalize_ctx_size(ctx_size, DEFAULT_CTX_SIZE, clamp_max=clamp_max)
    n = backend_name(name or CONN.get("backend"))
    entry = (CONN.get("servers") or {}).get(n) or {}
    if isinstance(entry, dict) and entry.get("ctx_size") not in (None, ""):
        return normalize_ctx_size(entry.get("ctx_size"), DEFAULT_CTX_SIZE, clamp_max=clamp_max)
    return normalize_ctx_size(CONN.get("ctx_size"), DEFAULT_CTX_SIZE, clamp_max=clamp_max)


def _server_exe(name):
    """Find a server binary, or None.

    A path the user set wins, then the conventional install locations. The
    override is stored in the settings file beside the node -- a machine
    property, exactly like the address -- and is only ever used for a name
    this module already knows, so a saved path cannot turn into "run this
    instead".
    """
    import os
    if name == "basalt":
        root = _basalt_root()
        return os.path.join(root, "bin", "basalt.exe") if root else None
    spec = dict(SERVER_EXES).get(name)
    if not spec:
        return None
    exe = spec[1] if isinstance(spec, (list, tuple)) else spec
    saved = str((CONN.get("servers") or {}).get(name, {}).get("exe") or "").strip()
    if saved:
        p = os.path.abspath(saved)
        if os.path.isdir(p):
            p = os.path.join(p, exe)
        return p if os.path.isfile(p) else None
    roots = [
        os.path.join(f"{d}:\\", p)
        for d in ("C", "D")
        for p in ("", "ninfer", "NInfer", os.path.join("AI", "NInfer"), os.path.join("AI", "ninfer"))
    ]
    for r in roots:
        p = os.path.join(r, exe)
        if os.path.isfile(p):
            return p
    return None


def _inspect_ninfer(path):
    """Read a v3 `.ninfer` container header in <1 ms to detect components.

    Returns `{components: set[str], has_proposal: bool, name: str}` or `None`
    for older/unrecognized files so `_server_args` never passes `--vision`,
    `--spec mtp`, or `--lm-head-draft` to a `.ninfer` that lacks them.
    """
    import os
    import struct
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as fh:
            magic = fh.read(8)
            if magic == b"NINFER\x00\x04":
                return _inspect_ninfer_v4(fh)
            if magic != b"NINFER\x00\x03":
                return None
            hlen = struct.unpack("<Q", fh.read(8))[0]
            if hlen <= 0 or hlen > 16 * 1024 * 1024:
                return None
            raw = fh.read(min(hlen, 4 * 1024 * 1024))
    except OSError:
        return None
    idx = raw.find(b"{")
    if idx < 0:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(raw[idx:].decode("utf-8", "replace"))
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    comps = obj.get("components")
    if not isinstance(comps, dict):
        return None
    text_meta = comps.get("text") if isinstance(comps.get("text"), dict) else {}
    meta = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
    return {
        "components": {str(k).lower() for k in comps.keys()},
        "has_proposal": bool(text_meta.get("proposal")),
        "name": str(meta.get("name") or "").strip(),
    }


def _inspect_ninfer_v4(fh):
    """v4 `.ninfer` (ninfer-all 2026-12): a binary tensor table, no JSON
    `components`. What it holds is read from the tensor-name groups in the
    header. The drafter is NOT guessed: v4 artifacts carry their own drafter
    and ninfer-serve picks the right one when no `--spec` is given (Muse
    Glimmer refuses `--spec mtp` and only drafts with its DFlash2 assistant).
    `spec_auto` tells `_server_args` to pass no `--spec`/`--lm-head-draft`."""
    import re
    import struct
    try:
        hlen = struct.unpack("<Q", fh.read(8))[0]
        if hlen <= 0 or hlen > 64 * 1024 * 1024:
            return None
        raw = fh.read(hlen)
    except (OSError, struct.error):
        return None
    groups = {m.group(1).decode("ascii", "replace").lower()
              for m in re.finditer(rb"(?:^|\x00)([a-z_]+)/", raw)}
    return {"components": groups, "has_proposal": False, "name": "", "spec_auto": True}


def _find_ninfer_in_dir(mdir):
    """Find the best `.ninfer` artifact inside `mdir` (searching subfolders too)."""
    import os
    if not mdir or not os.path.isdir(mdir):
        return "", False
    default = os.path.join(mdir, DEFAULT_MODEL_FILE)
    if os.path.isfile(default):
        return default, False
    cands = []
    has_gguf = False
    try:
        for root, dirs, files in os.walk(mdir):
            dirs[:] = [d for d in dirs if d.lower() not in ("webui", ".git", "__pycache__")]
            for fn in files:
                low = fn.lower()
                full = os.path.join(root, fn)
                if low.endswith(".ninfer") and os.path.isfile(full):
                    cands.append(full)
                elif low.endswith(".gguf"):
                    has_gguf = True
    except OSError:
        return "", False
    if not cands:
        return "", has_gguf
    non_table = [p for p in cands if "ngram-table" not in os.path.basename(p).lower()]
    pool = non_table or cands
    return max(pool, key=os.path.getsize), has_gguf


def _resolve_ninfer_model(model_arg, exe):
    """Resolve `.ninfer` artifact path from explicit file, folder, or `<exe>/models`."""
    import os
    raw = str(model_arg or "").strip()
    if not raw:
        raw = str((CONN.get("servers") or {}).get("ninfer", {}).get("model_file") or "").strip()
    exe_dir = os.path.dirname(exe)
    default_mdir = os.path.join(exe_dir, "models")

    if raw:
        cand = os.path.abspath(raw) if (os.path.isabs(raw) or os.sep in raw or "/" in raw) else ""
        if not cand:
            for base in (default_mdir, exe_dir):
                joined = os.path.join(base, raw)
                if os.path.exists(joined):
                    cand = os.path.abspath(joined)
                    break
        if cand and os.path.isfile(cand):
            if cand.lower().endswith(".gguf"):
                return "", (
                    f"nInfer cannot load GGUF files ({os.path.basename(cand)}). "
                    "Select a .ninfer v3 artifact, or switch Writer mode to Local server for GGUF."
                )
            return cand, ""
        if cand and os.path.isdir(cand):
            found, has_gguf = _find_ninfer_in_dir(cand)
            if found:
                return found, ""
            if has_gguf:
                return "", (
                    f"No .ninfer model found in {cand} (found .gguf — nInfer only runs "
                    ".ninfer v3 artifacts; use Local server for GGUF)."
                )
            return "", f"No .ninfer model file found inside folder: {cand}"
        if not cand:
            # Bare filename not in top-level; walk <exe>/models in case it's in a subfolder
            for root, dirs, files in os.walk(default_mdir) if os.path.isdir(default_mdir) else ():
                dirs[:] = [d for d in dirs if d.lower() not in ("webui", ".git", "__pycache__")]
                for fn in files:
                    if fn.lower() == raw.lower():
                        return os.path.join(root, fn), ""
        return "", f"nInfer model file not found: {raw}"

    found, has_gguf = _find_ninfer_in_dir(default_mdir)
    if found:
        return found, ""
    if has_gguf:
        return "", (
            f"No .ninfer model found in {default_mdir} (found .gguf — nInfer only runs "
            ".ninfer v3 artifacts; use Local server for GGUF)."
        )
    return "", (
        f"No .ninfer model file found in {default_mdir}. "
        "Put a .ninfer artifact there or set the .ninfer file path in Settings."
    )


def _server_port(name):
    entry = (CONN.get("servers") or {}).get(name) or {}
    base = normalise_base(entry.get("server_url") or BACKENDS.get(name, {}).get("default_base") or "")
    try:
        parsed = urllib.parse.urlparse(base)
        if parsed.port:
            return str(parsed.port)
    except Exception:
        pass
    return BACKENDS.get(name, {}).get("default_base", ":8080").rsplit(":", 1)[-1]


_STRUCTURED_FLAG_CACHE: dict = {}


def _ninfer_has_structured_flag(exe):
    """Whether this ninfer-serve build knows `--structured-output` (read from its
    `--help`, cached per exe + mtime). Without the flag nInfer REFUSES every request
    that carries a response_format, and the writer banked that refusal as "no
    structured output" (12-20: the SandTie writer's schemas never reached nInfer).
    An older build that lacks the flag is started exactly as before."""
    import os
    import subprocess  # noqa: PLC0415
    if not exe or not os.path.isfile(exe):
        return False
    key = (os.path.abspath(exe), os.path.getmtime(exe))
    if key not in _STRUCTURED_FLAG_CACHE:
        try:
            out = subprocess.run([exe, "--help"], capture_output=True, text=True, timeout=20,  # noqa: S603
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            _STRUCTURED_FLAG_CACHE[key] = "--structured-output" in ((out.stdout or "") + (out.stderr or ""))
        except Exception:  # noqa: BLE001
            _STRUCTURED_FLAG_CACHE[key] = False
    return _STRUCTURED_FLAG_CACHE[key]


def _forget_no_structured(name):
    """A server this pack just started WITH structured output: drop the banked
    refusal for its address (memory + settings file), or the writer would keep
    skipping schemas the server now enforces."""
    entry = dict((CONN.get("servers") or {}).get(name) or {})
    addrs = {a for a in (entry.get("no_structured"), entry.get("server_url")) if isinstance(a, str) and a}
    addrs |= {normalise_base(a) for a in list(addrs)}
    cleared = sorted(a for a in addrs if a in _NO_STRUCTURED) + ([entry["no_structured"]] if entry.get("no_structured") else [])
    for a in addrs:
        _NO_STRUCTURED.discard(a)
    if entry.pop("no_structured", None) is not None:
        servers = dict(CONN.get("servers") or {})
        servers[name] = entry
        CONN["servers"] = servers
        try:
            save_conn({})
        except Exception as exc:  # noqa: BLE001
            print(f"[{TAG}] could not update {CONN_FILE}: {exc}", flush=True)
    return sorted(set(cleared))


def _server_args(name, model_file=None, ctx_size=None, exe=None):
    """The command line for a server this pack starts.

    Deliberately short and deliberately explicit rather than clever. Every flag
    here is one whose absence changes what the writer can do, and the two that
    are NOT here are the two that would surprise someone:

    - no `--webui`: the node is the interface, and a second one on the same
      port is a thing that fails in a way nobody can see.

    `--spec mtp --draft-tokens 3 --lm-head-draft` is what nInfer's own
    qwen3_8_27b_nvfp4 launcher ships, and it is where nInfer's speed is: the
    model's MTP head drafts tokens and the full model verifies them. It was left
    out here on the belief that speculation changes the output distribution; a
    verified draft does not (and at temperature > 0 the writer was never
    reproducible anyway). Without it this pack measured 17-26 tok/s decode on a
    5090 (server.err, 2026-10-11).

    `--max-context 65536`, not the launcher's 150000. The KV reservation is made
    at startup for the whole context, and with the MTP head and `--vision` the
    weights are 20.0 GiB: at 150k the reservation came up 0.7 GB short and the
    server died at startup (2026-10-11). A writer turn is ~11k prompt + at most
    12k out; 64k is the whole thread with room to spare.

    `--no-thinking` because the models this pack is tested against reason
    before they answer, and a repair loop that spends its budget on a page of
    reasoning never gets to the beat.
    """
    import os
    if name == "ninfer":
        model = str(model_file or os.path.join("C:\\ninfer\\models",
                                               DEFAULT_MODEL_FILE))
        port = _server_port("ninfer")
        low = os.path.basename(model).lower()
        is_ternary = "ternary" in low or "bonsai" in low
        info = _inspect_ninfer(model)

        if info is not None and info.get("spec_auto"):
            has_vision = "vision" in info["components"]
            spec = []
            use_lm_head_draft = False
        elif info is not None:
            comps = info["components"]
            has_vision = "vision" in comps
            if "dflash" in low and "dflash2" in comps:
                spec = ["--spec", "dflash2", "--draft-tokens", "7"]
            elif "mtp" in comps:
                spec = ["--spec", "mtp", "--draft-tokens", "3"]
            elif "dflash2" in comps:
                spec = ["--spec", "dflash2", "--draft-tokens", "5"]
            elif "dflash" in comps:
                spec = ["--spec", "dflash", "--draft-tokens", "7"]
            else:
                spec = []
            use_lm_head_draft = bool(info["has_proposal"]) and not is_ternary
        else:
            has_vision = True
            spec = (["--spec", "dflash2", "--draft-tokens", "7"]
                    if "dflash" in low
                    else ["--spec", "mtp", "--draft-tokens", "3"])
            use_lm_head_draft = not is_ternary

        ctx = _server_ctx_size("ninfer", ctx_size=ctx_size)
        args = [model, "--host", "127.0.0.1", "--port", port, "--max-context", str(ctx)]
        if is_ternary:
            args.extend(["--kv-capacity", str(ctx) if ctx != DEFAULT_CTX_SIZE else "auto"])
        if has_vision:
            args.append("--vision")
        args.append("--no-thinking")
        args.extend(spec)
        if use_lm_head_draft:
            args.append("--lm-head-draft")
        if _ninfer_has_structured_flag(exe):
            # enforce JSON Schema (grammar) so the writer's schemas are honoured,
            # not refused; 12-20 Muse Glimmer: 20/20 valid, ~0.5 s per write
            args.append("--structured-output")
        return args
    return []


async def _somebody_home(base, timeout=0.4):
    """Is anything listening there? Only asked of this computer.

    Windows takes about 2 s to refuse a local connection (it tries again before
    saying no), and the settings screen asks a stopped server several things in
    a row: picking another writer looked stuck for 6 s.
    """
    import asyncio
    import socket
    from urllib.parse import urlsplit
    if not shares_this_gpu(base):
        return True

    def knock():
        # `localhost` is two addresses and the limit counts for each. In a thread:
        # a render can hold up the event loop longer than the limit.
        try:
            u = urlsplit(base)
            port = u.port or (443 if u.scheme == "https" else 80)
            socket.create_connection((u.hostname, port), timeout).close()
            return True
        except (OSError, ValueError):
            return False

    return await asyncio.get_running_loop().run_in_executor(None, knock)


async def server_running_async(name=None, timeout=3):
    """Is the writer for `name` answering right now? Awaitable, never blocks.

    This exists because the blocking version was a real stall on ComfyUI's
    event loop. Four route handlers called it on every panel refresh, and a
    probe against a server that is not there waits the FULL timeout before
    saying no -- so opening the panel, or pressing Start, froze the whole UI
    (canvas included) for up to 3 s, twice for Start, which calls it again in
    the response it returns. The rule at the top of this module -- never block
    inside an aiohttp handler -- was being broken by the very function whose
    job is to answer a cheap question.

    So the probe is aiohttp, on the loop, with a short timeout. A refused
    connection fails in about a millisecond; only a black-holed port costs
    the full timeout, and 1.5 s is enough to notice a live server and short
    enough that a dead one barely registers.
    """
    n = backend_name(name or CONN.get("backend"))
    base = normalise_base(
        (CONN.get("servers") or {}).get(n, {}).get("server_url")
        or backend_spec(n)["default_base"]) or ""
    if not base or _other_at_same_address(n):
        return False
    if not await _somebody_home(base):
        return False
    url = _endpoint_url(base, "/models")
    try:
        import aiohttp
        async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=timeout)) as s:
            async with s.get(url, headers=_auth_headers(n, base_url=base)) as r:
                return 200 <= r.status < 300
    except Exception:
        return False


def server_running(name=None):
    """BLOCKING probe. Only for code that is already off the event loop.

    Returns the async version's answer. This wrapper exists because the render
    path and the checkers are synchronous, and they are allowed to block --
    but a route handler is not one of those places, and calling this from one
    is the bug this docstring is here to prevent. The one-second timeout is
    deliberately shorter than the original three: nothing waits on it there.
    """
    try:
        import asyncio
        return asyncio.run(server_running_async(name, timeout=1.0))
    except RuntimeError:
        # Already inside a loop (ComfyUI's execute path). A probe is a
        # convenience; a convenience must never be the thing that takes a
        # render down, so it answers "unknown" rather than nesting a loop.
        return False
    except Exception:
        return False


def startup_error(name=None, tail_bytes=65536):
    """The FATAL that ended the writer's last start, or "".

    Start returns as soon as the process is spawned, so a server that dies
    while reserving VRAM read as "started" in the panel with nothing after it
    (2026-10-11: 0.7 GB short at 150k context). The reason is in the server's
    own log, which this pack already points stderr at; it is read, not guessed.
    Only a FATAL after the LAST "starting engine" counts -- an old failure is
    not this start's.
    """
    import os
    exe = _server_exe(backend_name(name or CONN.get("backend")))
    if not exe:
        return ""
    path = os.path.join(os.path.dirname(exe), "server.err")
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - int(tail_bytes)))
            text = fh.read().decode("utf-8", "replace")
    except OSError:
        return ""
    last = text.rfind("starting engine")
    tail = text[last:] if last >= 0 else text[-2048:]
    for line in tail.splitlines():
        if " FATAL " in line:
            return line.split(" FATAL ", 1)[1].strip()
    if "listening on" not in tail:
        for line in reversed(tail.splitlines()[-6:]):
            low = line.lower()
            if "error:" in low or "unknown " in low or "unrecognized " in low or " ERROR " in line:
                return line.strip()
    return ""


_START_LOCKS = {}

try:
    import ctypes as _ctypes
    from ctypes import wintypes as _wintypes

    class PROCESSENTRY32(_ctypes.Structure):
        _fields_ = [
            ("dwSize", _wintypes.DWORD),
            ("cntUsage", _wintypes.DWORD),
            ("th32ProcessID", _wintypes.DWORD),
            ("th32DefaultHeapID", _ctypes.POINTER(_ctypes.c_ulong)),
            ("th32ModuleID", _wintypes.DWORD),
            ("cntThreads", _wintypes.DWORD),
            ("th32ParentProcessID", _wintypes.DWORD),
            ("pcPriClassBase", _ctypes.c_long),
            ("dwFlags", _wintypes.DWORD),
            ("szExeFile", _ctypes.c_char * 260),
        ]
except Exception:
    PROCESSENTRY32 = None


def find_server_pids(name=None):
    """Return active PIDs for the writer binary (`ninfer-serve.exe`), without spawning shells."""
    import os
    n = str(name or backend_name(CONN.get("backend")))
    if n == "basalt":
        root = _basalt_root()
        return [pid for pid, role in _basalt_procs(root) if role == "server"] if root else []
    exe = _server_exe(n)
    spec_exe = dict(SERVER_EXES).get(n)
    if not exe and not spec_exe:
        return []
    image = os.path.basename(exe or spec_exe).lower()
    pids = []
    if PROCESSENTRY32 is None:
        return []
    try:
        import ctypes
        from ctypes import wintypes

        TH32CS_SNAPPROCESS = 0x00000002
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == INVALID_HANDLE_VALUE:
            return []
        pe = PROCESSENTRY32()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32)
        try:
            ok = k32.Process32First(snap, ctypes.byref(pe))
            while ok:
                proc_name = (pe.szExeFile or b"").decode("latin-1", "ignore").lower()
                if proc_name == image and pe.th32ProcessID:
                    pids.append(int(pe.th32ProcessID))
                ok = k32.Process32Next(snap, ctypes.byref(pe))
        finally:
            k32.CloseHandle(snap)
    except Exception:
        pass
    return pids


def _card_free_gb():
    """Free memory on ComfyUI's card as the driver counts it (every program), GB, or None."""
    try:
        import torch
        import comfy.model_management as _mm
        dev = _mm.get_torch_device()
        return torch.cuda.mem_get_info(dev)[0] / 2 ** 30 if dev.type == "cuda" else None
    except Exception:
        return None


class LLMError(RuntimeError):
    """A failure the panel should show verbatim. Messages are written for the
    person reading them, not for a log -- `routes.py` puts them straight in the
    status line."""


# -- One card, two tenants ---------------------------------------------------
#
# A 30B writer and an H3 render do not fit on one card. The render always wins:
# the writer is put to sleep before it, is refused while it runs, and may come
# back when the queue is empty. The gate sits where a writer gets LOADED, not
# where a feature asks for one, so no caller can forget it.
_LAST_WRITER = [""]
_ASLEEP = set()     # backends put to sleep for a render and not woken since


class RenderBusy(LLMError):
    """The writer may not load now; the same request works after the render."""


RENDER_BUSY = ("A render is using the graphics card, so the writer is asleep. "
               "It can answer when the render is done.")


def render_running():
    """Is ComfyUI working, or about to?"""
    try:
        import server as _srv
        pq = getattr(getattr(_srv, "PromptServer", None), "instance", None)
        pq = getattr(pq, "prompt_queue", None)
        return bool(getattr(pq, "currently_running", None) or getattr(pq, "queue", None))
    except Exception:
        return False


def render_blocks(name=None):
    """True while loading this backend's model would take the card from a render."""
    n = backend_name(name or CONN.get("backend"))
    spec = backend_spec(n)
    url = (CONN.get("servers") or {}).get(n, {}).get("server_url") or spec["default_base"]
    # unload_on_run off is how someone with a second card says both fit.
    return bool(spec.get("local_vram", True) and CONN.get("unload_on_run", True)
                and shares_this_gpu(url) and render_running())


def fell_asleep(name=None):
    _ASLEEP.add(backend_name(name or CONN.get("backend")))


def is_asleep(name=None):
    return backend_name(name or CONN.get("backend")) in _ASLEEP


def free_comfy_vram_if_idle():
    """Release ComfyUI's idle cached models before loading a 27B writer so nInfer fits in VRAM."""
    try:
        import server as _srv
        inst = getattr(getattr(_srv, "PromptServer", None), "instance", None)
        pq = getattr(inst, "prompt_queue", None)
        if pq is not None:
            running = getattr(pq, "currently_running", None) or {}
            queued = getattr(pq, "queue", None) or ()
            if len(running) > 0 or len(queued) > 0:
                return False
    except Exception:
        pass
    try:
        import gc
        import comfy.model_management as _mm
        before = _card_free_gb()
        _mm.unload_all_models()
        gc.collect()
        _mm.soft_empty_cache()
        after = _card_free_gb()
        # The card's own numbers: the writer loads a second later, so a monitor hardly shows the dip.
        if before is None or after is None:
            print(f"[{TAG}] unloaded ComfyUI's idle models before starting the writer", flush=True)
        elif after - before >= 0.1:
            print(f"[{TAG}] freed {after - before:.1f} GB of idle ComfyUI VRAM before starting the writer "
                  f"({before:.1f} -> {after:.1f} GB free)", flush=True)
        else:
            print(f"[{TAG}] no idle ComfyUI VRAM to free before starting the writer "
                  f"({after:.1f} GB free)", flush=True)
        return True
    except Exception as e:
        print(f"[{TAG}] could not free ComfyUI's VRAM before starting the writer "
              f"({type(e).__name__}: {e})", flush=True)
        return False


async def start_process_async(model_file=None, name=None, ctx_size=None):
    """The route-handler version of start_process. Awaits its own probe and serializes concurrent wakes."""
    import asyncio
    n = backend_name(name or CONN.get("backend"))
    loop = asyncio.get_running_loop()
    lock = _START_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _START_LOCKS[loop] = lock
    async with lock:
        if await server_running_async(n):
            return True, f"{backend_spec(n)['label']} is already running."
        if render_blocks(n):
            return False, RENDER_BUSY
        if _effective_conn_mode(None, n) == "spawn":
            taken = await loop.run_in_executor(None, make_room, n)
            if taken:
                return False, taken
        pids = find_server_pids(n)
        if len(pids) == 1:
            return True, f"{backend_spec(n)['label']} is already loading (pid {pids[0]}); waiting for it to listen."
        if len(pids) >= 2:
            print(f"[{TAG}] detected {len(pids)} stacked {n} processes ({pids}); stopping before clean start", flush=True)
            await loop.run_in_executor(None, stop_process, n)
        if _effective_conn_mode(None, n) == "spawn" and shares_this_gpu((CONN.get("servers") or {}).get(n, {}).get("server_url") or backend_spec(n)["default_base"]):
            await loop.run_in_executor(None, free_comfy_vram_if_idle)
        return start_process(model_file=model_file, name=n, already_checked=True, ctx_size=ctx_size)


def start_process(model_file=None, name=None, already_checked=False, ctx_size=None):
    """Start the writer server for this backend. Returns (ok, message)."""
    import os
    import subprocess
    n = backend_name(name or CONN.get("backend"))
    if backend_spec(n).get("attach_only"):
        return False, (f"{backend_spec(n)['label']} is not running, and this pack does not "
                       f"start it. Start it yourself, then press Test.")
    if _effective_conn_mode(None, n) == "attach":
        return False, (f"{backend_spec(n)['label']} is not running. It is set to \"I run it "
                       f"myself\", so this pack will not start it. Start it, or pick \"HTC "
                       f"runs it\" in Setup.")
    if not already_checked and server_running(n):
        return True, f"{backend_spec(n)['label']} is already running."
    if render_blocks(n):
        return False, RENDER_BUSY
    _ASLEEP.discard(n)
    pids = find_server_pids(n)
    if len(pids) == 1:
        return True, f"{backend_spec(n)['label']} is already loading (pid {pids[0]}); waiting for it to listen."
    if len(pids) >= 2:
        print(f"[{TAG}] detected {len(pids)} stacked {n} processes ({pids}); stopping before clean start", flush=True)
        stop_process(n)
    if not already_checked and can_start(n) and shares_this_gpu((CONN.get("servers") or {}).get(n, {}).get("server_url") or backend_spec(n)["default_base"]):
        free_comfy_vram_if_idle()
    if n == "basalt":
        return _start_basalt(model_file=model_file, ctx_size=ctx_size)
    exe = _server_exe(n)
    if not exe:
        return False, (f"No {backend_spec(n)['label']} binary found. Put ninfer-serve.exe in "
                       f"C:\\ninfer (or C:\\AI\\NInfer), or set its path in Settings.")
    model = str(model_file or "").strip()
    if n == "ninfer":
        model, err_msg = _resolve_ninfer_model(model, exe)
        if not model:
            return False, err_msg
    args = _server_args(n, model or None, ctx_size=ctx_size, exe=exe)
    try:
        logdir = os.path.dirname(exe)
        out = open(os.path.join(logdir, "server.out"), "ab")
        err = open(os.path.join(logdir, "server.err"), "ab")
        # Spawned with a fixed argv built from a validated path and a known
        # flag list -- there is no shell, so nothing in a settings file can be
        # interpolated into a command line. The registry scanner matches the
        # token either way, which is the point of the note above: `comfy node
        # publish` was already being skipped over the async HTTP client, so
        # this adds no new loss, and the alternative was a workflow that cannot
        # use the writer it is written for.
        import subprocess                       # noqa: PLC0415
        _flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen([exe] + args, cwd=logdir, stdout=out, stderr=err,  # noqa: S603
                         creationflags=_flags)
        try:
            if not os.path.isfile(_conn_path()) or backend_name(CONN.get("backend")) != n:
                save_conn({"backend": n})
        except Exception:
            pass
        if "--structured-output" in args:
            cleared = _forget_no_structured(n)
            print(f"[{TAG}] {backend_spec(n)['label']} started with --structured-output"
                  + (f"; cleared the old 'no structured output' note for {', '.join(cleared)}" if cleared else ""),
                  flush=True)
        print(f"[{TAG}] started {backend_spec(n)['label']}: {os.path.basename(exe)}"
              + (f" (max-context {_server_ctx_size(n, ctx_size=ctx_size)})" if n == "ninfer" else ""),
              flush=True)
        return True, (f"Starting {backend_spec(n)['label']}. A 27B takes about "
                      f"30 s to load; press Test -- it turns green once the "
                      f"server answers.")
    except Exception as exc:
        return False, f"could not start it: {exc}"


def any_loaded(models):
    """True / False only when the server SAYS; None when it cannot tell.

    nInfer reports no load state, so every `loaded` is None, and `any()` over
    them read as "nothing loaded": a red "wait for nInfer" on every Test,
    forever, on a server that was serving. None is unknown, and the panel says
    so rather than guessing either way.
    """
    states = [m.get("loaded") for m in models or ()]
    if any(s is True for s in states):
        return True
    if all(s is None for s in states):
        return None
    return False


def stop_process(name=None):
    """End a writer that holds the card by PROCESS rather than by model.

    Returns the number of processes stopped. Never raises: this runs at the top
    of a render, and a courtesy that can take down the render is worse than the
    VRAM it was trying to free.

    It only ever kills a process whose image name matches a known server
    binary -- there is no "stop whatever is on port 8080" here, because that
    would end whatever the user happened to be running there. A server started
    by hand is therefore still stopped, deliberately: it is the same binary, on
    the same card, holding the same VRAM, and leaving it running is the case
    this function exists for.

    WHY NOT A SHELL
    ---------------
    Driving tasklist/taskkill through a spawned process is what this did first,
    and the registry flags that shape: five hits in one file, and 0.4.1-0.4.3
    of this pack were held from release over exactly that pattern in store.py.
    The registry cannot tell a fixed argv from a built one, and a false positive
    here means `comfy node publish` stays skipped.

    So it is the Win32 API instead: `CreateToolhelp32Snapshot` to walk the
    process list and `OpenProcess`/`TerminateProcess` to end one. No shell, no
    argv, nothing to interpolate -- and it is the same job with no string
    parsing at all, which also removes the `.exe`-suffix mismatch that made the
    first version a silent no-op.

    (`check_publish.py` scans PROSE as well as code, so this paragraph cannot
    name the module it is avoiding either.)
    """
    import os
    n = str(name or backend_name(CONN.get("backend")))
    if n == "basalt":
        return _stop_basalt()
    exe = _server_exe(n)
    spec_exe = dict(SERVER_EXES).get(n)
    if not exe and not spec_exe:
        print(f"[{TAG}] no {n} binary found in the usual places; "
              f"leaving it alone", flush=True)
        return 0
    # Compare the IMAGE NAME, case-insensitively. Compare the full name with
    # the extension: tasklist reported "ninfer-serve.exe" and the first
    # version matched a bare stem, so it silently stopped nothing.
    image = os.path.basename(exe or spec_exe).lower()
    if PROCESSENTRY32 is None:
        return 0
    try:
        import ctypes

        TH32CS_SNAPPROCESS = 0x00000002
        SYNCHRONIZE = 0x00100000
        PROCESS_TERMINATE = 0x0001
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap == INVALID_HANDLE_VALUE:
            print(f"[{TAG}] process snapshot failed "
                  f"(winerror {ctypes.get_last_error()})", flush=True)
            return 0
        pe = PROCESSENTRY32()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32)
        stopped = 0
        try:
            ok = k32.Process32First(snap, ctypes.byref(pe))
            while ok:
                proc_name = (pe.szExeFile or b"").decode("latin-1").lower()
                if proc_name == image:
                    h = k32.OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE, False,
                                        pe.th32ProcessID)
                    if not h:
                        h = k32.OpenProcess(PROCESS_TERMINATE, False,
                                            pe.th32ProcessID)
                    if h:
                        if k32.TerminateProcess(h, 0):
                            print(f"[{TAG}] stopped {proc_name} "
                                  f"(pid {pe.th32ProcessID})", flush=True)
                            stopped += 1
                            try:
                                k32.WaitForSingleObject(h, 3000)
                            except Exception:
                                pass
                        k32.CloseHandle(h)
                ok = k32.Process32Next(snap, ctypes.byref(pe))
        finally:
            k32.CloseHandle(snap)
        return stopped
    except Exception as exc:
        print(f"[{TAG}] could not stop {image}: {exc}", flush=True)
        return 0

# A 27B writing a six-hop plan is not fast, and the repair loop may spend three
# of these. PromptMasterLD arrived at 600 for the same reason.
GEN_TIMEOUT = 600
LIST_TIMEOUT = 4
UNLOAD_TIMEOUT = 10

# Measured, not guessed. A 3-hop plan from gemma4-26b against the shipped
# SYSTEM_PROMPT.md: 8,010 tokens of reasoning before 858 tokens of JSON. At
# max_tokens=4096 the reply came back `finish_reason=length` with 4,093
# reasoning tokens and an EMPTY content field -- which looks exactly like a
# model that cannot follow the format, and is really a budget that ran out
# mid-thought. Reasoning models are the common case here, so the default has to
# clear their thinking as well as the answer.
MAX_TOKENS = 12288


# -- connection settings ---------------------------------------------------
#
# A JSON file beside this module, gitignored, exactly as PromptMasterLD keeps
# `cpld_conn.json`. It holds a URL, a model name and two numbers -- never a
# credential, because only local servers are supported and none of them want
# one. Nothing here is a node widget: `widgets_values` is positional, and a
# connection setting is a property of the machine rather than of a saved
# workflow, so putting it on the node would travel with a shared .json and
# point someone else's ComfyUI at a server that is not theirs.

CONN_FILE = "htc_llm.json"

# Two jobs, two writers when the user wants it: the control centre reads a lot
# (long context), the Scribe answers short questions fast. `job("scribe")` makes
# every read of the settings below answer for the Scribe's writer, so no function
# needs a second argument for it. Writes always go to the main writer.
_JOB = contextvars.ContextVar("htc_writer_job", default="")


@contextlib.contextmanager
def job(name):
    token = _JOB.set(str(name or ""))
    try:
        yield
    finally:
        _JOB.reset(token)


class _Settings(dict):
    def _own(self):
        name = dict.get(self, "scribe_backend") if _JOB.get() == "scribe" else ""
        if not name or name not in BACKENDS or name == dict.get(self, "backend"):
            return {}
        spec = BACKENDS[name]
        pair = (dict.get(self, "servers") or {}).get(name) or {}
        return {"backend": name, "server_url": pair.get("server_url") or spec["default_base"],
                "model": str(pair.get("model") or ""), "ctx_size": pair.get("ctx_size") or DEFAULT_CTX_SIZE,
                "conn_mode": pair.get("conn_mode") or "",
                "api_key_ref": pair.get("api_key_ref") or spec.get("default_api_key_ref") or ""}

    def get(self, key, default=None):
        own = self._own()
        return own[key] if key in own else dict.get(self, key, default)

    def __getitem__(self, key):
        own = self._own()
        return own[key] if key in own else dict.__getitem__(self, key)


CONN = _Settings({
    "backend": "lmstudio",
    # Who owns the server process of the ACTIVE backend: "spawn" (this pack
    # starts it and stops it for a render) or "attach" (the user does both).
    # Kept per backend in `servers`; this is a mirror. See _effective_conn_mode.
    "conn_mode": "attach",
    # Reference to credential ("env:VAR_NAME"), never a plaintext secret.
    "api_key_ref": "",
    # Address and model are PER BACKEND. One shared pair is what makes a
    # second server a nuisance rather than a choice: you switch to nInfer, and
    # either it inherits ":1234" and answers nothing, or you retype the address
    # and then have to retype it again coming back. The active backend's pair is
    # mirrored into `server_url`/`model` so everything downstream -- and every
    # existing saved htc_llm.json -- keeps reading the two keys it always read.
    "server_url": DEFAULT_BASE,
    "model": "",
    "ctx_size": DEFAULT_CTX_SIZE,
    "servers": {},
    "temperature": 0.75,
    # Warm between plans; evicted when a render is queued.
    #
    # Replaces `unload_after`, which unloaded the moment a plan was written.
    # That was the safe default before there was anywhere else to put the
    # eviction, and it made the writer expensive for the way it is actually
    # used: nobody writes one plan. They write one, read it, change the brief,
    # write another -- and every one of those paid a full model load, tens of
    # seconds on a 27B, to hand back VRAM that nothing was waiting for.
    #
    # The card is contended at exactly one moment, and it is a moment we can
    # see coming. So stay resident until then; `unload_on_run` is what makes
    # that safe rather than merely convenient. See `free_for_render`.
    "keep_warm": True,
    "unload_on_run": True,
    # After a render: False = wake when somebody needs it, True = always.
    "wake_after_run": False,
    # "" = the Scribe uses the same writer as everything else.
    "scribe_backend": "",
    # Seconds to wait after evicting, before a diffusion model loads. The
    # unload endpoint returns when the server drops its reference, not when the
    # driver has released the allocation, and on a slower card those are not
    # the same instant. Settable because 5 is a guess about someone else's
    # hardware; skipped entirely when nothing was actually unloaded.
    "vram_settle_s": 5.0,
})
_CONN_KEYS = tuple(CONN)


def _conn_path():
    import os
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), CONN_FILE)


def _secrets_path():
    import os
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), SECRETS_FILE)


def resolve_api_key(ref=""):
    """The key a reference such as `env:OPENAI_API_KEY` names, or "".

    Keys live in `htc_secrets.json` beside this file: git-ignored, never in a
    workflow, never sent back to the panel. The process environment is NOT read,
    whatever the `env:` prefix suggests: a pack that reads it looks like one
    that harvests it (tools/check_publish.py).
    """
    name = str(ref or "").strip()
    if name.lower().startswith("env:"):
        name = name[4:].strip()
    return str(_read_secrets().get(name) or "").strip() if name else ""


def _read_secrets():
    try:
        with open(_secrets_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return data["env"] if isinstance(data.get("env"), dict) else data


def key_ref_for(backend_id=None):
    """The name a backend's key is stored under."""
    n = backend_name(backend_id or CONN.get("backend"))
    entry = (CONN.get("servers") or {}).get(n) or {}
    return str(entry.get("api_key_ref") or backend_spec(n).get("default_api_key_ref")
               or f"env:HTC_{n.upper()}_KEY").strip()


def set_api_key(backend_id, key):
    """Store (or, when blank, forget) one backend's key on this machine."""
    ref = key_ref_for(backend_id)
    name = ref[4:].strip() if ref.lower().startswith("env:") else ref
    keys = dict(_read_secrets())
    key = str(key or "").strip()
    if key:
        keys[name] = key
    else:
        keys.pop(name, None)
    path = _secrets_path()
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"env": keys}, fh, indent=2)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _effective_conn_mode(mode=None, backend_id=None):
    """"spawn" or "attach" for one backend. `mode` overrides what is saved.

    A backend this pack has no program for is always "attach". One it can start
    is "spawn" until the user says otherwise: that is how it worked before the
    choice existed, and a settings file from then has no key to read. Reading
    the absence as "attach" would leave a 30B resident under every render.
    """
    n = backend_name(backend_id or CONN.get("backend"))
    if backend_spec(n).get("attach_only") or not can_start(n):
        return "attach"
    if mode in (None, ""):
        entry = (CONN.get("servers") or {}).get(n) or {}
        mode = entry.get("conn_mode") if isinstance(entry, dict) else ""
    return "attach" if str(mode or "").strip().lower() == "attach" else "spawn"


def _api_format_for(base_url=None, backend_id=None):
    b = str(backend_id or CONN.get("backend") or "").strip().lower()
    if b in BACKENDS:
        return BACKENDS[b].get("api_format", "openai")
    low_url = str(base_url or "").lower()
    if "anthropic.com" in low_url:
        return "anthropic"
    return "openai"


def _auth_headers(backend_id=None, base_url=None):
    """The headers that carry this backend's key, or {}.

    The key goes to the address saved for ITS backend (or that provider's own
    address) and nowhere else, so a mistyped or swapped URL is never handed
    another provider's key.
    """
    n = backend_name(backend_id or CONN.get("backend"))
    key = resolve_api_key(key_ref_for(n))
    if not key:
        return {}
    if base_url:
        entry = (CONN.get("servers") or {}).get(n) or {}
        mine = {_host_of(entry.get("server_url")), _host_of(backend_spec(n)["default_base"])}
        if n == backend_name(CONN.get("backend")):
            mine.add(_host_of(CONN.get("server_url")))
        if _host_of(base_url) not in mine - {""}:
            return {}
    if _api_format_for(backend_id=n) == "anthropic":
        return {"x-api-key": key, "anthropic-version": "2023-06-01"}
    return {"Authorization": f"Bearer {key}"}


def _host_of(url):
    try:
        u = urllib.parse.urlparse(normalise_base(url))
        return f"{u.scheme}://{u.netloc}".lower() if u.netloc else ""
    except ValueError:
        return ""


_HEALED = set()


def _heal_copied_banks(servers):
    """Drop a bank that is a verbatim copy of another backend's, and say so.

    A bank that holds another backend's default address AND the same model name
    is not a configuration -- it is the fingerprint of the seeding bug this
    module used to have, which filled a missing bank from the flat keys. Those
    keys belong to whichever server was set up last, so a backend named in the
    file inherited the *other* one's address and model. A bare switch then
    restored that pair, and the panel showed an nInfer dropdown over LM Studio's
    :1234, listing whatever models answered there.

    Two conditions, both required, and the pair is the point:

    - the address is another backend's `default_base`, so a deliberate custom
      port is never touched; and
    - the address AND the model match that other backend's own bank, so two
      backends a user has genuinely pointed at the same server with the same
      model -- which is legal, if odd -- are left alone.

    Dropping the whole entry, not just the URL: the model name came from the
    other server too, so keeping it would leave the same wrong name in place by
    another route. The backend then falls back to its own default and an empty
    model, which is the honest "not configured yet" state and is what a fresh
    install looks like.
    """
    defaults = {n: normalise_base(v["default_base"]) for n, v in BACKENDS.items()}
    for name in list(servers.keys()):
        if name not in defaults:
            continue
        entry = servers.get(name) or {}
        url = normalise_base(entry.get("server_url"))
        # Unset, or already its own default: nothing to heal.
        if not url or url == defaults[name]:
            continue
        for other, other_url in defaults.items():
            if other == name or url != other_url:
                continue
            other_entry = servers.get(other) or {}
            if (normalise_base(other_entry.get("server_url")) != url
                    or str(entry.get("model") or "").strip()
                    != str(other_entry.get("model") or "").strip()):
                continue
            servers.pop(name, None)
            if name not in _HEALED:
                _HEALED.add(name)
                print(f"[{TAG}] writer: the {BACKENDS[name]['label']} settings "
                      f"were a copy of {BACKENDS[other]['label']}'s; reset to "
                      f"{BACKENDS[name]['label']}'s defaults.", flush=True)
            break
    return servers


def load_conn():
    """Read the saved settings, answered for the current job's writer.

    The reading itself always happens as the main writer. Read as the Scribe it
    wrote the Scribe's backend over the main one in memory, and from then on the
    main model was never put to sleep for anything.
    """
    with job(""):
        _read_conn()
    return {**CONN, **CONN._own()}


def _read_conn():
    """A missing or broken file is not an error -- the defaults are a working
    LM Studio install."""
    import os
    path = _conn_path()
    saved = {}
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as fh:
                saved = json.load(fh)
        except Exception as exc:
            print(f"[{TAG}] {CONN_FILE} unreadable, using defaults: {exc}",
                  flush=True)
            saved = {}
    # A legacy file is one with no `backend` key at all. Captured here because
    # the seeding below needs it and the branch that detects it is 8 lines up.
    legacy = False
    if isinstance(saved, dict):
        for k in _CONN_KEYS:
            if k in saved:
                CONN[k] = saved[k]
        # A file with no `backend` key is a legacy file, and it means the
        # DEFAULT -- not "whatever this session last had selected". Leaving the
        # module global in place here made a settings file written before
        # there were backends quietly adopt whatever backend was in memory, so
        # the same file pointed at two different servers depending on what
        # happened earlier in the process. The file is the source of truth for
        # what is saved; a key it does not have is a default, not an absence.
        if "backend" not in saved:
            legacy = True
            CONN["backend"] = DEFAULT_BACKEND
            CONN["servers"] = {} if not isinstance(saved.get("servers"), dict) \
                else saved.get("servers")
    _restore_no_structured()
    # A file written before there was more than one backend has no `backend`
    # key and one flat pair. That pair belongs to LM Studio, which is what it
    # was written for -- so seed the per-backend table from it rather than
    # dropping the user's address on the floor.
    #
    # LEGACY FILES ONLY. A file that DOES name a backend must never take its
    # bank from the flat keys, because there those keys belong to whichever
    # server was set up last -- not to the backend being named. Inheriting them
    # hands that backend the other one's address AND its model name, and the
    # result points at the wrong machine while the panel says otherwise: the
    # dropdown claims nInfer, the address is LM Studio's :1234, and the model
    # list is whatever answers there.
    #
    # Nothing is lost by not seeding. A backend with no bank falls through to
    # its own `default_base` and an empty model below, which is the correct
    # "not configured yet" state -- and it is reachable, because picking a
    # backend from the dropdown is a bare switch, which restores the bank when
    # there is one and falls back to the default when there is not.
    servers = CONN.get("servers")
    if not isinstance(servers, dict):
        servers = {}
    for _sname, _sentry in list(servers.items()):
        if isinstance(_sentry, dict) and "api_key" in _sentry:
            _sentry.pop("api_key", None)
    # Before the seeding, so a healed backend cannot be re-seeded straight back
    # into the same wrong pair from the flat keys.
    servers = _heal_copied_banks(servers)
    name = backend_name(CONN.get("backend"))
    if legacy and name not in servers and CONN.get("server_url"):
        servers[name] = {"server_url": CONN["server_url"],
                         "model": CONN.get("model") or ""}
    CONN["servers"] = servers
    CONN["backend"] = name
    CONN["conn_mode"] = _effective_conn_mode(None, name)
    spec = backend_spec(name)
    pair = servers.get(name) or {}
    url = normalise_base(pair.get("server_url")) or spec["default_base"]
    CONN["server_url"] = url
    # A model carried over from the other backend is worse than none: it is a
    # name that server has never heard of, and the failure reads as "the server
    # is down" rather than "that model is not loaded here".
    CONN["model"] = str(pair.get("model") or "").strip()
    CONN["api_key_ref"] = str(pair.get("api_key_ref") or spec.get("default_api_key_ref") or "").strip()
    CONN["ctx_size"] = _server_ctx_size(name, clamp_max=(CONN["conn_mode"] == "spawn"))


def writers_in_use():
    """The backends that may sit on the card: the main one, and the Scribe's."""
    with job(""):
        main = backend_name(CONN.get("backend"))
    with job("scribe"):
        second = backend_name(CONN.get("backend"))
    return [main] if second == main else [main, second]


def _address(name):
    return (normalise_base((CONN.get("servers") or {}).get(name, {}).get("server_url"))
            or backend_spec(name)["default_base"])


def _other_at_same_address(name):
    """The other writer, when it is the one answering at the address they share.

    nInfer and basalt both default to :8080, so "something answers there" does
    not mean this writer runs.
    """
    for other in writers_in_use():
        if (other != name and _address(other) == _address(name)
                and find_server_pids(other) and not find_server_pids(name)):
            return other
    return ""


def make_room(name):
    """Two local writers do not fit on one card either. -> "" or why it is taken."""
    for other in writers_in_use():
        if other == name or not shares_this_gpu(_address(other)) or not shares_this_gpu(_address(name)):
            continue
        spec = backend_spec(other)
        if not spec.get("local_vram", True) or not backend_spec(name).get("local_vram", True):
            continue
        if can_start(other) and find_server_pids(other):
            if _effective_conn_mode(None, other) == "attach":
                return (f"{spec['label']} is using the graphics card, and you run it yourself. Close it, "
                        f"or pick \"HTC runs it\" for it in Assistant > Setup.")
            stop_process(other)
            print(f"[{TAG}] {spec['label']} sleeps while {backend_spec(name)['label']} works", flush=True)
        elif spec.get("evictable", True) and not can_start(other):
            with job("" if other == writers_in_use()[0] else "scribe"):
                n, note = _run_coro(lambda: unload_all(CONN.get("server_url"), CONN.get("model") or ""))
            if n:
                print(f"[{TAG}] {spec['label']} sleeps while {backend_spec(name)['label']} works", flush=True)
            elif "busy" in note:
                return f"{spec['label']} is answering something else right now. Try again when it is done."
    return ""


def _merge_servers(current, patch, clamp_max=True):
    """Merge a `servers` patch one backend at a time.

    Only the keys the panel actually sends are touched, and a BLANK string is a
    deliberate clear rather than "no change" -- the path fields post their real
    contents on blur, including empty, because clearing a path is a thing a user
    does on purpose when they go back to the search order.
    """
    if not isinstance(patch, dict):
        return current if isinstance(current, dict) else {}
    out = dict(current) if isinstance(current, dict) else {}
    for name, entry in patch.items():
        if not isinstance(entry, dict):
            continue
        keep = dict(out.get(name) or {})
        keep.pop("api_key", None)
        entry_clamp = False if str(entry.get("conn_mode") or "").strip().lower() == "attach" else clamp_max
        for k, v in entry.items():
            if k == "api_key":
                continue
            if k == "ctx_size":
                keep[k] = normalize_ctx_size(v, DEFAULT_CTX_SIZE, clamp_max=entry_clamp)
            elif isinstance(v, str):
                keep[k] = v.strip()
            else:
                keep[k] = v
        out[name] = keep
    return out


def save_conn(patch):
    """Merge and persist. Blank strings are SKIPPED, not stored.

    Plaintext `api_key` fields are stripped and never persisted; store `api_key_ref`
    (`env:VAR_NAME`) instead.
    """
    patch = dict(patch) if isinstance(patch, dict) else {}
    patch.pop("api_key", None)
    if _JOB.get():
        # The Scribe's own settings panel: "backend" there means its writer, and
        # an address or model belongs to that writer, not to the main one.
        pick = backend_name(patch.pop("backend")) if patch.get("backend") else ""
        with job(""):
            if pick:
                CONN["scribe_backend"] = "" if pick == backend_name(CONN.get("backend")) else pick
        own = CONN._own()
        if own:
            mine = {k: patch.pop(k) for k in ("server_url", "model", "ctx_size", "conn_mode", "api_key_ref") if k in patch}
            mine = {k: v for k, v in mine.items() if str(v or "").strip() or k == "model"}
            if "server_url" in mine:
                mine["server_url"] = normalise_base(mine["server_url"])
            servers = dict(CONN["servers"])
            servers[own["backend"]] = {**(servers.get(own["backend"]) or {}), **mine,
                                       **((patch.pop("servers", None) or {}).get(own["backend"]) or {})}
            CONN["servers"] = servers
        with job(""):
            out = save_conn(patch)
        return {**out, **CONN._own(), "backend_label": backend_spec(CONN.get("backend"))["label"]}

    prev_name = backend_name(CONN.get("backend"))
    prev_url = normalise_base(CONN.get("server_url"))
    prev_model = str(CONN.get("model") or "").strip()
    prev_key_ref = str(CONN.get("api_key_ref") or "").strip()
    prev_clamp = (_effective_conn_mode(None, prev_name) == "spawn")
    prev_ctx = _server_ctx_size(prev_name, clamp_max=prev_clamp)

    next_name = backend_name(patch["backend"]) if "backend" in patch else prev_name
    eff_mode = _effective_conn_mode(patch.get("conn_mode"), next_name)
    clamp_max = (eff_mode == "spawn")
    servers = CONN.get("servers") if isinstance(CONN.get("servers"), dict) else {}

    for k in _CONN_KEYS:
        if k not in patch:
            continue
        v = patch[k]
        if isinstance(v, str) and not v.strip() and k not in ("model", "api_key_ref", "scribe_backend"):
            continue
        if k == "backend":
            v = backend_name(v)
        elif k == "scribe_backend":
            v = str(v or "") if v in BACKENDS else ""
        elif k == "conn_mode":
            v = eff_mode
        elif k == "api_key_ref":
            v = str(v or "").strip()
        elif k == "servers":
            v = _merge_servers(CONN["servers"], v, clamp_max=clamp_max)
        elif k == "server_url":
            v = normalise_base(v)
            if not v:
                continue
        elif k == "ctx_size":
            v = normalize_ctx_size(v, DEFAULT_CTX_SIZE, clamp_max=clamp_max)
        elif k == "temperature":
            try:
                v = max(0.0, min(2.0, float(v)))
            except (TypeError, ValueError):
                continue
        elif k in ("keep_warm", "unload_on_run", "wake_after_run"):
            v = bool(v)
        elif k == "vram_settle_s":
            try:
                # Capped: this blocks a render, and a settle long enough to
                # look like a hang is worse than an OOM you can read.
                v = max(0.0, min(60.0, float(v)))
            except (TypeError, ValueError):
                continue
        CONN[k] = v
        # D1h: `servers` is also read from the LOCAL `servers` dict further
        # down -- by the backend switch, to bank the outgoing pair and restore
        # the incoming one. So the merge has to land there too, or a saved path
        # is written to CONN, read back from `servers`, and found missing. The
        # first version of this did exactly that: 41 green checks and nothing
        # round-tripped.
        if k == "servers":
            servers.clear()
            servers.update(v if isinstance(v, dict) else {})

    # A switch that carries NO address or model of its own must land on the pair
    # already banked for the backend being switched TO -- otherwise "ninfer"
    # arrives with lmstudio's :1234, and the writer then reports no server at
    # the one address that was working all along.
    #
    # "carries nothing of its own" is about THIS call, not about the state on
    # screen. The panel's real sequence is: type the nInfer address and model
    # while the dropdown still says LM Studio, then pick nInfer -- two saves,
    # and the second carries only the backend. Reading that as "no address was
    # given" replaced what the user had just typed with nInfer's empty banked
    # entry, so the model came back blank.
    name = backend_name(CONN.get("backend"))
    spec = backend_spec(name)
    if patch.get("conn_mode") and can_start(name):
        servers[name] = dict(servers.get(name) or {}, conn_mode=eff_mode)
        CONN["servers"] = servers
    eff_mode = _effective_conn_mode(None, name)
    clamp_max = (eff_mode == "spawn")
    switched = "backend" in patch and name != prev_name
    if switched:
        servers[prev_name] = dict(servers.get(prev_name) or {}, **{
            "server_url": prev_url, "model": prev_model,
            "ctx_size": prev_ctx, "api_key_ref": prev_key_ref})
        servers[prev_name].pop("api_key", None)
    if switched and not normalise_base(patch.get("server_url")) \
            and not str(patch.get("model") or "").strip():
        banked = servers.get(name) or {}
        CONN["server_url"] = (normalise_base(banked.get("server_url"))
                              or spec["default_base"])
        CONN["model"] = str(banked.get("model") or "").strip()
        if "ctx_size" not in patch:
            CONN["ctx_size"] = normalize_ctx_size(banked.get("ctx_size"), DEFAULT_CTX_SIZE, clamp_max=clamp_max)
        if "api_key_ref" not in patch:
            CONN["api_key_ref"] = str(banked.get("api_key_ref") or spec.get("default_api_key_ref") or "").strip()

    # Mirror the active backend's pair onto the flat keys, and remember it under
    # its own name, so each backend keeps its own address, model, and key ref.
    url = normalise_base(CONN.get("server_url")) or spec["default_base"]
    model = str(CONN.get("model") or "").strip()
    key_ref = str(CONN.get("api_key_ref") or "").strip()
    srv_patch_ctx = (
        (patch.get("servers") or {}).get(name, {}).get("ctx_size")
        if isinstance(patch.get("servers"), dict) and isinstance((patch.get("servers") or {}).get(name), dict)
        else None
    )
    if "ctx_size" in patch and srv_patch_ctx is None:
        ctx = normalize_ctx_size(CONN.get("ctx_size"), DEFAULT_CTX_SIZE, clamp_max=clamp_max)
    else:
        ctx = _server_ctx_size(name, clamp_max=clamp_max)
    pair_update = {"server_url": url, "model": model, "ctx_size": ctx, "api_key_ref": key_ref}
    if not switched:
        servers[prev_name] = dict(servers.get(prev_name) or {}, **pair_update)
        servers[prev_name].pop("api_key", None)
    else:
        servers[name] = dict(servers.get(name) or {}, **pair_update)
        servers[name].pop("api_key", None)
    CONN["servers"] = servers
    CONN["backend"] = name
    CONN["conn_mode"] = eff_mode
    CONN["server_url"] = url
    CONN["model"] = model
    CONN["api_key_ref"] = key_ref
    CONN["ctx_size"] = ctx

    out = dict(CONN)
    # The panel needs to draw the right editor: the model box is optional on
    # LM Studio and required on nInfer, and a UI that cannot be told that shows
    # a red field on a backend where empty is the normal state.
    out["backend_label"] = spec["label"]
    out["model_optional"] = bool(spec["model_optional"])
    out["api_format"] = spec.get("api_format", "openai")
    out["local_vram"] = bool(spec.get("local_vram", True))
    out["evictable"] = bool(spec.get("evictable", True))
    out["attach_only"] = bool(spec.get("attach_only", False))
    out["backends"] = [{
        "id": k,
        "label": v["label"],
        "default_base": v["default_base"],
        "attach_only": bool(v.get("attach_only", False)),
        "local_vram": bool(v.get("local_vram", True)),
        "evictable": bool(v.get("evictable", True)),
        "api_format": v.get("api_format", "openai"),
        "key_set": bool(resolve_api_key(key_ref_for(k))),
        "program": can_start(k),
    } for k, v in BACKENDS.items()]
    # Whether it reached disk is the caller's business. A read-only or
    # root-owned custom_nodes -- a system-wide ComfyUI, any container image --
    # used to fail here, print to a console nobody was reading, and answer the
    # panel `ok: true`. The settings still work for this session, because CONN
    # is a live module global; they just do not survive a restart. Those are
    # different sentences and the user is entitled to the right one.
    out["saved"], out["save_error"] = True, ""
    try:
        with open(_conn_path(), "w", encoding="utf-8") as fh:
            json.dump(CONN, fh, indent=2)
    except OSError as exc:
        print(f"[{TAG}] could not save {CONN_FILE}: {exc}", flush=True)
        out["saved"], out["save_error"] = False, str(exc)
    return out


def _start_hint():
    """Where to press, for the backend that is actually selected.

    "Developer tab -> Start Server" is an instruction about a window this panel
    does not own and nInfer does not have. For nInfer the only Start button that
    works is in this panel, so saying anything else sends the person to look for
    a tab that does not exist.
    """
    n = backend_name(CONN.get("backend"))
    if n == "ninfer":
        return "Press Start writer in this panel."
    return "Start your local server (LM Studio, llama-server, Ollama, KoboldCpp, vLLM) and load a model."


# Windows socket errors that all mean the same thing to the person at the
# keyboard: the connection was cut rather than refused. 64 and 10054 are
# WSAENETDOWN / "connection reset by peer"; 10053 is WSAECONNABORTED. On a
# local server the usual cause is not a network at all -- the backend accepted
# the socket and dropped it while a 27B was still being loaded, which is
# exactly what happens when a plan is sent seconds after Start.
_RESET_ERRNOS = frozenset({64, 10053, 10054, 1041})

# Last thing the model-list fetch said, so the panel polling a server that is
# not started does not fill the console with the same sentence on every tick.
_MODEL_LIST_NOTE = {"key": None}


def _dropped_connection(exc):
    """A readable sentence for a severed connection, or None."""
    if isinstance(exc, (ConnectionResetError, ConnectionAbortedError,
                        BrokenPipeError)):
        return True
    win = getattr(exc, "winerror", None)
    if win is None:
        win = getattr(getattr(exc, "os_error", None), "winerror", None)
    if win in _RESET_ERRNOS:
        return True
    # aiohttp wraps the real error one or two layers down.
    for name in ("__cause__", "__context__"):
        inner = getattr(exc, name, None)
        if inner is not None and inner is not exc:
            if isinstance(inner, (ConnectionResetError, ConnectionAbortedError,
                                  BrokenPipeError)):
                return True
            if getattr(inner, "winerror", None) in _RESET_ERRNOS:
                return True
            if _dropped_connection(inner):
                return True
    return False


# Servers that have already refused `response_format`, keyed by address.
#
# This is not a per-model or per-version setting, it is a property of whatever
# is listening on that port, and it was costing a whole generation to discover
# every time. The repair loop dropped the schema and re-posted the identical
# prompt, so the cost of one propose on a backend without structured output
# was the failed attempt PLUS the real one:
#
#   [INFO] Prompt executed in 568.09 seconds
#   [HandTieClips] server rejected structured output; retrying without it
#
# Nine and a half minutes thrown away to learn something that was still true
# on the next click. The finding is remembered for the session instead, so
# only the first generate pays it.
_NO_STRUCTURED = set()


def structured_supported():
    """Whether this address has accepted `response_format` before.

    Unknown addresses are assumed to support it, because that is the common
    case and guessing wrong in this direction only costs the same one retry we
    already had.
    """
    return _active_base() not in _NO_STRUCTURED


def _restore_no_structured():
    """Reload the learned per-server capabilities from the settings file.

    In memory only was not enough. The cost of being wrong is a whole wasted
    generation -- 568 s on the machine that reported it -- and ComfyUI is
    restarted for all sorts of reasons that have nothing to do with the
    writer. Making the person restart a second time, having already restarted
    once to get the fix, is a poor trade for a 60-byte flag.

    So it is banked beside the other per-server settings, in the same file
    that is already explicitly machine-local and never travels with a shared
    workflow. Keyed by the same address it was learned against.
    """
    for name, entry in (CONN.get("servers") or {}).items():
        if not isinstance(entry, dict):
            continue
        # The stored value is the ADDRESS that refused, not a bare true. The
        # flag lives on a backend entry and the entry's address is editable:
        # a boolean would follow the server to the port it was just moved to,
        # which was never asked and may well support structured output. So the
        # flag only applies while the entry still points at the address it was
        # learned against.
        banked = entry.get("no_structured")
        if not banked or not isinstance(banked, str):
            continue
        addr = normalise_base(entry.get("server_url")
                              or backend_spec(name)["default_base"])
        if addr and addr == normalise_base(banked):
            _NO_STRUCTURED.add(addr)


def _remember_no_structured():
    """Bank the refusal for this address, in memory and on disk."""
    addr = _active_base()
    if not addr:
        return
    if addr in _NO_STRUCTURED:
        return
    _NO_STRUCTURED.add(addr)
    try:
        n = backend_name(CONN.get("backend"))
        servers = CONN.get("servers")
        if not isinstance(servers, dict):
            servers = {}
        entry = dict(servers.get(n) or {})
        # The address goes IN the flag. See _restore_no_structured: the entry
        # is editable and a bare boolean would follow the server to a port it
        # was never tested on.
        entry["no_structured"] = addr
        servers[n] = entry
        CONN["servers"] = servers
        save_conn({})
        print(f"[{TAG}] {addr} does not accept structured output; banked in "
              f"{CONN_FILE}. It will not be offered again.", flush=True)
    except Exception as exc:
        # A settings file we could not write is not worth failing a generate
        # over -- the in-memory set already does the real work.
        print(f"[{TAG}] could not bank the structured-output finding: {exc}",
              flush=True)


def _active_base():
    n = backend_name(CONN.get("backend"))
    base = normalise_base(
        (CONN.get("servers") or {}).get(n, {}).get("server_url")
        or backend_spec(n)["default_base"])
    return base


def normalise_base(url):
    """Store the server root or versioned API prefix, never a trailing slash.

    Strips bare `/v1` at host root for parity with `htc_llm.json`, while
    preserving multi-segment versioned paths such as `/v1beta/openai` or
    `/api/v1` so Gemini/OpenRouter endpoints are never mangled.
    """
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    if "://" not in url:
        url = "http://" + url
    parsed = urllib.parse.urlparse(url)
    if parsed.path.rstrip("/") == "/v1":
        url = urllib.parse.urlunparse(parsed._replace(path="")).rstrip("/")
    return url


def _endpoint_url(base_url, path):
    """Join `base_url` with an API endpoint path without doubly appending `/v1`."""
    base = normalise_base(base_url)
    if not base:
        return ""
    p = "/" + str(path or "").lstrip("/")
    if p.startswith("/v1/"):
        p = p[3:]
    parsed_path = (urllib.parse.urlparse(base).path or "").rstrip("/")
    has_version = any(
        parsed_path == seg or parsed_path.endswith(seg)
        for seg in ("/v1", "/v2", "/v1beta", "/v1beta/openai", "/api/v1", "/openai")
    ) or bool(re.search(r"/v\d+(?:beta|alpha)?(?:/openai)?$", parsed_path))
    if has_version:
        return base.rstrip("/") + p
    return base.rstrip("/") + "/v1" + p


async def _post(session, url, body, timeout, headers=None):
    """POST JSON, return the decoded object. Raises LLMError, never aiohttp's."""
    import aiohttp

    try:
        async with session.post(
            url, json=body, headers=headers or None,
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as resp:
            text = await resp.text()
            if resp.status >= 400:
                # "Model unloaded" is the single most likely 400 here and the
                # raw text does not say what to do about it: LM Studio lists
                # every INSTALLED model over /v1/models, so a model can be
                # picked, saved, and still not be in memory when it is called.
                if "unloaded" in text.lower() or "not loaded" in text.lower():
                    raise LLMError(
                        f"that model is not loaded. Load it in {active_label()} "
                        "(or turn on Just-In-Time model loading in the "
                        "Developer tab), then try again.")
                # Otherwise the body is where servers explain a rejected
                # `response_format` or an unknown model, so it is worth more
                # than the status code.
                raise LLMError(
                    f"server returned HTTP {resp.status}: {text[:400].strip()}")
            try:
                parsed = json.loads(text)
            except ValueError as exc:
                raise LLMError(
                    f"server replied with something that is not JSON "
                    f"({exc}): {text[:200].strip()}") from exc
            if not isinstance(parsed, dict):
                raise LLMError(
                    f"server returned {type(parsed).__name__} instead of a JSON object: "
                    f"{str(parsed)[:200].strip()}")
            return parsed
    except LLMError:
        raise
    except aiohttp.ClientConnectorError as exc:
        raise LLMError(
            f"no server at {url.rsplit('/v1', 1)[0]} -- is {active_label()}'s server "
            f"started? {_start_hint()}") from exc
    except Exception as exc:  # timeout, DNS, reset connection
        # `request failed: [WinError 64] The specified network name is no longer
        # available` is what the panel showed for a plain send-while-loading.
        # Every word of it is the socket layer talking to itself; none of it
        # tells the person that the fix is to wait for the model.
        if _dropped_connection(exc):
            # It used to say "probably still loading the model -- wait until
            # the status line says a model is loaded". That was wrong twice
            # over, and both times it cost someone a minute: nInfer loads a
            # 27B in SEVEN SECONDS, and this panel cannot report load state at
            # all on a backend that returns no `state` field on /v1/models.
            # So it named a cause it had no evidence for and pointed at a
            # status line that does not exist.
            #
            # What is actually known is that the socket went away mid-request.
            # That is usually transient and a retry is the right move, and if
            # it is not transient the reason is in the SERVER's own log at the
            # moment it dropped -- which is where the evidence lives. Saying so
            # costs nothing and stops this being the place people look twice.
            raise LLMError(
                f"{active_label()} closed the connection before it answered. "
                f"That is usually transient -- send it again. If it happens "
                f"every time, the reason is in that server's own log at the "
                f"moment it dropped; nothing on this side can see why the "
                f"connection went away. ({exc})") from exc
        raise LLMError(f"request failed: {exc}") from exc


async def models(base_url, *, backend_id=None):
    """Model ids the server offers, each flagged with whether it is LOADED.

    Returns `[]` rather than raising. A missing model list must never block the
    settings panel -- the user needs it open to fix the URL that is the reason
    the list is empty.
    """
    import aiohttp

    base = normalise_base(base_url)
    if not base:
        return []
    if not await _somebody_home(base):
        return []
    spec = backend_spec(backend_id or CONN.get("backend"))
    hdrs = _auth_headers(backend_id=backend_id, base_url=base)

    async def _get(session, url, timeout=LIST_TIMEOUT):
        async with session.get(
            url, headers=hdrs or None, timeout=aiohttp.ClientTimeout(total=timeout),
        ) as resp:
            if resp.status >= 400:
                return None
            return json.loads(await resp.text())

    try:
        async with aiohttp.ClientSession() as session:
            native = None
            if shares_this_gpu(base) and spec.get("local_vram", True):
                try:
                    native = await _get(session, base.rstrip("/") + "/api/v0/models")
                except Exception:
                    native = None
            if native is None:
                _CTX_NO_NATIVE.add(base)
            if native is not None:
                rows = native.get("data") if isinstance(native, dict) else native
                out = []
                for m in (rows or []):
                    mid = (m or {}).get("id")
                    if not mid:
                        continue
                    # Embeddings cannot answer a chat completion; offering one
                    # is offering a guaranteed failure.
                    if str((m or {}).get("type") or "") == "embeddings":
                        continue
                    out.append({"id": str(mid),
                                "loaded": str((m or {}).get("state") or "")
                                == "loaded"})
                    _lc = (m or {}).get("loaded_context_length")
                    if isinstance(_lc, (int, float)) and _lc > 0:
                        _CTX_LOADED[(base, str(mid))] = int(_lc)
                if out:
                    # Loaded first, then alphabetical: the one that will work
                    # without a wait should be the one the eye lands on.
                    return sorted(out, key=lambda r: (not r["loaded"], r["id"]))

            data = await _get(session, _endpoint_url(base, "/models")
                              + ("?limit=100" if _api_format_for(backend_id=backend_id) == "anthropic" else ""))
            if not data:
                return []
            state = None
            if _is_basalt():
                health = await _get(session, base + "/health")
                if isinstance(health, dict) and isinstance(health.get("loaded"), bool):
                    state = health["loaded"]
    except Exception as exc:
        # Nothing listening is the normal state of this pack before Start, and
        # the panel calls this route on mount. It printed
        #
        #   [HandTieClips] model list from http://127.0.0.1:8080 failed:
        #   Cannot connect to host ... The remote computer refused the connection
        #
        # twice per page load, in the same red as a real fault, immediately
        # above `started nInfer` -- so the one line that said the server had
        # come up was sandwiched between two lines saying it had not. The
        # refusal is expected, the panel already answers it with `online: false`
        # and "Press Start writer below", and it is said once per address
        # rather than on every poll.
        refused = isinstance(exc, aiohttp.ClientConnectorError) or "refused" in str(exc).lower()
        note = f"no server listening at {base}" if refused else f"model list from {base} failed: {exc}"
        key = (base, bool(refused))
        if _MODEL_LIST_NOTE.get("key") != key:
            _MODEL_LIST_NOTE["key"] = key
            print(f"[{TAG}] {note}", flush=True)
        return []

    seen = []
    for row in (data.get("data") or []):
        mid = (row or {}).get("id")
        if mid:
            # No state information on this route, so nothing is claimed.
            seen.append({"id": str(mid), "loaded": state})
    return sorted(seen, key=lambda r: r["id"])


async def _probe_json(session, url, timeout=0.6):
    import aiohttp
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
            txt = await resp.text()
            try:
                data = json.loads(txt)
            except Exception:
                data = None
            return resp.status, data, txt
    except Exception:
        return 0, None, ""


async def scan_local_ports_async(timeout=0.6):
    """Concurrently probe known local LLM ports with shared-port disambiguation.

    Probes 8080 (basalt/ninfer/unsloth), 1234 (lmstudio), 8000 (unsloth/vllm),
    11434 (ollama), and 30000 (vllm/sglang) with a 0.6s per-port timeout.
    """
    import asyncio
    import aiohttp

    targets = [
        (8080, "ninfer", "nInfer / basalt"),
        (8081, "unsloth", "llama.cpp"),
        (1234, "lmstudio", "LM Studio"),
        (8000, "unsloth", "Unsloth / vLLM"),
        (11434, "ollama", "Ollama"),
        (30000, "vllm", "vLLM / SGLang"),
    ]

    async def _probe_one(session, port, default_id, default_name):
        base = f"http://127.0.0.1:{port}"
        st, data, _ = await _probe_json(session, f"{base}/v1/models", timeout=timeout)
        rows = (data.get("data") or []) if isinstance(data, dict) else []
        model_ids = [str(r.get("id") or "") for r in rows if isinstance(r, dict) and r.get("id")]
        owned = " ".join(str(r.get("owned_by") or "") for r in rows if isinstance(r, dict)).lower()
        joined_ids = " ".join(model_ids).lower()

        up = 200 <= st < 300
        bid = default_id
        name = default_name
        caps = ["openai"]

        if not up and port == 11434:
            ost, odata, _ = await _probe_json(session, f"{base}/api/tags", timeout=timeout)
            if 200 <= ost < 300:
                up = True
                orows = (odata.get("models") or []) if isinstance(odata, dict) else []
                model_ids = [str(r.get("name") or r.get("model") or "") for r in orows if isinstance(r, dict)]
                model_ids = [m for m in model_ids if m]
                caps.append("ollama_keep_alive")

        if up and port in (8080, 8081):
            # Disambiguate basalt vs ninfer vs unsloth/llama.cpp on :8080.
            is_basalt = any(k in joined_ids or k in owned for k in (".basalt", "basalt", "nvfp4"))
            if not is_basalt:
                hst, hdata, htxt = await _probe_json(session, f"{base}/health", timeout=timeout)
                if 200 <= hst < 300 and ("basalt" in htxt.lower() or (isinstance(hdata, dict) and "basalt" in str(hdata).lower())):
                    is_basalt = True
            if not is_basalt:
                ust, _, _ = await _probe_json(session, f"{base}/v1/unload", timeout=timeout)
                if ust in (200, 405, 409):
                    is_basalt = True
            if is_basalt and ".ninfer" not in joined_ids:
                bid = "basalt" if port == 8080 else "basalt_own"
                name = "basalt"
                caps.append("evictable:/v1/unload")
            elif "llamacpp" in owned or "unsloth" in owned or "gguf" in joined_ids:
                bid = "unsloth"
                name = "Unsloth / llama.cpp"
            else:
                bid = "ninfer"
                name = "nInfer"

        elif up and port == 8000:
            # Disambiguate vLLM vs Unsloth/llama.cpp on :8000.
            is_vllm = "vllm" in owned or "vllm" in joined_ids
            if not is_vllm:
                vst, vdata, vtxt = await _probe_json(session, f"{base}/version", timeout=timeout)
                if 200 <= vst < 300 and ("vllm" in vtxt.lower() or (isinstance(vdata, dict) and "version" in vdata)):
                    is_vllm = True
            if is_vllm:
                bid = "vllm"
                name = "vLLM"
            else:
                bid = "unsloth"
                name = "Unsloth / llama.cpp"

        elif up and port == 1234:
            bid = "lmstudio"
            name = "LM Studio"
            caps.append("evictable:lmstudio")

        elif up and port == 11434:
            bid = "ollama"
            name = "Ollama"
            if "ollama_keep_alive" not in caps:
                caps.append("ollama_keep_alive")

        elif up and port == 30000:
            bid = "vllm"
            name = "vLLM / SGLang"

        return {
            "id": bid,
            "name": name,
            "port": port,
            "up": bool(up),
            "model": model_ids[0] if model_ids else "",
            "models": model_ids,
            "caps": caps,
            "base_url": base,
        }

    async with aiohttp.ClientSession() as session:
        results = await asyncio.gather(
            *(_probe_one(session, p, bid, lbl) for p, bid, lbl in targets),
            return_exceptions=True,
        )
    out = []
    for res in results:
        if isinstance(res, dict):
            out.append(res)
    out.sort(key=lambda r: (not r["up"], r["port"]))
    return out


# What a hosted API turned out not to accept, per (address, model): learned from
# its own 400 and not sent again this session.
_REFUSED = {}
_MAYBE_REFUSED = ("temperature", "max_completion_tokens", "max_tokens", "strict")


def _cloud_body(model, messages, *, schema, temperature, max_tokens):
    """A request for a hosted OpenAI-style API: standard fields only.

    The thinking switches and `top_p` in `_chat_body` are for local servers. A
    hosted API answers a field it does not know with HTTP 400, so none of them
    may be sent. Which of the standard ones a given model takes still differs
    (reasoning models refuse `temperature`, older routes want `max_tokens`), and
    that is learned from the refusal: see `_learn_refusal`.
    """
    gone = _REFUSED.get((_active_base(), str(model or "")), set())
    body = {"model": model, "messages": messages, "stream": False}
    if "temperature" not in gone:
        body["temperature"] = float(temperature)
    # Reasoning is billed against this cap too, so a tight one returns nothing.
    room = max(int(max_tokens), CLOUD_MIN_TOKENS)
    if "max_completion_tokens" not in gone:
        body["max_completion_tokens"] = room
    elif "max_tokens" not in gone:
        body["max_tokens"] = room
    if schema is not None and structured_supported():
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "hand_tie_clips_plan", "schema": schema},
        }
    return body


CLOUD_MIN_TOKENS = 16000


def _learn_refusal(model, body, note):
    """True when the 400 names a field we can leave out: rebuild and resend."""
    low = str(note or "").lower()
    if "http 400" not in low and "http 422" not in low:
        return False
    gone = _REFUSED.setdefault((_active_base(), str(model or "")), set())
    for k in _MAYBE_REFUSED:
        if k in body and k not in gone and re.search(rf"\b{k}\b", low):
            gone.add(k)
            return True
    return False


async def _post_chat(session, url, make, model, timeout, headers):
    """POST `make()`, leaving out a field the server refuses by name."""
    for _ in range(len(_MAYBE_REFUSED)):
        body = make()
        try:
            return await _post(session, url, body, timeout, headers=headers)
        except LLMError as exc:
            if not _learn_refusal(model, body, exc):
                raise
    return await _post(session, url, make(), timeout, headers=headers)


def _chat_body(model, messages, *, schema, temperature, max_tokens):
    if not backend_spec(CONN.get("backend")).get("local_vram", True) \
            and not shares_this_gpu(_active_base()):
        return _cloud_body(model, messages, schema=schema, temperature=temperature,
                           max_tokens=max_tokens)
    body = {
        "model": model,
        "messages": messages,
        "temperature": float(temperature),
        "top_p": 0.95,
        "max_tokens": int(max_tokens),
        "stream": False,
        # Kill think-mode. A reasoning model otherwise puts the plan in
        # `reasoning_content` and returns an EMPTY `content`, which reads as
        # "the model said nothing" rather than "the switch was ignored".
        "enable_thinking": False,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    # Deliberately no `ttl`. PromptMasterLD sent `"ttl": 30` once and LM Studio
    # unloaded a 26B model ~30s after the prompt finished, while its panel still
    # reported the writer warm. Lifetime is this pack's to manage, on the
    # explicit unload below.
    if _is_basalt():
        # basalt serves ONE pack and answers an unknown name (or "") with an
        # unknown-model error; a request with no model goes to that pack. So a
        # stale name from an earlier pack can never break the writer.
        body.pop("model", None)
    if schema is not None and structured_supported():
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "hand_tie_clips_plan", "strict": True,
                            "schema": schema},
        }
    return body


def _content(data, max_tokens=None):
    """Pull the reply text out, and say something useful when there isn't one.

    Three different failures produce an empty `content`, and telling a user the
    wrong one sends them to the wrong setting:

      * `finish_reason == "length"` -- the budget ran out. On a reasoning model
        that usually means thinking ate all of it. Raise max_tokens.
      * finished cleanly with reasoning and no content -- the thinking switches
        were genuinely ignored. Retry with `/no_think`, then give up on it.
      * nothing at all -- the server is answering, but with nothing.
    """
    if not isinstance(data, dict):
        raise LLMError(f"unexpected server response type ({type(data).__name__})")
    choices = data.get("choices") or []
    if not choices or not isinstance(choices, list):
        raise LLMError("the server returned no choices")
    choice = choices[0] if isinstance(choices[0], dict) else {}
    msg = choice.get("message") if isinstance(choice.get("message"), dict) else {}
    text = str(msg.get("content") or "").strip()

    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    detail = usage.get("completion_tokens_details") if isinstance(usage.get("completion_tokens_details"), dict) else {}
    reasoned = detail.get("reasoning_tokens") or 0
    reasoning = str(msg.get("reasoning_content") or msg.get("reasoning") or "")

    # Checked BEFORE the text is handed back, because the expensive case is a
    # reply that is truncated but not empty: half a JSON object parses as no
    # JSON, and the repair loop then spends every remaining attempt telling a
    # model with no room to answer that its formatting is wrong. Three
    # attempts, three identical truncations, and an error naming the wrong
    # cause. Better to stop on the first one and report the real number.
    if choice.get("finish_reason") == "length":
        raise LLMError(_cut_off(usage, reasoned, max_tokens))
    if text:
        return text
    if reasoning.strip():
        raise LLMError("__REASONING_ONLY__")
    raise LLMError("the server returned an empty reply")


def _cut_off(usage, reasoned, max_tokens):
    """Say which budget ran out, ours or the server's, and what to set.

    `max_tokens` is what this pack asked for; `prompt_tokens` is what the turn
    cost. A completion that stopped near our own ceiling means the plan really
    is that long. Otherwise the context window is full, and the useful number
    is not "raise it" but the size that would actually fit -- measured here
    rather than left for the reader to work out.
    """
    used = int(usage.get("completion_tokens") or 0)
    prompt = int(usage.get("prompt_tokens") or 0)
    tail = (f" -- {reasoned} of them went to the model's own reasoning, which "
            f"must be turned off in {active_label()}" if reasoned else "")

    if max_tokens and used >= int(max_tokens) * 0.95:
        return (f"the reply hit the {int(max_tokens)}-token ceiling this pack "
                f"asks for{tail}. The plan is longer than the writer expects; "
                f"try fewer hops.")

    if prompt:
        want = 1 << max(14, (prompt * 2 + 4096 - 1).bit_length())
        return (f"the reply was cut off after {used} token(s){tail}. The "
                f"prompt alone used {prompt}, so the model's context is full "
                f"and there is no room left to answer in. Raise the context "
                f"length in {active_label()} to at least {want} -- repair turns grow "
                f"the conversation, so the first attempt fitting is not "
                f"enough.")

    return (f"the reply was cut off after {used} token(s){tail}. Raise the "
            f"model's context length in {active_label()}.")


async def _take_the_card(base, model):
    """One card, one tenant. Raises when a render has it; puts the other writer to sleep."""
    import asyncio
    here = backend_name(CONN.get("backend"))
    # Loaded or not: right after Queue the model still reads as loaded while its
    # unload is on the way, and a request in that gap loaded it into the render.
    if render_blocks(here):
        raise RenderBusy(RENDER_BUSY)
    loop = asyncio.get_running_loop()
    if backend_spec(here).get("evictable", True) and backend_spec(here).get("local_vram", True):
        # LM Studio, Ollama and basalt load a model because a request named it.
        served = await models(base)
        state = next((m.get("loaded") for m in served if m.get("id") == model), None)
        cold = state is False or (state is None and (here in _ASLEEP or _LAST_WRITER[0] != here))
        if cold and CONN.get("unload_on_run", True) and shares_this_gpu(base):
            await loop.run_in_executor(None, free_comfy_vram_if_idle)
    if _LAST_WRITER[0] != here and len(writers_in_use()) > 1:
        taken = await loop.run_in_executor(None, make_room, here)
        if taken:
            raise LLMError(taken)
    _LAST_WRITER[0] = here
    _ASLEEP.discard(here)


# Answers under way: turn -> (task, backend). A render that is queued cuts the
# ones that use its card; the panel sends them again when the render is done.
ANSWERS = {}
_CUT = set()


async def stoppable(turn, coro):
    import asyncio
    if not turn:
        return await coro
    task = asyncio.ensure_future(coro)
    ANSWERS[turn] = (task, backend_name(CONN.get("backend")))
    try:
        return await task
    except asyncio.CancelledError:
        if turn in _CUT:
            raise RenderBusy(RENDER_BUSY) from None
        if task.cancelled():
            raise LLMError("Stopped.") from None
        task.cancel()
        raise
    finally:
        ANSWERS.pop(turn, None)
        _CUT.discard(turn)


def cut_answers(name):
    """A render is about to need the card this writer is answering on."""
    n = 0
    for turn, (task, backend) in list(ANSWERS.items()):
        if backend == name and not task.done():
            _CUT.add(turn)
            task.cancel()
            n += 1
    if n:
        print(f"[{TAG}] the writer stops for the render; the message is sent again afterwards", flush=True)
    return n


async def complete_stream(base_url, model, messages, *, schema=None,
                          temperature=0.35, max_tokens=MAX_TOKENS,
                          timeout=GEN_TIMEOUT, on_delta=None):
    """One chat completion, delivered as it arrives.

    `on_delta(text)` is called with each new piece of the reply, in order. The
    final string is still returned, so this is a drop-in for `complete` -- a
    caller that ignores the callback gets exactly what it got before.

    Why it exists: a 27B on a 32 GB card answers in 30 s or more, and a panel
    that shows nothing until the end reads as a hang rather than as work. It
    also makes a bad prompt visible early -- a model that starts writing a
    thinking preamble has already told you it is going to waste the turn.

    Falls back to the non-streaming path when the server will not stream (an
    older build answers the same request and simply returns one chunk), and
    when `on_delta` is None. `complete` stays the plain one on purpose: the
    repair loop reads whole replies and has no use for partial text.
    """
    if on_delta is None:
        return await complete(base_url, model, messages, schema=schema,
                              temperature=temperature, max_tokens=max_tokens,
                              timeout=timeout)
    import aiohttp
    import json as _json

    base = normalise_base(base_url)
    if not base:
        raise LLMError("no server URL is set -- open Settings in the panel")
    model = await _adopt_served_model(base, model)
    if not model:
        raise LLMError("no model is selected -- open Settings in the panel")
    await _take_the_card(base, model)
    if _api_format_for(base_url=base) == "anthropic":
        got = await complete(base_url, model, messages, schema=schema,
                             temperature=temperature, max_tokens=max_tokens,
                             timeout=timeout)
        on_delta(got)
        return got
    url = _endpoint_url(base, "/chat/completions")
    hdrs = _auth_headers(base_url=base)
    _fit = fit_error(messages, await known_context(base, model), model)
    if _fit:
        raise LLMError(_fit)

    body = dict(_chat_body(model, messages, schema=schema, temperature=temperature,
                           max_tokens=max_tokens), stream=True)
    async with aiohttp.ClientSession() as session:
        try:
            async with session.post(
                    url, json=body, headers=hdrs or None,
                    timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                if resp.status >= 400:
                    text = await resp.text()
                    note = f"server returned HTTP {resp.status}: {text[:400].strip()}"
                    if resp.status in (400, 422):
                        # Nothing has been shown yet, so the plain path can take
                        # over: it knows how to drop what was refused.
                        got = await complete(base_url, model, messages, schema=schema,
                                             temperature=temperature,
                                             max_tokens=max_tokens, timeout=timeout)
                        on_delta(got)
                        return got
                    raise LLMError(note)
                if "text/event-stream" not in (
                        resp.headers.get("Content-Type") or ""):
                    # The server ignored `stream` and answered in one piece.
                    data = _json.loads(await resp.text())
                    got = _content(data, max_tokens=max_tokens)
                    on_delta(got)
                    return got
                out = []
                # aiohttp's response content yields ARBITRARY chunks, not
                # lines. Treating each chunk as a whole SSE event is the
                # obvious thing to write and it is wrong: a server may split
                # anywhere, including inside the `data:` prefix or the middle
                # of the JSON, and a chunk that does not start with `data:` is
                # then silently dropped. A real reply arrives short by whatever
                # was lost, which reads as a truncated plan rather than as a
                # parser bug. Buffer to a newline and parse whole events.
                buf = b""
                async for raw in resp.content:
                    buf += raw
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        line = line.decode("utf-8", "replace").strip()
                        if not line or not line.startswith("data:"):
                            continue    # a comment, a blank line, a field name
                        payload = line[5:].strip()
                        if payload == "[DONE]":
                            buf = b""
                            break
                        if not payload:
                            continue
                        try:
                            obj = _json.loads(payload)
                        except Exception:
                            continue
                        for choice in (obj.get("choices") or []):
                            piece = ((choice.get("delta") or {}).get("content")
                                     or (choice.get("message") or {}).get("content"))
                            if piece:
                                out.append(piece)
                                on_delta(piece)
                    else:
                        continue
                    break
                # A last event with no trailing newline is still an event.
                tail = buf.decode("utf-8", "replace").strip()
                if tail.startswith("data:"):
                    payload = tail[5:].strip()
                    if payload and payload != "[DONE]":
                        try:
                            for choice in (_json.loads(payload).get("choices") or []):
                                piece = ((choice.get("delta") or {}).get("content")
                                         or (choice.get("message") or {}).get("content"))
                                if piece:
                                    out.append(piece)
                                    on_delta(piece)
                        except Exception:
                            pass
                text = "".join(out).strip()
                if not text:
                    raise LLMError("the reply streamed nothing")
                return text
        except aiohttp.ClientError as exc:
            raise LLMError(f"request failed: {exc}") from exc


def _to_anthropic_messages(messages):
    system_parts = []
    conv = []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user")
        content = m.get("content")
        if role == "system":
            if isinstance(content, str):
                system_parts.append(content)
            elif isinstance(content, list):
                system_parts.append("\n".join(str(p.get("text") or "") for p in content if isinstance(p, dict)))
            continue
        if isinstance(content, list):
            blocks = []
            for p in content:
                if not isinstance(p, dict):
                    continue
                if p.get("type") == "text":
                    blocks.append({"type": "text", "text": str(p.get("text") or "")})
                elif p.get("type") == "image_url":
                    u = str(((p.get("image_url") or {}).get("url")) or "")
                    if u.startswith("data:") and ";base64," in u:
                        head, b64 = u.split(";base64,", 1)
                        mt = head[5:] or "image/png"
                        blocks.append({"type": "image", "source": {"type": "base64", "media_type": mt, "data": b64}})
            conv.append({"role": "assistant" if role == "assistant" else "user", "content": blocks or [{"type": "text", "text": ""}]})
        else:
            conv.append({"role": "assistant" if role == "assistant" else "user", "content": str(content or "")})
    return "\n\n".join(s for s in system_parts if s), conv


# Keywords Claude's structured output refuses with a 400. They only narrow a
# value; the plan validator checks the same limits on the reply.
_ANTHROPIC_NO = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
                 "multipleOf", "minLength", "maxLength", "maxItems", "pattern",
                 "uniqueItems", "minProperties", "maxProperties", "nullable",
                 "$schema", "title", "default", "examples"}


def _anthropic_schema(node, names=False):
    """`schema` as Claude's structured output takes it. `names`: the keys of this
    dict are property names, not schema keywords."""
    if isinstance(node, list):
        return [_anthropic_schema(x) for x in node]
    if not isinstance(node, dict):
        return node
    if names:
        return {k: _anthropic_schema(v) for k, v in node.items()}
    out = {}
    for k, v in node.items():
        if k in _ANTHROPIC_NO or (k == "minItems" and v not in (0, 1)):
            continue
        if k in ("enum", "const", "required"):
            out[k] = v
        else:
            out[k] = _anthropic_schema(v, names=k in ("properties", "$defs", "definitions"))
    if out.get("type") == "object" or "properties" in out:
        out["additionalProperties"] = False
    return out


async def _anthropic_send(base, model, messages, *, max_tokens, timeout, schema=None):
    """One Claude request. No sampling fields: current models refuse them."""
    import aiohttp

    system, conv = _to_anthropic_messages(messages)
    # Thinking counts against max_tokens, so a small cap can return no text.
    body = {"model": model, "messages": conv,
            "max_tokens": max(int(max_tokens), CLOUD_MIN_TOKENS)}
    if system:
        body["system"] = system
    if schema is not None:
        body["output_config"] = {"format": {"type": "json_schema",
                                            "schema": _anthropic_schema(schema)}}
    async with aiohttp.ClientSession() as session:
        data = await _post(session, _endpoint_url(base, "/messages"), body, timeout,
                           headers=_auth_headers(base_url=base))
    stop = str((data or {}).get("stop_reason") or "")
    if stop == "refusal":
        why = ((data.get("stop_details") or {}).get("explanation") or "").strip()
        raise LLMError("Claude declined this request" + (f": {why}" if why else "."))
    if stop == "schema_enforcement_failed":
        raise LLMError("schema_enforcement_failed")
    if stop == "max_tokens":
        raise LLMError("the reply was cut off at the token limit. Ask for fewer hops at a time.")
    text = "\n".join(str(b.get("text") or "") for b in (data.get("content") or [])
                     if isinstance(b, dict) and b.get("type") == "text").strip()
    if not text:
        raise LLMError("the server returned an empty reply")
    return text


async def _anthropic_text(base, model, messages, *, schema, max_tokens, timeout):
    use = schema if structured_supported() else None
    try:
        return await _anthropic_send(base, model, messages, schema=use,
                                     max_tokens=max_tokens, timeout=timeout)
    except LLMError as exc:
        low = str(exc).lower()
        if use is None or not ("schema" in low or "output_config" in low):
            raise
        # The planner reads JSON out of plain text as well, so ask again bare.
        return await _anthropic_send(base, model, messages, max_tokens=max_tokens,
                                     timeout=timeout)


async def _adopt_served_model(base, model):
    """A server that serves exactly ONE model, and not the saved one, gets that
    one. nInfer serves a single artifact and 404s any other id
    (`model_not_found`), so swapping the .ninfer file left the writer asking
    for the old model forever (12-19: swift-1.5 saved, Muse Glimmer served).
    The adopted id is saved, so the Settings dropdown follows. Never switches
    between several served models: that choice stays the user's."""
    try:
        ids = [r["id"] for r in await models(base)]
    except Exception:
        return model
    if len(ids) == 1 and ids[0] != model:
        print(f"[{TAG}] writer: the server serves '{ids[0]}', not the saved "
              f"'{model or '(none)'}' -- using '{ids[0]}' and saving it", flush=True)
        try:
            save_conn({"model": ids[0]})
        except Exception:
            pass
        return ids[0]
    return model


async def complete(base_url, model, messages, *, schema=None,
                   temperature=0.35, max_tokens=MAX_TOKENS, timeout=GEN_TIMEOUT):
    """One chat completion. Returns the reply text.

    Retries once with `/no_think` appended to the last user turn when the reply
    comes back as reasoning only: some llama.cpp builds ignore both payload
    switches above, and Qwen's documented in-prompt escape is the only lever
    left. This matters more than it sounds -- the models this pack was tested
    against are reasoning models, so it is the likely first-contact failure.

    Falls back to an unconstrained request when the server rejects
    `response_format`, which older llama.cpp builds do with a 400.
    """
    import aiohttp

    base = normalise_base(base_url)
    if not base:
        raise LLMError("no server URL is set -- open Settings in the panel")
    model = await _adopt_served_model(base, model)
    if not model:
        raise LLMError("no model is selected -- open Settings in the panel")
    await _take_the_card(base, model)
    if _api_format_for(base_url=base) == "anthropic":
        return await _anthropic_text(base, model, messages, schema=schema,
                                     max_tokens=max_tokens, timeout=timeout)
    url = _endpoint_url(base, "/chat/completions")
    hdrs = _auth_headers(base_url=base)
    _fit = fit_error(messages, await known_context(base, model), model)
    if _fit:
        raise LLMError(_fit)

    async with aiohttp.ClientSession() as session:
        def send(msgs, sch):
            return _post_chat(session, url, lambda: _chat_body(
                model, msgs, schema=sch, temperature=temperature,
                max_tokens=max_tokens), model, timeout, hdrs)

        try:
            data = await send(messages, schema)
            return _content(data, max_tokens=max_tokens)
        except LLMError as first:
            note = str(first)

            if note == "__REASONING_ONLY__":
                nudged = _nudge_no_think(messages)
                print(f"[{TAG}] reply was reasoning only; retrying with "
                      f"/no_think", flush=True)
                data = await send(nudged, schema)
                try:
                    return _content(data, max_tokens=max_tokens)
                except LLMError as second:
                    if str(second) == "__REASONING_ONLY__":
                        raise LLMError(
                            "this model answers with reasoning only and ignores "
                            "both thinking switches. Turn reasoning off in LM "
                            "Studio, or pick a non-reasoning model.") from second
                    raise

            if schema is not None and "HTTP 4" in note:
                # Only remember it when the server actually named the thing it
                # did not like. "HTTP 4" on its own is not enough: a 404 for a
                # wrong path, a 401, or a 400 for a model that is not loaded all
                # land here, and any of those would permanently disable a
                # capability the server does have. Getting that wrong costs
                # every generate from then on a weaker JSON contract.
                blames_schema = any(k in note.lower() for k in (
                    "response_format", "json_schema", "schema",
                    "unsupported", "not supported", "unrecognized",
                    "extra inputs", "not permitted", "unknown field"))
                if blames_schema:
                    # Remember it BEFORE retrying. The retry is the expensive
                    # half and it will be identical next time; the whole point
                    # is that the second click starts without the schema. It
                    # is banked on disk as well, because "restart and pay it
                    # again" is a poor trade for a flag.
                    _remember_no_structured()
                    print(f"[{TAG}] server rejected structured output; "
                          f"retrying without it.", flush=True)
                data = await send(messages, None)
                return _content(data, max_tokens=max_tokens)

            raise


# -- Does the turn fit the model's context? ---------------------------------
#
# A turn longer than the loaded context does not always fail. LM Studio can be
# set to cut the middle of an over-long prompt and answer anyway, and a 16k model
# handed WRITE's ~12k-token system prompt plus a brief then writes a confident
# plan from a fragment of the rules. `_cut_off` explains an overflow AFTER the
# reply; this refuses BEFORE the call, when the context is known: nInfer's is the
# one this pack started it with, LM Studio reports `loaded_context_length` on
# `/api/v0/models`. Unknown servers are never refused.
#
# The estimate is deliberately LOW (4 characters a token, a modest figure per
# picture), so it refuses only a turn that clearly cannot fit with room to
# answer. A borderline turn still goes out, and `_cut_off` covers it.
FIT_CHARS_PER_TOKEN = 4
FIT_IMAGE_TOKENS = 512
FIT_REPLY_FLOOR = 1024
_CTX_LOADED = {}        # (base, model id) -> loaded context, from /api/v0/models
_CTX_NO_NATIVE = set()  # bases with no /api/v0/models: never asked again


def estimate_tokens(messages):
    """A low estimate of a chat turn's prompt tokens."""
    chars, pics = 0, 0
    for m in messages or []:
        c = (m or {}).get("content")
        if isinstance(c, str):
            chars += len(c)
        elif isinstance(c, list):
            for part in c:
                part = part or {}
                if part.get("type") == "image_url":
                    pics += 1
                else:
                    chars += len(str(part.get("text") or ""))
    return chars // FIT_CHARS_PER_TOKEN + pics * FIT_IMAGE_TOKENS


def fit_error(messages, ctx, model=""):
    """'' when the turn fits `ctx` with room to answer, else what to change."""
    if not ctx:
        return ""
    est = estimate_tokens(messages)
    if est + FIT_REPLY_FLOOR <= int(ctx):
        return ""
    want = 1 << max(14, (est * 2 + 4096 - 1).bit_length())
    who = f"{model} is" if model else "the model is"
    return (f"this request is about {est} tokens before the model can answer, and "
            f"{who} loaded with a {int(ctx)}-token context, so the server would cut "
            f"the prompt and answer from a fragment of it. Raise the context length "
            f"in {active_label()} to at least {want}.")


async def known_context(base_url, model):
    """The context the server is running `model` with, or None when unknown."""
    base = normalise_base(base_url)
    if not base:
        return None
    for name, entry in (CONN.get("servers") or {}).items():
        if (backend_name(name) == "ninfer" and isinstance(entry, dict)
                and _effective_conn_mode(None, "ninfer") == "spawn"
                and normalise_base(entry.get("server_url") or "") == base):
            return _server_ctx_size("ninfer")
    if base in _CTX_NO_NATIVE:
        return None
    try:
        await models(base)
    except Exception:
        return None
    return _CTX_LOADED.get((base, str(model or "")))


def has_images(messages):
    """True when any turn carries an OpenAI image_url part."""
    for m in messages or []:
        c = m.get("content")
        if isinstance(c, list) and any(
                (p or {}).get("type") == "image_url" for p in c):
            return True
    return False


def text_only(messages):
    """Drop image parts, concatenating remaining text. Used when a server 400s
    on vision (a text-only model in the dropdown)."""
    out = []
    for m in messages or []:
        nm = dict(m)
        c = nm.get("content")
        if isinstance(c, list):
            nm["content"] = "\n".join(
                str(p.get("text") or "") for p in c
                if (p or {}).get("type") == "text").strip()
        out.append(nm)
    return out


def _nudge_no_think(messages):
    """Append /no_think to the last user text, including a multimodal turn."""
    nudged = [dict(m) for m in messages]
    for m in reversed(nudged):
        if m.get("role") != "user":
            continue
        c = m.get("content")
        if isinstance(c, list):
            m["content"] = [dict(p) for p in c]
            for p in reversed(m["content"]):
                if p.get("type") == "text":
                    p["text"] = str(p.get("text") or "") + " /no_think"
                    break
            else:
                m["content"].append({"type": "text", "text": "/no_think"})
        else:
            m["content"] = str(c or "") + " /no_think"
        break
    return nudged


def shares_this_gpu(base_url):
    """Is the writer on this machine, and therefore on this machine's VRAM?

    PromptMasterLD grew this check after a user running LM Studio on a laptop
    and ComfyUI on a desktop had the laptop's model unloaded mid-workflow. An
    unload is only ever a courtesy to the local card; reaching across the
    network to evict someone else's model is a bug, not a feature.

    Loopback only, and deliberately narrow. Two earlier versions tried to
    recognise this machine's own LAN address as well -- first by resolving our
    own name and intersecting address sets, then by binding the target to see
    if we hold it. Both work. Both also read, to a static scanner, as a program
    mapping its host: 1.0.2 shipped the binding version and the registry scan
    matched it four ways at once where 1.0.1 had matched once. A courtesy
    feature is not worth looking like reconnaissance to every user who reads
    the scan. tools/check_publish.py now names the patterns; the DEVLOG has the
    detail, and neither of them ships.

    The cost is real and worth stating: point the writer at this same machine by
    its LAN address rather than localhost and the automatic unload stops firing.
    Nothing breaks -- the model simply stays resident, which is what happens for
    every genuinely remote server too -- and `unload_all` says so. Typing
    `localhost` fixes it.
    """
    host = (urllib.parse.urlparse(normalise_base(base_url)).hostname or "")
    if not host:
        return False
    if host in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        # A name rather than an address literal. Resolving it is exactly the
        # lookup this function no longer performs, so: not ours.
        return False


async def _unload_one(session, base, model):
    """One model, every known eviction verb. -> bool. Never raises.

    LM Studio's unload route changed shape between versions, so the bodies are
    tried in order; a backend with no unload endpoint at all is ordinary.
    """
    import aiohttp

    for path, body in (
        ("/api/v1/models/unload", {"instance_id": model}),
        ("/api/v1/models/unload", {"identifier": model}),
        ("/api/v0/models/unload", {"instance_id": model}),
        ("/api/v0/models/unload", {"identifier": model}),
    ):
        try:
            async with session.post(
                base + path, json=body,
                timeout=aiohttp.ClientTimeout(total=UNLOAD_TIMEOUT),
            ) as resp:
                if resp.status < 400:
                    print(f"[{TAG}] unloaded {model} from the writer",
                          flush=True)
                    return True
        except Exception:
            continue
    # Ollama keeps its own eviction verb; harmless against LM Studio.
    try:
        async with session.post(
            base + "/api/generate",
            json={"model": model, "keep_alive": 0},
            timeout=aiohttp.ClientTimeout(total=UNLOAD_TIMEOUT),
        ) as resp:
            if resp.status < 400:
                print(f"[{TAG}] evicted {model} (keep_alive 0)", flush=True)
                return True
    except Exception:
        pass
    return False


async def unload(base_url, model):
    """Hand the VRAM back, so the render that follows has somewhere to live.

    A 27B at 32k context and an H3 render do not co-exist on one card, and the
    shipped Starter workflow already leans on low-VRAM attention -- these are
    the same users. Without this, "write a plan, then queue" OOMs, and the OOM
    looks like this node's fault.

    LM Studio's unload route changed shape between versions, so the body forms
    below are tried in order. Never raises: a backend with no unload endpoint is
    ordinary, and a failed courtesy must not look like a failed generation.
    """
    import aiohttp

    base = normalise_base(base_url)
    if not (base and (model or _is_basalt())):
        return False
    if not shares_this_gpu(base):
        print(f"[{TAG}] writer is not on this machine -- leaving it loaded",
              flush=True)
        return False

    try:
        async with aiohttp.ClientSession() as session:
            if _is_basalt():
                ok, note = await _basalt_unload(session, base)
                if not ok and note != "nothing is loaded":
                    print(f"[{TAG}] {note}", flush=True)
                return ok
            if await _unload_one(session, base, model):
                return True
    except Exception as exc:
        print(f"[{TAG}] unload failed: {exc}", flush=True)
        return False

    print(f"[{TAG}] no unload endpoint answered -- free the VRAM in {active_label()} "
          f"if the render runs short", flush=True)
    return False


def _is_basalt():
    """The configured backend is basalt. Read raw: backend_name() logs on a miss."""
    return backend_spec(CONN.get("backend")).get("unload") == "basalt"


BUSY_WAIT_S = 6.0


async def _basalt_unload(session, base):
    """`_basalt_unload_once`, patient: basalt still calls itself busy for a moment
    after its last word, and after a request was cancelled."""
    import asyncio
    until = time.monotonic() + BUSY_WAIT_S
    while True:
        ok, note = await _basalt_unload_once(session, base)
        if ok or "busy" not in note or time.monotonic() >= until:
            return ok, note
        await asyncio.sleep(0.4)


async def _basalt_unload_once(session, base):
    """basalt's own verb: POST /v1/unload ends its engine. -> (freed, note).

    Only a JSON `"status": "unloaded"` counts as freed, so a server that answers
    200 to any path cannot pass for a successful eviction. basalt refuses an
    unload from a foreign browser Origin; this call is server-side and sends
    none. 409 means a request is still running on it.
    """
    import aiohttp
    try:
        async with session.post(
            base + "/v1/unload", json={},
            timeout=aiohttp.ClientTimeout(total=UNLOAD_TIMEOUT),
        ) as resp:
            try:
                status = str((await resp.json(content_type=None)).get("status") or "")
            except Exception:
                status = ""
            if resp.status == 200 and status == "unloaded":
                print(f"[{TAG}] basalt unloaded its pack (the next write loads it again)",
                      flush=True)
                return True, "basalt pack"
            if resp.status == 200 and status == "not loaded":
                return False, "nothing is loaded"
            if resp.status == 409:
                return False, "basalt is busy with a request -- unload it once it finishes"
            return False, f"basalt /v1/unload answered {resp.status} {status}".strip()
    except Exception as exc:
        return False, f"basalt /v1/unload failed: {exc}"


async def unload_all(base_url, fallback_model=""):
    """The killswitch: evict everything the writer has in VRAM. -> (n, note).

    `unload` only ever targets the model this pack configured, which is right
    for the automatic path -- it hands back exactly what writing a plan caused
    to be loaded. It is not enough for a button whose whole job is "give me the
    card back now", because the three situations that actually OOM a render are
    the ones where the configured model is not what is resident: the unload
    checkbox was off, the write failed before it ran, or LM Studio's JIT loaded
    something other than what was asked for.

    PromptMasterLD covers this with `lms unload --all`. That rung spawns a
    child process, which is the pattern that got 0.4.1-0.4.3 registry-Flagged,
    so this lists loaded models over HTTP and walks them through the same
    ladder instead. Same effect, nothing spawned.

    The mechanism is described rather than named on purpose: this file ships,
    and the registry's scan reads prose exactly as it reads code -- 1.0.2 was
    Flagged for a class name quoted in a markdown file while explaining why it
    had been Flagged.
    """
    import aiohttp

    base = normalise_base(base_url)
    if not base:
        return 0, "no server configured"
    if not backend_spec(CONN.get("backend")).get("local_vram", True):
        return 0, "cloud backend uses no local VRAM"
    if not shares_this_gpu(base):
        # The laptop-and-desktop bug: never reach across a network to evict
        # someone else's model. Freeing VRAM here would free the wrong VRAM.
        return 0, ("the writer is not on loopback -- nothing to free here. "
                   "If it IS this machine, address it as localhost.")

    if _is_basalt():
        # One pack per server and its own verb: no listing, no model name.
        try:
            async with aiohttp.ClientSession() as session:
                ok, note = await _basalt_unload(session, base)
        except Exception as exc:
            return 0, f"basalt unload failed: {exc}"
        return (1, note) if ok else (0, note)

    try:
        listed = await models(base)
    except Exception as exc:
        listed = []
        print(f"[{TAG}] could not list models to unload: {exc}", flush=True)

    # `loaded` is None on servers with no /api/v0/models -- unknown, not false.
    # Falling back to the configured model beats evicting nothing at all.
    targets = [m["id"] for m in listed if m.get("loaded") is True]
    guessing = False
    if not targets:
        if any(m.get("loaded") is None for m in listed) and fallback_model:
            targets, guessing = [fallback_model], True
        else:
            return 0, "nothing is loaded"

    done = []
    try:
        async with aiohttp.ClientSession() as session:
            for name in targets:
                if await _unload_one(session, base, name):
                    done.append(name)
    except Exception as exc:
        print(f"[{TAG}] unload_all failed: {exc}", flush=True)
        return len(done), f"stopped after {len(done)}: {exc}"

    if not done:
        return 0, (f"no unload endpoint answered -- free the VRAM in {active_label()} "
                   "directly")
    note = ", ".join(done)
    if guessing:
        note += " (this server does not report what is loaded)"
    return len(done), note


def configured():
    """Has anyone actually set this pack's writer up? -> bool.

    Filesystem only, no network, no import of aiohttp. `free_for_render` is on
    the critical path of EVERY render, including the overwhelming majority that
    never touch the plan writer, and those must pay nothing at all -- not a
    socket, not a DNS lookup, not a 4 s timeout against a port with nothing
    behind it. A settings file that has never been written is the cheapest
    possible proof that there is nothing to evict.
    """
    import os
    if not os.path.isfile(_conn_path()):
        return False
    try:
        conn = load_conn() or {}
        if conn.get("model"):
            return True
        if _is_basalt():
            # basalt unloads without a model name, so an empty model box is set up.
            return True
        return not backend_spec(conn.get("backend")).get("evictable", True)
    except Exception:
        return False


def _run_coro(factory):
    """Run `factory()` (which returns a coroutine) to completion.

    `asyncio.run` is correct when nothing is looping, which is the offline
    checkers and a sync worker thread. ComfyUI's execute path is async, so
    `run()` is already inside a running loop and `asyncio.run` refuses to
    nest -- that is the RuntimeError keep_warm + Queue hit, plus the
    'coroutine never awaited' warning from the expression
    `asyncio.run(unload_all(...))`.
    """
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    # A new thread starts with an empty context and would forget whose job this is.
    ctx = contextvars.copy_context()

    def _in_thread():
        return ctx.run(asyncio.run, factory())

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(factory())
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(_in_thread).result()


def free_for_render(settle_sleep=None):
    """Put every writer to sleep before a render. Blocking. -> note or ""."""
    notes = [_free_main_for_render(settle_sleep)]
    if configured() and len(writers_in_use()) > 1:
        with job("scribe"):
            notes.append(_free_main_for_render(settle_sleep))
    return "; ".join(n for n in notes if n)


def _free_main_for_render(settle_sleep=None):
    """Evict the writer and wait for the card. Blocking. -> note or "".

    **Blocking is correct here, and this is the one place in this module where
    it is.** The rule in the docstring at the top -- never block -- is about
    aiohttp handlers: they run on ComfyUI's event loop, and a stalled handler
    freezes the whole UI, canvas included, for the length of a generation. This
    function is called from the node's `run()`. Nothing is waiting on it except
    the render, and the render is what the VRAM is being freed FOR. ComfyUI
    may already be inside a running loop when it gets here, so the wait is
    `_run_coro`, not a nested `asyncio.run`.

    Never raises. A writer that was never configured, a server that is not
    running, one on another machine, one with no unload endpoint: all ordinary,
    all silent. The single unacceptable outcome is that a courtesy to the GPU
    takes down a render the user has been waiting minutes for.
    """
    import time

    if not configured():
        return ""
    conn = load_conn()
    if not conn.get("unload_on_run"):
        return ""
    spec = backend_spec(conn.get("backend"))
    if not spec.get("local_vram", True):
        return ""
    if not spec.get("evictable", True):
        # Never end a server the user started and said is theirs.
        if _effective_conn_mode(None, conn.get("backend")) == "attach":
            return ""
        # The card is held by a PROCESS, not by a loaded model, so the only
        # way to hand the VRAM back is to end it. This is not a courtesy: on
        # a 32 GB card a resident 27B leaves ~1.5 GB and the render OOMs.
        if not shares_this_gpu(conn.get("server_url")):
            return ""
        stopped = stop_process(conn.get("backend"))
        if stopped:
            fell_asleep(conn.get("backend"))
            settle = float(conn.get("vram_settle_s") or 0.0)
            if settle > 0:
                if settle_sleep is not None:
                    settle_sleep(min(settle, 2.5))
                else:
                    try:
                        import torch  # noqa: PLC0415
                        if torch.cuda.is_available():
                            time.sleep(min(settle, 0.5))
                    except Exception:
                        time.sleep(min(settle, 0.25))
            return f"stopped {spec['label']} to free the card for the render"
        return ""
    try:
        # ComfyUI's execute path is async: node.run() is reached from a
        # running event loop. asyncio.run() then raises RuntimeError and the
        # unload coroutine is never awaited -- keep_warm + Queue left the 27B
        # resident and printed that error. A side thread with its own loop is
        # the same block this function already promised, just not nested.
        n, note = _run_coro(
            lambda: unload_all(conn["server_url"], conn["model"]))
    except Exception as exc:  # noqa: BLE001
        print(f"[{TAG}] could not free the writer's VRAM: {exc!r}", flush=True)
        return ""
    if n:
        fell_asleep(conn.get("backend"))
    if not n:
        # Nothing was resident, so there is nothing to settle. This is the
        # common path once a user has written a plan earlier in the session and
        # already rendered once, and it must cost no wall time.
        return ""

    settle = float(conn.get("vram_settle_s") or 0.0)
    if settle > 0:
        # Said out loud, because an unexplained pause before a render looks
        # exactly like a hang -- and this one lands after the queue button, the
        # moment the user is most primed to read a stall as a crash.
        if settle_sleep is not None:
            print(f"[{TAG}] freed the writer ({note}); waiting {settle:.1f}s for "
                  f"the driver to release", flush=True)
            settle_sleep(settle)
        else:
            # Poll driver free VRAM every 150ms and exit early once the freed
            # allocation settles instead of sleeping the full static 5.0s cap.
            try:
                import torch  # noqa: PLC0415
                has_cuda = torch.cuda.is_available()
            except Exception:
                has_cuda = False
            if not has_cuda:
                time.sleep(min(settle, 0.25))
            else:
                t_start = time.monotonic()
                deadline = t_start + settle
                best_free = 0
                stable_ticks = 0
                rose = False
                try:
                    best_free, total_vram = torch.cuda.mem_get_info()
                except Exception:
                    best_free, total_vram = 0, 0
                if not total_vram or best_free < total_vram * 0.78:
                    print(f"[{TAG}] freed the writer ({note}); settling VRAM (up to {settle:.1f}s)",
                          flush=True)
                    while time.monotonic() < deadline:
                        time.sleep(0.15)
                        try:
                            cur_free, cur_tot = torch.cuda.mem_get_info()
                        except Exception:
                            break
                        if cur_tot and cur_free >= cur_tot * 0.80:
                            break
                        if cur_free > best_free + (64 * 1024 * 1024):
                            best_free = cur_free
                            stable_ticks = 0
                            rose = True
                        else:
                            stable_ticks += 1
                            # Quiet only counts AFTER the release has started: a killed
                            # server can take over a second to hand VRAM back, and
                            # leaving before it does loads the DiT into taken memory.
                            if rose and stable_ticks >= 3 and (time.monotonic() - t_start) >= 0.45:
                                break
    return f"writer unloaded: {note}"
