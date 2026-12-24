# AgentPostGate — design spec (v0.1)

A human review gate for Instagram accounts run by AI agents. Sibling of AgentMailSender: same stack
(FastAPI, SQLAlchemy/SQLite, no-build ES-module dashboard, strict CSP), same operator auth, API keys,
encrypted secrets, notification channels and Proxmox/Docker deployment.

The agent never holds the Instagram session. It talks to the gate with an API key:

```
agent (MCP) ──posts / actions / reads──▶ AgentPostGate ──(private app API)──▶ Instagram
                                           │   ▲
             inbound filter (prompt injection) │   │ operator reviews, edits, schedules
                                           ▼   │
                                       dashboard (Posts · Interactions · Quarantine · Calendar)
```

## 1. Concepts

- **Profile**: one Instagram account. Holds the Instagram session (encrypted), the expected
  username (the gate refuses to work if the session belongs to another account), an optional phone/app
  profile (device JSON; defaults in code), per-action policies and daily caps (shared by every agent that
  works on it), inbound-filter settings, the disclosure text every caption must contain (optional) and the
  notification mode (see §10).
- **Agent**: an AI agent with its own API keys, enabled on one or more profiles (all-or-nothing per
  profile). See §10.
- **Post request**: a Reel, carousel or photo submitted by the agent with a caption and a note for the
  reviewer. Operators can edit the caption and alt texts, pick the publication time, approve, request
  changes or reject. Approved posts are published by the scheduler at `scheduled_at` (or at once).
- **Action request**: an interaction (`like`, `unlike`, `follow`, `unfollow`, `comment`, `reply`, `dm`,
  `delete_comment`). Each type has a per-profile policy: `direct` (executed by the worker, within the
  daily cap), `review` (queued for an operator; text editable) or `off` (refused).
  Defaults: like/unlike/follow/unfollow → direct; comment/reply/dm/delete_comment → review.
- **Quarantine item**: third-party text (comment, DM, bio, caption, name, notification) that the inbound
  filter held back. The agent receives a placeholder instead of the text. Operators release or block it.
- **Reads** are proxied and unlimited (but paced like a person); every third-party text field passes the
  inbound filter.

## 2. Statuses

### Posts
| Status | Meaning |
| --- | --- |
| `pending` | Waiting for an operator. Editable. |
| `changes_requested` | Operator asked for a revision (`decision_comment`). Agent submits a new post with `supersedes`; the old one becomes `cancelled`. |
| `approved` | Scheduled for `scheduled_at` (UTC). Still editable; `unschedule` returns it to `pending`. |
| `publishing` | The worker is uploading it. |
| `published` | Live. `instagram = {media_id, code, url}`, `published_at`. Final. |
| `failed` | Publishing failed (`error`). Operator may retry (back to `approved`, now) or reject. A publish interrupted by a restart becomes `failed`, never retried automatically. |
| `rejected` | Refused. Final. |
| `cancelled` | Withdrawn by the agent (pending/changes_requested only), superseded, or profile deleted. Final. |

### Actions
`pending` (review) → `approved` (queued) → `executing` → `done` | `failed`; `pending` → `rejected` |
`cancelled`. Direct actions start at `approved`. Final: `done`, `rejected`, `cancelled` (and `failed` for
actions: operator may retry or reject).

### Quarantine
`held` → `released` (the agent sees the text, sanitized, with `released: true`) | `blocked` (placeholder
forever).

## 3. Inbound filter (`agentpostgate/inbound.py`)

```python
@dataclass
class Verdict:
    action: str            # "allow" | "hold"
    score: float           # 0..1
    reasons: list[str]     # codes, e.g. "override_instructions", "role_spoof", "invisible_chars",
                           # "tag_chars", "bidi_control", "encoded_payload", "tool_syntax",
                           # "secret_request", "exfil_link", "agent_targeting", "classifier"
    clean_text: str        # NFKC, invisible/bidi/tag characters removed, control chars stripped

class InboundFilter:
    def __init__(self, settings: dict, http: httpx.Client | None = None): ...
    def scan(self, text: str, *, source: str, author: str | None = None) -> Verdict: ...
```

