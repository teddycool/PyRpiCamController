# Translation Tool

Use `tools/i18n_translation_tool.py` to create or update a new language pack under `WebGui/i18n`.

## Rules enforced

- Language code format: `ll` or `ll-RR`
  - Examples: `en`, `sv`, `de`, `pt-BR`
- Main translation filename: `<lang>.json`
- Settings translation filename: `settings.<lang>.json`
- Register active languages and their display names/locales in `WebGui/languages.json`.

## Typical usage

Dry-run from English to German (default source is English):

```bash
python3 tools/i18n_translation_tool.py --to-lang de --dry-run
```

Create files from English source text:

```bash
python3 tools/i18n_translation_tool.py --to-lang de
```

Use Swedish as source language:

```bash
python3 tools/i18n_translation_tool.py --from-lang sv --to-lang no
```

Create blank target values (instead of copying source text):

```bash
python3 tools/i18n_translation_tool.py --to-lang de --fill-mode empty
```

Overwrite existing translated strings:

```bash
python3 tools/i18n_translation_tool.py --to-lang de --overwrite-existing-values
```

List currently discovered languages:

```bash
python3 tools/i18n_translation_tool.py --list-languages
```

## Notes

- The tool merges from source structure and keeps existing target keys not present in source.
- By default, existing non-empty target strings are preserved.
- To activate a new locale, create both catalog files and add its code, display name, and date/time locale to `WebGui/languages.json`.
- After creating a new language, run the audit script:

```bash
python3 tools/i18n_audit.py
```
