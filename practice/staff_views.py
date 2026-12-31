from datetime import time, timedelta
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from psycopg.types.range import Range

from accounts.models import Customer

from .forms import BlockOutForm, CustomerContactForm
from .models import (
    ACTIVE_STATUSES,
    BlockOut,
    Booking,
    ClosedDay,
    OutgoingEmail,
    Therapist,
)
from .scheduling import (
    BOOKING_WINDOW_DAYS,
    BookingError,
    LONDON,
    _advisory_lock,
    blockout_conflicts,
    cancel_booking,
    format_day,
    format_time,
    format_when,
    local_dt,
    mark_booking,
    parse_date,
    practice_window,
    today_local,
)


def staff_required(view):
    @wraps(view)
    @login_required
    def wrapper(request, *args, **kwargs):
        if not request.user.is_staff:
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapper


def _day_bounds(day):
    return (
        local_dt(day, time(0, 0)),
        local_dt(day + timedelta(days=1), time(0, 0)),
    )


@staff_required
def staff_home(request):
    return redirect("staff_day")


@staff_required
def day_view(request):
    now = timezone.now()
    today = today_local(now)
    day = parse_date(request.GET.get("date")) or today
    day_start, day_end = _day_bounds(day)

    therapists = list(Therapist.objects.filter(is_active=True))
    bookings = list(
        Booking.objects.filter(start__gte=day_start, start__lt=day_end)
        .select_related("customer", "treatment", "therapist", "room")
        .order_by("start")
    )
    blocks = list(
        BlockOut.objects.filter(block__overlap=Range(day_start, day_end + timedelta(minutes=10)))
        .select_related("therapist", "room", "created_by")
        .order_by("start")
    )

    columns = []
    for therapist in therapists:
        items = []
        for booking in bookings:
            if booking.therapist_id == therapist.id:
                items.append({"type": "booking", "start": booking.start, "booking": booking})
        for block in blocks:
            if block.applies_to_therapist(therapist.id):
                items.append({"type": "block", "start": block.start, "block": block})
        items.sort(key=lambda item: item["start"])
        columns.append({"therapist": therapist, "items": items})

    unassigned = [b for b in bookings if b.therapist_id not in {t.id for t in therapists}]
    active_count = sum(1 for b in bookings if b.is_active)
    closed_day = ClosedDay.objects.filter(date=day).first()
    return render(
        request,
        "staff/day.html",
        {
            "day": day,
            "day_str": day.isoformat(),
            "day_label": format_day(day),
            "is_today": day == today,
            "today_str": today.isoformat(),
            "prev_date": (day - timedelta(days=1)).isoformat(),
            "next_date": (day + timedelta(days=1)).isoformat(),
            "columns": columns,
            "unassigned": unassigned,
            "bookings_count": active_count,
            "closed_day": closed_day,
            "opening_window": practice_window(day),
            "this_url": request.get_full_path(),
            "now": now,
        },
    )


