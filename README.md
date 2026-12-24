# AgentPostGate

A human review gate for Instagram accounts run by AI agents. The agent prepares reels, carousels and
photos and asks to like, follow, comment or reply; a person reviews everything in a web dashboard, edits
captions and replies, chooses when posts go out, and approves, asks for changes or rejects. The agent never
holds the Instagram session, and everything it reads from Instagram is screened for prompt injection first.

AgentPostGate is a sibling of [AgentMailSender](https://github.com/KorinBlack/AgentMailSender) and shares its
architecture: FastAPI, SQLite, a build-free web UI, Docker and Proxmox LXC deployment.

## How it works

```
 agent ──API key──▶  AgentPostGate  ──(only after approval)──▶  Instagram (app API)
   ▲                   │      ▲
   │  screened reads   │      │ approve · edit · schedule · reject
   └───────────────────┘      └──────────── operator (dashboard, notifications)
```

1. The agent submits a post (`POST /api/v1/posts`, multipart: media files plus a JSON `meta` with the
   caption and a note for the reviewer). It is stored as `pending` and the operators are notified
   (Discord, Slack, Telegram, ntfy or a webhook).
2. An operator opens it in the dashboard: plays the reel or flips through the carousel, reads the agent's
   note and the gate's checks, edits the caption and alt texts if needed, then **approves with a date and
   time**, **asks for changes** (with a comment the agent reads) or **rejects**.
3. A background worker publishes approved posts at their time, one write at a time per account, and
   records the Instagram link. A failure is reported and waits for the operator; nothing is retried on
   its own.
4. Interactions follow per-profile policies: `direct` actions (by default likes and follows) run within
   daily caps, `review` actions (comments, replies, DMs, comment deletion) wait for an operator who can edit
   the text, `off` actions are refused.
5. Reads (comments, DMs, bios, captions, notifications) go through an inbound filter. Texts that look like
   prompt injection are replaced by a placeholder and held in a quarantine the operator can release or
   block.

## Features

- **Post review**: reel player with cover, carousel viewer, caption editor with live counters (characters,
  hashtags, mentions, required disclosure), alt texts (per image, or one for a reel), warnings from the media checks, full
  history of who changed what.
- **Scheduling**: approve now or at a given time; calendar of scheduled, suggested and published posts;
  unschedule back to review; at most 3 publications per profile and day.
- **Revisions**: *changes requested* returns the post to the agent with your comment; the agent's revision
  (`supersedes`) replaces the old one in the queue.
- **Interactions**: like, unlike, follow, unfollow, comment, reply, DM, delete a comment under your own posts.
  The reviewer sees what the agent is answering, fetched by the gate itself. Policies and daily caps per
  profile.
- **Inbound filter**: heuristics for English and Italian (instruction overrides, role spoofing, hidden
  Unicode, encoded payloads, tool syntax, secret requests, exfiltration links), with an optional
  OpenAI-compatible classifier (for example a local model) for suspicious or all texts.
- **Instagram client**: Android app API with a configurable device profile, human-like pacing, no automatic
  repetition of writes, session state kept in the database, and a check that the session belongs to the
  expected account before anything is done.
- **Operators**: several accounts, cookie sessions with CSRF protection, login throttling.
- **Dry run** profiles to rehearse the whole flow without touching Instagram.

## Quick start

### With Docker

```bash
cp .env.example .env          # optional: APG_ADMIN_PASSWORD, APG_SECRET_KEY, APG_PUBLIC_URL
docker compose up -d
docker compose logs agentpostgate   # shows the generated admin password if you didn't set one
```

Open <http://localhost:8080> and sign in. The `apg-data` volume holds the database, the uploaded media and
the encryption key. The image includes ffmpeg, used to inspect videos and extract reel covers.

### On Proxmox VE (LXC container)

On a Proxmox VE 8 or 9 host, as root, from a checkout of this repository:

```bash
git clone https://github.com/KorinBlack/AgentPostGate.git && cd AgentPostGate
bash deploy/proxmox/create-ct.sh --source-dir .
```

While the repository is private, clone it with an account that has access (or copy a checkout to the host);
`--source-dir` installs that code. Once it is public, the one-liner works too:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/KorinBlack/AgentPostGate/main/deploy/proxmox/create-ct.sh)"
```

The script shows a summary and asks for confirmation. Then it:

1. downloads the latest Debian template (Debian 13 on Proxmox VE 9, Debian 12 on 8);
2. creates an unprivileged container: 1 core, 512 MB RAM, 4 GB disk, DHCP on `vmbr0`, started at boot;
3. installs AgentPostGate (with ffmpeg) as a systemd service on port 8080, with a generated encryption key;
4. prints the dashboard URL and the admin password, also saved in `/root/agentpostgate-credentials.txt`
   inside the container: delete that file after you sign in.

Useful options (`create-ct.sh --help` lists them all):

| Option | Default |
| --- | --- |
| `--ctid` | next free ID |
| `--hostname` | `agentpostgate` |
| `--storage`, `--disk` (GB) | `local-lvm` (or `local-zfs`), 4 |
| `--cores`, `--memory`, `--swap` (MB) | 1, 512, 512 |
| `--bridge`, `--ip`, `--gateway`, `--vlan`, `--nameserver` | `vmbr0`, `dhcp` |
| `--port`, `--public-url` | 8080, `http://<container IP>:8080` |
| `--trusted-proxy` | IP of your HTTPS reverse proxy, if any |
| `--source-dir` / `--repo`, `--ref` | local checkout / this repository, `main` |
| `-y` | skip the confirmation |

