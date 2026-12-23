// Style steering dials shared by Scribe (sandtie_ui.js) and Editorial (editorial_ad.js).
//
// The writers only ever pushed the four slider axes (motion / expression / energy /
// sound) onto HTCSteeringDials. The style dials (crisp lineart, sakuga FX, kinetic
// camera, impact contrast, life) live as RACK rows on that node, so these controls
// write rack rows tagged `src: "writer"` -- rows the user added by hand are never
// touched -- plus the node's `dial_steps` switch.

export const STYLE_DIALS = [
    { file: "htc_crisp_lineart.safetensors", label: "Crisp", tip: "Sharper edges and detail, less smear (anime-leaning: can read CG on live action)." },
    { file: "htc_sakuga_fx.safetensors", label: "Sakuga FX", tip: "Shockwaves, debris, sparks, speed-lines. Heavy particles at +1." },
    { file: "htc_camera_kinetic.safetensors", label: "Kinetic Cam", tip: "Sweeping low / Dutch / orbiting camera; adds low end to the sound." },
    { file: "htc_impact_contrast.safetensors", label: "Impact Contrast", tip: "Hard chiaroscuro, ink-deep shadows, flash highlights." },
    { file: "htc_color_vivid.safetensors", label: "Colour", tip: "Muted -> rich saturated colour (contrast held)." },
    { file: "htc_texture_tactile.safetensors", label: "Texture", tip: "Airbrushed -> tactile skin, fabric, grain. Fine texture is drawn late: use Steps = every step." },
    { file: "htc_life.safetensors", label: "Life", tip: "Hair, fabric, dust and background keep moving (more motion = more smear risk)." },
];
export const STYLE_LEVELS = [["0", "off"], ["0.5", "+0.5"], ["1", "+1"]];
export const STEP_OPTIONS = [
    ["all", "every step"],
    ["early 50% (detail + sound clean)", "early 50% (keeps pace, cleaner detail + sound)"],
    ["early 33%", "early 33%"],
];
const SRC = "writer";

/** rack_json text + {file: strength} -> new rack_json: writer rows replaced, user rows kept. */
export function mergeStyleRack(rackJson, styleMap) {
    let rows = [];
    try { rows = JSON.parse(rackJson || "[]"); } catch (_) { rows = []; }
    if (!Array.isArray(rows)) rows = [];
    const mine = new Set(STYLE_DIALS.map((d) => d.file));
    const kept = rows.filter((r) => !(r && r.src === SRC && mine.has(r.file)));
    const userFiles = new Set(kept.map((r) => r?.file));
    for (const d of STYLE_DIALS) {
        const s = Number(styleMap?.[d.file] || 0);
        if (!s || userFiles.has(d.file)) continue;   // a hand-made row for the same dial wins
        kept.push({ file: d.file, strength: s, on: true, solo: false, hold: false, src: SRC });
    }
    return JSON.stringify(kept);
}

/** Write style rows + dial_steps onto a steering node. -> short summary text. */
export function pushStyle(stNode, styleMap, steps) {
    const rackW = stNode?.widgets?.find((w) => w.name === "rack_json");
    const stepsW = stNode?.widgets?.find((w) => w.name === "dial_steps");
    if (rackW) {
        rackW.value = mergeStyleRack(rackW.value, styleMap);
        try { rackW.callback?.(rackW.value, stNode.graph?.canvas, stNode); } catch (_) {}
    }
    if (stepsW && steps && (stepsW.options?.values || []).includes(steps)) {
        stepsW.value = steps;
        try { stepsW.callback?.(steps, stNode.graph?.canvas, stNode); } catch (_) {}
    }
    const on = STYLE_DIALS.filter((d) => Number(styleMap?.[d.file] || 0))
        .map((d) => `${d.label} +${Number(styleMap[d.file])}`);
    return (on.length ? on.join(", ") : "no style dials") + (steps && steps !== "all" ? `, ${steps.split(" (")[0]} steps` : "");
}

/** Compact controls: one select per style dial + a Steps select. */
export function buildStyleControls(el, getMap, setMap, getSteps, setSteps, selectClass = "h3e-select") {
    const box = el("div", "htc-style-dials");
    box.style.cssText = "display:flex;flex-wrap:wrap;gap:4px 8px;align-items:center;margin-top:4px;color:var(--htc-text, var(--h3-text, inherit));";
    const title = el("span", null, "Style dials:");
    title.style.cssText = "font-size:var(--htc-fs-xs, 11px);color:var(--htc-muted, var(--h3-muted, inherit));font-weight:600;";
    box.appendChild(title);
    for (const d of STYLE_DIALS) {
        const wrap = el("label", null);
        wrap.style.cssText = "display:inline-flex;gap:3px;align-items:center;font-size:var(--htc-fs-xs, 10.5px);color:var(--htc-muted, var(--h3-muted, inherit));";
        wrap.title = d.tip;
        const sel = el("select", selectClass);
        sel.style.fontSize = "var(--htc-fs-xs, 10.5px)";
        sel.style.padding = "1px 4px";
        for (const [v, l] of STYLE_LEVELS) {
            const o = document.createElement("option");
            o.value = v; o.textContent = l;
            sel.appendChild(o);
        }
        sel.value = String(Number(getMap()?.[d.file] || 0));
        sel.addEventListener("change", () => {
            const next = { ...(getMap() || {}) };
            next[d.file] = Number(sel.value) || 0;
            setMap(next);
        });
        wrap.append(el("span", null, d.label), sel);
        box.appendChild(wrap);
    }
    const sw = el("label", null);
    sw.style.cssText = "display:inline-flex;gap:3px;align-items:center;font-size:var(--htc-fs-xs, 10.5px);color:var(--htc-muted, var(--h3-muted, inherit));";
    sw.title = "When the dials act: early 50% keeps the pace a dial buys while the plain prompt finishes detail, particles and sound.";
    const stepsSel = el("select", selectClass);
    stepsSel.style.fontSize = "var(--htc-fs-xs, 10.5px)";
    stepsSel.style.padding = "1px 4px";
    for (const [v, l] of STEP_OPTIONS) {
        const o = document.createElement("option");
        o.value = v; o.textContent = l;
        stepsSel.appendChild(o);
    }
    stepsSel.value = getSteps() || "all";
    stepsSel.addEventListener("change", () => setSteps(stepsSel.value));
    sw.append(el("span", null, "Steps:"), stepsSel);
    box.appendChild(sw);
    return box;
}
