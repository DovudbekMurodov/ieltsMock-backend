"""Analytics aggregates (apps/dashboard/insights.py) and the page around them."""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from itertools import count
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import StaffAccess
from apps.attempts.models import AttemptAnswer, AttemptStatus, TestAttempt
from apps.content.models import Question, Test
from apps.courses.models import Enrollment, EnrollmentStatus, Level, Unit, UnitProgress
from apps.dashboard import insights
from apps.tracking.models import TrackEntry
from apps.vocabulary.models import (
    FolderVisibility,
    UserWord,
    VocabularyCardResult,
    VocabularyMistake,
    VocabularySection,
    VocabularyWord,
    WordFolder,
)

User = get_user_model()
TODAY = date(2026, 12, 10)
seq = count(1)


def at(day, hour=10):
    return timezone.make_aware(datetime.combine(day, time(hour)))


def student(email=None, **extra):
    return User.objects.create_user(
        email=email or f"s{uuid4().hex[:10]}@example.com", password="pw-test-1234", **extra
    )


def attempt(user, test, day, *, finished=True, band="6.5", percent="70", overtime=0):
    started = at(day)
    return TestAttempt.objects.create(
        user=user,
        test=test,
        started_at=started,
        expires_at=started + timedelta(hours=1),
        status=AttemptStatus.SUBMITTED if finished else AttemptStatus.IN_PROGRESS,
        submitted_at=started + timedelta(minutes=50) if finished else None,
        band=Decimal(band) if finished else None,
        percent=Decimal(percent) if finished else None,
        overtime_seconds=overtime,
    )


def card(user, word, day, known):
    return VocabularyCardResult.objects.create(
        user=user,
        client_id=f"c{next(seq)}",
        section_word=word,
        known=known,
        day=day,
        answered_at=at(day),
    )


def track(user, day, skill="reading", band="7.0", correct=30, total=40):
    entry = TrackEntry.objects.create(
        user=user, skill=skill, date=day, band=Decimal(band), correct=correct, total=total
    )
    TrackEntry.objects.filter(pk=entry.pk).update(created_at=at(day))
    return entry


@pytest.fixture
def period(db):
    return insights.Period(TODAY - timedelta(days=29), TODAY, preset=30)


@pytest.fixture
def reading(seeded_content, db):
    return Test.objects.filter(skill="reading").order_by("pk").first()


@pytest.fixture
def listening(seeded_content, db):
    return Test.objects.filter(skill="listening").order_by("pk").first()


@pytest.fixture
def word(db):
    section = VocabularySection.objects.create(title="Travel")
    return VocabularyWord.objects.create(
        section=section, headword="Journey", pos="noun", definition="d", example="a **journey**"
    )


# --- period ------------------------------------------------------------------------


def test_parse_period_presets_and_custom_ranges():
    p = insights.parse_period({"days": "7"}, today=TODAY)
    assert (p.start, p.end, p.preset, p.days) == (TODAY - timedelta(days=6), TODAY, 7, 7)
    assert insights.parse_period({"days": "13"}, today=TODAY).preset == 30
    assert insights.parse_period({"days": "x"}, today=TODAY).preset == 30
    custom = insights.parse_period({"start": "2026-11-01", "end": "2026-11-10"}, today=TODAY)
    assert (custom.start, custom.end, custom.preset) == (
        date(2026, 11, 1),
        date(2026, 11, 10),
        None,
    )
    # End in the future is clamped; a huge range is capped at a year.
    future = insights.parse_period({"start": "2020-01-01", "end": "2030-01-01"}, today=TODAY)
    assert future.end == TODAY and future.days == insights.MAX_DAYS
    assert insights.parse_period({"start": "bad"}, today=TODAY).preset == 30


