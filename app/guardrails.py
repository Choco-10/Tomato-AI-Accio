import re
from typing import Any

from jsonschema import Draft202012Validator, SchemaError, ValidationError, validate

_AADHAAR = re.compile(r"(?<!\d)(?:\d{4}[ -]?){2}\d{4}(?!\d)")
_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b", re.IGNORECASE)
_EMAIL = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_PHONE = re.compile(r"(?<!\w)(?:\+?\d[\d(). -]{7,}\d)(?!\w)")


def redact_pii(text: str) -> str:
    text = _AADHAAR.sub("[AADHAAR_REDACTED]", text)
    text = _PAN.sub("[PAN_REDACTED]", text)
    text = _EMAIL.sub("[EMAIL_REDACTED]", text)
    return _PHONE.sub("[PHONE_REDACTED]", text)


def redact_messages(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    changed = False

    def clean(value: Any) -> Any:
        nonlocal changed
        if isinstance(value, str):
            result = redact_pii(value)
            changed = changed or result != value
            return result
        if isinstance(value, list):
            return [clean(item) for item in value]
        if isinstance(value, dict):
            return {key: clean(item) for key, item in value.items()}
        return value

    return [clean(message) for message in messages], changed


def enforce_blocked_topics(messages: list[dict[str, Any]], blocked_topics: list[str]) -> None:
    text = " ".join(str(message.get("content", "")) for message in messages).casefold()
    for topic in blocked_topics:
        normalized = topic.strip().casefold()
        if normalized and normalized in text:
            raise ValueError(f"Request blocked by team policy: topic '{topic}' is not allowed.")


def validate_json_schema(content: str, schema: dict[str, Any]) -> None:
    import json

    try:
        instance = json.loads(content)
        validate(instance=instance, schema=schema)
    except (json.JSONDecodeError, SchemaError, ValidationError) as exc:
        raise ValueError(f"Model output does not match the requested JSON Schema: {exc}") from exc


def validate_schema_definition(schema: dict[str, Any]) -> None:
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ValueError("The requested JSON Schema is invalid.") from exc
