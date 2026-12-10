"""Staff activity log: every create, update and delete a staff member makes.

How it works
------------
``AuditMiddleware`` remembers the current request in a context variable.
Model signals (pre_save / post_save / pre_delete) on the models listed in
``TRACKED`` look at ``request.user`` *at the moment of the write* -- by then DRF
has authenticated API requests too -- and do nothing unless that user is staff.
Students therefore never produce an entry, whatever they touch.

Changes are buffered per request and grouped by their *root* object: editing a
question, its options and its answer keys is one "updated" entry on the test,
with a field-level diff. After the response is built the buffer is written with
a single ``bulk_create``; a request that fails with a 5xx writes nothing.

Signals miss ``QuerySet.update()`` and ``bulk_*``. The few staff views that use
them call :func:`note` (or wrap a loop in :func:`bulk`) to describe the change
in one entry with a count.

Signals were chosen over a decorator on every view because they also catch
writes made by helpers, forms and the API, and a new view is covered without
anyone remembering to add a decorator.
"""

import contextvars
import hashlib
import json
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from django.apps import apps
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.db.models.signals import post_save, pre_delete, pre_save
from django.utils.functional import LazyObject

from apps.accounts.models import DashboardSection as S
from apps.accounts.models import StaffAuditAction as A
from apps.accounts.models import StaffAuditEvent

_request = contextvars.ContextVar("audit_request", default=None)
_buffer = contextvars.ContextVar("audit_buffer", default=None)
_bulk = contextvars.ContextVar("audit_bulk", default=None)
_memo = contextvars.ContextVar("audit_memo", default=None)

# Never shown, whatever the model: the value is replaced by "changed".
SECRET_WORDS = ("password", "secret", "token", "api_key", "apikey", "otp", "session")
IGNORED_FIELDS = {
    "id",
    "created_at",
    "updated_at",
    "last_login",
    "published_payload",
    "payload_etag",
    "version",
    "last_seen",
    "doing",
}
TEXT_LIMIT = 160
CHILD_DIFF_LIMIT = 30


@dataclass(frozen=True)
class Spec:
    section: str | None
    # Attribute path from this model to its root object; empty = it is a root.
    parent: tuple = ()
    # Only log writes made through the dashboard (the same model is also written
    # by staff using the student app for themselves, which is not admin work).
    dashboard_only: bool = False
    status_field: str | None = None


TRACKED = {
    # Tests and their pieces roll up into the test.
    "content.Test": Spec(S.CONTENT, status_field="status"),
    "content.Section": Spec(S.CONTENT, ("test",)),
    "content.Block": Spec(S.CONTENT, ("section", "test")),
    "content.QuestionGroup": Spec(S.CONTENT, ("section", "test")),
    "content.Question": Spec(S.CONTENT, ("test",)),
    "content.Option": Spec(S.CONTENT, ("group", "section", "test")),
    "content.AnswerKey": Spec(S.CONTENT, ("question", "test")),
    "content.AudioAsset": Spec(S.CONTENT),
    "content.Pack": Spec(S.CONTENT),
    "content.PackAccess": Spec(S.CONTENT, ("pack",)),
    "writing.WritingTask": Spec(S.CONTENT, status_field="status"),
    "writing.WritingModelAnswer": Spec(S.CONTENT, ("task",)),
    "speaking.SpeakingTopic": Spec(S.CONTENT, status_field="status"),
    "speaking.SpeakingCueCard": Spec(S.CONTENT, ("topic",)),
    "speaking.SpeakingItem": Spec(S.CONTENT, ("topic",)),
    "vocabulary.VocabularySection": Spec(S.CONTENT, status_field="status"),
    "vocabulary.VocabularyWord": Spec(S.CONTENT, ("section",)),
    "vocabulary.WordFolder": Spec(S.CONTENT, dashboard_only=True),
    # EnglishUp content.
    "courses.Level": Spec(S.COURSE),
    "courses.Unit": Spec(S.COURSE),
    "courses.Reading": Spec(S.COURSE, ("unit",)),
    "courses.Question": Spec(S.COURSE, ("unit",)),
    "courses.Word": Spec(S.COURSE, ("unit",)),
    "courses.Listening": Spec(S.COURSE, ("unit",)),
    "courses.ListeningItem": Spec(S.COURSE, ("listening", "unit")),
    # A student's enrolment and progress roll up into the student.
    "courses.Enrollment": Spec(S.COURSE, ("user",), dashboard_only=True),
    "courses.UnitProgress": Spec(S.COURSE, ("user",), dashboard_only=True),
    "courses.StageAttempt": Spec(S.COURSE, ("user",), dashboard_only=True),
    "courses.BlockEvent": Spec(S.COURSE, ("user",), dashboard_only=True),
    "courses.ExerciseSet": Spec(S.COURSE, ("user",), dashboard_only=True),
    # People. The section of a user entry is decided per account (staff/student).
    "accounts.User": Spec(None, dashboard_only=True),
    "accounts.StaffAccess": Spec(S.STAFF, ("user",)),
    # Grading and settings.
    "writing.WritingSubmission": Spec(S.GRADING, dashboard_only=True),
    "writing.WritingFeedback": Spec(S.GRADING, ("submission",), dashboard_only=True),
    "grading.BandScale": Spec(S.SETTINGS),
    "grading.BandScaleRow": Spec(S.SETTINGS, ("scale",)),
}

