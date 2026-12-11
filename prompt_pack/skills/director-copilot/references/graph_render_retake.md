# Graph, render order and retakes

## Graph

Start from **the user's own graph** if they have one (their models, LoRAs, sampler and seed stay as
they are; their sampler choice is not a bug), else the pack's `workflows/HandTieClips_Starter.json`.

```
python scripts/build_graph.py TEMPLATE.json --list          # every widget and its value
python scripts/build_graph.py TEMPLATE.json OUT.json \
    --shot shot_plan.json --ref ref_plan.json --map scene_map.json --waivers waivers.json \
    --set pin_mech=motion_context "aspect=16:9 landscape" master_audio_file=<song file> \
          master_audio_start_s=<from fit_cuts> cache_hops=on \
          "establish=" "prompt_prefix=<one line of look, e.g. Cinematic heist film music video, moody teal and amber lighting>" \
    --save-prefix video/HANDTIECLIPS/<project> --sla-heavy --title "<project> (MV)"
```

- **The node's own docs are the authority** (its tooltips and `prompt_pack/SYSTEM_PROMPT.md`).
  Set every widget you rely on here: a reused graph keeps the last project's `establish` and
  `prompt`.
- `--sla-heavy` sets `H3SLAAttention` `reference_protection` to Heavy Enforcement when the graph
  has that node; MVs and films with sheets want it.
- **Films (no `master_audio_file`)**: `--sla htc` (default) replaces the template's
  `H3SLAAttention` with HTC's `HTCSparseAttention` (manual SLA, keep = the template's
  sparsity, `sink_mode exact_prefix_rows`: text, reference pictures, voice clips and the
  target audio stay exact). `--sla plaguekind` keeps `H3SLAAttention` with `protect_audio` on.
  Unproven on a render until its 8-step A/B; MVs are untouched.
- **The audit gate:** with `--shot`/`--ref` the script runs `check_plan.py` on the plan with the
  map and writes nothing while any error, warning or lint is unresolved. Errors must be fixed.
  Anything else is fixed or listed in `waivers.json` as `{"match": "text of the line", "why": "the
  reason it is safe"}`; a waiver without a reason is refused. The passed run prints every waiver:
  that is the audit you hand the user.
- `pin_mech`: `motion_context` for many places, `sand_tie` for one take (SKILL.md). `hand_tie` is
  retired (renders as `auto`).
- `establish` empty (`"establish="`) when `prompt_prefix` carries the look. It is added to hop 1,
  so the same line twice doubles the look and any place words in it. A graph reused from another
  project keeps that project's `establish`: clear or rewrite it. Its one job is the medium on hop 1 when nothing else names it.
- `prompt_prefix` is the look only (grade, medium, lens, era), one sentence. Weather and places in
  it reach every hop, interiors included; put them in the beats. `prompt` can hold one line about
  the video.
- `cache_hops=on` makes retakes cheap. `aspect`: "16:9 landscape", "9:16 portrait", "1:1 square";
  ask.
- Save the graph next to the plans with a **board**: section table, hop table (song time, length,
  R/C, place, who sings, everyone else), settings, what to check, and the estimated render time.

## Render order (tell the user)

1. `dry_run = on`: builds every prompt without rendering; read them on the node's `info` output.
2. `render_through = <a few hops>`: a short first render covering the first join, every character
   and the lip sync.
3. **Watching from elsewhere.** The node serves a phone-friendly monitor at
   `http://<pc-ip>:8188/h3_ref_chain/monitor`: hop strip, estimated finish, and each finished hop
   looping, read from the hop cache (needs `cache_hops=on`; works whoever queued the run). Tell the
   user it needs ComfyUI started with `--listen`, which opens all of ComfyUI to their home network,
   and that away from home the safe route is a private network such as Tailscale, never a
   forwarded port. Inside ComfyUI, the R2 Timeline's "wall" chip shows the same looping tiles.
4. The full run. Give the time up front (an 8-9 s hop at 576p takes about 4 minutes on a 32 GB
   card; an 18-hop, 2.5-minute video about 75). Once the user has queued it, it is a pass or a fail; never plan a re-render of the whole
   piece to fix a few seconds.

## Retakes

