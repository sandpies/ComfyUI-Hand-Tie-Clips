# H3 Native Production & Kinetic FX Guide (MV / Longform Reference)

Verified on real MiniMax H3 renders (15 s `16:9` single-character Ref2VA tests, one effect at a time, plus a combo reel). All verified FX below live in `htc_sandtie/data/dials/fx.json` under group `00 · Kinetic & Editorial Motion FX`.

Use this guide when directing music videos, kinetic editorial reels, or stylized longform hops so every visual hit is grounded in proven H3 prompt grammar instead of guesswork.

---

## 1. Non-Negotiable Empirical H3 Laws (Read First)

1. **Pure-BGM Audio Priority (`overall_soundscape: N/A`):** Heavy SFX in `overall_soundscape:` ducks `non_diegetic_music:` in H3 (the audio head prioritizes foley and buries the track). On music videos and kinetic reels, set `overall_soundscape: N/A` and let `non_diegetic_music:` own the audio stage. `htc_sandtie/finisher.py:is_pure_bgm_soundscape` auto-enforces this for `fx_kinetic_*` and `style_kinetic_*` when music is active.
2. **Anti-Clop Footstep Law:** Never write bare `footsteps` or `footfalls` in `overall_soundscape:` — H3's audio prior maps bare footsteps to loud hard-heel clop-clops even when the subject is barefoot. Name the exact sole + surface texture (`soft muffled bare-skin padding`, `soft muffled rubber-sole scuffs`, `dull heavy rubber-tread thuds`, `crisp hard-heel clicks` ONLY for heels/leather dress shoes) and omit step foley on carpet, beds, or upper-body shots.
3. **Force Hard Cuts With Angle + Pose + Backdrop Jumps:** If `[Shot 2]` only tightens framing (`wide` -> `waist-up` -> `close-up`) on the same pose/backdrop, H3 lazily blends it into one slow dolly push-in and **skips** cut-triggered FX (35mm burns, VHS tears, glass shatter, datamosh). Always pair a hard cut with a distinct angle, pose, or backdrop color shift.
4. **Direct Every Panel Spatially on Multi-Window FX:** For `2×2 contact sheet`, `3-row triptych`, `mirror-slice`, and `diagonal comic panels`, explicitly describe what is happening inside **every individual panel** on **every return** — otherwise H3 recycles the first grid layout verbatim.
5. **Never Name Physical Camera Props in Surveillance / POV Shots:** Writing `"waves at the infrared camera"` spawns an actual dome CCTV camera inside the frame. Direct subjects to look `"up into the overhead vantage"` or `"directly into the lens"`.
6. **Static Corner Stamps Beat Ticking Clocks:** Video diffusion cannot increment timecodes arithmetically (`00:14:18` drifts randomly to `00:08:13` -> `00:03:17`). Always use static retro stamps: `REC ●`, `OCT 1998`, `CH 03`, `CAM-04 · IR`, `ISSUE 09`.
7. **Restate Lens Optics on Every Optical-Mask Shot:** On `circular iris peephole` or `forced-perspective`, restate `curved ultra-wide fisheye optics inside the circle` on **every** shot that re-enters the iris — omitting it on `[Shot 3]` causes H3 to drop the black circle over a flat normal lens.
8. **Keep Competing Dials on `Auto`:** On high-contrast graphic FX (jet-black cutouts, crimson triptychs, halftone/xerox, thermal, X-ray), leave `Camera`, `Light`, and `Colour` on `Auto` unless intentionally layered — competing lighting/grade dials dilute the graphic punch.
9. **No Simultaneous Two-Person Vehicle Boarding:** Never script two subjects opening opposite vehicle doors in the same 2s beat (causes H3 subject cloning inside/outside the car). Stage the driver already seated or cut cleanly between entries.

---

## 2. Verified Native H3 Production FX Catalog

### A. Multi-Panel & Graphic Layout Splits
| SandTie FX ID | Visual Effect | Best Cadence & Prompting Note |
|---|---|---|
| `fx_kinetic_3row_triptych` | 3-row horizontal stacked close-up triptych (top jet-black, center vibrant crimson-red, bottom jet-black) | Cut in/out on chorus drops; name the exact synchronized expression in all 3 rows. |
| `fx_kinetic_contact_sheet_2x2` | 2×2 four-quadrant live film contact-sheet grid + full-screen hero cell punch-ins | Name all 4 quadrant angles/poses explicitly on **every** grid return so cells don't recycle. |
| `fx_kinetic_mirror_slice_panels` | 2-, 3-, or 4-column vertical mirror-slice split frames with thin black dividers | Works cleanly alternating full-frame -> 3-column -> 4-column -> 2-column diptych. |
| `fx_kinetic_comic_diagonal_panels` | Bold diagonal multi-panel comic gutters, heavy black ink borders, radiating manga speedlines | Assign explicit spatial framing to each diagonal panel (e.g. upper-left wide, lower-right tight eyes). |
| `fx_kinetic_magazine_poster_inset` | Live video inset inside glossy magazine cover / poster margins with bold masthead & issue stamp | Use short clean static masthead words (`VOGUE ISSUE 09`, `ICON EDITION`, `ARCHIVE`). |
| `fx_kinetic_polaroid_frame_stack` | Thick white-bordered Polaroid instant-photo prints slapping onto a dark surface with live video inside | Keep the Polaroid stack framed through the finale unless you explicitly want a full-bleed punch-in; short marker labels (`SHOT 01`, `SHOT 02`) render razor-sharp. |

