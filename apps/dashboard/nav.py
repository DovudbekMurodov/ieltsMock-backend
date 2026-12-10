from django.urls import reverse

from apps.courses.models import Enrollment, EnrollmentStatus
from apps.writing.models import WritingSubmission

# Pages that no longer have their own sidebar entry, mapped to the entry
# that owns them (and shows them as a tab). Their URLs are unchanged.
CHILD_PAGES = {
    "dashboard:listening-list": ["dashboard:audio-library"],
    "dashboard:grading-queue": ["dashboard:speaking-sessions", "dashboard:band-scale-list"],
    "dashboard:analytics": ["dashboard:question-analysis"],
    "dashboard:user-list": ["dashboard:attempt-list"],
    "dashboard:course-panel": [],
}

# Tabs shown on top of a section's list pages, so folded-in pages stay one
# click away.
SECTION_TABS = [
    [
        ("Tests", "dashboard:listening-list"),
        ("Audio library", "dashboard:audio-library"),
    ],
    [
        ("Writing queue", "dashboard:grading-queue"),
        ("Speaking sessions", "dashboard:speaking-sessions"),
        ("Band scales", "dashboard:band-scale-list"),
    ],
    [
        ("Usage", "dashboard:analytics"),
        ("Question quality", "dashboard:question-analysis"),
    ],
    [
        ("Students", "dashboard:user-list"),
        ("Attempts", "dashboard:attempt-list"),
    ],
]


def _under(current, url):
    # Prefix match so a detail page keeps its section highlighted, except for
    # the overview, which would otherwise match everything.
    return current == url or (url != "/dashboard/" and current.startswith(url))


def build_nav(request):
    current = request.path

    def item(label, url_name, icon, count=None):
        url = reverse(url_name)
        urls = [url, *(reverse(name) for name in CHILD_PAGES.get(url_name, []))]
        return {
            "label": label,
            "url": url,
            "icon": icon,
            # Only counts that ask someone to act; inventories live on the pages.
            "count": count or None,
            "active": any(_under(current, u) for u in urls),
        }

    blocked = Enrollment.objects.filter(is_active=True, status=EnrollmentStatus.BLOCKED).count()
    waiting = WritingSubmission.objects.filter(status="submitted").count()

    # Icon names are from apps/dashboard/templatetags/icons.py.
    return [
        item("Overview", "dashboard:overview", "layout-dashboard"),
        {"divider": "Students"},
        item("Students", "dashboard:user-list", "users"),
        item("EnglishUp course", "dashboard:course-panel", "graduation-cap", blocked),
        {"divider": "Content"},
        item("Reading", "dashboard:test-list", "book-open"),
        item("Listening", "dashboard:listening-list", "headphones"),
        item("Writing", "dashboard:writing-list", "pen-line"),
        item("Speaking", "dashboard:speaking-list", "mic"),
        item("Vocabulary", "dashboard:vocabulary-list", "languages"),
        {"divider": "Marking"},
        item("Grading", "dashboard:grading-queue", "clipboard-check", waiting),
        {"divider": "Insight"},
        item("Analytics", "dashboard:analytics", "bar-chart-3"),
    ]


def build_tabs(request):
    current = request.path
    for group in SECTION_TABS:
        tabs = [
            {"label": label, "url": reverse(name), "active": current == reverse(name)}
            for label, name in group
        ]
        if any(tab["active"] for tab in tabs):
            return tabs
    return []


def page_context(request, **extra):
    return {"nav_items": build_nav(request), "section_tabs": build_tabs(request), **extra}
