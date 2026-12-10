from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.vocabulary.models import (
    FolderVisibility,
    UserWord,
    VocabularyCardResult,
    VocabularyMistake,
    VocabularySection,
    VocabularyWord,
    WordFolder,
)
from apps.vocabulary.publishing import publish_section

pytestmark = pytest.mark.django_db

RESULTS = "api:vocab-card-results"
STATS = "api:vocab-stats"
MISTAKES = "api:vocab-mistakes"
LEARNED = "api:vocab-mistake-learned"


def auth(client, email="student@example.com", password="pw-test-1234"):
    body = client.post(
        reverse("api:auth:login"),
        {"email": email, "password": password},
        content_type="application/json",
    ).json()
    return {"HTTP_AUTHORIZATION": f"Bearer {body['access']}"}


@pytest.fixture
def other_user(db):
    return get_user_model().objects.create_user(
        email="other@example.com", password="pw-test-1234", first_name="Aziza"
    )


@pytest.fixture
def headers(client, user):
    return auth(client)


def make_folder(owner, name="Travel", visibility=FolderVisibility.PRIVATE, words=2, **extra):
    folder = WordFolder.objects.create(owner=owner, name=name, visibility=visibility, **extra)
    for i in range(words):
        UserWord.objects.create(folder=folder, term=f"word{i}", translation=f"so'z{i}", order=i + 1)
    return folder


def make_section(slug="card-results-practice", title="Everyday & Speaking", words=3, publish=True):
    section = VocabularySection.objects.create(slug=slug, title=title)
    for i in range(words):
        VocabularyWord.objects.create(
            section=section,
            headword=f"head{i}",
            pos="noun",
            definition=f"meaning {i}",
            example=f"A **head{i}** in use.",
            order=i + 1,
        )
    if publish:
        publish_section(section)
    return section


def post(client, url, data, headers):
    return client.post(url, data, content_type="application/json", **headers)


def today():
    return timezone.localdate()


_counter = iter(range(1, 1_000_000))


def result(word, known=False, day=None, id=None, at=None):
    kind = "folder" if isinstance(word, UserWord) else "section"
    item = {
        "id": id or f"r-{next(_counter)}",
        "word": {"kind": kind, "id": word.id},
        "known": known,
        "day": (day or today()).isoformat(),
    }
    if at is not None:
        item["at"] = at
    return item


def send(client, headers, *items):
    return post(client, reverse(RESULTS), {"results": list(items)}, headers)


# --- auth and shape ----------------------------------------------------------------


def test_every_endpoint_requires_an_account(client):
    assert post(client, reverse(RESULTS), {"results": []}, {}).status_code == 401
    assert client.get(reverse(STATS)).status_code == 401
    assert client.get(reverse(MISTAKES)).status_code == 401
    assert (
        post(client, reverse(LEARNED), {"word": {"kind": "folder", "id": 1}}, {}).status_code == 401
    )


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"results": []},
        {"results": "nope"},
        {"results": [{"word": {"kind": "folder", "id": 1}, "known": True, "day": "2026-12-10"}]},
        {"results": [{"id": "a", "known": True, "day": "2026-12-10"}]},
        {
            "results": [
                {"id": "a", "word": {"kind": "deck", "id": 1}, "known": True, "day": "2026-12-10"}
            ]
        },
        {
            "results": [
                {
                    "id": "a",
                    "word": {"kind": "folder", "id": "x"},
                    "known": True,
                    "day": "2026-12-10",
                }
            ]
        },
        {
            "results": [
                {
                    "id": "a",
                    "word": {"kind": "folder", "id": 1},
                    "known": "maybe",
                    "day": "2026-12-10",
                }
            ]
        },
        {
            "results": [
                {"id": "a", "word": {"kind": "folder", "id": 1}, "known": 1, "day": "2026-12-10"}
            ]
        },
        {
            "results": [
                {"id": "a", "word": {"kind": "folder", "id": 1}, "known": True, "day": "10/12/2026"}
            ]
        },
        {"results": [{"id": "a", "word": {"kind": "folder", "id": 1}, "known": True}]},
        {
            "results": [
                {
                    "id": "x" * 65,
                    "word": {"kind": "folder", "id": 1},
                    "known": True,
                    "day": "2026-12-10",
                }
            ]
        },
        {
            "results": [
                {
                    "id": "a",
                    "word": {"kind": "folder", "id": 1},
                    "known": True,
                    "day": "2026-12-10",
                    "at": "soon",
                }
            ]
        },
    ],
)
def test_a_bad_shape_is_a_400(client, headers, body):
    assert post(client, reverse(RESULTS), body, headers).status_code == 400
    assert not VocabularyCardResult.objects.exists()


