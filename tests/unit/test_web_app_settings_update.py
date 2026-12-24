import os
import re
import sys
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from types import SimpleNamespace

import pytest
from Settings.settings_manager import SettingsManager

project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(project_root, 'WebGui'))

import web_app


def test_home_assistant_settings_have_a_dedicated_beta_tab():
    client = web_app.app.test_client()
    homeassistant_response = client.get('/?level=homeassistant&lang=en')
    assert homeassistant_response.status_code == 200
    homeassistant_html = homeassistant_response.get_data(as_text=True)
    assert 'The Home Assistant integration is in beta status.' in homeassistant_html
    assert 'id="mqttBrokerPassword"' in homeassistant_html
    for field in (
        "TelemetryMQTT.enabled",
        "TelemetryMQTT.host",
        "TelemetryMQTT.port",
        "TelemetryMQTT.username",
        "TelemetryMQTT.device_id",
        "TelemetryMQTT.device_name",
        "TelemetryMQTT.discovery_prefix",
        "TelemetryMQTT.base_topic",
        "TelemetryMQTT.interval_seconds",
    ):
        assert f'data-field="{field}"' in homeassistant_html

    tabs_html = homeassistant_html.split('<div class="tabs">', 1)[1].split("</div>", 1)[0]
    assert tabs_html.index("level=advanced") < tabs_html.index("level=homeassistant")
    assert tabs_html.index("level=homeassistant") < tabs_html.index("level=metrics")

    advanced_response = client.get('/?level=advanced&lang=en')
    advanced_html = advanced_response.get_data(as_text=True)
    assert advanced_response.status_code == 200
    assert 'id="mqttBrokerPassword"' not in advanced_html
    for field in (
        "TelemetryMQTT.enabled",
        "TelemetryMQTT.host",
        "TelemetryMQTT.port",
        "TelemetryMQTT.username",
        "TelemetryMQTT.device_id",
        "TelemetryMQTT.device_name",
        "TelemetryMQTT.discovery_prefix",
        "TelemetryMQTT.base_topic",
        "TelemetryMQTT.interval_seconds",
    ):
        assert f'data-field="{field}"' not in advanced_html


def test_settings_form_uses_localized_schema_labels_and_option_text():
    client = web_app.app.test_client()

    swedish_html = client.get('/?level=basic&lang=sv').get_data(as_text=True)
    assert 'Kameraläge' in swedish_html
    assert re.search(r'<option value="Cam"[^>]*>\s*Stillbilder\s*</option>', swedish_html)
    assert re.search(r'>\s*EN\s*</a>', swedish_html)
    assert re.search(r'>\s*SV\s*</a>', swedish_html)
    assert 'lang=de' not in swedish_html

    unsupported_language_html = web_app.app.test_client().get(
        '/?level=basic&lang=de'
    ).get_data(as_text=True)
    assert 'Camera Mode' in unsupported_language_html
    assert 'Kameramodus' not in unsupported_language_html


@pytest.fixture
def sensor_settings(tmp_path, monkeypatch):
    manager = SettingsManager(user_file=str(tmp_path / "settings.json"))
    monkeypatch.setattr(web_app, "settings_manager", manager)
    monkeypatch.setattr(web_app.change_tracker, "PENDING_CHANGES_FILE", str(tmp_path / "pending.json"))
    monkeypatch.setattr(web_app.change_tracker, "PENDING_CHANGES_LOCK_FILE", str(tmp_path / "pending.lock"))
    monkeypatch.setattr(web_app.temperature_sensors, "discover_sensors", lambda: [
        "28-000000000001", "28-000000000002",
    ])
    return manager


def test_sensor_controls_render_detected_and_missing_ids(sensor_settings):
    sensor_settings.set("TemperatureSensors.inside_id", "28-000000000003")
    sensor_settings.set("TemperatureSensors.second_name", "Brood chamber")
    client = web_app.app.test_client()
    basic = client.get("/?level=basic&lang=en").get_data(as_text=True)
    assert 'id="TemperatureSensors.inside_id"' not in basic
    html = client.get("/?level=advanced&lang=en").get_data(as_text=True)
    assert 'id="TemperatureSensors.inside_id"' in html
    assert 'id="TemperatureSensors.second_id"' in html
    assert 'id="TemperatureSensors.second_name"' in html
    assert 'value="28-000000000001"' in html
    assert '28-000000000003 (not detected)' in html
    assert 'Brood chamber:' in html
    swedish = client.get("/?level=advanced&lang=sv").get_data(as_text=True)
    assert "Temperatursensorer" in swedish
    assert "hittades inte" in swedish


class SectionNavigationParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_shortcuts = False
        self.shortcut_targets = []
        self.sections = []
        self.nav_label = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = attrs.get("class", "").split()
        if tag == "nav" and "section-shortcuts" in classes:
            self.in_shortcuts = True
            self.nav_label = attrs.get("aria-label")
        elif tag == "a" and self.in_shortcuts:
            self.shortcut_targets.append(attrs["href"].removeprefix("#"))
        elif tag == "div" and "section" in classes:
            self.sections.append(attrs.get("id"))

    def handle_endtag(self, tag):
        if tag == "nav":
            self.in_shortcuts = False


@pytest.mark.parametrize("level", ["status", "basic", "advanced", "homeassistant", "metrics", "docs"])
@pytest.mark.parametrize(("language", "label"), [
    ("en", "Jump to section"),
    ("sv", "Hoppa till avsnitt"),
])
def test_shortcuts_match_visible_sections(level, language, label):
    response = web_app.app.test_client().get(f"/?level={level}&lang={language}")
    assert response.status_code == 200
    parser = SectionNavigationParser()
    parser.feed(response.get_data(as_text=True))
    assert parser.nav_label == label
    assert len(parser.shortcut_targets) == len(set(parser.shortcut_targets))
    assert parser.shortcut_targets == parser.sections


@pytest.mark.parametrize(("language", "heading"), [("en", "Logging"), ("sv", "Loggning")])
def test_advanced_logging_section_contains_log_and_metrics_settings(language, heading):
    client = web_app.app.test_client()
    html = client.get(f"/?level=advanced&lang={language}").get_data(as_text=True)
    match = re.search(
        rf'<a href="#(section-settings-\d+)">{heading}</a>', html
    )
    assert match
    section = html.split(f'<div class="section" id="{match.group(1)}">', 1)[1]
    section = section.split('<div class="section" id=', 1)[0]
    assert f'<h2 class="section-title">{heading}</h2>' in section
    fields = {
        "LogLevel", "LogToFile", "LogFilePath", "LogFileSize", "LogFileBuCount",
        "MetricsLogToFile", "MetricsLogFilePath", "MetricsLogFileSize",
        "MetricsLogBackupCount", "MetricsInterval",
    }
    assert set(re.findall(r'data-field="([^"]+)"', section)) == fields
    assert 'data-field="LogToServer"' not in html
    basic = client.get(f"/?level=basic&lang={language}").get_data(as_text=True)
    assert 'data-field="LogLevel"' not in basic


@pytest.mark.parametrize(("language", "heading", "camera_label"), [
    ("en", "System Information", "Configured camera"),
    ("sv", "Systeminformation", "Konfigurerad kamera"),
])
def test_status_shows_localized_system_info(tmp_path, monkeypatch, language, heading, camera_label):
    model = tmp_path / "model"
    model.write_text("Raspberry Pi 4 Model B Rev 1.5\0", encoding="utf-8")
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:        1945600 kB\n", encoding="ascii")
    os_release = tmp_path / "os-release"
    os_release.write_text('PRETTY_NAME="Raspberry Pi OS (bookworm)"\n', encoding="utf-8")
    monkeypatch.setattr(web_app, "DEVICE_MODEL_PATH", model)
    monkeypatch.setattr(web_app, "MEMINFO_PATH", meminfo)
    monkeypatch.setattr(web_app, "OS_RELEASE_PATH", os_release)
    monkeypatch.setattr(web_app, "hardware_config", {"CamChip": "PiCam3"})
    monkeypatch.setattr(web_app.platform, "release", lambda: "6.1-test")
    monkeypatch.setattr(web_app.platform, "machine", lambda: "aarch64")

    html = web_app.app.test_client().get(f"/?level=status&lang={language}").get_data(as_text=True)
    assert html.index('id="section-updates"') < html.index('id="section-system-info"')
    assert f'<a href="#section-system-info">{heading}</a>' in html
    section = html.split('id="section-system-info"', 1)[1].split('</dl>', 1)[0]
    for text in (heading, camera_label, "Raspberry Pi 4 Model B Rev 1.5", "1.86 GiB",
                 "PiCam3", "Raspberry Pi OS (bookworm)", "6.1-test", "aarch64"):
        assert text in section


