"""SandTie Scribe — Clean-Room MiniMax H3 Prompt Engine (`Ref2VA`, `T2VA`, `I2VA`/`FL2VA`/`L2VA`, `Start-Frame Prep`, `CPU Tie`)."""
from __future__ import annotations

import json
import os
import re

from .. import planner as _pl
from .. import standard as _std
from . import beat_grid as _bg
from . import catalogs as _cat
from . import camera_schema as _cs
from . import dialogue as _dlg
from . import director_cards as _dir
from . import finisher as _fin
from . import refs as _refs
from . import shot_tree as _st
from . import vision_cv as _vcv


def build_system_prompt(
    *,
    llm_stage: str = "write",
    mode: str = "Ref2VA",
    is_sex: bool | None = None,
    sex_scene: bool = False,
    is_combat: bool = False,
    silent: bool = False,
    target_lang: str = "English",
    has_brief: bool = False,
    need_3d_geom: bool = True,
    use_structured_schema: bool = True,
) -> str:
    """Build a lean, stage/mode/genre-scoped system prompt without dead or contradicting rules."""
    nsfw = sex_scene if is_sex is None else bool(is_sex)
    out = [
        "You are the SandTie Kinetic Director & Single-Shot Scribe for MiniMax H3 (Hailuo H3).",
        "Your prompt feeds directly into H3's joint video-and-audio encoder at CFG 1: every word renders literally on screen and in audio.",
        "",
        "## 1. SINGLE-THOUGHT UNITY & CONTRACT",
    ]
    if has_brief:
        out.append("- **User Intent Priority (`<scene_brief>`):** `<scene_brief>` is the #1 creative authority—weave every user-requested action, prop, setting detail, camera ask, and spoken topic seamlessly into the active dials and blueprint.")
    out.append("- **One Unified Beat:** Write `00:00.000 -> Duration` as one connected setting, locked cast, unified lighting, and unbroken physical cause-and-effect (`action -> contact -> secondary reaction`).")
    out.append("- **Precedence Ladder:** When asks collide, resolve top-down: `<scene_brief>` (when present) -> PRIMARY STAGING & the other dial rules below -> camera motion -> lighting, style, colour & audio boilerplate. A lower rung never overrides a higher one.")
    if llm_stage == "plan":
        if use_structured_schema:
            out.append(_camtxt("- **Storyboard Output (`Stage: plan`):** Populate `shots[]` (`opening_camera` + chronological `beats[]`) matching `[Shot N]` cut boundaries and `Carried State Into Shot` invariants."))
        else:
            out.append("- **Storyboard Output (`Stage: plan`):** Output ONLY `[Shot 1] ...`, `[Shot N] At MM:SS.mmm, ...`, and `At MM:SS.mmm-MM:SS.mmm, ...` storyboard beats inside `{\"plan\": \"...\"}`.")
    elif mode == "Ref2VA":
        if use_structured_schema:
            out.append(_camtxt("- **Ref2VA JSON Structure (~2,200–3,200 chars total, crisp & scannable):** Fill `subject_definitions` (static identities, no cross-subject positions, no emojis/`Anchor:`), concise `summary` (1–2 sentences), `retention_analysis`, `shots[]` (`opening_camera` without `[Shot N]` + chronological `beats[]` without `At MM:SS` prefixes), `overall_soundscape`, and `non_diegetic_music`."))
        else:
            out.append("- **Ref2VA Fields (exact order, ~2,200–3,200 chars total, crisp & scannable):** `subject_definitions:`, `summary:`, `retention_analysis:`, `detailed_description:`, `overall_soundscape:`, `non_diegetic_music:`.")
        out.append("- **Reference Binding & Brevity (Anti-Frame-0-Bleed):** Use ONLY the exact `<Picture N>`, `<Subject N>`, and `<Audio N>` labels listed below; keep `<Subject N>` whitespace-separated (`<Subject 1> Name` or `the shoulder of <Subject 1>`, zero `<Subject N>'s`). Keep `subject_definitions:` concise (`<Subject N> is Name, the <ethnicity/role> in <Picture N>...`) with ZERO reference-sheet/portrait container words (`character reference sheet`, `turnaround sheet`, `portrait`) and ZERO copied wardrobe when overridden. Do NOT repeat portrait-face bios (`cheeks`, `blush`, `bangs`, `glasses`, `lips`, `jawline`, `facial pores`) across `retention_analysis:` or `[Shot 1]`, especially when a subject faces away or is out-of-frame POV—repeated front-face tokens cause H3 to flash `<Picture 1>` on frame 0 before cutting into the scene. Open `detailed_description:` with the setting/lighting before `[Shot 1]` and keep `<Subject 1> Name` in `[Shot 1]` to 3–5 concrete cues.")
    else:
        if use_structured_schema:
            out.append(_camtxt("- **T2VA JSON Structure (<7,000 chars total):** Fill `shots[]` (`opening_camera` without `[Shot N]` + chronological `beats[]`), `overall_soundscape`, and `non_diegetic_music`."))
        else:
            out.append("- **T2VA Fields (exact order, <7,000 chars total):** `integrated_multimodal_description:`, `overall_soundscape:`, `non_diegetic_music:`.")
    if not use_structured_schema:
        out.append("- **Single-Timeline Clock (`[Shot N]`):** `[Shot 1]` opens at `00:00.000` with opening state and camera move (timestamps on beats beneath). Later cuts open as `[Shot N] At MM:SS.mmm,` along one continuous clock. Honor blueprint cut boundaries and `Carried State Into Shot` invariants.")
    else:
        out.append("- **Shot Continuity:** Honor blueprint cut boundaries, `Carried State Into Shot` invariants, and exact `shots[]` count without adding `[Shot N]` or `At MM:SS.mmm` prefixes inside JSON fields.")

    out.append("")
    out.append("## 2. KINETIC STAGING, CAMERA & CONTINUITY")
    out.append("- **Hands & Cheeks:** Each hand gets one job per beat, stated once (a palm, grip, arm or shoulder move); no finger-by-finger choreography (finger-guns, finger-frames, pinky-to-thumb waves, tutting) unless the shot is a close-up about the hands -- it renders as tangled fingers. Cheeks keep their own colour: no blush or flush unless the brief asks.")
    out.append("- **Action -> Contact -> Secondary Reaction (Describe to a Blind Listener):** Describe placement, posture, and motion as if to someone who has never seen before—explicit screen-left/right and depth placement, exact limb/origin, axis and direction of motion, and exact contact/landing target, with cloth/hair/spark recoil and practical light. Lock initial screen-left/right placement across all beats of a shot unless an explicit turn/swap is narrated; keep every limb/object anchored to its actual 3D position from the prior pose (e.g., after rear-entry pullout, the shaft stays directly behind the glutes at hip level aimed forward, never floating `above her hips`), bridge every hand relocation (lift from prior surface -> reach -> grip target), describe each performer individually (never group subjects with `both`, `each`, or `from their`), avoid homonyms/idioms that render literally (e.g. `fist` + `pump` -> raised fist-pump), and sustain single-act poses by deepening tempo/grip/expression rather than inventing unrelated filler poses.")
    if need_3d_geom or nsfw:
        out.append("- **3D Geometry (Prompt Description Is King):** Never rely on pose/move shorthand (`cowgirl`, `against the wall`, `mounted`, `kote-gaeshi`, `waacking`, etc.)—spell out camera distance showing support surfaces, vertical vs horizontal orientation, head/chest/hip facing vectors (zero contradictory lens stares on face-to-face poses), exact knee/foot/hand anchors, and physical turns before side-switches. On `cont_*` single takes, bridge shifts step-by-step; keep two subjects' assigned poses and timing distinct.")
    else:
        out.append("- **Spatial Clarity:** Anchor screen-left/right placement, body orientation, and distinct per-subject poses/timing clearly in `[Shot 1]` and across every cut.")
    if nsfw:
        out.append("- **Adult / NSFW Literal Prose:** Name anatomy and acts literally as seen (`cock`, `erect penis`, `scrotum`, `testicles`, `pussy`, `labia`, `clit`, `asshole`, `bare breasts`, `nipples`, `cum`), referring to the male partner as `the man` / `his erect cock` (or `the other woman` in lesbian scenes). Never write `balls` or `each ball` (Qwen3-VL renders literal spheres—always write `scrotum` or `testicles`). Keep displaced/removed garments locked in that state across later beats. When a naked male partner's cock appears in the scene without an explicit Beat-1 unzip/undress beat, define him as naked and already fully erect in `subject_definitions:` and `[Shot 1]`'s `00:00.000` opening so anatomy never pops in mid-shot. For manual strokes, wrap `hand`, `palm`, and `fingers` around the shaft (never `fist` + `pump`); on every climax, state the exact per-performer origin and trajectory (`from the swollen tip of his erect cock` arcing/spurting onto the exact landing surface), explicitly stop all hip thrusting and pelvic rocking on withdrawal/resolution so the partner's hips stay planted still and motionless, and hold the closing afterglow on stillness and slow recovery breaths (never rhythmic phrasing like `height of the rhythm`). Avoid food or tool idioms (`creampie`, `glaze`, `jackhammer`, `piston`).")
    else:
        out.append("- **SFW Wardrobe & Set Lock:** Keep subjects clothed in their established outfit and keep set props and lighting unified across all beats.")
    out.append(
        "- **Camera Primitives:** State motion with amplitude and speed (`dolly push in`, `pull out with large amplitude`, `tripod pan`, `arc shot`, `rapid tracking whip`, `snap zoom`, `static locked`, `POV`), opening wide before pushing in and tight before pulling wide"
        + (" (keep action/fight cameras fast and urgent)." if is_combat else ".")
    )

    out.append("")
    out.append("## 3. AFFIRMATIVE WORDING & FOREGROUND AUDIO")
    out.append("- **100% Affirmative Outside `<d>`:** Describe strictly what IS visible, moving, and sounding (zero negative phrasing).")
    if silent:
        out.append("- **Wordless Beats:** Omit `<d>` dialogue completely; express action foley, ambient air, or breaths only in `overall_soundscape:`.")
    else:
        nat_rule = (
            f" Write ALL spoken words inside `<d>...</d>` strictly in authentic native {target_lang} script, keeping surrounding prose in English."
            if target_lang != "English"
            else ""
        )
        out.append(
            "- **One Audio Foreground Per Beat:** Either crisp spoken `(DIALOGUE) <Subject 1> Name (S1) speaks with [tone]: <d>[English] Spoken line.</d>` (keep `(Sx)` outside `<d>`, max 2 voiced speakers, ASCII apostrophes, distinct per beat, ~2–2.5 words/sec, commas/periods only, ending on a closed-mouth state + crisp narrowband sound) OR kinetic foley/music peaks while lips stay closed."
            + nat_rule
        )
    if llm_stage != "plan":
        out.append(
            "- **Audio Fields, Anti-Clop Foley & Anti-Synth Default:** Keep `overall_soundscape:` strictly diegetic foley/air (`N/A` on pure-music clips) and `non_diegetic_music:` strictly music prose (`N/A` if diegetic-only), comma-separated without semicolons. "
            "Never write bare `footsteps` or `footfalls` in `overall_soundscape:` (H3 defaults bare footsteps to hard-heel clop-clops even barefoot); name the exact sole+surface texture (`soft muffled bare-skin padding` for barefoot/socks, `soft muffled rubber-sole scuffs` for sneakers, `dull heavy rubber-tread thuds` for boots, `crisp hard-heel clicks` ONLY for heels/leather dress shoes) and omit step foley on carpet, beds, or upper-body shots. "
            "Unless a synth/cyberpunk music preset is explicitly selected, avoid `synth`, `synthwave`, `synth-pop`, or `arpeggio` in `non_diegetic_music:` (H3 renders thin/garbled synths); favor punchy 808 sub-bass, slapped funk bass, live drums, electric guitar, piano, bowed strings, or brass."
        )
        out.append(
            "- **Hardware-Noun Leak Law:** Never name physical camera rigs or hardware (`CCTV camera`, `body-mounted chest rig`, `Snorricam harness`, `gimbal rig`) as objects inside `detailed_description:` — H3 renders named hardware visibly in frame or strapped onto the subject; describe only optical perspective, framing lock, and lens motion."
        )
    out.append("- **Output:** Reply with ONLY valid JSON matching the exact schema/format requested at the end of the user turn.")
    return "\n".join(out)

PRECISION_ANAL_ADDENDUM = """## 4B. PRECISION ANAL HOLE-MAP & GEOMETRY LAW (ANAL SCENES ONLY)
1. Open already inside from `[Shot 1]` and Beat 1 (`00:00.000`).
2. State the clear two-opening anatomical map matched to body orientation (rear/doggy/prone: upper anal opening nearer lower back vs. separate lower vaginal opening empty; supine/on-her-back: lower mattress-side anal opening vs. separate upper belly-side vaginal opening empty) or strap-on harness map (`his anus` vs `cock and scrotum visible`), repeating short buried strokes where the head stays inside and the anal ring stays taut around the shaft.
3. Keep the camera steady from first frame to last frame and assign concrete left/right hand grips across every beat."""


_GEOM_MOVE_RX = re.compile(
    r"\b(?:cowgirl|mating press|doggy|spitroast|missionary|prone[- ]bone|facesit|straddl\w*|mounted|"
    r"against (?:the )?wall|wall[- ]pin|lifted|carry|kote-gaeshi|harai-goshi|pak-sao|chi-sao|"
    r"hurricanrana|waacking|gancho|ocho|contrapposto|tutting|"
    r"handstand|headstand|upside[- ]?down|backflip|frontflip|somersault|cartwheel|suplex|"
    r"armbar|triangle\s+choke|seoi[- ]?nage|piledriver|sixty[- ]?nine|\b69\b|scissors?|"
    r"wall[- ]?run|vault|pole\s+spin|floor\s+spiral|arabesque|vogue\s+dip|spine[- ]?arch)\b",
    re.I,
)


def _needs_3d_geom_expansion(brief: str, opt_groups: list[list[dict]], sex_scene: bool) -> bool:
    """Single source of truth for the 3D-geometry gate: a catalog `needs_3d_geom`
    flag, a sex scene, or shorthand move names anywhere in brief/dial rules. Shared
    by the fact emitter (build_flavor_facts) and the system-prompt gate so the two
    can never drift apart."""
    all_opts = [o for grp in (opt_groups or []) for o in (grp or [])]
    if sex_scene or any(o.get("needs_3d_geom") for o in all_opts):
        return True
    blob = " ".join([
        brief or "",
        " ".join(f"{o.get('id','')} {o.get('rule','')}" for o in all_opts),
    ])
    return bool(_GEOM_MOVE_RX.search(blob))


_clean_ui_label = _st.clean_ui_label
_sanitize_beat_clause = _st.sanitize_beat_clause
_clean_shot_cam_and_action = _st.clean_shot_cam_and_action
_strip_rule_intro_scaffold = _st.strip_rule_intro_scaffold
_extract_shot_segments_from_rule = _st.extract_shot_segments_from_rule
_infer_subject_pronouns = _st.infer_subject_pronouns


def _extract_beat_clauses_from_rule(rule_text: str, lab: dict | None = None, *, brief: str = "", explicit_id: str = "", flavors: dict | None = None) -> dict[int, str]:
    _, clauses = _extract_shot_segments_from_rule(rule_text, lab=lab, brief=brief, explicit_id=explicit_id, flavors=flavors)
    return clauses


def _is_nonfight_action_only(combat_opts: list[dict], brief: str = "") -> bool:
    """True when active `combat` dial selections are non-fighting stunts, sports, chases, or prop flair."""
    if not combat_opts:
        return False
    fight_rx = re.compile(
        r"\b(?:fight\w*|combat|punch\w*|kick\w*|brawl\w*|slash\w*|sword|katana|blade|gun|pistol|rifle|"
        r"shotgun|sniper|revolver|knife|dagger|goon\w*|guard\w*|thug\w*|assassin|opponent|rival|"
        r"attacker|duel|parry|choke|suplex|tackle|disarm|blitz|blast|force\s*push|sith|jedi)\b",
        re.I,
    )
    if fight_rx.search(brief or ""):
        return False
    return not any(
        fight_rx.search(f"{o.get('id', '')} {o.get('label', '')} {o.get('rule', '')}")
        for o in combat_opts
    )


def _genre_micro_example(*, sex_scene: bool, combat_scene: bool, has_dance: bool, mode: str, duo: bool = False, has_combat_preset: bool = False, nonfight_action: bool = False) -> str:
    """Return one concise 4-line structural rhythm hint matching the active genre without adding token bloat."""
    s_tok = "<Subject 1> Name" if mode == "Ref2VA" else "The lead"
    s2_tok = "<Subject 2> Partner" if mode == "Ref2VA" else "her partner"
    if sex_scene:
        return (
            f"[Shot 1] Vertical framing inside the active setting as {s_tok} establishes eye-level closeness and concrete hand grips.\n"
            f"At 00:00.000-00:03.200, {s_tok} opens the physical contact with steady hip motion and skin friction while clothing stays cleanly displaced.\n"
            f"At 00:03.200-00:07.500, rhythm builds into full-depth strokes with concrete hand pressure and audible skin foley.\n"
            f"At 00:07.500-00:10.000, climax peaks cleanly through the final hold into a steady exhale."
        )
    if nonfight_action:
        return (
            f"[Shot 1] Kinetic tracking framing inside the active set matching the selected stunt choreography as {s_tok} opens in full motion.\n"
            f"At 00:00.000-00:02.800, {s_tok} initiates the opening speed, grip, or setup cleanly with reactive hair, clothes, and prop movement.\n"
            f"At 00:02.800-00:06.800, momentum surges through the centerpiece stunt or maneuver while camera tracks briskly alongside.\n"
            f"At 00:06.800-00:10.000, {s_tok} executes the crisp closing transition with live kinetic energy through the final frame."
        )
    if combat_scene:
        if has_combat_preset:
            return (
                f"[Shot 1] Kinetic framing inside the active setting matching the selected combat preset as {s_tok} anchors the opening stance cleanly.\n"
                f"At 00:00.000-00:02.500, {s_tok} opens the initial burst of the active choreography cleanly with crisp physical staging and practical light.\n"
                f"At 00:02.500-00:06.500, {s_tok} drives the escalating clash, blitz, or exchange with reactive camera tracking and sharp physical impacts.\n"
                f"At 00:06.500-00:10.000, {s_tok} delivers the decisive climax and finish matching the preset's exact energy and velocity."
            )
        return (
            f"[Shot 1] Fast wide lateral tracking shot inside the arena as {s_tok} already charges into combat from screen-left.\n"
            f"At 00:00.000-00:02.500, {s_tok} throws a fast jab-cross, ducks under a hook punch, grabs the attacker's wrist, and sweeps his legs onto the floor while camera drops low.\n"
            f"At 00:02.500-00:06.500, {s_tok} leaps over a low sweep, clashes forearms in mid-air, and camera zooms fast in during {s_tok}'s ultimate heavy kick blasting the attacker backward through sparks.\n"
            f"At 00:06.500-00:10.000, the attacker crashes into debris as sparks fly while camera whips wide around {s_tok} landing ready."
        )
    if has_dance:
        if duo:
            return (
                f"[Shot 1] Full-body head-to-footwear framing inside the venue with {s_tok} screen-left and {s2_tok} staggered screen-right with clear floor space.\n"
                f"At 00:00.000-00:03.000, {s_tok} steps wide left snapping crisp chest-and-arm hits while {s2_tok} drops into a deep bent-knee stance behind-right.\n"
                f"At 00:03.000-00:07.000, {s2_tok} travels forward with rapid heel-toe footwork into a crisp 360-degree pivot turn while {s_tok} slides sideways into a low lunge.\n"
                f"At 00:07.000-00:10.000, both plant feet wide facing forward, snap opposite diagonal arm frames, and lock a sharp dead-stop finale hold."
            )
        return (
            f"[Shot 1] Full-body head-to-footwear framing inside the venue with clear floor space around {s_tok} in a wide athletic opening stance.\n"
            f"At 00:00.000-00:03.000, {s_tok} drives weight onto the left heel, snaps two crisp shoulder-and-ribcage pops, and steps wide right into a sharp dime-stop.\n"
            f"At 00:03.000-00:07.000, {s_tok} drops low through bent knees, travels laterally across the floor with brisk cross-steps, and whips a tight 360-degree pivot turn.\n"
            f"At 00:07.000-00:10.000, {s_tok} plants both feet into a wide diagonal lunge, snaps one arm crisply upward, and locks a poised chin-up stage freeze."
        )
    return (
        f"[Shot 1] Grounded cinema framing inside the set as {s_tok} anchors screen position in motivated practical light.\n"
        f"At 00:00.000-00:03.500, {s_tok} initiates concrete gesture and posture shift while speaking cleanly: (DIALOGUE) {s_tok} (S1) speaks warmly: <d>[natural tone] Spoken line.</d>\n"
        f"At 00:03.500-00:07.500, camera pushes slowly inward as expression deepens and secondary fabric or light reacts.\n"
        f"At 00:07.500-00:10.000, {s_tok} settles into a lingering, grounded closing beat."
    )


