from __future__ import annotations

import hashlib
import hmac
import json

from conftest import make_profile, submit_post


def _channel(admin, **overrides):
    body = {"name": "hook", "type": "webhook", "config": {"url": "https://hooks.example.com/posts"},
            "events": ["post.created"]}
    body.update(overrides)
    response = admin.post("/api/admin/channels", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def test_webhook_is_signed_and_links_to_the_post(client, agent, admin, hooks):
    admin.put("/api/admin/settings", json={"dashboard_url": "https://review.example.com/"})
    channel = _channel(admin, config={"url": "https://hooks.example.com/posts", "signing_secret": "s3cret",
                                      "headers": '{"X-Team": "ops"}'})
    assert "signing_secret" not in channel["config"]
    assert sorted(channel["config"]["__secrets_set__"]) == ["headers", "signing_secret"]

    post_id = submit_post(client, agent).json()["id"]
    [call] = hooks.requests
    body = call.content
    expected = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    assert call.headers["X-AgentPostGate-Signature"] == expected
    assert call.headers["X-AgentPostGate-Event"] == "post.created"
    assert call.headers["X-Team"] == "ops"
    payload = json.loads(body)
    assert payload["dashboard_url"] == f"https://review.example.com/#/posts/{post_id}"
    assert payload["request"]["subject"] == "Carousel: La GPU è tua. #localai"
    assert payload["request"]["profile"] == "nova"


def test_discord_embed(client, agent, admin, hooks):
    _channel(admin, type="discord", config={"webhook_url": "https://discord.com/api/webhooks/1/abc",
                                            "mention": "@here"})
    submit_post(client, agent)
    [call] = hooks.requests
    assert str(call.url) == "https://discord.com/api/webhooks/1/abc"
    payload = json.loads(call.content)
    assert payload["content"].startswith("@here")
    embed = payload["embeds"][0]
    assert embed["title"] == "Carousel: La GPU è tua. #localai"
    assert {"name": "Profile", "value": "nova", "inline": True} in embed["fields"]


def test_events_and_profile_filters(client, agent, admin, hooks):
    other = make_profile(admin, name="other", expected="other_account")
    _channel(admin, events=["post.changes_requested"], profile_ids=[other.id])
    first = submit_post(client, agent).json()["id"]
    admin.post(f"/api/admin/posts/{first}/request-changes", json={"comment": "no"})
    assert hooks.requests == []

    second = submit_post(client, other).json()["id"]
    assert hooks.requests == []
    admin.post(f"/api/admin/posts/{second}/request-changes", json={"comment": "Rifai la slide 2."})
    [call] = hooks.requests
    payload = json.loads(call.content)
    assert payload["event"] == "post.changes_requested"
    assert payload["request"]["decision_comment"] == "Rifai la slide 2."


def test_action_and_failure_events(client, agent, admin, hooks, ctx, ig):
    _channel(admin, events=["action.created", "post.failed"])
    client.post("/api/v1/actions", json={"type": "comment", "media_id": "3000_99", "text": "ciao", "reason": "r"},
                headers=agent.headers)
    post_id = submit_post(client, agent).json()["id"]
    admin.post(f"/api/admin/posts/{post_id}/approve", json={})
    ig.fail_configure = True
    ctx.worker.tick()
    events = [json.loads(r.content)["event"] for r in hooks.requests]
    assert events == ["action.created", "post.failed"]
    failed = json.loads(hooks.requests[1].content)["request"]
    assert "Missing info" in failed["error"]


def test_failures_are_recorded_on_the_channel(client, agent, admin, hooks):
    channel = _channel(admin)
    hooks.status = 500
    submit_post(client, agent)
    state = admin.get(f"/api/admin/channels/{channel['id']}").json()
    assert state["last_status"] == "error"
    assert "HTTP 500" in state["last_error"]

    hooks.status = 200
    result = admin.post(f"/api/admin/channels/{channel['id']}/test").json()
    assert result["ok"] is True
    assert admin.get(f"/api/admin/channels/{channel['id']}").json()["last_status"] == "ok"


def test_body_template_escapes_json(client, agent, admin, hooks):
    _channel(admin, config={"url": "https://hooks.example.com/teams",
                            "body_template": '{"text": "{{headline}}: {{subject}} by {{profile}}"}'})
    submit_post(client, agent, caption='Say "hello" \\ goodbye\n\nNova è un personaggio IA.')
    payload = json.loads(hooks.requests[0].content)
    assert payload == {"text": 'New post awaiting review: Carousel: Say "hello" \\ goodbye by nova'}


def test_channel_validation(admin):
    assert admin.post("/api/admin/channels", json={"name": "x", "type": "pigeon"}).status_code == 422
    assert admin.post("/api/admin/channels", json={"name": "x", "type": "webhook", "config": {}}).status_code == 422
    bad_event = admin.post("/api/admin/channels", json={"name": "x", "type": "webhook",
                                                        "config": {"url": "https://a.example"}, "events": ["nope"]})
    assert bad_event.status_code == 422
    bad_json = admin.post("/api/admin/channels", json={"name": "x", "type": "webhook",
                                                       "config": {"url": "https://a.example", "headers": "{not json"}})
    assert bad_json.status_code == 422


def test_telegram_slack_and_ntfy_payloads(client, agent, admin, hooks):
    _channel(admin, name="tg", type="telegram", config={"bot_token": "123:abc", "chat_id": "-100", "thread_id": 7})
    _channel(admin, name="slack", type="slack", config={"webhook_url": "https://hooks.slack.com/services/T/B/X"})
    _channel(admin, name="ntfy", type="ntfy", config={"topic": "posts", "access_token": "tok"})
    submit_post(client, agent, caption="<b>Offer</b> & more\n\nNova è un personaggio IA.")
    calls = {req.url.host: req for req in hooks.requests}

    telegram = json.loads(calls["api.telegram.org"].content)
    assert calls["api.telegram.org"].url.path == "/bot123:abc/sendMessage"
    assert "&lt;b&gt;Offer&lt;/b&gt; &amp; more" in telegram["text"]
    assert telegram["message_thread_id"] == 7

    slack = json.loads(calls["hooks.slack.com"].content)
    assert "&lt;b&gt;Offer&lt;/b&gt; &amp; more" in slack["blocks"][0]["text"]["text"]

    ntfy = calls["ntfy.sh"]
    assert ntfy.headers["Authorization"] == "Bearer tok"
    assert json.loads(ntfy.content)["topic"] == "posts"