def test_current_streak():
    days = {TODAY, TODAY - timedelta(1), TODAY - timedelta(2), TODAY - timedelta(5)}
    assert insights.current_streak(days, TODAY) == 3
    # A streak that ended yesterday still counts; one that ended earlier doesn't.
    assert insights.current_streak({TODAY - timedelta(1)}, TODAY) == 1
    assert insights.current_streak({TODAY - timedelta(2)}, TODAY) == 0


# --- overview ------------------------------------------------------------------------


def test_overview_counts_activity_signups_attempts_cards_and_track(
    period, reading, listening, word
):
    a, b, c = student(), student(), student()
    staff = student(is_staff=True, is_superuser=True)
    attempt(a, reading, TODAY, band="6.0")
    attempt(a, listening, TODAY - timedelta(1), band="7.0", overtime=30)
    attempt(b, reading, TODAY - timedelta(3), finished=False)
    attempt(staff, reading, TODAY)  # staff never count
    card(c, word, TODAY - timedelta(10), known=False)
    card(c, word, TODAY - timedelta(10), known=True)
    track(b, TODAY - timedelta(20))
    attempt(a, reading, TODAY - timedelta(60))  # outside the period

    # Sign-ups: two by email inside the period, one by Telegram (no email).
    for user in (a, b):
        User.objects.filter(pk=user.pk).update(date_joined=at(TODAY - timedelta(2)))
    tg = User.objects.create(email=None, date_joined=at(TODAY - timedelta(1)))
    User.objects.filter(pk=c.pk).update(date_joined=at(TODAY - timedelta(100)))

    o = insights.overview(period, TODAY)
    assert o["active"] == 3
    assert o["dau"] == 1 and o["wau"] == 2 and o["mau"] == 3
    assert o["signups"] == {"total": 3, "telegram": 1, "email": 2}
    assert o["attempts"] == {"started": 3, "finished": 2, "overtime": 1, "completion": 67}
    assert {b["skill"]: b["avg"] for b in o["bands"]} == {
        "listening": Decimal("7.0"),
        "reading": Decimal("6.0"),
    }
    assert o["cards"] == {"total": 2, "known": 1, "students": 1, "known_pct": 50}
    assert o["track"] == {"total": 1, "students": 1}
    assert tg.pk not in {uid for _, uid in o["streaks"]}


def test_streak_leaders_need_two_days(period, reading):
    a, b = student(), student()
    for offset in range(4):
        attempt(a, reading, TODAY - timedelta(offset))
    attempt(b, reading, TODAY)
    o = insights.overview(period, TODAY)
    assert o["streaks"] == [(4, a.pk)]


def test_activity_series_is_dense_and_split_by_type(reading, word):
    s = student()
    p = insights.Period(TODAY - timedelta(2), TODAY)
    attempt(s, reading, TODAY)
    attempt(s, reading, TODAY)
    card(s, word, TODAY - timedelta(1), known=True)
    track(s, TODAY - timedelta(2))
    data = insights.activity_series(p)
    assert data["days"] == [TODAY - timedelta(2), TODAY - timedelta(1), TODAY]
    assert dict(data["series"]) == {
        "Tests": [0, 0, 2],
        "Vocabulary cards": [0, 1, 0],
        "Track entries": [1, 0, 0],
    }


# --- tests section --------------------------------------------------------------------


def test_tests_section_top_tests_completion_overtime_and_hardest(period, reading, listening):
    users = [student() for _ in range(6)]
    for i, user in enumerate(users):
        done = attempt(user, reading, TODAY, percent="60", overtime=10 if i == 0 else 0)
        question = Question.objects.filter(test=reading).order_by("number").first()
        AttemptAnswer.objects.create(
            attempt=done,
            question=question,
            question_number=question.number,
            question_type="tfng",
            is_correct=i == 0,  # 1 of 6 right
        )
    attempt(users[0], reading, TODAY, finished=False)
    attempt(users[0], listening, TODAY)

    t = insights.tests_section(period)
    first = t["top"][0]
    assert first["test_id"] == reading.pk
    assert (first["started"], first["finished"], first["completion"]) == (7, 6, 86)
    assert first["overtime_pct"] == 17 and round(first["avg"]) == 60
    hardest = t["hardest"][0]
    assert hardest["seen"] == 6 and round(hardest["accuracy"]) == 17


