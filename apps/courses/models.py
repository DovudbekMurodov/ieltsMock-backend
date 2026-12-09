"""EnglishUp: a teacher's own course, shown only to students staff enrol.

Content (Level → Unit → Reading/Question/Word/Listening) is separate from the
IELTS content in ``apps.content`` on purpose: the shapes differ (a unit is four
fixed stages, not a test of question groups) and nothing here is published to
the public API. Answers live only on these rows and never leave the server
before the student has submitted.
"""

from django.conf import settings
from django.db import models

from apps.common.models import TimeStampedModel


class Stage(models.TextChoices):
    READING = "reading", "Reading"
    WORDS = "words", "Words"
    EXERCISES = "exercises", "Exercises"
    LISTENING = "listening", "Listening"
    DONE = "done", "Done"


STAGE_ORDER = [Stage.READING, Stage.WORDS, Stage.EXERCISES, Stage.LISTENING, Stage.DONE]


def stage_index(stage) -> int:
    return STAGE_ORDER.index(stage)


class QuestionKind(models.TextChoices):
    TFNG = "tfng", "True / False / Not Given"
    GAP = "gap", "Gap filling"
    MC = "mc", "Multiple choice"


# --- content ---------------------------------------------------------------------


class Level(models.Model):
    code = models.CharField(max_length=8, unique=True)
    title = models.CharField(max_length=80)
    is_active = models.BooleanField(default=True)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ("order", "code")

    def __str__(self):
        return f"{self.code} {self.title}"


class Unit(models.Model):
    level = models.ForeignKey(Level, on_delete=models.CASCADE, related_name="units")
    order = models.PositiveSmallIntegerField()
    topic = models.CharField(max_length=120)
    topic_uz = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ("level__order", "order")
        constraints = [
            models.UniqueConstraint(fields=("level", "order"), name="course_unit_level_order")
        ]

    def __str__(self):
        return f"{self.level.code} U{self.order} {self.topic}"


class Reading(models.Model):
    unit = models.OneToOneField(Unit, on_delete=models.CASCADE, related_name="reading")
    title = models.CharField(max_length=200)
    paragraphs = models.JSONField(default=list)

    def __str__(self):
        return self.title


class Question(models.Model):
    unit = models.ForeignKey(Unit, on_delete=models.CASCADE, related_name="questions")
    kind = models.CharField(max_length=8, choices=QuestionKind.choices)
    order = models.PositiveSmallIntegerField()
    prompt = models.TextField()
    options = models.JSONField(default=list, blank=True)
    # "T" / "F" / "NG" for tfng, a list of accepted strings for gap, an option
    # index for mc. Never serialised before submission.
    answer = models.JSONField()

    class Meta:
        ordering = ("order",)
        constraints = [
            models.UniqueConstraint(fields=("unit", "order"), name="course_question_unit_order")
        ]

    def __str__(self):
        return f"{self.unit} Q{self.order}"


class Word(models.Model):
    unit = models.ForeignKey(Unit, on_delete=models.CASCADE, related_name="words")
    order = models.PositiveSmallIntegerField()
    en = models.CharField(max_length=120)
    uz = models.CharField(max_length=200)
    ru = models.CharField(max_length=200, blank=True)
    synonym = models.CharField(max_length=200)
    example = models.TextField()

    class Meta:
        ordering = ("order",)
        constraints = [
            models.UniqueConstraint(fields=("unit", "order"), name="course_word_unit_order")
        ]

    def __str__(self):
        return self.en


class Listening(models.Model):
    unit = models.OneToOneField(Unit, on_delete=models.CASCADE, related_name="listening")
    title = models.CharField(max_length=200)
    intro_uz = models.TextField(blank=True)
    form_title = models.CharField(max_length=200, blank=True)
    # [{"speaker": "F"|"M", "text": "..."}] -- the script. Read aloud by the
    # browser's speech synthesis when no recording is attached.
    lines = models.JSONField(default=list)
    audio = models.ForeignKey(
        "content.AudioAsset",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        help_text="Optional recording. Without one the script is read by the browser.",
    )

    def __str__(self):
        return self.title


class ListeningItem(models.Model):
    listening = models.ForeignKey(Listening, on_delete=models.CASCADE, related_name="items")
    order = models.PositiveSmallIntegerField()
    label = models.CharField(max_length=255, help_text='Contains "___" where the answer goes.')
    answers = models.JSONField(default=list)

    class Meta:
        ordering = ("order",)
        constraints = [
            models.UniqueConstraint(
                fields=("listening", "order"), name="course_listening_item_order"
            )
        ]

    def __str__(self):
        return self.label