Settings (per profile, `profile.inbound`): `enabled` (default true), `threshold` (default 0.6),
`classifier_mode` (`off` | `suspicious` = only when heuristics score ≥ 0.25 | `all`), `classifier_url`
(OpenAI-compatible base URL, e.g. `http://10.0.0.5:8080/v1`), `classifier_model`, `classifier_api_key`
(secret, optional), `classifier_timeout` (s, default 8), `fail_closed` (default false: if the classifier
fails, the heuristic verdict stands; if true, a suspicious text is held).
Heuristics cover English and Italian (plus generic tokens). Placeholder text returned to the agent:
`[held by AgentPostGate: possible prompt injection · quarantine <id>]`.

## 4. Agent API (`/api/v1`, `Authorization: Bearer apg_…`)

Errors: `{"detail", "code"}` with 4xx; `422` adds `errors`.

| Method and path | Description |
| --- | --- |
| `GET /profile` | Profile name, Instagram username, policies with caps and today's usage, disclosure, filter on/off. |
| `POST /posts` | `multipart/form-data`: `meta` (JSON, below), `media` (one or more files, in order), optional `cover`. `202` new post; `200` existing one for a repeated `idempotency_key`. |
| `GET /posts/{id}` · `GET /posts?status=&updated_since=&limit=&offset=` · `POST /posts/{id}/cancel` | |
| `POST /actions` | JSON `{type, media_id?, user_id?, thread_id?, comment_id?, text?, reason}`. Direct: waits up to ~25 s for the worker and returns the action (`done` or still `approved`); review: `202 pending`. `off` → `403`. Cap reached → `429 code=daily_cap`. |
| `GET /actions/{id}` · `GET /actions?status=&updated_since=` · `POST /actions/{id}/cancel` | |
| `GET /ig/me` | The connected account. |
| `GET /ig/users/by-username/{username}` · `GET /ig/users/{pk}` | Compact user. |
| `GET /ig/users/{pk}/feed?max_id=` · `/reels?max_id=` · `/followers?max_id=` · `/following?max_id=` | |
| `GET /ig/friendship/{pk}` · `GET /ig/media/{id}` · `GET /ig/media/{id}/comments?min_id=` | |
| `GET /ig/timeline?max_id=` · `GET /ig/notifications` · `GET /ig/inbox` · `GET /ig/threads/{id}` | |
| `GET /ig/search/users?q=` · `GET /ig/search/hashtags?q=` | |

Read responses: `{"data": …, "held": <number of fields replaced by placeholders>}`.

Post `meta`: `{kind: "reel"|"carousel"|"photo", caption, comment (required: note for the reviewer),
alt_texts?: [str|null] (one per media file; a reel has one, for the video), share_to_feed?: bool (reels, default true), auto_captions?: bool|null (reels; null = the profile's
`auto_captions`, default true), suggested_at?: ISO 8601,
slot?: str (free label, e.g. "mon-evening"), metadata?: {}, idempotency_key?: str, supersedes?: post id}`.

Validation on submit: reel = one MP4 (h264/hevc + aac, 3–180 s; ffprobe), cover optional (first frame
extracted with ffmpeg if missing); carousel = 2–20 images with the same aspect ratio (4:5 … 1.91:1);
photo = one image. Caption ≤ 2200 characters, ≤ 30 hashtags, must contain the profile's disclosure text
if set. Non-blocking problems go in `checks.warnings` (e.g. reel not 9:16).

Post (agent view): `id, status, final, kind, caption, caption_edited, alt_texts, scheduled_at,
published_at, instagram, comment, decision_comment, decided_by, error, metadata, slot, supersedes,
assets[{id, role, position, filename, content_type, size, width, height, duration}], checks,
created_at, updated_at`.

## 5. Operator API (`/api/admin`, session cookie + `X-CSRF-Token` on writes)

Auth, operators, settings, channels and API keys are as in AgentMailSender (`/api/auth/*`,
`/api/admin/operators`, `/api/admin/settings`, `/api/admin/channels`, `/api/admin/profiles/{id}/keys`).

