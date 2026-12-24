// Posts: the review queue for Reels, carousels and photos. List (left); preview, caption editor,
// schedule and the decision bar (right). Published posts also get their changes (edit caption, archive,
// delete, pinned comment), the agent's change proposals and correction requests (SPEC section 9).
import { api } from "../api.js";
import {
  KIND_LABELS, actorName, agentRef, aspectLabel, bytes, captionStats, clear, copyText, diffNodes, errorBlock, field,
  formatDuration, fromNow, fullTime, h, historySection, icon, isoToLocalInput, kbd, kindBadge, localInputToIso,
  openDialog, plural, relTime, richText, shortDate, statusPill, timeZoneName, toast, truncate, withBusy,
} from "../ui.js";
import { createQueue, sublineFor } from "./queue.js";

const TABS = [
  { key: "pending", label: "Pending", statuses: ["pending"], queue: true },
  { key: "scheduled", label: "Scheduled", statuses: ["approved", "publishing"] },
  { key: "changes", label: "Changes requested", statuses: ["changes_requested"] },
  { key: "published", label: "Published", statuses: ["published"] },
  {
    key: "post_changes",
    label: "Changes",
    listPath: "api/admin/post-changes",
    search: false,
    filters: [
      { key: "pending", label: "Waiting for review", status: "pending" },
      { key: "failed", label: "Failed", status: "failed" },
    ],
    // pending proposals, from the summary (the list's own counts only exist once the tab was opened)
    count: (ctx) => {
      const fromSummary = ctx.app.state.stats?.post_changes?.pending;
      return Number(fromSummary ?? ctx.s.altCounts["api/admin/post-changes"]?.pending) || 0;
    },
    // hidden against an older server whose summary has no post_changes
    visible: (ctx) => !ctx.app.state.stats || "post_changes" in ctx.app.state.stats,
  },
  { key: "failed", label: "Failed", statuses: ["failed"], queue: true },
  { key: "rejected", label: "Rejected", statuses: ["rejected"] },
  { key: "all", label: "All", statuses: null },
];
const EMPTY_TEXT = {
  pending: "No posts are waiting for review.",
  scheduled: "Nothing is scheduled.",
  changes: "No post is waiting for a revision.",
  published: "Nothing has been published yet.",
  failed: "No publication has failed.",
  rejected: "No post has been rejected.",
  all: "No agent has submitted a post yet.",
};
const EDITABLE = new Set(["pending", "approved", "failed"]);
const MAX_CAPTION = 2200;
const MAX_HASHTAGS = 30;
const MAX_COMMENT = 2200;
const PREVIEW_CHARS = 125;

// Published posts (SPEC section 9)
const CHANGE_LABELS = { edit_caption: "Edit caption", archive: "Archive", unarchive: "Unarchive", delete: "Delete", pin_comment: "Pinned comment" };
const ORIGIN_LABELS = { operator: "Operator", agent: "Agent proposal", system: "System" };
const VISIBILITY_LABELS = { live: "Live", archived: "Archived", deleted: "Deleted" };
const TEXT_CHANGES = new Set(["edit_caption", "pin_comment"]);
const IN_FLIGHT = new Set(["approved", "executing"]);
const RECENTLY_DELETED = "Instagram keeps a deleted post for 30 days in “Recently deleted”. Only the Instagram app can restore it, not AgentPostGate.";

const PROPOSAL_TITLES = {
  edit_caption: "the new caption",
  pin_comment: "the pinned comment",
  archive: "archiving the post",
  unarchive: "unarchiving the post",
  delete: "deleting the post",
};
const proposalTitle = (type) => PROPOSAL_TITLES[type] || `the change (${String(type || "").replace(/_/g, " ")})`;
const changeLabel = (type) => CHANGE_LABELS[type] || String(type || "change").replace(/_/g, " ");
const isChangeItem = (item) => item && item.post_id != null && item.origin != null;
const byNewest = (a, b) => new Date(b.created_at || 0) - new Date(a.created_at || 0);
const enc = encodeURIComponent;

function visibilityPill(vis) {
  return h("span", { class: `pill vis-${vis}`, title: vis === "archived" ? "Hidden from the profile" : null }, VISIBILITY_LABELS[vis] || vis);
}

function changeTypeBadge(type) {
  return h("span", { class: `type-badge change-${type}` }, changeLabel(type));
}

/** Who asked for a change: "Proposal by atlas" for an agent (name greyed once the agent is deleted), else the origin. */
function originChip(c) {
  const fromAgent = c.origin === "agent" && c.agent?.name;
  const label = fromAgent ? h("span", {}, "Proposal by ", agentRef(c.agent, { link: false })) : ORIGIN_LABELS[c.origin] || c.origin || "";
  return h("span", { class: `origin origin-${c.origin}`, title: c.requested_by ? `Requested by ${actorName(c.requested_by)}` : null }, icon(c.origin === "agent" ? "send" : c.origin === "system" ? "settings" : "user", "sm"), label);
}

/** " · by atlas" for list rows (rows are links: plain text, no nested link). */
function byAgent(agent) {
  return agent?.name ? [" · by ", agentRef(agent, { link: false })] : null;
}

/** Counter nodes for a caption: characters, hashtags, mentions and the profile's disclosure. */
function captionCounterNodes(text, disclosure) {
  const st = captionStats(text);
  const counter = (label, bad, title) => h("span", { class: `counter${bad ? " bad" : ""}`, title }, bad ? icon("alert", "sm") : null, label);
  return {
    over: st.chars > MAX_CAPTION || st.hashtags > MAX_HASHTAGS,
    nodes: [
      counter(`${st.chars.toLocaleString()} / ${MAX_CAPTION.toLocaleString()} characters`, st.chars > MAX_CAPTION),
      counter(`${st.hashtags} / ${MAX_HASHTAGS} hashtags`, st.hashtags > MAX_HASHTAGS),
      counter(plural(st.mentions, "mention"), false),
      disclosure
        ? counter(text.includes(disclosure) ? "Disclosure included" : `Disclosure “${disclosure}” missing`, !text.includes(disclosure), `Required disclosure: ${disclosure}`)
        : null,
    ],
  };
}

/** "Type delete to confirm" field. attach(body) right after openDialog() disables the danger button until it matches. */
function typeToConfirm(word = "delete") {
  const input = h("input", { class: "input mono", autocomplete: "off", spellcheck: "false", autocapitalize: "none", placeholder: word });
  const wrap = field({ label: `Type “${word}” to confirm`, control: input });
  let button = null;
  const ok = () => input.value.trim().toLowerCase() === word;
  const sync = () => {
    input.removeAttribute("aria-invalid");
    if (button) button.disabled = !ok();
  };
  input.addEventListener("input", sync);
  return {
    field: wrap,
    ok,
    attach(body) {
      button = body.closest("dialog")?.querySelector(".modal-foot .btn.danger") || null;
      sync();
      queueMicrotask(() => input.focus());
    },
    invalid() {
      input.setAttribute("aria-invalid", "true");
      input.focus();
    },
  };
}

const mediaAssets = (d) => (d.assets || []).filter((a) => a.role !== "cover").sort((a, b) => (a.position ?? 0) - (b.position ?? 0));
const coverAsset = (d) => (d.assets || []).find((a) => a.role === "cover") || null;
const assetUrl = (d, a) => a.url || `api/admin/posts/${encodeURIComponent(d.id)}/assets/${encodeURIComponent(a.id)}`;
const kindNoun = (d) => (KIND_LABELS[d.kind] || "post").toLowerCase();
const profileName = (d) => d.profile?.name || "the profile";

function setAspect(el, asset) {
  if (asset && asset.width && asset.height) el.style.aspectRatio = `${asset.width} / ${asset.height}`;
}

function safeIgUrl(url) {
  try {
    const u = new URL(url);
    return u.protocol === "https:" && (u.hostname === "instagram.com" || u.hostname.endsWith(".instagram.com")) ? u.href : null;
  } catch {
    return null;
  }
}

function refList(value) {
  if (!value) return [];
  return (Array.isArray(value) ? value : [value]).map((v) => (typeof v === "object" ? v : { id: v })).filter((v) => v && v.id != null);
}

