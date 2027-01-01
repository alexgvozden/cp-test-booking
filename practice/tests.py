import os
import subprocess
import threading
from datetime import date, time, timedelta, timezone as dt_timezone
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.db import IntegrityError, connections, transaction
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Customer, User
from practice.models import (
    BlockOut,
    Booking,
    ClosedDay,
    OpeningHours,
    OutgoingEmail,
    Room,
    Therapist,
    TherapistHours,
    Treatment,
)
from practice.notifications import log_email
from practice.scheduling import (
    BOOKING_WINDOW_DAYS,
    FREE_CANCELLATION_HOURS,
    LONDON,
    CancellationNotAllowed,
    InvalidBooking,
    SlotUnavailable,
    cancel_booking,
    create_booking,
    find_slot_at,
    format_when,
    free_slots,
    local_dt,
    parse_time,
    practice_window,
    reschedule_booking,
    today_local,
)

_customer_seq = 0


def next_weekday(offset=1):
    day = today_local() + timedelta(days=offset)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def weekday_after(day, gap=1):
    following = day + timedelta(days=gap)
    while following.weekday() >= 5:
        following += timedelta(days=1)
    return following


def next_sunday():
    day = today_local()
    while day.weekday() != 6:
        day += timedelta(days=1)
    return day


def make_customer(first_name="Test", last_name="Client", email=None, phone="07700 900123", user=None):
    global _customer_seq
    _customer_seq += 1
    return Customer.objects.create(
        user=user,
        first_name=first_name,
        last_name=last_name,
        email=email or f"client{_customer_seq}@example.com",
        phone=phone,
    )


def build_practice():
    p = SimpleNamespace()
    p.room1 = Room.objects.create(name="Room 1", display_order=1)
    p.room2 = Room.objects.create(name="Room 2", display_order=2)
    p.hannah = Therapist.objects.create(
        first_name="Hannah",
        last_name="Reed",
        slug="hannah-reed",
        title="Senior Physiotherapist",
        display_order=1,
    )
    p.marcus = Therapist.objects.create(
        first_name="Marcus",
        last_name="Bell",
        slug="marcus-bell",
        title="Sports Massage Therapist",
        display_order=2,
    )
    for weekday in range(0, 5):
        OpeningHours.objects.create(weekday=weekday, opens_at=time(8, 0), closes_at=time(18, 0))
        TherapistHours.objects.create(
            therapist=p.hannah, weekday=weekday, starts_at=time(8, 0), ends_at=time(18, 0)
        )
        TherapistHours.objects.create(
            therapist=p.marcus, weekday=weekday, starts_at=time(10, 0), ends_at=time(16, 0)
        )
    OpeningHours.objects.create(weekday=5, opens_at=time(9, 0), closes_at=time(13, 0))
    TherapistHours.objects.create(
        therapist=p.hannah, weekday=5, starts_at=time(9, 0), ends_at=time(13, 0)
    )
    OpeningHours.objects.create(weekday=6, is_closed=True)

    p.massage = Treatment.objects.create(
        name="Sports Massage",
        slug="sports-massage",
        category=Treatment.Category.MASSAGE,
        duration_minutes=60,
        price=Decimal("55.00"),
        summary="Targeted soft tissue work for active bodies.",
        description="A firm, focused treatment for people who train.",
    )
    p.massage.therapists.set([p.hannah, p.marcus])
    p.physio = Treatment.objects.create(
        name="Physiotherapy Follow-up",
        slug="physiotherapy-follow-up",
        category=Treatment.Category.PHYSIOTHERAPY,
        duration_minutes=30,
        price=Decimal("45.00"),
        summary="A shorter session to review progress.",
        description="For people who have already had an initial assessment.",
    )
    p.physio.therapists.set([p.hannah])
    p.full = Treatment.objects.create(
        name="Full Body Massage",
        slug="full-body-massage",
        category=Treatment.Category.MASSAGE,
        duration_minutes=90,
        price=Decimal("85.00"),
        summary="A longer treatment covering the whole body.",
        description="Ninety unhurried minutes from head to toe.",
    )
    p.full.therapists.set([p.hannah, p.marcus])
    p.staff = User.objects.create_superuser(
        email="owner@example.com",
        password="staff-pass-123",
        first_name="Helen",
        last_name="Marsh",
    )
    return p


