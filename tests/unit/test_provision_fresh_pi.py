"""Local-source validation for fresh-Pi provisioning."""

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "provision_fresh_pi_test",
    ROOT / "tools/provision_fresh_pi.py",
)
PROVISIONER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PROVISIONER)

INSTALLER_SPEC = importlib.util.spec_from_file_location(
    "installer_smb_test", ROOT / "tools/install-all-optimized.py"
)
INSTALLER = importlib.util.module_from_spec(INSTALLER_SPEC)
INSTALLER_SPEC.loader.exec_module(INSTALLER)


def make_manager(repo_dir, version="1.9.1"):
    manager = object.__new__(PROVISIONER.ProvisioningManager)
    manager.local = True
    manager.repo_dir = repo_dir
    manager.release_version = version
    return manager


def test_local_source_validation_accepts_matching_version_and_clean_worktree(
    tmp_path, monkeypatch
):
    (tmp_path / "VERSION").write_text("1.9.1\n", encoding="utf-8")
    calls = []

    def git_status(*args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(PROVISIONER.subprocess, "run", git_status)

    make_manager(tmp_path)._validate_local_source()

    assert calls[0][0][0] == [
        "git",
        "status",
        "--porcelain",
        "--untracked-files=all",
    ]


def test_local_source_validation_rejects_version_mismatch(tmp_path, monkeypatch):
    (tmp_path / "VERSION").write_text("1.9.2\n", encoding="utf-8")
    monkeypatch.setattr(
        PROVISIONER.subprocess,
        "run",
        lambda *_args, **_kwargs: pytest.fail("Git should not run after version mismatch"),
    )

    with pytest.raises(PROVISIONER.ProvisioningError, match="does not match"):
        make_manager(tmp_path)._validate_local_source()


def test_local_source_validation_rejects_tracked_worktree_changes(tmp_path, monkeypatch):
    (tmp_path / "VERSION").write_text("1.9.1\n", encoding="utf-8")
    monkeypatch.setattr(
        PROVISIONER.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=0, stdout=" M WebGui/web_app.py\n", stderr=""
        ),
    )

    with pytest.raises(PROVISIONER.ProvisioningError, match="Commit all changes"):
        make_manager(tmp_path)._validate_local_source()


def test_local_source_validation_rejects_untracked_source_files(tmp_path, monkeypatch):
    (tmp_path / "VERSION").write_text("1.9.1\n", encoding="utf-8")
    monkeypatch.setattr(
        PROVISIONER.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=0, stdout="?? new_source.py\n", stderr=""
        ),
    )

    with pytest.raises(PROVISIONER.ProvisioningError, match="Commit all changes"):
        make_manager(tmp_path)._validate_local_source()


@pytest.mark.parametrize(
    ("local", "skip_enrollment", "expected_skip"),
    [(True, False, True), (False, False, False), (False, True, True)],
)
def test_local_provisioning_skips_enrollment(local, skip_enrollment, expected_skip):
    manager = PROVISIONER.ProvisioningManager(
        "192.0.2.1", "pi", "1.9.1", "camera", "test",
        local=local, skip_enrollment=skip_enrollment,
    )

    assert manager.skip_enrollment is expected_skip


def test_local_provisioning_disables_ota_before_installer(monkeypatch):
    manager = PROVISIONER.ProvisioningManager(
        "192.0.2.1", "pi", "1.9.1", "camera", "test", local=True,
    )
    calls = []
    for name in (
        "_validate_local_source", "_validate_local_smb_credentials",
        "_ensure_temp_ssh_keypair", "open_ssh_session",
        "verify_pi_connectivity", "ensure_rpi5_usb_boot_power_setting",
        "download_and_extract", "disable_local_ota", "run_installer",
        "enroll_device", "verify_installation", "apply_post_provision_hardening",
        "print_summary", "close_ssh_session",
    ):
        monkeypatch.setattr(manager, name, lambda name=name: calls.append(name))

    assert manager.provision() == 0
    assert "enroll_device" not in calls
    assert calls.index("download_and_extract") < calls.index("disable_local_ota")
    assert calls.index("disable_local_ota") < calls.index("run_installer")


def test_disable_local_ota_persists_setting(tmp_path, monkeypatch):
    settings_dir = tmp_path / "PyRpiCamController" / "Settings"
    settings_dir.mkdir(parents=True)
    for filename in ("settings_manager.py", "settings_schema.json"):
        shutil.copy(ROOT / "Settings" / filename, settings_dir / filename)
    (settings_dir / "user_settings.json").write_text(
        '{"OtaEnable": true}\n', encoding="utf-8"
    )
    manager = make_manager(tmp_path)

    def run_locally(command, description, check):
        assert check
        subprocess.run(
            command, shell=True, check=True, env={**os.environ, "HOME": str(tmp_path)}
        )

    monkeypatch.setattr(manager, "ssh_run", run_locally)
    manager.disable_local_ota()

    settings = json.loads((settings_dir / "user_settings.json").read_text())
    assert settings["OtaEnable"] is False


