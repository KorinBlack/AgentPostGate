// Profiles: one per Instagram account. Session, device, policies and caps (shared by every agent of the
// profile), inbound filter, required disclosure, the agents with access and the notification mode (SPEC §10).
// API keys belong to agents (views/agents.js).
import { api, asList } from "../api.js";
import {
  clear, confirmDialog, errorBlock, field, h, icon, nextId, plural, relTime, skeleton, switchControl, toast,
  withBusy,
} from "../ui.js";
import { notificationEvents, shortEventLabel } from "./settings.js";

const FALLBACK_TYPES = ["like", "unlike", "follow", "unfollow", "comment", "reply", "dm", "delete_comment"];
const FALLBACK_POLICIES = {
  like: { mode: "direct", daily_cap: null },
  unlike: { mode: "direct", daily_cap: null },
  follow: { mode: "direct", daily_cap: null },
  unfollow: { mode: "direct", daily_cap: null },
  comment: { mode: "review", daily_cap: null },
  reply: { mode: "review", daily_cap: null },
  dm: { mode: "review", daily_cap: null },
  delete_comment: { mode: "review", daily_cap: null },
};
const ACTION_TEXT = {
  like: ["Like", "Like a post"],
  unlike: ["Unlike", "Remove a like"],
  follow: ["Follow", "Follow an account"],
  unfollow: ["Unfollow", "Stop following an account"],
  comment: ["Comment", "Comment on a post"],
  reply: ["Reply", "Reply to a comment"],
  dm: ["Direct message", "Send a message"],
  delete_comment: ["Delete comment", "Delete one of the account's comments"],
};
const MODES = [
  ["direct", "Direct"],
  ["review", "Review"],
  ["off", "Off"],
];
const INBOUND_DEFAULTS = {
  enabled: true,
  threshold: 0.6,
  classifier_mode: "off",
  classifier_url: "",
  classifier_model: "",
  classifier_key_set: false,
  classifier_timeout: 8,
  fail_closed: false,
};

function actionTypes(meta) {
  return Array.isArray(meta?.action_types) && meta.action_types.length ? meta.action_types : FALLBACK_TYPES;
}

function policiesFrom(meta, source) {
  const defaults = meta?.default_policies || FALLBACK_POLICIES;
  const out = {};
  for (const type of actionTypes(meta)) {
    const p = (source && source[type]) || defaults[type] || { mode: "review", daily_cap: null };
    out[type] = { mode: p.mode || "review", daily_cap: p.daily_cap == null ? "" : String(p.daily_cap) };
  }
  return out;
}

function blankModel(meta) {
  return {
    id: null,
    name: "",
    description: "",
    enabled: true,
    expected_username: "",
    session_set: false,
    session_input: "",
    session_clear: false,
    device_text: "",
    dry_run: true,
    policies: policiesFrom(meta, null),
    inbound: { ...INBOUND_DEFAULTS },
    key_input: "",
    key_clear: false,
    required_disclosure: "",
    auto_captions: true,
    account: null,
    usage_today: {},
    notify_mode: "add",
    saved_notify_mode: "add",
    agents: [],
    notifications: null,
  };
}

function modelFrom(meta, p) {
  const ig = p.instagram || {};
  const inbound = { ...INBOUND_DEFAULTS, ...(p.inbound || {}) };
  return {
    id: p.id,
    name: p.name || "",
    description: p.description || "",
    enabled: p.enabled !== false,
    expected_username: ig.expected_username || "",
    session_set: Boolean(ig.session_set),
    session_input: "",
    session_clear: false,
    device_text: ig.device ? JSON.stringify(ig.device, null, 2) : "",
    dry_run: Boolean(ig.dry_run),
    policies: policiesFrom(meta, p.policies),
    inbound: {
      ...inbound,
      classifier_url: inbound.classifier_url || "",
      classifier_model: inbound.classifier_model || "",
      classifier_timeout: inbound.classifier_timeout ?? 8,
      threshold: inbound.threshold ?? 0.6,
    },
    key_input: "",
    key_clear: false,
    required_disclosure: p.required_disclosure || "",
    auto_captions: p.auto_captions !== false,
    account: p.account || null,
    usage_today: p.usage_today || {},
    notify_mode: notifyModeOf(p),
    saved_notify_mode: notifyModeOf(p),
    agents: Array.isArray(p.agents) ? p.agents : [],
    notifications: p.notifications || null,
  };
}

function notifyModeOf(p) {
  return (p.notify_mode || p.notifications?.mode) === "replace" ? "replace" : "add";
}

function parseDevice(text) {
  if (!text.trim()) return { value: null, error: null };
  try {
    const value = JSON.parse(text);
    if (!value || typeof value !== "object" || Array.isArray(value)) return { value: null, error: "The device profile must be a JSON object ({ … })." };
    return { value, error: null };
  } catch (err) {
    return { value: null, error: `Not valid JSON: ${err.message}` };
  }
}

