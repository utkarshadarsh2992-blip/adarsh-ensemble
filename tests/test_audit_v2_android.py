"""Focused v2 audit regressions for Android-owned code; these are source contracts, not device tests."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "android/app/src/main/java/app/adarsh/ensemble"


def source(name: str) -> str:
    return (NATIVE / name).read_text(encoding="utf-8")


def test_transient_encrypted_key_store_open_failure_does_not_delete_saved_keys():
    keys = source("SecureKeys.kt")
    failure_path = keys.split(
        'val permanent = last?.let { unreadable(it) } ?: false', 1
    )[1].split("private fun unreadable", 1)[0]

    assert re.search(r"if\s*\(!permanent\)\s*throw last\s*\?:", failure_path)
    assert failure_path.index("if (!permanent)") < failure_path.index("ctx.deleteSharedPreferences(FILE)")
    assert "Thread.currentThread().interrupt()" in keys
    assert "OPEN_ATTEMPTS = 3" in keys


def test_reset_after_explicit_permanent_keystore_failure_is_still_supported():
    keys = source("SecureKeys.kt")
    failure_path = keys.split(
        'val permanent = last?.let { unreadable(it) } ?: false', 1
    )[1].split("private fun unreadable", 1)[0]
    assert "ctx.deleteSharedPreferences(FILE)" in failure_path
    assert "return create()" in failure_path
    unreadable = keys.split("private fun unreadable", 1)[1].split("fun get(", 1)[0]
    assert "c is KeyPermanentlyInvalidatedException" in unreadable
    assert "c is UnrecoverableKeyException" in unreadable
    assert 'c.javaClass.name.contains("InvalidProtocolBuffer")' in unreadable


def test_nested_general_security_exception_alone_does_not_delete_saved_keys():
    keys = source("SecureKeys.kt")
    unreadable = keys.split("private fun unreadable", 1)[1].split("fun get(", 1)[0]
    assert "c is GeneralSecurityException" not in unreadable
    assert "c = c.cause" in unreadable
    failure_path = keys.split(
        'val permanent = last?.let { unreadable(it) } ?: false', 1
    )[1].split("private fun unreadable", 1)[0]
    assert re.search(r"if\s*\(!permanent\)\s*throw last\s*\?:", failure_path)
    assert failure_path.index("if (!permanent)") < failure_path.index("ctx.deleteSharedPreferences(FILE)")


def test_bridge_stays_guarded_and_live_video_stays_native_and_bounded():
    bridge = source("AdarshBridge.kt")
    live = source("AdarshLive.kt")
    activity = source("MainActivity.kt")
    methods = re.findall(r"@JavascriptInterface\s+fun (\w+)\(([^)]*)\)([^\n]*)", bridge)
    assert len(methods) >= 40
    for name, _args, _rest in methods:
        body = bridge.split(f"fun {name}(", 1)[1].split("@JavascriptInterface", 1)[0]
        assert "ok()" in body, f"bridge method {name} lost its page trust guard"
    assert "MAX_VIDEO_FRAME_BYTES = 256 * 1024" in live
    assert "MAX_SOCKET_QUEUE_BYTES = 512 * 1024L" in live
    assert "MIN_VIDEO_FRAME_INTERVAL_MS = 900L" in live
    assert "encodeLiveCameraFrame(image)?.let { session.sendVideoFrame(it) }" in activity
    assert "window.__adarshLive" not in activity.split("private fun encodeLiveCameraFrame", 1)[1].split("private fun stopLiveCamera", 1)[0]


def test_live_stop_cancels_delegated_requests_and_releases_audio_focus():
    live = source("AdarshLive.kt")
    stop_audio = live.split("private fun stopAudio()", 1)[1].split("fun stop()", 1)[0]
    stop = live.split("fun stop()", 1)[1]
    assert "cancelPendingGptCalls()" in stop
    assert "Engine.cancel(it.value)" in live
    assert "releaseAudioFocus()" in stop_audio
    assert "audioEpoch.incrementAndGet()" in stop_audio
    assert "oldTrack?.release()" in stop_audio and "oldRecorder?.release()" in stop_audio


def test_manifest_keeps_microphone_camera_and_webview_components_app_scoped():
    manifest = (ROOT / "android/app/src/main/AndroidManifest.xml").read_text(encoding="utf-8")
    assert '<uses-permission android:name="android.permission.RECORD_AUDIO" />' in manifest
    assert '<uses-permission android:name="android.permission.CAMERA" />' in manifest
    assert 'android:name=".WakeWordService"' in manifest and 'android:exported="false"' in manifest
    assert 'android:name=".BackgroundVoiceService"' in manifest and 'android:exported="false"' in manifest
    assert 'android:allowBackup="false"' in manifest
    assert 'android:usesCleartextTraffic="false"' in manifest