# --- vocabulary ------------------------------------------------------------------------


def test_vocabulary_section(period, word):
    a, b = student(), student()
    card(a, word, TODAY, known=False)
    card(b, word, TODAY, known=False)
    card(b, word, TODAY, known=True)
    folder = WordFolder.objects.create(owner=a, name="My words", visibility=FolderVisibility.PUBLIC)
    own = UserWord.objects.create(folder=folder, term="Ferry", translation="parom")
    VocabularyCardResult.objects.create(
        user=b, client_id="x1", user_word=own, known=False, day=TODAY, answered_at=at(TODAY)
    )
    WordFolder.objects.create(owner=b, name="Copy", copied_from=folder)
    VocabularyMistake.objects.create(user=a, section_word=word, misses=2, in_folder=True)
    VocabularyMistake.objects.create(user=b, user_word=own, misses=1, in_folder=False)

    v = insights.vocabulary_section(period)
    assert v["missed"][0] == {"word": "journey", "misses": 2, "students": 2}
    assert {"word": "ferry", "misses": 1, "students": 1} in v["missed"]
    assert v["mistakes"] == {"students": 1, "words": 1}
    assert v["sets"] == [{"title": "Travel", "cards": 3, "students": 2}]
    public = next(f for f in v["folders"] if f["name"] == "My words")
    assert public["copy_count"] == 1 and public["practised"] == 1


# --- track ---------------------------------------------------------------------------------


def test_track_section_compares_self_reported_with_real(period, reading):
    a, b = student(), student()
    track(a, TODAY, band="7.5", correct=32, total=40)
    track(b, TODAY, skill="writing", band="6.0", correct=None, total=None)
    attempt(a, reading, TODAY, band="6.5", percent="65")
    attempt(b, reading, TODAY, band="8.0")  # b tracked writing, not reading: ignored

    rows = {r["skill"]: r for r in insights.track_section(period)}
    r = rows["Reading"]
    assert (r["self_band"], r["real_band"], r["real_attempts"]) == (7.5, 6.5, 1)
    assert (r["self_accuracy"], r["real_accuracy"]) == (80, 65)
    w = rows["Writing"]
    assert w["self_band"] == 6.0 and w["has_real"] is False and w["self_accuracy"] is None


# --- students --------------------------------------------------------------------------------


def test_students_section_distribution_exam_and_inactive(reading):
    today = timezone.localdate()
    long_ago = timezone.now() - timedelta(days=40)
    baseline = insights.students_section(today)
    before = dict(next(d for d in baseline["distributions"] if d["label"] == "Target band")["data"])
    lapsed = student(target_band=Decimal("7.0"), exam_date=today + timedelta(days=10))
    never = student(target_band=Decimal("7.0"))
    fresh = student()  # joined today: not listed yet
    active = student()
    User.objects.filter(pk__in=[lapsed.pk, never.pk, active.pk]).update(date_joined=long_ago)
    attempt(lapsed, reading, today - timedelta(days=12))
    attempt(active, reading, today)

    s = insights.students_section(today)
    target = dict(next(d for d in s["distributions"] if d["label"] == "Target band")["data"])
    assert target[Decimal("7.0")] == before.get(Decimal("7.0"), 0) + 2
    assert target["Not set"] == before.get("Not set", 0) + 2
    # Fields from the coming onboarding rework are skipped until they exist.
    labels = {d["label"] for d in s["distributions"]}
    assert ("Age group" in labels) == insights._has_field(User, "age")
    assert s["exam_soon"] == baseline["exam_soon"] + 1
    ids = [p["pk"] for p in s["inactive"]]
    # Recently lapsed come first, never-active after them.
    assert ids.index(lapsed.pk) < ids.index(never.pk)
    assert next(p for p in s["inactive"] if p["pk"] == never.pk)["last"] is None
    assert fresh.pk not in [p["pk"] for p in s["inactive"]]


