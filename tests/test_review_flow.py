from __future__ import annotations

from datetime import timedelta

from agentpostgate.utils import iso, utcnow

from conftest import CAPTION, make_profile, submit_post


def _detail(admin, post_id):
    return admin.get(f"/api/admin/posts/{post_id}").json()


def test_queue_detail_and_assets(admin, client, agent):
    post = submit_post(client, agent).json()
    queue = admin.get("/api/admin/posts").json()
    assert queue["total"] == 1 and queue["items"][0]["id"] == post["id"]
    assert queue["items"][0]["thumb_url"].startswith(f"/api/admin/posts/{post['id']}/assets/")
    assert queue["counts"]["pending"] == 1
    detail = _detail(admin, post["id"])
    assert detail["comment"] == "Primo post del calendario." and len(detail["events"]) == 1
    asset = detail["assets"][0]
    r = admin.get(asset["url"])
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content[:4] == b"\x89PNG"
    assert admin.get(f"/api/admin/posts/{post['id']}/assets/nope").status_code == 404
    summary = admin.get("/api/admin/summary").json()
    assert summary["posts"]["pending"] == 1


def test_edit_approve_and_publish_carousel(admin, client, agent, ctx, ig, hooks):
    post = submit_post(client, agent).json()
    edited = CAPTION.replace("La GPU è tua.", "La GPU è tua, davvero.")
    r = admin.patch(f"/api/admin/posts/{post['id']}", json={"caption": edited, "alt_texts": ["uno", "due", "tre"]})
    assert r.status_code == 200, r.text
    assert r.json()["caption_edited"] is True and r.json()["caption_original"] == CAPTION
    approved = admin.post(f"/api/admin/posts/{post['id']}/approve", json={}).json()
    assert approved["status"] == "approved" and approved["scheduled_at"]
    ctx.worker.tick()
    done = _detail(admin, post["id"])
    assert done["status"] == "published", done
    assert done["instagram"]["code"] == "NEWPOST"
    sidecar = next(r for r in ig.requests if r.url.path == "/api/v1/media/configure_sidecar/")
    body = ig.body(sidecar)
    assert body["caption"] == edited
    assert [c["custom_accessibility_caption"] for c in body["children_metadata"]] == ["uno", "due", "tre"]
    assert sum(p.startswith("/rupload_igphoto/") for p in ig.paths()) == 3
    for upload in (r for r in ig.requests if r.url.path.startswith("/rupload_igphoto/")):
        assert '"is_sidecar":"1"' in upload.headers["X-Instagram-Rupload-Params"]
    assert ig.requests[0].headers["X-IG-App-ID"] == "567067343352427"
    assert ig.requests[0].headers["Authorization"].startswith("Bearer IGT:2:")
    agent_view = client.get(f"/api/v1/posts/{post['id']}", headers=agent.headers).json()
    assert agent_view["status"] == "published" and agent_view["caption"] == edited and agent_view["final"]


def test_scheduled_post_waits(admin, client, agent, ctx, ig):
    post = submit_post(client, agent).json()
    later = iso(utcnow() + timedelta(hours=3))
    approved = admin.post(f"/api/admin/posts/{post['id']}/approve", json={"scheduled_at": later}).json()
    assert approved["status"] == "approved"
    ctx.worker.tick()
    assert _detail(admin, post["id"])["status"] == "approved"
    assert not any("configure" in p for p in ig.paths())
    cal = admin.get("/api/admin/calendar", params={"from": iso(utcnow()),
                                                    "to": iso(utcnow() + timedelta(days=1))}).json()
    assert [i["id"] for i in cal["items"]] == [post["id"]] and cal["items"][0]["date_kind"] == "scheduled"
    back = admin.post(f"/api/admin/posts/{post['id']}/unschedule").json()
    assert back["status"] == "pending"


