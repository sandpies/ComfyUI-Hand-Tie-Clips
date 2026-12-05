/**
 * Round-2 Extend pane (extend mode, Phase C).
 *
 * Owns the source clip the chain continues (`extend_video_file`, slot 115) and
 * the display-only "clip ends on" note (node property `h3_extend_ends_on`, never
 * sent to Python). Facts and preflight come from POST /h3_ref_chain/extend/probe
 * (headers only, no GPU). The beats stay in Script: hop 1 continues the clip.
 *
 * The helpers exported at the top are read by the Script chip row, the
 * Timeline scrubber, the Run banner and the collapsed pill, so every surface
 * shows the same numbers from one cached probe.
 */

import { el, widgetByName } from "../editor/widget_utils.js";
import { createPicker, viewUrl } from "../editor/media_picker.js";
import { readPlan, chainSeconds, nodeResolutionInfo } from "./r2_store.js";

export const EXTEND_WIDGET = "extend_video_file";
export const ENDS_ON_PROP = "h3_extend_ends_on";
const PROBE_URL = "/h3_ref_chain/extend/probe";
const OVERLAP_S = 22 / 24; // hop 1 drops its pinned overlap, like any continuation

/* -- shared helpers ------------------------------------------------------- */

export function extendFile(node) {
    return String(widgetByName(node, EXTEND_WIDGET)?.value || "").trim();
}

function runDims(node) {
    const m = /(\d+)\D+(\d+)/.exec(nodeResolutionInfo(node).dimsLabel || "");
    return m ? { width: Number(m[1]), height: Number(m[2]) } : { width: 0, height: 0 };
}

function probeKey(node) {
    const { width, height } = runDims(node);
    return `${extendFile(node)}|${width}x${height}`;
}

/** The cached probe for the current file + run size, or null (not probed yet). */
export function extendProbe(node) {
    const p = node._h3ExtendProbe;
    return p && p.key === probeKey(node) ? p.data : null;
}

/** Fetch the probe once per (file, size); resolves to the result or null. */
export async function probeExtend(node, { force = false } = {}) {
    const file = extendFile(node);
    if (!file) { node._h3ExtendProbe = null; return null; }
    const key = probeKey(node);
    if (!force && node._h3ExtendProbe?.key === key) return node._h3ExtendProbe.data;
    if (node._h3ExtendProbing === key) return null;
    node._h3ExtendProbing = key;
    let data;
    try {
        const r = await fetch(PROBE_URL, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ file, ...runDims(node) }),
        });
        data = await r.json().catch(() => ({}));
        if (!r.ok && !data.checks) {
            data = { ok: false, checks: [{ level: "err", text: data.error || `probe failed (HTTP ${r.status})` }] };
        }
    } catch (e) {
        // Server down / route missing (ComfyUI not restarted): say so, don't block.
        data = { ok: true, checks: [{ level: "warn", text: `could not probe the clip (${e.message || e}); restart ComfyUI?` }] };
    } finally {
        if (node._h3ExtendProbing === key) node._h3ExtendProbing = null;
    }
    if (key !== probeKey(node)) return null; // file changed while we waited
    node._h3ExtendProbe = { key, data };
    return data;
}

export function extendSeconds(node) {
    return Number(extendProbe(node)?.seconds) || 0;
}

/** Probe checks + the client mirror of the Python gate, as [{level, text}]. */
export function extendChecks(node) {
    if (!extendFile(node)) return [];
    const p = extendProbe(node);
    const out = p ? [...(p.checks || [])] : [{ level: "warn", text: "probing the clip…" }];
    const list = readPlan(node).shots || [];
    if (!list.length) out.push({ level: "warn", text: "no hops yet: add hop 1 in Script" });
    else if (!String(list[0]?.beat || "").trim()) out.push({ level: "warn", text: "hop 1 has no beat: say how the action carries on" });
    if (String(list[0]?.anchor || "") === "restart") out.push({ level: "err", text: "hop 1 is anchor=restart: it would throw the clip away" });
    const pm = String(widgetByName(node, "pin_mech")?.value || "auto");
    if (pm !== "auto" && pm !== "motion_context") out.push({ level: "err", text: `pin_mech=${pm}: extend needs motion_context (RUN)` });
    if (String(widgetByName(node, "tone_compensate")?.value || "off") !== "off") out.push({ level: "err", text: "tone_compensate must be off under extend (RUN)" });
    if (String(widgetByName(node, "pin_renorm")?.value || "off") !== "off" || Number(widgetByName(node, "pin_noise")?.value || 0) > 0) out.push({ level: "err", text: "pin_renorm must be off and pin_noise 0 under extend (RUN)" });
    if (String(widgetByName(node, "last_frame_guide")?.value || "") === "still") out.push({ level: "err", text: "last_frame_guide=still has nothing to pin under extend (RUN)" });
    if (String(widgetByName(node, "swap_script")?.value || "").trim()) out.push({ level: "err", text: "swap_script is set: SWAP replaces the plan" });
    if (String(widgetByName(node, "start_image_file")?.value || "").trim()) out.push({ level: "ok", text: "start image is ignored: the clip's tail is hop 1's anchor" });
    return out;
}