# Root model -> how to link to it from the log. (url name, attribute for the arg)
LINKS = {
    "content.Test": ("dashboard:test-edit", "pk"),
    "writing.WritingTask": ("dashboard:writing-edit", "slug"),
    "speaking.SpeakingTopic": ("dashboard:speaking-edit", "slug"),
    "vocabulary.VocabularySection": ("dashboard:vocabulary-edit", "slug"),
    "grading.BandScale": ("dashboard:band-scale-rows", "pk"),
    "writing.WritingSubmission": ("dashboard:grade-submission", "pk"),
}

PRIORITY = {
    A.DELETED: 6,
    A.CREATED: 5,
    A.PASSWORD: 4,
    A.ACTIVATED: 4,
    A.DEACTIVATED: 4,
    A.ROLE: 4,
    A.PUBLISHED: 4,
    A.UNPUBLISHED: 4,
    A.PERMISSION: 3,
    A.UPDATED: 1,
}


# --- request context ----------------------------------------------------------------


@contextmanager
def request_scope(request):
    """Buffer tracked writes made while handling ``request``; flush on success."""
    tokens = (_request.set(request), _buffer.set({}), _memo.set({}))
    try:
        yield
        flush()
    finally:
        _memo.reset(tokens[2])
        _buffer.reset(tokens[1])
        _request.reset(tokens[0])


class AuditMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        with request_scope(request) as _scope:
            response = self.get_response(request)
            if response.status_code >= 500:
                _buffer.get().clear()  # the change did not go through
            return response


def current_actor():
    """The staff user behind the current request, or None."""
    request = _request.get()
    if request is None:
        return None
    user = getattr(request, "user", None)
    if user is None or not getattr(user, "is_authenticated", False) or not user.is_staff:
        return None
    return user


def _in_dashboard():
    request = _request.get()
    match = getattr(request, "resolver_match", None)
    return bool(match and match.namespace == "dashboard")


def _client():
    request = _request.get()
    if request is None:
        return None, ""
    meta = request.META
    forwarded = meta.get("HTTP_X_FORWARDED_FOR", "").split(",")[0].strip()
    ip = forwarded or meta.get("REMOTE_ADDR") or None
    return ip, meta.get("HTTP_USER_AGENT", "")[:300]


# --- values --------------------------------------------------------------------------


def _real(obj):
    """Unwrap request.user (a SimpleLazyObject) into the model instance."""
    if isinstance(obj, LazyObject):
        obj.pk  # noqa: B018 - force evaluation
        return obj._wrapped
    return obj


def is_secret(name):
    name = name.lower()
    return any(word in name for word in SECRET_WORDS)


def clean(value):
    """JSON-safe, short. Long text keeps a preview and a hash of the full value."""
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if hasattr(value, "name") and hasattr(value, "storage"):  # FieldFile
        return value.name or None
    if isinstance(value, dict | list):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    value = str(value)
    if len(value) <= TEXT_LIMIT:
        return value
    digest = hashlib.sha256(value.encode()).hexdigest()[:12]
    return f"{value[: TEXT_LIMIT - 40]}… [{len(value)} chars, sha256 {digest}]"


