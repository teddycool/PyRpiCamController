# Copilot handoff: Home Assistant MQTT and settings

Snapshot: 2026-12-19. This document is for a **new GitHub Copilot session**, not a release note. The project and its local changes are synchronized through Dropbox, so the other computer should see the same worktree, including uncommitted and untracked files. Start by inspecting the current worktree; it may have changed since this snapshot. Do not reset, clean, overwrite, commit, or push changes unless requested.

## Objective and current position

The user wants Home Assistant MQTT telemetry and eventually camera control. Home Assistant should own automation logic; the camera should validate and save requests, and settings changed externally must appear in the Web GUI. Before implementing control, the user asked to make the existing Web GUI/settings handling safe for external changes. That preparatory work has been implemented locally and tested, but not deployed to the camera.

**Next likely task:** agree on and implement MQTT control for camera mode, capture interval, recording, YouTube streaming, and an explicit apply/restart trigger. Do not claim these controls already exist. The last user request was only to create this handoff; await the user's next instruction.

## Repository state at snapshot

- Branch: `feature/homeassistant-mqtt-metrics`; HEAD `66ee88e`, also the local `main` at this snapshot. `origin/main` was at `d71ac59`.
- Feature changes are **uncommitted**, including important **untracked** source, documentation and tests. The feature was not pushed. Dropbox, not Git, is how the user expects the other computer to obtain this exact worktree.
- Root `VERSION` is unchanged at `1.8.3`. The user explicitly chose the root file as software-version authority for discovery and asked not to change its format.
- Run `git status --short --branch`, `git diff`, and `git ls-files --others --exclude-standard` in the new session before making assumptions. Preserve the user's local hardware configuration and all other existing changes. Do not use a destructive cleanup on the shared Dropbox worktree.

## Implemented: MQTT telemetry and discovery

- `CamController/Connectivity/TelemetryMQTT.py` implements optional background telemetry, retained state and online/offline availability, Home Assistant discovery, credential handling, reconnects and one-shot publishing. It currently provides telemetry, **not an MQTT command subscriber**.
- MQTT settings and the enable switch are in `Settings/settings_schema.json`; the feature defaults to disabled. The Web GUI advanced page stores the broker password separately and provides a **Publish Home Assistant discovery** action. Credentials are in a local owner-only file and must never be logged or committed; see `.gitignore` and `docs/HOME_ASSISTANT_MQTT.md`.
- Discovery is grouped by device node: `<prefix>/<component>/<device_id>/<signal>/config`, e.g. `homeassistant/sensor/ba4bb76f/cpu_temp_c/config`. State is `<base_topic>/state` and availability is `<base_topic>/availability`. Automatic and one-shot publishing share discovery generation.
- The user chose to clear old retained broker discovery messages themselves. Legacy discovery-topic deletion/migration was deliberately removed; do not silently reintroduce it.
- State contains device identifiers, system metrics and temperatures, mode, camera capture settings, and stream/recording/YouTube settings. Some values are configured flags, not proof the corresponding process is running. Missing or stale measurements are null.
- Discovery metadata uses manufacturer `www.sensorwebben.se`, a stable device identifier, product model, root `VERSION` as `sw_version`, and physical revision as `hw_version` only when known. A configured name overrides the default `<ProductType> <hostname> (sensorwebben)`.
- `CamController/hwconfig.py` and its installer template define `ProductType` and `HardwareVersion`, separate from the existing numeric configuration-structure `Version`. Default product is **Kupspan**; future products such as **Holkspan** share the software. Unknown hardware revision is `None`. Both camera and web discovery use the device's hardware profile; older profiles without these fields fall back safely.
- The release-manager OTA artifact excludes the hardware profile, and the updated updater preserves an existing profile even if an archive includes one. An older updater can still overwrite the profile when installing an older-style archive; back it up or use a profile-free OTA package for the first upgrade. See the MQTT guide for details.

## Implemented: Web GUI and settings preparation

