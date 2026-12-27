"""Official Instagram API backend: backend selection, publishing in both flavours, interactions, reads, tokens."""

from __future__ import annotations

import json
from datetime import timedelta

import httpx
import pytest
from conftest import (
    CONV_ID,
    FAN_ID,
    FB_TOKEN,
    GRAPH_TOKEN,
    IG_ID,
    OTHER_MEDIA,
    OWN_MEDIA,
    jpeg,
    make_graph_profile,
    make_profile,
    png,
    setup_drive,
    submit_post,
)

from agentpostgate.backends.graph_client import TokenInvalid, raise_for_graph
from agentpostgate.config import Config
from agentpostgate.context import AppContext
from agentpostgate.instagram.client import InstagramError, RetryLater
from agentpostgate.models import Profile, StagedMedia
from agentpostgate.utils import iso, utcnow


def _detail(admin, post_id):
    return admin.get(f"/api/admin/posts/{post_id}").json()


def _publish(admin, ctx, post_id):
    r = admin.post(f"/api/admin/posts/{post_id}/approve", json={})
    assert r.status_code == 200, r.text
    ctx.worker.tick()
    return _detail(admin, post_id)


def _free_gap(ctx, profile_id):
    with ctx.session() as db:
        db.get(Profile, profile_id).last_write_at = None
        db.commit()


def _staged_rows(ctx):
    with ctx.session() as db:
        return db.query(StagedMedia).count()


def _channel(admin, events):
    r = admin.post("/api/admin/channels", json={"name": "ops", "type": "webhook", "events": events,
                                                "config": {"url": "https://hooks.example.com/ops"}})
    assert r.status_code == 201, r.text


# =========================================================================== backend selection

def test_backend_defaults_to_app_and_is_chosen_per_profile(admin, client, ctx, ig, meta):
    app_profile = make_profile(admin, "milo")
    graph_profile = make_graph_profile(admin, "nova")
    views = {p["name"]: p for p in admin.get("/api/admin/profiles").json()}
    assert views["milo"]["backend"] == "app" and views["nova"]["backend"] == "graph"
    assert views["nova"]["graph"]["flavor"] == "instagram"
    assert views["nova"]["available_action_types"] == ["comment", "reply", "dm", "delete_comment"]
    assert "like" in views["milo"]["available_action_types"]
    assert client.get("/api/v1/ig/me", headers=app_profile.headers).json()["data"]["username"] == "nova_test"
    assert ig.requests and not meta.requests
    me = client.get("/api/v1/ig/me", headers=graph_profile.headers).json()
    assert me["data"]["username"] == "nova_test" and me["data"]["pk"] == IG_ID
    assert meta.requests[0].headers["Authorization"] == f"Bearer {GRAPH_TOKEN}"
    assert all(r.url.host == "graph.instagram.com" for r in meta.requests)
    agent_view = client.get("/api/v1/profile", headers=graph_profile.headers).json()
    assert agent_view["backend"] == "graph" and "like" not in agent_view["available_action_types"]
    assert agent_view["available_change_types"] == ["pin_comment"] and agent_view["ai_label"] is True


def test_env_default_backend(tmp_path, meta, google, ig):
    config = Config(data_dir=tmp_path, admin_password="test-password-123", secret_key="k", worker_enabled=False,
                    ig_backend="graph")
    ctx = AppContext(config, meta_transport=httpx.MockTransport(meta.handler), sync_notifications=True)
    from fastapi.testclient import TestClient  # noqa: PLC0415

    from agentpostgate.app import create_app  # noqa: PLC0415

    with TestClient(create_app(context=ctx)) as c:
        token = c.post("/api/auth/login", json={"username": "admin", "password": "test-password-123"}).json()
        c.headers["X-CSRF-Token"] = token["csrf_token"]
        created = c.post("/api/admin/profiles", json={"name": "nova"}).json()
        assert created["backend"] == "graph"
        explicit = c.post("/api/admin/profiles", json={"name": "milo", "backend": "app"}).json()
        assert explicit["backend"] == "app"
        assert c.get("/api/admin/meta").json()["backend_default"] == "graph"
        # an update without "backend" keeps the stored one
        again = c.put(f"/api/admin/profiles/{explicit['id']}", json={"name": "milo"}).json()
        assert again["backend"] == "app"


