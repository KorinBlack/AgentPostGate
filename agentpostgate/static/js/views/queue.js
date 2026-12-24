// Queue views (posts, interactions, quarantine): status tabs + list on the left, reading pane on the right.
// Each view supplies its rows, reader content and decision bar; this module owns loading, paging,
// selection, polling refreshes and the shared keyboard shortcuts (J/K, /).
import { api, asList } from "../api.js";
import { clear, errorBlock, h, icon, isTyping, plural, skeleton, withBusy } from "../ui.js";

const PAGE = 50;

/**
 * cfg: {
 *   name, title, noun: [one, many], storageKey, tabs: [{key, label, statuses: [..] | null (all), queue}],
 *   listPath, detailPath(id), searchPlaceholder (null = no search box), rowEl(item, ctx),
 *   sublineText(ctx), emptyText(tab, ctx), readerEmpty(ctx) -> nodes,
 *   readerContent(d, ctx) -> nodes, actionBar(d, ctx) -> node | null,
 *   onDetail(d, {fresh}, ctx), isBusy(ctx), onKey(e, key, ctx) -> bool, summaryKey(summary), canLeave(ctx),
 *   rowId(item, ctx) -> id the row opens (default item.id), rowStale(row, detail) -> bool (re-read the open
 *   item after a list refresh; default: updated_at differs)
 * }
 * A tab may also set: listPath (another endpoint; its counts are kept apart), search: false (no search box),
 * filters: [{key, label, status}] (segmented sub-filter; the chosen one sets ?status=), count(ctx) -> number,
 * visible(ctx) -> bool.
 */
