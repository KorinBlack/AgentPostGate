// Calendar: scheduled, published and suggested posts on a month grid, or as a list for the month.
import { api, asList } from "../api.js";
import { KIND_LABELS, clear, errorBlock, h, icon, kindBadge, skeleton, statusLabel, toIsoZ, truncate, withBusy } from "../ui.js";

const TONES = [
  ["scheduled", "Scheduled"],
  ["published", "Published"],
  ["suggested", "Pending (suggested time)"],
  ["failed", "Failed"],
];

const pad2 = (n) => String(n).padStart(2, "0");
const dayKey = (d) => `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
const addDays = (d, n) => new Date(d.getFullYear(), d.getMonth(), d.getDate() + n);
const profileName = (p) => (p && typeof p === "object" ? p.name : p) || "";

function tone(item) {
  if (item.status === "failed") return "failed";
  if (item.date_kind === "published" || item.status === "published") return "published";
  if (item.date_kind === "suggested" || item.status === "pending") return "suggested";
  if (item.status === "approved" || item.status === "publishing" || item.date_kind === "scheduled") return "scheduled";
  return "other";
}

function loadPref(key, fallback) {
  try { return sessionStorage.getItem(key) || fallback; } catch { return fallback; }
}
function savePref(key, value) {
  try { sessionStorage.setItem(key, value); } catch { /* ignore */ }
}

export function createCalendar(app) {
  const now = new Date();
  const savedMonth = loadPref("apg-cal-month", "");
  const m = /^(\d{4})-(\d{2})$/.exec(savedMonth);
  const s = {
    month: m ? new Date(Number(m[1]), Number(m[2]) - 1, 1) : new Date(now.getFullYear(), now.getMonth(), 1),
    view: loadPref("apg-cal-view", window.matchMedia("(max-width: 900px)").matches ? "list" : "month"),
    items: [],
    loading: true,
    error: null,
  };
  let token = 0;

  const title = h("h2", { class: "cal-title", "aria-live": "polite" });
  const prev = h("button", { class: "btn sm icon-only", type: "button", "aria-label": "Previous month", title: "Previous month" }, icon("back"));
  const next = h("button", { class: "btn sm icon-only", type: "button", "aria-label": "Next month", title: "Next month" }, icon("next"));
  const today = h("button", { class: "btn sm", type: "button" }, "Today");
  const refresh = h("button", { class: "btn ghost sm icon-only", type: "button", "aria-label": "Refresh", title: "Refresh" }, icon("refresh"));
  prev.addEventListener("click", () => shift(-1));
  next.addEventListener("click", () => shift(1));
  today.addEventListener("click", () => {
    const t = new Date();
    s.month = new Date(t.getFullYear(), t.getMonth(), 1);
    load();
  });
  refresh.addEventListener("click", () => withBusy(refresh, () => load({ silent: true })));

  const viewButtons = {};
  const viewSwitch = h("div", { class: "segmented", role: "group", "aria-label": "Layout" });
  for (const [key, label, iconName] of [["month", "Month", "calendar"], ["list", "List", "list"]]) {
    const btn = h("button", { type: "button", "aria-pressed": String(s.view === key) }, icon(iconName, "sm"), label);
    btn.addEventListener("click", () => {
      s.view = key;
      savePref("apg-cal-view", key);
      for (const [k, b] of Object.entries(viewButtons)) b.setAttribute("aria-pressed", String(k === key));
      render();
    });
    viewButtons[key] = btn;
    viewSwitch.append(btn);
  }

  const legend = h(
    "div",
    { class: "cal-legend", "aria-label": "Legend" },
    TONES.map(([key, label]) => h("span", { class: `legend-item tone-${key}` }, h("span", { class: "swatch", "aria-hidden": "true" }), label)),
  );
  const body = h("div", { class: "cal-body" });
  const el = h(
    "div",
    { class: "pane calendar" },
    h(
      "div",
      { class: "cal-head" },
      h("div", { class: "title-row" }, h("h1", {}, "Calendar"), refresh),
      h("div", { class: "cal-toolbar" }, h("div", { class: "cal-nav" }, prev, today, next, title), viewSwitch),
      legend,
    ),
    body,
  );

  function range() {
    const first = s.month;
    const start = addDays(first, -((first.getDay() + 6) % 7)); // weeks start on Monday
    const last = new Date(first.getFullYear(), first.getMonth() + 1, 0);
    const end = addDays(last, 7 - ((last.getDay() + 6) % 7)); // exclusive
    return { start, end };
  }

  function shift(step) {
    s.month = new Date(s.month.getFullYear(), s.month.getMonth() + step, 1);
    load();
  }

  async function load({ silent = false } = {}) {
    const t = ++token;
    savePref("apg-cal-month", `${s.month.getFullYear()}-${pad2(s.month.getMonth() + 1)}`);
    title.textContent = s.month.toLocaleDateString([], { month: "long", year: "numeric" });
    if (!silent) {
      s.loading = true;
      render();
    }
    const { start, end } = range();
    try {
      const params = new URLSearchParams({ from: toIsoZ(start), to: toIsoZ(end) });
      const res = await api.get(`api/admin/calendar?${params}`);
      if (t !== token) return;
      s.items = asList(res).filter((i) => i && i.date && !Number.isNaN(new Date(i.date).getTime()));
      s.items.sort((a, b) => new Date(a.date) - new Date(b.date));
      s.error = null;
    } catch (err) {
      if (t !== token) return;
      s.error = err;
    }
    s.loading = false;
    render();
  }

  function byDay() {
    const map = new Map();
    for (const item of s.items) {
      const key = dayKey(new Date(item.date));
      if (!map.has(key)) map.set(key, []);
      map.get(key).push(item);
    }
    return map;
  }

  function itemTitle(item) {
    const parts = [
      item.date_kind === "suggested" ? "Suggested time" : statusLabel(item.status, "post"),
      KIND_LABELS[item.kind] || item.kind,
      profileName(item.profile),
      item.slot ? `slot ${item.slot}` : null,
      item.caption_preview ? truncate(item.caption_preview, 80) : null,
    ];
    return parts.filter(Boolean).join(" · ");
  }

  function timeText(item) {
    return new Date(item.date).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  function thumb(item, cls) {
    return item.thumb_url
      ? h("img", { class: cls, src: item.thumb_url, alt: "", loading: "lazy", decoding: "async" })
      : h("span", { class: `${cls} empty`, "aria-hidden": "true" }, icon(item.kind === "reel" ? "reel" : "image", "sm"));
  }

  function chip(item) {
    return h(
      "a",
      { class: `cal-item tone-${tone(item)}`, href: `#/posts/${encodeURIComponent(item.id)}`, title: itemTitle(item), "aria-label": `${timeText(item)} · ${itemTitle(item)}` },
      thumb(item, "cal-thumb"),
      h("span", { class: "cal-time num" }, timeText(item)),
      h("span", { class: "cal-kind" }, KIND_LABELS[item.kind] || item.kind),
    );
  }

  function renderMonth() {
    const { start, end } = range();
    const days = byDay();
    const todayKey = dayKey(new Date());
    const grid = h("div", { class: "cal-grid" });
    for (let i = 0; i < 7; i++) {
      grid.append(h("div", { class: "cal-weekday", "aria-hidden": "true" }, addDays(start, i).toLocaleDateString([], { weekday: "short" })));
    }
    for (let d = start; d < end; d = addDays(d, 1)) {
      const key = dayKey(d);
      const items = days.get(key) || [];
      const outside = d.getMonth() !== s.month.getMonth();
      grid.append(
        h(
          "section",
          { class: `cal-cell${outside ? " outside" : ""}${key === todayKey ? " today" : ""}`, "aria-label": `${d.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" })}${items.length ? `, ${items.length} posts` : ""}` },
          h("div", { class: "cal-date num", "aria-hidden": "true" }, String(d.getDate())),
          items.map(chip),
        ),
      );
    }
    return grid;
  }

  function renderList() {
    const days = byDay();
    const month = s.month.getMonth();
    const keys = [...days.keys()].filter((k) => Number(k.slice(5, 7)) - 1 === month).sort();
    if (!keys.length) return h("p", { class: "empty-line" }, "Nothing scheduled, published or suggested this month.");
    const todayKey = dayKey(new Date());
    return h(
      "div",
      { class: "cal-list" },
      keys.map((key) => {
        const [y, mo, da] = key.split("-").map(Number);
        const date = new Date(y, mo - 1, da);
        return h(
          "section",
          { class: `cal-day${key === todayKey ? " today" : ""}` },
          h("h3", {}, date.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" }), key === todayKey ? h("span", { class: "pill" }, "Today") : null),
          h(
            "div",
            { class: "cal-day-items" },
            days.get(key).map((item) =>
              h(
                "a",
                { class: `cal-row tone-${tone(item)}`, href: `#/posts/${encodeURIComponent(item.id)}` },
                h("span", { class: "cal-time num" }, timeText(item)),
                thumb(item, "cal-row-thumb"),
                h(
                  "span",
                  { class: "cal-row-body" },
                  h("span", { class: "cal-row-title" }, item.caption_preview || "No caption"),
                  h(
                    "span",
                    { class: "cal-row-meta" },
                    kindBadge(item.kind),
                    h("span", { class: "cal-tone-label" }, item.date_kind === "suggested" ? "Suggested" : statusLabel(item.status, "post")),
                    profileName(item.profile) ? ` · ${profileName(item.profile)}` : "",
                    item.slot ? ` · ${item.slot}` : "",
                  ),
                ),
              ),
            ),
          ),
        );
      }),
    );
  }

  function render() {
    if (s.loading && !s.items.length) {
      clear(body, h("div", { class: "cal-loading", "aria-busy": "true" }, skeleton("100%", 24), skeleton("100%", 320)));
      return;
    }
    if (s.error) {
      clear(body, h("div", { class: "page-inner" }, errorBlock("Couldn't load the calendar.", s.error.message, () => load())));
      return;
    }
    clear(body, s.view === "list" ? renderList() : renderMonth());
  }

  function onKey(e) {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || document.querySelector("dialog[open]")) return;
    const t = e.target;
    if (t && (t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName))) return;
    if (e.key === "ArrowLeft" || e.key === "PageUp") { e.preventDefault(); shift(-1); }
    else if (e.key === "ArrowRight" || e.key === "PageDown") { e.preventDefault(); shift(1); }
    else if (e.key.toLowerCase() === "t") { e.preventDefault(); today.click(); }
  }
  document.addEventListener("keydown", onKey);
  const unsubscribe = app.onStats(() => load({ silent: true }));

  app.setTitle("Calendar");
  load();

  return {
    el,
    destroy() {
      document.removeEventListener("keydown", onKey);
      unsubscribe();
    },
  };
}
