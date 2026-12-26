import { api, onUnauthorized, setCsrf } from "./api.js";
import { brandMark, clear, errorBlock, field, h, icon, withBusy } from "./ui.js";
import { createAgents } from "./views/agents.js";
import { createCalendar } from "./views/calendar.js";
import { createInteractions } from "./views/interactions.js";
import { createPosts } from "./views/posts.js";
import { createProfiles } from "./views/profiles.js";
import { createQuarantine } from "./views/quarantine.js";
import { createSettings } from "./views/settings.js";

const root = document.getElementById("root");
const POLL_MS = 30000;

const state = { me: null, meta: null, stats: null };
const statsListeners = new Set();
let shell = null;
let current = null; // { name, view }
let currentHash = null;
let pollTimer = null;
let pageTitle = "";

const app = {
  state,
  navigate(hash, { replace = false } = {}) {
    if (replace) {
      history.replaceState(null, "", hash);
      route();
    } else if (location.hash === hash) {
      route();
    } else {
      location.hash = hash;
    }
  },
  refreshStats,
  onStats(fn) {
    statsListeners.add(fn);
    return () => statsListeners.delete(fn);
  },
  setTitle(title) {
    pageTitle = title;
    updateDocumentTitle();
  },
};

// ---------------------------------------------------------------------------- routing
const VIEWS = {
  posts: createPosts,
  interactions: createInteractions,
  quarantine: createQuarantine,
  calendar: createCalendar,
  profiles: createProfiles,
  agents: createAgents,
  settings: createSettings,
};
const ID = "([A-Za-z0-9._:~%-]{1,128})";

function decodeId(raw) {
  if (!raw) return null;
  try { return decodeURIComponent(raw); } catch { return raw; }
}