# --- students --------------------------------------------------------------------


class EnrollmentStatus(models.TextChoices):
    ACTIVE = "active", "Active"
    BLOCKED = "blocked", "Blocked"


class BlockReason(models.TextChoices):
    TAB = "tab", "Left the page"
    WINDOW = "window", "Switched window"


class Enrollment(TimeStampedModel):
    """Staff-granted access to a course level. No row, or inactive: no course."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="course_enrollment"
    )
    level = models.ForeignKey(Level, on_delete=models.PROTECT, related_name="enrollments")
    is_active = models.BooleanField(default=True)
    # Course-only mode: the SPA hides the IELTS sections from this student.
    focus_mode = models.BooleanField(default=True)

    status = models.CharField(
        max_length=8, choices=EnrollmentStatus.choices, default=EnrollmentStatus.ACTIVE
    )
    leaves_count = models.PositiveIntegerField(default=0)
    blocked_at = models.DateTimeField(null=True, blank=True)
    blocked_unit = models.PositiveSmallIntegerField(null=True, blank=True)
    blocked_stage = models.CharField(max_length=12, blank=True)
    block_reason = models.CharField(max_length=8, choices=BlockReason.choices, blank=True)

    last_seen = models.DateTimeField(null=True, blank=True)
    doing = models.CharField(max_length=80, blank=True)

    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    def __str__(self):
        return f"{self.user} · {self.level.code}"

    @property
    def is_blocked(self) -> bool:
        return self.status == EnrollmentStatus.BLOCKED

    @property
    def blocked_where(self):
        if not self.is_blocked:
            return None
        return {
            "unit": self.blocked_unit,
            "stage": self.blocked_stage or None,
            "reason": self.block_reason or None,
            "at": self.blocked_at.isoformat() if self.blocked_at else None,
        }


class UnitProgress(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="course_progress"
    )
    unit = models.ForeignKey(Unit, on_delete=models.CASCADE, related_name="progress")
    stage = models.CharField(max_length=12, choices=Stage.choices, default=Stage.READING)

    reading_score = models.PositiveSmallIntegerField(null=True, blank=True)
    reading_max = models.PositiveSmallIntegerField(null=True, blank=True)
    vocab_best = models.PositiveSmallIntegerField(null=True, blank=True)
    vocab_last = models.PositiveSmallIntegerField(null=True, blank=True)
    vocab_max = models.PositiveSmallIntegerField(null=True, blank=True)
    vocab_tries = models.PositiveSmallIntegerField(default=0)
    listening_score = models.PositiveSmallIntegerField(null=True, blank=True)
    listening_max = models.PositiveSmallIntegerField(null=True, blank=True)
    listening_plays = models.PositiveSmallIntegerField(default=0)

    started_at = models.DateTimeField(auto_now_add=True)
    done_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("user", "unit"), name="course_progress_user_unit")
        ]

    def __str__(self):
        return f"{self.user} · {self.unit} · {self.stage}"


class StageAttempt(models.Model):
    """Every submission, with what was sent and how it was marked."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="course_attempts"
    )
    unit = models.ForeignKey(Unit, on_delete=models.CASCADE, related_name="attempts")
    stage = models.CharField(max_length=12, choices=Stage.choices)
    payload = models.JSONField(default=dict)
    results = models.JSONField(default=list)
    score = models.PositiveSmallIntegerField()
    max_score = models.PositiveSmallIntegerField()
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ("-created_at",)

    def __str__(self):
        return f"{self.user} · {self.unit} · {self.stage} {self.score}/{self.max_score}"


class BlockEvent(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="course_blocks"
    )
    unit = models.ForeignKey(Unit, null=True, blank=True, on_delete=models.SET_NULL)
    stage = models.CharField(max_length=12, blank=True)
    reason = models.CharField(max_length=8, choices=BlockReason.choices)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    unblocked_at = models.DateTimeField(null=True, blank=True)
    unblocked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    class Meta:
        ordering = ("-created_at",)

    def __str__(self):
        return f"{self.user} · {self.reason} · {self.created_at:%Y-%m-%d %H:%M}"


class ExerciseSet(models.Model):
    """One shuffled run of the word exercises; the key never leaves the server."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="course_exercise_sets"
    )
    unit = models.ForeignKey(Unit, on_delete=models.CASCADE, related_name="+")
    seed = models.BigIntegerField()
    questions = models.JSONField(default=list)
    key = models.JSONField(default=dict)
    used = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user} · {self.unit} · set {self.pk}"
