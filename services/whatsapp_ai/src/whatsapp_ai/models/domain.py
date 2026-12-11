"""Core domain vocabulary: enums, scoping keys and the stored workflow state."""

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints


class Channel(StrEnum):
    """Messaging channels a conversation can arrive on."""

    WHATSAPP = "whatsapp"
    FACEBOOK_MESSENGER = "facebook_messenger"
    INSTAGRAM_MESSENGER = "instagram_messenger"
    WEB_CHAT = "web_chat"


class Language(StrEnum):
    """Languages with prewritten fixed text in customer_copy.yaml.

    Only English is final; the others are drafts until approved_for_production.
    Customers may write in any language (LanguageCode). Fixed text for the others is
    machine-translated from English at runtime (fixed_text_translations.py).
    """

    ENGLISH = "en"
    THAI = "th"
    CHINESE = "zh"
    JAPANESE = "ja"
    INDONESIAN = "id"
    MALAY = "ms"
    FILIPINO = "fil"  # BCP 47 code; "tl" would mean Tagalog specifically.


# Any language, as a lowercase ISO 639 code ("en", "ko", "hi"). Region and script parts
# of a BCP 47 tag are dropped: "pt-BR" is "pt".
LanguageCode = Annotated[str, StringConstraints(pattern=r"^[a-z]{2,3}$")]

_LANGUAGE_CODE = re.compile(r"[a-z]{2,3}")
# Codes models commonly return for a language that has another code here.
_LANGUAGE_CODE_ALIASES = {"tl": Language.FILIPINO.value, "in": Language.INDONESIAN.value}


def normalize_language_code(value: str | None) -> str | None:
    """A model's language answer as a LanguageCode, or None when it is not one."""
    if value is None:
        return None
    primary = value.strip().lower().replace("_", "-").split("-", 1)[0]
    if not _LANGUAGE_CODE.fullmatch(primary):
        return None
    return _LANGUAGE_CODE_ALIASES.get(primary, primary)


def has_prewritten_text(language: str) -> bool:
    """Whether a language code has prewritten fixed text in customer_copy.yaml (see Language)."""
    return language in Language._value2member_map_


# Languages written in the Latin alphabet: the script alone cannot tell them apart.
LATIN_SCRIPT_LANGUAGES = frozenset(
    {Language.ENGLISH, Language.INDONESIAN, Language.MALAY, Language.FILIPINO}
)


class Intent(StrEnum):
    """What a customer message asks for, as classified by the model and narrowed to this list."""

    GREETING = "greeting"
    THANK_YOU = "thank_you"
    FAQ = "faq"
    CLASS_SCHEDULE = "class_schedule"
    CLASS_AVAILABILITY = "class_availability"
    BOOK_CLASS = "book_class"
    CANCEL_CLASS = "cancel_class"
    MY_BOOKINGS = "my_bookings"
    BUY_CREDITS = "buy_credits"
    CREDIT_BALANCE = "credit_balance"
    MEMBERSHIP_INFO = "membership_info"
    PRICING = "pricing"
    BUSINESS_HOURS = "business_hours"
    LOCATION = "location"
    HUMAN_REQUEST = "human_request"
    COMPLAINT = "complaint"
    REFUND_REQUEST = "refund_request"
    MEMBERSHIP_FREEZE = "membership_freeze"
    PAYMENT_PROBLEM = "payment_problem"
    MEDICAL_QUESTION = "medical_question"
    UNKNOWN = "unknown"


class Sentiment(StrEnum):
    """Customer sentiment from classification; negative escalates to staff."""

    POSITIVE = "positive"
    NEUTRAL = "neutral"
    NEGATIVE = "negative"


class MessageRole(StrEnum):
    """Who sent a message in the gateway's recent-message history."""

    CUSTOMER = "customer"
    AI = "ai"
    STAFF = "staff"


class WorkflowState(StrEnum):
    """Where a conversation is in a multi-step workflow; reported to the gateway on each response.

    The AWAITING_* states wait for a numbered choice, a YES/NO confirmation
    (CONFIRMATION_STATES) or, for a new lead, the sender's name or email
    (LEAD_DETAIL_STATES).
    """

    IDLE = "idle"
    AWAITING_MENU_SELECTION = "awaiting_menu_selection"
    AWAITING_CLASS_SELECTION = "awaiting_class_selection"
    AWAITING_BOOKING_CONFIRMATION = "awaiting_booking_confirmation"
    AWAITING_CANCELLATION_SELECTION = "awaiting_cancellation_selection"
    AWAITING_CANCELLATION_CONFIRMATION = "awaiting_cancellation_confirmation"
    AWAITING_CREDIT_PACKAGE_SELECTION = "awaiting_credit_package_selection"
    CHECKOUT_LINK_ISSUED = "checkout_link_issued"
    AWAITING_LEAD_CONSENT = "awaiting_lead_consent"
    AWAITING_LEAD_NAME = "awaiting_lead_name"
    AWAITING_LEAD_EMAIL = "awaiting_lead_email"
    HUMAN_HANDOFF = "human_handoff"
    COMPLETED = "completed"


CONFIRMATION_STATES = frozenset(
    {
        WorkflowState.AWAITING_BOOKING_CONFIRMATION,
        WorkflowState.AWAITING_CANCELLATION_CONFIRMATION,
        WorkflowState.AWAITING_LEAD_CONSENT,
    }
)
# Steps that take free text (a name or an email) instead of a number or YES/NO.
LEAD_DETAIL_STATES = frozenset(
    {WorkflowState.AWAITING_LEAD_NAME, WorkflowState.AWAITING_LEAD_EMAIL}
)


