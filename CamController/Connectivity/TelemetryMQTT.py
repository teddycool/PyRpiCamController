"""Independent system telemetry and Home Assistant MQTT discovery.

Callers supply the camera, stream, device and temperature readings; this module
does not infer sensor freshness or inspect camera hardware. See the public
classes and functions below for the snapshot and lifecycle contracts.
"""

# MQTT clients and caller-supplied providers may raise arbitrary exceptions;
# never let their messages (which can include secrets) escape into logs.
# pylint: disable=broad-exception-caught

import json
import logging
import math
import os
import re
import shutil
import socket
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Mapping, Optional, Tuple

from Settings.settings_manager import SettingsManager
from Settings import change_tracker

try:
    import paho.mqtt.client as mqtt
except ImportError:
    mqtt = None

logger = logging.getLogger("cam.connectivity.telemetry")
CREDENTIALS_FILE = Path(__file__).resolve().parents[2] / "Settings" / "telemetry_mqtt_credentials.json"
VERSION_FILE = Path(__file__).resolve().parents[2] / "VERSION"


def load_credentials(path=None):
    """Load MQTT credentials from the separately permissioned secret file."""
    credentials_path = Path(path or CREDENTIALS_FILE)
    try:
        with credentials_path.open("r", encoding="utf-8") as stream:
            data = json.load(stream)
        if not isinstance(data, dict):
            return {"username": None, "password": None}
        username = data.get("username")
        password = data.get("password")
        return {"username": username if isinstance(username, str) and username else None,
                "password": password if isinstance(password, str) and password else None}
    except (OSError, ValueError, TypeError):
        return {"username": None, "password": None}


def save_credentials(username, password, path=None):
    """Atomically persist credentials with owner-only permissions (0600).

    Passing both fields empty removes stored credentials. Callers must never
    log either argument or an exception that could contain them.
    """
    credentials_path = Path(path or CREDENTIALS_FILE)
    username = username.strip() if isinstance(username, str) else ""
    password = password if isinstance(password, str) else ""
    if not username and not password:
        try:
            credentials_path.unlink()
        except FileNotFoundError:
            pass
        return
    credentials_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = credentials_path.with_name(credentials_path.name + ".tmp")
    file_descriptor = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(file_descriptor, "w", encoding="utf-8") as stream:
            json.dump({"username": username or None, "password": password or None}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp_path, 0o600)
        os.replace(temp_path, credentials_path)
        directory_fd = os.open(credentials_path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass


def config_from_settings(settings, credentials=None, hardware_config=None):
    """Create validated broker and device configuration from local settings."""
    credentials = credentials if credentials is not None else load_credentials()
    hardware_config = hardware_config if isinstance(hardware_config, Mapping) else {}
    hostname = socket.gethostname()
    configured_id = settings.get("TelemetryMQTT.device_id", "")
    device_id = str(configured_id or hostname)
    device_id = re.sub(r"[^A-Za-z0-9_-]+", "_", device_id).strip("_") or "pyrpicam"
    product_type = hardware_config.get("ProductType")
    product_type = product_type.strip() if isinstance(product_type, str) else ""
    product_type = product_type or "Kupspan"
    hardware_version = hardware_config.get("HardwareVersion")
    hardware_version = hardware_version.strip() if isinstance(hardware_version, str) else None
    try:
        software_version = VERSION_FILE.read_text(encoding="utf-8").strip() or None
    except (OSError, UnicodeError):
        software_version = None
    device_name = settings.get("TelemetryMQTT.device_name", "") or f"{product_type} {hostname} (sensorwebben)"
    second_name = settings.get("TemperatureSensors.second_name", "")
    second_name = second_name.strip() if isinstance(second_name, str) else ""
    base_topic = settings.get("TelemetryMQTT.base_topic", "") or None
    return TelemetryConfig(
        device_id=device_id,
        host=settings.get("TelemetryMQTT.host", "localhost"),
        port=int(settings.get("TelemetryMQTT.port", 1883)),
        device_name=str(device_name),
        model=product_type,
        software_version=software_version,
        hardware_version=hardware_version or None,
        username=settings.get("TelemetryMQTT.username", "") or credentials.get("username"),
        password=credentials.get("password"),
        discovery_prefix=settings.get("TelemetryMQTT.discovery_prefix", "homeassistant"),
        base_topic=base_topic,
        interval_seconds=float(settings.get("TelemetryMQTT.interval_seconds", 30)),
        second_temperature_name=second_name or "Hive temperature",
    )


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) else None


