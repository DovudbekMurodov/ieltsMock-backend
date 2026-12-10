"""Query budgets and cache invalidation for the big public content lists.

These lists (about a thousand writing tasks, a hundred speaking topics) are
what the home page loads, so their cost is fixed here: a cold request is a
constant number of queries whatever the row count, and a warm one touches only
the fingerprint aggregates.
"""

import pytest
from django.urls import reverse

from apps.common.models import PublishStatus
from apps.content.models import Test
from apps.speaking.models import SpeakingItem, SpeakingTopic
from apps.writing.models import WritingTask

pytestmark = pytest.mark.django_db

FINGERPRINT_QUERIES = 3  # published rows, all rows, packs


def _clone_speaking_topics(n):
    source = SpeakingTopic.objects.filter(status=PublishStatus.PUBLISHED).first()
    items = list(source.items.all())
    for i in range(n):
        topic = SpeakingTopic.objects.create(
            slug=f"perf-topic-{i}", title=f"Perf {i}", status=PublishStatus.PUBLISHED
        )
        SpeakingItem.objects.bulk_create(
            SpeakingItem(topic=topic, part=it.part, kind=it.kind, order=it.order, text=it.text)
            for it in items
        )


def test_speaking_list_query_count_does_not_grow_with_topics(
    seeded_content, client, django_assert_num_queries
):
    _clone_speaking_topics(10)
    # fingerprint + topics (pack and cue card joined) + one prefetch for items.
    with django_assert_num_queries(FINGERPRINT_QUERIES + 2):
        payload = client.get(reverse("api:speaking-list")).json()
    assert payload["count"] >= 10


def test_speaking_list_keeps_item_order(seeded_content, client):
    payload = client.get(reverse("api:speaking-list")).json()
    detail = client.get(reverse("api:speaking-detail", args=["hometown"])).json()
    listed = next(t for t in payload["results"] if t["id"] == "hometown")
    assert listed == detail


def test_writing_list_query_budget(seeded_content, client, django_assert_num_queries):
    with django_assert_num_queries(FINGERPRINT_QUERIES + 1):
        client.get(reverse("api:writing-list"))


@pytest.mark.parametrize("name", ["api:writing-list", "api:speaking-list", "api:test-list"])
def test_warm_list_costs_only_the_fingerprint(
    seeded_content, client, django_assert_num_queries, name
):
    first = client.get(reverse(name)).json()
    with django_assert_num_queries(FINGERPRINT_QUERIES):
        second = client.get(reverse(name)).json()
    assert first == second


def test_editing_a_task_shows_up_on_the_next_request(seeded_content, client):
    url = reverse("api:writing-list")
    client.get(url)

    task = WritingTask.objects.filter(status=PublishStatus.PUBLISHED).first()
    task.prompt = "Edited prompt for the cache test."
    task.save()

    results = client.get(url).json()["results"]
    assert next(t for t in results if t["id"] == task.slug)["prompt"] == task.prompt


def test_unpublishing_with_queryset_update_still_invalidates(seeded_content, client):
    # The dashboard unpublishes with .update(), which skips auto_now; the
    # published-row count in the fingerprint catches it.
    url = reverse("api:test-list")
    before = client.get(url).json()["count"]

    test = Test.objects.filter(status=PublishStatus.PUBLISHED).first()
    Test.objects.filter(pk=test.pk).update(status=PublishStatus.DRAFT)

    assert client.get(url).json()["count"] == before - 1


def test_skill_filter_is_cached_separately(seeded_content, client):
    reading = client.get(reverse("api:test-list") + "?skill=reading").json()
    listening = client.get(reverse("api:test-list") + "?skill=listening").json()
    assert {t["skill"] for t in reading["results"]} == {"reading"}
    assert {t["skill"] for t in listening["results"]} == {"listening"}


def test_question_count_comes_from_the_payload(seeded_content, client):
    results = client.get(reverse("api:test-list")).json()["results"]
    for row in results:
        test = Test.objects.get(slug=row["id"])
        assert row["questionCount"] == test.published_payload.get("questionCount", 0)