# --- EnglishUp ----------------------------------------------------------------------------------


def test_course_section_counts_and_unit_funnel(db):
    level = Level.objects.get(code="A2")
    u1 = Unit.objects.create(level=level, order=1, topic="Family")
    u2 = Unit.objects.create(level=level, order=2, topic="School")
    a, b = student(), student()
    Enrollment.objects.create(user=a, level=level, last_seen=timezone.now())
    Enrollment.objects.create(user=b, level=level, status=EnrollmentStatus.BLOCKED)
    UnitProgress.objects.create(user=a, unit=u1, done_at=timezone.now())
    UnitProgress.objects.create(user=b, unit=u1)
    UnitProgress.objects.create(user=a, unit=u2)

    c = insights.course_section()
    assert (c["enrolled"], c["active"], c["blocked"]) == (2, 1, 1)
    a2 = next(lv for lv in c["levels"] if lv["code"] == "A2")
    assert a2["enrolled"] == 2
    assert [(u["order"], u["done"], u["in_progress"]) for u in a2["units"]] == [
        (1, 1, 1),
        (2, 0, 1),
    ]


@pytest.fixture
def staff_client(client, db):
    client.force_login(student(is_staff=True, is_superuser=True))
    return client


# --- page ----------------------------------------------------------------------------------------


def admin_client(client, sections):
    user = student(is_staff=True)
    StaffAccess.objects.create(user=user, sections=sections)
    client.force_login(user)
    return client


def test_page_hides_course_without_the_course_section(seeded_content, client, db):
    cache.clear()
    html = admin_client(client, ["analytics"]).get(reverse("dashboard:analytics")).content.decode()
    assert "Most attempted" in html and "Course panel" not in html


def test_page_shows_course_with_the_section(seeded_content, client, db):
    cache.clear()
    c = admin_client(client, ["analytics", "course"])
    assert "Course panel" in c.get(reverse("dashboard:analytics")).content.decode()


def test_page_needs_the_analytics_section(seeded_content, client, db):
    c = admin_client(client, ["content"])
    assert c.get(reverse("dashboard:analytics")).status_code == 403


def test_inactive_links_only_with_students_section(seeded_content, client, db):
    cache.clear()
    lapsed = student()
    User.objects.filter(pk=lapsed.pk).update(date_joined=timezone.now() - timedelta(days=30))
    html = admin_client(client, ["analytics"]).get(reverse("dashboard:analytics")).content.decode()
    assert lapsed.email in html
    assert reverse("dashboard:user-detail", args=[lapsed.pk]) not in html


def test_custom_range_renders(seeded_content, staff_client):
    response = staff_client.get(
        reverse("dashboard:analytics"), {"start": "2026-11-01", "end": "2026-11-15"}
    )
    assert response.status_code == 200
    assert "1 Nov 2026" in response.content.decode()


def _make_activity(n, reading, word):
    for _ in range(n):
        s = student()
        attempt(s, reading, timezone.localdate())
        card(s, word, timezone.localdate(), known=False)
        track(s, timezone.localdate())


def test_query_count_is_flat_and_cached(
    seeded_content, staff_client, reading, word, django_assert_max_num_queries
):
    cache.clear()
    _make_activity(2, reading, word)
    with django_assert_max_num_queries(40):
        staff_client.get(reverse("dashboard:analytics"))
    cache.clear()
    _make_activity(15, reading, word)
    with django_assert_max_num_queries(40):
        staff_client.get(reverse("dashboard:analytics"))
    # Warm cache: only auth, sidebar counts and streak names.
    with django_assert_max_num_queries(10):
        staff_client.get(reverse("dashboard:analytics"))