_adapt_rule_subjects = _st.adapt_rule_subjects


def parse_prev_hop_continuity(prev_hop_context: str) -> dict:
    """Parse `Hop N (sN, join=..., camera=..., framing=..., pace=..., tail=...): beat`."""
    raw = str(prev_hop_context or "").strip()
    if not raw:
        return {}
    m_hdr = re.match(r"^(Hop\s+\d+\s*\([^)]*\))\s*:\s*(.*)$", raw, flags=re.S | re.I)
    meta_str = m_hdr.group(1) if m_hdr else ""
    beat_txt = (m_hdr.group(2) if m_hdr else raw).strip()
    out = {"raw": raw, "beat": beat_txt, "join": "", "camera": "", "framing": "", "pace": "", "tail": ""}
    for key in ("join", "camera", "framing", "pace", "tail"):
        km = re.search(rf"\b{key}=([^\s,)]+)", meta_str, re.I)
        if km:
            out[key] = km.group(1).strip().lower()
    return out


def _alloc_opts_to_timeline(opts: list[dict], spans: list[tuple[float, float]], tree: _st.ShotTree | None = None):
    """Allocate multi-select options onto `ShotNode` boundaries when `len(opts) == len(tree.shots)`, else beat spans."""
    if tree is not None and len(getattr(tree, "shots", None) or []) >= 2 and len(opts) == len(tree.shots):
        out = []
        b_cursor = 1
        for opt, sh in zip(opts, tree.shots):
            bl = [(b_cursor + idx, f"At {_bg.stamp(mb.t0)}-{_bg.stamp(mb.t1)}") for idx, mb in enumerate(sh.beats)]
            b_cursor += max(1, len(sh.beats))
            out.append((opt, bl))
        return out
    return _bg.allocate_stages_to_spans(opts, spans)