def test_secrets_never_in_api_json(admin, client, ctx):
    profile = make_graph_profile(admin, "nova", flavor="facebook")
    setup_drive(admin)
    from conftest import DRIVE_CLIENT_SECRET, DRIVE_REFRESH  # noqa: PLC0415

    secrets = [FB_TOKEN, "app-secret-test-value-Sx4", DRIVE_CLIENT_SECRET, DRIVE_REFRESH, "enc:v1:"]
    payloads = [admin.get("/api/admin/profiles").text, admin.get(f"/api/admin/profiles/{profile.id}").text,
                admin.get("/api/admin/staging").text, client.get("/api/v1/profile", headers=profile.headers).text,
                admin.post(f"/api/admin/profiles/{profile.id}/graph/verify").text]
    for text in payloads:
        for secret in secrets:
            assert secret not in text
    view = admin.get(f"/api/admin/profiles/{profile.id}").json()["graph"]
    assert view["token"]["configured"] is True and len(view["token"]["last4"]) == 4
    assert view["app_secret"] == {"configured": True, "last4": "-Sx4"}
    assert admin.get("/api/admin/staging").json()["client_secret"]["configured"] is True


# =========================================================================== publishing

@pytest.mark.parametrize("flavor", ["instagram", "facebook"])
def test_photo_staged_as_jpeg(admin, client, ctx, meta, google, flavor):
    setup_drive(admin)
    profile = make_graph_profile(admin, flavor=flavor)
    host = "graph.instagram.com" if flavor == "instagram" else "graph.facebook.com"
    files = [("media", ("01.png", png(), "image/png"))]
    post = submit_post(client, profile, kind="photo", files=files, alt_texts=["A desk with a lamp."]).json()
    done = _publish(admin, ctx, post["id"])
    assert done["status"] == "published", done
    assert done["instagram"]["url"] == "https://www.instagram.com/p/GR0001/"
    assert done["instagram"]["permalink"] == done["instagram"]["url"] and done["instagram"]["code"] == "GR0001"
    calls = meta.calls()
    limit = calls.index(f"GET {host}/v27.0/{IG_ID}/content_publishing_limit")
    assert limit < calls.index(f"POST {host}/v27.0/{IG_ID}/media")
    [body] = meta.bodies("/media")
    assert body["image_url"].startswith("https://drive.usercontent.google.com/download?id=")
    assert body["alt_text"] == "A desk with a lamp." and body["is_ai_generated"] is True
    assert body["caption"].startswith("La GPU è tua.")
    uploads = [r for r in google.requests if r.url.path == "/upload/drive/v3/files"]
    assert len(uploads) == 1 and b"Content-Type: image/jpeg" in uploads[0].content
    assert b"\xff\xd8\xff" in uploads[0].content  # converted to JPEG
    assert google.live_files() == [] and _staged_rows(ctx) == 0  # unstaged after publishing
    assert any(c.startswith("DELETE www.googleapis.com/drive/v3/files/") and "/permissions/" in c
               for c in google.calls())


@pytest.mark.parametrize("flavor", ["instagram", "facebook"])
def test_carousel_alt_texts_on_children_ai_label_on_parent_only(admin, client, ctx, meta, google, flavor):
    setup_drive(admin)
    profile = make_graph_profile(admin, flavor=flavor)
    post = submit_post(client, profile, alt_texts=["uno", None, "tre"]).json()
    assert _publish(admin, ctx, post["id"])["status"] == "published"
    bodies = meta.bodies("/media")
    children, parent = bodies[:3], bodies[3]
    assert all(c["is_carousel_item"] is True and "caption" not in c and "is_ai_generated" not in c
               for c in children)
    assert [c.get("alt_text") for c in children] == ["uno", None, "tre"]
    assert parent["media_type"] == "CAROUSEL" and parent["is_ai_generated"] is True
    assert parent["children"] == ",".join(list(meta.containers)[:3]) and parent["caption"].startswith("La GPU")
    assert len(google.deleted) == 3 and google.live_files() == []


def test_ai_label_off_sends_no_flag(admin, client, ctx, meta, google):
    setup_drive(admin)
    profile = make_graph_profile(admin, ai_label=False)
    post = submit_post(client, profile, kind="photo", files=[("media", ("a.jpg", jpeg(1080, 1350), "image/jpeg"))])
    assert _publish(admin, ctx, post.json()["id"])["status"] == "published"
    assert "is_ai_generated" not in meta.bodies("/media")[0]


