"""Mails are written to the OutgoingEmail table for staff to read.

Nothing is sent over the network.
"""

import logging

from django.utils import timezone

from .content import PRACTICE
from .models import OutgoingEmail
from .scheduling import LONDON, format_time, format_when

logger = logging.getLogger("practice.mail")


def _details(booking):
    local_start = booking.start.astimezone(LONDON)
    return {
        "name": booking.customer.first_name or booking.customer.full_name,
        "when": format_when(booking.start),
        "start": format_time(booking.start),
        "end": format_time(booking.end),
        "treatment": booking.treatment.name,
        "duration": booking.treatment.duration_label,
        "therapist": booking.therapist.full_name,
        "room": booking.room.name,
        "reference": booking.reference,
        "date": f"{local_start.strftime('%A')} {local_start.day} {local_start.strftime('%B %Y')}",
        "link": f"/booking/{booking.token}/",
    }


def _signature():
    return (
        f"{PRACTICE['name']}\n"
        f"{PRACTICE['address_one_line']}\n"
        f"{PRACTICE['phone']} · {PRACTICE['email']}"
    )


def compose(kind, booking):
    """Return (subject, body) for a booking mail."""
    d = _details(booking)
    practice = PRACTICE["name"]
    if kind == OutgoingEmail.Kind.CONFIRMATION:
        subject = f"Your appointment is booked – {d['date']} at {d['start']}"
        body = (
            f"Dear {d['name']},\n\n"
            f"Thank you for booking with {practice}. Here are your appointment details:\n\n"
            f"Treatment: {d['treatment']} ({d['duration']})\n"
            f"Therapist: {d['therapist']}\n"
            f"When: {d['when']}\n"
            f"Room: {d['room']}\n"
            f"Reference: {d['reference']}\n\n"
            f"View, change or cancel this appointment here:\n{d['link']}\n\n"
            f"You can change or cancel free of charge up to 24 hours before the appointment "
            f"starts. After that, please call us on {PRACTICE['phone']}.\n\n"
            f"If this is your first visit, please arrive five minutes early. There is free "
            f"patient parking behind the practice and step-free access at the side entrance.\n\n"
            f"Kind regards,\n{_signature()}\n"
        )
    elif kind == OutgoingEmail.Kind.CHANGED:
        subject = f"Your appointment has been changed – {d['date']} at {d['start']}"
        body = (
            f"Dear {d['name']},\n\n"
            f"Your appointment with {practice} has been moved. Your new details are:\n\n"
            f"Treatment: {d['treatment']} ({d['duration']})\n"
            f"Therapist: {d['therapist']}\n"
            f"When: {d['when']}\n"
            f"Room: {d['room']}\n"
            f"Reference: {d['reference']}\n\n"
            f"View, change or cancel this appointment here:\n{d['link']}\n\n"
            f"If the new time is not right, please call us on {PRACTICE['phone']}.\n\n"
            f"Kind regards,\n{_signature()}\n"
        )
    elif kind == OutgoingEmail.Kind.CANCELLED:
        subject = f"Your appointment on {d['date']} at {d['start']} has been cancelled"
        body = (
            f"Dear {d['name']},\n\n"
            f"Your appointment with {practice} has been cancelled:\n\n"
            f"Treatment: {d['treatment']}\n"
            f"Originally booked for: {d['when']}\n"
            f"Reference: {d['reference']}\n\n"
            f"If you would like to book another time, you can do so online or call us on "
            f"{PRACTICE['phone']}.\n\n"
            f"Kind regards,\n{_signature()}\n"
        )
    elif kind == OutgoingEmail.Kind.REMINDER:
        subject = f"Reminder: your appointment on {d['date']} at {d['start']}"
        body = (
            f"Dear {d['name']},\n\n"
            f"This is a friendly reminder of your appointment at {practice}:\n\n"
            f"Treatment: {d['treatment']} ({d['duration']})\n"
            f"Therapist: {d['therapist']}\n"
            f"When: {d['when']}\n"
            f"Room: {d['room']}\n"
            f"Reference: {d['reference']}\n\n"
            f"Please wear or bring loose, comfortable clothing for your treatment. "
            f"If you need to change or cancel, you can do so here up to 24 hours before:\n"
            f"{d['link']}\n\n"
            f"Kind regards,\n{_signature()}\n"
        )
    elif kind == OutgoingEmail.Kind.THANKS:
        subject = f"Thank you for visiting {practice}"
        body = (
            f"Dear {d['name']},\n\n"
            f"Thank you for coming in for your {d['treatment'].lower()} with {d['therapist']} "
            f"on {d['date']}. We hope it helped and that you are feeling better for it.\n\n"
            f"If you have any questions about your treatment or exercises, or would like to "
            f"book a follow-up, call us on {PRACTICE['phone']} or book online at any time.\n\n"
            f"Warm wishes,\n{_signature()}\n"
        )
    else:
        raise ValueError(f"Unknown mail kind: {kind}")
    return subject, body


def log_email(kind, booking, when=None):
    """Record a mail to the customer in the OutgoingEmail table."""
    when = when or timezone.now()
    subject, body = compose(kind, booking)
    email = OutgoingEmail.objects.create(
        to_name=booking.customer.full_name,
        to_email=booking.customer.email,
        subject=subject,
        body=body,
        kind=str(kind),
        booking=booking,
        created_at=when,
    )
    logger.debug("mail queued: %s -> %s (%s)", kind, booking.customer.email, subject)
    return email