def test_status_marks_unavailable_system_info_and_logs_failures(tmp_path, monkeypatch):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal: invalid\n", encoding="ascii")
    os_release = tmp_path / "os-release"
    os_release.write_text('PRETTY_NAME="unterminated\n', encoding="utf-8")
    monkeypatch.setattr(web_app, "DEVICE_MODEL_PATH", tmp_path / "missing-model")
    monkeypatch.setattr(web_app, "MEMINFO_PATH", meminfo)
    monkeypatch.setattr(web_app, "OS_RELEASE_PATH", os_release)
    monkeypatch.setattr(web_app, "hardware_config", {})
    warnings = []
    monkeypatch.setattr(web_app.WEB_LOGGER, "warning", lambda *args: warnings.append(args))

    html = web_app.app.test_client().get("/?level=status&lang=sv").get_data(as_text=True)
    section = html.split('id="section-system-info"', 1)[1].split('</dl>', 1)[0]
    assert section.count("Inte tillgängligt") == 4
    assert len(warnings) == 3


def test_sensor_updates_reject_duplicate_and_invalid_ids(sensor_settings):
    client = web_app.app.test_client()
    sensor_id = "28-000000000001"
    assert client.post("/api/settings/update", json={
        "field": "TemperatureSensors.inside_id", "value": sensor_id,
    }).status_code == 200
    duplicate = client.post("/api/settings/update", json={
        "field": "TemperatureSensors.second_id", "value": sensor_id,
    })
    assert duplicate.status_code == 400
    assert duplicate.get_json()["error_key"] == "runtime.sensor_duplicate"
    invalid = client.post("/api/settings", json={
        "TemperatureSensors.second_id": "../bad",
    })
    assert invalid.status_code == 400
    assert invalid.get_json()["error_key"] == "runtime.sensor_invalid"
    saved = SettingsManager(user_file=sensor_settings.user_file)
    assert saved.get("TemperatureSensors.inside_id") == sensor_id
    assert saved.get("TemperatureSensors.second_id") == ""


def test_stale_runtime_temperatures_are_unavailable():
    status = {
        "timestamp": 1000, "cpu_temperature": 42.0,
        "ds18b20_temperature": 20.0, "ds18b20_available": True,
        "second_temperature": 5.0, "second_temperature_available": True,
    }
    assert web_app._runtime_temperatures(status, 1180)["second_temperature"] == 5.0
    stale = web_app._runtime_temperatures(status, 1181)
    assert stale["ds18b20_temperature"] is None
    assert stale["second_temperature"] is None
    assert not stale["ds18b20_available"]
    assert not stale["second_temperature_available"]


def test_second_temperature_history_uses_configured_name(sensor_settings, monkeypatch):
    sensor_settings.set("TemperatureSensors.second_name", "Brood chamber")
    monkeypatch.setattr(web_app, "_load_metrics_dashboard_history", lambda **kwargs: {
        "widgets": {"temperature": {"series": [
            {"key": "sensors.second_temperature", "label": "old"},
        ]}}
    })
    response = web_app.app.test_client().get("/api/metrics/temperature-history")
    assert response.status_code == 200
    assert response.get_json()["widgets"]["temperature"]["series"][0]["label"] == "Brood chamber"


def test_settings_debug_does_not_expose_file_content(tmp_path, monkeypatch):
    settings_dir = tmp_path / 'Settings'
    settings_dir.mkdir()
    (settings_dir / 'user_settings.json').write_text('{"password": "hidden-secret"}', encoding='utf-8')
    monkeypatch.setattr(web_app, '__file__', str(tmp_path / 'WebGui' / 'web_app.py'))
    response = web_app.app.test_client().get('/api/settings/debug')
    assert response.status_code == 200
    assert response.get_json()['user_file_size'] > 0
    assert 'hidden-secret' not in response.get_data(as_text=True)
    assert 'user_file_content' not in response.get_json()


