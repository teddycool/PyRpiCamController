# Home Assistant MQTT telemetry

PyRpiCamController can publish retained telemetry and Home Assistant MQTT discovery configuration. The feature is disabled by default. Configure it under **Settings → Advanced → Home Assistant MQTT**, save the settings, then apply/restart the camera service. A broker password can be saved separately on the same page; it is not included in the normal settings JSON, settings API responses, logs, or page HTML. The credential file is created with mode `0600` and is excluded from Git.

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
- `system`: measured CPU utilization percent, one-minute load average, used memory percent, CPU and DS18B20 environment temperatures in Celsius, disk used percent, and free bytes for the configured image-storage filesystem (or `/` when that location is unavailable).
- `mode`: `cam` or `stream`.
- `camera`: configured remote-image publishing flag (true when URL publishing or file publishing to the configured path is enabled), configured camera resolution in pixels, and capture interval in seconds.
- `stream`: configured stream resolution, measured actual FPS, recorder enabled state, and YouTube Live enabled state.

Configured flags describe settings, not guaranteed runtime success. Actual FPS is `null` outside Stream mode or when the stream metric cannot be read. The first CPU-utilization sample is `null` because utilization requires two `/proc/stat` samples. Missing or stale temperatures are `null`; unavailable values are not represented as zero. The one-minute load average is distinct from CPU utilization and can exceed 100% on multi-core systems.

## Extending the entity set

To add a metric, add its JSON path and value conversion to `build_payload()` in `CamController/Connectivity/TelemetryMQTT.py`, then register a corresponding `Entity` in `ENTITIES`. Discovery entity keys become part of stable unique IDs; do not rename a key casually after devices have adopted the entity. Extend the telemetry and discovery tests in `tests/unit/test_telemetry_mqtt.py` for the value, null behavior, and Home Assistant template.

## Verification

Unit tests exercise payload shape, null handling, Home Assistant discovery templates, retained QoS 1 publishing, acknowledgements, timeout handling, reconnects, and secret-file permissions. A real broker/Home Assistant installation is required to validate broker access and entity presentation in a deployment.
