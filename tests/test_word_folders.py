import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from apps.vocabulary import folder_views
from apps.vocabulary.folder_views import parse_bulk
from apps.vocabulary.models import FolderVisibility, UserWord, WordFolder

pytestmark = pytest.mark.django_db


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


def make_folder(owner, name="Travel", visibility=FolderVisibility.PRIVATE, words=2, **extra):
    folder = WordFolder.objects.create(owner=owner, name=name, visibility=visibility, **extra)
    for i in range(words):
        UserWord.objects.create(folder=folder, term=f"word{i}", translation=f"so'z{i}", order=i + 1)
    return folder


def post(client, url, data, headers):
    return client.post(url, data, content_type="application/json", **headers)


def patch(client, url, data, headers):
    return client.patch(url, data, content_type="application/json", **headers)


# --- my folders --------------------------------------------------------------------


def test_my_folders_require_an_account(client):
    assert client.get(reverse("api:word-folders")).status_code == 401
    assert post(client, reverse("api:word-folders"), {"name": "x"}, {}).status_code == 401


def test_create_and_list_my_folders(client, user):
    headers = auth(client)
    response = post(client, reverse("api:word-folders"), {"name": "  Travel  "}, headers)

    assert response.status_code == 201
    body = response.json()
    assert body["name"] == "Travel"
    assert body["visibility"] == "private"
    assert body["isOwner"] is True
    assert body["words"] == []

    listing = client.get(reverse("api:word-folders"), **headers).json()
    assert listing["count"] == 1
    assert listing["results"][0]["id"] == body["id"]
    assert listing["results"][0]["wordCount"] == 0


def test_my_folders_lists_only_mine(client, user, other_user):
    make_folder(other_user, name="Theirs", visibility=FolderVisibility.PUBLIC)
    make_folder(user, name="Mine")

    results = client.get(reverse("api:word-folders"), **auth(client)).json()["results"]
    assert [f["name"] for f in results] == ["Mine"]
    assert results[0]["wordCount"] == 2


def test_folder_limit(client, user, monkeypatch):
    monkeypatch.setattr(folder_views, "MAX_FOLDERS_PER_USER", 1)
    headers = auth(client)
    assert post(client, reverse("api:word-folders"), {"name": "a"}, headers).status_code == 201
    assert post(client, reverse("api:word-folders"), {"name": "b"}, headers).status_code == 400


def test_folder_rejects_a_bad_visibility(client, user):
    response = post(
        client, reverse("api:word-folders"), {"name": "a", "visibility": "friends"}, auth(client)
    )
    assert response.status_code == 400


# --- reading and permissions -------------------------------------------------------


def test_owner_reads_a_private_folder(client, user):
    folder = make_folder(user)
    body = client.get(reverse("api:word-folder", args=[folder.id]), **auth(client)).json()
    assert body["wordCount"] == 2
    assert [w["term"] for w in body["words"]] == ["word0", "word1"]
    assert body["isHidden"] is False


def test_private_folder_is_a_404_for_everyone_else(client, user, other_user):
    folder = make_folder(other_user)
    url = reverse("api:word-folder", args=[folder.id])

    assert client.get(url).status_code == 404
    assert client.get(url, **auth(client)).status_code == 404
    assert patch(client, url, {"name": "x"}, auth(client)).status_code == 404
    assert client.delete(url, **auth(client)).status_code == 404


def test_public_folder_is_readable_by_guests_and_shows_only_a_first_name(client, other_user):
    folder = make_folder(other_user, visibility=FolderVisibility.PUBLIC)
    body = client.get(reverse("api:word-folder", args=[folder.id])).json()

    assert body["isOwner"] is False
    assert body["ownerName"] == "Aziza"
    assert "isHidden" not in body
    assert "other@example.com" not in str(body)


def test_owner_name_falls_back_when_no_first_name(client, user):
    folder = make_folder(user, visibility=FolderVisibility.PUBLIC)
    body = client.get(reverse("api:word-folder", args=[folder.id])).json()
    assert body["ownerName"] == "PrepPath student"
    assert "student@example.com" not in str(body)


def test_public_folder_is_read_only_for_other_students(client, user, other_user):
    folder = make_folder(other_user, visibility=FolderVisibility.PUBLIC)
    word = folder.words.first()
    headers = auth(client)

    assert (
        patch(
            client, reverse("api:word-folder", args=[folder.id]), {"name": "x"}, headers
        ).status_code
        == 403
    )
    assert client.delete(reverse("api:word-folder", args=[folder.id]), **headers).status_code == 403
    assert (
        post(
            client,
            reverse("api:word-folder-words", args=[folder.id]),
            {"term": "new", "translation": "yangi"},
            headers,
        ).status_code
        == 403
    )
    assert (
        patch(
            client,
            reverse("api:word-folder-word", args=[folder.id, word.id]),
            {"term": "x"},
            headers,
        ).status_code
        == 403
    )
    assert (
        post(
            client,
            reverse("api:word-folder-words-bulk", args=[folder.id]),
            {"text": "a - b"},
            headers,
        ).status_code
        == 403
    )

    folder.refresh_from_db()
    assert folder.name == "Travel"
    assert folder.words.count() == 2


