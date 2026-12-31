from datetime import timedelta

from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from .forms import BookingDetailsForm, DateChoiceForm
from .models import BlockOut, Booking, ClosedDay, OpeningHours, Therapist, Treatment
from .scheduling import (
    BOOKING_WINDOW_DAYS,
    AvailabilityCache,
    BookingError,
    InvalidBooking,
    SlotUnavailable,
    available_days,
    booking_window,
    can_customer_change,
    cancel_booking,
    create_booking,
    find_slot_at,
    format_day,
    format_time,
    format_when,
    free_slots,
    local_dt,
    next_free_appointment,
    now_local,
    parse_date,
    parse_time,
    practice_window,
    reschedule_booking,
    resolve_therapist,
    today_local,
)


def _next_free(treatment, therapist, now, days_ahead=BOOKING_WINDOW_DAYS, cache=None):
    """The soonest free appointment with a therapist, up to the end of the booking window."""
    return next_free_appointment(
        treatment,
        therapist=therapist,
        now=now,
        num_days=days_ahead,
        cache=cache,
    )


def home(request):
    now = timezone.now()
    today = today_local(now)
    _, last = booking_window(now)
    availability = AvailabilityCache(today, last)
    treatments = list(
        Treatment.objects.filter(is_active=True).prefetch_related("therapists")
    )
    next_overall = None
    next_free_by_pair = {}
    therapist_treatments = {}
    for treatment in treatments:
        therapist_rows = []
        for therapist in treatment.therapists.all():
            if not therapist.is_active:
                continue
            next_free = _next_free(treatment, therapist, now, cache=availability)
            next_free_by_pair[(treatment.pk, therapist.pk)] = next_free
            therapist_rows.append(
                {
                    "therapist": therapist,
                    "next_free": next_free,
                }
            )
            therapist_treatments.setdefault(therapist.pk, []).append(treatment)
        available = [row for row in therapist_rows if row["next_free"]]
        treatment.therapist_rows = therapist_rows
        treatment.next_any = (
            min(available, key=lambda row: row["next_free"]["start"])
            if available
            else None
        )
        if treatment.next_any and (
            next_overall is None
            or treatment.next_any["next_free"]["start"] < next_overall["next_free"]["start"]
        ):
            next_overall = treatment.next_any
    therapists = list(
        Therapist.objects.filter(is_active=True).prefetch_related("hours")
    )
    therapist_cutoff = today + timedelta(days=27)
    for therapist in therapists:
        next_free = None
        for treatment in therapist_treatments.get(therapist.pk, []):
            candidate = next_free_by_pair.get((treatment.pk, therapist.pk))
            if (
                candidate
                and candidate["day"] <= therapist_cutoff
                and (
                    next_free is None or candidate["start"] < next_free["start"]
                )
            ):
                next_free = dict(candidate, treatment=treatment)
        therapist.next_free = next_free
    opening_hours = list(OpeningHours.objects.all())
    closed_today = ClosedDay.objects.filter(date=today).first()
    today_window = practice_window(today)
    upcoming_closures = list(ClosedDay.objects.filter(date__gte=today)[:4])
    categories = [
        {"value": value, "label": label} for value, label in Treatment.Category.choices
    ]
    return render(
        request,
        "practice/home.html",
        {
            "treatments": treatments,
            "therapists": therapists,
            "opening_hours": opening_hours,
            "today_window": today_window,
            "today_closed_day": closed_today,
            "upcoming_closures": upcoming_closures,
            "today_label": format_day(today),
            "today_weekday": today.weekday(),
            "categories": categories,
            "next_overall": next_overall,
        },
    )


def treatment_detail(request, slug):
    treatment = get_object_or_404(
        Treatment.objects.prefetch_related(
            "therapists__hours", "therapists__treatments"
        ),
        slug=slug,
        is_active=True,
    )
    other_treatments = Treatment.objects.filter(is_active=True).exclude(pk=treatment.pk)
    return render(
        request,
        "practice/treatment_detail.html",
        {"treatment": treatment, "other_treatments": other_treatments},
    )


# --- Booking steps ---------------------------------------------------------


def _active_treatment(slug):
    return get_object_or_404(Treatment, slug=slug, is_active=True)


def _resolve_or_redirect(treatment, therapist_token):
    therapist, valid = resolve_therapist(treatment, therapist_token)
    if not valid:
        return None, redirect("book_therapist", treatment_slug=treatment.slug)
    return therapist, None


def book_treatment(request):
    treatments = list(
        Treatment.objects.filter(is_active=True).prefetch_related("therapists")
    )
    chosen = request.GET.get("treatment")
    if chosen:
        match = next((t for t in treatments if t.slug == chosen), None)
        if match is not None:
            return redirect("book_therapist", treatment_slug=match.slug)
    return render(request, "practice/booking/step_treatment.html", {"treatments": treatments})