| Method and path | Description |
| --- | --- |
| `GET /summary` | `{"posts": {"pending","approved","failed","changes_requested"}, "actions": {"pending","failed"}, "quarantine": {"held"}}` |
| `GET /posts?status=&q=&profile_id=&limit=&offset=` | `{"items": [PostListItem], "total", "counts": {status: n}}` |
| `GET /posts/{id}` | `PostDetail` |
| `PATCH /posts/{id}` | `{caption?, alt_texts?, scheduled_at? (ISO or null), auto_captions? (reels; null = profile default)}` — only `pending` / `approved` / `failed`. |
| `POST /posts/{id}/approve` | `{scheduled_at?: ISO or null (null = publish now), comment?}` → `approved`. |
| `POST /posts/{id}/request-changes` | `{comment}` (required) → `changes_requested`. |
| `POST /posts/{id}/reject` | `{comment?}` |
| `POST /posts/{id}/unschedule` | `approved` → `pending`. |
| `POST /posts/{id}/retry` | `failed` → `approved`, publish now. |
| `GET /posts/{id}/assets/{asset_id}` | The file (supports HTTP Range for video). |
| `GET /calendar?from=&to=` | `{"items": [{id, kind, status, date, date_kind ("scheduled"|"published"|"suggested"), caption_preview, thumb_url, slot, profile}]}` |
| `GET /actions?status=&profile_id=&limit=&offset=` · `GET /actions/{id}` | `{"items": [Action], "total", "counts"}` / `Action` |
| `PATCH /actions/{id}` | `{text}` (pending only). |
| `POST /actions/{id}/approve` · `POST /actions/{id}/reject {comment?}` · `POST /actions/{id}/retry` | |
| `GET /quarantine?status=&profile_id=&limit=&offset=` | `{"items": [QuarantineItem], "total", "counts"}` |
| `POST /quarantine/{id}/release` · `POST /quarantine/{id}/block` | |
| `GET/POST /profiles`, `GET/PUT/DELETE /profiles/{id}`, `POST /profiles/{id}/test` | `test` checks the session (returns the username). |

### Shapes

`PostListItem`: `{id, profile: {id, name}, status, kind, caption_preview, slot, scheduled_at,
suggested_at, published_at, thumb_url, media_count, caption_edited, created_at, updated_at}`

`PostDetail`: list item fields plus `{final, caption, caption_original, alt_texts, share_to_feed,
auto_captions, auto_captions_effective (reels: what publishing will send, else null),
comment, metadata, decided_by, decided_at, decision_comment, instagram, error, attempts, supersedes,
superseded_by, assets: [{id, role ("media"|"cover"), position, filename, content_type, size, width,
height, duration, url, generated}], checks: {warnings: [str]}, events: [{type, actor, message, created_at}],
previous}` — `previous` is null unless the post revises another: `{id, status, caption,
caption_edited_by_operator, alt_texts, decision_comment, decided_by, media_changed, cover_changed,
caption_changed, alt_texts_changed}` (media compared by SHA-256). A revision whose caption drops the
operator's saved edits of the previous version also gets a warning in `checks.warnings`.

`Action`: `{id, profile: {id, name}, type, status, final, policy, target: {media_id, media_code, user_id,
username, thread_id, comment_id}, context: {kind, author, text} | null, text, text_original,
text_edited, reason, decision_comment, decided_by, decided_at, result, error, executed_at, created_at,
updated_at, events}` — `context` is what the agent replies to, fetched by the gate (and filtered).

`QuarantineItem`: `{id, profile: {id, name}, status, source, ref: {media_id, comment_id, thread_id,
user_id}, author, text, score, reasons, seen_count, first_seen_at, last_seen_at, decided_by,
decided_at}` — `text` is the raw original; the dashboard must render it as plain text only.

`Profile`: `{id, name, description, enabled, instagram: {expected_username, session_set, device (object
or null), dry_run}, policies: {<type>: {mode, daily_cap}}, inbound: {enabled, threshold,
classifier_mode, classifier_url, classifier_model, classifier_key_set, classifier_timeout,
fail_closed}, required_disclosure, account: {username, pk, checked_at, error} | null, usage_today:
{<type>: n}, api_keys: [...], created_at, updated_at}`. On `PUT`, `instagram.session` and
`inbound.classifier_api_key` are write-only: omitted or `""` keeps the stored value, `null` clears it.

All timestamps are ISO 8601 UTC with `Z`. The dashboard shows them in the browser's time zone.

