#!/usr/bin/env python3
"""Command-line client for AgentPostGate (standard library only).

Configuration comes from the environment:
  APG_URL      base URL of the gate, e.g. https://post-gate.example.com
  APG_API_KEY  the agent's API key (apg_...)
  APG_PROFILE  optional default profile (agents enabled on several profiles); --profile overrides it

Every command prints JSON on stdout. Errors go to stderr with a non-zero exit code.

A profile runs on the Instagram app API ("backend": "app") or on the official Instagram API ("backend":
"graph"). `profile` lists what the backend supports (available_action_types, available_change_types,
available_reads); anything else answers 409 unsupported_by_backend, which is not temporary: do not retry it.

Examples:
  postgate.py profile
  postgate.py submit reel --media Reel.mp4 --cover cover.jpg --caption-file caption.txt \\
      --comment "Monday evening slot; sources in the description." --slot mon-evening --idempotency-key post-001
  postgate.py submit carousel --media 01.png 02.png 03.png --alt-file alt.txt --caption-file caption.txt \\
      --comment "..." --supersedes 3f2a...
  postgate.py status 3f2a...
  postgate.py wait 3f2a... --timeout 900
  postgate.py list --status changes_requested,rejected
  postgate.py list --correction requested
  postgate.py change 3f2a... edit_caption --text-file fixed.txt --reason "A follower spotted a wrong number"
  postgate.py act like --media-id 3123_456
  postgate.py act reply --media-id 3123_456 --comment-id 1789 --text "..." --reason "Answers a question"
  postgate.py ig media/3123_456/comments
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

# exit codes of `wait`: the decision has been taken (or not)
WAIT_EXIT = {"approved": 0, "published": 0, "rejected": 2, "failed": 3, "cancelled": 4, "changes_requested": 6,
             "done": 0}
STILL_WAITING = 5


class GateError(Exception):
    pass


def _config() -> tuple[str, str]:
    url = os.environ.get("APG_URL", "").strip().rstrip("/")
    key = os.environ.get("APG_API_KEY", "").strip()
    if not url or not key:
        raise GateError("Set APG_URL and APG_API_KEY in the environment.")
    return url, key


def _request(method: str, path: str, data: bytes | None, content_type: str | None,
             query: dict | None = None, timeout: float = 120, profile: str | None = None) -> dict:
    base, key = _config()
    url = f"{base}{path}"
    if query:
        url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Authorization", f"Bearer {key}")
    request.add_header("Accept", "application/json")
    request.add_header("User-Agent", "postgate-cli/1.0")
    profile = profile or os.environ.get("APG_PROFILE", "").strip()
    if profile:
        request.add_header("X-APG-Profile", profile)
    if content_type:
        request.add_header("Content-Type", content_type)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            detail = json.loads(raw)
        except ValueError:
            detail = {"detail": raw.decode(errors="replace")[:500]}
        message = detail.get("detail") or f"HTTP {exc.code}"
        if not isinstance(message, str):
            message = json.dumps(message, ensure_ascii=False)
        code = detail.get("code")
        raise GateError(f"{exc.code} {code + ': ' if code else ''}{message}") from None
    except urllib.error.URLError as exc:
        raise GateError(f"Cannot reach {base}: {exc.reason}") from None


def call(method: str, path: str, body: dict | None = None, query: dict | None = None,
         profile: str | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    return _request(method, path, data, "application/json" if data is not None else None, query, profile=profile)


def multipart(fields: dict[str, str], files: list[tuple[str, Path]]) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts: list[bytes] = []
    for name, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        parts.append(value.encode() + b"\r\n")
    for name, path in files:
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        filename = path.name.replace('"', "")
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                     f"Content-Type: {ctype}\r\n\r\n".encode())
        parts.append(path.read_bytes() + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _read(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    return Path(path).read_text(encoding="utf-8")


def _file(path: str) -> Path:
    p = Path(path)
    if not p.is_file():
        raise GateError(f"File not found: {path}")
    return p


# =========================================================================== commands

def cmd_profile(args) -> dict:
    return call("GET", "/api/v1/profile")


def cmd_profiles(args) -> list:
    return call("GET", "/api/v1/profiles")


def cmd_submit(args) -> dict:
    caption = _read(args.caption_file) if args.caption_file else (args.caption or "")
    comment = _read(args.comment_file) if args.comment_file else args.comment
    if not comment:
        raise GateError("--comment (or --comment-file) is required: tell the reviewer why and what to check.")
    alts = list(args.alt or [])
    if args.alt_file:
        alts = [line.strip() or None for line in _read(args.alt_file).splitlines()]
    meta = {"kind": args.kind, "caption": caption, "comment": comment, "share_to_feed": not args.no_feed}
    for key, value in (("alt_texts", alts or None), ("suggested_at", args.suggested_at), ("slot", args.slot),
                       ("idempotency_key", args.idempotency_key), ("supersedes", args.supersedes)):
        if value:
            meta[key] = value
    if args.auto_captions is not None:
        meta["auto_captions"] = args.auto_captions
    if args.metadata:
        meta["metadata"] = json.loads(args.metadata)
    files = [("media", _file(p)) for p in args.media]
    if args.cover:
        files.append(("cover", _file(args.cover)))
    body, ctype = multipart({"meta": json.dumps(meta, ensure_ascii=False)}, files)
    return _request("POST", "/api/v1/posts", body, ctype, timeout=600)


def cmd_status(args) -> dict:
    return call("GET", f"/api/v1/posts/{args.id}")


def cmd_list(args) -> dict:
    return call("GET", "/api/v1/posts", query={"status": args.status, "updated_since": args.since,
                                              "correction": args.correction, "limit": args.limit})


def cmd_change(args) -> dict:
    body = {"type": args.type, "reason": args.reason}
    text = _read(args.text_file) if args.text_file else args.text
    if text:
        body["text"] = text
    return call("POST", f"/api/v1/posts/{args.id}/changes", body)


def cmd_change_cancel(args) -> dict:
    return call("POST", f"/api/v1/posts/{args.id}/changes/{args.change_id}/cancel")


def cmd_cancel(args) -> dict:
    return call("POST", f"/api/v1/posts/{args.id}/cancel")


def _wait(path: str, timeout: float, interval: float) -> tuple[dict, int]:
    deadline = time.monotonic() + timeout
    while True:
        item = call("GET", path)
        status = item.get("status")
        if status in WAIT_EXIT:
            return item, WAIT_EXIT[status]
        if time.monotonic() >= deadline:
            return item, STILL_WAITING
        time.sleep(max(5.0, interval))


def cmd_wait(args) -> tuple[dict, int]:
    return _wait(f"/api/v1/posts/{args.id}", args.timeout, args.interval)


def cmd_act(args) -> dict:
    body = {"type": args.type, "reason": args.reason or ""}
    for key in ("media_id", "user_id", "thread_id", "comment_id"):
        if getattr(args, key):
            body[key] = getattr(args, key)
    text = _read(args.text_file) if args.text_file else args.text
    if text:
        body["text"] = text
    return call("POST", "/api/v1/actions", body)


def cmd_action(args) -> dict:
    return call("GET", f"/api/v1/actions/{args.id}")


def cmd_actions(args) -> dict:
    return call("GET", "/api/v1/actions", query={"status": args.status, "updated_since": args.since,
                                                "limit": args.limit})


def cmd_action_cancel(args) -> dict:
    return call("POST", f"/api/v1/actions/{args.id}/cancel")


def cmd_ig(args) -> dict:
    path = args.path.strip("/")
    query = dict(q.split("=", 1) for q in args.param or [])
    return call("GET", f"/api/v1/ig/{path}", query=query or None)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="postgate.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", help="Profile to act on (X-APG-Profile); default $APG_PROFILE or your only one")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("profile", help="The profile: account, backend and what it supports, policies, caps, "
                                   "disclosure").set_defaults(fn=cmd_profile)
    sub.add_parser("profiles", help="The profiles you can work on").set_defaults(fn=cmd_profiles)

    s = sub.add_parser("submit", help="Submit a reel, carousel or photo for review")
    s.add_argument("kind", choices=["reel", "carousel", "photo"])
    s.add_argument("--media", nargs="+", required=True, help="Video (reel) or images, in order")
    s.add_argument("--cover", help="Reel cover image (default: first frame)")
    s.add_argument("--caption")
    s.add_argument("--caption-file", help="UTF-8 file with the caption ('-' = stdin)")
    s.add_argument("--comment", help="Note for the reviewer: why, sources, what to check")
    s.add_argument("--comment-file")
    s.add_argument("--alt", action="append", help="Alt text, once per image in order (one for a reel's video)")
    s.add_argument("--alt-file", help="One alt text per line, in media order")
    s.add_argument("--suggested-at", help="ISO 8601 time you suggest (the operator decides)")
    s.add_argument("--slot", help="Editorial calendar slot, e.g. mon-evening")
    s.add_argument("--idempotency-key", help="Same key = same post (safe retries)")
    s.add_argument("--supersedes", help="ID of the post this revises (after changes_requested)")
    s.add_argument("--metadata", help="JSON object stored with the post")
    s.add_argument("--no-feed", action="store_true", help="Reel: do not show it in the profile grid")
    s.add_argument("--auto-captions", action=argparse.BooleanOptionalAction, default=None,
                   help="Reel: Instagram auto-generated captions on/off (default: the profile's setting; use "
                        "--no-auto-captions when the video already has captions burned in)")
    s.set_defaults(fn=cmd_submit)

    s = sub.add_parser("status", help="One post")
    s.add_argument("id")
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("wait", help="Wait for the operator's decision on a post")
    s.add_argument("id")
    s.add_argument("--timeout", type=float, default=900)
    s.add_argument("--interval", type=float, default=15)
    s.set_defaults(fn=cmd_wait)

    s = sub.add_parser("list", help="Your posts")
    s.add_argument("--status", help="Comma-separated, e.g. changes_requested,rejected,failed")
    s.add_argument("--since", help="ISO 8601: only posts changed after it")
    s.add_argument("--correction", choices=["requested", "answered", "withdrawn"],
                   help="'requested' = published posts the operator asked you to fix")
    s.add_argument("--limit", type=int, default=50)
    s.set_defaults(fn=cmd_list)

    s = sub.add_parser("change", help="Propose a change to a published post (always reviewed)")
    s.add_argument("id", help="Post ID")
    s.add_argument("type", choices=["edit_caption", "pin_comment", "archive", "unarchive", "delete"])
    s.add_argument("--text", help="Full new caption (edit_caption) or errata comment (pin_comment)")
    s.add_argument("--text-file")
    s.add_argument("--reason", required=True, help="Why: shown to the reviewer")
    s.set_defaults(fn=cmd_change)

    s = sub.add_parser("change-cancel", help="Withdraw a pending change proposal")
    s.add_argument("id", help="Post ID")
    s.add_argument("change_id")
    s.set_defaults(fn=cmd_change_cancel)

    s = sub.add_parser("cancel", help="Withdraw a pending post")
    s.add_argument("id")
    s.set_defaults(fn=cmd_cancel)

    s = sub.add_parser("act", help="Like, unlike, follow, unfollow, comment, reply, dm, delete_comment")
    s.add_argument("type", choices=["like", "unlike", "follow", "unfollow", "comment", "reply", "dm",
                                    "delete_comment"])
    s.add_argument("--media-id")
    s.add_argument("--user-id")
    s.add_argument("--thread-id")
    s.add_argument("--comment-id")
    s.add_argument("--text")
    s.add_argument("--text-file")
    s.add_argument("--reason", help="Why: shown to the reviewer")
    s.set_defaults(fn=cmd_act)

    s = sub.add_parser("action", help="One interaction")
    s.add_argument("id")
    s.set_defaults(fn=cmd_action)

    s = sub.add_parser("actions", help="Your interactions")
    s.add_argument("--status")
    s.add_argument("--since")
    s.add_argument("--limit", type=int, default=50)
    s.set_defaults(fn=cmd_actions)

    s = sub.add_parser("action-cancel", help="Withdraw a pending interaction")
    s.add_argument("id")
    s.set_defaults(fn=cmd_action_cancel)

    s = sub.add_parser("ig", help="Read Instagram through the gate, e.g. 'me', 'users/by-username/x', "
                                  "'media/<id>/comments', 'inbox', 'threads/<id>', 'notifications'")
    s.add_argument("path")
    s.add_argument("--param", action="append", help="key=value query parameter (max_id=..., q=...)")
    s.set_defaults(fn=cmd_ig)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.profile:
        os.environ["APG_PROFILE"] = args.profile
    try:
        result = args.fn(args)
    except GateError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    code = 0
    if isinstance(result, tuple):
        result, code = result
    json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
