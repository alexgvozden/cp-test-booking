import secrets
import uuid
from datetime import timedelta
from decimal import Decimal

from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import DateTimeRangeField, RangeOperators
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q
from django.utils import timezone
from psycopg.types.range import Range

BUFFER_MINUTES = 10
ACTIVE_STATUSES = ("booked", "arrived")

REFERENCE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def new_reference():
    return "LN-" + "".join(secrets.choice(REFERENCE_ALPHABET) for _ in range(6))


class Weekday(models.IntegerChoices):
    MONDAY = 0, "Monday"
    TUESDAY = 1, "Tuesday"
    WEDNESDAY = 2, "Wednesday"
    THURSDAY = 3, "Thursday"
    FRIDAY = 4, "Friday"
    SATURDAY = 5, "Saturday"
    SUNDAY = 6, "Sunday"


class OpeningHours(models.Model):
    weekday = models.PositiveSmallIntegerField(choices=Weekday.choices, unique=True)
    is_closed = models.BooleanField(default=False)
    opens_at = models.TimeField(null=True, blank=True)
    closes_at = models.TimeField(null=True, blank=True)

    class Meta:
        verbose_name = "opening hours"
        verbose_name_plural = "opening hours"
        ordering = ["weekday"]

    def __str__(self):
        if self.is_closed or not self.opens_at or not self.closes_at:
            return f"{self.get_weekday_display()}: closed"
        return (
            f"{self.get_weekday_display()}: "
            f"{self.opens_at.strftime('%H:%M')}–{self.closes_at.strftime('%H:%M')}"
        )

    def clean(self):
        if not self.is_closed:
            if not self.opens_at or not self.closes_at:
                raise ValidationError("Set opening and closing times, or mark the day as closed.")
            if self.closes_at <= self.opens_at:
                raise ValidationError("Closing time must be after opening time.")


class ClosedDay(models.Model):
    date = models.DateField(unique=True)
    reason = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ["date"]

    def __str__(self):
        return f"{self.date:%d %b %Y}" + (f" – {self.reason}" if self.reason else "")


class Room(models.Model):
    name = models.CharField(max_length=80)
    description = models.CharField(max_length=200, blank=True)
    is_active = models.BooleanField(default=True)
    display_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["display_order", "name"]

    def __str__(self):
        return self.name


class Therapist(models.Model):
    first_name = models.CharField(max_length=80)
    last_name = models.CharField(max_length=80)
    slug = models.SlugField(unique=True)
    title = models.CharField(max_length=120)
    bio = models.TextField(blank=True)
    photo = models.CharField(
        max_length=200,
        blank=True,
        help_text="Path under static/, for example img/therapists/hannah-reed.svg",
    )
    is_active = models.BooleanField(default=True)
    display_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["display_order", "last_name"]

    def __str__(self):
        return self.full_name

    @property
    def full_name(self):
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def initials(self):
        return f"{self.first_name[:1]}{self.last_name[:1]}".upper()


class TherapistHours(models.Model):
    therapist = models.ForeignKey(Therapist, on_delete=models.CASCADE, related_name="hours")
    weekday = models.PositiveSmallIntegerField(choices=Weekday.choices)
    starts_at = models.TimeField()
    ends_at = models.TimeField()

    class Meta:
        verbose_name = "therapist hours"
        verbose_name_plural = "therapist hours"
        ordering = ["weekday", "starts_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["therapist", "weekday"], name="unique_therapist_weekday_hours"
            ),
            models.CheckConstraint(
                condition=Q(ends_at__gt=F("starts_at")),
                name="therapist_hours_end_after_start",
            ),
        ]

    def __str__(self):
        return (
            f"{self.therapist.full_name} – {self.get_weekday_display()} "
            f"{self.starts_at.strftime('%H:%M')}–{self.ends_at.strftime('%H:%M')}"
        )


class Treatment(models.Model):
    class Category(models.TextChoices):
        PHYSIOTHERAPY = "physiotherapy", "Physiotherapy"
        MASSAGE = "massage", "Massage"

    DURATION_CHOICES = [
        (30, "30 minutes"),
        (45, "45 minutes"),
        (60, "60 minutes"),
        (90, "90 minutes"),
    ]

    name = models.CharField(max_length=120)
    slug = models.SlugField(unique=True)
    category = models.CharField(max_length=20, choices=Category.choices)
    duration_minutes = models.PositiveSmallIntegerField(choices=DURATION_CHOICES)
    price = models.DecimalField(max_digits=6, decimal_places=2)
    summary = models.CharField(max_length=220)
    description = models.TextField()
    therapists = models.ManyToManyField(Therapist, related_name="treatments", blank=True)
    is_active = models.BooleanField(default=True)
    display_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["display_order", "name"]

    def __str__(self):
        return f"{self.name} ({self.duration_minutes} min)"

    @property
    def duration_label(self):
        return f"{self.duration_minutes} minutes"


class CustomerQuerySet(models.QuerySet):
    pass


class BookingQuerySet(models.QuerySet):
    def active(self):
        return self.filter(status__in=ACTIVE_STATUSES)