def test_publish_reel_waits_for_transcoding(admin, client, agent, ctx, ig, reel_mp4):
    files = [("media", ("reel.mp4", reel_mp4, "video/mp4"))]
    post = submit_post(client, agent, kind="reel", files=files, alt_texts=["A desk lamp turns on."]).json()
    admin.post(f"/api/admin/posts/{post['id']}/approve", json={})
    ig.transcode_pending = 2
    ctx.worker.tick()
    done = _detail(admin, post["id"])
    assert done["status"] == "published", done
    assert done["instagram"]["url"] == "https://www.instagram.com/reel/NEWPOST/"
    video = next(r for r in ig.requests if r.url.path.startswith("/rupload_igvideo/"))
    cover = next(r for r in ig.requests if r.url.path.startswith("/rupload_igphoto/"))
    import json as _json
    vparams = _json.loads(video.headers["X-Instagram-Rupload-Params"])
    cparams = _json.loads(cover.headers["X-Instagram-Rupload-Params"])
    assert vparams["is_clips_video"] == "1" and vparams["upload_id"] == cparams["upload_id"]
    assert sum(p == "/api/v1/media/configure_to_clips/" for p in ig.paths()) == 3
    configure = next(r for r in ig.requests if r.url.path == "/api/v1/media/configure_to_clips/")
    assert ig.body(configure)["custom_accessibility_caption"] == "A desk lamp turns on."


def test_reel_takes_exactly_one_alt_text(client, agent, reel_mp4):
    files = [("media", ("reel.mp4", reel_mp4, "video/mp4"))]
    r = submit_post(client, agent, kind="reel", files=files, alt_texts=["a", "b"])
    assert r.status_code == 422 and r.json()["field"] == "alt_texts"


def test_failed_publish_then_retry(admin, client, agent, ctx, ig, hooks):
    post = submit_post(client, agent).json()
    admin.post(f"/api/admin/posts/{post['id']}/approve", json={})
    ig.fail_configure = True
    ctx.worker.tick()
    failed = _detail(admin, post["id"])
    assert failed["status"] == "failed" and "Missing info" in failed["error"]
    ig.fail_configure = False
    assert admin.post(f"/api/admin/posts/{post['id']}/retry").json()["status"] == "approved"
    with ctx.session() as db:  # the worker keeps a gap between two writes on the same account
        from agentpostgate.models import Profile
        db.get(Profile, agent.id).last_write_at = None
        db.commit()
    ctx.worker.tick()
    assert _detail(admin, post["id"])["status"] == "published"


def test_request_changes_and_revision(admin, client, agent, hooks):
    post = submit_post(client, agent).json()
    r = admin.post(f"/api/admin/posts/{post['id']}/request-changes", json={"comment": "Slide 3: cifre sfocate."})
    assert r.json()["status"] == "changes_requested"
    assert admin.post(f"/api/admin/posts/{post['id']}/request-changes", json={}).status_code == 422
    seen = client.get(f"/api/v1/posts/{post['id']}", headers=agent.headers).json()
    assert seen["decision_comment"] == "Slide 3: cifre sfocate."
    revision = submit_post(client, agent, supersedes=post["id"]).json()
    old = _detail(admin, post["id"])
    assert old["status"] == "cancelled" and old["superseded_by"] == revision["id"]
    assert revision["supersedes"] == post["id"]


def test_reject_and_state_errors(admin, client, agent):
    post = submit_post(client, agent).json()
    assert admin.post(f"/api/admin/posts/{post['id']}/reject", json={"comment": "No."}).json()["status"] == "rejected"
    r = admin.post(f"/api/admin/posts/{post['id']}/approve", json={})
    assert r.status_code == 409 and r.json()["current_status"] == "rejected"
    assert admin.patch(f"/api/admin/posts/{post['id']}", json={"caption": CAPTION}).status_code == 409


