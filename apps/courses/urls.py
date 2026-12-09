from django.urls import path

from . import views

urlpatterns = [
    path("", views.overview, name="course-overview"),
    path("status/", views.status_view, name="course-status"),
    path("block/", views.block_view, name="course-block"),
    path("units/<int:order>/", views.unit_view, name="course-unit"),
    path("units/<int:order>/start/", views.start, name="course-unit-start"),
    path("units/<int:order>/reading/", views.reading_submit, name="course-reading"),
    path("units/<int:order>/words/done/", views.words_done, name="course-words-done"),
    path("units/<int:order>/exercises/", views.exercises, name="course-exercises"),
    path("units/<int:order>/listening/play/", views.listening_play, name="course-listening-play"),
    path("units/<int:order>/listening/", views.listening_submit, name="course-listening"),
]
