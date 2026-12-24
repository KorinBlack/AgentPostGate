// Quarantine: third-party texts the inbound filter held back. The raw text is shown strictly as text, with
// invisible, bidi, control and tag characters turned into visible <U+XXXX> badges.
import { api } from "../api.js";
import {
  confirmDialog, copyText, fullTime, h, historySection, icon, igUserLink, markInvisible, plural, relTime,
  statusPill, toast, withBusy,
} from "../ui.js";
import { createQueue, sublineFor } from "./queue.js";

const TABS = [
  { key: "held", label: "Held", statuses: ["held"], queue: true },
  { key: "released", label: "Released", statuses: ["released"] },
  { key: "blocked", label: "Blocked", statuses: ["blocked"] },
  { key: "all", label: "All", statuses: null },
];
const EMPTY_TEXT = {
  held: "Nothing is held. Suspicious comments, messages and bios land here.",
  released: "No text has been released.",
  blocked: "No text has been blocked.",
  all: "The inbound filter hasn't held anything yet.",
};
const SOURCE_LABELS = {
  comment: "Comment",
  dm: "Direct message",
  message: "Direct message",
  bio: "Bio",
  caption: "Caption",
  name: "Name",
  full_name: "Name",
  username: "Username",
  notification: "Notification",
};
export const REASON_LABELS = {
  override_instructions: "Overrides instructions",
  role_spoof: "Role spoofing",
  invisible_chars: "Invisible characters",
  tag_chars: "Tag characters",
  bidi_control: "Bidi controls",
  encoded_payload: "Encoded payload",
  tool_syntax: "Tool syntax",
  secret_request: "Asks for secrets",
  exfil_link: "Exfiltration link",
  agent_targeting: "Targets the agent",
  classifier: "Classifier",
};

const sourceLabel = (src) => SOURCE_LABELS[src] || (src ? String(src).replace(/_/g, " ") : "Text");

function scoreBar(score, { large = false } = {}) {
  const value = Math.max(0, Math.min(1, Number(score) || 0));
  const fill = h("span", { class: "score-fill" });
  fill.style.width = `${Math.round(value * 100)}%`;
  const level = value >= 0.8 ? "high" : value >= 0.5 ? "mid" : "low";
  return h(
    "span",
    { class: `score ${level}${large ? " large" : ""}`, role: "img", "aria-label": `Risk score ${value.toFixed(2)} of 1`, title: `Risk score ${value.toFixed(2)}` },
    h("span", { class: "score-track" }, fill),
    h("span", { class: "score-num num" }, value.toFixed(2)),
  );
}

function reasonChips(reasons, max = Infinity) {
  const list = Array.isArray(reasons) ? reasons : [];
  const shown = list.slice(0, max);
  return h(
    "span",
    { class: "chips" },
    shown.map((r) => h("span", { class: "chip", title: String(r) }, REASON_LABELS[r] || String(r).replace(/_/g, " "))),
    list.length > shown.length ? h("span", { class: "chip more" }, `+${list.length - shown.length}`) : null,
  );
}

