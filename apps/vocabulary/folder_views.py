"""Student-owned word folders.

Every signed-in student can keep their own folders of words. A folder is
private unless its owner makes it public, and then other students (and guests)
can read it, practise it, and copy it into their own account. Only the owner
ever edits a folder; a copy is a snapshot and never follows the source.

Visibility rule, used everywhere below: a folder that is not visible to the
caller is a 404, not a 403, so private folders cannot be probed by id. A
visible folder the caller does not own is a 403 on any write.
"""

import re

from django.db import transaction
from django.db.models import Count, Max, Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.exceptions import NotAuthenticated, PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from apps.common.throttles import WriteThrottle

from .models import FolderVisibility, PartOfSpeech, UserWord, WordFolder

MAX_FOLDERS_PER_USER = 50
MAX_WORDS_PER_FOLDER = 1000
MAX_BULK_LINES = 500
PUBLIC_PAGE_SIZE = 24


class UnsafeWriteThrottle(WriteThrottle):
    """The write ceiling, applied only to writes so reading a folder stays cheap."""

    def allow_request(self, request, view):
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return True
        return super().allow_request(request, view)


# --- serializers -------------------------------------------------------------------


class FolderInSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120, trim_whitespace=True)
    description = serializers.CharField(
        max_length=500, required=False, allow_blank=True, trim_whitespace=True
    )
    visibility = serializers.ChoiceField(choices=FolderVisibility.values, required=False)


class WordInSerializer(serializers.Serializer):
    term = serializers.CharField(max_length=120, trim_whitespace=True)
    translation = serializers.CharField(
        max_length=255, required=False, allow_blank=True, trim_whitespace=True
    )
    definition = serializers.CharField(
        max_length=1000, required=False, allow_blank=True, trim_whitespace=True
    )
    example = serializers.CharField(
        max_length=1000, required=False, allow_blank=True, trim_whitespace=True
    )
    pos = serializers.ChoiceField(choices=PartOfSpeech.values, required=False, allow_blank=True)

    def validate(self, attrs):
        instance = self.instance
        translation = attrs.get("translation", getattr(instance, "translation", ""))
        definition = attrs.get("definition", getattr(instance, "definition", ""))
        if not translation and not definition:
            raise serializers.ValidationError(
                {"translation": "Give a translation or a definition."}
            )
        return attrs


class BulkWordsSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=100_000, trim_whitespace=False)


# --- payloads ----------------------------------------------------------------------


def _owner_name(user) -> str:
    # Only the public username (or else a first name) is ever shown to other
    # students -- never the email or the phone.
    if user.username:
        return f"@{user.username}"
    return (user.first_name or "").strip() or "PrepPath student"


def _folder_summary(folder, user) -> dict:
    is_owner = bool(user and user.is_authenticated and user.pk == folder.owner_id)
    source = folder.copied_from
    payload = {
        "id": folder.id,
        "name": folder.name,
        "description": folder.description,
        "visibility": folder.visibility,
        # Annotated by _with_counts on lists; counted directly otherwise.
        "wordCount": getattr(folder, "word_count", None) or folder.words.count(),
        "isOwner": is_owner,
        "ownerName": _owner_name(folder.owner),
        # Only link back to a source the caller could open.
        "copiedFrom": (
            {"id": source.id, "name": source.name}
            if source is not None and source.visible_to(user)
            else None
        ),
        "createdAt": folder.created_at,
        "updatedAt": folder.updated_at,
    }
    if is_owner:
        payload["isHidden"] = folder.is_hidden
    return payload


def _word(word) -> dict:
    return {
        "id": word.id,
        "term": word.term,
        "translation": word.translation,
        "definition": word.definition,
        "example": word.example,
        "pos": word.pos,
        "order": word.order,
    }


def _folder_detail(folder, user) -> dict:
    words = list(folder.words.all())
    payload = _folder_summary(folder, user)
    payload["wordCount"] = len(words)
    payload["words"] = [_word(w) for w in words]
    return payload


def _with_counts(queryset):
    return queryset.select_related("owner", "copied_from").annotate(word_count=Count("words"))


# --- lookups -----------------------------------------------------------------------


def _visible_folder(request, pk) -> WordFolder:
    folder = get_object_or_404(WordFolder.objects.select_related("owner", "copied_from"), pk=pk)
    if not folder.visible_to(request.user):
        raise Http404
    return folder


def _owned_folder(request, pk) -> WordFolder:
    folder = _visible_folder(request, pk)
    if folder.owner_id != request.user.pk:
        raise PermissionDenied("Only the owner can change this folder.")
    return folder