def test_local_smb_credentials_require_private_valid_file(tmp_path, monkeypatch):
    manager = make_manager(tmp_path)
    manager.production = False
    credentials = tmp_path / "credentials.json"
    credentials.write_text('{"username":"testuser","password":"testpass"}')
    credentials.chmod(0o600)
    monkeypatch.setattr(manager, "LOCAL_SMB_CREDENTIALS", credentials)

    manager._validate_local_smb_credentials()
    credentials.chmod(0o644)
    with pytest.raises(PROVISIONER.ProvisioningError, match="private"):
        manager._validate_local_smb_credentials()
    credentials.chmod(0o600)
    credentials.write_text('{"username":"testuser","password":"unsafe password"}')
    with pytest.raises(PROVISIONER.ProvisioningError, match="Invalid"):
        manager._validate_local_smb_credentials()
    manager.production = True
    with pytest.raises(PROVISIONER.ProvisioningError, match="production"):
        manager._validate_local_smb_credentials()


def test_local_smb_credentials_require_ota_disabled(tmp_path, monkeypatch):
    settings = tmp_path / "Settings"
    settings.mkdir()
    user_settings = settings / "user_settings.json"
    credentials = tmp_path / "credentials.json"
    credentials.write_text('{"username":"testuser","password":"testpass"}')
    credentials.chmod(0o600)
    monkeypatch.setattr(INSTALLER, "PROJECT_ROOT", str(tmp_path))

    for value in (True, None):
        user_settings.write_text(json.dumps({"OtaEnable": value}))
        with pytest.raises(ValueError, match="OTA"):
            INSTALLER.load_local_smb_credentials(credentials)
    user_settings.write_text('{"OtaEnable": false}')
    assert INSTALLER.load_local_smb_credentials(credentials) == {
        "username": "testuser", "password": "testpass"
    }


@pytest.mark.parametrize("local", [False, True])
def test_samba_uses_expected_credentials_without_password_in_command(
    tmp_path, monkeypatch, local
):
    monkeypatch.setattr(INSTALLER, "get_serial", lambda: "camera")
    monkeypatch.setattr(INSTALLER, "install_package_group", lambda *a, **k: True)
    monkeypatch.setattr(INSTALLER, "run_apt_command", lambda *a, **k: True)
    monkeypatch.setattr(INSTALLER, "run_cmd", lambda *a, **k: True)
    monkeypatch.setattr(INSTALLER.os.path, "exists", lambda path: False)
    monkeypatch.setattr(INSTALLER.secrets, "choice", lambda chars: "X")
    monkeypatch.setattr(
        INSTALLER, "Path",
        lambda path: tmp_path / "pycam_smb.conf"
        if path == "/tmp/pycam_smb.conf" else Path(path),
    )
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(INSTALLER.subprocess, "run", run)
    override = {"username": "testuser", "password": "testpass"} if local else None
    result = INSTALLER.setup_samba(override)
    username, password = ("testuser", "testpass") if local else ("camera_admin", "XXXXXXXX")

    assert result["username"] == username
    assert result["password"] == password
    assert calls[0][0] == ["sudo", "smbpasswd", "-a", "-s", username]
    assert calls[0][1]["input"] == f"{password}\n{password}\n"
    assert f"valid users = {username}" in (tmp_path / "pycam_smb.conf").read_text()


def test_local_provisioner_transfers_credentials_and_removes_remote_file(monkeypatch):
    manager = PROVISIONER.ProvisioningManager(
        "192.0.2.1", "pi", "1.9.1", "camera", "test", local=True,
    )
    commands = []
    path = "/tmp/pycam-local-smb.Abc12345"

    def ssh_run(command, *args, **kwargs):
        commands.append(command)
        return SimpleNamespace(stdout=path)

    monkeypatch.setattr(manager, "ssh_run", ssh_run)
    monkeypatch.setattr(manager, "scp_run", lambda source, target: commands.append(target))
    monkeypatch.setattr(manager, "ssh_stream", lambda command, **kwargs: commands.append(command))
    monkeypatch.setattr(manager, "ensure_services_started", lambda: None)
    manager.run_installer()
    assert path in commands
    assert any(f"--local-smb-credentials {path}" in cmd for cmd in commands)
    assert commands[-1] == f"rm -f -- {path}"


def test_local_provisioner_cleans_up_credentials_on_installer_failure(monkeypatch):
    manager = PROVISIONER.ProvisioningManager(
        "192.0.2.1", "pi", "1.9.1", "camera", "test", local=True,
    )
    commands = []
    path = "/tmp/pycam-local-smb.Abc12345"

    def ssh_run(command, *args, **kwargs):
        commands.append(command)
        return SimpleNamespace(stdout=path)

    def fail_install(*args, **kwargs):
        raise PROVISIONER.ProvisioningError("Installer failed")

    monkeypatch.setattr(manager, "ssh_run", ssh_run)
    monkeypatch.setattr(manager, "scp_run", lambda *args: None)
    monkeypatch.setattr(manager, "ssh_stream", fail_install)
    with pytest.raises(PROVISIONER.ProvisioningError, match="Installer failed"):
        manager.run_installer()
    assert commands[-1] == f"rm -f -- {path}"


def test_release_provisioner_does_not_transfer_local_credentials(monkeypatch):
    manager = PROVISIONER.ProvisioningManager(
        "192.0.2.1", "pi", "1.9.1", "camera", "test",
    )
    commands = []
    monkeypatch.setattr(manager, "ssh_run", lambda *args, **kwargs: pytest.fail("Unexpected SSH"))
    monkeypatch.setattr(manager, "scp_run", lambda *args: pytest.fail("Unexpected SCP"))
    monkeypatch.setattr(manager, "ssh_stream", lambda command, **kwargs: commands.append(command))
    monkeypatch.setattr(manager, "ensure_services_started", lambda: None)
    manager.run_installer()
    assert "--local-smb-credentials" not in commands[0]
