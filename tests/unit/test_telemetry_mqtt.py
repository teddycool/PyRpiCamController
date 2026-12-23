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
        self.on_message = lambda *_args: None
        self.subscriptions = []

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

    def subscribe(self, topic, qos=0):
        self.subscriptions.append((topic, qos))
        return (0, 1)


def wait_until(predicate, timeout=1.5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


@pytest.fixture
def control_settings(tmp_path, monkeypatch):
    for name, filename in (
        ("PENDING_CHANGES_FILE", "pending.json"),
        ("PENDING_CHANGES_LOCK_FILE", "pending.lock"),
        ("RESTART_REQUEST_FILE", "restart.txt"),
        ("RESTART_REQUEST_LOCK_FILE", "restart.lock"),
    ):
        monkeypatch.setattr(telemetry.change_tracker, name, str(tmp_path / filename))
    return telemetry.SettingsManager(user_file=str(tmp_path / "settings.json"))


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
                   "environment_temp_c": None, "second_temp_c": None,
                   "disk_used_percent": 20, "disk_free_bytes": 123},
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


def test_second_temperature_discovery_name_and_unavailable_state():
    config = telemetry.TelemetryConfig("cam", second_temperature_name="Brood")
    entries = dict(telemetry.discovery_configs(config))
    old = entries["homeassistant/sensor/cam/environment_temp_c/config"]
    new = entries["homeassistant/sensor/cam/second_temp_c/config"]
    assert old["unique_id"] == "cam_environment_temp_c"
    assert new["unique_id"] == "cam_second_temp_c"
    assert new["name"] == "Brood"
    template = Environment().from_string(new["availability"][1]["value_template"])
    assert template.render(value_json={"system": {"second_temp_c": None}}) == "offline"
    assert template.render(value_json={"system": {"second_temp_c": 0}}) == "online"


def test_oneshot_acknowledgement_failures_and_cleanup():
    config = telemetry.TelemetryConfig("cam", username="user", password="secret")
    assert "secret" not in repr(config)
    client = FakeClient()
    assert telemetry.publish_discovery_once(config, client_factory=lambda: client, timeout=1)
    count = len(telemetry.ENTITIES)
    count += len(tuple(telemetry.control_discovery_configs(config)))
    assert len(client.messages) == count
    expected_topics = (
        [topic for topic, _ in telemetry.discovery_configs(config)]
        + [topic for topic, _ in telemetry.control_discovery_configs(config)]
    )
    assert [message[0] for message in client.messages] == expected_topics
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
    expected_topics = (
        {topic for topic, _ in telemetry.discovery_configs(config)}
        | {topic for topic, _ in telemetry.control_discovery_configs(config)}
    )
    assert {msg[0] for msg in configs} == expected_topics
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
        assert sum(msg[0].endswith("/config") for msg in client.messages) == (
            len(telemetry.ENTITIES) + len(tuple(telemetry.control_discovery_configs(
                telemetry.TelemetryConfig("cam")
            )))
        )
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


