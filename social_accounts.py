"""Guarded Instagram and YouTube account management.

This module deliberately keeps credentials in process environment variables.  The
native layer is expected to inject those variables from its encrypted store; this
module never persists or returns them.  It provides verified reads and local
pending drafts, while remote publishing is an explicit host-only operation that
requires a current KQE PASS and human approval from the native layer.
"""
from __future__ import annotations

import asyncio
import contextlib
import copy
import hashlib
import hmac
import inspect
import json
import mimetypes
import os
import re
import socket
import stat
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import parse_qs, urlsplit, urlunsplit

import httpx


YOUTUBE_API = "https://www.googleapis.com/youtube/v3"
YOUTUBE_UPLOAD_API = "https://www.googleapis.com/upload/youtube/v3/videos"
INSTAGRAM_API = "https://graph.instagram.com/v27.0"
YOUTUBE_TOKEN_ENV = "ADARSH_YOUTUBE_ACCESS_TOKEN"
INSTAGRAM_TOKEN_ENV = "ADARSH_INSTAGRAM_ACCESS_TOKEN"
WORKSPACE_ENV = "ADARSH_AGENT_WORKSPACE"
MAX_LIST_ITEMS = 50
MAX_ACTION_BYTES = 1_000_000
MAX_UPLOAD_BYTES = 4 * 1024 * 1024 * 1024
PUBLIC_HOSTS = frozenset({"www.googleapis.com", "youtube.googleapis.com", "upload.youtube.googleapis.com",
                          "uploads.googleapis.com"})
SOCIAL_PLATFORMS = frozenset({"youtube", "instagram"})
SENSITIVE_ARG_KEYS = frozenset({
    "access_token", "token", "refresh_token", "client_secret", "client_id", "secret",
    "authorization", "workspace", "workspace_root", "store_path", "action_id",
    "gate_validator", "approval", "approved", "human_approved",
})


class SocialAccountsError(RuntimeError):
    """Sanitized operational failure; its string never contains provider bodies or tokens."""

    def __init__(self, code: str, provider: str | None = None, status: int | None = None):
        self.code = code
        self.provider = provider
        self.status = status
        detail = f" status={status}" if status is not None else ""
        super().__init__(f"{code}{detail}")


class _Lock:
    def __init__(self, path: Path):
        self.path = path
        self.file = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open("a+")
        try:
            import fcntl
            fcntl.flock(self.file.fileno(), fcntl.LOCK_EX)
        except (ImportError, AttributeError):
            pass
        return self

    def __exit__(self, *_exc):
        try:
            import fcntl
            fcntl.flock(self.file.fileno(), fcntl.LOCK_UN)
        except (ImportError, AttributeError):
            pass
        self.file.close()


