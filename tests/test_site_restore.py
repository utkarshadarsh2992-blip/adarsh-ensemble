"""Local-only Website version restore; no provider, network, or destructive overwrite."""
import pytest

import site_builder as sb


@pytest.fixture(autouse=True)
def storage(tmp_path, monkeypatch):
    monkeypatch.setenv("SITES_DIR", str(tmp_path / "sites"))


def project_with_edits():
    original = '<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8"></head><body><h1>Original</h1></body></html>'
    meta = sb.create_project("Saved site", "A local website", "A portfolio", {"index.html": original},
                             preferences={"site_mode": "2d", "language": "ar", "team_enabled": True})
    revised = sb.save_edit(meta["id"], "index.html", original.replace("Original", "Revised"))
    return revised, original


def test_restore_copies_previous_source_into_new_immutable_version():
    project, original = project_with_edits()
    result = sb.handle_local({"op": "restore", "project_id": project["id"], "version": 1,
                              "confirm": True, "expected_current": 2})
    assert result["ok"] is True
    restored = result["project"]
    assert restored["current"] == restored["latest"] == 3
    assert restored["versions"] == [1, 2, 3]
    assert sb.load_files(project["id"], 1)["index.html"] == original
    assert "Revised" in sb.load_files(project["id"], 2)["index.html"]
    assert sb.load_files(project["id"], 3)["index.html"] == original
    assert restored["language"] == "ar" and restored["team_enabled"] is True
    assert restored["previewed_version"] is None


def test_restore_requires_confirmation_and_matching_current_version():
    project, _ = project_with_edits()
    for request, code in [
        ({"version": 1, "expected_current": 2}, "confirm_required"),
        ({"version": 1, "expected_current": 1, "confirm": True}, "conflict"),
        ({"version": 2, "expected_current": 2, "confirm": True}, "bad_version"),
        ({"version": True, "expected_current": 2, "confirm": True}, "bad_version"),
    ]:
        result = sb.handle_local({"op": "restore", "project_id": project["id"], **request})
        assert result["ok"] is False and result["code"] == code
        assert sb.get_project(project["id"])["current"] == 2
        assert sb.get_project(project["id"])["versions"] == [1, 2]


def test_restore_reinstates_version_preferences_when_available():
    project, original = project_with_edits()
    meta = sb._read_meta(project["id"])
    meta.update(language="fr", site_mode="3d", team_enabled=True)
    sb._commit(project["id"], meta, {"index.html": original}, "Changed preferences")
    restored = sb.restore_version(project["id"], 1, confirm=True, expected_current=3)
    assert restored["language"] == "ar" and restored["site_mode"] == "2d"