def test_reel_instagram_flavour_stages_video_and_cover(admin, client, ctx, meta, google, reel_mp4):
    setup_drive(admin)
    profile = make_graph_profile(admin)
    files = [("media", ("reel.mp4", reel_mp4, "video/mp4"))]
    post = submit_post(client, profile, kind="reel", files=files, cover=jpeg(540, 960), share_to_feed=False,
                       alt_texts=["A lamp turns on."]).json()
    detail = _detail(admin, post["id"])
    assert detail["auto_captions_effective"] is False
    assert any("reels take no alt text" in w for w in detail["checks"]["warnings"])
    done = _publish(admin, ctx, post["id"])
    assert done["status"] == "published", done
    [body] = meta.bodies("/media")
    assert body["media_type"] == "REELS" and body["share_to_feed"] is False and body["is_ai_generated"] is True
    assert body["video_url"].startswith("https://drive.usercontent.google.com/") and body["cover_url"]
    assert "alt_text" not in body and "upload_type" not in body and "thumb_offset" not in body
    uploads = [r for r in google.requests if r.url.path == "/upload/drive/v3/files"]
    assert any(b"Content-Type: video/mp4" in r.content for r in uploads)
    assert any(e["type"] == "note" and "no alt text" in e["message"] for e in done["events"])
    assert google.live_files() == [] and _staged_rows(ctx) == 0


def test_reel_facebook_flavour_uses_rupload(admin, client, ctx, meta, google, reel_mp4):
    profile = make_graph_profile(admin, flavor="facebook")  # no stager configured: none is needed
    files = [("media", ("reel.mp4", reel_mp4, "video/mp4"))]
    post = submit_post(client, profile, kind="reel", files=files).json()  # cover generated: thumb_offset
    done = _publish(admin, ctx, post["id"])
    assert done["status"] == "published", done
    [body] = meta.bodies("/media")
    assert body["upload_type"] == "resumable" and "video_url" not in body and body["thumb_offset"] == 0
    [container] = meta.containers
    assert meta.uploads[container] == reel_mp4
    assert all(r.url.host == "graph.facebook.com" for r in meta.requests if r.url.host != "rupload.facebook.com")
    assert google.requests == []
    info = next(r for r in meta.requests if r.url.path.endswith("/18000000000000001"))
    assert "media_product_type" in info.url.params["fields"]


@pytest.mark.parametrize("sequence,status,error", [
    (["IN_PROGRESS", "IN_PROGRESS", "FINISHED"], "published", None),
    (["IN_PROGRESS", "ERROR"], "failed", "could not process"),
    (["EXPIRED"], "failed", "expired"),
    (["IN_PROGRESS"], "failed", "still processing"),
])
def test_container_polling(admin, client, ctx, meta, google, sequence, status, error):
    setup_drive(admin)
    profile = make_graph_profile(admin)
    meta.status_sequence = sequence
    post = submit_post(client, profile, kind="photo", files=[("media", ("a.png", png(), "image/png"))]).json()
    done = _publish(admin, ctx, post["id"])
    assert done["status"] == status, done
    if error:
        assert error in done["error"]
        assert not meta.published
    polls = [r for r in meta.requests if r.url.params.get("fields") == "status_code,status"]
    assert len(polls) >= len(sequence)
    assert google.live_files() == [] and _staged_rows(ctx) == 0  # unstaged on failure too


def test_publishing_limit_blocks_before_anything_is_staged(admin, client, ctx, meta, google):
    setup_drive(admin)
    profile = make_graph_profile(admin)
    meta.quota_usage = 100
    google.requests.clear()
    post = submit_post(client, profile, kind="photo", files=[("media", ("a.png", png(), "image/png"))]).json()
    done = _publish(admin, ctx, post["id"])
    assert done["status"] == "failed" and "100 API-published posts" in done["error"]
    assert not meta.bodies("/media") and not any("upload" in c for c in google.calls())


def test_staging_removed_when_publish_fails(admin, client, ctx, meta, google):
    setup_drive(admin)
    profile = make_graph_profile(admin)
    meta.errors[r"POST .*/media_publish$"] = (400, {"message": "Invalid parameter", "code": 100})
    post = submit_post(client, profile).json()
    done = _publish(admin, ctx, post["id"])
    assert done["status"] == "failed" and "Invalid parameter" in done["error"] and "code 100" in done["error"]
    assert len(google.deleted) == 3 and google.live_files() == [] and _staged_rows(ctx) == 0


