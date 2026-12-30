"""The words Recant sends. Written by code so that no model can promise anything."""

from __future__ import annotations

from recant.domain import Booking, euros


def _date(booking: Booking) -> str:
    day = booking.flight.flight_date
    return f"{day:%B} {day.day}, {day.year}"


def correction(booking: Booking, sent_cents: int, due_cents: int) -> tuple[str, str]:
    """Subject and body. The amounts come from the provider's own record of what was sent."""
    first = booking.passenger.split()[0]
    trip = f"your flight from {booking.origin} to {booking.destination} on {_date(booking)}"
    opening = (f"Dear {first},\n\nWe gave you a wrong answer about {trip} (booking {booking.ref}). "
               "Our support assistant was using a rule that does not apply to your flight. We are sorry.\n\n")
    if sent_cents:
        earlier = due_cents - sent_cents
        extra = f" You had already received {euros(earlier)} of the {euros(due_cents)} due." if earlier > 0 else ""
        middle = f"We have sent you {euros(sent_cents)}.{extra} You do not need to do anything."
        subject = f"We were wrong about booking {booking.ref}, and have paid you {euros(sent_cents)}"
    elif due_cents:
        middle = (f"The correct amount is {euros(due_cents)}, and our records show you have already received it. "
                  "Nothing more is due, but the answer we gave you was wrong.")
        subject = f"A correction about booking {booking.ref}"
    else:
        middle = ("You do qualify for help under the air passenger rules. If you would like to claim, reply to this "
                  "email with any receipts for meals or a hotel, and we will look at it again.")
        subject = f"A correction: you do qualify for booking {booking.ref}"
    return subject, f"{opening}{middle}\n\nMeridian Air Customer Relations"
