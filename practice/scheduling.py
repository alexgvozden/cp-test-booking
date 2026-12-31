"""Availability and booking rules for the practice.

All wall-clock times are handled in the practice's own time zone
(Europe/London), so summer time is applied automatically. Instants are stored
in the database as UTC (timestamptz) and rendered back in London time.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db import IntegrityError, connection, transaction
from django.utils import timezone
from psycopg.types.range import Range

from accounts.models import Customer, User

from .models import (
    ACTIVE_STATUSES,
    BUFFER_MINUTES,
    BlockOut,
    Booking,
    ClosedDay,
    OpeningHours,
    Room,
    Therapist,
    TherapistHours,
    Treatment,
)

LONDON = ZoneInfo("Europe/London")
SLOT_STEP_MINUTES = 15
BOOKING_WINDOW_DAYS = 60
FREE_CANCELLATION_HOURS = 24
LOCK_NAMESPACE = 1279346500


class BookingError(Exception):
    """Base class for booking rule errors that can be shown to a customer."""


class SlotUnavailable(BookingError):
    pass


class CancellationNotAllowed(BookingError):
    pass


class InvalidBooking(BookingError):
    pass


@dataclass
class Slot:
    start: datetime
    end: datetime
    therapist: Therapist
    room: Room

    @property
    def time_label(self):
        return self.start.astimezone(LONDON).strftime("%H:%M")


def now_local(now=None):
    now = now or timezone.now()
    return now.astimezone(LONDON)


def today_local(now=None):
    return now_local(now).date()


def local_dt(day, t):
    return datetime.combine(day, t, tzinfo=LONDON)


def parse_date(value):
    if not value:
        return None
    try:
        return date.fromisoformat(str(value).strip())
    except (ValueError, TypeError):
        return None


def parse_time(value):
    if not value:
        return None
    raw = str(value).strip()
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(raw, fmt).time()
        except ValueError:
            continue
    return None


def format_day(day):
    local = day.astimezone(LONDON) if isinstance(day, datetime) else day
    return f"{local.strftime('%A')} {local.day} {local.strftime('%B %Y')}"


def format_when(dt):
    local = dt.astimezone(LONDON)
    return f"{format_day(local)} at {local.strftime('%H:%M')}"


def format_time(dt):
    return dt.astimezone(LONDON).strftime("%H:%M")


def booking_window(now=None):
    today = today_local(now)
    return today, today + timedelta(days=BOOKING_WINDOW_DAYS)


def practice_window(day, cache=None):
    """Return (opens, closes) as aware datetimes, or None when closed."""
    if cache is not None:
        if day in cache.closed_dates:
            return None
        hours = cache.opening_hours.get(day.weekday())
    else:
        if ClosedDay.objects.filter(date=day).exists():
            return None
        hours = OpeningHours.objects.filter(weekday=day.weekday()).first()
    if hours is None or hours.is_closed or not hours.opens_at or not hours.closes_at:
        return None
    opens = local_dt(day, hours.opens_at)
    closes = local_dt(day, hours.closes_at)
    if closes <= opens:
        return None
    return opens, closes


def therapist_window(therapist, day, cache=None):
    if cache is not None:
        hours = cache.therapist_hours.get((therapist.pk, day.weekday()))
    else:
        hours = TherapistHours.objects.filter(therapist=therapist, weekday=day.weekday()).first()
    if hours is None:
        return None
    return local_dt(day, hours.starts_at), local_dt(day, hours.ends_at)


def day_window(therapist, day, cache=None):
    """Intersection of practice opening hours and the therapist's own hours."""
    practice = practice_window(day, cache=cache)
    if practice is None:
        return None
    own = therapist_window(therapist, day, cache=cache)
    if own is None:
        return None
    opens = max(practice[0], own[0])
    closes = min(practice[1], own[1])
    if opens >= closes:
        return None
    return opens, closes


class AvailabilityCache:
    """Request-scoped snapshot of the diary data needed for repeated searches."""

    def __init__(self, start, end):
        self.closed_dates = set(
            ClosedDay.objects.filter(date__gte=start, date__lte=end).values_list(
                "date", flat=True
            )
        )
        self.opening_hours = {hours.weekday: hours for hours in OpeningHours.objects.all()}
        self.therapist_hours = {
            (hours.therapist_id, hours.weekday): hours
            for hours in TherapistHours.objects.all()
        }
        self.rooms = list(
            Room.objects.filter(is_active=True).order_by("display_order", "name")
        )
        range_start = local_dt(start, time(0, 0))
        range_end = local_dt(end + timedelta(days=1), time(0, 0)) + timedelta(
            minutes=BUFFER_MINUTES
        )
        self.bookings = list(
            Booking.objects.filter(
                status__in=ACTIVE_STATUSES,
                block__overlap=Range(range_start, range_end),
            )
        )
        self.blocks = list(
            BlockOut.objects.filter(
                block__overlap=Range(range_start, range_end),
            )
        )


