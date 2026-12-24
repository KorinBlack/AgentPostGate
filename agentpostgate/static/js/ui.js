// DOM helpers, icons, formatting, dialogs and toasts. Text is always set as text, never as HTML.

export function h(tag, props, ...children) {
  const el = document.createElement(tag);
  let value;
  if (props) {
    for (const [key, v] of Object.entries(props)) {
      if (v == null || v === false) continue;
      if (key === "class") el.className = v;
      else if (key === "dataset") Object.assign(el.dataset, v);
      else if (key === "text") el.textContent = v;
      else if (key === "value") value = v;
      else if (key === "checked") el.checked = Boolean(v);
      else if (key === "ref") v(el);
      else if (key.startsWith("on") && typeof v === "function") el.addEventListener(key.slice(2).toLowerCase(), v);
      else if (v === true) el.setAttribute(key, "");
      else el.setAttribute(key, String(v));
    }
  }
  append(el, children);
  if (value !== undefined) el.value = value;
  return el;
}

export function append(el, children) {
  for (const child of [children].flat(Infinity)) {
    if (child == null || child === false || child === "") continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

export function clear(el, ...children) {
  el.replaceChildren();
  return append(el, children);
}

// ---------------------------------------------------------------------------- icons (outline, 1.5px)
// Static markup only: never interpolate data into these strings.
const ICONS = {
  posts: '<rect width="7" height="7" x="3" y="3" rx="1.5"/><rect width="7" height="7" x="14" y="3" rx="1.5"/><rect width="7" height="7" x="14" y="14" rx="1.5"/><rect width="7" height="7" x="3" y="14" rx="1.5"/>',
  interactions: '<path d="M7.9 20A9 9 0 1 0 4 16.1L2 22z"/>',
  shield: '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/>',
  calendar: '<rect width="18" height="18" x="3" y="4" rx="2"/><path d="M16 2v4"/><path d="M8 2v4"/><path d="M3 10h18"/>',
  profiles: '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
  settings: '<path d="M21 4h-7"/><path d="M10 4H3"/><path d="M21 12h-9"/><path d="M8 12H3"/><path d="M21 20h-5"/><path d="M12 20H3"/><path d="M14 2v4"/><path d="M8 10v4"/><path d="M16 18v4"/>',
  logout: '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><path d="m16 17 5-5-5-5"/><path d="M21 12H9"/>',
  download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m7 10 5 5 5-5"/><path d="M12 15V3"/>',
  check: '<path d="M20 6 9 17l-5-5"/>',
  x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
  copy: '<rect width="13" height="13" x="9" y="9" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
  back: '<path d="m15 18-6-6 6-6"/>',
  next: '<path d="m9 18 6-6-6-6"/>',
  refresh: '<path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/>',
  plus: '<path d="M5 12h14"/><path d="M12 5v14"/>',
  trash: '<path d="M3 6h18"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>',
  file: '<path d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5z"/><path d="M14 2v6h6"/>',
  image: '<rect width="18" height="18" x="3" y="3" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.09-3.09a2 2 0 0 0-2.82 0L6 21"/>',
  reel: '<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M3 8h18"/><path d="m8 3 2.5 5"/><path d="m13.5 3 2.5 5"/><path d="m10 12 5 3-5 3z"/>',
  carousel: '<rect width="14" height="16" x="3" y="5" rx="2"/><path d="M7 2h10a4 4 0 0 1 4 4v11"/>',
  menu: '<path d="M4 6h16"/><path d="M4 12h16"/><path d="M4 18h16"/>',
  alert: '<circle cx="12" cy="12" r="10"/><path d="M12 8v4"/><path d="M12 16h.01"/>',
  warning: '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/>',
  moon: '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9z"/>',
  monitor: '<rect width="20" height="14" x="2" y="3" rx="2"/><path d="M8 21h8"/><path d="M12 17v4"/>',
  key: '<circle cx="7.5" cy="15.5" r="5.5"/><path d="m21 2-9.6 9.6"/><path d="m15.5 7.5 3 3L22 7l-3-3"/>',
  bell: '<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/>',
  send: '<path d="m22 2-7 20-4-9-9-4z"/><path d="M22 2 11 13"/>',
  external: '<path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
  reply: '<path d="m9 17-5-5 5-5"/><path d="M20 18v-2a4 4 0 0 0-4-4H4"/>',
  heart: '<path d="M19 14c1.49-1.46 3-3.21 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.76 0-3 .5-4.5 2-1.5-1.5-2.74-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4.05 3 5.5l7 7Z"/>',
  bookmark: '<path d="m19 21-7-4-7 4V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v16z"/>',
  more: '<circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/><circle cx="5" cy="12" r="1"/>',
  clock: '<circle cx="12" cy="12" r="10"/><path d="M12 6v6l4 2"/>',
  undo: '<path d="M3 7v6h6"/><path d="M21 17a9 9 0 0 0-9-9 9 9 0 0 0-6 2.3L3 13"/>',
  ban: '<circle cx="12" cy="12" r="10"/><path d="m4.9 4.9 14.2 14.2"/>',
  list: '<path d="M8 6h13"/><path d="M8 12h13"/><path d="M8 18h13"/><path d="M3 6h.01"/><path d="M3 12h.01"/><path d="M3 18h.01"/>',
  edit: '<path d="M21.17 6.81a1 1 0 0 0-3.99-3.99L3.84 16.17a2 2 0 0 0-.5.83l-1.32 4.35a.5.5 0 0 0 .62.62l4.35-1.32a2 2 0 0 0 .83-.5z"/>',
  user: '<circle cx="12" cy="8" r="5"/><path d="M20 21a8 8 0 0 0-16 0"/>',
  play: '<path d="m6 3 14 9-14 9z"/>',
  archive: '<rect width="20" height="5" x="2" y="3" rx="1"/><path d="M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8"/><path d="M10 12h4"/>',
  eye: '<path d="M2.06 12.35a1 1 0 0 1 0-.7 10.75 10.75 0 0 1 19.88 0 1 1 0 0 1 0 .7 10.75 10.75 0 0 1-19.88 0"/><circle cx="12" cy="12" r="3"/>',
  pin: '<path d="M12 17v5"/><path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/>',
  bot: '<path d="M12 8V4H8"/><rect width="16" height="12" x="4" y="8" rx="2"/><path d="M2 14h2"/><path d="M20 14h2"/><path d="M15 13v2"/><path d="M9 13v2"/>',
};

export function icon(name, cls = "") {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("class", `icon ${cls}`.trim());
  svg.innerHTML = ICONS[name] || "";
  return svg;
}

export function brandMark() {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 32 32");
  svg.setAttribute("class", "brand-mark");
  svg.setAttribute("aria-hidden", "true");
  svg.innerHTML =
    '<rect class="bm-bg" width="32" height="32" rx="8"/>' +
    '<rect class="bm-line" x="8" y="9" width="15" height="15" rx="4.5"/>' +
    '<circle class="bm-line" cx="15.5" cy="16.5" r="3.5"/>' +
    '<circle class="bm-dot" cx="24" cy="9" r="4.5"/>';
  return svg;
}

export const kbd = (key) => h("span", { class: "kbd", "aria-hidden": "true" }, key);

// ---------------------------------------------------------------------------- formatting
const sameDay = (a, b) => a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();

export function relTime(iso) {
  if (!iso) return "—";
  const date = new Date(iso);
  const now = new Date();
  const seconds = (now - date) / 1000;
  if (seconds < 0) return shortDate(iso);
  if (seconds < 45) return "Just now";
  if (seconds < 3600) return `${Math.max(1, Math.round(seconds / 60))} min`;
  if (sameDay(date, now)) return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (sameDay(date, yesterday)) return "Yesterday";
  if (seconds < 6 * 86400) return date.toLocaleDateString([], { weekday: "short" });
  if (date.getFullYear() === now.getFullYear()) return date.toLocaleDateString([], { day: "numeric", month: "short" });
  return date.toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" });
}

/** Compact date + time for schedules ("Mon 30 Dec, 18:00"), year added when it isn't this year. */
export function shortDate(iso) {
  if (!iso) return "—";
  const date = new Date(iso);
  const opts = { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" };
  if (date.getFullYear() !== new Date().getFullYear()) opts.year = "numeric";
  return date.toLocaleString([], opts);
}

export function fullTime(iso) {
  if (!iso) return "—";
  return new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
}

/** "in 3 days", "2 hours ago". */
export function fromNow(iso) {
  if (!iso) return "";
  const diff = (new Date(iso) - Date.now()) / 1000;
  const abs = Math.abs(diff);
  const rtf = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
  const units = [["year", 31536000], ["month", 2592000], ["week", 604800], ["day", 86400], ["hour", 3600], ["minute", 60]];
  for (const [unit, secs] of units) if (abs >= secs) return rtf.format(Math.round(diff / secs), unit);
  return diff >= 0 ? "in less than a minute" : "just now";
}

export function timeZoneName() {
  try { return Intl.DateTimeFormat().resolvedOptions().timeZone || "local time"; } catch { return "local time"; }
}

const pad2 = (n) => String(n).padStart(2, "0");

/** UTC ISO string -> value for <input type="datetime-local"> in the browser's time zone. */
export function isoToLocalInput(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}T${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

/** <input type="datetime-local"> value (local time) -> UTC ISO string with Z, or null. */
export function localInputToIso(value) {
  if (!value) return null;
  const d = new Date(value); // date-time without offset is parsed as local time
  if (Number.isNaN(d.getTime())) return null;
  return toIsoZ(d);
}

export function toIsoZ(date) {
  return date.toISOString().replace(/\.\d{3}Z$/, "Z");
}

export function bytes(n) {
  if (n == null) return "—";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  return `${(n / 1048576).toFixed(1)} MB`;
}

export function formatDuration(seconds) {
  if (seconds == null || Number.isNaN(Number(seconds))) return "";
  const s = Number(seconds);
  if (s < 60) return `${s.toFixed(1)} s`;
  return `${Math.floor(s / 60)}:${pad2(Math.round(s % 60))} min`;
}

export function aspectLabel(w, hgt) {
  if (!w || !hgt) return "";
  const r = w / hgt;
  const known = [["9:16", 9 / 16], ["4:5", 0.8], ["1:1", 1], ["1.91:1", 1.91], ["16:9", 16 / 9], ["3:4", 0.75], ["4:3", 4 / 3], ["2:3", 2 / 3]];
  for (const [label, v] of known) if (Math.abs(r - v) / v < 0.015) return label;
  return `${r.toFixed(2)}:1`;
}

export function plural(n, one, many = `${one}s`) {
  return `${Number(n || 0).toLocaleString()} ${n === 1 ? one : many}`;
}

export function truncate(text, max) {
  const chars = Array.from(text || "");
  return chars.length > max ? `${chars.slice(0, max).join("")}…` : chars.join("");
}

// ---------------------------------------------------------------------------- statuses & badges
const STATUS = {
  post: {
    pending: "Pending", changes_requested: "Changes requested", approved: "Scheduled", publishing: "Publishing",
    published: "Published", failed: "Failed", rejected: "Rejected", cancelled: "Cancelled",
  },
  action: {
    pending: "Pending", approved: "Queued", executing: "Running", done: "Done", failed: "Failed",
    rejected: "Rejected", cancelled: "Cancelled",
  },
  quarantine: { held: "Held", released: "Released", blocked: "Blocked" },
};

export function statusLabel(status, domain = "post") {
  return (STATUS[domain] && STATUS[domain][status]) || String(status || "").replace(/_/g, " ");
}

export function statusPill(status, domain = "post") {
  return h("span", { class: `pill ${status}` }, statusLabel(status, domain));
}

export const KIND_LABELS = { reel: "Reel", carousel: "Carousel", photo: "Photo" };
const KIND_ICONS = { reel: "reel", carousel: "carousel", photo: "image" };

export function kindBadge(kind, count) {
  const label = KIND_LABELS[kind] || kind;
  return h(
    "span",
    { class: `kind kind-${kind}`, title: count > 1 ? `${label} · ${count} items` : label },
    icon(KIND_ICONS[kind] || "image", "sm"),
    h("span", {}, label),
    kind === "carousel" && count ? h("span", { class: "kind-count" }, String(count)) : null,
  );
}

const EVENT_TEXT = {
  created: "Submitted",
  edited: "Edited",
  updated: "Edited",
  approved: "Approved",
  scheduled: "Scheduled",
  rescheduled: "Rescheduled",
  unscheduled: "Unscheduled",
  changes_requested: "Changes requested",
  rejected: "Rejected",
  publishing: "Publishing started",
  published: "Published on Instagram",
  failed: "Failed",
  retried: "Retried",
  cancelled: "Cancelled",
  superseded: "Replaced by a revision",
  executing: "Started",
  executed: "Executed",
  done: "Done",
  held: "Held",
  released: "Released",
  blocked: "Blocked",
};

export function eventLabel(type) {
  if (!type) return "Event";
  const key = String(type).split(".").pop();
  if (EVENT_TEXT[key]) return EVENT_TEXT[key];
  const text = key.replace(/_/g, " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/**
 * History actor as a readable name: "agent:atlas@nova" -> "atlas (agent) on nova", "agent:atlas" -> "atlas (agent)",
 * "operator:admin" -> "admin", "worker" / "system" -> "the worker" / "the system". Agent names can't contain "@".
 */
export function actorName(actor) {
  if (!actor) return "";
  const text = String(actor);
  const colon = text.indexOf(":");
  const kind = colon < 0 ? text : text.slice(0, colon);
  const name = colon < 0 ? "" : text.slice(colon + 1);
  if (kind === "system" || kind === "worker") return `the ${kind}`;
  if (!name) return kind;
  if (kind === "agent") {
    const at = name.indexOf("@");
    return at > 0 ? `${name.slice(0, at)} (agent) on ${name.slice(at + 1)}` : `${name} (agent)`;
  }
  return name;
}

/**
 * The agent of a post, interaction or change ({id, name} | null) as a node: a link to the agent, or plain text
 * inside rows that are links themselves (link: false). A deleted agent (id null) keeps its name, greyed.
 */
export function agentRef(agent, { link = true } = {}) {
  if (!agent || !agent.name) return null;
  if (agent.id == null) return h("span", { class: "agent-ref deleted", title: "This agent was deleted" }, agent.name);
  if (!link) return h("span", { class: "agent-ref" }, agent.name);
  return h("a", { class: "agent-ref", href: `#/agents/${encodeURIComponent(agent.id)}`, title: `Open agent ${agent.name}` }, agent.name);
}

/** Timeline of {type, actor, message, created_at} events. Messages are inserted as text. */
export function historySection(events) {
  const list = Array.isArray(events) ? events : [];
  return h(
    "section",
    { class: "section" },
    h("div", { class: "section-head" }, h("h3", {}, "History")),
    list.length
      ? h(
          "ol",
          { class: "timeline" },
          list.map((e) => {
            const kind = String(e.actor || "").split(":")[0];
            const named = ["operator", "agent", "worker", "system"].includes(kind) ? actorName(e.actor) : "";
            const who = named && named !== kind ? ` by ${named}` : "";
            return h(
              "li",
              {},
              h("time", { datetime: e.created_at, title: fullTime(e.created_at) }, fullTime(e.created_at)),
              h("div", {}, h("div", {}, `${eventLabel(e.type)}${who}`), e.message ? h("div", { class: "tl-msg" }, e.message) : null),
            );
          }),
        )
      : h("p", { class: "muted" }, "No events recorded."),
  );
}

// ---------------------------------------------------------------------------- captions & untrusted text
const TOKEN_RE = /(^|[^\p{L}\p{N}_&.@#])(#[\p{L}\p{M}\p{N}_]+|@[A-Za-z0-9._]{1,30})/gu;
const HASHTAG_RE = /(^|[^\p{L}\p{N}_&])#[\p{L}\p{M}\p{N}_]+/gu;
const MENTION_RE = /(^|[^\p{L}\p{N}_.@])@[A-Za-z0-9._]{1,30}/gu;

/** Approximate Instagram counters: code points (like the server), hashtags, mentions. */
export function captionStats(text) {
  const t = text || "";
  return { chars: Array.from(t).length, hashtags: [...t.matchAll(HASHTAG_RE)].length, mentions: [...t.matchAll(MENTION_RE)].length };
}

/** Caption as text nodes, with hashtags and mentions wrapped in spans (textContent only). */
export function richText(text) {
  const t = text || "";
  const frag = document.createDocumentFragment();
  let last = 0;
  for (const m of t.matchAll(TOKEN_RE)) {
    const start = m.index + m[1].length;
    if (start > last) frag.append(document.createTextNode(t.slice(last, start)));
    frag.append(h("span", { class: m[2][0] === "#" ? "tag" : "mention" }, m[2]));
    last = start + m[2].length;
  }
  if (last < t.length) frag.append(document.createTextNode(t.slice(last)));
  return frag;
}

const CP_NAMES = {
  0x00ad: "Soft hyphen", 0x061c: "Arabic letter mark", 0x180e: "Mongolian vowel separator",
  0x200b: "Zero width space", 0x200c: "Zero width non-joiner", 0x200d: "Zero width joiner",
  0x200e: "Left-to-right mark", 0x200f: "Right-to-left mark",
  0x202a: "Left-to-right embedding", 0x202b: "Right-to-left embedding", 0x202c: "Pop directional formatting",
  0x202d: "Left-to-right override", 0x202e: "Right-to-left override",
  0x2060: "Word joiner", 0x2061: "Function application", 0x2062: "Invisible times", 0x2063: "Invisible separator",
  0x2064: "Invisible plus", 0x2066: "Left-to-right isolate", 0x2067: "Right-to-left isolate",
  0x2068: "First strong isolate", 0x2069: "Pop directional isolate", 0xfeff: "Zero width no-break space (BOM)",
  0xfff9: "Interlinear annotation anchor", 0xfffa: "Interlinear annotation separator", 0xfffb: "Interlinear annotation terminator",
};

function isHiddenCodePoint(cp) {
  return (
    (cp >= 0x200b && cp <= 0x200f) || (cp >= 0x2060 && cp <= 0x2064) || cp === 0xfeff ||
    (cp >= 0x202a && cp <= 0x202e) || (cp >= 0x2066 && cp <= 0x2069) ||
    (cp < 0x20 && cp !== 0x0a && cp !== 0x09 && cp !== 0x0d) || (cp >= 0x7f && cp <= 0x9f) ||
    cp === 0x00ad || cp === 0x061c || cp === 0x180e || (cp >= 0xfff9 && cp <= 0xfffb)
  );
}
const isTag = (cp) => cp >= 0xe0000 && cp <= 0xe007f;
const isVariationSelector = (cp) => (cp >= 0xfe00 && cp <= 0xfe0f) || (cp >= 0xe0100 && cp <= 0xe01ef);
const cpHex = (cp) => `U+${cp.toString(16).toUpperCase().padStart(4, "0")}`;

function cpBadge(label, title, decoded) {
  return h(
    "span",
    { class: "cp-mark", title },
    label,
    decoded ? h("span", { class: "cp-decoded" }, ` “${decoded}”`) : null,
  );
}

/**
 * Untrusted text as plain text nodes, with invisible, bidi, control and tag characters replaced by visible
 * <U+XXXX> badges so smuggled content can't hide. Runs of tag characters and of variation selectors are
 * grouped into one badge with the decoded payload. Returns {node, hidden} (hidden = characters marked).
 */
export function markInvisible(text) {
  const frag = document.createDocumentFragment();
  const chars = Array.from(text || "");
  let buf = "";
  let hidden = 0;
  const flush = () => {
    if (buf) frag.append(document.createTextNode(buf));
    buf = "";
  };
  for (let i = 0; i < chars.length; i++) {
    const cp = chars[i].codePointAt(0);
    if (isTag(cp)) {
      let j = i;
      let decoded = "";
      while (j < chars.length && isTag(chars[j].codePointAt(0))) {
        const c = chars[j].codePointAt(0);
        if (c >= 0xe0020 && c <= 0xe007e) decoded += String.fromCharCode(c - 0xe0000);
        j++;
      }
      const n = j - i;
      flush();
      hidden += n;
      frag.append(cpBadge(n > 1 ? `<U+E00xx ×${n}>` : `<${cpHex(cp)}>`, `${plural(n, "Unicode tag character")} (U+E0000–U+E007F), invisible to people`, decoded));
      i = j - 1;
      continue;
    }
    if (isVariationSelector(cp)) {
      let j = i;
      const bytesOut = [];
      let supplement = false;
      while (j < chars.length && isVariationSelector(chars[j].codePointAt(0))) {
        const c = chars[j].codePointAt(0);
        if (c >= 0xe0100) supplement = true;
        bytesOut.push(c <= 0xfe0f ? c - 0xfe00 : c - 0xe0100 + 16);
        j++;
      }
      const n = j - i;
      if (n === 1 && !supplement) {
        buf += chars[i]; // a lone emoji presentation selector is normal
        continue;
      }
      let decoded = "";
      try { decoded = new TextDecoder("utf-8", { fatal: false }).decode(new Uint8Array(bytesOut)).replace(/[^\P{C}\n]/gu, ""); } catch { decoded = ""; }
      flush();
      hidden += n;
      frag.append(cpBadge(`<VS ×${n}>`, `${plural(n, "variation selector")}: can carry hidden bytes`, decoded));
      i = j - 1;
      continue;
    }
    if (isHiddenCodePoint(cp)) {
      flush();
      hidden += 1;
      frag.append(cpBadge(`<${cpHex(cp)}>`, CP_NAMES[cp] || (cp < 0x20 || (cp >= 0x7f && cp <= 0x9f) ? "Control character" : "Invisible character")));
      continue;
    }
    buf += chars[i];
  }
  flush();
  return { node: frag, hidden };
}

/** Word-level diff of two texts as text nodes plus <del>/<ins>. */
export function diffNodes(before, after) {
  const tokenize = (s) => (s || "").match(/\s+|[^\s]+/g) || [];
  const a = tokenize(before);
  const b = tokenize(after);
  const n = a.length;
  const m = b.length;
  const frag = document.createDocumentFragment();
  if (n * m > 4000000) {
    frag.append(h("del", {}, before || ""), document.createTextNode("\n"), h("ins", {}, after || ""));
    return frag;
  }
  const w = m + 1;
  const dp = new Uint16Array((n + 1) * w);
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      dp[i * w + j] = a[i] === b[j] ? dp[(i + 1) * w + j + 1] + 1 : Math.max(dp[(i + 1) * w + j], dp[i * w + j + 1]);
    }
  }
  const ops = [];
  const push = (type, text) => {
    const last = ops[ops.length - 1];
    if (last && last.type === type) last.text += text;
    else ops.push({ type, text });
  };
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) { push("same", a[i]); i++; j++; }
    else if (dp[(i + 1) * w + j] >= dp[i * w + j + 1]) { push("del", a[i]); i++; }
    else { push("ins", b[j]); j++; }
  }
  while (i < n) push("del", a[i++]);
  while (j < m) push("ins", b[j++]);
  for (const op of ops) frag.append(op.type === "same" ? document.createTextNode(op.text) : h(op.type, {}, op.text));
  return frag;
}

/** Instagram profile link for a plausible username; plain text otherwise. */
export function igUserLink(username) {
  if (!username) return null;
  const name = String(username).replace(/^@/, "");
  if (!/^[A-Za-z0-9._]{1,30}$/.test(name)) return h("span", {}, `@${name}`);
  return h("a", { href: `https://www.instagram.com/${name}/`, target: "_blank", rel: "noopener noreferrer" }, `@${name}`);
}

export function igMediaLink(code, label) {
  if (!code || !/^[A-Za-z0-9_-]{1,64}$/.test(String(code))) return null;
  return h("a", { class: "ext-link", href: `https://www.instagram.com/p/${code}/`, target: "_blank", rel: "noopener noreferrer" }, label || code, icon("external", "sm"));
}

// ---------------------------------------------------------------------------- feedback
export function toast(message, kind = "info") {
  const host = document.getElementById("toasts");
  const el = h("div", { class: `toast ${kind}` }, icon(kind === "error" ? "alert" : "check"), h("span", {}, message));
  host.append(el);
  setTimeout(() => el.remove(), kind === "error" ? 7000 : 3500);
}

export async function withBusy(button, fn) {
  if (button.disabled) return undefined;
  const original = [...button.childNodes];
  const width = button.offsetWidth;
  button.disabled = true;
  button.style.minWidth = `${width}px`;
  button.replaceChildren(h("span", { class: "spinner", "aria-hidden": "true" }));
  button.setAttribute("aria-busy", "true");
  try {
    return await fn();
  } finally {
    button.disabled = false;
    button.removeAttribute("aria-busy");
    button.style.minWidth = "";
    button.replaceChildren(...original);
  }
}

export function copyText(text, label = "Copied") {
  const done = () => toast(label);
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(done, () => fallbackCopy(text, done));
  } else {
    fallbackCopy(text, done);
  }
}

function fallbackCopy(text, done) {
  const area = h("textarea", { class: "sr-only", readonly: true });
  area.value = text;
  document.body.append(area);
  area.select();
  try { document.execCommand("copy"); done(); } catch { toast("Copy failed. Select the text and copy it manually.", "error"); }
  area.remove();
}

/**
 * Modal dialog. `actions`: [{label, value, kind: "primary"|"danger"|"", autofocus}].
 * Resolves with the chosen action's value, or null when dismissed. Ctrl+Enter picks the main action, Esc cancels.
 */
export function openDialog({ title, body, actions, onAction }) {
  return new Promise((resolve) => {
    const dialog = h("dialog", { class: "modal", "aria-labelledby": "dialog-title" });
    const foot = h("div", { class: "modal-foot" });
    let settled = false;
    let mainButton = null;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      dialog.close();
      dialog.remove();
      resolve(value);
    };
    for (const action of actions) {
      const btn = h("button", { class: `btn ${action.kind || ""}`, type: "button" }, action.label);
      btn.addEventListener("click", async () => {
        if (onAction && action.value !== null) {
          const ok = await withBusy(btn, () => onAction(action.value));
          if (ok === false) return;
        }
        finish(action.value);
      });
      if (action.autofocus) queueMicrotask(() => btn.focus());
      if (action.value !== null && (action.kind === "primary" || action.kind === "danger" || !mainButton)) mainButton = btn;
      foot.append(btn);
    }
    dialog.append(h("div", { class: "modal-body" }, h("h2", { id: "dialog-title" }, title), body), foot);
    dialog.addEventListener("cancel", (e) => { e.preventDefault(); finish(null); });
    dialog.addEventListener("click", (e) => { if (e.target === dialog) finish(null); });
    dialog.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && mainButton) {
        e.preventDefault();
        mainButton.click();
      }
    });
    document.body.append(dialog);
    dialog.showModal();
  });
}