def test_graph_profile_without_stager_fails_clearly(admin, client, ctx, meta):
    profile = make_graph_profile(admin)
    assert admin.get(f"/api/admin/profiles/{profile.id}").json()["graph"]["stager_ready"] is False
    post = submit_post(client, profile, kind="photo", files=[("media", ("a.png", png(), "image/png"))]).json()
    done = _publish(admin, ctx, post["id"])
    assert done["status"] == "failed" and "No media stager is configured" in done["error"]


def test_dry_run_graph_profile_never_calls_meta_or_drive(admin, client, ctx, meta, google):
    profile = make_graph_profile(admin, dry_run=True)
    post = submit_post(client, profile, kind="photo", files=[("media", ("a.png", png(), "image/png"))]).json()
    act = client.post("/api/v1/actions", headers=profile.headers,
                      json={"type": "comment", "media_id": OWN_MEDIA, "text": "Grazie!", "reason": "t"}).json()
    meta.requests.clear()
    done = _publish(admin, ctx, post["id"])
    assert done["status"] == "published" and done["instagram"]["dry_run"] is True
    admin.post(f"/api/admin/actions/{act['id']}/approve", json={})
    _free_gap(ctx, profile.id)
    ctx.worker.tick()
    assert admin.get(f"/api/admin/actions/{act['id']}").json()["result"] == {"dry_run": True}
    assert meta.requests == [] and google.requests == []


# =========================================================================== unsupported operations

def test_unsupported_actions_refused_at_submit(admin, client, ctx, meta):
    profile = make_graph_profile(admin)
    for body in ({"type": "like", "media_id": OWN_MEDIA}, {"type": "follow", "user_id": "55"},
                 {"type": "unfollow", "user_id": "55"}):
        r = client.post("/api/v1/actions", headers=profile.headers, json=body | {"reason": "t"})
        assert r.status_code == 409 and r.json()["code"] == "unsupported_by_backend", r.text
        assert "official Instagram API" in r.json()["detail"]
    assert client.get("/api/v1/actions", headers=profile.headers).json()["items"] == []
    for path in ("/api/v1/ig/timeline", f"/api/v1/ig/users/{IG_ID}/followers", "/api/v1/ig/notifications",
                 "/api/v1/ig/search/users?q=x", "/api/v1/ig/users/by-username/someone", "/api/v1/ig/users/55/feed"):
        r = client.get(path, headers=profile.headers)
        assert r.status_code == 409 and r.json()["code"] == "unsupported_by_backend", (path, r.text)


def test_post_changes_on_graph_profiles(admin, client, ctx, meta, google):
    setup_drive(admin)
    profile = make_graph_profile(admin)
    post = submit_post(client, profile, kind="photo", files=[("media", ("a.png", png(), "image/png"))]).json()
    assert _publish(admin, ctx, post["id"])["status"] == "published"
    for change in ({"type": "edit_caption", "text": "Nuova personaggio IA"}, {"type": "archive"},
                   {"type": "delete", "confirm": "delete"}):
        r = admin.post(f"/api/admin/posts/{post['id']}/changes", json=change)
        assert r.status_code == 409 and r.json()["code"] == "unsupported_by_backend", r.text
    r = client.post(f"/api/v1/posts/{post['id']}/changes", headers=profile.headers,
                    json={"type": "archive", "reason": "old"})
    assert r.status_code == 409 and r.json()["code"] == "unsupported_by_backend"
    r = admin.post(f"/api/admin/posts/{post['id']}/changes", json={"type": "pin_comment", "text": "Errata: 2026."})
    assert r.status_code == 201, r.text
    _free_gap(ctx, profile.id)
    ctx.worker.tick()
    change = _detail(admin, post["id"])["changes"][0]
    assert change["status"] == "done" and change["result"]["pinned"] is False
    assert "cannot pin" in change["result"]["note"]
    assert meta.bodies("/comments")[-1] == {"message": "Errata: 2026."}


