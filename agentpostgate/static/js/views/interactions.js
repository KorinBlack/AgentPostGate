// Interactions: likes, follows, comments, replies and DMs the agent asked for. Review-mode actions wait
// here; direct ones pass through and show up in Queued / Done.
import { api } from "../api.js";
import {
  agentRef, clear, copyText, diffNodes, errorBlock, fullTime, h, historySection, icon, igMediaLink, igUserLink,
  kbd, markInvisible, openDialog, plural, relTime, statusPill, toast, truncate, withBusy,
} from "../ui.js";
import { createQueue, sublineFor } from "./queue.js";

const TABS = [
  { key: "pending", label: "Pending", statuses: ["pending"], queue: true },
  { key: "queued", label: "Queued", statuses: ["approved", "executing"] },
  { key: "done", label: "Done", statuses: ["done"] },
  { key: "failed", label: "Failed", statuses: ["failed"], queue: true },
  { key: "rejected", label: "Rejected", statuses: ["rejected"] },
  { key: "all", label: "All", statuses: null },
];
const EMPTY_TEXT = {
  pending: "No interactions are waiting for review.",
  queued: "Nothing is queued.",
  done: "No interaction has run yet.",
  failed: "No interaction has failed.",
  rejected: "No interaction has been rejected.",
  all: "The agent hasn't asked for any interaction yet.",
};
export const ACTION_LABELS = {
  like: "Like",
  unlike: "Unlike",
  follow: "Follow",
  unfollow: "Unfollow",
  comment: "Comment",
  reply: "Reply",
  dm: "Direct message",
  delete_comment: "Delete comment",
};
const TEXT_TYPES = new Set(["comment", "reply", "dm"]);
const TEXT_LIMIT = { comment: 2200, reply: 2200, dm: 1000 };
const CONTEXT_LABELS = { comment: "Comment", caption: "Post caption", message: "Message", dm: "Message", thread: "Conversation", bio: "Bio", notification: "Notification" };

function titleFor(a) {
  const user = a.target?.username ? `@${a.target.username}` : null;
  const author = a.context?.author ? `@${String(a.context.author).replace(/^@/, "")}` : user;
  switch (a.type) {
    case "like": return "Like a post";
    case "unlike": return "Remove a like";
    case "follow": return `Follow ${user || "an account"}`;
    case "unfollow": return `Unfollow ${user || "an account"}`;
    case "comment": return "Comment on a post";
    case "reply": return `Reply to ${author || "a comment"}`;
    case "dm": return `Message ${user || "a conversation"}`;
    case "delete_comment": return "Delete a comment";
    default: return ACTION_LABELS[a.type] || a.type;
  }
}

function targetSummary(a) {
  const t = a.target || {};
  if (t.username) return `@${t.username}`;
  if (t.media_code) return `post ${t.media_code}`;
  if (t.thread_id) return "a conversation";
  if (t.media_id) return "a post";
  return "";
}