@staff_required
def week_view(request):
    now = timezone.now()
    today = today_local(now)
    day = parse_date(request.GET.get("date")) or today
    week_start = day - timedelta(days=day.weekday())
    week_end = week_start + timedelta(days=7)

    all_therapists = list(Therapist.objects.filter(is_active=True))
    selected = (request.GET.get("therapist") or "all").strip()
    selected_therapist = None
    if selected != "all":
        selected_therapist = next(
            (t for t in all_therapists if str(t.pk) == selected), None
        )
    therapists = [selected_therapist] if selected_therapist else all_therapists

    range_start, _ = _day_bounds(week_start)
    _, range_end = _day_bounds(week_end)
    bookings = list(
        Booking.objects.filter(start__gte=range_start, start__lt=range_end)
        .select_related("customer", "treatment", "therapist", "room")
        .order_by("start")
    )
    blocks = list(
        BlockOut.objects.filter(block__overlap=Range(range_start, range_end))
        .select_related("therapist", "room")
        .order_by("start")
    )

    days = []
    for offset in range(7):
        current = week_start + timedelta(days=offset)
        days.append(
            {
                "date": current,
                "str": current.isoformat(),
                "weekday": current.strftime("%a"),
                "day_number": current.day,
                "month": current.strftime("%b"),
                "is_today": current == today,
                "is_closed": practice_window(current) is None,
            }
        )

    rows = []
    for therapist in therapists:
        cells = []
        for day_info in days:
            current = day_info["date"]
            cell_start, cell_end = _day_bounds(current)
            items = []
            for booking in bookings:
                if (
                    booking.therapist_id == therapist.id
                    and cell_start <= booking.start < cell_end
                ):
                    items.append({"type": "booking", "start": booking.start, "booking": booking})
            for block in blocks:
                if (
                    block.applies_to_therapist(therapist.id)
                    and block.start < cell_end
                    and block.end > cell_start
                ):
                    items.append({"type": "block", "start": block.start, "block": block})
            items.sort(key=lambda item: item["start"])
            cells.append({"day": day_info, "items": items})
        rows.append({"therapist": therapist, "cells": cells})

    week_last = week_end - timedelta(days=1)
    week_label = (
        f"{week_start.day} {week_start.strftime('%b')} – "
        f"{week_last.day} {week_last.strftime('%b %Y')}"
    )
    return render(
        request,
        "staff/week.html",
        {
            "week_start": week_start,
            "week_label": week_label,
            "days": days,
            "rows": rows,
            "all_therapists": all_therapists,
            "selected": str(selected_therapist.pk) if selected_therapist else "all",
            "is_this_week": week_start <= today < week_end,
            "today_str": today.isoformat(),
            "prev_week": (week_start - timedelta(days=7)).isoformat(),
            "next_week": (week_start + timedelta(days=7)).isoformat(),
        },
    )


@staff_required
def block_out(request):
    now = timezone.now()
    if request.method == "POST":
        form = BlockOutForm(request.POST, now=now)
        if form.is_valid():
            data = form.cleaned_data
            day = data["date"]
            therapist = data.get("therapist")
            room = data.get("room")
            with transaction.atomic():
                _advisory_lock(day)
                conflicts = blockout_conflicts(
                    data["start"], data["end"], therapist=therapist, room=room
                )
                if conflicts:
                    described = "; ".join(
                        f"{format_time(b.start)} {b.therapist.full_name} with {b.customer.full_name} ({b.treatment.name})"
                        for b in conflicts[:3]
                    )
                    form.add_error(
                        None,
                        "This time overlaps with existing bookings: "
                        f"{described}. Cancel or move those bookings first.",
                    )
                else:
                    block = BlockOut.objects.create(
                        therapist=therapist,
                        room=room,
                        start=data["start"],
                        end=data["end"],
                        reason=data["reason"].strip(),
                        created_by=request.user,
                    )
                    who = block.therapist.full_name if block.therapist else "all therapists"
                    where = block.room.name if block.room else "all rooms"
                    messages.success(
                        request,
                        f"Blocked out {format_when(block.start)} to {format_time(block.end)} "
                        f"for {who} ({where}).",
                    )
                    return redirect(f"{reverse('staff_day')}?date={day.isoformat()}")
    else:
        initial = {}
        initial_therapist = request.GET.get("therapist")
        if initial_therapist:
            initial["therapist"] = initial_therapist
        form = BlockOutForm(now=now, initial=initial)

    upcoming = list(
        BlockOut.objects.filter(end__gte=now)
        .select_related("therapist", "room", "created_by")
        .order_by("start")[:30]
    )
    return render(
        request,
        "staff/block.html",
        {
            "form": form,
            "upcoming": upcoming,
            "today": today_local(now),
            "max_date": today_local(now) + timedelta(days=BOOKING_WINDOW_DAYS),
        },
    )


@staff_required
@require_POST
def block_delete(request, pk):
    block = get_object_or_404(BlockOut, pk=pk)
    day = block.start.astimezone(LONDON).date()
    label = f"{format_when(block.start)} to {format_time(block.end)}"
    block.delete()
    messages.success(request, f"Removed the block-out for {label}.")
    next_url = request.POST.get("next")
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}
    ):
        return redirect(next_url)
    return redirect(f"{reverse('staff_day')}?date={day.isoformat()}")