def test_control_discovery_allowlist_and_validation(tmp_path):
    config = telemetry.TelemetryConfig("cam_1", device_name="Test Camera")
    controls = dict(telemetry.control_discovery_configs(config))
    assert set(controls) == {
        "homeassistant/select/cam_1/camera_mode/config",
        "homeassistant/number/cam_1/capture_interval/config",
        "homeassistant/number/cam_1/light_level/config",
        "homeassistant/switch/cam_1/recording/config",
        "homeassistant/switch/cam_1/youtube_live/config",
        "homeassistant/button/cam_1/apply_settings/config",
        "homeassistant/binary_sensor/cam_1/pending_changes/config",
        "homeassistant/binary_sensor/cam_1/restart_requested/config",
    }
    assert controls["homeassistant/select/cam_1/camera_mode/config"]["options"] == ["Cam", "Stream"]
    light = controls["homeassistant/number/cam_1/light_level/config"]
    assert light["command_topic"] == "pyrpicam/cam_1/command/light_level"
    assert (light["min"], light["max"], light["step"], light["unit_of_measurement"]) == (0, 100, 1, "%")
    assert telemetry.validate_control("Mode", "Cam") == "Cam"
    assert telemetry.validate_control("Cam.timeslot", "300") == 300
    assert telemetry.validate_control("Light", "0") == 0
    assert telemetry.validate_control("Light", 100) == 100
    assert telemetry.validate_control("Cam.publishers.recorder.publish", "ON") is True
    with pytest.raises(ValueError):
        telemetry.validate_control("Mode", "Stop")
    with pytest.raises(ValueError):
        telemetry.validate_control("Cam.timeslot", "3601")
    for invalid_light_level in (-1, 101, True, 50.5, "50.5"):
        with pytest.raises(ValueError):
            telemetry.validate_control("Light", invalid_light_level)
    with pytest.raises(ValueError):
        telemetry.validate_control("Cam.publishers.youtube.publish", "maybe")
    with pytest.raises(ValueError):
        telemetry.validate_control("Unknown.setting", True)


def test_apply_control_changes_persists_and_tracks(tmp_path, monkeypatch):
    schema = tmp_path / "schema.json"
    user = tmp_path / "user.json"
    schema.write_text(json.dumps({"settings": {
        "Mode": {"value": "Cam", "type": "enum", "options": ["Cam", "Stream"]},
        "Light": {"value": 60, "type": "int", "min": 0, "max": 100},
        "Cam": {
            "timeslot": {"value": 60, "type": "int", "min": 1, "max": 3600},
            "publishers": {
                "recorder": {"publish": {"value": False, "type": "bool"}},
                "youtube": {"publish": {"value": False, "type": "bool"}},
            },
        },
    }}), encoding="utf-8")
    manager = telemetry.SettingsManager(str(schema), str(user))
    tracked = []
    monkeypatch.setattr(telemetry.change_tracker, "track_changes", lambda changes: tracked.append(changes))
    result = telemetry.apply_control_changes(manager, {
        "Mode": "Stream",
        "Cam.timeslot": 300,
        "Light": 35,
        "Cam.publishers.recorder.publish": True,
    })
    assert result["Mode"] == "Stream"
    assert result["Cam.timeslot"] == 300
    assert result["Light"] == 35
    assert tracked == [result]
    reloaded = telemetry.SettingsManager(str(schema), str(user))
    assert reloaded.get("Mode") == "Stream"
    assert reloaded.get("Cam.timeslot") == 300
    assert reloaded.get("Light") == 35
    assert reloaded.get("Cam.publishers.recorder.publish") is True
    with pytest.raises(ValueError):
        telemetry.apply_control_changes(manager, {"Unknown.setting": True})


def test_control_subscriber_rejects_retained_and_publishes_ack(monkeypatch, control_settings):
    client = FakeClient()
    manager = control_settings
    sender = telemetry.TelemetrySender(
        telemetry.TelemetryConfig("cam"),
        lambda: {},
        client_factory=lambda: client,
        settings_manager=manager,
    )
    sender._on_connect(client, None, {}, 0)
    assert {topic for topic, _ in client.subscriptions} >= {
        "pyrpicam/cam/command/mode",
        "pyrpicam/cam/command/capture_interval",
        "pyrpicam/cam/command/light_level",
        "pyrpicam/cam/command/recording",
        "pyrpicam/cam/command/youtube",
        "pyrpicam/cam/command/config",
        "pyrpicam/cam/command/apply",
    }
    sender._handle_control_message(client, "pyrpicam/cam/command/mode", b"Cam", retained=True)
    sender._handle_control_message(client, "pyrpicam/cam/command/light_level", b"40", retained=True)
    assert not any(message[0].endswith("/command_ack") for message in client.messages)

    monkeypatch.setattr(telemetry, "apply_control_changes",
                        lambda _manager, changes: dict(changes))
    sender._handle_control_message(client, "pyrpicam/cam/command/mode", b"Cam", retained=False)
    ack = json.loads(next(message[1] for message in client.messages if message[0].endswith("/command_ack")))
    assert ack["status"] == "stored" and ack["value"] == "Cam"
    sender._handle_control_message(client, "pyrpicam/cam/command/light_level", b"40", retained=False)
    ack = json.loads([message[1] for message in client.messages if message[0].endswith("/command_ack")][-1])
    assert ack["status"] == "stored" and ack["value"] == 40


