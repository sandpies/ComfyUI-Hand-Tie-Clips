/* WRITE -- have a local chat model draft both JSON boxes.
 *
 * Optional in the strongest sense: with no server configured this section is a
 * one-line hint pointing at the manual recipe in `prompt_pack/README.md`, and
 * nothing it does can affect a render. A successful draft is held here until
 * Accept, which writes into `shot_plan` and `ref_plan` exactly as a paste
 * would. Discard leaves the cards alone. A plan silently rewritten under you
 * is worse than no plan; the model is a drafting aid, not the store.
 * Queueing reads the widgets; the model is never in the execution path.
 *
 * The status line is the point of the design, not decoration. The server-side
 * loop generates, validates with the node's own checkers, and feeds any error
 * back for another attempt -- and a repair that happens silently is
 * indistinguishable from a model that got it right first time. Showing
 * "attempt 2/3 -- fixing: shot 1: unknown reference '@kitchen'" is what makes
 * the feature legible rather than magic, and it is also the thing that teaches
 * the format to someone reading it.
 */
import { api } from "../../../scripts/api.js";
import { app } from "../../../scripts/app.js";
import { el, button, widgetByName } from "./widget_utils.js";
import { parseRefPlan, refmodVoice } from "./ref_rail.js";
import { labelFor } from "./run_panel.js";
const LLM_URL = "/h3_ref_chain/llm";
const LLM_SCAN_URL = "/h3_ref_chain/llm/scan";
const AGENT = "/h3_ref_chain/agent";
const MODE_KEY = "htc_apply_mode";      // per browser: "ask" (cards) or "auto" (apply, with Undo)

/* Which backends have a server program this pack starts, filled from the
 * server's own list on every load. Empty until the first response, which is why
 * the path fields start hidden: a field for a backend with no binary would be a
 * field that cannot do anything. */
let BACKEND_PROGRAMS = [];
const PLAN_URL = "/h3_ref_chain/plan";
const UNLOAD_URL = "/h3_ref_chain/llm/unload";

