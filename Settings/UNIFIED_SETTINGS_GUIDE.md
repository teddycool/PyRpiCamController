# Unified Settings Guide

This guide describes the settings system used by PyRpiCamController.

## Files

- `Settings/settings_schema.json` — source of truth for defaults, types, ranges, and UI metadata
- `Settings/user_settings.json` — user overrides persisted from UI/API
- `Settings/settings_manager.py` — typed access, validation, and persistence
- `Settings/change_tracker.py` — shared pending-change tracking and restart requests for Web GUI and MQTT
- `WebGui/i18n/settings.en.json` — English UI labels/descriptions/section overrides
- `WebGui/i18n/settings.sv.json` — Swedish UI labels/descriptions/section overrides

## How Values Resolve

1. Read user override from `user_settings.json` (if present).
2. Fall back to schema default from `settings_schema.json`.

## Web Edit Flow

1. The web UI saves each edited value after validation. The page periodically refreshes unedited fields from disk.
2. If a field changed elsewhere while it was being edited, choose **Use latest** or **Keep mine**. The latter checks again for intervening changes before saving.
3. User clicks **Apply Changes & Restart Service**. The page waits for saves and refuses the request if an edit is unsaved or conflicting. The request covers all saved pending changes, including changes made by another web session or MQTT.
4. The page reports a restart request, not confirmed activation. If the camera service is stopped or cannot consume the request, start or restart it manually.

This is a restart-only apply model. Pending-change tracking is separate from the settings file; if tracking fails after a save, the UI reports that a manual service restart is needed. A crash between saving and tracking can also leave a saved change untracked.

The Apply API reports `changes_requested` and `restart_requested`, not the removed `changes_applied` alias. The camera accepts only `restart_service` requests; the old `reload_settings` command is no longer supported. `CamController/Main.py` is the service entry point; MainLoop has no standalone test runner.

Settings writers using `SettingsManager` merge changes under a shared lock in the settings directory. The directory and existing settings file must be accessible to both the web service user and the root-run camera/OTA services. Do not remove the lock file while services are running. External tools should use `SettingsManager` rather than editing the JSON directly; direct edits cannot participate in the locking protocol.

## Shared Tracking and Restart Coordination

The Web GUI and MQTT use `change_tracker` to update `/tmp/webgui_pending_changes.json` and queue `/tmp/cam_reload_settings.txt`. MainLoop consumes the restart request through the same module. Pending entries carry unique revisions; Apply clears only entries matching its snapshot, preserving later edits even when the value is unchanged.

Apply holds the restart lock through snapshot clearing, so the camera cannot consume a coalesced request too early. Settings locks are released before tracking; no code holds the pending lock while acquiring the restart lock. Concurrent GUI and MQTT Apply requests can coalesce while a request remains queued. A consumed request is not reused.

Tracking writes use unique temporary files, file/directory synchronization and atomic replacement. Stable lock files are opened read-only and never replaced or removed, allowing both root and `pi` to use them without world-write permissions. Root-created tracking files are assigned to `pi:pi` before publication: data files use `0600`, locks use `0644`. This also lets the Web GUI replace/delete the data files in sticky `/tmp`. Non-root development uses the current user.

At camera initialization, root repairs ownership and modes of existing tracking files without replacing lock inodes. For the first upgrade from root-owned legacy tracking, start/restart the updated camera service before using the Web GUI. The deployed service units assume the `pi` account exists; a missing account or permission error is not silently ignored.

Saving settings and tracking remain separate operations, not a transaction. Pending entries describe requested settings changes, not confirmed running state.

Home Assistant receives a separate saved/loaded settings snapshot at `<base_topic>/settings/state`. Its controls display saved values; loaded values stay fixed until a new camera process loads settings. Pending state also detects differences between the five allowlisted saved/loaded settings (including light level) after Apply clears tracking. Neither loaded values nor queued restart requests confirm actual hardware output, recording or streaming. See [the MQTT guide](../docs/HOME_ASSISTANT_MQTT.md#saved-and-loaded-settings-state).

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

Use `save_user_settings()` to persist staged changes. The unused `save_settings()` alias, `defaultsettings` instance and module-level `get_setting()` / `set_setting()` wrappers have been removed. The dictionary view returned by `get_dict()` remains in use by camera states.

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