def test_a_batch_holds_at_most_500_results(client, user, headers):
    word = make_folder(user, words=1).words.get()
    too_many = [result(word, known=True) for _ in range(501)]
    assert send(client, headers, *too_many).status_code == 400
    assert not VocabularyCardResult.objects.exists()

    response = send(client, headers, *too_many[:500])
    assert response.status_code == 200
    assert response.json() == {"accepted": 500, "duplicates": 0, "skipped": 0}


def test_a_full_batch_runs_a_bounded_number_of_queries(client, user, headers):
    folder_words = list(make_folder(user, words=50).words.all())
    section_words = list(make_section(words=50).words.all())
    items = [result(w) for w in folder_words + section_words] * 5
    items = [{**item, "id": f"q-{i}"} for i, item in enumerate(items)]

    with CaptureQueriesContext(connection) as queries:
        response = send(client, headers, *items)

    assert response.json()["accepted"] == 500
    assert len(queries) <= 12  # constant, whatever the batch size
    assert VocabularyMistake.objects.filter(user=user, in_folder=True).count() == 100


def test_optional_at_is_stored_and_defaults_to_now(client, user, headers):
    word = make_folder(user, words=1).words.get()
    send(client, headers, result(word, id="with-at", at="2026-01-02T03:04:05Z"))
    send(client, headers, result(word, id="without-at"))

    with_at = VocabularyCardResult.objects.get(client_id="with-at")
    without_at = VocabularyCardResult.objects.get(client_id="without-at")
    assert with_at.answered_at.isoformat() == "2026-01-02T03:04:05+00:00"
    assert abs(timezone.now() - without_at.answered_at) < timedelta(minutes=1)


# --- idempotency -------------------------------------------------------------------


def test_the_same_id_twice_is_one_row_and_one_miss(client, user, headers):
    word = make_folder(user, words=1).words.get()
    item = result(word, id="c0ffee")

    first = send(client, headers, item)
    second = send(client, headers, item)

    assert first.json() == {"accepted": 1, "duplicates": 0, "skipped": 0}
    assert second.json() == {"accepted": 0, "duplicates": 1, "skipped": 0}
    assert VocabularyCardResult.objects.filter(user=user).count() == 1
    mistake = VocabularyMistake.objects.get(user=user, user_word=word)
    assert mistake.misses == 1
    assert mistake.in_folder is False


def test_a_repeat_inside_one_batch_is_a_duplicate(client, user, headers):
    word = make_folder(user, words=1).words.get()
    item = result(word, id="twice")

    assert send(client, headers, item, item).json() == {
        "accepted": 1,
        "duplicates": 1,
        "skipped": 0,
    }
    assert VocabularyMistake.objects.get(user=user, user_word=word).misses == 1


def test_client_ids_are_per_user(client, user, other_user, headers):
    mine = make_folder(user, words=1).words.get()
    theirs = make_folder(other_user, words=1).words.get()
    send(client, auth(client, "other@example.com"), result(theirs, id="shared"))

    assert send(client, headers, result(mine, id="shared")).json()["accepted"] == 1
    assert VocabularyCardResult.objects.filter(client_id="shared").count() == 2


# --- which words count -------------------------------------------------------------


def test_words_the_user_may_not_see_are_skipped(client, user, other_user, headers):
    private = make_folder(other_user, words=1).words.get()
    hidden = make_folder(
        other_user, visibility=FolderVisibility.PUBLIC, is_hidden=True, words=1
    ).words.get()
    draft = make_section(
        slug="card-results-draft", title="Draft", words=1, publish=False
    ).words.get()
    gone = make_folder(user, words=1).words.get()
    gone_id = gone.id
    gone.delete()

    response = send(
        client,
        headers,
        result(private),
        result(hidden),
        result(draft),
        {
            "id": "gone",
            "word": {"kind": "folder", "id": gone_id},
            "known": False,
            "day": today().isoformat(),
        },
        {
            "id": "nope",
            "word": {"kind": "section", "id": 999_999},
            "known": False,
            "day": today().isoformat(),
        },
    )

    assert response.json() == {"accepted": 0, "duplicates": 0, "skipped": 5}
    assert not VocabularyCardResult.objects.exists()
    assert not VocabularyMistake.objects.exists()


