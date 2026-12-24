from __future__ import annotations

import json

from conftest import CAPTION, make_profile, submit_post

from agentpostgate.models import Profile


def _free_gap(ctx, profile_id):
    with ctx.session() as db:
        db.get(Profile, profile_id).last_write_at = None
        db.commit()


def _published(admin, client, agent, ctx, **meta):
    post = submit_post(client, agent, **meta).json()
    admin.post(f"/api/admin/posts/{post['id']}/approve", json={})
    ctx.worker.tick()
    _free_gap(ctx, agent.id)
    detail = admin.get(f"/api/admin/posts/{post['id']}").json()
    assert detail["status"] == "published" and detail["visibility"] == "live", detail
    return detail


def _run(ctx, agent):
    ctx.worker.tick()
    _free_gap(ctx, agent.id)


def _detail(admin, post_id):
    return admin.get(f"/api/admin/posts/{post_id}").json()


def test_operator_edits_caption_of_a_live_post(admin, client, agent, ctx, ig):
    post = _published(admin, client, agent, ctx)
    new = CAPTION.replace("La GPU è tua.", "La GPU è tua (refuso corretto).")
    r = admin.post(f"/api/admin/posts/{post['id']}/changes", json={"type": "edit_caption", "text": new})
    assert r.status_code == 201, r.text
    [change] = r.json()["changes"]
    assert change["status"] == "approved" and change["origin"] == "operator"
    assert change["current_caption"] == CAPTION
    _run(ctx, agent)
    detail = _detail(admin, post["id"])
    assert detail["caption"] == new and detail["changes"][0]["status"] == "done"
    sent = next(r for r in ig.requests if r.url.path.endswith("/edit_media/"))
    assert sent.url.path == "/api/v1/media/4000_1234567/edit_media/" and ig.body(sent)["caption_text"] == new
    assert client.get(f"/api/v1/posts/{post['id']}", headers=agent.headers).json()["caption"] == new


def test_caption_rules_still_apply(admin, client, agent, ctx):
    post = _published(admin, client, agent, ctx)
    r = admin.post(f"/api/admin/posts/{post['id']}/changes", json={"type": "edit_caption", "text": "senza"})
    assert r.status_code == 422 and r.json()["code"] == "missing_disclosure"
    r = admin.post(f"/api/admin/posts/{post['id']}/changes", json={"type": "edit_caption", "text": CAPTION})
    assert r.json()["code"] == "unchanged"


def test_archive_unarchive_and_delete(admin, client, agent, ctx, ig):
    post = _published(admin, client, agent, ctx)
    pid = post["id"]
    assert admin.post(f"/api/admin/posts/{pid}/changes", json={"type": "unarchive"}).status_code == 409
    admin.post(f"/api/admin/posts/{pid}/changes", json={"type": "archive"})
    _run(ctx, agent)
    assert _detail(admin, pid)["visibility"] == "archived"
    assert "/api/v1/media/4000_1234567/only_me/" in ig.paths()
    admin.post(f"/api/admin/posts/{pid}/changes", json={"type": "unarchive"})
    _run(ctx, agent)
    assert _detail(admin, pid)["visibility"] == "live"
    r = admin.post(f"/api/admin/posts/{pid}/changes", json={"type": "delete"})
    assert r.status_code == 422 and r.json()["code"] == "confirmation_required"
    admin.post(f"/api/admin/posts/{pid}/changes", json={"type": "delete", "confirm": "delete"})
    _run(ctx, agent)
    detail = _detail(admin, pid)
    assert detail["visibility"] == "deleted"
    deleted = next(r for r in ig.requests if r.url.path.endswith("/delete/"))
    assert deleted.url.params["media_type"] == "CAROUSEL"
    r = admin.post(f"/api/admin/posts/{pid}/changes", json={"type": "archive"})
    assert r.status_code == 409 and r.json()["code"] == "deleted"


