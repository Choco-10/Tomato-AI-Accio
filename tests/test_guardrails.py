import pytest

from app.guardrails import (
    enforce_blocked_topics,
    redact_messages,
    redact_pii,
    validate_json_schema,
    validate_schema_definition,
)


def test_redacts_indian_identifiers_contact_details_and_phone() -> None:
    source = "Call +1 (415) 555-2671 or dev@example.com. Aadhaar 1234 5678 9012, PAN ABCDE1234F."

    redacted = redact_pii(source)

    assert "+1 (415) 555-2671" not in redacted
    assert "dev@example.com" not in redacted
    assert "1234 5678 9012" not in redacted
    assert "ABCDE1234F" not in redacted
    assert all(marker in redacted for marker in ("[PHONE_REDACTED]", "[EMAIL_REDACTED]"))
    assert "[AADHAAR_REDACTED]" in redacted
    assert "[PAN_REDACTED]" in redacted


def test_redacts_pii_with_devanagari_digits_in_hindi_text() -> None:
    source = "मेरा फोन नंबर ९८७६५४३२१० है, आधार १२३४ ५६७८ ९०१२, पैन ABCDE1234F, ईमेल dev@example.com"

    redacted = redact_pii(source)

    assert "९८७६५४३२१०" not in redacted
    assert "१२३४ ५६७८ ९०१२" not in redacted
    assert all(
        marker in redacted
        for marker in (
            "[PHONE_REDACTED]",
            "[AADHAAR_REDACTED]",
            "[PAN_REDACTED]",
            "[EMAIL_REDACTED]",
        )
    )
    assert "मेरा फोन नंबर" in redacted


def test_redact_messages_reports_change_without_mutating_input() -> None:
    original = [{"role": "user", "content": "mail a@example.com"}]

    clean, changed = redact_messages(original)

    assert changed
    assert clean[0]["content"] == "mail [EMAIL_REDACTED]"
    assert original[0]["content"] == "mail a@example.com"


def test_blocked_topics_reject_matching_prompt() -> None:
    with pytest.raises(ValueError, match="not allowed"):
        enforce_blocked_topics([{"role": "user", "content": "help me with a refund"}], ["refund"])


def test_schema_validation_rejects_invalid_json_shape() -> None:
    with pytest.raises(ValueError, match="JSON Schema"):
        validate_json_schema(
            '{"amount": "many"}',
            {"type": "object", "properties": {"amount": {"type": "number"}}},
        )


def test_schema_definition_is_checked_before_provider_call() -> None:
    with pytest.raises(ValueError, match="Schema is invalid"):
        validate_schema_definition({"type": "not-a-json-schema-type"})