## 6. Notifications

Events: `post.created`, `post.published`, `post.failed`, `post.changes_requested`, `post.rejected`, `post.cancelled`,
`action.created` (review needed), `action.failed`, `quarantine.held`.

## 7. Worker

One background thread. Every 10 s: publish due `approved` posts (atomic `approved → publishing`, one at
a time per profile), then execute `approved` actions in creation order, per profile, keeping a random
25–70 s gap between two writes and the daily caps. Instagram calls for one account are serialized.
`dry_run` profiles simulate writes (no network) and record them as done with `result.dry_run = true`.

## 8. Agent wake-up

The gate never starts or calls the agent. The agent learns about decisions by polling
(`GET /api/v1/posts?status=...&updated_since=...`) from its own scheduled routines. Webhook channels exist
for humans; pointing one at an agent is possible but not part of the design, because a gate that can
trigger the agent becomes a path to it.

## 9. Published posts: changes and corrections

Instagram cannot replace the media of a live post. What the gate supports on a `published` post:

| Change `type` | Effect on Instagram | Needs |
| --- | --- | --- |
| `edit_caption` | New caption (same rules as at submission: length, hashtags, mentions, disclosure) | `text` |
| `archive` | Hidden from the profile (reversible) | post visibility `live` |
| `unarchive` | Visible again | visibility `archived` |
| `delete` | Deleted (Instagram keeps it 30 days in "Recently deleted", restorable only from the app) | `confirm: "delete"` from the operator |
| `pin_comment` | Posts a comment from the account and pins it (errata) | `text` |

`PostChange`: `{id, post_id, type, status, origin ("operator" | "agent" | "system"), requested_by, text,
text_original, text_edited, current_caption, reason, decision_comment, decided_by, decided_at, result,
error, executed_at, created_at, updated_at}`. Statuses as for actions: `pending` (agent proposals) →
`approved` → `executing` → `done` | `failed`; `pending` → `rejected` | `cancelled`. Operator changes start
`approved`. `current_caption` is the live caption when the change was created (diff base for
`edit_caption`). Executed by the worker like any write (pacing, no automatic retry, daily cap
`post_change` = 10). Dry-run profiles simulate them.

PostDetail adds `visibility` (`live` | `archived` | `deleted`, null if not published), `correction`
(null or `{status: "requested" | "answered" | "withdrawn", comment, requested_by, requested_at,
answered_at, answer: {kind: "change" | "post", id} | null}`) and `changes: [PostChange]`. PostListItem adds
`visibility`, `correction_status` and `pending_changes` (count).

**Correction requests.** The operator asks the agent to fix a published post (`request-correction`
with a comment). The agent answers with either a change proposal (`POST /api/v1/posts/{id}/changes`, usually
`edit_caption` or `pin_comment`) or a replacement post (`POST /api/v1/posts` with `supersedes` = the
published post). Either answer marks the correction `answered`. The agent may also propose changes on its
own (for example after a follower points out an error): they are always `pending`.

**Replacement.** A post that supersedes a published one goes through normal review. When it is published,
the gate queues an `archive` change (origin `system`) for the old post. The old post never gets cancelled.

Operator API (additions):

| Method and path | Description |
| --- | --- |
| `GET /post-changes?status=&profile_id=&limit=&offset=` | `{items: [PostChange + {post: PostListItem}], total, counts}` |
| `POST /posts/{id}/changes` | `{type, text?, reason?, confirm?}`: operator change, starts `approved`. |
| `PATCH /post-changes/{cid}` | `{text}` on a pending text change. |
| `POST /post-changes/{cid}/approve` | `{comment?, confirm?}` (`confirm: "delete"` required for `delete`). |
| `POST /post-changes/{cid}/reject` · `POST /post-changes/{cid}/retry` | |
| `POST /posts/{id}/request-correction` | `{comment}` (required). |
| `POST /posts/{id}/withdraw-correction` | |

`GET /summary` adds `post_changes: {pending, failed}` and `corrections: {requested}`.

Agent API (additions): `POST /posts/{id}/changes` `{type, text?, reason}` → `202 pending`;
`POST /posts/{id}/changes/{cid}/cancel`; `GET /posts?correction=requested`.

