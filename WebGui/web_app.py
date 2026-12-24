# This software-file was created by Pär Sundbäck and is part of the PyRpiCamController project
# The complete project is available at: https://github.com/teddycool/PyRpiCamController
# The project is licensed under GNU GPLv3, check the LICENSE file for details.

__author__ = 'teddycool'

from flask import Flask, render_template, request, redirect, jsonify, flash, make_response
import sys
import os
import json as json_module  # Use different name to avoid conflicts
import subprocess
import socket
import time
import datetime
import shutil
import logging
import threading
import fcntl
import re
import statistics
import importlib
import platform
import shlex
from typing import Any
from logging.handlers import RotatingFileHandler
from pathlib import Path
from contextlib import contextmanager
# Add parent directory to path to access Settings module
from Settings.settings_manager import SettingsManager, settings_manager
from Settings import change_tracker
from CamController.Connectivity import TelemetryMQTT
from CamController.IO import DS18B20TempMonitor as temperature_sensors
try:
    from CamController.hwconfig import hwconfig1 as hardware_config
except ImportError:
    hardware_config = {}

OTA_SHARED_DIR = Path('/home/pi/ota')
OTA_COMMAND_DIR = OTA_SHARED_DIR / 'commands'
OTA_WEB_BACKUP_DIR = OTA_SHARED_DIR / 'web_backups'
OTA_CHANGELOG_FILE = OTA_SHARED_DIR / 'ota_changelog.txt'
WEB_LOG_DIR = Path('/home/pi/shared/logs')
WEB_LOG_FILE = WEB_LOG_DIR / 'camcontroller_web.log'
DEFAULT_METRICS_LOG_FILE = WEB_LOG_DIR / 'cam-metrics.log'
SERVICE_ACTION_LOCK_FILE = '/tmp/cam_service_action.lock'
SERVICE_ACTION_METRICS_FILE = '/tmp/cam_service_action_metrics.json'
SERVICE_ACTION_METRICS_LOCK_FILE = '/tmp/cam_service_action_metrics.lock'
SERVICE_ACTION_METRICS_MAX_ACTIONS = 32
DEVICE_MODEL_PATH = Path('/proc/device-tree/model')
MEMINFO_PATH = Path('/proc/meminfo')
OS_RELEASE_PATH = Path('/etc/os-release')
FS_HEALTH_SOURCES = [
    WEB_LOG_DIR / 'cam.log',
    WEB_LOG_DIR / 'cam-metrics.log',
    WEB_LOG_DIR / 'camcontroller_update.log',
    WEB_LOG_DIR / 'camcontroller_web.log',
    WEB_LOG_DIR / 'camcontroller_update_recovery.log',
]

app = Flask(__name__)
app.secret_key = 'your-secret-key-here'  # Change this to a random secret key

I18N_DIR = Path(__file__).resolve().parent / 'i18n'
WEBGUI_LANGUAGE_CONFIG_FILE = Path(__file__).resolve().parent / 'languages.json'

SERVICE_ACTION_METRICS_LOCK = threading.Lock()
SERVICE_ACTION_METRICS = {}


def _deep_merge_dict(base: dict, override: dict) -> dict:
    """Merge nested dict values from override into base and return a new dict."""
    merged = dict(base)
    for key, value in override.items():
        existing = merged.get(key)
        if isinstance(existing, dict) and isinstance(value, dict):
            merged[key] = _deep_merge_dict(existing, value)
        else:
            merged[key] = value
    return merged


def _load_json_dict(path: Path) -> dict:
    """Load a JSON object from disk, returning an empty dict on any error."""
    try:
        with path.open('r', encoding='utf-8') as handle:
            payload = json_module.load(handle)
        if isinstance(payload, dict):
            return payload
    except Exception:
        pass
    return {}


def _load_webgui_language_config() -> dict:
    """Load and validate active Web GUI languages and their display metadata."""
    with WEBGUI_LANGUAGE_CONFIG_FILE.open('r', encoding='utf-8') as handle:
        config = json_module.load(handle)
    if not isinstance(config, dict):
        raise ValueError("Web GUI language configuration must be an object")

    languages = config.get('languages')
    default_language = config.get('default')
    if not isinstance(languages, dict) or not languages:
        raise ValueError("Web GUI language configuration must define languages")
    if not isinstance(default_language, str) or default_language not in languages:
        raise ValueError("Default Web GUI language must be configured")

    for language, metadata in languages.items():
        if not re.fullmatch(r'[a-z]{2}(?:-[A-Z]{2})?', language):
            raise ValueError(f"Invalid Web GUI language code: {language}")
        if not isinstance(metadata, dict) or not isinstance(metadata.get('name'), str):
            raise ValueError(f"Web GUI language {language} must have a display name")
        if not isinstance(metadata.get('locale', language), str):
            raise ValueError(f"Web GUI language {language} has an invalid locale")

    return config


WEBGUI_LANGUAGE_CONFIG = _load_webgui_language_config()
WEBGUI_LANGUAGES = WEBGUI_LANGUAGE_CONFIG['languages']
DEFAULT_WEBGUI_LANG = WEBGUI_LANGUAGE_CONFIG['default']
SUPPORTED_WEBGUI_LANGS = set(WEBGUI_LANGUAGES)
WEBGUI_LANGUAGE_LOOKUP = {language.lower(): language for language in WEBGUI_LANGUAGES}


def _resolve_webgui_lang() -> str:
    """Resolve language from query param, then cookie, with sane fallback."""
    query_lang = (request.args.get('lang') or '').strip().lower()
    if query_lang in WEBGUI_LANGUAGE_LOOKUP:
        return WEBGUI_LANGUAGE_LOOKUP[query_lang]

    cookie_lang = (request.cookies.get('webgui_lang') or '').strip().lower()
    if cookie_lang in WEBGUI_LANGUAGE_LOOKUP:
        return WEBGUI_LANGUAGE_LOOKUP[cookie_lang]

    return DEFAULT_WEBGUI_LANG


def _load_webgui_i18n(lang: str) -> dict:
    """Load merged UI/settings translations for the requested language."""
    requested_lang = lang if lang in SUPPORTED_WEBGUI_LANGS else DEFAULT_WEBGUI_LANG

    merged = _load_json_dict(I18N_DIR / 'en.json')
    merged = _deep_merge_dict(merged, _load_json_dict(I18N_DIR / 'settings.en.json'))

    if requested_lang != 'en':
        merged = _deep_merge_dict(merged, _load_json_dict(I18N_DIR / f'{requested_lang}.json'))
        merged = _deep_merge_dict(merged, _load_json_dict(I18N_DIR / f'settings.{requested_lang}.json'))

    return merged


def _record_service_action_metric(action_name: str, outcome: str, duration_ms: float):
    """Track lightweight request outcome and latency metrics for service actions."""
    duration_ms = max(0.0, float(duration_ms))
    with SERVICE_ACTION_METRICS_LOCK:
        metrics_data = dict(SERVICE_ACTION_METRICS)

        lock_fd = None
        try:
            lock_fd = os.open(SERVICE_ACTION_METRICS_LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o644)
            fcntl.flock(lock_fd, fcntl.LOCK_EX)

            if os.path.exists(SERVICE_ACTION_METRICS_FILE):
                try:
                    with open(SERVICE_ACTION_METRICS_FILE, 'r', encoding='utf-8') as handle:
                        file_data = json_module.load(handle)
                    if isinstance(file_data, dict):
                        metrics_data.update(file_data)
                except Exception:
                    pass

            metrics = metrics_data.setdefault(action_name, {
                'requests': 0,
                'success': 0,
                'busy': 0,
                'error': 0,
                'coalesced': 0,
                'last_duration_ms': 0.0,
                'max_duration_ms': 0.0,
                'total_duration_ms': 0.0,
                'last_updated_ts': 0.0,
            })

            metrics['requests'] += 1
            if outcome == 'coalesced':
                metrics['coalesced'] += 1
                metrics['success'] += 1
            elif outcome in ('success', 'busy', 'error'):
                metrics[outcome] += 1
            else:
                metrics['error'] += 1

            metrics['last_duration_ms'] = round(duration_ms, 2)
            metrics['max_duration_ms'] = round(max(metrics['max_duration_ms'], duration_ms), 2)
            metrics['total_duration_ms'] = round(metrics['total_duration_ms'] + duration_ms, 2)
            metrics['last_updated_ts'] = round(time.time(), 3)

            if len(metrics_data) > SERVICE_ACTION_METRICS_MAX_ACTIONS:
                ordered = sorted(
                    metrics_data.items(),
                    key=lambda item: float(item[1].get('last_updated_ts', 0.0)) if isinstance(item[1], dict) else 0.0,
                )
                overflow = len(metrics_data) - SERVICE_ACTION_METRICS_MAX_ACTIONS
                for action_to_remove, _ in ordered[:overflow]:
                    metrics_data.pop(action_to_remove, None)

            temp_path = SERVICE_ACTION_METRICS_FILE + '.tmp'
            with open(temp_path, 'w', encoding='utf-8') as handle:
                json_module.dump(metrics_data, handle)
            os.replace(temp_path, SERVICE_ACTION_METRICS_FILE)

            SERVICE_ACTION_METRICS.clear()
            SERVICE_ACTION_METRICS.update(metrics_data)
        finally:
            if lock_fd is not None:
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
                except Exception:
                    pass
                try:
                    os.close(lock_fd)
                except Exception:
                    pass


def _get_service_action_metrics_snapshot() -> dict[str, dict[str, float | int]]:
    """Return a stable snapshot of current service action metrics."""
    with SERVICE_ACTION_METRICS_LOCK:
        snapshot = {
            action: dict(values)
            for action, values in SERVICE_ACTION_METRICS.items()
        }

        lock_fd = None
        try:
            lock_fd = os.open(SERVICE_ACTION_METRICS_LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o644)
            fcntl.flock(lock_fd, fcntl.LOCK_SH)
            if os.path.exists(SERVICE_ACTION_METRICS_FILE):
                try:
                    with open(SERVICE_ACTION_METRICS_FILE, 'r', encoding='utf-8') as handle:
                        file_data = json_module.load(handle)
                    if isinstance(file_data, dict):
                        snapshot = {
                            action: dict(values)
                            for action, values in file_data.items()
                            if isinstance(values, dict)
                        }
                except Exception:
                    pass
        finally:
            if lock_fd is not None:
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
                except Exception:
                    pass
                try:
                    os.close(lock_fd)
                except Exception:
                    pass

    for values in snapshot.values():
        requests = int(values.get('requests', 0))
        total_duration = float(values.get('total_duration_ms', 0.0))
        values['avg_duration_ms'] = round(total_duration / requests, 2) if requests > 0 else 0.0

    return snapshot


