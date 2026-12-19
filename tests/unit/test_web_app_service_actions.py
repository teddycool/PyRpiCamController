import json
import fcntl
import threading
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import os
import sys

import pytest

project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(project_root, 'WebGui'))

import web_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    pending_file = tmp_path / "pending.json"
    pending_lock_file = tmp_path / "pending.lock"
    restart_file = tmp_path / "restart.txt"
    restart_lock_file = tmp_path / "restart.lock"
    lock_file = tmp_path / "service.lock"
    metrics_file = tmp_path / "action_metrics.json"
    metrics_lock_file = tmp_path / "action_metrics.lock"

    monkeypatch.setattr(web_app, "PENDING_CHANGES_FILE", str(pending_file))
    monkeypatch.setattr(web_app, "PENDING_CHANGES_LOCK_FILE", str(pending_lock_file))
    monkeypatch.setattr(web_app, "RESTART_REQUEST_FILE", str(restart_file))
    monkeypatch.setattr(web_app, "RESTART_REQUEST_LOCK_FILE", str(restart_lock_file))
    monkeypatch.setattr(web_app, "SERVICE_ACTION_LOCK_FILE", str(lock_file))
    monkeypatch.setattr(web_app, "SERVICE_ACTION_METRICS_FILE", str(metrics_file))
    monkeypatch.setattr(web_app, "SERVICE_ACTION_METRICS_LOCK_FILE", str(metrics_lock_file))
    monkeypatch.setattr(web_app, "SERVICE_ACTION_METRICS", {})
    monkeypatch.setattr(web_app.settings_manager, "load_user_settings", lambda: None)

    with web_app.app.test_client() as test_client:
        yield test_client, pending_file, restart_file


def _write_pending_changes(path, payload):
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_apply_and_restart_coalesces_when_restart_already_pending(client):
    test_client, pending_file, restart_file = client
    _write_pending_changes(pending_file, {"Mode": {"value": "Stream", "timestamp": 1.0}})
    restart_file.write_text("restart_service\n", encoding="utf-8")

    response = test_client.post("/api/service/apply-and-restart", json={})
    body = response.get_json()

    assert response.status_code == 200
    assert body["success"] is True
    assert body["action"] == "restart"
    assert body["coalesced"] is True
    assert body["changes_applied"] == {"Mode": "Stream"}
    assert not pending_file.exists()

    metrics_response = test_client.get('/api/service/action-metrics')
    metrics_body = metrics_response.get_json()
    action_metrics = metrics_body['metrics']['apply-and-restart']
    assert action_metrics['requests'] == 1
    assert action_metrics['success'] == 1
    assert action_metrics['coalesced'] == 1


def test_apply_and_restart_writes_restart_request(client):
    test_client, pending_file, restart_file = client
    _write_pending_changes(pending_file, {"Mode": {"value": "Cam", "timestamp": 1.0}})

    response = test_client.post("/api/service/apply-and-restart", json={})
    body = response.get_json()

    assert response.status_code == 200
    assert body["success"] is True
    assert body["action"] == "restart"
    assert body["restart_requested"] is True
    assert 'requested' in body['message'].lower()
    assert 'applied' not in body['message'].lower()
    assert restart_file.read_text(encoding="utf-8").strip() == "restart_service"
    assert not pending_file.exists()


@pytest.mark.parametrize('coalesced', [False, True])
def test_apply_preserves_changes_added_during_restart_request(client, monkeypatch, coalesced):
    test_client, pending_file, restart_file = client
    # Freeze the clock to prove same-value, same-timestamp writes are distinct.
    monkeypatch.setattr(web_app.time, 'time', lambda: 10.0)
    web_app.track_setting_changes_bulk({'Mode': 'Cam', 'Light': 1})
    if coalesced:
        restart_file.write_text('restart_service\n', encoding='utf-8')

    original_clear = web_app.clear_pending_snapshot
    def changes_during_apply(snapshot):
        web_app.track_setting_changes_bulk({'Mode': 'Cam', 'OtaEnable': True})
        return original_clear(snapshot)
    monkeypatch.setattr(web_app, 'clear_pending_snapshot', changes_during_apply)

    response = test_client.post('/api/service/apply-and-restart', json={})
    assert response.status_code == 200
    assert response.get_json()['restart_requested'] is True
    assert response.get_json().get('coalesced', False) is coalesced
    remaining = json.loads(pending_file.read_text(encoding='utf-8'))
    assert set(remaining) == {'Mode', 'OtaEnable'}
    assert remaining['Mode']['value'] == 'Cam'
    assert remaining['OtaEnable']['value'] is True