def test_bulk_update_persists_once_and_tracks_pending_once(monkeypatch):
    app_client = web_app.app.test_client()

    snapshot = SimpleNamespace()
    monkeypatch.setattr(web_app, '_new_settings_snapshot', lambda: snapshot)
    monkeypatch.setattr(
        snapshot,
        "get_web_editable_schema",
        lambda: {
            "Light": {"type": "int"},
            "OtaEnable": {"type": "bool"},
        }, raising=False,
    )

    set_calls = []
    save_calls = []
    tracked_bulk = []

    monkeypatch.setattr(
        snapshot,
        "set",
        lambda field, value, save=True: set_calls.append((field, value, save)), raising=False,
    )
    monkeypatch.setattr(
        snapshot,
        "save_user_settings",
        lambda: save_calls.append("saved"), raising=False,
    )
    monkeypatch.setattr(
        web_app,
        "track_setting_changes_bulk",
        lambda changes: tracked_bulk.append(dict(changes)),
    )
    monkeypatch.setattr(
        web_app,
        "get_pending_changes",
        lambda: {"count": 2, "changes": {"Light": 25, "OtaEnable": True}},
    )

    response = app_client.post(
        "/api/settings",
        json={"Light": "25", "OtaEnable": True},
    )
    body = response.get_json()

    assert response.status_code == 200
    assert body["success"] is True
    assert body["message"] == "Updated 2 setting(s)"

    assert set_calls == [
        ("Light", 25, False),
        ("OtaEnable", True, False),
    ]
    assert save_calls == ["saved"]
    assert tracked_bulk == [{"Light": 25, "OtaEnable": True}]


def test_bulk_update_skips_save_when_nothing_editable(monkeypatch):
    app_client = web_app.app.test_client()

    snapshot = SimpleNamespace()
    monkeypatch.setattr(web_app, '_new_settings_snapshot', lambda: snapshot)
    monkeypatch.setattr(snapshot, "get_web_editable_schema", lambda: {}, raising=False)

    set_calls = []
    save_calls = []
    tracked_bulk = []

    monkeypatch.setattr(
        snapshot,
        "set",
        lambda field, value, save=True: set_calls.append((field, value, save)), raising=False,
    )
    monkeypatch.setattr(
        snapshot,
        "save_user_settings",
        lambda: save_calls.append("saved"), raising=False,
    )
    monkeypatch.setattr(
        web_app,
        "track_setting_changes_bulk",
        lambda changes: tracked_bulk.append(dict(changes)),
    )
    monkeypatch.setattr(
        web_app,
        "get_pending_changes",
        lambda: {"count": 0, "changes": {}},
    )

    response = app_client.post(
        "/api/settings",
        json={"NotEditable": "x"},
    )
    body = response.get_json()

    assert response.status_code == 200
    assert body["success"] is True
    assert body["message"] == "Updated 0 setting(s)"

    assert set_calls == []
    assert save_calls == []
    assert tracked_bulk == []


@pytest.fixture
def isolated_settings(tmp_path, monkeypatch):
    schema = tmp_path / 'schema.json'
    user = tmp_path / 'user.json'
    schema.write_text(json.dumps({'settings': {
        'count': {'type': 'int', 'value': 1},
        'flag': {'type': 'bool', 'value': False},
        'size': {'type': 'tuple', 'value': [1, 2]},
        'resolution': {'type': 'enum', 'value': [640, 480],
                       'options': [[640, 480], [1280, 720]]},
        'hidden': {'type': 'text', 'value': 'hidden-value', 'web_editable': False},
        'credential': {'type': 'password', 'value': 'password-default'},
        'api_token': {'type': 'text', 'value': 'token-default'},
        'secret_choice': {'type': 'enum', 'value': 'old', 'options': ['old', 'new']},
        'other': {'type': 'int', 'value': 0},
    }}), encoding='utf-8')
    manager = SettingsManager(str(schema), str(user))
    monkeypatch.setattr(web_app, 'settings_manager', manager)
    monkeypatch.setattr(web_app.change_tracker, 'PENDING_CHANGES_FILE', str(tmp_path / 'pending.json'))
    monkeypatch.setattr(web_app.change_tracker, 'PENDING_CHANGES_LOCK_FILE', str(tmp_path / 'pending.lock'))
    return manager


