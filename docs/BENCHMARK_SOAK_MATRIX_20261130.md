# Soak Benchmark Matrix — 2026-11-30

Target: `192.168.68.119`  
Profile: `Stream` mode, `1920x1080`, `framerate=20`, local viewer active (`/stream.mjpg`)  
Duration per run: `600s` (10 minutes)

## Artifacts

- `tests/reports/benchmark_stream_fhd600_baseline_20261130.json`
- `tests/reports/benchmark_stream_fhd600_with_youtube_20261130.json`
- `tests/reports/benchmark_stream_fhd600_with_youtube_recorder_20261130.json`
- `tests/reports/benchmark_stream_fhd600_with_youtube_after_queue_fix_rerun_20261130.json`
- `tests/reports/benchmark_stream_fhd600_with_youtube_recorder_after_queue_fix_rerun_20261130.json`

## Comparative summary

| Scenario | CPU temp (°C) | CPU load (%) | Local stream FPS | Stream bytes | YouTube published FPS | YouTube drop rate | Recorder |
|---|---:|---:|---:|---:|---:|---:|---|
| Stream only | 57.1 | 18.9 | 20.0 | 1,090,703,360 | n/a | n/a | off |
| Stream + YouTube | 56.5 | 27.5 | 20.0 | 1,162,260,480 | 3.24 | 83.5% | off |
| Stream + YouTube + Recorder | 58.2 | 41.5 | 20.0 | 1,231,536,128 | 19.85 | 0.0% | on (12,105 frames, 0 errors) |

## Key findings

1. **Local stream path stayed stable**
   - All runs maintained `20.0` local stream FPS for the 10-minute duration.

2. **YouTube-only run showed severe publisher drops**
   - `published_fps=3.24`, `drop_rate_percent=83.5`, `frame_dropped=10160`, `publish_errors=1016`.
   - This indicates a queue/backpressure pathology in this specific runtime condition.

3. **YouTube + Recorder run unexpectedly stabilized YouTube path**
   - `published_fps=19.85`, `drop_rate_percent=0.0`, no publish errors.
   - Recorder remained healthy (`frames_written=12105`, `write_errors=0`).

4. **Load increased with combined workload as expected**
   - CPU load moved from `18.9%` (stream-only) to `41.5%` (stream+YouTube+recorder), while keeping full local FPS.

## Interpretation

The contrast between **YouTube-only unstable** and **YouTube+Recorder stable** suggests a timing/scheduling interaction rather than raw CPU exhaustion. A likely area is frame delivery cadence into the YouTube publisher queue and how wakeup/forwarder timing behaves with/without recorder forwarder activity.

## Post-fix 10-minute rerun (A/B)

After changing YouTube queue overflow handling to drop only the oldest frame instead of draining the full queue, a full 10-minute A/B rerun was executed.

| Scenario (post-fix rerun) | CPU temp (°C) | CPU load (%) | Local stream FPS | YouTube published FPS | YouTube drop rate | Recorder |
|---|---:|---:|---:|---:|---:|---|
| Stream + YouTube | 57.6 | 50.6 | 20.0 | 19.85 | 0.0% | off |
| Stream + YouTube + Recorder | 58.2 | 39.0 | 20.0 | 19.85 | 0.0% | on (12,081 written, 1 write error, 20 dropped) |

### Rerun findings

1. **YouTube-only instability did not reproduce after the queue fix**
   - `published_fps` recovered from ~`3.24` to `19.85`.
   - `frame_dropped=0`, `publish_errors=0`, `last_error=null`.

2. **YouTube remained stable in combined mode**
   - `published_fps=19.85` with zero YouTube drops/errors in the rerun.

3. **One recorder-side overflow event was observed in combined mode**
   - Log: `Recorder queue overflow — drained 20 stale frame(s)`.
   - Runtime stats show this as a bounded recorder-side event (`write_errors=1`, `frames_dropped=20`) while YouTube stayed healthy.

### Updated interpretation

The dominant YouTube failure mode from the earlier run was rooted in the previous queue-drain overflow strategy. After changing overflow behavior to drop only the oldest frame, YouTube path stability was restored in both YouTube-only and combined scenarios over 10-minute runs.

## 30-minute combined soak follow-up

To verify whether the earlier single recorder overflow warning represented a persistent issue, an additional long soak run was executed:

- Artifact: `tests/reports/benchmark_stream_fhd1800_with_youtube_recorder_after_queue_fix_20261130.json`
- Scenario: `Stream + YouTube + Recorder`
- Duration: `1800s` (30 minutes)

### 30-minute outcome summary

- Local stream remained stable at `20.0` FPS.
- YouTube remained stable at `published_fps=19.95`, `drop_rate_percent=0.0`, `publish_errors=0`.
- Recorder remained stable with `frames_dropped=0`, `write_errors=0` over the full run.
- Log scan scoped to the run window found **no** queue overflow/backpressure events.

### Recommendation

No immediate remediation is required for recorder overflow at this time. The earlier single overflow event appears to have been transient and did not reproduce in the longer soak. Keep current behavior, and continue monitoring recorder queue/drop counters in future long-run matrices.

## Operational triage thresholds (soak runs)

Use these thresholds to decide when investigation is required:

- **YouTube publisher (30 min combined soak):**
   - Investigate if `drop_rate_percent > 1.0` **or** `publish_errors > 0`.
   - Investigate if `published_fps < 18.0` for sustained periods.
- **Recorder publisher (30 min combined soak):**
   - Investigate if `write_errors > 0` **or** `frames_dropped > 100`.
   - Investigate if recurring overflow warnings appear in logs within the run window.
- **Local stream health:**
   - Investigate if local `actual_fps < 18.0` under single-client baseline.
- **Thermal envelope (Pi5 target used here):**
   - Watch if CPU temperature trends toward throttling territory (sustained high-70s/80+ °C).

If all thresholds remain green for a 30-minute run, treat the build as soak-stable for this workload profile.

## Recommended next debugging/benchmark step

1. Add short-interval telemetry capture for YouTube forwarder internals over time:
   - queue depth snapshots,
   - publish latency percentiles,
   - consecutive queue-drain events,
   - time-to-first-drop.

2. Re-run 10-minute A/B trio with unchanged config order to confirm reproducibility:
   - stream+YouTube (twice)
   - stream+YouTube+recorder (twice)

3. If reproduced, instrument and tune:
   - YouTube queue sizing/drain strategy,
   - forward loop wakeup cadence,
   - frame selection path under local-client active mode.

## Post-run cleanup performed

After matrix completion, runtime toggles were restored:
- `Cam.publishers.youtube.publish=false`
- `Cam.publishers.recorder.publish=false`

and restart was applied.