def build_flavor_facts(
    brief: str,
    flavors: dict | None,
    spans: list[tuple[float, float]],
    *,
    cam_override: str = "",
    plan: str = "",
    lab: dict | None = None,
    prev_hop_context: str = "",
    tree: _st.ShotTree | None = None,
    using_blueprint: bool | None = None,
) -> tuple[list[str], str]:
    flavors = flavors or {}
    lab = lab or {}
    facts: list[str] = []
    picked_refs: set[str] = set()
    use_bp = (tree is not None) if using_blueprint is None else bool(using_blueprint and tree is not None)
    plan_hint = str(flavors.get("plan_hint") or "")
    no_dialogue = _dlg.should_suppress_dialogue(brief, flavors=flavors, plan=plan)
    prelim_exp_id = str(flavors.get("explicit") or "").strip()
    prelim_cam_id = str(flavors.get("camera") or "").strip()
    prelim_pose_id = str(flavors.get("pose") or "").strip()
    rear_prelim = _dir.is_rear_facing(brief, prelim_exp_id, plan=plan, plan_hint=plan_hint, camera_id=prelim_cam_id, pose_id=prelim_pose_id)
    mirror_prelim = _dir.is_mirror_scene_active(
        prelim_exp_id,
        prelim_cam_id,
        place_id=str(flavors.get("place") or ""),
        lens_id=str(flavors.get("lens") or ""),
        brief=brief,
    )

    # 1. Character racial/ethnic, style & distinctive facial anchor locks
    style_xfer = _dir.resolve_style_transfer(brief=brief, flavors=flavors, lab=lab)
    if style_xfer:
        facts.append(
            f"STYLE TRANSFER OVERRIDE ({style_xfer['label']}): Override the reference sheet's source medium completely. "
            f"Mark every subject as `partially_preserved` in `retention_analysis:` (preserving facial likeness, hair, and outfit design from `<Picture N>`, re-rendered in {style_xfer['label']}), "
            f"omit source-medium words from `subject_definitions:`, `summary:`, and `detailed_description:`, and describe skin, eyes, hair, and clothing using {style_xfer['cues']}."
        )
    _ward_opts_id = _cat.resolve_dial_opts("wardrobe", flavors.get("wardrobe"))
    _ward_snip = _fin.sanitize_additive_rule(_ward_opts_id[0].get("rule") or "") if _ward_opts_id else ""
    pov_prelim = _dir.resolve_pov_mode(brief, flavors=flavors, plan=plan) in ("male", "female", "on")
    for s_n in sorted((lab.get("subjects") or {}).keys()):
        s_meta = (lab.get("subjects") or {}).get(s_n) or {}
        cname = s_meta.get("char_name") or s_meta.get("name") or ""
        cname_str = f" {cname}" if cname else ""
        for sp in [p for p in (lab.get("pictures") or []) if p.get("subject") == s_n]:
            s_desc = _refs.clean_subject_scan_desc(str(sp.get("desc") or "").strip())
            s_desc_id = s_desc.replace(_ward_snip, "").strip() if (_ward_snip and _ward_snip in s_desc) else s_desc
            if style_xfer:
                s_desc_id = _dir.strip_source_medium_words(s_desc_id, style_xfer)
            eth = _refs.extract_ethnicity_phrase(s_desc_id, brief=brief)
            full_anchor = _refs.extract_identity_anchor_summary(s_desc_id, brief=brief, cap=180)
            if style_xfer:
                full_anchor = _dir.strip_source_medium_words(full_anchor, style_xfer)
            if eth:
                if (s_n == 1 and rear_prelim and not mirror_prelim) or (s_n == 2 and pov_prelim):
                    eth_r = _refs.strip_front_facial_features_for_rear(eth)
                    rear_anchor = _refs.strip_front_facial_features_for_rear(full_anchor) if full_anchor else eth_r
                    extra_rear = f" (rear hair/build: `{rear_anchor}`)" if (rear_anchor and rear_anchor.lower() != eth_r.lower()) else ""
                    poss_p, _, _ = _infer_subject_pronouns(s_n, lab=lab, brief=brief, flavors=flavors)
                    view_lbl = "POV out-of-frame head" if (s_n == 2 and pov_prelim) else "rear view"
                    facts.append(
                        f"CHARACTER IDENTITY LOCK (<Subject {s_n}>{cname_str} in {sp['label']}): "
                        f"Name concisely as `{eth_r}` in `subject_definitions:`, `summary:`, `retention_analysis:`{extra_rear}; in `[Shot 1]` ({view_lbl}) write `{eth_r}` only, omitting front-face details (cheeks, blush, bangs, glasses, lips, jawline) so H3 does not flash `<Picture {sp['n']}>` on frame 0."
                    )
                elif style_xfer:
                    extra_anchor = f" — keep face/marks/build/hair likeness (`{full_anchor}`) re-rendered in {style_xfer['label']}" if (full_anchor and full_anchor.lower() != eth.lower()) else f" re-rendered in {style_xfer['label']}"
                    facts.append(
                        f"CHARACTER IDENTITY LOCK (<Subject {s_n}>{cname_str} in {sp['label']}): "
                        f"Identify as `{eth}` in `subject_definitions:`, `summary:`, and `retention_analysis:`{extra_anchor}; in `[Shot 1]` keep `<Subject {s_n}>{cname_str}` concise (only brief hair/distinctive visual cue, avoiding full bio repetition)."
                    )
                else:
                    extra_anchor = f" — keep style/face/marks/build/hair (`{full_anchor}`)" if (full_anchor and full_anchor.lower() != eth.lower()) else ""
                    facts.append(
                        f"CHARACTER IDENTITY LOCK (<Subject {s_n}>{cname_str} in {sp['label']}): "
                        f"Identify as `{eth}` in `subject_definitions:`, `summary:`, and `retention_analysis:`{extra_anchor}; in `[Shot 1]` keep `<Subject {s_n}>{cname_str}` concise (only brief hair/distinctive visual cue, avoiding full bio repetition)."
                    )
                break
            elif s_desc_id:
                if style_xfer:
                    facts.append(
                        f"CHARACTER SHEET LOCK (<Subject {s_n}>{cname_str} in {sp['label']}): "
                        f"Keep likeness and outfit anchor from {sp['label']} ({(full_anchor or s_desc_id)[:180]}) re-rendered in {style_xfer['label']} (`partially_preserved`)."
                    )
                else:
                    facts.append(
                        f"CHARACTER SHEET LOCK (<Subject {s_n}>{cname_str} in {sp['label']}): "
                        f"Preserve style and anchor from {sp['label']} ({(full_anchor or s_desc_id)[:180]}) in `subject_definitions:` and `retention_analysis:`."
                    )
                break

    place_opts = _cat.resolve_dial_opts("place", flavors.get("place"))
    place_opt = place_opts[0] if place_opts else None
    place_id = place_opt["id"] if place_opt else ""

    has_bg_plate = False
    has_separate_cast = any(p.get("subject") is not None and not p.get("is_storyboard") for p in (lab.get("pictures") or []))
    sb_one_take = str(flavors.get("shot_mode") or "").strip().lower() in ("one_take", "single_take", "1-take")
    for sp in lab.get("pictures") or []:
        if sp.get("is_storyboard"):
            cast_rule = (
                f"Use the dedicated `<Subject 1>` reference for facial/character identity while {sp['label']} supplies the chronological shot progression, poses, angles, and lighting."
                if has_separate_cast
                else f"Solo Storyboard Mode: {sp['label']} supplies BOTH `<Subject 1>`'s identity/wardrobe AND the shared setting, lighting, and chronological panel progression in a single pass."
            )
            pace_rule = (
                "Continuous Gimbal One-Take (FULL-SPEED KINETIC CHOREOGRAPHY — ZERO MODEL GUESSING): "
                "1) READ THE SHEET'S DIRECTION FIRST: Inspect every panel left-to-right, top-to-bottom to grasp where the story/choreography is heading (spatial travel, escalating energy/intimacy, exact landmarks, lighting, wardrobe, and expression arc). "
                "2) CHOREOGRAPH EVERY IN-BETWEEN TRANSITION EXPLICITLY: Write ONE unbroken `[Shot 1]` starting mid-motion at 00:00.000, subdividing EVERY panel window into concrete ~1.5-2.0s sub-beats (launch/buildup driving INTO the panel's keyframe + crisp physical follow-through, weight transfer, and camera pivot propelling directly INTO the next panel's angle and pose). Never jump between poses or leave the video model to guess how limbs or camera move in between. "
                "3) CONTINUOUS PHYSICAL CAMERA TRAVEL (ZERO TELEPORTS OR HARD CUTS): The camera is ONE single physical Steadicam lens moving uninterrupted through 3D space. "
                "NEVER write 'camera snaps to', 'cuts to', 'jumps to', or teleport from close-up to wide or rear to front. "
                "Every distance or angle shift MUST describe the continuous physical lens path bridging the two framings (e.g. 'gimbal glides smoothly forward from waist-up into tight close-up', 'camera pulls swiftly backward and cranes smoothly down to knee height while tilting into a Dutch angle', 'gimbal orbits 180 degrees around his shoulder as he pivots back toward the lens'). "
                "4) SCRIBE-GRADE PHYSICAL DETAIL: Specify exact left/right foot plants, knee bends, hip/shoulder rotations, arm trajectories, cloth/hair inertia, gaze shifts, and light reflections at full real-world speed — ZERO static holds, ZERO 'frozen mid-motion', ZERO 'holds the pose', ZERO vague filler ('explosive energy', 'bridging hero poses')."
                if sb_one_take
                else "Multi-Shot Storyboard Montage (FULL-SPEED KINETIC CHOREOGRAPHY — ZERO MODEL GUESSING): "
                "1) READ THE SHEET'S DIRECTION FIRST: Inspect every panel left-to-right, top-to-bottom to extract the escalating narrative/choreography arc, shared lighting, set landmarks, and wardrobe. "
                "2) EXPLICIT SHOT-BY-SHOT CHOREOGRAPHY: Cut cleanly across timed `[Shot 1]..[Shot N]` matching each panel's framing and lens distance, opening EVERY shot mid-motion at frame 0 with concrete left/right limb trajectories, weight transfers, recoil, cloth/hair inertia, gaze/expression shifts, and active camera motion — never leave the model to guess what happens inside a shot, and ZERO static holds or 'frozen' poses."
            )
            facts.append(
                f"STORYBOARD SHEET MODE ({sp['label']} = @{sp.get('tag') or 'storyboard'}): {cast_rule} {pace_rule} "
                f"In `subject_definitions:`, define `<Subject 1>` strictly as the live-action person (appearance and outfit only, never grid/panel metadata) and define {sp['label']} concisely as the sequential visual storyboard rendered strictly as full-bleed edge-to-edge single-camera live-action cinema. "
                f"Always populate `overall_soundscape:` with grounded physical foley (footwear-matched step texture like soft rubber-sole scuffs, muted bare-skin padding, or wet-pavement splashes, cloth snap/rustle, breathing, ambient environment) synced to the motion."
            )
        elif sp.get("subject") is None and not _refs.is_studio_backdrop_text(sp.get("desc") or ""):
            has_bg_plate = True
            if not place_opt:
                facts.append(
                    f"SCENE PLATE LOCK ({sp['label']} = @{sp.get('tag') or 'setting'}): "
                    f"Stage inside {sp['label']} and define it in `subject_definitions:`, `retention_analysis:`, and `[Shot 1]`."
                )

    pov_val = _dir.resolve_pov_mode(brief, flavors=flavors, plan=plan)
    is_pov = pov_val in ("male", "female", "on")

    _raw_cam_opts = _cat.resolve_dial_opts("camera", flavors.get("camera"))
    cam_opts = [o for o in _raw_cam_opts if str(o.get("id") or "").startswith("pov_")] if is_pov else _raw_cam_opts
    cam_opt = cam_opts[0] if cam_opts else None
    cam_id = ",".join(o["id"] for o in cam_opts) if cam_opts else ""
    for o in cam_opts:
        picked_refs.add(f"camera:{o['id']}")

    light_opts = _cat.resolve_dial_opts("light", flavors.get("light"))
    light_opt = light_opts[0] if light_opts else None
    for o in light_opts:
        picked_refs.add(f"cinema:{o['id']}")

    lens_opts = _cat.resolve_dial_opts("lens", flavors.get("lens"))
    lens_opt = lens_opts[0] if lens_opts else None
    for o in lens_opts:
        picked_refs.add(f"cinema:{o['id']}")

    fx_opts = _cat.resolve_dial_opts("fx", flavors.get("fx"))
    fx_opt = fx_opts[0] if fx_opts else None
    for o in fx_opts:
        picked_refs.add(f"fx:{o['id']}")

    style_opts = _cat.resolve_dial_opts("style", flavors.get("style"))
    col_opts = _cat.resolve_dial_opts("colour", flavors.get("colour"))
    ward_opts = _cat.resolve_dial_opts("wardrobe", flavors.get("wardrobe"))
    ward_opt = ward_opts[0] if ward_opts else None
    ward_id = ",".join(o["id"] for o in ward_opts) if ward_opts else ""
    era_opts = _cat.resolve_dial_opts("era", flavors.get("era"))
    tv_opts = _cat.resolve_dial_opts("tv_show", flavors.get("tv_show"))
    char_opts = _cat.resolve_dial_opts("character", flavors.get("character"))
    pose_opts = _cat.resolve_dial_opts("pose", flavors.get("pose"))
    pose_id = ",".join(o["id"] for o in pose_opts) if pose_opts else ""
    combat_opts = _cat.resolve_dial_opts("combat", flavors.get("combat"))
    exp_opts = _cat.resolve_dial_opts("explicit", flavors.get("explicit"))
    exp_opt = exp_opts[0] if exp_opts else None
    exp_id = ",".join(o["id"] for o in exp_opts) if exp_opts else ""
    fetish_opts = _cat.resolve_dial_opts("fetish", flavors.get("fetish"))
    talk_opts = _cat.resolve_dial_opts("talkstyle", flavors.get("talkstyle"))
    talk_opt = talk_opts[0] if talk_opts else None
    acc_opts = _cat.resolve_dial_opts("accent", flavors.get("accent"))
    acc_opt = acc_opts[0] if acc_opts else None
    amb_opts = [o for o in _cat.resolve_dial_opts("ambience", flavors.get("ambience")) if o.get("id") not in ("none", "amb_none_na")]
    music_opts = _cat.resolve_dial_opts("music", flavors.get("music"))

    # Domain conflict & strict wardrobe/set lock (prevents shower+tennis+pool+foam bugs!)
    dom_conflicts = _cat.check_domain_conflicts(flavors)
    if dom_conflicts or ward_opts or place_opt:
        if place_opt and dom_conflicts:
            facts.append(
                f"STRICT ENVIRONMENT PRIORITY LOCK: Anchor walls, flooring, and props strictly to {place_opt['label']} (`domain={place_opt.get('domain', 'general')}`), discarding incompatible props from conflicting domains."
            )
        if ward_opts:
            wmode_lock = _bg.get_dial_mode(flavors, "wardrobe", "sequence")
            if len(ward_opts) >= 2 and wmode_lock == "split":
                subj_keys = sorted((lab.get("subjects") or {}).keys())
                pairs = []
                for idx, o in enumerate(ward_opts):
                    sn = subj_keys[idx] if idx < len(subj_keys) else (idx + 1)
                    s_meta = (lab.get("subjects") or {}).get(sn) or {}
                    cname = s_meta.get("char_name") or s_meta.get("name") or ""
                    s_lbl = f"<Subject {sn}> {cname}".strip()
                    w_rule = _fin.sanitize_additive_rule(o.get("rule") or _clean_ui_label(o["label"]))
                    pairs.append(f"{s_lbl}: {_clean_ui_label(o['label'])} ({w_rule})")
                facts.append(
                    f"WARDROBE LOCK (PER-SUBJECT SPLIT): Keep {', '.join(pairs)} consistent on their assigned subjects across `[Shot 1]` and every cut unless an explicit undress/displacement beat moves it aside."
                )
            elif len(ward_opts) >= 2 and wmode_lock == "sequence":
                alloc = _alloc_opts_to_timeline(ward_opts, spans, tree)
                facts.append(
                    "WARDROBE PROGRESSION (1->2): " + " -> ".join(
                        f"{_clean_ui_label(o['label'])} ({', '.join(ts for _, ts in bl)}): {_fin.sanitize_additive_rule(o.get('rule') or _clean_ui_label(o['label']))}"
                        for o, bl in alloc
                    )
                )
            else:
                w_desc = ", ".join(_clean_ui_label(o["label"]) for o in ward_opts)
                has_pic_spliced = bool(_ward_snip and any(_ward_snip in str(p.get("desc") or "") for p in (lab.get("pictures") or [])))
                w_rules = "" if has_pic_spliced else " | ".join(_fin.sanitize_additive_rule(o.get("rule") or "") for o in ward_opts if o.get("rule"))
                w_tail = f" ({w_rules})" if w_rules else ""
                facts.append(
                    f"WARDROBE LOCK: Keep `{w_desc}`{w_tail} consistent across `[Shot 1]` and every cut unless an explicit undress/displacement beat moves it aside."
                )
                if _st._ward_keeps_top_covered(flavors):
                    facts.append(
                        f"PARTIAL / CLOTHED WARDROBE PRIORITY: Keep `{w_desc}` upper garment(s) cleanly worn across every beat — override any preset `completely naked` / `bare breasts` boilerplate rather than stripping the active top."
                    )
    if len(lab.get("subjects") or {}) >= 2:
        facts.append(
            "PER-SUBJECT WARDROBE & FOOTWEAR ISOLATION: Keep each subject's garments, accessories, and footwear (or bare feet) strictly bound to that specific `<Subject N>` — NEVER merge two subjects' clothing or shoes into a shared clause (never write `their`/`both`/`each performer's` combining items from different subjects). If a subject is barefoot or has no shoes shown in their `<Picture N>`, describe bare feet or omit footwear for them rather than borrowing shoes from another subject."
        )

    # Aspect lock
    canvas_asp = _bg.detect_canvas_aspect(brief=brief, node_aspect=str(flavors.get("aspect") or ""), camera_id=cam_id, plan=plan, plan_hint=plan_hint)
    canvas_bkt = _bg.aspect_bucket(canvas_asp)
    if canvas_bkt == "9:16":
        facts.append(f"ASPECT {canvas_asp} VERTICAL: Frame vertical portrait compositions suited to {canvas_asp} framing (never quote technical aspect-fill jargon inside retention_analysis).")
    elif canvas_bkt == "1:1":
        facts.append("ASPECT 1:1 SQUARE: Frame balanced centered 1:1 square compositions with clean headroom and side symmetry.")
    elif canvas_bkt == "16:9":
        facts.append(f"ASPECT {canvas_asp} WIDESCREEN: Frame horizontal {canvas_asp} compositions with depth layers and lateral travel.")

    # Camera + trajectory
    prelim_combat = _dir.is_combat(brief, str(flavors.get("combat") or ""), ward_id, str(flavors.get("fx") or ""))
    exp_ids_list = [x.lower() for x in _cat.parse_multi_ids(exp_id)]
    exp_is_cont_single = any(bool(o.get("single_take")) for o in exp_opts)
    exp_has_cuts = len(exp_opts) >= 2 or any(re.search(r"\[\s*Shot\s+2\s*\]", str(o.get("rule") or ""), re.I) for o in exp_opts)
    traj_law = _bg.camera_trajectory_plan(brief, cam_override or cam_id, spans, is_pov=is_pov, has_bg_plate=(has_bg_plate and not bool(place_opt)), is_combat=prelim_combat, explicit_id=exp_id)
    bp_label = "the approved plan" if str(plan or "").strip() else "the Shot-Tree blueprint"
    if len(cam_opts) == 1 and cam_opt and cam_opt.get("rule"):
        c_rule_s = _fin.sanitize_additive_rule(cam_opt["rule"])
        if exp_is_cont_single and re.search(r"\[\s*Shot\s+2\s*\]|\b(?:three-shot|two-shot\s+.*cut|hard[- ]cut|smash\s+cut)\b", c_rule_s, re.I):
            facts.append(
                f"SINGLE-TAKE CAMERA PRIORITY ({cam_opt['label']}): Keep ONE unbroken continuous camera take matching PRIMARY STAGING across every timestamp beat without cutting."
            )
        elif exp_has_cuts:
            facts.append(
                f"CAMERA FRAMING SUPPORT ({_clean_ui_label(cam_opt['label'])}): Honor PRIMARY STAGING and {bp_label}'s exact shot count, per-shot angles, positions, and active room."
            )
        elif not use_bp:
            facts.append(f"CAMERA MOVEMENT ({_clean_ui_label(cam_opt['label'])}): {c_rule_s}")
    elif len(cam_opts) >= 2:
        cmode = _bg.get_dial_mode(flavors, "camera", "sequence")
        if cmode == "blend":
            facts.append("CAMERA FUSION: " + " + ".join(f"{o['label']} ({_fin.sanitize_additive_rule(o.get('rule',''))})" for o in cam_opts))
        else:
            alloc = _alloc_opts_to_timeline(cam_opts, spans, tree)
            facts.append("MULTI-CAMERA PROGRESSION: " + " -> ".join(f"Shot {i+1} ({o['label']} at {', '.join(ts for _, ts in bl)}): {_fin.sanitize_additive_rule(o.get('rule',''))}" for i, (o, bl) in enumerate(alloc)))
    if traj_law:
        facts.append(traj_law)

    # Lighting, Optics, FX, Style, Colour, Era, World, Place, Character
    if light_opts:
        facts.append("LIGHTING: " + " + ".join(_fin.sanitize_additive_rule(o.get("rule") or o["label"]) for o in light_opts))
    if lens_opts:
        facts.append("OPTICS & FRAMING: " + " + ".join(_fin.sanitize_additive_rule(o.get("rule") or o["label"]) for o in lens_opts))
    if style_opts:
        if len(style_opts) >= 2 and _bg.get_dial_mode(flavors, "style", "sequence") == "sequence":
            alloc = _alloc_opts_to_timeline(style_opts, spans, tree)
            facts.append("MULTI-STYLE SEQUENCE: " + " -> ".join(f"{o['label']} ({', '.join(ts for _, ts in bl)}): {_fin.sanitize_additive_rule(o.get('rule',''))}" for o, bl in alloc))
        else:
            facts.append("VISUAL STYLE: " + " + ".join(_fin.sanitize_additive_rule(o.get("rule") or o["label"]) for o in style_opts))
        _kinetic_exec = {
            "style_kinetic_editorial_typography_reel": (
                "KINETIC EDITORIAL TYPOGRAPHY EXECUTION (ALL SHOTS — NEVER STOP AFTER SHOT 1): "
                "1) DISTRIBUTE EVENLY ACROSS EVERY `[Shot 1]..[Shot N]`: Spread the user's requested poses, angles, AND quoted text titles EVENLY across ALL shots from `[Shot 1]` through the final `[Shot N]` "
                "(e.g. for 4 shots with 4 poses/phrases: Pose 1 + Title 1 in `[Shot 1]`, Pose 2 + Title 2 in `[Shot 2]`, Pose 3 + Title 3 in `[Shot 3]`, Pose 4 + Title 4 in `[Shot 4]` — NEVER cram all poses or all text into `[Shot 1]` and leave later shots plain). "
                "2) FOREGROUND READABLE TYPOGRAPHY BY DEFAULT: Place giant bold condensed sans-serif quoted text cleanly in the READABLE FOREGROUND across the frame (unless `<scene_brief>` explicitly asks for behind-subject text). "
                "3) VARIED GRAPHIC-EDIT HITS IN EVERY SHOT: Give EVERY shot `[Shot 1]..[Shot N]` its own distinct kinetic graphic-editing flourish — mixing creatively across three-row horizontal black/crimson/black stacked close-up triptychs, crimson scanline double-exposure ghost trails, pure jet-black strobe cutout flashes, magazine poster video insets, monochrome xerox halftone strobe hits, vertical mirror-slice split panels, RGB chromatic split pulses, forced-perspective lens reaches, and 35mm film-burn title cards (prioritizing any specific FX dials the user picked). "
                "4) Respect any user-specified backdrop/palette in `<scene_brief>` (e.g. bright white flash studio) while keeping high-contrast editorial graphic energy across 100% of the runtime."
            ),
            "style_optical_mask_whip_pan": (
                "OPTICAL MASK & WHIP-PAN EXECUTION (ALL SHOTS): Keep the matte-black binocular eyepiece vignette and crisp thin red left/right HUD telemetry persistently framing EVERY shot `[Shot 1]..[Shot N]` from frame 0 to the final frame. "
                "Distribute the user's beats evenly across all shots, bridging each shift via fast horizontal whip-pan motion blur paired with crisp mechanical lens focus clicks in `overall_soundscape:`, embedding diegetic signage and lens-reflection typography directly into the live scene."
            ),
            "style_print_to_3d_popup_card": (
                "PRINT-TO-3D POP-OUT EXECUTION (FULL CLIP): Stage on pure matte black as one continuous kinetic reveal spanning the full duration — open with a rolled graphic poster unfurling flat into a die-cut blister hang-tag card with giant bold red backdrop lettering, "
                "then animate the stylized 3D subject physically breaking forward out past the 2D card border with a dramatic forced-perspective reach toward the lens and subtle floating shadow depth through the closing frame."
            ),
            "style_interactive_ui_to_world": (
                "INTERACTIVE UI-TO-WORLD EXECUTION (ALL SHOTS): Open inside a crisp live arcade/app menu screen as an animated pointer cursor hovers and clicks theme toggles or loadout slots with tactile UI clicks in `overall_soundscape:`, "
                "then trigger a beat-synced spotlight loading bar that expands directly into a continuous 3D third-person live world complete with persistent corner minimap and clean HUD telemetry across all remaining shots."
            ),
            "style_ecommerce_scroll_theme_toggle": (
                "INTERACTIVE E-COMMERCE STOREFRONT SCROLL & DARK/LIGHT TOGGLE EXECUTION (1-TAKE 15s FLOW): "
                "1) Open on a sleek pitch-black luxury brand storefront webpage with minimalist top navbar, bottom thumbnail strip, giant white backdrop lettering, and flowing dark carbon-silk behind `<Subject 1>` as a white pointer cursor hovers to trigger a luminous neon-mint rim-light highlight. "
                "2) Scroll smoothly downward vertically onto a second dark editorial section with bold left-aligned spec copy and a dark pill toggle button while `<Subject 1>` executes a smooth 3D waist-up turn. "
                "3) Animate the white pointer cursor clicking the pill button to instantaneously invert the entire webpage and flowing cloth from pitch-black dark mode into crisp studio-white light mode, then click again to snap cleanly back into dark mode. "
                "4) Scroll smoothly back up to the top hero banner where the pointer clicks a glowing white `ADD TO CART` pill button with a crisp confirm flash. Set `overall_soundscape: N/A` and use hard-hitting non-synth commercial hip-hop/trap-house bass & drums."
            ),
            "style_game_arcade_fighter_vs": (
                "ARCADE FIGHTER VS-TO-ARENA EXECUTION (1-TAKE OR CONTINUOUS FLOW): "
                "1) Open inside a neon fighting-game character-select screen ('SELECT YOUR FIGHTER') with animated P1 cyan and P2 crimson cursors locking in the cast with rising stat bars and a crackling 'VS' splash banner. "
                "2) Sweep through a rapid loading bar directly into side-view 3D arena combat with top P1/P2 health bars, '99' timer, bottom super meters, hit-combo popups, comic hit-sparks, and draining health chunks. "
                "3) Climax with a glowing 'SUPER MAX!' finisher into a slow-orbit impact freeze and bold golden 'K.O.!' banner, backed by tactile arcade menu clicks, hit impacts, and a K.O. gong in `overall_soundscape:`."
            ),
            "style_game_spyro_collectathon_3d": (
                "RETRO 3D FANTASY COLLECTATHON EXECUTION: "
                "1) Open on a lush twilight floating-island 3D title screen with beveled golden adventure logo and floating stone menu buttons clicked by a sparkling golden cursor. "
                "2) Leap straight through a swirling turquoise-and-gold stone realm portal into live third-person 3D platformer gameplay framed by a top-left gem counter, top-right life icon, and bottom-left compass minimap. "
                "3) Stage joyful collectathon action — smashing wooden gem chests with magnetic rainbow gem pickups, launching off spiral whirlwind pads, gliding across floating-island chasms, hitting a glowing cyan Supercharge Arrow Ramp, and finishing on a golden 'REALM CLEARED' banner with musical harp/gem chimes in `overall_soundscape:`."
            ),
            "style_game_gta_openworld_heist": (
                "GTA OPEN-WORLD HEIST EXECUTION: "
                "1) Open inside a sleek dark translucent heist lobby screen over a golden-hour palm-lined coastal avenue as a crisp white cursor clicks '[LAUNCH MISSION]'. "
                "2) Plunge downward through the iconic three-step aerial satellite sky-zoom straight behind `<Subject 1>`'s shoulders into live third-person open-world gameplay with a bottom-left rectangular GPS minimap (yellow route line + health/armor bars), top-right green cash readout, and flashing wanted stars. "
                "3) Include a translucent bottom-right character-switch wheel whip-swooping to `<Subject 2>` (when 2+ cast exist) ALREADY seated behind the steering wheel of an open-top convertible muscle car so ONLY `<Subject 1>` vaults cleanly into the empty right-hand passenger seat (never both opening doors simultaneously, which causes body cloning), then glide behind the rear bumper into a roaring high-speed sunset drift past police cruisers and a bold golden 'MISSION PASSED' banner with console clicks, sky-zoom booms, V8 roar, and sirens in `overall_soundscape:`."
            ),
            "style_game_split_fiction_coop": (
                "SPLIT-FICTION CO-OP SPLIT-SCREEN 3DCG EXECUTION: "
                "1) Render the cast in crisp Unreal-Engine-5 stylized 3DCG inside a dual-world split lobby divided by a glowing cyan-and-gold vertical seam as synced P1 cyan and P2 gold cursors click '[START CHAPTER]'. "
                "2) Transition into live third-person vertical split-screen co-op gameplay — left screen in a neon cyan cyber-sci-fi world (`<Subject 1>`), right screen in a sunlit golden-violet fantasy world (`<Subject 2>`) — with corner ability HUD badges and cross-screen puzzle switches where one player's action opens a bridge or portal on the other player's screen. "
                "3) Climax by having both heroes sprint into the glowing center seam, shattering the vertical divider in cyan-and-gold sparks into ONE unified full-screen co-op leap and mid-air high-five with 'CO-OP SYNC · 100%' HUD."
            ),
        }
        for _so in style_opts:
            _sid = str(_so.get("id") or "")
            _kdir = _kinetic_exec.get(_sid)
            if _kdir:
                facts.append(_kdir)
            elif _sid.startswith("style_editorial_sync_"):
                facts.append(
                    "ZERO-BRIEF AGENCY EDITORIAL VOCAL-SYNC BLUEPRINT (15s, 3:4 OR 16:9, UNISEX): "
                    "1) STRICT 4-COLOR SYSTEM: Lock the entire clip exclusively to the 4-color agency palette and exact sequence of verified graphic/optical beats named in `VISUAL STYLE:` (never mix unrelated gimmicks). "
                    "2) 100% UNISEX & DUO-READY: Use gender-neutral `<Subject 1>` / `they/their` framing unless `<scene_brief>` specifies pronouns; when `<Subject 2>` is present, trade solo bars across shots and pair them in split-window and back-to-back duo shots. "
                    "3) ON-CAMERA LIP-SYNC vs GRAPHIC VO SPLIT: Make `[Shot 1]` (0-3.2s) and the closing `[Shot N]` (last 3.5-4s) tight close-ups with explicit mouth-movement anchors (`facing straight into the lens with clear unmistakable lip movement`) delivering crisp rhythmic `<d>[tone] ...</d>` lines synced 1:1 to giant ALL-CAPS display text slams, ending on a closed-mouth stare; use middle graphic/poster/optical shots and a crisp 1.2s solid-color intertitle card around 00:09.5-00:11.0 for rapid visual rhythm. "
                    "4) CLEAN AUDIO & THEME STEERING: Keep `overall_soundscape: N/A` and organic/punchy non-synth `non_diegetic_music:`. If `<scene_brief>` is empty, write punchy flagship fashion/editorial phrases; if `<scene_brief>` supplies a brand, song, or topic, weave those exact words into the display typography and `<d>` bars."
                )
            elif _sid.startswith("style_game_"):
                facts.append(
                    "INTERACTIVE GAME UI-TO-GAMEPLAY EXECUTION (15-20s CONTINUOUS FLOW): "
                    "1) MENU OPENING (0-4s): Open inside the exact live title, lobby, character-select, or inventory UI described in `VISUAL STYLE:` with an animated cursor hovering and clicking to equip/launch. "
                    "2) SIGNATURE TRANSITION (4-6.5s): Sweep seamlessly through the genre's iconic loading bar, portal, fog-gate, sky-drop, or card reveal directly into live gameplay (never hard-cut abruptly). "
                    "3) AUTHENTIC PERSISTENT HUD & ACTION (6.5-17s): Keep crisp genre-accurate HUD overlays (minimap, health/stamina/mana/ammo bars, combo/score/rank counters, or split-screen) locked cleanly to frame edges while choreographing full-speed iconic gameplay action for `<Subject 1>` (and `<Subject 2>` when present). "
                    "4) ZERO SIMULTANEOUS BOARDING OR TELEPORTS: When using a vehicle, kart, mount, or drop-pod with 2+ characters, keep the driver/pilot already anchored in their seat so at most ONE character boards per beat (never two people entering opposite doors at the same time — that causes subject cloning), and bridge every angle shift with continuous camera motion. "
                    "5) VICTORY SPLASH (17-20s): Finish on the genre's bold triumphant completion banner with synced tactile UI clicks, chimes, and gameplay foley in `overall_soundscape:`."
                )
    if col_opts:
        facts.append("COLOUR GRADE: " + " + ".join(_fin.sanitize_additive_rule(o.get("rule") or o["label"]) for o in col_opts))
    if era_opts:
        facts.append("ERA / PERIOD: " + " + ".join(_fin.sanitize_additive_rule(o.get("rule") or o["label"]) for o in era_opts))
    if tv_opts:
        facts.append("TONAL WORLD: " + " + ".join(_fin.sanitize_additive_rule(o.get("world") or o["label"]) for o in tv_opts))

    fx_timing = str(flavors.get("fx_timing") or "delayed_mid")
    if fx_opts:
        fx_traj = _bg.fx_trajectory_plan(fx_opts, light_opt, spans, fx_timing=fx_timing)
        if fx_traj:
            facts.append(fx_traj)
        else:
            facts.append("VISUAL FX: " + " + ".join(f"{o['label']} ({_fin.sanitize_additive_rule(o.get('rule',''))})" for o in fx_opts))

    if len(place_opts) >= 2 and _bg.get_dial_mode(flavors, "place", "sequence") == "sequence":
        alloc_pl = _alloc_opts_to_timeline(place_opts, spans, tree)
        facts.append("SCENE PROGRESSION (1->2): " + " -> ".join(f"{_clean_ui_label(o['label'])} ({', '.join(ts for _, ts in bl)}): {_fin.sanitize_additive_rule(o.get('rule',''))}" for o, bl in alloc_pl))
    elif len(place_opts) >= 2:
        facts.append("SCENE SETTING (FUSION): " + " + ".join(f"{_clean_ui_label(o['label'])} ({_fin.sanitize_additive_rule(o.get('rule') or o['label'])})" for o in place_opts))
    elif place_opt and place_opt.get("rule"):
        facts.append(f"SCENE SETTING ({_clean_ui_label(place_opt['label'])}): {_fin.sanitize_additive_rule(place_opt['rule'])}")
    has_subj_pics = any(p.get("subject") is not None for p in (lab.get("pictures") or []))
    if char_opts and not has_subj_pics:
        facts.append("CAST ARCHETYPES: " + " | ".join(f"{_clean_ui_label(o['label'])} ({_fin.sanitize_additive_rule(o.get('rule',''))})" for o in char_opts))

    # Poses & Cinema Knowledge (only condense to Shot-Tree pointer when blueprint is active AND not overridden by explicit/combat)
    if pose_opts:
        if use_bp and not exp_opts and not combat_opts:
            p_lbls = " -> ".join(_clean_ui_label(o["label"]) for o in pose_opts)
            facts.append(f"POSE CHOREOGRAPHY ({p_lbls}): Follow {bp_label}'s micro-beat blocking.")
        elif len(pose_opts) >= 2 and _bg.get_dial_mode(flavors, "pose", "sequence") == "sequence":
            alloc = _alloc_opts_to_timeline(pose_opts, spans, tree)
            facts.append("POSE CHOREOGRAPHY SEQUENCE: " + " -> ".join(f"{_clean_ui_label(o['label'])} ({', '.join(ts for _, ts in bl)}): {_fin.sanitize_additive_rule(o.get('rule',''))}" for o, bl in alloc))
        else:
            facts.append("ANCHOR POSE: " + " + ".join(_fin.sanitize_additive_rule(o.get("rule") or _clean_ui_label(o["label"])) for o in pose_opts))

    cam_ids_parsed = _cat.parse_multi_ids(cam_id)
    has_multi_shot = len(cam_ids_parsed) >= 2 or any(
        c in (
            "shot_reverse", "multi_angle_action_close", "whip_pan_transition", "match_cut_motion",
            "graphic_match_cut", "smash_cut_contrast", "cam_viral_dutch_90roll_wipe_cuts",
            "cam_beat_drop_punch_wide_combo", "cam_palm_cover_lens_reveal_snap", "cam_whip_pan_beat_snap_cut",
            "cam_distant_wide_master_to_hardcut_closeup",
        )
        for c in cam_ids_parsed
    )
    for tok, _ref, kopt in _dir.knowledge_terms_in_brief(brief, picked_refs=picked_refs, is_multi_shot=has_multi_shot):
        facts.append(f"TERM DEFINITION ('{tok}' -> {_clean_ui_label(kopt['label'])}): {_fin.sanitize_additive_rule(kopt['rule'])}")

    # Ambience, Sound Mode, Music, Speech, Accent
    sm_w = _fin.resolve_sound_mode(brief=brief, flavors=flavors)
    pure_bgm_w = _fin.is_pure_bgm_soundscape(brief=brief, flavors=flavors)
    if pure_bgm_w:
        facts.append("SOUND MODE — PURE BGM (`overall_soundscape: N/A`): Omit footsteps, heel clicks, heavy breathing, cloth rustle, and impact foley cues from `detailed_description:` and set `overall_soundscape:` strictly to `N/A` so music plays unobstructed.")
    elif sm_w == "quiet_air":
        facts.append("SOUND MODE — QUIET AIR: Keep `overall_soundscape:` strictly soft, narrowband indoor room air and gentle stillness; omit loud footsteps, impacts, crunch, or heavy breath cues.")
        if amb_opts:
            facts.append("AMBIENCE FOLEY (softened, zero semicolons): " + ", ".join(_fin.scrub_foley_cues_in_description(_fin.sanitize_additive_rule(o.get("rule") or ""), mode="quiet_air") for o in amb_opts if o.get("rule")))
    elif sm_w == "foley":
        facts.append("SOUND MODE — FOLEY ON: Include crisp diegetic physical foley (sole+surface step acoustics, fabric motion, contact impacts, spatial acoustics) inside `overall_soundscape:` even when music is active.")
        if amb_opts:
            facts.append("AMBIENCE FOLEY (zero semicolons): " + ", ".join(_fin.sanitize_additive_rule(o.get("rule") or "") for o in amb_opts if o.get("rule")))
    elif amb_opts:
        facts.append("AMBIENCE FOLEY (zero semicolons): " + ", ".join(_fin.sanitize_additive_rule(o.get("rule") or "") for o in amb_opts if o.get("rule")))
    raw_music = _cat.parse_multi_ids(flavors.get("music"))
    if "none" in raw_music:
        facts.append("MUSIC: N/A (diegetic room audio only)")
    elif music_opts:
        facts.append("NON-DIEGETIC MUSIC (put ONLY in `non_diegetic_music:`, keep strictly separate from `overall_soundscape:`): " + ", ".join(_fin.sanitize_additive_rule(o.get("rule") or "") for o in music_opts if o.get("rule")))

    target_lang = _dlg.detect_target_language(brief, acc_opt)
    if talk_opts and not no_dialogue:
        t_lbl = " + ".join(o["label"] for o in talk_opts)
        t_words = " / ".join(str(o.get("words") or "").strip() for o in talk_opts if str(o.get("words") or "").strip())
        facts.append(f"SPEECH DELIVERY ({t_lbl}): {t_words}")
    if target_lang != "English" and not no_dialogue:
        native_ex = _dlg.native_sample_for(target_lang)
        acc_desc = (acc_opt.get("words") or acc_opt.get("accent") or target_lang) if acc_opt else target_lang
        facts.append(
            f"NATIVE LANGUAGE SCRIPT LAW ({target_lang}): ALL spoken words inside `<d>[{target_lang}, tone] ...</d>` MUST be written strictly in authentic native {target_lang} script/characters"
            + (f" (e.g. `{native_ex}`)" if native_ex else "")
            + f" ({acc_desc}) — keep zero English or romanized words inside `<d>...</d>`, while keeping all descriptions outside `<d>...</d>` in English."
        )
    elif acc_opt and not no_dialogue:
        facts.append(f"ACCENT / LANGUAGE ({acc_opt['label']}): Speak in `{acc_opt.get('accent') or acc_opt.get('lang')}` inside `<d>[{acc_opt.get('accent') or acc_opt['lang']} ...] ...</d>`.")

    # Life, Energy, Expression, POV
    sex_scene = _dir.is_sexual(brief, exp_id, ward_id, fetish_id=str(flavors.get("fetish") or ""))
    combat_scene = _dir.is_combat(brief, str(flavors.get("combat") or ""), ward_id, str(flavors.get("fx") or ""))
    anal_scene = _dir.is_anal(brief, explicit_id=exp_id, plan=plan, plan_hint=plan_hint)
    pegging_scene = _dir.is_pegging_scene(brief, explicit_id=exp_id, plan=plan, plan_hint=plan_hint)
    rear_scene = _dir.is_rear_facing(brief, exp_id, plan=plan, plan_hint=plan_hint, camera_id=cam_id, pose_id=pose_id)
    mirror_scene = _dir.is_mirror_scene_active(
        exp_id,
        cam_id,
        place_id=str(flavors.get("place") or ""),
        lens_id=str(flavors.get("lens") or ""),
        brief=brief,
    )
    over_shoulder = _dir.is_over_shoulder(brief, explicit_id=exp_id, camera_id=cam_id, plan=plan, plan_hint=plan_hint, pose_id=pose_id)
    mouth_occupied = _dir.is_mouth_occupied(brief, explicit_id=exp_id, plan=plan, plan_hint=plan_hint)
    solo_bj_oral = _dir.uses_solo_blowjob_template(brief, explicit_id=exp_id, plan=plan, plan_hint=plan_hint)
    prog_setup = _dir.is_progressive_or_casual_setup(brief, explicit_id=exp_id, plan=plan, plan_hint=plan_hint)

    motion_val = _dir.normalize_perf_level("motion", flavors.get("motion"), fallback=str(flavors.get("energy") or "natural"))
    energy_val = _dir.normalize_perf_level("energy", flavors.get("energy"), fallback="steady")
    expr_val = _dir.normalize_perf_level("expression", flavors.get("expression"), fallback="natural")
    expr_read = str(flavors.get("expr_read") or "auto").strip().lower()
    life_val = _dir.normalize_perf_level("life", flavors.get("life"), fallback="natural")

    if sex_scene:
        facts.append(_dir.LIFE_RULES_POSE_LOCKED.get(life_val, _dir.LIFE_RULES_POSE_LOCKED["natural"]))
        facts.append(_dir.MOTION_RULES_SEX.get(motion_val, _dir.MOTION_RULES_SEX["natural"]))
        facts.append(_dir.ENERGY_RULES_SEX.get(energy_val, _dir.ENERGY_RULES_SEX["steady"]))
        if rear_scene and not mirror_scene:
            facts.append(_dir.EXPRESSION_RULES_REAR.get(expr_val, _dir.EXPRESSION_RULES_REAR["natural"]))
        elif mouth_occupied:
            facts.append(_dir.EXPRESSION_RULES_SEX_ORAL.get(expr_val, _dir.EXPRESSION_RULES_SEX_ORAL["natural"]))
        elif prog_setup:
            facts.append(_dir.EXPRESSION_RULES_SEX_PROGRESSIVE.get(expr_val, _dir.EXPRESSION_RULES_SEX_PROGRESSIVE["natural"]))
        else:
            facts.append(_dir.EXPRESSION_RULES_SEX.get(expr_val, _dir.EXPRESSION_RULES_SEX["natural"]))
    else:
        if (
            life_val == "natural"
            and motion_val == "natural"
            and energy_val == "steady"
            and expr_val == "natural"
        ):
            facts.append("PERFORMANCE BASELINE: Natural blinking/breathing, grounded movement speed, steady focus, and readable facial reactions.")
        else:
            facts.append(_dir.LIFE_RULES.get(life_val, _dir.LIFE_RULES["natural"]))
            facts.append(_dir.MOTION_RULES_GEN.get(motion_val, _dir.MOTION_RULES_GEN["natural"]))
            if no_dialogue and energy_val in ("charged", "peak", "large"):
                e_rule = (
                    "INTENSITY (charged): Spirited emotional urgency, athletic drive, and sharp physical momentum."
                    if energy_val == "charged"
                    else "INTENSITY (peak): Full dramatic intensity, sharp contrast, and commanding physical commitment."
                )
                facts.append(e_rule)
            else:
                facts.append(_dir.ENERGY_RULES_GEN.get(energy_val, _dir.ENERGY_RULES_GEN["steady"]))
            facts.append(_dir.EXPRESSION_RULES_GEN.get(expr_val, _dir.EXPRESSION_RULES_GEN["natural"]))
    if expr_read and expr_read != "auto" and (not sex_scene or not rear_scene or mirror_scene) and not mouth_occupied:
        er_rule = _dir.EXPRESSION_FLAVOR_RULES.get(expr_read)
        if er_rule:
            facts.append(er_rule)

    if is_pov:
        pov_lbl = "Male first-person POV" if pov_val == "male" else ("Female first-person POV" if pov_val == "female" else "First-person POV")
        s2_pics = [p["label"] for p in (lab.get("pictures") or []) if p.get("subject") == 2]
        s2_pic_note = (
            f" Note: `<Subject 2>`'s {s2_pics[0]} is ONLY a skin-tone/build reference for my unseen body—NEVER render `<Subject 2>` as a visible second person or head in frame."
            if s2_pics
            else ""
        )
        gaze_note = (
            " When facing me, lock direct-into-lens interactive eye contact and close-to-lens proximity with smooth, unbroken eye-level pitch tilts (eyes -> hands/body -> back to eyes). "
            "For direct face-to-face kissing or ultra-close lens-approach POV moments, NEVER cut to a third-person side-profile two-shot and NEVER spawn a second face; hold an unbroken single take with only `<Subject 1>` leaning straight onto the camera lens glass (slight 10-degree head tilt, warm macro shallow-focus bokeh bloom on lens contact, then slow pull-back into crisp eye lock)."
            if (not rear_scene or mirror_scene)
            else ""
        )
        facts.append(
            f"TRUE-POV OPTICAL GRAMMAR ({pov_lbl}): Shoot on a wide 24-28mm subjective eye-level lens with subtle natural human breathing head-bob and pitch (never a robotic static-locked tripod). "
            f"Write strictly from `my` / `I` eye-level perspective looking directly ahead at `<Subject 1>` centered in front of the lens; NEVER place `<Subject 1>` screen-left and `<Subject 2>` screen-right. "
            f"Anchor my foreshortened forearms and hands strictly entering upward from the lower-left (7 o'clock) and lower-right (5 o'clock) bottom frame border extending forward away from the lens (zero side-wall floating arms).{gaze_note}{s2_pic_note}"
        )

    has_user_brief = bool(str(brief or "").strip())
    if has_user_brief:
        facts.append(
            "USER INTENT PRIORITY: Prioritize `<scene_brief>` above preset boilerplate—weave every requested action, prop, setting detail, camera ask, and spoken topic seamlessly."
        )
    # Explicit & Playbook stagings
    brief_fuse_note = " while integrating `<scene_brief>` as top priority" if has_user_brief else ""
    if exp_opts:
        if use_bp:
            e_lbls = " -> ".join(_clean_ui_label(o["label"]) for o in exp_opts)
            facts.append(f"PRIMARY STAGING ({e_lbls}): Follow {bp_label}'s cut count, camera angles, carried clothing/orientation, and physical contact{brief_fuse_note}.")
        elif len(exp_opts) >= 2:
            alloc = _alloc_opts_to_timeline(exp_opts, spans, tree)
            facts.append("MULTI-STAGE STAGING: " + " -> ".join(f"{_clean_ui_label(o['label'])} ({', '.join(ts for _, ts in bl)}): {_adapt_rule_subjects(_fin.sanitize_additive_rule(o.get('rule','')), lab, brief=brief, explicit_id=o['id'])}" for o, bl in alloc))
        else:
            facts.append(f"PRIMARY STAGING ({_clean_ui_label(exp_opt['label'])}): {_adapt_rule_subjects(_fin.sanitize_additive_rule(exp_opt.get('rule', '')), lab, brief=brief, explicit_id=exp_opt['id'])}")
        if exp_is_cont_single:
            facts.append(
                "CONTINUOUS POSITION TRANSITION LAW: Keep ONE unbroken shot (zero cuts) and bridge every posture or garment change step-by-step across beats while maintaining exact screen-left/right placement and surface contact."
            )
        elif (exp_has_cuts or any(e.startswith(("stage_", "multi_pos_")) for e in exp_ids_list)) and not use_bp:
            facts.append(
                "MULTI-SHOT POSITIONAL & ANGLE FIDELITY LAW: Follow PRIMARY STAGING's exact shot count; every `[Shot N]` cut MUST open with explicit camera distance/angle, screen-left/right placement, sticky displaced clothing, and concrete hand grips."
            )
        if anal_scene:
            facts.append(PRECISION_ANAL_ADDENDUM)

    if fetish_opts:
        for fb in fetish_opts:
            fdir = _dir.format_playbook_directive(fb, has_camera_or_explicit=bool(exp_opt or cam_opt or is_pov or rear_scene), has_subject_or_wardrobe=bool(ward_opt or lab.get("pictures")), has_brief=has_user_brief)
            facts.append(_dir.strip_d_examples(fdir) if (no_dialogue or talk_opt or acc_opt or energy_val in ("hush", "calm")) else fdir)
    elif sex_scene and not exp_opts:
        for fb in _dir.playbook_matches(brief, exp_id):
            fdir = _dir.format_playbook_directive(fb, has_camera_or_explicit=bool(cam_opt or is_pov or rear_scene), has_subject_or_wardrobe=bool(ward_opt or lab.get("pictures")), has_brief=has_user_brief)
            facts.append(_dir.strip_d_examples(fdir) if no_dialogue else fdir)

    d_dir = _dir.dance_vocab_directive(brief, pose_id=pose_id)
    if d_dir:
        facts.append(d_dir)
    is_dance_active = bool(
        d_dir
        or any(str(o.get("id") or "").startswith("dance_") or "dance" in str(o.get("group") or "").lower() for o in pose_opts)
    )
    if is_dance_active:
        facts.append(
            "FULL-BODY CHOREOGRAPHY & ANTI-SWAY LOCK (ZERO JELLYFISH DRIFT): Default to full-body head-to-foot framing so feet (strictly matching each subject's own reference footwear or bare feet) and floor travel stay visible. Ground every beat in concrete foot-to-floor weight transfer (planted heels, cross-steps, lunges, level drops, pivot turns) paired with crisp hit-and-stop freezes (dime-stops) rather than continuous vague swaying or stationary hip oscillation."
        )
    if is_dance_active and music_opts:
        m_bpm_hit = re.search(r"\b(\d{2,3})\s*BPM\b", " ".join(f"{o.get('label','')} {o.get('rule','')}" for o in music_opts), re.I)
        if m_bpm_hit:
            bpm_n = max(60, min(200, int(m_bpm_hit.group(1))))
            spb = round(60.0 / bpm_n, 2)
            bar4 = round(spb * 4.0, 2)
            facts.append(
                f"BEAT-GRID CHOREOGRAPHY SYNC ({bpm_n} BPM -> {spb:.2f}s/beat, {bar4:.2f}s/4-beat bar): "
                f"Time crisp kinetic hits, shoulder pops, reverse steps, drops, and freezes directly onto the {spb:.2f}s kick-and-snare grid with sharp micro-holds on counts rather than muddy continuous drift."
            )

    if combat_opts:
        if use_bp and not exp_opts:
            c_lbls = " -> ".join(_clean_ui_label(o["label"]) for o in combat_opts)
            facts.append(f"COMBAT CHOREOGRAPHY ({c_lbls}): Follow {bp_label}'s combat beat timing, spatial axis, and contact sequence{brief_fuse_note}.")
        elif len(combat_opts) >= 2:
            alloc = _alloc_opts_to_timeline(combat_opts, spans, tree)
            facts.append("COMBAT PROGRESSION: " + " -> ".join(f"{_clean_ui_label(o['label'])} ({', '.join(ts for _, ts in bl)}): {_fin.sanitize_additive_rule(o.get('rule',''))}" for o, bl in alloc))
        else:
            facts.append(f"COMBAT CHOREOGRAPHY ({_clean_ui_label(combat_opts[0]['label'])}): {_fin.sanitize_additive_rule(combat_opts[0].get('rule',''))}")

    nonfight_action = _is_nonfight_action_only(combat_opts, brief=brief)
    if bool(flavors.get("kinetic_grip", True)) and not sex_scene:
        if combat_scene and not nonfight_action:
            facts.append("KINETIC FLOW (COMBAT): Keep constant forward kinetic energy and sharp timing across every beat—follow the active preset's pacing without awkward static stalls or slow jogging.")
        elif nonfight_action:
            facts.append("KINETIC FLOW (ACTION STUNT): Maintain brisk athletic momentum, crisp prop handling, and continuous camera flow across every second.")
        elif motion_val in ("freeze", "slow"):
            facts.append("GROUNDED POISE (Kinetic Flow yielded to calm Motion): Keep posture anchored and breathing natural without unnecessary hand fidgeting, bridging smoothly into the next beat.")
        else:
            facts.append("KINETIC FLOW: Ground active beats with concrete weight transfer, clear hand placement, and smooth momentum carry-through between timestamps.")

    hop_ctx = parse_prev_hop_continuity(prev_hop_context)
    if hop_ctx:
        join_m = hop_ctx.get("join") or "continuous"
        if join_m in ("continuous", "match_cut"):
            facts.append(
                f"HOP-JOIN CONTINUITY (`join={join_m}` — follow ONLY when subjects/setting match the brief & active dials, never import unrelated props): "
                "Open [Shot 1] seamlessly from the previous hop's closing posture, hand placement, gaze, lighting, and framing"
                + (f" ({hop_ctx['framing']})" if hop_ctx.get("framing") else "")
                + (f" — closing state: `{hop_ctx['beat'][:220]}`" if hop_ctx.get("beat") else "")
                + "."
            )
        else:
            facts.append(
                f"HOP TRANSITION (`join={join_m}`): Open [Shot 1] with preserved wardrobe and lighting continuity into the fresh angle"
                + (f" (previous hop tail: `{hop_ctx['beat'][:180]}`)" if hop_ctx.get("beat") else "")
                + "."
            )
    if combat_scene and not nonfight_action:
        facts.append("COMBAT PHYSICS: Write concrete strike-to-dodge-to-impact-to-recoil mechanics with physically lit sparks, dust, shell casings, or elemental/force shockwaves.")
        if combat_opts:
            combat_blob = " ".join(f"{o.get('id', '')} {o.get('label', '')} {o.get('rule', '')}" for o in combat_opts)
            beat1_blob = re.split(r"(?:At\s+00:0[2-9]|\bin\s+Beat\s+2\b)", combat_blob, maxsplit=1, flags=re.I)[0]
            is_speed_blitz = bool(re.search(r"\b(?:speedster|lightning|flash[- ]?step|sandevistan|thunder\s*breathing|thunder\s*clap|blitz)\b", combat_blob, re.I))
            is_solo_charge_opener = bool(
                re.search(r"\b(?:coiled|iaido|scope|hand-seal|breath|raises\s+both\s+palms|sits\s+slouched)\b", beat1_blob, re.I)
                and not re.search(r"\b(?:rushes?|lunges?|strikes?|punches?|kicks?|shoots?|slices?|ducks?|parries?)\b", beat1_blob, re.I)
            )
            facts.append(
                "COMBAT PRESET FIDELITY LAW: Follow the active COMBAT CHOREOGRAPHY framing, camera axis, opponent count, and beat sequence strictly in crisp simple Subject-Verb-Object prose (`X punches -> Y ducks -> Y kicks X into steel`) rather than substituting unrelated moves or lateral framing."
            )
            if is_speed_blitz:
                facts.append(
                    "SPEEDSTER CONTINUOUS-VELOCITY LAW: When the opening beat is a solo charge-up, omit opponents completely from that opening beat (mention only the hero charging alone in tight foreground framing), then reveal opponents downrange on the next beat as the hero bursts at lightspeed past them; carry full supersonic speed and crackling lightning/afterimage trails ALL THE WAY through the penultimate/final finisher into a dynamic sliding skid rather than stopping early, jogging normally, or standing motionless."
                )
            elif is_solo_charge_opener:
                facts.append(
                    "COMBAT DYNAMIC CAMERA & PENULTIMATE ULTIMATE LAW: Hold coiled tension tightly in Beat 1, whip fast into relentless blow-for-blow clash across mid-beats with snappy tracking, low-angle sweeps, and upward tilts, drive a fast snap-zoom onto the signature ultimate attack strictly inside the next-to-last beat, and resolve cleanly on knockback crash, settling sparks/debris, and victor recovery in the final beat."
                )
            else:
                facts.append(
                    "COMBAT EARLY-START & PENULTIMATE ULTIMATE LAW: Erupt straight into fast blow-for-blow combat at 00:00.000 using urgent tracking, low crouching sweeps, upward jump-kick tilts, and whip pans, locking a tight push-in zoom onto the signature ultimate finisher strictly inside the next-to-last beat so the final beat cleanly finishes with crash recoil, settling debris, and victor readiness."
                )
        else:
            facts.append(
                "COMBAT EARLY-START & SIMPLE BLOW-FOR-BLOW LAW: Open intense fighting straight from 00:00.000 in crisp simple Subject-Verb-Object grammar (`X punches -> Y ducks -> Y kicks X into wall -> sparks fly`), packing maximum fast action into every beat while keeping every subject interacting continuously with opponents and surroundings."
            )
            facts.append(
                "COMBAT DYNAMIC CAMERA & PENULTIMATE ULTIMATE LAW: Drive fast, energetic fighting camera motion across jump kicks, crouching sweeps, mid-air clashes, and force blasts, executing a tight push-in zoom during the ultimate attack strictly inside the next-to-last beat; dedicate the final beat solely to knockback crash, settling debris, and victor recovery so the ultimate attack completes fully before the clip ends (keep every camera and body move fast and urgent, free of slow or soft pacing)."
            )

    _has_two_subj_preset = (
        any(int(o.get("people") or 0) >= 2 or re.search(r"<Subject\s+2>|\bduet\b", f"{o.get('label', '')} {o.get('rule', '')}", re.I) for o in pose_opts)
        or any(re.search(r"<Subject\s+2>|S1\s*(?:vs|\+)\s*S2", f"{o.get('label', '')} {o.get('rule', '')}", re.I) for o in (combat_opts + exp_opts))
    )
    _geom_axis_blob = " ".join([
        brief or "",
        " ".join(f"{o.get('id','')} {o.get('rule','')}" for o in (exp_opts + combat_opts + pose_opts)),
    ])
    _axis_init_txt = str((tree.initial_state or {}).get("axis") or "") if tree is not None else ""
    _is_front_depth_stack = (
        ("TWO SEPARATE BODIES IN DEPTH" in _axis_init_txt or "separate higher head" in _axis_init_txt)
        or (
            not re.search(r"\b(?:screen-left|screen-right|side-by-side)\b", _geom_axis_blob, re.I)
            and bool(re.search(r"\b(?:full[- ]nelson|suspended_full_nelson|two distinct (?:bodies|silhouettes) clearly separated|dance_duet_couple_idol_stage_back_embrace)\b", _geom_axis_blob, re.I))
        )
    )
    _is_center_depth_stack = (
        not _is_front_depth_stack
        and (
            ("depth-stacked" in _axis_init_txt)
            or (
                not re.search(r"\b(?:screen-left|screen-right|side-by-side)\b", _geom_axis_blob, re.I)
                and bool(re.search(r"\b(?:piledriver|mating[- ]press|cowgirl|reverse[- ]cowgirl|astride|straddl\w*|standing_wall|wall[- ]?pin|back[- ]?embrace|stacked_cowgirl|sitting_lap|rear[- ]?naked[- ]?choke)\b", _geom_axis_blob, re.I))
            )
        )
    )
    if len((lab.get("subjects") or {}).keys()) >= 2 or _has_two_subj_preset:
        if _is_front_depth_stack:
            facts.append("TWO-BODY SILHOUETTE SEPARATION (STANDING CARRY): Keep BOTH heads, BOTH torsos, and ONLY 4 total arms clearly separated — stage the supporting partner taller slightly behind-right with his own torso, planted legs, and higher head cleanly visible above the carried partner's crown, suspend her LOWER at foreground center-left facing forward toward the camera (never standing), trace his two arms from his shoulders under her raised knees, and rest her two hands forward on his forearms under her knees.")
        elif _is_center_depth_stack:
            facts.append("SCREEN-AXIS & DEPTH-STACK GEOMETRY: Align both subjects along the center-frame depth axis with clearly separated head heights and distinct limbs (never fuse two heads onto one torso) and lock exact camera-relative facing direction in [Shot 1].")
        else:
            facts.append("SCREEN-AXIS GEOMETRY: Anchor each subject's screen-left / screen-right placement and eyeline direction in [Shot 1] and keep orientation consistent across cuts unless an orbit or cross-over moves them.")
        if pose_opts or combat_opts:
            facts.append("DUET ASYMMETRY & ROLE SPLIT: Preserve each subject's exact assigned screen depth, limb pose, solo vs crouched support role, and staggered timing rather than making both subjects perform identical mirrored gestures.")

    if _needs_3d_geom_expansion(brief, [exp_opts, combat_opts, pose_opts], sex_scene):
        facts.append(
            "3D GEOMETRY EXPANSION LAW: Spell out literal camera distance/angle showing support surfaces, vertical vs horizontal placement, exact facing vectors, knee/foot/hand anchors, and explicit turns before side-switches—never rely on shorthand move names."
        )

    s1_poss, _, _ = _infer_subject_pronouns(1, lab=lab, brief=brief, flavors=flavors)
    mixed_orient = _dir.has_mixed_front_and_rear_beats(brief, explicit_id=exp_id, plan=plan, plan_hint=plan_hint)
    mixed_oral = _dir.has_mixed_oral_beats(brief, explicit_id=exp_id, plan=plan, plan_hint=plan_hint)
    if sex_scene:
        facts.append("LITERAL ANATOMY LAW: Name anatomy and acts literally (`cock`, `erect penis`, `scrotum`, `testicles`, `pussy`, `labia`, `clit`, `asshole`, `bare breasts`, `nipples`, `cum`; `the man` / `his erect cock`)—never euphemisms, and never write `balls` or `each ball` (renders literal spheres; use `scrotum`/`testicles`).")
        facts.append("T=0 ERECTION PRESENCE LAW: Whenever a naked male partner's cock appears in the scene (and Beat 1 does not explicitly unzip/pull down his pants), define his naked, already-erect state in `subject_definitions:` and state his erect shaft in `[Shot 1]`'s `00:00.000` opening so it never pops in mid-take.")
        facts.append("CLIMAX & PULLOUT STILLNESS LAW: The instant withdrawal, external cumshot, or climax resolution begins, explicitly state that all hip thrusting and pelvic rocking stops completely (partner's hips planted still and motionless); in the closing afterglow describe stillness and slow recovery breaths only—never rhythmic/pumping words (`height of the rhythm`, `rocking`, `driving`, `bobbing`).")
        if rear_scene and not anal_scene and not mirror_scene and not mixed_orient:
            facts.append("REAR-FACING LOCK: Keep torso, chest, shoulders, and head facing forward away from the camera across every beat.")
        elif mixed_orient:
            facts.append("TRANSITION ORIENTATION LOCK: Keep faces visible in front/oral/cowgirl beats; face away ONLY during rear-entry or reverse-cowgirl beats (preserving mirror reflections if active).")
        if over_shoulder:
            facts.append(f"OVER-SHOULDER LOCK: Keep hips and shoulders angled away while only {s1_poss} chin turns back over one shoulder.")
        if (solo_bj_oral or mouth_occupied) and not mixed_oral:
            facts.append("ORAL SEAL LAW: Keep lips sealed tightly around his cock during sucking beats, opening to pant only after pulling clear.")
        elif mixed_oral:
            facts.append("BEAT-SCOPED ORAL SEAL LAW: Keep lips sealed tightly in an O-ring with hollowed cheeks ONLY during sucking beats, opening naturally on kissing/riding beats.")
        if pegging_scene:
            facts.append("PEGGING LOCK: Keep her leather strap-on harness buckled snugly at hips and his cock and scrotum visible outside the anal contact.")

    if not no_dialogue:
        tm_mode = str(flavors.get("talk_mode") or "auto").strip().lower()
        has_quotes = bool(_dlg.extract_quotes(brief))
        has_speech_req = bool(re.search(r"\b(?:say\w*|speak\w*|talk\w*|whisper\w*|tell\w*|ask\w*|taunt\w*|mock\w*|teas\w*|flirt\w*|argu\w*|complain\w*|confess\w*|beg\w*|plead\w*|greet\w*|mutter\w*|murmur\w*|answer\w*|repl\w*|shout\w*|yell\w*|explain\w*|narrat\w*|sing\w*|banter\w*|joi|dirty\s*talk|dialogue|monologue)\b", brief or "", re.I))
        exp_has_dlg = (not has_user_brief) and any("<d>" in str(o.get("rule") or "") for o in exp_opts)
        fet_has_dlg = (not has_user_brief) and any(bool(fb.get("phrases")) for fb in fetish_opts)
        if has_quotes or talk_opt or acc_opt or fet_has_dlg or tm_mode == "talk_all" or has_speech_req or exp_has_dlg:
            if has_user_brief and not has_quotes:
                tone_hint_b = f" in {talk_opt['label']} delivery" if talk_opt else ""
                lang_hint_b = f" ({target_lang})" if target_lang != "English" else ""
                facts.append(
                    f"DIALOGUE INTENT FROM BRIEF: Write fresh, natural spoken `<d>...</d>` lines{tone_hint_b}{lang_hint_b} driven directly by `<scene_brief>`'s intent, emotion, and topic—never copy canned preset lines or generic filler."
                )
            else:
                cues = _dlg.pick_beat_dialogue_cues(brief=brief, talk_opt=talk_opt, acc_opt=acc_opt, playbook_entries=fetish_opts, n_beats=len(spans), is_sexual_scene=sex_scene)
                facts.append("SUGGESTED BEAT DIALOGUE ARC (adapt freely to voice & brief — keep fresh and natural): " + " | ".join(f"Beat {i+1}: `{c}`" for i, c in enumerate(cues)))
            if combat_scene or music_opts or amb_opts:
                facts.append("AUDIO FOREGROUND PRIORITY: Give spoken `<d>` beats clear vocal foreground while ducking heavy foley and music beneath, saving loud impacts and music peaks for wordless action beats.")
        else:
            facts.append("DIALOGUE CHOICE: Keep non-verbal, physical, or oral beats wordless with breathing/moans/wet foley in `overall_soundscape:`; add `<d>[tone] ...</d>` speech ONLY if the brief calls for spoken words.")
    else:
        if _fin.is_pure_bgm_soundscape(brief=brief, flavors=flavors, sex_scene=sex_scene, combat_scene=combat_scene):
            facts.append("SOUNDSCAPE OFF (PURE MUSIC PRIORITY): Characters perform with expressive posture and closed lips while `overall_soundscape:` stays `N/A` so environmental surf, footsteps, and foley stay off and `non_diegetic_music:` plays at full clarity.")
        elif sex_scene:
            facts.append("WORDLESS PERFORMANCE (ZERO SPOKEN <d> LINES): Keep all beats free of spoken words; describe natural breaths, moans, and wet oral or skin contact sounds in `overall_soundscape:` (zero spoken dialogue there).")
        elif _fin.resolve_sound_mode(brief=brief, flavors=flavors) == "quiet_air":
            facts.append("QUIET AIR PERFORMANCE: Characters perform with poised closed lips while `overall_soundscape:` carries only soft, narrowband indoor room air and gentle stillness.")
        else:
            facts.append("SILENT PERFORMANCE: Characters perform with expressive posture and closed lips while narrowband acoustic room tone and tactile foley fill `overall_soundscape:` (zero voices/speech there).")

    return [f for f in facts if f], cam_id


