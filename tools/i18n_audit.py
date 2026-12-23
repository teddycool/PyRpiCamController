#!/usr/bin/env python3
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEBGUI = ROOT / "WebGui"
I18N_DIR = WEBGUI / "i18n"
LANGUAGE_CONFIG = WEBGUI / "languages.json"
TEMPLATE = WEBGUI / "templates" / "settings_form.html"
SCHEMA = ROOT / "Settings" / "settings_schema.json"
REPORT = ROOT / "docs" / "I18N_AUDIT.md"


def load_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"JSON root must be object: {path}")
    return data


def flatten_keys(data: dict, prefix: str = "") -> set[str]:
    keys = set()
    for key, value in data.items():
        dotted_key = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            keys.update(flatten_keys(value, dotted_key))
        else:
            keys.add(dotted_key)
    return keys


def has_dotted_key(data: dict, dotted_key: str) -> bool:
    current = data
    for part in dotted_key.split("."):
        if not isinstance(current, dict) or part not in current:
            return False
        current = current[part]
    return True


def extract_template_translation_keys(template_text: str) -> set[str]:
    keys = set(
        re.findall(r"\bt\(\s*['\"]([a-zA-Z0-9_.]+)['\"]", template_text)
    )
    chain_pattern = re.compile(
        r"i18n((?:\s*\.get\(\s*['\"][^'\"]+['\"](?:\s*,\s*[^)]*)?\)\s*)+)"
    )
    for match in chain_pattern.finditer(template_text):
        parts = re.findall(r"\.get\(\s*['\"]([^'\"]+)['\"]", match.group(1))
        if parts:
            keys.add(".".join(parts))

    keys.update(re.findall(r"['\"](api\.[a-zA-Z0-9_.]+)['\"]", template_text))
    return keys


def collect_visible_schema_fields(schema: dict) -> tuple[dict, set[str]]:
    fields = {}
    sections = set()

    def visit(node: dict, prefix: str = "") -> None:
        for key, value in node.items():
            path = f"{prefix}.{key}" if prefix else key
            if not isinstance(value, dict):
                continue
            if "value" not in value:
                visit(value, path)
                continue
            if not value.get("web_editable", True):
                continue

            fields[path] = value
            section = value.get("ui", {}).get("section", "General")
            if path.startswith("Cam.publishers.youtube."):
                section = "YouTube Live"
            elif path == "OtaEnable" or path.startswith("OTA."):
                section = "Updates (OTA)"
            sections.add(section)

    settings = schema.get("settings", {})
    if isinstance(settings, dict):
        visit(settings)
    return fields, sections


def audit_settings_catalog(
    catalog: dict,
    fields: dict,
    sections: set[str],
    required_option_keys: set[str],
) -> tuple[list[str], list[str]]:
    missing = []
    unused = []
    translations = catalog.get("fields", {})
    translated_fields = translations if isinstance(translations, dict) else {}

    for field_path in sorted(fields):
        translation = translated_fields.get(field_path)
        if not isinstance(translation, dict):
            missing.append(f"fields.{field_path}")
            continue
        for label in ("name", "description"):
            if not isinstance(translation.get(label), str) or not translation[label].strip():
                missing.append(f"fields.{field_path}.{label}")

        schema_options = fields[field_path].get("options", [])
        valid_options = {option for option in schema_options if isinstance(option, str)}
        option_labels = translation.get("options", {})
        if isinstance(option_labels, dict):
            for option in option_labels:
                if option not in valid_options:
                    unused.append(f"fields.{field_path}.options.{option}")

    for key in sorted(required_option_keys):
        if not has_dotted_key(catalog, key):
            missing.append(key)

    unused.extend(
        f"fields.{field_path}"
        for field_path in translated_fields
        if field_path not in fields
    )

    translated_sections = catalog.get("sections", {})
    translated_sections = translated_sections if isinstance(translated_sections, dict) else {}
    missing.extend(f"sections.{section}" for section in sorted(sections - translated_sections.keys()))
    unused.extend(f"sections.{section}" for section in sorted(translated_sections.keys() - sections))
    return missing, unused


def main() -> int:
    template_text = TEMPLATE.read_text(encoding="utf-8")
    required_keys = extract_template_translation_keys(template_text)
    required_settings_keys = {key for key in required_keys if key.startswith("fields.")}
    required_main_keys = required_keys - required_settings_keys

    language_config = load_json(LANGUAGE_CONFIG)
    configured_languages = language_config.get("languages", {})
    if not isinstance(configured_languages, dict) or not configured_languages:
        raise ValueError(f"No active languages configured in {LANGUAGE_CONFIG}")

    schema = load_json(SCHEMA)
    fields, sections = collect_visible_schema_fields(schema)
    languages = list(configured_languages)
    if "en" not in languages:
        raise FileNotFoundError(f"Missing English source catalog: {I18N_DIR / 'en.json'}")
    inactive_languages = sorted(
        path.stem
        for path in I18N_DIR.glob("*.json")
        if not path.stem.startswith("settings.") and path.stem not in languages
    )

    report_lines = [
        "# Web GUI Localization Audit",
        "",
        "## Scope",
        f"- Main translation keys referenced by the template: {len(required_main_keys)}",
        f"- Web-editable settings fields: {len(fields)}",
        f"- Visible settings sections: {len(sections)}",
        f"- Supported locale catalogs found: {', '.join(languages)}",
        f"- Inactive locale catalogs ignored: {', '.join(inactive_languages) or 'none'}",
        "",
    ]
    has_findings = False

    for language in languages:
        main_path = I18N_DIR / f"{language}.json"
        settings_path = I18N_DIR / f"settings.{language}.json"
        if not main_path.is_file():
            report_lines.extend([
                f"## {language}",
                f"- Missing main catalog: `{main_path.name}`",
                "",
            ])
            has_findings = True
            continue
        main_catalog = load_json(main_path)
        main_keys = flatten_keys(main_catalog)
        missing_main = sorted(required_main_keys - main_keys)
        unused_main = sorted(main_keys - required_main_keys)

        report_lines.extend([
            f"## {language}",
            f"- Missing main keys: {len(missing_main)}",
            f"- Unused main keys: {len(unused_main)}",
        ])
        if missing_main:
            report_lines.append(f"- Missing: {', '.join(f'`{key}`' for key in missing_main)}")
        if unused_main:
            report_lines.append(f"- Unused: {', '.join(f'`{key}`' for key in unused_main)}")
        has_findings = has_findings or bool(missing_main or unused_main)

        if language != "en":
            if not settings_path.is_file():
                report_lines.append(f"- Missing settings catalog: `{settings_path.name}`")
                has_findings = True
            else:
                settings_catalog = load_json(settings_path)
                missing_settings, unused_settings = audit_settings_catalog(
                    settings_catalog, fields, sections, required_settings_keys
                )
                report_lines.extend([
                    f"- Missing settings translations: {len(missing_settings)}",
                    f"- Unused settings translations: {len(unused_settings)}",
                ])
                if missing_settings:
                    report_lines.append(
                        f"- Missing: {', '.join(f'`{key}`' for key in missing_settings)}"
                    )
                if unused_settings:
                    report_lines.append(
                        f"- Unused: {', '.join(f'`{key}`' for key in unused_settings)}"
                    )
                has_findings = has_findings or bool(missing_settings or unused_settings)
        report_lines.append("")

    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text("\n".join(report_lines), encoding="utf-8")
    print(f"Wrote report: {REPORT}")
    print(f"Audited {len(languages)} locales and {len(fields)} editable settings fields")
    return 1 if has_findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
