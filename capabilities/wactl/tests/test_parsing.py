from wactl.parsing import (
    is_phone_query,
    normalize_phone,
    parse_message_meta,
    parse_unread_count,
)


def test_parse_message_meta_preserves_whatsapp_local_time() -> None:
    assert parse_message_meta("[14:23, 13.07.2026] Anna: ") == (
        "14:23, 13.07.2026",
        "Anna",
    )
    assert parse_message_meta(None) == (None, None)
    assert parse_message_meta("unexpected") == (None, None)


def test_phone_query_detection_and_normalization() -> None:
    assert is_phone_query("+49 157 1234 5678")
    assert is_phone_query("(030) 123456")
    assert not is_phone_query("Anna")
    assert normalize_phone("+49 157 1234 5678") == "4915712345678"


def test_unread_count_handles_localized_labels_and_missing_number() -> None:
    assert parse_unread_count("3 unread") == 3
    assert parse_unread_count("unread messages") == 1
    assert parse_unread_count(None) == 1
