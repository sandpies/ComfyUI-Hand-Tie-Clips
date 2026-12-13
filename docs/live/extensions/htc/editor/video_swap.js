/* SWAP -- standalone one-hop identity swap from a reference clip.
 *
 * Writes `swap_script` (the complete six-field H3 contract) and `swap_refs`
 * (the plate whitelist), plus `reference_video_desc` when captioned. It never
 * writes `shot_plan` and never writes `ref_plan`, so your multi-shot chain on
 * SCRIPT and your pictures on REFERENCES stay untouched.
 *
 * One or more identities may be added in left-to-right order:
 *   1st chip -> <Subject 1> (left performer)
 *   2nd chip -> <Subject 2> (middle / right performer)
 *   ...
 *
 * Trim the clip on MEDIA. SWAP reads the same widgets (slot 1).
 * LLM settings live on WRITE.
 */
import { el, button, widgetByName } from "./widget_utils.js";
import { parseRefPlan, refPlanToJson } from "./ref_rail.js";
import { createPicker } from "./media_picker.js";
import { IMAGE_MP_STOPS, runForgeGraph, viewUrl } from "./forge_queue.js";

const SWAP_PLAN_URL = "/h3_ref_chain/swap_plan";
const SWAP_IDS_PROP = "h3_swap_identities";
const SWAP_PINS_PROP = "h3_swap_pins";
// Painted keyframe pins, [{ frame_idx, tag, file }]: kept apart from the
// identities. Putting the pin's tag into the identity list turned a one-person
// swap into a two-person swap (the painted frame became <Subject 1>).
const SWAP_PAINTED_PROP = "h3_swap_painted_pins";
const PAINTED_PIN_RE = /^swap_pin_f(\d+)$/;
const MAX_PAINTED_PINS = 6;
const SWAP_WHO_PROP = "h3_swap_who";
const SWAP_CAST_PROP = "h3_swap_cast";
const SWAP_AUDIO_PROP = "h3_swap_audio_mode";
const SWAP_SPLIT_PROP = "h3_swap_split_mode";
const SWAP_VSCALE_PROP = "h3_swap_vscale";
const SWAP_AUDIO_MODES = ["auto", "keep_clip_audio", "generate_audio", "master_audio_lock"];
const SWAP_SPLIT_MODES = ["auto", "off", "cuts", "fixed"];
const SWAP_VSCALE_MODES = ["1.0", "0.75"];

/** `script` with its `audio:` header line set to `mode` (removed for auto). Only header
 *  lines before `subject_definitions:` are touched, as the node only reads those. */
export function withAudioHeader(script, mode) {
    return withHeaderLine(script, "audio", mode && mode !== "auto" ? mode : "");
}

export function withSplitHeader(script, mode) {
    return withHeaderLine(script, "split", mode && mode !== "auto" ? mode : "");
}

export function withVscaleHeader(script, scale) {
    return withHeaderLine(script, "vscale", scale && scale !== "1.0" ? scale : "");
}

/** `script` with its `bg:` header line (CP-15): "keep"/"" removes it, else
 *  "free" or "picture @tag". */
export function withBgHeader(script, value) {
    return withHeaderLine(script, "bg", value && value !== "keep" ? value : "");
}

/** The `bg:` value for the SWAP writer's Background picker: clip -> keep,
 *  free -> free, picture + @tag -> "picture @tag" (no tag -> keep). The node
 *  masks the source by it only with its SWAP_BG_MASK lever on. */
export function bgHeaderValue(background, tag) {
    const b = String(background || "clip");
    const t = String(tag || "").replace(/^@/, "").trim();
    if (b === "free") return "free";
    if (b === "picture" && t) return `picture @${t}`;
    return "keep";
}

function withHeaderLine(script, key, value) {
    const lines = String(script || "").split("\n");
    const end = lines.findIndex((l) => /^\s*subject_definitions\s*:/i.test(l));
    const re = new RegExp(`^\\s*${key}\\s*:`, "i");
    const head = (end < 0 ? lines : lines.slice(0, end)).filter((l) => !re.test(l));
    const rest = end < 0 ? [] : lines.slice(end);
    return (value ? [`${key}: ${value}`] : []).concat(head, rest).join("\n");
}

/** `@tag=frame` tokens for the painted pins: a pin names its own picture. */
export function paintedPinsText(pins) {
    return (pins || [])
        .filter((p) => p && p.tag && Number.isFinite(Number(p.frame_idx)))
        .map((p) => `@${String(p.tag).replace(/^@/, "")}=${Math.max(0, Math.floor(Number(p.frame_idx)))}`)
        .join(", ");
}

/** Upsert a painted pin by frame (same frame replaces), sorted, at most 3. */
export function upsertPaintedPin(pins, pin) {
    const out = (pins || []).filter((p) => Number(p.frame_idx) !== Number(pin.frame_idx));
    out.push({ frame_idx: Number(pin.frame_idx), tag: pin.tag, file: pin.file });
    out.sort((a, b) => a.frame_idx - b.frame_idx);
    return out.slice(-MAX_PAINTED_PINS);
}

function commit(node, w, value) {
    if (!w) return;
    w.value = value;
    try {
        w.callback?.(value, node.graph?.canvas, node, undefined, undefined);
    } catch (err) {
        console.error(`[HandTieClips] widget callback for ${w.name} failed:`, err);
    }
    node.graph?.setDirtyCanvas?.(true, true);
}

