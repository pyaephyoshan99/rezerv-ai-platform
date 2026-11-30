"""When the AI must stay silent (FR-20).

The gateway owns ownership state; this module only applies it, in a fixed order.
"""

from datetime import datetime, timedelta

from whatsapp_ai.models.domain import ConversationState, MessageRole, SuppressionReason
from whatsapp_ai.models.requests import HistoryMessage, PolicyContext
from whatsapp_ai.models.studio import AiMode, StudioPolicy
from whatsapp_ai.orchestration.business_hours import team_is_replying

# Silences meaning staff own the conversation, so a pending AI step must not survive them.
STAFF_OWNERSHIP_REASONS = frozenset({SuppressionReason.HUMAN_TAKEOVER, SuppressionReason.AI_PAUSED})


def ownership_changed_since_last_turn(
    context: PolicyContext, stored_state: ConversationState | None
) -> bool:
    """Whether ownership changed since the AI last saw this conversation.

    True when the gateway's state_version (its counter of ownership changes) moved on
    since the AI last saw this conversation, for example after a staff hand-back.
    """
    return stored_state is not None and context.state_version > stored_state.highest_state_version


def staff_reply_is_overdue(
    policy: StudioPolicy,
    received_at: datetime,
    recent_messages: list[HistoryMessage],
    now: datetime,
) -> bool:
    """Whether the team let this message wait past the studio's backup time.

    True when the studio set `staff_backup_minutes`, the message arrived at least that
    long ago, and no staff message came after it. The gateway sends the message once the
    wait is over (docs/ai-agent-settings.md).
    """
    if policy.staff_backup_minutes is None:
        return False
    if now - received_at < timedelta(minutes=policy.staff_backup_minutes):
        return False
    return not any(
        message.role is MessageRole.STAFF and message.sent_at >= received_at
        for message in recent_messages
    )


def evaluate_conversation_gate(
    context: PolicyContext,
    stored_state: ConversationState | None,
    policy: StudioPolicy,
    now: datetime,
    staff_reply_overdue: bool = False,
) -> SuppressionReason | None:
    """Return why the AI must not reply, or None when it may.

    Checks run in a fixed order and the first match wins: stale state_version, human
    takeover, AI paused, AI not allowed, AI mode off, then staff hours or active staff for
    the off-hours modes. Those last two step aside when `staff_reply_overdue`
    (`staff_reply_is_overdue`), so the AI backs up a team that did not answer in time.
    """
    highest_seen = stored_state.highest_state_version if stored_state else 0
    if context.state_version < highest_seen:
        return SuppressionReason.STALE_STATE_VERSION
    if context.human_takeover:
        return SuppressionReason.HUMAN_TAKEOVER
    if context.ai_paused or (context.pause_until is not None and context.pause_until > now):
        return SuppressionReason.AI_PAUSED
    if not context.ai_allowed:
        return SuppressionReason.AI_NOT_ALLOWED
    if policy.ai_mode is AiMode.OFF:
        return SuppressionReason.AI_MODE_OFF
    if staff_reply_overdue:
        return None
    if policy.ai_mode is AiMode.OFF_HOURS and team_is_replying(policy, context, now):
        return SuppressionReason.STAFF_HOURS
    if (
        policy.ai_mode is AiMode.OFF_HOURS_AND_IDLE
        and context.staff_active
        and team_is_replying(policy, context, now)
    ):
        return SuppressionReason.STAFF_ACTIVE
    return None
