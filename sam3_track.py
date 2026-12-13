"""SAM3 people track for SWAP keyframe pins (overhaul CP-15).

`HTCSam3Track` runs ComfyUI core's SAM3 video tracker (`SAM3_VideoTrack`, text
prompt "person") over a SWAP clip on its trimmed 24 fps clock -- the clock painted
pins land on -- and saves, per tracked person, a mask every frame. One person keeps
one object id for the whole clip, through a split or a cut, so "who is where" in a
keyframe is read from the track, not guessed from left/right.

Output (`<output>/swap_track/<key>.npz` + `.json`):
  masks   uint8 [N, P, Hm, Wm]  (0/1, the track's own mask grid)
  json    {"n_frames", "people", "size", "frames": [[{"id", "box": [x0,y0,x1,y1] (0..1), "area"}]]}
The graph is CheckpointLoaderSimple (sam3.1) -> CLIPTextEncode("person") -> this node.
"""
from __future__ import annotations

import hashlib
import json
import os

import torch
from comfy_api.latest import io

from . import media as _media

TAG = "HandTieClips"
SUBDIR = "swap_track"
DECODE_SIZE = "0.5 MP"   # SAM3 resizes every frame to 1008 square; 0.5 MP is plenty
MIN_AREA = 0.0015        # a person under 0.15 % of the frame in a frame is "not there"


def track_key(video, start_s, end_s, aspect):
    h = hashlib.sha1(f"v2|{video}|{float(start_s):.3f}|{float(end_s):.3f}|{aspect}".encode()).hexdigest()[:12]
    stem = "".join(c if c.isalnum() else "_" for c in os.path.splitext(os.path.basename(video))[0])[:40]
    return f"{stem}_{h}"


def track_dir():
    import folder_paths  # noqa: PLC0415
    d = os.path.join(folder_paths.get_output_directory(), SUBDIR)
    os.makedirs(d, exist_ok=True)
    return d


def crop_to_aspect(frames, aspect):
    """`[N,H,W,C]` centre-cropped like `mv_studio.center_crop_to_aspect`."""
    import re  # noqa: PLC0415
    m = re.search(r"(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)", str(aspect or ""))
    if not m or float(m.group(2)) <= 0:
        return frames
    want = float(m.group(1)) / float(m.group(2))
    h, w = int(frames.shape[1]), int(frames.shape[2])
    have = w / float(h)
    if have > want:
        x = round((w - w * (want / have)) / 2)
        return frames[:, :, x:w - x] if x > 0 else frames
    if have < want:
        y = round((h - h * (have / want)) / 2)
        return frames[:, y:h - y] if y > 0 else frames
    return frames


def summarise(masks):
    """`masks` bool [N, P, H, W] -> per-frame `[{"id", "box", "area"}]` (people present)."""
    n, p, h, w = masks.shape
    out = []
    for k in range(n):
        row = []
        for i in range(p):
            m = masks[k, i]
            area = float(m.float().mean())
            if area < MIN_AREA:
                continue
            ys = torch.nonzero(m.any(dim=1)).flatten()
            xs = torch.nonzero(m.any(dim=0)).flatten()
            row.append({"id": i, "area": round(area, 5),
                        "box": [round(float(xs.min()) / w, 4), round(float(ys.min()) / h, 4),
                                round(float(xs.max() + 1) / w, 4), round(float(ys.max() + 1) / h, 4)]})
        out.append(row)
    return out