def _resolution(value):
    """Represent a supplied width/height pair as a JSON array, or null."""
    if (isinstance(value, (tuple, list)) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value)):
        return list(value)
    return None


def _boolean(value):
    return value if isinstance(value, bool) else None


def _text(value):
    return value if isinstance(value, str) and value else None


class SystemSampler:
    """Sample Linux CPU deltas, available memory and disk usage.

    The first CPU sample (and samples after counter reset) is null. A sampler
    must be kept between calls; it is intended for use by a single thread.
    """

    def __init__(self, proc_stat="/proc/stat", meminfo="/proc/meminfo", disk_path="/"):
        self.proc_stat = proc_stat
        self.meminfo = meminfo
        self.disk_path = disk_path
        self._previous_cpu = None

    def _cpu(self):
        try:
            with open(self.proc_stat, encoding="ascii") as stream:
                parts = stream.readline().split()
            if parts[0] != "cpu" or len(parts) < 5:
                raise ValueError("invalid CPU counters")
            values = [int(value) for value in parts[1:9]]
            if any(value < 0 for value in values):
                raise ValueError("invalid CPU counters")
            # guest/guest_nice are already included in user/nice, so exclude them.
            total = sum(values)
            idle = values[3] + (values[4] if len(values) > 4 else 0)
            previous = self._previous_cpu
            self._previous_cpu = (total, idle)
            if previous is None:
                return None
            elapsed, idle_elapsed = total - previous[0], idle - previous[1]
            if elapsed <= 0 or idle_elapsed < 0 or idle_elapsed > elapsed:
                return None
            return round(100.0 * (elapsed - idle_elapsed) / elapsed, 2)
        except (OSError, ValueError, IndexError):
            self._previous_cpu = None
            return None

    def _memory(self):
        try:
            with open(self.meminfo, encoding="ascii") as stream:
                values = {}
                for line in stream:
                    key, _, remainder = line.partition(":")
                    if key in ("MemTotal", "MemAvailable"):
                        values[key] = int(remainder.split()[0])
            total, available = values["MemTotal"], values["MemAvailable"]
            if total <= 0 or not 0 <= available <= total:
                return None
            return round(100.0 * (total - available) / total, 2)
        except (OSError, ValueError, KeyError, IndexError):
            return None

    def sample(self):
        try:
            disk = shutil.disk_usage(self.disk_path)
            disk_percent = round(100.0 * disk.used / disk.total, 2) if disk.total else None
            disk_free = disk.free
        except OSError:
            disk_percent, disk_free = None, None
        return {"cpu_load_percent": self._cpu(), "memory_used_percent": self._memory(),
                "disk_used_percent": disk_percent, "disk_free_bytes": disk_free}


def build_payload(snapshot: Mapping[str, Any], sampler: SystemSampler) -> Dict[str, Any]:
    """Build the fixed JSON schema from a caller-owned snapshot and sampler.

    Snapshot keys mirror the output; resolutions are (width, height) pairs,
    mode is case-insensitive 'cam' or 'stream', and missing readings are null.
    Temperatures are passed through as supplied, not read or freshness-checked.
    CPU/memory/disk values always come from the sampler, not the snapshot.
    """
    def section(name):
        value = snapshot.get(name)
        return value if isinstance(value, Mapping) else {}

    device, system, camera, stream = (section(k) for k in ("device", "system", "camera", "stream"))
    mode = snapshot.get("mode")
    mode = mode.strip().lower() if isinstance(mode, str) else None
    measurements = sampler.sample()
    return {
        "schema_version": 1,
        "device": {"hostname": _text(device.get("hostname")),
                   "rpi_type": _text(device.get("rpi_type")),
                   "camera_type": _text(device.get("camera_type"))},
        "system": {"cpu_load_percent": measurements["cpu_load_percent"],
                   "cpu_load_1m": _number(system.get("cpu_load_1m")),
                   "memory_used_percent": measurements["memory_used_percent"],
                   "cpu_temp_c": _number(system.get("cpu_temp_c")),
                   "environment_temp_c": _number(system.get("environment_temp_c")),
                   "second_temp_c": _number(system.get("second_temp_c")),
                   "disk_used_percent": measurements["disk_used_percent"],
                   "disk_free_bytes": measurements["disk_free_bytes"]},
        "mode": mode if mode in ("cam", "stream") else None,
        "camera": {"remote_image_publish_enabled": _boolean(camera.get("remote_image_publish_enabled")),
                   "resolution_px": _resolution(camera.get("resolution_px")),
                   "interval_seconds": _number(camera.get("interval_seconds"))},
        "stream": {"resolution_px": _resolution(stream.get("resolution_px")),
                   "actual_fps": _number(stream.get("actual_fps")),
                   "recording_enabled": _boolean(stream.get("recording_enabled")),
                   "youtube_live_enabled": _boolean(stream.get("youtube_live_enabled"))},
    }


