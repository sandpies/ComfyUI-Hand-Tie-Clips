"""Finish-stage post pass: kinetic text and pixel fx burned onto a rendered film (references/post.md).

  python post.py measure film.mp4 [--ref other_render.mp4]   cuts, kicks, tempo; --ref = audio offset
  python post.py cues plan.json                              -> cues.json next to it, with the drop log
  python post.py burn cues.json START END                    -> post_START_END.mp4 next to cues.json

Text styles: telop (sticker, placed off people and faces), glitch (split slices, dark worlds only),
orbit (a ring of letters round the singer's neck, the back half tucked behind her).
Game-HUD set: scroll words (style "scroll"), plan keys "stagemap", "chevrons", "volume", "nextcard".
Pixel fx kinds: kaleidoscope, freeze card, rgb hits, bass shake, punch zoom, colour isolation,
light trails, light leak, tape cut, crt off, push (screen push on a cut; {"dir": "down"} = a vertical fall with motion blur, {"dir": "up"} = a rise; {"dir": -1} pushes the
other way), smear (horizontal whip smear), crack (glass cracks where palms hit, then shards), lightning
(right-to-left smear + forked violet/gold bolt over a jump cut), whipbloom (whip pan + light bloom over a cut,
the half-blend frame dropped), redact (black marker stroke over the tracked face, a retcon, {"tilt": -4}), kick pulse (highlights flash a tint on each kick, {"kicks": [...]}), cut pop (incoming shot pops in 8% + one light frame, {"cut": t}), flare (halation bloom washing a weak stretch soft; {"dark": true} = black smoke streaks), bzzt (kick-locked video glitch, face-safe), hard stop (freeze, held past the
end in silence, then black), shift (camera whip across a cut along the move, {"cut", "dir":
right|left|up|down, "drop": t_blend_frame}), bubble pop (see-through bubble swells into a cut and bursts,
{"cut", "center", "bgr"}), swell (slow zoom + saturation build snapping back at the window end; faint
under a render's own push-in), halation (warm glow bleeding off bright lights, whole frame, no matte).
skip ([a, b, "skip"]: a restart's far opening [a, b) plays in sync under a heavy blur + bloom that clears on
frame b, so the flash reads as part of the whip; never moves the picture against the song). Each runs only inside its own window.
Plan key "overlays" (needs Pillow): PIL-drawn graphics placed off people and faces -- "title" (stacked
cover lines), "zig" (black Dela word with a yellow stroke, slammed into a corner with a glitch), "sign"
(station-sign stop tag) and "word" (any font/fill/stroke), each with its own entrance; "anim":
"stamp burst" + "burst": t shatters it into spinning shards that fly out and fall by "b". Text takes
"glow": [colour, radius]. A title with "backdrop": "#RRGGBBAA" is a full-frame card; "anim": "split" + "split": t
opens it like a door from its lit seam ("seam" colour) and the picture shows through the gap.

Needs ffmpeg with libass on PATH, numpy and opencv. Optional: rembg (people mattes: placement off
bodies, orbit tuck, colour isolation) and a YuNet face model (--yunet, or found under
<ComfyUI>/models/facedetection). Without them the pass still runs and says what it skipped.
Run it with the ComfyUI venv python when rembg lives there. CPU only; budget ~10x real time at
48 fps where a matte is needed, much less elsewhere.
"""
from __future__ import annotations

import json
import math
import re
import subprocess
import sys
from pathlib import Path

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover
    sys.exit("post.py needs opencv (pip install opencv-python), e.g. the ComfyUI venv python.")

FONTS = {"telop": "Mochiy Pop One", "glitch": "Rubik Glitch", "orbit": "Bungee", "orbit_jp": "Dela Gothic One",
         "base": "Anton", "counter": "DotGothic16", "counter_flash": "Dela Gothic One",
         "osd": "Consolas", "sfx": "Dela Gothic One", "label": "Bebas Neue", "scroll": "Dela Gothic One",
         "hud": "Press Start 2P"}
BLOCKING = ("freeze card", "kaleidoscope", "colour isolation", "bass shake", "tape cut", "crt off")

# ---------------------------------------------------------------- PIL overlays + frame fx helpers
try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:  # pragma: no cover
    Image = None
OV_YELLOW = (245, 197, 24, 255)
OV_BLACK = (10, 10, 10, 255)


def _rgba(c):
    if isinstance(c, (list, tuple)):
        return tuple(c) if len(c) == 4 else tuple(c) + (255,)
    c = c.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), int(c[6:8], 16) if len(c) == 8 else 255


def _font(fontsdir, name, size):
    hits = sorted(Path(fontsdir).rglob(name + "*.[ot]tf"))
    if not hits:
        sys.exit(f"overlay font '{name}' not found under {fontsdir}")
    return ImageFont.truetype(str(hits[0]), int(size))