### B. Strobe, Cutout & Print-Texture Hits
| SandTie FX ID | Visual Effect | Best Cadence & Prompting Note |
|---|---|---|
| `fx_kinetic_pure_black_cutout_flash` | Beat-locked strobe cuts dropping background to pure jet-black void isolating rim-lit subject | Alternate bright white studio -> pure black void cutout on downbeats (0.5–1.5s hits). |
| `fx_kinetic_xerox_halftone_flash` | Crushed B&W photocopy xerox + coarse crimson-ink risograph/Ben-Day halftone dot strobe flashes | Best as 0.5–1.5s percussion hits cutting back to clean color. |
| `fx_kinetic_negative_solarize_flash` | Inverted photo-negative (black void, electric cyan-blue skin) + metallic solarize strobe flashes | Short 0.4–0.8s beat-locked hits on pose snaps. |
| `fx_kinetic_thermal_flir_flash` | False-color FLIR infrared heat-map bursts (white-hot yellow, fiery orange, magenta, deep indigo) | Dark studio baseline makes the 0.8–2.0s thermal bursts pop hardest. |
| `fx_kinetic_xray_fluoroscope_flash` | Ice-blue & luminous bone-white medical X-ray fluoroscope radiograph flashes against pitch-black | Best as 0.5–1.0s hits on sharp arm/hand poses over dark studio footage. |
| `fx_kinetic_diecut_sticker_pop` | Thick white-outlined glossy die-cut paper sticker cutouts over bold solid color backdrops | Great for solo full-frame pops AND left/right flanking sticker clones behind live center motion. |

### C. Motion Trails, Rotoscope & Optical FX
| SandTie FX ID | Visual Effect | Best Cadence & Prompting Note |
|---|---|---|
| `fx_kinetic_scanline_ghost_trail` | Crimson horizontal scanline-blurred double-exposure ghost trails peeling off rapid turns | Pair with 180° whip turns, arm slashes, and head snaps over a dark charcoal studio. |
| `fx_kinetic_rgb_prism_split` | Aggressive crimson/cyan/electric-blue RGB chromatic channel separation pulses & horizontal echoes | Trigger on bass drops (1.0–1.5s) then snap crystal-sharp between hits. |
| `fx_kinetic_rotoscope_neon_trace` | Blottermedia-style hand-drawn white/cyan neon silhouette outlines, pink speed-lines, yellow sparks | Name the exact drawn motifs (`white silhouette outline`, `pink radiating speed-lines`, `yellow spark scribbles`). |
| `fx_kinetic_forced_perspective_reach` | Ultra-wide 14mm forced-perspective fingertip lens poke & open-palm lens framing | Specify sharp face behind huge foreground hand/fingertip; works cleanly in 15s reels. |
| `fx_kinetic_circular_iris_peephole` | Razor-sharp circular black-matte peephole iris with curved ultra-wide fisheye optics inside | Restate `curved ultra-wide fisheye optics inside the circle` on every shot that re-enters the iris. |
| `fx_kinetic_kaleidoscope_prism` | Spinning 6-way hexagonal / triangular crystal-prism kaleidoscope mirror fractures | Hold 1.5–2.0s on beat drops then snap cleanly back to single-frame. |
| `fx_kinetic_blueprint_wireframe_scan` | Electric-cyan vertical laser scanline revealing 3D wireframe mesh & cobalt-blue blueprint schematic | Works best on dark matte-black studio shots with head-to-toe or horizontal face sweeps. |