@staff_required
@require_POST
def booking_status(request, pk):
    booking = get_object_or_404(
        Booking.objects.select_related("customer", "treatment", "therapist", "room"),
        pk=pk,
    )
    action = request.POST.get("action")
    try:
        if action == "cancel":
            cancel_booking(booking, by_staff=True)
            message = (
                f"Cancelled {booking.customer.full_name}'s {format_time(booking.start)} "
                f"{booking.treatment.name} appointment."
            )
        else:
            mark_booking(booking, action)
            label = "arrived" if action == "arrived" else "missed"
            message = (
                f"Marked {booking.customer.full_name}'s {format_time(booking.start)} "
                f"appointment as {label}."
            )
    except BookingError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, message)

    next_url = request.POST.get("next")
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}
    ):
        return redirect(next_url)
    day = booking.start.astimezone(LONDON).date()
    return redirect(f"{reverse('staff_day')}?date={day.isoformat()}")


@staff_required
def customer_search(request):
    query = (request.GET.get("q") or "").strip()
    customers = []
    if query:
        qs = Customer.objects.annotate(booking_count=Count("bookings"))
        for term in query.split():
            qs = qs.filter(
                Q(first_name__icontains=term)
                | Q(last_name__icontains=term)
                | Q(email__icontains=term)
                | Q(phone__icontains=term)
            )
        customers = list(qs.order_by("last_name", "first_name")[:50])
    return render(
        request,
        "staff/customer_search.html",
        {"query": query, "customers": customers, "searched": bool(query)},
    )


@staff_required
def customer_detail(request, pk):
    customer = get_object_or_404(Customer, pk=pk)
    if request.method == "POST":
        form = CustomerContactForm(request.POST)
        if form.is_valid():
            customer.phone = form.cleaned_data["phone"]
            customer.staff_note = form.cleaned_data["staff_note"].strip()
            customer.save(update_fields=["staff_note"])
            messages.success(request, f"Saved the record for {customer.full_name}.")
            return redirect("staff_customer_detail", pk=customer.pk)
    else:
        form = CustomerContactForm(
            initial={"phone": customer.phone, "staff_note": customer.staff_note}
        )
    bookings = list(
        customer.bookings.select_related("treatment", "therapist", "room").order_by("-start")
    )
    now = timezone.now()
    upcoming = [
        b for b in bookings if b.status == Booking.Status.BOOKED and b.start > now
    ]
    past = [b for b in bookings if b not in upcoming]
    arrived = sum(1 for b in bookings if b.status == Booking.Status.ARRIVED)
    missed = sum(1 for b in bookings if b.status == Booking.Status.MISSED)
    cancelled = sum(1 for b in bookings if b.status == Booking.Status.CANCELLED)
    attended = [b for b in bookings if b.status == Booking.Status.ARRIVED]
    total_spent = sum((b.price for b in attended), 0)
    last_visit = max((b.start for b in attended), default=None)
    first_visit = min((b.start for b in attended), default=None)
    return render(
        request,
        "staff/customer_detail.html",
        {
            "customer": customer,
            "form": form,
            "upcoming": upcoming,
            "past": past,
            "arrived_count": arrived,
            "missed_count": missed,
            "cancelled_count": cancelled,
            "total_spent": total_spent,
            "last_visit": last_visit,
            "first_visit": first_visit,
            "now": now,
        },
    )


@staff_required
def mail_outbox(request):
    kind = (request.GET.get("kind") or "").strip()
    emails = OutgoingEmail.objects.select_related("booking").all()
    if kind in OutgoingEmail.Kind.values:
        emails = emails.filter(kind=kind)
    else:
        kind = ""
    paginator = Paginator(emails, 25)
    page_obj = paginator.get_page(request.GET.get("page"))
    return render(
        request,
        "staff/mail.html",
        {
            "page_obj": page_obj,
            "emails": page_obj.object_list,
            "kind": kind,
            "kinds": OutgoingEmail.Kind.choices,
            "total": paginator.count,
        },
    )
