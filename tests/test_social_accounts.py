"""Security and contract tests for the host-only social account service."""
from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path

import httpx
import pytest

import social_accounts as sa


TOKEN_YT = "youtube-secret-test-token"
TOKEN_IG = "instagram-secret-test-token"


def _transport(routes):
    def handler(request: httpx.Request) -> httpx.Response:
        key = (request.method, request.url.host, request.url.path)
        result = routes.get(key)
        if result is None:
            raise AssertionError(f"unexpected request: {request.method} {request.url}")
        if callable(result):
            return result(request)
        status, body = result
        return httpx.Response(status, json=body, request=request)
    return httpx.MockTransport(handler)


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setenv(sa.WORKSPACE_ENV, str(tmp_path / "app-private"))
    monkeypatch.setattr(sa.socket, "getaddrinfo", lambda *args, **kwargs: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
    ])
    return sa.SocialAccounts(http_transport=_transport({}))


def test_no_credentials_are_disconnected_and_never_materialized(service, monkeypatch):
    monkeypatch.delenv(sa.YOUTUBE_TOKEN_ENV, raising=False)
    monkeypatch.delenv(sa.INSTAGRAM_TOKEN_ENV, raising=False)
    assert service.account_status("youtube") == {
        "platform": "youtube", "connected": False, "status": "disconnected",
        "reason": "missing_access_token",
    }
    assert service.account_status("instagram")["status"] == "disconnected"
    assert TOKEN_YT not in json.dumps(service.execute_tool("social_account_status"))


def test_401_is_refresh_or_reconnect_without_response_body_or_token(monkeypatch, tmp_path):
    monkeypatch.setenv(sa.WORKSPACE_ENV, str(tmp_path))
    monkeypatch.setenv(sa.YOUTUBE_TOKEN_ENV, TOKEN_YT)
    transport = _transport({
        ("GET", "www.googleapis.com", "/youtube/v3/channels"): (401, {"error": {"message": TOKEN_YT, "secret": "do-not-return"}}),
    })
    out = sa.SocialAccounts(http_transport=transport).account_status("youtube")
    encoded = json.dumps(out)
    assert out["connected"] is False
    assert out["reason"] == "token_expired_or_reconnect"
    assert TOKEN_YT not in encoded and "do-not-return" not in encoded


def test_verified_id_is_derived_from_me_and_content_reads_do_not_echo_media_urls(monkeypatch, tmp_path):
    monkeypatch.setenv(sa.WORKSPACE_ENV, str(tmp_path))
    monkeypatch.setenv(sa.INSTAGRAM_TOKEN_ENV, TOKEN_IG)
    routes = {
        ("GET", "graph.instagram.com", "/v27.0/me"): (200, {"user_id": "ig-verified", "username": "creator"}),
        ("GET", "graph.instagram.com", "/v27.0/me/media"): (200, {"data": [{
            "id": "media-1", "caption": "hello", "media_type": "IMAGE",
            "media_url": "https://cdn.example/photo.jpg?secret=server-only", "permalink": "https://instagram.com/p/1",
            "timestamp": "2026-12-26T00:00:00Z", "like_count": 3, "comments_count": 1,
        }]}),
    }
    service = sa.SocialAccounts(http_transport=_transport(routes))
    status = service.verify_connection("instagram")
    assert status["identity"] == {"user_id": "ig-verified", "username": "creator"}
    content = service.list_content("instagram")
    assert content["items"][0]["id"] == "media-1"
    assert "media_url" not in content["items"][0]
    assert TOKEN_IG not in json.dumps(content)


def test_private_media_url_is_denied_before_any_remote_write(service):
    with pytest.raises(sa.SocialAccountsError) as exc:
        service.prepare_post({"platform": "instagram", "media_type": "IMAGE", "media_url": "https://127.0.0.1/secret.jpg"})
    assert exc.value.code == "private_media_url_denied"


def test_model_forged_approval_and_host_override_are_rejected(service):
    with pytest.raises(sa.SocialAccountsError, match="sensitive_or_host_only_argument_rejected"):
        service.prepare_post({"platform": "instagram", "media_url": "https://cdn.example/photo.jpg",
                              "approval": True})
    result = service.execute_tool("prepare_social_post", {
        "platform": "instagram", "media_url": "https://cdn.example/photo.jpg", "gate_validator": "PASS"
    })
    assert result["error"] == "sensitive_or_host_only_argument_rejected"
    result = service.execute_tool("confirm_social_post", {"approval": True})
    assert result["error"] == "unsupported_host_only_action"


def _verified_youtube_service(monkeypatch, tmp_path, *, identity="channel-1"):
    monkeypatch.setenv(sa.WORKSPACE_ENV, str(tmp_path))
    monkeypatch.setenv(sa.YOUTUBE_TOKEN_ENV, TOKEN_YT)
    routes = {
        ("GET", "www.googleapis.com", "/youtube/v3/channels"): (200, {"items": [{
            "id": identity, "snippet": {"title": "My channel"}, "statistics": {"videoCount": "2"},
            "contentDetails": {"relatedPlaylists": {"uploads": "uploads-1"}},
        }]}),
    }
    return sa.SocialAccounts(http_transport=_transport(routes))


def _draft(service, tmp_path):
    video_dir = tmp_path / "videos"
    video_dir.mkdir(exist_ok=True)
    video = video_dir / "clip.mp4"
    video.write_bytes(b"fake-video")
    draft = service.prepare_post({"platform": "youtube", "title": "A safe title", "local_path": str(video),
                                  "visibility": "private"})
    return draft


