"""Where the test console finds the service. Read from the environment or the service's .env."""

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from whatsapp_ai.config import SETTINGS_FILE


class ConsoleSettings(BaseSettings):
    """The service URL and token the console calls, and the port it listens on."""

    model_config = SettingsConfigDict(env_file=SETTINGS_FILE, extra="ignore")

    # Docker Compose publishes the service on 8001.
    test_console_api_url: str = "http://localhost:8001"
    # The same token the gateway uses; empty when INTERNAL_API_AUTH_MODE=disabled.
    internal_api_token: SecretStr | None = None
    test_console_port: int = 7860
