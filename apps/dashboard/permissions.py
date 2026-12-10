"""Who may open which dashboard page, and who may change whose staff account.

Roles sit on Django's own flags:

    super admin  is_staff + is_superuser   every section, manages everyone
    admin        is_staff                  only the sections in StaffAccess
    student      neither                   no dashboard

Every rule here is enforced by the views; templates only hide what the
server would refuse anyway.
"""

from django.contrib.auth import get_user_model

from apps.accounts.models import DashboardSection, StaffAccess

ALL_SECTIONS = frozenset(DashboardSection.values)


class Role:
    SUPER = "super"
    ADMIN = "admin"
    STUDENT = "student"

    LABELS = {SUPER: "Super admin", ADMIN: "Admin", STUDENT: "Student (no dashboard)"}


# --- page access -----------------------------------------------------------

# URL names under the dashboard namespace -> section. Checked first.
PAGE_SECTIONS = {
    "overview": None,
    "logout": None,
    "account": None,
    "listening-list": DashboardSection.CONTENT,
    "section-create": DashboardSection.CONTENT,
    "paper-preview": DashboardSection.CONTENT,
    "paper-export": DashboardSection.CONTENT,
    "test-analytics": DashboardSection.ANALYTICS,
    "analytics": DashboardSection.ANALYTICS,
    "question-analysis": DashboardSection.ANALYTICS,
    "speaking-sessions": DashboardSection.GRADING,
    "grade-submission": DashboardSection.GRADING,
    "user-list": DashboardSection.STUDENTS,
    "user-detail": DashboardSection.STUDENTS,
    "course-access": DashboardSection.COURSE,
    "activity-log": DashboardSection.LOG,
}

# Then by prefix. Anything matched by neither needs a super admin, so a new
# page is closed until someone files it under a section.
PREFIX_SECTIONS = [
    ("test-", DashboardSection.CONTENT),
    ("audio-", DashboardSection.CONTENT),
    ("writing-", DashboardSection.CONTENT),
    ("speaking-", DashboardSection.CONTENT),
    ("vocabulary-", DashboardSection.CONTENT),
    ("hx-", DashboardSection.CONTENT),
    ("grading-", DashboardSection.GRADING),
    ("attempt-", DashboardSection.STUDENTS),
    ("course-", DashboardSection.COURSE),
    ("analytics-", DashboardSection.ANALYTICS),
    ("staff-", DashboardSection.STAFF),
    ("band-scale-", DashboardSection.SETTINGS),
]

SUPER_ONLY = object()


def section_for(url_name):
    if url_name in PAGE_SECTIONS:
        return PAGE_SECTIONS[url_name]
    for prefix, section in PREFIX_SECTIONS:
        if url_name and url_name.startswith(prefix):
            return section
    return SUPER_ONLY


def role_of(user):
    if user.is_staff and user.is_superuser:
        return Role.SUPER
    if user.is_staff:
        return Role.ADMIN
    return Role.STUDENT


def sections_of(user):
    """Sections the user can open; cached on the instance for one request."""
    cached = getattr(user, "_dashboard_sections", None)
    if cached is not None:
        return cached
    if not (user.is_authenticated and user.is_active and user.is_staff):
        sections = frozenset()
    elif user.is_superuser:
        sections = ALL_SECTIONS
    else:
        access = StaffAccess.objects.filter(user=user).values_list("sections", flat=True).first()
        sections = frozenset(access or ()) & ALL_SECTIONS
    user._dashboard_sections = sections
    return sections


def can_open(user, section):
    if section is SUPER_ONLY:
        return user.is_superuser
    return section is None or section in sections_of(user)


# --- managing staff accounts -----------------------------------------------


class Denied(Exception):
    """A change the acting user may not make. The message is shown to them."""


def other_active_supers(user):
    return (
        get_user_model()
        .objects.filter(is_staff=True, is_superuser=True, is_active=True)
        .exclude(pk=user.pk)
    )


def can_manage(actor, target):
    """May ``actor`` open ``target``'s staff page and change it at all?"""
    if DashboardSection.STAFF not in sections_of(actor):
        return False
    return actor.is_superuser or not target.is_superuser


def roles_for(actor):
    if actor.is_superuser:
        return [Role.SUPER, Role.ADMIN, Role.STUDENT]
    return [Role.ADMIN, Role.STUDENT]


def check_change(actor, target, *, role=None, active=None):
    """Raise Denied if the change breaks a rule. ``target`` is the saved state."""
    if not can_manage(actor, target):
        raise Denied("Only a super admin can change a super admin.")
    current = role_of(target)
    if role is not None and role != current:
        if Role.SUPER in (role, current) and not actor.is_superuser:
            raise Denied("Only a super admin can grant or remove the super admin role.")
        if target.pk == actor.pk and current == Role.SUPER:
            raise Denied("You cannot remove your own super admin role.")
    if active is False and target.pk == actor.pk:
        raise Denied("You cannot deactivate your own account.")
    losing_super = (
        current == Role.SUPER
        and target.is_active
        and ((role is not None and role != Role.SUPER) or active is False)
    )
    if losing_super and not other_active_supers(target).exists():
        raise Denied("This is the last active super admin. Make someone else super admin first.")


def check_delete(actor, target):
    if not actor.is_superuser:
        raise Denied("Only a super admin can delete an account.")
    if target.pk == actor.pk:
        raise Denied("You cannot delete your own account.")
    if role_of(target) == Role.SUPER and target.is_active:
        if not other_active_supers(target).exists():
            raise Denied("This is the last active super admin.")


def merge_sections(actor, current, requested):
    """Sections after an edit by ``actor``.

    An admin can only hand out or take away sections they hold themselves;
    anything else on the account stays exactly as it was.
    """
    own = sections_of(actor)
    requested = set(requested) & ALL_SECTIONS
    kept = set(current) - own
    return sorted((requested & own) | kept)
