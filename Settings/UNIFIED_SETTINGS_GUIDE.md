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

1. The web UI saves each edited value after validation. The page periodically refreshes unedited fields from disk.
2. If a field changed elsewhere while it was being edited, choose **Use latest** or **Keep mine**. The latter checks again for intervening changes before saving.
3. User clicks **Apply Changes & Restart Service**. The page waits for saves and refuses the request if an edit is unsaved or conflicting. The request covers all saved pending changes, including changes made by another web session.
4. The page reports a restart request, not confirmed activation. If the camera service is stopped or cannot consume the request, start or restart it manually.

This is a restart-only apply model. Pending-change tracking is separate from the settings file; if tracking fails after a save, the UI reports that a manual service restart is needed. A crash between saving and tracking can also leave a saved change untracked.

Settings writers using `SettingsManager` merge changes under a shared lock in the settings directory. The directory and existing settings file must be accessible to both the web service user and the root-run camera/OTA services. Do not remove the lock file while services are running. External tools should use `SettingsManager` rather than editing the JSON directly; direct edits cannot participate in the locking protocol.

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

## Reset to Defaults

To reset user overrides, remove `Settings/user_settings.json` and restart services.

```bash
rm -f Settings/user_settings.json
sudo systemctl restart camcontroller.service camcontroller-web.service
```
