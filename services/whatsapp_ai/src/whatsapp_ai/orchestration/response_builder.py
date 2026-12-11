"""Turns a Decision into the gateway response and the next stored state (FR-07, FR-23).

Customer-facing AI text is assembled here. The framing is fixed copy; the body may be a
grounded LLM reply:
  [AI disclosure]                         <- first AI reply of an AI session only
  body or handoff text
  "Back to assistant" offer               <- handoffs the customer may leave
  STAFF instruction                       <- later handoffs and "not understood" replies

A session that starts with just a greeting gets one welcome message instead, whose
first line is the studio's opening line when it has one. The disclosure and the welcome
tell the customer to type STAFF; after that the STAFF line is added only where the AI
could not help (a handoff, or a message it did not understand), so ordinary answers do
not repeat it. STAFF works at any time either way.

A handoff the customer may leave (`offers_back_to_assistant`) also offers MENU and a
"Back to assistant" button, and saves when it did so (back_to_assistant_offered_at).
"""

from dataclasses import replace
from datetime import datetime, timedelta

from whatsapp_ai.localization.customer_copy import Copy, localized, weekday_name
from whatsapp_ai.models.decisions import Decision, DecisionKind, HandoffStyle, ReplyChoices
from whatsapp_ai.models.domain import (
    ConversationState,
    Intent,
    LanguageCode,
    MessageRole,
    SuppressionReason,
    WorkflowState,
)
from whatsapp_ai.models.requests import HistoryMessage, IncomingMessageRequest, PolicyContext
from whatsapp_ai.models.responses import (
    NO_ACTION,
    MessageResponse,
    ResponseChoiceOption,
    ResponseChoices,
    ResponseContent,
)
from whatsapp_ai.models.studio import StudioPolicy
from whatsapp_ai.orchestration.back_to_assistant import offers_back_to_assistant
from whatsapp_ai.orchestration.business_hours import (
    next_opening,
    team_is_replying,
)
from whatsapp_ai.orchestration.formatting import back_to_assistant_choices

# The longest text WhatsApp shows above tappable choices (an interactive message body);
# longer replies go out as plain text with their numbers only.
INTERACTIVE_TEXT_LIMIT = 1024


def is_new_ai_session(
    recent_messages: list[HistoryMessage], now: datetime, session_ttl: timedelta
) -> bool:
    """Whether this reply starts a new AI session and must carry the AI disclosure.

    New unless an AI message was delivered after the latest staff message, recently
    (within `session_ttl` of `now`).

    The gateway sends only delivered messages, so a vetoed AI reply never counts as
    having shown the disclosure.
    """
    for message in reversed(recent_messages):
        if message.role is MessageRole.STAFF:
            return True
        if message.role is MessageRole.AI and now - message.sent_at <= session_ttl:
            return False
    return True


def handoff_text(
    style: HandoffStyle,
    policy: StudioPolicy,
    policy_context: PolicyContext,
    language: LanguageCode,
    now: datetime,
) -> str:
    """Return the customer text of a handoff: the style's lead line and a follow-up line.

    The follow-up names when the team is back when it is not replying (the next opening,
    or the next start of the staff hours when the studio set them). While the team
    replies (`team_is_replying`, as in the conversation gate) it is added only for the
    neutral style, which has no lead line of its own.
    """
    lead = {
        HandoffStyle.STANDARD: localized(Copy.HANDOFF, language),
        HandoffStyle.CHECKOUT_LINK_PENDING: localized(Copy.CHECKOUT_LINK_UNAVAILABLE, language),
        HandoffStyle.LEAD_SAVED: localized(Copy.LEAD_SAVED, language),
        HandoffStyle.NEUTRAL: None,
    }[style]
    follow_up = _follow_up_line(policy, policy_context, language, now, always=lead is None)
    return "\n\n".join(part for part in (lead, follow_up) if part)


