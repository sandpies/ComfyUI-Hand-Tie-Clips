"""SWAP keyframe pins (overhaul CP-15), rebuilt 12-02 on Viggle Remake's own rules
(Viggle/Viggle-Remake: PROMPTING.md, mcp/viggle_remake_mcp/paint.py + AGENTS.md):

* WHICH frames: ONE keyframe per shot that contains a replaced person, at the frame
  where the people are largest and sharp; a replaced person absent from the keyframe
  renders as the source person, so the frame must show everyone the shot has (a
  stacked "two dancers seen as one" opening is skipped until they split). With more
  shots than pins, the shots with the most screen time win. Frame 0 is NOT special.
* HOW to paint: the character sheets first, the source frame LAST ("The last image
  is a frame from a video. Edit it: replace <who> with <name>, wearing <name>'s
  outfit from the character sheet ..."), whole-person replacement, everything else
  kept pixel-aligned, never a head or body the source does not show. Painted at the
  render's aspect.
* CHECK each paint before it is pinned: same aspect as the frame, and no more faces
  than the frame had (a collage / extra person is refused).

Frames count on the clip's trimmed 24 fps clock, the `source[N]` a pin lands on.
`choose`, `paint_prompt` and `paint_problem` are pure (offline-testable).
"""
from __future__ import annotations

TAG = "HandTieClips"
FPS = 24
MAX_SAMPLES = 72
SCORE_SIDE = 1280     # detection size: wide shots have ~10 px faces at 640
CUT_GUARD = 3         # frames after a cut that are never picked (transition blur)

# Viggle paint.py, verbatim in substance (their WHOLE / KEEP / RULES blocks).
RULES = ("Never add a head, face or body that the source does not show: someone seen only as an arm, a sleeve or a "
         "shoulder stays only that arm, sleeve or shoulder, in the character's clothes. The hands and all visible skin of a "
         "replaced person take that character's own skin tone, and the original's rings, bracelets and chains go. ")
WHOLE = ("Whole-person replacement: the replaced person's face, hair, skin tone, body shape and clothes all become "
         "those of the reference character; nothing of the original person's identity or outfit remains (props they "
         "hold stay). ")
SOFT = ("Sharpness follows the source person by person: someone out of focus or motion-blurred in the source is "
        "painted just as soft or smeared, never sharper; only people sharp in the source are sharp. Someone partly "
        "hidden behind another person or an object stays exactly as hidden: show only the parts of them that the "
        "source shows, never more of their head or body. ")
KEEP = ("Keep everything else exactly as in the source: same camera framing and crop, same background, same lighting "
        "and colour grade, same depth of field, motion blur and grain. " + SOFT + "Every replaced person keeps the original's "
        "pose, head position and head size, gaze, expression, mouth shape and action, and anything the scene does to "
        "them (makeup or creature effects, wounds, light on the face). People not named stay untouched. ALIGNMENT IS "
        "THE TOP PRIORITY: body keypoints stay at the same pixel positions as in the source - head centre, head "
        "size, shoulder line, elbows, hands, torso lean; never enlarge a person or change the crop. Objects they "
        "touch or point at stay at the same spot. ")

_POS = {1: ["the person"], 2: ["the person on the left", "the person on the right"],
        3: ["the person on the left", "the person in the middle", "the person on the right"]}


def shots_of(n, cut_frames):
    """`[(a, b)]` shot spans (b exclusive) from the cut frames."""
    cuts = sorted({int(c) for c in cut_frames if 0 < int(c) < int(n)})
    edges = [0] + cuts + [int(n)]
    return [(a, b) for a, b in zip(edges, edges[1:]) if b > a]


def choose(n, samples, cut_frames=(), max_pins=3):
    """`[(frame, reason)]`, sorted, at most `max_pins`, one per shot.

    `samples`: `[(frame, faces)]`, faces = `[(score, size), ...]` (score = confidence x
    size x sharpness, size = face height / frame height). Per shot the candidates are
    the frames showing the shot's most faces; the best has the largest summed score.
    Shots are ranked: everyone the clip ever shows in frame first, then screen time.
    """
    n = int(n)
    shots = shots_of(n, cut_frames)
    clip_max = max((len(f) for _k, f in samples), default=0)
    if clip_max == 0:
        return []
    picks = []
    for a, b in shots:
        lo = a + (CUT_GUARD if a > 0 else 0)
        inside = [(k, f) for k, f in samples if lo <= int(k) < b and f]
        if not inside:
            continue
        most = max(len(f) for _k, f in inside)
        best = max((s for s in inside if len(s[1]) == most), key=lambda s: sum(x[0] for x in s[1]))
        k, faces = best
        picks.append({"frame": int(k), "faces": most, "dur": b - a, "span": (a, b),
                      "score": sum(x[0] for x in faces)})
    picks.sort(key=lambda p: (p["faces"] == clip_max, p["dur"], p["score"]), reverse=True)
    out = []
    for p in picks[:max(1, int(max_pins))]:
        a, b = p["span"]
        who = "everyone in frame" if p["faces"] == clip_max else f"{p['faces']} of {clip_max} faces"
        out.append((p["frame"], f"shot {a}-{b - 1} ({(b - a) / FPS:.1f} s): largest sharp faces, {who}"))
    return sorted(out)


def _name(tag):
    return str(tag or "").lstrip("@").replace("_", " ").strip() or "the character"


