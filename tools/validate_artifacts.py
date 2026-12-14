#!/usr/bin/env python3
"""Валидация артефактов QA-агента по JSON-схемам из templates/.

Проверяет артефакты в artifacts/ на соответствие схемам (JSON Schema 2020-12)
без внешних зависимостей: поддерживаются $ref, type, required, properties,
additionalProperties, items, enum, const, pattern, minItems/maxItems,
minLength/maxLength, minimum/maximum, minProperties.

Использование:
    python3 tools/validate_artifacts.py                  # все артефакты в artifacts/** (включая artifacts/<run_id>/)
    python3 tools/validate_artifacts.py <file|dir> [...]  # только указанные файлы или директория запуска

Код возврата: 0 — все артефакты валидны, 1 — есть ошибки или файл не распознан.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts"
TEMPLATES = ROOT / "templates"

# имя файла артефакта (в artifacts/<run_id>/) -> файл схемы
SCHEMAS = {
    "requirements.json": "requirements-schema.json",
    "req-review.json": "requirements-review-schema.json",
    "jira-tasks.json": "jira-tasks-schema.json",
    "qase-test-model.json": "qase-test-model-schema.json",
}
# устаревшие плоские имена artifacts/<name>-<page>-<ts>.json
LEGACY_PREFIXES = {
    "requirements-": "requirements-schema.json",
    "req-review-": "requirements-review-schema.json",
    "jira-tasks-": "jira-tasks-schema.json",
    "qase-test-model-": "qase-test-model-schema.json",
}

TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "integer": int,
    "number": (int, float),
    "null": type(None),
}


def check_type(value, expected) -> bool:
    if isinstance(expected, list):
        return any(check_type(value, item) for item in expected)
    py_type = TYPES.get(expected)
    if py_type is None:
        return True
    if expected in ("integer", "number") and isinstance(value, bool):
        return False
    return isinstance(value, py_type)


def resolve_ref(root: dict, ref: str):
    if not ref.startswith("#/"):
        raise ValueError(f"неподдерживаемая ссылка $ref: {ref}")
    node = root
    for part in ref[2:].split("/"):
        node = node[part.replace("~1", "/").replace("~0", "~")]
    return node


def validate(value, schema: dict, root: dict, path: str, errors: list[str]) -> None:
    schema = resolve_ref(root, schema["$ref"]) if "$ref" in schema else schema

    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: ожидалось const={schema['const']!r}, получено {value!r}")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: значение {value!r} не входит в {schema['enum']}")
    if "type" in schema and not check_type(value, schema["type"]):
        errors.append(f"{path}: тип {type(value).__name__} не соответствует {schema['type']}")
        return

    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: длина {len(value)} < {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path}: длина {len(value)} > {schema['maxLength']}")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errors.append(f"{path}: {value[:60]!r} не соответствует {schema['pattern']}")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: {value} < minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: {value} > maximum {schema['maximum']}")

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: элементов {len(value)} < minItems {schema['minItems']}")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: элементов {len(value)} > maxItems {schema['maxItems']}")
        if "items" in schema:
            for index, item in enumerate(value):
                validate(item, schema["items"], root, f"{path}[{index}]", errors)

    if isinstance(value, dict):
        if "minProperties" in schema and len(value) < schema["minProperties"]:
            errors.append(f"{path}: свойств {len(value)} < minProperties {schema['minProperties']}")
        for required in schema.get("required", []):
            if required not in value:
                errors.append(f"{path}: отсутствует обязательное поле '{required}'")
        properties = schema.get("properties", {})
        additional = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in properties:
                validate(item, properties[key], root, f"{path}.{key}", errors)
            elif additional is False:
                errors.append(f"{path}: лишнее поле '{key}'")
            elif isinstance(additional, dict):
                validate(item, additional, root, f"{path}.{key}", errors)


def schema_for(path: Path) -> Path | None:
    if path.name in SCHEMAS:
        return TEMPLATES / SCHEMAS[path.name]
    for prefix, schema in LEGACY_PREFIXES.items():
        if path.name.startswith(prefix):
            return TEMPLATES / schema
    return None


def validate_file(path: Path) -> list[str]:
    schema_path = schema_for(path)
    if schema_path is None:
        return [f"{path.name}: имя не соответствует ни одному шаблону артефакта"]
    if not schema_path.exists():
        return [f"{path.name}: не найдена схема {schema_path.relative_to(ROOT)}"]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [f"{path.name}: некорректный JSON — {exc}"]
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    errors: list[str] = []
    validate(data, schema, schema, "$", errors)
    return [f"{path.name}: {e}" for e in errors]


def main(argv: list[str]) -> int:
    if argv:
        targets = []
        for arg in argv:
            path = Path(arg).resolve()
            if path.is_dir():
                targets.extend(sorted(p for p in path.rglob("*.json") if schema_for(p)))
            else:
                targets.append(path)
    else:
        targets = sorted(p for p in ARTIFACTS.rglob("*.json") if schema_for(p))

    if not targets:
        print("Не найдено артефактов для проверки в artifacts/")
        return 1

    total = 0
    for path in targets:
        errors = validate_file(path)
        total += len(errors)
        status = "OK" if not errors else f"{len(errors)} ошибок"
        try:
            display = str(path.relative_to(ARTIFACTS))
        except ValueError:
            display = str(path)
        print(f"{display:52s} vs {schema_for(path).name if schema_for(path) else '-':34s} {status}")
        for error in errors:
            print(f"   - {error}")

    print()
    print(f"Проверено файлов: {len(targets)}, ошибок: {total}")
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
