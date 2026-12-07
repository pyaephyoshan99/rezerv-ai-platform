"""Typed per-studio policy (FR-19).

This is the shape the orchestrator needs. The real source and its schema are still open
(docs/decisions-and-open-questions.md, D-05); its adapter maps that schema onto this model.
Invalid configuration fails validation, and the studio is then treated as unavailable.

The AI Agent settings page of the Rezerv dashboard sets the fields from `staff_hours` on
(docs/ai-agent-settings.md). They are optional: a profile without them keeps the
behaviour from before that page.
"""

import logging
from datetime import date, time
from enum import StrEnum
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, HttpUrl, field_validator

from whatsapp_ai.models.domain import Language

logger = logging.getLogger(__name__)


class AiMode(StrEnum):
    """When the AI may answer for a studio.

    OFF never; OFF_HOURS only while the studio is closed; ALWAYS at any time;
    OFF_HOURS_AND_IDLE while closed, or while open when the gateway reports no active staff.
    """

    OFF = "off"
    OFF_HOURS = "off_hours"
    ALWAYS = "always"
    OFF_HOURS_AND_IDLE = "off_hours_and_idle"


class AllowedAction(StrEnum):
    """Capabilities a studio has enabled for the AI; anything not listed hands off to staff.

    LEAD_CAPTURE lets the AI ask an unknown sender for consent, name and email and save
    them as a lead in Rezerv (orchestration/workflows/leads.py, docs/ai-agent-settings.md).
    """

    FAQ = "faq"
    BOOKING = "booking"
    CANCELLATION = "cancellation"
    CREDIT_CHECKOUT = "credit_checkout"
    LEAD_CAPTURE = "lead_capture"


class Tone(StrEnum):
    """The reply tone the studio prefers, passed to the reply-generation prompt."""

    FRIENDLY = "friendly"
    PROFESSIONAL = "professional"
    SHORT_AND_SIMPLE = "short_and_simple"


# Tones Rezerv's profile sent before the AI Agent settings page; still accepted.
_EARLIER_TONES = {
    "short_friendly": Tone.FRIENDLY,
    "formal": Tone.PROFESSIONAL,
    "branded": Tone.FRIENDLY,
}


class Audience(StrEnum):
    """Who the AI answers.

    EVERYONE also answers numbers Rezerv does not know; MEMBERS_ONLY hands those to staff.
    """

    EVERYONE = "everyone"
    MEMBERS_ONLY = "members_only"


class ReplyLanguage(StrEnum):
    """Which language the AI replies in: the client's own, or always English."""

    CLIENT = "client"
    ENGLISH = "english"


class StudioModel(BaseModel):
    """Base for studio configuration: unknown fields are ignored and instances are immutable."""

    model_config = ConfigDict(extra="ignore", frozen=True)


class OpeningInterval(StudioModel):
    """Weekly opening period. Closing at or before opening means the next day."""

    weekday: int = Field(ge=0, le=6)  # Monday = 0.
    opens_at: time
    closes_at: time

    @property
    def is_overnight(self) -> bool:
        """Whether the interval closes on the next day."""
        return self.closes_at <= self.opens_at


class FaqEntry(StudioModel):
    """One studio-approved question and answer, used as a trusted fact."""

    entry_id: str = Field(min_length=1)
    question: str = Field(min_length=1)
    answer: str = Field(min_length=1)


class StudioLocation(StudioModel):
    """One studio location with its own weekly opening hours."""

    name: str
    address: str
    opening_hours: list[OpeningInterval] = Field(default_factory=list)


class StudioPolicy(StudioModel):
    """Everything the orchestrator needs to know about one studio.

    `policy_version` must equal the gateway's `studio_policy_version`, or the message is
    rejected. `opening_lines` replace the welcome's first line when a session starts with just a
    greeting (a session that starts with a question begins with the disclosure alone);
    `ai_marker` is returned to the gateway as `marker_preference`.

    AI Agent settings (all optional; docs/ai-agent-settings.md):
        staff_hours: When the team replies, if not the opening hours; the off-hours modes
            use these instead. Closed dates still count as closed.
        staff_backup_minutes: While the team replies, the AI answers a message that has
            waited this long without a staff reply. None: the AI waits for closing time.
        audience: Who the AI answers. None keeps `public_faq_for_unverified` in charge.
        handover_when_upset: Hand a negative message to staff (True) or answer it.
        reply_language: The client's language, or always English.
        extra_knowledge: Studio-written notes the AI may use as facts, never as instructions.
        privacy_url: The studio's privacy notice (https only), linked when the AI asks an
            unknown sender for consent to save their contact details.
    """

    # Rezerv's profile calls it business_id; studio_id is still accepted.
    studio_id: str = Field(validation_alias=AliasChoices("business_id", "studio_id"))
    display_name: str
    policy_version: str
    timezone: str
    opening_hours: list[OpeningInterval] = Field(default_factory=list)
    closed_dates: list[date] = Field(default_factory=list)
    locations: list[StudioLocation] = Field(default_factory=list)
    ai_mode: AiMode = AiMode.OFF_HOURS
    allowed_actions: frozenset[AllowedAction] = frozenset()
    public_faq_for_unverified: bool = False
    tone: Tone = Tone.FRIENDLY
    opening_lines: dict[Language, str] = Field(default_factory=dict)
    ai_marker: str | None = None
    faq_entries: list[FaqEntry] = Field(default_factory=list)
    staff_hours: list[OpeningInterval] | None = None
    staff_backup_minutes: int | None = Field(default=None, ge=1, le=1440)
    audience: Audience | None = None
    handover_when_upset: bool = True
    reply_language: ReplyLanguage = ReplyLanguage.CLIENT
    extra_knowledge: str | None = Field(default=None, max_length=2000)
    privacy_url: HttpUrl | None = None

    @field_validator("privacy_url")
    @classmethod
    def privacy_link_is_https(cls, url: HttpUrl | None) -> HttpUrl | None:
        """Drop a privacy link that is not https (review SEC-06).

        The link is sent to customers, so plain http is never shown. It is dropped rather
        than failing the whole profile: the consent question is then asked without it.
        """
        if url is not None and url.scheme != "https":
            logger.warning("studio_privacy_url_not_https")
            return None
        return url

    @field_validator("tone", mode="before")
    @classmethod
    def accept_earlier_tones(cls, value: object) -> object:
        """Map a tone name from before the AI Agent settings page onto its new name."""
        return _EARLIER_TONES.get(value, value) if isinstance(value, str) else value

    @field_validator("extra_knowledge")
    @classmethod
    def blank_knowledge_is_none(cls, value: str | None) -> str | None:
        """Treat empty or whitespace-only notes as no notes."""
        return value.strip() or None if value is not None else None

    @field_validator("timezone")
    @classmethod
    def timezone_must_exist(cls, value: str) -> str:
        """Reject a timezone that is not a known IANA name.

        Raises:
            ValueError: When the name cannot be loaded as a ZoneInfo.
        """
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("timezone must be a valid IANA name") from None
        return value

    @property
    def zone(self) -> ZoneInfo:
        """The studio timezone as a ZoneInfo."""
        return ZoneInfo(self.timezone)

    def allows(self, action: AllowedAction) -> bool:
        """Whether the studio has enabled `action` for the AI."""
        return action in self.allowed_actions
