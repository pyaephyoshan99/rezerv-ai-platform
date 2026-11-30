"""Key-value log formatting: fields, correlation IDs and safe exception logging."""

import logging
import sys

from rezerv_common.structured_logging import (
    KeyValueFormatter,
    configure_logging,
    correlation_id_var,
    log_fields,
)
from whatsapp_ai.llm.prompt_templates import load_prompt


def format_record(message: str, *, exc_info=None, **fields: object) -> str:
    """Format one INFO record with the given fields the way the service's logs do."""
    record = logging.LogRecord(
        name="app.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=message,
        args=(),
        exc_info=exc_info,
    )
    for key, value in log_fields(**fields).items():
        setattr(record, key, value)
    return KeyValueFormatter().format(record)


def test_fields_are_rendered_as_key_value_pairs() -> None:
    line = format_record("request_completed", status=200, path="/health")

    assert "level=info" in line
    assert "event=request_completed" in line
    assert "status=200" in line
    assert "path=/health" in line


def test_correlation_id_is_attached_from_context() -> None:
    token = correlation_id_var.set("req_123")
    try:
        line = format_record("something_happened")
    finally:
        correlation_id_var.reset(token)

    assert "correlation_id=req_123" in line


def test_values_with_spaces_newlines_or_quotes_are_escaped() -> None:
    line = format_record("event", detail='a "quoted"\nvalue=x')

    assert 'detail="a \\"quoted\\"\\nvalue=x"' in line
    assert "\n" not in line


def test_exceptions_log_type_only_never_message_or_traceback() -> None:
    try:
        raise ValueError("customer said something private")
    except ValueError:
        line = format_record("unhandled_error", exc_info=sys.exc_info())

    assert "exception=ValueError" in line
    assert "private" not in line
    assert "Traceback" not in line


def test_exceptions_log_where_they_happened_in_app_code() -> None:
    try:
        load_prompt("no_such_prompt")
    except FileNotFoundError:
        line = format_record("unhandled_error", exc_info=sys.exc_info())

    assert "exception=FileNotFoundError" in line
    assert "where=whatsapp_ai/llm/prompt_templates.py:" in line
    assert ":load_prompt" in line
    # Only the service's own code: no test, library or standard-library frames.
    assert "tests/" not in line
    assert "pathlib" not in line
    assert "no_such_prompt" not in line  # The exception message is never logged.


def test_an_exception_outside_app_code_has_no_where() -> None:
    try:
        raise ValueError("boom")
    except ValueError:
        line = format_record("unhandled_error", exc_info=sys.exc_info())

    assert "where=" not in line


def test_debug_level_never_turns_on_library_request_logs() -> None:
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    try:
        configure_logging("DEBUG")

        # At DEBUG these libraries log whole prompts, messages and tool results.
        for name in ("anthropic", "mcp", "httpx", "httpx2", "httpcore", "httpcore2"):
            assert not logging.getLogger(f"{name}.client").isEnabledFor(logging.DEBUG)
            assert not logging.getLogger(name).isEnabledFor(logging.INFO)
    finally:
        root.handlers, root.level = saved_handlers, saved_level
