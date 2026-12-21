"""Device hardware profile generation and OTA preservation."""

import importlib.util
import logging
from pathlib import Path
import shutil
import tarfile

import pytest

from Updates import camcontroller_update_manager as updater


ROOT = Path(__file__).resolve().parents[2]


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("interactive,product,revision", [
    (False, "Kupspan", None),
    (True, "Holkspan's", "rev 'B'"),
])
def test_installer_generates_valid_device_metadata(tmp_path, monkeypatch, interactive, product, revision):
    installer = load_module("installer_metadata_test", ROOT / "tools/install-all-optimized.py")
    profile_dir = tmp_path / "CamController"
    profile_dir.mkdir()
    shutil.copy2(ROOT / "CamController/hwconfig.template.py", profile_dir / "hwconfig.template.py")
    monkeypatch.setattr(installer, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(installer, "detect_model", lambda: {"full_name": "Raspberry Pi 4", "memory_gb": 2})
    monkeypatch.setattr(installer, "log_step", lambda *_args: None)
    if interactive:
        answers = iter([product, revision] + [""] * 8)
        monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    assert installer.configure_hwconfig(interactive=interactive)["success"]
    profile = load_module("generated_hwconfig_test", profile_dir / "hwconfig.py").hwconfig1
    assert profile["ProductType"] == product
    assert profile["HardwareVersion"] == revision
    assert profile["Version"] == 1


@pytest.mark.parametrize("existing", [True, False])
def test_ota_preserves_existing_profile_and_installs_missing_one(tmp_path, monkeypatch, existing):
    source = tmp_path / "source"
    for path in ("CamController/Main.py", "Settings/settings_manager.py", "WebGui/web_app.py", "VERSION"):
        item = source / path
        item.parent.mkdir(parents=True, exist_ok=True)
        item.write_text("new", encoding="utf-8")
    (source / "CamController/hwconfig.py").write_text("package profile", encoding="utf-8")
    (source / "Settings/user_settings.json").write_text("package settings", encoding="utf-8")
    (source / "Settings/.user_settings.json.lock").write_text("package lock", encoding="utf-8")
    (source / "Settings/.settings-crash.tmp").write_text("temporary", encoding="utf-8")
    archive = tmp_path / "update.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(source, arcname="project")
    install = tmp_path / "install"
    if existing:
        (install / "CamController").mkdir(parents=True)
        (install / "CamController/hwconfig.py").write_text("device profile", encoding="utf-8")
    (install / "Settings").mkdir(parents=True)
    (install / "Settings/user_settings.json").write_text("device settings", encoding="utf-8")
    (install / "Settings/.user_settings.json.lock").write_text("device lock", encoding="utf-8")
    lock_inode = (install / "Settings/.user_settings.json.lock").stat().st_ino
    temp = tmp_path / "temp"
    temp.mkdir()
    manager = object.__new__(updater.UpdateManager)
    manager.logger = logging.getLogger("test.ota")
    manager.paths = {"temp": temp, "install_path": install}
    monkeypatch.setattr(manager, "_stop_service", lambda: None)
    monkeypatch.setattr(manager, "_set_permissions", lambda: None)
    monkeypatch.setattr(updater.time, "sleep", lambda _seconds: None)
    manager.install_update(archive)
    assert (install / "CamController/hwconfig.py").read_text(encoding="utf-8") == (
        "device profile" if existing else "package profile")
    assert (install / "CamController/Main.py").read_text(encoding="utf-8") == "new"
    assert (install / "Settings/user_settings.json").read_text(encoding="utf-8") == "device settings"
    assert (install / "Settings/.user_settings.json.lock").stat().st_ino == lock_inode
    assert (install / "Settings/.user_settings.json.lock").read_text(encoding="utf-8") == "device lock"
    assert not (install / "Settings/.settings-crash.tmp").exists()


def test_release_manager_excludes_profile_only_from_ota(tmp_path, monkeypatch):
    release = load_module("release_manager_metadata_test", ROOT / "build-scripts/release_manager.py")
    project = tmp_path / "project"
    (project / "CamController").mkdir(parents=True)
    (project / "CamController/hwconfig.py").write_text("profile", encoding="utf-8")
    (project / "CamController/hwconfig.template.py").write_text("template", encoding="utf-8")
    monkeypatch.setattr(release, "PROJECT_ROOT", project)
    monkeypatch.setattr(release, "RELEASE_DIR", tmp_path / "releases")
    monkeypatch.setattr(release, "DIST_DIR", tmp_path / "dist")
    manager = object.__new__(release.ReleaseManager)
    for package_type in ("full", "ota"):
        archive, _checksum = manager.create_distribution_package("1.0.0", package_type)
        with tarfile.open(archive, "r:gz") as tar:
            names = tar.getnames()
        assert "CamController/hwconfig.template.py" in names
        assert ("CamController/hwconfig.py" in names) == (package_type == "full")