def _check_folder_limit(user):
    if WordFolder.objects.filter(owner=user).count() >= MAX_FOLDERS_PER_USER:
        raise ValidationError({"detail": f"You can keep at most {MAX_FOLDERS_PER_USER} folders."})


def _next_order(folder) -> int:
    return (folder.words.aggregate(m=Max("order"))["m"] or 0) + 1


def _touch(folder):
    folder.save(update_fields=["updated_at"])


# --- folders -----------------------------------------------------------------------


@extend_schema(
    methods=["GET"],
    operation_id="listMyWordFolders",
    summary="List my folders",
    responses={200: dict},
)
@extend_schema(
    methods=["POST"],
    operation_id="createWordFolder",
    summary="Create a folder",
    request=FolderInSerializer,
    responses={201: dict},
)
@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
@throttle_classes([UnsafeWriteThrottle])
def my_folders(request):
    if request.method == "GET":
        folders = _with_counts(WordFolder.objects.filter(owner=request.user))
        results = [_folder_summary(f, request.user) for f in folders]
        return Response({"count": len(results), "results": results})

    serializer = FolderInSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    _check_folder_limit(request.user)
    folder = WordFolder.objects.create(owner=request.user, **serializer.validated_data)
    return Response(_folder_detail(folder, request.user), status=status.HTTP_201_CREATED)


@extend_schema(
    operation_id="publicWordFolders",
    summary="Browse folders other students have made public",
    responses={200: dict},
)
@api_view(["GET"])
@permission_classes([AllowAny])
def public_folders(request):
    folders = _with_counts(
        WordFolder.objects.filter(visibility=FolderVisibility.PUBLIC, is_hidden=False)
    ).filter(word_count__gt=0)

    query = (request.query_params.get("q") or "").strip()[:100]
    if query:
        folders = folders.filter(Q(name__icontains=query) | Q(description__icontains=query))

    try:
        page = max(1, int(request.query_params.get("page", 1)))
    except ValueError:
        page = 1
    total = folders.count()
    start = (page - 1) * PUBLIC_PAGE_SIZE
    chunk = folders.order_by("-updated_at", "-id")[start : start + PUBLIC_PAGE_SIZE]
    return Response(
        {
            "count": total,
            "page": page,
            "pageSize": PUBLIC_PAGE_SIZE,
            "hasNext": start + PUBLIC_PAGE_SIZE < total,
            "results": [_folder_summary(f, request.user) for f in chunk],
        }
    )