def test_guest_writes_are_unauthenticated(client, other_user):
    folder = make_folder(other_user, visibility=FolderVisibility.PUBLIC)
    url = reverse("api:word-folder", args=[folder.id])
    assert patch(client, url, {"name": "x"}, {}).status_code == 401
    assert client.delete(url).status_code == 401


def test_hidden_public_folder_disappears_for_others_but_not_its_owner(client, user, other_user):
    folder = make_folder(user, visibility=FolderVisibility.PUBLIC, is_hidden=True)
    url = reverse("api:word-folder", args=[folder.id])

    assert client.get(url).status_code == 404
    owner_view = client.get(url, **auth(client)).json()
    assert owner_view["isHidden"] is True


# --- updating folders --------------------------------------------------------------


def test_owner_makes_a_folder_public_then_private(client, user):
    folder = make_folder(user)
    url = reverse("api:word-folder", args=[folder.id])
    headers = auth(client)

    assert patch(client, url, {"visibility": "public"}, headers).json()["visibility"] == "public"
    assert client.get(url).status_code == 200

    assert patch(client, url, {"visibility": "private"}, headers).status_code == 200
    assert client.get(url).status_code == 404


def test_owner_renames_and_deletes(client, user):
    folder = make_folder(user)
    url = reverse("api:word-folder", args=[folder.id])
    headers = auth(client)

    body = patch(client, url, {"name": "Work", "description": "office"}, headers).json()
    assert (body["name"], body["description"]) == ("Work", "office")

    assert client.delete(url, **headers).status_code == 204
    assert not WordFolder.objects.filter(pk=folder.pk).exists()
    assert not UserWord.objects.filter(folder_id=folder.pk).exists()


def test_blank_name_is_rejected(client, user):
    folder = make_folder(user)
    response = patch(
        client, reverse("api:word-folder", args=[folder.id]), {"name": "   "}, auth(client)
    )
    assert response.status_code == 400


# --- words -------------------------------------------------------------------------


def test_add_edit_delete_a_word(client, user):
    folder = make_folder(user, words=0)
    headers = auth(client)

    created = post(
        client,
        reverse("api:word-folder-words", args=[folder.id]),
        {"term": "resilient", "translation": "chidamli", "pos": "adjective"},
        headers,
    )
    assert created.status_code == 201
    word = created.json()
    assert word["order"] == 1

    url = reverse("api:word-folder-word", args=[folder.id, word["id"]])
    edited = patch(client, url, {"example": "She is resilient."}, headers).json()
    assert edited["example"] == "She is resilient."
    assert edited["translation"] == "chidamli"

    assert client.delete(url, **headers).status_code == 204
    assert folder.words.count() == 0


def test_a_word_needs_a_translation_or_a_definition(client, user):
    folder = make_folder(user, words=0)
    url = reverse("api:word-folder-words", args=[folder.id])
    headers = auth(client)

    assert post(client, url, {"term": "x"}, headers).status_code == 400
    assert post(client, url, {"term": "x", "definition": "a letter"}, headers).status_code == 201


def test_clearing_the_only_meaning_is_rejected(client, user):
    folder = make_folder(user, words=1)
    word = folder.words.get()
    response = patch(
        client,
        reverse("api:word-folder-word", args=[folder.id, word.id]),
        {"translation": ""},
        auth(client),
    )
    assert response.status_code == 400


def test_duplicate_terms_are_rejected_case_insensitively(client, user):
    folder = make_folder(user, words=1)  # holds "word0"
    response = post(
        client,
        reverse("api:word-folder-words", args=[folder.id]),
        {"term": "WORD0", "translation": "x"},
        auth(client),
    )
    assert response.status_code == 400


def test_word_limit(client, user, monkeypatch):
    monkeypatch.setattr(folder_views, "MAX_WORDS_PER_FOLDER", 2)
    folder = make_folder(user, words=2)
    response = post(
        client,
        reverse("api:word-folder-words", args=[folder.id]),
        {"term": "third", "translation": "x"},
        auth(client),
    )
    assert response.status_code == 400


def test_a_word_from_another_folder_is_a_404(client, user):
    mine = make_folder(user, name="a")
    other = make_folder(user, name="b")
    word = other.words.first()
    response = patch(
        client,
        reverse("api:word-folder-word", args=[mine.id, word.id]),
        {"term": "x"},
        auth(client),
    )
    assert response.status_code == 404


# --- bulk paste --------------------------------------------------------------------