def test_replacement_on_graph_queues_no_archive(admin, client, ctx, meta, google):
    setup_drive(admin)
    profile = make_graph_profile(admin)
    files = [("media", ("a.png", png(), "image/png"))]
    old = submit_post(client, profile, kind="photo", files=files).json()
    assert _publish(admin, ctx, old["id"])["status"] == "published"
    new = submit_post(client, profile, kind="photo", files=files, supersedes=old["id"]).json()
    _free_gap(ctx, profile.id)
    assert _publish(admin, ctx, new["id"])["status"] == "published"
    detail = _detail(admin, old["id"])
    assert detail["changes"] == [] and detail["visibility"] == "live"
    assert any(e["type"] == "replacement_published" and "cannot archive" in e["message"] for e in detail["events"])


def test_delete_only_in_facebook_flavour(admin, client, ctx, meta, reel_mp4):
    profile = make_graph_profile(admin, flavor="facebook")
    files = [("media", ("reel.mp4", reel_mp4, "video/mp4"))]
    post = submit_post(client, profile, kind="reel", files=files).json()
    assert _publish(admin, ctx, post["id"])["status"] == "published"
    r = admin.post(f"/api/admin/posts/{post['id']}/changes", json={"type": "delete", "confirm": "delete"})
    assert r.status_code == 201, r.text
    _free_gap(ctx, profile.id)
    ctx.worker.tick()
    detail = _detail(admin, post["id"])
    assert detail["visibility"] == "deleted"
    assert "DELETE graph.facebook.com/v27.0/18000000000000001" in meta.calls("DELETE")


# =========================================================================== interactions

def test_comment_reply_delete_comment_and_dm(admin, client, ctx, meta):
    profile = make_graph_profile(admin)
    bodies = [
        {"type": "comment", "media_id": OWN_MEDIA, "text": "Grazie a tutti!"},
        {"type": "reply", "media_id": OWN_MEDIA, "comment_id": "17950000000000001", "text": "Una 4090."},
        {"type": "delete_comment", "media_id": OWN_MEDIA, "comment_id": "17950000000000002"},
        {"type": "dm", "thread_id": CONV_ID, "text": "Ciao! Scrivimi pure qui."},
    ]
    ids = []
    for body in bodies:
        r = client.post("/api/v1/actions", headers=profile.headers, json=body | {"reason": "t"})
        assert r.status_code == 202, r.text
        ids.append(r.json()["id"])
    reply = admin.get(f"/api/admin/actions/{ids[1]}").json()
    assert reply["context"] == {"kind": "comment", "author": "fan_1", "text": "Che GPU usi per i modelli locali?"}
    dm = admin.get(f"/api/admin/actions/{ids[3]}").json()
    assert dm["context"]["text"] == "Ciao Nova, collab?" and dm["target"]["username"] == "fan_1"
    for action_id in ids:
        admin.post(f"/api/admin/actions/{action_id}/approve", json={})
        _free_gap(ctx, profile.id)
        ctx.worker.tick()
    results = [admin.get(f"/api/admin/actions/{i}").json() for i in ids]
    assert [a["status"] for a in results] == ["done"] * 4, [a["error"] for a in results]
    assert f"POST graph.instagram.com/v27.0/{OWN_MEDIA}/comments" in meta.calls("POST")
    assert "POST graph.instagram.com/v27.0/17950000000000001/replies" in meta.calls("POST")
    assert "DELETE graph.instagram.com/v27.0/17950000000000002" in meta.calls("DELETE")
    assert meta.messages_sent == [{"recipient": {"id": FAN_ID}, "message": {"text": "Ciao! Scrivimi pure qui."}}]
    assert results[0]["result"]["pk"] == "17950000000000777"


def test_dm_outside_the_24h_window(admin, client, ctx, meta):
    profile = make_graph_profile(admin)
    meta.last_inbound_hours = -30
    r = client.post("/api/v1/actions", headers=profile.headers,
                    json={"type": "dm", "thread_id": CONV_ID, "text": "Ciao", "reason": "t"})
    assert r.status_code == 409 and r.json()["code"] == "messaging_window_closed"


def test_delete_comment_refused_on_other_media(admin, client, ctx, meta):
    profile = make_graph_profile(admin)
    r = client.post("/api/v1/actions", headers=profile.headers,
                    json={"type": "delete_comment", "media_id": OTHER_MEDIA, "comment_id": "1", "reason": "t"})
    assert r.status_code == 403 and r.json()["code"] == "not_own_media"


# =========================================================================== reads

