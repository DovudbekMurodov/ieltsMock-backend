from django.urls import reverse

from apps.courses.models import Enrollment, EnrollmentStatus
from apps.writing.models import WritingSubmission

from .permissions import can_open, section_for

# A sidebar entry owns one or more pages. Pages after the first have no entry
# of their own and appear as tabs on the entry's pages; their URLs are
# unchanged. Each user sees the entry if they may open any of its pages, and
# it links to the first one they may open.
SECTIONS = {
    "listening": [
        ("Tests", "dashboard:listening-list"),
        ("Audio library", "dashboard:audio-library"),
    ],
    "grading": [
        ("Writing queue", "dashboard:grading-queue"),
        ("Speaking sessions", "dashboard:speaking-sessions"),
        ("Band scales", "dashboard:band-scale-list"),
    ],
    "analytics": [
        ("Usage", "dashboard:analytics"),
        ("Question quality", "dashboard:question-analysis"),
    ],
    "users": [
        ("Students", "dashboard:user-list"),
        ("Attempts", "dashboard:attempt-list"),
        ("Staff", "dashboard:staff-list"),
    ],
}


def _under(current, url):
    # Prefix match so a detail page keeps its section highlighted, except for
    # the overview, which would otherwise match everything.
    return current == url or (url != "/dashboard/" and current.startswith(url))


def _allowed(user, url_name):
    return can_open(user, section_for(url_name.split(":", 1)[1]))


def build_nav(request):
    current = request.path
    user = request.user

    def item(label, pages, icon, count=None):
        if isinstance(pages, str):
            pages = [(label, pages)]
        names = [name for _, name in pages if _allowed(user, name)]
        if not names:
            return None
        urls = [reverse(name) for _, name in pages]
        return {
            "label": label,
            "url": reverse(names[0]),
            "icon": icon,
            # Only counts that ask someone to act; inventories live on the pages.
            "count": count() if count else None,
            "active": any(_under(current, u) for u in urls),
        }

    def blocked():
        return Enrollment.objects.filter(is_active=True, status=EnrollmentStatus.BLOCKED).count()

    def waiting():
        return WritingSubmission.objects.filter(status="submitted").count()

    # Icon names are from apps/dashboard/templatetags/icons.py.
    groups = [
        (None, [item("Overview", "dashboard:overview", "layout-dashboard")]),
        (
            "People",
            [
                item("Users", SECTIONS["users"], "users"),
                item("EnglishUp course", "dashboard:course-panel", "graduation-cap", blocked),
                item("Faoliyat log", "dashboard:activity-log", "scroll-text"),
            ],
        ),
        (
            "Content",
            [
                item("Reading", "dashboard:test-list", "book-open"),
                item("Listening", SECTIONS["listening"], "headphones"),
                item("Writing", "dashboard:writing-list", "pen-line"),
                item("Speaking", "dashboard:speaking-list", "mic"),
                item("Vocabulary", "dashboard:vocabulary-list", "languages"),
            ],
        ),
        ("Marking", [item("Grading", SECTIONS["grading"], "clipboard-check", waiting)]),
        ("Insight", [item("Analytics", SECTIONS["analytics"], "bar-chart-3")]),
    ]
    nav = []
    for heading, items in groups:
        items = [i for i in items if i]
        if not items:
            continue
        if heading:
            nav.append({"divider": heading})
        nav.extend(items)
    return nav


def build_tabs(request):
    current = request.path
    for pages in SECTIONS.values():
        tabs = [
            {"label": label, "url": reverse(name), "active": _under(current, reverse(name))}
            for label, name in pages
            if _allowed(request.user, name)
        ]
        if any(tab["active"] for tab in tabs):
            # A lone tab is just a heading the page already has.
            return tabs if len(tabs) > 1 else []
    return []


def page_context(request, **extra):
    return {"nav_items": build_nav(request), "section_tabs": build_tabs(request), **extra}