def test_words_in_another_users_public_folder_are_allowed(client, user, other_user, headers):
    word = make_folder(other_user, visibility=FolderVisibility.PUBLIC, words=1).words.get()
    section_word = make_section(words=1).words.get()

    response = send(client, headers, result(word), result(section_word, known=True))

    assert response.json() == {"accepted": 2, "duplicates": 0, "skipped": 0}
    assert VocabularyCardResult.objects.filter(user=user).count() == 2


def test_the_day_must_be_within_the_accepted_range(client, user, headers):
    word = make_folder(user, words=1).words.get()
    now = today()

    response = send(
        client,
        headers,
        result(word, known=True, day=now - timedelta(days=400)),
        result(word, known=True, day=now + timedelta(days=2)),
        result(word, known=True, day=now - timedelta(days=401)),
        result(word, day=now + timedelta(days=3)),
    )

    assert response.json() == {"accepted": 2, "duplicates": 0, "skipped": 2}
    assert not VocabularyMistake.objects.exists()


# --- the mistakes folder -----------------------------------------------------------


def test_a_word_enters_the_mistakes_folder_on_its_second_miss(client, user, headers):
    word = make_folder(user, words=1).words.get()

    send(client, headers, result(word))
    assert client.get(reverse(MISTAKES), **headers).json()["wordCount"] == 0

    send(client, headers, result(word, known=True))
    mistake = VocabularyMistake.objects.get(user=user, user_word=word)
    assert mistake.misses == 1  # a known result never resets the count

    send(client, headers, result(word))
    mistake.refresh_from_db()
    assert mistake.misses == 2
    assert mistake.in_folder is True
    assert mistake.added_at is not None
    assert client.get(reverse(MISTAKES), **headers).json()["wordCount"] == 1


def test_two_misses_in_one_batch_are_enough(client, user, headers):
    word = make_section(words=1).words.get()
    send(client, headers, result(word), result(word))
    assert VocabularyMistake.objects.get(user=user, section_word=word).in_folder is True


def test_further_misses_keep_counting_but_keep_the_added_date(client, user, headers):
    word = make_folder(user, words=1).words.get()
    send(client, headers, result(word), result(word))
    added_at = VocabularyMistake.objects.get(user=user, user_word=word).added_at

    send(client, headers, result(word))
    mistake = VocabularyMistake.objects.get(user=user, user_word=word)
    assert mistake.misses == 3
    assert mistake.added_at == added_at


def test_learned_removes_the_word_and_resets_the_count(client, user, headers):
    word = make_folder(user, words=1).words.get()
    ref = {"word": {"kind": "folder", "id": word.id}}
    send(client, headers, result(word), result(word), result(word))

    response = post(client, reverse(LEARNED), ref, headers)
    assert response.status_code == 200
    assert response.json() == {"removed": True}
    assert client.get(reverse(MISTAKES), **headers).json()["words"] == []
    mistake = VocabularyMistake.objects.get(user=user, user_word=word)
    assert (mistake.misses, mistake.in_folder, mistake.added_at) == (0, False, None)

    # Idempotent.
    assert post(client, reverse(LEARNED), ref, headers).json() == {"removed": False}

    # It takes two fresh misses to come back.
    send(client, headers, result(word))
    assert client.get(reverse(MISTAKES), **headers).json()["wordCount"] == 0
    send(client, headers, result(word))
    assert client.get(reverse(MISTAKES), **headers).json()["wordCount"] == 1


def test_learned_on_a_word_never_missed_is_a_no_op(client, user, headers):
    response = post(client, reverse(LEARNED), {"word": {"kind": "section", "id": 12345}}, headers)
    assert response.status_code == 200
    assert response.json() == {"removed": False}


def test_learned_only_touches_my_own_count(client, user, other_user, headers):
    word = make_folder(other_user, visibility=FolderVisibility.PUBLIC, words=1).words.get()
    send(client, auth(client, "other@example.com"), result(word), result(word))

    ref = {"word": {"kind": "folder", "id": word.id}}
    assert post(client, reverse(LEARNED), ref, headers).json() == {"removed": False}
    assert VocabularyMistake.objects.get(user=other_user).in_folder is True