/** `err` checks: these block the run (the Python gate refuses them too). */
export function extendErrors(node) {
    return extendChecks(node).filter((c) => c.level === "err").map((c) => c.text);
}

/** {src, hops, total, n} in seconds for the summary lines. */
export function extendTotals(node, shots) {
    const list = shots || readPlan(node).shots || [];
    const src = extendSeconds(node);
    const hops = list.length ? Math.max(0, chainSeconds(node, list) - OVERLAP_S) : 0;
    return { src, hops, total: src + hops, n: list.length };
}

export function extendPillText(node, shots) {
    const file = extendFile(node);
    if (!file) return "";
    const t = extendTotals(node, shots);
    const src = t.src ? ` (${t.src.toFixed(1)} s)` : "";
    return `EXTEND · ${file}${src} · +${t.n} hop${t.n === 1 ? "" : "s"} → ${t.total.toFixed(1)} s`;
}

/** A muted <video> parked on the clip's last frame. */
export function lastFrameVideo(file, cls = "r2-ext-last") {
    const v = el("video", cls);
    v.muted = true;
    v.playsInline = true;
    v.preload = "metadata";
    v.src = viewUrl(file);
    v.addEventListener("loadedmetadata", () => {
        try { v.currentTime = Math.max(0, (v.duration || 0) - 0.05); } catch (_) { /* */ }
    }, { once: true });
    return v;
}

/* -- pane ----------------------------------------------------------------- */

