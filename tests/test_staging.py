"""Google Drive media staging: authorization, test, sweep and re-authorization."""

from __future__ import annotations

from datetime import timedelta
from urllib.parse import parse_qs

from conftest import (
    DRIVE_CLIENT_ID,
    DRIVE_CLIENT_SECRET,
    make_graph_profile,
    png,
    setup_drive,
    submit_post,
)
from fastapi.testclient import TestClient

from agentpostgate.app import create_app
from agentpostgate.models import StagedMedia
from agentpostgate.utils import utcnow


def _rows(ctx):
    with ctx.session() as db:
        return db.query(StagedMedia).all()


def _age_rows(ctx, minutes):
    with ctx.session() as db:
        for row in db.query(StagedMedia).all():
            row.created_at = utcnow() - timedelta(minutes=minutes)
        db.commit()


def test_authorization_flow(admin, google):
    status = admin.get("/api/admin/staging").json()
    assert status["configured"] is False and status["ready"] is False
    assert admin.post("/api/admin/staging/authorize").status_code == 409  # client not saved yet
    admin.put("/api/admin/staging", json={"client_id": DRIVE_CLIENT_ID, "client_secret": DRIVE_CLIENT_SECRET})
    url = admin.post("/api/admin/staging/authorize").json()["url"]
    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    q = {k: v[0] for k, v in parse_qs(url.split("?", 1)[1]).items()}
    assert q["scope"] == "https://www.googleapis.com/auth/drive.file" and q["redirect_uri"] == "http://localhost:1"
    assert q["access_type"] == "offline" and q["prompt"] == "consent" and q["code_challenge_method"] == "S256"
    assert q["client_id"] == DRIVE_CLIENT_ID and len(q["code_challenge"]) >= 43
    wrong_state = admin.post("/api/admin/staging/authorize/complete",
                             json={"code": "http://localhost:1/?state=other&code=4/good-code"})
    assert wrong_state.status_code == 409 and "another authorization" in wrong_state.json()["detail"]
    bad_code = admin.post("/api/admin/staging/authorize/complete", json={"code": "4/bad-code"})
    assert bad_code.status_code == 409 and "did not accept" in bad_code.json()["detail"]
    done = admin.post("/api/admin/staging/authorize/complete", json={"code": "4/good-code"}).json()
    assert done["ready"] is True and done["authorized_at"] and done["authorization_pending"] is False
    assert admin.post("/api/admin/staging/disconnect").json()["ready"] is False


def test_test_staging_round_trip(admin, ctx, google):
    setup_drive(admin)
    result = admin.post("/api/admin/staging/test").json()
    assert result["ok"] is True, result
    assert result["checks"] == {"status": 200, "content_type": "image/jpeg", "same_bytes": True}
    assert result["unstaged"] is True and google.live_files() == [] and _rows(ctx) == []
    folder = [f for f in google.files.values() if f.get("mimeType") == "application/vnd.google-apps.folder"]
    assert len(folder) == 1 and folder[0]["name"] == "agentpostgate-staging"
    google.public_content_type = "text/html; charset=utf-8"  # e.g. an interstitial page
    result = admin.post("/api/admin/staging/test").json()
    assert result["ok"] is False and "text/html" in result["message"] and google.live_files() == []
    assert admin.get("/api/admin/staging").json()["last_test"]["ok"] is False
    # the folder is created once and remembered
    assert sum(1 for c in google.calls() if c == "POST www.googleapis.com/drive/v3/files") == 1


def test_url_template_is_configurable_and_validated(admin, ctx, google):
    setup_drive(admin)
    bad = admin.put("/api/admin/staging", json={"url_template": "http://example.com/x"})
    assert bad.status_code == 422
    template = "https://drive.usercontent.google.com/download?id={id}&export=download"
    view = admin.put("/api/admin/staging", json={"url_template": template}).json()
    assert view["url_template"] == template and view["ready"] is True  # the authorization is kept
    staged = ctx.staging.stage(ctx.staging.require(), b"\xff\xd8\xff-test", "image/jpeg", "t.jpg")
    assert staged.url.endswith("&export=download") and "confirm" not in staged.url
    ctx.staging.unstage(None, staged)


