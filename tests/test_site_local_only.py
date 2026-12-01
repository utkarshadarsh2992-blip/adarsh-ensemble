"""Website requests are Android-only, including older clients using the HTTP chat server."""
import asyncio
import pytest


@pytest.mark.parametrize("op", ["list", "get", "read_file", "save_file", "workspace_get", "workspace_save", "workspace_clear", "plan", "generate", "revise", "export", "delete", "mark"])
def test_http_site_requests_fail_closed_without_files_or_models(tmp_path, monkeypatch, op):
    import chat_adapter
    import site_builder
    monkeypatch.setenv("SITES_DIR", str(tmp_path / "must-not-exist"))

    def forbidden(*args, **kwargs):
        pytest.fail("The HTTP Website route must not call model or storage operations")

    monkeypatch.setattr(site_builder, "handle_local", forbidden)
    monkeypatch.setattr(site_builder, "handle_model", forbidden)
    result = asyncio.run(chat_adapter.handle({"site": {"op": op, "brief": "private phone brief", "workspace": {"brief": "private draft"}}}))
    assert result["ok"] is False and result["code"] == "local_only"
    assert "phone" in result["error"]
    assert not (tmp_path / "must-not-exist").exists()


def test_android_site_storage_stays_private_and_backup_excluded():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    manifest = (root / "android/app/src/main/AndroidManifest.xml").read_text()
    rules = (root / "android/app/src/main/res/xml/data_extraction_rules.xml").read_text()
    engine = (root / "android/app/src/main/java/app/adarsh/ensemble/Engine.kt").read_text()
    entry = (root / "android_entry.py").read_text()
    assert 'android:allowBackup="false"' in manifest
    assert '<exclude domain="file"' in rules
    assert 'application.filesDir.resolve("engine").absolutePath' in engine
    assert 'os.environ["SITES_DIR"] = os.path.join(files_dir, "sites")' in entry