export function createProfiles(app, route) {
  const meta = app.state.meta || {};
  const s = { profiles: [], loading: true, error: null, id: route.id, model: null, dirty: false, testResult: null };

  const subline = h("p", { class: "subline" });
  const list = h("div", { class: "list", role: "list" });
  const listPane = h(
    "section",
    { class: "pane", "aria-label": "Profiles" },
    h(
      "div",
      { class: "pane-head" },
      h("div", { class: "title-row" }, h("h1", {}, "Profiles"), h("a", { class: "btn sm", href: "#/profiles/new" }, icon("plus"), "New profile")),
      subline,
    ),
    h("div", { class: "pane-scroll" }, list),
  );
  const editor = h("section", { class: "pane", "aria-label": "Profile editor" });
  const split = h("div", { class: "split narrow-list" }, listPane, editor);

  // ------------------------------------------------------------------ data
  async function loadProfiles() {
    try {
      s.profiles = asList(await api.get("api/admin/profiles"));
      s.error = null;
    } catch (err) {
      s.error = err;
    }
    s.loading = false;
    renderList();
  }

  function selectFromRoute() {
    split.classList.toggle("show-detail", Boolean(s.id));
    s.testResult = null;
    if (s.id === "new") {
      s.model = blankModel(meta);
    } else if (s.id) {
      const profile = s.profiles.find((p) => String(p.id) === s.id);
      s.model = profile ? modelFrom(meta, profile) : null;
    } else if (s.profiles.length && window.matchMedia("(min-width: 901px)").matches) {
      app.navigate(`#/profiles/${encodeURIComponent(s.profiles[0].id)}`, { replace: true });
      return;
    } else {
      s.model = null;
    }
    s.dirty = false;
    renderList();
    renderEditor();
  }

  // ------------------------------------------------------------------ list
  function renderList() {
    if (s.loading) {
      subline.textContent = "Loading…";
      clear(list, [1, 2, 3].map(() => h("div", { class: "row-skeleton" }, skeleton("50%", 14), skeleton("70%", 12))));
      return;
    }
    if (s.error) {
      subline.textContent = "";
      clear(list, h("div", { class: "inline-error" }, icon("alert"), "Couldn't load profiles. ", h("button", { class: "text-btn", type: "button", onClick: loadProfiles }, "Try again")));
      return;
    }
    const disabled = s.profiles.filter((p) => !p.enabled).length;
    subline.textContent = s.profiles.length ? `${plural(s.profiles.length, "profile")}${disabled ? ` · ${disabled} disabled` : ""}` : "No profiles yet";
    if (!s.profiles.length) {
      clear(list, h("p", { class: "empty-line" }, "Create one profile per Instagram account. Each gets its own session and policies; agents get access in Agents."));
      return;
    }
    clear(
      list,
      s.profiles.map((p) => {
        const agents = Array.isArray(p.agents) ? p.agents : null;
        const selected = String(p.id) === s.id;
        const ig = p.instagram || {};
        const info = [
          ig.expected_username ? `@${ig.expected_username}` : "No account",
          ig.dry_run ? "dry run" : null,
          agents ? (agents.length ? plural(agents.length, "agent") : "no agents") : null,
          notifyModeOf(p) === "replace" ? "own channels only" : null,
        ].filter(Boolean).join(" · ");
        return h(
          "a",
          { class: `entity-row${selected ? " selected" : ""}`, href: `#/profiles/${encodeURIComponent(p.id)}`, role: "listitem", "aria-current": selected ? "true" : null },
          h(
            "span",
            { class: "name" },
            h("span", {}, p.name),
            p.enabled ? null : h("span", { class: "pill" }, "Disabled"),
            p.account?.error ? h("span", { class: "pill error", title: p.account.error }, "Session error") : null,
            !ig.session_set ? h("span", { class: "pill pending" }, "No session") : null,
          ),
          h("span", { class: "meta" }, info),
        );
      }),
    );
  }

  // ------------------------------------------------------------------ editor
  function markDirty() {
    if (!s.dirty) {
      s.dirty = true;
      updateSaveBar();
    }
  }

  let saveStatus = null;
  let saveButton = null;
  function updateSaveBar() {
    if (!saveStatus) return;
    saveStatus.classList.toggle("dirty", s.dirty);
    clear(saveStatus, s.dirty ? [h("span", { class: "dot" }), "Unsaved changes"] : s.model?.id ? "All changes saved" : "New profile, not saved yet");
    if (saveButton) saveButton.disabled = !s.dirty && Boolean(s.model?.id);
  }

  function section(title, description, body) {
    return h(
      "section",
      { class: "form-section" },
      h("div", { class: "aside" }, h("h3", {}, title), description ? h("p", {}, description) : null),
      h("div", { class: "body" }, body),
    );
  }

  function renderEditor() {
    saveStatus = null;
    saveButton = null;
    if (s.loading) {
      clear(editor, h("div", { class: "page" }, h("div", { class: "page-inner" }, skeleton("30%", 24))));
      return;
    }
    if (s.error) {
      clear(editor, h("div", { class: "page" }, h("div", { class: "page-inner" }, errorBlock("Couldn't load profiles.", s.error.message, loadProfiles))));
      return;
    }
    const m = s.model;
    if (!m) {
      if (s.id) {
        clear(editor, h("div", { class: "page" }, h("div", { class: "page-inner" }, errorBlock("This profile does not exist.", "It may have been deleted.", null))));
        return;
      }
      clear(
        editor,
        h(
          "div",
          { class: "page" },
          h(
            "div",
            { class: "page-inner" },
            h("div", { class: "page-head" },            h("h2", {}, "Set up your first profile")),
            h("p", { class: "muted" }, "A profile connects one Instagram account. It holds the account's session and what agents may do on it on their own. Agents, with their API keys, are set up in Agents and enabled on the profiles they may use. They never see the session."),
            h("p", {}, h("a", { class: "btn primary", href: "#/profiles/new" }, icon("plus"), "Create a profile")),
          ),
        ),
      );
      return;
    }

    const page = h("div", { class: "page" });
    const inner = h("form", { class: "page-inner", novalidate: true });
    inner.addEventListener("submit", (e) => { e.preventDefault(); save(); });
    page.append(inner);

    const usage = Object.entries(m.usage_today || {}).filter(([, n]) => n).map(([t, n]) => `${n} ${(ACTION_TEXT[t]?.[0] || t).toLowerCase()}`).join(" · ");
    inner.append(
      h(
        "div",
        { class: "page-head" },
        h("div", { class: "title-row" }, h("a", { class: "btn ghost sm icon-only back-btn", href: "#/profiles", "aria-label": "Back to profiles" }, icon("back")), h("h2", {}, m.id ? m.name || "Untitled profile" : "New profile")),
        h("p", { class: "subline" }, m.id ? (usage ? `Today: ${usage}` : "No interactions today") : "Connect the Instagram account, then give agents access in Agents."),
      ),
    );

    // Profile
    const name = h("input", { class: "input", value: m.name, maxlength: "64", required: true, autocomplete: "off", placeholder: "travel-account" });
    name.addEventListener("input", () => { m.name = name.value; markDirty(); });
    const description = h("textarea", { class: "textarea", rows: "2", maxlength: "2000", placeholder: "What this account posts about" });
    description.value = m.description;
    description.addEventListener("input", () => { m.description = description.value; markDirty(); });
    inner.append(
      section("Profile", "Name the account. The name appears in the review queues and in notifications, and agents with several profiles choose this one by its name.", [
        field({ label: "Name", control: name, help: m.id && m.agents.length ? "Agents pick the profile by this name (X-APG-Profile header): tell them if you rename it." : null }),
        field({ label: "Description", control: description }),
        switchControl({ label: "Accept requests", description: "When off, every agent's requests for this profile are refused.", checked: m.enabled, onChange: (v) => { m.enabled = v; markDirty(); } }),
      ]),
    );

    inner.append(section("Instagram account", "The session stays on the server, encrypted. Agents never see it.", instagramBody(m)));
    inner.append(section("Policies", "What agents may do on their own on this account. Direct actions run within the daily cap; review actions wait in Interactions; off refuses them. Caps are shared by all the agents of the profile.", [policiesBody(m)]));
    inner.append(section("Inbound filter", "Scans comments, messages, bios and captions for prompt injection before agents read them. Held texts go to Quarantine.", inboundBody(m)));

    const disclosure = h("input", { class: "input", value: m.required_disclosure, maxlength: "200", autocomplete: "off", placeholder: "#AIgenerated" });
    disclosure.addEventListener("input", () => { m.required_disclosure = disclosure.value; markDirty(); });
    inner.append(
      section("Disclosure", "Text every caption must contain, for example a label saying the content is made with AI.", [
        field({ label: "Required text", control: disclosure, help: "Posts without it are refused on submit. Leave empty to require nothing." }),
      ]),
    );
    inner.append(
      section("Accessibility", "Alt texts are written per post. Captions for reels can be generated by Instagram.", [
        switchControl({
          label: "Auto captions on reels",
          description: "Instagram transcribes the speech of each reel into captions viewers can turn on, as the app does by default. Each post can override it, for example when the video already has captions burned in.",
          checked: m.auto_captions,
          onChange: (v) => { m.auto_captions = v; markDirty(); },
        }),
      ]),
    );

    if (m.id) {
      inner.append(
        section(
          "Agents with access",
          "Agents enabled on this profile can do everything the agent API offers on it, within these policies and daily caps, which they share.",
          agentsBody(m),
        ),
      );
    }
    inner.append(section("Notifications", "Where this profile's events are announced. Channels themselves are set up in Settings › Notifications.", notificationsBody(m)));

    if (m.id) {
      const del = h("button", { class: "btn danger", type: "button" }, icon("trash"), "Delete profile");
      del.addEventListener("click", () => removeProfile(del));
      const zone = section("Delete profile", "Agents lose access to it and its pending posts and interactions are cancelled. History is kept.", [h("div", {}, del)]);
      zone.classList.add("danger-zone");
      inner.append(zone);
    }

    saveStatus = h("span", { class: "status", role: "status" });
    saveButton = h("button", { class: "btn primary", type: "button" }, m.id ? "Save changes" : "Create profile");
    saveButton.addEventListener("click", () => save());
    const discard = h("button", { class: "btn", type: "button" }, m.id ? "Discard" : "Cancel");
    discard.addEventListener("click", () => {
      if (!m.id) {
        s.dirty = false;
        app.navigate("#/profiles");
        return;
      }
      selectFromRoute();
    });
    clear(editor, page, h("div", { class: "save-bar" }, saveStatus, discard, saveButton));
    updateSaveBar();
    if (!m.id) queueMicrotask(() => name.focus());
  }

  // ------------------------------------------------------------------ instagram
  function instagramBody(m) {
    const user = h("input", { class: "input", value: m.expected_username, maxlength: "30", autocomplete: "off", autocapitalize: "none", spellcheck: "false", placeholder: "username" });
    user.addEventListener("input", () => { m.expected_username = user.value.trim().replace(/^@/, ""); s.testResult = null; markDirty(); renderAccount(); });
    const userField = h(
      "div",
      { class: "field" },
      h("label", { for: "ig-user" }, "Expected username"),
      h("div", { class: "input-group addon" }, h("span", { class: "addon-text", "aria-hidden": "true" }, "@"), user),
      h("div", { class: "help", id: "ig-user-help" }, "The gate refuses to work if the session belongs to a different account."),
    );
    user.id = "ig-user";
    user.setAttribute("aria-describedby", "ig-user-help");

    // Session (write-only)
    const sessionInput = h("input", { class: "input mono", type: "password", id: "ig-session", autocomplete: "new-password", spellcheck: "false", "aria-describedby": "ig-session-help" });
    sessionInput.value = m.session_input;
    const sessionState = h("span", { class: "pill" });
    const sessionClear = h("button", { class: "text-btn danger", type: "button" });
    const renderSession = () => {
      let label = m.session_set ? "Stored" : "Not set";
      let cls = m.session_set ? "pill ok" : "pill pending";
      if (m.session_clear) { label = "Will be cleared"; cls = "pill error"; }
      else if (m.session_input) { label = m.session_set ? "Will be replaced" : "Will be stored"; cls = "pill sending"; }
      sessionState.className = cls;
      sessionState.textContent = label;
      sessionInput.disabled = m.session_clear;
      sessionInput.placeholder = m.session_clear ? "Cleared on save" : m.session_set ? "Stored. Paste a new session to replace it." : "Paste the session";
      sessionClear.classList.toggle("hidden", !m.session_set);
      sessionClear.textContent = m.session_clear ? "Keep the stored session" : "Clear stored session";
    };
    sessionInput.addEventListener("input", () => { m.session_input = sessionInput.value; s.testResult = null; markDirty(); renderSession(); });
    sessionClear.addEventListener("click", () => {
      m.session_clear = !m.session_clear;
      if (m.session_clear) { m.session_input = ""; sessionInput.value = ""; }
      s.testResult = null;
      markDirty();
      renderSession();
    });
    renderSession();
    const sessionField = h(
      "div",
      { class: "field" },
      h("div", { class: "label-row" }, h("label", { for: "ig-session" }, "Session"), sessionState, h("span", { class: "spacer" }), sessionClear),
      sessionInput,
      h("div", { class: "help", id: "ig-session-help" }, "The logged-in session exported for this account. Stored encrypted and never shown again."),
    );

    // Device profile (optional JSON)
    const deviceArea = h("textarea", { class: "textarea code", id: "ig-device", rows: "6", spellcheck: "false", "aria-describedby": "ig-device-help ig-device-error" });
    deviceArea.value = m.device_text;
    const defaults = meta.device_defaults && typeof meta.device_defaults === "object" ? meta.device_defaults : null;
    deviceArea.placeholder = defaults ? `Empty: the built-in defaults are used\n${JSON.stringify(defaults, null, 2)}` : "Empty: the built-in defaults are used";
    const deviceError = h("div", { class: "error-text", id: "ig-device-error", role: "status" });
    const checkDevice = () => {
      const { error } = parseDevice(m.device_text);
      deviceError.textContent = error || "";
      if (error) deviceArea.setAttribute("aria-invalid", "true");
      else deviceArea.removeAttribute("aria-invalid");
    };
    deviceArea.addEventListener("input", () => { m.device_text = deviceArea.value; markDirty(); checkDevice(); });
    const fillDefaults = defaults ? h("button", { class: "text-btn", type: "button" }, "Start from the defaults") : null;
    fillDefaults?.addEventListener("click", () => {
      deviceArea.value = JSON.stringify(defaults, null, 2);
      m.device_text = deviceArea.value;
      markDirty();
      checkDevice();
      deviceArea.focus();
    });
    const useDefaults = h("button", { class: "text-btn", type: "button" }, "Use the built-in defaults");
    useDefaults.addEventListener("click", () => { deviceArea.value = ""; m.device_text = ""; markDirty(); checkDevice(); });
    checkDevice();
    const deviceField = h(
      "div",
      { class: "field" },
      h("div", { class: "label-row" }, h("label", { for: "ig-device" }, "Device profile", h("span", { class: "muted" }, " (optional)")), h("span", { class: "spacer" }), fillDefaults, useDefaults),
      deviceArea,
      h("div", { class: "help", id: "ig-device-help" }, "The phone and app version the account appears to use. Keep it stable once the account is in use."),
      deviceError,
    );

    const dryRun = switchControl({
      label: "Dry run",
      description: "Writes are simulated: nothing is published, liked or sent, and actions are recorded as done. Reads still use the account.",
      checked: m.dry_run,
      onChange: (v) => { m.dry_run = v; markDirty(); },
    });

    // Account status + test
    const accountBox = h("div", { class: "section" });
    function renderAccount() {
      const a = m.account;
      let status;
      if (!m.id) status = h("span", { class: "muted small" }, "Save the profile to test the session.");
      else if (!a) status = h("span", { class: "muted small" }, "Not checked yet.");
      else if (a.error) status = h("span", { class: "result-line error" }, icon("alert"), `Last check failed${a.checked_at ? ` ${relTime(a.checked_at)}` : ""}: ${a.error}`);
      else {
        const mismatch = a.username && m.expected_username && a.username.toLowerCase() !== m.expected_username.toLowerCase();
        status = h(
          "span",
          { class: `result-line ${mismatch ? "error" : "ok"}` },
          icon(mismatch ? "alert" : "check"),
          `Connected as @${a.username || "?"}${a.pk ? ` (${a.pk})` : ""}${a.checked_at ? ` · checked ${relTime(a.checked_at)}` : ""}${mismatch ? ` · expected @${m.expected_username}` : ""}`,
        );
      }
      const testBtn = h("button", { class: "btn", type: "button", disabled: !m.id }, "Test connection");
      testBtn.addEventListener("click", () =>
        withBusy(testBtn, async () => {
          if (s.dirty) {
            s.testResult = { ok: false, message: "Save your changes first: the test uses the saved session." };
          } else {
            try {
              const res = await api.post(`api/admin/profiles/${encodeURIComponent(m.id)}/test`);
              s.testResult = { ok: Boolean(res?.ok), message: res?.message || (res?.ok ? "Session works." : "The session check failed.") };
              if (res?.account) {
                m.account = res.account;
                const profile = s.profiles.find((p) => String(p.id) === String(m.id));
                if (profile) profile.account = res.account;
                renderList();
              }
            } catch (err) {
              s.testResult = { ok: false, message: err.message };
            }
          }
          renderAccount();
        }),
      );
      clear(
        accountBox,
        h("div", { class: "label-row" }, h("span", { class: "field-label" }, "Account status")),
        status,
        h(
          "div",
          { class: "title-row" },
          testBtn,
          s.testResult
            ? h("span", { class: `result-line ${s.testResult.ok ? "ok" : "error"}`, role: "status" }, icon(s.testResult.ok ? "check" : "alert"), s.testResult.message)
            : h("span", { class: "muted small" }, m.id ? "Logs in with the saved session and checks the username. Nothing is posted." : ""),
        ),
      );
    }
    renderAccount();

    return [userField, sessionField, deviceField, dryRun, accountBox];
  }

  // ------------------------------------------------------------------ policies
  function policiesBody(m) {
    const rows = actionTypes(meta).map((type) => {
      const p = m.policies[type] || (m.policies[type] = { mode: "review", daily_cap: "" });
      const [label, desc] = ACTION_TEXT[type] || [type.replace(/_/g, " "), ""];
      const modeId = nextId("mode");
      const select = h("select", { class: "select sm", id: modeId, "aria-label": `${label}: mode` }, MODES.map(([value, text]) => h("option", { value }, text)));
      select.value = p.mode;
      const cap = h("input", { class: "input sm num", type: "number", min: "0", max: "100000", step: "1", inputmode: "numeric", placeholder: "No cap", "aria-label": `${label}: daily cap` });
      cap.value = p.daily_cap;
      const used = Number(m.usage_today?.[type] || 0);
      const usageCell = h("td", { class: "num usage-cell" });
      const renderUsage = () => {
        const capN = p.daily_cap === "" ? null : Number(p.daily_cap);
        const bar = h("span", { class: "usage-bar", "aria-hidden": "true" });
        const fill = h("span", { class: "usage-fill" });
        const ratio = capN ? Math.min(1, used / capN) : 0;
        fill.style.width = `${Math.round(ratio * 100)}%`;
        bar.classList.toggle("full", Boolean(capN) && used >= capN);
        bar.append(fill);
        clear(usageCell, h("span", {}, capN != null ? `${used} / ${capN}` : String(used)), capN ? bar : null);
      };
      const sync = () => {
        cap.disabled = p.mode === "off";
        select.className = `select sm mode-${p.mode}`;
      };
      select.addEventListener("change", () => { p.mode = select.value; sync(); markDirty(); });
      cap.addEventListener("input", () => {
        p.daily_cap = cap.value.trim();
        const bad = p.daily_cap !== "" && !/^\d+$/.test(p.daily_cap);
        if (bad) cap.setAttribute("aria-invalid", "true");
        else cap.removeAttribute("aria-invalid");
        renderUsage();
        markDirty();
      });
      sync();
      renderUsage();
      return h(
        "tr",
        {},
        h("td", {}, h("label", { for: modeId, class: "name" }, label), desc ? h("div", { class: "muted small" }, desc) : null),
        h("td", {}, select),
        h("td", {}, cap),
        usageCell,
      );
    });
    return h(
      "div",
      { class: "table-wrap" },
      h(
        "table",
        { class: "table policies" },
        h("thead", {}, h("tr", {}, h("th", {}, "Action"), h("th", {}, "Mode"), h("th", {}, "Daily cap"), h("th", { class: "num" }, "Today"))),
        h("tbody", {}, rows),
      ),
      h("p", { class: "muted small" }, "Caps count every executed action of that type in the account's day, reviewed or direct. Leave a cap empty for no limit."),
    );
  }

  // ------------------------------------------------------------------ inbound filter
  function inboundBody(m) {
    const inb = m.inbound;
    const threshold = h("input", { class: "range", type: "range", id: "inb-threshold", min: "0", max: "1", step: "0.05", "aria-describedby": "inb-threshold-help" });
    threshold.value = String(inb.threshold);
    const out = h("output", { class: "range-value num", for: "inb-threshold" }, Number(inb.threshold).toFixed(2));
    threshold.addEventListener("input", () => {
      inb.threshold = Number(threshold.value);
      out.textContent = inb.threshold.toFixed(2);
      markDirty();
    });

    const mode = h(
      "select",
      { class: "select" },
      h("option", { value: "off" }, "Off: heuristics only"),
      h("option", { value: "suspicious" }, "Suspicious texts (heuristic score ≥ 0.25)"),
      h("option", { value: "all" }, "Every text"),
    );
    mode.value = inb.classifier_mode || "off";
    const url = h("input", { class: "input", type: "url", value: inb.classifier_url, placeholder: "http://10.0.0.5:8080/v1", autocomplete: "off", spellcheck: "false" });
    url.addEventListener("input", () => { inb.classifier_url = url.value.trim(); markDirty(); });
    const model = h("input", { class: "input", value: inb.classifier_model, placeholder: "llama-guard-3-8b", autocomplete: "off", spellcheck: "false" });
    model.addEventListener("input", () => { inb.classifier_model = model.value.trim(); markDirty(); });
    const timeout = h("input", { class: "input num", type: "number", min: "1", max: "120", step: "1", value: String(inb.classifier_timeout ?? 8) });
    timeout.addEventListener("input", () => { inb.classifier_timeout = timeout.value; markDirty(); });

    const key = h("input", { class: "input", type: "password", id: "inb-key", autocomplete: "new-password", spellcheck: "false" });
    key.value = m.key_input;
    const keyState = h("span", { class: "pill" });
    const keyClear = h("button", { class: "text-btn danger", type: "button" });
    const renderKey = () => {
      let label = inb.classifier_key_set ? "Stored" : "Not set";
      let cls = inb.classifier_key_set ? "pill ok" : "pill";
      if (m.key_clear) { label = "Will be cleared"; cls = "pill error"; }
      else if (m.key_input) { label = inb.classifier_key_set ? "Will be replaced" : "Will be stored"; cls = "pill sending"; }
      keyState.className = cls;
      keyState.textContent = label;
      key.placeholder = m.key_clear ? "Cleared on save" : inb.classifier_key_set ? "Stored. Type a new key to replace it." : "Optional";
      keyClear.classList.toggle("hidden", !inb.classifier_key_set);
      keyClear.textContent = m.key_clear ? "Keep the stored key" : "Clear";
      key.disabled = m.key_clear || mode.value === "off";
    };
    key.addEventListener("input", () => { m.key_input = key.value; markDirty(); renderKey(); });
    keyClear.addEventListener("click", () => {
      m.key_clear = !m.key_clear;
      if (m.key_clear) { m.key_input = ""; key.value = ""; }
      markDirty();
      renderKey();
    });

    const failClosedWrap = h("div");
    const classifierFields = h("div", { class: "form-grid" });
    const renderClassifier = () => {
      const off = mode.value === "off";
      url.disabled = off;
      model.disabled = off;
      timeout.disabled = off;
      clear(
        failClosedWrap,
        switchControl({
          label: "Fail closed",
          description: "If the classifier can't be reached, hold texts the heuristics find suspicious instead of letting the heuristic verdict stand.",
          checked: inb.fail_closed,
          disabled: off,
          onChange: (v) => { inb.fail_closed = v; markDirty(); },
        }),
      );
      classifierFields.classList.toggle("dimmed", off);
      renderKey();
    };
    mode.addEventListener("change", () => { inb.classifier_mode = mode.value; markDirty(); renderClassifier(); });
    clear(
      classifierFields,
      h("div", { class: "span-2" }, field({ label: "Classifier URL", control: url, help: "OpenAI-compatible base URL." })),
      field({ label: "Model", control: model }),
      field({ label: "Timeout (seconds)", control: timeout }),
      h(
        "div",
        { class: "field span-2" },
        h("div", { class: "label-row" }, h("label", { for: "inb-key" }, "API key"), keyState, h("span", { class: "spacer" }), keyClear),
        key,
        h("div", { class: "help" }, "Optional. Stored encrypted and never shown again."),
      ),
    );
    renderClassifier();

    return [
      switchControl({ label: "Scan inbound text", description: "When off, third-party text reaches the agent unfiltered.", checked: inb.enabled, onChange: (v) => { inb.enabled = v; markDirty(); } }),
      h(
        "div",
        { class: "field" },
        h("label", { for: "inb-threshold" }, "Hold threshold"),
        h("div", { class: "range-row" }, threshold, out),
        h("div", { class: "help", id: "inb-threshold-help" }, "Texts scoring at or above this are held. Lower is stricter; 0.60 is the default."),
      ),
      field({ label: "Classifier", control: mode, help: "A language model double-checks texts. Heuristics always run." }),
      classifierFields,
      failClosedWrap,
    ];
  }

  // ------------------------------------------------------------------ agents with access
  function agentsBody(m) {
    const agents = [...m.agents].sort((a, b) => String(a.name).localeCompare(String(b.name)));
    const chips = agents.length
      ? h(
          "div",
          { class: "chips agent-chips" },
          agents.map((a) =>
            h(
              "a",
              {
                class: `chip link-chip${a.enabled === false ? " off" : ""}`,
                href: `#/agents/${encodeURIComponent(a.id)}`,
                title: a.enabled === false ? `${a.name} is disabled: its API keys are refused` : `Open agent ${a.name}`,
              },
              icon("bot", "sm"),
              h("span", {}, a.name),
              a.enabled === false ? h("span", { class: "chip-note" }, "disabled") : null,
            ),
          ),
        )
      : h("div", { class: "empty-box" }, "No agent can work on this profile yet. Enable one in Agents.");
    return [
      chips,
      h(
        "div",
        { class: "link-row" },
        h("a", { href: "#/agents" }, icon("bot", "sm"), "Manage in Agents"),
        agents.length > 1 ? h("span", { class: "muted small" }, "Agents with several profiles choose this one with the X-APG-Profile header.") : null,
      ),
    ];
  }

  // ------------------------------------------------------------------ notifications
  function notificationsBody(m) {
    const groupName = nextId("notify-mode");
    const radio = (value, label, desc) => {
      const input = h("input", { type: "radio", name: groupName, value, checked: m.notify_mode === value });
      input.addEventListener("change", () => {
        if (!input.checked) return;
        m.notify_mode = value;
        markDirty();
        renderStatus();
      });
      return h("label", { class: "check" }, input, h("span", {}, label, h("span", { class: "check-desc" }, desc)));
    };
    const group = h(
      "div",
      { class: "radio-group", role: "radiogroup", "aria-label": "Notification mode" },
      radio("add", "In addition to the global channels", "This profile's events go to the global channels and to the channels set up only for it."),
      radio("replace", "Replace the global channels", "This profile's events go only to its own channels. The global channels stay silent for it."),
    );
    const status = h("div", { class: "section", "aria-live": "polite" });
    function renderStatus() {
      if (!m.id) {
        clear(status, h("p", { class: "muted small" }, "Once the profile is saved you can add channels just for it."));
        return;
      }
      const n = m.notifications;
      const addLink = h("a", { class: "btn sm", href: `#/settings/notifications/new?profile=${encodeURIComponent(m.id)}` }, icon("plus"), "Add a channel for this profile");
      if (!n) {
        clear(status, h("div", { class: "link-row" }, addLink, h("a", { href: "#/settings/notifications" }, "Notification settings")));
        return;
      }
      const replace = m.notify_mode === "replace";
      const globalCount = Number(n.global_channels) || 0;
      const own = Array.isArray(n.profile_channels) ? n.profile_channels : [];
      const kv = h("dl", { class: "kv notify-kv" });
      kv.append(
        h("dt", {}, "Global"),
        h(
          "dd",
          {},
          h("a", { href: "#/settings/notifications" }, plural(globalCount, "global channel")),
          globalCount ? (replace ? h("span", { class: "muted" }, " · silent for this profile") : h("span", { class: "muted" }, " · also notify this profile")) : null,
        ),
        h("dt", {}, "Own"),
        h(
          "dd",
          {},
          own.length
            ? h(
                "ul",
                { class: "plain-list" },
                own.map((c) =>
                  h(
                    "li",
                    {},
                    h("a", { href: `#/settings/notifications/${encodeURIComponent(c.id)}` }, c.name),
                    h("span", { class: "muted small" }, ` · ${(c.events || []).length ? (c.events || []).map((e) => shortEventLabel(e, meta)).join(", ") : "no events"}`),
                  ),
                ),
              )
            : h("span", { class: "muted" }, "No channel just for this profile"),
        ),
      );
      const uncovered = replace ? uncoveredEvents(m, own) : [];
      const labels = Object.fromEntries(notificationEvents(meta).map((e) => [e.type, e.label]));
      clear(
        status,
        kv,
        uncovered.length
          ? h(
              "div",
              { class: "notice notice-block", role: "alert" },
              icon("warning"),
              h(
                "div",
                {},
                h("div", {}, h("strong", {}, "These events will not be notified for this profile"), m.notify_mode !== m.saved_notify_mode ? " once you save" : "", ":"),
                h("ul", { class: "plain-list" }, uncovered.map((e) => h("li", {}, labels[e] || e, h("span", { class: "mono small" }, ` ${e}`)))),
                h("div", { class: "small" }, "Add them to one of its own channels, or switch back to “In addition to the global channels”."),
              ),
            )
          : null,
        h("div", { class: "link-row" }, addLink),
      );
    }
    renderStatus();
    return [group, status];
  }

  /** Events nobody hears about for this profile in replace mode. The server computes them for the saved mode (in
   *  add mode the global channels count too); while "replace" is picked but not saved, use the profile channels only. */
  function uncoveredEvents(m, own) {
    const server = Array.isArray(m.notifications?.uncovered_events) ? m.notifications.uncovered_events : [];
    if (m.saved_notify_mode === "replace") return server;
    const covered = new Set(own.flatMap((c) => c.events || []));
    return notificationEvents(meta).map((e) => e.type).filter((t) => !covered.has(t));
  }

  async function removeProfile(button) {
    const m = s.model;
    const ok = await confirmDialog({
      title: `Delete “${m.name}”?`,
      message: "Every agent loses access to it at once and its pending posts and interactions are cancelled. History stays in the queues.",
      confirmLabel: "Delete profile",
      danger: true,
    });
    if (!ok) return;
    await withBusy(button, async () => {
      try {
        await api.del(`api/admin/profiles/${encodeURIComponent(m.id)}`);
        s.dirty = false;
        s.profiles = s.profiles.filter((p) => String(p.id) !== String(m.id));
        toast(`Profile “${m.name}” deleted.`);
        app.refreshStats();
        app.navigate("#/profiles");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  // ------------------------------------------------------------------ save
  function buildPayload(m) {
    const device = parseDevice(m.device_text);
    if (device.error) return { error: device.error, focus: "ig-device" };
    const policies = {};
    for (const [type, p] of Object.entries(m.policies)) {
      if (p.daily_cap !== "" && !/^\d+$/.test(String(p.daily_cap))) return { error: `The daily cap for “${ACTION_TEXT[type]?.[0] || type}” must be a whole number.` };
      policies[type] = { mode: p.mode, daily_cap: p.daily_cap === "" ? null : Number(p.daily_cap) };
    }
    const inb = m.inbound;
    const timeout = Number(inb.classifier_timeout);
    if (inb.classifier_mode !== "off") {
      if (!/^https?:\/\/\S+$/i.test(inb.classifier_url || "")) return { error: "Set the classifier URL (http:// or https://), or turn the classifier off." };
      if (!Number.isFinite(timeout) || timeout < 1 || timeout > 120) return { error: "The classifier timeout must be between 1 and 120 seconds." };
    }
    return {
      payload: {
        name: m.name.trim(),
        description: m.description,
        enabled: m.enabled,
        instagram: {
          expected_username: m.expected_username.trim().replace(/^@/, ""),
          session: m.session_clear ? null : m.session_input || "",
          device: device.value,
          dry_run: m.dry_run,
        },
        policies,
        inbound: {
          enabled: inb.enabled,
          threshold: Number(inb.threshold),
          classifier_mode: inb.classifier_mode,
          classifier_url: inb.classifier_url || "",
          classifier_model: inb.classifier_model || "",
          classifier_api_key: m.key_clear ? null : m.key_input || "",
          classifier_timeout: Number.isFinite(timeout) && timeout > 0 ? timeout : 8,
          fail_closed: inb.fail_closed,
        },
        required_disclosure: m.required_disclosure.trim(),
        notify_mode: m.notify_mode,
        auto_captions: m.auto_captions,
      },
    };
  }

  async function save() {
    const m = s.model;
    if (!m || !saveButton) return;
    if (!m.name.trim()) {
      toast("Give the profile a name.", "error");
      return;
    }
    const built = buildPayload(m);
    if (built.error) {
      toast(built.error, "error");
      if (built.focus) document.getElementById(built.focus)?.focus();
      return;
    }
    await withBusy(saveButton, async () => {
      try {
        const saved = m.id ? await api.put(`api/admin/profiles/${encodeURIComponent(m.id)}`, built.payload) : await api.post("api/admin/profiles", built.payload);
        const index = s.profiles.findIndex((p) => String(p.id) === String(saved.id));
        if (index >= 0) s.profiles[index] = saved;
        else s.profiles = [...s.profiles, saved].sort((a, b) => a.name.localeCompare(b.name));
        s.dirty = false;
        toast(m.id ? "Profile saved." : "Profile created. Test the session, then enable an agent on it in Agents.");
        if (!m.id) {
          app.navigate(`#/profiles/${encodeURIComponent(saved.id)}`, { replace: true });
        } else {
          s.model = modelFrom(meta, saved);
          s.testResult = null;
          renderList();
          renderEditor();
        }
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  app.setTitle("Profiles");
  renderList();
  renderEditor();
  loadProfiles().then(selectFromRoute);

  return {
    el: split,
    update(r) {
      s.id = r.id;
      if (!s.loading) selectFromRoute();
    },
    canLeave: () => !s.dirty,
    destroy() {},
  };
}