export function createVideoSwap(node, { onWritten } = {}) {
    const root = el("details", "h3e-section h3e-writer h3e-swap");
    const sum = el("summary", null);
    sum.appendChild(el("span", "h3e-title", "SWAP"));
    const badge = el("span", "h3e-count", "");
    sum.appendChild(badge);
    root.appendChild(sum);

    const body = el("div", "h3e-writer-body");
    root.appendChild(body);

    const hint = el("div", "h3e-note h3e-note-hint");
    hint.textContent = "Viggle Remake swap & edit: automatically loads viggle_remake_swap "
        + "or viggle_remake_edit LoRA @ 1.0 via LoraLoaderBypassModelOnly, places clip 1 "
        + "as <Video 1> with optional keyframe pins (held until sigma < 0.9), and runs "
        + "the 6-step euler schedule. Leaves SCRIPT and REFERENCES untouched.";
    body.appendChild(hint);

    const wVideo = widgetByName(node, "reference_video_file");
    const wStart = widgetByName(node, "reference_video_start_s");
    const wEnd = widgetByName(node, "reference_video_end_s");
    const wDesc = widgetByName(node, "reference_video_desc");
    const wSwapScript = widgetByName(node, "swap_script");
    const wSwapRefs = widgetByName(node, "swap_refs");

    /* D1h: a DIV, not a <label>. */
    const cell = el("div", "h3e-media-cell");
    cell.appendChild(el("span", "h3e-media-label", "clip 1"));
    const pick = createPicker({
        kind: "video",
        get: () => String(wVideo?.value || ""),
        set: (v) => {
            const cleanV = String(v || "").trim();
            commit(node, wVideo, cleanV);
            if (wStart) commit(node, wStart, 0);
            if (wEnd) commit(node, wEnd, 0);
            if (!cleanV && wDesc) commit(node, wDesc, "");
            renderClipAnalysisBar();
        },
        title: "Reference clip. Same file as MEDIA slot 1.",
    });
    cell.appendChild(pick.root);
    body.appendChild(cell);

    /* Shared Clip -> Beats OpenCV analysis bar (synced with Write tab) */
    const CLIP_ANALYSIS_PROP = "h3_clip_analysis_v1";
    const CLIP_ANALYSIS_LS = "htc_clip_analysis_v1";
    function readSharedClipAnalysis() {
        const curVid = String(wVideo?.value || "").trim();
        if (!curVid) return null;
        const np = node?.properties?.[CLIP_ANALYSIS_PROP];
        if (np && typeof np === "object" && String(np._video_file || "").trim() === curVid) return np;
        try {
            const raw = typeof localStorage !== "undefined" ? localStorage.getItem(CLIP_ANALYSIS_LS) : null;
            if (raw) {
                const parsed = JSON.parse(raw);
                if (parsed && typeof parsed === "object" && String(parsed._video_file || "").trim() === curVid) return parsed;
            }
        } catch (_) {}
        return null;
    }
    function writeSharedClipAnalysis(data) {
        if (node) {
            node.properties = node.properties || {};
            if (data) node.properties[CLIP_ANALYSIS_PROP] = data;
            else delete node.properties[CLIP_ANALYSIS_PROP];
        }
        try {
            if (typeof localStorage !== "undefined") {
                if (data) localStorage.setItem(CLIP_ANALYSIS_LS, JSON.stringify(data));
                else localStorage.removeItem(CLIP_ANALYSIS_LS);
            }
        } catch (_) {}
    }

    const clipSyncRow = el("div", "h3e-writer-row");
    clipSyncRow.style.cssText = "align-items:center;justify-content:space-between;gap:8px;padding:5px 8px;border:1px solid rgba(255,255,255,0.1);border-radius:6px;background:rgba(0,0,0,0.18);";
    const clipSyncLbl = el("span", "h3e-draft-meta", "Clip analysis: none yet (optional — feeds OpenCV cuts & motion telemetry into Swap)");
    const analyzeClipBtn = button("▶ Analyze / Refresh Beats",
        "Run 30-FPS OpenCV cut/fade/dissolve + camera telemetry extraction (shared with Scribe Clip -> Beats)",
        async () => {
            const vf = String(wVideo?.value || "").trim();
            if (!vf) { say("Pick clip 1 first.", "error"); return; }
            analyzeClipBtn.disabled = true;
            say(`Analyzing ${vf} via OpenCV + VLM…`, "hint");
            try {
                const inS = Number(wStart?.value) || 0;
                const outS = Number(wEnd?.value) || 0;
                const r = await fetch("/h3_ref_chain/sandtie/extract_video", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ video_file: vf, in_sec: inS, out_sec: outS, auto_wake: true }),
                });
                const j = await r.json();
                if (!r.ok || !j?.ok) throw new Error(j?.error || "Clip analysis failed.");
                j._video_file = vf;
                j._in_s = inS;
                j._out_s = outS;
                writeSharedClipAnalysis(j);
                renderClipAnalysisBar();
                say(`Clip analyzed: ${(j.beats || []).length} beats, ${(j.cuts || []).length} cut(s) (${j.made_of || "live_action"}). Ready for Swap!`, "hint");
            } catch (err) {
                say(String(err?.message || err), "error");
            } finally {
                analyzeClipBtn.disabled = false;
            }
        });
    clipSyncRow.append(clipSyncLbl, analyzeClipBtn);
    body.appendChild(clipSyncRow);

    function renderClipAnalysisBar() {
        const ev = readSharedClipAnalysis();
        if (ev) {
            const nBeats = Array.isArray(ev.beats) ? ev.beats.length : 0;
            const nCuts = Array.isArray(ev.cuts) ? ev.cuts.length : 0;
            const made = ev.made_of ? ` · ${ev.made_of}` : "";
            clipSyncLbl.textContent = `✓ Shared Clip Analysis: ${Number(ev.duration_s || 0).toFixed(1)}s · ${nBeats} beats · ${nCuts} cut(s)${made}`;
        } else {
            const vf = String(wVideo?.value || "").trim();
            clipSyncLbl.textContent = vf
                ? `Clip ready (${vf}) · click Analyze Beats to feed OpenCV cuts & telemetry into Swap`
                : "Pick clip 1 above (or hand off from Write → Clip → Beats)";
        }
    }
    renderClipAnalysisBar();

    // Ordered left-to-right identity list. 1 tag = single swap (<Subject 1>);
    // 2+ tags = multi-person swap (<Subject 1..N> assigned left to right).
    let selectedTags = [];
    const savedIds = node.properties?.[SWAP_IDS_PROP];
    if (Array.isArray(savedIds)) {
        selectedTags = savedIds
            .map((t) => String(t || "").replace(/^@/, "").trim())
            .filter(Boolean);
    }
    let paintedPins = Array.isArray(node.properties?.[SWAP_PAINTED_PROP])
        ? node.properties[SWAP_PAINTED_PROP]
            .filter((p) => p && p.tag && Number.isFinite(Number(p.frame_idx)))
            .map((p) => ({ frame_idx: Number(p.frame_idx), tag: String(p.tag), file: String(p.file || "") }))
        : [];
    // A graph saved by the old Keep & Pin has the pin's tag in the identity
    // list: move it back out so it stops counting as a person.
    const strayPins = selectedTags.filter((t) => PAINTED_PIN_RE.test(t));
    if (strayPins.length) {
        selectedTags = selectedTags.filter((t) => !PAINTED_PIN_RE.test(t));
        for (const t of strayPins) {
            paintedPins = upsertPaintedPin(paintedPins,
                { frame_idx: Number(PAINTED_PIN_RE.exec(t)[1]), tag: t, file: "" });
        }
        node.properties ??= {};
        node.properties[SWAP_IDS_PROP] = selectedTags.slice();
        node.properties[SWAP_PAINTED_PROP] = paintedPins.slice();
        // The old handler also wrote the pin's frame as a POSITIONAL pin,
        // which would now pin the identity sheet: drop it when it is only that.
        const strayFrames = new Set(paintedPins.map((p) => String(p.frame_idx)));
        const oldPins = String(node.properties[SWAP_PINS_PROP] || "").split(/[\s,]+/).filter(Boolean);
        if (oldPins.length && oldPins.every((f) => strayFrames.has(f))) {
            node.properties[SWAP_PINS_PROP] = "";
        }
    }

    function saveSelectedTags() {
        node.properties ??= {};
        node.properties[SWAP_IDS_PROP] = selectedTags.slice();
    }

    function savePaintedPins() {
        node.properties ??= {};
        node.properties[SWAP_PAINTED_PROP] = paintedPins.slice();
    }

    const identRow = el("div", "h3e-writer-row");
    const identLabel = el("span", "h3e-chips-label", "PEOPLE (L\u2192R)");
    const chipWrap = el("div", "h3e-writer-row");
    const identSel = el("select", "h3e-select");
    identSel.title = "Add one or more identity pictures from the REFERENCES rail, "
        + "in left-to-right order in the clip.";
    identRow.appendChild(identLabel);
    identRow.appendChild(chipWrap);
    identRow.appendChild(identSel);
    body.appendChild(identRow);

    function railRows() {
        const plan = parseRefPlan(widgetByName(node, "ref_plan")?.value);
        if (!plan) return [];
        return (plan.refs || []).filter((r) => String(r.file || "").trim()
            && String(r.tag || "").trim());
    }

    function renderIdentityChips(rows) {
        const validSet = new Set(
            rows.map((r) => String(r.tag || "").replace(/^@/, "")),
        );
        selectedTags = selectedTags.filter((t) => validSet.has(t));
        chipWrap.textContent = "";
        selectedTags.forEach((tag, idx) => {
            const chip = button(
                `${idx + 1}: @${tag} \u00d7`,
                `Subject ${idx + 1} (performer ${idx + 1} from the left). Click to remove.`,
                () => {
                    selectedTags = selectedTags.filter((t) => t !== tag);
                    saveSelectedTags();
                    fillIdentity();
                },
                "h3e-btn h3e-draft-chip",
            );
            chipWrap.appendChild(chip);
        });
    }

    function fillIdentity() {
        const rows = railRows();
        renderIdentityChips(rows);
        identSel.textContent = "";
        const blank = el("option", null,
            selectedTags.length
                ? "\u2014 + add next person (L\u2192R) \u2014"
                : "\u2014 pick an identity \u2014");
        blank.value = "";
        identSel.appendChild(blank);
        for (const r of rows) {
            const tag = String(r.tag || "").replace(/^@/, "");
            if (selectedTags.includes(tag)) continue;
            const o = el("option", null, "@" + tag);
            o.value = tag;
            identSel.appendChild(o);
        }
        identSel.value = "";
        fillTagPicker(bgTagSel, "\u2014 @tag background plate \u2014");
        rebuildWardrobeDropdown();
        syncControls();
    }

    identSel.addEventListener("change", () => {
        const picked = String(identSel.value || "").replace(/^@/, "").trim();
        if (picked && !selectedTags.includes(picked)) {
            selectedTags.push(picked);
            saveSelectedTags();
        }
        identSel.value = "";
        fillIdentity();
    });

    const MODES = [
        ["replace_person", "Swap person / character (Viggle Swap)",
         "Viggle Remake swap LoRA: full character replacement (face, build, hairstyle and wardrobe from reference plates)."],
        ["head_swap", "Head swap (head + hair, Viggle Swap)",
         "Viggle Remake swap LoRA: face, hair and skin tone from reference plates; body and clothing stay with the clip."],
        ["face_only", "Face only (features, Viggle Swap)",
         "Viggle Remake swap LoRA: only facial features come from reference plates; hair, body and clothes stay with the clip."],
        ["keep_person", "Edit scene / Keep person (Viggle Edit)",
         "Viggle Remake edit LoRA: keeps the clip's people and edits objects, background, weather or lighting."],
    ];
    const BACKGROUNDS = [
        ["clip", "Background: from the clip", "Same place, props and light as the clip."],
        ["picture", "Background: from a picture (@tag)", "Pick a rail @tag below. The action still follows the clip."],
        ["free", "Background: free", "The beat chooses the setting from your brief."],
    ];

    function picker(options, title) {
        const sel = el("select", "h3e-select");
        sel.title = title;
        for (const [value, label, hintText] of options) {
            const o = el("option", null, label);
            o.value = value;
            o.title = hintText;
            sel.appendChild(o);
        }
        return sel;
    }

    const modeRow = el("div", "h3e-writer-row");
    const modeSel = picker(MODES, "Viggle Remake mode (Swap vs. Edit) and what the reference contributes.");
    const bgSel = picker(BACKGROUNDS, "Where the setting comes from.");
    const bgTagSel = el("select", "h3e-select");
    bgTagSel.title = "The @tag on the REFERENCES rail the background comes from (used when Background: from a picture is selected).";
    modeRow.append(modeSel, bgSel, bgTagSel);
    body.appendChild(modeRow);

    const plateRow = el("div", "h3e-writer-row");
    const wardSel = el("select", "h3e-select");
    wardSel.title = "Optional wardrobe from an @tag plate on the REFERENCES rail.";
    const wardInput = el("input", "h3e-writer-brief");
    wardInput.type = "text";
    wardInput.placeholder = "optional wardrobe / outfit text (e.g. black bikini, red dress, or @tag)";
    wardInput.title = "Optional custom wardrobe from text (or an @tag on the rail). "
        + "Overrides the clothing from the reference photo and the clip.";

    function rebuildWardrobeDropdown() {
        const prev = wardSel.value;
        wardSel.textContent = "";
        const defOpt = el("option", null, "\ud83d\udc57 Wardrobe: Keep Reference / Clip");
        defOpt.value = "";
        wardSel.appendChild(defOpt);
        const rows = railRows();
        if (rows.length) {
            const railGrp = document.createElement("optgroup");
            railGrp.label = "\ud83d\udccc From REFERENCES Rail (@tag Plate)";
            for (const r of rows) {
                const tag = String(r.tag || "").replace(/^@/, "");
                const o = el("option", null, `@${tag} (Rail Wardrobe Plate)`);
                o.value = `@${tag}`;
                railGrp.appendChild(o);
            }
            wardSel.appendChild(railGrp);
        }
        if (prev) wardSel.value = prev;
    }

    wardSel.addEventListener("change", () => {
        const val = wardSel.value;
        if (!val) {
            wardInput.value = "";
            return;
        }
        wardInput.value = val;
    });

    const pinsInput = el("input", "h3e-writer-brief");
    pinsInput.type = "text";
    pinsInput.style.maxWidth = "190px";
    pinsInput.placeholder = "pins: e.g. 0 or 12, 184 (optional)";
    pinsInput.title = "Optional 0-based frame indices (one per reference plate, in order) "
        + "when your reference plates are painted keyframes of the source clip. "
        + "Held in minimax_keyframes until sigma < 0.9. Leave blank for unpinned reference plates.";
    if (node.properties?.[SWAP_PINS_PROP]) {
        pinsInput.value = String(node.properties[SWAP_PINS_PROP]);
    }
    pinsInput.addEventListener("change", () => {
        node.properties ??= {};
        node.properties[SWAP_PINS_PROP] = String(pinsInput.value || "").trim();
    });
    // SWAP audio mode (CP-14): written as the swap_script header line `audio: <mode>`,
    // the way `pins:` is, so no widget slot moves. auto = the node's default.
    const audioSel = el("select", "h3e-select");
    audioSel.title = "SWAP sound. auto: the clip's own sound when it has one. "
        + "keep_clip_audio: the clip's sound, original waveform on the output. "
        + "generate_audio: the model makes the sound (dubbing, (SOUND), lines). "
        + "master_audio_lock: master_audio_file held and spliced on.";
    for (const m of SWAP_AUDIO_MODES) {
        const o = el("option", null, m === "auto" ? "audio: auto" : `audio: ${m}`);
        o.value = m;
        audioSel.appendChild(o);
    }
    audioSel.value = SWAP_AUDIO_MODES.includes(node.properties?.[SWAP_AUDIO_PROP])
        ? node.properties[SWAP_AUDIO_PROP] : "auto";
    audioSel.addEventListener("change", () => {
        node.properties ??= {};
        node.properties[SWAP_AUDIO_PROP] = audioSel.value;
        // an accepted contract follows the dropdown right away
        const cur = String(wSwapScript?.value || "");
        if (cur.trim() && wSwapScript) {
            commit(node, wSwapScript, withAudioHeader(cur, audioSel.value));
            syncActiveBox();
        }
    });

    const splitSel = el("select", "h3e-select");
    splitSel.title = "Cut-aware split & splice. auto: splits at hard cuts and caps windows at <= 6.6s (2-3x faster). off: single monolithic hop.";
    for (const sm of SWAP_SPLIT_MODES) {
        const o = el("option", null, sm === "auto" ? "split: auto (cuts + <=6.6s)" : (sm === "off" ? "split: off (single hop)" : `split: ${sm}`));
        o.value = sm;
        splitSel.appendChild(o);
    }
    splitSel.value = SWAP_SPLIT_MODES.includes(node.properties?.[SWAP_SPLIT_PROP])
        ? node.properties[SWAP_SPLIT_PROP] : "auto";
    splitSel.addEventListener("change", () => {
        node.properties ??= {};
        node.properties[SWAP_SPLIT_PROP] = splitSel.value;
        const cur = String(wSwapScript?.value || "");
        if (cur.trim() && wSwapScript) {
            commit(node, wSwapScript, withSplitHeader(cur, splitSel.value));
            syncActiveBox();
        }
    });

    const vscaleSel = el("select", "h3e-select");
    vscaleSel.title = "<Video 1> spatial scale when painted pins are present. 1.0 = full output resolution; 0.75 = ~44% fewer video tokens (faster).";
    for (const vs of SWAP_VSCALE_MODES) {
        const o = el("option", null, vs === "1.0" ? "vscale: 1.0 (full)" : "vscale: 0.75 (fast)");
        o.value = vs;
        vscaleSel.appendChild(o);
    }
    vscaleSel.value = SWAP_VSCALE_MODES.includes(node.properties?.[SWAP_VSCALE_PROP])
        ? node.properties[SWAP_VSCALE_PROP] : "1.0";
    vscaleSel.addEventListener("change", () => {
        node.properties ??= {};
        node.properties[SWAP_VSCALE_PROP] = vscaleSel.value;
        const cur = String(wSwapScript?.value || "");
        if (cur.trim() && wSwapScript) {
            commit(node, wSwapScript, withVscaleHeader(cur, vscaleSel.value));
            syncActiveBox();
        }
    });

    plateRow.append(wardSel, wardInput, pinsInput, audioSel, splitSel, vscaleSel);
    body.appendChild(plateRow);

    // Optional SandTie SWAP speech/style/wardrobe overlays (mounted after `row` exists below).
    let extras = null;

    function fillTagPicker(sel, blankLabel) {
        const rows = railRows();
        const prev = sel.value;
        sel.textContent = "";
        const blank = el("option", null, blankLabel);
        blank.value = "";
        sel.appendChild(blank);
        for (const r of rows) {
            const tag = String(r.tag || "").replace(/^@/, "");
            const o = el("option", null, "@" + tag);
            o.value = tag;
            sel.appendChild(o);
        }
        sel.value = rows.some((r) => String(r.tag).replace(/^@/, "") === prev)
            ? prev : "";
    }

    function syncControls() {
        const needsIdentity = modeSel.value !== "keep_person";
        identSel.disabled = !needsIdentity;
        identRow.style.opacity = needsIdentity ? "" : "0.45";
        identSel.title = needsIdentity
            ? "Add one or more identity pictures from the REFERENCES rail (L\u2192R)."
            : "Not used: this mode keeps the person who is already in the clip.";
        const usesBgTag = bgSel.value === "picture";
        bgTagSel.disabled = !usesBgTag;
        bgTagSel.style.opacity = usesBgTag ? "" : "0.45";
    }
    modeSel.addEventListener("change", syncControls);
    bgSel.addEventListener("change", syncControls);

    const row = el("div", "h3e-writer-row");
    const brief = el("input", "h3e-writer-brief");
    brief.type = "text";
    brief.placeholder = "optional -- extra context, action, or dialogue beyond the clip";
    row.appendChild(brief);

    const go = button("Analyze & write swap",
        "Draft one standalone swap contract (OpenCV motion/cut strips + camera telemetry + scoped reference scan).",
        () => run());
    row.appendChild(go);
    body.appendChild(row);

    import("./sandtie_ui.js").then((mod) => {
        if (typeof mod?.mountSwapExtras === "function") {
            extras = mod.mountSwapExtras(node, {
                body, bgSel, wardInput, plateRow, beforeEl: row, syncControls: () => syncControls(),
            });
        }
    }).catch(() => {});

    /* -- Image Forge SWAP Keyframe Pin Painter ---------------------------- */
    const paintBox = el("details", "h3e-writer-conn");
    paintBox.appendChild(el("summary", null, "\ud83c\udfa8 Paint Keyframe Pin (Qwen / H3-Image / P-H3)"));
    const paintRow = el("div", "h3e-writer-row");
    const frameIdxIn = el("input", "h3e-writer-hops");
    frameIdxIn.type = "number";
    frameIdxIn.min = "0";
    frameIdxIn.value = "0";
    frameIdxIn.title = "0-based frame index from clip 1 to extract & paint as a SWAP pin.";

    const paintProfSel = el("select", "h3e-select");
    paintProfSel.title = "Image Forge model used to paint the extracted clip frame";
    for (const [pid, plbl] of [
        ["minimax_h3_image_swap", "Swap · MiniMax-H3-Image Character Swap (6-step)"],
        ["krea2_identity_edit", "Swap · Krea 2 Identity Edit v1.2 (8-step)"],
        ["minimax_h3_image", "Hero · MiniMax-H3-Image (6-step)"],
        ["ph3_image", "Pruna · P-H3-Image (8-step)"],
        ["qwen_viggle_6step", "Qwen 2.1 + Viggle Turbo (6-step)"],
    ]) {
        const opt = el("option", null, plbl);
        opt.value = pid;
        paintProfSel.appendChild(opt);
    }

    const paintMpSel = el("select", "h3e-select");
    paintMpSel.title = "Target megapixel resolution for painted SWAP pin (Auto uses profile default / native clip ratio)";
    for (const [mpVal, mpLbl] of IMAGE_MP_STOPS) {
        const opt = el("option", null, mpLbl);
        opt.value = mpVal;
        paintMpSel.appendChild(opt);
    }

    if (typeof fetch === "function") {
        fetch("/h3_ref_chain/mv/capabilities", { cache: "no-store" })
            .then((r) => (r.ok ? r.json() : null))
            .then((j) => {
                const editProfs = (j?.image_profiles || []).filter((p) => p.supports_edit && p.ready);
                if (!editProfs.length) return;
                const prevProf = paintProfSel.value;
                paintProfSel.textContent = "";
                for (const p of editProfs) {
                    const opt = el("option", null, p.label);
                    opt.value = p.id;
                    opt.title = p.note || "";
                    paintProfSel.appendChild(opt);
                }
                const prefOrder = ["minimax_h3_image_swap", "krea2_identity_edit", "minimax_h3_image", "ph3_image", "qwen_viggle_6step"];
                const best = prefOrder.find((id) => editProfs.some((p) => p.id === id));
                if (prevProf && editProfs.some((p) => p.id === prevProf) && prevProf !== "qwen_viggle_6step") {
                    paintProfSel.value = prevProf;
                } else if (best) {
                    paintProfSel.value = best;
                }
            })
            .catch(() => {});
    }

    const paintPrompt = el("input", "h3e-writer-brief");
    paintPrompt.type = "text";
    paintPrompt.placeholder = "Swap instruction (e.g. Replace the person in <Picture 1> with the person from <Picture 2>, keeping pose & lighting)";

    let paintedRec = null;
    let paintedFrameIdx = 0;

    const paintPrevWrap = el("div", "h3e-writer-row");
    paintPrevWrap.style.display = "none";
    const paintImg = el("img");
    paintImg.style.maxHeight = "140px";
    paintImg.style.borderRadius = "4px";
    // Import a painted frame into h3_refs, put it on the rail and pin it at
    // its frame. Shared by "Keep & Pin" and the auto-pick run.
    async function keepPin(rec, frameIdx) {
        const tagBase = `swap_pin_f${frameIdx}`;
        let stagedName = rec.filename;
        if (rec.type !== "h3_refs") {
            const impR = await fetch("/h3_ref_chain/mv/import_output", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    filename: rec.filename,
                    subfolder: rec.subfolder || "",
                    output_type: rec.type || "output",
                    dest_name: `${tagBase}.png`,
                    kind: "image",
                    tag: tagBase,
                    desc: paintPrompt.value || "Painted Viggle SWAP keyframe pin.",
                    role: "plate",
                    register_bible: false,
                }),
            });
            const impJ = await impR.json();
            if (!impR.ok || !impJ.ok) throw new Error(impJ?.error || "Import failed.");
            stagedName = impJ.filename;
        }

        const wRef = widgetByName(node, "ref_plan");
        const curPlan = parseRefPlan(wRef?.value) || { subjects: {}, refs: [] };
        const nextRefs = Array.isArray(curPlan.refs) ? [...curPlan.refs] : [];
        const hitIdx = nextRefs.findIndex((x) => String(x.tag || "").replace(/^@/, "") === tagBase);
        if (hitIdx >= 0) {
            nextRefs[hitIdx] = { ...nextRefs[hitIdx], file: stagedName };
        } else {
            nextRefs.push({
                tag: tagBase,
                file: stagedName,
                slot: nextRefs.length + 1,
                subject: null,
                retention: "fully_preserved",
                desc: "Painted Viggle SWAP keyframe pin.",
            });
        }
        // refPlanToJson, never JSON.stringify of parsed rows: those carry the
        // rail's internal fields (legacy_slot), which the node rejects.
        if (wRef) commit(node, wRef, refPlanToJson({ ...curPlan, refs: nextRefs }));
        // A pin is a keyframe of the swapped cast, not a person: it
        // stays out of the identity list and pins its own picture.
        const before = paintedPins.length;
        paintedPins = upsertPaintedPin(paintedPins,
            { frame_idx: frameIdx, tag: tagBase, file: stagedName });
        savePaintedPins();
        renderPaintedPins();
        fillIdentity();
        const dropped = before >= MAX_PAINTED_PINS
            && !paintedPins.some((p) => p.frame_idx === frameIdx) ? " (limit reached)" : "";
        return { filename: stagedName, tag: tagBase, dropped };
    }

    const paintPinBtn = button("\u2713 Keep & Pin to SWAP",
        "Import painted frame into h3_refs, add as reference plate, and fill pins input",
        async () => {
            if (!paintedRec?.filename) return;
            paintPinBtn.disabled = true;
            try {
                const got = await keepPin(paintedRec, paintedFrameIdx);
                say(`Pinned ${got.filename} at frame ${paintedFrameIdx} (@${got.tag}); `
                    + `${paintedPins.length} painted pin(s)${got.dropped}.`, "hint");
            } catch (err) {
                say(String(err), "error");
            } finally {
                paintPinBtn.disabled = false;
            }
        });
    paintPrevWrap.append(paintImg, paintPinBtn);

    const pinnedRow = el("div", "h3e-writer-row");
    function renderPaintedPins() {
        pinnedRow.textContent = "";
        if (!paintedPins.length) return;
        pinnedRow.appendChild(el("span", "h3e-chips-label", "PINNED"));
        for (const p of paintedPins) {
            const chipWrapPin = el("span", "h3e-pin-chip");
            chipWrapPin.style.display = "inline-flex";
            chipWrapPin.style.alignItems = "center";
            chipWrapPin.style.gap = "4px";
            if (p.file) {
                const th = el("img");
                th.src = viewUrl({ filename: p.file, subfolder: "h3_refs", type: "input" });
                th.style.height = "34px";
                th.style.borderRadius = "3px";
                chipWrapPin.appendChild(th);
            }
            chipWrapPin.appendChild(button(
                `f${p.frame_idx}: @${p.tag} ×`,
                `Painted keyframe pin at frame ${p.frame_idx}. Click to unpin (the plate stays on the rail).`,
                () => {
                    paintedPins = paintedPins.filter((x) => x.frame_idx !== p.frame_idx);
                    savePaintedPins();
                    renderPaintedPins();
                },
                "h3e-btn h3e-draft-chip",
            ));
            pinnedRow.appendChild(chipWrapPin);
        }
    }
    renderPaintedPins();

    function clipWindow() {
        return {
            video: String(wVideo?.value || "").trim(),
            start_s: Number(wStart?.value) || 0,
            end_s: Number(wEnd?.value) || 0,
            aspect: String(widgetByName(node, "aspect")?.value || ""),
        };
    }

    function activeIdentityRows() {
        const rows = railRows();
        return (selectedTags.length ? selectedTags : (identSel.value ? [identSel.value] : []))
            .map((t) => rows.find((r) => String(r.tag || "").replace(/^@/, "") === String(t).replace(/^@/, "")))
            .filter((r) => r?.file);
    }

    // Extract frame `frameIdx` of clip 1 and paint it with the identity plates.
    async function paintOne(frameIdx, activeIds, label = "", autoPrompts = null) {
        const exR = await fetch("/h3_ref_chain/mv/extract_frame", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            // Frame N of the trimmed 24 fps clip the swap renders
            // from, cropped to the render's aspect: the same pixels
            // `source[N]` the pin lands on.
            body: JSON.stringify({ ...clipWindow(), frame_idx: frameIdx }),
        });
        const exJ = await exR.json();
        if (!exR.ok || !exJ.ok) throw new Error(exJ?.error || "Frame extraction failed.");

        // Qwen-Image edit: the frame is image 1 (its output follows image 1), and
        // ONE identity per pass ([frame, sheet j], then that result with sheet
        // j+1). Frame-last + all sheets at once composed new scenes (12-02).
        // A typed prompt keeps the one-shot form: [frame, every sheet].
        const typed = String(paintPrompt.value || "").trim();
        let prompts = autoPrompts;
        if (!typed && !(prompts && prompts.length)) {
            const pr = await fetch("/h3_ref_chain/swap/paint_prompt", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ identities: identityBrief(activeIds), who: whoList(), people: 0 }),
            });
            const pj = await pr.json();
            if (!pr.ok || !pj.ok) throw new Error(pj?.error || "Paint prompt failed.");
            prompts = pj.prompts;
        }
        const passes = typed
            ? [{ prompt: typed, refs: [exJ.filename, ...activeIds.map((r) => r.file)] }]
            : activeIds.map((r, j) => ({ prompt: prompts[j], refs: [null, r.file] }));
        let cur = exJ.filename, res = null;
        for (const [j, p] of passes.entries()) {
            const tag = passes.length > 1 ? ` pass ${j + 1}/${passes.length}` : "";
            res = await runForgeGraph({
                kind: "image",
                profile_id: paintProfSel.value || "qwen_viggle_6step",
                prompt: p.prompt,
                ref_files: p.refs.map((f) => f ?? cur),
                aspect: "match",               // follows image 1 = the frame
                megapixels: Number(paintMpSel.value || 0) || 0,
                filename_prefix: "mv_forge/swap_pin",
            }, {
                onStatus: (m) => say(`${label}${m}`, "hint"),
                onProgress: (v, max) => say(`${label}Painting SWAP pin f${frameIdx}${tag} (${v}/${max})...`, "hint"),
            });
            if (j + 1 < passes.length) {
                // the next pass edits this result: bring it into h3_refs
                const ir = await fetch("/h3_ref_chain/mv/import_output", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        filename: res.file.filename, subfolder: res.file.subfolder || "",
                        output_type: res.file.type || "output",
                        dest_name: `_swap_pass_f${frameIdx}_${j + 1}.png`, kind: "image",
                        tag: `_swap_pass_f${frameIdx}_${j + 1}`, desc: "", role: "plate", register_bible: false,
                    }),
                });
                const ij = await ir.json();
                if (!ir.ok || !ij.ok) throw new Error(ij?.error || "Pass import failed.");
                cur = ij.filename;
            }
        }
        // Checked before it can be pinned: a collage, an added person or a
        // different aspect would be copied into the render at that frame.
        const cr = await fetch("/h3_ref_chain/swap/check_pin", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ src: exJ.filename, file: res.file }),
        });
        const cj = await cr.json().catch(() => ({}));
        res.check = cr.ok ? cj : { ok: false, problem: cj?.problem || "check failed" };
        return res;
    }

    function identityBrief(rows) {
        return rows.map((r) => ({ tag: String(r.tag || "").replace(/^@/, ""), desc: String(r.desc || "") }));
    }

    function whoList() {
        return String(whoInput.value || "").split(";").map((s) => s.trim());
    }

    const paintRunBtn = button("\ud83c\udfa8 Paint Frame",
        "Extract frame from clip 1 and paint it with selected identity plates via Qwen-Viggle",
        async () => {
            const video = clipWindow().video;
            if (!video) { say("Pick clip 1 first.", "error"); return; }
            const activeIds = activeIdentityRows();
            if (!activeIds.length) {
                say("Pick at least one identity plate above before painting a swap frame.", "error");
                return;
            }
            paintRunBtn.disabled = true;
            paintedFrameIdx = Math.max(0, Number(frameIdxIn.value) || 0);
            say(`Extracting frame ${paintedFrameIdx} from ${video}...`, "hint");
            try {
                const res = await paintOne(paintedFrameIdx, activeIds);
                paintedRec = res.file;
                if (res.check && !res.check.ok) {
                    say(`Paint check: ${res.check.problem}. Not recommended as a pin.`, "error");
                }
                paintImg.src = viewUrl(res.file);
                paintPrevWrap.style.display = "";
                const wh = (res.meta?.width && res.meta?.height) ? ` (${res.meta.width}×${res.meta.height})` : "";
                say(`Painted frame ready${wh}! Review preview below and click Keep & Pin to SWAP.`, "hint");
            } catch (err) {
                say(String(err), "error");
            } finally {
                paintRunBtn.disabled = false;
            }
        });
    // One click: pick 2-3 frames (opening, clearest frontal face, after a cut
    // or a head turn), paint each and pin it. Every pin shows as a chip; one
    // that came out wrong is a click to unpin.
    const autoPinBtn = button("✨ Auto-pick & Paint Pins",
        "Viggle Remake's keyframe rule: one frame per shot, where everyone in the shot is visible, largest and "
        + "sharp; the longest shots first. Each is painted (character sheets first, the frame last), checked "
        + "(same aspect, no extra faces) and pinned. Replaces the painted pins.",
        async () => {
            const cw = clipWindow();
            if (!cw.video) { say("Pick clip 1 first.", "error"); return; }
            const activeIds = activeIdentityRows();
            if (!activeIds.length) {
                say("Pick at least one identity plate above before painting swap pins.", "error");
                return;
            }
            autoPinBtn.disabled = true;
            paintRunBtn.disabled = true;
            say(`Picking frames from ${cw.video}...`, "hint");
            try {
                const pr = await fetch("/h3_ref_chain/swap/pick_frames", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ ...cw, max_pins: MAX_PAINTED_PINS,
                        identities: identityBrief(activeIds), who: whoList() }),
                });
                const pj = await pr.json();
                if (!pr.ok || !pj.ok) throw new Error(pj?.error || "Frame pick failed.");
                const frames = (pj.frames || []).slice(0, MAX_PAINTED_PINS);
                if (!frames.length) throw new Error("No shot of clip 1 shows a face to repaint.");
                paintedPins = [];
                savePaintedPins();
                renderPaintedPins();
                const done = [], refused = [];
                let passSeq = 0;
                for (const [i, f] of frames.entries()) {
                    const label = `[${i + 1}/${frames.length}] `;
                    say(`${label}f${f.frame_idx}: ${f.reason}...`, "hint");
                    // the server's per-frame prompt knows how many people the frame shows
                    const res = await paintOne(Number(f.frame_idx), activeIds, label, f.prompts || null);
                    if (res.check && !res.check.ok) {
                        refused.push(`f${f.frame_idx}: ${res.check.problem}`);
                        continue;
                    }
                    await keepPin(res.file, Number(f.frame_idx));
                    done.push(`f${f.frame_idx} (${f.reason})`);
                }
                say(`Pinned ${done.length} painted frame(s): ${done.join(", ") || "none"}.`
                    + (refused.length ? ` Not pinned: ${refused.join("; ")}.` : "")
                    + " Click a chip to unpin one that came out wrong.", refused.length ? "error" : "hint");
            } catch (err) {
                say(String(err), "error");
            } finally {
                autoPinBtn.disabled = false;
                paintRunBtn.disabled = false;
            }
        });
    let trackState = null;
    let castMap = (node.properties?.[SWAP_CAST_PROP] && typeof node.properties[SWAP_CAST_PROP] === "object")
        ? { ...node.properties[SWAP_CAST_PROP] } : {};
    function saveCastMap() {
        node.properties ??= {};
        node.properties[SWAP_CAST_PROP] = { ...castMap };
    }

    const samRow = el("div", "h3e-writer-row");
    const castWrap = el("div", null);
    castWrap.style.display = "none";
    castWrap.style.flexDirection = "column";
    castWrap.style.gap = "8px";
    castWrap.style.margin = "6px 0";
    castWrap.style.padding = "6px";
    castWrap.style.background = "rgba(0,0,0,0.25)";
    castWrap.style.borderRadius = "4px";

    const CAST_COLORS = ["#00e5ff", "#ff5252", "#ffd740", "#69f0ae", "#e040fb", "#ffab40"];
    function renderCastBox(summary) {
        castWrap.textContent = "";
        if (!summary || !summary.people?.length) {
            castWrap.style.display = "none";
            return;
        }
        castWrap.style.display = "flex";
        const rows = railRows();
        const stage = el("div", null);
        stage.style.position = "relative";
        stage.style.display = "inline-block";
        stage.style.maxWidth = "340px";
        const img = el("img");
        img.src = viewUrl({ filename: summary.preview_file, subfolder: "h3_refs", type: "input" });
        img.style.width = "100%";
        img.style.display = "block";
        img.style.borderRadius = "4px";
        stage.appendChild(img);

        const selRow = el("div", "h3e-writer-row");
        selRow.style.flexWrap = "wrap";
        summary.people.forEach((p, idx) => {
            const col = CAST_COLORS[idx % CAST_COLORS.length];
            const [x0, y0, x1, y1] = p.box || [0, 0, 0, 0];
            const box = el("div", null);
            box.style.position = "absolute";
            box.style.left = `${(x0 * 100).toFixed(2)}%`;
            box.style.top = `${(y0 * 100).toFixed(2)}%`;
            box.style.width = `${Math.max(2, (x1 - x0) * 100).toFixed(2)}%`;
            box.style.height = `${Math.max(2, (y1 - y0) * 100).toFixed(2)}%`;
            box.style.border = `2px solid ${col}`;
            box.style.pointerEvents = "none";
            const tagLbl = el("span", null, `P${idx + 1} (#${p.id})`);
            tagLbl.style.background = col;
            tagLbl.style.color = "#000";
            tagLbl.style.fontSize = "11px";
            tagLbl.style.fontWeight = "700";
            tagLbl.style.padding = "1px 4px";
            box.appendChild(tagLbl);
            stage.appendChild(box);

            // Auto-initialize from L->R selectedTags if unset
            const key = String(p.id);
            if (!(key in castMap)) {
                const autoTag = selectedTags[p.lr_rank ?? idx] || "";
                castMap[key] = autoTag || "keep";
            }
            const lbl = el("span", "h3e-chips-label", `P${idx + 1}:`);
            lbl.style.color = col;
            const cSel = el("select", "h3e-select");
            const kOpt = el("option", null, "Keep original");
            kOpt.value = "keep";
            cSel.appendChild(kOpt);
            for (const r of rows) {
                const t = String(r.tag || "").replace(/^@/, "");
                const o = el("option", null, "@" + t);
                o.value = t;
                cSel.appendChild(o);
            }
            cSel.value = rows.some((r) => String(r.tag || "").replace(/^@/, "") === castMap[key])
                ? castMap[key] : "keep";
            cSel.addEventListener("change", () => {
                castMap[key] = cSel.value;
                saveCastMap();
            });
            selRow.append(lbl, cSel);
        });
        saveCastMap();
        castWrap.append(selRow, stage);
    }

    const trackBtn = button("1. Track People (SAM3)",
        "Run SAM3 people tracker once (cached) and show numbered cast boxes for 1-click assignment.",
        async () => {
            const cw = clipWindow();
            if (!cw.video) { say("Pick clip 1 first.", "error"); return; }
            trackBtn.disabled = true;
            say(`Tracking people in ${cw.video} (SAM3)...`, "hint");
            try {
                const tr = await runForgeGraph({ kind: "sam3_track", ...cw }, {
                    onStatus: (m) => say(m, "hint"),
                    onProgress: (v, max) => say(`SAM3 tracking (${v}/${max})...`, "hint"),
                });
                const sr = await fetch("/h3_ref_chain/swap/track_summary", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ track_key: tr.track_key, ...cw }),
                });
                const sj = await sr.json();
                if (!sr.ok || !sj.ok) throw new Error(sj?.error || "Track summary failed.");
                trackState = sj;
                renderCastBox(sj);
                say(`Tracked ${sj.people?.length || 0} person(s), ${sj.cuts?.length || 0} cut(s). Assign cast below, then click 2. Paint Shot Pins.`, "hint");
            } catch (err) {
                say(String(err), "error");
            } finally {
                trackBtn.disabled = false;
            }
        });

    let paintCancelled = false;
    const cancelPaintBtn = button("■ Stop",
        "Cancel painting after aborting the active ComfyUI step (keeps pins already completed).",
        async () => {
            paintCancelled = true;
            cancelPaintBtn.disabled = true;
            say("Stopping SWAP pin painting & interrupting ComfyUI...", "hint");
            try { await fetch("/interrupt", { method: "POST" }); } catch (_e) {}
        });
    cancelPaintBtn.disabled = true;

    const samPaintBtn = button("2. Paint Shot Pins (Crop→Paint→Stitch)",
        "For each shot keyframe, tight-crop each assigned person, paint with single-panel identity, and stitch back inside SAM3 mask.",
        async () => {
            const cw = clipWindow();
            if (!cw.video) { say("Pick clip 1 first.", "error"); return; }
            if (!trackState?.track_key) {
                say("Click '1. Track People (SAM3)' first.", "error");
                return;
            }
            const rows = railRows();
            const activeIds = activeIdentityRows();
            paintCancelled = false;
            cancelPaintBtn.disabled = false;
            samPaintBtn.disabled = true;
            paintRunBtn.disabled = true;
            autoPinBtn.disabled = true;
            try {
                const pr = await fetch("/h3_ref_chain/swap/plan_pins", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        track_key: trackState.track_key,
                        ...cw,
                        cuts: trackState.cuts || [],
                        identities: identityBrief(activeIds),
                        who: whoList(),
                        cast: castMap,
                        max_pins: 2,
                    }),
                });
                const pj = await pr.json();
                if (!pr.ok || !pj.ok) throw new Error(pj?.error || "plan_pins failed.");
                const frames = pj.frames || [];
                if (!frames.length) throw new Error("No keyframes planned from SAM3 track.");
                paintedPins = [];
                savePaintedPins();
                renderPaintedPins();
                const done = [], refused = [];
                let passSeq = 0;
                for (const [i, f] of frames.entries()) {
                    if (paintCancelled) break;
                    const fidx = Number(f.frame_idx);
                    if (!f.passes?.length) continue;
                    say(`[${i + 1}/${frames.length}] Extracting f${fidx}...`, "hint");
                    const exR = await fetch("/h3_ref_chain/mv/extract_frame", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ ...cw, frame_idx: fidx }),
                    });
                    const exJ = await exR.json();
                    if (!exR.ok || !exJ.ok) throw new Error(exJ?.error || "Frame extract failed.");
                    let curBase = exJ.filename;
                    let lastCheck = { ok: true };
                    for (const [j, pass] of f.passes.entries()) {
                        if (paintCancelled) break;
                        const row = rows.find((r) => String(r.tag || "").replace(/^@/, "") === String(pass.tag).replace(/^@/, ""));
                        if (!row?.file) continue;
                        say(`[${i + 1}/${frames.length}] f${fidx} pass ${j + 1}/${f.passes.length} (@${pass.tag}): cropping...`, "hint");
                        const pcR = await fetch("/h3_ref_chain/swap/prep_crop", {
                            method: "POST",
                            headers: { "Content-Type": "application/json" },
                            body: JSON.stringify({
                                base_file: curBase,
                                frame_idx: fidx,
                                track_key: trackState.track_key,
                                obj_id: pass.obj,
                                ref_file: row.file,
                                ident: { tag: pass.tag, desc: row.desc || "" },
                                mode: modeSel.value,
                            }),
                        });
                        const pcJ = await pcR.json();
                        if (!pcR.ok || !pcJ.ok) throw new Error(pcJ?.error || "prep_crop failed.");
                        if (paintCancelled) break;
                        const pRes = await runForgeGraph({
                            kind: "image",
                            profile_id: paintProfSel.value || "minimax_h3_image_swap",
                            prompt: pcJ.prompt,
                            ref_files: [pcJ.crop_file, pcJ.ref_file],
                            aspect: "match",
                            megapixels: Number(paintMpSel.value || 0) || 0.75,
                            filename_prefix: "mv_forge/swap_crop",
                        }, {
                            skipUnload: passSeq++ > 0,
                            onStatus: (m) => say(`[${i + 1}/${frames.length}] ${m}`, "hint"),
                            onProgress: (v, max) => say(`[${i + 1}/${frames.length}] Painting f${fidx} P${pass.obj} (${v}/${max})...`, "hint"),
                        });
                        if (paintCancelled) break;
                        const stR = await fetch("/h3_ref_chain/swap/stitch_crop", {
                            method: "POST",
                            headers: { "Content-Type": "application/json" },
                            body: JSON.stringify({
                                base_file: curBase,
                                painted_file: pRes.file,
                                track_key: trackState.track_key,
                                frame_idx: fidx,
                                obj_id: pass.obj,
                                crop_rect: pcJ.crop_rect,
                                out_name: `swap_pin_f${fidx}.png`,
                            }),
                        });
                        const stJ = await stR.json();
                        if (!stR.ok) throw new Error(stJ?.error || "stitch_crop failed.");
                        curBase = stJ.filename;
                        lastCheck = stJ.check || { ok: true };
                    }
                    if (paintCancelled) break;
                    if (!lastCheck.ok) {
                        refused.push(`f${fidx}: ${lastCheck.problem}`);
                        continue;
                    }
                    await keepPin({ filename: curBase, subfolder: "h3_refs", type: "h3_refs" }, fidx);
                    done.push(`f${fidx}`);
                }
                if (paintCancelled) {
                    say(`Stopped. Kept ${done.length} pin(s): ${done.join(", ") || "none"}.`, "hint");
                } else {
                    say(`SAM3 painted ${done.length} shot pin(s): ${done.join(", ") || "none"}.`
                        + (refused.length ? ` Refused: ${refused.join("; ")}.` : ""),
                        refused.length ? "error" : "hint");
                }
            } catch (err) {
                if (paintCancelled) {
                    say("Pin painting cancelled.", "hint");
                } else {
                    say(String(err), "error");
                }
            } finally {
                cancelPaintBtn.disabled = true;
                samPaintBtn.disabled = false;
                paintRunBtn.disabled = false;
                autoPinBtn.disabled = false;
            }
        });

    const includeRawChk = el("input");
    includeRawChk.type = "checkbox";
    includeRawChk.checked = false;
    includeRawChk.title = "Keep raw character sheets in swap_refs alongside painted pins (off by default: Viggle Remake pins-only contract).";
    const includeRawLbl = el("label", "h3e-note");
    includeRawLbl.style.display = "inline-flex";
    includeRawLbl.style.alignItems = "center";
    includeRawLbl.style.gap = "4px";
    includeRawLbl.append(includeRawChk, document.createTextNode("Include raw sheets"));

    samRow.append(trackBtn, samPaintBtn, cancelPaintBtn, includeRawLbl);
    paintRow.append(frameIdxIn, paintProfSel, paintMpSel, paintPrompt, paintRunBtn, autoPinBtn);
    // Who each identity replaces in the clip (Viggle's per-frame "who is where"):
    // one description per identity, in the identity order, `;`-separated.
    const whoInput = el("input", "h3e-writer-brief");
    whoInput.type = "text";
    whoInput.placeholder = "Who each identity replaces, in identity order, ; separated "
        + "(e.g. the dark-haired woman; the auburn-haired woman). Blank: left to right.";
    whoInput.value = String(node.properties?.[SWAP_WHO_PROP] || "");
    whoInput.addEventListener("change", () => {
        node.properties ??= {};
        node.properties[SWAP_WHO_PROP] = String(whoInput.value || "").trim();
    });
    const whoRow = el("div", "h3e-writer-row");
    whoRow.append(whoInput);
    /* Unified Pin Workflow Switcher: Full-Frame Paint (Solo) vs SAM3 Crop->Paint->Stitch (Multi-Person) */
    let pinMode = (selectedTags.length >= 2 || trackState) ? "sam3" : "full";
    const pinModeRow = el("div", "h3e-writer-row");
    pinModeRow.style.cssText = "gap:6px;align-items:center;margin-bottom:4px;";
    const pinModeLbl = el("span", "h3e-chips-label", "PIN WORKFLOW");
    const pinFullBtn = button("Full-Frame Paint (Solo / Viggle)", "Viggle keyframe auto-pick & full-frame paint", () => { pinMode = "full"; syncPinModeUI(); });
    const pinSamBtn = button("SAM3 Crop → Paint → Stitch (Multi-Person)", "Track numbered cast boxes with SAM3, crop-paint each, and stitch cleanly", () => { pinMode = "sam3"; syncPinModeUI(); });
    pinModeRow.append(pinModeLbl, pinFullBtn, pinSamBtn);
    function syncPinModeUI() {
        const isSam = pinMode === "sam3";
        samRow.style.display = isSam ? "" : "none";
        castWrap.style.display = isSam ? "" : "none";
        paintRow.style.display = isSam ? "none" : "";
        whoRow.style.display = isSam ? "none" : "";
        pinFullBtn.className = isSam ? "h3e-btn" : "h3e-btn h3e-btn-accent";
        pinSamBtn.className = isSam ? "h3e-btn h3e-btn-accent" : "h3e-btn";
    }
    syncPinModeUI();

    paintBox.append(pinModeRow, samRow, castWrap, paintRow, whoRow, paintPrevWrap, pinnedRow);
    body.appendChild(paintBox);

    const status = el("div", "h3e-note h3e-writer-status");
    status.style.display = "none";
    body.appendChild(status);

    const draft = el("div", "h3e-writer-draft");
    draft.style.display = "none";
    const draftList = el("div", "h3e-writer-draft-list");
    draft.appendChild(draftList);
    const draftBtns = el("div", "h3e-writer-row");
    const acceptBtn = button("Accept to SWAP",
        "Commit this six-field contract to swap_script and swap_refs. "
        + "SCRIPT (your chain) and REFERENCES stay untouched.",
        () => acceptDraft());
    const discardBtn = button("Discard",
        "Throw the draft away.",
        () => discardDraft());
    draftBtns.appendChild(acceptBtn);
    draftBtns.appendChild(discardBtn);
    draft.appendChild(draftBtns);
    body.appendChild(draft);

    // Live view of the active `swap_script` + `swap_refs` on the node, with a
    // one-click Clear button so returning from a swap to a multi-shot chain
    // takes one click and loses nothing.
    const activeBox = el("div", "h3e-writer-draft");
    activeBox.style.display = "none";
    const activeHead = el("div", "h3e-writer-row");
    const activeMeta = el("span", "h3e-draft-meta", "");
    const clearSwapBtn = button("Clear swap (use SCRIPT chain)",
        "Empty swap_script and swap_refs so the node renders your SCRIPT chain again.",
        () => clearActiveSwap());
    activeHead.appendChild(activeMeta);
    activeHead.appendChild(clearSwapBtn);
    activeBox.appendChild(activeHead);
    const activeText = el("textarea", "h3e-json");
    activeText.rows = 8;
    activeText.placeholder = "Active six-field swap contract (swap_script)";
    activeText.addEventListener("change", () => {
        if (wSwapScript) commit(node, wSwapScript, activeText.value);
        syncActiveBox();
        onWritten?.(null, {
            swap_script: activeText.value,
            swap_refs: String(wSwapRefs?.value || ""),
        });
    });
    activeBox.appendChild(activeText);
    body.appendChild(activeBox);

    let busy = false;
    let pending = null;

    function say(text, kind) {
        status.style.display = text ? "" : "none";
        status.className = "h3e-note h3e-writer-status"
            + (kind === "error" ? " h3e-note-error"
                : kind === "hint" ? " h3e-note-hint" : "");
        status.textContent = text || "";
    }

    function setBusy(on) {
        busy = on;
        go.disabled = acceptBtn.disabled = on;
    }

    function syncActiveBox() {
        const curScript = String(wSwapScript?.value || "").trim();
        const curRefs = String(wSwapRefs?.value || "").trim();
        badge.textContent = curScript ? "ON" : "";
        if (!curScript) {
            activeBox.style.display = "none";
            return;
        }
        activeBox.style.display = "";
        if (document.activeElement !== activeText) {
            activeText.value = curScript;
        }
        const platesLabel = curRefs === "[]"
            ? "(none -- keep_person)"
            : (curRefs ? curRefs.split(",").map((t) => "@" + t.trim()).join(" ")
                : "(register default)");
        activeMeta.textContent = `ACTIVE SWAP \u00b7 plates: ${platesLabel} \u00b7 overrides SCRIPT while set`;
    }

    function clearActiveSwap() {
        if (wSwapScript) commit(node, wSwapScript, "");
        if (wSwapRefs) commit(node, wSwapRefs, "");
        onWritten?.(null, { swap_script: "", swap_refs: "" });
        syncActiveBox();
        say("Cleared swap_script. The node will render SCRIPT again.", "hint");
    }

    function oneShot(shotJson) {
        let obj;
        try {
            obj = JSON.parse(shotJson);
        } catch (err) {
            return null;
        }
        const shots = obj?.shots || obj?.shot_plan?.shots;
        if (!Array.isArray(shots) || shots.length !== 1) return null;
        return JSON.stringify({ shots: [shots[0]] }, null, 2);
    }

    function deriveSwapWidgets(oneJson, explicitScript, explicitRefs) {
        let shot = {};
        try { shot = JSON.parse(oneJson).shots[0] || {}; } catch (err) { /* */ }
        const scriptText = String(explicitScript || shot.beat || "").trim();
        let refsText = "";
        if (explicitRefs !== undefined && explicitRefs !== null && String(explicitRefs) !== "") {
            refsText = String(explicitRefs).trim();
        } else if (Array.isArray(shot.refs)) {
            const cleaned = shot.refs
                .map((t) => String(t || "").replace(/^@/, "").trim())
                .filter(Boolean);
            refsText = cleaned.length ? cleaned.join(", ") : "[]";
        }
        return { shot, scriptText, refsText };
    }

    function showDraft(shotJson, videoDesc, explicitScript, explicitRefs) {
        const one = oneShot(shotJson);
        if (!one) {
            say("SWAP writes one hop. This draft had "
                + "a different number of shots and was not kept.", "error");
            return;
        }
        const { shot, scriptText, refsText } = deriveSwapWidgets(
            one, explicitScript, explicitRefs,
        );
        pending = {
            shot: one,
            swapScript: scriptText,
            swapRefs: refsText,
            videoDesc: videoDesc || "",
        };
        draftList.textContent = "";
        // Show the FULL six-field contract before Accept so the user can verify
        // every header and subject definition before committing it.
        draftList.appendChild(el("div", "h3e-draft-beat",
            scriptText || shot.beat || "(empty contract)"));
        const dirs = Object.entries(shot.directives || {})
            .map(([k, v]) => `${k}=${v}`);
        if (refsText === "[]") {
            dirs.push("plates (none)");
        } else if (refsText) {
            dirs.push("plates " + refsText.split(",").map((t) => "@" + t.trim()).join(" "));
        }
        if (dirs.length) {
            draftList.appendChild(el("div", "h3e-draft-meta", dirs.join(" \u00b7 ")));
        }
        if (pending.videoDesc) {
            draftList.appendChild(el("div", "h3e-draft-meta",
                "clip: " + pending.videoDesc));
        }
        draft.style.display = "";
    }

    function discardDraft() {
        pending = null;
        draft.style.display = "none";
        draftList.textContent = "";
    }

    function acceptDraft() {
        if (!pending) return;
        const { shot, swapScript, swapRefs, videoDesc } = pending;
        const one = oneShot(shot);
        if (!one || !swapScript) {
            say("Accept refused: SWAP writes exactly one valid six-field contract.", "error");
            return;
        }
        if (wSwapScript) {
            let hdrScript = withBgHeader(withAudioHeader(swapScript, audioSel.value),
                bgHeaderValue(bgSel.value, bgTagSel.value));
            hdrScript = withSplitHeader(hdrScript, splitSel.value);
            hdrScript = withVscaleHeader(hdrScript, vscaleSel.value);
            commit(node, wSwapScript, hdrScript);
        }
        if (wSwapRefs) commit(node, wSwapRefs, swapRefs);
        discardDraft();
        onWritten?.(one, {
            swap_script: swapScript,
            swap_refs: swapRefs,
            reference_video_desc: videoDesc || "",
        });
        syncActiveBox();
        say("Accepted to SWAP (1 hop). SCRIPT and REFERENCES are untouched; "
            + "press Clear swap whenever you want to return to your chain.", "hint");
    }

    async function run() {
        if (busy) return;
        const video = String(wVideo?.value || "");
        if (!video) { say("Pick a reference clip first.", "error"); return; }
        const needsIdentity = modeSel.value !== "keep_person";
        const rows = railRows();
        const activeTags = needsIdentity
            ? (selectedTags.length
                ? selectedTags.slice()
                : (identSel.value ? [String(identSel.value).replace(/^@/, "")] : []))
            : [];
        const identities = activeTags
            .map((tag) => rows.find((r) => String(r.tag || "").replace(/^@/, "") === tag))
            .filter(Boolean)
            .map((r) => ({
                tag: String(r.tag).replace(/^@/, ""),
                file: String(r.file || "").trim(),
            }));
        if (needsIdentity && !identities.length) {
            say("Pick at least one identity picture from the rail first.", "error");
            return;
        }

        setBusy(true);
        say(identities.length > 1
            ? `Writing ${identities.length}-person swap contract (L\u2192R)\u2026`
            : "Writing one-hop swap contract\u2026", "hint");
        try {
            const rawWard = String(wardInput.value || "").trim();
            const isWardTag = rawWard.startsWith("@");
            const r = await fetch(SWAP_PLAN_URL, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    brief: brief.value,
                    duration: String(widgetByName(node, "duration")?.value || ""),
                    video,
                    video_start_s: Number(wStart?.value) || 0,
                    video_end_s: Number(wEnd?.value) || 0,
                    identity: identities[0] || {},
                    identities,
                    rail_tags: rows.map(
                        (rowItem) => String(rowItem.tag || "").replace(/^@/, "")),
                    rail_rows: rows.map((rowItem) => ({
                        tag: String(rowItem.tag || "").replace(/^@/, ""),
                        file: String(rowItem.file || "").trim(),
                        ...(rowItem.source ? { source: String(rowItem.source) } : {}),
                        ...(Array.isArray(rowItem.members) ? { members: rowItem.members } : {}),
                    })),
                    mode: modeSel.value,
                    background: bgSel.value,
                    background_tag: bgTagSel.value || "",
                    wardrobe_tag: isWardTag ? rawWard.replace(/^@/, "") : "",
                    wardrobe_text: isWardTag ? "" : rawWard,
                    ...(extras?.fields?.() || {}),
                    pins: [String(pinsInput.value || "").trim(), paintedPinsText(paintedPins)]
                        .filter(Boolean).join(", "),
                    painted_pins: paintedPins.map((p) => ({ frame_idx: p.frame_idx, tag: p.tag })),
                    cuts: (Array.isArray(trackState?.cuts) && trackState.cuts.length)
                        ? trackState.cuts
                        : (Array.isArray(readSharedClipAnalysis()?.cut_frames) ? readSharedClipAnalysis().cut_frames : []),
                    extracted_video: readSharedClipAnalysis() || null,
                    include_raw_sheets: Boolean(includeRawChk.checked),
                }),
            });
            const j = await r.json();
            if (j.shot_plan) {
                showDraft(j.shot_plan, j.video_desc || "", j.swap_script, j.swap_refs);
            }
            if (!j.ok) {
                const errs = (j.errors || []).map((e) => `\u2022 ${e}`).join("\n");
                say(errs || j.error || "SWAP failed", "error");
                return;
            }
            const warn = (j.warnings || []).map((w) => `\u2022 ${w}`).join("\n");
            say("Drafted six-field swap contract in " + (j.attempts || "?")
                + " attempt(s). Review the full script below and press Accept to SWAP."
                + (warn ? "\n\n" + warn : ""),
                "hint");
        } catch (e) {
            say(String(e), "error");
        } finally {
            setBusy(false);
        }
    }

    function render() {
        fillIdentity();
        pick.render?.();
        renderClipAnalysisBar();
        syncActiveBox();
    }

    fillIdentity();
    syncActiveBox();
    return { root, render, destroy() { pick.destroy?.(); } };
}
