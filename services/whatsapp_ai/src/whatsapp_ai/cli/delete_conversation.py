r"""Operator command: delete everything stored for one conversation (FR-25).

    python -m whatsapp_ai.cli.delete_conversation \
        --studio-id studio_101 --channel whatsapp --conversation-id conv_8f3a2c

This is a command, not an HTTP route, because the service may only expose its three
reactive routes (FR-22). Pending approval in docs/decisions-and-open-questions.md, D-17.
"""

import argparse
import asyncio
import sys

from whatsapp_ai.config import ConfigurationError, load_settings
from whatsapp_ai.models.domain import Channel, ConversationKey
from whatsapp_ai.storage.store_factory import open_conversation_store


async def delete_conversation(key: ConversationKey) -> None:
    """Open the configured store, delete the conversation's data and close the store.

    Raises:
        ConfigurationError: Settings are invalid or DATABASE_URL is not set.
    """
    settings = load_settings()
    store = await open_conversation_store(settings)
    if store is None:
        raise ConfigurationError("DATABASE_URL is not configured")
    try:
        await store.delete_conversation(key)
    finally:
        await store.close()


def main(arguments: list[str] | None = None) -> None:
    """Parse the command-line arguments and delete the conversation they name.

    Args:
        arguments: Command-line arguments without the program name; None reads `sys.argv`.

    Exits with the error message when configuration is invalid.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--studio-id", required=True, help="the business_id the gateway sends for this studio"
    )
    parser.add_argument("--channel", required=True, choices=[channel.value for channel in Channel])
    parser.add_argument("--conversation-id", required=True)
    parsed = parser.parse_args(arguments)

    key = ConversationKey(parsed.studio_id, Channel(parsed.channel), parsed.conversation_id)
    try:
        asyncio.run(delete_conversation(key))
    except ConfigurationError as error:
        sys.exit(str(error))
    print("Conversation data deleted.")


if __name__ == "__main__":
    main()
