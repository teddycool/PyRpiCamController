# Benchmark Baseline (P1) — 2026-11-30

Target: `192.168.68.119` (`pi`)  
Branch: `main`  
Context: Post-P0 control-plane/refactoring hardening, preparing next-phase optimization work toward 2.0.

## Scenarios run

1. **CAM snapshot baseline (max resolution)**
   - Mode: `Cam`
   - Resolution: `4608x2592`
   - Tool: `tools/real_pi_benchmark.py --scenario snapshot`

2. **STREAM baseline (FHD, local viewer)**
   - Mode: `Stream`
   - Resolution: `1920x1080`
   - Duration: `45s`
   - Tool: `tools/real_pi_benchmark.py --scenario stream`

3. **STREAM + Recorder (FHD, local viewer + recorder)**
   - Mode: `Stream`
   - Resolution: `1920x1080`
   - Recorder: `Cam.publishers.recorder.publish=true`
   - Duration: `45s`
   - Tool: `tools/real_pi_benchmark.py --scenario stream`

Recorder setting was restored to `false` after validation.

## Raw artifacts

- `tests/reports/benchmark_cam_max_snapshot_20261130.json`
- `tests/reports/benchmark_stream_fhd45_20261130.json`
- `tests/reports/benchmark_stream_fhd45_with_recorder_20261130.json`

## Key metrics summary

| Scenario | CPU temp (°C) | Thermal (°C) | Load 1m | Stream FPS | Clients | Stream bytes (45s) | Recorder state |
|---|---:|---:|---:|---:|---:|---:|---|
| CAM max snapshot | 49.4 | 50.15 | 0.127 | n/a | n/a | n/a | n/a |
| STREAM FHD | 50.5 | 51.8 | 0.495 | 20.0 | 1 | 78,864,384 | disabled |
| STREAM FHD + Recorder | 52.7 | 52.9 | 0.842 | 20.0 | 1 | 84,574,208 | enabled, 996 frames written, 0 write errors |

## Observations

1. **Core stream stability is good at FHD**
   - Stream maintained `20.0` FPS in both stream scenarios.
   - No immediate stream degradation with recorder enabled.

2. **Recorder overhead is measurable but acceptable in this run**
   - Load moved from `~0.50` to `~0.84` (+~0.35).
   - CPU/thermal increased by about `+2.2°C` / `+1.1°C`.
   - Recorder wrote frames without errors (`write_errors=0`).

3. **Thermal headroom remains available on this device for tested durations**
   - Highest observed thermal reading here: `52.9°C`.
   - No sign of immediate thermal throttle risk in these short runs.

## Constraints and not-yet-measured paths

- YouTube Live combined workload was **not benchmarked** in this pass (stream key/config not included in this matrix run).
- Long-duration soak behavior (>30–60 min) remains to be measured.
- Multi-client local stream contention not measured in this pass.

## Recommended next benchmark pass (P1 continuation)

1. **Long-run soak matrix** (30–60 min per case):
   - Stream only (FHD)
   - Stream + Recorder
   - Stream + YouTube
   - Stream + Recorder + YouTube

2. **Slow-client stress**
   - 2–3 local viewers with varied network quality.
   - Track `slow_client_*` counters and stream write errors over time.

3. **Thermal and stability thresholds**
   - Capture peak temperature, load trend, and any fps drift.
   - Confirm no queue growth or recovery-loop churn in publisher metrics.

4. **2.0 readiness gate proposal**
   - Define acceptance criteria for sustained FPS, max temp, error counters, and restart-free uptime across combined scenarios.

---

This document is the first quantitative P1 baseline after the P0 refactoring and hardening phase.