### D. Hard-Cut Transitions & Analog Broadcast FX
| SandTie FX ID | Visual Effect | Best Cadence & Prompting Note |
|---|---|---|
| `fx_kinetic_35mm_sprocket_burn` | Full-bleed 1.2s rolling fiery orange-amber 35mm celluloid light-leak washes flooding hard cuts | Keep full-bleed (omit permanent black gate border) and specify a `1.2-second rolling wash` (avoid `"brief flash"` which lasts only 1 frame). |
| `fx_kinetic_ripped_paper_wipe` | Stop-motion jagged white-edged torn magazine/kraft paper collage wipes tearing across frame | Pair each wipe with a bold studio backdrop color change (beige -> crimson -> cobalt). |
| `fx_kinetic_datamosh_pixel_sort` | Heavy jagged horizontal datamosh smear echoes + liquefied codec block-melting transitions | H3 excels at horizontal jagged smear echoes & codec melts (skip vertical "pixel-sorting waterfalls"). |
| `fx_kinetic_whip_zoom_tunnel` | Explosive forward/reverse radial whip-zoom motion-blur tunnels plunging into new worlds | Pair every tunnel with a drastic backdrop color + camera-height switch. |
| `fx_kinetic_vhs_rec_tracking_tear` | 90s Hi8/VHS camcorder with crisp top-left `REC ●`, static date (`OCT 1998`), and snow-tear cuts | Never use a ticking clock; use static date/mode stamps + crisp horizontal snow-tear bursts on cuts. |
| `fx_kinetic_crt_channel_flip` | Curved 1980s glass CRT phosphor scanlines + green `CH 03`/`CH 07` badge + 0.4s white-noise static flips | Cleanly bridges 3 distinct channel angles in 15s (`CH 03` -> `CH 07` -> `CH 11`). |
| `fx_kinetic_cctv_nightvision_ir` | Monochrome phosphor-green high-angle infrared surveillance feed with `CAM-04 · IR`, corner brackets & center crosshair | Never write `"at the camera/CCTV"` (spawns a dome); write `"up into the overhead vantage"` and **restate corner brackets + crosshair on every cut** so the HUD persists. |
| `fx_kinetic_glass_shatter_cut` | Razor-sharp spiderweb glass cracks & exploding mirror shards unveiling fresh angles/lighting | **Audio caveat:** H3 auto-synthesizes harsh screeching glass SFX even with `overall_soundscape: N/A`; pair with loud bass-heavy music or replace audio in post. |
| `fx_kinetic_liquid_mercury_wipe` | Mirror-polished molten liquid-silver chrome mercury waves & concentric ripples morphing cuts | Ultra-clean, glossy morph transition across contrasting studio colors (white -> obsidian -> pearl). |

### E. Typography & Foreground Graphics
| SandTie FX ID | Visual Effect | Best Cadence & Prompting Note |
|---|---|---|
| `fx_kinetic_foreground_type_slam` | Giant bold condensed sans-serif words slamming crisply in the readable foreground on transients | Keep words short (1–2 words, ALL CAPS, e.g. `"WATCH THIS"`, `"ICONIC"`) and explicitly place them **in front of** the subject. |

---

## 3. Empirically Weak / Skip in H3 (1/30)
- **Step-Printed 8fps Long-Exposure Shutter Drag (Test 27 — SKIP):** H3's 24fps temporal diffusion prior smooths out framerate-drop prompts into normal smooth motion with moody lighting. For reliable motion trails, use **`fx_kinetic_scanline_ghost_trail`** (spatial double-exposure) instead.

---

## 4. MV & Longform Hop Directing Playbook (For Claude)

- **20s FX Budget Law (Empirically Stress-Tested):**
  - **Sweet spot (3–4 FX per 20s hop):** 2–3 dedicated in-shot FX + 1–2 transition FX across 4 shots (~5s each) — 100% hit rate with crisp breathing room.
  - **Clean ceiling (5–6 FX per 20s hop):** 1 FX per shot + 2 transition FX across 4 shots, zero same-frame overlap.
  - **Crowded limit (10 FX / 6 cuts in 20s):** H3 will execute them, but 3s slots compress transitions and soften impact — save extra FX for Hop 2+ in multi-hop MVs instead of cramming 10 into one 20s clip.
- **Solo K-Pop Choreography Blocking:** Avoid rapid multi-arm slashes in 2s (causes limb flailing). Anchor hands to waist/collarbone/jaw/thighs and script **1 controlled isolation per 2.5s** (figure-8 hip roll, chest-to-hip body wave, catwalk stride, neck-snap, over-shoulder hip-pop, wink).
- **3–4 Shot Sweet Spot:** 15s = 3 shots (~5s each); 20s = 4 shots (~5s each): `[Shot 1]` establishing + first FX → `[Shot 2]` angle/backdrop shift + peak layout FX → `[Shot 3]` kinetic escalation + transition wipe → `[Shot 4]` tight close-up signature finale.
- **Two ways to write an effect: timed or reactive (both proven in a chain, 2026-12-13, `_KFX_TEST`).** The song rides every hop, so the model can hear the beat and fire an effect on it.
  - **Timed:** one hit inside an `At mm:ss-mm:ss,` window on a measured downbeat ("on the downbeat the studio drops to a jet-black void for one second, then slams back"). One event, where you put it; it lands up to ~0.3 s off the beat. Use it for a single accent, and for a transition on a cut (the 35mm burn: a full amber wash into the cut held as timed; written as continuous burns through the shot it thinned to an edge tint).
  - **Reactive:** the catalog's beat words across the whole shot, no single time ("rhythmic high-contrast flash cuts synced to the beat snap the studio to a jet-black cutout void and back, on every hit"; type "synced to the musical transients, punching in again on every hit"). The cutout flash fired 9 times in 4 s, one per beat at 129.6 BPM; the type slam pulsed solid to grey and back. Use it for strobe, cutout and type effects that should live with the music. A whole-shot strobe swaps black/white about twice a second: keep it to 2-4 s bursts, not whole hops.
  - Pick per shot; neither is the default.
- **Audio Cleanliness Across Hops:** On music-driven MV hops, lock `overall_soundscape: N/A` so the music never ducks behind foley; reserve `overall_soundscape:` for narrative/dialogue/atmospheric longform hops (with footwear-matched anti-clop foley).
