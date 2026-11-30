"""Structured key=value logging on top of the standard library.

Usage:
    logger = logging.getLogger(__name__)
    logger.info("request_completed", extra=log_fields(status=200, duration_ms=12))

Only pass opaque identifiers and metadata. Never log message text, history, model
output, tokens, payment data or customer identifiers.
"""

import logging
import sys
import traceback
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType

# Set once per request by the correlation middleware and read by every log line.
correlation_id_var: ContextVar[str | None] = ContextVar("correlation_id", default=None)

_FIELDS_ATTRIBUTE = "structured_fields"
# Our own code: `where` lists only frames inside these package directories, never library
# frames. This package is always one; each service adds its own (register_code_package).
_CODE_PACKAGES: list[Path] = [Path(__file__).resolve().parent]
_MAX_WHERE_FRAMES = 4


def register_code_package(package_directory: Path) -> None:
    """Count a service package as our own code for `where` in error logs.

    Each service calls this from its package's __init__.py.
    """
    resolved = package_directory.resolve()
    if resolved not in _CODE_PACKAGES:
        _CODE_PACKAGES.append(resolved)


def log_fields(**fields: object) -> dict[str, dict[str, object]]:
    """Build the `extra` argument for a structured log call."""
    return {_FIELDS_ATTRIBUTE: fields}


class KeyValueFormatter(logging.Formatter):
    """Formats records as: ts=... level=... logger=... event=... key=value ..."""

    def format(self, record: logging.LogRecord) -> str:
        """Render the record as one line, adding the request's correlation ID when set.

        For exceptions only the exception type and `where` (the service's own code
        locations, innermost first) are written; never the message or the traceback,
        which can contain request data.
        """
        fields: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "event": record.getMessage(),
        }
        correlation_id = correlation_id_var.get()
        if correlation_id:
            fields["correlation_id"] = correlation_id
        fields.update(getattr(record, _FIELDS_ATTRIBUTE, {}))
        if record.exc_info:
            exception_type, _, exception_traceback = record.exc_info
            fields["exception"] = exception_type.__name__ if exception_type else "unknown"
            if where := _code_locations(exception_traceback):
                fields["where"] = where
        return " ".join(f"{key}={_format_value(value)}" for key, value in fields.items())


def _code_locations(exception_traceback: TracebackType | None) -> str | None:
    """Return where an exception happened in the service's own code, innermost first.

    Each location is "<package>/<file>.py:<line>:<function>", joined by commas, at most four.
    File names, line numbers and function names hold no request data, so they are safe
    to log; the exception message and local variables are never read.
    """
    if exception_traceback is None:
        return None
    locations = []
    for frame in reversed(traceback.extract_tb(exception_traceback)):
        path = Path(frame.filename).resolve()
        package = next((root for root in _CODE_PACKAGES if path.is_relative_to(root)), None)
        if package is None:
            continue
        relative = path.relative_to(package.parent).as_posix()
        locations.append(f"{relative}:{frame.lineno}:{frame.name}")
        if len(locations) == _MAX_WHERE_FRAMES:
            break
    return ",".join(locations) or None


def _format_value(value: object) -> str:
    """Render a value for key=value output, quoting and escaping it when needed.

    None becomes `null`. Empty values and values containing spaces, quotes, `=` or
    control whitespace are double-quoted so each line stays parseable.
    """
    text = "null" if value is None else str(value)
    if text == "" or any(character in text for character in ' "=\n\r\t'):
        escaped = text.replace("\\", "\\\\").replace('"', '\\"')
        escaped = escaped.replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
        return f'"{escaped}"'
    return text


def configure_logging(level: str) -> None:
    """Send all logging, including Uvicorn's, to stdout in key=value format.

    Also disables Uvicorn's access log (the service writes its own) and raises HTTP client
    libraries to WARNING so they do not log full request URLs.

    Args:
        level: Standard logging level name, such as "INFO".
    """
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(KeyValueFormatter())
    root_logger = logging.getLogger()
    root_logger.handlers = [handler]
    root_logger.setLevel(level)
    # Uvicorn's own loggers propagate to the root handler so all output shares one format.
    for uvicorn_logger_name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(uvicorn_logger_name)
        uvicorn_logger.handlers = []
        uvicorn_logger.propagate = True
    # The service writes its own sanitized request log (rezerv_common/http/request_context.py).
    # Uvicorn's access log would duplicate it and add client addresses.
    logging.getLogger("uvicorn.access").disabled = True
    # HTTP, LLM and MCP client libraries log full request URLs at INFO, and at DEBUG the
    # whole request and response: messages, prompts and tool results. Our adapters log
    # their own sanitized latency and status lines instead, so LOG_LEVEL=DEBUG never puts
    # customer or business data in the logs.
    for library_logger_name in ("httpx", "httpx2", "httpcore", "httpcore2", "anthropic", "mcp"):
        logging.getLogger(library_logger_name).setLevel(logging.WARNING)
