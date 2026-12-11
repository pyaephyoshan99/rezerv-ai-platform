"""The message pipeline (FR-01 processing order).

1. load the trusted studio policy, check its version       -> 403 / 409 / 503
2. claim (studio, channel, message_id)                      -> replay or no_action
3. hold the conversation lease                              -> 503 conversation_busy
4. load workflow state
5. conversation gate                                        -> no_action
6-11. run the conversation graph under the decision deadline -> reply, workflow or handoff
      (an LLM limit, read here, silences only messages that would call the LLM). Before
      the graph: fixed text for the language (may translate it once, LLM) and, when a
      checkout link is out, its payment status (MCP)
12. save state and the completed outcome in one transaction; count LLM usage
13. return the observed state_version

No database transaction is held open while the LLM or MCP is called.
"""

import asyncio
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from rezerv_common.structured_logging import log_fields
from whatsapp_ai.integrations.business_tools import BusinessTools
from whatsapp_ai.integrations.studio_config import (
    StudioConfigProvider,
    StudioConfigUnavailableError,
)
from whatsapp_ai.language.detection import detect_script_language
from whatsapp_ai.language.normalization import normalize_text
from whatsapp_ai.llm.usage import LlmUsageMeter, track_llm_usage
from whatsapp_ai.models.decisions import Decision, DecisionKind
from whatsapp_ai.models.domain import (
    AttentionReason,
    ConversationState,
    Language,
    LanguageCode,
    SuppressionReason,
)
from whatsapp_ai.models.requests import IncomingMessageRequest
from whatsapp_ai.models.responses import MessageResponse
from whatsapp_ai.models.studio import Audience, ReplyLanguage, StudioPolicy
from whatsapp_ai.orchestration.back_to_assistant import (
    back_with_assistant,
    returns_to_assistant,
)
from whatsapp_ai.orchestration.business_writes import TrackedBusinessTools, WriteTracker
from whatsapp_ai.orchestration.conversation_gate import (
    STAFF_OWNERSHIP_REASONS,
    evaluate_conversation_gate,
    ownership_changed_since_last_turn,
    staff_reply_is_overdue,
)
from whatsapp_ai.orchestration.conversation_graph import ConversationGraph
from whatsapp_ai.orchestration.llm_limits import LlmLimiter, LlmLimits
from whatsapp_ai.orchestration.response_builder import (
    build_response,
    duplicate_in_progress_response,
)
from whatsapp_ai.orchestration.turn_context import FeatureFlags, TurnContext
from whatsapp_ai.storage.conversation_store import (
    ClaimStatus,
    ConcurrentModificationError,
    ConversationStore,
)

logger = logging.getLogger(__name__)

_LEASE_POLL_INTERVAL_SECONDS = 0.1


class RejectionReason(StrEnum):
    """Why a message was refused before any decision; the API maps each to an HTTP error."""

    STUDIO_NOT_AUTHORIZED = "studio_not_authorized"
    STUDIO_POLICY_MISMATCH = "studio_policy_mismatch"
    STUDIO_CONFIG_UNAVAILABLE = "studio_config_unavailable"
    CONVERSATION_BUSY = "conversation_busy"
    MESSAGE_ID_CONFLICT = "message_id_conflict"


