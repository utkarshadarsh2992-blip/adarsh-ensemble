"""Android-only egress regressions.

These are source contracts because this checkout has no Android SDK, Gradle wrapper,
emulator, or device. They verify the narrow client behavior that can be audited
without contacting Supabase or exposing credentials.
"""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "android/app/src/main/java/app/adarsh/ensemble"


def source(name: str) -> str:
    return (NATIVE / name).read_text(encoding="utf-8")


def test_startup_does_not_download_the_full_controller_bundle_twice():
    engine = source("Engine.kt")
    startup = engine.split("controller.refreshBeforePython()", 1)[1].split("} catch (t: Throwable)", 1)[0]
    assert "refreshBeforePython()" in engine
    assert "syncControllerReports(force = true)" not in startup
    assert "same full config" in startup
    # Usage uploads remain opportunistic after actual model work.
    assert "pool.execute { syncControllerReports(force = false) }" in engine


def test_news_registration_stops_on_http_402_instead_of_retrying():
    news = source("NewsFcm.kt")
    scheduler = news.split("private fun scheduleRegistration", 1)[1].split("private fun registerOnce", 1)[0]
    register = news.split("private fun registerOnce", 1)[1].split("private fun scheduleUnregister", 1)[0]
    assert "private enum class RegistrationOutcome" in news
    assert "outcome == RegistrationOutcome.RETRY" in scheduler
    assert "if (code == 402)" in register
    assert "return RegistrationOutcome.STOP" in register
    assert 'lastError = "Supabase quota restricted"' in register
    assert "if (!ok && attempt < MAX_RETRIES)" not in scheduler


def test_identical_news_reads_are_coalesced_and_detail_cache_is_bounded():
    news = source("NewsFcm.kt")
    assert 'COALESCED_READ_ACTIONS = setOf("ping", "list", "get", "top", "budget", "settings_get", "patterns")' in news
    assert 'CACHED_READ_ACTIONS = setOf("get")' in news
    assert "readInFlight" in news and "finishRead" in news
    assert 'val key = "$deliveryGeneration:$requestKey"' in news
    assert "MAX_COALESCED_WAITERS = 16" in news
    assert "MAX_READ_CACHE_ENTRIES = 8" in news
    assert "DETAIL_CACHE_MS = 30_000L" in news
    # A read cache cannot survive endpoint changes or a read/write mutation.
    assert 'if (action == "mark") invalidateReadCache()' in news
    assert "invalidateReadCache()" in news.split("fun configureNews", 1)[1].split("fun configureFcm", 1)[0]


def test_kotlin_cache_helper_explicitly_returns_its_result():
    news = source("NewsFcm.kt")
    helper = news.split("private fun cachedReadLocked", 1)[1].split("private fun finishRead", 1)[0]
    assert "return if (cached.expiresAt <= SystemClock.elapsedRealtime())" in helper
    assert "} else cached.response" in helper


def test_delayed_news_callback_requires_the_current_trusted_page():
    activity = source("MainActivity.kt")
    bridge = activity.split("fun newsCall(id: String, json: String)", 1)[1].split("fun setNotify", 1)[0]
    assert "NewsFcm.newsCall(c, id, json) { result ->" in bridge
    assert "ui { a -> if (pageTrusted()) a.js(\"window.__adarshNews" in bridge


def test_removed_open_models_bridge_never_initializes_or_invokes_offline_engine():
    activity = source("MainActivity.kt")
    assert "openModels = OpenModels(" not in activity
    bridge = activity.split("fun openModels(id: String, json: String)", 1)[1].split("/** Installed build", 1)[0]
    assert "REMOVED_OPEN_MODELS_ERROR" in bridge
    assert "deliver(id, null, REMOVED_OPEN_MODELS_ERROR)" in bridge
    assert ".request(" not in bridge
    assert ".chat(" not in bridge
    assert ".cancel(" not in bridge
    assert "Engine.undelivered.remove(id)" in bridge