def test_large_files_use_a_resumable_upload(admin, ctx, google):
    setup_drive(admin)
    data = b"\x00" * (5 * 1024 * 1024 + 1)
    staged = ctx.staging.stage(ctx.staging.require(), data, "video/mp4", "big.mp4")
    assert any(r.method == "PUT" for r in google.requests)
    fid = staged.handle["file_id"]
    assert google.files[fid]["data"] == data and google.files[fid]["public"] is True
    assert ctx.staging.unstage(None, staged) and fid not in google.files


def test_sweep_at_tick_and_startup(admin, ctx, google):
    setup_drive(admin)
    stager = ctx.staging.require()
    old = ctx.staging.stage(stager, b"old", "image/jpeg", "old.jpg")
    _age_rows(ctx, 45)
    fresh = ctx.staging.stage(stager, b"fresh", "image/jpeg", "fresh.jpg")
    ctx.worker.tick()  # removes what is older than APG_STAGING_TTL_MIN (30)
    assert old.handle["file_id"] not in google.files and fresh.handle["file_id"] in google.files
    assert [r.id for r in _rows(ctx)] == [fresh.row_id]
    with TestClient(create_app(context=ctx)):  # startup: nothing is publishing, everything left is stale
        pass
    assert _rows(ctx) == [] and google.live_files() == []


def test_failed_unstage_is_retried_by_the_sweep(admin, client, ctx, google):
    setup_drive(admin)
    profile = make_graph_profile(admin)
    google.fail_deletes = True
    post = submit_post(client, profile, kind="photo", files=[("media", ("a.png", png(), "image/png"))]).json()
    admin.post(f"/api/admin/posts/{post['id']}/approve", json={})
    ctx.worker.tick()
    assert admin.get(f"/api/admin/posts/{post['id']}").json()["status"] == "published"  # never fails the post
    [row] = _rows(ctx)
    assert row.attempts == 1 and "HTTP 500" in row.last_error and row.post_id == post["id"]
    google.fail_deletes = False
    _age_rows(ctx, 31)
    ctx.worker.tick()
    assert _rows(ctx) == [] and google.live_files() == []


def test_invalid_grant_marks_reauthorization(admin, client, ctx, google, hooks):
    admin.post("/api/admin/channels", json={"name": "ops", "type": "webhook", "events": ["staging.reauth_required"],
                                            "config": {"url": "https://hooks.example.com/ops"}})
    setup_drive(admin)
    profile = make_graph_profile(admin)
    google.refresh_error = "invalid_grant"
    ctx.staging._stager = None  # drop the cached access token
    for _ in range(2):
        post = submit_post(client, profile, kind="photo", files=[("media", ("a.png", png(), "image/png"))]).json()
        admin.post(f"/api/admin/posts/{post['id']}/approve", json={})
        ctx.worker.tick()
        detail = admin.get(f"/api/admin/posts/{post['id']}").json()
        assert detail["status"] == "failed" and "authoriz" in detail["error"]
        with ctx.session() as db:
            from agentpostgate.models import Profile  # noqa: PLC0415

            db.get(Profile, profile.id).last_write_at = None
            db.commit()
    status = admin.get("/api/admin/staging").json()
    assert status["needs_reauth"] is True and status["ready"] is False and "invalid_grant" in status["last_error"]
    assert hooks.events() == ["staging.reauth_required"]  # once, not per publication
    assert admin.get("/api/admin/summary").json()["alerts"]["staging_reauth"] is True
    assert admin.get(f"/api/admin/profiles/{profile.id}").json()["graph"]["stager_ready"] is False
    google.refresh_error = None
    url = admin.post("/api/admin/staging/authorize").json()["url"]
    state = parse_qs(url.split("?", 1)[1])["state"][0]
    again = admin.post("/api/admin/staging/authorize/complete",
                       json={"code": f"http://localhost:1/?state={state}&code=4/good-code"}).json()
    assert again["needs_reauth"] is False and again["ready"] is True