def test_failed_restart_write_keeps_pending_snapshot(client, monkeypatch):
    test_client, pending_file, _ = client
    original = {'Mode': {'value': 'Stream', 'timestamp': 1.0}}
    _write_pending_changes(pending_file, original)
    def fail(_request):
        raise OSError('restart write failed')
    monkeypatch.setattr(web_app, '_write_restart_request_unlocked', fail)
    assert test_client.post('/api/service/apply-and-restart', json={}).status_code == 500
    assert json.loads(pending_file.read_text(encoding='utf-8')) == original


def test_consumed_restart_before_coalescing_creates_new_request(client, monkeypatch):
    test_client, pending_file, restart_file = client
    _write_pending_changes(pending_file, {'Mode': {'value': 'Stream', 'timestamp': 1.0}})
    restart_file.write_text('restart_service\n', encoding='utf-8')
    original = web_app.load_pending_changes

    def consume_after_snapshot():
        snapshot = original()
        with web_app._restart_request_lock_context(exclusive=True):
            restart_file.unlink()
        return snapshot

    monkeypatch.setattr(web_app, 'load_pending_changes', consume_after_snapshot)
    response = test_client.post('/api/service/apply-and-restart', json={})
    assert response.status_code == 200
    assert not response.get_json().get('coalesced', False)
    assert restart_file.read_text().strip() == 'restart_service'
    assert not pending_file.exists()


def test_consumer_cannot_remove_coalesced_request_before_snapshot_clear(client, monkeypatch):
    test_client, pending_file, restart_file = client
    _write_pending_changes(pending_file, {'Mode': {'value': 'Stream', 'timestamp': 1.0}})
    restart_file.write_text('restart_service\n', encoding='utf-8')
    ready, attempted = threading.Event(), threading.Event()
    original = web_app.clear_pending_snapshot

    def consumer():
        assert ready.wait(5)
        fd = os.open(web_app.RESTART_REQUEST_LOCK_FILE, os.O_RDONLY)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            attempted.set()
            fcntl.flock(fd, fcntl.LOCK_EX)
            assert not pending_file.exists()
            restart_file.unlink()
        finally:
            os.close(fd)

    def clear_with_consumer(snapshot):
        ready.set()
        assert attempted.wait(5)
        original(snapshot)

    monkeypatch.setattr(web_app, 'clear_pending_snapshot', clear_with_consumer)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(consumer)
        response = test_client.post('/api/service/apply-and-restart', json={})
        future.result(timeout=5)
    assert response.status_code == 200
    assert response.get_json()['coalesced'] is True


def test_pending_reports_restart_request_without_claiming_active(client):
    test_client, pending_file, restart_file = client
    response = test_client.get('/api/settings/pending')
    assert response.headers['Cache-Control'] == 'no-store'
    assert response.get_json() == {'count': 0, 'changes': {}, 'restart_requested': False}
    restart_file.write_text('restart_service\n', encoding='utf-8')
    pending = test_client.get('/api/settings/pending').get_json()
    assert pending == {'count': 0, 'changes': {}, 'restart_requested': True}
    assert 'active' not in pending
    _write_pending_changes(pending_file, {'Mode': {'value': 'Cam', 'timestamp': 1.0}})
    pending = test_client.get('/api/settings/pending').get_json()
    assert pending == {'count': 1, 'changes': {'Mode': 'Cam'}, 'restart_requested': True}