@dataclass(frozen=True)
class Entity:
    """Declarative discovery entity; path selects a value in the state JSON."""
    key: str
    name: str
    path: Tuple[str, ...]
    component: str = "sensor"
    unit: Optional[str] = None
    device_class: Optional[str] = None
    state_class: Optional[str] = None
    resolution: bool = False


ENTITIES = (
    Entity("hostname", "Hostname", ("device", "hostname")),
    Entity("rpi_type", "Raspberry Pi type", ("device", "rpi_type")),
    Entity("camera_type", "Camera type", ("device", "camera_type")),
    Entity("cpu_load_percent", "CPU utilization", ("system", "cpu_load_percent"), unit="%", state_class="measurement"),
    Entity("cpu_load_1m", "CPU load average (1 min)", ("system", "cpu_load_1m"), state_class="measurement"),
    Entity("memory_used_percent", "Memory used", ("system", "memory_used_percent"), unit="%", state_class="measurement"),
    Entity("cpu_temp_c", "CPU temperature", ("system", "cpu_temp_c"), unit="°C", device_class="temperature", state_class="measurement"),
    Entity("environment_temp_c", "Environment temperature", ("system", "environment_temp_c"), unit="°C", device_class="temperature", state_class="measurement"),
    Entity("second_temp_c", "Hive temperature", ("system", "second_temp_c"), unit="°C", device_class="temperature", state_class="measurement"),
    Entity("disk_used_percent", "Disk used", ("system", "disk_used_percent"), unit="%", state_class="measurement"),
    Entity("disk_free_bytes", "Disk free", ("system", "disk_free_bytes"), unit="B", device_class="data_size", state_class="measurement"),
    Entity("mode", "Mode", ("mode",)),
    Entity("remote_image_publish_enabled", "Remote image publishing", ("camera", "remote_image_publish_enabled"), component="binary_sensor"),
    Entity("camera_resolution_px", "Camera resolution", ("camera", "resolution_px"), resolution=True),
    Entity("interval_seconds", "Capture interval", ("camera", "interval_seconds"), unit="s", device_class="duration", state_class="measurement"),
    Entity("stream_resolution_px", "Stream resolution", ("stream", "resolution_px"), resolution=True),
    Entity("actual_fps", "Actual frame rate", ("stream", "actual_fps"), unit="fps", state_class="measurement"),
    Entity("recording_enabled", "Recording", ("stream", "recording_enabled"), component="binary_sensor"),
    Entity("youtube_live_enabled", "YouTube Live", ("stream", "youtube_live_enabled"), component="binary_sensor"),
)


CONTROL_FIELDS = {
    "Mode": "enum",
    "Cam.timeslot": "interval",
    "Light": "percentage",
    "Cam.publishers.recorder.publish": "bool",
    "Cam.publishers.youtube.publish": "bool",
}

CONTROL_STATE_KEYS = {
    "Mode": "mode",
    "Cam.timeslot": "capture_interval",
    "Light": "light_level",
    "Cam.publishers.recorder.publish": "recording",
    "Cam.publishers.youtube.publish": "youtube",
}


def control_settings_snapshot(settings):
    """Read only allowlisted settings; invalid values remain unknown."""
    values = {}
    for field, key in CONTROL_STATE_KEYS.items():
        try:
            values[key] = validate_control(field, settings.get(field))
        except (KeyError, TypeError, ValueError):
            logger.warning("Unable to read control setting field=%s", field)
            values[key] = None
    return values


