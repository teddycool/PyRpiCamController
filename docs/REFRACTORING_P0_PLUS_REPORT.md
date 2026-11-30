# Refactoring Report: P0 → Next Phases

Date: 2026-11-30  
Branch: `main`  
Scope baseline: whole-codebase review + implementation focused on performance and reliability for:
- CAM mode
- STREAM mode
- Local web stream
- YouTube Live
- Local recorder
- Combined stream paths

## 1) Original mission (as defined at the start)

The work started as a broad review to verify:
1. Documentation freshness vs current implementation.
2. High-impact performance and reliability bottlenecks across CAM/STREAM runtime scenarios.

After the review phase, execution switched to incremental implementation with this delivery pattern for each step:
- code changes,
- focused unit tests,
- real Raspberry Pi validation.

## 2) Environment and validation model

Primary hardware validation target used repeatedly during this job:
- Raspberry Pi at `192.168.68.119`
- user: `pi`
- restart/verification via systemd and local HTTP API calls

Validation method used throughout:
- Local focused pytest runs after each implementation increment.
- Real Pi runtime checks (service state, API behavior, contention/coalescing scenarios, file-consumption checks).

## 3) P0 checklist and completion status

## ✅ P0-1: Service action serialization
Implemented serialization so overlapping control-plane actions do not execute concurrently in unsafe combinations.

Covered actions:
- apply-and-restart
- camera-service pause/play
- reboot
- shutdown
- white-balance calibration
- metrics reset endpoint

## ✅ P0-2: Restart coalescing
Duplicate Apply requests now coalesce when restart is already pending.

Result:
- first request triggers restart request file write,
- immediate repeats return success with coalesced response,
- avoids restart-request storms.

## ✅ P0-3: Cross-worker telemetry for service actions
Service-action metrics moved from process-local behavior to shared-file + lock + atomic replace model.

Metrics now include:
- request counters (`requests`, `success`, `busy`, `error`, `coalesced`)
- latency (`last`, `max`, `total`, derived `avg`)

## ✅ P0-4: Telemetry reset + retention controls
Added:
- reset endpoint for clean validation windows,
- retention cap for number of tracked actions to bound growth.

## ✅ P0-5: Pending settings race hardening
Pending changes persistence now uses lock-safe atomic read/modify/write behavior to prevent lost updates across concurrent web workers.

## ✅ P0-6: Bulk settings write optimization
Bulk settings update endpoint changed from per-field persistence to batched persistence:
- stage all changes in memory,
- save once,
- track pending changes once.

This reduced avoidable disk churn and lock contention in multi-field updates.

## ✅ P0-7: End-to-end restart handoff hardening (web ↔ runtime)
Restart trigger handoff now uses shared locking + atomic write/consume semantics:
- Web writes restart request atomically under lock,
- MainLoop consumes-and-clears under lock.

This closes race windows between writer/reader processes.

## 4) Key technical outcomes

1. **Control-plane safety improved** under concurrent requests.
2. **Cross-worker observability made reliable** for action metrics.
3. **File-based IPC paths hardened** with lock + atomic replace patterns.
4. **Write amplification reduced** in both settings and pending-change paths.
5. **Real-device behavior now matches intended semantics** (busy/coalesced/success states).

## 5) Notable incident during rollout and resolution

During live Pi rollout of restart-locking, `/api/service/apply-and-restart` briefly returned 500 due to lock-file permission mode interaction.

Resolution:
- switched restart lock-file open mode to read-only lock acquisition (`O_RDONLY | O_CREAT`) while still using `flock` semantics.
- re-ran unit tests and Pi scenario validations successfully.

## 6) Test and validation summary

Representative focused unit runs during this phase included:
- web service-action suite,
- web settings update suite,
- mainloop reload request consumption suite,
- state transition regression suite.

Observed result snapshots across increments:
- `15 passed`
- `17 passed`
- `21 passed`
- `17 passed` (post-permission fix focused re-run)

Real Pi scenario validations repeatedly confirmed:
- endpoint locking and busy responses,
- restart coalescing behavior,
- metrics aggregation/reset/retention behavior,
- pending-change concurrency safety,
- restart request file consumption by runtime loop,
- service health after deployment (`camcontroller.service`, `camcontroller-web.service` active).

## 7) Primary files touched in this refactoring stream

Control plane / runtime:
- `WebGui/web_app.py`
- `CamController/MainLoop.py`

State/pipeline/runtime hardening from the same refactoring stream:
- `CamController/CamStates/PostState.py`
- `CamController/CamStates/StreamState.py`
- `CamController/StreamingServer/ModernStreamingServer.py`
- `CamController/Publishers/HttpPublisher.py`
- `CamController/Publishers/RecorderPublisher.py`
- `CamController/Publishers/YouTubePublisher.py`

Schema and tests:
- `Settings/settings_schema.json`
- `tests/unit/test_web_app_service_actions.py`
- `tests/unit/test_web_app_settings_update.py`
- `tests/unit/test_mainloop_reload_request.py`
- `tests/unit/test_camera_interface_integration.py`
- `tests/unit/test_http_publisher.py`
- `tests/unit/test_mainloop_state_transition.py`
- `tests/unit/test_youtube_publisher.py`
- `tests/unit/test_recorder_publisher.py`

Documentation updated as part of closeout:
- `RELEASE_NOTES.md`
- `ARCHITECTURE.md`

## 8) Current status

P0 refactoring goals defined for this stream are complete.

The system is now in a better state for:
- concurrent control-plane safety,
- deterministic restart request handling,
- operational telemetry quality,
- lower write overhead under web-driven configuration changes.

### Streaming stability status (latest validation)

- Post-fix 10-minute reruns and an additional 30-minute combined soak were completed on target Pi hardware.
- YouTube path remained stable in reruns (`published_fps ~19.9`, `drop_rate_percent=0`, `publish_errors=0`).
- Recorder path remained stable in the 30-minute follow-up (`frames_dropped=0`, `write_errors=0`).
- Conclusion: no immediate additional code changes required for this issue; continue threshold-based monitoring.

## 9) Next phase candidates (P1+)

Suggested continuation topics:
1. Extended long-run matrix benchmarking across CAM/STREAM + YouTube + recorder combinations.
2. Additional observability depth (trend snapshots/rollups for service-action latency over time).
3. Documentation expansion for operational runbooks and troubleshooting playbooks using new telemetry endpoints.
4. Optional follow-up resilience checks around startup timing and degraded network transitions.

### Suggested investigation trigger thresholds

- Start a new investigation if any 30-minute combined soak shows:
	- YouTube: `drop_rate_percent > 1.0` or `publish_errors > 0` or sustained `published_fps < 18`.
	- Recorder: `write_errors > 0` or `frames_dropped > 100` or recurring overflow warnings.
	- Local stream: sustained `actual_fps < 18` under single-client baseline.

---

This document is intended as the single handoff artifact for the current refactoring wave from initial P0 planning through implementation and real-device validation.