export function createWriterBar(node, {
    onWritten, hopCount, onChanged, openTab, openFix, openStandard, getContext,
} = {}) {
    const root = el("details", "h3e-section h3e-writer");
    const sum = el("summary", null);
    sum.appendChild(el("span", "h3e-title", "ASSISTANT"));
    const badge = el("span", "h3e-count", "");
    sum.appendChild(badge);
    root.appendChild(sum);

    const body = el("div", "h3e-writer-body");
    root.appendChild(body);

    const topRow = el("div", "h3e-writer-row h3e-cc-top");
    const connPill = el("span", "h3e-count h3e-cc-pill", "Writer: checking…");
    const undoBtn = button("Undo", "Take back the last change you applied from here.", () => undoLast());
    undoBtn.disabled = true;
    // Always in reach: this is what you press when a render just ran out of memory.
    const freeBtn = button("Free GPU", "Stops the writer and gives its memory back to the graphics card, "
        + "also in the middle of an answer. It wakes by itself when you need it.", () => freeVram());
    topRow.append(connPill, el("span", "h3e-spacer"), undoBtn, freeBtn);
    body.appendChild(topRow);

    /* -- the conversation (Phase B) ------------------------------------- */
    //
    // The WRITE tab is a CHAT THREAD, and the cards are its output. What you
    // type goes to the control centre (agent.py), which knows the node, its
    // settings and the film, and hands film writing to the planner. Propose,
    // Write beats, Write plan and Edit go straight to the planner, which sees
    // the thread, the accepted proposal and the plan every time.
    //
    // Nothing here writes the plan. Every turn produces a DRAFT CARD, and the
    // plan changes only when Accept is pressed on that card. A plan silently
    // rewritten under you is worse than no plan.
    const THREAD_PROP = "h3_writer_thread";
    const PROPOSAL_PROP = "h3_writer_proposal";
    // Bounded for the same reason as the server side: the thread rides the
    // saved workflow, so an unbounded one grows every file, and a long
    // conversation puts the brief so far back the model answers an old
    // question. The accepted proposal and the plan are resent every turn by
    // build_thread, so what this bounds is the wandering, not the state.
    const THREAD_MAX = 12;
    const THREAD_DROPPED_PROP = "h3_writer_dropped";

    const thread = el("div", "h3e-chat");
    const threadList = el("div", "h3e-chat-log");
    thread.appendChild(threadList);
    body.appendChild(thread);

    // The composer is a TEXTAREA, not an input. A single-line box cannot hold a
    // paragraph of brief, a piece of dialogue, or anything pasted -- and a
    // paste into a one-liner is either truncated or scrolls off with no way
    // to see what is there. Enter still sends, because that is what this box
    // has always done and changing it would be a surprise; Shift+Enter is the
    // newline, which is the convention every other chat box uses and the only
    // reason to make this a textarea at all.
    const chatRow = el("div", "h3e-writer-row h3e-writer-composer");
    const chat = el("textarea", "h3e-writer-chat");
    chat.rows = 3;
    chat.spellcheck = true;
    chat.placeholder = "Tell me what you want: write the film, change a shot, fix a moment, "
        + "a setting, or a question… (Enter sends, Shift+Enter a new line)";
    chat.title = "The assistant knows HTC and sees your film. It answers, or puts changes on a card for you to apply.";
    chat.addEventListener("keydown", (e) => {
        // Enter sends, Shift+Enter breaks the line. Without the modifier test
        // this box is a one-line input with extra steps, and every newline
        // would post a turn the user did not mean to send.
        if (e.key !== "Enter" || e.shiftKey) return;
        // IME: a Japanese or Chinese keyboard's Enter COMMITS the candidate.
        // Sending there ate the composed character and posted an empty turn.
        if (e.isComposing || e.keyCode === 229) return;
        e.preventDefault();
        e.stopPropagation();
        ask(chat.value);
    });
    chatRow.appendChild(chat);
    const sendBtn = button("Send", "Send this", () => (busy ? stopAnswer() : ask(chat.value)));
    sendBtn.classList.add("h3e-cc-send");
    chatRow.appendChild(sendBtn);
    body.appendChild(chatRow);

    const stageRow = el("div", "h3e-writer-row");
    stageRow.appendChild(button("Propose", "Ask for the film in words first — "
        + "the look, who is in frame, how many hops and why. Writes nothing.",
        () => sendCanned("propose", scenePrompt("propose the film"))));
    stageRow.appendChild(button("Write beats", "Write the beats for the "
        + "proposal you accepted.", () => sendCanned("develop",
            scenePrompt("write the beats for the accepted proposal"))));
    stageRow.appendChild(button("Write plan", "Propose and write the beats in "
        + "one go.", () => run()));
    stageRow.appendChild(button("Edit", "Change only the shots you name (e.g. "
        + "'hop 2: make her laugh instead') and leave every other shot untouched.",
        () => sendCanned("edit", scenePrompt(""))));
    // MV mode's entry point, and only meaningful with a song attached. Kept on
    // the same row because it IS the same conversation -- the song card it
    // produces is a reply, not a separate mode.
    stageRow.appendChild(button("Song", "Measure the attached song — tempo, "
        + "bar grid, suggested sections, lyrics. Writes nothing.",
        () => sendCanned("song", "measure this song")));

    const hopsWrap = el("label", "h3e-writer-check", "shots ");
    const hops = el("input", "h3e-writer-hops");
    hops.type = "number";
    hops.min = "1";
    hops.max = "24";
    hops.value = String(hopCount?.() || 3);
    hops.title = "How many shots these buttons write.";
    hopsWrap.appendChild(hops);
    stageRow.append(el("span", "h3e-spacer"), hopsWrap);
    const brief = chat;     // Studio and the saved draft call the same box the brief
    body.appendChild(stageRow);

    // ---- the thread, in node.properties so it survives a pane switch -----
    function readThread() {
        const t = node.properties?.[THREAD_PROP];
        return Array.isArray(t) ? t.slice(-THREAD_MAX) : [];
    }
// Called after any turn, so it must NOT decide what the proposal is.
      // It did, once, by copying a variable that was never declared -- which
      // read as null and therefore wiped an accepted proposal on the very next
      // line that touched the thread. The proposal is owned by exactly one
      // place, its own property: the card's Accept writes it, Discard clears
      // it, and nothing that happens to the thread may touch it.
function writeThread(t) {
              node.properties ??= {};
              // Count BEFORE slicing, and carry the number, because after the
              // slice the length can never exceed THREAD_MAX again -- which is
              // why measuring it in paintThread() was permanently false and the
              // notice below could never fire.
              const over = t.length - THREAD_MAX;
              node.properties[THREAD_DROPPED_PROP] =
                  over > 0 ? (node.properties[THREAD_DROPPED_PROP] || 0) + over : 0;
              node.properties[THREAD_PROP] = t.slice(-THREAD_MAX);
          }
    function addTurn(role, content) {
        const t = readThread();
        t.push({ role, content: String(content || "") });
        writeThread(t);
        paintThread();
    }
    function paintThread() {
        threadList.textContent = "";
        const t = readThread();
        if (!t.length) {
            threadList.appendChild(el("div", "h3e-chat-empty",
                "Say hello, ask how something works, or describe your film."));
        }
        for (const m of t) {
            const row = el("div", "h3e-chat-msg " + (m.role === "user" ? "me" : "him"));
            row.appendChild(el("span", "h3e-chat-who",
                m.role === "user" ? "you" : "HTC"));
            row.appendChild(el("span", "h3e-chat-text", m.content));
            threadList.appendChild(row);
        }
        const dropped = (node.properties?.[THREAD_DROPPED_PROP] || 0) > 0;
        if (dropped) {
            // Say it rather than silently truncating: a model that has
            // forgotten what you said three turns ago looks like it never
            // heard you.
            threadList.appendChild(el("div", "h3e-note h3e-note-hint",
                `Older turns dropped — the last ${THREAD_MAX} are kept. The `
                + `proposal and the plan are still sent every turn.`));
        }
        scrollerToEnd();
    }
    function scrollerToEnd() {
        const p = thread.closest(".h3e-scroll");
        if (p) p.scrollTop = p.scrollHeight;
    }

    const cardList = el("div", "h3e-cc-cards");
    body.insertBefore(cardList, chatRow);

    const status = el("div", "h3e-note h3e-writer-status");
    status.style.display = "none";
    body.appendChild(status);

    const draft = el("div", "h3e-writer-draft");
    draft.style.display = "none";
    const draftList = el("div", "h3e-writer-draft-list");
    draft.appendChild(draftList);
    const draftBtns = el("div", "h3e-writer-row");
    const acceptBtn = button("Accept",
        "Put this draft on the shot and reference cards, replacing what is there.",
        () => acceptDraft());
    const discardBtn = button("Discard",
        "Throw the draft away. The cards stay as they are.",
        () => discardDraft());
    draftBtns.appendChild(acceptBtn);
    draftBtns.appendChild(discardBtn);
    draft.appendChild(draftBtns);
    body.appendChild(draft);

    /* -- setup ---------------------------------------------------------- */
    const cog = el("details", "h3e-writer-conn");
    const cogSum = el("summary", null, "Setup");
    cog.appendChild(cogSum);
    const line = (label, ...kids) => {
        const r = el("div", "h3e-writer-row h3e-cc-set");
        r.appendChild(el("span", "h3e-cc-lab", label));
        r.append(...kids);
        cog.appendChild(r);
        return r;
    };
    const textBox = (placeholder, title) => {
        const i = el("input", "h3e-writer-path");
        i.type = "text";
        i.spellcheck = false;
        i.placeholder = placeholder;
        i.title = title;
        return i;
    };
    const select = (options, title) => {
        const x = el("select", "h3e-select");
        x.title = title;
        for (const [val, txt] of options) {
            const o = el("option", null, txt);
            o.value = String(val);
            x.appendChild(o);
        }
        return x;
    };

    const backend = select([], "Which AI writes for you: a program on this computer, or an online service.");
    backend.classList.add("h3e-writer-backend");
    backend.addEventListener("change", async () => {
        // Save the switch on its own so the server keeps its pair even if the
        // address field is left mid-edit. Everything else here posts the pair
        // with the address, and switching with a half-typed address would
        // bank that half-typed address under the new name.
        connPill.textContent = "Writer: checking…";
        connPill.classList.remove("h3e-cc-on");
        paintPathRows();
        await postConn({ backend: backend.value });
        await loadConn(true);
    });
    const scanBtn = button("Find on this computer", "Looks for a writer program that is already running here.",
        () => scanLocalPorts());
    line("Writer", backend, scanBtn);
    const scanResults = el("div", "h3e-cardbox-body");
    scanResults.style.display = "none";
    cog.appendChild(scanResults);

    const keyInput = textBox("paste your API key", "Kept in htc_secrets.json on this computer. It is never "
        + "shown again, and never saved in a workflow or a video.");
    keyInput.type = "password";
    keyInput.autocomplete = "off";
    const keyBtn = button("Save key", "Store the key on this computer. Save an empty box to remove it.", () => saveKey());
    const keyRow = line("API key", keyInput, keyBtn);

    // Whose process it is decides whether a render may end it.
    const spawnModeBtn = button("HTC runs it", "HTC starts the program when you need it and closes it before a render.",
        () => setConnMode("spawn", true));
    const attachModeBtn = button("I run it myself", "HTC only connects. It never starts or closes your program, "
        + "so its memory stays taken during renders.", () => setConnMode("attach", true));
    const modeRow = line("Started by", spawnModeBtn, attachModeBtn);

    const url = textBox("http://127.0.0.1:1234", "The address of the writer.");
    url.classList.add("h3e-writer-url");
    url.addEventListener("change", () => { saveConn(); });
    const testBtn = button("Test", "Check the connection and reload the model list", () => loadConn(true));
    const urlRow = line("Address", url, testBtn);

    const model = select([], "Which model answers.");
    model.classList.add("h3e-writer-model");
    model.addEventListener("change", () => { if (model.value) saveConn(); });
    line("Model", model);

    const exeInput = textBox("ninfer-serve.exe", "The program HTC starts. Leave empty to let HTC find it.");
    const exeRow = line("Program", exeInput);
    const modelFileInput = textBox("the model file to load", "The model file the program loads.");
    const modelFileRow = line("Model file", modelFileInput);
    const ctxSel = select([
        [16384, "16k: least memory"], [24576, "24k"], [32768, "32k"], [49152, "48k"],
        [65536, "64k: normal"], [98304, "96k"], [131072, "128k: most memory"],
    ], "How much text the writer can keep in mind. More takes more video memory.");
    ctxSel.value = "65536";
    ctxSel.addEventListener("change", () => { saveConn(); });
    const ctxRow = line("Memory length", ctxSel);
    // Both persist on blur, not on input: a half-typed path should not become
    // the saved one, and the same reasoning as the settings SAVE button.
    for (const inp of [exeInput, modelFileInput]) {
        inp.addEventListener("change", () => { saveConn(); });
    }

    // Only for a writer that shares the card with the render.
    const wakeSel = select([
        ["need", "sleep during renders, wake when you need it"],
        ["always", "sleep during renders, wake as soon as they are done"],
        ["both", "stay awake (only if both fit, or on a second card)"],
    ], "A writer on this computer and a render usually do not fit on one graphics card together.");
    wakeSel.addEventListener("change", () => { saveConn(); });
    const wakeRow = line("When rendering", wakeSel);
    const attachNote = el("div", "h3e-note h3e-note-hint",
        "HTC cannot make this program let go of its memory. If a render runs out of memory, close it first.");
    cog.appendChild(attachNote);

    let currentConnMode = "spawn";
    let conn = null;
    /** Is this backend started BY this pack, rather than by its own app? */
    function backendNeedsProgram(name) {
        // The server decides; the panel asks, so adding a backend in llm.py does
        // not mean remembering to hide a field here.
        return (BACKEND_PROGRAMS || []).includes(name);
    }
    function paintPathRows() {
        const meta = (conn?.backends || []).find((b) => b.id === backend.value) || {};
        const online = meta.local_vram === false;
        const program = backendNeedsProgram(backend.value);
        const spawn = program && currentConnMode === "spawn";
        const show = (r, on) => { r.style.display = on ? "" : "none"; };
        show(keyRow, online || (!program && !conn?.same_gpu) || conn?.key_set);
        show(modeRow, program);
        show(urlRow, !online);
        show(exeRow, spawn);
        show(modelFileRow, spawn);
        show(ctxRow, spawn);
        show(serverRow, spawn);
        show(wakeRow, Boolean(conn?.same_gpu));
        show(attachNote, Boolean(conn?.same_gpu) && !spawn && meta.evictable === false);
        attachModeBtn.classList.toggle("h3e-on", !spawn);
        spawnModeBtn.classList.toggle("h3e-on", spawn);
        keyInput.placeholder = conn?.key_set ? "a key is saved" : "paste your API key";
    }
    function setConnMode(mode, persist = false) {
        currentConnMode = mode === "attach" ? "attach" : "spawn";
        paintPathRows();
        if (persist) saveConn();
    }

    // Explicit, and for looking at it once: a request wakes the writer anyway.
    const serverRow = el("div", "h3e-writer-row");
    const startBtn = button("Start now", "Load the writer now instead of with your first message.",
        async () => {
            // Bank the path fields first: someone who typed a path and pressed
            // Start in the same breath must not have to press Save in between.
            await saveConn();
            return serverAction("start");
        });
    const stopBtn = button("Stop", "Close the writer and give the card back.", () => serverAction("stop"));
    serverRow.appendChild(startBtn);
    serverRow.appendChild(stopBtn);
    cog.appendChild(serverRow);
    let serverUp = false;
    function paintServer() {
        startBtn.disabled = serverUp;
        stopBtn.disabled = !serverUp;
        startBtn.classList.toggle("h3e-on", serverUp);
    }
    paintServer();

    const scribeSel = select([["", "the same writer"]],
        "The Scribe (Standard tab) sends short questions, so a small fast writer suits it. "
        + "Two writers on one graphics card take turns by themselves.");
    scribeSel.addEventListener("change", async () => {
        if (await postConn({ scribe_backend: scribeSel.value })) loadConn(false);
    });
    line("Scribe uses", scribeSel);

    const applySel = select([
        ["ask", "ask me first"], ["auto", "apply right away (Undo takes it back)"],
    ], "What happens with changes the assistant proposes. Starting a render always asks.");
    applySel.value = applyMode();
    applySel.addEventListener("change", () => {
        try { localStorage.setItem(MODE_KEY, applySel.value); } catch (_) { /* private window */ }
    });
    line("Changes", applySel);

    const bridge = el("details", "h3e-cc-bridge");
    bridge.appendChild(el("summary", null, "Connect another AI agent"));
    bridge.appendChild(el("div", "h3e-note h3e-note-hint",
        "Let an AI program on this computer see your film and work on it with you. It gets the same HTC knowledge, "
        + "and what it proposes appears here as cards. It cannot change anything or start a render by itself."));
    const bridgeBtn = button("Turn on", "Makes a private key for this computer.", () => bridgeSet(!bridgeKey));
    const bridgeFor = select([
        ["claude", "Claude Code"], ["codex", "Codex"], ["gemini", "Gemini CLI"], ["opencode", "OpenCode"],
        ["other", "another MCP program"],
    ], "Which program you want to connect.");
    const copyBridgeBtn = button("Copy", "Copy this to the clipboard", async () => {
        try {
            await navigator.clipboard.writeText(bridgePre.value);
            say("Copied. It contains your private key: do not post it.", "hint");
        } catch (_) { bridgePre.select(); }
    });
    const bridgeRow = el("div", "h3e-writer-row");
    bridgeRow.append(bridgeBtn, bridgeFor, copyBridgeBtn);
    const bridgeHow = el("div", "h3e-note h3e-note-hint");
    const bridgePre = el("textarea", "h3e-json");
    bridgePre.readOnly = true;
    bridgePre.rows = 5;
    bridge.append(bridgeRow, bridgeHow, bridgePre);
    cog.appendChild(bridge);
    let bridgeKey = "";
    function paintBridge() {
        const on = Boolean(bridgeKey);
        bridgeBtn.textContent = on ? "Turn off" : "Turn on";
        for (const x of [bridgeFor, copyBridgeBtn, bridgeHow, bridgePre]) x.style.display = on ? "" : "none";
        if (!on) { bridgePre.value = ""; return; }
        const at = `${window.location.origin.replace("localhost", "127.0.0.1")}${AGENT}/mcp`;
        const auth = { Authorization: `Bearer ${bridgeKey}` };
        const json = (o) => JSON.stringify(o, null, 2);
        const [how, text] = {
            claude: ["Run this in a terminal:",
                `claude mcp add --transport http htc ${at} --header "Authorization: Bearer ${bridgeKey}"`],
            codex: ["Add this to config.toml in the .codex folder of your user folder:",
                `[mcp_servers.htc]\nurl = "${at}"\nhttp_headers = { "Authorization" = "Bearer ${bridgeKey}" }`],
            gemini: ["Add this to settings.json in the .gemini folder of your user folder:",
                json({ mcpServers: { htc: { httpUrl: at, headers: auth } } })],
            opencode: ["Add this to opencode.json:",
                json({ mcp: { htc: { type: "remote", url: at, enabled: true, headers: auth } } })],
            other: ["MCP over HTTP:", json({ url: at, headers: auth })],
        }[bridgeFor.value];
        bridgeHow.textContent = how;
        bridgePre.value = text;
    }
    bridgeFor.addEventListener("change", paintBridge);
    async function bridgeSet(on) {
        try {
            const j = await post(`${AGENT}/connect`, on == null ? {} : { on });
            if (!j.ok) throw new Error(j.error);
            bridgeKey = j.token || "";
        } catch (e) { bridgeKey = ""; if (on != null) say(String(e.message || e), "error"); }
        paintBridge();
    }
    bridge.addEventListener("toggle", () => { if (bridge.open) bridgeSet(null); });
    paintBridge();
    body.appendChild(cog);

    /* -- state --------------------------------------------------------- */
    let busy = false;
    // Bumped by every loadConn. A response that is no longer the current one
    // must not paint. Without it the winner is whichever request happens to
    // resolve LAST, and the backend dropdown fires two of these back to back
    // when a user tries both servers -- so the panel could end up showing the
    // first one's address and model list under the second one's name, which
    // reads as "this backend is showing the wrong models" and is not.
    let connToken = 0;
    let pending = null;     // {shot, ref} waiting on Accept, or null

    /* Everything in this section is DOM, and the panel is mounted with
     * `serialize: false` -- so the brief, the hop count and an un-accepted
     * draft lived nowhere that survived a pane switch or a page reload. You
     * could describe a scene, wait a minute for a 27B to write it, glance at
     * another tab, and come back to an empty box.
     *
     * Node properties are the fix: they ride the saved workflow and ComfyUI's
     * restored graph, and they are what `h3_editor_mode` and `h3_plan_folded`
     * already use for exactly this. The draft is held here too -- it is the
     * expensive thing on the screen, and discarding it silently is the worst of
     * the three losses.
     *
     * The connection settings deliberately do NOT go here: they are per-machine
     * and live in htc_llm.json, so a shared .json never points at your server. */
    const BRIEF_PROP = "h3_writer_brief";
    const HOPS_PROP = "h3_writer_hops";
    const DRAFT_PROP = "h3_writer_draft";
    const CONTINUITY_PROP = "h3_writer_continuity";

    const props = () => (node.properties ??= {});

    function remember(key, value) {
        try {
            props()[key] = value;
        } catch (err) {
            console.warn("[HandTieClips] could not persist writer state:", err);
        }
    }

    function rememberDraft() {
        // `extra` too: an MV draft restored without its offset would Accept
        // a film whose every cut is off the bar.
        remember(DRAFT_PROP, pending
            ? { shot: pending.shot || "", ref: pending.ref || "",
                extra: pending.extra || null }
            : null);
    }

    function summarise(shotJson, refJson) {
        let shots = [];
        try {
            const p = JSON.parse(shotJson || "null");
            shots = Array.isArray(p) ? p : (p?.shots || []);
        } catch (_) { shots = []; }
        let refs = [];
        try {
            const r = JSON.parse(refJson || "null");
            refs = Array.isArray(r?.refs) ? r.refs : [];
        } catch (_) { refs = []; }
        return { shots, refs };
    }

    /* The draft, in full.
     *
     * This used to show one line per shot, clipped at 110 characters, with
     * everything except `beat` and the tag list thrown away before it was even
     * rendered -- so the thing you were being asked to Accept or Discard was a
     * row of sentences ending in an ellipsis. You cannot judge a plan you
     * cannot read. Nothing is truncated here: the pane scrolls, and a beat that
     * runs long is a beat worth seeing before it goes on the cards.
     */
    function renderContinuitySummary(ct, parent, { open = false } = {}) {
        if (!ct || typeof ct !== "object") return;
        const txt = (v) => (v == null ? "" : String(v));
        const wrap = el("details", "h3e-json-wrap");
        wrap.open = Boolean(open);
        wrap.appendChild(el("summary", null, "Blocking & Continuity Sheet"));
        if (ct.set_layout) {
            const row = el("div", "h3e-cardbox-row");
            row.appendChild(el("span", "h3e-cardbox-k", "set layout"));
            row.appendChild(el("span", "h3e-cardbox-v", txt(ct.set_layout)));
            wrap.appendChild(row);
        }
        if (Array.isArray(ct.spots) && ct.spots.length) {
            wrap.appendChild(el("div", "h3e-cardbox-k", "spots"));
            for (const s of ct.spots) {
                wrap.appendChild(el("div", "h3e-draft-meta",
                    `${txt(s.code)}${s.who ? ` (@${String(s.who).replace(/^@/, "")})` : ""}: ${txt(s.phrase)}`));
            }
        }
        if (Array.isArray(ct.hops) && ct.hops.length) {
            wrap.appendChild(el("div", "h3e-cardbox-k", "start → end"));
            for (const h of ct.hops) {
                wrap.appendChild(el("div", "h3e-draft-meta",
                    `${txt(h.hop)}. ${txt(h.start)} → ${txt(h.action)} → ${txt(h.end)}`
                    + (h.end_framing ? ` [${txt(h.end_framing)}]` : "")));
            }
        }
        if (Array.isArray(ct.cuts) && ct.cuts.length) {
            wrap.appendChild(el("div", "h3e-cardbox-k", "cuts"));
            for (const k of ct.cuts) {
                wrap.appendChild(el("div", "h3e-draft-meta",
                    `${txt(k.at)}: ${txt(k.why)}${k.matches ? ` (matches: ${txt(k.matches)})` : ""}`));
            }
        }
        if (ct.weak_spots) {
            wrap.appendChild(el("div", "h3e-draft-meta", `weak spots: ${txt(ct.weak_spots)}`));
        }
        parent.appendChild(wrap);
    }

    function showDraft(shotJson, refJson, resp) {
        draftBtns.style.display = "";
        // `extra` carries what Accept may write beyond the two plan strings
        // (MV offset/song) plus advisory continuity/warnings for display/Edit.
        const cont = resp?.continuity || node.properties?.[CONTINUITY_PROP] || null;
        const warns = Array.isArray(resp?.warnings) ? resp.warnings : [];
        let extra = null;
        if (resp && resp.master_audio_start_s != null) {
            extra = {
                master_audio_start_s: resp.master_audio_start_s,
                song_file: resp.song_file || "",
                ...(cont ? { continuity: cont } : {}),
                ...(warns.length ? { warnings: warns } : {}),
            };
        } else if (cont || warns.length) {
            extra = {
                ...(cont ? { continuity: cont } : {}),
                ...(warns.length ? { warnings: warns } : {}),
            };
        }
        pending = { shot: shotJson || "", ref: refJson || "", extra };
        rememberDraft();
        draftList.textContent = "";
        const { shots, refs } = summarise(pending.shot, pending.ref);

        if (cont) {
            renderContinuitySummary(cont, draftList, { open: false });
        }

        if (!shots.length) {
            draftList.appendChild(el("div", "h3e-note",
                "The draft has no shots. Discard it and try a different brief."));
        }
        shots.forEach((s, i) => {
            const card = el("div", "h3e-draft-shot");
            const head = el("div", "h3e-draft-head");
            head.appendChild(el("span", "h3e-draft-no", String(i + 1)));
            // The dials the old summary discarded. A per-shot duration or seed
            // is exactly the kind of thing you want to catch BEFORE accepting.
            for (const [label, value] of [
                ["", s.duration], ["seed ", s.seed], ["steps ", s.steps],
            ]) {
                if (value !== undefined && value !== null && value !== "") {
                    head.appendChild(el("span", "h3e-draft-chip",
                                        `${label}${value}`));
                }
            }
            if (s.anchor) head.appendChild(el("span", "h3e-draft-chip", s.anchor));
            if (s.locked) head.appendChild(el("span", "h3e-draft-chip", "locked"));
            card.appendChild(head);

            const beat = String(s.beat || "").replace(/\s+/g, " ").trim();
            card.appendChild(el("div", "h3e-draft-beat",
                                beat || "(empty beat)"));

            const dirs = s.directives && typeof s.directives === "object"
                ? Object.entries(s.directives)
                    .filter(([, v]) => v)
                    .map(([k, v]) => `${k}: ${v}`)
                : [];
            if (dirs.length) {
                card.appendChild(el("div", "h3e-draft-meta", dirs.join("   ")));
            }
            // Which pictures ride this shot, per shot rather than as one
            // undifferentiated list at the bottom. `shots` is 1-based.
            const riding = refs
                .filter((r) => !Array.isArray(r.shots) || r.shots.includes(i + 1))
                .map((r) => "@" + String(r.tag || "").replace(/^@/, ""));
            if (riding.length) {
                card.appendChild(el("div", "h3e-draft-meta", riding.join("  ")));
            }
            const shotPrefix = `shot ${i + 1}:`;
            const shotWarns = warns.filter((w) => String(w || "").toLowerCase().startsWith(shotPrefix));
            for (const sw of shotWarns) {
                card.appendChild(el("div", "h3e-draft-warn", `⚠ ${sw}`));
            }
            draftList.appendChild(card);
        });

        if (refs.length) {
            draftList.appendChild(el("div", "h3e-draft-head",
                                     `${refs.length} reference(s)`));
            for (const r of refs) {
                const bits = [
                    "@" + String(r.tag || "").replace(/^@/, ""),
                    r.file || (r.voice ? "(audio only)" : "(no file)"),
                    r.voice ? `voice ${r.voice}` : "",
                    r.subject != null ? `subject ${r.subject}` : "",
                    r.retention || "",
                    Array.isArray(r.shots) ? `shots ${r.shots.join(",")}`
                                           : "every shot",
                ].filter(Boolean);
                draftList.appendChild(
                    el("div", "h3e-writer-draft-line", bits.join("   ")));
                if (r.desc) {
                    draftList.appendChild(el("div", "h3e-draft-meta", r.desc));
                }
            }
        }

        // The literal text Accept would write, for anyone who would rather read
        // the JSON than the rendering of it. Same escape hatch the SCRIPT and
        // REFERENCES sections already offer, shut by default.
        const wrap = el("details", "h3e-json-wrap");
        wrap.appendChild(el("summary", null, "JSON"));
        const area = el("textarea", "h3e-json");
        area.readOnly = true;
        area.value = [pending.shot, pending.ref].filter(Boolean).join("\n\n");
        wrap.appendChild(area);
        draftList.appendChild(wrap);

        // Every field Accept will write, as a before -> after row, INCLUDING
        // the ones that are not JSON strings. A draft that quietly also moves
        // the audio offset is a draft whose diff does not describe it, and that
        // offset is the number every cut in the film is placed against.
        for (const row of acceptDiff()) {
            draftList.appendChild(el("div", "h3e-cardbox-row h3e-mv-diff", row));
        }

        draft.style.display = "";
    }

    /** What Accept writes beyond shot_plan/ref_plan, as readable rows. */
    function acceptDiff() {
        const ex = pending && pending.extra;
        if (!ex || ex.master_audio_start_s == null) return [];
        const arrow = "→";
        const rows = [];
        const cur = String(widgetByName(node, "master_audio_start_s")?.value ?? "");
        rows.push(`master_audio_start_s  ${cur || "0.00"} ${arrow} `
            + Number(ex.master_audio_start_s).toFixed(2));
        const songNow = String(widgetByName(node, "master_audio_file")?.value || "");
        if (!songNow) {
            rows.push(`master_audio_file  (empty) ${arrow} ${ex.song_file || ""}`);
        } else if (ex.song_file && songNow !== ex.song_file) {
            rows.push(`master_audio_file  ${songNow} ${arrow} ${ex.song_file}`
                + "  (different song - the offset belongs to the one solved)");
        }
        return rows;
    }

    function discardDraft({ keepContinuity = false } = {}) {
        pending = null;
        rememberDraft();
        if (!keepContinuity) remember(CONTINUITY_PROP, null);
        draft.style.display = "none";
        draftList.textContent = "";
    }

    function acceptDraft({ stay = false } = {}) {
        if (!pending) return;
        const shot = pending.shot;
        const ref = pending.ref;
        const ex = pending.extra;
        // The offset is only meaningful against the song it was solved on, so a
        // draft carrying a DIFFERENT song than the node is wired to is refused
        // rather than written. Accepting it would give a film placed on the bar
        // of a track nobody is going to render.
        if (ex && ex.song_file) {
            const now = String(widgetByName(node, "master_audio_file")?.value || "");
            if (now && now !== ex.song_file) {
                say(`master_audio_file is ${now}, but this layout was solved `
                    + `against ${ex.song_file}. The offset belongs to the song it `
                    + `was solved on. Point the node at that file, or lay the `
                    + `film out again.`, "error");
                return;
            }
        }
        discardDraft({ keepContinuity: true });
        keepForUndo(["shot_plan", "ref_plan", "chains", "master_audio_file", "master_audio_start_s"]);
        if (stay) onWritten?.(shot, ref, { ...ex, stay });
        else onWritten?.(shot, ref, ex);
        say("Accepted. On the cards now. Undo takes it back.", "hint");
    }

    function say(text, kind) {
        status.style.display = text ? "" : "none";
        status.textContent = text || "";
        status.classList.toggle("h3e-note-error", kind === "error");
        status.classList.toggle("h3e-note-hint", kind === "hint");
    }

    function setBusy(on) {
        busy = on;
        acceptBtn.disabled = on;
        discardBtn.disabled = on;
        for (const b of stageRow.querySelectorAll("button")) b.disabled = on;
        sendBtn.textContent = on ? "Stop" : "Send";
    }

    async function post(path, data, opts = {}) {
        const r = await api.fetchApi(path, {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data || {}),
            ...opts,
        });
        return r.json();
    }

    async function freeVram() {
        freeBtn.disabled = true;
        freeBtn.textContent = "Freeing…";
        parked = null;
        try {
            if (busy) await stopAnswer();
            const j = await post(UNLOAD_URL);
            // "Nothing was loaded" is a success with nothing to do, and saying
            // so beats a bare "done" that leaves the user wondering whether
            // the card is actually free.
            say(!j.ok ? (j.error || "could not reach the writer")
                : j.unloaded ? "The writer's memory is free. It wakes when you need it."
                    : `Nothing to free: ${j.note}.`, j.ok ? "hint" : "error");
            await loadConn(false);
        } catch (e) {
            say(String(e), "error");
        } finally {
            freeBtn.disabled = false;
            freeBtn.textContent = "Free GPU";
        }
    }

    // The user's own basalt is started when this tab is looked at: it stays off the
    // graphics card until a message needs it, so being ready costs nothing.
    let ownTried = 0;
    function startOwn(announce) {
        if (conn?.backend !== "basalt_own" || conn.online || !conn.starts_own || conn.rendering
            || !root.offsetParent || Date.now() - ownTried < 45000) return false;
        ownTried = Date.now();
        connPill.textContent = "Writer: starting your basalt server…";
        if (announce) say("Starting your basalt server…", "hint");
        post(LLM_URL, { action: "wake" }, { timeoutMs: null })
            .then((j) => { if (!j?.ok) say(j?.error || "Your basalt server did not start.", "error"); return j?.ok; })
            .catch(() => false)
            .then((ok) => { if (ok) loadConn(announce); });
        return true;
    }

    async function loadConn(announce) {
        const token = ++connToken;
        let payload = null;
        try {
            const r = await fetch(LLM_URL);
            payload = await r.json();
        } catch (e) {
            // Superseded: a newer loadConn owns the panel. Saying "offline"
            // here would blank a screen that is about to be filled correctly.
            if (token !== connToken) return;
            badge.textContent = "offline";
            if (announce) say(`Could not reach ComfyUI: ${e}`, "error");
            return;
        }
        if (token !== connToken) return;
        conn = payload;
        if (!conn?.ok) {
            badge.textContent = "offline";
            if (announce) say(conn?.error || "settings unavailable", "error");
            return;
        }
        url.value = conn.server_url || "";
        currentConnMode = conn.conn_mode === "attach" ? "attach" : "spawn";
        wakeSel.value = conn.unload_on_run === false ? "both" : (conn.wake_after_run ? "always" : "need");
        serverUp = Boolean(conn.running);
        paintServer();

        // The backend dropdown, rebuilt from the server's own list so adding a
        // backend in llm.py does not mean editing this file too. Never let the
        // list decide which one is selected: that is the same overwrite bug as
        // the model dropdown, one level up -- a switch that falls back to
        // option[0] would silently move the user off their server.
        backend.innerHTML = "";
        for (const b of (conn.backends || [])) {
            const o = el("option", null, b.label);
            o.value = b.id;
            backend.appendChild(o);
        }
        backend.value = conn.backend || "lmstudio";
        scribeSel.textContent = "";
        for (const b of [{ id: "", label: "the same writer" }, ...(conn.backends || [])]) {
            if (b.id === conn.backend) continue;
            const o = el("option", null, b.label);
            o.value = b.id;
            scribeSel.appendChild(o);
        }
        scribeSel.value = conn.scribe_backend === conn.backend ? "" : (conn.scribe_backend || "");
        BACKEND_PROGRAMS = (conn.backends || [])
            .filter((b) => b.program).map((b) => b.id);
        const paths = (conn.server_paths || {})[backend.value] || {};
        exeInput.value = paths.exe || "";
        modelFileInput.value = paths.model_file || "";
        const ctxVal = String(paths.ctx_size || conn.ctx_size || 65536);
        if (!Array.from(ctxSel.options || ctxSel.children || []).some((o) => o.value === ctxVal)) {
            const co = el("option", null, `${Math.round(Number(ctxVal) / 1024)}k`);
            co.value = ctxVal;
            ctxSel.appendChild(co);
        }
        ctxSel.value = ctxVal;
        exeInput.placeholder = paths.found_exe || "the program to start";
        paintPathRows();

        // Preselect the SAVED model rather than letting the list decide. If the
        // dropdown lands on option[0], the next Save quietly rewrites the
        // configured model to whatever LM Studio happens to list first.
        model.innerHTML = "";
        const list = conn.models || [];
if (!list.length) {
              // The two backends disagree about what an empty list MEANS.
              // On LM Studio it means the server is not started. On nInfer it
              // also means no model is selected, which is a second, separate
              // thing to fix and the one people hit first -- so the message
              // names the backend's own rule rather than guessing which it is.
              const o = el("option", null, conn.model_optional
                  ? "(no models - is the server started?)"
                  : "(no models - this server needs one selected)");
              o.value = "";
              model.appendChild(o);
          }
        const ids = list.map((m) => m.id);
        for (const m of list) {
            // LM Studio lists every INSTALLED model, so "in the list" and
            // "will answer" are different things. Say which, or the first
            // Write plan fails with a 400 the dropdown implied was impossible.
            const mark = m.loaded === true ? "● " : (m.loaded === false ? "○ " : "");
            const tail = m.loaded === false ? " — not loaded" : "";
            const o = el("option", null, `${mark}${m.id}${tail}`);
            o.value = m.id;
            if (m.id === conn.model) o.selected = true;
            model.appendChild(o);
        }
        if (conn.model && !ids.includes(conn.model)) {
            // The saved model is not on this server right now. Keep it visible
            // rather than dropping it, or Save would erase a working setting.
            const o = el("option", null, `${conn.model} — not found`);
            o.value = conn.model;
            o.selected = true;
            model.appendChild(o);
        }

        // A fresh install has no saved model, so nothing above matched and
        // the browser is left showing option[0] having fired no `change` --
        // and `change` is the only thing that saves. The panel then displays a
        // model the server does not have: WRITE answers "no model is
        // selected", nothing is ever asked of the server so JIT never fires,
        // and Free VRAM still works because unload_all() ignores the
        // configured model by design. All three, one empty string.
        //
        // So adopt what is on screen -- but ONLY when the stored value is
        // empty. The guard above is still right that option[0] must not
        // overwrite a working setting; it had just over-corrected into never
        // writing one at all.
        if (!conn.model && model.value) {
            const adopted = model.value;
            try {
                const r = await fetch(LLM_URL, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ model: adopted }),
                });
                const j = await r.json();
                if (token !== connToken) return;
                if (j?.ok) conn.model = j.model || adopted;
                if (j?.saved === false) {
                    console.warn("[HandTieClips] model set for this session "
                        + "but not written to disk: " + (j.save_error || ""));
                }
            } catch (e) {
                // Leave conn.model empty: the badge below then reads
                // "no model", which is the truth.
                console.warn("[HandTieClips] could not adopt model: " + e);
            }
        }

        if (token !== connToken) return;
        badge.textContent = conn.online
            ? (conn.model || "no model") : "offline";
        const who = conn.backend_label || "writer";
        const online = (conn.backends || []).find((b) => b.id === conn.backend)?.local_vram === false;
        const resting = conn.rendering && conn.same_gpu && conn.unload_on_run !== false;
        connPill.textContent = resting ? "Writer: asleep during the render"
            : conn.online ? `Writer: ${conn.model || who} is ready`
            : online ? `Writer: ${who} ${conn.key_set ? "does not answer" : "needs an API key"}`
                : conn.asleep || conn.starts_own || currentConnMode === "spawn" ? `Writer: ${who} is asleep, wakes when you write`
                        : `Writer: ${who} is not running`;
        connPill.classList.toggle("h3e-cc-on", Boolean(conn.online) && !resting);
        if (startOwn(announce)) return;
        testBtn.classList.toggle("h3e-test-ok",
            Boolean(conn.online) && conn.any_loaded !== false);
        if (announce) {
            const loaded = list.filter((m) => m.loaded === true).length;
            // Name the backend that is actually selected. This said "LM
            // Studio's Developer tab" for everyone, which is advice for a
            // server this panel does not even start -- nInfer is launched by
            // the Start button right here, and a person following the sentence
            // would go looking for a Developer tab that does not exist.
            const what = conn.backend_label
                || "The writer";
            const how = online ? (conn.key_set ? "Check the key and your internet connection." : "Paste your API key and save it.")
                : currentConnMode === "spawn" && backendNeedsProgram(conn.backend)
                    ? "HTC starts it when you write, or press Start now."
                    : conn.backend === "basalt_own"
                    ? "Start it once yourself and press Test; HTC remembers how and starts it from then on."
                    : "Start the program and load a model.";
            say(!conn.online
                ? `${what} ${!online ? "is not running" : conn.key_set ? "does not answer" : "needs an API key"}. ${how}`
                : conn.any_loaded === false
                    ? `Server is up, but none of its ${list.length} model(s) `
                      + `are loaded. Wait for ${what} to finish loading the `
                      + `model, or load one in your server.`
                    : conn.any_loaded == null
                        ? `${what} is answering with ${conn.model || "a model"}. `
                          + `It does not report load state, so a first Write `
                          + `may wait while the model finishes loading.`
                        : `Server is up — ${loaded} of ${list.length} model(s) `
                          + `loaded (●).`,
                conn.online && conn.any_loaded !== false ? "hint" : "error");
        }
    }

    async function postConn(patch) {
        try {
            const r = await fetch(LLM_URL, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(patch),
            });
            const j = await r.json();
            if (!j.ok) throw new Error(j.error || "save failed");
            say(j.saved === false
                ? `Set for this session, but htc_llm.json could not be `
                  + `written: ${j.save_error || "unknown error"}. The setting `
                  + `is lost when ComfyUI restarts -- make the pack folder `
                  + `writable.`
                : "Saved.",
                j.saved === false ? "error" : "hint");
            return true;
        } catch (e) {
            say(String(e), "error");
            return false;
        }
    }

    /* Start returns when the process is SPAWNED, not when it serves. Poll
     * until it answers, or until its own log says why it died -- a server that
     * failed reserving VRAM used to read as "started" and nothing after. */
    async function watchStart(limitS = 120) {
        for (let t = 0; t < limitS; t += 3) {
            await new Promise((res) => setTimeout(res, 3000));
            let s = null;
            try { s = await (await fetch(LLM_URL)).json(); } catch (_) { continue; }
            if (s?.online) {
                await loadConn(true);
                return;
            }
            if (s?.startup_error) {
                serverUp = false;
                paintServer();
                say(`The writer stopped during startup: ${s.startup_error}`, "error");
                return;
            }
        }
        say("The writer has not answered after two minutes. Its log is "
            + "server.err beside the program.", "error");
    }

    async function serverAction(action) {
        const b = action === "start" ? startBtn : stopBtn;
        b.disabled = true;
        say(action === "start"
            ? "Starting the writer… a 27B takes about 30 s to load."
            : "Stopping the writer…", "hint");
        try {
            const body = { action };
            if (action === "start" && ctxSel?.value) body.ctx_size = Number(ctxSel.value);
            const r = await fetch(LLM_URL, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(body),
            });
            const j = await r.json();
            serverUp = Boolean(j.running);
            say(j.note || (j.ok ? "" : (j.error || "failed")),
                j.ok ? "hint" : "error");
            if (action === "start" && j.ok) await watchStart();
        } catch (e) {
            say(String(e), "error");
        } finally {
            paintServer();
        }
    }

    async function saveConn() {
        const here = backend.value;
        const program = backendNeedsProgram(here);
        const patch = {
            server_url: url.value,
            keep_warm: true,
            unload_on_run: wakeSel.value !== "both",
            wake_after_run: wakeSel.value === "always",
        };
        if (model.value) patch.model = model.value;
        if (program) {
            const ctx = Number(ctxSel.value) || 65536;
            patch.conn_mode = currentConnMode;
            patch.ctx_size = ctx;
            patch.servers = {
                [here]: { exe: exeInput.value.trim(), model_file: modelFileInput.value.trim(), ctx_size: ctx },
            };
        }
        const ok = await postConn(patch);
        if (ok) await loadConn(false);
        return ok;
    }

    async function saveKey() {
        try {
            const j = await post(LLM_URL, { action: "key", backend: backend.value, key: keyInput.value });
            if (!j.ok) throw new Error(j.error);
            keyInput.value = "";
            say(j.key_set ? "Key saved on this computer." : "Key removed.", "hint");
            await loadConn(j.key_set);
        } catch (e) { say(String(e.message || e), "error"); }
    }

    async function scanLocalPorts() {
        scanBtn.disabled = true;
        scanResults.style.display = "";
        scanResults.textContent = "Looking…";
        try {
            const j = await (await api.fetchApi(LLM_SCAN_URL)).json();
            const up = (j?.servers || []).filter((x) => x.up);
            scanResults.textContent = up.length ? "" : "No writer program is running on this computer.";
            for (const sv of up) {
                const r = el("div", "h3e-writer-row");
                r.appendChild(el("span", "h3e-cardbox-v", `${sv.name}${sv.model ? `: ${sv.model}` : ""}`));
                r.appendChild(button("Use this", `Connect to ${sv.base_url}`, async () => {
                    // It is already running, so it is the user's: HTC does not close it.
                    if (await postConn({
                        backend: sv.id, conn_mode: "attach", server_url: sv.base_url, ...(sv.model ? { model: sv.model } : {}),
                    })) { scanResults.style.display = "none"; await loadConn(true); }
                }));
                scanResults.appendChild(r);
            }
        } catch (e) {
            scanResults.textContent = `Could not look: ${e}`;
        } finally {
            scanBtn.disabled = false;
        }
    }

    /* -- the assistant: what it is told, what its cards do ----------------- */

    function applyMode() {
        try { return localStorage.getItem(MODE_KEY) === "auto" ? "auto" : "ask"; } catch (_) { return "ask"; }
    }

    /** The nodes that feed this one's model, nearest first. */
    function upstream() {
        const out = [];
        const seen = new Set([node]);
        const walk = (n, depth) => {
            for (const [i, inp] of (n?.inputs || []).entries()) {
                if (inp?.type !== "MODEL" && !(n === node && ["CLIP", "VAE"].includes(inp?.type))) continue;
                let from = null;
                try { from = n.getInputNode?.(i); } catch (_) { /* a broken link */ }
                if (!from || seen.has(from) || depth > 12) continue;
                seen.add(from);
                out.push(from);
                walk(from, depth + 1);
            }
        };
        walk(node, 0);
        return out;
    }
    const isDials = (n) => (n.comfyClass || n.type) === "HTCSteeringDials";
    const values = (n) => Object.fromEntries((n.widgets || [])
        .filter((w) => w?.name && ["string", "number", "boolean"].includes(typeof w.value))
        .map((w) => [w.name, w.value]));

    function filmState() {
        const up = upstream();
        const dials = up.find(isDials);
        const ctx = getContext?.() || {};
        return {
            node_id: String(node.id ?? ""), tab: ctx.tab || "", mode: ctx.mode || "", cached: Number(ctx.cached) || 0,
            widgets: values(node), dials: dials ? values(dials) : null,
            models: up.map((n) => {
                const v = Object.entries(values(n)).filter(([k, x]) => (typeof x === "string"
                    ? /\.(safetensors|gguf|sft|pt|bin)$/i.test(x) : /strength/i.test(k)));
                return `${n.title || n.type}${v.length ? `: ${v.map(([k, x]) => (typeof x === "string" ? x : `${k} ${x}`)).join(", ")}` : ""}`;
            }),
        };
    }

    /* Undo restores exactly the widgets a change touched, so a setting the user
     * turned by hand afterwards survives it. */
    const undoStack = [];
    function keepForUndo(names, target = node) {
        undoStack.push({ target, was: names.map((n) => [n, widgetByName(target, n)?.value]).filter(([, v]) => v !== undefined) });
        if (undoStack.length > 20) undoStack.shift();
        undoBtn.disabled = false;
    }
    function setWidget(target, name, value) {
        const w = widgetByName(target, name);
        if (!w) return false;
        w.value = value;
        try { w.callback?.(w.value, target.graph?.canvas, target); } catch (_) { /* a callback of another pack */ }
        target.setDirtyCanvas?.(true, true);
        return true;
    }
    function undoLast() {
        const last = undoStack.pop();
        undoBtn.disabled = !undoStack.length;
        if (!last) return;
        for (const [n, v] of last.was) setWidget(last.target, n, v);
        onChanged?.();
        say("Taken back.", "hint");
    }

    /** Do what a card says. Returns "" or why it did not work. */
    async function applyCard(card) {
        if (card.kind === "settings") {
            const missing = [];
            const dials = upstream().find(isDials);
            for (const [target, vals] of [[node, card.values || {}], [dials, card.dials || {}]]) {
                const names = Object.keys(vals);
                if (!names.length) continue;
                const here = target ? names.filter((n) => widgetByName(target, n)) : [];
                missing.push(...names.filter((n) => !here.includes(n)));
                if (!here.length) continue;
                keepForUndo(here, target);
                for (const n of here) setWidget(target, n, vals[n]);
            }
            onChanged?.();
            return missing.length ? `Not found on the node: ${missing.join(", ")}.` : "";
        }
        if (card.kind === "stage") {
            if (card.shots) { hops.value = String(card.shots); remember(HOPS_PROP, hops.value); }
            await sendCanned(card.stage, card.text, { quiet: true });
            return "";
        }
        if (card.kind === "script") { showDraft(card.shot_plan, card.ref_plan, {}); return ""; }
        if (card.kind === "scribe") { openStandard?.(card.text); return ""; }
        if (card.kind === "fix") return (await openFix?.(card)) || "";
        if (card.kind === "tab") { openTab?.(card.tab); return ""; }
        if (card.kind === "free_gpu") { await freeVram(); return ""; }
        if (card.kind === "queue") {
            try { await app.queuePrompt(0, 1); } catch (e) { return `The render did not start: ${e?.message || e}`; }
            return "";
        }
        return "This version of the panel cannot do that.";
    }

    const shown = (v) => (v === true ? "on" : v === false ? "off" : v == null || v === "" ? "empty" : String(v));
    const CARD = {
        settings: ["Settings", "Apply"], stage: ["Film writer", "Write it"], script: ["A script for you", "Show the draft"],
        scribe: ["One finished prompt", "Open the Scribe"], fix: ["Fix a part", "Open it in the Timeline"],
        tab: ["", ""], queue: ["Start the render", "Render now"], free_gpu: ["Free the graphics card", "Free it"],
    };
    // These change nothing the user would have to take back, so a single one is simply done.
    const HARMLESS = new Set(["stage", "scribe", "fix", "tab", "free_gpu"]);

    async function showCards(cards, { outside = false, asks = false } = {}) {
        if (!outside) cardList.textContent = "";
        // `asks`: either side asked something, so the text here is what matters. The card
        // that came with it waits for a press; opening it took the user away from the text.
        const auto = !outside && !asks && cards.length === 1 && HARMLESS.has(cards[0].kind);
        for (const card of cards) {
            const now = auto || (!asks && applyMode() === "auto" && ["settings", "tab"].includes(card.kind));
            const why = now ? await applyCard(card) : null;
            if (now && !why) {
                if (card.kind === "settings") {
                    say(`Done: ${card.lines.map((l) => `${labelFor(l)} ${shown(l.after)}`).join(", ")}. Undo takes it back.`
                        + (card.warnings || []).map((w) => `\n• ${w}`).join(""), "hint");
                }
                continue;
            }
            const [title, label] = CARD[card.kind] || ["Change", "Apply"];
            const box = el("div", "h3e-cardbox h3e-cardbox-edit");
            const head = el("div", "h3e-cardbox-head");
            head.appendChild(el("span", "h3e-title", card.kind === "tab" ? `Open ${card.label}` : title));
            const b = el("div", "h3e-cardbox-body");
            for (const l of card.lines || []) {
                const r = el("div", "h3e-cardbox-row");
                r.append(el("span", "h3e-cardbox-k", labelFor(l)),
                    el("span", "h3e-cardbox-v", `${shown(l.before)} → ${shown(l.after)}`));
                b.appendChild(r);
            }
            if (card.kind === "fix") b.appendChild(el("div", "h3e-cardbox-row", `shot ${card.shot}, ${card.from_s} to ${card.to_s} s`));
            if (card.text) b.appendChild(el("div", "h3e-draft-beat", card.text));
            for (const w of card.warnings || []) b.appendChild(el("div", "h3e-draft-warn", `⚠ ${w}`));
            const err = el("div", "h3e-draft-warn", why || "");
            const acts = el("div", "h3e-writer-row");
            acts.append(button(card.kind === "tab" ? "Open" : label, title || "Open this tab", async () => {
                const bad = await applyCard(card);
                if (bad) { err.textContent = bad; return; }
                box.remove();
                if (card.kind === "settings") say("Applied. Undo takes it back.", "hint");
                if (card.kind === "queue") say("The render is in the queue.", "hint");
            }), button("Dismiss", "Leave everything as it is", () => box.remove()));
            box.append(head, b, err, acts);
            cardList.appendChild(box);
        }
        scrollerToEnd();
    }

    /* -- one answer at a time, and none that fights a render --------------- */

    let turn = null;        // {id, stop} while something is answering
    let parked = null;      // what to send again when the render is done
    async function answer(path, data) {
        const id = `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
        turn = { id };
        // ComfyUI's api.fetchApi enforces a 60 s response-headers timeout by
        // default; local/thinking models routinely take longer, and the server
        // already bounds generation with GEN_TIMEOUT and the Stop button.
        try { return await post(path, { ...data, turn: id }, { timeoutMs: null }); }
        catch (e) {
            post(`${AGENT}/stop`, { turn: id }).catch(() => {});
            throw e;
        } finally { turn = null; }
    }
    async function stopAnswer() {
        const id = turn?.id;
        if (!id) return;
        try { await post(`${AGENT}/stop`, { turn: id }); } catch (_) { /* it ended by itself */ }
    }
    /** The render has the card: keep the message and send it afterwards. */
    function park(again) {
        parked = again;
        loadConn(false);
        say("A render is running, so the writer sleeps. Your message is sent when the render is done. "
            + "Settings like “8 steps” work right now.", "hint");
        status.appendChild(button("Don't wait", "Drop this message", () => { parked = null; say(""); }));
    }

    const isQuestion = (t) => /[?\uFF1F]/.test(t)
        || /^\s*(which|what|where|how|why|when|who|is|are|does|do|did|can i|should i)\b/i.test(t);

    async function ask(text, { again = false } = {}) {
        const msg = String(text || "").trim();
        if (!msg || busy) return;
        const before = readThread();
        if (!again) {
            chat.value = "";
            remember(BRIEF_PROP, "");
            addTurn("user", msg);
        } else if (before.length && before[before.length - 1].role === "user") before.pop();
        cardList.textContent = "";
        setBusy(true);
        say(conn && !conn.online && conn.same_gpu ? "Waking the writer…" : "Thinking…", "hint");
        let out = null;
        try {
            out = await answer(`${AGENT}/chat`, { text: msg, state: filmState(), thread: before });
        } catch (e) { out = { ok: false, error: String(e) }; }
        setBusy(false);
        if (out.waiting) { park(() => ask(msg, { again: true })); return; }
        if (!out.ok) {
            say(out.error || "The writer did not answer.", out.error === "Stopped." ? "hint" : "error");
            loadConn(false);
            return;
        }
        say("");
        if (out.reply) addTurn("assistant", out.reply);
        if (!conn?.online) loadConn(false);
        await showCards(out.cards || [], { asks: isQuestion(msg) || /[?\uFF1F]/.test(out.reply || "") });
    }

    const LOOKING = { guide: "Reading the manual", setting: "Looking up settings", shot: "Reading the shot",
        refs: "Looking at your references", last_run: "Checking the last render" };
    const offs = [];
    const listen = (name, fn) => {
        api.addEventListener(name, fn);
        offs.push(() => api.removeEventListener(name, fn));
    };
    // The panel can be built twice for one node (undo, paste, a reloaded graph).
    node.htcWriterOff?.();
    node.htcWriterOff = () => { for (const off of offs.splice(0)) off(); };
    const removed = node.onRemoved;
    node.onRemoved = function onRemoved(...a) { node.htcWriterOff?.(); return removed?.apply(this, a); };

    listen("htc_agent_step", ({ detail: d }) => {
        if (d?.turn && d.turn === turn?.id) say(`${LOOKING[d.kind] || "Looking"}${d.query ? `: ${d.query}` : ""}…`, "hint");
    });
    const mine = (id) => !id || String(id) === String(node.id);
    listen("htc_agent_ask", ({ detail: d }) => {
        if (!mine(d?.node_id)) return;
        // Several HTC nodes and no name given: the one on screen answers first.
        setTimeout(() => post(`${AGENT}/state`, { ask: d.ask, state: filmState() }).catch(() => {}),
            d.node_id || root.offsetParent ? 0 : 500);
    });
    listen("htc_agent_cards", ({ detail: d }) => {
        if (!d?.node_id || !mine(d.node_id)) return;
        if (d.note) addTurn("assistant", d.note);
        showCards(d.cards || [], { outside: true });
    });
    let rendering = false;
    listen("status", ({ detail: d }) => {
        const left = Number((d?.exec_info || d?.status?.exec_info)?.queue_remaining);
        if (!Number.isFinite(left)) return;
        const done = rendering && left === 0;
        const began = !rendering && left > 0;
        rendering = left > 0;
        if (began && root.offsetParent) setTimeout(() => loadConn(false), 1500);
        if (!done) return;
        // Between two queued films the count can touch zero.
        setTimeout(async () => {
            if (rendering) return;
            if (parked) { const go = parked; parked = null; go(); return; }
            const watching = root.offsetParent && !document.hidden;
            if (!watching && !conn?.wake_after_run) return;
            await loadConn(false);
            if (!conn?.asleep || rendering) return;
            connPill.textContent = "Writer: waking up…";
            try { await post(LLM_URL, { action: "wake" }, { timeoutMs: null }); } catch (_) { /* the next message tries again */ }
            loadConn(false);
        }, 4000);
    });

    function railRefs() {
        const plan = parseRefPlan(widgetByName(node, "ref_plan")?.value);
        if (!plan) return [];
        return (plan.refs || [])
            .filter((r) => String(r.file || "").trim() || String(r.voice || "").trim())
            .map((r) => {
                const modVoice = r.source === "refmod" && r.file && !r.voice
                    ? refmodVoice(r.file)?.file || null : null;
                return {
                    tag: String(r.tag || "").replace(/^@/, ""),
                    file: String(r.file || "").trim(),
                    subject: r.subject == null ? null : Number(r.subject),
                    retention: String(r.retention || ""),
                    desc: String(r.desc || ""),
                    // The writer never sees `mp` and cannot author one, but Accept
                    // replaces the whole register with what comes back. Send it up
                    // so the server can put it back, or every write silently
                    // resets every row to "full".
                    mp: r.mp ? Number(r.mp) : null,
                    qwen_mp: r.qwen_mp ? Number(r.qwen_mp) : null,
                    // Same reason: the rail owns these and the writer never sees
                    // them. Without them Accept turned every RefMod row back into
                    // a still.
                    source: r.source === "refmod" ? "refmod" : null,
                    strength: r.strength == null || r.strength === ""
                        ? null : Number(r.strength),
                    voice: r.voice ? String(r.voice) : null,
                    inherited_voice: modVoice,
                    voice_start: r.voice_start ? Number(r.voice_start) : null,
                    voice_end: r.voice_end ? Number(r.voice_end) : null,
                };
            });
    }

    function scenePrompt(canned) {
        const fromChat = String(chat.value || "").trim();
        const userText = fromChat;
        if (!userText) return canned;
        if (!canned || userText.toLowerCase() === canned.toLowerCase()) return userText;
        return `${userText}\n\n(${canned})`;
    }

    async function run() {
        // "Write plan" is the whole thing in one go: propose, then beats.
        await sendCanned("develop", scenePrompt("propose the film, then write the beats for it"));
    }

    // The one call every stage button goes through.
    // `quiet`: the assistant hands over a film idea the thread already shows.
    async function sendCanned(stage, text, extra) {
        if (busy) return;
        const msg = String(text || "").trim();
        if (!msg) { say("Write in the box what you want first.", "hint"); return; }
        setBusy(true);
        if (!extra?.quiet) {
            chat.value = "";
            remember(BRIEF_PROP, "");
            addTurn("user", msg);
        }
        say(stage === "song" ? "Measuring the song…" : "Writing… a large model can take a minute.", "hint");
        try {
            const j = await answer(PLAN_URL, {
                    stage: stage || "develop",
                    brief: msg,
                    // The song comes off the node, not from a field the user
                    // has to fill again here: MEDIA owns the soundtrack, and a
                    // second place to choose it is a second place to forget.
                    song_file: String(widgetByName(node, "master_audio_file")?.value || ""),
                    start_image_file: String(widgetByName(node, "start_image_file")?.value || ""),
                    hops: Number(hops.value) || 3,
                    duration: String(widgetByName(node, "duration")?.value || ""),
                    refs: railRefs(),
                    thread: readThread(),
                    proposal: node.properties?.[PROPOSAL_PROP]
                        || (node.properties?.[CONTINUITY_PROP]
                            ? { continuity: node.properties[CONTINUITY_PROP] }
                            : null),
                    // Edit reads the plan off the node, so a change never
                    // depends on the panel having re-sent a register the user
                    // has since hand-edited.
                    shot_plan: String(widgetByName(node, "shot_plan")?.value || ""),
                    ref_plan: String(widgetByName(node, "ref_plan")?.value || ""),
                    pin_mech: String(widgetByName(node, "pin_mech")?.value || ""),
                    // The solved layout, when there is one. Code owns the
                    // structure; this only tells the writer what it is filling.
                    ...(extra && extra.skeleton ? { skeleton: extra.skeleton } : {}),
            });
            if (j.waiting) {
                park(() => sendCanned(stage, msg, { ...extra, quiet: true }));
                return;
            }
            say("");
            const note = (j.note || j.warnings || []).join?.("\n")
                || (j.warnings || []).join("\n");
            if (j.song) {
                renderSongCard(j.song, note);
            } else if (j.skeleton) {
                renderSkeletonCard(j.skeleton);
            } else if (j.proposal) {
                // A proposal is accepted by READING it, and Accepting it
                // stores the proposal and writes nothing to the plan.
                renderProposalCard(j.proposal, note, j.warnings);
            } else if (j.diffs) {
                renderEditCard(j, typeof j.note === "string" ? j.note : "");
            } else if (j.shot_plan) {
                if (j.continuity && typeof j.continuity === "object") {
                    remember(CONTINUITY_PROP, j.continuity);
                }
                showDraft(j.shot_plan || "", j.ref_plan || "", j);
                addTurn("assistant", note
                    || `Draft of ${j.shot_plan ? "a plan" : ""}. Accept to put it on the cards.`);
            } else if (typeof j.text === "string" && j.text) {
                addTurn("assistant", j.text);
            }
            if (!j.ok) {
                const errs = (j.errors || []).map((e) => `• ${e}`).join("\n");
                say(errs || (j.error || "the writer failed"), "error");
                if (!j.proposal && !j.shot_plan && !j.text) {
                    addTurn("assistant", j.error || "the writer failed");
                }
                loadConn(false);
            } else if (j.warnings?.length) {
                say((j.warnings || []).map((w) => `• ${w}`).join("\n"), "warn");
            }
        } catch (e) {
            say(String(e), "error");
            addTurn("assistant", String(e));
            loadConn(false);
        } finally {
            setBusy(false);
        }
    }

    // ---- the cards ------------------------------------------------------
    //
    // A card is a STRUCTURED thing the user reads and then acts on. Accept is
    // the only thing that writes the plan, and each card says plainly what its
    // own Accept does -- a proposal writes nothing, a plan replaces the cards,
    // an edit replaces only the shots it names.
    // The three card kinds are separate literals rather than one name built by
    // concatenation: check_ui.py's dead-class check reads the source for
    // literal class strings, and a class only ever assembled at runtime is a
    // class the check cannot see -- so a rule for it would look dead forever.
    function cardShell(kind, title, subtitle) {
        const box = el("div", "h3e-cardbox");
        if (kind === "proposal") box.classList.add("h3e-cardbox-proposal");
        if (kind === "edit") box.classList.add("h3e-cardbox-edit");
        if (kind === "plan") box.classList.add("h3e-cardbox-plan");
        const head = el("div", "h3e-cardbox-head");
        head.appendChild(el("span", "h3e-title", title));
        if (subtitle) head.appendChild(el("span", "h3e-count", subtitle));
        box.appendChild(head);
        const bodyEl = el("div", "h3e-cardbox-body");
        box.appendChild(bodyEl);
        const acts = el("div", "h3e-writer-row");
        box.appendChild(acts);
        draftBtns.style.display = "none";      // this card brings its own buttons
        draft.style.display = "";
        draftList.textContent = "";
        draftList.appendChild(box);
        return { box, bodyEl, acts };
    }
    function field(label, value) {
        if (value == null || value === "") return null;
        const row = el("div", "h3e-cardbox-row");
        row.appendChild(el("span", "h3e-cardbox-k", label));
        row.appendChild(el("span", "h3e-cardbox-v", String(value)));
        return row;
    }

    function renderProposalCard(p, note, warnings) {
        const c = cardShell("proposal", "PROPOSAL",
            p?.shots?.count ? `${p.shots.count} hops` : "");
        const b = c.bodyEl;
        const rows = [
            field("the film", p.one_line),
            field("how it looks", p.look),
            field("in frame", p.frames),
            field("hops", p.shots?.arithmetic || p.shots?.count),
            field("note", note),
        ].filter(Boolean);
        for (const r of rows) b.appendChild(r);
        if (Array.isArray(p.refs) && p.refs.length) {
            b.appendChild(el("div", "h3e-cardbox-k", "the pictures, read as"));
            for (const r of p.refs) {
                b.appendChild(el("div", "h3e-cardbox-row",
                    `@${r.tag || "?"} — ${r.read_as || r.why || "not said"}`));
            }
        }
        if (Array.isArray(p.sections) && p.sections.length > 1) {
            b.appendChild(el("div", "h3e-cardbox-k", "sections"));
            for (const s of p.sections) {
                b.appendChild(el("div", "h3e-cardbox-row",
                    `hops ${s.from ?? "?"}–${s.to ?? "?"}${s.why ? ` — ${s.why}` : ""}`));
            }
        }
        // The continuity sheet: the blocking the beats will be written from.
        // It is the part worth reading slowest -- a wrong side caught here
        // costs a sentence, caught in a render it costs the machine.
        const ct = p.continuity;
        if (ct && typeof ct === "object") {
            const txt = (v) => (v == null ? "" : String(v));
            if (ct.set_layout) {
                b.appendChild(field("set layout", txt(ct.set_layout)));
            }
            if (Array.isArray(ct.spots) && ct.spots.length) {
                b.appendChild(el("div", "h3e-cardbox-k", "where everyone stands"));
                for (const s of ct.spots) {
                    b.appendChild(el("div", "h3e-cardbox-row",
                        `${txt(s.code)}${s.who ? ` (@${String(s.who).replace(/^@/, "")})` : ""}: ${txt(s.phrase)}`));
                }
            }
            if (Array.isArray(ct.hops) && ct.hops.length) {
                b.appendChild(el("div", "h3e-cardbox-k", "start → end, hop by hop"));
                for (const h of ct.hops) {
                    b.appendChild(el("div", "h3e-cardbox-row",
                        `${txt(h.hop)}. ${txt(h.start)} → ${txt(h.action)} → ${txt(h.end)}`
                        + (h.end_framing ? ` [ends: ${txt(h.end_framing)}]` : "")));
                }
            }
            if (Array.isArray(ct.cuts) && ct.cuts.length) {
                b.appendChild(el("div", "h3e-cardbox-k", "cuts, and why"));
                for (const k of ct.cuts) {
                    b.appendChild(el("div", "h3e-cardbox-row",
                        `${txt(k.at)}: ${txt(k.why)}${k.matches ? ` (matches: ${txt(k.matches)})` : ""}`));
                }
            }
            if (ct.weak_spots) {
                b.appendChild(field("weak spots", txt(ct.weak_spots)));
            }
        }
        if (Array.isArray(warnings) && warnings.length && warnings.join("\n") !== note) {
            b.appendChild(field("check", warnings.join("; ")));
        }
        // Accepting a proposal stores it and writes NOTHING to the plan. That
        // is the point of the card: you agree to the shape before a beat is
        // written against it.
        c.acts.appendChild(button("Accept proposal",
            "Keep this as the agreement to write beats against. No plan is "
            + "written yet.", () => {
                node.properties ??= {};
                node.properties[PROPOSAL_PROP] = p;
                writeThread(readThread());
                say("Proposal accepted. Write beats writes to it.", "hint");
                addTurn("assistant", "Proposal accepted. Say 'write the beats'.");
                draft.style.display = "none";
                draftList.textContent = "";
            }));
// Discard means discard. It used to only hide the card, which left an
              // earlier accepted proposal in place -- so a card you had
              // already said no to still shaped the next "write the beats".
              c.acts.appendChild(button("Discard", "Throw this away",
                  () => {
                      node.properties ??= {};
                      node.properties[PROPOSAL_PROP] = null;
                      node.properties[CONTINUITY_PROP] = null;
                      draft.style.display = "none";
                      draftList.textContent = "";
                  }));
    }

    function renderSongCard(s, note) {
        // The card shows a summary, not the map, and the summary carries no
        // filename -- so Lay out would have nothing to solve. Read it off the
        // widget: the song the user picked IS the song being laid out, and a
        // second copy of it here is a second thing to forget.
        const songForCard = String(widgetByName(node, "master_audio_file")?.value || "");
        const c = cardShell("plan", "SONG",
            s.bpm ? `${Math.round(s.bpm)} BPM` : "");
        const b = c.bodyEl;
        const secs = Math.round(s.dur || 0);
        b.appendChild(field("length", secs ? `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}` : ""));
        b.appendChild(field("bar", s.bar_s
            ? `${s.bar_s.toFixed(3)}s (${s.beats_per_bar || 4}/bar)` : ""));
        // Steadiness first: it says whether the grid above can be trusted, and
        // a cut landing off the bar is otherwise the solver's fault by default.
        if (s.steady != null) {
            b.appendChild(field("steady", `${s.steady}${(s.grid_drift_f != null) ? `, drift ${s.grid_drift_f}f` : ""}`));
        }
        // The sections were a read-only list, which is the one thing they must
        // not be: they are a SUGGESTION (4/9 on the headliner set, 2/9 with
        // listening) and the only number the user actually confirms. A list
        // cannot be confirmed or moved, it can only be stared at.
        const barInput = el("input", "h3e-in h3e-mv-bars");
        barInput.type = "text";
        barInput.spellcheck = false;
        barInput.value = (s.sections || []).map((x) => x.bar).filter((x) => x != null).join(", ");
        barInput.placeholder = "1, 17, 33, 49";
        barInput.title = "The bars the film may cut on. The detector suggests "
            + "these; move them if it is wrong. Commas or spaces, bar numbers.";
        const barRow = el("div", "h3e-cardbox-row");
        barRow.appendChild(el("span", "h3e-cardbox-k", "bars"));
        barRow.appendChild(barInput);
        b.appendChild(barRow);
        if ((s.sections || []).length) {
            for (const x of s.sections) {
                b.appendChild(el("div", "h3e-cardbox-row h3e-mv-why",
                    `bar ${x.bar ?? "?"}${x.from != null ? ` (${x.from.toFixed(1)}s)` : ""}`
                    + `${x.kind ? ` · ${x.kind}` : ""}`
                    + `${x.why ? ` — ${x.why}` : ""}`));
            }
        }
        b.appendChild(el("div", "h3e-note h3e-note-hint",
            s.sections_confidence
            || "Section detection is a suggestion — confirm or move them."));
        if ((s.lines || []).length) {
            b.appendChild(el("div", "h3e-cardbox-k", "lyrics"));
            b.appendChild(el("div", "h3e-chat-text", s.lines.join("\n")));
        }
        // No Accept. A song card is a MEASUREMENT, and nothing about the plan
        // changes because you read it. The bar grid is the trustworthy part and
        // the user should see it before anything is written.
        // MV is not hand-tie. `run()` refuses pin_mech=hand_tie together with
        // master_audio_file (h3_ref_chain.py), so offering Lay out while hand_tie
        // is selected offers a button that cannot work. Say why on the card
        // instead -- and do NOT switch pin_mech for the user.
        const readBars = () => String(barInput.value || "")
            .split(/[^0-9]+/).map((x) => parseInt(x, 10))
            .filter((n) => Number.isFinite(n) && n > 0);
        if (String(widgetByName(node, "pin_mech")?.value || "").trim().startsWith("hand_tie")) {
            b.appendChild(el("div", "h3e-note h3e-note-error",
                "A music video plays over master_audio_file, which hand-tie "
                + "does not take. Set pin_mech to auto to lay out an MV."));
        } else {
            c.acts.appendChild(button("Lay out", "Place the cuts on the bars "
                + "you confirmed. No model call — this is arithmetic, and it "
                + "tells you the shape of the film before you write a word of it.",
                () => solveMv(songForCard, readBars())));
        }
        c.acts.appendChild(button("Propose the film", "Skip the layout and ask "
            + "for a film cut to this song in one go — the writer chooses its "
            + "own lengths, which puts the cuts off the bar.", () => {
                draft.style.display = "none";
                draftList.textContent = "";
                sendCanned("develop", scenePrompt(`propose a music video cut to this song. `
                    + `Sections: ${readBars().map((x) => `bar ${x}`).join(", ") || "none yet"}.`
                    + ` Nobody speaks: the song carries it.`));
            }));
        c.acts.appendChild(button("Close", "Dismiss this card",
            () => { draft.style.display = "none"; draftList.textContent = ""; }));
    }

    /** POST stage:solve and render what comes back. No model call happens. */
    async function solveMv(songFile, bars) {
        if (busy) return;
        setBusy(true);
        try {
            const r = await fetch(PLAN_URL, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    stage: "solve",
                    song_file: songFile,
                    sections: bars.map((n) => ({ bar: n })),
                }),
            });
            const j = await r.json();
            if (!j.ok || !j.skeleton) {
                say((j.errors || []).join("\n") || j.error || "could not lay out", "error");
                return;
            }
            renderSkeletonCard(j.skeleton);
        } catch (e) {
            say(String(e), "error");
        } finally {
            setBusy(false);
        }
    }

    function renderSkeletonCard(sk) {
        const c = cardShell("plan", "LAYOUT",
            `${sk.hops.length} hop(s)`);
        const b = c.bodyEl;
        for (const [k, v] of [
            ["offset", `${sk.master_audio_start_s ?? 0} s into the song`],
            ["worst cut", `${sk.worst_cut_f ?? "?"} f`],
            ["film", sk.end_s ? `${Math.floor(sk.end_s / 60)}:${String(Math.round(sk.end_s % 60)).padStart(2, "0")}` : ""],
        ]) {
            const row = field(k, v);
            if (row) b.appendChild(row);
        }
        b.appendChild(el("div", "h3e-cardbox-k", "hops — the solver owns these"));
        for (const [i, h] of (sk.hops || []).entries()) {
            b.appendChild(el("div", "h3e-cardbox-row h3e-mv-hop",
                `${String(i + 1).padStart(2, "0")} ${h.kind === "R" ? "R" : "C"} `
                + `${h.duration || "?"}${h.section != null ? ` · ${h.section_kind || "section"} ${Number(h.section) + 1}` : ""}`));
        }
        b.appendChild(el("div", "h3e-note h3e-note-hint",
            "Hop count, each length and the restarts are the solver's. Write "
            + "beats fills the words only — a writer that picks its own lengths "
            + "puts every cut off the bar."));
        c.acts.appendChild(button("Write beats", "Fill this layout with beats.",
            () => {
                draft.style.display = "none";
                draftList.textContent = "";
                sendCanned("develop", scenePrompt("write the beats for this layout"), { skeleton: sk });
            }));
        c.acts.appendChild(button("Close", "Dismiss this card",
            () => { draft.style.display = "none"; draftList.textContent = ""; }));
    }

    function renderEditCard(j, note) {
        const c = cardShell("edit", "EDIT",
            (j.diffs || []).length ? `${j.diffs.length} shot(s)` : "");
        const b = c.bodyEl;
        for (const d of (j.diffs || [])) {
            b.appendChild(el("div", "h3e-cardbox-k",
                `hop ${d.hop} · ${d.shot_id}`));
            // Word-level diff, so the user sees what the edit DID rather than
            // two paragraphs and a hunch.
            if (d.before) {
                const before = el("div", "h3e-diff-before", d.before);
                b.appendChild(before);
            }
            if (d.after) b.appendChild(el("div", "h3e-diff-after", d.after));
            const rem = (d.diff?.removed || []);
            const add = (d.diff?.added || []);
            if (rem.length || add.length) {
                const bits = [];
                if (rem.length) bits.push(`− ${rem.join(" ")}`);
                if (add.length) bits.push(`+ ${add.join(" ")}`);
                b.appendChild(el("div", "h3e-diff-words", bits.join("   ")));
            }
        }
        if (note) b.appendChild(el("div", "h3e-cardbox-row", note));
c.acts.appendChild(button("Accept edit",
              "Put these shots on the cards. Every other shot is untouched.",
              () => {
                  // The card already shows before and after, so this is the last
                  // press: a second Accept under it read as a second question.
                  showDraft(j.shot_plan || "", j.ref_plan || "", j);
                  acceptDraft({ stay: true });
              }));
        c.acts.appendChild(button("Discard", "Keep the cards as they are",
            () => { draft.style.display = "none"; draftList.textContent = ""; }));
    }

    // Only reach the network when the section is actually opened. A panel that
    // probes a server on every node creation would make every canvas load wait
    // on a timeout for people who never use this. Re-probe whenever Settings
    // or the tab is re-opened so a writer killed by a render flips Start back on.
    let loaded = false;
    root.addEventListener("toggle", () => {
        if (root.open) {
            loaded = true;
            loadConn(false);
        }
    });
    cog.addEventListener("toggle", () => {
        if (cog.open) {
            loaded = true;
            loadConn(false);
        }
    });

    brief.addEventListener("input", () => remember(BRIEF_PROP, brief.value));
    hops.addEventListener("input", () => remember(HOPS_PROP, hops.value));

    /** Put back whatever this node was holding. Safe to call more than once. */
    function restore() {
        const p = props();
        if (typeof p[BRIEF_PROP] === "string" && !brief.value) {
            brief.value = p[BRIEF_PROP];
        }
        const d = p[DRAFT_PROP];
        if (!pending && d && (d.shot || d.ref)) showDraft(d.shot, d.ref, d.extra);
        // The thread and the accepted proposal. Properties arrive with the
        // workflow AFTER the mount, so this is the only place they can be put
        // back -- without it a reload drops the whole conversation and the
        // accepted proposal, and the writer starts from nothing.
        paintThread();
    }
    restore();

    return {
        root,
        restore,
        setBrief(text, { hops: hopVal } = {}) {
            if (text != null) {
                brief.value = String(text);
                remember(BRIEF_PROP, brief.value);
            }
            if (hopVal != null && Number.isFinite(Number(hopVal))) {
                hops.value = String(Math.max(1, Math.min(24, Number(hopVal))));
                remember(HOPS_PROP, hops.value);
            }
        },
        refreshIfLoaded() {
            if (loaded) loadConn(false);
        },
        syncHops() {
            // A hop count the user typed is an instruction, not a stale value:
            // writing four hops against a six-shot plan is a normal thing to
            // want. Only follow the plan when nothing has been chosen here.
            const saved = props()[HOPS_PROP];
            if (saved) {
                hops.value = String(saved);
                return;
            }
            hops.value = String(hopCount?.() || hops.value || 3);
        },
    };
}