def _fields(model):
    return [
        f
        for f in model._meta.concrete_fields
        if f.name not in IGNORED_FIELDS and not getattr(f, "auto_now", False)
    ]


def snapshot(instance):
    return {f.attname: f.value_from_object(instance) for f in _fields(type(instance))}


def _is_folder(model):
    return model._meta.label == "content.Pack"


def _folder_title(pk):
    if pk is None:
        return None
    from apps.content.models import Pack

    title = Pack.objects.filter(pk=pk).values_list("title", flat=True).first()
    return f"{title} (#{pk})" if title else f"#{pk}"


def diff(model, before, after):
    changes = {}
    for f in _fields(model):
        old, new = before.get(f.attname), after.get(f.attname)
        if hasattr(old, "name") and hasattr(old, "storage"):
            old = old.name
        if hasattr(new, "name") and hasattr(new, "storage"):
            new = new.name
        if f.get_internal_type() in ("FileField", "ImageField"):
            old, new = old or None, new or None
        if old == new:
            continue
        if f.is_relation and f.related_model is not None and _is_folder(f.related_model):
            # "Pack 1 → Pack 2" reads better in the log than two ids.
            old, new = _folder_title(old), _folder_title(new)
        if is_secret(f.name):
            changes[f.name] = ["•••", "changed"]
        else:
            changes[f.name] = [clean(old), clean(new)]
    return changes


# --- roots ----------------------------------------------------------------------------


def _label(model):
    return model._meta.label


def _resolve_root(instance, spec):
    """Walk the parent path, fetching each parent at most once per request.

    A cascade delete of a test sends pre_delete for every option and answer
    key; the memo keeps that to one query per distinct question, not per row.
    """
    memo = _memo.get()
    obj = instance
    for attr in spec.parent:
        fk = obj._meta.get_field(attr)
        key = (_label(fk.related_model), getattr(obj, fk.attname))
        if key[1] is None:
            return None
        if memo is not None and key in memo:
            obj = memo[key]
        else:
            obj = getattr(obj, attr)
            if memo is not None:
                memo[key] = obj
    return obj


def _section_for(root, spec):
    if _label(type(root)) == "accounts.User":
        return S.STAFF if root.is_staff else S.STUDENTS
    return spec.section or ""


def _display(obj):
    return str(obj)[:200]


@dataclass
class Pending:
    root_type: str
    root_id: str
    label: str
    section: str
    target: object = None
    target_email: str = ""
    action: str = A.UPDATED
    fields: dict = field(default_factory=dict)
    children: dict = field(default_factory=dict)
    explicit: list = field(default_factory=list)
    count: int | None = None
    detail: str = ""

    def bump(self, action):
        if PRIORITY.get(action, 2) > PRIORITY.get(self.action, 2):
            self.action = action

    def child(self, name, kind, n=1):
        entry = self.children.setdefault(name, {})
        entry[kind] = entry.get(kind, 0) + n


def _pk(obj):
    # Django clears pk on the instance after delete(); pre_delete stashed it.
    return obj.pk if obj.pk is not None else getattr(obj, "_audit_pk", None)


def _pending(root, spec):
    buffer = _buffer.get()
    key = (_label(type(root)), str(_pk(root)))
    if key not in buffer:
        buffer[key] = _standalone(root, spec, None)
    return buffer[key]


def _active_spec(sender):
    """The spec for a write that should be logged right now, else None."""
    if _buffer.get() is None:
        return None
    spec = TRACKED.get(_label(sender))
    if spec is None or current_actor() is None:
        return None
    if spec.dashboard_only and not _in_dashboard():
        return None
    return spec


# --- signal handlers ---------------------------------------------------------------------


def _on_pre_save(sender, instance, raw=False, update_fields=None, **kwargs):
    if raw or _active_spec(sender) is None or instance._state.adding or instance.pk is None:
        return
    names = [f.attname for f in _fields(sender)]
    old = sender._base_manager.filter(pk=instance.pk).values(*names).first()
    instance._audit_before = old


def _on_post_save(sender, instance, created, raw=False, **kwargs):
    spec = _active_spec(sender)
    if raw or spec is None:
        return
    before = getattr(instance, "_audit_before", None) or {}
    after = snapshot(instance)
    if created:
        changes = {
            k: v for k, v in diff(sender, {}, after).items() if v[1] not in (None, "", False)
        }
    else:
        changes = diff(sender, before, after)
        if not changes:
            return
    instance._audit_before = after
    _record(instance, spec, A.CREATED if created else A.UPDATED, changes)