def _reset_service_action_metrics() -> None:
    """Clear in-memory and shared-file service action telemetry."""
    with SERVICE_ACTION_METRICS_LOCK:
        lock_fd = None
        try:
            lock_fd = os.open(SERVICE_ACTION_METRICS_LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o644)
            fcntl.flock(lock_fd, fcntl.LOCK_EX)

            SERVICE_ACTION_METRICS.clear()

            for path in (SERVICE_ACTION_METRICS_FILE, SERVICE_ACTION_METRICS_FILE + '.tmp'):
                try:
                    if os.path.exists(path):
                        os.remove(path)
                except Exception:
                    pass
        finally:
            if lock_fd is not None:
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
                except Exception:
                    pass
                try:
                    os.close(lock_fd)
                except Exception:
                    pass


def _setup_web_logger():
    """Create a dedicated rotating file logger for Web GUI operational events."""
    logger = logging.getLogger('camcontroller.web')
    if logger.handlers:
        return logger

    logger.setLevel(logging.INFO)
    formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')

    try:
        WEB_LOG_DIR.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(WEB_LOG_FILE, maxBytes=1024 * 1024, backupCount=5)
    except Exception:
        fallback_path = Path('/tmp/camcontroller_web.log')
        handler = RotatingFileHandler(fallback_path, maxBytes=1024 * 1024, backupCount=2)

    handler.setFormatter(formatter)
    logger.addHandler(handler)
    logger.propagate = False
    return logger


def _is_sensitive_setting(field_path: str, schema_info: dict = None) -> bool:
    """Return True when a setting should not log raw values."""
    if schema_info and schema_info.get('type') == 'password':
        return True

    lowered = field_path.lower()
    sensitive_markers = ('password', 'passwd', 'secret', 'token', 'api_key', 'apikey', 'stream_key')
    return any(marker in lowered for marker in sensitive_markers)


def _format_setting_value_for_log(field_path: str, value, schema_info: dict = None) -> str:
    """Return safe, compact value text for logging."""
    if _is_sensitive_setting(field_path, schema_info):
        return '<redacted>'

    value_text = str(value)
    if len(value_text) > 120:
        return value_text[:117] + '...'
    return value_text


def _schedule_privileged_command(command_args, delay_seconds: float = 1.5):
    """Run a privileged command shortly after the HTTP response is returned."""
    def _execute_command():
        try:
            WEB_LOGGER.info('Executing privileged command: %s', ' '.join(command_args))
            subprocess.run(command_args, check=False)
        except Exception:
            WEB_LOGGER.exception('Privileged command failed: %s', command_args)

    timer = threading.Timer(delay_seconds, _execute_command)
    timer.daemon = True
    timer.start()


@contextmanager
def _service_action_lock_context(action_name: str, timeout_seconds: float = 2.0):
    """Serialize service-control actions across concurrent web requests."""
    lock_fd = None
    start = time.time()
    lock_path = SERVICE_ACTION_LOCK_FILE

    try:
        lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
        while True:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                if time.time() - start >= timeout_seconds:
                    raise TimeoutError(f"Service action lock timeout for {action_name}") from exc
                time.sleep(0.05)
        yield
    finally:
        if lock_fd is not None:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                os.close(lock_fd)
            except Exception:
                pass


def _is_restart_request_pending() -> bool:
    """Return True if a restart request file currently exists."""
    return change_tracker.restart_pending()


