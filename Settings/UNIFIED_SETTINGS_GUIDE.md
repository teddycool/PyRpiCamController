# Unified Settings Guide

This guide describes the settings system used by PyRpiCamController.

## Files

- `Settings/settings_schema.json` — source of truth for defaults, types, ranges, and UI metadata
- `Settings/user_settings.json` — user overrides persisted from UI/API
- `Settings/settings_manager.py` — typed access, validation, and persistence
- `WebGui/i18n/settings.en.json` — English UI labels/descriptions/section overrides
- `WebGui/i18n/settings.sv.json` — Swedish UI labels/descriptions/section overrides

## How Values Resolve

1. Read user override from `user_settings.json` (if present).
2. Fall back to schema default from `settings_schema.json`.

## Web Edit Flow

1. User edits values in web UI.
2. Values are validated and persisted as pending/user overrides.
3. User clicks **Apply Changes & Restart Service**.
4. Service restart applies all changes.

This is a restart-only apply model.

## Hardware versus Web-Editable

- Hardware config: `CamController/hwconfig.py`
  - Camera type
  - GPIO pin assignments
  - Board-specific fixed wiring choices
  - DS18B20 note: `ds18b20pin` is a reference value; active 1-wire pin is set at boot by `dtoverlay=w1-gpio,gpiopin=...`
- Web-editable settings: schema-defined fields exposed in UI/API

Changing only `hwconfig.py` does not switch the active DS18B20 pin. Update boot overlay and reboot.

## Why Separation Exists

- Hardware settings are deployment-specific and infrequently changed.
- Runtime settings are frequently tuned by operators.
- Separation reduces accidental hardware misconfiguration.

## Settings Localization

- `settings_schema.json` remains the canonical source for setting paths, defaults, validation rules, and control types.
- Localized labels/descriptions are applied in Web UI at render time from language files under `WebGui/i18n/`.
- This keeps runtime settings behavior stable while allowing UI language changes without schema restructuring.
- Use `tools/i18n_audit.py` to check localization coverage, and `tools/i18n_translation_tool.py` to scaffold new language files.

## Common Paths Used in Code

- `settings_manager.get("Mode")`
- `settings_manager.get("Stream.framerate")`
- `settings_manager.get("Light")`
- `settings_manager.set(path, value, save=True)`

## YouTube Live Settings

The YouTube settings live under `Cam.publishers.youtube` and are web-editable in the Advanced tab.

Current fields:

- `publish` — enable or disable YouTube Live publishing
- `rtmps_url` — YouTube RTMPS ingest URL
- `stream_key` — hidden password field for the stream key
- `bitrate` — `1500k`, `2500k`, `4000k`, `6000k`
- `fps` — `5`, `10`, `15`, `20`

Notes:

- `fps` is validated in the publisher and falls back to `10` if the stored value is invalid.
- The current streaming pipeline uses software H.264 encoding for stability.
- Local MJPEG viewer activity does not throttle YouTube publishing anymore.

## Local Recorder Settings

The local stream recorder settings live under `Cam.publishers.recorder`.

Current fields:

- `publish` — enable or disable segmented local recording
- `location` — folder where segments are stored
- `format` — recording container format: `mkv` or `mp4`
- `segment_seconds` — segment length in seconds
- `max_segments` — retention cap; oldest segments are removed first

Format guidance:

- `mkv` (default) — best robustness for unattended capture and unexpected restarts/power loss.
- `mp4` — better compatibility with editing tools and mobile workflows, but generally less tolerant to abrupt interruption.

## Reset to Defaults

To reset user overrides, remove `Settings/user_settings.json` and restart services.

```bash
rm -f Settings/user_settings.json
sudo systemctl restart camcontroller.service camcontroller-web.service
```
