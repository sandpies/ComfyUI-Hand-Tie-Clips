/*
 * Downloads: when a manifest entry is needed right now (pure, no imports, so node can test it).
 * Mirrors downloads.clause_true / downloads.triggered in Python; tools/check_downloads.py runs both
 * over the same cases.
 */

export function clauseTrue(c, widgets, tab) {
    if ("tab" in c) return tab === c.tab;
    const v = widgets[c.w];
    const s = v == null ? "" : String(v);
    if ("eq" in c) return s === c.eq;
    if ("ne" in c) return s !== c.ne;
    if ("prefix" in c) return s.startsWith(c.prefix);
    if ("empty" in c) return (s.trim() === "") === Boolean(c.empty);
    return false;
}

export function triggered(entry, widgets, tab) {
    return (entry.when || []).some((group) => group.every((c) => clauseTrue(c, widgets, tab)));
}

/** Entries the drawer should offer: needed now, missing, not already on their way. */
export function neededNow(entries, widgets, tab) {
    return entries.filter((e) => e.state === "missing" && triggered(e, widgets, tab));
}

/** Widget names any trigger reads, so the panel only watches those. */
export function watchedWidgets(entries) {
    const names = new Set();
    for (const e of entries) for (const g of e.when || []) for (const c of g) if (c.w) names.add(c.w);
    return [...names];
}

export function fmtSize(n) {
    if (n == null) return "—";
    return n >= 1e8 ? (n / 1e9).toFixed(2) + " GB" : Math.round(n / 1e6) + " MB";
}

/** Bulk button of a group: missing, required files only (optional ones are fetched row by row). */
export function bulkIds(entries, groupId) {
    return entries.filter((e) => e.groups.includes(groupId) && e.state === "missing" && !e.optional).map((e) => e.id);
}
