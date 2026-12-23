/* SANDTIE UI FACADE (js/editor/sandtie_ui.js)
 *
 * Clean facade assembling `createSandTieCore` from the 4 focused modules:
 *   - `./sandtie_state.js`   (schema, presets, codecs, undo stack, setSandTieDials)
 *   - `./sandtie_dials.js`   (19-dial popovers, quick search, combos, perf cards)
 *   - `./sandtie_bible.js`   (Reference Bible, clip extractor/inspector, dialogue_lock)
 *   - `./sandtie_preview.js` (summary strip, slide-over drawer, writer calls)
 *
 * Preserves all public exports for `standard_writer.js`, `sandtie_node_ui.js`,
 * `video_swap.js`, and the Write tab.
 */
import { el, button, widgetByName } from "./widget_utils.js";
import {
    BUILTIN_DIAL_COMBOS as _BUILTIN_DIAL_COMBOS,
    SANDTIE_OPTIONS_URL,
    getSharedCatalog,
    setSharedCatalog,
    readRigState as _readRigState,
    patchRigState as _patchRigState,
    h3FormatCodeFromLabel as _h3FormatCodeFromLabel,
    setSandTieDials as _setSandTieDials,
} from "./sandtie_state.js";
import { createSandTieCore } from "./sandtie_preview.js";

export const BUILTIN_DIAL_COMBOS = _BUILTIN_DIAL_COMBOS;

export function readRigState(node) {
    return _readRigState(node);
}

export function patchRigState(node, patch) {
    return _patchRigState(node, patch);
}

export function h3FormatCodeFromLabel(fmtVal) {
    return _h3FormatCodeFromLabel(fmtVal);
}

export function setSandTieDials(node, patch, opts) {
    return _setSandTieDials(node, patch, opts);
}

export function mountPersonalStudio(node, ctx) {
    return mountSandTieInStandard(node, ctx);
}

export function mountSandTieInStandard(node, ctx) {
    const planBtn = ctx.row?.querySelectorAll("button")?.[0] || null;
    const writeBtn = ctx.row?.querySelectorAll("button")?.[1] || null;
    const acceptBtn = ctx.row?.querySelectorAll("button")?.[2] || null;
    const hopTargetSel = ctx.row?.querySelector("select") || null;
    const sendHopBtn = ctx.row?.querySelectorAll("button")?.[3] || null;

    return createSandTieCore(node, {
        mountBody: ctx.body,
        briefEl: ctx.brief,
        planBox: ctx.planBox,
        blockBox: ctx.blockBox,
        say: ctx.say,
        saveDraft: ctx.saveDraft,
        getDurationLabel: () => String(widgetByName(node, "duration")?.value || "10 s"),
        getAspect: () => String(widgetByName(node, "aspect")?.value || widgetByName(node, "aspect_ratio")?.value || "16:9"),
        getRefPlan: () => String(widgetByName(node, "ref_plan")?.value || ""),
        setRefPlan: (v) => {
            const w = widgetByName(node, "ref_plan");
            if (w) {
                w.value = v;
                try { w.callback?.(v, node.graph?.canvas, node); } catch (_) {}
            }
            try { (node._h3Editor?.rail || node._h3Editor?.refRail)?.render?.(); } catch (_) {}
            try { ctx.onRefsChanged?.(); } catch (_) {}
        },
        getStartImage: ctx.startImage,
        getVoiceFiles: ctx.voiceFiles,
        previousHopContext: ctx.previousHopContext,
        setBusyState: ctx.setBusyState,
        isBusy: ctx.isBusy,
        onOpenSwap: ctx.onOpenSwap,
        standalone: false,
        onDialsChanged: ctx.onDialsChanged,
        legacyButtons: {
            beforeEl: ctx.row,
            row: ctx.row,
            planBtn,
            writeBtn,
            acceptBtn,
            hopTargetSel,
            sendHopBtn,
            planCol: ctx.planBox?.parentElement || null,
            blockCol: ctx.blockBox?.parentElement || null,
        },
    });
}