def test_current_filters_sensitive_and_returns_fresh_effective_values(isolated_settings):
    manager = isolated_settings
    writer = SettingsManager(manager.schema_file, manager.user_file)
    writer.set('count', 9)
    writer.set('credential', 'private-password')
    writer.set('api_token', 'private-token')
    manager.set('other', 42, save=False)

    response = web_app.app.test_client().get('/api/settings/current')
    body = response.get_json()
    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    assert body == {'values': {'count': 9, 'flag': False, 'size': [1, 2],
                               'resolution': [640, 480], 'other': 0}}
    assert 'private-password' not in response.get_data(as_text=True)
    assert 'private-token' not in response.get_data(as_text=True)
    assert manager.get('other') == 42
    manager.save_user_settings()
    assert SettingsManager(manager.schema_file, manager.user_file).get('other') == 42


def test_page_uses_persisted_snapshot_without_discarding_staged_changes(isolated_settings):
    manager = isolated_settings
    SettingsManager(manager.schema_file, manager.user_file).set('count', 9)
    manager.set('other', 42, save=False)
    response = web_app.app.test_client().get('/?level=basic')
    assert response.status_code == 200
    assert 'data-baseline="9"' in response.get_data(as_text=True)
    assert manager.get('other') == 42
    manager.save_user_settings()
    assert SettingsManager(manager.schema_file, manager.user_file).get('other') == 42


@pytest.mark.parametrize('endpoint,payload', [
    ('/api/settings/update', {'field': 'credential', 'value': 'sensitive-value'}),
    ('/api/settings', {'credential': 'sensitive-value', 'count': 8}),
])
@pytest.mark.parametrize('coalesced', [False, True])
def test_sensitive_values_redacted_from_save_pending_and_restart(isolated_settings, endpoint, payload, monkeypatch, tmp_path, coalesced):
    monkeypatch.setattr(web_app.change_tracker, 'RESTART_REQUEST_FILE', str(tmp_path / 'restart'))
    monkeypatch.setattr(web_app.change_tracker, 'RESTART_REQUEST_LOCK_FILE', str(tmp_path / 'restart.lock'))
    monkeypatch.setattr(web_app, 'SERVICE_ACTION_LOCK_FILE', str(tmp_path / 'service.lock'))
    monkeypatch.setattr(web_app, 'SERVICE_ACTION_METRICS_FILE', str(tmp_path / 'metrics'))
    monkeypatch.setattr(web_app, 'SERVICE_ACTION_METRICS_LOCK_FILE', str(tmp_path / 'metrics.lock'))
    client = web_app.app.test_client()
    response = client.post(endpoint, json=payload)
    assert response.status_code == 200
    assert 'sensitive-value' not in response.get_data(as_text=True)
    assert SettingsManager(isolated_settings.schema_file, isolated_settings.user_file).get('credential') == 'sensitive-value'
    assert 'sensitive-value' not in (tmp_path / 'pending.json').read_text()
    # Older pending files can still contain plaintext; schema type must protect it.
    pending = json.loads((tmp_path / 'pending.json').read_text())
    pending['credential']['value'] = 'sensitive-value'
    pending['api_token'] = {'value': 'other-secret'}
    pending['removed_field'] = {'value': 'unknown-secret'}
    (tmp_path / 'pending.json').write_text(json.dumps(pending))
    if coalesced:
        (tmp_path / 'restart').write_text('restart_service\n')
    pending_response = client.get('/api/settings/pending')
    restart = client.post('/api/service/apply-and-restart', json={})
    assert pending_response.status_code == restart.status_code == 200
    assert restart.get_json().get('coalesced', False) is coalesced
    for result in (pending_response, restart):
        assert all(secret not in result.get_data(as_text=True) for secret in
                   ('sensitive-value', 'other-secret', 'unknown-secret'))
    assert pending_response.get_json()['changes']['credential'] == '<redacted>'
    assert restart.get_json()['changes_requested']['credential'] == '<redacted>'
    assert 'changes_applied' not in restart.get_json()


