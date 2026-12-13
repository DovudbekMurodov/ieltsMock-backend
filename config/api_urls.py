"""Public v1 API routes."""

from django.urls import include, path

from apps.analytics import progress_views as analytics_progress
from apps.analytics import usage_views as test_usage
from apps.analytics import views as analytics_views
from apps.content import views as content_views
from apps.speaking import session_views as speaking_sessions
from apps.speaking import views as speaking_views
from apps.telegram_auth import views as telegram_views
from apps.vocabulary import folder_views
from apps.vocabulary import review_views as srs_views
from apps.vocabulary import stats_views as vocab_stats
from apps.vocabulary import views as vocabulary_views
from apps.writing import submission_views as writing_submissions
from apps.writing import views as writing_views

app_name = "api"

urlpatterns = [
    # Before "auth/" so its include does not have to know about Telegram.
    path("auth/telegram/", include("apps.telegram_auth.urls")),
    path("auth/", include("config.auth_urls")),
    path("telegram/webhook/", telegram_views.webhook, name="telegram-webhook"),
    path("attempts/", include("config.attempt_urls")),
    path("course/", include("apps.courses.urls")),
    path("events/", analytics_views.record_event, name="event-record"),
    path("me/progress/", analytics_progress.my_progress, name="my-progress"),
    path("track/", include("apps.tracking.urls")),
    path("tests/", content_views.test_list, name="test-list"),
    path("tests/<slug:slug>/", content_views.test_detail, name="test-detail"),
    path("tests/<slug:slug>/stats/", test_usage.test_stats, name="test-stats"),
    path("tests/<slug:slug>/view/", test_usage.test_view, name="test-view"),
    path("writing/", writing_views.task_list, name="writing-list"),
    path("writing/submissions/", writing_submissions.start, name="writing-start"),
    path("writing/submissions/mine/", writing_submissions.mine, name="writing-mine"),
    path("writing/submissions/<int:pk>/", writing_submissions.save, name="writing-save"),
    path(
        "writing/submissions/<int:pk>/submit/",
        writing_submissions.submit,
        name="writing-submit",
    ),
    path(
        "writing/submissions/<int:pk>/model-answer/",
        writing_submissions.model_answer,
        name="writing-model-answer",
    ),
    path(
        "writing/submissions/<int:pk>/evaluate/",
        writing_submissions.evaluate,
        name="writing-evaluate",
    ),
    path("writing/<slug:slug>/", writing_views.task_detail, name="writing-detail"),
    path("speaking/", speaking_views.topic_list, name="speaking-list"),
    path("speaking/sessions/", speaking_sessions.start, name="speaking-session-start"),
    path("speaking/sessions/mine/", speaking_sessions.mine, name="speaking-session-mine"),
    path(
        "speaking/sessions/<int:pk>/", speaking_sessions.update, name="speaking-session-update"
    ),
    path("speaking/<slug:slug>/", speaking_views.topic_detail, name="speaking-detail"),
    path("vocabulary/", vocabulary_views.section_list, name="vocabulary-list"),
    path("vocabulary/srs/due/", srs_views.due_queue, name="srs-due"),
    path("vocabulary/srs/rate/", srs_views.rate, name="srs-rate"),
    path("vocabulary/srs/import/", srs_views.import_state, name="srs-import"),
    # Folder routes sit before the section slug route, which would otherwise
    # swallow "vocabulary/folders/".
    path("vocabulary/folders/", folder_views.my_folders, name="word-folders"),
    path("vocabulary/folders/public/", folder_views.public_folders, name="word-folders-public"),
    path("vocabulary/folders/<int:pk>/", folder_views.folder_detail, name="word-folder"),
    path("vocabulary/folders/<int:pk>/copy/", folder_views.copy_folder, name="word-folder-copy"),
    path("vocabulary/folders/<int:pk>/words/", folder_views.add_word, name="word-folder-words"),
    path(
        "vocabulary/folders/<int:pk>/words/bulk/",
        folder_views.bulk_add_words,
        name="word-folder-words-bulk",
    ),
    path(
        "vocabulary/folders/<int:pk>/words/<int:word_pk>/",
        folder_views.word_detail,
        name="word-folder-word",
    ),
    # Also before the slug route, for the same reason.
    path("vocabulary/card-results/", vocab_stats.card_results, name="vocab-card-results"),
    path("vocabulary/stats/", vocab_stats.stats, name="vocab-stats"),
    path("vocabulary/mistakes/", vocab_stats.mistakes, name="vocab-mistakes"),
    path(
        "vocabulary/mistakes/learned/",
        vocab_stats.mistake_learned,
        name="vocab-mistake-learned",
    ),
    path("vocabulary/<slug:slug>/", vocabulary_views.section_detail, name="vocabulary-detail"),
]
