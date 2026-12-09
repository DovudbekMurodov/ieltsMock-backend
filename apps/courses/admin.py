from django.contrib import admin

from .models import (
    BlockEvent,
    Enrollment,
    Level,
    Listening,
    ListeningItem,
    Question,
    Reading,
    StageAttempt,
    Unit,
    UnitProgress,
    Word,
)


@admin.register(Level)
class LevelAdmin(admin.ModelAdmin):
    list_display = ("code", "title", "is_active", "order")
    list_editable = ("is_active", "order")


class ReadingInline(admin.StackedInline):
    model = Reading
    extra = 0


class QuestionInline(admin.TabularInline):
    model = Question
    extra = 0
    fields = ("order", "kind", "prompt", "options", "answer")


class WordInline(admin.TabularInline):
    model = Word
    extra = 0
    fields = ("order", "en", "uz", "ru", "synonym", "example")


@admin.register(Unit)
class UnitAdmin(admin.ModelAdmin):
    list_display = ("__str__", "level", "order", "topic", "topic_uz", "has_audio")
    list_filter = ("level",)
    inlines = [ReadingInline, QuestionInline, WordInline]

    @admin.display(boolean=True, description="Audio")
    def has_audio(self, unit):
        listening = getattr(unit, "listening", None)
        return bool(listening and listening.audio_id)


class ListeningItemInline(admin.TabularInline):
    model = ListeningItem
    extra = 0


@admin.register(Listening)
class ListeningAdmin(admin.ModelAdmin):
    list_display = ("title", "unit", "audio")
    list_filter = ("unit__level",)
    autocomplete_fields = ()
    raw_id_fields = ("audio",)
    inlines = [ListeningItemInline]


@admin.register(Enrollment)
class EnrollmentAdmin(admin.ModelAdmin):
    list_display = (
        "user",
        "level",
        "is_active",
        "focus_mode",
        "status",
        "leaves_count",
        "last_seen",
    )
    list_filter = ("level", "is_active", "status")
    search_fields = ("user__email", "user__first_name", "user__last_name")
    raw_id_fields = ("user", "granted_by")


@admin.register(UnitProgress)
class UnitProgressAdmin(admin.ModelAdmin):
    list_display = ("user", "unit", "stage", "reading_score", "vocab_best", "listening_score")
    list_filter = ("unit__level", "stage")
    search_fields = ("user__email",)
    raw_id_fields = ("user",)


@admin.register(StageAttempt)
class StageAttemptAdmin(admin.ModelAdmin):
    list_display = ("user", "unit", "stage", "score", "max_score", "created_at")
    list_filter = ("stage",)
    raw_id_fields = ("user",)


@admin.register(BlockEvent)
class BlockEventAdmin(admin.ModelAdmin):
    list_display = ("user", "unit", "stage", "reason", "created_at", "unblocked_at")
    raw_id_fields = ("user", "unblocked_by")
