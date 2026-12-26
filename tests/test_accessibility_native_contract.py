"""Static contracts for the native editor accessibility transport."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "android/app/src/main/java/app/adarsh/ensemble"
RES = ROOT / "android/app/src/main/res"


def source(name: str) -> str:
    return (NATIVE / name).read_text(encoding="utf-8")


def test_manifest_declares_only_user_enabled_system_bound_service():
    manifest = (ROOT / "android/app/src/main/AndroidManifest.xml").read_text(encoding="utf-8")
    config = (RES / "xml/editor_accessibility_service.xml").read_text(encoding="utf-8")
    assert 'android:name=".EditorAccessibilityService"' in manifest
    assert 'android:permission="android.permission.BIND_ACCESSIBILITY_SERVICE"' in manifest
    assert 'android:exported="true"' in manifest
    assert 'android:name="android.accessibilityservice.AccessibilityService"' in manifest
    assert 'android:resource="@xml/editor_accessibility_service"' in manifest
    assert 'android:canRetrieveWindowContent="true"' in config
    assert 'android:canPerformGestures="true"' in config
    assert 'typeWindowContentChanged' in config
    assert 'typeViewScrolled' in config


def test_phone_control_is_memory_only_and_consent_is_bounded_exactly_once():
    phone = source("PhoneControl.kt")
    assert "internal fun startSession" in phone
    assert "fun confirmSession(activity: Activity" in phone
    assert "CONFIRMATION_TIMEOUT_MS = 15_000L" in phone
    assert "AtomicBoolean(false)" in phone
    assert "ActivityLifecycleCallbacks" in phone
    assert "confirmationGeneration" in phone
    assert 'share_screen' in phone
    assert "CAPCUT_PACKAGE = \"com.lemon.lvoverseas\"" in phone
    assert "ALIGHT_MOTION_PACKAGE = \"com.alightcreative.motion\"" in phone
    assert "main.removeCallbacks(timeout)" in phone


def test_request_gate_is_single_lease_and_stop_clears_before_engine_cancel():
    phone = source("PhoneControl.kt")
    stop = phone.split("private fun stopInternal", 1)[1].split("private fun validateLease", 1)[0]
    assert "session = null" in stop
    assert "if (cancelEngine) old?.requestId?.let { Engine.cancel(it) }" in stop
    assert "s.requestId != null" in phone
    assert "s.model != model || s.editor != editor" in phone
    assert "EXECUTE_LIMIT_MS = 5_000L" in phone
    assert "CountDownLatch(1)" in phone
    assert 'stopInternal("finished", cancelEngine = false, expectedLease = lease)' in phone
    assert 'stopInternal("operation_timeout", expectedLease = lease)' in phone
    assert "main.removeCallbacksAndMessages(null)" not in phone


def test_service_uses_editor_only_packages_bounded_sanitized_snapshots_and_safe_capture():
    service = source("EditorAccessibilityService.kt")
    assert 'packageNames = arrayOf(CAPCUT_PACKAGE, ALIGHT_MOTION_PACKAGE)' in service
    assert "MAX_NODES = 160" in service and "MAX_DEPTH = 20" in service
    assert "SNAPSHOT_MAX_AGE_MS = 10_000L" in service
    assert "isAccessibilityDataSensitive" in service
    assert "ACTION_SET_TEXT" in service
    assert "GestureDescription" in service
    assert "takeScreenshotOfWindow" in service
    assert "Build.VERSION.SDK_INT < 34" in service
    assert "MAX_IMAGE_BYTES = 2 * 1024 * 1024" in service
    assert "TYPE_ACCESSIBILITY_OVERLAY" in service
    assert "Engine" not in service
    # Generic editor chrome is not a whole-tree blocker; risk checks are target/dialog scoped.
    assert 'if (op != "observe" && isRiskyActiveScreen(root))' in service
    assert "isRiskyGesturePath" in service
    assert "riskyContext" in service
    assert 'snapshot?.id != request.optString("snapshot_id")' in service
    assert "screenSafeForCapture(root)" in service
    assert "hardware.close()" in service
    assert "ACTION_SCREEN_OFF" in service
    assert "!ref.node.refresh()" in service
    assert '"com.lemon.lvoverseas"' in (ROOT / "android/app/src/main/AndroidManifest.xml").read_text()