class AttentionReason(StrEnum):
    """Why a conversation was handed to staff."""

    HUMAN_REQUESTED = "human_requested"
    COMPLAINT = "complaint"
    REFUND_REQUEST = "refund_request"
    MEMBERSHIP_FREEZE = "membership_freeze"
    PAYMENT_PROBLEM = "payment_problem"
    MEDICAL_QUESTION = "medical_question"
    NEGATIVE_SENTIMENT = "negative_sentiment"
    SUSPECTED_PROMPT_INJECTION = "suspected_prompt_injection"
    UNSUPPORTED_REQUEST = "unsupported_request"
    TOOL_FAILURE = "tool_failure"
    # The turn failed after a booking, cancellation, checkout or lead change was sent to
    # Rezerv: it may have happened. Staff check Rezerv before replying.
    WRITE_OUTCOME_UNKNOWN = "write_outcome_unknown"
    LEAD_PENDING = "lead_pending"


class SuppressionReason(StrEnum):
    """Why the AI sent nothing for a message (staff ownership, policy, a duplicate or a limit)."""

    STALE_STATE_VERSION = "stale_state_version"
    HUMAN_TAKEOVER = "human_takeover"
    AI_PAUSED = "ai_paused"
    AI_NOT_ALLOWED = "ai_not_allowed"
    AI_MODE_OFF = "ai_mode_off"
    STAFF_HOURS = "staff_hours"
    STAFF_ACTIVE = "staff_active"
    DUPLICATE_IN_PROGRESS = "duplicate_in_progress"
    RATE_LIMITED = "rate_limited"  # The conversation sent too many LLM messages too fast.
    LLM_BUDGET_EXCEEDED = "llm_budget_exceeded"  # The studio's daily LLM budget is used up.


class ChoicePurpose(StrEnum):
    """What a pending numbered menu is for, so a reply number maps to the right action."""

    MAIN_MENU = "main_menu"
    BOOKING = "booking"
    CANCELLATION = "cancellation"
    CREDIT_PACKAGE = "credit_package"


@dataclass(frozen=True)
class ConversationKey:
    """Identifies one conversation within a studio and channel."""

    studio_id: str
    channel: Channel
    conversation_id: str


@dataclass(frozen=True)
class MessageKey:
    """Identifies one inbound message within a studio and channel, for duplicate detection."""

    studio_id: str
    channel: Channel
    message_id: str


class ConversationState(BaseModel):
    """Short-lived workflow state. Never contains message text (FR-05, FR-25)."""

    model_config = ConfigDict(extra="forbid")

    workflow_state: WorkflowState = WorkflowState.IDLE
    language: LanguageCode | None = None
    # Stable internal value IDs; reply number N selects offered_choices[N - 1].
    offered_choices: list[str] = Field(default_factory=list)
    choice_purpose: ChoicePurpose | None = None
    choices_expire_at: AwareDatetime | None = None
    selected_occurrence_id: str | None = None
    selected_booking_id: str | None = None
    selected_package_id: str | None = None
    # The checkout whose payment is awaited (checkout_link_issued).
    checkout_id: str | None = None
    # What an unknown sender asked for, saved as the lead's interest. Never their details:
    # the name and email go straight to the backend (update_lead).
    lead_interest: Intent | None = None
    # The sender answered the lead questions (or said NO), so they are not asked again.
    lead_capture_done: bool = False
    # The last message was not understood and got a "say it another way" reply; a second
    # one in a row goes to staff. Dropped by any other reply (idle state).
    last_message_unclear: bool = False
    # When a handoff offered "Back to assistant" (the customer asked for staff, or was not
    # understood). While staff own the chat, MENU or 1 returns it to the AI if no staff
    # member replied since this time (orchestration/back_to_assistant.py). Kept through
    # silent turns under human_takeover; dropped by any other reply or a staff hand-back.
    back_to_assistant_offered_at: AwareDatetime | None = None
    highest_state_version: int = 0

    def has_pending_choices(self, now: datetime) -> bool:
        """Whether a numbered menu is open and has not expired at `now`."""
        return bool(self.offered_choices) and not self.choices_have_expired(now)

    def choices_have_expired(self, now: datetime) -> bool:
        """Whether the offered choices (and any confirmation) have expired at `now`."""
        return self.choices_expire_at is not None and now >= self.choices_expire_at

    def is_awaiting_confirmation(self, now: datetime) -> bool:
        """Whether a YES/NO confirmation is pending and has not expired at `now`."""
        return self.workflow_state in CONFIRMATION_STATES and not self.choices_have_expired(now)

    def is_awaiting_lead_detail(self, now: datetime) -> bool:
        """Whether the sender's name or email is asked for and the question has not expired."""
        return self.workflow_state in LEAD_DETAIL_STATES and not self.choices_have_expired(now)

    def without_pending_steps(self) -> "ConversationState":
        """Return an idle copy of this state.

        Offered choices, selections and confirmations are dropped; only the language,
        whether the lead questions were answered and the highest state_version are kept.
        """
        return ConversationState(
            language=self.language,
            lead_capture_done=self.lead_capture_done,
            highest_state_version=self.highest_state_version,
        )


@dataclass(frozen=True)
class StoredConversationState:
    """Workflow state plus the revision used for optimistic concurrency."""

    state: ConversationState
    revision: int
