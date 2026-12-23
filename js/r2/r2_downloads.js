/*
 * R2 Downloads tab + the just-in-time drawer.
 *
 * One manifest (downloads_manifest.json, served by GET /htc/downloads with each file's on-disk
 * state) drives both. The tab lists every feature's files; the drawer opens on its own only when a
 * setting on this node (or the open tab) needs a file that is missing, e.g. upsample_redraw =
 * regen2k without the LoRA. Nothing downloads without a click.
 */
import { api } from "../../../scripts/api.js";
import { app } from "../../../scripts/app.js";
import { el, button } from "../editor/widget_utils.js";
import { neededNow, watchedWidgets, fmtSize, bulkIds } from "./r2_dl_rules.js";

const STYLE_ID = "h3dl-style";
const DRAWER_TABS = new Set(["run", "swap"]);   // never interrupts writing tabs
const CSS = `
.h3dl{display:flex;gap:0;height:100%;min-height:0;font-size:13px;color:var(--htc-text)}
.h3dl-side{width:240px;flex-shrink:0;border-right:1px solid var(--htc-border-soft);padding:14px 12px;display:flex;flex-direction:column;gap:4px;overflow:auto}
.h3dl-side h4{margin:0 0 6px;font-size:11px;color:var(--htc-muted);letter-spacing:.06em}
.h3dl-g{display:flex;align-items:center;gap:8px;min-height:40px;padding:6px 10px;border-radius:8px;border:1px solid transparent;background:transparent;color:inherit;text-align:left;cursor:pointer;font:inherit}
.h3e-root .h3dl-g{justify-content:flex-start;white-space:normal;padding:6px 10px;background:transparent;border-color:transparent}
.h3e-root .h3dl-g.on{background:var(--htc-accent-soft);border-color:var(--htc-accent)}
.h3dl-dot{width:9px;height:9px;border-radius:50%;flex-shrink:0}
.h3dl-g .n{flex:1}.h3dl-g .c{font:11px monospace;color:var(--htc-muted)}
.h3dl-main{flex:1;min-width:0;padding:16px 20px;display:flex;flex-direction:column;gap:12px;overflow:auto}
.h3dl-head{display:flex;gap:14px;align-items:flex-start}
.h3dl-head h3{margin:0;font-size:18px}.h3dl-head p{margin:4px 0 0;color:var(--htc-muted);line-height:1.45}
.h3dl-btn{min-height:36px;padding:0 14px;border-radius:7px;border:1px solid var(--htc-border);background:var(--htc-panel);color:var(--htc-text);cursor:pointer;font:inherit;white-space:nowrap}
.h3dl-btn.pri{background:var(--htc-accent);border-color:var(--htc-accent);color:var(--htc-on-accent);font-weight:600}
.h3dl-btn:disabled{opacity:.45;cursor:default}
.h3dl-tbl{border:1px solid var(--htc-border-soft);border-radius:9px;overflow:hidden}
.h3dl-row{display:grid;grid-template-columns:minmax(0,1fr) 150px 80px 230px;gap:10px;align-items:center;padding:10px 12px;border-top:1px solid var(--htc-border-soft)}
.h3dl-row.hd{border-top:none;background:var(--htc-panel);font-size:11px;color:var(--htc-muted);letter-spacing:.05em;font-weight:600}
.h3dl-f{font:12px monospace;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.h3dl-sub{font-size:12px;color:var(--htc-muted);margin-top:2px}
.h3dl-mono{font:12px monospace;color:var(--htc-muted)}
.h3dl-acts{display:flex;gap:6px;justify-content:flex-end;flex-wrap:wrap}
.h3dl-ok{color:var(--htc-ok);font-weight:600}.h3dl-miss{color:var(--htc-warn);font-weight:600}.h3dl-err{color:var(--htc-err)}
.h3dl-bar{height:6px;border-radius:3px;background:var(--htc-border-soft);overflow:hidden;margin-top:6px}.h3dl-bar>i{display:block;height:100%;background:var(--htc-accent)}
.h3dl-tag{font-size:11px;padding:2px 8px;border-radius:999px;background:var(--htc-elevated);color:var(--htc-muted);margin-left:6px}
.h3dl-links a{color:var(--htc-info)}
.h3dl-key{display:flex;gap:8px;align-items:center;flex-wrap:wrap;padding:10px 12px;border:1px solid var(--htc-border-soft);border-radius:9px;background:var(--htc-panel)}
.h3dl-key input{flex:1;min-width:220px;min-height:34px;padding:0 10px;border-radius:7px;border:1px solid var(--htc-border);background:var(--htc-sunken);color:var(--htc-text);font:12px monospace}
.h3dl-foot{font-size:12px;color:var(--htc-muted);margin-top:auto}
.h3dl-drawer{position:absolute;left:12px;right:12px;bottom:12px;z-index:30;background:var(--htc-panel);border:1px solid var(--htc-border);border-radius:12px;padding:14px 16px;box-shadow:0 -10px 34px rgba(0,0,0,.45);display:flex;flex-direction:column;gap:10px;max-width:760px;margin:0 auto}
.h3dl-drawer[hidden]{display:none}
.h3dl-drawer .t{display:flex;gap:10px;align-items:flex-start}.h3dl-drawer .t b{font-size:15px}
.h3dl-drawer .t p{margin:3px 0 0;color:var(--htc-muted);font-size:12.5px}
.h3dl-drawer .x{margin-left:auto}
`;

