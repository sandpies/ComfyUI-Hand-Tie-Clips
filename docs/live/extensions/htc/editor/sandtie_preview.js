/* The Scribe's core: writer calls, plan / block tools, and where the dials live.
 *
 * In the Standard tab the dials and the Reference Bible sit in a slide-over
 * drawer that is built the first time it opens, so nothing out here may rely on
 * them: a summary strip stands in. In the SandTie PromptRig studio
 * (`standalone === true`) everything is mounted at once.
 */
import { el, button, widgetByName } from "./widget_utils.js";
import {
    HTC_STARTABLE,
    SANDTIE_OPTIONS_URL,
    SANDTIE_WRITE_URL,
    SANDTIE_REFBANK_URL,
    USER_COMBOS_LS,
    BUILTIN_DIAL_COMBOS,
    ALL_DIAL_KEYS,
    getSharedCatalog,
    setSharedCatalog,
    getSharedStatus,
    setSharedStatus,
    h3FormatCodeFromLabel,
    parseMultiValue,
    parseAspectSpec,
    loadNodeFlavors,
    persistNodeFlavors,
    readRefPlanDoc,
    readNodeDialogueLock,
    writeNodeDialogueLock,
    loadPinnedDials,
    createUndoStack,
    clipAnalysisForNode,
    registerCoreOnNode,
} from "./sandtie_state.js";
import { ensureMselStyle, createDialDeck } from "./sandtie_dials.js";
import { createBibleAndClipDeck } from "./sandtie_bible.js";

const DIAL_SHORT_NAMES = {
    camera: "Cam",
    light: "Light",
    style: "Style",
    place: "Place",
    wardrobe: "Wear",
    combat: "Action",
    explicit: "Stage",
    talkstyle: "Speech",
    lens: "Optics",
    colour: "Grade",
    fx: "FX",
    pose: "Pose",
    fetish: "Playbook",
    character: "Cast",
    tv_show: "Genre",
    era: "Era",
    accent: "Accent",
    ambience: "Ambience",
    music: "Music",
};

function resolvePresetDisplayName(flavors) {
    const cid = String(flavors?._active_combo_id || "").trim();
    if (!cid) return "";
    let userList = [];
    try { userList = JSON.parse(localStorage.getItem(USER_COMBOS_LS) || "[]"); } catch {}
    const found = [...userList, ...BUILTIN_DIAL_COMBOS].find((c) => c.id === cid);
    if (!found?.label) return "";
    const short = found.label.replace(/^[^:]+:\s*/, "").trim();
    const same = (k) => parseMultiValue(found.values?.[k]).join() === parseMultiValue(flavors[k]).join();
    return (short.length > 32 ? short.slice(0, 31) + "…" : short)
        + (ALL_DIAL_KEYS.every(same) ? "" : " (edited)");
}

function resolveDialDisplayLabel(dialDeck, key, id) {
    const fromDeck = dialDeck?.getDialItem?.(key, id);
    if (fromDeck?.label) return fromDeck.label;
    const catList = getSharedCatalog()?.[key];
    if (Array.isArray(catList)) {
        const hit = catList.find((x) => x.id === id);
        if (hit?.label) return hit.label;
    }
    return String(id || "").replace(/^(?:style|fx|cam|light|colour|wear|plate)_/, "").replaceAll("_", " ");
}

