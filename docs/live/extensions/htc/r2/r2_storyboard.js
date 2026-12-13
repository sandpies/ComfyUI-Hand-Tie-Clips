/**
 * Standalone R2 `Storyboard` tab — Storyboard Forge (Track E).
 *
 * End-to-end closed loop:
 *   1. Pick <IMAGE1> (cast ref) + optional <IMAGE2> (room/outfit ref) + brief.
 *   2. Plan N sequential Qwen 2.1 / RedQW / Viggle i2i panel prompts via Scribe VLM.
 *   3. Paint panel-by-panel with optional Panel 1 -> <IMAGE2> room/lighting anchor + per-panel reroll.
 *   4. Stitch into a timestamped storyboard sheet in input/h3_refs/ (Ref Bible role: storyboard)
 *      and wire as <Picture 1> (Solo Storyboard Mode), then jump straight to Write / Scribe.
 */

import { el, button } from "../editor/widget_utils.js";
import { createPicker } from "../editor/media_picker.js";
import { IMAGE_MP_STOPS, runForgeGraph } from "../editor/forge_queue.js";
import { readRefs, writeRefs, writePrompt } from "./r2_store.js";

const PROP_KEY = "h3_storyboard_forge";
const CAPS_URL = "/h3_ref_chain/mv/capabilities";
const OPTIONS_URL = "/h3_ref_chain/sandtie/options";
const PLAN_URL = "/h3_ref_chain/sandtie/storyboard_plan";
const STITCH_URL = "/h3_ref_chain/sandtie/storyboard_stitch";
const WRITE_URL = "/h3_ref_chain/sandtie/write";

const DIRECTOR_ARCS = [
    ["auto", "Arc: Random (Auto)"],
    ["close_to_wide", "Arc: Close → Wide Reveal"],
    ["vertical_plunge", "Arc: Vertical Plunge"],
    ["orbit_360", "Arc: 360° Steadicam Orbit"],
    ["kinetic_mv", "Arc: Kinetic Street / MV"],
    ["asymmetric_depth", "Arc: Asymmetric Depth"],
    ["intimate_escalation", "Arc: Intimate Escalation"],
    ["true_pov", "Arc: True-POV Subjective"],
];

const ASPECTS = [
    ["16:9", "16:9 Landscape"],
    ["4:3", "4:3 Landscape"],
    ["3:4", "3:4 Portrait"],
    ["9:16", "9:16 Vertical"],
    ["1:1", "1:1 Square"],
];

function slugOf(text, fallback = "sb") {
    const s = String(text || "").trim().replace(/\.[^.]+$/, "").replace(/[^a-zA-Z0-9_-]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 32);
    return s || fallback;
}