def _on_pre_delete(sender, instance, **kwargs):
    spec = _active_spec(sender)
    if spec is None:
        return
    instance._audit_pk = instance.pk
    _record(instance, spec, A.DELETED, {})


def _record(instance, spec, action, changes):
    if _bulk.get() is not None:
        _bulk.get()["n"] += 1
        return
    root = _resolve_root(instance, spec)
    if root is None:
        return
    root_spec = TRACKED.get(_label(type(root)), spec)
    entry = _pending(root, root_spec)
    if root is instance:
        entry.label = _display(instance)
        entry.bump(action)
        if action == A.UPDATED and spec.status_field in changes:
            entry.bump(
                A.PUBLISHED if changes[spec.status_field][1] == "published" else A.UNPUBLISHED
            )
        if action == A.UPDATED and "visibility" in changes:
            entry.bump(A.PERMISSION)
        if action == A.UPDATED and _label(type(instance)) == "accounts.User":
            if "password" in changes:
                entry.bump(A.PASSWORD)
            elif "is_active" in changes:
                entry.bump(A.ACTIVATED if changes["is_active"][1] else A.DEACTIVATED)
            elif {"is_staff", "is_superuser"} & set(changes):
                entry.bump(A.ROLE)
        entry.fields.update(changes)
        return
    # A piece of the root changed.
    name = instance._meta.verbose_name.capitalize()
    if _label(type(instance)) == "content.PackAccess":
        entry.bump(A.PERMISSION)
    entry.child(name, {A.CREATED: "added", A.UPDATED: "changed", A.DELETED: "removed"}[action])
    if action == A.UPDATED and len(entry.fields) < CHILD_DIFF_LIMIT:
        prefix = f"{name} {_display(instance)[:40]}"
        for key, value in changes.items():
            entry.fields[f"{prefix} · {key}"] = value


# --- explicit entries ---------------------------------------------------------------------


def note(obj, action, detail="", *, count=None, changes=None, section=None, label=None):
    """Describe a change the signals cannot see (QuerySet.update, bulk_*).

    Inside a staff request it joins the buffer and merges with the signal diff
    for the same object; outside a request (a management command) it is written
    at once with no actor. ``obj`` may be None with a ``label`` for targets that
    are not rows, such as "no folder".
    """
    obj = _real(obj)
    if _buffer.get() is not None and current_actor() is None:
        return
    if obj is None:
        pending = Pending(root_type="", root_id="", label=label or "", section=section or "")
    else:
        spec = TRACKED.get(_label(type(obj)), Spec(section))
        pending = (
            _pending(obj, spec) if _buffer.get() is not None else _standalone(obj, spec, section)
        )
        if section:
            pending.section = section
    if _buffer.get() is None:
        _write([_event(None, pending, action, detail, count, changes)])
        return
    if obj is None:
        _buffer.get()[("", f"{label}:{len(_buffer.get())}")] = pending
    pending.explicit.append((action, detail, count, changes or {}))


def touch(instance, kind="added", n=1):
    """Count ``n`` rows like ``instance`` as added/removed (after a bulk_create)."""
    spec = _active_spec(type(instance))
    if spec is None or not spec.parent:
        return
    root = _resolve_root(instance, spec)
    if root is not None:
        _pending(root, TRACKED.get(_label(type(root)), spec)).child(
            instance._meta.verbose_name.capitalize(), kind, n
        )


def _standalone(obj, spec, section):
    is_user = _label(type(obj)) == "accounts.User"
    return Pending(
        root_type=_label(type(obj)),
        root_id=str(_pk(obj)),
        label=_display(obj),
        section=section or _section_for(obj, spec),
        target=obj if is_user else None,
        target_email=_email(obj) if is_user else "",
    )