export function createSandTieCore(node, {
    mountBody,
    briefEl,
    planBox,
    blockBox,
    say: sayPanel,
    saveDraft,
    getDurationLabel,
    getAspect,
    getRefPlan,
    setRefPlan,
    getStartImage,
    getVoiceFiles,
    previousHopContext,
    setBusyState,
    isBusy,
    standalone = false,
    onApplyStandalone = null,
    onDialsChanged = null,
    onOpenSwap = null,
    legacyButtons = null,
}) {
    ensureMselStyle();

    const flavors = loadNodeFlavors(node, standalone);
    const undoStack = createUndoStack(15);
    // Listeners on the document and window outlive this panel unless destroy() drops them.
    const globals = new AbortController();
    const onGlobal = (target, name, fn, opts = {}) =>
        target.addEventListener?.(name, fn, { ...opts, signal: globals.signal });

    const persistFlavors = () => persistNodeFlavors(node, flavors, standalone, onDialsChanged);

    function pushUndoSnapshot() {
        undoStack.push({
            brief: briefEl.value,
            plan: planBox.value,
            block: blockBox.value,
            flavors: JSON.stringify(flavors),
        });
        syncUndoBtn();
    }

    // Null until ensureStudioMounted(): at once in the studio, on the first drawer open in Standard.
    let dialDeck = null;
    let bibleDeck = null;
    let studioMounted = false;
    let drawerOpen = false;
    let drawerBackdrop = null;
    let asideDrawer = null;
    let drawerBody = null;
    let drawerStatus = null;
    // The clip analysis until the drawer is built; the Bible deck owns it from then on.
    let pendingClip = clipAnalysisForNode(node, standalone);
    const currentClip = () => (bibleDeck ? bibleDeck.getExtractedVideoData() : pendingClip);
    function resetClip() {
        pendingClip = null;
        bibleDeck?.resetExtractedClipState();
    }

    // The panel's own status line is behind the open drawer, so messages show in both.
    function say(text, kind) {
        sayPanel(text, kind);
        if (!drawerStatus) return;
        drawerStatus.hidden = !text;
        drawerStatus.className = "h3e-note " + (kind === "error" ? "h3e-note-error" : "h3e-note-hint");
        drawerStatus.textContent = text || "";
    }

    // 8. Primary Action Bar + Block Tools + Telemetry
    let activeAbortCtrl = null;
    const fastBtn = button("⚡ Quick Tie (1-Pass)", "1-pass instant write using all active SandTie dials & Eye Scan", () => runSandTie("fast"), "h3e-btn h3e-btn-accent");
    const skelBtn = button("◩ Skeleton (0 VRAM)", "Build Shot-Tree storyboard ([Shot N] + weighted micro-beats) on CPU with zero LLM/VRAM usage", () => runSandTie("skeleton"));
    const cpuBtn = button("◩ CPU Tie", "Assemble instant complete H3 prompt on CPU with zero VRAM usage", () => runSandTie("cpu"));
    const freshDlgBtn = button("❝ Fresh Dialogue", "Rewrite spoken <d> lines while keeping physical pose/hands locked", () => runSandTie("dialogue"));
    const copyBtn = button("Copy", "Copy Prompt block to clipboard", async () => {
        if (!blockBox.value.trim()) return;
        try { await navigator.clipboard.writeText(blockBox.value); say("Copied prompt block to clipboard.", "hint"); } catch (_) {}
    });
    const clearPlanBtn = button("Clear", "Clear Storyboard field (use Undo to restore)", () => {
        if (!planBox.value && !currentClip()) return;
        pushUndoSnapshot();
        planBox.value = "";
        resetClip();
        saveDraft();
        say("Cleared Storyboard (click Undo to restore).", "hint");
    });
    const clearBlockBtn = button("Clear", "Clear Prompt block (use Undo to restore)", () => {
        if (!blockBox.value) return;
        pushUndoSnapshot();
        blockBox.value = "";
        saveDraft();
        updateTelemetry();
        say("Cleared Prompt block (click Undo to restore).", "hint");
    });
    const clearBothBtn = button("✕ Clear Both", "Clear both Storyboard and Prompt block (use Undo to restore)", () => {
        if (!planBox.value && !blockBox.value && !currentClip()) return;
        pushUndoSnapshot();
        planBox.value = "";
        blockBox.value = "";
        resetClip();
        saveDraft();
        updateTelemetry();
        say("Cleared Storyboard & Prompt block (click Undo to restore).", "hint");
    });
    const undoBtn = button("Undo", "Restore previous brief / storyboard / prompt / dials snapshot", () => {
        const prev = undoStack.pop();
        if (!prev) return;
        briefEl.value = prev.brief;
        planBox.value = prev.plan;
        blockBox.value = prev.block;
        try {
            const fl = JSON.parse(prev.flavors);
            if (!("_active_combo_id" in fl)) delete flavors._active_combo_id;
            Object.assign(flavors, fl);
        } catch (_) {}
        persistFlavors();
        syncAllWidgets();
        saveDraft();
        syncBlockToSimplePrompt(blockBox.value);
        syncUndoBtn();
    });
    if (!standalone) {
        blockBox.addEventListener("input", () => syncBlockToSimplePrompt(blockBox.value));
    }
    function syncUndoBtn() {
        undoBtn.disabled = undoStack.size() === 0;
        undoBtn.textContent = undoStack.size() ? `Undo (${undoStack.size()})` : "Undo";
    }
    syncUndoBtn();

    const abortBtn = button("■ Abort", "Cancel active writer request", () => {
        if (activeAbortCtrl) { activeAbortCtrl.abort(); activeAbortCtrl = null; say("Writer request aborted.", "hint"); }
    });
    abortBtn.hidden = true;

    const telemetryPill = el("span", "h3st-pill", "0s · 0b · 0w · 0/7000c");
    function updateTelemetry() {
        const txt = String(blockBox.value || "").trim();
        const shots = (txt.match(/\[\s*Shot\s+\d+\s*\]/gi) || []).length;
        const beats = (txt.match(/\bAt\s+\d+:\d+/gi) || []).length;
        const dlgs = (txt.match(/<d>/gi) || []).length;
        const words = txt ? txt.split(/\s+/).length : 0;
        const chars = txt.length;
        telemetryPill.textContent = `${shots}s · ${beats}b · <d>${dlgs} · ${words}w · ${chars}/7000c`;
        telemetryPill.className = "h3st-pill" + (chars > 7000 ? " h3st-pill-warn" : "");
    }
    blockBox.addEventListener("input", updateTelemetry);
    updateTelemetry();

    let chainedHopContext = "";
    const chainPill = button("⛓ Chained ×", "Clear chained previous-hop context", () => {
        chainedHopContext = "";
        chainPill.hidden = true;
        say("Cleared chained previous-hop context.", "hint");
    }, "h3st-pill h3st-chip-on");
    chainPill.hidden = true;

    const chainNextBtn = button("⛓ Chain Next", "Lock current prompt's ending state as previous-hop context and clear for Hop N+1", () => {
        const cur = String(blockBox.value || "").trim();
        if (!cur) return say("Write or paste a prompt first before chaining the next hop.", "error");
        pushUndoSnapshot();
        chainedHopContext = cur;
        chainPill.hidden = false;
        blockBox.value = "";
        planBox.value = "";
        saveDraft();
        updateTelemetry();
        say("Chained ending state from previous prompt — write Hop N+1 now.", "hint");
    });

    const tweakDrawer = el("div", "h3st-drawer");
    tweakDrawer.hidden = true;
    const tweakTargetSel = el("select", "h3e-select");
    tweakTargetSel.style.maxWidth = "190px";
    const tweakInp = el("input", "h3e-writer-brief");
    tweakInp.type = "text";
    tweakInp.placeholder = "Surgical tweak for selected shot/beat (e.g. 'flip S1 to screen-right', 'slow pullout')…";
    tweakInp.style.flex = "1 1 240px";
    const tweakApplyBtn = button("Apply Tweak", "Rewrite ONLY the selected shot/beat while locking cast, other beats & carried state", async () => {
        const curBlk = String(blockBox.value || "").trim();
        if (!curBlk) return say("No prompt in Prompt Block to tweak.", "error");
        const instr = tweakInp.value.trim();
        if (!instr) return say("Enter a tweak instruction first.", "error");
        tweakApplyBtn.disabled = true;
        const oldTxt = tweakApplyBtn.textContent;
        tweakApplyBtn.textContent = "Tweaking…";
        try {
            const r = await fetch("/h3_ref_chain/sandtie/tweak_shot", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    current_block: curBlk,
                    target_label: tweakTargetSel.value || "[Shot 1]",
                    instruction: instr,
                    duration: getDurationLabel(),
                    ref_plan: getRefPlan(),
                    voice_files: getVoiceFiles(),
                    flavors,
                }),
            });
            const j = await r.json();
            if (!j.ok && !j.block) return say(j.error || (j.errors || []).join("; ") || "Tweak failed", "error");
            pushUndoSnapshot();
            if (j.block) blockBox.value = j.block;
            if (j.plan) planBox.value = j.plan;
            saveDraft();
            updateTelemetry();
            if (!standalone && j.block) syncBlockToSimplePrompt(j.block);
            say(`Tweaked ${tweakTargetSel.value || "shot"} cleanly.`, "hint");
        } catch (err) {
            say(`Tweak error: ${err?.message || err}`, "error");
        } finally {
            tweakApplyBtn.disabled = false;
            tweakApplyBtn.textContent = oldTxt;
        }
    }, "h3e-btn h3e-btn-accent");
    const tweakRow = el("div", "h3st-row");
    tweakRow.append(el("strong", null, "✎ Tweak:"), tweakTargetSel, tweakInp, tweakApplyBtn);
    tweakDrawer.appendChild(tweakRow);

    function refreshTweakTargets() {
        tweakTargetSel.textContent = "";
        const txt = String(blockBox.value || "");
        const targets = [];
        for (const m of txt.matchAll(/^(?:\[\s*Shot\s+\d+\s*\]|At\s+\d{2}:\d{2}\.\d{3}(?:-\d{2}:\d{2}\.\d{3})?)/gim)) {
            const t = m[0].trim();
            if (!targets.includes(t)) targets.push(t);
        }
        if (!targets.length) targets.push("[Shot 1]", "Beat 1", "Beat 2", "Beat 3");
        for (const t of targets) {
            const o = el("option", null, t);
            o.value = t;
            tweakTargetSel.appendChild(o);
        }
    }

    const tweakToggleBtn = button("✎ Tweak", "Surgically rewrite one [Shot N] or beat without losing the rest of the prompt", () => {
        const open = tweakDrawer.hidden;
        tweakDrawer.hidden = !open;
        if (open) refreshTweakTargets();
        tweakToggleBtn.classList.toggle("h3st-chip-on", open);
    });

    const xrayDrawer = el("div", "h3st-drawer");
    xrayDrawer.hidden = true;
    const xrayToggleBtn = button("🔍 X-Ray", "Inspect exact active dial rules and chained context", () => {
        const open = xrayDrawer.hidden;
        xrayDrawer.hidden = !open;
        if (open) {
            renderXray();
            if (!getSharedCatalog()) refreshStatus(true).then(() => { if (!xrayDrawer.hidden) renderXray(); }).catch(() => {});
        }
        xrayToggleBtn.classList.toggle("h3st-chip-on", open);
    });
    function renderXray() {
        xrayDrawer.textContent = "";
        const hdr = el("div", "h3st-row");
        hdr.style.justifyContent = "space-between";
        hdr.append(el("strong", null, "🔍 Prompt X-Ray (Active Rules & Context)"), button("× Close", "Hide X-Ray", () => { xrayDrawer.hidden = true; xrayToggleBtn.classList.remove("h3st-chip-on"); }));
        xrayDrawer.appendChild(hdr);
        if (chainedHopContext) {
            xrayDrawer.appendChild(el("div", "h3st-hint", `⛓ Chained Prev Hop (${chainedHopContext.length} chars): ${chainedHopContext.slice(0, 140)}…`));
        }
        const cat = getSharedCatalog() || {};
        let anyDial = false;
        for (const k of ALL_DIAL_KEYS) {
            for (const id of parseMultiValue(flavors[k])) {
                const it = dialDeck?.getDialItem?.(k, id) || (Array.isArray(cat[k]) ? cat[k].find((x) => x.id === id) : null);
                anyDial = true;
                if (it) {
                    const snippet = String(it.rule || it.world || it.words || it.label || id).slice(0, 180);
                    xrayDrawer.appendChild(el("div", "h3st-hint", `• [${k}] ${it.label || id}: ${snippet}${snippet.length >= 180 ? "…" : ""}`));
                } else {
                    xrayDrawer.appendChild(el("div", "h3st-hint", `• [${k}] ${id}`));
                }
            }
        }
        if (!anyDial) xrayDrawer.appendChild(el("div", "h3st-hint", "No dials active — using Scene Brief & Reference Bible only."));
    }

    const promptHistory = [];
    const historySel = el("select", "h3e-select");
    historySel.style.maxWidth = "135px";
    historySel.title = "Switch between recent generated prompt variants (v1..v6)";
    function refreshHistorySelect() {
        historySel.textContent = "";
        const ph = el("option", null, promptHistory.length ? `History (${promptHistory.length})` : "History (0)");
        ph.value = "";
        historySel.appendChild(ph);
        promptHistory.forEach((entry, idx) => {
            const o = el("option", null, `v${promptHistory.length - idx} · ${entry.tag} (${entry.chars}c)`);
            o.value = String(idx);
            historySel.appendChild(o);
        });
    }
    refreshHistorySelect();
    function pushPromptHistory(tag, blk, pl) {
        const b = String(blk || "").trim();
        if (!b) return;
        if (promptHistory[0]?.block === b) return;
        promptHistory.unshift({ tag, block: b, plan: String(pl || ""), chars: b.length });
        if (promptHistory.length > 6) promptHistory.length = 6;
        refreshHistorySelect();
    }
    historySel.addEventListener("change", () => {
        const idx = parseInt(historySel.value, 10);
        if (Number.isNaN(idx) || !promptHistory[idx]) return;
        pushUndoSnapshot();
        blockBox.value = promptHistory[idx].block;
        if (promptHistory[idx].plan) planBox.value = promptHistory[idx].plan;
        saveDraft();
        updateTelemetry();
        say(`Restored prompt snapshot v${promptHistory.length - idx}.`, "hint");
        historySel.value = "";
    });

    const tightenBtn = button("✂ Tighten", "Compress prompt under 6,300 chars while preserving all shots, tags & <d> lines", async () => {
        const curBlk = String(blockBox.value || "").trim();
        if (!curBlk) return say("No prompt in Prompt Block to tighten.", "error");
        tightenBtn.disabled = true;
        const oldTxt = tightenBtn.textContent;
        tightenBtn.textContent = "✂ Trimming…";
        try {
            const r = await fetch("/h3_ref_chain/sandtie/tighten", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    current_block: curBlk,
                    target_chars: 6300,
                    duration: getDurationLabel(),
                    ref_plan: getRefPlan(),
                    voice_files: getVoiceFiles(),
                    flavors,
                }),
            });
            const j = await r.json();
            if (!j.ok && !j.block) return say(j.error || (j.errors || []).join("; ") || "Tighten failed", "error");
            pushUndoSnapshot();
            if (j.block) {
                blockBox.value = j.block;
                pushPromptHistory("TIGHTEN", j.block, j.plan || planBox.value);
            }
            if (j.plan) planBox.value = j.plan;
            saveDraft();
            updateTelemetry();
            if (!standalone && j.block) syncBlockToSimplePrompt(j.block);
            say(`Tightened prompt to ${(j.block || "").length} chars.`, "hint");
        } catch (err) {
            say(`Tighten error: ${err?.message || err}`, "error");
        } finally {
            tightenBtn.disabled = false;
            tightenBtn.textContent = oldTxt;
        }
    });

    function syncBlockToSimplePrompt(txt) {
        const clean = String(txt || "").trim();
        if (standalone || !clean) return "";
        const swRaw = String(widgetByName(node, "swap_script")?.value || "").trim();
        const spRaw = String(widgetByName(node, "shot_plan")?.value || "").trim();
        let hasShots = false;
        if (spRaw) {
            try {
                const spParsed = JSON.parse(spRaw);
                const arr = Array.isArray(spParsed) ? spParsed : spParsed?.shots;
                hasShots = Array.isArray(arr) && arr.length > 0;
            } catch {
                hasShots = true;
            }
        }
        if (swRaw) {
            return "\n• SWAP script is active — click Accept to clear Swap and queue Standard (Simple).";
        }
        if (hasShots) {
            return "\n• Shots are active on SCRIPT — click Accept to switch to Standard (Simple), or → Script Hop.";
        }
        if (node?.properties?.h3_editor_mode === "shots") {
            return "\n• SCRIPT is in Shots mode with 0 shots — click Accept (Standard) or → Script Hop.";
        }
        const pw = widgetByName(node, "prompt");
        if (pw) {
            pw.value = clean;
            try { pw.callback?.(pw.value, node.graph?.canvas, node); } catch (_) {}
            try { node._h3R2?.script?.refresh?.(); } catch (_) {}
            node.graph?.setDirtyCanvas?.(true, true);
            const chN = Math.max(1, parseInt(widgetByName(node, "chains")?.value, 10) || 1);
            return chN > 1
                ? `\n• Synced to prompt, but chains=${chN} on RUN will run ${chN} clips — click Accept to set chains = 1.`
                : " (synced to Simple prompt — ready to Queue)";
        }
        return "";
    }

    async function runSandTie(stage) {
        if (isBusy()) return;
        const aspSpec = parseAspectSpec(getAspect());
        flavors.aspect = aspSpec.label || aspSpec.bucket || "16:9";
        if (standalone) {
            flavors.output_format = h3FormatCodeFromLabel(widgetByName(node, "h3_format")?.value || "");
        }
        flavors.current_block = blockBox.value;
        setBusyState(true);
        abortBtn.hidden = false;
        activeAbortCtrl = new AbortController();
        const st = getSharedStatus();
        const activeBackend = dialDeck?.getWriterMode?.() || st.backend || "ninfer";
        const wakingLocal = (stage !== "skeleton" && stage !== "cpu") && !st.running && Boolean(flavors.wake_writer) && (HTC_STARTABLE.has(st.backend) || HTC_STARTABLE.has(activeBackend));
        say(
            stage === "skeleton"
                ? "Building 0-VRAM beat skeleton…"
                : (stage === "cpu"
                    ? "Assembling instant CPU H3 prompt…"
                    : (wakingLocal ? `Waking ${st.backend_label || "writer"} & running SandTie (${stage})…` : `Running SandTie (${stage})…`)),
            "hint",
        );
        try {
            const r = await fetch(SANDTIE_WRITE_URL, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                signal: activeAbortCtrl.signal,
                body: JSON.stringify({
                    stage,
                    brief: briefEl.value,
                    plan: stage === "fast" ? "" : planBox.value,
                    duration: getDurationLabel(),
                    ref_plan: getRefPlan(),
                    start_image_file: getStartImage(),
                    voice_files: getVoiceFiles(),
                    prev_hop_context: chainedHopContext || (previousHopContext ? previousHopContext() : ""),
                    flavors,
                    extracted_video: currentClip(),
                }),
            });
            const j = await r.json();
            if (!j.ok && stage !== "fast" && stage !== "write") {
                return say(j.error || (j.errors || []).join("; ") || "SandTie failed", "error");
            }
            pushUndoSnapshot();
            if (j.skeleton && (stage === "skeleton" || !planBox.value.trim())) planBox.value = j.skeleton;
            if (j.plan && (stage === "plan" || stage === "fast" || stage === "write" || stage === "cpu")) planBox.value = j.plan;
            if (j.block) {
                blockBox.value = j.block;
                pushPromptHistory(stage.toUpperCase(), j.block, j.plan || planBox.value);
            }
            if (j.updated_ref_plan) setRefPlan(j.updated_ref_plan);
            saveDraft();
            updateTelemetry();
            const warns = (j.warnings || []).map((w) => `• ${w}`).join("\n");
            if (!j.ok) {
                say(((j.errors || []).join("; ") || j.error || "Contract issue") + (warns ? "\n" + warns : ""), "error");
            } else {
                let extraNote = "";
                if (!standalone && j.block && (stage === "fast" || stage === "write" || stage === "cpu" || stage === "dialogue")) {
                    extraNote = syncBlockToSimplePrompt(j.block);
                }
                say(`${stage.toUpperCase()} ready (${j.mode || "H3"}).${extraNote}` + (warns ? `\n${warns}` : ""), "hint");
            }
        } catch (err) {
            if (err?.name !== "AbortError") say(String(err), "error");
        } finally {
            activeAbortCtrl = null;
            abortBtn.hidden = true;
            setBusyState(false);
        }
    }

    let statusRefreshSeq = 0;
    async function refreshStatus(forceCatalog = false, { allowCatalog = true } = {}) {
        const mySeq = ++statusRefreshSeq;
        try {
            const needCat = Boolean(forceCatalog) || (allowCatalog && !getSharedCatalog());
            const url = needCat ? SANDTIE_OPTIONS_URL : `${SANDTIE_OPTIONS_URL}?lite=1`;
            const r = await fetch(url);
            const j = await r.json();
            if (mySeq !== statusRefreshSeq) return;
            if (j.ok) {
                setSharedStatus({
                    running: Boolean(j.running),
                    loading: Boolean(j.loading),
                    backend: j.backend,
                    backend_label: j.backend_label,
                    model: j.model,
                    startup_error: j.startup_error || "",
                });
                dialDeck?.paintServerButtons?.();
                if (j.catalog) {
                    setSharedCatalog(j.catalog);
                    dialDeck?.populateCatalog?.(j.catalog);
                }
                bibleDeck?.setCatalogData?.({
                    ref_bank: j.catalog?.ref_bank,
                    audio_files: j.audio_files,
                    video_files: j.video_files,
                });
                renderSummaryStrip();
            }
        } catch (_) {}
    }

    // Lazy builder for dialDeck + bibleDeck (only runs when drawer opens in R2, or immediately in Standalone)
    function ensureStudioMounted() {
        if (studioMounted) return;
        studioMounted = true;

        bibleDeck = createBibleAndClipDeck({
            node,
            flavors,
            standalone,
            pushUndoSnapshot,
            say,
            saveDraft,
            getRefPlan,
            setRefPlan,
            getVoiceFiles,
            getBrief: () => briefEl.value,
            setBrief: (v) => { briefEl.value = v; },
            setPlan: (v) => { planBox.value = v; },
            onOpenSwap,
            refreshStatus,
            onSummarySync: () => renderSummaryStrip(),
            onClipToggleChanged: (open) => dialDeck?.setClipBtnActive?.(open),
            initialClip: pendingClip,
        });

        dialDeck = createDialDeck({
            node,
            flavors,
            standalone,
            persistFlavors,
            pushUndoSnapshot,
            say,
            saveDraft,
            getAspect,
            getDurationLabel,
            getRefPlan,
            setRefPlan,
            getVoiceFiles,
            getBrief: () => briefEl.value,
            setBrief: (v) => { briefEl.value = v; },
            getPlan: () => planBox.value,
            setPlan: (v) => { planBox.value = v; },
            getBlock: () => blockBox.value,
            setBlock: (v) => { blockBox.value = v; },
            syncBlockToSimplePrompt,
            updateTelemetry,
            syncAllWidgets,
            refreshStatus,
            onToggleClipDrawer: () => bibleDeck?.toggleClipDrawer?.(),
            setClipDrawerOpen: (open) => bibleDeck?.setClipDrawerOpen?.(open),
            onSummarySync: () => renderSummaryStrip(),
        });

        if (standalone) {
            const shell = el("div", "h3st-shell");
            // The studio stops clicks from reaching the document, so its own listener closes the dials.
            shell.addEventListener("click", () => dialDeck.closeAllPopovers(null));
            dialDeck.mountInto(shell);
            bibleDeck.mountInto({ clipTargetEl: shell });
            shell.append(tweakDrawer, xrayDrawer);
            bibleDeck.mountInto({ bibleTargetEl: shell });
            if (legacyButtons?.beforeEl && legacyButtons.beforeEl.parentElement === mountBody) {
                mountBody.insertBefore(shell, legacyButtons.beforeEl);
            } else {
                mountBody.appendChild(shell);
            }
        } else if (drawerBody) {
            const drawerShell = el("div", "h3st-shell");
            dialDeck.mountInto(drawerShell);
            bibleDeck.mountInto({ clipTargetEl: drawerShell, bibleTargetEl: drawerShell });
            drawerBody.appendChild(drawerShell);
        }

        // Also with the catalog at hand: the voice and clip lists only come with a status reply.
        refreshStatus(!getSharedCatalog());
    }

    // Summary strip and slide-over drawer (Standard tab only)
    const summaryStrip = el("div", "h3st-opt-strip");
    const stripLeft = el("div", "h3st-opt-strip-left");
    const stripRight = el("div", "h3st-opt-strip-right");
    summaryStrip.append(stripLeft, stripRight);

    function ensureDrawerShell() {
        if (asideDrawer) return;
        drawerBackdrop = el("div", "h3st-opt-drawer-backdrop");
        drawerBackdrop.hidden = true;
        asideDrawer = el("aside", "h3st-opt-drawer");
        asideDrawer.hidden = true;
        asideDrawer.setAttribute("aria-label", "SandTie Scribe Studio");
        asideDrawer.tabIndex = -1;
        asideDrawer.style.outline = "none";

        const dHead = el("div", "h3st-opt-drawer-head");
        const dTitleWrap = el("div");
        const dTitle = el("strong", null, "⌖ SandTie Scribe Studio");
        dTitle.style.color = "var(--htc-text, var(--h3-text))";
        const dSub = el("div", null, "Camera, lighting, look, performance and the Reference Bible");
        dSub.style.cssText = "font-size:10.5px;color:var(--htc-muted, var(--h3-muted));";
        dTitleWrap.append(dTitle, dSub);

        const closeBtn = button("Done", "Close Scribe Studio drawer", () => closeStudioDrawer(), "h3e-btn h3e-btn-accent");
        dHead.append(dTitleWrap, closeBtn);
        drawerBody = el("div", "h3st-opt-drawer-body");
        drawerStatus = el("div", "h3e-note");
        drawerStatus.hidden = true;
        asideDrawer.append(dHead, drawerStatus, drawerBody);

        drawerBackdrop.addEventListener("click", () => closeStudioDrawer());
        asideDrawer.addEventListener("click", () => dialDeck?.closeAllPopovers?.(null));
    }

    function resolveDrawerHost() {
        return mountBody.closest(".r2-portal")
            || mountBody.closest(".r2-root")
            || mountBody.closest(".h3e-root")
            || mountBody;
    }

    function openStudioDrawer({ expandBible = false } = {}) {
        if (standalone) {
            ensureStudioMounted();
            if (expandBible) bibleDeck?.openBible?.();
            return;
        }
        ensureDrawerShell();
        placeDrawer();
        ensureStudioMounted();
        drawerOpen = true;
        drawerBackdrop.hidden = false;
        asideDrawer.hidden = false;
        if (expandBible) bibleDeck?.openBible?.();
        renderSummaryStrip();
        asideDrawer.focus({ preventScroll: true });
    }

    function placeDrawer() {
        const host = resolveDrawerHost();
        if (asideDrawer.parentElement === host) return;
        try {
            if (getComputedStyle(host).position === "static") host.style.position = "relative";
        } catch (_) {}
        host.append(drawerBackdrop, asideDrawer);
    }

    // The panel can move to the dock, or show another tab, under an open drawer.
    function followPanel() {
        if (!drawerOpen) return;
        placeDrawer();
        const shows = (n) => n.getClientRects().length > 0;
        if (shows(asideDrawer.parentElement) && !shows(mountBody)) closeStudioDrawer();
    }

    function closeStudioDrawer() {
        if (standalone || !drawerOpen) return;
        const hadFocus = asideDrawer.contains(document.activeElement);
        drawerOpen = false;
        dialDeck?.closeAllPopovers?.(null);
        asideDrawer.hidden = true;
        drawerBackdrop.hidden = true;
        renderSummaryStrip();
        if (hadFocus) stripRight.querySelector("button")?.focus?.({ preventScroll: true });
    }

    function renderSummaryStrip() {
        if (standalone) return;
        stripLeft.textContent = "";
        stripRight.textContent = "";

        const activeEntries = [];
        for (const k of ALL_DIAL_KEYS) {
            for (const id of parseMultiValue(flavors[k])) {
                activeEntries.push({ k, id, label: resolveDialDisplayLabel(dialDeck, k, id) });
            }
        }
        const presetName = resolvePresetDisplayName(flavors);
        const presetText = presetName
            ? `Scribe: ${presetName}`
            : (activeEntries.length ? `Scribe: ${activeEntries.length} active` : "Scribe: Auto");
        const presetBtn = button(presetText, "Open SandTie Scribe Studio to pick looks, presets & dials", () => openStudioDrawer(), "h3st-pill h3st-pill-accent");
        presetBtn.style.cursor = "pointer";
        stripLeft.appendChild(presetBtn);

        // Top dial chips (active dials first, else pinned favorite dials up to 4)
        const pinned = loadPinnedDials();
        const shown = [];
        const usedKeys = new Set();
        for (const entry of activeEntries) {
            if (shown.length >= 4) break;
            if (usedKeys.has(entry.k)) continue;
            usedKeys.add(entry.k);
            shown.push({ k: entry.k, text: `${DIAL_SHORT_NAMES[entry.k] || entry.k}: ${entry.label}`, hi: true });
        }
        for (const pk of pinned) {
            if (shown.length >= 3) break;
            if (usedKeys.has(pk)) continue;
            usedKeys.add(pk);
            shown.push({ k: pk, text: `${DIAL_SHORT_NAMES[pk] || pk}: Auto`, hi: false });
        }
        for (const chip of shown) {
            const cBtn = button(chip.text, "Open Scribe Studio to adjust this dial", () => openStudioDrawer(), `h3st-opt-chip${chip.hi ? " is-hi" : ""}`);
            stripLeft.appendChild(cBtn);
        }

        // Cast / location count from ref_plan
        const doc = readRefPlanDoc(getRefPlan());
        const castCount = doc.refs.filter((r) => r.file && r.subject).length;
        const locCount = doc.refs.filter((r) => r.file && !r.subject).length;
        const bibleTxt = (castCount || locCount)
            ? `Bible: ${castCount} cast · ${locCount} loc${locCount === 1 ? "" : "s"}`
            : "Bible: 0 wired";
        const bibleBtn = button(bibleTxt, "Open Reference Bible & cast assignments", () => openStudioDrawer({ expandBible: true }), "h3st-opt-chip");
        stripLeft.appendChild(bibleBtn);

        // dialogue_lock sync pill
        const dlgLock = readNodeDialogueLock(node);
        if (dlgLock.widgetFound) {
            const dlgBtn = button(
                dlgLock.enabled ? "Dialogue Lock: ON" : "Dialogue Lock: OFF",
                dlgLock.enabled
                    ? `Characters say only the lines you wrote (${dlgLock.mode}). Click to turn off.`
                    : "Characters may add or change words. Click to hold them to the lines you wrote.",
                () => {
                    writeNodeDialogueLock(node, !dlgLock.enabled);
                    bibleDeck?.syncDialogueLockBadge?.();
                    renderSummaryStrip();
                },
                dlgLock.enabled ? "h3st-pill h3st-pill-ok" : "h3st-pill",
            );
            dlgBtn.style.cursor = "pointer";
            stripLeft.appendChild(dlgBtn);
        }

        const st = getSharedStatus();
        const stPill = el(
            "span",
            st.running ? "h3st-pill h3st-pill-ok" : "h3st-pill",
            st.running ? `${st.backend_label || "Writer"} Ready` : (st.loading ? "Writer Loading…" : "Writer Offline"),
        );
        const openBtn = button(
            drawerOpen ? "Close Scribe Studio" : "Open Scribe Studio",
            "Open the full SandTie Scribe dial & Reference Bible studio drawer",
            () => (drawerOpen ? closeStudioDrawer() : openStudioDrawer()),
            "h3e-btn h3e-btn-accent",
        );
        stripRight.append(stPill, openBtn);
    }

    // Action bar + plan/block toolbars
    const actionBar = el("div", "h3st-row");
    actionBar.append(fastBtn, skelBtn);
    if (standalone) {
        actionBar.appendChild(cpuBtn);
        if (legacyButtons?.planBtn) actionBar.appendChild(legacyButtons.planBtn);
        if (legacyButtons?.writeBtn) actionBar.appendChild(legacyButtons.writeBtn);
        const applyBtn = button("✓ Apply to Node Outputs", "Sync prompt, storyboard, soundscape, music & ref_plan onto node sockets", () => onApplyStandalone?.(), "h3e-btn h3e-btn-accent");
        actionBar.appendChild(applyBtn);
    } else {
        if (legacyButtons?.planBtn) actionBar.appendChild(legacyButtons.planBtn);
        if (legacyButtons?.writeBtn) actionBar.appendChild(legacyButtons.writeBtn);
        if (legacyButtons?.acceptBtn) actionBar.appendChild(legacyButtons.acceptBtn);
        if (legacyButtons?.hopTargetSel) actionBar.appendChild(legacyButtons.hopTargetSel);
        if (legacyButtons?.sendHopBtn) actionBar.appendChild(legacyButtons.sendHopBtn);
    }
    const barSpacer = el("span");
    barSpacer.style.flex = "1 1 auto";
    actionBar.append(barSpacer, abortBtn);

    const planTools = el("div", "h3st-row");
    const planToolsSpacer = el("span");
    planToolsSpacer.style.flex = "1 1 auto";
    planTools.append(planToolsSpacer, clearPlanBtn);

    const blockTools = el("div", "h3st-row");
    blockTools.append(telemetryPill, historySel, chainPill, tweakToggleBtn, tightenBtn, chainNextBtn, xrayToggleBtn, freshDlgBtn, copyBtn, clearBlockBtn, clearBothBtn, undoBtn);

    if (standalone) {
        ensureStudioMounted();
    } else {
        const inlineWrap = el("div", "h3st-shell");
        inlineWrap.append(summaryStrip, tweakDrawer, xrayDrawer);
        if (legacyButtons?.beforeEl && legacyButtons.beforeEl.parentElement === mountBody) {
            mountBody.insertBefore(inlineWrap, legacyButtons.beforeEl);
        } else {
            mountBody.appendChild(inlineWrap);
        }
        renderSummaryStrip();
    }

    if (legacyButtons?.row && legacyButtons.row.parentElement === mountBody) {
        legacyButtons.row.textContent = "";
        legacyButtons.row.appendChild(actionBar);
    } else {
        mountBody.appendChild(actionBar);
    }
    if (legacyButtons?.planCol) {
        legacyButtons.planCol.insertBefore(planTools, planBox);
    }
    if (legacyButtons?.blockCol) {
        legacyButtons.blockCol.insertBefore(blockTools, blockBox);
    } else {
        mountBody.appendChild(blockTools);
    }

    onGlobal(document, "click", () => dialDeck?.closeAllPopovers?.(null));
    if (!standalone) {
        // Capture: the panel stops keydown from bubbling, and the dock's own Escape would
        // send the whole panel back to the node.
        onGlobal(window, "keydown", (e) => {
            if (e.key !== "Escape" || !drawerOpen || !asideDrawer.getClientRects().length) return;
            const t = e.target;
            const elsewhere = t instanceof Element && t !== document.body
                && t !== document.documentElement && !asideDrawer.parentElement.contains(t);
            if (elsewhere) return;
            e.preventDefault();
            e.stopPropagation();
            if (!dialDeck?.dismissTopmost?.()) closeStudioDrawer();
        }, { capture: true });
    }
    onGlobal(window, "htc:refmods-changed", () => {
        fetch(SANDTIE_REFBANK_URL)
            .then((r) => (r.ok ? r.json() : null))
            .then((j) => {
                if (j?.ok && Array.isArray(j.items)) {
                    const cat = getSharedCatalog();
                    if (cat) cat.ref_bank = j.items;
                    bibleDeck?.setCatalogData?.({ ref_bank: j.items, audio_files: j.audio_files });
                }
            })
            .catch(() => {});
    });
    const panelWatch = !standalone && typeof ResizeObserver === "function"
        ? new ResizeObserver(followPanel) : null;
    panelWatch?.observe(mountBody);

    function destroy() {
        globals.abort();
        panelWatch?.disconnect();
        drawerOpen = false;
        asideDrawer?.remove();
        drawerBackdrop?.remove();
        if (node._sandtieCore === coreApi) node._sandtieCore = null;
    }
    if (!standalone) {
        const prevRemoved = node.onRemoved;
        node.onRemoved = function (...args) {
            destroy();
            return prevRemoved?.apply(this, args);
        };
    }

    // The studio asked already when it mounted. The Standard tab asks for the dial catalog itself
    // when it is shown; a closed tab does not need it.
    if (!standalone) refreshStatus(false, { allowCatalog: false });

    function syncAllWidgets() {
        if (dialDeck) dialDeck.syncWidgets();
        if (bibleDeck) bibleDeck.renderReferenceBible();
        renderSummaryStrip();
        if (!xrayDrawer.hidden) renderXray();
    }

    const coreApi = {
        fastBtn,
        refreshStatus,
        runSandTie,
        syncAllWidgets,
        renderReferenceBible: () => {
            bibleDeck?.renderReferenceBible?.();
            renderSummaryStrip();
        },
        refresh: () => {
            followPanel();
            dialDeck?.renderActiveStrip?.();
            bibleDeck?.renderReferenceBible?.();
            updateTelemetry();
            renderSummaryStrip();
        },
        openBible: () => {
            if (standalone) {
                bibleDeck?.openBible?.();
            } else {
                openStudioDrawer({ expandBible: true });
            }
        },
        openStudio: () => openStudioDrawer(),
        closeStudio: () => closeStudioDrawer(),
        usePersonalEngine: () => true,
        runPersonal: (st) => runSandTie(st),
        shouldLinkPrevHop: () => Boolean(flavors.link_prev_hop),
        hasActiveDials: () => ALL_DIAL_KEYS.some((k) => parseMultiValue(flavors[k]).length > 0),
        syncBlockToolbar: updateTelemetry,
        getFlavors: () => flavors,
        persistFlavors,
        pushUndoSnapshot,
        isLive: () => !globals.signal.aborted,
        destroy,
        syncFromState: () => {
            const fresh = loadNodeFlavors(node, standalone);
            Object.assign(flavors, fresh);
            syncAllWidgets();
        },
    };

    registerCoreOnNode(node, coreApi);
    return coreApi;
}