@pytest.mark.parametrize(
    "body",
    [{}, {"word": {"kind": "folder"}}, {"word": {"kind": "deck", "id": 1}}, {"word": 12}],
)
def test_learned_rejects_a_bad_shape(client, headers, body):
    assert post(client, reverse(LEARNED), body, headers).status_code == 400


def test_mistakes_payload_for_both_kinds_newest_first(client, user, headers):
    folder = make_folder(user, name="Band 7 verbs", words=0)
    folder_word = UserWord.objects.create(
        folder=folder,
        term="exacerbate",
        translation="yomonlashtirmoq",
        pos="verb",
    )
    section = make_section(words=1)
    section_word = section.words.get()

    send(client, headers, result(folder_word), result(folder_word))
    send(client, headers, result(section_word), result(section_word))
    VocabularyMistake.objects.filter(user_word=folder_word).update(
        added_at=timezone.now() - timedelta(hours=1)
    )

    body = client.get(reverse(MISTAKES), **headers).json()
    assert body["id"] == "mistakes"
    assert body["name"] == "Xato so'zlar"
    assert body["wordCount"] == 2
    first, second = body["words"]
    assert first == {
        "id": f"section:{section_word.id}",
        "word": {"kind": "section", "id": section_word.id},
        "term": "head0",
        "translation": "",
        "definition": "meaning 0",
        "example": "A **head0** in use.",
        "pos": "noun",
        "misses": 2,
        "addedAt": first["addedAt"],
        "source": {"kind": "section", "id": "card-results-practice", "name": "Everyday & Speaking"},
    }
    assert first["addedAt"]
    assert second == {
        "id": f"folder:{folder_word.id}",
        "word": {"kind": "folder", "id": folder_word.id},
        "term": "exacerbate",
        "translation": "yomonlashtirmoq",
        "definition": "",
        "example": "",
        "pos": "verb",
        "misses": 2,
        "addedAt": second["addedAt"],
        "source": {"kind": "folder", "id": folder.id, "name": "Band 7 verbs"},
    }


def test_mistakes_drop_out_when_their_source_goes(client, user, other_user, headers):
    folder = make_folder(user, words=1)
    shared = make_folder(other_user, visibility=FolderVisibility.PUBLIC, words=1)
    word, shared_word = folder.words.get(), shared.words.get()
    send(client, headers, result(word), result(word), result(shared_word), result(shared_word))
    assert client.get(reverse(MISTAKES), **headers).json()["wordCount"] == 2

    folder.delete()
    shared.visibility = FolderVisibility.PRIVATE
    shared.save()

    body = client.get(reverse(MISTAKES), **headers).json()
    assert body == {"id": "mistakes", "name": "Xato so'zlar", "wordCount": 0, "words": []}


def test_mistakes_are_per_user(client, user, other_user, headers):
    word = make_folder(other_user, visibility=FolderVisibility.PUBLIC, words=1).words.get()
    send(client, auth(client, "other@example.com"), result(word), result(word))
    assert client.get(reverse(MISTAKES), **headers).json()["wordCount"] == 0


# --- stats -------------------------------------------------------------------------


def test_stats_for_a_new_user_are_empty(client, headers):
    body = client.get(reverse(STATS), **headers).json()
    assert body == {
        "days": [],
        "totals": {
            "results": 0,
            "known": 0,
            "unknown": 0,
            "wordsPractised": 0,
            "wordsKnown": 0,
            "mistakes": 0,
        },
        "lessons": [],
    }


def test_stats_days_are_ascending_and_windowed(client, user, headers):
    word = make_folder(user, words=1).words.get()
    now = today()
    send(
        client,
        headers,
        result(word, known=True, day=now),
        result(word, known=False, day=now),
        result(word, known=True, day=now - timedelta(days=1)),
        result(word, known=True, day=now - timedelta(days=10)),
        result(word, known=True, day=now - timedelta(days=380)),
    )

    days = client.get(reverse(STATS), **headers).json()["days"]
    assert days == [
        {"date": (now - timedelta(days=10)).isoformat(), "total": 1, "known": 1},
        {"date": (now - timedelta(days=1)).isoformat(), "total": 1, "known": 1},
        {"date": now.isoformat(), "total": 2, "known": 1},
    ]

    short = client.get(reverse(STATS), {"days": 2}, **headers).json()["days"]
    assert [d["date"] for d in short] == [(now - timedelta(days=1)).isoformat(), now.isoformat()]

    widest = client.get(reverse(STATS), {"days": 9999}, **headers).json()["days"]
    assert len(widest) == 4  # capped at 400 days, which reaches the 380-day-old result

    assert client.get(reverse(STATS), {"days": "lots"}, **headers).status_code == 400


