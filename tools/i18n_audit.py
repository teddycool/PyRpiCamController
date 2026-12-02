#!/usr/bin/env python3
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEBGUI = ROOT / "WebGui"
I18N_DIR = WEBGUI / "i18n"
TEMPLATE = WEBGUI / "templates" / "settings_form.html"
WEB_APP = WEBGUI / "web_app.py"
SCHEMA = ROOT / "Settings" / "settings_schema.json"
REPORT = ROOT / "docs" / "I18N_AUDIT.md"


def load_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"JSON root must be object: {path}")
    return data


def has_dotted_key(data: dict, dotted_key: str) -> bool:
    current = data
    for part in dotted_key.split('.'):
        if not isinstance(current, dict) or part not in current:
            return False
        current = current[part]
    return True


def extract_template_t_keys(template_text: str) -> set[str]:
    return set(re.findall(r"(?<![a-zA-Z0-9_])t\('([a-zA-Z0-9_\.]+)'", template_text))


def extract_backend_api_keys(web_app_text: str) -> set[str]:
    explicit = set(re.findall(r"(?:message_key|error_key)'\s*:\s*'([a-zA-Z0-9_\.]+)'", web_app_text))
    generic_api = set(re.findall(r"'((?:api)\.[a-zA-Z0-9_\.]+)'", web_app_text))
    return explicit | generic_api


def _collect_schema_ui_fields(node: dict, prefix: str, fields: set[str], sections: set[str]) -> None:
    for key, value in node.items():
        current_path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            if "value" in value:
                ui = value.get("ui", {}) if isinstance(value.get("ui", {}), dict) else {}
                fields.add(current_path)
                section = ui.get("section")
                if isinstance(section, str) and section:
                    sections.add(section)
            else:
                _collect_schema_ui_fields(value, current_path, fields, sections)


def collect_schema_fields_and_sections(schema: dict) -> tuple[set[str], set[str]]:
    fields: set[str] = set()
    sections: set[str] = set()
    settings = schema.get("settings", {}) if isinstance(schema.get("settings", {}), dict) else {}
    _collect_schema_ui_fields(settings, "", fields, sections)
    return fields, sections


def write_report(report_lines: list[str]) -> None:
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text("\n".join(report_lines) + "\n", encoding="utf-8")


def main() -> int:
    en = load_json(I18N_DIR / "en.json")
    sv = load_json(I18N_DIR / "sv.json")
    settings_en = load_json(I18N_DIR / "settings.en.json")
    settings_sv = load_json(I18N_DIR / "settings.sv.json")

    template_text = TEMPLATE.read_text(encoding="utf-8")
    web_app_text = WEB_APP.read_text(encoding="utf-8")
    schema = load_json(SCHEMA)

    template_keys = extract_template_t_keys(template_text)
    api_keys = extract_backend_api_keys(web_app_text)
    required_main_keys = sorted(template_keys | api_keys)

    missing_en = [key for key in required_main_keys if not has_dotted_key(en, key)]
    missing_sv = [key for key in required_main_keys if not has_dotted_key(sv, key)]

    schema_fields, schema_sections = collect_schema_fields_and_sections(schema)
    settings_sv_fields = set((settings_sv.get("fields") or {}).keys())
    settings_sv_sections = set((settings_sv.get("sections") or {}).keys())

    missing_settings_sv_fields = sorted(schema_fields - settings_sv_fields)
    missing_settings_sv_sections = sorted(schema_sections - settings_sv_sections)

    report_lines = [
        "# I18N Audit (Phase 4)",
        "",
        "## Scope",
        f"- Template key references (`t(...)`): {len(template_keys)}",
        f"- Backend API keys (`message_key`/`error_key`): {len(api_keys)}",
        f"- Combined required main i18n keys: {len(required_main_keys)}",
        f"- Schema UI fields: {len(schema_fields)}",
        f"- Schema section names: {len(schema_sections)}",
        "",
        "## Main i18n coverage",
        f"- Missing keys in `en.json`: {len(missing_en)}",
        f"- Missing keys in `sv.json`: {len(missing_sv)}",
        "",
    ]

    if missing_en:
        report_lines.append("### Missing in en.json")
        report_lines.extend([f"- `{key}`" for key in missing_en])
        report_lines.append("")

    if missing_sv:
        report_lines.append("### Missing in sv.json")
        report_lines.extend([f"- `{key}`" for key in missing_sv])
        report_lines.append("")

    report_lines.extend([
        "## Settings localization coverage (`settings.sv.json`)",
        f"- Field overrides present: {len(settings_sv_fields)}/{len(schema_fields)}",
        f"- Section overrides present: {len(settings_sv_sections)}/{len(schema_sections)}",
        f"- Missing field translations: {len(missing_settings_sv_fields)}",
        f"- Missing section translations: {len(missing_settings_sv_sections)}",
        "",
    ])

    if missing_settings_sv_sections:
        report_lines.append("### Missing section mappings")
        report_lines.extend([f"- `{section}`" for section in missing_settings_sv_sections])
        report_lines.append("")

    if missing_settings_sv_fields:
        report_lines.append("### Missing field mappings (sample, first 120)")
        report_lines.extend([f"- `{field}`" for field in missing_settings_sv_fields[:120]])
        report_lines.append("")

    write_report(report_lines)

    print(f"Wrote report: {REPORT}")
    print(f"Missing main keys: en={len(missing_en)} sv={len(missing_sv)}")
    print(f"Missing settings.sv coverage: fields={len(missing_settings_sv_fields)} sections={len(missing_settings_sv_sections)}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