def test_pinned_correction_comment(admin, client, agent, ctx, ig):
    post = _published(admin, client, agent, ctx)
    admin.post(f"/api/admin/posts/{post['id']}/changes",
               json={"type": "pin_comment", "text": "Errata: nella slide 3 i GB sono 12, non 16."})
    _run(ctx, agent)
    change = _detail(admin, post["id"])["changes"][0]
    assert change["status"] == "done" and change["result"] == {"comment_id": "777", "pinned": True}
    assert "/api/v1/media/4000_1234567/pin_comment/777/" in ig.paths()


def test_agent_proposal_is_reviewed_edited_and_applied(admin, client, agent, ctx, ig, hooks):
    admin.post("/api/admin/channels", json={"name": "h", "type": "webhook",
                                            "config": {"url": "https://hooks.example.com/c"},
                                            "events": ["post_change.created"]})
    post = _published(admin, client, agent, ctx)
    proposal = CAPTION.replace("La GPU è tua.", "La GPU è tua. (grazie @fan_1 per la correzione)")
    r = client.post(f"/api/v1/posts/{post['id']}/changes", headers=agent.headers,
                    json={"type": "edit_caption", "text": proposal, "reason": "fan_1 ha segnalato un errore"})
    assert r.status_code == 202, r.text
    change = r.json()["changes"][0]
    assert change["status"] == "pending" and change["origin"] == "agent"
    assert json.loads(hooks.requests[-1].content)["event"] == "post_change.created"
    _run(ctx, agent)
    assert not any(p.endswith("/edit_media/") for p in ig.paths())  # nothing before approval
    summary = admin.get("/api/admin/summary").json()
    assert summary["post_changes"]["pending"] == 1
    queue = admin.get("/api/admin/post-changes").json()
    assert queue["total"] == 1 and queue["items"][0]["post"]["id"] == post["id"]
    final = proposal.replace("(grazie @fan_1 per la correzione)", "(grazie a chi l'ha segnalato)")
    edited = admin.patch(f"/api/admin/post-changes/{change['id']}", json={"text": final}).json()
    assert edited["changes"][0]["text_edited"] is True
    admin.post(f"/api/admin/post-changes/{change['id']}/approve", json={})
    _run(ctx, agent)
    sent = next(r for r in ig.requests if r.url.path.endswith("/edit_media/"))
    assert ig.body(sent)["caption_text"] == final


def test_agent_delete_needs_confirmation_and_can_be_rejected(admin, client, agent, ctx, ig):
    post = _published(admin, client, agent, ctx)
    r = client.post(f"/api/v1/posts/{post['id']}/changes", headers=agent.headers,
                    json={"type": "delete", "reason": "Errore grave nel video"})
    change = r.json()["changes"][0]
    assert admin.post(f"/api/admin/post-changes/{change['id']}/approve", json={}).status_code == 422
    from agentpostgate.utils import iso, utcnow

    before = iso(utcnow())
    admin.post(f"/api/admin/post-changes/{change['id']}/reject", json={"comment": "Basta una errata."})
    changed = client.get("/api/v1/posts", params={"updated_since": before}, headers=agent.headers).json()
    assert [p["id"] for p in changed["items"]] == [post["id"]]  # the decision bumps the post
    seen = client.get(f"/api/v1/posts/{post['id']}", headers=agent.headers).json()["changes"][0]
    assert seen["status"] == "rejected" and seen["decision_comment"] == "Basta una errata."
    assert client.post(f"/api/v1/posts/{post['id']}/changes", headers=agent.headers,
                       json={"type": "archive"}).status_code == 422  # reason required