function ensureStyle() {
    if (document.getElementById(STYLE_ID)) return;
    const s = document.createElement("style");
    s.id = STYLE_ID;
    s.textContent = CSS;
    document.head.appendChild(s);
}

async function getStatus() {
    const r = await api.fetchApi("/htc/downloads");
    const j = await r.json();
    if (!r.ok || j.error) throw new Error(j.error || r.statusText);
    return j;
}

async function postCivitaiKey(key) {
    const r = await api.fetchApi("/htc/downloads/civitai_key", { method: "POST", body: JSON.stringify({ key }) });
    const j = await r.json();
    if (!r.ok || j.error) throw new Error(j.error || r.statusText);
    return j;
}

async function postFetch(ids) {
    const r = await api.fetchApi("/htc/downloads/fetch", { method: "POST", body: JSON.stringify({ ids }) });
    return r.json();
}

function copy(text) {
    navigator.clipboard?.writeText(text).catch(() => {});
}

function hfUrl(e) {
    return `https://huggingface.co/${e.repo}/resolve/main/${e.path}`;
}

function widgetValues(node) {
    const out = {};
    for (const w of node.widgets || []) if (w?.name) out[w.name] = w.value;
    return out;
}

export function createDownloadsPane(node, { host } = {}) {
    ensureStyle();
    const root = el("div", "h3dl");
    const side = el("div", "h3dl-side");
    const main = el("div", "h3dl-main");
    root.append(side, main);

    const drawer = el("div", "h3dl-drawer");
    drawer.hidden = true;
    if (host) {
        if (getComputedStyle(host).position === "static") host.style.position = "relative";
        host.appendChild(drawer);
    }

    let data = null;
    let group = null;
    let err = null;
    let poll = null;
    let lastSig = "";
    let dismissedSig = "";
    let currentTab = null;

    function entriesOf(g) {
        return (data?.entries || []).filter((e) => e.groups.includes(g));
    }
    function anyBusy() {
        return (data?.entries || []).some((e) => e.job && ["queued", "downloading", "verifying"].includes(e.job.state));
    }

    async function reloadStatus() {
        try {
            data = await getStatus();
            err = null;
        } catch (e) {
            err = String(e.message || e);
        }
        if (!group && data) {
            const firstMissing = data.groups.find((g) => bulkIds(data.entries, g.id).length);
            group = (firstMissing || data.groups[0]).id;
        }
        draw();
        drawDrawer();
        if (anyBusy() && !poll) {
            poll = setInterval(async () => {
                await reloadStatus();
                if (!anyBusy()) {
                    clearInterval(poll);
                    poll = null;
                    app.refreshComboInNodes?.();
                }
            }, 1500);
        }
    }

    async function fetchIds(ids) {
        if (!ids.length) return;
        await postFetch(ids);
        await reloadStatus();
    }

    function stateCell(e) {
        const cell = el("div");
        const j = e.job;
        if (j && j.state === "error") {
            cell.append(el("div", "h3dl-err", "Failed"), el("div", "h3dl-sub", j.error || ""));
        } else if (j && j.state !== "error") {
            const tot = j.state === "verifying" ? e.size : (j.total || e.size);
            const pct = tot ? Math.min(100, (100 * (j.done || 0)) / tot) : 0;
            const label = j.state === "queued" ? "Queued" : j.state === "verifying" ? `Checking ${pct.toFixed(0)}%` : `${fmtSize(j.done || 0)} / ${fmtSize(tot)}`;
            const bar = el("div", "h3dl-bar");
            const fill = el("i");
            fill.style.width = pct + "%";
            bar.appendChild(fill);
            cell.append(el("div", "h3dl-mono", label), bar);
        } else if (e.state === "installed") {
            cell.append(el("span", "h3dl-ok", "✓ Installed"));
        } else if (e.state === "alt") {
            cell.append(el("span", "h3dl-ok", "✓ Covered"), el("div", "h3dl-sub", "by " + e.found));
        } else {
            cell.append(el("span", "h3dl-miss", e.optional ? "Not installed (optional)" : "Missing"));
        }
        return cell;
    }

    function actions(e) {
        const box = el("div", "h3dl-acts");
        const busy = e.job && e.job.state !== "error";
        if (e.state === "missing" && !busy) {
            box.append(button("Download", `${fmtSize(e.size)} into ${e.folder}`, () => fetchIds([e.id]), "h3dl-btn pri"));
        }
        if ((e.kind || "hf") === "hf") box.append(button("Copy link", hfUrl(e), () => copy(hfUrl(e)), "h3dl-btn"));
        if (e.kind === "civitai") box.append(button("Civitai \u2197", e.page, () => window.open(e.page, "_blank", "noopener"), "h3dl-btn"));
        box.append(button("CLI", `python htc_fetch.py --only ${e.id}`, () => copy(`python htc_fetch.py --only ${e.id}`), "h3dl-btn"));
        return box;
    }

    function draw() {
        side.replaceChildren(el("h4", null, "FEATURES"));
        main.replaceChildren();
        if (err) {
            main.append(el("div", "h3dl-err", "Could not read the file list: " + err));
            return;
        }
        if (!data) {
            main.append(el("div", "h3dl-sub", "Reading what is on disk…"));
            return;
        }
        for (const g of data.groups) {
            const es = entriesOf(g.id);
            const missReq = es.filter((e) => e.state === "missing" && !e.optional).length;
            const have = es.filter((e) => e.state !== "missing").length;
            const b = el("button", "h3dl-g" + (g.id === group ? " on" : ""));
            b.type = "button";
            const dot = el("span", "h3dl-dot");
            dot.style.background = missReq ? "var(--htc-warn)" : "var(--htc-ok)";
            b.append(dot, el("span", "n", g.title), el("span", "c", `${have}/${es.length}`));
            b.addEventListener("click", () => { group = g.id; draw(); });
            side.appendChild(b);
        }
        const g = data.groups.find((x) => x.id === group) || data.groups[0];
        const es = entriesOf(g.id);
        const bulk = bulkIds(data.entries, g.id);
        const bulkGb = es.filter((e) => bulk.includes(e.id)).reduce((a, e) => a + (e.size || 0), 0);

        const head = el("div", "h3dl-head");
        const txt = el("div");
        txt.style.flex = "1";
        txt.append(el("h3", null, g.title), el("p", null, g.blurb || ""));
        head.appendChild(txt);
        const bb = button(bulk.length ? `Download missing (${fmtSize(bulkGb)})` : "Nothing required is missing",
            "Required files of this feature only; optional ones have their own button", () => fetchIds(bulk), "h3dl-btn pri");
        bb.disabled = !bulk.length;
        head.appendChild(bb);
        main.appendChild(head);

        if (g.links?.length) {
            const l = el("div", "h3dl-links h3dl-sub");
            for (const k of g.links) {
                const a = el("a", null, k.label + " ↗");
                a.href = k.url;
                a.target = "_blank";
                a.rel = "noopener";
                l.appendChild(a);
            }
            main.appendChild(l);
        }

        if (es.some((e) => e.kind === "civitai")) main.appendChild(civitaiKeyBox());

        const tbl = el("div", "h3dl-tbl");
        const hd = el("div", "h3dl-row hd");
        hd.append(el("span", null, "FILE"), el("span", null, "FOLDER"), el("span", null, "SIZE"), el("span", null, "STATUS"));
        tbl.appendChild(hd);
        for (const e of es) {
            const row = el("div", "h3dl-row");
            const f = el("div");
            const name = el("div", "h3dl-f", e.file);
            name.title = e.file;
            const t = el("div", "h3dl-sub", e.title + (e.note ? " · " + e.note : ""));
            if (e.recommended) t.appendChild(el("span", "h3dl-tag", "recommended"));
            const repo = el("div", "h3dl-sub", e.repo);
            f.append(name, t, repo);
            const folder = data.folders[e.folder]?.path || e.folder;
            const fcell = el("div", "h3dl-mono", e.folder);
            fcell.title = folder;
            const st = el("div");
            st.append(stateCell(e), actions(e));
            row.append(f, fcell, el("div", "h3dl-mono", fmtSize(e.size)), st);
            tbl.appendChild(row);
        }
        main.appendChild(tbl);

        const free = Object.values(data.folders).find((x) => x.free != null);
        main.appendChild(el("div", "h3dl-foot",
            (free ? `${fmtSize(free.free)} free on the models drive · ` : "") +
            "Downloads carry on after a restart, and every file is checked before it is used."));
    }

    function civitaiKeyBox() {
        const box = el("div", "h3dl-key");
        if (data.civitai_key) {
            box.append(el("span", "h3dl-ok", "\u2713 Civitai key saved"),
                button("Remove", "Forget the saved key", async () => { await postCivitaiKey(""); reloadStatus(); }, "h3dl-btn"));
            return box;
        }
        const inp = el("input");
        inp.type = "password";
        inp.placeholder = "Civitai API key (civitai.com/user/account \u2192 API Keys)";
        inp.autocomplete = "off";
        const msg = el("span", "h3dl-sub");
        box.append(el("span", null, "Files hosted on Civitai need your free API key:"), inp,
            button("Save", "Stored in your ComfyUI user folder, never in a workflow", async () => {
                try { await postCivitaiKey(inp.value); reloadStatus(); } catch (x) { msg.textContent = String(x.message || x); }
            }, "h3dl-btn"), msg);
        return box;
    }

    /* -- drawer ------------------------------------------------------------- */
    function drawDrawer() {
        if (!data || !host) return;
        if (!DRAWER_TABS.has(currentTab)) { drawer.hidden = true; return; }
        const need = neededNow(data.entries, widgetValues(node), currentTab);
        const busy = data.entries.filter((e) => e.job && e.job.state !== "error" && need.some((n) => n.id === e.id));
        const sig = need.map((e) => e.id).join(",");
        if (!need.length || sig === dismissedSig) {
            drawer.hidden = !busy.length;
            if (!busy.length) return;
        }
        drawer.hidden = false;
        drawer.replaceChildren();
        const t = el("div", "t");
        const tx = el("div");
        const gb = need.reduce((a, e) => a + (e.size || 0), 0);
        tx.append(el("b", null, `This setting needs ${need.length} file${need.length === 1 ? "" : "s"} (${fmtSize(gb)})`),
            el("p", null, "Opened because of a setting on this node. Nothing downloads until you click."));
        t.appendChild(tx);
        const x = button("×", "Hide until the needed files change", () => { dismissedSig = sig; drawer.hidden = true; }, "h3dl-btn x");
        x.setAttribute("aria-label", "Close");
        t.appendChild(x);
        drawer.appendChild(t);
        for (const e of need) {
            const r = el("div", "h3dl-row");
            r.style.gridTemplateColumns = "minmax(0,1fr) 80px 230px";
            const f = el("div");
            f.append(el("div", "h3dl-f", e.file), el("div", "h3dl-sub", `${e.title} → ${e.folder}`));
            const st = el("div");
            st.append(stateCell(e), actions(e));
            r.append(f, el("div", "h3dl-mono", fmtSize(e.size)), st);
            drawer.appendChild(r);
        }
        if (need.length > 1) {
            drawer.appendChild(button("Download all", "", () => fetchIds(need.map((e) => e.id)), "h3dl-btn pri"));
        }
    }

    /** Called by R2 on tab change and on a slow timer: cheap unless a watched widget changed. */
    async function check(tab) {
        currentTab = tab ?? currentTab;
        if (!data) {
            if (!err) await reloadStatus();   // one failed read is shown, not retried every tick
            return;
        }
        const vals = widgetValues(node);
        const sig = currentTab + "|" + watchedWidgets(data.entries).map((w) => w + "=" + vals[w]).join("|");
        if (sig !== lastSig) {
            lastSig = sig;
            await reloadStatus();
        }
    }

    return {
        root,
        render: reloadStatus,
        check,
        destroy() {
            if (poll) clearInterval(poll);
            drawer.remove();
        },
    };
}