@contextmanager
def bulk(obj=None, action=A.BULK, detail=""):
    """Collapse every tracked write inside the block into one entry.

    The object can be set inside the block (``state["obj"] = level``) when it is
    only known afterwards, and ``state["count"]`` overrides the row count. If the
    block raises, nothing is noted.
    """
    state = {"n": 0}
    token = _bulk.set(state)
    try:
        yield state
    finally:
        _bulk.reset(token)
    target = state.get("obj", obj)
    count = state.get("count", state["n"])
    if target is not None and (count or action == A.IMPORTED):
        note(target, action, state.get("detail", detail), count=count)


# --- writing ------------------------------------------------------------------------------


def _event(actor, pending, action, detail="", count=None, changes=None):
    ip, agent = _client()
    target = pending.target
    return StaffAuditEvent(
        actor=actor,
        actor_email=_email(actor),
        actor_super=bool(actor and actor.is_superuser),
        target=target if target is not None and target.pk else None,
        target_email=pending.target_email,
        action=action,
        section=pending.section,
        object_type=pending.root_type,
        object_id=pending.root_id,
        object_label=pending.label,
        detail=(detail or "")[:300],
        changes=changes or {},
        count=count,
        ip=ip,
        user_agent=agent,
    )


def _email(user):
    if user is None:
        return ""
    return user.email or str(user)


def flush():
    buffer = _buffer.get()
    if not buffer:
        return
    actor = current_actor()
    events = []
    for pending in buffer.values() if actor is not None else ():
        events.extend(_events_for(actor, pending))
    buffer.clear()
    if events:
        StaffAuditEvent.objects.bulk_create(events)


def _events_for(actor, pending):
    """One entry per object, or one per explicit note with the diff on the first."""
    generic = {}
    if pending.fields:
        generic["fields"] = pending.fields
    if pending.children:
        generic["children"] = pending.children
    final = (A.CREATED, A.DELETED)
    deleted = pending.action == A.DELETED or any(n[0] == A.DELETED for n in pending.explicit)
    if deleted and pending.root_type == "accounts.User":
        pending.target = None  # the row is gone; the copied email keeps the trail
    out = []
    # A note describes the same change the signals saw, unless the signals saw
    # the object being created or deleted and the note says something else.
    attach = bool(pending.explicit) and (
        pending.action not in final or pending.explicit[0][0] in (pending.action, A.IMPORTED)
    )
    for i, (action, detail, count, changes) in enumerate(pending.explicit):
        merged = {**generic, **changes} if (i == 0 and attach) else changes
        out.append(_event(actor, pending, action, detail, count, merged))
    if not attach and (generic or pending.action in final):
        out.append(_event(actor, pending, pending.action, pending.detail, pending.count, generic))
    return out


def _write(events):
    StaffAuditEvent.objects.bulk_create(events)


# --- sign-in -------------------------------------------------------------------------------


def _on_login(sender, request, user, **kwargs):
    if user.is_staff:
        _write([_auth_event(user, A.LOGIN)])


def _on_logout(sender, request, user, **kwargs):
    if user is not None and user.is_staff:
        _write([_auth_event(user, A.LOGOUT)])


def _on_login_failed(sender, credentials, request=None, **kwargs):
    from django.contrib.auth import get_user_model

    email = credentials.get("username") or credentials.get("email")
    if not email:
        return
    staff = get_user_model().objects.filter(email__iexact=email, is_staff=True).first()
    if staff is not None:  # failed student sign-ins are not staff activity
        _write([_auth_event(staff, A.LOGIN_FAILED, actor=False)])


def _auth_event(user, action, actor=True):
    user = _real(user)
    pending = _standalone(user, Spec(S.STAFF), S.STAFF)
    event = _event(user if actor else None, pending, action)
    event.actor_super = user.is_superuser
    if not actor:
        event.actor_email = _email(user)
    return event


# --- wiring ---------------------------------------------------------------------------------


def connect():
    for label in TRACKED:
        model = apps.get_model(label)
        uid = f"audit:{label}"
        pre_save.connect(_on_pre_save, sender=model, dispatch_uid=uid + ":pre")
        post_save.connect(_on_post_save, sender=model, dispatch_uid=uid + ":post")
        pre_delete.connect(_on_pre_delete, sender=model, dispatch_uid=uid + ":del")
    user_logged_in.connect(_on_login, dispatch_uid="audit:login")
    user_logged_out.connect(_on_logout, dispatch_uid="audit:logout")
    user_login_failed.connect(_on_login_failed, dispatch_uid="audit:login_failed")
