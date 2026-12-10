from django.contrib import admin

from .models import LoginRequest, TelegramAccount


@admin.register(TelegramAccount)
class TelegramAccountAdmin(admin.ModelAdmin):
    list_display = ("telegram_id", "username", "user", "linked_at")
    search_fields = ("username", "user__email", "first_name", "last_name")
    raw_id_fields = ("user",)


@admin.register(LoginRequest)
class LoginRequestAdmin(admin.ModelAdmin):
    list_display = ("id", "purpose", "status", "telegram_id", "created_at", "expires_at")
    list_filter = ("purpose", "status")
    readonly_fields = [f.name for f in LoginRequest._meta.fields]
