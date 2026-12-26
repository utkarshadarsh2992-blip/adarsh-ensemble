from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PWA_DEVICES = ROOT / "controller/pwa/src/components/Devices.tsx"
ADMIN = ROOT / "supabase/functions/controller-admin/index.ts"
LINK = ROOT / "android/app/src/main/java/app/adarsh/ensemble/ControllerLink.kt"
ENGINE = ROOT / "android/app/src/main/java/app/adarsh/ensemble/Engine.kt"


def test_pairing_expiry_is_consistent_across_backend_and_pwa():
    backend = ADMIN.read_text(encoding="utf-8")
    pwa = PWA_DEVICES.read_text(encoding="utf-8")
    assert "Date.now() + 8 * 60_000" in backend
    assert "Code 8 min valid." in pwa
    assert "Code 10 min valid." not in pwa


def test_android_pairing_input_matches_backend_code_shape():
    source = LINK.read_text(encoding="utf-8")
    assert 'code.length !in 16..128' in source
    assert 'Regex("[A-Za-z0-9_-]+")' in source


def test_android_assistant_preserves_supported_self_hosted_models():
    source = LINK.read_text(encoding="utf-8")
    assert '"open_models_server"' in source.split("private val PROVIDERS", 1)[1].split("\n", 1)[0]


def test_pairing_or_sync_completed_during_startup_is_applied_after_engine_ready():
    source = ENGINE.read_text(encoding="utf-8")
    startup = source.split("entry = mod", 1)[1].split("pool.execute { syncControllerReports", 1)[0]
    assert "val pending = controllerApplyPending" in startup
    assert "if (pending)" in startup
    assert "reloadControllerConfigLocked()" in startup
    assert "applyControllerBundleLocked()" in startup