def _text_layer(txt, font, fill, stroke=0, sc=OV_BLACK, vertical=False, shadow=None):
    """One word as RGBA. Vertical type stacks the characters; a long-vowel bar is turned upright."""
    lines = list(txt) if vertical else [txt]
    ref = font.getbbox("ジ")
    boxes = [font.getbbox(ch, stroke_width=stroke) for ch in lines]
    lw = max(b[2] - b[0] for b in boxes)
    lh = int((ref[3] - ref[1] + 2 * stroke) * 0.92) if vertical else boxes[0][3] - boxes[0][1]
    iw = max(lw, lh) + 40 if vertical else lw + 40
    im = Image.new("RGBA", (iw, lh * len(lines) + 40), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for i, (ch, b) in enumerate(zip(lines, boxes)):
        x = (iw - (b[2] - b[0])) // 2 - b[0]
        y = 20 + i * lh - b[1]
        if vertical and ch in ("ー", "－"):
            t = Image.new("RGBA", (lh + 40, lh + 40), (0, 0, 0, 0))
            ImageDraw.Draw(t).text((20 + (lh - (b[2] - b[0])) // 2 - b[0], 20 + (lh - (b[3] - b[1])) // 2 - b[1]),
                                   ch, font=font, fill=fill, stroke_width=stroke, stroke_fill=sc)
            t = t.rotate(-90, resample=Image.BICUBIC)
            im.alpha_composite(t, (max(0, (iw - t.width) // 2), i * lh))
            continue
        if shadow:
            d.text((x + shadow[0], y + shadow[1]), ch, font=font, fill=_rgba(shadow[2]), stroke_width=stroke,
                   stroke_fill=_rgba(shadow[2]))
        d.text((x, y), ch, font=font, fill=fill, stroke_width=stroke, stroke_fill=sc)
    return im


def _styled_layer(txt, font, fill, st=None):
    """_styled_layer_core plus an optional soft light glow: st {"glow": [colour, radius px]}."""
    im = _styled_layer_core(txt, font, fill, st)
    g = (st or {}).get("glow")
    if not g:
        return im
    col, r = _rgba(g[0]), int(g[1]) if len(g) > 1 else 18
    pad = 3 * r
    out = Image.new("RGBA", (im.width + 2 * pad, im.height + 2 * pad), (0, 0, 0, 0))
    a = np.zeros((out.height, out.width), np.float32)
    a[pad:pad + im.height, pad:pad + im.width] = np.asarray(im)[..., 3]
    a = np.clip(cv2.GaussianBlur(a, (0, 0), r) * float(g[2] if len(g) > 2 else 2.0), 0, 255).astype(np.uint8)
    halo = Image.new("RGBA", out.size, col[:3] + (0,))
    halo.putalpha(Image.fromarray(a))
    out.alpha_composite(halo)
    out.alpha_composite(im, (pad, pad))
    return out


def _styled_layer_core(txt, font, fill, st=None):
    """_text_layer plus an optional second, outer outline: st = {"stroke": px, "sc": colour,
    "outline": [colour, px]} (e.g. white letters, yellow stroke, navy rim: the sticker look)."""
    st = st or {}
    stroke, sc = int(st.get("stroke", 0)), _rgba(st.get("sc", "#0A0A0A"))
    top = _text_layer(txt, font, fill, stroke, sc, bool(st.get("vertical")), st.get("shadow"))
    if not st.get("outline"):
        return top
    oc, ow = _rgba(st["outline"][0]), int(st["outline"][1])
    rim = _text_layer(txt, font, oc, ow, oc, bool(st.get("vertical")))
    out = Image.new("RGBA", (max(rim.width, top.width), max(rim.height, top.height)), (0, 0, 0, 0))
    out.alpha_composite(rim, ((out.width - rim.width) // 2, (out.height - rim.height) // 2))
    out.alpha_composite(top, ((out.width - top.width) // 2, (out.height - top.height) // 2))
    return out


def _stack(parts, gap=6, align="c"):
    w = max(p.width for p in parts)
    h = sum(p.height for p in parts) + gap * (len(parts) - 1)
    im = Image.new("RGBA", (w, max(1, h)), (0, 0, 0, 0))
    y = 0
    for p in parts:
        x = {"c": (w - p.width) // 2, "l": 0, "r": w - p.width}[align]
        im.alpha_composite(p, (x, max(0, min(y, im.height - p.height))))
        y += p.height + gap
    return im


def _glitch_rgba(a, amt, seed):
    """RGB split + a few slipped rows on an RGBA array (any channel order; channels 0 and 2 split)."""
    rnd = np.random.default_rng(seed)
    a = a.astype(np.int32)
    out = np.zeros_like(a)
    out[..., 0] = np.roll(a[..., 0], -amt, 1)
    out[..., 1] = a[..., 1]
    out[..., 2] = np.roll(a[..., 2], amt, 1)
    out[..., 3] = np.maximum.reduce([np.roll(a[..., 3], -amt, 1), a[..., 3], np.roll(a[..., 3], amt, 1)])
    for _ in range(4):
        y = int(rnd.integers(0, max(1, a.shape[0] - 8)))
        h = int(rnd.integers(4, 10))
        out[y:y + h] = np.roll(out[y:y + h], int(rnd.integers(-amt - 6, amt + 7)), 1)
    return np.clip(out, 0, 255).astype(np.uint8)


def _hsmear(f, k):
    """One-sided horizontal smear: the picture drags right-to-left."""
    k = max(3, int(k))
    ker = np.zeros((1, 2 * k + 1), np.float32)
    ker[0, k:] = np.linspace(1, 0.15, k + 1)
    return cv2.filter2D(f, -1, ker / ker.sum(), borderType=cv2.BORDER_REFLECT)


def _bolt_path(rnd, p0, p1, depth=7, rough=0.22):
    def split(a, b, d, rg):
        if d == 0:
            return [a, b]
        L = math.hypot(b[0] - a[0], b[1] - a[1])
        nx, ny = -(b[1] - a[1]) / max(L, 1), (b[0] - a[0]) / max(L, 1)
        o = rnd.uniform(-1, 1) * L * rg
        m = ((a[0] + b[0]) / 2 + nx * o, (a[1] + b[1]) / 2 + ny * o)
        return split(a, m, d - 1, rg)[:-1] + split(m, b, d - 1, rg)
    main = split(p0, p1, depth, rough)
    paths = [main]
    for _ in range(5):
        a = main[rnd.randrange(len(main) // 5, len(main) * 4 // 5)]
        ang = math.atan2(p1[1] - p0[1], p1[0] - p0[0]) + rnd.uniform(-0.9, 0.9)
        L = rnd.uniform(80, 220)
        paths.append(split(a, (a[0] + L * math.cos(ang), a[1] + L * math.sin(ang)), 5, 0.3))
    return paths


def _draw_bolt(f, paths, inten):
    H, W = f.shape[:2]
    lay = np.zeros((H, W, 3), np.float32)
    core = np.zeros_like(lay)
    for j, p in enumerate(paths):
        pts = np.array(p, np.int32)
        cv2.polylines(lay, [pts], False, (255, 110, 190), 24 if j == 0 else 4, cv2.LINE_AA)
        cv2.polylines(core, [pts], False, (255, 255, 255), 6 if j == 0 else 1, cv2.LINE_AA)
    gold = cv2.GaussianBlur(core, (0, 0), 3) * np.array([40, 200, 255], np.float32) / 255
    out = f.astype(np.float32) + (cv2.GaussianBlur(lay, (0, 0), 10) + cv2.GaussianBlur(lay, (0, 0), 40) * 0.8
                                  + gold * 0.6 + core) * inten
    return np.clip(out, 0, 255).astype(np.uint8)


def _make_crack(rnd, cx, cy, maxlen, avoid):
    rays = []
    for k in range(10):
        ang = k * 2 * math.pi / 10 + rnd.uniform(-0.25, 0.25)
        L = rnd.uniform(0.55, 1.0) * maxlen
        x, y, d, pts = cx, cy, 0.0, [(cx, cy)]
        while d < L:
            ang += rnd.uniform(-0.35, 0.35)
            st = rnd.uniform(14, 34)
            nx, ny = x + st * math.cos(ang), y + st * math.sin(ang)
            if avoid and math.hypot(nx - avoid[0], ny - avoid[1]) < avoid[2]:
                break
            x, y, d = nx, ny, d + st
            pts.append((x, y))
        rays.append(pts)
    rings = []
    for R in (28, 62, 105):
        for i in range(len(rays)):
            def at(p):
                return next((q for q in p if math.hypot(q[0] - cx, q[1] - cy) >= R), None)
            pa, pb = at(rays[i]), at(rays[(i + 1) % len(rays)])
            if pa and pb and rnd.random() < 0.8:
                rings.append([pa, ((pa[0] + pb[0]) / 2 + rnd.uniform(-6, 6), (pa[1] + pb[1]) / 2 + rnd.uniform(-6, 6)),
                              pb])
    return rays, rings


def _bzzt(f, k, seed):
    """Kick glitch frame k (0..3, decaying). Returns (full glitch, RGB split only) so faces can keep their rows."""
    H, W = f.shape[:2]
    amp = (1.0, 0.6, 0.3, 0.12)[k]
    rnd = np.random.default_rng(seed * 10 + k)
    s = int(18 * amp)
    split = f.copy()
    split[..., 2] = np.roll(f[..., 2], s, 1)
    split[..., 0] = np.roll(f[..., 0], -s, 1)
    o = split.copy()
    for _ in range(int(10 * amp) + 1):
        y = int(rnd.integers(0, H - 40))
        h = int(rnd.integers(6, int(10 + 50 * amp) + 1))
        o[y:y + h] = np.roll(o[y:y + h], int(rnd.integers(-int(120 * amp) - 1, int(120 * amp) + 2)), 1)
    for _ in range(int(4 * amp)):
        x, y = int(rnd.integers(0, W - 160)), int(rnd.integers(0, H - 60))
        w, h = min(int(rnd.integers(60, 220)), W - x), int(rnd.integers(12, 50))
        x2 = min(W - w, max(0, x + int(rnd.integers(-80, 81))))
        o[y:y + h, x:x + w] = o[y:y + h, x2:x2 + w]
    o[::3] = (o[::3] * (1 - 0.25 * amp)).astype(np.uint8)
    split[::3] = (split[::3] * (1 - 0.25 * amp)).astype(np.uint8)
    return o, split


def visible(a, b, hide):
    """(a, b) minus every hidden window, as a list of spans."""
    out, cur = [], a
    for ha, hb in sorted(w for w in hide if w[0] < b and w[1] > a):
        if ha > cur:
            out.append((cur, ha))
        cur = max(cur, hb)
    if cur < b:
        out.append((cur, b))
    return out


# ================================================================ shared
def ff_audio(video, t0=0.0, dur=None, rate=8000, af=None):
    args = ["ffmpeg", "-v", "error", "-ss", str(t0)]
    if dur:
        args += ["-t", str(dur)]
    args += ["-i", str(video), "-vn", "-ac", "1", "-ar", str(rate)]
    if af:
        args += ["-af", af]
    raw = subprocess.run(args + ["-f", "s16le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.int16).astype(np.float32)


def probe(video):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height,r_frame_rate:format=duration", "-of", "json", str(video)],
                         capture_output=True, check=True, text=True).stdout
    j = json.loads(out)
    s = j["streams"][0]
    num, den = s["r_frame_rate"].split("/")
    return int(s["width"]), int(s["height"]), float(num) / float(den), float(j["format"]["duration"])


def kicks(video, t0, dur, min_gap=0.40):
    """Kick onsets: rises in the energy of the sound under 120 Hz, at least min_gap apart."""
    x = ff_audio(video, t0, dur, af="lowpass=f=120")
    e = np.sqrt(np.convolve(x ** 2, np.ones(80) / 80, "same"))[::80]
    d = np.maximum(np.diff(e, prepend=e[0]), 0)
    thr = d.mean() + 2.0 * d.std()
    out, last = [], -9
    for i in range(1, len(d) - 1):
        if d[i] > thr and d[i] >= d[i - 1] and d[i] >= d[i + 1] and i * 0.01 - last >= min_gap:
            out.append(t0 + i * 0.01)
            last = i * 0.01
    return out


def scene_cuts(video, threshold=0.30):
    # 24 fps first: frame-generated 48 fps films carry blended in-between frames that split one cut in two
    err = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(video), "-an", "-vf",
                          f"fps=24,scale=224:-1,select='gt(scene,{threshold})',showinfo", "-f", "null", "-"],
                         capture_output=True, text=True, errors="replace").stderr
    return [round(float(m), 3) for m in re.findall(r"pts_time:([0-9.]+)", err)]


def audio_offset(film, ref, seconds=60.0, rate=4000):
    """Seconds to ADD to a time in ref to land on the same sound in film, and the correlation (0-1)."""
    x = ff_audio(film, 0, seconds, rate)
    y = ff_audio(ref, 0, seconds, rate)
    n = min(len(x), len(y))
    x, y = x[:n] - x[:n].mean(), y[:n] - y[:n].mean()
    size = 1 << int(math.ceil(math.log2(2 * n)))
    c = np.fft.irfft(np.fft.rfft(x, size) * np.conj(np.fft.rfft(y, size)), size)
    k = int(np.argmax(c))
    corr = float(c[k] / (np.linalg.norm(x) * np.linalg.norm(y) + 1e-9))
    if k > size // 2:
        k -= size
    return k / rate, corr


# ================================================================ measure
def cmd_measure(video, ref=None):
    W, H, fps, dur = probe(video)
    cuts = scene_cuts(video)
    ks = kicks(video, 0, dur)
    res = {"video": str(video), "size": [W, H], "fps": fps, "duration": round(dur, 3), "cuts": cuts,
           "kicks": [round(k, 2) for k in ks]}
    print(f"{W}x{H} {fps:g} fps {dur:.2f} s | {len(cuts)} cuts -> {len(cuts) + 1} shots | "
          f"{len(ks)} kicks (for tempo use the song stage's BPM, not these)")
    if ref:
        off, corr = audio_offset(video, ref)
        res["offset_from_ref"] = round(off, 3)
        res["offset_corr"] = round(corr, 3)
        print(f"offset: add {off:+.3f} s to {Path(ref).name} times (correlation {corr:.3f}"
              f"{'' if corr > 0.8 else ' -- LOW: not the same mix, time words by ear'})")
    out = Path.cwd() / (Path(video).stem + ".measure.json")
    out.write_text(json.dumps(res, indent=1), encoding="utf-8")
    print("wrote", out)


# ================================================================ cues
def cmd_cues(plan_path):
    plan_path = Path(plan_path)
    p = json.loads(plan_path.read_text(encoding="utf-8"))
    video = Path(p["video"])
    if not video.is_absolute():
        video = plan_path.parent / video
    W, H, fps, dur = probe(video)
    cuts = p.get("cuts")
    if cuts is None:
        print("measuring cuts ...")
        cuts = scene_cuts(video)
    edges = [0.0] + list(cuts) + [dur]
    worlds = p.get("worlds") or [""] * (len(edges) - 1)
    if len(worlds) != len(edges) - 1:
        sys.exit(f"{len(worlds)} worlds for {len(edges) - 1} shots: give one world per shot")
    shots = [dict(n=i + 1, a=edges[i], b=edges[i + 1], world=worlds[i]) for i in range(len(worlds))]

    def shot_at(t):
        return next((s for s in shots if s["a"] <= t < s["b"]), shots[-1])

    fx = [dict(a=f[0], b=f[1], kind=f[2], **(f[3] if len(f) > 3 else {})) for f in p.get("fx", [])]
    baked = p.get("baked", [])
    blocking = [(a, b, n) for a, b, n in baked] + [(f["a"], f["b"], f["kind"]) for f in fx if f["kind"] in BLOCKING]
    orbit, glitch = set(p.get("orbit", [])), set(p.get("glitch", []))
    scroll = set(p.get("scroll", []))
    default_style = p.get("default_style", "telop")
    glitch_worlds = set(p.get("glitch_worlds", []))
    gap = float(p.get("min_gap", 1.3))
    off = float(p.get("offset", 0.0))
    text, dropped, last = [], [], -9.0
    for t, word in sorted(((float(w[0]) + off, w[1]) for w in p["words"]), key=lambda q: q[0]):
        t = round(t, 2)
        style = "orbit" if word in orbit else ("glitch" if word in glitch else
                                                ("scroll" if word in scroll else default_style))
        shot = shot_at(t)
        if style == "glitch" and glitch_worlds and shot["world"] not in glitch_worlds:
            style = "telop"
        hit = next((n for a, b, n in blocking if a - 0.3 <= t <= b + 0.2), None)
        if hit:
            dropped.append((t, word, f"clashes with {hit}"))
            continue
        if t - last < gap:
            dropped.append((t, word, "too close to the previous word"))
            continue
        text.append(dict(t=t, word=word, style=style, shot=shot["n"], world=shot["world"]))
        last = t
    keep = {k: v for k, v in p.items() if k not in ("words", "fx", "cuts", "worlds")}
    cues = dict(keep, video=str(video), size=[W, H], fps=fps, duration=dur, shots=shots, fx=fx, text=text,
                dropped=dropped)
    out = plan_path.parent / "cues.json"
    out.write_text(json.dumps(cues, ensure_ascii=False, indent=1), encoding="utf-8")
    n = {s: sum(1 for x in text if x["style"] == s) for s in ("telop", "glitch", "orbit", "scroll")}
    print(f"{len(text)} text hits {n} | {len(dropped)} dropped")
    for d in dropped:
        print("  drop", d)
    print("wrote", out)


# ================================================================ burn
class Burn:
    def __init__(self, cues_path, yunet=None):
        self.dir = Path(cues_path).parent
        self.c = json.loads(Path(cues_path).read_text(encoding="utf-8"))
        c = self.c
        self.V = c["video"]
        self.W, self.H = c["size"]
        self.FPS = c["fps"]
        self.FB = self.W * self.H * 3
        self.BEAT = 60 / float(c.get("bpm", 120))
        self.BAR = 4 * self.BEAT
        self.fonts = dict(FONTS, **c.get("font_names", {}))
        self.fontsdir = c.get("fonts", "fonts")
        self.glow = c.get("glow", {})
        self.cuts = [s["a"] for s in c["shots"]] + [c["shots"][-1]["b"]]
        self.work = self.dir / "_post"
        self.work.mkdir(exist_ok=True)
        self.STAMP = "\\fscx128\\fscy128\\t(0,80,\\fscx94\\fscy94)\\t(80,150,\\fscx100\\fscy100)"
        self._size = {}
        self._sessions = None
        self.tail = 0.0
        self.yn = self._yunet(yunet)

    # ---------------------------------------------------------- optional models
    def _yunet(self, path):
        if path is None:
            for parent in Path(__file__).resolve().parents:
                hit = sorted((parent / "models" / "facedetection").glob("face_detection_yunet*.onnx"))
                if hit:
                    path = hit[-1]
                    break
        if not path or not Path(path).is_file():
            print("no YuNet face model found (--yunet): text placement ignores faces, orbit sits mid-frame")
            return None
        return cv2.FaceDetectorYN.create(str(path), "", (self.W, self.H), 0.7)

    def sessions(self):
        if self._sessions is None:
            try:
                from rembg import new_session
                self._sessions = (new_session("isnet-general-use"), new_session("u2net_human_seg"))
            except Exception as e:  # rembg missing or a model it cannot fetch
                print(f"rembg unavailable ({e.__class__.__name__}): no people matte; placement uses faces and "
                      "detail only, orbit is not tucked, colour isolation is skipped")
                self._sessions = False
        return self._sessions

    def mattes(self, fr, need_wide=True):
        s = self.sessions()
        if not s:
            return None, None
        from rembg import remove
        rgb = cv2.cvtColor(fr, cv2.COLOR_BGR2RGB)
        tight = np.array(remove(rgb, session=s[0], only_mask=True)).astype(np.float32) / 255
        wide = np.array(remove(rgb, session=s[1], only_mask=True)).astype(np.float32) / 255 if need_wide else None
        return tight, wide

    def faces(self, fr):
        if self.yn is None:
            return []
        _, f = self.yn.detect(fr)
        return [] if f is None else [tuple(map(int, r[:4])) for r in f]

    # ---------------------------------------------------------- frames
    def grab(self, t):
        cap = cv2.VideoCapture(self.V)
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, fr = cap.read()
        cap.release()
        return fr

    def busy_map(self, fr):
        """[people (faces weigh 3), detail] -- where text must not go, and where it would be hard to read."""
        W, H = self.W, self.H
        tight, wide = self.mattes(fr)
        if tight is None:
            people = np.zeros((H, W), np.float32)
        else:
            people = ((tight > 0.4) | (wide > 0.35)).astype(np.uint8)
            people = cv2.dilate(people, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (49, 49))).astype(np.float32)
        g = cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY).astype(np.float32)
        lap = np.abs(cv2.Laplacian(cv2.GaussianBlur(g, (0, 0), 1.2), cv2.CV_32F))
        edge = np.clip(cv2.GaussianBlur(lap, (0, 0), 10) / (np.percentile(lap, 99) * 0.25 + 1e-3), 0, 1)
        for x, y, w, h in self.faces(fr):
            cv2.rectangle(people, (x - w // 2, y - h // 2), (x + w + w // 2, y + h + h // 2), 3.0, -1)
        return np.stack([people, edge])

    def shot_at(self, t):
        return next((s for s in self.c["shots"] if s["a"] <= t < s["b"]), self.c["shots"][-1])

    def next_cut(self, t):
        return next((c for c in self.cuts if c > t + 1e-3), self.cuts[-1])

    # ---------------------------------------------------------- ASS
    @staticmethod
    def ts(t):
        t = max(0.0, t)
        return "%d:%02d:%05.2f" % (int(t // 3600), int(t % 3600 // 60), t % 60)

    def ev(self, a, b, tags, txt, layer=0):
        return f"Dialogue: {layer},{self.ts(a)},{self.ts(b)},B,,0,0,0,,{{{tags}}}{txt}"

    def head(self):
        return (f"[Script Info]\nScriptType: v4.00+\nPlayResX: {self.W}\nPlayResY: {self.H}\nWrapStyle: 2\n"
                "ScaledBorderAndShadow: yes\n\n[V4+ Styles]\n"
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
                "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
                "Alignment, MarginL, MarginR, MarginV, Encoding\n"
                f"Style: B,{self.fonts['base']},80,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,"
                "1,0,0,5,0,0,0,1\n\n[Events]\n"
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")

    def telop_events(self, a, b, txt, x, y, r, s, anim=True):
        st = self.STAMP if anim else ""
        base = f"\\an5\\pos({x},{y})\\frz{r}\\fn{self.fonts['telop']}\\fs{s}{st}"
        return [self.ev(a, b, base + "\\bord24\\3c&HFFFFFF&\\1c&HFFFFFF&\\shad9\\4c&H301010&\\4a&H40&", txt, 0),
                self.ev(a, b, base + "\\bord11\\3c&H2A10D8&\\1c&HFFFFFF&\\shad0", txt, 1),
                self.ev(a, b, base + f"\\bord0\\1c&H00F6FF&\\shad0\\clip(0,0,{self.W},{y})", txt, 2)]

    def glitch_events(self, a, b, txt, x, y, s):
        W, H, ev = self.W, self.H, self.ev
        out = []
        base = f"\\an5\\fn{self.fonts['glitch']}\\fs{s}\\bord0\\shad0"
        rng = np.random.default_rng(int(a * 100))
        f = 1 / self.FPS
        for i in range(4):                                  # 4 jitter frames on the hit
            dx, dy = rng.integers(-30, 30), rng.integers(-8, 8)
            t0, t1 = a + i * f, a + (i + 1) * f
            out += [ev(t0, t1, base + f"\\pos({x - 18 + dx},{y + dy})\\1c&H3020FF&\\alpha&H20&", txt, 0),
                    ev(t0, t1, base + f"\\pos({x + 18 - dx},{y - dy})\\1c&HFFE020&\\alpha&H20&", txt, 1),
                    ev(t0, t1, base + f"\\pos({x + dx // 2},{y})\\1c&HFFFFFF&", txt, 2)]
        t = a + 4 * f
        k = 0
        while t < b:                                        # settled split, slice band jumps every beat
            t1 = min(b, t + self.BEAT)
            band = y - s // 3 + (k * 37) % max(1, s // 2)
            out += [ev(t, t1, base + f"\\pos({x - 8},{y})\\1c&H3020FF&\\alpha&H30&", txt, 0),
                    ev(t, t1, base + f"\\pos({x + 8},{y + 2})\\1c&HFFE020&\\alpha&H30&", txt, 1),
                    ev(t, t1, base + f"\\pos({x},{y})\\1c&HFFFFFF&\\clip(0,0,{W},{band})", txt, 2),
                    ev(t, t1, base + f"\\pos({x + 24},{y})\\1c&HFFFFFF&\\clip(0,{band},{W},{band + 16})", txt, 2),
                    ev(t, t1, base + f"\\pos({x},{y})\\1c&HFFFFFF&\\clip(0,{band + 16},{W},{H})", txt, 2)]
            t, k = t1, k + 1
        return out

    def ass_filter(self, name):
        return f"ass=_post/{name}:fontsdir={self.fontsdir}"

    def text_box(self, kind, txt, s, r=0):
        """Rendered size of a word: burned once over black and measured."""
        W, H = self.W, self.H
        key = (kind, txt, s, r)
        if key not in self._size:
            if kind in self.FIXED_BOX:
                bw, bh = self.FIXED_BOX[kind]
                self._size[key] = (int(bw * s / 100), int(bh * s / 100))
                return self._size[key]
            if kind == "scroll":
                evs = [self.ev(0, 1, self.scroll_tags(W // 2, H // 2, s), txt, 0)]
            elif kind == "telop":
                evs = self.telop_events(0, 1, txt, W // 2, H // 2, r, s, anim=False)
            elif kind == "sfx":
                evs = self.sfx_events(0, 1, txt, W // 2, H // 2, r, s, "&HFFFFFF&", anim=False)
            else:
                evs = [self.ev(0, 1, f"\\an5\\pos({W // 2},{H // 2})\\fn{self.fonts['glitch']}\\fs{s}\\bord0", txt, 0)]
            (self.work / "_m.ass").write_text(self.head() + "\n".join(evs) + "\n", encoding="utf-8")
            raw = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=black:s={W}x{H}:d=0.1",
                                  "-vf", "format=bgr24," + self.ass_filter("_m.ass"), "-frames:v", "1",
                                  "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], cwd=self.dir, capture_output=True,
                                 check=True).stdout
            im = np.frombuffer(raw, np.uint8).reshape(H, W, 3)
            ys, xs = np.where(im.max(axis=2) > 20)
            if not len(xs):
                print(f"  WARNING: '{txt}' rendered blank -- is the {kind} font in {self.fontsdir}?")
            self._size[key] = (int(xs.max() - xs.min() + 24), int(ys.max() - ys.min() + 24)) if len(xs) else (200, 100)
            if kind == "scroll":                            # the trail + speed lines ride on the left
                self._size[key] = (self._size[key][0] + self.SCROLL_TRAIL, self._size[key][1])
        return self._size[key]

    def place(self, kind, txt, s, r, busy, taken, prefer):
        """Grid search for the clearest slot; shrinks 1.0 / 0.82 / 0.68 when nothing is clear."""
        W, H = self.W, self.H
        best = None
        for scale in (1.0, 0.82, 0.68):
            sz = int(s * scale)
            w, h = self.text_box(kind, txt, sz, r)
            b = busy[0].copy()
            for (x0, y0, x1, y1) in taken:
                b[max(0, y0):y1, max(0, x0):x1] = 3.0
            ii = cv2.integral(b)
            ie = cv2.integral(busy[1])
            for cy in range(h // 2 + 20, H - h // 2 - 20, 12):
                for cx in range(w // 2 + 20, W - w // 2 - 20, 12):
                    x0, y0 = cx - w // 2, cy - h // 2
                    m = (ii[y0 + h, x0 + w] - ii[y0, x0 + w] - ii[y0 + h, x0] + ii[y0, x0]) / (w * h)
                    e = (ie[y0 + h, x0 + w] - ie[y0, x0 + w] - ie[y0 + h, x0] + ie[y0, x0]) / (w * h)
                    bias = cy / H if prefer == "top" else 1 - cy / H
                    sc = m + 0.15 * e + 0.05 * bias - 0.04 * abs(cx - W / 2) / W
                    if best is None or sc < best[0]:
                        best = (sc, cx, cy, sz, m, w, h)
            if best is None:
                continue
            if best[4] < 0.03:
                break
        return best

    def build_text(self, start, end):
        front, log, taken_windows = [], [], []
        hits = [h for h in self.c["text"] if start <= h["t"] < end - 0.5]
        max_overlap = float(self.c.get("max_overlap", 0.12))
        for i, h in enumerate(hits):
            t, word, style = h["t"], h["word"], h["style"]
            if style == "orbit":
                continue
            dur = max(0.9, 2 * self.BEAT) if style == "telop" else (max(1.1, 3 * self.BEAT) if style == "scroll"
                                                                     else 1.2)
            a = t
            nc = self.next_cut(a)
            b = min(a + dur, nc) if nc - a >= 0.5 else a + dur
            samples = sorted({a + 0.05, (a + b) / 2, b - 0.05})
            busy = self.reserve_osd(np.max([self.busy_map(self.grab(x)) for x in samples], axis=0))
            taken = [box for (wa, wb, box) in taken_windows if wa < b and wb > a]
            n = len(word)
            if style == "telop":
                s = 112 if n <= 6 else (92 if n <= 10 else 76)
                r = (-7, 6, -5, 7)[i % 4]
            elif style == "scroll":
                s = int(h.get("size", 120 if n <= 6 else (96 if n <= 10 else 74)))
                r = 0
            else:
                s = 150 if n <= 6 else 118
                r = 0
            best = self.place(style, word, s, r, busy, taken, "top" if i % 2 == 0 else "bottom")
            if best is None or best[4] > max_overlap:
                ov = best[4] if best else 1.0
                log.append(f"{t:7.2f} {style:6s} {h['world']:8s} {word:16s} DROPPED: frame too crowded "
                           f"(overlap {ov:.3f})")
                continue
            sc, x, y, sz, ov, w, hh = best
            rel_a, rel_b = a - start, b - start
            if style == "scroll":
                front += self.scroll_events(rel_a, rel_b, word, x + self.SCROLL_TRAIL // 2, y, sz,
                                            (w - self.SCROLL_TRAIL) // 2)
            else:
                front += self.telop_events(rel_a, rel_b, word, x, y, r, sz) if style == "telop" else \
                    self.glitch_events(rel_a, rel_b, word, x, y, sz)
            taken_windows.append((a, b, (x - w // 2, y - hh // 2, x + w // 2, y + hh // 2)))
            log.append(f"{t:7.2f} {style:6s} {h['world']:8s} {word:16s} ({x},{y}) fs{sz} overlap {ov:.3f}")
        self.taken = taken_windows
        return front, log

    def build_counter(self, start, end):
        """A floor counter in a corner: a small dark LED panel whose readout changes on given times
        (plan "counter": {"floors": [[t, "1F"], ...], "flash": [t, ...], "flash_text": "うえ!", "corner": "tl"}).
        Hidden during blocking fx. Times are in film time (the plan offset is not applied)."""
        cfg = self.c.get("counter")
        if not cfg or not cfg.get("floors"):
            return [], []
        W, H, ev = self.W, self.H, self.ev
        floors = sorted((float(t), str(lab)) for t, lab in cfg["floors"])
        hide = [(f["a"], f["b"]) for f in self.c["fx"] if f["kind"] in BLOCKING] +                [(a, b) for a, b, _n in self.c.get("baked", [])]
        bw, bh = int(W * 0.17), int(H * 0.085)
        mx, my = int(W * 0.035), int(H * 0.05)
        corner = cfg.get("corner", "tl")
        x0 = mx if corner in ("tl", "bl") else W - mx - bw
        y0 = my if corner in ("tl", "tr") else H - my - bh
        amber, dim = "&H28AAFF&", "&H1A4A80&"
        fs = int(bh * 0.92)
        r = int(bh * 0.18)
        box = (f"m {r} 0 l {bw - r} 0 b {bw} 0 {bw} 0 {bw} {r} l {bw} {bh - r} b {bw} {bh} {bw} {bh} {bw - r} {bh} "
               f"l {r} {bh} b 0 {bh} 0 {bh} 0 {bh - r} l 0 {r} b 0 0 0 0 {r} 0")
        # visible spans: from each change to the next, minus hidden windows
        spans = []
        for i, (t, lab) in enumerate(floors):
            t1 = floors[i + 1][0] if i + 1 < len(floors) else float(self.c["duration"])
            a, b = max(t, start), min(t1, end)
            if b <= a:
                continue
            cuts = sorted([(ha, hb) for ha, hb in hide if ha < b and hb > a])
            cur = a
            for ha, hb in cuts:
                if ha > cur:
                    spans.append((cur, ha, lab, t >= start and cur == t))
                cur = max(cur, hb)
            if cur < b:
                spans.append((cur, b, lab, t >= start and cur == t))
        out, log = [], []
        for a, b, lab, fresh in spans:
            ra, rb = a - start, b - start
            out.append(ev(ra, rb, f"\\an7\\pos({x0},{y0})\\p1\\bord3\\3c{amber}\\1c&H0A0808&\\1a&H38&\\shad0", box, 4))
            tag = f"\\an4\\pos({x0 + int(bw * 0.08)},{y0 + bh // 2})\\fn{self.fonts['counter']}\\fs{fs}\\bord1\\3c{amber}\\shad0\\1c{amber}"
            if fresh:   # two dim frames, then lit: the readout ticking over
                f = 1 / self.FPS
                out.append(ev(ra, min(rb, ra + 2 * f), tag.replace(amber, dim), cfg.get("arrow", "▲") + " " + lab, 5))
                out.append(ev(min(rb, ra + 2 * f), rb, tag, cfg.get("arrow", "▲") + " " + lab, 5))
            else:
                out.append(ev(ra, rb, tag, cfg.get("arrow", "▲") + " " + lab, 5))
        flash_txt = cfg.get("flash_text", "うえ!")
        fz = int(H * 0.085)
        for t in cfg.get("flash", []):
            t = float(t)
            if not (start <= t < end) or any(ha - 0.2 <= t <= hb for ha, hb in hide):
                continue
            ra = t - start
            tag = (f"\\an7\\pos({x0},{y0 + bh + int(H * 0.015)})\\fn{self.fonts['counter_flash']}\\fs{fz}"
                   f"\\bord5\\3c&H0A0A0A&\\1c{amber}\\shad0{self.STAMP}\\t(500,800,\\alpha&HFF&)")
            out.append(ev(ra, ra + 0.8, tag, flash_txt, 6))
            log.append(f"{t:7.2f} counter  flash {flash_txt}")
        log.append(f"counter: {len(spans)} readout spans in {start:.1f}-{end:.1f}")
        return out, log

    # ---------------------------------------------------------- VCR on-screen display
    def build_osd(self, start, end):
        """A VCR on-screen display (plan "osd": {"states": [[t, "play"|"pause"], ...], "date": "AM 7:00  NOV.28",
        "play_hold": 2.5}). PAUSE stays up while paused; PLAY shows for play_hold s after each play. The tape
        counter (bottom right) runs only while playing. Top line hides in blocking fx; the bottom line also in
        baked windows. Film time (the plan offset is not applied)."""
        cfg = self.c.get("osd")
        if not cfg or not cfg.get("states"):
            return [], []
        W, H, ev = self.W, self.H, self.ev
        dur = float(self.c["duration"])
        states = sorted((float(t), s) for t, s in cfg["states"])
        block = [(f["a"], f["b"]) for f in self.c["fx"] if f["kind"] in BLOCKING]
        hide_bottom = block + [(a, b) for a, b, _n in self.c.get("baked", [])]
        fs = int(H * 0.06)
        mx, my = int(W * 0.036), int(H * 0.052)
        font = self.fonts["osd"]

        def txt(a, b, x, y, an, s, body, draw=False):
            out = []
            for a2, b2 in visible(max(a, start), min(b, end), hide):
                ra, rb = a2 - start, b2 - start
                base = f"\\an{an}\\fn{font}\\b1\\fs{s}\\bord0" + ("\\p1" if draw else "")
                for dx, dy, col, al, lay in ((3, 3, "&H000000&", "&H60&", 7), (-2, 0, "&H4646FF&", "&H50&", 8),
                                             (2, 0, "&HFFDC46&", "&H50&", 8), (0, 0, "&HFFFFFF&", "&H00&", 9)):
                    out.append(ev(ra, rb, base + f"\\pos({x + dx},{y + dy})\\1c{col}\\alpha{al}", body, lay))
            return out

        out, log = [], []
        icon_h = int(fs * 0.8)
        pause_icon = (f"m 0 0 l {icon_h // 4} 0 l {icon_h // 4} {icon_h} l 0 {icon_h} "
                      f"m {icon_h // 2} 0 l {icon_h // 2 + icon_h // 4} 0 l {icon_h // 2 + icon_h // 4} {icon_h} "
                      f"l {icon_h // 2} {icon_h}")
        play_icon = f"m 0 0 l {int(icon_h * 0.85)} {icon_h // 2} l 0 {icon_h}"
        hold = float(cfg.get("play_hold", 2.5))
        play_spans, played = [], 0.0
        for i, (t, s) in enumerate(states):
            t1 = states[i + 1][0] if i + 1 < len(states) else dur
            hide = block
            if s == "pause":
                out += txt(t, t1, mx, my, 7, 0, pause_icon, draw=True)
                out += txt(t, t1, mx + int(icon_h * 1.2), my - int(fs * 0.12), 7, fs, "PAUSE")
            else:
                b = min(t1, t + hold)
                out += txt(t, b, mx, my, 7, 0, play_icon, draw=True)
                out += txt(t, b, mx + int(icon_h * 1.2), my - int(fs * 0.12), 7, fs, "PLAY")
                play_spans.append((t, t1))
            log.append(f"{t:7.2f} osd      {s.upper()}")
        # bottom line: date + a tape counter that runs only while playing
        hide = hide_bottom
        fsb = int(fs * 0.75)
        yb = H - my
        if cfg.get("date"):
            out += txt(0, dur, mx, yb, 1, fsb, cfg["date"])

        def counter(t):
            return sum(max(0.0, min(t, b) - a) for a, b in play_spans)

        marks = sorted({0.0, dur} | {a for a, b in play_spans} | {b for a, b in play_spans})
        for a, b in play_spans:                          # every counter second ticks over while playing
            k = math.floor(counter(a)) + 1
            while True:
                tt = a + (k - counter(a))
                if tt >= b:
                    break
                marks.append(tt)
                k += 1
        marks = sorted(set(m for m in marks if 0 <= m <= dur))
        for a, b in zip(marks, marks[1:]):
            if b <= start or a >= end:
                continue
            c = int(counter(a + 1e-4))
            out += txt(a, b, W - mx, yb, 3, fsb, "SP %d:%02d:%02d" % (c // 3600, c % 3600 // 60, c % 60))
        log.append(f"osd: {len(states)} states, tape counter runs {sum(b - a for a, b in play_spans):.1f} s")
        return out, log

    def reserve_osd(self, busy):
        """Keep words and labels off the OSD's top-left readout and its bottom line, and off the stage map band."""
        if self.c.get("osd"):
            busy = busy.copy()
            busy[0, :int(self.H * 0.15), :int(self.W * 0.24)] = 3.0
            busy[0, int(self.H * 0.86):, :] = 3.0
        if self.c.get("stagemap"):
            busy = busy.copy()
            busy[0, :int(self.H * 0.15), :] = 3.0
        return busy

    # ---------------------------------------------------------- manga sound-effect words
    def sfx_events(self, a, b, txt, x, y, r, s, col, anim=True):
        st = self.STAMP if anim else ""
        base = f"\\an5\\pos({x},{y})\\frz{r}\\fn{self.fonts['sfx']}\\fs{s}{st}"
        return [self.ev(a, b, base + "\\bord16\\3c&H101010&\\1c&H101010&\\shad7\\4c&H000000&\\4a&H70&", txt, 0),
                self.ev(a, b, base + f"\\bord0\\1c{col}\\shad0", txt, 1)]

    def build_sfx(self, start, end, taken_windows):
        """Plan "sfx": [[t, "シーン", {"vertical": true, "color": "&HFFFFFF&", "size": 130, "rot": 0, "dur": 1.4}]].
        Placed like a telop: never over people or faces; dropped when the frame is too crowded. Film time."""
        out, log = [], []
        for item in self.c.get("sfx", []):
            t, word = float(item[0]), item[1]
            o = item[2] if len(item) > 2 else {}
            if not (start <= t < end - 0.3):
                continue
            txt = "\\N".join(word) if o.get("vertical") else word
            a = t
            nc = self.next_cut(a)
            b = min(a + float(o.get("dur", 1.2)), nc) if nc - a >= 0.5 else a + float(o.get("dur", 1.2))
            busy = self.reserve_osd(np.max([self.busy_map(self.grab(x)) for x in sorted({a + 0.05, (a + b) / 2, b - 0.05})],
                                           axis=0))
            taken = [box for (wa, wb, box) in taken_windows if wa < b and wb > a]
            r = float(o.get("rot", 0 if o.get("vertical") else 8))
            best = self.place("sfx", txt, int(o.get("size", 130)), r, busy, taken, o.get("prefer", "top"))
            if best is None or best[4] > float(self.c.get("max_overlap", 0.12)):
                log.append(f"{t:7.2f} sfx      {word:16s} DROPPED: frame too crowded")
                continue
            sc, x, y, sz, ov, w, hh = best
            out += self.sfx_events(a - start, b - start, txt, x, y, r, sz, o.get("color", "&H00E6FF&"))
            taken_windows.append((a, b, (x - w // 2, y - hh // 2, x + w // 2, y + hh // 2)))
            log.append(f"{t:7.2f} sfx      {word:16s} ({x},{y}) fs{sz} overlap {ov:.3f}")
        return out, log

    # ---------------------------------------------------------- game HUD set (scroll, stage map, chevrons, volume, next)
    SCROLL_TRAIL = 150
    FIXED_BOX = {"chevron": (347, 147), "vol": (330, 90), "next": (600, 190)}   # at size 100
    CREAM, NAVY, YELLOW, AMBER = "&HE6F7FF&", "&H281814&", "&H40D6FF&", "&H3CC4FF&"

    @staticmethod
    def _circle(r):
        k = 0.5523 * r
        c = r
        return (f"m {c} 0 b {c + k:.1f} 0 {2 * c} {c - k:.1f} {2 * c} {c} b {2 * c} {c + k:.1f} {c + k:.1f} {2 * c} "
                f"{c} {2 * c} b {c - k:.1f} {2 * c} 0 {c + k:.1f} 0 {c} b 0 {c - k:.1f} {c - k:.1f} 0 {c} 0")

    @staticmethod
    def _rect(w, h):
        return f"m 0 0 l {w} 0 l {w} {h} l 0 {h}"

    def _rrect(self, w, h, r):
        return (f"m {r} 0 l {w - r} 0 b {w} 0 {w} 0 {w} {r} l {w} {h - r} b {w} {h} {w} {h} {w - r} {h} "
                f"l {r} {h} b 0 {h} 0 {h} 0 {h - r} l 0 {r} b 0 0 0 0 {r} 0")

    def hud_hide(self, extra=()):
        return [(f["a"], f["b"]) for f in self.c["fx"] if f["kind"] in BLOCKING] + \
            [(a, b) for a, b, _n in self.c.get("baked", [])] + [tuple(w) for w in extra]

    def scroll_tags(self, x, y, s):
        return f"\\an5\\pos({x},{y})\\fn{self.fonts['scroll']}\\fs{s}\\bord{max(4, s // 18)}\\3c{self.NAVY}\\1c{self.CREAM}\\shad0"

    def scroll_events(self, a, b, txt, x, y, s, hw=None):
        """Slides in from the left at her speed (0.18 s, ghost trail + speed lines), drifts right, exits right."""
        ev, out = self.ev, []
        tin, tout = 0.18, 0.2
        base = f"\\an5\\fn{self.fonts['scroll']}\\fs{s}\\shad0"
        bord = f"\\bord{max(4, s // 18)}\\3c{self.NAVY}\\1c{self.CREAM}"
        hold_a, hold_b = a + tin, max(a + tin + 0.05, b - tout)
        out.append(ev(a, hold_a, base + bord + f"\\move({x - 260},{y},{x},{y})", txt, 3))
        out.append(ev(hold_a, hold_b, base + bord + f"\\move({x},{y},{x + 30},{y})", txt, 3))
        out.append(ev(hold_b, b, base + bord + f"\\move({x + 30},{y},{x + 240},{y})\\fad(0,{int(tout * 1000)})", txt, 3))
        hw = hw if hw is not None else int(s * 1.5)
        for k, al in ((-120, "C8"), (-75, "A0"), (-35, "70")):         # ghost trail, gone by 0.4 s
            out.append(ev(a, a + 0.4, base + f"\\bord0\\1c&HFFFFFF&\\alpha&H{al}&\\move({x - 260 + k},{y},{x + k},{y},0,180)"
                          f"\\fad(0,220)", txt, 2))
        lw = self.SCROLL_TRAIL - 20
        for i in range(5):                                              # speed lines just behind the word's left edge
            yy = y - int(s * 0.32) + i * int(s * 0.17)
            xe = x - hw - 12 - lw
            out.append(ev(a, a + 0.45, f"\\an7\\p1\\bord0\\shad0\\1c&HFFFFFF&\\alpha&H88&\\move({xe - 260},{yy},"
                          f"{xe},{yy},0,180)\\fad(0,250)", self._rect(lw, 3), 1))
        return out

    def build_stagemap(self, start, end):
        """Plan "stagemap": {"visits": [[t, "CROSSING"], ...], "hide": [[a, b], ...]} in film time. A thin bar along
        the top; her dot crosses it over the whole film; a tick per visit lights when she arrives, and a
        "STAGE n NAME" tag slides in under it for 1.6 s. Hidden in blocking fx, baked windows and "hide"."""
        cfg = self.c.get("stagemap")
        if not cfg or not cfg.get("visits"):
            return [], []
        W, H, ev = self.W, self.H, self.ev
        dur = float(cfg.get("end", self.c["duration"]))       # the dot reaches the bar's end here
        visits = sorted((float(t), str(n)) for t, n in cfg["visits"])
        hide = self.hud_hide(cfg.get("hide", []))
        x0, x1, yb = int(W * 0.09), int(W * 0.91), int(H * 0.06)

        def X(t):
            return x0 + (x1 - x0) * min(max(t / dur, 0), 1)
        marks = sorted({start, end} | {t for t, _ in visits if start < t < end})
        out, log = [], []
        for ma, mb in zip(marks, marks[1:]):
            for a, b in visible(ma, mb, hide):
                ra, rb = a - start, b - start
                out.append(ev(ra, rb, f"\\an7\\pos({x0 - 16},{yb - 22})\\p1\\bord0\\shad0\\1c&H1E0E0A&\\alpha&H87&",
                              self._rrect(x1 - x0 + 32, 44, 10), 4))
                out.append(ev(ra, rb, f"\\an7\\pos({x0},{yb - 1})\\p1\\bord0\\shad0\\1c&HFFFFFF&\\alpha&H37&",
                              self._rect(x1 - x0, 3), 5))
                for tv, _n in visits:
                    lit = tv <= a + 1e-3
                    out.append(ev(ra, rb, f"\\an7\\pos({X(tv) - 7:.0f},{yb - 7})\\p1\\bord0\\shad0"
                                  f"\\1c{self.AMBER if lit else '&H786459&'}", self._circle(7), 6))
                out.append(ev(ra, rb, f"\\an7\\move({X(a) - 11:.0f},{yb - 11},{X(b) - 11:.0f},{yb - 11})\\p1\\bord3"
                              f"\\3c{self.NAVY}\\1c&HFFFFFF&\\shad0", self._circle(11), 7))
        fs = int(H * 0.037)
        for n, (tv, name) in enumerate(visits, 1):
            if not (start <= tv < end):
                continue
            label = f"STAGE {n}  {name}"
            spans = visible(tv, min(tv + 1.6, end), hide)
            if not spans or spans[0][0] > tv + 0.05:
                log.append(f"{tv:7.2f} stage    {label} hidden")
                continue
            tx = int(min(max(X(tv) - fs * 2, 20), W - len(label) * fs * 1.02 - 20))
            a, b = spans[0]
            out.append(ev(a - start, b - start, f"\\an7\\move({tx - 60},{yb + 30},{tx},{yb + 30},0,200)\\fn{self.fonts['hud']}"
                          f"\\fs{fs}\\bord5\\3c{self.NAVY}\\1c{self.YELLOW}\\shad0\\fad(120,250)", label, 8))
            log.append(f"{tv:7.2f} stage    {label}")
        return out, log

    def _place_fixed(self, kind, a, b, size, prefer, label):
        busy = self.reserve_osd(np.max([self.busy_map(self.grab(x)) for x in sorted({a + 0.05, (a + b) / 2, b - 0.05})],
                                       axis=0))
        taken = [box for (wa, wb, box) in getattr(self, "taken", []) if wa < b and wb > a]
        best = self.place(kind, label, size, 0, busy, taken, prefer)
        if best is None or best[4] > float(self.c.get("max_overlap", 0.12)):
            return None
        sc, x, y, sz, ov, w, h = best
        self.taken = getattr(self, "taken", []) + [(a, b, (x - w // 2, y - h // 2, x + w // 2, y + h // 2))]
        return x - w // 2, y - h // 2, sz / 100, ov

    def build_chevrons(self, start, end):
        """Plan "chevrons": [[t, {"label": "みぎへ", "beats": 3}], ...] film time: three arrows light left -> right,
        one per beat, then hold a beat and go; placed off people."""
        W, H, ev, out, log = self.W, self.H, self.ev, [], []
        for item in self.c.get("chevrons", []):
            t = float(item[0])
            o = item[1] if len(item) > 1 else {}
            if not (start <= t < end - 0.3):
                continue
            n = int(o.get("beats", 3))
            a = t
            b = min(a + (n + 1) * self.BEAT, self.next_cut(a) if self.next_cut(a) - a > 1.0 else a + 9)
            pl = self._place_fixed("chevron", a, b, int(o.get("size", 100)), o.get("prefer", "top"), "chev")
            if pl is None:
                log.append(f"{t:7.2f} chevrons DROPPED: frame too crowded")
                continue
            bx, by, k, ov = pl
            for i in range(n):
                cx = bx + int((10 + i * 105) * k)
                pts = [(0, 14), (35, 14), (77, 56), (35, 98), (0, 98), (42, 56)]
                d = "m " + " l ".join(f"{int(px * k)} {int(py * k)}" for px, py in pts)
                ti = a + i * self.BEAT
                out.append(ev(a - start, ti - start, f"\\an7\\pos({cx},{by})\\p1\\bord{max(2, int(4 * k))}\\3c{self.NAVY}"
                              f"\\1c&H786459&\\alpha&H90&\\shad0", d, 4))
                out.append(ev(ti - start, b - start, f"\\an7\\pos({cx},{by})\\p1\\bord{max(2, int(4 * k))}\\3c{self.NAVY}"
                              f"\\1c{self.YELLOW}\\shad0\\t(0,90,\\1c&HFFFFFF&)\\t(90,200,\\1c{self.YELLOW})\\fad(0,180)", d, 5))
            if o.get("label", "みぎへ"):
                out.append(ev(a - start, b - start, f"\\an7\\pos({bx + int(14 * k)},{by + int(108 * k)})\\fn{self.fonts['scroll']}"
                              f"\\fs{int(30 * k)}\\bord{max(2, int(4 * k))}\\3c{self.NAVY}\\1c&HFFFFFF&\\shad0\\fad(80,180)",
                              o.get("label", "みぎへ"), 5))
            log.append(f"{t:7.2f} chevrons at ({bx},{by}) x{k:.2f} overlap {ov:.3f}")
        return out, log

    def build_volume(self, start, end):
        """Plan "volume": [[hush_t, go_t], ...] film time: a game volume meter drains to mute on the しーっ and slams
        to MAX in the red on "Go!" (held 1.3 s). Each half is placed off people over its own stretch."""
        ev, out, log = self.ev, [], []
        for hush, go in self.c.get("volume", []):
            hush, go = float(hush), float(go)
            if not (start <= hush < end):
                continue
            for a, b, mode in ((hush, go, "hush"), (go, min(go + 1.3, end), "max")):
                if b - a < 0.2:
                    continue
                pl = self._place_fixed("vol", a, b, int(self.c.get("volume_size", 115)), "bottom", "vol")
                if pl is None:
                    log.append(f"{a:7.2f} volume   {mode} DROPPED: frame too crowded")
                    continue
                x, y, k, ov = pl
                ra, rb = a - start, b - start
                fade = "\\fad(0,250)" if mode == "max" else ""
                out.append(ev(ra, rb, f"\\an7\\pos({x},{y})\\p1\\bord0\\shad0\\1c&H1E0E0A&\\alpha&H69&{fade}",
                              self._rrect(int(330 * k), int(90 * k), 12), 4))
                out.append(ev(ra, rb, f"\\an7\\pos({x + int(14 * k)},{y + int(12 * k)})\\fn{self.fonts['hud']}\\fs{int(18 * k)}"
                              f"\\bord3\\3c{self.NAVY}\\1c&HFFFFFF&\\shad0{fade}", "VOL", 5))
                lab = "しーっ" if mode == "hush" else "MAX"
                font = self.fonts["scroll"] if mode == "hush" else self.fonts["hud"]
                out.append(ev(ra, rb, f"\\an7\\pos({x + int(14 * k)},{y + int(42 * k)})\\fn{font}\\fs{int((24 if mode == 'hush' else 19) * k)}"
                              f"\\bord3\\3c{self.NAVY}\\1c&HFFFFFF&\\shad0{fade}" + (self.STAMP if mode == "max" else ""), lab, 5))
                for i in range(12):
                    bar = self._rect(int(14 * k), int((14 + 3 * i) * k))
                    bx, by = x + int((80 + i * 20) * k), y + int((60 - 3 * i) * k)
                    on_col = self.YELLOW if i < 9 else "&H3C50FF&"
                    dim = f"\\an7\\pos({bx},{by})\\p1\\bord0\\shad0\\1c&H604E46&\\alpha&H38&"
                    lit = f"\\an7\\pos({bx},{by})\\p1\\bord0\\shad0\\1c{on_col}"
                    if mode == "hush":                         # full, then drains from the top on the しーっ
                        off = a + 0.25 + (11 - i) * 0.05
                        out.append(ev(ra, off - start, lit, bar, 6))
                        out.append(ev(off - start, rb, dim, bar, 6))
                    else:                                      # slams up bar by bar in 0.18 s
                        on = a + i * 0.015
                        out.append(ev(ra, on - start, dim, bar, 6))
                        out.append(ev(on - start, rb, lit + "\\t(0,60,\\1c&HFFFFFF&)\\t(60,160,\\1c" + on_col + ")" + fade, bar, 6))
                log.append(f"{a:7.2f} volume   {mode} at ({x},{y}) overlap {ov:.3f}")
        return out, log

    def build_nextcard(self, start, end):
        """Plan "nextcard": {"t": 161.2, "b": 163.1, "text": "つぎ", "sub": "NEXT STAGE"} film time: slides in from
        the left after she leaves; the arrow nudges right on every beat."""
        cfg = self.c.get("nextcard")
        if not cfg:
            return [], []
        a, b = float(cfg["t"]), float(cfg.get("b", self.c["duration"]))
        if not (start <= a < end):
            return [], []
        b = min(b, end)
        pl = self._place_fixed("next", a, b, 100, "bottom", "next")
        if pl is None:
            return [], [f"{a:7.2f} nextcard DROPPED: frame too crowded"]
        x, y, k, ov = pl
        ev, out = self.ev, []
        fs = int(110 * k)
        ra, rb = a - start, b - start
        word = cfg.get("text", "つぎ")
        tw = fs * len(word)
        ty = y + int(42 * k)
        out.append(ev(ra, rb, f"\\an7\\move({x - 200},{ty},{x},{ty},0,250)\\fn{self.fonts['scroll']}\\fs{fs}\\bord{int(7 * k)}"
                      f"\\3c{self.NAVY}\\1c&HFFFFFF&\\shad0\\fad(150,0)", word, 5))
        out.append(ev(ra + 0.1, rb, f"\\an7\\move({x - 140},{y},{x + int(8 * k)},{y},0,250)\\fn{self.fonts['hud']}"
                      f"\\fs{int(22 * k)}\\bord4\\3c{self.NAVY}\\1c{self.YELLOW}\\shad0\\fad(150,0)", cfg.get("sub", "NEXT STAGE"), 5))
        ax = x + tw + int(24 * k)
        arrow = (f"m 0 {int(30 * k)} l {int(60 * k)} {int(30 * k)} l {int(60 * k)} 0 l {int(110 * k)} {int(50 * k)} "
                 f"l {int(60 * k)} {int(100 * k)} l {int(60 * k)} {int(70 * k)} l 0 {int(70 * k)}")
        ay = ty + int(8 * k)
        t = a + 0.25
        out.append(ev(ra, t - start, f"\\an7\\move({ax - 200},{ay},{ax},{ay})\\p1\\bord{int(6 * k)}\\3c{self.NAVY}"
                      f"\\1c&HFFFFFF&\\shad0\\fad(150,0)", arrow, 6))
        while t < b:                                          # nudge right on the beat, ease back
            t1 = min(b, t + self.BEAT)
            out.append(ev(t - start, t1 - start, f"\\an7\\move({ax + int(22 * k)},{ay},{ax},{ay},0,{int(self.BEAT * 700)})"
                          f"\\p1\\bord{int(6 * k)}\\3c{self.NAVY}\\1c&HFFFFFF&\\shad0", arrow, 6))
            t = t1
        return out, [f"{a:7.2f} nextcard at ({x},{y}) x{k:.2f} overlap {ov:.3f}"]

    # ---------------------------------------------------------- museum labels on frozen people
    def track_labels(self, start, end):
        """Plan "labels": [{"a": 22.1, "b": 24.6, "items": [["MID-YAWN", "No.1 / FROZEN", 108], ...]}] where the
        number is the face's x at "a" (from a still). Boxes sit still in space clear of people over the whole
        window; the leader line follows each tracked head. Returns per-frame draw lists keyed by frame index."""
        from PIL import ImageFont
        W, H, FPS = self.W, self.H, self.FPS
        frames, log = {}, []
        fdir = self.dir / self.fontsdir

        def font(names, size):
            for n in names:
                for p in list(fdir.glob(n)) + [Path("C:/Windows/Fonts") / n]:
                    if p.is_file():
                        return ImageFont.truetype(str(p), size)
            return ImageFont.load_default()
        big = font(["BebasNeue-Regular.ttf"], int(H * 0.044))
        small = font(["consolab.ttf", "consola.ttf"], int(H * 0.021))
        for L in self.c.get("labels", []):
            a, b = float(L["a"]), float(L["b"])
            if b <= start or a >= end:
                continue
            cap = cv2.VideoCapture(self.V)
            cap.set(cv2.CAP_PROP_POS_MSEC, a * 1000)
            n = int(round((b - a) * FPS))
            pos = {i: None for i in range(len(L["items"]))}
            tracks, lost = [], {i: 0 for i in pos}
            for k in range(n):
                ok, fr = cap.read()
                if not ok:
                    break
                if k % 2 == 0:
                    fs = [(x + w / 2, y + h / 2, w) for x, y, w, h in self.faces(fr)]
                    for i, it in enumerate(L["items"]):
                        ref = pos[i] if pos[i] is not None else (float(it[2]), None, 0)
                        cand = [f for f in fs if abs(f[0] - ref[0]) < (90 if pos[i] is not None else 120)
                                and (ref[1] is None or abs(f[1] - ref[1]) < 120)]
                        if cand:
                            f = min(cand, key=lambda q: abs(q[0] - ref[0]))
                            pos[i] = f if pos[i] is None else tuple(0.5 * p + 0.5 * q for p, q in zip(pos[i], f))
                            lost[i] = 0
                        else:
                            lost[i] += 2
                tracks.append({i: (pos[i] if pos[i] is not None and lost[i] < 0.3 * FPS else None) for i in pos})
            cap.release()
            bw_ = {i: int(max(big.getlength(it[0]), small.getlength(it[1])) + 28) for i, it in enumerate(L["items"])}
            bh = int(H * 0.044 + H * 0.021 + 22)
            found = {i for tr in tracks for i, v in tr.items() if v is not None}
            for i, it in enumerate(L["items"]):
                log.append(f"{a:7.2f} label    {it[0]:16s} " + ("pinned above the tracked head" if i in found else
                                                                 f"DROPPED: face never found near x={it[2]}"))
            f0 = int(round((a - start) * FPS))
            top = int(H * 0.15)
            for k, tr in enumerate(tracks):
                items, placed = [], []
                for j, i in enumerate(sorted(found)):
                    head = tr[i]
                    t_in = k / FPS - 0.12 * j
                    if head is None or t_in < 0:
                        continue
                    hx, hy, fw = head
                    bw = bw_[i]
                    x0 = int(min(max(hx - bw / 2, 16), W - bw - 16))
                    y0 = int(hy - 0.55 * fw - 30 - bh)               # a short stub above the head
                    if x0 < W * 0.24 and y0 < top:
                        y0 = top                                     # clear of the PAUSE readout
                    if y0 < 8 or y0 + bh > H * 0.86:
                        continue
                    box = (x0, y0, bw, bh)
                    faces_hit = any(abs(f[0] - (x0 + bw / 2)) < bw / 2 + f[2] / 2 and y0 < f[1] + f[2] * 1.2
                                    and y0 + bh > f[1] - f[2] * 0.2 for f in tr.values() if f is not None)
                    if faces_hit or any(x0 < q[0] + q[2] and q[0] < x0 + bw and y0 < q[1] + q[3] and q[1] < y0 + bh
                                        for q in placed):
                        continue
                    placed.append(box)
                    al = min(1.0, t_in / 0.08, (b - a - k / FPS) / 0.2)
                    items.append((box, (hx, hy - 0.55 * fw), L["items"][i][0], L["items"][i][1], al))
                frames[f0 + k] = items
        return frames, (big, small), log

    def draw_labels(self, fr, items, fonts):
        from PIL import Image, ImageDraw
        big, small = fonts
        ov = Image.new("RGBA", (self.W, self.H), (0, 0, 0, 0))
        d = ImageDraw.Draw(ov)
        alpha = max(al for *_, al in items)
        for (x0, y0, bw, bh), head, t1, t2, al in items:
            A = int(255 * al)
            if head is not None:
                hx, hy = int(head[0]), int(head[1] - 6)
                ex = min(max(hx, x0 + 8), x0 + bw - 8)
                ey = y0 + bh if y0 + bh < hy else y0
                d.line([(hx, hy), (ex, ey)], fill=(255, 255, 255, A), width=3)
                d.ellipse([hx - 6, hy - 6, hx + 6, hy + 6], fill=(255, 255, 255, A), outline=(0, 0, 0, A))
            d.rectangle([x0, y0, x0 + bw, y0 + bh], fill=(250, 248, 240, A), outline=(20, 20, 20, A), width=2)
            d.text((x0 + 12, y0 + 4), t1, font=big, fill=(20, 20, 20, A))
            d.text((x0 + 12, y0 + bh - small.size - 6), t2, font=small, fill=(120, 30, 30, A))
        if alpha <= 0:
            return fr
        o = np.array(ov).astype(np.float32)
        m = o[..., 3:4] / 255
        rgb = o[..., [2, 1, 0]]
        return (fr.astype(np.float32) * (1 - m) + rgb * m).astype(np.uint8)

    # ---------------------------------------------------------- tape fx
    def tape_cut(self, fr, t, a, b, seed):
        """VHS head-switch on a cut: rows wobble, a noisy band at the bottom, chroma slips, a small vertical jump.
        Strongest at the window's middle (put the cut there)."""
        W, H = self.W, self.H
        p = (t - a) / (b - a)
        k = math.sin(math.pi * min(max(p, 0), 1))
        rng = np.random.default_rng(seed + int(t * 1000))
        ys = np.arange(H, dtype=np.float32)
        dx = k * (14 * np.sin(ys * 0.045 + t * 60) + 5 * rng.standard_normal(H))
        band = ys > H * (1 - 0.08 * k - 0.02)
        dx[band] += k * (60 + 40 * rng.random())
        mapx = (np.arange(W, dtype=np.float32)[None, :] - dx[:, None]).astype(np.float32)
        mapy = np.repeat(((ys + k * H * 0.03 * (rng.random() - 0.3)) % H)[:, None], W, axis=1).astype(np.float32)
        out = cv2.remap(fr, mapx, mapy, cv2.INTER_LINEAR, borderMode=cv2.BORDER_WRAP)
        bb, gg, rr = cv2.split(out)
        s = int(round(8 * k))
        out = cv2.merge([np.roll(bb, s, axis=1), gg, np.roll(rr, -s, axis=1)])
        o = out.astype(np.float32)
        o[band] = o[band] * 0.6 + rng.random((int(band.sum()), W, 1)) * 170 * k
        for _ in range(int(6 * k)):
            y = int(rng.integers(0, H - 3))
            o[y:y + int(rng.integers(1, 4))] = o[y:y + 3].mean() * 0.3 + 200 * rng.random((1, W, 1))
        g = o.mean(axis=2, keepdims=True)
        o = o * (1 - 0.35 * k) + g * 0.35 * k
        return np.clip(o * (1 + 0.15 * k * math.sin(t * 90)), 0, 255).astype(np.uint8)

    def crt_off(self, fr, t, a, b):
        """The set switching off: the picture squashes to a bright line, the line to a dot, the dot fades."""
        W, H = self.W, self.H
        p = (t - a) / (b - a)
        out = np.zeros_like(fr, dtype=np.float32)
        if p < 0.45:
            q = p / 0.45
            h = max(3, int(H * (1 - q) ** 2.2))
            gain = 1 + 1.6 * q
            sq = cv2.resize(fr, (W, h), interpolation=cv2.INTER_AREA).astype(np.float32) * gain
            y0 = (H - h) // 2
            out[y0:y0 + h] = sq
        elif p < 0.72:
            q = (p - 0.45) / 0.27
            w = max(6, int(W * (1 - q) ** 1.8))
            x0 = (W - w) // 2
            out[H // 2 - 2:H // 2 + 2, x0:x0 + w] = 255
            out = cv2.GaussianBlur(out, (0, 0), 3) * 1.6 + out
        elif p < 1.0:
            q = (p - 0.72) / 0.28
            r = max(1, int(7 * (1 - q)))
            cv2.circle(out, (W // 2, H // 2), r, (255, 255, 255), -1)
            out = (cv2.GaussianBlur(out, (0, 0), 6) * 2.5 + out) * (1 - q)
        return np.clip(out, 0, 255).astype(np.uint8)

    def build_orbits(self, start, end):
        """Per-frame ring events round the singer's neck: (front, back, frame ranges that need a matte)."""
        W, H, FPS, BAR, ev = self.W, self.H, self.FPS, self.BAR, self.ev
        front, back, ranges = [], [], []
        hooks = [h for h in self.c["text"] if h["style"] == "orbit" and start <= h["t"] < end - 0.5]
        words = [h["word"] for h in self.c["text"] if h["style"] == "orbit"]
        ring = list(self.c.get("ring") or (" " + " ・ ".join(dict.fromkeys(words)) + " ・ "))
        n = len(ring)
        for h in hooks:
            t0 = h["t"]
            nc = self.next_cut(t0)
            if nc - t0 < 0.35:
                t0 = nc                                     # snap the ring onto the new shot
            t1 = min(t0 + 2 * BAR, end)
            glow = self.glow.get(self.shot_at(t0 + 0.1)["world"], "&HFFFFFF&")
            cap = cv2.VideoCapture(self.V)
            cap.set(cv2.CAP_PROP_POS_MSEC, t0 * 1000)
            fx = None
            for k in range(int((t1 - t0) * FPS)):
                ok, fr = cap.read()
                if not ok:
                    break
                if k % 4 == 0:
                    fs = self.faces(fr)
                    if fs:
                        x, y, w, hh = max(fs, key=lambda q: q[2] * q[3])
                        c = (x + w / 2, y + hh * 1.15, max(w * 3.0, 240))     # neck height, ~3 faces wide
                        fx = c if fx is None else tuple(0.7 * p + 0.3 * q for p, q in zip(fx, c))
                if fx is None:
                    fx = (W / 2, H * 0.42, 260)
                cx, cy, rx = fx
                tt = k / FPS
                grow = min(1.0, tt / 0.15)
                out_t = (t1 - t0) - tt
                exitk = 1.0 if out_t > 0.25 else out_t / 0.25
                rxx = rx * (0.6 + 0.4 * grow) * (1 + 0.5 * (1 - exitk))
                ry = rxx * 0.17
                phase = 2 * math.pi * tt / BAR * 0.5
                a_ = (t0 - start) + tt
                b_ = a_ + 1 / FPS
                for i, ch in enumerate(ring):
                    if ch == " ":
                        continue
                    ang = math.pi - 2 * math.pi * (i + 0.5) / n + phase     # reads left to right across the front
                    x = cx + rxx * math.cos(ang)
                    y = cy + ry * math.sin(ang)
                    fr_side = math.sin(ang)
                    s = int(max(30, (52 + 30 * fr_side) * (rxx / 260) ** 0.5) * (0.5 + 0.5 * grow))
                    if s < 8:
                        continue
                    dx, dy = -rxx * math.sin(ang), ry * math.cos(ang)
                    rot = max(-30.0, min(30.0, -math.degrees(math.atan(dy / dx)) if abs(dx) > 1e-6 else 0.0))
                    al = max(int(255 * (1 - exitk)), 0x00 if fr_side > -0.05 else 0x50)
                    font = self.fonts["orbit_jp"] if ord(ch) > 255 else self.fonts["orbit"]
                    tags = f"\\an5\\pos({x:.0f},{y:.0f})\\fn{font}\\fs{s}\\frz{rot:.1f}\\alpha&H{al:02X}&"
                    tgt = front if fr_side > -0.05 else back
                    tgt.append(ev(a_, b_, tags + f"\\bord5\\blur6\\3c{glow}\\1c{glow}", ch, 0))
                    tgt.append(ev(a_, b_, tags + f"\\bord2\\3c{glow}\\1c&HFFFFFF&", ch, 1))
            cap.release()
            ranges.append((t0, t1))
        return front, back, ranges

    # ---------------------------------------------------------- pixel fx
    def kaleido(self, fr, t, zoom=2.3, spin=0.6):
        W, H = self.W, self.H
        big = cv2.resize(fr, (int(W * zoom), int(H * zoom)))
        M = cv2.getRotationMatrix2D((big.shape[1] / 2, big.shape[0] / 2), math.degrees(spin * t), 1.0)
        big = cv2.warpAffine(big, M, (big.shape[1], big.shape[0]))
        y0, x0 = (big.shape[0] - H) // 2, (big.shape[1] - W) // 2
        q = big[y0:y0 + H, x0:x0 + W][:H // 2, :W // 2]
        top = np.hstack([q, q[:, ::-1]])
        return np.vstack([top, top[::-1]])

    def warp(self, fr, scale, dx=0.0, dy=0.0):
        M = cv2.getRotationMatrix2D((self.W / 2, self.H / 2), 0, scale)
        M[0, 2] += dx
        M[1, 2] += dy
        return cv2.warpAffine(fr, M, (self.W, self.H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)

    def isolate(self, fr, tight, wide, k, keep_hue):
        """Grey the world, keep the subject (tight matte, eroded) plus her keep-hue pixels inside the loose one."""
        hsv = cv2.cvtColor(fr, cv2.COLOR_BGR2HSV)
        hue = np.zeros(fr.shape[:2], bool)
        for lo, hi in keep_hue:
            hue |= (hsv[..., 0] >= lo) & (hsv[..., 0] <= hi)
        keep = hue & (hsv[..., 1] > 90) & (hsv[..., 2] > 40)
        t_ = cv2.erode((tight > 0.5).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
        m = cv2.GaussianBlur((t_ | ((wide > 0.5) & keep)).astype(np.float32), (0, 0), 0.8)[..., None]
        g = cv2.cvtColor(cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR).astype(np.float32) * 0.8
        m = 1 - k * (1 - m)
        return (fr * m + g * (1 - m)).astype(np.uint8)

    def proc(self, args):
        return subprocess.Popen(args, cwd=self.dir, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                bufsize=self.FB * 2)

    def text_stream(self, name, dur, bg):
        return self.proc(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                          f"color={bg}:s={self.W}x{self.H}:r={self.FPS}:d={dur}",
                          "-vf", "format=bgr24," + self.ass_filter(name), "-f", "rawvideo", "-pix_fmt", "bgr24", "-"])

    def read(self, p):
        b = p.stdout.read(self.FB)
        return None if len(b) < self.FB else np.frombuffer(b, np.uint8).reshape(self.H, self.W, 3)

    @staticmethod
    def layer(black, white):
        """Text burned over black and over white -> alpha and premultiplied colour."""
        a = 1.0 - (white.astype(np.float32) - black.astype(np.float32)).mean(axis=2, keepdims=True) / 255.0
        return np.clip(a, 0, 1), black.astype(np.float32)

    def windows(self, kind):
        return [f for f in self.c["fx"] if f["kind"] == kind]

    # ---------------------------------------------------------- frames by index (exact at cuts)
    def grab_f(self, n):
        cap = cv2.VideoCapture(self.V)
        cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(n)))
        ok, fr = cap.read()
        cap.release()
        return fr

    # ---------------------------------------------------------- PIL overlays
    def overlay_image(self, o):
        fd = Path(self.fontsdir)
        fd = fd if fd.is_absolute() else self.dir / fd
        k = o["kind"]
        if k == "title":
            parts = [_styled_layer(ln[0], _font(fd, ln[1], ln[2]), _rgba(ln[3]), ln[4] if len(ln) > 4 else None)
                     for ln in o["lines"]]
            st_ = _stack(parts, int(o.get("gap", -14)), o.get("align", "c"))
            if not o.get("backdrop"):
                return st_
            card = Image.new("RGBA", (self.W, self.H), _rgba(o["backdrop"]))     # full-frame card: "#06080EE0"
            card.alpha_composite(st_, ((self.W - st_.width) // 2, int(o.get("y", (self.H - st_.height) // 2))))
            o["pos"] = (0, 0)
            return card
        if k == "bubble":                                   # manga speech bubble, tail on the speaker's mouth
            txt = _text_layer(o["text"], _font(fd, o.get("font", "MochiyPopOne"), o.get("size", 40)),
                              _rgba(o.get("fill", "#14183C")))
            bw, bh = txt.width + 50, txt.height + 36
            bx, by = o["box"]
            tx, ty = o["tip"]
            x0, y0 = min(bx, tx) - 8, min(by, ty) - 8
            im = Image.new("RGBA", (max(bx + bw, tx) - x0 + 16, max(by + bh, ty) - y0 + 16), (0, 0, 0, 0))
            d = ImageDraw.Draw(im)
            ex, ey = bx - x0, by - y0
            cx, cy = ex + bw / 2, ey + bh / 2
            tip = (tx - x0, ty - y0)
            ang = math.atan2(tip[1] - cy, tip[0] - cx)
            nx, ny = -math.sin(ang), math.cos(ang)
            base = (cx + math.cos(ang) * bw * 0.36, cy + math.sin(ang) * bh * 0.36)
            tri = [(base[0] + nx * 16, base[1] + ny * 16), (base[0] - nx * 16, base[1] - ny * 16), tip]
            d.polygon(tri, fill=(255, 255, 255, 255), outline=(20, 24, 60, 255), width=4)
            d.ellipse((ex, ey, ex + bw, ey + bh), fill=(255, 255, 255, 255), outline=(20, 24, 60, 255), width=5)
            d.polygon([(base[0] + nx * 12, base[1] + ny * 12), (base[0] - nx * 12, base[1] - ny * 12),
                       (base[0] * 0.8 + tip[0] * 0.2, base[1] * 0.8 + tip[1] * 0.2)], fill=(255, 255, 255, 255))
            im.alpha_composite(txt, (int(ex + (bw - txt.width) / 2), int(ey + (bh - txt.height) / 2)))
            o["pos"] = (x0, y0)
            return im
        if k == "zig":
            im = _text_layer(o["text"], _font(fd, o.get("font", "DelaGothicOne"), o.get("size", 130)), OV_BLACK,
                             stroke=8, sc=OV_YELLOW)
            return im.rotate(5 if o.get("corner", "tl") == "tl" else -5, expand=True, resample=Image.BICUBIC)
        if k == "sign":
            nm = _text_layer(o["jp"], _font(fd, "DelaGothicOne", o.get("size", 46)), OV_BLACK, vertical=True)
            en = _text_layer(o.get("en", ""), _font(fd, "BebasNeue", 20), OV_BLACK)
            im = Image.new("RGBA", (max(nm.width, en.width) + 16, nm.height + en.height + 22), (0, 0, 0, 0))
            d = ImageDraw.Draw(im)
            d.rounded_rectangle((0, 0, im.width - 1, im.height - 1), 10, fill=(245, 245, 240, 235))
            d.rectangle((0, im.height - 10, im.width, im.height), fill=OV_YELLOW)
            im.alpha_composite(nm, ((im.width - nm.width) // 2, 0))
            im.alpha_composite(en, ((im.width - en.width) // 2, max(0, nm.height - 14)))
            return im
        fnt = _font(fd, o.get("font", "DelaGothicOne"), o.get("size", 120))
        if o.get("hops") and not o.get("vertical"):           # hop: one layer per letter, kept for the landing
            chars = [_styled_layer(ch, fnt, _rgba(o.get("fill", "#FFFFFF")), o) for ch in o["text"]]
            kern = int(o.get("kern", -0.3 * o.get("size", 120)))
            w = sum(c.width for c in chars) + kern * (len(chars) - 1)
            im = Image.new("RGBA", (w, max(c.height for c in chars)), (0, 0, 0, 0))
            x, o["_pieces"] = 0, []
            for c in chars:
                y = im.height - c.height
                im.alpha_composite(c, (x, y))
                o["_pieces"].append((x, y, c))
                x += c.width + kern
            return im
        im = _styled_layer(o["text"], fnt, _rgba(o.get("fill", "#FFFFFF")), o)
        return im.rotate(float(o["rot"]), expand=True, resample=Image.BICUBIC) if o.get("rot") else im

    def build_overlays(self, start, end):
        """Place every PIL overlay that shows in [start, end + tail) off people and faces; returns draw list + log."""
        specs = [o for o in self.c.get("overlays", []) if o["b"] > start and o["a"] < end + self.tail]
        if specs and Image is None:
            print("Pillow missing: overlays skipped")
            return [], []
        W, H = self.W, self.H
        regions = {"tl": (0, 0, W // 2, H // 2), "tr": (W // 2, 0, W, H // 2), "bl": (0, H // 2, W // 2, H),
                   "br": (W // 2, H // 2, W, H), "l": (0, H // 2, W // 3, H), "r": (2 * W // 3, H // 2, W, H)}
        busy_cache, placed, log = {}, [], []
        last_t = self.c["duration"] - 2.0 / self.FPS
        for o in sorted(specs, key=lambda q: q["a"]):
            img = self.overlay_image(o)
            a, b = o["a"], o["b"]
            samples = sorted({min(a + 0.05, last_t), min((a + b) / 2, last_t), min(b - 0.05, last_t)})
            bm = []
            for x in samples:
                key = round(x, 2)
                if key not in busy_cache:
                    busy_cache[key] = self.busy_map(self.grab(x))[0]
                bm.append(busy_cache[key])
            busy = np.max(bm, axis=0).copy()
            for q in placed:
                if q["a"] < b and q["b"] > a:
                    busy[q["y"]:q["y"] + q["h"], q["x"]:q["x"] + q["w"]] = 3.0
            reg = o.get("region")
            if isinstance(reg, str):
                reg = regions[reg]
            elif reg:
                reg = (int(reg[0] * W), int(reg[1] * H), int(reg[2] * W), int(reg[3] * H))
            else:
                reg = regions.get(o.get("corner") or o.get("side") or "", (0, 0, W, H))
            def search(reg):
                best = None
                for sc in (1.0, 0.85, 0.72):
                    L = img if sc == 1.0 else img.resize((int(img.width * sc), int(img.height * sc)), Image.LANCZOS)
                    al = (np.asarray(L)[..., 3] > 40).astype(np.float32)
                    w, h = L.width, L.height
                    tot = max(al.sum(), 1.0)
                    for y in range(max(10, reg[1]), min(H - h - 10, reg[3] - h) + 1, 12):
                        for x in range(max(10, reg[0]), min(W - w - 10, reg[2] - w) + 1, 12):
                            m = float((busy[y:y + h, x:x + w] * al).sum() / tot)
                            if best is None or m < best[0]:
                                best = (m, x, y, L, sc)
                    if best and best[0] < 0.02:
                        break
                return best
            best = (0.0, int(o["pos"][0]), int(o["pos"][1]), img, 1.0) if o.get("pos") else search(reg)
            other = {"l": "r", "r": "l"}.get(o.get("side", ""))
            if o["kind"] == "sign" and other and best and best[0] > 0.12:    # her side: the sign swaps sides
                alt = search(regions[other])
                if alt and alt[0] < best[0]:
                    best = alt
            if best is None:
                log.append(f"{a:7.2f} overlay {o['kind']:5s} {o.get('text') or o.get('jp') or ''} DROPPED: does not fit")
                continue
            m, x, y, L, sc = best
            arr = np.asarray(L).copy()
            arr = arr[..., [2, 1, 0, 3]]                       # PIL RGBA -> BGRA
            placed.append(dict(a=a, b=b, x=x, y=y, w=L.width, h=L.height, img=arr,
                               anim=o.get("anim", {"zig": "glitch stamp", "title": "lift", "sign": "pop"}
                                          .get(o["kind"], "stamp")), seed=int(a * 100), burst=o.get("burst"), hops=o.get("hops"),
                               split=o.get("split"), split_dur=float(o.get("split_dur", 0.55)), seam=o.get("seam"),
                               pieces=[(int(px * sc), int(py * sc),
                                        np.asarray(pc.resize((max(1, int(pc.width * sc)), max(1, int(pc.height * sc))),
                                                             Image.BICUBIC))[..., [2, 1, 0, 3]].copy())
                                       for px, py, pc in o.get("_pieces", [])]))
            log.append(f"{a:7.2f} overlay {o['kind']:5s} {o.get('text') or o.get('jp') or o['kind']:12s} "
                       f"({x},{y}) x{sc:.2f} overlap {m:.3f}" + ("  <-- ON PEOPLE" if m > 0.12 else ""))
        return placed, log

    def draw_overlays(self, outf, t, placed):
        W, H, FPS = self.W, self.H, self.FPS
        for o in placed:
            if not (o["a"] <= t < o["b"]):
                continue
            k, anim, arr = t - o["a"], o["anim"], o["img"]
            x, y = float(o["x"]), float(o["y"])
            mul = 1.0
            if "burst" in anim:
                bt = o.get("burst") or (o["b"] - 0.5)
                if t >= bt:
                    self._draw_shards(outf, o, t - bt, o["b"] - bt)
                    continue
            if anim == "hop":
                self._draw_hop(outf, o, t)
                continue
            if anim == "split":                                # the card is a door: fades in, splits open from its seam
                self._draw_split(outf, o, t)
                continue
            fi = int(k * FPS + 1e-6)
            if "glitch" in anim and fi < 3:
                arr = _glitch_rgba(arr, (12, 7, 3)[fi], o["seed"] + fi)
            if "stamp" in anim and k < 0.15:
                s = 1.28 - (0.34 * k / 0.08) if k < 0.08 else 0.94 + 0.06 * (k - 0.08) / 0.07
                h0, w0 = arr.shape[:2]
                nw, nh = max(1, int(w0 * s)), max(1, int(h0 * s))
                arr = cv2.resize(arr, (nw, nh), interpolation=cv2.INTER_LINEAR)
                x, y = x + (w0 - nw) / 2, y + (h0 - nh) / 2
            if anim == "lift":
                mul = min(1.0, k / 0.2)
                q = (t - (o["b"] - 0.3)) / 0.3
                if q > 0:
                    y -= 80 * q
                    mul *= max(0.0, 1 - q)
            if anim == "pop":
                q = min(1.0, k / 0.12)
                y += 18 * (1 - q)
                mul = q * min(1.0, (o["b"] - t) / 0.15)
            x, y = int(round(x)), int(round(y))
            h, w = arr.shape[:2]
            x0, y0, x1, y1 = max(0, x), max(0, y), min(W, x + w), min(H, y + h)
            if x1 <= x0 or y1 <= y0:
                continue
            src = arr[y0 - y:y1 - y, x0 - x:x1 - x].astype(np.float32)
            al = src[..., 3:4] / 255.0 * mul
            outf[y0:y1, x0:x1] = outf[y0:y1, x0:x1] * (1 - al) + src[..., :3] * al
        return outf

    def _draw_split(self, outf, o, t):
        """"anim": "split" on a full-frame card ("backdrop"): fades in over 0.2 s with a lit vertical seam, then at
        "split" the two halves slide apart (eased, "split_dur" s) and the picture behind shows through the gap."""
        W, H = self.W, self.H
        arr, k = o["img"], t - o["a"]
        mul = min(1.0, k / 0.2)
        sp = o.get("split") or (o["b"] - o["split_dur"])
        q = 0.0 if t < sp else min(1.0, (t - sp) / o["split_dur"])
        q = q * q * (3 - 2 * q)
        g = int(q * W * 0.55)
        seam = np.array(_rgba(o.get("seam") or "#8CD2FF")[:3][::-1], np.float32)
        def blit(src, x):
            x0, x1 = max(0, x), min(W, x + src.shape[1])
            if x1 <= x0:
                return
            s_ = src[:, x0 - x:x1 - x].astype(np.float32)
            al = s_[..., 3:4] / 255.0 * mul
            outf[:, x0:x1] = outf[:, x0:x1] * (1 - al) + s_[..., :3] * al
        h2 = W // 2
        blit(arr[:, :h2], -g)
        blit(arr[:, h2:], h2 + g)
        for xe in ((h2 - 1,) if g == 0 else (h2 - g - 3, h2 + g)):
            if 0 <= xe < W - 3 and q < 1.0:
                outf[:, xe:xe + 3] = outf[:, xe:xe + 3] * (1 - mul) + seam * mul
        return outf

    @staticmethod
    def _hop_shape(k):
        """Landing curve for one hopping piece, k = s since its hop time: (dy px, x scale, y scale, alpha).
        Falls 0.12 s from above (accelerating), squashes flat on landing, springs a little tall, settles."""
        if k < 0:
            return None
        if k < 0.12:
            q = k / 0.12
            return -150 * (1 - q * q), 0.9, 1.12, min(1.0, q * 3)
        k -= 0.12
        if k < 0.07:
            q = k / 0.07
            return 0.0, 1.22 - 0.1 * q, 0.68 + 0.17 * q, 1.0
        if k < 0.16:
            q = (k - 0.07) / 0.09
            return 0.0, 1.12 - 0.17 * q, 0.85 + 0.23 * q, 1.0
        if k < 0.28:
            q = (k - 0.16) / 0.12
            return 0.0, 0.95 + 0.05 * q, 1.08 - 0.08 * q, 1.0
        return 0.0, 1.0, 1.0, 1.0

    def _draw_hop(self, outf, o, t):
        """"anim": "hop": the word drops in and lands like her sneakers on the canvas. With "hops": [t, ...]
        (one time per character; full-width Japanese, cut in equal slices) each letter lands on its own beat;
        without, the whole overlay lands at "a". Fades out over the last 0.15 s."""
        arr = o["img"]
        h0, w0 = arr.shape[:2]
        hops = o.get("hops")
        n = len(hops) if hops else 1
        hops = hops or [o["a"]]
        out_mul = min(1.0, max(0.0, (o["b"] - t) / 0.15))
        pieces = o.get("pieces") or [(i * w0 // n, 0, arr[:, i * w0 // n:(i + 1) * w0 // n]) for i in range(n)]
        for (px, py, piece), ht in zip(pieces, hops):
            sh = self._hop_shape(t - ht)
            if sh is None:
                continue
            dy, sx, sy, mul = sh
            pw0, ph0 = piece.shape[1], piece.shape[0]
            pw, ph = max(1, int(pw0 * sx)), max(1, int(ph0 * sy))
            if (pw, ph) != (pw0, ph0):
                piece = cv2.resize(piece, (pw, ph), interpolation=cv2.INTER_LINEAR)
            x = int(round(o["x"] + px + pw0 / 2 - pw / 2))
            y = int(round(o["y"] + py + ph0 - ph + dy))       # anchored on its baseline: squash sits on the ground
            self._blit(outf, piece, x, y, mul * out_mul)

    def _blit(self, outf, arr, x, y, mul):
        h, w = arr.shape[:2]
        x0, y0, x1, y1 = max(0, x), max(0, y), min(self.W, x + w), min(self.H, y + h)
        if x1 <= x0 or y1 <= y0:
            return
        src = arr[y0 - y:y1 - y, x0 - x:x1 - x].astype(np.float32)
        al = src[..., 3:4] / 255.0 * mul
        outf[y0:y1, x0:x1] = outf[y0:y1, x0:x1] * (1 - al) + src[..., :3] * al

    def _draw_shards(self, outf, o, k, dur):
        """Burst: the overlay breaks into jittered-grid shards that fly out from its centre, spin, fall and fade
        over `dur` s (the word bursts like her gum). Shards are cut once per overlay and cached on it."""
        W, H = self.W, self.H
        arr = o["img"]
        h, w = arr.shape[:2]
        if "_shards" not in o:
            rng = np.random.default_rng(o["seed"] + 7)
            nx, ny = max(5, w // 55), max(2, h // 45)
            xs = np.linspace(0, w, nx + 1)
            ys = np.linspace(0, h, ny + 1)
            xs[1:-1] += rng.uniform(-0.3, 0.3, nx - 1) * (w / nx)
            ys[1:-1] += rng.uniform(-0.3, 0.3, ny - 1) * (h / ny)
            xs, ys = xs.astype(int), ys.astype(int)
            sh = []
            for j in range(ny):
                for i in range(nx):
                    piece = arr[ys[j]:ys[j + 1], xs[i]:xs[i + 1]]
                    if piece.size == 0 or piece[..., 3].max() < 40:
                        continue
                    cx, cy = (xs[i] + xs[i + 1]) / 2, (ys[j] + ys[j + 1]) / 2
                    d = np.array([cx - w / 2, cy - h / 2], np.float32)
                    d = d / (np.linalg.norm(d) + 1e-3)
                    sp = rng.uniform(420, 1000)
                    v = d * sp + rng.normal(0, 140, 2) + np.array([0, -260], np.float32)
                    sh.append((piece, o["x"] + cx, o["y"] + cy, v, rng.uniform(-620, 620)))
            o["_shards"] = sh
        q = min(1.0, k / max(dur, 1e-3))
        mul = max(0.0, 1.0 - q ** 1.4)
        for piece, cx, cy, v, spin in o["_shards"]:
            ph, pw = piece.shape[:2]
            s = 1.0 - 0.35 * q
            pad = int(max(ph, pw) * 0.75) + 2
            M = cv2.getRotationMatrix2D((pad, pad), spin * k, s)     # piece sits centred on (pad, pad)
            canvas = np.zeros((2 * pad, 2 * pad, 4), np.uint8)
            canvas[pad - ph // 2:pad - ph // 2 + ph, pad - pw // 2:pad - pw // 2 + pw] = piece
            rot = cv2.warpAffine(canvas, M, (2 * pad, 2 * pad), flags=cv2.INTER_LINEAR)
            px = int(round(cx + v[0] * k - pad))
            py = int(round(cy + v[1] * k + 0.5 * 1400 * k * k - pad))
            x0, y0, x1, y1 = max(0, px), max(0, py), min(W, px + 2 * pad), min(H, py + 2 * pad)
            if x1 <= x0 or y1 <= y0:
                continue
            src = rot[y0 - py:y1 - py, x0 - px:x1 - px].astype(np.float32)
            al = src[..., 3:4] / 255.0 * mul
            outf[y0:y1, x0:x1] = outf[y0:y1, x0:x1] * (1 - al) + src[..., :3] * al

    def run(self, start, end):
        W, H, FPS, ev = self.W, self.H, self.FPS, self.ev
        dur = end - start
        print("placing text ...", flush=True)
        hard = [f for f in self.windows("hard stop") if f["a"] < end]
        self.tail = float(hard[0].get("tail", 0)) if hard and end >= self.c["duration"] - 0.05 else 0.0
        front, log = self.build_text(start, end)
        of, back, orbit_ranges = self.build_orbits(start, end)
        front += of
        cf, clog = self.build_counter(start, end)
        front += cf
        log += clog
        of2, olog = self.build_osd(start, end)
        front += of2
        log += olog
        sf, slog = self.build_sfx(start, end, [])
        front += sf
        log += slog
        for build in (self.build_stagemap, self.build_chevrons, self.build_volume, self.build_nextcard):
            hf, hlog = build(start, end)
            front += hf
            log += hlog
        label_frames, label_fonts, llog = self.track_labels(start, end) if self.c.get("labels") else ({}, None, [])
        log += llog
        freeze = [f for f in self.windows("freeze card") if start <= f["a"] < end]
        for f in freeze:
            a, b = f["a"], f["b"]
            card, sub = f.get("card"), f.get("sub")
            sz = int(f.get("size", 140))
            x, y = int(f.get("x", W * 0.17)), int(f.get("y", H * 0.65))
            if card:
                front += self.telop_events(a - start, b - start, card, x, y, -6, sz)
            if sub:
                tags = (f"\\an5\\pos({x + 10},{y + int(sz * 0.78)})\\frz-6\\fn{self.fonts['telop']}"
                        f"\\fs{int(sz * 0.36)}{self.STAMP}")
                front += [ev(a - start + 0.12, b - start, tags + "\\bord6\\3c&H101010&\\1c&H00F6FF&\\shad0", sub, 3)]
            log.append(f"{a:7.2f} freeze   {card} at ({x},{y})")
        for name, evs in (("_front.ass", front), ("_back.ass", back or [ev(0, 0.01, "", " ")])):
            (self.work / name).write_text(self.head() + "\n".join(evs) + "\n", encoding="utf-8")
        placed, ovlog = self.build_overlays(start, end)
        log += ovlog
        print("\n".join(log), flush=True)

        def wins(kind):
            return [(f["a"], f["b"]) for f in self.windows(kind)]

        def inside(t, ws):
            return any(a <= t < b for a, b in ws)

        # kicks measured over the whole song, so a sample burn hits the same kicks as the full burn
        ks = [k for k in kicks(self.V, 0, self.c["duration"]) if start - 1 <= k < end]
        rgbw, zoomw, isow = wins("rgb hits"), wins("punch zoom"), wins("colour isolation")
        shakes = [a for a, b in wins("bass shake")]
        squashes = [a for a, b in wins("squash pop")]
        kal = self.windows("kaleidoscope")
        leakw, trailw = wins("light leak"), wins("light trails")
        tapew, crtw = wins("tape cut"), wins("crt off")
        iso_hue = {(f["a"], f["b"]): f.get("keep_hue", [[0, 8], [165, 180]]) for f in self.windows("colour isolation")}
        if isow and not self.sessions():
            isow = []
        need_matte = orbit_ranges + isow

        src = self.proc(["ffmpeg", "-v", "error", "-ss", str(start), "-t", str(dur), "-i", self.V, "-f", "rawvideo",
                         "-pix_fmt", "bgr24", "-"])
        fb_, fw_ = self.text_stream("_front.ass", dur, "black"), self.text_stream("_front.ass", dur, "white")
        bb_, bw_ = self.text_stream("_back.ass", dur, "black"), self.text_stream("_back.ass", dur, "white")
        out = self.dir / f"post_{int(start)}_{int(end)}.mp4"
        # Keep the render's quality: the source's own video bitrate, not a CRF (CRF 18 on a 16 Mbps
        # render came out at 5 Mbps, user 11-29 Tomare), the soundtrack copied untouched.
        br = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=bit_rate",
                             "-of", "csv=p=0", self.V], capture_output=True, text=True).stdout.strip()
        rate = ["-b:v", br, "-maxrate", str(int(int(br) * 1.25)), "-bufsize", str(int(br) * 2)]             if br.isdigit() else ["-crf", "12"]
        enc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s",
                                f"{W}x{H}", "-r", str(FPS), "-i", "-", "-ss", str(start), "-t", str(dur), "-i", self.V,
                                "-map", "0:v", "-map", "1:a?", "-c:v", "libx264", "-preset", "slow", *rate,
                                "-pix_fmt", "yuv420p",
                                *(["-af", "apad", "-c:a", "aac", "-b:a", "320k", "-t", f"{dur + self.tail:.3f}"]
                                  if self.tail else ["-c:a", "copy", "-shortest"]),
                                "-movflags", "+faststart", str(out)], stdin=subprocess.PIPE)
        held = trail = None
        cache = (-1, None, None)
        pushw = [(f["a"], f["b"]) for f in self.windows("push")]
        pushdir = {(f["a"], f["b"]): (f.get("dir", 1) if f.get("dir") in ("down", "up") else int(f.get("dir", 1))) for f in self.windows("push")}
        crackw = self.windows("crack")
        cracks = {}
        for n_, f in enumerate(crackw):
            rnd = __import__("random").Random(3 + n_)
            cracks[id(f)] = [_make_crack(rnd, cx, cy, f.get("len", 230), f.get("avoid")) for cx, cy in f["centers"]]
            sh = []
            for cx, cy in f["centers"]:
                for _ in range(22):
                    ang = rnd.uniform(0, 2 * math.pi)
                    if (cx > W / 2) == (math.cos(ang) < -0.6):
                        ang += math.pi
                    sp = rnd.uniform(6, 22)
                    sh.append([cx + rnd.uniform(-40, 40), cy + rnd.uniform(-40, 40), math.cos(ang) * sp,
                               math.sin(ang) * sp + rnd.uniform(-3, 3), rnd.uniform(0, 6.28), rnd.uniform(-0.4, 0.4),
                               rnd.uniform(10, 26)])
            f["_shards"] = sh
        boltw = self.windows("lightning")
        bolts = {}
        for n_, f in enumerate(boltw):
            rnd = __import__("random").Random(4 + n_)
            y0 = f.get("y", 560)
            bolts[id(f)] = (_bolt_path(rnd, (W + 40, y0), (-40, y0 - 90)), _bolt_path(rnd, (W + 40, y0 + 40), (-40, y0 - 50)))
        wbw = self.windows("whipbloom")
        bzw = self.windows("bzzt")
        hold_hs = None
        xs_, ys_ = np.meshgrid(np.arange(W, dtype=np.float32), np.arange(H, dtype=np.float32))
        smearw = [(f["a"], f["b"]) for f in self.windows("smear")]
        flarew = [f for f in self.windows("flare")]
        popw = [f for f in self.windows("cut pop")]
        bpopw = [f for f in self.windows("bubble pop")]
        shiftw = [f for f in self.windows("shift")]
        swellw = [f for f in self.windows("swell")]
        halw = [f for f in self.windows("halation")]
        pulsew = [f for f in self.windows("kick pulse")]
        redw = [f for f in self.windows("redact")]
        skipw = [(f["a"], f["b"]) for f in self.windows("skip")]

        red_box = {}
        push_state, last_raw = None, None
        for i in range(int(round(dur * FPS))):
            t = start + i / FPS
            fr = self.read(src)
            lf, lw, lb, lbw = self.read(fb_), self.read(fw_), self.read(bb_), self.read(bw_)
            if fr is None or lf is None:
                break
            fr = fr.copy()
            # skip: frames in [a, b) show the frame at b (a restart's far opening held off by its first clean frame)
            sk = next(((a, b) for a, b in skipw if a <= t < b), None)
            if sk:                                 # veil: the flash plays in sync under a blur + bloom gone on frame b
                e = min(1.0, (sk[1] - t) * FPS / 3.0)             # full veil, clearing over its last 3 frames
                x_ = cv2.GaussianBlur(fr, (0, 0), 2 + 40 * e).astype(np.float32)
                x_ = x_ * (1 + 0.45 * e) + 40 * e
                fr = np.clip(x_, 0, 255).astype(np.uint8)
            raw = fr
            # push: the outgoing frame slides off left as the incoming slides in from the right (world scrolls past)
            pw = next(((a, b) for a, b in pushw if a <= t < b), None)
            if pw:
                if push_state is None or push_state[0] != pw:
                    push_state = (pw, last_raw if last_raw is not None else fr, self.grab(pw[1]))
                _, out_f, in_f = push_state
                q = (t - pw[0] + 1 / FPS) / (pw[1] - pw[0] + 1 / FPS)
                q = q * q * (3 - 2 * q)
                off = int(q * W)
                g = np.zeros_like(fr)
                if pushdir.get(pw, 1) == "down":             # a fall: out rises off the top, in rises from below
                    offv = int(q * H)
                    g[:H - offv] = out_f[offv:]
                    g[H - offv:] = in_f[:offv]
                    if 0 < offv < H:
                        g[max(0, H - offv - 2):H - offv + 2] = 12
                    k = int(1 + 60 * math.sin(math.pi * q)) | 1  # vertical motion blur, peak mid-fall
                    if k > 1:
                        g = cv2.blur(g, (1, k))
                elif pushdir.get(pw, 1) == "up":             # a rise: out sinks off the bottom, in drops from above
                    offv = int(q * H)
                    g[offv:] = out_f[:H - offv]
                    g[:offv] = in_f[H - offv:]
                    if 0 < offv < H:
                        g[max(0, offv - 2):offv + 2] = 12
                    k = int(1 + 60 * math.sin(math.pi * q)) | 1
                    if k > 1:
                        g = cv2.blur(g, (1, k))
                elif pushdir.get(pw, 1) >= 0:
                    g[:, :W - off] = out_f[:, off:]
                    g[:, W - off:] = in_f[:, :off]
                    if 0 < off < W:
                        g[:, max(0, W - off - 1):W - off + 1] = 20
                else:                                        # the other way: out slides right, in from the left
                    g[:, off:] = out_f[:, :W - off]
                    g[:, :off] = in_f[:, W - off:]
                    if 0 < off < W:
                        g[:, max(0, off - 1):off + 1] = 20
                fr = g
            else:
                last_raw = raw
            # flare: red halation bloom over a weak stretch -- lights bloom, the picture washes soft, then clears
            for f in flarew:
                if f["a"] <= t < f["b"]:
                    q = (t - f["a"]) / max(1e-3, f["b"] - f["a"])
                    if f.get("hold"):                                  # bloom in over 3 frames, hold to the cut
                        e = min(1.0, ((t - f["a"]) * FPS + 1) / 3.0) * float(f.get("strength", 1.0))
                    else:
                        e = math.sin(math.pi * min(1.0, q * 1.15)) ** 0.6 * float(f.get("strength", 1.0))
                    x = fr.astype(np.float32) / 255.0
                    lum = cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255.0
                    hi = x * np.clip((lum - 0.45) * 2.5, 0, 1)[..., None]
                    glow = cv2.GaussianBlur(hi, (0, 0), 28) * 2.2 + cv2.GaussianBlur(hi, (0, 0), 6) * 0.8
                    streak = cv2.blur(hi, (301, 3)) * 3.0                     # anamorphic streaks off the beacons
                    tint = np.array(f.get("tint", [0.55, 0.6, 1.0]), np.float32)  # BGR, red-warm
                    soft = cv2.GaussianBlur(x, (0, 0), 3.5)
                    x = x * (1 - 0.6 * e) + soft * (0.6 * e)
                    add = (glow + streak) * tint * e + 0.10 * e * tint
                    if f.get("dark"):                                  # black glow: the same streaks, as smoke
                        x = x * (1 - np.clip(add.max(axis=2, keepdims=True) * 1.15, 0, 0.97))
                    else:
                        x = 1 - (1 - x) * (1 - np.clip(add, 0, 1))
                    fr = np.clip(x * 255, 0, 255).astype(np.uint8)
            # redact: a rough black marker stroke swipes over the face (retcon), tracks it, peels off at the end
            for f in redw:
                if f["a"] <= t < f["b"]:
                    key = id(f)
                    fc = self.faces(raw)
                    if fc:
                        x0, y0, w0, h0 = max(fc, key=lambda r: r[2] * r[3])
                        nb = (x0 + w0 / 2, y0 + h0 * 0.40, w0 * 1.9, h0 * 0.62)
                        ob = red_box.get(key)
                        red_box[key] = nb if ob is None else tuple(o * 0.6 + n * 0.4 for o, n in zip(ob, nb))
                    if key not in red_box:
                        continue
                    cx, cy, bw, bh = red_box[key]
                    nin = int((t - f["a"]) * FPS); nout = int((f["b"] - t) * FPS)
                    reveal = min(1.0, (nin + 1) / 3.0)            # swipe in left -> right over 3 frames
                    peel = min(1.0, nout / 3.0)                   # peel off right -> left at the end
                    rnd = np.random.default_rng(int(f.get("seed", 7)))
                    ang = math.radians(float(f.get("tilt", -4)))
                    mask = np.zeros((H, W), np.uint8)
                    L = int(bw * min(reveal, peel))
                    xs = np.linspace(-bw / 2, -bw / 2 + L, 24)
                    top = [(-bh / 2 + rnd.uniform(-0.12, 0.12) * bh) for _ in xs]
                    bot = [(bh / 2 + rnd.uniform(-0.12, 0.12) * bh) for _ in xs]
                    pts = [(x, y) for x, y in zip(xs, top)] + [(x, y) for x, y in zip(xs[::-1], bot[::-1])]
                    pts = np.array([(cx + x * math.cos(ang) - y * math.sin(ang), cy + x * math.sin(ang) + y * math.cos(ang))
                                    for x, y in pts], np.int32)
                    if f.get("style") == "glow":                  # black glow: opaque core, soft halo, blooms in/out
                        k = min(1.0, (nin + 1) / 4.0, (nout + 1) / 4.0)
                        k = k * k * (3 - 2 * k)
                        g = np.zeros((H, W), np.float32)
                        ax = (int(bw * 0.42 * k) + 1, int(bh * 1.25 * k) + 1)
                        cv2.ellipse(g, (int(cx), int(cy + bh * 0.25)), ax, 0, 0, 360, 1.0, -1)
                        sig = max(2.0, bw * 0.16 * k)
                        halo = cv2.GaussianBlur(g, (0, 0), sig)
                        m = np.clip(np.maximum(g, halo * 1.35), 0, 1)[..., None]
                        fr = (fr * (1 - m)).astype(np.uint8)
                        continue
                    if L > 2:
                        # dry-brush stroke in stroke space: bristle streaks along the length, a tapered head and tail
                        sw_, sh_ = int(bw) + 2, int(bh) + 2
                        if "tex" not in f:
                            rb = np.random.default_rng(int(f.get("seed", 7)))
                            TW, TH = 600, 160
                            yy = np.linspace(-1, 1, TH)[:, None]
                            xx = np.linspace(0, 1, TW)[None, :]
                            # outline: fat loaded head, slow taper, ragged edges from smoothed noise
                            prof = 0.92 * np.clip(1.0 - (np.clip(xx - 0.55, 0, 1) / 0.45) ** 1.6 * 0.75, 0.2, 1)
                            prof = prof * np.clip(xx / 0.04, 0, 1) ** 0.5
                            et = cv2.GaussianBlur(rb.normal(0, 1, (1, TW)).astype(np.float32), (0, 0), 6)[0] * 0.06
                            eb = cv2.GaussianBlur(rb.normal(0, 1, (1, TW)).astype(np.float32), (0, 0), 6)[0] * 0.06
                            bend = np.sin(xx * np.pi) * 0.08
                            body = ((yy - bend < prof + et) & (yy - bend > -prof + eb)).astype(np.float32)
                            # dry brush: bristle lines that break up only toward the tail and the edges
                            line = cv2.GaussianBlur(rb.random((TH, 1)).astype(np.float32), (0, 0), 1.2)
                            line = np.repeat(line, TW, 1)
                            edge = np.abs(yy - bend) / np.maximum(prof, 1e-3)
                            dry = np.clip((xx - 0.55) / 0.45, 0, 1) * 0.9 + np.clip(edge - 0.6, 0, 1) * 1.6
                            streak = cv2.GaussianBlur(rb.random((TH, TW)).astype(np.float32), (0, 0), sigmaX=18, sigmaY=0.6)
                            keep = (line * 0.6 + streak * 0.8) > (0.35 + dry * 0.55)
                            tex = cv2.GaussianBlur(body * np.where(dry > 0.05, keep, 1).astype(np.float32), (0, 0), 0.7)
                            f["tex"] = tex
                            f["drops"] = [(rb.uniform(0.1, 1.0), rb.uniform(-1.6, 1.6), rb.uniform(2, 6)) for _ in range(9)]
                        tex = cv2.resize(f["tex"], (sw_, sh_), interpolation=cv2.INTER_LINEAR)
                        tex[:, max(1, L):] = 0
                        canvas = np.zeros((H, W), np.float32)
                        x0_, y0_ = int(cx - sw_ / 2), int(cy - sh_ / 2)
                        xa, ya = max(0, x0_), max(0, y0_)
                        xb, yb = min(W, x0_ + sw_), min(H, y0_ + sh_)
                        if xb > xa and yb > ya:
                            canvas[ya:yb, xa:xb] = tex[ya - y0_:yb - y0_, xa - x0_:xb - x0_]
                        for u, v, r in f["drops"]:                       # ink flecks once the brush has passed them
                            if u * sw_ <= L:
                                cv2.circle(canvas, (int(x0_ + u * sw_), int(cy + v * sh_ / 2)), int(r * bw / 300 + 1), 1.0, -1)
                        M = cv2.getRotationMatrix2D((cx, cy), -math.degrees(ang), 1.0)
                        canvas = cv2.warpAffine(canvas, M, (W, H))
                        m = np.clip(canvas, 0, 1)[..., None]
                        ink = np.zeros_like(fr, dtype=np.float32); ink[:] = f.get("ink", [38, 24, 200])   # BGR rose red
                        shade = (0.75 + 0.25 * cv2.GaussianBlur(canvas, (0, 0), 3))[..., None]
                        fr = (fr * (1 - m) + ink * shade * m).astype(np.uint8)
            # kick pulse: highlights flash a tint on every kick and fall off over 5 frames
            for f in pulsew:
                if f["a"] <= t < f["b"]:
                    ks = [k for k in f["kicks"] if 0 <= t - k < 5.5 / FPS]
                    if ks:
                        j = (t - max(ks)) * FPS
                        e = float(f.get("strength", 0.6)) * (1 - j / 5.5) ** 2
                        x = fr.astype(np.float32) / 255.0
                        lum = cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255.0
                        hi = x * np.clip((lum - 0.5) * 3, 0, 1)[..., None]
                        g = cv2.GaussianBlur(hi, (0, 0), 14)
                        tint = np.array(f.get("tint", [0.35, 0.35, 1.0]), np.float32)
                        x = 1 - (1 - x) * (1 - np.clip(g * tint * 2.2 * e, 0, 1))
                        fr = np.clip(x * 255, 0, 255).astype(np.uint8)
            # cut pop: the incoming shot lands 8% big and settles over 4 frames, one light frame on the cut
            for f in popw:
                j = int(round((t - f["cut"]) * FPS))
                if 0 <= j <= 4:
                    sc = 1.0 + float(f.get("amount", 0.08)) * (1 - j / 5.0) ** 2
                    M = cv2.getRotationMatrix2D((W / 2, H / 2), 0, sc)
                    fr = cv2.warpAffine(fr, M, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
                    if j == 0:
                        fr = cv2.addWeighted(fr, 0.55, np.full_like(fr, 255), 0.45, 0)
            # bubble pop over a place change: a see-through gum bubble swells over the outgoing shot for 5 frames,
            # bursts on the cut, and a ring of pink droplets flies off the incoming shot (kept faint: one wipe idea)
            for f in bpopw:
                j = int(round((t - f["cut"]) * FPS))
                if -5 <= j <= 5:
                    cx, cy = f.get("center", (W / 2, H * 0.42))
                    d2 = np.sqrt((xs_ - cx) ** 2 + (ys_ - cy) ** 2)
                    x_ = fr.astype(np.float32)
                    pink = np.array(f.get("bgr", (163, 79, 255)), np.float32)
                    if j < 0:
                        q = (j + 6) / 5.0
                        R = 0.12 * H + q * q * 1.15 * math.hypot(W, H) / 2
                        inside_ = (d2 < R).astype(np.float32)[..., None]
                        rim = np.exp(-((d2 - R) / (2.5 + 0.012 * R)) ** 2)[..., None]
                        ang = np.arctan2(ys_ - cy, xs_ - cx)[..., None]
                        sheen = np.concatenate([np.sin(ang * 2 + c_) * 0.5 + 0.5 for c_ in (0, 2.1, 4.2)], 2)
                        x_ = x_ * (1 - 0.16 * inside_) + pink * 0.16 * inside_
                        x_ = x_ + rim * (200 + 55 * sheen) * 0.55
                        hx, hy = cx - R * 0.45, cy - R * 0.45            # one specular highlight, top left
                        spec = np.exp(-((xs_ - hx) ** 2 + (ys_ - hy) ** 2) / (2 * (0.06 * R + 4) ** 2))[..., None]
                        x_ = x_ + spec * 140
                    else:
                        if j == 0:
                            x_ = x_ * 0.8 + pink * 0.2
                        rng_ = np.random.default_rng(int(f["cut"] * 100))
                        n_ = 28
                        angs = rng_.uniform(0, 2 * np.pi, n_)
                        sp_ = rng_.uniform(0.7, 1.3, n_)
                        rr = (0.35 + 0.22 * j) * math.hypot(W, H) / 2
                        fade = 1 - j / 6.0
                        for a_, s_ in zip(angs, sp_):
                            px_, py_ = int(cx + np.cos(a_) * rr * s_), int(cy + np.sin(a_) * rr * s_)
                            cv2.circle(x_, (px_, py_), int(4 + 5 * s_ * fade), tuple(float(v) for v in pink), -1,
                                       cv2.LINE_AA)
                        x_ = fr.astype(np.float32) * (1 - 0.85 * fade) + x_ * 0.85 * fade if j > 0 else x_
                    fr = np.clip(x_, 0, 255).astype(np.uint8)
            # swell: over a pre-hook the picture creeps in and the colour builds like the gum filling, snapping
            # back on the window's end (the hook's first beat)
            for f in swellw:
                if f["a"] <= t < f["b"]:
                    q = (t - f["a"]) / (f["b"] - f["a"])
                    e = q ** 2.2
                    M = cv2.getRotationMatrix2D((W / 2, H * 0.45), 0, 1.0 + float(f.get("amount", 0.07)) * e)
                    fr = cv2.warpAffine(fr, M, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
                    hsv = cv2.cvtColor(fr, cv2.COLOR_BGR2HSV).astype(np.float32)
                    hsv[..., 1] = np.clip(hsv[..., 1] * (1 + float(f.get("sat", 0.35)) * e), 0, 255)
                    hsv[..., 2] = np.clip(hsv[..., 2] * (1 + 0.06 * e), 0, 255)
                    fr = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)
            # shift: the camera whips across the cut the way she travels (or the camera already moves): the outgoing
            # shot accelerates off with a little roll and blur along the move, the incoming lands from the far side
            for f in shiftw:
                j = int(round((t - f["cut"]) * FPS))
                n_ = int(f.get("frames", 5))
                if -n_ + 1 <= j <= n_ - 1:
                    if f.get("drop") is not None and abs(t - float(f["drop"])) < 0.5 / FPS:
                        fr = self.grab_f(int(round(t * FPS)) - 1).copy()   # half-blend frame: repeat the one before
                    cam = {"right": (1, 0), "left": (-1, 0), "down": (0, 1), "up": (0, -1)}[f.get("dir", "right")]
                    v = (-cam[0], -cam[1])                       # picture content moves against the camera
                    A = float(f.get("amount", 0.32)) * (W if cam[0] else H)
                    if j < 0:
                        q = (j + n_) / n_
                        s_, sp = A * q * q, 2 * A * q / n_
                        rot = float(f.get("roll", 3.0)) * q * q
                    else:
                        q = (j + 1) / n_
                        s_, sp = -A * (1 - q) ** 2, 2 * A * (1 - q) / n_
                        rot = -float(f.get("roll", 3.0)) * (1 - q) ** 2
                    rot *= (cam[0] or cam[1])
                    M = cv2.getRotationMatrix2D((W / 2, H / 2), rot, 1.0 + 0.04 * abs(rot) / max(f.get("roll", 3.0), 1e-3))
                    M[0, 2] += v[0] * s_
                    M[1, 2] += v[1] * s_
                    fr = cv2.warpAffine(fr, M, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
                    k_ = int(min(150, sp * 1.1))
                    if k_ >= 3:
                        fr = cv2.blur(fr, (k_, 1) if cam[0] else (1, k_))
            # smear: a horizontal-only blur over ~6 frames on a whip
            sw = next(((a, b) for a, b in smearw if a <= t < b), None)
            if sw:
                j = int(round((t - sw[0]) * FPS))
                st = (25, 61, 81, 61, 35, 15)[min(j, 5)]
                fr = cv2.filter2D(fr, -1, np.ones((1, st), np.float32) / st)
            nabs = int(round(t * FPS))
            # whip + bloom over a cut: the lights flare as the shot whips out, the next lands out of the glow
            for f in wbw:
                j = int(round((t - f["cut"]) * FPS))
                if -3 <= j <= 3:
                    src_ = self.grab_f(nabs + 1) if j == 0 else fr     # drop the half-blend frame
                    off, bl, gg = {-3: (-30, 40, 0.2), -2: (-140, 120, 0.45), -1: (-420, 260, 0.8),
                                   0: (420, 260, 0.9), 1: (150, 130, 0.55), 2: (40, 50, 0.25), 3: (8, 12, 0.08)}[j]
                    x_ = src_.astype(np.float32)
                    hl = np.clip(x_ - 150, 0, None)
                    x_ = x_ * (1 + 0.6 * gg) + cv2.GaussianBlur(hl, (0, 0), 25) * gg * 3 + \
                        cv2.GaussianBlur(hl, (0, 0), 80) * gg * 4
                    x_ = x_ * (1 - 0.35 * gg) + np.array([255, 235, 215], np.float32) * 0.35 * gg
                    sh_ = cv2.warpAffine(np.clip(x_, 0, 255).astype(np.uint8), np.float32([[1, 0, off], [0, 1, 0]]),
                                         (W, H), borderMode=cv2.BORDER_REFLECT)
                    if bl >= 3:
                        hl2 = cv2.blur(np.clip(sh_.astype(np.float32) - 170, 0, None) * 2.2, (int(bl * 2.2), 1))
                        sh_ = np.clip(cv2.blur(sh_, (int(bl), 1)).astype(np.float32) + hl2, 0, 255).astype(np.uint8)
                    fr = sh_
            # lightning over a jump: right-to-left smear and a forked violet/gold bolt
            for f in boltw:
                j = int(round((t - f["cut"]) * FPS))
                if -2 <= j <= 2:
                    fr = _hsmear(fr, {-2: 40, -1: 110, 0: 130, 1: 70, 2: 25}[j])
                    if j >= -1:
                        p1, p2 = bolts[id(f)]
                        fr = _draw_bolt(fr, p1 if j <= 0 else [p2[0]] + (p2[1:] if j == 1 else []),
                                        {-1: 0.7, 0: 1.25, 1: 0.8, 2: 0.3}[j])
                    if j == 0:
                        fr = cv2.addWeighted(fr, 0.85, np.full_like(fr, (255, 220, 235)), 0.15, 0)
            # glass crack: grows from the palm hits, holds, then breaks into shards
            for f in crackw:
                if f["a"] <= t < f["b"]:
                    t1 = f.get("shatter", f["b"] - 0.35)
                    shat = t >= t1
                    grow = 1.0 if shat else min(1.0, (t - f["a"]) / 0.0625 + 0.34)
                    alpha = max(0.0, 1 - (t - t1) / (f["b"] - t1)) * 0.7 if shat else 1.0
                    m = np.zeros((H, W), np.float32)
                    for rays, rings in cracks[id(f)]:
                        for pts in rays:
                            cv2.polylines(m, [np.array(pts[:max(2, int(len(pts) * grow))], np.int32)], False, 1.0, 2,
                                          cv2.LINE_AA)
                        if grow >= 0.99:
                            for seg in rings:
                                cv2.polylines(m, [np.array(seg, np.int32)], False, 0.8, 1, cv2.LINE_AA)
                    g_ = cv2.GaussianBlur(m, (0, 0), 3)
                    gx, gy = cv2.Sobel(g_, cv2.CV_32F, 1, 0), cv2.Sobel(g_, cv2.CV_32F, 0, 1)
                    ref = cv2.remap(fr, xs_ + gx * 40 * alpha, ys_ + gy * 40 * alpha, cv2.INTER_LINEAR)
                    glow = cv2.GaussianBlur(m, (0, 0), 5)
                    o_ = ref.astype(np.float32) + (m * 235 * alpha)[..., None] + \
                        glow[..., None] * np.array([255, 240, 200], np.float32) * 0.9 * alpha
                    fr = np.clip(o_, 0, 255).astype(np.uint8)
                    if t - f["a"] < 1.5 / FPS:
                        fr = cv2.addWeighted(fr, 0.75, np.full_like(fr, 255), 0.25, 0)
                    if shat:
                        kk, al_ = (t - t1) * FPS, alpha / 0.7
                        o2 = fr.copy()
                        for x0, y0, vx, vy, rot, vr, sz in f["_shards"]:
                            px, py, an = x0 + vx * kk, y0 + vy * kk + 0.6 * kk * kk, rot + vr * kk
                            tri = np.array([[px + sz * math.cos(an + q * 2.1), py + sz * 0.7 * math.sin(an + q * 2.1)]
                                            for q in range(3)], np.int32)
                            cv2.fillPoly(o2, [tri], (255, 250, 235), cv2.LINE_AA)
                        fr = cv2.addWeighted(o2, al_, fr, 1 - al_, 0)
            # bzzt: kick-locked glitch; the slice tears skip faces, the colour split does not
            for f in bzw:
                k_ = next((k for k in f["kicks"] if k <= t < k + 4 / FPS), None)
                if f["a"] <= t < f["b"] and k_ is not None:
                    full, split = _bzzt(fr, min(3, int((t - k_) * FPS + 1e-6)), int(k_ * 100))
                    if f.get("face_safe", True):
                        for bx, by, bw, bh in self.faces(fr):
                            x0, y0 = max(0, bx - bw // 3), max(0, by - bh // 3)
                            x1, y1 = min(W, bx + bw + bw // 3), min(H, by + bh + bh // 3)
                            full[y0:y1, x0:x1] = split[y0:y1, x0:x1]
                    fr = full
            # hard stop: the picture freezes on the last word and stays (one white frame on the hit)
            for f in hard:
                if t >= f["a"]:
                    if hold_hs is None:
                        hold_hs = fr.copy()
                        fr = cv2.addWeighted(fr, 0.4, np.full_like(fr, 255), 0.6, 0)
                    else:
                        fr = hold_hs.copy()
            # freeze card: the picture holds, the song runs on
            fz = next(((f["a"], f["b"]) for f in freeze if f["a"] <= t < f["b"]), None)
            if fz:
                if held is None:
                    hsv = cv2.cvtColor(fr, cv2.COLOR_BGR2HSV).astype(np.float32)
                    hsv[..., 1] = np.clip(hsv[..., 1] * 1.25, 0, 255)
                    held = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)
                fr = held.copy()
                if t - fz[0] < 1 / FPS:
                    fr = cv2.addWeighted(fr, 0.4, np.full_like(fr, 255), 0.6, 0)
            else:
                held = None
            for f in kal:
                if f["a"] <= t < f["b"]:
                    mix = 1.0 if t < f["b"] - 0.6 else (f["b"] - t) / 0.6
                    fr = cv2.addWeighted(self.kaleido(fr, t - f["a"], f.get("zoom", 2.3), f.get("spin", 0.6)), mix,
                                         fr, 1 - mix, 0)
            if inside(t, zoomw):
                z = sum(0.06 * math.exp(-12 * (t - k)) for k in ks if k <= t and inside(k, zoomw))
                if z > 0.002:
                    fr = self.warp(fr, 1 + z)
            for T in squashes:                               # squash pop: the frame lands with her
                if T <= t < T + 0.12:
                    e = math.exp(-28 * (t - T))
                    sy_, sx_ = 1 - 0.07 * e, 1 + 0.035 * e
                    M = np.float32([[sx_, 0, W / 2 * (1 - sx_)], [0, sy_, H * (1 - sy_)]])
                    fr = cv2.warpAffine(fr, M, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
            for T in shakes:
                if T <= t < T + 0.6:
                    amp = 14 * math.exp(-7 * (t - T))
                    fr = self.warp(fr, 1.04, amp * math.sin(t * 71), amp * math.cos(t * 53))
            if inside(t, rgbw) and any(k <= t < k + 0.09 for k in ks if inside(k, rgbw)):
                b_, g_, r_ = cv2.split(fr)
                fr = cv2.merge([np.roll(b_, 12, axis=1), np.roll(g_, 3, axis=0), np.roll(r_, -12, axis=1)])
            for f in halw:                                   # halation: warm red glow bleeding off bright lights
                if f["a"] <= t < f["b"]:
                    env = min(1.0, (t - f["a"]) / 0.6, (f["b"] - t) / 0.6) * float(f.get("amount", 0.5))
                    f32 = fr.astype(np.float32)
                    hl = np.clip(f32.max(axis=2, keepdims=True) - 190, 0, None) / 65.0
                    glow = cv2.GaussianBlur(hl[..., 0], (0, 0), 18)[..., None] * np.array([60, 110, 255], np.float32)
                    fr = np.clip(f32 + glow * env, 0, 255).astype(np.uint8)
            tw = next(((a, b) for a, b in trailw if a <= t < b), None)
            if tw:                                           # bright pixels linger, eased in and out
                env = min(1.0, (t - tw[0]) / 1.0, (tw[1] - t) / 1.5)
                f32 = fr.astype(np.float32)
                trail = f32 if trail is None else np.maximum(f32, trail * (0.93 * env))
                fr = np.maximum(f32, trail).astype(np.uint8)
            else:
                trail = None
            tight = wide = None
            iso = next(((a, b) for a, b in isow if a <= t < b), None)
            if inside(t, need_matte):                        # one matte per pair of frames at 48 fps
                if i - cache[0] <= 1 and (cache[2] is not None or not iso):
                    tight, wide = cache[1], cache[2]
                else:
                    tight, wide = self.mattes(fr, need_wide=bool(iso))
                    cache = (i, tight, wide)
            if iso and tight is not None:
                k = min(1.0, (t - iso[0]) / 0.06, (iso[1] - t) / 0.06)
                fr = self.isolate(fr, tight, wide, k, iso_hue[iso])
            if label_frames.get(i):
                fr = self.draw_labels(fr, label_frames[i], label_fonts)
            for n_, (a, b) in enumerate(tapew):
                if a <= t < b:
                    fr = self.tape_cut(fr, t, a, b, n_ * 7919)
            base = fr.astype(np.float32)
            ab, cb = self.layer(lb, lbw)
            outf = base * (1 - ab) + cb
            if tight is not None and ab.max() > 0.01:        # back half of the ring goes behind her
                m = cv2.GaussianBlur(tight, (0, 0), 1.0)[..., None]
                outf = outf * (1 - m) + base * m
            af, cf = self.layer(lf, lw)
            outf = outf * (1 - af) + cf
            if placed:
                outf = self.draw_overlays(outf, t, placed)
            for a, b in leakw:                               # warm flare drifting across, then fade to black
                if a <= t < b:
                    p = (t - a) / (b - a)
                    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
                    g = np.exp(-((xx - W * (0.2 + 0.5 * p)) ** 2 + (yy - H * 0.3) ** 2) / (2 * (W * 0.35) ** 2))
                    leak = g[..., None] * np.array([40, 150, 255], np.float32) * min(1, p * 2)
                    outf = 255 - (255 - outf) * (255 - leak) / 255
                    outf *= min(1.0, (b - t) / 1.2)
            for a, b in crtw:                                # switch-off: last, over everything
                if t >= a:
                    outf = self.crt_off(np.clip(outf, 0, 255).astype(np.uint8), t, a, b).astype(np.float32) \
                        if t < b else np.zeros_like(outf)
            enc.stdin.write(np.clip(outf, 0, 255).astype(np.uint8).tobytes())
            if i % 240 == 0:
                print(f"  {t:6.1f}s", flush=True)
        if self.tail and hold_hs is not None:               # held past the end in silence, then black
            blk = float(hard[0].get("black", 0.5))
            n0 = int(round(dur * FPS))
            for i in range(int(round(self.tail * FPS))):
                t = start + (n0 + i) / FPS
                if i >= int(round((self.tail - blk) * FPS)):
                    enc.stdin.write(np.zeros((H, W, 3), np.uint8).tobytes())
                    continue
                outf = self.draw_overlays(hold_hs.astype(np.float32), t, placed)
                enc.stdin.write(np.clip(outf, 0, 255).astype(np.uint8).tobytes())
        enc.stdin.close()
        enc.wait()
        for p in (src, fb_, fw_, bb_, bw_):
            p.kill()
        print("wrote", out)


def main(argv):
    # Words can be Japanese; a cp1252 console crashed printing them.
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if len(argv) < 2 or argv[0] not in ("measure", "cues", "burn"):
        sys.exit(__doc__)
    if argv[0] == "measure":
        ref = argv[argv.index("--ref") + 1] if "--ref" in argv else None
        cmd_measure(argv[1], ref)
    elif argv[0] == "cues":
        cmd_cues(argv[1])
    else:
        yunet = argv[argv.index("--yunet") + 1] if "--yunet" in argv else None
        pos = [a for i, a in enumerate(argv[1:]) if not a.startswith("--") and argv[i] != "--yunet"]
        if len(pos) < 3:
            sys.exit(__doc__)
        Burn(pos[0], yunet).run(float(pos[1]), float(pos[2]))


if __name__ == "__main__":
    main(sys.argv[1:])