function parseRoute(hash) {
  let m;
  for (const name of ["posts", "interactions", "quarantine"]) {
    if ((m = hash.match(new RegExp(`^#/${name}(?:/${ID})?/?$`)))) return { view: name, id: decodeId(m[1]) };
  }
  if (/^#\/calendar\/?$/.test(hash)) return { view: "calendar" };
  if ((m = hash.match(new RegExp(`^#/profiles(?:/${ID})?/?$`)))) return { view: "profiles", id: decodeId(m[1]) };
  if ((m = hash.match(new RegExp(`^#/agents(?:/${ID})?/?$`)))) return { view: "agents", id: decodeId(m[1]) };
  // #/settings/notifications/new?profile=<id> opens the channel editor with that profile preselected
  if ((m = hash.match(/^#\/settings(?:\/(general|notifications|staging|operators|account))?(?:\/(new|\d+))?\/?(?:\?profile=(\d+))?$/))) {
    return { view: "settings", section: m[1] || "general", id: m[2] || null, profileId: m[3] || null };
  }
  return null;
}

function route() {
  if (!shell) return;
  const hash = location.hash || "#/posts";
  if (current && currentHash && hash !== currentHash && current.view.canLeave && !current.view.canLeave()) {
    if (!window.confirm("You have unsaved changes. Leave without saving?")) {
      history.replaceState(null, "", currentHash);
      return;
    }
  }
  const r = parseRoute(hash);
  if (!r) {
    history.replaceState(null, "", "#/posts");
    route();
    return;
  }
  currentHash = hash;
  updateNav(r);
  shell.sidebar.classList.remove("open");
  shell.menuBtn.setAttribute("aria-expanded", "false");
  if (current && current.name === r.view && current.view.update) {
    current.view.update(r);
    return;
  }
  current?.view.destroy?.();
  const view = VIEWS[r.view](app, r);
  clear(shell.main, view.el);
  current = { name: r.view, view };
}

window.addEventListener("hashchange", route);
window.addEventListener("beforeunload", (event) => {
  if (current?.view.canLeave && !current.view.canLeave()) event.preventDefault();
});

// ---------------------------------------------------------------------------- shell
function navLink(href, iconName, label, extra) {
  return h("a", { class: "nav-item", href }, icon(iconName), h("span", {}, label), extra);
}

function badge() {
  const count = h("span", { class: "count" });
  const alert = h("span", { class: "nav-alert hidden" });
  const info = h("span", { class: "nav-info hidden" });
  return { el: h("span", { class: "nav-badges" }, info, alert, count), count, alert, info };
}

function themeSwitch() {
  const options = [
    ["system", "monitor", "Use the system theme"],
    ["light", "sun", "Light theme"],
    ["dark", "moon", "Dark theme"],
  ];
  let saved = "system";
  try { saved = localStorage.getItem("apg-theme") || "system"; } catch { /* ignore */ }
  const wrap = h("div", { class: "theme-switch", role: "group", "aria-label": "Theme" });
  const buttons = options.map(([value, iconName, label]) => {
    const btn = h("button", { type: "button", "aria-label": label, title: label, "aria-pressed": String(saved === value) }, icon(iconName, "sm"));
    btn.addEventListener("click", () => {
      try { value === "system" ? localStorage.removeItem("apg-theme") : localStorage.setItem("apg-theme", value); } catch { /* ignore */ }
      if (value === "system") delete document.documentElement.dataset.theme;
      else document.documentElement.dataset.theme = value;
      buttons.forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
    });
    return btn;
  });
  wrap.append(...buttons);
  return wrap;
}

function renderShell() {
  const badges = { posts: badge(), interactions: badge(), quarantine: badge(), profiles: badge(), settings: badge() };
  const links = {
    posts: navLink("#/posts", "posts", "Posts", badges.posts.el),
    interactions: navLink("#/interactions", "interactions", "Interactions", badges.interactions.el),
    quarantine: navLink("#/quarantine", "shield", "Quarantine", badges.quarantine.el),
    calendar: navLink("#/calendar", "calendar", "Calendar"),
    profiles: navLink("#/profiles", "profiles", "Profiles", badges.profiles.el),
    agents: navLink("#/agents", "bot", "Agents"),
    settings: navLink("#/settings/general", "settings", "Settings", badges.settings.el),
  };
  const sub = {
    general: h("a", { class: "nav-item", href: "#/settings/general" }, "General"),
    notifications: h("a", { class: "nav-item", href: "#/settings/notifications" }, "Notifications"),
    staging: h("a", { class: "nav-item", href: "#/settings/staging" }, "Media staging"),
    operators: h("a", { class: "nav-item", href: "#/settings/operators" }, "Operators"),
    account: h("a", { class: "nav-item", href: "#/settings/account" }, "Account"),
  };
  const subNav = h("div", { class: "nav-sub" }, Object.values(sub));
  const logout = h("button", { class: "btn ghost sm icon-only", type: "button", "aria-label": "Sign out", title: "Sign out" }, icon("logout"));
  logout.addEventListener("click", () => withBusy(logout, signOut));

  const brand = () => h("a", { class: "brand", href: "#/posts" }, brandMark(), h("span", { class: "brand-name" }, "AgentPostGate"));
  const sidebar = h(
    "aside",
    { class: "sidebar", id: "sidebar" },
    brand(),
    h(
      "nav",
      { class: "nav", "aria-label": "Main" },
      h("div", { class: "nav-group-label first" }, "Review"),
      links.posts,
      links.interactions,
      links.quarantine,
      links.calendar,
      h("div", { class: "nav-group-label" }, "Manage"),
      links.profiles,
      links.agents,
      links.settings,
      subNav,
    ),
    h(
      "div",
      { class: "sidebar-foot" },
      themeSwitch(),
      h(
        "div",
        { class: "user-row" },
        h("span", { class: "avatar", "aria-hidden": "true" }, (state.me.username || "?").slice(0, 2)),
        h("span", { class: "who", title: state.me.username }, state.me.username),
        logout,
      ),
    ),
  );
  const menuCount = h("span", { class: "menu-count hidden", "aria-hidden": "true" });
  const menuBtn = h("button", { class: "btn ghost icon-only menu-btn", type: "button", "aria-label": "Open menu", "aria-controls": "sidebar", "aria-expanded": "false" }, icon("menu"), menuCount);
  menuBtn.addEventListener("click", () => {
    const open = !sidebar.classList.contains("open");
    sidebar.classList.toggle("open", open);
    menuBtn.setAttribute("aria-expanded", String(open));
  });
  const closeBtn = h("button", { class: "btn ghost icon-only", type: "button", "aria-label": "Close menu" }, icon("x"));
  closeBtn.addEventListener("click", () => {
    sidebar.classList.remove("open");
    menuBtn.setAttribute("aria-expanded", "false");
    menuBtn.focus();
  });
  const mobileClose = h("div", { class: "mobile-close" }, closeBtn);
  sidebar.prepend(mobileClose);

  const topbar = h("header", { class: "topbar" }, brand(), menuBtn);
  const main = h("main", { class: "sheet", id: "main" });
  clear(root, h("div", { class: "app" }, topbar, sidebar, main));
  shell = { main, sidebar, links, sub, subNav, badges, menuBtn, menuCount };
}

function updateNav(r) {
  for (const [name, link] of Object.entries(shell.links)) {
    const active = name === r.view;
    link.classList.toggle("active", active);
    if (active) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  shell.subNav.classList.toggle("hidden", r.view !== "settings");
  for (const [name, link] of Object.entries(shell.sub)) {
    const active = r.view === "settings" && r.section === name;
    link.classList.toggle("active", active);
    if (active) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
}

const num = (v) => Number(v) || 0;

function waitingCount(summary) {
  if (!summary) return 0;
  // post_changes / corrections only exist on servers with SPEC section 9
  return num(summary.posts?.pending) + num(summary.post_changes?.pending) + num(summary.actions?.pending) + num(summary.quarantine?.held);
}

function updateDocumentTitle() {
  const waiting = waitingCount(state.stats);
  document.title = `${waiting ? `(${waiting}) ` : ""}${pageTitle ? `${pageTitle} · ` : ""}AgentPostGate`;
}

/** count/failed/info are numbers; the labels are full sentences for screen readers and tooltips. */
function setBadge(b, { count = 0, label = "", failed = 0, failedLabel = "", info = 0, infoLabel = "" }) {
  b.count.textContent = count ? String(count) : "";
  if (count) {
    b.count.setAttribute("aria-label", label);
    b.count.title = label;
  } else {
    b.count.removeAttribute("aria-label");
    b.count.removeAttribute("title");
  }
  b.alert.classList.toggle("hidden", !failed);
  b.alert.textContent = failed ? `${failed} failed` : "";
  b.alert.title = failed ? failedLabel : "";
  b.info.classList.toggle("hidden", !info);
  if (info) {
    clear(b.info, icon("reply", "sm"), String(info));
    b.info.title = infoLabel;
    b.info.setAttribute("aria-label", infoLabel);
  } else {
    clear(b.info);
    b.info.removeAttribute("aria-label");
  }
}

const countText = (n, one, many) => `${n} ${n === 1 ? one : many}`;

function postsBadge(summary) {
  const posts = summary.posts || {};
  const changes = summary.post_changes || {};
  const pending = num(posts.pending);
  const proposals = num(changes.pending);
  const failedPosts = num(posts.failed);
  const failedChanges = num(changes.failed);
  const corrections = num(summary.corrections?.requested);
  const join = (parts) => parts.filter(Boolean).join(", ");
  return {
    count: pending + proposals,
    label: join([pending && countText(pending, "post waiting for review", "posts waiting for review"), proposals && countText(proposals, "change to a published post waiting for review", "changes to published posts waiting for review")]),
    failed: failedPosts + failedChanges,
    failedLabel: join([failedPosts && countText(failedPosts, "post failed to publish", "posts failed to publish"), failedChanges && countText(failedChanges, "change to a published post failed", "changes to published posts failed")]),
    info: corrections,
    infoLabel: countText(corrections, "correction request waiting for the agent", "correction requests waiting for the agent"),
  };
}

// ---------------------------------------------------------------------------- summary polling
async function refreshStats() {
  if (!state.me) return;
  try {
    const summary = await api.get("api/admin/summary");
    const previous = state.stats;
    state.stats = summary;
    if (shell) {
      setBadge(shell.badges.posts, postsBadge(summary));
      const actionsPending = num(summary.actions?.pending);
      const actionsFailed = num(summary.actions?.failed);
      setBadge(shell.badges.interactions, {
        count: actionsPending,
        label: countText(actionsPending, "interaction waiting for review", "interactions waiting for review"),
        failed: actionsFailed,
        failedLabel: countText(actionsFailed, "interaction failed", "interactions failed"),
      });
      const held = num(summary.quarantine?.held);
      setBadge(shell.badges.quarantine, { count: held, label: countText(held, "text held", "texts held") });
      const tokens = num(summary.alerts?.profile_tokens);
      setBadge(shell.badges.profiles, {
        count: 0, label: "", failed: tokens,
        failedLabel: countText(tokens, "profile has an official API token problem", "profiles have an official API token problem"),
      });
      shell.badges.profiles.alert.textContent = tokens ? `${tokens} ${tokens === 1 ? "token" : "tokens"}` : "";
      const reauth = Boolean(summary.alerts?.staging_reauth);
      setBadge(shell.badges.settings, { count: 0, label: "", failed: reauth ? 1 : 0, failedLabel: "Google Drive media staging needs a new authorization" });
      shell.badges.settings.alert.textContent = reauth ? "Re-authorize" : "";
      shell.sub.staging.classList.toggle("needs-attention", reauth);
      const waiting = waitingCount(summary);
      shell.menuCount.textContent = waiting ? String(waiting) : "";
      shell.menuCount.classList.toggle("hidden", !waiting);
      shell.menuBtn.setAttribute("aria-label", waiting ? `Open menu (${waiting} waiting)` : "Open menu");
    }
    updateDocumentTitle();
    statsListeners.forEach((fn) => fn(summary, previous));
  } catch {
    /* transient: the next poll retries */
  }
}

function startPolling() {
  stopPolling();
  pollTimer = setInterval(() => { if (!document.hidden) refreshStats(); }, POLL_MS);
}

function stopPolling() {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = null;
}

document.addEventListener("visibilitychange", () => { if (!document.hidden && shell) refreshStats(); });

// ---------------------------------------------------------------------------- session
async function signOut() {
  try { await api.post("api/auth/logout"); } catch { /* the session may already be gone */ }
  state.me = null;
  showLogin();
}

function teardown() {
  stopPolling();
  current?.view.destroy?.();
  current = null;
  currentHash = null;
  shell = null;
  statsListeners.clear();
}

function showLogin(message = "") {
  teardown();
  document.title = "Sign in · AgentPostGate";
  const status = h("div", { class: "form-status", role: "status" }, message);
  const user = h("input", { class: "input", name: "username", autocomplete: "username", required: true, autocapitalize: "none", spellcheck: "false" });
  const pass = h("input", { class: "input", type: "password", name: "password", autocomplete: "current-password", required: true });
  const submit = h("button", { class: "btn primary", type: "submit" }, "Sign in");
  const form = h(
    "form",
    { novalidate: true },
    field({ label: "Username", control: user }),
    field({ label: "Password", control: pass }),
    submit,
    status,
  );
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    status.textContent = "";
    if (!user.value.trim() || !pass.value) {
      status.textContent = "Enter your username and password.";
      (user.value.trim() ? pass : user).focus();
      return;
    }
    await withBusy(submit, async () => {
      try {
        const res = await api.post("api/auth/login", { username: user.value.trim(), password: pass.value });
        setCsrf(res.csrf_token);
        state.me = res;
        // /me also returns the operator id (used by Settings › Operators).
        try { state.me = await api.get("api/auth/me"); setCsrf(state.me.csrf_token); } catch { /* keep the login answer */ }
        await start();
      } catch (err) {
        status.textContent = err.message;
        pass.select();
      }
    });
  });
  clear(
    root,
    h(
      "div",
      { class: "login-wrap" },
      h(
        "main",
        { class: "login" },
        h("div", { class: "brand" }, brandMark(), h("span", { class: "brand-name" }, "AgentPostGate")),
        h("div", {}, h("h1", {}, "Sign in"), h("p", { class: "muted" }, "Review what your agents want to post.")),
        form,
      ),
    ),
  );
  user.focus();
}

function showFatal(err) {
  teardown();
  clear(
    root,
    h(
      "div",
      { class: "login-wrap" },
      h("main", { class: "login" }, errorBlock("AgentPostGate could not start.", err.message, () => location.reload())),
    ),
  );
}

async function start() {
  try {
    state.meta = await api.get("api/admin/meta");
  } catch (err) {
    if (err.status === 401) return;
    showFatal(err);
    return;
  }
  renderShell();
  route();
  await refreshStats();
  startPolling();
}

async function boot() {
  onUnauthorized(() => {
    if (state.me) {
      state.me = null;
      showLogin("Your session ended. Sign in again.");
    }
  });
  try {
    const me = await api.get("api/auth/me");
    setCsrf(me.csrf_token);
    state.me = me;
  } catch (err) {
    if (err.status === 401) showLogin();
    else showFatal(err);
    return;
  }
  await start();
}

boot();