def resolve_therapist(treatment, token):
    """Return (therapist_or_None, valid). 'any' means no preference."""
    if token in (None, "", "any"):
        return None, True
    therapist = treatment.therapists.filter(slug=token, is_active=True).first()
    if therapist is None:
        return None, False
    return therapist, True


def _overlaps(ranges, start, end):
    return any(r_start < end and r_end > start for r_start, r_end in ranges)


def free_slots(
    treatment,
    day,
    therapist=None,
    ignore_booking=None,
    now=None,
    ignore_window=False,
    cache=None,
):
    """All free start times for a treatment on a local date, in London time."""
    now = now or timezone.now()
    today = today_local(now)
    if not ignore_window and (day < today or day > today + timedelta(days=BOOKING_WINDOW_DAYS)):
        return []
    practice = practice_window(day, cache=cache)
    if practice is None:
        return []

    if therapist is not None:
        therapists = [therapist]
    else:
        therapists = list(
            treatment.therapists.filter(is_active=True).order_by("display_order", "last_name")
        )
    if not therapists:
        return []

    windows = {}
    for candidate in therapists:
        window = day_window(candidate, day, cache=cache)
        if window is not None:
            windows[candidate.id] = window
    if not windows:
        return []

    if cache is not None:
        rooms = cache.rooms
    else:
        rooms = list(Room.objects.filter(is_active=True).order_by("display_order", "name"))
    if not rooms:
        return []

    day_start = local_dt(day, time(0, 0))
    day_end = local_dt(day + timedelta(days=1), time(0, 0)) + timedelta(minutes=BUFFER_MINUTES)

    if cache is not None:
        bookings = [
            booking
            for booking in cache.bookings
            if booking.start < day_end
            and booking.end + timedelta(minutes=BUFFER_MINUTES) > day_start
        ]
        if ignore_booking is not None and ignore_booking.pk:
            bookings = [booking for booking in bookings if booking.pk != ignore_booking.pk]
        blocks = [
            block
            for block in cache.blocks
            if block.start < day_end and block.end > day_start
        ]
    else:
        bookings_qs = Booking.objects.filter(
            status__in=ACTIVE_STATUSES, block__overlap=Range(day_start, day_end)
        )
        if ignore_booking is not None and ignore_booking.pk:
            bookings_qs = bookings_qs.exclude(pk=ignore_booking.pk)
        bookings = list(bookings_qs)
        blocks = list(BlockOut.objects.filter(block__overlap=Range(day_start, day_end)))

    occupied_by_therapist = defaultdict(list)
    occupied_by_room = defaultdict(list)
    for booking in bookings:
        occupied = (booking.start, booking.end + timedelta(minutes=BUFFER_MINUTES))
        occupied_by_therapist[booking.therapist_id].append(occupied)
        occupied_by_room[booking.room_id].append(occupied)

    duration = timedelta(minutes=treatment.duration_minutes)
    earliest = min(w[0] for w in windows.values())
    latest = max(w[1] for w in windows.values())

    slots = []
    cursor = earliest
    while cursor + duration <= latest:
        if ignore_window or cursor > now:
            start = cursor
            end = cursor + duration
            occupied_end = end + timedelta(minutes=BUFFER_MINUTES)
            chosen = None
            for candidate in therapists:
                window = windows.get(candidate.id)
                if window is None or start < window[0] or end > window[1]:
                    continue
                if _overlaps(occupied_by_therapist.get(candidate.id, []), start, occupied_end):
                    continue
                for room in rooms:
                    if _overlaps(occupied_by_room.get(room.id, []), start, occupied_end):
                        continue
                    if any(
                        block.applies_to(candidate.id, room.id)
                        and block.start < occupied_end
                        and block.end > start
                        for block in blocks
                    ):
                        continue
                    chosen = (candidate, room)
                    break
                if chosen is not None:
                    break
            if chosen is not None:
                slots.append(Slot(start=start, end=end, therapist=chosen[0], room=chosen[1]))
        cursor += timedelta(minutes=SLOT_STEP_MINUTES)
    return slots