_split_long_single_clause = _st._split_long_single_clause


def _topo_from_spans_and_cuts(
    spans: list[tuple[float, float]],
    q_map: dict[int, list[str]],
    cuts: list[int],
    *,
    brief: str = "",
    flavors: dict | None = None,
) -> dict:
    flavors = flavors or {}
    dur = float(spans[-1][1]) if spans else 10.0
    auto_topo = _bg.compute_shot_topology(
        dur, brief=brief,
        camera_id=str(flavors.get("camera") or ""),
        explicit_id=str(flavors.get("explicit") or ""),
        flavors=flavors,
    )
    if (
        len(auto_topo["spans"]) == len(spans)
        and auto_topo["cuts"] == list(cuts or [])
        and all(abs(a[0] - b[0]) < 0.02 and abs(a[1] - b[1]) < 0.02 for a, b in zip(auto_topo["spans"], spans))
    ):
        if q_map:
            auto_topo["q_map"] = dict(q_map)
            flat_b = [b for sh in auto_topo["shots"] for b in sh["beats"]]
            for bi, qlist in q_map.items():
                if 0 <= bi < len(flat_b) and qlist:
                    flat_b[bi]["quotes"] = list(qlist)
                    flat_b[bi]["audio_fg"] = "dialogue"
        return auto_topo

    cut_set = set(int(c) for c in (cuts or []))
    shots_spec: list[dict] = []
    cur_beats: list[dict] = []
    shot_n = 1
    for i, (t0, t1) in enumerate(spans or [(0.0, dur)]):
        if i > 0 and i in cut_set and cur_beats:
            shots_spec.append({"shot_n": shot_n, "t0": cur_beats[0]["t0"], "t1": cur_beats[-1]["t1"], "beats": cur_beats})
            shot_n += 1
            cur_beats = []
        qs = list((q_map or {}).get(i) or [])
        cur_beats.append({
            "role": "opening_setup" if i == 0 else ("closing_hold" if i == len(spans) - 1 else "action_beat"),
            "role_label": f"Beat {i + 1}",
            "weight": max(0.1, float(t1) - float(t0)),
            "t0": float(t0),
            "t1": float(t1),
            "audio_fg": "dialogue" if qs else "foley",
            "quotes": qs,
        })
    if cur_beats:
        shots_spec.append({"shot_n": shot_n, "t0": cur_beats[0]["t0"], "t1": cur_beats[-1]["t1"], "beats": cur_beats})
    return {
        "duration_s": dur,
        "genre": auto_topo["genre"],
        "source": "multi_shot" if len(shots_spec) >= 2 else auto_topo["source"],
        "shots": shots_spec,
        "spans": list(spans),
        "cuts": list(cuts or []),
        "q_map": dict(q_map or {}),
    }