def _next_available(treatment, therapist=None, now=None):
    today = today_local(now)
    for offset in range(14):
        day = today + timedelta(days=offset)
        slots = free_slots(treatment, day, therapist=therapist, now=now)
        if slots:
            return day, slots[0].time_label
    return None, None


def book_therapist(request, treatment_slug):
    treatment = _active_treatment(treatment_slug)
    now = timezone.now()
    therapists = list(
        treatment.therapists.filter(is_active=True).prefetch_related("hours")
    )
    therapist_rows = []
    for therapist in therapists:
        day, label = _next_available(treatment, therapist=therapist, now=now)
        therapist_rows.append(
            {
                "therapist": therapist,
                "next_day": format_day(day) if day else None,
                "next_time": label,
            }
        )
    any_day, any_label = _next_available(treatment, therapist=None, now=now)
    return render(
        request,
        "practice/booking/step_therapist.html",
        {
            "treatment": treatment,
            "therapist_rows": therapist_rows,
            "any_next_day": format_day(any_day) if any_day else None,
            "any_next_time": any_label,
        },
    )


def book_day(request, treatment_slug, therapist_token):
    treatment = _active_treatment(treatment_slug)
    therapist, bad_redirect = _resolve_or_redirect(treatment, therapist_token)
    if bad_redirect:
        return bad_redirect
    now = timezone.now()
    today, last = booking_window(now)
    form = DateChoiceForm(request.POST or None, min_date=today, max_date=last)
    if request.method == "POST" and form.is_valid():
        chosen = form.cleaned_data["date"]
        return redirect(
            "book_time",
            treatment_slug=treatment.slug,
            therapist_token=therapist_token,
            date_str=chosen.isoformat(),
        )
    days = available_days(treatment, therapist=therapist, now=now, num_days=14)
    return render(
        request,
        "practice/booking/step_day.html",
        {
            "treatment": treatment,
            "therapist": therapist,
            "therapist_token": therapist_token,
            "days": days,
            "form": form,
            "today": today,
            "max_date": last,
            "step": 3,
        },
    )


def _unavailable_reason(day, now):
    today, last = booking_window(now)
    if day < today:
        return "That date is in the past."
    if day > last:
        return f"Appointments can only be booked up to {BOOKING_WINDOW_DAYS} days ahead."
    closed = ClosedDay.objects.filter(date=day).first()
    if closed is not None:
        return f"The practice is closed on {format_day(day)}" + (
            f" ({closed.reason.lower()})." if closed.reason else "."
        )
    return None


def book_time(request, treatment_slug, therapist_token, date_str):
    treatment = _active_treatment(treatment_slug)
    therapist, bad_redirect = _resolve_or_redirect(treatment, therapist_token)
    if bad_redirect:
        return bad_redirect
    day = parse_date(date_str)
    if day is None:
        raise Http404("Invalid date")
    now = timezone.now()
    reason = _unavailable_reason(day, now)
    slots = [] if reason else free_slots(treatment, day, therapist=therapist, now=now)
    return render(
        request,
        "practice/booking/step_time.html",
        {
            "treatment": treatment,
            "therapist": therapist,
            "therapist_token": therapist_token,
            "day": day,
            "day_label": format_day(day),
            "slots": slots,
            "reason": reason,
            "step": 4,
            "has_other_slots": bool(slots),
        },
    )


def _details_url(treatment, therapist_token, day, time_str):
    return reverse(
        "book_details",
        kwargs={
            "treatment_slug": treatment.slug,
            "therapist_token": therapist_token,
            "date_str": day.isoformat(),
            "time_str": time_str,
        },
    )


def book_details(request, treatment_slug, therapist_token, date_str, time_str):
    treatment = _active_treatment(treatment_slug)
    therapist, bad_redirect = _resolve_or_redirect(treatment, therapist_token)
    if bad_redirect:
        return bad_redirect
    day = parse_date(date_str)
    start_time = parse_time(time_str)
    if day is None or start_time is None:
        raise Http404("Invalid date or time")
    start = local_dt(day, start_time)
    now = timezone.now()
    time_url = reverse(
        "book_time",
        kwargs={
            "treatment_slug": treatment.slug,
            "therapist_token": therapist_token,
            "date_str": day.isoformat(),
        },
    )

    if request.method == "POST":
        form = BookingDetailsForm(request.POST)
        if form.is_valid():
            data = form.cleaned_data
            try:
                booking = create_booking(
                    treatment=treatment,
                    day=day,
                    start=start,
                    first_name=data["first_name"],
                    last_name=data["last_name"],
                    email=data["email"],
                    phone=data["phone"],
                    note=data["note"],
                    therapist_token=therapist_token,
                )
            except SlotUnavailable as exc:
                messages.error(request, str(exc))
                return redirect(time_url)
            except InvalidBooking as exc:
                messages.error(request, str(exc))
                return redirect("book_therapist", treatment_slug=treatment.slug)
            messages.success(
                request,
                "Your appointment is booked. A confirmation email has been sent to you.",
            )
            return redirect("booking_detail", token=booking.token)
    else:
        form = BookingDetailsForm()

    slot = find_slot_at(treatment, day, start, therapist=therapist, now=now)
    if slot is None and request.method == "GET":
        reason = _unavailable_reason(day, now)
        if reason:
            messages.error(request, reason)
        else:
            messages.error(request, "Sorry, that time is no longer available. Please choose another time.")
        return redirect(time_url)

    shown_therapist = therapist or (slot.therapist if slot else None)
    return render(
        request,
        "practice/booking/step_details.html",
        {
            "treatment": treatment,
            "therapist": therapist,
            "therapist_token": therapist_token,
            "shown_therapist": shown_therapist,
            "day": day,
            "day_label": format_day(day),
            "start": start,
            "time_label": format_time(start),
            "end_label": format_time(start + timedelta(minutes=treatment.duration_minutes)),
            "slot": slot,
            "form": form,
            "step": 5,
        },
    )


