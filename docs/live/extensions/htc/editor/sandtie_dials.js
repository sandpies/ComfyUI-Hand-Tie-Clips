/* SANDTIE DIALS (js/editor/sandtie_dials.js)
 *
 * Categorized 19-dial popovers, quick search, combo drawer, performance cards,
 * writer server settings, and favorite pins — lazy-mounted when the drawer opens
 * (or directly inside the standalone SandTiePromptRig studio modal).
 */
import { el, button, widgetByName } from "./widget_utils.js";
import { buildStyleControls, pushStyle } from "./steer_style.js";
import {
    HTC_STARTABLE,
    LLM_URL,
    SANDTIE_PRESET_URL,
    USER_COMBOS_LS,
    FOCUS_MODE_LS,
    BUILTIN_DIAL_COMBOS,
    ALL_DIAL_KEYS,
    PRIMARY_DIALS,
    SECONDARY_DIALS,
    PERF_LEVEL_SPEC,
    FOCUS_MODES,
    getSharedCatalog,
    getSharedStatus,
    parseMultiValue,
    applyComboToFlavors,
    serializeMultiValue,
    parseAspectSpec,
    normPerfVal,
    normalizePerfFlavors,
    perfWeightOf,
    domainsMatch,
    readRefPlanDoc,
    loadPinnedDials,
    savePinnedDials,
} from "./sandtie_state.js";

const MSEL_STYLE_ID = "h3e-sandtie-msel-style";
const MSEL_CSS = `
/* -- SandTie PromptRig: multi-select popovers, R2 cards, strip & drawer --- */
.h3st-shell { display: flex; flex-direction: column; gap: 8px; }
.h3st-head { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; justify-content: space-between; }
.h3st-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.h3st-sw-bar {
    display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
    padding: 5px 8px; background: var(--htc-sunken, var(--h3-sunken));
    border: 1px solid var(--htc-border-soft, var(--h3-border-soft));
    border-radius: var(--htc-radius-sm, var(--h3-radius-sm));
}
.h3st-sw {
    display: inline-flex; align-items: center; gap: 4px; cursor: pointer; user-select: none;
    font-size: var(--htc-fs-sm, var(--h3-fs-sm)); color: var(--htc-text, var(--h3-text));
    padding: 2px 5px; border-radius: 3px;
}
.h3st-sw:hover { background: rgba(255,255,255,0.04); }
.h3st-sw input { width: auto; margin: 0; accent-color: var(--htc-accent, var(--h3-accent)); cursor: pointer; }
.h3st-grid-primary {
    display: grid; grid-template-columns: repeat(auto-fill, minmax(185px, 1fr)); gap: 5px;
}
.h3st-drawer {
    padding: 8px; background: var(--htc-sunken, var(--h3-sunken));
    border: 1px solid var(--htc-border-soft, var(--h3-border-soft));
    border-radius: var(--htc-radius, var(--h3-radius));
    display: flex; flex-direction: column; gap: 6px;
}
.h3st-drawer[hidden] { display: none !important; }
.h3st-bible {
    padding: 8px; background: var(--htc-sunken, var(--h3-sunken));
    border: 1px solid var(--htc-border, var(--h3-border));
    border-radius: var(--htc-radius, var(--h3-radius));
    display: flex; flex-direction: column; gap: 6px;
}
.h3st-bible-grid {
    display: grid; grid-template-columns: repeat(auto-fill, minmax(235px, 1fr));
    gap: 6px; max-height: 250px; overflow-y: auto; scrollbar-width: thin;
}
.h3st-bcard {
    background: var(--htc-panel, var(--h3-panel));
    border: 1px solid var(--htc-border, var(--h3-border));
    border-radius: var(--htc-radius-sm, var(--h3-radius-sm));
    padding: 6px; display: flex; flex-direction: column; gap: 4px;
}
.h3st-bcard.h3st-bwired {
    border-color: color-mix(in srgb, var(--htc-accent, var(--h3-accent)) 75%, var(--htc-border, var(--h3-border)));
    background: color-mix(in srgb, var(--htc-accent, var(--h3-accent)) 6%, var(--htc-panel, var(--h3-panel)));
}
.h3st-btop { display: flex; gap: 7px; align-items: center; }
.h3st-bthumb {
    width: 40px; height: 40px; flex: 0 0 40px; border-radius: 3px;
    object-fit: cover; background: #181a20; border: 1px solid var(--htc-border, var(--h3-border));
    display: flex; align-items: center; justify-content: center;
    font-size: 10px; font-weight: 700; color: var(--htc-accent, var(--h3-accent));
}
.h3st-bdesc {
    font-size: 10.5px; color: var(--htc-muted, var(--h3-muted));
    display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
}
.h3st-pill {
    display: inline-flex; align-items: center; gap: 4px; padding: 2px 6px;
    border-radius: 3px; font-size: 10.5px; font-weight: 600;
    border: 1px solid var(--htc-border, var(--h3-border));
    background: var(--htc-sunken, var(--h3-sunken)); color: var(--htc-muted, var(--h3-muted));
}
.h3st-pill-accent {
    border-color: color-mix(in srgb, var(--htc-accent, var(--h3-accent)) 55%, transparent);
    background: color-mix(in srgb, var(--htc-accent, var(--h3-accent)) 12%, transparent);
    color: var(--htc-accent, var(--h3-accent));
}
.h3st-pill-ok {
    border-color: color-mix(in srgb, var(--htc-ok, var(--h3-ok)) 50%, transparent);
    background: color-mix(in srgb, var(--htc-ok, var(--h3-ok)) 14%, transparent);
    color: var(--htc-ok, var(--h3-ok));
}
.h3st-pill-warn {
    border-color: color-mix(in srgb, var(--htc-warn, var(--h3-warn)) 65%, transparent);
    background: color-mix(in srgb, var(--htc-warn, var(--h3-warn)) 16%, transparent);
    color: var(--htc-warn, var(--h3-warn)); cursor: pointer;
}
.h3st-chips {
    display: inline-flex; align-items: center; gap: 3px;
    background: var(--htc-sunken, var(--h3-sunken));
    border: 1px solid var(--htc-border-soft, var(--h3-border-soft));
    border-radius: 3px; padding: 2px 4px;
}
.h3st-chips-lbl { font-size: 10px; font-weight: 700; letter-spacing: 0.05em; color: var(--htc-muted, var(--h3-muted)); padding: 0 3px; }
.h3st-chip-on {
    border-color: var(--htc-accent, var(--h3-accent)) !important;
    color: var(--htc-accent, var(--h3-accent)) !important;
    background: color-mix(in srgb, var(--htc-accent, var(--h3-accent)) 12%, transparent) !important;
}
.h3st-perf-box {
    padding: 7px 8px; background: var(--htc-sunken, var(--h3-sunken));
    border: 1px solid var(--htc-border-soft, var(--h3-border-soft));
    border-radius: var(--htc-radius, var(--h3-radius));
    display: flex; flex-direction: column; gap: 6px;
}
.h3st-perf-grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(175px, 1fr)); gap: 6px;
}
.h3st-pcard {
    background: var(--htc-panel, var(--h3-panel));
    border: 1px solid var(--htc-border-soft, var(--h3-border-soft));
    border-radius: var(--htc-radius-sm, var(--h3-radius-sm));
    padding: 6px 7px; display: flex; flex-direction: column; gap: 4px;
}
.h3st-pcard.is-non-zero { border-color: color-mix(in srgb, var(--htc-accent, var(--h3-accent)) 42%, transparent); }
.h3st-pcard-top { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
.h3st-ptit { font-size: 10px; font-weight: 800; letter-spacing: 0.08em; text-transform: uppercase; color: var(--htc-muted, var(--h3-muted)); }
.h3st-pval { font-size: 10px; font-weight: 700; font-family: ui-monospace, Consolas, monospace; color: var(--htc-accent, var(--h3-accent)); }
.h3st-psteps { display: flex; gap: 2px; flex-wrap: nowrap; }
.h3e-root .h3st-pbtn {
    flex: 1 1 0; min-width: 0; padding: 3px 2px; font-size: 10px; font-weight: 600;
    background: var(--htc-sunken, var(--h3-sunken)); color: var(--htc-muted, var(--h3-muted));
    border: 1px solid var(--htc-border, var(--h3-border)); border-radius: 2px;
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.h3e-root .h3st-pbtn:hover { color: var(--htc-text, var(--h3-text)); border-color: color-mix(in srgb, var(--htc-accent, var(--h3-accent)) 50%, transparent); }
.h3e-root .h3st-pbtn.h3st-chip-on {
    border-color: var(--htc-accent, var(--h3-accent));
    background: color-mix(in srgb, var(--htc-accent, var(--h3-accent)) 16%, transparent);
    color: var(--htc-accent, var(--h3-accent));
}
.h3st-pdesc { font-size: 10px; color: var(--htc-faint, var(--h3-faint)); line-height: 1.25; }
.h3st-aux-row {
    display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
    padding-top: 4px; border-top: 1px solid var(--htc-border-soft, var(--h3-border-soft));
}

.h3e-msel { position: relative; flex: 1 1 170px; min-width: 140px; display: inline-flex; }
.h3e-root .h3e-msel-btn {
    width: 100%; display: flex; align-items: center; justify-content: space-between;
    gap: 5px; padding: 5px 7px; background: var(--htc-sunken, var(--h3-sunken));
    border: 1px solid var(--htc-border, var(--h3-border));
    border-radius: var(--htc-radius-sm, var(--h3-radius-sm));
    color: var(--htc-text, var(--h3-text)); font-size: var(--htc-fs-sm, var(--h3-fs-sm)); text-align: left; overflow: hidden;
}
.h3e-root .h3e-msel-btn:hover,
.h3e-msel.h3e-msel-open > .h3e-msel-btn { border-color: color-mix(in srgb, var(--htc-accent, var(--h3-accent)) 65%, var(--htc-border, var(--h3-border))); }
.h3e-msel.h3e-msel-active > .h3e-msel-btn {
    border-color: color-mix(in srgb, var(--htc-accent, var(--h3-accent)) 85%, var(--htc-border, var(--h3-border)));
    background: color-mix(in srgb, var(--htc-accent, var(--h3-accent)) 9%, var(--htc-sunken, var(--h3-sunken)));
}
.h3e-msel-txt { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.h3e-msel-badge {
    flex: 0 0 auto; background: var(--htc-accent, var(--h3-accent)); color: var(--htc-on-accent, var(--h3-on-accent));
    font-size: var(--htc-fs-xs, var(--h3-fs-xs)); font-weight: 700; padding: 0 5px; border-radius: 2px; line-height: 1.4;
}
.h3e-msel-caret { flex: 0 0 auto; color: var(--htc-faint, var(--h3-faint)); font-size: var(--htc-fs-xs, var(--h3-fs-xs)); line-height: 1; }
.h3e-msel-pop {
    position: absolute; top: calc(100% + 3px); left: 0; z-index: 60;
    min-width: min(310px, 85vw); max-width: min(460px, 92vw); width: max-content;
    background: var(--htc-panel, var(--h3-panel));
    border: 1px solid color-mix(in srgb, var(--htc-accent, var(--h3-accent)) 55%, var(--htc-border, var(--h3-border)));
    border-radius: var(--htc-radius, var(--h3-radius)); box-shadow: 0 10px 28px rgba(0,0,0,0.72);
    display: flex; flex-direction: column; overflow: hidden;
}
.h3e-msel [hidden],
.h3e-msel-pop[hidden],
.h3e-msel-item[hidden],
.h3e-msel-grp[hidden] { display: none !important; }
.h3e-msel-pop.h3e-msel-right { left: auto; right: 0; }
.h3e-msel-pop.h3e-msel-up { top: auto; bottom: calc(100% + 3px); }
.h3e-msel-head {
    display: flex; align-items: center; gap: 4px; padding: 5px 6px;
    background: var(--htc-bg, var(--h3-bg)); border-bottom: 1px solid var(--htc-border-soft, var(--h3-border-soft));
}
.h3e-root .h3e-msel-search { flex: 1 1 auto; min-width: 90px; font-size: var(--htc-fs-sm, var(--h3-fs-sm)); padding: 3px 6px; }
.h3e-root .h3e-msel-mode,
.h3e-root .h3e-msel-clear {
    flex: 0 0 auto; display: inline-flex; align-items: center; justify-content: center;
    line-height: 1.1; font-size: var(--htc-fs-xs, var(--h3-fs-xs)); padding: 3px 6px;
}
.h3e-root .h3e-msel-mode.h3e-on {
    border-color: var(--htc-accent, var(--h3-accent)); color: var(--htc-accent, var(--h3-accent));
    background: color-mix(in srgb, var(--htc-accent, var(--h3-accent)) 14%, var(--htc-panel, var(--h3-panel)));
}
.h3e-msel-sub {
    padding: 3px 8px; font-size: var(--htc-fs-xs, var(--h3-fs-xs)); color: var(--htc-muted, var(--h3-muted));
    background: var(--htc-sunken, var(--h3-sunken)); border-bottom: 1px solid var(--htc-border-soft, var(--h3-border-soft));
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.h3e-msel-list { max-height: 290px; overflow-y: auto; overflow-x: hidden; scrollbar-width: thin; padding: 3px 0; }
.h3e-msel-grp {
    padding: 5px 8px 2px; font-size: var(--htc-fs-xs, var(--h3-fs-xs)); font-weight: 700;
    letter-spacing: 0.06em; text-transform: uppercase; color: var(--htc-accent, var(--h3-accent));
    background: color-mix(in srgb, var(--htc-bg, var(--h3-bg)) 60%, transparent);
    border-top: 1px solid var(--htc-border-soft, var(--h3-border-soft));
}
.h3e-msel-grp:first-child { border-top: 0; }
.h3e-msel-item {
    display: flex; align-items: center; gap: 6px; padding: 4px 8px;
    font-size: var(--htc-fs-sm, var(--h3-fs-sm)); color: var(--htc-text, var(--h3-text)); cursor: pointer; user-select: none;
    content-visibility: auto; contain-intrinsic-size: auto 26px;
}
.h3e-msel-item:hover { background: color-mix(in srgb, var(--htc-accent, var(--h3-accent)) 12%, var(--htc-panel, var(--h3-panel))); }
.h3e-msel-item.h3e-msel-checked { background: color-mix(in srgb, var(--htc-accent, var(--h3-accent)) 18%, var(--htc-panel, var(--h3-panel))); }
.h3e-root .h3e-msel-item input[type="checkbox"] { width: auto; margin: 0; flex: 0 0 auto; accent-color: var(--htc-accent, var(--h3-accent)); cursor: pointer; }
.h3e-msel-ord {
    flex: 0 0 auto; min-width: 18px; height: 16px; padding: 0 4px; border-radius: 2px;
    background: var(--htc-accent, var(--h3-accent)); color: var(--htc-on-accent, var(--h3-on-accent));
    font-size: var(--htc-fs-xs, var(--h3-fs-xs)); font-weight: 700;
    display: inline-flex; align-items: center; justify-content: center; line-height: 1;
}
.h3e-msel-ord:empty { display: none; }
.h3e-msel-lbl { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.h3e-msel-tag {
    flex: 0 0 auto; font-size: 9.5px; font-weight: 700; padding: 1px 4px; border-radius: 2px;
    border: 1px solid var(--htc-border, var(--h3-border)); color: var(--htc-muted, var(--h3-muted)); background: var(--htc-bg, var(--h3-bg));
}
.h3e-msel-tag.asp-916 { color: #7dd3fc; border-color: rgba(125,211,252,0.45); background: rgba(14,116,144,0.22); }
.h3e-msel-tag.asp-169 { color: #fcd34d; border-color: rgba(252,211,77,0.45); background: rgba(180,83,9,0.22); }
.h3e-msel-tag.cam-tag { color: #d8b4fe; border-color: rgba(216,180,254,0.42); background: rgba(107,33,168,0.22); }
.h3e-msel-tag.dur-tag { color: #a7f3d0; border-color: rgba(95,191,122,0.4); background: rgba(16,85,55,0.22); }
.h3e-msel-tag.cat-tag { color: #fda4af; border-color: rgba(253,164,175,0.4); background: rgba(136,19,55,0.22); }
.h3e-root select.h3e-msel-dom { background: var(--htc-panel, var(--h3-panel)); color: inherit; }
.h3st-vdrop {
    position: relative; width: 72px; height: 42px; flex: 0 0 72px;
    border: 1px dashed var(--htc-border, var(--h3-border));
    border-radius: var(--htc-radius-sm, var(--h3-radius-sm));
    background: var(--htc-panel, var(--h3-panel)); color: var(--htc-muted, var(--h3-muted));
    display: flex; align-items: center; justify-content: center;
    text-align: center; cursor: pointer; overflow: hidden; user-select: none;
    transition: border-color 0.15s ease, background 0.15s ease;
}
.h3st-vdrop:hover,
.h3st-drawer.is-dragover .h3st-vdrop,
.h3st-vdrop.is-dragover {
    border-color: var(--htc-accent, var(--h3-accent));
    background: color-mix(in srgb, var(--htc-accent, var(--h3-accent)) 12%, var(--htc-panel, var(--h3-panel)));
    color: var(--htc-text, var(--h3-text));
}
.h3st-drawer.is-dragover {
    border-color: var(--htc-accent, var(--h3-accent));
    background: color-mix(in srgb, var(--htc-accent, var(--h3-accent)) 6%, var(--htc-sunken, var(--h3-sunken)));
}
.h3st-vdrop video { width: 100%; height: 100%; object-fit: cover; display: block; }
.h3st-vdrop-hint { font-size: 9.5px; line-height: 1.15; padding: 2px 4px; white-space: pre-line; }
.h3st-qsearch-wrap { position: relative; flex: 1 1 260px; min-width: 180px; }
.h3st-qsearch-inp { width: 100%; font-size: var(--htc-fs-sm, var(--h3-fs-sm)); padding: 4px 8px; }
.h3st-qsearch-drop {
    position: absolute; left: 0; right: 0; top: calc(100% + 3px); z-index: 90;
    background: var(--htc-panel, var(--h3-panel)); border: 1px solid var(--htc-accent, var(--h3-accent)); border-radius: 7px;
    max-height: 260px; overflow-y: auto; box-shadow: 0 10px 28px rgba(0,0,0,0.65);
}
.h3st-qsearch-item {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    padding: 6px 9px; border-bottom: 1px solid var(--htc-border-soft, var(--h3-border-soft)); cursor: pointer;
    font-size: var(--htc-fs-sm, var(--h3-fs-sm)); color: var(--htc-text, var(--h3-text));
}
.h3st-qsearch-item:hover { background: color-mix(in srgb, var(--htc-accent, var(--h3-accent)) 14%, var(--htc-panel, var(--h3-panel))); }
.h3st-qbadge {
    flex: 0 0 auto; font-size: 9.5px; font-weight: 700; text-transform: uppercase;
    padding: 1px 5px; border-radius: 4px; background: var(--htc-sunken, var(--h3-sunken));
    color: var(--htc-muted, var(--h3-muted)); border: 1px solid var(--htc-border-soft, var(--h3-border-soft));
}
.h3st-qbadge.is-combo { color: var(--htc-accent, var(--h3-accent)); border-color: color-mix(in srgb, var(--htc-accent, var(--h3-accent)) 45%, transparent); }
.h3st-qbadge.is-fx { color: #f472b6; border-color: rgba(244,114,182,0.4); }
.h3st-qbadge.is-style { color: #38bdf8; border-color: rgba(56,189,248,0.4); }
.h3st-combo-drawer {
    background: var(--htc-sunken, var(--h3-sunken));
    border: 1px solid var(--htc-border-soft, var(--h3-border-soft));
    border-radius: 7px; padding: 8px; display: flex; flex-direction: column; gap: 6px;
}
.h3st-combo-grid {
    display: grid; grid-template-columns: repeat(auto-fill, minmax(230px, 1fr));
    gap: 5px; max-height: 210px; overflow-y: auto; scrollbar-width: thin; padding-right: 2px;
}
.h3st-combo-card {
    display: flex; align-items: flex-start; justify-content: space-between; gap: 6px;
    background: var(--htc-panel, var(--h3-panel));
    border: 1px solid var(--htc-border-soft, var(--h3-border-soft)); border-radius: 6px;
    padding: 6px 8px; cursor: pointer; text-align: left; color: var(--htc-text, var(--h3-text));
    font-size: 11px; line-height: 1.28; transition: border-color 0.12s;
}
.h3st-combo-card:hover {
    border-color: var(--htc-accent, var(--h3-accent));
    background: color-mix(in srgb, var(--htc-accent, var(--h3-accent)) 10%, var(--htc-panel, var(--h3-panel)));
}
.h3st-combo-card.is-active {
    border-color: var(--htc-accent, var(--h3-accent));
    box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--htc-accent, var(--h3-accent)) 40%, transparent);
}
.h3st-guard-pill {
    font-size: 10.5px; padding: 2px 7px; border-radius: 999px;
    color: var(--htc-ok, #34d399);
    background: color-mix(in srgb, var(--htc-ok, #34d399) 12%, transparent);
    border: 1px solid color-mix(in srgb, var(--htc-ok, #34d399) 35%, transparent);
    margin-left: auto;
}

/* -- Summary strip & slide-over drawer (Standard tab) ------------------- */
.h3st-opt-strip {
    display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
    padding: 8px 10px; min-height: 44px; max-height: 92px; overflow: hidden;
    border-radius: var(--htc-radius-sm, var(--h3-radius-sm, 4px));
    border: 1px solid color-mix(in srgb, var(--htc-accent, var(--h3-accent, #e8ff47)) 45%, var(--htc-border, var(--h3-border, #2a2a2a)));
    background: color-mix(in srgb, var(--htc-accent, var(--h3-accent, #e8ff47)) 6%, var(--htc-panel, var(--h3-panel, #111111)));
}
.h3st-opt-strip-left {
    display: flex; align-items: center; gap: 6px; flex-wrap: wrap; flex: 1 1 auto; min-width: 0;
}
.h3st-opt-strip-right {
    display: flex; align-items: center; gap: 6px; flex: 0 0 auto;
}
.h3st-opt-chip {
    display: inline-flex; align-items: center; gap: 4px; padding: 2px 7px;
    border-radius: 3px; font-size: 11px; line-height: 1.25; cursor: pointer;
    border: 1px solid var(--htc-border, var(--h3-border, #2a2a2a));
    background: var(--htc-sunken, var(--h3-sunken, #0d0d0d));
    color: var(--htc-text, var(--h3-text, #e8e8e8));
    max-width: 190px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.h3st-opt-chip:hover {
    border-color: var(--htc-accent, var(--h3-accent, #e8ff47));
}
.h3st-opt-chip.is-hi {
    border-color: color-mix(in srgb, var(--htc-accent, var(--h3-accent, #e8ff47)) 65%, var(--htc-border, var(--h3-border, #2a2a2a)));
    color: var(--htc-accent, var(--h3-accent, #e8ff47));
}
.h3st-opt-drawer-backdrop {
    position: absolute; inset: 0; z-index: 59;
    background: rgba(0, 0, 0, 0.45);
}
.h3st-opt-drawer-backdrop[hidden] { display: none !important; }
.h3st-opt-drawer {
    position: absolute; top: 0; right: 0; bottom: 0; width: min(760px, 94%); z-index: 60;
    background: var(--htc-panel, var(--h3-panel, #111111));
    border-left: 2px solid var(--htc-accent, var(--h3-accent, #e8ff47));
    box-shadow: -14px 0 36px rgba(0, 0, 0, 0.55);
    padding: 12px; display: flex; flex-direction: column; gap: 10px; overflow-y: auto;
}
.h3st-opt-drawer[hidden] { display: none !important; }
.h3st-opt-drawer-head {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    padding-bottom: 8px; border-bottom: 1px solid var(--htc-border-soft, var(--h3-border-soft, #1c1c1c));
    position: sticky; top: -12px; z-index: 2;
    background: var(--htc-panel, var(--h3-panel, #111111)); padding-top: 2px;
}
.h3st-opt-drawer-body { display: flex; flex-direction: column; gap: 8px; min-height: 0; }
`;