export async function confirmDialog({ title, message, confirmLabel = "Confirm", danger = false }) {
  const value = await openDialog({
    title,
    body: typeof message === "string" ? h("p", {}, message) : message,
    actions: [
      { label: "Cancel", value: null },
      { label: confirmLabel, value: true, kind: danger ? "danger" : "primary", autofocus: true },
    ],
  });
  return value === true;
}

// ---------------------------------------------------------------------------- form pieces
let uid = 0;
export const nextId = (prefix = "f") => `${prefix}-${++uid}`;

export function field({ label, control, help, error, id }) {
  const controlId = id || control.id || nextId();
  control.id = controlId;
  const helpId = help ? `${controlId}-help` : null;
  if (helpId) control.setAttribute("aria-describedby", helpId);
  return h(
    "div",
    { class: "field" },
    h("label", { for: controlId }, label),
    control,
    help ? h("div", { class: "help", id: helpId }, help) : null,
    error ? h("div", { class: "error-text" }, error) : null,
  );
}

export function switchControl({ label, checked, onChange, description, disabled = false }) {
  const input = h("input", { type: "checkbox", role: "switch", checked, disabled });
  input.addEventListener("change", () => onChange(input.checked));
  return h(
    "label",
    { class: `switch${disabled ? " disabled" : ""}` },
    input,
    h("span", { class: "track", "aria-hidden": "true" }),
    h("span", {}, label, description ? h("span", { class: "check-desc" }, description) : null),
  );
}

export function skeleton(width, height = 12) {
  const el = h("span", { class: "skeleton" });
  el.style.width = typeof width === "number" ? `${width}px` : width;
  el.style.height = `${height}px`;
  return el;
}

export function errorBlock(title, message, onRetry) {
  return h(
    "div",
    { class: "error-block", role: "alert" },
    icon("alert"),
    h(
      "div",
      {},
      h("div", { class: "error-title" }, title),
      h("div", { class: "error-msg" }, message),
      onRetry ? h("button", { class: "text-btn", type: "button", onClick: onRetry }, "Try again") : null,
    ),
  );
}

export function isTyping(event) {
  const t = event.target;
  return t && (t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT", "VIDEO"].includes(t.tagName));
}