def paint_prompt(identities, who=(), n_people=0):
    """Viggle's paint prompt for one frame. `identities`: `[{"tag", "desc"}]` in sheet
    order (images 1..k; the frame is image k+1, last). `who`: per identity, the source
    person it replaces (free text); blank -> by position left to right when the frame
    shows as many people as identities, else "the person". -> prompt text."""
    ids = [i for i in identities if i.get("tag")]
    k = len(ids)
    pos = _POS.get(k) if (k > 1 and int(n_people or 0) == k) else None
    head = " ".join(f"Image {j + 1} is the character sheet of {_name(i['tag'])}"
                    + (f" - {str(i.get('desc')).strip().rstrip('.')}" if str(i.get("desc") or "").strip() else "")
                    + "." for j, i in enumerate(ids))
    parts = []
    for j, i in enumerate(ids):
        w = (list(who) + [""] * k)[j].strip() if who else ""
        target = w or (pos[j] if pos else ("the person" if k == 1 else f"person {j + 1} from the left"))
        nm = _name(i["tag"])
        parts.append(f"replace {target} with {nm}, wearing {nm}'s outfit from the character sheet with none of "
                     "the original clothes, hat or sunglasses left")
    cell = "; ".join(parts) + "."
    if k > 1:
        cell += " A person named here who is not in this frame is not added."
    return (head + f" The last image is a frame from a video. Edit it: {cell} " + WHOLE + KEEP + RULES).strip()


def pass_prompts(identities, who=(), n_people=0):
    """Qwen-Image edit form, one identity per pass: `[prompt]` for pass j, images =
    [frame (or pass j-1's result), sheet j]. Qwen edits image 1 (its output follows
    image 1); 3+ images with multi-view sheets composed new scenes (12-02 f72/f182/f354)."""
    ids = [i for i in identities if i.get("tag")]
    k = len(ids)
    pos = _POS.get(k) if (k > 1 and int(n_people or 0) == k) else None
    out = []
    for j, i in enumerate(ids):
        w = (list(who) + [""] * k)[j].strip() if who else ""
        target = w or (pos[j] if pos else ("the person" if k == 1 else f"person {j + 1} from the left"))
        nm = _name(i["tag"])
        desc = str(i.get("desc") or "").strip().rstrip(".")
        out.append((
            "Image 1 is a frame from a video. Image 2 is the character sheet of " + nm
            + (f" - {desc}" if desc else "") + ": one person shown in several views, used only for "
            f"{nm}'s face, hair, skin and outfit. Edit image 1: replace {target} with {nm}, wearing {nm}'s outfit "
            "from the character sheet with none of the original clothes, hat or sunglasses left. Everyone else in "
            "image 1 stays exactly as they are. Never copy the sheet's poses, views, layout or background into "
            "the frame: the result is image 1 with only that one person changed. " + WHOLE + KEEP + RULES).strip())
    return out


# -- SAM3 track (sam3_track.HTCSam3Track) ------------------------------------------

def _iou(a, b):
    x0, y0, x1, y1 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


def track_samples(rows):
    """Track rows -> `choose` samples: one entry per person in clean frames.
    Frames where any two tracked boxes overlap heavily (max_iou > 0.25, e.g.
    a tangled close-up or split limb like f85) are skipped so clean side-by-side
    split frames always win."""
    out = []
    for k, row in enumerate(rows):
        if len(row) > 1:
            ious = [max((_iou(o["box"], p["box"]) for p in row if p is not o), default=0.0) for o in row]
            if max(ious) > 0.25:
                out.append((k, []))
                continue
            people = [(float(o["area"]) * ((1.0 - iou) ** 2), float(o["box"][3] - o["box"][1]))
                      for o, iou in zip(row, ious)]
        else:
            people = [(float(o["area"]), float(o["box"][3] - o["box"][1])) for o in row]
        out.append((k, people))
    return out


def cast_order(rows):
    """Object ids left to right by mean box centre over the frames that show the
    most people (where everyone stands side by side): identity j <- object order[j]."""
    if not rows:
        return []
    most = max(len(r) for r in rows)
    xs = {}
    for r in rows:
        if len(r) == most:
            for o in r:
                xs.setdefault(o["id"], []).append((o["box"][0] + o["box"][2]) / 2.0)
    return [i for i, _x in sorted(((i, sum(v) / len(v)) for i, v in xs.items()), key=lambda t: t[1])]


def _target(where, n_in_frame, who_text):
    pos = _POS.get(n_in_frame, [None] * n_in_frame)[where] if n_in_frame in _POS else None
    pos = pos or f"person {where + 1} from the left"
    return f"{who_text} ({pos})" if who_text else pos