def _is_camera_service_active() -> bool:
    """Return True when the main camera service is currently active."""
    try:
        result = subprocess.run(
            ['/bin/systemctl', 'is-active', 'camcontroller.service'],
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode == 0 and result.stdout.strip() == 'active'
    except Exception:
        WEB_LOGGER.exception('Failed to read camcontroller.service status')
        return False


def _run_systemctl_for_camera(action: str, timeout_seconds: int = 20):
    """Run systemctl action for camcontroller.service and return (ok, stderr)."""
    try:
        result = subprocess.run(
            ['sudo', '-n', '/bin/systemctl', action, 'camcontroller.service'],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout_seconds,
        )
        stderr_text = (result.stderr or '').strip()
        return result.returncode == 0, stderr_text
    except subprocess.TimeoutExpired:
        return False, 'systemctl command timed out'
    except Exception as exc:
        return False, str(exc)


def _normalize_resolution(value: Any, fallback: tuple[int, int] = (1280, 720)) -> tuple[int, int]:
    """Return a safe (width, height) resolution tuple for camera calibration."""
    if isinstance(value, (list, tuple)) and len(value) == 2:
        try:
            width = int(value[0])
            height = int(value[1])
            if width > 0 and height > 0:
                return (width, height)
        except (TypeError, ValueError):
            pass
    return fallback


def _extract_colour_gains(metadata: Any) -> tuple[float, float] | None:
    """Extract ColourGains from libcamera metadata when available."""
    if not isinstance(metadata, dict):
        return None

    gains = metadata.get("ColourGains")
    if gains is None:
        gains = metadata.get("ColorGains")

    if not isinstance(gains, (list, tuple)) or len(gains) < 2:
        return None

    try:
        return float(gains[0]), float(gains[1])
    except (TypeError, ValueError):
        return None


def _compute_center_luma(rgb_frame: Any) -> float | None:
    """Estimate center-frame luma to detect too dark/overexposed calibration scenes."""
    try:
        if rgb_frame is None or len(rgb_frame.shape) < 3:
            return None

        height, width = int(rgb_frame.shape[0]), int(rgb_frame.shape[1])
        if height <= 0 or width <= 0:
            return None

        x0 = int(width * 0.25)
        x1 = int(width * 0.75)
        y0 = int(height * 0.25)
        y1 = int(height * 0.75)
        roi = rgb_frame[y0:y1, x0:x1]

        if roi is None or getattr(roi, 'size', 0) == 0:
            return None

        channel_means = roi.mean(axis=(0, 1))
        if len(channel_means) < 3:
            return None

        red = float(channel_means[0])
        green = float(channel_means[1])
        blue = float(channel_means[2])
        return (0.2126 * red) + (0.7152 * green) + (0.0722 * blue)
    except Exception:
        return None


def _capture_white_balance_gains_from_reference() -> dict[str, Any]:
    """Capture AWB-derived colour gains from a white reference scene."""
    try:
        picamera2_module = importlib.import_module('picamera2')
        Picamera2 = getattr(picamera2_module, 'Picamera2')
    except Exception as exc:
        raise RuntimeError(f"Picamera2 is unavailable for WB calibration: {exc}") from exc

    try:
        libcamera = importlib.import_module('libcamera')
    except Exception:
        libcamera = None

    camera_index_raw = settings_manager.get('CamInterface', 0)
    try:
        camera_index = max(0, int(camera_index_raw))
    except (TypeError, ValueError):
        camera_index = 0

    resolution = _normalize_resolution(settings_manager.get('Cam.resolution', [1280, 720]))

    cam = None
    samples: list[tuple[float, float]] = []
    luma_samples: list[float] = []

    try:
        try:
            cam = Picamera2(camera_num=camera_index)
        except TypeError:
            cam = Picamera2()

        still_config = cam.create_still_configuration(main={"format": "RGB888", "size": resolution})
        cam.configure(still_config)
        cam.start(show_preview=False)

        controls: dict[str, Any] = {"AwbEnable": True}
        if libcamera is not None:
            controls["AwbMode"] = libcamera.controls.AwbModeEnum.Auto
        cam.set_controls(controls)

        time.sleep(1.2)

        for _ in range(14):
            request_obj = cam.capture_request()
            metadata = request_obj.get_metadata()
            frame = request_obj.make_array("main")
            request_obj.release()

            gains = _extract_colour_gains(metadata)
            if gains is not None:
                samples.append(gains)

            luma = _compute_center_luma(frame)
            if luma is not None:
                luma_samples.append(luma)

            time.sleep(0.05)

    finally:
        if cam is not None:
            try:
                cam.stop()
            except Exception:
                pass
            try:
                cam.close()
            except Exception:
                pass

    if not samples:
        raise RuntimeError("Could not read AWB colour gains from camera metadata. Try again with white paper filling most of the image.")

    if luma_samples:
        avg_luma = float(sum(luma_samples) / len(luma_samples))
        if avg_luma < 40:
            raise RuntimeError("Calibration scene is too dark. Increase light and try again.")
        if avg_luma > 248:
            raise RuntimeError("Calibration scene is overexposed. Reduce light/exposure and try again.")
    else:
        avg_luma = None

    red_gain = float(statistics.median(sample[0] for sample in samples))
    blue_gain = float(statistics.median(sample[1] for sample in samples))

    red_gain = max(0.5, min(8.0, red_gain))
    blue_gain = max(0.5, min(8.0, blue_gain))

    return {
        'red_gain': round(red_gain, 4),
        'blue_gain': round(blue_gain, 4),
        'sample_count': len(samples),
        'avg_luma': round(avg_luma, 2) if avg_luma is not None else None,
        'resolution': [int(resolution[0]), int(resolution[1])],
        'camera_index': camera_index,
    }


WEB_LOGGER = _setup_web_logger()


SECTION_ORDER = [
    'System',
    'Logging',
    'Temperature sensors',
    'Camera',
    'Stream',
    'Home Assistant MQTT',
    'YouTube Live',
    'Updates (OTA)',
    'Storage',
    'Vision',
]


def _get_display_section(field_path: str, schema_info: dict) -> str:
    """Map raw schema sections to clearer Web GUI sections."""
    if field_path.startswith('Cam.publishers.youtube.'):
        return 'YouTube Live'

    if field_path == 'OtaEnable' or field_path.startswith('OTA.'):
        return 'Updates (OTA)'

    return schema_info.get('section', 'General')


def _order_grouped_sections(section_map: dict) -> dict:
    """Return grouped sections in a stable, user-friendly order."""
    ordered = {}

    for section_name in SECTION_ORDER:
        fields = section_map.get(section_name)
        if fields:
            ordered[section_name] = fields

    for section_name in sorted(section_map.keys()):
        if section_name not in ordered:
            ordered[section_name] = section_map[section_name]

    return ordered


def _normalize_update_status(update_info: dict) -> dict:
    """Avoid leaving the UI stuck in 'checking' when the last check is stale."""
    if (
        update_info.get('update_status') == 'applying'
        and update_info.get('current_version')
        and update_info.get('available_version')
        and update_info.get('current_version') == update_info.get('available_version')
    ):
        normalized = dict(update_info)
        normalized['available_version'] = ''
        normalized['has_update'] = False
        normalized['update_status'] = 'idle'
        normalized['status_message'] = 'Previous update completed; cleared stale applying state.'
        return normalized

    if update_info.get('update_status') != 'checking':
        return update_info

    last_check = update_info.get('last_check')
    if not last_check:
        return update_info

    try:
        last_check_dt = datetime.datetime.strptime(last_check, '%Y-%m-%d %H:%M:%S')
        age_seconds = (datetime.datetime.now() - last_check_dt).total_seconds()
    except Exception:
        return update_info

    if age_seconds > 90:
        normalized = dict(update_info)
        normalized['update_status'] = 'error'
        normalized['status_message'] = 'Previous update check appears stuck or failed.'
        return normalized

    return update_info


def _ensure_ota_command_dir():
    """Ensure the OTA command directory exists for web/daemon coordination."""
    OTA_COMMAND_DIR.mkdir(parents=True, exist_ok=True)


def _ensure_ota_command_dir_writable():
    """Validate that the OTA command directory is writable by the web process."""
    _ensure_ota_command_dir()
    if not os.access(OTA_COMMAND_DIR, os.W_OK):
        raise PermissionError(
            f"OTA command directory is not writable: {OTA_COMMAND_DIR}. "
            "Fix ownership/permissions (expected writable by web service user)."
        )


def _set_runtime_setting(path, value):
    """Persist OTA runtime state, including readonly status fields."""
    settings_manager.set(path, value, save=True, allow_readonly=True)


def _tail_lines(path: Path, max_lines: int = 1200):
    """Read up to max_lines from file tail without loading very large files fully."""
    try:
        with path.open('r', encoding='utf-8', errors='replace') as handle:
            lines = handle.readlines()
            if len(lines) > max_lines:
                return lines[-max_lines:]
            return lines
    except Exception:
        return []


def _get_metrics_log_path() -> Path:
    """Return the active metrics log path used by the controller."""
    try:
        configured_path = settings_manager.get('MetricsLogFilePath')
        if configured_path:
            return Path(str(configured_path))
    except Exception:
        pass
    return DEFAULT_METRICS_LOG_FILE


def _get_rotated_metrics_log_paths(base_path: Path) -> list[Path]:
    """Return available metrics log files in newest-to-oldest rotation order."""
    candidates = [base_path]

    try:
        pattern = f"{base_path.name}.*"
        for candidate in base_path.parent.glob(pattern):
            suffix = candidate.name[len(base_path.name):]
            if not suffix.startswith('.'):
                continue
            rotation_token = suffix[1:]
            if not rotation_token.isdigit():
                continue
            candidates.append(candidate)
    except Exception:
        return [base_path]

    def _rotation_rank(path: Path) -> int:
        if path == base_path:
            return 0
        suffix = path.name[len(base_path.name):]
        if suffix.startswith('.') and suffix[1:].isdigit():
            return int(suffix[1:])
        return 10_000

    return sorted(set(candidates), key=_rotation_rank)


def _tail_lines_from_rotated_logs(base_path: Path, max_lines: int = 25000) -> tuple[list[str], list[Path]]:
    """Read bounded tail lines across metrics log rotations, newest file first."""
    max_lines = max(100, int(max_lines))
    selected_paths: list[Path] = []
    collected_lines: list[str] = []
    remaining = max_lines

    all_paths = _get_rotated_metrics_log_paths(base_path)
    for log_path in all_paths:
        if remaining <= 0:
            break
        if not log_path.exists():
            continue

        lines = _tail_lines(log_path, max_lines=remaining)
        if not lines:
            continue

        selected_paths.append(log_path)
        collected_lines.extend(lines)
        remaining -= len(lines)

    return collected_lines, selected_paths


def _extract_temperature_fields(payload: dict, prefix: str = '') -> dict[str, float]:
    """Extract all numeric temperature fields from a nested metrics payload."""
    results = {}

    for key, value in payload.items():
        path = f'{prefix}.{key}' if prefix else key
        if isinstance(value, dict):
            results.update(_extract_temperature_fields(value, path))
        elif isinstance(value, (int, float)) and 'temperature' in key.lower():
            results[path] = float(value)

    return results


def _format_temperature_label(field_path: str) -> str:
    """Map metrics field paths to short user-friendly chart labels."""
    label_map = {
        'cpu_temperature': 'CPU',
        'sensors.environment_temperature': 'Environment',
    }

    if field_path in label_map:
        return label_map[field_path]

    parts = [part.replace('_', ' ').strip() for part in field_path.split('.') if part]
    return ' / '.join(part.title() for part in parts)


def _estimate_sample_interval_seconds(timestamps: list[float]) -> float | None:
    """Estimate sample interval from monotonic timestamps using median delta."""
    if len(timestamps) < 3:
        return None

    sorted_ts = sorted(set(timestamps))
    deltas = []
    for idx in range(1, len(sorted_ts)):
        delta = sorted_ts[idx] - sorted_ts[idx - 1]
        if delta > 0:
            deltas.append(delta)

    if not deltas:
        return None

    deltas.sort()
    middle = len(deltas) // 2
    if len(deltas) % 2 == 0:
        return (deltas[middle - 1] + deltas[middle]) / 2.0
    return deltas[middle]


def _build_status_transitions(status_timeline: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return condensed mode/YouTube transition events from timeline points."""
    transitions = []
    previous_mode = None
    previous_youtube = None

    for point in status_timeline:
        timestamp = point.get('timestamp')
        mode = point.get('mode')
        youtube_active = point.get('youtube_live_active')

        mode_changed = mode != previous_mode
        youtube_changed = youtube_active != previous_youtube

        if mode_changed or youtube_changed:
            transitions.append({
                'timestamp': timestamp,
                'mode': mode,
                'youtube_live_active': youtube_active,
                'mode_changed': mode_changed,
                'youtube_changed': youtube_changed,
            })

        previous_mode = mode
        previous_youtube = youtube_active

    return transitions


def _load_metrics_dashboard_history(window_minutes: int = 24 * 60, max_lines: int = 25000) -> dict:
    """Read recent metrics history for dashboard widgets over a fixed 24-hour window."""
    window_minutes = max(60, min(int(window_minutes), 24 * 60))
    metrics_log_path = _get_metrics_log_path()
    now_ts = time.time()
    window_start_ts = now_ts - (window_minutes * 60)

    temperature_points_by_field = {}
    cpu_load_points = []
    storage_free_points = []
    storage_used_points = []
    sampled_timestamps = []

    samples_seen = 0
    newest_sample_ts = None
    oldest_sample_ts = None
    latest_mode = None
    latest_youtube_active = None
    status_timeline = []

    lines, source_paths = _tail_lines_from_rotated_logs(metrics_log_path, max_lines=max_lines)
    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue

        try:
            entry = json_module.loads(line)
        except Exception:
            continue

        payload = entry.get('data')
        if not isinstance(payload, dict):
            continue

        sample_ts = payload.get('sample_timestamp', entry.get('timestamp'))
        try:
            sample_ts = float(sample_ts)
        except Exception:
            continue

        if sample_ts < window_start_ts:
            continue

        sampled_timestamps.append(sample_ts)

        mode_value = payload.get('mode')
        mode = None
        if isinstance(mode_value, str):
            mode_candidate = mode_value.strip().lower()
            if mode_candidate in ('cam', 'stream'):
                mode = mode_candidate

        youtube_active = None
        if mode == 'stream':
            components = payload.get('components')
            youtube_info = components.get('youtube') if isinstance(components, dict) else None
            if isinstance(youtube_info, dict):
                youtube_active = bool(youtube_info.get('enabled')) and bool(youtube_info.get('running'))
            else:
                youtube_active = False

        temperature_fields = _extract_temperature_fields(payload)

        cpu_load_info = payload.get('cpu_load') if isinstance(payload.get('cpu_load'), dict) else {}
        cpu_load_per_cpu = cpu_load_info.get('load_per_cpu_1m')
        try:
            cpu_load_percent = float(cpu_load_per_cpu) * 100.0 if cpu_load_per_cpu is not None else None
        except Exception:
            cpu_load_percent = None

        storage_info = payload.get('storage') if isinstance(payload.get('storage'), dict) else {}
        total_bytes = storage_info.get('total_bytes')
        free_bytes = storage_info.get('free_bytes')
        used_bytes = storage_info.get('used_bytes')

        try:
            total_bytes = float(total_bytes) if total_bytes is not None else None
        except Exception:
            total_bytes = None
        try:
            free_bytes = float(free_bytes) if free_bytes is not None else None
        except Exception:
            free_bytes = None
        try:
            used_bytes = float(used_bytes) if used_bytes is not None else None
        except Exception:
            used_bytes = None

        if used_bytes is None and total_bytes is not None and free_bytes is not None:
            used_bytes = max(0.0, total_bytes - free_bytes)

        has_any_metric = bool(temperature_fields) or cpu_load_percent is not None or free_bytes is not None or used_bytes is not None
        if not has_any_metric:
            continue

        samples_seen += 1
        oldest_sample_ts = sample_ts if oldest_sample_ts is None else min(oldest_sample_ts, sample_ts)
        newest_sample_ts = sample_ts if newest_sample_ts is None else max(newest_sample_ts, sample_ts)

        if mode is not None:
            latest_mode = mode
            latest_youtube_active = youtube_active

        status_timeline.append({
            'timestamp': round(sample_ts, 3),
            'mode': mode,
            'youtube_live_active': youtube_active,
        })

        for field_path, value in temperature_fields.items():
            temperature_points_by_field.setdefault(field_path, []).append({
                'timestamp': round(sample_ts, 3),
                'value': round(float(value), 2),
            })

        if cpu_load_percent is not None:
            cpu_load_points.append({
                'timestamp': round(sample_ts, 3),
                'value': round(float(cpu_load_percent), 2),
            })

        if free_bytes is not None:
            storage_free_points.append({
                'timestamp': round(sample_ts, 3),
                'value': round(float(free_bytes), 2),
            })
        if used_bytes is not None:
            storage_used_points.append({
                'timestamp': round(sample_ts, 3),
                'value': round(float(used_bytes), 2),
            })

    sort_priority = {
        'cpu_temperature': 0,
        'sensors.environment_temperature': 1,
    }

    series = []
    for field_path, points in sorted(
        temperature_points_by_field.items(),
        key=lambda item: (sort_priority.get(item[0], 99), _format_temperature_label(item[0]).lower()),
    ):
        points.sort(key=lambda point: point['timestamp'])
        series.append({
            'key': field_path,
            'label': _format_temperature_label(field_path),
            'points': points,
            'latest_value': points[-1]['value'] if points else None,
        })

    cpu_load_points.sort(key=lambda point: point['timestamp'])
    storage_free_points.sort(key=lambda point: point['timestamp'])
    storage_used_points.sort(key=lambda point: point['timestamp'])
    status_timeline.sort(key=lambda point: point['timestamp'])
    status_transitions = _build_status_transitions(status_timeline)

    mode_label = 'Unknown'
    if latest_mode == 'cam':
        mode_label = 'Cam'
    elif latest_mode == 'stream':
        mode_label = 'Stream'

    if latest_mode == 'stream':
        youtube_label = 'Active' if latest_youtube_active else 'Inactive'
    elif latest_mode == 'cam':
        youtube_label = 'N/A (Cam mode)'
    else:
        youtube_label = 'Unknown'

    return {
        'window_minutes': window_minutes,
        'window_start_timestamp': round(window_start_ts, 3),
        'window_end_timestamp': round(now_ts, 3),
        'oldest_sample_timestamp': round(oldest_sample_ts, 3) if oldest_sample_ts is not None else None,
        'newest_sample_timestamp': round(newest_sample_ts, 3) if newest_sample_ts is not None else None,
        'sample_interval_seconds_estimate': _estimate_sample_interval_seconds(sampled_timestamps),
        'sample_count': samples_seen,
        'status': {
            'mode': latest_mode,
            'mode_label': mode_label,
            'youtube_live_active': latest_youtube_active,
            'youtube_live_label': youtube_label,
        },
        'status_timeline': status_timeline,
        'status_transitions': status_transitions,
        'widgets': {
            'temperature': {
                'series': series,
            },
            'cpu_load': {
                'series': [
                    {
                        'key': 'cpu_load_percent',
                        'label': 'CPU Load',
                        'points': cpu_load_points,
                        'latest_value': cpu_load_points[-1]['value'] if cpu_load_points else None,
                    }
                ],
            },
            'storage': {
                'series': [
                    {
                        'key': 'storage_free_bytes',
                        'label': 'Free',
                        'points': storage_free_points,
                        'latest_value': storage_free_points[-1]['value'] if storage_free_points else None,
                    },
                    {
                        'key': 'storage_used_bytes',
                        'label': 'Used',
                        'points': storage_used_points,
                        'latest_value': storage_used_points[-1]['value'] if storage_used_points else None,
                    },
                ],
            },
        },
        'source': str(metrics_log_path),
        'source_exists': metrics_log_path.exists(),
        'source_files': [str(path) for path in source_paths],
        'generated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
    }


def _derive_fs_health_from_logs(max_signals: int = 40):
    """Derive filesystem risk signals from shared log files only (SMB-visible sources)."""
    critical_patterns = [
        re.compile(r"read-only file system", re.IGNORECASE),
        re.compile(r"remounting filesystem read-only", re.IGNORECASE),
        re.compile(r"\bEXT4-fs\b.*\berror\b", re.IGNORECASE),
        re.compile(r"\bI/O error\b", re.IGNORECASE),
        re.compile(r"\bInput/output error\b", re.IGNORECASE),
        re.compile(r"\bjournal\b.*\babort", re.IGNORECASE),
        re.compile(r"\bstructure needs cleaning\b", re.IGNORECASE),
        re.compile(r"\bmmc\d*\b.*\berror\b", re.IGNORECASE),
        re.compile(r"\bblk_update_request\b", re.IGNORECASE),
    ]
    warning_patterns = [
        re.compile(r"\bNo space left on device\b", re.IGNORECASE),
        re.compile(r"\bfilesystem\b.*\bcorrupt", re.IGNORECASE),
        re.compile(r"\bfsck\b", re.IGNORECASE),
        re.compile(r"\brollback\b", re.IGNORECASE),
        re.compile(r"\bpermission denied\b", re.IGNORECASE),
        re.compile(r"\bfailed to (write|save|persist)\b", re.IGNORECASE),
    ]

    # Skip structured OTA payload dumps that include release notes or metadata.
    # Those lines often contain words like "rollback" in a non-error context and
    # otherwise create noisy false positives in the health view.
    ignore_patterns = [
        re.compile(r"release_notes['\"]?\s*:", re.IGNORECASE),
        re.compile(r"Update available:\s*\{", re.IGNORECASE),
    ]

    signals = []
    scanned_files = []
    scanned_line_count = 0

    for source_path in FS_HEALTH_SOURCES:
        if not source_path.exists():
            continue

        lines = _tail_lines(source_path, max_lines=1200)
        if not lines:
            continue

        scanned_files.append(str(source_path))
        scanned_line_count += len(lines)

        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                continue

            if any(pattern.search(line) for pattern in ignore_patterns):
                continue

            severity = None
            for pattern in critical_patterns:
                if pattern.search(line):
                    severity = 'critical'
                    break

            if severity is None:
                for pattern in warning_patterns:
                    if pattern.search(line):
                        severity = 'warning'
                        break

            if severity is None:
                continue

            signals.append({
                'severity': severity,
                'source': source_path.name,
                'message': line[:400],
            })

    signals = signals[-max_signals:]
    critical_count = sum(1 for item in signals if item['severity'] == 'critical')
    warning_count = sum(1 for item in signals if item['severity'] == 'warning')

    if critical_count > 0:
        overall = 'critical'
        summary = 'Critical filesystem risk signals found in logs.'
    elif warning_count > 0:
        overall = 'warning'
        summary = 'Potential filesystem/disk risk signals found in logs.'
    elif scanned_files:
        overall = 'ok'
        summary = 'No filesystem risk patterns detected in scanned shared logs.'
    else:
        overall = 'unknown'
        summary = 'No shared logs were readable for filesystem health analysis.'

    return {
        'overall': overall,
        'summary': summary,
        'critical_count': critical_count,
        'warning_count': warning_count,
        'signal_count': len(signals),
        'signals': list(reversed(signals)),
        'scanned_files': scanned_files,
        'scanned_line_count': scanned_line_count,
        'generated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
    }

def _system_info():
    info = {
        'pi_model': None,
        'memory': None,
        'camera': hardware_config.get('CamChip') or None,
        'os': None,
        'kernel': platform.release() or None,
        'architecture': platform.machine() or None,
    }
    try:
        info['pi_model'] = DEVICE_MODEL_PATH.read_text(encoding='utf-8').strip('\x00 \t\r\n') or None
    except (OSError, UnicodeError) as exc:
        WEB_LOGGER.warning('Unable to read Raspberry Pi model: %s', exc)

    try:
        meminfo = MEMINFO_PATH.read_text(encoding='ascii')
        match = re.search(r'^MemTotal:\s+(\d+)\s+kB\s*$', meminfo, re.MULTILINE)
        if not match or int(match.group(1)) <= 0:
            raise ValueError('invalid or missing MemTotal')
        info['memory'] = f"{int(match.group(1)) / (1024 * 1024):.2f} GiB"
    except (OSError, UnicodeError, ValueError) as exc:
        WEB_LOGGER.warning('Unable to read total system memory: %s', exc)

    try:
        os_release = OS_RELEASE_PATH.read_text(encoding='utf-8')
        match = re.search(r'^PRETTY_NAME=(.*)$', os_release, re.MULTILINE)
        if not match:
            raise ValueError('missing PRETTY_NAME')
        value = shlex.split(match.group(1))
        if len(value) != 1 or not value[0]:
            raise ValueError('invalid PRETTY_NAME')
        info['os'] = value[0]
    except (OSError, UnicodeError, ValueError) as exc:
        WEB_LOGGER.warning('Unable to read operating system information: %s', exc)
    return info


@app.route("/", methods=["GET"])
def index():
    """Render the status, settings, and documentation tabs."""
    level = request.args.get('level', 'status')  # Default to status overview
    if level not in {'status', 'basic', 'advanced', 'homeassistant', 'metrics', 'docs'}:
        level = 'status'
    current_lang = _resolve_webgui_lang()
    i18n = _load_webgui_i18n(current_lang)
    hostname = socket.gethostname()
    manager = _new_settings_snapshot()
    
    # Display form
    ui_schema = manager.get_web_editable_schema()
    
    # Filter by level and group by section
    grouped_by_section = {}
    current_values = {}
    field_translations = i18n.get('fields', {})
    detected_sensors = temperature_sensors.discover_sensors() if level == 'advanced' else []
    
    for field, schema_info in ui_schema.items():
        schema_info = dict(schema_info)
        field_translation = field_translations.get(field, {})
        if isinstance(field_translation, dict):
            schema_info['name'] = field_translation.get('name', schema_info.get('name', field))
            schema_info['description'] = field_translation.get(
                'description', schema_info.get('description', '')
            )
            option_labels = field_translation.get('options', {})
            if isinstance(option_labels, dict):
                schema_info['option_labels'] = option_labels

        setting_level = schema_info.get('level', 'basic')  # Default to basic if not specified

        # Status view is an overview tab (no editable settings list)
        if level == 'status':
            continue

        # Only show settings for the current level
        if setting_level != level:
            continue

        if field in (temperature_sensors.INSIDE_SETTING, temperature_sensors.SECOND_SETTING):
            current = manager.get(field)
            options = ['']
            labels = {'': i18n.get('runtime', {}).get('sensor_unassigned', 'Not assigned')}
            if field == temperature_sensors.INSIDE_SETTING:
                options.append('auto')
                labels['auto'] = i18n.get('runtime', {}).get('sensor_auto', 'Automatic (one sensor)')
            options.extend(detected_sensors)
            if current not in options:
                options.append(current)
                labels[current] = f"{current} ({i18n.get('runtime', {}).get('sensor_missing', 'not detected')})"
            schema_info['options'] = options
            schema_info['option_labels'] = labels
            
        section = _get_display_section(field, schema_info)
        if section not in grouped_by_section:
            grouped_by_section[section] = []

        grouped_by_section[section].append((field, schema_info))
        current_values[field] = manager.get(field)

    ordered_schema = _order_grouped_sections(grouped_by_section)
    section_translations = i18n.get('sections', {})
    filtered_schema = {
        section_translations.get(section, section): fields
        for section, fields in ordered_schema.items()
    }
    
    response = make_response(render_template(
        "settings_form.html",
        grouped_schema=filtered_schema,
        current_values=current_values,
        current_level=level,
        current_lang=current_lang,
        language_options=[
            {'code': language, 'name': metadata['name']}
            for language, metadata in WEBGUI_LANGUAGES.items()
        ],
        webgui_locale=WEBGUI_LANGUAGES[current_lang].get('locale', current_lang),
        i18n=i18n,
        hostname=hostname,
        system_info=_system_info() if level == 'status' else None,
        second_temperature_name=manager.get('TemperatureSensors.second_name', '').strip(),
    ))

    if request.cookies.get('webgui_lang') != current_lang:
        response.set_cookie('webgui_lang', current_lang, max_age=31536000, samesite='Lax')

    return response

def convert_form_value(raw_value, schema_info):
    """Convert form string value to appropriate Python type."""
    setting_type = schema_info['type']
    
    if setting_type == 'int':
        value = int(raw_value)
    elif setting_type == 'float':
        value = float(raw_value)
    elif setting_type == 'bool':
        # Handle both string values (from forms) and boolean values (from AJAX)
        if isinstance(raw_value, bool):
            value = raw_value
        elif isinstance(raw_value, str):
            value = raw_value.lower() in ('true', '1', 'on', 'yes')
        else:
            # Convert other types to boolean
            value = bool(raw_value)
    elif setting_type == 'tuple':
        # Handle tuple input - expect comma-separated values
        if isinstance(raw_value, (list, tuple)):
            return list(raw_value)
        try:
            # Try to parse as JSON first
            import json
            value = json.loads(raw_value)
            if not isinstance(value, (list, tuple)):
                raise ValueError("Expected list/tuple")
        except:
            # Fall back to comma-separated parsing
            parts = [part.strip() for part in raw_value.split(',')]
            # Try to convert to numbers if possible
            converted_parts = []
            for part in parts:
                try:
                    if '.' in part:
                        converted_parts.append(float(part))
                    else:
                        converted_parts.append(int(part))
                except ValueError:
                    converted_parts.append(part)
            value = converted_parts
    elif setting_type == 'enum':
        # Handle JSON string values for array enums (like resolution)
        if isinstance(raw_value, str) and raw_value.startswith('['):
            try:
                value = json_module.loads(raw_value)
            except json_module.JSONDecodeError:
                value = raw_value
        else:
            value = raw_value
        # Validation happens in settings_manager
    elif setting_type == 'text' or setting_type == 'password':
        value = str(raw_value)
    else:
        value = raw_value
    
    return value


def _runtime_temperatures(status, now):
    timestamp = status.get('timestamp')
    if (isinstance(timestamp, bool) or not isinstance(timestamp, (int, float))
            or not 0 <= now - timestamp <= 180):
        return {
            'cpu_temperature': None,
            'ds18b20_temperature': None,
            'ds18b20_available': False,
            'second_temperature': None,
            'second_temperature_available': False,
            'temperature_timestamp': timestamp,
        }
    return {
        'cpu_temperature': status.get('cpu_temperature'),
        'ds18b20_temperature': status.get('ds18b20_temperature'),
        'ds18b20_available': status.get('ds18b20_available', False),
        'second_temperature': status.get('second_temperature'),
        'second_temperature_available': status.get('second_temperature_available', False),
        'temperature_timestamp': timestamp,
    }


@app.route("/api/stream/status")
def stream_status():
    """Get current streaming status"""
    try:
        # Check if streaming server is running
        port = settings_manager.get('Stream.port')
        hostname = socket.gethostname()
        
        # Try to connect to streaming server to check if it's running
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(1)
            result = sock.connect_ex(('localhost', port))
            sock.close()
            is_running = (result == 0)
        except:
            is_running = False
        
        # Get stream runtime details if streaming is running
        actual_fps = 0.0
        stream_clients = 0
        stream_capture_mode = 'stopped'
        stream_idling = False
        if is_running:
            try:
                import requests
                response = requests.get(f'http://localhost:{port}/api/info', timeout=2)
                if response.status_code == 200:
                    stream_info = response.json()
                    actual_fps = stream_info.get('actual_fps', 0.0)
                    stream_clients = int(stream_info.get('clients', 0) or 0)
                    stream_idling = stream_clients == 0
                    stream_capture_mode = 'idle' if stream_idling else 'active'
            except:
                # Fallback if streaming server API is not available
                actual_fps = 0.0
                stream_clients = 0
                stream_capture_mode = 'active'
                stream_idling = False
        
        # Read current temperature data from runtime status file
        temperature_data = {
            'cpu_temperature': None,
            'ds18b20_temperature': None,
            'ds18b20_available': False,
            'second_temperature': None,
            'second_temperature_available': False,
            'detected_temperature_sensors': temperature_sensors.discover_sensors(),
            'temperature_timestamp': None
        }
        awb_data = {
            'awb_mode': None,
            'awb_enable': None,
            'awb_mode_display': None,
        }
        youtube_data = None
        recorder_data = None
        
        try:
            runtime_status_file = "/tmp/cam_runtime_status.json"
            if os.path.exists(runtime_status_file):
                # Try multiple times in case file is being written
                for attempt in range(3):
                    try:
                        with open(runtime_status_file, 'r') as f:
                            status_data = json_module.load(f)
                            temperature_data.update(_runtime_temperatures(status_data, time.time()))
                            awb_data['awb_mode'] = status_data.get('awb_mode')
                            awb_data['awb_enable'] = status_data.get('awb_enable')
                            awb_data['awb_mode_display'] = status_data.get('awb_mode_display')
                            youtube_data = status_data.get('youtube')
                            recorder_data = status_data.get('recorder')
                        break  # Success, exit retry loop
                    except (json_module.JSONDecodeError, IOError) as e:
                        if attempt < 2:  # Retry on first two attempts
                            time.sleep(0.1)
                            continue
                        else:
                            # Give up after 3 attempts
                            pass
        except Exception as e:
            # Temperature data not available, keep None values
            pass

        # Read disk usage for image storage location
        disk_data = {
            'disk_total_bytes': None,
            'disk_free_bytes': None,
            'disk_path': None
        }

        cpu_load_data = {
            'cpu_load_percent': None,
            'cpu_load_1min': None,
            'cpu_cores': None,
        }

        try:
            disk_path = settings_manager.get('Cam.publishers.file.location')
            if not disk_path:
                disk_path = '/'

            # Use directory itself when possible; otherwise inspect parent directory
            usage_path = disk_path if os.path.isdir(disk_path) else os.path.dirname(disk_path) or '/'
            usage = shutil.disk_usage(usage_path)

            disk_data['disk_total_bytes'] = usage.total
            disk_data['disk_free_bytes'] = usage.free
            disk_data['disk_path'] = usage_path
        except Exception:
            # Disk data not available, keep None values
            pass

        try:
            cpu_count = os.cpu_count() or 1
            load_1min, _, _ = os.getloadavg()
            cpu_load_percent = (load_1min / cpu_count) * 100.0

            cpu_load_data['cpu_load_percent'] = round(cpu_load_percent, 1)
            cpu_load_data['cpu_load_1min'] = round(load_1min, 2)
            cpu_load_data['cpu_cores'] = cpu_count
        except Exception:
            # CPU load data not available, keep None values
            pass
        
        response_data = {
            'running': is_running,
            'port': port,
            'url': f"http://{hostname}.local:{port}",
            'resolution': settings_manager.get('Stream.resolution'),
            'framerate': settings_manager.get('Stream.framerate'),
            'actual_fps': actual_fps,
            'stream_clients': stream_clients,
            'stream_capture_mode': stream_capture_mode,
            'stream_idling': stream_idling,
            'youtube': youtube_data,
            'recorder': recorder_data,
        }
        
        # Add temperature data to response
        response_data.update(temperature_data)
        response_data.update(awb_data)
        response_data.update(disk_data)
        response_data.update(cpu_load_data)
        
        return jsonify(response_data)
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# Streaming control removed - now handled by Mode setting

@app.route("/api/settings", methods=["POST"])
def update_settings():
    """Update settings via AJAX - supports both single and bulk updates"""
    try:
        data = request.get_json()
        if not data:
            return jsonify({'error': 'No JSON data received'}), 400
        
        # Get editable schema for validation
        manager = _new_settings_snapshot()
        ui_schema = manager.get_web_editable_schema()
        updated_fields = []
        
        # Handle both formats: {field: value} or {field: field_name, value: field_value}
        if 'field' in data and 'value' in data:
            # Format: {field: "Mode", value: "Photo"}
            field = data.get('field')
            value = data.get('value')
            fields_to_update = {field: value}
        else:
            # Format: {Mode: "Photo", LogLevel: "DEBUG", ...}
            fields_to_update = data
        
        pending_bulk_changes = {}

        for field, value in fields_to_update.items():
            
            if field not in ui_schema:
                print(f"Warning: Field {field} not found or not editable, skipping")
                WEB_LOGGER.warning("Skipped non-editable setting field=%s", field)
                continue

            schema_info = ui_schema[field]
            
            # Convert value based on type
            converted_value = convert_form_value(value, schema_info)
            # Stage each setting in-memory; persist once after loop.
            manager.set(field, converted_value, save=False)

            WEB_LOGGER.info(
                "Setting changed via bulk endpoint field=%s value=%s",
                field,
                _format_setting_value_for_log(field, converted_value, schema_info),
            )
            
            pending_bulk_changes[field] = converted_value
            
            updated_fields.append({
                'field': field,
                'value': '<redacted>' if _is_sensitive_setting(field, schema_info) else converted_value
            })
        
        if updated_fields:
            _validate_temperature_settings(manager, pending_bulk_changes)
            manager.save_user_settings()
            try:
                track_setting_changes_bulk(pending_bulk_changes)
            except Exception:
                return _pending_tracking_failure()
            try:
                pending = get_pending_changes()
            except Exception:
                return _pending_tracking_failure(tracked=True)
        else:
            pending = get_pending_changes()

        return jsonify({
            'success': True, 
            'message': f'Updated {len(updated_fields)} setting(s)',
            'updated_fields': updated_fields,
            'pending_changes': pending
        })
        
    except TemperatureSettingsError as exc:
        return jsonify({'error': str(exc), 'error_key': exc.key}), 400
    except Exception:
        # Validation and persistence errors can contain submitted credentials.
        error_msg = "Error updating settings"
        WEB_LOGGER.warning("Settings bulk update failed")
        return jsonify({'error': error_msg}), 500


def _new_settings_snapshot():
    """Use the configured files without disturbing the singleton's staged writes."""
    return SettingsManager(schema_file=settings_manager.schema_file,
                           user_file=settings_manager.user_file)


class TemperatureSettingsError(ValueError):
    def __init__(self, message, key):
        super().__init__(message)
        self.key = key


def _validate_temperature_settings(manager, changes):
    fields = {temperature_sensors.INSIDE_SETTING, temperature_sensors.SECOND_SETTING}
    if not fields.intersection(changes):
        return
    inside = changes.get(temperature_sensors.INSIDE_SETTING, manager.get(temperature_sensors.INSIDE_SETTING))
    second = changes.get(temperature_sensors.SECOND_SETTING, manager.get(temperature_sensors.SECOND_SETTING))
    if (not isinstance(inside, str) or not isinstance(second, str)
            or (inside not in ('', 'auto') and not temperature_sensors.SENSOR_ID.fullmatch(inside))
            or (second and not temperature_sensors.SENSOR_ID.fullmatch(second))):
        raise TemperatureSettingsError("Invalid temperature sensor ID", "runtime.sensor_invalid")
    if inside not in ('', 'auto') and inside == second:
        raise TemperatureSettingsError("Temperature sensor roles must have distinct IDs", "runtime.sensor_duplicate")


@app.route("/api/settings/current", methods=["GET"])
def get_current_settings():
    """Return a fresh persisted snapshot of non-sensitive web settings."""
    try:
        manager = _new_settings_snapshot()
        values = {
            field: manager.get(field)
            for field, info in manager.get_web_editable_schema().items()
            if not _is_sensitive_setting(field, info)
        }
        response = jsonify({'values': values})
    except Exception:
        WEB_LOGGER.warning("Unable to read current settings")
        response = jsonify({'error': 'Unable to read current settings'})
        response.status_code = 500
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.route("/api/settings/update", methods=["POST"])
def update_setting():
    """Save one field, optionally comparing against a non-sensitive snapshot."""
    try:
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not data:
            return jsonify({'error': 'No JSON data received'}), 400
            
        field = data.get('field')
        value = data.get('value')
        
        if not isinstance(field, str) or not field:
            return jsonify({'error': 'Field name required'}), 400
        
        # Get schema info for validation
        manager = _new_settings_snapshot()
        ui_schema = manager.get_web_editable_schema()
        if field not in ui_schema:
            return jsonify({'error': f'Field {field} not found or not editable'}), 400
        
        schema_info = ui_schema[field]
        if 'expected' in data and _is_sensitive_setting(field, schema_info):
            return jsonify({'error': 'Conditional updates are not supported for sensitive settings'}), 400
        
        # Convert value based on type
        converted_value = convert_form_value(value, schema_info)
        _validate_temperature_settings(manager, {field: converted_value})
        
        if 'expected' in data:
            expected = convert_form_value(data['expected'], schema_info)
            if not manager.update_if_current(field, converted_value, expected):
                response = jsonify({'error': 'Setting changed since it was read',
                                    'current': manager.get(field)})
                response.headers['Cache-Control'] = 'no-store'
                return response, 409
        else:
            manager.set(field, converted_value, save=True)

        WEB_LOGGER.info(
            "Setting changed via single endpoint field=%s value=%s",
            field,
            _format_setting_value_for_log(field, converted_value, schema_info),
        )
        
        # Track this change for restart notification
        try:
            track_setting_change(field, converted_value)
        except Exception:
            return _pending_tracking_failure()
        try:
            pending = get_pending_changes()
        except Exception:
            return _pending_tracking_failure(tracked=True)
        
        return jsonify({
            'success': True, 
            'message': f'Setting {field} updated',
            'field': field,
            'value': '<redacted>' if _is_sensitive_setting(field, schema_info) else converted_value,
            'pending_changes': pending
        })
    except TemperatureSettingsError as exc:
        return jsonify({'error': str(exc), 'error_key': exc.key}), 400
    except Exception:
        # Exception messages may embed the submitted value.
        error_msg = 'Error updating setting'
        WEB_LOGGER.warning("Single setting update failed")
        return jsonify({'error': error_msg}), 500


@app.route("/api/mqtt/credentials", methods=["POST"])
def update_mqtt_credentials():
    """Store or clear the MQTT password without returning it to the browser."""
    data = request.get_json(silent=True) or {}
    if data.get("clear") is True:
        try:
            TelemetryMQTT.save_credentials("", "")
            return jsonify({"success": True, "configured": False})
        except Exception:
            WEB_LOGGER.warning("Unable to clear MQTT credentials")
            return jsonify({"success": False, "error": "Unable to update MQTT credentials"}), 500

    password = data.get("password")
    if not isinstance(password, str):
        return jsonify({"success": False, "error": "Password must be text"}), 400
    if not password:
        return jsonify({"success": True, "configured": bool(TelemetryMQTT.load_credentials().get("password"))})
    try:
        TelemetryMQTT.save_credentials("", password)
        return jsonify({"success": True, "configured": True})
    except Exception:
        WEB_LOGGER.warning("Unable to save MQTT credentials")
        return jsonify({"success": False, "error": "Unable to update MQTT credentials"}), 500


@app.route("/api/mqtt/discovery", methods=["POST"])
def publish_mqtt_discovery():
    """Publish retained Home Assistant discovery configs using a short-lived client."""
    try:
        settings_manager.load_user_settings()
        config = TelemetryMQTT.config_from_settings(settings_manager, hardware_config=hardware_config)
        published = TelemetryMQTT.publish_discovery_once(config, timeout=10.0)
        if not published:
            return jsonify({"success": False, "message": "Could not reach the MQTT broker or discovery publish timed out."}), 502
        return jsonify({"success": True, "message": "Home Assistant discovery configuration published."})
    except (TypeError, ValueError):
        return jsonify({"success": False, "message": "Check the MQTT host, port, device ID, topic, and discovery prefix."}), 400
    except Exception:
        WEB_LOGGER.warning("MQTT discovery action failed")
        return jsonify({"success": False, "message": "MQTT discovery could not be published."}), 500


def load_pending_changes():
    """Load shared pending changes without exposing their raw values."""
    return change_tracker.load_pending()

def track_setting_change(field, value):
    """Track a setting change for restart notification"""
    track_setting_changes_bulk({field: value})


def track_setting_changes_bulk(changes: dict):
    """Track multiple setting changes with one atomic write."""
    change_tracker.track_changes(_redact_setting_values(changes))


def _pending_tracking_failure(tracked=False):
    """Acknowledge persistence without claiming restart tracking succeeded."""
    WEB_LOGGER.warning('Settings persisted but pending change tracking or reading failed')
    response = jsonify({'success': False, 'saved': True, 'pending_tracked': tracked,
                        'error': 'Settings were saved, but restart tracking could not be confirmed. '
                                 'Check the web service and restart the camera service manually.'})
    response.headers['Cache-Control'] = 'no-store'
    return response, 500


def _redact_setting_values(changes):
    """Protect legacy pending entries as well as current schema password fields."""
    schema = settings_manager.get_ui_schema()
    return {field: ('<redacted>' if field not in schema or
                    _is_sensitive_setting(field, schema[field]) else value)
            for field, value in changes.items()}

def get_pending_changes():
    """Get list of pending changes"""
    pending_changes = load_pending_changes()
    return {
        'count': len(pending_changes),
        'changes': _redact_setting_values({k: v['value'] for k, v in pending_changes.items()})
    }

def clear_pending_changes():
    """Clear shared tracking; callers must report failures explicitly."""
    change_tracker.clear_pending()


@app.route("/api/settings/pending")
def get_pending_settings():
    """Report tracked changes and whether a restart request is still queued."""
    try:
        pending = get_pending_changes()
        pending['restart_requested'] = _is_restart_request_pending()
        response = jsonify(pending)
    except Exception:
        WEB_LOGGER.warning('Unable to read pending settings')
        response = jsonify({'error': 'Unable to read pending settings'})
        response.status_code = 500
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.route("/api/service/apply-and-restart", methods=["POST"])
def apply_and_restart():
    """Request a restart for a snapshot of persisted setting changes."""
    action_name = 'apply-and-restart'
    started_at = time.perf_counter()
    outcome = 'error'
    try:
        with _service_action_lock_context('apply-and-restart', timeout_seconds=2.0):
            snapshot = load_pending_changes()
            changes = {'count': len(snapshot),
                       'changes': _redact_setting_values({field: entry['value'] for field, entry in snapshot.items()})}

            if changes['count'] == 0:
                if _is_restart_request_pending():
                    outcome = 'coalesced'
                    return jsonify({
                        'success': True,
                        'message': 'Restart already requested and pending',
                        'action': 'restart',
                        'restart_requested': True,
                        'coalesced': True,
                        'changes_requested': {}
                    })
                outcome = 'success'
                return jsonify({
                    'success': True,
                    'message': 'No pending changes to request a restart for',
                    'action': 'none',
                    'restart_requested': False,
                })

            coalesced = change_tracker.request_restart(snapshot)

            if coalesced:
                outcome = 'coalesced'
                return jsonify({
                    'success': True,
                    'message': 'Restart already requested and pending',
                    'action': 'restart',
                    'restart_requested': True,
                    'coalesced': True,
                    'changes_requested': changes['changes']
                })

            restart_message = f'Restart requested for {changes["count"]} changed setting(s)'

            outcome = 'success'
            return jsonify({
                'success': True,
                'message': restart_message,
                'action': 'restart',
                'restart_requested': True,
                'changes_requested': changes['changes']
            })
    except TimeoutError:
        outcome = 'busy'
        return jsonify({'error': 'Another service action is already in progress'}), 409
    except Exception:
        outcome = 'error'
        WEB_LOGGER.warning('Unable to request settings restart')
        return jsonify({'error': 'Unable to request settings restart'}), 500
    finally:
        _record_service_action_metric(
            action_name,
            outcome,
            (time.perf_counter() - started_at) * 1000.0,
        )


@app.route("/api/service/reboot-device", methods=["POST"])
def reboot_device():
    """Reboot the camera device after sending the response."""
    action_name = 'reboot-device'
    started_at = time.perf_counter()
    outcome = 'error'
    try:
        with _service_action_lock_context('reboot-device', timeout_seconds=2.0):
            _schedule_privileged_command(['sudo', '/bin/systemctl', 'reboot'])
            outcome = 'success'
            return jsonify({
                'success': True,
                'message': 'Reboot requested. The camera device will restart shortly.',
                'action': 'reboot'
            })
    except TimeoutError:
        outcome = 'busy'
        return jsonify({'error': 'Another service action is already in progress'}), 409
    except Exception as e:
        outcome = 'error'
        return jsonify({'error': str(e)}), 500
    finally:
        _record_service_action_metric(
            action_name,
            outcome,
            (time.perf_counter() - started_at) * 1000.0,
        )


@app.route("/api/service/shutdown-device", methods=["POST"])
def shutdown_device():
    """Power off the camera device after sending the response."""
    action_name = 'shutdown-device'
    started_at = time.perf_counter()
    outcome = 'error'
    try:
        with _service_action_lock_context('shutdown-device', timeout_seconds=2.0):
            _schedule_privileged_command(['sudo', '/bin/systemctl', 'poweroff'])
            outcome = 'success'
            return jsonify({
                'success': True,
                'message': 'Shutdown requested. After the camera powers off, unplug it and plug it back in to start it again.',
                'action': 'shutdown'
            })
    except TimeoutError:
        outcome = 'busy'
        return jsonify({'error': 'Another service action is already in progress'}), 409
    except Exception as e:
        outcome = 'error'
        return jsonify({'error': str(e)}), 500
    finally:
        _record_service_action_metric(
            action_name,
            outcome,
            (time.perf_counter() - started_at) * 1000.0,
        )


@app.route("/api/service/camera-service-state", methods=["GET"])
def camera_service_state():
    """Return the current state of the main camera service only."""
    try:
        active = _is_camera_service_active()
        return jsonify({
            'success': True,
            'service': 'camcontroller.service',
            'active': active,
            'paused': not active,
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route("/api/service/camera-service-toggle", methods=["POST"])
def camera_service_toggle():
    """Pause/resume only the main camera service (camcontroller.service)."""
    action_name = 'camera-service-toggle'
    started_at = time.perf_counter()
    outcome = 'error'
    try:
        payload = request.get_json(silent=True) or {}
        action = str(payload.get('action', '')).strip().lower()

        if action not in {'pause', 'play'}:
            return jsonify({'error': 'Invalid action. Use pause or play.'}), 400

        systemctl_action = 'stop' if action == 'pause' else 'start'
        desired_active = action == 'play'

        with _service_action_lock_context(f'camera-service-toggle:{action}', timeout_seconds=2.0):
            ok, stderr_text = _run_systemctl_for_camera(systemctl_action)
            if not ok:
                error_message = (
                    stderr_text
                    or 'systemctl command failed. Ensure sudo permissions allow this action.'
                )
                WEB_LOGGER.warning(
                    'Camera service toggle failed action=%s error=%s',
                    action,
                    error_message,
                )
                return jsonify({'error': error_message}), 500

            # Let systemd settle briefly, then verify actual state.
            time.sleep(1.0)
            actual_active = _is_camera_service_active()

            if actual_active != desired_active:
                mismatch_message = (
                    f'Camera service did not reach requested state ({action}). '
                    f'Current active={actual_active}. Another watchdog/service may be forcing it back.'
                )
                WEB_LOGGER.warning(mismatch_message)
                return jsonify({'error': mismatch_message, 'active': actual_active}), 409

            if action == 'pause':
                message = 'Camera service stopped.'
            else:
                message = 'Camera service started.'

        outcome = 'success'
        return jsonify({
            'success': True,
            'service': 'camcontroller.service',
            'requested_action': action,
            'target_active': desired_active,
            'active': actual_active,
            'message': message,
        })
    except TimeoutError:
        outcome = 'busy'
        return jsonify({'error': 'Another service action is already in progress'}), 409
    except Exception as e:
        outcome = 'error'
        return jsonify({'error': str(e)}), 500
    finally:
        _record_service_action_metric(
            action_name,
            outcome,
            (time.perf_counter() - started_at) * 1000.0,
        )


@app.route('/api/service/action-metrics', methods=['GET'])
def get_service_action_metrics():
    """Return lightweight service action outcome/latency metrics."""
    try:
        return jsonify({
            'success': True,
            'metrics': _get_service_action_metrics_snapshot(),
            'timestamp': time.time(),
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/service/action-metrics/reset', methods=['POST'])
def reset_service_action_metrics():
    """Reset service action telemetry counters for controlled validation runs."""
    try:
        with _service_action_lock_context('action-metrics-reset', timeout_seconds=2.0):
            _reset_service_action_metrics()
            return jsonify({
                'success': True,
                'message': 'Service action metrics reset',
            })
    except TimeoutError:
        return jsonify({'error': 'Another service action is already in progress'}), 409
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route("/api/tools/wb-calibrate", methods=["POST"])
def calibrate_white_balance():
    """Calibrate manual WB gains using a white reference and restart service if needed."""
    action_name = 'wb-calibrate'
    started_at = time.perf_counter()
    outcome = 'error'
    service_was_active = False
    service_stopped_for_calibration = False
    service_restarted = False

    try:
        with _service_action_lock_context('wb-calibrate', timeout_seconds=2.0):
            settings_manager.load_user_settings()
            service_was_active = _is_camera_service_active()

            if service_was_active:
                stop_ok, stop_err = _run_systemctl_for_camera('stop', timeout_seconds=30)
                if not stop_ok:
                    stop_message = stop_err or 'Failed to stop camera service before calibration.'
                    return jsonify({'error': stop_message}), 500

                time.sleep(1.0)
                if _is_camera_service_active():
                    return jsonify({'error': 'Camera service is still running and blocks calibration.'}), 409

                service_stopped_for_calibration = True

            calibration = _capture_white_balance_gains_from_reference()

            red_gain = calibration['red_gain']
            blue_gain = calibration['blue_gain']

            settings_manager.set('Cam.white_balance_red_gain', red_gain, save=True)
            settings_manager.set('Cam.white_balance_blue_gain', blue_gain, save=True)
            settings_manager.set('Cam.awb_enable', False, save=True)
            settings_manager.set('Cam.white_balance_mode', 'auto', save=True)

            WEB_LOGGER.info(
                'WB calibration completed red_gain=%s blue_gain=%s samples=%s luma=%s',
                red_gain,
                blue_gain,
                calibration.get('sample_count'),
                calibration.get('avg_luma'),
            )

            if service_was_active:
                start_ok, start_err = _run_systemctl_for_camera('start', timeout_seconds=30)
                if not start_ok:
                    start_message = start_err or 'Failed to restart camera service after calibration.'
                    raise RuntimeError(start_message)

                time.sleep(1.0)
                if not _is_camera_service_active():
                    raise RuntimeError('Camera service restart did not reach active state after calibration.')

                service_restarted = True

            clear_pending_changes()

            restart_text = 'Camera service restarted and resumed previous mode.' if service_restarted else 'Camera service was not running, so no restart was needed.'

            outcome = 'success'
            return jsonify({
                'success': True,
                'message': f'White balance calibrated. {restart_text}',
                'white_balance_red_gain': red_gain,
                'white_balance_blue_gain': blue_gain,
                'awb_enable': False,
                'service_was_active': service_was_active,
                'service_restarted': service_restarted,
                'calibration': calibration,
            })
    except TimeoutError:
        outcome = 'busy'
        return jsonify({'error': 'Another service action is already in progress'}), 409
    except Exception as exc:
        outcome = 'error'
        recovery_started = False
        recovery_error = None

        if service_was_active and service_stopped_for_calibration and not service_restarted:
            recovery_started, recovery_error = _run_systemctl_for_camera('start', timeout_seconds=30)
            if recovery_started:
                time.sleep(1.0)

        error_message = str(exc)
        if recovery_started:
            error_message = f'{error_message} Camera service was restarted as recovery.'
        elif recovery_error:
            error_message = f'{error_message} Recovery start failed: {recovery_error}'

        WEB_LOGGER.exception('WB calibration failed')
        return jsonify({
            'error': error_message,
            'service_recovered': recovery_started,
        }), 500
    finally:
        _record_service_action_metric(
            action_name,
            outcome,
            (time.perf_counter() - started_at) * 1000.0,
        )


@app.route("/api/tools/fs-health", methods=["GET"])
def get_fs_health_signals():
    """Return derived filesystem/disk health signals from shared log files."""
    try:
        payload = _derive_fs_health_from_logs()
        return jsonify(payload)
    except Exception as exc:
        WEB_LOGGER.exception("Filesystem health signal analysis failed")
        return jsonify({'error': f'Failed to analyze filesystem health: {exc}'}), 500


@app.route("/api/metrics/temperature-history", methods=["GET"])
def get_temperature_history():
    """Return dashboard metrics history from the last 24 hours."""
    try:
        payload = _load_metrics_dashboard_history(window_minutes=24 * 60)
        name = _new_settings_snapshot().get('TemperatureSensors.second_name', '').strip()
        if not name:
            i18n = _load_webgui_i18n(_resolve_webgui_lang())
            name = i18n.get('runtime', {}).get('second_temperature', 'Hive temperature')
        for series in payload['widgets']['temperature']['series']:
            if series['key'] == 'sensors.second_temperature':
                series['label'] = name
        return jsonify(payload)
    except Exception as exc:
        WEB_LOGGER.exception("Temperature history metrics request failed")
        return jsonify({'error': f'Failed to load temperature history: {exc}'}), 500


@app.route("/api/settings/debug", methods=["GET"])
def settings_debug():
    """Debug endpoint to check current settings state"""
    try:
        debug_info = {
            'current_mode': settings_manager.get('Mode'),
            'status': 'OK'
        }
        
        try:
            # Try to get more detailed info
            settings_dict = dict(settings_manager.get_dict())
            debug_info.update({
                'all_settings_count': len(settings_dict),
                'mode_related': {k: v for k, v in settings_dict.items() if 'mode' in k.lower()}
            })
        except Exception as e:
            debug_info['settings_dict_error'] = str(e)
        
        try:
            # Try to get file info
            import os
            script_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            user_file = os.path.join(script_dir, "Settings", "user_settings.json")
            
            debug_info.update({
                'user_settings_file': user_file,
                'user_file_exists': os.path.exists(user_file)
            })
            
            if os.path.exists(user_file):
                debug_info['user_file_writable'] = os.access(user_file, os.W_OK)
                debug_info['user_file_size'] = os.path.getsize(user_file)
            
        except Exception as e:
            debug_info['file_info_error'] = str(e)
        
        return jsonify(debug_info)
        
    except Exception as e:
        return jsonify({
            'error': str(e),
            'status': 'ERROR'
        }), 500


@app.route("/api/test")
def test_endpoint():
    """Simple test endpoint to verify Flask is working"""
    return jsonify({
        'status': 'OK',
        'message': 'Flask server is responding',
        'current_mode': settings_manager.get('Mode')
    })


# Update Management Endpoints
@app.route("/api/updates/status")
def get_update_status():
    """Get current update status information"""
    try:
        # Reload settings from disk to avoid stale per-worker caches under Gunicorn
        settings_manager.load_user_settings()

        # Get version info from VERSION file
        version_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'VERSION')
        current_version = "Unknown"
        if os.path.exists(version_file):
            with open(version_file, 'r') as f:
                current_version = f.read().strip()
        else:
            # Fallback to OTA runtime state if VERSION file is temporarily missing
            current_version = settings_manager.get('OTA.current_version', 'Unknown')
        
        update_info = {
            'current_version': current_version,
            'available_version': settings_manager.get('OTA.available_version', ''),
            'last_check': settings_manager.get('OTA.last_check', 'Never'),
            'update_status': settings_manager.get('OTA.update_status', 'idle'),
            'auto_apply': settings_manager.get('OTA.auto_apply'),
            'notify_available': settings_manager.get('OTA.notify_available', True),
            'changelog': settings_manager.get('OTA.changelog', ''),
            'has_update': False,
        }
        
        # Check if update is available
        if (update_info['available_version'] and 
            update_info['available_version'] != current_version and
            update_info['available_version'] != ''):
            update_info['has_update'] = True

        normalized_update_info = _normalize_update_status(update_info)
        if normalized_update_info != update_info:
            WEB_LOGGER.info(
                "OTA status normalized message=%s old_status=%s new_status=%s current=%s available=%s",
                normalized_update_info.get('status_message', ''),
                update_info.get('update_status', ''),
                normalized_update_info.get('update_status', ''),
                update_info.get('current_version', ''),
                update_info.get('available_version', ''),
            )
            if normalized_update_info.get('update_status') != update_info.get('update_status'):
                _set_runtime_setting('OTA.update_status', normalized_update_info.get('update_status', 'idle'))
            if normalized_update_info.get('available_version') != update_info.get('available_version'):
                _set_runtime_setting('OTA.available_version', normalized_update_info.get('available_version', ''))
            if not normalized_update_info.get('available_version') and settings_manager.get('OTA.changelog', ''):
                _set_runtime_setting('OTA.changelog', '')
            update_info = normalized_update_info
            
        response = jsonify(update_info)
        response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Expires'] = '0'
        return response
        
    except Exception as e:
        return jsonify({'error': f'Failed to get update status: {str(e)}'}), 500


@app.route("/api/updates/check", methods=["POST"])
def check_for_updates():
    """Manually trigger update check - performs check directly for immediate feedback."""
    try:
        # Reload settings from disk to ensure this worker has fresh values
        settings_manager.load_user_settings()

        _ensure_ota_command_dir()
        _ensure_ota_command_dir_writable()
        _set_runtime_setting('OTA.update_status', 'checking')
        now = time.strftime('%Y-%m-%d %H:%M:%S')
        _set_runtime_setting('OTA.last_check', now)

        # Read config
        server_url = settings_manager.get('OTA.server_url', '')
        api_key    = settings_manager.get('OTA.api_key', '')
        enabled    = settings_manager.get('OtaEnable', False)

        if not enabled:
            _set_runtime_setting('OTA.update_status', 'idle')
            return jsonify({'success': False, 'message': 'OTA updates are disabled', 'status': 'idle'})

        if not server_url:
            _set_runtime_setting('OTA.update_status', 'error')
            return jsonify({'error': 'OTA server URL not configured'}), 400

        # Get CPU serial for device identification
        cpu_id = 'unknown'
        try:
            with open('/proc/cpuinfo') as f:
                for line in f:
                    if line.startswith('Serial'):
                        cpu_id = line.split(':')[1].strip()
                        break
        except Exception:
            pass

        # Read current version from VERSION file
        version_file = Path(__file__).parent.parent / 'VERSION'
        current_version = version_file.read_text().strip() if version_file.exists() else '0.0.0'

        # Perform the HTTP check directly
        import requests as _requests
        check_url = f"{server_url.rstrip('/')}/api/ota/check"
        resp = _requests.get(check_url, params={
            'cpu_id': cpu_id,
            'current_version': current_version,
            'api_key': api_key,
        }, timeout=15)
        resp.raise_for_status()
        data = resp.json()

        if data.get('update_available'):
            new_ver = data.get('version', '')
            changelog = data.get('release_notes', '') or ''
            _set_runtime_setting('OTA.available_version', new_ver)
            _set_runtime_setting('OTA.changelog', changelog)
            _set_runtime_setting('OTA.update_status', 'available')
            # Also drop trigger file so daemon can pick it up if running
            _ensure_ota_command_dir_writable()
            (OTA_COMMAND_DIR / 'ota_check_trigger').write_text(f"manual check at {time.time()}")
            return jsonify({
                'success': True,
                'message': f'Update available: v{new_ver}',
                'status': 'update_available',
                'available_version': new_ver,
                'current_version': current_version,
                'last_check': now,
            })
        else:
            _set_runtime_setting('OTA.changelog', '')
            _set_runtime_setting('OTA.update_status', 'idle')
            return jsonify({
                'success': True,
                'message': 'Already up to date',
                'status': 'up_to_date',
                'current_version': current_version,
                'last_check': now,
            })

    except Exception as e:
        _set_runtime_setting('OTA.update_status', 'error')
        return jsonify({'error': f'Update check failed: {str(e)}'}), 500


@app.route("/api/updates/apply", methods=["POST"])
def apply_update():
    """User-triggered update application with backup"""
    try:
        # Reload settings from disk to avoid stale reads across Gunicorn workers
        settings_manager.load_user_settings()

        _ensure_ota_command_dir()
        _ensure_ota_command_dir_writable()

        # Check if update is available
        # Use VERSION file as source-of-truth (same as /api/updates/status)
        version_file = Path(__file__).parent.parent / 'VERSION'
        current_version = version_file.read_text().strip() if version_file.exists() else settings_manager.get('OTA.current_version', '')
        _set_runtime_setting('OTA.current_version', current_version)
        available_version = settings_manager.get('OTA.available_version', '')
        
        if not available_version or available_version == current_version:
            return jsonify({'error': f'No update available to apply (current={current_version}, available={available_version})'}), 400
        
        # Update status to applying
        _set_runtime_setting('OTA.update_status', 'applying')
        
        # Create update apply trigger file
        apply_file_path = OTA_COMMAND_DIR / "ota_apply_trigger"
        with open(apply_file_path, 'w', encoding='utf-8') as f:
            f.write(f"manual update apply requested at {time.time()}\n")
            f.write(f"from_version: {current_version}\n")
            f.write(f"to_version: {available_version}\n")
        
        return jsonify({
            'success': True,
            'message': f'Update application initiated (v{current_version} → v{available_version})',
            'backup_id': None,
            'status': 'applying'
        })
        
    except Exception as e:
        _set_runtime_setting('OTA.update_status', 'error')
        _set_runtime_setting('OTA.available_version', '')
        _set_runtime_setting('OTA.changelog', '')
        return jsonify({'error': f'Failed to apply update: {str(e)}'}), 500


@app.route("/api/updates/changelog")
def get_changelog():
    """Get changelog for available update"""
    try:
        # Prefer changelog stored in runtime OTA state from the last successful check
        changelog = settings_manager.get('OTA.changelog', '')

        # Backward-compatible fallback to the shared changelog file if present
        if not changelog:
            changelog_file = OTA_CHANGELOG_FILE
            if changelog_file.exists():
                with open(changelog_file, 'r', encoding='utf-8') as f:
                    changelog = f.read()

        if not changelog:
            changelog = "No changelog available"
        
        return jsonify({
            'changelog': changelog,
            'available_version': settings_manager.get('OTA.available_version', ''),
            'current_version': settings_manager.get('OTA.current_version', '')
        })
        
    except Exception as e:
        return jsonify({'error': f'Failed to get changelog: {str(e)}'}), 500


@app.route("/api/updates/backup", methods=["POST"])
def create_backup():
    """Create backup of current installation"""
    try:
        backup_id = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        install_path = settings_manager.get('OTA.install_path', '/home/pi/PyRpiCamController')
        backup_dir = OTA_WEB_BACKUP_DIR / f"backup_{backup_id}"
        
        # Create backup directory
        backup_dir.mkdir(parents=True, exist_ok=True)
        
        # Create backup info file
        backup_info_file = backup_dir / 'backup_info.json'
        backup_info = {
            'backup_id': backup_id,
            'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
            'version': settings_manager.get('OTA.current_version', ''),
            'install_path': install_path,
            'settings_backup': True,
            'code_backup': False  # We'll implement this if needed
        }
        
        # Backup settings
        settings_backup_dir = backup_dir / 'settings'
        settings_backup_dir.mkdir(parents=True, exist_ok=True)
        
        # Copy settings files
        import shutil
        settings_dir = os.path.join(install_path, 'Settings')
        if os.path.exists(settings_dir):
            shutil.copytree(settings_dir, settings_backup_dir / 'Settings')
        
        # Save backup info
        with open(backup_info_file, 'w', encoding='utf-8') as f:
            json_module.dump(backup_info, f, indent=2)
        
        return backup_info
        
    except Exception as e:
        raise Exception(f'Backup creation failed: {str(e)}')


# Allowed documentation files exposed through the Docs tab
_DOCS_ALLOWLIST = {
    'user_guide':      ('USER_GUIDE.md',      'User Guide'),
    'release_notes':   ('RELEASE_NOTES.md',   'Release Notes'),
}

_DOC_ASSET_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.gif', '.svg', '.webp'}

@app.route("/api/docs/<doc_id>")
def get_doc(doc_id):
    """Serve a whitelisted Markdown documentation file as plain text.

    Relative asset paths (e.g. _doc/foo.png) are rewritten to the
    /api/doc-assets/ endpoint so images render correctly in the browser.
    """
    entry = _DOCS_ALLOWLIST.get(doc_id)
    if not entry:
        return jsonify({'error': 'Document not found'}), 404
    filename, title = entry
    doc_path = Path(__file__).parent.parent / filename
    if not doc_path.exists():
        return jsonify({'error': f'{filename} not found on device'}), 404
    import re as _re
    content = doc_path.read_text(encoding='utf-8')
    # Rewrite relative _doc/ image references so they resolve via the asset route
    content = _re.sub(r'(?<=[("\'])_doc/', '/api/doc-assets/', content)
    response = app.response_class(response=content, mimetype='text/plain; charset=utf-8')
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.route("/api/doc-assets/<path:filename>")
def get_doc_asset(filename):
    """Serve image assets from the _doc/ directory (images only, no traversal)."""
    asset_dir = Path(__file__).parent.parent / '_doc'
    # Block path traversal
    try:
        target = (asset_dir / filename).resolve()
        target.relative_to(asset_dir.resolve())
    except ValueError:
        return jsonify({'error': 'Access denied'}), 403
    if target.suffix.lower() not in _DOC_ASSET_EXTENSIONS:
        return jsonify({'error': 'File type not allowed'}), 403
    if not target.exists():
        return jsonify({'error': 'Asset not found'}), 404
    from flask import send_file as _send_file
    return _send_file(target)


@app.route("/stream")
def stream_redirect():
    """Redirect to streaming server"""
    port = settings_manager.get('Stream.port')
    hostname = socket.gethostname()
    return redirect(f"http://{hostname}.local:{port}")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=80, debug=True)