class PracticeMixin:
    @classmethod
    def setUpTestData(cls):
        for key, value in vars(build_practice()).items():
            setattr(cls, key, value)

    def make_booking(
        self,
        *,
        treatment=None,
        therapist=None,
        room=None,
        day=None,
        at=time(10, 0),
        start=None,
        status=Booking.Status.BOOKED,
        customer=None,
        **extra,
    ):
        treatment = treatment or self.massage
        therapist = therapist or self.hannah
        room = room or self.room1
        if start is None:
            day = day or next_weekday()
            start = local_dt(day, at)
        end = start + timedelta(minutes=treatment.duration_minutes)
        fields = {
            "customer": customer or make_customer(),
            "treatment": treatment,
            "therapist": therapist,
            "room": room,
            "start": start,
            "end": end,
            "status": status,
            "price": treatment.price,
        }
        fields.update(extra)
        return Booking.objects.create(**fields)

    def book(
        self,
        day,
        hhmm,
        *,
        treatment=None,
        token="hannah-reed",
        now=None,
        email=None,
        **extra,
    ):
        return create_booking(
            treatment=treatment or self.massage,
            day=day,
            start=local_dt(day, parse_time(hhmm)),
            therapist_token=token,
            first_name=extra.pop("first_name", "Test"),
            last_name=extra.pop("last_name", "Client"),
            email=email or extra.pop("email_default", "client@example.com"),
            phone=extra.pop("phone", "07700 900123"),
            now=now,
            **extra,
        )