def test_reads_are_mapped_and_screened(admin, client, ctx, meta):
    profile = make_graph_profile(admin)
    page = client.get(f"/api/v1/ig/media/{OWN_MEDIA}/comments", headers=profile.headers).json()
    comments = {c["pk"]: c for c in page["data"]["comments"]}
    assert comments["17950000000000001"]["text"] == "Che GPU usi per i modelli locali?"
    assert comments["17950000000000003"]["parent_pk"] == "17950000000000001"
    assert comments["17950000000000002"]["text"].startswith("[held by AgentPostGate")
    assert page["held"] == 1
    held = admin.get("/api/admin/quarantine").json()["items"]
    assert len(held) == 1 and held[0]["author"] == "evil" and held[0]["ref"]["comment_id"] == "17950000000000002"
    media = client.get(f"/api/v1/ig/media/{OWN_MEDIA}", headers=profile.headers).json()["data"]
    assert media["code"] == "GR0500" and media["author_pk"] == IG_ID and "_owner_pk" not in media
    assert media["taken_at"].endswith("Z")
    feed = client.get(f"/api/v1/ig/users/{IG_ID}/feed", headers=profile.headers).json()["data"]
    assert [m["kind"] for m in feed["media"]] == ["photo", "reel"] and feed["next_max_id"] == "CURSOR2"
    reels = client.get(f"/api/v1/ig/users/{IG_ID}/reels", headers=profile.headers).json()["data"]
    assert [m["code"] for m in reels["media"]] == ["GR0501"]
    inbox = client.get("/api/v1/ig/inbox", headers=profile.headers).json()["data"]
    assert inbox[0]["thread_id"] == CONV_ID and inbox[0]["users"] == ["fan_1"]
    thread = client.get(f"/api/v1/ig/threads/{CONV_ID}", headers=profile.headers).json()["data"]
    assert [m["from"] for m in thread["messages"]] == [FAN_ID, "me"] and thread["reply_window_open"] is True
    assert "_recipient" not in thread
    me_by_name = client.get("/api/v1/ig/users/by-username/nova_test", headers=profile.headers).json()
    assert me_by_name["data"]["pk"] == IG_ID


# =========================================================================== tokens

def test_verify_refuses_a_token_of_another_account(admin, client, ctx, meta):
    profile = make_graph_profile(admin)
    meta.username = "someone_else"
    result = admin.post(f"/api/admin/profiles/{profile.id}/graph/verify").json()
    assert result["ok"] is False and result["code"] == "wrong_account" and "@someone_else" in result["message"]
    assert result["profile"]["graph"]["user_id"] is None
    meta.username = "nova_test"
    result = admin.post(f"/api/admin/profiles/{profile.id}/graph/verify").json()
    assert result["ok"] is True, result
    graph = result["profile"]["graph"]
    assert graph["user_id"] == IG_ID and graph["token_expires_at"] and graph["token_expires_estimated"] is True
    assert result["profile"]["account"]["username"] == "nova_test"


def test_verify_facebook_flavour_exchanges_and_finds_the_account(admin, client, ctx, meta):
    profile = make_graph_profile(admin, flavor="facebook")
    result = admin.post(f"/api/admin/profiles/{profile.id}/graph/verify").json()
    assert result["ok"] is True, result
    assert any(c.endswith("/oauth/access_token") for c in meta.calls()) and any(
        c.endswith("/me/accounts") for c in meta.calls())
    graph = result["profile"]["graph"]
    assert graph["user_id"] == IG_ID and graph["token_expires_estimated"] is False
    assert graph["token_expires_at"].startswith("2030-01-01")
    with ctx.session() as db:
        stored = ctx.secrets.decrypt(db.get(Profile, profile.id).graph_token)
    assert stored.startswith("EAAB-long-lived-")


