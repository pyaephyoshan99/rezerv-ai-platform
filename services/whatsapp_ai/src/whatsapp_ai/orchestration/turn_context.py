"""Everything one message turn needs, plus helpers that build decisions consistently."""

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from whatsapp_ai.integrations.business_tools import BusinessTools
from whatsapp_ai.llm.reply_generator import GroundedReplyGenerator, ReplyDraft, ReplyRequest
from whatsapp_ai.localization.customer_copy import Copy
from whatsapp_ai.models.business import BusinessOperation, TrustedFact
from whatsapp_ai.models.decisions import Decision, DecisionKind, HandoffStyle, ReplyChoices
from whatsapp_ai.models.domain import (
    AttentionReason,
    ChoicePurpose,
    ConversationState,
    Intent,
    Language,
    LanguageCode,
    SuppressionReason,
    WorkflowState,
)
from whatsapp_ai.models.requests import IncomingMessageRequest
from whatsapp_ai.models.studio import AllowedAction, Audience, ReplyLanguage, StudioPolicy
from whatsapp_ai.orchestration.business_writes import WriteTracker
from whatsapp_ai.orchestration.formatting import list_choices, numbered_list

MENU_CHOICE_TTL = timedelta(minutes=15)
WORKFLOW_CHOICE_TTL = timedelta(minutes=10)
MAX_OFFERED_CHOICES = 9  # Keeps every choice a single digit.


@dataclass(frozen=True)
class FeatureFlags:
    """Switches that allow the AI to change business data; all off by default.

    Attributes:
        booking_writes: Allow creating bookings.
        cancellation_writes: Allow cancelling bookings.
        credit_checkout: Allow issuing credit checkout links.
        lead_capture: Allow saving unverified senders as studio leads.
    """

    booking_writes: bool = False
    cancellation_writes: bool = False
    credit_checkout: bool = False
    lead_capture: bool = False