# --- Confirmation, change and cancel --------------------------------------


def _get_booking(token):
    return get_object_or_404(
        Booking.objects.select_related("customer", "treatment", "therapist", "room"),
        token=token,
    )


def booking_detail(request, token):
    booking = _get_booking(token)
    now = timezone.now()
    can_change = can_customer_change(booking, now)
    within_cutoff = (
        booking.status == Booking.Status.BOOKED
        and booking.start > now
        and not can_change
    )
    return render(
        request,
        "practice/booking/detail.html",
        {
            "booking": booking,
            "can_change": can_change,
            "within_cutoff": within_cutoff,
            "now": now,
            "cancellation_hours": 24,
        },
    )


def booking_change_day(request, token):
    booking = _get_booking(token)
    now = timezone.now()
    if not can_customer_change(booking, now):
        messages.error(
            request,
            "This appointment can no longer be changed online. Please call the practice.",
        )
        return redirect("booking_detail", token=booking.token)
    today, last = booking_window(now)
    form = DateChoiceForm(request.POST or None, min_date=today, max_date=last)
    if request.method == "POST" and form.is_valid():
        chosen = form.cleaned_data["date"]
        return redirect(
            "booking_change_time",
            token=booking.token,
            date_str=chosen.isoformat(),
        )
    therapist = None if booking.any_therapist else booking.therapist
    days = available_days(
        booking.treatment,
        therapist=therapist,
        now=now,
        num_days=14,
        ignore_booking=booking,
    )
    return render(
        request,
        "practice/booking/change_day.html",
        {
            "booking": booking,
            "days": days,
            "form": form,
            "today": today,
            "max_date": last,
            "therapist_choice": therapist,
        },
    )


def booking_change_time(request, token, date_str):
    booking = _get_booking(token)
    now = timezone.now()
    if not can_customer_change(booking, now):
        messages.error(
            request,
            "This appointment can no longer be changed online. Please call the practice.",
        )
        return redirect("booking_detail", token=booking.token)
    day = parse_date(date_str)
    if day is None:
        raise Http404("Invalid date")
    therapist = None if booking.any_therapist else booking.therapist
    time_url = reverse(
        "booking_change_time", kwargs={"token": booking.token, "date_str": day.isoformat()}
    )

    if request.method == "POST":
        chosen_time = parse_time(request.POST.get("time"))
        if chosen_time is None:
            messages.error(request, "Please choose a time.")
            return redirect(time_url)
        start = local_dt(day, chosen_time)
        note = (request.POST.get("note") or "").strip()
        try:
            reschedule_booking(booking, day=day, start=start, note=note)
        except BookingError as exc:
            messages.error(request, str(exc))
            return redirect(time_url)
        messages.success(
            request,
            "Your appointment has been changed. We have emailed you the new details.",
        )
        return redirect("booking_detail", token=booking.token)

    reason = _unavailable_reason(day, now)
    slots = (
        []
        if reason
        else free_slots(
            booking.treatment,
            day,
            therapist=therapist,
            ignore_booking=booking,
            now=now,
        )
    )
    return render(
        request,
        "practice/booking/change_time.html",
        {
            "booking": booking,
            "day": day,
            "day_label": format_day(day),
            "slots": slots,
            "reason": reason,
            "therapist_choice": therapist,
        },
    )


def booking_cancel(request, token):
    booking = _get_booking(token)
    now = timezone.now()
    if not can_customer_change(booking, now):
        messages.error(
            request,
            "This appointment can no longer be cancelled online. Please call the practice.",
        )
        return redirect("booking_detail", token=booking.token)
    if request.method == "POST":
        try:
            cancel_booking(booking)
        except BookingError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                "Your appointment has been cancelled. We have sent you a confirmation email.",
            )
        return redirect("booking_detail", token=booking.token)
    return render(
        request,
        "practice/booking/cancel_confirm.html",
        {"booking": booking},
    )
