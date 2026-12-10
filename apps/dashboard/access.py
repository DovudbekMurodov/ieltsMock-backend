"""Staff gate.

Non-staff get a 404 rather than a 403: a 403 confirms the dashboard exists at
that URL, which is free reconnaissance. Staff who lack the section a page
belongs to get a 403 page that says so: they already know the dashboard.
"""

from functools import wraps

from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse

from .permissions import can_open, section_for


def staff_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect(f"{reverse('dashboard:login')}?next={request.path}")
        if not request.user.is_staff:
            raise Http404
        match = request.resolver_match
        section = section_for(match.url_name if match else None)
        if not can_open(request.user, section):
            return forbidden(request)
        return view(request, *args, **kwargs)

    return wrapper


def forbidden(request, message=""):
    from .nav import page_context

    return render(
        request,
        "dashboard/forbidden.html",
        page_context(request, message=message),
        status=403,
    )