@dataclass(frozen=True)
class TurnContext:
    """Everything one message turn needs, immutable; nodes pass on updated copies.

    Attributes:
        request: The inbound gateway request.
        policy: The trusted studio policy.
        state: The conversation state as the turn currently sees it.
        text: The normalized customer text.
        language: The language to reply in.
        now: The time the turn started (UTC).
        business_tools: The business tools client, or None when none are configured.
        flags: Feature flags for business writes.
        booking_horizon_days: How many days ahead a requested class date may be.
        llm_limit: Why this message may not call the LLM (rate_limited or
            llm_budget_exceeded), or None when it may. Checked before classification.
        reply_writer: Writes grounded explanations (`written_reply`); set by the
            conversation graph, None when replies must not be written by the LLM.
        writes: The business writes of this turn that may have happened, shared by every
            copy of the context (`business_writes.py`).
    """

    request: IncomingMessageRequest
    policy: StudioPolicy
    state: ConversationState
    text: str  # Normalized customer text.
    language: LanguageCode
    now: datetime
    business_tools: BusinessTools | None
    flags: FeatureFlags
    booking_horizon_days: int
    llm_limit: SuppressionReason | None = None
    reply_writer: GroundedReplyGenerator | None = None
    writes: WriteTracker = field(default_factory=WriteTracker)

    @property
    def studio_id(self) -> str:
        """The studio this message belongs to (the request's business_id)."""
        return self.request.business_id

    @property
    def customer_id(self) -> str | None:
        """The Rezerv customer id from the gateway, or None when unknown."""
        return self.request.customer.rezerv_customer_id

    @property
    def is_verified_customer(self) -> bool:
        """Whether the gateway verified the sender as a known customer."""
        return self.request.customer.customer_verified

    @property
    def may_share_information(self) -> bool:
        """Whether this sender may get studio information (schedule, prices, hours, FAQ).

        Public studio information needs the FAQ action, and a verified sender unless the
        studio answers everyone (or, without an audience setting, allows public FAQ for
        unverified senders).
        """
        policy = self.policy
        if not policy.allows(AllowedAction.FAQ):
            return False
        if self.is_verified_customer or policy.audience is Audience.EVERYONE:
            return True
        return policy.audience is None and policy.public_faq_for_unverified

    @property
    def studio_local_now(self) -> datetime:
        """The turn time in the studio's timezone."""
        return self.now.astimezone(self.policy.zone)

    def failure_reason(self) -> AttentionReason:
        """Return the handoff reason for a turn that failed (a tool error or the deadline).

        write_outcome_unknown when a business write of this turn may have happened, so staff
        check Rezerv before replying; tool_failure otherwise.
        """
        if self.writes.outcome_unknown:
            return AttentionReason.WRITE_OUTCOME_UNKNOWN
        return AttentionReason.TOOL_FAILURE

    def with_language(self, language: LanguageCode) -> "TurnContext":
        """Return a copy that replies in another language; English when the studio says so."""
        if self.policy.reply_language is ReplyLanguage.ENGLISH:
            language = Language.ENGLISH
        return replace(self, language=language)

    def with_state(self, state: ConversationState) -> "TurnContext":
        """Return a copy with a different conversation state."""
        return replace(self, state=state)

    def supports_all(self, *operations: BusinessOperation) -> bool:
        """Whether business tools support every given operation.

        True when no operation is needed (hours, location and FAQ come from the studio
        policy), even while no business tools are configured.
        """
        tools = self.business_tools
        return all(tools is not None and tools.supports(operation) for operation in operations)

    def action_blocker(
        self,
        action: AllowedAction,
        flag_enabled: bool,
        operations: tuple[BusinessOperation, ...],
    ) -> AttentionReason | None:
        """Return why this customer cannot use a business action through the AI, or None.

        The one rule every write workflow (book, cancel, buy credits) follows: lead_pending
        for an unverified sender; unsupported_request when the studio has not allowed the
        action, its feature flag is off, or the business tools lack an operation it needs.

        Args:
            action: The studio permission the action needs.
            flag_enabled: Whether the action's feature flag is on.
            operations: The business operations the action calls.
        """
        if not self.is_verified_customer:
            return AttentionReason.LEAD_PENDING
        if not self.policy.allows(action) or not flag_enabled or not self.supports_all(*operations):
            return AttentionReason.UNSUPPORTED_REQUEST
        return None

    async def written_reply(
        self, intents: tuple[Intent, ...], facts: list[TrustedFact]
    ) -> str | None:
        """Return a short reply the LLM writes from these facts, or None.

        The one place a grounded LLM reply is requested (today's date is always added as a
        fact): answers to information questions
        and the workflows' explanations ("you're already booked", "nothing on that date"),
        in the customer's language. The grounding guard checks the reply against `facts`.
        None when no writer is set, an LLM limit applies, or the reply is unusable: the
        caller then uses its fixed fallback or hands off.
        """
        draft = await self.reply_draft(intents, facts)
        return draft.text if draft is not None and draft.is_accepted else None

    async def reply_draft(
        self, intents: tuple[Intent, ...], facts: list[TrustedFact]
    ) -> ReplyDraft | None:
        """Return the LLM's draft reply and why it may not be sent, or None.

        Like `written_reply`, for callers that hand off and need to know why a draft was
        refused. None when no writer is set or an LLM limit applies.
        """
        if self.reply_writer is None or self.llm_limit is not None:
            return None
        return await self.reply_writer.draft(
            ReplyRequest(
                intents=intents,
                language=self.language,
                tone=self.policy.tone,
                facts=[*facts, self.today_fact()],
                customer_text=self.text,
                recent_messages=self.request.recent_messages,
            )
        )

    def today_fact(self) -> TrustedFact:
        """Return today's and tomorrow's date at the studio, for "tomorrow" or "Friday".

        Added to every written reply, so the model never has to guess what day it is.
        """
        today = self.studio_local_now.date()
        tomorrow = today + timedelta(days=1)
        return TrustedFact(
            "today",
            f"Today at the studio is {today:%A} {today.isoformat()}; "
            f"tomorrow is {tomorrow:%A} {tomorrow.isoformat()}.",
        )

    def idempotency_key(self, action: str) -> str:
        """Return a key for a business write, stable per inbound message.

        A retried request therefore never repeats a write.

        Args:
            action: Name of the write, for example "booking", which keeps keys of different
                writes for the same message apart.
        """
        request = self.request
        return f"{action}:{request.business_id}:{request.channel.value}:{request.message_id}"

    # --- State builders ------------------------------------------------------------

    def idle_state(self) -> ConversationState:
        """Return a clean state keeping only the language, lead_capture_done and version."""
        return ConversationState(
            language=self.language,
            lead_capture_done=self.state.lead_capture_done,
            highest_state_version=self.state.highest_state_version,
        )

    def completed_state(self) -> ConversationState:
        """Return a clean state marking the workflow completed (a confirmed write)."""
        return self.idle_state().model_copy(update={"workflow_state": WorkflowState.COMPLETED})

    def choices_state(
        self,
        workflow_state: WorkflowState,
        purpose: ChoicePurpose,
        choice_ids: list[str],
        ttl: timedelta = WORKFLOW_CHOICE_TTL,
    ) -> ConversationState:
        """Return a fresh state that waits for the customer to pick one numbered choice.

        Args:
            workflow_state: The workflow step the conversation is waiting in.
            purpose: What the choices are for; decides which node handles the answer.
            choice_ids: The id behind each offered number, in display order (1 first).
            ttl: How long the choices stay valid.
        """
        return self.idle_state().model_copy(
            update={
                "workflow_state": workflow_state,
                "offered_choices": choice_ids,
                "choice_purpose": purpose,
                "choices_expire_at": self.now + ttl,
            }
        )

    def confirmation_state(
        self, workflow_state: WorkflowState, **selection: str
    ) -> ConversationState:
        """Return a fresh state that waits for a YES/NO answer, for WORKFLOW_CHOICE_TTL.

        Args:
            workflow_state: The confirmation step the conversation is waiting in.
            **selection: ConversationState fields that remember what is being confirmed,
                for example selected_occurrence_id.
        """
        return self.idle_state().model_copy(
            update={
                "workflow_state": workflow_state,
                "choices_expire_at": self.now + WORKFLOW_CHOICE_TTL,
                **selection,
            }
        )

    # --- Decision builders ---------------------------------------------------------

    def reply(
        self,
        intent: Intent | None,
        body: str,
        next_state: ConversationState | None = None,
        choices: ReplyChoices | None = None,
    ) -> Decision:
        """Return a reply decision in the turn's language.

        Args:
            intent: The intent the reply answers, or None when it answers none (for example
                the menu or a choice that was not understood).
            body: The reply text, without disclosure or STAFF line.
            next_state: The state to save; None means the idle state.
            choices: The numbered options or YES/NO in `body`, to show as tappable.
        """
        return Decision(
            kind=DecisionKind.REPLY,
            intents=_as_intents(intent),
            language=self.language,
            next_state=next_state or self.idle_state(),
            body=body,
            choices=choices,
        )

    def offer_choices(
        self,
        intent: Intent | None,
        heading: str,
        options: list[tuple[str, str]],
        workflow_state: WorkflowState,
        purpose: ChoicePurpose,
        button: Copy,
        ttl: timedelta = WORKFLOW_CHOICE_TTL,
        **remember: str | None,
    ) -> Decision:
        """Reply with options numbered from 1, also tappable, and wait for the customer's pick.

        Args:
            intent: The intent the reply answers, or None (the menu).
            heading: The question above the options.
            options: (choice id, label) per option, in display order; at most
                MAX_OFFERED_CHOICES, so every number is one digit.
            workflow_state: The step the conversation waits in.
            purpose: What the choices are for; decides which node handles the pick.
            button: The fixed text of the button that opens the tappable list.
            ttl: How long the choices stay valid.
            **remember: ConversationState fields to keep with the choices, for example
                selected_occurrence_id for a class to book after a credit purchase.
        """
        if len(options) > MAX_OFFERED_CHOICES:
            raise ValueError(f"at most {MAX_OFFERED_CHOICES} choices can be offered")
        labels = [label for _choice_id, label in options]
        next_state = self.choices_state(
            workflow_state, purpose, [choice_id for choice_id, _label in options], ttl
        )
        if remember:
            next_state = next_state.model_copy(update=remember)
        return self.reply(
            intent,
            numbered_list(heading, labels, self.language),
            next_state,
            choices=list_choices(heading, labels, button, self.language),
        )

    def suppressed(self, reason: SuppressionReason) -> Decision:
        """Return a decision to send nothing, keeping the current state.

        Args:
            reason: Why the AI stays silent.
        """
        return Decision(
            kind=DecisionKind.SUPPRESSED,
            intents=(),
            language=self.language,
            next_state=self.state,
            suppression_reason=reason,
        )

    def handoff(
        self,
        reason: AttentionReason,
        intent: Intent | None,
        style: HandoffStyle = HandoffStyle.STANDARD,
    ) -> Decision:
        """Return a handoff to staff that leaves the conversation in human_handoff.

        Args:
            reason: Why staff attention is needed.
            intent: The customer's intent, or None when it is unknown or not shared.
            style: Which handoff text the customer sees.
        """
        return Decision(
            kind=DecisionKind.HANDOFF,
            intents=_as_intents(intent),
            language=self.language,
            next_state=self.idle_state().model_copy(
                update={"workflow_state": WorkflowState.HUMAN_HANDOFF}
            ),
            attention_reason=reason,
            handoff_style=style,
        )


def _as_intents(intent: Intent | None) -> tuple[Intent, ...]:
    """Return the decision's intents for one intent, or none."""
    return (intent,) if intent is not None else ()
