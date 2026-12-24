from __future__ import annotations

import json

from conftest import make_agent, make_profile, submit_post

MILO = "milo_test"


def _milo(admin):
    """A second profile (no agent of its own yet)."""
    payload = {"name": "milo", "instagram": {"expected_username": MILO, "session": None, "dry_run": True}}
    r = admin.post("/api/admin/profiles", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


def test_agent_on_two_profiles_must_choose(client, admin, agent):
    milo = _milo(admin)
    atlas = make_agent(admin, "atlas", [agent.id, milo["id"]])
    r = client.get("/api/v1/profile", headers=atlas.headers)
    assert r.status_code == 400 and r.json()["code"] == "profile_required" and "milo" in r.json()["detail"]
    own = client.get("/api/v1/profile", headers=atlas.headers | {"X-APG-Profile": "milo"}).json()
    assert own["name"] == "milo" and own["agent"] == {"name": "atlas"}
    names = [p["name"] for p in client.get("/api/v1/profiles", headers=atlas.headers).json()]
    assert sorted(names) == ["milo", "nova"]
    # the single-profile agent needs no header
    assert client.get("/api/v1/profile", headers=agent.headers).json()["name"] == "nova"


def test_profiles_an_agent_is_not_enabled_on_are_forbidden(client, admin, agent):
    milo = _milo(admin)
    make_agent(admin, "atlas", [agent.id, milo["id"]])
    for name in ("milo", "nobody"):
        r = client.get("/api/v1/profile", headers=agent.headers | {"X-APG-Profile": name})
        assert r.status_code == 403 and r.json()["code"] == "profile_forbidden"


def test_milo_only_for_atlas_nova_shared(client, admin, agent):
    milo = _milo(admin)
    atlas = make_agent(admin, "atlas", [agent.id, milo["id"]])
    on_milo = submit_post(client, type("A", (), {"headers": atlas.headers | {"X-APG-Profile": "milo"}}),
                          caption="Ciao da Milo").json()
    on_nova = submit_post(client, type("A", (), {"headers": atlas.headers | {"X-APG-Profile": "nova"}})).json()
    by_nova = submit_post(client, agent).json()
    assert on_milo["profile"]["name"] == "milo" and on_milo["agent"]["name"] == "atlas"
    # Nova sees the nova profile's posts (also Atlas's there), never Milo's
    seen = {p["id"] for p in client.get("/api/v1/posts", headers=agent.headers).json()["items"]}
    assert seen == {on_nova["id"], by_nova["id"]}
    assert client.get(f"/api/v1/posts/{on_milo['id']}", headers=agent.headers).status_code == 404
    assert client.post(f"/api/v1/posts/{on_milo['id']}/cancel", headers=agent.headers).status_code == 404
    # Atlas's list covers both profiles unless she narrows it
    all_atlas = {p["id"] for p in client.get("/api/v1/posts", headers=atlas.headers).json()["items"]}
    assert all_atlas == {on_milo["id"], on_nova["id"], by_nova["id"]}
    narrowed = client.get("/api/v1/posts", headers=atlas.headers | {"X-APG-Profile": "milo"}).json()["items"]
    assert [p["id"] for p in narrowed] == [on_milo["id"]]
    # item endpoints work across her profiles without the header
    assert client.get(f"/api/v1/posts/{on_milo['id']}", headers=atlas.headers).status_code == 200


def test_attribution_in_dashboard_and_history(client, admin, agent):
    atlas = make_agent(admin, "atlas", [agent.id])
    post = submit_post(client, type("A", (), {"headers": atlas.headers})).json()
    detail = admin.get(f"/api/admin/posts/{post['id']}").json()
    assert detail["agent"]["name"] == "atlas"
    assert detail["events"][0]["actor"] == "agent:atlas@nova"
    row = admin.get("/api/admin/posts").json()["items"][0]
    assert row["agent"]["name"] == "atlas"
    action = client.post("/api/v1/actions", headers=atlas.headers,
                         json={"type": "comment", "media_id": "3000_99", "text": "ciao", "reason": "r"}).json()
    assert admin.get(f"/api/admin/actions/{action['id']}").json()["agent"]["name"] == "atlas"


def test_caps_are_shared_by_the_agents_of_a_profile(client, admin, agent):
    atlas = make_agent(admin, "atlas", [agent.id])
    payload = agent.payload | {"policies": {"like": {"mode": "direct", "daily_cap": 1}}}
    payload["instagram"] = payload["instagram"] | {"session": ""}
    assert admin.put(f"/api/admin/profiles/{agent.id}", json=payload).status_code == 200
    body = {"type": "like", "media_id": "1_1", "reason": "r"}
    assert client.post("/api/v1/actions", headers=atlas.headers, json=body).status_code == 202
    r = client.post("/api/v1/actions", headers=agent.headers, json=body | {"media_id": "1_2"})
    assert r.status_code == 429 and r.json()["code"] == "daily_cap"


def test_disabled_agent_revoked_key_and_deleted_agent(client, admin, agent):
    atlas = make_agent(admin, "atlas", [agent.id])
    post = submit_post(client, type("A", (), {"headers": atlas.headers})).json()
    view = admin.get(f"/api/admin/agents/{atlas.id}").json()
    assert view["profiles"] == [{"id": agent.id, "name": "nova"}] and len(view["api_keys"]) == 1
    admin.put(f"/api/admin/agents/{atlas.id}", json={"name": "atlas", "enabled": False, "profile_ids": [agent.id]})
    r = client.get("/api/v1/profile", headers=atlas.headers)
    assert r.status_code == 403 and r.json()["code"] == "agent_disabled"
    admin.put(f"/api/admin/agents/{atlas.id}", json={"name": "atlas", "enabled": True, "profile_ids": [agent.id]})
    key_id = view["api_keys"][0]["id"]
    admin.delete(f"/api/admin/agents/{atlas.id}/keys/{key_id}")
    assert client.get("/api/v1/profile", headers=atlas.headers).status_code == 401
    assert admin.delete(f"/api/admin/agents/{atlas.id}").json() == {"ok": True}
    assert admin.get(f"/api/admin/posts/{post['id']}").json()["agent"] == {"id": None, "name": "atlas"}
    prof = admin.get(f"/api/admin/profiles/{agent.id}").json()
    assert [a["name"] for a in prof["agents"]] == ["nova"]


def test_removing_a_profile_from_an_agent_cuts_access(client, admin, agent):
    milo = _milo(admin)
    atlas = make_agent(admin, "atlas", [agent.id, milo["id"]])
    admin.put(f"/api/admin/agents/{atlas.id}", json={"name": "atlas", "profile_ids": [milo["id"]]})
    r = client.get("/api/v1/profile", headers=atlas.headers | {"X-APG-Profile": "nova"})
    assert r.status_code == 403
    assert client.get("/api/v1/profile", headers=atlas.headers).json()["name"] == "milo"


def test_agent_validation(admin, agent):
    assert admin.post("/api/admin/agents", json={"name": "Bad Name"}).status_code == 422
    assert admin.post("/api/admin/agents", json={"name": "nova"}).status_code == 409
    assert admin.post("/api/admin/agents", json={"name": "ok", "profile_ids": [999]}).status_code == 422
    assert admin.post("/api/admin/profiles/1/keys", json={"label": "x"}).status_code in (404, 405)


def _channel(admin, name, profile_ids=(), events=("post.created",)):
    r = admin.post("/api/admin/channels", json={"name": name, "type": "webhook",
                                                "config": {"url": f"https://hooks.example.com/{name}"},
                                                "events": list(events), "profile_ids": list(profile_ids)})
    assert r.status_code == 201, r.text
    return r.json()


def _hosts_hit(hooks):
    return sorted(r.url.path for r in hooks.requests)


def test_profile_channels_add_to_or_replace_the_global_ones(client, admin, agent, hooks):
    _channel(admin, "global")
    _channel(admin, "nova-only", [agent.id])
    submit_post(client, agent)
    assert _hosts_hit(hooks) == ["/global", "/nova-only"]  # add (default)
    hooks.requests.clear()
    payload = agent.payload | {"notify_mode": "replace"}
    payload["instagram"] = payload["instagram"] | {"session": ""}
    assert admin.put(f"/api/admin/profiles/{agent.id}", json=payload).status_code == 200
    submit_post(client, agent)
    assert _hosts_hit(hooks) == ["/nova-only"]
    # another profile in add mode still uses the global channel only
    other = make_profile(admin, name="other", expected="other_account")
    hooks.requests.clear()
    submit_post(client, other)
    assert _hosts_hit(hooks) == ["/global"]


def test_replace_mode_reports_uncovered_events(admin, agent):
    _channel(admin, "global", events=("post.created", "post.failed"))
    _channel(admin, "nova-only", [agent.id], events=("post.created",))
    view = admin.get(f"/api/admin/profiles/{agent.id}").json()
    assert view["notify_mode"] == "add" and "post.failed" not in view["notifications"]["uncovered_events"]
    payload = agent.payload | {"notify_mode": "replace"}
    payload["instagram"] = payload["instagram"] | {"session": ""}
    view = admin.put(f"/api/admin/profiles/{agent.id}", json=payload).json()
    notif = view["notifications"]
    assert notif["mode"] == "replace" and notif["global_channels"] == 1
    assert [c["name"] for c in notif["profile_channels"]] == ["nova-only"]
    assert "post.failed" in notif["uncovered_events"] and "post.created" not in notif["uncovered_events"]


def test_webhook_payload_names_the_agent(client, admin, agent, hooks):
    atlas = make_agent(admin, "atlas", [agent.id])
    _channel(admin, "global")
    submit_post(client, type("A", (), {"headers": atlas.headers}))
    payload = json.loads(hooks.requests[0].content)
    assert payload["request"]["from"] == "atlas" and payload["request"]["profile"] == "nova"