@pytest.mark.parametrize('endpoint,payload', [
    ('/api/settings/update', {'field': 'credential', 'value': 'tracking-secret'}),
    ('/api/settings', {'credential': 'tracking-secret', 'count': 8}),
])
@pytest.mark.parametrize('failure', ['write', 'corrupt', 'read_after_write'])
def test_saved_but_tracking_failure_is_explicit(isolated_settings, monkeypatch, tmp_path, endpoint, payload, failure):
    def fail(*_args, **_kwargs):
        raise OSError('tracking-secret')

    if failure == 'write':
        monkeypatch.setattr(web_app.change_tracker, '_write_pending_unlocked', fail)
    elif failure == 'corrupt':
        (tmp_path / 'pending.json').write_text('{')
    else:
        monkeypatch.setattr(web_app, 'get_pending_changes', fail)
    response = web_app.app.test_client().post(endpoint, json=payload)
    assert response.status_code == 500
    assert response.get_json()['success'] is False
    assert response.get_json()['saved'] is True
    assert response.get_json()['pending_tracked'] is (failure == 'read_after_write')
    assert 'restart' in response.get_json()['error'].lower()
    assert 'tracking-secret' not in response.get_data(as_text=True)
    assert SettingsManager(isolated_settings.schema_file, isolated_settings.user_file).get('credential') == 'tracking-secret'
    if failure == 'corrupt':
        assert (tmp_path / 'pending.json').read_text() == '{'


def test_invalid_bulk_does_not_leak_staged_values_into_later_saves(isolated_settings):
    client = web_app.app.test_client()
    response = client.post('/api/settings', json={'count': 9, 'secret_choice': 'invalid'})
    assert response.status_code == 500
    assert client.post('/api/settings', json={'other': 3}).status_code == 200
    reloaded = SettingsManager(isolated_settings.schema_file, isolated_settings.user_file)
    assert reloaded.get('count') == 1
    assert reloaded.get('other') == 3


def test_invalid_inflight_bulk_is_not_committed_by_another_bulk(isolated_settings, monkeypatch):
    staged, release = threading.Event(), threading.Event()
    original_snapshot = web_app._new_settings_snapshot

    def snapshot_with_paused_invalid_bulk():
        snapshot = original_snapshot()
        original_set = snapshot.set

        def pause(field, value, save=True):
            original_set(field, value, save=save)
            if field == 'count':
                staged.set()
                assert release.wait(10)

        snapshot.set = pause
        return snapshot

    monkeypatch.setattr(web_app, '_new_settings_snapshot', snapshot_with_paused_invalid_bulk)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(lambda: web_app.app.test_client().post(
            '/api/settings', json={'count': 9, 'secret_choice': 'invalid'}))
        try:
            assert staged.wait(10)
            assert web_app.app.test_client().post('/api/settings', json={'other': 3}).status_code == 200
        finally:
            release.set()
        assert future.result(timeout=10).status_code == 500
    reloaded = SettingsManager(isolated_settings.schema_file, isolated_settings.user_file)
    assert reloaded.get('count') == 1
    assert reloaded.get('other') == 3


@pytest.mark.parametrize('field,value,expected,stored', [
    ('count', '7', '1', 7),
    ('flag', 'true', 'false', True),
    ('size', [3, 4], [1, 2], [3, 4]),
    ('size', '3, 4', '[1, 2]', [3, 4]),
    ('resolution', '[1280, 720]', [640, 480], [1280, 720]),
])
def test_conditional_success_converts_both_values(isolated_settings, field, value, expected, stored):
    manager = isolated_settings
    response = web_app.app.test_client().post('/api/settings/update', json={
        'field': field, 'value': value, 'expected': expected,
    })
    assert response.status_code == 200
    assert response.get_json()['value'] == stored
    assert response.get_json()['pending_changes']['changes'][field] == stored
    assert SettingsManager(manager.schema_file, manager.user_file).get(field) == stored


def test_conflict_returns_snapshot_without_writing_or_tracking(isolated_settings):
    manager = isolated_settings
    SettingsManager(manager.schema_file, manager.user_file).set('count', 3)
    manager.set('other', 99, save=False)
    response = web_app.app.test_client().post('/api/settings/update', json={
        'field': 'count', 'value': '4', 'expected': '1',
    })
    assert response.status_code == 409
    assert response.get_json() == {'error': 'Setting changed since it was read', 'current': 3}
    assert response.headers['Cache-Control'] == 'no-store'
    assert web_app.get_pending_changes()['count'] == 0
    assert manager.get('other') == 99
    assert SettingsManager(manager.schema_file, manager.user_file).get('count') == 3


