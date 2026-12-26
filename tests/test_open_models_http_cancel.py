"""Open Models HTTP Stop cancels the server task, not merely the UI waiter."""
import asyncio
import importlib

import pytest


def test_disconnect_cancels_inflight_provider_and_releases_gate(monkeypatch):
    main = importlib.import_module("main")

    async def scenario():
        entered, cleaned = asyncio.Event(), asyncio.Event()
        gate = asyncio.Semaphore(1)
        monkeypatch.setattr(main, "_INFLIGHT", gate)

        async def handle(_body):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()

        class Request:
            async def is_disconnected(self):
                await entered.wait()
                return True

        monkeypatch.setattr(main.chat_adapter, "handle", handle)
        with pytest.raises(main.HTTPException) as error:
            await main._chat_until_disconnect(Request(), {"mode": "open_models"})
        assert error.value.status_code == 499
        assert cleaned.is_set()
        assert not gate.locked()

    asyncio.run(scenario())


def test_outer_request_cancellation_cleans_provider_and_watcher(monkeypatch):
    main = importlib.import_module("main")

    async def scenario():
        entered, cleaned, monitor_cleaned = asyncio.Event(), asyncio.Event(), asyncio.Event()
        monkeypatch.setattr(main, "_INFLIGHT", asyncio.Semaphore(1))

        async def handle(_body):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()

        class Request:
            async def is_disconnected(self):
                try:
                    await asyncio.Event().wait()
                finally:
                    monitor_cleaned.set()

        monkeypatch.setattr(main.chat_adapter, "handle", handle)
        task = asyncio.create_task(main._chat_until_disconnect(Request(), {"mode": "open_models"}))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cleaned.is_set() and monitor_cleaned.is_set()

    asyncio.run(scenario())


def test_success_cleans_disconnect_monitor_without_cancelling_result(monkeypatch):
    main = importlib.import_module("main")

    async def scenario():
        monitor_cleaned = asyncio.Event()
        monkeypatch.setattr(main, "_INFLIGHT", asyncio.Semaphore(1))

        async def handle(_body):
            return {"type": "text", "text": "selected model only"}

        class Request:
            async def is_disconnected(self):
                try:
                    await asyncio.Event().wait()
                finally:
                    monitor_cleaned.set()

        monkeypatch.setattr(main.chat_adapter, "handle", handle)
        result = await main._chat_until_disconnect(Request(), {"mode": "open_models"})
        assert result["text"] == "selected model only"
        assert monitor_cleaned.is_set()

    asyncio.run(scenario())
