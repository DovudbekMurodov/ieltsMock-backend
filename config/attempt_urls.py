from django.urls import path

from apps.attempts import share_views, views

app_name = "attempts"

urlpatterns = [
    path("", views.start, name="start"),
    path("mine/", views.my_attempts, name="mine"),
    path("claim/", views.claim, name="claim"),
    path("<int:pk>/answers/", views.save, name="save"),
    path("<int:pk>/submit/", views.submit, name="submit"),
    path("<int:pk>/review/", views.review, name="review"),
    path("<int:pk>/share/", share_views.share, name="share"),
    path(
        "<int:pk>/share/viewers/<int:user_id>/",
        share_views.share_viewer,
        name="share-viewer",
    ),
    path("shared/<str:token>/", share_views.open_shared, name="shared"),
]
