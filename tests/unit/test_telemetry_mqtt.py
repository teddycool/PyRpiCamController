import json
import threading
import time
from types import SimpleNamespace

import pytest
from jinja2 import Environment

from CamController.Connectivity import TelemetryMQTT as telemetry

# These tests directly verify the compatibility factory.
# pylint: disable=protected-access


class FakeInfo:
    def __init__(self, rc=0, acknowledged=True):
        self.rc = rc
        self.acknowledged = acknowledged

    def wait_for_publish(self, timeout=None):
        del timeout
        return None

    def is_published(self):
        return self.acknowledged


class FakeClient:
    def __init__(self, connect=True, acknowledged=True, publish_rc=0):
        self.connect = connect
        self.acknowledged = acknowledged
        self.publish_rc = publish_rc
        self.messages = []
        self.loop_stopped = False
        self.disconnected = False
        self.will = None
        self.on_connect = lambda *_args: None
        self.on_disconnect = lambda *_args: None
        self.credentials = None
        self.reconnect_delay = None
        self.connection = None

    def username_pw_set(self, username, password):
        self.credentials = (username, password)

    def reconnect_delay_set(self, **kwargs):
        self.reconnect_delay = kwargs

    def will_set(self, topic, payload, qos, retain):
        self.will = (topic, payload, qos, retain)

    def connect_async(self, host, port, keepalive):
        self.connection = (host, port, keepalive)

    def loop_start(self):
        if self.connect:
            self.on_connect(self, None, {}, 0)

    def loop_stop(self):
        self.loop_stopped = True

    def disconnect(self):
        self.disconnected = True

    def publish(self, topic, payload, qos, retain):
        self.messages.append((topic, payload, qos, retain))
        return FakeInfo(self.publish_rc, self.acknowledged)