def test_apply_and_restart_returns_busy_when_lock_timeout(client, monkeypatch):
    test_client, pending_file, _ = client
    _write_pending_changes(pending_file, {"Mode": {"value": "Stream", "timestamp": 1.0}})

    @contextmanager
    def timeout_lock(*args, **kwargs):
        raise TimeoutError("busy")
        yield

    monkeypatch.setattr(web_app, "_service_action_lock_context", timeout_lock)

    response = test_client.post("/api/service/apply-and-restart", json={})

    assert response.status_code == 409
    assert response.get_json()["error"] == "Another service action is already in progress"

    metrics_response = test_client.get('/api/service/action-metrics')
    metrics_body = metrics_response.get_json()
    action_metrics = metrics_body['metrics']['apply-and-restart']
    assert action_metrics['busy'] == 1


def test_camera_service_toggle_returns_busy_when_lock_timeout(client, monkeypatch):
    test_client, _, _ = client

    @contextmanager
    def timeout_lock(*args, **kwargs):
        raise TimeoutError("busy")
        yield

    monkeypatch.setattr(web_app, "_service_action_lock_context", timeout_lock)

    response = test_client.post("/api/service/camera-service-toggle", json={"action": "pause"})

    assert response.status_code == 409
    assert response.get_json()["error"] == "Another service action is already in progress"


def test_camera_service_toggle_happy_path(client, monkeypatch):
    test_client, _, _ = client
    monkeypatch.setattr(web_app, "_run_systemctl_for_camera", lambda action: (True, ""))
    monkeypatch.setattr(web_app, "_is_camera_service_active", lambda: False)

    response = test_client.post("/api/service/camera-service-toggle", json={"action": "pause"})
    body = response.get_json()

    assert response.status_code == 200
    assert body["success"] is True
    assert body["requested_action"] == "pause"
    assert body["active"] is False

    metrics_response = test_client.get('/api/service/action-metrics')
    metrics_body = metrics_response.get_json()
    action_metrics = metrics_body['metrics']['camera-service-toggle']
    assert action_metrics['requests'] == 1
    assert action_metrics['success'] == 1
    assert action_metrics['avg_duration_ms'] >= 0.0


def test_reboot_device_returns_busy_when_lock_timeout(client, monkeypatch):
    test_client, _, _ = client

    @contextmanager
    def timeout_lock(*args, **kwargs):
        raise TimeoutError("busy")
        yield

    monkeypatch.setattr(web_app, "_service_action_lock_context", timeout_lock)

    response = test_client.post("/api/service/reboot-device", json={})

    assert response.status_code == 409
    assert response.get_json()["error"] == "Another service action is already in progress"


def test_shutdown_device_returns_busy_when_lock_timeout(client, monkeypatch):
    test_client, _, _ = client

    @contextmanager
    def timeout_lock(*args, **kwargs):
        raise TimeoutError("busy")
        yield

    monkeypatch.setattr(web_app, "_service_action_lock_context", timeout_lock)

    response = test_client.post("/api/service/shutdown-device", json={})

    assert response.status_code == 409
    assert response.get_json()["error"] == "Another service action is already in progress"


def test_reboot_device_happy_path(client, monkeypatch):
    test_client, _, _ = client
    captured = []
    monkeypatch.setattr(web_app, "_schedule_privileged_command", lambda cmd, delay_seconds=1.5: captured.append(cmd))

    response = test_client.post("/api/service/reboot-device", json={})
    body = response.get_json()

    assert response.status_code == 200
    assert body["success"] is True
    assert body["action"] == "reboot"
    assert captured and captured[0][-1] == "reboot"


def test_wb_calibrate_returns_busy_when_lock_timeout(client, monkeypatch):
    test_client, _, _ = client

    @contextmanager
    def timeout_lock(*args, **kwargs):
        raise TimeoutError("busy")
        yield

    monkeypatch.setattr(web_app, "_service_action_lock_context", timeout_lock)

    response = test_client.post("/api/tools/wb-calibrate", json={})

    assert response.status_code == 409
    assert response.get_json()["error"] == "Another service action is already in progress"


