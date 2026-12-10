"""A student's own log of practice results.

Separate from attempts on purpose: these are results the student types in
themselves -- a Cambridge book test done on paper, an essay a teacher marked,
a grammar worksheet -- so nothing here is verified, and nothing here feeds the
site's own scoring or analytics.

One row per result. The columns that apply depend on the skill; the rest stay
empty. Validation lives in ``scoring.validate_entry``, which is the only place
that knows which columns a skill uses.
"""

from django.conf import settings
from django.db import models

from apps.common.models import TimeStampedModel


class TrackSkill(models.TextChoices):
    READING = "reading", "Reading"
    LISTENING = "listening", "Listening"
    WRITING = "writing", "Writing"
    SPEAKING = "speaking", "Speaking"
    GRAMMAR = "grammar", "Grammar"


class TrackEntry(TimeStampedModel):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="track_entries"
    )
    # Set by the app when an entry is made offline and sent later, so a retry
    # after a dropped response does not log the same result twice.
    client_id = models.CharField(max_length=64, blank=True, default="")

    skill = models.CharField(max_length=12, choices=TrackSkill.choices)
    date = models.DateField(help_text="The student's own calendar day for this result.")
    title = models.CharField(
        max_length=200, blank=True, help_text="Source, e.g. Cambridge 18 Test 2."
    )
    minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    comment = models.TextField(blank=True)

    # Reading, listening, grammar.
    correct = models.PositiveSmallIntegerField(null=True, blank=True)
    total = models.PositiveSmallIntegerField(null=True, blank=True)

    # Reading: academic/general. Writing task 1: academic/general.
    module = models.CharField(max_length=10, blank=True)
    # Writing: task1/task2. Speaking: part1/part2/part3/full.
    task = models.CharField(max_length=10, blank=True)
    # Grammar topic, speaking topic.
    topic = models.CharField(max_length=200, blank=True)

    # Writing and speaking: the overall band given or computed from criteria.
    # Reading and listening: the estimated band of a 40-question result.
    band = models.DecimalField(max_digits=3, decimal_places=1, null=True, blank=True)
    # Writing/speaking criteria bands as strings, e.g. {"ta": "6.5", "cc": "6.0"}.
    criteria = models.JSONField(default=dict, blank=True)
    word_count = models.PositiveSmallIntegerField(null=True, blank=True)
    # self / teacher / ai
    scored_by = models.CharField(max_length=10, blank=True)

    class Meta:
        ordering = ("-date", "-created_at", "-id")
        indexes = [models.Index(fields=["user", "date"], name="track_user_date")]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "client_id"],
                condition=~models.Q(client_id=""),
                name="track_unique_client_id",
            ),
        ]
        verbose_name = "track entry"
        verbose_name_plural = "track entries"

    def __str__(self):
        return f"{self.user_id} {self.skill} {self.date}"

    @property
    def pct(self) -> float | None:
        if self.correct is None or not self.total:
            return None
        return round(self.correct / self.total * 100, 1)