def test_edit_keeps_rules_and_past_dates_are_refused(admin, client, agent):
    post = submit_post(client, agent).json()
    r = admin.patch(f"/api/admin/posts/{post['id']}", json={"caption": "niente dichiarazione"})
    assert r.status_code == 422 and r.json()["code"] == "missing_disclosure"
    past = iso(utcnow() - timedelta(days=1))
    assert admin.post(f"/api/admin/posts/{post['id']}/approve", json={"scheduled_at": past}).status_code == 422


def test_dry_run_profile(admin, client, ctx, ig):
    dry = make_profile(admin, name="dry", session=None, expected="", instagram=None) if False else None
    payload = {"name": "dry", "instagram": {"expected_username": "", "session": None, "dry_run": True}}
    profile = admin.post("/api/admin/profiles", json=payload).json()
    from conftest import make_agent

    key = make_agent(admin, "dry-bot", [profile["id"]]).key
    agent = type("A", (), {"headers": {"Authorization": f"Bearer {key}"}})
    post = submit_post(client, agent, caption="Prova a secco").json()
    admin.post(f"/api/admin/posts/{post['id']}/approve", json={})
    ctx.worker.tick()
    done = _detail(admin, post["id"])
    assert done["status"] == "published" and done["instagram"]["dry_run"] is True
    assert ig.requests == [] and dry is None


def test_profile_without_session_cannot_be_approved(admin, client):
    agent = make_profile(admin, name="nosession", session=None)
    post = submit_post(client, agent).json()
    r = admin.post(f"/api/admin/posts/{post['id']}/approve", json={})
    assert r.status_code == 409 and r.json()["code"] == "profile_not_ready"


def test_wrong_account_blocks_publishing(admin, client, agent, ctx, ig):
    ig.username = "someone_else"
    post = submit_post(client, agent).json()
    admin.post(f"/api/admin/posts/{post['id']}/approve", json={})
    ctx.worker.tick()
    failed = _detail(admin, post["id"])
    assert failed["status"] == "failed" and "someone_else" in failed["error"]
    assert not any("configure" in p or "rupload" in p for p in ig.paths())
    prof = admin.get(f"/api/admin/profiles/{agent.id}").json()
    assert "someone_else" in prof["account"]["error"]


def test_restart_marks_interrupted_publishing_failed(admin, client, agent, ctx):
    from agentpostgate.models import PostRequest

    post = submit_post(client, agent).json()
    with ctx.session() as db:
        db.get(PostRequest, post["id"]).status = "publishing"
        db.commit()
    ctx.init_db(bootstrap=False)
    detail = _detail(admin, post["id"])
    assert detail["status"] == "failed" and "restart" in detail["error"]


def test_daily_post_cap(admin, client, agent, ctx):
    from agentpostgate.models import Profile

    ids = [submit_post(client, agent).json()["id"] for _ in range(4)]
    for pid in ids:
        admin.post(f"/api/admin/posts/{pid}/approve", json={})
    for _ in range(4):
        with ctx.session() as db:
            db.get(Profile, agent.id).last_write_at = None
            db.commit()
        ctx.worker.tick()
    statuses = [_detail(admin, pid)["status"] for pid in ids]
    assert statuses.count("published") == 3 and statuses.count("approved") == 1


