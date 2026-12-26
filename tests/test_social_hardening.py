"""Focused mocked security regressions for the social account service."""
from __future__ import annotations

import asyncio
import json
import socket

import httpx
import pytest

import social_accounts as sa


PUBLIC_DNS_RESULT = [
    (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
]


def test_missing_or_relative_workspace_fails_closed(monkeypatch, tmp_path):
    monkeypatch.delenv(sa.WORKSPACE_ENV, raising=False)
    with pytest.raises(sa.SocialAccountsError, match="app_private_workspace_required"):
        sa.SocialAccounts()

    monkeypatch.setenv(sa.WORKSPACE_ENV, "relative-workspace")
    with pytest.raises(sa.SocialAccountsError, match="app_private_workspace_required"):
        sa.SocialAccounts()


@pytest.mark.parametrize("store", ["workspace", "actions", "lock"])
def test_symlink_workspace_or_action_store_is_denied(monkeypatch, tmp_path, store):
    real_workspace = tmp_path / "real-workspace"
    real_workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    if store == "workspace":
        workspace = tmp_path / "workspace-link"
        workspace.symlink_to(real_workspace, target_is_directory=True)
    else:
        workspace = real_workspace
        if store == "actions":
            (workspace / "actions").symlink_to(outside, target_is_directory=True)
        else:
            outside_lock = outside / "lock"
            outside_lock.touch()
            (workspace / ".social_accounts.lock").symlink_to(outside_lock)

    monkeypatch.setenv(sa.WORKSPACE_ENV, str(workspace))
    with pytest.raises(sa.SocialAccountsError, match="unsafe_(workspace|action_store)"):
        sa.SocialAccounts(http_transport=httpx.MockTransport(lambda request: pytest.fail("unexpected request")))


def test_tampered_stored_payload_with_original_digest_is_rejected(monkeypatch, tmp_path):
    monkeypatch.setenv(sa.WORKSPACE_ENV, str(tmp_path))
    monkeypatch.setattr(sa.socket, "getaddrinfo", lambda *args, **kwargs: PUBLIC_DNS_RESULT)
    transport = httpx.MockTransport(lambda request: pytest.fail(f"unexpected request: {request}"))
    service = sa.SocialAccounts(http_transport=transport)

    draft = service.prepare_post({
        "platform": "instagram",
        "media_type": "IMAGE",
        "media_url": "https://cdn.example/photo.jpg",
        "caption": "original caption",
    })
    action_path = tmp_path / "actions" / f"{draft['action_id']}.json"
    stored = json.loads(action_path.read_text(encoding="utf-8"))
    stored["payload"]["caption"] = "tampered caption"
    action_path.write_text(json.dumps(stored), encoding="utf-8")

    with pytest.raises(sa.SocialAccountsError, match="payload_digest_mismatch"):
        service.confirmation_summary(draft["action_id"], draft["payload_digest"])
    with pytest.raises(sa.SocialAccountsError, match="payload_digest_mismatch"):
        asyncio.run(service.confirm_and_publish(
            draft["action_id"], draft["payload_digest"],
            lambda record: {"status": "PASS", "current": True, "human_approved": True},
        ))


def test_instagram_container_polling_sleeps_one_minute_and_stops_at_five_checks(
    monkeypatch, tmp_path
):
    monkeypatch.setenv(sa.WORKSPACE_ENV, str(tmp_path))
    monkeypatch.setenv(sa.INSTAGRAM_TOKEN_ENV, "instagram-test-token")
    monkeypatch.setattr(sa.socket, "getaddrinfo", lambda *args, **kwargs: PUBLIC_DNS_RESULT)
    sleep_calls = []
    poll_calls = []

    async def fake_sleep(seconds):
        sleep_calls.append(seconds)

    monkeypatch.setattr(sa.asyncio, "sleep", fake_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/v27.0/me":
            return httpx.Response(200, json={"user_id": "ig-user-1", "username": "creator"}, request=request)
        if request.method == "POST" and request.url.path == "/v27.0/ig-user-1/media":
            return httpx.Response(200, json={"id": "container-1"}, request=request)
        if request.method == "GET" and request.url.path == "/v27.0/container-1":
            poll_calls.append(request)
            return httpx.Response(200, json={"status_code": "IN_PROGRESS"}, request=request)
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    service = sa.SocialAccounts(http_transport=httpx.MockTransport(handler))
    draft = service.prepare_post({
        "platform": "instagram",
        "media_type": "IMAGE",
        "media_url": "https://cdn.example/photo.jpg",
        "caption": "poll me",
    })

    with pytest.raises(sa.SocialAccountsError, match="instagram_container_not_ready"):
        asyncio.run(service.confirm_and_publish(
            draft["action_id"], draft["payload_digest"],
            lambda record: {"status": "PASS", "current": True, "human_approved": True},
        ))

    assert len(poll_calls) == 5
    assert sleep_calls == [60, 60, 60, 60]
    assert service.get_action(draft["action_id"])["status"] == "FAILED"


@pytest.mark.parametrize("statuses", [("IN_PROGRESS", "FINISHED"), ("ERROR",)])
def test_instagram_publishes_only_after_finished_container(monkeypatch, tmp_path, statuses):
    monkeypatch.setenv(sa.WORKSPACE_ENV, str(tmp_path))
    monkeypatch.setenv(sa.INSTAGRAM_TOKEN_ENV, "instagram-test-token")
    monkeypatch.setattr(sa.socket, "getaddrinfo", lambda *args, **kwargs: PUBLIC_DNS_RESULT)
    calls, waits, remaining = [], [], list(statuses)

    async def fake_sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(sa.asyncio, "sleep", fake_sleep)

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.method == "GET" and request.url.path == "/v27.0/me":
            body = {"user_id": "ig-user-1", "username": "creator"}
        elif request.method == "POST" and request.url.path == "/v27.0/ig-user-1/media":
            body = {"id": "container-1"}
        elif request.method == "GET" and request.url.path == "/v27.0/container-1":
            body = {"status_code": remaining.pop(0)}
        elif request.method == "POST" and request.url.path == "/v27.0/ig-user-1/media_publish":
            assert not remaining and statuses[-1] == "FINISHED"
            body = {"id": "published-media-1"}
        else:
            raise AssertionError(f"unexpected request: {request.method} {request.url}")
        return httpx.Response(200, json=body, request=request)

    service = sa.SocialAccounts(http_transport=httpx.MockTransport(handler))
    draft = service.prepare_post({"platform": "instagram", "media_type": "REELS",
                                  "media_url": "https://cdn.example/video.mp4", "caption": "test"})
    gate = lambda record: {"status": "PASS", "current": True, "human_approved": True}
    operation = service.confirm_and_publish(draft["action_id"], draft["payload_digest"], gate)
    if statuses[-1] == "FINISHED":
        result = asyncio.run(operation)
        assert result["status"] == "PUBLISHED"
        assert result["result"]["media_id"] == "published-media-1"
        assert waits == [60]
        assert calls[-1] == ("POST", "/v27.0/ig-user-1/media_publish")
    else:
        with pytest.raises(sa.SocialAccountsError, match="instagram_container_failed"):
            asyncio.run(operation)
        assert not any(path.endswith("/media_publish") for _, path in calls)
        assert waits == []
        assert service.get_action(draft["action_id"])["status"] == "FAILED"
