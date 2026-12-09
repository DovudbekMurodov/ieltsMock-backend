from django.contrib import admin

from apps.common.caching import bump_content_version

from .models import UserWord, VocabularySection, VocabularyWord, WordFolder
from .publishing import publish_section


class VocabularyWordInline(admin.TabularInline):
    model = VocabularyWord
    extra = 0
    fields = ("order", "headword", "pos", "definition", "example")


@admin.register(VocabularySection)
class VocabularySectionAdmin(admin.ModelAdmin):
    list_display = ("title", "slug", "order", "status", "word_count")
    list_filter = ("status",)
    prepopulated_fields = {"slug": ("title",)}
    inlines = [VocabularyWordInline]
    actions = ["publish"]

    @admin.action(description="Publish — rebuild the public payload")
    def publish(self, request, queryset):
        for section in queryset:
            publish_section(section)
        bump_content_version()
        self.message_user(request, f"Published {queryset.count()} section(s).")

    @admin.display(description="Words")
    def word_count(self, obj):
        return obj.words.count()


@admin.register(VocabularyWord)
class VocabularyWordAdmin(admin.ModelAdmin):
    list_display = ("headword", "pos", "section", "definition")
    list_filter = ("pos", "section")
    search_fields = ("headword", "definition", "example")


# --- student folders -------------------------------------------------------------


class UserWordInline(admin.TabularInline):
    model = UserWord
    extra = 0
    fields = ("order", "term", "translation", "definition", "example", "pos")


@admin.register(WordFolder)
class WordFolderAdmin(admin.ModelAdmin):
    """Student folders. Staff only moderate here: hide a public folder, never edit it."""

    list_display = ("name", "owner", "visibility", "is_hidden", "word_count", "updated_at")
    list_filter = ("visibility", "is_hidden")
    search_fields = ("name", "description", "owner__email")
    raw_id_fields = ("owner", "copied_from")
    inlines = [UserWordInline]
    actions = ["hide", "unhide"]

    @admin.action(description="Hide from other students")
    def hide(self, request, queryset):
        updated = queryset.update(is_hidden=True)
        self.message_user(request, f"Hid {updated} folder(s).")

    @admin.action(description="Unhide")
    def unhide(self, request, queryset):
        updated = queryset.update(is_hidden=False)
        self.message_user(request, f"Unhid {updated} folder(s).")

    @admin.display(description="Words")
    def word_count(self, obj):
        return obj.words.count()
