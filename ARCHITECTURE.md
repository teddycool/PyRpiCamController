# Architecture Overview

PyRpiCamController is a service-based Raspberry Pi camera system with a state-machine core, schema-backed settings, and a web UI apply/restart workflow.

## High-Level Components

- `CamController/Main.py` — service entry point
- `CamController/MainLoop.py` — runtime loop, state transitions, status updates
- `CamController/CamStates/*` — state implementations (`InitState`, `PostState`, `StreamState`)
- `CamController/Cam/*` — camera abstraction and concrete camera implementations
- `CamController/StreamingServer/*` — stream server and frame pipeline
- `Settings/*` — schema and persistence (`settings_schema.json`, `user_settings.json`, manager)
- `WebGui/*` — web app and settings UI
- `Updates/*` — OTA manager/daemon, package install/rollback logic
 - `backend/Updates/*` — OTA backend API/admin/dashboard and DB schema (migrated to a separate private repository; server-side OTA implementation is not included in this repository)

## Runtime Model

1. Service starts `Main.py`.
2. `MainLoop` initializes sensors, display/light IO, and state objects.
3. Mode selects initial state:
   - `Cam` mode → `InitState`
   - `Stream` mode → `StreamState`
4. Main loop updates state and writes runtime status for Web UI polling.

## Settings Model

- Defaults come from `Settings/settings_schema.json`.
- User overrides are persisted to `Settings/user_settings.json`.
- Web edits are tracked as pending and applied via **Apply Changes & Restart Service**.
- Apply path is restart-only by policy.
- Pending changes use lock-protected, atomic file persistence to remain safe across concurrent web workers.
- Bulk settings edits are staged in memory and flushed once per request to reduce disk churn.

## Web UI Localization Model

- Web UI language is resolved in this order: query parameter (`lang`) → cookie (`webgui_lang`) → default `en`.
- UI translation maps are loaded from `WebGui/i18n/<lang>.json`.
- Settings labels/descriptions/section headers are localized from `WebGui/i18n/settings.<lang>.json`.
- Current supported languages are English (`en`) and Swedish (`sv`), with a key-based structure prepared for adding more languages.
- API responses include key-based fields (`message_key`, `error_key`) alongside text fields for backward compatibility.

## Web Control-Plane Coordination

- Service-control endpoints are serialized via a shared lock so concurrent restart/pause/play/reboot/shutdown/calibration requests cannot overlap unsafely.
- Restart requests are coalesced when a restart is already pending.
- Restart handoff between Web GUI and MainLoop uses a shared lock file and atomic request file updates/consumption.
- Service-action telemetry is persisted in a shared metrics file with lock + atomic replace, exposed by Web API for diagnostics.

## Camera and Stream Architecture

- `CamBase.get_cam()` selects the camera implementation (`PiCam2`, `PiCam3`, `PiCamHQ`, `WebCam`).
- Stream server uses camera-native encoded MJPEG output for Raspberry Pi camera modules and serves MJPEG over HTTP.
- Stream framerate is client-aware: active framerate with connected viewers and reduced `idle_framerate` when no clients are connected.

## YouTube Live Publisher Architecture

- `CamController/Publishers/YouTubePublisher.py` streams MJPEG frames to YouTube Live through FFmpeg + RTMPS.
- The publisher uses an async queue so capture never blocks on FFmpeg stdin writes.
- Video encoding currently uses `libx264` with `ultrafast` and low-latency settings for reliability on Raspberry Pi.
- YouTube publish FPS is configurable in the schema and is currently limited to 5, 10, 15, or 20 FPS.
- The YouTube pipeline is independent from local MJPEG viewer count; local viewers no longer throttle publish FPS.
- Hardware H.264 acceleration can be revisited later, but the production path currently favors the known-stable software encoder path.

## Hardware IO and PWM Policy

- Light control uses PWM with backend priority:
  1. `pigpio` (preferred)
  2. `lgpio` (fallback)
  3. `RPi.GPIO` fallback is disabled
- If Light and Display pins conflict on PWM channel resources, Light is prioritized and Display output may be disabled.

## Service Topology

- `camcontroller.service` — main camera controller/runtime
- `camcontroller-web.service` — web settings UI
- `camcontroller-update.service` — OTA daemon and update orchestration
- `pigpiod.service` — required for preferred Light hardware PWM backend

## OTA Architecture

The OTA system is split between device-side update logic and backend release management.
For detailed daemon/update flow, settings, trigger paths, and failure modes, see `docs/OTA_DAEMON_GUIDE.md`.

### Device-side OTA

- `Updates/camcontroller_update_daemon.py` runs as `camcontroller-update.service` and performs scheduled checks.
- `Updates/camcontroller_update_manager.py` performs:
  - version check against backend
  - package download
  - SHA-256 verification
  - backup creation
  - package extraction/install
  - post-update health verification
  - rollback on failure
- Manual triggers are file-based:
  - `/home/pi/ota/commands/ota_check_trigger`
  - `/home/pi/ota/commands/ota_apply_trigger`

### Backend OTA

The server-side OTA backend implementation has been migrated out of this public repository and is maintained in the private `PyRpiCamOtaBackend` project. Device-side OTA logic in `Updates/` expects an external OTA API (configured via `OTA.server_url`) and the device client will use that configured server for checks and reporting.

Device-side endpoints and responsibilities (remaining in this repo):

- `Updates/camcontroller_update_daemon.py` and `Updates/camcontroller_update_manager.py` — device-side check/download/install/rollback logic
- The public repository does not host the production admin UI or database schema for OTA; those artifacts are owned by `PyRpiCamOtaBackend`.

### Identity and Security

- Device identity uses CPU serial + API key.
- Service sandbox settings must allow CPU serial lookup via `/proc/cpuinfo`.
- Current service configuration keeps hardening while permitting serial access.

## Persistence And Observability

- Runtime status file: `/tmp/cam_runtime_status.json`
- Apply trigger file: `/tmp/cam_reload_settings.txt`
- Apply trigger lock file: `/tmp/cam_reload_settings.lock`
- Pending changes file: `/tmp/webgui_pending_changes.json`
- Pending changes lock file: `/tmp/webgui_pending_changes.lock`
- Service action metrics file: `/tmp/cam_service_action_metrics.json`
- Service action metrics lock file: `/tmp/cam_service_action_metrics.lock`
- Logs via systemd journal and optional file logging

## Design Principles

- Keep runtime behavior predictable and restart-safe.
- Separate hardware configuration from web-editable settings.
- Prefer explicit, simple control paths over hidden implicit behavior.