export function mountSandTieStandalone(node, mountEl, { onSyncOutputs } = {}) {
    mountEl.textContent = "";
    const initState = readRigState(node);
    const status = el("div", "h3e-note h3e-writer-status");
    status.style.display = "none";
    const briefEl = el("textarea", "h3e-json");
    briefEl.rows = 2;
    briefEl.placeholder = "Describe the scene brief: who, where, what they do, camera, dialogue…";
    briefEl.value = String(widgetByName(node, "brief")?.value || "");

    const planBox = el("textarea", "h3e-json");
    planBox.rows = 8;
    planBox.value = initState.storyboard_out || "";
    const blockBox = el("textarea", "h3e-json");
    blockBox.rows = 12;
    blockBox.value = initState.prompt_out || "";

    const split = el("div", "h3e-standard-grid");
    const c1 = el("div", "h3e-standard-col");
    c1.append(el("div", "h3e-draft-meta", "Storyboard (Beats):"), planBox);
    const c2 = el("div", "h3e-standard-col");
    c2.append(el("div", "h3e-draft-meta", "H3 Prompt Output:"), blockBox);
    split.append(c1, c2);

    let busy = false;
    const planBtn = button("Plan", "Draft storyboard beats", () => core.runSandTie("plan"));
    const writeBtn = button("Write", "Write full H3 prompt from storyboard", () => core.runSandTie("write"));

    function commitW(name, val) {
        const w = widgetByName(node, name);
        if (!w) return;
        w.value = val;
        try { w.callback?.(val, node.graph?.canvas, node); } catch (_) {}
    }

    function applyOutputs() {
        const txt = blockBox.value.trim();
        commitW("brief", briefEl.value);
        patchRigState(node, {
            storyboard_out: planBox.value,
            prompt_out: txt,
        });
        onSyncOutputs?.(txt);
    }

    const core = createSandTieCore(node, {
        mountBody: mountEl,
        briefEl,
        planBox,
        blockBox,
        say: (txt, kind) => {
            status.style.display = txt ? "" : "none";
            status.className = "h3e-note h3e-writer-status" + (kind === "error" ? " h3e-note-error" : " h3e-note-hint");
            status.textContent = txt || "";
        },
        saveDraft: () => {
            commitW("brief", briefEl.value);
            patchRigState(node, {
                storyboard_out: planBox.value,
                prompt_out: blockBox.value,
            });
        },
        getDurationLabel: () => String(widgetByName(node, "duration")?.value || "10 s"),
        getAspect: () => {
            const wVal = Number(widgetByName(node, "width")?.value || 0);
            const hVal = Number(widgetByName(node, "height")?.value || 0);
            if (wVal > 0 && hVal > 0) return `${wVal}:${hVal}`;
            return String(widgetByName(node, "aspect")?.value || "16:9 landscape");
        },
        getRefPlan: () => readRigState(node).ref_plan_json || "",
        setRefPlan: (v) => patchRigState(node, { ref_plan_json: String(v || "") }),
        getStartImage: () => "",
        getVoiceFiles: () => [],
        previousHopContext: null,
        setBusyState: (v) => { busy = Boolean(v); planBtn.disabled = busy; writeBtn.disabled = busy; },
        isBusy: () => busy,
        standalone: true,
        onApplyStandalone: applyOutputs,
        legacyButtons: { planBtn, writeBtn, planCol: c1, blockCol: c2 },
    });

    mountEl.append(briefEl, status, split);
    return core;
}

export function mountSwapExtras(node, { body, wardInput, beforeEl }) {
    const row = el("div", "h3st-row");
    row.style.margin = "2px 0";
    const talkSel = el("select", "h3e-select");
    talkSel.title = "Optional SandTie Speech style for swapped dialogue";
    const styleSel = el("select", "h3e-select");
    styleSel.title = "Optional SandTie Visual Style overlay";
    const wardSel = el("select", "h3e-select");
    wardSel.title = "Quick wardrobe override from SandTie catalog";

    function fill(sel, placeholder, items) {
        sel.textContent = "";
        const ph = el("option", null, placeholder);
        ph.value = "";
        sel.appendChild(ph);
        for (const it of items || []) {
            const o = el("option", null, it.label);
            o.value = it.id;
            sel.appendChild(o);
        }
    }

    wardSel.addEventListener("change", () => {
        if (!wardSel.value) return;
        const opt = (getSharedCatalog()?.wardrobe || []).find((x) => x.id === wardSel.value);
        if (opt && wardInput) wardInput.value = opt.label;
    });

    row.append(talkSel, styleSel, wardSel);
    if (beforeEl && beforeEl.parentElement === body) body.insertBefore(row, beforeEl);
    else body.appendChild(row);

    const hydrate = (cat) => {
        if (!cat) return;
        fill(talkSel, "Speech: Auto", cat.talkstyle);
        fill(styleSel, "Style: Clip Default", cat.style);
        fill(wardSel, "Wardrobe Quick Pick…", cat.wardrobe);
    };

    const cached = getSharedCatalog();
    if (cached) hydrate(cached);
    else fetch(SANDTIE_OPTIONS_URL).then((r) => r.json()).then((j) => {
        if (j?.catalog) {
            setSharedCatalog(j.catalog);
            hydrate(j.catalog);
        }
    }).catch(() => {});

    const resolveOpt = (key, id) => {
        if (!id) return "";
        const opt = (getSharedCatalog()?.[key] || []).find((x) => x.id === id);
        return opt ? String(opt.prompt || opt.label || "") : "";
    };
    const readFields = () => ({
        sandtie_talkstyle: talkSel.value || "",
        sandtie_style: styleSel.value || "",
        talkstyle_rule: resolveOpt("talkstyle", talkSel.value),
        style_rule: resolveOpt("style", styleSel.value),
    });
    return {
        fields: readFields,
        extraPayload: readFields,
    };
}
