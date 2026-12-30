"""Fill an empty database with the practice's own team, treatments and a
believable set of clients and appointments around today's date."""

import os
import random
from datetime import time, timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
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
    Weekday,
)
from practice.notifications import log_email
from practice.scheduling import (
    LOCK_NAMESPACE,
    free_slots,
    practice_window,
    today_local,
)

STAFF_EMAIL = "helen@lindenphysio.co.uk"
CUSTOMER_EMAIL = "tom.whitaker@example.com"

THERAPISTS = [
    {
        "slug": "hannah-reed",
        "first_name": "Hannah",
        "last_name": "Reed",
        "title": "Senior Physiotherapist",
        "photo": "img/therapists/hannah-reed.svg",
        "display_order": 1,
        "bio": (
            "Hannah has worked as a physiotherapist for over twelve years, "
            "specialising in back, neck and shoulder pain. She takes time to "
            "understand what is getting in the way of your movement and builds a "
            "plan around your goals, whether that is returning to sport or simply "
            "getting through the day more comfortably."
        ),
        "hours": [
            ("monday", time(8, 0), time(16, 0)),
            ("tuesday", time(8, 0), time(16, 0)),
            ("wednesday", time(8, 0), time(16, 0)),
            ("thursday", time(8, 0), time(16, 0)),
            ("friday", time(8, 0), time(16, 0)),
        ],
    },
    {
        "slug": "marcus-bell",
        "first_name": "Marcus",
        "last_name": "Bell",
        "title": "Sports Massage Therapist",
        "photo": "img/therapists/marcus-bell.svg",
        "display_order": 2,
        "bio": (
            "Marcus works with runners, cyclists and desk-bound athletes alike, "
            "using sports and deep tissue massage to ease tight muscles, improve "
            "mobility and speed up recovery. He is particularly interested in "
            "running injuries and helping people recover well between sessions."
        ),
        "hours": [
            ("tuesday", time(11, 0), time(19, 0)),
            ("wednesday", time(11, 0), time(19, 0)),
            ("thursday", time(11, 0), time(19, 0)),
            ("friday", time(11, 0), time(19, 0)),
            ("saturday", time(9, 0), time(14, 0)),
        ],
    },
    {
        "slug": "priya-nair",
        "first_name": "Priya",
        "last_name": "Nair",
        "title": "Physiotherapist & Massage Therapist",
        "photo": "img/therapists/priya-nair.svg",
        "display_order": 3,
        "bio": (
            "Priya combines physiotherapy with remedial and pregnancy massage, so "
            "treatment can follow what your body needs on the day. She has a "
            "special interest in women's health and supporting people back to "
            "activity after injury."
        ),
        "hours": [
            ("monday", time(12, 0), time(20, 0)),
            ("tuesday", time(12, 0), time(20, 0)),
            ("wednesday", time(12, 0), time(20, 0)),
            ("thursday", time(12, 0), time(20, 0)),
            ("friday", time(8, 0), time(14, 0)),
        ],
    },
]

OPENING_HOURS = [
    ("monday", time(8, 0), time(20, 0)),
    ("tuesday", time(8, 0), time(20, 0)),
    ("wednesday", time(8, 0), time(20, 0)),
    ("thursday", time(8, 0), time(20, 0)),
    ("friday", time(8, 0), time(19, 0)),
    ("saturday", time(9, 0), time(14, 0)),
    ("sunday", None, None),
]

ROOMS = [
    ("Room 1", "Ground-floor treatment room with a hydraulic couch and easy access from reception."),
    ("Room 2", "Quiet first-floor room, ideal for longer massage treatments."),
]

