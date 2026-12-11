"""Studio policy from the Rezerv MCP server's get_studio_profile tool (FR-19).

Used when STUDIO_CONFIG_SOURCE=mcp. The profile (hours, locations, FAQ, AI rules) is
validated into `StudioPolicy`; an invalid profile makes the source unavailable rather
than guessing.

Provisional (D-05): the server answers an unknown studio with a tool error, which is
read as "no such studio" (the gateway then gets 403 studio_not_authorized). Any other
failure, such as a timeout or a schema mismatch, makes the source unavailable (503).
"""

import logging

from pydantic import ValidationError

from rezerv_common.structured_logging import log_fields
from whatsapp_ai.integrations.business_tools import BusinessToolError, BusinessToolErrorKind
from whatsapp_ai.integrations.mcp_client import ApprovedTool, McpClient
from whatsapp_ai.integrations.studio_config import StudioConfigUnavailableError
from whatsapp_ai.models.domain import has_prewritten_text
from whatsapp_ai.models.studio import StudioPolicy

logger = logging.getLogger(__name__)


class McpStudioConfigProvider:
    """`StudioConfigProvider` over the approved get_studio_profile tool.

    Args:
        client: The MCP client that makes the calls.
        profile_tool: The approved get_studio_profile contract.
    """

    def __init__(self, client: McpClient, profile_tool: ApprovedTool) -> None:
        self._client = client
        self._tool = profile_tool

    async def get_policy(self, studio_id: str, *, refresh: bool = False) -> StudioPolicy | None:
        """Return the studio's policy, or None for an unknown studio.

        Every call asks the server, so `refresh` changes nothing here.

        Raises:
            StudioConfigUnavailableError: When the server cannot be reached, or returns an
                invalid profile or another studio's profile.
        """
        try:
            profile = await self._client.call_tool(self._tool, {"business_id": studio_id})
        except BusinessToolError as error:
            if error.kind is BusinessToolErrorKind.TOOL_ERROR:
                return None
            raise StudioConfigUnavailableError from None
        return _policy_from_profile(studio_id, profile)

    async def is_available(self) -> bool:
        """Whether the server lists the approved get_studio_profile tool unchanged."""
        return await self._client.catalog_is_verified([self._tool])


def _policy_from_profile(studio_id: str, profile: dict) -> StudioPolicy:
    """Validate a studio profile into a policy.

    Opening lines in languages without prewritten text are dropped (the policy keeps one
    per prewritten language).

    Raises:
        StudioConfigUnavailableError: When the profile is invalid or for another studio.
    """
    raw_opening_lines = profile.get("opening_lines") or {}
    if not isinstance(raw_opening_lines, dict):
        logger.warning("studio_profile_invalid", extra=log_fields(studio_id=studio_id, problems=1))
        raise StudioConfigUnavailableError
    opening_lines = {
        language: line
        for language, line in raw_opening_lines.items()
        if has_prewritten_text(language)
    }
    try:
        policy = StudioPolicy.model_validate({**profile, "opening_lines": opening_lines})
    except ValidationError as error:
        logger.warning(
            "studio_profile_invalid",
            extra=log_fields(studio_id=studio_id, problems=error.error_count()),
        )
        raise StudioConfigUnavailableError from None
    if policy.studio_id != studio_id:
        logger.warning("studio_profile_cross_tenant", extra=log_fields(studio_id=studio_id))
        raise StudioConfigUnavailableError
    return policy