def plan_from_track(meta, cut_frames, identities, who=(), max_pins=3, cast=None):
    """-> {"frames": [{"frame_idx", "reason", "people", "passes": [{"tag", "obj", "prompt"}]}],
    "cast": [{"obj", "tag"}]}. One pass per tracked person in the frame who has an
    identity; each pass is composited back inside that person's mask.

    When `cast` is provided (dict mapping tracked `obj_id` -> `{"tag", "desc", "who"}`
    or `tag` string; None/""/"keep" skips that person), it overrides L->R guessing.
    """
    rows = meta["frames"]
    ids = [i for i in identities if i.get("tag")]
    by_tag = {str(i["tag"]).lstrip("@"): i for i in ids}
    order = cast_order(rows)
    whos = list(who) + [""] * len(ids)

    explicit_cast = {}
    if isinstance(cast, dict):
        for raw_obj, val in cast.items():
            try:
                oid = int(raw_obj)
            except (TypeError, ValueError):
                continue
            if isinstance(val, dict):
                tag = str(val.get("tag") or "").lstrip("@").strip()
                if not tag or tag.lower() == "keep":
                    continue
                ident = dict(by_tag.get(tag) or {"tag": tag, "desc": str(val.get("desc") or "")})
                if val.get("desc") and not ident.get("desc"):
                    ident["desc"] = str(val.get("desc"))
                explicit_cast[oid] = (ident, str(val.get("who") or "").strip())
            else:
                tag = str(val or "").lstrip("@").strip()
                if not tag or tag.lower() == "keep":
                    continue
                ident = dict(by_tag.get(tag) or {"tag": tag, "desc": ""})
                explicit_cast[oid] = (ident, "")
    else:
        for j, oid in enumerate(order):
            if j < len(ids):
                explicit_cast[oid] = (ids[j], whos[j].strip())

    picks = choose(len(rows), track_samples(rows), cut_frames, max_pins=max_pins)
    frames = []
    for k, reason in picks:
        row = sorted(rows[k], key=lambda o: (o["box"][0] + o["box"][2]) / 2.0)
        passes = []
        lr_entries = [explicit_cast[oid] for oid in sorted(explicit_cast)] if explicit_cast else []
        for where, o in enumerate(row):
            entry = explicit_cast.get(int(o["id"]))
            if entry is None and isinstance(cast, dict) and str(o["id"]) not in cast:
                # Shot after a cut may have a different SAM3 ID; fall back L->R to assigned cast
                if where < len(lr_entries):
                    entry = lr_entries[where]
            if entry is None:
                continue
            ident, who_text = entry
            nm = _name(ident["tag"])
            desc = str(ident.get("desc") or "").strip().rstrip(".")
            target = _target(where, len(row), who_text)
            passes.append({"tag": ident["tag"], "obj": int(o["id"]), "prompt": (
                "<image 1> is a frame from a video. <image 2> is the character reference of " + nm
                + (f" - {desc}" if desc else "") + ". Edit <image 1>: replace " + target + f" with {nm}, wearing {nm}'s "
                "outfit from <image 2>. Everyone else in <image 1> stays unchanged. Keep exact pose, framing, lighting, "
                "and background of <image 1>. " + WHOLE + KEEP + RULES).strip()})
        frames.append({"frame_idx": int(k), "reason": reason, "people": len(row), "passes": passes})
    cast_out = [{"obj": int(o), "tag": explicit_cast[o][0]["tag"]}
                for o in sorted(explicit_cast) if o in explicit_cast]
    return {"frames": frames, "cast": cast_out}


def detect_cuts(video_name, start_s=0.0, end_s=0.0, n_frames=0):
    """Return sorted 0-based cut frame indices on the trimmed 24 fps clock."""
    from . import media as _media  # noqa: PLC0415
    n = int(n_frames or _media.probe_frames(video_name, start=float(start_s), end=float(end_s)) or 0)
    if not n:
        return []
    try:
        from .htc_sandtie import vision_cv as _vcv  # noqa: PLC0415
        scan = _vcv._scan_video_cv(_media.resolve(video_name, kinds={"video"}),
                                   in_sec=float(start_s), out_sec=float(end_s),
                                   max_seconds=n / float(FPS) + 1.0, min_dur=0.4)
        return sorted({int(round(float(t) * FPS)) for t in (scan.get("cut_times") or []) if 0 < int(round(float(t) * FPS)) < n})
    except Exception as exc:  # noqa: BLE001
        print(f"[{TAG}] swap cut scan skipped ({exc!r})", flush=True)
        return []


def track_summary(track_key, video_name="", start_s=0.0, end_s=0.0, aspect=""):
    """Load cached SAM3 track, detect cuts, pick best split preview frame, and return cast UI metadata."""
    from . import mv_studio as _mvs  # noqa: PLC0415

    meta, _masks = load_track(track_key)
    if meta is None:
        raise FileNotFoundError(f"SAM3 track '{track_key}' not found; run Track People first.")
    rows = meta.get("frames") or []
    vid = str(video_name or meta.get("video") or "").strip()
    ss = float(start_s if start_s is not None else meta.get("start_s") or 0.0)
    es = float(end_s if end_s is not None else meta.get("end_s") or 0.0)
    asp = str(aspect or meta.get("aspect") or "").strip()
    n = int(meta.get("n_frames") or len(rows))
    cuts = detect_cuts(vid, start_s=ss, end_s=es, n_frames=n) if vid else []

    best_frame = 0
    if rows:
        def _preview_score(k):
            row = rows[k]
            if not row:
                return (0, 0, 0.0)
            ious = [max((_iou(o["box"], p["box"]) for p in row if p is not o), default=0.0) for o in row]
            max_iou = max(ious)
            min_sep = 1.0 - max_iou
            # Clean non-overlapping split frames (IoU < 0.25) ALWAYS beat overlapping fragments
            clean = 1 if max_iou < 0.25 else 0
            area_sum = sum(float(o["area"]) * ((1.0 - iou) ** 2) for o, iou in zip(row, ious))
            return (clean, len(row), min_sep * area_sum)
        best_frame = max(range(len(rows)), key=_preview_score)
    seen = {}
    for row in rows:
        for o in row:
            oid = int(o["id"])
            seen[oid] = seen.get(oid, 0) + 1
    order = cast_order(rows)
    best_row = sorted(rows[best_frame], key=lambda o: (o["box"][0] + o["box"][2]) / 2.0) if best_frame < len(rows) else []
    people = [{
        "id": int(o["id"]),
        "box": o["box"],
        "area": o["area"],
        "frames_seen": int(seen.get(int(o["id"]), 0)),
        "lr_rank": (order.index(int(o["id"])) if int(o["id"]) in order else len(order)),
    } for o in best_row]

    preview_file = ""
    if vid:
        ext = _mvs.extract_clip_frame(
            vid,
            frame_idx=int(best_frame),
            start_s=ss,
            end_s=es,
            aspect=asp,
            out_name=f"_swap_track_preview_{track_key}.png",
        )
        preview_file = str(ext.get("filename") or "")

    return {
        "ok": True,
        "track_key": track_key,
        "n_frames": n,
        "size": meta.get("size"),
        "cuts": cuts,
        "best_frame": int(best_frame),
        "preview_file": preview_file,
        "people": people,
        "default_order": order,
    }