class SocialAccounts:
    """Host-only social account service.

    ``http_transport`` is a test seam only; the durable workspace is always read
    from ``ADARSH_AGENT_WORKSPACE`` (or the fixed app-private default), never from
    a model argument.  Tokens are read on demand and are not cached or written.
    """

    def __init__(self, *, http_transport: httpx.BaseTransport | httpx.AsyncBaseTransport | None = None):
        self._transport = http_transport
        self._thread_lock = threading.RLock()
        self._workspace = self._workspace_root()
        self._actions = self._workspace / "actions"
        self._lock_path = self._workspace / ".social_accounts.lock"
        self._ensure_workspace()

    # ---------- public host API ----------

    def account_status(self, platform: str) -> dict[str, Any]:
        platform = self._platform(platform)
        return self.verify_connection(platform)

    def verify_connection(self, platform: str) -> dict[str, Any]:
        platform = self._platform(platform)
        token = self._token(platform)
        if not token:
            return {
                "platform": platform,
                "connected": False,
                "status": "disconnected",
                "reason": "missing_access_token",
            }
        try:
            if platform == "youtube":
                response = self._request_sync("GET", f"{YOUTUBE_API}/channels", token,
                                             params={"part": "snippet,statistics,contentDetails", "mine": "true", "maxResults": "1"})
                body = self._json_object(response, platform)
                rows = body.get("items")
                if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
                    raise SocialAccountsError("account_not_found", platform, response.status_code)
                row = rows[0]
                identity = {"id": self._text(row.get("id")),
                            "title": self._text((row.get("snippet") or {}).get("title"))}
                if not identity["id"]:
                    raise SocialAccountsError("account_identity_missing", platform, response.status_code)
                return {"platform": platform, "connected": True, "status": "connected",
                        "identity": identity, "statistics": self._safe_statistics(row.get("statistics")),
                        "uploads_playlist_id": self._text(((row.get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads"))}
            response = self._request_sync("GET", f"{INSTAGRAM_API}/me", token,
                                         params={"fields": "user_id,username"})
            body = self._json_object(response, platform)
            user_id = self._text(body.get("user_id"))
            username = self._text(body.get("username"))
            if not user_id or not username:
                raise SocialAccountsError("account_identity_missing", platform, response.status_code)
            # Do not accept an IG ID from caller/model input: this is the verified /me identity.
            return {"platform": platform, "connected": True, "status": "connected",
                    "identity": {"user_id": user_id, "username": username}}
        except SocialAccountsError as exc:
            return self._status_error(platform, exc)
        except (httpx.HTTPError, OSError, ValueError):
            return {"platform": platform, "connected": False, "status": "error",
                    "reason": "provider_unavailable"}

    def list_content(self, platform: str) -> dict[str, Any]:
        platform = self._platform(platform)
        status = self.verify_connection(platform)
        if not status.get("connected"):
            return status | {"items": []}
        token = self._token(platform)
        try:
            if platform == "instagram":
                response = self._request_sync("GET", f"{INSTAGRAM_API}/me/media", token, params={
                    "fields": "id,caption,media_type,media_url,permalink,timestamp,like_count,comments_count",
                    "limit": str(MAX_LIST_ITEMS),
                })
                body = self._json_object(response, platform)
                return {"platform": platform, "connected": True, "status": "connected",
                        "identity": status["identity"], "items": self._instagram_items(body.get("data"))}
            playlist_id = status.get("uploads_playlist_id")
            if not playlist_id:
                return {"platform": platform, "connected": True, "status": "connected",
                        "identity": status["identity"], "statistics": status.get("statistics", {}), "items": []}
            playlist = self._request_sync("GET", f"{YOUTUBE_API}/playlistItems", token, params={
                "part": "snippet,contentDetails", "playlistId": playlist_id, "maxResults": str(MAX_LIST_ITEMS),
            })
            playlist_body = self._json_object(playlist, platform)
            ids = []
            for row in playlist_body.get("items", []) if isinstance(playlist_body.get("items"), list) else []:
                if isinstance(row, dict):
                    value = self._text((row.get("contentDetails") or {}).get("videoId"))
                    if value:
                        ids.append(value)
            videos = []
            if ids:
                video_response = self._request_sync("GET", f"{YOUTUBE_API}/videos", token, params={
                    "part": "snippet,statistics,status", "id": ",".join(ids[:MAX_LIST_ITEMS]),
                })
                video_body = self._json_object(video_response, platform)
                videos = self._youtube_items(video_body.get("items"))
            return {"platform": platform, "connected": True, "status": "connected",
                    "identity": status["identity"], "statistics": status.get("statistics", {}), "items": videos}
        except SocialAccountsError as exc:
            return self._status_error(platform, exc) | {"items": []}
        except (httpx.HTTPError, OSError, ValueError):
            return {"platform": platform, "connected": False, "status": "error",
                    "reason": "provider_unavailable", "items": []}

    def prepare_post(self, args: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(args, dict):
            raise SocialAccountsError("invalid_arguments")
        self._reject_sensitive_args(args)
        platform = self._platform(args.get("platform"))
        status = self.verify_connection(platform)
        # Drafts remain useful while disconnected, but a publishable draft must carry
        # the identity observed at preparation time; confirm will fail closed otherwise.
        identity = copy.deepcopy(status.get("identity")) if status.get("connected") else None
        payload = self._prepare_payload(platform, args)
        digest = self._digest(payload)
        action_id = f"action_{uuid.uuid4().hex}"
        record = {
            "action_id": action_id, "platform": platform, "kind": "social_post",
            "status": "PENDING_REVIEW", "created_at": self._now(),
            "account_snapshot": identity, "account_status_at_prepare": status.get("status"),
            "payload": payload, "payload_digest": digest,
            "poll_count": 0,
        }
        with self._locked():
            self._write_action(record)
        return self._public_record(record)

    def get_action(self, action_id: str) -> dict[str, Any]:
        record = self._load_action(action_id)
        return self._public_record(record)

    def confirmation_summary(self, action_id: str, digest: str) -> dict[str, Any]:
        """Return the safe native-dialog summary; no URL query, token, or provider body."""
        record = self._load_action(action_id)
        self._check_digest(record, digest)
        payload = record["payload"]
        return {"action_id": record["action_id"], "digest": record["payload_digest"],
                "platform": record["platform"], "title": payload.get("title"),
                "caption": payload.get("caption"), "visibility": payload.get("visibility"),
                "target": payload.get("target"), "media": payload.get("media_summary"),
                "provider_limitation": (
                    "YouTube may reject public or unlisted uploads for unverified projects; outcome is not guaranteed."
                    if record["platform"] == "youtube" and payload.get("visibility") in {"public", "unlisted"}
                    else None
                )}

    async def confirm_and_publish(self, action_id: str, digest: str,
                                 gate_validator: Callable[[dict[str, Any]], Any] | None) -> dict[str, Any]:
        """Publish one exact draft after a current KQE PASS and native human approval.

        The callback must return a structured current approval, not a bare boolean:
        ``{"status": "PASS", "current": True, "human_approved": True}``.
        Missing, stale, pending, or malformed reviews are blocked.
        """
        record = self._load_action(action_id)
        self._check_digest(record, digest)
        if record.get("status") != "PENDING_REVIEW":
            raise SocialAccountsError("action_replay_or_not_pending")
        status = self.verify_connection(record["platform"])
        if not status.get("connected") or not self._same_identity(record.get("account_snapshot"), status.get("identity")):
            raise SocialAccountsError("stale_or_unverified_account", record["platform"])
        if gate_validator is None or not callable(gate_validator):
            raise SocialAccountsError("kqe_or_human_approval_required")
        try:
            result = gate_validator(copy.deepcopy(record))
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:
            # Do not expose callback exception text; a validator failure is a block.
            raise SocialAccountsError("kqe_validation_failed") from exc
        if not self._gate_passed(result):
            raise SocialAccountsError("kqe_or_human_approval_required")
        # The account may change while the native approval dialog is open.  A
        # second verified read immediately before the one-shot transition closes
        # that race and prevents publishing to a different account.
        current_status = self.verify_connection(record["platform"])
        if not current_status.get("connected") or not self._same_identity(
                record.get("account_snapshot"), current_status.get("identity")):
            raise SocialAccountsError("stale_or_unverified_account", record["platform"])

        with self._locked():
            current = self._load_action(action_id)
            self._check_digest(current, digest)
            if current.get("status") != "PENDING_REVIEW":
                raise SocialAccountsError("action_replay_or_not_pending")
            current["status"] = "IN_PROGRESS"
            current["started_at"] = self._now()
            current["poll_count"] = 0
            self._write_action(current)
            record = current
        try:
            result = await (self._publish_instagram(record) if record["platform"] == "instagram"
                            else self._publish_youtube(record))
        except SocialAccountsError as exc:
            with self._locked():
                failed = self._load_action(action_id)
                failed["status"] = "FAILED"
                failed["failure"] = {"code": exc.code, "provider": exc.provider, "status": exc.status}
                failed["finished_at"] = self._now()
                self._write_action(failed)
            raise
        except (httpx.HTTPError, OSError, ValueError) as exc:
            with self._locked():
                failed = self._load_action(action_id)
                failed["status"] = "FAILED"
                failed["failure"] = {"code": "provider_unavailable", "provider": record["platform"]}
                failed["finished_at"] = self._now()
                self._write_action(failed)
            raise SocialAccountsError("provider_unavailable", record["platform"]) from exc
        with self._locked():
            done = self._load_action(action_id)
            done["status"] = "PUBLISHED"
            done["result"] = result
            done["finished_at"] = self._now()
            self._write_action(done)
        return self._public_record(done)

    # ---------- model-safe dispatch ----------

    def execute_tool(self, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        """Dispatch read/draft tools only.  There is intentionally no publish dispatch."""
        args = args if isinstance(args, dict) else {}
        if name in {"confirm_social_post", "confirm_and_publish", "publish_social_post", "publish_instagram", "publish_youtube"}:
            return {"error": "unsupported_host_only_action", "code": "native_confirmation_required"}
        if name == "social_account_status":
            platforms = [args["platform"]] if args.get("platform") else sorted(SOCIAL_PLATFORMS)
            try:
                return {platform: self.account_status(platform) for platform in platforms}
            except SocialAccountsError as exc:
                return {"error": exc.code}
        if name == "list_social_content":
            try:
                return self.list_content(args.get("platform"))
            except SocialAccountsError as exc:
                return {"error": exc.code}
        if name in {"prepare_social_post", "prepare_post"}:
            try:
                return self.prepare_post(args)
            except SocialAccountsError as exc:
                return {"error": exc.code, "status": exc.status, "provider": exc.provider}
        if name in {"get_social_action", "get_action"}:
            try:
                return self.get_action(args.get("action_id"))
            except SocialAccountsError as exc:
                return {"error": exc.code}
        return {"error": "unsupported_tool"}

    # ---------- provider implementations ----------

    async def _publish_instagram(self, record: dict[str, Any]) -> dict[str, Any]:
        token = self._token("instagram")
        if not token:
            raise SocialAccountsError("missing_access_token", "instagram")
        payload = record["payload"]
        self._validate_public_media_url(payload["media_url"], image=payload["media_type"] == "IMAGE")
        identity = record["account_snapshot"]
        ig_id = identity["user_id"]  # derived only from the verified /me response
        form = {"access_token": token}
        if payload["media_type"] == "REELS":
            form.update({"media_type": "REELS", "video_url": payload["media_url"], "caption": payload.get("caption", "")})
        else:
            form.update({"image_url": payload["media_url"], "caption": payload.get("caption", "")})
        created = await self._request_async("POST", f"{INSTAGRAM_API}/{ig_id}/media", token,
                                            data=form, params=None)
        body = self._json_object(created, "instagram")
        container_id = self._text(body.get("id"))
        if not container_id:
            raise SocialAccountsError("provider_invalid_response", "instagram", created.status_code)
        with self._locked():
            current = self._load_action(record["action_id"])
            current["container_id"] = container_id
            self._write_action(current)
        status_code = ""
        for poll_no in range(1, 6):
            with self._locked():
                current = self._load_action(record["action_id"])
                current["poll_count"] = poll_no
                current["poll_window_started_at"] = current.get("poll_window_started_at") or self._now()
                self._write_action(current)
            poll = await self._request_async("GET", f"{INSTAGRAM_API}/{container_id}", token,
                                             params={"fields": "status_code"})
            poll_body = self._json_object(poll, "instagram")
            status_code = self._text(poll_body.get("status_code")).upper()
            if status_code == "FINISHED":
                break
            if status_code in {"ERROR", "EXPIRED", "FAILED"}:
                raise SocialAccountsError("instagram_container_failed", "instagram", poll.status_code)
            if poll_no == 5:
                raise SocialAccountsError("instagram_container_not_ready", "instagram", poll.status_code)
            # Meta recommends once per minute, at most five checks; cancellation remains effective.
            await asyncio.sleep(60)
        published = await self._request_async("POST", f"{INSTAGRAM_API}/{ig_id}/media_publish", token,
                                              data={"creation_id": container_id}, params=None)
        publish_body = self._json_object(published, "instagram")
        media_id = self._text(publish_body.get("id"))
        if not media_id:
            raise SocialAccountsError("provider_invalid_response", "instagram", published.status_code)
        return {"provider": "instagram", "media_id": media_id, "container_id": container_id,
                "status_code": status_code or "FINISHED"}

    async def _publish_youtube(self, record: dict[str, Any]) -> dict[str, Any]:
        token = self._token("youtube")
        if not token:
            raise SocialAccountsError("missing_access_token", "youtube")
        payload = record["payload"]
        path = self._local_media_path(payload["local_path"])
        size = path.stat().st_size
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if not mime.startswith("video/"):
            raise SocialAccountsError("youtube_video_file_required", "youtube")
        metadata = {"snippet": {"title": payload["title"], "description": payload.get("description", ""),
                                 "tags": payload.get("tags", [])},
                    "status": {"privacyStatus": payload["visibility"]}}
        async with self._async_client() as client:
            try:
                response = await client.post(YOUTUBE_UPLOAD_API, params={"part": "snippet,status", "uploadType": "resumable"},
                                             headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                                                      "X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(size)},
                                             json=metadata)
            except httpx.HTTPError as exc:
                raise SocialAccountsError("provider_unavailable", "youtube") from exc
            self._check_response(response, "youtube")
            location = response.headers.get("location")
            self._validate_upload_location(location)
            async def chunks() -> Iterator[bytes]:
                with path.open("rb") as source:
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        yield chunk
            try:
                uploaded = await client.put(location, content=chunks(), headers={
                    "Authorization": f"Bearer {token}", "Content-Type": mime,
                    "Content-Length": str(size),
                })
            except httpx.HTTPError as exc:
                raise SocialAccountsError("provider_unavailable", "youtube") from exc
            self._check_response(uploaded, "youtube")
            body = self._json_object(uploaded, "youtube")
            video_id = self._text(body.get("id"))
            if not video_id:
                raise SocialAccountsError("provider_invalid_response", "youtube", uploaded.status_code)
            status_body = body.get("status") if isinstance(body.get("status"), dict) else {}
            return {"provider": "youtube", "video_id": video_id,
                    "privacy_status": self._text(status_body.get("privacyStatus")) or payload["visibility"],
                    "upload_status": self._text(status_body.get("uploadStatus")) or "uploaded"}

    # ---------- preparation, storage, HTTP and sanitization ----------

    def _prepare_payload(self, platform: str, args: dict[str, Any]) -> dict[str, Any]:
        if platform == "instagram":
            media_type = str(args.get("media_type", "IMAGE")).upper()
            if media_type not in {"IMAGE", "REELS"}:
                raise SocialAccountsError("unsupported_instagram_media_type", platform)
            media_url = args.get("media_url") or args.get("image_url") or args.get("video_url")
            if not isinstance(media_url, str):
                raise SocialAccountsError("public_media_url_required", platform)
            self._validate_public_media_url(media_url, image=media_type == "IMAGE")
            caption = self._bounded_text(args.get("caption", ""), 2200)
            return {"platform": platform, "media_type": media_type, "caption": caption,
                    "media_url": media_url, "media_summary": "public JPEG image" if media_type == "IMAGE" else "public video",
                    "target": "verified Instagram account"}
        title = self._bounded_text(args.get("title"), 100)
        if not title:
            raise SocialAccountsError("youtube_title_required", platform)
        visibility = str(args.get("visibility", "private")).lower()
        if visibility not in {"private", "unlisted", "public"}:
            raise SocialAccountsError("invalid_youtube_visibility", platform)
        local = args.get("local_path") or args.get("video_path")
        if not isinstance(local, str):
            raise SocialAccountsError("managed_local_video_required", platform)
        path = self._local_media_path(local)
        if path.stat().st_size > MAX_UPLOAD_BYTES:
            raise SocialAccountsError("video_file_too_large", platform)
        tags = args.get("tags", [])
        if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags[:50]):
            raise SocialAccountsError("invalid_youtube_tags", platform)
        tags = [self._bounded_text(tag, 100) for tag in tags[:50]]
        rel = path.relative_to(self._workspace).as_posix()
        return {"platform": platform, "title": title,
                "description": self._bounded_text(args.get("description", ""), 5000),
                "tags": tags, "visibility": visibility, "local_path": rel,
                "media_summary": f"managed video file: {path.name}", "target": "verified YouTube channel"}

    def _workspace_root(self) -> Path:
        raw = os.environ.get(WORKSPACE_ENV)
        if not isinstance(raw, str) or not os.path.isabs(raw):
            raise SocialAccountsError("app_private_workspace_required")
        root = Path(raw)
        if any(p.is_symlink() for p in (root, *root.parents)):
            raise SocialAccountsError("unsafe_workspace")
        return root

    def _ensure_workspace(self) -> None:
        if self._actions.is_symlink() or self._lock_path.is_symlink():
            raise SocialAccountsError("unsafe_action_store")
        self._workspace.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._actions.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self._workspace, 0o700)
        os.chmod(self._actions, 0o700)

    @contextlib.contextmanager
    def _locked(self):
        with self._thread_lock, _Lock(self._lock_path):
            yield

    def _write_action(self, record: dict[str, Any]) -> None:
        action_id = record.get("action_id")
        if not isinstance(action_id, str) or not re.fullmatch(r"action_[0-9a-f]{32}", action_id):
            raise SocialAccountsError("invalid_action_id")
        target = self._actions / f"{action_id}.json"
        if target.exists() and target.is_symlink():
            raise SocialAccountsError("unsafe_action_store")
        data = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if len(data) > MAX_ACTION_BYTES:
            raise SocialAccountsError("action_too_large")
        temp = self._actions / f".{action_id}.{uuid.uuid4().hex}.tmp"
        try:
            with temp.open("x", encoding="utf-8") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temp, 0o600)
            os.replace(temp, target)
        finally:
            with contextlib.suppress(FileNotFoundError):
                temp.unlink()

    def _load_action(self, action_id: str) -> dict[str, Any]:
        if not isinstance(action_id, str) or not re.fullmatch(r"action_[0-9a-f]{32}", action_id):
            raise SocialAccountsError("invalid_action_id")
        path = self._actions / f"{action_id}.json"
        try:
            if path.is_symlink() or path.resolve().parent != self._actions.resolve():
                raise SocialAccountsError("unsafe_action_store")
            with path.open(encoding="utf-8") as stream:
                record = json.load(stream)
        except SocialAccountsError:
            raise
        except (FileNotFoundError, OSError, ValueError) as exc:
            raise SocialAccountsError("action_not_found") from exc
        if not isinstance(record, dict):
            raise SocialAccountsError("invalid_action_record")
        return record

    def _public_record(self, record: dict[str, Any]) -> dict[str, Any]:
        # Stored URLs and paths are required for a later host publish, but are not
        # returned in model-facing records; confirmation_summary exposes only labels.
        out = {k: copy.deepcopy(v) for k, v in record.items() if k not in {"payload", "account_snapshot", "failure"}}
        payload = record.get("payload", {})
        out["payload"] = {k: v for k, v in payload.items() if k not in {"media_url", "local_path"}}
        out["account"] = {"verified": bool(record.get("account_snapshot"))}
        if record.get("failure"):
            out["failure"] = copy.deepcopy(record["failure"])
        return out

    def _token(self, platform: str) -> str | None:
        value = os.environ.get(YOUTUBE_TOKEN_ENV if platform == "youtube" else INSTAGRAM_TOKEN_ENV)
        return value.strip() if isinstance(value, str) and value.strip() else None

    def _request_sync(self, method: str, url: str, token: str, *, params: dict[str, str] | None = None,
                      data: dict[str, Any] | None = None) -> httpx.Response:
        headers = {"Authorization": f"Bearer {token}"}
        try:
            with self._sync_client() as client:
                response = client.request(method, url, params=params, data=data, headers=headers)
        except httpx.HTTPError as exc:
            raise SocialAccountsError("provider_unavailable") from exc
        self._check_response(response, "instagram" if "graph.instagram.com" in url else "youtube")
        return response

    async def _request_async(self, method: str, url: str, token: str, *, params: dict[str, str] | None = None,
                             data: dict[str, Any] | None = None) -> httpx.Response:
        try:
            async with self._async_client() as client:
                return await self._async_request_client(client, method, url, token, params=params, data=data)
        except httpx.HTTPError as exc:
            raise SocialAccountsError("provider_unavailable") from exc

    async def _async_request_client(self, client: httpx.AsyncClient, method: str, url: str, token: str,
                                    *, params: dict[str, str] | None, data: dict[str, Any] | None) -> httpx.Response:
        response = await client.request(method, url, params=params, data=data,
                                        headers={"Authorization": f"Bearer {token}"})
        self._check_response(response, "instagram" if "graph.instagram.com" in url else "youtube")
        return response

    def _sync_client(self) -> httpx.Client:
        return httpx.Client(transport=self._transport, follow_redirects=False,
                            timeout=httpx.Timeout(60.0, connect=60.0))

    def _async_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self._transport, follow_redirects=False,
                                 timeout=httpx.Timeout(60.0, connect=60.0))

    @staticmethod
    def _check_response(response: httpx.Response, provider: str) -> None:
        if 200 <= response.status_code < 300:
            return
        code = {401: "token_expired_or_reconnect", 403: "permission_denied", 404: "not_found",
                429: "rate_limited"}.get(response.status_code, "provider_http_error")
        raise SocialAccountsError(code, provider, response.status_code)

    @staticmethod
    def _json_object(response: httpx.Response, provider: str) -> dict[str, Any]:
        try:
            body = response.json()
        except (ValueError, json.JSONDecodeError) as exc:
            raise SocialAccountsError("provider_invalid_response", provider, response.status_code) from exc
        if not isinstance(body, dict):
            raise SocialAccountsError("provider_invalid_response", provider, response.status_code)
        return body

    # ---------- validation helpers ----------

    @staticmethod
    def _platform(value: Any) -> str:
        platform = value.lower() if isinstance(value, str) else ""
        if platform not in SOCIAL_PLATFORMS:
            raise SocialAccountsError("unsupported_platform")
        return platform

    @staticmethod
    def _text(value: Any) -> str:
        return value.strip()[:500] if isinstance(value, str) else str(value)[:500] if isinstance(value, (int, float)) else ""

    @staticmethod
    def _bounded_text(value: Any, limit: int) -> str:
        if value is None:
            return ""
        if not isinstance(value, str):
            raise SocialAccountsError("text_value_required")
        if len(value) > limit:
            raise SocialAccountsError("text_too_long")
        return value

    @staticmethod
    def _safe_statistics(value: Any) -> dict[str, int]:
        if not isinstance(value, dict):
            return {}
        result = {}
        for key in ("viewCount", "subscriberCount", "videoCount", "hiddenSubscriberCount"):
            raw = value.get(key)
            if isinstance(raw, (str, int)) and str(raw).isdigit():
                result[key] = int(raw)
        return result

    def _instagram_items(self, value: Any) -> list[dict[str, Any]]:
        if not isinstance(value, list):
            return []
        out = []
        for row in value[:MAX_LIST_ITEMS]:
            if not isinstance(row, dict):
                continue
            out.append({k: row[k] for k in ("id", "caption", "media_type", "permalink", "timestamp", "like_count", "comments_count") if k in row})
        return out

    def _youtube_items(self, value: Any) -> list[dict[str, Any]]:
        if not isinstance(value, list):
            return []
        out = []
        for row in value[:MAX_LIST_ITEMS]:
            if not isinstance(row, dict):
                continue
            snippet = row.get("snippet") if isinstance(row.get("snippet"), dict) else {}
            stats = self._safe_statistics(row.get("statistics"))
            out.append({"id": self._text(row.get("id")), "title": self._text(snippet.get("title")),
                        "description": self._bounded_text(snippet.get("description", ""), 5000),
                        "published_at": self._text(snippet.get("publishedAt")), "statistics": stats})
        return out

    @staticmethod
    def _status_error(platform: str, exc: SocialAccountsError) -> dict[str, Any]:
        return {"platform": platform, "connected": False, "status": "error",
                "reason": exc.code, **({"provider_status": exc.status} if exc.status is not None else {})}

    @staticmethod
    def _same_identity(left: Any, right: Any) -> bool:
        return isinstance(left, dict) and isinstance(right, dict) and left == right

    @staticmethod
    def _digest(payload: dict[str, Any]) -> str:
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _check_digest(record: dict[str, Any], digest: str) -> None:
        if not isinstance(digest, str) or not hmac.compare_digest(str(record.get("payload_digest", "")), digest):
            raise SocialAccountsError("payload_digest_mismatch")
        if not hmac.compare_digest(SocialAccounts._digest(record.get("payload", {})), digest):
            raise SocialAccountsError("payload_digest_mismatch")

    @staticmethod
    def _gate_passed(result: Any) -> bool:
        if not isinstance(result, dict):
            return False
        status = result.get("status") or result.get("quality_status")
        current = result.get("current")
        human = result.get("human_approved")
        if isinstance(result.get("kqe"), dict):
            status = result["kqe"].get("status", status)
            current = result["kqe"].get("current", current)
        if isinstance(result.get("approval"), dict):
            human = result["approval"].get("human_approved", human)
        return status == "PASS" and current is True and human is True

    @staticmethod
    def _reject_sensitive_args(args: dict[str, Any]) -> None:
        if any(key in SENSITIVE_ARG_KEYS for key in args):
            raise SocialAccountsError("sensitive_or_host_only_argument_rejected")

    def _local_media_path(self, raw: str) -> Path:
        if not isinstance(raw, str) or not raw or "\x00" in raw:
            raise SocialAccountsError("managed_local_video_required", "youtube")
        candidate = Path(raw).expanduser()
        # Relative paths are relative to the managed root; absolute paths are allowed
        # only if they resolve inside that same fixed root.
        resolved = (self._workspace / candidate if not candidate.is_absolute() else candidate).resolve(strict=False)
        root = self._workspace.resolve()
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise SocialAccountsError("file_outside_managed_workspace", "youtube") from exc
        current = root
        for part in resolved.relative_to(root).parts:
            current = current / part
            if current.is_symlink():
                raise SocialAccountsError("unsafe_media_path", "youtube")
        if not resolved.exists() or not resolved.is_file() or stat.S_ISLNK(resolved.stat().st_mode):
            raise SocialAccountsError("managed_video_not_found", "youtube")
        if resolved.stat().st_size <= 0:
            raise SocialAccountsError("empty_video_file", "youtube")
        return resolved

    @staticmethod
    def _validate_public_media_url(value: str, *, image: bool) -> None:
        try:
            parsed = urlsplit(value)
        except ValueError as exc:
            raise SocialAccountsError("invalid_media_url", "instagram") from exc
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.port not in (None, 443):
            raise SocialAccountsError("public_https_media_url_required", "instagram")
        hostname = parsed.hostname.lower()
        if hostname in {"localhost", "localhost.localdomain"}:
            raise SocialAccountsError("private_media_url_denied", "instagram")
        try:
            import ipaddress
            literal = ipaddress.ip_address(hostname)
        except ValueError:
            literal = None
        if literal is not None and (literal.is_private or literal.is_loopback or literal.is_link_local
                                    or literal.is_multicast or literal.is_reserved or literal.is_unspecified):
            raise SocialAccountsError("private_media_url_denied", "instagram")
        query_keys = {key.lower() for key in parse_qs(parsed.query, keep_blank_values=True)}
        if query_keys & {"access_token", "token", "authorization", "secret", "client_secret"}:
            raise SocialAccountsError("sensitive_media_url_denied", "instagram")
        if image and parsed.path and not parsed.path.lower().endswith((".jpg", ".jpeg")):
            raise SocialAccountsError("instagram_jpeg_required", "instagram")
        try:
            addresses = socket.getaddrinfo(parsed.hostname, 443, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise SocialAccountsError("media_host_unresolvable", "instagram") from exc
        for row in addresses:
            address = row[4][0]
            try:
                import ipaddress
                ip = ipaddress.ip_address(address)
            except ValueError as exc:
                raise SocialAccountsError("media_host_unresolvable", "instagram") from exc
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
                raise SocialAccountsError("private_media_url_denied", "instagram")

    @staticmethod
    def _validate_upload_location(location: Any) -> None:
        if not isinstance(location, str):
            raise SocialAccountsError("missing_upload_location", "youtube")
        try:
            parsed = urlsplit(location)
        except ValueError as exc:
            raise SocialAccountsError("invalid_upload_location", "youtube") from exc
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443) or host not in PUBLIC_HOSTS:
            raise SocialAccountsError("untrusted_upload_location", "youtube")


SOCIAL_TOOLS = [
    {"type": "function", "function": {"name": "social_account_status", "description": "Read verified connection status for Instagram and YouTube.",
     "parameters": {"type": "object", "properties": {"platform": {"type": "string", "enum": ["instagram", "youtube"]}}}}},
    {"type": "function", "function": {"name": "list_social_content", "description": "Read the verified account's own content and statistics.",
     "parameters": {"type": "object", "required": ["platform"], "properties": {"platform": {"type": "string", "enum": ["instagram", "youtube"]}}}}},
    {"type": "function", "function": {"name": "prepare_social_post", "description": "Create a local pending draft; no network write or publish occurs.",
     "parameters": {"type": "object", "required": ["platform"], "properties": {
         "platform": {"type": "string", "enum": ["instagram", "youtube"]},
         "media_type": {"type": "string", "enum": ["IMAGE", "REELS"]},
         "media_url": {"type": "string"}, "image_url": {"type": "string"}, "video_url": {"type": "string"},
         "caption": {"type": "string"}, "title": {"type": "string"}, "description": {"type": "string"},
         "tags": {"type": "array", "items": {"type": "string"}},
         "visibility": {"type": "string", "enum": ["private", "unlisted", "public"]},
         "local_path": {"type": "string"}, "video_path": {"type": "string"}
     }}}},
    {"type": "function", "function": {"name": "get_social_action", "description": "Read a safe local draft/action record.",
     "parameters": {"type": "object", "required": ["action_id"], "properties": {"action_id": {"type": "string"}}}}},
]


def social_tools() -> list[dict[str, Any]]:
    return copy.deepcopy(SOCIAL_TOOLS)


_default_service: SocialAccounts | None = None
_default_lock = threading.Lock()


def get_social_accounts() -> SocialAccounts:
    global _default_service
    with _default_lock:
        if _default_service is None:
            _default_service = SocialAccounts()
        return _default_service


def execute_tool(name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    return get_social_accounts().execute_tool(name, args)
