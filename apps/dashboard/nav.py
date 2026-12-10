from django.urls import reverse

from apps.content.enums import Skill
from apps.content.models import AudioAsset, Test
from apps.courses.models import Enrollment, EnrollmentStatus
from apps.speaking.models import SpeakingTopic
from apps.vocabulary.models import VocabularySection
from apps.writing.models import WritingSubmission, WritingTask


def build_nav(request):
    current = request.path

    def item(label, url_name, icon, count=None, alert=False, **kwargs):
        url = reverse(url_name, kwargs=kwargs) if kwargs else reverse(url_name)
        return {
            "label": label,
            "url": url,
            "icon": icon,
            "count": count,
            # A count that needs someone (blocked students), not an inventory.
            "alert": alert,
            # Prefix match so a detail page keeps its section highlighted,
            # except for the overview which would otherwise always match.
            "active": current == url or (url != "/dashboard/" and current.startswith(url)),
        }

    return [
        # Icon names are from apps/dashboard/templatetags/icons.py.
        item("Overview", "dashboard:overview", "layout-dashboard"),
        {"divider": "Content"},
        item(
            "Reading",
            "dashboard:test-list",
            "book-open",
            Test.objects.filter(skill=Skill.READING).count(),
        ),
        item(
            "Listening",
            "dashboard:listening-list",
            "headphones",
            Test.objects.filter(skill=Skill.LISTENING).count(),
        ),
        item("Writing", "dashboard:writing-list", "pen-line", WritingTask.objects.count()),
        item("Speaking", "dashboard:speaking-list", "mic", SpeakingTopic.objects.count()),
        item("Audio", "dashboard:audio-library", "audio-lines", AudioAsset.objects.count()),
        item(
            "Vocabulary",
            "dashboard:vocabulary-list",
            "languages",
            VocabularySection.objects.count(),
        ),
        {"divider": "Marking"},
        item(
            "Grading queue",
            "dashboard:grading-queue",
            "clipboard-check",
            WritingSubmission.objects.filter(status="submitted").count(),
        ),
        item("Speaking sessions", "dashboard:speaking-sessions", "messages-square"),
        {"divider": "Insight"},
        item("Analytics", "dashboard:analytics", "bar-chart-3"),
        item("Question quality", "dashboard:question-analysis", "circle-help"),
        {"divider": "People"},
        item("Students", "dashboard:user-list", "users"),
        item("Attempts", "dashboard:attempt-list", "history"),
        {"divider": "EnglishUp"},
        item(
            "Course panel",
            "dashboard:course-panel",
            "graduation-cap",
            # Blocked students waiting for the teacher, not the class size.
            Enrollment.objects.filter(is_active=True, status=EnrollmentStatus.BLOCKED).count()
            or None,
            alert=True,
        ),
        item("Course import", "dashboard:course-import", "upload"),
        {"divider": "Settings"},
        item("Band scales", "dashboard:band-scale-list", "sliders-horizontal"),
    ]


def page_context(request, **extra):
    return {"nav_items": build_nav(request), **extra}