def _face_boxes(bgr, det):
    """`[(score, x, y, fw, fh)]` of the faces in `bgr`."""
    import cv2  # noqa: PLC0415
    h, w = bgr.shape[:2]
    det.setInputSize((int(w), int(h)))
    _ok, faces = det.detect(bgr)
    if faces is None or not len(faces):
        return []
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    out = []
    for f in faces:
        x, y, fw, fh = (float(v) for v in f[:4])
        conf = float(f[14])
        if fh < 6:
            continue
        x0, y0 = max(0, int(x)), max(0, int(y))
        roi = gray[y0:y0 + int(fh), x0:x0 + int(fw)]
        sharp = (min(1.0, float(cv2.Laplacian(roi, cv2.CV_64F).var()) / 300.0) if roi.size else 0.0)
        size = fh / float(h)
        out.append((conf * size * (0.3 + 0.7 * sharp), x, y, fw, fh))
    return out


def _gutter_bounds(rgb):
    """Detect uniform white/black vertical/horizontal panel dividers, returning
    `(x_splits, y_splits)` interior split coordinates."""
    import numpy as np  # noqa: PLC0415
    h, w = rgb.shape[:2]
    gray = rgb.mean(axis=2)
    col_std = gray.std(axis=0)
    col_mean = gray.mean(axis=0)
    is_col_gutter = (col_std < 3.5) & ((col_mean > 242) | (col_mean < 12))
    row_std = gray.std(axis=1)
    row_mean = gray.mean(axis=1)
    is_row_gutter = (row_std < 3.5) & ((row_mean > 242) | (row_mean < 12))

    def _runs(mask, limit):
        splits = []
        i, n = 0, len(mask)
        while i < n:
            if mask[i]:
                j = i
                while j < n and mask[j]:
                    j += 1
                if i > int(0.08 * limit) and j < int(0.92 * limit) and (j - i) >= max(2, int(0.004 * limit)):
                    splits.append((i + j) // 2)
                i = j
            else:
                i += 1
        return splits

    return _runs(is_col_gutter, w), _runs(is_row_gutter, h)


def extract_single_panel(img_path, out_dir, max_side=1536):
    """Slice multi-view turnaround sheets into one clean single-person panel and cap
    long edge at `max_side` (1536 px). Returns path to use (original if already clean)."""
    import hashlib  # noqa: PLC0415
    import os  # noqa: PLC0415

    import numpy as np  # noqa: PLC0415
    from PIL import Image  # noqa: PLC0415

    im = Image.open(img_path).convert("RGB")
    rgb = np.asarray(im)
    h, w = rgb.shape[:2]

    faces = []
    try:
        import cv2  # noqa: PLC0415
        det = _detector()
        s = min(1.0, SCORE_SIDE / float(max(h, w)))
        small = (cv2.resize(rgb, (max(2, int(w * s)), max(2, int(h * s))), interpolation=cv2.INTER_AREA)
                 if s < 1.0 else rgb)
        raw = _face_boxes(cv2.cvtColor(small, cv2.COLOR_RGB2BGR), det)
        faces = [(sc, x / s, y / s, fw / s, fh / s) for sc, x, y, fw, fh in raw]
    except Exception:  # noqa: BLE001
        faces = []

    x_splits, y_splits = _gutter_bounds(rgb)
    x0, y0, x1, y1 = 0, 0, w, h
    sliced = False

    if len(faces) >= 2 and (max(w, h) > 2048 or len(faces) >= 4):
        best = max(faces, key=lambda f: f[0])
        bcx, bcy = best[1] + best[3] * 0.5, best[2] + best[4] * 0.5
        for sc, ox, oy, ow, oh in faces:
            if (ox, oy, ow, oh) == (best[1], best[2], best[3], best[4]):
                continue
            ocx, ocy = ox + ow * 0.5, oy + oh * 0.5
            if abs(ocx - bcx) >= abs(ocy - bcy):
                mid = int((bcx + ocx) * 0.5)
                if ocx > bcx:
                    x1 = min(x1, mid)
                else:
                    x0 = max(x0, mid)
            else:
                mid = int((bcy + ocy) * 0.5)
                if ocy > bcy:
                    y1 = min(y1, mid)
                else:
                    y0 = max(y0, mid)
        for sx in x_splits:
            if sx < bcx:
                x0 = max(x0, sx)
            elif sx > bcx:
                x1 = min(x1, sx)
        for sy in y_splits:
            if sy < bcy:
                y0 = max(y0, sy)
            elif sy > bcy:
                y1 = min(y1, sy)
        sliced = (x0 > 0 or y0 > 0 or x1 < w or y1 < h)
    elif x_splits or y_splits:
        xs = [0] + x_splits + [w]
        ys = [0] + y_splits + [h]
        best_cell, best_var = (0, 0, w, h), -1.0
        for a, b in zip(xs, xs[1:]):
            for c, d in zip(ys, ys[1:]):
                if (b - a) < 32 or (d - c) < 32:
                    continue
                v = float(rgb[c:d, a:b].std())
                if v > best_var:
                    best_var = v
                    best_cell = (a, c, b, d)
        x0, y0, x1, y1 = best_cell
        sliced = (x0 > 0 or y0 > 0 or x1 < w or y1 < h)

    if sliced and (x1 - x0) >= 32 and (y1 - y0) >= 32:
        panel = rgb[y0:y1, x0:x1]
    else:
        panel = rgb
        sliced = False

    ph, pw = panel.shape[:2]
    needs_resize = max(ph, pw) > int(max_side)
    if not sliced and not needs_resize:
        return img_path

    out_im = Image.fromarray(panel)
    if needs_resize:
        sc = float(max_side) / float(max(ph, pw))
        out_im = out_im.resize((max(32, int(round(pw * sc))), max(32, int(round(ph * sc)))), Image.LANCZOS)

    os.makedirs(out_dir, exist_ok=True)
    key = hashlib.sha1(f"{img_path}|{w}x{h}|{x0},{y0},{x1},{y1}|{max_side}".encode()).hexdigest()[:12]
    dst = os.path.join(out_dir, f"_swap_panel_{key}.png")
    out_im.save(dst)
    print(f"[{TAG}] swap sheet sliced: {os.path.basename(img_path)} ({w}x{h}, {len(faces)} faces) "
          f"-> {os.path.basename(dst)} ({out_im.width}x{out_im.height})", flush=True)
    return dst


def crop_person(frame_rgb, mask_hw, box_norm, pad=0.30, neighbor_masks=None, min_crop=256):
    """Crop tightly around one tracked person `(crop_rgb, crop_rect, crop_mask_hw)`.
    Softly blurs overlapping neighbor people inside the crop so the painter sees only
    the target person; never alters the original `frame_rgb`."""
    import cv2  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415
    from PIL import Image  # noqa: PLC0415

    h, w = frame_rgb.shape[:2]
    bx0, by0, bx1, by1 = [float(v) for v in box_norm]
    px0, py0, px1, py1 = bx0 * w, by0 * h, bx1 * w, by1 * h
    pw, ph = max(1.0, px1 - px0), max(1.0, py1 - py0)
    margin = float(pad) * max(pw, ph)

    cx0 = px0 - margin
    cy0 = py0 - margin
    cx1 = px1 + margin
    cy1 = py1 + margin

    min_w = min(w, max(16, int(min_crop)))
    min_h = min(h, max(16, int(min_crop)))
    if (cx1 - cx0) < min_w:
        mid = 0.5 * (cx0 + cx1)
        cx0, cx1 = mid - 0.5 * min_w, mid + 0.5 * min_w
    if (cy1 - cy0) < min_h:
        mid = 0.5 * (cy0 + cy1)
        cy0, cy1 = mid - 0.5 * min_h, mid + 0.5 * min_h

    x0 = max(0, min(w - 16, int(round(cx0))))
    y0 = max(0, min(h - 16, int(round(cy0))))
    x1 = min(w, max(x0 + 16, int(round(cx1))))
    y1 = min(h, max(y0 + 16, int(round(cy1))))

    # Align width/height to multiples of 16
    cw = max(16, ((x1 - x0) // 16) * 16)
    ch = max(16, ((y1 - y0) // 16) * 16)
    x1 = min(w, x0 + cw)
    y1 = min(h, y0 + ch)
    if (x1 - x0) % 16 != 0:
        x0 = max(0, x1 - ((x1 - x0) // 16) * 16)
    if (y1 - y0) % 16 != 0:
        y0 = max(0, y1 - ((y1 - y0) // 16) * 16)

    m_arr = (np.asarray(mask_hw) > 0).astype(np.float32)
    if m_arr.shape[:2] != (h, w):
        m_arr = np.asarray(Image.fromarray((m_arr * 255).astype(np.uint8)).resize((w, h), Image.BILINEAR),
                           dtype=np.float32) / 255.0

    crop_rgb = frame_rgb[y0:y1, x0:x1].copy()
    crop_mask = m_arr[y0:y1, x0:x1]

    if neighbor_masks:
        n_union = np.zeros((h, w), dtype=np.float32)
        for nm in neighbor_masks:
            nm_arr = (np.asarray(nm) > 0).astype(np.float32)
            if nm_arr.shape[:2] != (h, w):
                nm_arr = np.asarray(Image.fromarray((nm_arr * 255).astype(np.uint8)).resize((w, h), Image.BILINEAR),
                                    dtype=np.float32) / 255.0
            n_union = np.maximum(n_union, nm_arr)
        n_crop = n_union[y0:y1, x0:x1]
        k_dil = max(5, int(round(0.015 * max(y1 - y0, x1 - x0))) | 1)
        n_dil = cv2.dilate((n_crop > 0.15).astype(np.uint8), np.ones((k_dil, k_dil), np.uint8)) > 0
        hide = (n_dil & (crop_mask <= 0.2))
        if bool(hide.any()):
            bg_sel = (~n_dil) & (crop_mask <= 0.1)
            if int(bg_sel.sum()) >= 32:
                bg_col = np.median(crop_rgb[bg_sel], axis=0).astype(np.uint8)
            else:
                bg_col = np.median(crop_rgb.reshape(-1, 3), axis=0).astype(np.uint8)
            crop_rgb[hide] = bg_col

    return crop_rgb, (int(x0), int(y0), int(x1), int(y1)), crop_mask


def stitch_person(base_rgb, painted_crop_rgb, crop_rect, full_mask_hw,
                  grow=0.03, feather=0.014, color_match=True):
    """Composite `painted_crop_rgb` back into `base_rgb` strictly inside the grown
    and feathered `full_mask_hw`. Background and other people stay bit-exact."""
    import numpy as np  # noqa: PLC0415
    from PIL import Image, ImageFilter  # noqa: PLC0415

    h, w = base_rgb.shape[:2]
    x0, y0, x1, y1 = [int(v) for v in crop_rect]
    cw, ch = max(1, x1 - x0), max(1, y1 - y0)

    paint = painted_crop_rgb
    if paint.shape[:2] != (ch, cw):
        paint = np.asarray(Image.fromarray(paint).resize((cw, ch), Image.LANCZOS))

    m_im = Image.fromarray((np.asarray(full_mask_hw) > 0).astype(np.uint8) * 255).resize((w, h), Image.BILINEAR)
    g = max(1, int(round(grow * h))) | 1
    m_im = m_im.filter(ImageFilter.MaxFilter(min(g, 51)))
    if g > 51:
        for _ in range(g // 51):
            m_im = m_im.filter(ImageFilter.MaxFilter(51))
    m_im = m_im.filter(ImageFilter.GaussianBlur(max(1.0, feather * h)))
    m_full = np.asarray(m_im, dtype=np.float32) / 255.0

    m_crop = m_full[y0:y1, x0:x1]
    base_patch = base_rgb[y0:y1, x0:x1].astype(np.float32)
    paint_f = paint.astype(np.float32)

    if color_match:
        ring = (m_crop > 0.05) & (m_crop < 0.75)
        if int(ring.sum()) >= 32:
            for c in range(3):
                b_vals = base_patch[..., c][ring]
                p_vals = paint_f[..., c][ring]
                b_m, p_m = float(b_vals.mean()), float(p_vals.mean())
                b_s, p_s = max(1e-3, float(b_vals.std())), max(1e-3, float(p_vals.std()))
                gain = max(0.9, min(1.1, b_s / p_s))
                shift = max(-12.0, min(12.0, b_m - p_m * gain))
                paint_f[..., c] = (paint_f[..., c] * gain + shift).clip(0.0, 255.0)

    out = base_rgb.copy()
    alpha = m_crop[..., None]
    out[y0:y1, x0:x1] = (paint_f * alpha + base_patch * (1.0 - alpha)).round().clip(0, 255).astype(np.uint8)
    return out


def crop_paint_prompt(ident, who_text="", mode="replace_person"):
    """Concise native-token prompt (`<image 1>` crop, `<image 2>` single-panel identity)."""
    nm = _name(ident.get("tag"))
    desc = str(ident.get("desc") or "").strip().rstrip(".")
    desc_part = f" ({desc})" if desc else ""
    who_part = f" ({who_text.strip()})" if str(who_text or "").strip() else ""
    m = str(mode or "replace_person").strip().lower()
    if m == "head_swap":
        return (
            f"Edit <image 1>: replace the head, face, hair, and skin tone of the person{who_part} in <image 1> "
            f"with {nm}{desc_part} from <image 2>. Keep the exact body, clothes, pose, camera angle, lighting, "
            "and background of <image 1>. Match <image 1>'s exact framing, sharpness, and occlusion."
        )
    if m == "face_only":
        return (
            f"Edit <image 1>: replace only the facial features of the person{who_part} in <image 1> "
            f"with {nm}{desc_part} from <image 2>. Keep the exact hair, head, body, clothes, pose, lighting, "
            "and background of <image 1>. Match <image 1>'s exact framing, sharpness, and occlusion."
        )
    return (
        f"Edit <image 1>: replace the person{who_part} in <image 1> with the character from <image 2>{desc_part}, "
        f"wearing {nm}'s full outfit from <image 2>. Keep the exact pose, body proportions, camera angle, lighting, "
        "and background of <image 1>. Match <image 1>'s exact framing, sharpness, and occlusion."
    )


def prep_crop_job(base_file, frame_idx, track_key, obj_id, ref_file, ident,
                  who_text="", mode="replace_person", pad=0.30):
    """Extract/load frame, slice `ref_file` to 1 panel, crop `obj_id`, and save temp inputs to h3_refs."""
    import os  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415
    from PIL import Image  # noqa: PLC0415
    from . import media as _media  # noqa: PLC0415

    meta, masks = load_track(track_key)
    if meta is None or masks is None:
        raise FileNotFoundError(f"SAM3 track '{track_key}' not found")
    rows = meta.get("frames") or []
    fidx = max(0, min(len(rows) - 1, int(frame_idx)))
    oid = int(obj_id)
    obj_row = next((o for o in rows[fidx] if int(o["id"]) == oid), None)
    if obj_row is None:
        raise ValueError(f"Object {oid} not present in frame {fidx}")

    base_path = _media.resolve(str(base_file), kinds={"image"})
    if not base_path:
        raise FileNotFoundError(f"Base frame '{base_file}' not found in h3_refs")
    base_rgb = np.asarray(Image.open(base_path).convert("RGB"))

    neighbors = [masks[fidx, int(o["id"])] for o in rows[fidx] if int(o["id"]) != oid]
    crop_rgb, rect, _cm = crop_person(base_rgb, masks[fidx, oid], obj_row["box"], pad=pad, neighbor_masks=neighbors)

    rdir = _media.refs_dir(create=True)
    crop_name = f"_swap_crop_{track_key}_f{fidx}_o{oid}.png"
    Image.fromarray(crop_rgb).save(os.path.join(rdir, crop_name))

    ref_path = _media.resolve(str(ref_file), kinds={"image"})
    if not ref_path:
        raise FileNotFoundError(f"Identity plate '{ref_file}' not found in h3_refs")
    sliced_path = extract_single_panel(ref_path, rdir)
    sliced_name = os.path.basename(sliced_path)

    return {
        "ok": True,
        "crop_file": crop_name,
        "ref_file": sliced_name,
        "crop_rect": list(rect),
        "prompt": crop_paint_prompt(ident or {"tag": "character"}, who_text=who_text, mode=mode),
    }


def stitch_crop_job(base_file, painted_file, track_key, frame_idx, obj_id, crop_rect, out_name=""):
    """Composite a painted crop (ComfyUI output/temp dict) back into `base_file` inside `obj_id`'s SAM3 mask."""
    import os  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415
    from PIL import Image  # noqa: PLC0415
    import folder_paths  # noqa: PLC0415
    from . import media as _media  # noqa: PLC0415

    meta, masks = load_track(track_key)
    if meta is None or masks is None:
        raise FileNotFoundError(f"SAM3 track '{track_key}' not found")
    fidx = max(0, min(int(masks.shape[0]) - 1, int(frame_idx)))
    oid = int(obj_id)

    base_path = _media.resolve(str(base_file), kinds={"image"})
    if not base_path:
        raise FileNotFoundError(f"Base frame '{base_file}' not found in h3_refs")
    base_rgb = np.asarray(Image.open(base_path).convert("RGB"))

    pf = dict(painted_file or {})
    bdir = (folder_paths.get_temp_directory() if str(pf.get("type")) == "temp"
            else folder_paths.get_output_directory())
    ppath = os.path.normpath(os.path.join(bdir, str(pf.get("subfolder") or ""),
                                          os.path.basename(str(pf.get("filename") or ""))))
    if not os.path.isfile(ppath):
        raise FileNotFoundError(f"Painted crop '{ppath}' not found")
    paint_rgb = np.asarray(Image.open(ppath).convert("RGB"))

    stitched = stitch_person(base_rgb, paint_rgb, crop_rect, masks[fidx, oid])
    rdir = _media.refs_dir(create=True)
    dst_name = str(out_name or f"_swap_stitched_{track_key}_f{fidx}.png")
    dst_path = os.path.join(rdir, os.path.basename(dst_name))
    Image.fromarray(stitched).save(dst_path)

    rows = meta.get("frames") or []
    tracked_n = len(rows[fidx]) if fidx < len(rows) else 1
    of = count_faces(stitched)
    prob = paint_problem((base_rgb.shape[1], base_rgb.shape[0]), (stitched.shape[1], stitched.shape[0]),
                         max(1, tracked_n), of)
    print(f"[{TAG}] swap stitch check f{fidx}: tracked {tracked_n}, painted {of} face(s) -> "
          + (f"REFUSED ({prob})" if prob else "ok"), flush=True)
    return {
        "ok": not prob,
        "filename": os.path.basename(dst_name),
        "check": {"ok": not prob, "problem": prob, "src_faces": tracked_n, "out_faces": of},
    }


def person_mask(masks, frame, obj, size, grow=0.03, feather=0.012):
    """Float [H,W] 0..1 for object `obj` at `frame`, at `size` (w, h): grown by
    `grow` x frame height (a new outfit or hairdo is a little bigger than the
    original) and feathered."""
    import numpy as np  # noqa: PLC0415
    from PIL import Image, ImageFilter  # noqa: PLC0415
    w, h = int(size[0]), int(size[1])
    m = Image.fromarray((np.asarray(masks[frame, obj]) > 0).astype(np.uint8) * 255).resize((w, h), Image.BILINEAR)
    g = max(1, int(round(grow * h))) | 1
    m = m.filter(ImageFilter.MaxFilter(min(g, 51)))
    if g > 51:
        for _ in range(g // 51):
            m = m.filter(ImageFilter.MaxFilter(51))
    m = m.filter(ImageFilter.GaussianBlur(max(1.0, feather * h)))
    return np.asarray(m, dtype=np.float32) / 255.0


def composite(base, paint, mask):
    """`base` and `paint` RGB uint8 arrays (paint resized to base), `mask` float
    [H,W] at base size: paint inside the mask, base everywhere else."""
    import numpy as np  # noqa: PLC0415
    from PIL import Image  # noqa: PLC0415
    h, w = base.shape[:2]
    if paint.shape[:2] != (h, w):
        paint = np.asarray(Image.fromarray(paint).resize((w, h), Image.LANCZOS))
    m = mask[..., None]
    return (paint.astype(np.float32) * m + base.astype(np.float32) * (1.0 - m)).round().clip(0, 255).astype(np.uint8)


def load_track(key):
    import json  # noqa: PLC0415
    import os  # noqa: PLC0415

    import numpy as np  # noqa: PLC0415
    from . import sam3_track as _st  # noqa: PLC0415
    d = _st.track_dir()
    jp, npz = os.path.join(d, key + ".json"), os.path.join(d, key + ".npz")
    if not (os.path.isfile(jp) and os.path.isfile(npz)):
        return None, None
    with open(jp, encoding="utf-8") as f:
        meta = json.load(f)
    return meta, np.load(npz)["masks"]


def paint_problem(src_wh, out_wh, src_faces, out_faces, tol=0.03):
    """Why a painted keyframe must not be pinned, or "" when it may.

    Viggle pins a paint into the timeline at its frame: a different aspect is
    stretched, a collage or an extra person is copied into the render."""
    sr = src_wh[0] / float(src_wh[1])
    orr = out_wh[0] / float(out_wh[1])
    if abs(orr / sr - 1.0) > tol:
        return (f"painted at {out_wh[0]}x{out_wh[1]} ({orr:.2f}:1), the frame is {sr:.2f}:1: "
                "the image model did not edit the frame")
    if src_faces is not None and out_faces is not None and int(out_faces) > int(src_faces):
        return (f"{out_faces} faces painted, the frame shows {src_faces}: a collage or an added person")
    return ""


# -- reading the clip -------------------------------------------------------------

def _faces(bgr, det):
    """`[(score, size)]` of the faces in `bgr`."""
    import cv2  # noqa: PLC0415
    h, w = bgr.shape[:2]
    det.setInputSize((int(w), int(h)))
    _ok, faces = det.detect(bgr)
    if faces is None or not len(faces):
        return []
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    out = []
    for f in faces:
        x, y, fw, fh = (float(v) for v in f[:4])
        conf = float(f[14])
        if fh < 6:
            continue
        x0, y0 = max(0, int(x)), max(0, int(y))
        roi = gray[y0:y0 + int(fh), x0:x0 + int(fw)]
        sharp = (min(1.0, float(cv2.Laplacian(roi, cv2.CV_64F).var()) / 300.0) if roi.size else 0.0)
        size = fh / float(h)
        out.append((conf * size * (0.3 + 0.7 * sharp), size))
    return out


def _detector():
    import cv2  # noqa: PLC0415
    from . import face_pass as _fp  # noqa: PLC0415
    path = _fp.ensure_model()
    if not path:
        raise RuntimeError("YuNet face model unavailable (opencv-python + network once)")
    return cv2.FaceDetectorYN.create(path, "", (320, 320), 0.6, 0.3, 50)


def count_faces(rgb):
    """Faces in an RGB uint8 array (detected at SCORE_SIDE)."""
    import cv2  # noqa: PLC0415
    h, w = rgb.shape[:2]
    s = min(1.0, SCORE_SIDE / float(max(h, w)))
    if s < 1.0:
        rgb = cv2.resize(rgb, (max(2, int(w * s)), max(2, int(h * s))), interpolation=cv2.INTER_AREA)
    return len(_faces(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), _detector()))


def opening_person_count(video_name, start_s=0.0, end_s=0.0):
    """Best-effort count of visible people at frame 0 (cached SAM3 track first, else YuNet)."""
    try:
        from . import sam3_track as _st  # noqa: PLC0415
        key = _st.track_key(video_name, float(start_s or 0.0), float(end_s or 0.0))
        meta, _ = load_track(key)
        if isinstance(meta, dict) and meta.get("frames"):
            objs = meta["frames"][0].get("objs") or {}
            if objs:
                return len(objs)
    except Exception:
        pass
    try:
        import cv2  # noqa: PLC0415
        from . import media as _media  # noqa: PLC0415
        vp = _media.resolve(video_name, kinds={"video"})
        if not vp:
            return 0
        cap = cv2.VideoCapture(vp)
        try:
            if float(start_s or 0.0) > 0:
                cap.set(cv2.CAP_PROP_POS_MSEC, float(start_s) * 1000.0)
            ok, bgr = cap.read()
        finally:
            cap.release()
        if ok and bgr is not None:
            return count_faces(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
    except Exception:
        pass
    return 0


def pick_frames(video_name, start_s=0.0, end_s=0.0, aspect="", max_pins=3,
                identities=(), who=()):
    """-> {"ok", "frames": [{"frame_idx", "reason", "people", "prompt"}], "n_frames", "cuts"}."""
    import cv2  # noqa: PLC0415

    from . import media as _media  # noqa: PLC0415
    from . import mv_studio as _mvs  # noqa: PLC0415

    n = _media.probe_frames(video_name, start=float(start_s), end=float(end_s))
    if not n:
        raise FileNotFoundError(f"clip '{video_name}' not found or unreadable")
    cut_frames = []
    try:
        from .htc_sandtie import vision_cv as _vcv  # noqa: PLC0415
        scan = _vcv._scan_video_cv(_media.resolve(video_name, kinds={"video"}),
                                   in_sec=float(start_s), out_sec=float(end_s),
                                   max_seconds=n / float(FPS) + 1.0, min_dur=0.4)
        cut_frames = [int(round(float(t) * FPS)) for t in scan.get("cut_times") or []]
    except Exception as exc:  # noqa: BLE001 -- no cuts is a valid answer
        print(f"[{TAG}] swap pick: cut scan skipped ({exc!r})", flush=True)
    det = _detector()
    ks = set()
    for a, b in shots_of(n, cut_frames):
        lo = a + (CUT_GUARD if a > 0 else 0)
        m = max(1, min(12, (b - lo) // 4))            # every shot sampled, short ones too
        ks.update(lo + round(j * (b - 1 - lo) / max(1, m - 1)) for j in range(m) if b - 1 >= lo)
    if len(ks) > MAX_SAMPLES:
        ks = set(sorted(ks)[::max(1, len(ks) // MAX_SAMPLES)])
    frames = _media.clip_frames(video_name, sorted(ks), start=float(start_s),
                                end=float(end_s), max_side=SCORE_SIDE)
    samples = []
    for k in sorted(frames):
        rgb = _mvs.center_crop_to_aspect(frames[k], aspect)
        samples.append((k, _faces(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), det)))
    picks = choose(n, samples, cut_frames, max_pins=max(1, min(4, int(max_pins))))
    faces_at = {k: len(f) for k, f in samples}
    out = [{"frame_idx": int(k), "reason": r, "people": faces_at.get(k, 0),
            "prompt": paint_prompt(list(identities), list(who), faces_at.get(k, 0)),
            "prompts": pass_prompts(list(identities), list(who), faces_at.get(k, 0))}
           for k, r in picks]
    print(f"[{TAG}] swap pick: {len(samples)} frames scored, cuts {cut_frames or 'none'} -> "
          + (", ".join(f"f{p['frame_idx']} ({p['people']} faces; {p['reason']})" for p in out) or "no frame with a face"),
          flush=True)
    return {"ok": True, "n_frames": int(n), "cuts": cut_frames, "frames": out}


def check_paint(src_name, out_file):
    """`src_name` in h3_refs (the extracted frame), `out_file` {filename, subfolder, type}
    in ComfyUI's output/temp. -> {"ok", "problem", "src_faces", "out_faces"}."""
    import os  # noqa: PLC0415

    import numpy as np  # noqa: PLC0415
    from PIL import Image  # noqa: PLC0415

    import folder_paths  # noqa: PLC0415
    from . import media as _media  # noqa: PLC0415

    src = _media.resolve(str(src_name), kinds={"image"})
    base = (folder_paths.get_temp_directory() if str(out_file.get("type")) == "temp"
            else folder_paths.get_output_directory())
    outp = os.path.normpath(os.path.join(base, str(out_file.get("subfolder") or ""),
                                         os.path.basename(str(out_file.get("filename") or ""))))
    if not src or not os.path.commonpath([base, outp]) == os.path.normpath(base) or not os.path.isfile(outp):
        raise FileNotFoundError("source frame or painted file not found")
    a = np.asarray(Image.open(src).convert("RGB"))
    b = np.asarray(Image.open(outp).convert("RGB"))
    sf, of = count_faces(a), count_faces(b)
    prob = paint_problem((a.shape[1], a.shape[0]), (b.shape[1], b.shape[0]), sf, of)
    print(f"[{TAG}] swap pin check: frame {sf} face(s), paint {of}: "
          + (f"REFUSED ({prob})" if prob else "ok"), flush=True)
    return {"ok": not prob, "problem": prob, "src_faces": sf, "out_faces": of}
