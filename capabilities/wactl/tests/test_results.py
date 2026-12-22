from wactl.results import Message


def test_message_text_is_bounded_and_marks_truncation() -> None:
    message = Message.from_raw({"text": "x" * 4001, "time": None, "sender": None})
    assert len(message.text) == 4000
    assert message.truncated is True
