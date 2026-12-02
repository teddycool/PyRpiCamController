#!/usr/bin/env python3
"""
Generate or update Web GUI translation files from a source language.

Rules enforced:
- Language code format: ll or ll-RR (example: en, sv, de, pt-BR)
- Main file naming: <lang>.json
- Settings file naming: settings.<lang>.json
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

LANG_CODE_PATTERN = re.compile(r"^[a-zA-Z]{2,3}(?:[-_][a-zA-Z]{2})?$")


@dataclass
class MergeStats:
    created: int = 0
    reused: int = 0
    overwritten: int = 0


def normalize_lang_code(code: str) -> str:
    value = (code or "").strip().replace("_", "-")
    if not LANG_CODE_PATTERN.fullmatch(value):
        raise ValueError(
            f"Invalid language code '{code}'. Use ll or ll-RR (examples: en, sv, de, pt-BR)."
        )

    parts = value.split("-")
    if len(parts) == 1:
        return parts[0].lower()
    return f"{parts[0].lower()}-{parts[1].upper()}"


def load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"JSON root must be object: {path}")
    return data


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def list_languages(i18n_dir: Path) -> tuple[list[str], list[str]]:
    main_langs: set[str] = set()
    settings_langs: set[str] = set()

    for file_path in i18n_dir.glob("*.json"):
        name = file_path.name
        if name.startswith("settings."):
            code = name[len("settings.") : -len(".json")]
            try:
                settings_langs.add(normalize_lang_code(code))
            except ValueError:
                continue
        else:
            code = name[: -len(".json")]
            try:
                main_langs.add(normalize_lang_code(code))
            except ValueError:
                continue

    return sorted(main_langs), sorted(settings_langs)


def resolve_lang_file(i18n_dir: Path, lang: str, is_settings: bool) -> Path:
    file_name = f"settings.{lang}.json" if is_settings else f"{lang}.json"
    direct = i18n_dir / file_name
    if direct.exists():
        return direct

    candidates = []
    pattern = "settings.*.json" if is_settings else "*.json"
    for candidate in i18n_dir.glob(pattern):
        if is_settings:
            raw = candidate.name[len("settings.") : -len(".json")]
        else:
            if candidate.name.startswith("settings."):
                continue
            raw = candidate.stem
        try:
            canonical = normalize_lang_code(raw)
        except ValueError:
            continue
        if canonical == lang:
            candidates.append(candidate)

    if candidates:
        return sorted(candidates)[0]

    return direct


def merge_payload(
    source: Any,
    target: Any,
    fill_mode: str,
    overwrite_existing_values: bool,
    stats: MergeStats,
) -> Any:
    if isinstance(source, dict):
        merged: dict[str, Any] = {}
        target_dict = target if isinstance(target, dict) else {}
        for key, src_value in source.items():
            merged[key] = merge_payload(
                src_value,
                target_dict.get(key),
                fill_mode,
                overwrite_existing_values,
                stats,
            )

        for key, tgt_value in target_dict.items():
            if key not in merged:
                merged[key] = tgt_value

        return merged

    if isinstance(source, str):
        if isinstance(target, str) and target.strip() and not overwrite_existing_values:
            stats.reused += 1
            return target

        if isinstance(target, str) and overwrite_existing_values:
            stats.overwritten += 1
        else:
            stats.created += 1

        if fill_mode == "empty":
            return ""
        return source

    if target is None:
        return source

    if overwrite_existing_values:
        return source

    return target


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Create/update translation files under WebGui/i18n using a source language."
    )
    parser.add_argument("--to-lang", help="Target language code (ll or ll-RR), e.g. de or pt-BR")
    parser.add_argument(
        "--from-lang",
        default="en",
        help="Source language code (default: en)",
    )
    parser.add_argument(
        "--i18n-dir",
        default="WebGui/i18n",
        help="Path to i18n directory (default: WebGui/i18n)",
    )
    parser.add_argument(
        "--fill-mode",
        choices=["source", "empty"],
        default="source",
        help="How to initialize missing target values: source text or empty string",
    )
    parser.add_argument(
        "--overwrite-existing-values",
        action="store_true",
        help="Overwrite existing translated string values in target files",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Compute and report changes without writing files",
    )
    parser.add_argument(
        "--list-languages",
        action="store_true",
        help="List discovered languages in i18n files and exit",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    repo_root = Path(__file__).resolve().parents[1]
    i18n_dir = (repo_root / args.i18n_dir).resolve()

    if not i18n_dir.exists():
        raise FileNotFoundError(f"i18n directory not found: {i18n_dir}")

    main_langs, settings_langs = list_languages(i18n_dir)

    if args.list_languages:
        print("Discovered main languages:", ", ".join(main_langs) or "(none)")
        print("Discovered settings languages:", ", ".join(settings_langs) or "(none)")
        return 0

    if not args.to_lang:
        raise ValueError("--to-lang is required unless --list-languages is used")

    source_lang = normalize_lang_code(args.from_lang)
    target_lang = normalize_lang_code(args.to_lang)

    if source_lang == target_lang:
        raise ValueError("--from-lang and --to-lang must be different")

    from_main = resolve_lang_file(i18n_dir, source_lang, is_settings=False)
    from_settings = resolve_lang_file(i18n_dir, source_lang, is_settings=True)

    if not from_main.exists():
        raise FileNotFoundError(
            f"Source main translation file not found for '{source_lang}': {from_main}"
        )
    if not from_settings.exists():
        raise FileNotFoundError(
            f"Source settings translation file not found for '{source_lang}': {from_settings}"
        )

    to_main = i18n_dir / f"{target_lang}.json"
    to_settings = i18n_dir / f"settings.{target_lang}.json"

    source_main_payload = load_json(from_main)
    source_settings_payload = load_json(from_settings)
    target_main_payload = load_json(to_main) if to_main.exists() else {}
    target_settings_payload = load_json(to_settings) if to_settings.exists() else {}

    main_stats = MergeStats()
    settings_stats = MergeStats()

    merged_main = merge_payload(
        source_main_payload,
        target_main_payload,
        args.fill_mode,
        args.overwrite_existing_values,
        main_stats,
    )
    merged_settings = merge_payload(
        source_settings_payload,
        target_settings_payload,
        args.fill_mode,
        args.overwrite_existing_values,
        settings_stats,
    )

    print("Translation file rules:")
    print("- Language code format: ll or ll-RR")
    print("- Main filename: <lang>.json")
    print("- Settings filename: settings.<lang>.json")
    print()
    print(f"Source language: {source_lang}")
    print(f"Target language: {target_lang}")
    print(f"Source files: {from_main.name}, {from_settings.name}")
    print(f"Target files: {to_main.name}, {to_settings.name}")
    print()

    print("Main file merge stats:")
    print(f"- created strings: {main_stats.created}")
    print(f"- reused strings: {main_stats.reused}")
    print(f"- overwritten strings: {main_stats.overwritten}")

    print("Settings file merge stats:")
    print(f"- created strings: {settings_stats.created}")
    print(f"- reused strings: {settings_stats.reused}")
    print(f"- overwritten strings: {settings_stats.overwritten}")

    if args.dry_run:
        print("Dry-run mode: no files written.")
        return 0

    write_json(to_main, merged_main)
    write_json(to_settings, merged_settings)
    print("Wrote translation files successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