def build_skeleton_text(
    spans: list[tuple[float, float]],
    q_map: dict[int, list[str]],
    cuts: list[int],
    lab: dict,
    *,
    brief: str = "",
    flavors: dict | None = None,
    extracted_video: dict | None = None,
    plan: str = "",
    tree: _st.ShotTree | None = None,
) -> str:
    flavors = flavors or {}
    if tree is None:
        topo = None if (extracted_video and extracted_video.get("beats") and not str(plan or "").strip()) else _topo_from_spans_and_cuts(
            spans, q_map, cuts, brief=brief, flavors=flavors,
        )
        dur = float(spans[-1][1]) if spans else 10.0
        tree = _st.build_shot_tree(
            dur, lab, brief=brief, flavors=flavors, extracted_video=extracted_video, plan=plan, topo=topo,
        )
    return _st.render_skeleton_prose(tree, lab, brief=brief, flavors=flavors)


def build_keyframe_prep_prompt(brief: str, flavors: dict | None, lab: dict | None = None) -> str:
    """Build a crisp Start-Frame Prep still-image prompt (T2I/I2I) aligned with active SandTie dials & refs."""
    flavors = flavors or {}
    lab = lab or {}
    parts = []
    asp = _bg.detect_canvas_aspect(brief=brief, node_aspect=str(flavors.get("aspect") or ""))
    asp_bkt = _bg.aspect_bucket(asp)
    if asp_bkt == "9:16":
        parts.append(f"Vertical {asp} cinematic frame")
    elif asp_bkt == "1:1":
        parts.append("Square 1:1 cinematic frame")
    elif asp_bkt == "16:9":
        parts.append(f"Widescreen {asp} cinematic still")
    for key in ("style", "lens", "colour", "light", "place"):
        opts = _cat.resolve_dial_opts(key, flavors.get(key))
        if opts and opts[0].get("rule"):
            parts.append(_fin.sanitize_additive_rule(opts[0]["rule"]))
    for s_n in sorted((lab.get("subjects") or {}).keys()):
        meta = lab["subjects"][s_n]
        pics = [p for p in (lab.get("pictures") or []) if p.get("subject") == s_n]
        desc = next((p.get("desc") for p in pics if p.get("desc")), "")
        cname = meta.get("char_name") or meta.get("name") or f"Subject {s_n}"
        if desc:
            parts.append(f"{cname}: {_fin.sanitize_additive_rule(desc)}")
    ward = _cat.resolve_dial_opts("wardrobe", flavors.get("wardrobe"))
    wmode_kf = _bg.get_dial_mode(flavors, "wardrobe", "sequence")
    if ward and wmode_kf == "split" and len(ward) >= 2 and len(lab.get("subjects") or {}) >= 2:
        subj_keys = sorted((lab.get("subjects") or {}).keys())
        for idx, o in enumerate(ward):
            if idx < len(subj_keys) and o.get("rule"):
                sn = subj_keys[idx]
                meta = lab["subjects"][sn]
                cname = meta.get("char_name") or meta.get("name") or f"Subject {sn}"
                parts.append(f"{cname} wearing {_fin.sanitize_additive_rule(o['rule'])}")
    elif ward and ward[0].get("rule"):
        parts.append("wearing " + _fin.sanitize_additive_rule(ward[0]["rule"]))
    pose = _cat.resolve_dial_opts("pose", flavors.get("pose"))
    if pose and pose[0].get("rule"):
        parts.append(_fin.sanitize_additive_rule(pose[0]["rule"]))
    if brief:
        parts.append(_fin.sanitize_additive_rule(brief))
    return ". ".join(p.rstrip(".") for p in parts if p) + "."


def build_cpu_tie_block(
    brief: str,
    *,
    lab: dict,
    duration_s: float,
    flavors: dict | None = None,
    extracted_video: dict | None = None,
    tree: _st.ShotTree | None = None,
) -> dict:
    """Instant 0-LLM / 0-VRAM assembled H3 block built deterministically from active dials + wired refs."""
    flavors = flavors or {}
    mode = _std.mode_for(lab)
    if tree is None:
        topo = _bg.compute_shot_topology(
            duration_s, brief=brief, camera_id=str(flavors.get("camera") or ""),
            explicit_id=str(flavors.get("explicit") or ""), flavors=flavors,
        )
        tree = _st.build_shot_tree(
            duration_s, lab, brief=brief, flavors=flavors, extracted_video=extracted_video, topo=topo,
        )
    spans = tree.flat_spans()
    q_map = tree.q_map
    cuts = tree.flat_cuts()
    skel = build_skeleton_text(spans, q_map, cuts, lab, brief=brief, flavors=flavors, extracted_video=extracted_video, tree=tree)
    amb_opts = [o for o in _cat.resolve_dial_opts("ambience", flavors.get("ambience")) if o.get("id") not in ("none", "amb_none_na")]
    music_opts = _cat.resolve_dial_opts("music", flavors.get("music"))
    raw_music = _cat.parse_multi_ids(flavors.get("music"))
    sm_cpu = _fin.resolve_sound_mode(brief=brief, flavors=flavors)
    if _fin.is_pure_bgm_soundscape(brief=brief, flavors=flavors):
        snd = "N/A"
    elif sm_cpu == "quiet_air":
        if amb_opts:
            amb_q = ", ".join(_fin.scrub_foley_cues_in_description(_fin.sanitize_additive_rule(o.get("rule") or ""), mode="quiet_air") for o in amb_opts if o.get("rule"))
            snd = "Soft, narrowband quiet room air, " + amb_q if amb_q else "Soft, narrowband quiet indoor room air and gentle stillness."
        else:
            snd = "Soft, narrowband quiet indoor room air and gentle stillness."
    elif sm_cpu == "foley":
        snd = ", ".join(_fin.sanitize_additive_rule(o.get("rule") or "") for o in amb_opts if o.get("rule")) or "Crisp physical movement foley, soft fabric motion, grounded contact acoustics, and spatial room tone."
    else:
        snd = ", ".join(_fin.sanitize_additive_rule(o.get("rule") or "") for o in amb_opts if o.get("rule")) or "Natural quiet room tone and tactile contact foley."
    mus = "N/A" if (str(flavors.get("music") or "").strip().lower() == "none" or "none" in raw_music or not music_opts) else (", ".join(_fin.sanitize_additive_rule(o.get("rule") or "") for o in music_opts if o.get("rule")) or "N/A")

    if mode == "Ref2VA":
        has_aud = bool(lab.get("audios"))
        tag = "[reference generation + audio reference]" if has_aud else "[reference generation]"
        sub_labels = [f"<Subject {sn}>" for sn in sorted((lab.get("subjects") or {}).keys())]
        summ = f"{tag} {' and '.join(sub_labels) or 'Subject'} performs the brief ({_fin.sanitize_additive_rule(brief or 'scene action')})."
        raw_blk = f"subject_definitions:\n\n\nsummary:\n{summ}\n\nretention_analysis:\n\n\ndetailed_description:\n{skel}\n\noverall_soundscape:\n{snd}\n\nnon_diegetic_music:\n{mus}"
    else:
        raw_blk = f"integrated_multimodal_description:\n{skel}\n\noverall_soundscape:\n{snd}\n\nnon_diegetic_music:\n{mus}"

    silent = _dlg.should_suppress_dialogue(brief, flavors=flavors)
    blk = _fin.finish_block(raw_blk, mode=mode, lab=lab, duration_s=duration_s, silent=silent, brief=brief, flavors=flavors)
    out_fmt = str(flavors.get("output_format") or "h3_auto")
    formatted = _fin.format_h3_output(blk, output_format=out_fmt, duration_s=duration_s)
    errs = _std.contract_errors(blk, mode=mode, lab=lab, duration_s=duration_s) if out_fmt == "h3_auto" else []
    return {"ok": True, "stage": "cpu", "mode": mode, "block": formatted, "plan": skel, "skeleton": skel, "errors": errs, "warnings": []}


DIALOGUE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["block"],
    "properties": {
        "block": {
            "type": "string",
            "description": "Complete updated H3 prompt block with refreshed `<d>[tone] ...</d>` spoken lines and unchanged visual staging, timestamps, labels, and audio sections.",
        }
    },
}

BLOCK_WRAP_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["block"],
    "properties": {
        "block": {
            "type": "string",
            "description": "Audited, polished H3 prompt block with all checklist fixes applied.",
        }
    },
}

PLAN_WRAP_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["plan"],
    "properties": {
        "plan": {
            "type": "string",
            "description": "Storyboard beats (`[Shot N] ...` and `At MM:SS.mmm-MM:SS.mmm, ...`) with updated native `<d>...</d>` dialogue.",
        }
    },
}


def _parse_json_obj(raw: str) -> dict | None:
    obj = _vcv.parse_lenient_json_obj(raw)
    if isinstance(obj, dict):
        return obj
    try:
        obj2 = _pl._parse_obj(str(raw or ""))
        return obj2 if isinstance(obj2, dict) else None
    except Exception:
        return None


def _extract_json_field(raw: str, key: str) -> str:
    txt = str(raw or "").strip()
    obj = _parse_json_obj(txt)
    if isinstance(obj, dict):
        return str(obj.get(key) or "").strip()
    m = re.search(rf'"{re.escape(key)}"\s*:\s*"((?:\\.|[^"\\])*)"', txt, re.S)
    if m:
        try:
            return json.loads(f'"{m.group(1)}"')
        except Exception:
            return m.group(1).replace("\\n", "\n").replace('\\"', '"')
    return txt


# The summary's `[task type]` prefix as an enum the model picks (code writes the brackets).
# 12-20 Muse Glimmer: free text wrote "reference generation of <Subject 1> ..." without
# brackets in 4/20 writes, both with and without the structured camera -> contract error.
STRUCTURED_SUMMARY_TASK = True
SUMMARY_TASK_HINT = '"summary_task": ["<task enum>"], '


