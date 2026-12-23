from tools.i18n_audit import (
    audit_settings_catalog,
    collect_visible_schema_fields,
    extract_template_translation_keys,
)


def test_extract_template_translation_keys_includes_template_and_api_keys():
    template = """
    {{ i18n.get('ui', {}).get('language', {}).get('label', 'Language') }}
    t(
        'calibration.confirm',
        'Confirm calibration'
    )
    const API_TEXT_KEYS = {'No JSON data': 'api.raw.no_json_data'};
    """

    assert extract_template_translation_keys(template) == {
        "ui.language.label",
        "calibration.confirm",
        "api.raw.no_json_data",
    }


def test_collect_visible_schema_fields_skips_noneditable_and_maps_sections():
    schema = {
        "settings": {
            "Mode": {
                "value": "Cam",
                "web_editable": True,
                "ui": {"section": "System"},
            },
            "Version": {
                "value": 1,
                "web_editable": False,
                "ui": {"section": "System"},
            },
            "OTA": {
                "server_url": {
                    "value": "",
                    "web_editable": True,
                    "ui": {"section": "Updates"},
                }
            },
        }
    }

    fields, sections = collect_visible_schema_fields(schema)

    assert set(fields) == {"Mode", "OTA.server_url"}
    assert sections == {"System", "Updates (OTA)"}


def test_audit_settings_catalog_reports_missing_and_unused_translations():
    schema_field = {
        "value": "Cam",
        "options": ["Cam", "Stream"],
        "web_editable": True,
    }
    catalog = {
        "fields": {
            "Mode": {
                "name": "Camera mode",
                "description": "Operating mode",
                "options": {"Old": "Old"},
            },
            "RemovedField": {"name": "Removed", "description": "No longer used"},
        },
        "sections": {"System": "System", "Removed": "Removed"},
    }

    missing, unused = audit_settings_catalog(
        catalog,
        {"Mode": schema_field},
        {"System"},
        {"fields.Mode.options.Cam"},
    )

    assert missing == ["fields.Mode.options.Cam"]
    assert unused == [
        "fields.Mode.options.Old",
        "fields.RemovedField",
        "sections.Removed",
    ]
