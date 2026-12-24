# Home Assistant MQTT telemetry

PyRpiCamController can publish retained telemetry and Home Assistant MQTT discovery configuration. The feature is disabled by default and currently in beta. Configure it under the **Home Assistant** tab immediately to the right of **Advanced Settings**, save the settings, then apply/restart the camera service. A broker password can be saved separately on the same page; it is not included in the normal settings JSON, settings API responses, logs, or page HTML. The credential file is created with mode `0600` and is excluded from Git.

The Web GUI's **Publish Home Assistant discovery** action publishes the retained discovery entities once. The camera service publishes state at the configured interval and handles retained online/offline availability. The discovery action uses a separate, short-lived MQTT client and has a bounded timeout. It can be used to refresh discovery independently of restarting the camera service.

## Discovery topics

Each entity has a retained configuration message at the Home Assistant standard topic `<discovery_prefix>/<component>/<device_id>/<signal>/config`. The device ID is the optional Home Assistant node ID, grouping signals together in MQTT explorers. For example, with device ID `ba4bb76f` and the default prefix:

- `homeassistant/sensor/ba4bb76f/cpu_temp_c/config`
- `homeassistant/binary_sensor/ba4bb76f/recording_enabled/config`

Sensor and binary sensor entities appear under their respective component branches. Each config contains a unique entity ID and shared device identifier. Both the automatic publisher and the Web GUI discovery action publish the same configuration topics using retained QoS 1 messages. The publisher does not delete older discovery topics. The telemetry state remains on `<base_topic>/state` and availability on `<base_topic>/availability`; neither is a discovery topic.

## Settings

- **Enabled**: MQTT telemetry publisher; default is off.
- **Broker host / port**: MQTT host and TCP port.
- **Broker username / password**: optional; the password uses a separate owner-only file. Saving a blank password preserves the current secret; use **Clear password** to remove it.
- **Device ID**: stable Home Assistant identifier; blank uses the sanitized device hostname. Keep it stable after discovery to avoid creating duplicate entities.
- **Device name**: displayed name; blank uses `<ProductType> <hostname> (sensorwebben)`.
- **Discovery prefix**: defaults to `homeassistant`.
- **State topic**: optional base topic; blank uses `pyrpicam/<device_id>`.
- **Publish interval**: defaults to 30 seconds; accepted range is 5–3600 seconds.

The Web GUI currently has no authentication or CSRF protection. Do not expose it directly to untrusted networks; restrict access at the network layer or place it behind an authenticated reverse proxy. MQTT credentials are protected at rest from other local users by file permissions, but the web page itself is not an authenticated security boundary.

## Device metadata

Discovery identifies the manufacturer as `www.sensorwebben.se`. Its model comes from `ProductType` in `CamController/hwconfig.py`, and its optional hardware version from `HardwareVersion` in the same file. The installer asks for both values; non-interactive installs default to `Kupspan` and an unknown revision. For example, an alternative product can use `"ProductType": "Holkspan"` and `"HardwareVersion": "1.0"`. Use `None` when the physical revision is unknown; the existing numeric `Version` field describes the configuration structure, not the hardware revision. Older configurations without these fields default to `Kupspan` with no hardware version.

The software version is read from the root `VERSION` file unchanged; it is omitted from discovery if unavailable or empty. The camera and Web GUI use the same local hardware profile. After changing it, restart both services, then publish discovery again.

OTA packages created by the release manager omit the device-specific hardware profile, and the updated OTA installer also preserves an existing profile even if a package includes one. An older OTA installer cannot provide that protection when installing an older-style archive containing the profile: back up the profile before that first upgrade, or use an OTA package that omits it. Installer regeneration replaces the profile (with a `.py.bak` backup), so supply the correct product and revision again when regenerating it.

## State payload

The retained JSON state uses `schema_version: 1` and contains:

- `device`: hostname, Raspberry Pi board type, and camera chip type.
- `system`: measured CPU utilization percent, one-minute load average, used memory percent, CPU temperature, inside-box `environment_temp_c` and second sensor `second_temp_c` in Celsius, disk used percent, and free bytes for the configured image-storage filesystem (or `/` when that location is unavailable).
- `mode`: `cam` or `stream`.
- `camera`: configured remote-image publishing flag (true when URL publishing or file publishing to the configured path is enabled), configured camera resolution in pixels, and capture interval in seconds.
- `stream`: configured stream resolution, measured actual FPS, and the recorder/YouTube enabled flags from the camera's loaded settings.

Configured flags describe settings, not guaranteed runtime success. Actual FPS is `null` outside Stream mode or when the stream metric cannot be read. The first CPU-utilization sample is `null` because utilization requires two `/proc/stat` samples. Missing or stale temperatures are `null`; unavailable values are not represented as zero. The one-minute load average is distinct from CPU utilization and can exceed 100% on multi-core systems.

