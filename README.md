# AgentPostGate

A human review gate for Instagram accounts run by AI agents. The agent prepares reels, carousels and
photos and asks to like, follow, comment or reply; a person reviews everything in a web dashboard, edits
captions and replies, chooses when posts go out, and approves, asks for changes or rejects. The agent never
holds the Instagram session or token, and everything it reads from Instagram is screened for prompt injection
first. Each account talks to Instagram either through the app API with a logged-in session or through Meta's
official Instagram Platform API with an access token, chosen per profile.

AgentPostGate is a sibling of [AgentMailSender](https://github.com/KorinBlack/AgentMailSender) and shares its
architecture: FastAPI, SQLite, a build-free web UI, Docker and Proxmox LXC deployment.

## How it works

```
 agent ──API key──▶  AgentPostGate  ──(only after approval)──▶  Instagram (app API or official API)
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
- **Official Instagram API** as an alternative per profile, with Instagram Login or Facebook Login, media
  staged on Google Drive only while Meta fetches them, automatic token refresh and the AI label. See
  [Official Instagram API backend](#official-instagram-api-backend).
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

On a Proxmox VE 8 or 9 host, as root:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/KorinBlack/AgentPostGate/main/deploy/proxmox/create-ct.sh)"
```

Or from a checkout you have reviewed (`--source-dir` installs exactly that code):

```bash
git clone https://github.com/KorinBlack/AgentPostGate.git && cd AgentPostGate
bash deploy/proxmox/create-ct.sh --source-dir .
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
   - *Connection*: **Instagram app API** (a logged-in session, everything below) or **Official Instagram
     API** (an access token; see [Official Instagram API backend](#official-instagram-api-backend) for its
     fields and setup). New profiles start with `APG_IG_BACKEND` (`app` by default).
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

## Official Instagram API backend

Besides the app API, a profile can use Meta's official [Instagram Platform
API](https://developers.facebook.com/docs/instagram-platform) (Graph API, version `v27.0`, changeable with
`APG_GRAPH_API_VERSION`). It needs an Instagram **professional** account (Business or Creator) and a Meta app,
and it does less than the app API, but it is the way Meta allows automation. Choose it per profile with
**Connection → Official Instagram API**; `APG_IG_BACKEND=graph` makes it the default for new profiles.
Existing profiles keep the app API until you switch them. Switching does not touch queued items: posts and
interactions already approved run through the profile's connection at the time they run.

Two login flavours, also chosen per profile. Meta now offers new apps only **Unified Login** ("API setup with
Unified login"), which the gate handles in the `graph.facebook.com` flavour:

| | Instagram Login | Facebook Login for Business / Unified Login |
| --- | --- | --- |
| API host | `graph.instagram.com` | `graph.facebook.com` |
| Facebook Page | not needed | Unified Login: not needed; Facebook Login: the Instagram account must be connected to a Page |
| Token | long-lived Instagram user token (60 days), refreshed by the gate | Unified Login: system-user token, never expires by default; Facebook Login: user token, which the gate exchanges for a long-lived one and refreshes (needs the Meta app id and secret) |
| Reel video | fetched by Meta from a staged public URL | uploaded directly to Meta (resumable upload) |
| Photos, carousels, reel covers | staged public URL | staged public URL |
| Delete a published post | no | yes |

**What works**: publishing photos, carousels and reels (JPEG conversion is automatic; alt texts for photos and
carousel images; the AI label, see below), comments, replies, deleting comments under your own posts, DMs
**within 24 hours of the person's last message** (outside the window the request is refused with
`messaging_window_closed`), and the reads `me`, the account's own profile, posts and reels, `media/{id}`,
`media/{id}/comments`, `inbox` and `threads/{id}`, all screened by the inbound filter as usual.

**What does not exist in the official API**, refused with HTTP 409 `unsupported_by_backend` (requests are
refused at submit, never queued): likes and unlikes, follows and unfollows, other accounts' profiles and posts,
follower and following lists, friendship status, the home timeline, the notifications feed, user and hashtag
search, caption edits, archive and unarchive, pinned comments (an errata becomes a plain comment), alt text
on reels and auto-generated captions. A replacement post (`supersedes`) is published but the old post cannot
be archived: the history says so. The agent API's `GET /api/v1/profile` lists `backend` and the available
action, change and read types, so agents can adapt; the dashboard greys out policies that cannot apply.

**AI label**: each profile on the official API has *Label posts as AI-generated* (on by default), sent as
`is_ai_generated` on the post (on the album only for carousels).

**Limits**: Meta allows 100 API-published posts per account in 24 hours; the gate checks
`content_publishing_limit` before staging anything. Containers are polled every `APG_GRAPH_POLL_INTERVAL`
seconds (15) for up to `APG_GRAPH_POLL_TIMEOUT` (600). Meta's error code 190 (token invalid) fails the request,
is shown on the profile and is notified once with `profile.token_invalid`; codes 4, 17, 32, 613 and HTTP 429
are reported as rate limits; writes are never retried on their own.

### Meta app and token

Do this with the Meta account that manages the Instagram account. An app in development mode is enough for
accounts that have a role on the app (no App Review, Standard Access).

**Instagram Login**

1. On [Meta for Developers](https://developers.facebook.com/apps) create an app (type *Business*, use case
   *Manage messaging and content on Instagram*). This adds the product **Instagram › API setup with
   Instagram login**.
2. Make sure the Instagram account is a professional account, and give it a role on the app if the setup
   page asks for it (*App roles*).
3. In **API setup with Instagram login › Generate access tokens**, add the Instagram account, sign in to it
   and grant the permissions `instagram_business_basic`, `instagram_business_content_publish`,
   `instagram_business_manage_comments` and `instagram_business_manage_messages`. Copy the generated token
   (long-lived, 60 days).
4. In the gate: profile → *Connection* **Official Instagram API**, *Login flavour* **Instagram Login**, set
   the *Expected username*, paste the token, **Save**, then **Verify token**. Verify checks which account the
   token works for, refuses it if it is not the expected one, and stores the account id.

**Unified Login** (the only setup offered to new Meta apps)

1. On [Meta for Developers](https://developers.facebook.com/apps) create an app owned by a business portfolio,
   use case *Manage messaging and content on Instagram*. The Instagram professional account must belong to the
   same business portfolio. Note the **App ID** and **App secret** (App settings › Basic).
2. **Use cases › Manage messaging & content on Instagram › Customize › API setup with Unified login**:
   - *Configure your app*: **Create new configuration** (you can drop the ads permissions; the gate needs
     `instagram_basic`, `instagram_content_publish`, `instagram_manage_comments`, `instagram_manage_messages`),
     **Use this configuration**, enter an HTTPS redirect URL you control and **Save**. The gate does not use the
     login URL or webhooks.
   - *Generate access tokens*: **Add account**, invite the Instagram account as an **Instagram Tester** and
     accept the invite on instagram.com (*Settings › Website permissions › Apps and websites › Tester
     invites*). Then **Generate token**, sign in, and copy the token: it is shown only once.
3. In the gate: *Login flavour* **Facebook Login for Business or Unified Login**, set the *Expected username*,
   paste the token, the **Meta app id** and the **Meta app secret**, **Save**, then **Verify token**. The gate
   finds the account through `/me/assigned_instagram_accounts`, does not exchange the token and reads its expiry
   with `debug_token`; without the app credentials it assumes Meta's default (never expires).

**Facebook Login for Business** (older apps)

1. Connect the Instagram professional account to a Facebook Page (Instagram app or Meta Business Suite).
2. Create a Meta app (type *Business*) and add **Facebook Login for Business** (and, for DMs, *Messenger*
   with its Instagram settings). Note the **App ID** and **App secret** (App settings › Basic).
3. Get a user access token for that app with `instagram_basic`, `instagram_content_publish`,
   `instagram_manage_comments`, `instagram_manage_messages`, `pages_show_list` and `pages_read_engagement`,
   for example from the [Graph API Explorer](https://developers.facebook.com/tools/explorer) (choose the app,
   *Get User Access Token*, tick the permissions, select the Page).
4. In the gate: *Login flavour* **Facebook Login for Business**, paste the token, the **Meta app id** and the
   **Meta app secret**, **Save**, then **Verify token**: the gate exchanges the token for a long-lived one,
   reads its real expiry and finds the Instagram account through the token's Pages.

**Token refresh**: the worker refreshes a token when it was last refreshed more than 30 days ago or expires
within 10 days (Instagram Login: `refresh_access_token`, which Meta allows once a token is at least 24 hours
old; Facebook Login: `fb_exchange_token`, which needs the app id and secret; tokens that never expire, such as
Page tokens and Unified Login tokens, are left alone; a Unified Login token that expires cannot be renewed by
the gate, which warns 10 days before with `profile.token_refresh_failed`). Meta does not report the expiry of Instagram Login tokens, so the gate assumes
60 days from when the token was saved or refreshed. A failed refresh is retried after 12 hours and notified
with `profile.token_refresh_failed`; the profile shows the error and the menu flags it. **Refresh now** on the
profile does it at once. A token that Meta refuses must be replaced by hand: generate a new one and paste it.

### Media staging on Google Drive

Meta does not take uploads for photos (nor for reel videos with Instagram Login): it downloads each file from
a public URL. The gate stages every file in a private Google Drive folder (`agentpostgate-staging`), shares it
as *anyone with the link* only while Meta fetches it, then removes the sharing and deletes the file, on
success and on failure. Every staged file is recorded in the database first, so files left by a crash are
deleted at the next start and by a sweep at every worker tick (after `APG_STAGING_TTL_MIN` minutes, 30). The
gate uses the `drive.file` scope only: it sees nothing in the Drive except the files it created.

Setup, once per gate (Settings › **Media staging**):

1. In the [Google Cloud console](https://console.cloud.google.com/) create (or pick) a project and enable the
   **Google Drive API**.
2. Configure the **OAuth consent screen** (*Google Auth platform*): user type *External* (or *Internal* in a
   Workspace), app name and support e-mail, and add the scope `https://www.googleapis.com/auth/drive.file`.
3. Switch the consent screen's **publishing status to *In production***. `drive.file` is a non-sensitive
   scope, so no Google verification is needed. **Do not leave it in *Testing***: apps in testing get refresh
   tokens that expire after 7 days, and staging would stop a week later.
4. Create an **OAuth client ID** of type **Desktop app**. Copy its client ID and client secret into the
   gate's Media staging page and **Save**.
5. Click **Authorize Google Drive**, sign in with the Google account whose Drive should hold the staged files
   and allow access. The browser then opens an address on `localhost` that does not load: copy that whole
   address from the address bar, paste it into *Redirected address* and click **Finish authorization**
   (PKCE; the gate never needs to be reachable from the internet).
6. Click **Test staging**: it uploads a tiny JPEG, fetches it from its public URL the way Meta would, checks
   HTTP 200, `image/jpeg` and identical bytes, and deletes it. Run it before the first real publication.

The public URL defaults to `https://drive.usercontent.google.com/download?id={id}&export=download&confirm=t`
and can be changed in *Public URL template* if Google changes its download address.

**Re-authorization**: if Google answers a token refresh with `invalid_grant` (access revoked in the Google
account, the OAuth client or its secret deleted, or a consent screen left in *Testing*), the gate marks staging as **needing
re-authorization**: the Media staging page says so, the Settings menu shows *Re-authorize*, every profile on
the official API shows that staging is not ready, publications that need staging fail with a clear message,
and the event `staging.reauth_required` is sent once. Click **Authorize again** and repeat step 5.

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
| `GET /api/v1/profiles` | The profiles this agent can work on (with their `backend`) |
| `GET /api/v1/profile` | Account, backend and the action/change/read types it supports, policies with caps and today's usage, disclosure, filter |
| `POST /api/v1/posts` | Submit: multipart `meta` (JSON) + `media` files + optional `cover`. `202`; `200` for a repeated `idempotency_key` |
| `GET /api/v1/posts/{id}` · `GET /api/v1/posts?status=&updated_since=&correction=` · `POST /api/v1/posts/{id}/cancel` | Status and feedback |
| `POST /api/v1/posts/{id}/changes` · `POST /api/v1/posts/{id}/changes/{cid}/cancel` | Propose / withdraw a change to a published post |
| `POST /api/v1/actions` | `{type, media_id?, user_id?, thread_id?, comment_id?, text?, reason}` |
| `GET /api/v1/actions/{id}` · `GET /api/v1/actions?status=` · `POST /api/v1/actions/{id}/cancel` | |
| `GET /api/v1/ig/...` | Screened reads: `me`, `users/by-username/{name}`, `users/{pk}`, `…/feed`, `…/reels`, `…/followers`, `…/following`, `friendship/{pk}`, `media/{id}`, `media/{id}/comments`, `timeline`, `notifications`, `inbox`, `threads/{id}`, `search/users?q=`, `search/hashtags?q=` |

`meta` fields: `kind` (`reel` | `carousel` | `photo`), `caption`, `comment` (required, for the reviewer),
`alt_texts`, `share_to_feed`, `auto_captions`, `suggested_at`, `slot`, `metadata`, `idempotency_key`, `supersedes`.

On a profile using the official API, operations it cannot do answer `409` with `code: unsupported_by_backend`,
and a DM outside the 24-hour window answers `409` with `code: messaging_window_closed`.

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
| `profile.token_invalid` | Meta refused a profile's official API token (code 190): paste a new one. Sent once until the token works again. |
| `profile.token_refresh_failed` | The automatic refresh of an official API token failed (retried after 12 hours). |
| `staging.reauth_required` | Google refused the Drive staging authorization (`invalid_grant`): authorize again in Settings › Media staging. Sent once until you do. |

Built-in channels: Discord, Slack (and Mattermost), Telegram, ntfy and a generic webhook. Links open the
item in the dashboard (`/#/posts/<id>`, `/#/interactions/<id>`, `/#/quarantine/<id>`, `/#/profiles/<id>` for
token events, `/#/settings/staging` for staging). With a signing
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
| `APG_SECRET_KEY` | *(generated)* | Encrypts Instagram sessions and tokens, the Google staging credentials, classifier keys and webhook secrets. If unset, a key is created in `data/secret.key`. |
| `APG_ADMIN_USERNAME` / `APG_ADMIN_PASSWORD` | `admin` / *(random)* | First operator, created only while none exists. |
| `APG_PUBLIC_URL` | — | Fallback dashboard address for notification links. |
| `APG_COOKIE_SECURE` | `auto` | `Secure` flag of the session cookie. |
| `APG_SESSION_TTL_HOURS` | `12` | Operator session lifetime, renewed while in use. |
| `APG_MAX_BODY_MB` | `300` | Largest request body (a reel upload included). |
| `APG_WORKER` / `APG_WORKER_INTERVAL` | `true` / `10` | Background publisher and its polling interval (s). |
| `APG_DIRECT_WAIT` | `25` | Seconds `POST /api/v1/actions` waits for a direct action before answering. |
| `APG_IG_BACKEND` | `app` | Connection of new profiles: `app` (Instagram app API) or `graph` (official API). Existing profiles keep theirs. |
| `APG_GRAPH_API_VERSION` | `v27.0` | Graph API version used by the official API backend. |
| `APG_GRAPH_POLL_INTERVAL` / `APG_GRAPH_POLL_TIMEOUT` | `15` / `600` | How often and how long (s) the official API backend waits for a media container to be ready. |
| `APG_STAGING_TTL_MIN` | `30` | Staged media older than this (minutes) are deleted by the sweep. |
| `APG_FORWARDED_ALLOW_IPS` | `127.0.0.1` | Proxies trusted for `X-Forwarded-*`. |
| `APG_LOG_LEVEL` | `info` | Log level. |

```bash
agentpostgate serve [--host H] [--port P]
agentpostgate create-operator <username> [--password P]
agentpostgate reset-password <username> [--password P]
```

## Security notes

- **The session stays on the gate.** Agents hold an API key bound to one profile. Instagram sessions, official
  API tokens and Meta app secrets, the Google OAuth client secret and refresh token, classifier keys and
  webhook secrets are encrypted at rest (Fernet) and never sent back to the browser (only whether one is set
  and its last 4 characters). Back up the encryption key together with the database.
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
- **Instagram's rules.** The app backend uses Instagram's private app API, which its terms do not allow for
  automation. Accounts can be limited or disabled. Keep volumes human (the caps exist for that), use a
  stable network and your own device profile, and label AI-generated content as Instagram requires. The
  official API backend is the sanctioned alternative, with fewer features.
- **Staged media are briefly public.** With the official API, each file is shared by link on Google Drive
  only while Meta fetches it (seconds to minutes) and deleted right after; the link is unguessable but anyone
  holding it in that window can download the file. Nothing else in the Drive is visible to the gate.
- **Operators** sign in with scrypt-hashed passwords; `HttpOnly`, `SameSite=Strict` cookies; CSRF tokens on
  every write; throttled logins; a strict Content Security Policy.
- **Deploy behind HTTPS**, on an internal network or VPN when possible.

## Development

```bash
python -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/pytest
```

The tests run against a fake Instagram (`tests/conftest.py`) that records every request, including the
three publishing flows, plus fakes of Meta's Graph API hosts (both flavours and the resumable upload host) and
of Google's OAuth and Drive endpoints. They never touch the network and need ffmpeg for the reel cases.

### Limitations

- Tested live (December 2026, default device profile): publishing a reel and deleting it. Photo and
  carousel publishing, archive/unarchive, caption edits, pinned comments and interactions have run against
  the fake Instagram only: try the first real ones on a dry-run or test profile.
- The official API backend and Google Drive staging have run against fakes only so far. In particular, run
  **Test staging** before the first real publication: whether Meta's fetcher accepts the default Drive
  download address is not verified yet (change the template if it does not).
- A reel's alt text and auto-generated captions are sent the way the app does it
  (`custom_accessibility_caption`, `video_subtitles_enabled` on `configure_to_clips`); not checked live yet.
  Auto captions follow the profile setting (on for new profiles, like the app); a post can override it.
- Stories, collaborations, product tags, music and location tags are not supported.
- One gate process per database (SQLite, in-process worker).
- Schema changes are additive: at startup the gate adds missing columns and tables to an existing database
  (it never drops or rewrites anything). Back up the database before updating anyway.
- The gate never wakes the agent: the agent polls from its own routines (see SPEC.md §8).

## License

AGPL-3.0-or-later, like AgentMailSender. See [LICENSE](LICENSE).