def test_settings_state_distinguishes_saved_loaded_and_queued_restart(control_settings):
    manager = control_settings
    loaded = telemetry.control_settings_snapshot(manager)
    assert loaded == {
        "mode": "Cam", "capture_interval": 60, "light_level": 60, "recording": False, "youtube": False,
    }
    initial = telemetry.build_settings_state(manager, loaded)
    assert initial["saved"] == initial["loaded"] == loaded
    assert initial["pending_changes"] is False

    telemetry.apply_control_changes(manager, {
        "Mode": "Stream", "Cam.timeslot": 300, "Light": 35,
        "Cam.publishers.recorder.publish": True,
    })
    saved = telemetry.build_settings_state(manager, loaded)
    assert saved["saved"] == {
        "mode": "Stream", "capture_interval": 300, "light_level": 35, "recording": True, "youtube": False,
    }
    assert saved["loaded"] == loaded
    assert saved["tracked_changes"] == 4
    assert saved["pending_changes"] is True
    assert saved["restart_requested"] is False

    telemetry.change_tracker.request_restart()
    requested = telemetry.build_settings_state(manager, loaded)
    assert requested["tracked_changes"] == 0
    assert requested["pending_changes"] is True
    assert requested["restart_requested"] is True
    assert requested["loaded"] == loaded

    assert telemetry.change_tracker.consume_restart() == "restart_service"
    restarted = telemetry.SettingsManager(manager.schema_file, manager.user_file)
    active = telemetry.build_settings_state(restarted, telemetry.control_settings_snapshot(restarted))
    assert active["loaded"] == saved["saved"]
    assert active["pending_changes"] is False
    assert active["restart_requested"] is False


@pytest.mark.parametrize("failure", ["saved", "tracking", "invalid_value"])
def test_settings_state_reports_unknown_instead_of_false_success(control_settings, tmp_path, failure, caplog):
    manager = control_settings
    loaded = telemetry.control_settings_snapshot(manager)
    if failure == "saved":
        (tmp_path / "settings.json").write_text('{"secret": "private-value",')
    elif failure == "tracking":
        (tmp_path / "pending.json").write_text('{"secret": "private-value",')
    else:
        (tmp_path / "settings.json").write_text('{"Cam": {"publishers": {"recorder": {"publish": "invalid"}}}}')
    state = telemetry.build_settings_state(manager, loaded)
    assert state["pending_changes"] is None
    assert state["loaded"] == loaded
    if failure == "saved":
        assert all(value is None for value in state["saved"].values())
    elif failure == "tracking":
        assert state["tracked_changes"] is None
    else:
        assert state["saved"]["recording"] is None
    assert "private-value" not in json.dumps(state)
    assert "private-value" not in caplog.text
    assert caplog.records


