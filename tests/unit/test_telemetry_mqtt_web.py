from WebGui import web_app
from CamController.Connectivity import TelemetryMQTT


def test_mqtt_password_endpoint_never_returns_or_logs_secret(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(TelemetryMQTT, "CREDENTIALS_FILE", tmp_path / "mqtt.json")
    client = web_app.app.test_client()
    secret = "never-return-this-password"

    saved = client.post("/api/mqtt/credentials", json={"password": secret})
    assert saved.status_code == 200
    assert saved.get_json() == {"success": True, "configured": True}
    assert secret not in saved.get_data(as_text=True)
    assert secret not in caplog.text
    assert TelemetryMQTT.load_credentials()["password"] == secret

    cleared = client.post("/api/mqtt/credentials", json={"clear": True})
    assert cleared.status_code == 200
    assert cleared.get_json() == {"success": True, "configured": False}
    assert TelemetryMQTT.load_credentials()["password"] is None


def test_mqtt_discovery_endpoint_validates_and_reports_publish(monkeypatch):
    client = web_app.app.test_client()
    monkeypatch.setattr(web_app, "hardware_config", {"ProductType": "Holkspan", "HardwareVersion": "B"})
    monkeypatch.setattr(web_app.settings_manager, "load_user_settings", lambda: None)
    values = {
        "TelemetryMQTT.host": "mqtt.local",
        "TelemetryMQTT.port": 1883,
        "TelemetryMQTT.username": "user",
        "TelemetryMQTT.device_id": "camera_1",
        "TelemetryMQTT.device_name": "Camera",
        "TelemetryMQTT.discovery_prefix": "homeassistant",
        "TelemetryMQTT.base_topic": "",
        "TelemetryMQTT.interval_seconds": 30,
    }
    monkeypatch.setattr(web_app.settings_manager, "get", lambda key, default=None: values.get(key, default))
    configs = []
    monkeypatch.setattr(TelemetryMQTT, "load_credentials", lambda: {"username": None, "password": "hidden"})
    monkeypatch.setattr(TelemetryMQTT, "publish_discovery_once", lambda config, timeout: configs.append((config, timeout)) or True)

    response = client.post("/api/mqtt/discovery", json={})
    assert response.status_code == 200
    assert response.get_json()["success"] is True
    assert configs[0][0].username == "user"
    assert configs[0][0].password == "hidden"
    assert configs[0][0].model == "Holkspan"
    assert configs[0][0].hardware_version == "B"
    assert configs[0][0].device_name == "Camera"
    assert configs[0][1] == 10.0

    monkeypatch.setattr(TelemetryMQTT, "publish_discovery_once", lambda *_args, **_kwargs: False)
    failed = client.post("/api/mqtt/discovery", json={})
    assert failed.status_code == 502
    assert failed.get_json()["success"] is False


def test_advanced_settings_page_renders_mqtt_controls_without_password(tmp_path, monkeypatch):
    monkeypatch.setattr(TelemetryMQTT, "CREDENTIALS_FILE", tmp_path / "mqtt.json")
    TelemetryMQTT.save_credentials("", "render-secret")

    response = web_app.app.test_client().get("/?level=advanced")
    page = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "Home Assistant MQTT credentials and discovery" in page
    assert "publish_mqtt_discovery" not in page
    assert "render-secret" not in page
