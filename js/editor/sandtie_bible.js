/* SANDTIE BIBLE & CLIP INSPECTOR (js/editor/sandtie_bible.js)
 *
 * Reference Bible cards, cast/location rail assignments, video clip
 * extractor/inspector, and `dialogue_lock` sync badge.
 */
import { el, button, widgetByName } from "./widget_utils.js";
import {
    SANDTIE_EXTRACT_URL,
    SANDTIE_REFBANK_URL,
    SANDTIE_THUMB_URL,
    UPLOAD_URL,
    getSharedCatalog,
    readRefPlanDoc,
    readNodeDialogueLock,
    writeNodeDialogueLock,
    persistSharedClipAnalysis,
} from "./sandtie_state.js";

export function createBibleAndClipDeck(ctx) {
    const {
        node,
        flavors,
        standalone,
        pushUndoSnapshot,
        say,
        saveDraft,
        getRefPlan,
        setRefPlan,
        getVoiceFiles,
        getBrief,
        setBrief,
        setPlan,
        onOpenSwap,
        refreshStatus,
        onSummarySync,
        onClipToggleChanged,
        initialClip,
    } = ctx;

    // 1. Video Clip -> Beats Drawer & Visual Clip Inspector
    const clipDrawer = el("div", "h3st-drawer");
    clipDrawer.hidden = true;
    const vidDropBox = el("div", "h3st-vdrop");
    vidDropBox.title = "Drop a video file (.mp4/.mov/.webm/.mkv) here or click to upload into input/h3_refs/";
    const vidUpInp = document.createElement("input");
    vidUpInp.type = "file";
    vidUpInp.accept = "video/*,.mp4,.mov,.webm,.mkv,.avi,.m4v";
    vidUpInp.hidden = true;
    const vidPickSel = el("select", "h3e-select");
    vidPickSel.style.maxWidth = "210px";
    vidPickSel.title = "Pick an existing video in input/h3_refs/ or input/";
    const vidUpBtn = button("+ Upload Video", "Upload a reference video into input/h3_refs/ for Video → Beats extraction", () => vidUpInp.click());
    const vidInput = el("input", "h3e-writer-brief");
    vidInput.type = "text";
    vidInput.placeholder = "drop video, pick from list, or type filename in input/ or h3_refs/…";
    const inSecInp = el("input", "h3e-writer-brief");
    inSecInp.type = "number";
    inSecInp.style.maxWidth = "68px";
    inSecInp.placeholder = "IN s";
    const outSecInp = el("input", "h3e-writer-brief");
    outSecInp.type = "number";
    outSecInp.style.maxWidth = "68px";
    outSecInp.placeholder = "OUT s";
    const extractBtn = button("Extract Beats", "Run 30-FPS OpenCV optical flow + jump-cut storyboard extractor", runVideoExtractor, "h3e-btn h3e-btn-accent");
    const extractedBadge = el("span", "h3st-pill", "No clip extracted");
    const clRow = el("div", "h3st-row");

    let extractedVideoData = initialClip || null;
    let refBankItems = Array.isArray(getSharedCatalog()?.ref_bank) ? getSharedCatalog().ref_bank : [];
    let refBankAudioFiles = [];
    let refBankVideoFiles = [];

    function syncClipWidgetsToNode(vf, inS, outS) {
        if (!node || standalone) return;
        const setW = (name, val) => {
            const w = widgetByName(node, name);
            if (!w) return;
            w.value = val;
            try { w.callback?.(val, node.graph?.canvas, node); } catch (_) {}
        };
        const cleanV = String(vf || "").trim();
        setW("reference_video_file", cleanV);
        setW("reference_video_start_s", Number(inS) || 0);
        setW("reference_video_end_s", Number(outS) || 0);
        if (!cleanV) setW("reference_video_desc", "");
        node.graph?.setDirtyCanvas?.(true, true);
    }

    const sendToSwapBtn = button("→ Swap / Remake", "Hand off this clip, trim, OpenCV cuts, telemetry, and beats to the Swap tab", () => {
        const vf = String(vidInput.value || "").trim();
        if (!vf) return say("Pick or drop a video clip first.", "error");
        const inS = parseFloat(inSecInp.value || "0") || 0;
        const outS = parseFloat(outSecInp.value || "0") || 0;
        syncClipWidgetsToNode(vf, inS, outS);
        if (extractedVideoData) persistSharedClipAnalysis(node, { ...extractedVideoData, _video_file: vf, _in_s: inS, _out_s: outS });
        if (typeof onOpenSwap === "function") onOpenSwap();
        else say("Synced clip + cuts to node. Open the Swap tab to continue.", "hint");
    }, "h3e-btn h3e-btn-accent");

    clRow.append(el("strong", null, "▶ Video → Beats:"), vidDropBox, vidPickSel, vidUpBtn, vidUpInp, vidInput, inSecInp, outSecInp, extractBtn, sendToSwapBtn, extractedBadge);
    clipDrawer.appendChild(clRow);

    /* Visual Clip Inspector: scrubbable preview + OpenCV cut ticks + editable beats */
    const clipInspector = el("div");
    clipInspector.style.cssText = "display:none;flex-direction:column;gap:6px;margin-top:6px;padding-top:6px;border-top:1px solid rgba(255,255,255,0.1);";
    const clipInspectTop = el("div");
    clipInspectTop.style.cssText = "display:grid;grid-template-columns:220px minmax(0,1fr);gap:8px;align-items:start;";
    const clipPreviewWrap = el("div");
    clipPreviewWrap.style.cssText = "display:flex;flex-direction:column;gap:4px;";
    const clipPreviewVid = document.createElement("video");
    clipPreviewVid.controls = true;
    clipPreviewVid.muted = true;
    clipPreviewVid.playsInline = true;
    clipPreviewVid.style.cssText = "width:100%;max-height:130px;border-radius:6px;background:#080808;object-fit:contain;";
    const cutTickBar = el("div");
    cutTickBar.style.cssText = "position:relative;height:14px;border-radius:4px;background:rgba(255,255,255,0.08);overflow:hidden;";
    const cutLegend = el("div", "h3e-hint", "Click any tick to seek to detected OpenCV cut / fade / dissolve");
    cutLegend.style.fontSize = "10px";
    clipPreviewWrap.append(clipPreviewVid, cutTickBar, cutLegend);

    const beatCardsWrap = el("div");
    beatCardsWrap.style.cssText = "display:flex;flex-direction:column;gap:4px;max-height:165px;overflow-y:auto;";
    clipInspectTop.append(clipPreviewWrap, beatCardsWrap);
    clipInspector.appendChild(clipInspectTop);
    clipDrawer.appendChild(clipInspector);

    function renderClipInspector() {
        const vf = String(vidInput.value || "").trim();
        if (!vf || !extractedVideoData) {
            clipInspector.style.display = "none";
            return;
        }
        clipInspector.style.display = "flex";
        const cleanBase = vf.replaceAll("\\", "/").split("/").pop();
        const wantSrc = `/view?filename=${encodeURIComponent(cleanBase)}&subfolder=h3_refs&type=input`;
        if (clipPreviewVid.dataset.file !== cleanBase) {
            clipPreviewVid.dataset.file = cleanBase;
            clipPreviewVid.dataset.triedRoot = "";
            clipPreviewVid.src = wantSrc;
            clipPreviewVid.onerror = () => {
                if (!clipPreviewVid.dataset.triedRoot) {
                    clipPreviewVid.dataset.triedRoot = "1";
                    clipPreviewVid.src = `/view?filename=${encodeURIComponent(cleanBase)}&type=input`;
                }
            };
        }
        const dur = Math.max(0.5, Number(extractedVideoData.duration_s) || 15);
        const inOff = parseFloat(inSecInp.value || "0") || 0;
        cutTickBar.textContent = "";
        const trs = Array.isArray(extractedVideoData.transitions) && extractedVideoData.transitions.length
            ? extractedVideoData.transitions
            : (extractedVideoData.cuts || []).map((t) => ({ t, type: "cut" }));
        for (const tr of trs) {
            const tSec = Number(tr?.t || 0);
            const pct = Math.max(0, Math.min(99, (tSec / dur) * 100));
            const kind = String(tr?.type || "cut").toLowerCase();
            const col = kind === "fade" ? "#60a5fa" : (kind === "dissolve" ? "#c084fc" : "#eab308");
            const tick = el("button", null, "");
            tick.type = "button";
            tick.title = `${kind} @ ${tSec.toFixed(2)}s (click to seek)`;
            tick.style.cssText = `position:absolute;left:${pct}%;top:0;bottom:0;width:5px;border:none;padding:0;cursor:pointer;background:${col};opacity:0.9;`;
            tick.addEventListener("click", () => {
                try { clipPreviewVid.currentTime = inOff + tSec; } catch (_) {}
            });
            cutTickBar.appendChild(tick);
        }
        cutLegend.textContent = trs.length
            ? `${trs.length} transition(s) detected · click ticks to seek (gold=cut, blue=fade, violet=dissolve)`
            : `Single continuous take (${dur.toFixed(1)}s) · 0 cuts detected`;

        beatCardsWrap.textContent = "";
        const beats = Array.isArray(extractedVideoData.beats) ? extractedVideoData.beats : [];
        beats.forEach((bTxt, idx) => {
            const bRow = el("div");
            bRow.style.cssText = "display:flex;gap:4px;align-items:center;";
            const bInp = el("input", "h3e-input");
            bInp.value = bTxt;
            bInp.style.cssText = "flex:1;font-size:11px;padding:3px 6px;";
            bInp.addEventListener("input", () => {
                extractedVideoData.beats[idx] = bInp.value;
                const s1Clean = String(extractedVideoData.shot1 || "").replace(/^(?:the\s+)?\[\s*shot\s+1\s*\][,:\s-]*/i, "").trim();
                setPlan([s1Clean ? `[Shot 1] ${s1Clean}` : "", ...extractedVideoData.beats].filter(Boolean).join("\n"));
                persistSharedClipAnalysis(node, extractedVideoData);
            });
            const delB = button("×", "Drop this beat", () => {
                extractedVideoData.beats.splice(idx, 1);
                const s1Clean = String(extractedVideoData.shot1 || "").replace(/^(?:the\s+)?\[\s*shot\s+1\s*\][,:\s-]*/i, "").trim();
                setPlan([s1Clean ? `[Shot 1] ${s1Clean}` : "", ...extractedVideoData.beats].filter(Boolean).join("\n"));
                persistSharedClipAnalysis(node, extractedVideoData);
                renderClipInspector();
            }, "h3e-btn");
            delB.style.cssText = "padding:1px 6px;font-size:11px;";
            bRow.append(bInp, delB);
            beatCardsWrap.appendChild(bRow);
        });
    }

    function notifyMediaPickerRefresh() {
        try {
            import("./media_picker.js").then((m) => m?.refresh?.()).catch(() => {});
        } catch (_) {}
    }

    function renderVidDropPreview(busyMsg = "") {
        vidDropBox.textContent = "";
        const vname = String(vidInput.value || "").trim();
        if (busyMsg) {
            vidDropBox.appendChild(el("span", "h3st-vdrop-hint", busyMsg));
            return;
        }
        if (!vname) {
            vidDropBox.appendChild(el("span", "h3st-vdrop-hint", "Drop video\nor click"));
            return;
        }
        const cleanBase = vname.replaceAll("\\", "/").split("/").pop();
        const vidEl = document.createElement("video");
        vidEl.src = `/view?filename=${encodeURIComponent(cleanBase)}&subfolder=h3_refs&type=input`;
        vidEl.muted = true;
        vidEl.loop = true;
        vidEl.playsInline = true;
        vidEl.preload = "metadata";
        vidEl.addEventListener("loadedmetadata", () => {
            try { vidEl.currentTime = 0.1; } catch (_) {}
        }, { once: true });
        vidEl.addEventListener("error", () => {
            // Try top-level input/ if not inside h3_refs/
            if (!vidEl.dataset.triedRoot) {
                vidEl.dataset.triedRoot = "1";
                vidEl.src = `/view?filename=${encodeURIComponent(cleanBase)}&type=input`;
                return;
            }
            vidEl.remove();
            vidDropBox.appendChild(el("span", "h3st-vdrop-hint", `▶ ${cleanBase.slice(0, 14)}`));
        });
        vidDropBox.appendChild(vidEl);
    }

    function fillVideoSelect(selectedName = "") {
        const chosen = String(selectedName || vidInput.value || "").trim();
        vidPickSel.textContent = "";
        const noneV = el("option", null, refBankVideoFiles.length ? "— Pick video —" : "— Drop or + Upload —");
        noneV.value = "";
        vidPickSel.appendChild(noneV);
        const seenV = new Set();
        for (const vfn of refBankVideoFiles) {
            if (!vfn || seenV.has(vfn)) continue;
            seenV.add(vfn);
            const o = el("option", null, `▶ ${vfn}`);
            o.value = vfn;
            vidPickSel.appendChild(o);
        }
        if (chosen && !seenV.has(chosen)) {
            const o = el("option", null, `▶ ${chosen}`);
            o.value = chosen;
            vidPickSel.appendChild(o);
        }
        vidPickSel.value = chosen;
        renderVidDropPreview();
    }

    async function uploadVideoClip(file) {
        if (!file) return;
        const ext = String(file.name || "").split(".").pop().toLowerCase();
        if (!["mp4", "mov", "webm", "mkv", "avi", "m4v"].includes(ext)) {
            return say(`${file.name} is not a supported video file (.mp4, .mov, .webm, .mkv, .avi, .m4v).`, "error");
        }
        const mb = (file.size / (1024 * 1024)).toFixed(1);
        say(`Uploading ${file.name} (${mb} MB) to input/h3_refs/…`, "hint");
        renderVidDropPreview("Uploading…");
        vidUpBtn.disabled = true;
        try {
            const fd = new FormData();
            fd.append("files", file, file.name);
            const upR = await fetch(UPLOAD_URL, { method: "POST", body: fd });
            const upJ = await upR.json().catch(() => ({}));
            const savedVid = upJ?.files?.[0]?.name;
            if (!upR.ok || !upJ?.ok || !savedVid) {
                throw new Error(upJ?.error || upJ?.skipped?.[0] || `Video upload failed (HTTP ${upR.status}).`);
            }
            if (!refBankVideoFiles.includes(savedVid)) {
                refBankVideoFiles = [savedVid, ...refBankVideoFiles];
            }
            vidInput.value = savedVid;
            extractedVideoData = null;
            fillVideoSelect(savedVid);
            extractedBadge.textContent = `Ready: ${savedVid}`;
            extractedBadge.className = "h3st-pill";
            notifyMediaPickerRefresh();
            say(`Uploaded ${savedVid} — click Extract Beats when ready.`, "hint");
        } catch (err) {
            renderVidDropPreview();
            say(String(err?.message || err), "error");
        } finally {
            vidUpBtn.disabled = false;
        }
    }

    async function runVideoExtractor() {
        const vf = vidInput.value.trim();
        if (!vf) return say("Enter a reference video filename inside input/ or h3_refs/.", "error");
        say(`Extracting choreography & camera beats from ${vf}…`, "hint");
        const r = await fetch(SANDTIE_EXTRACT_URL, {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                video_file: vf,
                in_sec: parseFloat(inSecInp.value || "0") || 0,
                out_sec: parseFloat(outSecInp.value || "0") || 0,
                auto_wake: Boolean(flavors.wake_writer),
            }),
        });
        const j = await r.json();
        if (!j.ok) return say(j.error || "Video extractor failed", "error");
        j._video_file = vf;
        j._in_s = parseFloat(inSecInp.value || "0") || 0;
        j._out_s = parseFloat(outSecInp.value || "0") || 0;
        extractedVideoData = j;
        syncClipWidgetsToNode(vf, j._in_s, j._out_s);
        persistSharedClipAnalysis(node, j);
        renderClipInspector();
        const madeTag = j.made_of ? ` · ${j.made_of}` : "";
        extractedBadge.textContent = `${j.duration_s}s · ${(j.beats || []).length} beats${madeTag}`;
        extractedBadge.className = "h3st-pill h3st-pill-ok";
        if (j.shot1 || (j.beats || []).length) {
            pushUndoSnapshot();
            const s1Clean = String(j.shot1 || "").replace(/^(?:the\s+)?\[\s*shot\s+1\s*\][,:\s-]*/i, "").trim();
            setPlan([s1Clean ? `[Shot 1] ${s1Clean}` : "", ...(j.beats || [])].filter(Boolean).join("\n"));
            if (!getBrief().trim() && (j.summary || j.room || j.style)) {
                setBrief([j.summary, j.room ? `Setting: ${j.room}` : "", j.style ? `Style: ${j.style}` : ""].filter(Boolean).join(" "));
            }
            saveDraft();
        }
        say(`Extracted ${(j.beats || []).length} timed beats (${j.made_of || "live_action"}) from ${vf}.`, "hint");
    }

    function resetExtractedClipState() {
        extractedVideoData = null;
        const curVid = String(vidInput.value || "").trim();
        extractedBadge.textContent = curVid ? `Ready: ${curVid}` : "No clip extracted";
        extractedBadge.className = "h3st-pill";
        renderClipInspector();
    }

    vidDropBox.addEventListener("click", () => vidUpInp.click());
    vidDropBox.addEventListener("mouseenter", () => {
        const vEl = vidDropBox.querySelector("video");
        vEl?.play?.()?.catch?.(() => {});
    });
    vidDropBox.addEventListener("mouseleave", () => {
        const vEl = vidDropBox.querySelector("video");
        try { vEl?.pause?.(); } catch (_) {}
    });
    vidUpInp.addEventListener("change", async () => {
        const pickedVid = vidUpInp.files?.[0];
        vidUpInp.value = "";
        if (pickedVid) await uploadVideoClip(pickedVid);
    });
    vidPickSel.addEventListener("change", () => {
        vidInput.value = vidPickSel.value;
        extractedVideoData = null;
        persistSharedClipAnalysis(node, null);
        syncClipWidgetsToNode(vidPickSel.value, parseFloat(inSecInp.value || "0") || 0, parseFloat(outSecInp.value || "0") || 0);
        renderVidDropPreview();
        renderClipInspector();
        extractedBadge.textContent = vidPickSel.value ? `Ready: ${vidPickSel.value}` : "No clip extracted";
        extractedBadge.className = "h3st-pill";
    });
    vidInput.addEventListener("input", () => {
        const typedV = vidInput.value.trim();
        if (extractedVideoData && extractedVideoData._video_file !== typedV) {
            extractedVideoData = null;
            persistSharedClipAnalysis(node, null);
            extractedBadge.textContent = typedV ? `Ready: ${typedV}` : "No clip extracted";
            extractedBadge.className = "h3st-pill";
        }
        syncClipWidgetsToNode(typedV, parseFloat(inSecInp.value || "0") || 0, parseFloat(outSecInp.value || "0") || 0);
        vidPickSel.value = refBankVideoFiles.includes(typedV) ? typedV : "";
        renderVidDropPreview();
        renderClipInspector();
    });
    for (const dropTarget of [clipDrawer, vidDropBox]) {
        dropTarget.addEventListener("dragover", (e) => {
            if (!e.dataTransfer?.types?.includes("Files")) return;
            e.preventDefault();
            e.stopPropagation();
            clipDrawer.classList.add("is-dragover");
            vidDropBox.classList.add("is-dragover");
        });
        dropTarget.addEventListener("dragleave", (e) => {
            if (dropTarget === clipDrawer && clipDrawer.contains(e.relatedTarget)) return;
            clipDrawer.classList.remove("is-dragover");
            vidDropBox.classList.remove("is-dragover");
        });
        dropTarget.addEventListener("drop", async (e) => {
            if (!e.dataTransfer?.files?.length) return;
            e.preventDefault();
            e.stopPropagation();
            clipDrawer.classList.remove("is-dragover");
            vidDropBox.classList.remove("is-dragover");
            await uploadVideoClip(e.dataTransfer.files[0]);
        });
    }

    // Hydrate clip file & trim from node's reference_video_file or shared clip cache on mount
    (() => {
        const nodeVid = !standalone ? String(widgetByName(node, "reference_video_file")?.value || "").trim() : "";
        const nodeIn = !standalone ? (parseFloat(widgetByName(node, "reference_video_start_s")?.value || "0") || 0) : 0;
        const nodeOut = !standalone ? (parseFloat(widgetByName(node, "reference_video_end_s")?.value || "0") || 0) : 0;
        if (nodeVid) {
            vidInput.value = nodeVid;
            if (nodeIn > 0) inSecInp.value = String(nodeIn);
            if (nodeOut > 0) outSecInp.value = String(nodeOut);
            if (extractedVideoData && extractedVideoData._video_file !== nodeVid) extractedVideoData = null;
        } else if (extractedVideoData?._video_file) {
            vidInput.value = extractedVideoData._video_file;
            if (extractedVideoData._in_s > 0) inSecInp.value = String(extractedVideoData._in_s);
            if (extractedVideoData._out_s > 0) outSecInp.value = String(extractedVideoData._out_s);
        }
        if (extractedVideoData) {
            const madeTag = extractedVideoData.made_of ? ` · ${extractedVideoData.made_of}` : "";
            extractedBadge.textContent = `${extractedVideoData.duration_s}s · ${(extractedVideoData.beats || []).length} beats${madeTag}`;
            extractedBadge.className = "h3st-pill h3st-pill-ok";
            renderClipInspector();
        }
        fillVideoSelect("");
    })();

    // 2. Reference Bible & Dialogue Lock Sync Badge
    // 7. Reference Bible (compact 1-line summary bar by default; 1 click to expand cards)
    let bibleOpen = false;
    let bibleFilter = "all";
    let bibleQuery = "";
    let editingCardId = "";

    const bibleBox = el("div", "h3st-bible");
    const bibleHead = el("div", "h3st-head");
    const bibleLeft = el("div", "h3st-row");
    const bibleToggleBtn = button("▾ 📖 Reference Bible", "Show or fold Reference Bible cards", () => {
        bibleOpen = !bibleOpen;
        renderReferenceBible();
    });
    const dialogueLockBadge = button("Dialogue Lock: OFF", "Hold the characters to the lines you wrote", () => {
        const cur = readNodeDialogueLock(node);
        if (!cur.widgetFound) return;
        writeNodeDialogueLock(node, !cur.enabled);
        syncDialogueLockBadge();
        onSummarySync?.();
    }, "h3st-pill");
    const bibleWiredPills = el("div", "h3st-row");
    bibleLeft.append(bibleToggleBtn, dialogueLockBadge, bibleWiredPills);

    const bibleRight = el("div", "h3st-row");
    const syncRefModsBtn = button("↻ RefMods", "Sync & import all RefMods from models/refmods/ (and RefLoRAs) into Reference Bible", syncRefModsToBible);
    const castAllBtn = button("Cast Filtered → S1..S9", "Assign filtered Reference Bible cast onto Subject 1..N", castFilteredToRail);
    const saveRailBtn = button("Save Rail → Bible", "Import current rail subjects/plates/RefMods into your persistent Reference Bible", importRailToBible);
    const uploadInp = document.createElement("input");
    uploadInp.type = "file";
    uploadInp.accept = "image/*";
    uploadInp.hidden = true;
    uploadInp.addEventListener("change", async () => {
        const f = uploadInp.files?.[0];
        uploadInp.value = "";
        if (!f) return;
        await uploadAndScanFile(f);
    });
    const uploadBtn = button("+ Upload & Eye Scan", "Upload an image to h3_refs, run 2.5 MP Eye Scan, and save to Reference Bible", () => uploadInp.click());
    bibleRight.append(syncRefModsBtn, castAllBtn, saveRailBtn, uploadBtn, uploadInp);
    bibleHead.append(bibleLeft, bibleRight);

    const bibleBody = el("div", "h3st-shell");
    const bibleFilterRow = el("div", "h3st-row");
    const bibleSearchInp = el("input", "h3e-writer-brief");
    bibleSearchInp.type = "text";
    bibleSearchInp.style.flex = "1 1 160px";
    bibleSearchInp.placeholder = "Search Reference Bible (name, @tag, refmod, ethnicity, outfit)…";
    bibleSearchInp.addEventListener("input", () => {
        bibleQuery = bibleSearchInp.value;
        renderBibleCardsOnly();
    });
    const clearRailBtn = button("Clear Rail", "Clear wired refs in ref_plan", () => {
        setRefPlan(JSON.stringify({ refs: [], subjects: {} }));
        renderReferenceBible();
    });

    const bfBtns = {};
    for (const [fk, fl] of [["all", "All"], ["subject", "Cast"], ["place", "Plates"], ["prop", "Props"], ["refmod", "⬡ RefMods"]]) {
        const b = button(fl, `Show ${fl}`, () => {
            bibleFilter = fk;
            renderReferenceBible();
        });
        b.style.padding = "2px 7px";
        b.style.fontSize = "11px";
        bfBtns[fk] = b;
        bibleFilterRow.appendChild(b);
    }
    bibleFilterRow.append(bibleSearchInp, clearRailBtn);
    const bibleGrid = el("div", "h3st-bible-grid");
    bibleBody.append(bibleFilterRow, bibleGrid);
    bibleBox.append(bibleHead, bibleBody);

    function syncDialogueLockBadge() {
        const st = readNodeDialogueLock(node);
        if (!st.widgetFound) {
            dialogueLockBadge.hidden = true;
            return;
        }
        dialogueLockBadge.hidden = false;
        if (st.enabled) {
            dialogueLockBadge.textContent = "Dialogue Lock: ON";
            dialogueLockBadge.className = "h3st-pill h3st-pill-ok";
            dialogueLockBadge.title = `Characters say only the lines you wrote (${st.mode}). Click to turn off.`;
        } else {
            dialogueLockBadge.textContent = "Dialogue Lock: OFF";
            dialogueLockBadge.className = "h3st-pill";
            dialogueLockBadge.title = "Characters may add or change words. Click to hold them to the lines you wrote.";
        }
    }

    function readRefPlanObj() {
        return readRefPlanDoc(getRefPlan());
    }

    function writeRefPlanObj(doc) {
        setRefPlan(JSON.stringify(doc));
        onSummarySync?.();
    }

    function sameRefItem(r, item) {
        const rSrc = String(r?.source || "image").toLowerCase();
        const iSrc = String(item?.source || "image").toLowerCase();
        return rSrc === iSrc && String(r?.file || "").toLowerCase() === String(item?.file || "").toLowerCase();
    }

    function refmodRailFields(item) {
        if (String(item?.source || "image") !== "refmod") return {};
        const out = { source: "refmod" };
        if (item.strength != null && Number(item.strength) !== 1) {
            out.strength = Number(item.strength);
        }
        if (item.step_curve && item.step_curve !== "full") {
            out.step_curve = item.step_curve;
        }
        if (Array.isArray(item.members) && item.members.length) {
            out.members = item.members.slice();
        }
        return out;
    }

    function nextOpenSubjectSlot(refsList) {
        const used = new Set((refsList || []).map((r) => Number(r.subject)).filter((n) => Number.isFinite(n) && n >= 1));
        for (let n = 1; n <= 9; n++) if (!used.has(n)) return n;
        return 9;
    }

    function assignBibleItemToSlot(item, roleTarget) {
        const doc = readRefPlanObj();
        const wasSame = doc.refs.some((r) => sameRefItem(r, item) && (r.subject ? `S${r.subject}` : (r.retention === "prop" ? "Prop" : "Plate")) === roleTarget);
        const refs = doc.refs.filter((r) => !sameRefItem(r, item));
        const subjects = Object.assign({}, doc.subjects);

        // Clean up unused subject metadata for subjects no longer present on kept refs
        const cleanUnusedSubjects = (list) => {
            const liveSubs = new Set(list.map((r) => r.subject).filter((x) => x !== null && x !== undefined));
            for (const k of Object.keys(subjects)) {
                if (!liveSubs.has(Number(k))) delete subjects[k];
            }
        };

        if (roleTarget === "__remove__" || wasSame) {
            cleanUnusedSubjects(refs);
            doc.refs = refs;
            doc.subjects = subjects;
            writeRefPlanObj(doc);
            renderReferenceBible();
            return;
        }

        const usedSlots = new Set(refs.map((r) => Number(r.slot || 0)).filter((n) => n >= 1));
        const pickFreeSlot = (prefer = 0) => {
            if (prefer >= 1 && prefer <= 9 && !usedSlots.has(prefer)) return prefer;
            for (let n = 1; n <= 9; n++) if (!usedSlots.has(n)) return n;
            return refs.length + 1;
        };

        if (roleTarget === "Plate" || roleTarget === "Prop") {
            const slot = pickFreeSlot(0);
            refs.push({
                slot, tag: item.tag || "plate", file: item.file,
                subject: null, retention: roleTarget === "Prop" ? "prop" : "reference", desc: item.desc || "",
                ...refmodRailFields(item),
            });
        } else {
            const sn = Math.max(1, Math.min(9, Number(String(roleTarget).replace(/\D+/g, "")) || nextOpenSubjectSlot(refs)));
            const filtered = refs.filter((r) => Number(r.subject) !== sn);
            const usedAfter = new Set(filtered.map((r) => Number(r.slot || 0)).filter((n) => n >= 1));
            let slot = sn;
            if (usedAfter.has(slot)) {
                slot = 1;
                while (usedAfter.has(slot) && slot < 9) slot++;
            }
            filtered.push({
                slot, tag: item.tag || `subject${sn}`, file: item.file,
                subject: sn, retention: "fully_preserved", desc: item.desc || "",
                voice: item.voice || "",
                ...refmodRailFields(item),
            });
            subjects[sn] = {
                name: item.char_name || item.name || "",
                locked: item.locked || "",
                context: item.context || "",
            };
            filtered.sort((a, b) => Number(a.slot || 0) - Number(b.slot || 0));
            cleanUnusedSubjects(filtered);
            doc.refs = filtered;
            doc.subjects = subjects;
            writeRefPlanObj(doc);
            renderReferenceBible();
            return;
        }
        refs.sort((a, b) => Number(a.slot || 0) - Number(b.slot || 0));
        cleanUnusedSubjects(refs);
        doc.refs = refs;
        doc.subjects = subjects;
        writeRefPlanObj(doc);
        renderReferenceBible();
    }

    function castFilteredToRail() {
        const cast = refBankItems.filter((it) => {
            if (bibleFilter === "refmod" && it.source !== "refmod") return false;
            if (it.role !== "subject") return false;
            if (!bibleQuery) return true;
            return `${it.name} ${it.tag} ${it.file} ${it.desc}`.toLowerCase().includes(bibleQuery.toLowerCase());
        });
        if (!cast.length) return;
        const doc = { refs: [], subjects: {} };
        cast.slice(0, 9).forEach((it, idx) => {
            const sn = idx + 1;
            doc.refs.push({
                slot: sn, tag: it.tag || `subject${sn}`, file: it.file,
                subject: sn, retention: "fully_preserved", desc: it.desc || "", voice: it.voice || "",
                ...refmodRailFields(it),
            });
            doc.subjects[sn] = { name: it.char_name || it.name || "", locked: it.locked || "", context: it.context || "" };
        });
        writeRefPlanObj(doc);
        renderReferenceBible();
        say(`Cast ${Math.min(9, cast.length)} Reference Bible subject(s) onto S1..S${Math.min(9, cast.length)}.`, "hint");
    }

    function renderBibleCardsOnly() {
        const doc = readRefPlanObj();
        const nextSub = nextOpenSubjectSlot(doc.refs);
        const byKeySlot = new Map();
        for (const r of doc.refs) {
            if (!r.file) continue;
            const k = `${String(r.source || "image").toLowerCase()}:${String(r.file).toLowerCase()}`;
            byKeySlot.set(k, r.subject ? `S${r.subject}` : (r.retention === "prop" ? "Prop" : "Plate"));
        }
        const q = bibleQuery.trim().toLowerCase();
        const visible = refBankItems.filter((it) => {
            if (bibleFilter === "refmod") {
                if (it.source !== "refmod") return false;
            } else if (bibleFilter !== "all" && it.role !== bibleFilter) {
                return false;
            }
            if (!q) return true;
            return `${it.name} ${it.tag} ${it.file} ${it.source || ""} ${it.refmod_role || ""} ${it.desc} ${it.voice}`.toLowerCase().includes(q);
        });

        bibleGrid.textContent = "";
        if (!visible.length) {
            const emptyMsg = el("div", "h3e-note", refBankItems.length ? "No Reference Bible items match this filter." : "No saved Reference Bible entries yet — click + Upload & Eye Scan, ↻ RefMods, or Save Rail → Bible.");
            bibleGrid.appendChild(emptyMsg);
            return;
        }
        const frag = document.createDocumentFragment();
        for (const it of visible.slice(0, 80)) {
            const isMod = it.source === "refmod";
            const itemKey = `${isMod ? "refmod" : "image"}:${String(it.file || "").toLowerCase()}`;
            const activeSlot = byKeySlot.get(itemKey) || "";
            const card = el("div", "h3st-bcard" + (activeSlot ? " h3st-bwired" : ""));
            const top = el("div", "h3st-btop");
            const thumbUrl = `${SANDTIE_THUMB_URL}?file=${encodeURIComponent(it.file)}&source=${isMod ? "refmod" : "image"}&w=128&v=${it.mtime || 1}`;
            if (isMod && it.refmod_has_looks === false) {
                top.appendChild(el("div", "h3st-bthumb", "⬡"));
            } else {
                const img = document.createElement("img");
                img.className = "h3st-bthumb";
                img.loading = "lazy";
                img.alt = it.name || it.tag;
                img.src = thumbUrl;
                if (isMod) {
                    img.addEventListener("error", () => {
                        const ph = el("div", "h3st-bthumb", "⬡");
                        img.replaceWith(ph);
                    });
                }
                top.appendChild(img);
            }
            const meta = el("div");
            meta.style.minWidth = "0";
            meta.style.flex = "1 1 auto";
            const nm = el("div", null, `${it.name || it.tag} `);
            nm.style.fontWeight = "700";
            nm.style.fontSize = "11.5px";
            nm.style.whiteSpace = "nowrap";
            nm.style.overflow = "hidden";
            nm.style.textOverflow = "ellipsis";
            const tagSp = el("span", null, `@${it.tag}`);
            tagSp.style.color = "var(--htc-muted, var(--h3-muted))";
            tagSp.style.fontWeight = "400";
            nm.appendChild(tagSp);
            const metaBits = [it.role];
            if (isMod) {
                metaBits.push(`⬡ ${it.refmod_format || "refmod"}${it.refmod_tokens ? " · " + it.refmod_tokens + "t" : ""}`);
                if (it.strength != null && Number(it.strength) !== 1) metaBits.push(`×${Number(it.strength)}`);
                if (it.step_curve && it.step_curve !== "full") metaBits.push(it.step_curve);
            }
            if (it.voice) metaBits.push("♪ " + it.voice);
            const subMeta = el("div", null, metaBits.join(" · "));
            subMeta.style.fontSize = "10px";
            subMeta.style.color = "var(--htc-muted, var(--h3-muted))";
            meta.append(nm, subMeta);
            top.appendChild(meta);
            if (isMod) {
                const rmPill = el("span", "h3st-pill", "⬡");
                rmPill.title = `RefMod (${it.file})`;
                top.appendChild(rmPill);
            }
            if (activeSlot) top.appendChild(el("span", "h3st-pill h3st-pill-accent", activeSlot));

            const desc = el("div", "h3st-bdesc", it.desc || (isMod ? `RefMod: ${it.file}` : "Pending Eye Scan…"));
            const acts = el("div", "h3st-row");
            if (it.role === "subject") {
                if (activeSlot && activeSlot.startsWith("S")) {
                    const rmBtn = button(`✓ ${activeSlot} ×`, `Wired as ${activeSlot} — click to remove from rail`, () => assignBibleItemToSlot(it, "__remove__"), "h3e-btn h3st-chip-on");
                    rmBtn.style.padding = "2px 6px";
                    rmBtn.style.fontSize = "10.5px";
                    acts.appendChild(rmBtn);
                } else {
                    const nextBtn = button(`+ S${nextSub}`, `Wire into next open slot (S${nextSub}) — supports S1 through S9`, () => assignBibleItemToSlot(it, `S${nextSub}`));
                    nextBtn.style.padding = "2px 6px";
                    nextBtn.style.fontSize = "10.5px";
                    acts.appendChild(nextBtn);
                }
                const slotSel = el("select", "h3e-select");
                slotSel.style.maxWidth = "56px";
                slotSel.style.padding = "2px 4px";
                slotSel.style.fontSize = "10.5px";
                slotSel.title = "Pick exact cast slot S1..S9";
                const phOpt = el("option", null, activeSlot || "S#");
                phOpt.value = "";
                slotSel.appendChild(phOpt);
                for (let n = 1; n <= 9; n++) {
                    const o = el("option", null, `S${n}`);
                    o.value = `S${n}`;
                    slotSel.appendChild(o);
                }
                slotSel.addEventListener("change", () => {
                    if (slotSel.value) assignBibleItemToSlot(it, slotSel.value);
                });
                acts.appendChild(slotSel);
            } else {
                const slotRole = it.role === "prop" ? "Prop" : "Plate";
                const cb = button(activeSlot === slotRole ? `✓ ${slotRole} ×` : `+ ${slotRole}`, activeSlot === slotRole ? `Remove ${slotRole} from rail` : `Wire as ${slotRole}`, () => assignBibleItemToSlot(it, activeSlot === slotRole ? "__remove__" : slotRole));
                cb.style.padding = "2px 6px";
                cb.style.fontSize = "10.5px";
                if (activeSlot === slotRole) cb.classList.add("h3st-chip-on");
                acts.appendChild(cb);
            }
            const scanBtn = button("👁", "Run 2.5 MP Eye Scan on this reference", () => scanBibleItem(it));
            scanBtn.style.padding = "2px 6px";
            scanBtn.style.fontSize = "10.5px";
            const editBtn = button("✎", "Edit Reference Bible name, @tag, role, voice & description", () => {
                editingCardId = editingCardId === it.id ? "" : it.id;
                renderBibleCardsOnly();
            });
            editBtn.style.padding = "2px 6px";
            editBtn.style.fontSize = "10.5px";
            if (editingCardId === it.id) editBtn.classList.add("h3st-chip-on");
            const delBtn = button("×", "Remove from Reference Bible", () => deleteBibleItem(it));
            delBtn.style.padding = "2px 6px";
            delBtn.style.fontSize = "10.5px";
            acts.append(scanBtn, editBtn, delBtn);

            card.append(top, desc, acts);

            if (editingCardId === it.id) {
                const ed = el("div", "h3st-shell");
                ed.style.paddingTop = "4px";
                ed.style.borderTop = "1px solid var(--h3-border-soft)";
                const nmInp = el("input", "h3e-writer-brief");
                nmInp.type = "text";
                nmInp.value = it.name || "";
                nmInp.placeholder = "Display name";
                const tagInp = el("input", "h3e-writer-brief");
                tagInp.type = "text";
                tagInp.value = it.tag || "";
                tagInp.placeholder = "@tag";
                const roleSel = el("select", "h3e-select");
                for (const rk of ["subject", "place", "prop", "storyboard"]) {
                    const o = el("option", null, rk);
                    o.value = rk;
                    roleSel.appendChild(o);
                }
                roleSel.value = it.role || "subject";
                const curVoice = String(it.voice || "").trim();
                const voiceSel = el("select", "h3e-select");
                voiceSel.style.flex = "1 1 150px";
                voiceSel.title = "Pick an audio clip (.mp3/.wav/.flac/.ogg/.m4a) from input/h3_refs/";
                const voiceInp = el("input", "h3e-writer-brief");
                voiceInp.type = "text";
                voiceInp.style.flex = "1 1 120px";
                voiceInp.value = curVoice;
                voiceInp.placeholder = "or type voice filename";
                const audioPrev = document.createElement("audio");
                audioPrev.controls = true;
                audioPrev.style.height = "26px";
                audioPrev.style.maxWidth = "210px";
                const syncAudioPrev = (vname) => {
                    const clean = String(vname || "").trim();
                    if (clean) {
                        audioPrev.hidden = false;
                        audioPrev.src = `/view?filename=${encodeURIComponent(clean)}&subfolder=h3_refs&type=input`;
                    } else {
                        audioPrev.hidden = true;
                        audioPrev.removeAttribute("src");
                    }
                };
                const fillVoiceSelect = (selectedName) => {
                    const chosen = String(selectedName || "").trim();
                    voiceSel.textContent = "";
                    const noneOpt = el("option", null, "— No voice —");
                    noneOpt.value = "";
                    voiceSel.appendChild(noneOpt);
                    const seen = new Set();
                    for (const fn of refBankAudioFiles) {
                        if (!fn || seen.has(fn)) continue;
                        seen.add(fn);
                        const o = el("option", null, `♪ ${fn}`);
                        o.value = fn;
                        voiceSel.appendChild(o);
                    }
                    if (chosen && !seen.has(chosen)) {
                        const o = el("option", null, `♪ ${chosen}`);
                        o.value = chosen;
                        voiceSel.appendChild(o);
                    }
                    voiceSel.value = chosen;
                    syncAudioPrev(chosen);
                };
                fillVoiceSelect(curVoice);
                voiceSel.addEventListener("change", () => {
                    voiceInp.value = voiceSel.value;
                    syncAudioPrev(voiceSel.value);
                });
                voiceInp.addEventListener("input", () => {
                    const typed = voiceInp.value.trim();
                    if (refBankAudioFiles.includes(typed) || !typed) {
                        voiceSel.value = typed;
                    }
                    syncAudioPrev(typed);
                });

                const voiceUpInp = document.createElement("input");
                voiceUpInp.type = "file";
                voiceUpInp.accept = "audio/*,.mp3,.wav,.flac,.ogg,.m4a,.aac";
                voiceUpInp.hidden = true;
                voiceUpInp.addEventListener("change", async () => {
                    const vf = voiceUpInp.files?.[0];
                    voiceUpInp.value = "";
                    if (!vf) return;
                    try {
                        say(`Uploading voice ${vf.name}…`, "hint");
                        const fd = new FormData();
                        fd.append("files", vf, vf.name);
                        const upR = await fetch(UPLOAD_URL, { method: "POST", body: fd });
                        const upJ = await upR.json();
                        const savedAudio = upJ?.files?.[0]?.name;
                        if (!upR.ok || !upJ?.ok || !savedAudio) {
                            return say(upJ?.error || "Audio upload failed.", "error");
                        }
                        if (!refBankAudioFiles.includes(savedAudio)) {
                            refBankAudioFiles = [savedAudio, ...refBankAudioFiles];
                        }
                        voiceInp.value = savedAudio;
                        fillVoiceSelect(savedAudio);
                        notifyMediaPickerRefresh();
                        say(`Uploaded ${savedAudio} — click Save to store on card.`, "hint");
                    } catch (err) {
                        say(String(err), "error");
                    }
                });
                const voiceUpBtn = button("+ Audio", "Upload an .mp3 / .wav / .flac voice reference into h3_refs/", () => voiceUpInp.click());

                const descInp = el("textarea", "h3e-json");
                descInp.rows = 2;
                descInp.value = it.desc || "";

                let strInp = null;
                let curveSel = null;
                if (isMod) {
                    strInp = el("input", "h3e-writer-brief");
                    strInp.type = "number";
                    strInp.min = "0";
                    strInp.max = "3";
                    strInp.step = "0.05";
                    strInp.style.maxWidth = "68px";
                    strInp.title = "RefMod strength (default 1.0)";
                    strInp.value = String(it.strength ?? 1.0);
                    curveSel = el("select", "h3e-select");
                    curveSel.style.maxWidth = "115px";
                    curveSel.title = "RefMod per-step denoising curve";
                    for (const sc of ["full", "early_lock", "late_detail", "fade", "mid_peak"]) {
                        const o = el("option", null, sc);
                        o.value = sc;
                        curveSel.appendChild(o);
                    }
                    curveSel.value = it.step_curve || "full";
                }

                const saveCardBtn = button("Save", "Save changes to Reference Bible (also updates wired rail rows)", async () => {
                    const nextName = nmInp.value.trim();
                    const nextTag = tagInp.value.trim().replace(/^@/, "");
                    const nextRole = roleSel.value;
                    const nextVoice = (voiceInp.value.trim() || voiceSel.value || "").trim();
                    const nextDesc = descInp.value.trim();
                    const nextStrength = strInp ? (Number(strInp.value) || 1.0) : undefined;
                    const nextCurve = curveSel ? (curveSel.value || "full") : undefined;
                    const r = await fetch(SANDTIE_REFBANK_URL, {
                        method: "POST", headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({
                            action: "save",
                            item: {
                                id: it.id, file: it.file, source: it.source || "image",
                                name: nextName,
                                char_name: nextName.split(" ")[0],
                                tag: nextTag,
                                role: nextRole, voice: nextVoice, desc: nextDesc,
                                ...(isMod ? { strength: nextStrength, step_curve: nextCurve } : {}),
                            },
                        }),
                    });
                    const j = await r.json();
                    if (j.ok) {
                        refBankItems = j.items || [];
                        if (Array.isArray(j.audio_files)) refBankAudioFiles = j.audio_files;
                        // Keep any already-wired rail row in sync immediately so the user never has to re-wire or visit Ref Rail.
                        const doc = readRefPlanObj();
                        let syncedRail = false;
                        for (const row of doc.refs) {
                            if (sameRefItem(row, it)) {
                                row.voice = nextVoice;
                                if (nextDesc) row.desc = nextDesc;
                                if (nextTag) row.tag = nextTag;
                                if (isMod) {
                                    row.source = "refmod";
                                    if (nextStrength !== 1) row.strength = nextStrength;
                                    else delete row.strength;
                                    if (nextCurve && nextCurve !== "full") row.step_curve = nextCurve;
                                    else delete row.step_curve;
                                }
                                if (row.subject && doc.subjects?.[row.subject]) {
                                    doc.subjects[row.subject].name = (nextName.split(" ")[0]) || doc.subjects[row.subject].name || "";
                                }
                                syncedRail = true;
                            }
                        }
                        if (syncedRail) writeRefPlanObj(doc);
                        editingCardId = "";
                        renderReferenceBible();
                        say(`Updated ${nextName || it.file}${syncedRail ? " (+ synced rail)" : ""}.`, "hint");
                    }
                }, "h3e-btn h3e-btn-accent");
                const r1 = el("div", "h3st-row");
                r1.append(nmInp, tagInp, roleSel);
                if (strInp && curveSel) r1.append(strInp, curveSel);
                const r2 = el("div", "h3st-row");
                r2.append(voiceSel, voiceUpBtn, voiceUpInp, voiceInp, audioPrev, saveCardBtn);
                ed.append(r1, descInp, r2);
                card.appendChild(ed);
            }

            frag.appendChild(card);
        }
        bibleGrid.appendChild(frag);
    }

    function renderReferenceBible() {
        syncDialogueLockBadge();
        const doc = readRefPlanObj();
        bibleToggleBtn.textContent = `${bibleOpen ? "▾" : "▸"} 📖 Reference Bible (${refBankItems.length} Saved)`;
        bibleToggleBtn.classList.toggle("h3st-chip-on", bibleOpen);
        bibleBody.hidden = !bibleOpen;
        bibleWiredPills.textContent = "";
        for (const r of doc.refs) {
            if (!r.file) continue;
            const modMark = r.source === "refmod" ? "⬡ " : "";
            const badgeLbl = r.subject ? `${modMark}S${r.subject}: @${r.tag} ×` : `${modMark}${r.retention === "prop" ? "Prop" : "Plate"}: @${r.tag} ×`;
            const pBtn = button(badgeLbl, `Click to unassign @${r.tag}`, () => assignBibleItemToSlot({ file: r.file, source: r.source || "image" }, "__remove__"), "h3st-pill h3st-pill-accent");
            pBtn.style.cursor = "pointer";
            bibleWiredPills.appendChild(pBtn);
        }
        const counts = { all: refBankItems.length, subject: 0, place: 0, prop: 0, refmod: 0 };
        for (const it of refBankItems) {
            counts[it.role] = (counts[it.role] || 0) + 1;
            if (it.source === "refmod") counts.refmod += 1;
        }
        for (const [fk, b] of Object.entries(bfBtns)) {
            const lbl = fk === "all" ? "All" : (fk === "subject" ? "Cast" : (fk === "place" ? "Plates" : (fk === "prop" ? "Props" : "⬡ RefMods")));
            b.textContent = `${lbl} (${counts[fk] || 0})`;
            b.classList.toggle("h3st-chip-on", bibleFilter === fk);
        }
        if (bibleOpen) renderBibleCardsOnly();
    }

    async function syncRefModsToBible() {
        try {
            say("Scanning models/refmods/ & RefLoRAs into Reference Bible…", "hint");
            const r = await fetch(SANDTIE_REFBANK_URL, {
                method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ action: "sync_refmods" }),
            });
            const j = await r.json();
            if (!j.ok) return say(j.error || "RefMod sync failed.", "error");
            refBankItems = j.items || [];
            if (Array.isArray(j.audio_files)) refBankAudioFiles = j.audio_files;
            bibleOpen = true;
            renderReferenceBible();
            const nMods = refBankItems.filter((x) => x.source === "refmod").length;
            say(`Synced ${nMods} RefMod(s) into Reference Bible (${refBankItems.length} total).`, "hint");
        } catch (err) {
            say(String(err), "error");
        }
    }

    async function importRailToBible() {
        const r = await fetch(SANDTIE_REFBANK_URL, {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ action: "import_rail", ref_plan: getRefPlan(), voice_files: getVoiceFiles() }),
        });
        const j = await r.json();
        if (j.ok) {
            refBankItems = j.items || [];
            if (Array.isArray(j.audio_files)) refBankAudioFiles = j.audio_files;
            renderReferenceBible();
            say(`Saved rail references into Reference Bible (${refBankItems.length} total).`, "hint");
        }
    }

    async function scanBibleItem(item) {
        say(`Eye-Scanning ${item.file} at 2.5 MP…`, "hint");
        const r = await fetch(SANDTIE_REFBANK_URL, {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ action: "scan", id: item.id, file: item.file, source: item.source || "image", role: item.role, auto_wake: Boolean(flavors.wake_writer) }),
        });
        const j = await r.json();
        if (!j.ok) return say(j.error || "Eye Scan failed", "error");
        refBankItems = j.items || [];
        if (Array.isArray(j.audio_files)) refBankAudioFiles = j.audio_files;
        renderReferenceBible();
        say(`Eye Scan updated ${item.name || item.file}.`, "hint");
    }

    async function deleteBibleItem(item) {
        const r = await fetch(SANDTIE_REFBANK_URL, {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ action: "delete", id: item.id, file: item.file, source: item.source || "image" }),
        });
        const j = await r.json();
        if (j.ok) {
            refBankItems = j.items || [];
            if (Array.isArray(j.audio_files)) refBankAudioFiles = j.audio_files;
            renderReferenceBible();
        }
    }

    async function uploadAndScanFile(file) {
        const fd = new FormData();
        fd.append("file", file, file.name);
        const upRes = await fetch(UPLOAD_URL, { method: "POST", body: fd });
        const upJson = await upRes.json();
        const savedName = upJson?.files?.[0]?.name;
        if (!savedName) return say(upJson?.error || "Upload failed", "error");
        notifyMediaPickerRefresh();
        say(`Uploaded ${savedName} — running 2.5 MP Eye Scan…`, "hint");
        const r = await fetch(SANDTIE_REFBANK_URL, {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ action: "scan", file: savedName, role: "auto", auto_wake: Boolean(flavors.wake_writer) }),
        });
        const j = await r.json();
        if (j.ok) {
            refBankItems = j.items || [];
            if (Array.isArray(j.audio_files)) refBankAudioFiles = j.audio_files;
            bibleOpen = true;
            renderReferenceBible();
            say(`Added ${savedName} to Reference Bible.`, "hint");
        } else {
            say(j.error || "Upload succeeded, scan failed.", "error");
        }
    }

    function mountInto({ clipTargetEl, bibleTargetEl }) {
        if (clipTargetEl) clipTargetEl.appendChild(clipDrawer);
        if (bibleTargetEl) bibleTargetEl.appendChild(bibleBox);
        renderReferenceBible();
    }

    function setCatalogData({ ref_bank, audio_files, video_files } = {}) {
        if (Array.isArray(ref_bank)) refBankItems = ref_bank;
        if (Array.isArray(audio_files)) refBankAudioFiles = audio_files;
        if (Array.isArray(video_files)) {
            refBankVideoFiles = video_files;
            fillVideoSelect(vidInput.value.trim());
        }
        // Only when the bank itself changed: a plain status refresh must not rebuild the
        // cards, that would throw away what is being typed in an open card.
        if (Array.isArray(ref_bank)) renderReferenceBible();
    }

    return {
        mountInto,
        setCatalogData,
        renderReferenceBible,
        syncDialogueLockBadge,
        openBible: () => { bibleOpen = true; renderReferenceBible(); },
        toggleClipDrawer: () => {
            const open = clipDrawer.hidden;
            clipDrawer.hidden = !open;
            onClipToggleChanged?.(open);
            if (open) refreshStatus?.(false);
            return open;
        },
        setClipDrawerOpen: (open) => {
            clipDrawer.hidden = !open;
            onClipToggleChanged?.(Boolean(open));
        },
        isClipDrawerOpen: () => !clipDrawer.hidden,
        getExtractedVideoData: () => extractedVideoData,
        resetExtractedClipState,
    };
}
