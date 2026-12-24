from __future__ import annotations

import json
from datetime import timedelta

from agentpostgate.utils import iso, utcnow

from conftest import CAPTION, jpeg, png, submit_post


def test_api_key_is_required(client):
    assert client.get("/api/v1/profile").status_code == 401
    bad = client.get("/api/v1/profile", headers={"Authorization": "Bearer apg_000000000000_nope"})
    assert bad.status_code == 401


def test_profile_for_agent(client, agent):
    data = client.get("/api/v1/profile", headers=agent.headers).json()
    assert data["name"] == "nova"
    assert data["required_disclosure"] == "personaggio IA"
    assert data["policies"]["comment"] == {"mode": "review", "daily_cap": 20, "used_today": 0}
    assert data["policies"]["like"]["mode"] == "direct"


def test_submit_carousel_and_read_it_back(client, agent, hooks):
    r = submit_post(client, agent, slot="S1-wed", suggested_at=iso(utcnow() + timedelta(days=2)))
    assert r.status_code == 202, r.text
    post = r.json()
    assert post["status"] == "pending" and post["kind"] == "carousel" and post["slot"] == "S1-wed"
    assert [a["role"] for a in post["assets"]] == ["media"] * 3
    assert post["assets"][0]["width"] == 1080 and post["assets"][0]["height"] == 1350
    assert "url" not in post["assets"][0]  # admin-only
    assert client.get(f"/api/v1/posts/{post['id']}", headers=agent.headers).json()["id"] == post["id"]


def test_caption_rules(client, agent):
    r = submit_post(client, agent, caption="Senza dichiarazione")
    assert r.status_code == 422 and r.json()["code"] == "missing_disclosure"
    r = submit_post(client, agent, caption=CAPTION + " " + " ".join(f"#t{i}" for i in range(31)))
    assert r.json()["code"] == "too_many_hashtags"
    r = submit_post(client, agent, caption=CAPTION + "x" * 2200)
    assert r.json()["code"] == "caption_too_long"


def test_media_rules(client, agent):
    mixed = [("media", ("01.png", png(1080, 1350), "image/png")), ("media", ("02.png", png(1080, 1080), "image/png"))]
    assert submit_post(client, agent, files=mixed).json()["code"] == "invalid_media"
    one = [("media", ("01.png", png(), "image/png"))]
    assert submit_post(client, agent, files=one).status_code == 422  # carousel needs 2+
    assert submit_post(client, agent, kind="photo", files=one).status_code == 202
    junk = [("media", ("01.png", b"not an image", "image/png")), ("media", ("02.png", png(), "image/png"))]
    assert submit_post(client, agent, files=junk).json()["code"] == "invalid_media"
    wide = [("media", ("01.png", png(2000, 800), "image/png"))]
    warned = submit_post(client, agent, kind="photo", files=wide).json()
    assert any("Aspect ratio" in w for w in warned["checks"]["warnings"])
    assert submit_post(client, agent, kind="photo", files=one, alt_texts=["a", "b"]).status_code == 422


def test_reel_with_generated_cover(client, agent, reel_mp4):
    files = [("media", ("reel.mp4", reel_mp4, "video/mp4"))]
    r = submit_post(client, agent, kind="reel", files=files)
    assert r.status_code == 202, r.text
    post = r.json()
    roles = {a["role"]: a for a in post["assets"]}
    assert roles["media"]["duration"] > 3 and roles["media"]["width"] == 540
    assert roles["cover"]["generated"] is True
    assert any("first frame" in w for w in post["checks"]["warnings"])


def test_reel_with_cover(client, agent, reel_mp4):
    files = [("media", ("reel.mp4", reel_mp4, "video/mp4"))]
    post = submit_post(client, agent, kind="reel", files=files, cover=jpeg(540, 960)).json()
    cover = next(a for a in post["assets"] if a["role"] == "cover")
    assert cover["generated"] is False and cover["width"] == 540


def test_idempotency_and_cancel(client, agent):
    first = submit_post(client, agent, idempotency_key="d03")
    again = submit_post(client, agent, idempotency_key="d03")
    assert first.status_code == 202 and again.status_code == 200
    assert first.json()["id"] == again.json()["id"]
    post_id = first.json()["id"]
    cancelled = client.post(f"/api/v1/posts/{post_id}/cancel", headers=agent.headers).json()
    assert cancelled["status"] == "cancelled" and cancelled["final"] is True
    assert client.post(f"/api/v1/posts/{post_id}/cancel", headers=agent.headers).status_code == 409


def test_list_filters(client, agent):
    a = submit_post(client, agent).json()
    submit_post(client, agent).json()
    client.post(f"/api/v1/posts/{a['id']}/cancel", headers=agent.headers)
    listed = client.get("/api/v1/posts", params={"status": "cancelled"}, headers=agent.headers).json()
    assert [p["id"] for p in listed["items"]] == [a["id"]]
    assert client.get("/api/v1/posts", params={"status": "nope"}, headers=agent.headers).status_code == 422


def test_other_profiles_posts_are_invisible(client, admin, agent):
    from conftest import make_profile

    other = make_profile(admin, name="other", expected="other_account")
    post = submit_post(client, agent).json()
    assert client.get(f"/api/v1/posts/{post['id']}", headers=other.headers).status_code == 404


def test_meta_must_be_json(client, agent):
    r = client.post("/api/v1/posts", data={"meta": "{nope"}, files=[("media", ("a.png", png(), "image/png"))],
                    headers=agent.headers)
    assert r.status_code == 422
    r = client.post("/api/v1/posts", data={"meta": json.dumps({"kind": "story", "comment": "x"})},
                    files=[("media", ("a.png", png(), "image/png"))], headers=agent.headers)
    assert r.status_code == 422
