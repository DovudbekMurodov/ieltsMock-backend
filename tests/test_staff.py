"""Staff and role management: every rule is checked on the server."""

import importlib

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.urls import get_resolver, reverse

from apps.accounts.models import StaffAccess, StaffAuditAction, StaffAuditEvent
from apps.dashboard.permissions import SUPER_ONLY, section_for

User = get_user_model()
PW = "pw-test-1234"
NEW_PW = "Correct-Horse-91"

ALL = ["content", "grading", "students", "course", "analytics", "staff", "settings"]


def make(email, *, role="admin", sections=(), active=True):
    user = User.objects.create_user(
        email=email,
        password=PW,
        is_staff=role in ("super", "admin"),
        is_superuser=role == "super",
        is_active=active,
    )
    if role == "admin":
        StaffAccess.objects.create(user=user, sections=list(sections))
    return user


@pytest.fixture
def boss(db):
    return make("boss@example.com", role="super")


@pytest.fixture
def manager(db):
    # An admin who manages staff but has no grading or settings.
    return make("manager@example.com", sections=["staff", "content", "students"])


def client_for(client, user):
    client.force_login(user)
    return client


def create_payload(**overrides):
    data = {
        "email": "new@example.com",
        "first_name": "New",
        "last_name": "Person",
        "role": "admin",
        "sections": ["content"],
        "password1": NEW_PW,
        "password2": NEW_PW,
    }
    data.update(overrides)
    return data


def edit_payload(target, **overrides):
    access = StaffAccess.objects.filter(user=target).first()
    data = {
        "email": target.email,
        "first_name": target.first_name,
        "last_name": target.last_name,
        "role": "super" if target.is_superuser else "admin" if target.is_staff else "student",
        "sections": access.sections if access else [],
    }
    if target.is_active:
        data["is_active"] = "on"
    data.update(overrides)
    return {k: v for k, v in data.items() if v is not None}


# --- page access --------------------------------------------------------------


def test_every_dashboard_page_belongs_to_a_section():
    """A new page must be filed under a section; otherwise it is super-admin only."""
    resolver = get_resolver().namespace_dict["dashboard"][1]
    names = {name for name in resolver.reverse_dict if isinstance(name, str)}
    unfiled = sorted(n for n in names if n != "login" and section_for(n) is SUPER_ONLY)
    assert unfiled == []


def test_admin_gets_403_outside_their_sections(client, db):
    admin = make("a@example.com", sections=["content"])
    c = client_for(client, admin)
    assert c.get(reverse("dashboard:test-list")).status_code == 200
    for name in ("grading-queue", "user-list", "analytics", "course-panel", "staff-list"):
        response = c.get(reverse(f"dashboard:{name}"))
        assert response.status_code == 403, name
        assert "have access to this page" in response.content.decode()


def test_admin_without_sections_sees_only_the_overview(client, db):
    c = client_for(client, make("none@example.com"))
    assert c.get(reverse("dashboard:overview")).status_code == 200
    assert c.get(reverse("dashboard:account")).status_code == 200
    assert c.get(reverse("dashboard:test-list")).status_code == 403


def test_students_still_get_404(client, user):
    client.force_login(user)
    assert client.get(reverse("dashboard:overview")).status_code == 404


def test_htmx_endpoints_follow_the_content_section(client, db):
    c = client_for(client, make("g@example.com", sections=["grading"]))
    response = c.post(reverse("dashboard:hx-test-meta", args=[1]), {"title": "x"})
    assert response.status_code == 403


def test_sidebar_lists_only_allowed_sections(client, db):
    c = client_for(client, make("an@example.com", sections=["analytics", "students"]))
    html = c.get(reverse("dashboard:overview")).content.decode()
    nav = html[html.index('aria-label="Dashboard"') : html.index("</nav>")]
    assert "Analytics" in nav and "Users" in nav
    for hidden in ("Reading", "Listening", "Grading", "EnglishUp course"):
        assert hidden not in nav


def test_tabs_hide_pages_the_admin_cannot_open(client, db):
    c = client_for(client, make("st@example.com", sections=["students"]))
    html = c.get(reverse("dashboard:user-list")).content.decode()
    assert reverse("dashboard:attempt-list") in html
    assert reverse("dashboard:staff-list") not in html


