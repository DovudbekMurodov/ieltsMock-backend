"""Users -> Staff: who can open the dashboard, with which role and sections.

Every rule lives in permissions.py and is checked here on the server; the
templates only leave out buttons the server would refuse anyway.
"""

from django.contrib import messages
from django.contrib.auth import get_user_model, update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm, SetPasswordForm
from django.db import transaction
from django.db.models import ProtectedError
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.accounts.models import (
    DashboardSection,
    StaffAccess,
    StaffAuditAction,
    StaffAuditEvent,
)
from apps.accounts.tokens import revoke_all_for_user

from .access import forbidden, staff_required
from .nav import page_context
from .permissions import (
    Denied,
    Role,
    can_manage,
    check_change,
    check_delete,
    merge_sections,
    role_of,
    sections_of,
)
from .staff_forms import (
    DeleteForm,
    ProfileForm,
    StaffCreateForm,
    StaffEditForm,
    style_password_form,
)

SECTION_LABELS = dict(DashboardSection.choices)


def audit(actor, target, action, detail=""):
    StaffAuditEvent.objects.create(
        actor=actor,
        actor_email=(actor.email or str(actor)) if actor else "",
        target=target,
        # Telegram-only accounts have no email.
        target_email=target.email or str(target),
        action=action,
        detail=detail[:300],
    )


def stored_sections(user):
    return StaffAccess.objects.filter(user=user).values_list("sections", flat=True).first() or []


def section_names(codes):
    return ", ".join(str(SECTION_LABELS.get(code, code)) for code in codes) or "none"


def lock_supers():
    """Serialise changes that could remove the last super admin."""
    list(
        get_user_model()
        .objects.select_for_update()
        .filter(is_staff=True, is_superuser=True, is_active=True)
    )


@staff_required
def staff_list(request):
    staff = (
        get_user_model()
        .objects.filter(is_staff=True)
        .select_related("staff_access")
        .order_by("-is_active", "-is_superuser", "email")
    )
    rows = []
    for user in staff:
        access = getattr(user, "staff_access", None)
        codes = sorted(SECTION_LABELS) if user.is_superuser else (access.sections if access else [])
        rows.append(
            {
                "user": user,
                "role": role_of(user),
                "sections": [SECTION_LABELS[c] for c in codes if c in SECTION_LABELS],
                "manageable": can_manage(request.user, user),
            }
        )
    return render(
        request,
        "dashboard/staff/list.html",
        page_context(request, rows=rows, Role=Role, all_count=len(SECTION_LABELS)),
    )


@staff_required
def staff_create(request):
    actor = request.user
    form = StaffCreateForm(request.POST or None, actor=actor)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        if data["role"] == Role.SUPER and not actor.is_superuser:
            form.add_error("role", "Only a super admin can create a super admin.")
        else:
            with transaction.atomic():
                user = get_user_model().objects.create_user(
                    email=data["email"],
                    password=data["password1"],
                    first_name=data["first_name"],
                    last_name=data["last_name"],
                    is_staff=True,
                    is_superuser=data["role"] == Role.SUPER,
                )
                sections = merge_sections(actor, [], data["sections"])
                if data["role"] == Role.ADMIN:
                    StaffAccess.objects.create(user=user, sections=sections)
                detail = Role.LABELS[data["role"]]
                if data["role"] == Role.ADMIN:
                    detail += f"; sections: {section_names(sections)}"
                audit(actor, user, StaffAuditAction.CREATED, detail)
            messages.success(request, f"{user.email} can now sign in to the dashboard.")
            return redirect("dashboard:staff-detail", pk=user.pk)
    return render(request, "dashboard/staff/create.html", page_context(request, form=form))


@staff_required
def staff_detail(request, pk):
    actor = request.user
    target = get_object_or_404(get_user_model(), pk=pk)
    if not can_manage(actor, target):
        return forbidden(request, "Only a super admin can open a super admin's account.")

    current = stored_sections(target)
    form = StaffEditForm(request.POST or None, actor=actor, target=target, current_sections=current)
    if request.method == "POST" and form.is_valid():
        try:
            save_changes(actor, target, current, form.cleaned_data)
        except Denied as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, "Saved.")
            return redirect("dashboard:staff-detail", pk=target.pk)

    return render(request, "dashboard/staff/detail.html", detail_context(request, target, form))


def detail_context(request, target, form, password_form=None, delete_form=None):
    actor = request.user
    own = sections_of(actor)
    current = set(stored_sections(target))
    sections = [
        {
            "code": code,
            "label": label,
            "checked": code in (set(form["sections"].value() or []) if form.is_bound else current),
            # Admins cannot hand out or take away a section they don't hold.
            "locked": code not in own,
        }
        for code, label in DashboardSection.choices
    ]
    return page_context(
        request,
        target=target,
        role=role_of(target),
        Role=Role,
        form=form,
        sections=sections,
        is_self=target.pk == actor.pk,
        password_form=password_form or style_password_form(SetPasswordForm(target)),
        delete_form=delete_form or DeleteForm(target=target),
        can_delete=actor.is_superuser and target.pk != actor.pk,
        events=StaffAuditEvent.objects.filter(target=target)[:50],
    )


