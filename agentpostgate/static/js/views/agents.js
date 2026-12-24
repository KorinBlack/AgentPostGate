// Agents: AI agents with their own API keys, enabled on one or more profiles (SPEC section 10). On each of its
// profiles an agent can do everything the agent API offers, within the profile's policies and daily caps.
import { api, asList } from "../api.js";
import {
  clear, confirmDialog, copyText, errorBlock, field, fromNow, fullTime, h, icon, openDialog, plural, relTime,
  skeleton, switchControl, toast, withBusy,
} from "../ui.js";

const NAME_RE = /^[a-z0-9][a-z0-9_-]{0,63}$/;
const MAX_CHIPS = 4;
const enc = encodeURIComponent;

const activeKeys = (a) => (a.api_keys || []).filter((k) => !k.revoked_at);
const byName = (a, b) => String(a.name || "").localeCompare(String(b.name || ""));

function nameError(name) {
  if (!name) return "Give the agent a name.";
  if (!NAME_RE.test(name)) return "Use up to 64 lowercase letters, digits, dashes (-) or underscores (_), starting with a letter or a digit.";
  return null;
}

function blankModel() {
  return { id: null, name: "", description: "", enabled: true, profileIds: [], profiles: [], api_keys: [], last_seen_at: null, created_at: null };
}

function modelFrom(a) {
  return {
    id: a.id,
    name: a.name || "",
    description: a.description || "",
    enabled: a.enabled !== false,
    profileIds: (a.profiles || []).map((p) => p.id),
    profiles: a.profiles || [], // as saved: the key dialog explains X-APG-Profile from these
    api_keys: a.api_keys || [],
    last_seen_at: a.last_seen_at || null,
    created_at: a.created_at || null,
  };
}

/** Base URL the agent talks to (the dashboard's own address, sub-path included). */
function gateUrl() {
  return `${location.origin}${location.pathname.replace(/\/[^/]*$/, "")}`;
}

function seenText(iso) {
  return iso ? `Last seen ${fromNow(iso)}` : "Never seen";
}