@extend_schema(
    methods=["GET"],
    operation_id="getWordFolder",
    summary="Read one folder with its words (owner, or anyone if public)",
    responses={200: dict},
)
@extend_schema(
    methods=["PATCH"],
    operation_id="updateWordFolder",
    summary="Update my folder",
    request=FolderInSerializer,
    responses={200: dict},
)
@extend_schema(
    methods=["DELETE"],
    operation_id="deleteWordFolder",
    summary="Delete my folder",
    responses={204: None},
)
@api_view(["GET", "PATCH", "DELETE"])
@permission_classes([AllowAny])
@throttle_classes([UnsafeWriteThrottle])
def folder_detail(request, pk):
    if request.method == "GET":
        folder = _visible_folder(request, pk)
        return Response(_folder_detail(folder, request.user))

    if not request.user.is_authenticated:
        raise NotAuthenticated
    folder = _owned_folder(request, pk)

    if request.method == "DELETE":
        folder.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    serializer = FolderInSerializer(data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    for field, value in serializer.validated_data.items():
        setattr(folder, field, value)
    folder.save()
    return Response(_folder_detail(folder, request.user))


@extend_schema(
    operation_id="copyWordFolder",
    summary="Copy a public folder into my own folders",
    description="The copy is private and a snapshot: later edits to the source do not reach it.",
    request=None,
    responses={201: dict},
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
@throttle_classes([WriteThrottle])
@transaction.atomic
def copy_folder(request, pk):
    source = _visible_folder(request, pk)
    _check_folder_limit(request.user)

    copy = WordFolder.objects.create(
        owner=request.user,
        name=source.name,
        description=source.description,
        visibility=FolderVisibility.PRIVATE,
        copied_from=source,
    )
    UserWord.objects.bulk_create(
        UserWord(
            folder=copy,
            term=w.term,
            translation=w.translation,
            definition=w.definition,
            example=w.example,
            pos=w.pos,
            order=w.order,
        )
        for w in source.words.all()
    )
    copy = WordFolder.objects.select_related("owner", "copied_from").get(pk=copy.pk)
    return Response(_folder_detail(copy, request.user), status=status.HTTP_201_CREATED)


# --- words -------------------------------------------------------------------------


def _duplicate(folder, term, exclude_pk=None) -> bool:
    qs = folder.words.filter(term__iexact=term)
    if exclude_pk is not None:
        qs = qs.exclude(pk=exclude_pk)
    return qs.exists()


@extend_schema(
    operation_id="addFolderWord",
    summary="Add a word to my folder",
    request=WordInSerializer,
    responses={201: dict},
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
@throttle_classes([WriteThrottle])
@transaction.atomic
def add_word(request, pk):
    folder = _owned_folder(request, pk)
    serializer = WordInSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    if folder.words.count() >= MAX_WORDS_PER_FOLDER:
        raise ValidationError({"detail": f"A folder holds at most {MAX_WORDS_PER_FOLDER} words."})
    if _duplicate(folder, serializer.validated_data["term"]):
        raise ValidationError({"term": "This word is already in the folder."})

    word = UserWord.objects.create(
        folder=folder, order=_next_order(folder), **serializer.validated_data
    )
    _touch(folder)
    return Response(_word(word), status=status.HTTP_201_CREATED)


@extend_schema(
    methods=["PATCH"],
    operation_id="updateFolderWord",
    summary="Edit a word in my folder",
    request=WordInSerializer,
    responses={200: dict},
)
@extend_schema(
    methods=["DELETE"],
    operation_id="deleteFolderWord",
    summary="Delete a word from my folder",
    responses={204: None},
)
@api_view(["PATCH", "DELETE"])
@permission_classes([IsAuthenticated])
@throttle_classes([WriteThrottle])
@transaction.atomic
def word_detail(request, pk, word_pk):
    folder = _owned_folder(request, pk)
    word = get_object_or_404(UserWord, pk=word_pk, folder=folder)

    if request.method == "DELETE":
        word.delete()
        _touch(folder)
        return Response(status=status.HTTP_204_NO_CONTENT)

    serializer = WordInSerializer(word, data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    term = serializer.validated_data.get("term")
    if term and _duplicate(folder, term, exclude_pk=word.pk):
        raise ValidationError({"term": "This word is already in the folder."})

    for field, value in serializer.validated_data.items():
        setattr(word, field, value)
    word.save()
    _touch(folder)
    return Response(_word(word))


# One separator per line: a tab, or a spaced hyphen, en dash, em dash, "=" or ":".
_SEPARATOR = re.compile(r"\t|\s+[-\u2013\u2014=:]\s+")


def parse_bulk(text: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Split pasted "word - translation" lines. Returns (pairs, unparsed lines)."""
    pairs, bad = [], []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = _SEPARATOR.split(line, maxsplit=1)
        if len(parts) != 2:
            bad.append(line)
            continue
        term, translation = parts[0].strip(), parts[1].strip()
        if not term or not translation or len(term) > 120 or len(translation) > 255:
            bad.append(line)
            continue
        pairs.append((term, translation))
    return pairs, bad


@extend_schema(
    operation_id="bulkAddFolderWords",
    summary="Paste many 'word - translation' lines into my folder",
    request=BulkWordsSerializer,
    responses={200: dict},
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
@throttle_classes([WriteThrottle])
@transaction.atomic
def bulk_add_words(request, pk):
    folder = _owned_folder(request, pk)
    serializer = BulkWordsSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    pairs, unparsed = parse_bulk(serializer.validated_data["text"])
    if len(pairs) + len(unparsed) > MAX_BULK_LINES:
        raise ValidationError({"text": f"Paste at most {MAX_BULK_LINES} lines at a time."})

    existing = {t.lower() for t in folder.words.values_list("term", flat=True)}
    room = MAX_WORDS_PER_FOLDER - len(existing)
    order = _next_order(folder)

    new_words, duplicates, over_limit = [], [], []
    for term, translation in pairs:
        key = term.lower()
        if key in existing:
            duplicates.append(term)
            continue
        if len(new_words) >= room:
            over_limit.append(term)
            continue
        existing.add(key)
        new_words.append(UserWord(folder=folder, term=term, translation=translation, order=order))
        order += 1

    UserWord.objects.bulk_create(new_words)
    if new_words:
        _touch(folder)
    return Response(
        {
            "created": len(new_words),
            "duplicates": duplicates,
            "unparsed": unparsed,
            "overLimit": over_limit,
        }
    )