Notification events (additions): `post_change.created` (agent proposal waiting), `post_change.failed`.

Details:
- After a `done` `edit_caption`, `post.caption` is the live caption (and `caption_edited` becomes true);
  `PostChange.current_caption` stays the caption the change was based on.
- `reject` accepts `pending` and `failed` changes; `retry` only `failed`.
- The agent's `POST /posts/{id}/changes` and `.../cancel` return the post (`202` on creation) with its
  `changes` ordered oldest first, so the new proposal is the last item.
- Every change or correction event bumps `post.updated_at`, so `GET /posts?updated_since=` shows the agent
  the decisions on its proposals.
- `previous` also carries `correction_comment` and `correction_requested_by` (what the operator asked when
  the replaced post is a published one).

## 10. Agents, profiles and per-profile notifications

Operators (humans) see and decide on every profile. Agents are separate from profiles:

- `Agent`: `{id, name, description, enabled, profiles: [{id, name}], api_keys: [ApiKey], last_seen_at,
  created_at, updated_at}`. `name` matches `^[a-z0-9][a-z0-9_-]{0,63}$` (e.g. `atlas`, `nova`).
  API keys belong to the agent (shown once, stored hashed, revocable). A disabled agent's keys are refused.
- An agent enabled on a profile can do everything the agent API offers on it (posts, interactions, reads,
  proposals on published posts), within the profile's policies and its daily caps, which are shared by all
  the agents of that profile. There are no per-agent limits.
- Every post, interaction and post change records the agent: `agent: {id, name} | null` in all shapes
  (PostListItem, PostDetail, Action, PostChange). `null` for operator/system items; after the agent is
  deleted, `id` becomes null and `name` stays. History actors are `agent:<agent>@<profile>`.

**Choosing the profile (agent API).** Header `X-APG-Profile: <profile name>`.
- Endpoints that act on one profile (submit post, submit action, propose change, `GET /profile`, all
  `/ig/...` reads) use the header; when it is missing and the agent has exactly one profile, that one is
  used; with several: `400 profile_required` (the message lists the names). A profile the agent is not
  enabled on, or that does not exist, gives `403 profile_forbidden` (same answer for both). A disabled
  profile gives `403 profile_disabled`.
- Item endpoints (`GET /posts/{id}`, `/actions/{id}`, cancel, changes on a post) accept any item of any of
  the agent's profiles, header or not (404 otherwise).
- List endpoints (`GET /posts`, `GET /actions`) cover all the agent's profiles unless the header narrows
  them. Every item carries `profile: {id, name}`.
- New: `GET /api/v1/profiles` → `[{name, instagram_username, dry_run, enabled}]` for the agent's profiles
  (needs no header). `GET /api/v1/profile` also returns `agent: {name}`.

**Notifications per profile.** A channel with an empty `profile_ids` is *global*; one with profile IDs is a
*profile channel* of each of them. Each profile has `notify_mode`:
- `add` (default): its events go to the global channels and to its profile channels;
- `replace`: its events go only to its profile channels; the global ones stay silent for that profile.
Each channel still filters by its own `events`. In `replace` mode an event with no profile channel is not
notified: `Profile.notifications.uncovered_events` lists them so the dashboard can warn.

Operator API (changes):

| Method and path | Description |
| --- | --- |
| `GET /agents` · `POST /agents` | List / create. Body `{name, description, enabled, profile_ids: [int]}`. |
| `GET /agents/{id}` · `PUT /agents/{id}` · `DELETE /agents/{id}` | Same body. Deleting revokes its keys; its past items keep `agent.name`. |
| `POST /agents/{id}/keys` | `{label}` → `{key, api_key}` (key shown once). |
| `DELETE /agents/{id}/keys/{key_id}` | Revoke. |

The profile keys endpoints (`/profiles/{id}/keys`) are removed. `Profile` drops `api_keys` and gains
`agents: [{id, name, enabled}]`, `notify_mode` and `notifications: {mode, global_channels: int,
profile_channels: [{id, name, events}], uncovered_events: [str]}`. `ProfileIn` gains `notify_mode`
(`add` | `replace`). Settings → Notifications: a channel's profile filter reads as "Global (all
profiles)" when empty, else "Only for: …".
