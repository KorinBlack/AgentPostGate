from __future__ import annotations

from conftest import make_profile

from agentpostgate.models import Profile


def _act(client, agent, **body):
    return client.post("/api/v1/actions", json={"reason": "test"} | body, headers=agent.headers)


def _free_gap(ctx, profile_id):
    with ctx.session() as db:
        db.get(Profile, profile_id).last_write_at = None
        db.commit()


def test_direct_like_runs_on_the_worker(client, agent, ctx, ig):
    r = _act(client, agent, type="like", media_id="3000_99")
    assert r.status_code == 202, r.text
    action = r.json()
    assert action["status"] == "approved" and action["policy"] == "direct"
    ctx.worker.tick()
    done = client.get(f"/api/v1/actions/{action['id']}", headers=agent.headers).json()
    assert done["status"] == "done" and done["result"] == {"media_id": "3000_99", "like": True}
    assert "/api/v1/media/3000_99/like/" in ig.paths()
    assert client.get("/api/v1/profile", headers=agent.headers).json()["policies"]["like"]["used_today"] == 1


def test_one_write_per_gap(client, agent, ctx, ig):
    a = _act(client, agent, type="like", media_id="1_1").json()
    b = _act(client, agent, type="follow", user_id="55").json()
    ctx.worker.tick()
    ctx.worker.tick()
    states = [client.get(f"/api/v1/actions/{x['id']}", headers=agent.headers).json()["status"] for x in (a, b)]
    assert states == ["done", "approved"]
    _free_gap(ctx, agent.id)
    ctx.worker.tick()
    assert client.get(f"/api/v1/actions/{b['id']}", headers=agent.headers).json()["status"] == "done"


def test_comment_is_reviewed_edited_and_executed(client, admin, agent, ctx, ig):
    r = _act(client, agent, type="comment", media_id="3000_99", text="Bel setup, chum!")
    assert r.status_code == 202
    action = r.json()
    assert action["status"] == "pending" and action["policy"] == "review"
    detail = admin.get(f"/api/admin/actions/{action['id']}").json()
    assert detail["context"] == {"kind": "media", "author": "nova_test", "text": "Il mio post"}
    assert detail["target"]["media_code"] == "ABC123"
    queue = admin.get("/api/admin/actions").json()
    assert queue["total"] == 1 and queue["counts"]["pending"] == 1
    edited = admin.patch(f"/api/admin/actions/{action['id']}", json={"text": "Bel setup!"}).json()
    assert edited["text_edited"] is True and edited["text_original"] == "Bel setup, chum!"
    ctx.worker.tick()
    assert not any(p.endswith("/comment/") for p in ig.paths())  # still pending: nothing sent
    admin.post(f"/api/admin/actions/{action['id']}/approve", json={})
    ctx.worker.tick()
    done = client.get(f"/api/v1/actions/{action['id']}", headers=agent.headers).json()
    assert done["status"] == "done" and done["text"] == "Bel setup!"
    sent = next(r for r in ig.requests if r.url.path == "/api/v1/media/3000_99/comment/")
    assert ig.body(sent)["comment_text"] == "Bel setup!"


def test_reply_and_dm_show_what_they_answer(client, admin, agent):
    reply = _act(client, agent, type="reply", media_id="3000_99", comment_id="900", text="A 12 GB GPU.").json()
    ctx_reply = admin.get(f"/api/admin/actions/{reply['id']}").json()["context"]
    assert ctx_reply == {"kind": "comment", "author": "fan_1", "text": "Che GPU usi per i modelli locali?"}
    dm = _act(client, agent, type="dm", thread_id="t1", text="Scrivimi più tardi.").json()
    ctx_dm = admin.get(f"/api/admin/actions/{dm['id']}").json()["context"]
    assert ctx_dm["kind"] == "thread" and ctx_dm["text"] == "Ciao Nova, collab?"
    assert "context" not in dm  # the agent never gets the gate's context back


