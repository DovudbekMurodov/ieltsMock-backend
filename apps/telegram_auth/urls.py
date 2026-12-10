from django.urls import path

from . import views

app_name = "telegram"

urlpatterns = [
    path("config/", views.config, name="config"),
    path("start/", views.start, name="start"),
    path("status/<uuid:request_id>/", views.request_status, name="status"),
    path("link/", views.link, name="link"),
]
