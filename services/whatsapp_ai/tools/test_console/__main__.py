"""Starts the test console on this machine only.

    uv run --group console python -m services.whatsapp_ai.tools.test_console

The WhatsApp AI must already be running (e.g. `docker compose up`).
"""

import os

# Before Gradio is imported: no usage data leaves the machine.
os.environ["GRADIO_ANALYTICS_ENABLED"] = "False"

from services.whatsapp_ai.tools.test_console.console_ui import build_console
from services.whatsapp_ai.tools.test_console.fake_gateway import FakeGateway
from services.whatsapp_ai.tools.test_console.settings import ConsoleSettings


def main() -> None:
    """Read the settings and serve the console on 127.0.0.1 until stopped."""
    settings = ConsoleSettings()
    token = settings.internal_api_token.get_secret_value() if settings.internal_api_token else ""
    gateway = FakeGateway(settings.test_console_api_url, token or None)
    console = build_console(gateway)
    # Localhost only and no public share link: this is an internal tool.
    console.launch(server_name="127.0.0.1", server_port=settings.test_console_port, share=False)


if __name__ == "__main__":
    main()
