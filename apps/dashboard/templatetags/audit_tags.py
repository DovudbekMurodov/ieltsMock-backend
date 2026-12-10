from django import template
from django.apps import apps

from apps.accounts.models import StaffAuditAction as A

register = template.Library()

ICONS = {
    A.CREATED: "plus",
    A.UPDATED: "pencil",
    A.DELETED: "trash-2",
    A.PUBLISHED: "check",
    A.UNPUBLISHED: "x",
    A.PERMISSION: "lock",
    A.BULK: "layers",
    A.IMPORTED: "upload",
    A.REORDERED: "grip-vertical",
    A.PROFILE: "pencil",
    A.ROLE: "shield",
    A.SECTIONS: "shield",
    A.PASSWORD: "key",
    A.ACTIVATED: "check",
    A.DEACTIVATED: "lock",
    A.LOGIN: "log-in",
    A.LOGOUT: "log-out",
    A.LOGIN_FAILED: "alert-triangle",
}

TONES = {
    A.CREATED: "bg-green-50 text-green-700",
    A.DELETED: "bg-red-50 text-red-700",
    A.LOGIN_FAILED: "bg-red-50 text-red-700",
    A.PUBLISHED: "bg-green-50 text-green-700",
    A.PERMISSION: "bg-amber-50 text-amber-700",
    A.ROLE: "bg-amber-50 text-amber-700",
    A.SECTIONS: "bg-amber-50 text-amber-700",
    A.PASSWORD: "bg-amber-50 text-amber-700",
}


@register.simple_tag
def sign_in_actions():
    return (A.LOGIN, A.LOGOUT, A.LOGIN_FAILED)


@register.filter
def action_icon(action):
    return ICONS.get(action, "circle-dot")


@register.filter
def action_tone(action):
    return TONES.get(action, "bg-gray-100 text-gray-600")


@register.filter
def type_name(label):
    if not label:
        return ""
    try:
        return apps.get_model(label)._meta.verbose_name
    except (LookupError, ValueError):
        return label


@register.inclusion_tag("dashboard/partials/history_panel.html", takes_context=True)
def history(context, obj):
    """The "Tarix" panel: this object's log entries, for viewers with the Log section."""
    from apps.dashboard.log_views import attach_links, can_see_log, history_for

    user = context["request"].user
    can_see = obj is not None and can_see_log(user)
    events = attach_links(history_for(user, obj)) if can_see else []
    return {
        "can_see": can_see,
        "events": events,
        "object_type": obj._meta.label if obj is not None else "",
        "object_id": obj.pk if obj is not None else "",
        "request": context["request"],
    }
