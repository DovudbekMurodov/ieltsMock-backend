"""AI band estimates for writing. The Claude API is always mocked here."""

import json
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

import anthropic
import httpx2
import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse

from apps.writing import ai_evaluation
from apps.writing.models import WritingAIEvaluation, WritingSubmission

pytestmark = pytest.mark.django_db
User = get_user_model()

TASK = "remote-work"
# A placeholder: only switches the feature on, never reaches a real API.
ON = override_settings(ANTHROPIC_API_KEY="test-key-not-real", WRITING_AI_DAILY_LIMIT=2)

GOOD_REPLY = {
    "task_achievement": 6.5,
    "coherence_cohesion": 6,
    "lexical_resource": 6.2,  # snapped to the nearest half band
    "grammatical_range": 5.5,
    "summary": "A competent answer with some slips.",
    "weak_points": ["Position is unclear.", "Few linking words."],
    "advice": ["State your view in the introduction.", "Vary sentence openings."],
}


def auth(client, email="student@example.com", password="pw-test-1234"):
    body = client.post(
        reverse("api:auth:login"),
        {"email": email, "password": password},
        content_type="application/json",
    ).json()
    return {"HTTP_AUTHORIZATION": f"Bearer {body['access']}"}


def fake_response(payload=GOOD_REPLY, stop_reason="end_turn"):
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text=text),
        ],
        usage=SimpleNamespace(input_tokens=900, output_tokens=700),
        _request_id="req_test",
    )


@pytest.fixture
def api():
    """Replaces the Anthropic client; ``api.create`` is the messages.create mock."""
    create = mock.Mock(return_value=fake_response())
    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    with mock.patch.object(ai_evaluation, "_client", return_value=client):
        yield SimpleNamespace(create=create)


def write(client, headers, words=255, submit=True):
    pk = client.post(
        reverse("api:writing-start"),
        {"taskId": TASK},
        content_type="application/json",
        **headers,
    ).json()["id"]
    client.patch(
        reverse("api:writing-save", args=[pk]),
        {"body": " ".join(["word"] * words)},
        content_type="application/json",
        **headers,
    )
    if submit:
        client.post(reverse("api:writing-submit", args=[pk]), **headers)
    return pk


def evaluate(client, pk, headers):
    return client.post(reverse("api:writing-evaluate", args=[pk]), **headers)


# --- switched off -------------------------------------------------------------


def test_without_a_key_the_feature_is_off(seeded_content, client, user, api):
    headers = auth(client)
    pk = write(client, headers)

    response = evaluate(client, pk, headers)

    assert response.status_code == 503
    assert response.json()["code"] == "ai_disabled"
    assert api.create.call_count == 0
    submission = client.get(reverse("api:writing-mine"), **headers).json()["results"][0]
    assert submission["aiEnabled"] is False
    assert submission["aiEvaluation"] is None


# --- the happy path -------------------------------------------------------------


@ON
def test_an_evaluation_is_stored_with_a_derived_overall_band(seeded_content, client, user, api):
    headers = auth(client)
    pk = write(client, headers)

    response = evaluate(client, pk, headers)

    assert response.status_code == 201
    body = response.json()
    assert body["taskAchievement"] == "6.5"
    assert body["lexicalResource"] == "6.0"
    # (6.5 + 6 + 6 + 5.5) / 4 = 6.0
    assert body["overall"] == "6.0"
    assert body["weakPoints"] == GOOD_REPLY["weak_points"]
    assert body["advice"] == GOOD_REPLY["advice"]
    assert body["remainingToday"] == 1

    stored = WritingAIEvaluation.objects.get(submission_id=pk)
    assert stored.requested_by == user
    assert stored.model == "claude-haiku-5-5"
    assert (stored.input_tokens, stored.output_tokens) == (900, 700)


@ON
def test_the_request_uses_haiku_and_a_json_schema(seeded_content, client, user, api):
    headers = auth(client)
    pk = write(client, headers)

    evaluate(client, pk, headers)

    kwargs = api.create.call_args.kwargs
    assert kwargs["model"] == "claude-haiku-5-5"
    assert kwargs["output_config"]["format"]["type"] == "json_schema"
    assert "temperature" not in kwargs
    text = kwargs["messages"][0]["content"][-1]["text"]
    assert "<answer>\nword word" in text
    assert "The answer has 255 words." in text


@ON
def test_reopening_a_result_never_calls_the_api_again(seeded_content, client, user, api):
    headers = auth(client)
    pk = write(client, headers)
    evaluate(client, pk, headers)

    again = evaluate(client, pk, headers)
    listed = client.get(reverse("api:writing-mine"), **headers).json()["results"][0]

    assert again.status_code == 200
    assert again.json()["overall"] == "6.0"
    assert listed["aiEnabled"] is True
    assert listed["aiEvaluation"]["overall"] == "6.0"
    assert api.create.call_count == 1


@ON
def test_a_human_grade_is_not_touched(seeded_content, client, user, api):
    headers = auth(client)
    pk = write(client, headers)

    evaluate(client, pk, headers)

    submission = WritingSubmission.objects.get(pk=pk)
    assert submission.status == "submitted"
    assert not hasattr(submission, "feedback")