class Booking(models.Model):
    class Status(models.TextChoices):
        BOOKED = "booked", "Booked"
        ARRIVED = "arrived", "Arrived"
        MISSED = "missed", "Missed"
        CANCELLED = "cancelled", "Cancelled"

    reference = models.CharField(max_length=12, unique=True, default=new_reference, editable=False)
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    customer = models.ForeignKey("accounts.Customer", on_delete=models.PROTECT, related_name="bookings")
    treatment = models.ForeignKey(Treatment, on_delete=models.PROTECT, related_name="bookings")
    therapist = models.ForeignKey(Therapist, on_delete=models.PROTECT, related_name="bookings")
    room = models.ForeignKey(Room, on_delete=models.PROTECT, related_name="bookings")
    start = models.DateTimeField(db_index=True)
    end = models.DateTimeField()
    block = DateTimeRangeField(editable=False)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.BOOKED, db_index=True)
    note = models.TextField(blank=True)
    price = models.DecimalField(max_digits=6, decimal_places=2)
    any_therapist = models.BooleanField(default=False)
    reminder_sent_at = models.DateTimeField(null=True, blank=True)
    thanks_sent_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    objects = BookingQuerySet.as_manager()

    class Meta:
        ordering = ["start"]
        constraints = [
            ExclusionConstraint(
                name="booking_no_therapist_overlap",
                expressions=[
                    ("therapist", RangeOperators.EQUAL),
                    ("block", RangeOperators.OVERLAPS),
                ],
                condition=Q(status__in=ACTIVE_STATUSES),
                violation_error_message="This therapist is already booked at that time.",
            ),
            ExclusionConstraint(
                name="booking_no_room_overlap",
                expressions=[
                    ("room", RangeOperators.EQUAL),
                    ("block", RangeOperators.OVERLAPS),
                ],
                condition=Q(status__in=ACTIVE_STATUSES),
                violation_error_message="This room is already booked at that time.",
            ),
            models.CheckConstraint(
                condition=Q(end__gt=F("start")), name="booking_end_after_start"
            ),
        ]
        indexes = [
            models.Index(fields=["therapist", "start"]),
            models.Index(fields=["room", "start"]),
            models.Index(fields=["status", "start"]),
        ]

    def __str__(self):
        return f"{self.reference} – {self.treatment.name} for {self.customer.full_name}"

    def save(self, *args, **kwargs):
        if self.start and self.end:
            self.block = Range(self.start, self.end + timedelta(minutes=BUFFER_MINUTES))
        update_fields = kwargs.get("update_fields")
        if self.pk and update_fields is not None:
            kwargs["update_fields"] = set(update_fields) | {"block"}
        super().save(*args, **kwargs)

    @property
    def is_active(self):
        return self.status in ACTIVE_STATUSES

    @property
    def is_upcoming(self):
        return self.status == Booking.Status.BOOKED and self.start > timezone.now()

    @property
    def is_past(self):
        return self.start <= timezone.now()

    @property
    def ends_with_cleanup(self):
        return self.end + timedelta(minutes=BUFFER_MINUTES)


class BlockOut(models.Model):
    therapist = models.ForeignKey(
        Therapist, null=True, blank=True, on_delete=models.CASCADE, related_name="block_outs"
    )
    room = models.ForeignKey(
        Room, null=True, blank=True, on_delete=models.CASCADE, related_name="block_outs"
    )
    start = models.DateTimeField()
    end = models.DateTimeField()
    block = DateTimeRangeField(editable=False)
    reason = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(
        "accounts.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["start"]
        constraints = [
            models.CheckConstraint(
                condition=Q(end__gt=F("start")), name="blockout_end_after_start"
            ),
        ]
        indexes = [models.Index(fields=["start", "end"])]

    def __str__(self):
        who = self.therapist.full_name if self.therapist else "All therapists"
        where = self.room.name if self.room else "all rooms"
        return f"{who} ({where}) {self.start:%d %b %H:%M}–{self.end:%H:%M}"

    def save(self, *args, **kwargs):
        if self.start and self.end:
            self.block = Range(self.start, self.end)
        super().save(*args, **kwargs)

    def applies_to(self, therapist_id, room_id):
        therapist_ok = self.therapist_id is None or self.therapist_id == therapist_id
        room_ok = self.room_id is None or self.room_id == room_id
        return therapist_ok and room_ok

    def applies_to_therapist(self, therapist_id):
        return self.therapist_id is None or self.therapist_id == therapist_id


class OutgoingEmail(models.Model):
    class Kind(models.TextChoices):
        CONFIRMATION = "confirmation", "Booking confirmation"
        REMINDER = "reminder", "Reminder"
        THANKS = "thanks", "Thank you"
        CHANGED = "changed", "Booking changed"
        CANCELLED = "cancelled", "Booking cancelled"

    to_name = models.CharField(max_length=160)
    to_email = models.EmailField()
    subject = models.CharField(max_length=255)
    body = models.TextField()
    kind = models.CharField(max_length=20, choices=Kind.choices)
    booking = models.ForeignKey(
        Booking, null=True, blank=True, on_delete=models.SET_NULL, related_name="emails"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.get_kind_display()} to {self.to_email}: {self.subject}"
