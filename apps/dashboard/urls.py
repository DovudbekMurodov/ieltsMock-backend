from django.urls import path

from apps.courses import dashboard_views as cv

from . import analytics_views as an
from . import audio_views as av
from . import content_editors as ce
from . import editor, export_views, log_views, views
from . import folder_views as fv
from . import grading_views as gv
from . import staff_views as sv

app_name = "dashboard"

urlpatterns = [
    path("login/", views.login, name="login"),
    path("activity/", log_views.activity_log, name="activity-log"),
    path("logout/", views.logout, name="logout"),
    path("", views.overview, name="overview"),
    path("tests/", views.test_list, name="test-list"),
    path("listening/", views.listening_list, name="listening-list"),
    path("tests/new/", editor.test_create, name="test-create"),
    path("tests/import/", editor.test_import, name="test-import"),
    path("tests/import/template/", editor.test_import_template, name="test-import-template"),
    path("tests/<int:pk>/", editor.test_edit, name="test-edit"),
    path("tests/<int:pk>/preview/", editor.test_preview, name="test-preview"),
    path("tests/<int:pk>/publish/", editor.test_publish, name="test-publish"),
    path("tests/<int:pk>/unpublish/", editor.test_unpublish, name="test-unpublish"),
    path("papers/<str:kind>/<str:key>/", export_views.paper_preview, name="paper-preview"),
    path("papers/<str:kind>/<str:key>/export/", export_views.paper_export, name="paper-export"),
    path("audio/", av.audio_library, name="audio-library"),
    path("audio/upload/", av.audio_upload, name="audio-upload"),
    path("audio/<int:pk>/delete/", av.audio_delete, name="audio-delete"),
    # Folders. Names keep the test-/writing-/speaking-/hx- prefixes that the
    # dashboard section map files under Content.
    path("tests/folders/<str:key>/", fv.folder_detail, {"skill": "reading"}, name="test-folder"),
    path(
        "listening/folders/<str:key>/",
        fv.folder_detail,
        {"skill": "listening"},
        name="test-folder-listening",
    ),
    path(
        "writing/folders/<str:key>/", fv.folder_detail, {"skill": "writing"}, name="writing-folder"
    ),
    path(
        "speaking/folders/<str:key>/",
        fv.folder_detail,
        {"skill": "speaking"},
        name="speaking-folder",
    ),
    path("hx/folders/new/<str:skill>/", fv.folder_create, name="hx-folder-create"),
    path("hx/folders/move/<str:skill>/", fv.items_move, name="hx-folder-items-move"),
    path("hx/folders/<int:pk>/rename/", fv.folder_rename, name="hx-folder-rename"),
    path(
        "hx/folders/<int:pk>/reorder/<str:direction>/",
        fv.folder_reorder,
        name="hx-folder-reorder",
    ),
    path("hx/folders/<int:pk>/delete/", fv.folder_delete, name="hx-folder-delete"),
    path("hx/folders/<int:pk>/visibility/", fv.folder_visibility, name="hx-folder-visibility"),
    path("hx/folders/<int:pk>/access/", fv.access_add, name="hx-folder-access-add"),
    path(
        "hx/folders/<int:pk>/access/<int:user_pk>/remove/",
        fv.access_remove,
        name="hx-folder-access-remove",
    ),
    path("hx/folders/<int:pk>/users/", fv.user_search, name="hx-folder-user-search"),
    path("writing/", views.writing_list, name="writing-list"),
    path("writing/new/", ce.writing_create, name="writing-create"),
    path("writing/<slug:slug>/", ce.writing_edit, name="writing-edit"),
    path("speaking/", views.speaking_list, name="speaking-list"),
    path("speaking/new/", ce.speaking_create, name="speaking-create"),
    path("speaking/<slug:slug>/", ce.speaking_edit, name="speaking-edit"),
    path("vocabulary/", views.vocabulary_list, name="vocabulary-list"),
    path("vocabulary/new/", ce.vocabulary_create, name="vocabulary-create"),
    path("vocabulary/<slug:slug>/", ce.vocabulary_edit, name="vocabulary-edit"),
    path("vocabulary/<slug:slug>/publish/", ce.vocabulary_publish, name="vocabulary-publish"),
    path("grading/", gv.grading_queue, name="grading-queue"),
    path("grading/<int:pk>/", gv.grade_submission, name="grade-submission"),
    path("grading/<int:pk>/return/", gv.return_to_draft, name="grading-return"),
    path("speaking-sessions/", gv.speaking_sessions, name="speaking-sessions"),
    path("students/", views.user_list, name="user-list"),
    path("students/<int:pk>/", views.user_detail, name="user-detail"),
    path("students/<int:pk>/course/", cv.course_access, name="course-access"),
    path("attempts/", views.attempt_list, name="attempt-list"),
    path("staff/", sv.staff_list, name="staff-list"),
    path("staff/new/", sv.staff_create, name="staff-create"),
    path("staff/<int:pk>/", sv.staff_detail, name="staff-detail"),
    path("staff/<int:pk>/password/", sv.staff_password, name="staff-password"),
    path("staff/<int:pk>/delete/", sv.staff_delete, name="staff-delete"),
    path("account/", sv.account, name="account"),

    path("course/", cv.course_panel, name="course-panel"),
    path("course/live/", cv.course_live, name="course-live"),
    path("course/export.csv", cv.course_export, name="course-export"),
    path("course/import/", cv.course_import, name="course-import"),
    path("course/students/<int:pk>/", cv.course_student, name="course-student"),
    path("course/students/<int:pk>/unblock/", cv.course_unblock, name="course-unblock"),
    path(
        "course/students/<int:pk>/reset-password/",
        cv.course_reset_password,
        name="course-reset-password",
    ),
    path(
        "course/students/<int:pk>/reset-progress/",
        cv.course_reset_progress,
        name="course-reset-progress",
    ),
    path("course/students/<int:pk>/revoke/", cv.course_revoke, name="course-revoke"),
    path("attempts/<int:pk>/", views.attempt_detail, name="attempt-detail"),
    path("analytics/", an.analytics_overview, name="analytics"),
    path("analytics/questions/", an.question_analysis, name="question-analysis"),
    path("analytics/tests/<slug:slug>/", an.test_analytics, name="test-analytics"),
    path("band-scales/", views.band_scale_list, name="band-scale-list"),
    path("band-scales/<int:pk>/rows/", views.band_scale_row_update, name="band-scale-rows"),
    # Fragment endpoints live under /hx/ so it is obvious at a glance which
    # URLs return partials rather than pages.
    path("hx/tests/<int:pk>/meta/", editor.test_meta_save, name="hx-test-meta"),
    path("tests/<int:pk>/sections/new/", editor.section_create, name="section-create"),
    path("hx/sections/<int:pk>/", editor.section_detail, name="hx-section"),
    path("hx/sections/<int:pk>/passage/", editor.section_passage, name="hx-passage"),
    path(
        "hx/sections/<int:pk>/passage/preview/",
        editor.section_passage_preview,
        name="hx-passage-preview",
    ),
    path("hx/sections/<int:pk>/groups/", editor.group_create, name="hx-group-create"),
    path("hx/groups/<int:pk>/", editor.group_detail, name="hx-group"),
    path("hx/groups/<int:pk>/questions/", editor.question_create, name="hx-question-create"),
    path("hx/groups/<int:pk>/options/", editor.pool_option_create, name="hx-pool-option-create"),
    path("hx/questions/<int:pk>/", editor.question_detail, name="hx-question"),
    path("hx/questions/<int:pk>/answer/", editor.answer_set, name="hx-answer-set"),
    path("hx/questions/<int:pk>/keys/", editor.answer_key_add, name="hx-key-add"),
    path("hx/keys/<int:pk>/", editor.answer_key_delete, name="hx-key-delete"),
    path("hx/keys/<int:pk>/save/", editor.answer_key_save, name="hx-key-save"),
    path("hx/options/<int:pk>/", editor.option_save, name="hx-option"),
    path("hx/options/<int:pk>/delete/", editor.pool_option_delete, name="hx-pool-option-delete"),
    path("hx/reorder/<str:model>/<int:pk>/", editor.reorder, name="hx-reorder"),
    path("hx/sections/<int:pk>/audio/", av.section_audio_attach, name="hx-section-audio"),
    path(
        "hx/sections/<int:pk>/transcript/",
        av.section_transcript_visibility,
        name="hx-section-transcript",
    ),
    path("hx/vocabulary/<slug:slug>/meta/", ce.vocabulary_meta_save, name="hx-vocab-meta"),
    path("hx/vocabulary/<slug:slug>/words/", ce.word_create, name="hx-word-create"),
    path("hx/vocabulary/<slug:slug>/import/", ce.word_bulk_import, name="hx-word-import"),
    path("hx/words/<int:pk>/", ce.word_detail, name="hx-word"),
    path("hx/writing/<slug:slug>/meta/", ce.writing_save, name="hx-writing-meta"),
    path(
        "hx/writing/<slug:slug>/answers/",
        ce.writing_answer_create,
        name="hx-writing-answer-create",
    ),
    path("hx/writing-answers/<int:pk>/", ce.writing_answer_detail, name="hx-writing-answer"),
    path("hx/speaking/<slug:slug>/meta/", ce.speaking_save, name="hx-speaking-meta"),
    path("hx/speaking/<slug:slug>/cue/", ce.speaking_cue_save, name="hx-speaking-cue"),
    path(
        "hx/speaking/<slug:slug>/items/<int:part>/<str:kind>/",
        ce.speaking_item_create,
        name="hx-speaking-item-create",
    ),
    path("hx/speaking-items/<int:pk>/", ce.speaking_item_detail, name="hx-speaking-item"),
]