def test_student_page_hides_course_card_without_course_section(client, user):
    c = client_for(client, make("st@example.com", sections=["students"]))
    html = c.get(reverse("dashboard:user-detail", args=[user.pk])).content.decode()
    assert 'id="course-access"' not in html


def test_students_tab_lists_only_students(client, boss, user):
    html = client_for(client, boss).get(reverse("dashboard:user-list")).content.decode()
    assert user.email in html
    assert boss.email not in html.split("<tbody")[1]


# --- creating -------------------------------------------------------------------


def test_super_admin_creates_an_admin_with_sections(client, boss):
    response = client_for(client, boss).post(
        reverse("dashboard:staff-create"), create_payload(sections=["content", "grading"])
    )
    assert response.status_code == 302
    new = User.objects.get(email="new@example.com")
    assert new.is_staff and not new.is_superuser
    assert new.check_password(NEW_PW)
    assert sorted(new.staff_access.sections) == ["content", "grading"]
    event = StaffAuditEvent.objects.get(target=new)
    assert event.action == StaffAuditAction.CREATED and event.actor == boss
    assert NEW_PW not in event.detail


def test_super_admin_can_create_a_super_admin(client, boss):
    client_for(client, boss).post(reverse("dashboard:staff-create"), create_payload(role="super"))
    assert User.objects.get(email="new@example.com").is_superuser


def test_admin_cannot_create_a_super_admin(client, manager):
    response = client_for(client, manager).post(
        reverse("dashboard:staff-create"), create_payload(role="super")
    )
    assert response.status_code == 200
    assert not User.objects.filter(email="new@example.com").exists()


def test_admin_cannot_grant_a_section_they_lack(client, manager):
    response = client_for(client, manager).post(
        reverse("dashboard:staff-create"), create_payload(sections=["content", "grading"])
    )
    assert response.status_code == 200  # form error, nothing created
    assert not User.objects.filter(email="new@example.com").exists()


def test_admin_can_create_an_admin_with_their_own_sections(client, manager):
    client_for(client, manager).post(
        reverse("dashboard:staff-create"), create_payload(sections=["content"])
    )
    assert User.objects.get(email="new@example.com").staff_access.sections == ["content"]


def test_create_rejects_weak_mismatched_and_duplicate(client, boss, user):
    c = client_for(client, boss)
    url = reverse("dashboard:staff-create")
    assert c.post(url, create_payload(password1="short", password2="short")).status_code == 200
    assert c.post(url, create_payload(password2="Different-Horse-91")).status_code == 200
    assert c.post(url, create_payload(email=user.email.upper())).status_code == 200
    assert not User.objects.filter(email="new@example.com").exists()


def test_password_never_echoed_back(client, boss):
    html = (
        client_for(client, boss)
        .post(reverse("dashboard:staff-create"), create_payload(password2="Different-Horse-91"))
        .content.decode()
    )
    assert NEW_PW not in html


def test_admin_without_staff_section_cannot_create(client, db):
    c = client_for(client, make("c@example.com", sections=["content"]))
    assert c.post(reverse("dashboard:staff-create"), create_payload()).status_code == 403
    assert not User.objects.filter(email="new@example.com").exists()


# --- editing ----------------------------------------------------------------------


def test_admin_cannot_open_or_edit_a_super_admin(client, manager, boss):
    c = client_for(client, manager)
    assert c.get(reverse("dashboard:staff-detail", args=[boss.pk])).status_code == 403
    response = c.post(
        reverse("dashboard:staff-detail", args=[boss.pk]), edit_payload(boss, role="admin")
    )
    assert response.status_code == 403
    boss.refresh_from_db()
    assert boss.is_superuser


def test_admin_cannot_promote_anyone_to_super(client, manager):
    other = make("other@example.com", sections=["content"])
    client_for(client, manager).post(
        reverse("dashboard:staff-detail", args=[other.pk]), edit_payload(other, role="super")
    )
    other.refresh_from_db()
    assert not other.is_superuser