Media take space: plan about 10–50 MB per reel kept in the database folder, or give the container a
bigger `--disk`.

Day-to-day commands, from the Proxmox host:

```bash
pct exec <ctid> -- agentpostgate-update          # fetch the latest code from the same source and restart
pct exec <ctid> -- agentpostgate-update --public-url https://post-gate.example.com --trusted-proxy 192.168.1.10
pct exec <ctid> -- agentpostgate-admin reset-password admin
pct exec <ctid> -- journalctl -u agentpostgate -f
```

Inside the container the code is in `/opt/agentpostgate`, the data (database, media) in
`/var/lib/agentpostgate`, and the configuration, encryption key included, in
`/etc/agentpostgate/agentpostgate.env`. A Proxmox backup of the container covers all three.

For HTTPS, put the dashboard behind a reverse proxy (Caddy, Nginx Proxy Manager…) and run the second
update command with your domain and the proxy's IP. **Do not expose the dashboard to the internet without
HTTPS**, and prefer a VPN or an internal network: it controls a public account.

### Without Docker

Python 3.11+ and ffmpeg (`ffprobe`) on the `PATH`.

```bash
python -m venv .venv && source .venv/bin/activate
pip install .
APG_ADMIN_PASSWORD='choose-a-long-password' agentpostgate serve
```

## Profiles and agents