**Build a retake graph from what the user actually rendered, never from the template or your own
plan graph.** The render's `.mp4` embeds its workflow: extract it and edit that (a plan graph at
another resolution re-rendered a whole film). A fix never removes what the lyric or story pays off
(the fall the words sing about); fix the cause instead. A one- or two-hop fix stays small: paste
text for the shot cards, not a rebuild. The hop
cache keys every hop on the model and every LoRA's on/off and strength, and on the attention
patch's settings (a sparse-attention engine switch re-renders everything); users change these in
the UI between the build and the render. Before handing over a retake graph, read the last run's
`LTX_lora_loader` lines and `hop cache: ... model <key>` line in the ComfyUI log and make the graph
match them exactly; tell the user the key to expect. A mismatch re-renders the whole piece.

With `cache_hops` on, a hop whose inputs did not change loads from disk. To retake one hop, change
only that shot. A `motion_context` continuation after it re-renders too (it starts from the changed
frames), and so does the next continuation after that, up to the next restart: a restart starts
fresh, so it and everything after it load from cache. Tell the user how far the re-render runs
(changed hop to the hop before the next restart), and when you can choose where a fix goes, prefer
a hop followed by a restart; under `sand_tie` only the changed hop's window re-renders. `locked: true` reuses a
shot's old render even when its inputs changed (needs a stable `id`); its join with a changed
neighbour was never generated, so lock continuations with care.

When the user won't reload the graph, give the text to paste into each shot card plus any field
changes as a short list. One change per retake, so the next render tells you something.

### Symptom, cause, fix

| The user sees | Likely cause | Fix |
|---|---|---|
| The hop opens on the empty plate | first sentence is about the place | lead with a person acting, place inside that line |
| The camera snaps to the plate's view | plate angle fights the beat's camera | a plate from the beat's camera, or drop the plate from that hop |
| A dashcam facing out | camera line without a direction | position + facing + whose faces fill the frame |
| A hard cut at the start of a continuation | the first sentence states a new pose or place | open by moving from the last pose |
| A different face after a continuation | the hop before ended wide or from behind | end it on a face, medium or closer |
| A thing that should show once keeps showing (gum in her mouth, a prop in every hand) | a fixed phrase naming it pasted into every window | keep the phrase only in the shots that need its words |
| A small jump inside a hop, no join there | an in-hop cut with a half-blend frame | fix in post: a whip across it that repeats the frame before the blend ([post](post.md)) |
| Mouths moving over an instrumental | a singing beat over no vocals | action only; check the section table |
| One person idle during a verse | only the singer has an action | a concrete action for the non-singer |
| Two people from one character | "they" for one person | the tag, or he/she |
| The character sheet layout itself | the beat names no place | a depicted place in the action line |
| People warp through bars or glass | sides of the barrier never fixed | barrier place, each side, "stays fixed", hands on it |
| Two people strike, or the held one is hit | target on someone's body | one striker, target away from every body |
| A confused, mushy hop | too many actions, camera fights plate | one camera, one place and one action per person |
| A character talks to the audience | no eyeline, or a line with no listener | three-quarter, eyes on the other person in a named direction |
| Babble after a line | no closed mouth and sound after the last line | "presses his lips shut", then a sound (lint `after-line`) |
| Speech nobody wrote, mid-hop | a silent face with no mouth state or nothing to do, a voice on a silent hop | mouth state and business; voiceless row |
| The listener beside the lens, staring in | camera in the listener's seat | camera beside the listener, gaze "well to the left of the camera" |
| Someone turns to the lens side-on | "toward the camera" in a profile framing | "in profile, facing @a" |
| Two people swap seats | seating given from one end, read from the other | restate the seating in each shot's frame |
| A person jumps back between cuts | different gap, or a sprint needs room | the same gap as a number; a short run-up |
| Someone overshoots into the lens | a run with no stop (lint `no-stop`) | a stop against a person or thing, or "out of frame past the lens" |
| A copy of a character in a doorway | a sound behind a door in frame | the source behind the camera, or the newcomer's row on the hop |
| A prop doubles, changes or appears | uncounted after a cut, or no picture | count and own it; a key prop gets a picture |
| A mark draws itself on a page | a hand touches it | "already there and unchanged", the hand beside it |
| Someone climbs out of the boot | a car exit | start beside the open door, or side-on with the door named |
| A non-singer lip-syncs (MV) | their solo over vocals | move it to an instrumental bar, or keep the singer in frame |
| The passenger at the wheel | a lone person in a car shot | the driver's hands in frame, or the empty side named |
| The street runs backwards | outside motion not tied to the car | lights coming toward the camera, sliding back past the windows |
| A stranger in a mirror | a mirror with nobody named in it | name who is reflected, or turn it away |
| A person warps during a circle | a full orbit | half a turn at most, stopping on the face |

Believe what the user reports. Diagnose from the beat, the plate and the settings, and give the
replacement.
