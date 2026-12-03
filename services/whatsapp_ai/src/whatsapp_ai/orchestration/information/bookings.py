"""The customer's own upcoming bookings, shared by "which classes did I book?" and cancelling."""

from whatsapp_ai.models.business import CustomerBooking
from whatsapp_ai.orchestration.turn_context import TurnContext


async def upcoming_bookings(context: TurnContext) -> list[CustomerBooking]:
    """Return this verified customer's future bookings at this studio, earliest first.

    Includes bookings that can no longer be cancelled. Bookings for another studio or
    customer are dropped, whatever the tool returned.
    """
    bookings = await context.business_tools.list_customer_bookings(
        context.studio_id, context.customer_id
    )
    return sorted(
        (
            booking
            for booking in bookings
            if booking.starts_at > context.now
            and booking.studio_id == context.studio_id
            and booking.customer_id == context.customer_id
        ),
        key=lambda booking: booking.starts_at,
    )