class HTCSam3Track(io.ComfyNode):
    @classmethod
    def define_schema(cls):
        return io.Schema(
            node_id="HTCSam3Track",
            display_name="HTC SAM3 People Track (SWAP)",
            category="Hand Tie Clips",
            description="Finds and follows every person through one shot of a clip with SAM 3.1, so the SWAP "
                "tab can show who is who and which person each shot pin swaps. The SWAP tab builds and "
                "queues this node for you; you rarely need to wire it by hand.",
            is_output_node=True,
            inputs=[
                io.Model.Input("model", tooltip="SAM3 (sam3.1_multiplex_fp16) from Load Checkpoint."),
                io.Conditioning.Input("conditioning", tooltip='CLIPTextEncode of "person" with the SAM3 clip.'),
                io.String.Input("video", default="", tooltip="A clip in input/h3_refs."),
                io.Float.Input("start_s", default=0.0, min=0.0, max=36000.0, step=0.01,
                               tooltip="Where the shot starts in the clip, in seconds."),
                io.Float.Input("end_s", default=0.0, min=0.0, max=36000.0, step=0.01,
                               tooltip="Where the shot ends, in seconds. 0 = to the end of the clip."),
                io.String.Input("aspect", default="", tooltip="The SWAP render's aspect: frames are cropped like the pins."),
                io.Int.Input("max_objects", default=6, min=1, max=16,
                             tooltip="Most people to follow at once. Raise it for crowd shots; extra slots cost time."),
                io.Float.Input("threshold", default=0.5, min=0.05, max=0.95, step=0.01,
                               tooltip="How sure SAM3 must be that something is a person. Lower finds small or "
                                       "half-hidden people but may pick up statues or posters; higher misses them."),
            ],
            outputs=[io.String.Output(display_name="track_json")],
        )

    @classmethod
    def execute(cls, model, conditioning, video, start_s=0.0, end_s=0.0, aspect="",
                max_objects=6, threshold=0.5):
        from comfy.ldm.sam3.tracker import unpack_masks  # noqa: PLC0415
        from comfy_extras.nodes_sam3 import SAM3_VideoTrack  # noqa: PLC0415
        import numpy as np  # noqa: PLC0415

        frames = _media.load_video(video, start=float(start_s), end=float(end_s), size=DECODE_SIZE)
        if frames is None:
            raise ValueError(f"{TAG}: SAM3 track: clip '{video}' not found")
        frames = crop_to_aspect(frames, aspect)
        n = int(frames.shape[0])
        from . import swap_pick as _sp  # noqa: PLC0415
        cuts = _sp.detect_cuts(video, start_s=float(start_s), end_s=float(end_s), n_frames=n)
        shots = _sp.shots_of(n, cuts) or [(0, n)]

        shot_masks = []
        max_p = 0
        mh, mw = 8, 8
        for a, b in shots:
            sub = frames[a:b]
            res = SAM3_VideoTrack.execute(images=sub, model=model, conditioning=conditioning,
                                          detection_threshold=float(threshold),
                                          max_objects=int(max_objects), detect_interval=6)
            td = res.args[0] if hasattr(res, "args") else res[0]
            packed = td.get("packed_masks")
            sn = int(sub.shape[0])
            if packed is None or int(packed.shape[1]) == 0:
                sm = torch.zeros(sn, 0, mh, mw, dtype=torch.bool)
            else:
                sm = torch.stack([unpack_masks(packed[:, i].cpu()) for i in range(int(packed.shape[1]))], dim=1)
                mh, mw = int(sm.shape[2]), int(sm.shape[3])
            max_p = max(max_p, int(sm.shape[1]))
            shot_masks.append(sm)

        if max_p == 0:
            masks = torch.zeros(n, 0, mh, mw, dtype=torch.bool)
        else:
            padded = []
            for sm in shot_masks:
                sn, sp_n, sh, sw = sm.shape
                if (sh, sw) != (mh, mw):
                    sm = torch.nn.functional.interpolate(sm.float(), size=(mh, mw), mode="nearest").bool()
                if sp_n < max_p:
                    pad = torch.zeros(sn, max_p - sp_n, mh, mw, dtype=torch.bool)
                    sm = torch.cat([sm, pad], dim=1)
                padded.append(sm)
            masks = torch.cat(padded, dim=0)
        rows = summarise(masks)
        key = track_key(video, start_s, end_s, aspect)
        d = track_dir()
        np.savez_compressed(os.path.join(d, key + ".npz"), masks=masks.numpy().astype(np.uint8))
        meta = {"video": video, "start_s": float(start_s), "end_s": float(end_s), "aspect": aspect,
                "n_frames": n, "people": int(masks.shape[1]),
                "size": [int(frames.shape[2]), int(frames.shape[1])], "frames": rows}
        with open(os.path.join(d, key + ".json"), "w", encoding="utf-8") as f:
            json.dump(meta, f)
        seen = [sum(1 for r in rows if any(o["id"] == i for o in r)) for i in range(int(masks.shape[1]))]
        print(f"[{TAG}] SAM3 track: {n} frames, {int(masks.shape[1])} people "
              f"(frames seen per person: {seen}) -> {SUBDIR}/{key}.json", flush=True)
        return io.NodeOutput(key, ui={"text": [key]})


NODE_CLASS_MAPPINGS = {"HTCSam3Track": HTCSam3Track}
NODE_DISPLAY_NAME_MAPPINGS = {"HTCSam3Track": "HTC SAM3 People Track (SWAP)"}
