"""Tests for transactional MainLoop state transitions."""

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

from MainLoop import MainLoop
from CamStates.state_names import StateName


class _Settings:
    def get_dict(self):
        return {}


class _State:
    def __init__(self, initialize_error=None):
        self.initialize_error = initialize_error
        self.cleanup_calls = 0
        self.initialize_calls = 0

    def cleanup(self):
        self.cleanup_calls += 1

    def initialize(self, settings):
        self.initialize_calls += 1
        if self.initialize_error:
            raise self.initialize_error


def test_failed_transition_restores_previous_state():
    """A target that cannot initialize must never become the active state."""
    loop = object.__new__(MainLoop)
    previous = _State()
    target = _State(RuntimeError("camera import failed"))
    loop._settings = _Settings()
    loop._hardware_config = {"CamChip": "PiCamHQ"}
    loop._initState = previous
    loop._currentstate = previous
    loop.states = {
        StateName.INIT: previous,
        StateName.POST: target,
    }

    with pytest.raises(RuntimeError, match="camera import failed"):
        loop.set_state(StateName.POST)

    assert loop._currentstate is previous
    assert previous.cleanup_calls == 1
    assert previous.initialize_calls == 1
    assert target.initialize_calls == 1


def test_successful_transition_commits_target_state():
    loop = object.__new__(MainLoop)
    previous = _State()
    target = _State()
    loop._settings = _Settings()
    loop._hardware_config = {}
    loop._initState = previous
    loop._currentstate = previous
    loop.states = {
        StateName.INIT: previous,
        StateName.POST: target,
    }

    loop.set_state(StateName.POST)

    assert loop._currentstate is target
    assert target.initialize_calls == 1


def test_same_state_transition_is_noop():
    loop = object.__new__(MainLoop)
    active = _State()
    loop._settings = _Settings()
    loop._hardware_config = {}
    loop._initState = active
    loop._currentstate = active
    loop.states = {
        StateName.INIT: active,
    }

    loop.set_state(StateName.INIT)

    assert loop._currentstate is active
    assert active.cleanup_calls == 0
    assert active.initialize_calls == 0


def test_reentrant_transition_request_is_ignored():
    loop = object.__new__(MainLoop)
    active = _State()
    target = _State()
    loop._settings = _Settings()
    loop._hardware_config = {}
    loop._initState = active
    loop._currentstate = active
    loop._state_transition_in_progress = True
    loop.states = {
        StateName.INIT: active,
        StateName.POST: target,
    }

    loop.set_state(StateName.POST)

    assert loop._currentstate is active
    assert active.cleanup_calls == 0
    assert target.initialize_calls == 0


def test_mqtt_sender_uses_camera_hardware_config(monkeypatch, tmp_path):
    from MainLoop import TelemetryMQTT

    version = tmp_path / "VERSION"
    version.write_text("1.8.3\n", encoding="utf-8")
    monkeypatch.setattr(TelemetryMQTT, "VERSION_FILE", version)
    configs = []

    class Sender:
        def __init__(self, config, *_args, **_kwargs):
            configs.append(config)

        def start(self):
            return True

    monkeypatch.setattr(TelemetryMQTT, "TelemetrySender", Sender)
    loop = object.__new__(MainLoop)
    loop._settings = type("Settings", (), {"get": lambda _self, key, default=None:
                                          True if key == "TelemetryMQTT.enabled" else default})()
    loop._hardware_config = {"ProductType": "Holkspan", "HardwareVersion": "B"}
    loop._start_telemetry_sender()
    assert configs[0].model == "Holkspan"
    assert configs[0].hardware_version == "B"
    assert configs[0].software_version == "1.8.3"


def test_mqtt_snapshot_maps_configured_and_runtime_values():
    loop = object.__new__(MainLoop)
    values = {
        "Mode": "Stream",
        "Cam.publishers.url.publish": False,
        "Cam.publishers.file.publish": True,
        "Cam.publishers.recorder.publish": True,
        "Cam.publishers.youtube.publish": False,
        "Cam.resolution": [1920, 1080],
        "Cam.timeslot": 20,
        "Stream.resolution": [1280, 720],
    }
    loop._settings = type("Settings", (), {"get": lambda _self, key, default=None: values.get(key, default)})()
    loop._hardware_config = {"RpiBoard": "Rpi5", "CamChip": "PiCam3"}
    loop._cputemp = 52.0
    loop._last_cpu_temp_read = __import__("time").monotonic()
    loop._ds18b20temp = 18.5
    loop._last_ds18b20_temp_read = __import__("time").monotonic()
    loop._currentstate = type("State", (), {"get_metrics": lambda _self: {"stream": {"actual_fps": 23.4}}})()

    snapshot = loop._collect_mqtt_snapshot()
    assert snapshot["device"] == {"hostname": snapshot["device"]["hostname"], "rpi_type": "Rpi5", "camera_type": "PiCam3"}
    assert snapshot["camera"] == {
        "remote_image_publish_enabled": True,
        "resolution_px": [1920, 1080],
        "interval_seconds": 20,
    }
    assert snapshot["stream"] == {
        "resolution_px": [1280, 720],
        "actual_fps": 23.4,
        "recording_enabled": True,
        "youtube_live_enabled": False,
    }
    loop._settings.get = lambda key, default=None: "Cam" if key == "Mode" else values.get(key, default)
    assert loop._collect_mqtt_snapshot()["stream"]["actual_fps"] is None
    loop._last_ds18b20_temp_read = 0
    assert loop._collect_mqtt_snapshot()["system"]["environment_temp_c"] is None


def test_sensor_readings_replace_stale_values_and_feed_mqtt():
    loop = object.__new__(MainLoop)
    loop._settings = type("Settings", (), {"get": lambda _self, key, default=None: default})()
    loop._hardware_config = {}
    loop._currentstate = None
    loop._cputemp = None
    loop._last_cpu_temp_read = None
    readings = {"inside": 21.0, "second": -2.0}
    loop._ds18b20tempmonitor = type("Sensors", (), {"read": lambda _self: dict(readings)})()
    loop._read_temperature_sensors()
    snapshot = loop._collect_mqtt_snapshot()["system"]
    assert snapshot["environment_temp_c"] == 21.0
    assert snapshot["second_temp_c"] == -2.0
    readings["inside"] = None
    readings["second"] = None
    loop._read_temperature_sensors()
    snapshot = loop._collect_mqtt_snapshot()["system"]
    assert snapshot["environment_temp_c"] is None
    assert snapshot["second_temp_c"] is None
