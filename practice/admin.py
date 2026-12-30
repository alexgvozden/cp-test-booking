from django.contrib import admin

from .models import (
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


class TherapistHoursInline(admin.TabularInline):
    model = TherapistHours
    extra = 0


@admin.register(Therapist)
class TherapistAdmin(admin.ModelAdmin):
    list_display = ("full_name", "title", "is_active", "display_order")
    list_filter = ("is_active",)
    search_fields = ("first_name", "last_name", "title")
    prepopulated_fields = {"slug": ("first_name", "last_name")}
    inlines = [TherapistHoursInline]


@admin.register(TherapistHours)
class TherapistHoursAdmin(admin.ModelAdmin):
    list_display = ("therapist", "weekday", "starts_at", "ends_at")
    list_filter = ("therapist", "weekday")


@admin.register(Treatment)
class TreatmentAdmin(admin.ModelAdmin):
    list_display = ("name", "category", "duration_minutes", "price", "is_active", "display_order")
    list_filter = ("category", "duration_minutes", "is_active")
    search_fields = ("name", "summary", "description")
    prepopulated_fields = {"slug": ("name",)}
    filter_horizontal = ("therapists",)


@admin.register(Room)
class RoomAdmin(admin.ModelAdmin):
    list_display = ("name", "is_active", "display_order", "description")
    list_filter = ("is_active",)


@admin.register(OpeningHours)
class OpeningHoursAdmin(admin.ModelAdmin):
    list_display = ("weekday", "is_closed", "opens_at", "closes_at")
    ordering = ("weekday",)


@admin.register(ClosedDay)
class ClosedDayAdmin(admin.ModelAdmin):
    list_display = ("date", "reason")
    ordering = ("date",)


@admin.register(Booking)
class BookingAdmin(admin.ModelAdmin):
    list_display = (
        "reference",
        "start",
        "customer",
        "treatment",
        "therapist",
        "room",
        "status",
        "price",
    )
    list_filter = ("status", "therapist", "treatment", "room")
    search_fields = (
        "reference",
        "customer__first_name",
        "customer__last_name",
        "customer__email",
    )
    date_hierarchy = "start"
    list_select_related = ("customer", "treatment", "therapist", "room")
    readonly_fields = ("reference", "token", "created_at", "updated_at")
    fields = (
        "reference",
        "status",
        "customer",
        "treatment",
        "therapist",
        "room",
        "start",
        "end",
        "price",
        "any_therapist",
        "note",
        "reminder_sent_at",
        "thanks_sent_at",
        "cancelled_at",
        "created_at",
        "updated_at",
    )


@admin.register(BlockOut)
class BlockOutAdmin(admin.ModelAdmin):
    list_display = ("start", "end", "therapist", "room", "reason", "created_by")
    list_filter = ("therapist", "room")
    search_fields = ("reason",)
    readonly_fields = ("created_at",)
    fields = ("therapist", "room", "start", "end", "reason", "created_by", "created_at")


@admin.register(OutgoingEmail)
class OutgoingEmailAdmin(admin.ModelAdmin):
    list_display = ("created_at", "kind", "to_email", "subject")
    list_filter = ("kind",)
    search_fields = ("to_email", "to_name", "subject", "body")
    readonly_fields = ("created_at", "kind", "to_name", "to_email", "subject", "body", "booking")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