export function createExtendPane(node, { onChange, onOpenTimeline, onOpenScript } = {}) {
    const root = el("div", "r2-extend");

    /* toolbar */
    const bar = el("div", "r2-ext-bar");
    bar.appendChild(el("b", "r2-ext-title", "Extend a clip"));
    const fileLbl = el("span", "r2-muted");
    bar.append(fileLbl, el("span", "spacer"));
    const clearBtn = el("button", "r2-mini r2-danger", "clear extend");
    clearBtn.type = "button";
    clearBtn.title = "Stop extending: empties extend_video_file and the ends-on note. Hops stay.";
    bar.appendChild(clearBtn);
    root.appendChild(bar);

    const intro = el("div", "r2-ext-intro r2-muted",
        "Pick an existing clip. Hop 1 continues its last frames and sound; the output is the clip "
        + "followed by your hops. Write the new beats in Script as usual.");
    root.appendChild(intro);

    /* body: left = clip, right = notes + preflight */
    const body = el("div", "r2-ext-body");
    const left = el("div", "r2-ext-col");
    const right = el("div", "r2-ext-col");
    body.append(left, right);
    root.appendChild(body);

    left.appendChild(el("div", "r2-ext-h", "Source clip"));
    const picker = createPicker({
        kind: "video",
        title: "Drop the clip to extend, or click to browse.",
        get: () => extendFile(node),
        set: (name) => setFile(name),
    });
    left.appendChild(picker.root);
    const lastBox = el("div", "r2-ext-lastbox");
    left.appendChild(lastBox);
    const facts = el("ul", "r2-ext-facts");
    left.appendChild(facts);

    right.appendChild(el("div", "r2-ext-h", "The clip ends on"));
    const endsOn = el("textarea", "r2-ext-endson");
    endsOn.placeholder = "Who is where, doing what, what is heard in the last second. "
        + "A note for you while writing hop 1; it is never sent to the model.";
    endsOn.addEventListener("input", () => {
        const v = endsOn.value;
        if (v.trim()) node.properties[ENDS_ON_PROP] = v;
        else delete node.properties[ENDS_ON_PROP];
        onChange?.({ soft: true });
    });
    right.appendChild(endsOn);

    right.appendChild(el("div", "r2-ext-h", "Preflight"));
    const checks = el("ul", "r2-ext-checks");
    right.appendChild(checks);
    right.appendChild(el("div", "r2-ext-seam r2-muted", "Seam check: after render (later)"));

    /* bottom */
    const foot = el("div", "r2-ext-foot");
    const sumEl = el("span", "r2-ext-sum");
    const toScript = el("button", "r2-mini", "write hop 1 → Script");
    toScript.type = "button";
    toScript.addEventListener("click", () => onOpenScript?.());
    const toTl = el("button", "r2-mini", "open in Timeline");
    toTl.type = "button";
    toTl.addEventListener("click", () => onOpenTimeline?.());
    foot.append(sumEl, el("span", "spacer"), toScript, toTl);
    root.appendChild(foot);

    /* clear: same two-click arm as Clear timeline, no undo */
    let armTimer = null;
    function disarm() {
        if (armTimer) clearTimeout(armTimer);
        armTimer = null;
        clearBtn.classList.remove("r2-armed");
        clearBtn.textContent = "clear extend";
    }
    clearBtn.addEventListener("click", () => {
        if (!armTimer) {
            clearBtn.classList.add("r2-armed");
            clearBtn.textContent = "Click again to stop extending";
            armTimer = setTimeout(disarm, 3000);
            return;
        }
        disarm();
        delete node.properties[ENDS_ON_PROP];
        setFile("");
    });

    function setFile(name) {
        const w = widgetByName(node, EXTEND_WIDGET);
        if (!w) return;
        w.value = String(name || "");
        try { w.callback?.(w.value, node.graph?.canvas, node); } catch (_) { /* */ }
        node._h3ExtendProbe = null;
        render();
        onChange?.();
    }

    function li(level, text) {
        const mark = level === "err" ? "✖" : level === "warn" ? "!" : "✓";
        const item = el("li", "r2-ext-" + level);
        item.append(el("i", null, mark), el("span", null, text));
        return item;
    }

    let shownFile = null;
    function paint() {
        const file = extendFile(node);
        const on = Boolean(file);
        fileLbl.textContent = on ? file : "off";
        clearBtn.hidden = !on && !node.properties?.[ENDS_ON_PROP];
        if (document.activeElement !== endsOn) endsOn.value = node.properties?.[ENDS_ON_PROP] || "";
        if (shownFile !== file) {
            shownFile = file;
            lastBox.textContent = "";
            if (on) {
                lastBox.appendChild(lastFrameVideo(file));
                lastBox.appendChild(el("span", "r2-ext-cap", "last frame · hop 1 starts here"));
            }
        }
        facts.textContent = "";
        checks.textContent = "";
        const p = on ? extendProbe(node) : null;
        if (on && p) {
            if (p.seconds != null) facts.appendChild(el("li", null, `${Number(p.seconds).toFixed(1)} s · ${p.frames_24 ?? "?"} frames at 24 fps`));
            if (p.src_fps) facts.appendChild(el("li", null, `source ${Number(p.src_fps).toFixed(2)} fps${Math.abs(p.src_fps - 24) > 0.05 ? " → 24" : ""}`));
            if (p.src_w) facts.appendChild(el("li", null, p.crop_note || `${p.src_w}×${p.src_h}`));
            facts.appendChild(el("li", null, p.has_audio ? "has sound" : "no sound track"));
            facts.appendChild(el("li", null, "last 39 frames (1.6 s) + sound pin hop 1"));
        }
        for (const c of extendChecks(node)) checks.appendChild(li(c.level, c.text));
        if (on) {
            const t = extendTotals(node);
            sumEl.textContent = `Timeline: source ${t.src.toFixed(1)} s + ${t.n} hop${t.n === 1 ? "" : "s"} (${t.hops.toFixed(1)} s) → ${t.total.toFixed(1)} s`;
        } else {
            sumEl.textContent = "Extend is off. Every tab behaves as a normal chain.";
        }
        toScript.hidden = toTl.hidden = !on;
    }

    function render() {
        picker.render();
        paint();
        if (extendFile(node) && !extendProbe(node)) {
            probeExtend(node).then((d) => { if (d) { paint(); onChange?.({ probed: true }); } });
        }
    }

    render();
    return {
        root,
        render,
        destroy() { disarm(); picker.destroy?.(); },
    };
}