def test_wb_calibrate_happy_path_without_active_service(client, monkeypatch):
    test_client, _, _ = client

    settings_set_calls = []
    monkeypatch.setattr(web_app.settings_manager, "load_user_settings", lambda: None)
    monkeypatch.setattr(web_app.settings_manager, "set", lambda path, value, save=True: settings_set_calls.append((path, value, save)))
    monkeypatch.setattr(web_app, "_is_camera_service_active", lambda: False)
    monkeypatch.setattr(
        web_app,
        "_capture_white_balance_gains_from_reference",
        lambda: {"red_gain": 1.9, "blue_gain": 1.5, "sample_count": 8, "avg_luma": 120.0},
    )

    response = test_client.post("/api/tools/wb-calibrate", json={})
    body = response.get_json()

    assert response.status_code == 200
    assert body["success"] is True
    assert body["service_was_active"] is False
    assert body["service_restarted"] is False
    assert any(call[0] == "Cam.white_balance_red_gain" and call[1] == 1.9 for call in settings_set_calls)
    assert any(call[0] == "Cam.white_balance_blue_gain" and call[1] == 1.5 for call in settings_set_calls)

    metrics_response = test_client.get('/api/service/action-metrics')
    metrics_body = metrics_response.get_json()
    action_metrics = metrics_body['metrics']['wb-calibrate']
    assert action_metrics['requests'] == 1
    assert action_metrics['success'] == 1


def test_action_metrics_endpoint_success(client):
    test_client, _, _ = client

    response = test_client.get('/api/service/action-metrics')
    body = response.get_json()

    assert response.status_code == 200
    assert body['success'] is True
    assert isinstance(body['metrics'], dict)


def test_action_metrics_reset_endpoint(client):
    test_client, pending_file, _ = client

    _write_pending_changes(pending_file, {"Mode": {"value": "Stream", "timestamp": 1.0}})
    test_client.post('/api/service/apply-and-restart', json={})

    before = test_client.get('/api/service/action-metrics').get_json()
    assert 'apply-and-restart' in before['metrics']

    reset_resp = test_client.post('/api/service/action-metrics/reset', json={})
    reset_body = reset_resp.get_json()
    assert reset_resp.status_code == 200
    assert reset_body['success'] is True

    after = test_client.get('/api/service/action-metrics').get_json()
    assert after['metrics'] == {}


def test_service_action_metrics_retention_cap(monkeypatch, tmp_path):
    metrics_file = tmp_path / "action_metrics.json"
    metrics_lock = tmp_path / "action_metrics.lock"

    monkeypatch.setattr(web_app, "SERVICE_ACTION_METRICS_FILE", str(metrics_file))
    monkeypatch.setattr(web_app, "SERVICE_ACTION_METRICS_LOCK_FILE", str(metrics_lock))
    monkeypatch.setattr(web_app, "SERVICE_ACTION_METRICS", {})
    monkeypatch.setattr(web_app, "SERVICE_ACTION_METRICS_MAX_ACTIONS", 3)

    web_app._record_service_action_metric('a1', 'success', 1.0)
    web_app._record_service_action_metric('a2', 'success', 1.0)
    web_app._record_service_action_metric('a3', 'success', 1.0)
    web_app._record_service_action_metric('a4', 'success', 1.0)

    snapshot = web_app._get_service_action_metrics_snapshot()
    assert len(snapshot) == 3
    assert 'a1' not in snapshot
    assert {'a2', 'a3', 'a4'} <= set(snapshot.keys())


def test_track_setting_change_preserves_concurrent_updates(monkeypatch, tmp_path):
    pending_file = tmp_path / "pending.json"
    pending_lock_file = tmp_path / "pending.lock"

    monkeypatch.setattr(web_app, "PENDING_CHANGES_FILE", str(pending_file))
    monkeypatch.setattr(web_app, "PENDING_CHANGES_LOCK_FILE", str(pending_lock_file))
    monkeypatch.setattr(web_app.settings_manager, 'get_ui_schema',
                        lambda: {f'field_{index}': {'type': 'int'} for index in range(40)})

    def write_one(index: int):
        web_app.track_setting_change(f"field_{index}", index)

    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(write_one, range(40)))

    pending = web_app.load_pending_changes()
    assert len(pending) == 40
    for index in range(40):
        key = f"field_{index}"
        assert key in pending
        assert pending[key]["value"] == index