def build_settings_state(settings, loaded: Mapping[str, Any]) -> Dict[str, Any]:
    """Observe saved settings and tracking without mutating loaded configuration."""
    saved = dict.fromkeys(CONTROL_STATE_KEYS.values())
    try:
        manager = SettingsManager(settings.schema_file, settings.user_file)
        manager.load_user_settings(strict=True)
        saved = control_settings_snapshot(manager)
    except (OSError, ValueError, TypeError):
        logger.warning("Unable to read saved MQTT control settings")

    tracked_changes = restart_requested = None
    try:
        tracked_changes = len(change_tracker.load_pending())
    except (OSError, ValueError):
        logger.warning("Unable to read pending MQTT control settings")
    try:
        restart_requested = change_tracker.restart_pending()
    except (OSError, ValueError):
        logger.warning("Unable to read MQTT restart request")

    pending_changes = None
    if tracked_changes is not None and all(
        saved.get(key) is not None and loaded.get(key) is not None for key in CONTROL_STATE_KEYS.values()
    ):
        pending_changes = tracked_changes > 0 or saved != loaded
    return {
        "schema_version": 1,
        "saved": saved,
        "loaded": dict(loaded),
        "pending_changes": pending_changes,
        "tracked_changes": tracked_changes,
        "restart_requested": restart_requested,
    }


def control_discovery_configs(config: "TelemetryConfig"):
    """Yield Home Assistant controls for the intentionally small MQTT allowlist."""
    device = {"identifiers": [config.device_id], "name": config.device_name,
              "manufacturer": "www.sensorwebben.se", "model": config.model}
    if config.software_version:
        device["sw_version"] = config.software_version
    if config.hardware_version:
        device["hw_version"] = config.hardware_version
    availability = {"topic": config.topic + "/availability"}
    state_topic = config.topic + "/settings/state"
    controls = (
        ("select", "camera_mode", "Camera mode", {
            "state_topic": state_topic,
            "value_template": "{{ value_json.saved.mode if value_json.saved.mode is not none else 'unknown' }}",
            "command_topic": config.topic + "/command/mode",
            "options": ["Cam", "Stream"],
        }),
        ("number", "capture_interval", "Capture interval", {
            "state_topic": state_topic,
            "value_template": "{{ value_json.saved.capture_interval if value_json.saved.capture_interval is not none else 'unknown' }}",
            "command_topic": config.topic + "/command/capture_interval",
            "min": 1, "max": 3600, "step": 1, "mode": "box", "unit_of_measurement": "s",
            "device_class": "duration",
        }),
        ("number", "light_level", "Light level", {
            "state_topic": state_topic,
            "value_template": "{{ value_json.saved.light_level if value_json.saved.light_level is not none else 'unknown' }}",
            "command_topic": config.topic + "/command/light_level",
            "min": 0, "max": 100, "step": 1, "mode": "slider", "unit_of_measurement": "%",
        }),
        ("switch", "recording", "Recording enabled", {
            "state_topic": state_topic,
            "value_template": "{{ 'unknown' if value_json.saved.recording is none else ('ON' if value_json.saved.recording else 'OFF') }}",
            "command_topic": config.topic + "/command/recording",
            "payload_on": "ON", "payload_off": "OFF",
        }),
        ("switch", "youtube_live", "YouTube Live enabled", {
            "state_topic": state_topic,
            "value_template": "{{ 'unknown' if value_json.saved.youtube is none else ('ON' if value_json.saved.youtube else 'OFF') }}",
            "command_topic": config.topic + "/command/youtube",
            "payload_on": "ON", "payload_off": "OFF",
        }),
        ("button", "apply_settings", "Apply settings", {
            "command_topic": config.topic + "/command/apply",
            "payload_press": "PRESS",
        }),
    )
    for component, key, name, payload in controls:
        payload.update({
            "name": name,
            "unique_id": config.device_id + "_" + key,
            "availability": availability,
            "device": device,
        })
        if component != "button":
            value_key = {"camera_mode": "mode", "youtube_live": "youtube"}.get(key, key)
            payload.update({
                "json_attributes_topic": state_topic,
                "availability": [
                    availability,
                    {"topic": state_topic, "value_template": "{{ 'offline' if value_json.saved."
                     + value_key + " is none else 'online' }}"},
                ],
                "availability_mode": "all",
            })
        yield "{}/{}/{}/{}/config".format(config.discovery_prefix, component, config.device_id, key), payload
    for key, name in (("pending_changes", "Settings pending"), ("restart_requested", "Restart requested")):
        payload = {
            "name": name, "unique_id": config.device_id + "_" + key,
            "state_topic": state_topic,
            "value_template": "{{ 'unknown' if value_json." + key
                              + " is none else ('ON' if value_json." + key + " else 'OFF') }}",
            "payload_on": "ON", "payload_off": "OFF",
            "entity_category": "diagnostic",
            "availability": [
                availability,
                {"topic": state_topic, "value_template": "{{ 'offline' if value_json."
                 + key + " is none else 'online' }}"},
            ],
            "availability_mode": "all",
            "device": device,
        }
        yield "{}/binary_sensor/{}/{}/config".format(config.discovery_prefix, config.device_id, key), payload


