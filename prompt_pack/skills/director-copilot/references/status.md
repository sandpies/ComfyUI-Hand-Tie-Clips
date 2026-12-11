# Which rules are proven

One line per finding: what to lean on, what failed, what is still a guess. The renders behind each
line are in [the evidence log](status_log.md); read it only when a verdict is in doubt.

**How a line moves.** For each piece, pick two or three unproven lines the story can test and tell
the user which. A line moves up only when the user has watched the render and says it held. Your own
frame stats and audio levels can move a line down, never up. Write the evidence in the log first,
then change the line here.

## Proven: lean on these

**Joins and form**
- `motion_context`: three continuations in a row in one scene; a 2.5-minute film of cuts, tracks and arcs written from a scene map.
- `motion_context` on a stack that does not drift: a whole 2.5-minute MV as one restart plus 17 hard-cut continuations, 13 places, cuts inside the hops: no drift, accepted.
- `sand_tie` fixed-camera take with no lines, five windows, three position changes: held as one shot.
- Every new place on an MV as a hard-cut continuation (no anchor), the hop before ending on her face at a new size and angle: seven in a row held.
- Retaking one hop and locking every hop after it (`locked: true`): the locked hops came from cache, and the join read as a cut.
- (Retired: `hand_tie` held a 12 x 15 s one-place song; the node now renders it as `auto`.)

**Camera and cuts**
- The camera written in the beat's prose, `camera` and `framing` left empty.
- `[Shot N]` cuts with timed action: 3-4 per hop with lines, 4-8 per hop without (73 shots in 15 hops held).
- Every cut re-places everyone; a continuation's `[Shot 1]` does not cut for 2 s.
- Moves that held: hold, arc (half a turn, stopping on the face), rise, push in (rationed), track or back away ahead, tilt up, crash zoom, drone high wide, low mount, helmet POV, whip pan landing dead still, eye macro, worm's-eye, fisheye close, handheld with tilts, Dutch tilt per beat, top-down from its own plate, flat white or black void shots inside a plated hop.
- A restart that cuts on an action into a clearly new angle and size reads as a cut; the same framing reads as a jump.
- An entrance, an exit or a vanish played as one take with the camera moving; a vanish revealed by a move, not by a cut.
- A slide down an escalator's steel divider toward a low camera, already seated on it at frame 0. From a dozen steps up it read far and mushy: start a few steps above, medium full.
- A match cut on a small object; a flashback in its own light, with white dips in and out.
- A straight rise from above a performer lying on her back into a second plate on the same hop (roof plate -> high drone plate), 8 s at 576p: held, plate stable.
- Two outfits of one performer in one hop, each sheet on its own `[Shot N]`, split by a cut into black or white: a clean costume change.
- A stage mic: the spot "standing behind the ... stand, the stand between her and the camera, the microphone in its clip just in front of her mouth" kept her behind it; a lift-off as "pulls the microphone up out of the clip toward her ..., the stand staying upright and fixed", then a small step round one named side of the stand, came off clean. Write it ~2 s before the moment.
- A plate cropped close round the performer's spot (a 2x crop of the full plate) plus sizes written as what fills the frame kept singing shots close; the full plate opened them wide.
- An event a plate shows (fireworks) is not drawn from the plate alone; named in the beat ("pink and gold fireworks burst over the towers"), it appeared and animated.
- A surface that turns springy under a landing (a canvas awning; rooftop concrete sinking "in a wide ring like a trampoline" and snapping back flat), the camera riding beside her or low tilting up: gave and recovered, one performer, no smeared legs. At real speed with fast launch verbs ("catapults her up in a split second"), the give written as a shape, and two or three bounces per window ("quick and high"): high tucked jumps, not slow motion.

