"""Staff activity log (apps/dashboard/audit.py, log_views.py)."""

from contextlib import contextmanager
from decimal import Decimal
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.test import RequestFactory
from django.urls import ResolverMatch, reverse

from apps.accounts.models import (
    AppendOnly,
    StaffAccess,
    StaffAuditAction,
    StaffAuditEvent,
)
from apps.content.models import Pack, PackAccess, Question, Test
from apps.courses.models import Enrollment, Level, Unit
from apps.dashboard import audit
from apps.grading.models import BandScale
from apps.speaking.models import SpeakingTopic
from apps.vocabulary.models import VocabularySection, VocabularyWord
from apps.writing.models import WritingTask

User = get_user_model()
A = StaffAuditAction


def person(**extra):
    return User.objects.create_user(
        email=f"p{uuid4().hex[:8]}@example.com", password="pw-test-1234", **extra
    )


@pytest.fixture
def boss(db):
    return person(is_staff=True, is_superuser=True)


@pytest.fixture
def admin(db):
    user = person(is_staff=True)
    StaffAccess.objects.create(user=user, sections=["content", "students", "log"])
    return user


@pytest.fixture
def student(db):
    return person()


@contextmanager
def acting(user, dashboard=True):
    """What AuditMiddleware does for one request by ``user``."""
    request = RequestFactory().post(
        "/dashboard/x/", HTTP_USER_AGENT="pytest-agent", REMOTE_ADDR="10.1.2.3"
    )
    request.user = user
    request.resolver_match = ResolverMatch(
        lambda r: None, (), {}, namespaces=["dashboard"] if dashboard else ["api"]
    )
    with audit.request_scope(request):
        yield


def entries(**filters):
    return list(StaffAuditEvent.objects.filter(**filters).order_by("pk"))


def only(**filters):
    found = entries(**filters)
    assert len(found) == 1, [(e.action, e.object_label, e.changes) for e in found]
    return found[0]


# --- per section: create, update, delete --------------------------------------------------------


@pytest.mark.parametrize(
    "make, change, field",
    [
        (
            lambda: Test.objects.create(
                time_limit_minutes=60,
                skill="reading",
                slug=f"t-{uuid4().hex[:6]}",
                title="Audit test",
            ),
            {"title": "Renamed test"},
            "title",
        ),
        (
            lambda: WritingTask.objects.create(
                slug=f"w-{uuid4().hex[:6]}", task_number=2, prompt="Discuss.", type="opinion"
            ),
            {"prompt": "Discuss both views."},
            "prompt",
        ),
        (
            lambda: SpeakingTopic.objects.create(slug=f"s-{uuid4().hex[:6]}", title="Hometown"),
            {"title": "Your hometown"},
            "title",
        ),
        (
            lambda: VocabularySection.objects.create(slug=f"v-{uuid4().hex[:6]}", title="Travel"),
            {"title": "Travel & tourism"},
            "title",
        ),
        (
            lambda: Pack.objects.create(
                slug=f"f-{uuid4().hex[:6]}", skill="reading", title="Folder"
            ),
            {"title": "Folder 2"},
            "title",
        ),
        (
            lambda: Level.objects.create(code=f"X{uuid4().hex[:3]}", title="Test level", order=9),
            {"title": "Renamed level"},
            "title",
        ),
        (
            lambda: BandScale.objects.create(name="Scale", skill="reading", raw_total=40),
            {"name": "Scale v2"},
            "name",
        ),
    ],
    ids=["test", "writing", "speaking", "vocabulary", "folder", "course-level", "band-scale"],
)
def test_create_update_delete_each_make_one_entry(boss, make, change, field):
    with acting(boss):
        obj = make()
    created = only(action=A.CREATED, object_type=obj._meta.label, object_id=str(obj.pk))
    assert created.actor == boss and created.actor_super
    assert created.ip == "10.1.2.3" and created.user_agent == "pytest-agent"

    before = getattr(obj, field)
    with acting(boss):
        for name, value in change.items():
            setattr(obj, name, value)
        obj.save()
    updated = only(action=A.UPDATED, object_type=obj._meta.label, object_id=str(obj.pk))
    assert updated.changes["fields"] == {field: [before, change[field]]}

    pk = obj.pk
    with acting(boss):
        obj.delete()
    deleted = only(action=A.DELETED, object_type=obj._meta.label, object_id=str(pk))
    assert deleted.object_label


