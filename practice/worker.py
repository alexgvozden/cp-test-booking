"""Background mail work: reminders a day before, thank-you mails after."""

import logging
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from .models import Booking
from .notifications import log_email

logger = logging.getLogger("practice.worker")

REMINDER_LEAD = timedelta(hours=24)


def _locked_booking(booking_id):
    return (
        Booking.objects.select_for_update()
        .select_related("customer", "treatment", "therapist", "room")
        .get(pk=booking_id)
    )


def send_due_messages(now=None):
    """Send every due reminder and thank-you mail once. Returns counts."""
    now = now or timezone.now()
    sent = {"reminder": 0, "thanks": 0}

    due_reminders = list(
        Booking.objects.filter(
            status=Booking.Status.BOOKED,
            start__gt=now,
            start__lte=now + REMINDER_LEAD,
            reminder_sent_at__isnull=True,
        )
        .order_by("start")
        .values_list("pk", flat=True)
    )
    for booking_id in due_reminders:
        with transaction.atomic():
            booking = _locked_booking(booking_id)
            if (
                booking.reminder_sent_at is not None
                or booking.status != Booking.Status.BOOKED
                or not (now < booking.start <= now + REMINDER_LEAD)
            ):
                continue
            log_email("reminder", booking, when=now)
            booking.reminder_sent_at = now
            booking.save(update_fields=["reminder_sent_at", "updated_at"])
            sent["reminder"] += 1
            logger.info("reminder sent for booking %s", booking.reference)

    due_thanks = list(
        Booking.objects.filter(
            status__in=[Booking.Status.BOOKED, Booking.Status.ARRIVED],
            end__lte=now,
            thanks_sent_at__isnull=True,
        )
        .order_by("start")
        .values_list("pk", flat=True)
    )
    for booking_id in due_thanks:
        with transaction.atomic():
            booking = _locked_booking(booking_id)
            if (
                booking.thanks_sent_at is not None
                or booking.status not in (Booking.Status.BOOKED, Booking.Status.ARRIVED)
                or booking.end > now
            ):
                continue
            log_email("thanks", booking, when=now)
            booking.thanks_sent_at = now
            booking.save(update_fields=["thanks_sent_at", "updated_at"])
            sent["thanks"] += 1
            logger.info("thank-you sent for booking %s", booking.reference)

    return sent
