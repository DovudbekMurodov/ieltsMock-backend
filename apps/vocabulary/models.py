from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from apps.common.models import PublishStatus, TimeStampedModel

# One definition, in common, now that content needs it too. Re-exported so
# `from apps.vocabulary.models import split_bold` keeps working.
from apps.common.text import BOLD_PATTERN, split_bold


class PartOfSpeech(models.TextChoices):
    NOUN = "noun", "noun"
    VERB = "verb", "verb"
    ADJECTIVE = "adjective", "adjective"
    ADVERB = "adverb", "adverb"
    PHRASE = "phrase", "phrase"
    PHRASAL_VERB = "phrasal verb", "phrasal verb"


class VocabularySection(TimeStampedModel):
    slug = models.SlugField(max_length=120, unique=True)
    title = models.CharField(max_length=200)
    order = models.PositiveSmallIntegerField(default=1)
    status = models.CharField(
        max_length=16, choices=PublishStatus.choices, default=PublishStatus.DRAFT, db_index=True
    )

    published_payload = models.JSONField(null=True, blank=True, editable=False)
    payload_etag = models.CharField(max_length=64, blank=True, editable=False)
    published_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ("order", "title")

    def __str__(self):
        return self.title


class VocabularyWord(models.Model):
    section = models.ForeignKey(
        VocabularySection, on_delete=models.CASCADE, related_name="words"
    )
    headword = models.CharField(max_length=80)
    pos = models.CharField(max_length=20, choices=PartOfSpeech.choices)
    definition = models.TextField()
    example = models.TextField(
        help_text="Must contain exactly one **bolded** span, which is the word in context."
    )
    order = models.PositiveSmallIntegerField(default=1)

    class Meta:
        ordering = ("section", "order")
        constraints = [
            models.UniqueConstraint(
                fields=["section", "headword"], name="unique_headword_per_section"
            )
        ]

    def __str__(self):
        return self.headword

    def clean(self):
        if self.example and len(BOLD_PATTERN.findall(self.example)) != 1:
            raise ValidationError(
                {"example": "The example must contain exactly one **bolded** span."}
            )

    @property
    def example_parts(self) -> list[dict]:
        return split_bold(self.example)


class VocabularyReviewState(models.Model):
    """Where one user stands on one word."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="vocabulary_states"
    )
    word = models.ForeignKey(
        VocabularyWord, on_delete=models.CASCADE, related_name="review_states"
    )
    interval_days = models.PositiveSmallIntegerField(default=1)
    due_at = models.DateTimeField(default=timezone.now, db_index=True)
    reps = models.PositiveIntegerField(default=0)
    lapses = models.PositiveIntegerField(default=0)
    last_rating = models.CharField(max_length=8, blank=True)
    last_reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("due_at",)
        constraints = [
            models.UniqueConstraint(fields=["user", "word"], name="unique_review_state_per_word")
        ]
        indexes = [models.Index(fields=["user", "due_at"])]

    def __str__(self):
        return f"{self.user} / {self.word}"


class VocabularyReviewEvent(models.Model):
    """One rating. Kept so the schedule can be audited or replayed."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="vocabulary_reviews"
    )
    word = models.ForeignKey(VocabularyWord, on_delete=models.CASCADE)
    rating = models.CharField(max_length=8)
    interval_before = models.PositiveSmallIntegerField()
    interval_after = models.PositiveSmallIntegerField()
    reviewed_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ("-reviewed_at",)

    def __str__(self):
        return f"{self.word} rated {self.rating}"


# --- student-owned folders ------------------------------------------------------


class FolderVisibility(models.TextChoices):
    PRIVATE = "private", "Private"
    PUBLIC = "public", "Public"