def test_question_edits_roll_up_into_one_test_entry(seeded_content, boss):
    test = Test.objects.filter(skill="reading").first()
    question = Question.objects.filter(test=test).first()
    with acting(boss):
        question.prompt = "A new prompt"
        question.save()
        question.answer_keys.first().delete()
    entry = only(object_type="content.Test", object_id=str(test.pk))
    assert entry.action == A.UPDATED
    assert any(key.endswith("· prompt") for key in entry.changes["fields"])
    assert entry.changes["children"]["Answer key"] == {"removed": 1}


def test_publish_and_unpublish_through_the_dashboard(seeded_content, client, boss):
    test = Test.objects.filter(skill="reading", status="published").first()
    client.force_login(boss)
    client.post(reverse("dashboard:test-unpublish", args=[test.pk]))
    entry = only(object_type="content.Test", object_id=str(test.pk))
    assert entry.action == A.UNPUBLISHED
    assert entry.changes["fields"]["status"] == ["published", "draft"]


def test_folder_access_and_visibility_are_permission_changes(boss, student):
    folder = Pack.objects.create(slug=f"f-{uuid4().hex[:6]}", skill="reading", title="Private")
    with acting(boss):
        folder.visibility = "private"
        folder.save()
    assert only(object_id=str(folder.pk)).action == A.PERMISSION
    with acting(boss):
        PackAccess.objects.create(pack=folder, user=student, granted_by=boss)
    entry = entries(object_id=str(folder.pk))[-1]
    assert entry.action == A.PERMISSION and entry.changes["children"] == {
        "Pack access": {"added": 1}
    }


def test_folder_access_add_view_logs_one_entry_with_count(client, boss):
    folder = Pack.objects.create(slug=f"f-{uuid4().hex[:6]}", skill="reading", title="Shared")
    a, b = person(), person()
    client.force_login(boss)
    client.post(
        reverse("dashboard:hx-folder-access-add", args=[folder.pk]),
        {"emails": f"{a.email} {b.email}"},
    )
    entry = only(object_id=str(folder.pk), action=A.PERMISSION)
    assert entry.count == 2 and a.email in entry.detail


def test_vocabulary_words_roll_up_into_the_set(boss):
    section = VocabularySection.objects.create(slug=f"v-{uuid4().hex[:6]}", title="Food")
    with acting(boss):
        VocabularyWord.objects.create(
            section=section, headword="Feast", pos="noun", definition="d", example="a **feast**"
        )
    entry = only(object_type="vocabulary.VocabularySection")
    assert entry.changes["children"] == {"Vocabulary word": {"added": 1}}


def test_course_unit_and_enrolment(boss, student):
    level = Level.objects.create(code=f"L{uuid4().hex[:3]}", title="Lvl", order=8)
    with acting(boss):
        unit = Unit.objects.create(level=level, order=1, topic="Family")
        Enrollment.objects.create(user=student, level=level, granted_by=boss)
    assert only(object_type="courses.Unit").object_id == str(unit.pk)
    enrol = only(object_type="accounts.User", object_id=str(student.pk))
    assert enrol.section == "students" and enrol.target == student
    assert enrol.changes["children"] == {"Enrollment": {"added": 1}}


def test_student_edit_and_block_and_password_reset(boss, student):
    with acting(boss):
        student.first_name = "Ali"
        student.save()
    assert only(object_id=str(student.pk)).changes["fields"] == {"first_name": ["", "Ali"]}
    with acting(boss):
        student.is_active = False
        student.save()
    assert entries(object_id=str(student.pk))[-1].action == A.DEACTIVATED
    with acting(boss):
        student.set_password("new-pw-123456")
        student.save()
    reset = entries(object_id=str(student.pk))[-1]
    assert reset.action == A.PASSWORD
    assert reset.changes["fields"]["password"] == ["•••", "changed"]