def summary_task_enum() -> list[str]:
    """The contract's own allowed task tags, so schema and lint can never disagree."""
    return sorted(_std._ALLOWED_TASK_TAGS)


def compose_summary(obj: dict) -> str:
    """`[task + task] sentence` from `summary_task` + `summary`; a free-text summary is
    returned as written (servers that ignore the schema)."""
    summ = str(obj.get("summary") or "").strip()
    tasks = obj.get("summary_task")
    if not isinstance(tasks, list):
        return summ
    allowed = set(_std._ALLOWED_TASK_TAGS)
    tags = list(dict.fromkeys(str(t).strip().lower() for t in tasks if str(t).strip().lower() in allowed))
    if not tags:
        return summ
    body = re.sub(r"^\s*\[[^\]]*\]\s*", "", summ)
    # the model often repeats its task in words ("reference generation of <Subject 1> ...")
    lead = "|".join(re.escape(t) for t in sorted(allowed, key=len, reverse=True))
    body = re.sub(rf"^(?:(?:{lead})(?:\s*(?:\+|and)\s*)?)+\s*(?:of|from|using|with|for|:)?\s*", "", body, flags=re.I)
    return f"[{' + '.join(tags)}] {body}".strip()


def _camtxt(text: str) -> str:
    """Prompt text naming `opening_camera` -> the structured camera fields when they are on."""
    if STRUCTURED_SUMMARY_TASK:
        text = text.replace('"summary": "..."', SUMMARY_TASK_HINT + '"summary": "..."')
        text = text.replace("concise `summary` (1–2 sentences)",
                            "`summary_task` (task type enum) + concise `summary` (1–2 sentences, no `[task]` prefix)")
    return _cs.patch_prompt_text(text) if _cs.STRUCTURED_CAMERA else text


def _ref_label_choices(lab: dict) -> list[str]:
    choices: list[str] = []
    for sn in sorted((lab.get("subjects") or {}).keys()):
        choices.append(f"<Subject {sn}>")
    for p in lab.get("pictures") or []:
        if p.get("subject") is None and not _refs.is_studio_backdrop_text(p.get("desc") or ""):
            choices.append(p["label"])
    for a in lab.get("audios") or []:
        choices.append(a["label"])
    return list(dict.fromkeys(choices))


def build_stage_schema(
    llm_stage: str,
    *,
    tree: _st.ShotTree,
    mode: str,
    lab: dict,
    brief: str = "",
    flavors: dict | None = None,
    silent: bool = False,
    target_lang: str = "English",
    time_tied: bool = True,
    plan: str = "",
) -> dict:
    """Build an OpenAI-strict JSON schema dynamically from `ShotTree`, `lab`, and active audio/speech dials."""
    flavors = flavors or {}
    plan_txt = str(plan or "").strip()
    plan_shot_count = len(re.findall(r"(?m)^\s*\[\s*Shot\s+\d+\s*\]", plan_txt)) if plan_txt else 0
    expected_shots = max(1, plan_shot_count if (llm_stage == "write" and plan_shot_count >= 1) else len(tree.shots))
    beat_counts = [max(1, len(sh.beats)) for sh in tree.shots] if tree.shots else [3]
    uniform_beats = (not plan_txt) and len(set(beat_counts)) == 1
    min_b = beat_counts[0] if uniform_beats else 1
    max_b = beat_counts[0] if uniform_beats else max(6, max(beat_counts) + 2)

    if silent:
        dlg_prop: dict = {
            "type": "string",
            "enum": [""],
            "description": "Empty string only (dialogue is suppressed).",
        }
    elif target_lang != "English":
        ex_nat = _dlg.native_sample_for(target_lang)
        ex_hint = f" e.g. '<d>[{target_lang}, soft] {ex_nat}</d>'" if ex_nat else ""
        dlg_prop = {
            "type": "string",
            "description": (
                f"Optional `<d>[{target_lang}, tone] ...</d>` spoken line written STRICTLY in native {target_lang} characters{ex_hint} "
                f"(zero English/romanized words inside `<d>`); empty string `\"\"` on wordless action beats."
            ),
        }
    else:
        dlg_prop = {
            "type": "string",
            "description": "Optional `<d>[delivery tone] Spoken line.</d>` with ASCII apostrophes on speaking beats ONLY; empty string `\"\"` on non-speaking or oral-sealed beats.",
        }

    beat_props: dict = {
        "action": {
            "type": "string",
            "description": "Affirmative physical action -> contact -> reaction (`<Subject 1> Name`, zero `<Subject N>'s`, zero spoken words).",
        },
        "spoken_dialogue": dlg_prop,
    }
    beat_req = ["action", "spoken_dialogue"]
    if plan_txt and llm_stage == "write":
        beat_props = {
            "t0": {"type": "string", "description": "Beat start `MM:SS.mmm`."},
            "t1": {"type": "string", "description": "Beat end `MM:SS.mmm`."},
            **beat_props,
        }
        beat_req = ["t0", "t1", "action", "spoken_dialogue"]

    shots_prop = {
        "type": "array",
        "minItems": expected_shots,
        "maxItems": expected_shots,
        "description": (
            f"Exactly {expected_shots} shot(s)"
            + (" matching `[Shot 1]`..`[Shot N]`." if expected_shots > 1 else " (one unbroken take, 0 cuts).")
        ),
        "items": {
            "type": "object",
            "additionalProperties": False,
            "required": (list(_cs.SHOT_REQUIRED) if _cs.STRUCTURED_CAMERA else ["shot_n", "opening_camera", "beats"]),
            "properties": {
                "shot_n": {"type": "integer", "description": "1-based shot index."},
                **(_cs.shot_properties() if _cs.STRUCTURED_CAMERA else {"opening_camera": {
                    "type": "string",
                    "description": "Opening framing, distance/angle, move/lock, set/light, & displaced garments (omit `[Shot N]` / `At MM:SS`).",
                }}),
                "beats": {
                    "type": "array",
                    "minItems": min_b,
                    "maxItems": max_b,
                    "description": "Chronological beats." if (time_tied or expected_shots > 1) else "Sequential beats.",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": beat_req,
                        "properties": beat_props,
                    },
                },
            },
        },
    }

    if llm_stage == "plan":
        return {
            "type": "object",
            "additionalProperties": False,
            "required": ["shots"],
            "properties": {"shots": shots_prop},
        }

    sm_sch = _fin.resolve_sound_mode(brief=brief, flavors=flavors)
    pure_bgm_sch = _fin.is_pure_bgm_soundscape(brief=brief, flavors=flavors)
    if pure_bgm_sch:
        soundscape_prop: dict = {
            "type": "string",
            "enum": ["N/A"],
            "description": "Literally 'N/A'.",
        }
    elif sm_sch == "quiet_air":
        soundscape_prop = {
            "type": "string",
            "description": "Comma-separated soft narrowband indoor room air (no semicolons/impacts/voices).",
        }
    else:
        soundscape_prop = {
            "type": "string",
            "description": "Comma-separated diegetic foley only (no semicolons, music, or speech).",
        }

    raw_music_sch = _cat.parse_multi_ids(flavors.get("music"))
    if str(flavors.get("music") or "").strip().lower() == "none" or "none" in raw_music_sch:
        music_prop: dict = {
            "type": "string",
            "enum": ["N/A"],
            "description": "Literally 'N/A'.",
        }
    else:
        music_prop = {
            "type": "string",
            "description": "Comma-separated music prose matching Music dial, or 'N/A' (no semicolons).",
        }

    if mode == "Ref2VA":
        ref_choices = _ref_label_choices(lab)
        ref_field: dict = (
            {"type": "string", "enum": ref_choices, "description": "Wired ref label."}
            if ref_choices
            else {"type": "string", "description": "Wired ref label (`<Subject N>`, `<Picture N>`, `<Audio N>`)."}
        )
        return {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "subject_definitions",
                *(["summary_task"] if STRUCTURED_SUMMARY_TASK else []),
                "summary",
                "retention_analysis",
                "shots",
                "overall_soundscape",
                "non_diegetic_music",
            ],
            "properties": {
                "subject_definitions": {
                    "type": "string",
                    "description": "Static `<Subject N>`, scene `<Picture N>`, & `<Audio N>` definitions (one per line, no cross-subject positions/emojis).",
                },
                **({"summary_task": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 3,
                    "description": "H3 task type(s) of this generate; code writes them as the summary's `[...]` prefix.",
                    "items": {"type": "string", "enum": summary_task_enum()},
                }, "summary": {
                    "type": "string",
                    "description": "One concise sentence using `<Subject N>` / `<Picture N>`, WITHOUT a `[task]` prefix.",
                }} if STRUCTURED_SUMMARY_TASK else {"summary": {
                    "type": "string",
                    "description": "One concise `[reference generation ...]` sentence using `<Subject N>` / `<Picture N>`.",
                }}),
                "retention_analysis": {
                    "type": "array",
                    "minItems": max(1, len(ref_choices)) if ref_choices else 1,
                    "description": "One entry per wired ref.",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["ref", "state", "note"],
                        "properties": {
                            "ref": ref_field,
                            "state": {
                                "type": "string",
                                "enum": ["fully_preserved", "partially_preserved", "timbre_reference"],
                                "description": "Retention level.",
                            },
                            "note": {"type": "string", "description": "Identity, hair, & outfit state (no emojis)."},
                        },
                    },
                },
                "shots": shots_prop,
                "overall_soundscape": soundscape_prop,
                "non_diegetic_music": music_prop,
            },
        }

    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["shots", "overall_soundscape", "non_diegetic_music"],
        "properties": {
            "shots": shots_prop,
            "overall_soundscape": soundscape_prop,
            "non_diegetic_music": music_prop,
        },
    }


def _format_structured_dialogue(
    raw_dlg: str,
    *,
    lab: dict,
    silent: bool,
    target_lang: str,
    flavors: dict | None = None,
) -> str:
    d_txt = str(raw_dlg or "").strip()
    if silent or not d_txt:
        return ""
    subs = sorted((lab.get("subjects") or {}).keys())
    if subs:
        sn = subs[0]
        s_meta = (lab.get("subjects") or {}).get(sn) or {}
        cname = s_meta.get("char_name") or s_meta.get("name") or ""
        speaker = f"<Subject {sn}> {cname}".strip() if cname else f"<Subject {sn}>"
    else:
        speaker = "The lead character"
    audios = lab.get("audios") or []
    au_ref = f" using {audios[0]['label']}" if audios else ""

    if "(DIALOGUE)" in d_txt and "<d>" in d_txt.lower():
        return " " + d_txt
    if "<d>" in d_txt.lower():
        return f" (DIALOGUE) {speaker} (S1) speaks{au_ref}: {d_txt}"
    flavors = flavors or {}
    talk_opts = _cat.resolve_dial_opts("talkstyle", flavors.get("talkstyle"))
    tone_tag = _clean_ui_label(talk_opts[0]["label"]).split("(")[0].strip().lower() if talk_opts else "natural tone"
    return f" (DIALOGUE) {speaker} (S1) speaks{au_ref}: <d>[{target_lang}, {tone_tag}] {d_txt}</d>"


def _coerce_shots_list(shots_val) -> list:
    if isinstance(shots_val, list):
        return shots_val
    if isinstance(shots_val, dict):
        def _shot_sort_key(kv):
            k = str(kv[0])
            m = re.search(r"(\d+)", k)
            return (0, int(m.group(1)), k) if m else (1, 0, k)
        return [v for _, v in sorted(shots_val.items(), key=_shot_sort_key)]
    return []


def _format_string_shot(raw_shot: str, s_idx: int, t0_s: float) -> str:
    txt = str(raw_shot or "").strip()
    if not txt:
        return ""
    # Strip any accidental leading [Shot N] header so we normalize cleanly
    txt_no_hdr = re.sub(r"^\[\s*Shot\s+\d+\s*\]\s*", "", txt, flags=re.I).strip()
    if s_idx == 0:
        txt_no_hdr = re.sub(r"^At\s+00:00(?:\.000)?\s*,\s*", "", txt_no_hdr, flags=re.I).strip()
        return f"[Shot 1] {txt_no_hdr}"
    if re.match(r"^At\s+\d+:\d+(?:\.\d+)?\b", txt_no_hdr, re.I):
        return f"[Shot {s_idx + 1}] {txt_no_hdr}"
    m_ts = re.search(r"\bAt\s+(\d+:\d+(?:\.\d+)?)\b", txt_no_hdr, re.I)
    use_ts = m_ts.group(1) if m_ts else _bg.stamp(t0_s)
    return f"[Shot {s_idx + 1}] At {use_ts}, {txt_no_hdr}"


def _render_structured_shots(
    shots_raw,
    *,
    tree: _st.ShotTree,
    lab: dict,
    duration_s: float,
    silent: bool,
    target_lang: str,
    flavors: dict | None,
    time_tied: bool,
) -> str:
    lines: list[str] = []
    shots_seq = _coerce_shots_list(shots_raw)
    shots_clean = [sh for sh in shots_seq if isinstance(sh, dict) or (isinstance(sh, str) and sh.strip())]
    if not shots_clean:
        return ""

    # Compute shot boundaries if counts differ from ShotTree
    n_s = len(shots_clean)
    if n_s == len(tree.shots):
        shot_windows = [(sh.t0, sh.t1, sh.beats) for sh in tree.shots]
    else:
        raw_sp = _bg._allocate_weighted_spans(0.0, float(duration_s or 10.0), [1.0] * n_s)
        shot_windows = [(a, b, []) for a, b in raw_sp]

    for s_idx, sh_obj in enumerate(shots_clean):
        t0_s, t1_s, tree_beats = shot_windows[s_idx]
        if isinstance(sh_obj, str):
            norm_sh = _format_string_shot(sh_obj, s_idx, t0_s)
            if norm_sh:
                lines.append(norm_sh)
            continue

        if _cs.has_structured(sh_obj):
            cam = _cs.render_opening_camera(sh_obj)
        else:
            cam = str(sh_obj.get("opening_camera") or sh_obj.get("camera") or "").strip()
        cam = re.sub(r"^\[\s*Shot\s+\d+\s*\](?:\s*At\s+\d+:\d+(?:\.\d+)?\s*,?)?\s*", "", cam, flags=re.I).strip() or "framed cleanly inside the scene"
        beats_raw = [b for b in (sh_obj.get("beats") or []) if isinstance(b, dict) and str(b.get("action") or "").strip()]
        shot_t0_str = _bg.stamp(t0_s)
        if s_idx > 0 and beats_raw:
            b0_t0 = str(beats_raw[0].get("t0") or "").strip()
            if re.fullmatch(r"\d+:\d+(?:\.\d+)?", b0_t0):
                shot_t0_str = b0_t0
        if s_idx == 0:
            lines.append(f"[Shot 1] {cam}")
        else:
            lines.append(f"[Shot {s_idx + 1}] At {shot_t0_str}, {cam}")

        if not beats_raw:
            raw_body = str(sh_obj.get("body") or sh_obj.get("description") or sh_obj.get("text") or "").strip()
            if raw_body:
                lines.append(raw_body)
            continue

        if not time_tied and n_s == 1:
            prose_parts = []
            for b_obj in beats_raw:
                act = str(b_obj.get("action") or "").strip().rstrip(".")
                dlg = _format_structured_dialogue(b_obj.get("spoken_dialogue") or "", lab=lab, silent=silent, target_lang=target_lang, flavors=flavors)
                if act:
                    prose_parts.append(f"{act}.{dlg}")
            if prose_parts:
                lines.append("")
                lines.append(" ".join(prose_parts))
            continue

        if len(beats_raw) == len(tree_beats):
            b_spans = [(mb.t0, mb.t1) for mb in tree_beats]
        else:
            b_spans = _bg._allocate_weighted_spans(t0_s, t1_s, [1.0] * len(beats_raw))

        for b_i, b_obj in enumerate(beats_raw):
            bt0_raw = str(b_obj.get("t0") or "").strip()
            bt1_raw = str(b_obj.get("t1") or "").strip()
            if re.fullmatch(r"\d+:\d+(?:\.\d+)?", bt0_raw) and re.fullmatch(r"\d+:\d+(?:\.\d+)?", bt1_raw):
                ts_a, ts_b = bt0_raw, bt1_raw
            else:
                ts_a, ts_b = _bg.stamp(b_spans[b_i][0]), _bg.stamp(b_spans[b_i][1])
            act = str(b_obj.get("action") or "").strip()
            act = re.sub(r"^At\s+\d+:\d+(?:\.\d+)?(?:\s*[-–—]\s*\d+:\d+(?:\.\d+)?)?\s*,\s*", "", act, flags=re.I).strip().rstrip(".")
            dlg = _format_structured_dialogue(b_obj.get("spoken_dialogue") or "", lab=lab, silent=silent, target_lang=target_lang, flavors=flavors)
            if act:
                lines.append(f"At {ts_a}-{ts_b}, {act}.{dlg}")

    return "\n".join(lines).strip()


def assemble_structured_or_text(
    raw_out: str,
    *,
    llm_stage: str,
    mode: str,
    lab: dict,
    tree: _st.ShotTree,
    duration_s: float,
    silent: bool,
    target_lang: str,
    flavors: dict | None = None,
    time_tied: bool = True,
) -> str:
    """Assemble decomposed structured schema JSON (`shots` + sections) or extract legacy `block` / `plan`."""
    obj = _parse_json_obj(raw_out)
    if isinstance(obj, dict):
        desc_body = ""
        if obj.get("shots"):
            desc_body = _render_structured_shots(
                obj["shots"],
                tree=tree,
                lab=lab,
                duration_s=duration_s,
                silent=silent,
                target_lang=target_lang,
                flavors=flavors,
                time_tied=time_tied,
            )
        elif any(re.fullmatch(r"shot_?\d+", str(k), re.I) for k in obj.keys()):
            shot_dict = {k: v for k, v in obj.items() if re.fullmatch(r"shot_?\d+", str(k), re.I)}
            desc_body = _render_structured_shots(
                shot_dict,
                tree=tree,
                lab=lab,
                duration_s=duration_s,
                silent=silent,
                target_lang=target_lang,
                flavors=flavors,
                time_tied=time_tied,
            )
        elif llm_stage != "plan":
            raw_desc = obj.get("detailed_description") or obj.get("integrated_multimodal_description")
            if isinstance(raw_desc, str) and raw_desc.strip():
                desc_body = raw_desc.strip()

        if desc_body:
            if llm_stage == "plan":
                return desc_body
            snd = str(obj.get("overall_soundscape") or "Natural quiet room tone.").strip()
            mus = str(obj.get("non_diegetic_music") or "N/A").strip()
            if mode == "Ref2VA":
                sdefs = str(obj.get("subject_definitions") or "").strip()
                summ = compose_summary(obj)
                ret_raw = obj.get("retention_analysis")
                if isinstance(ret_raw, list):
                    ret_lines = []
                    for item in ret_raw:
                        if not isinstance(item, dict) or not item.get("ref"):
                            continue
                        r_lbl = str(item["ref"]).strip()
                        r_st = str(item.get("state") or "fully_preserved").strip()
                        r_nt = str(item.get("note") or "").strip()
                        ret_lines.append(f"{r_lbl}: {r_st}" + (f" - {r_nt}" if r_nt else ""))
                    ret = "\n".join(ret_lines).strip()
                else:
                    ret = str(ret_raw or "").strip()
                return (
                    f"subject_definitions:\n{sdefs}\n\n"
                    f"summary:\n{summ}\n\n"
                    f"retention_analysis:\n{ret}\n\n"
                    f"detailed_description:\n{desc_body}\n\n"
                    f"overall_soundscape:\n{snd}\n\n"
                    f"non_diegetic_music:\n{mus}"
                )
            return (
                f"integrated_multimodal_description:\n{desc_body}\n\n"
                f"overall_soundscape:\n{snd}\n\n"
                f"non_diegetic_music:\n{mus}"
            )
        fallback_key = "plan" if llm_stage == "plan" else "block"
        if obj.get(fallback_key):
            return str(obj[fallback_key]).strip()
    return _extract_json_field(raw_out, "plan" if llm_stage == "plan" else "block")