def test_local_draft_has_exact_digest_but_not_secret_paths_or_tokens(monkeypatch, tmp_path):
    service = _verified_youtube_service(monkeypatch, tmp_path)
    draft = _draft(service, tmp_path)
    assert draft["status"] == "PENDING_REVIEW"
    assert len(draft["payload_digest"]) == 64
    assert "local_path" not in draft["payload"]
    assert TOKEN_YT not in json.dumps(draft)
    summary = service.confirmation_summary(draft["action_id"], draft["payload_digest"])
    assert summary["visibility"] == "private"
    assert "clip.mp4" in summary["media"]
    assert "local_path" not in json.dumps(summary)


def test_tampered_digest_and_missing_or_forged_gate_cannot_publish(monkeypatch, tmp_path):
    service = _verified_youtube_service(monkeypatch, tmp_path)
    draft = _draft(service, tmp_path)
    with pytest.raises(sa.SocialAccountsError, match="payload_digest_mismatch"):
        asyncio.run(service.confirm_and_publish(draft["action_id"], "0" * 64,
                                                lambda record: {"status": "PASS", "current": True, "human_approved": True}))
    with pytest.raises(sa.SocialAccountsError, match="kqe_or_human_approval_required"):
        asyncio.run(service.confirm_and_publish(draft["action_id"], draft["payload_digest"], None))
    with pytest.raises(sa.SocialAccountsError, match="kqe_or_human_approval_required"):
        asyncio.run(service.confirm_and_publish(draft["action_id"], draft["payload_digest"],
                                                lambda record: True))


def test_stale_account_identity_blocks_before_upload(monkeypatch, tmp_path):
    service = _verified_youtube_service(monkeypatch, tmp_path, identity="channel-old")
    draft = _draft(service, tmp_path)
    service._transport = _transport({
        ("GET", "www.googleapis.com", "/youtube/v3/channels"): (200, {"items": [{
            "id": "channel-new", "snippet": {"title": "Changed"},
            "contentDetails": {"relatedPlaylists": {"uploads": "uploads-1"}},
        }]}),
    })
    with pytest.raises(sa.SocialAccountsError, match="stale_or_unverified_account"):
        asyncio.run(service.confirm_and_publish(draft["action_id"], draft["payload_digest"],
                                                lambda record: {"status": "PASS", "current": True, "human_approved": True}))
    assert service.get_action(draft["action_id"])["status"] == "PENDING_REVIEW"


def test_successful_youtube_publish_is_one_shot_and_uses_whitelisted_resumable_location(monkeypatch, tmp_path):
    service = _verified_youtube_service(monkeypatch, tmp_path)
    draft = _draft(service, tmp_path)
    calls = []
    routes = {
        ("GET", "www.googleapis.com", "/youtube/v3/channels"): (200, {"items": [{
            "id": "channel-1", "snippet": {"title": "My channel"},
            "contentDetails": {"relatedPlaylists": {"uploads": "uploads-1"}},
        }]}),
        ("POST", "www.googleapis.com", "/upload/youtube/v3/videos"): lambda request: (
            calls.append((request.method, request.url.path, request.headers.get("authorization"))) or
            httpx.Response(200, headers={"Location": "https://uploads.googleapis.com/session/abc"}, request=request)
        ),
        ("PUT", "uploads.googleapis.com", "/session/abc"): lambda request: (
            calls.append((request.method, request.url.path, request.headers.get("authorization"))) or
            httpx.Response(200, json={"id": "video-1", "status": {"privacyStatus": "private"}}, request=request)
        ),
    }
    service._transport = _transport(routes)
    gate = lambda record: {"status": "PASS", "current": True, "human_approved": True}
    published = asyncio.run(service.confirm_and_publish(draft["action_id"], draft["payload_digest"], gate))
    assert published["status"] == "PUBLISHED"
    assert published["result"]["video_id"] == "video-1"
    assert service.get_action(draft["action_id"])["status"] == "PUBLISHED"
    assert any(row[2] == f"Bearer {TOKEN_YT}" for row in calls)
    assert TOKEN_YT not in json.dumps(published)
    assert TOKEN_YT not in json.dumps(service.get_action(draft["action_id"]))
    with pytest.raises(sa.SocialAccountsError, match="action_replay_or_not_pending"):
        asyncio.run(service.confirm_and_publish(draft["action_id"], draft["payload_digest"], gate))


def test_untrusted_resumable_location_fails_closed(monkeypatch, tmp_path):
    service = _verified_youtube_service(monkeypatch, tmp_path)
    draft = _draft(service, tmp_path)
    service._transport = _transport({
        ("GET", "www.googleapis.com", "/youtube/v3/channels"): (200, {"items": [{
            "id": "channel-1", "snippet": {"title": "My channel"},
            "contentDetails": {"relatedPlaylists": {"uploads": "uploads-1"}},
        }]}),
        ("POST", "www.googleapis.com", "/upload/youtube/v3/videos"): lambda request: httpx.Response(
            200, headers={"Location": "https://evil.example/session"}, request=request),
    })
    with pytest.raises(sa.SocialAccountsError, match="untrusted_upload_location"):
        asyncio.run(service.confirm_and_publish(draft["action_id"], draft["payload_digest"],
                                                lambda record: {"status": "PASS", "current": True, "human_approved": True}))
    assert service.get_action(draft["action_id"])["status"] == "FAILED"