def test_admin_cannot_promote_themselves(client, manager):
    client_for(client, manager).post(
        reverse("dashboard:staff-detail", args=[manager.pk]), edit_payload(manager, role="super")
    )
    manager.refresh_from_db()
    assert not manager.is_superuser


def test_admin_only_changes_sections_they_hold(client, manager):
    other = make("other@example.com", sections=["content", "grading"])
    # Manager holds content but not grading: unticking grading does nothing,
    # adding settings does nothing, unticking content works.
    client_for(client, manager).post(
        reverse("dashboard:staff-detail", args=[other.pk]),
        edit_payload(other, sections=["students", "settings"]),
    )
    other.staff_access.refresh_from_db()
    assert sorted(other.staff_access.sections) == ["grading", "students"]


def test_admin_can_edit_another_admin(client, manager):
    other = make("other@example.com", sections=["content"])
    client_for(client, manager).post(
        reverse("dashboard:staff-detail", args=[other.pk]),
        edit_payload(other, first_name="Renamed", email="renamed@example.com"),
    )
    other.refresh_from_db()
    assert other.first_name == "Renamed" and other.email == "renamed@example.com"
    assert StaffAuditEvent.objects.filter(target=other, action=StaffAuditAction.PROFILE).exists()


def test_admin_can_demote_an_admin_to_student(client, manager):
    other = make("other@example.com", sections=["content"])
    client_for(client, manager).post(
        reverse("dashboard:staff-detail", args=[other.pk]), edit_payload(other, role="student")
    )
    other.refresh_from_db()
    assert not other.is_staff


def test_super_admin_promotes_a_student(client, boss, user):
    client_for(client, boss).post(
        reverse("dashboard:staff-detail", args=[user.pk]),
        edit_payload(user, role="admin", sections=["grading"]),
    )
    user.refresh_from_db()
    assert user.is_staff and user.staff_access.sections == ["grading"]
    assert StaffAuditEvent.objects.filter(target=user, action=StaffAuditAction.ROLE).exists()


def test_nobody_deactivates_themselves(client, manager):
    client_for(client, manager).post(
        reverse("dashboard:staff-detail", args=[manager.pk]),
        edit_payload(manager, is_active=None),
    )
    manager.refresh_from_db()
    assert manager.is_active


def test_super_admin_cannot_drop_their_own_role(client, boss):
    make("second@example.com", role="super")
    client_for(client, boss).post(
        reverse("dashboard:staff-detail", args=[boss.pk]), edit_payload(boss, role="admin")
    )
    boss.refresh_from_db()
    assert boss.is_superuser


def test_last_super_admin_cannot_be_demoted_deactivated_or_deleted(boss):
    from apps.dashboard.permissions import Denied, check_change, check_delete

    # The acting account is a super admin in memory but no longer active in the
    # database (a stale session): boss is the last active super admin.
    stale = make("stale@example.com", role="super", active=False)
    stale.is_active = True
    with pytest.raises(Denied, match="last active super admin"):
        check_change(stale, boss, role="admin")
    with pytest.raises(Denied, match="last active super admin"):
        check_change(stale, boss, active=False)
    with pytest.raises(Denied, match="last active super admin"):
        check_delete(stale, boss)


def test_two_super_admins_cannot_demote_each_other_to_none(client, boss):
    second = make("second@example.com", role="super")
    response = client_for(client, boss).post(
        reverse("dashboard:staff-detail", args=[second.pk]), edit_payload(second, role="admin")
    )
    assert response.status_code == 302
    second.refresh_from_db()
    assert not second.is_superuser
    # second is an admin now and cannot touch boss, the last super admin.
    second.staff_access = StaffAccess.objects.get_or_create(user=second)[0]
    second.staff_access.sections = ["staff"]
    second.staff_access.save()
    response = client_for(client, second).post(
        reverse("dashboard:staff-detail", args=[boss.pk]), edit_payload(boss, role="admin")
    )
    assert response.status_code == 403
    boss.refresh_from_db()
    assert boss.is_superuser


def test_deactivating_signs_out_and_is_logged(client, boss):
    other = make("other@example.com", sections=["content"])
    client_for(client, boss).post(
        reverse("dashboard:staff-detail", args=[other.pk]), edit_payload(other, is_active=None)
    )
    other.refresh_from_db()
    assert not other.is_active
    assert StaffAuditEvent.objects.filter(
        target=other, action=StaffAuditAction.DEACTIVATED
    ).exists()