def test_reject_and_cancel(client, admin, agent, ctx, ig):
    a = _act(client, agent, type="comment", media_id="3000_99", text="uno").json()
    b = _act(client, agent, type="comment", media_id="3000_99", text="due").json()
    rejected = admin.post(f"/api/admin/actions/{a['id']}/reject", json={"comment": "Tono sbagliato."}).json()
    assert rejected["status"] == "rejected"
    assert client.get(f"/api/v1/actions/{a['id']}", headers=agent.headers).json()["decision_comment"] == \
        "Tono sbagliato."
    assert client.post(f"/api/v1/actions/{b['id']}/cancel", headers=agent.headers).json()["status"] == "cancelled"
    assert admin.post(f"/api/admin/actions/{b['id']}/approve", json={}).status_code == 409
    ctx.worker.tick()
    assert not any(p.endswith("/comment/") for p in ig.paths())


def test_validation_policies_and_caps(client, admin, agent):
    assert _act(client, agent, type="comment", media_id="1_1").status_code == 422  # no text
    assert _act(client, agent, type="follow").status_code == 422  # no user
    assert _act(client, agent, type="poke", user_id="1").status_code == 422
    payload = agent.payload | {"policies": {"follow": {"mode": "off", "daily_cap": 5},
                                            "like": {"mode": "direct", "daily_cap": 1}}}
    payload["instagram"] = payload["instagram"] | {"session": ""}  # keep the stored session
    assert admin.put(f"/api/admin/profiles/{agent.id}", json=payload).status_code == 200
    r = _act(client, agent, type="follow", user_id="55")
    assert r.status_code == 403 and r.json()["code"] == "action_disabled"
    assert _act(client, agent, type="like", media_id="1_1").status_code == 202
    capped = _act(client, agent, type="like", media_id="1_2")
    assert capped.status_code == 429 and capped.json()["code"] == "daily_cap"


def test_comments_are_deleted_only_under_own_posts(client, agent, ig):
    ig.media_owner = "424242"
    r = _act(client, agent, type="delete_comment", media_id="3000_424242", comment_id="901")
    assert r.status_code == 403 and r.json()["code"] == "not_own_media"
    ig.media_owner = "1234567"
    assert _act(client, agent, type="delete_comment", media_id="3000_1234567", comment_id="901").status_code == 202


def test_failed_action_can_be_retried(client, admin, agent, ctx, ig):
    action = _act(client, agent, type="like", media_id="1_1").json()
    ig.username = "someone_else"  # the session now belongs to another account
    ctx.ig.invalidate(agent.id)
    ctx.worker.tick()
    failed = admin.get(f"/api/admin/actions/{action['id']}").json()
    assert failed["status"] == "failed" and "someone_else" in failed["error"]
    assert not any(p.endswith("/like/") for p in ig.paths())
    ig.username = "nova_test"
    ctx.ig.invalidate(agent.id)
    _free_gap(ctx, agent.id)
    assert admin.post(f"/api/admin/actions/{action['id']}/retry").json()["status"] == "approved"
    ctx.worker.tick()
    assert admin.get(f"/api/admin/actions/{action['id']}").json()["status"] == "done"


def test_dry_run_sends_nothing(client, admin, ctx, ig):
    payload = {"name": "dry", "instagram": {"expected_username": "", "session": None, "dry_run": True}}
    profile = admin.post("/api/admin/profiles", json=payload).json()
    from conftest import make_agent

    key = make_agent(admin, "dry-bot", [profile["id"]]).key
    headers = {"Authorization": f"Bearer {key}"}
    action = client.post("/api/v1/actions", json={"type": "like", "media_id": "1_1", "reason": "x"},
                         headers=headers).json()
    ctx.worker.tick()
    done = client.get(f"/api/v1/actions/{action['id']}", headers=headers).json()
    assert done["status"] == "done" and done["result"] == {"dry_run": True}
    assert ig.requests == []


def test_profiles_do_not_see_each_other(client, admin, agent):
    other = make_profile(admin, name="other", expected="other_account")
    action = _act(client, agent, type="comment", media_id="3000_99", text="ciao").json()
    assert client.get(f"/api/v1/actions/{action['id']}", headers=other.headers).status_code == 404
    assert client.post(f"/api/v1/actions/{action['id']}/cancel", headers=other.headers).status_code == 404