def test_parse_bulk_accepts_common_separators():
    pairs, bad = parse_bulk(
        "resilient - chidamli\nwell-being – farovonlik\nabandon\ttashlab ketmoq\n"
        "\n  cope = uddalamoq  \nno separator here\n"
    )
    assert pairs == [
        ("resilient", "chidamli"),
        ("well-being", "farovonlik"),
        ("abandon", "tashlab ketmoq"),
        ("cope", "uddalamoq"),
    ]
    assert bad == ["no separator here"]


def test_bulk_add_skips_duplicates_and_reports_bad_lines(client, user):
    folder = make_folder(user, words=1)  # holds "word0"
    body = post(
        client,
        reverse("api:word-folder-words-bulk", args=[folder.id]),
        {"text": "Word0 - x\nnew - yangi\nnew - again\nbroken line"},
        auth(client),
    ).json()

    assert body == {
        "created": 1,
        "duplicates": ["Word0", "new"],
        "unparsed": ["broken line"],
        "overLimit": [],
    }
    assert list(folder.words.values_list("term", "order")) == [("word0", 1), ("new", 2)]


def test_bulk_add_respects_the_word_limit(client, user, monkeypatch):
    monkeypatch.setattr(folder_views, "MAX_WORDS_PER_FOLDER", 2)
    folder = make_folder(user, words=1)
    body = post(
        client,
        reverse("api:word-folder-words-bulk", args=[folder.id]),
        {"text": "a - 1\nb - 2"},
        auth(client),
    ).json()
    assert body["created"] == 1
    assert body["overLimit"] == ["b"]


# --- public browse -----------------------------------------------------------------


def test_public_list_shows_only_public_visible_non_empty_folders(client, user, other_user):
    make_folder(other_user, name="Public one", visibility=FolderVisibility.PUBLIC)
    make_folder(other_user, name="Private", visibility=FolderVisibility.PRIVATE)
    make_folder(other_user, name="Hidden", visibility=FolderVisibility.PUBLIC, is_hidden=True)
    make_folder(other_user, name="Empty", visibility=FolderVisibility.PUBLIC, words=0)

    body = client.get(reverse("api:word-folders-public")).json()
    assert body["count"] == 1
    assert [f["name"] for f in body["results"]] == ["Public one"]
    assert body["results"][0]["wordCount"] == 2


def test_public_list_search_and_pages(client, other_user, monkeypatch):
    monkeypatch.setattr(folder_views, "PUBLIC_PAGE_SIZE", 2)
    for name in ["Travel", "Travel 2", "Work", "Travel 3"]:
        make_folder(other_user, name=name, visibility=FolderVisibility.PUBLIC)

    url = reverse("api:word-folders-public")
    first = client.get(url, {"q": "travel"}).json()
    assert first["count"] == 3
    assert first["hasNext"] is True
    assert len(first["results"]) == 2

    second = client.get(url, {"q": "travel", "page": 2}).json()
    assert second["hasNext"] is False
    assert len(second["results"]) == 1

    assert client.get(url, {"page": "nope"}).status_code == 200


# --- copying -----------------------------------------------------------------------


def test_copy_a_public_folder_into_my_own(client, user, other_user):
    source = make_folder(other_user, name="IELTS 7+", visibility=FolderVisibility.PUBLIC, words=3)
    response = post(client, reverse("api:word-folder-copy", args=[source.id]), {}, auth(client))

    assert response.status_code == 201
    body = response.json()
    assert body["isOwner"] is True
    assert body["visibility"] == "private"
    assert body["name"] == "IELTS 7+"
    assert body["copiedFrom"] == {"id": source.id, "name": "IELTS 7+"}
    assert [w["term"] for w in body["words"]] == ["word0", "word1", "word2"]

    copy = WordFolder.objects.get(pk=body["id"])
    assert copy.owner == user

    # A snapshot: editing the source later does not reach the copy.
    source.words.update(translation="changed")
    assert not copy.words.filter(translation="changed").exists()


def test_cannot_copy_a_private_folder(client, user, other_user):
    source = make_folder(other_user)
    response = post(client, reverse("api:word-folder-copy", args=[source.id]), {}, auth(client))
    assert response.status_code == 404


def test_copy_requires_an_account(client, other_user):
    source = make_folder(other_user, visibility=FolderVisibility.PUBLIC)
    response = post(client, reverse("api:word-folder-copy", args=[source.id]), {}, {})
    assert response.status_code == 401


def test_copied_from_is_hidden_once_the_source_goes_private(client, user, other_user):
    source = make_folder(other_user, visibility=FolderVisibility.PUBLIC)
    headers = auth(client)
    copy_id = post(client, reverse("api:word-folder-copy", args=[source.id]), {}, headers).json()[
        "id"
    ]

    source.visibility = FolderVisibility.PRIVATE
    source.save()

    body = client.get(reverse("api:word-folder", args=[copy_id]), **headers).json()
    assert body["copiedFrom"] is None