class MessageRejectedError(Exception):
    """The message cannot be processed now; the API maps this to an HTTP error."""

    def __init__(self, reason: RejectionReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


@dataclass(frozen=True)
class OrchestratorSettings:
    """Limits and switches for the pipeline.

    Attributes:
        decision_timeout_seconds: Deadline for running the conversation graph; when it
            passes, the turn is handed to staff with tool_failure (write_outcome_unknown
            when a business write was already sent).
        lease_wait_seconds: How long to wait for the conversation lease before rejecting
            the message as conversation_busy.
        workflow_session_ttl: How recent an AI message must be for the reply to count as
            the same AI session, so the AI disclosure is not repeated.
        booking_horizon_days: How many days ahead a requested class date may be, for
            schedule, availability and booking questions.
        flags: Feature flags that enable business writes and checkout.
        llm_limits: Messages per conversation and cost per studio allowed to use the
            LLM. Off when not given (tests); the service always sets them from config.
    """

    decision_timeout_seconds: float
    lease_wait_seconds: float
    workflow_session_ttl: timedelta
    booking_horizon_days: int
    flags: FeatureFlags
    llm_limits: LlmLimits = field(default_factory=LlmLimits)


def utc_now() -> datetime:
    """Return the current time in UTC; the default clock of the orchestrator."""
    return datetime.now(UTC)


class Orchestrator:
    """Run one inbound message through the full pipeline and return the gateway response.

    See the module docstring for the processing order. Rejections are raised as
    `MessageRejectedError`; every other outcome, including silence, is a `MessageResponse`.
    """

    def __init__(
        self,
        store: ConversationStore,
        studio_config: StudioConfigProvider,
        conversation_graph: ConversationGraph,
        business_tools: BusinessTools | None,
        settings: OrchestratorSettings,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._store = store
        self._studio_config = studio_config
        self._conversation_graph = conversation_graph
        self._business_tools = business_tools
        self._settings = settings
        self._clock = clock
        self._llm_limiter = LlmLimiter(store, settings.llm_limits)

    async def process(self, request: IncomingMessageRequest) -> MessageResponse:
        """Process one message and return the response, tracking LLM token usage.

        A message_id seen before returns the stored response (or a no_action while the
        first attempt is still running) instead of being processed again.

        Raises:
            MessageRejectedError: The studio is not authorized, its policy version does not
                match, its config is unavailable, the conversation stayed busy, or the
                message_id is already used in another conversation. A claim this request
                took is released so the gateway may retry it.
        """
        with track_llm_usage() as usage_meter:
            return await self._process(request, usage_meter)

    async def _process(
        self, request: IncomingMessageRequest, usage_meter: LlmUsageMeter
    ) -> MessageResponse:
        """Load the policy, claim the message, then process it or answer as a duplicate."""
        started_at = time.perf_counter()
        policy = await self._load_policy(request)

        claim = await self._store.claim_message(
            request.message_key, request.conversation_id, self._clock()
        )
        if claim.status is ClaimStatus.OTHER_CONVERSATION:
            # Never replay or continue another conversation's message (conversation
            # isolation); the gateway sent a message_id it already used elsewhere.
            self._log_rejection(request, RejectionReason.MESSAGE_ID_CONFLICT)
            raise MessageRejectedError(RejectionReason.MESSAGE_ID_CONFLICT)
        if claim.status is ClaimStatus.COMPLETED:
            self._log_outcome(
                request, claim.stored_response, started_at, usage_meter, duplicate=True
            )
            return claim.stored_response
        if claim.status is ClaimStatus.IN_PROGRESS:
            stored = await self._store.load_state(request.conversation_key, self._clock())
            response = duplicate_in_progress_response(request, stored.state if stored else None)
            self._log_outcome(request, response, started_at, usage_meter, duplicate=True)
            return response

        try:
            response = await self._process_claimed(request, policy, claim.claim_token, usage_meter)
        except BaseException:
            # Covers rejections, cancellations and unexpected errors: the same message_id
            # may then be retried by the gateway.
            await self._store.release_failed_claim(request.message_key, claim.claim_token)
            raise
        self._log_outcome(request, response, started_at, usage_meter, duplicate=False)
        return response

    async def _load_policy(self, request: IncomingMessageRequest) -> StudioPolicy:
        """Return the trusted studio policy, or reject the message.

        An unknown studio or a different policy version is looked up once more without
        the cache: right after a studio changes its settings the gateway already sends
        the new version while the cached copy still has the old one, and a new studio
        may have been looked up before it existed.

        Raises:
            MessageRejectedError: The config service is unavailable, the studio is unknown,
                or the request's policy version differs from the stored one.
        """
        try:
            policy = await self._studio_config.get_policy(request.business_id)
            if not _policy_matches(policy, request):
                policy = await self._studio_config.get_policy(request.business_id, refresh=True)
        except StudioConfigUnavailableError:
            self._log_rejection(request, RejectionReason.STUDIO_CONFIG_UNAVAILABLE)
            raise MessageRejectedError(RejectionReason.STUDIO_CONFIG_UNAVAILABLE) from None
        if policy is None or policy.studio_id != request.business_id:
            self._log_rejection(request, RejectionReason.STUDIO_NOT_AUTHORIZED)
            raise MessageRejectedError(RejectionReason.STUDIO_NOT_AUTHORIZED)
        if policy.policy_version != request.policy_context.studio_policy_version:
            self._log_rejection(
                request,
                RejectionReason.STUDIO_POLICY_MISMATCH,
                expected_policy_version=policy.policy_version,
                received_policy_version=request.policy_context.studio_policy_version,
            )
            raise MessageRejectedError(RejectionReason.STUDIO_POLICY_MISMATCH)
        return policy

    @staticmethod
    def _log_rejection(
        request: IncomingMessageRequest, reason: RejectionReason, **details: str
    ) -> None:
        """Log why a message was rejected, with opaque identifiers only (FR-17)."""
        logger.warning(
            "message_rejected",
            extra=log_fields(
                reason=reason.value,
                studio_id=request.business_id,
                channel=request.channel.value,
                conversation_id=request.conversation_id,
                **details,
            ),
        )

    async def _process_claimed(
        self,
        request: IncomingMessageRequest,
        policy: StudioPolicy,
        claim_token: str,
        usage_meter: LlmUsageMeter,
    ) -> MessageResponse:
        """Decide and save one claimed message while holding the conversation lease.

        State and the completed response are saved together; the lease is always released.

        Raises:
            MessageRejectedError: The lease could not be acquired in time, or the state was
                changed concurrently (both conversation_busy).
        """
        conversation_key = request.conversation_key
        lease_holder = uuid.uuid4().hex
        await self._acquire_lease(request, lease_holder)
        try:
            now = self._clock()
            stored = await self._store.load_state(conversation_key, now)
            state = stored.state if stored else ConversationState()
            if stored is not None and not request.recent_messages:
                # Allowed, but never silent: the gateway may have dropped history.
                logger.warning("history_missing_for_existing_conversation")

            decision = await self._decide(request, policy, state, now)
            if usage_meter.calls:
                # Counted while the lease is held, so the next message of this
                # conversation always sees this one.
                await self._llm_limiter.count(
                    conversation_key, policy, usage_meter.cost_micro_usd or 0, now
                )
            response, next_state = build_response(
                decision, request, policy, now, self._settings.workflow_session_ttl
            )
            # Attached before saving, so a retried message returns the same usage.
            response = response.model_copy(update={"llm_usage": usage_meter.summary()})
            try:
                await self._store.save_state_and_complete(
                    conversation_key,
                    next_state,
                    stored.revision if stored else None,
                    request.message_key,
                    claim_token,
                    response,
                    self._clock(),
                )
            except ConcurrentModificationError:
                raise MessageRejectedError(RejectionReason.CONVERSATION_BUSY) from None
            return response
        finally:
            await self._store.release_conversation_lease(conversation_key, lease_holder)

    async def _acquire_lease(self, request: IncomingMessageRequest, holder: str) -> None:
        """Poll for the conversation lease until it is granted or the wait runs out.

        Raises:
            MessageRejectedError: The lease was not granted within lease_wait_seconds.
        """
        deadline = time.monotonic() + self._settings.lease_wait_seconds
        while not await self._store.acquire_conversation_lease(
            request.conversation_key, holder, self._clock()
        ):
            if time.monotonic() >= deadline:
                raise MessageRejectedError(RejectionReason.CONVERSATION_BUSY)
            await asyncio.sleep(_LEASE_POLL_INTERVAL_SECONDS)

    async def _decide(
        self,
        request: IncomingMessageRequest,
        policy: StudioPolicy,
        state: ConversationState,
        now: datetime,
    ) -> Decision:
        """Apply the conversation gate, then run the conversation graph under the deadline.

        Returns a suppressed decision when the gate says the AI must stay silent, a handoff
        when the message has no text, comes from an unknown number while the studio answers
        members only, or the deadline passes, and otherwise the graph's decision. Pending
        menus and confirmations are dropped when staff own the conversation or ownership
        changed since the last turn.
        """
        text = normalize_text(request.message.text)
        language = state.language or detect_script_language(text) or Language.ENGLISH
        if policy.reply_language is ReplyLanguage.ENGLISH:
            language = Language.ENGLISH

        overdue = staff_reply_is_overdue(policy, request.received_at, request.recent_messages, now)
        suppression = evaluate_conversation_gate(
            request.policy_context, state, policy, now, staff_reply_overdue=overdue
        )
        returning = returns_to_assistant(
            request, policy, state, text, now, suppression, staff_reply_overdue=overdue
        )
        if suppression is not None and not returning:
            return _silenced_by_gate(state, language, suppression)
        if returning or ownership_changed_since_last_turn(request.policy_context, state):
            # Covers a hand-back the AI was not called during, and a customer coming back
            # to the assistant: start again from idle.
            state = state.without_pending_steps()
        # The AI answers this turn, so a "Back to assistant" offer has served its purpose;
        # a new handoff makes a new one (response_builder).
        state = state.model_copy(update={"back_to_assistant_offered_at": None})

        writes = WriteTracker()
        business_tools = (
            TrackedBusinessTools(self._business_tools, writes)
            if self._business_tools is not None
            else None
        )
        context = TurnContext(
            request=request,
            policy=policy,
            state=state,
            text=text,
            language=language,
            now=now,
            business_tools=business_tools,
            writes=writes,
            flags=self._settings.flags,
            booking_horizon_days=self._settings.booking_horizon_days,
            llm_limit=await self._llm_limiter.blocking_reason(
                request.conversation_key, policy, now
            ),
        )
        if returning:
            return back_with_assistant(context)
        if not text:
            return context.handoff(AttentionReason.UNSUPPORTED_REQUEST, None)
        if policy.audience is Audience.MEMBERS_ONLY and not context.is_verified_customer:
            # Before any model call: the studio's team answers numbers Rezerv does not know.
            return context.handoff(AttentionReason.LEAD_PENDING, None)
        return await self._run_graph_with_deadline(context)

    async def _run_graph_with_deadline(self, context: TurnContext) -> Decision:
        """Run the conversation graph; past the decision deadline, hand off.

        The reason is tool_failure, or write_outcome_unknown when the deadline stopped the
        turn after a business write was sent (`TurnContext.failure_reason`).
        """
        try:
            async with asyncio.timeout(self._settings.decision_timeout_seconds):
                return await self._conversation_graph.decide(context)
        except TimeoutError:
            reason = context.failure_reason()
            logger.warning(
                "decision_deadline_exceeded",
                extra=log_fields(
                    attention_reason=reason.value,
                    writes=",".join(op.value for op in context.writes.possibly_done),
                ),
            )
            return context.handoff(reason, None)

    def _log_outcome(
        self,
        request: IncomingMessageRequest,
        response: MessageResponse,
        started_at: float,
        usage_meter: LlmUsageMeter,
        duplicate: bool,
    ) -> None:
        """Log one message_processed line with the outcome, duration and LLM usage."""
        logger.info(
            "message_processed",
            extra=log_fields(
                studio_id=request.business_id,
                channel=request.channel.value,
                conversation_id=request.conversation_id,
                duplicate=duplicate,
                intents=",".join(response.intents),
                language=response.language,
                response_type=response.response.type,
                workflow_state=response.workflow_state.value,
                attention_reason=response.attention_reason,
                suppression_reason=response.suppression_reason,
                duration_ms=round((time.perf_counter() - started_at) * 1000),
                **usage_meter.log_fields(),
            ),
        )


def _policy_matches(policy: StudioPolicy | None, request: IncomingMessageRequest) -> bool:
    """Whether the policy is this studio's and has the version the request was made with."""
    return (
        policy is not None
        and policy.studio_id == request.business_id
        and policy.policy_version == request.policy_context.studio_policy_version
    )


def _silenced_by_gate(
    state: ConversationState, language: LanguageCode, reason: SuppressionReason
) -> Decision:
    """Return the decision to stay silent because the conversation gate said so.

    Under staff ownership a pending menu or confirmation is dropped, so an old number or
    YES cannot act after hand-back. Other silences keep it. A "Back to assistant" offer
    stays while staff own the chat after the handoff (human_takeover), so the customer can
    still take it; a pause ends it.
    """
    if reason in STAFF_OWNERSHIP_REASONS:
        offered_at = (
            state.back_to_assistant_offered_at
            if reason is SuppressionReason.HUMAN_TAKEOVER
            else None
        )
        state = state.without_pending_steps().model_copy(
            update={"back_to_assistant_offered_at": offered_at}
        )
    return Decision(
        kind=DecisionKind.SUPPRESSED,
        intents=(),
        language=language,
        next_state=state,
        suppression_reason=reason,
    )
