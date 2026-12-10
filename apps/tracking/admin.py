from django.contrib import admin

from .models import TrackEntry


@admin.register(TrackEntry)
class TrackEntryAdmin(admin.ModelAdmin):
    list_display = ("user", "skill", "date", "title", "correct", "total", "band", "created_at")
    list_filter = ("skill",)
    search_fields = ("user__email", "title", "topic")
    raw_id_fields = ("user",)
    date_hierarchy = "date"
