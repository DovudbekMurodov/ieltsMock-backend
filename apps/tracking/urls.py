from django.urls import path

from . import views

urlpatterns = [
    path("entries/", views.entries, name="track-entries"),
    path("entries/<int:pk>/", views.entry_detail, name="track-entry"),
    path("days/", views.days, name="track-days"),
    path("summary/", views.summary, name="track-summary"),
]