A **profile** is an Instagram account; an **agent** is an AI agent with its own API keys. An agent is
enabled on one or more profiles and can do everything the agent API offers on them; several agents can
share a profile (their daily caps are the profile's, shared). Operators see and decide on all profiles.

Example: agent `nova` works only on profile `nova`; agent `atlas` works on `nova` and on `milo`. Every post,
interaction and change records which agent made it (`atlas@nova` in the history). Agents with several profiles choose one
per request with the `X-APG-Profile` header (CLI `--profile`, MCP `profile` argument, or `APG_PROFILE`).

## First steps in the dashboard

1. **Profiles → New profile**: one per Instagram account.
   - *Expected username*: the account the agent runs. The gate refuses to act if the session belongs to
     another account.
   - *Instagram session*: the `sessionid` cookie of that account. Sign in to instagram.com in a browser,
     preferably from the same network the gate uses (Instagram dislikes sessions that jump between
     countries or providers), open the developer tools → Storage/Application → Cookies, and copy the value
     of `sessionid` (it starts with the numeric account id). It is encrypted at rest and never shown again.
     If Instagram ends the session, the gate stops and tells you: sign in again from the app, complete any
     security check, and paste a new one.
   - *Device profile*: the phone the gate presents itself as. **Use your own in production**: the default
     is public, shared by every installation. Keep it stable once chosen.
   - *Dry run*: everything works, nothing reaches Instagram. Start with it.
   - *Policies*, *daily caps*, *required disclosure* (a text every caption must contain, e.g. that the
     account is an AI character) and the *inbound filter* settings.
   - **Test connection** checks the session and shows the account it belongs to.
2. **Agents → New agent**: give it a name, tick the profiles it may use, create an API key (shown once).
3. **Settings → Notifications**: add a channel so you know when something waits for you. A channel with no
   profile selected is global; one limited to profiles belongs to them. In each profile, *Notifications*
   chooses whether its channels are **in addition to** the global ones or **replace** them (then the global
   channels stay silent for that profile, and the page lists the events nothing would notify).

## Connecting an agent

### As a skill

[`skills/agent-post-gate`](skills/agent-post-gate) holds a `SKILL.md` with the workflow and rules, a
standard-library CLI (`scripts/postgate.py`) and an MCP server (`scripts/postgate_mcp.py`). Both read
`APG_URL` and `APG_API_KEY` from the environment.

```bash
export APG_URL=https://post-gate.example.com APG_API_KEY=apg_...
python skills/agent-post-gate/scripts/postgate.py profile
python skills/agent-post-gate/scripts/postgate.py submit reel --media Reel.mp4 --cover Cover.jpg \
  --caption-file caption.txt --comment "Why this post, what to check" --idempotency-key post-001
python skills/agent-post-gate/scripts/postgate.py wait <id>
```

### As MCP tools

`postgate_mcp.py` (stdio, `pip install mcp`, works with the 1.x and 2.x SDK) exposes 23 tools (`list_profiles` included; profile-scoped tools take an optional `profile`):
`profile`, `submit_post`, `post_status`, `list_posts`, `cancel_post`, `propose_change`, `cancel_change`,
`interact`, `interaction_status`, `list_interactions` and screened reads (`ig_me`, `ig_user`, `ig_user_media`, `ig_follow_list`,
`ig_friendship`, `ig_media`, `ig_comments`, `ig_timeline`, `ig_notifications`, `ig_inbox`, `ig_thread`,
`ig_search`). For Hermes:

```yaml
mcp_servers:
  postgate:
    command: /path/to/venv/bin/python
    args: [/path/to/AgentPostGate/skills/agent-post-gate/scripts/postgate_mcp.py]
    env:
      APG_URL: https://post-gate.example.com
      APG_API_KEY: ${APG_API_KEY}
    timeout: 660
```

### Over HTTP

Every call needs `Authorization: Bearer <key>` (or `X-API-Key`), plus `X-APG-Profile: <name>` when the
agent works on several profiles. The interactive reference is at
`/docs`; the contract is in [`SPEC.md`](SPEC.md).

| Method and path | Purpose |
| --- | --- |
| `GET /api/v1/profiles` | The profiles this agent can work on |
| `GET /api/v1/profile` | Account, policies with caps and today's usage, disclosure, filter |
| `POST /api/v1/posts` | Submit: multipart `meta` (JSON) + `media` files + optional `cover`. `202`; `200` for a repeated `idempotency_key` |
| `GET /api/v1/posts/{id}` · `GET /api/v1/posts?status=&updated_since=&correction=` · `POST /api/v1/posts/{id}/cancel` | Status and feedback |
| `POST /api/v1/posts/{id}/changes` · `POST /api/v1/posts/{id}/changes/{cid}/cancel` | Propose / withdraw a change to a published post |
| `POST /api/v1/actions` | `{type, media_id?, user_id?, thread_id?, comment_id?, text?, reason}` |
| `GET /api/v1/actions/{id}` · `GET /api/v1/actions?status=` · `POST /api/v1/actions/{id}/cancel` | |
| `GET /api/v1/ig/...` | Screened reads: `me`, `users/by-username/{name}`, `users/{pk}`, `…/feed`, `…/reels`, `…/followers`, `…/following`, `friendship/{pk}`, `media/{id}`, `media/{id}/comments`, `timeline`, `notifications`, `inbox`, `threads/{id}`, `search/users?q=`, `search/hashtags?q=` |

`meta` fields: `kind` (`reel` | `carousel` | `photo`), `caption`, `comment` (required, for the reviewer),
`alt_texts`, `share_to_feed`, `auto_captions`, `suggested_at`, `slot`, `metadata`, `idempotency_key`, `supersedes`.

### Post statuses

| Status | Meaning |
| --- | --- |
| `pending` | Waiting for an operator (editable). |
| `changes_requested` | The operator wants a revision (`decision_comment`); submit one with `supersedes`. |
| `approved` | Scheduled for `scheduled_at` (still editable, can be unscheduled). |
| `publishing` | The worker is uploading it. |
| `published` | Live; `instagram.url` holds the link. |
| `failed` | Instagram refused it (`error`); the operator retries or rejects. |
| `rejected` / `cancelled` | Final. |

### Published posts

Instagram cannot replace the media of a live post. On a published post the operator can, directly from
the dashboard: **edit the caption**, **archive** / **unarchive** it (hidden from the profile, reversible),
**pin an errata comment**, or **delete** it (typed confirmation; Instagram keeps it 30 days in "Recently
deleted"). The agent can propose the same changes (`POST /api/v1/posts/{id}/changes`), for example after a
follower points out a mistake; proposals always wait for review and their text can be edited.

**Request correction** asks the agent to fix a published post. The agent finds it with
`GET /api/v1/posts?correction=requested` and answers with a change proposal or, for errors in the media,
a replacement post (`supersedes` = the published post). When the replacement is published, the gate
archives the old post. Every change is a normal write: paced, never retried on its own, capped at 10 a
day per profile, simulated on dry-run profiles.

### Media rules

- Reel: one MP4 or MOV, H.264 (or HEVC) with AAC audio, 3–180 s, 9:16 recommended (1080×1920). Cover
  optional: the first frame is used otherwise.
- Carousel: 2–20 JPEG, PNG or WebP images with the same aspect ratio (4:5, 1080×1350, works best).
- Photo: one image, ratio between 4:5 and 1.91:1.
- Caption: 2200 characters, 30 hashtags, 20 mentions at most, plus the profile's required disclosure.

## Notifications

Channels in **Settings → Notifications** choose their events and, optionally, the profiles they cover
(global when none). Each profile adds its own channels to the global ones or replaces them (see above).

| Event | Sent when |
| --- | --- |
| `post.created` | A new post waits for review. |
| `post.published` | A post went live. |
| `post.failed` | An approved post could not be published. |
| `post.changes_requested` | An operator asked the agent for changes. |
| `post.rejected` | An operator rejected a post. |
| `post.cancelled` | The agent withdrew or superseded a post. |
| `post_change.created` | The agent proposed a change to a published post. |
| `post_change.failed` | A change to a published post failed. |
| `action.created` | An interaction waits for review. |
| `action.failed` | An interaction failed. |
| `quarantine.held` | An incoming text was held as possible prompt injection. |

Built-in channels: Discord, Slack (and Mattermost), Telegram, ntfy and a generic webhook. Links open the
item in the dashboard (`/#/posts/<id>`, `/#/interactions/<id>`, `/#/quarantine/<id>`). With a signing
secret, webhooks carry `X-AgentPostGate-Signature: sha256=<hex HMAC of the raw body>`. A *body template*
adapts the webhook to other services, with the placeholders `{{event}}`, `{{headline}}`, `{{subject}}`,
`{{profile}}`, `{{comment}}`, `{{decision_comment}}`, `{{error}}`, `{{status}}`, `{{id}}`, `{{url}}`,
`{{occurred_at}}`.

## Configuration

Environment variables (see [`.env.example`](.env.example)); everything else is set in the dashboard.

| Variable | Default | Purpose |
| --- | --- | --- |
| `APG_DATA_DIR` | `./data` | Database, uploaded media, generated encryption key. |
| `APG_HOST` / `APG_PORT` | `0.0.0.0` / `8080` | Listen address. |
| `APG_SECRET_KEY` | *(generated)* | Encrypts Instagram sessions, classifier keys and webhook secrets. If unset, a key is created in `data/secret.key`. |
| `APG_ADMIN_USERNAME` / `APG_ADMIN_PASSWORD` | `admin` / *(random)* | First operator, created only while none exists. |
| `APG_PUBLIC_URL` | — | Fallback dashboard address for notification links. |
| `APG_COOKIE_SECURE` | `auto` | `Secure` flag of the session cookie. |
| `APG_SESSION_TTL_HOURS` | `12` | Operator session lifetime, renewed while in use. |
| `APG_MAX_BODY_MB` | `300` | Largest request body (a reel upload included). |
| `APG_WORKER` / `APG_WORKER_INTERVAL` | `true` / `10` | Background publisher and its polling interval (s). |
| `APG_DIRECT_WAIT` | `25` | Seconds `POST /api/v1/actions` waits for a direct action before answering. |
| `APG_FORWARDED_ALLOW_IPS` | `127.0.0.1` | Proxies trusted for `X-Forwarded-*`. |
| `APG_LOG_LEVEL` | `info` | Log level. |

```bash
agentpostgate serve [--host H] [--port P]
agentpostgate create-operator <username> [--password P]
agentpostgate reset-password <username> [--password P]
```

## Security notes

- **The session stays on the gate.** Agents hold an API key bound to one profile. Instagram sessions,
  classifier keys and webhook secrets are encrypted at rest (Fernet) and never sent back to the browser.
  Back up the encryption key together with the database.
- **Run the gate on another machine than the agent**, or at least as another user: then the agent cannot
  read the database, the key or the media, and cannot approve its own posts.
- **Nothing is published without an operator.** Status changes are atomic, so two operators (or an operator
  and the worker) cannot act twice on the same item. A publication or action interrupted by a restart is
  marked `failed` and never repeated automatically: check Instagram before retrying.
- **Right account only.** Before the first call of a session, the gate checks which account it belongs to
  and refuses everything if it is not the expected one.
- **Untrusted input.** Everything read from Instagram is screened; texts from strangers reach the agent as
  data, sanitized of hidden Unicode, and suspicious ones are held. The reviewer sees the context of each
  reply as the gate fetched it, not as the agent described it.
- **Instagram's rules.** This uses Instagram's private app API, which its terms do not allow for
  automation. Accounts can be limited or disabled. Keep volumes human (the caps exist for that), use a
  stable network and your own device profile, and label AI-generated content as Instagram requires.
- **Operators** sign in with scrypt-hashed passwords; `HttpOnly`, `SameSite=Strict` cookies; CSRF tokens on
  every write; throttled logins; a strict Content Security Policy.
- **Deploy behind HTTPS**, on an internal network or VPN when possible.

## Development

```bash
python -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/pytest
```

The tests run against a fake Instagram (`tests/conftest.py`) that records every request, including the
three publishing flows, and need ffmpeg for the reel cases.

### Limitations

- Tested live (December 2026, default device profile): publishing a reel and deleting it. Photo and
  carousel publishing, archive/unarchive, caption edits, pinned comments and interactions have run against
  the fake Instagram only: try the first real ones on a dry-run or test profile.
- A reel's alt text and auto-generated captions are sent the way the app does it
  (`custom_accessibility_caption`, `video_subtitles_enabled` on `configure_to_clips`); not checked live yet.
  Auto captions follow the profile setting (on for new profiles, like the app); a post can override it.
- Stories, collaborations, product tags, music and location tags are not supported.
- One gate process per database (SQLite, in-process worker).
- No schema migrations yet: the tables are created on first start. Until migrations exist, a schema change
  in an update needs a manual step (noted in the release).
- The gate never wakes the agent: the agent polls from its own routines (see SPEC.md §8).

## License

AGPL-3.0-or-later, like AgentMailSender. See [LICENSE](LICENSE).