TREATMENTS = [
    {
        "slug": "initial-physiotherapy-assessment",
        "name": "Initial Physiotherapy Assessment",
        "category": "physiotherapy",
        "duration": 45,
        "price": "65.00",
        "summary": "A full assessment and hands-on first treatment for a new problem or a flare-up.",
        "therapists": ["hannah-reed", "priya-nair"],
        "description": (
            "Your first physiotherapy appointment starts with a conversation about what has "
            "been bothering you, how it is affecting daily life and what you would like to get "
            "back to. Hannah or Priya will then assess your movement and strength to work out "
            "what is causing the problem.\n\n"
            "You will leave with an explanation of what is going on, some hands-on treatment to "
            "help settle symptoms, and a clear plan for exercises and next steps. Please wear "
            "loose, comfortable clothing you can move in."
        ),
    },
    {
        "slug": "physiotherapy-follow-up",
        "name": "Physiotherapy Follow-up",
        "category": "physiotherapy",
        "duration": 30,
        "price": "45.00",
        "summary": "A shorter session to review progress, continue treatment and move recovery on.",
        "therapists": ["hannah-reed", "priya-nair"],
        "description": (
            "Follow-up appointments are for people who have already had an initial assessment "
            "with us. Your physiotherapist will check how you have been getting on since your "
            "last visit, adjust your treatment and exercises as needed, and work on the problem "
            "directly.\n\n"
            "These sessions are 30 minutes, which is enough for most reviews and hands-on "
            "treatment. If you have a new problem, please book an initial assessment instead."
        ),
    },
    {
        "slug": "dry-needling",
        "name": "Dry Needling (Medical Acupuncture)",
        "category": "physiotherapy",
        "duration": 30,
        "price": "42.00",
        "summary": "Fine needles used alongside physiotherapy to ease persistent muscle pain.",
        "therapists": ["hannah-reed", "priya-nair"],
        "description": (
            "Dry needling uses fine, single-use needles to release tight, painful muscles and "
            "is particularly helpful for stubborn neck, shoulder and calf pain. It is always "
            "used as part of a physiotherapy plan alongside movement and exercises.\n\n"
            "Your physiotherapist will explain the treatment and check it is right for you "
            "before starting. Please tell us if you take blood-thinning medication or feel "
            "nervous about needles so we can plan around it."
        ),
    },
    {
        "slug": "sports-massage",
        "name": "Sports Massage",
        "category": "massage",
        "duration": 60,
        "price": "55.00",
        "summary": "Targeted soft tissue work for active bodies, training loads and recovery.",
        "therapists": ["marcus-bell", "priya-nair"],
        "description": (
            "Sports massage is a firm, focused treatment for people who train or take part in "
            "regular activity. Marcus or Priya will work through tight or overworked muscle "
            "groups to improve how they move, ease niggles and help you recover after training "
            "or racing.\n\n"
            "The session is tailored to you on the day, whether you are preparing for an event "
            "or simply want to feel less stiff after a busy week."
        ),
    },
    {
        "slug": "deep-tissue-massage",
        "name": "Deep Tissue Massage",
        "category": "massage",
        "duration": 60,
        "price": "60.00",
        "summary": "Sustained pressure and slow techniques for long-standing muscle tension.",
        "therapists": ["marcus-bell", "priya-nair"],
        "description": (
            "Deep tissue massage uses slower, firmer strokes and sustained pressure to reach "
            "deeper layers of muscle and fascia. It is a good choice for persistent tension in "
            "the back, shoulders, hips and legs, or for muscles that feel knotted from work or "
            "stress.\n\n"
            "Pressure is always adjusted to what feels workable for you. You may feel a little "
            "tender the following day, which usually settles within 24 to 48 hours."
        ),
    },
    {
        "slug": "remedial-massage",
        "name": "Remedial Massage",
        "category": "massage",
        "duration": 45,
        "price": "50.00",
        "summary": "A focused 45-minute treatment for a specific area of tightness or discomfort.",
        "therapists": ["marcus-bell", "priya-nair"],
        "description": (
            "Remedial massage sits between relaxation and sports massage: it works on a "
            "particular area of tension with firm, purposeful techniques while still leaving "
            "you feeling relaxed. It is ideal if you have one stiff shoulder, a tight lower "
            "back or sore legs but do not need a full hour.\n\n"
            "Your therapist will spend a few minutes talking through the problem before "
            "tailoring the treatment to you."
        ),
    },
    {
        "slug": "pregnancy-massage",
        "name": "Pregnancy Massage",
        "category": "massage",
        "duration": 60,
        "price": "55.00",
        "summary": "Gentle, supportive massage adapted for pregnancy, from the second trimester.",
        "therapists": ["priya-nair"],
        "description": (
            "Pregnancy massage is a gentle treatment for expectant mothers, using supportive "
            "positioning and pillows so you can relax comfortably on your side. Priya uses "
            "light to moderate pressure to ease lower back pain, hip tension, swollen legs and "
            "general tiredness.\n\n"
            "We offer this treatment from the second trimester onwards. Please mention any "
            "complications or advice from your midwife when you book so we can make sure the "
            "treatment is right for you."
        ),
    },
    {
        "slug": "full-body-massage",
        "name": "Full Body Massage",
        "category": "massage",
        "duration": 90,
        "price": "85.00",
        "summary": "A longer treatment covering the whole body from head to toe.",
        "therapists": ["marcus-bell", "priya-nair"],
        "description": (
            "The full body massage gives you 90 minutes of unhurried, head-to-toe treatment. "
            "It combines relaxing strokes with deeper work on the areas that need it most, "
            "covering the back, shoulders, neck, arms, legs and feet.\n\n"
            "It is a good way to unwind completely or to recover after a demanding few weeks. "
            "Please let your therapist know if there are any areas you would rather they avoid."
        ),
    },
]

