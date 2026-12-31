"""Write the TypeScript types of our API to frontend/src/api/schema.ts (D-035).

The input is the OpenAPI schema of the real app: a description of every request and reply
that FastAPI makes from our code. No network, no model. Run it with `make api-types`;
backend/tests/unit/test_api_types.py fails when the file is out of date.
"""

from __future__ import annotations

import json
from typing import Any

from app.corpus.manifest import REPO_ROOT
from app.main import app

TYPES_PATH = REPO_ROOT / "frontend" / "src" / "api" / "schema.ts"
HEADER = """\
// Generated from the backend by `make api-types`. Do not edit.
// A backend test fails when this file and the API differ.
"""
PRIMITIVES = {
    "string": "string",
    "integer": "number",
    "number": "number",
    "boolean": "boolean",
    "null": "null",
}
Schema = dict[str, Any]


def ts_type(schema: Schema) -> str:
    """One schema as a TypeScript type. An unknown kind is an error, never a guess."""
    if ref := schema.get("$ref"):
        return str(ref).rsplit("/", 1)[-1]
    if options := schema.get("anyOf"):
        return " | ".join(ts_type(o) for o in options)
    if values := schema.get("enum"):
        return " | ".join(json.dumps(v) for v in values)
    kind = schema.get("type")
    if kind in PRIMITIVES:
        return PRIMITIVES[kind]
    if kind == "array":
        return f"Array<{ts_type(schema['items'])}>"
    if kind == "object" and "properties" in schema:
        required = schema.get("required", [])
        fields = [
            f"  {name}{'' if name in required else '?'}: {ts_type(field)};\n"
            for name, field in schema["properties"].items()
        ]
        return "{\n" + "".join(fields) + "}"
    if kind == "object" and isinstance(schema.get("additionalProperties"), dict):
        return f"Record<string, {ts_type(schema['additionalProperties'])}>"
    raise ValueError(f"no TypeScript type for {schema}")


def _json_schema(part: Schema) -> Schema:
    schema: Schema = part["content"]["application/json"]["schema"]
    return schema


def render(openapi: Schema) -> str:
    named: dict[str, Schema] = dict(openapi["components"]["schemas"])
    endpoints = []
    for path, methods in openapi["paths"].items():
        for method, operation in methods.items():
            body = "null"
            if "requestBody" in operation:
                schema = _json_schema(operation["requestBody"])
                body = schema["title"]
                named[body] = schema
            if operation.get("parameters"):
                raise ValueError(f"{path}: parameters are not supported yet")
            replies = {code: ts_type(_json_schema(r)) for code, r in operation["responses"].items()}
            errors = {t for code, t in replies.items() if code != "200"}
            codes = " | ".join(code for code in replies if code != "200")
            endpoints.append(
                f'  "{method.upper()} {path}": {{\n'
                f"    body: {body};\n"
                f"    ok: {replies['200']};\n"
                f"    error: {' | '.join(sorted(errors))};\n"
                f"    errorStatus: {codes};\n"
                "  };\n"
            )
    types = [f"export type {name} = {ts_type(named[name])};\n" for name in sorted(named)]
    return "\n".join([HEADER, *types, "export type Endpoints = {\n" + "".join(endpoints) + "};\n"])


if __name__ == "__main__":
    TYPES_PATH.write_text(render(app.openapi()), encoding="utf-8")
    print(f"wrote {TYPES_PATH.relative_to(REPO_ROOT)}")
