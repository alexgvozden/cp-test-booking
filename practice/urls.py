from django.urls import path

from . import staff_views, views

urlpatterns = [
    path("", views.home, name="home"),
    path("treatments/<slug:slug>/", views.treatment_detail, name="treatment_detail"),
    path("book/", views.book_treatment, name="book_treatment"),
    path("book/<slug:treatment_slug>/", views.book_therapist, name="book_therapist"),
    path(
        "book/<slug:treatment_slug>/<slug:therapist_token>/",
        views.book_day,
        name="book_day",
    ),
    path(
        "book/<slug:treatment_slug>/<slug:therapist_token>/<str:date_str>/",
        views.book_time,
        name="book_time",
    ),
    path(
        "book/<slug:treatment_slug>/<slug:therapist_token>/<str:date_str>/<str:time_str>/",
        views.book_details,
        name="book_details",
    ),
    path("booking/<uuid:token>/", views.booking_detail, name="booking_detail"),
    path(
        "booking/<uuid:token>/change/",
        views.booking_change_day,
        name="booking_change_day",
    ),
    path(
        "booking/<uuid:token>/change/<str:date_str>/",
        views.booking_change_time,
        name="booking_change_time",
    ),
    path("booking/<uuid:token>/cancel/", views.booking_cancel, name="booking_cancel"),
    path("staff/", staff_views.staff_home, name="staff_home"),
    path("staff/day/", staff_views.day_view, name="staff_day"),
    path("staff/week/", staff_views.week_view, name="staff_week"),
    path("staff/block/", staff_views.block_out, name="staff_block"),
    path("staff/block/<int:pk>/delete/", staff_views.block_delete, name="staff_block_delete"),
    path("staff/bookings/<int:pk>/status/", staff_views.booking_status, name="staff_booking_status"),
    path("staff/customers/", staff_views.customer_search, name="staff_customers"),
    path("staff/customers/<int:pk>/", staff_views.customer_detail, name="staff_customer_detail"),
    path("staff/mail/", staff_views.mail_outbox, name="staff_mail"),
]