def test_conditional_sensitive_rejected_and_legacy_updates_work(isolated_settings, capsys):
    client = web_app.app.test_client()
    for field in ('credential', 'api_token'):
        response = client.post('/api/settings/update', json={
            'field': field, 'value': 'new-sensitive-value', 'expected': 'secret-expected',
        })
        assert response.status_code == 400
        assert 'current' not in response.get_json()
        assert 'secret-expected' not in response.get_data(as_text=True)
    legacy = client.post('/api/settings/update', json={'field': 'credential', 'value': 'new-sensitive-value'})
    assert legacy.status_code == 200
    assert legacy.get_json()['value'] == '<redacted>'
    assert 'new-sensitive-value' not in legacy.get_data(as_text=True)
    assert 'new-sensitive-value' not in capsys.readouterr().out
    assert SettingsManager(isolated_settings.schema_file, isolated_settings.user_file).get('credential') == 'new-sensitive-value'


def test_sensitive_validation_errors_do_not_log_plaintext(isolated_settings, monkeypatch, capsys):
    messages = []
    monkeypatch.setattr(web_app.WEB_LOGGER, 'warning', lambda *args, **kwargs: messages.append(str(args)))
    monkeypatch.setattr(web_app.WEB_LOGGER, 'exception', lambda *args, **kwargs: messages.append(str(args)))
    secret = 'invalid-sensitive-choice'
    client = web_app.app.test_client()
    for endpoint, payload in [('/api/settings/update', {'field': 'secret_choice', 'value': secret}),
                              ('/api/settings', {'secret_choice': secret})]:
        response = client.post(endpoint, json=payload)
        assert response.status_code == 500
        assert secret not in response.get_data(as_text=True)
    assert secret not in capsys.readouterr().out
    assert secret not in str(messages)


def test_concurrent_conditional_writes_only_one_wins(isolated_settings):
    barrier = threading.Barrier(2)

    def update(value):
        client = web_app.app.test_client()
        barrier.wait(timeout=10)
        response = client.post('/api/settings/update', json={
            'field': 'count', 'value': value, 'expected': 1,
        })
        return response.status_code, response.get_json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(update, (2, 3)))
    assert sorted(status for status, _ in results) == [200, 409]
    winner = next(body['value'] for status, body in results if status == 200)
    assert next(body['current'] for status, body in results if status == 409) == winner
    assert SettingsManager(isolated_settings.schema_file, isolated_settings.user_file).get('count') == winner
    assert web_app.get_pending_changes()['changes'] == {'count': winner}


def test_refresh_and_cas_do_not_discard_inflight_bulk_staging(isolated_settings, monkeypatch):
    manager = isolated_settings
    staged, release = threading.Event(), threading.Event()
    original_snapshot = web_app._new_settings_snapshot

    def snapshot_with_paused_bulk():
        snapshot = original_snapshot()
        original_set = snapshot.set

        def pause_after_staging(field, value, save=True):
            original_set(field, value, save=save)
            if not save:
                staged.set()
                assert release.wait(timeout=10)

        snapshot.set = pause_after_staging
        return snapshot

    monkeypatch.setattr(web_app, '_new_settings_snapshot', snapshot_with_paused_bulk)
    def bulk_update():
        return web_app.app.test_client().post('/api/settings', json={'other': 42})

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(bulk_update)
        try:
            assert staged.wait(timeout=10)
            client = web_app.app.test_client()
            assert client.get('/api/settings/current').get_json()['values']['other'] == 0
            assert client.get('/?level=basic').status_code == 200
            response = client.post('/api/settings/update', json={
                'field': 'count', 'value': 2, 'expected': 1,
            })
            assert response.status_code == 200
        finally:
            release.set()
        assert future.result(timeout=10).status_code == 200

    reloaded = SettingsManager(manager.schema_file, manager.user_file)
    assert reloaded.get('other') == 42
    assert reloaded.get('count') == 2
