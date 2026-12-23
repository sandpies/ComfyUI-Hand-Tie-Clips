/**
 * "Fix a part" (Timeline tab): redraw one stretch of a rendered hop from a line of text.
 *
 * Fix it queues HTCHopFix on the chain node's own wires; the result is kept beside the cached
 * hop (hop_fix.py) and joins the film on Keep. The hop itself is never changed.
 */
import { app } from "../../../scripts/app.js";
import { api } from "../../../scripts/api.js";
import { el, widgetByName } from "../editor/widget_utils.js";
import { hopKey, hopSpan, timelineRec, clipURL, spriteURL, readPlan, snapshotNow } from "./r2_store.js";

const FPS = 24;
const ROUTE = "/h3_ref_chain/hop_fix";
/* whole 4-frame tokens + the blend outside them (hop_fix_node.REACH) */
const REACH = 8;
const MIN_S = 0.3;
const MAX_S = 12;
const TAKE_EDGE = 2;
const WIRES = ["model", "clip", "vae", "audio_vae"];

/** The part of hop `i` a fix may cover: not the opening the film drops, not the ending the
 *  next hop was drawn from. */
export function fixRange(frames, overlap, trimsHead, nextContinues) {
    const from = trimsHead ? overlap / FPS : 0;
    const to = nextContinues ? Math.max(from, (frames - overlap - REACH) / FPS) : frames / FPS;
    return { from, to, tail: nextContinues ? overlap : 0 };
}

/** A sand_tie film is one finished clip: any part can be redrawn, joins included. The bar shows
 *  the open hop with a little of its neighbours. -> { from, to } in seconds of the clip */
export function takeView(span, end) {
    return { from: Math.max(0, span.from - TAKE_EDGE), to: Math.min(end, span.to + TAKE_EDGE) };
}

/** Does somebody speak between a and b? `talk` = [[from, to]] */
export function speaksIn(talk, a, b) {
    return (talk || []).some(([x, y]) => x < b - 0.05 && a + 0.05 < y);
}

/** Words in quotes are words to be spoken. */
export function speaksWords(line) {
    return /\x22[^\x22]+\x22|\u201c[^\u201d]+\u201d|<d>|(?:^|[\s,:])\x27[^\x27]{2,}[.!?,]?\x27(?:\s|$|[.,])/.test(String(line || ""));
}

/** What the panel says about the voice of a finished attempt; "" = nothing to say. */
export function voiceNote(t) {
    if (!t || t.mode === "picture" || t.said === undefined) return "";
    if (t.right) return t.want ? `It now says "${t.said}". ` : "Nobody speaks there now. ";
    return t.said ? `I hear "${t.said}". ` : "I hear no words there. ";
}

/** The queued graph: the fix node on the chain node's wires and only what feeds them. */
export function fixPrompt(output, nodeId, inputs) {
    const id = Object.keys(output).find((k) => output[k]?.class_type === "HandTieClips"
        && (k === String(nodeId) || k.endsWith(`:${nodeId}`)));
    if (!id) throw new Error("The chain node is muted or bypassed: enable it first.");
    const fix = { class_type: "HTCHopFix", inputs: { ...inputs } };
    for (const w of WIRES) {
        const link = output[id].inputs?.[w];
        if (!Array.isArray(link)) throw new Error(`Wire ${w} on the chain node first.`);
        fix.inputs[w] = link;
    }
    const out = {};
    const todo = WIRES.map((w) => String(fix.inputs[w][0]));
    while (todo.length) {
        const k = todo.pop();
        if (out[k] || !output[k]) continue;
        out[k] = output[k];
        for (const v of Object.values(output[k].inputs || {})) {
            if (Array.isArray(v) && v.length === 2 && output[String(v[0])]) todo.push(String(v[0]));
        }
    }
    out.htc_hop_fix = fix;
    return out;
}

/** Put back and hold the seed the hop was made with: a seed that moved on after the run would
 *  render another clip instead of writing the kept fix into this one. -> did it change anything */
export function holdSeed(widgetOf, seed) {
    const n = Number(seed);
    if (seed === "" || seed == null || !Number.isSafeInteger(n)) return false;
    let moved = false;
    for (const [name, value] of [["seed", n], ["control_after_generate", "fixed"]]) {
        const w = widgetOf(name);
        if (!w || w.value === value) continue;
        w.value = value;
        w.callback?.(value);
        moved = true;
    }
    return moved;
}

