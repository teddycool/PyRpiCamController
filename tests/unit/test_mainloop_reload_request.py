"""Tests for lock-safe reload request consumption in MainLoop."""

import os
import sys
import types

import pytest


if "RPi.GPIO" not in sys.modules:
    rpi_package = types.ModuleType("RPi")
    gpio_module = types.ModuleType("RPi.GPIO")
    rpi_package.GPIO = gpio_module
    sys.modules["RPi"] = rpi_package
    sys.modules["RPi.GPIO"] = gpio_module

if "rpi_ws281x" not in sys.modules:
    ws281x_module = types.ModuleType("rpi_ws281x")
    ws281x_module.Adafruit_NeoPixel = object
    ws281x_module.Color = lambda *args: args
    sys.modules["rpi_ws281x"] = ws281x_module

project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(project_root, "CamController"))

import MainLoop as mainloop_module


def test_check_settings_reload_request_consumes_restart_request(monkeypatch, tmp_path):
    reload_file = tmp_path / "reload.txt"
    lock_file = tmp_path / "reload.lock"

    monkeypatch.setattr(mainloop_module.change_tracker, "RESTART_REQUEST_FILE", str(reload_file))
    monkeypatch.setattr(mainloop_module.change_tracker, "RESTART_REQUEST_LOCK_FILE", str(lock_file))

    restart_calls = []
    monkeypatch.setattr(mainloop_module.os, "system", lambda cmd: restart_calls.append(cmd) or 0)

    reload_file.write_text("restart_service\n", encoding="utf-8")

    loop = object.__new__(mainloop_module.MainLoop)
    loop._check_settings_reload_request()

    assert restart_calls == ["sudo systemctl restart camcontroller.service"]
    assert not reload_file.exists()


@pytest.mark.parametrize("command", ["noop", "reload_settings"])
def test_check_settings_reload_request_ignores_unknown_command(monkeypatch, tmp_path, command):
    reload_file = tmp_path / "reload.txt"
    lock_file = tmp_path / "reload.lock"

    monkeypatch.setattr(mainloop_module.change_tracker, "RESTART_REQUEST_FILE", str(reload_file))
    monkeypatch.setattr(mainloop_module.change_tracker, "RESTART_REQUEST_LOCK_FILE", str(lock_file))

    restart_calls = []
    monkeypatch.setattr(mainloop_module.os, "system", lambda cmd: restart_calls.append(cmd) or 0)

    reload_file.write_text(command + "\n", encoding="utf-8")

    loop = object.__new__(mainloop_module.MainLoop)
    loop._check_settings_reload_request()

    assert restart_calls == []
    assert not reload_file.exists()


def test_check_settings_reload_request_no_file_is_noop(monkeypatch, tmp_path):
    reload_file = tmp_path / "reload.txt"
    lock_file = tmp_path / "reload.lock"

    monkeypatch.setattr(mainloop_module.change_tracker, "RESTART_REQUEST_FILE", str(reload_file))
    monkeypatch.setattr(mainloop_module.change_tracker, "RESTART_REQUEST_LOCK_FILE", str(lock_file))

    restart_calls = []
    monkeypatch.setattr(mainloop_module.os, "system", lambda cmd: restart_calls.append(cmd) or 0)

    loop = object.__new__(mainloop_module.MainLoop)
    loop._check_settings_reload_request()

    assert restart_calls == []
