import os
import sys

project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(project_root, 'WebGui'))

import web_app


def test_bulk_update_persists_once_and_tracks_pending_once(monkeypatch):
    app_client = web_app.app.test_client()

    monkeypatch.setattr(web_app.settings_manager, "load_user_settings", lambda: None)
    monkeypatch.setattr(
        web_app.settings_manager,
        "get_web_editable_schema",
        lambda: {
            "Light": {"type": "int"},
            "OtaEnable": {"type": "bool"},
        },
    )

    set_calls = []
    save_calls = []
    tracked_bulk = []

    monkeypatch.setattr(
        web_app.settings_manager,
        "set",
        lambda field, value, save=True: set_calls.append((field, value, save)),
    )
    monkeypatch.setattr(
        web_app.settings_manager,
        "save_user_settings",
        lambda: save_calls.append("saved"),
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

    monkeypatch.setattr(web_app.settings_manager, "load_user_settings", lambda: None)
    monkeypatch.setattr(web_app.settings_manager, "get_web_editable_schema", lambda: {})

    set_calls = []
    save_calls = []
    tracked_bulk = []

    monkeypatch.setattr(
        web_app.settings_manager,
        "set",
        lambda field, value, save=True: set_calls.append((field, value, save)),
    )
    monkeypatch.setattr(
        web_app.settings_manager,
        "save_user_settings",
        lambda: save_calls.append("saved"),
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