def find_slot_at(treatment, day, start, therapist=None, ignore_booking=None, now=None):
    for slot in free_slots(
        treatment, day, therapist=therapist, ignore_booking=ignore_booking, now=now
    ):
        if slot.start == start:
            return slot
    return None


def available_days(treatment, therapist=None, now=None, num_days=14, ignore_booking=None):
    """Next days with a count of free times, for the day step."""
    now = now or timezone.now()
    today, last = booking_window(now)
    days = []
    for offset in range(num_days):
        day = today + timedelta(days=offset)
        if day > last:
            break
        closed = practice_window(day) is None
        slots = (
            []
            if closed
            else free_slots(
                treatment,
                day,
                therapist=therapist,
                ignore_booking=ignore_booking,
                now=now,
            )
        )
        days.append(
            {
                "date": day,
                "weekday": day.strftime("%a"),
                "day_number": day.day,
                "month": day.strftime("%b"),
                "closed": closed,
                "count": len(slots),
                "is_today": day == today,
                "is_tomorrow": day == today + timedelta(days=1),
            }
        )
    return days


def next_free_appointment(
    treatment, therapist=None, now=None, num_days=BOOKING_WINDOW_DAYS, cache=None
):
    """The soonest free appointment for a treatment, searching day by day."""
    now = now or timezone.now()
    today, last = booking_window(now)
    for offset in range(num_days):
        day = today + timedelta(days=offset)
        if day > last:
            break
        slots = free_slots(
            treatment, day, therapist=therapist, now=now, cache=cache
        )
        if not slots:
            continue
        slot = slots[0]
        return {
            "start": slot.start,
            "day": day,
            "day_label": format_day(day),
            "time_label": slot.time_label,
            "free_count": len(slots),
        }
    return None


def blockout_conflicts(start, end, therapist=None, room=None):
    """Active bookings that a block-out for [start, end) would clash with."""
    candidates = Booking.objects.filter(
        status__in=ACTIVE_STATUSES, block__overlap=Range(start, end)
    ).select_related("therapist", "room", "customer", "treatment")
    conflicts = []
    for booking in candidates:
        if therapist is not None and booking.therapist_id != therapist.id:
            continue
        if room is not None and booking.room_id != room.id:
            continue
        conflicts.append(booking)
    return conflicts


def _advisory_lock(*days):
    keys = sorted({d.toordinal() for d in days})
    with connection.cursor() as cursor:
        for key in keys:
            cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [LOCK_NAMESPACE, key])


def get_or_create_customer(*, first_name, last_name, email, phone):
    email = email.strip().lower()
    first_name = first_name.strip()
    last_name = last_name.strip()
    phone = phone.strip()
    user = User.objects.filter(email=email, role=User.Role.CUSTOMER).first()
    customer = Customer.objects.filter(email=email).first()
    if customer is None:
        try:
            with transaction.atomic():
                customer = Customer.objects.create(
                    user=user,
                    first_name=first_name,
                    last_name=last_name,
                    email=email,
                    phone=phone,
                )
        except IntegrityError:
            customer = Customer.objects.get(email=email)
        return customer

    changed = []
    if first_name and customer.first_name != first_name:
        customer.first_name = first_name
        changed.append("first_name")
    if last_name and customer.last_name != last_name:
        customer.last_name = last_name
        changed.append("last_name")
    if phone and customer.phone != phone:
        customer.phone = phone
        changed.append("phone")
    if user is not None and customer.user_id != user.id:
        customer.user = user
        changed.append("user")
    if changed:
        customer.save(update_fields=changed)
    return customer


