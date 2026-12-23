from types import SimpleNamespace

import pytest

from CamController.IO import DS18B20TempMonitor as sensors
from Settings.settings_manager import SettingsManager


INSIDE = "28-000000000001"
SECOND = "28-000000000002"


@pytest.fixture
def sensor_system(tmp_path, monkeypatch):
    settings = SettingsManager(user_file=str(tmp_path / "settings.json"))
    monkeypatch.setattr(sensors.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0))
    monkeypatch.setattr(sensors.time, "sleep", lambda seconds: None)
    bus = tmp_path / "bus"
    bus.mkdir()
    return sensors.TemperatureSensors(4, settings, bus), settings, bus


def add_sensor(bus, sensor_id, temperature=21000):
    device = bus / sensor_id
    device.mkdir()
    (device / "w1_slave").write_text(f"crc=00 YES\n00 t={temperature}\n")


def test_assigns_single_sensor_and_persists_identity(sensor_system):
    monitor, settings, bus = sensor_system
    assert monitor.read() == {"inside": None, "second": None}
    add_sensor(bus, INSIDE)
    assert monitor.read() == {"inside": 21.0, "second": None}
    assert SettingsManager(user_file=settings.user_file).get(sensors.INSIDE_SETTING) == INSIDE
    (bus / INSIDE / "w1_slave").unlink()
    add_sensor(bus, SECOND)
    assert monitor.read() == {"inside": None, "second": None}
    assert settings.get(sensors.INSIDE_SETTING) == INSIDE


def test_ambiguous_first_discovery_requires_explicit_assignment(sensor_system):
    monitor, settings, bus = sensor_system
    add_sensor(bus, SECOND, -5000)
    add_sensor(bus, INSIDE, 22000)
    assert monitor.read() == {"inside": None, "second": None}
    assert settings.get(sensors.INSIDE_SETTING) == "auto"
    settings.set(sensors.INSIDE_SETTING, INSIDE)
    settings.set(sensors.SECOND_SETTING, SECOND)
    assert monitor.read() == {"inside": 22.0, "second": -5.0}
    (bus / SECOND / "w1_slave").write_text("crc NO\n00 t=-5000\n")
    assert monitor.read() == {"inside": 22.0, "second": None}


def test_duplicate_roles_and_explicit_disable_never_reassign(sensor_system):
    monitor, settings, bus = sensor_system
    add_sensor(bus, INSIDE)
    settings.set(sensors.INSIDE_SETTING, INSIDE)
    settings.set(sensors.SECOND_SETTING, INSIDE)
    assert monitor.read() == {"inside": 21.0, "second": None}
    settings.set(sensors.INSIDE_SETTING, "")
    assert monitor.read() == {"inside": None, "second": 21.0}
    assert settings.get(sensors.INSIDE_SETTING) == ""


def test_auto_assignment_does_not_claim_sensor_concurrently_assigned_to_second(
    sensor_system, monkeypatch
):
    monitor, settings, bus = sensor_system
    add_sensor(bus, INSIDE)
    original = settings.update_if_current

    def concurrent_assignment(*args, **kwargs):
        SettingsManager(user_file=settings.user_file).set(sensors.SECOND_SETTING, INSIDE)
        return original(*args, **kwargs)

    monkeypatch.setattr(settings, "update_if_current", concurrent_assignment)
    assert monitor.read() == {"inside": None, "second": 21.0}
    assert settings.get(sensors.INSIDE_SETTING) == "auto"
    assert settings.get(sensors.SECOND_SETTING) == INSIDE


@pytest.mark.parametrize("response", ["", "crc YES\n", "crc YES\n00 t=oops\n", "crc NO\n00 t=1\n"])
def test_unreadable_sensor_returns_unavailable(sensor_system, response):
    monitor, settings, bus = sensor_system
    add_sensor(bus, INSIDE)
    (bus / INSIDE / "w1_slave").write_text(response)
    assert monitor.read() == {"inside": None, "second": None}


def test_invalid_or_disconnected_sensor_id_cannot_be_read(tmp_path):
    with pytest.raises(ValueError):
        sensors.DS18B20TempMonitor(4, "../bad", tmp_path)
    assert sensors.DS18B20TempMonitor(4, INSIDE, tmp_path).get_temperature() is None