class PublicAndBookingTests(PracticeMixin, TestCase):
    def test_home_and_treatment_pages_show_prices_therapists_and_hours(self):
        response = self.client.get(reverse("home"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Sports Massage")
        self.assertContains(response, "£55")
        self.assertContains(response, "Hannah Reed")
        self.assertContains(response, "Marcus Bell")
        self.assertContains(response, "08:00–18:00")
        self.assertContains(response, "Sunday")
        self.assertContains(response, "Closed")

        detail = self.client.get(reverse("treatment_detail", kwargs={"slug": "sports-massage"}))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "A firm, focused treatment for people who train.")
        self.assertContains(detail, "60 minutes")
        self.assertContains(detail, reverse("book_therapist", kwargs={"treatment_slug": "sports-massage"}))
        self.assertContains(detail, 'src="/static/img/icons/massage.svg"', count=2)
        self.assertContains(detail, 'src="/static/img/icons/physiotherapy.svg"', count=1)

    def test_home_does_not_repeat_availability_searches(self):
        with patch("practice.scheduling.free_slots", wraps=free_slots) as search:
            response = self.client.get(reverse("home"))
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(search.call_count, 20)
        for treatment in response.context["treatments"]:
            self.assertIsNotNone(treatment.next_any)
            for row in treatment.therapist_rows:
                self.assertIsNotNone(row["next_free"])
        for therapist in response.context["therapists"]:
            self.assertIsNotNone(therapist.next_free)

    def test_booking_flow_creates_booking_mail_and_shows_in_my_bookings(self):
        customer_user = User.objects.create_user(
            email="tom.whitaker@example.com",
            password="client-pass-123",
            first_name="Tom",
            last_name="Whitaker",
            role=User.Role.CUSTOMER,
        )
        make_customer("Tom", "Whitaker", email="tom.whitaker@example.com", user=customer_user)
        day = next_weekday(2)
        url = reverse(
            "book_details",
            kwargs={
                "treatment_slug": "sports-massage",
                "therapist_token": "hannah-reed",
                "date_str": day.isoformat(),
                "time_str": "10:00",
            },
        )
        form_page = self.client.get(url)
        self.assertEqual(form_page.status_code, 200)
        self.assertContains(form_page, "Hannah Reed")
        self.assertContains(form_page, "10:00–11:00")

        response = self.client.post(
            url,
            {
                "first_name": "Tom",
                "last_name": "Whitaker",
                "email": "tom.whitaker@example.com",
                "phone": "07700 900142",
                "note": "Lower back stiffness.",
            },
        )
        booking = Booking.objects.get()
        self.assertRedirects(response, reverse("booking_detail", kwargs={"token": booking.token}))
        self.assertEqual(booking.status, Booking.Status.BOOKED)
        self.assertEqual(booking.therapist, self.hannah)
        self.assertEqual(booking.room, self.room1)
        self.assertEqual(booking.start, local_dt(day, time(10, 0)))
        self.assertEqual(booking.end, local_dt(day, time(11, 0)))
        self.assertEqual(booking.customer.user, customer_user)
        self.assertEqual(booking.note, "Lower back stiffness.")
        self.assertTrue(OutgoingEmail.objects.filter(kind="confirmation", booking=booking).exists())

        confirm = self.client.get(response.url)
        self.assertContains(confirm, booking.reference)
        self.assertContains(confirm, "Sports Massage")
        self.assertContains(confirm, "Change appointment")

        sign_in = self.client.post(
            reverse("sign_in"),
            {"username": "tom.whitaker@example.com", "password": "client-pass-123"},
        )
        self.assertRedirects(sign_in, reverse("my_bookings"))
        mine = self.client.get(reverse("my_bookings"))
        self.assertContains(mine, booking.reference)
        self.assertContains(mine, "Sports Massage")

    def test_hours_days_off_and_60_day_window(self):
        day = next_weekday()
        hannah_slots = free_slots(self.physio, day, self.hannah)
        self.assertEqual(hannah_slots[0].time_label, "08:00")
        self.assertEqual(hannah_slots[-1].time_label, "17:30")
        self.assertEqual(len(hannah_slots), 39)

        marcus_slots = free_slots(self.massage, day, self.marcus)
        self.assertEqual(marcus_slots[0].time_label, "10:00")
        self.assertEqual(marcus_slots[-1].time_label, "15:00")

        sunday = next_sunday()
        self.assertIsNone(practice_window(sunday))
        self.assertEqual(free_slots(self.physio, sunday), [])

        closed_day = weekday_after(day, 2)
        ClosedDay.objects.create(date=closed_day, reason="Staff training day")
        self.assertIsNone(practice_window(closed_day))
        self.assertEqual(free_slots(self.physio, closed_day), [])

        today = today_local()
        late_now = local_dt(day, time(17, 0))
        late_slots = free_slots(self.physio, day, self.hannah, now=late_now)
        self.assertEqual(late_slots[0].time_label, "17:15")
        self.assertNotIn("17:00", [s.time_label for s in late_slots])

        self.assertEqual(free_slots(self.physio, today - timedelta(days=1)), [])
        self.assertEqual(
            free_slots(self.physio, today + timedelta(days=BOOKING_WINDOW_DAYS + 1)), []
        )
        last_allowed = today + timedelta(days=BOOKING_WINDOW_DAYS)
        if last_allowed.weekday() < 5:
            self.assertTrue(
                any(
                    s.start == local_dt(last_allowed, time(8, 0))
                    for s in free_slots(self.physio, last_allowed)
                )
            )

        past_page = self.client.get(
            reverse(
                "book_time",
                kwargs={
                    "treatment_slug": "sports-massage",
                    "therapist_token": "any",
                    "date_str": (today - timedelta(days=1)).isoformat(),
                },
            )
        )
        self.assertContains(past_page, "past")
        far_page = self.client.get(
            reverse(
                "book_time",
                kwargs={
                    "treatment_slug": "sports-massage",
                    "therapist_token": "any",
                    "date_str": (today + timedelta(days=BOOKING_WINDOW_DAYS + 1)).isoformat(),
                },
            )
        )
        self.assertContains(far_page, "60 days")

    def test_treatment_length_plus_ten_minute_changeover(self):
        day = next_weekday()
        first = self.book(day, "10:00", treatment=self.massage)
        self.assertEqual(first.block.lower, local_dt(day, time(10, 0)))
        self.assertEqual(first.block.upper, local_dt(day, time(11, 10)))

        hannah_labels = [s.time_label for s in free_slots(self.massage, day, self.hannah)]
        self.assertNotIn("10:00", hannah_labels)
        self.assertNotIn("11:00", hannah_labels)
        self.assertNotIn("11:10", hannah_labels)  # grid is 15 minutes; 11:15 is the first allowed
        self.assertIn("11:15", hannah_labels)
        self.assertIsNone(
            find_slot_at(self.massage, day, local_dt(day, time(11, 5)), therapist=self.hannah)
        )
        self.assertIsNotNone(
            find_slot_at(self.massage, day, local_dt(day, time(11, 15)), therapist=self.hannah)
        )

        # Another therapist is unaffected at the same time.
        marcus_slots = free_slots(self.massage, day, self.marcus)
        self.assertIn("10:00", [s.time_label for s in marcus_slots])

        # 30 minute appointment at 13:00 blocks the next 10 minutes after it ends.
        self.book(day, "13:00", treatment=self.physio)
        physio_labels = [s.time_label for s in free_slots(self.physio, day, self.hannah)]
        self.assertNotIn("13:30", physio_labels)
        self.assertIn("13:45", physio_labels)

        # 90 minute appointment.
        long_booking = self.make_booking(
            treatment=self.full, therapist=self.hannah, room=self.room2, day=day, at=time(14, 0)
        )
        self.assertEqual(long_booking.end, local_dt(day, time(15, 30)))
        self.assertEqual(long_booking.block.upper, local_dt(day, time(15, 40)))

    def test_database_constraints_prevent_therapist_and_room_double_booking(self):
        day = next_weekday()
        self.make_booking(therapist=self.hannah, room=self.room1, day=day, at=time(10, 0))

        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make_booking(therapist=self.hannah, room=self.room2, day=day, at=time(10, 0))
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make_booking(therapist=self.marcus, room=self.room1, day=day, at=time(10, 0))

        # Two therapists in two rooms at once is fine.
        second = self.make_booking(therapist=self.marcus, room=self.room2, day=day, at=time(10, 0))
        self.assertEqual(second.status, Booking.Status.BOOKED)

        # Cancelled bookings release the therapist and the room.
        cancelled = self.make_booking(
            therapist=self.hannah,
            room=self.room1,
            day=day,
            at=time(11, 15),
            status=Booking.Status.CANCELLED,
        )
        replacement = self.make_booking(
            therapist=self.hannah, room=self.room1, day=day, at=time(11, 15)
        )
        self.assertNotEqual(cancelled.pk, replacement.pk)

    def test_any_therapist_and_room_matching(self):
        day = next_weekday()
        self.make_booking(therapist=self.hannah, room=self.room1, day=day, at=time(10, 0))

        any_booking = self.book(day, "10:00", token="any")
        self.assertEqual(any_booking.therapist, self.marcus)
        self.assertEqual(any_booking.room, self.room2)
        self.assertTrue(any_booking.any_therapist)

        with self.assertRaises(SlotUnavailable):
            self.book(day, "10:00", token="any")

        # If Room 2 is busy, a named therapist takes Room 1.
        other_day = weekday_after(day)
        self.make_booking(therapist=self.hannah, room=self.room2, day=other_day, at=time(10, 0))
        marcus_booking = self.book(other_day, "10:00", token="marcus-bell")
        self.assertEqual(marcus_booking.therapist, self.marcus)
        self.assertEqual(marcus_booking.room, self.room1)

    def test_reschedule_and_cancel_rules_with_24_hour_cutoff(self):
        day = next_weekday(3)
        booking = self.book(day, "10:00", email="jo@example.com", first_name="Jo", last_name="Bloggs")
        Booking.objects.filter(pk=booking.pk).update(reminder_sent_at=timezone.now())
        booking.refresh_from_db()

        detail_url = reverse("booking_detail", kwargs={"token": booking.token})
        page = self.client.get(detail_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, booking.reference)
        self.assertContains(page, "Change appointment")
        self.assertContains(page, "Cancel appointment")

        new_day = weekday_after(day, 2)
        change_url = reverse(
            "booking_change_time",
            kwargs={"token": booking.token, "date_str": new_day.isoformat()},
        )
        change_page = self.client.get(change_url)
        self.assertContains(change_page, "Free times")
        response = self.client.post(change_url, {"time": "14:00"})
        self.assertRedirects(response, detail_url)
        booking.refresh_from_db()
        self.assertEqual(booking.start, local_dt(new_day, time(14, 0)))
        self.assertIsNone(booking.reminder_sent_at)
        self.assertTrue(OutgoingEmail.objects.filter(kind="changed", booking=booking).exists())
        old_day_slots = [s.start for s in free_slots(self.massage, day, self.hannah)]
        self.assertIn(local_dt(day, time(10, 0)), old_day_slots)

        # Cancellation and changes stop inside 24 hours.
        with self.assertRaises(CancellationNotAllowed):
            cancel_booking(booking, now=booking.start - timedelta(hours=FREE_CANCELLATION_HOURS - 1))
        with self.assertRaises(CancellationNotAllowed):
            reschedule_booking(
                booking,
                day=day,
                start=local_dt(day, time(15, 0)),
                now=booking.start - timedelta(hours=FREE_CANCELLATION_HOURS - 1),
            )

        soon_start = timezone.now() + timedelta(hours=12)
        soon = self.make_booking(
            treatment=self.physio,
            therapist=self.hannah,
            room=self.room2,
            start=soon_start,
            customer=make_customer("Soon", "Client"),
        )
        soon_url = reverse("booking_detail", kwargs={"token": soon.token})
        cancel_url = reverse("booking_cancel", kwargs={"token": soon.token})
        self.assertEqual(self.client.get(cancel_url).status_code, 302)
        resp = self.client.post(cancel_url)
        self.assertRedirects(resp, soon_url)
        soon.refresh_from_db()
        self.assertEqual(soon.status, Booking.Status.BOOKED)

        # Far enough ahead: cancel online through the page.
        cancel_page = self.client.get(reverse("booking_cancel", kwargs={"token": booking.token}))
        self.assertEqual(cancel_page.status_code, 200)
        self.assertContains(cancel_page, "Cancel this appointment?")
        response = self.client.post(reverse("booking_cancel", kwargs={"token": booking.token}))
        self.assertRedirects(response, detail_url)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CANCELLED)
        self.assertIsNotNone(booking.cancelled_at)
        self.assertTrue(OutgoingEmail.objects.filter(kind="cancelled", booking=booking).exists())
        self.assertEqual(
            self.client.get(detail_url).status_code, 200
        )
        self.assertContains(self.client.get(detail_url), "has been cancelled")
        # The cancelled slot is available again.
        self.assertIn(
            booking.start,
            [s.start for s in free_slots(self.massage, new_day, self.hannah)],
        )

    def test_europe_london_summer_time(self):
        summer = local_dt(date(2027, 7, 15), time(10, 0))
        self.assertEqual(summer.utcoffset(), timedelta(hours=1))
        self.assertEqual(summer.astimezone(dt_timezone.utc).hour, 9)
        winter = local_dt(date(2027, 1, 15), time(10, 0))
        self.assertEqual(winter.utcoffset(), timedelta(hours=0))
        self.assertEqual(winter.astimezone(dt_timezone.utc).hour, 10)
        # Clocks go forward on 28 March 2027 and back on 31 October 2027.
        self.assertEqual(
            local_dt(date(2027, 3, 28), time(9, 0)).astimezone(dt_timezone.utc).hour, 8
        )
        self.assertEqual(
            local_dt(date(2027, 10, 31), time(9, 0)).astimezone(dt_timezone.utc).hour, 9
        )
        self.assertEqual(
            format_when(summer), "Thursday 15 July 2027 at 10:00",
        )

        booking = self.make_booking(
            start=summer,
            customer=make_customer("Summer", "Visitor"),
        )
        booking.refresh_from_db()
        self.assertEqual(booking.start.astimezone(dt_timezone.utc).hour, 9)
        page = self.client.get(reverse("booking_detail", kwargs={"token": booking.token}))
        self.assertContains(page, "15 July 2027, 10:00–11:00")

    def test_booking_validation_rejects_bad_input_and_taken_times(self):
        day = next_weekday()
        taken = self.book(day, "10:00", treatment=self.physio)
        url = reverse(
            "book_details",
            kwargs={
                "treatment_slug": "physiotherapy-follow-up",
                "therapist_token": "hannah-reed",
                "date_str": day.isoformat(),
                "time_str": "10:00",
            },
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Booking.objects.count(), 1)

        free_url = reverse(
            "book_details",
            kwargs={
                "treatment_slug": "physiotherapy-follow-up",
                "therapist_token": "hannah-reed",
                "date_str": day.isoformat(),
                "time_str": "11:00",
            },
        )
        bad = self.client.post(free_url, {"first_name": "", "last_name": "", "email": "nope", "phone": "12"})
        self.assertEqual(bad.status_code, 200)
        self.assertContains(bad, "Please enter your first name.")
        self.assertContains(bad, "Please enter a valid email address")
        self.assertEqual(Booking.objects.count(), 1)

        now = timezone.now()
        with self.assertRaises(SlotUnavailable):
            create_booking(
                treatment=self.physio,
                day=today_local(now),
                start=now - timedelta(hours=1),
                therapist_token="hannah-reed",
                first_name="A",
                last_name="B",
                email="a@example.com",
                phone="07700 900123",
                now=now,
            )
        with self.assertRaises(SlotUnavailable):
            create_booking(
                treatment=self.physio,
                day=today_local(now) + timedelta(days=BOOKING_WINDOW_DAYS + 1),
                start=local_dt(today_local(now) + timedelta(days=BOOKING_WINDOW_DAYS + 1), time(9, 0)),
                therapist_token="hannah-reed",
                first_name="A",
                last_name="B",
                email="a@example.com",
                phone="07700 900123",
                now=now,
            )
        with self.assertRaises(InvalidBooking):
            self.book(day, "12:00", treatment=self.physio, token="marcus-bell")
        self.assertEqual(taken.status, Booking.Status.BOOKED)