def create_booking(
    *,
    treatment,
    day,
    start,
    first_name,
    last_name,
    email,
    phone,
    note="",
    therapist_token="any",
    now=None,
    send_email=True,
):
    """Create a booking for an exact local start time.

    The database exclusion constraints are the final guard against double
    booking; the advisory lock keeps the check-and-insert tidy under load.
    """
    from .notifications import log_email

    now = now or timezone.now()
    if timezone.is_naive(start):
        start = start.replace(tzinfo=LONDON)
    start = start.astimezone(LONDON)
    today, last = booking_window(now)
    if day < today or day > last:
        raise SlotUnavailable("Appointments can be booked from today up to 60 days ahead.")
    if start <= now:
        raise SlotUnavailable("That time has already passed. Please choose a later time.")
    therapist, valid = resolve_therapist(treatment, therapist_token)
    if not valid:
        raise InvalidBooking("That therapist does not offer this treatment.")
    any_therapist = therapist is None

    with transaction.atomic():
        _advisory_lock(day)
        booking = None
        for _ in range(3):
            slot = find_slot_at(treatment, day, start, therapist=therapist, now=now)
            if slot is None:
                break
            customer = get_or_create_customer(
                first_name=first_name,
                last_name=last_name,
                email=email,
                phone=phone,
            )
            try:
                with transaction.atomic():
                    booking = Booking.objects.create(
                        customer=customer,
                        treatment=treatment,
                        therapist=slot.therapist,
                        room=slot.room,
                        start=slot.start,
                        end=slot.end,
                        status=Booking.Status.BOOKED,
                        note=(note or "").strip(),
                        price=treatment.price,
                        any_therapist=any_therapist,
                        created_at=now,
                    )
            except IntegrityError:
                booking = None
                continue
            break
        if booking is None:
            raise SlotUnavailable("Sorry, that time has just been taken. Please choose another time.")
        if send_email:
            log_email("confirmation", booking, when=now)
        return booking


def can_customer_change(booking, now=None):
    now = now or timezone.now()
    return (
        booking.status == Booking.Status.BOOKED
        and booking.start - now >= timedelta(hours=FREE_CANCELLATION_HOURS)
    )


def reschedule_booking(booking, *, day, start, by_staff=False, now=None, note=None):
    from .notifications import log_email

    now = now or timezone.now()
    if booking.status != Booking.Status.BOOKED:
        raise InvalidBooking("Only appointments that are still booked can be changed.")
    if not by_staff and booking.start - now < timedelta(hours=FREE_CANCELLATION_HOURS):
        raise CancellationNotAllowed(
            "Appointments can be changed online up to 24 hours before they start. "
            "Please call the practice to change this one."
        )
    if timezone.is_naive(start):
        start = start.replace(tzinfo=LONDON)
    start = start.astimezone(LONDON)
    today, last = booking_window(now)
    if day < today or day > last:
        raise SlotUnavailable("Appointments can be booked from today up to 60 days ahead.")
    if start <= now:
        raise SlotUnavailable("That time has already passed. Please choose a later time.")

    therapist = None if booking.any_therapist else booking.therapist
    with transaction.atomic():
        _advisory_lock(booking.start.astimezone(LONDON).date(), day)
        slot = find_slot_at(
            booking.treatment, day, start, therapist=therapist, ignore_booking=booking, now=now
        )
        if slot is None:
            raise SlotUnavailable("Sorry, that time is no longer available. Please choose another time.")
        try:
            with transaction.atomic():
                booking.therapist = slot.therapist
                booking.room = slot.room
                booking.start = slot.start
                booking.end = slot.end
                if note is not None:
                    booking.note = note.strip()
                booking.reminder_sent_at = None
                booking.save(
                    update_fields=[
                        "therapist",
                        "room",
                        "start",
                        "end",
                        "reminder_sent_at",
                        "updated_at",
                    ]
                )
        except IntegrityError:
            raise SlotUnavailable(
                "Sorry, that time has just been taken. Please choose another time."
            )
        log_email("changed", booking, when=now)
        return booking


def cancel_booking(booking, *, by_staff=False, now=None):
    from .notifications import log_email

    now = now or timezone.now()
    if booking.status != Booking.Status.BOOKED:
        raise InvalidBooking("Only appointments that are still booked can be cancelled.")
    if not by_staff and booking.start - now < timedelta(hours=FREE_CANCELLATION_HOURS):
        raise CancellationNotAllowed(
            "Appointments can be cancelled online up to 24 hours before they start. "
            "Please call the practice to cancel this one."
        )
    with transaction.atomic():
        booking.status = Booking.Status.CANCELLED
        booking.cancelled_at = now
        booking.save(update_fields=["status", "cancelled_at", "updated_at"])
        log_email("cancelled", booking, when=now)
        return booking


def mark_booking(booking, action):
    if action not in (Booking.Status.ARRIVED, Booking.Status.MISSED):
        raise InvalidBooking("Unknown action.")
    if booking.status == Booking.Status.CANCELLED:
        raise InvalidBooking("A cancelled appointment cannot be marked as arrived or missed.")
    booking.status = action
    booking.save(update_fields=["status", "updated_at"])
    return booking