class WordFolder(TimeStampedModel):
    """A student's own word list. Private by default; public folders are read-only to others."""

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="word_folders"
    )
    name = models.CharField(max_length=120)
    description = models.CharField(max_length=500, blank=True)
    visibility = models.CharField(
        max_length=16,
        choices=FolderVisibility.choices,
        default=FolderVisibility.PRIVATE,
        db_index=True,
    )
    # A copy is a snapshot: later edits to the source never reach it.
    copied_from = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="copies"
    )
    is_hidden = models.BooleanField(
        default=False,
        help_text="Staff moderation: hides a public folder from everyone but its owner.",
    )

    class Meta:
        ordering = ("-updated_at",)
        indexes = [
            models.Index(fields=["owner", "-updated_at"]),
            models.Index(fields=["visibility", "is_hidden", "-updated_at"]),
        ]

    def __str__(self):
        return self.name

    @property
    def is_listed(self) -> bool:
        """Visible to people other than the owner."""
        return self.visibility == FolderVisibility.PUBLIC and not self.is_hidden

    def visible_to(self, user) -> bool:
        if self.is_listed:
            return True
        return user is not None and user.is_authenticated and user.pk == self.owner_id


class UserWord(TimeStampedModel):
    folder = models.ForeignKey(WordFolder, on_delete=models.CASCADE, related_name="words")
    term = models.CharField(max_length=120)
    translation = models.CharField(max_length=255, blank=True)
    definition = models.TextField(blank=True)
    example = models.TextField(blank=True)
    pos = models.CharField(max_length=20, choices=PartOfSpeech.choices, blank=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("order", "id")
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(translation="") | ~models.Q(definition=""),
                name="user_word_has_meaning",
            )
        ]

    def __str__(self):
        return self.term


# --- card results and the mistakes folder ---------------------------------------


class VocabularyCardResult(models.Model):
    """One flashcard answer ("I knew it" / "I didn't"), sent by the client in batches.

    The word links are SET_NULL so deleting a folder or a section keeps the
    student's activity history (the per-day counts) intact.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="vocabulary_card_results"
    )
    # Client-generated, so a retried batch is recognised and ignored.
    client_id = models.CharField(max_length=64)
    user_word = models.ForeignKey(
        UserWord, on_delete=models.SET_NULL, null=True, blank=True, related_name="card_results"
    )
    section_word = models.ForeignKey(
        VocabularyWord,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="card_results",
    )
    known = models.BooleanField()
    # The client's local date, which is what the day buckets and streaks use.
    day = models.DateField()
    answered_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-answered_at", "-id")
        constraints = [
            models.UniqueConstraint(
                fields=["user", "client_id"], name="unique_card_result_per_client_id"
            )
        ]
        # (day) serves the dashboard's "everyone, this period" questions.
        indexes = [models.Index(fields=["user", "day"]), models.Index(fields=["day"])]

    def __str__(self):
        return f"{self.user} / {'known' if self.known else 'missed'} on {self.day}"


class VocabularyMistake(models.Model):
    """How often a user has missed one word, and whether it sits in their mistakes folder."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="vocabulary_mistakes"
    )
    user_word = models.ForeignKey(
        UserWord, on_delete=models.CASCADE, null=True, blank=True, related_name="mistakes"
    )
    section_word = models.ForeignKey(
        VocabularyWord, on_delete=models.CASCADE, null=True, blank=True, related_name="mistakes"
    )
    misses = models.PositiveIntegerField(default=0)
    in_folder = models.BooleanField(default=False)
    added_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-added_at", "-id")
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(user_word__isnull=False, section_word__isnull=True)
                    | models.Q(user_word__isnull=True, section_word__isnull=False)
                ),
                name="vocabulary_mistake_has_one_word",
            ),
            models.UniqueConstraint(
                fields=["user", "user_word"],
                condition=models.Q(user_word__isnull=False),
                name="unique_mistake_per_user_word",
            ),
            models.UniqueConstraint(
                fields=["user", "section_word"],
                condition=models.Q(section_word__isnull=False),
                name="unique_mistake_per_section_word",
            ),
        ]
        indexes = [models.Index(fields=["user", "in_folder"])]

    def __str__(self):
        return f"{self.user} / {self.user_word or self.section_word} ({self.misses})"