def _follow_up_line(
    policy: StudioPolicy,
    policy_context: PolicyContext,
    language: LanguageCode,
    now: datetime,
    always: bool,
) -> str | None:
    """Return when staff will follow up, or None while open and not required.

    With staff hours set, it is about the team: outside those hours the line names when
    the team is back. Otherwise it is about the studio's opening hours.

    Args:
        policy: The studio policy, for opening hours and timezone.
        policy_context: The gateway's policy context, for business_hours_state.
        language: The language of the line.
        now: The current time.
        always: Return the generic line even while the studio is open.
    """
    if team_is_replying(policy, policy_context, now):
        return localized(Copy.FOLLOW_UP_WHEN_AVAILABLE, language) if always else None
    staff_hours = policy.staff_hours
    opening = next_opening(policy, now, staff_hours)
    if opening is None:
        return localized(Copy.FOLLOW_UP_WHEN_AVAILABLE, language)
    # Only an opening derived from trusted hours is ever named.
    local_opening = opening.astimezone(policy.zone)
    when = f"{weekday_name(language, local_opening.weekday())} {local_opening:%H:%M}"
    copy = Copy.FOLLOW_UP_AT_OPENING if staff_hours is None else Copy.FOLLOW_UP_WHEN_TEAM_BACK
    return localized(copy, language, opening=when)


def build_response(
    decision: Decision,
    request: IncomingMessageRequest,
    policy: StudioPolicy,
    now: datetime,
    session_ttl: timedelta,
) -> tuple[MessageResponse, ConversationState]:
    """Return the gateway response and the state to save for a decision.

    The saved state takes the decision's language and the highest state_version seen.
    A suppressed decision becomes a no_action response; a reply or handoff becomes text
    with the disclosure (new session) or, where it helps, the STAFF line. A handoff the
    customer may leave gets the "Back to assistant" offer and button, and the saved state
    remembers when it was offered.
    """
    next_state = decision.next_state.model_copy(
        update={
            "language": decision.language,
            "highest_state_version": max(
                decision.next_state.highest_state_version, request.policy_context.state_version
            ),
        }
    )
    if offers_back_to_assistant(decision, request, policy):
        decision = replace(decision, choices=back_to_assistant_choices(decision.language))
        next_state = next_state.model_copy(update={"back_to_assistant_offered_at": now})
    if decision.kind is DecisionKind.SUPPRESSED:
        return _suppressed_response(decision, request, policy), next_state

    language = decision.language
    is_new_session = is_new_ai_session(request.recent_messages, now, session_ttl)
    text = _customer_text(decision, request, policy, now, is_new_session)
    needs_attention = decision.attention_reason is not None
    response = MessageResponse(
        conversation_id=request.conversation_id,
        correlation_id=request.correlation_id,
        state_version=request.policy_context.state_version,
        intents=list(decision.intents),
        language=language,
        response=ResponseContent(
            type="text",
            text=text,
            choices=_response_choices(decision, request, policy, now, is_new_session),
        ),
        workflow_state=next_state.workflow_state,
        requires_human=needs_attention,
        needs_attention=needs_attention,
        attention_reason=decision.attention_reason,
        ai_generated=True,
        disclosure_required=is_new_session,
        suppression_reason=None,
        marker_preference=policy.ai_marker,
        release_human_takeover=decision.release_human_takeover,
    )
    return response, next_state


def _response_choices(
    decision: Decision,
    request: IncomingMessageRequest,
    policy: StudioPolicy,
    now: datetime,
    is_new_session: bool,
) -> ResponseChoices | None:
    """Return a reply's tappable choices, or None when it has none or its text is too long.

    Their text gets the same opening, disclosure or STAFF line as the reply. A handoff has
    choices only for the "Back to assistant" button.
    """
    choices: ReplyChoices | None = decision.choices
    if decision.kind is DecisionKind.SUPPRESSED or choices is None:
        return None
    text = _customer_text(
        replace(decision, body=choices.text), request, policy, now, is_new_session
    )
    if len(text) > INTERACTIVE_TEXT_LIMIT:
        return None
    return ResponseChoices(
        style=choices.style,
        text=text,
        button_label=choices.button_label,
        options=[
            ResponseChoiceOption(
                id=option.choice_id, title=option.title, description=option.description
            )
            for option in choices.options
        ],
    )