# --- refusals before any API call --------------------------------------------


@ON
def test_a_guest_cannot_use_it(seeded_content, client, api):
    pk = write(client, {})

    response = evaluate(client, pk, {})

    assert response.status_code == 401
    assert api.create.call_count == 0


@ON
def test_a_draft_must_be_submitted_first(seeded_content, client, user, api):
    headers = auth(client)
    pk = write(client, headers, submit=False)

    response = evaluate(client, pk, headers)

    assert response.status_code == 409
    assert response.json()["code"] == "not_submitted"
    assert api.create.call_count == 0


@ON
def test_a_very_short_answer_is_not_sent(seeded_content, client, user, api):
    headers = auth(client)
    pk = write(client, headers, words=20)

    response = evaluate(client, pk, headers)

    assert response.status_code == 400
    assert response.json()["code"] == "too_short"
    assert api.create.call_count == 0


@ON
def test_another_student_cannot_evaluate_my_answer(seeded_content, client, user, api):
    pk = write(client, auth(client))
    User.objects.create_user(email="other@example.com", password="pw-test-1234")

    response = evaluate(client, pk, auth(client, "other@example.com"))

    assert response.status_code == 404
    assert api.create.call_count == 0


@ON
def test_the_daily_limit_stops_further_calls(seeded_content, client, user, api):
    headers = auth(client)
    first, second, third = (write(client, headers) for _ in range(3))
    # A submitted piece is no longer a draft, so each write() starts a new one.
    assert len({first, second, third}) == 3

    assert evaluate(client, first, headers).status_code == 201
    assert evaluate(client, second, headers).status_code == 201
    response = evaluate(client, third, headers)

    assert response.status_code == 429
    assert response.json()["code"] == "daily_limit"
    assert api.create.call_count == 2


@ON
def test_staff_are_not_held_to_the_daily_limit(seeded_content, client, api):
    User.objects.create_user(email="staff@example.com", password="pw-test-1234", is_staff=True)
    headers = auth(client, "staff@example.com")
    pks = [write(client, headers) for _ in range(3)]

    statuses = [evaluate(client, pk, headers).status_code for pk in pks]

    assert statuses == [201, 201, 201]


@ON
@override_settings(WRITING_AI_SITE_DAILY_LIMIT=1)
def test_the_site_wide_limit_caps_the_bill(seeded_content, client, user, api):
    headers = auth(client)
    first, second = write(client, headers), write(client, headers)
    evaluate(client, first, headers)

    response = evaluate(client, second, headers)

    assert response.status_code == 429
    assert response.json()["code"] == "site_limit"


@ON
def test_a_second_click_while_running_does_not_pay_twice(seeded_content, client, user, api):
    headers = auth(client)
    pk = write(client, headers)
    cache.add(f"writing-ai-eval:{pk}", 1)

    response = evaluate(client, pk, headers)

    assert response.status_code == 409
    assert response.json()["code"] == "in_progress"
    assert api.create.call_count == 0


# --- failures from the API -----------------------------------------------------


def _request():
    return httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


@ON
@pytest.mark.parametrize(
    "outcome",
    [
        anthropic.APIConnectionError(request=_request()),
        anthropic.APITimeoutError(request=_request()),
        anthropic.InternalServerError(
            "boom", response=httpx2.Response(500, request=_request()), body=None
        ),
        fake_response(stop_reason="refusal"),
        fake_response(stop_reason="max_tokens"),
        fake_response(payload="not json"),
    ],
    ids=["connection", "timeout", "server-error", "refusal", "max-tokens", "bad-json"],
)
def test_a_failed_call_stores_nothing_and_can_be_retried(
    seeded_content, client, user, api, outcome
):
    headers = auth(client)
    pk = write(client, headers)
    if isinstance(outcome, Exception):
        api.create.side_effect = outcome
    else:
        api.create.return_value = outcome

    response = evaluate(client, pk, headers)

    assert response.status_code == 502
    assert response.json()["code"] == "failed"
    assert not WritingAIEvaluation.objects.exists()

    api.create.side_effect = None
    api.create.return_value = fake_response()
    assert evaluate(client, pk, headers).status_code == 201


# --- parsing --------------------------------------------------------------------


def test_bands_are_clamped_and_lists_trimmed():
    result = ai_evaluation.parse_result(
        {
            "task_achievement": 11,
            "coherence_cohesion": -2,
            "lexical_resource": 7.74,
            "grammatical_range": 7.75,
            "summary": "  ok  ",
            "weak_points": ["a", " ", "b", "c", "d", "e", "f"],
            "advice": "not a list",
        }
    )

    assert result.task_achievement == Decimal("9.0")
    assert result.coherence_cohesion == Decimal("0.0")
    assert result.lexical_resource == Decimal("7.5")
    assert result.grammatical_range == Decimal("8.0")
    assert result.summary == "ok"
    assert result.weak_points == ["a", "b", "c", "d", "e"]
    assert result.advice == []


def test_a_non_numeric_band_is_a_failure():
    with pytest.raises(ai_evaluation.EvaluationFailed):
        ai_evaluation.parse_result({**GOOD_REPLY, "task_achievement": "high"})