def _parse_control_bool(text: str) -> Optional[bool]:
    normalized = text.strip().upper()
    if normalized == "ON":
        return True
    if normalized == "OFF":
        return False
    return None


def validate_control(field: str, payload: Any) -> Any:
    """Validate one allowlisted command payload."""
    kind = CONTROL_FIELDS.get(field)
    if kind is None:
        raise ValueError("unknown field")
    if kind == "enum":
        if not isinstance(payload, str) or payload not in ("Cam", "Stream"):
            raise ValueError("mode must be Cam or Stream")
        return payload
    if kind in ("interval", "percentage"):
        minimum, maximum = (1, 3600) if kind == "interval" else (0, 100)
        label = "capture interval" if kind == "interval" else "light level"
        if isinstance(payload, bool):
            raise ValueError(f"{label} must be an integer")
        if isinstance(payload, str):
            try:
                payload = int(payload.strip())
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{label} must be an integer") from exc
        if isinstance(payload, float):
            if not payload.is_integer():
                raise ValueError(f"{label} must be an integer")
            payload = int(payload)
        if not isinstance(payload, int) or not minimum <= payload <= maximum:
            raise ValueError(f"{label} must be between {minimum} and {maximum}")
        return payload
    if kind == "bool":
        if isinstance(payload, bool):
            return payload
        if isinstance(payload, str):
            value = _parse_control_bool(payload)
            if value is not None:
                return value
        raise ValueError("switch payload must be ON or OFF")


def apply_control_changes(settings_manager, changes: Mapping[str, Any]) -> Dict[str, Any]:
    """Validate and persist a batch of allowlisted settings."""
    if not isinstance(changes, Mapping):
        raise ValueError("batch payload must be a JSON object")
    unknown = set(changes) - set(CONTROL_FIELDS)
    if unknown:
        raise ValueError("unknown field")
    if not changes:
        raise ValueError("batch payload is empty")

    manager = SettingsManager(settings_manager.schema_file, settings_manager.user_file)
    validated = {field: validate_control(field, value) for field, value in changes.items()}
    for field, value in validated.items():
        manager.set(field, value, save=False)
    manager.save_user_settings()
    change_tracker.track_changes(validated)
    return validated