def test_verify_unified_login_token_finds_the_shared_account(admin, client, ctx, meta, google, reel_mp4):
    """New Meta apps only offer Unified Login: a system user token, no Page, never exchanged."""
    meta.unified = True
    profile = make_graph_profile(admin, flavor="facebook")
    result = admin.post(f"/api/admin/profiles/{profile.id}/graph/verify").json()
    assert result["ok"] is True, result
    assert not any(c.endswith("/oauth/access_token") for c in meta.calls())  # fb_exchange_token is for user tokens
    assert any(c.endswith("/me/assigned_instagram_accounts") for c in meta.calls())
    graph = result["profile"]["graph"]
    assert graph["user_id"] == IG_ID and graph["token_never_expires"] is True
    assert result["profile"]["account"]["username"] == "nova_test"
    with ctx.session() as db:
        p = db.get(Profile, profile.id)
        assert ctx.secrets.decrypt(p.graph_token) == FB_TOKEN and p.graph_state["token_kind"] == "system_user"
    _age_token(ctx, profile.id, days=90)
    ctx.worker.tick()  # never expires: nothing to refresh, no failure
    assert admin.get(f"/api/admin/profiles/{profile.id}").json()["graph"]["token_refresh_error"] is None
    files = [("media", ("reel.mp4", reel_mp4, "video/mp4"))]
    post = submit_post(client, profile, kind="reel", files=files).json()
    assert _publish(admin, ctx, post["id"])["status"] == "published"
    assert meta.uploads and meta.published


def test_unified_login_token_with_expiry_is_only_warned_about(admin, client, ctx, meta, hooks):
    _channel(admin, ["profile.token_refresh_failed"])
    meta.unified = True
    meta.unified_expires_at = int((utcnow() + timedelta(days=60)).timestamp()) + 7200
    profile = make_graph_profile(admin, flavor="facebook")
    result = admin.post(f"/api/admin/profiles/{profile.id}/graph/verify").json()
    assert result["ok"] is True and any("cannot renew" in n for n in result["notes"]), result
    _age_token(ctx, profile.id, days=40)
    ctx.worker.tick()  # 60 days left: not due, even if "refreshed" long ago
    assert hooks.events() == []
    with ctx.session() as db:
        p = db.get(Profile, profile.id)
        p.graph_token_expires_at = utcnow() + timedelta(days=5)
        db.commit()
    ctx.worker.tick()
    assert hooks.events() == ["profile.token_refresh_failed"]
    assert not any(c.endswith("/oauth/access_token") for c in meta.calls())
    error = admin.get(f"/api/admin/profiles/{profile.id}").json()["graph"]["token_refresh_error"]
    assert "cannot be renewed" in error and "Meta App Dashboard" in error


def test_verify_unified_login_without_app_credentials_assumes_never(admin, client, ctx, meta):
    meta.unified = True
    profile = make_graph_profile(admin, flavor="facebook", graph={"app_id": "", "app_secret": None})
    result = admin.post(f"/api/admin/profiles/{profile.id}/graph/verify").json()
    assert result["ok"] is True, result
    assert result["profile"]["graph"]["token_never_expires"] is True
    assert any("never expire" in n for n in result["notes"])
    assert not any("/debug_token" in c for c in meta.calls())


def test_identify_reports_a_token_without_accounts(admin, client, ctx, meta):
    profile = make_graph_profile(admin, flavor="facebook")
    meta.errors[r"GET graph\.facebook\.com/v27\.0/me/accounts$"] = (400, {"message": "(#100) nope", "code": 100})
    meta.errors[r"GET graph\.facebook\.com/v27\.0/me$"] = (400, {"message": "(#100) nope", "code": 100})
    result = admin.post(f"/api/admin/profiles/{profile.id}/graph/verify").json()
    assert result["ok"] is False and "Unified Login" in result["message"] and "Facebook Page" in result["message"]


def _age_token(ctx, profile_id, days=31):
    with ctx.session() as db:
        p = db.get(Profile, profile_id)
        p.graph_state = dict(p.graph_state or {}) | {"refreshed_at": iso(utcnow() - timedelta(days=days))}
        db.commit()


def test_token_refresh_instagram_flavour(admin, client, ctx, meta):
    profile = make_graph_profile(admin)
    ctx.worker.tick()
    assert not any("refresh_access_token" in c for c in meta.calls())  # fresh token: nothing to do
    _age_token(ctx, profile.id)
    ctx.worker.tick()
    [call] = [r for r in meta.requests if r.url.path == "/refresh_access_token"]
    assert call.url.params["access_token"] == GRAPH_TOKEN
    with ctx.session() as db:
        p = db.get(Profile, profile.id)
        assert ctx.secrets.decrypt(p.graph_token).startswith("IGAAT-refreshed-")
        assert p.graph_token_expires_at > utcnow() + timedelta(days=59)
    me = client.get("/api/v1/ig/me", headers=profile.headers)
    assert me.status_code == 200 and meta.requests[-1].headers["Authorization"].startswith("Bearer IGAAT-refreshed-")


