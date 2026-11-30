"""Settings rules shared by every service."""

# Shortest accepted service-to-service bearer token.
MINIMUM_API_TOKEN_LENGTH = 32


class ConfigurationError(Exception):
    """Raised when settings are invalid. The message never contains setting values."""