export function createQueue(app, route, cfg) {
  const storedTab = (() => { try { return sessionStorage.getItem(cfg.storageKey); } catch { return null; } })();
  const s = {
    tab: cfg.tabs.some((t) => t.key === storedTab) ? storedTab : cfg.tabs[0].key,
    q: "",
    profileId: "",
    profiles: [],
    items: [],
    total: 0,
    counts: {},
    loading: true,
    error: null,
    selectedId: route.id,
    detail: null,
    detailLoading: false,
    detailError: null,
    altCounts: {}, // counts of tabs that read another endpoint, by path
    subFilter: {}, // tab key -> chosen filter key
  };
  let listToken = 0;
  let detailToken = 0;
  let searchTimer = null;

  const rowId = (item) => (cfg.rowId ? cfg.rowId(item, ctx) : item.id);
  const ctx = {
    s,
    app,
    loadList: (opts) => loadList(opts),
    loadDetail: (opts) => loadDetail(opts),
    renderReader: () => renderReader(),
    renderBar: (opts) => renderBar(opts),
    afterDecision: (id, status) => afterDecision(id, status),
    backButton: () => backButton(),
    currentTab: () => cfg.tabs.find((t) => t.key === s.tab),
    currentFilter: (tab = ctx.currentTab()) => currentFilter(tab),
    activeQuery: () => (ctx.currentTab().search !== false ? s.q : ""),
    focusSearch: () => search?.focus(),
    el: null,
    readerScroll: null,
  };

  // ------------------------------------------------------------------ list pane
  const subline = h("p", { class: "subline" });
  const refreshBtn = h("button", { class: "btn ghost sm icon-only", type: "button", "aria-label": "Refresh", title: "Refresh" }, icon("refresh"));
  refreshBtn.addEventListener("click", () => withBusy(refreshBtn, async () => { await Promise.all([loadList(), app.refreshStats()]); }));
  const tabButtons = new Map();
  const tabs = h("div", { class: "tabs", role: "tablist", "aria-label": "Filter by status" });
  for (const t of cfg.tabs) {
    const count = h("span", { class: "count" });
    const btn = h("button", { class: "tab", type: "button", role: "tab", "aria-selected": String(t.key === s.tab) }, t.label, count);
    btn.addEventListener("click", () => {
      if (s.tab === t.key) return;
      s.tab = t.key;
      try { sessionStorage.setItem(cfg.storageKey, t.key); } catch { /* ignore */ }
      loadList();
    });
    tabButtons.set(t.key, { btn, count, tab: t });
    tabs.append(btn);
  }

  let search = null;
  if (cfg.searchPlaceholder) {
    search = h("input", { class: "input", type: "search", placeholder: cfg.searchPlaceholder, "aria-label": `Search ${cfg.noun[1]}`, autocomplete: "off" });
    search.addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => { s.q = search.value.trim(); loadList(); }, 250);
    });
    search.addEventListener("keydown", (e) => { if (e.key === "Escape") { search.value = ""; s.q = ""; loadList(); search.blur(); } });
  }
  const profileSelect = h("select", { class: "select sm", "aria-label": "Filter by profile" });
  profileSelect.addEventListener("change", () => { s.profileId = profileSelect.value; loadList(); });
  const profileWrap = h("div", { class: "hidden" }, profileSelect);
  const searchWrap = search ? h("div", { class: "input-icon grow" }, icon("search"), search) : null;
  const subFilterWrap = h("div", { class: "segmented hidden", role: "group", "aria-label": "Filter" });
  const filterRow = h("div", { class: `filter-row${search ? "" : " hidden"}` }, searchWrap, profileWrap);

  function currentFilter(tab) {
    if (!tab?.filters?.length) return null;
    return tab.filters.find((f) => f.key === s.subFilter[tab.key]) || tab.filters[0];
  }

  function updateFilterRow() {
    const tab = ctx.currentTab();
    const showSearch = Boolean(searchWrap) && tab.search !== false;
    searchWrap?.classList.toggle("hidden", !showSearch);
    const chosen = currentFilter(tab);
    if (chosen) {
      clear(
        subFilterWrap,
        tab.filters.map((f) => {
          const b = h("button", { type: "button", "aria-pressed": String(f.key === chosen.key) }, f.label);
          b.addEventListener("click", () => {
            if (f.key === chosen.key) return;
            s.subFilter[tab.key] = f.key;
            loadList();
          });
          return b;
        }),
      );
    }
    subFilterWrap.classList.toggle("hidden", !chosen);
    filterRow.classList.toggle("hidden", !(showSearch || !profileWrap.classList.contains("hidden")));
  }

  const list = h("div", { class: "list", role: "list" });
  const listFoot = h("div", { class: "list-foot" });
  const listScroll = h("div", { class: "pane-scroll" }, list, listFoot);
  const listPane = h(
    "section",
    { class: "pane", "aria-label": cfg.title },
    h(
      "div",
      { class: "pane-head" },
      h("div", { class: "title-row" }, h("h1", {}, cfg.title), refreshBtn),
      subline,
      filterRow,
      tabs,
      subFilterWrap,
    ),
    listScroll,
  );

  // ------------------------------------------------------------------ reader pane
  const readerScroll = h("div", { class: "reader-scroll" });
  const actionSlot = h("div");
  const reader = h("section", { class: "pane reader", "aria-label": `Selected ${cfg.noun[0]}` }, readerScroll, actionSlot);
  const split = h("div", { class: `split ${cfg.name}-view` }, listPane, reader);
  ctx.el = split;
  ctx.readerScroll = readerScroll;

  // ------------------------------------------------------------------ data
  async function loadProfiles() {
    try {
      s.profiles = asList(await api.get("api/admin/profiles"));
    } catch {
      s.profiles = [];
    }
    if (s.profiles.length > 1) {
      clear(profileSelect, h("option", { value: "" }, "All profiles"), s.profiles.map((p) => h("option", { value: String(p.id) }, p.name)));
      profileSelect.value = s.profileId;
      profileWrap.classList.remove("hidden");
      updateFilterRow();
    }
    cfg.onProfiles?.(s.profiles, ctx);
  }

  async function loadList({ silent = false, more = false } = {}) {
    const token = ++listToken;
    if (!silent && !more) {
      s.loading = true;
      renderList();
    }
    try {
      const tab = ctx.currentTab();
      const filter = currentFilter(tab);
      const status = filter ? filter.status : tab.statuses ? tab.statuses.join(",") : "all";
      const params = new URLSearchParams({ status, limit: String(PAGE), offset: String(more ? s.items.length : 0) });
      if (s.q && tab.search !== false) params.set("q", s.q);
      if (s.profileId) params.set("profile_id", s.profileId);
      const path = tab.listPath || cfg.listPath;
      const res = await api.get(`${path}?${params}`);
      if (token !== listToken) return;
      const items = asList(res);
      s.items = more ? [...s.items, ...items] : items;
      s.total = typeof res?.total === "number" ? res.total : s.items.length;
      if (tab.listPath) {
        s.altCounts[tab.listPath] = res?.counts || {};
        refreshMainCounts(); // keep the other tabs' counts current while this one shows another endpoint
      } else {
        s.counts = res?.counts || {};
      }
      s.error = null;
    } catch (err) {
      if (token !== listToken) return;
      s.error = err;
    }
    s.loading = false;
    renderList();
    if (silent && s.detail && !(cfg.isBusy && cfg.isBusy(ctx))) {
      const rows = s.items.filter((i) => String(rowId(i)) === String(s.detail.id));
      const stale = rows.some((row) => (cfg.rowStale ? cfg.rowStale(row, s.detail) : !ctx.currentTab().listPath && row.updated_at && row.updated_at !== s.detail.updated_at));
      if (stale) loadDetail({ silent: true });
    }
  }

  async function refreshMainCounts() {
    try {
      const params = new URLSearchParams({ status: "all", limit: "1", offset: "0" });
      if (s.profileId) params.set("profile_id", s.profileId);
      const res = await api.get(`${cfg.listPath}?${params}`);
      if (res && res.counts) {
        s.counts = res.counts;
        updateTabs();
      }
    } catch {
      /* counts only: the next refresh retries */
    }
  }

  async function loadDetail({ silent = false } = {}) {
    const id = s.selectedId;
    split.classList.toggle("show-detail", Boolean(id));
    if (!id) {
      s.detail = null;
      s.detailError = null;
      renderReader();
      return;
    }
    const token = ++detailToken;
    if (!silent) {
      s.detailLoading = true;
      s.detailError = null;
      renderReader();
    }
    try {
      const d = await api.get(cfg.detailPath(id));
      if (token !== detailToken) return;
      const fresh = !s.detail || String(s.detail.id) !== String(d.id) || !silent;
      s.detail = d;
      s.detailError = null;
      cfg.onDetail?.(d, { fresh }, ctx);
    } catch (err) {
      if (token !== detailToken) return;
      if (silent && s.detail) return; // keep showing what we have; the next poll retries
      s.detail = null;
      s.detailError = err;
    }
    s.detailLoading = false;
    renderReader();
    if (!silent) readerScroll.scrollTop = 0;
  }

  // ------------------------------------------------------------------ list rendering
  function tabCount(tab) {
    if (tab.count) return Number(tab.count(ctx)) || 0;
    const counts = tab.listPath ? s.altCounts[tab.listPath] || {} : s.counts;
    if (!tab.statuses) return Object.values(counts).reduce((n, v) => n + (Number(v) || 0), 0);
    return tab.statuses.reduce((n, st) => n + (Number(counts[st]) || 0), 0);
  }

  function updateTabs() {
    for (const [key, { btn, count, tab }] of tabButtons) {
      const visible = tab.visible ? tab.visible(ctx) !== false : true;
      btn.classList.toggle("hidden", !visible);
      if (!visible && key === s.tab) {
        // e.g. an older server without this endpoint: fall back to the first tab
        s.tab = cfg.tabs[0].key;
        queueMicrotask(() => loadList());
      }
      btn.setAttribute("aria-selected", String(key === s.tab));
      const n = tabCount(tab);
      count.textContent = n ? n.toLocaleString() : "";
    }
  }

  function renderList() {
    subline.textContent = s.error ? "" : s.loading && !s.items.length ? "Loading…" : cfg.sublineText(ctx);
    updateTabs();
    updateFilterRow();
    if (s.loading && !s.items.length) {
      clear(list, Array.from({ length: 7 }, () => h("div", { class: "row-skeleton", "aria-hidden": "true" }, skeleton("72%", 14), skeleton("44%", 12))));
      clear(listFoot);
      return;
    }
    if (s.error) {
      clear(list, h("div", { class: "inline-error" }, icon("alert"), h("span", {}, `Couldn't load ${cfg.noun[1]}. `), h("button", { class: "text-btn", type: "button", onClick: () => loadList() }, "Try again")));
      clear(listFoot);
      return;
    }
    if (!s.items.length) {
      const q = ctx.activeQuery();
      clear(list, h("p", { class: "empty-line" }, q ? `No ${cfg.noun[1]} match “${q}”.` : cfg.emptyText(s.tab, ctx)));
      clear(listFoot);
      return;
    }
    clear(list, s.items.map((item) => cfg.rowEl(item, ctx)));
    markSelection(false);
    const foot = [h("span", { class: "num" }, `1–${s.items.length} of ${s.total.toLocaleString()}`)];
    if (s.items.length < s.total) {
      const more = h("button", { class: "btn sm", type: "button" }, "Load more");
      more.addEventListener("click", () => withBusy(more, () => loadList({ more: true })));
      foot.push(more);
    }
    clear(listFoot, foot);
  }

  function markSelection(scroll = true) {
    for (const row of list.querySelectorAll("[data-id]")) {
      const selected = row.dataset.id === String(s.selectedId);
      row.classList.toggle("selected", selected);
      if (selected) {
        row.setAttribute("aria-current", "true");
        if (scroll) row.scrollIntoView({ block: "nearest" });
      } else {
        row.removeAttribute("aria-current");
      }
    }
  }

  // ------------------------------------------------------------------ reader rendering
  function backButton() {
    return h("a", { class: "btn ghost sm icon-only back-btn", href: `#/${cfg.name}`, "aria-label": "Back to the list" }, icon("back"));
  }

  function renderReader() {
    clear(actionSlot);
    if (!s.selectedId) {
      clear(readerScroll, h("div", { class: "reader-empty" }, cfg.readerEmpty(ctx)));
      return;
    }
    if (s.detailLoading && (!s.detail || String(s.detail.id) !== String(s.selectedId))) {
      clear(
        readerScroll,
        h(
          "div",
          { class: "reader-inner", "aria-busy": "true" },
          h("div", { class: "reader-top" }, skeleton(64, 20), skeleton(80, 14)),
          skeleton("60%", 24),
          h("div", { class: "kv" }, ...[1, 2, 3, 4].flatMap(() => [skeleton(56, 12), skeleton("40%", 12)])),
          h("div", { class: "note" }, skeleton(180, 12), skeleton("90%", 14), skeleton("70%", 14)),
          skeleton("100%", 220),
        ),
      );
      return;
    }
    if (s.detailError) {
      const notFound = s.detailError.status === 404;
      clear(
        readerScroll,
        h(
          "div",
          { class: "reader-inner" },
          backButton(),
          errorBlock(notFound ? `This ${cfg.noun[0]} does not exist.` : `Couldn't load this ${cfg.noun[0]}.`, notFound ? "It may have been removed." : s.detailError.message, notFound ? null : () => loadDetail()),
        ),
      );
      return;
    }
    const d = s.detail;
    if (!d) return;
    clear(readerScroll, h("article", { class: `reader-inner ${cfg.name}-reader` }, ...cfg.readerContent(d, ctx)));
    renderBar();
  }

  function renderBar(opts = {}) {
    clear(actionSlot);
    const bar = s.detail ? cfg.actionBar(s.detail, ctx, opts) : null;
    if (bar) {
      actionSlot.append(bar);
      const summary = bar.querySelector(".action-row .summary");
      if (summary) summary.title = summary.textContent;
    }
  }

  // After a decision: refresh, and in a queue tab move on to the next item once this one left the queue.
  async function afterDecision(id, status) {
    const tab = ctx.currentTab();
    const leftQueue = tab.queue && status && tab.statuses && !tab.statuses.includes(status);
    const index = s.items.findIndex((i) => String(rowId(i)) === String(id));
    const next = leftQueue && index >= 0 ? s.items[index + 1] || s.items[index - 1] : null;
    const nextId = next ? String(rowId(next)) : null;
    app.refreshStats();
    await loadList({ silent: true });
    if (nextId && nextId !== String(id) && s.items.some((i) => String(rowId(i)) === nextId)) {
      app.navigate(`#/${cfg.name}/${encodeURIComponent(nextId)}`, { replace: true });
    } else {
      await loadDetail({ silent: true });
    }
  }

  // ------------------------------------------------------------------ keyboard
  function move(step) {
    if (!s.items.length) return;
    const ids = s.items.map((i) => String(rowId(i)));
    const index = ids.indexOf(String(s.selectedId));
    let nextIndex = index < 0 ? 0 : index + step;
    // several rows can open the same item (e.g. two changes of one post): skip to the next different one
    while (index >= 0 && nextIndex >= 0 && nextIndex < ids.length && ids[nextIndex] === String(s.selectedId)) nextIndex += step;
    const target = ids[Math.min(ids.length - 1, Math.max(0, nextIndex))];
    if (target && target !== String(s.selectedId)) app.navigate(`#/${cfg.name}/${encodeURIComponent(target)}`);
  }

  function onKey(e) {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || isTyping(e) || document.querySelector("dialog[open]")) return;
    const key = e.key.toLowerCase();
    if (key === "j") { e.preventDefault(); move(1); }
    else if (key === "k") { e.preventDefault(); move(-1); }
    else if (key === "/" && search) { e.preventDefault(); search.focus(); }
    else if (cfg.onKey && cfg.onKey(e, key, ctx)) e.preventDefault();
  }
  document.addEventListener("keydown", onKey);

  let lastSummaryKey = null;
  const unsubscribe = app.onStats((summary) => {
    const key = cfg.summaryKey ? cfg.summaryKey(summary) : JSON.stringify(summary);
    if (lastSummaryKey !== null && key !== lastSummaryKey) loadList({ silent: true });
    lastSummaryKey = key;
    updateTabs(); // tab counts and visibility may come from the summary
  });
  // Poll the open list too, so changes outside the summary counters (e.g. published) show up.
  const pollTimer = setInterval(() => { if (!document.hidden) loadList({ silent: true }); }, 30000);

  app.setTitle(cfg.title);
  loadProfiles();
  loadList();
  loadDetail();

  return {
    el: split,
    ctx,
    update(r) {
      if (String(r.id ?? "") === String(s.selectedId ?? "")) return;
      s.selectedId = r.id;
      markSelection();
      loadDetail();
    },
    canLeave: () => (cfg.canLeave ? cfg.canLeave(ctx) : true),
    destroy() {
      document.removeEventListener("keydown", onKey);
      unsubscribe();
      clearInterval(pollTimer);
      clearTimeout(searchTimer);
      cfg.destroy?.(ctx);
    },
  };
}

export function sublineFor(ctx, { one, many, queueText = {} }) {
  const { s } = ctx;
  const n = s.total;
  const q = ctx.activeQuery ? ctx.activeQuery() : s.q;
  if (q) return `${plural(n, one, many)} matching “${q}”`;
  const text = queueText[s.tab];
  if (typeof text === "function") return text(n, ctx);
  return plural(n, one, many);
}