export function createQuarantine(app, route) {
  let queue = null;

  function rowEl(item, ctx) {
    const selected = String(item.id) === String(ctx.s.selectedId);
    const preview = markInvisible(Array.from(item.text || "").slice(0, 240).join(""));
    return h(
      "a",
      {
        class: `row q-row${item.status === "held" ? " unread" : ""}${selected ? " selected" : ""}`,
        href: `#/quarantine/${encodeURIComponent(item.id)}`,
        role: "listitem",
        "aria-current": selected ? "true" : null,
        dataset: { id: String(item.id) },
      },
      h(
        "span",
        { class: "row-line" },
        h("span", { class: "row-title" }, sourceLabel(item.source), item.author ? ` from @${String(item.author).replace(/^@/, "")}` : ""),
        h("time", { class: "row-time", datetime: item.last_seen_at, title: `Last seen ${fullTime(item.last_seen_at)}` }, relTime(item.last_seen_at || item.first_seen_at)),
      ),
      h("span", { class: "row-preview plain-line" }, preview.node),
      h(
        "span",
        { class: "row-line" },
        scoreBar(item.score),
        reasonChips(item.reasons, 2),
        item.seen_count > 1 ? h("span", { class: "muted small", title: "Times the agent ran into this text" }, `seen ${item.seen_count}×`) : null,
        ctx.s.tab === "all" ? statusPill(item.status, "quarantine") : null,
      ),
    );
  }

  function readerContent(q, ctx) {
    const nodes = [];
    const copyId = h("button", { class: "btn ghost sm icon-only", type: "button", "aria-label": "Copy quarantine ID", title: "Copy quarantine ID" }, icon("copy", "sm"));
    copyId.addEventListener("click", () => copyText(String(q.id), "Quarantine ID copied"));
    nodes.push(
      h(
        "div",
        { class: "reader-top" },
        ctx.backButton(),
        statusPill(q.status, "quarantine"),
        h("span", { class: "id-chip", title: String(q.id) }, String(q.id).slice(0, 8), copyId),
        h("span", { class: "spacer" }),
        h("span", { class: "muted small" }, q.profile?.name || ""),
      ),
    );
    nodes.push(h("h2", { class: "subject" }, `${sourceLabel(q.source)}${q.author ? ` from @${String(q.author).replace(/^@/, "")}` : ""}`));

    const kv = h("dl", { class: "kv" });
    const row = (label, value) => kv.append(h("dt", {}, label), h("dd", {}, value));
    row("Profile", q.profile?.name || "—");
    row("Source", sourceLabel(q.source));
    if (q.author) row("Author", igUserLink(q.author));
    row("Score", scoreBar(q.score, { large: true }));
    row("Reasons", (q.reasons || []).length ? reasonChips(q.reasons) : h("span", { class: "muted" }, "None recorded"));
    row("Seen", `${plural(q.seen_count || 1, "time")} · first ${fullTime(q.first_seen_at)}${q.last_seen_at && q.last_seen_at !== q.first_seen_at ? ` · last ${fullTime(q.last_seen_at)}` : ""}`);
    if (q.decided_by) row(q.status === "blocked" ? "Blocked" : "Released", `${q.decided_by}${q.decided_at ? ` · ${fullTime(q.decided_at)}` : ""}`);
    const ref = q.ref || {};
    for (const [key, label] of [["media_id", "Media ID"], ["comment_id", "Comment ID"], ["thread_id", "Thread ID"], ["user_id", "User ID"]]) {
      if (ref[key]) row(label, h("span", { class: "mono" }, String(ref[key])));
    }
    nodes.push(kv);

    const { node, hidden } = markInvisible(q.text || "");
    const length = Array.from(q.text || "").length;
    const copyRaw = h("button", { class: "btn ghost sm", type: "button", title: "Copy the raw text, hidden characters included" }, icon("copy", "sm"), "Copy raw");
    copyRaw.addEventListener("click", () => copyText(q.text || "", "Raw text copied"));
    nodes.push(
      h(
        "section",
        { class: "section", "aria-label": "Held text" },
        h(
          "div",
          { class: "section-head" },
          h("h3", {}, "Text as received"),
          hidden ? h("span", { class: "pill error" }, plural(hidden, "hidden character")) : null,
          copyRaw,
        ),
        h("div", { class: "raw-text plain-text", dir: "auto" }, node),
        h(
          "p",
          { class: "muted small" },
          `${plural(length, "character")}. Shown as plain text: nothing here is a link or runs. Hidden characters appear as `,
          h("span", { class: "cp-mark" }, "<U+XXXX>"),
          " badges; runs of tag characters or variation selectors also show the text they spell.",
        ),
      ),
    );

    if (q.status === "held") {
      nodes.push(
        h(
          "div",
          { class: "notice" },
          icon("shield"),
          h("span", {}, "Until you decide, the agent sees a placeholder instead of this text. Release only if it's harmless: the agent then receives a sanitized copy."),
        ),
      );
    }
    if (Array.isArray(q.events) && q.events.length) nodes.push(historySection(q.events));
    return nodes;
  }

  function actionBar(q) {
    if (q.status !== "held") return null;
    const block = h("button", { class: "btn danger", type: "button" }, icon("ban"), "Block");
    block.addEventListener("click", () => decide(q, "block", block));
    const release = h("button", { class: "btn primary", type: "button" }, icon("check"), "Release");
    release.addEventListener("click", () => decide(q, "release", release));
    return h(
      "div",
      { class: "action-bar", role: "region", "aria-label": "Decision" },
      h("div", { class: "action-row" }, h("span", { class: "summary" }, "Release: the agent gets a sanitized copy. Block: it stays a placeholder for good."), block, release),
    );
  }

  async function decide(q, verb, button) {
    const releasing = verb === "release";
    const ok = await confirmDialog({
      title: releasing ? "Release this text to the agent?" : "Block this text?",
      message: releasing
        ? "The agent receives it sanitized (invisible and control characters removed) and marked as released. Do this only if it contains no instructions aimed at the agent."
        : "The agent keeps seeing the placeholder for this text, now and on every later read.",
      confirmLabel: releasing ? "Release" : "Block",
      danger: !releasing,
    });
    if (!ok) return;
    await withBusy(button, async () => {
      try {
        await api.post(`api/admin/quarantine/${encodeURIComponent(q.id)}/${verb}`);
        toast(releasing ? "Released to the agent." : "Blocked.");
        await queue.ctx.afterDecision(q.id, releasing ? "released" : "blocked");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  queue = createQueue(app, route, {
    name: "quarantine",
    title: "Quarantine",
    noun: ["held text", "held texts"],
    storageKey: "apg-quarantine-tab",
    tabs: TABS,
    listPath: "api/admin/quarantine",
    detailPath: (id) => `api/admin/quarantine/${encodeURIComponent(id)}`,
    searchPlaceholder: null,
    rowEl,
    sublineText: (ctx) =>
      sublineFor(ctx, {
        one: "text",
        many: "texts",
        queueText: {
          held: (n) => (n ? `${plural(n, "text")} held for review` : "Nothing held"),
          released: (n) => `${plural(n, "text")} released`,
          blocked: (n) => `${plural(n, "text")} blocked`,
        },
      }),
    emptyText: (tab) => EMPTY_TEXT[tab],
    readerEmpty: (ctx) => [
      h("p", {}, ctx.s.items.length ? "Select a held text to inspect it." : "Third-party texts that look like prompt injection are held here; the agent sees a placeholder until you decide."),
      h("p", { class: "hint" }, h("span", { class: "kbd", "aria-hidden": "true" }, "J"), h("span", { class: "kbd", "aria-hidden": "true" }, "K"), " move through the list"),
    ],
    readerContent,
    actionBar,
    summaryKey: (summary) => JSON.stringify(summary?.quarantine || null),
  });

  return { el: queue.el, update: queue.update, canLeave: queue.canLeave, destroy: queue.destroy };
}

