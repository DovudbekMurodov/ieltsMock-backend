"""Faoliyat log: the staff activity log page and the per-object history panel.

Super admins see every entry. Admins need the Log section, and even then never
see entries made by super admins. Entries are read-only here; nothing in the
dashboard or the API edits or deletes them.
"""

from collections import defaultdict
from datetime import date, datetime, time, timedelta

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import render
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from apps.accounts.models import DashboardSection, StaffAuditAction, StaffAuditEvent

from . import audit
from .access import staff_required
from .nav import page_context
from .permissions import sections_of

PAGE_SIZE = 50


def can_see_log(user):
    return DashboardSection.LOG in sections_of(user)


def visible_events(user):
    events = StaffAuditEvent.objects.all()
    if not can_see_log(user):
        return events.none()
    if not user.is_superuser:
        events = events.exclude(actor_super=True)
    return events


def history_for(user, obj, limit=20):
    """Entries about one object that ``user`` may see (empty if no Log section)."""
    return list(
        visible_events(user)
        .filter(object_type=obj._meta.label, object_id=str(obj.pk))
        .select_related("actor")[:limit]
    )


def _day(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _aware(day, end=False):
    moment = datetime.combine(day + timedelta(days=1) if end else day, time.min)
    return timezone.make_aware(moment)


def attach_links(events):
    """Set ``event.link`` for a page of events with one query per object type."""
    wanted = defaultdict(set)
    for event in events:
        if event.object_type in audit.LINKS and event.object_id.isdigit():
            wanted[event.object_type].add(int(event.object_id))
    values = {}
    for label, ids in wanted.items():
        name, attr = audit.LINKS[label]
        model = apps.get_model(label)
        for pk, value in model.objects.filter(pk__in=ids).values_list("pk", attr):
            values[(label, str(pk))] = (name, value)
    for event in events:
        event.link = None
        if event.object_type == "accounts.User" and event.target_id:
            name = (
                "dashboard:staff-detail"
                if event.section == DashboardSection.STAFF
                else "dashboard:user-detail"
            )
            event.link = reverse(name, args=[event.target_id])
        elif (event.object_type, event.object_id) in values:
            name, value = values[(event.object_type, event.object_id)]
            try:
                event.link = reverse(name, args=[value])
            except NoReverseMatch:
                event.link = None
    return events


def _object_types(events):
    labels = events.order_by().values_list("object_type", flat=True).distinct()
    out = []
    for label in sorted(set(labels)):
        if not label:
            continue
        try:
            name = apps.get_model(label)._meta.verbose_name.capitalize()
        except LookupError:
            name = label
        out.append((label, name))
    return out


@staff_required
def activity_log(request):
    user = request.user
    events = visible_events(user)
    params = request.GET

    actor = params.get("actor", "")
    if actor.isdigit():
        # A failed sign-in has no actor; it is filed under the account tried.
        events = events.filter(
            Q(actor_id=actor) | Q(action=StaffAuditAction.LOGIN_FAILED, target_id=actor)
        )
    action = params.get("action", "")
    if action in StaffAuditAction.values:
        events = events.filter(action=action)
    section = params.get("section", "")
    if section in DashboardSection.values:
        events = events.filter(section=section)
    object_type = params.get("type", "")
    if object_type:
        events = events.filter(object_type=object_type)
    start, end = _day(params.get("start")), _day(params.get("end"))
    if start:
        events = events.filter(created_at__gte=_aware(start))
    if end:
        events = events.filter(created_at__lt=_aware(end, end=True))
    query = params.get("q", "").strip()
    if query:
        events = events.filter(
            Q(object_label__icontains=query)
            | Q(detail__icontains=query)
            | Q(actor_email__icontains=query)
            | Q(target_email__icontains=query)
            | Q(object_id=query)
        )

    page = Paginator(events.select_related("actor"), PAGE_SIZE).get_page(params.get("page"))
    attach_links(page.object_list)

    staff = get_user_model().objects.filter(is_staff=True).order_by("email")
    if not user.is_superuser:
        staff = staff.exclude(is_superuser=True)
    keep = params.copy()
    keep.pop("page", None)

    return render(
        request,
        "dashboard/activity_log.html",
        page_context(
            request,
            page=page,
            staff=staff,
            actions=StaffAuditAction.choices,
            sections=DashboardSection.choices,
            object_types=_object_types(visible_events(user)),
            filters={
                "actor": actor,
                "action": action,
                "section": section,
                "type": object_type,
                "start": params.get("start", ""),
                "end": params.get("end", ""),
                "q": query,
            },
            querystring=keep.urlencode(),
        ),
    )
