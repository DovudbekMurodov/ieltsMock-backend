from django.contrib.auth import get_user_model
from django.urls import reverse

from apps.attempts.models import AttemptShareViewer

from .test_attempts import auth, start


def finished_attempt(client):
    headers = auth(client)
    attempt_id = start(client, **headers).json()["id"]
    client.post(reverse("api:attempts:submit", args=[attempt_id]), **headers)
    return attempt_id, headers


def other_user(client_class, email="friend@example.com"):
    get_user_model().objects.create_user(email=email, password="pw-test-1234", first_name="Ali")
    other = client_class()
    return other, auth(other, email=email)


def test_owner_turns_a_link_on_and_a_signed_in_friend_opens_it(seeded_content, client, user):
    attempt_id, headers = finished_attempt(client)
    url = reverse("api:attempts:share", args=[attempt_id])

    assert client.get(url, **headers).json() == {"enabled": False, "token": None, "viewers": []}
    token = client.post(url, **headers).json()["token"]
    assert token

    friend, friend_headers = other_user(client.__class__)
    body = friend.get(reverse("api:attempts:shared", args=[token]), **friend_headers).json()
    assert body["id"] == attempt_id
    assert body["questions"] and body["sections"]
    assert body["isOwner"] is False
    assert body["owner"]["name"] == "st***@example.com"

    friend.get(reverse("api:attempts:shared", args=[token]), **friend_headers)
    state = client.get(url, **headers).json()
    assert [(v["name"], v["visits"], v["blocked"]) for v in state["viewers"]] == [("Ali", 2, False)]


def test_a_link_needs_a_signed_in_user(seeded_content, client, user):
    attempt_id, headers = finished_attempt(client)
    token = client.post(reverse("api:attempts:share", args=[attempt_id]), **headers).json()["token"]

    response = client.__class__().get(reverse("api:attempts:shared", args=[token]))

    assert response.status_code == 401


def test_owner_blocks_and_unblocks_a_viewer(seeded_content, client, user):
    attempt_id, headers = finished_attempt(client)
    token = client.post(reverse("api:attempts:share", args=[attempt_id]), **headers).json()["token"]
    friend, friend_headers = other_user(client.__class__)
    shared = reverse("api:attempts:shared", args=[token])
    friend.get(shared, **friend_headers)
    friend_id = AttemptShareViewer.objects.get().user_id

    viewer_url = reverse("api:attempts:share-viewer", args=[attempt_id, friend_id])
    state = client.patch(
        viewer_url, {"blocked": True}, content_type="application/json", **headers
    ).json()
    assert state["viewers"][0]["blocked"] is True

    blocked = friend.get(shared, **friend_headers)
    assert blocked.status_code == 403
    assert blocked.json()["code"] == "blocked"

    client.patch(viewer_url, {"blocked": False}, content_type="application/json", **headers)
    assert friend.get(shared, **friend_headers).status_code == 200


def test_turning_the_link_off_closes_it_and_on_again_reuses_it(seeded_content, client, user):
    attempt_id, headers = finished_attempt(client)
    url = reverse("api:attempts:share", args=[attempt_id])
    token = client.post(url, **headers).json()["token"]
    friend, friend_headers = other_user(client.__class__)

    assert client.delete(url, **headers).json()["enabled"] is False
    assert (
        friend.get(reverse("api:attempts:shared", args=[token]), **friend_headers).status_code
        == 404
    )

    assert client.post(url, **headers).json()["token"] == token
    assert (
        friend.get(reverse("api:attempts:shared", args=[token]), **friend_headers).status_code
        == 200
    )


def test_only_the_owner_manages_the_link(seeded_content, client, user):
    attempt_id, headers = finished_attempt(client)
    client.post(reverse("api:attempts:share", args=[attempt_id]), **headers)
    friend, friend_headers = other_user(client.__class__)

    url = reverse("api:attempts:share", args=[attempt_id])
    assert friend.get(url, **friend_headers).status_code == 404
    assert friend.post(url, **friend_headers).status_code == 404


def test_the_owner_opening_their_own_link_is_not_a_viewer(seeded_content, client, user):
    attempt_id, headers = finished_attempt(client)
    token = client.post(reverse("api:attempts:share", args=[attempt_id]), **headers).json()["token"]

    body = client.get(reverse("api:attempts:shared", args=[token]), **headers).json()

    assert body["isOwner"] is True
    assert not AttemptShareViewer.objects.exists()


def test_an_unknown_token_is_not_found(seeded_content, client, user):
    response = client.get(reverse("api:attempts:shared", args=["nope"]), **auth(client))
    assert response.status_code == 404
