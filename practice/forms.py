import re

from django import forms
from django.utils import timezone

from .models import Room, Therapist
from .scheduling import LONDON, blockout_conflicts, local_dt, today_local


def _digit_count(value):
    return len(re.sub(r"\D", "", value or ""))


class BookingDetailsForm(forms.Form):
    first_name = forms.CharField(
        label="First name",
        max_length=80,
        widget=forms.TextInput(attrs={"autocomplete": "given-name", "autofocus": True}),
        error_messages={"required": "Please enter your first name."},
    )
    last_name = forms.CharField(
        label="Last name",
        max_length=80,
        widget=forms.TextInput(attrs={"autocomplete": "family-name"}),
        error_messages={"required": "Please enter your last name."},
    )
    email = forms.EmailField(
        label="Email address",
        widget=forms.EmailInput(attrs={"autocomplete": "email"}),
        error_messages={
            "required": "Please enter your email address.",
            "invalid": "Please enter a valid email address, such as name@example.com.",
        },
    )
    phone = forms.CharField(
        label="Phone number",
        max_length=30,
        widget=forms.TextInput(attrs={"autocomplete": "tel", "inputmode": "tel"}),
        error_messages={"required": "Please enter a phone number so we can reach you."},
    )
    note = forms.CharField(
        label="Anything we should know? (optional)",
        required=False,
        max_length=600,
        widget=forms.Textarea(
            attrs={
                "rows": 4,
                "placeholder": "Injuries, areas to focus on, accessibility needs or anything else.",
            }
        ),
    )

    def clean_first_name(self):
        value = self.cleaned_data["first_name"].strip()
        if not value:
            raise forms.ValidationError("Please enter your first name.")
        return value

    def clean_last_name(self):
        value = self.cleaned_data["last_name"].strip()
        if not value:
            raise forms.ValidationError("Please enter your last name.")
        return value

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()

    def clean_phone(self):
        value = self.cleaned_data["phone"].strip()
        if not re.fullmatch(r"[0-9+()\-.\s]{7,30}", value) or _digit_count(value) < 7:
            raise forms.ValidationError("Please enter a valid phone number.")
        return value


class DateChoiceForm(forms.Form):
    date = forms.DateField(
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        input_formats=["%Y-%m-%d"],
        error_messages={
            "required": "Choose a date.",
            "invalid": "Please choose a valid date.",
        },
    )

    def __init__(self, *args, min_date=None, max_date=None, **kwargs):
        super().__init__(*args, **kwargs)
        attrs = self.fields["date"].widget.attrs
        if min_date:
            attrs["min"] = min_date.isoformat()
        if max_date:
            attrs["max"] = max_date.isoformat()


class CustomerContactForm(forms.Form):
    phone = forms.CharField(
        label="Phone number",
        max_length=30,
        widget=forms.TextInput(attrs={"autocomplete": "tel", "inputmode": "tel"}),
        error_messages={"required": "Please enter a phone number."},
    )
    staff_note = forms.CharField(
        label="Notes for the team",
        required=False,
        max_length=1000,
        widget=forms.Textarea(
            attrs={
                "rows": 3,
                "placeholder": "Preferences, access needs or anything the team should know before a visit.",
            }
        ),
    )

    def clean_phone(self):
        value = self.cleaned_data["phone"].strip()
        if not re.fullmatch(r"[0-9+()\-.\s]{7,30}", value) or _digit_count(value) < 7:
            raise forms.ValidationError("Please enter a valid phone number.")
        return value


class BlockOutForm(forms.Form):
    date = forms.DateField(
        label="Date",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        input_formats=["%Y-%m-%d"],
    )
    start_time = forms.TimeField(
        label="From",
        widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
        input_formats=["%H:%M", "%H:%M:%S"],
    )
    end_time = forms.TimeField(
        label="Until",
        widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
        input_formats=["%H:%M", "%H:%M:%S"],
    )
    therapist = forms.ModelChoiceField(
        label="Therapist",
        queryset=Therapist.objects.filter(is_active=True),
        required=False,
        empty_label="All therapists",
    )
    room = forms.ModelChoiceField(
        label="Room",
        queryset=Room.objects.filter(is_active=True),
        required=False,
        empty_label="All rooms",
    )
    reason = forms.CharField(
        label="Reason (optional)",
        max_length=200,
        required=False,
        widget=forms.TextInput(
            attrs={"placeholder": "Annual leave, training, room maintenance…"}
        ),
    )

    def __init__(self, *args, now=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.now = now or timezone.now()
        today = today_local(self.now)
        self.fields["date"].widget.attrs["min"] = today.isoformat()
        self.fields["therapist"].label_from_instance = lambda obj: obj.full_name

    def clean(self):
        cleaned = super().clean()
        day = cleaned.get("date")
        start_time = cleaned.get("start_time")
        end_time = cleaned.get("end_time")
        if not day or not start_time or not end_time:
            return cleaned

        today = today_local(self.now)
        if day < today:
            self.add_error("date", "Choose today or a future date.")
            return cleaned
        if end_time <= start_time:
            self.add_error("end_time", "The end time must be after the start time.")
            return cleaned

        start = local_dt(day, start_time)
        end = local_dt(day, end_time)
        if end <= self.now:
            self.add_error("start_time", "That time has already passed.")
            return cleaned

        therapist = cleaned.get("therapist")
        room = cleaned.get("room")
        cleaned["start"] = start
        cleaned["end"] = end

        conflicts = blockout_conflicts(start, end, therapist=therapist, room=room)
        if conflicts:
            described = "; ".join(
                f"{booking.start.astimezone(LONDON):%H:%M} {booking.therapist.full_name} "
                f"with {booking.customer.full_name} ({booking.treatment.name})"
                for booking in conflicts[:3]
            )
            self.add_error(
                None,
                "This time overlaps with existing bookings: "
                f"{described}. Cancel or move those bookings first.",
            )
        return cleaned
