# Fitting the cuts and writing the plans

## 1. Choose hop kinds

**`motion_context`:**
- **R** = hop 1 or a **restart**: a cut to a new setup; its whole length plays. One at every
  section change and every new place.
- **C** = **continuation**: carries straight on from the previous hop's last frames; its first 22
  frames are the previous hop's and are dropped. For a section over 15 s, or to show travel.
- Hops 5-15 s, a continuation at least 6 s. How many continuations run in a row depends on the
  model stack (SKILL.md, *one take or many places*): ask what the user renders on. A stack that
  does not drift held a whole song of continuations with cuts inside the hops; on plain turbo,
  restart every 4-5.

## 2. Fit (MV)

```
python scripts/fit_cuts.py songmap.json --kinds R,R,C,R,... --cuts <t2> <t3:1> ... --end <lo>-<hi>
```

- One cut per hop boundary, from the section table. `t:N` lets a cut slide up to N bars inside a
  section; keep section starts (hooks, drops) at 0 flex.
- `--end`: just after the last sound to a second or two later, **but never past the end of the song
  file** (`--end` is in song time): the node refuses a chain that runs past the end of
  `master_audio_file` ("the last 0.73s would be locked to silence"). When the file ends on the last
  sound, `--end` is `<last sound - 1>-<file length>`.
- Take the best result: its `master_audio_start_s` and hop lengths go into the plan and graph.
  A worst cut under ~8 frames reads as on the beat. Nothing fits: add flex, change a kind, widen
  `--tol`, or split a section.

## 3. Shot plan

The authority on fields, directives and word budgets is the pack's `prompt_pack/SYSTEM_PROMPT.md`
(its `shot_plan` and "How long a beat has to be" sections).

```json
{"shots": [
  {"id": "01_arrival", "duration": "10 s",
   "directives": {"pace": "slow", "tail": "ongoing"},
   "beat": "..."},
  {"id": "02_floor", "duration": "12 s", "anchor": "restart", "refs": ["kai", "mira", "floor"],
   "directives": {"join": "hard_cut", "pace": "steady", "tail": "ongoing"},
   "beat": "..."},
  {"id": "03_floor", "duration": "6 s",
   "directives": {"join": "continuous", "pace": "steady", "tail": "ongoing"},
   "beat": "..."}
]}
```

`join` continuous | match_cut | hard_cut; `pace` slow | steady | brisk; `tail` ongoing | settle |
hold. Leave `camera` and `framing` out (SKILL.md, *camera in the beat*). The film's last hop: `tail: "settle"`
(a tease: `hold`).

## 4. Writing a beat

Each beat is an **arc**: an opening move, a change mid-hop, a definite end. Use the top of the word
budget (35-60 words for 8 s, 45-75 for 10 s, 70-100 for 15 s; `check_plan.py` enforces it), written
from the shot notes as what the camera sees.

Order inside a beat:
1. **A person acting, the place in that line** (SKILL.md, *person first*).
2. **Who sings, to where, and the mouth:** "raps fast and low, his eyes on the lens, his lips
   shaping every word" (never "into the camera", which pulls the shot in). The first line starts on a free body: finish any hand task at least 2 s
   before the first vocal, or the model runs the task late and the lips start a second or two
   after the words.
3. **Everyone else's action** at the same time.
4. **The change** (the beat hits harder, a door opens, the lights go out).
5. **How it is delivered,** never section names: fast, low, full voice, long notes, one line each.
6. **The end,** on what the next hop needs: a face before a `motion_context` continuation; an
   action with no line in it before the next window of a `sand_tie` take.

Templates:

- Restart, one singer + crew:
  > `@a <does X> in/through @place, <light detail>, and <raps fast / sings at full voice>, <his/her>
  > eyes on the lens, <his/her> lips shaping every word. Behind <him/her> @b <action> while @c
  > <action>. <Change>. @a <end move>, <face to the lens>.`
- Trade between two singers:
  > `... @a and @b take turns rapping to the lens, one line each, their lips shaping every
  > word. While @a raps, @b <action>; while @b raps, @a <action>. <end move>.`
- Continuation: the first sentence moves from the previous end pose:
  > `@a turns from <where the last hop left him> and <new move>, still rapping, his eyes on the lens ...`
- `sand_tie` take hop: the take's camera sentence word for word, then a few timed sentences
  ([one_take](one_take.md)):
  > `A medium shot of @a seated in @studio from her waist up; the camera drifts slowly left. At
  > 00:00.000-00:06.000, @a <sings / acts>. At 00:06.000-00:08.000, @a <an action with no line>.`
- Instrumental hop: only action and sound, no singing words, faces reacting, mouths closed.

**Barriers** (bars, gate, glass, railing): name the barrier's place in the frame as the plate has
it, which side the camera and each person are on, that it "stays fixed", and keep hands on it,
never through it. Don't walk anyone up to a barrier that was not already between them and the
camera. Two people on opposite sides: profile, both hands on the same bars from their own side.

**Strikes and breaks:** name the one person who strikes, put the target away from every body ("the
chain where it lies on the floor, far from @b"), keep everyone else busy clear of it, and say "only
@a strikes". Movement comes after the break.

## 5. Ref plan

```json
{"subjects": {
   "1": {"name": "the woman in the red leather jacket", "locked": "...", "context": "..."}},
 "refs": [
   {"tag": "kai", "file": "kai_sheet.jpg", "subject": 1, "retention": "fully_preserved",
    "shots": [1, 2, 3], "desc": "character reference sheet"},
   {"tag": "floor", "file": "casino_floor.jpg", "retention": "reference", "shots": [2],
    "desc": "casino gaming floor"}]}
```

- Characters ride every hop they appear in. Under `motion_context`, plates ride the hops that open
  in their place (hop 1 and restarts), plus any hop that cuts to it; under `sand_tie`, a long walk
  through one place carries that place's plate on every hop.
- At most 9 pictures per hop. Plate descs are a few words. Every restart lists its characters and
  its plate.

## 6. Check

```
<comfy-python> scripts/check_plan.py shot_plan.json ref_plan.json --map scene_map.json
#   add --no-mv for a film, --pin-mech sand_tie for a one-take piece
```

Fix every **error**. For every **lint**, fix it or tell the user why it is safe. Known noise: the
node's "@x is a new place" warning on hard-cut restarts. Then do the "review by reading" items.