CLIENTS = [
    ("Tom", "Whitaker"),
    ("Sophie", "Turner"),
    ("James", "Fletcher"),
    ("Olivia", "Bennett"),
    ("Daniel", "Harper"),
    ("Emily", "Carter"),
    ("Michael", "Dawson"),
    ("Charlotte", "Hughes"),
    ("Thomas", "Grant"),
    ("Grace", "Palmer"),
    ("David", "Sutton"),
    ("Lucy", "Morgan"),
    ("Samuel", "Ellis"),
    ("Rachel", "Pearce"),
    ("Adam", "Foster"),
    ("Jessica", "Walsh"),
    ("Ben", "Chambers"),
    ("Laura", "Spencer"),
    ("Nathan", "Reeves"),
    ("Katie", "Marshall"),
    ("Sarah", "Holloway"),
    ("Peter", "Ashton"),
    ("Rebecca", "Lawson"),
    ("Andrew", "Barker"),
    ("Megan", "Hayes"),
    ("Christopher", "Webb"),
    ("Alice", "Knight"),
    ("Simon", "Barlow"),
    ("Natalie", "Warren"),
    ("Jonathan", "Bates"),
    ("Claire", "Osborne"),
    ("Martin", "Rowley"),
    ("Ella", "Dixon"),
    ("Owen", "Price"),
    ("Fiona", "Cameron"),
    ("Lewis", "Baxter"),
    ("Zoe", "Mercer"),
    ("Gareth", "Pritchard"),
    ("Imogen", "Vaughan"),
    ("Neil", "Fairweather"),
]

NOTES = [
    "Recurring lower back stiffness after sitting at a desk all day.",
    "Tight calves and hamstrings from marathon training.",
    "Please use unscented oil.",
    "Neck and shoulder tension – headaches in the afternoon.",
    "Knee pain going up and down stairs.",
    "First visit after a GP referral.",
    "Pregnant – 24 weeks, midwife is happy for massage.",
    "Rugby on Saturdays, sore shoulders.",
    "Would prefer a firmer pressure.",
    "Old ankle sprain that still aches after running.",
]


def _weekday(name):
    return getattr(Weekday, name.upper())