def test_control_discovery_reads_saved_values_and_exposes_loaded_attributes(control_settings):
    manager = control_settings
    loaded = telemetry.control_settings_snapshot(manager)
    telemetry.apply_control_changes(manager, {
        "Mode": "Stream", "Light": 45, "Cam.publishers.recorder.publish": True,
    })
    state = telemetry.build_settings_state(manager, loaded)
    configs = dict(telemetry.control_discovery_configs(telemetry.TelemetryConfig("cam")))
    mode = configs["homeassistant/select/cam/camera_mode/config"]
    light = configs["homeassistant/number/cam/light_level/config"]
    recording = configs["homeassistant/switch/cam/recording/config"]
    pending = configs["homeassistant/binary_sensor/cam/pending_changes/config"]
    environment = Environment()
    assert mode["state_topic"] == light["state_topic"] == recording["state_topic"] == "pyrpicam/cam/settings/state"
    assert mode["json_attributes_topic"] == mode["state_topic"]
    assert environment.from_string(mode["value_template"]).render(value_json=state) == "Stream"
    assert environment.from_string(light["value_template"]).render(value_json=state) == "45"
    assert state["loaded"]["light_level"] == 60
    assert environment.from_string(recording["value_template"]).render(value_json=state) == "ON"
    assert environment.from_string(pending["value_template"]).render(value_json=state) == "ON"
    state["saved"]["recording"] = None
    assert environment.from_string(recording["value_template"]).render(value_json=state) == "unknown"
    assert environment.from_string(recording["availability"][1]["value_template"]).render(value_json=state) == "offline"


def test_sender_refreshes_settings_on_command_without_waiting_for_telemetry(control_settings):
    manager = control_settings
    client = FakeClient()
    snapshots = []
    sender = telemetry.TelemetrySender(
        telemetry.TelemetryConfig("cam", interval_seconds=120),
        lambda: snapshots.append(1) or {"mode": "Cam"},
        client_factory=lambda: client, settings_manager=manager,
    )
    topic = "pyrpicam/cam/settings/state"

    def states():
        return [json.loads(message[1]) for message in client.messages if message[0] == topic]

    assert sender.start()
    try:
        assert wait_until(lambda: bool(states()))
        assert wait_until(lambda: len(snapshots) == 1)
        client.on_message(client, None, SimpleNamespace(
            topic="pyrpicam/cam/command/capture_interval", payload=b"300", retain=False,
        ))
        assert wait_until(lambda: states()[-1]["saved"]["capture_interval"] == 300)
        assert states()[-1]["loaded"]["capture_interval"] == 60
        assert states()[-1]["pending_changes"] is True
        assert len(snapshots) == 1
        assert all(message[2:] == (1, True) for message in client.messages if message[0] == topic)
        client.on_message(client, None, SimpleNamespace(
            topic="pyrpicam/cam/command/apply", payload=b"PRESS", retain=False,
        ))
        assert wait_until(lambda: states()[-1]["restart_requested"] is True)
        assert states()[-1]["pending_changes"] is True
    finally:
        assert sender.stop()


def test_sender_observes_external_settings_and_keeps_loaded_values_on_reconnect(control_settings):
    manager = control_settings
    client = FakeClient()
    sender = telemetry.TelemetrySender(
        telemetry.TelemetryConfig("cam", interval_seconds=0.02),
        lambda: {}, client_factory=lambda: client, settings_manager=manager,
    )

    def latest():
        states = [json.loads(message[1]) for message in client.messages
                  if message[0] == "pyrpicam/cam/settings/state"]
        return states[-1] if states else None

    assert sender.start()
    try:
        assert wait_until(lambda: latest() is not None)
        external = telemetry.SettingsManager(manager.schema_file, manager.user_file)
        external.set("Cam.publishers.youtube.publish", True)
        external.set("Cam.publishers.youtube.stream_key", "private-stream-key")
        assert wait_until(lambda: latest()["saved"]["youtube"] is True)
        assert latest()["loaded"]["youtube"] is False
        assert latest()["pending_changes"] is True
        assert latest()["tracked_changes"] == 0
        assert "private-stream-key" not in json.dumps(latest())
        count = len(client.messages)
        client.on_disconnect(client, None, 1)
        client.on_connect(client, None, {}, 0)
        assert wait_until(lambda: any(message[0] == "pyrpicam/cam/settings/state"
                                     for message in client.messages[count:]))
        assert latest()["loaded"]["youtube"] is False
        assert latest()["saved"]["youtube"] is True
    finally:
        assert sender.stop()


@pytest.mark.parametrize("device_id", ["", "a/b", "a+", "a#", "a b"])
def test_invalid_device_id(device_id):
    with pytest.raises(ValueError):
        telemetry.TelemetryConfig(device_id)