def test_staff_create_view_still_makes_exactly_one_entry(client, boss):
    client.force_login(boss)
    email = f"new{uuid4().hex[:6]}@example.com"
    client.post(
        reverse("dashboard:staff-create"),
        {
            "email": email,
            "first_name": "N",
            "last_name": "S",
            "role": "admin",
            "sections": ["content"],
            "password1": "Very-long-pass-9431",
            "password2": "Very-long-pass-9431",
        },
    )
    new = User.objects.get(email=email)
    entry = only(target=new)
    assert entry.action == A.CREATED and entry.section == "staff"
    assert "password" not in str(entry.changes).lower() or "•••" in str(entry.changes)


def test_bulk_collapses_into_one_entry_with_a_count(boss):
    folder = Pack.objects.create(slug=f"f-{uuid4().hex[:6]}", skill="vocabulary", title="Bulk")
    with acting(boss), audit.bulk(folder, detail="import words") as state:
        for i in range(25):
            VocabularySection.objects.create(slug=f"b{i}-{uuid4().hex[:4]}", title=f"S{i}")
    assert state["n"] == 25
    entry = only(action=A.BULK)
    assert entry.count == 25 and entry.object_id == str(folder.pk)
    assert StaffAuditEvent.objects.count() == 1


# --- what is never logged --------------------------------------------------------


def test_students_produce_nothing(student, seeded_content):
    test = Test.objects.first()
    with acting(student, dashboard=False):
        test.title = "student cannot really do this, but if they did"
        test.save()
        student.first_name = "Me"
        student.save()
    assert StaffAuditEvent.objects.count() == 0


def test_student_api_activity_produces_nothing(seeded_content, client, student):
    from rest_framework_simplejwt.tokens import RefreshToken

    token = str(RefreshToken.for_user(student).access_token)
    client.post(
        reverse("api:attempts:start"),
        {"testId": "twilight-zone"},
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )
    client.patch(
        reverse("api:auth:me"),
        {"firstName": "Stu"},
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )
    assert StaffAuditEvent.objects.count() == 0


def test_staff_using_the_app_for_themselves_is_not_admin_work(boss, student):
    level = Level.objects.create(code=f"M{uuid4().hex[:3]}", title="L", order=7)
    with acting(boss, dashboard=False):
        Enrollment.objects.create(user=boss, level=level)
        boss.first_name = "Me"
        boss.save()
    assert StaffAuditEvent.objects.count() == 0


def test_no_request_no_entry(boss):
    Test.objects.create(
        time_limit_minutes=60, skill="reading", slug=f"t-{uuid4().hex[:6]}", title="From a command"
    )
    assert StaffAuditEvent.objects.count() == 0


def test_a_failed_request_writes_nothing(boss):
    with pytest.raises(RuntimeError), acting(boss):
        Test.objects.create(
            time_limit_minutes=60, skill="reading", slug=f"t-{uuid4().hex[:6]}", title="Rolled back"
        )
        raise RuntimeError
    assert StaffAuditEvent.objects.count() == 0


# --- values --------------------------------------------------------


def test_secrets_are_masked_and_long_text_truncated(boss):
    assert audit.is_secret("password") and audit.is_secret("api_token")
    assert not audit.is_secret("title")
    long = "x" * 5000
    short = audit.clean(long)
    assert len(short) < 200 and "sha256" in short and "5000 chars" in short
    assert audit.clean({"a": 1}) == '{"a": 1}'
    assert audit.clean(Decimal("6.5")) == "6.5"


def test_created_user_entry_never_holds_the_hash(boss):
    with acting(boss):
        user = person()
    entry = only(object_id=str(user.pk))
    stored = str(entry.changes)
    assert user.password not in stored and "pbkdf2" not in stored


# --- sign-in ----------


def test_login_logout_and_failed_login(client, boss, student):
    client.post(reverse("dashboard:login"), {"email": boss.email, "password": "pw-test-1234"})
    assert only(action=A.LOGIN).actor == boss
    client.post(reverse("dashboard:logout"))
    assert only(action=A.LOGOUT).actor == boss
    client.post(reverse("dashboard:login"), {"email": boss.email, "password": "wrong"})
    failed = only(action=A.LOGIN_FAILED)
    assert failed.actor is None and failed.target == boss and failed.actor_super
    # Students' failed sign-ins are not staff activity.
    client.post(reverse("dashboard:login"), {"email": student.email, "password": "wrong"})
    assert StaffAuditEvent.objects.filter(action=A.LOGIN_FAILED).count() == 1