def wait_until(predicate, timeout=1.5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def test_cpu_delta_memory_and_disk_sampling(tmp_path, monkeypatch):
    stat, mem = tmp_path / "stat", tmp_path / "meminfo"
    stat.write_text("cpu 100 0 100 800 0 0 0 0 10 5\n")
    mem.write_text("MemTotal: 1000 kB\nMemAvailable: 250 kB\n")
    monkeypatch.setattr(telemetry.shutil, "disk_usage", lambda _path: SimpleNamespace(total=1000, used=700, free=300))
    sampler = telemetry.SystemSampler(str(stat), str(mem), "/test")
    first = sampler.sample()
    assert first == {"cpu_load_percent": None, "memory_used_percent": 75.0,
                     "disk_used_percent": 70.0, "disk_free_bytes": 300}
    stat.write_text("cpu 140 0 110 850 0 0 0 0 99 99\n")
    assert sampler.sample()["cpu_load_percent"] == 50.0
    assert sampler.sample()["cpu_load_percent"] is None
    stat.write_text("cpu 1 0 1 1\n")
    assert sampler.sample()["cpu_load_percent"] is None
    stat.unlink()
    mem.write_text("MemTotal: 0 kB\nMemAvailable: 0 kB\n")
    monkeypatch.setattr(telemetry.shutil, "disk_usage", lambda _path: (_ for _ in ()).throw(OSError()))
    assert sampler.sample() == dict.fromkeys(first)


def test_payload_schema_snapshot_and_nulls():
    sampler = SimpleNamespace(sample=lambda: {"cpu_load_percent": None, "memory_used_percent": 48,
                                               "disk_used_percent": 20, "disk_free_bytes": 123})
    payload = telemetry.build_payload({
        "device": {"hostname": "cam1", "rpi_type": "Pi 5", "camera_type": "HQ"},
        "system": {"cpu_temp_c": 44.1, "environment_temp_c": float("nan"), "cpu_load_percent": 99,
               "cpu_load_1m": 1.75},
        "mode": " STREAM ",
        "camera": {"resolution_px": (1920, 1080), "interval_seconds": 5,
                   "remote_image_publish_enabled": False},
        "stream": {"resolution_px": [1280, 720], "actual_fps": 23.8,
                   "recording_enabled": True, "youtube_live_enabled": "false"},
    }, sampler)
    assert payload == {
        "schema_version": 1,
        "device": {"hostname": "cam1", "rpi_type": "Pi 5", "camera_type": "HQ"},
        "system": {"cpu_load_percent": None, "cpu_load_1m": 1.75, "memory_used_percent": 48, "cpu_temp_c": 44.1,
                   "environment_temp_c": None, "disk_used_percent": 20, "disk_free_bytes": 123},
        "mode": "stream", "camera": {"resolution_px": [1920, 1080], "interval_seconds": 5,
                                      "remote_image_publish_enabled": False},
        "stream": {"resolution_px": [1280, 720], "actual_fps": 23.8,
                   "recording_enabled": True, "youtube_live_enabled": None}}
    assert json.loads(json.dumps(payload, allow_nan=False)) == payload
    assert telemetry.build_payload({"mode": "invalid", "camera": {"resolution_px": [1, -2]}}, sampler)["mode"] is None
    assert telemetry.build_payload({"mode": "Cam"}, sampler)["mode"] == "cam"


def test_discovery_registry_templates_and_null_availability():
    config = telemetry.TelemetryConfig("device_1", device_name="Test")
    entries = dict(telemetry.discovery_configs(config))
    assert len(entries) == len(telemetry.ENTITIES)
    assert len({entry["unique_id"] for entry in entries.values()}) == len(entries)
    assert set(entries) == {
        f"homeassistant/{entity.component}/device_1/{entity.key}/config"
        for entity in telemetry.ENTITIES
    }
    assert all(value["device"]["identifiers"] == ["device_1"] for value in entries.values())
    assert all(value["state_topic"] == "pyrpicam/device_1/state" for value in entries.values())
    assert all(value["availability_mode"] == "all" for value in entries.values())
    free = entries["homeassistant/sensor/device_1/disk_free_bytes/config"]
    assert free["unit_of_measurement"] == "B" and free["device_class"] == "data_size"
    env = Environment()
    snapshot = {"system": {"disk_free_bytes": 0}, "stream": {"recording_enabled": False, "resolution_px": [640, 480]}}
    assert env.from_string(free["value_template"]).render(value_json=snapshot) == "0"
    recording = entries["homeassistant/binary_sensor/device_1/recording_enabled/config"]
    assert env.from_string(recording["value_template"]).render(value_json=snapshot) == "OFF"
    assert env.from_string(recording["availability"][1]["value_template"]).render(value_json=snapshot) == "online"
    snapshot["stream"]["recording_enabled"] = None
    assert env.from_string(recording["availability"][1]["value_template"]).render(value_json=snapshot) == "offline"
    resolution = entries["homeassistant/sensor/device_1/stream_resolution_px/config"]
    assert env.from_string(resolution["value_template"]).render(value_json=snapshot) == "640x480"
    custom = telemetry.Entity("extra", "Extra", ("camera", "interval_seconds"), unit="s")
    assert len(list(telemetry.discovery_configs(config, [custom]))) == 1


def test_oneshot_acknowledgement_failures_and_cleanup():
    config = telemetry.TelemetryConfig("cam", username="user", password="secret")
    assert "secret" not in repr(config)
    client = FakeClient()
    assert telemetry.publish_discovery_once(config, client_factory=lambda: client, timeout=1)
    count = len(telemetry.ENTITIES)
    assert len(client.messages) == count
    assert [message[0] for message in client.messages] == [topic for topic, _ in telemetry.discovery_configs(config)]
    assert all(json.loads(message[1])["unique_id"] for message in client.messages)
    assert all(message[2:] == (1, True) for message in client.messages)
    assert client.credentials == ("user", "secret")
    assert client.disconnected and client.loop_stopped
    for client in (FakeClient(acknowledged=False), FakeClient(publish_rc=4), FakeClient(connect=False)):
        assert not telemetry.publish_discovery_once(config, timeout=0.1, client_factory=lambda current=client: current)
        assert wait_until(lambda current=client: current.disconnected and current.loop_stopped)


def test_oneshot_timeout_even_when_client_setup_blocks():
    blocker = threading.Event()
    client = FakeClient()
    def factory():
        blocker.wait(1)
        return client
    started = time.monotonic()
    try:
        assert not telemetry.publish_discovery_once(telemetry.TelemetryConfig("cam"), timeout=0.05, client_factory=factory)
        assert time.monotonic() - started < 0.3
    finally:
        blocker.set()
    assert wait_until(lambda: client.disconnected)
    assert not client.messages


def test_sender_reconnect_periodic_and_shutdown():
    config = telemetry.TelemetryConfig("cam", interval_seconds=0.05)
    client = FakeClient()
    count = []
    sender = telemetry.TelemetrySender(config, lambda: count.append(1) or {"mode": "Cam"}, client_factory=lambda: client)
    assert sender.start()
    assert not sender.start()
    assert wait_until(lambda: len(count) >= 2)
    assert client.will == ("pyrpicam/cam/availability", "offline", 1, True)
    assert sender.is_connected()
    assert any(msg[0] == "pyrpicam/cam/availability" and msg[1] == "online" for msg in client.messages)
    assert all(msg[2:] == (1, True) for msg in client.messages)
    states = [json.loads(msg[1]) for msg in client.messages if msg[0].endswith("/state")]
    assert states[0]["mode"] == "cam" and states[0]["system"]["cpu_load_percent"] is None
    configs = [msg for msg in client.messages if msg[0].endswith("/config")]
    assert {msg[0] for msg in configs} == {topic for topic, _ in telemetry.discovery_configs(config)}
    assert all(json.loads(msg[1])["unique_id"] for msg in configs)
    initial_configs = len(configs)
    client.on_disconnect(client, None, 1)
    assert not sender.is_connected()
    client.on_connect(client, None, {}, 0, None)  # v2 callback shape also accepted
    assert wait_until(lambda: sum(msg[0].endswith("/config") for msg in client.messages) >= initial_configs * 2)
    assert sender.stop()
    assert not sender.is_connected()
    assert client.messages[-1][:2] == ("pyrpicam/cam/availability", "offline")
    assert client.disconnected and client.loop_stopped


def test_sender_nonblocking_provider_and_missing_paho(monkeypatch, caplog):
    config = telemetry.TelemetryConfig("cam")
    monkeypatch.setattr(telemetry, "mqtt", None)
    assert not telemetry.TelemetrySender(config, lambda: {}).start()
    assert not telemetry.publish_discovery_once(config, timeout=0.1)
    entered, release = threading.Event(), threading.Event()
    def provider():
        entered.set()
        release.wait(1)
        raise ValueError("password-secret")
    client = FakeClient()
    sender = telemetry.TelemetrySender(config, provider, client_factory=lambda: client)
    assert sender.start() and entered.wait(1)
    assert not sender.stop(timeout=0.01)
    release.set()
    assert sender.stop(timeout=1)
    assert "password-secret" not in caplog.text


def test_snapshot_failures_retry_without_republishing_discovery():
    client = FakeClient()
    calls = []
    def provider():
        calls.append(1)
        raise ValueError("bad snapshot")
    sender = telemetry.TelemetrySender(telemetry.TelemetryConfig("cam", interval_seconds=0.02),
                                       provider, client_factory=lambda: client)
    assert sender.start()
    try:
        assert wait_until(lambda: len(calls) >= 3)
        assert sum(msg[0].endswith("/config") for msg in client.messages) == len(telemetry.ENTITIES)
    finally:
        assert sender.stop()


def test_custom_prefix_and_device_are_grouped_without_collisions():
    first = telemetry.TelemetryConfig("cam_1", discovery_prefix="custom")
    second = telemetry.TelemetryConfig("cam_2", discovery_prefix="custom")
    first_topics = {topic for topic, _ in telemetry.discovery_configs(first)}
    second_topics = {topic for topic, _ in telemetry.discovery_configs(second)}
    assert first_topics.isdisjoint(second_topics)
    assert "custom/sensor/cam_1/cpu_temp_c/config" in first_topics
    assert "custom/binary_sensor/cam_2/recording_enabled/config" in second_topics


def test_paho_version_compatibility(monkeypatch):
    calls = []
    def factory(**kwargs):
        calls.append(kwargs)
        return FakeClient()
    config = telemetry.TelemetryConfig("cam")
    monkeypatch.setattr(telemetry, "mqtt", SimpleNamespace(Client=factory))
    telemetry._new_client(config)
    assert calls[-1] == {"client_id": "cam_telemetry"}
    monkeypatch.setattr(telemetry, "mqtt", SimpleNamespace(Client=factory, CallbackAPIVersion=SimpleNamespace(VERSION1=1)))
    telemetry._new_client(config)
    assert calls[-1] == {"client_id": "cam_telemetry", "callback_api_version": 1}


def test_credentials_are_owner_only_and_config_uses_settings(tmp_path):
    credential_file = tmp_path / "private" / "mqtt.json"
    telemetry.save_credentials("", "secret-value", credential_file)
    assert credential_file.stat().st_mode & 0o777 == 0o600
    assert telemetry.load_credentials(credential_file) == {"username": None, "password": "secret-value"}

    values = {
        "TelemetryMQTT.host": "mqtt.local",
        "TelemetryMQTT.port": 1884,
        "TelemetryMQTT.username": "cam-user",
        "TelemetryMQTT.device_id": "stable_cam",
        "TelemetryMQTT.device_name": "Garden Camera",
        "TelemetryMQTT.discovery_prefix": "ha",
        "TelemetryMQTT.base_topic": "cameras/garden",
        "TelemetryMQTT.interval_seconds": 45,
    }
    config = telemetry.config_from_settings(SimpleNamespace(get=lambda key, default=None: values.get(key, default)),
                                            telemetry.load_credentials(credential_file))
    assert config.host == "mqtt.local" and config.port == 1884
    assert config.username == "cam-user" and config.password == "secret-value"
    assert config.device_id == "stable_cam" and config.topic == "cameras/garden"
    telemetry.save_credentials("", "", credential_file)
    assert not credential_file.exists()


@pytest.mark.parametrize("product,revision", [("Kupspan", "1.2"), ("Holkspan", None)])
def test_discovery_device_metadata(product, revision, tmp_path, monkeypatch):
    version = tmp_path / "VERSION"
    version.write_text("1.8.3\n", encoding="utf-8")
    monkeypatch.setattr(telemetry, "VERSION_FILE", version)
    monkeypatch.setattr(telemetry.socket, "gethostname", lambda: "garden")
    settings = SimpleNamespace(get=lambda _key, default=None: default)
    config = telemetry.config_from_settings(settings, credentials={}, hardware_config={
        "ProductType": product, "HardwareVersion": revision, "Version": 99,
    })
    expected = {"identifiers": ["garden"], "name": f"{product} garden (sensorwebben)",
                "manufacturer": "www.sensorwebben.se", "model": product, "sw_version": "1.8.3"}
    if revision:
        expected["hw_version"] = revision
    assert all(payload["device"] == expected for _, payload in telemetry.discovery_configs(config))

    one_shot, periodic = FakeClient(), FakeClient()
    assert telemetry.publish_discovery_once(config, timeout=1, client_factory=lambda: one_shot)
    sender = telemetry.TelemetrySender(config, lambda: {}, client_factory=lambda: periodic)
    assert sender.start()
    try:
        assert wait_until(lambda: any(message[0].endswith("/config") for message in periodic.messages))
        for client in (one_shot, periodic):
            configs = [json.loads(msg[1])["device"] for msg in client.messages if msg[0].endswith("/config")]
            assert configs and all(device == expected for device in configs)
    finally:
        assert sender.stop()


def test_metadata_missing_versions_and_name_override(tmp_path, monkeypatch):
    monkeypatch.setattr(telemetry, "VERSION_FILE", tmp_path / "missing")
    monkeypatch.setattr(telemetry.socket, "gethostname", lambda: "host")
    settings = SimpleNamespace(get=lambda key, default=None: "Custom name" if key.endswith("device_name") else default)
    config = telemetry.config_from_settings(settings, credentials={}, hardware_config={"Version": 1})
    device = next(iter(telemetry.discovery_configs(config)))[1]["device"]
    assert device == {"identifiers": ["host"], "name": "Custom name",
                      "manufacturer": "www.sensorwebben.se", "model": "Kupspan"}


@pytest.mark.parametrize("device_id", ["", "a/b", "a+", "a#", "a b"])
def test_invalid_device_id(device_id):
    with pytest.raises(ValueError):
        telemetry.TelemetryConfig(device_id)