**People, faces and lines**
- Film eyelines three-quarter toward the camera, eyes on the other person; closes from beside the listener with the gaze "passing well to the left of the camera".
- Closes written "alone in the frame, nobody else is in the frame", with a short place, not the wide's full spot phrase.
- Three speakers in a chosen order, each line its own shot with the speaker alone; after the last line, the mouth closed and a sound named.
- Voiced rows on speaking hops only; five voiced characters across a film, at most three per hop, about two words a second.
- A lower-face skull half-mask that sings or speaks through the jaw ("the jaw ... working with every word"); a masked character masked from the first frame, the phrase naming what shows round the mask. Its teeth open and close like a mouth; for a rigid mask write it as one fixed piece ("its skull teeth clenched shut and unmoving"), the voice "coming from behind the rigid skull mask", and the brows and eyes acting (that version not yet rendered).
- Named pose hits that land on the downbeat and freeze, in place of "dances".
- One named `poses.json` idol move per window (adapted, standing tall, crouches knees together): 12 of 12 rendered as intended. One move per 4 bars with a calm camera on a bare set read static: energy comes from more moves per bar, cuts or a moving camera. "Chest pop" pulled the camera onto her chest; write shoulders and ribs.
- Dance as ONE uncut take (9:16, 14 s, two dancers): 3-4 timed windows of 2.6-4.4 s, each one primary groove (shoulder pop, hip roll, bounce) plus companion layers on every other part at once (one hand arcing at a named angle, the other on the hip, hair whipping with the snap, heels on downbeats and toes on offbeats, head tilt), bound with "while / ;", the BPM and kick named, one slow dolly push over the take. What differs from the failures below: layered at once, not a word list and not moves chained one after another; one long take, not one move per short cut.
- Symmetric character designs hold identity across angles.
- A solo singer's identity as a RefMod built from her character sheet at `mode=encode` (ref row `source: "refmod"`): held her across a 17-hop `motion_context` MV. Build it from the sheet in the outfit the piece uses: a mod carries the clothes too.
- Simultaneous actions bound with "and / while / as / ;", sequence with "then".

**Props, plates and places**
- Plates shot from the shot's camera, one per shot in multi-shot hops, two per set (a view and its reverse).
- Props fixed by colour, count and parts; a key prop with its own picture and tag held one design across five hops; a handover as its own timed action.
- A spot phrase that fits the furniture as the plate draws it; a walk routed over open floor the plate shows.
- An outfit phrase naming the garment's defining cut, in every shot that shows the person.
- Legwear named "solid matte black leggings" instead of "tights" read solid even on a sheet with slightly sheer tights. "Tights" pulls toward sheer hosiery.
- A vehicle with its own sheet and matching plates: one car across seven angles. Car interiors with no plate, kept medium or close.
- A person on a flat solid colour background with no plate.
- Stylised films: the medium named in every plate prompt, `establish` and `prompt_prefix`.
- A multi-view location sheet of one interior held on the first try when written strictly: a header "strictly consistent across all panels"; solid windowless side walls; counts as "strictly three", "one single"; furniture fixed absolutely ("squared straight against the front-left wall, never angled"); every panel listing what sits left and right in it. A bad panel is blanked, the rest kept.

**Story, MV energy and finish**
- Three or four turns a minute; a tease held 2-3 s with `tail: hold`.
- An MV written from a half-page treatment (one idea, a hook that grows, intercut worlds) before any shot table.
- 10-15 places taken from the lyrics on one route through a city, each place change on her move toward the next stop.
- An `fx.json` effect on every MV hop from hop 1, each landing on a named move or beat.
- Objects floating round a still, grounded performer as the hook, growing each section, with "her feet planted on the ground, her shirt hanging down" on every float shot.
- Post text and fx chosen from samples burned on real frames ([post](post.md)); hero words, not subtitles; reused words carried across renders by a measured audio offset.
- Post: a camera whip across hard cuts along her travel, faint bubble-pop wipes on place changes, words that burst into pieces, a glitch hit on the first word of each shout, punch zooms in the vocal gaps.
- A mono grade in the edit on a colour render, one ffmpeg pass at the source bitrate.

## Failed: what the model did instead