# --- passwords --------------------------------------------------------------------


def test_staff_sets_another_admins_password(client, manager):
    other = make("other@example.com", sections=["content"])
    response = client_for(client, manager).post(
        reverse("dashboard:staff-password", args=[other.pk]),
        {"new_password1": NEW_PW, "new_password2": NEW_PW},
    )
    assert response.status_code == 302
    other.refresh_from_db()
    assert other.check_password(NEW_PW)
    event = StaffAuditEvent.objects.get(target=other, action=StaffAuditAction.PASSWORD)
    assert NEW_PW not in event.detail


def test_admin_cannot_set_a_super_admins_password(client, manager, boss):
    response = client_for(client, manager).post(
        reverse("dashboard:staff-password", args=[boss.pk]),
        {"new_password1": NEW_PW, "new_password2": NEW_PW},
    )
    assert response.status_code == 403
    boss.refresh_from_db()
    assert boss.check_password(PW)


def test_set_password_runs_validators(client, boss):
    other = make("other@example.com", sections=["content"])
    response = client_for(client, boss).post(
        reverse("dashboard:staff-password", args=[other.pk]),
        {"new_password1": "123", "new_password2": "123"},
    )
    assert response.status_code == 400
    other.refresh_from_db()
    assert other.check_password(PW)


def test_own_password_needs_the_current_one(client, manager):
    c = client_for(client, manager)
    url = reverse("dashboard:account")
    wrong = {
        "form": "password",
        "old_password": "nope",
        "new_password1": NEW_PW,
        "new_password2": NEW_PW,
    }
    assert c.post(url, wrong).status_code == 400
    manager.refresh_from_db()
    assert manager.check_password(PW)
    right = {**wrong, "old_password": PW}
    assert c.post(url, right).status_code == 302
    manager.refresh_from_db()
    assert manager.check_password(NEW_PW)
    # Still signed in after changing it.
    assert c.get(reverse("dashboard:overview")).status_code == 200


def test_own_password_cannot_go_through_the_staff_form(client, boss):
    response = client_for(client, boss).post(
        reverse("dashboard:staff-password", args=[boss.pk]),
        {"new_password1": NEW_PW, "new_password2": NEW_PW},
    )
    assert response.status_code == 302 and response.url == reverse("dashboard:account")
    boss.refresh_from_db()
    assert boss.check_password(PW)


# --- deleting ---------------------------------------------------------------------


def test_only_super_admin_deletes_and_must_confirm(client, boss, manager):
    other = make("other@example.com", sections=["content"])
    assert (
        client_for(client, manager)
        .post(reverse("dashboard:staff-delete", args=[other.pk]), {"confirm": other.email})
        .status_code
        == 403
    )
    c = client_for(client, boss)
    url = reverse("dashboard:staff-delete", args=[other.pk])
    assert c.post(url, {"confirm": "wrong@example.com"}).status_code == 400
    assert User.objects.filter(pk=other.pk).exists()
    assert c.post(url, {"confirm": other.email}).status_code == 302
    assert not User.objects.filter(pk=other.pk).exists()
    assert StaffAuditEvent.objects.filter(
        target_email="other@example.com", action=StaffAuditAction.DELETED
    ).exists()


# --- migration and command ------------------------------------------------------------


def test_backfill_gives_existing_staff_every_section(db):
    from django.apps import apps as global_apps

    legacy = User.objects.create_user(email="legacy@example.com", password=PW, is_staff=True)
    owner = User.objects.create_user(
        email="owner@example.com", password=PW, is_staff=True, is_superuser=True
    )
    module = importlib.import_module("apps.accounts.migrations.0004_backfill_staff_access")
    module.forwards(global_apps, None)
    assert sorted(legacy.staff_access.sections) == sorted(ALL)
    assert not StaffAccess.objects.filter(user=owner).exists()


def test_make_super_admin_command(db, user):
    call_command("make_super_admin", user.email.upper())
    user.refresh_from_db()
    assert user.is_staff and user.is_superuser
    call_command("make_super_admin", user.email)  # idempotent