/** Did anything on the node change since the run? Then queuing would render, not just save. */
export function sameSettings(then, now) {
    if (!then) return true;
    const flat = (s) => JSON.stringify([s.shots || {}, s.refs || {}, s.subjects || "",
        Object.entries(s.widgets || {}).sort(([a], [b]) => (a < b ? -1 : 1))]);
    // runs recorded before `simple` existed cannot be compared on it
    const typed = then.simple === undefined || JSON.stringify(then.simple) === JSON.stringify(now.simple ?? null);
    return typed && flat(then) === flat(now);
}

/** The video files a finished run wrote, from its history entry. */
export function savedFiles(entry) {
    return Object.values(entry?.outputs || {}).flatMap((o) => Object.values(o || {}))
        .filter(Array.isArray).flat()
        .filter((f) => f?.type === "output" && /\.(mp4|webm|mov|mkv)$/i.test(f.filename || ""))
        .map((f) => f.filename);
}

function waitFor(promptId, onProgress) {
    return new Promise((resolve, reject) => {
        const mine = (e) => !e?.detail?.prompt_id || e.detail.prompt_id === promptId;
        const subs = {
            progress: (e) => { if (mine(e)) onProgress(e.detail?.value || 0, e.detail?.max || 1); },
            execution_error: (e) => { if (mine(e)) done(new Error(e.detail?.exception_message || "The fix failed.")); },
            execution_interrupted: (e) => { if (mine(e)) done(new Error("Stopped.")); },
        };
        // the history is the record; events can be missed while the tab sleeps
        const timer = setInterval(async () => {
            try {
                const r = await api.fetchApi(`/history/${encodeURIComponent(promptId)}`);
                const entry = (await r.json())?.[promptId];
                if (!entry) return;
                if (entry.status?.status_str === "error") done(new Error("The fix failed; see the ComfyUI console."));
                else if (entry.status?.completed) done(null, entry);
            } catch (_) { /* server busy: ask again */ }
        }, 1500);
        function done(err, entry) {
            clearInterval(timer);
            for (const [k, f] of Object.entries(subs)) api.removeEventListener(k, f);
            if (err) reject(err); else resolve(entry);
        }
        for (const [k, f] of Object.entries(subs)) api.addEventListener(k, f);
    });
}

/**
 * `stage`: { node, video, shots(), active(), reload() } from r2_stage.
 * Returns { root, clip(key), refresh(), toggle(), open({ a, b, text }) }.
 */