def test_token_refresh_facebook_flavour_and_expiry_rule(admin, client, ctx, meta):
    profile = make_graph_profile(admin, flavor="facebook")
    with ctx.session() as db:  # refreshed recently but expiring within 10 days
        p = db.get(Profile, profile.id)
        p.graph_token_expires_at = utcnow() + timedelta(days=5)
        db.commit()
    ctx.worker.tick()
    [call] = [r for r in meta.requests if r.url.path.endswith("/oauth/access_token")]
    assert call.url.params["fb_exchange_token"] == FB_TOKEN and call.url.params["client_id"] == "123456789012345"
    view = admin.get(f"/api/admin/profiles/{profile.id}").json()["graph"]
    assert view["token_refresh_error"] is None and view["token_expires_estimated"] is False


def test_token_refresh_failure_notifies_once_per_retry_window(admin, client, ctx, meta, hooks):
    _channel(admin, ["profile.token_refresh_failed", "profile.token_invalid"])
    profile = make_graph_profile(admin)
    _age_token(ctx, profile.id)
    meta.errors[r"refresh_access_token"] = (400, {"message": "Error validating access token", "code": 190})
    ctx.worker.tick()
    ctx.worker.tick()  # retried only after 12 hours
    assert len([r for r in meta.requests if r.url.path == "/refresh_access_token"]) == 1
    assert hooks.events() == ["profile.token_refresh_failed"]
    payload = json.loads(hooks.requests[0].content)
    assert payload["request"]["profile"] == "nova" and "Error validating" in payload["request"]["error"]
    assert payload["dashboard_url"] is None or payload["dashboard_url"].endswith(f"/#/profiles/{profile.id}")
    view = admin.get(f"/api/admin/profiles/{profile.id}").json()["graph"]
    assert "Error validating" in view["token_refresh_error"]
    assert admin.get("/api/admin/summary").json()["alerts"] == {"staging_reauth": False, "profile_tokens": 1}


def test_invalid_token_on_use_is_reported_once(admin, client, ctx, meta, hooks):
    _channel(admin, ["profile.token_invalid"])
    profile = make_graph_profile(admin)
    meta.errors[r"/v27\.0/me$"] = (400, {"message": "Session has expired", "code": 190, "error_subcode": 463})
    for _ in range(2):
        r = client.get("/api/v1/ig/me", headers=profile.headers)
        assert r.status_code == 503 and r.json()["code"] == "instagram_session"
    assert hooks.events() == ["profile.token_invalid"]
    view = admin.get(f"/api/admin/profiles/{profile.id}").json()
    assert "Session has expired" in view["graph"]["token_invalid"] and view["account"]["error"]


# =========================================================================== errors

def _resp(status, error=None, body=None):
    return httpx.Response(status, json=body if body is not None else {"error": error},
                          request=httpx.Request("GET", "https://graph.instagram.com/v27.0/me"))


@pytest.mark.parametrize("code", [4, 17, 32, 613])
def test_rate_limit_codes(code):
    with pytest.raises(RetryLater):
        raise_for_graph(_resp(400, {"message": "Too many calls", "code": code}), "x")


def test_error_mapping():
    with pytest.raises(TokenInvalid):
        raise_for_graph(_resp(401, {"message": "Invalid OAuth access token", "code": 190}), "x")
    with pytest.raises(RetryLater):
        raise_for_graph(_resp(429, body={}), "x")
    with pytest.raises(InstagramError) as info:
        raise_for_graph(_resp(400, {"message": "Unsupported post request", "code": 100, "error_subcode": 33,
                                    "fbtrace_id": "AbC"}), "comment")
    assert not isinstance(info.value, (RetryLater, TokenInvalid))
    assert str(info.value) == "comment: Unsupported post request (code 100, subcode 33, fbtrace_id AbC)"
    assert raise_for_graph(_resp(200, body={"id": "1"}), "x") == {"id": "1"}


def test_rate_limit_through_the_api(admin, client, ctx, meta):
    profile = make_graph_profile(admin)
    client.get("/api/v1/ig/me", headers=profile.headers)
    meta.errors[r"/comments$"] = (400, {"message": "Application request limit reached", "code": 4})
    r = client.get(f"/api/v1/ig/media/{OWN_MEDIA}/comments", headers=profile.headers)
    assert r.status_code == 429 and r.json()["code"] == "instagram_rate_limited"
