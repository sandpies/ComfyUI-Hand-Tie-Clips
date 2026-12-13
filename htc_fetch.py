"""Fetch the files Hand-Tie-Clips features need, from a terminal. Same list as the Downloads tab.

Run with ComfyUI's own Python, from this folder:

    python htc_fetch.py                       what is installed, per feature
    python htc_fetch.py swap --dry-run        what `swap` would download, and where
    python htc_fetch.py base finishing        download the missing files of these features
    python htc_fetch.py --only regen2k,taeh3  download single files by id
    python htc_fetch.py swap --with-optional  include the optional files too
    python htc_fetch.py --links finishing     print direct URLs (browser, aria2, download manager)
    python htc_fetch.py --from-workflow my_graph.json   only what a saved workflow loads
    python htc_fetch.py --civitai-key KEY     save your Civitai API key (files hosted on Civitai)

Files land in ComfyUI's model folders (extra_model_paths.yaml is read), are resumed if a download
was cut, and are checked against their sha256 before they are moved into place. Gated repos need
`hf auth login` once.
"""
import argparse
import json
import os
import sys
import time
import warnings

warnings.filterwarnings("ignore", category=FutureWarning)

HERE = os.path.dirname(os.path.abspath(__file__))
COMFY = os.path.dirname(os.path.dirname(HERE))


def _boot():
    if COMFY not in sys.path:
        sys.path.insert(0, COMFY)
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    try:
        import utils.extra_config as ec  # noqa: PLC0415
        for name in ("extra_model_paths.yaml",):
            p = os.path.join(COMFY, name)
            if os.path.isfile(p):
                ec.load_extra_path_config(p)
    except Exception as exc:  # noqa: BLE001
        print(f"(extra_model_paths.yaml not read: {exc})")
    import downloads  # noqa: PLC0415
    return downloads


def _gb(n):
    if n is None:
        return "—"
    return f"{n/1e9:.2f} GB" if n >= 1e8 else f"{n/1e6:.0f} MB"


def _url(e):
    return f"https://huggingface.co/{e['repo']}/resolve/main/{e['path']}"


def _from_workflow(path, entries):
    with open(path, encoding="utf-8") as f:
        wf = json.load(f)
    strings = set()

    def walk(x):
        if isinstance(x, str):
            strings.add(os.path.basename(x.replace("\\", "/")).lower())
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(wf.get("nodes", wf))
    hit = [e for e in entries if e.get("kind", "hf") == "hf" and e.get("file", "").lower() in strings]
    base = [e for e in entries if "base" in e["groups"]]
    return list({e["id"]: e for e in base + hit}.values())


def main(argv=None):
    ap = argparse.ArgumentParser(description="Fetch the files Hand-Tie-Clips features need.")
    ap.add_argument("groups", nargs="*", help="feature groups (see the table), or 'all'")
    ap.add_argument("--only", help="comma-separated file ids")
    ap.add_argument("--dry-run", action="store_true", help="list, download nothing")
    ap.add_argument("--with-optional", action="store_true", help="include optional files")
    ap.add_argument("--links", action="store_true", help="print direct download URLs")
    ap.add_argument("--from-workflow", metavar="FILE", help="files a saved workflow loads (+ base chain)")
    ap.add_argument("--civitai-key", metavar="KEY", help="save a Civitai API key ('' removes it)")
    a = ap.parse_args(argv)

    dl = _boot()
    if a.civitai_key is not None:
        saved = dl.set_civitai_key(a.civitai_key)
        print(("Civitai key saved to " if saved else "Civitai key removed from ") + dl.civitai_key_path())
        if not (a.groups or a.only or a.from_workflow):
            return 0
    st = dl.status()
    entries = st["entries"]
    groups = [g["id"] for g in st["groups"]]

    if not (a.groups or a.only or a.from_workflow):
        print(f"{'feature':<12} {'files':>5} {'have':>6} {'missing':>9}   to fetch")
        for g in st["groups"]:
            es = [e for e in entries if g["id"] in e["groups"]]
            have = sum(e["state"] != "missing" for e in es)
            miss = [e for e in es if e["state"] == "missing" and not e["optional"]]
            print(f"{g['id']:<12} {len(es):>5} {have:>4}/{len(es):<2} {len(miss):>7}   {_gb(sum(e['size'] or 0 for e in miss)) if miss else '-'}")
        for f, info in st["folders"].items():
            if info.get("path"):
                print(f"  {f:<22} {info['path']}  ({_gb(info['free'])} free)")
        print("\nids:", ", ".join(e["id"] for e in entries))
        return 0

    if a.only:
        want = set(a.only.split(","))
        pick = [e for e in entries if e["id"] in want]
        unknown = want - {e["id"] for e in pick}
        if unknown:
            print("unknown ids:", ", ".join(sorted(unknown)))
            return 2
    elif a.from_workflow:
        pick = _from_workflow(a.from_workflow, entries)
    else:
        bad = [g for g in a.groups if g != "all" and g not in groups]
        if bad:
            print("unknown groups:", ", ".join(bad), "| known:", ", ".join(groups))
            return 2
        sel = groups if "all" in a.groups else a.groups
        pick = [e for e in entries if set(e["groups"]) & set(sel)
                and (a.with_optional or not e["optional"] or e.get("recommended"))]

    if a.links:
        for e in pick:
            if e.get("kind", "hf") == "hf":
                print(_url(e))
            elif e.get("kind") == "civitai":
                print(e["page"], "  (Civitai login needed)")
        return 0

    todo = [e for e in pick if e["state"] == "missing"]
    for e in pick:
        mark = {"installed": "have", "alt": "have*", "missing": "GET"}[e["state"]]
        extra = f"  (as {e['found']})" if e["state"] == "alt" else ""
        print(f"  {mark:<6} {e['file']:<70} {_gb(e['size']):>9}  -> {e['folder']}{extra}")
    total = sum(e["size"] or 0 for e in todo)
    print(f"{len(todo)} to download, {_gb(total)}")
    if a.dry_run or not todo:
        return 0

    queued = dl.enqueue([e["id"] for e in todo])
    sizes = {e["id"]: e["size"] for e in todo}
    while dl.active():
        time.sleep(1.0)
        s = {e["id"]: e for e in dl.status()["entries"]}
        line = []
        for i in queued:
            j = s[i].get("job")
            if j and j["state"] in ("downloading", "verifying"):
                tot = sizes.get(i) or 0
                pct = f"{100*j.get('done', 0)/tot:5.1f}%" if tot else "  ..."
                line.append(f"{i}: {j['state']} {pct}")
        if line:
            print("\r" + " | ".join(line) + " " * 10, end="", flush=True)
    print()
    s = {e["id"]: e for e in dl.status()["entries"]}
    rc = 0
    for i in queued:
        e = s[i]
        if e["state"] == "missing":
            rc = 1
            print(f"  FAILED {e['file']}: {(e.get('job') or {}).get('error')}")
        else:
            print(f"  ok     {e['file']}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