export function createPosts(app, route) {
  let ed = null; // edit state of the open post
  let live = {}; // nodes updated while typing
  let queue = null; // set below; the helpers only run after createQueue() returns
  const drafts = new Map(); // change id -> {text, base}: operator edits of pending agent proposals
  let focusChange = null; // {postId, changeId} to scroll to once the post renders

  // ------------------------------------------------------------------ edit state
  function initEd(d, keep = null) {
    const media = mediaAssets(d);
    const alts = media.map((_, i) => (Array.isArray(d.alt_texts) && d.alt_texts[i]) || "");
    const suggestedFuture = d.status === "pending" && !d.scheduled_at && d.suggested_at && new Date(d.suggested_at) > Date.now();
    const schedule = isoToLocalInput(d.scheduled_at) || (suggestedFuture ? isoToLocalInput(d.suggested_at) : "");
    const captions = d.auto_captions === true ? "on" : d.auto_captions === false ? "off" : "default";
    ed = {
      id: d.id,
      caption: d.caption || "",
      alts,
      schedule,
      captions,
      base: { caption: d.caption || "", alts: [...alts], schedule, captions },
      prefilled: Boolean(suggestedFuture),
      showOriginal: keep ? keep.showOriginal : false,
      expanded: keep ? keep.expanded : false,
      slide: keep && keep.slide < media.length ? keep.slide : 0,
      mode: null, // "changes" | "reject"
      reason: "",
      liveEdit: false, // editing the caption of a published post (submitted as an edit_caption change)
    };
  }
  const captionDirty = () => Boolean(ed) && ed.caption !== ed.base.caption;
  const altsDirty = () => Boolean(ed) && ed.alts.some((a, i) => a !== ed.base.alts[i]);
  const scheduleDirty = () => Boolean(ed) && ed.schedule !== ed.base.schedule;
  const captionsDirty = () => Boolean(ed) && ed.captions !== ed.base.captions;
  const isDirty = () => captionDirty() || altsDirty() || scheduleDirty() || captionsDirty();
  const draftsDirty = () => [...drafts.values()].some((dr) => dr.text !== dr.base);
  const anyDirty = () => isDirty() || draftsDirty();
  const markSaved = ({ schedule = true } = {}) => {
    ed.base.caption = ed.caption;
    ed.base.alts = [...ed.alts];
    ed.base.captions = ed.captions;
    if (schedule) ed.base.schedule = ed.schedule;
  };

  function disclosureFor(d) {
    const p = (queue?.ctx.s.profiles || []).find((x) => String(x.id) === String(d.profile?.id));
    return (p && p.required_disclosure) || "";
  }

  // ------------------------------------------------------------------ list rows
  function postMarkers(item) {
    const marks = [];
    if (item.visibility === "archived") marks.push(h("span", { class: "mark-chip", title: "Archived: hidden from the profile" }, icon("archive", "sm"), "Archived"));
    if (item.visibility === "deleted") marks.push(h("span", { class: "mark-chip bad", title: "Deleted from Instagram" }, icon("trash", "sm"), "Deleted"));
    if (item.correction_status === "requested") marks.push(h("span", { class: "mark-chip info", title: "Correction requested: waiting for the agent" }, icon("reply", "sm"), "Correction"));
    const n = Number(item.pending_changes) || 0;
    if (n > 0) marks.push(h("span", { class: "mark-chip warn", title: `${plural(n, "change")} waiting for review` }, icon("edit", "sm"), plural(n, "change")));
    return marks;
  }

  function postThumb(item) {
    return item && item.thumb_url
      ? h("img", { class: "thumb", src: item.thumb_url, alt: "", loading: "lazy", decoding: "async" })
      : h("span", { class: "thumb empty", "aria-hidden": "true" }, icon(item?.kind === "reel" ? "reel" : "image"));
  }

  /** Row of the Changes tab: a PostChange plus its post (PostListItem); opens the post. */
  function changeRowEl(item, ctx) {
    const post = item.post || {};
    const postId = item.post_id;
    const selected = String(postId) === String(ctx.s.selectedId);
    // the comment itself says most for a pinned comment; for a caption the agent's reason does (the diff is in the reader)
    const preview = item.type === "pin_comment" ? item.text || item.reason || "" : item.reason || item.text || "";
    return h(
      "a",
      {
        class: `row post-row change-row${item.status === "pending" ? " unread" : ""}${selected ? " selected" : ""}`,
        href: `#/posts/${enc(postId)}`,
        role: "listitem",
        "aria-current": selected ? "true" : null,
        dataset: { id: String(postId) },
        onClick: () => {
          if (String(postId) === String(ctx.s.selectedId)) queueMicrotask(() => scrollToChange(item.id));
          else focusChange = { postId: String(postId), changeId: String(item.id) };
        },
      },
      postThumb(post),
      h(
        "span",
        { class: "row-body" },
        h(
          "span",
          { class: "row-line" },
          changeTypeBadge(item.type),
          h("span", { class: "row-title" }, post.caption_preview || "No caption"),
          h("time", { class: "row-time", datetime: item.created_at, title: `Requested ${fullTime(item.created_at)}` }, relTime(item.created_at)),
        ),
        h(
          "span",
          { class: "row-line" },
          originChip(item),
          h("span", { class: "row-meta" }, h("strong", {}, post.profile?.name || ""), post.kind ? ` · ${KIND_LABELS[post.kind] || post.kind}` : ""),
          post.visibility && post.visibility !== "live" ? visibilityPill(post.visibility) : null,
          item.status !== "pending" ? statusPill(item.status, "action") : null,
        ),
        preview ? h("span", { class: "row-preview" }, truncate(preview, 160)) : null,
        item.status === "failed" && item.error ? h("span", { class: "row-preview error-line" }, icon("alert", "sm"), truncate(item.error, 160)) : null,
      ),
    );
  }

  function rowEl(item, ctx) {
    if (isChangeItem(item)) return changeRowEl(item, ctx);
    const selected = String(item.id) === String(ctx.s.selectedId);
    const thumb = postThumb(item);
    let when = null;
    if (item.published_at) when = ["published", "Published", item.published_at];
    else if (item.scheduled_at) when = ["scheduled", "Scheduled", item.scheduled_at];
    else if (item.suggested_at) when = ["suggested", "Suggested", item.suggested_at];
    const marks = postMarkers(item);
    return h(
      "a",
      {
        class: `row post-row${item.status === "pending" ? " unread" : ""}${selected ? " selected" : ""}`,
        href: `#/posts/${encodeURIComponent(item.id)}`,
        role: "listitem",
        "aria-current": selected ? "true" : null,
        dataset: { id: String(item.id) },
      },
      thumb,
      h(
        "span",
        { class: "row-body" },
        h(
          "span",
          { class: "row-line" },
          h("span", { class: "row-title" }, item.caption_preview || "No caption"),
          h("time", { class: "row-time", datetime: item.created_at, title: `Submitted ${fullTime(item.created_at)}` }, relTime(item.created_at)),
        ),
        h(
          "span",
          { class: "row-line" },
          kindBadge(item.kind, item.media_count),
          h("span", { class: "row-meta" }, h("strong", {}, item.profile?.name || ""), item.slot ? ` · ${item.slot}` : "", byAgent(item.agent)),
          item.caption_edited ? h("span", { class: "edited-mark", title: "Caption edited by an operator" }, icon("edit", "sm"), "edited") : null,
        ),
        when || ctx.s.tab === "all" || marks.length
          ? h(
              "span",
              { class: "row-line" },
              when ? h("span", { class: `row-when ${when[0]}`, title: fullTime(when[2]) }, icon("clock", "sm"), `${when[1]} ${shortDate(when[2])}`) : h("span", { class: "row-when" }),
              marks.length ? h("span", { class: "marks" }, marks) : null,
              ctx.s.tab === "all" ? statusPill(item.status, "post") : null,
            )
          : null,
      ),
    );
  }

  // ------------------------------------------------------------------ reader
  function readerContent(d, ctx) {
    live = {};
    if (!ed || String(ed.id) !== String(d.id)) initEd(d);
    if (ed.liveEdit && !canEditLive(d)) ed.liveEdit = false;
    const editable = EDITABLE.has(d.status);
    const media = mediaAssets(d);
    const managed = managesChanges(d);
    const nodes = [];

    const copyId = h("button", { class: "btn ghost sm icon-only", type: "button", "aria-label": "Copy post ID", title: "Copy post ID" }, icon("copy", "sm"));
    copyId.addEventListener("click", () => copyText(String(d.id), "Post ID copied"));
    const igUrl = d.instagram?.url && d.visibility !== "deleted" ? safeIgUrl(d.instagram.url) : null;
    nodes.push(
      h(
        "div",
        { class: "reader-top" },
        ctx.backButton(),
        statusPill(d.status, "post"),
        d.status === "published" && d.visibility ? visibilityPill(d.visibility) : null,
        kindBadge(d.kind, media.length),
        h("span", { class: "id-chip", title: String(d.id) }, String(d.id).slice(0, 8), copyId),
        h("span", { class: "spacer" }),
        igUrl ? h("a", { class: "btn ghost sm", href: igUrl, target: "_blank", rel: "noopener noreferrer" }, icon("external"), "View on Instagram") : null,
      ),
    );
    nodes.push(h("h2", { class: "subject" }, `${KIND_LABELS[d.kind] || "Post"} for ${profileName(d)}`));

    const kv = h("dl", { class: "kv" });
    const row = (label, value) => kv.append(h("dt", {}, label), h("dd", {}, value));
    row("Profile", d.profile?.name || "—");
    if (d.agent?.name) row("Agent", [agentRef(d.agent), d.agent.id == null ? h("span", { class: "muted small" }, " (deleted)") : null]);
    if (d.slot) row("Slot", h("span", { class: "mono" }, d.slot));
    row("Submitted", h("time", { datetime: d.created_at }, fullTime(d.created_at)));
    if (d.suggested_at) row("Suggested", h("time", { datetime: d.suggested_at }, `${fullTime(d.suggested_at)} · ${fromNow(d.suggested_at)}`));
    if (d.scheduled_at && d.status !== "published") row("Scheduled", h("time", { datetime: d.scheduled_at }, `${fullTime(d.scheduled_at)} · ${fromNow(d.scheduled_at)}`));
    if (d.published_at) row("Published", h("time", { datetime: d.published_at }, fullTime(d.published_at)));
    if (d.status === "published" && d.visibility) {
      const visText = { live: "Live on Instagram", archived: "Archived: hidden from the profile", deleted: "Deleted from Instagram" };
      row("Visibility", visText[d.visibility] || d.visibility);
    }
    if (d.decided_by) row("Decided", `${d.decided_by}${d.decided_at ? ` · ${fullTime(d.decided_at)}` : ""}`);
    nodes.push(kv);

    for (const older of refList(d.supersedes)) nodes.push(revisionLink("Revision of", older));
    for (const newer of refList(d.superseded_by)) nodes.push(revisionLink("Replaced by", newer));
    if (d.previous) nodes.push(previousSection(d));

    nodes.push(
      h(
        "section",
        { class: "note", "aria-label": "Agent's note" },
        h("div", { class: "note-label" }, d.agent?.name ? `Note from ${d.agent.name}` : "Note from the agent"),
        d.comment ? h("div", { class: "note-body" }, d.comment) : h("div", { class: "muted" }, "No note."),
      ),
    );

    const decision = decisionBlock(d);
    if (decision) nodes.push(decision);
    if (d.status === "published" && d.correction) nodes.push(correctionBlock(d));
    if (managed) {
      nodes.push(publishedPanel(d));
      if (d.changes.length) nodes.push(changesSection(d));
    }

    const warnings = d.checks?.warnings || [];
    if (warnings.length) {
      nodes.push(
        h(
          "section",
          { class: "section", "aria-label": "Warnings" },
          warnings.map((w) => h("div", { class: "notice" }, icon("warning"), h("span", {}, String(w)))),
        ),
      );
    }

    nodes.push(
      h(
        "div",
        { class: "post-grid" },
        h("div", { class: "post-media" }, phoneMockup(d), assetList(d)),
        h(
          "div",
          { class: "post-edit" },
          captionSection(d, editable || ed.liveEdit),
          media.length ? altSection(d, editable) : null,
          d.kind === "reel" ? captionsSection(d, editable) : null,
          scheduleSection(d, editable),
        ),
      ),
    );
    nodes.push(detailsSection(d));
    nodes.push(historySection(d.events));
    updateLive();
    if (focusChange && focusChange.postId === String(d.id)) {
      const { changeId } = focusChange;
      focusChange = null;
      requestAnimationFrame(() => scrollToChange(changeId));
    }
    return nodes;
  }

  function previousSection(d) {
    const prev = d.previous;
    const line = (label, changed, extra = null) =>
      h("div", { class: "kv-line" }, h("strong", {}, `${label}: `), changed ? h("span", {}, "changed") : h("span", { class: "muted" }, "unchanged"), extra);
    const children = [h("div", { class: "note-label" }, "Changes from the previous version")];
    if (prev.status === "published") {
      children.push(
        h(
          "div",
          { class: "notice" },
          icon("archive"),
          h("span", {}, "This post replaces a post that is already published. Approving and publishing it archives the old post on Instagram (hidden from the profile, not deleted); the old post stays in the gate."),
        ),
      );
    }
    if (prev.decision_comment && prev.status !== "published") {
      children.push(h("div", { class: "note-body" }, h("strong", {}, `What ${prev.decided_by || "the operator"} asked: `), prev.decision_comment));
    } else if (prev.status === "published" && prev.correction_comment) {
      children.push(h("div", { class: "note-body" }, h("strong", {}, `Correction ${prev.correction_requested_by || "the operator"} asked for: `), prev.correction_comment));
    }
    children.push(line("Media", prev.media_changed));
    if (d.kind === "reel") children.push(line("Cover", prev.cover_changed));
    children.push(line("Alt texts", prev.alt_texts_changed));
    children.push(line("Caption", prev.caption_changed, prev.caption_edited_by_operator ? h("span", { class: "muted" }, " (the previous caption included operator edits)") : null));
    if (prev.caption_changed) {
      children.push(
        h("div", { class: "diff-legend" }, h("span", {}, "Previous caption (as last saved) compared with this revision. "), h("del", {}, "Removed"), " ", h("ins", {}, "added"), "."),
        h("div", { class: "diff-text" }, diffNodes(prev.caption || "", d.caption || "")),
      );
    }
    return h("section", { class: "note", "aria-label": "Changes from the previous version" }, ...children);
  }

  function revisionLink(label, ref) {
    const text = ref.caption_preview ? `“${truncate(ref.caption_preview, 60)}”` : `post ${String(ref.id).slice(0, 8)}`;
    return h(
      "p",
      { class: "note-label" },
      icon("reply", "sm"),
      `${label} `,
      h("a", { href: `#/posts/${encodeURIComponent(ref.id)}` }, text),
      ref.status ? statusPill(ref.status, "post") : null,
    );
  }

  function decisionBlock(d) {
    const by = d.decided_by ? ` by ${d.decided_by}` : "";
    const when = d.decided_at ? ` · ${fullTime(d.decided_at)}` : "";
    const block = (label, body) => h("section", { class: "decision", "aria-label": "Decision" }, h("div", { class: "note-label" }, label), body);
    switch (d.status) {
      case "failed":
        return h(
          "div",
          { class: "section" },
          errorBlock("Publishing failed", `${d.error || "Unknown error"}${d.attempts > 1 ? ` (attempt ${d.attempts})` : ""}`),
          d.decided_by ? h("p", { class: "muted small" }, `Approved${by}${when}`) : null,
        );
      case "changes_requested":
        return block(`Changes requested${by}${when}`, [
          d.decision_comment ? h("div", { class: "note-body" }, d.decision_comment) : null,
          h("div", { class: "muted small" }, "The agent can submit a revised post; this one is then cancelled."),
        ]);
      case "rejected":
        return block(`Rejected${by}${when}`, d.decision_comment ? h("div", { class: "note-body" }, d.decision_comment) : h("div", { class: "muted" }, "No reason was given."));
      case "approved":
      case "publishing":
        return block(
          d.status === "publishing" ? `Approved${by} · uploading to Instagram now` : `Approved${by}${when}`,
          d.decision_comment ? h("div", { class: "note-body" }, d.decision_comment) : null,
        );
      case "published": {
        const url = d.instagram?.url ? safeIgUrl(d.instagram.url) : null;
        return block(`Published ${fullTime(d.published_at)}${d.decided_by ? ` · approved${by}` : ""}`, [
          url ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, url) : null,
          d.decision_comment ? h("div", { class: "note-body" }, d.decision_comment) : null,
        ]);
      }
      case "cancelled": {
        const last = [...(d.events || [])].reverse().find((e) => String(e.type).endsWith("cancelled") || String(e.type).endsWith("superseded"));
        return block(`Cancelled · ${fullTime(last?.created_at || d.updated_at)}`, h("div", { class: "muted" }, last?.message || "Withdrawn by the agent or replaced by a revision."));
      }
      default:
        return null;
    }
  }

  // ------------------------------------------------------------------ published posts: panel, corrections, changes
  /** The server supports SPEC section 9 for this post (an older one sends no `changes`). */
  const managesChanges = (d) => d.status === "published" && Array.isArray(d.changes);
  const canEditLive = (d) => managesChanges(d) && d.visibility !== "deleted";

  function correctionBlock(d) {
    const c = d.correction;
    const titles = { requested: "Correction requested", answered: "Correction answered", withdrawn: "Correction withdrawn" };
    const asked = [c.requested_by ? `Asked by ${actorName(c.requested_by)}` : "Asked", c.requested_at ? ` · ${fullTime(c.requested_at)}` : ""].join("");
    const children = [
      h("div", { class: "note-label" }, icon("reply", "sm"), titles[c.status] || `Correction ${String(c.status || "").replace(/_/g, " ")}`),
      c.comment ? h("div", { class: "note-body" }, c.comment) : null,
      h("div", { class: "muted small" }, asked),
    ];
    if (c.status === "requested") {
      children.push(h("div", { class: "muted small" }, "Waiting for the agent. It can answer with a change proposal (for example a new caption or a pinned comment) or with a replacement post."));
      const withdraw = h("button", { class: "btn sm", type: "button" }, icon("undo", "sm"), "Withdraw");
      withdraw.addEventListener("click", () => withdrawCorrection(d, withdraw));
      children.push(h("div", { class: "correction-actions" }, withdraw));
    } else if (c.status === "answered") {
      const a = c.answer;
      let link = null;
      if (a && a.kind === "post" && a.id != null) {
        link = h("a", { href: `#/posts/${enc(a.id)}` }, "a replacement post");
      } else if (a && a.kind === "change" && a.id != null) {
        const change = (d.changes || []).find((x) => String(x.id) === String(a.id));
        link = h("button", { class: "text-btn", type: "button" }, change ? `a change proposal (${changeLabel(change.type).toLowerCase()})` : "a change proposal");
        link.addEventListener("click", () => scrollToChange(a.id));
      }
      children.push(
        h("div", { class: "small" }, `The agent answered${c.answered_at ? ` on ${fullTime(c.answered_at)}` : ""}`, link ? [" with ", link] : null, "."),
      );
    } else if (c.status === "withdrawn") {
      children.push(h("div", { class: "muted small" }, "Withdrawn: the agent no longer sees it as open."));
    }
    return h("section", { class: `decision correction ${c.status}`, "aria-label": "Correction request" }, children);
  }

  function publishedPanel(d) {
    const vis = d.visibility || "live";
    const changes = d.changes || [];
    const inFlight = changes.filter((c) => IN_FLIGHT.has(c.status)).sort(byNewest);
    const queued = (type) => inFlight.some((c) => c.type === type);
    const children = [h("div", { class: "section-head" }, h("h3", {}, "Published post"), visibilityPill(vis))];
    if (vis === "deleted") {
      const done = changes.filter((c) => c.type === "delete" && c.status === "done").sort(byNewest)[0];
      const when = done?.executed_at || done?.updated_at;
      children.push(h("p", {}, `Deleted from Instagram${when ? ` on ${fullTime(when)}` : ""}${done?.result?.dry_run ? " (dry run: nothing was sent)" : ""}.`));
      children.push(h("p", { class: "muted small" }, RECENTLY_DELETED));
      return h("section", { class: "card published-panel", "aria-label": "Published post" }, children);
    }
    children.push(
      h(
        "p",
        { class: "muted small" },
        vis === "archived"
          ? "Archived: hidden from the profile and the feed; the account still sees it in its Archive. Unarchive it to show it again."
          : "Instagram can't replace the media of a live post. You can change the caption, pin a correction comment, archive or delete it, or ask the agent for a correction.",
      ),
    );
    for (const c of inFlight) {
      children.push(
        h(
          "div",
          { class: "notice info" },
          icon("clock"),
          h("span", {}, `${changeLabel(c.type)}: ${c.status === "executing" ? "running now" : "queued"}. The worker applies it within a few minutes, pacing writes like a person.`),
        ),
      );
    }
    const button = (label, iconName, onClick, { danger = false, disabled = false, title = null, key = null } = {}) => {
      const b = h("button", { class: `btn${danger ? " danger" : ""}`, type: "button", disabled, title }, icon(iconName), label, key ? kbd(key) : null);
      b.addEventListener("click", onClick);
      return b;
    };
    const buttons = [];
    if (ed.liveEdit) {
      buttons.push(button("Editing the caption…", "edit", focusCaption, { title: "Submit or cancel in the bar below" }));
    } else {
      buttons.push(button("Edit caption", "edit", startLiveEdit, { key: "E" }));
    }
    buttons.push(button("Pin a comment", "pin", () => pinComment(d)));
    if (vis === "live") buttons.push(button("Archive", "archive", () => changeVisibility(d, "archive"), { disabled: queued("archive"), title: queued("archive") ? "Already queued" : null }));
    if (vis === "archived") buttons.push(button("Unarchive", "eye", () => changeVisibility(d, "unarchive"), { disabled: queued("unarchive"), title: queued("unarchive") ? "Already queued" : null }));
    if (d.correction?.status !== "requested") buttons.push(button("Request correction", "reply", () => requestCorrection(d)));
    buttons.push(button("Delete", "trash", () => deletePost(d), { danger: true, disabled: queued("delete"), title: queued("delete") ? "Already queued" : null }));
    children.push(h("div", { class: "panel-actions" }, buttons));
    return h("section", { class: "card published-panel", "aria-label": "Published post" }, children);
  }

  function changesSection(d) {
    const list = [...d.changes].sort(byNewest);
    const pending = list.filter((c) => c.status === "pending").length;
    const refresh = h("button", { class: "btn ghost sm icon-only", type: "button", "aria-label": "Refresh the changes", title: "Refresh" }, icon("refresh", "sm"));
    refresh.addEventListener("click", () => withBusy(refresh, () => queue.ctx.loadDetail({ silent: true })));
    return h(
      "section",
      { class: "section", "aria-label": "Changes" },
      h(
        "div",
        { class: "section-head" },
        h("h3", {}, "Changes"),
        pending ? h("span", { class: "pill pending" }, `${pending} waiting for review`) : null,
        refresh,
      ),
      h("ol", { class: "change-list" }, list.map((c) => changeCard(d, c))),
    );
  }

  function draftFor(c) {
    const id = String(c.id);
    let dr = drafts.get(id);
    if (!dr) {
      dr = { text: c.text || "", base: c.text || "" };
      drafts.set(id, dr);
    } else if (dr.text === dr.base && dr.base !== (c.text || "")) {
      dr.text = c.text || "";
      dr.base = dr.text;
    }
    return dr;
  }

  /** Keep unsaved proposal edits across refreshes; drop the ones whose change is no longer pending. */
  function syncDrafts(d) {
    const pendingText = new Map((d.changes || []).filter((c) => c.status === "pending" && TEXT_CHANGES.has(c.type)).map((c) => [String(c.id), c.text || ""]));
    for (const [id, dr] of drafts) {
      if (!pendingText.has(id)) drafts.delete(id);
      else if (dr.text === dr.base) {
        dr.text = pendingText.get(id);
        dr.base = dr.text;
      }
    }
  }

  function changeCard(d, c) {
    const deleted = d.visibility === "deleted";
    const pending = c.status === "pending";
    const editable = pending && TEXT_CHANGES.has(c.type) && !deleted;
    const dr = editable ? draftFor(c) : null;
    const meta = [
      `${c.origin === "agent" ? "Proposed" : "Requested"}${c.requested_by ? ` by ${actorName(c.requested_by)}` : c.agent?.name ? ` by ${c.agent.name} (agent)` : ""} · ${fullTime(c.created_at)}`,
      // operator changes start approved: their "decision" is the request itself
      c.decided_by && c.origin !== "operator" ? ` · ${c.status === "rejected" ? "rejected" : "approved"} by ${c.decided_by}${c.decided_at ? ` ${fullTime(c.decided_at)}` : ""}` : "",
      c.executed_at ? ` · applied ${fullTime(c.executed_at)}` : "",
    ].join("");
    const children = [
      h(
        "div",
        { class: "change-head" },
        changeTypeBadge(c.type),
        originChip(c),
        statusPill(c.status, "action"),
        c.result?.dry_run ? h("span", { class: "pill", title: "Dry-run profile: nothing was sent to Instagram" }, "Dry run") : null,
        c.text_edited ? h("span", { class: "pill", title: "An operator changed the agent's text" }, "Edited") : null,
        h("span", { class: "spacer" }),
        h("time", { class: "row-time", datetime: c.created_at, title: fullTime(c.created_at) }, relTime(c.created_at)),
      ),
      h("div", { class: "muted small" }, meta),
    ];
    if (c.reason) children.push(h("div", { class: "change-reason" }, h("span", { class: "label-text" }, "Reason: "), c.reason));

    let saveBtn = null;
    if (c.type === "edit_caption") {
      if (editable) {
        const editor = proposalCaptionEditor(d, c, dr, () => { if (saveBtn) saveBtn.disabled = dr.text === dr.base; });
        children.push(editor);
      } else if (c.text != null) {
        const base = c.current_caption;
        children.push(
          h(
            "div",
            { class: "diff-box" },
            base != null
              ? h("div", { class: "diff-legend" }, h("span", {}, "Live caption when the change was created compared with the new caption. "), h("del", {}, "Removed"), " ", h("ins", {}, "added"), ".")
              : h("div", { class: "diff-legend" }, "New caption"),
            h("div", { class: "diff-text" }, base != null ? (base === c.text ? h("span", { class: "muted" }, "No differences.") : diffNodes(base, c.text)) : c.text),
          ),
        );
      }
    } else if (c.type === "pin_comment") {
      if (editable) {
        children.push(proposalCommentEditor(c, dr, () => { if (saveBtn) saveBtn.disabled = dr.text === dr.base; }));
      } else if (c.text != null) {
        children.push(h("div", { class: "quote" }, c.text));
      }
    }
    if (c.text_edited && c.text_original != null && c.text_original !== (dr ? dr.text : c.text)) {
      children.push(
        h(
          "details",
          { class: "more" },
          h("summary", {}, "The agent's original text"),
          h("div", { class: "diff-box" }, h("div", { class: "diff-text" }, diffNodes(c.text_original, dr ? dr.text : c.text || ""))),
        ),
      );
    }
    if (c.status === "failed") children.push(errorBlock("The change failed", c.error || "Unknown error"));
    if (c.decision_comment) {
      children.push(h("div", { class: "change-reason" }, h("span", { class: "label-text" }, `Note${c.decided_by ? ` from ${c.decided_by}` : ""}: `), c.decision_comment));
    }

    const actions = [];
    if (pending) {
      if (editable) {
        saveBtn = h("button", { class: "btn sm", type: "button", disabled: dr.text === dr.base, title: "Save your edit without deciding" }, "Save text");
        saveBtn.addEventListener("click", () => saveDraft(d, c, saveBtn));
        actions.push(saveBtn);
      }
      const reject = h("button", { class: "btn sm", type: "button" }, "Reject");
      reject.addEventListener("click", () => rejectChange(d, c));
      actions.push(reject);
      if (!deleted) {
        const approve = h("button", { class: `btn sm ${c.type === "delete" ? "danger" : "primary"}`, type: "button" }, icon(c.type === "delete" ? "trash" : "check", "sm"), c.type === "delete" ? "Approve deletion" : "Approve");
        approve.addEventListener("click", () => approveChange(d, c));
        actions.push(approve);
      }
    } else if (c.status === "failed" && !deleted) {
      const reject = h("button", { class: "btn sm", type: "button", title: "Give up on this change" }, "Reject");
      reject.addEventListener("click", () => rejectChange(d, c));
      const retry = h("button", { class: "btn sm primary", type: "button" }, icon("refresh", "sm"), "Retry");
      retry.addEventListener("click", () => retryChange(d, c, retry));
      actions.push(reject, retry);
    }
    if (actions.length) children.push(h("div", { class: "change-actions" }, actions));
    return h("li", { class: `change-card status-${c.status}`, id: `change-${c.id}` }, children);
  }

  function proposalCaptionEditor(d, c, dr, onChange) {
    const id = `change-text-${c.id}`;
    // Approving replaces the caption that is live now, so that's the main comparison. If it moved since the
    // proposal (another edit went through), the agent's own change against its base is shown apart.
    const liveCaption = d.caption != null ? d.caption : c.current_caption || "";
    const stale = c.current_caption != null && d.caption != null && c.current_caption !== d.caption;
    const base = liveCaption;
    const agentDiff = stale ? h("div", { class: "diff-text" }) : null;
    const area = h("textarea", { class: "textarea caption-input proposal-input", id, rows: "8", "aria-describedby": `${id}-counters` });
    area.value = dr.text;
    const counters = h("div", { class: "counters", id: `${id}-counters` });
    const diff = h("div", { class: "diff-text" });
    const update = () => {
      const { over, nodes } = captionCounterNodes(dr.text, disclosureFor(d));
      clear(counters, nodes);
      if (over) area.setAttribute("aria-invalid", "true");
      else area.removeAttribute("aria-invalid");
      clear(diff, dr.text === base ? h("span", { class: "muted" }, "No differences.") : diffNodes(base, dr.text));
      if (agentDiff) clear(agentDiff, diffNodes(c.current_caption, dr.text));
    };
    area.addEventListener("input", () => {
      dr.text = area.value;
      update();
      onChange();
    });
    update();
    return h(
      "div",
      { class: "section" },
      h("label", { class: "label-text", for: id }, "Proposed caption (you can edit it before approving)"),
      area,
      counters,
      stale ? h("div", { class: "notice" }, icon("warning"), h("span", {}, "The live caption changed after this was proposed. Approving replaces the caption that is live now, including that later change.")) : null,
      h(
        "div",
        { class: "diff-box" },
        h("div", { class: "diff-legend" }, h("span", {}, "Caption live now compared with the proposed one. "), h("del", {}, "Removed"), " ", h("ins", {}, "added"), "."),
        diff,
      ),
      stale
        ? h(
            "details",
            { class: "more" },
            h("summary", {}, "What the agent changed (against the caption when it proposed this)"),
            h("div", { class: "diff-box" }, agentDiff),
          )
        : null,
    );
  }

  function proposalCommentEditor(c, dr, onChange) {
    const id = `change-text-${c.id}`;
    const area = h("textarea", { class: "textarea proposal-input", id, rows: "4", "aria-describedby": `${id}-counters` });
    area.value = dr.text;
    const counters = h("div", { class: "counters", id: `${id}-counters` });
    const update = () => {
      const n = Array.from(dr.text).length;
      clear(counters, h("span", { class: `counter${n > MAX_COMMENT ? " bad" : ""}` }, `${n.toLocaleString()} / ${MAX_COMMENT.toLocaleString()} characters`));
      if (n > MAX_COMMENT) area.setAttribute("aria-invalid", "true");
      else area.removeAttribute("aria-invalid");
    };
    area.addEventListener("input", () => {
      dr.text = area.value;
      update();
      onChange();
    });
    update();
    return h("div", { class: "section" }, h("label", { class: "label-text", for: id }, "Comment to post and pin (you can edit it before approving)"), area, counters);
  }

  function scrollToChange(changeId) {
    const el = document.getElementById(`change-${changeId}`);
    if (!el) return;
    el.scrollIntoView({ block: "center", behavior: "smooth" });
    el.classList.add("flash");
    setTimeout(() => el.classList.remove("flash"), 1800);
  }

  // ------------------------------------------------------------------ media preview
  function phoneMockup(d) {
    const user = profileName(d);
    const caption = h("div", { class: "ig-caption" });
    live.mockCaption = caption;
    live.mockUser = user;
    return h(
      "figure",
      { class: "ig-phone", "aria-label": "Preview as it appears in the Instagram feed" },
      h("div", { class: "ig-head" }, h("span", { class: "ig-avatar", "aria-hidden": "true" }, user.slice(0, 1)), h("span", { class: "ig-user" }, user), icon("more")),
      mediaPreview(d),
      h("div", { class: "ig-actions", "aria-hidden": "true" }, icon("heart"), icon("interactions"), icon("send"), h("span", { class: "spacer" }), icon("bookmark")),
      caption,
    );
  }

  function mediaPreview(d) {
    const media = mediaAssets(d);
    const cover = coverAsset(d);
    if (!media.length) return h("div", { class: "ig-media empty" }, icon("image"), h("span", {}, "No media"));
    if (d.kind === "reel") {
      const a = media[0];
      const video = h("video", {
        class: "ig-video",
        controls: true,
        playsinline: true,
        preload: "metadata",
        src: assetUrl(d, a),
        poster: cover ? assetUrl(d, cover) : null,
        "aria-label": "Reel video",
      });
      setAspect(video, a);
      return h("div", { class: "ig-media" }, video);
    }
    if (media.length > 1) return carousel(d, media);
    const img = h("img", { src: assetUrl(d, media[0]), alt: ed.alts[0] || "Post image", decoding: "async" });
    setAspect(img, media[0]);
    return h("div", { class: "ig-media" }, img);
  }

  function carousel(d, media) {
    const n = media.length;
    const slides = media.map((a, i) => h("img", { class: "slide", src: assetUrl(d, a), alt: ed.alts[i] || `Image ${i + 1} of ${n}`, loading: "lazy", decoding: "async", draggable: "false" }));
    const stage = h("div", { class: "slides" }, slides);
    setAspect(stage, media[0]); // Instagram crops every slide to the first one's ratio
    const prev = h("button", { class: "slide-nav prev", type: "button", "aria-label": "Previous image" }, icon("back"));
    const next = h("button", { class: "slide-nav next", type: "button", "aria-label": "Next image" }, icon("next"));
    const counter = h("span", { class: "slide-count", "aria-live": "polite" });
    const dots = media.map((_, i) => h("button", { class: "slide-dot", type: "button", "aria-label": `Image ${i + 1}` }));
    const root = h(
      "div",
      { class: "ig-media carousel", tabindex: "0", role: "region", "aria-roledescription": "carousel", "aria-label": `Carousel of ${n} images. Arrow keys browse.` },
      stage,
      prev,
      next,
      counter,
      h("div", { class: "slide-dots" }, dots),
    );
    const go = (i) => {
      ed.slide = Math.max(0, Math.min(n - 1, i));
      slides.forEach((el, k) => el.classList.toggle("active", k === ed.slide));
      dots.forEach((el, k) => {
        el.classList.toggle("active", k === ed.slide);
        if (k === ed.slide) el.setAttribute("aria-current", "true");
        else el.removeAttribute("aria-current");
      });
      prev.disabled = ed.slide === 0;
      next.disabled = ed.slide === n - 1;
      counter.textContent = `${ed.slide + 1} / ${n}`;
      (live.altItems || []).forEach((li, k) => li.classList.toggle("current", k === ed.slide));
    };
    prev.addEventListener("click", () => go(ed.slide - 1));
    next.addEventListener("click", () => go(ed.slide + 1));
    dots.forEach((b, i) => b.addEventListener("click", () => go(i)));
    root.addEventListener("keydown", (e) => {
      if (e.key === "ArrowLeft") { e.preventDefault(); go(ed.slide - 1); }
      else if (e.key === "ArrowRight") { e.preventDefault(); go(ed.slide + 1); }
      else if (e.key === "Home") { e.preventDefault(); go(0); }
      else if (e.key === "End") { e.preventDefault(); go(n - 1); }
    });
    let touchX = null;
    root.addEventListener("touchstart", (e) => { touchX = e.touches[0].clientX; }, { passive: true });
    root.addEventListener("touchend", (e) => {
      if (touchX == null) return;
      const dx = e.changedTouches[0].clientX - touchX;
      if (Math.abs(dx) > 40) go(ed.slide + (dx < 0 ? 1 : -1));
      touchX = null;
    });
    live.go = go;
    go(ed.slide);
    return root;
  }

  function assetList(d) {
    const media = mediaAssets(d);
    const cover = coverAsset(d);
    const items = [
      ...media.map((a, i) => [a, d.kind === "reel" ? "Video" : media.length > 1 ? `Image ${i + 1}` : "Image"]),
      ...(cover ? [[cover, cover.generated ? "Cover (first frame)" : "Cover"]] : []),
    ];
    if (!items.length) return null;
    return h(
      "ul",
      { class: "asset-list", "aria-label": "Files" },
      items.map(([a, label]) => {
        const facts = [
          a.width && a.height ? `${a.width}×${a.height}` : null,
          aspectLabel(a.width, a.height) || null,
          a.duration != null ? formatDuration(a.duration) : null,
          a.size != null ? bytes(a.size) : null,
        ].filter(Boolean);
        return h(
          "li",
          {},
          icon(a.content_type && a.content_type.startsWith("video/") ? "reel" : "image", "sm"),
          h("span", { class: "asset-label", title: a.generated ? "Extracted by the gate because the agent sent no cover" : a.filename || "" }, label),
          h("span", { class: "asset-facts num" }, facts.join(" · ")),
          h("a", { class: "btn ghost sm icon-only", href: assetUrl(d, a), target: "_blank", rel: "noopener", "aria-label": `Open ${label} (${a.filename || "file"})`, title: a.filename || "Open" }, icon("external", "sm")),
        );
      }),
    );
  }

  // ------------------------------------------------------------------ editor
  function captionSection(d, editable) {
    const liveMode = Boolean(ed.liveEdit) && d.status === "published";
    // in live mode the comparison base is the caption that is on Instagram now
    const original = liveMode ? d.caption || "" : d.caption_original != null ? d.caption_original : d.caption || "";
    const area = h("textarea", {
      class: "textarea caption-input",
      id: "caption-input",
      rows: "9",
      readonly: !editable,
      "aria-describedby": "caption-counters",
      placeholder: editable ? "Write a caption" : null,
    });
    area.value = ed.caption;
    area.addEventListener("input", () => {
      ed.caption = area.value;
      updateLive();
      queue.ctx.renderBar();
    });
    area.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { e.preventDefault(); area.blur(); }
    });
    const counters = h("div", { class: "counters", id: "caption-counters" });
    const toggle = h("button", { class: "text-btn", type: "button", "aria-expanded": String(ed.showOriginal), "aria-controls": "caption-diff" });
    const restore = editable ? h("button", { class: "text-btn", type: "button" }, icon("undo", "sm"), liveMode ? "Restore live caption" : "Restore original") : null;
    const diffBox = h("div", { class: `diff-box${ed.showOriginal ? "" : " hidden"}`, id: "caption-diff" });
    toggle.addEventListener("click", () => {
      ed.showOriginal = !ed.showOriginal;
      updateLive();
    });
    restore?.addEventListener("click", () => {
      area.value = original;
      ed.caption = original;
      updateLive();
      queue.ctx.renderBar();
      area.focus();
    });
    Object.assign(live, { captionInput: area, counters, toggle, restore, diffBox, original, captionEdited: liveMode ? false : Boolean(d.caption_edited), editable, liveMode });
    return h(
      "section",
      { class: `section${liveMode ? " live-edit" : ""}`, "aria-label": "Caption" },
      h(
        "div",
        { class: "section-head" },
        h("h3", {}, h("label", { for: "caption-input" }, liveMode ? "New caption for the live post" : "Caption")),
        d.caption_edited && !liveMode ? h("span", { class: "pill", title: "An operator changed the agent's caption" }, "Edited") : null,
        toggle,
        restore,
      ),
      liveMode ? h("p", { class: "muted small" }, "The post keeps its current caption until you submit; the worker then updates it on Instagram. Same rules as at submission: length, hashtags, mentions, disclosure.") : null,
      area,
      counters,
      diffBox,
    );
  }

  function altSection(d, editable) {
    const media = mediaAssets(d);
    const reel = d.kind === "reel";
    const items = media.map((a, i) => {
      const input = h("input", { class: "input", id: `alt-${i}`, maxlength: "1000", placeholder: editable ? (reel ? "Describe the video" : "Describe the image") : "No alt text", readonly: !editable, autocomplete: "off" });
      input.value = ed.alts[i];
      input.addEventListener("input", () => {
        ed.alts[i] = input.value;
        queue.ctx.renderBar();
      });
      input.addEventListener("focus", () => live.go?.(i));
      return h(
        "li",
        { class: `alt-item${media.length > 1 && i === ed.slide ? " current" : ""}` },
        reel ? (coverAsset(d) ? h("img", { class: "alt-thumb", src: assetUrl(d, coverAsset(d)), alt: "", loading: "lazy", decoding: "async" }) : null)
          : h("img", { class: "alt-thumb", src: assetUrl(d, a), alt: "", loading: "lazy", decoding: "async" }),
        h("div", { class: "field grow" }, h("label", { for: `alt-${i}` }, reel ? "Video" : media.length > 1 ? `Image ${i + 1}` : "Image"), input),
      );
    });
    live.altItems = items;
    return h(
      "section",
      { class: "section", "aria-label": "Alt text" },
      h("div", { class: "section-head" }, h("h3", {}, "Alt text")),
      h("p", { class: "muted small" }, "Read aloud by screen readers. When empty, Instagram writes its own."),
      h("ol", { class: "alt-list" }, items),
    );
  }

  /** Reels: Instagram auto-generated captions (profile default, or forced on/off for this post). */
  function captionsSection(d, editable) {
    const saved = d.auto_captions_effective;
    const defaultLabel = d.auto_captions == null && typeof saved === "boolean" ? `Profile default (${saved ? "on" : "off"})` : "Profile default";
    const head = h("div", { class: "section-head" }, h("h3", {}, "Auto captions"));
    const help = "Instagram transcribes the speech into captions viewers can turn on. Turn it off when the video already has captions burned in.";
    if (!editable) {
      const state = saved === true ? "On" : saved === false ? "Off" : "Not set";
      const origin = d.auto_captions == null ? " (profile default)" : " (set on this post)";
      return h("section", { class: "section", "aria-label": "Auto captions" }, head, h("p", {}, state + origin));
    }
    const select = h(
      "select",
      { class: "input", id: "captions-select", "aria-describedby": "captions-help" },
      [["default", defaultLabel], ["on", "On for this reel"], ["off", "Off for this reel"]].map(([value, label]) => h("option", { value, selected: ed.captions === value }, label)),
    );
    select.addEventListener("change", () => {
      ed.captions = select.value;
      queue.ctx.renderBar();
    });
    return h(
      "section",
      { class: "section", "aria-label": "Auto captions" },
      head,
      h("div", { class: "field" }, h("label", { for: "captions-select" }, "Captions generated by Instagram"), select, h("div", { class: "help", id: "captions-help" }, help)),
    );
  }

  function scheduleSection(d, editable) {
    const tz = timeZoneName();
    const head = h("div", { class: "section-head" }, h("h3", {}, "Publication"));
    if (!editable) {
      const kv = h("dl", { class: "kv" });
      const row = (label, iso) => kv.append(h("dt", {}, label), h("dd", {}, h("time", { datetime: iso }, fullTime(iso))));
      if (d.published_at) row("Published", d.published_at);
      else if (d.scheduled_at) row("Scheduled", d.scheduled_at);
      if (d.suggested_at) row("Suggested", d.suggested_at);
      if (!kv.childNodes.length) return h("section", { class: "section" }, head, h("p", { class: "muted" }, "No date was set."));
      return h("section", { class: "section" }, head, kv);
    }
    const input = h("input", { class: "input schedule-input", type: "datetime-local", id: "schedule-input", step: "60", "aria-describedby": "schedule-help" });
    input.value = ed.schedule;
    const onChange = () => {
      ed.schedule = input.value;
      updateLive();
      queue.ctx.renderBar();
    };
    input.addEventListener("input", onChange);
    input.addEventListener("change", onChange);
    const suggest = d.suggested_at ? h("button", { class: "text-btn", type: "button", title: fullTime(d.suggested_at) }, icon("clock", "sm"), "Use the agent's suggestion") : null;
    suggest?.addEventListener("click", () => { input.value = isoToLocalInput(d.suggested_at); onChange(); });
    const clearBtn = h("button", { class: "text-btn", type: "button" }, icon("x", "sm"), "Clear the date");
    clearBtn.addEventListener("click", () => { input.value = ""; onChange(); input.focus(); });
    const hint = h("div", { class: "help", id: "schedule-help" });
    Object.assign(live, { scheduleHint: hint, scheduleInput: input, post: d });
    const suggestion = d.suggested_at || d.slot
      ? h(
          "p",
          { class: "muted small" },
          d.suggested_at ? `The agent suggested ${shortDate(d.suggested_at)} (${fromNow(d.suggested_at)})` : "The agent didn't suggest a time",
          d.slot ? [" · slot ", h("span", { class: "mono" }, d.slot)] : null,
          ".",
        )
      : null;
    return h(
      "section",
      { class: "section", "aria-label": "Publication" },
      head,
      h("div", { class: "field" }, h("label", { for: "schedule-input" }, `Publish at (${tz})`), input, h("div", { class: "schedule-row" }, suggest, clearBtn), hint),
      suggestion,
    );
  }

  function detailsSection(d) {
    const kv = h("dl", { class: "kv" });
    const row = (label, value) => kv.append(h("dt", {}, label), h("dd", {}, value));
    row("Post ID", h("span", { class: "mono" }, String(d.id)));
    if (d.kind === "reel") row("Feed", d.share_to_feed === false ? "Reels tab only" : "Also shared to the feed");
    if (d.attempts) row("Attempts", String(d.attempts));
    if (d.instagram?.media_id) row("Media ID", h("span", { class: "mono" }, String(d.instagram.media_id)));
    if (d.instagram?.code) row("Code", h("span", { class: "mono" }, String(d.instagram.code)));
    row("Updated", fullTime(d.updated_at));
    if (d.metadata && Object.keys(d.metadata).length) row("Metadata", h("pre", { class: "code-block" }, JSON.stringify(d.metadata, null, 2)));
    return h("details", { class: "more" }, h("summary", {}, "Technical details"), kv);
  }

  /** Refresh counters, mockup caption, diff and schedule hints without re-rendering the editor. */
  function updateLive() {
    if (!ed) return;
    const d = queue?.ctx.s.detail;
    if (live.counters) {
      const { over, nodes } = captionCounterNodes(ed.caption, d ? disclosureFor(d) : "");
      if (over) live.captionInput.setAttribute("aria-invalid", "true");
      else live.captionInput.removeAttribute("aria-invalid");
      clear(live.counters, nodes);
    }
    if (live.toggle) {
      const differs = ed.caption !== live.original;
      const show = live.captionEdited || differs;
      live.toggle.classList.toggle("hidden", !show);
      live.toggle.textContent = live.liveMode ? (ed.showOriginal ? "Hide live caption" : "Compare with live caption") : ed.showOriginal ? "Hide original" : "Compare with original";
      live.toggle.setAttribute("aria-expanded", String(ed.showOriginal));
      live.restore?.classList.toggle("hidden", !differs);
      live.diffBox.classList.toggle("hidden", !ed.showOriginal || !show);
      if (ed.showOriginal && show) {
        clear(
          live.diffBox,
          h("div", { class: "diff-legend" }, h("span", {}, live.liveMode ? "The live caption compared with your new caption. " : "The agent's original compared with the caption below. "), h("del", {}, "Removed"), " ", h("ins", {}, "added"), "."),
          differs ? h("div", { class: "diff-text" }, diffNodes(live.original, ed.caption)) : h("div", { class: "muted" }, "No differences."),
        );
      }
    }
    if (live.mockCaption) renderMockCaption();
    if (live.scheduleHint) {
      const iso = localInputToIso(ed.schedule);
      const status = live.post?.status;
      let parts;
      if (!iso) {
        parts = [status === "approved" ? "No date: saving publishes it as soon as possible." : "No date: approving publishes at once."];
      } else if (new Date(iso) <= Date.now()) {
        parts = [h("span", { class: "warn-text" }, icon("warning", "sm"), "This time has passed: the post would publish at once.")];
      } else {
        const utc = new Date(iso).toLocaleString([], { timeZone: "UTC", hour: "2-digit", minute: "2-digit", day: "numeric", month: "short" });
        parts = [`${fromNow(iso)} · ${utc} UTC`];
        if (ed.prefilled && ed.schedule === ed.base.schedule) parts.push(" · prefilled with the agent's suggestion");
      }
      if (status === "approved" && scheduleDirty()) parts.push(" · save edits to reschedule");
      clear(live.scheduleHint, parts);
    }
  }

  function renderMockCaption() {
    const text = ed.caption;
    const user = live.mockUser;
    if (!text.trim()) {
      clear(live.mockCaption, h("strong", {}, user), " ", h("span", { class: "muted" }, "No caption"));
      return;
    }
    const chars = Array.from(text);
    let cut = null;
    const headText = chars.slice(0, PREVIEW_CHARS).join("");
    const firstBreak = headText.indexOf("\n");
    const secondBreak = firstBreak >= 0 ? headText.indexOf("\n", firstBreak + 1) : -1;
    if (secondBreak >= 0) cut = headText.slice(0, secondBreak);
    else if (chars.length > PREVIEW_CHARS) cut = headText;
    const truncated = cut !== null;
    const toggle = h("button", { class: "ig-more", type: "button" }, ed.expanded ? "less" : "more");
    toggle.addEventListener("click", () => { ed.expanded = !ed.expanded; renderMockCaption(); });
    clear(
      live.mockCaption,
      h("strong", {}, user),
      " ",
      richText(truncated && !ed.expanded ? cut.replace(/\s+$/, "") : text),
      truncated ? [ed.expanded ? " " : h("span", { class: "muted" }, "… "), toggle] : null,
    );
  }

  // ------------------------------------------------------------------ decision bar
  function actionBar(d, ctx, opts = {}) {
    const st = d.status;
    if (!["pending", "approved", "failed", "publishing", "published"].includes(st)) return null;
    if (!ed || String(ed.id) !== String(d.id)) initEd(d);
    const bar = h("div", { class: "action-bar", role: "region", "aria-label": "Decision" });
    if (ed.mode && (st === "pending" || (st === "failed" && ed.mode === "reject"))) {
      reasonForm(bar, d, opts);
      return bar;
    }
    const strong = (t) => h("strong", {}, t);
    const editable = EDITABLE.has(st);
    const buttons = [];
    if (editable) {
      const save = h("button", { class: "btn save-btn", type: "button", disabled: !isDirty(), title: "Save the caption, alt text and date without deciding" }, "Save edits");
      save.addEventListener("click", () => saveEdits(save));
      buttons.push(save);
    }
    let summary;
    if (st === "pending") {
      const iso = localInputToIso(ed.schedule);
      const future = iso && new Date(iso) > Date.now();
      summary = future ? ["Publishes ", strong(shortDate(iso)), " on ", strong(profileName(d))] : ["No date: publishes on ", strong(profileName(d)), " as soon as you approve"];
      const reject = h("button", { class: "btn", type: "button" }, "Reject");
      reject.addEventListener("click", () => openForm("reject"));
      const changes = h("button", { class: "btn", type: "button" }, "Request changes", kbd("R"));
      changes.addEventListener("click", () => openForm("changes"));
      const approveBtn = h("button", { class: "btn primary", type: "button" }, icon(future ? "clock" : "send"), future ? "Approve & schedule" : "Approve & publish now", kbd("A"));
      approveBtn.addEventListener("click", approve);
      buttons.push(reject, changes, approveBtn);
    } else if (st === "approved") {
      if (scheduleDirty()) {
        const iso = localInputToIso(ed.schedule);
        summary = ["Save edits to move it to ", strong(iso ? shortDate(iso) : "as soon as possible")];
      } else {
        summary = d.scheduled_at ? ["Scheduled for ", strong(shortDate(d.scheduled_at)), ` · ${fromNow(d.scheduled_at)}`] : ["Waiting to be published"];
      }
      const unschedule = h("button", { class: "btn", type: "button", title: "Back to Pending" }, icon("undo"), "Unschedule");
      unschedule.addEventListener("click", () => unscheduleNow(unschedule));
      buttons.push(unschedule);
    } else if (st === "failed") {
      summary = `Publishing failed${d.attempts ? ` after ${plural(d.attempts, "attempt")}` : ""}. Fix the cause, then retry or reject.`;
      const reject = h("button", { class: "btn", type: "button" }, "Reject");
      reject.addEventListener("click", () => openForm("reject"));
      const retry = h("button", { class: "btn primary", type: "button" }, icon("refresh"), "Retry now");
      retry.addEventListener("click", () => retryNow());
      buttons.push(reject, retry);
    } else if (st === "publishing") {
      summary = "Uploading to Instagram…";
    } else if (st === "published" && ed.liveEdit && canEditLive(d)) {
      summary = captionDirty() ? ["New caption for the live post on ", strong(profileName(d)), ": the worker updates it on Instagram"] : "Edit the caption above. The live post keeps its caption until you submit.";
      const cancel = h("button", { class: "btn", type: "button" }, "Cancel");
      cancel.addEventListener("click", cancelLiveEdit);
      const submit = h("button", { class: "btn primary", type: "button", disabled: !captionDirty() }, icon("send"), "Update caption on Instagram");
      submit.addEventListener("click", submitLiveEdit);
      buttons.push(cancel, submit);
    } else if (st === "published") {
      const vis = d.visibility;
      summary = [vis === "deleted" ? "Deleted · published " : vis === "archived" ? "Archived · published " : "Published ", strong(shortDate(d.published_at)), d.published_at ? ` · ${fromNow(d.published_at)}` : ""];
      const waiting = (d.changes || []).filter((c) => c.status === "pending").length;
      if (waiting) summary.push(" · ", strong(plural(waiting, "change")), " waiting for review");
      const url = d.instagram?.url && vis !== "deleted" ? safeIgUrl(d.instagram.url) : null;
      if (url) buttons.push(h("a", { class: "btn primary", href: url, target: "_blank", rel: "noopener noreferrer" }, icon("external"), "Open on Instagram"));
    }
    bar.append(h("div", { class: "action-row" }, h("span", { class: "summary" }, summary), buttons));
    return bar;
  }

  function reasonForm(bar, d, opts) {
    const changes = ed.mode === "changes";
    const area = h("textarea", {
      class: "textarea",
      id: "decision-reason",
      maxlength: "10000",
      placeholder: changes ? "What should the agent change? It receives this note and can submit a revised post." : "Optional. The agent receives this note with the rejection.",
    });
    area.value = ed.reason;
    area.addEventListener("input", () => { ed.reason = area.value; area.removeAttribute("aria-invalid"); });
    const cancel = h("button", { class: "btn", type: "button" }, "Cancel");
    cancel.addEventListener("click", closeForm);
    const confirm = h("button", { class: `btn ${changes ? "primary" : "danger"}`, type: "button" }, changes ? "Request changes" : "Reject post");
    confirm.addEventListener("click", () => submitReason(confirm, area));
    area.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); submitReason(confirm, area); }
      if (e.key === "Escape") { e.preventDefault(); closeForm(); }
    });
    const summary = `${changes ? "The agent revises the post and submits a new version." : "Rejecting is final."}${isDirty() ? " Unsaved edits are discarded." : ""} Ctrl+Enter to confirm, Esc to cancel.`;
    bar.append(
      h("div", { class: "reject-form" }, h("label", { for: "decision-reason", class: "label-text" }, changes ? "What to change (required)" : "Reason for the agent (optional)"), area),
      h("div", { class: "action-row" }, h("span", { class: "summary" }, summary), cancel, confirm),
    );
    if (opts.focus) queueMicrotask(() => area.focus());
  }

  function openForm(mode) {
    const d = queue.ctx.s.detail;
    if (!d || !(d.status === "pending" || (d.status === "failed" && mode === "reject"))) return;
    ed.mode = mode;
    ed.reason = "";
    queue.ctx.renderBar({ focus: true });
  }

  function closeForm() {
    ed.mode = null;
    queue.ctx.renderBar();
  }

  function focusCaption() {
    const area = live.captionInput;
    if (!area) return;
    area.scrollIntoView({ block: "center" });
    area.focus();
  }

  function validateCaption() {
    const st = captionStats(ed.caption);
    if (st.chars > MAX_CAPTION) {
      toast(`The caption is ${(st.chars - MAX_CAPTION).toLocaleString()} characters too long.`, "error");
      focusCaption();
      return false;
    }
    if (st.hashtags > MAX_HASHTAGS) {
      toast(`Instagram allows at most ${MAX_HASHTAGS} hashtags; this caption has ${st.hashtags}.`, "error");
      focusCaption();
      return false;
    }
    return true;
  }

  function editPayload({ withSchedule }) {
    const payload = {};
    if (captionDirty()) payload.caption = ed.caption;
    if (altsDirty()) payload.alt_texts = ed.alts.map((a) => a.trim() || null);
    if (withSchedule && scheduleDirty()) payload.scheduled_at = localInputToIso(ed.schedule);
    if (captionsDirty()) payload.auto_captions = { default: null, on: true, off: false }[ed.captions];
    return payload;
  }

  async function saveEdits(button) {
    const d = queue.ctx.s.detail;
    if (!d || !EDITABLE.has(d.status) || !validateCaption()) return;
    const payload = editPayload({ withSchedule: true });
    if (!Object.keys(payload).length) return;
    if (d.status === "approved" && "scheduled_at" in payload) {
      const iso = payload.scheduled_at;
      if (!iso || new Date(iso) <= Date.now()) {
        const ok = await openDialog({
          title: `Publish this ${kindNoun(d)} now?`,
          body: h("p", {}, `Without a future date it is published on ${profileName(d)}'s account within a minute or two.`),
          actions: [{ label: "Cancel", value: null }, { label: "Publish now", value: true, kind: "primary", autofocus: true }],
        });
        if (!ok) return;
        payload.scheduled_at = null;
      }
    }
    await withBusy(button, async () => {
      try {
        await api.patch(`api/admin/posts/${encodeURIComponent(d.id)}`, payload);
        markSaved();
        toast("Edits saved.");
        app.refreshStats();
        await queue.ctx.loadDetail({ silent: true });
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  async function approve() {
    const d = queue.ctx.s.detail;
    if (!d || d.status !== "pending" || document.querySelector("dialog[open]")) return;
    if (ed.mode) closeForm();
    if (!validateCaption()) return;
    const iso = localInputToIso(ed.schedule);
    const future = Boolean(iso) && new Date(iso) > Date.now() + 30000;
    const edits = editPayload({ withSchedule: false });
    const hasEdits = Object.keys(edits).length > 0;
    const disclosure = disclosureFor(d);
    const note = h("textarea", { class: "textarea", rows: "3", maxlength: "10000", placeholder: "Optional. The agent sees this with the decision." });
    let decided = false;
    const choice = await openDialog({
      title: future ? `Schedule this ${kindNoun(d)}?` : `Publish this ${kindNoun(d)} now?`,
      body: h(
        "div",
        { class: "section" },
        h(
          "p",
          {},
          future
            ? `It goes live on ${fullTime(iso)} (${timeZoneName()}) on ${profileName(d)}'s account. You can unschedule it until then.`
            : `It goes live on ${profileName(d)}'s account within a minute or two. Once published it can only be removed on Instagram.`,
        ),
        iso && !future ? h("div", { class: "notice" }, icon("warning"), h("span", {}, "The chosen time has passed, so it publishes now.")) : null,
        hasEdits ? h("p", {}, "Your caption and alt-text edits are saved first.") : null,
        d.previous?.status === "published" ? h("div", { class: "notice" }, icon("archive"), h("span", {}, "It replaces a published post: once this one is live, the old post is archived on Instagram.")) : null,
        disclosure && !ed.caption.includes(disclosure) ? h("div", { class: "notice" }, icon("warning"), h("span", {}, `The caption doesn't contain the required disclosure “${disclosure}”.`)) : null,
        field({ label: "Note for the agent", control: note }),
      ),
      actions: [
        { label: "Cancel", value: null },
        { label: future ? "Approve & schedule" : "Publish now", value: "go", kind: "primary", autofocus: true },
      ],
      onAction: async () => {
        try {
          if (hasEdits) {
            await api.patch(`api/admin/posts/${encodeURIComponent(d.id)}`, edits);
            markSaved({ schedule: false });
          }
          await api.post(`api/admin/posts/${encodeURIComponent(d.id)}/approve`, { scheduled_at: future ? iso : null, comment: note.value.trim() || null });
          decided = true;
          return true;
        } catch (err) {
          toast(err.message, "error");
          return err.status === 409;
        }
      },
    });
    if (choice !== "go") return;
    if (decided) {
      markSaved();
      toast(future ? `Scheduled for ${shortDate(iso)}.` : "Approved. Publishing now.");
    }
    await queue.ctx.afterDecision(d.id, decided ? "approved" : null);
  }

  async function submitReason(button, area) {
    const d = queue.ctx.s.detail;
    if (!d || !ed.mode) return;
    const changes = ed.mode === "changes";
    const reason = ed.reason.trim();
    if (changes && !reason) {
      area.setAttribute("aria-invalid", "true");
      area.focus();
      toast("Tell the agent what to change.", "error");
      return;
    }
    await withBusy(button, async () => {
      try {
        if (changes) await api.post(`api/admin/posts/${encodeURIComponent(d.id)}/request-changes`, { comment: reason });
        else await api.post(`api/admin/posts/${encodeURIComponent(d.id)}/reject`, { comment: reason || null });
        initEd(d); // discard drafts: the post is no longer editable
        toast(changes ? "Changes requested. The agent can submit a revision." : "Post rejected.");
        await queue.ctx.afterDecision(d.id, changes ? "changes_requested" : "rejected");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  async function unscheduleNow(button) {
    const d = queue.ctx.s.detail;
    if (!d || d.status !== "approved") return;
    await withBusy(button, async () => {
      try {
        await api.post(`api/admin/posts/${encodeURIComponent(d.id)}/unschedule`);
        toast("Unscheduled. The post is back in Pending.");
        await queue.ctx.afterDecision(d.id, "pending");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  async function retryNow() {
    const d = queue.ctx.s.detail;
    if (!d || d.status !== "failed" || document.querySelector("dialog[open]")) return;
    if (!validateCaption()) return;
    const edits = editPayload({ withSchedule: false });
    const hasEdits = Object.keys(edits).length > 0;
    let done = false;
    const choice = await openDialog({
      title: `Retry publishing this ${kindNoun(d)}?`,
      body: h(
        "div",
        { class: "section" },
        h("p", {}, `It is published on ${profileName(d)}'s account within a minute or two.`),
        d.error ? h("p", {}, `Last error: ${d.error}`) : null,
        hasEdits ? h("p", {}, "Your caption and alt-text edits are saved first.") : null,
      ),
      actions: [{ label: "Cancel", value: null }, { label: "Retry now", value: "go", kind: "primary", autofocus: true }],
      onAction: async () => {
        try {
          if (hasEdits) {
            await api.patch(`api/admin/posts/${encodeURIComponent(d.id)}`, edits);
            markSaved({ schedule: false });
          }
          await api.post(`api/admin/posts/${encodeURIComponent(d.id)}/retry`);
          done = true;
          return true;
        } catch (err) {
          toast(err.message, "error");
          return err.status === 409;
        }
      },
    });
    if (choice !== "go") return;
    if (done) {
      markSaved();
      toast("Queued for publishing.");
    }
    await queue.ctx.afterDecision(d.id, done ? "approved" : null);
  }

  // ------------------------------------------------------------------ published posts: operator actions
  const reasonField = (placeholder = "Optional. Kept in the post's history.") => {
    const control = h("textarea", { class: "textarea", rows: "2", maxlength: "2000", placeholder });
    return { control, field: field({ label: "Reason", control }), value: () => control.value.trim() };
  };
  const withReason = (payload, reason) => (reason ? { ...payload, reason } : payload);

  /** Re-fetch the list, the summary and the post after a change or a decision. */
  async function refreshAfter(d) {
    await queue.ctx.afterDecision(d.id, null);
  }

  async function postChange(d, payload) {
    return api.post(`api/admin/posts/${enc(d.id)}/changes`, payload);
  }

  function startLiveEdit() {
    const d = queue.ctx.s.detail;
    if (!d || !canEditLive(d) || ed.liveEdit) return;
    ed.liveEdit = true;
    ed.showOriginal = true;
    queue.ctx.renderReader();
    focusCaption();
  }

  function cancelLiveEdit() {
    ed.caption = ed.base.caption;
    ed.liveEdit = false;
    ed.showOriginal = false;
    queue.ctx.renderReader();
  }

  async function submitLiveEdit() {
    const d = queue.ctx.s.detail;
    if (!d || !canEditLive(d) || !ed.liveEdit || document.querySelector("dialog[open]")) return;
    if (!captionDirty()) {
      toast("The caption is unchanged.", "error");
      return;
    }
    if (!validateCaption()) return;
    const disclosure = disclosureFor(d);
    const reason = reasonField("Optional, e.g. “typo in the second line”. Kept in the post's history.");
    const text = ed.caption;
    let done = false;
    const choice = await openDialog({
      title: "Update the caption on Instagram?",
      body: h(
        "div",
        { class: "section" },
        h("p", {}, `The worker replaces the caption of the live post on ${profileName(d)}'s account within a few minutes.`),
        h("div", { class: "diff-box" }, h("div", { class: "diff-text" }, diffNodes(d.caption || "", text))),
        disclosure && !text.includes(disclosure) ? h("div", { class: "notice" }, icon("warning"), h("span", {}, `The caption doesn't contain the required disclosure “${disclosure}”.`)) : null,
        reason.field,
      ),
      actions: [{ label: "Cancel", value: null }, { label: "Update caption", value: "go", kind: "primary", autofocus: true }],
      onAction: async () => {
        try {
          await postChange(d, withReason({ type: "edit_caption", text }, reason.value()));
          done = true;
          return true;
        } catch (err) {
          toast(err.message, "error");
          return false;
        }
      },
    });
    if (choice !== "go" || !done) return;
    initEd(d); // back to the live caption: the change is queued, not applied yet
    toast("Caption change queued. The worker applies it within a few minutes.");
    await refreshAfter(d);
  }

  async function changeVisibility(d, type) {
    if (document.querySelector("dialog[open]")) return;
    const archive = type === "archive";
    const reason = reasonField();
    let done = false;
    const choice = await openDialog({
      title: archive ? "Archive this post?" : "Unarchive this post?",
      body: h(
        "div",
        { class: "section" },
        h(
          "p",
          {},
          archive
            ? `It disappears from ${profileName(d)}'s profile and feed. The account still sees it in its Archive, and you can unarchive it at any time.`
            : `It shows again on ${profileName(d)}'s profile, in its original place.`,
        ),
        reason.field,
      ),
      actions: [{ label: "Cancel", value: null }, { label: archive ? "Archive" : "Unarchive", value: "go", kind: "primary", autofocus: true }],
      onAction: async () => {
        try {
          await postChange(d, withReason({ type }, reason.value()));
          done = true;
          return true;
        } catch (err) {
          toast(err.message, "error");
          return false;
        }
      },
    });
    if (choice !== "go" || !done) return;
    toast(`${archive ? "Archive" : "Unarchive"} queued. The worker applies it within a few minutes.`);
    await refreshAfter(d);
  }

  async function pinComment(d) {
    if (document.querySelector("dialog[open]")) return;
    const area = h("textarea", { class: "textarea", id: "pin-comment-text", rows: "4", placeholder: "e.g. Correction: in the video the date is wrong, it's 12 March." });
    const count = h("div", { class: "counters" });
    const update = () => {
      const n = Array.from(area.value).length;
      clear(count, h("span", { class: `counter${n > MAX_COMMENT ? " bad" : ""}` }, `${n.toLocaleString()} / ${MAX_COMMENT.toLocaleString()} characters`));
      area.removeAttribute("aria-invalid");
    };
    area.addEventListener("input", update);
    update();
    const reason = reasonField();
    let done = false;
    const choice = await openDialog({
      title: "Pin a correction comment?",
      body: h(
        "div",
        { class: "section" },
        h("p", {}, `${profileName(d)} posts this comment on the post and pins it at the top. Everyone who sees the post can read it.`),
        h("div", { class: "field" }, h("label", { for: "pin-comment-text" }, "Comment"), area, count),
        reason.field,
      ),
      actions: [{ label: "Cancel", value: null }, { label: "Post and pin", value: "go", kind: "primary" }],
      // focus goes to the comment box (first focusable element in the dialog)
      onAction: async () => {
        const text = area.value.trim();
        if (!text || Array.from(text).length > MAX_COMMENT) {
          area.setAttribute("aria-invalid", "true");
          area.focus();
          toast(text ? `The comment is longer than ${MAX_COMMENT.toLocaleString()} characters.` : "Write the comment to pin.", "error");
          return false;
        }
        try {
          await postChange(d, withReason({ type: "pin_comment", text }, reason.value()));
          done = true;
          return true;
        } catch (err) {
          toast(err.message, "error");
          return false;
        }
      },
    });
    if (choice !== "go" || !done) return;
    toast("Comment queued. The worker posts and pins it within a few minutes.");
    await refreshAfter(d);
  }

  async function deletePost(d) {
    if (document.querySelector("dialog[open]")) return;
    const confirm = typeToConfirm("delete");
    const reason = reasonField();
    let done = false;
    const body = h(
      "div",
      { class: "section" },
      h("p", {}, `The post is deleted from ${profileName(d)}'s Instagram account.`),
      h("div", { class: "notice" }, icon("warning"), h("span", {}, RECENTLY_DELETED)),
      reason.field,
      confirm.field,
    );
    const pending = openDialog({
      title: "Delete this post from Instagram?",
      body,
      actions: [{ label: "Cancel", value: null }, { label: "Delete post", value: "go", kind: "danger" }],
      onAction: async () => {
        if (!confirm.ok()) {
          confirm.invalid();
          return false;
        }
        try {
          await postChange(d, withReason({ type: "delete", confirm: "delete" }, reason.value()));
          done = true;
          return true;
        } catch (err) {
          toast(err.message, "error");
          return false;
        }
      },
    });
    confirm.attach(body);
    const choice = await pending;
    if (choice !== "go" || !done) return;
    toast("Deletion queued. The worker deletes the post within a few minutes.");
    await refreshAfter(d);
  }

  async function requestCorrection(d) {
    if (document.querySelector("dialog[open]")) return;
    const area = h("textarea", { class: "textarea", rows: "4", maxlength: "10000", placeholder: "What is wrong, and what should the agent do about it?" });
    area.addEventListener("input", () => area.removeAttribute("aria-invalid"));
    let done = false;
    const pending = openDialog({
      title: "Ask the agent for a correction?",
      body: h(
        "div",
        { class: "section" },
        h(
          "p",
          {},
          "The agent sees your comment and can answer with a change proposal (for example a new caption or a pinned comment) or with a replacement post. A replacement goes through normal review; once it is published, this post is archived.",
        ),
        field({ label: "Comment for the agent (required)", control: area }),
      ),
      actions: [{ label: "Cancel", value: null }, { label: "Request correction", value: "go", kind: "primary" }],
      onAction: async () => {
        const comment = area.value.trim();
        if (!comment) {
          area.setAttribute("aria-invalid", "true");
          area.focus();
          toast("Tell the agent what to correct.", "error");
          return false;
        }
        try {
          await api.post(`api/admin/posts/${enc(d.id)}/request-correction`, { comment });
          done = true;
          return true;
        } catch (err) {
          toast(err.message, "error");
          return false;
        }
      },
    });
    queueMicrotask(() => area.focus());
    const choice = await pending;
    if (choice !== "go" || !done) return;
    toast("Correction requested. The agent sees it the next time it checks.");
    await refreshAfter(d);
  }

  async function withdrawCorrection(d, button) {
    await withBusy(button, async () => {
      try {
        await api.post(`api/admin/posts/${enc(d.id)}/withdraw-correction`);
        toast("Correction request withdrawn.");
        await refreshAfter(d);
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  // ------------------------------------------------------------------ published posts: decisions on changes
  function validDraft(c, text) {
    const focus = () => document.getElementById(`change-text-${c.id}`)?.focus();
    if (!text.trim()) {
      toast("The text can't be empty.", "error");
      focus();
      return false;
    }
    if (c.type === "edit_caption") {
      const st = captionStats(text);
      if (st.chars > MAX_CAPTION) {
        toast(`The caption is ${(st.chars - MAX_CAPTION).toLocaleString()} characters too long.`, "error");
        focus();
        return false;
      }
      if (st.hashtags > MAX_HASHTAGS) {
        toast(`Instagram allows at most ${MAX_HASHTAGS} hashtags; this caption has ${st.hashtags}.`, "error");
        focus();
        return false;
      }
    } else if (Array.from(text).length > MAX_COMMENT) {
      toast(`The comment is longer than ${MAX_COMMENT.toLocaleString()} characters.`, "error");
      focus();
      return false;
    }
    return true;
  }

  async function saveDraft(d, c, button) {
    const dr = drafts.get(String(c.id));
    if (!dr || dr.text === dr.base || !validDraft(c, dr.text)) return;
    await withBusy(button, async () => {
      try {
        await api.patch(`api/admin/post-changes/${enc(c.id)}`, { text: dr.text });
        dr.base = dr.text;
        toast("Text saved.");
        await queue.ctx.loadDetail({ silent: true });
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  function changeEffect(d, type) {
    const who = profileName(d);
    switch (type) {
      case "edit_caption": return `The caption of the post on ${who}'s account is replaced within a few minutes.`;
      case "archive": return `The post is hidden from ${who}'s profile. It can be unarchived later.`;
      case "unarchive": return `The post shows again on ${who}'s profile.`;
      case "delete": return `The post is deleted from ${who}'s account.`;
      case "pin_comment": return `${who} comments on the post and pins the comment at the top.`;
      default: return "The worker applies it within a few minutes.";
    }
  }

  async function approveChange(d, c) {
    if (document.querySelector("dialog[open]")) return;
    const dr = TEXT_CHANGES.has(c.type) ? drafts.get(String(c.id)) : null;
    const text = dr ? dr.text : c.text || "";
    if (TEXT_CHANGES.has(c.type) && !validDraft(c, text)) return;
    const dirty = Boolean(dr) && dr.text !== dr.base;
    const isDelete = c.type === "delete";
    const confirm = isDelete ? typeToConfirm("delete") : null;
    const note = h("textarea", { class: "textarea", rows: "2", maxlength: "10000", placeholder: "Optional. The agent sees this with the decision." });
    const disclosure = disclosureFor(d);
    let done = false;
    const body = h(
      "div",
      { class: "section" },
      h("p", {}, changeEffect(d, c.type)),
      isDelete ? h("div", { class: "notice" }, icon("warning"), h("span", {}, RECENTLY_DELETED)) : null,
      c.type === "edit_caption" ? h("div", { class: "diff-box" }, h("div", { class: "diff-text" }, diffNodes(d.caption != null ? d.caption : c.current_caption || "", text))) : null,
      c.type === "pin_comment" ? h("div", { class: "quote" }, text) : null,
      c.type === "edit_caption" && disclosure && !text.includes(disclosure) ? h("div", { class: "notice" }, icon("warning"), h("span", {}, `The caption doesn't contain the required disclosure “${disclosure}”.`)) : null,
      dirty ? h("p", {}, "Your edit to the text is saved first.") : null,
      field({ label: "Note for the agent", control: note }),
      confirm ? confirm.field : null,
    );
    const pending = openDialog({
      title: `Approve ${proposalTitle(c.type)}?`,
      body,
      actions: [{ label: "Cancel", value: null }, { label: isDelete ? "Delete post" : "Approve", value: "go", kind: isDelete ? "danger" : "primary", autofocus: !isDelete }],
      onAction: async () => {
        if (confirm && !confirm.ok()) {
          confirm.invalid();
          return false;
        }
        try {
          if (dirty) {
            await api.patch(`api/admin/post-changes/${enc(c.id)}`, { text });
            dr.base = text;
          }
          const payload = {};
          const comment = note.value.trim();
          if (comment) payload.comment = comment;
          if (isDelete) payload.confirm = "delete";
          await api.post(`api/admin/post-changes/${enc(c.id)}/approve`, payload);
          done = true;
          return true;
        } catch (err) {
          toast(err.message, "error");
          return err.status === 409; // already decided elsewhere: close and refresh
        }
      },
    });
    confirm?.attach(body);
    const choice = await pending;
    if (choice !== "go") return;
    if (done) toast("Approved. The worker applies it within a few minutes.");
    await refreshAfter(d);
  }

  async function rejectChange(d, c) {
    if (document.querySelector("dialog[open]")) return;
    const note = h("textarea", { class: "textarea", rows: "3", maxlength: "10000", placeholder: "Optional. The agent receives this note with the rejection." });
    let done = false;
    const pending = openDialog({
      title: `Reject ${proposalTitle(c.type)}?`,
      body: h("div", { class: "section" }, h("p", {}, "Nothing changes on Instagram. Rejecting is final."), field({ label: "Reason for the agent", control: note })),
      actions: [{ label: "Cancel", value: null }, { label: "Reject", value: "go", kind: "danger" }],
      onAction: async () => {
        try {
          const comment = note.value.trim();
          await api.post(`api/admin/post-changes/${enc(c.id)}/reject`, comment ? { comment } : {});
          done = true;
          return true;
        } catch (err) {
          toast(err.message, "error");
          return err.status === 409;
        }
      },
    });
    queueMicrotask(() => note.focus());
    const choice = await pending;
    if (choice !== "go") return;
    if (done) {
      drafts.delete(String(c.id));
      toast("Change rejected.");
    }
    await refreshAfter(d);
  }

  async function retryChange(d, c, button) {
    await withBusy(button, async () => {
      try {
        await api.post(`api/admin/post-changes/${enc(c.id)}/retry`);
        toast("Queued again. The worker retries it within a few minutes.");
        await refreshAfter(d);
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  /** After a list refresh: does the open post need re-reading? The post's updated_at doesn't move when a
   *  change is added, so the section 9 fields are compared too; rows of the Changes tab compare the change. */
  function rowStale(row, d) {
    if (isChangeItem(row)) {
      const c = (d.changes || []).find((x) => String(x.id) === String(row.id));
      return !c || c.status !== row.status || c.updated_at !== row.updated_at || (row.post ? postRowStale(row.post, d) : false);
    }
    return postRowStale(row, d);
  }

  function postRowStale(row, d) {
    return Boolean(
      (row.updated_at && row.updated_at !== d.updated_at) ||
        ("pending_changes" in row && Array.isArray(d.changes) && Number(row.pending_changes) !== d.changes.filter((c) => c.status === "pending").length) ||
        ("visibility" in row && (row.visibility ?? null) !== (d.visibility ?? null)) ||
        ("correction_status" in row && (row.correction_status ?? null) !== (d.correction?.status ?? null)),
    );
  }

  // ------------------------------------------------------------------ queue wiring
  queue = createQueue(app, route, {
    name: "posts",
    title: "Posts",
    noun: ["post", "posts"],
    storageKey: "apg-posts-tab",
    tabs: TABS,
    listPath: "api/admin/posts",
    detailPath: (id) => `api/admin/posts/${encodeURIComponent(id)}`,
    searchPlaceholder: "Search captions, notes, slots…",
    rowEl,
    sublineText: (ctx) =>
      sublineFor(ctx, {
        one: "post",
        many: "posts",
        queueText: {
          pending: (n) => (n ? `${plural(n, "post")} waiting for review` : "Nothing waiting for review"),
          scheduled: (n) => `${plural(n, "post")} scheduled`,
          changes: (n) => `${plural(n, "post")} waiting for the agent's revision`,
          published: (n) => `${plural(n, "post")} published`,
          post_changes: (n, c) =>
            c.currentFilter()?.key === "failed"
              ? n ? `${plural(n, "change")} to published posts failed: retry or reject` : "No failed changes"
              : n ? `${plural(n, "change")} to published posts waiting for review` : "No change waiting for review",
          failed: (n) => (n ? `${plural(n, "post")} failed: retry or reject` : "No failed posts"),
          rejected: (n) => `${plural(n, "post")} rejected`,
        },
      }),
    emptyText: (tab, ctx) => {
      if (tab !== "post_changes") return EMPTY_TEXT[tab];
      return ctx.currentFilter()?.key === "failed"
        ? "No change to a published post has failed."
        : "No change proposals are waiting. When the agent proposes a change to a published post, it appears here.";
    },
    rowId: (item) => (isChangeItem(item) ? item.post_id : item.id),
    rowStale,
    readerEmpty: (ctx) => [
      h("p", {}, ctx.s.tab === "post_changes" ? (ctx.s.items.length ? "Select a change to open its post." : "Changes the agent proposes for published posts appear here.") : ctx.s.items.length ? "Select a post to preview it and decide." : "When an agent submits a Reel, carousel or photo, it appears here for review."),
      h("p", { class: "hint" }, kbd("J"), kbd("K"), " move · ", kbd("A"), " approve · ", kbd("R"), " request changes · ", kbd("E"), " edit caption · ", kbd("/"), " search"),
    ],
    readerContent,
    actionBar,
    onDetail(d, { fresh }) {
      if (fresh || !ed || String(ed.id) !== String(d.id)) {
        initEd(d);
        if (fresh) drafts.clear();
      } else if (!isDirty() && !ed.mode && !ed.liveEdit) initEd(d, ed);
      syncDrafts(d);
    },
    onProfiles() { updateLive(); },
    isBusy: () => anyDirty() || Boolean(ed?.mode) || Boolean(ed?.liveEdit),
    onKey(e, key, ctx) {
      const d = ctx.s.detail;
      if (!d || !ed || String(d.id) !== String(ctx.s.selectedId) || String(ed.id) !== String(d.id)) return false;
      if (key === "a" && d.status === "pending") { approve(); return true; }
      if (key === "r" && d.status === "pending") { openForm("changes"); return true; }
      if (key === "e" && EDITABLE.has(d.status)) { focusCaption(); return true; }
      if (key === "e" && canEditLive(d)) { if (ed.liveEdit) focusCaption(); else startLiveEdit(); return true; }
      return false;
    },
    summaryKey: (summary) => JSON.stringify([summary?.posts || null, summary?.post_changes || null, summary?.corrections || null]),
    canLeave: () => !anyDirty(),
    destroy: () => clearInterval(inFlightTimer),
  });

  // Operator changes stay "approved" until the worker runs them (writes are 25–70 s apart): while the open
  // post has one in flight, re-read it every 10 s so the status moves on without a manual refresh.
  const inFlightTimer = setInterval(() => {
    const d = queue.ctx.s.detail;
    if (document.hidden || !d || !Array.isArray(d.changes) || !d.changes.some((c) => IN_FLIGHT.has(c.status))) return;
    if (anyDirty() || ed?.mode || ed?.liveEdit || document.querySelector("dialog[open]")) return;
    queue.ctx.loadDetail({ silent: true });
  }, 10000);

  return {
    el: queue.el,
    update(r) {
      if (String(r.id ?? "") !== String(queue.ctx.s.selectedId ?? "")) {
        ed = null;
        drafts.clear();
      }
      queue.update(r);
    },
    canLeave: queue.canLeave,
    destroy: queue.destroy,
  };
}