# --- append-only ----------


def test_entries_are_append_only(boss):
    event = StaffAuditEvent.objects.create(actor=boss, action=A.UPDATED, object_label="x")
    event.detail = "edited"
    with pytest.raises(AppendOnly):
        event.save()
    with pytest.raises(AppendOnly):
        event.delete()
    with pytest.raises(AppendOnly):
        StaffAuditEvent.objects.all().delete()
    with pytest.raises(AppendOnly):
        StaffAuditEvent.objects.update(detail="x")
    # Deleting the actor's account still works: the entry keeps the copied email.
    boss.delete()
    event = StaffAuditEvent.objects.get(pk=event.pk)
    assert event.actor is None


def test_log_page_has_no_write_methods(client, boss):
    client.force_login(boss)
    assert client.get(reverse("dashboard:activity-log")).status_code == 200
    assert client.post(reverse("dashboard:activity-log")).status_code in (200, 405)
    assert StaffAuditEvent.objects.exclude(action=A.LOGIN).count() == 0


# --- who sees what --------------------------------------------------------


def _seed_entries(boss, admin):
    with acting(boss):
        Test.objects.create(
            time_limit_minutes=60, skill="reading", slug=f"t-{uuid4().hex[:6]}", title="By the boss"
        )
    with acting(admin):
        Test.objects.create(
            time_limit_minutes=60,
            skill="reading",
            slug=f"t-{uuid4().hex[:6]}",
            title="By the admin",
        )


def test_super_sees_all_admin_with_log_sees_no_super_entries(client, boss, admin):
    _seed_entries(boss, admin)
    client.force_login(boss)
    html = client.get(reverse("dashboard:activity-log")).content.decode()
    assert "By the boss" in html and "By the admin" in html

    client.force_login(admin)
    html = client.get(reverse("dashboard:activity-log")).content.decode()
    assert "By the admin" in html and "By the boss" not in html


def test_admin_without_log_section_is_refused(client, boss):
    other = person(is_staff=True)
    StaffAccess.objects.create(user=other, sections=["content"])
    client.force_login(other)
    assert client.get(reverse("dashboard:activity-log")).status_code == 403


def test_filters(client, boss, admin):
    _seed_entries(boss, admin)
    client.force_login(boss)
    url = reverse("dashboard:activity-log")
    html = client.get(url, {"actor": admin.pk}).content.decode()
    assert "By the admin" in html and "By the boss" not in html
    html = client.get(url, {"q": "boss"}).content.decode()
    assert "By the boss" in html and "By the admin" not in html
    html = client.get(url, {"action": "deleted"}).content.decode()
    assert "No entries match" in html
    html = client.get(url, {"start": "2000-01-01", "end": "2000-01-02"}).content.decode()
    assert "No entries match" in html


def test_history_panel_on_the_test_page(seeded_content, client, boss):
    test = Test.objects.filter(skill="reading").first()
    with acting(boss):
        test.description = "Edited for the panel"
        test.save()
    client.force_login(boss)
    html = client.get(reverse("dashboard:test-edit", args=[test.pk])).content.decode()
    assert "Tarix" in html and "Edited for the panel" in html


def test_history_panel_hidden_without_log_section(seeded_content, client, db):
    editor = person(is_staff=True)
    StaffAccess.objects.create(user=editor, sections=["content"])
    client.force_login(editor)
    test = Test.objects.filter(skill="reading").first()
    html = client.get(reverse("dashboard:test-edit", args=[test.pk])).content.decode()
    assert "Tarix" not in html


def test_log_page_query_count_is_flat(client, boss, django_assert_max_num_queries):
    with acting(boss):
        for i in range(60):
            Test.objects.create(
                time_limit_minutes=60,
                skill="reading",
                slug=f"q{i}-{uuid4().hex[:4]}",
                title=f"T{i}",
            )
    client.force_login(boss)
    with django_assert_max_num_queries(15):
        client.get(reverse("dashboard:activity-log"))