export function createStoryboardPane(node, { onChange, onOpenWrite, onOpenRun } = {}) {
    const root = el("div");
    root.style.cssText = "display:flex;flex-direction:column;gap:10px;padding:10px 12px;width:100%;box-sizing:border-box;";

    const LS_KEY = "htc_storyboard_state_v1";
    function loadSaved() {
        const np = (node?.properties && typeof node.properties[PROP_KEY] === "object" && node.properties[PROP_KEY]) || null;
        if (np && ((Array.isArray(np.panels) && np.panels.length) || np.brief || np.image1)) return np;
        try {
            const raw = typeof localStorage !== "undefined" ? localStorage.getItem(LS_KEY) : null;
            if (raw) {
                const parsed = JSON.parse(raw);
                if (parsed && typeof parsed === "object") return parsed;
            }
        } catch (_) {}
        return np || {};
    }
    const saved = loadSaved();
    const state = {
        image1: saved.image1 || "",
        image2: saved.image2 || "",
        brief: saved.brief || "",
        count: Number(saved.count) || 6,
        dur: Number(saved.dur) || 20,
        pacing: saved.pacing || "one_take",
        director_arc: saved.director_arc || "auto",
        profile: saved.profile || "qwen_viggle_6step",
        aspect: saved.aspect || "4:3",
        mp: Number(saved.mp) || 1.5,
        chain_room: Boolean(saved.chain_room),
        burn_stamps: saved.burn_stamps !== false,
        dials: (saved.dials && typeof saved.dials === "object") ? { ...saved.dials } : {},
        panels: Array.isArray(saved.panels) ? saved.panels.map((p) => ({ ...p, painting: false })) : [],
        selected: Number(saved.selected) || 0,
        stitched_file: saved.stitched_file || "",
        stitched_desc: saved.stitched_desc || "",
        h3_prompt: saved.h3_prompt || "",
    };

    function saveState() {
        const snap = { ...state, panels: (state.panels || []).map((p) => ({ ...p, painting: false })) };
        try {
            if (typeof localStorage !== "undefined") localStorage.setItem(LS_KEY, JSON.stringify(snap));
        } catch (_) {}
        if (!node) return;
        node.properties = node.properties || {};
        node.properties[PROP_KEY] = snap;
        node.graph?.setDirtyCanvas?.(true, true);
    }

    let busy = false;
    let stopFlag = false;
    let capsLoaded = false;
    let optsLoaded = false;

    function setBanner(targetEl, msg, level = "") {
        targetEl.style.display = msg ? "" : "none";
        targetEl.className = "h3e-note" + (level ? ` h3e-note-${level}` : "");
        targetEl.textContent = msg || "";
    }

    /* Header */
    const hdr = el("div");
    hdr.style.cssText = "display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:8px;padding-bottom:6px;border-bottom:1px solid var(--h3-border-soft,rgba(255,255,255,0.1));";
    const hdrTitle = el("strong", null, "🎞 Storyboard Forge");
    hdrTitle.style.fontSize = "13px";
    const hdrSub = el("span", "h3e-hint", "Plan N sequential panels with Scribe → paint panel-by-panel with Qwen i2i → stitch into a storyboard sheet → wire to Scribe");
    hdr.append(hdrTitle, hdrSub);
    root.appendChild(hdr);

    /* Two-column workspace */
    const body = el("div");
    body.style.cssText = "display:grid;grid-template-columns:minmax(310px,370px) minmax(0,1fr);gap:14px;align-items:start;";
    root.appendChild(body);

    /* -- LEFT COLUMN: Refs, Brief, Settings ------------------------------- */
    const left = el("div");
    left.style.cssText = "display:flex;flex-direction:column;gap:8px;padding:10px;border:1px solid var(--h3-border-soft,rgba(255,255,255,0.12));border-radius:8px;background:rgba(0,0,0,0.22);";
    body.appendChild(left);

    const pickRow = el("div");
    pickRow.style.cssText = "display:grid;grid-template-columns:1fr 1fr;gap:8px;";
    const p1Wrap = el("div");
    p1Wrap.appendChild(el("div", "h3e-hint", "<IMAGE1> Cast / Subject"));
    const p1Pick = createPicker({
        kind: "image",
        title: "Primary character reference photo (<image1>)",
        get: () => state.image1 || "",
        set: (v) => { state.image1 = v || ""; saveState(); },
    });
    p1Wrap.appendChild(p1Pick.root);

    const p2Wrap = el("div");
    p2Wrap.appendChild(el("div", "h3e-hint", "<IMAGE2> Room / Outfit (opt)"));
    const p2Pick = createPicker({
        kind: "image",
        title: "Optional environment, outfit, or style reference (<image2>)",
        get: () => state.image2 || "",
        set: (v) => { state.image2 = v || ""; saveState(); },
    });
    p2Wrap.appendChild(p2Pick.root);
    pickRow.append(p1Wrap, p2Wrap);

    const briefLbl = el("div", "h3e-hint", "Story brief (visioned with <IMAGE1> + <IMAGE2>)");
    const briefInp = el("textarea", "h3e-json");
    briefInp.rows = 3;
    briefInp.placeholder = "Describe the progression (e.g. midnight rooftop rain dance: doorway entry -> raindrop palm -> spin in neon mist -> close lens wink -> skyline finale)…";
    briefInp.value = state.brief || "";
    briefInp.addEventListener("input", () => { state.brief = briefInp.value; saveState(); });

    const cfgGrid = el("div");
    cfgGrid.style.cssText = "display:grid;grid-template-columns:1fr 1fr;gap:6px;";

    const gridSel = el("select", "h3e-select");
    for (const [v, lbl] of [["4", "2×2 · 4 panels"], ["6", "2×3 · 6 panels"], ["9", "3×3 · 9 panels"]]) {
        const o = el("option", null, lbl); o.value = v; gridSel.appendChild(o);
    }
    gridSel.value = String(state.count || 6);
    gridSel.addEventListener("change", () => { state.count = Number(gridSel.value) || 6; saveState(); renderGrid(); });

    const durSel = el("select", "h3e-select");
    for (const [v, lbl] of [["15", "15 s (1 hop)"], ["20", "20 s (1 hop)"]]) {
        const o = el("option", null, lbl); o.value = v; durSel.appendChild(o);
    }
    durSel.value = String(state.dur || 20);
    durSel.addEventListener("change", () => { state.dur = Number(durSel.value) || 20; saveState(); });

    const paceSel = el("select", "h3e-select");
    for (const [v, lbl] of [["one_take", "1-Take Gimbal"], ["montage", "Multi-Shot Montage"]]) {
        const o = el("option", null, lbl); o.value = v; paceSel.appendChild(o);
    }
    paceSel.value = state.pacing || "one_take";
    paceSel.addEventListener("change", () => { state.pacing = paceSel.value; saveState(); });

    const aspSel = el("select", "h3e-select");
    for (const [v, lbl] of ASPECTS) {
        const o = el("option", null, lbl); o.value = v; aspSel.appendChild(o);
    }
    aspSel.value = state.aspect || "4:3";
    aspSel.addEventListener("change", () => { state.aspect = aspSel.value; saveState(); });

    const arcSel = el("select", "h3e-select");
    arcSel.style.gridColumn = "1 / -1";
    for (const [v, lbl] of DIRECTOR_ARCS) {
        const o = el("option", null, lbl); o.value = v; arcSel.appendChild(o);
    }
    arcSel.value = state.director_arc || "auto";
    arcSel.addEventListener("change", () => { state.director_arc = arcSel.value; saveState(); });

    cfgGrid.append(gridSel, durSel, paceSel, aspSel, arcSel);

    const engRow = el("div");
    engRow.style.cssText = "display:grid;grid-template-columns:minmax(0,1fr) 92px;gap:6px;";
    const profSel = el("select", "h3e-select");
    const defaultProfOpt = el("option", null, state.profile || "qwen_viggle_6step");
    defaultProfOpt.value = state.profile || "qwen_viggle_6step";
    profSel.appendChild(defaultProfOpt);
    profSel.addEventListener("change", () => { state.profile = profSel.value; saveState(); });

    const mpSel = el("select", "h3e-select");
    for (const stop of (IMAGE_MP_STOPS || [["0", "MP: Auto"], ["1", "1 MP"], ["1.5", "1.5 MP"], ["2", "2 MP"]])) {
        const [v, lbl] = Array.isArray(stop) ? stop : [String(stop), `${stop} MP`];
        const o = el("option", null, lbl); o.value = String(v); mpSel.appendChild(o);
    }
    mpSel.value = String(state.mp || "1.5");
    mpSel.addEventListener("change", () => { state.mp = Number(mpSel.value) || 1.5; saveState(); });
    engRow.append(profSel, mpSel);

    const chainLbl = el("label", "h3e-check");
    const chainChk = el("input");
    chainChk.type = "checkbox";
    chainChk.checked = state.chain_room !== false;
    chainChk.addEventListener("change", () => { state.chain_room = chainChk.checked; saveState(); renderGrid(); });
    chainLbl.append(chainChk, el("span", null, " Chain Panel 1 → <IMAGE2> Room Anchor"));

    const stampLbl = el("label", "h3e-check");
    const stampChk = el("input");
    stampChk.type = "checkbox";
    stampChk.checked = state.burn_stamps !== false;
    stampChk.addEventListener("change", () => { state.burn_stamps = stampChk.checked; saveState(); });
    stampLbl.append(stampChk, el("span", null, " Burn 1/N timestamps & captions on stitch"));

    const existWrap = el("div");
    existWrap.style.cssText = "display:flex;flex-direction:column;gap:4px;padding-top:6px;border-top:1px solid rgba(255,255,255,0.1);";
    existWrap.appendChild(el("div", "h3e-hint", "Or pick existing Storyboard Sheet (skip Steps 1–3)"));
    const existPick = createPicker({
        kind: "image",
        title: "Pick an already-stitched or uploaded storyboard sheet to run Step 4 directly",
        get: () => state.stitched_file || "",
        set: (v) => {
            state.stitched_file = v || "";
            if (v && !state.stitched_desc) state.stitched_desc = `Storyboard: ${v}`;
            saveState();
            syncStitchPreview();
        },
    });
    existWrap.appendChild(existPick.root);

    const stitchPrev = el("div");
    stitchPrev.style.cssText = "display:none;flex-direction:column;gap:4px;padding-top:6px;border-top:1px solid rgba(255,255,255,0.1);";
    const stitchPrevLbl = el("div", "h3e-hint", "Stitched Storyboard Sheet");
    const stitchPrevImg = document.createElement("img");
    stitchPrevImg.style.cssText = "width:100%;max-height:190px;object-fit:contain;border-radius:6px;border:1px solid rgba(255,255,255,0.14);background:#0b0b0d;";
    stitchPrev.append(stitchPrevLbl, stitchPrevImg);

    const dialSels = {};
    function makeDialSelect(key, placeholder) {
        const sel = el("select", "h3e-select");
        const o0 = el("option", null, placeholder);
        o0.value = "";
        sel.appendChild(o0);
        sel.value = state.dials[key] || "";
        sel.addEventListener("change", () => {
            state.dials[key] = sel.value || "";
            saveState();
        });
        dialSels[key] = { sel, placeholder };
        return sel;
    }

    const lookWrap = el("div");
    lookWrap.style.cssText = "display:flex;flex-direction:column;gap:5px;padding-top:6px;border-top:1px solid rgba(255,255,255,0.1);";
    const lookHead = el("div");
    lookHead.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:6px;";
    lookHead.appendChild(el("div", "h3e-hint", "Board Look & Staging (Step 1 + Step 4)"));
    const resetDialsBtn = button("Reset", "Clear all storyboard Scribe dials", () => {
        state.dials = {};
        for (const k of Object.keys(dialSels)) dialSels[k].sel.value = "";
        soundSel.value = "auto";
        talkSel.value = "silent";
        povSel.value = "off";
        motionSel.value = "brisk";
        saveState();
    }, "h3e-btn");
    resetDialsBtn.style.cssText = "padding:1px 7px;font-size:10.5px;";
    lookHead.appendChild(resetDialsBtn);
    const lookGrid = el("div");
    lookGrid.style.cssText = "display:grid;grid-template-columns:1fr 1fr;gap:5px;";
    lookGrid.append(
        makeDialSelect("style", "Style · Auto"),
        makeDialSelect("light", "Light · Auto"),
        makeDialSelect("place", "Place · Auto"),
        makeDialSelect("wardrobe", "Wardrobe · Auto"),
        makeDialSelect("pose", "Dance / Pose · Auto"),
        makeDialSelect("explicit", "Explicit · Off"),
    );
    lookWrap.append(lookHead, lookGrid);

    left.append(pickRow, briefLbl, briefInp, cfgGrid, engRow, chainLbl, stampLbl, existWrap, stitchPrev, lookWrap);

    /* -- RIGHT COLUMN: Actions, Status, Live Panel Grid, Editor ----------- */
    const right = el("div");
    right.style.cssText = "display:flex;flex-direction:column;gap:8px;min-width:0;";
    body.appendChild(right);

    const actRow = el("div");
    actRow.style.cssText = "display:flex;flex-wrap:wrap;gap:6px;align-items:center;";
    const planBtn = button("✦ 1. Plan Panels (Scribe)", "Vision <IMAGE1> (+ <IMAGE2>) and plan N sequential Qwen i2i prompts", () => runPlan(), "h3e-btn");
    const paintAllBtn = button("🎨 2. Paint All (Qwen)", "Paint all panels sequentially with Qwen 2.1 / RedQW / Viggle i2i", () => runPaintAll(), "h3e-btn h3e-btn-accent");
    const stopBtn = button("■ Stop", "Stop painting after current panel finishes", () => { stopFlag = true; setBanner(statusEl, "Stopping after active panel…", "hint"); }, "h3e-btn");
    stopBtn.disabled = true;
    const stitchBtn = button("⊞ 3. Stitch Sheet → h3_refs", "Stitch painted panels into a storyboard sheet and save to Reference Bible (role: storyboard)", () => runStitch(), "h3e-btn");
    const wireBtn = button("✦ 4. Write H3 Prompt (Scribe)", "Wire stitched sheet as <Picture 1>, run Scribe right here, and auto-apply the H3 prompt to Script", () => runWriteH3(), "h3e-btn h3e-btn-accent");
    wireBtn.disabled = !state.stitched_file;
    actRow.append(planBtn, paintAllBtn, stopBtn, stitchBtn, wireBtn);

    const statusEl = el("div", "h3e-note");
    statusEl.style.display = "none";

    const gridEl = el("div");
    gridEl.style.cssText = "display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;";

    const editWrap = el("div");
    editWrap.style.cssText = "display:flex;flex-direction:column;gap:5px;padding:8px 10px;border:1px solid var(--h3-border-soft,rgba(255,255,255,0.12));border-radius:8px;background:rgba(0,0,0,0.22);";
    const editHead = el("div");
    editHead.style.cssText = "display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;font-size:11.5px;";
    const editLbl = el("span", null, "Select a panel to inspect or edit its Qwen i2i prompt");
    const rerollOneBtn = button("↻ Reroll This Panel", "Repaint only the selected panel with a fresh seed", () => runPaintSingle(state.selected || 0, true), "h3e-btn");
    rerollOneBtn.style.padding = "3px 9px";
    rerollOneBtn.style.fontSize = "11px";
    editHead.append(editLbl, rerollOneBtn);
    const editPrompt = el("textarea", "h3e-json");
    editPrompt.rows = 3;
    editPrompt.placeholder = "Selected panel Qwen i2i prompt…";
    editPrompt.addEventListener("input", () => {
        const p = (state.panels || [])[state.selected || 0];
        if (p) { p.prompt = editPrompt.value; saveState(); }
    });
    editWrap.append(editHead, editPrompt);

    const h3Wrap = el("div");
    h3Wrap.style.cssText = "display:flex;flex-direction:column;gap:5px;padding:8px 10px;border:1px solid var(--h3-border-soft,rgba(255,255,255,0.12));border-radius:8px;background:rgba(0,0,0,0.22);";
    const h3Head = el("div");
    h3Head.style.cssText = "display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:6px;font-size:11.5px;";
    const h3Lbl = el("span", null, "Step 4 · H3 Storyboard Prompt (auto-wired to <Picture 1> + Script)");
    const h3Btns = el("div");
    h3Btns.style.cssText = "display:flex;flex-wrap:wrap;gap:5px;";
    const applyScriptBtn = button("✓ Apply to Script", "Write this H3 prompt + <Picture 1> storyboard ref to the node", () => {
        if (!h3PromptBox.value.trim()) return;
        wireSheetRef();
        writePrompt(node, h3PromptBox.value.trim());
        onChange?.();
        setBanner(statusEl, "Applied H3 storyboard prompt + <Picture 1> to Script.", "hint");
    }, "h3e-btn");
    applyScriptBtn.style.padding = "3px 9px";
    applyScriptBtn.style.fontSize = "11px";
    const openRunBtn = button("▶ Open Run", "Switch to Run tab to queue this storyboard render", () => { onOpenRun?.(); }, "h3e-btn h3e-btn-accent");
    openRunBtn.style.padding = "3px 9px";
    openRunBtn.style.fontSize = "11px";
    const openWriteBtn = button("Open Write Tab", "Optional: open full Scribe Write tab to tweak dials", () => { wireSheetRef(); onOpenWrite?.(); }, "h3e-btn");
    openWriteBtn.style.padding = "3px 9px";
    openWriteBtn.style.fontSize = "11px";
    h3Btns.append(applyScriptBtn, openRunBtn, openWriteBtn);
    h3Head.append(h3Lbl, h3Btns);
    const h3PromptBox = el("textarea", "h3e-json");
    h3PromptBox.rows = 6;
    h3PromptBox.placeholder = "Click ✦ 4. Write H3 Prompt (Scribe) after stitching — your finished H3 Ref2VA storyboard prompt appears here and auto-applies to Script…";
    h3PromptBox.value = state.h3_prompt || "";
    h3PromptBox.addEventListener("input", () => { state.h3_prompt = h3PromptBox.value; saveState(); });
    h3Wrap.append(h3Head, h3PromptBox);

    /* Bottom H3 Motion, Audio & POV Bar (drives Step 4 + POV on Step 1) */
    const h3Bar = el("div");
    h3Bar.style.cssText = "display:grid;grid-template-columns:minmax(0,1.25fr) minmax(0,1.15fr) repeat(4,minmax(82px,0.75fr));gap:6px;padding:7px 10px;border:1px solid var(--h3-border-soft,rgba(255,255,255,0.12));border-radius:8px;background:rgba(0,0,0,0.22);align-items:center;";
    const musicSel = makeDialSelect("music", "Music · Auto");
    const ambSel = makeDialSelect("ambience", "Ambience · Auto");

    const soundSel = el("select", "h3e-select");
    for (const [v, lbl] of [["auto", "Sound: Auto"], ["foley", "Sound: Foley"], ["bgm", "Sound: BGM"], ["quiet", "Sound: Quiet"]]) {
        const o = el("option", null, lbl); o.value = v; soundSel.appendChild(o);
    }
    soundSel.value = state.dials.sound_mode || "auto";
    soundSel.addEventListener("change", () => { state.dials.sound_mode = soundSel.value; saveState(); });

    const talkSel = el("select", "h3e-select");
    for (const [v, lbl] of [["silent", "Talk: Silent"], ["auto", "Talk: Auto"], ["quotes", "Talk: Quotes"]]) {
        const o = el("option", null, lbl); o.value = v; talkSel.appendChild(o);
    }
    talkSel.value = state.dials.talk_mode || "silent";
    talkSel.addEventListener("change", () => { state.dials.talk_mode = talkSel.value; saveState(); });

    const povSel = el("select", "h3e-select");
    for (const [v, lbl] of [["off", "POV: Off"], ["male", "POV: Male"], ["female", "POV: Female"]]) {
        const o = el("option", null, lbl); o.value = v; povSel.appendChild(o);
    }
    povSel.value = state.dials.pov || "off";
    povSel.addEventListener("change", () => { state.dials.pov = povSel.value; saveState(); });

    const motionSel = el("select", "h3e-select");
    for (const [v, lbl] of [["slow", "Tempo: Slow"], ["natural", "Tempo: Nat"], ["brisk", "Tempo: Brisk"], ["max", "Tempo: Max"]]) {
        const o = el("option", null, lbl); o.value = v; motionSel.appendChild(o);
    }
    motionSel.value = state.dials.motion || "brisk";
    motionSel.addEventListener("change", () => { state.dials.motion = motionSel.value; saveState(); });

    h3Bar.append(musicSel, ambSel, soundSel, talkSel, povSel, motionSel);

    right.append(actRow, statusEl, gridEl, editWrap, h3Wrap, h3Bar);

    async function loadCaps() {
        if (capsLoaded || typeof fetch !== "function") return;
        capsLoaded = true;
        try {
            const r = await fetch(CAPS_URL);
            const j = await r.json();
            const list = Array.isArray(j?.image_profiles) ? j.image_profiles : [];
            if (!list.length) return;
            profSel.textContent = "";
            for (const p of list) {
                const o = el("option", null, p.label || p.id);
                o.value = p.id;
                profSel.appendChild(o);
            }
            const curOk = list.some((p) => p.id === state.profile);
            state.profile = curOk ? state.profile : (list.find((p) => p.ready)?.id || j.default_image_profile || list[0].id);
            profSel.value = state.profile;
        } catch (_) { /* keep fallback */ }
    }

    async function loadScribeOptions() {
        if (optsLoaded || typeof fetch !== "function") return;
        optsLoaded = true;
        try {
            const r = await fetch(OPTIONS_URL);
            const j = await r.json();
            const cat = j?.catalog || {};
            for (const [key, { sel, placeholder }] of Object.entries(dialSels)) {
                const opts = Array.isArray(cat[key]) ? cat[key] : [];
                if (!opts.length) continue;
                const savedVal = state.dials[key] || "";
                sel.textContent = "";
                const o0 = el("option", null, placeholder);
                o0.value = "";
                sel.appendChild(o0);
                const groups = new Map();
                for (const opt of opts) {
                    const g = String(opt.group || "").trim();
                    if (!groups.has(g)) groups.set(g, []);
                    groups.get(g).push(opt);
                }
                for (const [gName, gOpts] of groups.entries()) {
                    const container = gName ? document.createElement("optgroup") : sel;
                    if (gName) { container.label = gName; sel.appendChild(container); }
                    for (const opt of gOpts) {
                        const o = el("option", null, opt.label || opt.id);
                        o.value = opt.id;
                        container.appendChild(o);
                    }
                }
                sel.value = savedVal;
            }
        } catch (_) { /* keep empty fallback */ }
    }

    function hydrateSheetFromRefs() {
        if (state.stitched_file) return;
        try {
            const rp = readRefs(node);
            const refs = Array.isArray(rp?.refs) ? rp.refs.filter((x) => x && x.file) : [];
            const r1 = refs.find((x) => {
                const f = String(x.file || "");
                const t = String(x.tag || "");
                const d = String(x.desc || "");
                return /^storyboard_/i.test(f) || /^sb_/i.test(t) || /^storyboard:/i.test(d);
            });
            if (r1) {
                state.stitched_file = String(r1.file || "");
                state.stitched_desc = String(r1.desc || "") || `Storyboard: ${state.stitched_file}`;
                existPick.render();
            }
        } catch (_) {}
    }

    function syncStitchPreview() {
        hydrateSheetFromRefs();
        if (state.stitched_file) {
            stitchPrev.style.display = "flex";
            stitchPrevLbl.textContent = `Stitched: ${state.stitched_file} (role: storyboard)`;
            stitchPrevImg.src = `/view?filename=${encodeURIComponent(state.stitched_file)}&subfolder=h3_refs&type=input&t=${Date.now()}`;
            wireBtn.disabled = false;
        } else {
            stitchPrev.style.display = "none";
            wireBtn.disabled = true;
        }
    }

    function renderGrid() {
        const count = Number(state.count || 6);
        gridEl.style.gridTemplateColumns = count <= 4 ? "repeat(2,minmax(0,1fr))" : "repeat(3,minmax(0,1fr))";
        gridEl.textContent = "";
        const panels = Array.isArray(state.panels) ? state.panels : [];
        if (!panels.length) {
            const empty = el("div", "h3e-hint", "Pick <IMAGE1> on the left, enter a brief, and click ✦ 1. Plan Panels (Scribe).");
            empty.style.cssText = "grid-column:1 / -1;padding:22px 12px;text-align:center;border:1px dashed rgba(255,255,255,0.14);border-radius:8px;";
            gridEl.appendChild(empty);
            editLbl.textContent = "No panels planned yet";
            editPrompt.value = "";
            rerollOneBtn.disabled = true;
            syncStitchPreview();
            return;
        }
        if ((state.selected || 0) >= panels.length) state.selected = 0;
        panels.forEach((p, idx) => {
            const isSel = idx === (state.selected || 0);
            const tile = el("div");
            tile.style.cssText = `cursor:pointer;border:1px solid ${isSel ? "var(--h3-accent,#d4a84b)" : "rgba(255,255,255,0.14)"};border-radius:8px;overflow:hidden;background:rgba(0,0,0,0.3);display:flex;flex-direction:column;`;
            tile.addEventListener("click", () => { state.selected = idx; renderGrid(); });

            const thumb = el("div");
            thumb.style.cssText = "position:relative;height:164px;display:flex;align-items:center;justify-content:center;background:#080808;overflow:hidden;";
            if (p.file) {
                const img = document.createElement("img");
                img.src = `/view?filename=${encodeURIComponent(p.file)}&subfolder=h3_refs&type=input&t=${p.seed || 1}`;
                img.style.cssText = "width:100%;height:100%;object-fit:contain;display:block;";
                thumb.appendChild(img);
            } else {
                const txtWrap = el("div");
                txtWrap.style.cssText = "padding:26px 10px 8px 10px;display:flex;flex-direction:column;gap:4px;width:100%;height:100%;justify-content:center;box-sizing:border-box;";
                const st = el("div", null, p.painting ? "⏳ Painting…" : (p.shot || `Panel ${idx + 1}`));
                st.style.cssText = "font-size:12px;font-weight:600;color:var(--h3-text,#eee);";
                const pr = el("div", null, p.caption || String(p.prompt || "").slice(0, 110));
                pr.style.cssText = "font-size:10.5px;line-height:1.35;opacity:0.78;display:-webkit-box;-webkit-line-clamp:4;-webkit-box-orient:vertical;overflow:hidden;";
                txtWrap.append(st, pr);
                thumb.appendChild(txtWrap);
            }
            const badge = el("span", null, `${idx + 1}/${panels.length} · ${p.ts_label || ""}`);
            badge.style.cssText = "position:absolute;top:5px;left:5px;font-size:10px;padding:1px 6px;border-radius:4px;background:rgba(0,0,0,0.78);color:#fff;font-family:monospace;";
            const useChainP1 = idx > 0 && state.chain_room;
            const refTag = el("span", null, useChainP1 ? "<img1>+P1" : (state.image2 ? "<img1>+<img2>" : "<img1>"));
            refTag.style.cssText = "position:absolute;top:5px;right:5px;font-size:9.5px;padding:1px 5px;border-radius:4px;background:rgba(0,0,0,0.72);color:#cbd5e1;font-family:monospace;";
            thumb.append(badge, refTag);

            const footer = el("div", null, `${p.shot || `Shot ${idx + 1}`}${p.caption ? " — " + p.caption : ""}`);
            footer.style.cssText = "padding:5px 8px;font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;border-top:1px solid rgba(255,255,255,0.08);opacity:0.9;";
            tile.append(thumb, footer);
            gridEl.appendChild(tile);
        });
        const cur = panels[state.selected || 0];
        const selChainP1 = (state.selected || 0) > 0 && state.chain_room;
        const refLbl = selChainP1 ? "<image1> + Panel 1" : (state.image2 ? "<image1> + <image2>" : "<image1>");
        editLbl.textContent = `Panel ${(state.selected || 0) + 1}/${panels.length} · ${cur.ts_label || ""} (${cur.shot || ""}) · ${refLbl}`;
        editPrompt.value = cur.prompt || "";
        rerollOneBtn.disabled = busy;
        syncStitchPreview();
    }

    async function runPlan() {
        if (busy) return;
        const img1 = String(state.image1 || "").trim();
        if (!img1) {
            setBanner(statusEl, "Pick or drop a character photo in <IMAGE1> first.", "error");
            return;
        }
        busy = true;
        planBtn.disabled = true;
        planBtn.textContent = "⏳ Planning…";
        setBanner(statusEl, "Scribe VLM planning sequential Qwen i2i panels…", "hint");
        try {
            const r = await fetch(PLAN_URL, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    image1: img1,
                    image2: String(state.image2 || "").trim(),
                    brief: String(briefInp.value || "").trim(),
                    count: Number(state.count || 6),
                    duration_s: Number(state.dur || 20),
                    pacing: state.pacing || "one_take",
                    director_arc: state.director_arc || "auto",
                    chain_room: Boolean(state.chain_room),
                    flavors: {
                        style: state.dials.style || "",
                        light: state.dials.light || "",
                        place: state.dials.place || "",
                        wardrobe: state.dials.wardrobe || "",
                        pose: state.dials.pose || "",
                        explicit: state.dials.explicit || "",
                        pov: state.dials.pov && state.dials.pov !== "off" ? state.dials.pov : "",
                    },
                }),
            });
            const j = await r.json();
            if (!r.ok || !j.ok) throw new Error(j.error || "Storyboard plan failed.");
            state.panels = (j.panels || []).map((p) => ({ ...p, file: "", seed: 0, painting: false }));
            state.selected = 0;
            state.stitched_file = "";
            saveState();
            renderGrid();
            setBanner(statusEl, `Planned ${state.panels.length} panels (${j.title || "Storyboard"}). Inspect/edit any prompt, then click 🎨 2. Paint All (Qwen).`, "hint");
        } catch (err) {
            setBanner(statusEl, String(err), "error");
        } finally {
            busy = false;
            planBtn.disabled = false;
            planBtn.textContent = "✦ 1. Plan Panels (Scribe)";
            renderGrid();
        }
    }

    async function runPaintSingle(idx, reroll = false) {
        const panels = state.panels || [];
        if (idx < 0 || idx >= panels.length) return false;
        const img1 = String(state.image1 || "").trim();
        if (!img1) {
            setBanner(statusEl, "Pick <IMAGE1> first.", "error");
            return false;
        }
        const p = panels[idx];
        p.painting = true;
        renderGrid();
        try {
            const p2File = (idx > 0 && state.chain_room && panels[0]?.file) ? panels[0].file : String(state.image2 || "").trim();
            const refs = [img1, p2File].filter(Boolean);
            const slug = slugOf(img1, "sb");
            const activeProf = profSel.value || state.profile || "qwen_viggle_6step";
            const mpVal = Number(mpSel.value || state.mp || 1.5) || 1.5;
            const seedUse = (reroll || !Number(p.seed)) ? Math.floor(100000 + Math.random() * 899999999) : Number(p.seed);
            let finalPrompt = String(p.prompt || "").trim() || `Cinematic shot of <image1>, ${p.caption || p.shot || ""}`;
            // Prevent Qwen-Image-Edit from freezing/cloning <image2>'s pose or referencing a missing <image2>.
            finalPrompt = finalPrompt.replace(/,?\s*(?:environment(?:\s+and\s+\w+)?|wardrobe|lighting|scene)?\s*locked\s+to\s+<image\s*2>\.?/gi, "");
            if (!p2File) {
                finalPrompt = finalPrompt.replace(/,?\s*(?:matching|from|of|in|set\s+in)\s+(?:ONLY\s+the\s+[^,.]*\s+of\s+)?<image\s*2>\.?/gi, "");
                finalPrompt = finalPrompt.replace(/<image\s*2>/gi, "the scene");
            }
            finalPrompt = finalPrompt.replace(/\s{2,}/g, " ").replace(/\s+([,.])/g, "$1").trim();
            const res = await runForgeGraph({
                kind: "image",
                profile_id: activeProf,
                prompt: finalPrompt,
                ref_files: refs,
                aspect: state.aspect || "4:3",
                megapixels: mpVal,
                seed: seedUse,
                filename_prefix: `mv_forge/sb_${slug}_p${idx + 1}`,
            }, {
                onStatus: (m) => setBanner(statusEl, `Panel ${idx + 1}/${panels.length}: ${m}`, "hint"),
                onProgress: (v, max) => setBanner(statusEl, `Painting Panel ${idx + 1}/${panels.length} (${v}/${max})…`, "hint"),
            });
            const destName = `sb_${slug}_p${idx + 1}_${Date.now() % 100000}.png`;
            const imp = await fetch("/h3_ref_chain/mv/import_output", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    filename: res.file.filename,
                    subfolder: res.file.subfolder || "",
                    output_type: res.file.type || "output",
                    dest_name: destName,
                    kind: "image",
                    tag: `sb_${slug}_p${idx + 1}`,
                    desc: String(p.caption || p.shot || "").slice(0, 140),
                    role: "cast",
                    register_bible: false,
                }),
            });
            const ij = await imp.json();
            if (!imp.ok || !ij.ok) throw new Error(ij.error || "Import panel failed.");
            p.file = ij.filename;
            p.seed = res.meta?.seed || seedUse || 1;
            p.painting = false;
            saveState();
            renderGrid();
            return true;
        } catch (err) {
            p.painting = false;
            renderGrid();
            setBanner(statusEl, `Panel ${idx + 1} failed: ${err}`, "error");
            return false;
        }
    }

    async function runPaintAll() {
        if (busy) return;
        const panels = state.panels || [];
        if (!panels.length) {
            setBanner(statusEl, "Click ✦ 1. Plan Panels (Scribe) first.", "error");
            return;
        }
        busy = true;
        stopFlag = false;
        paintAllBtn.disabled = true;
        planBtn.disabled = true;
        stopBtn.disabled = false;
        try {
            let done = 0;
            for (let i = 0; i < panels.length; i++) {
                if (stopFlag) break;
                const ok = await runPaintSingle(i, false);
                if (!ok) break;
                done++;
            }
            setBanner(statusEl, stopFlag
                ? `Stopped after ${done}/${panels.length} panel(s).`
                : `Painted ${done}/${panels.length} panels. Click ⊞ 3. Stitch Sheet → h3_refs.`, "hint");
        } finally {
            busy = false;
            paintAllBtn.disabled = false;
            planBtn.disabled = false;
            stopBtn.disabled = true;
            renderGrid();
        }
    }

    async function runStitch() {
        if (busy) return;
        const panels = (state.panels || []).filter((p) => p.file);
        if (!panels.length) {
            setBanner(statusEl, "Paint panels first before stitching.", "error");
            return;
        }
        busy = true;
        stitchBtn.disabled = true;
        setBanner(statusEl, "Stitching storyboard sheet…", "hint");
        try {
            const cols = panels.length <= 4 ? 2 : 3;
            const rows = Math.max(1, Math.ceil(panels.length / cols));
            const slug = slugOf(state.image1 || "sb", "sb");
            const r = await fetch(STITCH_URL, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    files: panels.map((p) => p.file),
                    ts_labels: panels.map((p) => p.ts_label || ""),
                    captions: panels.map((p) => p.caption || p.shot || ""),
                    cols,
                    rows,
                    burn_stamps: state.burn_stamps !== false,
                    name: slug,
                    brief: String(briefInp.value || "").trim(),
                }),
            });
            const rawTxt = await r.text();
            let j = null;
            try { j = JSON.parse(rawTxt); } catch (_) { throw new Error(`Stitch HTTP ${r.status}: ${rawTxt.slice(0, 180)}`); }
            if (!r.ok || !j?.ok) throw new Error(j?.error || "Stitch failed.");
            state.stitched_file = j.filename;
            state.stitched_desc = j.bank_item?.desc || `Storyboard: ${rows}x${cols} ${panels.length}-panel sheet.`;
            saveState();
            syncStitchPreview();
            setBanner(statusEl, `Stitched ${j.filename} (${j.width}×${j.height}) & saved to Ref Bible (role: storyboard). Click ✦ 4. Write H3 Prompt (Scribe)!`, "hint");
        } catch (err) {
            setBanner(statusEl, String(err), "error");
        } finally {
            busy = false;
            stitchBtn.disabled = false;
        }
    }

    function wireSheetRef() {
        if (!state.stitched_file) return null;
        const slug = slugOf(state.stitched_file, "sb");
        const plan = {
            refs: [{
                slot: 1,
                tag: `sb_${slug}`,
                file: state.stitched_file,
                retention: "reference",
                desc: state.stitched_desc || `Storyboard: ${state.stitched_file}`,
                voice: "",
            }],
            subjects: {},
        };
        writeRefs(node, plan);
        onChange?.();
        return plan;
    }

    async function runWriteH3() {
        if (busy || !state.stitched_file) return;
        const refPlanObj = wireSheetRef();
        if (!refPlanObj) return;
        busy = true;
        wireBtn.disabled = true;
        wireBtn.textContent = "⏳ Writing H3…";
        setBanner(statusEl, "Scribe reading stitched storyboard sheet (<Picture 1>) and writing H3 Ref2VA prompt…", "hint");
        try {
            const panelLines = (state.panels || []).map((p, i) =>
                `${i + 1}/${state.panels.length} (${p.ts_label || ""}) ${p.shot || ""}: ${p.caption || ""}`.trim()
            ).join("\n");
            const fullBrief = [
                String(briefInp.value || "").trim(),
                panelLines ? `Storyboard panel progression:\n${panelLines}` : "",
            ].filter(Boolean).join("\n\n");
            const r = await fetch(WRITE_URL, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    stage: "fast",
                    brief: fullBrief || "Render the stitched storyboard sheet smoothly in live action.",
                    duration: `${Number(state.dur) || 20} s`,
                    ref_plan: JSON.stringify(refPlanObj),
                    flavors: {
                        shot_mode: state.pacing === "one_take" ? "one_take" : "multi",
                        cut_count: state.pacing === "one_take" ? "1" : "auto",
                        eye_scan: true,
                        double_knot: true,
                        kinetic_flow: true,
                        auto_wake: true,
                        ...(state.dials.style ? { style: state.dials.style } : {}),
                        ...(state.dials.light ? { light: state.dials.light } : {}),
                        ...(state.dials.place ? { place: state.dials.place } : {}),
                        ...(state.dials.wardrobe ? { wardrobe: state.dials.wardrobe } : {}),
                        ...(state.dials.pose ? { pose: state.dials.pose } : {}),
                        ...(state.dials.explicit ? { explicit: state.dials.explicit } : {}),
                        ...(state.dials.music ? { music: state.dials.music } : {}),
                        ...(state.dials.ambience ? { ambience: state.dials.ambience } : {}),
                        ...(state.dials.sound_mode && state.dials.sound_mode !== "auto" ? { sound_mode: state.dials.sound_mode } : {}),
                        talk_mode: state.dials.talk_mode || "silent",
                        ...(state.dials.pov && state.dials.pov !== "off" ? { pov: state.dials.pov } : {}),
                        motion: state.dials.motion || "brisk",
                    },
                }),
            });
            const rawTxt = await r.text();
            let j = null;
            try { j = JSON.parse(rawTxt); } catch (_) { throw new Error(`Write HTTP ${r.status}: ${rawTxt.slice(0, 180)}`); }
            if (!r.ok) throw new Error(j?.error || `Scribe write HTTP ${r.status}`);
            const outPrompt = String(j?.block || j?.prompt || j?.text || "").trim();
            if (!outPrompt) throw new Error(j?.error || (j?.errors || []).join("; ") || "Scribe returned an empty prompt.");
            state.h3_prompt = outPrompt;
            h3PromptBox.value = outPrompt;
            writePrompt(node, outPrompt);
            saveState();
            onChange?.();
            setBanner(statusEl, "H3 Storyboard prompt written & auto-applied to Script (<Picture 1> wired). Click ▶ Open Run to render!", "hint");
        } catch (err) {
            setBanner(statusEl, String(err), "error");
        } finally {
            busy = false;
            wireBtn.disabled = !state.stitched_file;
            wireBtn.textContent = "✦ 4. Write H3 Prompt (Scribe)";
        }
    }

    function render() {
        loadCaps();
        loadScribeOptions();
        p1Pick.render();
        p2Pick.render();
        existPick.render();
        renderGrid();
    }

    render();
    return { root, render };
}