- A plate's contents listed in the beat: the shot went wide to show it all.
- A stock mouth phrase naming the gum she chews ("chewing pink gum, her lips closed") pasted into every silent window: a blob of gum in her mouth in every close-up. Keep a thing's name to the shots that should show it.
- The whole outfit named down to the shoes with no size written: head to toe and far, faces mushy (about ten such shots in one MV). Write the size and how close the camera is.
- A generic dance list ("hops foot to foot, feet crossing, hips snapping, shoulders rolling, arms swinging loose, head bobbing") and three different pose hits on consecutive 176 BPM beats: kooky on a cool, sexy reference. Use one named catalog move (poses.json `dance_kpop_*`, dance_vocab pacing: hit and hold, built from the feet up) per bar or two, each hit held a full bar with attitude in the face; let the camera carry the speed.
- "A camera rigged to her chest, facing her face" (SnorriCam): she wore a chest harness with the camera on it. Write what the frame shows (face locked centre, world swinging behind).
- Dance hits with knees bent wide and hips cocked: a wide squat stance, awkward and leggy, funny not stylish. Cool hits stand tall: weight on one leg, the other foot pointed, shoulders and chin doing the attitude. The SandTie dance sets (`htc_sandtie/data/dials/poses.json`, `dance_kpop_*` / `dance_tiktok_*` / `dance_douyin_*` / `dance_street_*`) are inspiration to borrow, mix and adapt, not a one-preset-per-window mapping.
- Named idol moves chained 2-3 per window, full length, on 8-step turbo: the poses at each end held but the moves between them blended into a wide-stance shuffle with arms flapping. Footwork moves vanish in baggy trousers; "arms flung wide" / "side to side" widen the stance. One move per window, the hit held, upper-body moves framed medium, the camera carrying the speed.
- One place cut back to the same starting setup over and over: it read as repetition. In one place, prefer one long fast take over repeated cuts.
- A tiny far figure written as travelling past several bends in one window: drawn as two of her on two bends at once. Write one figure at one bend, "one single small figure".
- Half-time body moves on a fast song (176 BPM: walk verbs, one move per 3-5 s window, the camera backing away at walking pace): a slow walk while the song speeds by; `pace: brisk` did not save it. A fast song wants short shots and fast verbs (sprint, leap, vault, skid, slam) landing in freezes.
- Standing centre frame gesturing at the lens, shot after shot: the plate became wallpaper. Use the place (perch, crouch, lean, leap) and frame off centre.
- A descent toward a low camera with no start mark, framed knees up: she walked backward up the stairs first to make room. Start her "already on the top step ... facing down it", full shot, and end-mark where she lands.
- A turn onto a part of the set the plate does not show, played on screen: she walked back the way she came and the stairs morphed. Put the turn across a cut.
- "Into the camera": the camera travelled toward the lens. Write "her eyes on the lens".
- A close carrying the wide's full spot phrase: a second full-body copy appeared behind.
- A single "alone in the frame" whose spot names the thing a neighbour is working at: the shot went wide enough to draw the thing with nobody at it, and the neighbour read as gone. When the neighbour stands right beside the speaker, cover the line as a two-shot, each with business and a mouth state.
- A bounce (launch, hang, drop) given a 3-4 s window with float words ("hangs", "flies up"): slow motion. A bounce cycle is about 1-1.5 s; write fast launch verbs, two or three bounces per window, half a second at the peak.
- A hop's end state in its own short last window: a hard cut there. A backward fall in a 1.9 s last window with the camera rushing to her face showed no fall. A fall gets its own shot of 2 s or more, full body, the drop below in frame, and the next hop opens on the body still falling into frame.
- A camera "diving from high above" while the plate is shot from deck level: the first second snapped to a top-down view and moved her. Open on the plate's own camera height, or give the high view its own plate and shot.
- A waacking whip as a full shot from the floor in a 1.8 s window: a held pose with one arm up. Fast arm-only moves at full length render as a pose; keep arm moves medium or use whole-body moves that travel.
- Leans, perches, struts and points standing in for dance on an up-tempo MV: barely any dance, a slideshow. Every MV hop over music carries a named dance move; attitude poses go between moves.
- A continuation's first line at 1.0 s: sound runs early, so its first words fell inside the dropped join and were cut. Start a continuation's first line at 2 s or later.
- A recurring prop held by words alone: the design changed every time.
- A performer written rising up through the floor on a stage lift, half out at frame 0, medium shot: it played as her stepping backward up onto the stage. Open level with the floor, or show the rise in a low close with the floor edge sliding down past her.
- A mic left unnamed in a shot where she jumps beside its stand: it vanished. Lifting a mic off its stand in one take: the stand came with it and clipped through her. Name the prop's state in every shot, keep big moves clear of the stand, and take it off across a cut.
- An entrance through the street door shot from the plate's reverse panel: a second, invented door appeared at the frame edge and he came in through it, twice. Open with him already a step inside, or keep the door out of frame.
- Speaker numbers changing between a hop and its continuation: the voices followed the previous hop's numbers and the timbres swapped. The node now puts every hop in speaking order (first speaker = Picture 1, Audio 1, S1).
- Timed windows (`At mm:ss-mm:ss`) in multi-shot dialogue hops: lines landed in the wrong shot and on the wrong mouth; the same lines as shots in order with no timestamps held.
- A run away from the camera without "her back to the camera": played in reverse. A run toward a place shot from in front: the place came out behind her.
- "From beside @b" with the two apart: @b drawn at the speaker's shoulder.
- A masked face with no mouth state, or nodding in a close, on a speaking hop: the mask spoke.
- Someone in the scene left off a continuation: the look landed on someone else.
- "Toward the camera" in nearly every shot: far too many lens looks.
- A story readable only with the plot in hand (no want, an untriggered flashback).
- `sand_tie` lines stacked in one timed sentence ending a window: the lines were spoken again.
- An outfit phrase only in `[Shot 1]`: the garment changed after the cut.
- A prop taken off a hop whose camera sees where it rests: it popped back on the next hop.
- A cut in the middle of one continuous action: read as a jump.
- A cut to a slightly tighter size on the axis where a camera move just stopped: read as a skip.
- An in-hop cut sometimes carries one half-blend frame: a small hop on screen. Step through every in-hop cut frame by frame before the post pass and cover one with a whip that repeats the frame before.
- A floating or changed thing named only in the shot where it changes: gone after the next cut. Name it in every later shot until it changes back.
- A gag on something a person already wears (turn his cap round): a second cap was put on, or the worn one vanished at the cut. Keep gags on the body and name the worn item "on his head" as a state.
- A frozen extra written "frozen mid-step" in a tracking shot: walked backward, then froze. Write a planted stance ("standing ..., both feet planted").
- Someone in a scene left out of a hop's END frame: in the continuation they appeared from nowhere.
- Someone sitting in frame left out of a shot: popped in at the next cut with a new prop.
- A tilt past a counter to the floor behind it: the counter vanished.
- A spot asking for contact the plate cannot give: the person sat on air.
- Three speakers trading lines in one wide; six shots in a 14 s hop with lines: lines went to the wrong faces.
- A swing round a pole with the feet together: the legs merged at the pole.
- A near-photographic plate in an anime piece: the body came out realistic.
- One gesture for a whole window ("slicing one hand on every beat"): it looped. Many short timed windows inside one take: stutter cuts.
- The same to-lens rap clause on every shot of an MV: a slideshow.
- A multi-view location sheet of one interior written loosely (angle names per panel, rotation left to the model): the furniture moved between panels across five image models (the strict version above held).
- Post: a short speed ramp, a breathing letterbox, colour isolation from a loose matte or on a close-up, a kaleidoscope over a face, a text ring at face height, a swell zoom under the render's own push-in, a white pop flash on a burst the render draws, whip + bloom on a bright day sky, every-beat pulses (flicker). Edit grade: `colorhold` on flames leaked onto skin.