The existing environment-temperature discovery ID is unchanged and now
represents the assigned inside-box sensor. The second sensor has a distinct
stable `second_temp_c` discovery ID; its display name comes from Advanced Settings.
Saving a new name and applying/restarting republishes discovery without
changing the entity ID. Both entities become unavailable when their readings
are missing or stale.

## Saved and loaded settings state

The camera publishes a separate retained QoS 1 JSON snapshot to `<base_topic>/settings/state`. Home Assistant controls read **saved** values from this topic, rather than treating the camera's loaded configuration as the latest saved value. The controls expose the same snapshot as attributes so loaded values can be inspected.

Example after saving a new interval, before restart:

```json
{
  "schema_version": 1,
  "saved": {"mode": "Cam", "capture_interval": 300, "light_level": 60, "recording": false, "youtube": false},
  "loaded": {"mode": "Cam", "capture_interval": 60, "light_level": 60, "recording": false, "youtube": false},
  "pending_changes": true,
  "tracked_changes": 1,
  "restart_requested": false
}
```

- `saved`: a fresh disk snapshot of only the five allowlisted controls.
- `loaded`: the settings captured when the initialized camera creates its MQTT sender. Saving or requesting restart does not change them; a new camera process captures its newly loaded settings.
- `pending_changes`: true when tracked changes exist or any of the five saved values differs from its loaded value. It remains true after Apply clears tracking if the saved settings have not yet been loaded.
- `tracked_changes`: the number of pending entries, including Web GUI changes outside the MQTT allowlist.
- `restart_requested`: whether a request is currently queued, not confirmation of a completed restart.

Discovery includes diagnostic binary sensors **Settings pending** and **Restart requested**. Missing/invalid settings and failed tracking reads are represented by `null`, not false success; affected controls or diagnostics become unavailable. Secrets and arbitrary settings are not included.

Settings state refreshes at the telemetry interval and immediately after processed MQTT commands; reconnects also refresh it. Web GUI/external saves are observed at the next periodic refresh. Individual settings/tracking/restart observations are not an atomic transaction. Retained state can be stale while the camera is offline; use availability. Loaded recorder/YouTube flags are not proof their processes are running or producing output.

## Home Assistant controls

When MQTT telemetry is enabled, the camera service also subscribes to an allowlisted set of command topics. Commands are processed by the camera service only, preventing duplicate subscribers between Web GUI workers.

The discovery controls use these topics:

- `<base_topic>/command/mode`: `Cam` or `Stream`
- `<base_topic>/command/capture_interval`: integer from 1 to 3600 seconds
- `<base_topic>/command/light_level`: integer from 0 to 100 percent
- `<base_topic>/command/recording`: `ON` or `OFF`
- `<base_topic>/command/youtube`: `ON` or `OFF`
- `<base_topic>/command/apply`: exact payload `PRESS`
- `<base_topic>/command/config`: JSON object containing one or more allowlisted fields
- `<base_topic>/command_ack`: JSON acknowledgement or rejection

For a batch, the JSON keys are the settings paths, for example:

```json
{"Mode":"Stream","Cam.timeslot":300,"Light":45,"Cam.publishers.recorder.publish":true}
```

Individual setting commands and batch commands persist values and mark them as pending. The Apply control requests a camera service restart but does not claim that the restart has already completed. Retained command messages are ignored. Unknown fields, malformed JSON and out-of-range values are rejected with a safe acknowledgement.

MQTT and Web GUI commands share `Settings/change_tracker.py` for pending changes and restart requests; the running camera uses it to consume requests. Concurrent Apply requests coalesce while queued, and later pending revisions survive snapshot clearing. The camera prepares `pi`-owned tracking files at initialization so the root-run camera and `pi`-run Web GUI can cooperate. Restart the updated camera once to repair legacy tracking-file ownership before using the GUI. See [the unified settings guide](../Settings/UNIFIED_SETTINGS_GUIDE.md#shared-tracking-and-restart-coordination).

Home Assistant discovery publishes a mode select, capture interval and light-level numbers, recording-enabled and YouTube-enabled switches, Apply button and two diagnostic binary sensors. The light-level control reports the saved value; its attributes include the loaded value, which is used after Apply requests a camera service restart. These settings report configuration, not measured PWM output or proof that the physical light is working. Broker ACLs should allow command access only for the device's command topics and retain no secrets or arbitrary-setting commands. Allow the camera to publish the separate settings-state topic as well as telemetry.

## Extending the entity set

To add a metric, add its JSON path and value conversion to `build_payload()` in `CamController/Connectivity/TelemetryMQTT.py`, then register a corresponding `Entity` in `ENTITIES`. Discovery entity keys become part of stable unique IDs; do not rename a key casually after devices have adopted the entity. Extend the telemetry and discovery tests in `tests/unit/test_telemetry_mqtt.py` for the value, null behavior, and Home Assistant template.

## Verification

Unit tests exercise payload shape, null handling, Home Assistant discovery templates, retained QoS 1 publishing, acknowledgements, timeout handling, reconnects, and secret-file permissions. A real broker/Home Assistant installation is required to validate broker access and entity presentation in a deployment.