export function ensureMselStyle() {
    let st = document.getElementById(MSEL_STYLE_ID);
    if (!st) {
        st = document.createElement("style");
        st.id = MSEL_STYLE_ID;
        document.head.appendChild(st);
    }
    if (st.textContent !== MSEL_CSS) st.textContent = MSEL_CSS;
}

export function createDialDeck(ctx) {
    const {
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
        getBrief,
        setBrief,
        getPlan,
        setPlan,
        getBlock,
        setBlock,
        syncBlockToSimplePrompt,
        updateTelemetry,
        syncAllWidgets,
        refreshStatus,
        onToggleClipDrawer,
        setClipDrawerOpen,
        onSummarySync,
    } = ctx;

    ensureMselStyle();

    const deckFrag = document.createDocumentFragment();

    // 1. Header bar (Brand + Combos + Smart Actions)
    const headRow = el("div", "h3st-head");
    const brandLeft = el("div", "h3st-row");
    const brandTitle = el("strong", null, "⌖ SandTie Scribe");
    brandTitle.style.color = "var(--htc-text, var(--h3-text))";
    const activeCountPill = el("span", "h3st-pill", "0 active");
    brandLeft.append(brandTitle, activeCountPill);

    const comboSel = el("select", "h3e-select");
    comboSel.style.display = "none";
    comboSel.title = "Load a built-in or saved SandTie preset combo";
    let activeComboId = flavors._active_combo_id || "";

    // Shown by the Combos button; filled in 1C below.
    const comboDrawer = el("div", "h3st-combo-drawer");
    comboDrawer.hidden = true;
    const comboDrawerBtn = button(`⚡ Combos (${BUILTIN_DIAL_COMBOS.length})`, "Browse categorized built-in & saved SandTie combos", () => {
        const open = comboDrawer.hidden;
        comboDrawer.hidden = !open;
        comboDrawerBtn.classList.toggle("h3st-chip-on", open);
        if (open) {
            renderComboDrawer();
            comboFilterInp.focus();
        }
    });
    const saveComboBtn = button("+ Save", "Save active dials as a custom combo", saveUserCombo);
    const delComboBtn = button("×", "Delete selected saved combo", deleteUserCombo);
    const surpriseBtn = button("Surprise Roll", "Domain-locked & aspect-safe creative roll (excludes multi-hop-only join rigs)", runSurpriseRoll);
    const directorBtn = button("🎬 Director Vision", "Surgically recommend 3 cohesive scene/style/camera treatments around your brief & locked dials", runDirectorVision, "h3e-btn h3e-btn-accent");
    const matchBtn = button("Match Dials", "Analyze brief text & wired refs to pick fitting dials automatically", runMatchDials);
    const briefBtn = button("Compose Brief", "Draft a clean descriptive brief from wired Reference Bible & active dials", runComposeBrief);
    const resetBtn = button("Reset", "Reset all 19 dials (keeps switches & brief)", resetAllDials);

    const headRight = el("div", "h3st-row");
    headRight.append(comboSel, comboDrawerBtn, saveComboBtn, delComboBtn, surpriseBtn, directorBtn, matchBtn, briefBtn, resetBtn);
    headRow.append(brandLeft, headRight);

    // 1B. Global Quick-Search (all Combos + all 19 Dials in one box)
    const quickSearchRow = el("div", "h3st-row");
    const qSearchWrap = el("div", "h3st-qsearch-wrap");
    const qSearchInp = el("input", "h3e-writer-brief h3st-qsearch-inp");
    qSearchInp.type = "text";
    qSearchInp.placeholder = `🔍 Quick-Search ${BUILTIN_DIAL_COMBOS.length} Combos + 19 Dials (triptych, GTA, polaroid, rotoscope, POV, K-Pop)…`;
    const qSearchDrop = el("div", "h3st-qsearch-drop");
    qSearchDrop.hidden = true;
    qSearchWrap.append(qSearchInp, qSearchDrop);
    quickSearchRow.appendChild(qSearchWrap);

    function renderQuickSearch() {
        const q = (qSearchInp.value || "").trim().toLowerCase();
        qSearchDrop.textContent = "";
        if (!q) {
            qSearchDrop.hidden = true;
            return;
        }
        const hits = [];
        let userList = [];
        try { userList = JSON.parse(localStorage.getItem(USER_COMBOS_LS) || "[]"); } catch {}
        for (const c of [...userList, ...BUILTIN_DIAL_COMBOS]) {
            const hay = `${c.label || ""} ${c.id || ""} ${Object.values(c.values || {}).join(" ")}`.toLowerCase();
            if (hay.includes(q)) {
                hits.push({
                    kind: "combo",
                    badge: c.id.startsWith("user_") ? "SAVED" : "COMBO",
                    label: c.label,
                    apply: () => {
                        activeComboId = c.id;
                        flavors._active_combo_id = c.id;
                        comboSel.value = c.id;
                        applyComboValues(c.values);
                    },
                });
            }
            if (hits.length >= 8) break;
        }
        const allCatalog = getSharedCatalog() || {};
        for (const dk of ALL_DIAL_KEYS) {
            const opts = Array.isArray(allCatalog[dk]) ? allCatalog[dk] : [];
            for (const opt of opts) {
                const hay = `${opt.label || ""} ${opt.id || ""} ${opt.group || ""} ${opt.rule || ""}`.toLowerCase();
                if (hay.includes(q)) {
                    hits.push({
                        kind: dk,
                        badge: dk.toUpperCase(),
                        label: `${opt.label || opt.id}`,
                        apply: () => {
                            pushUndoSnapshot();
                            const cur = parseMultiValue(flavors[dk]);
                            if (!cur.includes(opt.id)) cur.push(opt.id);
                            flavors[dk] = cur.join(", ");
                            if (SECONDARY_DIALS.some(([sk]) => sk === dk) && secondaryDrawer.hidden) {
                                secondaryDrawer.hidden = false;
                                updateTrayButton();
                            }
                            persistFlavors();
                            syncAllWidgets();
                        },
                    });
                }
                if (hits.length >= 18) break;
            }
            if (hits.length >= 18) break;
        }
        if (!hits.length) {
            const empty = el("div", "h3st-qsearch-item", "No matching combo or dial option.");
            empty.style.color = "var(--htc-muted, var(--h3-muted))";
            qSearchDrop.appendChild(empty);
        } else {
            for (const h of hits.slice(0, 14)) {
                const row = el("div", "h3st-qsearch-item");
                const txt = el("span", null, h.label);
                const b = el("span", `h3st-qbadge${h.kind === "combo" ? " is-combo" : h.kind === "fx" ? " is-fx" : h.kind === "style" ? " is-style" : ""}`, h.badge);
                row.append(txt, b);
                row.addEventListener("mousedown", (e) => {
                    e.preventDefault();
                    h.apply();
                    qSearchInp.value = "";
                    qSearchDrop.hidden = true;
                });
                qSearchDrop.appendChild(row);
            }
        }
        qSearchDrop.hidden = false;
    }
    qSearchInp.addEventListener("input", renderQuickSearch);
    qSearchInp.addEventListener("keydown", (e) => {
        if (e.key === "Escape") { qSearchInp.value = ""; qSearchDrop.hidden = true; }
    });
    qSearchInp.addEventListener("blur", () => { setTimeout(() => { qSearchDrop.hidden = true; }, 140); });

    // 1C. Categorized Combo Browser Drawer
    const COMBO_CATS = [
        ["all", "All"],
        ["mv", "⚡ MV / Kinetic"],
        ["game", "🎮 Game UI"],
        ["kpop", "💃 K-Pop / Dance"],
        ["action", "⚔️ Action / Fight"],
        ["cinema", "🎬 Cinema / Drama"],
        ["stage", "🔥 Stage / Explicit"],
        ["saved", "⭐ Saved"],
    ];
    let activeComboCat = "all";
    const comboCatRow = el("div", "h3st-row");
    const comboFilterInp = el("input", "h3e-writer-brief");
    comboFilterInp.type = "text";
    comboFilterInp.style.cssText = "flex:1 1 150px;font-size:var(--h3-fs-xs);padding:3px 7px;";
    comboFilterInp.placeholder = "Filter combos…";
    const comboGrid = el("div", "h3st-combo-grid");
    const comboCatBtns = {};

    function classifyCombo(c) {
        if (c.id.startsWith("user_")) return "saved";
        const id = (c.id || "").toLowerCase();
        const lb = (c.label || "").toLowerCase();
        const vs = c.values || {};
        if (id.includes("_game_") || String(vs.style || "").startsWith("style_game_")) return "game";
        if (id.includes("_editorial_") || id.includes("_mv_") || id.includes("kinetic") || id.includes("optical_mask") || id.includes("print_to_3d") || id.includes("interactive_ui")) return "mv";
        if (id.includes("kpop") || id.includes("duet") || id.includes("dance") || lb.includes("k-pop") || lb.includes("dance")) return "kpop";
        if (vs.combat || id.includes("fight") || id.includes("uber_") || id.includes("boxing") || id.includes("corridor")) return "action";
        if (vs.explicit || vs.fetish || id.includes("stage_") || id.includes("pov_")) return "stage";
        return "cinema";
    }

    function renderComboDrawer() {
        let userList = [];
        try { userList = JSON.parse(localStorage.getItem(USER_COMBOS_LS) || "[]"); } catch {}
        const all = [...userList, ...BUILTIN_DIAL_COMBOS];
        const q = (comboFilterInp.value || "").trim().toLowerCase();
        for (const [ck, b] of Object.entries(comboCatBtns)) {
            b.classList.toggle("h3st-chip-on", ck === activeComboCat);
        }
        comboGrid.textContent = "";
        const filtered = all.filter((c) => {
            if (activeComboCat !== "all" && classifyCombo(c) !== activeComboCat) return false;
            if (!q) return true;
            return `${c.label || ""} ${c.id || ""} ${Object.values(c.values || {}).join(" ")}`.toLowerCase().includes(q);
        });
        if (!filtered.length) {
            comboGrid.appendChild(el("div", "h3e-note", "No combos match this filter."));
            return;
        }
        for (const c of filtered) {
            const card = el("div", `h3st-combo-card${c.id === activeComboId ? " is-active" : ""}`);
            const lbl = el("span", null, c.label);
            card.appendChild(lbl);
            if (c.id.startsWith("user_")) {
                const del = button("×", "Delete saved combo", (e) => {
                    e.stopPropagation();
                    comboSel.value = c.id;
                    deleteUserCombo();
                    renderComboDrawer();
                });
                del.style.padding = "1px 5px";
                card.appendChild(del);
            }
            card.addEventListener("click", () => {
                activeComboId = c.id;
                flavors._active_combo_id = c.id;
                comboSel.value = c.id;
                applyComboValues(c.values);
                comboDrawer.hidden = true;
                comboDrawerBtn.classList.remove("h3st-chip-on");
                renderComboDrawer();
            });
            comboGrid.appendChild(card);
        }
    }

    for (const [ck, clbl] of COMBO_CATS) {
        const b = button(clbl, `Filter combos: ${clbl}`, () => {
            activeComboCat = ck;
            renderComboDrawer();
        });
        comboCatBtns[ck] = b;
        comboCatRow.appendChild(b);
    }
    comboCatRow.appendChild(comboFilterInp);
    comboFilterInp.addEventListener("input", renderComboDrawer);
    comboDrawer.append(comboCatRow, comboGrid);

    // 2. Switches + Writer Status bar
    const swRow = el("div", "h3st-sw-bar");
    function makeSw(key, icon, text, tip) {
        const lbl = el("label", "h3st-sw");
        lbl.title = tip;
        const chk = document.createElement("input");
        chk.type = "checkbox";
        chk.checked = Boolean(flavors[key]);
        chk.addEventListener("change", () => {
            flavors[key] = chk.checked;
            persistFlavors();
        });
        lbl.append(chk, el("span", null, `${icon} ${text}`));
        return { lbl, chk };
    }
    const swTime = makeSw("time_tied", "⏱", "Time-Tied", "Send Shot-Tree & StateLedger blueprint (<shot_blueprint>) to lock cuts, carried attire, and weighted micro-beats");
    const swKinetic = makeSw("kinetic_grip", "⚡", "Kinetic Flow", "Natural weight transfer, grounded hands & smooth beat transitions (yields at calm Motion)");
    const swEye = makeSw("eye_scan", "👁", "Eye Scan", "2.5 MP cached reference scan locking likeness & attire without overriding hop pose");
    const swDouble = makeSw("double_knot", "✧", "Double-Knot", "Pass-2 continuity audit verifying Shot-Tree cuts, carried outfit/orientation, domains, positive English & zero semicolons");
    const swWake = makeSw("wake_writer", "☕", "Auto-Wake", "Auto-start nInfer or basalt when the writer is needed and not running (e.g. after a render freed the card)");
    swWake.lbl.style.fontSize = "11px";

    const cutCountSel = el("select", "h3e-select");
    cutCountSel.style.maxWidth = "96px";
    cutCountSel.title = "Override Shot-Tree cut count (Auto, 1-Take, or 2–4 BPM-snapped cuts)";
    for (const [val, txt] of [["auto", "Cuts: Auto"], ["1", "1-Take"], ["2", "2 Cuts"], ["3", "3 Cuts"], ["4", "4 Cuts"]]) {
        const o = el("option", null, txt);
        o.value = val;
        cutCountSel.appendChild(o);
    }
    cutCountSel.value = flavors.cut_count || "auto";
    cutCountSel.addEventListener("change", () => {
        flavors.cut_count = cutCountSel.value;
        persistFlavors();
    });

    const writerModeSel = el("select", "h3e-select");
    writerModeSel.style.marginLeft = "auto";
    writerModeSel.style.maxWidth = "116px";
    writerModeSel.title = "Writer connection: Local server (any OpenAI-compatible: LM Studio, llama-server, Ollama, KoboldCpp, vLLM), nInfer, or basalt (.basalt packs; unloads itself before a render)";
    for (const [bid, blbl] of [["lmstudio", "Local server"], ["ninfer", "nInfer"], ["basalt", "basalt"]]) {
        const o = el("option", null, blbl);
        o.value = bid;
        writerModeSel.appendChild(o);
    }
    writerModeSel.addEventListener("change", async () => {
        const nextBack = writerModeSel.value;
        const lbl = ({ ninfer: "nInfer", basalt: "basalt" }[nextBack] || "Local server");
        cfgBackSel.value = nextBack;
        cfgPathRow.hidden = !HTC_STARTABLE.has(nextBack);
        statusPill.textContent = `Checking ${lbl}…`;
        statusPill.className = "h3st-pill";
        try {
            await fetch(LLM_URL, {
                method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ backend: nextBack }),
            });
            await Promise.all([
                refreshStatus(false),
                writerCfgDrawer.hidden ? Promise.resolve() : loadWriterSettings(),
            ]);
        } catch (_) {}
    });

    const statusPill = el("span", "h3st-pill", "Checking writer…");
    const startBtn = button("Start", "Launch local nInfer writer server", () => toggleServer("start"));
    const stopBtn = button("Stop", "Stop local writer to free VRAM", () => toggleServer("stop"));
    const cfgBtn = button("⚙", "Configure Writer URL, Model & Server Exe", () => {
        const open = writerCfgDrawer.hidden;
        writerCfgDrawer.hidden = !open;
        cfgBtn.classList.toggle("h3st-chip-on", open);
        if (open) loadWriterSettings();
    });
    swRow.append(swTime.lbl, cutCountSel, swKinetic.lbl, swEye.lbl, swDouble.lbl, writerModeSel, statusPill, startBtn, stopBtn, swWake.lbl, cfgBtn);

    const writerCfgDrawer = el("div", "h3st-drawer");
    writerCfgDrawer.hidden = true;
    const cfgBackSel = el("select", "h3e-select");
    cfgBackSel.style.maxWidth = "125px";
    cfgBackSel.addEventListener("change", async () => {
        const nextBack = cfgBackSel.value;
        const lbl = ({ ninfer: "nInfer", basalt: "basalt" }[nextBack] || "Local server");
        writerModeSel.value = nextBack;
        cfgPathRow.hidden = !HTC_STARTABLE.has(nextBack);
        statusPill.textContent = `Checking ${lbl}…`;
        statusPill.className = "h3st-pill";
        try {
            await fetch(LLM_URL, {
                method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ backend: nextBack }),
            });
            await Promise.all([loadWriterSettings(), refreshStatus(false)]);
        } catch (_) {}
    });
    const cfgUrlInp = el("input", "h3e-writer-brief");
    cfgUrlInp.type = "text";
    cfgUrlInp.placeholder = "http://127.0.0.1:1234";
    cfgUrlInp.style.flex = "1 1 170px";
    const cfgModelInp = el("input", "h3e-writer-brief");
    cfgModelInp.type = "text";
    cfgModelInp.placeholder = "model id (optional / auto after Start)";
    cfgModelInp.title = "API model ID reported over /v1/models (not a file path; leave blank to auto-pick once running).";
    cfgModelInp.style.flex = "1 1 170px";
    const cfgModelPick = el("select", "h3e-select");
    cfgModelPick.style.maxWidth = "175px";
    cfgModelPick.addEventListener("change", () => {
        if (cfgModelPick.value) cfgModelInp.value = cfgModelPick.value;
    });
    const cfgUnloadLbl = el("label", "h3st-sw");
    const cfgUnloadChk = document.createElement("input");
    cfgUnloadChk.type = "checkbox";
    cfgUnloadChk.checked = true;
    cfgUnloadLbl.append(cfgUnloadChk, el("span", null, "Unload on Run"));
    const cfgSaveBtn = button("Save & Test", "Save writer connection and refresh model list", () => saveWriterSettings(), "h3e-btn h3e-btn-accent");
    const cfgRow = el("div", "h3st-row");
    cfgRow.append(el("strong", null, "Writer:"), cfgBackSel, cfgUrlInp, cfgModelInp, cfgModelPick, cfgUnloadLbl, cfgSaveBtn);

    const cfgPathRow = el("div", "h3st-row");
    const cfgExeInp = el("input", "h3e-writer-brief");
    cfgExeInp.type = "text";
    cfgExeInp.placeholder = "nInfer exe path (e.g. C:\\ninfer\\ninfer-serve.exe)";
    cfgExeInp.title = "Full path to ninfer-serve.exe (or its folder). Leave blank to auto-detect in C:\\ninfer, D:\\ninfer, or C:\\AI\\NInfer.";
    cfgExeInp.style.flex = "1 1 220px";
    const cfgModelFileInp = el("input", "h3e-writer-brief");
    cfgModelFileInp.type = "text";
    cfgModelFileInp.placeholder = "nInfer .ninfer file (or models folder / blank = auto)";
    cfgModelFileInp.title = "Full path to your .ninfer model file (e.g. Ternary-Bonsai-2-27B-ninfer-v3.ninfer), a models folder containing one, or blank to auto-pick from models\\.";
    cfgModelFileInp.style.flex = "1 1 240px";
    const cfgCtxSel = el("select", "h3e-select");
    cfgCtxSel.style.maxWidth = "160px";
    cfgCtxSel.title = "nInfer startup max context & KV reservation (--max-context / --kv-capacity). Lower to 16k-32k on tighter VRAM GPUs so workflow renders have room.";
    for (const [val, txt] of [
        [16384, "16k ctx (tight VRAM)"],
        [24576, "24k ctx"],
        [32768, "32k ctx (low VRAM)"],
        [49152, "48k ctx"],
        [65536, "64k ctx (default)"],
        [98304, "96k ctx"],
        [131072, "128k ctx"],
    ]) {
        const o = el("option", null, txt);
        o.value = String(val);
        cfgCtxSel.appendChild(o);
    }
    cfgCtxSel.value = "65536";
    cfgPathRow.append(el("span", "h3st-chips-lbl", "PATHS"), cfgExeInp, cfgModelFileInp, cfgCtxSel);
    cfgPathRow.hidden = true;
    writerCfgDrawer.append(cfgRow, cfgPathRow);

    // 3. Active Summary & Advisory Strip (Aspect Mix, Domain Clash, Best Length, × chips)
    const activeStrip = el("div", "h3st-row");

    // 4. Multi-Select Dials (Primary 8 + Toggleable Secondary 11 Tray)
    const dialControllers = {};
    const allMsels = [];
    const primaryGrid = el("div", "h3st-grid-primary");
    const secondaryGrid = el("div", "h3st-grid-primary");
    const secondaryDrawer = el("div", "h3st-drawer");
    secondaryDrawer.hidden = true;
    secondaryDrawer.appendChild(secondaryGrid);

    const fxTimingSel = el("select", "h3e-select");
    fxTimingSel.style.maxWidth = "145px";
    for (const [val, txt] of [["delayed_mid", "FX: Delayed Mid"], ["from_start", "FX: From Start"]]) {
        const o = el("option", null, txt);
        o.value = val;
        fxTimingSel.appendChild(o);
    }
    fxTimingSel.value = flavors.fx_timing || "delayed_mid";
    fxTimingSel.addEventListener("change", () => { flavors.fx_timing = fxTimingSel.value; persistFlavors(); });

    function closeAllPopovers(except = null) {
        for (const ms of allMsels) {
            if (ms !== except) ms.closePopover();
        }
    }

    function createMultiSelect(key, placeholder, defaultMode = "sequence", opts = {}) {
        const wrap = el("div", "h3e-msel");
        const btn = el("button", "h3e-msel-btn");
        btn.type = "button";
        const btnTxt = el("span", "h3e-msel-txt", placeholder);
        const btnBadge = el("span", "h3e-msel-badge");
        btnBadge.hidden = true;
        const btnCaret = el("span", "h3e-msel-caret", "▾");
        btn.append(btnTxt, btnBadge, btnCaret);

        const pop = el("div", "h3e-msel-pop");
        pop.hidden = true;

        const head = el("div", "h3e-msel-head");
        const search = el("input", "h3e-writer-brief h3e-msel-search");
        search.type = "text";
        search.placeholder = "Filter…";
        const randBtn = button("🎲", `Randomize ${key} cleanly`, () => {
            const cands = itemsData.filter((it) => !it.multi_hop_only && (aspectFilter === "all" || it.aspect_best === "either" || it.aspect_best === aspectFilter) && (domainFilter === "all" || String(it.domain || "").trim() === domainFilter));
            if (!cands.length) return;
            const pick = cands[Math.floor(Math.random() * cands.length)];
            setValue(pick.id);
            renderActiveStrip();
        }, "h3e-btn h3e-msel-clear");

        let aspectFilter = "all";
        const aspBtn = button("All", "Filter options by aspect (All / 9:16 / 16:9)", () => {
            aspectFilter = aspectFilter === "all" ? "9:16" : (aspectFilter === "9:16" ? "16:9" : "all");
            aspBtn.textContent = aspectFilter === "all" ? "All" : aspectFilter;
            aspBtn.classList.toggle("h3e-on", aspectFilter !== "all");
            filterRows(search.value);
        }, "h3e-btn h3e-msel-mode");

        let domainFilter = "all";
        const domSel = el("select", "h3e-msel-mode h3e-msel-dom");
        domSel.hidden = true;
        domSel.title = "Filter options by domain (scene type)";
        domSel.style.maxWidth = "130px";
        domSel.addEventListener("change", () => {
            domainFilter = domSel.value || "all";
            filterRows(search.value);
        });

        let mode = flavors.dial_modes?.[key] || defaultMode;
        const modeLabels = opts.allowSplit
            ? { sequence: "1→2", blend: "Blend", split: "S1/S2" }
            : { sequence: "1→2", blend: "Blend" };
        const modeCycle = opts.allowSplit ? ["sequence", "blend", "split"] : ["sequence", "blend"];
        const modeBtn = button(modeLabels[mode] || "1→2", "Cycle how multiple picks combine", () => {
            mode = modeCycle[(modeCycle.indexOf(mode) + 1) % modeCycle.length];
            flavors.dial_modes ??= {};
            flavors.dial_modes[key] = mode;
            modeBtn.textContent = modeLabels[mode] || mode;
            modeBtn.classList.toggle("h3e-on", mode !== "sequence");
            persistFlavors();
        }, "h3e-btn h3e-msel-mode");

        const lockBtn = button(flavors.locked_dials?.[key] ? "🔒" : "🔓", "Lock/unlock this dial so Director Vision & Surprise Roll preserve it", () => {
            flavors.locked_dials ??= {};
            flavors.locked_dials[key] = !flavors.locked_dials[key];
            lockBtn.textContent = flavors.locked_dials[key] ? "🔒" : "🔓";
            lockBtn.classList.toggle("h3e-on", Boolean(flavors.locked_dials[key]));
            persistFlavors();
            syncRows();
        }, "h3e-btn h3e-msel-mode");
        lockBtn.classList.toggle("h3e-on", Boolean(flavors.locked_dials?.[key]));

        const clearBtn = button("Clear", "Clear selections on this dial", () => {
            setValue("");
            renderActiveStrip();
        }, "h3e-btn h3e-msel-clear");

        const isPinned = () => loadPinnedDials().includes(key);
        const pinBtn = button(isPinned() ? "★" : "☆", "Keep this dial on the summary strip in the Standard tab", () => {
            const cur = loadPinnedDials();
            const next = cur.includes(key)
                ? cur.filter((x) => x !== key)
                : [...cur, key].slice(-6);
            savePinnedDials(next);
            const on = next.includes(key);
            pinBtn.textContent = on ? "★" : "☆";
            pinBtn.classList.toggle("h3e-on", on);
            onSummarySync?.();
        }, "h3e-btn h3e-msel-mode");
        pinBtn.classList.toggle("h3e-on", isPinned());
        pinBtn.hidden = standalone;   // the studio has no strip to pin to
        head.append(search, pinBtn, lockBtn, randBtn, aspBtn, domSel, modeBtn, clearBtn);
        const sub = el("div", "h3e-msel-sub", placeholder);
        const list = el("div", "h3e-msel-list");
        pop.append(head, sub, list);
        wrap.append(btn, pop);

        let itemsData = [];
        let itemMap = new Map();
        let rowEntries = [];
        let selectedIds = parseMultiValue(flavors[key]);

        function syncRows() {
            const selSet = new Set(selectedIds);
            for (const r of rowEntries) {
                const idx = selectedIds.indexOf(r.id);
                const checked = selSet.has(r.id);
                r.chk.checked = checked;
                r.row.classList.toggle("h3e-msel-checked", checked);
                r.ord.textContent = checked && selectedIds.length > 1 ? String(idx + 1) : "";
            }
            const first = selectedIds.length ? itemMap.get(selectedIds[0]) : null;
            const lockPrefix = flavors.locked_dials?.[key] ? "🔒 " : "";
            if (!selectedIds.length) {
                btnTxt.textContent = `${lockPrefix}${placeholder}`;
                btnBadge.hidden = true;
                wrap.classList.remove("h3e-msel-active");
                sub.textContent = placeholder;
            } else {
                const lbl = selectedIds.length === 1 ? (first?.label || selectedIds[0]) : `${selectedIds.length} selected (${first?.label || selectedIds[0]})`;
                btnTxt.textContent = `${lockPrefix}${lbl}`;
                btnBadge.textContent = String(selectedIds.length);
                btnBadge.hidden = selectedIds.length <= 1;
                wrap.classList.add("h3e-msel-active");
                sub.textContent = selectedIds.map((id) => itemMap.get(id)?.label || id).join(" · ");
            }
        }

        function filterRows(q) {
            const tok = String(q || "").trim().toLowerCase();
            for (const r of rowEntries) {
                const textOk = !tok || r.searchBlob.includes(tok);
                const aspOk = aspectFilter === "all" || r.item.aspect_best === "either" || r.item.aspect_best === aspectFilter;
                const domOk = domainFilter === "all" || String(r.item.domain || "").trim() === domainFilter;
                r.row.hidden = !(textOk && aspOk && domOk);
            }
            for (const g of list.querySelectorAll(".h3e-msel-grp")) {
                const grpName = g.dataset.grp || "";
                const anyVis = rowEntries.some((r) => r.group === grpName && !r.row.hidden);
                g.hidden = !anyVis;
            }
        }

        function setValue(val) {
            selectedIds = parseMultiValue(val);
            flavors[key] = serializeMultiValue(selectedIds);
            persistFlavors();
            syncRows();
        }

        function populate(items) {
            itemsData = Array.isArray(items) ? items : [];
            itemMap = new Map(itemsData.map((it) => [it.id, it]));
            rowEntries = [];
            list.textContent = "";

            const doms = [...new Set(itemsData.map((it) => String(it.domain || "").trim()).filter(Boolean))].sort();
            domSel.textContent = "";
            const domAll = el("option", null, "Domains: All");
            domAll.value = "all";
            domSel.appendChild(domAll);
            for (const dm of doms) {
                const op = el("option", null, dm);
                op.value = dm;
                domSel.appendChild(op);
            }
            domSel.hidden = doms.length === 0;
            if (domainFilter !== "all" && !doms.includes(domainFilter)) domainFilter = "all";
            domSel.value = domainFilter;

            const grouped = new Map();
            for (const it of itemsData) {
                const g = it.group || "General";
                if (!grouped.has(g)) grouped.set(g, []);
                grouped.get(g).push(it);
            }
            // Structural-first: "00 ·" groups float to the top, everything else keeps catalog order.
            const grpOrder = [...grouped.entries()].sort((a, b) => Number(b[0].startsWith("00")) - Number(a[0].startsWith("00")));
            const frag = document.createDocumentFragment();
            for (const [grp, gItems] of grpOrder) {
                const gEl = el("div", "h3e-msel-grp", grp);
                gEl.dataset.grp = grp;
                frag.appendChild(gEl);
                for (const it of gItems) {
                    const row = el("label", "h3e-msel-item");
                    const chk = document.createElement("input");
                    chk.type = "checkbox";
                    const ord = el("span", "h3e-msel-ord");
                    const lbl = el("span", "h3e-msel-lbl", it.label || it.id);
                    row.title = [it.label, it.aspect_tip, it.camera_tip, it.duration_tip, it.multi_hop_only ? "Multi-hop Co-Pilot join camera" : ""].filter(Boolean).join("\n");
                    row.append(chk, ord, lbl);
                    if (it.camera_best) {
                        const camTag = el("span", "h3e-msel-tag cam-tag", it.camera_best);
                        if (it.camera_tip) camTag.title = it.camera_tip;
                        row.appendChild(camTag);
                    }
                    if (it.tag) {
                        const catTag = el("span", "h3e-msel-tag cat-tag", it.tag);
                        catTag.title = "Category tag";
                        row.appendChild(catTag);
                    }
                    if (it.aspect_best === "9:16" || it.aspect_best === "16:9") {
                        row.appendChild(el("span", `h3e-msel-tag asp-${it.aspect_best === "9:16" ? "916" : "169"}`, it.aspect_best));
                    }
                    if (it.duration_best && (key === "explicit" || key === "combat" || key === "camera" || key === "pose")) {
                        row.appendChild(el("span", "h3e-msel-tag dur-tag", it.duration_best));
                    }
                    chk.addEventListener("change", () => {
                        pushUndoSnapshot();
                        if (chk.checked) {
                            if (!selectedIds.includes(it.id)) selectedIds = [...selectedIds, it.id];
                        } else {
                            selectedIds = selectedIds.filter((x) => x !== it.id);
                        }
                        flavors[key] = serializeMultiValue(selectedIds);
                        persistFlavors();
                        syncRows();
                        renderActiveStrip();
                    });
                    rowEntries.push({
                        id: it.id,
                        item: it,
                        group: grp,
                        row,
                        chk,
                        ord,
                        searchBlob: `${it.label || ""} ${it.id} ${grp} ${it.domain || ""} ${it.camera_best || ""} ${it.tag || ""}`.toLowerCase(),
                    });
                    frag.appendChild(row);
                }
            }
            list.appendChild(frag);
            selectedIds = selectedIds.filter((id) => itemMap.has(id));
            syncRows();
        }

        function closePopover() {
            pop.hidden = true;
            wrap.classList.remove("h3e-msel-open");
        }

        btn.addEventListener("click", (e) => {
            e.stopPropagation();
            const willOpen = pop.hidden;
            closeAllPopovers(willOpen ? api : null);
            pop.hidden = !willOpen;
            wrap.classList.toggle("h3e-msel-open", willOpen);
            if (willOpen) {
                pop.classList.remove("h3e-msel-right", "h3e-msel-up");
                pop.style.left = "";
                pop.style.right = "";
                pop.style.maxWidth = "";
                list.style.maxHeight = "";
                const rect = wrap.getBoundingClientRect();
                const container = wrap.closest(".h3st-opt-drawer, .r2-root, .h3e-root, .h3st-modal-box");
                const cRect = container?.getBoundingClientRect?.();
                const visLeft = Math.max(cRect ? cRect.left : 0, 0) + 8;
                const visRight = Math.min(cRect ? cRect.right : window.innerWidth, window.innerWidth) - 8;
                const visTop = Math.max(cRect ? cRect.top : 0, 0) + 8;
                const visBottom = Math.min(cRect ? cRect.bottom : window.innerHeight, window.innerHeight) - 8;
                const scale = (wrap.offsetWidth > 0 && rect.width > 0) ? (rect.width / wrap.offsetWidth) : 1;
                const availW = Math.max(200, Math.floor((visRight - visLeft) / scale));
                pop.style.maxWidth = `${Math.min(460, availW)}px`;
                const popRect = pop.getBoundingClientRect();
                if (rect.left + popRect.width > visRight) {
                    if (rect.right - popRect.width >= visLeft) {
                        pop.classList.add("h3e-msel-right");
                    } else {
                        const targetLeft = Math.max(visLeft, visRight - popRect.width);
                        pop.style.left = `${Math.round((targetLeft - rect.left) / scale)}px`;
                        pop.style.right = "auto";
                    }
                }
                const spaceBelow = visBottom - rect.bottom;
                const spaceAbove = rect.top - visTop;
                if (rect.bottom + popRect.height > visBottom && spaceAbove > spaceBelow) {
                    pop.classList.add("h3e-msel-up");
                    if (spaceAbove < popRect.height) {
                        list.style.maxHeight = `${Math.max(120, Math.floor((spaceAbove - 78) / scale))}px`;
                    }
                } else if (spaceBelow < popRect.height) {
                    list.style.maxHeight = `${Math.max(120, Math.floor((spaceBelow - 78) / scale))}px`;
                }
                search.focus();
            }
        });
        pop.addEventListener("click", (e) => e.stopPropagation());
        search.addEventListener("input", () => filterRows(search.value));

        const api = {
            wrap,
            populate,
            setValue,
            getSelected: () => selectedIds.slice(),
            getItem: (id) => itemMap.get(id),
            getItems: () => itemsData,
            closePopover,
            isOpen: () => !pop.hidden,
        };
        allMsels.push(api);
        dialControllers[key] = api;
        return api;
    }

    for (const [k, ph] of PRIMARY_DIALS) {
        const ms = createMultiSelect(k, ph, "sequence", { allowSplit: k === "wardrobe" });
        primaryGrid.appendChild(ms.wrap);
    }
    for (const [k, ph] of SECONDARY_DIALS) {
        const ms = createMultiSelect(k, ph, k === "character" ? "split" : "sequence", { allowSplit: k === "character" });
        secondaryGrid.appendChild(ms.wrap);
    }
    secondaryGrid.appendChild(fxTimingSel);

    // 4B. Workflow Lens / Mode Focus Filter Bar
    const modeFilterRow = el("div", "h3st-row");
    let activeFocusMode = "all";
    try {
        const savedFocus = localStorage.getItem(FOCUS_MODE_LS);
        if (savedFocus && FOCUS_MODES[savedFocus]) activeFocusMode = savedFocus;
    } catch {}
    const modeFilterBtns = {};
    const focusGuardPill = el("span", "h3st-guard-pill", "");
    focusGuardPill.hidden = true;

    function applyFocusMode(mKey, { userClick = false } = {}) {
        activeFocusMode = FOCUS_MODES[mKey] ? mKey : "all";
        try { localStorage.setItem(FOCUS_MODE_LS, activeFocusMode); } catch {}
        const spec = FOCUS_MODES[activeFocusMode] || FOCUS_MODES.all;
        for (const [k, btn] of Object.entries(modeFilterBtns)) {
            btn.classList.toggle("h3st-chip-on", k === activeFocusMode);
        }
        for (const dk of ALL_DIAL_KEYS) {
            const w = dialControllers[dk]?.wrap;
            if (!w) continue;
            const hasVal = parseMultiValue(flavors[dk]).length > 0;
            const on = !spec.keys || spec.keys.has(dk) || hasVal;
            w.style.display = on ? "" : "none";
            w.style.opacity = (!spec.keys || spec.keys.has(dk)) ? "1" : "0.72";
        }
        if (userClick && spec.openSec && secondaryDrawer.hidden) {
            secondaryDrawer.hidden = false;
            updateTrayButton();
        }
        if (spec.guard) {
            focusGuardPill.textContent = spec.guard;
            focusGuardPill.hidden = false;
        } else {
            focusGuardPill.hidden = true;
        }
    }
    modeFilterRow.appendChild(el("span", "h3st-chips-lbl", "LENS"));
    for (const [mKey, spec] of Object.entries(FOCUS_MODES)) {
        const b = button(spec.label, `Highlight core dials for ${spec.label}`, () => applyFocusMode(mKey, { userClick: true }));
        if (mKey === activeFocusMode) b.classList.add("h3st-chip-on");
        modeFilterBtns[mKey] = b;
        modeFilterRow.appendChild(b);
    }
    modeFilterRow.appendChild(focusGuardPill);

    // 5. Toggle Bar for Optics Tray, Scripts Drawer, Clip->Beats Drawer & Quick Chips
    const toolRow = el("div", "h3st-row");
    const trayToggleBtn = button("▸ + Optics, Grade, Dance & Audio", "Toggle optics, color, FX, dance/pose, playbook & audio dials", () => {
        secondaryDrawer.hidden = !secondaryDrawer.hidden;
        updateTrayButton();
    });
    const scriptsDrawer = el("div", "h3st-drawer");
    scriptsDrawer.hidden = true;
    const directorDrawer = el("div", "h3st-drawer");
    directorDrawer.hidden = true;

    const scriptsToggleBtn = button("▤ Scripts", "Load clean-room SandTie showcase scripts", () => {
        const open = scriptsDrawer.hidden;
        scriptsDrawer.hidden = !open;
        setClipDrawerOpen?.(false);
        scriptsToggleBtn.classList.toggle("h3st-chip-on", open);
        clipToggleBtn.classList.remove("h3st-chip-on");
    });
    const clipToggleBtn = button("▶ Clip → Beats", "Extract timed beats from a video via 30-FPS OpenCV", () => {
        const open = onToggleClipDrawer ? onToggleClipDrawer() : false;
        scriptsDrawer.hidden = true;
        clipToggleBtn.classList.toggle("h3st-chip-on", open);
        scriptsToggleBtn.classList.remove("h3st-chip-on");
        if (open) refreshStatus(false);
    });

    function updateTrayButton() {
        const secOn = SECONDARY_DIALS.filter(([k]) => parseMultiValue(flavors[k]).length > 0).length;
        const prefix = secondaryDrawer.hidden ? "▸ +" : "▾ Hide";
        trayToggleBtn.textContent = `${prefix} Optics, Grade, Dance & Audio${secOn ? ` (${secOn} on)` : ""}`;
        trayToggleBtn.classList.toggle("h3st-chip-on", !secondaryDrawer.hidden || secOn > 0);
    }

    function findUpstreamSteeringNode() {
        const g = node?.graph;
        if (!g || !Array.isArray(g._nodes)) return null;
        const seen = new Set();
        const stack = [node];
        while (stack.length) {
            const cur = stack.pop();
            if (!cur || seen.has(cur.id)) continue;
            seen.add(cur.id);
            if (cur !== node && cur.type === "HTCSteeringDials") return cur;
            for (const inp of cur.inputs || []) {
                if (inp?.link == null) continue;
                const lk = g.links?.[inp.link];
                const src = lk ? g.getNodeById?.(lk.origin_id) : null;
                if (src) stack.push(src);
            }
        }
        return g._nodes.find((n) => n?.type === "HTCSteeringDials") || null;
    }

    function syncSteeringNode({ announce = false } = {}) {
        const stNode = findUpstreamSteeringNode();
        if (!stNode) {
            if (announce) say("No HTCSteeringDials node found in graph — add one before MODEL to steer embeddings directly.", "hint");
            return false;
        }
        const motW = stNode.widgets?.find((w) => w.name === "motion");
        const expW = stNode.widgets?.find((w) => w.name === "expression");
        const enW = stNode.widgets?.find((w) => w.name === "energy");
        const sndW = stNode.widgets?.find((w) => w.name === "sound");
        const scW = stNode.widgets?.find((w) => w.name === "scope");
        const motV = perfWeightOf("motion", flavors.motion) * 0.5;
        const expV = perfWeightOf("expression", flavors.expression) * 0.5;
        const enV = perfWeightOf("energy", flavors.energy) * 0.5;
        const sndMap = { pure_bgm: -1.0, quiet_air: -0.5, auto: 0.0, foley: 1.0 };
        const sndV = sndMap[String(flavors.sound_mode || "auto").toLowerCase()] ?? 0.0;
        for (const [w, val] of [[motW, motV], [expW, expV], [enW, enV], [sndW, sndV], [scW, flavors.steering_scope]]) {
            if (!w || val === undefined) continue;
            w.value = val;
            try { w.callback?.(val, stNode.graph?.canvas, stNode); } catch (_) {}
        }
        const styleTxt = pushStyle(stNode, flavors.style_dials || {}, flavors.steering_steps || "all");
        stNode._htcSteeringPaint?.();
        stNode.graph?.setDirtyCanvas?.(true, true);
        if (announce) say(`Style: ${styleTxt}.`, "hint");
        if (announce) say(`Synced Motion=${motV >= 0 ? "+" : ""}${motV.toFixed(2)}, Expr=${expV >= 0 ? "+" : ""}${expV.toFixed(2)}, Energy=${enV >= 0 ? "+" : ""}${enV.toFixed(2)}, Sound=${sndV >= 0 ? "+" : ""}${sndV.toFixed(2)} onto HTCSteeringDials.`, "hint");
        return true;
    }

    const perfStepWidgets = {};
    const perfBox = el("div", "h3st-perf-box");
    const perfHead = el("div", "h3st-head");
    const perfTitle = el("span", "h3st-chips-lbl", "PERFORMANCE (prompt) · steering node: manual push only");
    perfTitle.style.color = "var(--htc-text, var(--h3-text))";
    // Presets, combos and these cards shape the WRITTEN prompt only. Nothing here
    // touches HTCSteeringDials unless the user presses this button (auto-sync
    // removed: preset levels pushed as model dials were wrecking renders).
    const syncSteerBtn = button("Push to Steering Node", "One-time manual push: copy the current Motion / Energy / Expr / Sound levels and style dials onto the HTCSteeringDials node. Presets and combos never touch the dials node.", () => syncSteeringNode({ announce: true }), "h3e-btn");
    syncSteerBtn.style.padding = "2px 7px";
    syncSteerBtn.style.fontSize = "10.5px";
    const perfHeadR = el("div", "h3st-row");
    perfHeadR.append(syncSteerBtn);
    perfHead.append(perfTitle, perfHeadR);

    const perfGrid = el("div", "h3st-perf-grid");
    const exprReadSel = el("select", "h3e-select");
    exprReadSel.title = "Facial acting flavor / read";
    exprReadSel.style.fontSize = "10.5px";
    exprReadSel.style.padding = "2px 5px";
    for (const [fid, flbl] of [
        ["auto", "Read: Auto"],
        ["stoic", "Read: Stoic / Cold"],
        ["warm", "Read: Warm / Sincere"],
        ["sly", "Read: Sly / Playful"],
        ["tense", "Read: Tense / Dread"],
        ["intense", "Read: Fierce / Intense"],
        ["sensual", "Read: Sensual / Intimate"],
    ]) {
        const o = el("option", null, flbl);
        o.value = fid;
        exprReadSel.appendChild(o);
    }
    exprReadSel.value = String(flavors.expr_read || "auto");
    exprReadSel.addEventListener("change", () => {
        flavors.expr_read = exprReadSel.value;
        persistFlavors();
    });

    function buildPerfCard(axis, title, withFlavorSel = false) {
        const card = el("div", "h3st-pcard");
        const top = el("div", "h3st-pcard-top");
        const tit = el("span", "h3st-ptit", title);
        const valSpan = el("span", "h3st-pval", "");
        top.append(tit, valSpan);

        const stepsRow = el("div", "h3st-psteps");
        const btns = [];
        for (const [id, lbl, wt, tip] of PERF_LEVEL_SPEC[axis]) {
            const b = button(lbl, `${title}: ${lbl} (${wt >= 0 ? "+" : ""}${wt}) — ${tip}`, () => {
                flavors[axis] = id;
                persistFlavors();
                syncPerfCards();
            }, "h3e-btn h3st-pbtn");
            b.dataset.val = id;
            btns.push(b);
            stepsRow.appendChild(b);
        }
        const desc = el("div", "h3st-pdesc", "");
        card.append(top, stepsRow);
        if (withFlavorSel) card.appendChild(exprReadSel);
        else card.appendChild(desc);

        perfStepWidgets[axis] = { card, valSpan, btns, desc };
        return card;
    }

    perfGrid.append(
        buildPerfCard("motion", "MOTION"),
        buildPerfCard("energy", "ENERGY"),
        buildPerfCard("expression", "EXPRESSION", true),
        buildPerfCard("life", "LIFE"),
    );

    const chipWidgets = {};
    function buildChipGroup(key, title, choices) {
        const grp = el("div", "h3st-chips");
        grp.appendChild(el("span", "h3st-chips-lbl", title));
        const btns = [];
        for (const [val, lbl, tip] of choices) {
            const b = button(lbl, tip || `${title}: ${lbl}`, () => {
                flavors[key] = val;
                persistFlavors();
                syncChips();
            }, "h3e-btn");
            b.style.padding = "2px 6px";
            b.style.fontSize = "10.5px";
            b.dataset.val = val;
            btns.push(b);
            grp.appendChild(b);
        }
        chipWidgets[key] = btns;
        return grp;
    }

    function syncChips() {
        for (const [k, btns] of Object.entries(chipWidgets)) {
            const cur = String(flavors[k] || "");
            for (const b of btns) b.classList.toggle("h3st-chip-on", b.dataset.val === cur);
        }
    }

    function syncPerfCards() {
        normalizePerfFlavors(flavors);
        exprReadSel.value = String(flavors.expr_read || "auto");
        for (const [ax, ui] of Object.entries(perfStepWidgets)) {
            const cur = normPerfVal(ax, flavors[ax]);
            const rows = PERF_LEVEL_SPEC[ax];
            const found = rows.find((r) => r[0] === cur) || rows[2];
            const wt = found[2];
            ui.valSpan.textContent = `${found[1]} (${wt > 0 ? "+" : ""}${wt})`;
            ui.desc.textContent = found[3];
            ui.card.classList.toggle("is-non-zero", wt !== 0);
            for (const b of ui.btns) b.classList.toggle("h3st-chip-on", b.dataset.val === cur);
        }
    }

    const talkGrp = buildChipGroup("talk_mode", "TALK", [
        ["auto", "Auto", "Auto dialogue: speak only when brief quotes, talkstyle, or accent ask for speech"],
        ["talk_all", "All", "Speak across every beat/shot with natural voice rhythm"],
        ["quotes_only", "Quotes", "Speak ONLY explicit quoted lines in brief; keep unquoted scenes wordless"],
        ["silent", "Silent", "Strip all spoken <d> dialogue (keeps closed lips)"],
    ]);
    const soundGrp = buildChipGroup("sound_mode", "SOUND", [
        ["auto", "Auto", "Smart default: Pure Music (N/A) for dance with music; Ambience/room tone otherwise"],
        ["pure_bgm", "Pure BGM", "Force overall_soundscape: N/A & scrub noisy foley cues so music plays cleanly without footsteps or crunch"],
        ["quiet_air", "Quiet Air", "Soft narrowband indoor room air & minimal contact; suppresses loud crunch, impacts, and heavy breath"],
        ["foley", "Foley", "Keep crisp physical & environmental foley active in overall_soundscape (even on dance/MV presets)"],
    ]);
    const povGrp = buildChipGroup("pov", "POV", [
        ["off", "Off", "Standard third-person camera"],
        ["male", "M", "Male POV camera perspective"],
        ["female", "F", "Female POV camera perspective"],
    ]);
    const scopeGrp = buildChipGroup("steering_scope", "STEERING", [
        ["blocks_0_24 (voice safe)", "Blocks 0–24 (Voice Safe)", "Steer visual/motion blocks 0–24 while leaving blocks 25–49 untouched for clean voice & skin"],
        ["all_blocks", "All 50", "Shift refined prompt across all 50 DiT blocks (strongest for audio/sound dials)"],
    ]);
    const linkPrevLbl = el("label", "h3st-sw");
    linkPrevLbl.title = "Chain continuity from the active Script tab's previous hop into [Shot 1] (off by default so Quick Tie / Write stay isolated from old chains)";
    const linkPrevChk = document.createElement("input");
    linkPrevChk.type = "checkbox";
    linkPrevChk.checked = Boolean(flavors.link_prev_hop);
    linkPrevChk.addEventListener("change", () => {
        flavors.link_prev_hop = linkPrevChk.checked;
        persistFlavors();
    });
    linkPrevLbl.append(linkPrevChk, el("span", null, "⛓ Link Prev Hop"));
    syncPerfCards();
    syncChips();

    const auxRow = el("div", "h3st-aux-row");
    auxRow.append(talkGrp, soundGrp, povGrp, scopeGrp);
    if (!standalone) auxRow.appendChild(linkPrevLbl);
    const styleRow = buildStyleControls(el,
        () => flavors.style_dials || {},
        (m) => { flavors.style_dials = m; persistFlavors(); },
        () => flavors.steering_steps || "all",
        (v) => { flavors.steering_steps = v; persistFlavors(); });
    perfBox.append(perfHead, perfGrid, auxRow, styleRow);

    const spacerTool = el("span");
    spacerTool.style.flex = "1 1 auto";
    toolRow.append(trayToggleBtn, scriptsToggleBtn, clipToggleBtn, spacerTool);

    // 6. Scripts Drawer
    const scriptSel = el("select", "h3e-select");
    scriptSel.style.flex = "1 1 280px";
    const loadRawScriptBtn = button("Load Raw", "Paste selected script verbatim into Prompt block", () => loadOrAdaptScript(false));
    const adaptScriptBtn = button("Adapt to Refs & Dials", "Rebind <Subject N> and active Place/Style/Light/Colour onto this script", () => loadOrAdaptScript(true), "h3e-btn h3e-btn-accent");
    const scRow = el("div", "h3st-row");
    scRow.append(el("strong", null, "Curated Clean-Room Scripts:"), scriptSel, loadRawScriptBtn, adaptScriptBtn);
    scriptsDrawer.appendChild(scRow);

    async function loadOrAdaptScript(adapt) {
        const pid = scriptSel.value;
        if (!pid) return say("Select a script first.", "hint");
        const r = await fetch(SANDTIE_PRESET_URL, {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                id: pid, adapt: Boolean(adapt), duration: getDurationLabel(),
                ref_plan: getRefPlan(), voice_files: getVoiceFiles(),
                flavors, brief: getBrief(),
            }),
        });
        const j = await r.json();
        if (!j.ok) return say(j.error || "Failed to load script", "error");
        pushUndoSnapshot();
        if (j.script) setBlock(j.script);
        if (j.plan) setPlan(j.plan);
        if (j.brief && !getBrief().trim()) setBrief(j.brief);
        if (j.updated_ref_plan) setRefPlan(j.updated_ref_plan);
        saveDraft();
        updateTelemetry();
        const extraNote = j.script ? syncBlockToSimplePrompt(j.script) : "";
        say((adapt ? `Adapted script to wired refs & dials (${j.mode}).` : "Loaded raw script.") + extraNote, "hint");
    }

    // 9. Combos & Smart Roll Helpers
    function refreshComboSelect() {
        comboSel.textContent = "";
        const ph = el("option", null, `Combos (${BUILTIN_DIAL_COMBOS.length} Built-In)…`);
        ph.value = "";
        comboSel.appendChild(ph);
        let userList = [];
        try { userList = JSON.parse(localStorage.getItem(USER_COMBOS_LS) || "[]"); } catch {}
        if (userList.length) {
            const ug = document.createElement("optgroup");
            ug.label = "Saved User Combos";
            for (const c of userList) {
                const o = el("option", null, c.label);
                o.value = c.id;
                ug.appendChild(o);
            }
            comboSel.appendChild(ug);
        }
        const bg = document.createElement("optgroup");
        bg.label = "SandTie Built-In Combos";
        for (const c of BUILTIN_DIAL_COMBOS) {
            const o = el("option", null, c.label);
            o.value = c.id;
            bg.appendChild(o);
        }
        comboSel.appendChild(bg);
        const totalCombos = userList.length + BUILTIN_DIAL_COMBOS.length;
        comboDrawerBtn.textContent = `⚡ Combos (${totalCombos})`;
        if (!comboDrawer.hidden) renderComboDrawer();
    }

    function applyComboValues(vals) {
        pushUndoSnapshot();
        applyComboToFlavors(flavors, vals);
        persistFlavors();
        syncAllWidgets();
    }

    comboSel.addEventListener("change", () => {
        const cid = comboSel.value;
        if (!cid) return;
        let userList = [];
        try { userList = JSON.parse(localStorage.getItem(USER_COMBOS_LS) || "[]"); } catch {}
        const found = [...userList, ...BUILTIN_DIAL_COMBOS].find((c) => c.id === cid);
        if (found) {
            activeComboId = cid;
            flavors._active_combo_id = cid;
            applyComboValues(found.values);
        }
    });

    function saveUserCombo() {
        const name = window.prompt("Name this SandTie dial combo:", "My Custom Rig");
        if (!name || !name.trim()) return;
        let userList = [];
        try { userList = JSON.parse(localStorage.getItem(USER_COMBOS_LS) || "[]"); } catch {}
        const vals = {};
        for (const k of ALL_DIAL_KEYS) if (flavors[k]) vals[k] = flavors[k];
        vals.talk_mode = flavors.talk_mode;
        vals.sound_mode = flavors.sound_mode;
        vals.motion = flavors.motion;
        vals.energy = flavors.energy;
        vals.expression = flavors.expression;
        vals.expr_read = flavors.expr_read;
        vals.life = flavors.life;
        vals.pov = flavors.pov;
        vals.dial_modes = Object.assign({}, flavors.dial_modes || {});
        const newId = `user_${Date.now()}`;
        userList.unshift({ id: newId, label: name.trim(), values: vals });
        localStorage.setItem(USER_COMBOS_LS, JSON.stringify(userList.slice(0, 40)));
        activeComboId = newId;
        flavors._active_combo_id = newId;
        persistFlavors();
        refreshComboSelect();
    }

    function deleteUserCombo() {
        const cid = comboSel.value;
        if (!cid || !cid.startsWith("user_")) return;
        let userList = [];
        try { userList = JSON.parse(localStorage.getItem(USER_COMBOS_LS) || "[]"); } catch {}
        userList = userList.filter((c) => c.id !== cid);
        localStorage.setItem(USER_COMBOS_LS, JSON.stringify(userList));
        if (activeComboId === cid) {
            activeComboId = "";
            delete flavors._active_combo_id;
            persistFlavors();
        }
        refreshComboSelect();
    }

    function runSurpriseRoll() {
        pushUndoSnapshot();
        const lockedSaved = {};
        for (const k of ALL_DIAL_KEYS) {
            if (flavors.locked_dials?.[k]) lockedSaved[k] = flavors[k];
        }
        const aspSpec = parseAspectSpec(getAspect());
        const targetAsp = aspSpec.bucket;
        const fitAsp = (it) => targetAsp === "either" || it.aspect_best === "either" || it.aspect_best === targetAsp;
        const refPlanObj = readRefPlanDoc(getRefPlan());
        const wiredSubjs = new Set(
            (refPlanObj.refs || []).map((r) => Number(r.subject || 0)).filter((n) => n > 0),
        );
        const nSubj = Math.max(1, wiredSubjs.size || Object.keys(refPlanObj.subjects || {}).length || 1);

        const itemBlob = (it) => `${it?.id || ""} ${it?.label || ""} ${it?.group || ""}`.toLowerCase();
        const isNsfwOpt = (it) => {
            const d = String(it?.domain || "").toLowerCase();
            if (["bedroom", "bdsm_dom", "gloryhole", "wet_shower", "wet_tub"].includes(d)) return true;
            return /(?:^|[^a-z0-9])(?:nude|partial|fetish|boudoir|erotic|intimate|climax|filthy|dirty|praise|mommy|domme|submissive|lingerie|afterglow|pillow|gasp|whimper|overstim|sensual|strip[_ ]?club|casting[_ ]?studio|love[_ ]?hotel|multi_position_3cut_intimate|bare_legs|bare[_ ]?breasts|bare[_ ]?back|micro_string)(?:$|[^a-z0-9])/.test(itemBlob(it));
        };
        const isMultiOpt = (it) => {
            if (Number(it?.people || 0) >= 2) return true;
            return /(?:duet|two_shot|two[- ]subject|s1[_ ]?(?:vs|\+|to)[_ ]?s2|s1_s2|tag[_-]?team|split_partner|both_partners|ensemble|s1_s9|lesbian|pegging|2-subject)/.test(itemBlob(it));
        };
        const isEnsembleOpt = (it) => Number(it?.people || 0) >= 3 || /ensemble|s1_s9|squad/.test(itemBlob(it));
        const isSoloOnlyOpt = (it) => Number(it?.people || 0) === 1 || /(?:^|[^a-z0-9])(?:solo|one[- _]person|masturb\w*|dildo)(?:$|[^a-z0-9])/.test(itemBlob(it));
        const castFit = (it) => {
            if (!it) return false;
            if (/^split_partner_/i.test(it.id || "")) return false;
            if (nSubj <= 1) return !isMultiOpt(it) && !isEnsembleOpt(it);
            if (nSubj === 2) return !isEnsembleOpt(it) && !isSoloOnlyOpt(it);
            return !isSoloOnlyOpt(it);
        };
        const isAnimeOpt = (it) => /(?:anime|sakuga|manhwa|2d_|manga|makoto|ghibli|trigger|ufotable|arcane|edgerunner|hollow_purple|black_flash|rasengan|susanoo|senbonzakura|water_breathing|hinokami|thunder_clap|moon_breathing|beast_breathing|mist_breathing|domain_void|getsu|bankai|amaterasu|gear_fifth|chainsaw|conquerors_haki)/.test(itemBlob(it));
        const isWuxiaOpt = (it) => /(?:wuxia|samurai|iaido|katana|bamboo|shinobi|kunoichi|shihakusho|kimono|shamisen|dojo)/.test(itemBlob(it));
        const isCyberOpt = (it) => /(?:cyber|neon|holo|mantis|sandevistan|starship|scifi|biolab|mech|laser|hud|plasma)/.test(itemBlob(it));
        const isDayPlace = (it) => /(?:morning|sunlit|amalfi|pacific_wet_sand|mediterranean|parking_golden|ring_sunlight|ballet_rehearsal|scandinavian|pine_forest_sunbeams|stoop_golden|private_gym|sunpad_mediterranean|infinity_courtyard|simple_enclosed|plain_soft_natural|real_lived_in|real_attic|real_small_urban|real_everyday_kitchen)/.test(itemBlob(it));
        const isNightNeonPlace = (it) => /(?:neon|night|midnight|hongdae|izakaya|laundromat|bowling|ramen|proscenium|strip_club|backstage|shibuya|lantern|subway|obsidian|foundry|throne|vault|real_night_bedside|real_cheap_motel|real_dim_apartment)/.test(itemBlob(it));
        const lightMatchesPlace = (lt, pl) => {
            if (!lt) return false;
            const lb = itemBlob(lt);
            if (/refrigerator_door|police_red_blue|bioluminescent/.test(lb)) return false;
            if (pl && isDayPlace(pl)) {
                return /(?:soft_natural|sunset|golden|dappled|overcast|three_point|butterfly|high_key|north_window|raking)/.test(lb);
            }
            if (pl && isNightNeonPlace(pl)) {
                return /(?:neon|cyber|strobe|kpop_concert|ringlight|ring_beauty|laser|puddle|chiaroscuro|blue_hour|moonlight|vip_amber|red_velvet|underground_cage|fluorescent|practical|firelight)/.test(lb);
            }
            return !/(?:underground_cage_halide|paparazzi_red_carpet)/.test(lb);
        };
        const camIsSafeIntimate = (it) => !/(?:drone|bird_cam|pet_cam|cctv|bodycam|sandevistan|blade_tip|hip_locked|car_chasing|trunk_shot|conveyor|pov_helmet|fake_webcam|earth_zoom|road_rush|combat)/.test(itemBlob(it));
        const camIsSafeCinema = (it) => !/(?:pet_cam|cctv|bodycam|sandevistan|blade_tip|hip_locked|pov_helmet|combat|selfie_high|3cut_intimate|contour_s_curve|barrel_roll|under_glass)/.test(itemBlob(it));

        const pickedDoms = [];
        const domAllOk = (it) => pickedDoms.every((d) => domainsMatch(d, it?.domain));
        const pickOne = (k, pred = null) => {
            const arr = (dialControllers[k]?.getItems() || []).filter((it) => !it.multi_hop_only && fitAsp(it) && castFit(it) && (!pred || pred(it)));
            return arr.length ? arr[Math.floor(Math.random() * arr.length)] : null;
        };
        const pickPref = (k, strictPred, fallbackPred = null) => pickOne(k, strictPred) || (fallbackPred ? pickOne(k, fallbackPred) : null);
        const regDom = (it) => { if (it?.domain && it.domain !== "general") pickedDoms.push(it.domain); return it; };

        const sfwOk = (it) => !isNsfwOpt(it);
        const tracks = [
            "action_tactical_gunfu",
            "action_wuxia_blade",
            "action_anime2real",
            "dance_kpop_mv",
            "dance_viral_street",
            "cinema_noir_thriller",
            "cinema_sunlit_romance",
            "intimate_boudoir",
            "intimate_wet_suite",
        ];
        const track = tracks[Math.floor(Math.random() * tracks.length)];
        for (const k of ALL_DIAL_KEYS) flavors[k] = "";
        flavors.dial_modes = {};
        delete flavors._active_combo_id;
        activeComboId = "";
        flavors.pov = "off";
        flavors.talk_mode = "auto";
        flavors.sound_mode = "auto";
        flavors.fx_timing = "delayed_mid";

        if (track === "action_tactical_gunfu") {
            const cb = pickPref("combat", (x) => !isAnimeOpt(x) && !isWuxiaOpt(x) && !/action_/.test(x.id) && x.domain === "combat_action", (x) => x.domain === "combat_action");
            const pl = regDom(pickPref("place", (x) => x.domain === "combat_action" && !isWuxiaOpt(x) && !/colosseum|battlefield|dojo/.test(x.id) && sfwOk(x), (x) => x.domain === "combat_action" && sfwOk(x)));
            flavors.combat = cb?.id || "";
            flavors.place = pl?.id || "";
            flavors.wardrobe = regDom(pickPref("wardrobe", (x) => domAllOk(x) && x.domain === "combat_action" && !isWuxiaOpt(x) && !isAnimeOpt(x) && sfwOk(x), (x) => domAllOk(x) && /tailored_black|street_cropped/.test(x.id)))?.id || "";
            flavors.style = pickPref("style", (x) => /john_wick|h3_astro|neo_noir|cyberpunk|denis/.test(x.id))?.id || "john_wick_neon_gunfu";
            flavors.camera = pickPref("camera", (x) => /cam_combat|multi_angle_action|whip_pan|track_side|low_angle_dutch|action_follow|top_down|staircase/.test(x.id))?.id || "multi_angle_action_close";
            flavors.light = pickPref("light", (x) => lightMatchesPlace(x, pl) && !/ringlight|butterfly|boudoir/.test(x.id))?.id || "cyber_dual_gel";
            flavors.colour = pickPref("colour", (x) => /crimson|teal|emerald|kodak_vision3/.test(x.id))?.id || "crimson_john_wick_gold";
            flavors.fx = pickPref("fx", (x) => x.domain === "combat_action" && !isAnimeOpt(x))?.id || "";
            flavors.fx_timing = "from_start";
            flavors.music = pickPref("music", (x) => /john_wick|industrial|dark_cello|epic|drift_phonk/.test(x.id))?.id || "john_wick_club_techno_132";
            flavors.ambience = pickPref("ambience", (x) => x.domain === "combat_action" || /alley|tunnel|rain/.test(x.id))?.id || "combat_arena_reverb";
            flavors.motion = "max"; flavors.energy = "peak"; flavors.expression = "vivid"; flavors.expr_read = "intense"; flavors.life = "hyper"; flavors.talk_mode = "silent";
        } else if (track === "action_wuxia_blade") {
            const cb = pickPref("combat", (x) => isWuxiaOpt(x) && !isAnimeOpt(x), (x) => /sword|katana|spear|iaido/.test(itemBlob(x)));
            const pl = regDom(pickPref("place", (x) => x.domain === "combat_action" && /bamboo|dojo|lantern|shrine|courtyard|rainy/.test(x.id) && sfwOk(x), (x) => x.domain === "combat_action" && sfwOk(x)));
            flavors.combat = cb?.id || "";
            flavors.place = pl?.id || "";
            flavors.wardrobe = regDom(pickPref("wardrobe", (x) => domAllOk(x) && /kimono|kunoichi|shihakusho/.test(x.id) && sfwOk(x), (x) => domAllOk(x) && x.domain === "combat_action" && sfwOk(x)))?.id || "";
            flavors.style = pickPref("style", (x) => /wuxia|h3_astro|style_ink_wash/.test(x.id))?.id || "wuxia_wirefu_cinema";
            flavors.camera = pickPref("camera", (x) => /cam_combat|orbit|arc_|whip_pan|multi_angle_action|track_side/.test(x.id))?.id || "cam_combat_kinetic_whip_zoom_ultimate";
            flavors.light = pickPref("light", (x) => lightMatchesPlace(x, pl))?.id || "moonlight";
            flavors.colour = pickPref("colour", (x) => /emerald|crimson|kodak/.test(x.id))?.id || "emerald_anime_midnight";
            flavors.fx = pickPref("fx", (x) => /sword_spark|cherry_blossom|sakura|kinetic_shockwave/.test(x.id))?.id || "vfx_sword_spark_shower";
            flavors.fx_timing = "from_start";
            flavors.music = pickPref("music", (x) => /taiko|shamisen/.test(x.id))?.id || "taiko_war_drums_138";
            flavors.ambience = pickPref("ambience", (x) => /dojo|rain|alley|forest/.test(x.id))?.id || "dojo_wood_creak_wind";
            flavors.motion = "max"; flavors.energy = "peak"; flavors.expression = "stoic"; flavors.expr_read = "intense"; flavors.life = "hyper"; flavors.talk_mode = "silent";
        } else if (track === "action_anime2real") {
            const cb = pickPref("combat", (x) => isAnimeOpt(x) || isCyberOpt(x), (x) => x.domain === "combat_action");
            const pl = regDom(pickPref("place", (x) => x.domain === "combat_action" && /shibuya|crater|biolab|rooftop|marble_lobby|observation_deck|bamboo/.test(x.id) && sfwOk(x), (x) => x.domain === "combat_action" && sfwOk(x)));
            flavors.combat = cb?.id || "";
            flavors.place = pl?.id || "";
            flavors.wardrobe = regDom(pickPref("wardrobe", (x) => domAllOk(x) && /anime2real|cyberpunk/.test(x.id) && sfwOk(x), (x) => domAllOk(x) && x.domain === "combat_action" && sfwOk(x)))?.id || "";
            flavors.style = pickPref("style", (x) => /anime2real|trigger_studio|cyberpunk_edgerunners|h3_sakuga/.test(x.id))?.id || "anime2real_live_action_vfx";
            flavors.camera = pickPref("camera", (x) => /sandevistan|cam_combat|orbit|multi_angle_action|whip_pan|crash_zoom/.test(x.id))?.id || "cam_combat_kinetic_whip_zoom_ultimate";
            flavors.light = pickPref("light", (x) => /anime2real|anime_cel|cyber_dual|lightning_storm/.test(x.id))?.id || "anime2real_elemental_aura_interactive_key";
            flavors.colour = pickPref("colour", (x) => /ufotable|emerald|teal_orange/.test(x.id))?.id || "ufotable_neon_hdr_contrast";
            flavors.fx = pickPref("fx", (x) => /anime2real|shockwave|crimson_lightning|plasma|sword_spark/.test(x.id))?.id || "vfx_kinetic_shockwave_dust_ring";
            flavors.fx_timing = "from_start";
            flavors.music = pickPref("music", (x) => /anime|sakuga|ufotable|cyberpunk_edgerunner|taiko/.test(x.id))?.id || "ufotable_orchestral_taiko_choir_140";
            flavors.ambience = "anime2real_elemental_hum_sparks";
            flavors.motion = "max"; flavors.energy = "peak"; flavors.expression = "vivid"; flavors.expr_read = "intense"; flavors.life = "hyper"; flavors.talk_mode = "silent";
        } else if (track === "dance_kpop_mv") {
            const ps = pickPref("pose", (x) => /kpop/.test(itemBlob(x)) && sfwOk(x), (x) => /dance_/.test(x.id) && sfwOk(x));
            const pl = regDom(pickPref("place", (x) => x.domain !== "combat_action" && /mirror_dance|proscenium_theater|hongdae|ballet_rehearsal|rotunda|elevat/.test(x.id) && sfwOk(x), (x) => x.domain === "general" && sfwOk(x)));
            flavors.pose = ps?.id || "";
            flavors.place = pl?.id || "";
            flavors.wardrobe = regDom(pickPref("wardrobe", (x) => domAllOk(x) && x.domain !== "combat_action" && /idol|kpop|coquette|balletcore|glam_backless|glam_sequined|cropped_jacket|tailored_black/.test(x.id) && sfwOk(x), (x) => domAllOk(x) && x.domain === "general" && sfwOk(x)))?.id || "";
            flavors.style = pickPref("style", (x) => /kpop_music_bank|korean_drama_glow|douyin_highgloss|japanese_4k_gravure/.test(x.id))?.id || "style_kpop_music_bank_4k_stage";
            flavors.camera = pickPref("camera", (x) => /cam_kpop|cam_viral|cam_beat_drop|cam_contour|cam_idol|cam_360|multi_angle_action|cam_palm/.test(x.id))?.id || "cam_kpop_inkigayo_ronin_hand_drop";
            flavors.light = pickPref("light", (x) => lightMatchesPlace(x, pl) && /kpop|ring|editorial|soft_natural|cyber|neon|uv_blacklight/.test(x.id))?.id || "light_kpop_concert_multi_spot_haze";
            flavors.colour = pickPref("colour", (x) => /kpop|douyin|peach_milk|crimson|golden_hour/.test(x.id))?.id || "colour_kpop_pastel_milk_highlights";
            flavors.music = pickPref("music", (x) => /kpop|french_touch|club_house|jersey|city_pop/.test(x.id))?.id || "kpop_girl_crush_bass_drop_124";
            flavors.ambience = "amb_none_na";
            flavors.motion = "max"; flavors.energy = "peak"; flavors.expression = "vivid"; flavors.expr_read = "sly"; flavors.life = "hyper"; flavors.talk_mode = "silent";
        } else if (track === "dance_viral_street") {
            const ps = pickPref("pose", (x) => /(?:douyin|tiktok|viral|shuffle|bachata|house_jack|waacking|choochoo|sticky)/.test(itemBlob(x)) && sfwOk(x), (x) => /dance_/.test(x.id) && sfwOk(x));
            const isBeachPool = ps && /pool|beach|sticky|summer/.test(itemBlob(ps));
            const pl = regDom(pickPref("place", (x) => (isBeachPool ? /beach|pool|infinity|sunpad|promenade/.test(x.id) : /laundromat|bowling|parking|vinyl|mirror_dance/.test(x.id)) && x.domain !== "combat_action" && sfwOk(x), (x) => x.domain === "general" && sfwOk(x)));
            flavors.pose = ps?.id || "";
            flavors.place = pl?.id || "";
            flavors.wardrobe = regDom(pickPref("wardrobe", (x) => domAllOk(x) && x.domain !== "combat_action" && (isBeachPool || (pl && /beach|pool|infinity/.test(pl.id)) ? /swim_|bikini_swim|cutout_swimsuit/.test(x.id) : /street_|everyday_90s|everyday_oversized|coquette|y2k/.test(x.id)) && sfwOk(x), (x) => domAllOk(x) && x.domain === "general" && sfwOk(x)))?.id || "";
            flavors.style = pickPref("style", (x) => /douyin|y2k_digicam|90s_hi8|commercial_beauty|viral_2000s/.test(x.id))?.id || "style_douyin_highgloss_neon_beauty";
            flavors.camera = pickPref("camera", (x) => /cam_handheld_vertical|cam_beat_snap|cam_beat_drop|cam_palm|cam_360|cam_low_hero|cam_distant_wide|cam_viral/.test(x.id))?.id || "cam_beat_drop_punch_wide_combo";
            flavors.light = pickPref("light", (x) => lightMatchesPlace(x, pl))?.id || (isBeachPool ? "sunset_silhouette_halo_rim" : "light_ring_beauty_plus_neon_rim");
            flavors.colour = pickPref("colour", (x) => (isBeachPool ? /golden_hour|portra|peach/.test(x.id) : /douyin|kpop|cinestill|kodak/.test(x.id)))?.id || "colour_kpop_pastel_milk_highlights";
            flavors.music = pickPref("music", (x) => /amapiano|reggaeton|baile|jersey|ukgarage|city_pop|afrobeats|house/.test(x.id))?.id || "city_pop_80s_112";
            flavors.ambience = "amb_none_na";
            flavors.motion = "max"; flavors.energy = "peak"; flavors.expression = "vivid"; flavors.expr_read = "sly"; flavors.life = "hyper"; flavors.talk_mode = "silent";
        } else if (track === "cinema_noir_thriller") {
            const pl = regDom(pickPref("place", (x) => x.domain !== "combat_action" && /cafe_rain|soho|diner|london_soho|executive_corner|loft_studio/.test(x.id) && sfwOk(x), (x) => x.domain === "general" && sfwOk(x)));
            flavors.place = pl?.id || "";
            flavors.pose = pickPref("pose", (x) => /^pose_/.test(x.id) && domAllOk(x) && sfwOk(x))?.id || "";
            flavors.wardrobe = regDom(pickPref("wardrobe", (x) => domAllOk(x) && x.domain !== "combat_action" && /tailored|trench|street_cropped|linen_blazer|turtleneck_midi/.test(x.id) && sfwOk(x), (x) => domAllOk(x) && x.domain === "general" && sfwOk(x)))?.id || "";
            flavors.style = pickPref("style", (x) => /h3_astro|wong_kar_wai|neo_noir|film_noir|genre_giallo/.test(x.id))?.id || "h3_astro_cinema";
            flavors.camera = pickPref("camera", (x) => camIsSafeCinema(x) && /table_two|ots_|shot_reverse|steadicam|push_in|dolly_push|mirror_reveal/.test(x.id))?.id || "dolly_push_to_ecu_eyes";
            flavors.light = pickPref("light", (x) => lightMatchesPlace(x, pl))?.id || "neon_rain_window_caustics";
            flavors.colour = pickPref("colour", (x) => /kodak_vision3|cinestill|fuji_eterna|crimson/.test(x.id))?.id || "kodak_vision3_500t";
            flavors.talkstyle = pickPref("talkstyle", (x) => /earnest|husky|tactical|natural|banter/.test(x.id) && sfwOk(x))?.id || "earnest_dramatic_confession";
            flavors.music = pickPref("music", (x) => /piano_cello|dark_cello|sultry_jazz|jazz_lounge/.test(x.id))?.id || "piano_cello_65";
            flavors.ambience = pickPref("ambience", (x) => /cafe|rain|alley|subway|penthouse_night|room_tone/.test(x.id))?.id || "room_tone";
            flavors.motion = "slow"; flavors.energy = "calm"; flavors.expression = "natural"; flavors.expr_read = "tense"; flavors.life = "natural";
        } else if (track === "cinema_sunlit_romance") {
            const pl = regDom(pickPref("place", (x) => isDayPlace(x) && x.domain !== "combat_action" && x.domain !== "wet_pool" && sfwOk(x), (x) => x.domain === "general" && sfwOk(x)));
            flavors.place = pl?.id || "";
            flavors.pose = pickPref("pose", (x) => /^pose_/.test(x.id) && domAllOk(x) && sfwOk(x))?.id || "";
            flavors.wardrobe = regDom(pickPref("wardrobe", (x) => domAllOk(x) && x.domain !== "combat_action" && /sundress|camisole|cardigan|linen_shirt|chiffon|sweater/.test(x.id) && sfwOk(x), (x) => domAllOk(x) && x.domain === "general" && sfwOk(x)))?.id || "";
            flavors.style = pickPref("style", (x) => /h3_astro|korean_drama|70s_16mm|french_new_wave/.test(x.id))?.id || "h3_astro_cinema";
            flavors.camera = pickPref("camera", (x) => camIsSafeCinema(x) && /push_in|arc_|steadicam|table_two|pullback_rise/.test(x.id))?.id || "push_in";
            flavors.light = pickPref("light", (x) => lightMatchesPlace(x, pl))?.id || "soft_natural_light";
            flavors.colour = pickPref("colour", (x) => /portra|golden_hour|fuji_eterna|champagne/.test(x.id))?.id || "colour_kodak_portra_400_warm";
            flavors.talkstyle = pickPref("talkstyle", (x) => /warm_witty|bright_vlog|natural_conversational/.test(x.id) && sfwOk(x))?.id || "warm_witty_banter";
            flavors.music = pickPref("music", (x) => /bossa_nova|city_pop|shoegaze|piano_cello/.test(x.id))?.id || "bossa_nova_sunset_88";
            flavors.ambience = pickPref("ambience", (x) => /cafe|ocean_cliff|waves|room_tone/.test(x.id))?.id || "room_tone";
            flavors.motion = "slow"; flavors.energy = "calm"; flavors.expression = "natural"; flavors.expr_read = "warm"; flavors.life = "alive";
        } else if (track === "intimate_boudoir") {
            const pl = regDom(pickPref("place", (x) => ["bedroom", "sofa_lounge", "mirror_vanity", "bdsm_dom"].includes(x.domain)));
            const domP = pl?.domain || "bedroom";
            const wr = regDom(pickPref("wardrobe", (x) => domAllOk(x) && x.domain !== "combat_action" && (isNsfwOpt(x) || /lingerie|glam|silk|partial|nude/.test(x.id)), (x) => domAllOk(x) && x.domain !== "combat_action"));
            const ex = regDom(pickPref("explicit", (x) => domAllOk(x)));
            const pb = regDom(pickPref("fetish", (x) => domAllOk(x)));
            flavors.place = pl?.id || "";
            flavors.wardrobe = wr?.id || "";
            flavors.explicit = ex?.id || "";
            flavors.fetish = pb?.id || "";
            const exIdB = String(ex?.id || "");
            const isContB = exIdB.startsWith("cont_") || exIdB === "stage_aftercare_cooldown_whisper" || exIdB === "stage_slow_grind_lap_tease_insertion";
            const isTwoCutB = /_2cut_|_to_(?:rear|press|carry|missionary|sunbed|double_tease)$/.test(exIdB) && !/_3cut_/.test(exIdB);
            const camCompatB = (x) => {
                if (!camIsSafeIntimate(x) || !domainsMatch(domP, x.domain)) return false;
                if (isContB && /(?:multi_position_3cut|multi_angle|shot_reverse|whip_pan|match_cut|graphic_match|smash_cut|coverage_match)/.test(x.id)) return false;
                if (isTwoCutB && /multi_position_3cut|multi_angle_action|multi_angle_orbit/.test(x.id)) return false;
                if (exIdB && !/(?:^solo_|^undress_)/.test(exIdB) && /(?:elevator_3stop|body_contour_s_curve)/.test(x.id)) return false;
                return true;
            };
            flavors.style = pickPref("style", (x) => /glamour_boudoir|erotic_thriller|h3_astro|japanese_4k_gravure/.test(x.id))?.id || "glamour_boudoir_8k";
            flavors.camera = pickPref("camera", (x) => camCompatB(x) && /multi_position_3cut|portrait_vertical|mirror_|push_in|low_angle_power|dolly_push|coverage_match/.test(x.id), camCompatB)?.id || "push_in";
            flavors.light = pickPref("light", (x) => domainsMatch(domP, x.domain) && lightMatchesPlace(x, pl) && /candlelight|vip_amber|red_velvet|fireplace|soft_natural|sunset_blinds|tokyo_love/.test(x.id))?.id || "candlelight_flicker_boudoir";
            flavors.colour = pickPref("colour", (x) => /champagne|peach_milk|crimson|kodak/.test(x.id))?.id || "champagne_honey_glow";
            flavors.ambience = pickPref("ambience", (x) => domainsMatch(domP, x.domain) && /intimate_skin|silk_sheets|fireplace|love_hotel|penthouse/.test(x.id))?.id || "intimate_skin_foley";
            flavors.motion = "natural"; flavors.energy = "steady"; flavors.expression = "vivid"; flavors.expr_read = "sensual"; flavors.life = "alive";
        } else {
            const pl = regDom(pickPref("place", (x) => ["wet_shower", "wet_tub", "wet_pool", "car_cabin", "office_desk"].includes(x.domain)));
            const domP = pl?.domain || "wet_shower";
            const wr = regDom(pickPref("wardrobe", (x) => domAllOk(x) && x.domain !== "combat_action" && (domP.startsWith("wet_") ? /nude_wet|swim_|bikini|nude_oiled|nude_full/.test(x.id) : /partial_|office_siren|glam_|tailored/.test(x.id)), (x) => domAllOk(x) && x.domain !== "combat_action"));
            const ex = regDom(pickPref("explicit", (x) => domAllOk(x) && x.domain === domP, (x) => domAllOk(x)));
            const pb = regDom(pickPref("fetish", (x) => domAllOk(x)));
            flavors.place = pl?.id || "";
            flavors.wardrobe = wr?.id || "";
            flavors.explicit = ex?.id || "";
            flavors.fetish = pb?.id || "";
            const exIdW = String(ex?.id || "");
            const isContW = exIdW.startsWith("cont_");
            const isTwoCutW = /_2cut_|_to_(?:rear|press|carry|missionary|sunbed|double_tease)$/.test(exIdW) && !/_3cut_/.test(exIdW);
            const camCompatW = (x) => {
                if (!camIsSafeIntimate(x) || !domainsMatch(domP, x.domain)) return false;
                if (isContW && /(?:multi_position_3cut|multi_angle|shot_reverse|whip_pan|match_cut|graphic_match|smash_cut|coverage_match)/.test(x.id)) return false;
                if (isTwoCutW && /multi_position_3cut|multi_angle_action|multi_angle_orbit/.test(x.id)) return false;
                if (exIdW && !/(?:^solo_|^undress_)/.test(exIdW) && /(?:elevator_3stop|body_contour_s_curve)/.test(x.id)) return false;
                return true;
            };
            flavors.style = pickPref("style", (x) => /glamour_boudoir|erotic_thriller|h3_astro/.test(x.id))?.id || "glamour_boudoir_8k";
            flavors.camera = pickPref("camera", (x) => camCompatW(x) && /multi_position_3cut|portrait_vertical|push_in|buckle_up|low_angle_power|coverage_match/.test(x.id), camCompatW)?.id || "push_in";
            flavors.light = pickPref("light", (x) => domainsMatch(domP, x.domain) && lightMatchesPlace(x, pl))?.id || (domP === "wet_pool" ? "sunset_silhouette_halo_rim" : "soft_natural_window");
            flavors.colour = pickPref("colour", (x) => /champagne|kodak|golden_hour/.test(x.id))?.id || "champagne_honey_glow";
            flavors.ambience = pickPref("ambience", (x) => domainsMatch(domP, x.domain))?.id || (domP === "wet_shower" ? "bathhouse_steam_water_drip" : "intimate_skin_foley");
            flavors.motion = "natural"; flavors.energy = "steady"; flavors.expression = "vivid"; flavors.expr_read = "sensual"; flavors.life = "alive";
        }
        normalizePerfFlavors(flavors);
        for (const [k, val] of Object.entries(lockedSaved)) flavors[k] = val;
        persistFlavors();
        syncAllWidgets();
        say(`Surprise Roll (${track}, ${nSubj} subj, ${aspSpec.label}, locked ✓).`, "hint");
    }

    async function runDirectorVision() {
        directorBtn.disabled = true;
        const oldTxt = directorBtn.textContent;
        directorBtn.textContent = "🎬 Curating…";
        directorDrawer.hidden = false;
        directorDrawer.textContent = "";
        directorDrawer.appendChild(el("div", "h3st-hint", "Analyzing brief, aspect, cast count & locked dials…"));
        try {
            const resp = await fetch("/h3_ref_chain/sandtie/director_vision", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    brief: getBrief() || "",
                    flavors,
                    locked_dials: flavors.locked_dials || {},
                    aspect: getAspect(),
                    ref_plan: getRefPlan?.() || "",
                    voice_files: getVoiceFiles?.() || [],
                    use_llm: true,
                }),
            });
            const data = await resp.json();
            if (!data?.ok || !Array.isArray(data.treatments) || !data.treatments.length) {
                throw new Error(data?.error || "No treatments returned");
            }
            directorDrawer.textContent = "";
            const topBar = el("div", "h3st-row");
            topBar.style.justifyContent = "space-between";
            topBar.append(
                el("strong", null, `🎬 Director Vision (${data.mode === "llm" ? "AI Curated" : "Instant Synergy"})`),
                button("× Close", "Hide Director Vision recommendations", () => { directorDrawer.hidden = true; })
            );
            directorDrawer.appendChild(topBar);
            for (const tr of data.treatments) {
                const card = el("div", "h3st-row");
                card.style.cssText = "flex-direction:column;align-items:stretch;gap:4px;padding:6px 8px;border:1px solid var(--htc-border, var(--h3-border,#333));border-radius:6px;margin-top:6px;";
                const hdr = el("div", "h3st-row");
                hdr.style.justifyContent = "space-between";
                const applyBtn = button("Apply Treatment", "Apply unlocked dials from this treatment", () => {
                    pushUndoSnapshot();
                    for (const [dk, oid] of Object.entries(tr.dials || {})) {
                        if (flavors.locked_dials?.[dk]) continue;
                        if (dialControllers[dk]) flavors[dk] = oid;
                    }
                    persistFlavors();
                    syncAllWidgets();
                    say(`Applied Director Vision: ${tr.title}`, "hint");
                }, "h3e-btn h3e-btn-accent");
                hdr.append(el("strong", null, tr.title || "Treatment"), applyBtn);
                const rat = el("div", "h3st-hint", tr.rationale || "");
                const chips = el("div", "h3st-row");
                chips.style.flexWrap = "wrap";
                for (const [dk, oid] of Object.entries(tr.dials || {})) {
                    if (flavors.locked_dials?.[dk]) continue;
                    const opt = dialControllers[dk]?.getItem(oid);
                    chips.appendChild(el("span", "h3st-pill", `${dk}: ${opt?.label || oid}`));
                }
                card.append(hdr, rat, chips);
                directorDrawer.appendChild(card);
            }
        } catch (err) {
            directorDrawer.textContent = "";
            directorDrawer.appendChild(el("div", "h3st-hint", `Director Vision error: ${err?.message || err}`));
        } finally {
            directorBtn.disabled = false;
            directorBtn.textContent = oldTxt;
        }
    }

    function runMatchDials() {
        const txt = String(getBrief() || "").toLowerCase();
        if (!txt.trim()) return say("Type a brief first so Match Dials can score matching dials.", "hint");
        pushUndoSnapshot();
        const tokens = txt.split(/[^a-z0-9]+/).filter((t) => t.length >= 4);
        const asp = parseAspectSpec(getAspect()).bucket;
        const refPlanObj = readRefPlanDoc(getRefPlan());
        const wiredSubjs = new Set((refPlanObj.refs || []).map((r) => Number(r.subject || 0)).filter((n) => n > 0));
        const nSubj = Math.max(1, wiredSubjs.size || Object.keys(refPlanObj.subjects || {}).length || 1);
        const pickedDoms = [];
        const matchOrder = ["place", "explicit", "combat", "pose", "wardrobe", "fetish", "camera", "style", "light", "colour", "lens", "fx", "character", "era", "tv_show", "talkstyle", "accent", "ambience", "music"];
        let matched = 0;
        for (const k of matchOrder) {
            const items = dialControllers[k]?.getItems() || [];
            let best = null;
            let bestScore = 0;
            for (const it of items) {
                if (it.multi_hop_only) continue;
                if (asp !== "either" && it.aspect_best !== "either" && it.aspect_best !== asp) continue;
                if (it.domain && it.domain !== "general" && !pickedDoms.every((d) => domainsMatch(d, it.domain))) continue;
                const blob = `${it.id || ""} ${it.label || ""} ${it.group || ""}`.toLowerCase();
                if (nSubj <= 1 && (Number(it.people || 0) >= 2 || /duet|two_shot|ensemble|s1_s9/.test(blob))) continue;
                if (nSubj >= 2 && (Number(it.people || 0) === 1 || /\bsolo\b/.test(blob))) continue;
                const hay = `${it.label} ${it.id} ${it.group}`.toLowerCase();
                let sc = 0;
                for (const tk of tokens) if (hay.includes(tk)) sc += 1;
                if (sc > bestScore) { bestScore = sc; best = it; }
            }
            if (best && bestScore >= 1) {
                flavors[k] = best.id;
                if (best.domain && best.domain !== "general") pickedDoms.push(best.domain);
                matched += 1;
            }
        }
        persistFlavors();
        syncAllWidgets();
        say(`Matched ${matched} domain-safe dial(s) from your brief.`, "hint");
    }

    function runComposeBrief() {
        const cleanLbl = (s) => String(s || "")
            .replace(/[\u{1F300}-\u{1FAFF}\u2600-\u27BF]+/gu, "")
            .replace(/^(?:NUDE(?:\s*\(.*?\))?|FETISH(?:\s+NUDE)?|PARTIAL|TOPLESS|BOTTOMLESS|SFW|NSFW|UBER FIGHT(?:\s*\(ms\))?)\s*[—\-–:]+\s*/i, "")
            .replace(/\s{2,}/g, " ")
            .trim();
        const doc = readRefPlanDoc(getRefPlan());
        const castNames = doc.refs.filter((r) => r.subject).map((r) => doc.subjects?.[r.subject]?.name || `@${r.tag}`);
        const who = castNames.length ? castNames.join(" and ") : "The lead character";
        const pName = cleanLbl(dialControllers.place?.getItem(parseMultiValue(flavors.place)[0])?.label?.split("·")[0] || "");
        const wItems = parseMultiValue(flavors.wardrobe).map((id) => cleanLbl(dialControllers.wardrobe?.getItem(id)?.label || "")).filter(Boolean);
        const wName = wItems.join(" and ");
        const act = cleanLbl(
            dialControllers.combat?.getItem(parseMultiValue(flavors.combat)[0])?.label
            || dialControllers.explicit?.getItem(parseMultiValue(flavors.explicit)[0])?.label
            || dialControllers.pose?.getItem(parseMultiValue(flavors.pose)[0])?.label
            || "moves expressively with natural eye contact"
        );
        const bits = [who];
        if (wName) bits.push(`wearing ${wName.toLowerCase()}`);
        if (pName) bits.push(`inside ${pName.toLowerCase()}`);
        bits.push(`— ${act}.`);
        pushUndoSnapshot();
        setBrief(bits.join(" "));
        saveDraft();
    }

    function resetAllDials() {
        pushUndoSnapshot();
        for (const k of ALL_DIAL_KEYS) flavors[k] = "";
        flavors.dial_modes = {};
        delete flavors._active_combo_id;
        activeComboId = "";
        persistFlavors();
        syncAllWidgets();
    }

    function renderActiveStrip() {
        activeStrip.textContent = "";
        const aspSpec = parseAspectSpec(getAspect());
        const targetLabel = aspSpec.label;
        const targetBucket = aspSpec.bucket;
        let has916 = false;
        let has169 = false;
        const activeEntries = [];
        for (const k of ALL_DIAL_KEYS) {
            for (const id of parseMultiValue(flavors[k])) {
                const it = dialControllers[k]?.getItem(id);
                if (!it) continue;
                activeEntries.push([k, id, it]);
                if (it.aspect_best === "9:16") has916 = true;
                if (it.aspect_best === "16:9") has169 = true;
            }
        }
        activeCountPill.textContent = `${activeEntries.length} active`;

        // Aspect mix pill
        const hasMix = (has916 && has169) || (targetBucket === "9:16" && has169) || (targetBucket === "16:9" && has916);
        const aspBtn = button(
            hasMix ? `⚠️ Aspect Mix (${targetLabel}) — Fix` : `${targetLabel} Match ✓`,
            hasMix ? `Clear dials locked against ${targetLabel}` : `All active dials match ${targetLabel} canvas aspect`,
            () => {
                if (!hasMix) return;
                pushUndoSnapshot();
                for (const k of ALL_DIAL_KEYS) {
                    const kept = parseMultiValue(flavors[k]).filter((id) => {
                        const it = dialControllers[k]?.getItem(id);
                        return !it || it.aspect_best === "either" || targetBucket === "either" || it.aspect_best === targetBucket;
                    });
                    flavors[k] = serializeMultiValue(kept);
                }
                persistFlavors();
                syncAllWidgets();
            },
            hasMix ? "h3st-pill h3st-pill-warn" : "h3st-pill h3st-pill-ok",
        );
        activeStrip.appendChild(aspBtn);
        if (hasMix && standalone) {
            const wantBucket = (has916 && !has169) ? "9:16" : ((has169 && !has916) ? "16:9" : (targetBucket === "9:16" ? "16:9" : "9:16"));
            const aspW = widgetByName(node, "aspect");
            if (aspW) {
                const flipBtn = button(`⇄ Flip Canvas → ${wantBucket}`, `Switch node canvas aspect to ${wantBucket}`, () => {
                    const matchVal = (aspW.options?.values || []).find((v) => String(v).startsWith(wantBucket)) || (wantBucket === "9:16" ? "9:16 portrait" : "16:9 landscape");
                    aspW.value = matchVal;
                    node?.setDirtyCanvas?.(true, true);
                    renderActiveStrip();
                    say(`Flipped canvas aspect to ${matchVal}.`, "hint");
                }, "h3st-pill h3st-chip-on");
                activeStrip.appendChild(flipBtn);
            }
        }

        // Domain conflict check
        const domItems = [];
        for (const k of ["place", "wardrobe", "explicit", "fetish"]) {
            for (const id of parseMultiValue(flavors[k])) {
                const it = dialControllers[k]?.getItem(id);
                if (it && it.domain && it.domain !== "general") domItems.push({ k, it });
            }
        }
        let domClash = null;
        for (let i = 0; i < domItems.length; i++) {
            for (let j = i + 1; j < domItems.length; j++) {
                if (!domainsMatch(domItems[i].it.domain, domItems[j].it.domain)) {
                    domClash = `${domItems[i].it.domain} vs ${domItems[j].it.domain}`;
                    break;
                }
            }
            if (domClash) break;
        }
        if (domClash) {
            const dBtn = button(`⚠️ Domain Clash (${domClash}) — Clear Mismatch`, "Keep Place domain & clear clashing wardrobe/staging dials", () => {
                pushUndoSnapshot();
                const anchorDom = domItems[0].it.domain;
                for (const k of ["wardrobe", "explicit", "fetish"]) {
                    const kept = parseMultiValue(flavors[k]).filter((id) => {
                        const it = dialControllers[k]?.getItem(id);
                        return !it || domainsMatch(anchorDom, it.domain);
                    });
                    flavors[k] = serializeMultiValue(kept);
                }
                persistFlavors();
                syncAllWidgets();
            }, "h3st-pill h3st-pill-warn");
            activeStrip.appendChild(dBtn);
        }

        // Best Duration advisory + H3 5+17k frame grid readout
        const durSec = parseFloat(String(getDurationLabel() || "10").replace(/[^\d.]/g, "")) || 10;
        const _h3RawN = Math.max(5, Math.round(durSec * 24));
        const h3Frames = _h3RawN + (5 - (_h3RawN % 17)) % 17;
        const h3SnapSec = (h3Frames / 24).toFixed(2);
        const gridPill = el("span", "h3st-pill", `🎞 ${durSec}s → ${h3Frames}f (${h3SnapSec}s)`);
        gridPill.title = `MiniMax H3 native 24 fps 5+17k latent grid: ${durSec}s snaps up to ${h3Frames} frames (${h3SnapSec}s).`;
        activeStrip.appendChild(gridPill);
        const needLong = activeEntries.find(([_k, _id, it]) => it.duration_best && parseFloat(it.duration_best) > durSec + 0.4);
        if (needLong) {
            const bestPill = el("span", "h3st-pill h3st-pill-warn", `⏱ Best Length: ${needLong[2].duration_best} (current ${durSec}s)`);
            bestPill.title = needLong[2].duration_tip || "Recommended duration for unhurried pacing";
            activeStrip.appendChild(bestPill);
        }

        // Recommended Camera advisory when Camera dial is left on Auto
        if (!parseMultiValue(flavors.camera).length && activeEntries.length) {
            const camPriority = ["explicit", "combat", "pose", "fetish", "place", "wardrobe", "lens", "talkstyle", "light", "style", "fx", "character", "tv_show", "era", "colour", "accent", "ambience", "music"];
            let recSrc = null;
            for (const dk of camPriority) {
                const hit = activeEntries.find(([k, _id, it]) => k === dk && it.camera_best && it.camera_rec_id && it.camera_best !== "Medium");
                if (hit) { recSrc = hit; break; }
            }
            if (!recSrc) {
                for (const dk of camPriority) {
                    const hit = activeEntries.find(([k, _id, it]) => k === dk && it.camera_best && it.camera_rec_id);
                    if (hit) { recSrc = hit; break; }
                }
            }
            if (recSrc) {
                const recIt = recSrc[2];
                const recCamObj = dialControllers.camera?.getItem(recIt.camera_rec_id);
                const camBtn = button(
                    `📷 Rec Cam: ${recIt.camera_best}`,
                    `${recIt.camera_tip || ""}${recCamObj ? `\nClick to set Camera → ${recCamObj.label}` : ""}`.trim(),
                    () => {
                        if (!recCamObj) return;
                        pushUndoSnapshot();
                        dialControllers.camera?.setValue(recCamObj.id);
                        renderActiveStrip();
                        say(`Applied recommended camera: ${recCamObj.label}`, "hint");
                    },
                    "h3st-pill h3st-chip-on",
                );
                activeStrip.appendChild(camBtn);
            }
        }

        for (const [k, id, it] of activeEntries) {
            const chip = button(`${it.label} ×`, `Remove ${it.label}`, () => {
                pushUndoSnapshot();
                const next = parseMultiValue(flavors[k]).filter((x) => x !== id);
                dialControllers[k]?.setValue(serializeMultiValue(next));
                renderActiveStrip();
            }, "h3e-btn h3st-chip-on");
            chip.style.padding = "2px 6px";
            chip.style.fontSize = "10.5px";
            activeStrip.appendChild(chip);
        }
        updateTrayButton();
        onSummarySync?.();
    }

    // 10. Server Status & API Calls
    function paintServerButtons() {
        if (getSharedStatus().backend) writerModeSel.value = getSharedStatus().backend;
        if (getSharedStatus().running) {
            statusPill.textContent = `${getSharedStatus().backend_label || "Writer"} Ready`;
            statusPill.className = "h3st-pill h3st-pill-ok";
        } else if (getSharedStatus().loading) {
            statusPill.textContent = `${getSharedStatus().backend_label || "Writer"} Loading…`;
            statusPill.className = "h3st-pill";
        } else {
            statusPill.textContent = `${getSharedStatus().backend_label || "Writer"} Offline`;
            statusPill.className = "h3st-pill";
        }
    }

    let writerLoadSeq = 0;
    let writerCfgLoaded = false;
    async function loadWriterSettings() {
        const mySeq = ++writerLoadSeq;
        try {
            const r = await fetch(LLM_URL);
            const j = await r.json();
            if (!j.ok || mySeq !== writerLoadSeq) return;
            writerCfgLoaded = true;
            cfgBackSel.textContent = "";
            const backs = Array.isArray(j.backends) && j.backends.length
                ? j.backends
                : [{ id: "lmstudio", label: "Local server" }, { id: "ninfer", label: "nInfer" }, { id: "basalt", label: "basalt" }];
            for (const b of backs) {
                const o = el("option", null, b.label || b.id);
                o.value = b.id;
                cfgBackSel.appendChild(o);
            }
            cfgBackSel.value = j.backend || "lmstudio";
            writerModeSel.value = j.backend || "lmstudio";
            cfgUrlInp.value = j.server_url || "";
            cfgModelInp.value = j.model || "";
            cfgModelInp.placeholder = HTC_STARTABLE.has(cfgBackSel.value)
                ? "model id (auto after Start; blank = auto)"
                : "model id (optional if your server has one loaded)";
            cfgUnloadChk.checked = j.unload_on_run !== false;
            const curPaths = (j.server_paths && j.server_paths[cfgBackSel.value]) || {};
            const hasProg = (backs.find((b) => b.id === cfgBackSel.value)?.program) || (HTC_STARTABLE.has(cfgBackSel.value));
            cfgPathRow.hidden = !hasProg;
            cfgExeInp.value = curPaths.exe || "";
            cfgExeInp.placeholder = curPaths.found_exe
                ? `Auto-detected: ${curPaths.found_exe}`
                : "nInfer exe path (e.g. C:\\ninfer\\ninfer-serve.exe)";
            cfgModelFileInp.value = curPaths.model_file || "";
            const ctxVal = String(curPaths.ctx_size || j.ctx_size || 65536);
            if (!Array.from(cfgCtxSel.options || cfgCtxSel.children || []).some((o) => o.value === ctxVal)) {
                const co = el("option", null, `${ctxVal} ctx (custom)`);
                co.value = ctxVal;
                cfgCtxSel.appendChild(co);
            }
            cfgCtxSel.value = ctxVal;
            cfgModelPick.textContent = "";
            const ph = el("option", null, (j.models || []).length ? "— Pick loaded model —" : "— No models listed —");
            ph.value = "";
            cfgModelPick.appendChild(ph);
            for (const m of j.models || []) {
                const mid = typeof m === "string" ? m : (m?.id || "");
                if (!mid) continue;
                const o = el("option", null, (m?.loaded ? "● " : "") + mid);
                o.value = mid;
                cfgModelPick.appendChild(o);
            }
        } catch (_) {}
    }

    async function saveWriterSettings({ quiet = false } = {}) {
        try {
            const activeBack = cfgBackSel.value || writerModeSel.value || "lmstudio";
            const patch = {
                backend: activeBack,
                server_url: cfgUrlInp.value.trim(),
                model: cfgModelInp.value.trim(),
                unload_on_run: cfgUnloadChk.checked,
            };
            if (HTC_STARTABLE.has(activeBack) || !cfgPathRow.hidden) {
                const ctxNum = Number(cfgCtxSel.value) || 65536;
                patch.ctx_size = ctxNum;
                patch.servers = {
                    [activeBack]: {
                        exe: cfgExeInp.value.trim(),
                        model_file: cfgModelFileInp.value.trim(),
                        ctx_size: ctxNum,
                    },
                };
            }
            const r = await fetch(LLM_URL, {
                method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify(patch),
            });
            const j = await r.json();
            if (!j.ok) {
                say(j.error || "Failed to save writer settings.", "error");
                return false;
            }
            await Promise.all([loadWriterSettings(), refreshStatus(false)]);
            if (!quiet) {
                say(`Saved writer (${j.backend || activeBack} @ ${j.server_url || cfgUrlInp.value}).`, "hint");
            }
            return true;
        } catch (err) {
            say(String(err), "error");
            return false;
        }
    }

    async function toggleServer(action) {
        const btn = action === "start" ? startBtn : stopBtn;
        btn.disabled = true;
        try {
            if (action === "start" && writerCfgLoaded) {
                const savedOk = await saveWriterSettings({ quiet: true });
                if (!savedOk) return;
            }
            say(action === "start" ? "Starting local writer…" : "Stopping local writer…", "hint");
            const reqBody = { action };
            if (action === "start" && writerCfgLoaded) {
                if (cfgModelFileInp.value.trim()) reqBody.model_file = cfgModelFileInp.value.trim();
                if (cfgCtxSel.value) reqBody.ctx_size = Number(cfgCtxSel.value);
            }
            const r = await fetch(LLM_URL, {
                method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify(reqBody),
            });
            const j = await r.json();
            if (!j.ok) {
                await refreshStatus(false);
                say(j.error || j.note || `Failed to ${action} local writer.`, "error");
                return;
            }
            if (action === "stop") {
                await refreshStatus(false);
                say(j.note || "Stopped local writer.", "hint");
                return;
            }
            if (j.running) {
                await refreshStatus(false);
                if (writerCfgLoaded) await loadWriterSettings();
                say(`${getSharedStatus().backend_label || "Writer"} Ready!`, "hint");
                return;
            }
            say(j.note || "Starting local writer… waiting for server.", "hint");
            for (let i = 0; i < 80; i++) {
                await new Promise((res) => setTimeout(res, 1500));
                await refreshStatus(false);
                if (getSharedStatus().running) {
                    if (writerCfgLoaded) await loadWriterSettings();
                    say(`${getSharedStatus().backend_label || "Writer"} Ready!`, "hint");
                    return;
                }
                if (getSharedStatus().startup_error && !getSharedStatus().loading) {
                    say(`Writer stopped during startup: ${getSharedStatus().startup_error}`, "error");
                    return;
                }
            }
            say("Timed out waiting for local writer — check server.err in your nInfer folder.", "error");
        } catch (err) {
            say(String(err), "error");
        } finally {
            btn.disabled = false;
        }
    }

    function populateCatalog(cat) {
        if (!cat) return;
        for (const k of ALL_DIAL_KEYS) {
            dialControllers[k]?.populate(cat[k] || []);
        }
        scriptSel.textContent = "";
        const ph = el("option", null, `— Pick from ${(cat.scripts || []).length} clean SandTie scripts —`);
        ph.value = "";
        scriptSel.appendChild(ph);
        const grpMap = new Map();
        for (const sc of cat.scripts || []) {
            const g = sc.group || "Showcase";
            if (!grpMap.has(g)) grpMap.set(g, []);
            grpMap.get(g).push(sc);
        }
        for (const [g, list] of grpMap.entries()) {
            const og = document.createElement("optgroup");
            og.label = g;
            for (const sc of list) {
                const o = el("option", null, sc.label);
                o.value = sc.id;
                og.appendChild(o);
            }
            scriptSel.appendChild(og);
        }
        syncAllWidgets();
    }

    /** Escape inside the drawer: close an open dial or search first. True if there was one. */
    function dismissTopmost() {
        const dialOpen = allMsels.some((ms) => ms.isOpen());
        const searching = !qSearchDrop.hidden || Boolean(qSearchInp.value);
        closeAllPopovers(null);
        qSearchInp.value = "";
        qSearchDrop.hidden = true;
        return dialOpen || searching;
    }

    function syncWidgets() {
        activeComboId = flavors._active_combo_id || "";
        swTime.chk.checked = Boolean(flavors.time_tied);
        swKinetic.chk.checked = Boolean(flavors.kinetic_grip);
        swEye.chk.checked = Boolean(flavors.eye_scan);
        swDouble.chk.checked = Boolean(flavors.double_knot);
        swWake.chk.checked = Boolean(flavors.wake_writer);
        linkPrevChk.checked = Boolean(flavors.link_prev_hop);
        cutCountSel.value = flavors.cut_count || "auto";
        fxTimingSel.value = flavors.fx_timing || "delayed_mid";
        syncPerfCards();
        syncChips();
        for (const k of ALL_DIAL_KEYS) dialControllers[k]?.setValue(flavors[k] || "");
        renderActiveStrip();
    }

    function mountInto(targetEl) {
        deckFrag.append(
            headRow,
            quickSearchRow,
            comboDrawer,
            swRow,
            writerCfgDrawer,
            activeStrip,
            modeFilterRow,
            primaryGrid,
            toolRow,
            secondaryDrawer,
            perfBox,
            scriptsDrawer,
            directorDrawer,
        );
        targetEl.appendChild(deckFrag);
        if (activeFocusMode !== "all") applyFocusMode(activeFocusMode);
        refreshComboSelect();
        paintServerButtons();
        const cached = getSharedCatalog();
        if (cached) populateCatalog(cached);
        syncWidgets();
    }

    return {
        mountInto,
        populateCatalog,
        syncWidgets,
        renderActiveStrip,
        paintServerButtons,
        closeAllPopovers,
        dismissTopmost,
        getDialItem: (k, id) => dialControllers[k]?.getItem(id) || null,
        getDialItems: (k) => dialControllers[k]?.getItems() || [],
        setDialValue: (k, v) => dialControllers[k]?.setValue(v),
        getWriterMode: () => writerModeSel.value,
        setClipBtnActive: (on) => clipToggleBtn.classList.toggle("h3st-chip-on", Boolean(on)),
        runSurpriseRoll,
        runMatchDials,
        runComposeBrief,
        resetAllDials,
    };
}