## Unproven: one failure each, test before a piece depends on it

- Camera placement (floor, body mount, air, whips) over move variety for MV energy.
- A new named move every bar or two; at most two timed windows inside one continuous take.
- A recurring masked or costumed character needs the sheet on every hop he appears on, even far.
- Never writing a masked character unmasked; start him masked.
- A `motion_context` restart on a stack with sheets put the sheet in frame 0 (seen again: a 15-restart MV, one restart opened on the whole sheet for ~0.3 s, and every other restart on a far full-body wide for ~0.3 s before the written framing). The hard-cut continuation (above) is the alternative, not yet A/B'd; in post, hold the first clean frame over a restart's first ~0.3 s.
- `sand_tie` dialogue with one line per timed sentence and every window ending on a line-free action.
- Dialogue at about two words a second without gibberish or swapped mouths.
- Three voice clips on one hop: one single-hop test held, but a 7-hop film on the same stack still mixed voices, and on another stack one of three lost its clip and took another's timbre. Two voices per hop held. Until retested: at most two voiced rows per hop, the third person silent (voiceless row) on that hop.
- Voices kept clearly apart in pitch and texture: two voices 6 Hz apart swapped timbre on most lines even with every line tagged; a voice far from the others held 5 of 5.
- A missing accent can be a swapped voice: fix the swap first.
- Three plates of one room from one floor plan, or edited from one master picture.
- `dialogue_lock` on `motion_context`: safe, never yet seen removing babble.
- A prop sheet for a prop that changes state.
- A continuity sheet vetted before the beats, spots checked as `states`.
- Off-frame eyeline side matching the side in the wide.
- A continuation as one take with the cuts in restarts.
- A footstep sound and an end mark after every step.
- A lone short line in a long window said twice; fill the window.
- The adult page's laws across hops and joins.
- Energy and expression small to medium in chains, pose-locked at joins.
- A reveal kept dry by naming the room sound across the cut.
- A high angle over sheeted people with no plate from that height.
- A view that turns round with every person given a side again.
- A score over a no-line hop in a busy place.
- A background figure kept to a pose.
- Cutting between two places inside one hop.
- Look-alike hair swapping glasses between people.
- A hand action on a prop written step by step.
- A masked character still on speaking hops, his reactions on no-line hops.
- Silent faces given business with its own sound.
- A chase from many camera places, screen direction fixed.
- A camera device into a memory, mirrored on the way back.
- A different reaction for every face; blinks written.
- Hand tasks finished 2 s before a performer's first vocal.
- Far shots reworked to a medium size with "the camera close" and the cropped outfit phrase: about half came out close in one MV; why the rest stayed far is not known yet.
- A full-length move written "the camera close and low, tilting up": framed only the legs, then drifted to a far wide. A restart on a cropped plate still opened far for ~0.6 s.