def save_changes(actor, target, current, data):
    role, active = data["role"], data["is_active"]
    with transaction.atomic():
        lock_supers()
        target.refresh_from_db()
        check_change(actor, target, role=role, active=active)

        before_role = role_of(target)
        profile = []
        for field in ("email", "first_name", "last_name"):
            if getattr(target, field) != data[field]:
                profile.append(field.replace("_", " "))
                setattr(target, field, data[field])

        target.is_staff = role in (Role.SUPER, Role.ADMIN)
        target.is_superuser = role == Role.SUPER
        was_active, target.is_active = target.is_active, active
        target.save()

        if profile:
            audit(actor, target, StaffAuditAction.PROFILE, ", ".join(profile))
        if role != before_role:
            audit(
                actor,
                target,
                StaffAuditAction.ROLE,
                f"{Role.LABELS[before_role]} → {Role.LABELS[role]}",
            )

        if role == Role.ADMIN:
            new = merge_sections(actor, current, data["sections"])
        elif role == Role.STUDENT:
            new = []
        else:
            new = list(current)  # super admins see everything; keep the list for a later demotion
        if sorted(new) != sorted(current):
            StaffAccess.objects.update_or_create(user=target, defaults={"sections": new})
            audit(
                actor,
                target,
                StaffAuditAction.SECTIONS,
                f"{section_names(sorted(current))} → {section_names(new)}",
            )

        if was_active != active:
            audit(
                actor,
                target,
                StaffAuditAction.ACTIVATED if active else StaffAuditAction.DEACTIVATED,
            )
            if not active:
                revoke_all_for_user(target)


@require_POST
@staff_required
def staff_password(request, pk):
    actor = request.user
    target = get_object_or_404(get_user_model(), pk=pk)
    if not can_manage(actor, target):
        return forbidden(request, "Only a super admin can change a super admin's password.")
    if target.pk == actor.pk:
        # Your own password needs your current one: My account.
        return redirect("dashboard:account")
    form = style_password_form(SetPasswordForm(target, request.POST))
    if form.is_valid():
        form.save()
        revoke_all_for_user(target)
        audit(actor, target, StaffAuditAction.PASSWORD, "set by staff; signed out everywhere")
        messages.success(request, f"Password changed. {target.email} was signed out everywhere.")
        return redirect("dashboard:staff-detail", pk=target.pk)
    edit = StaffEditForm(actor=actor, target=target, current_sections=stored_sections(target))
    return render(
        request,
        "dashboard/staff/detail.html",
        detail_context(request, target, edit, password_form=form),
        status=400,
    )


@require_POST
@staff_required
def staff_delete(request, pk):
    actor = request.user
    target = get_object_or_404(get_user_model(), pk=pk)
    form = DeleteForm(request.POST, target=target)
    try:
        check_delete(actor, target)
    except Denied as error:
        return forbidden(request, str(error))
    if not form.is_valid():
        edit = StaffEditForm(actor=actor, target=target, current_sections=stored_sections(target))
        return render(
            request,
            "dashboard/staff/detail.html",
            detail_context(request, target, edit, delete_form=form),
            status=400,
        )
    try:
        with transaction.atomic():
            lock_supers()
            check_delete(actor, target)
            audit(actor, target, StaffAuditAction.DELETED)
            email = target.email
            target.delete()
    except ProtectedError:
        messages.error(
            request, "This account owns records that must be kept. Deactivate it instead."
        )
        return redirect("dashboard:staff-detail", pk=pk)
    except Denied as error:
        return forbidden(request, str(error))
    messages.success(request, f"{email} was deleted.")
    return redirect("dashboard:staff-list")


@staff_required
def account(request):
    """Your own name and password. Open to every staff member."""
    user = request.user
    profile = ProfileForm(
        request.POST if request.POST.get("form") == "profile" else None,
        initial={"first_name": user.first_name, "last_name": user.last_name},
    )
    password = style_password_form(
        PasswordChangeForm(user, request.POST if request.POST.get("form") == "password" else None)
    )
    if request.method == "POST":
        if profile.is_bound and profile.is_valid():
            user.first_name = profile.cleaned_data["first_name"]
            user.last_name = profile.cleaned_data["last_name"]
            user.save(update_fields=["first_name", "last_name"])
            messages.success(request, "Saved.")
            return redirect("dashboard:account")
        if password.is_bound and password.is_valid():
            password.save()
            # Keep this session; every other one (and every app token) ends.
            update_session_auth_hash(request, user)
            revoke_all_for_user(user)
            audit(user, user, StaffAuditAction.PASSWORD, "changed by the account owner")
            messages.success(request, "Password changed. Other devices were signed out.")
            return redirect("dashboard:account")
    return render(
        request,
        "dashboard/staff/account.html",
        page_context(
            request,
            profile=profile,
            password=password,
            role=Role.LABELS[role_of(user)],
            sections=[SECTION_LABELS[c] for c in sorted(sections_of(user))],
        ),
        status=400 if request.method == "POST" else 200,
    )
