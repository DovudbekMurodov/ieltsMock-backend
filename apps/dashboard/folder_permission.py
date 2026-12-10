"""The one check for who may manage content folders.

Staff with the Content section. The roles/sections work on
``feat/dashboard-icons`` adds ``apps.dashboard.permissions``; until that is
merged, any active staff member passes. Keep every folder view on
``folder_manager_required`` so the rule changes here only.
"""

from functools import wraps

from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse


def can_manage_folders(user) -> bool:
    if not (user.is_authenticated and user.is_active and user.is_staff):
        return False
    try:
        from apps.accounts.models import DashboardSection

        from .permissions import can_open
    except ImportError:
        return True
    return can_open(user, DashboardSection.CONTENT)


def folder_manager_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect(f"{reverse('dashboard:login')}?next={request.path}")
        if not request.user.is_staff:
            raise Http404
        if not can_manage_folders(request.user):
            try:
                from .access import forbidden
            except ImportError:
                from django.core.exceptions import PermissionDenied

                raise PermissionDenied from None
            return forbidden(request)
        return view(request, *args, **kwargs)

    return wrapper