def test_revision_shows_what_changed_and_flags_dropped_edits(admin, client, agent):
    post = submit_post(client, agent).json()
    edited = CAPTION.replace("La GPU è tua.", "La GPU è tua, davvero.")
    admin.patch(f"/api/admin/posts/{post['id']}", json={"caption": edited})
    admin.post(f"/api/admin/posts/{post['id']}/request-changes", json={"comment": "Rifai la slide 2."})
    # the agent ignores the operator's caption edit
    revision = submit_post(client, agent, supersedes=post["id"]).json()
    assert any("caption edits by admin" in w for w in revision["checks"]["warnings"])
    prev = _detail(admin, revision["id"])["previous"]
    assert prev["id"] == post["id"] and prev["decision_comment"] == "Rifai la slide 2."
    assert prev["caption_edited_by_operator"] is True and prev["caption_changed"] is True
    assert prev["media_changed"] is False  # same images resubmitted
    # a revision that keeps the edit and changes the media raises no warning
    admin.post(f"/api/admin/posts/{revision['id']}/request-changes", json={"comment": "Ancora la slide 2."})
    from conftest import png
    files = [("media", (f"{i:02d}.png", png(color=(i * 40, 0, 0)), "image/png")) for i in range(1, 4)]
    third = submit_post(client, agent, files=files, caption=CAPTION, supersedes=revision["id"]).json()
    assert not any("caption edits" in w for w in third["checks"]["warnings"])
    prev3 = _detail(admin, third["id"])["previous"]
    assert prev3["media_changed"] is True and prev3["caption_edited_by_operator"] is False
    assert _detail(admin, post["id"])["previous"] is None


def _configure_body(ig):
    configure = [r for r in ig.requests if r.url.path == "/api/v1/media/configure_to_clips/"][-1]
    return ig.body(configure)


def test_reel_auto_captions_follow_the_profile_default(admin, client, agent, ctx, ig, reel_mp4):
    files = [("media", ("reel.mp4", reel_mp4, "video/mp4"))]
    post = submit_post(client, agent, kind="reel", files=files).json()
    assert post["auto_captions"] is None
    assert _detail(admin, post["id"])["auto_captions_effective"] is True  # new profiles: on, like the app
    admin.post(f"/api/admin/posts/{post['id']}/approve", json={})
    ctx.worker.tick()
    body = _configure_body(ig)
    assert body["video_subtitles_enabled"] == "1" and body["video_subtitles_translations_enabled"] == "1"


def test_reel_auto_captions_off_on_the_post(admin, client, agent, ctx, ig, reel_mp4):
    files = [("media", ("reel.mp4", reel_mp4, "video/mp4"))]
    post = submit_post(client, agent, kind="reel", files=files, auto_captions=False).json()
    assert post["auto_captions"] is False
    admin.post(f"/api/admin/posts/{post['id']}/approve", json={})
    ctx.worker.tick()
    body = _configure_body(ig)
    assert "video_subtitles_enabled" not in body and body["video_subtitles_translations_enabled"] == "0"


def test_operator_overrides_a_profile_without_auto_captions(admin, client, agent, ctx, ig, reel_mp4):
    payload = agent.payload | {"auto_captions": False}
    payload["instagram"] = payload["instagram"] | {"session": ""}
    assert admin.put(f"/api/admin/profiles/{agent.id}", json=payload).json()["auto_captions"] is False
    assert client.get("/api/v1/profile", headers=agent.headers).json()["auto_captions"] is False
    files = [("media", ("reel.mp4", reel_mp4, "video/mp4"))]
    post = submit_post(client, agent, kind="reel", files=files).json()
    assert _detail(admin, post["id"])["auto_captions_effective"] is False
    edited = admin.patch(f"/api/admin/posts/{post['id']}", json={"auto_captions": True}).json()
    assert edited["auto_captions"] is True and edited["auto_captions_effective"] is True
    assert any("auto captions: on" in (e["message"] or "") for e in edited["events"])
    admin.post(f"/api/admin/posts/{post['id']}/approve", json={})
    ctx.worker.tick()
    assert _configure_body(ig)["video_subtitles_enabled"] == "1"
    back = admin.patch(f"/api/admin/posts/{post['id']}", json={"auto_captions": None})
    assert back.status_code == 409  # published: no longer editable


def test_auto_captions_are_for_reels_only(admin, client, agent):
    post = submit_post(client, agent).json()  # carousel
    assert post["auto_captions"] is None
    r = admin.patch(f"/api/admin/posts/{post['id']}", json={"auto_captions": True})
    assert r.status_code == 422 and r.json()["field"] == "auto_captions"