def test_stats_totals_use_each_words_latest_result(client, user, headers):
    words = list(make_folder(user, words=3).words.all())
    a, b, c = words
    earlier, later = "2026-01-01T10:00:00Z", "2026-01-01T11:00:00Z"
    send(
        client,
        headers,
        # a: missed, then known -> known
        result(a, known=False, at=earlier),
        result(a, known=True, at=later),
        # b: known, then missed -> not known
        result(b, known=True, at=earlier),
        result(b, known=False, at=later),
        # c: missed twice -> not known, and in the mistakes folder
        result(c, known=False, at=earlier),
        result(c, known=False, at=later),
    )

    totals = client.get(reverse(STATS), **headers).json()["totals"]
    assert totals == {
        "results": 6,
        "known": 2,
        "unknown": 4,
        "wordsPractised": 3,
        "wordsKnown": 1,
        "mistakes": 1,
    }


def test_stats_lessons_per_folder_and_section_sorted_by_name(client, user, other_user, headers):
    mine = make_folder(user, name="Band 7 verbs", words=3)
    theirs = make_folder(other_user, name="airport", visibility=FolderVisibility.PUBLIC, words=2)
    section = make_section(words=4)
    make_folder(user, name="Untouched", words=5)

    m1, m2, _ = mine.words.all()
    t1, _ = theirs.words.all()
    s1, s2, s3, _ = section.words.all()
    send(
        client,
        headers,
        result(m1, known=True),
        result(m2, known=False),
        result(t1, known=True),
        result(s1, known=True),
        result(s2, known=True),
        result(s3, known=False),
    )

    lessons = client.get(reverse(STATS), **headers).json()["lessons"]
    assert lessons == [
        {
            "kind": "folder",
            "id": theirs.id,
            "name": "airport",
            "wordCount": 2,
            "practised": 1,
            "known": 1,
        },
        {
            "kind": "folder",
            "id": mine.id,
            "name": "Band 7 verbs",
            "wordCount": 3,
            "practised": 2,
            "known": 1,
        },
        {
            "kind": "section",
            "id": "card-results-practice",
            "name": "Everyday & Speaking",
            "wordCount": 4,
            "practised": 3,
            "known": 2,
        },
    ]


def test_stats_hide_lessons_the_user_can_no_longer_see(client, user, other_user, headers):
    theirs = make_folder(other_user, name="Shared", visibility=FolderVisibility.PUBLIC, words=1)
    send(client, headers, result(theirs.words.get(), known=True))
    theirs.visibility = FolderVisibility.PRIVATE
    theirs.save()

    body = client.get(reverse(STATS), **headers).json()
    assert body["lessons"] == []
    assert body["totals"]["results"] == 1


def test_history_survives_a_deleted_folder(client, user, headers):
    folder = make_folder(user, words=2)
    w1, w2 = folder.words.all()
    send(client, headers, result(w1, known=True), result(w2), result(w2))
    assert client.get(reverse(STATS), **headers).json()["totals"]["mistakes"] == 1

    folder.delete()

    assert VocabularyCardResult.objects.filter(user=user, user_word__isnull=True).count() == 3
    assert not VocabularyMistake.objects.exists()
    body = client.get(reverse(STATS), **headers).json()
    assert body["days"] == [{"date": today().isoformat(), "total": 3, "known": 1}]
    assert body["totals"] == {
        "results": 3,
        "known": 1,
        "unknown": 2,
        "wordsPractised": 0,
        "wordsKnown": 0,
        "mistakes": 0,
    }
    assert body["lessons"] == []


def test_history_survives_a_deleted_section_word(client, user, headers):
    word = make_section(words=1).words.get()
    day = today() - timedelta(days=9)
    send(client, headers, result(word, known=True, day=day))
    VocabularyWord.objects.filter(pk=word.pk).delete()

    days = client.get(reverse(STATS), **headers).json()["days"]
    assert days == [{"date": day.isoformat(), "total": 1, "known": 1}]