@dataclass(frozen=True)
class TelemetryConfig:
    """Broker/device configuration. device_id must be stable and unique per device."""
    device_id: str
    host: str = "localhost"
    port: int = 1883
    device_name: str = "PyRpiCamController"
    username: Optional[str] = field(default=None, repr=False)
    password: Optional[str] = field(default=None, repr=False)
    discovery_prefix: str = "homeassistant"
    base_topic: Optional[str] = None
    interval_seconds: float = 30.0
    keepalive: int = 60
    model: str = "Kupspan"
    software_version: Optional[str] = None
    hardware_version: Optional[str] = None
    second_temperature_name: str = "Hive temperature"

    def __post_init__(self):
        if not isinstance(self.device_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", self.device_id):
            raise ValueError("device_id must contain only letters, digits, underscores or hyphens")
        if not isinstance(self.host, str) or not self.host.strip():
            raise ValueError("host must not be empty")
        if isinstance(self.port, bool) or not isinstance(self.port, int) or not 1 <= self.port <= 65535:
            raise ValueError("port must be between 1 and 65535")
        if isinstance(self.keepalive, bool) or not isinstance(self.keepalive, int) or self.keepalive <= 0:
            raise ValueError("keepalive must be a positive integer")
        if (isinstance(self.interval_seconds, bool) or not isinstance(self.interval_seconds, (int, float))
                or not math.isfinite(self.interval_seconds) or self.interval_seconds <= 0):
            raise ValueError("interval_seconds must be positive and finite")
        topics = (self.discovery_prefix, self.base_topic or "pyrpicam/" + self.device_id)
        for topic in topics:
            if (not isinstance(topic, str) or not topic or any(char in topic for char in "+#\0")
                    or topic.endswith("/")):
                raise ValueError("invalid MQTT topic")

    @property
    def topic(self):
        return self.base_topic or "pyrpicam/" + self.device_id


def discovery_configs(config: TelemetryConfig, entities: Iterable[Entity] = ENTITIES):
    """Yield Home Assistant component discovery configs grouped by device node."""
    for entity in entities:
        if not re.fullmatch(r"[A-Za-z0-9_]+", entity.key) or not entity.path:
            raise ValueError("invalid entity key or path")
        # JSON string quoting produces safe Jinja dictionary-key literals.
        expression = "value_json" + "".join("[" + json.dumps(part) + "]" for part in entity.path)
        if entity.component == "binary_sensor":
            state = "'ON' if value else 'OFF'"
        elif entity.resolution:
            state = "value | join('x')"
        else:
            state = "value"
        value_template = "{% set value = " + expression + " %}{{ " + state + " if value is not none else 'unknown' }}"
        unique_id = config.device_id + "_" + entity.key
        payload = {
            "name": config.second_temperature_name if entity.key == "second_temp_c" else entity.name,
            "unique_id": unique_id, "state_topic": config.topic + "/state",
            "value_template": value_template,
            "availability": [
                {"topic": config.topic + "/availability"},
                {"topic": config.topic + "/state", "value_template": "{{ 'offline' if " + expression + " is none else 'online' }}"},
            ],
            "availability_mode": "all",
            "device": {"identifiers": [config.device_id], "name": config.device_name,
                       "manufacturer": "www.sensorwebben.se", "model": config.model},
        }
        if config.software_version:
            payload["device"]["sw_version"] = config.software_version
        if config.hardware_version:
            payload["device"]["hw_version"] = config.hardware_version
        if entity.component == "binary_sensor":
            payload.update(payload_on="ON", payload_off="OFF")
        for key, value in (("unit_of_measurement", entity.unit), ("device_class", entity.device_class),
                           ("state_class", entity.state_class)):
            if value is not None:
                payload[key] = value
        yield "{}/{}/{}/{}/config".format(config.discovery_prefix, entity.component, config.device_id, entity.key), payload


def _new_client(config, client_factory=None, suffix="telemetry"):
    if client_factory is not None:
        client = client_factory()
    elif mqtt is None:
        return None
    else:
        # VERSION1 exists in Paho 2.x; Paho 1.x only supports that callback ABI.
        kwargs = {"client_id": config.device_id + "_" + suffix}
        if hasattr(mqtt, "CallbackAPIVersion"):
            kwargs["callback_api_version"] = mqtt.CallbackAPIVersion.VERSION1
        client = mqtt.Client(**kwargs)
    if config.username is not None:
        client.username_pw_set(config.username, config.password)
    if hasattr(client, "reconnect_delay_set"):
        client.reconnect_delay_set(min_delay=1, max_delay=60)
    return client


def _publish(client, topic, payload, retain=True):
    info = client.publish(topic, payload, qos=1, retain=retain)
    if info.rc != 0:
        raise RuntimeError("MQTT publish rejected")
    return info


def _ack(info, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return False
    info.wait_for_publish(timeout=remaining)
    return time.monotonic() <= deadline and info.is_published()


def publish_discovery_once(config: TelemetryConfig, timeout: float = 10.0,
                           entities: Iterable[Entity] = ENTITIES, client_factory=None) -> bool:
    """Publish retained discovery configs and wait for every QoS 1 acknowledgement.

    This blocking operation has a single timeout budget and does not change the
    running sender's availability or publish state. It uses a separate client ID.
    """
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be positive and finite")
    deadline = time.monotonic() + timeout
    result = []
    # DNS resolution and Paho's loop_stop can block beyond their MQTT timeout.
    # Keep both off the caller's thread, and never publish after the deadline.
    worker = threading.Thread(target=lambda: result.append(
        _discovery_worker(config, deadline, tuple(entities), client_factory)), daemon=True)
    worker.start()
    worker.join(max(0, deadline - time.monotonic()))
    return bool(result and result[0])


def _discovery_worker(config, deadline, entities, client_factory):
    connected = threading.Event()
    client = None
    loop_started = False
    try:
        client = _new_client(config, client_factory, "discovery")
        if client is None:
            return False
        def on_connect(_client, _userdata, _flags, reason_code, *_args):
            if reason_code == 0:
                connected.set()
        client.on_connect = on_connect
        client.connect_async(config.host, config.port, config.keepalive)
        client.loop_start()
        loop_started = True
        if not connected.wait(max(0, deadline - time.monotonic())):
            return False
        for topic, payload in discovery_configs(config, entities):
            if time.monotonic() >= deadline:
                return False
            info = _publish(client, topic, json.dumps(payload, allow_nan=False))
            if not _ack(info, deadline):
                return False
        for topic, payload in control_discovery_configs(config):
            if time.monotonic() >= deadline:
                return False
            info = _publish(client, topic, json.dumps(payload, allow_nan=False))
            if not _ack(info, deadline):
                return False
        return True
    except Exception:
        # Broker and provider exceptions may contain credentials or payloads.
        logger.warning("Telemetry discovery failed")
        return False
    finally:
        if client is not None:
            try:
                client.disconnect()
            except Exception:
                logger.debug("Telemetry discovery disconnect failed")
            if loop_started:
                try:
                    client.loop_stop()
                except Exception:
                    logger.debug("Telemetry discovery cleanup failed")


class TelemetrySender:
    """Background sender. snapshot_provider returns a fresh snapshot mapping.

    start() does no network or sampling work on its caller's thread. stop() is
    bounded by its timeout, but cannot interrupt a blocked snapshot provider.
    Paho's network loop handles connection retries and reconnections.
    The control settings snapshot captured at construction represents loaded
    configuration, not proof of successful recording or streaming.
    """
    def __init__(self, config: TelemetryConfig, snapshot_provider: Callable[[], Mapping[str, Any]],
                 sampler: Optional[SystemSampler] = None, entities: Iterable[Entity] = ENTITIES,
                 client_factory=None, settings_manager=None):
        self.config = config
        self.snapshot_provider = snapshot_provider
        self.sampler = sampler or SystemSampler()
        self.entities = tuple(entities)
        self.client_factory = client_factory
        self.settings_manager = settings_manager
        self._loaded_settings = control_settings_snapshot(settings_manager) if settings_manager is not None else None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._connected = threading.Event()
        self._discovery_pending = threading.Event()
        self._settings_state_pending = threading.Event()
        self._thread = None
        self._lifecycle_lock = threading.Lock()
        self._command_topics = {
            config.topic + "/command/mode": "Mode",
            config.topic + "/command/capture_interval": "Cam.timeslot",
            config.topic + "/command/light_level": "Light",
            config.topic + "/command/recording": "Cam.publishers.recorder.publish",
            config.topic + "/command/youtube": "Cam.publishers.youtube.publish",
            config.topic + "/command/config": None,
            config.topic + "/command/apply": "apply",
        }

    def start(self) -> bool:
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            if mqtt is None and self.client_factory is None:
                logger.warning("Telemetry MQTT unavailable: paho-mqtt is not installed")
                return False
            self._stop.clear()
            self._connected.clear()
            self._discovery_pending.clear()
            self._settings_state_pending.clear()
            self._wake.clear()
            self._thread = threading.Thread(target=self._run, name="telemetry-mqtt", daemon=True)
            self._thread.start()
            return True

    def stop(self, timeout: float = 2.0) -> bool:
        """Request shutdown; return whether the worker exited before timeout."""
        with self._lifecycle_lock:
            self._stop.set()
            self._wake.set()
            thread = self._thread
            if thread is not None and thread is not threading.current_thread():
                thread.join(max(0, timeout))
            return thread is None or not thread.is_alive()

    def is_connected(self) -> bool:
        return self._connected.is_set()

    def _publish_ack(self, client, command: str, status: str, **details):
        payload = {"command": command, "status": status}
        payload.update(details)
        try:
            _publish(client, self.config.topic + "/command_ack",
                     json.dumps(payload, allow_nan=False), retain=False)
        except Exception:
            logger.warning("Unable to publish MQTT command acknowledgement")

    def _handle_control_message(self, client, topic: str, payload: bytes, retained: bool):
        if retained:
            return
        if topic not in self._command_topics:
            return
        try:
            text = payload.decode("utf-8")
        except UnicodeDecodeError:
            self._publish_ack(client, "unknown", "rejected", error="invalid_utf8")
            return
        if len(text) > 4096:
            self._publish_ack(client, "unknown", "rejected", error="payload_too_large")
            return
        try:
            if topic == self.config.topic + "/command/config":
                changes = json.loads(text)
                if not isinstance(changes, dict):
                    raise ValueError("batch payload must be a JSON object")
                if self.settings_manager is None:
                    raise RuntimeError("settings manager unavailable")
                validated = apply_control_changes(self.settings_manager, changes)
                self._publish_ack(client, "config", "stored", changes=validated)
                return

            field = self._command_topics[topic]
            if field == "apply":
                if text.strip().upper() != "PRESS":
                    raise ValueError("apply payload must be PRESS")
                coalesced = change_tracker.request_restart()
                self._publish_ack(client, "apply", "restart_requested", coalesced=coalesced)
                return

            value = validate_control(field, text.strip())
            if self.settings_manager is None:
                raise RuntimeError("settings manager unavailable")
            validated = apply_control_changes(self.settings_manager, {field: value})
            self._publish_ack(client, field, "stored", value=validated[field])
        except (TypeError, ValueError, KeyError, OSError, RuntimeError):
            self._publish_ack(client, topic.rsplit("/", 1)[-1], "rejected", error="invalid_command")
        finally:
            self._settings_state_pending.set()
            self._wake.set()

    def _on_message(self, client, _userdata, message):
        retained = bool(getattr(message, "retain", False))
        self._handle_control_message(client, str(message.topic), message.payload, retained)

    def _on_connect(self, client, _userdata, _flags, reason_code, *_args):
        if reason_code == 0:
            self._connected.set()
            self._discovery_pending.set()
            try:
                for topic in self._command_topics:
                    client.subscribe(topic, qos=1)
            except Exception:
                logger.warning("Unable to subscribe to MQTT command topics")
        else:
            self._connected.clear()
        self._wake.set()

    def _on_disconnect(self, _client, _userdata, *_args):
        self._connected.clear()
        self._wake.set()

    def _run(self):
        client = None
        loop_started = False
        try:
            client = _new_client(self.config, self.client_factory)
            if client is None:
                return
            client.on_connect = self._on_connect
            client.on_disconnect = self._on_disconnect
            client.on_message = self._on_message
            client.will_set(self.config.topic + "/availability", "offline", qos=1, retain=True)
            client.connect_async(self.config.host, self.config.port, self.config.keepalive)
            client.loop_start()
            loop_started = True
            next_state = 0.0
            while not self._stop.is_set():
                self._wake.clear()
                if self._stop.is_set():
                    break
                if self._connected.is_set():
                    publishing_discovery = False
                    try:
                        if self._discovery_pending.is_set():
                            publishing_discovery = True
                            # Clear first so a concurrent reconnect is never lost.
                            self._discovery_pending.clear()
                            _publish(client, self.config.topic + "/availability", "online")
                            for topic, payload in discovery_configs(self.config, self.entities):
                                _publish(client, topic, json.dumps(payload, allow_nan=False))
                            for topic, payload in control_discovery_configs(self.config):
                                _publish(client, topic, json.dumps(payload, allow_nan=False))
                            publishing_discovery = False
                            next_state = 0.0
                        if self.settings_manager is not None and self._loaded_settings is not None and (
                            self._settings_state_pending.is_set() or time.monotonic() >= next_state
                        ):
                            self._settings_state_pending.clear()
                            settings_state = build_settings_state(self.settings_manager, self._loaded_settings)
                            _publish(client, self.config.topic + "/settings/state",
                                     json.dumps(settings_state, allow_nan=False))
                        if time.monotonic() >= next_state:
                            payload = build_payload(self.snapshot_provider(), self.sampler)
                            if self._stop.is_set():
                                break
                            _publish(client, self.config.topic + "/state", json.dumps(payload, allow_nan=False))
                            next_state = time.monotonic() + self.config.interval_seconds
                    except Exception:
                        logger.warning("Telemetry publish or snapshot failed")
                        if publishing_discovery:
                            self._discovery_pending.set()
                        if self.settings_manager is not None:
                            self._settings_state_pending.set()
                        next_state = time.monotonic() + self.config.interval_seconds
                wait = max(0.01, next_state - time.monotonic()) if self._connected.is_set() else self.config.interval_seconds
                self._wake.wait(wait)
        except Exception:
            logger.warning("Telemetry MQTT worker failed")
        finally:
            if client is not None:
                try:
                    if self._connected.is_set():
                        info = _publish(client, self.config.topic + "/availability", "offline")
                        _ack(info, time.monotonic() + 1.0)
                except Exception:
                    logger.debug("Telemetry offline publish failed")
                try:
                    client.disconnect()
                except Exception:
                    logger.debug("Telemetry disconnect failed")
                if loop_started:
                    try:
                        client.loop_stop()
                    except Exception:
                        logger.debug("Telemetry MQTT cleanup failed")
            self._connected.clear()