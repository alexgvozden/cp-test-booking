from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView, LogoutView
from django.db.models import Q
from django.shortcuts import redirect, render
from django.urls import reverse_lazy

from .forms import SignInForm


class SignInView(LoginView):
    template_name = "accounts/sign_in.html"
    authentication_form = SignInForm
    redirect_authenticated_user = True

    def get_success_url(self):
        user = self.request.user
        if user.is_staff:
            return str(reverse_lazy("staff_day"))
        if self.request.GET.get("next"):
            return super().get_success_url()
        return str(reverse_lazy("my_bookings"))


class SignOutView(LogoutView):
    next_page = "/"
    http_method_names = ["post", "options"]


sign_in = SignInView.as_view()
sign_out = SignOutView.as_view()


@login_required
def my_bookings(request):
    from practice.models import Booking

    user = request.user
    if user.is_staff and not hasattr(user, "customer"):
        return redirect("staff_day")

    email = (user.email or "").strip().lower()
    bookings = (
        Booking.objects.filter(Q(customer__user=user) | Q(customer__email__iexact=email))
        .select_related("treatment", "therapist", "room", "customer")
        .distinct()
        .order_by("-start")
    )
    upcoming = [b for b in bookings if b.is_upcoming]
    past = [b for b in bookings if not b.is_upcoming]
    return render(
        request,
        "accounts/my_bookings.html",
        {"upcoming": upcoming, "past": past},
    )