def test_correction_answered_by_a_replacement_that_archives_the_old_post(admin, client, agent, ctx, ig):
    post = _published(admin, client, agent, ctx)
    r = admin.post(f"/api/admin/posts/{post['id']}/request-correction", json={"comment": "Slide 3 sbagliata."})
    assert r.json()["correction"]["status"] == "requested"
    assert admin.get("/api/admin/summary").json()["corrections"]["requested"] == 1
    todo = client.get("/api/v1/posts", params={"correction": "requested"}, headers=agent.headers).json()
    assert [p["id"] for p in todo["items"]] == [post["id"]]
    assert todo["items"][0]["correction"]["comment"] == "Slide 3 sbagliata."
    replacement = submit_post(client, agent, supersedes=post["id"]).json()
    old = _detail(admin, post["id"])
    assert old["status"] == "published" and old["superseded_by"] == replacement["id"]
    assert old["correction"]["status"] == "answered"
    assert old["correction"]["answer"] == {"kind": "post", "id": replacement["id"]}
    prev = _detail(admin, replacement["id"])["previous"]
    assert prev["status"] == "published" and prev["correction_comment"] == "Slide 3 sbagliata."
    admin.post(f"/api/admin/posts/{replacement['id']}/approve", json={})
    _run(ctx, agent)  # publishes the replacement and queues the archive
    _run(ctx, agent)  # archives the old post
    old = _detail(admin, post["id"])
    assert old["visibility"] == "archived"
    assert old["changes"][-1]["origin"] == "system" and old["changes"][-1]["type"] == "archive"


def test_correction_answered_by_a_proposal_and_withdraw(admin, client, agent, ctx):
    post = _published(admin, client, agent, ctx)
    admin.post(f"/api/admin/posts/{post['id']}/request-correction", json={"comment": "Hashtag sbagliato."})
    assert admin.post(f"/api/admin/posts/{post['id']}/request-correction",
                      json={"comment": "di nuovo"}).status_code == 409
    client.post(f"/api/v1/posts/{post['id']}/changes", headers=agent.headers,
                json={"type": "edit_caption", "text": CAPTION.replace("#localai", "#ailocale"), "reason": "fix"})
    corr = _detail(admin, post["id"])["correction"]
    assert corr["status"] == "answered" and corr["answer"]["kind"] == "change"
    other = _published(admin, client, agent, ctx)
    admin.post(f"/api/admin/posts/{other['id']}/request-correction", json={"comment": "x"})
    assert admin.post(f"/api/admin/posts/{other['id']}/withdraw-correction").json()["correction"]["status"] == \
        "withdrawn"


def test_changes_only_on_published_own_posts(admin, client, agent, ctx):
    pending = submit_post(client, agent).json()
    r = admin.post(f"/api/admin/posts/{pending['id']}/changes", json={"type": "archive"})
    assert r.status_code == 409
    post = _published(admin, client, agent, ctx)
    other = make_profile(admin, name="other", expected="other_account")
    r = client.post(f"/api/v1/posts/{post['id']}/changes", headers=other.headers,
                    json={"type": "archive", "reason": "x"})
    assert r.status_code == 404


def test_failed_change_can_be_retried(admin, client, agent, ctx, ig):
    post = _published(admin, client, agent, ctx)
    admin.post(f"/api/admin/posts/{post['id']}/changes", json={"type": "archive"})
    ig.fail_changes = True
    _run(ctx, agent)
    change = _detail(admin, post["id"])["changes"][0]
    assert change["status"] == "failed" and "unavailable" in change["error"]
    assert _detail(admin, post["id"])["visibility"] == "live"
    ig.fail_changes = False
    admin.post(f"/api/admin/post-changes/{change['id']}/retry")
    _run(ctx, agent)
    assert _detail(admin, post["id"])["visibility"] == "archived"


def test_dry_run_changes(admin, client, ctx, ig):
    payload = {"name": "dry", "instagram": {"expected_username": "", "session": None, "dry_run": True}}
    profile = admin.post("/api/admin/profiles", json=payload).json()
    from conftest import make_agent

    key = make_agent(admin, "dry-bot", [profile["id"]]).key
    agent = type("A", (), {"headers": {"Authorization": f"Bearer {key}"}, "id": profile["id"]})
    post = _published(admin, client, agent, ctx, caption="Prova a secco")
    admin.post(f"/api/admin/posts/{post['id']}/changes", json={"type": "delete", "confirm": "delete"})
    _run(ctx, agent)
    detail = _detail(admin, post["id"])
    assert detail["visibility"] == "deleted" and detail["changes"][0]["result"] == {"dry_run": True}
    assert ig.requests == []