class Command(BaseCommand):
    help = "Load the practice's starter data into an empty database."

    def add_arguments(self, parser):
        parser.add_argument(
            "--if-empty",
            action="store_true",
            help="Skip quietly when the database already has data.",
        )

    def handle(self, *args, **options):
        if_empty = options["if_empty"]
        if Treatment.objects.exists() or User.objects.exists():
            if if_empty:
                self.stdout.write("Database already has data; skipping.")
                return
            raise CommandError("The database already contains data.")

        seed_password = os.environ.get("SEED_PASSWORD") or "letmein-please"
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [LOCK_NAMESPACE, 1])
            if if_empty and (Treatment.objects.exists() or User.objects.exists()):
                self.stdout.write("Database already has data; skipping.")
                return
            summary = self._seed(seed_password, timezone.now())
        self.stdout.write(
            "Loaded starter data: "
            f"{summary['therapists']} therapists, {summary['treatments']} treatments, "
            f"{summary['customers']} customers, {summary['bookings']} bookings, "
            f"{summary['emails']} mails."
        )

    def _seed(self, seed_password, now):
        rng = random.Random(41)
        today = today_local(now)

        staff = User.objects.create_superuser(
            email=STAFF_EMAIL,
            password=seed_password,
            first_name="Helen",
            last_name="Marsh",
            phone="01225 446 218",
            role=User.Role.OWNER,
        )

        therapist_by_slug = {}
        for order, data in enumerate(THERAPISTS, start=1):
            therapist = Therapist.objects.create(
                slug=data["slug"],
                first_name=data["first_name"],
                last_name=data["last_name"],
                title=data["title"],
                bio=data["bio"],
                photo=data["photo"],
                display_order=order,
            )
            for weekday_name, starts_at, ends_at in data["hours"]:
                TherapistHours.objects.create(
                    therapist=therapist,
                    weekday=_weekday(weekday_name),
                    starts_at=starts_at,
                    ends_at=ends_at,
                )
            therapist_by_slug[therapist.slug] = therapist

        for order, (weekday_name, opens_at, closes_at) in enumerate(OPENING_HOURS):
            OpeningHours.objects.create(
                weekday=_weekday(weekday_name),
                is_closed=opens_at is None,
                opens_at=opens_at,
                closes_at=closes_at,
            )

        for order, (name, description) in enumerate(ROOMS, start=1):
            Room.objects.create(name=name, description=description, display_order=order)

        closed_date = today + timedelta(days=17)
        while ClosedDay.objects.filter(date=closed_date).exists() or (
            practice_window(closed_date) is None
            and OpeningHours.objects.get(weekday=closed_date.weekday()).is_closed
        ):
            closed_date += timedelta(days=1)
        ClosedDay.objects.create(date=closed_date, reason="Staff training day")

        treatment_objs = []
        for order, data in enumerate(TREATMENTS, start=1):
            treatment = Treatment.objects.create(
                slug=data["slug"],
                name=data["name"],
                category=data["category"],
                duration_minutes=data["duration"],
                price=Decimal(data["price"]),
                summary=data["summary"],
                description=data["description"],
                display_order=order,
            )
            treatment.therapists.set(
                [therapist_by_slug[slug] for slug in data["therapists"]]
            )
            treatment_objs.append(treatment)

        customers = []
        for index, (first_name, last_name) in enumerate(CLIENTS, start=1):
            email = (
                CUSTOMER_EMAIL
                if index == 1
                else f"{first_name.lower()}.{last_name.lower()}@example.com"
            )
            phone = (
                "07700 900142"
                if index == 1
                else f"07700 900{200 + index:03d}"
            )
            user = None
            if index == 1:
                user = User.objects.create_user(
                    email=CUSTOMER_EMAIL,
                    password=seed_password,
                    first_name=first_name,
                    last_name=last_name,
                    phone=phone,
                    role=User.Role.CUSTOMER,
                )
            customers.append(
                Customer.objects.create(
                    user=user,
                    first_name=first_name,
                    last_name=last_name,
                    email=email,
                    phone=phone,
                )
            )

        first_weekday = today - timedelta(days=28)
        last_weekday = today + timedelta(days=28)
        open_days = []
        day = first_weekday
        while day <= last_weekday:
            if practice_window(day) is not None:
                open_days.append(day)
            day += timedelta(days=1)

        bookings = []
        attempts = 0
        while len(bookings) < 150 and attempts < 6000:
            attempts += 1
            day = rng.choice(open_days)
            treatment = rng.choice(treatment_objs)
            any_therapist = rng.random() < 0.45
            if any_therapist:
                therapist = None
            else:
                therapist = rng.choice(list(treatment.therapists.all()))
            if day < today:
                slots = free_slots(
                    treatment, day, therapist=therapist, now=now, ignore_window=True
                )
            else:
                slots = free_slots(treatment, day, therapist=therapist, now=now)
            if not slots:
                continue
            slot = rng.choice(slots)

            if slot.start <= now:
                roll = rng.random()
                if roll < 0.86:
                    status = Booking.Status.ARRIVED
                elif roll < 0.93:
                    status = Booking.Status.MISSED
                else:
                    status = Booking.Status.CANCELLED
            else:
                status = (
                    Booking.Status.CANCELLED
                    if rng.random() < 0.08
                    else Booking.Status.BOOKED
                )

            lead = timedelta(days=rng.randint(1, 12), hours=rng.randint(0, 10))
            created_at = slot.start - lead
            latest_allowed = min(now, slot.start) - timedelta(
                minutes=rng.randint(10, 600)
            )
            if created_at > latest_allowed:
                created_at = latest_allowed

            cancelled_at = None
            if status == Booking.Status.CANCELLED:
                end_of_span = min(now, slot.start)
                span = end_of_span - created_at
                if span > timedelta(0):
                    cancelled_at = created_at + span * rng.uniform(0.25, 0.8)
                else:
                    cancelled_at = created_at

            note = ""
            if rng.random() < 0.18:
                note = rng.choice(NOTES)

            booking = Booking(
                customer=customers[0] if len(bookings) < 2 else rng.choice(customers),
                treatment=treatment,
                therapist=slot.therapist,
                room=slot.room,
                start=slot.start,
                end=slot.end,
                status=status,
                note=note,
                price=treatment.price,
                any_therapist=any_therapist,
                created_at=created_at,
                cancelled_at=cancelled_at,
            )
            booking.save()
            bookings.append(booking)

        # Make sure there is something for the worker to remind about soon.
        near = [
            b
            for b in bookings
            if b.status == Booking.Status.BOOKED and now < b.start <= now + timedelta(hours=24)
        ]
        if not near:
            for candidate_day in (today, today + timedelta(days=1)):
                if practice_window(candidate_day) is None:
                    continue
                treatment = rng.choice(treatment_objs)
                slots = [
                    s
                    for s in free_slots(treatment, candidate_day, now=now)
                    if now < s.start <= now + timedelta(hours=24)
                ]
                if not slots:
                    continue
                slot = slots[0]
                created_at = min(now - timedelta(hours=3), slot.start - timedelta(hours=2))
                booking = Booking(
                    customer=rng.choice(customers),
                    treatment=treatment,
                    therapist=slot.therapist,
                    room=slot.room,
                    start=slot.start,
                    end=slot.end,
                    status=Booking.Status.BOOKED,
                    price=treatment.price,
                    any_therapist=True,
                    created_at=created_at,
                )
                booking.save()
                bookings.append(booking)
                near = [booking]
                break

        # Treat the soonest appointment as a recent booking so its reminder
        # is still waiting for the worker's first pass.
        if near:
            target = min(near, key=lambda b: b.start)
            recent = min(now - timedelta(minutes=1), target.start - timedelta(minutes=10))
            if recent <= target.start - timedelta(hours=24):
                recent = target.start - timedelta(hours=23, minutes=59)
                if recent > now:
                    recent = now - timedelta(seconds=30)
            if target.start - timedelta(hours=24) < recent <= now:
                target.created_at = recent
                target.save(update_fields=["created_at"])

        # Mails that would already have gone out, leaving the most recent
        # finished appointment's thank-you for the worker's first pass.
        ended = [
            b
            for b in bookings
            if b.status in (Booking.Status.BOOKED, Booking.Status.ARRIVED)
            and b.end <= now
        ]
        most_recent_ended = max(ended, key=lambda b: b.end) if ended else None

        email_count = 0
        for booking in bookings:
            log_email("confirmation", booking, when=booking.created_at)
            email_count += 1
            if booking.status == Booking.Status.CANCELLED:
                if booking.cancelled_at is not None:
                    log_email("cancelled", booking, when=booking.cancelled_at)
                    email_count += 1
                continue
            changed = []
            reminder_time = booking.start - timedelta(hours=24)
            if booking.created_at <= reminder_time <= now:
                booking.reminder_sent_at = reminder_time
                changed.append("reminder_sent_at")
                log_email("reminder", booking, when=reminder_time)
                email_count += 1
            thanks_time = booking.end + timedelta(minutes=5)
            if (
                booking.end <= now
                and thanks_time <= now
                and booking is not most_recent_ended
            ):
                booking.thanks_sent_at = thanks_time
                changed.append("thanks_sent_at")
                log_email("thanks", booking, when=thanks_time)
                email_count += 1
            if changed:
                booking.save(update_fields=changed)

        return {
            "therapists": len(THERAPISTS),
            "treatments": len(TREATMENTS),
            "customers": len(customers),
            "bookings": len(bookings),
            "emails": email_count,
        }