- `Settings/settings_manager.py`: participating writers merge dirty paths under a cross-process file lock, use atomic replacement and preserve file ownership/mode. `update_if_current()` performs a locked compare-and-set for a field. A save without dirty paths refreshes instead of replacing newer disk content. Direct JSON writes outside this protocol are not protected.
- `WebGui/web_app.py`: `GET /api/settings/current` returns a fresh snapshot of non-sensitive editable values with no-store caching. `POST /api/settings/update` supports an `expected` value and returns HTTP 409 with the current value on conflict. Sensitive fields are excluded from the snapshot and conditional update path. Pending and restart responses redact sensitive values.
- `WebGui/templates/settings_form.html`: an open settings page periodically refreshes unedited fields, preserves active edits, and offers **Use latest** / **Keep mine** for conflicts. Autosaves are queued; Apply waits for them and blocks on failed, unsaved or conflicting edits. The old unconditional Mode write during Apply was removed. It reports restart **requested**, not confirmed applied; it does not reload the page and discard edits.
- Pending changes are cleared by matching snapshot entries, so newer edits are not accidentally cleared. Restart requests remain consumed by the running camera loop. A queued request does not establish that the service restarted, and a stopped camera service cannot consume it.
- Persistence and pending-change tracking are separate operations. A tracking failure is reported as a partial success requiring manual restart; a crash between save and tracking can still leave a saved change untracked. This is a known limitation, not an atomic transaction.
- OTA copying protects the settings lock inode and existing settings file. The recovery script uses `SettingsManager` rather than editing the settings file with `sed`. Lock/temporary files are excluded from relevant packaging/Git paths. Consult `Settings/UNIFIED_SETTINGS_GUIDE.md` for operational caveats.
- The Web GUI has no authentication or CSRF protection. Restrict its network access; do not treat it as a security boundary or expose it to untrusted networks.

## When implementing MQTT control

The proposal discussed, not yet implemented, is:

| Desired Home Assistant control | Camera setting/action |
| --- | --- |
| Mode selector | `Mode`: `Cam` or `Stream` |
| Capture interval | `Cam.timeslot`: integer 1–3600 seconds |
| Recording switch | `Cam.publishers.recorder.publish` |
| YouTube switch | `Cam.publishers.youtube.publish` |
| Apply/restart trigger | Request camera service restart after settings are saved |

Use an explicit allowlist, strict validation, broker ACLs and safe command handling; distinguish stored configuration, restart requested, and confirmed runtime status. Do not expose arbitrary settings, secrets, or shell commands over MQTT. Decide how to handle retained/replayed commands, acknowledgements, failures, coalescing and restart while the camera is stopped. The camera process restarts during Apply, while the web service uses two Gunicorn workers; avoid accidentally running duplicate subscribers per worker. A standalone command service is one possible design, not an approved implementation decision. Check service identities and shared-file permissions, and make all writers participate in the settings lock protocol.

## Validation and deployment status

- Latest completed local validation from the preceding session: **186 Python unit tests and 8 frontend JavaScript tests passed**; `bash -n Updates/recovery.sh` and `git diff --check` passed. Tests were not rerun when this handoff was written; revalidate on the other computer.
- Python tests: `.venv/bin/python -m pytest -q tests/unit`. Frontend behavior tests: `node --test tests/unit/settings_form_frontend.test.js`; in the previous environment Node was available at `.venv/bin/node` after installing `nodejs-wheel` into that local virtual environment. The other computer may need its own compatible Python environment and Node runtime; do not assume a Dropbox-synced virtual environment is portable.
- Useful tests include `tests/unit/test_telemetry_mqtt.py`, `test_telemetry_mqtt_web.py`, `test_settings_persistence.py`, `test_web_app_settings_update.py`, `test_web_app_service_actions.py`, `test_settings_form_render.py`, `settings_form_frontend.test.js`, and `test_hardware_metadata_lifecycle.py`.
- An earlier MQTT telemetry implementation was directly synced to camera `192.168.1.103` and its camera/web services and streaming were checked. The later grouped discovery/metadata changes and Web GUI concurrency fixes were **not** deployed or verified against a live broker/Home Assistant. The camera was offline during the later work; its present availability is unknown. A DS18B20 startup detection error was seen previously even though a 1-Wire device later appeared.
- No live testing, deployment, commit, or push is implied by unit-test success. Check reachability and obtain the user's intent before performing deployment or changing live broker/device state.

## First steps for the next Copilot session

1. Read this handoff, inspect Git status and relevant current files, and check for subsequent user edits.
2. Ask what the user wants to do next; this document does not itself authorize MQTT control implementation or deployment.
3. If continuing control work, inspect `TelemetryMQTT.py`, `Settings/settings_manager.py`, `WebGui/web_app.py`, `CamController/MainLoop.py`, service units and existing tests before selecting the architecture.
4. Run relevant tests in the local environment, add coverage for changes, and report any live-validation or deployment limitations accurately.