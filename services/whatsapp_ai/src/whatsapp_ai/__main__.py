"""Production entry point: `python -m whatsapp_ai`.

Runs Uvicorn with the host and port from validated settings. Invalid configuration
stops the process with a one-line message before it binds a port.
"""

import sys

import uvicorn

from whatsapp_ai.config import ConfigurationError


def main() -> None:
    """Load the app and serve it with Uvicorn until the process is stopped.

    Exits with the configuration error message instead of a traceback when settings
    are invalid. Uvicorn's access log and logging config are turned off so all output
    goes through the service's own key=value logging.
    """
    try:
        # Imported here so a configuration error becomes a clean exit, not a traceback.
        from whatsapp_ai.main import create_app

        app = create_app()
    except ConfigurationError as error:
        sys.exit(str(error))

    settings = app.state.settings
    uvicorn.run(
        app,
        host=settings.app_host,
        port=settings.app_port,
        access_log=False,
        log_config=None,
        # No "Server: uvicorn" header: nothing to fingerprint (review SEC-11).
        server_header=False,
        # On SIGTERM, let in-flight decisions finish before the process exits.
        timeout_graceful_shutdown=int(settings.ai_request_timeout_seconds) + 5,
    )


if __name__ == "__main__":
    main()