def _customer_text(
    decision: Decision,
    request: IncomingMessageRequest,
    policy: StudioPolicy,
    now: datetime,
    is_new_session: bool,
) -> str:
    """Return the full text the customer receives for a reply or handoff.

    A new AI session starts with the AI disclosure, which already greets and contains the
    STAFF instruction; later handoffs and "not understood" replies end with the STAFF
    line (`_offers_staff`), after the "Back to assistant" offer when the handoff makes one
    (a handoff carries choices only for that button). A session that starts
    with a greeting gets one welcome message instead (`_welcome_text`), which is where the
    studio's opening line appears, so hello is never said twice.
    """
    language = decision.language
    if is_new_session and _is_greeting(decision):
        return _welcome_text(policy, language)
    body = (
        handoff_text(decision.handoff_style, policy, request.policy_context, language, now)
        if decision.kind is DecisionKind.HANDOFF
        else decision.body
    )
    parts: list[str] = []
    if is_new_session:
        parts.append(localized(Copy.DISCLOSURE, language, studio=policy.display_name))
    parts.append(body)
    if decision.kind is DecisionKind.HANDOFF and decision.choices is not None:
        parts.append(localized(Copy.BACK_TO_ASSISTANT_OFFER, language))
    if not is_new_session and _offers_staff(decision):
        parts.append(localized(Copy.STAFF_INSTRUCTION, language))
    return "\n\n".join(parts)


def _offers_staff(decision: Decision) -> bool:
    """Whether a later reply should repeat the STAFF line: the AI could not help.

    That is a handoff (including tool failures) or the "say it another way" reply to a
    message it did not understand.
    """
    return decision.kind is DecisionKind.HANDOFF or decision.intents[:1] == (Intent.UNKNOWN,)


def _is_greeting(decision: Decision) -> bool:
    """Whether the decision is the fixed reply to a message that is only a greeting."""
    return decision.kind is DecisionKind.REPLY and decision.intents[:1] == (Intent.GREETING,)


def _welcome_text(policy: StudioPolicy, language: LanguageCode) -> str:
    """Return the welcome for a session that starts with a greeting.

    The studio's own opening line, when it has one, replaces the first line. The welcome
    itself says it is Rezerv AI (the disclosure) and names the MENU and STAFF commands.
    """
    first_line = policy.opening_lines.get(language) or localized(
        Copy.WELCOME_LINE, language, studio=policy.display_name
    )
    return f"{first_line}\n\n{localized(Copy.WELCOME, language)}"


def _suppressed_response(
    decision: Decision, request: IncomingMessageRequest, policy: StudioPolicy
) -> MessageResponse:
    """Return the no_action response for a turn the AI stays silent on (gate or limit)."""
    return _no_action_response(
        request,
        language=decision.language,
        workflow_state=decision.next_state.workflow_state,
        suppression_reason=decision.suppression_reason,
        marker_preference=policy.ai_marker,
    )


def duplicate_in_progress_response(
    request: IncomingMessageRequest, state: ConversationState | None
) -> MessageResponse:
    """Return a no_action response for a message whose first attempt is still running.

    Args:
        request: The duplicate request.
        state: The stored conversation state, or None when there is none yet; it supplies
            the language and workflow state of the response.
    """
    return _no_action_response(
        request,
        language=state.language if state else None,
        workflow_state=state.workflow_state if state else ConversationState().workflow_state,
        suppression_reason=SuppressionReason.DUPLICATE_IN_PROGRESS,
        marker_preference=None,
    )


def _no_action_response(
    request: IncomingMessageRequest,
    *,
    language: LanguageCode | None,
    workflow_state: WorkflowState,
    suppression_reason: SuppressionReason | None,
    marker_preference: str | None,
) -> MessageResponse:
    """Return a silent response: no text, not AI generated, no staff attention."""
    return MessageResponse(
        conversation_id=request.conversation_id,
        correlation_id=request.correlation_id,
        state_version=request.policy_context.state_version,
        intents=[],
        language=language,
        response=NO_ACTION,
        workflow_state=workflow_state,
        requires_human=False,
        needs_attention=False,
        attention_reason=None,
        ai_generated=False,
        disclosure_required=False,
        suppression_reason=suppression_reason,
        marker_preference=marker_preference,
    )