export function createAgents(app, route) {
  const s = {
    agents: [],
    profiles: [],
    profilesError: null,
    loading: true,
    error: null,
    id: route.id,
    model: null,
    dirty: false,
  };

  const subline = h("p", { class: "subline" });
  const list = h("div", { class: "list", role: "list" });
  const listPane = h(
    "section",
    { class: "pane", "aria-label": "Agents" },
    h(
      "div",
      { class: "pane-head" },
      h("div", { class: "title-row" }, h("h1", {}, "Agents"), h("a", { class: "btn sm", href: "#/agents/new" }, icon("plus"), "New agent")),
      subline,
    ),
    h("div", { class: "pane-scroll" }, list),
  );
  const editor = h("section", { class: "pane", "aria-label": "Agent editor" });
  const split = h("div", { class: "split narrow-list" }, listPane, editor);

  // ------------------------------------------------------------------ data
  async function loadAll() {
    const [agents, profiles] = await Promise.allSettled([api.get("api/admin/agents"), api.get("api/admin/profiles")]);
    if (agents.status === "fulfilled") {
      s.agents = asList(agents.value).sort(byName);
      s.error = null;
    } else {
      s.error = agents.reason;
    }
    if (profiles.status === "fulfilled") {
      s.profiles = asList(profiles.value).sort(byName);
      s.profilesError = null;
    } else {
      s.profilesError = profiles.reason;
    }
    s.loading = false;
    renderList();
  }

  async function reloadProfiles() {
    try {
      s.profiles = asList(await api.get("api/admin/profiles")).sort(byName);
      s.profilesError = null;
    } catch (err) {
      s.profilesError = err;
    }
    renderEditor();
  }

  const findAgent = (id) => s.agents.find((a) => String(a.id) === String(id));

  function storeAgent(saved) {
    const index = s.agents.findIndex((a) => String(a.id) === String(saved.id));
    if (index >= 0) s.agents[index] = saved;
    else s.agents = [...s.agents, saved].sort(byName);
  }

  function selectFromRoute() {
    split.classList.toggle("show-detail", Boolean(s.id));
    if (s.id === "new") {
      s.model = blankModel();
    } else if (s.id) {
      const agent = findAgent(s.id);
      s.model = agent ? modelFrom(agent) : null;
      // a list that leaves out the keys: read the agent itself
      if (agent && !Array.isArray(agent.api_keys)) loadAgent(agent.id);
    } else if (s.agents.length && window.matchMedia("(min-width: 901px)").matches) {
      app.navigate(`#/agents/${enc(s.agents[0].id)}`, { replace: true });
      return;
    } else {
      s.model = null;
    }
    s.dirty = false;
    renderList();
    renderEditor();
  }

  async function loadAgent(id) {
    try {
      const fresh = await api.get(`api/admin/agents/${enc(id)}`);
      storeAgent({ ...fresh, api_keys: fresh.api_keys || [] });
      if (s.model && String(s.model.id) === String(id) && !s.dirty) {
        s.model = modelFrom(findAgent(id));
        renderEditor();
      }
      renderList();
    } catch {
      /* the list data stays on screen */
    }
  }

  // ------------------------------------------------------------------ list
  function profileChips(profiles) {
    const shown = profiles.slice(0, MAX_CHIPS);
    const rest = profiles.length - shown.length;
    return h(
      "span",
      { class: "chips" },
      shown.map((p) => h("span", { class: "chip" }, p.name)),
      rest > 0 ? h("span", { class: "chip more", title: profiles.slice(MAX_CHIPS).map((p) => p.name).join(", ") }, `+${rest}`) : null,
    );
  }

  function renderList() {
    if (s.loading) {
      subline.textContent = "Loading…";
      clear(list, [1, 2, 3].map(() => h("div", { class: "row-skeleton" }, skeleton("50%", 14), skeleton("70%", 12))));
      return;
    }
    if (s.error) {
      subline.textContent = "";
      clear(list, h("div", { class: "inline-error" }, icon("alert"), "Couldn't load agents. ", h("button", { class: "text-btn", type: "button", onClick: () => loadAll().then(selectFromRoute) }, "Try again")));
      return;
    }
    const disabled = s.agents.filter((a) => a.enabled === false).length;
    subline.textContent = s.agents.length ? `${plural(s.agents.length, "agent")}${disabled ? ` · ${disabled} disabled` : ""}` : "No agents yet";
    if (!s.agents.length) {
      clear(list, h("p", { class: "empty-line" }, "Create one agent per AI that posts. Each gets its own API keys and the profiles it may work on."));
      return;
    }
    clear(
      list,
      s.agents.map((a) => {
        const selected = String(a.id) === s.id;
        const profiles = a.profiles || [];
        const keys = Array.isArray(a.api_keys) ? activeKeys(a).length : null;
        const info = [keys == null ? null : keys ? plural(keys, "active key") : "No active key", seenText(a.last_seen_at)].filter(Boolean).join(" · ");
        const noKey = keys === 0 && a.enabled !== false;
        return h(
          "a",
          { class: `entity-row${selected ? " selected" : ""}`, href: `#/agents/${enc(a.id)}`, role: "listitem", "aria-current": selected ? "true" : null },
          h(
            "span",
            { class: "name" },
            h("span", {}, a.name),
            a.enabled === false ? h("span", { class: "pill" }, "Disabled") : null,
          ),
          profiles.length ? profileChips(profiles) : h("span", { class: "meta" }, "No profiles: can't act yet"),
          h("span", { class: `meta${noKey ? " warn-text" : ""}`, title: noKey ? "Create a key so the agent can connect" : a.last_seen_at ? fullTime(a.last_seen_at) : null }, info),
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
    clear(saveStatus, s.dirty ? [h("span", { class: "dot" }), "Unsaved changes"] : s.model?.id ? "All changes saved" : "New agent, not saved yet");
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

  const pagePlain = (...children) => h("div", { class: "page" }, h("div", { class: "page-inner" }, ...children));

  function renderEditor() {
    saveStatus = null;
    saveButton = null;
    if (s.loading) {
      clear(editor, pagePlain(skeleton("30%", 24)));
      return;
    }
    if (s.error) {
      clear(editor, pagePlain(errorBlock("Couldn't load agents.", s.error.message, () => loadAll().then(selectFromRoute))));
      return;
    }
    const m = s.model;
    if (!m) {
      if (s.id) {
        clear(editor, pagePlain(h("a", { class: "btn ghost sm icon-only back-btn", href: "#/agents", "aria-label": "Back to agents" }, icon("back")), errorBlock("This agent does not exist.", "It may have been deleted.", null)));
        return;
      }
      clear(
        editor,
        pagePlain(
          h("div", { class: "page-head" }, h("h2", {}, "Set up your first agent")),
          h("p", { class: "muted" }, "An agent is one AI that posts and interacts through the gate. It gets its own API keys and the profiles (Instagram accounts) it may work on. It never sees the Instagram sessions."),
          h("p", {}, h("a", { class: "btn primary", href: "#/agents/new" }, icon("plus"), "Create an agent")),
        ),
      );
      return;
    }

    const page = h("div", { class: "page" });
    const inner = h("form", { class: "page-inner", novalidate: true });
    inner.addEventListener("submit", (e) => { e.preventDefault(); save(); });
    page.append(inner);

    inner.append(
      h(
        "div",
        { class: "page-head" },
        h(
          "div",
          { class: "title-row" },
          h("a", { class: "btn ghost sm icon-only back-btn", href: "#/agents", "aria-label": "Back to agents" }, icon("back")),
          h("h2", {}, m.id ? m.name || "Untitled agent" : "New agent"),
          m.id && !m.enabled ? h("span", { class: "pill" }, "Disabled") : null,
        ),
        h(
          "p",
          { class: "subline", title: m.last_seen_at ? fullTime(m.last_seen_at) : null },
          m.id ? `${seenText(m.last_seen_at)}${m.created_at ? ` · created ${fullTime(m.created_at)}` : ""}` : "Name the agent and choose its profiles, then save to create its API key.",
        ),
      ),
    );

    // Agent
    const name = h("input", { class: "input mono", value: m.name, maxlength: "64", required: true, autocomplete: "off", autocapitalize: "none", spellcheck: "false", placeholder: "atlas", id: "agent-name", "aria-describedby": "agent-name-help agent-name-error" });
    const nameErr = h("div", { class: "error-text", id: "agent-name-error", role: "status" });
    let touched = Boolean(m.id);
    const checkName = () => {
      const err = touched ? nameError(m.name) : null;
      nameErr.textContent = err || "";
      if (err) name.setAttribute("aria-invalid", "true");
      else name.removeAttribute("aria-invalid");
    };
    name.addEventListener("input", () => { m.name = name.value.trim(); markDirty(); checkName(); });
    name.addEventListener("blur", () => { touched = true; checkName(); });
    const description = h("textarea", { class: "textarea", rows: "2", maxlength: "2000", placeholder: "What this agent does, where it runs" });
    description.value = m.description;
    description.addEventListener("input", () => { m.description = description.value; markDirty(); });
    inner.append(
      section("Agent", "The name appears on every post, interaction and change the agent submits, and in the history.", [
        h(
          "div",
          { class: "field" },
          h("label", { for: "agent-name" }, "Name"),
          name,
          h("div", { class: "help", id: "agent-name-help" }, "Lowercase letters, digits, dashes and underscores, for example atlas or travel-bot."),
          nameErr,
        ),
        field({ label: "Description", control: description }),
        switchControl({ label: "Accept requests", description: "When off, the agent's API keys are refused on every profile.", checked: m.enabled, onChange: (v) => { m.enabled = v; markDirty(); } }),
      ]),
    );
    checkName();

    inner.append(
      section(
        "Profiles",
        "The Instagram accounts this agent may work on. On each one it can do everything the agent API offers, within the profile's policies and daily caps, which are shared by all the agents of that profile.",
        [profilesBody(m)],
      ),
    );

    if (m.id) inner.append(section("API keys", "The agent authenticates every request with one of these keys. A new key is shown once.", [keysBody(m)]));

    if (m.id) {
      const del = h("button", { class: "btn danger", type: "button" }, icon("trash"), "Delete agent");
      del.addEventListener("click", () => removeAgent(del));
      const zone = section("Delete agent", "Its API keys are revoked at once. Posts, interactions and changes it submitted stay and keep its name.", [h("div", {}, del)]);
      zone.classList.add("danger-zone");
      inner.append(zone);
    }

    saveStatus = h("span", { class: "status", role: "status" });
    saveButton = h("button", { class: "btn primary", type: "button" }, m.id ? "Save changes" : "Create agent");
    saveButton.addEventListener("click", () => save());
    const discard = h("button", { class: "btn", type: "button" }, m.id ? "Discard" : "Cancel");
    discard.addEventListener("click", () => {
      if (!m.id) {
        s.dirty = false;
        app.navigate("#/agents");
        return;
      }
      selectFromRoute();
    });
    clear(editor, page, h("div", { class: "save-bar" }, saveStatus, discard, saveButton));
    updateSaveBar();
    if (!m.id) queueMicrotask(() => name.focus());
  }

  // ------------------------------------------------------------------ profiles
  function profilesBody(m) {
    const wrap = h("div", { class: "section" });
    if (s.profilesError) {
      wrap.append(h("div", { class: "inline-error" }, icon("alert"), "Couldn't load profiles. ", h("button", { class: "text-btn", type: "button", onClick: reloadProfiles }, "Try again")));
      return wrap;
    }
    if (!s.profiles.length) {
      wrap.append(h("div", { class: "empty-box" }, "No profiles yet. A profile connects one Instagram account. ", h("a", { href: "#/profiles/new" }, "Create a profile")));
      return wrap;
    }
    const hint = h("div", { "aria-live": "polite" });
    const renderHint = () => {
      const n = m.profileIds.length;
      if (!n) {
        clear(hint, h("div", { class: "notice" }, icon("warning"), h("span", {}, "No profile selected: the agent's requests are refused until you enable it on at least one.")));
      } else if (n === 1) {
        clear(hint, h("p", { class: "muted small" }, "With one profile the agent needs no profile header: every request goes to it."));
      } else {
        clear(
          hint,
          h(
            "p",
            { class: "muted small" },
            "With several profiles the agent picks one per request with the header ",
            h("code", {}, "X-APG-Profile"),
            " (CLI ",
            h("code", {}, "--profile"),
            ", MCP ",
            h("code", {}, "profile"),
            " argument). ",
            h("code", {}, "APG_PROFILE"),
            " sets a default. Its post and interaction lists cover all its profiles unless the header narrows them.",
          ),
        );
      }
    };
    const boxes = s.profiles.map((p) => {
      const box = h("input", { type: "checkbox", checked: m.profileIds.some((id) => String(id) === String(p.id)) });
      box.addEventListener("change", () => {
        m.profileIds = box.checked ? [...m.profileIds.filter((id) => String(id) !== String(p.id)), p.id] : m.profileIds.filter((id) => String(id) !== String(p.id));
        markDirty();
        renderHint();
      });
      const ig = p.instagram || {};
      const desc = [
        ig.expected_username ? `@${ig.expected_username}` : "No account",
        ig.dry_run ? "dry run" : null,
        p.enabled === false ? "disabled: refuses every agent" : null,
      ].filter(Boolean).join(" · ");
      return h("label", { class: "check" }, box, h("span", {}, p.name, h("span", { class: "check-desc" }, desc)));
    });
    renderHint();
    wrap.append(h("div", { role: "group", "aria-label": "Profiles this agent may use" }, boxes), hint);
    return wrap;
  }

  // ------------------------------------------------------------------ API keys
  function keysBody(m) {
    const wrap = h("div", { class: "section" });
    const label = h("input", { class: "input", placeholder: "Where the key is used, e.g. production host", maxlength: "100", "aria-label": "Key label", autocomplete: "off" });
    const create = h("button", { class: "btn", type: "button" }, icon("key"), "Create key");
    create.addEventListener("click", () =>
      withBusy(create, async () => {
        try {
          const res = await api.post(`api/admin/agents/${enc(m.id)}/keys`, { label: label.value.trim() });
          label.value = "";
          if (res?.api_key) m.api_keys = [...m.api_keys, res.api_key];
          syncKeys(m);
          renderKeys();
          renderList();
          showNewKey(res?.key || "", m);
        } catch (err) {
          toast(err.message, "error");
        }
      }),
    );
    label.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); create.click(); } });
    const tableWrap = h("div", { class: "table-wrap" });
    const renderKeys = () => {
      if (!m.api_keys.length) {
        clear(tableWrap, h("div", { class: "empty-box" }, "No keys yet. Create one and give it to the agent."));
        return;
      }
      clear(
        tableWrap,
        h(
          "table",
          { class: "table" },
          h("thead", {}, h("tr", {}, h("th", {}, "Label"), h("th", {}, "Key"), h("th", {}, "Last used"), h("th", { class: "actions" }, h("span", { class: "sr-only" }, "Actions")))),
          h(
            "tbody",
            {},
            m.api_keys.map((k) => {
              const revoke = k.revoked_at ? h("span", { class: "pill", title: `Revoked ${fullTime(k.revoked_at)}` }, "Revoked") : h("button", { class: "text-btn danger", type: "button" }, "Revoke");
              if (!k.revoked_at) revoke.addEventListener("click", () => revokeKey(m, k, renderKeys));
              return h(
                "tr",
                { class: k.revoked_at ? "dimmed" : null },
                h("td", {}, k.label || h("span", { class: "muted" }, "Unlabelled"), h("div", { class: "muted small" }, `Created ${fullTime(k.created_at)}`)),
                h("td", {}, h("span", { class: "mono" }, k.hint || "")),
                h("td", { class: "muted", title: k.last_used_at ? fullTime(k.last_used_at) : "" }, k.last_used_at ? relTime(k.last_used_at) : "Never"),
                h("td", { class: "actions" }, revoke),
              );
            }),
          ),
        ),
      );
    };
    renderKeys();
    wrap.append(tableWrap, h("div", { class: "input-group" }, label, create));
    return wrap;
  }

  /** Keep the list entry in step with the editor's keys (the list shows the active count). */
  function syncKeys(m) {
    const agent = findAgent(m.id);
    if (agent) agent.api_keys = m.api_keys;
  }

  function showNewKey(key, m) {
    const env = `APG_URL=${gateUrl()}\nAPG_API_KEY=${key}`;
    const profiles = m.profiles || [];
    const copyEnv = h("button", { class: "btn", type: "button" }, icon("copy"), "Copy environment variables");
    copyEnv.addEventListener("click", () => copyText(env, "Environment variables copied"));
    const copyKey = h("button", { class: "btn ghost", type: "button" }, "Copy the key only");
    copyKey.addEventListener("click", () => copyText(key, "API key copied"));
    let profileNote;
    if (profiles.length > 1) {
      profileNote = h(
        "p",
        { class: "small" },
        `${m.name} can use ${profiles.length} profiles (${profiles.map((p) => p.name).join(", ")}). It picks one per request with the header `,
        h("code", {}, "X-APG-Profile"),
        " (CLI ",
        h("code", {}, "--profile"),
        ", MCP ",
        h("code", {}, "profile"),
        " argument). Add ",
        h("code", {}, `APG_PROFILE=${profiles[0].name}`),
        " to set a default.",
      );
    } else if (profiles.length === 1) {
      profileNote = h("p", { class: "small" }, `Requests go to ${profiles[0].name}, the agent's only profile.`);
    } else {
      profileNote = h("div", { class: "notice" }, icon("warning"), h("span", {}, "This agent has no profile yet: enable it on one before it can work."));
    }
    openDialog({
      title: "Copy the new API key",
      body: h(
        "div",
        { class: "key-reveal" },
        h("p", {}, "This is the only time the key is shown. Only a hash is stored, so a lost key has to be replaced."),
        h("pre", { class: "key-value env-block", "aria-label": "Environment variables for the agent" }, env),
        profileNote,
        h("div", { class: "title-row wrap" }, copyEnv, copyKey),
      ),
      actions: [{ label: "Done", value: true, kind: "primary" }],
    });
  }

  async function revokeKey(m, key, rerender) {
    const ok = await confirmDialog({
      title: `Revoke “${key.label || key.hint}”?`,
      message: `Requests made by ${m.name} with this key are refused from now on. This can't be undone.`,
      confirmLabel: "Revoke key",
      danger: true,
    });
    if (!ok) return;
    try {
      const res = await api.del(`api/admin/agents/${enc(m.id)}/keys/${enc(key.id)}`);
      if (res && Array.isArray(res.api_keys)) {
        m.api_keys = res.api_keys; // the server answered with the whole agent
      } else {
        const updated = res && String(res.id) === String(key.id) ? res : { ...key, revoked_at: key.revoked_at || new Date().toISOString() };
        m.api_keys = m.api_keys.map((k) => (String(k.id) === String(key.id) ? updated : k));
      }
      syncKeys(m);
      rerender();
      renderList();
      toast("Key revoked.");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function removeAgent(button) {
    const m = s.model;
    const keys = activeKeys(m).length;
    const ok = await confirmDialog({
      title: `Delete “${m.name}”?`,
      message: h(
        "div",
        { class: "section" },
        h("p", {}, `${keys ? `Its ${plural(keys, "API key")} ${keys === 1 ? "is" : "are"} revoked` : "It loses access"} at once and it can no longer work on any profile.`),
        h("p", {}, "Posts, interactions and changes it submitted stay in the queues and keep its name in their history."),
      ),
      confirmLabel: "Delete agent",
      danger: true,
    });
    if (!ok) return;
    await withBusy(button, async () => {
      try {
        await api.del(`api/admin/agents/${enc(m.id)}`);
        s.dirty = false;
        s.agents = s.agents.filter((a) => String(a.id) !== String(m.id));
        toast(`Agent “${m.name}” deleted.`);
        app.navigate("#/agents");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  // ------------------------------------------------------------------ save
  async function save() {
    const m = s.model;
    if (!m || !saveButton) return;
    const err = nameError(m.name);
    if (err) {
      toast(err, "error");
      const input = document.getElementById("agent-name");
      if (input) {
        input.setAttribute("aria-invalid", "true");
        const out = document.getElementById("agent-name-error");
        if (out) out.textContent = err;
        input.focus();
      }
      return;
    }
    // ids of profiles that were deleted meanwhile are dropped (when the profile list is known)
    const known = new Set(s.profiles.map((p) => String(p.id)));
    const profileIds = s.profilesError ? m.profileIds : m.profileIds.filter((id) => known.has(String(id)));
    const payload = { name: m.name, description: m.description, enabled: m.enabled, profile_ids: profileIds.map((id) => Number(id)) };
    await withBusy(saveButton, async () => {
      try {
        const saved = m.id ? await api.put(`api/admin/agents/${enc(m.id)}`, payload) : await api.post("api/admin/agents", payload);
        if (!Array.isArray(saved.api_keys)) saved.api_keys = m.api_keys;
        storeAgent(saved);
        s.dirty = false;
        if (!m.id) {
          toast("Agent created. Now create an API key for it.");
          app.navigate(`#/agents/${enc(saved.id)}`, { replace: true });
        } else {
          toast("Agent saved.");
          s.model = modelFrom(saved);
          renderList();
          renderEditor();
        }
      } catch (e) {
        toast(e.message, "error");
      }
    });
  }

  app.setTitle("Agents");
  renderList();
  renderEditor();
  loadAll().then(selectFromRoute);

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