class ConcurrencyTests(TransactionTestCase):
    def setUp(self):
        for key, value in vars(build_practice()).items():
            setattr(self, key, value)

    def test_two_people_booking_the_same_time_at_once_only_one_wins(self):
        day = next_weekday()
        barrier = threading.Barrier(2)
        results = []
        lock = threading.Lock()

        def attempt(email):
            try:
                barrier.wait(timeout=5)
                booking = create_booking(
                    treatment=self.massage,
                    day=day,
                    start=local_dt(day, time(10, 0)),
                    therapist_token="hannah-reed",
                    first_name="Racer",
                    last_name=email.split("@")[0],
                    email=email,
                    phone="07700 900123",
                )
                outcome = ("booked", booking.reference)
            except SlotUnavailable:
                outcome = ("taken", None)
            finally:
                connections.close_all()
            with lock:
                results.append(outcome)

        threads = [
            threading.Thread(target=attempt, args=("one@example.com",)),
            threading.Thread(target=attempt, args=("two@example.com",)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)

        outcomes = sorted(result[0] for result in results)
        self.assertEqual(outcomes, ["booked", "taken"])
        active = Booking.objects.filter(
            therapist=self.hannah, start=local_dt(day, time(10, 0)), status__in=("booked", "arrived")
        )
        self.assertEqual(active.count(), 1)


class StaffTests(PracticeMixin, TestCase):
    def setUp(self):
        self.client.force_login(self.staff)

    def make_customer_user(self):
        user = User.objects.create_user(
            email="customer@example.com", password="client-pass-123", role=User.Role.CUSTOMER
        )
        return user

    def test_staff_access_day_week_and_marking_bookings(self):
        day = next_weekday()
        booking = self.book(
            day, "10:00", email="jane@example.com", first_name="Jane", last_name="Doe"
        )
        second = self.book(
            day, "12:00", email="sam@example.com", first_name="Sam", last_name="Roe"
        )

        day_url = reverse("staff_day") + f"?date={day.isoformat()}"
        day_response = self.client.get(day_url)
        self.assertEqual(day_response.status_code, 200)
        self.assertContains(day_response, "Jane Doe")
        self.assertContains(day_response, "Sports Massage")
        self.assertContains(day_response, "Room 1")

        week_url = reverse("staff_week") + f"?date={day.isoformat()}"
        week_response = self.client.get(week_url)
        self.assertEqual(week_response.status_code, 200)
        self.assertContains(week_response, "Hannah Reed")
        self.assertContains(week_response, "Marcus Bell")
        filtered = self.client.get(week_url + f"&therapist={self.marcus.pk}")
        self.assertEqual(filtered.status_code, 200)
        self.assertContains(filtered, "Marcus Bell")

        status_url = reverse("staff_booking_status", kwargs={"pk": booking.pk})
        self.client.post(status_url, {"action": "arrived", "next": day_url})
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.ARRIVED)

        self.client.post(status_url, {"action": "missed", "next": day_url})
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.MISSED)

        self.client.post(
            reverse("staff_booking_status", kwargs={"pk": second.pk}),
            {"action": "cancel", "next": day_url},
        )
        second.refresh_from_db()
        self.assertEqual(second.status, Booking.Status.CANCELLED)
        self.assertTrue(OutgoingEmail.objects.filter(kind="cancelled", booking=second).exists())

        self.client.post(
            reverse("staff_booking_status", kwargs={"pk": second.pk}),
            {"action": "arrived", "next": day_url},
        )
        second.refresh_from_db()
        self.assertEqual(second.status, Booking.Status.CANCELLED)

        customer_user = self.make_customer_user()
        self.client.force_login(customer_user)
        self.assertEqual(self.client.get(day_url).status_code, 403)
        self.client.logout()
        anonymous = self.client.get(day_url)
        self.assertEqual(anonymous.status_code, 302)
        self.assertIn(reverse("sign_in"), anonymous.url)

    def test_block_out_time_removes_slots_and_rejects_bookings_overlap(self):
        day = next_weekday()
        block_url = reverse("staff_block")
        response = self.client.post(
            block_url,
            {
                "date": day.isoformat(),
                "start_time": "10:00",
                "end_time": "12:00",
                "therapist": self.hannah.pk,
                "room": "",
                "reason": "Training",
            },
        )
        self.assertEqual(response.status_code, 302)
        block = BlockOut.objects.get()
        self.assertEqual(block.therapist, self.hannah)
        self.assertIsNone(block.room)
        self.assertEqual(block.created_by, self.staff)

        hannah_labels = [s.time_label for s in free_slots(self.physio, day, self.hannah)]
        self.assertNotIn("10:00", hannah_labels)
        self.assertNotIn("11:45", hannah_labels)
        self.assertIn("12:00", hannah_labels)
        marcus_slots = [s.time_label for s in free_slots(self.massage, day, self.marcus)]
        self.assertIn("10:00", marcus_slots)

        # A whole-practice block removes the time for everyone.
        self.client.post(
            block_url,
            {
                "date": day.isoformat(),
                "start_time": "14:00",
                "end_time": "15:00",
                "therapist": "",
                "room": "",
                "reason": "Team meeting",
            },
        )
        self.assertEqual(BlockOut.objects.count(), 2)
        self.assertNotIn("14:00", [s.time_label for s in free_slots(self.massage, day, self.marcus)])
        self.assertNotIn("14:00", [s.time_label for s in free_slots(self.physio, day, self.hannah)])
        self.assertIn("15:00", [s.time_label for s in free_slots(self.massage, day, self.marcus)])

        # Blocks cannot overlap an existing booking.
        self.book(day, "09:00", treatment=self.physio)
        overlap = self.client.post(
            block_url,
            {
                "date": day.isoformat(),
                "start_time": "09:00",
                "end_time": "10:00",
                "therapist": self.hannah.pk,
                "room": "",
                "reason": "Should fail",
            },
        )
        self.assertEqual(overlap.status_code, 200)
        self.assertContains(overlap, "overlaps with existing bookings")
        self.assertEqual(BlockOut.objects.count(), 2)

        # Removing the block opens the diary again.
        delete = self.client.post(reverse("staff_block_delete", kwargs={"pk": block.pk}))
        self.assertEqual(delete.status_code, 302)
        self.assertFalse(BlockOut.objects.filter(pk=block.pk).exists())
        self.assertIn("10:00", [s.time_label for s in free_slots(self.physio, day, self.hannah)])

    def test_customer_search_and_history(self):
        customer = make_customer("Sophie", "Turner", email="sophie.turner@example.com", phone="07700 900333")
        past_day = today_local() - timedelta(days=7)
        self.make_booking(
            therapist=self.hannah,
            room=self.room1,
            day=past_day,
            at=time(10, 0),
            status=Booking.Status.ARRIVED,
            customer=customer,
        )
        future = self.make_booking(
            therapist=self.marcus,
            room=self.room2,
            day=next_weekday(),
            at=time(11, 0),
            customer=customer,
        )
        search = self.client.get(reverse("staff_customers"), {"q": "sophie"})
        self.assertEqual(search.status_code, 200)
        self.assertContains(search, "Sophie Turner")
        self.assertContains(search, "sophie.turner@example.com")

        by_phone = self.client.get(reverse("staff_customers"), {"q": "07700 900333"})
        self.assertContains(by_phone, "Sophie Turner")

        none_found = self.client.get(reverse("staff_customers"), {"q": "zzzz-no-match"})
        self.assertContains(none_found, "No customers found")

        history = self.client.get(reverse("staff_customer_detail", kwargs={"pk": customer.pk}))
        self.assertEqual(history.status_code, 200)
        self.assertContains(history, "Sports Massage")
        self.assertContains(history, future.reference)
        self.assertContains(history, "Attended")

    def test_customer_detail_without_attended_visits(self):
        customer = make_customer("New", "Client")
        response = self.client.get(reverse("staff_customer_detail", kwargs={"pk": customer.pk}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "First visit")
        self.assertContains(response, "–")

        self.make_booking(
            therapist=self.hannah,
            room=self.room1,
            day=next_weekday(),
            at=time(10, 0),
            status=Booking.Status.CANCELLED,
            customer=customer,
        )
        response = self.client.get(reverse("staff_customer_detail", kwargs={"pk": customer.pk}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "First visit")


class WorkerTests(PracticeMixin, TestCase):
    def test_worker_sends_due_messages_once_and_is_idempotent(self):
        now = timezone.now()
        due_a = self.make_booking(
            treatment=self.massage,
            therapist=self.hannah,
            room=self.room1,
            start=now + timedelta(hours=12),
            customer=make_customer("Due", "Reminder"),
        )
        not_due_b = self.make_booking(
            treatment=self.massage,
            therapist=self.hannah,
            room=self.room2,
            start=now + timedelta(hours=36),
            customer=make_customer("Later", "Reminder"),
        )
        cancelled_c = self.make_booking(
            treatment=self.massage,
            therapist=self.hannah,
            room=self.room1,
            start=now + timedelta(hours=12, minutes=30),
            status=Booking.Status.CANCELLED,
            customer=make_customer("Cancelled", "Client"),
        )
        thanks_d = self.make_booking(
            treatment=self.massage,
            therapist=self.hannah,
            room=self.room2,
            start=now - timedelta(hours=3),
            status=Booking.Status.ARRIVED,
            customer=make_customer("Recent", "Visitor"),
        )
        missed_e = self.make_booking(
            treatment=self.massage,
            therapist=self.marcus,
            room=self.room1,
            start=now - timedelta(hours=4),
            status=Booking.Status.MISSED,
            customer=make_customer("Missed", "Client"),
        )
        already_f = self.make_booking(
            treatment=self.massage,
            therapist=self.marcus,
            room=self.room2,
            start=now - timedelta(hours=6),
            status=Booking.Status.ARRIVED,
            thanks_sent_at=now - timedelta(hours=5, minutes=50),
            customer=make_customer("Thanked", "Client"),
        )
        reminded_g = self.make_booking(
            treatment=self.massage,
            therapist=self.marcus,
            room=self.room2,
            start=now + timedelta(hours=1),
            reminder_sent_at=now - timedelta(hours=2),
            customer=make_customer("Already", "Told"),
        )
        past_booked_h = self.make_booking(
            treatment=self.physio,
            therapist=self.hannah,
            room=self.room1,
            start=now - timedelta(minutes=90),
            customer=make_customer("Just", "Finished"),
        )

        out = StringIO()
        call_command("run_worker", "--once", stdout=out)
        self.assertIn("1 reminder(s) and 2 thank-you(s)", out.getvalue())

        due_a.refresh_from_db()
        self.assertIsNotNone(due_a.reminder_sent_at)
        self.assertEqual(OutgoingEmail.objects.filter(kind="reminder").count(), 1)
        self.assertTrue(OutgoingEmail.objects.filter(kind="reminder", booking=due_a).exists())
        not_due_b.refresh_from_db()
        self.assertIsNone(not_due_b.reminder_sent_at)
        cancelled_c.refresh_from_db()
        self.assertIsNone(cancelled_c.reminder_sent_at)

        thanks_d.refresh_from_db()
        past_booked_h.refresh_from_db()
        missed_e.refresh_from_db()
        already_f.refresh_from_db()
        self.assertIsNotNone(thanks_d.thanks_sent_at)
        self.assertIsNotNone(past_booked_h.thanks_sent_at)
        self.assertIsNone(missed_e.thanks_sent_at)
        self.assertEqual(OutgoingEmail.objects.filter(kind="thanks").count(), 2)
        self.assertFalse(OutgoingEmail.objects.filter(kind="thanks", booking=missed_e).exists())
        self.assertFalse(OutgoingEmail.objects.filter(kind="thanks", booking=already_f).exists())
        self.assertEqual(OutgoingEmail.objects.filter(kind="reminder", booking=reminded_g).count(), 0)

        total = OutgoingEmail.objects.count()
        call_command("run_worker", "--once", stdout=StringIO())
        self.assertEqual(OutgoingEmail.objects.count(), total)

        self.client.force_login(self.staff)
        mail_page = self.client.get(reverse("staff_mail"))
        self.assertContains(mail_page, "Reminder: your appointment")
        self.assertContains(mail_page, due_a.customer.email)


class SeedTests(TestCase):
    def test_seed_command_loads_believable_data_once(self):
        out = StringIO()
        call_command("seed_data", "--if-empty", stdout=out)
        self.assertIn("3 therapists, 8 treatments, 40 customers", out.getvalue())

        self.assertEqual(Therapist.objects.count(), 3)
        self.assertEqual(Treatment.objects.count(), 8)
        self.assertEqual(Customer.objects.count(), 40)
        self.assertGreaterEqual(Booking.objects.count(), 150)
        self.assertLessEqual(Booking.objects.count(), 151)
        self.assertEqual(
            set(Treatment.objects.values_list("duration_minutes", flat=True)), {30, 45, 60, 90}
        )
        self.assertEqual(Room.objects.count(), 2)
        self.assertEqual(OpeningHours.objects.count(), 7)

        today = today_local()
        closed_dates = set(ClosedDay.objects.values_list("date", flat=True))
        for booking in Booking.objects.select_related("treatment"):
            local_start = booking.start.astimezone(LONDON)
            day = local_start.date()
            self.assertGreaterEqual(day, today - timedelta(days=28))
            self.assertLessEqual(day, today + timedelta(days=28))
            self.assertNotEqual(day.weekday(), 6)
            self.assertNotIn(day, closed_dates)
            self.assertEqual(
                booking.end - booking.start, timedelta(minutes=booking.treatment.duration_minutes)
            )
        self.assertTrue(OutgoingEmail.objects.exists())
        self.assertTrue(OutgoingEmail.objects.filter(kind="confirmation").exists())

        # Sign in with the seeded staff and customer details.
        sign_in = self.client.post(
            reverse("sign_in"),
            {"username": "helen@lindenphysio.example", "password": "letmein-please"},
        )
        self.assertRedirects(sign_in, reverse("staff_day"))
        self.client.post(reverse("sign_out"))
        sign_in_customer = self.client.post(
            reverse("sign_in"),
            {"username": "tom.whitaker@example.com", "password": "letmein-please"},
        )
        self.assertRedirects(sign_in_customer, reverse("my_bookings"))
        tom_booking = Booking.objects.filter(customer__email="tom.whitaker@example.com").first()
        self.assertIsNotNone(tom_booking)
        mine = self.client.get(reverse("my_bookings"))
        self.assertContains(mine, tom_booking.reference)

        counts = (
            Therapist.objects.count(),
            Treatment.objects.count(),
            Customer.objects.count(),
            Booking.objects.count(),
            OutgoingEmail.objects.count(),
        )
        again = StringIO()
        call_command("seed_data", "--if-empty", stdout=again)
        self.assertIn("already has data", again.getvalue())
        self.assertEqual(
            counts,
            (
                Therapist.objects.count(),
                Treatment.objects.count(),
                Customer.objects.count(),
                Booking.objects.count(),
                OutgoingEmail.objects.count(),
            ),
        )


class TreatmentFinderTests(SimpleTestCase):
    def test_filter_with_no_matches_updates_summary_and_shows_empty_state(self):
        script = """
const fs = require("fs");
const vm = require("vm");
const code = fs.readFileSync(process.env.TREATMENT_FINDER_JS, "utf8");
function card(category, text, slot, label) {
  return {
    textContent: text,
    hidden: false,
    getAttribute: (name) => (name === "data-category" ? category : null),
    dataset: { nextSlot: slot, nextLabel: label },
  };
}
const cards = [
  card("massage", "Sports Massage", "2025-01-06T09:00", "Monday at 09:00"),
  card("physiotherapy", "Physiotherapy Follow-up", "2025-01-07T10:00", "Tuesday at 10:00"),
];
const elements = {
  "treatment-grid": {
    querySelectorAll: (selector) => (selector === ".treatment-card" ? cards : []),
  },
  "treatment-search": {
    value: "",
    addEventListener(event, handler) {
      if (event === "input") this.onInput = handler;
    },
  },
  "treatment-summary": { textContent: "Showing all 2 treatments" },
  "treatment-next": { textContent: "Next available: Monday at 09:00" },
  "treatment-no-matches": { hidden: true },
};
const document = {
  getElementById: (id) => elements[id] || null,
  querySelectorAll: () => [],
};
vm.runInNewContext(code, { document });

const search = elements["treatment-search"];
search.value = "no such treatment";
search.onInput();
if (elements["treatment-no-matches"].hidden) {
  throw new Error("empty state should be visible");
}
if (elements["treatment-summary"].textContent !== "Showing 0 of 2 treatments") {
  throw new Error("unexpected summary: " + elements["treatment-summary"].textContent);
}
if (elements["treatment-next"].textContent !== "No matching treatments") {
  throw new Error("unexpected next available message: " + elements["treatment-next"].textContent);
}

search.value = "massage";
search.onInput();
if (elements["treatment-next"].textContent !== "Next available: Monday at 09:00") {
  throw new Error("unexpected next available: " + elements["treatment-next"].textContent);
}
if (!elements["treatment-no-matches"].hidden) {
  throw new Error("empty state should be hidden when treatments match");
}
"""
        js_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "static",
            "js",
            "treatment-finder.js",
        )
        env = dict(os.environ, TREATMENT_FINDER_JS=js_path)
        result = subprocess.run(
            ["node", "-e", script],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