export function createInteractions(app, route) {
  let ed = null;
  let queue = null;

  function initEd(a) {
    ed = { id: a.id, text: a.text || "", base: a.text || "", mode: null, reason: "", showOriginal: false };
  }
  const isDirty = () => Boolean(ed) && ed.text !== ed.base;

  // ------------------------------------------------------------------ rows
  function rowEl(item, ctx) {
    const selected = String(item.id) === String(ctx.s.selectedId);
    const target = targetSummary(item);
    return h(
      "a",
      {
        class: `row${item.status === "pending" ? " unread" : ""}${selected ? " selected" : ""}`,
        href: `#/interactions/${encodeURIComponent(item.id)}`,
        role: "listitem",
        "aria-current": selected ? "true" : null,
        dataset: { id: String(item.id) },
      },
      h(
        "span",
        { class: "row-line" },
        h("span", { class: "row-title" }, titleFor(item)),
        h("time", { class: "row-time", datetime: item.created_at, title: fullTime(item.created_at) }, relTime(item.created_at)),
      ),
      h(
        "span",
        { class: "row-line" },
        h("span", { class: `type-badge type-${item.type}` }, ACTION_LABELS[item.type] || item.type),
        h("span", { class: "row-meta" }, h("strong", {}, item.profile?.name || ""), target ? ` · ${target}` : "", item.agent?.name ? [" · by ", agentRef(item.agent, { link: false })] : null),
        item.policy === "direct" ? h("span", { class: "muted small", title: "Runs without review" }, "direct") : null,
        ctx.s.tab === "all" || ctx.s.tab === "queued" ? statusPill(item.status, "action") : null,
      ),
      item.text ? h("span", { class: "row-preview" }, truncate(item.text, 140)) : null,
    );
  }

  // ------------------------------------------------------------------ reader
  function readerContent(a, ctx) {
    if (!ed || String(ed.id) !== String(a.id)) initEd(a);
    const nodes = [];
    const copyId = h("button", { class: "btn ghost sm icon-only", type: "button", "aria-label": "Copy action ID", title: "Copy action ID" }, icon("copy", "sm"));
    copyId.addEventListener("click", () => copyText(String(a.id), "Action ID copied"));
    nodes.push(
      h(
        "div",
        { class: "reader-top" },
        ctx.backButton(),
        statusPill(a.status, "action"),
        h("span", { class: `type-badge type-${a.type}` }, ACTION_LABELS[a.type] || a.type),
        h("span", { class: "id-chip", title: String(a.id) }, String(a.id).slice(0, 8), copyId),
        h("span", { class: "spacer" }),
        a.policy ? h("span", { class: "muted small" }, a.policy === "direct" ? "Direct policy" : "Review policy") : null,
      ),
    );
    nodes.push(h("h2", { class: "subject" }, titleFor(a)));

    const t = a.target || {};
    const kv = h("dl", { class: "kv" });
    const row = (label, value) => kv.append(h("dt", {}, label), h("dd", {}, value));
    row("Profile", a.profile?.name || "—");
    if (a.agent?.name) row("Agent", [agentRef(a.agent), a.agent.id == null ? h("span", { class: "muted small" }, " (deleted)") : null]);
    if (t.media_code || t.media_id) row("Post", [igMediaLink(t.media_code, t.media_code) || null, t.media_id ? h("span", { class: "mono muted" }, ` ${t.media_id}`) : null]);
    if (t.username || t.user_id) row("Account", [igUserLink(t.username), t.user_id ? h("span", { class: "mono muted" }, ` ${t.user_id}`) : null]);
    if (t.thread_id) row("Conversation", h("span", { class: "mono" }, String(t.thread_id)));
    if (t.comment_id) row("Comment", h("span", { class: "mono" }, String(t.comment_id)));
    row("Requested", h("time", { datetime: a.created_at }, fullTime(a.created_at)));
    if (a.executed_at) row("Executed", h("time", { datetime: a.executed_at }, fullTime(a.executed_at)));
    if (a.decided_by) row("Decided", `${a.decided_by}${a.decided_at ? ` · ${fullTime(a.decided_at)}` : ""}`);
    nodes.push(kv);

    if (a.context && (a.context.text || a.context.author)) {
      const { node, hidden } = markInvisible(a.context.text || "");
      const kind = CONTEXT_LABELS[a.context.kind] || (a.context.kind ? String(a.context.kind).replace(/_/g, " ") : "Text");
      nodes.push(
        h(
          "section",
          { class: "context-box", "aria-label": "What the agent is responding to" },
          h(
            "div",
            { class: "note-label" },
            icon("reply", "sm"),
            `${kind}${a.context.author ? " by " : ""}`,
            a.context.author ? igUserLink(a.context.author) : null,
            hidden ? h("span", { class: "pill error" }, plural(hidden, "hidden character")) : null,
          ),
          h("div", { class: "plain-text" }, node),
        ),
      );
    }

    nodes.push(
      h(
        "section",
        { class: "note", "aria-label": "Agent's reason" },
        h("div", { class: "note-label" }, a.agent?.name ? `Why ${a.agent.name} wants this` : "Why the agent wants this"),
        a.reason ? h("div", { class: "note-body" }, a.reason) : h("div", { class: "muted" }, "No reason given."),
      ),
    );

    const decision = decisionBlock(a);
    if (decision) nodes.push(decision);
    if (TEXT_TYPES.has(a.type) || a.text) nodes.push(textSection(a));
    if (a.result && Object.keys(a.result).length) {
      nodes.push(
        h(
          "details",
          { class: "more" },
          h("summary", {}, a.result.dry_run ? "Result (dry run)" : "Result"),
          h("pre", { class: "code-block" }, JSON.stringify(a.result, null, 2)),
        ),
      );
    }
    nodes.push(historySection(a.events));
    return nodes;
  }

  function decisionBlock(a) {
    const by = a.decided_by ? ` by ${a.decided_by}` : "";
    const when = a.decided_at ? ` · ${fullTime(a.decided_at)}` : "";
    const block = (label, body) => h("section", { class: "decision", "aria-label": "Outcome" }, h("div", { class: "note-label" }, label), body);
    switch (a.status) {
      case "failed":
        return errorBlock("The action failed", a.error || "Unknown error");
      case "rejected":
        return block(`Rejected${by}${when}`, a.decision_comment ? h("div", { class: "note-body" }, a.decision_comment) : h("div", { class: "muted" }, "No reason was given."));
      case "done":
        return block(
          [`Done${a.executed_at ? ` · ${fullTime(a.executed_at)}` : ""}`, a.result?.dry_run ? h("span", { class: "pill" }, "Dry run: nothing was sent") : null],
          a.decided_by ? h("div", { class: "muted small" }, `Approved${by}${when}`) : null,
        );
      case "approved":
      case "executing":
        return block(
          a.status === "executing" ? "Running now" : `Queued${a.decided_by ? ` · approved${by}` : " · direct policy"}`,
          h("div", { class: "muted small" }, "The worker runs queued actions one at a time, with a pause of 25–70 seconds between writes."),
        );
      case "cancelled":
        return block(`Cancelled · ${fullTime(a.updated_at)}`, h("div", { class: "muted" }, "Withdrawn by the agent."));
      default:
        return null;
    }
  }

  function textSection(a) {
    const editable = a.status === "pending" && TEXT_TYPES.has(a.type);
    const limit = TEXT_LIMIT[a.type] || 2200;
    const label = a.type === "dm" ? "Message" : a.type === "reply" ? "Reply" : "Text";
    const original = a.text_original != null ? a.text_original : a.text || "";
    const area = h("textarea", { class: "textarea", id: "action-text", rows: "5", readonly: !editable, "aria-describedby": "action-text-count" });
    area.value = ed.text;
    const count = h("div", { class: "counters", id: "action-text-count" });
    const toggle = h("button", { class: "text-btn", type: "button", "aria-controls": "action-diff" });
    const diffBox = h("div", { class: "diff-box hidden", id: "action-diff" });
    const update = () => {
      const n = Array.from(ed.text).length;
      clear(count, h("span", { class: `counter${n > limit ? " bad" : ""}` }, `${n.toLocaleString()} / ${limit.toLocaleString()} characters`));
      if (n > limit) area.setAttribute("aria-invalid", "true");
      else area.removeAttribute("aria-invalid");
      const differs = ed.text !== original;
      toggle.classList.toggle("hidden", !(a.text_edited || differs));
      toggle.textContent = ed.showOriginal ? "Hide original" : "Compare with original";
      toggle.setAttribute("aria-expanded", String(ed.showOriginal));
      diffBox.classList.toggle("hidden", !ed.showOriginal);
      if (ed.showOriginal) {
        clear(diffBox, differs ? h("div", { class: "diff-text" }, diffNodes(original, ed.text)) : h("div", { class: "muted" }, "No differences."));
      }
    };
    area.addEventListener("input", () => { ed.text = area.value; update(); queue.ctx.renderBar(); });
    toggle.addEventListener("click", () => { ed.showOriginal = !ed.showOriginal; update(); });
    update();
    return h(
      "section",
      { class: "section", "aria-label": label },
      h("div", { class: "section-head" }, h("h3", {}, h("label", { for: "action-text" }, label)), a.text_edited ? h("span", { class: "pill" }, "Edited") : null, toggle),
      area,
      count,
      diffBox,
    );
  }

  // ------------------------------------------------------------------ decisions
  function actionBar(a, ctx, opts = {}) {
    if (a.status !== "pending" && a.status !== "failed") return null;
    if (!ed || String(ed.id) !== String(a.id)) initEd(a);
    const bar = h("div", { class: "action-bar", role: "region", "aria-label": "Decision" });
    if (ed.mode === "reject") {
      const area = h("textarea", { class: "textarea", id: "action-reason", maxlength: "10000", placeholder: "Optional. The agent receives this note with the rejection." });
      area.value = ed.reason;
      area.addEventListener("input", () => { ed.reason = area.value; });
      const cancel = h("button", { class: "btn", type: "button" }, "Cancel");
      cancel.addEventListener("click", closeForm);
      const confirm = h("button", { class: "btn danger", type: "button" }, "Reject");
      confirm.addEventListener("click", () => reject(confirm));
      area.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); reject(confirm); }
        if (e.key === "Escape") { e.preventDefault(); closeForm(); }
      });
      bar.append(
        h("div", { class: "reject-form" }, h("label", { for: "action-reason", class: "label-text" }, "Reason for the agent (optional)"), area),
        h("div", { class: "action-row" }, h("span", { class: "summary" }, "Rejecting is final. Ctrl+Enter to confirm, Esc to cancel."), cancel, confirm),
      );
      if (opts.focus) queueMicrotask(() => area.focus());
      return bar;
    }
    const buttons = [];
    let summary;
    const rejectBtn = h("button", { class: "btn", type: "button" }, "Reject", a.status === "pending" ? kbd("R") : null);
    rejectBtn.addEventListener("click", openForm);
    if (a.status === "pending") {
      if (TEXT_TYPES.has(a.type)) {
        const save = h("button", { class: "btn save-btn", type: "button", disabled: !isDirty() }, "Save text");
        save.addEventListener("click", () => saveText(save));
        buttons.push(save);
      }
      summary = ["Runs on ", h("strong", {}, a.profile?.name || "the profile"), " within its daily cap, paced like a person"];
      const approveBtn = h("button", { class: "btn primary", type: "button" }, icon("check"), "Approve", kbd("A"));
      approveBtn.addEventListener("click", approve);
      buttons.push(rejectBtn, approveBtn);
    } else {
      summary = `Failed: ${a.error || "unknown error"}`;
      const retry = h("button", { class: "btn primary", type: "button" }, icon("refresh"), "Retry");
      retry.addEventListener("click", () => retryNow(retry));
      buttons.push(rejectBtn, retry);
    }
    bar.append(h("div", { class: "action-row" }, h("span", { class: "summary" }, summary), buttons));
    return bar;
  }

  function openForm() {
    const a = queue.ctx.s.detail;
    if (!a || (a.status !== "pending" && a.status !== "failed")) return;
    ed.mode = "reject";
    ed.reason = "";
    queue.ctx.renderBar({ focus: true });
  }

  function closeForm() {
    ed.mode = null;
    queue.ctx.renderBar();
  }

  function textValid(a) {
    if (!TEXT_TYPES.has(a.type)) return true;
    const limit = TEXT_LIMIT[a.type] || 2200;
    if (!ed.text.trim()) {
      toast("The text can't be empty.", "error");
      document.getElementById("action-text")?.focus();
      return false;
    }
    if (Array.from(ed.text).length > limit) {
      toast(`The text is longer than ${limit.toLocaleString()} characters.`, "error");
      document.getElementById("action-text")?.focus();
      return false;
    }
    return true;
  }

  async function saveText(button) {
    const a = queue.ctx.s.detail;
    if (!a || !isDirty() || !textValid(a)) return;
    await withBusy(button, async () => {
      try {
        await api.patch(`api/admin/actions/${encodeURIComponent(a.id)}`, { text: ed.text });
        ed.base = ed.text;
        toast("Text saved.");
        await queue.ctx.loadDetail({ silent: true });
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  async function approve() {
    const a = queue.ctx.s.detail;
    if (!a || a.status !== "pending" || document.querySelector("dialog[open]")) return;
    if (ed.mode) closeForm();
    if (!textValid(a)) return;
    const dirty = isDirty();
    let decided = false;
    const choice = await openDialog({
      title: `Approve: ${titleFor(a)}?`,
      body: h(
        "div",
        { class: "section" },
        h("p", {}, `It runs on ${a.profile?.name || "the profile"}'s account in the next few minutes. Instagram actions can't be recalled once done.`),
        TEXT_TYPES.has(a.type) ? h("div", { class: "quote" }, ed.text) : null,
        dirty ? h("p", {}, "Your edit to the text is saved first.") : null,
      ),
      actions: [{ label: "Cancel", value: null }, { label: "Approve", value: "go", kind: "primary", autofocus: true }],
      onAction: async () => {
        try {
          if (dirty) {
            await api.patch(`api/admin/actions/${encodeURIComponent(a.id)}`, { text: ed.text });
            ed.base = ed.text;
          }
          await api.post(`api/admin/actions/${encodeURIComponent(a.id)}/approve`);
          decided = true;
          return true;
        } catch (err) {
          toast(err.message, "error");
          return err.status === 409;
        }
      },
    });
    if (choice !== "go") return;
    if (decided) toast("Approved. It runs shortly.");
    await queue.ctx.afterDecision(a.id, decided ? "approved" : null);
  }

  async function reject(button) {
    const a = queue.ctx.s.detail;
    if (!a) return;
    await withBusy(button, async () => {
      try {
        await api.post(`api/admin/actions/${encodeURIComponent(a.id)}/reject`, { comment: ed.reason.trim() || null });
        initEd(a);
        toast("Rejected.");
        await queue.ctx.afterDecision(a.id, "rejected");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  async function retryNow(button) {
    const a = queue.ctx.s.detail;
    if (!a || a.status !== "failed") return;
    await withBusy(button, async () => {
      try {
        await api.post(`api/admin/actions/${encodeURIComponent(a.id)}/retry`);
        toast("Queued again.");
        await queue.ctx.afterDecision(a.id, "approved");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  queue = createQueue(app, route, {
    name: "interactions",
    title: "Interactions",
    noun: ["interaction", "interactions"],
    storageKey: "apg-actions-tab",
    tabs: TABS,
    listPath: "api/admin/actions",
    detailPath: (id) => `api/admin/actions/${encodeURIComponent(id)}`,
    searchPlaceholder: null,
    rowEl,
    sublineText: (ctx) =>
      sublineFor(ctx, {
        one: "interaction",
        many: "interactions",
        queueText: {
          pending: (n) => (n ? `${plural(n, "interaction")} waiting for review` : "Nothing waiting for review"),
          queued: (n) => `${plural(n, "interaction")} queued for the worker`,
          done: (n) => `${plural(n, "interaction")} done`,
          failed: (n) => (n ? `${plural(n, "interaction")} failed: retry or reject` : "No failed interactions"),
          rejected: (n) => `${plural(n, "interaction")} rejected`,
        },
      }),
    emptyText: (tab) => EMPTY_TEXT[tab],
    readerEmpty: (ctx) => [
      h("p", {}, ctx.s.items.length ? "Select an interaction to review it." : "Comments, replies and messages that need review appear here. Likes and follows usually run directly."),
      h("p", { class: "hint" }, kbd("J"), kbd("K"), " move · ", kbd("A"), " approve · ", kbd("R"), " reject"),
    ],
    readerContent,
    actionBar,
    onDetail(a, { fresh }) {
      if (fresh || !ed || String(ed.id) !== String(a.id) || (!isDirty() && !ed.mode)) initEd(a);
    },
    isBusy: () => isDirty() || Boolean(ed?.mode),
    onKey(e, key, ctx) {
      const a = ctx.s.detail;
      if (!a || !ed || String(a.id) !== String(ctx.s.selectedId)) return false;
      if (key === "a" && a.status === "pending") { approve(); return true; }
      if (key === "r" && (a.status === "pending" || a.status === "failed")) { openForm(); return true; }
      if (key === "e" && a.status === "pending" && TEXT_TYPES.has(a.type)) { document.getElementById("action-text")?.focus(); return true; }
      return false;
    },
    summaryKey: (summary) => JSON.stringify(summary?.actions || null),
    canLeave: () => !isDirty(),
  });

  return {
    el: queue.el,
    update(r) {
      if (String(r.id ?? "") !== String(queue.ctx.s.selectedId ?? "")) ed = null;
      queue.update(r);
    },
    canLeave: queue.canLeave,
    destroy: queue.destroy,
  };
}