async def run_sandtie_write(
    stage: str,
    brief: str,
    *,
    complete_fn,
    ref_plan: str = "",
    duration_s: float = 10.0,
    images: list | None = None,
    start_image: str | None = None,
    start_image_path: str = "",
    plan: str = "",
    voice_files: tuple | list = (),
    flavors: dict | None = None,
    extracted_video: dict | None = None,
    prev_hop_context: str = "",
    resolve_file_fn=None,
    structured_schema: bool | None = None,
) -> dict:
    flavors = dict(flavors or {})
    brief = _refs.clean_user_brief(brief)
    try:
        lab = _refs.sandtie_labels(ref_plan, voice_files=voice_files)
    except Exception as exc:
        return {"ok": False, "stage": stage, "errors": [f"ref_plan parse failed: {exc}"]}

    mode = _std.mode_for(lab)
    out_fmt = str(flavors.get("output_format") or "h3_auto")
    eye_scan = bool(flavors.get("eye_scan", flavors.get("vision_scan", True)))
    ward_opts_init = _cat.resolve_dial_opts("wardrobe", flavors.get("wardrobe"))
    ward_opt = ward_opts_init[0] if ward_opts_init else None
    char_opts_init = _cat.resolve_dial_opts("character", flavors.get("character"))

    if stage not in ("skeleton", "cpu") and eye_scan and complete_fn is not None and (resolve_file_fn or any(p.get("source") == "refmod" for p in (lab.get("pictures") or []))):
        from . import vision_cv as _vcv
        rm_mod = _refs._refmod_module()
        for p in lab.get("pictures") or []:
            if not p.get("file"):
                continue
            exp_ret = str(p.get("explicit_retention") or "").strip().lower()
            raw_d = str(p.get("raw_desc") or "").strip().lower()
            role = "subject" if p.get("subject") is not None else ("prop" if exp_ret == "prop" or raw_d.startswith("prop:") else ("place" if raw_d.startswith(("set:", "place:", "room:")) and not flavors.get("place") else ("subject" if _refs.is_likely_person_ref(p, brief=brief, flavors=flavors) else "auto")))
            scanned = ""
            if p.get("source") == "refmod":
                if rm_mod is not None and (not p.get("desc") or _refs.is_studio_backdrop_text(p.get("desc") or "")):
                    rm_path = rm_mod.resolve(p["file"])
                    if rm_path:
                        rm_urls = rm_mod.vision_data_urls(p["file"], max_images=4, max_side=1024)
                        if rm_urls:
                            rm_meta = rm_mod.read_meta(rm_path) or {}
                            rm_role_meta = str(rm_meta.get("role") or "").strip().lower()
                            rm_role = _vcv.canonical_caption_role(rm_role_meta if rm_role_meta in ("wardrobe", "style", "bodyshape", "pose_motion", "background", "helper") else role)
                            rm_mtime = int(os.path.getmtime(rm_path)) if os.path.isfile(rm_path) else 0
                            rm_ck = f"refscan_v6|refmod:{_refs._clean_ref_file(p['file'], 'refmod')}|{rm_mtime}|{rm_role}"
                            scanned = await _vcv.scan_reference_urls(rm_urls, rm_role, complete_fn, cache_key=rm_ck)
            elif resolve_file_fn:
                fpath = resolve_file_fn(p["file"])
                if fpath:
                    scanned = await _vcv.scan_reference_file(fpath, role, complete_fn)
            if scanned:
                if p.get("subject") is None and _refs.is_likely_person_ref(p, scanned, brief=brief, flavors=flavors):
                    ex = sorted((lab.get("subjects") or {}).keys())
                    ns = 1 if 1 not in ex else (ex[-1] + 1)
                    p["subject"] = ns
                    p["retention"] = "fully_preserved"
                    cn = _refs.extract_char_name_from_tag(p.get("tag") or "")
                    lab.setdefault("subjects", {})[ns] = {"name": cn, "char_name": cn, "box_name": "", "locked": "", "context": "", "pictures": [p["label"]], "audios": []}
                cleaned = _refs.clean_subject_scan_desc(scanned) if p.get("subject") is not None else re.sub(r"^(?:Set|Prop):\s*", "", scanned, flags=re.I).strip()
                if cleaned and (not p.get("desc") or _refs.is_studio_backdrop_text(p.get("desc") or "")):
                    p["desc"] = cleaned
                if p.get("file") and p.get("source", "image") != "refmod":
                    try:
                        _refs.upsert_ref_bank_item({
                            "file": p["file"],
                            "source": p.get("source") or "image",
                            "tag": p.get("tag") or "",
                            "role": "subject" if p.get("subject") is not None else ("prop" if role == "prop" else "place"),
                            "desc": p.get("desc") or cleaned,
                        }, user_edited=False)
                    except Exception:
                        pass

    updated_ref_plan = _refs.sync_promoted_ref_plan(ref_plan, lab)
    mode = _std.mode_for(lab)

    # Apply wardrobe override onto Subject descriptions (clean natural prose, zero UI emoji/labels!)
    if ward_opts_init and lab.get("subjects"):
        w_ids_init = _cat.parse_multi_ids(flavors.get("wardrobe"))
        wmode_init = _bg.get_dial_mode(flavors, "wardrobe", "sequence")
        all_nude = bool({"nude_both_partners", "nude_all_cast_subjects_s1_s9"} & set(w_ids_init))
        subj_keys = sorted((lab.get("subjects") or {}).keys())
        for idx, s_n in enumerate(subj_keys):
            chosen_w = None
            if wmode_init == "split" and len(ward_opts_init) >= 2:
                if idx < len(ward_opts_init):
                    chosen_w = ward_opts_init[idx]
            elif s_n == 1 or all_nude:
                chosen_w = ward_opt
            if chosen_w:
                w_rule_clean = _fin.sanitize_additive_rule(chosen_w.get("rule") or _clean_ui_label(chosen_w.get("label") or ""))
                for p in lab.get("pictures") or []:
                    if p.get("subject") == s_n and w_rule_clean:
                        base_d = str(p.get("desc") or "")
                        anc = base_d.split("Wearing ")[0].strip() if "Wearing " in base_d else base_d
                        p["desc"] = f"{anc} {w_rule_clean}".strip() if anc else w_rule_clean

    topo = _bg.compute_shot_topology(
        duration_s, brief=brief, camera_id=str(flavors.get("camera") or ""),
        explicit_id=str(flavors.get("explicit") or ""), flavors=flavors,
    )
    tree = _st.build_shot_tree(
        duration_s, lab, brief=brief, flavors=flavors, extracted_video=extracted_video, plan=plan, topo=topo,
    )
    spans = tree.flat_spans()
    q_map = tree.q_map
    cuts = tree.flat_cuts()
    skel = build_skeleton_text(spans, q_map, cuts, lab, brief=brief, flavors=flavors, extracted_video=extracted_video, plan=plan, tree=tree)
    dur_adv = _bg.duration_advisory(duration_s, flavors=flavors)
    dom_conflicts = _cat.check_domain_conflicts(flavors)

    if stage == "skeleton":
        return {"ok": True, "stage": "skeleton", "mode": mode, "skeleton": skel, "plan": skel, "errors": [], "warnings": [], "duration_advisory": dur_adv, "domain_conflicts": dom_conflicts}

    if stage == "keyframe" or out_fmt == "h3_keyframe":
        kf = build_keyframe_prep_prompt(brief, flavors, lab=lab)
        return {"ok": True, "stage": "keyframe", "mode": mode, "block": kf, "plan": skel, "skeleton": skel, "errors": [], "warnings": [], "duration_advisory": dur_adv}

    if stage == "cpu" or complete_fn is None:
        res_cpu = build_cpu_tie_block(brief, lab=lab, duration_s=duration_s, flavors=flavors, extracted_video=extracted_video, tree=tree)
        res_cpu["duration_advisory"] = dur_adv
        res_cpu["domain_conflicts"] = dom_conflicts
        if updated_ref_plan != ref_plan:
            res_cpu["updated_ref_plan"] = updated_ref_plan
        return res_cpu

    use_structured_schema = True if structured_schema is None else bool(structured_schema)

    if stage == "dialogue":
        cur_blk = str(flavors.get("current_block") or plan or "").strip()
        if not cur_blk:
            return {"ok": False, "stage": "dialogue", "errors": ["No existing prompt block to refresh dialogue inside."]}
        talk_opts = _cat.resolve_dial_opts("talkstyle", flavors.get("talkstyle"))
        acc_opts = _cat.resolve_dial_opts("accent", flavors.get("accent"))
        tgt_lang_d = _dlg.detect_target_language(brief, acc_opts[0] if acc_opts else None)
        lang_hint_d = (
            f"Target Language ({tgt_lang_d}): Write ALL spoken words inside `<d>[{tgt_lang_d}, ...] ...</d>` strictly in authentic native {tgt_lang_d} script/characters (never English or romanized romaji; sample: `{_dlg.native_sample_for(tgt_lang_d)}`).\n"
            if tgt_lang_d != "English"
            else (f"Accent/Language: {acc_opts[0].get('accent') or acc_opts[0].get('lang')}\n" if acc_opts else "")
        )
        brief_hint_d = f"User Intent (follow closely for topic, tone, and meaning): {brief}\n" if str(brief or "").strip() else ""
        dlg_prompt = (
            "Rewrite ONLY the spoken `<d>[...] ...</d>` lines inside the prompt block below so they feel fresh, character-specific, distinct from beat to beat, and free of clichés, "
            "keeping EVERY physical action, pose, hand role, timestamp, camera instruction, and label unchanged. "
            "Size each line to its timestamp beat's seconds (~2 words per second so H3 never loops short lines), and connect clauses inside `<d>` with simple commas and periods (never `...` or `—`).\n"
            + brief_hint_d
            + (f"Speech register: {talk_opts[0]['label']} ({talk_opts[0].get('words','')})\n" if talk_opts else "")
            + lang_hint_d
            + f"\nReturn JSON `{{\"block\": \"...\"}}`.\n\n{cur_blk}"
        )
        raw_d = await complete_fn(
            [{"role": "system", "content": "You refresh spoken dialogue inside MiniMax H3 prompts without altering visual staging."}, {"role": "user", "content": dlg_prompt}],
            schema=(DIALOGUE_SCHEMA if use_structured_schema else None),
            temperature=0.95,
            max_tokens=2400,
        )
        raw_d_blk = _extract_json_field(raw_d, "block")
        new_blk = _fin.finish_block(raw_d_blk, mode=mode, lab=lab, duration_s=duration_s, silent=False, brief=brief, flavors=flavors) if len(raw_d_blk.strip()) >= 20 else ""
        errs_d = _std.contract_errors(new_blk, mode=mode, lab=lab, duration_s=duration_s) if new_blk else ["Empty dialogue rewrite returned."]
        return {"ok": bool(new_blk) and len(errs_d) == 0, "stage": "dialogue", "mode": mode, "block": new_blk, "plan": new_blk, "errors": errs_d}

    # Build user turn for `plan`, `write`, or `fast`
    llm_stage = "write" if stage == "fast" else stage
    silent = _dlg.should_suppress_dialogue(brief, flavors=flavors, plan=plan)
    acc_opts_rw = _cat.resolve_dial_opts("accent", flavors.get("accent"))
    target_lang_rw = _dlg.detect_target_language(brief, acc_opts_rw[0] if acc_opts_rw else None)
    time_tied = bool(flavors.get("time_tied", flavors.get("fast_engine", True)))
    has_extracted = bool(extracted_video and extracted_video.get("beats"))
    using_extracted_skel = bool(has_extracted and not str(plan or "").strip())
    using_blueprint = bool(time_tied and not using_extracted_skel and not (llm_stage == "write" and plan))
    flavor_lines, resolved_cam = build_flavor_facts(
        brief, flavors, spans, plan=plan, lab=lab, prev_hop_context=prev_hop_context, tree=tree, using_blueprint=using_blueprint,
    )

    lines = [
        f"Stage: {llm_stage}.",
        f"Mode: {mode}{' + start image' if start_image else ''}.",
        f"Duration: {float(duration_s):.2f} seconds.",
    ]
    if mode == "Ref2VA":
        lines.append("Labels handed to the H3 model (use ONLY these):")
        lines += ["- " + ln for ln in _refs.label_lines(lab)]
    else:
        lines.append("No reference labels (T2VA).")
    if start_image:
        lines.append("Start frame attached as last image: describe [Shot 1] cleanly from it without a label.")
    if str(prev_hop_context or "").strip():
        lines.append("Previous hop context (continue cleanly at [Shot 1] start):")
        lines.append(_pl.fence(prev_hop_context, "previous_hop_end"))
    has_top_brief = bool(str(brief or "").strip())
    if has_top_brief:
        lines.append("User Intent (TOP PRIORITY — weave every action, prop, setting detail, camera ask, and dialogue topic into dials & blueprint):")
        lines.append(_pl.fence(brief, "scene_brief"))
    lines.append("Active SandTie Directives & Continuity Laws:")
    lines += ["- " + fl for fl in flavor_lines]
    if has_extracted:
        if extracted_video.get("cuts") and not str(flavors.get("camera") or "").strip():
            lines.append("- EXTRACTED CUT & CAMERA LOCK: Preserve every `[Shot N]` hard cut boundary, transition type, camera move/roll/zoom, crop scale, and subject visibility from the extracted choreography verbatim rather than smoothing cuts into one take.")
        if extracted_video.get("cast"):
            lines.append(f"- Extracted Source Cast Layout: {extracted_video['cast']}")
        if (extracted_video.get("made_of") or extracted_video.get("style")) and not _cat.resolve_dial_opts("style", flavors.get("style")):
            style_hint = " — ".join(p for p in (extracted_video.get("made_of"), extracted_video.get("style")) if p)
            lines.append(f"- Extracted Visual Medium / Style Hint (when no style dial overrides): {style_hint}")
        if extracted_video.get("music") and not _cat.resolve_dial_opts("music", flavors.get("music")):
            lines.append(f"- Extracted Clip Music Hint (use in `non_diegetic_music:` if suitable): {extracted_video['music']}")
        if extracted_video.get("room") and not _cat.resolve_dial_opts("place", flavors.get("place")) and not any(p.get("subject") is None and not _refs.is_studio_backdrop_text(p.get("desc") or "") for p in (lab.get("pictures") or [])) and not brief:
            lines.append(f"- Extracted Setting Baseline (when no place dial/plate overrides): {extracted_video['room']}")
    is_sex_rw = _dir.is_sexual(brief, str(flavors.get("explicit") or ""), str(flavors.get("wardrobe") or ""), fetish_id=str(flavors.get("fetish") or ""))
    is_combat_rw = _dir.is_combat(brief, str(flavors.get("combat") or ""), str(flavors.get("wardrobe") or ""), str(flavors.get("fx") or ""))
    combat_opts_rw = _cat.resolve_dial_opts("combat", flavors.get("combat"))
    pose_opts_rw = _cat.resolve_dial_opts("pose", flavors.get("pose"))
    exp_opts_3d = _cat.resolve_dial_opts("explicit", flavors.get("explicit"))
    is_nonfight_rw = _is_nonfight_action_only(combat_opts_rw, brief=brief)
    is_dance_rw = bool(
        any(str(o.get("id") or "").startswith("dance_") or "dance" in str(o.get("group") or "").lower() for o in pose_opts_rw)
        or re.search(r"(?:^|[\s_-])(?:kpop|choreo|danc(?:e|ing|er))(?:$|[\s_-])", f"{flavors.get('pose') or ''} {brief or ''}", re.I)
    )
    is_duo_rw = len((lab.get("subjects") or {}).keys()) >= 2
    if using_extracted_skel:
        lines.append("Extracted Reference Video Choreography (preserve EVERY `[Shot N]` cut boundary, camera framing/roll/zoom, visible subject slot, and chronological motion faithfully while binding wired cast, wardrobe, and place):")
        lines.append(_pl.fence(skel, "extracted_choreography"))
    elif llm_stage == "write" and plan:
        inv_txt = _st.render_state_invariants(tree, plan=plan)
        if inv_txt:
            lines.append("Carried State Invariants (keep these wardrobe/orientation states consistent across cuts):")
            lines.append(_pl.fence(inv_txt, "state_ledger_invariants"))
    elif time_tied:
        blueprint_txt = _st.render_llm_blueprint(tree, lab, brief=brief, flavors=flavors, include_brief=(not has_top_brief))
        lines.append("Shot-Tree & State-Ledger Blueprint (honor exact `[Shot N]` cuts, carried outfit/orientation states, and action-weighted micro-beat clocks while writing vivid kinetic prose):")
        lines.append(_pl.fence(blueprint_txt, "shot_blueprint"))
    else:
        lines.append("Single-Thought Rhythm Example (structure guide only — fill with your active brief, cast, and dials):")
        lines.append(_pl.fence(_genre_micro_example(sex_scene=is_sex_rw, combat_scene=is_combat_rw, has_dance=is_dance_rw, mode=mode, duo=is_duo_rw, has_combat_preset=bool(combat_opts_rw), nonfight_action=is_nonfight_rw), "rhythm_example"))
        inv_txt = _st.render_state_invariants(tree)
        if inv_txt:
            lines.append("Carried State Invariants (honor cut count, cast axes, and active outfit states without forcing rigid timestamps):")
            lines.append(_pl.fence(inv_txt, "state_ledger_invariants"))
    if not has_top_brief:
        eff_brief = (str(extracted_video.get("summary") or "").strip() if has_extracted else "") or "Perform the staged scene cleanly."
        lines.append("Scene Brief:")
        lines.append(_pl.fence(eff_brief, "scene_brief"))
    if llm_stage == "write" and plan:
        lines.append("Approved Storyboard (expand cleanly into full H3 prompt):")
        lines.append(_pl.fence(plan, "approved_plan"))

    if use_structured_schema:
        stage_schema = build_stage_schema(
            llm_stage,
            tree=tree,
            mode=mode,
            lab=lab,
            brief=brief,
            flavors=flavors,
            silent=silent,
            target_lang=target_lang_rw,
            time_tied=time_tied,
            plan=plan,
        )
        if llm_stage == "plan":
            shape_hint = '{"shots": [{"shot_n": 1, "opening_camera": "...", "beats": [{"action": "...", "spoken_dialogue": ""}]}]}'
        elif mode == "Ref2VA":
            shape_hint = (
                '{"subject_definitions": "...", "summary": "...", '
                '"retention_analysis": [{"ref": "<Subject 1>", "state": "fully_preserved", "note": "..."}], '
                '"shots": [{"shot_n": 1, "opening_camera": "...", "beats": [{"action": "...", "spoken_dialogue": ""}]}], '
                '"overall_soundscape": "...", "non_diegetic_music": "..."}'
            )
        else:
            shape_hint = (
                '{"shots": [{"shot_n": 1, "opening_camera": "...", "beats": [{"action": "...", "spoken_dialogue": ""}]}], '
                '"overall_soundscape": "...", "non_diegetic_music": "..."}'
            )
        lines.append(f"Return ONLY valid JSON matching this schema shape: {_camtxt(shape_hint)}")
    else:
        stage_schema = None
        if llm_stage == "plan":
            lines.append(
                'Return ONLY valid JSON: {"plan": "<clean storyboard lines starting with [Shot 1] ... and At MM:SS.mmm-MM:SS.mmm, ...>"}'
            )
        elif mode == "Ref2VA":
            lines.append(
                'Return ONLY valid JSON: {"block": "<complete H3 Ref2VA prompt starting directly with subject_definitions: and ending with overall_soundscape: and non_diegetic_music:>"}'
            )
        else:
            lines.append(
                'Return ONLY valid JSON: {"block": "<complete H3 T2VA prompt starting directly with integrated_multimodal_description: and ending with overall_soundscape: and non_diegetic_music:>"}'
            )

    user_content: object = "\n".join(lines)
    if images or start_image:
        pic_by_tag = {str(p.get("tag") or "").lstrip("@"): p for p in (lab.get("pictures") or []) if p.get("tag")}
        parts: list[dict] = [{"type": "text", "text": str(user_content)}]
        for im in images or []:
            if isinstance(im, dict) and im.get("data_url"):
                im_tag = str(im.get("tag") or "").lstrip("@")
                p_meta = pic_by_tag.get(im_tag)
                if p_meta:
                    who_lbl = f" (<Subject {p_meta['subject']}>)" if p_meta.get("subject") is not None else ""
                    cap = f"{p_meta['label']} (@{im_tag}){who_lbl}:"
                elif im.get("caption"):
                    cap = str(im["caption"]).strip()
                elif im_tag:
                    cap = f"@{im_tag}:"
                else:
                    cap = ""
                if cap:
                    parts.append({"type": "text", "text": cap})
                parts.append({"type": "image_url", "image_url": {"url": im["data_url"]}})
        if start_image:
            parts.append({"type": "text", "text": "Start image (Frame 0, no @tag):"})
            parts.append({"type": "image_url", "image_url": {"url": start_image}})
        user_content = parts

    sys_prompt_rw = build_system_prompt(
        llm_stage=llm_stage,
        mode=mode,
        is_sex=is_sex_rw,
        is_combat=is_combat_rw,
        has_brief=has_top_brief,
        need_3d_geom=_needs_3d_geom_expansion(brief, [exp_opts_3d, combat_opts_rw, pose_opts_rw], is_sex_rw),
        use_structured_schema=use_structured_schema,
        target_lang=target_lang_rw,
        silent=silent,
    )
    raw_out = await complete_fn(
        [
            {"role": "system", "content": sys_prompt_rw},
            {"role": "user", "content": user_content},
        ],
        schema=stage_schema,
        temperature=0.65,
        max_tokens=2800,
    )

    if llm_stage == "plan":
        raw_plan = assemble_structured_or_text(
            raw_out,
            llm_stage="plan",
            mode=mode,
            lab=lab,
            tree=tree,
            duration_s=duration_s,
            silent=silent,
            target_lang=target_lang_rw,
            flavors=flavors,
            time_tied=time_tied,
        )
        cleaned_plan = _fin.clean_plan_output(raw_plan, duration_s=duration_s, silent=silent)
        if cleaned_plan and not silent and target_lang_rw != "English" and _dlg.language_script_missing(cleaned_plan, target_lang_rw):
            try:
                fix_plan_msg = (
                    f"Language is set to {target_lang_rw}, yet `<d>...</d>` dialogue in your storyboard used English/romanization. "
                    f"Translate EVERY spoken line inside `<d>[{target_lang_rw}, ...] ...</d>` into natural native {target_lang_rw} script/characters "
                    f"(sample: `{_dlg.native_sample_for(target_lang_rw)}`), keeping timestamps and action descriptions intact.\n"
                    f"Return JSON `{{\"plan\": \"...\"}}`.\n\n{cleaned_plan}"
                )
                raw_p_fix = await complete_fn(
                    [
                        {"role": "system", "content": "You translate spoken `<d>...</d>` lines inside MiniMax H3 storyboards into native script without altering visual staging."},
                        {"role": "user", "content": fix_plan_msg},
                    ],
                    schema=(PLAN_WRAP_SCHEMA if use_structured_schema else None),
                    temperature=0.45,
                    max_tokens=2400,
                )
                cand_plan = _fin.clean_plan_output(_extract_json_field(raw_p_fix, "plan"), duration_s=duration_s, silent=silent)
                if cand_plan and not _dlg.language_script_missing(cand_plan, target_lang_rw):
                    cleaned_plan = cand_plan
            except Exception:
                pass
        return {
            "ok": bool(cleaned_plan), "stage": "plan", "mode": mode,
            "plan": cleaned_plan, "skeleton": skel, "errors": [] if cleaned_plan else ["Empty storyboard returned."],
            "warnings": [], "duration_advisory": dur_adv, "domain_conflicts": dom_conflicts,
            **({"updated_ref_plan": updated_ref_plan} if updated_ref_plan != ref_plan else {}),
        }

    raw_blk = assemble_structured_or_text(
        raw_out,
        llm_stage="write",
        mode=mode,
        lab=lab,
        tree=tree,
        duration_s=duration_s,
        silent=silent,
        target_lang=target_lang_rw,
        flavors=flavors,
        time_tied=time_tied,
    )
    blk = _fin.finish_block(raw_blk, mode=mode, lab=lab, duration_s=duration_s, silent=silent, brief=brief, flavors=flavors)

    # Optional Pass-2 Double-Knot refinement (also triggers automatically on contract defects or non-English <d> script repair!)
    double_knot = bool(flavors.get("double_knot", flavors.get("pass2_refine", True)))
    need_lang_repair = bool(blk and not silent and target_lang_rw != "English" and _dlg.language_script_missing(blk, target_lang_rw))
    pass1_errs = _std.contract_errors(blk, mode=mode, lab=lab, duration_s=duration_s) if blk else []
    if (double_knot or need_lang_repair or pass1_errs) and blk:
        anal_sc = _dir.is_anal(brief, explicit_id=str(flavors.get("explicit") or ""), plan=plan)
        rear_sc = _dir.is_rear_facing(brief, str(flavors.get("explicit") or ""), plan=plan, camera_id=resolved_cam)
        os_sc = _dir.is_over_shoulder(brief, explicit_id=str(flavors.get("explicit") or ""), camera_id=resolved_cam, plan=plan)
        mo_sc = _dir.is_mouth_occupied(brief, explicit_id=str(flavors.get("explicit") or ""), plan=plan)
        pov_v = _dir.resolve_pov_mode(brief, flavors=flavors, plan=plan)
        checklist = _fin.build_pass2_audit_checklist(
            brief, flavors, lab,
            is_pov=pov_v in ("male", "female", "on"), pov_val=pov_v,
            rear_scene=rear_sc, over_shoulder=os_sc, mouth_occupied=mo_sc,
            anal_scene=anal_sc, no_dialogue=silent, flavor_lines=flavor_lines, plan=plan,
            prev_hop_context=prev_hop_context, tree=tree,
        )
        if pass1_errs:
            checklist = [f"CONTRACT REPAIR: Fix `{pe}` cleanly in Pass 2." for pe in pass1_errs[:4]] + checklist
        if len(blk) > 5200:
            checklist.append(f"LENGTH BUDGET: Pass-1 draft is {len(blk)} chars; trim redundant room props and repeated `[Shot 1]` subject bios down under 5,800 chars (never above 6,800) while preserving every shot, timestamp beat, clothing state, and spatial anchor.")
        _is_stacked_scene_p2 = bool(tree and ("TWO SEPARATE BODIES IN DEPTH" in str((tree.initial_state or {}).get("axis") or "") or "depth-stacked" in str((tree.initial_state or {}).get("axis") or "")))
        if not _is_stacked_scene_p2 and len(lab.get("subjects") or {}) >= 2 and re.search(r"\b(?:stands?|standing|kneels?|kneeling)\s+(?:directly\s+|closely\s+)?(?:above|ahead)\b", blk, re.I):
            checklist.append("SPATIAL AXIS FIX: Replace ambiguous `stands above` / `kneels ahead` with explicit `screen-left` / `screen-right` floor or surface placement.")
        _desc_p2 = _std._field(blk, "detailed_description:" if mode == "Ref2VA" else "integrated_multimodal_description:") or blk
        _urgent_p2: list[str] = []
        if re.search(r"\b(?:ropes?|spurts?|shoots?|erupts?|cumshot|thick white cum|streams? of cum)\b|\bfacial(?!\s+(?:features?|identity|structure|bone|expression|likeness))\b", _desc_p2, re.I) and re.search(r"(?<!strapon )(?<!silicone )\b(?:cock|penis|shaft|glans)\b", _desc_p2, re.I):
            _owner_rx = r"(?:(?:his|my)(?:\s+own)?|(?:the\s+)?(?:man|partner|guy)'?s|(?:<Subject \d+>(?:\s+[A-Z][a-z]+)?|[A-Z][a-z]+)'?s)"
            _has_orig = re.search(rf"\bfrom\s+(?:the\s+)?(?:swollen\s+)?(?:tip|glans)\s+of\s+{_owner_rx}\s+(?:erect\s+)?(?:cock|penis|shaft)\b|\bfrom\s+{_owner_rx}\s+(?:erect\s+)?(?:cock|penis)\b", _desc_p2, re.I)
            _ambig_tip = re.search(rf"\bfrom\s+(?:the\s+)?swollen\s+tip(?!\s+of\s+{_owner_rx}\s+(?:erect\s+)?(?:cock|penis|shaft))\b", _desc_p2, re.I)
            if not _has_orig or _ambig_tip:
                _urgent_p2.append("CRITICAL CLIMAX ORIGIN REPAIR: Anchor every external cumshot explicitly to `from the swollen tip of <Subject>'s erect cock` (or `his erect cock` / `my erect cock`) and state the exact landing target.")
        if re.search(r"\bcreampie\b|\bjackhammer(?:s|ing)?\b|(?<!eyes )\bglaz(?:e|es|ing|ed)\b|(?<!thrusting )(?<!machine )(?<!mechanical )\bpiston(?:s|ing)?\b", _desc_p2, re.I) or (re.search(r"(?:grips?|wraps?|clenches?|pumps?|strokes?)[^.!?\n]{0,35}\bfist\b[^.!?\n]{0,35}\b(?:shaft|cock|penis|base|glans|tip)\b|\bfist\b[^.!?\n]{0,40}\b(?:shaft|cock|penis|base|glans|tip|pumping|stroking)\b", _desc_p2, re.I) and "countdown" not in str(flavors.get("explicit") or "")):
            _urgent_p2.append("CRITICAL LITERALISM REPAIR: Replace any `creampie`, `glaze`, `jackhammer`, `piston`, or shaft-`fist` phrasing with literal anatomical prose (`hand, palm, and fingers wrapped around the shaft`, `rapid pelvic thrusts`, `thick white cum pooling/dripping`).")
        if re.search(r"\bfrom\s+both\b|\bfrom\s+their\b|\beach\s+man'?s\b|\bsimultaneously\s+from\s+(?:both|their|all|two|three|four)\b|\btheir\s+(?:cocks|tips|shafts|erect)\b", _desc_p2, re.I):
            _urgent_p2.append("CRITICAL INDIVIDUAL PERFORMER REPAIR: Split every grouped action or climax (`from both`, `from their`, `their erect cocks`, `each man's`) into separate per-performer sentences naming each subject's own shaft, hand, and landing target.")
        if _urgent_p2:
            checklist = _urgent_p2 + checklist
        if checklist:
            p2_user = "Audit Checklist:\n" + "\n".join(f"- {c}" for c in checklist) + "\n\nPass-1 Draft:\n" + blk
            try:
                raw_p2 = await complete_fn(
                    [
                        {"role": "system", "content": _fin.PASS2_REFINE_SYSTEM_PROMPT},
                        {"role": "user", "content": p2_user},
                    ],
                    schema=(BLOCK_WRAP_SCHEMA if use_structured_schema else None),
                    temperature=0.45,
                    max_tokens=2800,
                )
                refined = assemble_structured_or_text(
                    raw_p2,
                    llm_stage="write",
                    mode=mode,
                    lab=lab,
                    tree=tree,
                    duration_s=duration_s,
                    silent=silent,
                    target_lang=target_lang_rw,
                    flavors=flavors,
                    time_tied=time_tied,
                )
                if refined and len(refined) > 80:
                    cand_blk = _fin.finish_block(refined, mode=mode, lab=lab, duration_s=duration_s, silent=silent, brief=brief, flavors=flavors)
                    if len(_std.contract_errors(cand_blk, mode=mode, lab=lab, duration_s=duration_s)) <= len(pass1_errs):
                        blk = cand_blk
            except Exception:
                pass

    blk = re.sub(r"<Subject\s+Subject\s+(\d+)>", r"<Subject \1>", blk)
    blk = re.sub(r"\bfist-on-shaft\b", "hand-on-shaft", blk, flags=re.I)
    blk = re.sub(r"\bfist(\s+(?:grip|wrapped|around|stroking|in\s+firm[^.!?\n]{0,20}strokes?)\s+(?:at|around|on|along)\s+(?:the\s+)?(?:shaft|cock|penis|base))", r"hand\1", blk, flags=re.I)
    blk = re.sub(r"\bcreampie\b", "internal cumshot", blk, flags=re.I)
    if len(lab.get("subjects") or {}) <= 2:
        _is_pov_tip = bool(_dir.resolve_pov_mode(brief, flavors=flavors, plan=plan) in ("male", "female", "on") or "pov" in str(flavors.get("explicit") or "").lower())
        if re.search(r"\bmy\s+(?:erect\s+)?(?:cock|penis|shaft)\b", blk, re.I) or (_is_pov_tip and not re.search(r"\bhis\s+(?:erect\s+)?(?:cock|penis|shaft)\b", blk, re.I)):
            blk = re.sub(r"\bfrom\s+the\s+swollen\s+tip(?:\s+of\s+the\s+(?:erect\s+)?(?:cock|penis|shaft))?(?!\s+of\b)", "from the swollen tip of my erect cock", blk, flags=re.I)
        elif re.search(r"\bhis\s+(?:erect\s+)?(?:cock|penis|shaft)\b|\bthe\s+(?:erect\s+)?(?:cock|penis|shaft)\b", blk, re.I):
            blk = re.sub(r"\bfrom\s+the\s+swollen\s+tip(?:\s+of\s+the\s+(?:erect\s+)?(?:cock|penis|shaft))?(?!\s+of\b)", "from the swollen tip of his erect cock", blk, flags=re.I)

    if len(blk) > 6800 and complete_fn is not None:
        for _t_target in (5800, 5400):
            if len(blk) <= 6800:
                break
            try:
                _pre_errs = len(_std.contract_errors(blk, mode=mode, lab=lab, duration_s=duration_s))
                _t_res = await tighten_block(
                    current_block=blk,
                    target_chars=_t_target,
                    complete_fn=complete_fn,
                    ref_plan=updated_ref_plan,
                    voice_files=voice_files,
                    duration_s=duration_s,
                    flavors=flavors,
                )
                _t_cand = str(_t_res.get("block") or "").strip()
                if 400 <= len(_t_cand) < len(blk) and len(_t_res.get("errors") or []) <= _pre_errs:
                    blk = _t_cand
            except Exception:
                break

    if len(blk) > _fin.MAX_H3_CHARS:
        blk = _fin.deterministic_cap_block(blk, max_chars=_fin.MAX_H3_CHARS, mode=mode, lab=lab, duration_s=duration_s)

    errs = _std.contract_errors(blk, mode=mode, lab=lab, duration_s=duration_s)
    warnings: list[str] = []
    if len(blk) > _fin.MAX_H3_CHARS:
        warnings.append(f"Prompt is {len(blk)} chars (above H3's 7,000-char limit) — consider tightening beats.")
    if dur_adv:
        warnings.append(dur_adv["reason"])
    if dom_conflicts:
        a_lbl = dom_conflicts[0]["a"][3]
        b_lbl = dom_conflicts[0]["b"][3]
        warnings.append(f"Domain mismatch smoothed: {a_lbl} ({dom_conflicts[0]['a'][2]}) vs {b_lbl} ({dom_conflicts[0]['b'][2]}).")

    desc_fld = "detailed_description:" if mode == "Ref2VA" else "integrated_multimodal_description:"
    desc_val = _std._field(blk, desc_fld) or ""
    if time_tied:
        out_plan = "\n".join(ln.strip() for ln in desc_val.splitlines() if re.match(r"^(?:\[Shot\s+\d+\]|At\s+\d{2}:\d{2}\.\d{3})", ln.strip())).strip() or skel
    else:
        out_plan = desc_val.strip() or skel
    formatted = _fin.format_h3_output(blk, output_format=out_fmt, duration_s=duration_s)

    return {
        "ok": len(errs) == 0,
        "stage": stage,
        "mode": mode,
        "block": formatted,
        "plan": out_plan,
        "skeleton": skel,
        "errors": errs,
        "warnings": warnings,
        "duration_advisory": dur_adv,
        "domain_conflicts": dom_conflicts,
        **({"updated_ref_plan": updated_ref_plan} if updated_ref_plan != ref_plan else {}),
    }