export function buildFixPanel(stage) {
    const { node, video } = stage;
    const root = el("div", "r2-fix");
    root.hidden = true;
    const metaRow = el("div", "r2-fixmeta");
    const talkBadge = el("span", "r2-fixbadge talk", "Someone speaks");
    const songBadge = el("span", "r2-fixbadge", "Your song stays as it is");
    const joinBadge = el("span", "r2-fixbadge", "The joins can be fixed too");
    metaRow.append(talkBadge, songBadge, joinBadge);
    const bar = el("div", "r2-fixbar");
    const headOff = el("div", "r2-fixoff");
    const tailOff = el("div", "r2-fixoff");
    tailOff.title = "The next hop was drawn from these frames, so they stay as they are.";
    headOff.title = "The film uses the previous hop's frames here.";
    const kept = el("div", "r2-fixkept");
    const range = el("div", "r2-fixrange");
    const hA = el("div", "r2-fixh a");
    const hB = el("div", "r2-fixh b");
    const needle = el("div", "r2-fixneedle");
    range.append(hA, hB);
    bar.append(headOff, tailOff, kept, range, needle);

    const text = el("textarea", "r2-fixtext");
    text.rows = 2;
    text.placeholder = "What should happen there? e.g. she winks her right eye";
    const btn = (label, cls, title, fn) => {
        const b = el("button", `r2-mini${cls ? ` ${cls}` : ""}`, label);
        b.type = "button";
        b.title = title;
        b.addEventListener("click", (e) => { e.stopPropagation(); fn(); });
        return b;
    };
    const times = el("span", "r2-timecode");
    const status = el("div", "r2-fixstatus r2-muted");
    const voice = el("label", "r2-muted");
    const voiceC = el("input");
    voiceC.type = "checkbox";
    voice.append(voiceC, document.createTextNode(" voice too"));
    voice.title = "Redraw the voice between the marks as well. Words in quotes are spoken; without quotes, nobody speaks there.";
    voiceC.addEventListener("change", () => { st.voice = voiceC.checked; st.said = ""; paint(); });
    const wordsB = btn("Change the words", "", "Listens to the marked part and puts its words in the box. "
        + "Correct them, then Fix it: voice and lips are redrawn together.", () => words());
    const spellB = btn("Spell it out", "", "For a bigger move: your writer LLM splits the line into "
        + "begin / hold / return. You can edit the three lines.", () => spell());
    const goB = btn("Fix it", "r2-primary", "Redraw the marked part. The rest of the clip is held.", () => run());
    const keepB = btn("Keep & save", "r2-primary", "Put this version in the film and save the full video.", () => keep());
    const undoB = btn("Undo", "", "Throw this version away. The original was never changed.", () => post("drop"));
    const abB = btn("show original", "", "Compare with the original.", () => {
        st.original = !st.original;
        paint();
        stage.reload();
    });
    const row = el("div", "r2-transport");
    row.append(times, el("span", "spacer"), voice, abB, wordsB, spellB, goB, keepB, undoB);
    const list = el("div", "r2-fixlist");
    root.append(metaRow, bar, text, row, list, status);
    const talkEls = [];

    const st = { key: null, info: null, a: 1, b: 2.5, busy: false, original: false, said: "", lines: new Map(), view: null, voice: false };

    /** The film's sound is the user's own file: it is never redrawn. */
    const song = () => Boolean(st.info?.song || String(widgetByName(node, "master_audio_file")?.value || "").trim());
    const voiced = () => !song() && (st.voice || speaksWords(text.value));

    /** What the bar shows, in seconds of the clip. */
    const view = () => st.view || { from: 0, to: (st.info?.frames || 1) / FPS };
    const lim = () => {
        if (st.view) return { ...st.view, tail: 0 };
        const i = stage.active();
        const shots = stage.shots();
        const rec = timelineRec(node)?.hops?.[i] || {};
        const next = shots[i + 1];
        return fixRange(st.info?.frames || 1, Number(rec.overlap) || 22,
            i > 0 && shots[i]?.anchor !== "restart", Boolean(next) && next.anchor !== "restart");
    };
    const say = (msg, bad) => {
        st.said = msg || "";
        status.classList.toggle("r2-warn", Boolean(bad));
        status.textContent = st.said || hint();
    };
    function hint() {
        if (!st.key) return "Render this hop first.";
        if (!st.info) return "";
        if (!st.info.ready) {
            return "This hop cannot be fixed yet. Queue the film once more: finished hops are read from the "
                + "cache, not rendered again.";
        }
        const t = st.info.try;
        if (t) {
            const gone = (st.info.kept || []).filter((k) => (k.a < t.b && t.a < k.b) || (k.s < t.e && t.s < k.e));
            const said = voiceNote(t);
            return said + (gone.length
                ? `This is the new version. It touches your kept fix at ${gone.map((k) => (k.a / FPS).toFixed(1)).join(", ")} s: keeping it replaces that one.`
                : "This is a draft. Keep & save writes the full video; or try again, or undo.");
        }
        if (voiced()) {
            return speaksWords(text.value)
                ? "Voice and lips are redrawn. What is said between the marks becomes the words in quotes."
                : "Voice and lips are redrawn. Nobody will speak between the marks.";
        }
        if (speaksIn(st.info.talk, st.a, st.b)) {
            return "Somebody may be speaking here. Only the picture is redrawn and the voice stays, so check the lips.";
        }
        return "Small changes work from one line. Big moves are hit and miss: use Spell it out, and Try again.";
    }

    function clamp() {
        const L = lim();
        const room = L.to - L.from;
        const len = Math.max(Math.min(MIN_S, room), Math.min(st.b - st.a, MAX_S, room));
        st.a = Math.max(L.from, Math.min(st.a, L.to - len));
        st.b = st.a + len;
    }

    function paintBadges() {
        talkBadge.hidden = !(st.info?.talk || []).length;
        songBadge.hidden = !song();
        joinBadge.hidden = !st.view || stage.shots().length < 2;
        metaRow.hidden = talkBadge.hidden && songBadge.hidden && joinBadge.hidden;
    }

    function paint() {
        const V = view();
        const dur = V.to - V.from;
        const at = (s) => Math.max(0, Math.min(100, ((s - V.from) / dur) * 100));
        const pct = (s) => `${at(s)}%`;
        const wide = (a, b) => `${at(b) - at(a)}%`;
        const L = lim();
        const usable = Boolean(st.info?.ready) && L.to - L.from >= MIN_S;
        range.hidden = !usable;
        headOff.style.left = "0";
        headOff.style.width = pct(L.from);
        tailOff.style.left = pct(L.to);
        tailOff.style.width = wide(L.to, V.to);
        range.style.left = pct(st.a);
        range.style.width = wide(st.a, st.b);
        needle.style.left = pct(video.currentTime || 0);
        times.textContent = usable ? `${st.a.toFixed(1)} \u2013 ${st.b.toFixed(1)} s` : "";
        for (const tm of talkEls) tm.remove();
        talkEls.length = 0;
        for (const pair of (st.info?.talk || [])) {
            const tf = Number(pair?.[0]);
            const tt = Number(pair?.[1]);
            if (!Number.isFinite(tf) || !Number.isFinite(tt) || tt <= tf) continue;
            const ca = Math.max(V.from, tf);
            const cb = Math.min(V.to, tt);
            if (cb <= ca) continue;
            const tm = el("div", "r2-fixtalk");
            tm.style.left = pct(ca);
            tm.style.width = wide(ca, cb);
            bar.insertBefore(tm, kept);
            talkEls.push(tm);
        }
        paintBadges();
        kept.replaceChildren(...(st.info?.kept || []).map((k) => {
            const m = el("div", "r2-fixmark");
            m.style.left = pct(k.a / FPS);
            m.style.width = wide(k.a / FPS, k.b / FPS);
            return m;
        }));
        list.replaceChildren(...(st.info?.kept || []).map((k) => {
            const c = el("span", "r2-fixchip", `\u2713 ${(k.a / FPS).toFixed(1)} s  ${String(k.change || "").split("\n")[0].slice(0, 46)}`);
            c.title = k.change || "";
            c.append(btn("\u2715", "", "Take this fix out of the film.", () => post("drop", k.name)));
            return c;
        }));
        const hasTry = Boolean(st.info?.try);
        const typed = Boolean(text.value.trim());
        goB.textContent = hasTry ? "Try again" : "Fix it";
        goB.classList.toggle("r2-primary", !hasTry);
        goB.disabled = st.busy || !usable || !typed;
        spellB.disabled = st.busy || !usable || !typed || voiced();
        voice.hidden = wordsB.hidden = song();
        wordsB.disabled = st.busy || !usable;
        voiceC.checked = voiced();
        voiceC.disabled = st.busy || speaksWords(text.value);
        text.disabled = st.busy;
        keepB.hidden = undoB.hidden = !hasTry;
        keepB.disabled = undoB.disabled = st.busy;
        abB.hidden = !hasTry && !(st.info?.kept || []).length;
        abB.textContent = st.original ? "show fixed" : "show original";
        if (!st.said) say("");
    }

    /** The clip the monitor should play for this hop. */
    function clip(key) {
        const url = clipURL(key);
        if (key !== st.key || !st.info || st.original) return url;
        const stamp = (h) => Math.round(Number(h.written || 0) * 1000) % 1e12;
        const all = [...(st.info.kept || []), ...(st.info.try ? [st.info.try] : [])];
        if (!all.length) return url;
        const v = `${all.length}${all.reduce((s, h) => (s + stamp(h)) % 1e12, 0)}`;
        return `${url}&fix=${st.info.try ? "try" : "kept"}&v=${v}`;
    }

    async function refresh() {
        const hop = stage.active();
        const key = hopKey(node, hop);
        const span = hopSpan(node, hop);
        const seen = st.view && `${st.view.from}`;
        st.view = key && span ? takeView(span, span.end) : null;
        if (key !== st.key) {
            if (st.key) st.lines.set(st.key, { text: text.value, a: st.a, b: st.b, voice: st.voice });
            const back = st.lines.get(key);
            text.value = back?.text || "";
            st.a = back?.a ?? 1;
            st.b = back?.b ?? 2.5;
            st.voice = Boolean(back?.voice);
            Object.assign(st, { key, info: null, original: false, said: "" });
            if (!st.view) bar.style.backgroundImage = key ? `url("${spriteURL(key, 12)}")` : "none";
        }
        if (st.view && (seen !== `${st.view.from}` || !bar.style.backgroundImage.includes(key))) {
            bar.style.backgroundImage = `url("${spriteURL(key, 12, st.view)}")`;
            // another hop of the same clip was opened: the marks follow it
            if (!st.busy && (st.b <= st.view.from || st.a >= st.view.to || !text.value.trim())) {
                st.a = span.from + Math.min(1, (span.to - span.from) / 4);
                st.b = st.a + 1.5;
            }
        }
        if (!key) { say(""); paint(); return; }
        try {
            const r = await api.fetchApi(`${ROUTE}?key=${encodeURIComponent(key)}`);
            const d = await r.json();
            if (key !== st.key) return;
            st.info = d.ok ? d : null;
            if (!d.ok) {
                say(d.missing ? "This clip is no longer stored (ComfyUI restarted, or the cache was emptied). "
                    + "Press Run once to bring it back." : d.error, true);
            }
        } catch (e) {
            say(String(e.message || e), true);
        }
        clamp();
        paint();
        if (st.info?.try || st.info?.kept?.length) stage.reload();
    }

    async function send(body) {
        const r = await api.fetchApi(ROUTE, {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
        });
        const d = await r.json();
        if (!d.ok) throw new Error(d.error || "It did not work.");
        return d;
    }

    async function guarded(fn) {
        if (st.busy) return;
        st.busy = true;
        paint();
        try { await fn(); } catch (e) { say(String(e.message || e), true); }
        st.busy = false;
        paint();
    }

    const post = (action, name) => guarded(async () => {
        const key = st.key;
        const d = await send({ action, key, name });
        if (key !== st.key) return;
        Object.assign(st.info, { try: d.try, kept: d.kept });
        st.original = false;
        say(name ? "Taken out. The video you already saved still has it; the next one will not." : "");
        stage.reload();
    });

    const keep = () => guarded(async () => {
        const key = st.key;
        const d = await send({ action: "keep", key });
        if (key === st.key) {
            Object.assign(st.info, { try: d.try, kept: d.kept });
            st.original = false;
            stage.reload();
        }
        if (holdSeed((n) => widgetByName(node, n), st.info.seed)) node.graph?.setDirtyCanvas?.(true, true);
        if (!sameSettings(timelineRec(node)?.snapshot, snapshotNow(node, readPlan(node).shots))) {
            say("Kept, but not saved: you changed settings since this clip was made, so saving now would render "
                + "it again. Change them back, or press Run when you want the new render.", true);
            return;
        }
        say("Kept. Saving the full video\u2026");
        // the whole graph, exactly as Run sends it: the hops come from the cache
        const r = await api.queuePrompt(0, await app.graphToPrompt());
        if (!r?.prompt_id) throw new Error("Kept, but ComfyUI refused the save. Press Run to save the video.");
        const entry = await waitFor(r.prompt_id, () => {});
        const files = savedFiles(entry);
        say(files.length ? `Saved: ${files.join(", ")}` : "Kept, and the workflow ran, but it saved no video file.",
            !files.length);
    });

    const spell = () => guarded(async () => {
        const key = st.key;
        say("Asking the writer\u2026");
        const d = await send({ action: "spell", key, change: text.value, start_s: st.a, end_s: st.b });
        if (key !== st.key) return;
        text.value = d.change;
        text.rows = 5;
        say("Three steps: begin, hold, return. Change any line you like, then Fix it.");
    });

    const words = () => guarded(async () => {
        const key = st.key;
        say("Listening\u2026");
        const d = await send({ action: "words", key, start_s: st.a, end_s: st.b, tail: lim().tail });
        if (key !== st.key) return;
        text.value = d.change;
        st.a = d.start_s;
        st.b = d.end_s;
        clamp();
        say(`${d.heard ? `I hear "${d.heard}". ` : ""}Correct the words in the box, then Fix it.`);
    });

    const run = () => guarded(async () => {
        const key = st.key;
        const L = lim();
        say("Queueing\u2026");
        const graph = await app.graphToPrompt();
        const prompt = fixPrompt(graph.output, node.id, {
            key, start_s: st.a, end_s: st.b, change: text.value.trim(), tail: L.tail, mode: voiced() ? "picture + sound" : "picture",
            seed: Math.floor(Math.random() * 2 ** 48),
        });
        const r = await api.fetchApi("/prompt", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ prompt, client_id: api.clientId }),
        });
        const d = await r.json();
        if (!r.ok || !d.prompt_id) {
            const first = Object.values(d.node_errors || {})[0]?.errors?.[0];
            throw new Error(first?.details || first?.message || d.error?.message || "ComfyUI refused the graph.");
        }
        say("Waiting for its turn\u2026");
        await waitFor(d.prompt_id, (v, m) => { if (key === st.key) say(`Drawing\u2026 step ${v} of ${m}`); });
        if (key !== st.key) return;
        st.original = false;
        st.said = "";
        await refresh();
        video.currentTime = Math.max(0, st.a - 0.7);
    });

    function drag(handle, move) {
        handle.addEventListener("pointerdown", (e) => {
            if (st.busy || !st.info) return;
            e.preventDefault();
            e.stopPropagation();
            handle.setPointerCapture?.(e.pointerId);
            const box = bar.getBoundingClientRect();
            const from = { x: e.clientX, a: st.a, b: st.b };
            const on = (ev) => {
                ev.stopPropagation();
                const d = ((ev.clientX - from.x) / Math.max(1, box.width)) * (view().to - view().from);
                const at = move(from, d, lim());
                video.pause?.();
                try { video.currentTime = at; } catch (_) { /* not loaded yet */ }
                paint();
            };
            const off = () => {
                handle.removeEventListener("pointermove", on);
                handle.removeEventListener("pointerup", off);
                handle.removeEventListener("pointercancel", off);
            };
            handle.addEventListener("pointermove", on);
            handle.addEventListener("pointerup", off);
            handle.addEventListener("pointercancel", off);
        });
    }
    drag(hA, (f, d, L) => {
        st.a = Math.max(L.from, f.b - MAX_S, Math.min(f.a + d, f.b - MIN_S));
        return st.a;
    });
    drag(hB, (f, d, L) => {
        st.b = Math.min(L.to, f.a + MAX_S, Math.max(f.b + d, f.a + MIN_S));
        return st.b;
    });
    drag(range, (f, d, L) => {
        const len = f.b - f.a;
        st.a = Math.max(L.from, Math.min(f.a + d, L.to - len));
        st.b = st.a + len;
        return st.a;
    });
    bar.addEventListener("click", (e) => {
        if (range.contains(e.target) || !st.info) return;
        const box = bar.getBoundingClientRect();
        const V = view();
        video.currentTime = V.from + ((e.clientX - box.left) / Math.max(1, box.width)) * (V.to - V.from);
    });
    video.addEventListener("timeupdate", () => { if (!root.hidden) paint(); });
    text.addEventListener("input", () => { st.said = ""; paint(); });
    text.addEventListener("keydown", (e) => e.stopPropagation());

    /** Open the panel on a stretch, filled in and not started. `a` and `b` are seconds from the start
     *  of the open hop. -> "" or why it cannot. */
    async function open({ a, b, text: line } = {}) {
        root.hidden = false;
        if (st.busy) return "A fix is being made right now. Wait until it is done.";
        await refresh();
        if (!st.info?.ready) return st.said || hint();
        const zero = st.view ? hopSpan(node, stage.active()).from : 0;
        const from = Number(a) + zero;
        const to = Number.isFinite(Number(b)) && b != null ? Number(b) + zero : from + 1.5;
        if (a != null && Number.isFinite(from)) {
            const L = lim();
            if (to <= from) return "The end of the part must come after its start.";
            if (to <= L.from || from >= L.to) {
                return `That part cannot be changed here. This hop can be fixed from ${(L.from - zero).toFixed(1)} `
                    + `to ${(L.to - zero).toFixed(1)} s.`;
            }
            st.a = from;
            st.b = to;
        }
        if (line != null) text.value = String(line);
        st.said = "";
        clamp();
        paint();
        try { video.currentTime = st.a; } catch (_) { /* not loaded yet */ }
        return "";
    }

    return {
        root, clip, refresh, open,
        toggle() {
            root.hidden = !root.hidden;
            if (!root.hidden) refresh();
            return !root.hidden;
        },
    };
}