TWEAK_DESC_SCHEMA = {
    "type": "object",
    "properties": {
        "description": {"type": "string"},
    },
    "required": ["description"],
}


async def tweak_shot_in_block(
    *,
    current_block: str,
    target_label: str,
    instruction: str,
    complete_fn,
    ref_plan: str = "",
    voice_files: tuple | list = (),
    duration_s: float = 10.0,
    flavors: dict | None = None,
) -> dict:
    """Surgically rewrite only the targeted [Shot N] or beat inside an existing H3 block."""
    flavors = dict(flavors or {})
    blk = str(current_block or "").strip()
    if not blk:
        return {"ok": False, "error": "No prompt in Prompt Block to tweak."}
    instr = str(instruction or "").strip()
    if not instr:
        return {"ok": False, "error": "Enter a tweak instruction first."}

    try:
        lab = _refs.sandtie_labels(ref_plan, voice_files=voice_files)
    except Exception:
        lab = {"subjects": {}, "pictures": [], "audios": []}
    mode = _std.mode_for(lab)
    desc_fld = "detailed_description:" if mode == "Ref2VA" else "integrated_multimodal_description:"
    desc_body = (_std._field(blk, desc_fld) or "").strip()
    if not desc_body:
        alt_fld = "integrated_multimodal_description:" if desc_fld == "detailed_description:" else "detailed_description:"
        alt_body = (_std._field(blk, alt_fld) or "").strip()
        if alt_body:
            desc_fld, desc_body = alt_fld, alt_body
    mode = "Ref2VA" if desc_fld == "detailed_description:" else "T2VA"
    if not desc_body:
        return {"ok": False, "error": f"Could not find {desc_fld} in current prompt."}

    next_flds = ("overall_soundscape:", "non_diegetic_music:")
    sys_msg = (
        "You are a surgical MiniMax H3 prompt editor. Rewrite ONLY the targeted shot or beat requested by the user "
        "inside the provided description, preserving every other shot/beat, exact timestamps, `<Subject N>` tags, "
        "carried clothing/orientation state, and 100% affirmative wording outside `<d>...</d>`. "
        "Reply with ONLY valid JSON: {\"description\": \"...\"}."
    )
    usr_msg = (
        f"Target to rewrite: {target_label or 'the most relevant beat'}\n"
        f"User Tweak Instruction: {instr}\n\n"
        f"Current {desc_fld}\n{desc_body}"
    )
    raw = await complete_fn(
        [{"role": "system", "content": sys_msg}, {"role": "user", "content": usr_msg}],
        schema=TWEAK_DESC_SCHEMA,
        temperature=0.35,
        max_tokens=2600,
    )
    new_desc = _extract_json_field(raw, "description").strip()
    if not new_desc or len(new_desc) < 40:
        return {"ok": False, "error": "Model returned an empty tweaked description."}

    patched = _fin._replace_section_body(blk, desc_fld, new_desc, next_flds)
    silent = str(flavors.get("talk_mode") or "auto").lower() == "silent"
    finished = _fin.finish_block(
        patched,
        mode=mode,
        lab=lab,
        duration_s=duration_s,
        silent=silent,
        brief=instr,
        flavors=flavors,
    )
    out_fmt = str(flavors.get("output_format") or "h3_auto")
    formatted = _fin.format_h3_output(finished, output_format=out_fmt, duration_s=duration_s)
    errs = _std.contract_errors(finished, mode=mode, lab=lab, duration_s=duration_s)
    desc_val = _std._field(finished, desc_fld) or new_desc
    out_plan = "\n".join(
        ln.strip() for ln in desc_val.splitlines()
        if re.match(r"^(?:\[Shot\s+\d+\]|At\s+\d{2}:\d{2}\.\d{3})", ln.strip())
    ).strip()
    return {
        "ok": len(errs) == 0,
        "block": formatted,
        "plan": out_plan,
        "errors": errs,
    }


async def tighten_block(
    *,
    current_block: str,
    target_chars: int = 6300,
    complete_fn,
    ref_plan: str = "",
    voice_files: tuple | list = (),
    duration_s: float = 10.0,
    flavors: dict | None = None,
) -> dict:
    """Compress verbose adjectives/filler across an H3 block to fit under target_chars while keeping all shots, tags, and <d>."""
    flavors = dict(flavors or {})
    blk = str(current_block or "").strip()
    if not blk:
        return {"ok": False, "error": "No prompt in Prompt Block to tighten."}

    try:
        lab = _refs.sandtie_labels(ref_plan, voice_files=voice_files)
    except Exception:
        lab = {"subjects": {}, "pictures": [], "audios": []}
    desc_body_ref = (_std._field(blk, "detailed_description:") or "").strip()
    mode = "Ref2VA" if desc_body_ref else ("T2VA" if (_std._field(blk, "integrated_multimodal_description:") or "").strip() else _std.mode_for(lab))
    desc_fld = "detailed_description:" if mode == "Ref2VA" else "integrated_multimodal_description:"

    sys_msg = (
        f"You are a precision MiniMax H3 prompt editor. Compress the prompt below to STRICTLY under {int(target_chars)} characters "
        "(trim each verbose beat down to 1-2 crisp physical sentences and remove redundant adjectives/room filler) while keeping EVERY section header, `[Shot N]`, exact `At MM:SS.mmm` timestamp, "
        "`<Subject N>` / `<Picture N>` / `<Audio N>` tag, screen-left/right spatial anchor, `<d>...</d>` dialogue line, "
        "and 100% affirmative wording intact. Reply with ONLY valid JSON: {\"block\": \"...\"}."
    )
    raw = await complete_fn(
        [{"role": "system", "content": sys_msg}, {"role": "user", "content": blk}],
        schema=BLOCK_WRAP_SCHEMA,
        temperature=0.25,
        max_tokens=3600,
    )
    cand = _extract_json_field(raw, "block").strip()
    if not cand or len(cand) < 60:
        return {"ok": False, "error": "Model returned an empty tightened prompt."}

    silent = str(flavors.get("talk_mode") or "auto").lower() == "silent"
    finished = _fin.finish_block(cand, mode=mode, lab=lab, duration_s=duration_s, silent=silent, flavors=flavors)
    out_fmt = str(flavors.get("output_format") or "h3_auto")
    formatted = _fin.format_h3_output(finished, output_format=out_fmt, duration_s=duration_s)
    errs = _std.contract_errors(finished, mode=mode, lab=lab, duration_s=duration_s)
    desc_val = _std._field(finished, desc_fld) or ""
    out_plan = "\n".join(
        ln.strip() for ln in desc_val.splitlines()
        if re.match(r"^(?:\[Shot\s+\d+\]|At\s+\d{2}:\d{2}\.\d{3})", ln.strip())
    ).strip()
    return {
        "ok": len(errs) == 0,
        "block": formatted,
        "plan": out_plan,
        "errors": errs,
    }
